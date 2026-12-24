"""字幕校對（規格 §2.3 第 8 步、§2.5、§2.6）：Memo 聽到的對齊稿，列出每一處不同，由 agent 逐處判斷。

修修：「我是傾向全部交給 agent 來判斷就好了」。字幕以修修**實際講的**為主，
稿只用來修辨識錯字與專有名詞：
- 辨識錯（「財富接替」→「財富階梯」）→ 用稿。
- 換說法（稿「今天」、講「這次」）、臨場加講 → 保留講的。
- 稿上有、沒講 → 不出字幕。
- 語助詞：稿上沒寫的一律拿掉、寫了的保留。
- 數字照稿上的寫法；書名《》、術語「」照稿。

程式先自動處理不需要判斷的：
- 一樣的字（簡繁、英文大小寫不同也算一樣）→ 用稿的寫法（英文大小寫照稿）。
- 只有講、稿上沒有：全是語助詞 → 拿掉；其他 → 保留（臨場加講）。
- 只有稿上有 → 沒講，不出。
- 兩邊都是數字、數值一樣 → 用稿的寫法。
其餘「講的跟稿不一樣」的每一處列進 diffs.json，交給 agent 判斷（`script`／`heard`／自己寫的字）。
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

from agents.brook.youtube_video.rough_cut.chunks import Heard
from agents.brook.youtube_video.rough_cut.cuts import _to_traditional

PARAGRAPH = "¶"
STRONG_BREAK = set("。！？!?…") | {PARAGRAPH}
WEAK_BREAK = set("，,、；;：:—")
FILLERS = set("啊呀吧呢喔哦噢嗯呃欸誒耶啦嘛齁唷嘿")
OPEN, CLOSE = "《「『", "》」』"
_UNIT = re.compile(r"[A-Za-z][A-Za-z0-9'’\-]*|\d+(?:[.,]\d+)*%?|[㐀-鿿]|\S")
_CN_DIGIT = {c: i for i, c in enumerate("零一二三四五六七八九")} | {"兩": 2, "〇": 0}
_CN_UNIT = {"十": 10, "百": 100, "千": 1000}
CONTEXT_UNITS = 8


@dataclass
class Unit:
    text: str
    start: float = 0.0
    end: float = 0.0
    brk: int = 0  # 後面可以斷句的強度（稿的標點）：3 句號／段尾、2 逗號、0 沒有

    @property
    def key(self) -> str:
        """比對用：中英數才算，簡轉繁、英文小寫；標點回空字串。"""
        t = self.text
        if t[0].isascii():
            return t.lower() if t[0].isalnum() else ""
        if "㐀" <= t[0] <= "鿿":
            return _to_traditional(t)
        return ""


@dataclass
class Diff:
    id: str
    time: float  # 時間軸秒數（講的那一處）
    heard: str
    script: str
    before: str
    after: str
    decision: str | None = None  # "script"／"heard"／其他＝直接用這段字
    reason: str = ""  # 自動處理的原因（agent 判斷的留空）


@dataclass
class Alignment:
    heard: list[Unit]
    script: list[Unit]
    ops: list[tuple[str, int, int, int, int]]  # 只含有 key 的單位的索引
    hk: list[int] = field(default_factory=list)  # heard 有 key 的單位索引
    sk: list[int] = field(default_factory=list)


def units(text: str, start: float = 0.0, end: float = 0.0) -> list[Unit]:
    parts = _UNIT.findall(text)
    if not parts:
        return []
    step = (end - start) / len(parts)
    return [Unit(p, start + k * step, start + (k + 1) * step) for k, p in enumerate(parts)]


def heard_units(
    heard: Sequence[Heard], vocab: set[str] | frozenset[str] = frozenset()
) -> list[Unit]:
    """Memo 的 token 攤成單位。Memo 會把數字、英文字拆成好幾個 token（「300」「0」、「E」「lon」），
    SRT 裡也沒有空格可以分辨，這裡接回來：數字相鄰就接；英文接起來是稿上的字（vocab，小寫）、
    或後一片小寫開頭且前一片只有一個字母，才接（「AI」「Agent」是兩個字，不接）。
    """
    out: list[Unit] = []
    for h in heard:
        fresh = True  # 每段的第一個 token 不跟前一段接
        for t in h.tokens:
            parts = units(t.text, t.start, t.end)
            if parts and out and not fresh and _joins(out[-1].text, parts[0].text, vocab):
                out[-1] = Unit(out[-1].text + parts[0].text, out[-1].start, parts[0].end)
                parts = parts[1:]
            out.extend(parts)
            fresh = False
    return out


def _joins(prev: str, nxt: str, vocab: set[str] | frozenset[str]) -> bool:
    if re.fullmatch(r"[\d.,]+", prev) and re.fullmatch(r"[\d.,]+%?", nxt):
        return True
    if prev.isascii() and prev.isalpha() and nxt.isascii() and nxt[:1].isalpha():
        merged = (prev + nxt).lower()
        return merged in vocab or (nxt[0].islower() and len(prev) == 1)
    return False


def latin_vocab(paragraph_texts: Sequence[str]) -> frozenset[str]:
    return frozenset(
        w.lower() for t in paragraph_texts for w in re.findall(r"[A-Za-z][A-Za-z0-9'’\-]*", t)
    )


def script_units(paragraph_texts: Sequence[str]) -> list[Unit]:
    out: list[Unit] = []
    for text in paragraph_texts:
        out.extend(units(text))
        out.append(Unit(PARAGRAPH))  # 段尾：一定可以斷
    return out


def cn_number(text: str) -> float | None:
    """「三百」「30」「三十億」「3,000」→ 數值；不是數字回 None。只處理到「億」。"""
    t = text.replace(",", "").removesuffix("%")  # Memo 常把「百分之二十」寫成 20、漏掉 %
    if re.fullmatch(r"\d+(\.\d+)?", t):
        return float(t)
    if not t or any(c not in _CN_DIGIT and c not in _CN_UNIT and c not in "萬億" for c in t):
        return None
    total, section, num = 0, 0, 0
    for c in t:
        if c in _CN_DIGIT:
            num = _CN_DIGIT[c]
        elif c in _CN_UNIT:
            section += (num or 1) * _CN_UNIT[c]
            num = 0
        else:  # 萬、億
            big = 10_000 if c == "萬" else 100_000_000
            total += (section + num) * big
            section, num = 0, 0
    return float(total + section + num)


def align(heard: list[Unit], script: list[Unit]) -> Alignment:
    from rapidfuzz.distance import Levenshtein

    hk = [i for i, u in enumerate(heard) if u.key]
    sk = [i for i, u in enumerate(script) if u.key]
    raw = [
        (op.tag, op.src_start, op.src_end, op.dest_start, op.dest_end)
        for op in Levenshtein.opcodes([heard[i].key for i in hk], [script[i].key for i in sk])
    ]
    keys = [heard[i].text for i in hk]
    return Alignment(heard, script, peel_fillers(merge_ops(raw), keys), hk, sk)


def peel_fillers(
    ops: list[tuple[str, int, int, int, int]], heard_texts: list[str]
) -> list[tuple[str, int, int, int, int]]:
    """不同處頭尾的語助詞另外拆成「只有講」（稿上沒寫 → 自動拿掉），不混進要 agent 判斷的那一處。"""
    out: list[tuple[str, int, int, int, int]] = []
    for tag, h1, h2, s1, s2 in ops:
        if tag == "delete":  # 臨場加講裡夾的語助詞也拆出來（稿上沒寫 → 拿掉）
            start = h1
            for i in range(h1 + 1, h2 + 1):
                if i == h2 or (heard_texts[i] in FILLERS) != (heard_texts[start] in FILLERS):
                    out.append(("delete", start, i, s1, s1))
                    start = i
            continue
        if tag != "replace":
            out.append((tag, h1, h2, s1, s2))
            continue
        a, b = h1, h2
        while a < b and heard_texts[a] in FILLERS:
            a += 1
        while b > a and heard_texts[b - 1] in FILLERS:
            b -= 1
        if a == b:  # 整處都是語助詞
            out.append(("delete", h1, h2, s1, s1))
            out.append(("insert", h2, h2, s1, s2))
            continue
        if a > h1:
            out.append(("delete", h1, a, s1, s1))
        out.append(("replace", a, b, s1, s2))
        if b < h2:
            out.append(("delete", b, h2, s2, s2))
    return out


def merge_ops(ops: list[tuple[str, int, int, int, int]]) -> list[tuple[str, int, int, int, int]]:
    """連在一起的不同處併成一處（「三百」對「300」會被拆成「三→300」＋多一個「百」）。"""
    out: list[tuple[str, int, int, int, int]] = []
    for op in ops:
        if op[0] != "equal" and out and out[-1][0] != "equal":
            _, h1, _, s1, _ = out[-1]
            h2, s2 = op[2], op[4]
            tag = "replace" if h2 > h1 and s2 > s1 else ("delete" if h2 > h1 else "insert")
            out[-1] = (tag, h1, h2, s1, s2)
        else:
            out.append(op)
    return out


def _text(us: Sequence[Unit]) -> str:
    out = ""
    for u in us:
        if out and u.text[0].isascii() and u.text[0].isalnum() and out[-1].isascii():
            out += " "
        out += u.text
    return out


def diffs(al: Alignment) -> list[Diff]:
    """每一處講的跟稿不一樣；能自動決定的先填好 decision 與 reason。"""
    out: list[Diff] = []
    for tag, h1, h2, s1, s2 in al.ops:
        if tag == "equal":
            continue
        hs = [al.heard[al.hk[i]] for i in range(h1, h2)]
        ss = [al.script[al.sk[j]] for j in range(s1, s2)]
        if tag == "insert":  # 只有稿上有：沒講
            continue
        ctx_b = [al.heard[al.hk[i]] for i in range(max(0, h1 - CONTEXT_UNITS), h1)]
        ctx_a = [al.heard[al.hk[i]] for i in range(h2, min(len(al.hk), h2 + CONTEXT_UNITS))]
        d = Diff(
            id=f"d{len(out) + 1:03d}",
            time=round(hs[0].start, 2),
            heard=_text(hs),
            script=_text(ss),
            before=_text(ctx_b),
            after=_text(ctx_a),
        )
        if tag == "delete":
            if all(u.text in FILLERS for u in hs):
                d.decision, d.reason = "script", "稿上沒寫的語助詞，拿掉"
            else:
                d.decision, d.reason = "heard", "臨場加講，保留"
        else:
            hv, sv = cn_number(d.heard.replace(" ", "")), cn_number(d.script.replace(" ", ""))
            if hv is not None and hv == sv:
                d.decision, d.reason = "script", "數字照稿上的寫法"
        out.append(d)
    return out


def apply(al: Alignment, decided: dict[str, str], items: Sequence[Diff]) -> list[Unit]:
    """照判斷組出字幕的字（帶時間）。書名號、引號照稿補上。"""
    by_id = {d.id: d for d in items}
    out: list[Unit] = []
    mapped: dict[int, int] = {}  # 稿的單位索引 → out 的索引（用來補《》「」）
    tails: dict[int, int] = {}  # 換了說法的那一處：稿的最後一個單位 → out 的最後一個
    k = 0  # diff 的序號（跟 diffs() 同一個順序）
    for tag, h1, h2, s1, s2 in al.ops:
        hs = [al.heard[al.hk[i]] for i in range(h1, h2)]
        if tag == "equal":
            for i, j in zip(range(h1, h2), range(s1, s2), strict=True):
                h, s = al.heard[al.hk[i]], al.script[al.sk[j]]
                mapped[al.sk[j]] = len(out)
                out.append(Unit(s.text, h.start, h.end))
            continue
        if tag == "insert":
            continue
        d = by_id[f"d{k + 1:03d}"]
        k += 1
        choice = decided.get(d.id, d.decision)
        if choice is None:
            raise ValueError(f"{d.id}（{d.heard} / {d.script}）還沒判斷")
        start, end = hs[0].start, hs[-1].end
        if choice == "heard":
            out.extend(Unit(u.text, u.start, u.end) for u in hs)
        elif choice == "script":
            if tag == "replace":
                ss = list(range(s1, s2))
                step = (end - start) / max(1, len(ss))
                for n, j in enumerate(ss):
                    mapped[al.sk[j]] = len(out)
                    out.append(
                        Unit(al.script[al.sk[j]].text, start + n * step, start + (n + 1) * step)
                    )
            # delete＋script＝拿掉（語助詞）
        else:
            out.extend(units(choice, start, end))
        if tag == "replace" and choice != "script" and out:
            tails[al.sk[s2 - 1]] = len(out) - 1  # 換了說法：稿上那處後面的標點照樣可以斷句
    _brackets(al.script, mapped, out)
    _breaks(al.script, {**tails, **mapped}, out)
    return out


def _brackets(script: list[Unit], mapped: dict[int, int], out: list[Unit]) -> None:
    """稿上《財富階梯》：前後的字都有出字幕，就把《》加在那兩個字上。"""
    stack: list[tuple[str, int]] = []
    for idx, u in enumerate(script):
        if u.text in OPEN:
            stack.append((u.text, idx))
        elif u.text in CLOSE and stack:
            mark, open_idx = stack.pop()
            if OPEN.index(mark) != CLOSE.index(u.text):
                continue
            first = next((j for j in range(open_idx + 1, idx) if j in mapped), None)
            last = next((j for j in range(idx - 1, open_idx, -1) if j in mapped), None)
            # 括號裡的字要全部都有講到才加（只講一半不加，免得括號不成對）
            inside = [j for j in range(open_idx + 1, idx) if script[j].key]
            if first is None or last is None or any(j not in mapped for j in inside):
                continue
            out[mapped[first]].text = mark + out[mapped[first]].text
            out[mapped[last]].text = out[mapped[last]].text + u.text


def _breaks(script: list[Unit], mapped: dict[int, int], out: list[Unit]) -> None:
    """稿上這個字後面是句號／逗號 → 字幕在這裡斷句（或句中放空格）。括號、引號跳過再看。"""
    for j, o in mapped.items():
        k = j + 1
        while k < len(script) and script[k].text in CLOSE + OPEN:
            k += 1
        if k < len(script):
            t = script[k].text
            out[o].brk = 3 if t in STRONG_BREAK else 2 if t in WEAK_BREAK else 0


def save_diffs(path: Path, items: Sequence[Diff]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps([asdict(d) for d in items], ensure_ascii=False, indent=1), encoding="utf-8"
    )


def load_diffs(path: Path) -> list[Diff]:
    return [Diff(**d) for d in json.loads(path.read_text(encoding="utf-8"))]


def disagreements(
    items: Sequence[Diff], a: dict[str, str], b: dict[str, str]
) -> list[tuple[Diff, str, str]]:
    """第一集 Sonnet、Haiku 對照：兩邊意見不同的每一處（規格 §2.5）。"""
    return [
        (d, a.get(d.id, ""), b.get(d.id, ""))
        for d in items
        if d.decision is None and a.get(d.id) != b.get(d.id)
    ]
