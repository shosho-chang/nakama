"""同一則內容的時間：發布頁、工作台、排程頁三邊看到的、改到的是同一個。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from shared.publish_plan import get_plans, set_plan
from tests.thousand_sunny import test_fb_post_publish as fb
from tests.thousand_sunny.test_carousel_review import client  # noqa: F401 — fixture
from tests.thousand_sunny.test_fb_post_publish import episode  # noqa: F401 — fixture
from tests.thousand_sunny.test_ig_cards_publish import (  # noqa: F401 — fixture
    REFUSED,
    _anchor,
    _soon,
    meta,
    site,
)
from thousand_sunny import episode_deliverables as ed
from thousand_sunny import fb_post_publish as fbp
from thousand_sunny import ig_cards_publish as igp
from thousand_sunny import publish_schedule as ps
from thousand_sunny.routers import publish_schedule as route


@pytest.fixture
def schedule(monkeypatch):
    monkeypatch.setattr(route, "check_auth", lambda _cookie: True)
    app = FastAPI()
    app.include_router(route.page_router)
    return TestClient(app)


def _typed(moment) -> str:
    return moment.astimezone(ps.TAIPEI).strftime("%Y-%m-%dT%H:%M")


def _row(episode_dir, key):
    now = datetime.now(UTC)
    items = {
        d.key: d for d in ed.collect(episode_dir, now=now, finished_lookup=lambda _d: {}).items
    }
    (one,) = ps.build(
        episode_dir.parent, None, now=now, episodes=[episode_dir.name], calendar_items=()
    )
    return items[key], {p.key: p for p in one.posts}[key]


def _set(schedule, episode_dir, key, kind, at="", op="set"):
    return schedule.post(
        "/bridge/publish/time",
        data={"episode": episode_dir.name, "key": key, "kind": kind, "at": at, "op": op},
        follow_redirects=False,
    )


# ── IG 圖卡 ──────────────────────────────────────────────────────────────────


@pytest.fixture
def cards(site, monkeypatch):  # noqa: F811
    folder = site.package.parent
    monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(folder.parent))
    (folder / "transcript_prose.md").write_text("逐字稿", encoding="utf-8")
    spec = site.package / "editorial" / "r001" / "copy_spec.v1.json"
    spec.parent.mkdir(parents=True, exist_ok=True)
    if not spec.exists():
        spec.write_text("{}", encoding="utf-8")
    return folder


def test_cards_scheduled_on_their_page_show_everywhere(site, cards, schedule):  # noqa: F811
    assert _row(cards, "carousel")[0].action == "發布"
    at = _soon()
    site.schedule(at)
    work, post = _row(cards, "carousel")
    assert work.who == ed.WAIT and work.action.endswith("發布")
    assert _typed(post.at) == _typed(at)
    assert post.edit.kind == "carousel"


def test_changing_cards_on_the_schedule_page_changes_the_real_time(site, cards, schedule):  # noqa: F811
    site.schedule(_soon())
    later = (datetime.now(ps.TAIPEI) + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
    assert _set(schedule, cards, "carousel", "carousel", later).status_code == 303
    assert site.state == igp.SCHEDULED
    assert _row(cards, "carousel")[1].at.strftime("%Y-%m-%dT%H:%M") == later
    assert _set(schedule, cards, "carousel", "carousel", op="clear").status_code == 303
    assert site.state == igp.NEW
    assert _row(cards, "carousel")[1].at is None and get_plans(cards.name) == {}


def test_a_time_noted_before_publishing_says_it_still_needs_him(site, cards, schedule):  # noqa: F811
    at = _soon()
    assert _set(schedule, cards, "carousel", "plan", _typed(at)).status_code == 303
    post = _row(cards, "carousel")[1]
    assert (post.edit.kind, post.who, post.action) == ("plan", ed.YOU, "排定發布")
    assert _typed(at) in site.html  # 發布頁帶入同一個時間


def test_a_stale_schedule_page_cannot_note_a_time_over_a_real_one(site, cards, schedule):  # noqa: F811
    site.schedule(_soon())
    r = _set(schedule, cards, "carousel", "plan", _typed(_soon()))
    assert r.status_code == 409 and "已經排定" in r.json()["detail"]


def test_cards_missed_and_refused_say_why_on_the_workbench(site, cards, meta):  # noqa: F811
    site.schedule(_soon())
    _anchor(site, datetime.now(UTC) - timedelta(hours=3))
    work, post = _row(cards, "carousel")
    assert (work.who, work.action) == (ed.STUCK, "過了時間沒發") and "沒有發出去" in work.note
    assert post.at is None  # 沒有還算數的時間
    site.send()
    meta(media_publish=REFUSED)
    work, _post = _row(cards, "carousel")
    assert (work.who, work.action) == (ed.STUCK, "沒有發出去") and "no permission" in work.note


def test_cards_that_went_out_are_done(site, cards, meta):  # noqa: F811
    site.send()
    meta()
    work, post = _row(cards, "carousel")
    assert work.who == ed.DONE and work.at == len(work.stages)
    assert [t.text for t in work.targets] == ["已發布", "手動"]
    assert post.basis == "published" and post.at is not None and post.edit is None


# ── FB 貼文 ──────────────────────────────────────────────────────────────────


@pytest.fixture
def scheduled_post(episode, monkeypatch):  # noqa: F811
    monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(episode.parent))
    at = fb._scheduled(episode)
    return episode, at


def test_fb_post_time_is_the_one_facebook_has(scheduled_post, schedule, monkeypatch):
    folder, at = scheduled_post
    post = _row(folder, "fb-post")[1]
    assert post.at == at and post.edit.kind == "fb-post"
    page = fb.Page()
    monkeypatch.setattr(fbp, "_client", lambda: page)
    later = datetime.now(ps.TAIPEI) + timedelta(days=3)
    r = _set(schedule, folder, "fb-post", "fb-post", later.strftime("%Y-%m-%dT%H:%M"))
    assert r.status_code == 303, r.text
    assert fbp.scheduled_at(fbp.state(folder)) == later.replace(second=0, microsecond=0)
    set_plan(folder.name, "fb-post", later)
    assert _set(schedule, folder, "fb-post", "fb-post", op="clear").status_code == 303
    assert fbp.state(folder)["status"] == fbp.CANCELLED
    assert _row(folder, "fb-post")[1].at is None


def test_facebook_not_answering_is_said_in_words(scheduled_post, schedule, monkeypatch):
    folder, at = scheduled_post

    def offline():
        raise TimeoutError("timed out")

    monkeypatch.setattr(fbp, "_client", offline)
    later = (datetime.now(ps.TAIPEI) + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M")
    r = _set(schedule, folder, "fb-post", "fb-post", later)
    assert r.status_code == 409 and "FB 沒有收到" in r.json()["detail"]
    assert fbp.scheduled_at(fbp.state(folder)) == at


# ── 傳到 YouTube 的長片 ─────────────────────────────────────────────────────


class YouTube:
    """videos().list／update 的假件：記下送出去的 status。"""

    def __init__(self, **status) -> None:
        self.status = {"privacyStatus": "private", "embeddable": True, "madeForKids": False}
        self.status.update(status)
        self.sent: list[dict] = []
        self._answer: dict = {}

    def videos(self):
        return self

    def list(self, **_k):
        self._answer = {"items": [{"id": "v1", "status": dict(self.status)}]}
        return self

    def update(self, *, part, body):
        assert part == "status" and body["id"] == "v1"
        self.sent.append(body["status"])
        return self

    def execute(self):
        return self._answer


@pytest.fixture
def on_youtube(tmp_path, monkeypatch):
    from shared import release_store
    from thousand_sunny import youtube_status

    monkeypatch.setattr(youtube_status, "check_one", lambda *_a: {"ok": True})
    rid = release_store.register_release("20261218 甲", "full", "long", str(tmp_path / "x.mp4"))
    target = release_store.ensure_target(rid, "youtube")
    release_store.update_target(target, status="uploaded", video_id="v1")

    def change(yt, at, public=False):
        youtube_status.change_time("20261218 甲", "full", at, public=public, service=yt)
        return release_store.get_release("20261218 甲", "full")["targets"][0]["publish_at"]

    return change


def test_youtube_time_can_be_set_moved_and_cancelled_after_upload(on_youtube):
    yt, at = YouTube(), datetime(2099, 12, 25, 12, 0, tzinfo=UTC)
    assert on_youtube(yt, at).startswith("2099-12-25T12:00")
    # 其他設定原樣帶回去，YouTube 才不會清掉；madeForKids 是唯讀的，不能送
    assert yt.sent == [
        {"embeddable": True, "privacyStatus": "private", "publishAt": "2099-12-25T12:00:00Z"}
    ]
    assert on_youtube(yt, None) is None
    assert yt.sent[-1] == {"embeddable": True, "privacyStatus": "private"}
    assert on_youtube(yt, None, public=True)
    assert yt.sent[-1] == {"embeddable": True, "privacyStatus": "public"}


def test_a_video_already_public_is_never_hidden_again(on_youtube):
    yt = YouTube(privacyStatus="public")
    with pytest.raises(ValueError, match="已經公開"):
        on_youtube(yt, datetime(2099, 12, 25, tzinfo=UTC))
    assert yt.sent == []


def test_schedule_page_moves_an_uploaded_video(schedule, monkeypatch):
    asked = []
    monkeypatch.setattr(
        route.publish_review, "change_youtube_time", lambda *a: asked.append(a) or None
    )
    data = {"episode": "20261218 甲", "key": "full-youtube", "kind": "youtube", "id": "full"}
    r = schedule.post(
        "/bridge/publish/time",
        data={**data, "at": "2099-12-25T20:00", "op": "set"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert asked == [("20261218 甲", "full", "set", "2099-12-25T20:00")]
