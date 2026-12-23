# -*- coding: utf-8 -*-
"""Cluster sliding-window speaker embeddings and assign a speaker to every ASR word.

Usage: python -I assign_speakers.py <analysis_dir> [--k 4]
Reads asr_aligned.json, spk_emb.npy, spk_emb_times.npy
Writes words.json [{w,s,e,spk,conf}], sentences.json [{id,s,e,spk,text,words:[i0,i1]}],
       spk_clusters.json (cluster stats)
"""

import json
import re
import sys
from pathlib import Path

import numpy as np
from sklearn.cluster import KMeans


def main():
    d = Path(sys.argv[1])
    k = int(sys.argv[sys.argv.index("--k") + 1]) if "--k" in sys.argv else 4
    asr = json.load(open(d / "asr_aligned.json", encoding="utf-8"))
    E = np.load(d / "spk_emb.npy")
    T = np.load(d / "spk_emb_times.npy")
    ok = np.isfinite(E).all(1)
    E = E / (np.linalg.norm(E, axis=1, keepdims=True) + 1e-9)

    words = []
    for si, seg in enumerate(asr["segments"]):
        for w in seg.get("words", []):
            if "start" not in w:
                continue
            words.append({"w": w["word"], "s": float(w["start"]), "e": float(w["end"]), "seg": si})
    # speech mask: windows whose centre lies inside a word span (+-0.15s)
    speech = np.zeros(len(T), bool)
    for w in words:
        a, b = np.searchsorted(T, [w["s"] - 0.15, w["e"] + 0.15])
        speech[a:b] = True
    m = speech & ok
    km = KMeans(n_clusters=k, n_init=10, random_state=0).fit(E[m])
    lab = np.full(len(T), -1)
    lab[m] = km.labels_
    C = km.cluster_centers_ / np.linalg.norm(km.cluster_centers_, axis=1, keepdims=True)
    counts = np.bincount(km.labels_, minlength=k) * 0.25
    order = np.argsort(-counts)
    main2 = order[:2]
    # map every window to the nearer of the two dominant centroids; keep similarity
    sims = E @ C[main2].T  # (T,2)
    win_spk = np.where(sims[:, 0] >= sims[:, 1], 0, 1)
    win_margin = np.abs(sims[:, 0] - sims[:, 1])
    win_best = sims.max(1)
    stats = {
        "cluster_seconds": {int(c): float(counts[c]) for c in range(k)},
        "main2": [int(x) for x in main2],
        "centroid_sim_main2": float(C[main2[0]] @ C[main2[1]]),
    }

    for w in words:
        a, b = np.searchsorted(T, [w["s"] - 0.1, w["e"] + 0.1])
        if b <= a:
            c = int(np.clip(np.searchsorted(T, (w["s"] + w["e"]) / 2), 0, len(T) - 1))
            a, b = c, c + 1
        wts = win_margin[a:b] + 1e-3
        v = np.bincount(win_spk[a:b], weights=wts, minlength=2)
        w["spk"] = int(np.argmax(v))
        w["conf"] = round(float(v.max() / v.sum()), 3)
        w["best_sim"] = round(float(win_best[a:b].mean()), 3)

    # smoothing: flip isolated short runs (<=2 words) inside a segment
    for _ in range(2):
        i = 0
        while i < len(words):
            j = i
            while j + 1 < len(words) and words[j + 1]["spk"] == words[i]["spk"]:
                j += 1
            run = j - i + 1
            prev_spk = words[i - 1]["spk"] if i > 0 else None
            next_spk = words[j + 1]["spk"] if j + 1 < len(words) else None
            same_seg = (i > 0 and words[i - 1]["seg"] == words[i]["seg"]) and (
                j + 1 < len(words) and words[j + 1]["seg"] == words[j]["seg"]
            )
            if run <= 2 and prev_spk is not None and prev_spk == next_spk and same_seg:
                for t in range(i, j + 1):
                    words[t]["spk"] = prev_spk
            i = j + 1

    # segment-level repair: a <=2-word / <0.8s fragment at a segment edge that disagrees with
    # the segment's duration-weighted window vote is absorbed into the segment majority
    from collections import defaultdict

    seg_words = defaultdict(list)
    for t, w in enumerate(words):
        seg_words[w["seg"]].append(t)
    for si, idxs in seg_words.items():
        a, b = np.searchsorted(T, [words[idxs[0]]["s"], words[idxs[-1]]["e"]])
        if b <= a:
            continue
        seg_v = np.bincount(win_spk[a:b], weights=win_margin[a:b] + 1e-3, minlength=2)
        seg_spk = int(np.argmax(seg_v))
        runs = []
        for t in idxs:
            if runs and words[t]["spk"] == runs[-1][0]:
                runs[-1][1].append(t)
            else:
                runs.append([words[t]["spk"], [t]])
        if len(runs) < 2:
            continue
        for spk, ts in runs:
            dur = words[ts[-1]]["e"] - words[ts[0]]["s"]
            if spk != seg_spk and (len(ts) <= 2 or dur < 0.8):
                for t in ts:
                    words[t]["spk"] = seg_spk
                    words[t]["repaired"] = True

    # sentences: split ASR segments at speaker changes and at sentence punctuation
    sents = []
    cur = []

    def flush():
        if cur:
            spk = np.bincount([words[t]["spk"] for t in cur], minlength=2).argmax()
            text = "".join(
                words[t]["w"] if t == cur[0] else " " + words[t]["w"] for t in cur
            ).strip()
            sents.append(
                {
                    "id": len(sents) + 1,
                    "s": round(words[cur[0]]["s"], 2),
                    "e": round(words[cur[-1]]["e"], 2),
                    "spk": int(spk),
                    "text": text,
                    "w0": cur[0],
                    "w1": cur[-1],
                }
            )
            cur.clear()

    for t, w in enumerate(words):
        if cur and (w["spk"] != words[cur[-1]]["spk"] or w["seg"] != words[cur[-1]]["seg"]):
            flush()
        cur.append(t)
        if re.search(r"[.?!]$", w["w"]) and len(cur) >= 3:
            flush()
    flush()
    tot = np.bincount([w["spk"] for w in words], minlength=2)
    stats["words_per_spk"] = tot.tolist()
    stats["low_conf_words"] = int(sum(1 for w in words if w["conf"] < 0.7))
    json.dump(words, open(d / "words.json", "w", encoding="utf-8"), ensure_ascii=False)
    json.dump(sents, open(d / "sentences.json", "w", encoding="utf-8"), ensure_ascii=False)
    json.dump(stats, open(d / "spk_clusters.json", "w"), indent=1)
    print(json.dumps(stats, indent=1))
    print("sentences", len(sents))


if __name__ == "__main__":
    main()
