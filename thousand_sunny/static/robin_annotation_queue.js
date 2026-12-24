// Robin Reader — 書本標註的待送清單（ADR-072 D4、D5、D6、D8；切片二、三）。
//
// 閱讀器的寫入（新增螢光、註解、反思，以及修改既有的註解與反思）不直接寫伺服器，
// 而是先排進這台裝置上的清單，再送到 POST /robin/api/books/{id}/annotations/ops。
// 連線與離線走同一條路：
//   - 排進清單是同步的（localStorage）：劃完線就算程式馬上被系統收掉也還在。
//   - 畫面顯示「伺服器的最新一份 ＋ 清單」（overlay），劃線與修改立即出現。
//   - 只在 Robin 開著而且連得上時送（ADR-072 Fork C1）：開書、開書架、網路恢復、
//     每次寫入之後。沒有背景同步。
//   - 伺服器回 applied 或 duplicate 才從清單拿掉。連不上、登入過期、伺服器錯誤都
//     留著，下次再送；重送不會多出一筆（伺服器以 created_at ＋ 錨點去重，D2、D3）。
//   - 修改帶著這台當初看到的 modified_at（D4）。伺服器回 conflict（別處也改過）或
//     missing（那一筆在別處被刪掉）時，這筆修改「擱著」：留在清單上、畫面照樣顯示
//     這台寫的，不再自動重送，等使用者在對話框裡決定（Fork B1，見 conflicts、resolve）。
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

// 把一筆修改排進清單。baseModifiedAt 是使用者改的那一份（畫面上看到的）的
// modified_at；伺服器上那一筆的 modified_at 不同就代表別處改過（ADR-072 D4）。
// 同一筆連改兩次就排兩筆：第二筆的 base 是第一筆改出來的 modified_at，伺服器照順序
// 套用，兩筆都會成功。存不進這台裝置同樣丟出例外。
function enqueueEdit(bookId, baseModifiedAt, item) {
  const ops = read(bookId);
  ops.push({
    id: newId(),
    op: 'edit',
    base_modified_at: baseModifiedAt,
    item,
    queued_at: new Date().toISOString(),
  });
  write(bookId, ops);
}

function count(bookId) {
  return read(bookId).length;
}

// 畫面要顯示的那一份：base（伺服器的最新一份，離線時是裝置上的副本）＋ 清單裡
// 還沒送出的寫入，照排進來的順序疊上去：
//   - 新增：base 已經有同一筆（同一個識別）就不重複加。
//   - 修改：換掉同一個識別的那一筆。擱著的修改（別處也改過）也一樣 —— 這台寫的字
//     要一直看得到，直到使用者決定。base 裡找不到那一筆（在別處被刪掉）就接在最後。
function overlay(bookId, base) {
  const ops = read(bookId);
  if (ops.length === 0) return base;
  const items = Array.isArray(base.items) ? [...base.items] : [];
  const index = new Map(items.map((it, i) => [itemKey(it), i]));
  let changed = false;
  for (const entry of ops) {
    if (!entry.item) continue;
    const key = itemKey(entry.item);
    if (entry.op === 'add') {
      if (index.has(key)) continue;
      index.set(key, items.length);
      items.push(entry.item);
      changed = true;
    } else if (entry.op === 'edit') {
      if (index.has(key)) items[index.get(key)] = entry.item;
      else {
        index.set(key, items.length);
        items.push(entry.item);
      }
      changed = true;
    }
  }
  return changed ? { ...base, items } : base;
}

// 擱著、等使用者決定的修改（Fork B1），一筆標註一組：
//   key      那一筆的識別
//   status   conflict（別處也改過）或 missing（那一筆在別處被刪掉）
//   current  伺服器上的版本（missing 時是 null）
//   mine     這台最後一次寫的版本
// 同一筆在這台連改了幾次，就有幾筆修改擱著；它們共用一個決定。
function conflicts(bookId) {
  const groups = new Map();
  for (const entry of read(bookId)) {
    if (entry.op !== 'edit' || !entry.item) continue;
    const key = itemKey(entry.item);
    let group = groups.get(key);
    if (!group) {
      group = { key, held: null, mine: null };
      groups.set(key, group);
    }
    group.mine = entry.item;
    if (entry.held) group.held = entry.held;
  }
  const out = [];
  for (const group of groups.values()) {
    if (!group.held) continue;
    out.push({
      key: group.key,
      status: group.held.status,
      current: group.held.current || null,
      mine: group.mine,
    });
  }
  return out;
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

// 從清單拿掉已經送到的，並把伺服器說「別處也改過／不在了」的修改擱著。先重讀再
// 改：送出的期間可能又排進了新的。
function record(bookId, doneIds, heldById) {
  if (doneIds.length === 0 && heldById.size === 0) return;
  const gone = new Set(doneIds);
  try {
    const ops = [];
    for (const entry of read(bookId)) {
      if (gone.has(entry.id)) continue;
      const held = heldById.get(entry.id);
      ops.push(held ? { ...entry, held } : entry);
    }
    write(bookId, ops);
  } catch (_) {
    /* 寫不進去只會讓下次重送：送到的伺服器會回 duplicate，擱著的會再回一次 conflict */
  }
}

function wireOp(entry) {
  if (entry.op === 'edit') {
    return { op: 'edit', base_modified_at: entry.base_modified_at, item: entry.item };
  }
  return { op: entry.op, item: entry.item };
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
      // 清單自己的欄位（id、queued_at、held）不送：伺服器的格式不收多餘的欄位。
      body: JSON.stringify({ ops: entries.map(wireOp) }),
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

// 依伺服器逐筆的結果處理這一批：
//   applied、duplicate  送到了，從清單拿掉
//   conflict、missing   修改沒套用，擱著等使用者決定（之後不再自動重送）
//   其他（ambiguous…）  留著，這一輪不再重送，下一輪再試
// 回傳送到了幾筆、這一輪要跳過的、以及伺服器對到不只一筆的修改有幾筆。
function settle(bookId, entries, data) {
  const results = Array.isArray(data.results) ? data.results : [];
  const done = [];
  const kept = [];
  const held = new Map();
  let ambiguous = 0;
  entries.forEach((entry, i) => {
    const result = results[i] || {};
    const status = result.status;
    if (status === 'applied' || status === 'duplicate') done.push(entry.id);
    else if (entry.op === 'edit' && (status === 'conflict' || status === 'missing')) {
      held.set(entry.id, { status, current: result.current || null });
      kept.push(entry.id);
    } else {
      if (status === 'ambiguous') ambiguous += 1;
      kept.push(entry.id);
    }
  });
  record(bookId, done, held);
  return { sent: done.length, kept, ambiguous };
}

async function flushNow(bookId) {
  let annotations = null;
  let sent = 0;
  let rejected = 0;
  let ambiguous = 0;
  const skip = new Set();

  const finish = (status) => {
    if (annotations && window.robinOffline) window.robinOffline.rememberAnnotations(bookId, annotations);
    return {
      status,
      sent,
      rejected,
      ambiguous,
      annotations,
      remaining: count(bookId),
      conflicts: conflicts(bookId).length,
    };
  };
  const take = (entries, data) => {
    const result = settle(bookId, entries, data);
    sent += result.sent;
    ambiguous += result.ambiguous;
    result.kept.forEach((id) => skip.add(id));
    if (data && data.annotations) annotations = data.annotations;
  };

  // 擱著的修改不自動重送：伺服器只會再回一次 conflict，要等使用者決定。
  const sendable = () => read(bookId).filter((entry) => !entry.held && !skip.has(entry.id));
  if (sendable().length === 0) return finish('empty');
  // navigator.onLine 是 false 時一定連不上；是 true 不保證連得上，照送。
  if (navigator.onLine === false) return finish('offline');

  for (;;) {
    const entries = sendable().slice(0, BATCH);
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

// 送出清單。回傳 { status, sent, rejected, ambiguous, annotations, remaining, conflicts }：
//   status      empty（沒東西要送）、done、offline、signed-out、failed
//   annotations 伺服器送出後的最新一份（有送到才有）
//   remaining   清單上還剩幾筆（含擱著的）
//   conflicts   有幾筆標註等使用者決定（見 conflicts()）
function flush(bookId) {
  return chain(bookId, () => flushNow(bookId));
}

// 使用者對一筆擱著的標註做了決定（Fork B1）：這一筆在這台排著的修改全部拿掉，換成
// replacement —— { op: 'edit', base_modified_at, item }（以伺服器上的版本為底改寫）、
// { op: 'add', item }（那一筆在別處被刪掉，加回去），或 null（改用別處的版本）。
// 跟送出排在同一條隊伍裡，不會跟送出中的那一批交錯。回傳 true 表示已經存在這台裝置
// 上；存不進去（裝置空間不夠）回 false，清單維持原狀。
function resolve(bookId, key, replacement) {
  return chain(bookId, () => {
    const ops = read(bookId).filter(
      (entry) => !(entry.op === 'edit' && entry.item && itemKey(entry.item) === key),
    );
    if (replacement) {
      ops.push({ ...replacement, id: newId(), queued_at: new Date().toISOString() });
    }
    try {
      write(bookId, ops);
      return true;
    } catch (_) {
      return false;
    }
  });
}

window.robinAnnotationQueue = {
  itemKey,
  enqueueAdd,
  enqueueEdit,
  count,
  overlay,
  conflicts,
  resolve,
  booksWithPending,
  forget,
  flush,
};
