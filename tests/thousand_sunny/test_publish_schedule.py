"""thousand_sunny.publish_schedule ＋ /bridge/publish（修修 2026-12-21）。

一集會發幾則、各在什麼時間、發到哪個平台。內容與平台來自專案頁的產出清單，時間來自
發布月曆的投影；這裡用假的月曆項目餵時間，產出清單走真的 ``collect()``（DB 是
conftest 的 isolated_db，所以沒有任何 Release）。
"""

from __future__ import annotations

import importlib
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from shared.export_paths import FULL_CUT_ID
from thousand_sunny import episode_deliverables as ed
from thousand_sunny import publish_schedule as ps

NOW = datetime(2026, 12, 21, 4, 0, tzinfo=UTC)  # 12/21 12:00 台北
TODAY = date(2026, 12, 21)
EP = "20261128 毛巾"
EP2 = "20261218 傑克飛"


def _episode(root: Path, name: str = EP) -> Path:
    d = root / name
    (d / "editorial-master" / "v1").mkdir(parents=True)
    (d / "editorial-master" / "v1" / "EDITORIAL-MASTER.json").write_text("{}", encoding="utf-8")
    return d


def _project(vault: Path, name: str, *, episode: str = "", status: str = "active") -> None:
    d = vault / "Projects"
    d.mkdir(parents=True, exist_ok=True)
    fm = ["type: project", f"status: {status}", "created: 2026-11-01T00:00:00Z"]
    if episode:
        fm.append(f"episode: {episode}")
    (d / f"{name}.md").write_text("---\n" + "\n".join(fm) + "\n---\n", encoding="utf-8")


def _item(episode: str, content_id: str, when: datetime | None, *, kind="long", basis="scheduled"):
    return SimpleNamespace(
        episode=episode,
        content_id=content_id,
        content_type=kind,
        calendar_at=when,
        date_basis=basis if when else None,
    )


@pytest.fixture
def root(tmp_path: Path) -> Path:
    r = tmp_path / "Footages"
    r.mkdir()
    return r


def _build(root: Path, *items, episodes=(EP,)):
    return ps.build(root, None, now=NOW, episodes=list(episodes), calendar_items=tuple(items))


def _posts(root: Path, *items) -> dict[str, ps.Post]:
    (episode,) = _build(root, *items)
    return {p.key: p for p in episode.posts}


class TestWhatGetsPublished:
    def test_episode_before_picking_cuts_lists_eighteen_posts(self, root):
        """毛巾現在的樣子：完整版定稿、還沒選段——三長三短各先列 3 支。"""
        _episode(root)
        (episode,) = _build(root)
        keys = [p.key for p in episode.posts]
        assert keys == [
            "full-youtube",
            "podcast-audio",
            "long-plan:1",
            "long-plan:2",
            "long-plan:3",
            "short-plan:1",
            "short-plan:2",
            "short-plan:3",
            "carousel",
            "fb-post",
        ]
        counts = ps.counts(list(episode.posts))
        assert counts.total == 18
        assert counts.unscheduled == 18
        assert dict(counts.by_group) == {
            "YouTube": 4,
            "YT Shorts": 3,
            "IG": 4,
            "FB": 5,
            "YT 社群": 1,
            "Spotify": 1,
        }

    def test_planned_cuts_say_they_are_not_picked_yet(self, root):
        _episode(root)
        posts = _posts(root)
        assert posts["short-plan:2"].kicker == "直式短片 · 2/3"
        assert posts["short-plan:2"].title == "還沒選段"
        assert posts["short-plan:2"].placeholder
        assert [p.name for p in posts["short-plan:2"].platforms] == [
            "YT Shorts",
            "IG Reels",
            "FB Reels",
        ]

    def test_fb_post_title_is_the_draft_headline_without_ep_prefix(self, root):
        d = _episode(root)
        (d / "repurpose").mkdir()
        (d / "repurpose" / "fb.md").write_text(
            "\u200b\nEP12｜毛巾：太太一支業配 20 到 30 萬，全部推掉\n\u200b\n第二段\n",
            encoding="utf-8",
        )
        post = _posts(root)["fb-post"]
        assert post.title == "毛巾：太太一支業配 20 到 30 萬，全部推掉"
        assert not post.placeholder

    def test_fb_post_without_draft_is_a_placeholder(self, root):
        _episode(root)
        post = _posts(root)["fb-post"]
        assert (post.title, post.placeholder) == ("還沒寫", True)


class TestTimes:
    def test_full_episode_uses_its_campaign_anchor_in_taipei_time(self, root):
        _episode(root)
        at = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
        post = _posts(root, _item(EP, FULL_CUT_ID, at))["full-youtube"]
        assert post.at == datetime(2026, 12, 23, 20, 0, tzinfo=ps.TAIPEI)
        assert post.basis == "scheduled"

    def test_carousel_takes_the_episode_calendar_item(self, root):
        _episode(root)
        at = datetime(2026, 12, 27, 4, 0, tzinfo=UTC)
        post = _posts(root, _item(EP, "r002", at, kind="carousel"))["carousel"]
        assert post.at.hour == 12 and post.at.day == 27

    def test_other_episode_times_do_not_leak_in(self, root):
        _episode(root)
        at = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
        post = _posts(root, _item(EP2, FULL_CUT_ID, at))["full-youtube"]
        assert post.at is None

    def test_fb_post_marked_published_counts_as_published_with_its_time(self, root):
        d = _episode(root)
        ed.write_mark(d, "fb_post", True, now=datetime(2026, 12, 20, 2, 30, tzinfo=UTC))
        (episode,) = _build(root)
        post = {p.key: p for p in episode.posts}["fb-post"]
        assert post.done and post.basis == "published"
        assert post.at == datetime(2026, 12, 20, 10, 30, tzinfo=ps.TAIPEI)
        counts = ps.counts(list(episode.posts))
        assert (counts.published, counts.unscheduled) == (1, 17)

    def test_scheduled_posts_count_every_platform(self, root):
        _episode(root)
        at = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
        (episode,) = _build(root, _item(EP, FULL_CUT_ID, at))
        counts = ps.counts(list(episode.posts))
        assert (counts.scheduled, counts.unscheduled) == (1, 17)


def _post(key: str, at: datetime | None, *, who=ed.YOU, labels=("IG Reels",), ep=EP) -> ps.Post:
    return ps.Post(
        episode=ep,
        episode_name=ps.display_name(ep),
        key=key,
        kicker=key,
        title=key,
        placeholder=False,
        short_title=key,
        platforms=tuple(ps.Platform(label, "—", ed.IDLE) for label in labels),
        who=who,
        who_label=ed.WHO_LABEL[who],
        at=at,
    )


def _tp(day: int, hour: int = 20, month: int = 12) -> datetime:
    return datetime(2026, month, day, hour, 0, tzinfo=ps.TAIPEI)


class TestViews:
    def test_list_groups_upcoming_by_day_and_splits_overdue_and_backlog(self):
        posts = [
            _post("b", _tp(23, 20)),
            _post("a", _tp(23, 12)),
            _post("c", _tp(25)),
            _post("late", _tp(19)),
            _post("late-done", _tp(18), who=ed.DONE),
            _post("none", None),
            _post("none-done", None, who=ed.DONE),
        ]
        groups = ps.upcoming(posts, TODAY)
        assert [(g.day.day, [p.key for p in g.posts]) for g in groups] == [
            (23, ["a", "b"]),
            (25, ["c"]),
        ]
        assert [p.key for p in ps.overdue(posts, TODAY)] == ["late"]
        assert [p.key for p in ps.unscheduled(posts)] == ["none"]

    def test_month_grid_starts_monday_and_fills_whole_weeks(self):
        weeks = ps.month_grid([_post("x", _tp(23))], date(2026, 12, 1))
        assert weeks[0][0].day == date(2026, 11, 30)  # 12/1 是週二
        assert weeks[-1][-1].day == date(2027, 1, 3)
        assert all(len(w) == 7 for w in weeks)
        cell = next(c for w in weeks for c in w if c.day == date(2026, 12, 23))
        assert [p.key for p in cell.posts] == ["x"]
        assert not weeks[0][0].in_month

    def test_in_month_only_lists_that_month(self):
        posts = [_post("dec", _tp(23)), _post("jan", _tp(2, month=1).replace(year=2027))]
        assert [p.key for g in ps.in_month(posts, date(2026, 12, 1)) for p in g.posts] == ["dec"]

    def test_due_dispatcher_only_matters_for_future_ig_and_fb_page_posts(self):
        now = _tp(21, 12)
        assert ps.needs_due_dispatcher([_post("ig", _tp(23))], now)
        assert ps.needs_due_dispatcher([_post("fb", _tp(23), labels=("FB 粉專",))], now)
        assert not ps.needs_due_dispatcher([_post("yt", _tp(23), labels=("YouTube",))], now)
        assert not ps.needs_due_dispatcher([_post("past", _tp(20))], now)
        assert not ps.needs_due_dispatcher([_post("none", None)], now)

    def test_backlog_summary_names_each_kind_once(self, root):
        _episode(root)
        (episode,) = _build(root)
        assert ps.summary(list(episode.posts)) == (
            "完整節目、MP3、長精華 ×3、短片 ×3、IG 圖卡、FB 貼文"
        )


class TestWhichEpisodes:
    def test_only_linked_unarchived_projects_whose_folder_exists(self, root, tmp_path):
        vault = tmp_path / "vault"
        _episode(root, EP)
        _episode(root, EP2)
        _episode(root, "20261201 初剪測試")  # 沒有專案連到它
        _episode(root, "20260721 呂冠緯")
        _project(vault, "【Pod】毛巾", episode=EP)
        _project(vault, "【Pod】傑克飛", episode=EP2)
        _project(vault, "呂冠緯", episode="20260721 呂冠緯", status="archived")
        _project(vault, "【Pod】李惠貞", episode="20261111 李惠貞")  # 資料夾不存在
        _project(vault, "【Pod】Nelson")  # 還沒連
        assert ps.linked_episodes(vault, root) == [EP2, EP]

    def test_no_vault_or_root_means_no_episodes(self, root, tmp_path):
        assert ps.linked_episodes(None, root) == []
        assert ps.linked_episodes(tmp_path / "vault", None) == []

    def test_episode_list_adds_episodes_that_only_have_uploads(self, root, tmp_path):
        """一份名單：連到專案的集數，加上資料庫裡有成品的舊集數（資料夾在不在都算）。"""
        vault = tmp_path / "vault"
        _episode(root, EP)
        _project(vault, "【Pod】毛巾", episode=EP)
        releases = [{"episode": "20260901 蘇予昕"}, {"episode": EP}, {"episode": "20260415 安吉"}]
        assert ps.episode_list(vault, root, releases) == [EP, "20260901 蘇予昕", "20260415 安吉"]


OLD = "20260901 蘇予昕"


def _release(cut: str, fmt: str = "long", *, file_path: str = "", **youtube):
    return {
        "episode": OLD,
        "cut_id": cut,
        "format": fmt,
        "file_path": file_path,
        "duration_sec": 50,
        "work_title": f"{cut} 工作代號",
        "targets": [{"platform": "youtube", "status": "draft", **youtube}],
    }


class TestUploadsOnly:
    """資料夾已經不在的舊集數：只剩資料庫裡的成品（舊的發布審核清單列得到它們）。"""

    def _build(self, root, vault, *releases, items=()):
        by_cut = {r["cut_id"]: r for r in releases}
        rows = [{k: v for k, v in r.items() if k != "targets"} for r in releases]
        return ps.build(
            root,
            vault,
            now=NOW,
            episodes=[OLD],
            calendar_items=tuple(items) or tuple(_item(OLD, r["cut_id"], None) for r in releases),
            release_lookup=lambda ep, cut: by_cut.get(cut),
            anchor_lookup=lambda ep, cut: None,
            release_rows=rows,
        )

    def test_each_upload_is_a_post_with_what_it_still_needs(self, root, tmp_path):
        vault = tmp_path / "vault"
        (vault / "thumbs").mkdir(parents=True)
        (vault / "thumbs" / "cover.png").write_bytes(b"png")
        movie = tmp_path / "L03.mp4"
        movie.write_bytes(b"v")
        ready = _release(
            "punch-L03",
            file_path=str(movie),
            title="退休不會解脫的幻覺",
            description="描述",
            thumbnail_path="thumbs/cover.png",
        )
        no_desc = _release("punch-L02", file_path=str(movie), title="你怕的不是失敗")
        (episode,) = self._build(root, vault, ready, no_desc)
        posts = {p.key: p for p in episode.posts}
        assert posts["long:punch-L03"].title == "退休不會解脫的幻覺"
        assert posts["long:punch-L03"].action == "核准上傳"
        assert posts["long:punch-L02"].action == "還缺：描述、封面"
        assert posts["long:punch-L02"].kicker == "長精華 · 2/2"
        assert (
            posts["long:punch-L03"].detail
            == "/bridge/publish/20260901%20%E8%98%87%E4%BA%88%E6%98%95/punch-L03"
        )

    def test_published_upload_reads_as_published(self, root, tmp_path):
        done = _release("punch-L04", status="published", url="https://youtu.be/abc")
        (episode,) = self._build(root, tmp_path / "vault", done)
        (post,) = episode.posts
        assert post.done and post.platforms[0].text == "已發布"
        assert ps.counts(list(episode.posts)).published == 1

    def test_short_lists_three_platforms_and_needs_no_cover(self, root, tmp_path):
        movie = tmp_path / "S01.mp4"
        movie.write_bytes(b"v")
        short = _release(
            "punch-S01", "short", file_path=str(movie), title="拖延不是懶", description="x"
        )
        (episode,) = self._build(root, tmp_path / "vault", short)
        (post,) = episode.posts
        assert [p.label for p in post.platforms] == ["YouTube Shorts", "IG Reels", "FB Reels"]
        assert post.action == "核准發布"  # 短片沒有封面是正常的，不算缺
        assert post.kicker == "直式短片 · 1/1"

    def test_upload_missing_from_the_calendar_gets_no_link(self, root, tmp_path):
        """月曆投影讀不到的（理論上不會發生），不亂給連結。"""
        r = _release("punch-L05")
        (episode,) = self._build(root, tmp_path / "vault", r, items=[_item(OLD, "other", None)])
        assert episode.posts[0].detail is None

    def test_folder_episode_also_lists_uploads_its_deliverables_miss(self, root, tmp_path):
        """資料夾還在、但成品不在選段結果裡：也要列（合併成一頁之後不能少）。"""
        _episode(root, OLD)
        extra = _release("ghost-L09", title="沒有選段紀錄")
        (episode,) = self._build(root, tmp_path / "vault", extra)
        post = next(p for p in episode.posts if p.key == "long:ghost-L09")
        assert post.kicker == "長精華 · ghost-L09"
        assert post.action == "還缺：成品檔、描述、封面"


class TestPage:
    @pytest.fixture
    def client(self, monkeypatch, tmp_path, root):
        monkeypatch.delenv("WEB_PASSWORD", raising=False)
        monkeypatch.delenv("WEB_SECRET", raising=False)
        monkeypatch.setenv("DISABLE_ROBIN", "1")
        monkeypatch.setenv("VAULT_PATH", str(tmp_path / "vault"))
        monkeypatch.setenv("NAKAMA_DOC_INDEX_DB_PATH", str(tmp_path / "doc_index.db"))
        monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(root))
        monkeypatch.setenv("NAKAMA_EPISODE_FOLDER_RECONCILE", "0")
        _episode(root, EP)
        _episode(root, EP2)
        _project(tmp_path / "vault", "【Pod】毛巾", episode=EP)
        _project(tmp_path / "vault", "【Pod】傑克飛", episode=EP2)

        import thousand_sunny.app as app_module
        import thousand_sunny.auth as auth_module
        import thousand_sunny.routers.publish_schedule as route_module

        importlib.reload(auth_module)
        importlib.reload(route_module)
        importlib.reload(app_module)
        return TestClient(app_module.app)

    def test_all_episodes_list_shows_totals_and_a_backlog_row_per_episode(self, client):
        html = client.get("/bridge/publish").text
        assert "<h1>全部集數</h1>" in html
        assert "總共會發" in html and ">36<small>" in html
        assert html.count('class="ps-blrow"') == 2
        assert html.index("傑克飛") < html.index("毛巾")  # 新的在前

    def test_single_episode_lists_each_piece_in_backlog(self, client):
        html = client.get("/bridge/publish", params={"ep": EP}).text
        assert "<h1>毛巾</h1>" in html
        assert "2026-11-28 錄音" in html
        assert "這集會發" in html and ">18<small>" in html
        assert html.count('class="ps-row"') == 10
        assert 'aria-current="page">毛巾' in html

    def test_month_view_renders_a_monday_first_grid(self, client):
        html = client.get(
            "/bridge/publish", params={"ep": "all", "view": "month", "month": "2026-12"}
        ).text
        assert "2026 年 12 月" in html
        assert html.count('class="ps-wdh"') == 7
        assert html.index(">一<") < html.index(">日<")
        assert "month=2026-11" in html and "month=2027-01" in html

    def test_view_and_episode_links_keep_the_other_choice(self, client):
        html = client.get(
            "/bridge/publish", params={"ep": EP, "view": "month", "month": "2026-12"}
        ).text
        assert "ep=all&amp;view=month&amp;month=2026-12" in html
        assert "view=list&amp;month=2026-12" in html

    def test_unknown_episode_is_404_and_bad_month_is_400(self, client):
        assert client.get("/bridge/publish", params={"ep": "nope"}).status_code == 404
        assert client.get("/bridge/publish", params={"month": "2026-13"}).status_code == 400

    def test_old_schedule_url_redirects_and_keeps_the_choice(self, client):
        r = client.get(
            "/bridge/publish/schedule", params={"ep": EP, "view": "month"}, follow_redirects=False
        )
        assert r.status_code == 303
        assert r.headers["location"].startswith("/bridge/publish?ep=")
        assert "view=month" in r.headers["location"]

    def test_old_episode_page_redirects_to_the_single_episode_schedule(self, client):
        r = client.get(f"/bridge/publish/{EP}", follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"] == "/bridge/publish?ep=20261128+%E6%AF%9B%E5%B7%BE"

    def test_single_episode_has_the_episode_bar_with_publish_current(self, client):
        html = client.get("/bridge/publish", params={"ep": EP}).text
        assert 'class="eb"' in html
        assert 'aria-current="step"><b>發布</b>' in html
        assert 'href="/bridge/projects/' in html  # ← 這一集，回專案頁

    def test_all_episodes_has_no_episode_bar(self, client):
        assert 'class="eb"' not in client.get("/bridge/publish").text

    def test_time_setting_link_goes_to_the_calendar_for_that_episode(self, client):
        html = client.get("/bridge/publish", params={"ep": EP, "month": "2026-12"}).text
        assert 'href="/bridge/publish/calendar?month=2026-12&amp;episode=20261128+' in html

    def test_without_episode_root_says_so(self, client, monkeypatch):
        monkeypatch.delenv("PODCAST_EPISODES_ROOT")
        html = client.get("/bridge/publish").text
        assert ed.NO_ROOT_ERROR in html
