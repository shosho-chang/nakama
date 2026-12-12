# -*- coding: utf-8 -*-
"""Random baselines for "does it line up" statistics: how often would the same cuts hit a pause, a
sentence boundary or a change of speaker if they sat at a random phase against the speech?

Usage: python -I align_baseline.py <episode_dir> <out.json> [--iters 1000] [--seed 20261206]
                                   [--subset <name>=<json file: list of cut times in seconds>]...
                                   [--doac-nate-segments]
Inputs and definitions are those of stats_timing.py (its functions are imported): the main
segment is everything after host_ask_end that is not an ad break, a turn is a stretch of one
speaker without a 2.5 s pause, interjections are not turns, a speaker change is the first word of
the next real turn when the speaker differs.

Baseline (circular shift): the cuts of the main segment are moved together by one random amount s,
uniform in [0, span), wrapping at the end of the segment: t' = start + ((t - start + s) mod span).
The number of cuts and every shot length are kept; the speech does not move. Ad breaks are not
part of the main segment, so the shift runs on the main segment with the ad breaks cut out
(main_intervals in the output; span_s is their total length): no cut is moved into an ad break.
--iters shifts are drawn with numpy.random.default_rng(--seed). A --subset (say, the cuts into
reaction shots) is a cut train of its own: only those cuts, shifted by their own draws.

Output, for every statistic:
  actual, baseline_mean, baseline_p2_5, baseline_p97_5, n_events,
  outside_interval  actual is outside [p2.5, p97.5] of the shifted trains
  diff_from_mean    actual - baseline_mean
  deliberate        outside_interval and |diff_from_mean| >= 0.10
Families (each also has deliberate_all: every window / threshold in it is deliberate):
  speaker_change  share of speaker changes with at least one cut inside the window around the new
                  speaker's first word. Keys carry the window in seconds: within_-3.0_6.0,
                  within_-1.0_1.0, within_-0.5_0.5 (open intervals) and within_-0.5_0.0 (closed).
                  n_events = speaker changes. One speaker: {"skipped": reason}.
  cut_in_pause    share of cuts that are not inside a word and sit in a gap between words of at
                  least T: ge_0.15s (what stats_timing.py reports), ge_0.30s. n_events = cuts.
  cut_near_sentence_boundary  share of cuts within a of a sentence end or b of a sentence start:
                  end_0.35s_start_0.25s (stats_timing.py's window), end_0.175s_start_0.125s.
  subsets.<name>  cut_in_pause and cut_near_sentence_boundary for that subset alone.
Top level: episode, segment [start, end], main_intervals, span_s, method, iters, seed, n_cuts.
The rules these numbers feed: .claude/skills/editing-grammar/references/evidence.md, section 3.
"""

import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import episode_files  # noqa: E402
import stats_timing  # noqa: E402

ITERS, SEED = 1000, 20261206
DELIBERATE_DIFF = 0.10  # a share has to differ from the baseline mean by this much
# (from, to, closed) in seconds around the new speaker's first word
SPEAKER_WINDOWS = ((-3.0, 6.0, False), (-1.0, 1.0, False), (-0.5, 0.5, False), (-0.5, 0.0, True))
PAUSE_MIN = (0.15, 0.30)  # the first is the threshold stats_timing.py uses
# (around a sentence end, around a sentence start); the first pair is stats_timing.py's
SENTENCE_WINDOWS = ((0.35, 0.25), (0.175, 0.125))


class MainTime:
    """The main segment as one line: [start, end] with the ad breaks cut out."""

    def __init__(self, start, end, ads):
        pieces, t = [], start
        for a, b in sorted(ads):
            a, b = max(a, start), min(b, end)
            if b <= a:
                continue
            if a > t:
                pieces.append((t, a))
            t = max(t, b)
        if end > t:
            pieces.append((t, end))
        self.intervals = pieces
        self.a = np.array([p[0] for p in pieces], float)
        self.b = np.array([p[1] for p in pieces], float)
        self.cum = np.concatenate([[0.0], np.cumsum(self.b - self.a)])  # main time at each start
        self.span = float(self.cum[-1])

    def inside(self, t):
        t = np.asarray(t, float)
        if not len(self.a):
            return np.zeros(len(t), bool)
        i = np.clip(np.searchsorted(self.a, t, side="right") - 1, 0, None)
        return (t >= self.a[i]) & (t < self.b[i])

    def to_main(self, t):
        t = np.asarray(t, float)
        i = np.clip(np.searchsorted(self.a, t, side="right") - 1, 0, None)
        return self.cum[i] + (t - self.a[i])

    def to_real(self, u):
        i = np.clip(np.searchsorted(self.cum[1:], u, side="right"), 0, len(self.a) - 1)
        return self.a[i] + (u - self.cum[i])

    def shifted(self, u, s):
        """Cut times (sorted, in seconds of the video) after moving main times u by s, wrapping."""
        return np.sort(self.to_real((u + s) % self.span))


def share_changes_with_cut(cuts, change_t, lo, hi, closed):
    """Share of speaker changes with at least one cut d seconds from it, lo < d < hi (closed:
    lo <= d <= hi). cuts sorted.
    """
    left, right = ("left", "right") if closed else ("right", "left")
    n = np.searchsorted(cuts, change_t + hi, side=right) - np.searchsorted(
        cuts, change_t + lo, side=left
    )
    return float((n > 0).mean())


def share_in_pause(cuts, w_s, w_e, min_gap):
    """stats_timing.py's in_pause for an array of cuts: not inside a word, and the gap between the
    word before and the word after is at least min_gap.
    """
    i = np.searchsorted(w_s, cuts) - 1
    has = i >= 0
    ic = np.clip(i, 0, None)
    in_word = has & (w_s[ic] < cuts) & (cuts < w_e[ic] - 0.02)
    prev_e = np.where(has, w_e[ic], 0.0)
    nxt = i + 1
    next_s = np.where(nxt < len(w_s), w_s[np.clip(nxt, 0, len(w_s) - 1)], cuts + 10)
    return float((~in_word & ((next_s - prev_e) >= min_gap)).mean())


def _near(sorted_t, x, w):
    """For every x: is some value of sorted_t within w of it?"""
    if not len(sorted_t):
        return np.zeros(len(x), bool)
    j = np.searchsorted(sorted_t, x)
    before = np.abs(sorted_t[np.clip(j - 1, 0, None)] - x)
    after = np.abs(sorted_t[np.clip(j, None, len(sorted_t) - 1)] - x)
    return np.minimum(before, after) <= w


def share_near_sentence(cuts, sent_s, sent_e, w_end, w_start):
    """Share of cuts within w_end of a sentence end or w_start of a sentence start (both sorted)."""
    return float((_near(sent_e, cuts, w_end) | _near(sent_s, cuts, w_start)).mean())


def entry(actual, sims, n_events, **extra):
    """One statistic against its shifted trains."""
    mean = float(np.mean(sims))
    lo, hi = (float(x) for x in np.percentile(sims, [2.5, 97.5]))
    outside = bool(actual < lo or actual > hi)
    diff = actual - mean
    return {
        "actual": round(actual, 4),
        "baseline_mean": round(mean, 4),
        "baseline_p2_5": round(lo, 4),
        "baseline_p97_5": round(hi, 4),
        "n_events": int(n_events),
        "outside_interval": outside,
        "diff_from_mean": round(diff, 4),
        "deliberate": bool(outside and abs(diff) >= DELIBERATE_DIFF),
        **extra,
    }


def _family(stats):
    stats["deliberate_all"] = all(v["deliberate"] for v in stats.values())
    return stats


def _cut_stats(w_s, w_e, sent_s, sent_e):
    """{(family, key): (function of a sorted cut array, extra fields)}: the cut-side statistics."""
    out = {}
    for gap in PAUSE_MIN:
        out[("cut_in_pause", f"ge_{gap:.2f}s")] = (
            lambda c, gap=gap: share_in_pause(c, w_s, w_e, gap),
            {"min_pause_s": gap},
        )
    for w_end, w_start in SENTENCE_WINDOWS:
        out[("cut_near_sentence_boundary", f"end_{w_end:g}s_start_{w_start:g}s")] = (
            lambda c, a=w_end, b=w_start: share_near_sentence(c, sent_s, sent_e, a, b),
            {"window_s": {"sentence_end": w_end, "sentence_start": w_start}},
        )
    return out


def _run(cuts, timeline, fns, shifts):
    """{(family, key): (actual, shifted values)} for one cut train."""
    cuts = np.sort(np.asarray(cuts, float))
    u = timeline.to_main(cuts)
    sims = {k: np.empty(len(shifts)) for k in fns}
    for n, s in enumerate(shifts):
        moved = timeline.shifted(u, s)
        for k, (fn, _) in fns.items():
            sims[k][n] = fn(moved)
    return {k: (fn(cuts), sims[k]) for k, (fn, _) in fns.items()}


def baseline(shots, words, sents, sj, chapters, iters=ITERS, seed=SEED, subsets=None):
    """The whole output except `episode`. subsets: {name: [cut times in seconds]}."""
    segments, ads = stats_timing.segment_table(sj, chapters)

    def segment_of(t):
        return stats_timing.segment_name(t, segments, ads)

    start, end = float(sj["host_ask_end"]), float(shots[-1]["end"])
    timeline = MainTime(start, end, ads)
    cuts = np.array([s["start"] for s in shots[1:] if segment_of(s["start"]) == "main"], float)
    cuts = cuts[timeline.inside(cuts)] if len(cuts) else cuts
    out = {
        "segment": [start, end],
        "main_intervals": [[float(a), float(b)] for a, b in timeline.intervals],
        "span_s": round(timeline.span, 3),
        "method": "circular_shift",
        "iters": int(iters),
        "seed": int(seed),
        "n_cuts": int(len(cuts)),
    }
    rng = np.random.default_rng(seed)
    w_s = np.array([w["s"] for w in words], float)
    w_e = np.array([w["e"] for w in words], float)
    sent_s = np.sort(np.array([s["s"] for s in sents], float))
    sent_e = np.sort(np.array([s["e"] for s in sents], float))
    cut_fns = _cut_stats(w_s, w_e, sent_s, sent_e)
    fns = dict(cut_fns)

    # speaker changes between real turns of the main segment, as in stats_timing.py
    turns = stats_timing.speech_turns(words)
    real = [t for t in turns if segment_of(t["s"]) == "main" and t["kind"] == "turn"]
    change_t = np.array([b["t"] for b in stats_timing.speaker_changes(real)], float)
    skip = None
    if len({w["spk"] for w in words}) < 2:
        skip = "one speaker in words.json: there is no change of speaker for a cut to line up with"
    elif not len(change_t):
        skip = "no change of speaker between real turns in the main segment"
    if skip is None:
        for lo, hi, closed in SPEAKER_WINDOWS:
            fns[("speaker_change", f"within_{lo:.1f}_{hi:.1f}")] = (
                lambda c, lo=lo, hi=hi, closed=closed: share_changes_with_cut(
                    c, change_t, lo, hi, closed
                ),
                {"window_s": [lo, hi], "closed": closed},
            )

    def families(res, table, n_cuts):
        fam = {}
        for (name, key), (actual, sims) in res.items():
            n = len(change_t) if name == "speaker_change" else n_cuts
            fam.setdefault(name, {})[key] = entry(actual, sims, n, **table[(name, key)][1])
        return {name: _family(stats) for name, stats in fam.items()}

    nothing = {"skipped": "no cut in the main segment"}
    if len(cuts) and timeline.span > 0:
        fam = families(
            _run(cuts, timeline, fns, rng.uniform(0, timeline.span, iters)), fns, len(cuts)
        )
    else:
        fam = {name: dict(nothing) for name in ("cut_in_pause", "cut_near_sentence_boundary")}
        skip = skip or nothing["skipped"]
    out["speaker_change"] = {"skipped": skip} if skip else fam["speaker_change"]
    if not skip:
        out["speaker_change"] = {"n_changes": int(len(change_t)), **out["speaker_change"]}
    out["cut_in_pause"] = fam["cut_in_pause"]
    out["cut_near_sentence_boundary"] = fam["cut_near_sentence_boundary"]
    if subsets:
        out["subsets"] = {}
        for name, times in subsets.items():
            given = np.asarray(times, float)
            mine = given[timeline.inside(given)] if len(given) else given
            sub = {"n_given": int(len(given)), "n_cuts": int(len(mine))}
            if len(mine) and timeline.span > 0:
                shifts = rng.uniform(0, timeline.span, iters)  # its own draws
                sub.update(families(_run(mine, timeline, cut_fns, shifts), cut_fns, len(mine)))
            else:
                sub["skipped"] = "none of these cuts is in the main segment"
            out["subsets"][name] = sub
    return out


def _take(args, name, cast, default):
    if name not in args:
        return default
    i = args.index(name)
    val = cast(args[i + 1])
    del args[i : i + 2]
    return val


def main():
    args = sys.argv[1:]
    nate_segments = episode_files.pop_flag(args, episode_files.SEGMENTS_FLAG)
    iters, seed = _take(args, "--iters", int, ITERS), _take(args, "--seed", int, SEED)
    subsets = {}
    while "--subset" in args:
        name, _, path = _take(args, "--subset", str, "").partition("=")
        if not name or not path:
            sys.exit("align_baseline: --subset needs <name>=<json file with a list of cut times>")
        with open(path, encoding="utf-8") as f:
            subsets[name] = json.load(f)
    if len(args) != 2 or iters < 1:
        sys.exit(__doc__)
    meta, shots, words, sents, sj = stats_timing.load_inputs(args[0], nate_segments)
    out = {"episode": meta["id"]}
    out.update(baseline(shots, words, sents, sj, meta["chapters"], iters, seed, subsets))
    with open(args[1], "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(
        f"{out['episode']} main {out['segment'][0]:.1f}-{out['segment'][1]:.1f}s "
        f"(span {out['span_s']:.1f}s) cuts {out['n_cuts']} iters {iters} seed {seed}"
    )
    for name in ("speaker_change", "cut_in_pause", "cut_near_sentence_boundary"):
        fam = out[name]
        if "skipped" in fam:
            print(f"{name}: skipped ({fam['skipped']})")
            continue
        for key, v in fam.items():
            if isinstance(v, dict):
                print(
                    f"{name + '.' + key:52s} actual {v['actual']:.3f}"
                    f"  baseline {v['baseline_mean']:.3f}"
                    f" [{v['baseline_p2_5']:.3f}, {v['baseline_p97_5']:.3f}]  n {v['n_events']}"
                    f"  {'deliberate' if v['deliberate'] else 'not shown'}"
                )
        print(f"{name}: deliberate_all {fam['deliberate_all']}")


if __name__ == "__main__":
    main()
