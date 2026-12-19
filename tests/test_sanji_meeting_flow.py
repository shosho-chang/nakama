"""gateway/handlers/sanji_meeting.py — Sanji 開內部會議流程測試（全部 mock）。"""

from __future__ import annotations

import json
import sys
import types
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from gateway.handlers import sanji_event, sanji_meeting
from gateway.handlers.sanji import SanjiHandler
from shared.fleet_events import FleetEventsError
from tests import sanji_fake_calendar

TZ = sanji_event.TZ
FIXED_NOW = datetime(2026, 11, 16, 9, 0, tzinfo=TZ)  # 星期一
ZOOM_URL = "https://zoom.us/j/222?pwd=y"

SHOSHO, XS, MING, OUTSIDER = "USHO", "UXS", "UMING", "UOUT"
ROSTER = (
    f"修修/Shosho|shosho@example.com|{SHOSHO};"
    f"曉宣/小宣|xs@example.com|{XS};"
    f"小明|m@example.com|{MING}"
)
REMIND_AT = int(datetime(2026, 11, 17, 9, 45, tzinfo=TZ).timestamp())


def _llm(**over) -> str:
    data = {
        "title": "內部週會",
        "start": "2026-11-17T10:00:00+08:00",
        "end": None,
        "duration_min": 60,
        "attendees": ["修修"],
        "missing": [],
    }
    data.update(over)
    return json.dumps(data, ensure_ascii=False)


@pytest.fixture
def ext(monkeypatch):
    calls: list[tuple[str, dict]] = []
    fail: dict[str, Exception] = {}

    def fake_run(command, payload):
        calls.append((command, payload))
        if command in fail:
            raise fail[command]
        return {"ok": True, "id": 222, "join_url": ZOOM_URL}

    client = MagicMock()
    client.conversations_open.side_effect = lambda users: {"channel": {"id": f"D-{users}"}}
    client.chat_scheduleMessage.side_effect = lambda channel, post_at, text: {
        "ok": True,
        "scheduled_message_id": f"Q-{channel}",
    }
    slack_sdk = types.ModuleType("slack_sdk")
    slack_sdk.WebClient = MagicMock(return_value=client)

    monkeypatch.setattr(sanji_meeting.fleet_events, "run", fake_run)
    monkeypatch.setattr(sanji_event, "_now", lambda: FIXED_NOW)
    monkeypatch.setitem(sys.modules, "slack_sdk", slack_sdk)
    monkeypatch.setenv("SANJI_SLACK_BOT_TOKEN", "xoxb-sanji")
    monkeypatch.setenv("SANJI_TEAM_ROSTER", ROSTER)
    monkeypatch.delenv("SANJI_MEETING_ATTENDEES", raising=False)
    monkeypatch.setenv("SLACK_USER_ID_SHOSHO", SHOSHO)
    gcal = sanji_fake_calendar.install(monkeypatch)

    tasks: list[dict] = []

    def fake_write_task(title, start, end, event, zoom_url):
        if "task" in fail:
            raise fail["task"]
        tasks.append(
            {"title": title, "start": start, "end": end, "event": event, "zoom_url": zoom_url}
        )
        return f"TaskNotes/Tasks/{title}.md"

    monkeypatch.setattr(sanji_meeting, "_write_task", fake_write_task)  # 不碰真的 vault
    return types.SimpleNamespace(
        calls=calls, fail=fail, slack=slack_sdk, client=client, gcal=gcal, tasks=tasks
    )


def _start(replies, text="@Sanji 開內部會議 明天早上 10 點 內部週會 1 小時", user=XS):
    with patch.object(sanji_event, "ask", side_effect=list(replies)):
        return SanjiHandler().handle("general", text, user)


def _cont(state, text, replies=(), user=XS):
    with patch.object(sanji_event, "ask", side_effect=list(replies)) as m:
        return SanjiHandler().continue_flow("internal_meeting", state, text, user), m


def _scheduled(client) -> dict[str, dict]:
    """排程私訊：IM channel → kwargs。"""
    return {c.kwargs["channel"]: c.kwargs for c in client.chat_scheduleMessage.call_args_list}


@pytest.mark.parametrize("text", ["開內部會議", "幫我開個會", "約會議討論", "排個會"])
def test_trigger(text):
    assert sanji_meeting.is_meeting_request(text)


@pytest.mark.parametrize("text", ["今天好累", "會議好多", "幫我建活動"])
def test_non_trigger(text):
    assert not sanji_meeting.is_meeting_request(text)


# 2026-12-06：這兩句是修修實際打的，以前都掉進沒有工具的聊天模式
@pytest.mark.parametrize(
    "text",
    [
        "安排明天星期一下午 2 點的週會",
        "安排開會：12/7（一）14:00，與會者 曉宣、修修",
        "幫我排週三下午的例會",
        "約曉宣明天開會",
        "明天兩點的週會幫我排一下",
        "12/7 14:00 開會，與會者 曉宣、修修",
        "開週會",
        "開個例會",
        "幫我安排一個會議",
        "預約下週一的會議",
    ],
)
def test_trigger_everyday_phrasing(text):
    assert sanji_meeting.is_meeting_request(text)
    assert not sanji_meeting.has_trigger_keyword(text)  # 一般說法不跳過 freedom-fleet


@pytest.mark.parametrize(
    "text",
    [
        "今天開完會議好累",
        "這週排滿了會議",
        "排好會議了嗎",
        "安排了一個會議",
        "週會紀錄可以核准了",
        "安排一下週會的逐字稿",
        "大約十個會議",
        "週會的與會者有哪些？",
        "我覺得週會應該安排得更有效率",
        "我明天開會，晚點回你",
        "跟女友約會",
    ],
)
def test_non_trigger_everyday_phrasing(text):
    assert not sanji_meeting.is_meeting_request(text)


def test_everyday_phrasing_starts_meeting_flow_not_chat():
    """「安排明天…的週會」要進開會流程（出確認卡），不是聊天。"""
    with (
        patch.object(sanji_meeting, "start_flow", return_value="MEETING") as mt_start,
        patch("gateway.handlers.sanji.ask") as m_ask,
    ):
        out = SanjiHandler().handle("general", "安排明天星期一下午 2 點的週會", "U1")
    assert out == "MEETING"
    mt_start.assert_called_once()
    m_ask.assert_not_called()


def test_event_keyword_wins_over_meeting():
    """「建活動」走社群活動流程，不被開會關鍵字搶走。"""
    with (
        patch.object(sanji_event, "start_flow", return_value="EVENT") as ev_start,
        patch.object(sanji_meeting, "start_flow") as mt_start,
    ):
        SanjiHandler().handle("general", "開個會討論，順便建活動", "U1")
    ev_start.assert_called_once()
    mt_start.assert_not_called()


# ── 團隊名冊 ─────────────────────────────────────────────────────────────


def test_roster_parses_aliases_and_skips_bad_entries(monkeypatch):
    monkeypatch.setenv(
        "SANJI_TEAM_ROSTER",
        "修修/Shosho/修|s@example.com|USHO; 壞的|no-email|U9 ;; 小明|m@x.com|UMING; 沒ID|a@b.c|",
    )
    got = sanji_meeting.roster()
    assert [a["name"] for a in got] == ["修修", "小明"]
    assert got[0] == {
        "name": "修修",
        "aliases": ["Shosho", "修"],
        "email": "s@example.com",
        "slack": "USHO",
    }
    assert got[1]["aliases"] == []


def test_roster_falls_back_to_legacy_attendees_env(monkeypatch):
    monkeypatch.delenv("SANJI_TEAM_ROSTER", raising=False)
    monkeypatch.setenv("SANJI_MEETING_ATTENDEES", "曉宣|xs@example.com|UXS")
    assert sanji_meeting.roster() == [
        {"name": "曉宣", "aliases": [], "email": "xs@example.com", "slack": "UXS"}
    ]


def test_roster_prefers_new_env_over_legacy(monkeypatch):
    monkeypatch.setenv("SANJI_TEAM_ROSTER", "小明|m@x.com|UMING")
    monkeypatch.setenv("SANJI_MEETING_ATTENDEES", "曉宣|xs@example.com|UXS")
    assert [a["name"] for a in sanji_meeting.roster()] == ["小明"]


def test_resolve_people_by_name_alias_and_slack_tag(monkeypatch):
    monkeypatch.setenv("SANJI_TEAM_ROSTER", ROSTER)
    people, unknown = sanji_meeting.resolve_people(["Shosho", "小宣", f"<@{MING}>", "阿貓"], XS)
    assert [p["slack"] for p in people] == [XS, SHOSHO, MING]  # 發起人排第一、依 Slack ID 去重
    assert people[0]["creator"] and not people[1]["creator"]
    assert unknown == ["阿貓"]


# ── 確認卡與追問 ─────────────────────────────────────────────────────────


def test_card_then_confirm_creates_zoom_calendar_and_dm_reminders(ext):
    resp = _start([_llm(attendees=["修修"])])
    assert resp.continuation.flow_name == "internal_meeting"
    assert resp.continuation.state["creator"] == XS
    assert "主題：內部週會" in resp.text
    assert "2026/11/17（二） 10:00–11:00" in resp.text
    assert "不會發到社群" in resp.text
    assert "與會者：曉宣（發起人）、修修" in resp.text
    assert "提醒：開會前 15 分鐘（09:45）私訊每位與會者" in resp.text
    assert "<#" not in resp.text  # 不再發頻道
    assert ext.calls == []  # 確認前什麼都不做

    resp2, _ = _cont(resp.continuation.state, "確認")
    assert ext.calls == [
        (
            "zoom",
            {
                "title": "內部週會",
                "start": "2026-11-17T10:00:00+08:00",
                "duration_min": 60,
                "creator": XS,
                "attendees": [XS, SHOSHO],
            },
        )
    ]
    ext.slack.WebClient.assert_called_once_with(token="xoxb-sanji")
    assert [c.kwargs["users"] for c in ext.client.conversations_open.call_args_list] == [
        XS,
        SHOSHO,
    ]
    sched = _scheduled(ext.client)
    assert set(sched) == {f"D-{XS}", f"D-{SHOSHO}"}  # 每人一則私訊，沒有頻道
    for kw in sched.values():
        assert kw["post_at"] == REMIND_AT
        assert "內部週會" in kw["text"] and ZOOM_URL in kw["text"]
    assert resp2.continuation is None
    assert ZOOM_URL in resp2.text
    assert "提醒：09:45 會私訊 曉宣、修修。" in resp2.text


def test_no_attendees_asks(ext):
    resp = _start([_llm(attendees=[])])
    assert "還缺" in resp.text and "與會者（直接打名字" in resp.text
    resp2, _ = _cont(resp.continuation.state, "確認")
    assert ext.calls == [] and resp2.continuation is not None
    assert "與會者（直接打名字" in resp2.text


def test_self_reference_alone_counts_as_no_attendees(ext):
    """「我」不是名字：發起人本來就會加進去，但使用者沒講其他與會者還是要問。"""
    resp = _start([_llm(attendees=["我"])])
    assert "與會者（直接打名字" in resp.text


def test_unknown_name_asks_with_roster(ext):
    resp = _start([_llm(attendees=["修修", "阿貓"])])
    assert "這幾位我在團隊名冊上找不到：阿貓" in resp.text
    assert "名冊上有：修修（Shosho）、曉宣（小宣）、小明" in resp.text
    resp2, _ = _cont(resp.continuation.state, "確認")
    assert ext.calls == [] and "阿貓" in resp2.text


def test_unknown_name_fixed_by_revision(ext):
    resp = _start([_llm(attendees=["阿貓"])])
    resp2, m = _cont(resp.continuation.state, "是小明", [_llm(attendees=["小明"])])
    assert "與會者：曉宣（發起人）、小明" in resp2.text
    assert '"attendees": [\n    "阿貓"\n  ]' in m.call_args.kwargs["prompt"]  # 修改時帶目前名單


def test_add_and_remove_attendee_by_revision(ext):
    resp = _start([_llm(attendees=["修修"])])
    resp2, _ = _cont(resp.continuation.state, "加上小明", [_llm(attendees=["修修", "小明"])])
    assert "與會者：曉宣（發起人）、修修、小明" in resp2.text
    resp3, _ = _cont(resp2.continuation.state, "拿掉修修", [_llm(attendees=["小明"])])
    assert "與會者：曉宣（發起人）、小明" in resp3.text
    assert "修修沒有參加，不建 Obsidian Task" in resp3.text


def test_creator_added_even_if_not_named(ext):
    resp = _start([_llm(attendees=["小明"])], user=SHOSHO)
    assert "與會者：修修（發起人）、小明" in resp.text
    _cont(resp.continuation.state, "確認", user=SHOSHO)
    assert ext.calls[0][1]["creator"] == SHOSHO
    assert ext.calls[0][1]["attendees"] == [SHOSHO, MING]
    assert ext.gcal.created[0]["attendees"] == ["shosho@example.com", "m@example.com"]


def test_creator_outside_roster_still_recorded_without_email(ext):
    resp = _start([_llm(attendees=["曉宣"])], user=OUTSIDER)
    assert f"與會者：<@{OUTSIDER}>（發起人）、曉宣" in resp.text
    assert f"<@{OUTSIDER}> 不在團隊名冊上，收不到邀請" in resp.text
    resp2, _ = _cont(resp.continuation.state, "確認", user=OUTSIDER)
    assert ext.calls[0][1]["creator"] == OUTSIDER
    assert ext.calls[0][1]["attendees"] == [OUTSIDER, XS]
    assert ext.gcal.created[0]["attendees"] == ["xs@example.com"]  # 沒 email 的不寄
    assert set(_scheduled(ext.client)) == {f"D-{OUTSIDER}", f"D-{XS}"}  # 但私訊提醒照發
    assert resp2.continuation is None


def test_too_close_skips_reminder(ext):
    resp = _start([_llm(start="2026-11-16T09:10:00+08:00")])
    assert "不另外排提醒" in resp.text
    resp2, _ = _cont(resp.continuation.state, "確認")
    ext.client.chat_scheduleMessage.assert_not_called()
    ext.client.conversations_open.assert_not_called()
    assert "沒有另外排提醒" in resp2.text and resp2.continuation is None


def test_default_duration_shown(ext):
    resp = _start([_llm(duration_min=None)])
    assert "先抓 60 分鐘" in resp.text


def test_missing_start_asks(ext):
    resp = _start([_llm(start=None, missing=["start"])])
    assert "開會時間" in resp.text
    resp2, _ = _cont(resp.continuation.state, "確認")
    assert ext.calls == [] and resp2.continuation is not None


def test_one_dm_failure_keeps_flow_and_retry_only_fills_failed(ext):
    def flaky(channel, post_at, text):
        if channel == f"D-{SHOSHO}":
            raise RuntimeError("user_not_found")
        return {"ok": True, "scheduled_message_id": f"Q-{channel}"}

    ext.client.chat_scheduleMessage.side_effect = flaky
    resp = _start([_llm()])
    resp2, _ = _cont(resp.continuation.state, "確認")
    assert "排私訊提醒" in resp2.text and "修修（user_not_found）" in resp2.text
    assert ZOOM_URL in resp2.text and resp2.continuation is not None
    assert resp2.continuation.state["progress"]["reminders"] == {XS: f"Q-D-{XS}"}
    assert len(ext.gcal.created) == 1  # 提醒排在最後，行事曆不被擋

    ext.client.chat_scheduleMessage.side_effect = None
    ext.client.chat_scheduleMessage.return_value = {"ok": True, "scheduled_message_id": "Q2"}
    ext.client.chat_scheduleMessage.reset_mock()
    resp3, _ = _cont(resp2.continuation.state, "確認")
    assert len(ext.calls) == 1  # 沒有重開 Zoom
    assert len(ext.gcal.created) == 1  # 沒有重寫行事曆
    assert [c.kwargs["channel"] for c in ext.client.chat_scheduleMessage.call_args_list] == [
        f"D-{SHOSHO}"
    ]  # 只補沒排成的
    assert resp3.continuation is None
    assert "提醒：09:45 會私訊 曉宣、修修。" in resp3.text


def test_missing_token_keeps_flow(ext, monkeypatch):
    monkeypatch.delenv("SANJI_SLACK_BOT_TOKEN")
    resp = _start([_llm()])
    resp2, _ = _cont(resp.continuation.state, "確認")
    assert "SANJI_SLACK_BOT_TOKEN" in resp2.text and resp2.continuation is not None


def test_zoom_maybe_done_warns(ext):
    ext.fail["zoom"] = FleetEventsError("逾時", maybe_done=True)
    resp = _start([_llm()])
    resp2, _ = _cont(resp.continuation.state, "確認")
    assert "避免重複" in resp2.text and resp2.continuation is not None


def test_revision_and_cancel(ext):
    resp = _start([_llm()])
    resp2, m = _cont(
        resp.continuation.state, "改成 11 點", [_llm(start="2026-11-17T11:00:00+08:00")]
    )
    assert "11:00–12:00" in resp2.text
    assert "改成 11 點" in m.call_args.kwargs["prompt"]
    resp3, _ = _cont(resp2.continuation.state, "取消")
    assert resp3.continuation is None and ext.calls == []


def test_meeting_written_to_calendar(ext):
    resp = _start([_llm(attendees=["修修", "小明"])])
    assert "行事曆：修修這個時段沒有其他行程" in resp.text
    assert "邀請：確認後從修修的 Google 行事曆寄邀請給 曉宣、修修、小明" in resp.text
    resp2, _ = _cont(resp.continuation.state, "確認")
    created = ext.gcal.created[0]
    assert created["title"] == "內部週會"
    assert created["idempotency_key"] == "sanji-meeting-222@2026-11-17"
    assert ZOOM_URL in created["description"]
    assert created["attendees"] == ["xs@example.com", "shosho@example.com", "m@example.com"]
    assert "寄邀請給 曉宣、修修、小明" in resp2.text


def test_meeting_conflict_blocks_then_force(ext):
    ext.gcal.conflicts = [
        sanji_fake_calendar.event(
            "客戶會議", "2026-11-17T09:30:00+08:00", "2026-11-17T10:30:00+08:00"
        )
    ]
    resp = _start([_llm()])
    assert "修修的行事曆這個時段已經有：09:30–10:30「客戶會議」" in resp.text
    resp2, _ = _cont(resp.continuation.state, "確認")
    assert "先不排" in resp2.text and ext.calls == []
    resp3, _ = _cont(resp2.continuation.state, "照排")
    assert len(ext.calls) == 1 and resp3.continuation is None


def test_force_word_does_not_bypass_missing_attendees(ext):
    resp = _start([_llm(attendees=[])])
    resp2, _ = _cont(resp.continuation.state, "照排", [_llm(attendees=[])])
    assert ext.calls == [] and resp2.continuation is not None


# ── 舊版 state 相容 ──────────────────────────────────────────────────────


def _legacy_state() -> dict:
    """2026-12-03 前的 state：沒有 attendees／creator。"""
    return {
        "version": 1,
        "meeting": {
            "title": "內部週會",
            "start": "2026-11-17T10:00:00+08:00",
            "end": "2026-11-17T11:00:00+08:00",
            "duration_min": 60,
            "duration_defaulted": False,
            "missing": [],
        },
        "progress": {},
        "calendar": {"ok": True, "conflicts": [], "free": [], "error": ""},
    }


def test_legacy_state_confirm_asks_for_attendees(ext):
    resp, _ = _cont(_legacy_state(), "確認")
    assert ext.calls == []
    assert "與會者（直接打名字" in resp.text
    state = resp.continuation.state
    assert state["version"] == 2 and state["creator"] == XS
    assert state["meeting"]["attendees"] == []


def test_legacy_state_then_attendees_given_proceeds(ext):
    resp, _ = _cont(_legacy_state(), "確認")
    resp2, m = _cont(resp.continuation.state, "修修", [_llm(attendees=["修修"])])
    assert "與會者：曉宣（發起人）、修修" in resp2.text
    resp3, _ = _cont(resp2.continuation.state, "確認")
    assert ext.calls[0][1]["attendees"] == [XS, SHOSHO]
    assert resp3.continuation is None


# ── Obsidian Task（只有修修參加才建）─────────────────────────────────────


def test_card_mentions_obsidian_task(ext):
    resp = _start([_llm()])
    assert "Task：會在修修的 Obsidian 建一個跟行事曆連動的 Task" in resp.text
    assert ext.tasks == []  # 確認前什麼都不寫


def test_confirm_creates_obsidian_task_linked_to_calendar_event(ext):
    resp = _start([_llm()])
    resp2, _ = _cont(resp.continuation.state, "確認")

    assert len(ext.tasks) == 1
    t = ext.tasks[0]
    assert t["title"] == "內部週會"
    assert t["start"] == datetime(2026, 11, 17, 10, 0, tzinfo=TZ)
    assert t["end"] == datetime(2026, 11, 17, 11, 0, tzinfo=TZ)
    assert t["event"]["id"] == "gcal-1"  # 連的是剛建好的那個行事曆事件
    assert t["zoom_url"] == ZOOM_URL
    assert "Task：已建在修修的 Obsidian（TaskNotes/Tasks/內部週會.md）" in resp2.text
    assert resp2.continuation is None


def test_no_task_when_shosho_not_attending(ext):
    resp = _start([_llm(attendees=["小明"])])
    assert "Task：修修沒有參加，不建 Obsidian Task" in resp.text
    assert "和 Obsidian" not in resp.text
    resp2, _ = _cont(resp.continuation.state, "確認")
    assert ext.tasks == []
    assert len(ext.gcal.created) == 1  # 行事曆仍寫在修修的行事曆（Sanji 只有她的權杖）
    assert "Task" not in resp2.text and resp2.continuation is None


def test_no_task_when_owner_env_missing(ext, monkeypatch):
    monkeypatch.delenv("SLACK_USER_ID_SHOSHO")
    resp = _start([_llm()])
    assert "沒設定修修的 Slack ID" in resp.text
    _cont(resp.continuation.state, "確認")
    assert ext.tasks == []


def test_task_failure_does_not_undo_zoom_or_calendar(ext):
    ext.fail["task"] = RuntimeError("vault 掛了")
    resp = _start([_llm()])
    resp2, _ = _cont(resp.continuation.state, "確認")

    assert len(ext.calls) == 1 and len(ext.gcal.created) == 1  # Zoom、行事曆照常完成
    assert "Task：沒建成（vault 掛了），請手動補。" in resp2.text
    assert ZOOM_URL in resp2.text and resp2.continuation is None


def test_no_task_when_calendar_write_failed(ext):
    ext.gcal.fail_add = RuntimeError("token 失效")
    resp = _start([_llm()])
    resp2, _ = _cont(resp.continuation.state, "確認")

    assert ext.tasks == []  # 沒有事件 id 可連動，不建孤兒 Task
    assert "Task：沒建成（行事曆沒寫進去，沒有事件可以連動）" in resp2.text


def test_other_attendees_do_not_get_their_own_task(ext):
    """只有修修有 Obsidian；其他與會者只收邀請信與私訊提醒，不會多建 Task。"""
    resp = _start([_llm(attendees=["修修", "小明"])])
    _cont(resp.continuation.state, "確認")
    assert len(ext.tasks) == 1


# ── _write_task 本身（撞名處理、寫入內容）──────────────────────────────────


@pytest.fixture
def vault(monkeypatch):
    """假 vault：taken 是已存在的 Task 標題；寫入記在 written。"""
    from gateway.handlers import nami

    state = types.SimpleNamespace(taken=set(), written=[])

    def fake_find(title, directory=nami.TASK_DIR):
        return (f"{directory}/x.md", {"title": title}, "") if title in state.taken else None

    monkeypatch.setattr(nami, "find_task_by_title", fake_find)
    monkeypatch.setattr(
        nami, "write_page", lambda rel, fm, body="": state.written.append((rel, fm, body))
    )
    monkeypatch.setattr(sanji_event, "_now", lambda: FIXED_NOW)
    return state


def _write(vault_state, title="內部週會"):
    start = datetime(2026, 11, 17, 10, 0, tzinfo=TZ)
    end = datetime(2026, 11, 17, 11, 0, tzinfo=TZ)
    return sanji_meeting._write_task(
        title, start, end, {"id": "gcal-1", "link": "https://calendar/x"}, ZOOM_URL
    )


def test_write_task_content(vault):
    rel = _write(vault)

    assert rel == "TaskNotes/Tasks/內部週會.md"
    ((path, fm, body),) = vault.written
    assert path == rel
    assert fm["title"] == "內部週會" and fm["category"] == "work" and fm["status"] == "to-do"
    entry = fm["plan"][0]
    assert entry["calendar_event_id"] == "gcal-1"
    assert entry["date"] == "2026-11-17"
    assert entry["start"] == "2026-11-17T10:00:00+08:00"
    assert entry["pomodoros"] == 2  # 60 分鐘 ÷ 30
    assert body == f"Zoom：{ZOOM_URL}"


def test_write_task_same_title_gets_dated_title_not_overwritten(vault):
    vault.taken = {"內部週會"}  # 例如每週固定開的會，上一週的 Task 還在
    rel = _write(vault)

    assert rel == "TaskNotes/Tasks/內部週會 2026-11-17.md"  # 日期取「會議當天」
    assert vault.written[0][1]["title"] == "內部週會 2026-11-17"


def test_write_task_refuses_when_dated_title_also_taken(vault):
    vault.taken = {"內部週會", "內部週會 2026-11-17"}
    with pytest.raises(RuntimeError, match="已有同名 Task"):
        _write(vault)
    assert vault.written == []  # 寧可不建也不覆蓋
