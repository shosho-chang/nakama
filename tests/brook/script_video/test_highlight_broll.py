"""What is left of ``highlight_broll`` after the ADR-065 receipt chain was removed.

The v1 mechanical receipt and the v2 Director → DP → semantic-audit receipt went
away with ADR-066 Phase 7.  What stays is the ffprobe evidence helper the short
line still uses, the receipt path/identity helpers, and three fail-closed entry
points that tell the caller where the work moved.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from agents.brook.script_video.highlight_broll import (
    LEGACY_RECEIPT_CHAIN_REMOVED,
    BrollContractError,
    build_authoritative_broll_receipt,
    probe_stock_video,
    receipt_identity,
    receipt_path,
    verify_broll_receipt,
    verify_visual_recipe_lineage,
)

MASTER = {"contract": "podcast-editorial-master-v1", "content_hash": "a" * 64}
REPO_ROOT = Path(__file__).resolve().parents[3]


def test_stock_video_probe_rejects_text_bytes_renamed_as_mp4(tmp_path: Path) -> None:
    path = tmp_path / "assets" / "broll" / "asset-0.mp4"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not-a-video-0")

    with pytest.raises(BrollContractError, match="video stream|ffprobe|影片"):
        probe_stock_video(path)


def test_real_stock_video_probe_records_stream_metadata(tmp_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg, "test environment must provide ffmpeg"
    path = tmp_path / "assets" / "broll" / "asset-0.mp4"
    path.parent.mkdir(parents=True)
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=0xff0000:s=16x16:d=0.2:r=10",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
    )

    media = probe_stock_video(path)

    assert media["duration_seconds"] > 0
    assert media["video_streams"][0]["codec_name"] == "h264"
    assert media["video_streams"][0]["width"] == 16


def test_receipt_identity_keeps_the_shape_embedded_in_review_packets() -> None:
    receipt = {
        "contract": "shortform-broll",
        "cut_id": "punch-S01",
        "content_hash": "f" * 64,
        "stock_video_count": 2,
        "stock_videos": [{"slug": "ignored"}],
    }

    assert receipt_identity(receipt) == {
        "contract": "shortform-broll",
        "cut_id": "punch-S01",
        "content_hash": "f" * 64,
        "stock_video_count": 2,
        "visual_pipeline_lineage": None,
    }


def test_removed_chain_message_points_at_routes_that_exist() -> None:
    for script in (
        "scripts/run_finished_cut_production.py",
        "scripts/run_shortform_titles.py",
        "scripts/run_shortform_broll.py",
    ):
        assert Path(script).name in LEGACY_RECEIPT_CHAIN_REMOVED
        assert (REPO_ROOT / script).is_file(), script


@pytest.mark.parametrize(
    "call",
    [
        lambda root: verify_visual_recipe_lineage(
            root, "value-L01", "long", MASTER, title_items=[], editorial_master=None
        ),
        lambda root: build_authoritative_broll_receipt(
            root, "value-L01", "long", [], MASTER, editorial_master=None
        ),
        lambda root: verify_broll_receipt(root, "value-L01", "long", [], MASTER),
    ],
    ids=[
        "verify_visual_recipe_lineage",
        "build_authoritative_broll_receipt",
        "verify_broll_receipt",
    ],
)
def test_adr065_receipt_chain_entries_fail_closed(tmp_path: Path, call) -> None:
    # A receipt left on disk by the old route must not authorize anything either.
    stored = receipt_path(tmp_path, "value-L01")
    stored.parent.mkdir(parents=True)
    stored.write_text(
        json.dumps({"contract": "podcast-long-highlight-stock-video-v2", "cut_id": "value-L01"}),
        encoding="utf-8",
    )

    with pytest.raises(BrollContractError) as raised:
        call(tmp_path)

    assert str(raised.value) == LEGACY_RECEIPT_CHAIN_REMOVED
