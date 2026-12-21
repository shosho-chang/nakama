"""集數列（thousand_sunny/episode_bar.py）：每個審核頁頂端同一條。

修修 2026-12-21：「這幾個頁面應該是要審核、要整合的才對啊」。選段、成品審核、圖卡這幾頁
原本沒有回到這一集的連結，成品審核頁甚至沒有任何入口。
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from thousand_sunny import episode_bar as eb
from thousand_sunny import episode_deliverables as ed

EP = "20261128 毛巾"


def _d(key: str, stages: tuple[str, ...], at: int, who: str) -> ed.Deliverable:
    return ed.Deliverable(
        key=key, group="", shape="", icon="", fmt="", title="", stages=stages, at=at, who=who
    )


LONG = ("選段", "製作・看片", "標題封面", "上傳", "公開")
SHORT = ("選段", "製作・看片", "標題", "發布")
FULL = ("剪輯", "標題封面", "上傳", "公開")
CAROUSEL = ("逐字稿", "文案", "渲染", "審核", "發布")
POST = ("逐字稿", "對方向", "草稿", "發布")


class TestGateTones:
    def test_each_gate_takes_the_most_urgent_item_waiting_there(self):
        tones = eb.gate_tones(
            [
                _d("long-pick", LONG, 0, ed.YOU),
                _d("short:S1", SHORT, 1, ed.ME),
                _d("short:S2", SHORT, 1, ed.STUCK),
                _d("full-youtube", FULL, 3, ed.YOU),
                _d("carousel", CAROUSEL, 0, ed.IDLE),
                _d("fb-post", POST, 2, ed.YOU),
            ]
        )
        assert tones["pick"] == ed.YOU
        assert tones["finished"] == ed.STUCK  # 卡住比我在做急
        assert tones["publish"] == ed.YOU
        assert tones["carousel"] == ed.IDLE
        assert tones["post"] == ed.YOU

    def test_gate_everyone_has_passed_is_done_and_one_nobody_reached_is_todo(self):
        tones = eb.gate_tones([_d("long:L1", LONG, 3, ed.YOU), _d("long:L2", LONG, 1, ed.ME)])
        assert tones["pick"] == ed.DONE
        assert tones["packaging"] == "todo"  # L2 還沒走到
        assert tones["publish"] == ed.YOU

    def test_gate_with_nothing_to_do_has_no_tone(self):
        assert eb.gate_tones([_d("long:L1", LONG, 0, ed.YOU)])["carousel"] == ""

    def test_gates_are_in_pipeline_order(self):
        assert [label for _, label in eb.GATES] == [
            "選段",
            "成品",
            "標題封面",
            "IG 圖卡",
            "FB 貼文",
            "發布",
        ]


def _episode(root: Path, name: str = EP) -> Path:
    d = root / name
    (d / "editorial-master" / "v1").mkdir(parents=True)
    (d / "editorial-master" / "v1" / "EDITORIAL-MASTER.json").write_text("{}", encoding="utf-8")
    return d


def _project(vault: Path, name: str, episode: str) -> None:
    d = vault / "Projects"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.md").write_text(
        "---\ntype: project\nstatus: active\ncreated: 2026-11-01T00:00:00Z\n"
        f"episode: {episode}\n---\n",
        encoding="utf-8",
    )


class TestBuild:
    def test_home_is_the_project_and_current_gate_is_marked(self, tmp_path):
        root, vault = tmp_path / "Footages", tmp_path / "vault"
        _episode(root)
        _project(vault, "【Pod】毛巾", EP)
        bar = eb.build(EP, "post", root=root, vault=vault)
        assert bar.name == "毛巾"
        # 回專案頁落在 FB 貼文那一列
        assert (
            bar.home_href == "/bridge/projects/%E3%80%90Pod%E3%80%91%E6%AF%9B%E5%B7%BE#dl-fb-post"
        )
        assert eb.build(EP, "publish", root=root, vault=vault, anchor="long:L1").home_href.endswith(
            "#dl-long:L1"
        )
        assert [g.key for g in bar.gates if g.current] == ["post"]

    def test_on_the_project_page_itself_home_is_not_a_link(self, tmp_path):
        root, vault = tmp_path / "Footages", tmp_path / "vault"
        _episode(root)
        _project(vault, "【Pod】毛巾", EP)
        assert eb.build(EP, None, root=root, vault=vault).home_href is None

    def test_gate_pages_that_would_error_get_no_link(self, tmp_path):
        """選段頁沒有候選會 422、成品頁沒有 manifest 會 404——不送人去錯誤頁。"""
        root = tmp_path / "Footages"
        _episode(root)
        gates = {g.key: g for g in eb.build(EP, "post", root=root, vault=tmp_path / "v").gates}
        assert gates["pick"].href is None
        assert gates["finished"].href is None
        assert gates["carousel"].href is None
        assert gates["packaging"].href is None
        assert gates["publish"].href == "/bridge/publish?ep=20261128+%E6%AF%9B%E5%B7%BE"

    def test_finished_review_and_cards_link_once_their_files_exist(self, tmp_path):
        root = tmp_path / "Footages"
        d = _episode(root)
        (d / "highlights" / "review").mkdir(parents=True)
        (d / "highlights" / "review" / "finished_review_manifest_current.json").write_text("{}")
        (d / "ig-carousel").mkdir()
        (d / "ig-carousel" / "current.json").write_text("{}")
        gates = {g.key: g for g in eb.build(EP, "post", root=root, vault=tmp_path / "v").gates}
        assert gates["finished"].href == "/bridge/highlights/20261128%20%E6%AF%9B%E5%B7%BE/finished"
        assert gates["carousel"].href == "/bridge/ig-cards/20261128%20%E6%AF%9B%E5%B7%BE"

    def test_packaging_link_uses_the_vault_slug(self, tmp_path):
        root, vault = tmp_path / "Footages", tmp_path / "vault"
        _episode(root)
        slug = vault / "Attachments" / "packaging" / "20261128-maojin"
        slug.mkdir(parents=True)
        (slug / "packages.json").write_text(json.dumps({"episode": EP, "cuts": []}))
        gates = {g.key: g for g in eb.build(EP, "post", root=root, vault=vault).gates}
        assert gates["packaging"].href == "/bridge/packaging/20261128-maojin"

    def test_episode_without_a_folder_still_gets_a_bar(self, tmp_path):
        """資料夾已經不在的舊集數（只剩資料庫裡的成品）：照樣能回專案、到發布。"""
        bar = eb.build("20260901 蘇予昕", "publish", root=tmp_path, vault=tmp_path / "v")
        assert bar is not None
        assert {g.key: g.href for g in bar.gates}["publish"].startswith("/bridge/publish?ep=")

    def test_no_episode_means_no_bar(self, tmp_path):
        assert eb.build("", "post", root=tmp_path, vault=tmp_path) is None


class TestMounted:
    @pytest.fixture
    def client(self, monkeypatch, tmp_path):
        root, vault = tmp_path / "Footages", tmp_path / "vault"
        _episode(root)
        _project(vault, "【Pod】毛巾", EP)
        monkeypatch.delenv("WEB_PASSWORD", raising=False)
        monkeypatch.delenv("WEB_SECRET", raising=False)
        monkeypatch.setenv("DISABLE_ROBIN", "1")
        monkeypatch.setenv("VAULT_PATH", str(vault))
        monkeypatch.setenv("NAKAMA_DOC_INDEX_DB_PATH", str(tmp_path / "doc_index.db"))
        monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(root))
        monkeypatch.setenv("NAKAMA_EPISODE_FOLDER_RECONCILE", "0")

        import thousand_sunny.app as app_module
        import thousand_sunny.auth as auth_module

        importlib.reload(auth_module)
        importlib.reload(app_module)
        return TestClient(app_module.app)

    def test_social_post_page_shows_the_bar_instead_of_the_old_back_link(self, client):
        html = client.get(f"/bridge/social-post/{EP}").text
        assert 'class="eb"' in html
        assert 'aria-current="step"><b>FB 貼文</b>' in html
        assert 'class="pjd-crumb' not in html

    def test_project_page_shows_the_gates_without_linking_to_itself(self, client):
        html = client.get("/bridge/projects/【Pod】毛巾").text
        assert 'class="eb"' in html
        assert '<span class="eb-home">毛巾</span>' in html
