# -*- coding: utf-8 -*-
"""Find the cold-open / host-ask boundaries of a DOAC-style episode and write A/segments.json.

The host's ask ("before this episode starts ... a small favour ... subscribe") follows the cold
open; the "Intro" chapter ends with the intro sting, where the conversation starts.
cold_open_end = start of the shot that contains the first ask sentence; host_ask_end = end of the
"Intro" chapter (snapped to the nearest cut).

Usage: python -I find_segments.py <episode_dir>
Prints the ask sentence so the boundary can be checked by eye.
Stops (exit 1) when meta.json has no chapter titled "Intro" or no ask sentence is found: such
a video (a single speaker, an explainer) gets a hand-written segments.json, see the README.
"""

import json
import re
import sys
from pathlib import Path

ASK = re.compile(r"before (this|the) (episode|conversation) (starts|begins)|small favou?r", re.I)


def main():
    ep = Path(sys.argv[1])
    A = ep / "analysis"
    meta = json.load(open(ep / "meta.json", encoding="utf-8"))
    intro = next((c for c in meta["chapters"] if c["title"].strip().lower() == "intro"), None)
    if intro is None:
        sys.exit(
            'find_segments: no chapter titled "Intro" in meta.json (this script looks for that '
            "chapter and for the host's ask to subscribe, as DOAC episodes have); for a "
            "single-speaker or explainer video write analysis/segments.json by hand instead, "
            "see the README section on single-speaker videos."
        )
    shots = json.load(open(A / "shots.json"))
    sents = json.load(open(A / "sentences.json", encoding="utf-8"))
    ask = next(
        (s for s in sents if s["s"] < intro["end_time"] + 30 and ASK.search(s["text"])), None
    )
    if ask is None:
        sys.exit("no ask sentence found in the intro: set segments.json by hand")
    start = max((s for s in shots if s["start"] <= ask["s"] + 0.05), key=lambda s: s["start"])
    end = min(shots, key=lambda s: abs(s["start"] - intro["end_time"]))
    seg = {
        "cold_open_end": round(start["start"], 3),
        "host_ask_end": round(end["start"], 3),
        "ask_sentence": {"s": ask["s"], "spk": ask["spk"], "text": ask["text"][:120]},
        "intro_chapter_end": intro["end_time"],
    }
    json.dump(seg, open(A / "segments.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps(seg, ensure_ascii=False))


if __name__ == "__main__":
    main()
