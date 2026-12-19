# -*- coding: utf-8 -*-
"""Which physical camera shot this? ORB background matching against reference frames, CPU only.

Studio cameras are locked off (some zoom). A shot from the same camera maps onto that camera's
reference frame with a similarity transform (scale + shift) and many RANSAC inliers; another
camera gives single-digit inliers. Zoom shows up as the fitted scale, so an over-the-shoulder
framing of the front camera is "same camera, wider" rather than a different camera.

Usage: python -I camera_orb.py <A> <refs.json> <out.json> [--workers 8]
refs.json: {"G_FRONT": [shot ids], "G_34": [...], ...}  (2-4 clean shots per camera, several zooms);
  an entry may also be an image path (e.g. a reference frame from another episode of the same set).
Writes out.json: {shot_id: {cam, inl, second, inl2, scale, frames: [[cam, inl, scale], ...]}}
  cam = best camera if its inliers >= MIN_INL and >= RATIO x the runner-up, else null.
"""

import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np

# WIDTH = long side the frame is scaled to before ORB (the width for a landscape video)
MIN_INL, RATIO, WIDTH = 20, 1.8, 960
_REFS = None


def feat(path):
    im = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if im is None:
        return None, None
    h, w = im.shape[:2]
    if w >= h:
        im = cv2.resize(im, (WIDTH, int(WIDTH * h / w)))
    else:  # portrait: keep the same pixel scale, long side = WIDTH
        im = cv2.resize(im, (int(WIDTH * w / h), WIDTH))
    return cv2.ORB_create(3000).detectAndCompute(im, None)


def match(fa, fb):
    (ka, da), (kb, db) = fa, fb
    if da is None or db is None or len(ka) < 10 or len(kb) < 10:
        return 0, None
    pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(da, db, k=2)
    m = [p[0] for p in pairs if len(p) == 2 and p[0].distance < 0.8 * p[1].distance]
    if len(m) < 8:
        return 0, None
    pa = np.float32([ka[x.queryIdx].pt for x in m])
    pb = np.float32([kb[x.trainIdx].pt for x in m])
    M, inl = cv2.estimateAffinePartial2D(pa, pb, method=cv2.RANSAC, ransacReprojThreshold=3.0)
    if M is None or inl is None:
        return 0, None
    return int(inl.sum()), float(np.hypot(M[0, 0], M[1, 0]))


def _init(refs):
    global _REFS
    _REFS = [(cam, (kp_from(k), d)) for cam, (k, d) in refs]


def kp_from(pts):
    return [cv2.KeyPoint(float(x), float(y), float(s)) for x, y, s in pts]


def classify(job):
    sid, paths = job
    frames = []
    for p in paths:
        f = feat(p)
        best = {}
        for cam, rf in _REFS:
            n, sc = match(f, rf)
            if n > best.get(cam, (0, None))[0]:
                best[cam] = (n, sc)
        if best:
            cam = max(best, key=lambda c: best[c][0])
            frames.append([cam, best[cam][0], best[cam][1], best])
    tot = {}
    for fr in frames:
        for cam, (n, _) in fr[3].items():
            tot[cam] = tot.get(cam, 0) + n
    if not tot:
        return sid, {"cam": None, "inl": 0, "frames": []}
    order = sorted(tot, key=lambda c: -tot[c])
    k = max(1, len(frames))
    inl, inl2 = tot[order[0]] / k, (tot[order[1]] / k if len(order) > 1 else 0.0)
    scales = [fr[3][order[0]][1] for fr in frames if fr[3].get(order[0], (0, None))[1]]
    ok = inl >= MIN_INL and inl >= RATIO * max(inl2, 1.0)
    return sid, {
        "cam": order[0] if ok else None,
        "inl": round(inl, 1),
        "second": order[1] if len(order) > 1 else None,
        "inl2": round(inl2, 1),
        "scale": round(float(np.median(scales)), 3) if scales else None,
        "frames": [[fr[0], fr[1], round(fr[2], 3) if fr[2] else None] for fr in frames],
    }


def main():
    A, refs_p, out = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
    workers = int(sys.argv[sys.argv.index("--workers") + 1]) if "--workers" in sys.argv else 8
    shots = json.load(open(A / "shots.json"))
    byid = {s["id"]: s for s in shots}
    refs = []
    for cam, ids in json.load(open(refs_p)).items():
        for i in ids:
            src = A / "shotframes" / byid[int(i)]["frames"]["b"] if str(i).isdigit() else Path(i)
            k, d = feat(src)
            refs.append((cam, ([(p.pt[0], p.pt[1], p.size) for p in k], d)))
    jobs = []
    for s in shots:
        fr = s["frames"]
        paths = [A / "shotframes" / fr[x] for x in ("a", "b", "c") if fr.get(x)]
        jobs.append((s["id"], paths))
    res = {}
    with ProcessPoolExecutor(workers, initializer=_init, initargs=(refs,)) as ex:
        for sid, r in ex.map(classify, jobs, chunksize=8):
            res[str(sid)] = r
    json.dump(res, open(out, "w"), indent=0)
    n = sum(1 for r in res.values() if r["cam"])
    print("shots", len(res), "labelled", n)


if __name__ == "__main__":
    main()
