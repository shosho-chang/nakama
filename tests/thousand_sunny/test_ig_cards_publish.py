"""IG 圖卡發布頁：排時間、現在發、改時間、取消、發了沒不確定時怎麼收尾。

假的 Meta、假的背景程式；一則都不會真的送出去。
"""

from __future__ import annotations

import os
import re
from argparse import Namespace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.usopp.meta_graph import MetaGraphClient, MetaGraphConfig
from scripts import publish_dispatch
from scripts.podcast_carousel_publish_job import (
    carousel_campaign_anchor_token,
    list_publish_jobs,
    publish_job_path,
    set_publish_job_campaign_anchor,
)
from shared.publish_plan import get_plans, set_plan
from tests.thousand_sunny.test_carousel_review import (
    EPISODE,
    _advance_manifest_revision,
    _make_manifest_manual_only,
    _manifest_sha,
    client,  # noqa: F401 — fixture
)
from thousand_sunny import acceptance, publish_time
from thousand_sunny import episode_deliverables as ed
from thousand_sunny import ig_cards_publish as igp

BASE = f"/bridge/ig-cards/{EPISODE}"
META = (
    "META_GRAPH_API_VERSION",
    "META_PAGE_ID",
    "META_IG_USER_ID",
    "META_PAGE_ACCESS_TOKEN",
    "META_MEDIA_R2_ACCOUNT_ID",
    "META_MEDIA_R2_ACCESS_KEY_ID",
    "META_MEDIA_R2_SECRET_ACCESS_KEY",
    "META_MEDIA_R2_BUCKET",
)


def _soon(hours: float = 5) -> datetime:
    return (datetime.now(UTC) + timedelta(hours=hours)).replace(second=0, microsecond=0)


class Site:
    """核准好的一組圖卡，加上記下「背景程式被叫起來幾次」的假 spawn。"""

    def __init__(self, app, root: Path) -> None:
        self.app, self.package = app, root / EPISODE / "ig-carousel"
        self.sha = _manifest_sha(app)
        self.spawned: list[list[str]] = []
        app.post(f"{BASE}/approve", data={"manifest_sha256": self.sha})

    def spawn(self, command, _log):
        self.spawned.append(command)

    def form(self, **over) -> dict:
        data = {"manifest_sha256": self.sha, "caption": "第一行\r\n\r\n第二行", "op": "now"}
        return {**data, "platforms": ["instagram"], **over}

    def send(self, **over):
        return self.app.post(f"{BASE}/publish", data=self.form(**over))

    def schedule(self, at: datetime, **over):
        return self.send(op="schedule", at=publish_time.to_input(at), **over)

    def time(self, **data):
        return self.app.post(f"{BASE}/publish/time", data=data)

    @property
    def html(self) -> str:
        return self.app.get(f"{BASE}/publish").text

    @property
    def job(self):
        return [j for j in list_publish_jobs(self.package) if j.status != "superseded"][-1]

    @property
    def state(self) -> str:
        return self.app.get(f"{BASE}/publish/state").json()["state"]


@pytest.fixture
def site(client, monkeypatch) -> Site:  # noqa: F811
    for name in META:
        monkeypatch.setenv(name, "configured-for-test")
    monkeypatch.delenv(acceptance.ENV, raising=False)
    made = Site(*client)
    monkeypatch.setattr(igp, "_spawn", made.spawn)
    return made


# ── 頁面 ─────────────────────────────────────────────────────────────────────


def test_page_needs_the_current_version_to_be_approved(client):  # noqa: F811
    app, _ = client
    assert app.get(f"{BASE}/publish").status_code == 403


def test_page_has_a_time_and_two_buttons_and_no_commands(site):
    (site.package / "caption.txt").write_text(
        "先寫好的文案。\n\n在底下留言「第二曲線」，我把連結傳給你。\n", encoding="utf-8"
    )
    html = site.html
    assert ">排定發布</button>" in html and ">現在發布</button>" in html
    assert ">先寫好的文案。\n\n在底下留言" in html and "自動私訊" in html
    for word in ("認領", "claim", "Codex", "Stage", "YouTube Community"):
        assert word not in html


def test_both_card_pages_show_the_auto_message(site):
    post = site.package.parent / "repurpose" / "fb.md"
    post.parent.mkdir(exist_ok=True)
    post.write_text("在底下留言「第二曲線」，我把連結傳給你。\n", encoding="utf-8")
    for html in (site.html, site.app.get(BASE).text):
        assert '<em class="cdm-s cdm-s--off">還沒設</em>' in html
        assert '<dd class="cdm-k">第二曲線</dd>' in html


def test_his_edited_caption_survives_a_new_version_of_the_cards(site):
    (site.package / "caption.txt").write_text("草稿", encoding="utf-8")
    os.utime(site.package / "caption.txt", (1_000, 1_000))
    assert (
        site.send(op="schedule", at="2099-01-01T10:00", caption="他改過的文案").status_code == 303
    )
    sha = _advance_manifest_revision(site.package.parent.parent)  # 圖卡又改了一版，還沒有發布工作
    site.app.post(f"{BASE}/approve", data={"manifest_sha256": sha})
    assert ">他改過的文案</textarea>" in site.html


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"platforms": []}, "還沒選要發到哪裡"),
        ({"caption": "  "}, "文案是空的"),
        ({"caption": "字" * 2201}, "最多 2,200 字"),
        ({"op": "schedule", "at": ""}, "還沒選時間"),
        ({"op": "schedule", "at": "2020-01-01T10:00"}, "已經過了"),
        ({"manifest_sha256": "0" * 64}, "新的一版"),
    ],
)
def test_what_cannot_go_out_is_said_and_his_text_stays(site, over, why):
    r = site.send(**over)
    assert r.status_code == 409 and why in r.text and site.spawned == []
    assert site.form(**over)["caption"].replace("\r\n", "\n").strip() in r.text
    assert list_publish_jobs(site.package) == []


def test_only_instagram_has_the_short_limit(site):
    assert site.send(caption="字" * 2200).status_code == 303
    assert site.job.caption == "字" * 2200


def test_a_set_meta_does_not_take_is_said_instead_of_offered(client, monkeypatch):  # noqa: F811
    app, root = client
    sha = _make_manifest_manual_only(root)
    app.post(f"{BASE}/approve", data={"manifest_sha256": sha})
    html = app.get(f"{BASE}/publish").text
    assert "Meta 不收" in html and ">現在發布</button>" not in html


def test_missing_settings_are_named(site, monkeypatch):
    monkeypatch.delenv("META_PAGE_ACCESS_TOKEN")
    assert "META_PAGE_ACCESS_TOKEN" in site.html and ">現在發布</button>" not in site.html
    assert site.send().status_code == 409 and site.spawned == []


def test_acceptance_site_does_not_send_unless_let_through(site, monkeypatch):
    monkeypatch.setenv(acceptance.ENV, "1")
    assert "驗收站" in site.app.get(f"{BASE}/publish/accounts").json()["reason"]
    assert site.send().status_code == 409 and site.spawned == []
    monkeypatch.setenv(acceptance.ALLOW_ENV, "carousel_post")
    assert site.send().status_code == 303 and len(site.spawned) == 1


def test_facebook_is_not_ticked_when_the_post_already_went_out(site):
    ed.write_mark(site.package.parent, "fb_post", True)
    html = site.html
    assert "這一集的 FB 貼文" in html and "已經發過" in html
    box = html.split('value="facebook_page"', 1)[1].split(">", 1)[0]
    assert "checked" not in box


# ── 排定 ─────────────────────────────────────────────────────────────────────


def test_scheduling_keeps_the_time_and_sends_nothing_yet(site):
    at = _soon()
    set_plan(EPISODE, "carousel", at)
    assert f'value="{publish_time.to_input(at)}"' in site.html  # 排程頁排過的時間先帶進來
    assert site.schedule(at).status_code == 303
    assert site.spawned == [] and site.state == igp.SCHEDULED
    assert site.job.campaign_anchor_at == at and site.job.caption == "第一行\n\n第二行"
    assert get_plans(EPISODE) == {}
    html = site.html
    assert publish_time.stamp(at) in html and "取消排定" in html and "readonly" in html
    assert publish_time.stamp(at) in site.app.get(BASE).text  # 審核頁也看得到
    assert site.send().status_code == 409  # 已經排定，不能再送一份


def test_changing_and_cancelling_the_time(site):
    site.schedule(_soon())
    later = _soon(30)
    assert site.time(op="set", at=publish_time.to_input(later)).status_code == 303
    assert site.job.campaign_anchor_at == later
    assert site.time(op="set", at="2020-01-01T10:00").status_code == 409
    assert site.time(op="clear").status_code == 303
    assert site.state == igp.NEW and site.job.campaign_anchor_at is None
    # 文案跟時間都還在格子裡
    assert ">第一行\n\n第二行</textarea>" in site.html
    assert f'value="{publish_time.to_input(later)}"' in site.html


def test_new_text_replaces_the_one_that_was_waiting(site):
    site.schedule(_soon())
    site.time(op="clear")
    site.schedule(_soon(7), caption="改過的文案")
    jobs = list_publish_jobs(site.package)
    assert [j.status for j in jobs] == ["superseded", "queued"]
    assert site.job.caption == "改過的文案"


def test_reopening_the_cards_drops_the_schedule_but_keeps_the_time(site):
    at = _soon()
    site.schedule(at)
    feedback = {"manifest_sha256": site.sha, "feedback_cover": "換封面"}
    assert site.app.post(f"{BASE}/feedback", data=feedback).status_code == 201
    assert list_publish_jobs(site.package)[-1].status == "superseded"
    assert get_plans(EPISODE)[(EPISODE, "carousel")] == at


def test_saving_a_draft_review_also_drops_it(site):
    site.schedule(_soon())
    assert site.app.post(f"{BASE}/decide", data={"manifest_sha256": site.sha}).status_code == 303
    assert list_publish_jobs(site.package)[-1].status == "superseded"


def _anchor(site: Site, at: datetime) -> None:
    job = site.job
    set_publish_job_campaign_anchor(
        publish_job_path(site.package, job.job_id),
        campaign_anchor_at=at,
        expected_anchor_token=carousel_campaign_anchor_token(job.campaign_anchor_at),
    )


def test_due_jobs_go_out_but_not_ones_missed_by_over_an_hour(site):
    site.schedule(_soon())
    now = datetime.now(UTC)
    assert igp.due([site.job], now) == []
    _anchor(site, now - timedelta(minutes=20))
    assert igp.due([site.job], now) == [site.job] and site.state == igp.RUNNING
    _anchor(site, now - timedelta(minutes=80))
    assert igp.due([site.job], now) == [] and site.state == igp.NEW
    assert "沒有發出去" in site.html and ">現在發布</button>" in site.html


# ── 送出：真的跑 dispatcher，Meta 是假的 ─────────────────────────────────────


class FakeMeta:
    def __init__(self, **answers) -> None:
        self.answers, self.paths = answers, []

    def request(self, method, path, *, params=None, data=None):
        data = dict(data or {})
        tail = "parent" if data.get("media_type") == "CAROUSEL" else path.rsplit("/", 1)[-1]
        self.paths.append(tail)
        default = {"id": f"{tail}-{len(self.paths)}"}
        if method == "GET":
            tail, default = "get", {"status_code": "FINISHED", "permalink": "https://ig.test/p/1"}
        answer = self.answers.get(tail, default)
        if isinstance(answer, list):
            answer = answer.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


REFUSED = {"error": {"message": "(#10) no permission", "is_transient": False}}


@pytest.fixture
def meta(site, monkeypatch):
    """回一個「把剛剛那次背景程式跑完」的函式。"""

    def run(cleanup_fails: bool = False, **answers) -> FakeMeta:
        fake = FakeMeta(**answers)
        config = MetaGraphConfig("v26.0", "PAGE", "IG", "secret")
        monkeypatch.setattr(
            publish_dispatch, "build_meta_client", lambda: MetaGraphClient(config, fake)
        )

        def cleanup(_keys):
            if cleanup_fails:
                raise RuntimeError("r2 down")

        stager = SimpleNamespace(
            stage_images_as_jpeg=lambda paths: [
                SimpleNamespace(key=str(i), url=f"https://r2/{i}") for i, _ in enumerate(paths)
            ],
            cleanup=cleanup,
        )
        monkeypatch.setattr(publish_dispatch, "MediaStager", lambda _config: stager)
        monkeypatch.setattr(
            publish_dispatch, "MediaStagingConfig", SimpleNamespace(from_env=lambda: None)
        )
        args = publish_dispatch.build_parser().parse_args(site.spawned[-1][2:])
        assert isinstance(args, Namespace)
        fake.code = publish_dispatch.dispatch_carousel(args)
        return fake

    return run


def test_send_button_works_without_a_chosen_time(site):
    """時間欄是 required；「現在發布」時它是空的，瀏覽器會默默擋下，按了沒反應。"""
    ok = re.search(r"<button[^>]*data-cp-ok[^>]*>", site.html).group()
    assert "formnovalidate" in ok


def test_sending_now_publishes_and_shows_the_link(site, meta):
    assert site.send().status_code == 303 and site.state == igp.RUNNING
    assert site.send().status_code == 409  # 按兩次不會變兩則
    fake = meta()
    assert fake.code == 0 and fake.paths.count("media_publish") == 1
    assert site.state == igp.DONE and "https://ig.test/p/1" in site.html


def test_once_instagram_took_it_later_trouble_is_not_a_failure(site, meta):
    site.send()
    meta(cleanup_fails=True, get=[{"status_code": "FINISHED"}, REFUSED])  # 網址讀不到、暫存清不掉
    assert site.state == igp.DONE and site.job.results[0].receipt_id


@pytest.mark.parametrize("answers", [{"media": REFUSED}, {"media_publish": REFUSED}])
def test_a_plain_refusal_says_why_and_can_be_sent_again(site, meta, answers):
    site.send()
    assert meta(**answers).code == 1
    assert site.state == igp.FAILED
    html = site.html
    assert "Instagram 沒有收：(#10) no permission" in html and ">再發一次</button>" in html
    assert site.send().status_code == 303
    meta()
    assert site.state == igp.DONE


def test_a_dropped_line_at_the_last_step_is_never_resent_by_itself(site, meta):
    site.send()
    assert meta(media_publish=TimeoutError("timed out")).code == 1
    assert site.state == igp.UNSURE
    html = site.html
    assert "不確定 Instagram 有沒有發出去" in html and ">現在發布</button>" not in html
    assert site.send().status_code == 409 and len(site.spawned) == 1
    feedback = {"manifest_sha256": site.sha, "feedback_cover": "換封面"}
    assert site.app.post(f"{BASE}/feedback", data=feedback).status_code == 409


def test_he_looks_and_says_whether_it_went_out(site, meta):
    site.send()
    meta(media_publish=TimeoutError("timed out"))
    assert site.time(op="posted", platform="instagram", url="nope").status_code == 409
    sent = {"op": "posted", "platform": "instagram", "url": "https://ig.test/p/7"}
    assert site.time(**sent).status_code == 303
    assert site.state == igp.DONE and "https://ig.test/p/7" in site.html


def test_he_says_it_did_not_go_out_then_sends_again(site, meta):
    site.send()
    meta(media_publish=TimeoutError("timed out"))
    assert site.time(op="lost", platform="instagram").status_code == 303
    assert site.state == igp.FAILED
    assert site.send().status_code == 303 and len(site.spawned) == 2


def test_each_platform_is_settled_on_its_own(site, meta):
    site.send(platforms=["instagram", "facebook_page"])
    meta(media_publish=TimeoutError("x"), feed=TimeoutError("x"))
    assert igp.view([site.job]).unsure == ("facebook_page", "instagram")
    site.time(op="posted", platform="facebook_page", url="https://fb.test/1")
    assert site.state == igp.UNSURE
    site.time(op="lost", platform="instagram")
    assert site.state == igp.FAILED
    html = site.html  # FB 發過了，再發一次只勾 IG
    assert "https://fb.test/1" in html
    assert " checked" in html.split('value="instagram"', 1)[1].split(">", 1)[0]
    assert " checked" not in html.split('value="facebook_page"', 1)[1].split(">", 1)[0]


def test_posting_twice_needs_his_second_yes(site, meta):
    site.send()
    meta()
    again = site.app.get(f"{BASE}/publish?again=1").text
    assert ">現在發布</button>" in again and "data-published" in again
    assert site.send(caption="第二次").status_code == 409
    assert site.send(caption="第二次", confirm_republish="true").status_code == 303


def test_a_corrected_version_still_knows_it_went_out_before(site, meta):
    site.send()
    meta()
    _advance_manifest_revision(site.package.parent.parent)
    site.sha = _manifest_sha(site.app)
    site.app.post(f"{BASE}/approve", data={"manifest_sha256": site.sha})
    assert site.state == igp.NEW and "data-published" in site.html
    assert site.send().status_code == 409


# ── 中斷 ─────────────────────────────────────────────────────────────────────


def _hours_later(monkeypatch, hours: float = 2) -> None:
    real = datetime

    class Later(real):
        @classmethod
        def now(cls, tz=None):
            return real.now(tz) + timedelta(hours=hours)

    monkeypatch.setattr(igp, "datetime", Later)


def test_a_run_that_died_before_sending_can_be_sent_again(site, monkeypatch):
    site.send()  # 認領了，背景程式還沒動就被關掉
    _hours_later(monkeypatch)
    assert igp.view([site.job]).state == igp.FAILED
    assert "中斷" in site.html


def test_a_run_that_died_while_sending_is_unsure(site, monkeypatch):
    from scripts.podcast_carousel_publish_job import start_publish_target

    site.send()
    path = publish_job_path(site.package, site.job.job_id)
    start_publish_target(path, claim_token=site.job.claim.claim_token, platform="instagram")
    assert site.state == igp.RUNNING
    _hours_later(monkeypatch)
    assert igp.view([site.job]).state == igp.UNSURE


def test_nothing_is_claimed_when_the_background_program_cannot_start(site, monkeypatch):
    def broken(*_a):
        raise OSError("no python")

    monkeypatch.setattr(igp, "_spawn", broken)
    r = site.send()
    assert r.status_code == 409 and "背景程式開不起來" in r.text
    assert site.state == igp.FAILED


def test_login_is_required(site, monkeypatch):
    import thousand_sunny.routers.carousel_review as module

    monkeypatch.setattr(module, "check_auth", lambda _cookie: False)
    assert site.app.get(f"{BASE}/publish").status_code == 302
    assert site.send().status_code == 302 and site.spawned == []
    assert site.time(op="clear").status_code == 302
    assert site.app.get(f"{BASE}/publish/state").status_code == 401
