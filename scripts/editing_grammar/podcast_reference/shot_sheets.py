# -*- coding: utf-8 -*-
"""Shot sheets for classifying every shot of an explainer video, and the check of what the vision
subagents hand back.

Usage:
  python -I shot_sheets.py <A> <out_dir> [--per 20] [--tile 240]
  python -I shot_sheets.py --check <A> <review_dir>

Sheets: needs only <A>/shots.json and <A>/shotframes/ (shot_frames.py). One sheet per batch of
--per shots, one row per shot. The row head says "#id", "start-end" in seconds and the length;
then the frames the shot has, in fixed columns a | b | c (start, middle, end). A shot shorter
than 3/4 s has only b: its a and c cells stay empty. The strip above each frame repeats
"<id><letter>". --tile is the long side of one frame on the sheet (16:9 -> 240x135,
9:16 -> 135x240). Rows are stacked top to bottom; a stack taller than MAX_SHEET_H px is
cut into blocks of rows placed side by side (read down the first block, then the next),
because the image reader the agents use shrinks anything taller.
Writes, with k counting from 0:
  <out_dir>/sheet_{k:02d}.jpg
  <out_dir>/batch{k}.json  {batch, sheet, answer, shots: [{id, start, end, dur, frames, speech?}]}
      frames  the letters the shot has, e.g. ["a", "b", "c"] or ["b"]
      answer  the file the subagent is to write: <out_dir>/out_batch{k}.yaml
      speech  the words spoken during the shot (words overlapping it), only when
              <A>/words.json exists
A frame file that shots.json lists but shotframes/ lacks stops the script: a black tile would be
classified as if it were the picture.

--check: reads <review_dir>/out_batch{k}.yaml (each a YAML list of records, see the brief) and
<A>/shots.json. Rules: every record is a mapping with `shot` (integer); every shot id of
shots.json appears exactly once; layout, host, text_amount, motion, confidence take a value from
the lists below; continues_prev is true / false; elements is a list; description_zh is a
non-empty string. Prints what is missing, duplicated, not in shots.json or not a legal value.
All good: exit 0 and <review_dir>/explainer_shots.json is written (all records, ordered by shot,
each with start / end / dur from shots.json). Otherwise exit 1 and nothing is written.
The check itself needs neither OpenCV nor the video.
"""

import json
import re
import sys
from pathlib import Path

# Legal values of a record. They must stay the same as in the brief the subagents work from:
#   .claude/skills/editing-grammar/references/brief-explainer-shots.md
# Change both together.
LAYOUTS = (
    "host_full",
    "canvas_pip",
    "graphic_full",
    "screen_recording",
    "stock",
    "archival",
    "split",
    "other",
)
HOSTS = ("full", "pip", "none")
TEXT_AMOUNTS = ("none", "word", "line", "multi", "dense")
MOTIONS = ("static", "builds", "animated", "camera", "unknown")
CONFIDENCES = ("high", "mid", "low")
ENUM_FIELDS = {
    "layout": LAYOUTS,
    "host": HOSTS,
    "text_amount": TEXT_AMOUNTS,
    "motion": MOTIONS,
    "confidence": CONFIDENCES,
}

PER, TILE = 20, 240
HEAD_W, STRIP_H = 150, 16  # row head and the strip above each frame, px
# The reader the agents look at sheets with shows at most 2576 px on the long side (measured
# 2026-12-06: an 870x3020 sheet came back as 742x2576, a 555x5120 one as 279x2576, its
# frames too small to read). Taller stacks of rows are cut into side-by-side blocks.
MAX_SHEET_H = 2576
BLOCK_GAP = 8  # px between two blocks of rows
MERGED = "explainer_shots.json"
ANSWER = re.compile(r"out_batch(\d+)\.ya?ml$")


# ---------------------------------------------------------------- sheets


def batches(shots, per):
    """Shots in order, `per` to a batch."""
    if per < 1:
        raise ValueError("--per needs a positive number of shots")
    return [shots[i : i + per] for i in range(0, len(shots), per)]


def block_layout(n_rows, row_h, max_h=MAX_SHEET_H):
    """(blocks, rows per block) for n_rows rows of row_h px: as few side-by-side blocks as keep
    every block within max_h (one row per block when a single row is already taller).
    """
    fit = max(1, max_h // row_h)
    blocks = -(-n_rows // fit)
    return blocks, -(-n_rows // blocks)


def shot_speech(words, start, end):
    """The words overlapping [start, end), joined. A word that straddles a cut is in both shots."""
    return " ".join(w["w"].strip() for w in words if w["e"] > start and w["s"] < end)


def batch_record(k, chunk, out, words=None):
    """What batch{k}.json holds."""
    shots = []
    for s in chunk:
        rec = {
            "id": s["id"],
            "start": s["start"],
            "end": s["end"],
            "dur": s["dur"],
            "frames": [x for x in "abc" if x in s["frames"]],
        }
        if words is not None:
            rec["speech"] = shot_speech(words, s["start"], s["end"])
        shots.append(rec)
    out = Path(out)
    return {
        "batch": k,
        "sheet": (out / f"sheet_{k:02d}.jpg").as_posix(),
        "answer": (out / f"out_batch{k}.yaml").as_posix(),
        "shots": shots,
    }


def make_sheets(A, out, per=PER, tile=TILE):
    import cv2
    import numpy as np

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import videometa

    A, out = Path(A), Path(out)
    with open(A / "shots.json") as f:
        shots = json.load(f)
    if not shots:
        sys.exit(f"shot_sheets: {A / 'shots.json'} has no shot")
    fdir = A / "shotframes"
    lost = [n for s in shots for n in s["frames"].values() if not (fdir / n).exists()]
    if lost:
        sys.exit(
            f"shot_sheets: {len(lost)} frame files listed in shots.json are not in {fdir} "
            f"(first: {lost[0]}). Run shot_frames.py again; on Windows it writes nothing when the "
            "analysis folder has non-ASCII characters in its path."
        )
    words = None
    if (A / "words.json").exists():
        with open(A / "words.json", encoding="utf-8") as f:
            words = json.load(f)
    out.mkdir(parents=True, exist_ok=True)
    first = cv2.imread(str(fdir / shots[0]["frames"]["b"]))
    if first is None:
        sys.exit(f"shot_sheets: cannot read {fdir / shots[0]['frames']['b']}")
    tw, th = videometa.fit_long_side(first.shape[1], first.shape[0], tile)
    font = cv2.FONT_HERSHEY_SIMPLEX
    size = shape = None
    parts = batches(shots, per)
    for k, chunk in enumerate(parts):
        rows = []
        for s in chunk:
            head = np.zeros((STRIP_H + th, HEAD_W, 3), np.uint8)
            cv2.putText(head, f"#{s['id']}", (6, 24), font, 0.62, (0, 255, 255), 1, cv2.LINE_AA)
            span = f"{s['start']:.2f}-{s['end']:.2f}"
            cv2.putText(head, span, (6, 46), font, 0.42, (255, 255, 255), 1, cv2.LINE_AA)
            cv2.putText(
                head, f"{s['dur']:.2f}s", (6, 64), font, 0.42, (255, 255, 255), 1, cv2.LINE_AA
            )
            cells = [head]
            for x in "abc":
                cell = np.full((STRIP_H + th, tw, 3), 32, np.uint8)
                if x in s["frames"]:
                    im = cv2.imread(str(fdir / s["frames"][x]))
                    if im is None:
                        sys.exit(f"shot_sheets: cannot read {fdir / s['frames'][x]}")
                    cell[:STRIP_H] = 0
                    cv2.putText(
                        cell,
                        f"{s['id']}{x}",
                        (4, 12),
                        font,
                        0.4,
                        (0, 255, 255),
                        1,
                        cv2.LINE_AA,
                    )
                    cell[STRIP_H:] = cv2.resize(im, (tw, th), interpolation=cv2.INTER_AREA)
                cells.append(cell)
            row = np.hstack(cells)
            row[-1] = 96  # a line between rows
            rows.append(row)
        n_blocks, per_block = block_layout(len(rows), rows[0].shape[0])
        blank = np.zeros_like(rows[0])
        gap = np.full((per_block * rows[0].shape[0], BLOCK_GAP, 3), 96, np.uint8)
        blocks = []
        for b in range(n_blocks):
            part = rows[b * per_block : (b + 1) * per_block]
            part += [blank] * (per_block - len(part))
            blocks += [np.vstack(part), gap]
        sheet = np.hstack(blocks[:-1])
        if k == 0:
            size, shape = (sheet.shape[1], sheet.shape[0]), (n_blocks, per_block)
        rec = batch_record(k, chunk, out, words)
        if not cv2.imwrite(rec["sheet"], sheet, [cv2.IMWRITE_JPEG_QUALITY, 88]):
            sys.exit(
                f"shot_sheets: could not write {rec['sheet']} (OpenCV on Windows cannot write to "
                "a path with non-ASCII characters)"
            )
        with open(out / f"batch{k}.json", "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, indent=1)
    one = sum(1 for s in shots if len(s["frames"]) == 1)
    print(
        f"shots {len(shots)} ({one} with only the middle frame) sheets {len(parts)} "
        f"(up to {per} shots each) frame {tw}x{th} first sheet {size[0]}x{size[1]} px "
        f"({shape[0]} block{'s' if shape[0] > 1 else ''} of {shape[1]} rows) "
        f"speech {'yes' if words is not None else 'no (no words.json)'} -> {out.as_posix()}"
    )


# ---------------------------------------------------------------- check


def record_errors(rec):
    """What is wrong with one record's fields (the `shot` key is checked by the caller)."""
    errs = []
    for field, legal in ENUM_FIELDS.items():
        if field not in rec:
            errs.append(f"{field} is missing")
        elif rec[field] is None:
            errs.append(f"{field} is empty; it has to be one of {', '.join(legal)}")
        elif not isinstance(rec[field], str) or rec[field] not in legal:
            errs.append(f"{field} {rec[field]!r} is not one of {', '.join(legal)}")
    if "continues_prev" not in rec:
        errs.append("continues_prev is missing")
    elif not isinstance(rec["continues_prev"], bool):
        errs.append(f"continues_prev must be true or false, got {rec['continues_prev']!r}")
    if "elements" not in rec:
        errs.append("elements is missing")
    elif not isinstance(rec["elements"], list):
        errs.append(f"elements must be a list ([] when there is none), got {rec['elements']!r}")
    if "description_zh" not in rec:
        errs.append("description_zh is missing")
    elif not isinstance(rec["description_zh"], str) or not rec["description_zh"].strip():
        errs.append(f"description_zh must be a sentence, got {rec['description_zh']!r}")
    return errs


def check_records(answers, shot_ids):
    """answers: [(file name, parsed YAML)]; shot_ids: the ids of shots.json.

    Returns (problems, records): problems is {structure, invalid, duplicate, unknown, missing},
    each a list (missing: shot ids, the others: messages); records is {shot id: its first
    record}. The answers are good when every list is empty.
    """
    ids = list(shot_ids)
    known = set(ids)
    structure, invalid, unknown = [], [], []
    seen, records = {}, {}
    for name, data in answers:
        if not isinstance(data, list):
            structure.append(
                f"{name}: the file must be a YAML list of records, got {type(data).__name__}"
            )
            continue
        for n, rec in enumerate(data, 1):
            where = f"{name} #{n}"
            if not isinstance(rec, dict):
                structure.append(f"{where}: not a mapping but {type(rec).__name__}")
                continue
            if "shot" not in rec:
                structure.append(f"{where}: no `shot` key (keys: {', '.join(map(str, rec))})")
                continue
            shot = rec["shot"]
            if isinstance(shot, bool) or not isinstance(shot, int):
                structure.append(f"{where}: shot must be an integer, got {shot!r}")
                continue
            where = f"{where} (shot {shot})"
            seen.setdefault(shot, []).append(where)
            if shot not in known:
                unknown.append(f"{where}: shots.json has no shot {shot}")
                continue
            invalid += [f"{where}: {e}" for e in record_errors(rec)]
            records.setdefault(shot, rec)
    duplicate = [f"shot {s}: {'; '.join(w)}" for s, w in sorted(seen.items()) if len(w) > 1]
    missing = [i for i in ids if i not in seen]
    problems = {
        "structure": structure,
        "invalid": invalid,
        "duplicate": duplicate,
        "unknown": unknown,
        "missing": missing,
    }
    return problems, records


def merge(records, shots):
    """One list ordered by shot, each record with start / end / dur from shots.json."""
    own = ("shot", "start", "end", "dur")
    return [
        {
            "shot": s["id"],
            "start": s["start"],
            "end": s["end"],
            "dur": s["dur"],
            **{k: v for k, v in records[s["id"]].items() if k not in own},
        }
        for s in sorted(shots, key=lambda s: s["id"])
    ]


def id_ranges(ids):
    """[3, 4, 5, 9] -> "3-5, 9"."""
    out, run = [], []
    for i in sorted(ids):
        if run and i == run[-1] + 1:
            run.append(i)
        else:
            if run:
                out.append(run)
            run = [i]
    if run:
        out.append(run)
    return ", ".join(str(r[0]) if len(r) == 1 else f"{r[0]}-{r[-1]}" for r in out)


def load_answers(review_dir):
    """[(file name, parsed YAML or the parse error)] for out_batch{k}.yaml, ordered by k."""
    import yaml

    files = sorted(
        (p for p in Path(review_dir).iterdir() if ANSWER.match(p.name)),
        key=lambda p: int(ANSWER.match(p.name).group(1)),
    )
    answers, broken = [], []
    for p in files:
        try:
            with open(p, encoding="utf-8") as f:
                answers.append((p.name, yaml.safe_load(f)))
        except (yaml.YAMLError, UnicodeDecodeError) as e:
            broken.append(f"{p.name}: cannot be read as YAML: {str(e).splitlines()[0]}")
    return answers, broken


def check(A, review_dir):
    A, review_dir = Path(A), Path(review_dir)
    with open(A / "shots.json") as f:
        shots = json.load(f)
    if not review_dir.is_dir():
        sys.exit(f"shot_sheets --check: no folder {review_dir}")
    answers, broken = load_answers(review_dir)
    if not answers and not broken:
        sys.exit(f"shot_sheets --check: no out_batch{{k}}.yaml in {review_dir}")
    problems, records = check_records(answers, [s["id"] for s in shots])
    problems["structure"] = broken + problems["structure"]
    n_rec = sum(len(d) for _, d in answers if isinstance(d, list))
    print(
        f"{len(answers) + len(broken)} answer files, {n_rec} records, "
        f"{len(shots)} shots in shots.json"
    )
    titles = {
        "structure": "UNREADABLE (file or record cannot be used)",
        "missing": "MISSING (shots without a record)",
        "duplicate": "DUPLICATE (shots with more than one record)",
        "unknown": "NOT IN shots.json",
        "invalid": "INVALID VALUE",
    }
    bad = False
    for key, title in titles.items():
        items = problems[key]
        if not items:
            continue
        bad = True
        if key == "missing":
            print(f"{title}: {len(items)}: {id_ranges(items)}")
        else:
            print(f"{title}: {len(items)}")
            for line in items:
                print("  " + line)
    merged = review_dir / MERGED
    if bad:
        stale = f" The {MERGED} already there is from an earlier check." if merged.exists() else ""
        print(f"FAILED: {MERGED} not written. Have the listed shots redone and check again.{stale}")
        sys.exit(1)
    with open(merged, "w", encoding="utf-8") as f:
        json.dump(merge(records, shots), f, ensure_ascii=False, indent=1)
    by = {}
    for r in records.values():
        by[r["layout"]] = by.get(r["layout"], 0) + 1
    print(f"OK: {len(shots)} shots, one record each -> {merged.as_posix()}")
    print("layout:", ", ".join(f"{k} {by[k]}" for k in LAYOUTS if k in by))


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    argv = sys.argv[1:]
    if argv[:1] == ["--check"]:
        if len(argv) != 3:
            sys.exit(__doc__)
        check(argv[1], argv[2])
        return

    def opt(name, default):
        if name not in argv:
            return default
        i = argv.index(name)
        val = int(argv[i + 1])
        del argv[i : i + 2]
        return val

    per, tile = opt("--per", PER), opt("--tile", TILE)
    if len(argv) != 2 or per < 1 or tile < 16:
        sys.exit(__doc__)
    make_sheets(argv[0], argv[1], per, tile)


if __name__ == "__main__":
    main()
