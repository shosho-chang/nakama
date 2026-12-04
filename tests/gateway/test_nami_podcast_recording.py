"""Nami ``schedule_podcast_recording``：排 Podcast 錄音時一併建專案＋三個樣板任務。

修修 2026-12-04：「當我在請 Nami 幫我建一個訪談的時間的時候，也請他幫我在我的
project 裡面建這個 podcast 的 project，然後把三個 task 創好。」

這組測試對著暫存 vault 跑**真的**寫入路徑（create_project_with_template →
calendar_scheduler.schedule_entry → weekly_writer），只把 Google Calendar 換成假的；
樣板讀 repo 裡真的 ``config/project-templates.yaml``——修修若改了 podcast 的階段名，
``PODCAST_RECORDING_STAGE`` 必須跟著改，這裡會先紅。
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from gateway.handlers.nami import NAMI_TOOLS, NamiHandler
from shared.google_calendar import CalendarEvent

GUEST = "程世嘉"
PROJECT = f"【Pod】{GUEST}"
RECORDING = f"{PROJECT} - 節目錄製"
TEMPLATE_TASKS = {
    f"{PROJECT} - 訪綱撰寫.md",
    f"{PROJECT} - 節目錄製.md",
    f"{PROJECT} - 後製與上架.md",
}


@pytest.fixture
def vault(tmp_path: Path):
    (tmp_path / "Projects").mkdir()
    (tmp_path / "TaskNotes" / "Tasks").mkdir(parents=True)
    (tmp_path / "TaskNotes" / "Archive").mkdir(parents=True)
    with (
        patch("shared.config.get_vault_path", return_value=tmp_path),
        patch("shared.obsidian_writer.get_vault_path", return_value=tmp_path),
    ):
        yield tmp_path


def _fm(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8").split("---")[1])


def _event(id_="evtpod1", start="2026-12-09T14:00:00+08:00", end="2026-12-09T16:00:00+08:00"):
    return CalendarEvent(
        id=id_, title=RECORDING, start=start, end=end, html_link=f"https://cal/{id_}"
    )


def _run(args: dict):
    return NamiHandler()._execute_tool("schedule_podcast_recording", args)


def _write_task(vault: Path, name: str, fm: dict, folder: str = "Tasks") -> Path:
    p = vault / "TaskNotes" / folder / f"{name}.md"
    body = yaml.safe_dump(fm, allow_unicode=True, sort_keys=False)
    p.write_text(f"---\n{body}---\n", encoding="utf-8")
    return p


def _write_project(vault: Path, name: str = PROJECT) -> None:
    (vault / "Projects" / f"{name}.md").write_text(
        "---\ntype: project\nstatus: active\nkind: podcast\n---\n", encoding="utf-8"
    )


# ── 新來賓：建專案＋三個任務＋錄音掛到節目錄製 ─────────────────────────


def test_new_guest_creates_project_three_tasks_and_links_recording(vault):
    with (
        patch("shared.google_calendar.find_conflicts", return_value=[]),
        patch("shared.google_calendar.create_event", return_value=_event()) as mock_create,
    ):
        out = _run(
            {
                "guest": GUEST,
                "start": "2026-12-09T14:00:00",
                "end": "2026-12-09T16:00:00",
                "description": "地點：錄音室",
            }
        )

    assert not out.is_error, out.content
    # 專案：【Pod】來賓、kind: podcast
    project_fm = _fm(vault / "Projects" / f"{PROJECT}.md")
    assert project_fm["kind"] == "podcast"
    # 三個樣板任務，不多不少——沒有另外一個以事件標題命名的任務
    tasks = {p.name for p in (vault / "TaskNotes" / "Tasks").glob("*.md")}
    assert tasks == TEMPLATE_TASKS
    # 錄音掛在節目錄製的 plan[]，帶行事曆 event id
    rec = _fm(vault / "TaskNotes" / "Tasks" / f"{RECORDING}.md")
    assert rec["projects"] == [f"[[{PROJECT}]]"]
    assert rec["plan"] == [
        {
            "date": "2026-12-09",
            "pomodoros": 4,
            "start": "2026-12-09T14:00:00+08:00",
            "end": "2026-12-09T16:00:00+08:00",
            "calendar_event_id": "evtpod1",
        }
    ]
    # 行事曆事件：任務標題 + 描述帶過去
    kwargs = mock_create.call_args.kwargs
    assert kwargs["title"] == RECORDING
    assert kwargs["description"] == "地點：錄音室"
    assert kwargs["start"] == "2026-12-09T14:00:00+08:00"
    assert kwargs["end"] == "2026-12-09T16:00:00+08:00"
    # 回報講清楚建了什麼；事件名供 event bus
    assert PROJECT in out.content and "節目錄製" in out.content and "新建專案" in out.content
    assert out.event["name"] == "podcast_recording_scheduled"
    assert out.event["payload"]["project_created"] is True
    assert out.event["payload"]["event_id"] == "evtpod1"


def test_guest_with_pod_prefix_is_not_doubled(vault):
    with (
        patch("shared.google_calendar.find_conflicts", return_value=[]),
        patch("shared.google_calendar.create_event", return_value=_event()),
    ):
        out = _run({"guest": PROJECT, "start": "2026-12-09T14:00:00", "end": "2026-12-09T16:00:00"})
    assert not out.is_error, out.content
    assert (vault / "Projects" / f"{PROJECT}.md").is_file()
    assert not list((vault / "Projects").glob("【Pod】【Pod】*"))


# ── 衝突：什麼都不建 ─────────────────────────────────────────────


def test_conflict_writes_nothing(vault):
    clash = CalendarEvent(
        id="x",
        title="跟 Angie 開會",
        start="2026-12-09T15:00:00+08:00",
        end="2026-12-09T16:00:00+08:00",
        html_link="",
    )
    with (
        patch("shared.google_calendar.find_conflicts", return_value=[clash]),
        patch("shared.google_calendar.create_event") as mock_create,
    ):
        out = _run({"guest": GUEST, "start": "2026-12-09T14:00:00", "end": "2026-12-09T16:00:00"})

    assert out.is_error
    assert "衝突" in out.content and "跟 Angie 開會" in out.content
    assert "force=true" in out.content
    assert not list((vault / "Projects").glob("*.md"))
    assert not list((vault / "TaskNotes" / "Tasks").glob("*.md"))
    mock_create.assert_not_called()


def test_force_skips_conflict_check(vault):
    with (
        patch("shared.google_calendar.find_conflicts") as mock_conflicts,
        patch("shared.google_calendar.create_event", return_value=_event()) as mock_create,
    ):
        out = _run(
            {
                "guest": GUEST,
                "start": "2026-12-09T14:00:00",
                "end": "2026-12-09T16:00:00",
                "force": True,
            }
        )
    assert not out.is_error, out.content
    mock_conflicts.assert_not_called()
    assert mock_create.call_args.kwargs["check_conflict"] is False


# ── 專案已存在 ──────────────────────────────────────────────────


def test_existing_project_reuses_recording_task(vault):
    _write_project(vault)
    for stage in ("訪綱撰寫", "節目錄製", "後製與上架"):
        _write_task(
            vault,
            f"{PROJECT} - {stage}",
            {
                "title": f"{PROJECT} - {stage}",
                "status": "to-do",
                "projects": [f"[[{PROJECT}]]"],
                "stage": stage,
                "預估🍅": 4,
            },
        )
    with (
        patch("shared.google_calendar.find_conflicts", return_value=[]),
        patch("shared.google_calendar.create_event", return_value=_event()),
    ):
        out = _run({"guest": GUEST, "start": "2026-12-09T14:00:00", "end": "2026-12-09T16:00:00"})

    assert not out.is_error, out.content
    assert "已存在" in out.content
    assert {p.name for p in (vault / "TaskNotes" / "Tasks").glob("*.md")} == TEMPLATE_TASKS
    rec = _fm(vault / "TaskNotes" / "Tasks" / f"{RECORDING}.md")
    assert rec["plan"][0]["calendar_event_id"] == "evtpod1"
    assert out.event["payload"]["project_created"] is False


def test_existing_project_without_recording_task_gets_one(vault):
    """舊式專案（沒套樣板）只補「節目錄製」這一個任務，不硬塞另外兩個。"""
    _write_project(vault)
    with (
        patch("shared.google_calendar.find_conflicts", return_value=[]),
        patch("shared.google_calendar.create_event", return_value=_event()),
    ):
        out = _run({"guest": GUEST, "start": "2026-12-09T14:00:00", "end": "2026-12-09T16:00:00"})

    assert not out.is_error, out.content
    assert {p.name for p in (vault / "TaskNotes" / "Tasks").glob("*.md")} == {f"{RECORDING}.md"}
    rec = _fm(vault / "TaskNotes" / "Tasks" / f"{RECORDING}.md")
    assert rec["stage"] == "節目錄製"
    assert rec["plan"][0]["calendar_event_id"] == "evtpod1"
    assert "補建" in out.content


@pytest.mark.parametrize("folder,status", [("Tasks", "done"), ("Archive", "done")])
def test_recording_already_done_means_new_episode(vault, folder, status):
    """同一位來賓第二集：不能把新錄音掛到已完成（或已歸檔）的舊任務上。"""
    _write_project(vault)
    _write_task(vault, RECORDING, {"title": RECORDING, "status": status}, folder=folder)
    with (
        patch("shared.google_calendar.find_conflicts", return_value=[]),
        patch("shared.google_calendar.create_event") as mock_create,
    ):
        out = _run({"guest": GUEST, "start": "2026-12-09T14:00:00", "end": "2026-12-09T16:00:00"})

    assert out.is_error
    assert "新一集" in out.content and "ask_user" in out.content
    mock_create.assert_not_called()


def test_project_gone_but_tasks_archived_means_new_episode(vault):
    """專案檔不在、舊任務已歸檔 → 不能再建同名任務（[[連結]] 會有兩個目標，PR #1127）。"""
    _write_task(vault, RECORDING, {"title": RECORDING, "status": "done"}, folder="Archive")
    with patch("shared.google_calendar.create_event") as mock_create:
        out = _run({"guest": GUEST, "start": "2026-12-09T14:00:00", "end": "2026-12-09T16:00:00"})
    assert out.is_error
    assert "新一集" in out.content and "節目錄製" in out.content
    assert not list((vault / "Projects").glob("*.md"))
    assert not list((vault / "TaskNotes" / "Tasks").glob("*.md"))
    mock_create.assert_not_called()


def test_archived_project_means_new_episode(vault):
    (vault / "Projects" / f"{PROJECT}.md").write_text(
        "---\ntype: project\nstatus: archived\nkind: podcast\n---\n", encoding="utf-8"
    )
    with patch("shared.google_calendar.create_event") as mock_create:
        out = _run({"guest": GUEST, "start": "2026-12-09T14:00:00", "end": "2026-12-09T16:00:00"})
    assert out.is_error
    assert "封存" in out.content and "新一集" in out.content
    assert not list((vault / "TaskNotes" / "Tasks").glob("*.md"))
    mock_create.assert_not_called()


def test_recording_already_booked_on_another_day_is_a_reschedule(vault):
    """已經排好錄音又被叫一次（多半是要改時間）→ 不再排第二場，引導 update_calendar_event。"""
    _write_project(vault)
    _write_task(
        vault,
        RECORDING,
        {
            "title": RECORDING,
            "status": "to-do",
            "plan": [
                {
                    "date": "2026-12-08",
                    "pomodoros": 4,
                    "start": "2026-12-08T14:00:00+08:00",
                    "end": "2026-12-08T16:00:00+08:00",
                    "calendar_event_id": "old",
                }
            ],
        },
    )
    with (
        patch("shared.google_calendar.find_conflicts", return_value=[]),
        patch("shared.google_calendar.create_event") as mock_create,
    ):
        out = _run({"guest": GUEST, "start": "2026-12-09T14:00:00", "end": "2026-12-09T16:00:00"})

    assert out.is_error
    assert "2026-12-08" in out.content and "update_calendar_event" in out.content
    mock_create.assert_not_called()
    assert len(_fm(vault / "TaskNotes" / "Tasks" / f"{RECORDING}.md")["plan"]) == 1


def test_same_day_shift_does_not_clash_with_its_own_event(vault):
    """同一天往後挪一小時：行事曆上跟它重疊的是這場錄音自己，不能當成衝突擋下。"""
    _write_project(vault)
    _write_task(
        vault,
        RECORDING,
        {
            "title": RECORDING,
            "status": "to-do",
            "plan": [
                {
                    "date": "2026-12-09",
                    "pomodoros": 4,
                    "start": "2026-12-09T14:00:00+08:00",
                    "end": "2026-12-09T16:00:00+08:00",
                    "calendar_event_id": "evtpod1",
                }
            ],
        },
    )
    own = _event()  # 14:00–16:00，跟 15:00–17:00 重疊
    with (
        patch("shared.google_calendar.find_conflicts", return_value=[own]),
        patch("shared.google_calendar.update_event", return_value=own) as mock_update,
        patch("shared.google_calendar.create_event") as mock_create,
    ):
        out = _run({"guest": GUEST, "start": "2026-12-09T15:00:00", "end": "2026-12-09T17:00:00"})

    assert not out.is_error, out.content
    mock_create.assert_not_called()  # 同一個事件原地改，不另建
    assert mock_update.call_args.args[0] == "evtpod1"
    entry = _fm(vault / "TaskNotes" / "Tasks" / f"{RECORDING}.md")["plan"][0]
    assert entry["start"] == "2026-12-09T15:00:00+08:00"
    assert entry["calendar_event_id"] == "evtpod1"


# ── 時間細節 ────────────────────────────────────────────────────


def test_weekend_recording_gets_reason_automatically(vault):
    """週末排程 plan[] 必填原因（D9）——錄音的原因工具自己補，不用回頭問船長。"""
    sat = _event(start="2026-12-12T10:00:00+08:00", end="2026-12-12T12:00:00+08:00")
    with (
        patch("shared.google_calendar.find_conflicts", return_value=[]),
        patch("shared.google_calendar.create_event", return_value=sat),
    ):
        out = _run({"guest": GUEST, "start": "2026-12-12T10:00:00", "end": "2026-12-12T12:00:00"})

    assert not out.is_error, out.content
    entry = _fm(vault / "TaskNotes" / "Tasks" / f"{RECORDING}.md")["plan"][0]
    assert entry["date"] == "2026-12-12"
    assert GUEST in entry["reason"]


def test_non_half_hour_duration_rounds_up_and_says_so(vault):
    with (
        patch("shared.google_calendar.find_conflicts", return_value=[]) as mock_conflicts,
        patch("shared.google_calendar.create_event", return_value=_event()) as mock_create,
    ):
        out = _run({"guest": GUEST, "start": "2026-12-09T14:00:00", "end": "2026-12-09T15:15:00"})

    assert not out.is_error, out.content
    assert mock_conflicts.call_args.args[1] == "2026-12-09T15:30:00+08:00"
    assert mock_create.call_args.kwargs["end"] == "2026-12-09T15:30:00+08:00"
    assert "15:15" in out.content and "15:30" in out.content


@pytest.mark.parametrize(
    "start,end",
    [
        ("2026-12-09T16:00:00", "2026-12-09T14:00:00"),  # 結束早於開始
        ("2026-12-09T23:00:00", "2026-12-10T01:00:00"),  # 跨日
        ("下週三", "2026-12-09T16:00:00"),  # 格式錯
    ],
)
def test_bad_times_write_nothing(vault, start, end):
    with patch("shared.google_calendar.create_event") as mock_create:
        out = _run({"guest": GUEST, "start": start, "end": end})
    assert out.is_error
    assert not list((vault / "Projects").glob("*.md"))
    mock_create.assert_not_called()


# ── 行事曆連不上：vault 照寫、要講明 ─────────────────────────────


def test_calendar_unavailable_still_plans_and_discloses(vault):
    """conftest 把真的 Google API 關掉了（auth error）——等同行事曆連不上。"""
    out = _run({"guest": GUEST, "start": "2026-12-09T14:00:00", "end": "2026-12-09T16:00:00"})

    assert not out.is_error, out.content
    assert "連不上" in out.content
    assert {p.name for p in (vault / "TaskNotes" / "Tasks").glob("*.md")} == TEMPLATE_TASKS
    entry = _fm(vault / "TaskNotes" / "Tasks" / f"{RECORDING}.md")["plan"][0]
    assert entry["date"] == "2026-12-09"
    assert "calendar_event_id" not in entry


# ── 工具註冊 ────────────────────────────────────────────────────


def test_tool_is_registered_with_required_fields():
    spec = next(s for s in NAMI_TOOLS if s["name"] == "schedule_podcast_recording")
    assert spec["input_schema"]["required"] == ["guest", "start", "end"]
    # 描述要把「受訪不算」講清楚，模型才分得出來
    assert "受訪者" in spec["description"]
