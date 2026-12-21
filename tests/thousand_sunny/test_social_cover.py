"""社群貼文封面：配方格式、預設配方、出圖腳本、調整頁路由。

標題與章節的 fixture 是 2026-12-06 毛巾那集 final/ 底下的真實內容（節錄）。
出圖不真的開 Chrome：``render_cover`` 的 ``run`` 換成寫一張 1080×1080 PNG 的假指令。
"""

from __future__ import annotations

import importlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

from scripts import render_social_cover as renderer
from shared.schemas.social_cover import SocialCoverFileV1, SocialCoverRecipeV1
from thousand_sunny import social_cover as sc

EP = "20261128 毛巾"
TITLE = "AI 時代除了工作，你還得有一個「人生 project」，才能開心賺大錢 ft. 科技旅人毛巾"
DESCRIPTION = """今天邀請到的來賓，是我的老朋友，科技旅人毛巾 Vincent！

00:00 節目開場：科技旅人毛巾
16:58 一支業配 30 萬，艾琳為什麼不接了
27:43 夫妻創業：背對背砍怪
1:04:50 給聽眾的建議：學 AI，做自己的人生 project

🎧 Podcast：https://open.spotify.com/show/x
"""


def _png(path: Path, size: tuple[int, int] = (40, 30)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", size, (255, 255, 255, 0)).save(path)
    return path


@pytest.fixture
def episode(tmp_path: Path) -> Path:
    d = tmp_path / "Footages" / EP
    for name in ("host_v1_serious.png", "guest_v2_surprised.png", "guest_v1_serious.png"):
        _png(d / "packaging" / "cutouts" / name)
    (d / "packaging" / "cutouts" / "cutouts_manifest.json").write_text("{}", encoding="utf-8")
    (d / "final").mkdir(parents=True)
    (d / "final" / "title-full.txt").write_text(TITLE + "\n", encoding="utf-8")
    (d / "final" / "description-full.txt").write_text(DESCRIPTION, encoding="utf-8")
    return d


# ── 配方格式 ─────────────────────────────────────────────────────────────────


class TestSchema:
    def test_defaults_are_the_chosen_layout(self):
        r = SocialCoverRecipeV1()
        assert (r.split.top, r.split.bottom) == (628, 514)  # 斜 6° 的黑色斜塊
        assert (r.title.x, r.title.y, r.title.size) == (64, 286, 58)
        assert r.ep.text == "EP__"  # 集數查不到時的佔位，不猜

    def test_cutout_must_be_a_bare_file_name(self):
        for bad in ("../secret.png", "packaging/cutouts/a.png", "C:/x.png", "a.jpg"):
            with pytest.raises(ValidationError):
                SocialCoverRecipeV1.model_validate({"person": {"src": bad}})
        assert SocialCoverRecipeV1.model_validate({"person": {"src": "guest_v2.png"}})

    def test_unknown_fields_and_too_many_lines_are_refused(self):
        with pytest.raises(ValidationError):
            SocialCoverRecipeV1.model_validate({"title": {"lines": ["x"] * 7}})
        with pytest.raises(ValidationError):
            SocialCoverRecipeV1.model_validate({"glow": True})

    def test_needs_render_follows_the_two_timestamps(self):
        now = datetime(2026, 12, 6, 4, 0, tzinfo=UTC)
        doc = SocialCoverFileV1(episode=EP, recipe=SocialCoverRecipeV1())
        assert not doc.needs_render()  # 沒存過配方
        doc.requested_at = now
        assert doc.needs_render()
        doc.rendered_at = now + timedelta(seconds=1)
        assert not doc.needs_render()
        doc.requested_at = now + timedelta(seconds=5)  # 出圖之後又存了一次
        assert doc.needs_render()


# ── 預設配方 ─────────────────────────────────────────────────────────────────


class TestDefaults:
    def test_title_is_broken_at_commas_and_before_a_long_quoted_term(self):
        lines, hl, guest = sc.split_title(TITLE)
        assert lines == [
            "AI 時代除了工作，",
            "你還得有一個",
            "「人生 project」，",
            "才能開心賺大錢",
        ]
        assert hl == "「人生 project」"
        assert guest == "ft. 科技旅人毛巾"

    def test_plain_title_stays_one_line_with_nothing_invented(self):
        assert sc.split_title("睡不好怎麼辦") == (["睡不好怎麼辦"], "", "")
        assert sc.split_title("") == ([], "", "")

    def test_chapters_are_copied_verbatim_from_the_description(self):
        assert sc.chapters(DESCRIPTION) == [
            "節目開場：科技旅人毛巾",
            "一支業配 30 萬，艾琳為什麼不接了",
            "夫妻創業：背對背砍怪",
            "給聽眾的建議：學 AI，做自己的人生 project",
        ]

    def test_default_recipe_uses_approved_text_and_leaves_choices_open(self, episode):
        r = sc.default_recipe(episode)
        assert r.title.lines[0] == "AI 時代除了工作，" and r.guest.text == "ft. 科技旅人毛巾"
        assert r.person.src == "guest_v1_serious.png"  # 來賓的排前面；哪個表情由修修挑
        assert r.topics.items == []  # 哪幾個重點是他的判斷，不替他選
        assert sc.cutouts(episode) == [
            "guest_v1_serious.png",
            "guest_v2_surprised.png",
            "host_v1_serious.png",
        ]

    def test_episode_without_files_still_gives_a_valid_recipe(self, tmp_path):
        r = sc.default_recipe(tmp_path)
        assert r.title.lines == [] and r.person.src == "" and sc.cutouts(tmp_path) == []


class TestSaveAndStatus:
    def test_save_requests_a_render_and_clears_the_old_error(self, episode):
        assert sc.status(episode) == {"has_recipe": False}
        sc.save_recipe(episode, sc.default_recipe(episode))
        path = episode / "social-cover" / "cover.v1.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        assert raw["schema"] == "nakama.social_cover.v1" and raw["episode"] == EP
        raw["render_error"] = "RuntimeError: boom"
        path.write_text(json.dumps(raw), encoding="utf-8")

        doc = sc.save_recipe(episode, sc.default_recipe(episode))
        assert doc.render_error is None
        st = sc.status(episode)
        assert st["needs_render"] and st["png_version"] is None and st["render_error"] is None

    def test_cutout_path_refuses_anything_outside_the_episode_folder(self, episode):
        assert sc.cutout_path(episode, "guest_v2_surprised.png").is_file()
        for bad in ("../../final/title-full.txt", "cutouts_manifest.json", "missing.png", ""):
            assert sc.cutout_path(episode, bad) is None


# ── 出圖腳本 ─────────────────────────────────────────────────────────────────


def _fake_chrome(size=(1080, 1080), calls=None):
    def run(cmd, **_kwargs):
        if calls is not None:
            calls.append(cmd)
        out = next(a for a in cmd if a.startswith("--screenshot=")).split("=", 1)[1]
        Image.new("RGB", size, (0, 0, 0)).save(out)

    return run


class TestRender:
    def test_html_loads_the_shared_layout_and_this_episodes_cutouts(self, episode):
        html = renderer.build_html(sc.default_recipe(episode).model_dump(mode="json"), episode)
        assert "social-cover.css" in html and "social-cover.js" in html
        assert "SocialCover.mount" in html and "packaging/cutouts/" in html
        assert "AI 時代除了工作，" in html

    def test_render_writes_both_pngs_and_marks_the_file_rendered(self, episode):
        sc.save_recipe(episode, sc.default_recipe(episode))
        calls: list = []
        res = renderer.render_cover(
            episode, chrome=Path("chrome.exe"), run=_fake_chrome(calls=calls)
        )
        assert Image.open(res["png"]).size == (1080, 1080)
        assert Image.open(res["small"]).size == (320, 320)
        assert "--window-size=1080,1080" in calls[0]
        st = sc.status(episode)
        assert not st["needs_render"] and st["png_version"] and st["render_error"] is None

    def test_failed_render_records_why_and_still_needs_one(self, episode):
        sc.save_recipe(episode, sc.default_recipe(episode))
        with pytest.raises(RuntimeError):
            renderer.render_cover(
                episode, chrome=Path("chrome.exe"), run=_fake_chrome(size=(800, 600))
            )
        st = sc.status(episode)
        assert "出圖尺寸不對" in st["render_error"] and st["needs_render"]

    def test_recipe_saved_during_a_render_is_not_overwritten(self, episode):
        sc.save_recipe(episode, sc.default_recipe(episode))
        newer = sc.default_recipe(episode)
        newer.ep.text = "EP131"

        def run(cmd, **kwargs):
            _fake_chrome()(cmd, **kwargs)
            sc.save_recipe(episode, newer, now=datetime.now(UTC) + timedelta(minutes=1))

        renderer.render_cover(episode, chrome=Path("chrome.exe"), run=run)
        doc = sc.load_file(episode)
        assert doc.recipe.ep.text == "EP131" and doc.needs_render()


# ── 調整頁路由 ───────────────────────────────────────────────────────────────


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.delenv("WEB_PASSWORD", raising=False)
    monkeypatch.delenv("WEB_SECRET", raising=False)
    monkeypatch.setenv("DISABLE_ROBIN", "1")
    monkeypatch.setenv("NAKAMA_CAROUSEL_AUTORUN", "0")
    monkeypatch.setenv("VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(tmp_path / "Footages"))
    monkeypatch.setenv("NAKAMA_DOC_INDEX_DB_PATH", str(tmp_path / "doc_index.db"))

    import thousand_sunny.app as app_module
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.social_cover as page_module
    import thousand_sunny.routers.social_post_review as review_module

    importlib.reload(auth_module)
    importlib.reload(page_module)
    importlib.reload(review_module)
    importlib.reload(app_module)
    started: list[Path] = []
    monkeypatch.setattr(page_module, "start_render", started.append)  # 測試不開 Chrome
    c = TestClient(app_module.app, follow_redirects=False)
    c.started = started
    return c


def _url(tail: str = "", episode: str = EP) -> str:
    return f"/bridge/social-cover/{quote(episode, safe='')}{tail}"


def _boot(html: str) -> dict:
    marker = '<script type="application/json" id="scp-boot">'
    start = html.index(marker) + len(marker)
    return json.loads(html[start : html.index("</script>", start)])


class TestPage:
    def test_first_visit_boots_with_the_default_recipe(self, client, episode):
        r = client.get(_url())
        assert r.status_code == 200
        boot = _boot(r.text)
        assert boot["saved"] is False and boot["status"] == {"has_recipe": False}
        assert boot["recipe"]["title"]["lines"][2] == "「人生 project」，"
        assert boot["cutouts"][0] == "guest_v1_serious.png" and len(boot["chapters"]) == 4
        assert 'href="/bridge/social-post/' in r.text  # 麵包屑回審核頁

    def test_save_writes_the_recipe_and_starts_a_render(self, client, episode):
        recipe = sc.default_recipe(episode).model_dump(mode="json")
        recipe["ep"]["text"] = "EP131"
        recipe["title"]["x"] = 90.5
        recipe["topics"]["items"] = ["夫妻創業：背對背砍怪"]
        recipe["person"]["src"] = "guest_v2_surprised.png"
        r = client.post(_url("/cover"), json={"recipe": recipe})
        assert r.status_code == 200 and r.json()["needs_render"] is True
        assert client.started == [episode]
        saved = sc.load_file(episode).recipe
        assert (saved.ep.text, saved.title.x, saved.person.src) == (
            "EP131",
            90.5,
            "guest_v2_surprised.png",
        )
        boot = _boot(client.get(_url()).text)
        assert boot["saved"] is True and boot["recipe"]["topics"]["items"] == [
            "夫妻創業：背對背砍怪"
        ]

    def test_bad_recipes_are_refused_and_nothing_is_written(self, client, episode):
        r = client.post(_url("/cover"), json={"recipe": {"person": {"src": "../x.png"}}})
        assert r.status_code == 422 and "配方格式不對" in r.json()["error"]
        r = client.post(_url("/cover"), json={"recipe": {"person": {"src": "nobody.png"}}})
        assert r.status_code == 422 and "本集沒有這張去背" in r.json()["error"]
        assert sc.load_file(episode) is None and client.started == []

    def test_assets_serve_only_this_episodes_cutouts(self, client, episode):
        assert client.get(_url("/asset?p=guest_v2_surprised.png")).status_code == 200
        assert client.get(_url("/thumb?p=guest_v2_surprised.png")).status_code == 200
        for bad in ("../../final/title-full.txt", "cutouts_manifest.json", "nope.png"):
            assert client.get(_url("/asset?p=" + quote(bad, safe=""))).status_code == 404

    def test_cover_png_and_status_follow_the_render(self, client, episode):
        assert client.get(_url("/cover.png")).status_code == 404
        assert client.get(_url("/status")).json() == {"has_recipe": False}
        sc.save_recipe(episode, sc.default_recipe(episode))
        renderer.render_cover(episode, chrome=Path("chrome.exe"), run=_fake_chrome())
        assert client.get(_url("/cover.png")).headers["content-type"] == "image/png"
        assert client.get(_url("/cover.png?small=1")).status_code == 200
        assert client.get(_url("/status")).json()["needs_render"] is False

    def test_unknown_episode_is_a_404_page(self, client, episode):
        r = client.get(_url(episode="20990101 沒有"))
        assert r.status_code == 404 and "找不到集數資料夾" in r.text
        assert client.post(_url("/cover", "20990101 沒有"), json={}).status_code == 404

    def test_review_page_links_to_the_cover_and_lists_it_once_rendered(self, client, episode):
        # 審核頁的圖片區（JS 畫的）靠頁面裡那段 JSON：封面頁的連結一直在，出過圖才多一張方形封面
        review = f"/bridge/social-post/{quote(EP, safe='')}"

        def boot() -> dict:
            html = client.get(review).text
            start = html.index("data-spi-boot>") + len("data-spi-boot>")
            return json.loads(html[start : html.index("</script>", start)])

        before = boot()
        assert before["coverHref"] == _url()
        assert "square-cover" not in [i["id"] for i in before["gallery"]["images"]]
        sc.save_recipe(episode, sc.default_recipe(episode))
        renderer.render_cover(episode, chrome=Path("chrome.exe"), run=_fake_chrome())
        (square,) = [i for i in boot()["gallery"]["images"] if i["id"] == "square-cover"]
        assert (square["w"], square["h"], square["selected"]) == (1080, 1080, False)

    def test_requires_login_when_a_password_is_set(self, monkeypatch, tmp_path, episode):
        monkeypatch.setenv("WEB_PASSWORD", "pw")
        monkeypatch.setenv("WEB_SECRET", "secret")
        monkeypatch.setenv("DISABLE_ROBIN", "1")
        monkeypatch.setenv("NAKAMA_CAROUSEL_AUTORUN", "0")
        monkeypatch.setenv("VAULT_PATH", str(tmp_path / "vault"))
        monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(tmp_path / "Footages"))
        monkeypatch.delenv("NAKAMA_DEV_AUTH_BYPASS", raising=False)
        import thousand_sunny.app as app_module
        import thousand_sunny.auth as auth_module
        import thousand_sunny.routers.social_cover as page_module

        importlib.reload(auth_module)
        importlib.reload(page_module)
        importlib.reload(app_module)
        started: list = []
        monkeypatch.setattr(page_module, "start_render", started.append)
        locked = TestClient(app_module.app, follow_redirects=False)
        assert locked.get(_url()).headers["location"].startswith("/login?next=")
        recipe = sc.default_recipe(episode).model_dump(mode="json")
        assert locked.post(_url("/cover"), json={"recipe": recipe}).status_code == 401
        assert locked.get(_url("/asset?p=guest_v2_surprised.png")).status_code == 401
        assert sc.load_file(episode) is None and started == []
        monkeypatch.delenv("WEB_PASSWORD")
        monkeypatch.delenv("WEB_SECRET")
        importlib.reload(auth_module)
        importlib.reload(page_module)
        importlib.reload(app_module)
