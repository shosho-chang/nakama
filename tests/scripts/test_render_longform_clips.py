from __future__ import annotations

import json
from pathlib import Path

import pytest

from agents.brook.script_video.finished_cut_production._active_store import ActiveAssetStore
from agents.brook.youtube_video.visuals import delivery
from scripts import render_longform_clips as clips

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


def _row(**changes) -> dict[str, str]:
    return {
        "id": "doc-1",
        "category": "doc_highlight",
        "start_cue": "cue-0",
        "end_cue": "cue-2",
        "source": "測試文件",
        "summary": "劃出重點",
        **changes,
    }


def test_plan_and_summary_state_the_exact_placement() -> None:
    plan = clips.build_plan(REGISTRATION, [_row()])
    summary = clips.visual_summary(plan, plan["rows"][0])

    assert "cue-0 到 cue-2" in summary
    assert "10.00 秒起，7.50 秒" in summary


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ([_row(category="quote_card")], "只做"),
        ([_row(source=" ")], "都要填"),
        ([_row(extra="x")], "欄位"),
        ([_row(), _row()], "重複"),
        ([_row(end_cue="cue-99")], "不在登錄檔"),
        ([_row(start_cue="cue-2", end_cue="cue-0")], "順序"),
        ([_row(start_cue="cue-5", end_cue="cue-6")], "跨章節"),
        ([_row(end_cue="cue-5")], "上限"),
    ],
)
def test_bad_rows_are_refused(rows, message: str) -> None:
    with pytest.raises(delivery.DeliveryError, match=message):
        clips.build_plan(REGISTRATION, rows)


def test_publish_puts_the_rendered_clip_in_the_dp_catalog(tmp_path: Path, monkeypatch) -> None:
    highlights = tmp_path / REGISTRATION["episode_id"] / "highlights"
    work = highlights / "brand-visuals" / REGISTRATION["cut_id"]
    work.mkdir(parents=True)
    (work / "rows.json").write_text(json.dumps([_row()]), encoding="utf-8")
    registration = tmp_path / "reg.json"
    registration.write_text(json.dumps(REGISTRATION), encoding="utf-8")

    def deliver(root, plan, row):
        media = delivery.asset_paths(root, row["id"]).media
        media.parent.mkdir(parents=True, exist_ok=True)
        media.write_bytes(b"rendered")
        return {"duration_sec": 7.5}, True

    monkeypatch.setattr(clips._MODULES["doc_highlight"], "deliver_row", deliver)
    argv = ["--episodes-root", str(tmp_path), "--registration", str(registration), "--publish"]
    assert clips.main(argv) == 0

    store = ActiveAssetStore.open(highlights / "assets-v2", episode_id=REGISTRATION["episode_id"])
    (item,) = store.worker_selection_catalog().items()
    assert item.kind.value == "non_editorial_clip"
    assert (item.width, item.height, item.duration_sec) == (1920, 1080, 7.5)
    assert "placement_cue_ids 必須剛好是 cue-0 到 cue-2" in item.visual_summary


def test_comics_are_refused(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(clips.explainer, "is_comic", lambda *_: True)
    plan = clips.build_plan(REGISTRATION, [_row(category="explainer")])
    with pytest.raises(delivery.DeliveryError, match="漫畫"):
        clips.render(tmp_path, plan, plan["rows"][0])
