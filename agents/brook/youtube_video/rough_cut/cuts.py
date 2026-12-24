"""找剪點、縮停頓（規格 §2.3 第 3、4 步、§2.4）。

**重講的剪法**：拍手後修修從哪一句重講（Memo 逐字辨識拍手後的頭幾個字），就往前找這一句上一次
出現的位置，從那裡剪到拍手。規格寫「刪到段落開頭」；《財富階梯》實錄（C5507，166–202 秒）裡修修
是從講錯的那一句重講（「第五階叫做住宅自由」，那六階在稿裡是同一段、沒有空行），照「從哪裡重講
就剪到哪裡」兩種都剪得對。找不到就不剪，列進報告（修修：「對不到就不剪。」）。

**停頓**：超過 0.5 秒的停頓縮成 0.25 秒（兩邊各留 0.125 秒）；0.5 秒以內不動。停頓用原始音軌的
音量量（10ms 一格，比底噪高 SPEECH_DB 以上算有聲音）——Memo 的字時間在停頓附近不準。
剪掉重講之後，接縫兩邊的停頓會接在一起，一起算。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from fractions import Fraction

import numpy as np

from agents.brook.youtube_video.rough_cut.chunks import Heard
from agents.brook.youtube_video.rough_cut.claps import Clap
from agents.brook.youtube_video.rough_cut.script import normalize_chars

FRAME_SEC = 0.01
SPEECH_DB = 15.0  # 比底噪（第 10 百分位）高多少算有聲音
MIN_SPEECH_SEC = 0.05  # 比這短的有聲音不算（雜音）
PAUSE_MAX_SEC = 0.5
PAUSE_KEEP_SEC = 0.25
ANCHOR_CHARS = 10  # 拍手後取幾個字當「從哪裡重講」（那一段比較短就只取那一段）
ANCHOR_MIN_SCORE = 75.0
PREFIX_CHARS = 5
SHORT_MIN_SCORE = 60.0
MAX_REDO_SEC = 120.0  # 往回最多找這麼遠（重講可能退回上一次拍手之前）
CLAP_PAD_SEC = 0.05
SNAP_SEC = 0.6  # 剪點往前找停頓的範圍
FPS = Fraction(30000, 1001)


@dataclass(frozen=True)
class Redo:
    clap: float  # 拍手時間
    cut_in: float  # 從哪裡剪（秒，原始錄影）
    cut_out: float  # 剪到哪裡
    restart: str  # 拍手後重講的頭幾個字


@dataclass(frozen=True)
class Unresolved:
    clap: float
    reason: str
    heard: str = ""


@dataclass
class RoughCutResult:
    segments: list[tuple[int, int]]  # 原始錄影格數（29.97），src_out 不含
    redos: list[Redo] = field(default_factory=list)
    unresolved: list[Unresolved] = field(default_factory=list)
    pauses_shortened: int = 0
    source_sec: float = 0.0
    kept_sec: float = 0.0


# ── 有聲音／沒聲音 ─────────────────────────────────────────────────────


def frame_db(samples: np.ndarray, sr: int) -> np.ndarray:
    hop = int(sr * FRAME_SEC)
    n = len(samples) // hop
    rms = np.sqrt((samples[: n * hop].reshape(n, hop) ** 2).mean(1))
    return 20 * np.log10(rms + 1e-9)


def speech_mask(db: np.ndarray) -> np.ndarray:
    floor = np.percentile(db, 10)
    voiced = db > floor + SPEECH_DB
    # 太短的有聲音片段（喀一聲、碰到麥克風）不算
    min_len = int(MIN_SPEECH_SEC / FRAME_SEC)
    out = voiced.copy()
    i, n = 0, len(voiced)
    while i < n:
        if voiced[i]:
            j = i
            while j < n and voiced[j]:
                j += 1
            if j - i < min_len:
                out[i:j] = False
            i = j
        else:
            i += 1
    return out


def _snap_back_to_silence(mask: np.ndarray, sec: float) -> float:
    """從 sec 往前找最近一段停頓的開頭（停頓裡剪，不切到字）；SNAP_SEC 內沒停頓就原地。"""
    i = int(sec / FRAME_SEC)
    lo = max(0, i - int(SNAP_SEC / FRAME_SEC))
    k = min(i, len(mask) - 1)
    while k > lo and mask[k]:
        k -= 1
    if mask[k]:
        return sec
    while k > 0 and not mask[k - 1]:
        k -= 1
    return k * FRAME_SEC


# ── 重講 ───────────────────────────────────────────────────────────────


def _to_traditional(text: str) -> str:
    """Memo 偶爾吐簡體（「但是他们却还」）；比對前一律轉繁體（逐字轉，字數不變）。"""
    from opencc import OpenCC

    global _S2T
    if _S2T is None:
        _S2T = OpenCC("s2t")
    return _S2T.convert(text)


_S2T = None


def _char_stream(heard: Sequence[Heard]) -> tuple[str, list[float], list[int], list[int]]:
    """攤成一個字一個時間（token 內的字平均分配時間）；另記每個字在第幾段、是段內第幾個字。"""
    chars: list[str] = []
    times: list[float] = []
    chunk_of: list[int] = []
    pos_in_chunk: list[int] = []
    for k, h in enumerate(heard):
        pos = 0
        for t in h.tokens:
            norm = normalize_chars(_to_traditional(t.text))
            if not norm:
                continue
            step = (t.end - t.start) / len(norm)
            for j, c in enumerate(norm):
                chars.append(c)
                times.append(t.start + j * step)
                chunk_of.append(k)
                pos_in_chunk.append(pos)
                pos += 1
    return "".join(chars), times, chunk_of, pos_in_chunk


def _match_score(anchor: str, piece: str) -> float:
    from rapidfuzz import fuzz

    return fuzz.ratio(anchor, piece)


def _last_match(window: str, anchor: str) -> tuple[int, float] | None:
    """在 window 裡找 anchor 最後一次出現（容許辨識錯字）；回傳（開始位置、分數）。

    - 一般：anchor 跟同長度的一段比，ANCHOR_MIN_SCORE 以上；或開頭 PREFIX_CHARS 個字一字不差
      （「三四十歲」被辨識成「30、40歲」這種，整段分數會掉，但開頭是對的）。
    - window 的尾巴（拍手前講了兩三個字就拍手）：只跟 anchor 開頭同樣長度比，門檻放寬。
    """
    n = len(anchor)
    hits: list[tuple[int, float]] = []
    for start in range(len(window)):
        m = min(n, len(window) - start)
        piece = window[start : start + m]
        if m == n:
            score = _match_score(anchor, piece)
            need = ANCHOR_MIN_SCORE if n >= PREFIX_CHARS else SHORT_MIN_SCORE
            if score >= need or (
                n >= PREFIX_CHARS and piece[:PREFIX_CHARS] == anchor[:PREFIX_CHARS]
            ):
                hits.append((start, score))
        elif m >= 3:
            score = _match_score(anchor[:m], piece)
            if score >= SHORT_MIN_SCORE:
                hits.append((start, score))
        elif m == 2 and piece == anchor[:2]:
            hits.append((start, 100.0))
    if not hits:
        return None
    last = max(h[0] for h in hits)
    # 同一處的前後幾個位置都可能過門檻：在最後一處附近取分數最高的
    near = [h for h in hits if last - h[0] < n]
    return max(near, key=lambda h: (h[1], h[0]))


def find_redos(
    heard: Sequence[Heard], claps: Sequence[Clap], mask: np.ndarray
) -> tuple[list[Redo], list[Unresolved]]:
    """每個拍手決定剪哪裡。對不到的不剪內容（修修：「對不到就不剪。」），只剪拍手聲本身。"""
    chars, times, chunk_of, pos_in_chunk = _char_stream(heard)
    redos: list[Redo] = []
    unresolved: list[Unresolved] = []
    prev_clap: Clap | None = None
    for clap in claps:
        redo, problem = _redo_for(
            clap, prev_clap, heard, chars, times, chunk_of, pos_in_chunk, mask
        )
        if redo is not None:
            redos.append(redo)
        else:
            unresolved.append(problem)
            # 拍手聲不是內容：照樣剪掉（前後的停頓再交給縮停頓）
            redos.append(
                Redo(
                    clap.sec,
                    round(max(0.0, clap.sec - CLAP_PAD_SEC), 3),
                    round(clap.end_sec, 3),
                    "",
                )
            )
        prev_clap = clap
    return redos, unresolved


def _redo_for(clap, prev_clap, heard, chars, times, chunk_of, pos_in_chunk, mask):
    # 拍手後第一段有字的＝重講的開頭（段一定在拍手處切開，所以段的開頭時間是準的）
    a = next(
        (i for i, k in enumerate(chunk_of) if heard[k].chunk.start >= clap.end_sec - 0.2), None
    )
    hi = next(
        (i for i, k in enumerate(chunk_of) if heard[k].chunk.end > clap.sec + 0.2), len(chars)
    )
    # 拍手前、最後一個有字的地方之後，只有聽不出字的聲音（講了半個字就拍手）：剪那一小段
    last_said = times[hi - 1] if hi > 0 else 0.0
    if prev_clap is not None:
        last_said = max(last_said, prev_clap.end_sec)
    fragments = [
        h.chunk
        for h in heard
        if h.chunk.start >= last_said - 0.05
        and h.chunk.end <= clap.sec + 0.2
        and not h.text.strip()
    ]
    if fragments:
        start = fragments[0].start
        if prev_clap is not None and start <= prev_clap.end_sec + 0.3:
            start = prev_clap.sec  # 兩次拍手之間什麼都聽不出來：整塊剪
        return Redo(clap.sec, round(start, 3), round(clap.end_sec, 3), "（聽不出字）"), None
    if a is None:
        return None, Unresolved(clap.sec, "拍手後沒有聽到任何字")
    same_chunk = sum(1 for k in chunk_of[a : a + ANCHOR_CHARS] if k == chunk_of[a])
    anchor = chars[a : a + same_chunk]
    if len(anchor) < 2:
        return None, Unresolved(clap.sec, "拍手後的字太少，無法比對", chars[a : a + 20])
    lo = next(
        (i for i, k in enumerate(chunk_of) if heard[k].chunk.start >= clap.sec - MAX_REDO_SEC),
        hi,
    )
    hit = _last_match(chars[lo:hi], anchor) if hi > lo else None
    if hit is None:
        said = "".join(chars[max(lo, hi - 20) : hi])
        return None, Unresolved(
            clap.sec, f"拍手前找不到同一句（拍手前：…{said}）", chars[a : a + 20]
        )
    i = lo + hit[0]
    if pos_in_chunk[i] <= 1:  # 落在一段的開頭：從那段的開頭剪（段的開頭一定是停頓）
        cut_in = heard[chunk_of[i]].chunk.start
    else:
        cut_in = _snap_back_to_silence(mask, times[i])
    return Redo(clap.sec, round(cut_in, 3), round(clap.end_sec, 3), anchor), None


# ── 留哪些格 ───────────────────────────────────────────────────────────


def keep_mask(n_frames: int, redos: Sequence[Redo], mask: np.ndarray) -> tuple[np.ndarray, int]:
    """10ms 一格：要留的格。先拿掉重講，再把（接起來之後）過長的停頓縮短。"""
    keep = np.ones(n_frames, dtype=bool)
    for r in redos:
        keep[int(r.cut_in / FRAME_SEC) : int(np.ceil(r.cut_out / FRAME_SEC))] = False
    # 頭尾的靜音也當停頓處理
    idx = np.flatnonzero(keep)
    voiced = mask[:n_frames][idx] if len(mask) >= n_frames else np.resize(mask, n_frames)[idx]
    max_len = int(round(PAUSE_MAX_SEC / FRAME_SEC))
    keep_len = int(round(PAUSE_KEEP_SEC / FRAME_SEC))
    shortened = 0
    i, n = 0, len(idx)
    while i < n:
        if voiced[i]:
            i += 1
            continue
        j = i
        while j < n and not voiced[j]:
            j += 1
        run = j - i
        if run > max_len:
            if i == 0:  # 開頭：只留 keep_len
                drop = idx[i : j - keep_len]
            elif j == n:  # 結尾
                drop = idx[i + keep_len : j]
            else:
                half = keep_len // 2
                drop = idx[i + half : j - (keep_len - half)]
            keep[drop] = False
            shortened += 1
        i = j
    return keep, shortened


def to_segments(keep: np.ndarray) -> list[tuple[int, int]]:
    """10ms 格的保留區 → 29.97 格數的段（四捨五入；太短的段不要）。"""
    segs: list[tuple[int, int]] = []
    i, n = 0, len(keep)
    while i < n:
        if not keep[i]:
            i += 1
            continue
        j = i
        while j < n and keep[j]:
            j += 1
        a = int(round(Fraction(i) * Fraction(FRAME_SEC).limit_denominator(1000) * FPS))
        b = int(round(Fraction(j) * Fraction(FRAME_SEC).limit_denominator(1000) * FPS))
        if b > a:
            if segs and a <= segs[-1][1]:
                segs[-1] = (segs[-1][0], max(b, segs[-1][1]))
            else:
                segs.append((a, b))
        i = j
    return segs


def rough_cut(heard: Sequence[Heard], claps: Sequence[Clap], speech: np.ndarray) -> RoughCutResult:
    """speech：speech_mask() 的結果（原始音軌 10ms 一格有沒有聲音）。"""
    redos, unresolved = find_redos(heard, claps, speech)
    keep, shortened = keep_mask(len(speech), redos, speech)
    segments = to_segments(keep)
    return RoughCutResult(
        segments=segments,
        redos=redos,
        unresolved=unresolved,
        pauses_shortened=shortened,
        source_sec=round(len(speech) * FRAME_SEC, 3),
        kept_sec=round(float(sum(b - a for a, b in segments) / FPS), 3),
    )
