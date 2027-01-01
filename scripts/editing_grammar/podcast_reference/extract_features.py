# -*- coding: utf-8 -*-
"""Single decode pass: native-fps RGB thumbnails (npy, long side 64) + 1 fps JPEGs (long side 384).

Usage: python -I extract_features.py <video> <out_dir>
Frame rate and size come from the video (ffprobe) and are written to out_dir/video_meta.json;
every later step takes its fps from there. Sizes follow the aspect ratio:
16:9 -> 64x36 and 384x216, 9:16 -> 36x64 and 216x384.
Outputs: out_dir/video_meta.json
         out_dir/thumbs64.npy (N,H,W,3 uint8; one row per decoded frame)
         out_dir/fps1/%05d.jpg
"""

import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import videometa  # noqa: E402

THUMB_LONG = 64  # the "64" in thumbs64.npy
FPS1_LONG = 384


def main():
    video, out_dir = sys.argv[1], Path(sys.argv[2])
    meta = videometa.probe(video)
    W, H = videometa.fit_long_side(meta["width"], meta["height"], THUMB_LONG)
    W1, H1 = videometa.fit_long_side(meta["width"], meta["height"], FPS1_LONG)
    (out_dir / "fps1").mkdir(parents=True, exist_ok=True)
    videometa.write_meta(out_dir, meta)
    print(
        f"video {meta['width']}x{meta['height']} {meta['orientation']} "
        f"fps {meta['fps_num']}/{meta['fps_den']} = {meta['fps']:.6g} frames {meta['nb_frames']} "
        f"-> thumbs {W}x{H}, fps1 {W1}x{H1}",
        flush=True,
    )
    if meta["vfr"]:
        print(
            f"WARNING: variable frame rate (r {meta['r_frame_rate']}, avg "
            f"{meta['avg_frame_rate']}): frame index / fps is only approximately the time",
            file=sys.stderr,
            flush=True,
        )
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-v",
        "error",
        "-i",
        video,
        "-filter_complex",
        f"[0:v]split=2[a][b];[a]scale={W}:{H}:flags=area,format=rgb24[o1];"
        f"[b]fps=1,scale={W1}:{H1}[o2]",
        "-map",
        "[o1]",
        "-f",
        "rawvideo",
        "pipe:1",
        "-map",
        "[o2]",
        "-q:v",
        "3",
        str(out_dir / "fps1" / "%05d.jpg"),
    ]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=10**8)
    fsz = W * H * 3
    chunks = []
    n = 0
    while True:
        buf = p.stdout.read(fsz * 2400)
        if not buf:
            break
        k = len(buf) // fsz
        chunks.append(np.frombuffer(buf[: k * fsz], dtype=np.uint8).reshape(k, H, W, 3))
        n += k
        if n % 24000 < 2400:
            print("frames", n, flush=True)
    rc = p.wait()
    if rc != 0:
        print(f"WARNING: ffmpeg exited with {rc}", file=sys.stderr, flush=True)
    arr = np.concatenate(chunks)
    np.save(out_dir / "thumbs64.npy", arr)
    if meta["nb_frames"] is not None and meta["nb_frames"] != len(arr):
        print(
            f"WARNING: decoded {len(arr)} frames, container says {meta['nb_frames']}",
            file=sys.stderr,
            flush=True,
        )
    meta["thumbs"] = {"file": "thumbs64.npy", "width": W, "height": H, "n_frames": int(len(arr))}
    meta["fps1"] = {"width": W1, "height": H1}
    videometa.write_meta(out_dir, meta)
    print("done", arr.shape, flush=True)


if __name__ == "__main__":
    main()
