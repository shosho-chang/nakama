/* IG 限時動態的圖：把這一集的字和畫面排進版型。字太長就縮小，詞不會被切成兩行。
   window.STORY 由 scripts/render_ig_stories.py 給：
   { kind, number, title, titleEm, fullTitle, ring, description, minutes, intro, assets, brand, cover,
     sticker: {x, y}, quote: { src, text: [...], face: [x0,y0,x1,y1], mouth: [x,y] } }
   face、mouth 是畫面比例（0–1）；sticker 是連結貼紙的左緣中點。 */
(function () {
  'use strict';
  var s = window.STORY, root = document.getElementById('c'), SHOW = '張修修的不正常人類研究所';
  var W = 1080, NS = 'http://www.w3.org/2000/svg';
  root.className = s.kind;

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function img(src, cls) { var n = el('img', cls); n.decoding = 'sync'; n.src = src; n.alt = ''; return n; }
  function svg(viewBox, inside, cls) {
    var n = document.createElementNS(NS, 'svg');
    n.setAttribute('viewBox', viewBox);
    n.setAttribute('fill', 'none');
    if (cls) n.setAttribute('class', cls);
    n.innerHTML = inside;
    return n;
  }

  /* ── 斷詞與縮字 ─────────────────────────────────────────────────────────── */
  /* 一個詞包成一塊不換行；後標點跟著前一個詞、前引號跟著後一個詞 */
  function words(text) {
    var out = [], open = '';
    Array.from(new Intl.Segmenter('zh-Hant', { granularity: 'word' }).segment(text), function (x) { return x.segment; })
      .forEach(function (w) {
        if (/^[「『《（(]+$/.test(w)) { open += w; return; }
        if (/^[，。、？！：；」』》）)…]+$/.test(w) && out.length && !open) { out[out.length - 1] += w; return; }
        out.push(open + w); open = '';
      });
    if (open) out.push(open);
    return out;
  }
  function addWords(node, text) {
    words(text).forEach(function (w) { node.append(/^\s+$/.test(w) ? document.createTextNode(w) : el('b', '', w)); });
  }
  /* 要標的詞前後有引號，就連引號一起標 */
  function span(text, word) {
    var at = word ? text.indexOf(word) : -1, end = at + (word || '').length;
    if (at > 0 && /[「『《]/.test(text[at - 1]) && /[」』》]/.test(text[end] || '')) { at -= 1; end += 1; }
    return { at: at, end: at < 0 ? -1 : end };
  }
  /* 節目版的標題：每個子句自己一行，em 框住的字不拆，緊跟著的標點也框進去 */
  function clauses(node, text, em, stop) {
    var m = span(text, em), from = m.at, to = m.end;
    if (to > 0 && /[？！。]/.test(text[to] || '')) to += 1;
    var cuts = [0];
    for (var i = 1; i < text.length; i++) {
      if (stop.test(text[i - 1]) && !/[，。？！：；」』》）]/.test(text[i]) && !(i > from && i < to)) cuts.push(i);
    }
    if (from > 0 && cuts.indexOf(from) < 0) cuts.push(from);
    cuts.sort(function (a, b) { return a - b; });
    cuts.push(text.length);
    for (var c = 0; c < cuts.length - 1; c++) {
      var a = cuts[c], b = cuts[c + 1], line = el('span', 'cl');
      if (from >= a && to <= b && from >= 0) {
        addWords(line, text.slice(a, from));
        line.append(el('em', '', text.slice(from, to)));
        addWords(line, text.slice(to, b));
      } else addWords(line, text.slice(a, b));
      node.append(line);
    }
  }
  /* 平台頁面的標題：照平台的排法自然換行，只有要圈的詞不拆開 */
  function titled(node, text, word) {
    var m = span(text, word);
    if (m.at < 0) { node.textContent = text; return null; }
    var hit = el('span', 'hit', text.slice(m.at, m.end));
    node.append(text.slice(0, m.at), hit, text.slice(m.end));
    return hit;
  }
  function fit(node, min) {
    var style = getComputedStyle(node), size = parseFloat(style.fontSize), ratio = parseFloat(style.lineHeight) / size;
    var max = parseFloat(style.maxHeight) || Infinity;
    node.style.maxHeight = 'none';
    function over() {
      var box = node.getBoundingClientRect();
      return box.height > max + 2 || Array.prototype.some.call(node.querySelectorAll('b, em, .hit'), function (x) {
        var r = x.getBoundingClientRect();
        return r.right > box.right + 2 || r.left < box.left - 2;
      });
    }
    while (over() && size > min) {
      size -= 1;
      node.style.fontSize = size + 'px';
      node.style.lineHeight = size * ratio + 'px';
    }
    return !over();
  }

  /* ── 手繪 ───────────────────────────────────────────────────────────────── */
  var ink = svg('0 0 1080 1920', '', 'ink');
  function path(d, fill) {
    var p = document.createElementNS(NS, 'path');
    p.setAttribute('d', d);
    if (fill) p.setAttribute('fill', fill);
    ink.append(p);
    return p;
  }
  function join(points) { return points.map(function (p) { return p[0].toFixed(1) + ' ' + p[1].toFixed(1); }).join('L'); }
  /* 圈起來：一筆畫完、頭尾疊一點；兩端收細、中段加粗 */
  function ring(hit, ry) {
    if (!hit) return;
    var b = hit.getBoundingClientRect(), x = b.x + b.width / 2, y = b.y + b.height / 2 + 2, rx = b.width / 2 + 8, line = [];
    for (var i = 0; i <= 80; i++) {
      var t = i / 80, a = -2.05 + t * (Math.PI * 2 + 0.5), k = 1 + 0.045 * (t - 0.45);
      line.push([x + rx * k * Math.cos(a) + ry * 0.1 * Math.sin(a), y + ry * (k + 0.05 * t) * Math.sin(a) - 6 * t + 3]);
    }
    var p = path('M' + join(line)), L = p.getTotalLength(), n = Math.ceil(L / 5), l = [], r = [];
    for (var j = 0; j <= n; j++) {
      var u = j / n, e = p.getPointAtLength(Math.max(0, L * u - 1)), f = p.getPointAtLength(Math.min(L, L * u + 1)), c = p.getPointAtLength(L * u);
      var q = Math.hypot(f.x - e.x, f.y - e.y) || 1, nx = -(f.y - e.y) / q, ny = (f.x - e.x) / q;
      var h = 6 * Math.min(1, 0.55 + u * 9) * Math.min(1, 0.3 + (1 - u) * 5) * (1 + 0.13 * Math.sin(u * 7 + 1) + 0.05 * Math.sin(u * 31));
      l.push([c.x + nx * h, c.y + ny * h]);
      r.unshift([c.x - nx * h, c.y - ny * h]);
    }
    p.setAttribute('d', 'M' + join(l.concat(r)) + 'Z');
    p.setAttribute('fill', '#f57331');
    p.setAttribute('stroke', '#f57331');
    p.setAttribute('stroke-width', '2.5');
    p.setAttribute('stroke-linejoin', 'round');
  }

  /* ── 對話框 ─────────────────────────────────────────────────────────────── */
  var ruler = document.createElement('canvas').getContext('2d');
  function wide(text, size) { ruler.font = '900 ' + size + 'px "Noto Sans TC"'; return ruler.measureText(text).width; }
  /* 一句字幕太長就在詞的中間斷成差不多長的兩行；空格（講話的停頓）優先 */
  function wrap(text, size, max) {
    if (wide(text, size) <= max) return [text];
    var w = words(text), best = null;
    for (var i = 1; i < w.length; i++) {
      var a = w.slice(0, i).join('').trim(), b = w.slice(i).join('').trim();
      if (!a || !b) continue;
      var pause = /\s$/.test(w[i - 1]) || /^\s/.test(w[i]);
      var cost = Math.max(wide(a, size), wide(b, size)) * (pause ? 0.75 : 1);
      if (!best || cost < best.cost) best = { a: a, b: b, cost: cost };
    }
    return best ? wrap(best.a, size, max).concat(wrap(best.b, size, max)) : [text];
  }
  /* 行數最少的優先，一樣多行就用最大的字。place(w, h) 回對話框的左上角，放不下回 null */
  function bubble(text, sizes, maxText, place, tip) {
    var best = {};
    sizes.forEach(function (size) {
      var lines = [].concat.apply([], text.map(function (t) { return wrap(t, size, maxText); }));
      var tw = Math.max.apply(null, lines.map(function (t) { return wide(t, size); }));
      var w = tw * (lines.length > 1 ? 1.26 : 1.18) + 44, h = lines.length * size * 1.36 * 1.2 + 50;
      var at = lines.length <= 5 && tw <= maxText + 2 && place(w, h);
      if (at && (!best.lines || lines.length < best.lines.length)) best = { lines: lines, size: size, x: at.x + w / 2, y: at.y + h / 2, w: w, h: h, tip: tip };
    });
    return best.lines ? best : null;
  }
  function draw(b) {
    if (!b) return false;
    var lines = b.lines, size = b.size, cx = b.x, cy = b.y, rx = b.w / 2, ry = b.h / 2, tip = b.tip;
    var toward = Math.atan2((tip.y - cy) / ry, (tip.x - cx) / rx), half = 30 / Math.min(rx, ry * 1.6), pts = [];
    function edge(a) {
      var c = Math.cos(a), q = Math.sin(a), k = Math.pow(Math.pow(Math.abs(c), 2.7) + Math.pow(Math.abs(q), 2.7), -1 / 2.7);
      k *= 1 + 0.012 * Math.sin(a * 3 + 0.8);
      return [cx + rx * k * c, cy + ry * k * q];
    }
    for (var i = 0; i <= 90; i++) pts.push(edge(toward + half + (Math.PI * 2 - half * 2) * i / 90));
    /* 尾巴兩邊往同一邊彎，像手畫的 */
    var a = pts[pts.length - 1], b = pts[0], bend = 0.16;
    var nx = -(tip.y - (a[1] + b[1]) / 2) * bend, ny = (tip.x - (a[0] + b[0]) / 2) * bend;
    function curve(p) { return ((p[0] + tip.x) / 2 + nx).toFixed(1) + ' ' + ((p[1] + tip.y) / 2 + ny).toFixed(1); }
    path('M' + join(pts) + 'Q' + curve(a) + ' ' + tip.x.toFixed(1) + ' ' + tip.y.toFixed(1) +
      'Q' + curve(b) + ' ' + b[0].toFixed(1) + ' ' + b[1].toFixed(1) + 'Z', '#fff');
    var say = el('div', 'say');
    lines.forEach(function (t) { say.append(el('div', '', t)); });
    say.style.fontSize = size + 'px';
    say.style.left = cx + 'px';
    say.style.top = cy + 'px';
    root.append(say);
    return true;
  }
  /* 尾巴尖端：從嘴巴往 from 的方向走 gap，停在臉的外面 */
  function near(mouth, from, gap) {
    var k = Math.hypot(from.x - mouth.x, from.y - mouth.y) || 1;
    return { x: mouth.x + (from.x - mouth.x) / k * gap, y: mouth.y + (from.y - mouth.y) / k * gap };
  }

  /* ── 四張 ───────────────────────────────────────────────────────────────── */
  /* 節目的臉站在連結貼紙左邊 */
  function face() {
    var f = img(s.brand + 'ig-story-face.png', 'face');
    f.style.left = s.sticker.x - 133 + 'px';
    f.style.top = s.sticker.y + 'px';
    return f;
  }

  function show() {
    var h = el('h1'), intro = el('p', 'intro'), hd = el('div', 'hd');
    hd.append(img(s.assets + 'face-mark-black.png'), el('span', '', SHOW + ' EP' + s.number));
    clauses(h, s.title, s.titleEm, /[，。？！：；]/);
    clauses(intro, s.intro, '', /[，。、]/);
    root.append(hd, el('div', 'rule'), h, img(s.cover, 'cover'), intro);
    return fit(h, 56) && fit(intro, 32);
  }

  function youtube() {
    var top = el('div', 'top'), h = el('h1'), by = el('div', 'by'), photo = el('div', 'photo'), hit = titled(h, s.fullTitle, s.ring);
    by.append(img(s.brand + 'ig-story-avatar.png'), el('span', '', SHOW));
    top.append(h, by);
    photo.append(img(s.quote.src));
    root.append(photo, el('div', 'grip'), top, svg('0 0 24 24', '<path d="M4 4l16 16M20 4L4 20" stroke="#fff" stroke-width="2.1"/>', 'close'),
      el('div', 'desc', s.description), face());
    var ok = fit(h, 40);
    ring(hit, parseFloat(getComputedStyle(h).fontSize) * 0.84);
    var f = s.quote.face, x0 = f[0] * W, x1 = f[2] * W, y0 = 150 + f[1] * 607, y1 = 150 + f[3] * 607, fw = x1 - x0;
    var mouth = { x: s.quote.mouth[0] * W, y: 150 + s.quote.mouth[1] * 607 };
    var sides = ['right', 'left'].map(function (side) {
      var gap = fw * 0.3 + 18, room = side === 'right' ? W - 18 - (x1 + gap) : x0 - gap - 18;
      return bubble(s.quote.text, [50, 48, 46, 44, 42, 40, 38], (room - 44) / 1.26, function (w, h2) {
        var x = side === 'right' ? Math.min(x1 + gap, W - 18 - w) : Math.max(18, x0 - gap - w);
        var y = Math.max(178, Math.min((y0 + y1) / 2 - h2 * 0.7, 735 - h2));
        return w <= room + 1 && h2 < 420 ? { x: x, y: y } : null;
      }, near(mouth, { x: side === 'right' ? x1 + gap : x0 - gap, y: mouth.y - fw * 0.12 }, fw * 0.62));
    });
    /* 來賓右邊是空的背景，左邊有麥克風架：放右邊，除非左邊可以少兩行以上 */
    var right = sides[0], left = sides[1];
    return draw(!right || (left && right.lines.length - left.lines.length > 1) ? left : right) && ok;
  }

  function spotify() {
    var slot = el('div', 'slot'), card = el('div', 'card'), row = el('div', 'row'), text = el('div'), h = el('h1'), mark = el('div', 'mark', 'Spotify');
    var hit = titled(h, 'EP' + s.number + '｜' + s.title, s.ring);
    text.append(h, el('p', '', SHOW));
    row.append(img(s.brand + 'ig-story-cover.png'), text);
    mark.prepend(svg('0 0 24 24', '<path fill="#fff" d="M12.48.01C5.85-.25.27 4.9.01 11.52-.25 18.15 4.9 23.73 11.53 23.99c6.62.26 12.2-4.89 12.46-11.51S19.1.27 12.48.01m5.06 17.58a.72.72 0 0 1-.98.27 14.4 14.4 0 0 0-5.13-1.75 14.4 14.4 0 0 0-5.42.26.72.72 0 0 1-.34-1.39c1.95-.47 3.95-.57 5.96-.29 2 .28 3.9.93 5.64 1.92a.72.72 0 0 1 .27.98m1.58-3.15a.93.93 0 0 1-1.26.38 17.7 17.7 0 0 0-5.98-1.96 17.7 17.7 0 0 0-6.28.24.93.93 0 0 1-.4-1.82 19.5 19.5 0 0 1 6.94-.26 19.5 19.5 0 0 1 6.6 2.16c.45.25.62.81.38 1.26m1.75-3.55a1.15 1.15 0 0 1-1.55.49 21.4 21.4 0 0 0-6.92-2.21 21.4 21.4 0 0 0-7.26.21 1.15 1.15 0 0 1-.45-2.24 23.7 23.7 0 0 1 8.03-.24 23.7 23.7 0 0 1 7.66 2.44c.56.29.78.99.49 1.55"/>'));
    card.append(img(s.cover, 'cover'), row, mark);
    slot.append(card);
    root.append(slot, face());
    var ok = fit(h, 34);
    ring(hit, parseFloat(getComputedStyle(h).fontSize) * 0.86);
    return ok;
  }

  function apple(size) {
    var photo = el('div', 'photo'), shot = img(s.quote.src), page = el('div', 'page'), h = el('h1', '', 'EP' + s.number + '｜' + s.fullTitle);
    var by = el('div', 'by'), play = el('div', 'play'), hours = Math.floor(s.minutes / 60), rest = s.minutes % 60;
    by.append(img(s.brand + 'ig-story-cover.png'), el('span', '', SHOW), svg('0 0 24 24', '<path d="M8 3l9 9-9 9"/>'));
    play.append(svg('0 0 34 38', '<path d="M3 4.5v29a2.5 2.5 0 0 0 3.8 2.1l24-14.5a2.5 2.5 0 0 0 0-4.2l-24-14.5A2.5 2.5 0 0 0 3 4.5z" fill="#fff"/>'),
      el('span', '', [hours ? hours + ' 小時' : '', rest || !hours ? rest + ' 分鐘' : ''].filter(Boolean).join(' ')));
    page.append(h, by, play, el('p', 'more', s.description.split('\n')[0]));
    photo.append(shot);
    root.append(photo, page, face());
    var ok = fit(h, 48);
    /* 來賓放大到臉高 330px 左右，臉在中間偏右，左下留給對話框 */
    var f = s.quote.face, scale = Math.max(1180 / size.h, Math.min(1.75, 330 / ((f[3] - f[1]) * size.h)));
    var w = size.w * scale, h2 = size.h * scale;
    var left = Math.min(0, Math.max(W - w, 640 - (f[0] + f[2]) / 2 * w)), up = Math.max(1180 - h2, Math.min(70, 480 - (f[1] + f[3]) / 2 * h2));
    shot.style.width = w + 'px';
    shot.style.left = left + 'px';
    shot.style.top = up + 'px';
    var x0 = left + f[0] * w, x1 = left + f[2] * w, y1 = up + f[3] * h2, fw = x1 - x0, onLeft = (x0 + x1) / 2 >= 500;
    /* 尾巴往上伸到下巴旁邊，不碰到臉 */
    return draw(bubble(s.quote.text, [54, 52, 50, 48, 46, 44, 42], 470, function (bw, bh) {
      var y = Math.max(y1 + 72, 700), x = onLeft ? Math.max(34, x0 + fw * 0.12 - bw) : Math.min(W - 34 - bw, x1 - fw * 0.12);
      return y + bh <= 1042 ? { x: x, y: y } : null;
    }, { x: onLeft ? x0 + fw * 0.1 : x1 - fw * 0.1, y: y1 - 4 })) && ok;
  }

  /* 圈和對話框是量畫面上的位置畫的，所以等圖都載完（window load，圖由頁面先載好）才排。
     左上角那個洋紅色的點在全部排好、放得下之後才拿掉——render_ig_stories 看到它還在，
     就不收這張圖 */
  var flag = el('i', 'unfinished');
  document.body.append(flag);
  root.append(ink);
  addEventListener('load', function () {
    var photo = s.quote && Array.from(document.images).find(function (i) { return i.src === new URL(s.quote.src, location).href; });
    var made = { show: show, youtube: youtube, spotify: spotify, apple: apple }[s.kind](photo && { w: photo.naturalWidth, h: photo.naturalHeight });
    var loaded = Array.from(document.images).every(function (i) { return i.complete && i.naturalWidth; });
    if (made && loaded) flag.remove();
  });
})();
