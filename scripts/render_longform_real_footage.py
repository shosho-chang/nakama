"""長精華的真實畫面：來賓講到的作品、人物、事件，用真的圖片或影片片段。

版面就是 YouTube 照稿影片的「他人影片引用」（橘底、品牌框、左上來源），圖片會慢慢推近。
成品是滿版、無聲的 `non_editorial_clip`，放進素材庫，DP 用參照挑它。

工作資料夾 `<集數>/highlights/real-footage/<cut_id>/`：

    rows.json        要做哪幾段（見下）
    sources/         下載下來的圖片、影片
    visuals/<id>.mov 渲好的檔案

rows.json：

    [{"id": "manga", "start_cue": "…-cue-0024", "end_cue": "…-cue-0031", "summary": "小時候看的漫畫",
      "shots": [{"file": "sources/a.jpg", "label": "《諸葛四郎》葉宏甲", "url": "https://…", "sec": 3.4},
                {"file": "sources/b.mp4", "in": 12.5, "label": "東映動畫", "url": "https://…"}]}]

`in` 是影片從第幾秒取；`sec` 是這一鏡多長，最後一鏡不寫＝剩下的時間。

    python scripts/render_longform_real_footage.py --episodes-root Z:/ --registration <reg.json>
    python scripts/render_longform_real_footage.py --episodes-root Z:/ --registration <reg.json> --publish
"""  # noqa: E501

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agents.brook.script_video.finished_cut_production._active_store import (  # noqa: E402
    ActiveAssetPublication,
    ActiveAssetStore,
)
from agents.brook.script_video.finished_cut_production._assets import AssetKind  # noqa: E402
from agents.brook.script_video.finished_cut_production._derived_assets import (  # noqa: E402
    MAX_ASSET_BACKED_BROLL_SHOW_SEC,
)
from agents.brook.youtube_video.clips import MIN_SHOT_SEC  # noqa: E402
from agents.brook.youtube_video.visuals import others_clip  # noqa: E402

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
FPS = 30000 / 1001
ZOOM = 0.06  # 圖片整段推近 6%


class RowError(ValueError):
    """rows.json 寫錯，或素材不夠長。"""


def plan_row(
    registration: Mapping[str, Any], work: Path, row: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], float, float]:
    """回傳（每一鏡, 起點, 總長）。總長剛好等於蓋住的字幕。"""
    row_id = row["id"]
    cues = registration["cues"]
    order = {cue["cue_id"]: index for index, cue in enumerate(cues)}
    if row["start_cue"] not in order or row["end_cue"] not in order:
        raise RowError(f"{row_id}: 字幕不在登錄檔裡")
    covered = cues[order[row["start_cue"]] : order[row["end_cue"]] + 1]
    if not covered:
        raise RowError(f"{row_id}: 起訖字幕順序反了")
    if len({cue["section_id"] for cue in covered}) != 1:
        raise RowError(f"{row_id}: 不能跨章節")
    start = float(covered[0]["t0"])
    total = round(float(covered[-1]["t1"]) - start, 3)
    if total > MAX_ASSET_BACKED_BROLL_SHOW_SEC:
        raise RowError(
            f"{row_id}: 蓋住 {total:.1f} 秒，上限 {MAX_ASSET_BACKED_BROLL_SHOW_SEC:g} 秒"
        )

    shots = row["shots"]
    if not shots:
        raise RowError(f"{row_id}: 沒有素材")
    left = total - others_clip.INTRO_SEC - others_clip.OUTRO_SEC
    at, segments = others_clip.INTRO_SEC, []
    for index, shot in enumerate(shots):
        last = index == len(shots) - 1
        if not last and "sec" not in shot:
            raise RowError(f"{row_id}: 只有最後一鏡可以不寫 sec")
        length = round(left if last else float(shot["sec"]), 3)
        if length < MIN_SHOT_SEC:
            raise RowError(
                f"{row_id}: 第 {index + 1} 鏡只有 {length:.1f} 秒，至少 {MIN_SHOT_SEC:g}"
            )
        source = (work / shot["file"]).resolve()
        if not source.is_file():
            raise RowError(f"{row_id}: 找不到 {shot['file']}")
        if not shot["label"].strip() or not shot["url"].strip():
            raise RowError(f"{row_id}: {shot['file']} 要寫來源（label、url）")
        segments.append(
            {
                "at": round(at, 3),
                "length": length,
                "label": shot["label"],
                "source": source,
                "in": float(shot.get("in", 0)),
            }
        )
        at += length
        left -= length
    return segments, start, total


def shot_argv(segment: Mapping[str, Any], out: Path) -> list[str]:
    """一鏡 → 1920×1080、29.97、無聲的片段。比例不同就用放大模糊的自己墊底，不裁內容。"""
    length = segment["length"]
    frames = round(length * FPS) + 1
    is_image = segment["source"].suffix.lower() in IMAGE_SUFFIXES
    if is_image:
        inputs = ["-i", str(segment["source"])]
    else:
        inputs = ["-ss", f"{segment['in']:.3f}", "-t", f"{length + 0.1:.3f}"]
        inputs += ["-i", str(segment["source"])]
    # 圖片先放大一倍再推近，推近時才不會一格一格抖。
    w, h = (3840, 2160) if is_image else (1920, 1080)
    graph = (
        "[0:v]split[a][b];"
        f"[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
        "boxblur=40:2,eq=brightness=-0.15[bg];"
        f"[b]scale={w}:{h}:force_original_aspect_ratio=decrease[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1"
    )
    if is_image:
        graph += (
            f",zoompan=z='1+{ZOOM}*on/{frames}':x='(iw-iw/zoom)/2':y='(ih-ih/zoom)/2'"
            f":d={frames}:s=1920x1080:fps=30000/1001"
        )
    return [
        *["ffmpeg", "-v", "error", "-y", *inputs],
        *["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"],
        *["-filter_complex", graph + ",fps=30000/1001,format=yuv420p[v]"],
        *["-map", "[v]", "-map", "1:a", "-frames:v", str(frames), "-shortest"],
        *["-c:v", "libx264", "-crf", "12", "-c:a", "pcm_s16le", str(out)],
    ]


def _run(argv: list[str]) -> str:
    proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"{argv[0]} 失敗：{proc.stderr[-600:]}")
    return proc.stdout


def _video_seconds(path: Path) -> float:
    fields = "format=duration"
    argv = ["ffprobe", "-v", "error", "-show_entries", fields, "-of", "csv=p=0", str(path)]
    return float(_run(argv))


def render(work: Path, row_id: str, segments: list[dict[str, Any]], total: float) -> Path:
    out = work / "visuals" / f"{row_id}.mov"
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        prepared = []
        for index, segment in enumerate(segments):
            media = Path(tmp) / f"{index}.mov"
            _run(shot_argv(segment, media))
            if _video_seconds(media) < segment["length"] - 0.05:
                raise RowError(f"{row_id}: {segment['source'].name} 不夠長")
            prepared.append({**segment, "media": media})
        framed = Path(tmp) / "framed.mov"
        others_clip.render(prepared, total, framed, tag="資料來源")
        _run(["ffmpeg", "-v", "error", "-y", "-i", str(framed), "-an", "-c:v", "copy", str(out)])
    return out


def publish(
    store: ActiveAssetStore, media: Path, row: Mapping[str, Any], start: float, total: float
) -> str:
    resolved = store.publish(
        ActiveAssetPublication(
            source_path=media,
            kind=AssetKind.NON_EDITORIAL_CLIP,
            visual_summary=(
                f"真實畫面（滿版）：{row['summary']}；placement_cue_ids 必須剛好是 "
                f"{row['start_cue']} 到 {row['end_cue']}（{start:.2f} 秒起，{total:.2f} 秒）"
            ),
            width=1920,
            height=1080,
            duration_sec=total,
        )
    )
    return resolved.record.reference


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="長精華：真實作品、人物、事件的畫面")
    parser.add_argument("--episodes-root", required=True, type=Path)
    parser.add_argument("--registration", required=True, type=Path, help="登錄剪輯用的那份 JSON")
    parser.add_argument("--row", help="只做這一段")
    parser.add_argument("--publish", action="store_true", help="把渲好的檔放進素材庫")
    args = parser.parse_args(argv)

    registration = json.loads(args.registration.read_text(encoding="utf-8"))
    highlights = args.episodes_root / registration["episode_id"] / "highlights"
    work = highlights / "real-footage" / registration["cut_id"]
    rows = json.loads((work / "rows.json").read_text(encoding="utf-8"))
    rows = [row for row in rows if args.row in (None, row["id"])]
    if not rows:
        print(f"找不到這一段：{args.row}", file=sys.stderr)
        return 2
    store = (
        ActiveAssetStore.open(highlights / "assets-v2", episode_id=registration["episode_id"])
        if args.publish
        else None
    )
    failures = 0
    for row in rows:
        try:
            segments, start, total = plan_row(registration, work, row)
            if store is None:
                print(f"{row['id']}：渲好 {render(work, row['id'], segments, total)}")
                continue
            media = work / "visuals" / f"{row['id']}.mov"
            if not media.is_file():
                raise RowError(f"{row['id']}: 還沒渲")
            print(f"{row['id']}：已進素材庫 {publish(store, media, row, start, total)}")
        except (RowError, RuntimeError, ValueError) as exc:
            failures += 1
            print(f"✗ {exc}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
