"""FB 貼文「發到粉專」（修修 2026-12-21：「我也想要在我們自己的平台上面用 API 去發」）。

不碰網路：Meta 換成假的 transport（``MetaGraphClient`` 是真的），R2 換成記錄檔案的假件。
鎖的是最難收拾的那幾件事：不會發成兩則、不確定有沒有發出去時不准直接重試、發的就是他看到的那一版。
"""

from __future__ import annotations

import importlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from agents.usopp.meta_graph import MetaGraphClient, MetaGraphConfig, MetaGraphRejectedError
from scripts import run_fb_post
from shared import comment_dm
from thousand_sunny import acceptance, publish_time
from thousand_sunny import episode_deliverables as ed
from thousand_sunny import fb_post_publish as fbp
from thousand_sunny import social_post_images as spi
from thousand_sunny import social_post_review as spr

EP = "20261218 傑克飛"
TEXT = f"EP137｜傑克飛：標題\n{spr.ZWSP}\n第一段。\n"
IDS = ["podcast-cover", "file:合照.png"]


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _picture(path: Path, size=(64, 36), mode="RGB") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new(mode, size, (200, 60, 20) if mode == "RGB" else (0, 0, 0, 0)).save(path)
    return path


def _build(root: Path) -> Path:
    d = root / EP
    _write(d / "transcript_prose.md", "x")
    _write(d / "repurpose" / "fb.md", TEXT)
    _picture(d / "final" / "cover-full.png")
    _picture(d / "repurpose" / "images" / "合照.png", mode="RGBA")
    spi.save_selection(d, IDS)
    spr.finalize(d)
    return d


@pytest.fixture
def episode(tmp_path: Path) -> Path:
    return _build(tmp_path / "Footages")


class FakeSpawn:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, command: list[str], _log: Path) -> SimpleNamespace:
        self.calls.append(command)
        return SimpleNamespace(pid=1)


def _start(episode: Path, spawn=None, **over) -> FakeSpawn:
    spawn = spawn or FakeSpawn()
    kwargs = {"marked": False, "final_sha": spr.sha(TEXT), "images": IDS, **over}
    assert fbp.start(episode, spawn=spawn, **kwargs) == fbp.RUNNING
    return spawn


def _set(episode: Path, **fields) -> None:
    path = fbp.receipt_path(episode)
    job = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**job, **fields}), encoding="utf-8")


class TestReady:
    def test_final_text_and_chosen_images_in_order(self, episode):
        text, images = fbp.check_ready(episode, marked=False)
        assert text == TEXT and [i.id for i in images] == IDS

    @pytest.mark.parametrize(
        ("change", "reason"),
        [
            (lambda d: (d / "repurpose" / ".final" / "fb.md").unlink(), "還沒定稿"),
            (lambda d: _write(d / "repurpose" / "fb.md", TEXT + "又改\n"), "重新定稿"),
            (lambda d: spi.save_selection(d, []), "還沒有選"),
        ],
    )
    def test_says_why_it_cannot_go_out(self, episode, change, reason):
        change(episode)
        with pytest.raises(fbp.NotReady, match=reason):
            fbp.check_ready(episode, marked=False)

    def test_placeholders_and_already_published_stop_it(self, episode):
        _write(episode / "repurpose" / "fb.md", TEXT + "【連結待補】\n")
        spr.finalize(episode)
        with pytest.raises(fbp.NotReady, match="連結"):
            fbp.check_ready(episode, marked=False)
        with pytest.raises(fbp.NotReady, match="已經標記發布"):
            fbp.check_ready(episode, marked=True)


class TestStart:
    def test_two_presses_start_one_run(self, episode):
        spawn = _start(episode)
        _start(episode, spawn)
        (command,) = spawn.calls
        assert command[1].endswith("run_fb_post.py") and command[2] == str(episode)
        assert fbp.state(episode)["attempt_id"] == command[command.index("--attempt-id") + 1]

    @pytest.mark.parametrize(
        "over", [{"final_sha": "older"}, {"images": IDS[::-1]}, {"images": IDS[:1]}]
    )
    def test_only_the_version_he_saw_goes_out(self, episode, over):
        with pytest.raises(fbp.NotReady, match="剛剛換過"):
            _start(episode, **over)
        assert fbp.state(episode) is None

    def test_unsure_result_needs_him_to_look_first(self, episode):
        spawn = _start(episode)
        _set(episode, status=fbp.UNKNOWN, error=fbp.UNSURE)
        with pytest.raises(fbp.NotReady, match="先到粉專"):
            _start(episode, spawn)
        _start(episode, spawn, again=True)
        assert len(spawn.calls) == 2

    def test_a_dead_run_is_unsure_only_after_the_post_was_being_sent(self, episode):
        _start(episode)
        past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        _set(episode, deadline_at=past)
        assert fbp.state(episode)["status"] == fbp.FAILED
        _set(episode, phase=fbp.POSTING)
        assert fbp.state(episode)["status"] == fbp.UNKNOWN

    def test_tests_can_never_post_for_real(self, episode):
        with pytest.raises(RuntimeError):
            fbp.start(episode, marked=False, final_sha=spr.sha(TEXT), images=IDS)


class FakeMeta:
    """假的 Graph：記下每一次呼叫；``feed``／``link`` 可以換成丟錯或回錯誤。"""

    def __init__(self, *, photo=None, feed=None, link=None) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.answers = {"photos": photo, "feed": feed}
        self.link = link

    def request(self, method, path, *, params=None, data=None):
        self.calls.append((method, path, dict(data or params or {})))
        tail = path.rsplit("/", 1)[-1]
        if method == "GET":
            answer, default = self.link, {"permalink_url": "https://www.facebook.com/p/1"}
        elif tail == "photos":
            answer, default = self.answers["photos"], {"id": f"photo{len(self.calls)}"}
        else:
            answer, default = self.answers["feed"], {"id": "PAGE_1"}
        if callable(answer):
            answer = answer()
        if isinstance(answer, Exception):
            raise answer
        return answer or default

    def paths(self) -> list[str]:
        return [path for _m, path, _d in self.calls]


class FakeStager:
    def __init__(self, cleanup_error: bool = False) -> None:
        self.files: list[tuple[str, str, tuple[int, int, int]]] = []
        self.cleaned: list[str] = []
        self.cleanup_error = cleanup_error

    def stage_files(self, paths):
        out = []
        for path in paths:
            with Image.open(path) as im:
                self.files.append((path.name, im.format, im.getpixel((1, 1))))
            out.append(SimpleNamespace(key=f"k{len(out)}", url=f"https://r2/{path.name}"))
        return out

    def cleanup(self, keys):
        self.cleaned = list(keys)
        if self.cleanup_error:
            raise RuntimeError("r2 down")


def _run(episode: Path, meta: FakeMeta, stager: FakeStager | None = None, attempt=None) -> int:
    attempt = attempt or fbp.state(episode)["attempt_id"]
    config = MetaGraphConfig("v26.0", "PAGE", "IG", "secret")
    return run_fb_post.run(
        episode,
        run_fb_post.Receipt(fbp.receipt_path(episode), attempt),
        client_factory=lambda: MetaGraphClient(config, meta),
        stager_factory=lambda: stager or FakeStager(),
    )


REFUSED = {"error": {"message": "(#200) no permission", "is_transient": False}}


class TestRun:
    def test_posts_the_final_text_with_images_in_order_and_marks_it(self, episode):
        _start(episode)
        meta, stager = FakeMeta(), FakeStager()
        assert _run(episode, meta, stager) == 0
        assert meta.paths() == ["PAGE/photos", "PAGE/photos", "PAGE/feed", "PAGE_1"]
        assert [d["published"] for _m, p, d in meta.calls if p.endswith("photos")] == ["false"] * 2
        assert meta.calls[2][2]["message"] == TEXT.strip()
        # 兩張都轉成 JPG、照順序；透明底補白，不會變成黑的
        assert [(n, f) for n, f, _c in stager.files] == [("01.jpg", "JPEG"), ("02.jpg", "JPEG")]
        assert min(stager.files[1][2]) > 250
        assert stager.cleaned == ["k0", "k1"]
        assert fbp.state(episode)["status"] == fbp.DONE
        assert ed.read_mark_links(episode) == {"fb_post": "https://www.facebook.com/p/1"}
        row = ed.fb_post(episode)
        assert row.who == ed.DONE and "你標記" not in row.targets[0].text

    def test_photo_failure_leaves_nothing_on_the_page(self, episode):
        _start(episode)
        meta = FakeMeta(photo=REFUSED)
        assert _run(episode, meta) == 1
        assert "PAGE/feed" not in meta.paths()
        job = fbp.state(episode)
        assert job["status"] == fbp.FAILED and job["error"] == "FB 沒有收：(#200) no permission"
        assert ed.read_marks(episode) == {}
        _start(episode)  # 沒發出去：可以直接再發

    def test_meta_refusing_the_post_is_a_plain_failure(self, episode):
        _start(episode)
        assert _run(episode, FakeMeta(feed=REFUSED)) == 1
        assert fbp.state(episode)["status"] == fbp.FAILED

    @pytest.mark.parametrize(
        "answer",
        [
            TimeoutError("timed out"),
            {"error": {"message": "please retry", "is_transient": True}},
            {"unexpected": "no id"},
        ],
    )
    def test_no_clear_answer_after_sending_is_unsure(self, episode, answer):
        _start(episode)
        assert _run(episode, FakeMeta(feed=answer)) == 1
        assert fbp.state(episode)["status"] == fbp.UNKNOWN
        assert ed.read_marks(episode) == {}
        assert ed.fb_post(episode).action == "到粉專確認"

    def test_posted_but_link_unreadable_is_still_published(self, episode):
        _start(episode)
        assert _run(episode, FakeMeta(link=REFUSED)) == 0
        assert ed.read_mark_links(episode) == {"fb_post": "https://www.facebook.com/PAGE_1"}

    def test_leftover_staging_files_do_not_turn_success_into_failure(self, episode):
        _start(episode)
        assert _run(episode, FakeMeta(), FakeStager(cleanup_error=True)) == 0

    def test_posted_but_not_marked_never_offers_a_retry(self, episode, monkeypatch):
        _start(episode)
        monkeypatch.setattr(ed, "write_mark", lambda *a, **k: (_ for _ in ()).throw(OSError()))
        assert _run(episode, FakeMeta()) == 1
        job = fbp.state(episode)
        assert job["status"] == fbp.UNKNOWN and job["url"] == "https://www.facebook.com/p/1"

    def test_a_replaced_run_sends_nothing(self, episode):
        _start(episode)
        mine = fbp.state(episode)["attempt_id"]
        meta = FakeMeta(photo=lambda: _set(episode, attempt_id="someone-else"))
        assert _run(episode, meta, attempt=mine) == 1
        assert "PAGE/feed" not in meta.paths()

    def test_text_changed_after_the_press_is_not_sent(self, episode):
        _start(episode)
        _write(episode / "repurpose" / "fb.md", TEXT + "又改\n")
        spr.finalize(episode)
        meta = FakeMeta()
        assert _run(episode, meta) == 1 and meta.calls == []


# ── 排時間：交給 FB 排程 ──────────────────────────────────────────────────────


def _soon(hours: float = 5) -> datetime:
    return (datetime.now(UTC) + timedelta(hours=hours)).replace(second=0, microsecond=0)


class Page:
    """FB 上那一則排程貼文的假件：記下被改時間、被刪；``live`` 是到點公開了。"""

    def __init__(self, live=False, gone=False, listed="") -> None:
        self.live, self.gone, self.listed = live, gone, listed
        self.done: list[tuple] = []

    def facebook_post(self, post_id):
        if self.gone:
            raise MetaGraphRejectedError("no such post", is_transient=False)
        return {"is_published": self.live, "permalink_url": "https://www.facebook.com/p/9"}

    def reschedule_facebook_post(self, post_id, at):
        self.done.append(("move", post_id, at))

    def delete_facebook_post(self, post_id):
        self.done.append(("delete", post_id))

    def find_scheduled_facebook_post(self, *, message, scheduled_at):
        return self.listed or None


def _scheduled(episode: Path, at: datetime | None = None) -> datetime:
    at = at or _soon()
    _start(episode, at=at)
    assert _run(episode, FakeMeta()) == 0
    return at


class TestSchedule:
    def test_facebook_is_given_the_time_and_nothing_is_marked_yet(self, episode):
        at = _soon()
        _start(episode, at=at)
        meta = FakeMeta()
        assert _run(episode, meta) == 0
        photos = [d for _m, p, d in meta.calls if p == "PAGE/photos"]
        assert [d["temporary"] for d in photos] == ["true", "true"]
        feed = meta.calls[2][2]
        assert feed["published"] == "false" and feed["unpublished_content_type"] == "SCHEDULED"
        assert feed["scheduled_publish_time"] == int(at.timestamp())
        assert meta.paths()[-1] == "PAGE/feed"  # 還沒公開，沒有網址可讀
        job = fbp.state(episode)
        assert job["status"] == fbp.SCHEDULED and job["post_id"] == "PAGE_1"
        assert ed.read_marks(episode) == {}
        row = ed.fb_post(episode)
        assert row.who == ed.WAIT and row.action.endswith("發布")

    @pytest.mark.parametrize("hours", [-1, 0.1, 24 * 40])
    def test_times_facebook_would_refuse_are_said_up_front(self, episode, hours):
        with pytest.raises(fbp.NotReady, match="FB 最"):
            _start(episode, at=_soon(hours))
        assert fbp.state(episode) is None

    def test_a_scheduled_post_cannot_be_sent_again(self, episode):
        _scheduled(episode)
        with pytest.raises(fbp.NotReady, match="已經排定"):
            _start(episode)

    def test_moving_and_cancelling_change_the_one_on_facebook(self, episode):
        at, later, page = _scheduled(episode), _soon(30), Page()
        fbp.reschedule(episode, later, client=page)
        assert fbp.scheduled_at(fbp.state(episode)) == later
        assert fbp.cancel(episode, client=page) == later != at
        assert page.done == [("move", "PAGE_1", later), ("delete", "PAGE_1")]
        assert fbp.state(episode)["status"] == fbp.CANCELLED
        _start(episode)  # 取消之後可以再發

    def test_a_refused_change_leaves_the_schedule_as_it_was(self, episode):
        at, page = _scheduled(episode), Page()
        page.reschedule_facebook_post = lambda *_: (_ for _ in ()).throw(RuntimeError("no"))
        with pytest.raises(RuntimeError):
            fbp.reschedule(episode, _soon(30), client=page)
        assert fbp.scheduled_at(fbp.state(episode)) == at

    def test_cancelling_never_deletes_a_post_that_is_already_out(self, episode):
        at, page = _scheduled(episode), Page(live=True)
        with pytest.raises(fbp.NotReady, match="已經發出去"):
            fbp.cancel(episode, client=page)
        assert page.done == [] and fbp.state(episode)["status"] == fbp.DONE
        assert ed.read_marks(episode)["fb_post"] == at.isoformat().replace("+00:00", "Z")

    def test_marked_published_only_once_facebook_says_so(self, episode):
        at = _scheduled(episode)
        assert fbp.recheck(episode, client=None) == fbp.SCHEDULED  # 還沒到點：不問
        due = at + timedelta(minutes=1)
        assert fbp.recheck(episode, client=Page(), now=due) == fbp.SCHEDULED
        assert fbp.recheck(episode, client=Page(live=True), now=due) == fbp.DONE
        assert ed.read_mark_links(episode) == {"fb_post": "https://www.facebook.com/p/9"}

    @pytest.mark.parametrize(
        ("page", "after"), [(Page(gone=True), 1), (Page(), 45)], ids=["gone", "still-hidden"]
    )
    def test_he_is_told_when_facebook_did_not_put_it_out(self, episode, page, after):
        at = _scheduled(episode)
        assert fbp.recheck(episode, client=page, now=at + timedelta(minutes=after)) == fbp.UNKNOWN
        assert ed.read_marks(episode) == {}

    @pytest.mark.parametrize(
        ("listed", "status"), [("PAGE_7", fbp.SCHEDULED), ("", fbp.FAILED)], ids=["there", "not"]
    )
    def test_a_dropped_line_while_scheduling_is_settled_by_asking(self, episode, listed, status):
        _start(episode, at=_soon())
        assert _run(episode, FakeMeta(feed=TimeoutError("timed out"))) == 1
        assert fbp.state(episode)["error"] == fbp.UNSURE_SCHEDULED
        assert fbp.recheck(episode, client=Page(listed=listed)) == status

    def test_sending_again_first_removes_the_one_left_on_facebook(self, episode):
        at, page = _scheduled(episode), Page()
        fbp.recheck(episode, client=page, now=at + timedelta(minutes=45))
        _start(episode, again=True, client=page)
        assert page.done == [("delete", "PAGE_1")]


# ── 頁面 ─────────────────────────────────────────────────────────────────────


@pytest.fixture
def page(tmp_path, monkeypatch, episode):
    monkeypatch.delenv("WEB_PASSWORD", raising=False)
    monkeypatch.delenv("WEB_SECRET", raising=False)
    monkeypatch.delenv(acceptance.ENV, raising=False)
    monkeypatch.delenv(acceptance.ALLOW_ENV, raising=False)
    monkeypatch.setenv("DISABLE_ROBIN", "1")
    monkeypatch.setenv("NAKAMA_CAROUSEL_AUTORUN", "0")
    monkeypatch.setenv("VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(tmp_path / "Footages"))
    monkeypatch.setenv("NAKAMA_DOC_INDEX_DB_PATH", str(tmp_path / "doc_index.db"))

    import thousand_sunny.app as app_module
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.social_post_review as page_module

    importlib.reload(auth_module)
    importlib.reload(page_module)
    importlib.reload(app_module)
    monkeypatch.setattr(page_module, "_fetch_page", lambda: {"name": "測試粉專", "link": ""})
    spawn = FakeSpawn()
    real = fbp.start
    monkeypatch.setattr(fbp, "start", lambda *a, **k: real(*a, spawn=spawn, **k))
    return SimpleNamespace(
        client=TestClient(app_module.app, follow_redirects=False), spawn=spawn, module=page_module
    )


def _url(tail: str = "") -> str:
    return f"/bridge/social-post/{quote(EP, safe='')}{tail}"


def _form(**over) -> dict:
    return {"final_sha": spr.sha(TEXT), "images": IDS, **over}


class TestPage:
    def test_preview_shows_what_will_go_out_and_confirming_starts_it(self, page):
        html = page.client.get(_url()).text
        assert ">排定發布</button>" in html and ">現在發布</button>" in html
        seen = page.client.get(_url("/publish/preview")).json()
        assert seen["reason"] == "" and seen["page"]["name"] == "測試粉專"
        assert [i["id"] for i in seen["images"]] == IDS and seen["sha"] == spr.sha(TEXT)
        assert page.client.post(_url("/publish"), data=_form()).status_code == 303
        assert len(page.spawn.calls) == 1
        assert page.client.get(_url("/publish/state")).json()["status"] == "running"

    def test_preview_says_when_the_keyword_does_not_answer_yet(self, page, episode):
        assert page.client.get(_url("/publish/preview")).json()["dm"]["text"] == ""
        _write(episode / "repurpose" / "fb.md", TEXT + "在底下留言「第二曲線」，我把連結傳給你。\n")
        spr.finalize(episode)
        dm = page.client.get(_url("/publish/preview")).json()["dm"]
        assert not dm["on"] and "「第二曲線」的自動私訊還沒設好" in dm["text"]

    def test_page_shows_the_keyword_and_the_message_readers_get(self, page, episode):
        _write(episode / "repurpose" / "fb.md", TEXT + "在底下留言「第二曲線」，我把連結傳給你。\n")
        spr.finalize(episode)
        assert '<em class="cdm-s cdm-s--off">還沒設</em>' in page.client.get(_url()).text
        link = comment_dm.link_of("vid")
        setup = comment_dm.Setup("集", "EP1 來賓", "第二曲線", link, f"完整節目： {link}")
        comment_dm.record_on(episode, setup)
        html = page.client.get(_url()).text
        assert '<em class="cdm-s cdm-s--on">已開啟</em>' in html
        assert '<dd class="cdm-k">第二曲線</dd>' in html
        assert f'href="{link}"' in html and comment_dm.REPLY in html

    def test_picking_a_time_schedules_it_and_the_page_shows_when(self, page, episode, monkeypatch):
        r = page.client.post(_url("/publish"), data=_form(op="schedule", at=""))
        assert r.status_code == 409 and "還沒選時間" in r.text and page.spawn.calls == []
        at = _soon(30)
        data = _form(op="schedule", at=publish_time.to_input(at))
        assert page.client.post(_url("/publish"), data=data).status_code == 303
        assert _run(episode, FakeMeta()) == 0
        html = page.client.get(_url()).text
        assert publish_time.stamp(at) in html and "取消排定" in html
        assert ">現在發布</button>" not in html and "data-spr-publish>" not in html
        for tail in ("/save", "/finalize", "/mark"):
            r = page.client.post(_url(tail), data={"content": "x", "base_sha": spr.sha(TEXT)})
            assert r.headers["location"].endswith("?err=scheduled")
        assert page.client.post(_url("/images/select"), json={"selected": []}).status_code == 409

        fb = Page()
        monkeypatch.setattr(fbp, "_client", lambda: fb)
        moved = _soon(50)
        change = {"op": "set", "at": publish_time.to_input(moved)}
        assert page.client.post(_url("/publish/time"), data=change).status_code == 303
        assert page.client.post(_url("/publish/time"), data={"op": "clear"}).status_code == 303
        assert [d[0] for d in fb.done] == ["move", "delete"]
        # 取消之後時間還在格子裡，不用重選
        assert f'value="{publish_time.to_input(moved)}"' in page.client.get(_url()).text

    def test_nothing_can_change_while_it_is_going_out(self, page, episode):
        page.client.post(_url("/publish"), data=_form())
        html = page.client.get(_url()).text
        assert "data-spr-step" in html and ">現在發布</button>" not in html
        for tail, data in (
            ("/save", {"content": "x", "base_sha": spr.sha(TEXT)}),
            ("/finalize", {"base_sha": spr.sha(TEXT)}),
            ("/mark", {"done": "1"}),
        ):
            assert (
                page.client.post(_url(tail), data=data)
                .headers["location"]
                .endswith("?err=publishing")
            )
        assert spr.read_draft(episode).text == TEXT and ed.read_marks(episode) == {}

    def test_unsure_offers_look_mark_or_send_again(self, page, episode):
        page.client.post(_url("/publish"), data=_form())
        _set(episode, status=fbp.UNKNOWN, error=fbp.UNSURE)
        html = page.client.get(_url()).text
        assert "看粉專" in html and "已經發出去了" in html and "沒有，再發一次" in html
        assert page.client.post(_url("/publish"), data=_form()).status_code == 409
        assert page.client.post(_url("/publish"), data=_form(again="1")).status_code == 303
        _set(episode, status=fbp.UNKNOWN, url="https://www.facebook.com/p/1")
        assert "沒有，再發一次" not in page.client.get(_url()).text  # 已經有網址就是發出去了

    def test_stale_window_is_refused_with_the_reason(self, page):
        r = page.client.post(_url("/publish"), data=_form(final_sha="old"))
        assert r.status_code == 409 and "剛剛換過" in r.text and page.spawn.calls == []

    def test_broken_token_is_said_before_he_presses(self, page, monkeypatch):
        def broken():
            raise RuntimeError("token expired")

        monkeypatch.setattr(page.module, "_fetch_page", broken)
        page.module._page_cache.clear()
        assert "連不上粉專" in page.client.get(_url("/publish/preview")).json()["reason"]

    def test_acceptance_site_does_not_post_unless_let_through(self, page, monkeypatch):
        monkeypatch.setenv(acceptance.ENV, "1")
        assert "驗收站" in page.client.get(_url("/publish/preview")).json()["reason"]
        r = page.client.post(_url("/publish"), data=_form())
        assert r.status_code == 409 and "驗收站" in r.text and page.spawn.calls == []
        monkeypatch.setenv(acceptance.ALLOW_ENV, "fb_post")
        assert page.client.post(_url("/publish"), data=_form()).status_code == 303

    def test_login_is_required(self, page, monkeypatch):
        monkeypatch.setattr(page.module, "check_auth", lambda _cookie: False)
        assert page.client.get(_url("/publish/preview")).status_code == 401
        r = page.client.post(_url("/publish"), data=_form())
        assert r.status_code == 302 and page.spawn.calls == []
