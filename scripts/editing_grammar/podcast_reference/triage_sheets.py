# -*- coding: utf-8 -*-
"""Camera labels (ORB + cluster fallback) and layout-triage contact sheets for a new episode.

The cheap first pass for episodes after the main sample: every shot's middle frame on a numbered
sheet, so one vision subagent can mark which shots carry graphics (see triage_brief.md). Only those
shots then get the detailed review of step 7.

Usage: python -I triage_sheets.py <A> <cluster_cam.json> [--per 30] [--cols 5] [--tile 384]
cluster_cam.json: {"<cluster id>": "<camera>"} for clusters that are one clean studio camera;
  used only when camera_orb.json has no label (close-ups with a blurred background give ORB too
  few features).
--tile is the long side of a tile; the other side follows the aspect ratio of the video
(A/video_meta.json, else the first shot frame): 16:9 -> 384x216, 9:16 -> 216x384.
Writes A/cams.json {shot_id: {cam, src: orb|cluster|none, scale}} and A/triage/sheet_XX.jpg,
       A/triage/index.json [{sheet, ids}].
"""

import json
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import videometa  # noqa: E402


def fmt(t):
    m, s = divmod(int(t), 60)
    return f"{m // 60}:{m % 60:02d}:{s:02d}"


def main():
    A = Path(sys.argv[1])
    ccam = json.load(open(sys.argv[2]))
    arg = sys.argv

    def opt(k, d):
        return int(arg[arg.index(k) + 1]) if k in arg else d

    per, cols, tw = opt("--per", 30), opt("--cols", 5), opt("--tile", 384)
    shots = json.load(open(A / "shots.json"))
    orb = json.load(open(A / "camera_orb.json"))
    cl = json.load(open(A / "clusters.json"))
    cams = {}
    for s in shots:
        r = orb.get(str(s["id"]), {})
        c, src = r.get("cam"), "orb"
        if not c:
            c = ccam.get(str(cl.get(str(s["id"]))))
            src = "cluster" if c else "none"
        cams[str(s["id"])] = {
            "cam": c,
            "src": src,
            "scale": r.get("scale") if src == "orb" else None,
        }
    json.dump(cams, open(A / "cams.json", "w"), indent=0)

    out = A / "triage"
    out.mkdir(exist_ok=True)
    # tile size: long side = --tile, aspect ratio of the video (16:9 if nothing says otherwise)
    src_size = videometa.size_of(videometa.read_meta(A))
    if src_size is None:
        for s in shots:
            im = cv2.imread(str(A / "shotframes" / s["frames"]["b"]))
            if im is not None:
                src_size = (im.shape[1], im.shape[0])
                break
    tw, th = videometa.fit_long_side(*(src_size or (16, 9)), tw, floor=True)
    index = []
    for k in range(0, len(shots), per):
        chunk = shots[k : k + per]
        tiles = []
        for s in chunk:
            im = cv2.imread(str(A / "shotframes" / s["frames"]["b"]))
            im = np.zeros((th, tw, 3), np.uint8) if im is None else cv2.resize(im, (tw, th))
            bar = np.zeros((22, tw, 3), np.uint8)
            c = cams[str(s["id"])]["cam"] or "-"
            label = f"#{s['id']} {fmt(s['start'])} {s['dur']:.1f}s {c}"
            cv2.putText(bar, label, (4, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)
            tiles.append(np.vstack([bar, im]))
        while len(tiles) % cols:
            tiles.append(np.zeros_like(tiles[0]))
        rows = [np.hstack(tiles[i : i + cols]) for i in range(0, len(tiles), cols)]
        name = f"sheet_{k // per:02d}.jpg"
        cv2.imwrite(str(out / name), np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 85])
        index.append({"sheet": str((out / name).resolve()), "ids": [s["id"] for s in chunk]})
    json.dump(index, open(out / "index.json", "w"), indent=0)
    n = sum(1 for v in cams.values() if v["cam"])
    print("shots", len(shots), "with camera", n, "sheets", len(index))


if __name__ == "__main__":
    main()
