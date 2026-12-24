"""拍手偵測（規格 §2.3 第 3 步）：用**原始音軌**找——Auphonic 的降噪可能把拍手壓掉。

拍手的樣子（2026-12-01 用《財富階梯》原始錄影 C5507 對修修手剪 B 版的剪點實測）：
高頻能量在 20ms 內暴衝 40dB 以上、比周圍 2 秒的中位數高 38dB 以上、80ms 左右就衰減掉。
這樣篩出 50 個，47 個落在修修剪掉的範圍裡，另 3 個在剪掉範圍結尾後 0.4–2 秒（推論：B 版剪點對回
原始錄影時的誤差）。講話的爆破音（ㄅㄆ）最高只到 30dB 左右，篩得掉。
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

SR = 48000
HOP_SEC = 0.005
PEAK_DB = 35.0  # 比周圍 2 秒中位數高多少
RISE_DB = 38.0  # 20ms 內上升多少
MIN_GAP_SEC = 0.3  # 一次拍手只算一個


@dataclass(frozen=True)
class Clap:
    sec: float  # 拍手最響那一刻
    end_sec: float  # 衰減到比最高點低 20dB 的時間
    peak_db: float
    rise_db: float


def decode_mono(path: Path, sr: int = SR) -> np.ndarray:
    raw = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            str(sr),
            "-f",
            "f32le",
            "-",
        ],
        capture_output=True,
        check=True,
    ).stdout
    return np.frombuffer(raw, dtype=np.float32)


def detect(samples: np.ndarray, sr: int = SR) -> list[Clap]:
    from scipy.ndimage import maximum_filter, median_filter

    hop = int(sr * HOP_SEC)
    hp = np.diff(samples)  # 一階差分當高通：拍手的能量在高頻，講話在低頻
    n = len(hp) // hop
    if n < 10:
        return []
    db = 20 * np.log10(np.sqrt((hp[: n * hop].reshape(n, hop) ** 2).mean(1)) + 1e-9)
    background = median_filter(db, size=int(2.0 / HOP_SEC))
    lag = int(0.02 / HOP_SEC)
    rise = db - np.concatenate([np.full(lag, db[0]), db[:-lag]])
    local_max = db == maximum_filter(db, size=int(0.2 / HOP_SEC))
    claps: list[Clap] = []
    for i in np.where((db - background >= PEAK_DB) & (rise >= RISE_DB) & local_max)[0]:
        t = i * HOP_SEC
        if claps and t - claps[-1].sec < MIN_GAP_SEC:
            continue
        k = i
        while k < n - 1 and db[k] > db[i] - 20 and k - i < int(0.5 / HOP_SEC):
            k += 1
        claps.append(
            Clap(
                round(float(t), 3),
                round(float(k * HOP_SEC), 3),
                round(float(db[i] - background[i]), 1),
                round(float(rise[i]), 1),
            )
        )
    return claps


def detect_file(path: Path) -> list[Clap]:
    return detect(decode_mono(Path(path)))
