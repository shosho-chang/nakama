"""Podcast pipeline 全流程圖＋開發進度（`/bridge/podcast-pipeline`）：讀檔、檢查、排版。

內容在 ``docs/pages/podcast_pipeline.yaml``——手工維護、走 docs 快速通道（見
``thousand_sunny/doc_pages.py`` 與 ``docs/pages/README.md``）。這個模組只負責三件事：
讀它、檢查格式（快速通道不跑 CI 測試，壞檔要在這裡說清楚錯在哪），以及把流程排成
inline SVG。流程圖是 UML 活動圖：黑色粗條＝分頭平行／收回、菱形＝停點。

每次請求都比對檔案修改時間，內容改了就重讀、重排，不用重啟 Bridge。
"""

from __future__ import annotations

import html
import re
import threading
from dataclasses import dataclass
from pathlib import Path

import yaml

from thousand_sunny.doc_pages import DOC_PAGES_DIR

DATA_PATH = DOC_PAGES_DIR / "podcast_pipeline.yaml"

_KINDS = {"step", "res", "hum", "gate"}
_STATUS_COLORS = {"w", "r", "m"}
_GROUP_KEYS = ["live", "rough", "planned"]


class PipelineDocError(ValueError):
    """內容檔讀不了或格式不對。訊息要能直接指到 YAML 裡的位置。"""


@dataclass(frozen=True)
class PipelineDoc:
    as_of: str
    start: str
    phases: list[dict]
    progress: list[dict]
    svg: str


# ───────────────────────── 格式檢查 ─────────────────────────


def _fail(where: str, msg: str) -> None:
    raise PipelineDocError(f"{where}：{msg}")


def _check_node(n: object, where: str) -> None:
    if not isinstance(n, dict) or not str(n.get("t", "")).strip():
        _fail(where, "每個節點都要有 t（標題）")
    if n.get("k", "step") not in _KINDS:
        _fail(where, f"k 只能是 {'／'.join(sorted(_KINDS))}，現在是 {n.get('k')!r}")
    if "sc" in n and n["sc"] not in _STATUS_COLORS:
        _fail(where, f"sc 只能是 w／r／m，現在是 {n['sc']!r}")


def _check_column(items: object, where: str) -> None:
    if not isinstance(items, list) or not items:
        _fail(where, "分支的 items 不能是空的")
    for i, it in enumerate(items):
        w = f"{where}[{i}]"
        if isinstance(it, dict) and it.get("sub"):
            if not str(it.get("label", "")).strip():
                _fail(w, "小平行（sub）要有 label")
            subs = it.get("items")
            if not isinstance(subs, list) or len(subs) < 2:
                _fail(w, "小平行（sub）的 items 至少要兩個")
            for j, sub in enumerate(subs):
                if not isinstance(sub, str):
                    _check_node(sub, f"{w}.items[{j}]")
        else:
            _check_node(it, w)


def _check_rows(rows: object, where: str) -> None:
    if not isinstance(rows, list) or not rows:
        _fail(where, "rows 不能是空的")
    for i, r in enumerate(rows):
        w = f"{where}.rows[{i}]"
        if isinstance(r, dict) and r.get("par"):
            branches = r.get("branches")
            if not isinstance(branches, list) or len(branches) < 2:
                _fail(w, "分頭平行（par）至少要兩條 branches")
            if not any(isinstance(b, dict) and b.get("join", True) for b in branches):
                _fail(w, "至少要有一條 branch 收回主軸（join 不是 false）")
            for j, b in enumerate(branches):
                if not isinstance(b, dict):
                    _fail(f"{w}.branches[{j}]", "branch 要是一個物件")
                _check_column(b.get("items"), f"{w}.branches[{j}].items")
        else:
            _check_node(r, w)


def _validate(raw: object) -> tuple[str, str, list[dict], list[dict]]:
    if not isinstance(raw, dict):
        _fail("整份檔案", "最外層要是 as_of／start／phases／progress 四個欄位")
    as_of = str(raw.get("as_of") or "").strip()
    start = str(raw.get("start") or "").strip()
    if not as_of or not start:
        _fail("整份檔案", "as_of（截至日期）和 start（起點文字）都要填")
    phases = raw.get("phases")
    if not isinstance(phases, list) or not phases:
        _fail("phases", "至少要有一段")
    for i, ph in enumerate(phases):
        where = f"phases[{i}]"
        if not isinstance(ph, dict) or not all(
            str(ph.get(k) or "").strip() for k in ("code", "name", "sub")
        ):
            _fail(where, "每段都要有 code、name、sub")
        _check_rows(ph.get("rows"), f"{where}（{ph['code']}）")
    progress = raw.get("progress")
    if (
        not isinstance(progress, list)
        or not all(isinstance(g, dict) for g in progress)
        or [g.get("key") for g in progress] != _GROUP_KEYS
    ):
        _fail("progress", "要依序是 live、rough、planned 三類")
    for g in progress:
        where = f"progress（{g['key']}）"
        for field in ("label", "marker", "glyph"):
            if not str(g.get(field) or "").strip():
                _fail(where, f"缺 {field}")
        items = g.get("items")
        if not isinstance(items, list) or not items:
            _fail(where, "items 不能是空的")
        for j, it in enumerate(items):
            for field in ("stage", "name", "evidence"):
                if not isinstance(it, dict) or not str(it.get(field) or "").strip():
                    _fail(f"{where}.items[{j}]", f"缺 {field}——每一條都要附證據")
    return as_of, start, phases, progress


# ───────────────────────── 讀檔（依修改時間快取） ─────────────────────────

_lock = threading.Lock()
_cache: tuple[tuple[str, int, int], PipelineDoc] | None = None


def load(path: Path | None = None) -> PipelineDoc:
    """讀內容檔、檢查、排版。檔案沒變就回快取；壞檔丟 ``PipelineDocError``。"""
    global _cache
    p = path or DATA_PATH
    try:
        st = p.stat()
    except OSError as exc:
        raise PipelineDocError(f"讀不到 {p.name}：{exc}") from exc
    key = (str(p), st.st_mtime_ns, st.st_size)
    with _lock:
        if _cache is not None and _cache[0] == key:
            return _cache[1]
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise PipelineDocError(f"不是合法的 YAML：{exc}") from exc
    as_of, start, phases, progress = _validate(raw)
    try:
        svg = render_svg(phases, start)
    except (KeyError, TypeError, ValueError) as exc:  # 檢查漏掉的形狀，至少說得出是排版失敗
        raise PipelineDocError(f"流程圖排不出來：{exc!r}") from exc
    doc = PipelineDoc(as_of=as_of, start=start, phases=phases, progress=progress, svg=svg)
    with _lock:
        _cache = (key, doc)
    return doc


# ───────────────────────── 版面 ─────────────────────────

W = 1280
LEFT = 190  # 左欄：每段的代號與名稱
CW = W - LEFT - 24
MAINX = LEFT + CW / 2
MAINW = 330
GAP = 24  # 上下兩格之間的箭頭長度

FS_T, LH_T = 13, 17
FS_S, LH_S = 11, 15
FS_E, LH_E = 10.5, 14
PADX, PADY = 10, 8

_CJK_PUNCT = "「」（）、，。；：！？＋・…→◆×＝／"
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.\-/\\<>=%:@'|]+|\s+|.")


def _tw(s: str, fs: float) -> float:
    """估文字寬度（px）。

    係數是 2026-12-04 在 Bridge 實際字型 LINE Seed TW 粗體量的平均字寬（em）：
    大寫 0.77、小寫 0.61、數字 0.66、空白 0.35，中文與箭頭 1.0。Bridge 的 mono
    也是同一支比例字，所以一律用粗體的數字——估寬一點，寧可多折一行也不要字出框。
    """
    w = 0.0
    for ch in s:
        if ord(ch) >= 0x2E80 or ch in _CJK_PUNCT:
            w += fs
        elif ch == " ":
            w += fs * 0.35
        elif ch.isupper():
            w += fs * 0.78
        elif ch.isdigit():
            w += fs * 0.66
        elif ch.islower():
            w += fs * 0.62
        else:
            w += fs * 0.6
    return w


def _wrap(s: str, fs: float, maxw: float) -> list[str]:
    if not s:
        return []
    lines: list[str] = []
    cur = ""
    for tok in _TOKEN_RE.findall(s):
        if _tw(tok, fs) > maxw:  # 單一 token 比框還寬：逐字硬切
            for ch in tok:
                if _tw(cur + ch, fs) <= maxw:
                    cur += ch
                else:
                    lines.append(cur.rstrip())
                    cur = ch
            continue
        if _tw(cur + tok, fs) <= maxw or not cur.strip():
            cur += tok
        else:
            lines.append(cur.rstrip())
            cur = tok.lstrip()
    if cur.strip():
        lines.append(cur.rstrip())
    return lines


class _Canvas:
    def __init__(self) -> None:
        self.parts: list[str] = []

    def arrow(self, x: float, y1: float, y2: float, dashed: bool = False) -> None:
        if y2 - y1 < 2:
            return
        cls = "pp-ln pp-d" if dashed else "pp-ln"
        self.parts.append(
            f'<line class="{cls}" x1="{x:.1f}" y1="{y1:.1f}" x2="{x:.1f}" y2="{y2:.1f}" '
            'marker-end="url(#pp-ah)"/>'
        )

    def bar(self, x1: float, x2: float, y: float, h: float = 5) -> None:
        self.parts.append(
            f'<rect class="pp-bar" x="{x1:.1f}" y="{y:.1f}" width="{x2 - x1:.1f}" '
            f'height="{h}" rx="1"/>'
        )

    def text(self, x: float, y: float, s: str, cls: str = "pp-pl", anchor: str = "start") -> None:
        self.parts.append(
            f'<text class="{cls}" x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}">'
            f"{html.escape(s)}</text>"
        )

    # ── 節點 ──
    def node(self, n: dict, cx: float, y: float, w: float) -> float:
        k = n.get("k", "step")
        inner = w - 2 * PADX
        left = n.get("lane") or ("修修" if k == "hum" else "")
        right = "Resolve 序列" if k == "res" else ("修修" if k == "hum" and n.get("lane") else "")
        tl = _wrap(n["t"], FS_T, inner)
        sl = _wrap(n.get("s", ""), FS_S, inner)
        stl = _wrap(n.get("st", ""), FS_S, inner)
        h = PADY * 2 + len(tl) * LH_T + len(sl) * LH_S + (len(stl) * LH_S + 4 if stl else 0)
        if left or right:
            h += LH_E

        x = cx - w / 2
        cls = {"step": "pp-bx", "res": "pp-bx pp-r", "hum": "pp-bx pp-h", "gate": "pp-bx pp-g"}[k]
        if n.get("dashed"):
            cls += " pp-d"
        self.parts.append(
            f'<rect class="{cls}" x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="7"/>'
        )
        if k == "gate":
            cy = y + h / 2
            self.parts.append(
                f'<polygon class="pp-dia" points="{x:.1f},{cy - 8:.1f} {x + 8:.1f},{cy:.1f} '
                f'{x:.1f},{cy + 8:.1f} {x - 8:.1f},{cy:.1f}"/>'
            )
        ty = y + PADY
        if left or right:
            if left:
                self.text(x + PADX, ty + 10.5, left, "pp-ey")
            if right:
                self.text(
                    x + w - PADX, ty + 10.5, right, "pp-ey pp-r" if k == "res" else "pp-ey", "end"
                )
            ty += LH_E
        tcls = "pp-t pp-g" if k == "gate" else "pp-t"
        for line in tl:
            self.text(x + PADX, ty + 13, line, tcls)
            ty += LH_T
        for line in sl:
            self.text(x + PADX, ty + 11.5, line, "pp-s")
            ty += LH_S
        if stl:
            ty += 4
            scls = {"w": "pp-st pp-w", "r": "pp-st pp-x", "m": "pp-st pp-m"}[n.get("sc", "m")]
            for line in stl:
                self.text(x + PADX, ty + 11.5, line, scls)
                ty += LH_S
        return y + h

    def subpar(self, sp: dict, cx: float, y: float, w: float) -> float:
        """分支裡的小平行。y＝進來的箭頭尖端（粗條上緣）。"""
        k = len(sp["items"])
        sg = 6
        sw = (w - (k - 1) * sg) / k
        xs = [cx - w / 2 + sw / 2 + i * (sw + sg) for i in range(k)]
        self.bar(xs[0] - 8, xs[-1] + 8, y, 3)
        top = y + 3 + 16
        bottoms = []
        for xi, it in zip(xs, sp["items"]):
            self.arrow(xi, y + 3, top)
            # 純字串＝只有標題的小格；dict＝跟一般節點一樣可帶 s／k／st
            n = it if isinstance(it, dict) else {"t": it, "k": sp.get("k", "step")}
            bottoms.append(self.node(n, xi, top, sw))
        jy = max(bottoms) + 16
        for xi, b in zip(xs, bottoms):
            self.arrow(xi, b, jy)
        self.bar(xs[0] - 8, xs[-1] + 8, jy, 3)
        return jy + 3

    def column(self, items: list, cx: float, y: float, w: float, dashed: bool = False) -> float:
        prev = None
        for it in items:
            is_sub = isinstance(it, dict) and it.get("sub")
            if prev is not None:
                g = GAP + (6 if is_sub else 0)
                self.arrow(cx, prev, prev + g, dashed)
                if is_sub:
                    self.text(cx + 6, prev + g - 7, it["label"], "pp-pl pp-s2")
                y = prev + g
            elif is_sub:  # 分支第一格就是小平行：標籤畫在進來的箭頭旁
                self.text(cx + 6, y - 7, it["label"], "pp-pl pp-s2")
            if is_sub:
                prev = self.subpar(it, cx, y, w)
            else:
                prev = self.node({**it, "dashed": True} if dashed else it, cx, y, w)
        return prev

    def par(self, p: dict, y_in: float) -> float:
        """主軸上的分頭平行。y_in＝主軸上一個元素的下緣。"""
        br = p["branches"]
        n = len(br)
        gap = p.get("gap", 16)
        # branch 可設 weight（預設 1）：分支裡還有小平行時給它多一點寬度
        weights = [b.get("weight", 1) for b in br]
        unit = p.get("colw") or min(270, (CW - (n - 1) * gap) / sum(weights))
        widths = [unit * wt for wt in weights]
        total = sum(widths) + (n - 1) * gap
        cs = []
        x = MAINX - total / 2
        for cw in widths:
            cs.append(x + cw / 2)
            x += cw + gap
        fy = y_in + 30
        self.arrow(MAINX, y_in, fy)
        if p.get("label"):
            self.text(MAINX + 8, fy - 9, p["label"])
        self.bar(cs[0] - 14, cs[-1] + 14, fy)
        ends = []
        for c, cw, b in zip(cs, widths, br):
            top = fy + 5 + 22
            dashed = b.get("dashed", False)
            self.arrow(c, fy + 5, top, dashed)
            bottom = self.column(b["items"], c, top, cw - 8, dashed)
            ends.append((c, bottom, b.get("join", True)))
        joined = [e for e in ends if e[2]]
        jy = max(e[1] for e in joined) + 26
        for c, b, _ in joined:
            self.arrow(c, b, jy)
        # 收回的粗條一定要碰到主軸：只有偏一側的 branch 收回時，粗條延伸到主軸，
        # 下一個箭頭（從主軸出發）才接得上。
        self.bar(min(joined[0][0], MAINX) - 14, max(joined[-1][0], MAINX) + 14, jy)
        if p.get("jlabel"):
            self.text(MAINX - 8, jy + 5 + 15, p["jlabel"], "pp-pl", "end")
        return max(jy + 5, max(e[1] for e in ends))

    def main_seq(self, rows: list, y_in: float) -> float:
        y = y_in
        for r in rows:
            if r.get("par"):
                y = self.par(r, y)
            else:
                top = y + GAP + 4
                self.arrow(MAINX, y, top)
                y = self.node(r, MAINX, top, MAINW)
        return y


def render_svg(phases: list[dict], start: str) -> str:
    """把各段流程排成一張 inline SVG（純函式；快取在 ``load()`` 依檔案修改時間做）。"""
    cv = _Canvas()
    y = 26.0
    cv.parts.append(f'<circle class="pp-start" cx="{MAINX:.1f}" cy="{y + 10:.1f}" r="9"/>')
    cv.text(MAINX + 18, y + 14, start)
    y += 19
    bands = []
    for ph in phases:
        bands.append((y + 10, ph["code"], ph["name"], ph["sub"]))
        y = cv.main_seq(ph["rows"], y)
    top = y + 30
    cv.arrow(MAINX, y, top)
    cv.parts.append(f'<circle class="pp-end" cx="{MAINX:.1f}" cy="{top + 11:.1f}" r="11"/>')
    cv.parts.append(f'<circle class="pp-start" cx="{MAINX:.1f}" cy="{top + 11:.1f}" r="6"/>')
    cv.text(MAINX + 20, top + 15, "發布完成")
    height = top + 40

    band = _Canvas()
    for i, (bt, code, name, sub) in enumerate(bands):
        sep_y = bt - 2 if i else 0
        if i:
            band.parts.append(
                f'<line class="pp-sep" x1="16" y1="{sep_y:.1f}" x2="{W - 16}" y2="{sep_y:.1f}"/>'
            )
        ly = sep_y + 26
        band.text(24, ly, code, "pp-bc")
        band.text(24, ly + 22, name, "pp-bn")
        for j, line in enumerate(_wrap(sub, 12, LEFT - 44)):
            band.text(24, ly + 42 + j * 16, line, "pp-bs")

    return (
        f'<svg class="pp-svg" viewBox="0 0 {W} {height:.0f}" role="img" '
        f'aria-label="Podcast Pipeline 活動圖：從排錄音到發布的 {len(phases)} 段流程，'
        '含平行分支與停點">'
        '<defs><marker id="pp-ah" viewBox="0 0 10 10" refX="9.5" refY="5" markerWidth="7" '
        'markerHeight="7" orient="auto-start-reverse"><path class="pp-ahp" d="M0 0L10 5L0 10z"/>'
        "</marker></defs>" + "".join(band.parts) + "".join(cv.parts) + "</svg>"
    )
