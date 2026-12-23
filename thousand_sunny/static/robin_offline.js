// Robin Reader — 頁面端的離線閱讀（修修 2026-12-20，階段二）。
//
// 書架頁與閱讀頁都先載這支，再載各自的主程式；主程式透過 window.robinOffline 用它。
// 三件事：
//   1. 註冊 service worker（/robin/sw.js，原始檔 static/robin_sw.js）。
//   2. keepBook()：向伺服器要這本書的離線清單，把裝置上還沒有的檔案補齊，然後留一個
//      標記「這本書已存在這台裝置」。書一打開就會跑，不需要使用者按任何東西。
//   3. 幾個小工具：書架要知道哪些書已存、桌面圖示離線時要知道最後開的是哪一本、
//      刪書時要把副本一起清掉、存完標註後要讓裝置上的那份跟上。
//
// 檔案放在 Cache Storage（頁面與 service worker 都讀得到）。CACHE、META 與
// cacheKey() 在 robin_sw.js 也各有一份，兩邊必須一致。

const CACHE = 'robin-offline-v1';
const META = '/robin/__offline__/';

const PAGE = /^\/robin\/books(\/[^/]+)?$/;
// 這個標頭告訴 service worker「這是頁面自己在存檔，不要攔」，否則同一份內容會被
// 兩邊各存一次。
const KEEP = { 'X-Robin-Keep': '1' };

const supported =
  window.isSecureContext && 'serviceWorker' in navigator && 'caches' in window;

function cacheKey(href) {
  const url = new URL(href, location.origin);
  return PAGE.test(url.pathname) ? url.origin + url.pathname : url.origin + url.pathname + url.search;
}

function metaKey(name) {
  return location.origin + META + name;
}

function bookMarkerKey(bookId) {
  return metaKey('books/' + encodeURIComponent(bookId));
}

function json(data) {
  return new Response(JSON.stringify(data), { headers: { 'Content-Type': 'application/json' } });
}

function signedOut(response) {
  return response.type === 'opaqueredirect' || response.status === 401 || response.status === 403;
}

let registering = null;

function register() {
  if (!supported) return Promise.resolve(null);
  if (!registering) {
    registering = navigator.serviceWorker
      .register('/robin/sw.js', { scope: '/robin/', updateViaCache: 'none' })
      .catch((err) => {
        console.warn('offline reading: service worker registration failed', err);
        return null;
      });
  }
  return registering;
}

async function readJson(cache, key) {
  const hit = await cache.match(key);
  if (!hit) return null;
  try {
    return await hit.json();
  } catch (_) {
    return null;
  }
}

// 把一本書存到這台裝置。回傳 { status }：
//   saved        清單上的檔案都在裝置上了（firstTime: 這是第一次存好）
//   signed-out   登入過期，沒辦法下載
//   failed       其他原因（reason: 'quota' 表示裝置空間不夠）
//   unsupported  這個瀏覽器沒有 service worker 或 Cache Storage
async function keepBook(bookId) {
  if (!supported) return { status: 'unsupported' };
  try {
    const cache = await caches.open(CACHE);
    const listUrl = `/robin/api/books/${encodeURIComponent(bookId)}/offline-manifest`;
    const listed = await fetch(listUrl, { headers: KEEP, redirect: 'manual', cache: 'no-store' });
    if (signedOut(listed)) return { status: 'signed-out' };
    if (!listed.ok) return { status: 'failed', reason: `HTTP ${listed.status}` };
    const manifest = await listed.json();

    const before = await readJson(cache, bookMarkerKey(bookId));
    // 程式換過版：電子書引擎的模組沒有版本戳記，網址不變，要重抓才會跟上。
    const appChanged = !before || before.asset_version !== manifest.asset_version;
    const wanted = [
      ...manifest.urls.map((url) => ({ url, required: true })),
      ...(manifest.optional || []).map((url) => ({ url, required: false })),
    ];
    const todo = [];
    for (const item of wanted) {
      const stale = appChanged && item.url.startsWith('/vendor/foliate-js/');
      if (stale || !(await cache.match(cacheKey(item.url)))) todo.push(item);
    }

    for (const item of todo) {
      const response = await fetch(item.url, { headers: KEEP, redirect: 'manual', cache: 'no-cache' });
      if (response.ok && response.type === 'basic') {
        await cache.put(cacheKey(item.url), response);
      } else if (item.required) {
        if (signedOut(response)) return { status: 'signed-out' };
        return { status: 'failed', reason: `${item.url}: HTTP ${response.status}` };
      }
    }

    await cache.put(
      bookMarkerKey(bookId),
      json({
        book_id: bookId,
        title: manifest.title,
        asset_version: manifest.asset_version,
        book_version_hash: manifest.book_version_hash,
        saved_at: new Date().toISOString(),
      }),
    );
    // 請瀏覽器不要在空間吃緊時自己清掉這些檔案。給不給由瀏覽器決定，不給也不影響
    // 這一次的存檔。
    let persisted = null;
    if (navigator.storage && navigator.storage.persist) {
      persisted = await navigator.storage.persist().catch(() => null);
    }
    return { status: 'saved', firstTime: !before, fetched: todo.length, persisted };
  } catch (err) {
    const quota = err && err.name === 'QuotaExceededError';
    return { status: 'failed', reason: quota ? 'quota' : String((err && err.message) || err) };
  }
}

// 已存在這台裝置上的書（keepBook 留下的標記）。
async function listBooks() {
  if (!supported) return [];
  try {
    const cache = await caches.open(CACHE);
    const prefix = metaKey('books/');
    const keys = (await cache.keys()).filter((request) => request.url.startsWith(prefix));
    const markers = await Promise.all(keys.map((request) => readJson(cache, request)));
    return markers.filter(Boolean);
  } catch (_) {
    return [];
  }
}

// 桌面圖示離線時要去哪一本（service worker 讀這個標記）。
async function noteOpened(bookId) {
  if (!supported) return;
  try {
    const cache = await caches.open(CACHE);
    await cache.put(metaKey('last-opened'), json({ book_id: bookId, at: new Date().toISOString() }));
  } catch (_) {
    /* best-effort */
  }
}

// 標註存進伺服器之後，讓裝置上的那份跟上；否則離線時看到的會少掉剛劃的線。
async function rememberAnnotations(bookId, set) {
  if (!supported) return;
  try {
    const cache = await caches.open(CACHE);
    const key = cacheKey(`/robin/api/books/${encodeURIComponent(bookId)}/annotations`);
    await cache.put(key, json({ ...set, conflicts: set.conflicts || [] }));
  } catch (_) {
    /* best-effort */
  }
}

// 書刪掉了：頁面、書檔、標註、進度的副本與標記一起清掉。
async function forgetBook(bookId) {
  if (!supported) return;
  try {
    const cache = await caches.open(CACHE);
    const id = encodeURIComponent(bookId);
    const page = `/robin/books/${id}`;
    const api = `/robin/api/books/${id}`;
    const keys = await cache.keys();
    const mine = keys.filter((request) => {
      const path = new URL(request.url).pathname;
      return path === page || path === api || path.startsWith(api + '/');
    });
    await Promise.all(mine.map((request) => cache.delete(request)));
    await cache.delete(bookMarkerKey(bookId));
    const last = await readJson(cache, metaKey('last-opened'));
    if (last && last.book_id === bookId) await cache.delete(metaKey('last-opened'));
  } catch (_) {
    /* best-effort */
  }
}

window.robinOffline = {
  supported,
  register,
  keepBook,
  listBooks,
  noteOpened,
  rememberAnnotations,
  forgetBook,
};

register();
