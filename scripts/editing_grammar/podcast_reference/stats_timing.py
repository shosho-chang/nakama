# -*- coding: utf-8 -*-
# ruff: noqa: E501
"""Label-free timing statistics: ASL by segment/chapter, cuts vs speaker turns, cuts vs word/sentence boundaries.

Usage: python -I stats_timing.py <episode_dir> <out.json>
episode_dir contains meta.json and analysis/{shots,words,sentences}.json
"""

import json
import sys
from pathlib import Path

import numpy as np

SEGMENTS = [  # (name, start, end) — DOAC Nate Soares episode layout (chapters "Intro" / "Ads")
    ("cold_open", 0.0, 106.0),
    ("host_ask", 106.0, 131.0),
]


def pct(a, q):
    a = np.asarray(a, float)
    return [round(float(x), 2) for x in np.percentile(a, q)] if len(a) else None


def summ(durs):
    d = np.asarray(durs, float)
    if not len(d):
        return None
    return {
        "n": int(len(d)),
        "total_s": round(float(d.sum()), 1),
        "asl": round(float(d.mean()), 2),
        "median": round(float(np.median(d)), 2),
        "p10_p25_p75_p90": pct(d, [10, 25, 75, 90]),
        "max": round(float(d.max()), 1),
        "cuts_per_min": round(len(d) / d.sum() * 60, 2),
    }


def main():
    ep = Path(sys.argv[1])
    a = ep / "analysis"
    meta = json.load(open(ep / "meta.json", encoding="utf-8"))
    shots = json.load(open(a / "shots.json"))
    words = json.load(open(a / "words.json", encoding="utf-8"))
    sents = json.load(open(a / "sentences.json", encoding="utf-8"))
    chapters = meta["chapters"]
    segp = a / "segments.json"  # per-episode boundaries; defaults = Nate Soares episode
    segments = SEGMENTS
    if segp.exists():
        sj = json.load(open(segp))
        segments = [
            ("cold_open", 0.0, sj["cold_open_end"]),
            ("host_ask", sj["cold_open_end"], sj["host_ask_end"]),
        ]
    ads = [
        (c["start_time"], c["end_time"]) for c in chapters if c["title"].strip().lower() == "ads"
    ]

    def segment_of(t):
        for n, s, e in segments:
            if s <= t < e:
                return n
        for s, e in ads:
            if s <= t < e:
                return "ads"
        return "main"

    def chapter_of(t):
        for i, c in enumerate(chapters):
            if c["start_time"] <= t < c["end_time"]:
                return i
        return len(chapters) - 1

    def mid(s):
        return (s["start"] + s["end"]) / 2

    out = {"episode": meta["id"], "duration": meta["duration"], "n_shots": len(shots)}
    out["overall"] = summ([s["dur"] for s in shots])
    seg = {}
    for s in shots:
        seg.setdefault(segment_of(mid(s)), []).append(s["dur"])
    out["by_segment"] = {k: summ(v) for k, v in seg.items()}
    ch = {}
    for s in shots:
        ch.setdefault(chapter_of(mid(s)), []).append(s["dur"])
    out["by_chapter"] = [
        {
            "i": i,
            "title": chapters[i]["title"],
            "start": chapters[i]["start_time"],
            **(summ(ch.get(i, [])) or {}),
        }
        for i in range(len(chapters))
    ]
    # histogram of main-body shot lengths
    main_d = np.array(seg.get("main", []))
    edges = [0, 1, 2, 3, 4, 5, 6, 8, 10, 15, 20, 30, 45, 60, 1e9]
    h, _ = np.histogram(main_d, edges)
    out["main_hist"] = [
        {
            "lo": edges[i],
            "hi": edges[i + 1],
            "n": int(h[i]),
            "time_share": round(
                float(main_d[(main_d >= edges[i]) & (main_d < edges[i + 1])].sum() / main_d.sum()),
                3,
            ),
        }
        for i in range(len(h))
    ]

    # ---- speaker turns (main + cold open, excluding ads)
    turns = []
    for w in words:
        if turns and turns[-1]["spk"] == w["spk"] and w["s"] - turns[-1]["e"] < 2.5:
            turns[-1]["e"] = w["e"]
            turns[-1]["nw"] += 1
        else:
            turns.append({"spk": w["spk"], "s": w["s"], "e": w["e"], "nw": 1})
    for t in turns:
        t["dur"] = t["e"] - t["s"]
        t["kind"] = "interjection" if (t["nw"] <= 3 or t["dur"] < 1.2) else "turn"
    cut_t = np.array([s["start"] for s in shots[1:]])
    main_turns = [t for t in turns if segment_of(t["s"]) == "main"]
    out["turns"] = {
        "n_turns": sum(t["kind"] == "turn" for t in main_turns),
        "n_interjections": sum(t["kind"] == "interjection" for t in main_turns),
        "turn_dur_by_spk": {
            str(k): summ([t["dur"] for t in main_turns if t["kind"] == "turn" and t["spk"] == k])
            for k in (0, 1)
        },
    }

    # speaker-change boundaries between real turns (skip interjections): time = start of new turn
    real = [t for t in main_turns if t["kind"] == "turn"]
    bounds = []
    for p, n in zip(real, real[1:]):
        if p["spk"] != n["spk"]:
            bounds.append(
                {"t": n["s"], "gap": round(n["s"] - p["e"], 2), "to": n["spk"], "prev_end": p["e"]}
            )
    offs = []
    for b in bounds:
        # nearest cut within [-3, +6] s of the new speaker's first word
        d = cut_t - b["t"]
        m = (d > -3) & (d < 6)
        b["cut_offset"] = round(float(d[m][np.argmin(np.abs(d[m]))]), 2) if m.any() else None
        offs.append(b["cut_offset"])
    o = np.array([x for x in offs if x is not None])
    out["speaker_change_vs_cut"] = {
        "n_boundaries": len(bounds),
        "with_cut_within_-3..+6s": int(len(o)),
        "share_with_cut": round(len(o) / max(1, len(bounds)), 3),
        "offset_percentiles_p10_p25_p50_p75_p90": pct(o, [10, 25, 50, 75, 90]),
        "share_cut_before_new_speaker(<-0.1s)": round(float((o < -0.1).mean()), 3)
        if len(o)
        else None,
        "share_cut_at_onset(|d|<=0.25s)": round(float((np.abs(o) <= 0.25).mean()), 3)
        if len(o)
        else None,
        "share_cut_after(>0.25s)": round(float((o > 0.25).mean()), 3) if len(o) else None,
        "by_target_speaker": {
            str(k): pct(
                [b["cut_offset"] for b in bounds if b["to"] == k and b["cut_offset"] is not None],
                [25, 50, 75],
            )
            for k in (0, 1)
        },
    }
    out["speaker_change_bounds"] = bounds

    # ---- cuts classified by speech context (main body only)
    w_s = np.array([w["s"] for w in words])
    w_e = np.array([w["e"] for w in words])
    sent_e = np.array([s["e"] for s in sents])
    sent_s = np.array([s["s"] for s in sents])
    b_times = np.array([b["t"] for b in bounds])
    cls = []
    for s in shots[1:]:
        t = s["start"]
        if segment_of(t) != "main":
            continue
        i = np.searchsorted(w_s, t) - 1
        in_word = i >= 0 and w_s[i] < t < w_e[i] - 0.02
        near_sent_end = bool(np.any(np.abs(sent_e - t) <= 0.35)) or bool(
            np.any(np.abs(sent_s - t) <= 0.25)
        )
        near_turn = bool(len(b_times) and np.any((b_times - t > -1.0) & (b_times - t < 1.5)))
        # silence gap at cut
        prev_e = w_e[i] if i >= 0 else 0
        nxt = i + 1
        next_s = w_s[nxt] if nxt < len(w_s) else t + 10
        in_gap = (not in_word) and (next_s - prev_e) >= 0.15
        spk_prev = words[i]["spk"] if i >= 0 else None
        cls.append(
            {
                "t": round(t, 2),
                "shot": s["id"],
                "in_word": bool(in_word),
                "in_pause": bool(in_gap),
                "near_sentence_boundary": near_sent_end,
                "near_speaker_change": near_turn,
                "spk_at_cut": spk_prev,
            }
        )
    n = len(cls)
    out["main_cut_context"] = {
        "n_cuts": n,
        "share_near_speaker_change": round(sum(c["near_speaker_change"] for c in cls) / n, 3),
        "share_mid_turn": round(sum(not c["near_speaker_change"] for c in cls) / n, 3),
        "share_in_word": round(sum(c["in_word"] for c in cls) / n, 3),
        "share_in_pause>=0.15s": round(sum(c["in_pause"] for c in cls) / n, 3),
        "share_near_sentence_boundary": round(sum(c["near_sentence_boundary"] for c in cls) / n, 3),
        "mid_turn_cuts_near_sentence_boundary": round(
            sum(c["near_sentence_boundary"] for c in cls if not c["near_speaker_change"])
            / max(1, sum(not c["near_speaker_change"] for c in cls)),
            3,
        ),
    }
    out["main_cuts"] = cls

    # ---- long turns: how often does the picture change during a long monologue?
    lt = []
    for t in real:
        if t["dur"] < 20 or segment_of(t["s"]) != "main":
            continue
        k = int(((cut_t > t["s"] + 0.5) & (cut_t < t["e"] - 0.5)).sum())
        lt.append(
            {
                "spk": t["spk"],
                "s": round(t["s"], 1),
                "dur": round(t["dur"], 1),
                "cuts_inside": k,
                "sec_per_cut": round(t["dur"] / (k + 1), 1),
            }
        )
    out["long_turns_>=20s"] = {
        "n": len(lt),
        "sec_per_shot_p25_p50_p75": pct([x["sec_per_cut"] for x in lt], [25, 50, 75]),
        "by_spk": {
            str(k): pct([x["sec_per_cut"] for x in lt if x["spk"] == k], [25, 50, 75])
            for k in (0, 1)
        },
        "items": lt,
    }
    json.dump(out, open(sys.argv[2], "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    slim = {
        k: v
        for k, v in out.items()
        if k not in ("speaker_change_bounds", "main_cuts", "by_chapter", "main_hist")
    }
    slim["long_turns_>=20s"] = {k: v for k, v in out["long_turns_>=20s"].items() if k != "items"}
    print(json.dumps(slim, ensure_ascii=False, indent=1))
    print("main_hist", [(x["lo"], x["n"], x["time_share"]) for x in out["main_hist"]])
    for c in out["by_chapter"]:
        print(
            f"{c['i']:2d} {c['start']:6.0f} asl={c.get('asl')} med={c.get('median')} n={c.get('n')} {c['title'][:50]}"
        )


if __name__ == "__main__":
    main()
