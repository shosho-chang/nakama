# -*- coding: utf-8 -*-
"""Batch micro_scan events of graphic shots for vision review (see micro_brief.md).

Usage: python -I micro_prep.py <A> <micro_dir> <out_dir> [--per 66] [--sample N] [--seed 0]
                               [--with-context]
Reads A/shots_annotated.json, A/words.json, micro_dir/events.json.
Keeps events in shots that carry a graphic (layout != STUDIO_PLAIN or with overlays) and that are
graphic_like, or any non-tiny event in FULL_GRAPHIC / TRANSITION shots.
--sample N: keep at most N shots per graphic type (layout + first element), picked at random, so
one reviewer covers every kind of graphic in a new episode instead of every event (the main sample
had all 330 events reviewed: about 1.3M subagent tokens).
Writes out_dir/micro_batch{k}.json (shot-contiguous batches).
The frame-level reviewer is blind to the shot-level review by default: what that pass wrote
about the shot (description_zh, on_screen_text) is NOT passed on, so the second look cannot
just agree with the first. --with-context adds them back as shot_description_zh and
shot_on_screen_text.
"""

import json
import random
import sys
from pathlib import Path


def main():
    A, micro, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    per = int(sys.argv[sys.argv.index("--per") + 1]) if "--per" in sys.argv else 66
    with_context = "--with-context" in sys.argv
    out.mkdir(parents=True, exist_ok=True)
    shots = {s["id"]: s for s in json.load(open(A / "shots_annotated.json", encoding="utf-8"))}
    words = json.load(open(A / "words.json", encoding="utf-8"))
    ev = json.load(open(micro / "events.json", encoding="utf-8"))
    known = {i for i, s in shots.items() if s.get("layout") != "STUDIO_PLAIN" or s.get("overlays")}
    keep = [
        e
        for e in ev
        if e["shot"] in known
        and e.get("sheet")
        and (e["kind"] == "graphic_like" or e["layout"] in ("FULL_GRAPHIC", "TRANSITION"))
    ]
    if "--sample" in sys.argv:
        n = int(sys.argv[sys.argv.index("--sample") + 1])
        seed = int(sys.argv[sys.argv.index("--seed") + 1]) if "--seed" in sys.argv else 0
        by = {}
        for e in keep:
            s = shots[e["shot"]]
            el = (s.get("elements") or ["-"])[0]
            by.setdefault((s.get("layout"), str(el)), set()).add(e["shot"])
        rng = random.Random(seed)
        pick = set()
        for k in sorted(by):
            ids = sorted(by[k])
            pick |= set(rng.sample(ids, min(n, len(ids))))
        keep = [e for e in keep if e["shot"] in pick]
        print("types", len(by), "shots picked", len(pick))
    for e in keep:
        s = shots[e["shot"]]
        e["sheet"] = str((micro / "sheets" / e["sheet"]).resolve())
        if with_context:  # off by default: the reviewer should not see the earlier answer
            e["shot_description_zh"] = s.get("description_zh")
            e["shot_on_screen_text"] = s.get("on_screen_text")
        e["words"] = [
            {"w": w["w"], "s": round(w["s"], 2), "spk": w["spk"]}
            for w in words
            if e["t0"] - 3 <= w["s"] <= e["t1"] + 1
        ]
    batches, cur = [], []
    for e in keep:
        if len(cur) >= per and e["shot"] != cur[-1]["shot"]:
            batches.append(cur)
            cur = []
        cur.append(e)
    if cur:
        batches.append(cur)
    for k, b in enumerate(batches):
        json.dump(b, open(out / f"micro_batch{k}.json", "w", encoding="utf-8"), ensure_ascii=False)
    print("events", len(keep), "batches", [len(b) for b in batches])


if __name__ == "__main__":
    main()
