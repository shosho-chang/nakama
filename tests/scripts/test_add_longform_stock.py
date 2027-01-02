from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from agents.brook.script_video.finished_cut_production._active_store import (
    ActiveAssetPublication,
    ActiveAssetStore,
    ActiveAssetStoreError,
    _video_start_sec,
)
from agents.brook.script_video.finished_cut_production._assets import AssetKind
from scripts import add_longform_stock as stock

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="needs ffmpeg"
)


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def _source(path: Path, rate: str) -> Path:
    _ffmpeg("-f", "lavfi", "-i", f"testsrc2=s=320x180:r={rate}", "-t", "4", str(path))
    return path


@pytest.mark.parametrize("rate", ["24000/1001", "25", "60000/1001"])
@pytest.mark.parametrize("start", [1.01, 2.003])
@pytest.mark.parametrize("reverse", [False, True])
def test_trimmed_stock_starts_on_the_first_frame(
    tmp_path: Path, rate: str, start: float, reverse: bool
) -> None:
    source = _source(tmp_path / "source.mp4", rate)
    out = tmp_path / "out.mp4"

    stock.trim(source, start, 1.0, out, reverse=reverse)

    assert _video_start_sec(out) == 0.0
    assert stock.probe_stock_video(out)["duration_seconds"] == pytest.approx(1.0, abs=0.001)


def test_stock_that_starts_a_frame_late_is_refused(tmp_path: Path) -> None:
    """重現 2027-01-03 的黑格：先轉格率、沒有把時間歸零。"""
    source = _source(tmp_path / "source.mp4", "25")
    late = tmp_path / "late.mp4"
    _ffmpeg("-ss", "1.01", "-i", str(source), "-t", "1", "-vf", "fps=30", str(late))
    assert _video_start_sec(late) > 0.03

    store = ActiveAssetStore.open(tmp_path / "assets-v2", episode_id="ep")
    with pytest.raises(ActiveAssetStoreError, match="開頭會是黑的"):
        store.publish(ActiveAssetPublication(source_path=late, kind=AssetKind.STOCK))


def test_add_stock_publishes_the_trimmed_clip(tmp_path: Path) -> None:
    episode = tmp_path / "20261222 測試"
    episode.mkdir()
    source = _source(tmp_path / "source.mp4", "25")

    argv = [str(episode), str(source), "--in", "1.01", "--sec", "2", "--summary", "盤子摔碎"]
    assert stock.main(argv) == 0

    store = ActiveAssetStore.open(episode / "highlights" / "assets-v2", episode_id=episode.name)
    (item,) = store.worker_selection_catalog().items()
    assert (item.kind, item.visual_summary, item.duration_sec) == (AssetKind.STOCK, "盤子摔碎", 2.0)


def test_asking_past_the_end_is_refused(tmp_path: Path) -> None:
    source = _source(tmp_path / "source.mp4", "25")
    argv = [str(tmp_path), str(source), "--in", "3", "--sec", "2", "--summary", "x"]
    assert stock.main(argv) == 1
