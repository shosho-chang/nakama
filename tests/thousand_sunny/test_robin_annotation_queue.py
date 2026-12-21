"""書本標註的待送清單（ADR-072 D5、D6、D8；切片二）。

閱讀器的新增（螢光、註解、反思）先排進這台裝置上的清單（localStorage），再送到
``POST /robin/api/books/{id}/annotations/ops``。這裡分兩部分：

1. ``static/robin_annotation_queue.js`` 的行為：在 Node 裡載入模組，``fetch`` 與
   ``localStorage`` 換成測試用的替身，逐一驗證「什麼時候從清單拿掉、什麼時候留著」。
   重點只有一個：使用者劃的線，只有伺服器明確說收到了（applied／duplicate）才能
   從裝置上拿掉。沒有 node 的環境跳過這部分。
2. 閱讀頁與書架頁的接線（跟 tests/test_reader_typography.py 同樣讀原始碼）。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from shared.annotation_ops import item_key
from shared.schemas.annotations import AnnotationItemV3

_ROOT = Path(__file__).resolve().parents[2]
_STATIC = _ROOT / "thousand_sunny" / "static"
_TEMPLATES = _ROOT / "thousand_sunny" / "templates" / "robin"
_MODULE = _STATIC / "robin_annotation_queue.js"
_NODE = shutil.which("node")

needs_node = pytest.mark.skipif(_NODE is None, reason="needs node to run the browser module")

# 載入模組前先換好替身。respond(url, init, body) 決定伺服器怎麼回；requests 記下
# 每一次送出的內容。
_PRELUDE = r"""
const store = new Map();
globalThis.quotaFull = false;
globalThis.localStorage = {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => {
    if (globalThis.quotaFull) {
      const e = new Error('quota');
      e.name = 'QuotaExceededError';
      throw e;
    }
    store.set(k, String(v));
  },
  removeItem: (k) => { store.delete(k); },
  key: (i) => [...store.keys()][i] ?? null,
  get length() { return store.size; },
};
globalThis.window = globalThis;
Object.defineProperty(globalThis, 'navigator', {
  value: { onLine: true }, configurable: true, writable: true,
});
globalThis.requests = [];
globalThis.respond = null;
globalThis.fetch = async (url, init) => {
  const body = JSON.parse(init.body);
  requests.push({ url, method: init.method, redirect: init.redirect, cache: init.cache, body });
  return respond(url, init, body);
};
globalThis.remembered = [];
globalThis.robinOffline = {
  rememberAnnotations: (id, set) => {
    remembered.push([id, set.items.length]);
    return Promise.resolve();
  },
};
function reply(status, data, type = 'basic') {
  return { status, ok: status >= 200 && status < 300, type, json: async () => data };
}
// 伺服器照單全收；statuses 可以指定每一筆的結果。
function accept(body, statuses) {
  return reply(200, {
    ok: true,
    results: body.ops.map((_, i) => ({ status: statuses ? statuses[i] : 'applied' })),
    annotations: { slug: 'b', items: body.ops.map((o) => o.item) },
  });
}
function hl(sec) {
  const ts = `2026-12-21T00:00:${String(sec % 60).padStart(2, '0')}Z`;
  return {
    type: 'highlight', cfi: `epubcfi(/6/4!/4/${sec})`, text_excerpt: 'x', text: 'x',
    book_version_hash: 'h', created_at: ts, modified_at: ts,
  };
}
await import(process.env.QUEUE_MODULE_URL);
const q = window.robinAnnotationQueue;
const out = (v) => console.log(JSON.stringify(v));
"""


def _run(scenario: str):
    proc = subprocess.run(
        [_NODE, "--input-type=module", "-e", _PRELUDE + scenario],
        capture_output=True,
        text=True,
        timeout=60,
        env={"QUEUE_MODULE_URL": _MODULE.as_uri(), "PATH": ""},
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


# ---------------------------------------------------------------------------
# 1. 模組的行為
# ---------------------------------------------------------------------------


@needs_node
def test_a_queued_item_shows_up_before_anything_is_sent():
    r = _run("""
q.enqueueAdd('b', hl(1));
const shown = q.overlay('b', { slug: 'b', items: [hl(2)] });
out({ count: q.count('b'), shown: shown.items.map((it) => it.cfi), requests: requests.length });
""")
    assert r == {
        "count": 1,
        "shown": ["epubcfi(/6/4!/4/2)", "epubcfi(/6/4!/4/1)"],
        "requests": 0,
    }


@needs_node
def test_overlay_does_not_show_an_item_twice_once_the_server_has_it():
    r = _run("""
q.enqueueAdd('b', hl(1));
const shown = q.overlay('b', { slug: 'b', items: [hl(1)] });
out(shown.items.length);
""")
    assert r == 1


@needs_node
def test_sent_items_leave_the_queue_and_the_server_copy_comes_back():
    r = _run("""
respond = (url, init, body) => accept(body);
q.enqueueAdd('b', hl(1));
q.enqueueAdd('b', hl(2));
const res = await q.flush('b');
out({
  res: { status: res.status, sent: res.sent, remaining: res.remaining,
         items: res.annotations.items.length },
  req: requests[0],
  remembered,
});
""")
    assert r["res"] == {"status": "done", "sent": 2, "remaining": 0, "items": 2}
    req = r["req"]
    assert req["url"] == "/robin/api/books/b/annotations/ops"
    assert req["method"] == "POST"
    # 登入過期時 Cloudflare Access 回的是轉址；manual 才看得出來。
    assert req["redirect"] == "manual"
    # 清單自己的欄位（id、queued_at）不送：伺服器的格式不收多餘的欄位。
    assert [set(op) for op in req["body"]["ops"]] == [{"op", "item"}, {"op", "item"}]
    assert [op["op"] for op in req["body"]["ops"]] == ["add", "add"]
    # 送到之後，裝置上的離線副本也跟上。
    assert r["remembered"] == [["b", 2]]


@needs_node
def test_a_duplicate_counts_as_received():
    """重送（上次其實送到了，只是沒收到回應）：伺服器回 duplicate，一樣拿掉。"""
    r = _run("""
respond = (url, init, body) => accept(body, ['duplicate']);
q.enqueueAdd('b', hl(1));
const res = await q.flush('b');
out({ status: res.status, remaining: res.remaining });
""")
    assert r == {"status": "done", "remaining": 0}


@pytest.mark.parametrize(
    ("setup", "status"),
    [
        ("respond = () => { throw new TypeError('Failed to fetch'); };", "offline"),
        ("respond = () => reply(0, null, 'opaqueredirect');", "signed-out"),
        ("respond = () => reply(401, null);", "signed-out"),
        ("respond = () => reply(403, null);", "signed-out"),
        ("respond = () => reply(500, null);", "failed"),
        ("respond = () => reply(404, null);", "failed"),
    ],
    ids=["no-network", "access-redirect", "401", "403", "server-error", "book-gone"],
)
@needs_node
def test_nothing_leaves_the_queue_unless_the_server_said_so(setup, status):
    r = _run(
        setup
        + """
q.enqueueAdd('b', hl(1));
const res = await q.flush('b');
const shown = q.overlay('b', { items: [] }).items.length;
out({ status: res.status, remaining: res.remaining, shown });
"""
    )
    assert r == {"status": status, "remaining": 1, "shown": 1}


@needs_node
def test_known_offline_does_not_even_try():
    r = _run("""
navigator.onLine = false;
q.enqueueAdd('b', hl(1));
const res = await q.flush('b');
out({ status: res.status, remaining: res.remaining, requests: requests.length });
""")
    assert r == {"status": "offline", "remaining": 1, "requests": 0}


@needs_node
def test_one_item_the_server_rejects_does_not_hold_back_the_others():
    """整批 422：一筆一筆送，伺服器不收的那筆留在裝置上（不丟資料），其餘照送。"""
    r = _run("""
const bad = { ...hl(2), cfi: 'BAD' };
respond = (url, init, body) =>
  body.ops.some((o) => o.item.cfi === 'BAD') ? reply(422, { detail: 'nope' }) : accept(body);
q.enqueueAdd('b', hl(1));
q.enqueueAdd('b', bad);
q.enqueueAdd('b', hl(3));
const res = await q.flush('b');
const left = q.overlay('b', { items: [] }).items.map((it) => it.cfi);
out({ status: res.status, sent: res.sent, rejected: res.rejected, left,
      requests: requests.length });
""")
    assert r == {"status": "done", "sent": 2, "rejected": 1, "left": ["BAD"], "requests": 4}


@needs_node
def test_a_rejected_item_is_tried_again_next_time():
    r = _run("""
let refuse = true;
respond = (url, init, body) => (refuse ? reply(422, {}) : accept(body));
q.enqueueAdd('b', hl(1));
const first = await q.flush('b');
refuse = false;
const second = await q.flush('b');
out({ first: [first.rejected, first.remaining], second: [second.sent, second.remaining] });
""")
    assert r == {"first": [1, 1], "second": [1, 0]}


@needs_node
def test_an_item_the_server_did_not_apply_is_kept_and_not_retried_in_a_loop():
    r = _run("""
respond = (url, init, body) => accept(body, ['applied', 'conflict']);
q.enqueueAdd('b', hl(1));
q.enqueueAdd('b', hl(2));
const res = await q.flush('b');
out({ status: res.status, remaining: res.remaining, requests: requests.length });
""")
    assert r == {"status": "done", "remaining": 1, "requests": 1}


@needs_node
def test_items_added_while_a_send_is_in_flight_are_not_lost():
    r = _run("""
let release;
const gate = new Promise((resolve) => { release = resolve; });
respond = async (url, init, body) => { await gate; return accept(body); };
q.enqueueAdd('b', hl(1));
const first = q.flush('b');
await new Promise((resolve) => setTimeout(resolve, 0));
q.enqueueAdd('b', hl(2));          // 送出途中又劃了一條
const second = q.flush('b');
release();
await first;
await second;
out({ remaining: q.count('b'), sent: requests.map((rq) => rq.body.ops.length) });
""")
    assert r == {"remaining": 0, "sent": [1, 1]}


@needs_node
def test_sends_run_one_at_a_time_per_book():
    r = _run("""
const log = [];
respond = async (url, init, body) => {
  log.push('send-start');
  await new Promise((resolve) => setTimeout(resolve, 20));
  log.push('send-end');
  return accept(body);
};
q.enqueueAdd('b', hl(1));
const a = q.flush('b');
const b = q.run('b', async () => { log.push('edit'); return true; });
await Promise.all([a, b]);
out(log);
""")
    assert r == ["send-start", "send-end", "edit"]


@needs_node
def test_a_long_queue_goes_in_several_requests():
    r = _run("""
respond = (url, init, body) => accept(body);
for (let i = 0; i < 450; i += 1) q.enqueueAdd('b', { ...hl(i), cfi: `epubcfi(/6/4!/4/${i})` });
const res = await q.flush('b');
out({ sizes: requests.map((rq) => rq.body.ops.length), remaining: res.remaining });
""")
    assert r == {"sizes": [200, 200, 50], "remaining": 0}


@needs_node
def test_a_full_device_is_reported_to_the_caller():
    r = _run("""
quotaFull = true;
let threw = null;
try { q.enqueueAdd('b', hl(1)); } catch (err) { threw = err.name; }
out({ threw, count: q.count('b') });
""")
    assert r == {"threw": "QuotaExceededError", "count": 0}


@needs_node
def test_the_library_can_list_and_forget_queues():
    r = _run("""
q.enqueueAdd('a', hl(1));
q.enqueueAdd('b', hl(1));
q.enqueueAdd('b', hl(2));
localStorage.setItem('unrelated', 'x');
const before = q.booksWithPending();
q.forget('a');
out({ before, after: q.booksWithPending() });
""")
    assert r == {
        "before": [{"book_id": "a", "count": 1}, {"book_id": "b", "count": 2}],
        "after": [{"book_id": "b", "count": 2}],
    }


_ITEMS = [
    {
        "type": "highlight",
        "cfi": "epubcfi(/6/4!/4/2)",
        "text_excerpt": "x",
        "text": "x",
        "book_version_hash": "h",
        "created_at": "2026-12-21T00:00:01Z",
        "modified_at": "2026-12-21T00:00:01Z",
    },
    {
        "type": "annotation",
        "cfi": "epubcfi(/6/4!/4/8)",
        "text_excerpt": "x",
        "note": "n",
        "book_version_hash": "h",
        "created_at": "2026-12-21T00:00:02Z",
        "modified_at": "2026-12-21T00:00:02Z",
    },
    {
        "type": "reflection",
        "chapter_ref": "ch2.xhtml",
        "cfi_anchor": None,
        "body": "b",
        "book_version_hash": "h",
        "created_at": "2026-12-21T00:00:03Z",
        "modified_at": "2026-12-21T00:00:03Z",
    },
    {
        "type": "reflection",
        "chapter_ref": "ch2.xhtml",
        "cfi_anchor": "epubcfi(/6/6!/4/2)",
        "body": "b",
        "book_version_hash": "h",
        "created_at": "2026-12-21T00:00:04Z",
        "modified_at": "2026-12-21T00:00:04Z",
    },
]


@needs_node
def test_device_and_server_identify_an_item_the_same_way():
    """畫面用這個識別判斷「伺服器已經有這一筆」；跟伺服器去重的規則不一致的話，
    送出前後同一條線會出現兩次，或該顯示的沒顯示。"""
    js = _run(f"out({json.dumps(_ITEMS)}.map((it) => q.itemKey(it)));")
    adapter = TypeAdapter(AnnotationItemV3)
    py = ["\u0000".join(item_key(adapter.validate_python(it))) for it in _ITEMS]
    assert js == py


# ---------------------------------------------------------------------------
# 2. 閱讀頁與書架頁的接線
# ---------------------------------------------------------------------------


def _reader() -> str:
    return (_STATIC / "book_reader.js").read_text(encoding="utf-8")


def _fn(js: str, start: str, end: str) -> str:
    return js[js.index(start) : js.index(end)]


@pytest.mark.parametrize(
    ("template", "main_script"),
    [("book_reader.html", "book_reader.js"), ("books_library.html", "books_library.js")],
)
def test_queue_module_loads_before_the_page_script(template, main_script):
    html = (_TEMPLATES / template).read_text(encoding="utf-8")
    queue = html.index("/static/robin_annotation_queue.js?v={{ asset_version }}")
    assert html.index("/static/robin_offline.js?v=") < queue  # 送到後要更新離線副本
    assert queue < html.index(f"/static/{main_script}?v=")


def test_reader_adds_go_through_the_queue_not_the_whole_set_save():
    """ADR-072 D5、D7：新增不再整份覆寫 —— 兩台裝置互相蓋掉劃線的根源。"""
    js = _reader()
    append = _fn(js, "function appendItem(item) {", "const rpfPending")
    assert "annQueue.enqueueAdd(BOOK_ID, item);" in append
    assert "persistSet(" not in append
    assert "appendItemAndPersist" not in js
    for handler, end in [
        ("async function actionHighlight()", "let noteTarget = null;"),
        ("async function submitNote()", "function itemKeyOf(item)"),
        ("async function submitComment()", "// Popup button delegation"),
    ]:
        assert "appendItem(item)" in _fn(js, handler, end), handler


def test_whole_set_save_is_left_only_for_edits():
    js = _reader()
    callers = [i for i in range(len(js)) if js.startswith("persistSet(", i)]
    # 一次是定義，一次是修改既有標註（submitNoteEdit）。
    assert len(callers) == 2
    edit = _fn(js, "async function submitNoteEdit(note)", "function openEditModal(item)")
    assert "return persistSet(next);" in edit
    # 跟送出排同一條隊伍，並用識別找那一筆（送出回來會換掉 currentSet 裡的物件）。
    assert "annQueue.run(BOOK_ID, save)" in edit
    assert "itemKeyOf(it) === key" in edit
    assert "it === target" not in edit


def test_a_queue_write_failure_keeps_the_dialog_open():
    """存不進裝置（空間不夠）時回傳 false：對話框不關、草稿留著，打的字不會不見。"""
    append = _fn(_reader(), "function appendItem(item) {", "const rpfPending")
    failed = append.split("} catch (err) {", 1)[1]
    assert "return false;" in failed[: failed.index("}")]


def test_reader_sends_on_open_on_reconnect_and_after_each_add():
    """ADR-072 Fork C1：開書、網路恢復、每次新增之後各送一次。"""
    js = _reader()
    boot = js[js.index("// ── Boot ──") :]
    assert boot.index("await fetchAnnotations();") < boot.index("syncPending();")
    online = _fn(
        js, "window.addEventListener('online', async () => {", "async function fetchAnnotations()"
    )
    assert "await syncPending();" in online
    append = _fn(js, "function appendItem(item) {", "const rpfPending")
    assert "syncPending();" in append


def test_the_server_copy_from_a_send_becomes_the_base():
    sync = _fn(_reader(), "async function syncPending() {", "async function actionHighlight()")
    assert "if (result.status === 'signed-out') markAuthExpired();" in sync  # ADR-072 D8
    assert "showServerSet(result.annotations);" in sync
    assert "annotationsLoaded = true;" in sync
    assert "updatePendingIndicator();" in sync


def test_display_is_the_server_copy_plus_the_queue():
    """ADR-072 D6。"""
    js = _reader()
    show = _fn(js, "function showServerSet(set) {", "async function fetchBookMetadata()")
    assert "annQueue.overlay(BOOK_ID, serverSet)" in show
    fetch_fn = _fn(js, "async function fetchAnnotations()", "function renderConflictBanner()")
    assert "showServerSet(await r.json());" in fetch_fn


def test_pending_count_sits_in_the_progress_footer():
    html = (_TEMPLATES / "book_reader.html").read_text(encoding="utf-8")
    footer = html[html.index('id="reader-progress-footer"') :]
    footer = footer[: footer.index("</div>")]
    assert 'id="rpfPending" hidden' in footer
    assert 'id="rpfPendingSep" hidden' in footer
    indicator = _fn(_reader(), "function updatePendingIndicator() {", "// 送出待送清單")
    assert "`待同步 ${n} 筆`" in indicator
    css = (_STATIC / "shosho" / "book_reader.css").read_text(encoding="utf-8")
    rule = css.split("body.sho .reader-progress-footer .rpf-pending {", 1)[1].split("}", 1)[0]
    assert "flex-shrink: 0;" in rule  # 窄螢幕時章名先縮，這一段不被裁掉


def test_offline_edit_message_no_longer_says_adds_must_wait():
    """新增離線也能存了；只剩修改要等連線，訊息要說對。"""
    js = _reader()
    assert "劃線和筆記要等連上才能存" not in js
    assert "離線時還不能修改既有的標註，連上網路再改" in js


def test_deleting_a_book_also_drops_its_queue():
    assert "if (annQueue) annQueue.forget(BOOK_ID);" in _reader()


def test_library_sends_and_marks_books_with_pending_items():
    lib = (_STATIC / "books_library.js").read_text(encoding="utf-8")
    assert "await queue.flush(bookId);" in lib
    assert "window.addEventListener('online', sendAllPending);" in lib
    assert "`待同步 ${n} 筆`" in lib
    css = (_STATIC / "shosho" / "books.css").read_text(encoding="utf-8")
    assert "body.sho .badge[data-pending] {" in css


def test_an_add_that_could_not_be_stored_is_not_left_drawn_on_the_page():
    """存不進裝置時，剛畫上去的螢光要拿掉：畫面上看得到的，一定是存在某處的。"""
    js = _reader()
    for start, end in [
        ("async function actionHighlight()", "let noteTarget = null;"),
        ("async function submitNote()", "function itemKeyOf(item)"),
    ]:
        fn = _fn(js, start, end)
        failed = fn[fn.index("appendItem(item)") :]
        assert "view.deleteAnnotation({ value: item.cfi });" in failed, start
