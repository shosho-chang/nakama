/* 社群貼文封面版型 — 繪製邏輯（搭配 social-cover.css）。
 *
 *   const cover = SocialCover.mount(rootEl, { assetUrl: name => url });
 *   cover.draw(recipe, { selected: "title" });   // recipe = SocialCoverRecipeV1（JSON）
 *   await cover.ready();                         // 圖片與字型都載入後 resolve（出圖用）
 *
 * recipe 欄位與 shared/schemas/social_cover.py 一一對應；來賓去背是本集 packaging/cutouts/
 * 裡的檔名，由 assetUrl 轉成實際網址（Bridge 走 asset 路由、桌機出圖走 file://）。
 */
(function (global) {
  "use strict";

  // 圖層順序＝編輯頁分頁的順序。每層：拖曳改哪兩個欄位、滾輪改哪個欄位。
  const LAYERS = [
    ["person", "來賓", "person.x", "person.y", "person.h"],
    ["title", "標題", "title.x", "title.y", "title.size"],
    ["ep", "EP", "ep.x", "ep.y", "ep.size"],
    ["guest", "來賓標", "guest.x", "guest.y", "guest.size"],
    ["topics", "重點", "topics.x", "topics.y", "topics.size"],
    ["logo", "標誌", "logo.x", "logo.y", "logo.w"],
  ];

  function el(tag, cls, parent) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (parent) parent.append(e);
    return e;
  }

  function loaded(img) {
    if (!img.getAttribute("src")) return Promise.resolve();
    if (img.complete && img.naturalWidth) return Promise.resolve();
    return new Promise(r => { img.addEventListener("load", r, {once: true}); img.addEventListener("error", r, {once: true}); });
  }

  // 一行標題：第一個出現的橘字詞上色，其他照原字
  function line(parent, text, hl) {
    const i = hl ? text.indexOf(hl) : -1;
    if (i < 0) { parent.append(text); return false; }
    parent.append(text.slice(0, i));
    el("b", "", parent).textContent = hl;
    parent.append(text.slice(i + hl.length));
    return true;
  }

  function mount(root, opts) {
    opts = opts || {};
    const assetUrl = opts.assetUrl || (p => p);
    root.classList.add("scv");
    root.innerHTML = "";
    el("div", "scv-ground", root);
    const panel = el("div", "scv-panel", root);
    const layer = (tag, role) => { const e = el(tag, "scv-layer scv-" + role, root); e.dataset.role = role; return e; };
    const logo = layer("div", "logo");
    const ep = layer("div", "ep");
    const title = layer("div", "title");
    el("span", "scv-bar", title);
    const h1 = el("h1", "", title);
    const guest = layer("div", "guest");
    const topics = layer("div", "topics");
    const person = layer("img", "person");
    person.alt = ""; person.draggable = false;

    let last = null, lastOpts = {};
    const setSrc = (img, url) => { if (img.dataset.src !== url) { img.src = url; img.dataset.src = url; } };
    person.addEventListener("load", () => last && draw(last, lastOpts));
    const place = (node, x, y, size) => Object.assign(node.style, {left: x + "px", top: y + "px", fontSize: size + "px"});

    function draw(r, o) {
      last = r; lastOpts = o || {};
      panel.style.clipPath = `polygon(0 0, ${r.split.top}px 0, ${r.split.bottom}px 100%, 0 100%)`;

      Object.assign(logo.style, {left: r.logo.x + "px", top: r.logo.y + "px", width: r.logo.w + "px"});

      place(ep, r.ep.x, r.ep.y, r.ep.size);
      ep.textContent = r.ep.text || "";
      ep.style.display = r.ep.text ? "" : "none";

      place(title, r.title.x, r.title.y, r.title.size);
      h1.textContent = "";
      let marked = false;
      (r.title.lines || []).forEach((text, i) => {
        if (i) el("br", "", h1);
        marked = line(h1, text, marked ? "" : r.title.hl) || marked;
      });
      title.style.display = (r.title.lines || []).some(Boolean) ? "" : "none";

      place(guest, r.guest.x, r.guest.y, r.guest.size);
      guest.textContent = r.guest.text || "";
      guest.style.display = r.guest.text ? "" : "none";

      place(topics, r.topics.x, r.topics.y, r.topics.size);
      topics.textContent = "";
      (r.topics.items || []).filter(Boolean).forEach((text, i) => {
        const row = el("span", "", topics);
        el("i", "", row).textContent = String(i + 1).padStart(2, "0");
        el("em", "", row).textContent = text;
      });
      topics.style.display = topics.childElementCount ? "" : "none";

      const p = r.person;
      if (p.src) setSrc(person, assetUrl(p.src));
      Object.assign(person.style, {left: p.x + "px", top: p.y + "px", height: p.h + "px",
        transform: p.flip ? "scaleX(-1)" : "", display: p.src ? "" : "none"});

      root.classList.toggle("editing", !!lastOpts.selected);
      root.querySelectorAll(".scv-layer").forEach(l => l.classList.toggle("sel", l.dataset.role === lastOpts.selected));
    }

    async function ready() {
      // 花紋與標誌是 CSS 背景圖，不在 document.images 裡：另外載一次，確定截圖時已經畫上
      const backgrounds = [...root.querySelectorAll(".scv-ground, .scv-logo")].map(node => {
        const m = /url\("?([^")]+)"?\)/.exec(getComputedStyle(node).backgroundImage);
        return m ? new Promise(res => { const im = new Image(); im.onload = im.onerror = res; im.src = m[1]; }) : null;
      });
      await Promise.all([loaded(person), document.fonts.ready, ...backgrounds]);
      if (last) draw(last, lastOpts);
    }

    return {draw, ready, root};
  }

  global.SocialCover = {mount, LAYERS};
})(window);
