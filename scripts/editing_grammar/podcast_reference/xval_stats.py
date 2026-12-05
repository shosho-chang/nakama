# -*- coding: utf-8 -*-
# ruff: noqa: E501
"""Cross-episode rhythm stats using only cuts + YouTube json3 auto-caption word onsets (no diarization).

Usage: python -I xval_stats.py <episode_dir> [<episode_dir> ...]
episode_dir: video.en.json3, video.info.json|meta.json, analysis/shots.json
Prints a JSON line per episode; writes analysis/xval_stats.json
"""

import json
import sys
from pathlib import Path

import numpy as np


def summ(d):
    d = np.asarray(d, float)
    if not len(d):
        return None
    return {
        "n": int(len(d)),
        "sec": round(float(d.sum()), 1),
        "asl": round(float(d.mean()), 2),
        "median": round(float(np.median(d)), 2),
        "p10_p90": [round(float(x), 2) for x in np.percentile(d, [10, 90])],
        "max": round(float(d.max()), 1),
        "cuts_per_min": round(len(d) / d.sum() * 60, 2),
    }


def onsets(j3):
    j = json.load(open(j3, encoding="utf-8"))
    out = []
    for e in j["events"]:
        if "segs" not in e:
            continue
        t0 = e.get("tStartMs", 0)
        for s in e["segs"]:
            w = (s.get("utf8") or "").strip()
            if not w:
                continue
            out.append((t0 + s.get("tOffsetMs", 0)) / 1000.0)
    return np.array(sorted(out))


def pause_metric(cuts, on, gap_thr=0.6):
    """share of cuts that fall in an inter-onset gap >= gap_thr (i.e. not inside running speech)."""
    res = []
    for t in cuts:
        i = np.searchsorted(on, t)
        if i == 0 or i >= len(on):
            continue
        res.append((on[i] - on[i - 1]) >= gap_thr)
    return float(np.mean(res)) if res else None


def main():
    rng = np.random.default_rng(0)
    for ep in map(Path, sys.argv[1:]):
        info = json.load(
            open(
                ep / ("video.info.json" if (ep / "video.info.json").exists() else "meta.json"),
                encoding="utf-8",
            )
        )
        shots = json.load(open(ep / "analysis" / "shots.json"))
        ch = info.get("chapters") or []
        intro_end = next(
            (c["end_time"] for c in ch if c["title"].strip().lower() in ("intro", "introduction")),
            None,
        )
        ads = [
            (c["start_time"], c["end_time"])
            for c in ch
            if c["title"].strip().lower() in ("ads", "ad break", "ad")
        ]

        def seg(t):
            if intro_end and t < intro_end:
                return "intro"
            if any(a <= t < b for a, b in ads):
                return "ads"
            return "main"

        groups = {}
        for s in shots:
            groups.setdefault(seg((s["start"] + s["end"]) / 2), []).append(s["dur"])
        on = onsets(ep / "video.en.json3")
        main_cuts = [s["start"] for s in shots[1:] if seg(s["start"]) == "main"]
        lo = intro_end or 0
        hi = shots[-1]["end"] - 60
        rnd = [t for t in rng.uniform(lo, hi, 20000) if seg(t) == "main"]
        out = {
            "id": info.get("id"),
            "title": info.get("title"),
            "duration": info.get("duration"),
            "upload_date": info.get("upload_date"),
            "chapters": len(ch),
            "intro_end": intro_end,
            "ads": ads,
            "overall": summ([s["dur"] for s in shots]),
            "by_segment": {k: summ(v) for k, v in groups.items()},
            "main_cut_in_gap>=0.6s": round(pause_metric(main_cuts, on), 3),
            "random_in_gap>=0.6s": round(pause_metric(rnd, on), 3),
        }
        json.dump(
            out,
            open(ep / "analysis" / "xval_stats.json", "w", encoding="utf-8"),
            ensure_ascii=False,
            indent=1,
        )
        print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
