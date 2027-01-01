# -*- coding: utf-8 -*-
"""Where does music / sound design happen? Summarise audio_scan.py output by episode segment.

Usage: python -I audio_summary.py <episode_dir> [--doac-nate-segments]
Reads A/audio/{audio_events.json, env.npz}, A/segments.json (required; the flag uses the main
sample's 106.0 / 131.0 when the file is missing), meta.json chapters (a chapter titled
      "Ads", in any case, is the ad segment: the same rule as stats_timing.py),
      A/shots_annotated.json (optional: rise of the non-vocal stem at graphic entrances).
Writes A/audio/audio_summary.json and prints it.

Speech leaks into the Demucs non-vocal stem at about -46 dB, so "loud" non-vocal events are those
reaching >= -38 dB; quieter onsets are mostly leakage (PANNs tags them Speech / Sigh).
"""

import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import episode_files  # noqa: E402

LOUD = -38.0


def main():
    nate_segments = episode_files.pop_flag(sys.argv, episode_files.SEGMENTS_FLAG)
    ep = Path(sys.argv[1]).resolve()
    A = ep / "analysis"
    seg = episode_files.load_segments(A, nate_segments)  # stops when there is no file
    au = A / "audio"
    a = json.load(open(au / "audio_events.json", encoding="utf-8"))
    E = np.load(au / "env.npz")
    er, hop = E["rest"], float(E["hop"])
    meta = json.load(open(ep / "meta.json", encoding="utf-8"))
    ads = [
        (c["start_time"], c["end_time"])
        for c in meta["chapters"]
        if c["title"].strip().lower() == "ads"  # any case, like stats_timing.py
    ]
    dur = float(meta["duration"])

    def segment(t):
        if t < seg["cold_open_end"]:
            return "cold_open"
        if t < seg["host_ask_end"] + 6:  # the intro sting sits right after the host's ask
            return "host_ask+intro"
        if any(s <= t < e for s, e in ads):
            return "ads"
        if t > dur - 60:
            return "last_60s"
        return "main"

    out = {"episode": ep.name, "segments": seg, "ads": ads}
    music = a["music"]
    bys = {}
    for m in music:
        k = segment((m["t0"] + m["t1"]) / 2)
        b = bys.setdefault(k, {"beds": 0, "sec": 0.0, "under_speech_db": [], "speech_db": []})
        b["beds"] += 1
        b["sec"] += m["dur"]
        if m["music_db_under_speech"] is not None:
            b["under_speech_db"].append(m["music_db_under_speech"])
            b["speech_db"].append(m["speech_db_median"])
    for b in bys.values():
        u, s = b.pop("under_speech_db"), b.pop("speech_db")
        b["sec"] = round(b["sec"], 1)
        if u:
            b["music_under_speech_db_median"] = round(float(np.median(u)), 1)
            b["speech_db_median"] = round(float(np.median(s)), 1)
            b["duck_db"] = round(float(np.median(s) - np.median(u)), 1)
    out["music_by_segment"] = bys
    out["music_beds"] = [[m["t0"], m["t1"], m["music_db_median"]] for m in music]
    loud = [x for x in a["sfx"] if x["level_db"] >= LOUD]
    out["loud_nonvocal_events_by_segment"] = dict(Counter(segment(x["t"]) for x in loud))
    out["loud_nonvocal_events"] = [
        {"t": x["t"], "seg": segment(x["t"]), "level_db": x["level_db"], "top": x["top"][:2]}
        for x in loud
    ]
    sa = A / "shots_annotated.json"
    if sa.exists():
        S = json.load(open(sa, encoding="utf-8"))
        rows = {}
        prev = None
        for s in S:
            t = s["start"]
            if segment(t) != "main":
                prev = s
                continue
            lay = s.get("layout") or "?"
            entrance = lay != "STUDIO_PLAIN" and (prev is None or prev.get("layout") != lay)
            key = (
                "plain_cut" if lay == "STUDIO_PLAIN" else ("graphic_entrance" if entrance else None)
            )
            prev = s
            if not key:
                continue
            i, j = int((t - 0.15) / hop), int((t + 0.6) / hop)
            base = np.percentile(er[max(0, i - 50) : i], 50) if i > 0 else er[0]
            rows.setdefault(key, []).append((float(er[i:j].max() - base), float(er[i:j].max())))
        out["nonvocal_rise_at_cuts"] = {
            k: {
                "n": len(v),
                "rise_db_median": round(float(np.median([x[0] for x in v])), 1),
                "share_loud": round(float(np.mean([x[1] >= LOUD for x in v])), 3),
            }
            for k, v in rows.items()
        }
    json.dump(
        out, open(au / "audio_summary.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1
    )
    show = {k: v for k, v in out.items() if k not in ("loud_nonvocal_events", "music_beds")}
    print(json.dumps(show, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
