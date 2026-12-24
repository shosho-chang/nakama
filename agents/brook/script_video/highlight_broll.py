"""Stock Video receipt helpers that outlived the ADR-065 long-highlight chain.

這個模組原本是長片 Stock Video 的 fail-closed 收據契約：v1 的機械收據，加上
v2 的 Director → DP → 語意稽核收據鏈（ADR-065）。那條鏈的執行引擎
（visual pipeline、candidate renderer、long highlight orchestrator／materializer）
已隨 ADR-066 Phase 7 移除，長片改走 ``scripts/run_finished_cut_production.py``。

現在只剩兩類東西：

- 短片線（ADR-067）與 review packet 仍在用的工具：``probe_stock_video``、
  ``receipt_path``、``receipt_identity``、``BrollContractError``。
- 舊收據鏈的三個入口（``verify_visual_recipe_lineage``、
  ``build_authoritative_broll_receipt``、``verify_broll_receipt``）：名字保留，
  一律丟 ``BrollContractError(LEGACY_RECEIPT_CHAIN_REMOVED)``。共用 script 裡
  沒有短片 context 的分支還會呼叫它們，結果是明確報錯並指向新流程——
  不再有任何輸入能讓這三個入口通過。
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path
from typing import Any, NoReturn

RECEIPT_SUFFIX = "_broll_materialization.json"
STRUCTURAL_BROLL_KINDS = {"camera-correction", "guest-namecard", "badge"}
# ↑ 沒有 runtime 使用者。``finished_cut_production/_brand_badge.py`` 的 docstring 以
#   ``highlight_broll.py:29`` 引用這一行，當作 legacy 產線 structural 分類的出處；
#   所以保留，行號也維持在 29。
LEGACY_RECEIPT_CHAIN_REMOVED = (
    "ADR-065 的 Director／DP／語意稽核收據鏈已移除（ADR-066 Phase 7）。"
    "長片請走 scripts/run_finished_cut_production.py；"
    "短片請走 run_shortform_titles.py／run_shortform_broll.py。"
)


class BrollContractError(ValueError):
    """The Stock Video plan or its materialized receipt is not trustworthy."""


def probe_stock_video(path: Path) -> dict[str, Any]:
    """Return deterministic ffprobe evidence for a real, playable video stream."""

    executable = shutil.which("ffprobe")
    if executable is None:
        raise BrollContractError("找不到 ffprobe，無法驗證 Stock Video 真實影片 stream")
    process = subprocess.run(
        [
            executable,
            "-v",
            "error",
            "-show_entries",
            "stream=index,codec_name,codec_type,width,height,duration:format=duration",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if process.returncode != 0:
        detail = (process.stderr or "").strip().splitlines()
        suffix = f"：{detail[-1][:180]}" if detail else ""
        raise BrollContractError(f"Stock Video {path.name} ffprobe 失敗{suffix}")
    try:
        payload = json.loads(process.stdout)
    except (TypeError, json.JSONDecodeError) as exc:
        raise BrollContractError(f"Stock Video {path.name} ffprobe 回傳無效 JSON") from exc
    streams = []
    for raw in payload.get("streams", []):
        if not isinstance(raw, dict) or raw.get("codec_type") != "video":
            continue
        codec = str(raw.get("codec_name") or "").strip()
        try:
            width = int(raw.get("width"))
            height = int(raw.get("height"))
        except (TypeError, ValueError) as exc:
            raise BrollContractError(f"Stock Video {path.name} video stream 尺寸無效") from exc
        if not codec or width <= 0 or height <= 0:
            raise BrollContractError(f"Stock Video {path.name} video stream metadata 無效")
        streams.append(
            {
                "index": int(raw.get("index", 0)),
                "codec_name": codec,
                "width": width,
                "height": height,
            }
        )
    if not streams:
        raise BrollContractError(f"Stock Video {path.name} 找不到真實 video stream")
    duration_values = [payload.get("format", {}).get("duration")]
    duration_values.extend(
        raw.get("duration")
        for raw in payload.get("streams", [])
        if isinstance(raw, dict) and raw.get("codec_type") == "video"
    )
    duration_seconds = 0.0
    for raw in duration_values:
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(value):
            duration_seconds = max(duration_seconds, value)
    if duration_seconds <= 0:
        raise BrollContractError(f"Stock Video {path.name} duration 必須大於 0")
    return {
        "duration_seconds": round(duration_seconds, 6),
        "video_streams": streams,
    }


def receipt_path(episode_dir: Path, cut_id: str) -> Path:
    return episode_dir / "highlights" / "tighten" / f"{cut_id}{RECEIPT_SUFFIX}"


def receipt_identity(receipt: dict[str, Any]) -> dict[str, Any]:
    """Return the stable lineage embedded in downstream review packets."""

    return {
        "contract": receipt.get("contract"),
        "cut_id": receipt.get("cut_id"),
        "content_hash": receipt.get("content_hash"),
        "stock_video_count": receipt.get("stock_video_count"),
        "visual_pipeline_lineage": receipt.get("visual_pipeline_lineage"),
    }


def verify_visual_recipe_lineage(*_args: Any, **_kwargs: Any) -> NoReturn:
    """已移除：對 CURRENT 的 Director／DP／語意稽核世代重驗 title／B-roll recipe。

    ``run_short_titles.apply`` 沒帶 ``transcript_guarantee`` 時仍會呼叫這裡。
    """

    raise BrollContractError(LEGACY_RECEIPT_CHAIN_REMOVED)


def build_authoritative_broll_receipt(*_args: Any, **_kwargs: Any) -> NoReturn:
    """已移除：由 audited DP selections 建 v2 Stock Video release receipt。

    ``run_short_broll._broll_gate`` 沒有 shortform context 時仍會呼叫這裡。
    """

    raise BrollContractError(LEGACY_RECEIPT_CHAIN_REMOVED)


def verify_broll_receipt(*_args: Any, **_kwargs: Any) -> NoReturn:
    """已移除：重驗長片的 Stock Video materialization receipt。

    ``run_short_review.build_packet`` 的 long 分支與
    ``build_finished_review_manifest`` 仍會呼叫這裡。
    """

    raise BrollContractError(LEGACY_RECEIPT_CHAIN_REMOVED)
