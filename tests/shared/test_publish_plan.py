"""shared.publish_plan：發布排程上還沒有成品紀錄的內容，先記一個時間（修修 2026-12-21）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from shared.publish_plan import get_plans, set_plan, valid_piece

EP = "20261128 毛巾"


def test_set_read_update_and_clear():
    set_plan(EP, "fb-post", datetime(2026, 12, 25, 20, 0, tzinfo=timezone(timedelta(hours=8))))
    assert get_plans(EP) == {(EP, "fb-post"): datetime(2026, 12, 25, 12, 0, tzinfo=UTC)}
    set_plan(EP, "fb-post", datetime(2026, 12, 26, 12, 0, tzinfo=UTC))
    assert get_plans()[(EP, "fb-post")].day == 26
    set_plan(EP, "fb-post", None)
    assert get_plans(EP) == {}


def test_other_episodes_are_separate():
    set_plan(EP, "carousel", datetime(2026, 12, 27, 4, 0, tzinfo=UTC))
    set_plan("20261218 傑克飛", "carousel", datetime(2026, 12, 28, 4, 0, tzinfo=UTC))
    assert list(get_plans(EP)) == [(EP, "carousel")]
    assert len(get_plans()) == 2


def test_time_needs_a_timezone_and_piece_must_be_a_row_key():
    with pytest.raises(ValueError):
        set_plan(EP, "fb-post", datetime(2026, 12, 25, 20, 0))
    with pytest.raises(ValueError):
        set_plan(EP, "../x", datetime(2026, 12, 25, 20, 0, tzinfo=UTC))
    assert valid_piece("short-plan:1") and valid_piece("long:punch-L03")
    assert not valid_piece("") and not valid_piece("a/b")
