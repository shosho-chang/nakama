# -*- coding: utf-8 -*-
"""Per-shot framing scale vs. a camera reference frame, and in-shot zoom (a->c), via ORB+RANSAC.

Usage: python -I zoom_scale.py <analysis_dir> <labels.json> <out.json>
labels.json: {shot_id: camera_label}
"""

import json
import sys
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

orb = cv2.ORB_create(nfeatures=1500, fastThreshold=7)
bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)


def feats(path):
    img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    img = cv2.equalizeHist(img)
    return orb.detectAndCompute(img, None)


def scale_between(fa, fb):
    ka, da = fa
    kb, db = fb
    if da is None or db is None or len(ka) < 20 or len(kb) < 20:
        return None, 0
    m = bf.match(da, db)
    if len(m) < 20:
        return None, len(m)
    pa = np.float32([ka[x.queryIdx].pt for x in m])
    pb = np.float32([kb[x.trainIdx].pt for x in m])
    M, inl = cv2.estimateAffinePartial2D(pa, pb, method=cv2.RANSAC, ransacReprojThreshold=3.0)
    if M is None:
        return None, 0
    n = int(inl.sum())
    if n < 15:
        return None, n
    s = float(np.sqrt(M[0, 0] ** 2 + M[0, 1] ** 2))
    return s, n


def main():
    d = Path(sys.argv[1])
    labels = {int(k): v for k, v in json.load(open(sys.argv[2])).items()}
    shots = {s["id"]: s for s in json.load(open(d / "shots.json"))}
    sf = d / "shotframes"
    by = defaultdict(list)
    for i, lab in labels.items():
        by[lab].append(i)
    out = {}
    for lab, ids in by.items():
        # reference = the shot whose b-frame matches most others (sample 15 candidates)
        cands = sorted(ids, key=lambda i: -shots[i]["dur"])[:15]
        cf = {i: feats(sf / f"s{i:04d}_b.jpg") for i in cands}
        best, best_n = cands[0], -1
        for i in cands:
            tot = 0
            for j in cands:
                if i != j:
                    s, n = scale_between(cf[i], cf[j])
                    tot += n if s else 0
            if tot > best_n:
                best, best_n = i, tot
        ref = cf[best]
        for i in ids:
            fr = shots[i]["frames"]
            fb = feats(sf / fr["b"])
            s_ref, n_ref = scale_between(ref, fb)
            s_in = None
            if "a" in fr and "c" in fr:
                s_in, _ = scale_between(feats(sf / fr["a"]), feats(sf / fr["c"]))
            out[i] = {
                "label": lab,
                "ref": best,
                "scale_vs_ref": None if s_ref is None else round(s_ref, 3),
                "inliers": n_ref,
                "zoom_a_to_c": None if s_in is None else round(s_in, 3),
                "dur": shots[i]["dur"],
            }
    json.dump(out, open(sys.argv[3], "w"), indent=0)
    for lab, ids in by.items():
        sc = [out[i]["scale_vs_ref"] for i in ids if out[i]["scale_vs_ref"]]
        zc = [out[i]["zoom_a_to_c"] for i in ids if out[i]["zoom_a_to_c"]]
        sc_a = np.array(sc) if sc else np.array([np.nan])
        zc_a = np.array(zc) if zc else np.array([np.nan])
        p_sc = np.nanpercentile(sc_a, [10, 50, 90]).round(3)
        p_zc = np.nanpercentile(zc_a, [10, 50, 90]).round(3)
        n_push, n_pull = int((zc_a > 1.02).sum()), int((zc_a < 0.98).sum())
        print(
            f"{lab:12s} n={len(ids)} scale p10/50/90={p_sc} inshot zoom p10/50/90={p_zc} "
            f"push>1.02={n_push} pull<0.98={n_pull}"
        )


if __name__ == "__main__":
    main()
