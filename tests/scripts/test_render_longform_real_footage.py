from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from agents.brook.script_video.finished_cut_production._active_store import ActiveAssetStore
from scripts import render_longform_real_footage as footage

REGISTRATION = {
    "episode_id": "20261222 測試",
    "cut_id": "story-L01",
    "cues": [
        {
            "cue_id": f"cue-{i}",
            "text": f"第{i}句",
            "t0": 10 + i * 2.5,
            "t1": 12.5 + i * 2.5,
            "section_id": "s1" if i < 6 else "s2",
        }
        for i in range(8)
    ],
}


def _shot(**changes):
    return {"file": "sources/a.jpg", "label": "來源", "url": "https://example.com", **changes}


def _row(**changes):
    return {
        "id": "manga",
        "start_cue": "cue-0",
        "end_cue": "cue-2",
        "summary": "漫畫",
        "shots": [_shot(sec=3), _shot()],
        **changes,
    }


@pytest.fixture
def work(tmp_path: Path) -> Path:
    path = tmp_path / REGISTRATION["episode_id"] / "highlights" / "real-footage" / "story-L01"
    (path / "sources").mkdir(parents=True)
    (path / "sources" / "a.jpg").write_bytes(b"image")
    return path


def test_last_shot_fills_the_rest_of_the_covered_cues(work: Path) -> None:
    segments, start, total = footage.plan_row(REGISTRATION, work, _row())

    assert (start, total) == (10.0, 7.5)
    assert [(s["at"], s["length"]) for s in segments] == [(0.5, 3.0), (3.5, 3.7)]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"end_cue": "cue-99"}, "不在登錄檔"),
        ({"start_cue": "cue-2", "end_cue": "cue-0"}, "順序"),
        ({"start_cue": "cue-5", "end_cue": "cue-6"}, "跨章節"),
        ({"end_cue": "cue-5"}, "上限"),
        ({"shots": []}, "沒有素材"),
        ({"shots": [_shot(), _shot()]}, "只有最後一鏡"),
        ({"shots": [_shot(sec=6), _shot()]}, "至少"),
        ({"shots": [_shot(file="sources/none.jpg")]}, "找不到"),
        ({"shots": [_shot(url=" ")]}, "來源"),
    ],
)
def test_bad_rows_are_refused(work: Path, changes, message: str) -> None:
    with pytest.raises(footage.RowError, match=message):
        footage.plan_row(REGISTRATION, work, _row(**changes))


def test_publish_puts_the_clip_in_the_dp_catalog(tmp_path: Path, work: Path) -> None:
    (work / "rows.json").write_text(json.dumps([_row()]), encoding="utf-8")
    (work / "visuals").mkdir()
    (work / "visuals" / "manga.mov").write_bytes(b"rendered")
    registration = tmp_path / "reg.json"
    registration.write_text(json.dumps(REGISTRATION), encoding="utf-8")
    argv = ["--episodes-root", str(tmp_path), "--registration", str(registration), "--publish"]

    assert footage.main(argv) == 0

    store = ActiveAssetStore.open(
        work.parents[1] / "assets-v2", episode_id=REGISTRATION["episode_id"]
    )
    (item,) = store.worker_selection_catalog().items()
    assert item.kind.value == "non_editorial_clip"
    assert (item.width, item.height, item.duration_sec) == (1920, 1080, 7.5)
    assert "cue-0 到 cue-2" in item.visual_summary


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_image_shot_is_full_hd_and_long_enough(tmp_path: Path) -> None:
    image = tmp_path / "portrait.png"
    make = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=300x500", "-frames:v", "1"]
    subprocess.run([*make, str(image)], check=True)
    out = tmp_path / "shot.mov"

    footage._run(footage.shot_argv({"source": image, "length": 1.5, "in": 0.0}, out))

    assert footage._video_seconds(out) >= 1.5
