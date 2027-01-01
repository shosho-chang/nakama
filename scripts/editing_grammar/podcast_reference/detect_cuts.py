# -*- coding: utf-8 -*-
"""Adaptive hard-cut + gradual-transition detection on the native-fps thumbnails.

Usage: python -I detect_cuts.py <analysis_dir> [--fps 24]
Reads  analysis_dir/thumbs64.npy, analysis_dir/video_meta.json (extract_features.py)
Writes analysis_dir/cuts.json  {fps, n_frames, cuts:[frame], gradual:[[f0,f1]], diffs stats}
fps: video_meta.json; without it --fps; without that 24.0 and a warning.
The windows below are times; they are turned into frames at the video's fps (the frame counts in
the comments are what 24 fps gives, the rate the thresholds were tuned on).
"""

import json
import sys
from fractions import Fraction
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import videometa  # noqa: E402

BASE_WIN_S = Fraction(1)  # local baseline: neighbours within +-1 s (24 frames)
DEBOUNCE_S = Fraction(5, 24)  # shortest shot: candidates this close are one cut (5 frames)
GRAD_SPAN_S = Fraction(1, 2)  # gradual transition = big change across this span (12 frames)
GRAD_MERGE_S = Fraction(1, 8)  # flagged frames this close are one transition (3 frames)
GRAD_MIN_S = Fraction(1, 12)  # shortest flagged run that is kept (2 frames)


def windows(fps) -> dict:
    """The time constants above as frame counts at `fps` (Rate, fraction or float)."""
    return {
        "base": videometa.sec_to_frames(BASE_WIN_S, fps, 1),
        "debounce": videometa.sec_to_frames(DEBOUNCE_S, fps, 1),
        "span": videometa.sec_to_frames(GRAD_SPAN_S, fps, 1),
        "merge": videometa.sec_to_frames(GRAD_MERGE_S, fps, 1),
        "min_run": videometa.sec_to_frames(GRAD_MIN_S, fps, 1),
    }


def frame_diffs(arr: np.ndarray, step: int = 1) -> np.ndarray:
    n = len(arr)
    out = np.zeros(n, dtype=np.float32)
    B = 4000
    for s in range(step, n, B):
        e = min(n, s + B)
        a = arr[s:e].astype(np.int16)
        b = arr[s - step : e - step].astype(np.int16)
        out[s:e] = np.abs(a - b).mean(axis=(1, 2, 3))
    return out


def hist_feats(arr: np.ndarray) -> np.ndarray:
    # coarse 4x4x4 RGB histogram per frame, normalized
    q = (arr // 64).astype(np.int32)
    idx = q[..., 0] * 16 + q[..., 1] * 4 + q[..., 2]
    n = len(arr)
    h = np.zeros((n, 64), dtype=np.float32)
    flat = idx.reshape(n, -1)
    for i in range(0, n, 4000):
        blk = flat[i : i + 4000]
        for j in range(len(blk)):
            h[i + j] = np.bincount(blk[j], minlength=64)
    h /= flat.shape[1]
    return h


def main():
    d = Path(sys.argv[1])
    cli_fps = float(sys.argv[sys.argv.index("--fps") + 1]) if "--fps" in sys.argv else None
    meta, src = videometa.load_meta(analysis_dir=d)
    rate = videometa.resolve_rate(meta, src, cli_fps=cli_fps)
    fps = rate.fps
    win = windows(rate)
    arr = np.load(d / "thumbs64.npy", mmap_mode="r")
    n = len(arr)
    d1 = frame_diffs(arr, 1)
    hist = hist_feats(np.asarray(arr))
    hd = np.zeros(n, dtype=np.float32)
    hd[1:] = 0.5 * np.abs(hist[1:] - hist[:-1]).sum(axis=1)  # 0..1

    # local baseline (median of neighbours excluding +-1)
    W = win["base"]
    base = np.zeros(n, dtype=np.float32)
    for i in range(n):
        lo, hi = max(1, i - W), min(n, i + W + 1)
        nb = np.concatenate([d1[lo : max(lo, i - 1)], d1[min(hi, i + 2) : hi]])
        base[i] = np.median(nb) if len(nb) else 0
    score = d1 / (base + 1.5)

    cand = np.where(((d1 >= 7) & (score >= 4.0)) | (d1 >= 28) | ((hd >= 0.35) & (score >= 3.0)))[0]
    # debounce: within DEBOUNCE_S keep the max
    cuts = []
    for i in cand:
        if cuts and i - cuts[-1] <= win["debounce"]:
            if d1[i] > d1[cuts[-1]]:
                cuts[-1] = int(i)
            continue
        cuts.append(int(i))

    # gradual transitions: big change over GRAD_SPAN_S without a hard cut inside
    span = win["span"]
    dspan = frame_diffs(arr, span)
    cutset = np.zeros(n, dtype=bool)
    for c in cuts:
        cutset[max(0, c - span) : c + span + 1] = True
    grad_idx = np.where((dspan >= 22) & (~cutset))[0]
    gradual = []
    for i in grad_idx:
        if gradual and i - gradual[-1][1] <= win["merge"]:
            gradual[-1][1] = int(i)
        else:
            gradual.append([int(i), int(i)])
    gradual = [[a - span, b] for a, b in gradual if b - a >= win["min_run"]]

    json.dump(
        {
            "fps": fps,
            "n_frames": int(n),
            "cuts": cuts,
            "gradual": gradual,
            "d1_at_cut": [round(float(d1[c]), 2) for c in cuts],
            "score_at_cut": [round(float(score[c]), 2) for c in cuts],
        },
        open(d / "cuts.json", "w"),
    )
    np.save(d / "d1.npy", d1)
    np.save(d / "hd.npy", hd)
    durs = np.diff([0] + cuts + [n]) / fps
    print(
        f"fps={rate} frames={n} cuts={len(cuts)} gradual={len(gradual)} "
        f"median_shot={np.median(durs):.2f}s mean={durs.mean():.2f}s"
    )


if __name__ == "__main__":
    main()
