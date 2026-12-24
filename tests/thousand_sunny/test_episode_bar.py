"""集數列（thousand_sunny/episode_bar.py）：每個審核頁頂端「← 這一集」，回專案頁。

修修 2026-12-21：「這幾個頁面應該是要審核、要整合的才對啊」。選段、成品審核、圖卡這幾頁
原本沒有回到這一集的連結。右邊的「等你」清單他嫌雜亂，整個拿掉了。
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from thousand_sunny import episode_bar as eb
from thousand_sunny import episode_deliverables as ed

EP = "20261128 毛巾"


def _d(
    key: str, who: str, action: str = "", href: str | None = None, fmt: str = ""
) -> ed.Deliverable:
    return ed.Deliverable(
        key=key,
        group="",
        shape="",
        icon="",
        fmt=fmt,
        title="",
        stages=("x",),
        at=0,
        who=who,
        action=action,
        href=href,
    )


PICK = "/bridge/highlights/20261128%20%E6%AF%9B%E5%B7%BE"
POST = "/bridge/social-post/20261128%20%E6%AF%9B%E5%B7%BE"


class TestIsHere:
    def test_same_page_and_the_pick_page_format(self):
        assert eb.is_here(POST, POST + "?saved=1")
        # 選段頁沒寫 format 就是長精華；短片那一頁是另一頁
        assert eb.is_here(f"{PICK}?format=long", PICK)
        assert not eb.is_here(f"{PICK}?format=short", PICK)
        assert eb.is_here(f"{PICK}?format=short", f"{PICK}?format=short&saved=1")
        assert not eb.is_here(None, POST) and not eb.is_here(POST, None)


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
    def test_home_lands_on_the_row_you_are_looking_at(self, tmp_path):
        root, vault = tmp_path / "Footages", tmp_path / "vault"
        _episode(root)
        _project(vault, "【Pod】毛巾", EP)
        items = [_d("fb-post", ed.YOU, "看草稿、定稿", POST), _d("podcast-audio", ed.YOU, "上傳")]
        bar = eb.build(EP, POST, root=root, vault=vault, items=items)
        assert bar.name == "毛巾"
        assert (
            bar.home_href == "/bridge/projects/%E3%80%90Pod%E3%80%91%E6%AF%9B%E5%B7%BE#dl-fb-post"
        )
        other = eb.build(EP, "/bridge/publish?ep=x", root=root, vault=vault, items=items)
        assert other.home_href.endswith("%E6%AF%9B%E5%B7%BE")  # 不在任何一列上就回頁首

    def test_without_a_project_there_is_nowhere_to_go_back_to(self, tmp_path):
        bar = eb.build(EP, POST, root=tmp_path, vault=tmp_path / "v", items=[])
        assert bar.home_href is None

    def test_reads_the_episode_when_not_given(self, tmp_path):
        """真的走一次 collect()：還沒有任何一列指到貼文頁，就回專案頁頁首。"""
        root, vault = tmp_path / "Footages", tmp_path / "vault"
        _episode(root)
        _project(vault, "【Pod】毛巾", EP)
        bar = eb.build(EP, POST, root=root, vault=vault)
        assert bar is not None and bar.home_href.endswith("%E6%AF%9B%E5%B7%BE")

    def test_episode_without_a_folder_still_gets_a_bar(self, tmp_path):
        """資料夾已經不在的舊集數（只剩資料庫裡的成品）：照樣能回專案。"""
        assert eb.build("20260901 蘇予昕", None, root=tmp_path, vault=tmp_path / "v") is not None

    def test_no_episode_means_no_bar(self, tmp_path):
        assert eb.build("", POST, root=tmp_path, vault=tmp_path) is None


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

    def test_social_post_page_puts_it_in_the_column_above_the_title(self, client):
        """修修 2026-12-22：頂端一整條「多占了一列，又離我看的區域太遠」——搬進內容欄，
        標題上面，跟專案頁的「← 專案」同一個寫法；標題下那行集數名跟它重複，拿掉。"""
        html = client.get(f"/bridge/social-post/{EP}").text
        crumb = '<p class="eb sho-mono pjd-crumb"><a class="sho-lk" href="/bridge/projects/'
        assert crumb in html and "← 毛巾" in html
        assert html.index("<main") < html.index(crumb) < html.index('<h1 class="pjd-title">')
        assert '<p class="pjd-crumb sho-mono">' not in html  # 舊的「← 專案名」不再另外出現
        assert '<p class="pjd-sub sho-mono">' not in html
        assert "等你" not in html.split(crumb, 1)[1].split("</p>", 1)[0]

    def test_project_page_has_no_bar_its_list_is_right_there(self, client):
        html = client.get("/bridge/projects/【Pod】毛巾").text
        assert 'class="eb sho-mono' not in html
