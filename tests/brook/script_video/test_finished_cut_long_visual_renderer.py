from __future__ import annotations

import ast
import html
import json
import re
import shutil
from pathlib import Path

import pytest

from agents.brook.script_video.finished_cut_production import _active_store as active_store_module
from agents.brook.script_video.finished_cut_production import _brand_cards as brand_cards_module
from agents.brook.script_video.finished_cut_production import (
    _hyperframes_renderer as hyperframes_renderer_module,
)
from agents.brook.script_video.finished_cut_production import (
    _long_visual_renderer as renderer_module,
)
from agents.brook.script_video.finished_cut_production import (
    _visual_assets as visual_assets_module,
)
from agents.brook.script_video.finished_cut_production._long_visual_renderer import (
    BrowserRenderResult,
    LongVisualRenderer,
    LongVisualRenderError,
    LongVisualRenderRequest,
)
from agents.brook.script_video.finished_cut_production._projection import (
    layout_identity,
)
from agents.brook.youtube_video.visuals import chapter_card as youtube_chapter_card
from agents.brook.youtube_video.visuals.delivery import DeliveryError


class _Browser:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.recipes = []
        self.duration_delta = 0.0

    def render(self, recipe):
        self.recipes.append(recipe)
        path = self.root / f"render-{len(self.recipes)}{recipe.extension}"
        path.write_bytes(recipe.recipe_identity.encode("utf-8"))
        return BrowserRenderResult(
            path=path,
            width=recipe.canvas_width,
            height=recipe.canvas_height,
            duration_sec=recipe.duration_sec + self.duration_delta,
            has_alpha=recipe.has_alpha,
            codec_name=recipe.codec_name,
            pixel_format=recipe.pixel_format,
        )


class _BrokenBrowser:
    def render(self, recipe):
        raise RuntimeError("browser process failed")


def _render(browser, role: str, kind: str, display: str, duration_sec: float = 2.0):
    return (
        LongVisualRenderer(browser=browser)
        .render(
            LongVisualRenderRequest(
                recipe_identity=f"recipe:{role}:{display}",
                event_id=f"event-{role}",
                role=role,
                display=display,
                duration_sec=duration_sec,
                target_width=1920,
                target_height=1080,
                layout_identity=layout_identity(kind),
            )
        )
        .recipe
    )


def _variables(document: str) -> dict[str, object]:
    raw = re.search(r"data-composition-variables='(.*?)'", document, re.DOTALL)
    assert raw is not None
    return {row["id"]: row["default"] for row in json.loads(html.unescape(raw.group(1)))}


def test_chapter_uses_the_youtube_component_file_and_hero_is_unchanged(tmp_path: Path) -> None:
    browser = _Browser(tmp_path)
    chapter = _render(browser, "chapter", "fullscreen_transition", "第二章｜工作與家庭的雙重壓力")
    hero = _render(browser, "hero_title", "hero_title", "真正的選擇不是二選一")

    assert chapter.full_frame is True
    assert chapter.has_alpha is True
    assert 'data-composition-id="chapter_card"' in chapter.html_document
    assert 'data-duration="2.000000"' in chapter.html_document
    # 除了變數與時長，內容就是 YouTube 那一份檔，不是第二份實作。
    component = youtube_chapter_card.COMPOSITION_HTML.read_text(encoding="utf-8")
    assert chapter.html_document.split("<head>")[1].split("<body>")[0] in component
    assert chapter.html_document.split("<script>")[1] in component
    # 修修 2026-09-08 人眼驗過後把「章節」拿掉了——卡片上只留章節標題本身。
    assert _variables(chapter.html_document) == {
        "title": "第二章｜工作與家庭的雙重壓力",
        "font_px": 88,
    }
    # Hero 還沒換，維持 punch_card_wide tier1 + style:paper。
    assert hero.style_name == "paper"
    assert hero.font_size_px == 96
    assert hero.content_width_ratio == 0.72
    assert hero.safe_region == "lower"
    assert hero.asset_files == ()
    assert 'data-composition-id="punch_card_wide"' in hero.html_document


def test_chapter_title_font_size_does_not_track_length(tmp_path: Path) -> None:
    """同一支影片裡的章節卡必須一樣大。

    修修 2026-09-16 看蘇予昕長2（punch-L03）成品打回過「大小不一」。YouTube 線的章節卡
    依字數從 88 到 136px 縮放，長精華用同一個元件，但不跟這條縮放規則。
    """
    browser = _Browser(tmp_path)
    sizes = {
        _variables(_render(browser, "chapter", "fullscreen_transition", text).html_document)[
            "font_px"
        ]
        for text in ("先不要做", "孩子才是父母的老師", "今年撐過就好，然後永遠在撐")
    }
    assert sizes == {88}


def test_chapter_title_limit_matches_the_youtube_component(tmp_path: Path) -> None:
    fits, too_long = "字" * 14, "字" * 15
    assert youtube_chapter_card.font_px_for(fits) == brand_cards_module.CHAPTER_TITLE_FONT_PX
    with pytest.raises(DeliveryError):
        youtube_chapter_card.font_px_for(too_long)

    browser = _Browser(tmp_path)
    _render(browser, "chapter", "fullscreen_transition", fits)
    with pytest.raises(LongVisualRenderError, match="too long"):
        _render(browser, "chapter", "fullscreen_transition", too_long)
    assert len(browser.recipes) == 1


def test_name_card_splits_name_and_title_and_escapes_text(tmp_path: Path) -> None:
    browser = _Browser(tmp_path)
    card = _render(
        browser, "identity_card", "identity_card", "蘇予昕｜</script>'\"&諮商心理師", 4.0
    )

    assert 'data-composition-id="name_card"' in card.html_document
    assert _variables(card.html_document) == {
        "name": "蘇予昕",
        "title": "</script>'\"&諮商心理師",
        "title_px": 36,
        "show_sec": 4.0,
    }
    # 原字串只能以跳脫過的形式出現在屬性裡，不能提早關掉屬性或 script。
    assert card.html_document.count("</script>") == 2

    long_title = _render(browser, "identity_card", "identity_card", "蘇予昕｜" + "職" * 26, 4.0)
    assert _variables(long_title.html_document)["title_px"] == 30
    no_title = _render(browser, "identity_card", "identity_card", "蘇予昕", 4.0)
    assert _variables(no_title.html_document)["title"] == ""


def test_recipe_document_digest_describes_the_document_that_gets_rendered(tmp_path: Path) -> None:
    """摘要必須是**真的會被畫出來的那份** HTML，否則 identity 又在說謊。

    `_engine._derived_asset_request` 把這個摘要放進 recipe identity，好讓「改了卡片
    設計」能真的走到螢幕上。要是摘要跟渲染器實際用的文件對不上（參數接錯、時長
    取整方式不同），identity 就會在該變的時候不變、或在不該變的時候亂變。
    """
    browser = _Browser(tmp_path)
    renderer = LongVisualRenderer(browser=browser)

    for implementation_kind, display in (
        ("fullscreen_transition", "你誤植了快樂的因果"),
        ("identity_card", "蘇予昕｜諮商心理師"),
        ("quote_card", "致富跟聰明無關，\n跟行為有關。｜Morgan Housel《致富心態》"),
        ("concept_title", "愧疚感"),
    ):
        role = renderer_module.BROWSER_ROLE_BY_IMPLEMENTATION[implementation_kind]
        output = renderer.render(
            LongVisualRenderRequest(
                recipe_identity=f"recipe:{role}:digest",
                event_id=f"event-{role}",
                role=role,
                display=display,
                duration_sec=3.0,
                target_width=1920,
                target_height=1080,
                layout_identity=layout_identity(implementation_kind),
            )
        )
        expected = brand_cards_module.document_digest(
            output.recipe.html_document, output.recipe.asset_files
        )
        assert (
            renderer_module.recipe_document_digest(
                implementation_kind=implementation_kind,
                display=display,
                target_width=1920,
                target_height=1080,
                duration_sec=3.0,
            )
            == expected
        ), implementation_kind

    # 吃現成素材的實作不經渲染器，沒有文件可摘要。
    assert (
        renderer_module.recipe_document_digest(
            implementation_kind="stock_video",
            display="又要上班了",
            target_width=1920,
            target_height=1080,
            duration_sec=3.0,
        )
        is None
    )


def test_recipe_document_digest_moves_when_the_card_design_moves(
    monkeypatch, tmp_path: Path
) -> None:
    """改了卡片設計，摘要就要變——這是「改了設計成品卻沒動」的機械擋。

    2026-09-16 實測：章節卡字級從三階梯改成定值 104px 之後，蘇予昕長2 五張卡的
    recipe identity 一個字都沒變，`find_exact_recipe` 全數命中 9/10 那批 168px／
    128px 的舊 MOV——整個改動靜默地沒有到達螢幕，而且沒有任何 diagnostic。
    """
    kwargs = {
        "implementation_kind": "fullscreen_transition",
        "display": "你誤植了快樂的因果",
        "target_width": 1920,
        "target_height": 1080,
        "duration_sec": 3.0,
    }
    before = renderer_module.recipe_document_digest(**kwargs)
    root = tmp_path / "compositions"
    shutil.copytree(brand_cards_module._COMPOSITIONS_ROOT / "chapter_card", root / "chapter_card")
    monkeypatch.setattr(brand_cards_module, "_COMPOSITIONS_ROOT", root)
    assert before is not None
    assert renderer_module.recipe_document_digest(**kwargs) == before

    component = root / "chapter_card" / "compositions" / "chapter_card.html"
    component.write_text(
        component.read_text(encoding="utf-8").replace("#e1e1df", "#ffffff"), encoding="utf-8"
    )
    redesigned = renderer_module.recipe_document_digest(**kwargs)
    assert redesigned != before

    # 只換字型檔、HTML 一個字沒動，也必須重渲。
    font = root / "chapter_card/assets/fonts/noto-sans-tc/NotoSansTC-Black.woff2"
    font.write_bytes(font.read_bytes() + b"x")
    assert renderer_module.recipe_document_digest(**kwargs) != redesigned


def test_long_visual_recipe_is_self_contained_and_escapes_display_text(tmp_path: Path) -> None:
    browser = _Browser(tmp_path)
    renderer = LongVisualRenderer(browser=browser)

    output = renderer.render(
        LongVisualRenderRequest(
            recipe_identity="recipe:hero:escaped",
            event_id="event-hero",
            role="hero_title",
            display='<script>alert("unsafe")</script>',
            duration_sec=2.5,
            target_width=1920,
            target_height=1080,
            layout_identity=layout_identity("hero_title"),
        )
    )

    document = output.recipe.html_document
    assert "<script>alert" not in document
    assert "&lt;script&gt;alert" in document
    assert "<script src=" not in document
    assert f"font-size: {output.recipe.font_size_px}px" in document
    assert f"max-width: {output.recipe.content_width_ratio * 100:.0f}%" in document


def test_production_visual_modules_have_no_retired_visual_execution_imports() -> None:
    forbidden_import_fragments = (
        "run_short_",
        "highlight_visual_pipeline",
        "podcast_highlight_visual",
    )
    for module in (
        active_store_module,
        hyperframes_renderer_module,
        renderer_module,
        visual_assets_module,
    ):
        source = Path(module.__file__).read_text(encoding="utf-8")
        imported_names = []
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                imported_names.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported_names.append(node.module or "")
        assert not any(
            fragment in imported
            for fragment in forbidden_import_fragments
            for imported in imported_names
        )
    renderer_source = Path(renderer_module.__file__).read_text(encoding="utf-8").lower()
    assert '"orange"' not in renderer_source
    assert '"ink"' not in renderer_source
    assert '"short"' not in renderer_source


def test_browser_duration_allows_one_frame_of_container_rounding(tmp_path: Path) -> None:
    browser = _Browser(tmp_path)
    browser.duration_delta = -(1 / 30)
    renderer = LongVisualRenderer(browser=browser)

    output = renderer.render(
        LongVisualRenderRequest(
            recipe_identity="recipe:hero:rounding",
            event_id="event-hero",
            role="hero_title",
            display="保留調整空間",
            duration_sec=2.0,
            target_width=1920,
            target_height=1080,
            layout_identity=layout_identity("hero_title"),
        )
    )

    assert output.media.duration_sec == 2.0 - (1 / 30)


def test_browser_process_failure_is_normalized_at_the_adapter_seam() -> None:
    renderer = LongVisualRenderer(browser=_BrokenBrowser())

    with pytest.raises(LongVisualRenderError, match="browser rendering failed"):
        renderer.render(
            LongVisualRenderRequest(
                recipe_identity="recipe:hero:broken-browser",
                event_id="event-hero",
                role="hero_title",
                display="真正的選擇",
                duration_sec=2.0,
                target_width=1920,
                target_height=1080,
                layout_identity=layout_identity("hero_title"),
            )
        )
