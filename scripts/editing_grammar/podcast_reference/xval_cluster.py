# -*- coding: utf-8 -*-
"""CPU-cheap shot clustering for cross-validation episodes (no neural nets).

Feature = shot middle-frame thumbnail from thumbs64.npy (+ start/end frames), blurred, PCA-50;
KMeans k. Sheet tiles have long side 240 (16:9 -> 240x135, 9:16 -> 135x240).
Writes analysis/xclusters.json {shot_id: cluster} and one overview sheet:
  <sheet> : per cluster a row of up to 6 sample b-frames, labelled "cXX n=.. dur=..s"

Usage: python -I xval_cluster.py <episode_dir> <sheet.jpg> [--k 24]
"""

import json
import sys
from pathlib import Path

import cv2
import numpy as np
from sklearn.cluster import KMeans
from sklearn.decomposition import PCA

sys.path.insert(0, str(Path(__file__).resolve().parent))
import videometa  # noqa: E402

TILE_LONG = 240


def main():
    ep, sheet = Path(sys.argv[1]), sys.argv[2]
    k = int(sys.argv[sys.argv.index("--k") + 1]) if "--k" in sys.argv else 24
    a = ep / "analysis"
    shots = json.load(open(a / "shots.json"))
    th = np.load(a / "thumbs64.npy", mmap_mode="r")
    X = []
    for s in shots:
        f0, f1 = s["f0"], s["f1"]
        mids = [
            min(f1 - 1, max(f0, f))
            for f in ((f0 + f1) // 2, f0 + (f1 - f0) // 4, f0 + 3 * (f1 - f0) // 4)
        ]
        v = np.mean(
            [cv2.GaussianBlur(np.asarray(th[m], np.float32), (5, 5), 0) for m in mids], axis=0
        )
        X.append(v.ravel() / 255.0)
    X = np.array(X)
    Z = PCA(50, random_state=0).fit_transform(X)
    km = KMeans(k, n_init=10, random_state=0).fit(Z)
    lab = km.labels_
    d = np.linalg.norm(Z - km.cluster_centers_[lab], axis=1)
    json.dump({str(s["id"]): int(c) for s, c in zip(shots, lab)}, open(a / "xclusters.json", "w"))
    order = sorted(range(k), key=lambda c: -sum(s["dur"] for s, cl in zip(shots, lab) if cl == c))
    rows = []
    # thumbs64.npy is (N, H, W, 3): its shape gives the aspect ratio of the video
    tw, tile_h = videometa.fit_long_side(th.shape[2], th.shape[1], TILE_LONG)
    for c in order:
        idx = [i for i in range(len(shots)) if lab[i] == c]
        tot = sum(shots[i]["dur"] for i in idx)
        idx_sorted = sorted(idx, key=lambda i: d[i])
        pick = [
            idx_sorted[int(x)] for x in np.linspace(0, len(idx_sorted) - 1, min(6, len(idx_sorted)))
        ]
        tiles = []
        for i in pick:
            img = cv2.imread(str(a / "shotframes" / shots[i]["frames"]["b"]))
            img = cv2.resize(img, (tw, tile_h), interpolation=cv2.INTER_AREA)
            cv2.putText(
                img,
                f"#{shots[i]['id']} {shots[i]['start']:.0f}s",
                (3, tile_h - 5),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.4,
                (0, 255, 255),
                1,
                cv2.LINE_AA,
            )
            tiles.append(img)
        while len(tiles) < 6:
            tiles.append(np.zeros((tile_h, tw, 3), np.uint8))
        bar = np.zeros((tile_h, 150, 3), np.uint8)
        cv2.putText(
            bar,
            f"c{c:02d}",
            (5, 40),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.9,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
        )
        cv2.putText(
            bar,
            f"n={len(idx)}",
            (5, 75),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.6,
            (255, 255, 255),
            1,
            cv2.LINE_AA,
        )
        cv2.putText(
            bar,
            f"{tot:.0f}s",
            (5, 105),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.6,
            (255, 255, 255),
            1,
            cv2.LINE_AA,
        )
        rows.append(np.hstack([bar] + tiles))
    half = (len(rows) + 1) // 2
    cv2.imwrite(
        sheet.replace(".jpg", "_1.jpg"), np.vstack(rows[:half]), [cv2.IMWRITE_JPEG_QUALITY, 85]
    )
    cv2.imwrite(
        sheet.replace(".jpg", "_2.jpg"), np.vstack(rows[half:]), [cv2.IMWRITE_JPEG_QUALITY, 85]
    )
    print("clusters", k, "shots", len(shots))


if __name__ == "__main__":
    main()
