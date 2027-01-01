// Reader bootstrap — runs under CSP `script-src 'self'`, so this lives in a
// served-from-origin file rather than inline. book_id comes from the URL path
// (/robin/books/{book_id}) so the template needs no per-page injection.

import { View } from '/vendor/foliate-js/view.js';
import { Overlayer } from '/vendor/foliate-js/overlayer.js';

const pathParts = location.pathname.split('/').filter(Boolean);
const BOOK_ID = decodeURIComponent(pathParts[pathParts.length - 1]);
const view = document.getElementById('view');

// ── 登入過期偵測（修修 2026-12-19，階段一）──────────────────────────────────
// 閱讀頁常常一開就是好幾天（裝成獨立應用之後更是）。Cloudflare Access 的工作階段
// 或 app 自己的登入 cookie 過期時，頁面還在、API 卻開始失敗：Access 把請求 302 到
// 登入頁（跨網域，fetch 跟過去只會得到一個看不出原因的錯誤），app 則回 403。
// 原本的表現是一句「儲存失敗」，加上閱讀進度悄悄存不進去。
//
// 所有 /robin/api 呼叫都走 apiFetch：redirect 設成 manual，拿到 opaqueredirect 或
// 401／403 就判定登入過期，亮出橫幅請使用者重新登入。重新登入＝重新載入這一頁：
// 瀏覽器會被帶去登入（Email 驗證碼或密碼），完成後回到同一本書。
let authExpired = false;
const authBanner = document.getElementById('authBanner');
const authReloginBtn = document.getElementById('authReloginBtn');

function markAuthExpired() {
  authExpired = true;
  if (authBanner) authBanner.hidden = false;
}

async function apiFetch(url, opts) {
  const r = await fetch(url, { ...(opts || {}), redirect: 'manual' });
  if (r.type === 'opaqueredirect' || r.status === 401 || r.status === 403) markAuthExpired();
  return r;
}

// Dark mode is owned by the shared theme toggle (static/shosho/theme.js),
// which sets data-theme on <html>. The foliate iframe has its own document
// and cannot inherit page CSS, so mirror the resolved light/dark into it.
function isDarkTheme() {
  const t = document.documentElement.getAttribute('data-theme');
  if (t === 'dark') return true;
  if (t === 'light') return false;
  return window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
}

// ── Typography prefs (修修 2026-08-29) ───────────────────────────────────────
// 字級 ± 與字體選擇。兩者都經由 renderer.setStyles 注入 foliate 的章節 iframe —
// 那是本頁唯一能影響書內排版的管道（章節內容活在 blob: iframe 裡，外層 CSS 進不去）。
//
// 字體來源受 CSP 限制（middleware/csp.py: default-src 'self' ⇒ 不允許遠端字型）：
//   · LINE Seed TW  — repo 自帶 webfont（tokens.css @font-face），到處都能用。
//   · Taipei Sans TC — 未內建；走「本機已安裝字型」解析（修修桌機已裝
//     TaipeiSansTCBeta）。沒裝的裝置由 document.fonts.check 偵測後標為不可用，
//     不會給出一個按了沒反應的選項。
const FONT_SIZE_KEY = 'bookReaderFontSize';
const FONT_FAMILY_KEY = 'bookReaderFontFamily';
const FONT_STEPS = [80, 90, 100, 110, 125, 140, 160, 180, 200];
const FONTS = [
  { id: 'publisher', label: '書本原樣', stack: '' },
  {
    id: 'line-seed',
    label: 'LINE Seed',
    stack: "'LINE Seed TW', system-ui, sans-serif",
    probe: 'LINE Seed TW',
    // A webfont only exists in the document that declared it. The URL must carry
    // location.origin: chapters live in blob: documents, where a root-relative
    // '/static/...' does not resolve back to the site (measured: font never loaded). tokens.css lives in
    // the OUTER page, so inside foliate's chapter iframes 'LINE Seed TW' silently
    // fell back to serif (measured: identical advance width to serif). Ship the
    // @font-face along with the rule — same-origin, allowed by the reader CSP.
    faces: [
      { weight: '400 500', file: 'LINESeedTW_Rg' },
      { weight: '600 900', file: 'LINESeedTW_Bd' },
    ],
  },
  {
    id: 'taipei-sans',
    label: 'Taipei Sans TC',
    // 系統安裝名為 "Taipei Sans TC Beta"；後者是保險寫法，兩種命名都吃得到
    stack: "'Taipei Sans TC Beta', 'Taipei Sans TC', system-ui, sans-serif",
    probe: 'Taipei Sans TC Beta',
  },
];

function readFontSize() {
  const n = parseInt(localStorage.getItem(FONT_SIZE_KEY) || '100', 10);
  return FONT_STEPS.indexOf(n) === -1 ? 100 : n;
}
function readFontFamily() {
  const id = localStorage.getItem(FONT_FAMILY_KEY) || 'publisher';
  return FONTS.some((f) => f.id === id) ? id : 'publisher';
}
function fontIsAvailable(font) {
  if (!font.probe) return true;                       // publisher default
  if (!document.fonts || typeof document.fonts.check !== 'function') return true;
  try { return document.fonts.check(`16px "${font.probe}"`); } catch (_) { return true; }
}

// The typography half of the injected stylesheet. Font size scales the ROOT and
// forces em-relative sizing on text elements, so a publisher's px-pinned CSS
// still responds to the control (that CSS lands in the same cascade, hence
// !important). font-family is only forced when 修修 picked a font — 書本原樣
// leaves the publisher's own faces (including any embedded fonts) alone.
function typographyCSS() {
  const pct = readFontSize();
  const font = FONTS.find((f) => f.id === readFontFamily());
  const stack = font && font.stack && fontIsAvailable(font) ? font.stack : '';
  const parts = [];
  if (pct !== 100) {
    parts.push(`html { font-size: ${pct}% !important; }`);
    parts.push(
      `p, li, dt, dd, blockquote, figcaption, td, th, span, div { font-size: 1em !important; }`
    );
  }
  if (stack && font.faces) {
    font.faces.forEach(function (f) {
      parts.push(
        `@font-face { font-family: 'LINE Seed TW';
         src: url('${location.origin}/static/shosho/fonts/${f.file}.woff2') format('woff2'),
              url('${location.origin}/static/shosho/fonts/${f.file}.woff') format('woff');
         font-weight: ${f.weight}; font-style: normal; font-display: swap; }`
      );
    });
  }
  if (stack) {
    parts.push(
      `html, body, p, li, dt, dd, blockquote, figcaption, caption, th, td,
       h1, h2, h3, h4, h5, h6, span, div, cite, em, strong, b, i, a
       { font-family: ${stack} !important; }`
    );
  }
  return parts.join(' ');
}

function pushReaderStyles() {
  if (!view.renderer || typeof view.renderer.setStyles !== 'function') return;
  const dark = isDarkTheme();
  // Dark mode: publisher EPUB stylesheets hard-code near-black text colors
  // (color:#000000) on headings, list items, footnotes, boxed text, etc. —
  // designed for a white page. Once the book's own CSS loads (style-src now
  // allows the blob: stylesheet, see middleware/csp.py) those elements go
  // dark-on-dark and vanish. Force every text-bearing element to the light
  // reading color so dark mode stays readable. This is a deliberate monochrome
  // trade-off: accent colors (e.g. pink section titles) are dropped in dark
  // mode but still render in light mode. Font sizes are left untouched, so the
  // publisher's heading scale is preserved.
  const css = dark
    ? `html, body { background: #1a1a1a !important; color: #e0e0e0 !important; }
       h1, h2, h3, h4, h5, h6,
       p, li, dt, dd, blockquote, figcaption, caption, th, td,
       span, div, cite, em, strong, b, i, u, small, sub, sup {
         color: #e0e0e0 !important;
       }
       a, a:visited { color: #9d97ff !important; }`
    : `html, body { background: #ffffff; color: #1a1a1a; }
       a, a:visited { color: #6c63ff; }`;
  try { view.renderer.setStyles(css + ' ' + typographyCSS()); } catch (_) { /* renderer not ready yet */ }
}

const wideMQ = window.matchMedia('(min-width: 1500px)');
const mobileMQ = window.matchMedia('(max-width: 768px)');

// 內文欄寬上限跟著字級放寬（修修 2026-12-18，電子閱讀器）。
// foliate 預設把內文欄上限定在 720px（vendor/foliate-js/paginator.js 的
// `--_max-inline-size`），本頁原本沒改過。字級放大時欄寬不跟著動：968px 寬的閱讀器、
// 字級 140%，實測內文欄 666px、兩側留白各 15.6%、中文每行只剩 29 字，英文左右對齊
// 的字距也被撐開。修修看過三種寬度的模擬後選定「140% 時內文欄 750px 左右」——
// 對應上限 811px。所以上限從 100% 的 720px 線性放寬到 140% 的 811px，再往上照同一
// 斜率；字級 ≤100% 維持 720px，桌機預設畫面不變。
// 上限隨字級等比放大（140% → 1008px）也模擬過：英文每行到 93 字元，太長，沒採用。
const BASE_MAX_INLINE_PX = 720;
const MAX_INLINE_PX_PER_FONT_PCT = (811 - 720) / (140 - 100);

function maxInlineSizeFor(pct) {
  return Math.round(BASE_MAX_INLINE_PX + Math.max(0, pct - 100) * MAX_INLINE_PX_PER_FONT_PCT);
}

function applyColumns() {
  if (!view.renderer) return;
  // 修修 2026-08-29: mobile now PAGINATES too (was continuous scroll) — 手機也要
  // 能翻頁。One column on a phone; desktop keeps 1, or 2 on very wide screens.
  // The swipe / edge-tap handlers below drive the turns; in paginated flow they
  // move page-by-page and cross section boundaries at the ends.
  view.renderer.setAttribute('flow', 'paginated');
  view.renderer.setAttribute('max-column-count', !mobileMQ.matches && wideMQ.matches ? '2' : '1');
  view.renderer.setAttribute('max-inline-size', maxInlineSizeFor(readFontSize()) + 'px');
}
wideMQ.addEventListener('change', applyColumns);
mobileMQ.addEventListener('change', applyColumns);

// ── Annotation state ──────────────────────────────────────────────────────────
//
// `currentSet` is the canonical AnnotationSetV2 mirrored from the server. Each
// new write (H/A/C) appends to a clone, POSTs full-replace, and on 200 swaps
// in. On non-200 we restore the previous snapshot and toast an error.
//
// `currentChapter` follows the foliate-js `relocate` event. Used as the
// default chapter_ref when opening the C dialog.
//
// `lastSelection` snapshots the selected range + CFI + text the moment the
// user lifts the mouse, so dialogs/modals can read it after the iframe
// selection is lost (modals steal focus).

const ANN_HIGHLIGHT_COLOR = 'yellow';   // H button (highlight)
// A button (annotation w/ note) — brand orange (tokens.css --sho-accent,
// PANTONE 165). Literal because overlays draw inside the sandboxed EPUB
// iframe where --sho-* custom properties don't cascade.
const ANN_NOTE_COLOR = 'oklch(0.71 0.135 41)';

const popup = document.getElementById('ann-popup');
const noteModal = document.getElementById('ann-note-modal');
const noteExcerpt = document.getElementById('ann-note-excerpt');
const noteText = document.getElementById('ann-note-text');
const commentModal = document.getElementById('ann-comment-modal');
const commentChapter = document.getElementById('ann-comment-chapter');
const commentBody = document.getElementById('ann-comment-body');
const commentsSidebar = document.getElementById('comments-sidebar');
const commentsList = document.getElementById('comments-list');
const commentsToggle = document.getElementById('commentsToggle');
const commentsClose = document.getElementById('commentsClose');
const addCommentBtn = document.getElementById('addCommentBtn');
const toast = document.getElementById('ann-toast');

// Annotation detail bubble (δ.1) — appears when user clicks an annotated
// span. Reuses the foliate-js ``show-annotation`` event so we don't have
// to re-implement hit testing.
const annBubble = document.getElementById('ann-bubble');
const annBubbleClose = document.getElementById('annBubbleClose');
const annBubbleKind = annBubble ? annBubble.querySelector('[data-kind]') : null;
const annBubbleExcerpt = annBubble ? annBubble.querySelector('[data-excerpt]') : null;
const annBubbleNote = annBubble ? annBubble.querySelector('[data-note]') : null;
const annBubbleMeta = annBubble ? annBubble.querySelector('[data-meta]') : null;
const annBubbleEdit = document.getElementById('annBubbleEdit');
const noteModalTitle = document.getElementById('ann-note-title');
const NOTE_MODAL_DEFAULT_TITLE = noteModalTitle ? noteModalTitle.textContent : '';

// Edit-in-place state (η.1) — `bubbleItem` is the item the detail bubble is
// currently showing; `editingItem` is non-null while the note modal is open in
// edit mode (opened from the bubble's edit button instead of a fresh selection).
let bubbleItem = null;
let editingItem = null;

// Reading-progress footer (δ.2).
const rpfChapter = document.getElementById('rpfChapter');
const rpfPosition = document.getElementById('rpfPosition');
const rpfPercent = document.getElementById('rpfPercent');

// section.href → real chapter label, walked from view.book.toc once the
// EPUB opens. Falls back to section.id / href when TOC is incomplete (δ.3).
const _chapterLabelByHref = new Map();

// ζ.5 — TOC ancestry. ``_chapterEntries`` is the flat list of "chapter-
// level" TOC entries (heuristic: depth 1 if Parts exist at depth 0, else
// depth 0). ``_chapterIndexByHref`` maps every section.href in a chapter's
// subtree → that chapter's index in the flat list. Used by the progress
// footer to show "第 X / Y 章" and the right chapter title even when
// foliate-js's deepest tocItem is a sub-heading like "支柱一：身分".
let _chapterEntries = [];
const _chapterIndexByHref = new Map();

let currentSet = null;       // 畫面上的那一份：serverSet ＋ 待送清單（見 showServerSet）
// ADR-072：serverSet 是伺服器的最新一份（離線時是裝置上的副本）。新增不直接寫伺服器，
// 先排進這台裝置上的待送清單（static/robin_annotation_queue.js），畫面上疊在 serverSet 上。
let serverSet = null;
const annQueue = window.robinAnnotationQueue || null;
let bookVersionHash = document.body.dataset.bookVersionHash || '';
let currentChapter = '';     // section.id or section.href, follows relocate
let lastSelection = null;    // { cfi, text, range }

const SIDEBAR_KEY = 'bookReaderSidebarOpen';
const TOC_SIDEBAR_KEY = 'bookReaderTocSidebarOpen';

// TOC sidebar — populated from ``_chapterEntries`` once view.book.toc is
// walked. Highlights the chapter that contains the current reading position.
const tocSidebar = document.getElementById('toc-sidebar');
const tocToggle = document.getElementById('tocToggle');
const tocClose = document.getElementById('tocClose');
const tocList = document.getElementById('toc-list');
let _currentChapterIdx = -1;

function renderTocSidebar() {
  if (!tocList) return;
  tocList.innerHTML = '';
  if (!_chapterEntries || _chapterEntries.length === 0) {
    const empty = document.createElement('div');
    empty.className = 'empty';
    empty.textContent = '這本書沒有可顯示的目錄。';
    tocList.appendChild(empty);
    return;
  }
  _chapterEntries.forEach((entry, idx) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'toc-item';
    btn.dataset.idx = String(idx);
    const num = document.createElement('span');
    num.className = 'toc-num';
    num.textContent = String(idx + 1).padStart(2, '0');
    const label = document.createElement('span');
    label.className = 'toc-label';
    label.textContent = (entry.label || entry.href || `Chapter ${idx + 1}`).trim();
    btn.appendChild(num);
    btn.appendChild(label);
    btn.addEventListener('click', async () => {
      const href = entry.href;
      if (!href) return;
      setTocSidebarOpen(false);
      try {
        await view.goTo(href);
      } catch (err) {
        console.warn('toc: goTo failed', href, err);
      }
    });
    tocList.appendChild(btn);
  });
  updateTocCurrent(_currentChapterIdx);
}

function updateTocCurrent(idx) {
  _currentChapterIdx = idx;
  if (!tocList) return;
  const items = tocList.querySelectorAll('.toc-item');
  items.forEach((el) => {
    const i = Number(el.dataset.idx);
    if (i === idx) {
      el.classList.add('is-current');
      el.setAttribute('aria-current', 'true');
    } else {
      el.classList.remove('is-current');
      el.removeAttribute('aria-current');
    }
  });
  // Scroll the current chapter into view if the sidebar is open.
  if (tocSidebar && !tocSidebar.hidden) {
    const cur = tocList.querySelector('.toc-item.is-current');
    if (cur && typeof cur.scrollIntoView === 'function') {
      cur.scrollIntoView({ block: 'nearest' });
    }
  }
}

function setTocSidebarOpen(open) {
  if (!tocSidebar || !tocToggle) return;
  tocSidebar.hidden = !open;
  tocToggle.setAttribute('aria-pressed', open ? 'true' : 'false');
  localStorage.setItem(TOC_SIDEBAR_KEY, open ? '1' : '0');
  if (open) updateTocCurrent(_currentChapterIdx);
}

// ── Typography controls (修修 2026-08-29) ────────────────────────────────────
const fontSmallerBtn = document.getElementById('fontSmaller');
const fontLargerBtn = document.getElementById('fontLarger');
const fontSizeLabel = document.getElementById('fontSizeLabel');
const fontFamilySel = document.getElementById('fontFamily');

function renderTypeControls() {
  const pct = readFontSize();
  const idx = FONT_STEPS.indexOf(pct);
  if (fontSizeLabel) fontSizeLabel.textContent = pct + '%';
  if (fontSmallerBtn) fontSmallerBtn.disabled = idx <= 0;
  if (fontLargerBtn) fontLargerBtn.disabled = idx >= FONT_STEPS.length - 1;
}

function stepFontSize(delta) {
  const idx = FONT_STEPS.indexOf(readFontSize());
  const next = FONT_STEPS[Math.min(FONT_STEPS.length - 1, Math.max(0, idx + delta))];
  localStorage.setItem(FONT_SIZE_KEY, String(next));
  renderTypeControls();
  pushReaderStyles();
  applyColumns();   // 欄寬上限跟著字級走（maxInlineSizeFor）
}

function buildFontPicker() {
  if (!fontFamilySel) return;
  const cur = readFontFamily();
  fontFamilySel.textContent = '';
  FONTS.forEach((f) => {
    const opt = document.createElement('option');
    opt.value = f.id;
    // 沒安裝的字型不假裝可選 — 標示出來並停用，避免「選了沒反應」
    const ok = fontIsAvailable(f);
    opt.textContent = ok ? f.label : f.label + '（未安裝）';
    opt.disabled = !ok;
    if (f.id === cur) opt.selected = true;
    fontFamilySel.appendChild(opt);
  });
}

if (fontSmallerBtn) fontSmallerBtn.addEventListener('click', () => stepFontSize(-1));
if (fontLargerBtn) fontLargerBtn.addEventListener('click', () => stepFontSize(1));
if (fontFamilySel) {
  fontFamilySel.addEventListener('change', () => {
    localStorage.setItem(FONT_FAMILY_KEY, fontFamilySel.value);
    pushReaderStyles();
  });
}
renderTypeControls();
// Font availability is only knowable once the font set has settled; ready is
// already resolved on a warm load, so this covers both paths.
if (document.fonts && document.fonts.ready && typeof document.fonts.ready.then === 'function') {
  document.fonts.ready.then(buildFontPicker).catch(buildFontPicker);
} else {
  buildFontPicker();
}

if (tocToggle) {
  tocToggle.addEventListener('click', () => {
    setTocSidebarOpen(tocSidebar.hidden);
  });
}
if (tocClose) {
  tocClose.addEventListener('click', () => setTocSidebarOpen(false));
}

// ── Helpers ──────────────────────────────────────────────────────────────────

function nowIso() {
  // Match shared.schemas.annotations._now_iso() format: ISO-8601 with seconds + Z.
  return new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
}

// kind 'error'（預設，紅底）是某個動作沒成功；'info'（墨色底）只是告知狀態；
// 'ok' 是成功訊息（例如補英文原檔成功）。
function showToast(message, ms = 3500, kind = 'error') {
  toast.textContent = message;
  toast.classList.toggle('info', kind === 'info');
  toast.classList.toggle('is-ok', kind === 'ok');
  toast.classList.add('show');
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => toast.classList.remove('show'), ms);
}

function emptyAnnotationSet() {
  // ADR-021 §1 v3 shape. Action handlers (actionHighlight / submitNote / etc.) build
  // items with the v3 field set — notably `text` on highlights — which V2 schemas
  // reject as extra_forbidden. For books that already had annotations on disk this
  // didn't surface because the server returns v3 on GET; but for a freshly imported
  // book the 404 path runs here, and the first save would 422. Stay v3 throughout.
  return {
    schema_version: 3,
    slug: BOOK_ID,
    book_id: BOOK_ID,
    book_version_hash: bookVersionHash,
    items: [],
    updated_at: nowIso(),
    last_synced_at: null,
  };
}

function showServerSet(set) {
  serverSet = set;
  if (!Array.isArray(serverSet.items)) serverSet.items = [];
  currentSet = annQueue ? annQueue.overlay(BOOK_ID, serverSet) : serverSet;
}

async function fetchBookMetadata() {
  try {
    const r = await apiFetch(`/robin/api/books/${encodeURIComponent(BOOK_ID)}`);
    if (!r.ok) return;
    const meta = await r.json();
    if (meta.book_version_hash) bookVersionHash = meta.book_version_hash;
    applyIngestState({
      ingest_status: typeof meta.ingest_status === 'string' ? meta.ingest_status : 'never',
    });
  } catch (err) {
    console.warn('book metadata fetch failed', err);
  }
}

// `annotationsLoaded` — currentSet 的底稿（serverSet）是否真的來自伺服器的現況。
// 不是的話（載入失敗、或離線時拿到裝置上的副本），網路恢復時要重抓一次。
// ADR-072 之後閱讀器不再整份覆寫（以前的 persistSet）：新增與修改都是逐筆送到
// /annotations/ops，伺服器套在檔案當下的內容上，所以底稿是舊的或空的也蓋不掉別人
// 寫的；修改帶著當初看到的版本，底稿太舊會變成「別處也改過」，交給使用者決定。
let annotationsLoaded = false;

// ── 離線閱讀（修修 2026-12-20，階段二）────────────────────────────────────────
// 書一打開就存到這台裝置（static/robin_offline.js 的 keepBook），之後沒有網路也能
// 讀；離線時頁面、書檔與既有標註由 service worker（static/robin_sw.js）從裝置上的
// 副本提供。這一階段離線時只能讀：劃線和筆記要連上網路才能存（階段三）。
//
// `annotationsFromDevice` — 畫面上的標註來自裝置上的副本，不是伺服器的現況。
let annotationsFromDevice = false;

async function keepThisBookOffline() {
  const offline = window.robinOffline;
  if (!offline || !offline.supported || authExpired) return;
  const result = await offline.keepBook(BOOK_ID);
  if (result.status === 'saved' && result.firstTime) {
    showToast('這本書已存到這台裝置，沒有網路也能讀', 3500, 'info');
  } else if (result.status === 'failed' && result.reason === 'quota') {
    showToast('這台裝置的空間不夠，這本書沒辦法存下來離線讀');
  } else if (result.status === 'failed') {
    console.warn('offline reading: could not keep this book on the device', result.reason);
  }
}

// 網路回來了：先把離線時排著的劃線和筆記送出去（ADR-072 Fork C1），再把標註換成
// 伺服器的現況（之後才能修改），並把離線時沒存成的檔案補齊。
window.addEventListener('online', async () => {
  await syncPending();
  if (!annotationsLoaded && (await fetchAnnotations())) renderAllExisting();
  keepThisBookOffline();
});

async function fetchAnnotations() {
  // Returns true when currentSet now mirrors the server.
  try {
    const r = await apiFetch(`/robin/api/books/${encodeURIComponent(BOOK_ID)}/annotations`);
    if (!r.ok) {
      if (!currentSet) showServerSet(emptyAnnotationSet());
      return false;
    }
    showServerSet(await r.json());
    // 離線（或訊號很差）時 service worker 會從裝置上的副本回答，並加上這個標頭
    // （static/robin_sw.js）。那一份只拿來顯示；它不是伺服器的現況，不能當作
    // 整份覆寫的底稿。
    annotationsFromDevice = r.headers.get('X-Robin-Offline') === '1';
    annotationsLoaded = !annotationsFromDevice;
    return annotationsLoaded;
  } catch (err) {
    console.warn('annotations fetch failed', err);
    if (!currentSet) showServerSet(emptyAnnotationSet());
    return false;
  }
}

// ADR-044 §B8 — surface Syncthing conflict copies of this book's annotation
// file (VPS Robin write vs mobile Obsidian edit) so the user merges them
// manually, instead of the divergence being silently dropped.
function renderConflictBanner() {
  const banner = document.getElementById('conflictBanner');
  if (!banner) return;
  const conflicts = currentSet && Array.isArray(currentSet.conflicts)
    ? currentSet.conflicts
    : [];
  if (conflicts.length === 0) {
    banner.hidden = true;
    return;
  }
  const textEl = document.getElementById('conflictBannerText');
  if (textEl) {
    const devices = [...new Set(conflicts.map((c) => c.device))].join('、');
    textEl.textContent =
      `偵測到 ${conflicts.length} 個同步衝突檔（${devices}）—— 此來源的標註在不同裝置上分歧，`
      + '請到 KB/Annotations 手動合併。新標註仍會存進主檔。';
  }
  banner.hidden = false;
}

// ADR-021 §1: ``comment`` (v2) was renamed to ``reflection`` (v3). Treat them as
// equivalent here so a v3 GET round-trip renders the sidebar + chapter overlays
// without any wire-format change on the popup write path.
function isReflection(item) {
  return item.type === 'reflection' || item.type === 'comment';
}

function renderHighlight(item) {
  // Best-effort: invalid CFI throws; bump the broken counter and move on.
  let color = ANN_HIGHLIGHT_COLOR;
  if (item.type === 'annotation') color = ANN_NOTE_COLOR;
  try {
    view.addAnnotation({ value: item.cfi || item.cfi_anchor, color });
    return true;
  } catch (err) {
    console.debug('addAnnotation failed for cfi', item.cfi || item.cfi_anchor, err);
    return false;
  }
}

function renderAllExisting() {
  let broken = 0;
  if (!currentSet || !Array.isArray(currentSet.items)) return broken;
  for (const item of currentSet.items) {
    if (item.type === 'highlight' || item.type === 'annotation') {
      if (!renderHighlight(item)) broken += 1;
    }
    // θ.1（修修 2026-06-10）：反思是章節層級，不再畫段落 overlay —
    // legacy item 的 cfi_anchor 資料保留，只是不渲染。反思入口在側欄。
  }
  rebuildCommentsSidebar();
  return broken;
}

function rebuildCommentsSidebar() {
  if (!currentSet) return;
  // v3 ``reflection`` + legacy v2 ``comment`` both feed the chapter-reflection sidebar.
  const comments = currentSet.items.filter(isReflection);
  commentsList.innerHTML = '';
  if (comments.length === 0) {
    const empty = document.createElement('div');
    empty.className = 'empty';
    empty.textContent = '尚無反思。點上方「+ 新增」選擇章節，寫下這一章的長段思考。';
    commentsList.appendChild(empty);
    return;
  }
  for (const c of comments) {
    const card = document.createElement('div');
    card.className = 'comment-card';
    card.tabIndex = 0;
    card.setAttribute('role', 'button');

    const chap = document.createElement('div');
    chap.className = 'chap';
    // δ.3 / ε.3 — robust chapter label lookup tries multiple href key shapes
    // (full path / basename / decoded) before falling back to the raw ref.
    chap.textContent = _labelForChapterRef(c.chapter_ref);
    card.appendChild(chap);

    const preview = document.createElement('div');
    preview.className = 'preview';
    const body = c.body || '';
    // ε.4 — sidebar always shows the same fixed-length preview; the full
    // body lives behind the click → modal. The previous toggle-in-place
    // pattern made the card grow unboundedly inside the 360-px sidebar.
    preview.textContent = body.length > 80 ? `${body.slice(0, 80)}…` : body;
    card.appendChild(preview);

    const open = () => openReflectionModal(c);
    card.addEventListener('click', open);
    card.addEventListener('keydown', e => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        open();
      }
    });
    commentsList.appendChild(card);
  }
}

// ε.4 — reflection full-text viewer. Sidebar cards now open this modal on
// click; the previous inline expand is replaced because a multi-paragraph
// reflection is unreadable in the 360-px sidebar width.
const reflectionModal = document.getElementById('reflection-modal');
const reflectionModalChapter = document.getElementById('reflectionModalChapter');
const reflectionModalTime = document.getElementById('reflectionModalTime');
const reflectionModalBody = document.getElementById('reflectionModalBody');
const reflectionModalEdit = document.getElementById('reflectionModalEdit');

// θ.1 — the viewer is now also the reflection edit entry point（反思沒有
// 段落 overlay 了，bubble 編輯路徑到不了它）。
let reflectionModalItem = null;

function openReflectionModal(item) {
  if (!reflectionModal) return;
  reflectionModalItem = item;
  reflectionModalChapter.textContent = _labelForChapterRef(item.chapter_ref);
  reflectionModalTime.textContent = item.created_at || '';
  reflectionModalBody.textContent = item.body || '';
  reflectionModal.showModal();
}

if (reflectionModalEdit) {
  reflectionModalEdit.addEventListener('click', () => {
    if (!reflectionModalItem) return;
    const item = reflectionModalItem;
    reflectionModal.close('edit');
    openEditModal(item);
  });
}

// δ.3 / ε.3 — walk view.book.toc (recursive children) and build a href →
// label map. EPUB TOC hrefs and spine section hrefs frequently disagree on
// directory prefix (TOC uses paths relative to the OPF, spine sections may
// be absolute or include the OEBPS/ prefix), so we index three keys per
// TOC entry: the bare path, the basename, and the percent-decoded path.
// Lookup tries full path → basename → decoded path before giving up.
function _hrefKeys(rawHref) {
  if (!rawHref) return [];
  const bare = rawHref.split('#')[0];
  const keys = new Set([bare]);
  // Strip leading directory segments → basename. Tolerates both / and \.
  const base = bare.split(/[\\/]/).pop();
  if (base) keys.add(base);
  // Some EPUBs URL-encode TOC hrefs but spine sections come back decoded.
  try {
    const decoded = decodeURIComponent(bare);
    keys.add(decoded);
    const decodedBase = decoded.split(/[\\/]/).pop();
    if (decodedBase) keys.add(decodedBase);
  } catch (_) { /* invalid % escape — ignore */ }
  return [...keys];
}

function _buildChapterLabelMap() {
  _chapterLabelByHref.clear();
  _chapterEntries = [];
  _chapterIndexByHref.clear();
  if (!view.book || !view.book.toc) return;

  // First pass: build the flat "chapter level" list.
  // Heuristic: if any depth-0 entry has children, treat depth-0 as Parts
  // and depth-1 as Chapters. Otherwise depth-0 IS the chapter level.
  const top = view.book.toc;
  const hasParts = top.some(e => e.subitems && e.subitems.length);
  const chapterDepth = hasParts ? 1 : 0;

  const collectChapterEntries = (entries, depth) => {
    for (const entry of entries || []) {
      if (depth === chapterDepth) _chapterEntries.push(entry);
      if (entry.subitems && entry.subitems.length) {
        collectChapterEntries(entry.subitems, depth + 1);
      }
    }
  };
  collectChapterEntries(top, 0);

  // Second pass: full label map (deepest-leaf-first-wins for backward
  // compat with the inline reflection-card title), AND href → chapter
  // index map (every href in a chapter's subtree maps to that chapter).
  const walkLabel = (entries) => {
    for (const entry of entries || []) {
      if (entry.href && entry.label) {
        const label = entry.label.trim();
        for (const key of _hrefKeys(entry.href)) {
          if (!_chapterLabelByHref.has(key)) _chapterLabelByHref.set(key, label);
        }
      }
      if (entry.subitems && entry.subitems.length) walkLabel(entry.subitems);
    }
  };
  walkLabel(top);

  _chapterEntries.forEach((chapter, chapterIdx) => {
    const collectHrefs = (entry) => {
      if (entry.href) {
        for (const key of _hrefKeys(entry.href)) {
          if (!_chapterIndexByHref.has(key)) _chapterIndexByHref.set(key, chapterIdx);
        }
      }
      if (entry.subitems) entry.subitems.forEach(collectHrefs);
    };
    collectHrefs(chapter);
  });

  // Diagnostic — surfaces in browser console when TOC matching fails so
  // the failure mode is visible without re-running the build.
  console.debug(
    'chapter label map built',
    {
      labels: _chapterLabelByHref.size,
      chapters: _chapterEntries.length,
      hasParts,
      chapterDepth,
      chapter_titles: _chapterEntries.map(c => c.label),
    },
  );
}

// ζ.5 — given the current relocate detail, find which chapter the user is
// in. Walks up tocItem ancestry by matching href to ``_chapterIndexByHref``.
function _resolveCurrentChapter(detail) {
  // Try the deepest tocItem first; fall back to the section href via the
  // index map.
  const candidates = [];
  if (detail.tocItem && detail.tocItem.href) candidates.push(detail.tocItem.href);
  if (view.book && view.book.sections && detail.section
      && typeof detail.section.current === 'number') {
    const sec = view.book.sections[detail.section.current];
    if (sec && sec.href) candidates.push(sec.href);
    if (sec && sec.id) candidates.push(sec.id);
  }
  for (const href of candidates) {
    for (const key of _hrefKeys(href)) {
      if (_chapterIndexByHref.has(key)) {
        const idx = _chapterIndexByHref.get(key);
        return { idx, entry: _chapterEntries[idx] };
      }
    }
  }
  return null;
}

function _chapterLabelFor(section, idx) {
  for (const key of _hrefKeys(section.href || section.id || '')) {
    if (_chapterLabelByHref.has(key)) return _chapterLabelByHref.get(key);
  }
  return section.label || section.id || section.href || `Section ${idx + 1}`;
}

function _labelForChapterRef(rawRef) {
  for (const key of _hrefKeys(rawRef || '')) {
    if (_chapterLabelByHref.has(key)) return _chapterLabelByHref.get(key);
  }
  return rawRef || '(無章節)';
}

function populateChapterSelect() {
  // ζ.2 — list only TOC chapter-level entries (skip spine sections that
  // don't correspond to a TOC chapter, like sub-heading anchors or back
  // matter without a TOC entry). Falls back to all sections when TOC
  // resolution failed (rare but defensive).
  commentChapter.innerHTML = '';
  if (_chapterEntries.length > 0) {
    _chapterEntries.forEach((chapter) => {
      const opt = document.createElement('option');
      opt.value = (chapter.href || '').split('#')[0];
      opt.textContent = (chapter.label || chapter.href || 'Chapter').trim();
      commentChapter.appendChild(opt);
    });
  } else if (view.book && view.book.sections) {
    view.book.sections.forEach((section, idx) => {
      const opt = document.createElement('option');
      const ref = section.id || section.href || `section-${idx}`;
      opt.value = ref;
      opt.textContent = _chapterLabelFor(section, idx);
      commentChapter.appendChild(opt);
    });
  }

  // Pre-select the chapter the user is currently reading. ``currentChapter``
  // tracks the section href, but the dropdown values are TOC chapter hrefs
  // — match them via the chapter index map.
  if (currentChapter) {
    let matchedHref = null;
    for (const key of _hrefKeys(currentChapter)) {
      if (_chapterIndexByHref.has(key)) {
        const idx = _chapterIndexByHref.get(key);
        const ch = _chapterEntries[idx];
        if (ch && ch.href) { matchedHref = ch.href.split('#')[0]; break; }
      }
    }
    if (matchedHref) commentChapter.value = matchedHref;
    else commentChapter.value = currentChapter;
  }
}

// ── Selection capture ────────────────────────────────────────────────────────
//
// foliate-js fires `load` on `view` with `detail: { doc, index }` each time a
// section's iframe loads. We attach a `pointerup` listener to the doc to
// catch fresh text selections, then position the popup near the selection
// using the iframe's getBoundingClientRect plus the range's client rect.

function hidePopup() {
  popup.hidden = true;
}

// 修修 2026-12-16（電子閱讀器，Android Chrome 實機回報）: 觸控選字時瀏覽器會在選取
// 範圍旁邊畫自己的選取工具列（複製／分享／全選…），正好蓋住我們浮在選取範圍上方的
// 螢光／註解，兩顆按鈕按不到。原生工具列跟著選取範圍走，所以觸控／手寫筆的選取
// 改把選單停靠在畫面最下緣（CSS `.ann-popup.is-docked`）。滑鼠選取沒有這條工具列，
// 維持浮在選取範圍旁邊。
//
// 用「做出這次選取的那支指標」判斷，而不是螢幕寬度：電子閱讀器 / 平板的寬度落在
// 桌機版面（> 768px），但輸入是手指。`selectionPointerType` 由章節 iframe 的
// pointerdown 記錄；長按選字雖然以 pointercancel 收尾，pointerdown 仍會先送達
// （下方 attachSelectionListener 的 pointerDown 旗標靠的是同一件事）。
let selectionPointerType = '';
const coarsePointerMQ = window.matchMedia('(pointer: coarse)');

function shouldDockPopup() {
  if (selectionPointerType === 'mouse') return false;
  if (selectionPointerType === 'touch' || selectionPointerType === 'pen') return true;
  // 還沒看過任何指標事件（例如鍵盤選取）— 跟著裝置的主要輸入方式走。
  return coarsePointerMQ.matches;
}

function showPopup(rect) {
  const docked = shouldDockPopup();
  popup.classList.toggle('is-docked', docked);
  popup.hidden = false;
  if (docked) {
    // CSS 把它釘在下緣；清掉上一次浮動定位留下的 inline 座標。
    popup.style.left = '';
    popup.style.top = '';
    // 標註內容泡泡也住在畫面下方 — 新的選取取代它，兩者不疊在一起。
    hideAnnotationBubble();
    return;
  }
  // rect is in viewport coords. Place popup just above the selection's top
  // edge; if there's no room, drop to below.
  const popW = popup.offsetWidth || 200;
  const popH = popup.offsetHeight || 40;
  let left = rect.left + rect.width / 2 - popW / 2;
  let top = rect.top - popH - 8;
  if (top < 8) top = rect.bottom + 8;
  left = Math.max(8, Math.min(left, window.innerWidth - popW - 8));
  popup.style.left = `${left}px`;
  popup.style.top = `${top}px`;
}

function getRendererSectionIndex(doc) {
  // The renderer keeps a list of mounted contents with { index, doc }. We
  // reverse-lookup the index for `getCFI(index, range)`.
  if (!view.renderer || typeof view.renderer.getContents !== 'function') return -1;
  const list = view.renderer.getContents();
  const found = list.find(c => c.doc === doc);
  return found ? found.index : -1;
}

function attachSelectionListener(doc) {
  // Is a pointer currently down in this doc? A mouse drag fires selectionchange
  // continuously while the user is still choosing the range — we let pointerup
  // handle that case. Touch long-press ends in pointercancel (the OS selection UI
  // takes the gesture over), which is exactly why pointerup alone missed it.
  let pointerDown = false;
  const pointerEnded = () => { pointerDown = false; };
  doc.addEventListener('pointerdown', e => {
    pointerDown = true;
    if (e.pointerType) selectionPointerType = e.pointerType;   // see shouldDockPopup
  }, { passive: true });
  doc.addEventListener('pointercancel', pointerEnded, { passive: true });
  doc.addEventListener('touchend', pointerEnded, { passive: true });
  doc.addEventListener('pointerup', () => {
    pointerDown = false;
    // Defer slightly so the selection settles after the pointerup default.
    setTimeout(() => onIframePointerUp(doc), 0);
  });
  // 修修 2026-08-29 (手機): a long-press selection never delivers a pointerup to
  // the document — the gesture is consumed by the OS selection UI — so on a phone
  // the 螢光/註解 popup simply never appeared (實測: selection 有了、popup 仍 hidden).
  // selectionchange fires for touch, mouse AND handle-dragging, so it covers every
  // way a selection can settle. Debounced: dragging a selection handle fires it
  // continuously, and we only want the popup once the selection stops moving.
  let selTimer = null;
  doc.addEventListener('selectionchange', () => {
    if (selTimer) clearTimeout(selTimer);
    selTimer = setTimeout(() => {
      selTimer = null;
      if (pointerDown) return;   // still dragging — pointerup will finish the job
      onIframePointerUp(doc);
    }, 250);
  });
}

function onIframePointerUp(doc) {
  const sel = doc.getSelection();
  if (!sel || sel.rangeCount === 0 || sel.isCollapsed) {
    hidePopup();
    lastSelection = null;
    return;
  }
  const range = sel.getRangeAt(0);
  const text = sel.toString().trim();
  if (!text) {
    hidePopup();
    lastSelection = null;
    return;
  }
  const index = getRendererSectionIndex(doc);
  let cfi = '';
  try {
    cfi = view.getCFI(index, range);
  } catch (err) {
    console.warn('getCFI failed', err);
  }
  lastSelection = { cfi, text, range };

  // Convert range rect (iframe-local) to viewport coords by adding the
  // iframe's getBoundingClientRect. paginator.js mounts iframes inside its
  // shadow DOM, so we walk up doc.defaultView.frameElement if present.
  let rect = range.getBoundingClientRect();
  const frame = doc.defaultView && doc.defaultView.frameElement;
  if (frame) {
    const fRect = frame.getBoundingClientRect();
    rect = {
      left: rect.left + fRect.left,
      top: rect.top + fRect.top,
      right: rect.right + fRect.left,
      bottom: rect.bottom + fRect.top,
      width: rect.width,
      height: rect.height,
    };
  }
  showPopup(rect);
}

// Hide popup when clicking elsewhere on the host page.
document.addEventListener('pointerdown', e => {
  if (popup.hidden) return;
  if (popup.contains(e.target)) return;
  hidePopup();
});

// ── Action handlers (H / A / C) ─────────────────────────────────────────────

// ADR-072 D5：寫入（新增或修改）先排進這台裝置上的待送清單（同步寫入），畫面立即
// 更新，再試著送出。回傳 true 表示已經存在這台裝置上 —— 對話框可以關了，現在連不上
// 也不會丟。閱讀器不再整份覆寫：連線、離線、別台裝置剛改過，都走這一條路。
function queueWrite(write) {
  if (!annQueue) {
    showToast('缺少存檔用的程式，這一筆沒有存下來，請重新整理後再試');
    return false;
  }
  try {
    write();
  } catch (err) {
    console.error('annotation queue write failed', err);
    showToast('這台裝置的空間不夠，這一筆沒有存下來');
    return false;
  }
  afterQueueChange();
  return true;
}

function afterQueueChange() {
  showServerSet(serverSet || emptyAnnotationSet());
  updatePendingIndicator();
  syncPending();
}

function appendItem(item) {
  return queueWrite(() => annQueue.enqueueAdd(BOOK_ID, item));
}

// 「待同步 N 筆」（ADR-072 D6）：清單上還有東西就顯示在底部進度列，送完就消失。
const rpfPending = document.getElementById('rpfPending');
const rpfPendingSep = document.getElementById('rpfPendingSep');

function updatePendingIndicator() {
  if (!rpfPending) return;
  const n = annQueue ? annQueue.count(BOOK_ID) : 0;
  rpfPending.hidden = n === 0;
  if (rpfPendingSep) rpfPendingSep.hidden = n === 0;
  rpfPending.textContent = n ? `待同步 ${n} 筆` : '';
}

// 送出待送清單（ADR-072 Fork C1：開書、網路恢復、每次新增之後）。送到之後，伺服器
// 回來的那一份就是新的 serverSet —— 別台裝置剛劃的線也一起出現。
let rejectedNoticeShown = false;
let ambiguousNoticeShown = false;
// 清單上有沒能立刻送出的（離線、登入過期）。這些補送成功時告訴使用者一聲；連線時
// 每劃一條線就送一次，那種不必講。
let backlog = false;

async function syncPending() {
  if (!annQueue) return;
  const result = await annQueue.flush(BOOK_ID);
  if (result.status === 'signed-out') markAuthExpired();
  if (result.annotations) {
    showServerSet(result.annotations);
    annotationsFromDevice = false;
    annotationsLoaded = true;
    renderAllExisting();
    renderConflictBanner();
  }
  updatePendingIndicator();
  if (result.sent > 0 && backlog) {
    showToast(`存在這台裝置上的 ${result.sent} 筆劃線與筆記已經送出`, 3500, 'info');
  }
  backlog = result.remaining > 0;
  if (result.rejected > 0 && !rejectedNoticeShown) {
    rejectedNoticeShown = true;
    showToast(`有 ${result.rejected} 筆標註伺服器不收，先留在這台裝置上`, 6000);
  }
  if (result.ambiguous > 0 && !ambiguousNoticeShown) {
    ambiguousNoticeShown = true;
    showToast(`有 ${result.ambiguous} 筆修改在伺服器上對到不只一則標註，沒辦法套用，先留在這台裝置上`, 6000);
  }
  maybeAskConflict();
}

async function actionHighlight() {
  if (!lastSelection || !lastSelection.cfi) {
    showToast('找不到選取位置');
    return;
  }
  const ts = nowIso();
  const item = {
    type: 'highlight',
    cfi: lastSelection.cfi,
    text_excerpt: lastSelection.text,
    book_version_hash: bookVersionHash,
    text: lastSelection.text,
    created_at: ts,
    modified_at: ts,
  };
  hidePopup();
  try { view.addAnnotation({ value: item.cfi, color: ANN_HIGHLIGHT_COLOR }); } catch (_) { /* ignore */ }
  // 沒存下來就把剛畫上去的螢光拿掉：畫面上看得到的，一定是存在某處的。
  if (!appendItem(item)) {
    try { view.deleteAnnotation({ value: item.cfi }); } catch (_) { /* ignore */ }
  }
}

// 註解對話框開著的期間，它要附在哪一段文字上。開的當下就記下來，不在按「儲存」時
// 才回頭讀 lastSelection：章節 iframe 只要送出一次「選取已收合」的 selectionchange
// （鍵盤彈出、翻頁、草稿還原時根本沒有選取），lastSelection 就被清成 null，打好的
// 註解會卡在「找不到選取位置」存不進去（2026-12-19 還原草稿時實測到）。
let noteTarget = null;   // { cfi, text }

function openNoteModal() {
  if (!lastSelection || !lastSelection.cfi) {
    showToast('找不到選取位置');
    return;
  }
  noteTarget = { cfi: lastSelection.cfi, text: lastSelection.text };
  noteExcerpt.textContent = noteTarget.text;
  noteText.value = '';
  hidePopup();
  noteModal.showModal();
  setTimeout(() => noteText.focus(), 0);
}

async function submitNote() {
  const note = noteText.value.trim();
  if (resolvingConflict) return submitConflict(note);
  if (!note) {
    showToast('請輸入註解內容');
    return false;
  }
  if (editingItem) return submitNoteEdit(note);
  if (!noteTarget || !noteTarget.cfi) {
    showToast('找不到選取位置');
    return false;
  }
  const ts = nowIso();
  const item = {
    type: 'annotation',
    cfi: noteTarget.cfi,
    text_excerpt: noteTarget.text,
    note,
    book_version_hash: bookVersionHash,
    created_at: ts,
    modified_at: ts,
  };
  try { view.addAnnotation({ value: item.cfi, color: ANN_NOTE_COLOR }); } catch (_) { /* ignore */ }
  // Honest return: on a failed save the modal stays open so the typed note is
  // not silently discarded (2026-06-10 data-loss lesson).
  const ok = appendItem(item);
  if (!ok) {
    try { view.deleteAnnotation({ value: item.cfi }); } catch (_) { /* ignore */ }
  }
  return ok;
}

function itemKeyOf(item) {
  return annQueue ? annQueue.itemKey(item) : `${item.created_at}\u0000${item.cfi || item.cfi_anchor || item.chapter_ref || ''}`;
}

// η.1 — edit-in-place save. A highlight gaining a note becomes an annotation
// (v3 highlights have no note field), so its overlay is repainted in the
// annotation color.
// ADR-072 D4：修改排進待送清單，帶著使用者改的那一份（畫面上看到的）的
// modified_at。伺服器上那一筆在這期間被別處改過，就不套用，交給使用者決定
// （openConflictModal）。離線也能改。
async function submitNoteEdit(note) {
  const target = editingItem;
  const ts = nowIso();
  let updated;
  if (target.type === 'highlight') {
    updated = {
      type: 'annotation',
      schema_version: 3,
      cfi: target.cfi,
      text_excerpt: target.text_excerpt,
      book_version_hash: target.book_version_hash,
      note,
      speaker: target.speaker || '',
      created_at: target.created_at,
      modified_at: ts,
    };
  } else if (isReflection(target)) {
    updated = { ...target, body: note, modified_at: ts };
  } else {
    updated = { ...target, note, modified_at: ts };
  }
  if (!queueWrite(() => annQueue.enqueueEdit(BOOK_ID, target.modified_at, updated))) return false;
  if (target.type === 'highlight') {
    try {
      view.deleteAnnotation({ value: updated.cfi });
      view.addAnnotation({ value: updated.cfi, color: ANN_NOTE_COLOR });
    } catch (_) { /* ignore */ }
  }
  if (isReflection(target)) rebuildCommentsSidebar();
  return true;
}

// ── 別處也改過的那一則（ADR-072 Fork B1；切片三）────────────────────────────
// 修改送到伺服器時，那一則在別處也改過（conflict）或被刪掉了（missing）：伺服器不
// 套用，這台寫的留在待送清單上、畫面照樣顯示（robin_annotation_queue.js 的
// conflicts）。這裡沿用註解對話框讓使用者決定：文字框裡是這台寫的，上方列出另一個
// 版本；按「儲存」存下來的就是最後的版本。兩邊寫的字都不會無聲消失。
const noteLabel = document.getElementById('ann-note-label');
const NOTE_LABEL_DEFAULT = noteLabel ? noteLabel.textContent : '';
const noteOther = document.getElementById('ann-note-other');
const noteOtherWhy = document.getElementById('ann-note-other-why');
const noteOtherLabel = document.getElementById('ann-note-other-label');
const noteOtherText = document.getElementById('ann-note-other-text');
const noteOtherUse = document.getElementById('ann-note-other-use');

let resolvingConflict = null;     // annQueue.conflicts() 的一組，對話框開著時才有
const askedConflicts = new Set(); // 這次開書已經問過的（取消後不再自己跳出來）

function textOf(item) {
  if (!item) return '';
  return String((isReflection(item) ? item.body : item.note) || '').trim();
}

function formatWhen(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso || '';
  return d.toLocaleString('zh-TW', {
    month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
  });
}

// 伺服器說那一則不在了（missing）。conflict 一定附上伺服器上的版本；萬一沒有，也當作
// 不在了處理 —— 加回去，不拿一個不存在的版本當底。
function isGone(c) {
  return c.status === 'missing' || !c.current;
}

function conflictFor(item) {
  if (!annQueue || !item) return null;
  const key = itemKeyOf(item);
  return annQueue.conflicts(BOOK_ID).find(c => c.key === key) || null;
}

function openConflictModal(c) {
  askedConflicts.add(c.key);
  editingItem = null;
  noteTarget = null;
  resolvingConflict = c;
  const mine = c.mine;
  const kind = isReflection(mine) ? '反思' : '註解';
  const gone = isGone(c);
  if (noteModalTitle) noteModalTitle.textContent = gone ? `這則${kind}在別處被刪掉了` : `這則${kind}在別處也改過`;
  if (isReflection(mine)) {
    noteExcerpt.hidden = true;
    noteExcerpt.textContent = '';
  } else {
    noteExcerpt.hidden = false;
    noteExcerpt.textContent = mine.text_excerpt || '';
  }
  if (noteOther) {
    noteOther.hidden = false;
    noteOtherWhy.textContent = gone
      ? '下面是這台裝置上寫的。按「儲存」會把它加回去。'
      : '下面是這台裝置上寫的。改好後按「儲存」，存下來的就是最後的版本。';
    if (gone) {
      noteOtherLabel.textContent = '別處：已經刪掉了';
      noteOtherText.hidden = true;
      noteOtherText.textContent = '';
      noteOtherUse.textContent = '不要加回去';
    } else {
      const when = c.current && c.current.modified_at ? `（${formatWhen(c.current.modified_at)}）` : '';
      noteOtherLabel.textContent = `另一個版本${when}`;
      noteOtherText.hidden = false;
      noteOtherText.textContent = textOf(c.current) || '（只有螢光，沒有寫字）';
      noteOtherUse.textContent = '改用這個版本';
    }
  }
  if (noteLabel) noteLabel.textContent = '這台裝置上寫的';
  noteText.value = textOf(mine);
  hideAnnotationBubble();
  hidePopup();
  noteModal.returnValue = '';
  noteModal.showModal();
  setTimeout(() => noteText.focus(), 0);
}

// 有擱著的就問；別的對話框開著時不插隊，等它關了再問（見各對話框的 close）。
function maybeAskConflict() {
  if (!annQueue || document.querySelector('dialog[open]')) return;
  const next = annQueue.conflicts(BOOK_ID).find(c => !askedConflicts.has(c.key));
  if (next) openConflictModal(next);
}

function withText(item, text, ts) {
  if (isReflection(item)) return { ...item, body: text, modified_at: ts };
  return { ...item, type: 'annotation', note: text, modified_at: ts };
}

// 把決定寫進待送清單，然後重畫那一則：顏色可能變（別處的版本只有螢光），也可能
// 從畫面上拿掉（在別處被刪掉、而使用者決定不加回去）。
async function applyDecision(c, replacement) {
  const ok = await annQueue.resolve(BOOK_ID, c.key, replacement);
  if (!ok) {
    showToast('這台裝置的空間不夠，這一筆沒有存下來');
    return false;
  }
  // 決定好了：之後這一則若又在別處被改，要再問一次。
  askedConflicts.delete(c.key);
  afterQueueChange();
  const shown = currentSet.items.find(it => itemKeyOf(it) === c.key);
  const anchor = c.mine.cfi;
  if (anchor && !isReflection(c.mine)) {
    try {
      if (shown) renderHighlight(shown);
      else view.deleteAnnotation({ value: anchor });
    } catch (_) { /* ignore */ }
  }
  rebuildCommentsSidebar();
  return true;
}

async function submitConflict(note) {
  const c = resolvingConflict;
  const gone = isGone(c);
  if (!gone && note === textOf(c.current)) {
    // 跟另一個版本一樣：這台排著的修改拿掉就好，不必再送一次。
    return applyDecision(c, null);
  }
  if (!note) {
    showToast('請輸入註解內容');
    return false;
  }
  const item = withText(c.mine, note, nowIso());
  const replacement = gone
    ? { op: 'add', item }
    : { op: 'edit', base_modified_at: c.current.modified_at, item };
  return applyDecision(c, replacement);
}

if (noteOtherUse) {
  noteOtherUse.addEventListener('click', async () => {
    const c = resolvingConflict;
    if (!c) return;
    if (!isGone(c)) {
      noteText.value = textOf(c.current);
      noteText.focus();
      return;
    }
    // 會把這台寫的字刪掉，先確認。
    if (!window.confirm('確定不要加回去？這台裝置上寫的這一則會被刪掉。')) return;
    if (await applyDecision(c, null)) noteModal.close('discard');
  });
}

// η.1 — open the note modal in edit mode from the bubble's edit button.
// Reuses the same modal for all three item kinds; the reflection variant
// hides the excerpt strip (reflections carry no text_excerpt in v3).
function openEditModal(item) {
  const held = conflictFor(item);
  if (held) {
    openConflictModal(held);
    return;
  }
  editingItem = item;
  if (noteModalTitle) {
    noteModalTitle.textContent = item.type === 'highlight' ? '新增註解 · 為這段螢光加上想法'
      : isReflection(item) ? '編輯反思'
        : '編輯註解';
  }
  if (isReflection(item)) {
    noteExcerpt.hidden = true;
    noteExcerpt.textContent = '';
  } else {
    noteExcerpt.hidden = false;
    noteExcerpt.textContent = item.text_excerpt || '';
  }
  noteText.value = item.type === 'highlight' ? '' : (item.note || item.body || '');
  hideAnnotationBubble();
  noteModal.showModal();
  setTimeout(() => noteText.focus(), 0);
}

function openCommentModal() {
  populateChapterSelect();
  commentBody.value = '';
  hidePopup();
  commentModal.showModal();
  setTimeout(() => commentBody.focus(), 0);
}

async function submitComment() {
  const body = commentBody.value.trim();
  if (!body) {
    showToast('請輸入反思內容');
    return false;
  }
  const chapterRef = commentChapter.value || currentChapter || '';
  const ts = nowIso();
  const item = {
    // v3 wire name. ``comment`` was the v2 name — since #870 every set the
    // server hands out is v3, whose item union only accepts ``reflection``,
    // so posting ``comment`` 422s. isReflection() keeps reading both.
    // θ.1: reflections are chapter-level only — no paragraph anchor.
    type: 'reflection',
    chapter_ref: chapterRef,
    cfi_anchor: null,
    body,
    book_version_hash: bookVersionHash,
    created_at: ts,
    modified_at: ts,
  };
  const ok = appendItem(item);
  if (ok) rebuildCommentsSidebar();
  return ok;
}

// Popup button delegation
popup.addEventListener('click', e => {
  const btn = e.target.closest('button[data-action]');
  if (!btn) return;
  const action = btn.dataset.action;
  if (action === 'highlight') actionHighlight();
  else if (action === 'annotation') openNoteModal();
});

// η.1 — bubble edit button → note modal in edit mode.
if (annBubbleEdit) {
  annBubbleEdit.addEventListener('click', () => {
    if (bubbleItem) openEditModal(bubbleItem);
  });
}

// η.1 — whatever way the note modal closes (save / cancel / Escape), drop the
// edit state and restore the create-mode chrome so the next H/A flow is clean.
noteModal.addEventListener('close', () => {
  if (resolvingConflict) {
    const decided = noteModal.returnValue === 'save' || noteModal.returnValue === 'discard';
    if (!decided) showToast('這一則先留在這台裝置上，下次打開這本書會再問你', 4500, 'info');
    resolvingConflict = null;
    if (noteOther) noteOther.hidden = true;
    if (noteOtherText) noteOtherText.hidden = false;
  }
  if (noteLabel) noteLabel.textContent = NOTE_LABEL_DEFAULT;
  editingItem = null;
  noteTarget = null;
  if (noteModalTitle) noteModalTitle.textContent = NOTE_MODAL_DEFAULT_TITLE;
  noteExcerpt.hidden = false;
});
// 對話框關了，還有沒問過的擱著的那一則就接著問。
for (const dialog of [noteModal, commentModal, reflectionModal]) {
  if (dialog) dialog.addEventListener('close', () => setTimeout(maybeAskConflict, 0));
}

// ── 沒存完的註解／反思草稿（修修 2026-12-19，階段一）──────────────────────────
// 重新登入要重新載入頁面，開著的對話框會跟著消失；閱讀器休眠後頁面被系統回收也是
// 同樣下場。反思動輒幾百字，在電子紙的鍵盤上重打一次很痛。所以對話框裡還有字的
// 時候，在三個時機把它存進 localStorage：儲存失敗、按下重新登入、頁面被隱藏。
// 下次開這本書時把對話框原樣打開。對話框一關（存成功或使用者取消）草稿就清掉。
const DRAFT_KEY = `book-draft-${BOOK_ID}`;

function stashOpenDraft() {
  let draft = null;
  if (noteModal.open && noteText.value.trim()) {
    if (resolvingConflict) {
      draft = { kind: 'conflict', key: resolvingConflict.key, text: noteText.value };
    } else if (editingItem) {
      draft = {
        kind: 'edit',
        cfi: editingItem.cfi || editingItem.cfi_anchor || null,
        created_at: editingItem.created_at || null,
        text: noteText.value,
      };
    } else if (noteTarget && noteTarget.cfi) {
      draft = { kind: 'note', cfi: noteTarget.cfi, excerpt: noteTarget.text, text: noteText.value };
    }
  } else if (commentModal.open && commentBody.value.trim()) {
    draft = { kind: 'reflection', chapter: commentChapter.value, text: commentBody.value };
  }
  if (!draft) return;
  try { localStorage.setItem(DRAFT_KEY, JSON.stringify(draft)); } catch (_) { /* quota — non-fatal */ }
}

function clearDraft() {
  try { localStorage.removeItem(DRAFT_KEY); } catch (_) { /* ignore */ }
}

function restoreDraft() {
  let d = null;
  try { d = JSON.parse(localStorage.getItem(DRAFT_KEY) || 'null'); } catch (_) { d = null; }
  if (!d || typeof d.text !== 'string' || !d.text.trim()) return;
  if (d.kind === 'reflection') {
    openCommentModal();
    if (d.chapter) commentChapter.value = d.chapter;
    commentBody.value = d.text;
  } else if (d.kind === 'conflict') {
    const c = annQueue && annQueue.conflicts(BOOK_ID).find(x => x.key === d.key);
    if (!c) return;                          // 已經決定過了
    openConflictModal(c);
    noteText.value = d.text;
  } else if (d.kind === 'edit') {
    const item = currentSet && currentSet.items.find(it =>
      (it.cfi || it.cfi_anchor || null) === d.cfi && (it.created_at || null) === d.created_at);
    if (!item) return;                       // 那一筆已經不在了 — 草稿無處可接，留著不動
    openEditModal(item);
    noteText.value = d.text;
  } else if (d.kind === 'note' && d.cfi) {
    lastSelection = { cfi: d.cfi, text: d.excerpt || '', range: null };
    openNoteModal();
    noteText.value = d.text;
  }
}

noteModal.addEventListener('close', clearDraft);
commentModal.addEventListener('close', clearDraft);
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'hidden') stashOpenDraft();
});

if (authReloginBtn) {
  authReloginBtn.addEventListener('click', () => {
    stashOpenDraft();
    // 最新的閱讀位置寫進本機快照，回來時 fetchProgress 會挑比較新的那一份。
    if (pendingProgress) writeProgressCache(pendingProgress);
    location.reload();
  });
}

// Modal cancel buttons
noteModal.querySelector('[data-cancel]').addEventListener('click', () => noteModal.close('cancel'));
commentModal.querySelector('[data-cancel]').addEventListener('click', () => commentModal.close('cancel'));
if (reflectionModal) {
  const closeBtn = reflectionModal.querySelector('[data-cancel]');
  if (closeBtn) closeBtn.addEventListener('click', () => reflectionModal.close('cancel'));
}

// Modal submit handlers — intercept the dialog's submit so we can validate
// and POST before the dialog closes.
noteModal.querySelector('form').addEventListener('submit', async e => {
  e.preventDefault();
  const ok = await submitNote();
  if (ok) noteModal.close('save');
  else stashOpenDraft();
});
commentModal.querySelector('form').addEventListener('submit', async e => {
  e.preventDefault();
  const ok = await submitComment();
  if (ok) commentModal.close('save');
  else stashOpenDraft();
});

// Sidebar toggles
function setSidebarOpen(open) {
  commentsSidebar.hidden = !open;
  commentsToggle.setAttribute('aria-pressed', open ? 'true' : 'false');
  localStorage.setItem(SIDEBAR_KEY, open ? '1' : '0');
}
commentsToggle.addEventListener('click', () => {
  setSidebarOpen(commentsSidebar.hidden);
});
commentsClose.addEventListener('click', () => setSidebarOpen(false));
addCommentBtn.addEventListener('click', openCommentModal);

// θ.2（修修 2026-06-10）— 點側欄以外的地方就收起側欄（反思 + 目錄）。
// toggle 按鈕本身除外：開啟的那一下 click 會冒泡到 document，
// 不排除的話側欄一開就被同一個 click 關掉。
function dismissSidebarsOnOutsideClick(target) {
  // Clicks inside an open <dialog>（編輯/反思/新增 modal）不算「點到畫面
  // 其他地方」— 否則在 modal 裡按儲存會順手把背後的側欄關掉。
  if (target && target.closest && target.closest('dialog')) return;
  if (commentsSidebar && !commentsSidebar.hidden
      && !commentsSidebar.contains(target)
      && !(commentsToggle && commentsToggle.contains(target))) {
    setSidebarOpen(false);
  }
  if (tocSidebar && !tocSidebar.hidden
      && !tocSidebar.contains(target)
      && !(tocToggle && tocToggle.contains(target))) {
    setTocSidebarOpen(false);
  }
}
document.addEventListener('click', e => dismissSidebarsOnOutsideClick(e.target));

// ── 工具列「更多」選單（修修 2026-12-17）──────────────────────────────────────
//
// 帶文字的完整工具列要約 1380px 才排得下；769–1366px（平板、電子閱讀器、小筆電）
// 按鈕文字會折成直排、工具列長到 119px 高。這個寬度區間改成：常用的（字級／目錄／
// 明暗）留在列上，其餘帶 data-overflow 的控制項搬進「更多」選單。
//
// 搬的是同一個 DOM 節點（不是複製）：id、事件處理、ingest-confirm 的表單掛勾都
// 原封不動，寬螢幕搬回原位後畫面與原本相同。原位用一個註解節點記住。
const moreToggle = document.getElementById('moreToggle');
const morePanel = document.getElementById('readerMore');
const compactBarMQ = window.matchMedia('(min-width: 769px) and (max-width: 1279px)');
const _overflowItems = [...document.querySelectorAll('.reader-bar [data-overflow]')]
  .map(el => {
    const home = document.createComment('overflow-home');
    el.parentNode.insertBefore(home, el);
    return { el, home, order: Number(el.dataset.overflow) || 0 };
  })
  .sort((a, b) => a.order - b.order);

function setMoreOpen(open) {
  if (!moreToggle || !morePanel) return;
  morePanel.hidden = !open;
  moreToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
}

function syncOverflowMenu() {
  if (!moreToggle || !morePanel) return;
  if (compactBarMQ.matches) {
    _overflowItems.forEach(({ el }) => morePanel.appendChild(el));
  } else {
    setMoreOpen(false);
    _overflowItems.forEach(({ el, home }) => home.parentNode.insertBefore(el, home.nextSibling));
  }
}

if (moreToggle && morePanel) {
  syncOverflowMenu();
  compactBarMQ.addEventListener('change', syncOverflowMenu);
  moreToggle.addEventListener('click', () => setMoreOpen(morePanel.hidden));
  // 選了任何一項就收起選單（字體下拉除外 — 要留著讓人選）。
  morePanel.addEventListener('click', e => {
    if (e.target.closest('a, button')) setMoreOpen(false);
  });
  // 點選單以外的地方收起。章節 iframe 裡的點擊不會冒泡到這裡，另在 view 的
  // load 事件裡鏡射（同側欄的做法）。
  document.addEventListener('click', e => {
    if (morePanel.hidden) return;
    if (morePanel.contains(e.target) || moreToggle.contains(e.target)) return;
    setMoreOpen(false);
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !morePanel.hidden) {
      setMoreOpen(false);
      moreToggle.focus();
    }
  });
}

// ── Ingest button label ──────────────────────────────────────────────────────
//
// The button is a <form method="post" action="/start-book"> submit (book_reader.html):
// clicking POSTs synchronously → /processing runs the SAME SSE autonomous flow as
// articles/videos (摘要→概念→寫入→開卡建議), 3–5 min + progress bar. No ingest queue,
// no async fetch here — the form navigates. We only relabel: an already-ingested book
// (ingest_status='ingested', i.e. its KB/Wiki/Sources page exists) offers "重新 ingest".

const ingestBtn = document.getElementById('ingestBtn');

function applyIngestState({ ingest_status }) {
  if (!ingestBtn) return;
  const label = ingestBtn.querySelector('.btn-label');
  if (label) {
    label.textContent = ingest_status === 'ingested' ? '重新 ingest' : 'Ingest 整本書';
  }
}

const deleteBookBtn = document.getElementById('deleteBookBtn');
if (deleteBookBtn) {
  deleteBookBtn.addEventListener('click', async () => {
    if (!confirm('刪除整本書？此動作會同時清掉註解、進度與 ingest 紀錄，且無法復原。')) return;
    const prevHTML = deleteBookBtn.innerHTML;   // 含「更多」選單用的文字標籤
    deleteBookBtn.disabled = true;
    deleteBookBtn.textContent = '刪除中⋯';
    try {
      const r = await apiFetch(`/robin/api/books/${encodeURIComponent(BOOK_ID)}`, { method: 'DELETE' });
      if (!r.ok) throw new Error(await r.text());
      if (window.robinOffline) await window.robinOffline.forgetBook(BOOK_ID);
      if (annQueue) annQueue.forget(BOOK_ID);
      window.location.href = '/robin/books';
    } catch (err) {
      alert('刪除失敗：' + err.message);
      deleteBookBtn.disabled = false;
      deleteBookBtn.innerHTML = prevHTML;
    }
  });
}

// ── 補英文原檔 ──────────────────────────────────────────────────────────────
//
// 只在 has_original=false 的書出現（book_reader.html 由伺服器端判斷要不要渲染按鈕）。
// 點按鈕 → 開檔案選擇 → POST multipart 到 /robin/api/books/{id}/original。後端只寫
// original.epub 並把 has_original 改成 true，對照本 / 劃線 / 進度都不動；成功就 reload，
// 讓頁面以「已有原檔」狀態重新渲染（按鈕消失）。失敗把後端 detail 原樣顯示出來。

const addOriginalBtn = document.getElementById('addOriginalBtn');
const originalFileInput = document.getElementById('originalFileInput');

async function readErrorDetail(r) {
  try {
    const body = await r.json();
    if (typeof body.detail === 'string') return body.detail;
    if (body.detail) return JSON.stringify(body.detail);
  } catch (_err) {
    // 非 JSON 回應（例如 proxy 錯誤頁）——退回狀態碼
  }
  return `HTTP ${r.status}`;
}

if (addOriginalBtn && originalFileInput) {
  const label = addOriginalBtn.querySelector('.btn-label');
  const idleLabel = label ? label.textContent : '';

  function setUploading(on) {
    addOriginalBtn.disabled = on;
    addOriginalBtn.setAttribute('aria-busy', on ? 'true' : 'false');
    if (label) label.textContent = on ? '上傳中⋯' : idleLabel;
  }

  addOriginalBtn.addEventListener('click', () => {
    addOriginalBtn.classList.remove('is-error');
    originalFileInput.click();
  });

  originalFileInput.addEventListener('change', async () => {
    const file = originalFileInput.files && originalFileInput.files[0];
    // 清掉 value，同一個檔案失敗後再選一次也會觸發 change
    originalFileInput.value = '';
    if (!file) return;

    const form = new FormData();
    form.append('original', file, file.name);
    setUploading(true);
    try {
      // 走 apiFetch：登入過期時它會亮出「重新登入」橫幅；這裡另外給一句看得懂的原因，
      // 不要顯示 opaqueredirect 的「HTTP 0」。
      const r = await apiFetch(`/robin/api/books/${encodeURIComponent(BOOK_ID)}/original`, {
        method: 'POST',
        body: form,
      });
      if (r.type === 'opaqueredirect' || r.status === 401 || r.status === 403) {
        throw new Error('登入已過期，請重新登入後再試一次');
      }
      if (!r.ok) throw new Error(await readErrorDetail(r));
      showToast('英文原檔已補上，重新載入中⋯', 3500, 'ok');
      setTimeout(() => window.location.reload(), 900);
    } catch (err) {
      setUploading(false);
      addOriginalBtn.classList.add('is-error');
      showToast(`補英文原檔失敗：${String(err.message || err)}`, 6000);
    }
  });
}

// ── Progress state (Slice 3C) ────────────────────────────────────────────────
//
// Mirrors GET/PUT /robin/api/books/{id}/progress with three reliability layers:
//
// 1. 5-second debounce on `relocate` for normal page-flips — coalesces rapid
//    bursts (the user paging through 10 spreads in 5s = 1 PUT, not 10).
// 2. Synchronous flush on visibilitychange(hidden) and beforeunload, the
//    latter via sendBeacon so the request survives the tab dying.
// 3. localStorage["book-progress-{id}"] mirrors every PUT, successful or not
//    (2026-12-19). If the PUT fails the payload also stays pending so the next
//    relocate-burst retries, and on the next load fetchProgress prefers this
//    snapshot when it is newer than what the server has.
//    Multi-tab discipline: on each PUT we re-read localStorage and only keep
//    our snapshot if our updated_at is >= the cached updated_at; otherwise
//    another tab is ahead and we skip writing this round.

const PROGRESS_KEY = `book-progress-${BOOK_ID}`;
const PROGRESS_DEBOUNCE_MS = 5000;
const READING_GAP_CAP_S = 60;

const progressBarEl = document.getElementById('reader-progress');
const progressBarFill = progressBarEl ? progressBarEl.querySelector('.bar') : null;

let currentProgress = null;       // last BookProgress sent / cached
let pendingProgress = null;       // next BookProgress to send (latest wins)
let progressDebounceTimer = null;
let lastRelocateAt = 0;           // wall-clock ms of last relocate, for reading-time delta
let totalReadingSeconds = 0;

function readProgressCache() {
  try {
    const raw = localStorage.getItem(PROGRESS_KEY);
    if (!raw) return null;
    const obj = JSON.parse(raw);
    if (!obj || obj.book_id !== BOOK_ID) return null;
    return obj;
  } catch (_) {
    return null;
  }
}

function writeProgressCache(payload) {
  try {
    localStorage.setItem(PROGRESS_KEY, JSON.stringify(payload));
  } catch (_) { /* quota / private mode — non-fatal */ }
}

function updateProgressBar(percent) {
  if (!progressBarEl || !progressBarFill) return;
  const pct = Math.max(0, Math.min(1, Number.isFinite(percent) ? percent : 0));
  progressBarFill.style.width = `${(pct * 100).toFixed(2)}%`;
  progressBarEl.dataset.state = pct > 0 ? 'reading' : 'empty';
  progressBarEl.setAttribute('aria-valuenow', String(Math.round(pct * 100)));
}

function buildProgressFromRelocate(detail) {
  const tocHref = detail.tocItem && detail.tocItem.href ? detail.tocItem.href : null;
  let chapterRef = tocHref;
  if (!chapterRef && typeof detail.index === 'number' && view.book && view.book.sections) {
    const sec = view.book.sections[detail.index];
    if (sec) chapterRef = sec.id || sec.href || `section-${detail.index}`;
  }
  const fraction = typeof detail.fraction === 'number' ? detail.fraction : 0;
  const cfi = typeof detail.cfi === 'string' ? detail.cfi : null;
  const spreadIdx = typeof detail.index === 'number' ? detail.index : 0;

  const now = Date.now();
  if (lastRelocateAt > 0) {
    const deltaS = Math.min(READING_GAP_CAP_S, Math.max(0, (now - lastRelocateAt) / 1000));
    totalReadingSeconds += Math.round(deltaS);
  }
  lastRelocateAt = now;

  return {
    book_id: BOOK_ID,
    last_cfi: cfi,
    last_chapter_ref: chapterRef,
    last_spread_idx: spreadIdx,
    percent: Math.max(0, Math.min(1, fraction)),
    total_reading_seconds: totalReadingSeconds,
    updated_at: nowIso(),
  };
}

async function putProgress(payload) {
  // Returns true on 2xx, false otherwise. Caller decides retry policy.
  try {
    const r = await apiFetch(
      `/robin/api/books/${encodeURIComponent(BOOK_ID)}/progress`,
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    );
    if (!r.ok) {
      console.warn('progress PUT failed', r.status);
      return false;
    }
    return true;
  } catch (err) {
    console.warn('progress PUT error', err);
    return false;
  }
}

async function flushProgress() {
  if (!pendingProgress) return;
  const payload = pendingProgress;
  pendingProgress = null;
  if (progressDebounceTimer) {
    clearTimeout(progressDebounceTimer);
    progressDebounceTimer = null;
  }

  // Multi-tab: if another tab wrote a newer snapshot while we waited, defer to it.
  const cached = readProgressCache();
  if (cached && cached.updated_at && cached.updated_at > payload.updated_at) {
    currentProgress = cached;
    return;
  }

  const ok = await putProgress(payload);
  if (ok) {
    currentProgress = payload;
    writeProgressCache(payload);
  } else {
    // Keep payload as pending so the next relocate-burst retries it (but with
    // a fresher updated_at). 本機快照照寫：fetchProgress 會挑比較新的那一份，
    // 這樣登入過期或離線期間翻到的位置，下次開書時還在。
    pendingProgress = payload;
    writeProgressCache(payload);
  }
}

function flushProgressSync() {
  // Used by visibilitychange(hidden) and beforeunload. Prefers sendBeacon so
  // the request survives the tab dying; falls back to fetch+keepalive.
  if (!pendingProgress) return;
  const payload = pendingProgress;
  pendingProgress = null;
  if (progressDebounceTimer) {
    clearTimeout(progressDebounceTimer);
    progressDebounceTimer = null;
  }

  const cached = readProgressCache();
  if (cached && cached.updated_at && cached.updated_at > payload.updated_at) {
    currentProgress = cached;
    return;
  }

  const url = `/robin/api/books/${encodeURIComponent(BOOK_ID)}/progress`;
  const body = JSON.stringify(payload);
  let queued = false;
  try {
    if (navigator.sendBeacon) {
      const blob = new Blob([body], { type: 'application/json' });
      queued = navigator.sendBeacon(url, blob);
    }
  } catch (_) { /* fall through to fetch */ }

  if (!queued) {
    try {
      fetch(url, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body,
        keepalive: true,
      }).catch(() => { /* best-effort during unload */ });
    } catch (_) { /* ignore */ }
  }

  // Optimistically mirror to localStorage even if we didn't await — sendBeacon
  // gives us no completion signal, so cache is our local source of truth.
  currentProgress = payload;
  writeProgressCache(payload);
}

function scheduleProgressWrite(payload) {
  pendingProgress = payload;
  if (progressDebounceTimer) clearTimeout(progressDebounceTimer);
  progressDebounceTimer = setTimeout(() => {
    progressDebounceTimer = null;
    flushProgress();
  }, PROGRESS_DEBOUNCE_MS);
}

// 本機快照是否比伺服器的進度新。伺服器沒有這本書的進度列時回的是「位置為空、
// 時間為現在」的預設值，所以先看 last_cfi，再比時間。
function _localProgressIsNewer(cached, server) {
  if (!cached || !cached.last_cfi) return false;
  if (!server || !server.last_cfi) return true;
  const c = Date.parse(cached.updated_at), sv = Date.parse(server.updated_at);
  return Number.isFinite(c) && Number.isFinite(sv) && c > sv;
}

async function fetchProgress() {
  // Returns the newer of the server's BookProgress and the localStorage snapshot,
  // the snapshot alone when the server can't be reached, or null.
  //
  // 修修 2026-12-19: 原本只要伺服器有回應就用伺服器的。但離開前最後幾次 PUT 可能
  // 根本沒送達（登入過期、網路斷、頁面被系統回收）—— 本機快照比較新，照伺服器的
  // 位置開書就會跳回舊的地方。用了本機快照之後不必另外補送：restoreProgress 翻到
  // 那個位置會觸發 relocate，照常排一次 PUT。
  const cached = readProgressCache();
  try {
    const r = await apiFetch(`/robin/api/books/${encodeURIComponent(BOOK_ID)}/progress`);
    if (!r.ok) {
      console.warn('progress GET failed', r.status);
      return cached;
    }
    const server = await r.json();
    return _localProgressIsNewer(cached, server) ? cached : server;
  } catch (err) {
    console.warn('progress GET error', err);
    return cached;
  }
}

async function restoreProgress(progress) {
  // Try last_cfi first; on throw OR on goTo rejection, fall back to chapter
  // ref; on full failure, stay at page 0 and warn.
  if (!progress) return;
  totalReadingSeconds = progress.total_reading_seconds || 0;
  updateProgressBar(progress.percent || 0);

  if (progress.last_cfi) {
    try {
      await view.goTo(progress.last_cfi);
      return;
    } catch (err) {
      console.warn('restore: last_cfi failed, falling back to chapter', err);
    }
  }
  if (progress.last_chapter_ref) {
    try {
      await view.goTo(progress.last_chapter_ref);
      return;
    } catch (err) {
      console.warn('restore: last_chapter_ref failed, staying at page 0', err);
    }
  }
}

document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'hidden') flushProgressSync();
});
window.addEventListener('beforeunload', () => {
  flushProgressSync();
});
window.addEventListener('pagehide', () => {
  // pagehide fires on bfcache-eligible navigations where beforeunload doesn't.
  flushProgressSync();
});

// ── Reader keyboard shortcuts ────────────────────────────────────────────────
//
// <foliate-view> doesn't bind nav keys; the upstream demo
// (vendor/foliate-js/reader.js:138,191-192) wires its own keydown handler on
// both the host document and each iframe doc as it loads. We extend that with
// the full Reader keymap (page nav + annotation actions + UI toggles + help).
//
// Guards:
//   - any <dialog open> swallows everything (Esc closes via dialog default)
//   - input / textarea / select / contentEditable focused → don't intercept typing
//   - Shift+Arrow stays out of our way so EPUB selection extension still works
//
// Combos use Ctrl on Windows/Linux, Cmd on macOS (metaKey). All other actions
// are bare keys (no modifier). The keymap dialog (? key) lists everything for
// the user.
const kbdHelpDialog = document.getElementById('kbdHelpDialog');
const kbdHelpBtn = document.getElementById('kbdHelpBtn');

function _shouldSkipKey(e) {
  // any modal open
  const openDialogs = document.querySelectorAll('dialog[open]');
  if (openDialogs.length > 0) return true;
  const ae = document.activeElement;
  if (ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA' || ae.tagName === 'SELECT' || ae.isContentEditable)) return true;
  return false;
}

function _cycleTheme() {
  // Delegate to shosho/theme.js by simulating a click on its toggle. That keeps
  // the canonical state (localStorage + iframe re-theming) flowing through the
  // one source of truth instead of re-implementing the cycle here.
  const toggle = document.querySelector('.sho-theme-toggle');
  if (toggle) toggle.click();
}

function _openKbdHelp() {
  if (kbdHelpDialog && typeof kbdHelpDialog.showModal === 'function' && !kbdHelpDialog.open) {
    kbdHelpDialog.showModal();
  }
}

function handleReaderKey(e) {
  if (_shouldSkipKey(e)) return;
  const k = e.key;
  const mod = e.ctrlKey || e.metaKey;
  const alt = e.altKey;
  const shift = e.shiftKey;

  // ── Selection actions (Ctrl/Cmd + B / I / M) ─────────────────────────────
  if (mod && !alt) {
    const lower = k.toLowerCase();
    if (lower === 'b') {
      e.preventDefault();
      actionHighlight();
      return;
    }
    if (lower === 'i') {
      e.preventDefault();
      openNoteModal();
      return;
    }
    if (lower === 'm') {
      e.preventDefault();
      openCommentModal();
      return;
    }
    // Other Ctrl/Cmd combos: let the browser handle them (copy / find / etc.)
    return;
  }

  // ── Help dialog ──────────────────────────────────────────────────────────
  // `?` is Shift+/ on US layout; key === '?' covers most layouts where the
  // browser surfaces the produced character. Keep it tolerant of variants.
  if (k === '?' || (shift && k === '/')) {
    e.preventDefault();
    _openKbdHelp();
    return;
  }

  // Below here we only handle bare keys (no modifiers). Shift alone is
  // tolerated for Shift+Space → prev page (Space alone = next page).
  if (alt) return;
  if (mod) return;  // already handled above; defensive

  // ── Page navigation ──────────────────────────────────────────────────────
  if (k === 'ArrowLeft' || k === 'PageUp') {
    e.preventDefault();
    view.goLeft();
    return;
  }
  if (k === 'ArrowRight' || k === 'PageDown') {
    e.preventDefault();
    view.goRight();
    return;
  }
  if (k === ' ') {
    // Space = next page; Shift+Space = prev page (mirrors browser convention)
    e.preventDefault();
    if (shift) view.goLeft();
    else view.goRight();
    return;
  }
  // J/K vim-style — only without Shift (Shift+J/K is reserved for future)
  if (!shift && (k === 'j' || k === 'J')) {
    e.preventDefault();
    view.goRight();
    return;
  }
  if (!shift && (k === 'k' || k === 'K')) {
    e.preventDefault();
    view.goLeft();
    return;
  }

  // Remaining shortcuts: bare keys, no shift.
  if (shift) return;

  // ── UI toggles ───────────────────────────────────────────────────────────
  if (k === 't' || k === 'T') {
    e.preventDefault();
    if (tocToggle) tocToggle.click();
    return;
  }
  if (k === 'r' || k === 'R') {
    e.preventDefault();
    if (commentsToggle) commentsToggle.click();
    return;
  }
  if (k === 'd' || k === 'D') {
    e.preventDefault();
    _cycleTheme();
    return;
  }
}

document.addEventListener('keydown', handleReaderKey);

// Legacy alias retained for the view.load handler below that mirrors keydown
// into each iframe doc. Same function, just the historical name.
const handleNavKey = handleReaderKey;

// ── Touch page-turn ──────────────────────────────────────────────────────────
//
// 觸控翻頁：點閱讀區的左右邊緣，或（手機上）水平滑動。
//
// 修修 2026-12-28：邊緣點擊左右對調 —— 點左側往後翻（下一頁）、點右側往回翻（上一頁）。
// 用 view.next() / view.prev()，不用 goLeft() / goRight()：後兩者會照書的書寫方向
// （book.dir）換邊，這裡要的是「左側一律是下一頁」。滑動與鍵盤的方向不變。
// 掛在每個章節 iframe 的 document 上（foliate 自己的觸控監聽也在那裡）；從不
// preventDefault。
//
// 修修 2026-12-17：邊緣點擊開給所有觸控裝置。原本整段綁在 mobileMQ（≤768px），
// 電子閱讀器／平板（寬度落在桌機版面、但只有手指）點邊緣沒有反應，只能靠 foliate
// 內建的「頁面跟著手指走」滑動 —— 電子紙上那是一連串殘影。觸控事件只有手指會送，
// 不需要再用寬度把關。
//
// 同一輪修掉一個定位錯誤：分頁模式下 foliate 把章節 iframe 撐成「所有頁排成一長條」
// 的寬度（實測 375px 視窗、21 頁的章節，iframe 寬 6626px），由外層容器捲動。
// touch.clientX 是 iframe 內的座標，原本直接拿去跟整條的寬度比 —— 章節前 18% 的
// 頁面點哪裡都是上一頁、最後 18% 點哪裡都是下一頁、中間完全沒反應。現在先換算回
// 外層視窗座標，再跟閱讀區（foliate-view）的寬度比。
//
// 水平滑動的補強仍只在手機啟用：分頁模式下 foliate 自己會處理滑動，>768px 一直是
// 靠它（實測可翻頁），這裡不改它的行為。
const _TAP_MAX_MOVE = 10;     // px — beyond this a touch is a drag/scroll, not a tap
const _TAP_MAX_MS = 300;      // ms — longer is a press (selection), not a tap
const _SWIPE_MIN_X = 45;      // px — minimum horizontal travel to count as a swipe
const _SWIPE_H_RATIO = 1.5;   // horizontal must dominate vertical by this factor
const _EDGE_ZONE = 0.18;      // left/right 18% of the reading area are tap-to-turn zones

// 有東西蓋在書頁上（側欄／更多選單／標註泡泡／選字選單）時，點書頁是為了收起它，
// 不是翻頁。touchend 比 click 早，這時它們都還開著。
function _readerOverlayOpen() {
  return Boolean(
    (tocSidebar && !tocSidebar.hidden)
    || (commentsSidebar && !commentsSidebar.hidden)
    || (morePanel && !morePanel.hidden)
    || (annBubble && !annBubble.hidden)
    || !popup.hidden
  );
}

// 點在既有的螢光／註解上是要看它的內容（foliate 在 click 時發 show-annotation），
// 不是翻頁 —— 較寬的螢幕上，邊緣區會跟內文欄重疊。
function _tapHitsAnnotation(doc, touch) {
  const c = view.renderer && view.renderer.getContents().find(x => x.doc === doc);
  if (!c || !c.overlayer || typeof c.overlayer.hitTest !== 'function') return false;
  try {
    return Boolean(c.overlayer.hitTest({ x: touch.clientX, y: touch.clientY })[0]);
  } catch (_) {
    return false;
  }
}

// 一個觸控面的接線。兩個觸控面各接一次：
//   · 章節 iframe 的 document —— 手指落在內文上
//   · foliate-view 本身 —— 手指落在內文欄兩側／上下的留白。較寬的螢幕上內文欄置中
//     （foliate 欄寬上限 720px），930px 寬時兩側各留約 130px，邊緣區幾乎整個落在
//     留白；那裡不屬於 iframe，iframe 的監聽收不到（iframe 內的事件也不會冒泡出來，
//     所以兩邊不會重複觸發）。
// `toViewportX` 把 touch 的 clientX 換成外層視窗座標；`isSelecting` / `tapGuard`
// 回 true 表示這一下不該翻頁。
function _wireTouchPageTurn(target, { toViewportX, isSelecting, tapGuard, swipe }) {
  let sx = 0, sy = 0, st = 0, tracking = false;
  target.addEventListener('touchstart', e => {
    if (e.touches.length !== 1) { tracking = false; return; }
    const t = e.changedTouches[0];
    sx = t.clientX; sy = t.clientY; st = e.timeStamp; tracking = true;
  }, { passive: true });
  target.addEventListener('touchend', e => {
    const ok = tracking;
    tracking = false;
    if (!ok || e.changedTouches.length !== 1) return;
    // Don't hijack the gesture that just finished a text selection.
    if (isSelecting()) return;
    const t = e.changedTouches[0];
    const dx = t.clientX - sx, dy = t.clientY - sy, dt = e.timeStamp - st;
    // Horizontal swipe → page turn (swipe left brings in the next page). Phone only.
    if (swipe && mobileMQ.matches
        && Math.abs(dx) >= _SWIPE_MIN_X && Math.abs(dx) >= Math.abs(dy) * _SWIPE_H_RATIO) {
      if (dx < 0) view.goRight(); else view.goLeft();
      return;
    }
    // Edge tap → page turn, on any touch device.
    if (Math.abs(dx) < _TAP_MAX_MOVE && Math.abs(dy) < _TAP_MAX_MOVE && dt < _TAP_MAX_MS) {
      if (_readerOverlayOpen() || tapGuard(e, t)) return;
      const area = view.getBoundingClientRect();
      if (!area.width) return;
      const x = toViewportX(t) - area.left;      // 閱讀區內的 x
      if (x < area.width * _EDGE_ZONE) view.next();                // 左側 → 下一頁
      else if (x > area.width * (1 - _EDGE_ZONE)) view.prev();     // 右側 → 上一頁
    }
  }, { passive: true });
}

function attachTouchPageTurn(doc) {
  _wireTouchPageTurn(doc, {
    swipe: true,
    // iframe 內座標 → 外層視窗座標（frame 的 left 會隨翻頁變成負值）
    toViewportX: t => {
      const frame = doc.defaultView && doc.defaultView.frameElement;
      return t.clientX + (frame ? frame.getBoundingClientRect().left : 0);
    },
    isSelecting: () => {
      const sel = doc.getSelection && doc.getSelection();
      return Boolean(sel && !sel.isCollapsed);
    },
    tapGuard: (e, t) => {
      // Skip links so footnote/anchor taps still work.
      if (e.target && e.target.closest && e.target.closest('a')) return true;
      return _tapHitsAnnotation(doc, t);
    },
  });
}

// 閱讀區留白上的點擊。滑動不在這裡處理（foliate 在自己的元素上已經接了）。
_wireTouchPageTurn(view, {
  swipe: false,
  toViewportX: t => t.clientX,
  isSelecting: () => Boolean(view.renderer && view.renderer.getContents().some(c => {
    const sel = c.doc && c.doc.getSelection && c.doc.getSelection();
    return sel && !sel.isCollapsed;
  })),
  tapGuard: () => false,
});

if (kbdHelpBtn) {
  kbdHelpBtn.addEventListener('click', _openKbdHelp);
}
if (kbdHelpDialog) {
  const closeBtn = kbdHelpDialog.querySelector('[data-cancel]');
  if (closeBtn) closeBtn.addEventListener('click', () => kbdHelpDialog.close('cancel'));
}

// ── view event wiring ────────────────────────────────────────────────────────

view.addEventListener('load', e => {
  const doc = e.detail && e.detail.doc;
  if (doc) {
    attachSelectionListener(doc);
    // Touch page-turn: edge-tap on any touch device, swipe assist on phones.
    attachTouchPageTurn(doc);
    // Mirror the host-level keydown into each iframe doc so keys still work
    // when focus is inside the EPUB content (foliate-js demo does the same in
    // vendor/foliate-js/reader.js:195).
    doc.addEventListener('keydown', handleNavKey);
    // ζ.4 — clicks inside the iframe don't bubble to the host document, so
    // the click-outside-dismiss handler above never sees them. Mirror it
    // here. The deferred check leaves the bubble alone if a fresh
    // show-annotation just (re-)opened it for a different annotation.
    doc.addEventListener('click', _maybeDismissBubble);
    // θ.2 — same mirroring for the sidebars: a click on the book content is
    // by definition outside both sidebars and toggles.
    doc.addEventListener('click', () => dismissSidebarsOnOutsideClick(doc.body));
    // 同理：點書本內容就收起「更多」選單。
    doc.addEventListener('click', () => setMoreOpen(false));
  }
});

view.addEventListener('relocate', e => {
  const detail = e.detail || {};
  // Prefer section.id, fall back to TOC item href, then to section index.
  if (detail.tocItem && detail.tocItem.href) {
    currentChapter = detail.tocItem.href;
  } else if (typeof detail.index === 'number' && view.book && view.book.sections) {
    const sec = view.book.sections[detail.index];
    if (sec) currentChapter = sec.id || sec.href || `section-${detail.index}`;
  }

  const payload = buildProgressFromRelocate(detail);
  updateProgressBar(payload.percent);
  updateProgressFooter(detail);
  scheduleProgressWrite(payload);
});

// δ.2 / ε.2 — fixed-bottom progress footer showing real chapter title +
// position + percent. ``detail.index`` is consumed by foliate-js's internal
// ``#onRelocate`` and stripped before the public event fires; the position
// counter must read ``detail.section.{current,total}`` (a 0-based section
// index + total) instead.
function updateProgressFooter(detail) {
  if (!rpfChapter || !rpfPosition || !rpfPercent) return;

  // ζ.5 — chapter title + X / Y 章 are derived from the TOC chapter level,
  // not from foliate's deepest tocItem (which would surface "支柱一：身分"
  // instead of the parent chapter "投資組合人生的四大支柱") and not from
  // detail.section (spine sections include sub-files that aren't chapters).
  const chapter = _resolveCurrentChapter(detail);
  const totalChapters = _chapterEntries.length;

  updateTocCurrent(chapter ? chapter.idx : -1);

  if (chapter && chapter.entry && chapter.entry.label) {
    rpfChapter.textContent = chapter.entry.label.trim();
    rpfPosition.textContent = totalChapters > 0
      ? `第 ${chapter.idx + 1} / ${totalChapters} 章`
      : '第 — / — 章';
  } else {
    // Fallback for positions outside any chapter (e.g. front matter):
    // show whatever label foliate has, drop the X/Y count.
    if (detail.tocItem && detail.tocItem.label) {
      rpfChapter.textContent = detail.tocItem.label.trim();
    } else {
      rpfChapter.textContent = '—';
    }
    rpfPosition.textContent = totalChapters > 0
      ? `共 ${totalChapters} 章`
      : '';
  }

  const pct = typeof detail.fraction === 'number' ? detail.fraction : 0;
  rpfPercent.textContent = `${Math.round(pct * 100)}%`;
}

// δ.1 / ζ.1 / ζ.3 / η.1 — annotation detail bubble. Behaviours:
// - Highlights pop a minimal bubble too (η.1 revises ζ.1): no content beyond
//   the overlay itself, but the edit button lets the user add a note in place,
//   upgrading the highlight to an annotation.
// - Annotations show only the note (skip the redundant excerpt — the user
//   already sees the highlighted text on the page).
// - Reflections with a cfi_anchor show the body text.
// - Click anywhere outside the bubble dismisses it (handled separately).
let _bubbleShownAt = 0;

function showAnnotationBubble(value) {
  if (!annBubble || !currentSet || !Array.isArray(currentSet.items)) return;
  const item = currentSet.items.find(it => (it.cfi || it.cfi_anchor) === value);
  if (!item) return;
  bubbleItem = item;

  const kind = item.type === 'comment' ? 'reflection' : item.type;
  annBubbleKind.textContent = ({
    highlight: '螢光',
    annotation: '註解',
    reflection: '反思',
  })[kind] || kind;
  annBubbleKind.dataset.kind = kind;

  if (annBubbleEdit) {
    // 修修 2026-06-10：編輯就寫「編輯」兩個字。螢光還沒有註解，
    // 動作是「新增」不是「編輯」，所以保留全名。
    annBubbleEdit.textContent = item.type === 'highlight' ? '新增註解' : '編輯';
  }

  // ζ.3 — annotations: show ONLY the note (skip the excerpt; user already
  // sees the highlighted text on the page). Reflections: show the body
  // (no excerpt either — reflections don't carry one in v3 schema).
  annBubbleExcerpt.hidden = true;
  annBubbleExcerpt.textContent = '';
  const noteText = item.note || item.body || '';
  if (noteText) {
    annBubbleNote.hidden = false;
    annBubbleNote.textContent = noteText;
  } else {
    annBubbleNote.hidden = true;
    annBubbleNote.textContent = '';
  }
  const created = item.created_at || '';
  annBubbleMeta.textContent = created ? `建立於 ${created}` : '';
  annBubble.hidden = false;
  _bubbleShownAt = Date.now();
}

function hideAnnotationBubble() {
  if (annBubble) annBubble.hidden = true;
}

view.addEventListener('show-annotation', e => {
  const value = e.detail && e.detail.value;
  if (value) showAnnotationBubble(value);
});

// ε.1 — foliate-js attaches overlays to the **currently-loaded section
// iframe only**. When the user paginates into a section that hasn't been
// rendered before, a fresh overlayer is created and the previously-applied
// annotations are NOT re-attached automatically. The library emits
// ``create-overlay`` on each new section iframe; re-running the full render
// is cheap (addAnnotation is a no-op for non-current sections so cross-talk
// is not a concern) and keeps highlights visible across navigation +
// after closing the detail bubble (which itself triggers a re-paint that
// can drop overlays in some EPUBs).
view.addEventListener('create-overlay', () => {
  if (currentSet && Array.isArray(currentSet.items)) renderAllExisting();
});

if (annBubbleClose) annBubbleClose.addEventListener('click', hideAnnotationBubble);
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && annBubble && !annBubble.hidden) {
    e.preventDefault();
    hideAnnotationBubble();
  }
});
// ζ.4 — click anywhere outside the bubble dismisses it. Two paths:
// (a) clicks on the host document (outside the iframe entirely)
// (b) clicks INSIDE an iframe (handled in the ``load`` handler, see below)
// Both defer with setTimeout(0) so a click that just fired
// ``show-annotation`` (which re-shows the bubble for a different item)
// doesn't get immediately undone.
function _maybeDismissBubble() {
  setTimeout(() => {
    if (!annBubble || annBubble.hidden) return;
    // If the bubble was just (re-)shown within this same click cycle,
    // leave it alone. The 30 ms window absorbs ordering jitter between
    // the foliate hit-test handler and our document listener.
    if (Date.now() - _bubbleShownAt < 30) return;
    hideAnnotationBubble();
  }, 0);
}
document.addEventListener('click', e => {
  if (!annBubble || annBubble.hidden) return;
  if (annBubble.contains(e.target)) return;
  _maybeDismissBubble();
});

// foliate-js requires a `draw-annotation` listener for our addAnnotation calls
// to produce visible overlays — without it, the renderer fires the event but
// no overlay is drawn. Map our color tokens onto the Overlayer.highlight draw
// function via the `draw(func, opts)` helper foliate-js hands us.
view.addEventListener('draw-annotation', e => {
  const { draw, annotation } = e.detail;
  draw(Overlayer.highlight, { color: annotation.color || ANN_HIGHLIGHT_COLOR });
});

// ── Boot ─────────────────────────────────────────────────────────────────────

(async () => {
  try {
    const res = await apiFetch(`/robin/api/books/${encodeURIComponent(BOOK_ID)}/file?lang=bilingual`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const blob = await res.blob();
    const file = new File([blob], `${BOOK_ID}.epub`, { type: 'application/epub+zip' });
    await view.open(file);
    applyColumns();
    pushReaderStyles();
    // foliate-js view.open() doesn't auto-render the first page — the demo
    // (vendor/foliate-js/reader.js) calls renderer.next() right after open
    // to kick off pagination. Without this the paginator sits idle and the
    // reader shell stays blank.
    if (view.renderer && typeof view.renderer.next === 'function') {
      try { await view.renderer.next(); } catch (_) { /* first-page nav noop */ }
    }

    // Restore reading position before annotation work so we don't paint
    // overlays for a page the reader is about to leave. fetchProgress falls
    // back to localStorage on network failure.
    const progress = await fetchProgress();
    if (progress) {
      currentProgress = progress;
      await restoreProgress(progress);
      // Reset the wall-clock anchor — time spent away from the reader between
      // sessions shouldn't count toward total_reading_seconds.
      lastRelocateAt = 0;
    }

    // δ.3 — build href→label map from view.book.toc; populated once after
    // view.open() finishes so view.book is ready.
    _buildChapterLabelMap();
    renderTocSidebar();

    // Load metadata + annotations after the book opens so sections are
    // available for chapter <select> population.
    await fetchBookMetadata();
    await fetchAnnotations();
    renderConflictBanner();

    if (currentSet && currentSet.book_version_hash &&
        bookVersionHash && currentSet.book_version_hash !== bookVersionHash) {
      const broken = renderAllExisting();
      console.warn(
        `book version mismatch: stored=${currentSet.book_version_hash.slice(0, 8)} ` +
        `current=${bookVersionHash.slice(0, 8)} — ${broken} annotations may have stale CFI anchors`,
      );
    } else {
      const broken = renderAllExisting();
      if (broken > 0) {
        console.warn(`${broken} annotations failed to render (stale or invalid CFI)`);
      }
    }

    // 待送清單：先把數字亮出來，再試著送出（離線時會留著，等 online 事件）。
    backlog = annQueue ? annQueue.count(BOOK_ID) > 0 : false;
    updatePendingIndicator();
    syncPending();

    // 上次沒存完的註解／反思（見 stashOpenDraft）。
    restoreDraft();

    // 離線閱讀：記下這是最後打開的書（桌面圖示離線時回到這裡），然後把這本書存到
    // 裝置上。離線中就不必試了，等 online 事件。
    if (window.robinOffline) window.robinOffline.noteOpened(BOOK_ID);
    if (annotationsFromDevice) {
      showToast('目前連不上網路，顯示的是存在這台裝置上的內容', 5000, 'info');
    } else {
      keepThisBookOffline();
    }

    // Restore sidebar visibility from previous session.
    const sidebarOpen = localStorage.getItem(SIDEBAR_KEY) === '1';
    setSidebarOpen(sidebarOpen);
    const tocOpen = localStorage.getItem(TOC_SIDEBAR_KEY) === '1';
    setTocSidebarOpen(tocOpen);
  } catch (err) {
    const shell = document.querySelector('.reader-shell');
    if (shell) {
      shell.innerHTML = `<div class="error-banner">無法載入書籍：${String(err.message || err)}</div>`;
    }
  }
})();

// Re-theme the foliate iframe when the shared toggle flips, or when the OS
// theme changes while the toggle is in 'auto' mode. Initial theming happens
// in the book-load path above (pushReaderStyles after the renderer mounts).
new MutationObserver(pushReaderStyles).observe(document.documentElement, {
  attributes: true,
  attributeFilter: ['data-theme'],
});
if (window.matchMedia) {
  window.matchMedia('(prefers-color-scheme: dark)')
    .addEventListener('change', pushReaderStyles);
}
