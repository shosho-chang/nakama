# -*- coding: utf-8 -*-
"""Build shot list from cuts.json and grab start/mid/end frames per shot (long side 480).

Usage: python -I shot_frames.py <video> <analysis_dir>
Writes analysis_dir/shots.json [{id,f0,f1,start,end,dur,frames:{a,b,c}}]
       analysis_dir/shotframes/s{id:04d}_{a|b|c}.jpg  (16:9 -> 480x270, 9:16 -> 270x480)
Times are frame / fps with the fps of the video itself (ffprobe; else video_meta.json, else the
fps in cuts.json). b = middle frame; a / c = 1/8 s inside each end, only for shots >= 3/4 s
(at 24 fps: f0 + 3 and f1 - 4, shots of 18 frames or more).
"""

import json
import sys
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent))
import videometa  # noqa: E402

FRAME_LONG = 480


def main():
    video, d = sys.argv[1], Path(sys.argv[2])
    cj = json.load(open(d / "cuts.json"))
    n = cj["n_frames"]
    meta, src = videometa.load_meta(video=video, analysis_dir=d)
    rate = videometa.resolve_rate(meta, src, cuts_fps=cj["fps"])
    if meta is not None and meta.get("nb_frames") not in (None, n):
        print(
            f"WARNING: cuts.json has {n} frames, the video has {meta['nb_frames']}",
            file=sys.stderr,
            flush=True,
        )
    bounds = [0] + cj["cuts"] + [n]
    shots = []
    want: dict[int, list[tuple[int, str]]] = {}
    for i in range(len(bounds) - 1):
        f0, f1 = bounds[i], bounds[i + 1]  # [f0, f1)
        sid = i + 1
        L = f1 - f0
        pts = videometa.shot_keyframes(f0, f1, rate)
        shots.append(
            {
                "id": sid,
                "f0": f0,
                "f1": f1,
                "start": round(rate.t(f0), 3),
                "end": round(rate.t(f1), 3),
                "dur": round(rate.t(L), 3),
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
    size = None
    while ti < len(targets):
        ok = cap.grab()
        if not ok:
            break
        if f == targets[ti]:
            ok, img = cap.retrieve()
            if size is None:
                size = videometa.fit_long_side(img.shape[1], img.shape[0], FRAME_LONG)
            img = cv2.resize(img, size, interpolation=cv2.INTER_AREA)
            for sid, k in want[f]:
                cv2.imwrite(str(out / f"s{sid:04d}_{k}.jpg"), img, [cv2.IMWRITE_JPEG_QUALITY, 88])
            ti += 1
        f += 1
        if f % 20000 == 0:
            print("frame", f, flush=True)
    json.dump(shots, open(d / "shots.json", "w"))
    print("fps", rate, "shots", len(shots), "frames grabbed", ti, "/", len(targets), "size", size)


if __name__ == "__main__":
    main()
