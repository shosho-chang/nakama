"""從某一版時間軸的剪點，把處理後的聲音接成一支 WAV（規格 §2.3 第 7 步，給 Memo 整句辨識）。

規格寫「從最新版時間軸輸出 WAV」。這裡不叫 Resolve 算繪，而是照讀回的剪點直接從
`audio_processed.wav` 切出來接起來：A1 就是這支聲音用同一組剪點，接出來跟時間軸上的聲音逐格一樣，
字幕時間＝時間軸時間。
（推論：修修在 DaVinci 只改剪點；若動了音量、淡入淡出，辨識不受影響。）
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from fractions import Fraction
from pathlib import Path

import numpy as np

SR = 16000
FPS = Fraction(30000, 1001)


def _sample(frame: int) -> int:
    return int(round(Fraction(frame) / FPS * SR))


def splice(source: np.ndarray, segments: Sequence[tuple[int, int]]) -> np.ndarray:
    """照剪點接起來。每段的輸出位置用「時間軸上累計第幾格」換算，接很多段也不會漂。"""
    out = []
    acc = 0
    for a, b in segments:
        length = _sample(acc + b - a) - _sample(acc)
        start = _sample(a)
        piece = source[start : start + length]
        if len(piece) < length:  # 最後一段超出聲音長度：補靜音
            piece = np.concatenate([piece, np.zeros(length - len(piece), dtype=source.dtype)])
        out.append(piece)
        acc += b - a
    return np.concatenate(out) if out else np.zeros(0, dtype=np.float32)


def export(audio: Path, segments: Sequence[tuple[int, int]], out_wav: Path) -> Path:
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(audio), "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
        capture_output=True,
        check=True,
    ).stdout
    spliced = splice(np.frombuffer(raw, dtype=np.float32), segments)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "-",
         "-c:a", "pcm_s16le", str(out_wav)],
        input=spliced.astype(np.float32).tobytes(),
        check=True,
    )  # fmt: skip
    return out_wav
