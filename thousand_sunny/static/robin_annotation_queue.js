// Robin Reader — 書本標註的待送清單（ADR-072 D5、D6、D8；切片二）。
//
// 閱讀器的新增（螢光、註解、反思）不再直接寫伺服器，而是先排進這台裝置上的清單，
// 再送到 POST /robin/api/books/{id}/annotations/ops。連線與離線走同一條路：
//   - 排進清單是同步的（localStorage）：劃完線就算程式馬上被系統收掉也還在。
//   - 畫面顯示「伺服器的最新一份 ＋ 清單」（overlay），劃線立即出現。
//   - 只在 Robin 開著而且連得上時送（ADR-072 Fork C1）：開書、開書架、網路恢復、
//     每次新增之後。沒有背景同步。
//   - 伺服器回 applied 或 duplicate 才從清單拿掉。連不上、登入過期、伺服器錯誤都
//     留著，下次再送；重送不會多出一筆（伺服器以 created_at ＋ 錨點去重，D2、D3）。
//
// 書架頁與閱讀頁都載這支（在 robin_offline.js 之後、各自的主程式之前），主程式透過
// window.robinAnnotationQueue 用它。

const PREFIX = 'robin-annotation-queue:';
// 伺服器一次最多收 1000 筆（shared/annotation_ops.py 的 MAX_OPS_PER_REQUEST）。
const BATCH = 200;
// 訊號很差時不要讓一次送出卡住後面的存檔；逾時就當作這次沒送到，下次再送。
const TIMEOUT_MS = 20000;

function storageKey(bookId) {
  return PREFIX + bookId;
}

// 一筆標註的識別，跟 shared/annotation_ops.py 的 item_key 一致：created_at ＋ 錨點
// （cfi，沒有時用 cfi_anchor、chapter_ref）。
function itemKey(item) {
  const anchor = item.cfi || item.cfi_anchor || item.chapter_ref || '';
  return `${item.created_at}\u0000${anchor}`;
}

function read(bookId) {
  try {
    const raw = localStorage.getItem(storageKey(bookId));
    const data = raw ? JSON.parse(raw) : null;
    return data && Array.isArray(data.ops) ? data.ops : [];
  } catch (_) {
    return [];
  }
}

// 寫不進去（裝置空間不夠）會丟出例外，由呼叫端決定怎麼告訴使用者。
function write(bookId, ops) {
  if (ops.length === 0) localStorage.removeItem(storageKey(bookId));
  else localStorage.setItem(storageKey(bookId), JSON.stringify({ v: 1, ops }));
}

function newId() {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

// 把一筆新增排進清單。存不進這台裝置會丟出例外 —— 這時候這一筆哪裡都沒有，
// 呼叫端必須讓使用者知道（對話框不要關）。
function enqueueAdd(bookId, item) {
  const ops = read(bookId);
  ops.push({ id: newId(), op: 'add', item, queued_at: new Date().toISOString() });
  write(bookId, ops);
}

function count(bookId) {
  return read(bookId).length;
}

// 畫面要顯示的那一份：base（伺服器的最新一份，離線時是裝置上的副本）＋ 清單裡
// 還沒送出的新增。base 已經有同一筆（同一個識別）就不重複加。
function overlay(bookId, base) {
  const ops = read(bookId);
  if (ops.length === 0) return base;
  const items = Array.isArray(base.items) ? base.items : [];
  const seen = new Set(items.map(itemKey));
  const extra = [];
  for (const entry of ops) {
    if (entry.op !== 'add' || !entry.item) continue;
    const key = itemKey(entry.item);
    if (seen.has(key)) continue;
    seen.add(key);
    extra.push(entry.item);
  }
  return extra.length ? { ...base, items: [...items, ...extra] } : base;
}

// 書架用：哪些書還有東西沒送出。
function booksWithPending() {
  const out = [];
  for (let i = 0; i < localStorage.length; i += 1) {
    const key = localStorage.key(i);
    if (!key || !key.startsWith(PREFIX)) continue;
    const bookId = key.slice(PREFIX.length);
    const n = count(bookId);
    if (n > 0) out.push({ book_id: bookId, count: n });
  }
  return out;
}

// 書刪掉了，清單跟著清掉。
function forget(bookId) {
  try {
    localStorage.removeItem(storageKey(bookId));
  } catch (_) {
    /* ignore */
  }
}

// 從清單拿掉已經送到的。先重讀再刪：送出的期間可能又排進了新的。
function drop(bookId, ids) {
  if (ids.length === 0) return;
  const gone = new Set(ids);
  try {
    write(bookId, read(bookId).filter((entry) => !gone.has(entry.id)));
  } catch (_) {
    /* 刪不掉只會讓下次重送，伺服器會回 duplicate */
  }
}

function signedOut(response) {
  return response.type === 'opaqueredirect' || response.status === 401 || response.status === 403;
}

// 送一批。回傳 { kind }：ok（data 是伺服器的回應）、offline、signed-out、
// rejected（422：伺服器不收這批的格式）、failed（status）。
async function send(bookId, entries) {
  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), TIMEOUT_MS) : null;
  let response;
  try {
    response = await fetch(`/robin/api/books/${encodeURIComponent(bookId)}/annotations/ops`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      // 清單自己的欄位（id、queued_at）不送：伺服器的格式不收多餘的欄位。
      body: JSON.stringify({ ops: entries.map(({ op, item }) => ({ op, item })) }),
      redirect: 'manual',
      cache: 'no-store',
      signal: controller ? controller.signal : undefined,
    });
  } catch (_) {
    return { kind: 'offline' };
  } finally {
    if (timer) clearTimeout(timer);
  }
  if (signedOut(response)) return { kind: 'signed-out' };
  if (response.status === 422) return { kind: 'rejected' };
  if (!response.ok) return { kind: 'failed', status: response.status };
  try {
    return { kind: 'ok', data: await response.json() };
  } catch (_) {
    return { kind: 'failed', status: response.status };
  }
}

// 依伺服器逐筆的結果，把送到的（applied、duplicate）從清單拿掉。回傳拿掉了幾筆，
// 以及這批裡還留在清單上的（之後同一輪不再重送，避免無限迴圈）。
function settle(bookId, entries, data) {
  const results = Array.isArray(data.results) ? data.results : [];
  const done = [];
  const kept = [];
  entries.forEach((entry, i) => {
    const status = results[i] && results[i].status;
    if (status === 'applied' || status === 'duplicate') done.push(entry.id);
    else kept.push(entry.id);
  });
  drop(bookId, done);
  return { sent: done.length, kept };
}

async function flushNow(bookId) {
  let annotations = null;
  let sent = 0;
  let rejected = 0;
  const skip = new Set();

  const finish = (status) => {
    if (annotations && window.robinOffline) window.robinOffline.rememberAnnotations(bookId, annotations);
    return { status, sent, rejected, annotations, remaining: count(bookId) };
  };
  const take = (entries, data) => {
    const result = settle(bookId, entries, data);
    sent += result.sent;
    result.kept.forEach((id) => skip.add(id));
    if (data && data.annotations) annotations = data.annotations;
  };

  if (count(bookId) === 0) return finish('empty');
  // navigator.onLine 是 false 時一定連不上；是 true 不保證連得上，照送。
  if (navigator.onLine === false) return finish('offline');

  for (;;) {
    const entries = read(bookId).filter((entry) => !skip.has(entry.id)).slice(0, BATCH);
    if (entries.length === 0) return finish('done');
    const res = await send(bookId, entries);
    if (res.kind === 'ok') {
      take(entries, res.data);
      continue;
    }
    if (res.kind !== 'rejected') return finish(res.kind);
    // 整批被拒（422）：一筆一筆送，找出伺服器不收的那幾筆。不收的留在清單上 ——
    // 不丟使用者的資料 —— 下次再試；其餘照常送出。
    for (const entry of entries) {
      const one = await send(bookId, [entry]);
      if (one.kind === 'ok') take([entry], one.data);
      else if (one.kind === 'rejected') {
        skip.add(entry.id);
        rejected += 1;
      } else return finish(one.kind);
    }
  }
}

// 同一本書一次只送一輪；排在後面的那一輪會把前一輪送出期間新排進來的帶走。
const running = new Map();

function chain(bookId, task) {
  const before = running.get(bookId) || Promise.resolve();
  const next = before.then(task, task);
  running.set(bookId, next);
  next.then(
    () => running.get(bookId) === next && running.delete(bookId),
    () => running.get(bookId) === next && running.delete(bookId),
  );
  return next;
}

// 送出清單。回傳 { status, sent, rejected, annotations, remaining }：
//   status      empty（沒東西要送）、done、offline、signed-out、failed
//   annotations 伺服器送出後的最新一份（有送到才有）
//   remaining   清單上還剩幾筆
function flush(bookId) {
  return chain(bookId, () => flushNow(bookId));
}

// 跟 flush 排在同一條隊伍裡跑 —— 閱讀器修改既有標註（整份覆寫）時用，避免跟送出
// 交錯，讓畫面被比較舊的回應蓋回去。
function run(bookId, task) {
  return chain(bookId, task);
}

window.robinAnnotationQueue = {
  itemKey,
  enqueueAdd,
  count,
  overlay,
  booksWithPending,
  forget,
  flush,
  run,
};
