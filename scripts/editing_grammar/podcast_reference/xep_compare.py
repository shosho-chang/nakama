# -*- coding: utf-8 -*-
"""Side-by-side comparison of the deep-analysed episodes (stats_timing.json + stats_edit.json),
with an evidence tier per metric.

Usage: python -I xep_compare.py <out.json> <label>=<dir with stats_timing.json, stats_edit.json> ...
           [--fps N] [--tol-ratio 1.3] [--tol-share 0.10] [--tol-frames 3] [--tol-db 3.0]
           [--min-events 20] [--min-events-share 30]
--fps is the LOWEST frame rate among the compared videos: it turns --tol-frames into seconds for
offset metrics. Without it offset metrics are not rated.

The rules are in .claude/skills/editing-grammar/references/evidence.md (sections 1 and 2); this
file only applies them. In short:
  - A value is a number, 0 (measured, there was none) or null (not measured). 0 counts as an
    episode, null does not.
  - Every metric has a kind in REGISTRY below, and the kind decides how "the same" is judged, in
    the metric's own unit:
      duration, rate  max / min <= tol-ratio             spread_basis "ratio"
      share           max - min <= tol-share             "abs_share"
      offset          max - min <= tol-frames / fps (s)  "abs_frames"
      level           max - min <= tol-db                "abs_db"
      count           all equal                          "exact"
    A metric that is not registered is not rated (spread_basis "kind_not_registered").
  - An episode qualifies when it has a number and the statistic rests on enough events: at least
    --min-events, or --min-events-share for a share. Time shares are exempt ("time_share"); a
    metric whose JSON carries no event count cannot be checked (min_events_checked false); a rate
    or count of 0 qualifies as it is (no events is the measurement).
  - tier: null (no number anywhere) | insufficient (numbers, none qualified) | single (n = 1) |
    pair (n = 2) | constant | bound | varies (n >= 3). A gap of 0.8-1.2 times the tolerance is
    borderline: flagged, and rated varies. With n >= 4 and varies, `without` lists the episodes
    whose removal alone leaves the rest within tolerance (and not borderline).
  - bound: a share within tolerance whose median is below 0.10 or above 0.90. Ten points of
    tolerance mean nothing that close to 0 or 1 (0.4% and 3.4% are "within 10 points"), so the
    row is not called constant: `bound` holds {"max": largest} or {"min": smallest} and the
    finding is "all n at or below / at or above that".
Output: {"_meta": {tolerance_version, tolerances, minimums, fps, ...}, "<metric>": {values,
min_max, evidence}}. evidence = {kind, tier, n, n_events, min_events_checked,
excluded_low_events, not_measured, spread_basis, spread, tolerance, borderline, without,
extreme_share, bound}. Rows are the union of the metrics of all episodes, in order of first
appearance.
A tier is about these episodes only.
"""

import json
import sys
from pathlib import Path

TOLERANCE_VERSION = "2026-12-06"
# The tolerances are a convention ("the smallest difference downstream can make or see"), not
# derived from data. Change them together with the table in evidence.md, section 2.
TOL_RATIO = 1.3  # duration, rate: max / min
TOL_SHARE = 0.10  # share: percentage points as a fraction
TOL_FRAMES = 3  # offset: frames at the lowest frame rate of the sample
TOL_DB = 3.0  # level
MIN_EVENTS = 20  # events behind a statistic for its episode to count
MIN_EVENTS_SHARE = 30  # the same for a share
BORDERLINE = (0.8, 1.2)  # gap / tolerance inside this band: flagged, rated "varies"
EXTREME_SHARE = (0.10, 0.90)  # all shares at or below / at or above: report a bound, not a centre

KINDS = ("duration", "rate", "share", "offset", "level", "count")
BASIS = {
    "duration": "ratio",
    "rate": "ratio",
    "share": "abs_share",
    "offset": "abs_frames",
    "level": "abs_db",
    "count": "exact",
}
TIME_SHARE = "time_share"
# A rate / count of 0 has no events behind it by definition: "measured, none". It qualifies
# without the minimum, otherwise "none of the four has it" would read as no evidence.
ZERO_QUALIFIES = ("rate", "count")

# Old key -> new key (2026-12-06: the key says what the denominator or the window is).
ALIASES = {
    "spk_change_share_with_cut": "spk_change_share_with_cut_m3_p6s",
    "reaction_shots_per_min": "reaction_shots_per_main_min",
    "host_reaction_while_guest_per_min": "host_reaction_while_guest_per_main_min",
    "graphic_events_per_min": "graphic_events_per_main_min",
    "events_per_min_SPLIT_GRAPHIC": "events_per_main_min_SPLIT_GRAPHIC",
    "events_per_min_STUDIO_OVERLAY": "events_per_main_min_STUDIO_OVERLAY",
    "events_per_min_FULL_BROLL": "events_per_main_min_FULL_BROLL",
    "events_per_min_FULL_GRAPHIC": "events_per_main_min_FULL_GRAPHIC",
    "events_per_min_STUDIO_CAPTION": "events_per_main_min_STUDIO_CAPTION",
}

PHYS = {
    "OTS_TO_GUEST": "G_FRONT_MS",
    "OTS_TO_HOST": "H_FRONT_MS",
}
LAYOUTS = ("SPLIT_GRAPHIC", "STUDIO_OVERLAY", "FULL_BROLL", "FULL_GRAPHIC", "STUDIO_CAPTION")
CAMERAS = ("G_FRONT_MS", "G_34_CU", "G_SIDE_WIDE", "H_FRONT_MS", "H_34_CU", "WIDE_MASTER")
FRAMINGS = ("OTS_TO_GUEST", "OTS_TO_HOST")
GUEST_ANGLES = ("G_FRONT_MS", "G_34_CU", "G_SIDE_WIDE")


def g(d, *path):
    for p in path:
        if d is None:
            return None
        d = d.get(p) if isinstance(d, dict) else None
    return d


def _t(*path):
    """Event count read from stats_timing.json."""
    return lambda t, e: g(t, *path)


def _e(*path):
    """Event count read from stats_edit.json."""
    return lambda t, e: g(e, *path)


def _layout_events(k):
    def count(t, e):
        ge = g(e, "graphic_events_main")
        return None if ge is None else (g(ge, "by_layout", k, "n") or 0)

    return count


def _mix_cuts(t, e):
    mix = g(e, "long_turn_change_mix", "mix")
    return None if mix is None else sum(mix.values())


_MAIN_SHOTS = _t("by_segment", "main", "n")
_CHANGES = _t("speaker_change_vs_cut", "n_boundaries")
_CHANGES_WITH_CUT = _t("speaker_change_vs_cut", "with_cut_within_-3..+6s")
_MAIN_CUTS = _t("main_cut_context", "n_cuts")
_REACTIONS = _e("reaction_shots_main", "n")

# name -> (kind, events). events: a function (stats_timing, stats_edit) -> the number of events the
# statistic of that episode rests on; TIME_SHARE for a share of time (exempt from the minimum);
# None when the JSON has no count for it. Nothing here is guessed from the values: a metric that
# metrics() emits and this table does not list gets no tier.
REGISTRY = {
    "cold_open_s": ("duration", None),  # one length per episode, not a statistic over events
    "cold_open_asl": ("duration", _t("by_segment", "cold_open", "n")),
    "main_asl": ("duration", _MAIN_SHOTS),
    "main_median": ("duration", _MAIN_SHOTS),
    "main_p10": ("duration", _MAIN_SHOTS),
    "main_cuts_per_min": ("rate", _MAIN_SHOTS),
    "ads_asl": ("duration", _t("by_segment", "ads", "n")),
    "spk_change_share_with_cut_m3_p6s": ("share", _CHANGES),
    "spk_change_cut_offset_p25": ("offset", _CHANGES_WITH_CUT),
    "spk_change_cut_offset_p50": ("offset", _CHANGES_WITH_CUT),
    "spk_change_cut_offset_p75": ("offset", _CHANGES_WITH_CUT),
    "spk_change_cut_before_share": ("share", _CHANGES_WITH_CUT),
    "cut_in_pause_share": ("share", _MAIN_CUTS),
    "cut_in_word_share": ("share", _MAIN_CUTS),
    "cut_mid_turn_share": ("share", _MAIN_CUTS),
    "long_turn_sec_per_shot_p50": ("duration", _t("long_turns_>=20s", "n")),
    "plain_time_share": ("share", TIME_SHARE),
    "graphic_events_per_main_min": ("rate", _e("graphic_events_main", "total")),
    **{f"events_per_main_min_{k}": ("rate", _layout_events(k)) for k in LAYOUTS},
    "fullscreen_time_share": ("share", TIME_SHARE),
    "any_graphic_time_share": ("share", TIME_SHARE),
    **{f"studio_time_{c}": ("share", TIME_SHARE) for c in CAMERAS},
    **{f"framing_{c}": ("share", TIME_SHARE) for c in FRAMINGS},
    "speaker_visible_share": ("share", TIME_SHARE),
    "reaction_shots_per_main_min": ("rate", _REACTIONS),
    "host_reaction_while_guest_per_main_min": (
        "rate",
        _e("reaction_shots_main", "host_reacting_while_guest_talks"),
    ),
    "reaction_dur_p50": ("duration", _REACTIONS),
    "interjection_cut_within_1s_share": ("share", _e("interjections_main", "n")),
    **{f"guest_speaking_angle_{c}": ("share", TIME_SHARE) for c in GUEST_ANGLES},
    "long_turn_change_speaker_angle_share": ("share", _mix_cuts),
    "long_turn_change_to_listener_share": ("share", _mix_cuts),
    "graphic_minus_trigger_p50": ("offset", _e("graphic_entrance_vs_trigger", "n_matched")),
}


def metrics(t, e):
    """{metric: number | 0 | None} of one episode. None = that block is not in the JSON (not
    measured); 0 = measured and there was none.
    """
    m = {}
    m["cold_open_s"] = g(t, "by_segment", "cold_open", "total_s")
    m["cold_open_asl"] = g(t, "by_segment", "cold_open", "asl")
    m["main_asl"] = g(t, "by_segment", "main", "asl")
    m["main_median"] = g(t, "by_segment", "main", "median")
    m["main_p10"] = (g(t, "by_segment", "main", "p10_p25_p75_p90") or [None])[0]
    m["main_cuts_per_min"] = g(t, "by_segment", "main", "cuts_per_min")
    m["ads_asl"] = g(t, "by_segment", "ads", "asl")
    sc = g(t, "speaker_change_vs_cut") or {}
    m["spk_change_share_with_cut_m3_p6s"] = sc.get("share_with_cut")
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
    ge = g(e, "graphic_events_main")
    m["graphic_events_per_main_min"] = g(ge, "per_min")
    for k in LAYOUTS:
        # the block exists but this layout never occurred: 0.0 (measured, none), not null
        m[f"events_per_main_min_{k}"] = (
            None if ge is None else (g(ge, "by_layout", k, "per_min") or 0.0)
        )
    sr = g(e, "series_comparable_main") or {}
    m["fullscreen_time_share"] = sr.get("fullscreen_time_share")
    m["any_graphic_time_share"] = sr.get("any_graphic_time_share")
    cam = g(e, "camera_main")
    phys = {}
    for c, v in (cam or {}).items():
        k = PHYS.get(c, c)
        phys[k] = phys.get(k, 0) + (v.get("share_of_studio_time") or 0)
    for c in CAMERAS:
        m[f"studio_time_{c}"] = None if cam is None else round(phys.get(c, 0.0), 4)
    for c in FRAMINGS:
        m[f"framing_{c}"] = None if cam is None else (g(cam, c, "share_of_studio_time") or 0.0)
    m["speaker_visible_share"] = g(e, "speech_time_on_screen", "speaker_visible")
    rx = g(e, "reaction_shots_main")
    mins = g(e, "main_minutes")
    counted = rx is not None and bool(mins)
    m["reaction_shots_per_main_min"] = round((rx.get("n") or 0) / mins, 3) if counted else None
    m["host_reaction_while_guest_per_main_min"] = (
        round((rx.get("host_reacting_while_guest_talks") or 0) / mins, 3) if counted else None
    )
    m["reaction_dur_p50"] = ((rx or {}).get("dur_p25_p50_p75") or [None] * 3)[1]
    ij = g(e, "interjections_main") or {}
    m["interjection_cut_within_1s_share"] = (
        round(ij["new_cut_to_interjector_within_1s"] / ij["n"], 3) if ij.get("n") else None
    )
    ga = g(e, "guest_angle_while_guest_speaks")
    tot = sum(v["sec"] for v in (ga or {}).values())
    ga_phys = {}
    for c, v in (ga or {}).items():
        k = PHYS.get(c, c)
        ga_phys[k] = ga_phys.get(k, 0) + v["sec"]
    for c in GUEST_ANGLES:
        m[f"guest_speaking_angle_{c}"] = round(ga_phys.get(c, 0) / tot, 3) if tot else None
    mix = g(e, "long_turn_change_mix", "mix") or {}
    n = sum(mix.values())
    both = mix.get("speaker_angle_change", 0) + mix.get("speaker_angle_change+graphic_change", 0)
    m["long_turn_change_speaker_angle_share"] = round(both / n, 3) if n else None
    m["long_turn_change_to_listener_share"] = (
        round(mix.get("to_listener_reaction", 0) / n, 3) if n else None
    )
    gt = g(e, "graphic_entrance_vs_trigger") or {}
    m["graphic_minus_trigger_p50"] = gt["p10_p25_p50_p75_p90"][2] if gt.get("n_matched") else None
    return m


def event_counts(t, e):
    """{metric: int | "time_share" | None}: the events behind each registered metric."""
    return {k: ev(t, e) if callable(ev) else ev for k, (_, ev) in REGISTRY.items()}


def default_rules(**over):
    rules = {
        "tol_ratio": TOL_RATIO,
        "tol_share": TOL_SHARE,
        "tol_frames": TOL_FRAMES,
        "tol_db": TOL_DB,
        "min_events": MIN_EVENTS,
        "min_events_share": MIN_EVENTS_SHARE,
        "fps": None,
    }
    unknown = set(over) - set(rules)
    if unknown:
        raise KeyError(f"unknown rule {sorted(unknown)}")
    return {**rules, **over}


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _band(rel):
    return BORDERLINE[0] <= rel <= BORDERLINE[1]


def _gap(kind, vals, rules):
    """(spread, tolerance, within tolerance, borderline) of the qualified values of one metric."""
    lo, hi = min(vals), max(vals)
    if BASIS[kind] == "ratio":
        tol = rules["tol_ratio"]
        if lo == 0 and hi == 0:  # none anywhere
            return None, tol, True, False
        if lo <= 0:  # some episodes have none, some do
            return None, tol, False, False
        rel = round((hi / lo - 1) / (tol - 1), 9)
        return round(hi / lo, 4), tol, rel <= 1, _band(rel)
    if kind == "count":
        return round(hi - lo, 4), 0, hi == lo, False
    tol = {
        "share": rules["tol_share"],
        "offset": rules["tol_frames"] / rules["fps"] if rules["fps"] else None,
        "level": rules["tol_db"],
    }[kind]
    rel = round((hi - lo) / tol, 9)
    return round(hi - lo, 4), round(tol, 6), rel <= 1, _band(rel)


def evidence(kind, values, events=None, rules=None):
    """Evidence of one metric. values: {label: number | None}. events: {label: int | "time_share"
    | None}, or None when the metric has no event count. rules: default_rules(...).
    """
    rules = rules or default_rules()
    labels = list(values)
    numeric = {lab: v for lab, v in values.items() if _is_num(v)}
    n_events = {lab: (events or {}).get(lab) for lab in labels}
    ev = {
        "kind": kind if kind in KINDS else None,
        "tier": None,
        "n": len(numeric),
        "n_events": n_events,
        "min_events_checked": True,
        "excluded_low_events": [],
        "not_measured": [lab for lab in labels if lab not in numeric],
        "spread_basis": BASIS.get(kind, "kind_not_registered"),
        "spread": None,
        "tolerance": None,
        "borderline": False,
        "without": [],
        "extreme_share": False,
        "bound": None,
    }
    if kind not in KINDS:
        return ev
    minimum = rules["min_events_share"] if kind == "share" else rules["min_events"]
    qualified = {}
    for lab, v in numeric.items():
        count = n_events[lab]
        if count is None:
            ev["min_events_checked"] = False
        if (
            count is None
            or count == TIME_SHARE
            or count >= minimum
            or (kind in ZERO_QUALIFIES and v == 0)
        ):
            qualified[lab] = v
        else:
            ev["excluded_low_events"].append(lab)
    n = ev["n"] = len(qualified)
    if kind == "offset" and not rules["fps"]:
        ev["spread_basis"] = "abs_frames_needs_fps"
        return ev
    if not numeric:
        return ev
    if n == 0:
        ev["tier"] = "insufficient"
        return ev
    vals = list(qualified.values())
    spread, ev["tolerance"], within, border = _gap(kind, vals, rules)
    if n >= 2:
        ev["spread"], ev["borderline"] = spread, border
    if kind == "share":
        lo, hi = EXTREME_SHARE
        ev["extreme_share"] = all(v >= hi for v in vals) or all(v <= lo for v in vals)
    if n == 1:
        ev["tier"] = "single"
    elif n == 2:
        ev["tier"] = "pair"
    else:
        ev["tier"] = "constant" if within and not border else "varies"
        if kind == "share" and ev["tier"] == "constant":
            ordered = sorted(vals)
            mid = len(ordered) // 2
            median = ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2
            lo, hi = EXTREME_SHARE
            if median < lo:
                ev["tier"], ev["bound"] = "bound", {"max": ordered[-1]}
            elif median > hi:
                ev["tier"], ev["bound"] = "bound", {"min": ordered[0]}
    if n >= 4 and ev["tier"] == "varies":
        for lab in qualified:
            rest = [v for other, v in qualified.items() if other != lab]
            _, _, rest_within, rest_border = _gap(kind, rest, rules)
            if rest_within and not rest_border:
                ev["without"].append(lab)
    return ev


def compare(values, events, rules=None):
    """Rows {metric: {values, min_max, evidence}} from {label: {metric: value}} and
    {label: {metric: event count}}. Metrics are the union over the episodes, first appearance
    first; an episode that lacks one has null for it.
    """
    keys = []
    for per_episode in values.values():
        keys += [k for k in per_episode if k not in keys]
    rows = {}
    for k in keys:
        vals = {lab: values[lab].get(k) for lab in values}
        counts = {lab: events.get(lab, {}).get(k) for lab in values}
        num = [v for v in vals.values() if _is_num(v)]
        row = {"values": vals}
        if len(num) >= 2:
            row["min_max"] = [min(num), max(num)]
        kind = REGISTRY[k][0] if k in REGISTRY else None
        has_count = k in REGISTRY and REGISTRY[k][1] is not None
        row["evidence"] = evidence(kind, vals, counts if has_count else None, rules)
        rows[k] = row
    return rows


FLAGS = {
    "--fps": ("fps", float),
    "--tol-ratio": ("tol_ratio", float),
    "--tol-share": ("tol_share", float),
    "--tol-frames": ("tol_frames", float),
    "--tol-db": ("tol_db", float),
    "--min-events": ("min_events", int),
    "--min-events-share": ("min_events_share", int),
}


def _flags_of(ev):
    out = []
    if ev["borderline"]:
        out.append("borderline")
    if ev["without"]:
        out.append("without " + ",".join(ev["without"]))
    if ev["bound"]:
        side, value = next(iter(ev["bound"].items()))
        out.append(f"all {'<=' if side == 'max' else '>='} {value}")
    elif ev["extreme_share"]:
        out.append("extreme_share")
    if ev["excluded_low_events"]:
        out.append("low events: " + ",".join(ev["excluded_low_events"]))
    if ev["not_measured"]:
        out.append("not measured: " + ",".join(ev["not_measured"]))
    if not ev["min_events_checked"]:
        out.append("events not checked")
    if ev["tier"] is None and ev["spread_basis"] in ("kind_not_registered", "abs_frames_needs_fps"):
        out.append(ev["spread_basis"])
    return out


def main():
    args = sys.argv[1:]
    if "--const-spread" in args:
        sys.exit(
            "xep_compare: --const-spread is gone (the relative-spread rule gave wrong tiers). "
            "Tolerances are now per kind of metric: " + " ".join(FLAGS) + ". See evidence.md."
        )
    over = {}
    for flag, (name, cast) in FLAGS.items():
        if flag in args:
            i = args.index(flag)
            if i + 1 >= len(args):
                sys.exit(f"xep_compare: {flag} needs a value")
            over[name] = cast(args[i + 1])
            del args[i : i + 2]
    stray = [a for a in args if a.startswith("--")]
    if stray:
        sys.exit(f"xep_compare: unknown option {' '.join(stray)}; options: {' '.join(FLAGS)}")
    rules = default_rules(**over)
    if len(args) < 2:
        sys.exit(__doc__)
    out = args[0]
    values, events = {}, {}
    for a in args[1:]:
        lab, d = a.split("=", 1)
        d = Path(d)
        t = json.load(open(d / "stats_timing.json", encoding="utf-8"))
        e = json.load(open(d / "stats_edit.json", encoding="utf-8"))
        values[lab], events[lab] = metrics(t, e), event_counts(t, e)
    rows = compare(values, events, rules)
    meta = {
        "tolerance_version": TOLERANCE_VERSION,
        **rules,
        "borderline_band": list(BORDERLINE),
        "episodes": list(values),
    }
    if not rules["fps"]:
        print("no --fps: offset metrics are not rated", file=sys.stderr)
    for k, row in rows.items():
        ev = row["evidence"]
        cells = "  ".join(f"{str(v):>8}" for v in row["values"].values())
        flags = "; ".join(_flags_of(ev))
        print(f"{k:42s} {cells}   {str(ev['kind']):8s} {str(ev['tier']):12s} n={ev['n']}  {flags}")
    json.dump(
        {"_meta": meta, **rows}, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1
    )


if __name__ == "__main__":
    main()
