"""校對後的字 → 字幕句（規格 §2.6：依語意與詞的邊界斷句，不用字數硬切；14／22 軟硬上限）。

照稿影片的好處是稿上有修修自己下的標點，斷句優先用它：
句號／問號／段尾 > 逗號、頓號 > 停頓 > 詞的邊界（jieba）；絕不切在詞中間（除非一個詞就超過硬上限）。
句子中間遇到稿上的逗號、或 0.3 秒以上的停頓，放一個半形空格（house style：標點省略、停頓用空格）。
"""

from __future__ import annotations

from collections.abc import Sequence

from agents.brook.youtube_video.rough_cut.proofread import Unit

SOFT = 14
HARD = 22
MIN_CHARS = 4
FORCE_GAP = 0.6  # 停頓這麼長一定斷
SPACE_GAP = 0.3


def _len(us: Sequence[Unit]) -> int:
    return sum(len(u.text) for u in us)


def _join(us: Sequence[Unit]) -> str:
    out = ""
    for k, u in enumerate(us):
        if out:
            prev = us[k - 1]
            ascii_pair = u.text[0].isascii() and u.text[0].isalnum() and out[-1].isascii()
            ascii_pair = ascii_pair or (
                out[-1].isascii() and out[-1].isalnum() and u.text[0].isascii()
            )
            if prev.brk >= 2 or u.start - prev.end >= SPACE_GAP or ascii_pair:
                out += " "
        out += u.text
    return out


def _strength(us: Sequence[Unit], i: int, word_ends: set[int]) -> int:
    """us[i] 後面斷句的強度。"""
    u = us[i]
    if i + 1 < len(us) and us[i + 1].start - u.end >= FORCE_GAP:
        return 4
    if u.brk:
        return u.brk
    if i + 1 < len(us) and us[i + 1].start - u.end >= SPACE_GAP:
        return 2
    return 1 if i in word_ends else 0


def _word_ends(us: Sequence[Unit]) -> set[int]:
    """jieba 詞邊界落在第幾個單位之後（單位內部不切）。"""
    from shared.cue_builder import jieba_boundaries

    text = "".join(u.text for u in us)
    bounds = jieba_boundaries(text)
    ends, pos = set(), 0
    for i, u in enumerate(us):
        pos += len(u.text)
        if pos in bounds:
            ends.add(i)
    return ends


def build(units: Sequence[Unit]) -> list[tuple[float, float, str]]:
    us = [u for u in units if u.text.strip()]
    if not us:
        return []
    word_ends = _word_ends(us)
    cues: list[tuple[float, float, str]] = []
    i = 0
    while i < len(us):
        best, best_score = None, None
        length = 0
        for j in range(i, len(us)):
            length += len(us[j].text)
            if length > HARD and j > i:
                break
            s = _strength(us, j, word_ends) if j + 1 < len(us) else 5
            if s >= 4:  # 長停頓、最後一個字：一定斷
                best = j
                break
            if length < MIN_CHARS:
                continue
            # 越強越好；同強度選最接近軟上限的（超過軟上限的扣分）
            score = (s, -abs(length - SOFT) - (2 * (length - SOFT) if length > SOFT else 0))
            if s >= 1 and (best_score is None or score > best_score):
                best, best_score = j, score
        if best is None:  # 沒有任何詞邊界：只好在硬上限切
            best = max(i, j - 1) if length > HARD else j
        piece = us[i : best + 1]
        cues.append((piece[0].start, piece[-1].end, _join(piece)))
        i = best + 1
    return cues
