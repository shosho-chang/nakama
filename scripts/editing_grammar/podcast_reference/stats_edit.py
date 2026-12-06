# -*- coding: utf-8 -*-
# ruff: noqa: E501
"""Label-dependent editing statistics from shots_annotated.json.

Usage: python -I stats_edit.py <shots_annotated.json> <words.json> <out.json>
                               [--doac-nate-speakers]
Needs speakers.json {"0": guest name, "1": host name} next to words.json: the same names
build_transcript.py wrote into shots_annotated.json. Without the file the script stops;
--doac-nate-speakers uses the main sample's NATE / STEVEN instead.
"""

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import episode_files  # noqa: E402

PLAIN = {"STUDIO_PLAIN"}
GRAPHIC = {"STUDIO_CAPTION", "STUDIO_OVERLAY", "SPLIT_GRAPHIC", "FULL_GRAPHIC", "FULL_BROLL"}


def pct(a, q):
    a = np.asarray(a, float)
    return [round(float(x), 2) for x in np.percentile(a, q)] if len(a) else None


def main():
    nate_speakers = episode_files.pop_flag(sys.argv, episode_files.SPEAKERS_FLAG)
    # speaker names: speakers.json next to words.json; stops when the file is missing
    names = episode_files.load_speakers(Path(sys.argv[2]).parent, nate_speakers)
    recs = json.load(open(sys.argv[1], encoding="utf-8"))
    words = json.load(open(sys.argv[2], encoding="utf-8"))
    guest, host = names["0"], names["1"]
    out = {}
    main_ = [r for r in recs if r["segment"] == "main"]
    T = sum(r["dur"] for r in main_)
    out["main_minutes"] = round(T / 60, 2)

    # 1. layout time share (main)
    lay = defaultdict(float)
    lay_n = Counter()
    for r in main_:
        k = r.get("layout") or "UNLABELLED"
        if r["overlays"] and k == "STUDIO_PLAIN":
            k = "STUDIO_OVERLAY(pass2)"
        lay[k] += r["dur"]
        lay_n[k] += 1
    out["layout_share_main"] = {
        k: {"shots": lay_n[k], "sec": round(v, 1), "share": round(v / T, 4)}
        for k, v in sorted(lay.items(), key=lambda x: -x[1])
    }

    # 2. graphic events: contiguous runs of the same non-plain layout = one event (a panel persists across cuts)
    ev = []
    for r in main_:
        k = r.get("layout")
        if r["overlays"] and k == "STUDIO_PLAIN":
            for o in r["overlays"]:
                ev.append(
                    {
                        "layout": "STUDIO_OVERLAY(pass2)",
                        "start": o["t0"],
                        "end": o["t1"],
                        "shots": [r["id"]],
                        "text": o.get("text", ""),
                        "type": o.get("type", ""),
                    }
                )
            continue
        if k not in GRAPHIC:
            continue
        same_el = ev and (
            set(map(str, ev[-1].get("elements") or [])) & set(map(str, r.get("elements") or []))
        )
        if ev and ev[-1]["layout"] == k and abs(ev[-1]["end"] - r["start"]) < 0.05 and same_el:
            ev[-1]["end"] = r["end"]
            ev[-1]["shots"].append(r["id"])
        else:
            ev.append(
                {
                    "layout": k,
                    "start": r["start"],
                    "end": r["end"],
                    "shots": [r["id"]],
                    "text": r.get("on_screen_text", ""),
                    "elements": r.get("elements", []),
                }
            )
    for e in ev:
        e["dur"] = round(e["end"] - e["start"], 2)
        e["n_shots"] = len(e["shots"])
    by = defaultdict(list)
    for e in ev:
        by[e["layout"]].append(e)
    out["graphic_events_main"] = {
        "total": len(ev),
        "per_min": round(len(ev) / (T / 60), 2),
        "by_layout": {
            k: {
                "n": len(v),
                "per_min": round(len(v) / (T / 60), 3),
                "dur_p50": pct([e["dur"] for e in v], [50])[0],
                "dur_p10_p90": pct([e["dur"] for e in v], [10, 90]),
                "shots_per_event_p50": float(np.median([e["n_shots"] for e in v])),
                "max_shots": max(e["n_shots"] for e in v),
            }
            for k, v in by.items()
        },
    }
    starts = sorted(e["start"] for e in ev)
    gaps = np.diff(starts)
    out["graphic_events_main"]["gap_between_events_p25_p50_p75_max"] = pct(gaps, [25, 50, 75, 100])
    out["graphic_event_list"] = ev

    # 2b. series-comparable metrics (editing-grammar 8-video table): full-screen cutaways vs overlays
    full = {"FULL_BROLL", "FULL_GRAPHIC"}
    cut_ev = [e for e in ev if e["layout"] in full]
    ov_ev = [e for e in ev if e["layout"] not in full]
    runs, cur = [], 0.0
    for r in main_:
        if r.get("layout") in full:
            if cur > 0:
                runs.append(cur)
            cur = 0.0
        else:
            cur += r["dur"]
    if cur > 0:
        runs.append(cur)
    out["series_comparable_main"] = {
        "cutaway_events_per_min": round(len(cut_ev) / (T / 60), 2),
        "overlay_or_split_events_per_min": round(len(ov_ev) / (T / 60), 2),
        "fullscreen_time_share": round(sum(e["dur"] for e in cut_ev) / T, 4),
        "any_graphic_time_share": round(sum(e["dur"] for e in ev) / T, 4),
        "studio_continuous_run_p50_p90_max": pct(runs, [50, 90, 100]),
    }

    # 3. camera stats (main, studio shots incl. overlays/captions)
    cam_t = defaultdict(float)
    cam_d = defaultdict(list)
    for r in main_:
        if r.get("layout") in ("STUDIO_PLAIN", "STUDIO_OVERLAY", "STUDIO_CAPTION"):
            c = r.get("camera") or "?"
            cam_t[c] += r["dur"]
            cam_d[c].append(r["dur"])
    St = sum(cam_t.values())
    out["camera_main"] = {
        c: {
            "shots": len(cam_d[c]),
            "share_of_studio_time": round(cam_t[c] / St, 4),
            "asl": round(float(np.mean(cam_d[c])), 2),
            "median": round(float(np.median(cam_d[c])), 2),
            "p90": pct(cam_d[c], [90])[0],
        }
        for c in sorted(cam_t, key=lambda x: -cam_t[x])
    }

    # 4. transition matrix (main; node = camera for studio shots, layout for graphic shots)
    def node(r):
        if r.get("layout") in ("STUDIO_PLAIN", "STUDIO_OVERLAY", "STUDIO_CAPTION"):
            return r.get("camera") or "?"
        return r.get("layout") or "?"

    tm = defaultdict(Counter)
    for a, b in zip(main_, main_[1:]):
        if abs(a["end"] - b["start"]) > 0.05:
            continue
        tm[node(a)][node(b)] += 1
    out["transition_matrix_main"] = {a: dict(c.most_common()) for a, c in tm.items()}
    same = sum(c[a] for a, c in tm.items())
    out["same_node_repeat_cuts"] = same  # e.g. G_FRONT_MS -> G_FRONT_MS (punch-in / jump)

    # 5. speaker follow / reaction
    ws = np.array([w["s"] for w in words])
    on_spk = 0.0
    on_lst = 0.0
    on_both = 0.0
    other = 0.0
    for r in main_:
        p = r.get("person")
        lo, hi = np.searchsorted(ws, [r["start"] - 5, r["end"]])
        for w in words[lo:hi]:
            ov = min(w["e"], r["end"]) - max(w["s"], r["start"])
            if ov <= 0:
                continue
            spk = "GUEST" if w["spk"] == 0 else "HOST"
            if p == spk:
                on_spk += ov
            elif p in ("GUEST", "HOST"):
                on_lst += ov
            elif p == "BOTH":
                on_both += ov
            else:
                other += ov
    tot = on_spk + on_lst + on_both + other
    out["speech_time_on_screen"] = {
        "speaker_visible": round(on_spk / tot, 4),
        "listener_only_visible": round(on_lst / tot, 4),
        "both_visible": round(on_both / tot, 4),
        "no_person(graphics)": round(other / tot, 4),
    }
    react = [r for r in main_ if r.get("reaction")]
    out["reaction_shots_main"] = {
        "n": len(react),
        "share_of_main_shots": round(len(react) / len(main_), 3),
        "dur_p25_p50_p75": pct([r["dur"] for r in react], [25, 50, 75]),
        "host_reacting_while_guest_talks": sum(r["person"] == "HOST" for r in react),
        "guest_reacting_while_host_talks": sum(r["person"] == "GUEST" for r in react),
        "by_camera": dict(Counter(r.get("camera") for r in react).most_common()),
    }
    # reaction shots per minute of guest speech
    gs = sum(min(w["e"], 1e9) - w["s"] for w in words if w["spk"] == 0)
    out["reaction_shots_main"]["host_reactions_per_min_guest_speech"] = round(
        out["reaction_shots_main"]["host_reacting_while_guest_talks"] / (gs / 60), 3
    )

    # 5b. interjections (<=3 words or <1.2 s, by the listener inside the other's turn): do they get a cut?
    turns = []
    for w in words:
        if turns and turns[-1]["spk"] == w["spk"] and w["s"] - turns[-1]["e"] < 2.5:
            turns[-1]["e"] = w["e"]
            turns[-1]["nw"] += 1
        else:
            turns.append({"spk": w["spk"], "s": w["s"], "e": w["e"], "nw": 1})

    def shot_at(t):
        return next((r for r in main_ if r["start"] <= t < r["end"]), None)

    inter = []
    for p, t, n in zip(turns, turns[1:], turns[2:]):
        if t["nw"] <= 3 or (t["e"] - t["s"]) < 1.2:
            if p["spk"] == n["spk"] != t["spk"]:  # sandwiched inside the other person's speech
                r = shot_at((t["s"] + t["e"]) / 2)
                if not r or r.get("layout") not in (
                    "STUDIO_PLAIN",
                    "STUDIO_OVERLAY",
                    "STUDIO_CAPTION",
                    "SPLIT_GRAPHIC",
                ):
                    continue
                who = "GUEST" if t["spk"] == 0 else "HOST"
                inter.append(
                    {
                        "t": round(t["s"], 2),
                        "who": who,
                        "on_screen": r.get("person"),
                        "shot": r["id"],
                        "cut_for_it": bool(
                            abs(r["start"] - t["s"]) < 1.0 and r.get("person") == who
                        ),
                    }
                )
    out["interjections_main"] = {
        "n": len(inter),
        "interjector_on_screen": sum(x["on_screen"] == x["who"] for x in inter),
        "new_cut_to_interjector_within_1s": sum(x["cut_for_it"] for x in inter),
        "items": inter,
    }

    # 6. which guest angle while guest speaks (studio shots where guest visible & guest is dominant speaker)
    g = Counter()
    gt = defaultdict(float)
    for r in main_:
        if (
            r.get("speaker") == guest
            and r.get("person") == "GUEST"
            and r.get("layout") in ("STUDIO_PLAIN", "STUDIO_OVERLAY", "STUDIO_CAPTION")
        ):
            g[r["camera"]] += 1
            gt[r["camera"]] += r["dur"]
    out["guest_angle_while_guest_speaks"] = {c: {"shots": g[c], "sec": round(gt[c], 1)} for c in g}
    h = Counter()
    for r in main_:
        if (
            r.get("speaker") == host
            and r.get("person") == "HOST"
            and r.get("layout") in ("STUDIO_PLAIN", "STUDIO_OVERLAY", "STUDIO_CAPTION")
        ):
            h[r["camera"]] += 1
    out["host_angle_while_host_speaks"] = dict(h)

    # 6b. graphic entrance vs trigger phrase timing (first shot of each graphic event)
    import re

    rid = {r["id"]: r for r in recs}

    def toks(s):
        return [t for t in re.findall(r"[a-z0-9']+", (s or "").lower()) if t]

    lags = []
    for e in ev:
        r = rid[e["shots"][0]]
        tr = toks(r.get("trigger"))
        if not tr or tr == ["none"] or len(tr) < 2:
            continue
        lo, hi = np.searchsorted(ws, [r["start"] - 12, r["end"] + 3])
        cand = words[lo:hi]
        wt = [toks(w["w"]) for w in cand]
        wt = [x[0] if x else "" for x in wt]
        best = None
        k = min(3, len(tr))
        for i in range(len(cand) - k + 1):
            m = sum(1 for a, b in zip(wt[i : i + k], tr[:k]) if a == b)
            if m == k:
                best = cand[i]["s"]
                if best >= r["start"] - 6:
                    break
        if best is None:
            continue
        lags.append(
            {
                "event_start": round(e["start"], 2),
                "layout": e["layout"],
                "shot": r["id"],
                "trigger_t": round(best, 2),
                "graphic_minus_trigger": round(e["start"] - best, 2),
            }
        )
    L = [x["graphic_minus_trigger"] for x in lags]
    out["graphic_entrance_vs_trigger"] = {
        "n_matched": len(lags),
        "p10_p25_p50_p75_p90": pct(L, [10, 25, 50, 75, 90]),
        "share_before_trigger": round(float(np.mean(np.array(L) < -0.1)), 3) if L else None,
        "share_within_1s": round(float(np.mean(np.abs(np.array(L)) <= 1.0)), 3) if L else None,
        "items": lags,
    }

    # 6c. boundary classification (main): what changes at each detected cut
    bc = Counter()
    for a, b in zip(main_, main_[1:]):
        la, lb = a.get("layout"), b.get("layout")
        ca, cb = a.get("camera"), b.get("camera")
        if la == lb == "STUDIO_PLAIN":
            bc["camera_change" if ca != cb else "same_camera(punch/jump)"] += 1
        elif la == lb and la in GRAPHIC and ca != cb:
            bc["camera_change_under_persisting_graphic"] += 1
        elif la == lb:
            bc["same_layout_same_camera"] += 1
        elif la in ("STUDIO_PLAIN",) and lb in GRAPHIC:
            bc["graphic_in"] += 1
        elif la in GRAPHIC and lb in ("STUDIO_PLAIN",):
            bc["graphic_out"] += 1
        else:
            bc[f"{la}->{lb}"] += 1
    out["boundary_types_main"] = dict(bc.most_common())

    # 6d. inside long single-speaker turns (>=20 s, main): what kind of picture change happens at each cut?
    #     (comparable to multicam-director, whose only in-turn change is a listener reaction every 20 s)
    studio = ("STUDIO_PLAIN", "STUDIO_OVERLAY", "STUDIO_CAPTION", "SPLIT_GRAPHIC")
    for t in turns:
        t["kind"] = "interjection" if (t["nw"] <= 3 or (t["e"] - t["s"]) < 1.2) else "turn"
    long_t = [
        t
        for t in turns
        if t["kind"] == "turn"
        and t["e"] - t["s"] >= 20
        and any(r["start"] <= t["s"] < r["end"] for r in main_)
    ]
    mix = Counter()
    mix_by = {"GUEST": Counter(), "HOST": Counter()}
    react_gaps = []
    first_react = []
    for t in long_t:
        who = "GUEST" if t["spk"] == 0 else "HOST"
        lst = "HOST" if who == "GUEST" else "GUEST"
        inside = [r for r in main_ if t["s"] + 0.5 < r["start"] < t["e"] - 0.5]
        r_starts = []
        for b in inside:
            a = next((r for r in main_ if abs(r["end"] - b["start"]) < 0.05), None)
            if a is None:
                continue
            la, lb = a.get("layout"), b.get("layout")
            pa, pb = a.get("person"), b.get("person")
            if la in studio and lb in studio:
                if pb == lst and pa != lst:
                    k = "to_listener_reaction"
                    r_starts.append(b["start"])
                elif pa == lst and pb == who:
                    k = "back_to_speaker"
                elif pa == who and pb == who:
                    k = (
                        "speaker_angle_change"
                        if a.get("camera") != b.get("camera")
                        else "speaker_same_camera(punch/jump)"
                    )
                elif pb in ("BOTH",) or (b.get("camera") or "").startswith(
                    ("WIDE", "TWO_SHOT", "OTS")
                ):
                    k = "to_wide_or_ots"
                elif pa in ("BOTH",) or (a.get("camera") or "").startswith(
                    ("WIDE", "TWO_SHOT", "OTS")
                ):
                    k = "from_wide_or_ots"
                else:
                    k = "other_studio"
                if la != lb:
                    k += "+graphic_change"
            elif lb in GRAPHIC and la not in GRAPHIC:
                k = "graphic_in"
            elif la in GRAPHIC and lb not in GRAPHIC:
                k = "graphic_out"
            elif la in GRAPHIC and lb in GRAPHIC:
                k = "within_graphic"
            else:
                k = f"other:{la}->{lb}"
            mix[k] += 1
            mix_by[who][k] += 1
        react_gaps += list(np.diff([t["s"]] + r_starts)) if r_starts else []
        first_react.append((r_starts[0] - t["s"]) if r_starts else None)
    tot_dur = sum(t["e"] - t["s"] for t in long_t)
    out["long_turn_change_mix"] = {
        "n_turns": len(long_t),
        "total_min": round(tot_dur / 60, 1),
        "cuts": sum(mix.values()),
        "sec_per_cut": round(tot_dur / max(1, sum(mix.values())), 1),
        "mix": dict(mix.most_common()),
        "by_speaker": {k: dict(v.most_common()) for k, v in mix_by.items()},
        "listener_reactions_per_min": round(mix["to_listener_reaction"] / (tot_dur / 60), 2),
        "gap_to_next_reaction_p25_p50_p75": pct(react_gaps, [25, 50, 75]),
        "turns_without_any_reaction": sum(x is None for x in first_react),
    }

    # 7. graphics sync fields from vision review
    out["review_sync"] = dict(
        Counter(
            str(r.get("sync"))
            for r in main_
            if r.get("source") == "vision_review" and r.get("layout") in GRAPHIC
        )
    )
    el = Counter()
    for r in recs:
        for e in r.get("elements") or []:
            el[str(e)] += 1
    out["elements_all_segments"] = dict(el.most_common())
    json.dump(out, open(sys.argv[3], "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    slim = {
        k: v for k, v in out.items() if k not in ("graphic_event_list", "transition_matrix_main")
    }
    slim["graphic_entrance_vs_trigger"] = {
        k: v for k, v in out["graphic_entrance_vs_trigger"].items() if k != "items"
    }
    slim["interjections_main"] = {
        k: v for k, v in out["interjections_main"].items() if k != "items"
    }
    print(json.dumps(slim, ensure_ascii=False, indent=1))
    print("transition top:")
    for a, c in sorted(tm.items(), key=lambda x: -sum(x[1].values())):
        print(f"  {a:16s} -> " + ", ".join(f"{b}:{n}" for b, n in c.most_common(6)))


if __name__ == "__main__":
    main()
