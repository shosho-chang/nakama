# -*- coding: utf-8 -*-
"""Single decode pass: 24fps 64x36 RGB thumbnails (npy) + 1fps 384x216 JPEGs.

Usage: python -I extract_features.py <video> <out_dir> [--w 64 --h 36]
Outputs: out_dir/thumbs64.npy (N,36,64,3 uint8), out_dir/fps1/%05d.jpg
"""

import subprocess
import sys
from pathlib import Path

import numpy as np


def main():
    video, out_dir = sys.argv[1], Path(sys.argv[2])
    W, H = 64, 36
    (out_dir / "fps1").mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-v",
        "error",
        "-i",
        video,
        "-filter_complex",
        f"[0:v]split=2[a][b];[a]scale={W}:{H}:flags=area,format=rgb24[o1];[b]fps=1,scale=384:216[o2]",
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
    p.wait()
    arr = np.concatenate(chunks)
    np.save(out_dir / "thumbs64.npy", arr)
    print("done", arr.shape, flush=True)


if __name__ == "__main__":
    main()
