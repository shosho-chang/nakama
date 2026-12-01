"""把原始錄影切成小段再送 Memo 逐字辨識（規格 §2.3 第 3 步）。

整支一次送 Memo 的話，碰到拍手和長停頓，字的時間會糊掉好幾秒（2026-12-01《財富階梯》C5507 實測：
重講的「第三階」被標在拍手之前），剪點就找錯。所以先用音量切段：每個拍手、每個長停頓都是切點，
太長的段再從段內最長的停頓切開。每段一個小檔，Memo 一次跑完（模型只載一次）；
字的時間＝段的開頭＋段內時間，最多只會糊在一段裡面。
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from agents.brook.youtube_video.rough_cut import memo
from agents.brook.youtube_video.rough_cut.claps import Clap
from agents.brook.youtube_video.rough_cut.memo import Token

FRAME_SEC = 0.01
SPLIT_PAUSE_SEC = 0.6  # 這麼長的停頓一定切
MAX_CHUNK_SEC = 25.0  # whisper 一次看 30 秒，留點餘裕
MIN_CHUNK_SEC = 0.3
PAD_SEC = 0.1
CLAP_GUARD_SEC = 0.05


@dataclass(frozen=True)
class Chunk:
    index: int
    start: float
    end: float


@dataclass(frozen=True)
class Heard:
    """一段聽到什麼：段的時間＋段內每個字（時間已換成原始錄影的秒數）。"""

    chunk: Chunk
    tokens: tuple[Token, ...]

    @property
    def text(self) -> str:
        return "".join(t.text for t in self.tokens)


def _runs(mask: np.ndarray, value: bool) -> list[tuple[int, int]]:
    out, i, n = [], 0, len(mask)
    while i < n:
        if mask[i] != value:
            i += 1
            continue
        j = i
        while j < n and mask[j] == value:
            j += 1
        out.append((i, j))
        i = j
    return out


def plan(speech: np.ndarray, claps: Sequence[Clap]) -> list[Chunk]:
    """有聲音的地方切成段；拍手本身算沒聲音（拍手前後一定切開）。"""
    voiced = speech.copy()
    for c in claps:
        a = max(0, int((c.sec - CLAP_GUARD_SEC) / FRAME_SEC))
        b = int((c.end_sec + CLAP_GUARD_SEC) / FRAME_SEC) + 1
        voiced[a:b] = False
    # 短停頓併進有聲音（不切），長停頓留著當切點
    split = int(SPLIT_PAUSE_SEC / FRAME_SEC)
    joined = voiced.copy()
    for a, b in _runs(voiced, False):
        if a > 0 and b < len(voiced) and b - a < split and not _has_clap(a, b, claps):
            joined[a:b] = True
    spans: list[tuple[int, int]] = []
    for a, b in _runs(joined, True):
        spans.extend(_split_long(a, b, voiced))
    chunks = []
    total = len(speech) * FRAME_SEC
    for a, b in spans:
        if (b - a) * FRAME_SEC < MIN_CHUNK_SEC:
            continue
        start = max(0.0, a * FRAME_SEC - PAD_SEC)
        end = min(total, b * FRAME_SEC + PAD_SEC)
        chunks.append(Chunk(len(chunks), round(start, 3), round(end, 3)))
    return chunks


def _has_clap(a: int, b: int, claps: Sequence[Clap]) -> bool:
    return any(a * FRAME_SEC <= c.sec <= b * FRAME_SEC for c in claps)


def _split_long(a: int, b: int, voiced: np.ndarray) -> list[tuple[int, int]]:
    limit = int(MAX_CHUNK_SEC / FRAME_SEC)
    if b - a <= limit:
        return [(a, b)]
    pauses = [(x, y) for x, y in _runs(voiced[a:b], False) if x > 0 and y < b - a]
    if not pauses:
        mid = a + (b - a) // 2
        return _split_long(a, mid, voiced) + _split_long(mid, b, voiced)
    x, y = max(pauses, key=lambda p: p[1] - p[0])
    cut = a + (x + y) // 2
    return _split_long(a, cut, voiced) + _split_long(cut, b, voiced)


def write_wavs(source_wav: Path, chunks: Sequence[Chunk], out_dir: Path) -> list[Path]:
    """每段切成 16k 單聲道小檔（Memo 吃的格式）；已經有的不重切。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for c in chunks:
        path = out_dir / f"{c.index:04d}.wav"
        if not path.is_file():
            subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-y",
                    "-ss",
                    f"{c.start:.3f}",
                    "-t",
                    f"{c.end - c.start:.3f}",
                    "-i",
                    str(source_wav),
                    "-map",
                    "0:a:0",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-c:a",
                    "pcm_s16le",
                    str(path),
                ],
                check=True,
            )
        paths.append(path)
    return paths


def recognize(
    source_wav: Path, chunks: Sequence[Chunk], work_dir: Path, prompt: str = ""
) -> list[Heard]:
    wavs = write_wavs(source_wav, chunks, work_dir)
    srts = memo.run_batch(wavs, word_level=True, prompt=prompt)
    heard = []
    for c, srt in zip(chunks, srts, strict=True):
        raw = memo.parse_tokens(srt.read_bytes())
        tokens = memo.strip_hallucinations(raw)
        dur = c.end - c.start
        shifted = tuple(
            Token(
                t.text, round(c.start + min(t.start, dur), 3), round(c.start + min(t.end, dur), 3)
            )
            for t in tokens
        )
        heard.append(Heard(c, shifted))
    return heard
