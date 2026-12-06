# -*- coding: utf-8 -*-
"""Prepare review batches for vision subagents (CPU only).

Usage: python -I prep_review.py <video> <analysis_dir> <out_dir> <ids.json>
                                [--batches 6] [--prefix rev]
ids.json: list of shot ids to review.
Creates out_dir/hires/s{id}_{a|b|c}.jpg (long side 960), out_dir/rows/shot{id:04d}.jpg (row of
up to 3 tiles, long side 640), out_dir/{prefix}_batch{k}.json with shot meta + transcript.
fps comes from the video (ffprobe), else analysis_dir/video_meta.json, else cuts.json; the a/b/c
frames are the ones shot_frames.py picks, grabbed with a mid-frame seek so each hires image is
exactly that frame.
Speaker labels in the transcript: analysis_dir/speakers.json {"0": "NATE", "1": "STEVEN"}, the
same file build_transcript.py / stats_edit.py read (keys = the spk ids in words.json). An optional
analysis_dir/speaker_names.json overrides it when the review sheets need other labels, e.g.
{"0": "NATE(guest)", "1": "STEVEN(host)"}. With neither file, or for an id the file does not
list, the label is SPK0, SPK1, ...
"""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import videometa  # noqa: E402

HIRES_LONG, ROW_LONG = 960, 640
NAMES_FILES = ("speaker_names.json", "speakers.json")  # first one found wins


def load_names(analysis_dir):
    """{spk id as str: label} from <analysis_dir>/speaker_names.json, else speakers.json; {} with
    neither file.
    """
    for name in NAMES_FILES:
        p = Path(analysis_dir) / name
        if p.exists():
            with open(p, encoding="utf-8") as f:
                return {str(k): str(v) for k, v in json.load(f).items()}
    return {}


def speaker_label(names, spk):
    """Label for diarization speaker `spk`: its name in the names file, else SPK<id>."""
    return names.get(str(spk), f"SPK{spk}")


def grab(video, ss, out, scale):
    """One frame: the first one decoded after the seek point `ss` (see Rate.seek_s)."""
    if out.exists():
        return
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-v",
            "error",
            "-ss",
            f"{ss:.5f}",
            "-i",
            video,
            "-frames:v",
            "1",
            "-vf",
            scale,
            "-q:v",
            "3",
            str(out),
        ],
        check=True,
        timeout=120,
    )


def fmt(t):
    m, s = divmod(t, 60)
    h, m = divmod(int(m), 60)
    return f"{h}:{m:02d}:{s:05.2f}"


def main():
    video, d, out = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    ids = json.load(open(sys.argv[4]))
    nb = int(sys.argv[sys.argv.index("--batches") + 1]) if "--batches" in sys.argv else 6
    prefix = sys.argv[sys.argv.index("--prefix") + 1] if "--prefix" in sys.argv else "rev"
    meta, src = videometa.load_meta(video=video, analysis_dir=d)
    cuts_fps = json.load(open(d / "cuts.json"))["fps"] if (d / "cuts.json").exists() else None
    rate = videometa.resolve_rate(meta, src, cuts_fps=cuts_fps)
    # long side 960: "scale=960:-2" for landscape (what it always was), "-2:960" for portrait
    portrait = bool(meta and meta["portrait"])
    scale = f"scale=-2:{HIRES_LONG}" if portrait else f"scale={HIRES_LONG}:-2"
    shots = {s["id"]: s for s in json.load(open(d / "shots.json"))}
    words = json.load(open(d / "words.json", encoding="utf-8"))
    names = load_names(d)
    if not names:
        print(f"no speakers.json in {d}: speakers are labelled SPK0, SPK1, ...", flush=True)
    (out / "hires").mkdir(parents=True, exist_ok=True)
    (out / "rows").mkdir(parents=True, exist_ok=True)
    jobs = []
    for i in ids:
        s = shots[i]
        frames = videometa.shot_keyframes(s["f0"], s["f1"], rate)
        pts = {k: rate.t(f) for k, f in frames.items()}
        s["_pts"] = pts
        for k, f in frames.items():
            jobs.append((rate.seek_s(f), out / "hires" / f"s{i:04d}_{k}.jpg"))
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(lambda j: grab(video, *j, scale), jobs))
    metas = []
    for i in ids:
        s = shots[i]
        tiles = []
        for k in ("a", "b", "c"):
            if k not in s["_pts"]:
                continue
            img = cv2.imread(str(out / "hires" / f"s{i:04d}_{k}.jpg"))
            size = videometa.fit_long_side(img.shape[1], img.shape[0], ROW_LONG)
            img = cv2.resize(img, size, interpolation=cv2.INTER_AREA)
            bar = np.zeros((22, size[0], 3), np.uint8)
            cv2.putText(
                bar,
                f"shot {i} frame {k} @ {fmt(s['_pts'][k])}",
                (4, 16),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                (255, 255, 255),
                1,
                cv2.LINE_AA,
            )
            tiles.append(np.vstack([bar, img]))
        cv2.imwrite(
            str(out / "rows" / f"shot{i:04d}.jpg"), np.hstack(tiles), [cv2.IMWRITE_JPEG_QUALITY, 88]
        )
        # transcript during the shot (+-1s context marked)
        seg = []
        cur = None
        for w in words:
            if w["e"] < s["start"] - 1.0 or w["s"] > s["end"] + 1.0:
                continue
            inside = w["e"] > s["start"] and w["s"] < s["end"]
            tag = speaker_label(names, w["spk"])
            key = (tag, inside)
            if cur and cur[0] == key:
                cur[1].append(w["w"])
            else:
                cur = [key, [w["w"]]]
                seg.append(cur)
        speech = " ".join(
            ("" if k[1] else "(context) ") + k[0] + ": " + " ".join(ws) for k, ws in seg
        )
        metas.append(
            {
                "id": i,
                "start": fmt(s["start"]),
                "end": fmt(s["end"]),
                "dur_s": s["dur"],
                "row_image": str(out / "rows" / f"shot{i:04d}.jpg").replace("\\", "/"),
                "hires": {
                    k: str(out / "hires" / f"s{i:04d}_{k}.jpg").replace("\\", "/")
                    for k in s["_pts"]
                },
                "speech": speech,
            }
        )
    per = (len(metas) + nb - 1) // nb
    for k in range(nb):
        chunk = metas[k * per : (k + 1) * per]
        if chunk:
            json.dump(
                chunk,
                open(out / f"{prefix}_batch{k}.json", "w", encoding="utf-8"),
                ensure_ascii=False,
                indent=1,
            )
    print("prepared", len(metas), "shots in", nb, "batches")


if __name__ == "__main__":
    main()
