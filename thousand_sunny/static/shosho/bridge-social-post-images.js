/* FB 宣傳貼文審核頁的「圖片」區（修修 2026-12-12）。

   上排是要發的圖（數字＝發文順序，可拖曳換位），下排是沒選的。圖的來源、清單與順序都在
   伺服器（thousand_sunny/social_post_images.py）；這裡只負責畫，每個動作做完都照伺服器
   回來的清單重畫一次，不自己猜狀態。

   訪談截圖：把播放中的那一格畫到 canvas、存成 JPG，走跟合照同一條上傳路。 */
(function () {
  'use strict';

  var root = document.querySelector('[data-spi]');
  if (!root) return;
  var boot;
  try { boot = JSON.parse(root.querySelector('[data-spi-boot]').textContent); } catch (e) { return; }

  var q = function (s) { return root.querySelector(s); };
  var onRow = q('[data-spi-on]'), offRow = q('[data-spi-off]');
  var countEl = q('[data-spi-count]'), zip = q('[data-spi-zip]'), msg = q('[data-spi-msg]');
  var addBtn = q('[data-spi-add]'), shotBtn = q('[data-spi-shot]'), picker = q('[data-spi-file]');

  var images = boot.gallery.images || [];
  var uploading = 0;
  var dragId = null;

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  function say(target, text) { target.textContent = text || ''; target.hidden = !text; }
  function selectedIds() {
    return images.filter(function (i) { return i.selected; }).map(function (i) { return i.id; });
  }
  function fileUrl(img, extra) {
    return boot.base + '/images/file?id=' + encodeURIComponent(img.id) + '&v=' + img.v + (extra || '');
  }
  function timecode(seconds) {
    var t = Math.floor(seconds), h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60;
    return (h ? h + ':' + (m < 10 ? '0' : '') : '') + m + ':' + (s < 10 ? '0' : '') + s;
  }

  // ── 伺服器 ──────────────────────────────────────────────────────────────────
  function call(path, options) {
    return fetch(boot.base + path, Object.assign({ credentials: 'same-origin' }, options || {}))
      .then(function (res) {
        if (res.status === 401) throw new Error('登入過期了，重新整理這一頁再登入。');
        return res.json().then(
          function (data) { return { ok: res.ok, data: data }; },
          function () { throw new Error('Bridge 出錯了（' + res.status + '），這次沒有成功。'); }
        );
      }, function () { throw new Error('連不上 Bridge，這次沒有成功。'); });
  }
  function post(path, body) {
    return call(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
  }
  // 伺服器每次都回完整清單：照它重畫。成功回伺服器給的資料，沒成功回 null。
  // revert：連伺服器的清單都拿不到時（斷線），把畫面退回動作之前的樣子
  function settle(promise, target, revert) {
    return promise.then(function (res) {
      var data = res.data || {};
      if (Array.isArray(data.images)) { images = data.images; render(); }
      var errors = data.errors && data.errors.length ? data.errors.join(' ') : '';
      say(target || msg, errors || (res.ok ? '' : '沒有成功，請再試一次。'));
      return res.ok ? data : null;
    }).catch(function (error) {
      if (revert) { images = revert; render(); }
      say(target || msg, error.message);
      return null;
    });
  }

  // ── 畫清單 ──────────────────────────────────────────────────────────────────
  function tool(cls, label, handler) {
    var b = el('button', 'spr-tool ' + cls);
    b.type = 'button';
    b.setAttribute('aria-label', label);
    b.addEventListener('click', handler);
    return b;
  }

  function tile(img, position, total) {
    var li = el('li', 'spr-img');
    li.dataset.id = img.id;
    li.style.setProperty('--ar', Math.max(0.66, Math.min(2.3, img.w / img.h)).toFixed(3));
    li.draggable = true;

    var pic = el('a', 'spr-img-pic');
    pic.href = fileUrl(img);
    pic.draggable = false;
    pic.setAttribute('aria-label', '放大：' + img.label + (img.meta ? ' ' + img.meta : ''));
    var thumb = el('img');
    thumb.src = fileUrl(img, '&thumb=1');
    thumb.alt = '';
    thumb.loading = 'lazy';
    thumb.draggable = false;
    pic.appendChild(thumb);
    pic.addEventListener('click', function (e) { e.preventDefault(); openView(img.id); });
    li.appendChild(pic);

    var pick = el('button', 'spr-img-pick', img.selected ? String(position) : '');
    pick.type = 'button';
    pick.setAttribute('aria-pressed', img.selected ? 'true' : 'false');
    pick.setAttribute('aria-label', '要發：' + img.label);
    pick.addEventListener('click', function () {
      var ids = selectedIds();
      saveOrder(img.selected ? ids.filter(function (i) { return i !== img.id; }) : ids.concat(img.id));
    });
    li.appendChild(pick);

    var tools = el('div', 'spr-img-tools');
    if (img.selected && total > 1) {
      if (position > 1) tools.appendChild(tool('spr-tool--prev', '往前移', function () { move(img.id, -1); }));
      if (position < total) tools.appendChild(tool('spr-tool--next', '往後移', function () { move(img.id, 1); }));
    }
    if (img.removable) tools.appendChild(tool('spr-tool--del', '移除', function () { remove(img); }));
    if (tools.children.length) li.appendChild(tools);

    var cap = el('p', 'spr-img-cap');
    cap.appendChild(el('b', '', img.label));
    if (img.id === 'square-cover') {
      var adjust = el('a', 'sho-lk', '調整');
      adjust.href = boot.coverHref;
      cap.appendChild(adjust);
    } else if (img.meta) {
      var meta = el('span', '', img.meta);
      meta.title = img.meta;
      cap.appendChild(meta);
    }
    li.appendChild(cap);

    li.addEventListener('dragstart', function (e) {
      dragId = img.id;
      e.dataTransfer.effectAllowed = 'move';
      e.dataTransfer.setData('text/plain', img.id);
      li.classList.add('is-drag');
    });
    li.addEventListener('dragend', function () { dragId = null; unmark(); li.classList.remove('is-drag'); });
    return li;
  }

  function ghost(label, linkText, href) {
    var li = el('li', 'spr-img spr-img--ghost');
    var a = el('a', 'spr-img-slot', label);
    a.href = href;
    li.appendChild(a);
    var cap = el('p', 'spr-img-cap');
    var link = el('a', 'sho-lk', linkText);
    link.href = href;
    cap.appendChild(link);
    li.appendChild(cap);
    return li;
  }

  function render() {
    var chosen = images.filter(function (i) { return i.selected; });
    var rest = images.filter(function (i) { return !i.selected; });
    onRow.textContent = '';
    offRow.textContent = '';
    chosen.forEach(function (img, n) { onRow.appendChild(tile(img, n + 1, chosen.length)); });
    if (!chosen.length) onRow.appendChild(el('li', 'spr-imgs-none', '還沒選要發的圖'));
    rest.forEach(function (img) { offRow.appendChild(tile(img)); });
    if (!images.some(function (i) { return i.id === 'square-cover'; })) {
      offRow.appendChild(ghost('方形封面', '排封面', boot.coverHref));
    }
    var add = el('li', 'spr-img spr-img--add');
    var slot = el('button', 'spr-img-slot', uploading ? '上傳中' : '');
    slot.type = 'button';
    slot.disabled = !!uploading;
    slot.setAttribute('aria-label', '加圖');
    slot.addEventListener('click', function () { picker.click(); });
    add.appendChild(slot);
    offRow.appendChild(add);

    countEl.textContent = '要發 ' + chosen.length + ' 張';
    addBtn.disabled = !!uploading;
    if (chosen.length) {
      zip.href = boot.base + '/images/download';
      zip.textContent = '下載 ' + chosen.length + ' 張';
      zip.removeAttribute('aria-disabled');
    } else {
      zip.removeAttribute('href');
      zip.textContent = '下載';
      zip.setAttribute('aria-disabled', 'true');
    }
  }

  // ── 選、排、移除 ────────────────────────────────────────────────────────────
  function saveOrder(ids) {
    var byId = {}, before = images;
    images.forEach(function (i) { byId[i.id] = i; });
    // 先照新順序畫出來，再存；存不進去就畫回伺服器的清單（或動作之前的樣子）
    images = ids.map(function (id) { return Object.assign({}, byId[id], { selected: true }); })
      .concat(images.filter(function (i) { return ids.indexOf(i.id) === -1; })
        .map(function (i) { return Object.assign({}, i, { selected: false }); }));
    render();
    return settle(post('/images/select', { selected: ids }), msg, before);
  }
  function move(id, delta) {
    var ids = selectedIds(), from = ids.indexOf(id), to = from + delta;
    if (from === -1 || to < 0 || to >= ids.length) return;
    ids.splice(to, 0, ids.splice(from, 1)[0]);
    saveOrder(ids).then(function () {
      var again = onRow.querySelector('[data-id="' + CSS.escape(id) + '"] .spr-tool--' + (delta < 0 ? 'prev' : 'next'))
        || onRow.querySelector('[data-id="' + CSS.escape(id) + '"] .spr-tool');
      if (again) again.focus();
    });
  }
  function remove(img) {
    if (!window.confirm('移除「' + (img.kind === 'shot' ? '截圖 ' : '') + img.meta + '」？')) return;
    settle(post('/images/remove', { id: img.id }));
  }

  function upload(files, shotAt, target) {
    var form = new FormData(), skipped = [];
    Array.prototype.forEach.call(files, function (file) {
      if (file.size > boot.maxBytes) skipped.push('「' + file.name + '」太大，沒有收。');
      else form.append('files', file, file.name);
    });
    if (!form.has('files')) { say(target || msg, skipped.join(' ')); return Promise.resolve(null); }
    if (shotAt != null) form.append('shot_at', String(shotAt));
    uploading += 1;
    render();
    return settle(call('/images/upload', { method: 'POST', body: form }).then(function (res) {
      uploading -= 1;
      if (skipped.length) res.data.errors = skipped.concat(res.data.errors || []);
      return res;
    }, function (error) { uploading -= 1; render(); throw error; }), target);
  }

  addBtn.addEventListener('click', function () { picker.click(); });
  picker.addEventListener('change', function () {
    if (picker.files.length) upload(picker.files);
    picker.value = '';
  });

  // ── 拖曳：圖片在兩排之間移動、換順序；從電腦拖檔案進來 ───────────────────────
  function unmark() {
    root.querySelectorAll('.is-before, .is-after').forEach(function (n) { n.classList.remove('is-before', 'is-after'); });
  }
  function hasFiles(e) {
    return !dragId && e.dataTransfer && Array.prototype.indexOf.call(e.dataTransfer.types || [], 'Files') !== -1;
  }
  function side(e, over) {
    var box = over.getBoundingClientRect();
    return e.clientX < box.left + box.width / 2 ? 0 : 1;
  }
  [onRow, offRow].forEach(function (row) {
    row.addEventListener('dragover', function (e) {
      if (!dragId) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = 'move';
      unmark();
      var over = e.target.closest('.spr-img[data-id]');
      if (row === onRow && over && over.dataset.id !== dragId) over.classList.add(side(e, over) ? 'is-after' : 'is-before');
    });
    row.addEventListener('drop', function (e) {
      if (!dragId) return;
      e.preventDefault();
      var id = dragId, ids = selectedIds(), was = ids.indexOf(id);
      var rest = ids.filter(function (i) { return i !== id; });
      unmark();
      if (row === offRow) { if (was !== -1) saveOrder(rest); return; }
      var over = e.target.closest('.spr-img[data-id]');
      if (over && over.dataset.id === id) return;
      var at = over ? rest.indexOf(over.dataset.id) + side(e, over) : rest.length;
      rest.splice(at, 0, id);
      if (rest.join('\n') !== ids.join('\n')) saveOrder(rest);
    });
  });
  root.addEventListener('dragover', function (e) {
    if (!hasFiles(e)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'copy';
    root.classList.add('is-drop');
  });
  root.addEventListener('dragleave', function (e) {
    if (!root.contains(e.relatedTarget)) root.classList.remove('is-drop');
  });
  root.addEventListener('drop', function (e) {
    if (!hasFiles(e)) return;
    e.preventDefault();
    root.classList.remove('is-drop');
    upload(e.dataTransfer.files);
  });
  // 檔案沒對準圖片區就放手：不要讓瀏覽器把整頁換成那張圖（草稿還沒存）
  ['dragover', 'drop'].forEach(function (name) {
    window.addEventListener(name, function (e) { if (hasFiles(e)) e.preventDefault(); });
  });

  // ── 兩個視窗共用：關閉鈕、點背景關 ──────────────────────────────────────────
  root.querySelectorAll('dialog').forEach(function (dialog) {
    dialog.addEventListener('click', function (e) {
      if (e.target === dialog || e.target.closest('[data-spi-close]')) dialog.close();
    });
  });

  // ── 看大圖 ──────────────────────────────────────────────────────────────────
  var view = q('[data-spi-view]'), viewImg = q('[data-spi-view-img]');
  var viewTitle = q('[data-spi-view-title]'), viewSave = q('[data-spi-view-save]');
  var viewing = null;
  function showView(id) {
    var img = images.filter(function (i) { return i.id === id; })[0];
    if (!img) return;
    viewing = id;
    viewImg.src = fileUrl(img);
    viewImg.alt = img.label + (img.meta ? ' ' + img.meta : '');
    viewTitle.textContent = img.label + (img.meta ? '　' + img.meta : '');
    viewSave.href = fileUrl(img, '&download=1');
    var only = images.length < 2;
    q('[data-spi-view-prev]').hidden = only;
    q('[data-spi-view-next]').hidden = only;
  }
  function stepView(delta) {
    var ids = images.map(function (i) { return i.id; });
    var at = ids.indexOf(viewing);
    if (at === -1 || ids.length < 2) return;
    showView(ids[(at + delta + ids.length) % ids.length]);
  }
  function openView(id) { showView(id); if (!view.open) view.showModal(); }
  q('[data-spi-view-prev]').addEventListener('click', function () { stepView(-1); });
  q('[data-spi-view-next]').addEventListener('click', function () { stepView(1); });
  view.addEventListener('keydown', function (e) {
    if (e.key === 'ArrowLeft') { e.preventDefault(); stepView(-1); }
    if (e.key === 'ArrowRight') { e.preventDefault(); stepView(1); }
  });
  view.addEventListener('close', function () { viewImg.removeAttribute('src'); });

  // ── 從成片截圖 ──────────────────────────────────────────────────────────────
  var shot = q('[data-spi-shotdlg]'), video = q('[data-spi-video]'), grab = q('[data-spi-grab]');
  var tc = q('[data-spi-tc]'), shotMsg = q('[data-spi-shotmsg]'), got = q('[data-spi-got]'), chList = q('[data-spi-ch]');
  var FRAME = 1 / 30;
  var source = null, grabbing = false;

  function remembered() { try { return localStorage.getItem('spi-video-src'); } catch (e) { return null; } }
  function setSource(key) {
    var at = video.currentTime || 0;
    source = key;
    try { localStorage.setItem('spi-video-src', key); } catch (e) { /* 記不住就算了 */ }
    root.querySelectorAll('[data-spi-src]').forEach(function (tab) {
      tab.setAttribute('aria-pressed', tab.dataset.spiSrc === key ? 'true' : 'false');
    });
    say(shotMsg, '');
    video.preload = 'auto';
    video.src = boot.base + '/video?src=' + key;
    video.load();
    if (at) video.addEventListener('loadedmetadata', function () { video.currentTime = at; }, { once: true });
    ready();
  }
  function ready() { grab.disabled = grabbing || video.readyState < 2 || video.seeking; }
  function tick() {
    var t = video.currentTime || 0;
    tc.textContent = timecode(t);
    var current = -1;
    boot.chapters.forEach(function (c, n) { if (c.t <= t + 0.05) current = n; });
    chList.querySelectorAll('button').forEach(function (b, n) {
      if (n === current) b.setAttribute('aria-current', 'true'); else b.removeAttribute('aria-current');
    });
  }
  function seek(t) {
    video.pause();
    video.currentTime = Math.max(0, Math.min(video.duration || t, t));
  }

  if (boot.video.length) {
    shotBtn.hidden = false;
    root.querySelectorAll('[data-spi-src]').forEach(function (tab) {
      tab.hidden = boot.video.indexOf(tab.dataset.spiSrc) === -1;
      tab.addEventListener('click', function () { if (source !== tab.dataset.spiSrc) setSource(tab.dataset.spiSrc); });
    });
    q('[data-spi-srcs]').hidden = boot.video.length < 2;
    boot.chapters.forEach(function (c) {
      var li = el('li'), b = el('button');
      b.type = 'button';
      b.appendChild(el('span', '', c.at));
      b.appendChild(el('b', '', c.title));
      b.addEventListener('click', function () { seek(c.t); });
      li.appendChild(b);
      chList.appendChild(li);
    });
    chList.hidden = !boot.chapters.length;

    shotBtn.addEventListener('click', function () {
      if (!source) setSource(boot.video.indexOf(remembered()) !== -1 ? remembered() : boot.video[0]);
      shot.showModal();
    });
    shot.addEventListener('close', function () { video.pause(); });
    ['loadeddata', 'canplay', 'seeking', 'seeked', 'waiting', 'emptied'].forEach(function (name) {
      video.addEventListener(name, ready);
    });
    ['timeupdate', 'seeked', 'loadedmetadata'].forEach(function (name) { video.addEventListener(name, tick); });
    video.addEventListener('error', function () { say(shotMsg, '影片載不進來。'); ready(); });
    root.querySelectorAll('[data-spi-step]').forEach(function (b) {
      b.addEventListener('click', function () { seek((video.currentTime || 0) + Number(b.dataset.spiStep) * FRAME); });
    });

    grab.addEventListener('click', function () {
      video.pause();
      var at = video.currentTime;
      var canvas = document.createElement('canvas');
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      try {
        canvas.getContext('2d').drawImage(video, 0, 0);
      } catch (e) { say(shotMsg, '這一格截不下來。'); return; }
      grabbing = true;
      ready();
      canvas.toBlob(function (blob) {
        var done = function () { grabbing = false; ready(); };
        if (!blob) { say(shotMsg, '這一格截不下來。'); done(); return; }
        upload([new File([blob], 'shot.jpg', { type: 'image/jpeg' })], at, shotMsg).then(function (data) {
          done();
          var id = data && data.added && data.added[0];
          var img = id && images.filter(function (i) { return i.id === id; })[0];
          if (!img) return;
          var li = el('li'), thumb = el('img');
          thumb.src = fileUrl(img, '&thumb=1');
          thumb.alt = '截圖 ' + img.meta;
          li.appendChild(thumb);
          li.appendChild(el('span', '', img.meta));
          got.appendChild(li);
        });
      }, 'image/jpeg', 0.92);
    });
  }

  render();
})();
