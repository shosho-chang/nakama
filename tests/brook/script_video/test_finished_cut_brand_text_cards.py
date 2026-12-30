"""長精華的金句卡與重點概念 title：同一份 YouTube 元件，文字規則在 Director 那一關就擋。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agents.brook.script_video.finished_cut_production import _derived_assets, _engine
from agents.brook.script_video.finished_cut_production._brand_cards import (
    BrandCardError,
    concept_title_document,
    concept_title_text,
    quote_card_document,
    quote_card_text,
)
from agents.brook.script_video.finished_cut_production._context import (
    CueAnchor,
    CutSourceRange,
    EditorialCutContext,
)
from agents.brook.script_video.finished_cut_production._records import DirectorEventProposal
from agents.brook.youtube_video.visuals import concept_title as youtube_concept_title
from agents.brook.youtube_video.visuals import quote_card as youtube_quote_card

GOOD_QUOTE = "致富跟聰明無關，\n跟行為有關。｜Morgan Housel《致富心態》"


def test_quote_card_splits_lines_and_source() -> None:
    lines, who = quote_card_text(GOOD_QUOTE)

    assert lines == ("致富跟聰明無關，", "跟行為有關。")
    assert "Morgan Housel《致富心態》" in who


@pytest.mark.parametrize(
    "display",
    [
        "沒有出處的一句話",
        "只有分隔號｜",
        "｜只有出處",
        "\n".join(["一行", "兩行", "三行", "四行"]) + "｜某人",
        "字" * 46 + "｜某人",
    ],
)
def test_quote_card_refuses_missing_source_or_text_that_does_not_fit(display: str) -> None:
    with pytest.raises(BrandCardError):
        quote_card_text(display)


def test_concept_title_is_one_short_line() -> None:
    assert concept_title_text("愧疚感") == "愧疚感"
    assert concept_title_text("字" * 12) == "字" * 12
    for display in ("字" * 13, "第一行\n第二行"):
        with pytest.raises(BrandCardError):
            concept_title_text(display)


def test_both_cards_render_the_youtube_component_files_and_escape_text() -> None:
    size = {"canvas_width": 1920, "canvas_height": 1080}
    quote = quote_card_document(display="</script>'\"｜某人", duration_sec=5.0, **size)
    concept = concept_title_document(display="</script>'\"", duration_sec=3.0, **size)

    for document, module in ((quote, youtube_quote_card), (concept, youtube_concept_title)):
        component = module.COMPOSITION_HTML.read_text(encoding="utf-8")
        assert document.html.split("<head>")[1].split("<body>")[0] in component
        assert document.html.count("</script>") == component.count("</script>")


def test_hold_times() -> None:
    assert _derived_assets.readable_floor_sec("quote_card", GOOD_QUOTE) == 4.0
    assert _derived_assets.readable_floor_sec("concept_title", "愧疚感") == 2.5
    ceilings = _derived_assets._PLACEMENT_DURATION_CEILINGS_SEC
    assert (ceilings["quote_card"], ceilings["concept_title"]) == (9.0, 4.0)


@pytest.mark.parametrize(
    ("semantic_kind", "display", "accepted"),
    [
        ("quote_card", GOOD_QUOTE, True),
        ("quote_card", "沒有出處的一句話", False),
        ("concept_title", "愧疚感", True),
        ("concept_title", "這是一句太長放不進字牌的完整主張", False),
    ],
)
def test_director_stage_rejects_card_text_that_cannot_be_rendered(
    semantic_kind: str, display: str, accepted: bool
) -> None:
    context = EditorialCutContext(
        episode_id="ep",
        cut_id="value-L01",
        format="long",
        editorial_master_id="a" * 64,
        tight_cut_id="tight-1",
        duration_sec=600.0,
        source_ranges=(CutSourceRange(0.0, 600.0),),
        cues=(CueAnchor("cue-1", "講者說的話", 10.0, 15.0, "section-1"),),
    )
    event = DirectorEventProposal(
        event_id="event-1",
        master_cue_ids=("cue-1",),
        intent="讓觀眾記住",
        display=display,
        semantic_kind=semantic_kind,
        intentional_aroll=False,
    )
    result = _engine._events_for_acceptance(
        SimpleNamespace(editorial_context=context),
        SimpleNamespace(stage="director", scope="full_stage", event_id=None, events=()),
        SimpleNamespace(events=(event,), components=()),
    )

    assert (result is not None) is accepted
