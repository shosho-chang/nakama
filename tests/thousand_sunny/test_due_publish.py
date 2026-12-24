"""到點自動發：每分鐘那一輪該做、不該做什麼。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tests.thousand_sunny import test_fb_post_publish as fb
from tests.thousand_sunny.test_carousel_review import client  # noqa: F401 — fixture
from tests.thousand_sunny.test_fb_post_publish import episode  # noqa: F401 — fixture
from tests.thousand_sunny.test_ig_cards_publish import _anchor, _soon, site  # noqa: F401 — fixture
from thousand_sunny import acceptance, due_publish
from thousand_sunny import fb_post_publish as fbp
from thousand_sunny import ig_cards_publish as igp


def test_off_unless_this_machine_is_the_one_that_publishes(monkeypatch):
    monkeypatch.delenv(due_publish.ENV, raising=False)
    assert due_publish.start_background() is None


def test_cards_go_out_once_when_their_time_comes(site):  # noqa: F811
    root = site.package.parent.parent
    site.schedule(_soon())
    assert due_publish.run_once(root)["cards"] == 0
    _anchor(site, datetime.now(UTC) - timedelta(minutes=2))
    assert due_publish.run_once(root)["cards"] == 1
    assert due_publish.run_once(root)["cards"] == 0  # 已經認領，不會再發一次
    assert len(site.spawned) == 1 and site.state == igp.RUNNING


def test_cards_missed_while_the_computer_was_off_are_left_to_him(site):  # noqa: F811
    site.schedule(_soon())
    _anchor(site, datetime.now(UTC) - timedelta(hours=3))
    assert due_publish.run_once(site.package.parent.parent)["cards"] == 0


def test_one_broken_episode_does_not_stop_the_others(site):  # noqa: F811
    root = site.package.parent.parent
    broken = root / "00000000 壞掉" / "ig-carousel" / "publish_jobs"
    broken.mkdir(parents=True)
    (broken / ("pj-" + "a" * 32 + ".json")).write_text("{", encoding="utf-8")
    site.schedule(_soon())
    _anchor(site, datetime.now(UTC) - timedelta(minutes=2))
    done = due_publish.run_once(root)
    assert done["cards"] == 1 and done["errors"] == 1


def test_a_scheduled_post_is_confirmed_after_its_time(episode):  # noqa: F811
    root, at = episode.parent, fb._scheduled(episode)
    page = fb.Page(live=True)
    assert due_publish.run_once(root, client=page)["fb_posts"] == 0  # 還沒到點，不去問
    late = at + timedelta(minutes=1)
    assert due_publish.run_once(root, now=late, client=page)["fb_posts"] == 1
    assert fbp.state(episode)["status"] == fbp.DONE


@pytest.mark.parametrize(("allow", "sent"), [("", 0), ("carousel_post", 1)])
def test_acceptance_site_only_does_what_was_let_through(site, monkeypatch, allow, sent):  # noqa: F811
    site.schedule(_soon())
    _anchor(site, datetime.now(UTC) - timedelta(minutes=2))
    monkeypatch.setenv(acceptance.ENV, "1")
    monkeypatch.setenv(acceptance.ALLOW_ENV, allow)
    assert due_publish.run_once(site.package.parent.parent)["cards"] == sent


def test_acceptance_site_never_touches_reels(monkeypatch):
    from scripts import publish_due

    monkeypatch.setenv(acceptance.ENV, "1")
    monkeypatch.setattr(
        publish_due, "run_cycle", lambda **_k: pytest.fail("Reels 的狀態在資料庫副本裡")
    )
    due_publish._reels(datetime.now(UTC))
