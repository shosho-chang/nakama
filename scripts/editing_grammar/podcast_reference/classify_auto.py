# -*- coding: utf-8 -*-
"""Auto-label clean studio shots via CLIP prototypes; flag everything else for review.

Usage: python -I classify_auto.py <analysis_dir> <cluster_map.json>
cluster_map.json: {"cluster_id": "LABEL", ...} for CLEAN clusters only.
Writes analysis_dir/auto_labels.json  [{id, label|null, sim, sim_a, sim_c, sec_min_sim, review}]
       analysis_dir/clip_fps1.npy (per-second CLIP, cached)
"""

import json
import sys
from pathlib import Path

import numpy as np
import torch
from transformers import CLIPModel

sys.path.insert(0, str(Path(__file__).parent))
from cluster_shots import embed  # noqa: E402


def main():
    torch.set_num_threads(16)
    d = Path(sys.argv[1])
    cmap = {int(k): v for k, v in json.load(open(sys.argv[2])).items()}
    shots = json.load(open(d / "shots.json"))
    clusters = {int(k): v for k, v in json.load(open(d / "clusters.json")).items()}
    E = np.load(d / "clip_b.npy")
    model = (
        CLIPModel.from_pretrained("openai/clip-vit-large-patch14", local_files_only=True)
        .to("cpu")
        .eval()
    )

    # per-second embeddings
    fp = d / "clip_fps1.npy"
    if fp.exists():
        F = np.load(fp)
    else:
        paths = sorted((d / "fps1").glob("*.jpg"))
        F = embed(paths, model, None, "cpu")
        np.save(fp, F)
    # a/c frame embeddings
    ac_path = d / "clip_ac.npy"
    if ac_path.exists():
        AC = np.load(ac_path)
    else:
        paths = []
        for s in shots:
            fr = s["frames"]
            paths.append(d / "shotframes" / fr.get("a", fr["b"]))
            paths.append(d / "shotframes" / fr.get("c", fr["b"]))
        AC = embed(paths, model, None, "cpu").reshape(len(shots), 2, -1)
        np.save(ac_path, AC)

    # prototypes: per clean cluster, mean of its high-similarity members
    protos, plabels = [], []
    for c, lab in cmap.items():
        idx = [i for i, s in enumerate(shots) if clusters[s["id"]] == c]
        cen = E[idx].mean(0)
        cen /= np.linalg.norm(cen)
        sims = E[idx] @ cen
        keep = [i for i, x in zip(idx, sims) if x >= 0.95] or idx
        p = E[keep].mean(0)
        protos.append(p / np.linalg.norm(p))
        plabels.append(lab)
    P = np.stack(protos)

    out = []
    for i, s in enumerate(shots):
        sb = E[i] @ P.T
        j = int(np.argmax(sb))
        sa = float(AC[i, 0] @ P[j])
        sc = float(AC[i, 1] @ P[j])
        # fps1 frame k shows t~=k+0.5 (ffmpeg fps filter, measured at cuts);
        # keep only frames >= 0.25 s inside the shot
        secs = [
            t
            for t in range(int(np.ceil(s["start"] - 0.25)), int(np.floor(s["end"] - 0.75)) + 1)
            if 0 <= t < len(F)
        ]
        sec_sims = [float(F[t] @ P[j]) for t in secs]
        mn = min(sec_sims) if sec_sims else float(sb[j])
        clean = sb[j] >= 0.93 and sa >= 0.91 and sc >= 0.91 and mn >= 0.90
        out.append(
            {
                "id": s["id"],
                "label": plabels[j] if clean else None,
                "best": plabels[j],
                "sim": round(float(sb[j]), 3),
                "sim_a": round(sa, 3),
                "sim_c": round(sc, 3),
                "sec_min_sim": round(mn, 3),
                "review": not clean,
            }
        )
    json.dump(out, open(d / "auto_labels.json", "w"), indent=0)
    n_rev = sum(o["review"] for o in out)
    dur_rev = sum(s["dur"] for s, o in zip(shots, out) if o["review"])
    print(f"shots={len(out)} auto={len(out) - n_rev} review={n_rev} review_dur={dur_rev:.0f}s")
    from collections import Counter

    print(Counter(o["label"] for o in out if o["label"]))


if __name__ == "__main__":
    main()
