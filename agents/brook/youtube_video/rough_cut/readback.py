"""讀回修修補剪過的時間軸，記成新的一版（規格 §1.1、§2.3 第 6 步）。

修修：「我如果修正過timeline，那程式知道了這個修正，就把它記錄成一個新的版本，然後它可以自己再往這個基礎
去做它的版本。」

讀 Resolve 目前的時間軸（或指定名稱）V1 上每一段原始錄影從第幾格到第幾格，寫成 `versions/v<N>.json`
（跟 rough_cut.json 同一個格式，多記時間軸名稱）。V1 上不是原始錄影的段（修修自己拖進來的素材）
不算剪點，列在 `others` 裡。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agents.brook.youtube_video import timeline as tl

VERSIONS_DIR = "versions"


class ReadbackError(RuntimeError):
    """讀不回來；訊息直接給修修看。"""


@dataclass
class Readback:
    timeline: str
    segments: list[tuple[int, int]]
    others: list[dict[str, Any]] = field(default_factory=list)


def _same_file(a: str, b: Path) -> bool:
    return bool(a) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def read_segments(timeline: Any, media: Path) -> Readback:
    """V1 由左到右：原始錄影的段 →（src_in, src_out），src_out 不含。

    原始錄影從第幾格開始用 `GetLeftOffset`：2026-12-01 在 29.97 時間軸上實測 145 段一格不差；
    `GetSourceStartFrame` 有 63 段少 1 格（drop-frame 換算），不用。另用每段的實際秒數
    （`GetSourceStartTime`）交叉核對，差超過半格就停。
    """
    items = timeline.GetItemListInTrack("video", 1) or []
    segments: list[tuple[int, int]] = []
    others: list[dict[str, Any]] = []
    first: tuple[float, int] | None = None
    fps = float(tl.FPS)
    for item in sorted(items, key=lambda it: it.GetStart()):
        pool_item = item.GetMediaPoolItem()
        path = pool_item.GetClipProperty("File Path") if pool_item is not None else ""
        if not _same_file(path, media):
            others.append({"name": item.GetName(), "start": int(item.GetStart()), "path": path})
            continue
        a = int(round(float(item.GetLeftOffset())))
        b = a + int(item.GetDuration())
        sec = float(item.GetSourceStartTime())
        if first is None:
            first = (sec, a)
        elif abs(first[1] + (sec - first[0]) * fps - a) > 0.5:
            raise ReadbackError(
                f"V1 第 {len(segments) + 1} 段讀回的格數 {a} 跟實際秒數對不上——停下來，剪點可能讀錯"
            )
        segments.append((a, b))
    if not segments:
        raise ReadbackError(f"時間軸「{timeline.GetName()}」的 V1 上沒有原始錄影 {media.name}")
    return Readback(timeline.GetName(), segments, others)


def next_version(episode_dir: Path) -> int:
    folder = Path(episode_dir) / VERSIONS_DIR
    numbers = [int(p.stem[1:]) for p in folder.glob("v*.json") if p.stem[1:].isdigit()]
    return max(numbers, default=1) + 1  # v1＝rough_cut.json


def save(episode_dir: Path, cut: tl.RoughCut, back: Readback) -> Path:
    n = next_version(episode_dir)
    folder = Path(episode_dir) / VERSIONS_DIR
    folder.mkdir(exist_ok=True)
    data = {
        "schema": tl.ROUGH_CUT_SCHEMA,
        "fps": "30000/1001",
        "version": n,
        "timeline": back.timeline,
        "made_from": "修修在 DaVinci 改過的時間軸（讀回）",
        "media": str(cut.media).replace("\\", "/"),
        "audio": str(cut.audio).replace("\\", "/") if cut.audio else None,
        "segments": [{"src_in": a, "src_out": b} for a, b in back.segments],
        "others": back.others,
    }
    path = folder / f"v{n}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return path
