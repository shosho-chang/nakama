# -*- coding: utf-8 -*-
"""Prepare review batches for vision subagents (CPU only).

Usage: python -I prep_review.py <video> <analysis_dir> <out_dir> <ids.json>
                                [--batches 6] [--prefix rev]
ids.json: list of shot ids to review.
Creates out_dir/hires/s{id}_{a|b|c}.jpg (960px), out_dir/rows/shot{id:04d}.jpg (3x640 row),
out_dir/{prefix}_batch{k}.json with shot meta + transcript.
"""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

NAMES = {0: "NATE(guest)", 1: "STEVEN(host)"}


def grab(video, t, out):
    if out.exists():
        return
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-v",
            "error",
            "-ss",
            f"{t:.3f}",
            "-i",
            video,
            "-frames:v",
            "1",
            "-vf",
            "scale=960:-2",
            "-q:v",
            "3",
            str(out),
        ],
        check=True,
        timeout=120,
    )


def fmt(t):
    m, s = divmod(t, 60)
    h, m = divmod(int(m), 60)
    return f"{h}:{m:02d}:{s:05.2f}"


def main():
    video, d, out = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    ids = json.load(open(sys.argv[4]))
    nb = int(sys.argv[sys.argv.index("--batches") + 1]) if "--batches" in sys.argv else 6
    prefix = sys.argv[sys.argv.index("--prefix") + 1] if "--prefix" in sys.argv else "rev"
    fps = 24.0
    shots = {s["id"]: s for s in json.load(open(d / "shots.json"))}
    words = json.load(open(d / "words.json", encoding="utf-8"))
    (out / "hires").mkdir(parents=True, exist_ok=True)
    (out / "rows").mkdir(parents=True, exist_ok=True)
    jobs = []
    for i in ids:
        s = shots[i]
        f0, f1 = s["f0"], s["f1"]
        L = f1 - f0
        pts = {"b": (f0 + L // 2) / fps}
        if L >= 18:
            pts["a"] = (f0 + 3) / fps
            pts["c"] = (f1 - 4) / fps
        s["_pts"] = pts
        for k, t in pts.items():
            jobs.append((t, out / "hires" / f"s{i:04d}_{k}.jpg"))
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(lambda j: grab(video, *j), jobs))
    metas = []
    for i in ids:
        s = shots[i]
        tiles = []
        for k in ("a", "b", "c"):
            if k not in s["_pts"]:
                continue
            img = cv2.imread(str(out / "hires" / f"s{i:04d}_{k}.jpg"))
            img = cv2.resize(img, (640, 360), interpolation=cv2.INTER_AREA)
            bar = np.zeros((22, 640, 3), np.uint8)
            cv2.putText(
                bar,
                f"shot {i} frame {k} @ {fmt(s['_pts'][k])}",
                (4, 16),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                (255, 255, 255),
                1,
                cv2.LINE_AA,
            )
            tiles.append(np.vstack([bar, img]))
        cv2.imwrite(
            str(out / "rows" / f"shot{i:04d}.jpg"), np.hstack(tiles), [cv2.IMWRITE_JPEG_QUALITY, 88]
        )
        # transcript during the shot (+-1s context marked)
        seg = []
        cur = None
        for w in words:
            if w["e"] < s["start"] - 1.0 or w["s"] > s["end"] + 1.0:
                continue
            inside = w["e"] > s["start"] and w["s"] < s["end"]
            tag = NAMES[w["spk"]]
            key = (tag, inside)
            if cur and cur[0] == key:
                cur[1].append(w["w"])
            else:
                cur = [key, [w["w"]]]
                seg.append(cur)
        speech = " ".join(
            ("" if k[1] else "(context) ") + k[0] + ": " + " ".join(ws) for k, ws in seg
        )
        metas.append(
            {
                "id": i,
                "start": fmt(s["start"]),
                "end": fmt(s["end"]),
                "dur_s": s["dur"],
                "row_image": str(out / "rows" / f"shot{i:04d}.jpg").replace("\\", "/"),
                "hires": {
                    k: str(out / "hires" / f"s{i:04d}_{k}.jpg").replace("\\", "/")
                    for k in s["_pts"]
                },
                "speech": speech,
            }
        )
    per = (len(metas) + nb - 1) // nb
    for k in range(nb):
        chunk = metas[k * per : (k + 1) * per]
        if chunk:
            json.dump(
                chunk,
                open(out / f"{prefix}_batch{k}.json", "w", encoding="utf-8"),
                ensure_ascii=False,
                indent=1,
            )
    print("prepared", len(metas), "shots in", nb, "batches")


if __name__ == "__main__":
    main()
