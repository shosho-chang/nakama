from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from PIL import Image

from agents.brook.podcast_carousel_render import (
    _content_sha,
    _write_render_input,
    render_carousel,
    snapshot_template,
    with_current_layout,
)
from shared.schemas.podcast_carousel import (
    CarouselLayoutOverridesV1,
    CoverLayoutOverride,
    PageTextLayoutOverrideV1,
    PodcastCarouselCopySpecV1,
    TextLayoutOverrideV1,
    receipt_for,
)

CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
DESIGN_TEMPLATE = Path(
    r"E:\Company\02_品牌資源_BrandAssets\Shosho Abnormal Universe Design System"
    r"\templates\ig-carousel-episode"
)
REVIEWED_TEMPLATE_FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "podcast_carousel"
    / "PodcastCarouselRender.html"
)
SHA = "a" * 64


def _template(tmp_path: Path) -> Path:
    root = tmp_path / "design"
    template = root / "templates" / "ig-carousel-episode"
    template.mkdir(parents=True)
    for relative in (
        "assets/logo/face-mark-black.png",
        "assets/logo/podcast-cover-white-on-orange.png",
        "assets/patterns/shards-orange-on-gray.png",
    ):
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGBA", (8, 8), "#F04F23").save(target)
    (template / "PodcastCarouselRender.html").write_text(
        """<!doctype html>
<html><head><!--__BASE_HREF__--><style>
html,body{margin:0;width:1080px;height:1080px;overflow:hidden}
#canvas{width:1080px;height:1080px;background:#f1eee8;color:#111;font:72px sans-serif}
</style></head><body><div id="canvas"></div><script>
const spec=/*__CAROUSEL_SPEC__*/null;
const assets=/*__CAROUSEL_ASSETS__*/null;
const index=Number(new URLSearchParams(location.search).get('page')||0);
document.querySelector('#canvas').textContent=spec.pages[index].role+' '+Object.keys(assets).length;
const fitTargets=[{
  node:document.querySelector('#canvas'),region:'headline',start:72,
  absoluteMin:40,minReadable:48,lineHeight:1
}];
const fit=()=>{
  const diagnostics={status:'fit',regions:{},notes:[]};
  for(const item of fitTargets){
    let size=item.start;
    item.node.style.fontSize=`${size}px`;
    diagnostics.regions[item.region]=size;
  }
  document.body.dataset.fitDiagnostics=JSON.stringify(diagnostics);
  document.body.dataset.ready="1";
};
fit();
</script></body></html>""",
        encoding="utf-8",
    )
    return template


def _spec() -> PodcastCarouselCopySpecV1:
    evidence = {
        "evidence_id": "ev-1",
        "source_path": "transcript_prose.md",
        "source_sha256": SHA,
        "speaker": "guest",
        "text": "source excerpt",
        "t0": 1,
        "t1": 2,
    }
    pages = [
        {
            "role": "cover",
            "page_id": "cover",
            "headline": "A useful failure",
            "emphasis": "failure",
            "guest_name": "Guest",
            "guest_title": "Researcher",
            "cutout": "guest.png",
            "evidence": [evidence],
        },
        {
            "role": "hook",
            "page_id": "hook",
            "question": "Why do we only see success?",
            "emphasis": "only see success",
            "bridge": "Look behind the selection process.",
            "evidence": [evidence],
        },
        {
            "role": "point",
            "page_id": "point-one",
            "headline": "Algorithms hide weak attempts",
            "emphasis": "hide weak attempts",
            "body": "The audience mostly sees work that survives.",
            "evidence": [evidence],
        },
        {
            "role": "quote",
            "page_id": "quote",
            "variant": "B",
            "text": "People see the part that worked.",
            "emphasis": "part that worked",
            "guest_name": "Guest",
            "guest_cutout": "guest.png",
            "host_question": "How do you stay consistent?",
            "host_question_evidence": [{**evidence, "evidence_id": "ev-host", "speaker": "host"}],
            "host_cutout": "host.png",
            "evidence": [evidence],
        },
        {
            "role": "cta",
            "page_id": "cta",
            "episode_topic": "The failures we do not see",
            "emphasis": "failures we do not see",
            "evidence": [evidence],
        },
    ]
    return PodcastCarouselCopySpecV1.model_validate(
        {
            "episode_id": "ep120",
            "revision": "r001",
            "episode": {
                "number": 120,
                "topic": "Creative consistency",
                "guest_name": "Guest",
                "guest_title": "Researcher",
            },
            "pages": pages,
            "publish_compatibility": "api_compatible",
        }
    )


def test_template_snapshot_is_content_addressed(tmp_path: Path):
    template = _template(tmp_path)
    first = snapshot_template(template, tmp_path / "package")
    second = snapshot_template(template, tmp_path / "package")
    assert first == second
    assert Path(first.root, "PodcastCarouselRender.html").is_file()


def test_cover_layout_override_is_injected_and_changes_deterministic_content_hash(tmp_path: Path):
    template = _template(tmp_path)
    package = tmp_path / "package"
    snapshot = snapshot_template(template, package)
    cutouts = tmp_path / "cutouts"
    cutouts.mkdir()
    for name in ("guest.png", "host.png"):
        Image.new("RGBA", (48, 48), "#00000000").save(cutouts / name)
    original = _spec()
    edited = original.model_copy(
        update={
            "layout_overrides": CarouselLayoutOverridesV1(
                cover=CoverLayoutOverride(
                    guest_right_px=-180,
                    guest_bottom_px=-90,
                    guest_height_px=980,
                    title_font_size_px=112,
                )
            )
        }
    )
    destination = tmp_path / "render_input.html"
    _write_render_input(
        snapshot=snapshot,
        spec=edited,
        cutouts_dir=cutouts,
        destination=destination,
    )
    source = destination.read_text(encoding="utf-8")
    assert "data-carousel-layout-overrides" in source
    assert "right:-180px!important" in source
    assert "--type-cover-title:112px" in source
    assert "window.__carouselRefit=()=>" in source
    assert "item.node.dataset.fitStart" in source
    assert "return diagnostics" in source
    assert _content_sha(original, 0, snapshot.sha256, cutouts) != _content_sha(
        edited, 0, snapshot.sha256, cutouts
    )


@pytest.mark.skipif(not DESIGN_TEMPLATE.is_dir(), reason="canonical design template required")
def test_text_layout_uses_canonical_editor_patch_and_locks_user_font_size(tmp_path: Path):
    snapshot = snapshot_template(DESIGN_TEMPLATE, tmp_path / "package")
    cutouts = tmp_path / "cutouts"
    cutouts.mkdir()
    for name in ("guest.png", "host.png"):
        Image.new("RGBA", (48, 48), "#00000000").save(cutouts / name)
    original = _spec()
    edited = original.model_copy(
        update={
            "layout_overrides": CarouselLayoutOverridesV1(
                text_regions=[
                    PageTextLayoutOverrideV1(
                        page_id="hook",
                        role="hook",
                        region="question",
                        values=TextLayoutOverrideV1(
                            x_px=64,
                            y_px=240,
                            width_px=880,
                            font_start_px=104,
                            lines=["Why do we ", "only see success?"],
                        ),
                    ),
                ]
            ),
        }
    )
    destination = tmp_path / "render_input.html"
    _write_render_input(
        snapshot=snapshot,
        spec=edited,
        cutouts_dir=cutouts,
        destination=destination,
    )
    source = destination.read_text(encoding="utf-8")
    assert "window.applyEditorPatch=" in source
    assert 'item.node.dataset.fitLocked!=="true"' in source
    assert "applyManualLines" in source
    assert "font_start_px" in source
    assert "editor text regions overlap" in source
    assert "editorProtectedCollisions" in source
    assert "editor text/protected collision" in source
    assert "editor text containment failure" in source
    assert '".podcast-cover"' in source
    assert '".search"' in source
    assert '".platforms"' in source
    assert '".bubble"' in source
    assert '".quote-a .guest"' in source
    assert "editorRect.right>editorSafeRight+overflowTolerance" in source
    assert "editorRect.bottom>editorSafeBottom+overflowTolerance" in source
    assert _content_sha(original, 1, snapshot.sha256, cutouts) != _content_sha(
        edited, 1, snapshot.sha256, cutouts
    )


def test_design_system_cover_and_cta_use_reviewed_visual_contract():
    assert REVIEWED_TEMPLATE_FIXTURE.is_file(), "reviewed visual-contract fixture is required"
    source = REVIEWED_TEMPLATE_FIXTURE.read_text(encoding="utf-8")

    assert ".cover .em-orange{display:inline-block;color:var(--white)" in source
    assert "cover-headline-zone" in source
    assert ".cta-title .em-orange{color:var(--white)" in source
    assert "richWithPreferredBreak(title,page.episode_topic,page.emphasis" in source
    assert 'createElementNS("http://www.w3.org/2000/svg","svg")' in source
    assert 'aria-label",name' in source
    assert '[["AP","Apple Podcasts"],["S","Spotify"],["YT","YouTube"]]' not in source
    assert "cover headline/cutout overlap" in source
    assert "--cover-cutout-overlap-limit:240px" in source
    assert "right:-260px;bottom:-130px;height:900px;width:auto;z-index:4" in source
    assert "--type-cover-title:106px" in source
    assert "richCover(title,page.headline,page.emphasis)" in source
    assert 'text.slice(0,emphasisAt)),el("br")' in source
    assert "--type-hook-title:104px" in source
    assert "--hook-optical-lift:-22px" in source
    assert "--type-point-title:72px" in source
    assert "--type-point-body:44px" in source
    assert "--point-optical-lift:-20px" in source
    assert "--cta-logo-top:185px" in source
    assert ".point .ghost-number{position:absolute;right:-40px;top:-70px" in source
    assert "transform:translateY(var(--point-optical-lift))" in source
    assert "#canvas.hook{background:var(--orange)}" in source
    assert ".hook .em-box{color:var(--ink);background:var(--white);border:0" in source
    assert "border:0;display:inline-block" in source
    assert "display:inline-block;white-space:nowrap" in source
    assert "padding:12px 18px;line-height:1" in source
    assert "transform:rotate(var(--emphasis-tilt,-1.5deg))" in source
    assert 'canvas.style.setProperty("--emphasis-tilt",`${emphasisTilt}deg`)' in source
    assert "--cover-emphasis-gap:18px" in source
    assert "--cover-emphasis-pad-top:10px" in source
    assert "--cover-emphasis-pad-bottom:22px" in source
    assert "--cover-emphasis-pad-x:24px" in source
    assert 'target(title,"cover.headline",typeSize("--type-cover-title"),104,92,1.05)' in source


@pytest.mark.skipif(not CHROME.is_file(), reason="system Chrome required")
def test_render_outputs_exact_images_and_reuses_unchanged_pages(tmp_path: Path):
    template = _template(tmp_path)
    cutouts = tmp_path / "cutouts"
    cutouts.mkdir()
    for name in ("guest.png", "host.png"):
        Image.new("RGBA", (48, 48), "#00000000").save(cutouts / name)
    package = tmp_path / "ig-carousel"

    first = render_carousel(
        spec=_spec(),
        package_root=package,
        template_dir=template,
        cutouts_dir=cutouts,
        chrome=CHROME,
    )
    mtimes = {page.page_id: Path(page.image.path).stat().st_mtime_ns for page in first.pages}
    second = render_carousel(
        spec=_spec(),
        package_root=package,
        template_dir=template,
        cutouts_dir=cutouts,
        chrome=CHROME,
    )

    assert len(first.pages) == 5
    assert first == second
    assert all(page.fit.status == "fit" for page in first.pages)
    for page in second.pages:
        image_path = Path(page.image.path)
        assert receipt_for(image_path) == page.image
        assert image_path.stat().st_mtime_ns == mtimes[page.page_id]
        with Image.open(image_path) as image:
            assert image.size == (1080, 1350)
    assert receipt_for(package / "revisions" / "r001" / "render_input.html") == second.render_input
    current = json.loads((package / "current.json").read_text(encoding="utf-8"))
    assert current["revision"] == "r001"


@pytest.mark.skipif(
    not CHROME.is_file() or not DESIGN_TEMPLATE.is_dir(),
    reason="system Chrome and local Design System required",
)
def test_real_design_system_template_renders_every_page_role(tmp_path: Path):
    cutouts = tmp_path / "cutouts"
    cutouts.mkdir()
    Image.new("RGBA", (600, 900), "#00000000").save(cutouts / "guest.png")
    Image.new("RGBA", (600, 900), "#00000000").save(cutouts / "host.png")
    package = tmp_path / "design-system-smoke"

    manifest = render_carousel(
        spec=_spec(),
        package_root=package,
        template_dir=DESIGN_TEMPLATE,
        cutouts_dir=cutouts,
        chrome=CHROME,
    )

    assert [page.role for page in manifest.pages] == ["cover", "hook", "point", "quote", "cta"]
    assert all(Path(page.image.path).is_file() for page in manifest.pages)
    assert all(page.fit.status == "fit" for page in manifest.pages)
    assert manifest.pages[0].fit.regions["cover.cutout_height"] >= 880
    assert manifest.pages[0].fit.regions["cover.headline_cutout_overlap_y"] <= 240
    assert (
        manifest.pages[0].fit.regions["cover.headline"]
        > manifest.pages[2].fit.regions["point.headline"]
    )
    assert manifest.pages[0].fit.regions["cover.emphasis_gap"] >= 12
    assert manifest.pages[0].fit.regions["cover.emphasis_padding_x"] >= 20
    assert manifest.pages[0].fit.regions["cover.emphasis_padding_top"] >= 10
    assert manifest.pages[0].fit.regions["cover.emphasis_padding_top"] == 10
    assert manifest.pages[0].fit.regions["cover.emphasis_padding_bottom"] == 22
    assert (
        manifest.pages[0].fit.regions["cover.emphasis_padding_left"]
        == manifest.pages[0].fit.regions["cover.emphasis_padding_right"]
    )
    assert manifest.pages[1].fit.regions["hook.background_is_orange"] == 1
    assert manifest.pages[1].fit.regions["hook.emphasis_fill_is_white"] == 1
    assert manifest.pages[1].fit.regions["hook.emphasis_lines"] == 1
    assert manifest.pages[1].fit.regions["hook.content_top"] <= 600
    assert manifest.pages[2].fit.regions["emphasis.rotation_deg"] == -1.5
    assert manifest.pages[2].fit.regions["point.body"] >= 40
    assert manifest.pages[2].fit.regions["point.emphasis_lines"] == 1
    assert manifest.pages[2].fit.regions["point.emphasis_padding_top"] == 12
    assert manifest.pages[2].fit.regions["point.emphasis_padding_bottom"] == 12
    assert manifest.pages[2].fit.regions["point.emphasis_padding_left"] == 18
    assert manifest.pages[2].fit.regions["point.emphasis_padding_right"] == 18
    assert manifest.pages[2].fit.regions["point.content_top"] <= 516
    assert manifest.pages[3].fit.regions["quote.answer_cutout_overlap"] == 0
    assert manifest.pages[3].fit.regions["quote.question_divider_gap"] >= 24
    assert manifest.pages[4].fit.regions["cta.logo_gap_delta"] <= 16
    render_input = (package / "revisions" / "r001" / "render_input.html").read_text(
        encoding="utf-8"
    )
    assert "留言告訴我" not in render_input
    assert ".engagement" not in render_input
    with Image.open(manifest.pages[-1].image.path).convert("RGB") as cta:
        assert cta.getpixel((12, 1068)) == (40, 37, 37)


@pytest.mark.skipif(
    not CHROME.is_file() or not DESIGN_TEMPLATE.is_dir(),
    reason="system Chrome and local Design System required",
)
def test_cover_editor_canonical_baseline_remains_fit(tmp_path: Path):
    cutouts = tmp_path / "cutouts"
    cutouts.mkdir()
    Image.new("RGBA", (600, 900), "#00000000").save(cutouts / "guest.png")
    Image.new("RGBA", (600, 900), "#00000000").save(cutouts / "host.png")
    payload = _spec().model_dump(mode="json")
    payload["pages"][0]["headline"] = "內容爆量，泛科學怎麼活？"
    payload["pages"][0]["emphasis"] = "怎麼活"
    payload["layout_overrides"]["text_regions"] = [
        {
            "page_id": "cover",
            "role": "cover",
            "region": "headline",
            "values": {
                "x_px": 64,
                "y_px": 168,
                "width_px": 976,
                "font_start_px": 106,
                "lines": None,
            },
        }
    ]
    spec = PodcastCarouselCopySpecV1.model_validate(payload)

    manifest = render_carousel(
        spec=spec,
        package_root=tmp_path / "canonical-cover-baseline",
        template_dir=DESIGN_TEMPLATE,
        cutouts_dir=cutouts,
        chrome=CHROME,
    )

    cover = manifest.pages[0].fit
    assert cover.status == "fit", cover.notes
    assert not any("cover.headline exceeds its editor safe region" in note for note in cover.notes)
    for dimension in (
        "scroll_overflow_x",
        "scroll_overflow_y",
        "left_overflow",
        "top_overflow",
        "right_overflow",
        "bottom_overflow",
    ):
        assert cover.regions[f"cover.headline.editor_{dimension}"] <= 24
    assert cover.regions["cover.headline_cutout_overlap_y"] <= 240


@pytest.mark.skipif(
    not CHROME.is_file() or not DESIGN_TEMPLATE.is_dir(),
    reason="system Chrome and local Design System required",
)
def test_quote_a_text_cannot_collide_with_protected_guest_or_escape_bubble(tmp_path: Path):
    cutouts = tmp_path / "cutouts"
    cutouts.mkdir()
    Image.new("RGBA", (600, 900), "#00000000").save(cutouts / "guest.png")
    Image.new("RGBA", (600, 900), "#00000000").save(cutouts / "host.png")
    payload = _spec().model_dump(mode="json")
    payload["episode"]["number"] = 121
    quote_page = next(page for page in payload["pages"] if page["page_id"] == "quote")
    quote_page["variant"] = "A"
    quote_page["host_question"] = None
    quote_page["host_question_evidence"] = []
    quote_page["host_cutout"] = None
    payload["layout_overrides"]["text_regions"] = [
        {
            "page_id": "quote",
            "role": "quote",
            "region": "text",
            "values": {
                "x_px": 600,
                "y_px": 640,
                "width_px": 400,
                "font_start_px": 68,
                "lines": None,
            },
        }
    ]
    manifest = render_carousel(
        spec=PodcastCarouselCopySpecV1.model_validate(payload),
        package_root=tmp_path / "protected-quote",
        template_dir=DESIGN_TEMPLATE,
        cutouts_dir=cutouts,
        chrome=CHROME,
    )

    quote = next(page.fit for page in manifest.pages if page.page_id == "quote")
    assert quote.status == "needs_review"
    assert any(
        "editor text/protected collision" in note or "editor text containment failure" in note
        for note in quote.notes
    ), quote.notes


def test_quote_geometry_override_reaches_both_quote_variants():
    """金句的去背照位置原本只活在算圖 CSS 裡，override 進不去，改了也不會出圖。"""
    from agents.brook.podcast_carousel_render import _layout_override_markup
    from shared.schemas.podcast_carousel import CarouselLayoutOverridesV1, GuestLayoutOverride

    class _Spec:
        layout_overrides = CarouselLayoutOverridesV1(
            quote=GuestLayoutOverride(guest_right_px=-80, guest_bottom_px=-30, guest_height_px=400)
        )

    markup = _layout_override_markup(_Spec())
    assert ".quote-a .guest,.quote-b .guest-panel img{" in markup
    assert "right:-80px!important" in markup
    assert "bottom:-30px!important" in markup
    assert "height:400px!important" in markup


def test_no_quote_override_leaves_each_variant_on_its_own_render_default():
    """沒有 override 就完全不出手——A 版與 B 版的預設值本來就不同。"""
    from agents.brook.podcast_carousel_render import _layout_override_markup
    from shared.schemas.podcast_carousel import CarouselLayoutOverridesV1

    class _Spec:
        layout_overrides = CarouselLayoutOverridesV1()

    markup = _layout_override_markup(_Spec())
    assert ".quote-a" not in markup
    assert ".cover .guest" not in markup


def test_inlined_cutout_order_is_stable_across_processes(tmp_path, monkeypatch):
    """render input 必須是決定性的，否則修正單完成時的「重建比對」會隨機失敗。

    原本內嵌素材的鍵順序來自 `set` 的迭代順序，而 `set` 對字串的順序在不同行程
    之間會變（PYTHONHASHSEED 隨機化）。2026-09-02 實測：r003 的重建在第
    983,592 個 byte 起分歧，只因為 `guest_thumb_v10_serious` 與
    `guest_v5_explaining` 的先後對調。
    """
    import inspect

    from agents.brook import podcast_carousel_render as module

    source = inspect.getsource(module._write_render_input)
    assert "cutout_names = sorted(" in source, "內嵌素材清單必須排序，不能靠 set 順序"
    # 迭代它的迴圈也不可以再退回 set
    body = source[source.index("cutout_names = sorted(") :]
    assert "for name in cutout_names:" in body


@pytest.mark.skipif(
    not CHROME.is_file() or not DESIGN_TEMPLATE.is_dir(),
    reason="system Chrome and local Design System required",
)
@pytest.mark.parametrize(
    "text",
    [
        "我內心還是有一種害怕，因為我太習慣 5 號拿到不錯的薪水了。",
        "其實我那時候想得很簡單，就是先把手上這一個案子做好，做完一個再做下一個，"
        "做到有一天我發現我已經不用去找客戶了。",
    ],
)
def test_quote_a_words_stay_clear_of_the_bubble_outline(tmp_path: Path, text: str):
    """2026-12-22 傑克飛副本：金句第一個字壓在橢圓框線上，診斷卻是 fit。"""
    cutouts = tmp_path / "cutouts"
    cutouts.mkdir()
    Image.new("RGBA", (600, 900), "#00000000").save(cutouts / "guest.png")
    Image.new("RGBA", (600, 900), "#00000000").save(cutouts / "host.png")
    payload = _spec().model_dump(mode="json")
    page = next(page for page in payload["pages"] if page["page_id"] == "quote")
    page.update(
        variant="A",
        host_question=None,
        host_question_evidence=[],
        host_cutout=None,
        text=text,
        emphasis=text[:4],
    )
    payload["episode"]["number"] = 121
    manifest = render_carousel(
        spec=PodcastCarouselCopySpecV1.model_validate(payload),
        package_root=tmp_path / "quote-bubble",
        template_dir=DESIGN_TEMPLATE,
        cutouts_dir=cutouts,
        chrome=CHROME,
    )
    quote = next(page for page in manifest.pages if page.page_id == "quote")
    assert quote.fit.status == "fit", quote.fit.notes
    # 框線內側 8px 走一圈（避開右下角的尾巴）：全部是白的才算沒有字壓到邊
    left, top, right, bottom = 62 + 18, 200 + 18, 1018 - 18, 740 - 18
    rx, ry_top, ry_bottom = (right - left) * 0.48, (bottom - top) * 0.48, (bottom - top) * 0.44
    with Image.open(quote.image.path).convert("RGB") as image:
        for step in range(180, 360, 2):
            angle = math.radians(step)
            dx = math.cos(angle) * rx
            x = (left + rx if dx < 0 else right - rx) + dx
            assert (
                min(image.getpixel((round(x), round(top + ry_top + math.sin(angle) * ry_top))))
                > 240
            )
            y = bottom - ry_bottom - math.sin(angle) * ry_bottom
            assert min(image.getpixel((round(x), round(y)))) > 240


@pytest.mark.skipif(
    not CHROME.is_file() or not DESIGN_TEMPLATE.is_dir(),
    reason="system Chrome and local Design System required",
)
def test_moved_text_still_keeps_words_whole(tmp_path: Path):
    """2026-12-24 傑克飛：金句拉過位置之後，「增長」被拆成兩行。"""
    cutouts = tmp_path / "cutouts"
    cutouts.mkdir()
    Image.new("RGBA", (600, 900), "#00000000").save(cutouts / "guest.png")
    Image.new("RGBA", (600, 900), "#00000000").save(cutouts / "host.png")
    payload = _spec().model_dump(mode="json")
    page = next(page for page in payload["pages"] if page["page_id"] == "quote")
    page.update(
        variant="A",
        host_question=None,
        host_question_evidence=[],
        host_cutout=None,
        text="一件事情如果只用「做做」的心態，那就是副業，可是如果用創業心態的話，"
        "它就會是一個實打實可以持續增長的事業。",
        emphasis="可以持續增長的事業",
    )
    payload["episode"]["number"] = 121
    spec = PodcastCarouselCopySpecV1.model_validate(payload).model_copy(
        update={
            "layout_overrides": CarouselLayoutOverridesV1(
                text_regions=[
                    PageTextLayoutOverrideV1(
                        page_id="quote",
                        role="quote",
                        region="text",
                        values=TextLayoutOverrideV1(
                            x_px=136, y_px=344, width_px=832, font_start_px=52
                        ),
                    )
                ]
            )
        }
    )
    manifest = render_carousel(
        spec=spec,
        package_root=tmp_path / "moved-quote",
        template_dir=DESIGN_TEMPLATE,
        cutouts_dir=cutouts,
        chrome=CHROME,
    )
    quote = next(page for page in manifest.pages if page.page_id == "quote")
    assert quote.fit.status == "fit", quote.fit.notes
    with Image.open(quote.image.path).convert("RGB") as image:
        orange = [
            any(r > 220 and 80 < g < 150 and b < 90 for r, g, b in row)
            for row in ([image.getpixel((x, y)) for x in range(140, 960)] for y in range(300, 700))
        ]
    rows = sum(1 for before, now in zip([False, *orange], orange) if now and not before)
    assert rows == 1, "重點字被拆成兩行"


@pytest.mark.skipif(
    not CHROME.is_file() or not DESIGN_TEMPLATE.is_dir(),
    reason="system Chrome and local Design System required",
)
def test_title_never_ends_on_a_stray_word(tmp_path: Path):
    """2026-12-22 傑克飛副本：hook 最後一行只剩「來？」；代理要改字才避得開。"""
    cutouts = tmp_path / "cutouts"
    cutouts.mkdir()
    Image.new("RGBA", (600, 900), "#00000000").save(cutouts / "guest.png")
    Image.new("RGBA", (600, 900), "#00000000").save(cutouts / "host.png")
    payload = _spec().model_dump(mode="json")
    page = next(page for page in payload["pages"] if page["role"] == "hook")
    page.update(question="一邊上班，要怎麼把自己的事業做起來？", emphasis="一邊上班")
    manifest = render_carousel(
        spec=PodcastCarouselCopySpecV1.model_validate(payload),
        package_root=tmp_path / "title-wrap",
        template_dir=DESIGN_TEMPLATE,
        cutouts_dir=cutouts,
        chrome=CHROME,
    )
    hook = next(page for page in manifest.pages if page.role == "hook")
    lines = _white_lines(hook.image.path)
    assert lines[-1] > max(lines) * 0.6, lines


def _white_lines(path: Path) -> list[int]:
    """每一行白字的最右邊；行與行之間是整列沒有白點。"""
    with Image.open(path).convert("RGB") as image:
        white = [
            [x for x in range(1080) if min(image.getpixel((x, y))) > 240] for y in range(130, 720)
        ]
    lines: list[int] = []
    previous_blank = True
    for row in white:
        if row and previous_blank:
            lines.append(0)
        if row:
            lines[-1] = max(lines[-1], row[-1])
        previous_blank = not row
    return lines


@pytest.mark.skipif(
    not CHROME.is_file() or not DESIGN_TEMPLATE.is_dir(),
    reason="system Chrome and local Design System required",
)
@pytest.mark.parametrize("emphasis", ["第二曲線", "在下班後啟動自己的第二曲線"])
def test_highlight_box_does_not_strand_the_words_before_it(tmp_path: Path, emphasis: str):
    """2026-12-23 修修：「這地方的排版很奇怪吧？」——「要怎麼」三個字自成一行。"""
    cutouts = tmp_path / "cutouts"
    cutouts.mkdir()
    Image.new("RGBA", (600, 900), "#00000000").save(cutouts / "guest.png")
    Image.new("RGBA", (600, 900), "#00000000").save(cutouts / "host.png")
    payload = _spec().model_dump(mode="json")
    page = next(page for page in payload["pages"] if page["role"] == "hook")
    page.update(
        question="一個還在上班、不敢裸辭的人，要怎麼在下班後啟動自己的第二曲線？",
        emphasis=emphasis,
        bridge="很多人會說，要創業就要裸辭、要 all in。傑克飛選擇繼續上班，下班後再幫客戶做網站，"
        "後來才辭掉工作專心創業。他說現在花的時間只有以前在外商的六分之一。",
    )
    manifest = render_carousel(
        spec=PodcastCarouselCopySpecV1.model_validate(payload),
        package_root=tmp_path / "box-wrap",
        template_dir=DESIGN_TEMPLATE,
        cutouts_dir=cutouts,
        chrome=CHROME,
    )
    hook = next(page for page in manifest.pages if page.role == "hook")
    lines = _white_lines(hook.image.path)
    assert min(lines) > max(lines) * 0.45, lines
    if emphasis == "第二曲線":  # 框夠短，字就夠大，也不會頂到節目名或箭頭
        assert hook.fit.status == "fit", hook.fit.notes
        assert hook.fit.regions["hook.question"] >= 90


def _dark_lines(path: Path, top: int = 680) -> list[tuple[int, int, int]]:
    """``top`` 以下、內文每一行的（上緣, 下緣, 最右邊），看深色字；背景的大問號比較淺，不算。"""
    with Image.open(path).convert("RGB") as image:
        rows = [
            [x for x in range(60, 1030) if max(image.getpixel((x, y))) < 90]
            for y in range(top, 1240)
        ]
    lines: list[list[int]] = []
    blank = True
    for y, row in enumerate(rows, start=top):
        if row and blank:
            lines.append([y, y, 0])
        if row:
            lines[-1][1:] = [y, max(lines[-1][2], row[-1])]
        blank = not row
    return [tuple(line) for line in lines if line[1] - line[0] > 14]


@pytest.mark.skipif(
    not CHROME.is_file() or not DESIGN_TEMPLATE.is_dir(),
    reason="system Chrome and local Design System required",
)
def test_opening_promise_is_its_own_paragraph(tmp_path: Path):
    """修修 2026-12-23：第 2 張的內文要給承諾。最後一句自成一段，只有一句的舊卡不變。"""
    cutouts = tmp_path / "cutouts"
    cutouts.mkdir()
    Image.new("RGBA", (600, 900), "#00000000").save(cutouts / "guest.png")
    Image.new("RGBA", (600, 900), "#00000000").save(cutouts / "host.png")

    def gaps(name: str, bridge: str) -> list[int]:
        payload = _spec().model_dump(mode="json")
        page = next(page for page in payload["pages"] if page["role"] == "hook")
        page.update(
            question="只用下班的時間，真的做得出一份事業嗎？", emphasis="一份事業", bridge=bridge
        )
        manifest = render_carousel(
            spec=PodcastCarouselCopySpecV1.model_validate(payload),
            package_root=tmp_path / name,
            template_dir=DESIGN_TEMPLATE,
            cutouts_dir=cutouts,
            chrome=CHROME,
        )
        hook = next(page for page in manifest.pages if page.role == "hook")
        assert hook.fit.status == "fit", hook.fit.notes
        lines = _dark_lines(hook.image.path, top=760)
        return [after[0] - before[0] for before, after in zip(lines, lines[1:])]

    first = "傑克飛還在上班的時候，就利用下班時間幫客戶做網站，到現在已經服務超過三百家企業"
    promise = (
        "如果你也正在上班，但又想開始自己的副業，他這一路上的 5 個心法，一定可以給你很多收穫喔。"
    )
    two = gaps("two", f"{first}。{promise}")
    assert len(two) == 3 and two[1] > max(two[0], two[2]) + 8, two
    one = gaps("one", f"{first}，{promise}")
    assert max(one) - min(one) < 8, one


@pytest.mark.skipif(
    not CHROME.is_file() or not DESIGN_TEMPLATE.is_dir(),
    reason="system Chrome and local Design System required",
)
def test_breaks_become_paragraphs_with_the_same_gap_on_every_card(tmp_path: Path):
    """修修 2026-12-24：「我希望段落跟段落中間的間隔要比句跟句中間的間隔大，但是也不要大太多」。"""
    cutouts = tmp_path / "cutouts"
    cutouts.mkdir()
    Image.new("RGBA", (600, 900), "#00000000").save(cutouts / "guest.png")
    Image.new("RGBA", (600, 900), "#00000000").save(cutouts / "host.png")
    payload = _spec().model_dump(mode="json")
    hook = next(page for page in payload["pages"] if page["role"] == "hook")
    hook.update(question="真的做得到嗎？", emphasis="做得到")
    # 他在第 2 頁空了一行、第 3 頁只換行，兩張看起來要一樣
    hook["bridge"] = "大概做到第六個案子的時候。\n\n他發現這個真的可以做。"
    point = next(page for page in payload["pages"] if page["role"] == "point")
    point.update(headline="先跑再說", emphasis="先跑")
    point["body"] = "大概做到第六個案子的時候。\n他發現這個真的可以做。"
    manifest = render_carousel(
        spec=PodcastCarouselCopySpecV1.model_validate(payload),
        package_root=tmp_path / "gaps",
        template_dir=DESIGN_TEMPLATE,
        cutouts_dir=cutouts,
        chrome=CHROME,
    )
    for role, region, size in (("hook", "hook.bridge", 42), ("point", "point.body", 44)):
        card = next(page for page in manifest.pages if page.role == role)
        assert card.fit.status == "fit", card.fit.notes
        assert card.fit.regions[region] == size
        lines = _dark_lines(card.image.path, top=580)
        # 行距是字級的 1.5 倍，換段是 2 倍
        assert lines[-1][0] - lines[-2][0] == pytest.approx(size * 2, abs=5), role

    render_input = Path(manifest.render_input.path).read_text(encoding="utf-8")
    assert with_current_layout(render_input) == render_input


def test_preview_of_an_older_revision_uses_the_current_layout():
    """2026-12-24 傑克飛：r002 的預覽用舊排版，空一行就真的空一整行、只換行就完全不留空。"""
    old = (
        "<script>const canvas=1;"
        "\n  const wordWrapRegions=[\n];\n  const splitPromise=()=>{old()};"
        "\n  const fit=window.__carouselRefit=()=>{splitPromise();window.applyEditorPatch?.();"
        "const diagnostics={};}</script>"
    )
    new = with_current_layout(old)
    assert "old()" not in new
    assert "splitBody();splitPromise();askForComment();window.applyEditorPatch?.();const" in new
    assert new.count("const wordWrapRegions=") == new.count("window.__carouselRefit=") == 1
    assert new.startswith("<script>const canvas=1;") and new.endswith(
        "const diagnostics={};}</script>"
    )
    assert with_current_layout("<script>更舊的版本</script>") == "<script>更舊的版本</script>"


def test_preview_of_a_square_revision_is_portrait_and_keeps_his_layout():
    """修修 2026-12-24：「改成 4:5」。正方形那一版還沒送出的草稿，預覽要跟送出後的圖一樣。"""
    old = (
        "<html><head><style data-carousel-layout-overrides>.cover .guest{right:-9px!important}"
        "</style></head><script>\n  const canonicalTextSafeRects={\n"
        '    "point.body":[48,400,1032,980]\n  };const space=1080-contentBottom;</script></html>'
    )
    new = with_current_layout(old)
    assert "html,body,#canvas{height:1350px}" in new
    assert new.index("data-carousel-canvas") < new.index("data-carousel-layout-overrides")
    assert '"point.body": [48, 400, 1032, 1250]' in new and "980]" not in new
    assert "1350-contentBottom" in new
    assert with_current_layout(new) == new
