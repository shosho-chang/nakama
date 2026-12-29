"""IG 限時動態：圖上的字從哪來、每張的狀態、出圖、專案頁區塊、選時間那一頁。

文案 fixture 照 2026-12-22 洪元建那集 IG 圖卡的格式（節錄）。出圖不真的開 Chrome。
"""

from __future__ import annotations

import base64
import importlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit
from urllib.request import url2pathname

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from agents.brook import ig_story_picks as picks
from scripts import ig_stories as cli
from scripts import render_ig_stories as renderer
from shared import ig_stories as igs
from shared import release_store
from shared.publish_plan import get_plans, set_plan
from thousand_sunny import episode_deliverables as ed
from thousand_sunny import ig_stories_make as maker
from thousand_sunny import publish_schedule as ps

EP = "20261222 洪元建"
NOW = datetime(2026, 12, 29, 4, 0, tzinfo=UTC)
VIDEO = "o_FWEJ_abPA"
TITLE = "當年一句「會餓死」就放棄的夢想，現在還來得及嗎？ ft. 《宅男打籃球》洪元建"


def _png(path: Path, size=(40, 40), box=None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    image.paste((200, 120, 60, 255), box or (0, 0, *size))
    image.save(path)
    return path


def _json(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _spec() -> dict:
    return {
        "episode": {"number": 138, "guest_name": "洪元建", "guest_title": "漫畫家"},
        "pages": [{"role": "hook"}, {"role": "cta", "emphasis": "現在還來得及嗎？"}],
    }


@pytest.fixture
def episode(tmp_path: Path) -> Path:
    d = tmp_path / "Footages" / EP
    root = d / "ig-carousel"
    _json(root / "current.json", {"revision": "r002", "manifest": "G:/moved/away.json"})
    _json(root / "revisions" / "r002" / "copy_spec.v1.json", _spec())
    _png(root / "templates" / "abc" / "assets" / "logo" / "face-mark-black.png")
    _png(d / "final" / "cover-full.png")
    (d / "final" / "title-full.txt").write_text(TITLE + "\n", encoding="utf-8")
    text = "【課程】\nhttps://example.com\n\n今天的來賓是阿建老師！\n\n他的書 https://b.com\n"
    (d / "final" / "description-full.txt").write_text(text, encoding="utf-8")
    return d


def _line(name: str, text: str) -> dict:
    face, mouth = [0.5, 0.2, 0.7, 0.6], [0.6, 0.5]
    return {"id": name, "text": [text], "at": 1.0, "face": face, "mouth": mouth}


def _picked(episode_dir: Path, title: str = "", on_step=None) -> dict:
    lines = [_line("q1", "我畫漫畫應該會餓死"), _line("q2", "就這個小夢想"), _line("q3", "第三句")]
    for line in lines:
        _png(episode_dir / igs.FRAMES / f"{line['id']}.jpg".replace(".jpg", ".png"))
        (episode_dir / igs.FRAMES / f"{line['id']}.png").replace(
            episode_dir / igs.FRAMES / f"{line['id']}.jpg"
        )
    return {"ring": "會餓死", "lines": lines}


def _make_images(episode: Path) -> None:
    for kind in igs.KINDS:
        _png(episode / igs.STORIES_DIR / f"{kind.key}.png", (108, 192))


def _state(episode: Path, kind: str = "youtube", at=None, video_id=VIDEO, now=NOW) -> str:
    times = {kind: at} if at else {}
    found = igs.stories(episode, times=times, video_id=video_id, now=now)
    return next(s.state for s in found if s.kind.key == kind)


class TestSource:
    def test_words_are_the_ones_already_decided(self, episode):
        src = igs.source(episode)
        assert (src.revision, src.number, src.guest_name) == ("r002", 138, "洪元建")
        assert src.full_title == TITLE
        assert src.title == "當年一句「會餓死」就放棄的夢想，現在還來得及嗎？"
        assert src.title_emphasis == "現在還來得及嗎？"
        # 開頭的課程連結跳過，介紹來賓那一段以後照抄
        assert src.description == "今天的來賓是阿建老師！\n\n他的書 https://b.com"

    def test_says_what_is_missing(self, episode, tmp_path):
        with pytest.raises(igs.NotReady, match="IG 圖卡"):
            igs.source(tmp_path)
        (episode / "final" / "description-full.txt").unlink()
        with pytest.raises(igs.NotReady, match="說明欄"):
            igs.source(episode)
        (episode / "final" / "cover-full.png").unlink()
        with pytest.raises(igs.NotReady, match="封面"):
            igs.source(episode)

    def test_each_bubble_has_its_own_line_until_he_picks_one(self, episode):
        igs.update(episode, {"picks": _picked(episode)})
        ids = {k.key: (igs.line_of(episode, k) or {}).get("id") for k in igs.KINDS}
        assert ids == {"show": None, "youtube": "q1", "spotify": None, "apple": "q2"}
        igs.update(episode, {"items": {"apple": {"line": "q3"}}})
        assert igs.line_of(episode, igs.BY_KEY["apple"])["id"] == "q3"
        (episode / igs.FRAMES / "q3.jpg").unlink()  # 畫面不在了就不能用
        assert igs.line_of(episode, igs.BY_KEY["apple"])["id"] == "q2"


class TestPicks:
    CUES = [
        picks.Cue(1, 0.0, 1.0, "我畫漫畫應該會餓死"),
        picks.Cue(2, 1.0, 2.0, "誰要看我畫漫畫"),
        picks.Cue(4, 5.0, 6.0, "這一句字幕特別特別長超過十四個字"),
        picks.Cue(5, 6.0, 7.0, "後來就真的畫了"),
    ]

    def test_only_unbroken_short_guest_lines_survive(self):
        rows = [(1, 2), (2, 2), (2, 4), (4, 4), (5, 5), (9, 9)]
        answer = {"quotes": [{"first": a, "last": b} for a, b in rows], "ring": "會餓死"}
        quotes, ring = picks.checked(answer, self.CUES, TITLE)
        # 重疊的、中間夾著主持人的、太長的、不存在的都不收
        assert [[c.n for c in q] for q in quotes] == [[1, 2], [5]]
        assert ring == "會餓死"

    def test_a_broken_answer_is_no_answer(self):
        for answer in (None, [], {"quotes": [{"first": "x"}, 3 and {}], "ring": "標題裡沒有的"}):
            assert picks.checked(answer, self.CUES, TITLE) == ([], "")

    def test_only_the_guest_camera_counts(self):
        def shot(*box):
            image = Image.new("RGB", (480, 270), (20, 20, 20))
            image.paste((230, 200, 180), box)
            return image

        guest, host = shot(300, 40, 420, 270), shot(40, 40, 160, 270)
        refs = {"guest": [picks._look(guest)], "host": [picks._look(host)]}
        assert picks.only_guest(shot(304, 42, 424, 270), refs)
        assert not picks.only_guest(host, refs)
        assert not picks.only_guest(shot(0, 200, 480, 270), refs)

    def test_frames_reach_an_episode_on_another_drive(self, episode, tmp_path, monkeypatch):
        """暫存在 C 槽、集數在 G 槽：Windows 的 os.replace 不能跨磁碟。"""
        video = episode / "editorial-master" / "v1" / "master.mp4"
        video.parent.mkdir(parents=True)
        video.write_bytes(b"x")
        tmp = tmp_path / "C-temp"
        frame, real = _png(tmp / "a.png"), picks.os.replace

        def same_folder_only(a, b):
            if Path(a).parent != Path(b).parent:
                raise OSError(17, "cannot move the file to a different disk drive")
            real(a, b)

        face = {"box": [0.5, 0.2, 0.7, 0.6], "mouth": [0.6, 0.5], "score": 1.0}
        monkeypatch.setattr(picks.os, "replace", same_folder_only)
        monkeypatch.setattr(picks, "camera_references", lambda _d: {"guest": [1], "host": []})
        monkeypatch.setattr(picks, "guest_cues", lambda _d: self.CUES)
        monkeypatch.setattr(picks, "guest_name", lambda _d: "洪元建")
        monkeypatch.setattr(picks, "_landmarker", lambda: None)
        monkeypatch.setattr(picks, "best_frame", lambda *_a: (frame, 1.0, face))
        answer = {"quotes": [{"first": 1, "last": 2}, {"first": 5, "last": 5}], "ring": "會餓死"}
        frames = episode / igs.FRAMES
        got = picks.pick(episode, TITLE, frames, tmp, ask=lambda _p: answer)
        igs.update(episode, {"picks": got})
        assert [x["id"] for x in igs.lines(episode)] == ["q1", "q5"]
        assert sorted(p.name for p in frames.iterdir()) == ["q1.jpg", "q5.jpg"]

    def test_asks_only_through_the_subscription(self, monkeypatch):
        import shared.anthropic_client as client_module

        asked = {}

        def ask(prompt, **kw):
            asked.update(kw)
            return '```json\n{"quotes": [{"first": 5, "last": 5}], "ring": "會餓死"}\n```'

        monkeypatch.setattr(client_module, "ask_claude", ask)
        quotes, ring = picks.checked(picks._ask("x"), self.CUES, TITLE)
        assert asked["auth_policy"] == "subscription_required"
        assert ([c.n for c in quotes[0]], ring) == ([5], "會餓死")

    def test_moments_stay_inside_the_line(self):
        times = picks.moments(self.CUES[:2])
        assert times[0] >= 0.0 and times[-1] <= 2.0 and times == sorted(times)
        assert len(picks.moments([picks.Cue(1, 0.0, 0.2, "短")])) == 1


class TestState:
    def test_walks_from_no_image_to_posted(self, episode):
        later = NOW + timedelta(hours=10)
        assert _state(episode) == igs.NO_IMAGE
        _make_images(episode)
        assert _state(episode, video_id=None) == igs.NO_LINK
        assert _state(episode) == igs.NO_TIME
        assert _state(episode, at=later) == igs.READY
        assert _state(episode, at=NOW - timedelta(minutes=1)) == igs.MISSED
        igs.record_scheduled(episode, "youtube", later)
        assert _state(episode, at=later) == igs.IN_META
        # 時間到了不等於發出去了：看過 IG 才算
        assert _state(episode, at=later, now=later + timedelta(minutes=5)) == igs.CHECK
        igs.record_posted(episode, "youtube", later)
        assert _state(episode, at=later, now=later + timedelta(minutes=5)) == igs.POSTED

    def test_changing_the_time_after_meta_needs_a_move(self, episode):
        _make_images(episode)
        igs.record_scheduled(episode, "youtube", NOW + timedelta(hours=10))
        found = igs.stories(
            episode, times={"youtube": NOW + timedelta(hours=20)}, video_id=VIDEO, now=NOW
        )
        story = next(s for s in found if s.kind.key == "youtube")
        assert story.state == igs.READY and story.moved and story.locked

    def test_skipping_something_already_in_meta_is_not_done_yet(self, episode):
        _make_images(episode)
        igs.update(episode, {"items": {"apple": {"skip": True}, "youtube": {"skip": True}}})
        igs.record_scheduled(episode, "youtube", NOW + timedelta(hours=10))
        assert _state(episode, "apple") == igs.SKIPPED
        assert _state(episode, "youtube") == igs.CANCEL

    def test_meta_may_have_posted_before_the_change_got_there(self, episode):
        """排 22:00，後來改時間或不發，但 Meta 沒動到：22:00 一過就要先去看，不能再排一次。"""
        _make_images(episode)
        meta, later = NOW + timedelta(hours=1), NOW + timedelta(hours=1, minutes=5)
        igs.record_scheduled(episode, "youtube", meta)
        assert _state(episode, at=meta + timedelta(hours=1), now=later) == igs.CHECK
        igs.update(episode, {"items": {"youtube": {"skip": True}}})
        assert _state(episode, now=later) == igs.CHECK

    def test_changed_words_or_cover_make_the_images_outdated(self, episode):
        assert not igs.outdated(episode)  # 還沒做過
        for name, text in (("title-full.txt", "換了 ft. 洪元建"), ("description-full.txt", "新的")):
            igs.update(episode, {"source": igs.fingerprint(igs.source(episode))})
            assert not igs.outdated(episode)
            (episode / "final" / name).write_text(text, encoding="utf-8")
            assert igs.outdated(episode)
        igs.update(episode, {"source": igs.fingerprint(igs.source(episode))})
        _png(episode / "final" / "cover-full.png", (50, 50))
        assert igs.outdated(episode)


class TestLinks:
    PAGE = {
        "entities": {
            "items": {
                f"spotify:show:{igs.SPOTIFY_SHOW}": {
                    "pages": {
                        "items": [
                            {"entity": {"data": {"name": "EP138｜現在還來得及嗎？", "id": "abc"}}},
                            {"entity": {"data": {"name": "EP13｜別集", "id": "nope"}}},
                        ]
                    }
                }
            }
        }
    }

    def _html(self) -> str:
        state = base64.b64encode(json.dumps(self.PAGE).encode()).decode()
        return f'<script id="initialState" type="text/plain">{state}</script>'

    def test_matches_by_episode_number(self):
        assert igs.spotify_link(self._html(), 138) == "https://open.spotify.com/episode/abc"
        assert igs.spotify_link(self._html(), 139) == ""
        assert igs.spotify_link("<html>改版了</html>", 138) == ""
        rows = {
            "results": [
                {
                    "kind": "podcast-episode",
                    "trackName": "EP138｜現在還來得及嗎？",
                    "trackViewUrl": "https://podcasts.apple.com/tw/podcast/x/id1496354494?i=77&uo=4",
                }
            ]
        }
        assert igs.apple_link(rows, 138).endswith("/id1496354494?i=77")
        assert igs.apple_link(rows, 13) == ""

    def test_a_failed_lookup_keeps_what_was_found_before(self, episode):
        import httpx

        def down(url):
            raise httpx.ConnectError("offline")

        igs.update(episode, {"links": {"spotify": "https://open.spotify.com/episode/abc"}})
        assert igs.refresh_links(episode, get=down) == {
            "spotify": "https://open.spotify.com/episode/abc"
        }


def _chrome(cmd, **_kw):
    out = next(a.split("=", 1)[1] for a in cmd if a.startswith("--screenshot="))
    _png(Path(out), (renderer.WIDTH, renderer.HEIGHT))


class TestRender:
    @pytest.fixture(autouse=True)
    def _length(self, monkeypatch):
        monkeypatch.setattr(renderer, "minutes", lambda _d: 60)

    def test_makes_four_images_and_keeps_the_picks(self, episode):
        asked = []

        def pick(*args):
            asked.append(args[1])
            return _picked(*args)

        made = renderer.render(episode, intro="一句介紹。", pick=pick, run=_chrome)
        assert [p.stem for p in made] == ["show", "youtube", "spotify", "apple"]
        saved = igs.record(episode)
        assert not igs.outdated(episode) and saved["intro"] == "一句介紹。"
        assert not list((episode / "ig-stories").glob(".*"))
        renderer.render(episode, pick=pick, run=_chrome)
        assert asked == [TITLE]  # 重做圖不重挑
        igs.update(episode, {"items": {"apple": {"line": "q3"}}})
        (episode / "final" / "title-full.txt").write_text("換了標題 ft. 洪元建", encoding="utf-8")
        renderer.render(episode, pick=pick, run=_chrome)
        assert asked[1:] == ["換了標題 ft. 洪元建"]
        assert "line" not in igs.record(episode)["items"]["apple"]  # 舊的那批已經不在了

    def test_a_failure_keeps_the_old_images_and_says_why(self, episode):
        renderer.render(episode, pick=_picked, run=_chrome)
        before = (episode / "ig-stories" / "apple.png").read_bytes()

        def broken(cmd, **_kw):
            raise OSError("chrome 不見了")

        with pytest.raises(OSError):
            renderer.render(episode, pick=_picked, run=broken)
        assert (episode / "ig-stories" / "apple.png").read_bytes() == before
        assert "圖沒做成" in igs.record(episode)["error"]

    def test_a_card_that_does_not_fit_is_refused(self, episode):
        """ig-story-card.js 排好才拿掉左上角的記號；還在就是字放不下或圖沒載完。"""

        def unfinished(cmd, **_kw):
            _chrome(cmd)
            out = next(a.split("=", 1)[1] for a in cmd if a.startswith("--screenshot="))
            image = Image.open(out).convert("RGB")
            image.paste((255, 0, 255), (0, 0, 6, 6))
            image.save(out)

        with pytest.raises(igs.NotReady, match="排不下"):
            renderer.render(episode, pick=_picked, run=unfinished)
        assert not list((episode / "ig-stories").glob("*.png"))

    def test_a_line_that_does_not_fit_gives_way_to_the_next_one(self, episode):
        def picky(cmd, **_kw):
            _chrome(cmd)
            html = Path(url2pathname(urlsplit(cmd[-1]).path)).read_text(encoding="utf-8")
            if "我畫漫畫應該會餓死" in html.partition("window.STORY")[2]:
                out = next(a.split("=", 1)[1] for a in cmd if a.startswith("--screenshot="))
                image = Image.open(out).convert("RGB")
                image.paste((255, 0, 255), (0, 0, 6, 6))
                image.save(out)

        renderer.render(episode, pick=_picked, run=picky)
        ids = {k.key: igs.line_of(episode, k)["id"] for k in igs.KINDS if k.quote}
        assert ids == {"youtube": "q3", "apple": "q2"}
        igs.update(episode, {"items": {"apple": {"line": "q1"}}})
        with pytest.raises(igs.NotReady, match="排不下"):  # 他自己選的那句不偷換
            renderer.render(episode, kinds=["apple"], run=picky)

    def test_changing_a_line_never_asks_for_new_picks(self, episode):
        renderer.render(episode, pick=_picked, run=_chrome)
        (episode / "final" / "title-full.txt").write_text("換了標題 ft. 洪元建", encoding="utf-8")

        def never(*_a):
            raise AssertionError("換台詞不該重挑")

        with pytest.raises(igs.NotReady, match="先重做圖"):
            renderer.render(episode, kinds=["apple"], pick=never, run=_chrome)

    def test_copy_cannot_break_out_of_the_script_tag(self, episode):
        src = igs.source(episode)
        html = renderer.build_html(igs.BY_KEY["show"], src, intro="</script><b>x")
        assert "</script><b>x" not in html

    def test_the_job_reports_where_it_is(self, episode, monkeypatch):
        steps = []
        receipt = episode / maker.RECEIPT
        maker.start(episode, spawn=lambda cmd, log: steps.append(cmd))
        attempt = steps[0][steps[0].index("--attempt-id") + 1]
        assert maker.running(episode) == "準備"
        assert not maker.start(episode, spawn=lambda *_a: steps.append("第二個"))
        monkeypatch.setattr(renderer, "render", lambda d, on_step: on_step("挑台詞"))
        monkeypatch.setattr(igs, "refresh_links", lambda d: steps.append(maker.running(d)))
        assert renderer.run_job(episode, receipt, attempt) == 0
        assert steps[1:] == ["找連結"] and maker.running(episode) is None


class TestProjectPage:
    def _rows(self, episode, **kw):
        kw.setdefault("finished_lookup", lambda _d: {})
        found = ed.collect(episode, now=NOW, **kw).groups
        return next(g for g in found if g.name == "限時動態").items

    def test_before_images_it_is_one_row_with_a_button(self, episode):
        (row,) = self._rows(episode)
        assert (row.key, row.who, row.make) == ("stories", ed.IDLE, "做限動圖")
        (episode / "final" / "cover-full.png").unlink()
        (row,) = self._rows(episode)
        assert row.make is None and "封面" in row.note

    def test_four_tiles_say_what_each_one_waits_for(self, episode):
        _make_images(episode)
        release_store.register_release(EP, "full", "long", "G:/x.mp4", duration_sec=10)
        rid = release_store.get_release(EP, "full")["id"]
        release_store.update_target(
            release_store.ensure_target(rid, "youtube"), video_id=VIDEO, status="uploaded"
        )
        set_plan(EP, "story:show", NOW + timedelta(hours=10))
        rows = {r.key: r for r in self._rows(episode)}
        assert (rows["story:youtube"].who, rows["story:youtube"].action) == (ed.YOU, "選時間")
        # 還沒有自動排進 Meta，不能寫成「我在做」
        assert (rows["story:show"].who, rows["story:show"].action) == (ed.WAIT, "等排進 Meta")
        assert rows["story:spotify"].action == "等節目上架"
        assert rows["story:apple"].sticker == "Apple Podcasts 收聽"  # 疊在縮圖上
        igs.record_scheduled(episode, "show", NOW + timedelta(hours=10))
        rows = {r.key: r for r in self._rows(episode)}
        assert rows["story:show"].action == "12/29 22:00 發布"

    def test_while_making_it_says_so_and_offers_no_button(self, episode):
        maker.start(episode, spawn=lambda *_a: None)
        (row,) = self._rows(episode)
        assert (row.who, row.action, row.make) == (ed.ME, "做圖中 · 準備", None)
        job = json.loads((episode / maker.RECEIPT).read_text(encoding="utf-8"))
        _json(episode / maker.RECEIPT, {**job, "deadline_at": "2026-01-01T00:00:00+00:00"})
        (row,) = self._rows(episode)
        assert (row.who, row.make) == (ed.STUCK, "再試一次") and "停了" in row.note

    def test_a_dead_process_is_not_still_working(self, episode):
        import subprocess
        import sys
        from types import SimpleNamespace

        maker.start(episode, spawn=lambda *_a: SimpleNamespace(pid=os.getpid()))
        assert maker.running(episode) == "準備"
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        job = json.loads((episode / maker.RECEIPT).read_text(encoding="utf-8"))
        _json(episode / maker.RECEIPT, {**job, "pid": gone.pid})
        assert maker.running(episode) is None and "停了" in maker.failure(episode)

    def test_schedule_lists_only_real_stories(self, episode):
        items = ed.collect(episode, now=NOW, finished_lookup=lambda _d: {}).items
        assert not [p for p in ps._posts_of(EP, episode, items) if "stor" in p["key"]]
        _make_images(episode)
        igs.update(episode, {"items": {"apple": {"skip": True}}})
        igs.record_scheduled(episode, "youtube", NOW + timedelta(hours=10))
        items = ed.collect(episode, now=NOW, finished_lookup=lambda _d: {}).items
        keys = [p["key"] for p in ps._posts_of(EP, episode, items) if "stor" in p["key"]]
        assert keys == ["story:show", "story:youtube", "story:spotify"]
        when, basis, edit = ps.social_times(episode, NOW)["story:youtube"]
        assert (f"{when:%m/%d %H:%M}", basis, edit) == ("12/29 22:00", "scheduled", None)


@pytest.fixture
def client(monkeypatch, tmp_path: Path, episode: Path) -> TestClient:
    monkeypatch.setenv("NAKAMA_DEV_AUTH_BYPASS", "1")
    monkeypatch.setenv("DISABLE_ROBIN", "1")
    monkeypatch.setenv("NAKAMA_CAROUSEL_AUTORUN", "0")
    monkeypatch.setenv("VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(tmp_path / "Footages"))
    monkeypatch.setenv("NAKAMA_DOC_INDEX_DB_PATH", str(tmp_path / "doc_index.db"))
    import thousand_sunny.app as app_module
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.ig_stories as page_module

    importlib.reload(auth_module)
    importlib.reload(page_module)
    importlib.reload(app_module)
    return TestClient(app_module.app, follow_redirects=False)


URL = f"/bridge/ig-stories/{quote(EP)}"


def _local(moment: datetime) -> str:
    return moment.astimezone(ed.TAIPEI).strftime("%Y-%m-%dT%H:%M")


class TestPage:
    def _form(self, **change) -> dict:
        form = {}
        for kind in igs.KINDS:
            form |= {f"sticker_{kind.key}": kind.sticker, f"at_{kind.key}": ""}
        return form | change

    def test_waits_for_the_carousel(self, client, episode):
        (episode / "ig-carousel" / "current.json").unlink()
        page = client.get(URL)
        assert page.status_code == 200 and "等 IG 圖卡做好" in page.text
        assert "/make" not in page.text

    def test_save_keeps_sticker_time_and_skip(self, client, episode):
        _make_images(episode)
        at = datetime.now(UTC).replace(second=0, microsecond=0) + timedelta(days=2)
        change = {"sticker_youtube": "看完整節目", "at_youtube": _local(at), "skip_apple": "1"}
        r = client.post(URL, data=self._form(**change))
        assert r.status_code == 303 and "saved=1" in r.headers["location"]
        items = igs.record(episode)["items"]
        assert items["youtube"] == {"sticker": "看完整節目"} and items["apple"] == {"skip": True}
        assert get_plans(EP) == {(EP, "story:youtube"): at}
        html = client.get(URL).text
        assert 'value="看完整節目"' in html and _local(at) in html
        client.post(URL, data=self._form())  # 取消不發、清掉時間
        assert igs.record(episode)["items"]["apple"] == {} and not get_plans(EP)

    def test_one_bad_field_saves_nothing(self, client, episode):
        _make_images(episode)
        past = _local(datetime.now(UTC) - timedelta(hours=1))
        for bad in ({"at_apple": past}, {"sticker_show": "字" * 26}):
            change = {"sticker_youtube": "看完整節目", **bad}
            r = client.post(URL, data=self._form(**change, skip_spotify="1"))
            assert r.status_code == 422 and "⚠" in r.text
            assert "items" not in igs.record(episode) and not get_plans(EP)
            # 其他填好的還在，不用重打
            assert 'value="看完整節目"' in r.text and r.text.count(" checked") == 1
            assert next(iter(bad.values())) in r.text

    def test_a_good_save_clears_an_old_failure(self, client, episode):
        _make_images(episode)
        igs.update(episode, {"error": "圖沒做成：YouTube 的字或畫面排不下"})
        assert "排不下" in client.get(URL).text
        client.post(URL, data=self._form())
        assert "排不下" not in client.get(URL).text

    def test_what_meta_holds_cannot_change_silently(self, client, episode):
        _make_images(episode)
        at = datetime.now(UTC).replace(second=0, microsecond=0) + timedelta(days=2)
        set_plan(EP, "story:youtube", at)
        igs.record_scheduled(episode, "youtube", at)
        r = client.post(URL, data=self._form(sticker_youtube="換一句"))
        assert r.status_code == 422 and "不發的話勾" in r.text  # 清空時間不等於取消
        client.post(URL, data=self._form(sticker_youtube="換一句", at_youtube=_local(at)))
        assert "sticker" not in igs.record(episode)["items"]["youtube"]
        assert client.post(f"{URL}/make").status_code == 409

    def test_make_runs_in_the_background(self, client, episode, monkeypatch):
        opened = []
        monkeypatch.setattr(maker, "_spawn", lambda cmd, log: opened.append(cmd))
        monkeypatch.delenv("PYTEST_CURRENT_TEST")
        assert client.post(f"{URL}/make").status_code == 303
        client.post(f"{URL}/make")  # 按兩次只開一個
        assert len(opened) == 1 and str(episode) in opened[0]
        assert client.get(f"{URL}/making").json() == {"step": "準備"}
        page = client.get(URL).text
        assert "做圖中 · 準備" in page and f'action="{URL}/make"' not in page
        assert client.post(URL, data=self._form()).status_code == 409

    def test_changing_the_line_redraws_only_that_image(self, client, episode, monkeypatch):
        _make_images(episode)
        igs.update(episode, {"picks": _picked(episode)})
        drawn = []
        monkeypatch.setattr(renderer, "render", lambda d, kinds: drawn.append(kinds))
        page = client.get(URL).text
        assert page.count("我畫漫畫應該會餓死") == 2  # YouTube 和 Apple 都可以選
        same = {"line_youtube": "q1", "line_apple": "q2"}
        client.post(URL, data=self._form(**same))
        assert drawn == [] and igs.record(episode)["items"]["apple"] == {}
        client.post(URL, data=self._form(**same | {"line_apple": "q3"}))
        assert drawn == [["apple"]] and igs.record(episode)["items"]["apple"] == {"line": "q3"}

        def broken(d, kinds):
            raise OSError("chrome 不見了")

        monkeypatch.setattr(renderer, "render", broken)
        client.post(URL, data=self._form(**same | {"line_apple": "q1"}))
        # 圖還是 q3 那張，選單也要停在 q3
        assert igs.record(episode)["items"]["apple"] == {"line": "q3"}

    def test_serves_the_images(self, client, episode):
        _make_images(episode)
        assert client.get(f"{URL}/youtube.png?small=1").headers["content-type"] == "image/jpeg"
        assert client.get(f"{URL}/nope.png").status_code == 404

    def test_suggests_the_release_night(self):
        from thousand_sunny.routers.ig_stories import suggested

        release = datetime(2026, 12, 30, 11, 0, tzinfo=UTC)  # 台北 19:00
        got = {k: _local(v) for k, v in suggested(release, NOW).items()}
        assert got == {
            "youtube": "2026-12-30T22:00",
            "spotify": "2026-12-30T22:01",
            "apple": "2026-12-30T22:02",
            "show": "2026-12-31T22:00",
        }
        assert suggested(release, release + timedelta(days=3)) == {}


def test_due_lists_what_to_do_in_meta(episode):
    _make_images(episode)
    soon = datetime.now(UTC) + timedelta(days=1)
    igs.update(episode, {"items": {"show": {"skip": True}}})
    igs.record_scheduled(episode, "show", soon)
    plans = {(EP, "story:youtube"): soon, (EP, "story:apple"): soon}
    found = cli.due(episode.parent, {EP: VIDEO}, plans)
    # Apple 還沒有連結，不能排
    assert [(d["do"], d["kind"]) for d in found] == [("cancel", "show"), ("schedule", "youtube")]
    assert found[1]["link"].endswith(VIDEO)
