"""一輪審稿、改過的卡覆核出處、總結檔由程式組（修修 2026-12-22 要刪的步驟）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agents.brook.podcast_carousel_panel import PanelResult, assert_panel_renderable
from agents.brook.podcast_carousel_review import (
    REVIEWED_SPEC,
    ReviewIncomplete,
    build_panel,
    track,
)
from tests.agents.brook.test_podcast_carousel_panel import _index_and_spec


def _finding(
    fid: str, severity: str = "medium", page: str | None = "point-algorithm", **kw
) -> dict:
    return {
        "finding_id": fid,
        "severity": severity,
        "page_id": page,
        "claim": "逐字稿沒有這樣說",
        "page_copy_quote": "大家自然只看得到成功的一面。" if page else None,
        "evidence_ids": ["B0002"],
        "suggested_change": "改回原話",
        **kw,
    }


class Desk:
    """一版圖卡的工作夾：審稿人、代理、程式各寫各的檔。"""

    def __init__(self, tmp_path: Path) -> None:
        self.index, self.spec = _index_and_spec(tmp_path)
        self.work = tmp_path / "work"
        self.work.mkdir()
        self.notes = track(self.work, self.spec, self.index)

    def _write(self, name: str, value: dict) -> None:
        (self.work / name).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def review(self, ig: list[dict] = (), evidence: list[dict] = ()) -> None:
        self._write("review_ig_audience.json", {"lens": "ig_audience", "findings": list(ig)})
        self._write("review_brand_evidence.json", {"findings": list(evidence)})

    def decide(self, accepted: list[str] = (), rejected: list[str] = ()) -> None:
        self._write(
            "decisions.json",
            {
                "accepted": [{"finding_id": f, "fix": "改回原話"} for f in accepted],
                "rejected": [{"finding_id": f, "reason": "查證後不成立"} for f in rejected],
            },
        )

    def edit(self, page_id: str, **fields: str) -> list[str]:
        self.spec = self.spec.model_copy(
            update={
                "pages": [
                    p.model_copy(update=fields) if p.page_id == page_id else p
                    for p in self.spec.pages
                ]
            }
        )
        return track(self.work, self.spec, self.index)

    def recheck(self, n: int, findings: list[dict] = ()) -> None:
        self._write(f"recheck_{n}.json", {"findings": list(findings)})

    def build(self) -> PanelResult:
        return build_panel(self.work, self.spec, self.index)


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)


def test_clean_review_needs_nothing_else(desk):
    assert desk.notes == []  # 還沒審，沒有東西要覆核
    desk.review()
    panel = desk.build()
    assert panel.status == "converged" and panel.rechecks == []
    assert_panel_renderable(panel, spec=desk.spec)
    saved = PanelResult.model_validate_json((desk.work / "panel_result.v1.json").read_text("utf-8"))
    assert saved == panel


def test_one_round_then_only_the_changed_card_is_rechecked(desk):
    desk.review(evidence=[_finding("ev-01", "high")])
    desk.decide(accepted=["ev-01"])
    with pytest.raises(ReviewIncomplete, match="ev-01 採用了，但 point-algorithm 沒有改"):
        desk.build()

    notes = desk.edit("point-algorithm", body="演算法會把失敗作品沉下去。")
    assert "point-algorithm" in notes[0] and "recheck_1.input.json" in notes[1]
    pack = json.loads((desk.work / "recheck_1.input.json").read_text("utf-8"))
    assert [page["page_id"] for page in pack["pages"]] == ["point-algorithm"]
    assert "[B0002" in pack["transcript_excerpt"]
    with pytest.raises(ReviewIncomplete, match="還沒覆核出處的卡：point-algorithm"):
        desk.build()

    desk.recheck(1)
    panel = desk.build()
    assert panel.status == "converged"
    assert panel.synthesis.revision_instructions == ["改回原話"]
    assert_panel_renderable(panel, spec=desk.spec)
    # 審稿人看到的那一版沒有被改稿蓋掉
    assert "大家自然只看得到成功的一面。" in (desk.work / REVIEWED_SPEC).read_text("utf-8")


def test_open_medium_evidence_blocks_low_does_not(desk):
    desk.review(evidence=[_finding("ev-01")])
    desk.decide(accepted=["ev-01"])
    desk.edit("point-algorithm", body="失敗作品都會消失。")
    desk.recheck(1, [_finding("recheck1-01", page_copy_quote="失敗作品都會消失。")])
    with pytest.raises(ReviewIncomplete, match="recheck1-01（medium）point-algorithm"):
        desk.build()

    desk.edit("point-algorithm", body="演算法會把失敗作品沉下去。")
    desk.recheck(2, [_finding("recheck2-01", "low", page_copy_quote="沉下去")])
    panel = desk.build()  # 低的記下來就好
    assert panel.status == "converged" and len(panel.rechecks) == 2


def test_every_high_and_medium_needs_a_decision_low_defaults_to_not_applied(desk):
    desk.review(
        ig=[
            _finding("ig-01", page="hook", page_copy_quote="這集拆解看不見的淘汰。"),
            _finding("ig-02", "low", page="hook", page_copy_quote="這集拆解看不見的淘汰。"),
        ]
    )
    with pytest.raises(ReviewIncomplete, match="ig-01（medium）還沒決定") as raised:
        desk.build()
    assert "ig-02" not in str(raised.value)
    desk.decide(rejected=["ig-01"])
    panel = desk.build()
    assert {item.finding_id for item in panel.synthesis.rejected} == {"ig-01", "ig-02"}


def test_high_evidence_finding_cannot_be_turned_down(desk):
    desk.review(evidence=[_finding("ev-01", "high")])
    desk.decide(rejected=["ev-01"])
    with pytest.raises(ReviewIncomplete, match="ev-01 是高嚴重度出處問題，不能不採用"):
        desk.build()


def test_misquoted_evidence_finding_is_not_silently_dropped(desk):
    desk.review(evidence=[_finding("ev-01", page_copy_quote="抄錯的字")])
    with pytest.raises(ReviewIncomplete, match="ev-01.*還是要決定"):
        desk.build()


def test_swapping_a_photo_or_the_highlight_is_not_a_copy_change(desk):
    desk.review()
    assert desk.edit("cover", cutout="other.png") == []
    assert desk.edit("point-algorithm", emphasis="失敗作品") == []
    assert desk.build().status == "converged"


def test_removing_the_card_settles_its_finding(desk):
    desk.review(evidence=[_finding("ev-01", "high")])
    desk.decide(accepted=["ev-01"])
    desk.spec = desk.spec.model_copy(
        update={"pages": [p for p in desk.spec.pages if p.page_id != "point-algorithm"]}
    )
    assert track(desk.work, desk.spec, desk.index) == []
    panel = desk.build()
    assert panel.status == "converged" and panel.removed_page_ids == ["point-algorithm"]


def test_missing_review_and_accepted_without_a_change_are_named(desk):
    with pytest.raises(ReviewIncomplete, match="review_ig_audience.json、review_brand_evidence"):
        desk.build()
    desk.review(ig=[_finding("ig-01", page="hook", page_copy_quote="這集拆解看不見的淘汰。")])
    desk.decide(accepted=["ig-01"])
    with pytest.raises(ReviewIncomplete, match="沒有任何一張卡改過"):
        desk.build()


def test_reviewer_file_is_tidied_not_rewritten(desk):
    """verdict 寫反、多了欄位、忘了附段號：程式補好格式，意見內容不動，不用重派一次。"""
    finding = {**_finding("ig-01", "low"), "evidence_ids": [], "note": "多的欄位"}
    desk._write("review_ig_audience.json", {"lens": "ig", "verdict": "pass", "findings": [finding]})
    desk._write("review_brand_evidence.json", {"verdict": "pass", "findings": []})
    review = desk.build().reviews["ig_audience"]
    assert review.verdict == "revise"
    assert review.findings[0].evidence_ids == ["B0002"]
    assert review.findings[0].claim == finding["claim"]
