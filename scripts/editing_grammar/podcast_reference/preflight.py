# -*- coding: utf-8 -*-
"""Checks to run before taking a video apart: CPU only, outputs outside any git repo, and what
the video actually is (frame rate, size, orientation, length, frame count).

Usage: python -I preflight.py <video> <episode_dir> [--json]
Exit code 0 = go. Non-zero = stop:
  2  CUDA_VISIBLE_DEVICES is not "-1" (this machine has blacked out during GPU batch jobs)
  3  <episode_dir> is inside a git working tree (the repo is public; transcripts and frames
     must not land in it)
  4  the video cannot be read (ffprobe)
  5  <episode_dir> has non-ASCII characters in its path (Windows): OpenCV cannot read or
     write images there, and cv2.imwrite fails without an error, so shot_frames.py and the
     sheet scripts would silently produce nothing. The video's own path may be non-ASCII
     (ffmpeg, ffprobe and cv2.VideoCapture read it).
Several problems: the smallest code. Warnings (variable frame rate, rotation tag, non-square
pixels, no frame count in the container) do not change the exit code.
--json prints one JSON object {ok, errors, warnings, video: {...video_meta.json fields}} and
nothing else. Writes nothing: extract_features.py is what creates <A>/video_meta.json.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import videometa  # noqa: E402

EXIT_GPU, EXIT_GIT, EXIT_VIDEO, EXIT_PATH = 2, 3, 4, 5


def cuda_disabled(env):
    """True only when CUDA_VISIBLE_DEVICES is exactly "-1"."""
    return (env.get("CUDA_VISIBLE_DEVICES") or "").strip() == "-1"


def git_root(path):
    """The nearest directory at or above `path` that holds a .git entry (a repo or a worktree),
    or None. `path` does not have to exist yet.
    """
    p = Path(path).resolve()
    for d in (p, *p.parents):
        if (d / ".git").exists():
            return d
    return None


def path_errors(episode_dir, os_name=os.name):
    """Blocking: OpenCV on Windows cannot read or write images under a non-ASCII path, and
    cv2.imwrite returns False without raising, so shot_frames.py and the sheet scripts would
    write nothing. (Measured with OpenCV 5.0.0; ffmpeg, ffprobe and cv2.VideoCapture do take
    such paths, so the video file itself may sit anywhere.)
    """
    p = str(Path(episode_dir).resolve())
    if os_name == "nt" and not p.isascii():
        return [
            f"<episode_dir> {p} 含非英數字元：Windows 上 OpenCV 讀寫不了這種路徑的圖檔"
            "（imwrite 不報錯、只是沒寫出檔案），shot_frames.py 與拼圖腳本會抽不出圖。"
            "請改用純英數路徑；影片檔本身的路徑不受影響"
        ]
    return []


def video_warnings(meta):
    out = []
    if meta["vfr"]:
        out.append(
            f"幀率不固定（r_frame_rate {meta['r_frame_rate']}、avg_frame_rate "
            f"{meta['avg_frame_rate']}）：格號換算時間只是近似，逐格結果要抽查"
        )
    if meta["rotation"]:
        coded = f"{meta['coded_width']}x{meta['coded_height']}"
        out.append(
            f"有旋轉 metadata（{meta['rotation']} 度）：尺寸已換成旋轉後的 "
            f"{meta['width']}x{meta['height']}（原始 {coded}），"
            "這條路沒有實測過，先抽一格確認方向"
        )
    if meta.get("sample_aspect_ratio") not in (None, "1:1", "0:1", "N/A"):
        out.append(f"像素不是正方形（SAR {meta['sample_aspect_ratio']}）：縮圖比例會跟播放時不同")
    if meta["nb_frames"] is None:
        out.append(f"容器沒有記總格數，以長度乘幀率估計約 {meta['nb_frames_est']} 格")
    return out


def check(video, episode_dir, env):
    """-> (exit_code, report dict). Pure apart from ffprobe and looking for .git."""
    errors, warnings, codes = [], [], []
    if not cuda_disabled(env):
        codes.append(EXIT_GPU)
        cur = env.get("CUDA_VISIBLE_DEVICES")
        now = "沒有設定" if cur is None else f"目前是 {cur!r}"
        errors.append(
            f"CUDA_VISIBLE_DEVICES {now}，必須是 -1（這台機器跑 GPU 批次工作時黑屏過）。"
            "先執行：export CUDA_VISIBLE_DEVICES=-1（PowerShell：$env:CUDA_VISIBLE_DEVICES='-1'）"
        )
    root = git_root(episode_dir)
    if root is not None:
        codes.append(EXIT_GIT)
        errors.append(
            f"<episode_dir> {Path(episode_dir).resolve()} 在 git 工作樹 {root} 裡面。"
            "repo 是公開的，逐字稿與畫面不可以進 repo；請改用 repo 以外的資料夾"
        )
    meta = None
    try:
        meta = videometa.probe(video)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as e:
        codes.append(EXIT_VIDEO)
        errors.append(f"讀不到影片 {video}（ffprobe：{e.__class__.__name__}）")
    bad_path = path_errors(episode_dir)
    if bad_path:
        codes.append(EXIT_PATH)
        errors += bad_path
    if meta is not None:
        warnings = video_warnings(meta)
    report = {"ok": not errors, "errors": errors, "warnings": warnings, "video": meta}
    return (min(codes) if codes else 0), report


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    args = [a for a in sys.argv[1:] if a != "--json"]
    if len(args) != 2:
        sys.exit("Usage: python -I preflight.py <video> <episode_dir> [--json]")
    code, report = check(args[0], args[1], os.environ)
    if "--json" in sys.argv:
        print(json.dumps(report, ensure_ascii=False, indent=1))
        sys.exit(code)
    m = report["video"]
    if m is not None:
        frames = m["nb_frames"] if m["nb_frames"] is not None else f"約 {m['nb_frames_est']}"
        zh = {"landscape": "橫式", "portrait": "直式", "square": "正方形"}[m["orientation"]]
        print(f"影片    {m['video']}")
        print(f"幀率    {m['fps_num']}/{m['fps_den']} = {m['fps']:.6f} fps")
        print(f"尺寸    {m['width']}x{m['height']}（{zh}）")
        dur = "不明" if m["duration"] is None else f"{m['duration']:.3f} 秒"
        print(f"長度    {dur}")
        print(f"總格數  {frames}")
    for w in report["warnings"]:
        print(f"警告：{w}")
    for e in report["errors"]:
        print(f"錯誤：{e}", file=sys.stderr)
    print("可以開跑" if code == 0 else f"不可以開跑（exit {code}）")
    sys.exit(code)


if __name__ == "__main__":
    main()
