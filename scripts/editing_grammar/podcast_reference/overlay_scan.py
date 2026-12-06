# -*- coding: utf-8 -*-
"""Pass 2: find overlay / graphic events INSIDE auto-labelled (clean) studio shots.

A clean shot can still carry a small overlay (keyword label, name title, list panel, fact box)
for part of its duration. Per-second CLIP embeddings that dip away from the shot's own median
embedding mark candidate seconds.

Usage: python -I overlay_scan.py <analysis_dir> <out.json> [--thr 0.94]
Writes out.json: [{shot, label, t0, t1 (fps1 frame idx), time0, time1 (seconds), min_sim,
secs:[...]}] and prints a summary.
"""

import json
import sys
from pathlib import Path

import numpy as np


def main():
    d = Path(sys.argv[1])
    thr = float(sys.argv[sys.argv.index("--thr") + 1]) if "--thr" in sys.argv else 0.94
    shots = {s["id"]: s for s in json.load(open(d / "shots.json"))}
    labels = json.load(open(d / "auto_labels.json"))
    F = np.load(d / "clip_fps1.npy")
    ev = []
    all_sims = []
    for o in labels:
        if not o["label"]:
            continue
        s = shots[o["id"]]
        # fps1 frame k shows t~=k+0.5 (ffmpeg fps filter, measured at cuts);
        # keep only frames >= 0.25 s inside the shot
        secs = [
            t
            for t in range(int(np.ceil(s["start"] - 0.25)), int(np.floor(s["end"] - 0.75)) + 1)
            if 0 <= t < len(F)
        ]
        if len(secs) < 3:
            continue
        E = F[secs]
        m = np.median(E, axis=0)
        m /= np.linalg.norm(m)
        sims = E @ m
        all_sims.extend(sims.tolist())
        low = sims < thr
        if not low.any():
            continue
        # contiguous runs of low seconds
        run = None
        for t, sv, lw in zip(secs, sims, low):
            if lw:
                if run and t == run["t1"] + 1:
                    run["t1"] = t
                    run["secs"].append(t)
                    run["min_sim"] = min(run["min_sim"], float(sv))
                else:
                    run = {
                        "shot": o["id"],
                        "label": o["label"],
                        "t0": t,
                        "t1": t,
                        "secs": [t],
                        "min_sim": float(sv),
                    }
                    ev.append(run)
            else:
                run = None
    for e in ev:
        e["min_sim"] = round(e["min_sim"], 3)
        e["time0"], e["time1"] = e["t0"] + 0.5, e["t1"] + 0.5  # frame index -> video seconds
    json.dump(ev, open(sys.argv[2], "w"), indent=0)
    a = np.array(all_sims)
    print(
        f"clean-shot seconds={len(a)} sim p1/p5/p50={np.percentile(a, [1, 5, 50]).round(3)} "
        f"events(thr={thr})={len(ev)} seconds_flagged={sum(len(e['secs']) for e in ev)}"
    )


if __name__ == "__main__":
    main()
