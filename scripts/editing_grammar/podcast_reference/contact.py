# -*- coding: utf-8 -*-
"""Contact sheet from images with labels.

Usage:
  python -I contact.py <out.jpg> <cols> <tile_w> <img1>[::label] <img2>[::label] ...
  python -I contact.py <out.jpg> <cols> <tile_w> --fps1 <fps1_dir> <t0> <t1> <step>
  python -I contact.py <out.jpg> <cols> <tile_w> --video <video> <t0> <t1> <step>

tile_w is the tile width; the tile height follows the image / video aspect ratio.
--split N (any of the three forms, anywhere on the command line): more than N tiles are
  written as several sheets of at most N tiles, named <out stem>_001.jpg, _002.jpg, ... next
  to <out.jpg>, which itself is then not written. N tiles or fewer: one sheet, <out.jpg>.
--video: frames taken straight from the video by frame number. For t = t0, t0 + step, ... <= t1
  it shows the frame on screen at t (frame floor(t * fps), fps from ffprobe) and labels the tile
  with that frame's real time (frame / fps, 2 decimals) and its number, e.g. "0.80s f24".
  Made for stepping in on a moment: step 1, then 0.2, then 0.1 (1 / 5 / 10 frames per second).
--fps1: reads the 1 fps JPEGs of extract_features.py, whose pictures are about half a second
  later than their label (see README); use --video when the exact time matters.
"""

import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import videometa  # noqa: E402


def tile(img, label, tw):
    h = int(img.shape[0] * tw / img.shape[1])
    img = cv2.resize(img, (tw, h), interpolation=cv2.INTER_AREA)
    bar = np.zeros((20, tw, 3), np.uint8)
    cv2.putText(
        bar, label[:60], (3, 15), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA
    )
    return np.vstack([bar, img])


def video_tiles(video, t0, t1, step, tw):
    meta = videometa.probe(video)
    rate = videometa.rate_of(meta, "video")
    if meta["vfr"]:
        print(
            "WARNING: variable frame rate, the times on the tiles are frame / average fps",
            file=sys.stderr,
        )
    frames = videometa.sample_frames(t0, t1, step, rate, meta["nb_frames"])
    if not frames:
        sys.exit("contact: no frame in that range")
    th = max(1, int(meta["height"] * tw / meta["width"]))
    lo, hi = frames[0], frames[-1]
    # seek to the middle of the frame before `lo` and keep the source timing: the first frame
    # that comes out is exactly frame `lo`, then one output frame per source frame
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-v",
        "error",
        "-ss",
        f"{max(0.0, rate.t(lo - 0.5)):.5f}",
        "-i",
        video,
        "-fps_mode",
        "passthrough",
        "-frames:v",
        str(hi - lo + 1),
        "-vf",
        f"scale={tw}:{th}:flags=area",
        "-pix_fmt",
        "bgr24",
        "-f",
        "rawvideo",
        "-",
    ]
    want = set(frames)
    got = {}
    fsz = tw * th * 3
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=fsz * 8)
    f = lo
    while f <= hi:
        buf = p.stdout.read(fsz)
        if len(buf) < fsz:
            break
        if f in want:
            got[f] = np.frombuffer(buf, np.uint8).reshape(th, tw, 3)
        f += 1
    p.stdout.close()
    p.wait()
    missing = [f for f in frames if f not in got]
    if missing:
        print(f"WARNING: {len(missing)} frames not decoded (first {missing[0]})", file=sys.stderr)
    return [tile(got[f], f"{rate.t(f):.2f}s f{f}", tw) for f in frames if f in got]


def split_outputs(out, n_tiles, split=None):
    """[(file name, first tile, end tile)]: which tiles go on which sheet.

    No --split, or n_tiles <= split: one sheet with the name as given. Otherwise sheets of at
    most `split` tiles named <stem>_001<suffix>, <stem>_002<suffix>, ... in the same folder.
    """
    if split is None or n_tiles <= split:
        return [(str(out), 0, n_tiles)]
    if split < 1:
        raise ValueError("--split needs a positive number of tiles per sheet")
    out = str(out)
    ext = Path(out).suffix
    base = out[: len(out) - len(ext)]  # cut by hand: keeps the path spelled as it was given
    return [
        (f"{base}_{k + 1:03d}{ext}", i, min(i + split, n_tiles))
        for k, i in enumerate(range(0, n_tiles, split))
    ]


def main():
    split = None
    if "--split" in sys.argv:
        i = sys.argv.index("--split")
        split = int(sys.argv[i + 1])
        del sys.argv[i : i + 2]
        if split < 1:
            sys.exit("contact: --split needs a positive number of tiles per sheet")
    out, cols, tw = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    if sys.argv[4] == "--video":
        tiles = video_tiles(sys.argv[5], sys.argv[6], sys.argv[7], sys.argv[8], tw)
    else:
        items = []
        if sys.argv[4] == "--fps1":
            d = Path(sys.argv[5])
            t0, t1, st = float(sys.argv[6]), float(sys.argv[7]), float(sys.argv[8])
            t = t0
            while t <= t1:
                sec = int(t)
                m, s = divmod(sec, 60)
                h, m = divmod(m, 60)
                items.append((d / f"{sec + 1:05d}.jpg", f"{h}:{m:02d}:{s:02d}"))
                t += st
        else:
            for a in sys.argv[4:]:
                p, _, lab = a.partition("::")
                items.append((Path(p), lab or Path(p).stem))
        imgs = [cv2.imread(str(p)) for p, _ in items]
        # an unreadable image becomes a black tile shaped like the others (16:9 if none loads)
        ref = next((im for im in imgs if im is not None), None)
        blank = np.zeros((270, 480, 3), np.uint8) if ref is None else np.zeros_like(ref)
        tiles = [
            tile(blank if im is None else im, label, tw) for im, (_, label) in zip(imgs, items)
        ]
    th = max(t.shape[0] for t in tiles)
    tiles = [
        np.vstack([t, np.zeros((th - t.shape[0], tw, 3), np.uint8)]) if t.shape[0] < th else t
        for t in tiles
    ]
    for name, a, b in split_outputs(out, len(tiles), split):
        part = tiles[a:b]
        rows = []
        for i in range(0, len(part), cols):
            r = part[i : i + cols]
            r += [np.zeros_like(tiles[0])] * (cols - len(r))
            rows.append(np.hstack(r))
        cv2.imwrite(name, np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 85])
        print(name, len(part))


if __name__ == "__main__":
    main()
