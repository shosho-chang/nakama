"""build_resolve_project 的「字幕待確認」clip marker（ADR-063 v2 review_items）。

Resolve scripting 在測試裡跑不起來；這裡測純函式 marker spec，以及用假 clip
驗證冪等（同一 frame 已有 marker 就不再打）。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location(
        "build_resolve_project", _REPO / "scripts" / "build_resolve_project.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_resolve_project"] = module
    spec.loader.exec_module(module)
    return module


def _item(cues: list[int], start_ms: int, end_ms: int, **overrides) -> dict:
    item = {
        "component_id": "cue-" + "-".join(str(cue) for cue in cues),
        "cue_numbers": cues,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "original": "就很像獵人的力者",
        "candidates": ["就很像獵人的念能力者", "就像獵人的念能力者"],
        "faster_observation": "就像戀人的戀人立則",
        "qwen_observation": "就像獵人的獵能力者",
    }
    item.update(overrides)
    return item


def test_marker_spec_frame_name_note_and_duration():
    module = _load()
    [spec] = module.review_marker_specs([_item([2647], 3_048_340, 3_050_460)], 30.0)
    assert spec["frame"] == round(3_048_340 * 30 / 1000)
    assert spec["color"] == "Red"
    assert spec["name"] == "字幕待確認 cue 2647"
    assert spec["note"] == (
        "Memo：就很像獵人的力者\n"
        "校對：就很像獵人的念能力者／就像獵人的念能力者\n"
        "Faster：就像戀人的戀人立則\n"
        "Qwen：就像獵人的獵能力者"
    )
    # 至少涵蓋整句 cue：2.12s × 30fps = 63.6 → 64 格
    assert spec["duration"] >= (3_050_460 - 3_048_340) * 30 / 1000
    assert spec["custom_data"] == "cue-2647"


def test_marker_spec_uses_clip_fps_and_handles_silence_and_multi_cue():
    module = _load()
    [spec] = module.review_marker_specs(
        [_item([10, 11], 1_001, 1_002, candidates=[], faster_observation="", qwen_observation="")],
        29.97,
    )
    assert spec["frame"] == round(1_001 * 29.97 / 1000)
    assert spec["duration"] == 1
    assert spec["name"] == "字幕待確認 cue 10-11"
    assert "校對：（無候選）" in spec["note"]
    assert "Faster：（無語音）" in spec["note"]
    assert "Qwen：（無語音）" in spec["note"]


def test_marker_spec_rejects_unusable_fps():
    module = _load()
    with pytest.raises(ValueError):
        module.review_marker_specs([_item([1], 0, 900)], 0)


class _Clip:
    def __init__(self, fps: str = "25") -> None:
        self.fps = fps
        self.markers: dict[int, dict] = {}

    def GetClipProperty(self, key: str):  # noqa: N802 - Resolve API
        return self.fps if key == "FPS" else ""

    def GetMarkers(self):  # noqa: N802 - Resolve API
        return dict(self.markers)

    def AddMarker(self, frame, color, name, note, duration, custom):  # noqa: N802
        self.markers[frame] = {"color": color, "name": name, "note": note, "duration": duration}
        return True


class _Project:
    def GetSetting(self, key: str):  # noqa: N802 - Resolve API
        return "30" if key == "timelineFrameRate" else ""


def test_add_review_markers_is_idempotent_on_the_main_clip():
    module = _load()
    clip = _Clip("25")
    items = [_item([3], 6_000, 7_000), _item([5], 10_000, 11_000)]
    first = module.add_review_markers(_Project(), clip, items)
    assert first == {"review_items": 2, "markers_added": 2, "markers_existing": 0}
    assert sorted(clip.markers) == [150, 250]  # 25fps clip clock, not the 30fps timeline
    second = module.add_review_markers(_Project(), clip, items)
    assert second == {"review_items": 2, "markers_added": 0, "markers_existing": 2}


def test_add_review_markers_falls_back_to_timeline_fps_and_skips_empty():
    module = _load()
    clip = _Clip("")
    module.add_review_markers(_Project(), clip, [_item([3], 6_000, 7_000)])
    assert list(clip.markers) == [180]
    assert module.add_review_markers(_Project(), None, []) == {
        "review_items": 0,
        "markers_added": 0,
        "markers_existing": 0,
    }


def test_v3_marker_note_leads_with_shown_text_and_appends_reading():
    module = _load()
    item = _item(
        [2647],
        3_048_340,
        3_050_460,
        shown_text="就很像獵人的念能力者",
        shown_source="audit_candidate",
        reading_proposed="就很像獵人的念能力者",
        reading_confidence="medium",
    )
    [spec] = module.review_marker_specs([item], 30.0)
    assert spec["note"] == (
        "畫面字幕：就很像獵人的念能力者\n"
        "Memo：就很像獵人的力者\n"
        "校對：就很像獵人的念能力者／就像獵人的念能力者\n"
        "Faster：就像戀人的戀人立則\n"
        "Qwen：就像獵人的獵能力者\n"
        "判讀：就很像獵人的念能力者 (medium)"
    )


def test_v3_marker_note_without_reader_proposal_has_no_reading_line():
    module = _load()
    item = _item(
        [302],
        1_000,
        2_000,
        original="什麼平平",
        candidates=[],
        shown_text="什麼平平",
        shown_source="memo",
        reading_proposed=None,
        reading_confidence="low",
    )
    [spec] = module.review_marker_specs([item], 30.0)
    assert spec["note"].splitlines()[0] == "畫面字幕：什麼平平"
    assert "判讀" not in spec["note"]
