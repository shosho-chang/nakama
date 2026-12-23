// Robin Reader service worker — 離線閱讀（修修 2026-12-20，階段二）。
//
// 由 /robin/sw.js 送出（routers/books.py），管 /robin/ 底下的頁面。目標：開飛航模式，
// 從桌面圖示打開一本在這台裝置上讀過的書，可以正常閱讀。
//
// 唯一的策略是「先問伺服器，拿不到才用裝置上的副本」：
//   · 連線時每個請求照常送到伺服器，回應順手存一份。行為與沒有這支程式時相同，
//     不會因為它而看到舊的頁面、舊的程式或舊的標註。
//   · 伺服器沒有回應（離線），或 4 秒內沒有回應而裝置上有副本（訊號很差）時，
//     改用副本。裝置上沒有副本就繼續等伺服器，不設時限。
//   · 一旦有請求等到逾時，接下來 30 秒內有副本的請求直接用副本，不再各等 4 秒
//     （開一本書前後要十幾個請求，一個接一個等會拖到半分鐘）；請求照樣送出，
//     伺服器一有回應就恢復正常，副本也在背景更新。
//   · 伺服器有回應就照原樣交回去，包括被導去登入頁、403、404、500 —— 登入過期
//     要讓頁面看得到（book_reader.js 的 apiFetch 靠它亮橫幅）。
//
// 從副本交出去的 API 回應會多一個 `X-Robin-Offline: 1` 標頭。標註是整份覆寫，
// 閱讀器看到這個標頭就知道手上這份不是伺服器的現況，只拿來顯示，不拿來存。
//
// 只處理同網域的 GET。寫入（存進度、存標註）不經過這裡，離線時照常失敗，由頁面
// 自己處理 —— 離線劃線與筆記是階段三。
//
// 這裡與 static/robin_offline.js 各寫了一份 CACHE、META 與 cacheKey()，兩邊必須
// 一致（tests/thousand_sunny/test_robin_offline.py 會比對前兩個）。

const CACHE = 'robin-offline-v1';
const META = '/robin/__offline__/';
const TIMEOUT_MS = 4000;
const SLOW_FOR_MS = 30000;

// 最近一次逾時之後，到這個時間點為止都當作訊號很差。service worker 閒置會被瀏覽器
// 收掉，這個值跟著歸零，等於重新開始量。
let slowUntil = 0;

const PAGE = /^\/robin\/books(\/[^/]+)?$/;
const API = /^\/robin\/api\/books\/[^/]+(\/(annotations|progress|cover|file))?$/;

self.addEventListener('install', () => {
  // 新版一裝好就接手：這支程式不改變連線時的行為，沒有理由讓舊版多留一輪。
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(self.clients.claim());
});

function classify(request, url) {
  const path = url.pathname;
  if (path === '/robin/continue') return request.mode === 'navigate' ? 'continue' : null;
  if (path === '/robin/books/upload') return null;
  if (PAGE.test(path)) return 'page';
  if (API.test(path)) return 'api';
  if (path.startsWith('/static/') || path.startsWith('/vendor/foliate-js/')) return 'asset';
  return null;
}

// 頁面的網址不看查詢字串（/robin/books/x?from=… 與 /robin/books/x 是同一頁）；
// 其餘照完整網址存，版本戳記與 ?lang= 都是內容的一部分。
function cacheKey(url) {
  return PAGE.test(url.pathname) ? url.origin + url.pathname : url.origin + url.pathname + url.search;
}

async function lookup(cache, key, kind) {
  const hit = await cache.match(key);
  if (hit || kind !== 'asset') return hit;
  // 版本戳記對不上時（裝置上的頁面是舊版存的，檔案已被新版換掉），給同一個檔案的
  // 現有版本，好過讓頁面缺一塊。
  return cache.match(key, { ignoreSearch: true });
}

async function store(cache, key, response, kind) {
  // 內容沒變就不重寫。字型和書檔各有好幾 MB，每連線開一次書就整份重寫一輪，
  // 在電子閱讀器上又慢又耗儲存空間。沒有 ETag 的回應（頁面、標註、進度）照舊每次更新。
  const tag = response.headers.get('ETag');
  if (tag) {
    const have = await cache.match(key);
    if (have && have.headers.get('ETag') === tag) {
      if (response.body) await response.body.cancel().catch(() => {});
      return;
    }
  }
  await cache.put(key, response);
  if (kind !== 'asset' || !new URL(key).search) return;
  // 同一個檔案只留最新的版本戳記。
  const versions = await cache.keys(key, { ignoreSearch: true });
  await Promise.all(versions.filter((r) => r.url !== key).map((r) => cache.delete(r)));
}

function fromDevice(response, kind) {
  if (kind !== 'api') return response;
  const headers = new Headers(response.headers);
  headers.set('X-Robin-Offline', '1');
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}

function wait(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function notOnDevice() {
  const html = `<!DOCTYPE html>
<html lang="zh-Hant-TW"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>目前離線 — Robin Reader</title>
<link rel="stylesheet" href="/static/shosho/tokens.css">
<style>
  /* tokens.css 在裝置上就用它；不在時退回同一組顏色換算成的 sRGB。 */
  body { margin: 0; min-height: 100vh; display: grid; place-items: center;
         font-family: var(--sho-font-sans, system-ui, sans-serif);
         background: var(--sho-bg, #fcfbf9); color: var(--sho-text, #1a1816); }
  main { max-width: 30em; padding: 32px 24px; line-height: 1.8; }
  h1 { font-size: 1.25rem; font-weight: 700; margin: 0 0 12px; }
  p { margin: 0 0 12px; }
  /* tokens.css 把 .sho a 的底線拿掉了，這裡給它一個看得出能按的外框，高度夠手指按。 */
  a { display: inline-block; margin-top: 8px; padding: 11px 18px; color: inherit;
      text-decoration: none; border: 1px solid currentColor;
      border-radius: var(--sho-r-1, 4px); }
  @media (prefers-color-scheme: dark) {
    body { background: var(--sho-bg, #0b0a08); color: var(--sho-text, #e9e7e4); }
  }
</style></head><body class="sho"><main>
<h1>目前沒有網路</h1>
<p>這一頁還沒有存到這台裝置上。</p>
<p>有網路時把書打開一次，它就會自動存下來，之後離線也能讀。</p>
<p><a href="/robin/books">回書架</a></p>
</main></body></html>`;
  return new Response(html, {
    status: 503,
    headers: { 'Content-Type': 'text/html; charset=utf-8' },
  });
}

async function lastOpenedOnDevice(cache) {
  try {
    const marker = await cache.match(self.location.origin + META + 'last-opened');
    if (!marker) return null;
    const { book_id: bookId } = await marker.json();
    if (!bookId) return null;
    const path = '/robin/books/' + encodeURIComponent(bookId);
    return (await cache.match(self.location.origin + path)) ? path : null;
  } catch (_) {
    return null;
  }
}

async function respond(event, request, url, kind) {
  const cache = await caches.open(CACHE);

  if (kind === 'continue') {
    // 桌面圖示的入口。伺服器會把它轉到最近讀的書；離線時轉到這台裝置上最後打開、
    // 而且有副本的那一本，沒有就去書架。
    const target = (await lastOpenedOnDevice(cache)) || '/robin/books';
    const network = fetch(request).catch(() => null);
    const timedOut = Symbol('timed out');
    const response = await Promise.race([network, wait(TIMEOUT_MS).then(() => timedOut)]);
    if (response === timedOut) slowUntil = Date.now() + SLOW_FOR_MS;
    return response && response !== timedOut ? response : Response.redirect(target, 302);
  }

  const key = cacheKey(url);
  const copy = await lookup(cache, key, kind);
  const asked = Date.now();
  const network = fetch(request).then((response) => {
    // 只有及時回來的回應才算「訊號恢復了」；拖了很久才到的那一個不算。
    if (Date.now() - asked < TIMEOUT_MS) slowUntil = 0;
    // 存副本不擋回應：頁面先拿到伺服器的回應，副本在背景寫完。
    if (response.ok && response.type === 'basic') {
      event.waitUntil(store(cache, key, response.clone(), kind).catch(() => {}));
    } else if (response.status === 404 && kind !== 'asset') {
      // 書已經刪掉了，裝置上的副本不該再留。
      event.waitUntil(cache.delete(key));
    }
    return response;
  });

  if (!copy) {
    try {
      return await network;
    } catch (err) {
      if (request.mode === 'navigate') return notOnDevice();
      throw err;
    }
  }

  // 有副本：等伺服器最多 TIMEOUT_MS。逾時後請求繼續在背景跑完，把副本更新。
  const settled = network.catch(() => null);
  event.waitUntil(settled);
  if (Date.now() < slowUntil) return fromDevice(copy, kind);
  const timedOut = Symbol('timed out');
  const response = await Promise.race([settled, wait(TIMEOUT_MS).then(() => timedOut)]);
  if (response === timedOut) slowUntil = Date.now() + SLOW_FOR_MS;
  return response && response !== timedOut ? response : fromDevice(copy, kind);
}

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;
  // 頁面端自己在把檔案存進裝置（robin_offline.js），不要再攔一次。
  if (request.headers.get('X-Robin-Keep')) return;
  if (request.headers.has('range')) return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  const kind = classify(request, url);
  if (!kind) return;
  event.respondWith(respond(event, request, url, kind));
});
