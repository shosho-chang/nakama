// Bookshelf bootstrap — runs under CSP `script-src 'self'`, so this is served
// from origin rather than inlined. Sole job: detect cover-image load failures
// and unhide the title-initial placeholder underneath.

function markBroken(img) {
  img.classList.add('broken');
}

document.querySelectorAll('.cover img').forEach((img) => {
  if (img.complete) {
    if (!img.naturalWidth) markBroken(img);
    return;
  }
  img.addEventListener('error', () => markBroken(img));
  img.addEventListener('load', () => {
    if (!img.naturalWidth) markBroken(img);
  });
});

// 離線閱讀（階段二）：在這台裝置上讀過的書會自動存下來（static/robin_offline.js）。
// 這裡替已存的書加一個標籤，離線時才知道哪幾本開得起來。
const offline = window.robinOffline;
if (offline && offline.supported) {
  offline.listBooks().then((kept) => {
    const ids = new Set(kept.map((book) => book.book_id));
    document.querySelectorAll('a.book-card').forEach((card) => {
      const id = decodeURIComponent((card.getAttribute('href') || '').split('/').pop());
      const meta = card.querySelector('.book-meta');
      if (!meta || !ids.has(id)) return;
      const badge = document.createElement('span');
      badge.className = 'badge';
      badge.dataset.offline = '1';
      badge.textContent = '離線可讀';
      badge.title = '這本書已存在這台裝置上，沒有網路也能讀';
      meta.appendChild(badge);
    });
  });
}

// 待送清單（ADR-072）：在閱讀頁劃的線和寫的筆記先存在這台裝置上，連上網路才送出。
// 書架打開時、網路恢復時各送一次（Fork C1），還有沒送出的書標上「待同步 N 筆」。
const queue = window.robinAnnotationQueue;

function markPending() {
  const counts = new Map(queue.booksWithPending().map((book) => [book.book_id, book.count]));
  document.querySelectorAll('a.book-card').forEach((card) => {
    const id = decodeURIComponent((card.getAttribute('href') || '').split('/').pop());
    const meta = card.querySelector('.book-meta');
    if (!meta) return;
    let badge = meta.querySelector('[data-pending]');
    const n = counts.get(id) || 0;
    if (!n) {
      if (badge) badge.remove();
      return;
    }
    if (!badge) {
      badge = document.createElement('span');
      badge.className = 'badge';
      badge.dataset.pending = '1';
      badge.title = '這本書有劃線或筆記存在這台裝置上，連上網路後會自動送出';
      meta.appendChild(badge);
    }
    badge.textContent = `待同步 ${n} 筆`;
  });
}

async function sendAllPending() {
  for (const { book_id: bookId } of queue.booksWithPending()) {
    const result = await queue.flush(bookId);
    // 連不上或登入過期時，其他書也送不出去，不必一本一本試。
    if (result.status === 'offline' || result.status === 'signed-out') break;
  }
  markPending();
}

if (queue) {
  markPending();
  sendAllPending();
  window.addEventListener('online', sendAllPending);
}
