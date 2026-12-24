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
const b = q.resolve('b', 'k', null).then(() => log.push('resolve'));
await Promise.all([a, b]);
out(log);
""")
    assert r == ["send-start", "send-end", "resolve"]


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
# 1b. 修改（ADR-072 D4、Fork B1；切片三）
# ---------------------------------------------------------------------------

# 一則註解：伺服器上的版本是 M0，這台把它改成 note。
_EDIT_PRELUDE = r"""
const M0 = '2026-12-21T00:00:01Z';
function ann(note, modified) {
  return {
    type: 'annotation', cfi: 'epubcfi(/6/4!/4/9)', text_excerpt: 'x', note,
    book_version_hash: 'h', created_at: M0, modified_at: modified,
  };
}
const theirs = ann('別台改的', '2026-12-21T00:05:00Z');
// 修改都回 conflict、新增照收。
const editsConflict = (body) => body.ops.map((o) => (o.op === 'edit' ? 'conflict' : 'applied'));
// 伺服器：edits 依 statuses 回應；conflict 附上別台的版本。
function answer(body, statuses) {
  return reply(200, {
    ok: true,
    results: body.ops.map((o, i) => {
      const status = statuses[i];
      return status === 'conflict' ? { status, current: theirs } : { status };
    }),
    annotations: { slug: 'b', items: [theirs] },
  });
}
"""


@needs_node
def test_an_edit_goes_out_with_the_version_it_was_based_on():
    r = _run(
        _EDIT_PRELUDE
        + """
respond = (url, init, body) => accept(body);
q.enqueueEdit('b', M0, ann('這台改的', '2026-12-21T00:03:00Z'));
const res = await q.flush('b');
out({ res: res.status, remaining: res.remaining, sent: requests[0].body.ops });
"""
    )
    assert r["res"] == "done" and r["remaining"] == 0
    (op,) = r["sent"]
    # 清單自己的欄位（id、queued_at、held）不送出去；伺服器的格式不收多餘欄位。
    assert set(op) == {"op", "base_modified_at", "item"}
    assert op["op"] == "edit" and op["base_modified_at"] == "2026-12-21T00:00:01Z"
    assert op["item"]["note"] == "這台改的"


@needs_node
def test_edits_show_up_on_the_page_right_away():
    r = _run(
        _EDIT_PRELUDE
        + """
const base = { slug: 'b', items: [ann('原本的', M0), hl(2)] };
q.enqueueEdit('b', M0, ann('第一次改', '2026-12-21T00:03:00Z'));
q.enqueueEdit('b', '2026-12-21T00:03:00Z', ann('第二次改', '2026-12-21T00:04:00Z'));
const shown = q.overlay('b', base).items;
// 伺服器上已經沒有那一筆（別處刪掉了）：這台寫的還是要看得到。
const gone = q.overlay('b', { slug: 'b', items: [hl(2)] }).items;
out({
  shown: shown.map((it) => it.note || it.type),
  gone: gone.map((it) => it.note || it.type),
  untouched: base.items[0].note,
});
"""
    )
    assert r == {
        "shown": ["第二次改", "highlight"],
        "gone": ["highlight", "第二次改"],
        "untouched": "原本的",
    }


@needs_node
def test_an_edit_to_an_item_still_waiting_to_be_sent_is_shown_on_top_of_it():
    """離線劃線、接著加上註解：新增與修改都排著，畫面顯示改過的那一份，只有一筆。"""
    r = _run(
        _EDIT_PRELUDE
        + """
const h = { ...hl(9), cfi: 'epubcfi(/6/4!/4/9)', created_at: M0, modified_at: M0 };
q.enqueueAdd('b', h);
q.enqueueEdit('b', M0, ann('加上想法', '2026-12-21T00:03:00Z'));
const shown = q.overlay('b', { slug: 'b', items: [] }).items;
respond = (url, init, body) => accept(body);
const res = await q.flush('b');
out({
  shown: shown.map((it) => [it.type, it.note || '']),
  sent: requests[0].body.ops.map((o) => o.op),
  remaining: res.remaining,
});
"""
    )
    assert r == {
        "shown": [["annotation", "加上想法"]],
        "sent": ["add", "edit"],  # 照順序：伺服器先接新增，再套修改
        "remaining": 0,
    }


@needs_node
@pytest.mark.parametrize("status", ["conflict", "missing"])
def test_an_edit_changed_elsewhere_is_held_for_the_user_not_resent(status):
    r = _run(
        _EDIT_PRELUDE
        + f"""
respond = (url, init, body) => answer(body, ['{status}']);
q.enqueueEdit('b', M0, ann('這台改的', '2026-12-21T00:03:00Z'));
const first = await q.flush('b');
const second = await q.flush('b');
const shown = q.overlay('b', {{ slug: 'b', items: [theirs] }}).items.map((it) => it.note);
out({{
  first: [first.status, first.remaining, first.conflicts],
  second: second.status,
  requests: requests.length,
  conflicts: q.conflicts('b'),
  shown,
}});
"""
    )
    assert r["first"] == ["done", 1, 1]
    # 擱著的不自動重送：伺服器只會再回一次 conflict，要等使用者決定。
    assert r["second"] == "empty" and r["requests"] == 1
    (c,) = r["conflicts"]
    assert c["status"] == status
    assert c["mine"]["note"] == "這台改的"
    assert (c["current"] or {}).get("note") == ("別台改的" if status == "conflict" else None)
    assert r["shown"] == ["這台改的"]  # 這台寫的字一直看得到，直到使用者決定


@needs_node
def test_two_edits_to_the_same_item_wait_on_one_decision():
    r = _run(
        _EDIT_PRELUDE
        + """
respond = (url, init, body) => answer(body, ['conflict', 'conflict']);
q.enqueueEdit('b', M0, ann('第一次改', '2026-12-21T00:03:00Z'));
q.enqueueEdit('b', '2026-12-21T00:03:00Z', ann('第二次改', '2026-12-21T00:04:00Z'));
await q.flush('b');
out(q.conflicts('b').map((c) => [c.status, c.mine.note]));
"""
    )
    assert r == [["conflict", "第二次改"]]


@needs_node
def test_held_edits_do_not_block_the_rest_of_the_queue():
    r = _run(
        _EDIT_PRELUDE
        + """
respond = (url, init, body) => accept(body, editsConflict(body));
q.enqueueEdit('b', M0, ann('這台改的', '2026-12-21T00:03:00Z'));
await q.flush('b');
q.enqueueAdd('b', hl(3));
const res = await q.flush('b');
out({ ops: requests.map((rq) => rq.body.ops.map((o) => o.op)), remaining: res.remaining });
"""
    )
    assert r == {"ops": [["edit"], ["add"]], "remaining": 1}


@needs_node
def test_resolving_replaces_every_held_edit_with_the_users_decision():
    r = _run(
        _EDIT_PRELUDE
        + """
respond = (url, init, body) => answer(body, editsConflict(body));
q.enqueueEdit('b', M0, ann('第一次改', '2026-12-21T00:03:00Z'));
q.enqueueEdit('b', '2026-12-21T00:03:00Z', ann('第二次改', '2026-12-21T00:04:00Z'));
q.enqueueAdd('b', hl(3));
await q.flush('b');
const [c] = q.conflicts('b');
const merged = ann('兩邊合起來', '2026-12-21T00:09:00Z');
const ok = await q.resolve('b', c.key, {
  op: 'edit', base_modified_at: c.current.modified_at, item: merged,
});
respond = (url, init, body) => accept(body);
requests.length = 0;
const res = await q.flush('b');
out({ ok, sent: requests[0].body.ops, remaining: res.remaining, conflicts: q.conflicts('b') });
"""
    )
    assert r["ok"] is True and r["remaining"] == 0 and r["conflicts"] == []
    (op,) = r["sent"]  # 只送使用者的決定；hl(3) 第一輪已經送到了
    assert op["base_modified_at"] == "2026-12-21T00:05:00Z"  # 以別台的版本為底
    assert op["item"]["note"] == "兩邊合起來"


@needs_node
def test_keeping_the_other_version_just_drops_this_devices_edits():
    r = _run(
        _EDIT_PRELUDE
        + """
respond = (url, init, body) => answer(body, ['conflict']);
q.enqueueEdit('b', M0, ann('這台改的', '2026-12-21T00:03:00Z'));
await q.flush('b');
q.enqueueAdd('b', hl(3));       // 這一筆跟那個決定無關，要留著
const [c] = q.conflicts('b');
const ok = await q.resolve('b', c.key, null);
const shown = q.overlay('b', { slug: 'b', items: [theirs] }).items.map((it) => it.note || it.type);
out({ ok, remaining: q.count('b'), shown });
"""
    )
    assert r == {"ok": True, "remaining": 1, "shown": ["別台改的", "highlight"]}


@needs_node
def test_an_item_deleted_elsewhere_can_be_added_back():
    r = _run(
        _EDIT_PRELUDE
        + """
respond = (url, init, body) => answer(body, ['missing']);
q.enqueueEdit('b', M0, ann('這台改的', '2026-12-21T00:03:00Z'));
await q.flush('b');
const [c] = q.conflicts('b');
await q.resolve('b', c.key, { op: 'add', item: { ...c.mine, note: '加回去' } });
respond = (url, init, body) => accept(body);
requests.length = 0;
const res = await q.flush('b');
out({ ops: requests[0].body.ops.map((o) => [o.op, o.item.note]), remaining: res.remaining });
"""
    )
    assert r == {"ops": [["add", "加回去"]], "remaining": 0}


@needs_node
def test_a_decision_that_cannot_be_stored_leaves_the_queue_as_it_was():
    r = _run(
        _EDIT_PRELUDE
        + """
respond = (url, init, body) => answer(body, ['conflict']);
q.enqueueEdit('b', M0, ann('這台改的', '2026-12-21T00:03:00Z'));
await q.flush('b');
const [c] = q.conflicts('b');
quotaFull = true;
const ok = await q.resolve('b', c.key, {
  op: 'edit', base_modified_at: c.current.modified_at, item: ann('合併', '2026-12-21T00:09:00Z'),
});
quotaFull = false;
out({ ok, conflicts: q.conflicts('b').map((x) => x.mine.note) });
"""
    )
    assert r == {"ok": False, "conflicts": ["這台改的"]}


@needs_node
def test_an_edit_that_matches_two_items_is_kept_and_reported():
    r = _run(
        _EDIT_PRELUDE
        + """
respond = (url, init, body) => answer(body, ['ambiguous']);
q.enqueueEdit('b', M0, ann('這台改的', '2026-12-21T00:03:00Z'));
const first = await q.flush('b');
const second = await q.flush('b');
out({ first: [first.ambiguous, first.remaining, first.conflicts], requests: requests.length });
"""
    )
    # 不擱著（伺服器拒絕的原因不是別處改過，對話框幫不上忙），下一輪照樣再試。
    assert r == {"first": [1, 1, 0], "requests": 2}


@needs_node
def test_the_server_accepts_the_edits_the_device_sends():
    """裝置送出的修改，伺服器的格式收得下，而且照 ADR-072 D4 套用。"""
    from shared.annotation_ops import AnnotationOpsRequest, apply_ops
    from shared.schemas.annotations import AnnotationSetV3

    r = _run(
        _EDIT_PRELUDE
        + """
respond = (url, init, body) => accept(body);
q.enqueueEdit('b', M0, ann('第一次改', '2026-12-21T00:03:00Z'));
q.enqueueEdit('b', '2026-12-21T00:03:00Z', ann('第二次改', '2026-12-21T00:04:00Z'));
await q.flush('b');
out({ body: requests[0].body, original: ann('原本的', M0) });
"""
    )
    payload = AnnotationOpsRequest.model_validate(r["body"])
    ann_set = AnnotationSetV3.model_validate({"slug": "b", "items": [r["original"]]})
    results, changed = apply_ops(ann_set, payload.ops)
    assert [x.status for x in results] == ["applied", "applied"] and changed
    assert ann_set.items[0].note == "第二次改"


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
    assert "queueWrite(() => annQueue.enqueueAdd(BOOK_ID, item))" in append
    assert "appendItemAndPersist" not in js
    for handler, end in [
        ("async function actionHighlight()", "let noteTarget = null;"),
        ("async function submitNote()", "function itemKeyOf(item)"),
        ("async function submitComment()", "// Popup button delegation"),
    ]:
        assert "appendItem(item)" in _fn(js, handler, end), handler


def test_the_reader_never_posts_the_whole_set():
    """ADR-072 D7（切片三）：修改也改走待送清單，閱讀器不再呼叫整份覆寫的端點。"""
    import re

    js = _reader()
    assert "persistSet" not in js.replace("（以前的 persistSet）", "")
    # 標註的 URL 只剩讀取（GET .../annotations）與逐筆寫入（.../annotations/ops，在清單模組）。
    posts = re.findall(r"/annotations`,\s*\{\s*method: 'POST'", js)
    assert posts == []


def test_edits_go_through_the_queue_with_the_version_they_were_based_on():
    """ADR-072 D4：修改帶著使用者改的那一份（畫面上看到的）的 modified_at。"""
    edit = _fn(_reader(), "async function submitNoteEdit(note)", "// ── 別處也改過的那一則")
    assert "annQueue.enqueueEdit(BOOK_ID, target.modified_at, updated)" in edit
    assert "queueWrite(" in edit
    assert "annQueue.run(" not in edit


def test_a_queue_write_failure_keeps_the_dialog_open():
    """存不進裝置（空間不夠）時回傳 false：對話框不關、草稿留著，打的字不會不見。"""
    write = _fn(_reader(), "function queueWrite(write) {", "function afterQueueChange()")
    failed = write.split("} catch (err) {", 1)[1]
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
    write = _fn(js, "function queueWrite(write) {", "function afterQueueChange()")
    assert "afterQueueChange();" in write
    after = _fn(js, "function afterQueueChange() {", "function appendItem(item)")
    assert "syncPending();" in after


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


def test_nothing_is_refused_just_for_being_offline():
    """切片三之後，離線時新增與修改都存在這台裝置上；不再有「連上網路再改」。"""
    js = _reader()
    assert "劃線和筆記要等連上才能存" not in js
    assert "離線時還不能修改既有的標註" not in js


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


# ---------------------------------------------------------------------------
# 3. 別處也改過的那一則（ADR-072 Fork B1；切片三）
# ---------------------------------------------------------------------------


def test_the_note_dialog_has_room_for_the_other_version():
    html = (_TEMPLATES / "book_reader.html").read_text(encoding="utf-8")
    dialog = html[html.index('<dialog id="ann-note-modal"') :]
    dialog = dialog[: dialog.index("</dialog>")]
    other = dialog.index('id="ann-note-other" hidden')
    assert dialog.index('id="ann-note-excerpt"') < other < dialog.index('id="ann-note-text"')
    for element in ("ann-note-other-why", "ann-note-other-label", "ann-note-other-text"):
        assert f'id="{element}"' in dialog
    assert '<button type="button" class="ann-other-use" id="ann-note-other-use">' in dialog
    assert 'id="ann-note-label"' in dialog
    css = (_STATIC / "shosho" / "book_reader.css").read_text(encoding="utf-8")
    assert "body.sho dialog.ann-dialog .ann-other {" in css
    assert "body.sho dialog.ann-dialog .ann-other[hidden]" in css


def test_the_dialog_shows_this_devices_text_below_the_other_version():
    fn = _fn(_reader(), "function openConflictModal(c) {", "// 有擱著的就問")
    assert "noteText.value = textOf(mine);" in fn
    assert "noteOtherText.textContent = textOf(c.current)" in fn
    assert "noteLabel.textContent = '這台裝置上寫的';" in fn
    assert "askedConflicts.add(c.key);" in fn


def test_held_items_are_asked_about_after_a_send_and_when_a_dialog_closes():
    js = _reader()
    sync = _fn(js, "async function syncPending() {", "async function actionHighlight()")
    assert "maybeAskConflict();" in sync
    ask = _fn(js, "function maybeAskConflict() {", "function withText(")
    assert "document.querySelector('dialog[open]')" in ask  # 不插隊
    assert "!askedConflicts.has(c.key)" in ask  # 取消過的這次不再自己跳出來
    assert "for (const dialog of [noteModal, commentModal, reflectionModal])" in js
    assert "setTimeout(maybeAskConflict, 0)" in js


def test_editing_a_held_item_opens_the_decision_instead():
    edit = _fn(_reader(), "function openEditModal(item) {", "function openCommentModal()")
    head = edit[: edit.index("editingItem = item;")]
    assert "const held = conflictFor(item);" in head and "openConflictModal(held);" in head


def test_the_decision_is_checked_before_the_empty_text_rule():
    """別處的版本只有螢光（沒有字）時，空白就是「改用另一個版本」，不能被擋下。"""
    submit = _fn(_reader(), "async function submitNote() {", "function itemKeyOf(item)")
    assert submit.index("if (resolvingConflict) return submitConflict(note);") < submit.index(
        "if (!note) {"
    )


def test_saving_a_decision_replaces_the_held_edits():
    js = _reader()
    submit = _fn(js, "async function submitConflict(note) {", "if (noteOtherUse) {")
    assert "applyDecision(c, null)" in submit  # 跟另一個版本一樣：不必再送
    assert "{ op: 'add', item }" in submit  # 在別處被刪掉：加回去
    assert "{ op: 'edit', base_modified_at: c.current.modified_at, item }" in submit
    apply = _fn(
        js, "async function applyDecision(c, replacement) {", "async function submitConflict("
    )
    assert "await annQueue.resolve(BOOK_ID, c.key, replacement);" in apply
    assert "return false;" in apply  # 存不進裝置：對話框不關


def test_discarding_this_devices_text_asks_first():
    use = _fn(_reader(), "if (noteOtherUse) {", "// η.1 — open the note modal in edit mode")
    assert use.index("window.confirm(") < use.index("applyDecision(c, null)")
    assert "noteModal.close('discard')" in use


def test_cancelling_a_decision_says_where_the_text_went():
    close = _fn(_reader(), "noteModal.addEventListener('close', () => {", "// 對話框關了")
    assert "這一則先留在這台裝置上，下次打開這本書會再問你" in close
    assert "resolvingConflict = null;" in close


def test_an_unfinished_decision_survives_a_reload():
    js = _reader()
    stash = _fn(js, "function stashOpenDraft() {", "function clearDraft()")
    assert "kind: 'conflict', key: resolvingConflict.key" in stash
    restore = _fn(
        js, "function restoreDraft() {", "noteModal.addEventListener('close', clearDraft);"
    )
    assert "d.kind === 'conflict'" in restore and "openConflictModal(c);" in restore
