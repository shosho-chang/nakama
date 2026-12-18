# -*- coding: utf-8 -*-
"""Side-by-side comparison of the deep-analysed episodes (stats_timing.json + stats_edit.json).

Usage: python -I xep_compare.py <out.json> <label>=<dir with stats_timing.json, stats_edit.json> ...
For every metric prints one row: value per episode, then min-max and the spread relative to the
median (used to call a rule a channel constant or episode-specific).
"""

import json
import sys
from pathlib import Path

import numpy as np

PHYS = {
    "OTS_TO_GUEST": "G_FRONT_MS",
    "OTS_TO_HOST": "H_FRONT_MS",
}


def g(d, *path):
    for p in path:
        if d is None:
            return None
        d = d.get(p) if isinstance(d, dict) else None
    return d


def metrics(t, e):
    m = {}
    m["cold_open_s"] = g(t, "by_segment", "cold_open", "total_s")
    m["cold_open_asl"] = g(t, "by_segment", "cold_open", "asl")
    m["main_asl"] = g(t, "by_segment", "main", "asl")
    m["main_median"] = g(t, "by_segment", "main", "median")
    m["main_p10"] = (g(t, "by_segment", "main", "p10_p25_p75_p90") or [None])[0]
    m["main_cuts_per_min"] = g(t, "by_segment", "main", "cuts_per_min")
    m["ads_asl"] = g(t, "by_segment", "ads", "asl")
    sc = g(t, "speaker_change_vs_cut") or {}
    m["spk_change_share_with_cut"] = sc.get("share_with_cut")
    off = sc.get("offset_percentiles_p10_p25_p50_p75_p90") or [None] * 5
    m["spk_change_cut_offset_p25"], m["spk_change_cut_offset_p50"] = off[1], off[2]
    m["spk_change_cut_offset_p75"] = off[3]
    m["spk_change_cut_before_share"] = sc.get("share_cut_before_new_speaker(<-0.1s)")
    cc = g(t, "main_cut_context") or {}
    m["cut_in_pause_share"] = cc.get("share_in_pause>=0.15s")
    m["cut_in_word_share"] = cc.get("share_in_word")
    m["cut_mid_turn_share"] = cc.get("share_mid_turn")
    m["long_turn_sec_per_shot_p50"] = (
        g(t, "long_turns_>=20s", "sec_per_shot_p25_p50_p75") or [None] * 3
    )[1]
    lay = g(e, "layout_share_main") or {}
    m["plain_time_share"] = g(lay, "STUDIO_PLAIN", "share")
    m["graphic_events_per_min"] = g(e, "graphic_events_main", "per_min")
    for k in ("SPLIT_GRAPHIC", "STUDIO_OVERLAY", "FULL_BROLL", "FULL_GRAPHIC", "STUDIO_CAPTION"):
        m[f"events_per_min_{k}"] = g(e, "graphic_events_main", "by_layout", k, "per_min")
    sr = g(e, "series_comparable_main") or {}
    m["fullscreen_time_share"] = sr.get("fullscreen_time_share")
    m["any_graphic_time_share"] = sr.get("any_graphic_time_share")
    cam = g(e, "camera_main") or {}
    phys = {}
    for c, v in cam.items():
        k = PHYS.get(c, c)
        phys[k] = phys.get(k, 0) + (v.get("share_of_studio_time") or 0)
    for c in ("G_FRONT_MS", "G_34_CU", "G_SIDE_WIDE", "H_FRONT_MS", "H_34_CU", "WIDE_MASTER"):
        m[f"studio_time_{c}"] = round(phys.get(c, 0.0), 4)
    for c in ("OTS_TO_GUEST", "OTS_TO_HOST"):
        m[f"framing_{c}"] = g(cam, c, "share_of_studio_time") or 0.0
    m["speaker_visible_share"] = g(e, "speech_time_on_screen", "speaker_visible")
    rx = g(e, "reaction_shots_main") or {}
    mins = g(e, "main_minutes") or 1
    m["reaction_shots_per_min"] = round((rx.get("n") or 0) / mins, 3)
    m["host_reaction_while_guest_per_min"] = round(
        (rx.get("host_reacting_while_guest_talks") or 0) / mins, 3
    )
    m["reaction_dur_p50"] = (rx.get("dur_p25_p50_p75") or [None] * 3)[1]
    ij = g(e, "interjections_main") or {}
    if ij.get("n"):
        m["interjection_cut_within_1s_share"] = round(
            ij["new_cut_to_interjector_within_1s"] / ij["n"], 3
        )
    ga = g(e, "guest_angle_while_guest_speaks") or {}
    tot = sum(v["sec"] for v in ga.values()) or 1
    ga_phys = {}
    for c, v in ga.items():
        k = PHYS.get(c, c)
        ga_phys[k] = ga_phys.get(k, 0) + v["sec"]
    for c in ("G_FRONT_MS", "G_34_CU", "G_SIDE_WIDE"):
        m[f"guest_speaking_angle_{c}"] = round(ga_phys.get(c, 0) / tot, 3)
    mix = g(e, "long_turn_change_mix", "mix") or {}
    n = sum(mix.values()) or 1
    m["long_turn_change_speaker_angle_share"] = round(
        (mix.get("speaker_angle_change", 0) + mix.get("speaker_angle_change+graphic_change", 0))
        / n,
        3,
    )
    m["long_turn_change_to_listener_share"] = round(mix.get("to_listener_reaction", 0) / n, 3)
    gt = g(e, "graphic_entrance_vs_trigger") or {}
    if gt.get("n_matched"):
        m["graphic_minus_trigger_p50"] = gt["p10_p25_p50_p75_p90"][2]
    return m


def main():
    out = sys.argv[1]
    eps = {}
    for a in sys.argv[2:]:
        lab, d = a.split("=", 1)
        d = Path(d)
        t = json.load(open(d / "stats_timing.json", encoding="utf-8"))
        e = json.load(open(d / "stats_edit.json", encoding="utf-8"))
        eps[lab] = metrics(t, e)
    keys = list(next(iter(eps.values())).keys())
    rows = {}
    for k in keys:
        vals = [eps[lab].get(k) for lab in eps]
        num = [v for v in vals if isinstance(v, (int, float))]
        row = {"values": dict(zip(eps, vals))}
        if len(num) >= 2:
            med = float(np.median(num))
            row["min_max"] = [min(num), max(num)]
            row["spread_rel"] = round((max(num) - min(num)) / abs(med), 2) if med else None
        rows[k] = row
        cells = "  ".join(f"{str(v):>8}" for v in vals)
        print(f"{k:42s} {cells}   spread {row.get('spread_rel')}")
    json.dump(rows, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
