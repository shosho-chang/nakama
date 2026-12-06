# -*- coding: utf-8 -*-
"""CLIP embeddings for shot keyframes + KMeans clustering + per-cluster contact sheets.

Usage: python -I cluster_shots.py <analysis_dir> <sheet_dir> [--k 28] [--device cpu|cuda]
Writes analysis_dir/clip_b.npy (n_shots,768) aligned with shots.json order,
       analysis_dir/clusters.json {shot_id: cluster}, sheets <sheet_dir>/cl{XX}.jpg
"""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import torch
from PIL import Image
from sklearn.cluster import KMeans
from transformers import CLIPModel

MEAN = torch.tensor([0.48145466, 0.4578275, 0.40821073]).view(3, 1, 1)
STD = torch.tensor([0.26862954, 0.26130258, 0.27577711]).view(3, 1, 1)


def prep(im):
    w, h = im.size
    s = 224 / min(w, h)
    im = im.resize((round(w * s), round(h * s)), Image.BICUBIC)
    w, h = im.size
    left, top = (w - 224) // 2, (h - 224) // 2
    im = im.crop((left, top, left + 224, top + 224))
    x = torch.from_numpy(np.asarray(im, dtype=np.float32) / 255.0).permute(2, 0, 1)
    return (x - MEAN) / STD


def embed(paths, model, proc, dev):
    out = []
    for i in range(0, len(paths), 64):
        ims = [prep(Image.open(p).convert("RGB")) for p in paths[i : i + 64]]
        x = torch.stack(ims).to(dev)
        with torch.no_grad():
            e = model.get_image_features(pixel_values=x)
        e = torch.nn.functional.normalize(e, dim=-1)
        out.append(e.cpu().numpy())
    return np.concatenate(out)


def main():
    d, sheets = Path(sys.argv[1]), Path(sys.argv[2])
    k = int(sys.argv[sys.argv.index("--k") + 1]) if "--k" in sys.argv else 28
    sheets.mkdir(parents=True, exist_ok=True)
    shots = json.load(open(d / "shots.json"))
    dev = sys.argv[sys.argv.index("--device") + 1] if "--device" in sys.argv else "cpu"
    model = (
        CLIPModel.from_pretrained("openai/clip-vit-large-patch14", local_files_only=True)
        .to(dev)
        .eval()
    )
    proc = None
    emb_path = d / "clip_b.npy"
    if emb_path.exists():
        E = np.load(emb_path)
    else:
        E = embed([d / "shotframes" / s["frames"]["b"] for s in shots], model, proc, dev)
        np.save(emb_path, E)
    km = KMeans(n_clusters=k, n_init=10, random_state=0).fit(E)
    lab = km.labels_
    sim = (
        E
        * km.cluster_centers_[lab]
        / np.linalg.norm(km.cluster_centers_[lab], axis=1, keepdims=True)
    ).sum(1)
    json.dump({str(s["id"]): int(c) for s, c in zip(shots, lab)}, open(d / "clusters.json", "w"))
    json.dump(
        {str(s["id"]): round(float(x), 4) for s, x in zip(shots, sim)},
        open(d / "cluster_sim.json", "w"),
    )
    here = Path(__file__).parent
    for c in range(k):
        idx = np.where(lab == c)[0]
        tot = sum(shots[i]["dur"] for i in idx)
        # spread samples: sort by similarity, take evenly incl. least similar
        order = idx[np.argsort(-sim[idx])]
        pick = (
            order[np.linspace(0, len(order) - 1, min(24, len(order))).astype(int)]
            if len(order)
            else []
        )
        args = [
            str(d / "shotframes" / shots[i]["frames"]["b"])
            + f"::#{shots[i]['id']} {shots[i]['start']:.0f}s {shots[i]['dur']:.1f}s sim{sim[i]:.2f}"
            for i in pick
        ]
        subprocess.run(
            [
                sys.executable,
                "-I",
                str(here / "contact.py"),
                str(sheets / f"cl{c:02d}.jpg"),
                "6",
                "240",
                *args,
            ],
            check=True,
            capture_output=True,
        )
        print(f"cl{c:02d} n={len(idx)} dur={tot:.0f}s")


if __name__ == "__main__":
    main()
