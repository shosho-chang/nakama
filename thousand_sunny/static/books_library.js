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
