"""``shared.state`` 的連線是整個 process 共用的一條（``check_same_thread=False``）。
多個執行緒同時用它讀資料時，不可以互相踩到。

2026-12-20 診斷：Python 的 sqlite3 依 SQL 字串快取預備好的 statement。兩個執行緒同時
執行同一句 SQL 會拿到同一個 statement，bind／step／讀欄位互相穿插——查得到的列變成
查不到（閱讀進度 API 回假的 404「book not found」）、欄位讀成 None（pydantic
ValidationError）、或直接丟 ``InterfaceError: bad parameter or other API misuse``。
修正前這裡的 2400 次讀取有五成以上會壞；只有讀取、完全不寫入就能重現。

正式環境的來源是事件迴圈與工作執行緒同時查詢：同步的路由函式、``asyncio.to_thread``
（例如整本書 ingest 的 ``prepare_book_raw``）與 BackgroundTasks 都跑在執行緒池裡。
"""

from __future__ import annotations

import collections
import threading

from shared.book_storage import get_book, insert_book
from shared.schemas.books import Book

_THREADS = 8
_CALLS_PER_THREAD = 300


def _seed(book_id: str = "race") -> None:
    insert_book(
        Book(
            book_id=book_id,
            title="T",
            author=None,
            lang_pair="en-zh",
            genre=None,
            isbn=None,
            published_year=None,
            has_original=False,
            book_version_hash="h",
            created_at="2026-01-01T00:00:00Z",
        )
    )


def _hammer(fn) -> collections.Counter:
    """Run ``fn`` from several threads at once; tally what each call observed."""
    outcomes: collections.Counter = collections.Counter()
    tally_lock = threading.Lock()
    start = threading.Barrier(_THREADS)

    def worker() -> None:
        local: collections.Counter = collections.Counter()
        start.wait()
        for _ in range(_CALLS_PER_THREAD):
            try:
                local[fn()] += 1
            except Exception as exc:  # noqa: BLE001 — the failure kinds ARE the result
                local[f"{type(exc).__name__}: {str(exc).splitlines()[0][:60]}"] += 1
        with tally_lock:
            outcomes.update(local)

    threads = [threading.Thread(target=worker) for _ in range(_THREADS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return outcomes


def test_concurrent_reads_of_the_same_row_all_see_it():
    _seed()

    def read() -> str:
        book = get_book("race")
        return "ok" if book is not None and book.book_id == "race" else "row missing"

    outcomes = _hammer(read)
    assert outcomes == {"ok": _THREADS * _CALLS_PER_THREAD}, dict(outcomes)


def test_concurrent_reads_while_another_thread_writes():
    """讀的同時有人在寫同一張表（另一本書），讀到的仍然要是完整的一列。"""
    _seed()
    stop = threading.Event()
    writer_errors: list[str] = []

    def writer() -> None:
        n = 0
        while not stop.is_set():
            try:
                _seed(f"other-{n % 5}")
            except Exception as exc:  # noqa: BLE001
                writer_errors.append(f"{type(exc).__name__}: {exc}")
            n += 1

    w = threading.Thread(target=writer)
    w.start()
    try:

        def read() -> str:
            book = get_book("race")
            return "ok" if book is not None and book.title == "T" else "row missing"

        outcomes = _hammer(read)
    finally:
        stop.set()
        w.join()
    assert outcomes == {"ok": _THREADS * _CALLS_PER_THREAD}, dict(outcomes)
    assert not writer_errors, writer_errors[:3]
