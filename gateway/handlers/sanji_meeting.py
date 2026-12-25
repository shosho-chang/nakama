"""Sanji 開內部會議 — 團隊任何人都可以請 Sanji 開一場內部 Zoom 會議，開會前私訊提醒與會者。

2026-11-16 修修需求：給內部參加的會議，只開 Zoom、在 Slack 設提醒，不碰社群。
2026-12-03 修修裁決：誰都可以請 Sanji 開會；開會時講與會者名字；開會前 15 分鐘**私訊**
每位與會者（不再發 #freedom-fleet 頻道）；「誰開的會＋與會者」交給 freedom-fleet 記錄
（之後會議紀錄審核要給開會的人）。

流程（多輪，flow_name = ``internal_meeting``）：

1. 觸發：訊息含開會關鍵字（見 :data:`TRIGGER_KEYWORDS`）或一般說法（:func:`is_meeting_request`）
   → :func:`start_flow`
2. LLM 把訊息整理成 JSON（``prompts/sanji/meeting_parse.md``）→ 確認卡；缺主題、時間、
   與會者就只問缺的；講了但名冊上對不到的名字，列出來並附名冊上的名字追問
3. :func:`continue_flow`：取消 → 結束；確認 → 執行；其他 → 當修改指示（含「加上 X」「拿掉 X」）
4. 執行（:func:`execute`，每一步記在 ``progress``，重試不重做）：
   開 Zoom（freedom-fleet ``fleet.events zoom``，payload 帶 ``creator``／``attendees`` 的 Slack ID）
   → 寫進修修的 Google 行事曆並寄邀請給有 email 的與會者 → 修修有參加才在她的 Obsidian 建 Task
   → 開會前 :data:`REMIND_BEFORE_MIN` 分鐘私訊每位與會者（``conversations.open`` ＋
   ``chat.scheduleMessage``）。私訊有人沒排成時流程保留，回「確認」只補沒排成的人。

**與會者**（:func:`resolve_people`）：LLM 解析出的名字逐一對團隊名冊（:func:`roster`，名字或
別名完全相符）；**發起人（請 Sanji 開會的人）一定算與會者**，用 Slack ID 對名冊，不在名冊上
也照樣記他的 Slack ID（只是沒有 email、收不到行事曆邀請）。

**行事曆與 Task 的落地對象**（修修 2026-11-23）：「會議邀請誰，就寫進那個人的行事曆與 Obsidian」。
Sanji 只有修修的 Google 權杖，所以事件一律建在修修的行事曆、其他人收邀請信；Obsidian Task 只有
修修（env ``SLACK_USER_ID_SHOSHO``）在與會者名單裡才建。
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta

from gateway.access import OWNER_ENV
from gateway.handlers import sanji_calendar as cal
from gateway.handlers import sanji_event as ev
from gateway.handlers.base import Continuation, HandlerResponse
from shared import fleet_events
from shared.log import get_logger
from shared.prompt_loader import load_prompt

logger = get_logger("nakama.gateway.sanji_meeting")

FLOW_NAME = "internal_meeting"
# 2：會議多了 attendees／unknown_attendees、state 多了 creator（2026-12-03）
_STATE_VERSION = 2
DEFAULT_DURATION_MIN = 60
REMIND_BEFORE_MIN = 15
# Slack 規定排程時間要在未來；太近就不排
_MIN_LEAD_S = 60

TRIGGER_KEYWORDS = ("內部會議", "開會議", "約會議", "開個會", "排個會", "開一場會")
_TRIGGER_RE = re.compile("|".join(re.escape(k) for k in TRIGGER_KEYWORDS))

# ── 一般說法（2026-12-06）──────────────────────────────────────────────────
#
# 只認上面六個詞時，「安排明天星期一下午 2 點的週會」「安排開會：12/7（一）14:00，與會者 曉宣、
# 修修」都掉進聊天模式（沒有工具），Sanji 在 Slack 上用文字假裝呼叫工具。這裡補上一般說法：
#
# - 順序：排程動詞 → 會議名詞（同一句，中間不跨標點、不夾「了完滿得過好」這種講狀態的字）
#   例：安排明天下午 2 點的週會、幫我排週三的例會、約曉宣明天開會、安排開會
# - 「開」只認緊貼著的：開週會、開個例會（「開完會議」「開了一堆會議」不算）
# - 倒裝：會議名詞 → 請託動詞（幫我安排／排一下／排進…）例：明天兩點的週會幫我排一下
# - 寫了「與會者」又有日期／時間 例：12/7 14:00 開會，與會者 曉宣、修修
#
# 提到紀錄／逐字稿／摘要／筆記就不算（那是會議紀錄的事，交給 freedom-fleet）。
# 只有六個明確觸發詞會讓私訊跳過 freedom-fleet 的會議紀錄判斷（見 sanji.preempt_dm）；
# 一般說法要等 freedom-fleet 說「不是會議紀錄的事」才進開會流程，核准私訊不會被搶走。

_NO_GAP = r"，。,.!?！？；;：:、\n了完滿得過好"
_MEETING_NOUN = r"(?:會議|週會|周會|例會|月會|晨會|早會|討論會|檢討會|開會)"
_BROAD_RE = re.compile(
    "|".join(
        (
            rf"(?:安排|預約|召開|(?<!大)約|排|訂)[^{_NO_GAP}]{{0,15}}?{_MEETING_NOUN}",
            r"開(?:個|一個|一場|場)?(?:週會|周會|例會|月會|晨會|早會|討論會|檢討會)",
            rf"{_MEETING_NOUN}[^{_NO_GAP}]{{0,10}}?"
            r"(?:幫我(?:安排|排|約)|(?:安排|排|約)一下|排進|排在|安排在)",
        )
    )
)
_TIME_CUE_RE = re.compile(
    r"\d{1,2}\s*[:：點]|\d{1,2}\s*[/月]\s*\d{1,2}|[今明後]天|下[週周]|下禮拜|星期|禮拜"
    r"|[週周][一二三四五六日天]|[早晚]上|中午|下午"
)
_NOT_MEETING_RE = re.compile(r"紀錄|記錄|逐字稿|摘要|筆記")

_MISSING_LABELS = {
    "title": "會議主題",
    "start": "開會時間（哪一天、幾點開始）",
    "attendees": "與會者（直接打名字，例如：曉宣、修修）",
}


def has_trigger_keyword(text: str) -> bool:
    """有沒有六個明確觸發詞（:data:`TRIGGER_KEYWORDS`）。有就跳過 freedom-fleet 的會議紀錄判斷。"""
    body, _ = ev.extract_image_lines(text or "")
    return bool(_TRIGGER_RE.search(body))


def is_meeting_request(text: str) -> bool:
    """要不要進開會流程：明確觸發詞，或一般說法（見 :data:`_BROAD_RE`）。"""
    if has_trigger_keyword(text):
        return True
    body, _ = ev.extract_image_lines(text or "")
    if _NOT_MEETING_RE.search(body):
        return False
    if _BROAD_RE.search(body):
        return True
    return "與會者" in body and bool(_TIME_CUE_RE.search(body))


# ── 團隊名冊 ────────────────────────────────────────────────────────────
#
# 放在 VPS .env、不進 repo（含 email）。格式：「名字/別名/別名|email|Slack 使用者 ID」，
# 多人用 ; 分隔，別名可省略。SANJI_TEAM_ROSTER 沒設時退回讀舊的 SANJI_MEETING_ATTENDEES
# （2026-11-16 起的固定與會者名單，格式相同、只是沒有別名）。

ENV_ROSTER = "SANJI_TEAM_ROSTER"
ENV_LEGACY_ATTENDEES = "SANJI_MEETING_ATTENDEES"


def roster() -> list[dict]:
    """團隊名冊 ``[{"name", "aliases", "email", "slack"}]``；格式不對的那筆略過（log 不印內容）。"""
    env_name = ENV_ROSTER if os.environ.get(ENV_ROSTER, "").strip() else ENV_LEGACY_ATTENDEES
    out = []
    for i, chunk in enumerate(os.environ.get(env_name, "").split(";"), start=1):
        if not chunk.strip():
            continue
        parts = [p.strip() for p in chunk.split("|")]
        names = [n.strip() for n in parts[0].split("/") if n.strip()]
        if len(parts) == 3 and names and "@" in parts[1] and parts[2]:
            out.append(
                {"name": names[0], "aliases": names[1:], "email": parts[1], "slack": parts[2]}
            )
        else:
            logger.warning(f"{env_name} 第 {i} 筆格式不對（要「名字/別名|email|Slack ID」），略過")
    return out


_SLACK_TAG_RE = re.compile(r"^<@([A-Z0-9]+)(?:\|[^>]*)?>$")
# 發起人自己一定會被加進去，這些自稱不用（也沒辦法）對名冊
_SELF_WORDS = {"我", "我們", "自己", "我自己", "本人"}


def _clean_names(value) -> list[str]:
    """LLM 給的 attendees → 去空白、去開頭 @、去自稱、去重（保留順序）。"""
    if isinstance(value, str):
        value = re.split(r"[、,，;；\s]+", value)
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        name = str(item or "").strip()
        if not _SLACK_TAG_RE.match(name):
            name = name.lstrip("@＠").strip()
        if name and name not in _SELF_WORDS and name not in out:
            out.append(name)
    return out


def _lookup(name: str, people: list[dict]) -> dict | None:
    tag = _SLACK_TAG_RE.match(name)
    for p in people:
        if tag and p["slack"] == tag.group(1):
            return p
        if name == p["name"] or name in p.get("aliases", []):
            return p
    return None


def resolve_people(names: list[str], creator: str) -> tuple[list[dict], list[str]]:
    """與會者名字＋發起人 → ``(people, unknown)``。

    ``people``：``[{"name", "email", "slack", "creator"}]``，發起人排第一、依 Slack ID 去重；
    不在名冊上的發起人 ``name``／``email`` 是空字串。``unknown``：名冊上對不到的名字。
    """
    team = roster()
    people: list[dict] = []
    unknown: list[str] = []
    seen: set[str] = set()

    def add(p: dict, is_creator: bool = False) -> None:
        if p["slack"] in seen:
            return
        seen.add(p["slack"])
        people.append(
            {"name": p["name"], "email": p["email"], "slack": p["slack"], "creator": is_creator}
        )

    if creator:
        hit = next((p for p in team if p["slack"] == creator), None)
        add(hit or {"name": "", "email": "", "slack": creator}, is_creator=True)
    for name in names:
        hit = _lookup(name, team)
        if hit:
            add(hit)
        elif name not in unknown:
            unknown.append(name)
    return people, unknown


def _display(p: dict) -> str:
    """名冊上有名字就用名字；不在名冊上的發起人用 Slack 標記（Slack 會顯示成他的名字）。"""
    return p["name"] or f"<@{p['slack']}>"


def _names(people: list[dict]) -> str:
    return "、".join(_display(p) for p in people)


def _owner_attends(people: list[dict]) -> bool:
    owner = os.environ.get(OWNER_ENV, "").strip()
    return bool(owner) and any(p["slack"] == owner for p in people)


# ── 解析 ────────────────────────────────────────────────────────────────


def _build_prompt(user_message: str, current: dict | None) -> str:
    now = ev._now()
    current_json = "（無）"
    if current:
        keep = ("title", "start", "end", "duration_min", "attendees")
        visible = {k: v for k, v in current.items() if k in keep}
        current_json = json.dumps(visible, ensure_ascii=False, indent=2)
    return load_prompt(
        "sanji",
        "meeting_parse",
        today=now.strftime("%Y-%m-%d"),
        weekday=f"星期{ev._WEEKDAYS[now.weekday()]}",
        now_time=now.strftime("%H:%M"),
        current_json=current_json,
        user_message=user_message,
    )


def normalize_meeting(data: dict, creator: str) -> dict:
    title = str(data.get("title") or "").strip()
    start = ev._parse_dt(data.get("start"))
    end = ev._parse_dt(data.get("end"))
    duration = ev._to_int(data.get("duration_min"))
    defaulted = False
    if start is not None:
        if end is None or end <= start:
            if duration is None:
                duration, defaulted = DEFAULT_DURATION_MIN, True
            end = start + timedelta(minutes=duration)
        else:
            duration = int((end - start).total_seconds() // 60)
    else:
        end = None
    names = _clean_names(data.get("attendees"))
    _, unknown = resolve_people(names, creator)
    missing = []
    if not title:
        missing.append("title")
    if start is None:
        missing.append("start")
    if not names:
        missing.append("attendees")
    return {
        "title": title,
        "start": start.isoformat() if start else None,
        "end": end.isoformat() if end else None,
        "duration_min": duration,
        "duration_defaulted": defaulted,
        "attendees": names,
        "unknown_attendees": unknown,
        "missing": missing,
    }


def _incomplete(m: dict) -> bool:
    return bool(m.get("missing") or m.get("unknown_attendees"))


def _upgrade_state(state: dict, user_id: str) -> dict:
    """舊版 state（version 1：固定名單、沒有 attendees／creator）補成新版。

    舊進度沒有 attendees → 補空陣列、加進缺漏，確認時會先追問與會者。發起人取這次回覆的人
    （對話只接受原發起人回覆，見 ``gateway/bot.py``）。
    """
    state.setdefault("creator", user_id)
    m = state["meeting"]
    if "attendees" not in m:
        m["attendees"] = []
        m["unknown_attendees"] = []
        m.setdefault("missing", [])
        if "attendees" not in m["missing"]:
            m["missing"].append("attendees")
    state["version"] = _STATE_VERSION
    return state


# ── 確認卡 ──────────────────────────────────────────────────────────────


def _remind_at(meeting: dict) -> datetime | None:
    start = ev._parse_dt(meeting.get("start"))
    return start - timedelta(minutes=REMIND_BEFORE_MIN) if start else None


def _reminder_due(meeting: dict) -> bool:
    remind = _remind_at(meeting)
    return bool(remind) and (remind - ev._now()).total_seconds() > _MIN_LEAD_S


def _roster_hint() -> str:
    team = roster()
    if not team:
        return "團隊名冊是空的（VPS 的 SANJI_TEAM_ROSTER 沒設），請修修先補上。"
    names = "、".join(
        p["name"] + (f"（{'、'.join(p['aliases'])}）" if p["aliases"] else "") for p in team
    )
    return f"名冊上有：{names}"


def _ask_text(m: dict) -> str:
    lines = []
    if m.get("missing"):
        lines.append("要開內部會議，我這邊還缺：")
        lines += [f"・{_MISSING_LABELS[k]}" for k in m["missing"]]
    if m.get("unknown_attendees"):
        lines.append(f"這幾位我在團隊名冊上找不到：{'、'.join(m['unknown_attendees'])}")
        lines.append(_roster_hint())
        lines.append("請改成名冊上的名字（或括號裡的別名）；名冊要加人請找修修。")
    lines.append("直接在這串回我就好；不開了就回「取消」。")
    return "\n".join(lines)


def _people_lines(people: list[dict]) -> list[str]:
    who = "、".join(_display(p) + ("（發起人）" if p["creator"] else "") for p in people)
    invited = [p for p in people if p["email"]]
    no_email = [p for p in people if not p["email"]]
    invite = (
        f"邀請：確認後從修修的 Google 行事曆寄邀請給 {_names(invited)}"
        if invited
        else "邀請：沒有人有 email，不寄行事曆邀請"
    )
    if invited and no_email:
        invite += f"；{_names(no_email)} 不在團隊名冊上，收不到邀請"
    return [f"與會者：{who}", invite]


def _task_line(people: list[dict]) -> str:
    if _owner_attends(people):
        return "Task：會在修修的 Obsidian 建一個跟行事曆連動的 Task"
    if not os.environ.get(OWNER_ENV, "").strip():
        return f"Task：沒設定修修的 Slack ID（{OWNER_ENV}），不建 Obsidian Task"
    return "Task：修修沒有參加，不建 Obsidian Task"


def build_card(state: dict) -> str:
    m = state["meeting"]
    if _incomplete(m):
        return _ask_text(m)
    people, _ = resolve_people(m["attendees"], state.get("creator", ""))
    when = ev.format_when(m)
    if m.get("duration_defaulted"):
        when += f"（你沒給長度，先抓 {m['duration_min']} 分鐘，要改直接說）"
    remind_line = (
        f"開會前 {REMIND_BEFORE_MIN} 分鐘（{_remind_at(m).strftime('%H:%M')}）私訊每位與會者"
        if _reminder_due(m)
        else f"離開會不到 {REMIND_BEFORE_MIN} 分鐘，不另外排提醒"
    )
    task = _owner_attends(people)
    return "\n".join(
        [
            "內部會議，先對一下：",
            "",
            f"主題：{m['title']}",
            f"時間：{when}",
            "形式：只開 Zoom，不會發到社群",
            *_people_lines(people),
            f"提醒：{remind_line}",
            *cal.card_lines(state.get("calendar"), state.get("force_calendar", False)),
            _task_line(people),
            "",
            "沒問題就回「確認」，我去開 Zoom、寫進修修的 Google 行事曆"
            + ("和 Obsidian" if task else "")
            + "；要改（時間、主題、加人、拿掉人）就直接說；不開了就回「取消」。",
        ]
    )


def _span(m: dict) -> tuple[datetime, datetime] | None:
    start, end = ev._parse_dt(m.get("start")), ev._parse_dt(m.get("end"))
    return (start, end) if start and end else None


def _card(state: dict) -> HandlerResponse:
    """資料齊了就先查行事曆衝突（跟 Nami 同一套），再出確認卡。"""
    span = None if _incomplete(state["meeting"]) else _span(state["meeting"])
    state["calendar"] = cal.check(*span) if span else None
    return _respond(state, build_card(state))


def _respond(state: dict, text: str) -> HandlerResponse:
    return HandlerResponse(text=text, continuation=Continuation(flow_name=FLOW_NAME, state=state))


# ── 流程 ────────────────────────────────────────────────────────────────


def start_flow(text: str, user_id: str) -> HandlerResponse:
    body, _ = ev.extract_image_lines(text)
    body = ev.strip_ai_footer(body)
    try:
        meeting = normalize_meeting(ev._ask_json(_build_prompt(body, None)), user_id)
    except ev.EventParseError as e:
        logger.error(f"internal_meeting start: parse failed user={user_id}: {e}")
        return HandlerResponse(
            text="抱歉，這場會議的資訊我沒整理成功。請把主題、時間、與會者寫在同一則再傳一次。"
        )
    state = {"version": _STATE_VERSION, "creator": user_id, "meeting": meeting, "progress": {}}
    logger.info(f"internal_meeting start: user={user_id} title={meeting['title']!r}")
    return _card(state)


def _cancel_text(progress: dict) -> str:
    lines = ["好，這場會議先不開了。"]
    zoom = progress.get("zoom")
    if zoom:
        lines.append(
            f"提醒：Zoom 會議已經開好了（{zoom['join_url']}），不用的話記得到 Zoom 後台刪掉。"
        )
    if (progress.get("calendar") or {}).get("ok"):
        lines.append("修修的 Google 行事曆已經寫進去（邀請也寄了），記得刪掉那個事件。")
    task = progress.get("task") or {}
    if task.get("ok"):
        lines.append(f"Obsidian Task 也建了（{task['path']}），記得刪掉。")
    if progress.get("reminders"):
        lines.append("已經排好的私訊提醒還在，時間到會照發。")
    return "\n".join(lines)


def continue_flow(state: dict, text: str, user_id: str) -> HandlerResponse:
    state = json.loads(json.dumps(state))
    state.setdefault("progress", {})
    state = _upgrade_state(state, user_id)
    body, _ = ev.extract_image_lines(text)
    body = ev.strip_ai_footer(body)
    reply = ev._normalize_reply(body)

    if reply in ev.CANCEL_WORDS:
        return HandlerResponse(text=_cancel_text(state["progress"]))

    if reply in cal.FORCE_WORDS and not _incomplete(state["meeting"]):
        state["force_calendar"] = True
        return execute(state, user_id)

    if reply in ev.CONFIRM_WORDS:
        if _incomplete(state["meeting"]):
            return _respond(state, build_card(state))
        if cal.blocked(state.get("calendar"), state.get("force_calendar", False)):
            return _respond(
                state,
                "這個時段修修的 Google 行事曆已經有行程，我先不排。\n"
                + "\n".join(cal.card_lines(state["calendar"], False)),
            )
        return execute(state, user_id)

    if not body:
        return _respond(state, build_card(state))
    try:
        state["meeting"] = normalize_meeting(
            ev._ask_json(_build_prompt(body, state["meeting"])), state["creator"]
        )
    except ev.EventParseError as e:
        logger.error(f"internal_meeting revise failed user={user_id}: {e}")
        return _respond(state, "抱歉，這個修改我沒看懂，可以換個說法嗎？不開了就回「取消」。")
    zoom = state["progress"].get("zoom")
    if zoom and zoom.get("key") != _zoom_key(state["meeting"]):
        # Zoom 已開好又改時間／主題：不重開，提醒手動調整
        state["progress"]["zoom_stale"] = True
    state["force_calendar"] = False  # 改了時間要重新看衝突
    return _card(state)


# ── Obsidian Task ───────────────────────────────────────────────────────


def _write_task(title: str, start: datetime, end: datetime, event: dict, zoom_url: str) -> str:
    """把會議寫成修修 Obsidian 的連動 Task（`TaskNotes/Tasks/`），回相對路徑。

    與 Nami ``create_calendar_event`` 同一套寫法（``plan[]`` 帶 calendar_event_id、category
    work），差別只有 body 放 Zoom 連結。撞名時**不覆蓋**：vault 已有同名 task（進行中或已歸檔）
    就改用帶日期的標題（例如固定每週開的「週會」），連日期標題也撞就丟錯，由呼叫端提醒手動補。
    """
    from gateway.handlers import nami  # lazy：nami 會載入 agent SDK，測試與其他流程不必付這個成本
    from shared.google_calendar import CalendarEvent

    task_title = title
    taken = nami.find_task_by_title(title) or nami.find_task_by_title(title, nami.ARCHIVE_DIR)
    if taken:
        task_title = f"{title} {start:%Y-%m-%d}"  # 會議當天，看檔名就知道是哪一場
        if nami.find_task_by_title(task_title) or nami.find_task_by_title(
            task_title, nami.ARCHIVE_DIR
        ):
            raise RuntimeError(f"vault 已有同名 Task「{task_title}」，沒有覆蓋")
    rel = f"{nami.TASK_DIR}/{nami._task_basename(task_title)}.md"
    nami.write_calendar_linked_task(
        rel,
        CalendarEvent(
            id=event["id"],
            title=task_title,
            start=start.isoformat(),
            end=end.isoformat(),
            html_link=event.get("link", ""),
        ),
        "work",
        None,
        body=f"Zoom：{zoom_url}",
    )
    return rel


def _create_task(m: dict, zoom_url: str, calendar: dict) -> dict:
    """行事曆寫好後建 Task。回 ``{"ok", "path", "error"}``；失敗不丟例外（只在成功訊息提醒）。"""
    if not calendar.get("ok"):
        return {"ok": False, "path": "", "error": "行事曆沒寫進去，沒有事件可以連動"}
    span = _span(m)
    if span is None:
        return {"ok": False, "path": "", "error": "沒有明確的起訖時間"}
    try:
        path = _write_task(m["title"], span[0], span[1], calendar, zoom_url)
        return {"ok": True, "path": path, "error": ""}
    except Exception as e:
        logger.warning(f"internal_meeting task failed: {e}", exc_info=True)
        return {"ok": False, "path": "", "error": str(e)[:150]}


# ── 私訊提醒 ────────────────────────────────────────────────────────────


def _slack_client():
    from slack_sdk import WebClient

    token = os.environ.get("SANJI_SLACK_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("沒有 SANJI_SLACK_BOT_TOKEN")
    return WebClient(token=token)


def _schedule_reminders(m: dict, join_url: str, people: list[dict], progress: dict) -> None:
    """開會前私訊每位與會者；排成的記在 ``progress["reminders"]``（Slack ID → 排程訊息 ID）。

    已排過的人不再排（重試只補失敗的）；離開會太近就整步略過（``reminder_skipped``）。
    有人沒排成就在全部試過之後丟例外，讓流程保留、回「確認」再補。
    """
    if not _reminder_due(m):
        progress["reminder_skipped"] = True
        return
    sent = progress.setdefault("reminders", {})
    todo = [p for p in people if p["slack"] and p["slack"] not in sent]
    if not todo:
        return
    client = _slack_client()
    start = ev._parse_dt(m["start"])
    text = (
        f"⏰ {REMIND_BEFORE_MIN} 分鐘後開會：{m['title']}（{start.strftime('%H:%M')}）\n"
        f"Zoom：{join_url}"
    )
    post_at = int(_remind_at(m).timestamp())
    failed = []
    for p in todo:
        try:
            im = client.conversations_open(users=p["slack"])["channel"]["id"]
            resp = client.chat_scheduleMessage(channel=im, post_at=post_at, text=text)
            sent[p["slack"]] = str(resp.get("scheduled_message_id") or "")
        except Exception as e:
            logger.warning(f"internal_meeting reminder failed slack={p['slack']}: {e}")
            failed.append(f"{_display(p)}（{str(e)[:80]}）")
    if failed:
        raise RuntimeError(f"這幾位的私訊提醒沒排成：{'、'.join(failed)}")


# ── 執行 ────────────────────────────────────────────────────────────────


def _zoom_key(m: dict) -> str:
    return f"{m.get('title')}|{m.get('start')}|{m.get('duration_min')}"


def execute(state: dict, user_id: str) -> HandlerResponse:
    m = state["meeting"]
    progress = state.setdefault("progress", {})
    people, unknown = resolve_people(m["attendees"], state.get("creator") or user_id)
    if unknown or not m["attendees"]:
        # 名冊在確認卡之後被改掉之類的情況：重新對一次再問
        m["unknown_attendees"] = unknown
        if not m["attendees"] and "attendees" not in m.setdefault("missing", []):
            m["missing"].append("attendees")
        return _respond(state, build_card(state))
    step = "準備"
    try:
        if not progress.get("zoom"):
            step = "開 Zoom 會議"
            start = ev._parse_dt(m["start"])
            out = fleet_events.run(
                "zoom",
                {
                    "title": m["title"],
                    "start": start.isoformat(),
                    "duration_min": m["duration_min"],
                    # 交給 freedom-fleet 記錄：誰開的會、誰參加（會議紀錄審核要給開會的人）
                    "creator": state.get("creator") or user_id,
                    "attendees": [p["slack"] for p in people],
                },
            )
            progress["zoom"] = {"id": out["id"], "join_url": out["join_url"], "key": _zoom_key(m)}
            logger.info(f"internal_meeting: zoom created id={out['id']} user={user_id}")

        if "calendar" not in progress and _span(m):
            step = "寫行事曆"
            start, end = _span(m)
            progress["calendar"] = cal.add(
                title=m["title"],
                start=start,
                end=end,
                description=f"Zoom：{progress['zoom']['join_url']}\n（Sanji 開的內部會議）",
                key=f"sanji-meeting-{progress['zoom']['id']}",
                attendees=[p["email"] for p in people if p["email"]],
            )

        if "task" not in progress and "calendar" in progress and _owner_attends(people):
            step = "建 Obsidian Task"
            progress["task"] = _create_task(m, progress["zoom"]["join_url"], progress["calendar"])

        if not progress.get("reminder_skipped"):
            step = "排私訊提醒"
            _schedule_reminders(m, progress["zoom"]["join_url"], people, progress)
    except Exception as e:
        logger.error(f"internal_meeting failed at {step!r} user={user_id}: {e}", exc_info=True)
        lines = [f"會議還沒處理完，卡在「{step}」：{e}"]
        if progress.get("zoom"):
            lines.append(f"Zoom 已經開好（不會重開）：{progress['zoom']['join_url']}")
        if getattr(e, "maybe_done", False):
            lines.append(
                "⚠️ 這種錯誤可能其實已經開好了，回「確認」前請先到 Zoom 後台看一下，避免重複。"
            )
        if progress.get("reminders"):
            lines.append("已經排好提醒的人不會重複排，回「確認」只補沒排成的。")
        lines.append("處理好之後回「確認」我接著做；不開了就回「取消」。")
        return _respond(state, "\n".join(lines))

    zoom = progress["zoom"]
    lines = [
        f"內部會議開好了：{m['title']}",
        f"時間：{ev.format_when(m)}",
        f"Zoom：{zoom['join_url']}",
        f"與會者：{_names(people)}",
    ]
    reminded = [p for p in people if p["slack"] in progress.get("reminders", {})]
    if reminded:
        lines.append(f"提醒：{_remind_at(m).strftime('%H:%M')} 會私訊 {_names(reminded)}。")
    if progress.get("reminder_skipped"):
        lines.append(
            f"{'其他人' if reminded else ''}離開會不到 {REMIND_BEFORE_MIN} 分鐘，沒有另外排提醒。"
        )
    added = progress.get("calendar") or {}
    if added.get("ok"):
        invited = _names([p for p in people if p["email"]])
        lines.append(
            "行事曆：已寫進修修的 Google 行事曆"
            + (f"，並寄邀請給 {invited}。" if invited else "。")
        )
    elif added:
        lines.append(f"行事曆：沒寫進去（{added.get('error')}），請手動加。")
    task = progress.get("task") or {}
    if task.get("ok"):
        lines.append(f"Task：已建在修修的 Obsidian（{task['path']}），跟行事曆事件連動。")
    elif task:
        lines.append(f"Task：沒建成（{task.get('error')}），請手動補。")
    if progress.get("zoom_stale"):
        lines.append("注意：Zoom 是用改之前的時間／主題開的，記得到 Zoom 後台手動調整。")
    return HandlerResponse(text="\n".join(lines))
