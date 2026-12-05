"""Filesystem + SQLite persistence for translated EPUB books.

Filesystem layout (rooted at ``NAKAMA_BOOKS_DIR``, fallback
``{repo_root}/data/books/`` — anchored to the ``shared`` package on
disk, NOT to cwd, so uvicorn run from a sibling git worktree still
resolves the same books directory the main repo uses):

    {books_root}/{book_id}/bilingual.epub
    {books_root}/{book_id}/original.epub   (only if has_original=True)
    {books_root}/{book_id}/cover{ext}      (only if EPUB had a cover image)

EPUB binaries deliberately live **outside the Obsidian vault** so they
do not participate in vault sync — only post-ingest markdown lands in
the vault. The single source of truth for the books root is
``books_root()`` below; all other modules that need to enumerate or
resolve book paths (``RegistryReadingSourceLister``, ``VaultBlobLoader``,
``thousand_sunny.promotion_wiring``) must pull from it.

SQLite table: ``books`` — provisioned by ``shared.state._init_tables``.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from pathlib import Path
from typing import Literal

from shared.schemas.books import Book
from shared.state import _get_conn

# Repo root = parent of the ``shared`` package containing this file.
# Anchoring the default books dir to the package location (NOT cwd)
# means uvicorn spawned from anywhere — Scheduled Task, sibling worktree,
# random shell — still resolves the same on-disk books directory the
# main repo uses. The previous cwd-relative default silently routed
# books into per-worktree ``data/books/`` directories that got wiped
# when the worktree was removed.
_PACKAGE_REPO_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_BOOKS_DIR = _PACKAGE_REPO_ROOT / "data" / "books"
_MAX_BOOK_ID_LEN = 200


class BookStorageError(ValueError):
    """Raised for invalid book_id or storage failures."""


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _check_book_id(book_id: str) -> None:
    if not book_id:
        raise BookStorageError("book_id must not be empty")
    if len(book_id) > _MAX_BOOK_ID_LEN:
        raise BookStorageError(f"book_id too long ({len(book_id)} chars)")
    if "\x00" in book_id:
        raise BookStorageError("book_id contains NUL byte")
    if "/" in book_id or "\\" in book_id:
        raise BookStorageError("book_id contains path separator")
    if book_id.startswith("."):
        raise BookStorageError("book_id starts with dot")
    if ".." in book_id:
        raise BookStorageError("book_id contains parent-traversal sequence")


def books_root() -> Path:
    """Return the on-disk root directory holding all books.

    Resolution order:

    - ``NAKAMA_BOOKS_DIR`` env var if set (absolute or relative to cwd).
    - Fallback ``{repo_root}/data/books`` — anchored to the location of
      the ``shared`` package on disk (NOT cwd). Decouples books from
      the working directory of whatever process imported the module.

    The books root deliberately lives **outside the Obsidian vault** —
    EPUB binaries are local-machine-only and do not participate in vault
    sync. Only post-ingest markdown lands in the vault. Callers that
    enumerate or resolve book paths (``RegistryReadingSourceLister``,
    ``VaultBlobLoader``, the ``thousand_sunny`` promotion wiring) must
    source their books root from this function so that the lister
    enumerates the same directory ``store_book_files`` writes to and the
    blob loader resolves ``data/books/...`` paths there.
    """
    return Path(os.environ.get("NAKAMA_BOOKS_DIR", _DEFAULT_BOOKS_DIR))


# Internal alias preserved so the in-module callers below still type-check
# at the original name. New code outside this module should import the
# public ``books_root`` symbol.
_books_root = books_root


# ---------------------------------------------------------------------------
# Filesystem API
# ---------------------------------------------------------------------------


def store_book_files(
    book_id: str,
    *,
    bilingual: bytes,
    original: bytes | None = None,
    cover: tuple[bytes, str] | None = None,
) -> None:
    """Write bilingual.epub (and optionally original.epub + cover) under data/books/{book_id}/.

    ``cover`` is ``(bytes, ext)`` where ``ext`` is the suffix including dot (``.jpg``, ``.png``).
    """
    _check_book_id(book_id)
    book_dir = _books_root() / book_id
    book_dir.mkdir(parents=True, exist_ok=True)
    (book_dir / "bilingual.epub").write_bytes(bilingual)
    if original is not None:
        (book_dir / "original.epub").write_bytes(original)
    if cover is not None:
        cover_bytes, ext = cover
        for stale in book_dir.glob("cover.*"):
            stale.unlink()
        (book_dir / f"cover{ext}").write_bytes(cover_bytes)


def store_original_file(book_id: str, original: bytes) -> None:
    """只寫（或覆蓋）``data/books/{book_id}/original.epub``——給「已上傳、當初忘了附英文
    原檔」的書事後補檔用。

    刻意不碰 bilingual.epub / cover：對照本與它算出的 ``book_version_hash`` 是劃線錨點，
    補原檔不可以動到。先寫暫存檔再 ``os.replace``，覆蓋既有原檔時中途失敗也不會留下
    半截檔案。DB 的 ``has_original`` 旗標由呼叫端另外用 :func:`set_has_original` 更新。
    """
    _check_book_id(book_id)
    book_dir = _books_root() / book_id
    book_dir.mkdir(parents=True, exist_ok=True)
    target = book_dir / "original.epub"
    tmp = book_dir / "original.epub.tmp"
    tmp.write_bytes(original)
    os.replace(tmp, target)


def read_book_blob(book_id: str, *, lang: Literal["bilingual", "en"]) -> bytes:
    """Read and return bilingual.epub or original.epub bytes.

    Raises FileNotFoundError if the file does not exist.
    Raises BookStorageError for invalid book_id.
    """
    _check_book_id(book_id)
    filename = "bilingual.epub" if lang == "bilingual" else "original.epub"
    path = _books_root() / book_id / filename
    if not path.exists():
        raise FileNotFoundError(f"Book file not found: {path}")
    return path.read_bytes()


def read_cover_blob(book_id: str) -> tuple[bytes, str] | None:
    """Return ``(bytes, ext)`` for ``cover.*`` if present, else ``None``.

    ``ext`` is the lowercase file suffix without dot (``"jpg"``, ``"png"``).
    """
    _check_book_id(book_id)
    book_dir = _books_root() / book_id
    if not book_dir.exists():
        return None
    for path in book_dir.glob("cover.*"):
        return path.read_bytes(), path.suffix.lstrip(".").lower()
    return None


def delete_book_files(book_id: str) -> None:
    """Remove ``data/books/{book_id}/`` and all contents. No-op if absent."""
    _check_book_id(book_id)
    book_dir = _books_root() / book_id
    if book_dir.exists():
        shutil.rmtree(book_dir)


def delete_book(book_id: str) -> bool:
    """Remove the row from the ``books`` table. Returns True if a row was deleted."""
    _check_book_id(book_id)
    conn = _get_conn()
    cur = conn.execute("DELETE FROM books WHERE book_id = ?", (book_id,))
    conn.commit()
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# SQLite API
# ---------------------------------------------------------------------------


def insert_book(book: Book) -> None:
    """Upsert a Book record into the books table (INSERT OR REPLACE)."""
    conn = _get_conn()
    conn.execute(
        """INSERT OR REPLACE INTO books
           (book_id, title, author, lang_pair, genre, isbn, published_year,
            has_original, book_version_hash, created_at, mode)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            book.book_id,
            book.title,
            book.author,
            book.lang_pair,
            book.genre,
            book.isbn,
            book.published_year,
            1 if book.has_original else 0,
            book.book_version_hash,
            book.created_at,
            book.mode,
        ),
    )
    conn.commit()


def set_has_original(book_id: str, value: bool) -> bool:
    """只改 ``books.has_original`` 一欄。回傳是否有更新到列（書不存在 → False）。

    不可改用 :func:`insert_book`：那是 ``INSERT OR REPLACE``，REPLACE 會先刪舊列再插新列，
    而 ``shared.state`` 開了 ``PRAGMA foreign_keys=ON``、``book_progress`` 對 ``books`` 有
    ``ON DELETE CASCADE``——等於補個原檔就把閱讀進度一起清掉。這裡用原地 UPDATE。
    """
    _check_book_id(book_id)
    conn = _get_conn()
    cur = conn.execute(
        "UPDATE books SET has_original = ? WHERE book_id = ?",
        (1 if value else 0, book_id),
    )
    conn.commit()
    return cur.rowcount > 0


def get_book(book_id: str) -> Book | None:
    """Fetch one Book by book_id; returns None if not found."""
    conn = _get_conn()
    row = conn.execute("SELECT * FROM books WHERE book_id = ?", (book_id,)).fetchone()
    if row is None:
        return None
    return _row_to_book(row)


def list_books() -> list[Book]:
    """Return all books ordered by created_at DESC."""
    conn = _get_conn()
    rows = conn.execute("SELECT * FROM books ORDER BY created_at DESC").fetchall()
    return [_row_to_book(row) for row in rows]


def _row_to_book(row: sqlite3.Row) -> Book:
    # ``mode`` defends against rows written before the migration applied;
    # the schema-default fires when the column is absent or NULL.
    keys = row.keys() if hasattr(row, "keys") else []
    mode_value = row["mode"] if "mode" in keys and row["mode"] else "bilingual-en-zh"
    return Book(
        book_id=row["book_id"],
        title=row["title"],
        author=row["author"],
        mode=mode_value,
        lang_pair=row["lang_pair"],
        genre=row["genre"],
        isbn=row["isbn"],
        published_year=row["published_year"],
        has_original=bool(row["has_original"]),
        book_version_hash=row["book_version_hash"],
        created_at=row["created_at"],
    )
