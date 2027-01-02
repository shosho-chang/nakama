"""長精華的 stock：從原片裁出要用的那一段，放進素材庫給 DP 挑。

長精華的素材一律從第 0 格開始播，所以要先裁好，裁切只走這一支。

為什麼不能直接 `-ss … -vf fps=30`：起點落在原片某一格播到一半時，ffmpeg 會丟掉那一格，
從下一格開始留，還記著它晚了多久。晚到 1/60 秒以上，轉 30 fps 就把它排到第 2 格，
第 1 格沒有東西，Resolve 放成黑的（洪元建，2027-01-03）。所以先把時間歸零，再轉格率。

    python scripts/add_longform_stock.py "Z:/20261222 洪元建" "<原片>" --in 3.2 --sec 4.5 \
        --summary "整疊盤子掉到地上摔碎"
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agents.brook.script_video.finished_cut_production._active_store import (  # noqa: E402
    ActiveAssetPublication,
    ActiveAssetStore,
)
from agents.brook.script_video.finished_cut_production._assets import AssetKind  # noqa: E402
from agents.brook.script_video.highlight_broll import probe_stock_video  # noqa: E402

FPS = 30


def trim(source: Path, start: float, seconds: float, out: Path, *, reverse: bool = False) -> None:
    """裁出 1920×1080、30 fps、無聲的一段；第一格一定在 0 秒。"""
    graph = ("reverse," if reverse else "") + (
        f"setpts=PTS-STARTPTS,fps={FPS},"
        "scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,setsar=1"
    )
    frames = round(seconds * FPS)
    argv = [
        *["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{seconds + 0.1:.3f}"],
        *["-i", str(source)],
        *["-vf", graph, "-frames:v", str(frames), "-an"],
        *["-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p", str(out)],
    ]
    proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"裁切失敗：{proc.stderr[-400:]}")


def add_stock(
    episode: Path,
    source: Path,
    start: float,
    seconds: float,
    summary: str,
    *,
    reverse: bool = False,
) -> str:
    media = probe_stock_video(source)
    stream, duration = media["video_streams"][0], media["duration_seconds"]
    if stream["width"] <= stream["height"]:
        raise ValueError(f"{source.name} 不是橫式素材")
    if start < 0 or seconds <= 0 or start + seconds > duration:
        raise ValueError(f"{source.name} 只有 {duration:.1f} 秒，取不到這一段")
    store = ActiveAssetStore.open(episode / "highlights" / "assets-v2", episode_id=episode.name)
    with tempfile.TemporaryDirectory() as tmp:
        clip = Path(tmp) / "stock.mp4"
        trim(source, start, seconds, clip, reverse=reverse)
        resolved = store.publish(
            ActiveAssetPublication(
                source_path=clip,
                kind=AssetKind.STOCK,
                visual_summary=summary,
                width=1920,
                height=1080,
                duration_sec=round(seconds * FPS) / FPS,
            )
        )
    return resolved.record.reference


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="長精華：裁 stock 並放進素材庫")
    parser.add_argument("episode", type=Path, help="集數資料夾")
    parser.add_argument("source", type=Path, help="原片")
    parser.add_argument("--in", dest="start", type=float, required=True, help="從原片第幾秒開始")
    parser.add_argument("--sec", type=float, required=True, help="要多長（秒）")
    parser.add_argument("--reverse", action="store_true", help="倒著播")
    parser.add_argument("--summary", required=True, help="畫面是什麼，DP 靠這一行挑")
    args = parser.parse_args(argv)
    try:
        reference = add_stock(
            args.episode, args.source, args.start, args.sec, args.summary, reverse=args.reverse
        )
    except (RuntimeError, ValueError) as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1
    print(f"已進素材庫：{reference}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
