# -*- coding: utf-8 -*-
"""Adaptive hard-cut + gradual-transition detection on 24fps 64x36 thumbnails.

Usage: python -I detect_cuts.py <analysis_dir> [--fps 24]
Reads  analysis_dir/thumbs64.npy
Writes analysis_dir/cuts.json  {fps, n_frames, cuts:[frame], gradual:[[f0,f1]], diffs stats}
"""

import json
import sys
from pathlib import Path

import numpy as np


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
    fps = 24.0
    arr = np.load(d / "thumbs64.npy", mmap_mode="r")
    n = len(arr)
    d1 = frame_diffs(arr, 1)
    hist = hist_feats(np.asarray(arr))
    hd = np.zeros(n, dtype=np.float32)
    hd[1:] = 0.5 * np.abs(hist[1:] - hist[:-1]).sum(axis=1)  # 0..1

    # local baseline (median of neighbours excluding +-1)
    W = 24
    base = np.zeros(n, dtype=np.float32)
    for i in range(n):
        lo, hi = max(1, i - W), min(n, i + W + 1)
        nb = np.concatenate([d1[lo : max(lo, i - 1)], d1[min(hi, i + 2) : hi]])
        base[i] = np.median(nb) if len(nb) else 0
    score = d1 / (base + 1.5)

    cand = np.where(((d1 >= 7) & (score >= 4.0)) | (d1 >= 28) | ((hd >= 0.35) & (score >= 3.0)))[0]
    # debounce: within 5 frames keep the max
    cuts = []
    for i in cand:
        if cuts and i - cuts[-1] <= 5:
            if d1[i] > d1[cuts[-1]]:
                cuts[-1] = int(i)
            continue
        cuts.append(int(i))

    # gradual transitions: big change over 12 frames without a hard cut inside
    d12 = frame_diffs(arr, 12)
    cutset = np.zeros(n, dtype=bool)
    for c in cuts:
        cutset[max(0, c - 12) : c + 13] = True
    grad_idx = np.where((d12 >= 22) & (~cutset))[0]
    gradual = []
    for i in grad_idx:
        if gradual and i - gradual[-1][1] <= 3:
            gradual[-1][1] = int(i)
        else:
            gradual.append([int(i), int(i)])
    gradual = [[a - 12, b] for a, b in gradual if b - a >= 2]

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
        f"frames={n} cuts={len(cuts)} gradual={len(gradual)} "
        f"median_shot={np.median(durs):.2f}s mean={durs.mean():.2f}s"
    )


if __name__ == "__main__":
    main()
