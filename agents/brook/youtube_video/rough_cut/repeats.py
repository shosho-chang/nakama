"""沒拍手的疑似重講、唸到小標題（規格 §2.4：「唸錯但忘了拍手」不剪，列進剪輯報告）。

《財富階梯》C5507 修修手剪 B 版有剪、但沒拍手的地方（2026-12-01 對照）：
- 開頭講一半就重來：「第二階叫做茶」→「第二階叫做雜貨店自由」。
- 同一句連講兩次：「但這不是要大家可以好但這不是要大家可以好」。
- 唸到 `###` 小標題：「策略一 百分之一法則」。
這裡只找出來列給修修，不剪。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from agents.brook.youtube_video.rough_cut.chunks import Heard
from agents.brook.youtube_video.rough_cut.cuts import Redo, _to_traditional
from agents.brook.youtube_video.rough_cut.script import normalize_chars

GRAM = 5  # 連續幾個字一樣才算重講
NEAR_CHARS = 25  # 第二次出現在第一次之後幾個字以內
RESTART_GAP_SEC = 3.0
HEADING_MIN_SCORE = 80.0
SCRIPT_MATCH = 80.0


@dataclass(frozen=True)
class Suspect:
    start: float
    end: float
    kind: str  # 「疑似重講」「唸到小標題」
    heard: str


def _inside(sec: float, redos: Sequence[Redo]) -> bool:
    return any(r.cut_in <= sec <= r.cut_out for r in redos)


def _norm(text: str) -> str:
    return normalize_chars(_to_traditional(text))


def _in_script(piece: str, script_chars: str) -> bool:
    """稿上本來就這樣寫（容許辨識錯字、數字寫法不同）。"""
    from rapidfuzz import fuzz

    return piece in script_chars or fuzz.partial_ratio(piece, script_chars) >= SCRIPT_MATCH


def find(
    heard: Sequence[Heard], redos: Sequence[Redo], script_chars: str, headings: Sequence[str]
) -> list[Suspect]:
    from rapidfuzz import fuzz

    out: list[Suspect] = []
    alive = [
        h for h in heard if h.text.strip() and not _inside((h.chunk.start + h.chunk.end) / 2, redos)
    ]
    norm_headings = [(_norm(x), x) for x in headings if len(_norm(x)) >= 4]
    for k, h in enumerate(alive):
        text = _norm(h.text)
        # 唸到小標題：整段（或段的開頭）就是某個小標題
        for nh, raw in norm_headings:
            # 整個小標題，或只唸了小標題的前半（「策略四建立屬於自己的事業」）
            whole = fuzz.ratio(nh, text[: len(nh) + 2])
            part = fuzz.ratio(nh[: len(text)], text) if 6 <= len(text) <= len(nh) else 0
            if max(whole, part) >= HEADING_MIN_SCORE:
                out.append(
                    Suspect(h.chunk.start, h.chunk.end, "唸到小標題", f"{h.text}（稿：{raw}）")
                )
                break
        # 同一段裡連講兩次（稿上本來就重複的不算）
        for i in range(len(text) - GRAM):
            gram = text[i : i + GRAM]
            j = text.find(gram, i + GRAM)
            if 0 <= j <= i + GRAM + NEAR_CHARS and not _in_script(text[i : j + GRAM], script_chars):
                out.append(Suspect(h.chunk.start, h.chunk.end, "疑似重講", h.text))
                break
        # 開頭講一半就重來：這段很短，下一段的開頭跟它一樣
        if k + 1 < len(alive):
            nxt = alive[k + 1]
            ntext = _norm(nxt.text)
            if (
                nxt.chunk.start - h.chunk.end <= RESTART_GAP_SEC
                and 2 <= len(text) < len(ntext)
                and text[:2] == ntext[:2]
                and fuzz.ratio(text, ntext[: len(text)]) >= 60
                and not _in_script(text + ntext[: len(text)], script_chars)
            ):
                out.append(
                    Suspect(
                        h.chunk.start, nxt.chunk.start, "疑似重講", f"{h.text} → {nxt.text[:20]}…"
                    )
                )
    # 同一段被兩條規則抓到只列一次
    seen: set[tuple[float, str]] = set()
    unique = []
    for s in sorted(out, key=lambda s: s.start):
        if (s.start, s.kind) not in seen:
            seen.add((s.start, s.kind))
            unique.append(s)
    return unique
