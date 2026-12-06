# -*- coding: utf-8 -*-
"""Contact sheet: for each candidate (shot, fps1 frame idx), show shot b-frame | candidate frame.
Usage: python -I pass2_sheet.py <analysis_dir> <cands.json> <out_prefix> [--per 12]
cands.json: [{shot, secs:[...]}]
Both pictures are scaled to long side 384 with the aspect ratio of the shot frame
(16:9 -> 384x216, 9:16 -> 216x384).
"""

import json
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import videometa  # noqa: E402

TILE_LONG = 384


def main():
    d = Path(sys.argv[1])
    cands = json.load(open(sys.argv[2]))
    pref = sys.argv[3]
    per = int(sys.argv[sys.argv.index("--per") + 1]) if "--per" in sys.argv else 12
    shots = {s["id"]: s for s in json.load(open(d / "shots.json"))}
    rows = []
    size = None
    for c in cands:
        s = shots[c["shot"]]
        b = cv2.imread(str(d / "shotframes" / s["frames"]["b"]))
        if size is None:
            size = videometa.fit_long_side(b.shape[1], b.shape[0], TILE_LONG)
        b = cv2.resize(b, size)
        t = c["secs"][len(c["secs"]) // 2]
        f = cv2.imread(str(d / "fps1" / f"{t + 1:05d}.jpg"))
        f = cv2.resize(f, size)
        lab = f"#{s['id']} {c.get('label', '')} t={t + 0.5:.1f}s"
        cv2.putText(f, lab, (4, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1, cv2.LINE_AA)
        rows.append(np.hstack([b, np.full((size[1], 6, 3), 255, np.uint8), f]))
    for k in range(0, len(rows), per):
        chunk = rows[k : k + per]
        half = (len(chunk) + 1) // 2
        left = np.vstack(chunk[:half])
        right = np.vstack(chunk[half:] + [np.zeros_like(chunk[0])] * (half - len(chunk[half:])))
        cv2.imwrite(
            f"{pref}_{k // per}.jpg",
            np.hstack([left, np.full((left.shape[0], 12, 3), 128, np.uint8), right]),
            [cv2.IMWRITE_JPEG_QUALITY, 82],
        )
    print(len(rows), "rows")


if __name__ == "__main__":
    main()
