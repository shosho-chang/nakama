/* /bridge/social-cover/<集數> 互動：選圖層 → 拖曳搬位置／滾輪調大小（方向鍵與 +/− 也可以）、
 * 右欄改內容、挑去背、存配方（桌機出圖）。做法比照 bridge-youtube-packaging.js；
 * 版型繪製在 social-cover.js，跟出圖共用。 */
(function () {
  "use strict";
  const BOOT = JSON.parse(document.getElementById("scp-boot").textContent);
  const base = BOOT.base, S = BOOT.recipe, SIZE = 1080;
  const enc = p => encodeURIComponent(p);
  const $ = s => document.querySelector(s);
  const get = k => k.split(".").reduce((o, p) => o[p], S);
  const set = (k, v) => { const ps = k.split("."), last = ps.pop(); ps.reduce((o, p) => o[p], S)[last] = v; };

  const cover = SocialCover.mount($("#cover"), {assetUrl: p => `${base}/asset?p=${enc(p)}`});
  const LAYERS = SocialCover.LAYERS;   // [role, 名稱, x 欄位, y 欄位, 大小欄位]
  const layer = role => LAYERS.find(l => l[0] === role);
  let sel = "person";
  function draw() {
    cover.draw(S, {selected: sel});
    const [, label, kx, ky, ks] = layer(sel);
    $("#meta").textContent = `${label} x${Math.round(get(kx))} y${Math.round(get(ky))} 大小${Math.round(get(ks))}`;
  }

  // ── 圖層分頁 ──
  const tabs = $("#layers");
  for (const [role, label] of LAYERS) {
    const b = document.createElement("button"); b.className = "ytp-tab"; b.type = "button"; b.textContent = label;
    b.dataset.sel = role; b.setAttribute("aria-pressed", role === sel ? "true" : "false");
    b.onclick = () => {
      sel = role;
      tabs.querySelectorAll("[data-sel]").forEach(x => x.setAttribute("aria-pressed", x === b ? "true" : "false"));
      draw();
    };
    tabs.append(b);
  }

  // ── 舞台縮放、拖曳、滾輪、鍵盤 ──
  const stage = $("#stage"), root = $("#cover");
  let scale = 1;
  const fit = () => { scale = stage.clientWidth / SIZE; root.style.transform = `scale(${scale})`; };
  new ResizeObserver(fit).observe(stage); fit();
  let drag = null;
  stage.addEventListener("pointerdown", e => {
    const [, , kx, ky] = layer(sel);
    drag = {x0: e.clientX, y0: e.clientY, vx: get(kx), vy: get(ky)};
    stage.setPointerCapture(e.pointerId); stage.classList.add("dragging");
  });
  stage.addEventListener("pointermove", e => {
    if (!drag) return;
    const [, , kx, ky] = layer(sel);
    set(kx, drag.vx + (e.clientX - drag.x0) / scale); set(ky, drag.vy + (e.clientY - drag.y0) / scale);
    draw();
  });
  const endDrag = () => { drag = null; stage.classList.remove("dragging"); };
  stage.addEventListener("pointerup", endDrag); stage.addEventListener("pointercancel", endDrag);
  const resize = factor => { const ks = layer(sel)[4]; set(ks, Math.max(10, get(ks) * factor)); draw(); };
  stage.addEventListener("wheel", e => { e.preventDefault(); resize(e.deltaY < 0 ? 1.03 : 1 / 1.03); }, {passive: false});
  const NUDGE = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]};
  stage.addEventListener("keydown", e => {
    if (NUDGE[e.key]) {
      const [, , kx, ky] = layer(sel), step = e.shiftKey ? 10 : 1;
      set(kx, get(kx) + NUDGE[e.key][0] * step); set(ky, get(ky) + NUDGE[e.key][1] * step);
    } else if (e.key === "+" || e.key === "=") resize(1.03);
    else if (e.key === "-" || e.key === "_") resize(1 / 1.03);
    else return;
    e.preventDefault(); draw();
  });

  // ── 欄位 ↔ 配方 ──
  document.querySelectorAll("[data-k]").forEach(el => {
    const k = el.dataset.k;
    if (el.type === "checkbox") { el.checked = !!get(k); el.onchange = () => { set(k, el.checked); draw(); }; }
    else { el.value = get(k); el.oninput = () => { set(k, el.type === "range" ? +el.value : el.value); draw(); }; }
  });
  // 多行欄位：一行一個（標題的斷行、重點的每一條）
  const linesOf = el => el.value.split("\n").map(s => s.trim()).filter(Boolean).slice(0, +el.dataset.max || 6);
  const fitArea = el => { el.style.height = "auto"; el.style.height = el.scrollHeight + 2 + "px"; };
  document.querySelectorAll("[data-lines]").forEach(el => {
    el.value = (get(el.dataset.lines) || []).join("\n");
    el.oninput = () => { set(el.dataset.lines, linesOf(el)); fitArea(el); draw(); chapters(); };
    requestAnimationFrame(() => fitArea(el));
  });

  // ── 重點候選：描述裡的章節標題，點一下加進／拿掉 ──
  function chapters() {
    const box = $("#chapters"), area = $("#f-topics"), max = +area.dataset.max;
    box.innerHTML = "";
    for (const text of BOOT.chapters) {
      const on = S.topics.items.includes(text);
      const b = document.createElement("button"); b.className = "ytp-opt"; b.type = "button"; b.textContent = text;
      b.setAttribute("aria-pressed", on ? "true" : "false");
      b.disabled = !on && S.topics.items.length >= max;
      b.onclick = () => {
        S.topics.items = on ? S.topics.items.filter(x => x !== text) : S.topics.items.concat(text);
        area.value = S.topics.items.join("\n"); fitArea(area); draw(); chapters();
      };
      box.append(b);
    }
  }
  chapters();

  // ── 來賓去背 ──
  const thumbs = $("#cutouts");
  for (const name of BOOT.cutouts) {
    const b = document.createElement("button"); b.type = "button"; b.title = name;
    b.setAttribute("aria-pressed", S.person.src === name ? "true" : "false");
    const im = document.createElement("img"); im.src = `${base}/thumb?p=${enc(name)}`; im.alt = name; im.loading = "lazy";
    b.append(im);
    b.onclick = () => {
      S.person.src = name;
      thumbs.querySelectorAll("button").forEach(x => x.setAttribute("aria-pressed", x === b ? "true" : "false"));
      draw();
    };
    thumbs.append(b);
  }

  // ── 存配方 → 桌機出圖 → 輪詢狀態 ──
  let polling = null;
  function showStatus(st) {
    const el = $("#render-state");
    el.classList.remove("err");
    if (!st || !st.has_recipe) { el.textContent = ""; return false; }
    let waiting = false;
    if (st.render_error) { el.textContent = "出圖失敗：" + st.render_error; el.classList.add("err"); }
    else if (st.needs_render) { el.textContent = "出圖中…"; waiting = true; }
    else if (st.rendered_at) {
      const d = new Date(st.rendered_at);
      el.textContent = `已出圖 ${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
    }
    if (st.png_version && !st.needs_render) {
      $("#result").hidden = false;
      $("#result-full").src = `${base}/cover.png?v=${st.png_version}`;
      $("#result-small").src = `${base}/cover.png?small=1&v=${st.png_version}`;
    }
    return waiting;
  }
  function poll() {
    clearTimeout(polling);
    polling = setTimeout(async () => {
      try { if (showStatus(await (await fetch(`${base}/status`)).json())) poll(); }
      catch (e) { poll(); }
    }, 1500);
  }
  $("#save").onclick = async () => {
    const btn = $("#save"); btn.disabled = true;
    try {
      const r = await fetch(`${base}/cover`, {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({recipe: S})});
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || j.detail || r.status);
      if (showStatus(j)) poll();
    } catch (err) { $("#render-state").textContent = "存配方失敗：" + err.message; $("#render-state").classList.add("err"); }
    btn.disabled = false;
  };
  if (showStatus(BOOT.status)) poll();

  document.fonts.ready.then(draw);
  draw();
})();
