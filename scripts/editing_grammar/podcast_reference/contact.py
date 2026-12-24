# -*- coding: utf-8 -*-
"""Contact sheet from images with labels.

Usage:
  python -I contact.py <out.jpg> <cols> <tile_w> <img1>[::label] <img2>[::label] ...
  python -I contact.py <out.jpg> <cols> <tile_w> --fps1 <fps1_dir> <t0> <t1> <step>
"""

import sys
from pathlib import Path

import cv2
import numpy as np


def tile(path, label, tw):
    img = cv2.imread(str(path))
    if img is None:
        img = np.zeros((270, 480, 3), np.uint8)
    h = int(img.shape[0] * tw / img.shape[1])
    img = cv2.resize(img, (tw, h), interpolation=cv2.INTER_AREA)
    bar = np.zeros((20, tw, 3), np.uint8)
    cv2.putText(
        bar, label[:60], (3, 15), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA
    )
    return np.vstack([bar, img])


def main():
    out, cols, tw = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    items = []
    if sys.argv[4] == "--fps1":
        d = Path(sys.argv[5])
        t0, t1, st = float(sys.argv[6]), float(sys.argv[7]), float(sys.argv[8])
        t = t0
        while t <= t1:
            sec = int(t)
            m, s = divmod(sec, 60)
            h, m = divmod(m, 60)
            items.append((d / f"{sec + 1:05d}.jpg", f"{h}:{m:02d}:{s:02d}"))
            t += st
    else:
        for a in sys.argv[4:]:
            p, _, lab = a.partition("::")
            items.append((Path(p), lab or Path(p).stem))
    tiles = [tile(p, label, tw) for p, label in items]
    th = max(t.shape[0] for t in tiles)
    tiles = [
        np.vstack([t, np.zeros((th - t.shape[0], tw, 3), np.uint8)]) if t.shape[0] < th else t
        for t in tiles
    ]
    rows = []
    for i in range(0, len(tiles), cols):
        r = tiles[i : i + cols]
        r += [np.zeros_like(tiles[0])] * (cols - len(r))
        rows.append(np.hstack(r))
    cv2.imwrite(out, np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 85])
    print(out, len(items))


if __name__ == "__main__":
    main()
