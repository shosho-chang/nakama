"""集數列（thousand_sunny/episode_bar.py）：回到這一集，以及這一集還有什麼在等你。

修修 2026-12-21：「這幾個頁面應該是要審核、要整合的才對啊」。選段、成品審核、圖卡這幾頁
原本沒有回到這一集的連結，成品審核頁甚至沒有任何入口。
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


class TestWaitingOnYou:
    """修修 2026-12-21：「你這一列到底要表達什麼？你到底要幫助我什麼？」"""

    ITEMS = [
        _d("full-youtube", ed.ME, "匯出上傳檔"),
        _d("podcast-audio", ed.YOU, "上傳 Spotify"),
        _d("long-pick", ed.YOU, "挑選段", f"{PICK}?format=long"),
        _d("short-pick", ed.YOU, "挑選段", f"{PICK}?format=short"),
        _d("carousel", ed.WAIT, "等貼文定稿"),
        _d("fb-post", ed.YOU, "看草稿、定稿", POST),
    ]

    def test_only_your_turn_in_project_page_order_with_its_next_step(self):
        todos = eb.waiting_on_you(self.ITEMS, None)
        assert [(t.name, t.action) for t in todos] == [
            ("MP3", "上傳 Spotify"),
            ("長精華", "挑選段"),
            ("短片", "挑選段"),
            ("FB 貼文", "看草稿、定稿"),
        ]
        assert todos[0].href is None  # 上傳 Spotify 沒有頁面可去

    def test_the_one_you_are_looking_at_is_left_out(self):
        on_post = eb.waiting_on_you(self.ITEMS, POST)
        assert "fb-post" not in [t.key for t in on_post]
        # 選段頁沒寫 format 就是長精華；短片那一頁是另一件事
        on_long = [t.key for t in eb.waiting_on_you(self.ITEMS, PICK)]
        assert "long-pick" not in on_long and "short-pick" in on_long
        on_short = [t.key for t in eb.waiting_on_you(self.ITEMS, f"{PICK}?format=short&saved=1")]
        assert "short-pick" not in on_short and "long-pick" in on_short

    def test_picked_cuts_are_numbered_in_order(self):
        items = [
            _d("long:punch-L03", ed.YOU, "挑標題封面"),
            _d("long:punch-L01", ed.ME, "製作中"),
            _d("short:S2", ed.YOU, "核准發布"),
        ]
        assert [t.name for t in eb.waiting_on_you(items, None)] == ["長精華 1", "短片 1"]
        assert eb._names(items)["long:punch-L01"] == "長精華 2"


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
        assert [t.key for t in bar.todos] == ["podcast-audio"]
        other = eb.build(EP, "/bridge/publish?ep=x", root=root, vault=vault, items=items)
        assert other.home_href.endswith("%E6%AF%9B%E5%B7%BE")  # 不在任何一列上就回頁首

    def test_without_a_project_there_is_nowhere_to_go_back_to(self, tmp_path):
        bar = eb.build(EP, POST, root=tmp_path, vault=tmp_path / "v", items=[])
        assert bar.home_href is None and bar.todos == ()

    def test_reads_the_episode_when_not_given(self, tmp_path):
        """真的走一次 collect()：資料夾在但還沒選段候選，選段不算輪到你。"""
        root = tmp_path / "Footages"
        _episode(root)
        bar = eb.build(EP, POST, root=root, vault=tmp_path / "v")
        assert bar is not None
        assert "long-pick" not in [t.key for t in bar.todos]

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

    def test_social_post_page_shows_the_bar_instead_of_the_old_back_link(self, client):
        html = client.get(f"/bridge/social-post/{EP}").text
        assert '<nav class="eb"' in html
        assert "← 毛巾" in html
        assert 'class="pjd-crumb' not in html

    def test_project_page_has_no_bar_its_list_is_right_there(self, client):
        html = client.get("/bridge/projects/【Pod】毛巾").text
        assert '<nav class="eb"' not in html
