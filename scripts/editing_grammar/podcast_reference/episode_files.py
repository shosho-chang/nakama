# -*- coding: utf-8 -*-
"""Per-episode files that must exist before the merge and statistics steps: segments.json and
speakers.json.

build_transcript.py, stats_timing.py, stats_edit.py and audio_summary.py used to fall back to the
values of the main sample (DOAC Nate Soares) when these files were missing, so any other video
silently got Nate's cold-open boundaries (106 s / 131 s) and Nate's speaker names. Now a missing
file stops the script with instructions. The main-sample values are used only when asked for:
  --doac-nate-segments   cold_open_end 106.0, host_ask_end 131.0
  --doac-nate-speakers   {"0": "NATE", "1": "STEVEN"}
A file that exists always wins over the flag.

Not a CLI. Import it the way videometa.py is imported (sys.path.insert first, see README).
"""

import json
import sys
from pathlib import Path

SEGMENTS_FILE = "segments.json"
SPEAKERS_FILE = "speakers.json"
SEGMENTS_FLAG = "--doac-nate-segments"
SPEAKERS_FLAG = "--doac-nate-speakers"
NATE_SEGMENTS = {"cold_open_end": 106.0, "host_ask_end": 131.0}
NATE_SPEAKERS = {"0": "NATE", "1": "STEVEN"}

SEGMENTS_HELP = """\
{problem}: {path}
The segment statistics need the two intro boundaries of THIS video, in seconds:
  {{"cold_open_end": 104.5, "host_ask_end": 129.0}}
    cold_open_end  where the cold open (teaser montage) ends
    host_ask_end   where the host's opening ask ends and the conversation starts
    (a video without that part: give both the same value; 0 and 0 = no intro at all)
How to get it:
  - a DOAC-style episode (the host asks viewers to subscribe after the cold open):
      python -I find_segments.py <episode_dir>
  - anything else: write the file by hand from the shot list.
Only for the main sample (DOAC Nate Soares), {flag} uses the built-in 106.0 / 131.0."""

SPEAKERS_HELP = """\
{problem}: {path}
Speaker names for the diarization ids in words.json are needed, 0 = guest, 1 = host:
  {{"0": "MICHAEL", "1": "STEVEN"}}
assign_speakers.py orders speakers by talk time, so 0 is usually the guest; check a line you know
before writing the file. build_transcript.py writes these names into shots_annotated.json and
stats_edit.py looks them up there, so both must read the same file.
Only for the main sample (DOAC Nate Soares), {flag} uses the built-in NATE / STEVEN."""


def pop_flag(argv, flag):
    """Remove every `flag` from argv in place (so positional arguments keep their index); True
    when it was there.
    """
    found = flag in argv
    while flag in argv:
        argv.remove(flag)
    return found


def _note(msg):
    print(msg, file=sys.stderr, flush=True)


def load_segments(analysis_dir, use_nate=False, note=_note):
    """{"cold_open_end": s, "host_ask_end": s, ...} from <analysis_dir>/segments.json.

    No file: the main-sample values when use_nate (--doac-nate-segments), else SystemExit with
    the format and how to produce the file.
    """
    path = Path(analysis_dir) / SEGMENTS_FILE
    if path.exists():
        with open(path, encoding="utf-8") as f:
            seg = json.load(f)
        if not isinstance(seg, dict) or not all(
            isinstance(seg.get(k), (int, float)) for k in NATE_SEGMENTS
        ):
            raise SystemExit(
                SEGMENTS_HELP.format(
                    problem="segments.json lacks a numeric cold_open_end / host_ask_end",
                    path=path,
                    flag=SEGMENTS_FLAG,
                )
            )
        if use_nate:
            note(f"{SEGMENTS_FLAG} ignored: using {path}")
        return seg
    if use_nate:
        note(f"{SEGMENTS_FLAG}: using the DOAC Nate Soares boundaries {NATE_SEGMENTS}")
        return dict(NATE_SEGMENTS)
    raise SystemExit(
        SEGMENTS_HELP.format(problem="missing segments.json", path=path, flag=SEGMENTS_FLAG)
    )


def load_speakers(analysis_dir, use_nate=False, note=_note):
    """{"0": name, "1": name} from <analysis_dir>/speakers.json.

    No file: NATE / STEVEN when use_nate (--doac-nate-speakers), else SystemExit with the format.
    """
    path = Path(analysis_dir) / SPEAKERS_FILE
    if path.exists():
        with open(path, encoding="utf-8") as f:
            names = json.load(f)
        if not isinstance(names, dict) or not all(
            isinstance(names.get(k), str) for k in ("0", "1")
        ):
            raise SystemExit(
                SPEAKERS_HELP.format(
                    problem='speakers.json lacks a name for "0" / "1"',
                    path=path,
                    flag=SPEAKERS_FLAG,
                )
            )
        if use_nate:
            note(f"{SPEAKERS_FLAG} ignored: using {path}")
        return names
    if use_nate:
        note(f"{SPEAKERS_FLAG}: using the DOAC Nate Soares names {NATE_SPEAKERS}")
        return dict(NATE_SPEAKERS)
    raise SystemExit(
        SPEAKERS_HELP.format(problem="missing speakers.json", path=path, flag=SPEAKERS_FLAG)
    )
