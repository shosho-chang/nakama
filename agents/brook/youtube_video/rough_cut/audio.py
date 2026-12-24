"""聲音：從錄影抽出原始音軌、送 Auphonic、驗證處理後的聲音跟原始錄影對得上（規格 §2.3 第 2 步）。

修修：「A 先處理原檔」——整支原始音軌先送 Auphonic（不裁頭尾靜音），處理後另存、原檔不覆蓋。
**硬檢查**：處理後的聲音必須跟原始錄影一樣長、而且每個位置都對得上（免費方案片頭會加 jingle，
程式要裁掉；裁不準的話聲音跟畫面會錯開）。這裡在開頭、中間、結尾附近各取一段比對，
差超過 ALIGN_TOL_SEC 就停。
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import numpy as np

ALIGN_SR = 8000
ALIGN_TOL_SEC = 0.01  # 10ms，不到 29.97 一格（33ms）的三分之一
LENGTH_TOL_SEC = 0.01
PROBE_SEC = 6.0
SEARCH_SEC = 1.0
MIN_PEAK = 0.5


class AudioError(RuntimeError):
    """聲音處理失敗或對不上；訊息直接給修修看。"""


def extract(media: Path, out_wav: Path) -> Path:
    """錄影裡的聲音原封不動抽成 WAV（48k、原聲道數、16-bit）。已經有就沿用。"""
    if out_wav.is_file():
        return out_wav
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_wav.with_suffix(".part.wav")
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(media),
            "-map",
            "0:a:0",
            "-vn",
            "-c:a",
            "pcm_s16le",
            "-ar",
            "48000",
            str(tmp),
        ],
        check=True,
    )
    tmp.replace(out_wav)
    return out_wav


def duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return float(out)


def _mono(path: Path, start: float, length: float) -> np.ndarray:
    raw = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            f"{max(0.0, start):.4f}",
            "-t",
            f"{length:.4f}",
            "-i",
            str(path),
            "-ac",
            "1",
            "-ar",
            str(ALIGN_SR),
            "-f",
            "f32le",
            "-",
        ],
        capture_output=True,
        check=True,
    ).stdout
    return np.frombuffer(raw, dtype=np.float32)


def offset_at(processed: Path, source: Path, at: float) -> tuple[float, float]:
    """原始錄影 at 秒那一段，在處理後的聲音裡差幾秒（正＝處理後的比較晚）。

    回傳（差幾秒、相關度）。
    """
    needle = _mono(source, at, PROBE_SEC)
    hay = _mono(processed, at - SEARCH_SEC, PROBE_SEC + 2 * SEARCH_SEC)
    if len(needle) < ALIGN_SR or len(hay) < len(needle):
        raise AudioError(f"{at:.0f} 秒附近的聲音太短，無法比對")
    needle = needle - needle.mean()
    hay = hay - hay.mean()
    n = len(hay) + len(needle)
    size = 1 << (n - 1).bit_length()
    corr = np.fft.irfft(np.fft.rfft(hay, size) * np.conj(np.fft.rfft(needle, size)), size)
    corr = corr[: len(hay) - len(needle) + 1]
    # 正規化：每個位置的 hay 能量
    energy = np.sqrt(np.convolve(hay**2, np.ones(len(needle)), "valid"))
    peak_i = int(np.argmax(corr / (energy * np.linalg.norm(needle) + 1e-9)))
    peak = float(corr[peak_i] / (energy[peak_i] * np.linalg.norm(needle) + 1e-9))
    lead = min(SEARCH_SEC, at)  # hay 實際從 at - lead 開始
    return peak_i / ALIGN_SR - lead, peak


def verify_alignment(processed: Path, source: Path) -> list[dict]:
    """長度一樣、開頭中間結尾都對得上；不對就丟 AudioError。回傳每個比對點的結果（寫進報告）。"""
    src_len, out_len = duration(source), duration(processed)
    if abs(src_len - out_len) > LENGTH_TOL_SEC:
        raise AudioError(
            f"Auphonic 處理後長度 {out_len:.3f} 秒，原始錄影 {src_len:.3f} 秒，不一樣——停下來，"
            "聲音會跟畫面錯開"
        )
    checks = []
    for frac in (0.1, 0.5, 0.9):
        at = max(SEARCH_SEC, min(src_len - PROBE_SEC - SEARCH_SEC, src_len * frac))
        lag, peak = offset_at(processed, source, at)
        checks.append(
            {"at_sec": round(at, 1), "offset_sec": round(lag, 4), "match": round(peak, 3)}
        )
        if peak < MIN_PEAK:
            raise AudioError(
                f"{at:.0f} 秒附近處理後的聲音跟原始錄影比對不起來（相關度 {peak:.2f}）"
            )
        if abs(lag) > ALIGN_TOL_SEC:
            raise AudioError(
                f"{at:.0f} 秒附近處理後的聲音跟原始錄影差 {lag * 1000:+.0f}ms——停下來，"
                "jingle 可能沒裁準"
            )
    return checks


def auphonic(raw_wav: Path, out_wav: Path) -> Path:
    """整支原始音軌送 Auphonic，結果另存 out_wav。

    shared/auphonic 負責多帳號輪替、免費方案 jingle 對齊裁切。
    """
    if out_wav.is_file():
        return out_wav
    from shared.auphonic import normalize

    produced = normalize(raw_wav, output_dir=out_wav.parent / "auphonic")
    shutil.copyfile(produced, out_wav)
    return out_wav
