# -*- coding: utf-8 -*-
"""Animation grammar from the frame-level review (micro_brief.md output): how graphics enter, how
many frames it takes, and how far ahead of the spoken word.

Usage: python -I micro_summary.py <A> <review_dir> <out.json> [--fps N]
Reads review_dir/micro_out*.yaml (reviewer records) + review_dir/micro_batch*.json (event times)
and A/shots_annotated.json (layout per shot). Writes numbers only (no on-screen text).
lead_s = event start (first changed frame) - trigger_s (start of the spoken trigger word);
negative = the graphic is ahead of the word.
frames_p25_p50_p75 counts the video's own frames; seconds_p25_p50_p75 next to it is the same
thing in seconds (frames / fps), which is what to compare across videos of different frame
rates. fps: A/video_meta.json, else the fps in A/cuts.json, else --fps, else 24.0 with a
warning; it is written to the output as fps / fps_source.
"""

import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import videometa  # noqa: E402

DROP = {"person_only", "noise"}


def q(a):
    a = [x for x in a if x is not None]
    return [round(float(x), 2) for x in np.percentile(a, [25, 50, 75])] if a else None


def q_seconds(frames, fps):
    """[p25, p50, p75] of frame counts, in seconds at `fps` (3 decimals); None for no data."""
    a = [x for x in frames if x is not None]
    return [round(float(x) / fps, 3) for x in np.percentile(a, [25, 50, 75])] if a else None


def main():
    cli_fps = None
    if "--fps" in sys.argv:
        i = sys.argv.index("--fps")
        cli_fps = float(sys.argv[i + 1])
        del sys.argv[i : i + 2]
    A, rev, out = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
    meta, src = videometa.load_meta(analysis_dir=A)
    cuts_fps = json.load(open(A / "cuts.json"))["fps"] if (A / "cuts.json").exists() else None
    rate = videometa.resolve_rate(meta, src, cuts_fps=cuts_fps, cli_fps=cli_fps)
    shots = {s["id"]: s for s in json.load(open(A / "shots_annotated.json", encoding="utf-8"))}
    ev = {}
    for p in sorted(rev.glob("micro_batch*.json")):
        for e in json.load(open(p, encoding="utf-8")):
            ev[(e["shot"], e["k"])] = e
    recs = []
    for p in sorted(rev.glob("micro_out*.yaml")):
        recs += yaml.safe_load(open(p, encoding="utf-8")) or []
    res = {"n_records": len(recs), "change_counts": dict(Counter(r.get("change") for r in recs))}
    real = [r for r in recs if r.get("change") not in DROP]
    res["n_real"] = len(real)
    res["false_positive_share"] = round(1 - len(real) / max(1, len(recs)), 3)

    def lead(r):
        e = ev.get((r["shot"], r["k"]))
        if not e or r.get("trigger_s") is None:
            return None
        try:
            return float(e["t0"]) - float(r["trigger_s"])
        except (TypeError, ValueError):
            return None

    by = {}
    for r in real:
        key = f"{r.get('change')}|{r.get('animation')}"
        by.setdefault(key, []).append(r)
    rows = {}
    for key, rs in sorted(by.items(), key=lambda x: -len(x[1])):
        fr = [r.get("frames") for r in rs if isinstance(r.get("frames"), int)]
        rows[key] = {
            "n": len(rs),
            "frames_p25_p50_p75": q(fr),
            "seconds_p25_p50_p75": q_seconds(fr, rate.fps),
            "easing": dict(Counter(r.get("easing") for r in rs).most_common()),
            "motion_blur_share": round(float(np.mean([bool(r.get("motion_blur")) for r in rs])), 2),
            "direction": dict(Counter(r.get("direction") for r in rs if r.get("direction"))),
            "lead_s_p25_p50_p75": q([lead(r) for r in rs]),
            "layouts": dict(
                Counter(shots.get(r["shot"], {}).get("layout") for r in rs).most_common()
            ),
        }
    res["by_change_animation"] = rows
    lc = {}
    for r in real:
        lc.setdefault(r.get("change"), []).append(lead(r))
    res["lead_s_by_change"] = {
        k: {"n": sum(x is not None for x in v), "p25_p50_p75": q(v)} for k, v in lc.items()
    }
    ll = {}
    for r in real:
        ll.setdefault(shots.get(r["shot"], {}).get("layout"), []).append(lead(r))
    res["lead_s_by_layout"] = {
        k: {"n": sum(x is not None for x in v), "p25_p50_p75": q(v)} for k, v in ll.items()
    }
    res["fps"] = rate.fps  # the frame rate the frame counts above are in
    res["fps_source"] = rate.source
    json.dump(res, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(
        json.dumps(
            {k: v for k, v in res.items() if k != "by_change_animation"},
            ensure_ascii=False,
            indent=1,
        )
    )
    for k, v in list(rows.items())[:24]:
        fr, ld = v["frames_p25_p50_p75"], v["lead_s_p25_p50_p75"]
        print(f"{k:34s} n={v['n']:3d} frames {fr} = {v['seconds_p25_p50_p75']} s lead {ld}")
        print(f"{'':34s} easing {v['easing']} blur {v['motion_blur_share']}")


if __name__ == "__main__":
    main()
