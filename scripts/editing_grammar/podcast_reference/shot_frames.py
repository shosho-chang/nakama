# -*- coding: utf-8 -*-
"""Build shot list from cuts.json and grab start/mid/end frames per shot (480x270).

Usage: python -I shot_frames.py <video> <analysis_dir>
Writes analysis_dir/shots.json [{id,f0,f1,start,end,dur,frames:{a,b,c}}]
       analysis_dir/shotframes/s{id:04d}_{a|b|c}.jpg
"""

import json
import sys
from pathlib import Path

import cv2


def main():
    video, d = sys.argv[1], Path(sys.argv[2])
    cj = json.load(open(d / "cuts.json"))
    fps, n = cj["fps"], cj["n_frames"]
    bounds = [0] + cj["cuts"] + [n]
    shots = []
    want: dict[int, list[tuple[int, str]]] = {}
    for i in range(len(bounds) - 1):
        f0, f1 = bounds[i], bounds[i + 1]  # [f0, f1)
        sid = i + 1
        L = f1 - f0
        pts = {"b": f0 + L // 2}
        if L >= 18:
            pts["a"] = f0 + 3
            pts["c"] = f1 - 4
        shots.append(
            {
                "id": sid,
                "f0": f0,
                "f1": f1,
                "start": round(f0 / fps, 3),
                "end": round(f1 / fps, 3),
                "dur": round(L / fps, 3),
                "frames": {k: f"s{sid:04d}_{k}.jpg" for k in pts},
            }
        )
        for k, f in pts.items():
            want.setdefault(f, []).append((sid, k))
    out = d / "shotframes"
    out.mkdir(exist_ok=True)
    cap = cv2.VideoCapture(video)
    targets = sorted(want)
    ti = 0
    f = 0
    while ti < len(targets):
        ok = cap.grab()
        if not ok:
            break
        if f == targets[ti]:
            ok, img = cap.retrieve()
            img = cv2.resize(img, (480, 270), interpolation=cv2.INTER_AREA)
            for sid, k in want[f]:
                cv2.imwrite(str(out / f"s{sid:04d}_{k}.jpg"), img, [cv2.IMWRITE_JPEG_QUALITY, 88])
            ti += 1
        f += 1
        if f % 20000 == 0:
            print("frame", f, flush=True)
    json.dump(shots, open(d / "shots.json", "w"))
    print("shots", len(shots), "frames grabbed", ti, "/", len(targets))


if __name__ == "__main__":
    main()
