"""Nami handler — LLM tool-use agent loop。

取代舊 state-machine 架構：讓 Claude 自己用 tool_use 決定下一步動作
（create_project / create_task / list_tasks / ask_user）。

關鍵設計：
- ``ask_user`` 是特殊 tool — LLM 呼叫時，我們**不執行**，而是把問題回 Slack
  thread 並存住 messages，等使用者下一條訊息進來時，把它當成 tool_result
  丟回去繼續 loop。
- 其他 tool 直接執行、把結果包成 tool_result、繼續 loop。
- 單次呼叫最多 ``_MAX_ITERS`` 輪，避免 LLM 卡在無限 tool 循環。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import unicodedata
from contextlib import aclosing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query
from claude_agent_sdk.types import HookMatcher

from gateway.handlers.base import BaseHandler, Continuation, HandlerResponse
from shared import agent_memory, google_calendar, google_gmail
from shared.agent_sdk import log_sdk_exception, log_sdk_message
from shared.events import emit
from shared.google_calendar import CalendarEvent, GoogleCalendarAuthError
from shared.google_gmail import GoogleGmailAuthError
from shared.llm import ask_with_tools
from shared.llm_context import set_current_agent
from shared.llm_router import get_model
from shared.log import get_logger, kb_log
from shared.memory_extractor import extract_in_background
from shared.obsidian_writer import delete_page, list_files, read_page, write_page
from shared.prompt_loader import load_prompt
from shared.vault_rules import VaultRuleViolation, assert_nami_can_read, assert_nami_can_write
from shared.weekly_writer import _sync_estimate_to_plan
from shared.wikilink import strip_wikilink

logger = get_logger("nakama.gateway.nami")

NAMI_AGENT_FLOW = "nami_agent"
TASK_DIR = "TaskNotes/Tasks"
ARCHIVE_DIR = "TaskNotes/Archive"  # done task 歸檔（shared/task_archiver.py）
PROJECT_DIR = "Projects"

# Podcast 錄音排程（schedule_podcast_recording）：專案命名照 vault 既有慣例
# 「【Pod】來賓」（Bridge 建專案表單的範例也是這個）；樣板 key 與錄音那一階段的
# 名稱對應 config/project-templates.yaml。
PODCAST_PROJECT_PREFIX = "【Pod】"
PODCAST_TEMPLATE_KIND = "podcast"
PODCAST_RECORDING_STAGE = "節目錄製"

_MAX_ITERS = 15
# Model 不硬寫在這裡——走 llm_router 的 (agent="nami", task="default") 解析，
# 讓 Bridge /bridge/models override 與 MODEL_NAMI env 真的能生效。預設值宣告在
# shared/llm_router.py 的 MODEL_REGISTRY，換代時只改那一處。
_MODEL_TASK = "default"

# ── Agent SDK 路徑（S2，docs/plans/2026-07-29-nami-agent-sdk-migration-plan.md）──
# Flag 預設 off：現行行為零改變，S5 cutover 才切；並存期舊 loop 不刪。

_SDK_FLAG_ENV = "NAMI_USE_AGENT_SDK"
_SDK_BUDGET_ENV = "NAMI_SDK_MAX_BUDGET_USD"
_SDK_DEFAULT_BUDGET_USD = 1.0
_SDK_AUTO_MEMORY_ENV = "NAMI_AUTO_MEMORY_DIR"
_SDK_SKILLS_ENV = "NAMI_SKILLS"
# 設了就讓 SDK 子進程走訂閱額度（見 _sdk_auth_env）。未設 = 維持 API key 計費。
_SDK_OAUTH_TOKEN_ENV = "NAMI_SDK_OAUTH_TOKEN"


def _use_agent_sdk() -> bool:
    return os.environ.get(_SDK_FLAG_ENV) == "1"


def _sdk_skills() -> list[str]:
    """Skill 白名單（裁決 #2）。空 = 全關 — SDK 的 skills=None 不是「關」，是 CLI 預設。"""
    raw = os.environ.get(_SDK_SKILLS_ENV, "")
    skills = [s.strip() for s in raw.split(",") if s.strip()]
    if skills:
        # S2 的 options 組合下這份白名單不會生效：tools=[] 拿掉了 Skill 工具本體、
        # setting_sources=[] 又清空 skill 探索來源。S5 要開 skills 需 tools=["Skill"]
        # + 探索來源重新設計 + 重驗 tools 安全紅線。（PR #1120 review M2）
        logger.warning("NAMI_SKILLS=%s 已設定，但 S2 的 options 組合下 skills 尚無法生效", skills)
    return skills


def _sdk_budget_usd() -> float:
    raw = os.environ.get(_SDK_BUDGET_ENV)
    if raw:
        try:
            return float(raw)
        except ValueError:
            logger.warning(
                "%s=%r 不是數字，改用預設 %s", _SDK_BUDGET_ENV, raw, _SDK_DEFAULT_BUDGET_USD
            )
    return _SDK_DEFAULT_BUDGET_USD


def _sdk_settings() -> str | None:
    """Auto memory 依 2026-07-29 裁決存 VPS 獨立目錄（machine-local 預設會讓兩台機器分裂）。

    SDK 的 ``settings`` 同時吃檔案路徑與 inline JSON 字串 —— 用 inline JSON
    免去 handler 內的檔案寫入與多 thread 首跑的 truncate-write race。
    未設 env 時回 None：auto memory 落 SDK 預設位置（只該發生在本機測試，
    裁決明文「留預設就是選了分裂」—— _run_loop_sdk 會補 warning）。
    """
    auto_dir = os.environ.get(_SDK_AUTO_MEMORY_ENV)
    if not auto_dir:
        return None
    dir_path = Path(auto_dir)
    dir_path.mkdir(parents=True, exist_ok=True)
    return json.dumps({"autoMemoryDirectory": str(dir_path)}, ensure_ascii=False)


def _sdk_auth_env() -> dict[str, str]:
    """訂閱認證覆寫（只作用在 SDK 子進程，gateway 行程本身不受影響）。

    設了 ``NAMI_SDK_OAUTH_TOKEN`` → Nami 這條 SDK 路徑改吃 Claude 訂閱額度，
    不再消耗 Anthropic API credit。**同時把子進程的 ``ANTHROPIC_API_KEY`` 清空**：
    兩個憑證並存時 CLI 的優先序沒有文件保證，留著等於把「走訂閱」變成賭局。
    清空只影響 SDK 子進程 —— 同一個 gateway 行程內的 Sanji / Zoro / 其他
    ``shared.llm`` 呼叫仍讀得到原本的 key（``ClaudeAgentOptions.env`` 只餵給
    subprocess，見 SDK ``subprocess_cli.py`` 的 ``process_env`` 合併順序）。

    未設 → 回空 dict，行為與加這個 flag 之前逐位元相同。

    2026-08-18 實測背書：拔掉 API key、餵無效 OAuth token 時 CLI 回
    ``401 OAuth access token is invalid`` —— 證明 SDK 確實會走 OAuth 認證路徑
    （推翻 2026-07-29 遷移計畫「Agent SDK 不支援 subscription」的記載）。
    """
    token = os.environ.get(_SDK_OAUTH_TOKEN_ENV)
    if not token:
        return {}
    return {"CLAUDE_CODE_OAUTH_TOKEN": token, "ANTHROPIC_API_KEY": ""}


_WEEKDAYS_ZH = ["週一", "週二", "週三", "週四", "週五", "週六", "週日"]


def _now_taipei() -> str:
    now = datetime.now(ZoneInfo("Asia/Taipei"))
    return f"{now:%Y-%m-%d}（{_WEEKDAYS_ZH[now.weekday()]}）{now:%H:%M}"


async def _held_prompt_stream(released: asyncio.Event):
    """零則訊息、撐到本輪 ResultMessage 才結束的 prompt stream（resume 接 deferred tool call 用）。

    不產生 user message：不會為空訊息多跑一輪（避免第二個 ResultMessage）。
    但不能「立刻結束」：SDK ≥0.2.157 對一則都沒寫的 prompt stream 會立刻關 stdin
    （``stream_input`` 的 ``written == 0`` 分支），而 resume 後 CLI 還要經 control
    protocol 打 PreToolUse hook 與 in-process MCP tool —— stdin 一關就回
    ``tool_deferred_unavailable``，ask_user 永遠接不回去（2026-10-05 Nami 鬼打牆事故）。
    撐到 ResultMessage 到手再結束，等同舊版 ``wait_for_result_and_end_input`` 的語意；
    本輪若提前崩掉，SDK close() 會 cancel 這個 stream，不會懸住。
    """
    await released.wait()
    return
    yield  # pragma: no cover — 讓函式是 async generator


def _format_ask_user_question(tool_input: dict) -> str:
    """把 deferred ask_user 的 input 排成 Slack 提問 —— 與 legacy loop 的格式一字不差。"""
    text = str(tool_input.get("question", "")).strip()
    options = tool_input.get("options") or []
    if options:
        text += "\n\n" + "\n".join(f"  • {o}" for o in options)
    return text


def _make_ask_user_hook(answer: str | None, answer_box: dict):
    """PreToolUse hook for ``mcp__nami__ask_user``（S3 pause/resume 的核心）。

    S0-Q2 實測契約（findings 文件）：hook 回 defer → tool 不執行、進程結束
    （``stop_reason='tool_deferred'``，pending tool call 留在 session）；resume 後
    **同一個 tool call 重新觸發本 hook** —— 這次 allow，並把使用者回覆寫進
    in-process 的 ``answer_box`` 給 tool handler 讀（不經 CLI 往返 —— 模型
    自填欄位繞不過，schema 外欄位能否穿越 CLI 也不再是單點）。answer 只用
    一次：同一輪內模型再問（追問）就再 defer、再回 Slack。回覆文字帶當下
    時間 —— 跨日 resume 時 session 歷史裡的「今天」是凍結的，日期事實隨
    tool result 進 context，配合 system prompt 的日期權威條款生效。
    """
    state = {"answer": answer}

    async def hook(input_data: Any, tool_use_id: Any, context: Any) -> dict:
        pending = state["answer"]
        if pending is None:
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "defer",
                }
            }
        state["answer"] = None
        answer_box["value"] = f"（現在時間：{_now_taipei()}）使用者回覆：{pending}"
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "updatedInput": dict((input_data or {}).get("tool_input") or {}),
            }
        }

    return hook


# ── Tool definitions（stable, will be prompt-cached） ──────────────────

NAMI_TOOLS: list[dict] = [
    {
        "name": "create_project",
        "description": (
            "開一條新戰線（LifeOS Project — 長期推進的工作容器，ADR-068）。"
            "只建極簡 stub 檔，不建預設 task；任務之後用 create_task 掛入"
            "（帶 project 參數）。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "戰線名稱（繁體中文，去掉「建立」「幫我」等指令詞）",
                },
            },
            "required": ["name"],
        },
    },
    {
        "name": "create_task",
        "description": (
            "建立 Task 檔案。可以獨立存在，也可以 linked 到某個 project。"
            "當使用者說「提醒我」「下週要」「加個 task」等時使用。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "任務標題"},
                "scheduled": {
                    "type": "string",
                    "description": (
                        "排程日期時間 ISO 8601。"
                        "有時間就填 datetime（例：2026-04-23T15:00:00）；"
                        "只有日期就填 date（例：2026-04-23）。沒講就不填。"
                    ),
                },
                "priority": {
                    "type": "string",
                    "enum": ["high", "normal", "low"],
                    "description": "沒講就填 normal",
                },
                "project": {
                    "type": "string",
                    "description": "掛在哪個 project 的名稱（若有）",
                },
                "category": {
                    "type": "string",
                    "enum": ["work", "health", "growth", "misc"],
                    "description": (
                        "依任務內容判斷分類（只有 work 計入 🍅 統計）："
                        " work = 專案、寫作、開發、商業、工作相關任務；"
                        " health = 運動、睡眠、飲食、醫療；"
                        " growth = 閱讀、學習、課程、技能培養、個人成長；"
                        " misc = 雜務、行政、家事、不屬於以上三類的事項。"
                        " 使用者沒說就自行判斷，不要問。"
                    ),
                },
                "est_pomodoros": {
                    "type": "integer",
                    "description": "預估幾顆番茄（25 分鐘一顆），沒講就 4",
                },
                "notes": {"type": "string", "description": "備註"},
            },
            "required": ["title", "category"],
        },
    },
    {
        "name": "list_tasks",
        "description": "列出所有待辦 task（status=to-do / in-progress）。",
        "input_schema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "update_task",
        "description": (
            "修改現有 Task 的欄位（排程日期、優先級、狀態、預估番茄數）。"
            "當使用者說「改」「設」「調整日期」「把...改成」「完成了」「番茄設成」等時使用。"
            "若找不到 task，回傳錯誤讓 LLM 告知使用者。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "要修改的任務標題（用來搜尋，不需完全符合）",
                },
                "scheduled": {
                    "type": "string",
                    "description": (
                        "新的排程日期時間 ISO 8601。"
                        "有時間就填 datetime（例：2026-04-23T15:00:00）；"
                        "只有日期就填 date（例：2026-04-23）。"
                        "要清除排程就填空字串。"
                    ),
                },
                "priority": {
                    "type": "string",
                    "enum": ["high", "normal", "low"],
                    "description": "新的優先級",
                },
                "status": {
                    "type": "string",
                    "enum": ["to-do", "in-progress", "done"],
                    "description": "新的狀態",
                },
                "pomodoros": {
                    "type": "integer",
                    "description": "預估番茄數（pomodoro 數量，例如 4）",
                },
            },
            "required": ["title"],
        },
    },
    {
        "name": "delete_task",
        "description": (
            "刪除現有 Task 檔案（移到 vault 的 .trash/，救得回來）。兩步驟：先不帶 confirm_path "
            "呼叫，工具只回報找到的檔案、不會刪；用 ask_user 跟使用者確認後，再帶工具回報的 "
            "confirm_path 呼叫一次才會刪。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "要刪除的任務標題（用來搜尋，不需完全符合）",
                },
                "confirm_path": {
                    "type": "string",
                    "description": (
                        "使用者確認後才填：第一次呼叫時工具回報的檔案路徑，一字不差。"
                        "沒填或對不上就不會刪。"
                    ),
                },
            },
            "required": ["title"],
        },
    },
    {
        "name": "delete_project",
        "description": (
            "刪除 Project 檔案（移到 vault 的 .trash/，救得回來），可選擇一併刪除該 project "
            "下的所有 tasks。兩步驟：先不帶 confirm_path 呼叫，工具只列出會刪的檔案、不會刪；"
            "用 ask_user 跟使用者確認後，再帶工具回報的 confirm_path 呼叫一次才會刪。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "要刪除的 project 標題（用來搜尋）",
                },
                "include_tasks": {
                    "type": "boolean",
                    "description": "是否一併刪除該 project 下的所有 tasks（預設 true）",
                },
                "confirm_path": {
                    "type": "string",
                    "description": (
                        "使用者確認後才填：第一次呼叫時工具回報的 project 檔案路徑，一字不差。"
                        "沒填或對不上就不會刪。"
                    ),
                },
            },
            "required": ["title"],
        },
    },
    {
        "name": "create_calendar_event",
        "description": (
            "建立 Google Calendar 事件，預設同時建立對應的 Obsidian Task"
            "（方便在 Tasks view 看到）。預設會先檢查時段衝突，若有重疊事件"
            "會回傳衝突資訊（不建立）— 此時用 ask_user 問使用者要改時段還是"
            "覆蓋。使用者確認要覆蓋時用 force=true 再呼叫一次。"
            "LifeOS 慣例：排程 = task + calendar 成對，also_create_task 一律保持預設 true；"
            "false 僅限使用者明確說『不用建 task』或純紀念性事件（婚禮、生日）——"
            "不可因撞名、圖方便、或沿用對話歷史的舊做法自行改用。"
            "適用於「排會議」「排行程」「XX 點跟 XX 開會」等需求。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "事件標題"},
                "start": {
                    "type": "string",
                    "description": (
                        "開始時間 ISO 8601 本地時間（例：2026-04-25T15:00:00），"
                        "時區會自動套用 Asia/Taipei。"
                    ),
                },
                "end": {
                    "type": "string",
                    "description": "結束時間 ISO 8601（同 start 格式）",
                },
                "description": {"type": "string", "description": "事件描述（可選）"},
                "force": {
                    "type": "boolean",
                    "description": "跳過衝突偵測強制建立，預設 false",
                },
                "also_create_task": {
                    "type": "boolean",
                    "description": (
                        "是否同時建立對應 Task（預設 true，一律保持預設）。"
                        "false 僅限使用者明確說不要 task、或純紀念性事件（婚禮、生日）。"
                    ),
                },
                "project": {
                    "type": "string",
                    "description": (
                        "這個事件的工作掛在哪個 project（若有）——與 create_task 的 project "
                        "同名同義，帶了才會寫入任務的專案歸屬（檔名前綴 + projects 連結）。"
                    ),
                },
                "category": {
                    "type": "string",
                    "enum": ["work", "health", "growth", "misc"],
                    "description": (
                        "依事件內容判斷分類，寫進一併建立的 Task（只有 work 計入 🍅 統計）："
                        " work = 專案、寫作、開發、商業、工作相關；"
                        " health = 運動、睡眠、飲食、醫療；"
                        " growth = 閱讀、學習、課程、技能培養、個人成長；"
                        " misc = 雜務、行政、家事、不屬於以上三類的事項。"
                        " 使用者沒說就自行判斷，不要問。"
                        "純事件（also_create_task=false）也照填即可。"
                    ),
                },
            },
            "required": ["title", "start", "end", "category"],
        },
    },
    {
        "name": "schedule_podcast_recording",
        "description": (
            "排修修自己的 Podcast（不正常人類研究所）跟來賓的訪談錄音時段。一次做完三件事："
            "① 建立 Podcast 專案「【Pod】{來賓}」並套 Podcast 樣板，開好三個任務"
            "（訪綱撰寫／節目錄製／後製與上架）；② 把錄音時段排進「節目錄製」那個任務；"
            "③ 推到 Google 行事曆。專案已存在就沿用、不重建。"
            "排 Podcast 錄音一律用這個工具，**不要**用 create_calendar_event"
            "（那會多出一個跟「節目錄製」重複的任務、也不會建專案）。"
            "只用在修修當主持人、來賓上他的節目；修修是受訪者（上別人的節目、接受採訪）"
            "就用 create_calendar_event。分不出來就先 ask_user。"
            "時段衝突時什麼都不會建立，會回傳衝突資訊——用 ask_user 問船長要改時段還是覆蓋，"
            "同意覆蓋再帶 force=true 重試。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "guest": {
                    "type": "string",
                    "description": (
                        "來賓名字（例：程世嘉）。專案會叫「【Pod】{guest}」，"
                        "不要自己加【Pod】前綴。"
                    ),
                },
                "start": {
                    "type": "string",
                    "description": (
                        "錄音開始時間 ISO 8601 本地時間（例：2026-12-10T14:00:00），"
                        "時區會自動套用 Asia/Taipei。"
                    ),
                },
                "end": {
                    "type": "string",
                    "description": "錄音結束時間（同 start 格式）。沒講時長就預設 2 小時。",
                },
                "description": {
                    "type": "string",
                    "description": "行事曆事件描述（可選）：地點、線上會議連結、聯絡方式等",
                },
                "force": {
                    "type": "boolean",
                    "description": "跳過衝突偵測強制排入，預設 false",
                },
            },
            "required": ["guest", "start", "end"],
        },
    },
    {
        "name": "list_calendar_events",
        "description": ("列出 Google Calendar 事件。用於「查今天行程」「這週有什麼」等需求。"),
        "input_schema": {
            "type": "object",
            "properties": {
                "range": {
                    "type": "string",
                    "enum": ["today", "tomorrow", "this_week", "next_week", "custom"],
                    "description": "時段範圍",
                },
                "time_min": {
                    "type": "string",
                    "description": "range=custom 時的起始日期（ISO 8601，含時間）",
                },
                "time_max": {
                    "type": "string",
                    "description": "range=custom 時的結束日期（ISO 8601）",
                },
            },
            "required": ["range"],
        },
    },
    {
        "name": "update_calendar_event",
        "description": (
            "修改現有 Calendar 事件。by title 模糊搜尋；沒給 date 時搜尋過去 7 天～未來 90 天。"
            "**遠期事件（>90 天）或同名週期事件（如每週『正課拍攝』）務必一併提供 date "
            "（YYYY-MM-DD）以精準定位該天那一筆**，否則只會回最早一筆、可能改錯。"
            "若改動時段，會再次檢查衝突（同 create 行為）。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "要修改的事件現有標題（模糊搜尋）",
                },
                "date": {
                    "type": "string",
                    "description": "目標事件日期 YYYY-MM-DD（可選但強烈建議；定位遠期/同名事件）",
                },
                "new_title": {"type": "string", "description": "新標題（可選）"},
                "start": {"type": "string", "description": "新開始時間（可選）"},
                "end": {"type": "string", "description": "新結束時間（可選）"},
                "description": {"type": "string", "description": "新描述（可選）"},
                "force": {
                    "type": "boolean",
                    "description": "改時段時跳過衝突偵測，預設 false",
                },
            },
            "required": ["title"],
        },
    },
    {
        "name": "schedule_task_entry",
        "description": (
            "把一個『已存在的 Task』排進某天的時段（或整天），寫進該 task 的 plan[] 並推到 "
            "Google Calendar（ADR-041 多事件模型）。**專用於 Bridge 偵測到時段衝突、在 Slack "
            "請使用者改時段的情境**：使用者選了新時間就用這個工具排入；使用者說『強制 / 就原時段』"
            "就 force=true 排回原時段。這是排『既有 task』，不是建新事件——別用 "
            "create_calendar_event（會撞名 / 產生孤兒）。task_slug 是 task 檔名（不含 .md），"
            "Bridge 的衝突訊息裡會附上。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "task_slug": {"type": "string", "description": "task 檔名（不含 .md）"},
                "date": {"type": "string", "description": "日期 YYYY-MM-DD"},
                "time": {
                    "type": "string",
                    "description": "時間 HH:MM；留空＝整天事件（all-day）",
                },
                "pomodoros": {
                    "type": "integer",
                    "description": "番茄數（1🍅=30 分）；留空＝沿用 task 的預估🍅",
                },
                "reason": {
                    "type": "string",
                    "description": "週末排程原因（排到週六/日時必填）",
                },
                "force": {
                    "type": "boolean",
                    "description": "與行事曆衝突時仍強制排入，預設 false",
                },
            },
            "required": ["task_slug", "date"],
        },
    },
    {
        "name": "delete_calendar_event",
        "description": (
            "刪除 Calendar 事件。**呼叫前必須先用 ask_user 列出要刪的事件請使用者確認。**"
            "by title 模糊搜尋；沒給 date 時搜尋過去 7 天～未來 90 天。"
            "**遠期事件（>90 天）或同名週期事件務必一併提供 date（YYYY-MM-DD）"
            "以精準定位該天那一筆**。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "要刪除的事件標題（模糊搜尋）"},
                "date": {
                    "type": "string",
                    "description": "目標事件日期 YYYY-MM-DD（可選但強烈建議；定位遠期/同名事件）",
                },
            },
            "required": ["title"],
        },
    },
    # ── Gmail tools ───────────────────────────────────────────────
    {
        "name": "list_gmail_unread",
        "description": (
            "列出 Gmail 信件（支援 Gmail search syntax）。"
            "掃信箱時固定呼叫兩次："
            "1) query='category:primary is:unread'（Primary 未讀，不含 Promotions/Social/Updates）"
            "2) query='label:Respond/Shosho older_than:1d'（超過 24 小時未處理的待回信）"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "Gmail search syntax。"
                        "掃 Primary 未讀用 'category:primary is:unread'；"
                        "掃超時待回信用 'label:Respond/Shosho older_than:1d'"
                    ),
                },
                "max_results": {
                    "type": "integer",
                    "description": "最多回傳幾封，預設 10，最多 20",
                },
            },
        },
    },
    {
        "name": "get_gmail_message",
        "description": (
            "取得單封 Gmail 信件的完整內容（含 body）。"
            "在 list_gmail_unread 後，使用者要求看某封信的完整內容，或你需要讀內文才能回覆時使用。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "message_id": {
                    "type": "string",
                    "description": "信件 ID（從 list_gmail_unread 取得）",
                },
            },
            "required": ["message_id"],
        },
    },
    {
        "name": "search_gmail_history",
        "description": (
            "搜尋 Gmail 全域歷史（含寄件備份）。"
            "報價時用來找自己過去寄過的類似報價信、合作信。"
            "建議 query 帶 'in:sent' 搜已寄出的信。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "Gmail search syntax。例：'in:sent 報價 YouTube'、"
                        "'in:sent subject:合作邀約'"
                    ),
                },
                "max_results": {
                    "type": "integer",
                    "description": "最多回傳幾封，預設 5",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "create_gmail_draft",
        "description": (
            "把撰寫好的信件存成 Gmail 草稿。"
            "草稿建立後，**在 Slack 貼出完整預覽（收件人 / 主旨 / 信件內容），"
            "附 Gmail 連結，告訴使用者確認後說「發」才發出**。"
            "若是回覆某封信，請傳入 thread_id 與 in_reply_to_message_id。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "to": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "收件人 email 列表",
                },
                "subject": {"type": "string", "description": "信件主旨"},
                "body": {"type": "string", "description": "信件正文（plain text）"},
                "thread_id": {
                    "type": "string",
                    "description": "若為回覆，帶入原信件的 thread_id",
                },
                "in_reply_to_message_id": {
                    "type": "string",
                    "description": "若為回覆，帶入原信件的 message_id（設 In-Reply-To header）",
                },
            },
            "required": ["to", "subject", "body"],
        },
    },
    {
        "name": "update_gmail_draft",
        "description": (
            "修改既有 Gmail 草稿（未提供的欄位保留原值）。"
            "使用者說「改第二段」「收件人換成 X」等時使用。"
            "修改後同樣在 Slack 貼出新版完整預覽。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "draft_id": {
                    "type": "string",
                    "description": "要修改的草稿 ID（從 create_gmail_draft 取得）",
                },
                "to": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "新的收件人列表（可選）",
                },
                "subject": {"type": "string", "description": "新的主旨（可選）"},
                "body": {"type": "string", "description": "新的信件正文（可選）"},
            },
            "required": ["draft_id"],
        },
    },
    {
        "name": "send_gmail_draft",
        "description": (
            "發送既有 Gmail 草稿。"
            "**只有在使用者明確說「發」「發出去」「確認」「OK 發」之後才呼叫。**"
            "發送後回報已寄出。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "draft_id": {
                    "type": "string",
                    "description": "要發送的草稿 ID",
                },
            },
            "required": ["draft_id"],
        },
    },
    # ── / Gmail tools ─────────────────────────────────────────────
    # ── Vault note tools ──────────────────────────────────────────
    {
        "name": "write_vault_note",
        "description": (
            "把自由格式的 markdown 筆記寫入 vault"
            "（Nami 專屬筆記區 AgentOutputs/nami/notes/，ADR-028）。"
            "用途：整理交付物（sales kit、會議摘要、研究整理），"
            "或你覺得值得留底給使用者的資料。"
            "寫入前若路徑可能已存在，先用 read_vault_note 確認，避免意外覆寫。"
            "**不要**用這個工具寫 Project/Task、KB/Wiki、Journals——那些有專屬工具或不該碰。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "relative_path": {
                    "type": "string",
                    "description": (
                        "vault-relative 路徑，必須在 AgentOutputs/nami/notes/ 底下，"
                        "例：'AgentOutputs/nami/notes/sales-kit-2026-04.md'"
                    ),
                },
                "title": {
                    "type": "string",
                    "description": "note 標題（放進 frontmatter）",
                },
                "body": {
                    "type": "string",
                    "description": "markdown 內文（繁體中文）",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可選 tags，例：['sales-kit', 'quotes']",
                },
                "overwrite": {
                    "type": "boolean",
                    "description": "既有檔案是否覆寫，預設 false（防誤覆寫）",
                },
            },
            "required": ["relative_path", "title", "body"],
        },
    },
    {
        "name": "read_vault_note",
        "description": (
            "讀取 vault 內已存在的筆記。"
            "用途：寫入前確認是否已有同路徑檔案、或翻舊筆記查閱內容。"
            "可讀取 AgentOutputs/nami/notes/、Projects/、TaskNotes/Tasks/ 底下的檔案。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "relative_path": {
                    "type": "string",
                    "description": (
                        "vault-relative 路徑，例：'AgentOutputs/nami/notes/sales-kit-2026-04.md'"
                    ),
                },
            },
            "required": ["relative_path"],
        },
    },
    {
        "name": "list_vault_notes",
        "description": (
            "列出 vault 內某資料夾下的筆記清單。"
            "用途：查看已有哪些 note、避免重複寫入。"
            "預設列 AgentOutputs/nami/notes/，也可指定 Projects/ 或 TaskNotes/Tasks/。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "relative_dir": {
                    "type": "string",
                    "description": "vault-relative 資料夾路徑，預設 'AgentOutputs/nami/notes/'",
                },
            },
            "required": [],
        },
    },
    # ── / Vault note tools ────────────────────────────────────────
    # ── Web research tools ────────────────────────────────────────
    {
        "name": "web_search",
        "description": (
            "搜尋網路上的資訊，回傳 title + URL + 摘要的候選清單。"
            "做研究報告時先用這個廣撒網，再用 fetch_url 深讀最相關的幾個來源。"
            "一次搜尋只用一個角度；需要多角度時分多次呼叫。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "搜尋關鍵字（可中英混用）",
                },
                "num_results": {
                    "type": "integer",
                    "description": "候選數量，預設 10，上限 20",
                    "default": 10,
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "fetch_url",
        "description": (
            "抓取指定 URL 的主要內文（已去除導覽列、廣告、無關 boilerplate）。"
            "用在 web_search 之後，深讀 3–6 個最相關的來源。"
            "不要一次 fetch 超過 6 個 URL——先判斷相關性再決定讀哪幾個。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "完整 URL（https://...）",
                },
            },
            "required": ["url"],
        },
    },
    {
        "name": "pubmed_lookup",
        "description": (
            "查 PubMed 醫學文獻資料庫，回傳前 N 篇文獻的標題 + 作者 + 期刊 + 年份 + DOI + "
            "PMID URL。比 web_search 快又準（直接資料庫查詢，無 SEO 噪音），適合快速 "
            "evidence lookup：「最近有沒有 X 的 RCT？」「Y 跟 Z 的關聯文獻有哪些？」。"
            "查英文（PubMed 索引語言）。需要深讀全文時，回傳結果裡的 PMID 可丟給 Robin 的 "
            "pubmed-to-reader pipeline 拿雙語版。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "PubMed 查詢字串（英文）。可用 boolean operators 與 MeSH 標籤，"
                        '例：``"intermittent fasting" AND insulin resistance``。'
                    ),
                },
                "max_results": {
                    "type": "integer",
                    "description": "回傳筆數，預設 5，上限 20。",
                    "default": 5,
                },
                "since_year": {
                    "type": "integer",
                    "description": "只看這年（含）之後發表的文獻，例：2024。沒講就不限。",
                },
            },
            "required": ["query"],
        },
    },
    # ── / Web research tools ──────────────────────────────────────
    # ── Academic / Media research tools ──────────────────────────
    {
        "name": "arxiv_lookup",
        "description": (
            "查 arXiv 學術論文資料庫，回傳前 N 篇文獻的標題 + 作者 + 摘要 + "
            "分類 + abs URL + PDF URL。比 web_search 快又準，"
            "適合長壽 / 營養 / 睡眠 / AI 等學術主題的 evidence lookup："
            "「最近 cs.AI / q-bio 有沒有 X 的 paper」「Y 跟 Z 的 arXiv 文獻有哪些」。"
            "查英文（arXiv 索引語言）。需要引用關係（誰引用了它、它引用了誰、"
            "influential citation count）時改用 arxiv_citations。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "arXiv 查詢字串（英文）。可用 ``ti:`` / ``au:`` / ``cat:`` prefix "
                        '與 boolean operators，例：``"intermittent fasting" AND cat:q-bio``。'
                    ),
                },
                "max_results": {
                    "type": "integer",
                    "description": "回傳筆數，預設 5，上限 20。",
                    "default": 5,
                },
                "sort_by": {
                    "type": "string",
                    "enum": ["relevance", "submittedDate", "lastUpdatedDate"],
                    "description": "排序方式。預設 relevance；要找最新發表用 submittedDate。",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "arxiv_citations",
        "description": (
            "查一篇 arXiv paper 的引用關係（Semantic Scholar API）。"
            "回傳 paper 本身的 citation count / influential citation count / "
            "open access 狀態 + 引用此 paper 的文獻清單（citing）+ 此 paper 引用的"
            "文獻清單（references）。適合評估某篇 paper 的影響力、或找延伸閱讀。"
            "**只在船長要 evaluate 某篇特定 arXiv paper 的影響力 / 找相關文獻時用**，"
            "不是每次 arxiv_lookup 都要跟著呼叫。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "arxiv_id": {
                    "type": "string",
                    "description": (
                        "arXiv ID，例：``2402.03300`` 或 ``2402.03300v1``。"
                        "從 arxiv_lookup 的結果取得，或船長直接給。"
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": "citing / references 各回傳幾筆，預設 10，上限 20。",
                    "default": 10,
                },
            },
            "required": ["arxiv_id"],
        },
    },
    {
        "name": "youtube_transcript",
        "description": (
            "抓 YouTube 影片字幕，回傳 plain text 或帶時間戳的版本。"
            "適合：船長丟一個 YouTube URL 想要摘要 / 整理 chapters / 找 quote。"
            "**不要自動把整個 transcript 直接貼給船長**——拿到後做摘要、提取章節、"
            "或挑 quote 再回報。預設繁中字幕優先，無繁中時 fallback 英文，"
            "都沒有再退到任何可用語言。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "url_or_id": {
                    "type": "string",
                    "description": (
                        "YouTube URL（watch / youtu.be / shorts / live / embed 任一種）"
                        "或 11 碼 video id。"
                    ),
                },
                "with_timestamps": {
                    "type": "boolean",
                    "description": (
                        "是否回傳帶時間戳格式（``[mm:ss] text``）。"
                        "要做 chapters / quote pickup 時設 true；"
                        "純摘要設 false。預設 false。"
                    ),
                    "default": False,
                },
            },
            "required": ["url_or_id"],
        },
    },
    # ── / Academic / Media research tools ─────────────────────────
    {
        "name": "ask_zoro",
        "description": (
            "把超出你能力的 social listening / trend / KOL / 關鍵字熱度類 query 委託給 "
            "Zoro（劍士，情報偵察）。Zoro 能做：\n"
            "- trend_check: Google Trends — 看一個關鍵字的 3 個月趨勢方向（rising/"
            "declining/stable）+ 相關熱搜 + 上升搜尋。快（<10s）。\n"
            "- social_listening: Reddit 健康類 subreddit (r/longevity, r/biohacking, "
            "r/nutrition, r/sleep 等) 24-48h 內 hot post 列表。快（<10s）。\n"
            "- keyword_research: 中英雙語完整關鍵字研究（Trends + Reddit + YouTube + "
            "Twitter + autocomplete + LLM 合成標題建議）。慢（30-60s）。\n"
            "**何時用**：船長問「最近社群熱議」「XX 在 Reddit 紅嗎」「XX 趨勢如何」"
            "「想知道 XX 的關鍵字機會」。\n"
            "**何時不用**：一般 web search / 新聞報導 / 學術研究——你自己用 web_search/"
            "pubmed_lookup 即可，不要繞道 Zoro。\n"
            "**收到結果後**：用你自己的 Nami 口吻 paraphrase 給船長，不要照貼 Zoro "
            "結構化原文（船長看到的是你不是 Zoro）。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "要問 Zoro 的內容（中英皆可，保留原始問題語意）",
                },
                "capability": {
                    "type": "string",
                    "enum": ["trend_check", "social_listening", "keyword_research"],
                    "description": (
                        "trend_check = Google Trends 趨勢方向（快）；"
                        "social_listening = Reddit 健康類熱門 post（快）；"
                        "keyword_research = 完整關鍵字研究全套（慢，30-60s）"
                    ),
                },
            },
            "required": ["query", "capability"],
        },
    },
    {
        "name": "ask_user",
        "description": (
            "當必要資訊缺失時向使用者問一個澄清問題。"
            "使用者回覆後你會繼續接力完成任務。一次只問一個最關鍵的缺項。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "question": {
                    "type": "string",
                    "description": "給使用者的簡潔問題（繁中）",
                },
                "options": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": ("可選項（若適用），例如 ['youtube', 'blog', 'research']"),
                },
            },
            "required": ["question"],
        },
    },
]


# ── Helper: message / content block serialization ─────────────────────


def _content_blocks_to_dicts(blocks: list[Any]) -> list[dict]:
    """將 Claude response content blocks（SDK 物件）轉為可存入 state 的 dict。"""
    result: list[dict] = []
    for block in blocks:
        btype = getattr(block, "type", None)
        if btype == "text":
            result.append({"type": "text", "text": block.text})
        elif btype == "tool_use":
            result.append(
                {
                    "type": "tool_use",
                    "id": block.id,
                    "name": block.name,
                    "input": block.input,
                }
            )
        elif btype == "thinking":
            # Thinking blocks 在 tool-use 續輪時必須保留（否則 Claude 會困惑）
            result.append({"type": "thinking", "thinking": block.thinking})
    return result


def _extract_text(content_dicts: list[dict]) -> str:
    """從 content dicts 抽出可顯示給使用者的純文字。"""
    parts = [b["text"] for b in content_dicts if b.get("type") == "text"]
    return "\n".join(p.strip() for p in parts if p and p.strip())


# ── Handler ──────────────────────────────────────────────────────────


@dataclass
class _ToolOutcome:
    """Tool 執行的結果（給 LLM 看的字串 + 可選的事件 payload）。"""

    content: str
    is_error: bool = False
    event: dict | None = None


class NamiHandler(BaseHandler):
    """Nami：LLM agent loop handler。"""

    agent_name = "nami"
    supported_intents = ["create_task", "list_tasks", "create_project", "general"]

    def handle(self, intent: str, text: str, user_id: str) -> HandlerResponse:
        set_current_agent("nami")
        parts = [*_build_context_preamble(user_id), text]
        if _use_agent_sdk():
            return self._run_loop_sdk("\n\n".join(parts), user_id)
        messages: list[dict] = [{"role": "user", "content": "\n\n".join(parts)}]
        return self._run_loop(messages, user_id)

    def continue_flow(
        self,
        flow_name: str,
        state: dict,
        text: str,
        user_id: str,
    ) -> HandlerResponse:
        set_current_agent("nami")
        if flow_name != NAMI_AGENT_FLOW:
            return super().continue_flow(flow_name, state, text, user_id)

        if state.get("sdk"):
            return self._continue_sdk(state, text, user_id)

        messages = state.get("messages", [])
        pending_id = state.get("pending_tool_use_id")
        if not messages:
            return HandlerResponse(text="流程狀態異常，已重置。請重新開始。")

        # 續談可能跨日（thread idle timeout 24h）——把 messages[0] 的日期／記憶
        # 換成當下的值，否則模型讀到的「今天」是這個 thread 開場那天。
        messages = _refresh_context_preamble(list(messages), user_id)
        if pending_id:
            # 有 pending ask_user：把使用者回覆當成 tool_result 塞回 loop
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": pending_id,
                            "content": text,
                        }
                    ],
                }
            )
        else:
            # 後續問題（task 建完後繼續問）：直接 append 新 user message
            messages.append({"role": "user", "content": text})
        return self._run_loop(messages, user_id)

    # ── Agent loop ────────────────────────────────────────────────

    def _run_loop(self, messages: list[dict], user_id: str) -> HandlerResponse:
        try:
            system_prompt = load_prompt("nami", "agent_system")
        except FileNotFoundError:
            logger.error("agent_system prompt missing — fallback to minimal system")
            system_prompt = "你是 Nami，修修的 LifeOS 任務助手。用繁體中文。"

        for _ in range(_MAX_ITERS):
            response = ask_with_tools(
                messages=messages,
                tools=NAMI_TOOLS,
                system=system_prompt,
                task=_MODEL_TASK,
                max_tokens=8192,
            )

            stop_reason = response.stop_reason
            content_dicts = _content_blocks_to_dicts(response.content)

            if stop_reason == "end_turn":
                text = _extract_text(content_dicts) or "完成。"
                # 把 assistant 回覆存進 messages，讓 thread 保持存活接受後續問題
                messages.append({"role": "assistant", "content": content_dicts})
                # 背景抽取記憶（Phase 2）。失敗不影響主流程。
                try:
                    extract_in_background(agent="nami", user_id=user_id, messages=messages)
                except Exception as e:
                    logger.warning(f"Failed to spawn memory extractor: {e}")
                return HandlerResponse(
                    text=text,
                    continuation=Continuation(
                        flow_name=NAMI_AGENT_FLOW,
                        state={"messages": messages, "pending_tool_use_id": None},
                    ),
                )

            if stop_reason != "tool_use":
                logger.warning(f"Unexpected stop_reason: {stop_reason}")
                text = _extract_text(content_dicts) or "流程異常，已中止。"
                return HandlerResponse(text=text)

            # 把 assistant 的完整回覆（含 tool_use blocks）append
            messages.append({"role": "assistant", "content": content_dicts})

            tool_uses = [b for b in content_dicts if b.get("type") == "tool_use"]
            if not tool_uses:
                # stop_reason=tool_use 但沒 tool_use block — 保底結束
                text = _extract_text(content_dicts) or "完成。"
                return HandlerResponse(text=text)

            tool_results: list[dict] = []
            for tu in tool_uses:
                name = tu["name"]
                tool_id = tu["id"]
                tool_input = tu["input"]

                if name == "ask_user":
                    # 特殊：pause loop，丟問題回使用者，等下一輪
                    question = str(tool_input.get("question", "")).strip()
                    options = tool_input.get("options") or []
                    text = question
                    if options:
                        text += "\n\n" + "\n".join(f"  • {o}" for o in options)

                    return HandlerResponse(
                        text=text,
                        continuation=Continuation(
                            flow_name=NAMI_AGENT_FLOW,
                            state={
                                "messages": messages,
                                "pending_tool_use_id": tool_id,
                            },
                        ),
                    )

                outcome = self._execute_tool(name, tool_input)
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": tool_id,
                        "content": outcome.content,
                        "is_error": outcome.is_error,
                    }
                )
                if outcome.event and not outcome.is_error:
                    emit("nami", outcome.event["name"], outcome.event["payload"])
                    kb_log("nami", outcome.event["name"], outcome.event.get("log", ""))

            messages.append({"role": "user", "content": tool_results})

        logger.warning(f"Agent loop hit max iters ({_MAX_ITERS}) without end_turn")
        return HandlerResponse(text="已達最大迴圈次數，請重新下指令。")

    # ── Agent SDK loop（S2）──────────────────────────────────────

    def _continue_sdk(self, state: dict, text: str, user_id: str) -> HandlerResponse:
        """SDK 路徑的 thread 續談（S3）：session resume 取代整份 messages。"""
        if not _use_agent_sdk():
            # S5 回滾旗標要蓋到飛行中的 SDK conversation —— 關掉後不准繼續走
            # SDK 路徑（PR #1121 review m6）
            return HandlerResponse(text="系統路徑已切換，這個流程已重置。請重新下指令。")
        session_id = state.get("session_id")
        if not session_id:
            return HandlerResponse(text="流程狀態異常，已重置。請重新開始。")
        if state.get("pending_tool_use_id"):
            # 使用者在回答 pending 的 ask_user：回覆經 PreToolUse hook 寫進
            # answer_box；resume 接 deferred tool call 不需要新 user message
            # （_arun_loop_sdk 對 answer 路徑用空 prompt stream）
            return self._run_loop_sdk("", user_id, resume_session=session_id, answer=text)
        # thread 內一般續談：新訊息當 prompt resume。重注日期 —— session 歷史
        # 裡的「今天」凍在開場那天（legacy _refresh_context_preamble 的對應解）
        return self._run_loop_sdk(
            f"（現在時間：{_now_taipei()}）\n\n{text}",
            user_id,
            resume_session=session_id,
        )

    def _run_loop_sdk(
        self,
        user_text: str,
        user_id: str,
        *,
        resume_session: str | None = None,
        answer: str | None = None,
    ) -> HandlerResponse:
        """Agent SDK 路徑：`query()` 跑一輪（tool 執行在 in-process MCP server）。

        ask_user 走 PreToolUse defer（S3）：模型提問 → defer 結束進程、問題回
        Slack → 使用者回覆 → ``resume_session`` + ``answer`` 接回原 session。
        """
        try:
            system_prompt = load_prompt("nami", "agent_system")
        except FileNotFoundError:
            logger.error("agent_system prompt missing — fallback to minimal system")
            system_prompt = "你是 Nami，修修的 LifeOS 任務助手。用繁體中文。"
        # M2：ask_user 與其他工具同輪並發時 defer 會被忽略（S0 限制 1）；
        # M3：resume 時 session 歷史開場的「今日資訊」是凍結的，日期權威要讓位。
        system_prompt += (
            "\n\n（Agent SDK 模式注意：1) ask_user 必須單獨一輪呼叫，"
            "不可與其他工具同輪並發；2) 對話中出現「（現在時間：…）」時，"
            "以該時間為唯一日期權威，忽略歷史開場「今日資訊」區塊的過期內容。）"
        )
        if not os.environ.get(_SDK_AUTO_MEMORY_ENV):
            # 裁決 1b：「S2 必須明確設定，不可留預設 —— 留預設就是選了分裂」
            logger.warning(
                "%s=1 但 %s 未設 — auto memory 落 machine-local 預設，只該在本機測試發生",
                _SDK_FLAG_ENV,
                _SDK_AUTO_MEMORY_ENV,
            )
        try:
            return asyncio.run(
                self._arun_loop_sdk(
                    user_text,
                    system_prompt,
                    user_id,
                    resume_session=resume_session,
                    answer=answer,
                )
            )
        except Exception:
            # stream 內的例外在 _arun_loop_sdk 就地處理；走到這裡是 options 組裝
            # 或 loop 啟動層炸掉。raw 內文只進 log，不進 Slack。
            logger.exception("Agent SDK loop failed outside stream")
            return HandlerResponse(text="Nami 執行失敗，請稍後再試。（細節已記錄在 log）")

    async def _arun_loop_sdk(
        self,
        user_text: str,
        system_prompt: str,
        user_id: str,
        *,
        resume_session: str | None = None,
        answer: str | None = None,
    ) -> HandlerResponse:
        # 模組層互相 import 會循環（nami_tools import 本模組拿 NAMI_TOOLS/handler）
        from gateway.handlers.nami_tools import build_nami_server  # noqa: PLC0415

        # hook（allow 時寫入）與 ask_user tool handler（讀取後清空）之間的
        # per-run in-process 通道 —— 使用者回覆不經 CLI 往返（review M1/M2）
        answer_box: dict[str, str | None] = {"value": None}
        options = ClaudeAgentOptions(
            model=get_model(agent="nami", task=_MODEL_TASK),
            system_prompt=system_prompt,
            tools=[],  # 安全紅線：移除全部內建工具（S0-Q1 實測背書，findings 文件）
            mcp_servers={
                "nami": build_nami_server(self, include_ask_user=True, answer_box=answer_box)
            },
            allowed_tools=[f"mcp__nami__{spec['name']}" for spec in NAMI_TOOLS],
            max_turns=_MAX_ITERS,
            max_budget_usd=_sdk_budget_usd(),
            setting_sources=[],  # None 會載入全部本機設定（S0-Q1 附帶發現）——明確給空
            skills=_sdk_skills(),
            settings=_sdk_settings(),
            env=_sdk_auth_env(),  # 訂閱認證覆寫（未設 token 時是空 dict = 零改變）
            resume=resume_session,
            hooks={
                "PreToolUse": [
                    HookMatcher(
                        matcher="mcp__nami__ask_user",
                        hooks=[_make_ask_user_hook(answer, answer_box)],
                    )
                ]
            },
        )

        # answer 路徑（回答 pending ask_user）不需要新 user message：給零則訊息、
        # 撐到 ResultMessage 才結束的 prompt stream，SDK 直接 resume pending tool
        # call，不會為空訊息多跑一輪。其餘路徑用字串 prompt。
        released = asyncio.Event()
        prompt: Any = _held_prompt_stream(released) if answer is not None else user_text

        # SDK 對 error result 的形狀是「先 yield ResultMessage 再 raise」——
        # 所以 ResultMessage 到手當下就 log（失敗的 run 也要留 cost/session 痕跡），
        # 例外就地攔下來，終態統一在 loop 後分支。
        # 取第一個 ResultMessage 為本輪終態，但**不 break、drain 到自然結束**：
        # break 會把 SDK 子進程的清理丟給 GC/loop teardown 賭局，CLI 進程
        # （~100MB）可能掛到 gateway 結束才被收（PR #1121 review B1）。
        result_msg: ResultMessage | None = None
        stream_error: Exception | None = None
        try:
            async with aclosing(query(prompt=prompt, options=options)) as stream:
                async for message in stream:
                    log_sdk_message("nami", message)  # ADR-070 S0 取證：只記 log
                    if isinstance(message, ResultMessage) and result_msg is None:
                        result_msg = message
                        released.set()  # 本輪終態到手，prompt stream 可以收、stdin 可以關
                        # per-call 粒度的成本記錄是 S4；先讓 session 級數字進 log 可查
                        logger.info(
                            "nami sdk result: session=%s subtype=%s turns=%s cost_usd=%s "
                            "terminal=%s is_error=%s models=%s",
                            message.session_id,
                            message.subtype,
                            message.num_turns,
                            message.total_cost_usd,
                            message.terminal_reason,
                            message.is_error,
                            # model 設的是簡稱 "sonnet"——實際跑哪個版本只有這裡看得到
                            sorted((message.model_usage or {}).keys()),
                        )
        except Exception as e:
            logger.exception("Agent SDK stream failed")
            log_sdk_exception("nami", e)  # ADR-070 S0 取證：只記 log
            stream_error = e
        finally:
            released.set()

        # ── 終態 1：resume 時 pending tool 接不上 —— 必須先於 defer 分支判斷 ──
        # 這個 error result 仍帶著原本那筆 deferred_tool_use：先判 defer 會把同一題
        # 原封不動貼回 Slack、pending 狀態續命，使用者怎麼回都鬼打牆（2026-10-05）
        if result_msg is not None and result_msg.stop_reason == "tool_deferred_unavailable":
            logger.warning("deferred tool unavailable on resume: session=%s", result_msg.session_id)
            return HandlerResponse(text="這個流程的狀態已失效，請重新下指令。")

        # ── 終態 2：ask_user 被 defer —— 問題回 Slack、session 掛起（S3）──
        if (
            result_msg is not None
            and result_msg.deferred_tool_use is not None
            and not result_msg.is_error
        ):
            deferred = result_msg.deferred_tool_use
            if deferred.name != "mcp__nami__ask_user":
                # 只有 ask_user 掛 defer hook，理論上到不了這裡
                logger.warning("unexpected deferred tool: %s", deferred.name)
            return HandlerResponse(
                text=_format_ask_user_question(deferred.input),
                continuation=Continuation(
                    flow_name=NAMI_AGENT_FLOW,
                    state={
                        "sdk": True,
                        "session_id": result_msg.session_id,
                        "pending_tool_use_id": deferred.id,
                    },
                ),
            )

        ok = result_msg is not None and result_msg.subtype == "success" and not result_msg.is_error
        if ok and stream_error is None:
            result_text = result_msg.result or ""
            # 背景抽取記憶（與 legacy 路徑同步）。失敗不影響主流程。
            # 註：SDK 路徑只給 extractor 首尾兩則（tool 往返在 session 內部拿不到）
            # —— 訊號比 legacy 貧化，是 S2 的已知取捨，S4 觀測時一併評估。
            try:
                extract_in_background(
                    agent="nami",
                    user_id=user_id,
                    messages=[
                        # answer 路徑 user_text 是空的 —— 用使用者的回覆，
                        # 不然這一輪的記憶抽取拿到空字串（review m7）
                        {"role": "user", "content": user_text or answer or ""},
                        {"role": "assistant", "content": result_text},
                    ],
                )
            except Exception as e:
                logger.warning(f"Failed to spawn memory extractor: {e}")
            # thread 續談靠 session resume 接手（S3）——與 legacy 一樣讓 thread 存活
            return HandlerResponse(
                text=result_text or "完成。",
                continuation=Continuation(
                    flow_name=NAMI_AGENT_FLOW,
                    state={
                        "sdk": True,
                        "session_id": result_msg.session_id,
                        "pending_tool_use_id": None,
                    },
                ),
            )

        # 非 success 終態：對外明確說失敗（不謊報「完成」、不洩 raw exception）
        subtype = result_msg.subtype if result_msg is not None else None
        logger.warning(
            "nami sdk loop ended without success: subtype=%s stream_error=%r", subtype, stream_error
        )
        if subtype == "error_max_turns":
            return HandlerResponse(text="已達最大迴圈次數，請重新下指令。")  # 對映 legacy 訊息
        if subtype == "error_max_budget_usd":
            return HandlerResponse(text="這次執行超出單次成本上限，已中止。請把指令拆小一點再下。")
        return HandlerResponse(text="Nami 執行失敗，請稍後再試。（細節已記錄在 log）")

    # ── Tool executors ───────────────────────────────────────────

    def _execute_tool(self, name: str, tool_input: dict) -> _ToolOutcome:
        try:
            if name == "create_project":
                return self._tool_create_project(tool_input)
            if name == "create_task":
                return self._tool_create_task(tool_input)
            if name == "update_task":
                return self._tool_update_task(tool_input)
            if name == "delete_task":
                return self._tool_delete_task(tool_input)
            if name == "delete_project":
                return self._tool_delete_project(tool_input)
            if name == "list_tasks":
                return self._tool_list_tasks()
            if name == "create_calendar_event":
                return self._tool_create_calendar_event(tool_input)
            if name == "schedule_podcast_recording":
                return self._tool_schedule_podcast_recording(tool_input)
            if name == "list_calendar_events":
                return self._tool_list_calendar_events(tool_input)
            if name == "update_calendar_event":
                return self._tool_update_calendar_event(tool_input)
            if name == "schedule_task_entry":
                return self._tool_schedule_task_entry(tool_input)
            if name == "delete_calendar_event":
                return self._tool_delete_calendar_event(tool_input)
            if name == "list_gmail_unread":
                return self._tool_list_gmail_unread(tool_input)
            if name == "get_gmail_message":
                return self._tool_get_gmail_message(tool_input)
            if name == "search_gmail_history":
                return self._tool_search_gmail_history(tool_input)
            if name == "create_gmail_draft":
                return self._tool_create_gmail_draft(tool_input)
            if name == "update_gmail_draft":
                return self._tool_update_gmail_draft(tool_input)
            if name == "send_gmail_draft":
                return self._tool_send_gmail_draft(tool_input)
            if name == "write_vault_note":
                return self._tool_write_vault_note(tool_input)
            if name == "read_vault_note":
                return self._tool_read_vault_note(tool_input)
            if name == "list_vault_notes":
                return self._tool_list_vault_notes(tool_input)
            if name == "web_search":
                return self._tool_web_search(tool_input)
            if name == "fetch_url":
                return self._tool_fetch_url(tool_input)
            if name == "pubmed_lookup":
                return self._tool_pubmed_lookup(tool_input)
            if name == "arxiv_lookup":
                return self._tool_arxiv_lookup(tool_input)
            if name == "arxiv_citations":
                return self._tool_arxiv_citations(tool_input)
            if name == "youtube_transcript":
                return self._tool_youtube_transcript(tool_input)
            if name == "ask_zoro":
                return self._tool_ask_zoro(tool_input)
            return _ToolOutcome(content=f"Unknown tool: {name}", is_error=True)
        except VaultRuleViolation as e:
            return _ToolOutcome(content=f"Vault 規則違反：{e}", is_error=True)
        except GoogleCalendarAuthError as e:
            return _ToolOutcome(
                content=f"Google Calendar 授權失效：{e}",
                is_error=True,
            )
        except GoogleGmailAuthError as e:
            return _ToolOutcome(
                content=f"Gmail 授權失效：{e}",
                is_error=True,
            )
        except Exception as e:
            logger.exception(f"Tool {name} failed")
            return _ToolOutcome(content=f"Tool {name} error: {e}", is_error=True)

    def _tool_create_project(self, input_: dict) -> _ToolOutcome:
        from shared.config import get_vault_path  # noqa: PLC0415
        from shared.project_index import ProjectError, create_project  # noqa: PLC0415

        name = str(input_.get("name", "")).strip()
        if not name:
            return _ToolOutcome(content="Missing required field: name", is_error=True)

        try:
            entry = create_project(get_vault_path(), name)
        except ProjectError as e:
            return _ToolOutcome(content=str(e), is_error=True)

        project_rel = f"Projects/{entry.name}.md"
        payload = {"title": entry.name, "project_path": project_rel}
        summary = (
            f"✅ 戰線建立成功\n  📄 {project_rel}\n  之後用 create_task 帶 project 參數掛任務。"
        )
        return _ToolOutcome(
            content=summary,
            event={"name": "project_created", "payload": payload, "log": entry.name},
        )

    def _tool_create_task(self, input_: dict) -> _ToolOutcome:
        title = str(input_.get("title", "")).strip()
        if not title:
            return _ToolOutcome(content="Missing task title", is_error=True)

        scheduled = input_.get("scheduled") or None
        priority = input_.get("priority") or "normal"
        project = (input_.get("project") or "").strip() or None
        category = input_.get("category") or "work"
        est = input_.get("est_pomodoros")
        notes = input_.get("notes", "")

        # Shared dual-write creator — the SAME path the web 新增任務 buttons use, so
        # chat + web produce identical files (filename prefix + projects: [[…]] when
        # linked; bare {title}.md when standalone). ADR-041 v3.
        from shared.config import get_vault_path
        from shared.project_writer import ProjectWriteError, create_task

        try:
            path_obj = create_task(
                vault_root=get_vault_path(),
                project_slug=project,
                task_name=title,
                estimated_pomodoros=int(est) if est else 4,
                priority=priority,
                category=category,
                scheduled=scheduled,
                notes=notes,
            )
        except ProjectWriteError as exc:
            return _ToolOutcome(content=f"建立 task 失敗：{exc}", is_error=True)

        # 有排程日期 → 投影到 Google 行事曆（全天事件）並把 event_id 連回 plan[]，儀表板
        # 立刻顯示「已連動」（修修 回饋 item 4「修未來」）。best-effort：行事曆掛了 / 壞日期
        # 只記 warning，不擋建任務（vault 為權威，calendar 是 D2）。
        if scheduled:
            self._project_scheduled_task(path_obj.stem, scheduled, title, est)

        path = f"{TASK_DIR}/{path_obj.name}"
        scheduled_info = f"（排程：{scheduled}）" if scheduled else ""
        project_info = f"（掛在 {project}）" if project else ""
        summary = f"✅ 已建立 task：{title}{scheduled_info}{project_info}"
        return _ToolOutcome(
            content=summary,
            event={
                "name": "task_created",
                "payload": {"title": title, "path": path, "scheduled": scheduled},
                "log": title,
            },
        )

    def _project_scheduled_task(self, slug: str, scheduled: str, title: str, est) -> None:
        """Project a scheduled task to an all-day Google Calendar event + link the
        event id back into ``plan[]`` (item 4 forward-fix). best-effort — never
        raises; the vault is authoritative and the calendar is D2. Reuses
        ``schedule_entry`` (find-or-create keyed ``{slug}@{date}``), so re-creating
        is idempotent and an event already made out-of-band gets linked, not dup'd."""
        from datetime import date as _date
        from datetime import datetime as _dt

        from shared import calendar_scheduler
        from shared.config import get_vault_path

        try:
            sched_date = _date.fromisoformat(str(scheduled)[:10])
        except (ValueError, TypeError):
            logger.warning(
                "scheduled task %s has unparseable date %r — skip projection", slug, scheduled
            )
            return
        try:
            calendar_scheduler.schedule_entry(
                get_vault_path(),
                slug,
                start=_dt.combine(sched_date, _dt.min.time()),
                pomodoros=int(est) if est else 4,
                title=title,
                all_day=True,
                # 週末日期 upsert_plan_entry 需要 reason；平日傳 None 免在 UI 留多餘理由。
                reason="Slack 排程（Nami）" if sched_date.weekday() >= 5 else None,
            )
        except Exception as exc:  # noqa: BLE001 — calendar best-effort, never block task creation
            logger.warning("calendar projection for scheduled task %s failed: %s", slug, exc)

    def _tool_list_tasks(self) -> _ToolOutcome:
        files = list_files(TASK_DIR)
        tasks = []
        for f in files:
            content = read_page(f"{TASK_DIR}/{f.name}")
            if not content:
                continue
            fm = _extract_frontmatter(content)
            if fm.get("status") in ("to-do", "todo", "doing", "in-progress"):
                tasks.append(
                    {
                        "title": fm.get("title", f.stem),
                        "scheduled": _plan_scheduled_display(fm),  # v3-D: from plan[]
                        "priority": fm.get("priority", "normal"),
                        "status": fm.get("status", "to-do"),
                    }
                )

        if not tasks:
            return _ToolOutcome(content="目前沒有待辦任務。")

        lines = []
        for t in tasks[:20]:
            icon = "🔴" if t["priority"] == "high" else "⚪"
            line = f"- {icon} {t['title']}"
            if t["scheduled"]:
                line += f" ({t['scheduled']})"
            if t["status"] in ("doing", "in-progress"):
                line += " [進行中]"
            lines.append(line)

        return _ToolOutcome(content=f"*待辦任務（{len(tasks)} 項）*\n" + "\n".join(lines))

    def _tool_delete_task(self, input_: dict) -> _ToolOutcome:
        title = str(input_.get("title", "")).strip()
        if not title:
            return _ToolOutcome(content="Missing task title", is_error=True)

        matches = self._delete_candidates(TASK_DIR, title)
        if not matches:
            return _ToolOutcome(
                content=f"找不到標題含「{title}」的 task。請用 list_tasks 確認標題。",
                is_error=True,
            )
        if len(matches) > 1:
            return _ambiguous_delete_outcome("task", title, matches)

        rel_path, fm = matches[0]
        matched_title = str(fm.get("title", title))
        if str(input_.get("confirm_path") or "").strip() != rel_path:
            return _ToolOutcome(
                content=(
                    f"還沒刪。找到的 task：{matched_title}（{rel_path}）。\n"
                    "請先用 ask_user 跟使用者確認要刪的是這一個，確認後帶 "
                    f"confirm_path={rel_path} 再呼叫一次 delete_task。"
                )
            )
        deleted = delete_page(rel_path)
        if not deleted:
            return _ToolOutcome(content=f"刪除失敗：檔案不存在（{rel_path}）", is_error=True)

        return _ToolOutcome(
            content=f"🗑️ 已刪除 task：{matched_title}（已移到 vault 的 .trash/，救得回來）",
            event={
                "name": "task_deleted",
                "payload": {"title": matched_title, "path": rel_path},
                "log": matched_title,
            },
        )

    def _tool_delete_project(self, input_: dict) -> _ToolOutcome:
        title = str(input_.get("title", "")).strip()
        if not title:
            return _ToolOutcome(content="Missing project title", is_error=True)

        include_tasks = input_.get("include_tasks", True)

        matches = self._delete_candidates(PROJECT_DIR, title, use_stem=True)
        if not matches:
            return _ToolOutcome(
                content=f"找不到標題含「{title}」的 project。",
                is_error=True,
            )
        if len(matches) > 1:
            return _ambiguous_delete_outcome("project", title, matches)

        proj_rel, proj_fm = matches[0]
        matched_title = str(proj_fm.get("title", title))
        member_tasks = self._find_tasks_by_project(matched_title) if include_tasks else []

        if str(input_.get("confirm_path") or "").strip() != proj_rel:
            task_lines = "".join(
                f"\n  - {task_fm.get('title', task_rel)}（{task_rel}）"
                for task_rel, task_fm in member_tasks
            )
            task_note = (
                f"\n會一併刪除 {len(member_tasks)} 個 task：{task_lines}"
                if member_tasks
                else "\n不會刪任何 task。"
            )
            return _ToolOutcome(
                content=(
                    f"還沒刪。找到的 project：{matched_title}（{proj_rel}）。{task_note}\n"
                    "請先用 ask_user 把上面要刪的檔案列給使用者確認，確認後帶 "
                    f"confirm_path={proj_rel} 再呼叫一次 delete_project。"
                )
            )

        deleted_tasks: list[str] = []
        for task_rel, task_fm in member_tasks:
            if delete_page(task_rel):
                deleted_tasks.append(str(task_fm.get("title", task_rel)))

        delete_page(proj_rel)

        task_summary = f"，含 {len(deleted_tasks)} 個 task" if deleted_tasks else ""
        summary = (
            f"🗑️ 已刪除 project：{matched_title}{task_summary}（已移到 vault 的 .trash/，救得回來）"
        )
        return _ToolOutcome(
            content=summary,
            event={
                "name": "project_deleted",
                "payload": {
                    "title": matched_title,
                    "path": proj_rel,
                    "deleted_tasks": deleted_tasks,
                },
                "log": matched_title,
            },
        )

    def _delete_candidates(
        self, directory: str, title: str, *, use_stem: bool = False
    ) -> list[tuple[str, dict]]:
        """刪除用的比對：列出所有標題對得上的檔案（不像 _find_* 只拿第一個）。

        有標題完全相同的就只留完全相同的；否則回傳全部子字串命中，交給呼叫端在
        多於一個時停下來問，而不是默默刪第一個。
        """
        query = title.strip().lower()
        hits: list[tuple[str, dict, str]] = []
        for f in list_files(directory):
            rel = f"{directory}/{f.name}"
            content = read_page(rel)
            if not content:
                continue
            fm = _extract_frontmatter(content)
            cand = fm.get("title", f.stem) if use_stem else fm.get("title")
            if _title_matches(query, cand):
                hits.append((rel, fm, str(cand).strip().lower()))
        exact = [(rel, fm) for rel, fm, cand in hits if cand == query]
        return exact or [(rel, fm) for rel, fm, _ in hits]

    def _find_project_by_title(self, title: str) -> tuple[str, dict] | None:
        """以 title 搜尋 project 檔案，回傳 (relative_path, frontmatter) 或 None。"""
        title_lower = title.lower()
        for f in list_files(PROJECT_DIR):
            rel = f"{PROJECT_DIR}/{f.name}"
            content = read_page(rel)
            if not content:
                continue
            fm = _extract_frontmatter(content)
            if _title_matches(title_lower, fm.get("title", f.stem)):
                return rel, fm
        return None

    def _find_tasks_by_project(self, project_title: str) -> list[tuple[str, dict]]:
        """找出所有 linked 到 project_title 的 task，回傳 [(rel_path, frontmatter)]。"""
        results: list[tuple[str, dict]] = []
        link = f"[[{project_title}]]"
        for f in list_files(TASK_DIR):
            rel = f"{TASK_DIR}/{f.name}"
            content = read_page(rel)
            if not content:
                continue
            fm = _extract_frontmatter(content)
            projects_field = fm.get("projects") or []
            if isinstance(projects_field, list) and link in projects_field:
                results.append((rel, fm))
            elif isinstance(projects_field, str) and link in projects_field:
                results.append((rel, fm))
        return results

    def _find_task_by_title(
        self, title: str, directory: str = TASK_DIR
    ) -> tuple[str, dict, str] | None:
        """以 title 搜尋 task 檔案，回傳 (relative_path, frontmatter, body) 或 None。"""
        return find_task_by_title(title, directory)

    def _find_task_by_calendar_id(self, event_id: str) -> tuple[str, dict, str] | None:
        """以 calendar_event_id 搜尋 task 檔案，回傳 (relative_path, frontmatter, body) 或 None。
        v3-D：先比對 per-entry ``plan[]`` 的 calendar_event_id，再退回 legacy 的
        task 層級 calendar_event_id（v3-D 之前 Nami 建的事件仍是後者）。"""
        for f in list_files(TASK_DIR):
            rel = f"{TASK_DIR}/{f.name}"
            content = read_page(rel)
            if not content:
                continue
            fm = _extract_frontmatter(content)
            per_entry = any(e.get("calendar_event_id") == event_id for e in _plan_entries(fm))
            if per_entry or fm.get("calendar_event_id") == event_id:
                parts = content.split("---", 2)
                body = parts[2].strip() if len(parts) >= 3 else ""
                return rel, fm, body
        return None

    def _tool_update_task(self, input_: dict) -> _ToolOutcome:
        title = str(input_.get("title", "")).strip()
        if not title:
            return _ToolOutcome(content="Missing task title", is_error=True)

        found = self._find_task_by_title(title)
        if not found:
            return _ToolOutcome(
                content=f"找不到標題含「{title}」的 task。請用 list_tasks 確認標題。",
                is_error=True,
            )

        rel_path, fm, body = found
        matched_title = str(fm.get("title", title))

        updated_fields: list[str] = []
        if input_.get("scheduled") is not None:
            scheduled_val = input_["scheduled"]
            if scheduled_val == "":
                fm.pop("scheduled", None)
                updated_fields.append("scheduled 已清除")
            else:
                fm["scheduled"] = scheduled_val
                updated_fields.append(f"scheduled={scheduled_val}")
        if input_.get("priority") is not None:
            fm["priority"] = input_["priority"]
            updated_fields.append(f"priority={input_['priority']}")
        if input_.get("status") is not None:
            fm["status"] = input_["status"]
            updated_fields.append(f"status={input_['status']}")
        if input_.get("pomodoros") is not None:
            fm["pomodoros"] = int(input_["pomodoros"])
            updated_fields.append(f"pomodoros={input_['pomodoros']}")

        if not updated_fields:
            return _ToolOutcome(content="沒有指定要更新的欄位。", is_error=True)

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        fm["dateModified"] = now_iso
        fm = _stringify_fm_dates(fm)

        write_page(rel_path, fm, body)

        summary = f"✅ 已更新 task：{matched_title}（{', '.join(updated_fields)}）"
        return _ToolOutcome(
            content=summary,
            event={
                "name": "task_updated",
                "payload": {
                    "title": matched_title,
                    "path": rel_path,
                    "updated_fields": updated_fields,
                },
                "log": matched_title,
            },
        )

    # ── Calendar tool executors ──────────────────────────────────

    def _tool_schedule_task_entry(self, input_: dict) -> _ToolOutcome:
        """ADR-041 v3-F: schedule an EXISTING task's plan entry (timed block or all-day)
        via the shared calendar_scheduler — the tool Nami uses to act on 修修's reply
        when the Bridge escalated a clash to Slack. Distinct from create_calendar_event
        (which mints a NEW task and is orphan-guarded)."""
        from datetime import time as _time

        from shared import calendar_scheduler
        from shared.config import get_vault_path
        from shared.weekly_indexer import WeeklyIndexer
        from shared.weekly_writer import (
            TaskNotFoundError,
            WeekendReasonRequired,
            WeeklyWriteError,
        )

        slug = str(input_.get("task_slug", "")).strip()
        date_s = str(input_.get("date", "")).strip()
        time_s = str(input_.get("time", "")).strip()
        reason = str(input_.get("reason", "")).strip() or None
        force = bool(input_.get("force", False))
        if not slug or not date_s:
            return _ToolOutcome(content="Missing task_slug or date", is_error=True)
        try:
            d = datetime.strptime(date_s[:10], "%Y-%m-%d").date()
        except ValueError:
            return _ToolOutcome(content=f"日期格式無效（需 YYYY-MM-DD）：{date_s}", is_error=True)

        all_day = not time_s
        if all_day:
            start = datetime.combine(d, _time.min)
        else:
            m = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", time_s)
            if not m:
                return _ToolOutcome(content=f"時間格式無效（需 HH:MM）：{time_s}", is_error=True)
            start = datetime.combine(d, _time(int(m.group(1)), int(m.group(2))))

        vault = get_vault_path()
        task = WeeklyIndexer(vault).find_task(slug)
        if task is None:
            return _ToolOutcome(content=f"找不到 task：{slug}（task_slug 是檔名）", is_error=True)

        # 2026-08-10 事故：這條路沒有 create_calendar_event 的撞名分流（PR #1126）。
        # 找到的 task 若跟 Archive/ 裡「同一份」（dateCreated 相同）已完成的紀錄撞了，
        # 代表 Tasks/ 這份是歸檔沒清乾淨的殘留檔——繼續往上加 plan 只會再踩一次
        # 「vault sync 衝突、calendar 有 vault 沒有」的老問題（寫電子報事故 postmortem）。
        task_fm = _extract_frontmatter(read_page(f"{TASK_DIR}/{slug}.md") or "")
        task_created = task_fm.get("dateCreated")
        if task_created:
            archived = self._find_task_by_title(task.title, ARCHIVE_DIR)
            if archived is not None:
                archived_rel, archived_fm, _ = archived
                if archived_fm.get("dateCreated") == task_created:
                    suggestion = _dated_title_suggestion(
                        task.title, datetime.now(ZoneInfo("Asia/Taipei"))
                    )
                    return _ToolOutcome(
                        content=(
                            f"「{task.title}」（{slug}）跟 {archived_rel} 是同一份筆記"
                            "（歸檔沒清乾淨的殘留，dateCreated 相同），不能再往上加 plan——"
                            "會再踩一次 vault 跟 calendar 脫鉤的老問題（2026-08-10 寫電子報事故）。"
                            f"請改用 create_calendar_event 建一個帶日期的新標題"
                            f"（例如「{suggestion}」）。"
                        ),
                        is_error=True,
                    )
        pom_in = input_.get("pomodoros")
        pom = int(pom_in) if pom_in else (task.est_pomodoros or 2)

        try:
            outcome = calendar_scheduler.schedule_entry(
                vault,
                slug,
                start=start,
                pomodoros=pom,
                title=task.title,
                all_day=all_day,
                reason=reason,
                force=force,
            )
        except WeekendReasonRequired:
            return _ToolOutcome(
                content=f"{date_s} 是週末，請補一個排程原因（reason）後再排。", is_error=True
            )
        except TaskNotFoundError:
            return _ToolOutcome(content=f"找不到 task：{slug}", is_error=True)
        except WeeklyWriteError as exc:
            return _ToolOutcome(content=f"寫入失敗：{exc}", is_error=True)

        when = "整天" if all_day else start.strftime("%H:%M")
        st = outcome.calendar_status
        if st == calendar_scheduler.CREATED:
            return _ToolOutcome(
                content=(
                    f"✅ 已把「{task.title}」排到 {date_s} {when}（{pom}🍅）並推到 Google 行事曆。"
                ),
                event={
                    "name": "calendar_event_created",
                    "payload": {"task": slug, "date": date_s, "all_day": all_day},
                    "log": task.title,
                },
            )
        if st == calendar_scheduler.CONFLICT:
            slots = google_calendar.find_free_slots(d, pom * 30, near=start.isoformat())
            sug = "、".join(s[11:16] for s, _ in slots) or "（今天找不到空檔）"
            return _ToolOutcome(
                content=(
                    f"{date_s} {when} 仍與既有事件衝突。附近空檔：{sug}。"
                    "要改到哪個時間，或回『強制』就排原時段？"
                ),
                is_error=True,
            )
        if st == calendar_scheduler.UNAVAILABLE:
            return _ToolOutcome(
                content=(
                    f"已把「{task.title}」記到 {date_s} 的計畫，"
                    "但 Google 行事曆暫時無法連動，稍後可重試。"
                )
            )
        return _ToolOutcome(content="排入後寫回失敗，已回滾，請重試。", is_error=True)

    def _tool_create_calendar_event(self, input_: dict) -> _ToolOutcome:
        title = str(input_.get("title", "")).strip()
        start = str(input_.get("start", "")).strip()
        end = str(input_.get("end", "")).strip()
        if not title or not start or not end:
            return _ToolOutcome(content="Missing required fields: title, start, end", is_error=True)

        description = input_.get("description", "") or ""
        force = bool(input_.get("force", False))
        also_create_task = bool(input_.get("also_create_task", True))
        category = input_.get("category") or "work"
        # 修修 2026-08-29 稽核：這條路原本完全沒有專案概念 —— 行事曆建出來的任務
        # 既沒有 projects: frontmatter、檔名也沒有「{專案} - 」前綴，因此永遠歸不到
        # 任何專案（實測 vault 26/26 皆如此）。補上與 create_task 同名的 project 參數。
        project = (input_.get("project") or "").strip() or None

        # Pre-check task 檔案不存在，避免 calendar 建完後 task 撞名產生孤兒 event
        task_rel_path: str | None = None
        if also_create_task:
            task_rel_path = f"{TASK_DIR}/{_task_basename(title, project)}.md"
            existing = self._find_task_by_title(title)
            archived = (
                None if existing is not None else self._find_task_by_title(title, ARCHIVE_DIR)
            )
            if existing is not None or archived is not None:
                # 分流引導（PR #1122）：撞到已完成的舊 task → 這是新一輪工作，
                # 引導帶日期的新標題；撞到進行中的 task → 排進既有 plan，
                # 不准 silent 降級成「只建 calendar」讓 vault 與 calendar 脫鉤。
                # 撞到 Archive/ 內的同名檔（task_archiver 歸檔的都是 done）→
                # 同樣走已完成分支，避免重建同名檔造成 wikilink 歧義。
                existing_rel, existing_fm, _ = existing or archived
                existing_title = existing_fm.get("title", title)
                existing_slug = Path(existing_rel).stem
                is_done = (
                    archived is not None
                    or str(existing_fm.get("status", "")).lower() == "done"
                    or bool(existing_fm.get("✅"))
                )
                if is_done:
                    suggestion = _dated_title_suggestion(
                        title, datetime.now(ZoneInfo("Asia/Taipei"))
                    )
                    return _ToolOutcome(
                        content=(
                            f"Task 標題撞名：vault 內已有同名 task「{existing_title}」，"
                            "但它已完成——這應該是新一輪的工作。"
                            f"請用帶日期的新標題重試（例如「{suggestion}」），"
                            "會正常建立新 task + calendar event。"
                        ),
                        is_error=True,
                    )
                return _ToolOutcome(
                    content=(
                        f"Task 標題撞名：vault 內已有進行中的 task「{existing_title}」"
                        f"（task_slug: {existing_slug}）。"
                        f'請改用 schedule_task_entry（task_slug="{existing_slug}"，'
                        "加 date/time）把這個時段排進該 task 的 plan"
                        "（會一併建 calendar event），不要另建新 task。"
                        "若這其實是不同的工作，改一個不同的 event 標題重試。"
                    ),
                    is_error=True,
                )

        result = google_calendar.create_event(
            title=title,
            start=start,
            end=end,
            description=description,
            check_conflict=not force,
        )

        # 衝突 → result 是 list[CalendarEvent]，沒有建立
        if isinstance(result, list):
            conflicts_desc = "、".join(
                f"{_fmt_event_time(e.start, e.end)}「{e.title}」" for e in result[:3]
            )
            return _ToolOutcome(
                content=(
                    f"時段衝突：{conflicts_desc}。"
                    " 要改時段還是強制建立（ask_user 問使用者，若同意覆蓋再用 force=true 重試）？"
                ),
                is_error=True,
            )

        event = result
        task_path_display = ""
        if also_create_task and task_rel_path is not None:
            try:
                self._write_calendar_linked_task(task_rel_path, event, category, project)
            except Exception as e:
                # Task 寫入失敗 → rollback calendar 避免孤兒事件
                logger.exception(
                    f"Task write failed after calendar create; rolling back event {event.id}"
                )
                try:
                    google_calendar.delete_event(event.id)
                except Exception:
                    logger.exception(
                        f"Rollback delete_event({event.id}) also failed — orphan event remains"
                    )
                    return _ToolOutcome(
                        content=(
                            f"Calendar 已建立但 task 寫入失敗（{e}），"
                            f"自動 rollback 也失敗。請手動刪除 Calendar 事件「{event.title}」。"
                        ),
                        is_error=True,
                    )
                return _ToolOutcome(
                    content=(
                        f"Task 寫入失敗（{e}），Calendar 事件已 rollback。"
                        " 請檢查 vault 狀態後再試。"
                    ),
                    is_error=True,
                )
            task_path_display = f"\n   📝 Task：{task_rel_path}"
        else:
            # 揭露強制化（2026-07-30 事故）：session 歷史裡的舊模式會讓模型慣性
            # 帶 also_create_task=false 而繞過撞名檢查與 prompt 規則。工具結果
            # 每輪都是新鮮 context，必須在這裡把「沒建 task」講明並要求轉告。
            task_path_display = (
                "\n   ⚠️ 只建了 Calendar，沒有建 vault task（also_create_task=false）。"
                "\n   回覆使用者時必須註明這點；若使用者要追蹤這件事，"
                "改用預設（also_create_task=true）重排。"
            )

        summary = (
            f"📅 Calendar 事件已建立：{event.title}\n"
            f"   時間：{_fmt_event_time(event.start, event.end)}\n"
            f"   連結：{event.html_link}"
            f"{task_path_display}"
        )
        return _ToolOutcome(
            content=summary,
            event={
                "name": "calendar_event_created",
                "payload": {
                    "id": event.id,
                    "title": event.title,
                    "start": event.start,
                    "end": event.end,
                    "html_link": event.html_link,
                    "task_path": task_rel_path if also_create_task else None,
                },
                "log": event.title,
            },
        )

    def _write_calendar_linked_task(
        self,
        rel_path: str,
        event: CalendarEvent,
        category: str = "work",
        project: str | None = None,
    ) -> None:
        """建立 calendar-linked task（實作見模組層級 :func:`write_calendar_linked_task`，
        Sanji 開內部會議也共用同一份）。"""
        write_calendar_linked_task(rel_path, event, category, project)

    def _tool_schedule_podcast_recording(self, input_: dict) -> _ToolOutcome:
        """修修 2026-12-04：請 Nami 排 Podcast 訪談時間時，順便把這集的專案建好、
        三個樣板任務開好（``config/project-templates.yaml`` 的 ``podcast``）。

        錄音時段排進「節目錄製」任務的 ``plan[]``——走 Bridge「排入」同一條
        ``calendar_scheduler.schedule_entry``——而**不是**像 create_calendar_event 那樣
        另建一個以事件標題命名的任務，否則同一場錄音會有兩個任務。vault 實況
        「【Pod】楊智鈞 - 節目錄製」就是這樣掛行事曆的。

        寫入前先做完所有檢查（時間、樣板、既有任務狀態、時段衝突），任一不過就
        什麼都不寫——衝突後船長改時段或取消，都不會留下半成品專案。"""
        import math

        from shared import calendar_scheduler
        from shared.config import get_vault_path
        from shared.project_index import ProjectError, find_project, normalize_name
        from shared.project_templates import (
            TemplateError,
            create_project_with_template,
            find_template,
        )
        from shared.project_writer import ProjectWriteError, create_task
        from shared.weekly_writer import (
            CALENDAR_BLOCK_MINUTES_PER_POMODORO,
            WeeklyWriteError,
            _iso_with_offset,
        )

        guest = str(input_.get("guest", "")).strip()
        guest = re.sub(rf"^{re.escape(PODCAST_PROJECT_PREFIX)}\s*", "", guest)
        start_s = str(input_.get("start", "")).strip()
        end_s = str(input_.get("end", "")).strip()
        if not guest or not start_s or not end_s:
            return _ToolOutcome(content="Missing required fields: guest, start, end", is_error=True)
        description = str(input_.get("description") or "")
        force = bool(input_.get("force", False))

        tz = ZoneInfo("Asia/Taipei")
        try:
            # schedule_entry 吃 naive 本地時間（跟 Bridge 排入一樣），統一轉台北再去 tz
            start_dt = _parse_iso_local(start_s, tz).astimezone(tz).replace(tzinfo=None)
            end_dt = _parse_iso_local(end_s, tz).astimezone(tz).replace(tzinfo=None)
        except ValueError:
            return _ToolOutcome(
                content=f"時間格式無效（需 ISO 8601，例 2026-12-10T14:00:00）：{start_s}／{end_s}",
                is_error=True,
            )
        if end_dt <= start_dt:
            return _ToolOutcome(content="結束時間要晚於開始時間。", is_error=True)
        if end_dt.date() != start_dt.date():
            return _ToolOutcome(content="錄音時段不能跨日，請確認開始和結束時間。", is_error=True)

        # 行事曆以 30 分鐘（1🍅）為一格；不是整格就往後補滿，回報時講明。
        block = CALENDAR_BLOCK_MINUTES_PER_POMODORO
        pomodoros = max(1, math.ceil((end_dt - start_dt).total_seconds() / 60 / block))
        block_end = start_dt + timedelta(minutes=pomodoros * block)

        template = find_template(PODCAST_TEMPLATE_KIND)
        stage = (
            next((s for s in template.stages if s.name == PODCAST_RECORDING_STAGE), None)
            if template is not None
            else None
        )
        if template is None or stage is None:
            return _ToolOutcome(
                content=(
                    f"config/project-templates.yaml 的 {PODCAST_TEMPLATE_KIND} 樣板裡找不到"
                    f"「{PODCAST_RECORDING_STAGE}」階段，沒辦法排錄音。什麼都沒建。"
                ),
                is_error=True,
            )

        try:
            name = normalize_name(f"{PODCAST_PROJECT_PREFIX}{guest}")
        except ProjectError as e:
            return _ToolOutcome(content=f"專案名稱不能用：{e}", is_error=True)
        slug = f"{name} - {stage.name}"
        vault = get_vault_path()
        project = find_project(vault, name)
        project_exists = project is not None
        day_iso = start_dt.date().isoformat()

        def new_episode(why: str) -> _ToolOutcome:
            return _ToolOutcome(
                content=(
                    f"「{name}」之前錄過了（{why}）——這應該是同一位來賓的新一集。"
                    "用 ask_user 問船長新一集的專案要叫什麼（例如 guest 改成"
                    f"「{guest} 第二集」），再用新的 guest 重試。什麼都沒建。"
                ),
                is_error=True,
            )

        # ── 檢查（不寫任何東西）──
        need_recording_task = True
        own_event_ids: set[str] = set()  # 這個錄音任務自己已連動的事件，不算衝突
        if project is not None and project.archived:
            return new_episode("專案已封存")
        if not project_exists:
            # 專案檔不在、但舊任務已歸檔 → 再建同名任務會讓 [[連結]] 有兩個目標
            # （create_calendar_event 的同一道防線，PR #1127）
            archived_stages = [
                s.name
                for s in template.stages
                if read_page(f"{ARCHIVE_DIR}/{name} - {s.name}.md") is not None
            ]
            if archived_stages:
                return new_episode(f"已歸檔任務：{'、'.join(archived_stages)}")
        if project_exists:
            content = read_page(f"{TASK_DIR}/{slug}.md")
            archived = None if content else read_page(f"{ARCHIVE_DIR}/{slug}.md")
            fm = _extract_frontmatter(content or archived or "")
            is_done = archived is not None or (
                content is not None
                and (str(fm.get("status", "")).lower() == "done" or bool(fm.get("✅")))
            )
            if is_done:
                return new_episode(f"「{stage.name}」已經完成")
            if content is not None:
                need_recording_task = False
                own_event_ids = {
                    str(e["calendar_event_id"])
                    for e in _plan_entries(fm)
                    if e.get("calendar_event_id")
                }
                booked = [
                    str(e.get("date"))[:10]
                    for e in _plan_entries(fm)
                    if e.get("calendar_event_id")
                    and not e.get("done")
                    and str(e.get("date"))[:10] != day_iso
                ]
                if booked:
                    return _ToolOutcome(
                        content=(
                            f"「{slug}」已經排在 {'、'.join(booked)} 錄音了。"
                            "如果是改時間，用 update_calendar_event（帶原本那天的 date）改，"
                            "不要再排一場；如果真的要錄兩次，先跟船長確認。什麼都沒建。"
                        ),
                        is_error=True,
                    )

        if not force:
            try:
                clash = [
                    c
                    for c in google_calendar.find_conflicts(
                        _iso_with_offset(start_dt), _iso_with_offset(block_end)
                    )
                    if c.id not in own_event_ids
                ]
            except Exception as exc:  # noqa: BLE001 — 行事曆連不上就照寫 vault（schedule_entry 會回 UNAVAILABLE）
                logger.warning("podcast recording conflict pre-check unavailable: %s", exc)
                clash = []
            if clash:
                desc = "、".join(
                    f"{_fmt_event_time(e.start, e.end)}「{e.title}」" for e in clash[:3]
                )
                return _ToolOutcome(
                    content=(
                        f"時段衝突：{desc}。專案和任務都還沒建。"
                        " 要改時段還是強制排入（ask_user 問船長，同意覆蓋再用 force=true 重試）？"
                    ),
                    is_error=True,
                )

        # ── 寫入 ──
        stage_names = "／".join(s.name for s in template.stages)
        if not project_exists:
            try:
                create_project_with_template(vault, name, PODCAST_TEMPLATE_KIND)
            except (ProjectError, TemplateError, ProjectWriteError) as e:
                return _ToolOutcome(
                    content=f"建立 Podcast 專案失敗：{e}。行事曆還沒動。", is_error=True
                )
            project_line = f"📁 新建專案 {PROJECT_DIR}/{name}.md（Podcast 樣板：{stage_names}）"
        elif need_recording_task:
            try:
                create_task(
                    vault_root=vault,
                    project_slug=name,
                    task_name=stage.name,
                    estimated_pomodoros=stage.pomodoros,
                    stage=stage.name,
                    notes=stage.notes,
                )
            except ProjectWriteError as e:
                return _ToolOutcome(
                    content=f"補建「{slug}」任務失敗：{e}。行事曆還沒動。", is_error=True
                )
            project_line = f"📁 專案「{name}」已存在，沿用；補建了「{slug}」任務"
        else:
            project_line = f"📁 專案「{name}」已存在，沿用（任務不重建）"

        task_fm = _extract_frontmatter(read_page(f"{TASK_DIR}/{slug}.md") or "")
        title = str(task_fm.get("title") or slug)
        reason = f"Podcast 錄音（來賓：{guest}）" if start_dt.weekday() >= 5 else None
        try:
            outcome = calendar_scheduler.schedule_entry(
                vault,
                slug,
                start=start_dt,
                pomodoros=pomodoros,
                title=title,
                reason=reason,
                force=force,
                description=description,
            )
        except WeeklyWriteError as exc:
            return _ToolOutcome(
                content=f"{project_line}\n但錄音時段寫進「{slug}」失敗：{exc}。行事曆沒有建。",
                is_error=True,
            )

        when = f"{day_iso} {start_dt:%H:%M}–{block_end:%H:%M}"
        round_note = (
            f"\n   ⚠️ 行事曆以 30 分鐘為一格，結束時間從 {end_dt:%H:%M} 補到 {block_end:%H:%M}"
            "（回覆時要跟船長講）。"
            if block_end != end_dt
            else ""
        )
        event = {
            "name": "podcast_recording_scheduled",
            "payload": {
                "title": name,
                "guest": guest,
                "project_path": f"{PROJECT_DIR}/{name}.md",
                "project_created": not project_exists,
                "task": slug,
                "start": outcome.scheduled,
                "end": outcome.scheduled_end,
                "event_id": outcome.event_id,
            },
            "log": name,
        }
        st = outcome.calendar_status
        if st == calendar_scheduler.CREATED:
            return _ToolOutcome(
                content=(
                    f"✅ Podcast 錄音排好了\n   {project_line}\n"
                    f"   📅 錄音 {when}，掛在「{slug}」，已推到 Google 行事曆{round_note}"
                ),
                event=event,
            )
        if st == calendar_scheduler.UNAVAILABLE:
            return _ToolOutcome(
                content=(
                    f"{project_line}\n   📝 錄音 {when} 已記在「{slug}」的計畫，"
                    "但 Google 行事曆暫時連不上、還沒推上去（回覆時要跟船長講明，稍後可重試）。"
                    f"{round_note}"
                ),
                event=event,
            )
        if st == calendar_scheduler.CONFLICT:
            desc = "、".join(
                f"{_fmt_event_time(e.start, e.end)}「{e.title}」" for e in outcome.conflicts[:3]
            )
            return _ToolOutcome(
                content=(
                    f"{project_line}\n時段衝突：{desc}，錄音還沒排進行事曆。"
                    " 用 ask_user 問船長改時段或覆蓋，再呼叫一次（專案已在，不會重建）。"
                ),
                is_error=True,
            )
        return _ToolOutcome(
            content=(
                f"{project_line}\n行事曆事件建好後寫回「{slug}」失敗，已回滾行事曆事件；請重試。"
            ),
            is_error=True,
        )

    def _tool_list_calendar_events(self, input_: dict) -> _ToolOutcome:
        range_ = input_.get("range", "today")
        tz = ZoneInfo("Asia/Taipei")
        now = datetime.now(tz)

        if range_ == "today":
            time_min = now.replace(hour=0, minute=0, second=0, microsecond=0)
            time_max = time_min + timedelta(days=1)
        elif range_ == "tomorrow":
            time_min = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            time_max = time_min + timedelta(days=1)
        elif range_ == "this_week":
            start_of_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
            days_to_sunday = 6 - now.weekday()  # 週一=0, 週日=6
            time_min = start_of_today
            time_max = start_of_today + timedelta(days=days_to_sunday + 1)
        elif range_ == "next_week":
            start_of_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
            days_to_next_monday = 7 - now.weekday()
            time_min = start_of_today + timedelta(days=days_to_next_monday)
            time_max = time_min + timedelta(days=7)
        elif range_ == "custom":
            t_min_str = input_.get("time_min")
            t_max_str = input_.get("time_max")
            if not t_min_str or not t_max_str:
                return _ToolOutcome(
                    content="range=custom 時必須同時提供 time_min 和 time_max",
                    is_error=True,
                )
            time_min = _parse_iso_local(t_min_str, tz)
            time_max = _parse_iso_local(t_max_str, tz)
        else:
            return _ToolOutcome(content=f"Unknown range: {range_}", is_error=True)

        events = google_calendar.list_events(time_min=time_min, time_max=time_max, max_results=30)

        if not events:
            return _ToolOutcome(content=f"{range_} 時段沒有 Calendar 事件。")

        lines = [f"*Calendar 事件（{range_}，共 {len(events)} 項）*"]
        for e in events[:20]:
            lines.append(f"  • {_fmt_event_time(e.start, e.end)} — {e.title}")
        return _ToolOutcome(content="\n".join(lines))

    def _tool_update_calendar_event(self, input_: dict) -> _ToolOutcome:
        title = str(input_.get("title", "")).strip()
        if not title:
            return _ToolOutcome(content="Missing title", is_error=True)

        date = str(input_.get("date") or "").strip() or None
        found = self._find_calendar_event_by_title(title, date=date)
        if not found:
            window_hint = (
                f"（{date} 附近）" if date else "（過去 7 天～未來 90 天；遠期事件請附 date）"
            )
            return _ToolOutcome(
                content=f"找不到標題含「{title}」的 Calendar 事件{window_hint}。",
                is_error=True,
            )

        new_title = input_.get("new_title")
        start = input_.get("start")
        end = input_.get("end")
        description = input_.get("description")
        force = bool(input_.get("force", False))

        if not any([new_title, start, end, description]):
            return _ToolOutcome(content="沒有指定要更新的欄位。", is_error=True)

        # 若改時段，先做衝突檢查（排除當前這筆事件本身）
        if (start or end) and not force:
            effective_start = start or found.start
            effective_end = end or found.end
            conflicts = [
                c
                for c in google_calendar.find_conflicts(effective_start, effective_end)
                if c.id != found.id
            ]
            if conflicts:
                conflicts_desc = "、".join(
                    f"{_fmt_event_time(c.start, c.end)}「{c.title}」" for c in conflicts[:3]
                )
                return _ToolOutcome(
                    content=(
                        f"更新時段衝突：{conflicts_desc}。"
                        " 要改到別的時段還是強制覆蓋（force=true）？"
                    ),
                    is_error=True,
                )

        updated = google_calendar.update_event(
            found.id,
            title=new_title,
            start=start,
            end=end,
            description=description,
        )

        changes = []
        if new_title:
            changes.append(f"標題→{new_title}")
        if start:
            changes.append(f"start={start}")
        if end:
            changes.append(f"end={end}")
        if description is not None:
            changes.append("描述已更新")

        task_sync_note = self._sync_task_from_calendar_update(
            updated, title_changed=bool(new_title)
        )

        summary = f"📝 Calendar 事件已更新：{updated.title}（{', '.join(changes)}）{task_sync_note}"
        return _ToolOutcome(
            content=summary,
            event={
                "name": "calendar_event_updated",
                "payload": {
                    "id": updated.id,
                    "title": updated.title,
                    "start": updated.start,
                    "end": updated.end,
                    "changes": changes,
                },
                "log": updated.title,
            },
        )

    def _sync_task_from_calendar_update(self, event: CalendarEvent, *, title_changed: bool) -> str:
        """更新 calendar 後同步對應 task。回傳要附在 summary 後的備註（可為空字串）。
        v3-D：更新 per-entry ``plan[]`` 那一筆的 start/end/date/pomodoros（保留該筆的
        done/reason），並退役 task 層級 scheduled 鏡像。對 legacy（只有 task 層級
        calendar_event_id）的 task，這次同步就地遷移成 plan entry。"""
        linked = self._find_task_by_calendar_id(event.id)
        if linked is None:
            # N544: no task carries this event id — the task and event drifted apart (created
            # separately, or a title mismatch at create time). Fall back to matching by title
            # so the sync HEALS the link instead of silently no-op-ing — the root of the
            # recurring 「事件改了、任務沒連上」 bug (0724/0731). find_task_by_title is fuzzy, so we
            # only adopt the match when it also lines up on the event's date (below).
            linked = self._find_task_by_title(event.title)
            if linked is None:
                return ""

        rel_path, fm, body = linked
        new_entry = _event_to_plan_entry(event)
        new_date = str(new_entry.get("date") or "")[:10]
        plan = _plan_entries(fm)
        matched = False
        for i, e in enumerate(plan):
            # match by event id; else adopt a same-date entry that isn't yet linked (the
            # title-fallback path — update it in place + attach the id, never append a dup)
            if e.get("calendar_event_id") == event.id or (
                new_date and not e.get("calendar_event_id") and str(e.get("date"))[:10] == new_date
            ):
                preserved = {k: e[k] for k in ("done", "reason") if k in e}
                plan[i] = {**new_entry, **preserved}
                matched = True
                break
        if not matched:  # legacy task-level link OR bare `scheduled` → migrate into plan[] now
            plan.append(new_entry)
        fm["plan"] = _stringify_plan(plan)
        _sync_estimate_to_plan(fm)  # event resized/moved → 預估🍅 follows the plan (Bridge rule)
        # retire the legacy task-level mirror (v3-D)
        for k in ("scheduled", "scheduled_end", "calendar_event_id"):
            fm.pop(k, None)

        if title_changed:
            # 修修 2026-08-29 稽核：改名要保住專案歸屬。標題與檔名的慣例是
            # 「{專案} - {任務}」，行事曆事件的 summary 已經是那個前綴過的字串
            # （rename_task 會同步事件標題），所以先剝掉既有前綴再重貼一次，
            # 避免「肌酸的妙用 - 肌酸的妙用 - 腳本」這種疊加。
            proj = _task_project(fm)
            bare = event.title
            if proj and bare.startswith(f"{proj} - "):
                bare = bare[len(proj) + 3 :]
            basename = _task_basename(bare, proj)
            fm["title"] = basename
            new_rel = f"{TASK_DIR}/{basename}.md"
        else:
            new_rel = rel_path

        fm["dateModified"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        fm = _stringify_fm_dates(fm)

        # Write-then-delete 順序：先寫新檔，成功後才刪舊檔。若 write 拋例外，舊檔還在，
        # task 不會遺失。
        write_page(new_rel, fm, body)
        if new_rel != rel_path:
            delete_page(rel_path)
        return f"\n   📝 Task 同步更新：{new_rel}"

    def _tool_delete_calendar_event(self, input_: dict) -> _ToolOutcome:
        title = str(input_.get("title", "")).strip()
        if not title:
            return _ToolOutcome(content="Missing title", is_error=True)

        date = str(input_.get("date") or "").strip() or None
        found = self._find_calendar_event_by_title(title, date=date)
        if not found:
            window_hint = (
                f"（{date} 附近）" if date else "（過去 7 天～未來 90 天；遠期事件請附 date）"
            )
            return _ToolOutcome(
                content=f"找不到標題含「{title}」的 Calendar 事件{window_hint}。",
                is_error=True,
            )

        google_calendar.delete_event(found.id)

        # 靜默處理對應 task（找不到不視為錯誤，PRD 規格）。v3-D：只拔掉這一筆 plan
        # entry（保住同一個 task 的其他天，多事件不能被一次刪光）；若刪完已無排程且沒有
        # 筆記內容，視為純行事曆 task → 整檔刪除（沿用舊 UX）。
        task_note = ""
        linked = self._find_task_by_calendar_id(found.id)
        if linked is not None:
            task_rel, fm, body = linked
            remaining = [e for e in _plan_entries(fm) if e.get("calendar_event_id") != found.id]
            legacy_match = fm.get("calendar_event_id") == found.id
            if not remaining and not body.strip():
                if delete_page(task_rel):
                    task_note = f"\n   📝 Task 一併刪除：{task_rel}"
            else:
                fm["plan"] = _stringify_plan(remaining)
                _sync_estimate_to_plan(fm)  # 預估🍅 follows the remaining plan (Bridge rule)
                if legacy_match:  # retire the legacy task-level mirror (v3-D)
                    for k in ("scheduled", "scheduled_end", "calendar_event_id"):
                        fm.pop(k, None)
                fm["dateModified"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                fm = _stringify_fm_dates(fm)
                write_page(task_rel, fm, body)
                task_note = f"\n   📝 Task 已移除該時段：{task_rel}"

        summary = f"🗑️ 已刪除 Calendar 事件：{found.title}{task_note}"
        return _ToolOutcome(
            content=summary,
            event={
                "name": "calendar_event_deleted",
                "payload": {"id": found.id, "title": found.title},
                "log": found.title,
            },
        )

    def _find_calendar_event_by_title(
        self, title: str, *, date: str | None = None
    ) -> CalendarEvent | None:
        """By-title 模糊搜尋，回符合的事件（list_events 依開始時間排序）。

        給了 ``date``（YYYY-MM-DD）時，搜尋窗收斂到該日附近並優先回傳「當天」那一筆 ——
        這同時解決兩件事：(1) 遠期事件原本只搜未來 23 天、7 月底的事件搜不到；(2) 同名
        週期事件（如每週「正課拍攝」）只回最早一筆會誤改。沒給 ``date`` 時退回較寬的預設
        窗（past 7 + future 90），保留舊的純標題搜尋行為。"""
        tz = ZoneInfo("Asia/Taipei")
        now = datetime.now(tz)

        target_day: datetime | None = None
        if date:
            try:
                target_day = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=tz)
            except ValueError:
                target_day = None  # 壞日期 → 當作沒給，走寬窗 fallback

        if target_day is not None:
            time_min = target_day - timedelta(days=1)
            time_max = target_day + timedelta(days=2)
        else:
            time_min = now - timedelta(days=7)
            time_max = now + timedelta(days=90)

        title_lower = title.lower()
        events = google_calendar.find_events_by_title(title, time_min=time_min, time_max=time_max)
        # Google q 搜尋已做過濾；這裡再確認標題確實命中（q 會連 description 一起搜）。
        matches = [e for e in events if title_lower in e.title.lower()]
        if not matches:
            return None
        if target_day is not None:
            target_iso = target_day.strftime("%Y-%m-%d")
            for e in matches:
                if e.start.startswith(target_iso):  # 同名時優先回當天那筆
                    return e
        return matches[0]

    # ── Gmail tool executors ─────────────────────────────────────

    def _tool_list_gmail_unread(self, input_: dict) -> _ToolOutcome:
        query = str(input_.get("query") or "is:unread")
        max_results = min(int(input_.get("max_results") or 10), 20)

        messages = google_gmail.list_messages(query=query, max_results=max_results)
        if not messages:
            return _ToolOutcome(content=f"沒有符合條件的信件（query: {query}）。")

        lines = [f"*Gmail 信件（{query}，共 {len(messages)} 封）*"]
        for i, m in enumerate(messages, 1):
            lines.append(
                f"{i}. [{m['date'][:16]}] {m['from']}\n"
                f"   主旨：{m['subject']}\n"
                f"   id: {m['id']} | thread: {m['thread_id']}\n"
                f"   摘要：{m['snippet'][:100]}"
            )
        return _ToolOutcome(content="\n\n".join(lines))

    def _tool_get_gmail_message(self, input_: dict) -> _ToolOutcome:
        message_id = str(input_.get("message_id", "")).strip()
        if not message_id:
            return _ToolOutcome(content="Missing message_id", is_error=True)

        msg = google_gmail.get_message(message_id)
        content = (
            f"*信件詳情*\n"
            f"From: {msg['from']}\n"
            f"To: {msg['to']}\n"
            f"CC: {msg['cc']}\n"
            f"Subject: {msg['subject']}\n"
            f"Date: {msg['date']}\n"
            f"Thread ID: {msg['thread_id']}\n"
            f"Message ID: {msg['id']}\n\n"
            f"---\n{msg['body'] or '（無純文字內容）'}"
        )
        return _ToolOutcome(content=content)

    def _tool_search_gmail_history(self, input_: dict) -> _ToolOutcome:
        query = str(input_.get("query", "")).strip()
        if not query:
            return _ToolOutcome(content="Missing query", is_error=True)
        max_results = min(int(input_.get("max_results") or 5), 10)

        messages = google_gmail.list_messages(query=query, max_results=max_results)
        if not messages:
            return _ToolOutcome(content=f"沒有找到符合的歷史信件（query: {query}）。")

        lines = [f"*Gmail 歷史搜尋（{query}，共 {len(messages)} 封）*"]
        for i, m in enumerate(messages, 1):
            lines.append(
                f"{i}. [{m['date'][:16]}] to:{m['to']}\n"
                f"   主旨：{m['subject']}\n"
                f"   id: {m['id']}\n"
                f"   摘要：{m['snippet'][:120]}"
            )
        return _ToolOutcome(content="\n\n".join(lines))

    def _tool_create_gmail_draft(self, input_: dict) -> _ToolOutcome:
        to = input_.get("to")
        subject = str(input_.get("subject", "")).strip()
        body = str(input_.get("body", "")).strip()
        if not to or not subject or not body:
            return _ToolOutcome(content="Missing required fields: to, subject, body", is_error=True)
        if isinstance(to, str):
            to = [to]

        thread_id = input_.get("thread_id") or None
        in_reply_to = input_.get("in_reply_to_message_id") or None

        result = google_gmail.create_draft(
            to=to,
            subject=subject,
            body=body,
            thread_id=thread_id,
            in_reply_to_message_id=in_reply_to,
        )

        content = (
            f"✉️ 草稿已存 Gmail Drafts\n"
            f"draft_id: {result['draft_id']}\n"
            f"Gmail 連結：{result['gmail_web_link']}\n\n"
            f"---\n"
            f"To: {', '.join(to)}\n"
            f"Subject: {subject}\n\n"
            f"{body}\n"
            f"---\n\n"
            f"確認 OK 後說「發」，Nami 會呼叫 send_gmail_draft 發出。\n"
            f"要修改就告訴我哪裡要改。"
        )
        return _ToolOutcome(
            content=content,
            event={
                "name": "gmail_draft_created",
                "payload": {
                    "draft_id": result["draft_id"],
                    "to": to,
                    "subject": subject,
                    "gmail_web_link": result["gmail_web_link"],
                },
                "log": subject,
            },
        )

    def _tool_update_gmail_draft(self, input_: dict) -> _ToolOutcome:
        draft_id = str(input_.get("draft_id", "")).strip()
        if not draft_id:
            return _ToolOutcome(content="Missing draft_id", is_error=True)

        to = input_.get("to") or None
        if isinstance(to, str):
            to = [to]
        subject = input_.get("subject") or None
        body = input_.get("body") or None

        result = google_gmail.update_draft(draft_id, to=to, subject=subject, body=body)

        content = (
            f"✏️ 草稿已更新\n"
            f"draft_id: {result['draft_id']}\n"
            f"Gmail 連結：{result['gmail_web_link']}\n\n"
            f"---\n"
            f"To: {', '.join(result['to'])}\n"
            f"Subject: {result['subject']}\n\n"
            f"{result['body']}\n"
            f"---\n\n"
            f"確認 OK 後說「發」。"
        )
        return _ToolOutcome(
            content=content,
            event={
                "name": "gmail_draft_updated",
                "payload": {
                    "draft_id": draft_id,
                    "subject": result["subject"],
                    "gmail_web_link": result["gmail_web_link"],
                },
                "log": result["subject"],
            },
        )

    def _tool_send_gmail_draft(self, input_: dict) -> _ToolOutcome:
        draft_id = str(input_.get("draft_id", "")).strip()
        if not draft_id:
            return _ToolOutcome(content="Missing draft_id", is_error=True)

        result = google_gmail.send_draft(draft_id)

        content = (
            f"📬 信件已發出\nmessage_id: {result['message_id']}\nthread_id: {result['thread_id']}"
        )
        return _ToolOutcome(
            content=content,
            event={
                "name": "gmail_sent",
                "payload": {
                    "message_id": result["message_id"],
                    "thread_id": result["thread_id"],
                },
                "log": f"draft {draft_id}",
            },
        )

    def _tool_write_vault_note(self, input_: dict) -> _ToolOutcome:
        relative_path = str(input_.get("relative_path", "")).strip()
        title = str(input_.get("title", "")).strip()
        body = str(input_.get("body", "")).strip()
        if not relative_path or not title or not body:
            return _ToolOutcome(
                content="Missing required fields: relative_path, title, body",
                is_error=True,
            )

        tags = input_.get("tags") or []
        overwrite = bool(input_.get("overwrite", False))

        assert_nami_can_write(relative_path)

        if not overwrite:
            existing = read_page(relative_path)
            if existing is not None:
                return _ToolOutcome(
                    content=(
                        f"⚠️ 路徑已存在：{relative_path}\n"
                        f"若要覆寫，請在請求中加上 overwrite: true，"
                        f"或先用 read_vault_note 確認內容再決定。"
                    ),
                    is_error=True,
                )

        frontmatter: dict = {"title": title}
        if tags:
            frontmatter["tags"] = tags

        write_page(relative_path, frontmatter, body, overwrite=True)

        content = f"📝 筆記已寫入：{relative_path}\n標題：{title}"
        if tags:
            content += f"\nTags：{', '.join(tags)}"
        return _ToolOutcome(
            content=content,
            event={
                "name": "vault_note_written",
                "payload": {"relative_path": relative_path, "title": title},
                "log": title,
            },
        )

    def _tool_read_vault_note(self, input_: dict) -> _ToolOutcome:
        relative_path = str(input_.get("relative_path", "")).strip()
        if not relative_path:
            return _ToolOutcome(content="Missing relative_path", is_error=True)

        assert_nami_can_read(relative_path)

        content = read_page(relative_path)
        if content is None:
            return _ToolOutcome(
                content=f"找不到此路徑的筆記：{relative_path}",
                is_error=True,
            )
        return _ToolOutcome(content=content)

    def _tool_list_vault_notes(self, input_: dict) -> _ToolOutcome:
        _default_dir = "AgentOutputs/nami/notes/"
        relative_dir = str(input_.get("relative_dir", _default_dir)).strip() or _default_dir

        assert_nami_can_read(relative_dir if relative_dir.endswith("/") else relative_dir + "/")

        files = list_files(relative_dir)
        if not files:
            return _ToolOutcome(content=f"資料夾 {relative_dir} 目前沒有任何 .md 筆記。")

        lines = [f"📂 {relative_dir} 底下共 {len(files)} 個筆記："]
        for f in files:
            lines.append(f"  - {relative_dir.rstrip('/')}/{f.name}")
        return _ToolOutcome(content="\n".join(lines))

    def _tool_web_search(self, input_: dict) -> _ToolOutcome:
        query = str(input_.get("query", "")).strip()
        if not query:
            return _ToolOutcome(content="query 不能為空", is_error=True)
        num = min(int(input_.get("num_results", 10)), 20)

        from shared.firecrawl_search import FirecrawlSearchError, firecrawl_search

        try:
            results = firecrawl_search(query, num_results=num)
        except FirecrawlSearchError as e:
            return _ToolOutcome(content=f"搜尋失敗：{e}", is_error=True)

        if not results:
            return _ToolOutcome(content="搜尋無結果，換個關鍵字試試。")

        lines = []
        for r in results:
            title = r["title"] or r["url"]
            desc = r["description"]
            lines.append(f"- [{title}]({r['url']})")
            if desc:
                lines.append(f"  {desc}")
        return _ToolOutcome(
            content="\n".join(lines),
            event={
                "name": "web_search",
                "payload": {"query": query, "hits": len(results)},
                "log": f"search: {query!r} ({len(results)} hits)",
            },
        )

    def _tool_fetch_url(self, input_: dict) -> _ToolOutcome:
        url = str(input_.get("url", "")).strip()
        if not url:
            return _ToolOutcome(content="url 不能為空", is_error=True)

        from shared.web_scraper import scrape_url

        try:
            content = scrape_url(url, mode="auto")
        except RuntimeError as e:
            return _ToolOutcome(content=f"無法擷取頁面：{e}", is_error=True)

        _MAX_CHARS = 5000
        original_len = len(content)
        truncated = original_len > _MAX_CHARS
        if truncated:
            content = content[:_MAX_CHARS] + f"\n\n[...已截斷，原文共 {original_len} 字元]"

        return _ToolOutcome(
            content=content,
            event={
                "name": "fetch_url",
                "payload": {"url": url, "chars": original_len, "truncated": truncated},
                "log": f"fetch: {url}",
            },
        )

    def _tool_pubmed_lookup(self, input_: dict) -> _ToolOutcome:
        query = str(input_.get("query", "")).strip()
        if not query:
            return _ToolOutcome(content="query 不能為空", is_error=True)

        try:
            max_results = int(input_.get("max_results") or 5)
        except (TypeError, ValueError):
            return _ToolOutcome(content="max_results 必須是整數", is_error=True)
        max_results = max(1, min(max_results, 20))

        since_year = input_.get("since_year")
        if since_year is not None:
            try:
                since_year = int(since_year)
            except (TypeError, ValueError):
                return _ToolOutcome(content="since_year 必須是整數年份", is_error=True)

        from shared.pubmed_client import PubMedClientError, lookup

        try:
            results = lookup(query, max_results=max_results, since_year=since_year)
        except PubMedClientError as e:
            return _ToolOutcome(content=f"PubMed 查詢失敗：{e}", is_error=True)

        if not results:
            return _ToolOutcome(
                content=f"PubMed 沒找到 {query!r} 相關文獻"
                + (f"（{since_year} 之後）" if since_year else "")
                + "。換個關鍵字、放寬年份限制、或改用 web_search。"
            )

        lines: list[str] = []
        for r in results:
            authors = r["authors"]
            if len(authors) == 0:
                author_label = ""
            elif len(authors) == 1:
                author_label = authors[0]
            elif len(authors) <= 3:
                author_label = ", ".join(authors)
            else:
                author_label = f"{authors[0]} et al."

            head = f"- **{r['title']}**"
            meta_bits = [b for b in (author_label, r["journal"], r["year"]) if b]
            if meta_bits:
                head += f"  \n  {' · '.join(meta_bits)}"

            link_bits = [f"[PubMed](https://pubmed.ncbi.nlm.nih.gov/{r['pmid']}/)"]
            if r["pmcid"]:
                link_bits.append(f"[PMC](https://www.ncbi.nlm.nih.gov/pmc/articles/{r['pmcid']}/)")
            if r["doi"]:
                link_bits.append(f"[doi:{r['doi']}](https://doi.org/{r['doi']})")
            head += f"  \n  {' · '.join(link_bits)}"
            lines.append(head)

        body = "\n\n".join(lines)
        header = f"### PubMed top {len(results)} for {query!r}"
        if since_year:
            header += f"（{since_year} 起）"

        return _ToolOutcome(
            content=f"{header}\n\n{body}",
            event={
                "name": "pubmed_lookup",
                "payload": {
                    "query": query,
                    "hits": len(results),
                    "since_year": since_year,
                },
                "log": f"pubmed: {query!r} ({len(results)} hits)",
            },
        )

    # ── arXiv + YouTube tool executors ──────────────────────────

    def _tool_arxiv_lookup(self, input_: dict) -> _ToolOutcome:
        query = str(input_.get("query", "")).strip()
        if not query:
            return _ToolOutcome(content="query 不能為空", is_error=True)

        try:
            max_results = int(input_.get("max_results") or 5)
        except (TypeError, ValueError):
            return _ToolOutcome(content="max_results 必須是整數", is_error=True)
        max_results = max(1, min(max_results, 20))

        sort_by = str(input_.get("sort_by") or "relevance").strip()
        if sort_by not in ("relevance", "submittedDate", "lastUpdatedDate"):
            return _ToolOutcome(
                content=(
                    f"sort_by 必須是 relevance / submittedDate / lastUpdatedDate，收到：{sort_by!r}"
                ),
                is_error=True,
            )

        from shared.arxiv_client import ArxivClientError, search

        try:
            results = search(query, max_results=max_results, sort_by=sort_by)
        except ArxivClientError as e:
            return _ToolOutcome(content=f"arXiv 查詢失敗：{e}", is_error=True)

        if not results:
            return _ToolOutcome(
                content=(
                    f"arXiv 沒找到 {query!r} 相關文獻。"
                    f"換個關鍵字（記得用英文）、改用 cat: prefix、或改 PubMed / web_search。"
                )
            )

        lines: list[str] = []
        for r in results:
            authors = r["authors"]
            if len(authors) <= 3:
                author_label = ", ".join(authors)
            else:
                author_label = f"{authors[0]} et al."

            head = f"- **{r['title']}**  \n  arXiv:{r['arxiv_id']}"
            meta_bits = [b for b in (author_label, r["published"], r["primary_category"]) if b]
            if meta_bits:
                head += f"  \n  {' · '.join(meta_bits)}"
            head += f"  \n  [abs]({r['abs_url']}) · [pdf]({r['pdf_url']})"
            lines.append(head)

        header = f"### arXiv top {len(results)} for {query!r}"
        if sort_by != "relevance":
            header += f"（sorted by {sort_by}）"

        return _ToolOutcome(
            content=f"{header}\n\n" + "\n\n".join(lines),
            event={
                "name": "arxiv_lookup",
                "payload": {"query": query, "hits": len(results), "sort_by": sort_by},
                "log": f"arxiv: {query!r} ({len(results)} hits)",
            },
        )

    def _tool_arxiv_citations(self, input_: dict) -> _ToolOutcome:
        arxiv_id = str(input_.get("arxiv_id", "")).strip()
        if not arxiv_id:
            return _ToolOutcome(content="arxiv_id 不能為空", is_error=True)

        try:
            limit = int(input_.get("limit") or 10)
        except (TypeError, ValueError):
            return _ToolOutcome(content="limit 必須是整數", is_error=True)
        limit = max(1, min(limit, 20))

        from shared.arxiv_client import ArxivClientError, get_citations

        try:
            data = get_citations(arxiv_id, limit=limit)
        except ArxivClientError as e:
            return _ToolOutcome(content=f"Semantic Scholar 查詢失敗：{e}", is_error=True)

        paper = data.get("paper")
        if not paper:
            return _ToolOutcome(
                content=(f"Semantic Scholar 沒索引 arXiv:{arxiv_id}（可能太新或不在 S2 範圍內）。"),
                is_error=False,
            )

        lines: list[str] = [
            f"### {paper.get('title', arxiv_id)}",
            "",
            f"- Authors: {', '.join(paper.get('authors', []))}",
            f"- Year: {paper.get('year') or '?'}",
            f"- Citation count: {paper.get('citation_count') or 0}"
            f"（influential: {paper.get('influential_citation_count') or 0}）",
            f"- References: {paper.get('reference_count') or 0}",
        ]
        if paper.get("is_open_access"):
            lines.append("- Open access ✓")

        citing = data.get("citing") or []
        if citing:
            lines.append("")
            lines.append(f"#### 引用此 paper 的文獻 (top {len(citing)})")
            for c in citing:
                if not c:
                    continue
                bits = [c.get("title") or "(no title)"]
                if c.get("year"):
                    bits.append(str(c["year"]))
                if c.get("citation_count") is not None:
                    bits.append(f"{c['citation_count']} cites")
                lines.append(f"- {' · '.join(bits)}")

        refs = data.get("references") or []
        if refs:
            lines.append("")
            lines.append(f"#### 此 paper 引用的文獻 (top {len(refs)})")
            for r in refs:
                if not r:
                    continue
                bits = [r.get("title") or "(no title)"]
                if r.get("year"):
                    bits.append(str(r["year"]))
                if r.get("citation_count") is not None:
                    bits.append(f"{r['citation_count']} cites")
                lines.append(f"- {' · '.join(bits)}")

        return _ToolOutcome(
            content="\n".join(lines),
            event={
                "name": "arxiv_citations",
                "payload": {
                    "arxiv_id": arxiv_id,
                    "citation_count": paper.get("citation_count"),
                    "citing_returned": len(citing),
                    "references_returned": len(refs),
                },
                "log": f"arxiv_citations: {arxiv_id}",
            },
        )

    def _tool_youtube_transcript(self, input_: dict) -> _ToolOutcome:
        url_or_id = str(input_.get("url_or_id", "")).strip()
        if not url_or_id:
            return _ToolOutcome(content="url_or_id 不能為空", is_error=True)

        with_timestamps = bool(input_.get("with_timestamps", False))

        from shared.youtube_transcript import (
            YouTubeTranscriptError,
            fetch_transcript,
            to_plain_text,
            to_timestamped_text,
            total_duration,
        )

        try:
            segments = fetch_transcript(url_or_id)
        except YouTubeTranscriptError as e:
            return _ToolOutcome(content=f"YouTube transcript 失敗：{e}", is_error=True)

        if not segments:
            return _ToolOutcome(
                content="抓到 transcript 但內容為空（可能影片只有音樂沒口白）。",
            )

        text = to_timestamped_text(segments) if with_timestamps else to_plain_text(segments)
        duration_sec = int(total_duration(segments))
        m, s = divmod(duration_sec, 60)
        h, m = divmod(m, 60)
        duration_label = f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:d}:{s:02d}"

        _MAX_CHARS = 12000  # 給 LLM 摘要保留充足上下文
        truncated = len(text) > _MAX_CHARS
        if truncated:
            text = text[:_MAX_CHARS] + f"\n\n[...已截斷，原文共 {len(text)} 字元]"

        header = (
            f"### YouTube transcript（{len(segments)} 段，總長 {duration_label}）"
            f"{'（含時間戳）' if with_timestamps else ''}"
        )
        return _ToolOutcome(
            content=f"{header}\n\n{text}",
            event={
                "name": "youtube_transcript",
                "payload": {
                    "url_or_id": url_or_id,
                    "segments": len(segments),
                    "duration_sec": duration_sec,
                    "with_timestamps": with_timestamps,
                    "truncated": truncated,
                },
                "log": f"yt: {url_or_id} ({len(segments)} segs, {duration_label})",
            },
        )

    def _tool_ask_zoro(self, input_: dict) -> _ToolOutcome:
        query = str(input_.get("query", "")).strip()
        capability = str(input_.get("capability", "")).strip()
        if not query:
            return _ToolOutcome(content="query 不能為空", is_error=True)
        if capability not in ("trend_check", "social_listening", "keyword_research"):
            return _ToolOutcome(
                content=(
                    "capability 必須是 trend_check / social_listening / keyword_research，"
                    f"收到：{capability!r}"
                ),
                is_error=True,
            )

        try:
            if capability == "trend_check":
                from agents.zoro.trends_api import get_trends

                data = get_trends(query)
                if not data:
                    return _ToolOutcome(
                        content=(
                            f"Zoro 報：Google Trends 查不到「{query}」資料（API 失敗或無數據）"
                        )
                    )
                top = data.get("related_top", [])
                rising = data.get("related_rising", [])
                lines = [
                    f"Zoro 報 Google Trends「{query}」（過去 3 個月）：",
                    f"- 趨勢方向：{data.get('trend_direction', 'unknown')}",
                ]
                if top:
                    top_str = ", ".join(f"{r['query']}({r['value']})" for r in top[:10])
                    lines.append(f"- 相關熱搜 top {len(top[:10])}：{top_str}")
                if rising:
                    rising_str = ", ".join(f"{r['query']}({r['value']})" for r in rising[:5])
                    lines.append(f"- 上升搜尋 top {len(rising[:5])}：{rising_str}")
                content = "\n".join(lines)

            elif capability == "social_listening":
                from agents.zoro.reddit_api import (
                    hot_in_health_subreddits,
                    search_reddit_posts,
                )

                # 先試健康 subreddit hot，title 模糊比對
                hot = hot_in_health_subreddits(limit=50, max_age_hours=48)
                q_lower = query.lower()
                matched = [p for p in hot if q_lower in p.get("title", "").lower()][:10]
                if matched:
                    posts = matched
                    source_label = "r/health-subreddits hot 24-48h"
                else:
                    # 退到全 Reddit search
                    fallback = search_reddit_posts(query, max_results=10)
                    posts = fallback.get("posts", [])
                    source_label = "Reddit search (year)"

                if not posts:
                    return _ToolOutcome(content=f"Zoro 報：Reddit 上找不到「{query}」相關熱門貼文")

                lines = [f"Zoro 報 Reddit「{query}」（{source_label}，{len(posts)} 篇）："]
                for p in posts[:10]:
                    title = p.get("title", "")
                    url = p.get("url", "")
                    score = p.get("score", 0)
                    comments = p.get("num_comments", 0)
                    sub = p.get("subreddit", "")
                    lines.append(
                        f"- [{title}]({url}) — {score} upvote / {comments} comment / r/{sub}"
                    )
                content = "\n".join(lines)

            else:  # keyword_research
                from agents.zoro.keyword_research import research_keywords

                data = research_keywords(query, content_type="blog")
                if not data:
                    return _ToolOutcome(content=f"Zoro keyword research 失敗：「{query}」")
                keywords = data.get("keywords", [])[:10]
                titles = data.get("blog_titles", [])[:5]
                used = data.get("sources_used", [])
                failed = data.get("sources_failed", [])
                summary = (data.get("analysis_summary", "") or "")[:500]
                lines = [
                    f"Zoro 報完整關鍵字研究「{query}」：",
                    f"- Keywords (top 10): {keywords}",
                    f"- Blog title 建議 (top 5): {titles}",
                    f"- Sources used: {used}",
                ]
                if failed:
                    lines.append(f"- Sources failed: {failed}")
                if summary:
                    lines.append(f"- Analysis: {summary}")
                content = "\n".join(lines)

        except Exception as e:
            logger.exception(f"ask_zoro {capability} failed for query={query!r}")
            return _ToolOutcome(content=f"Zoro 執行 {capability} 失敗：{e}", is_error=True)

        return _ToolOutcome(
            content=content,
            event={
                "name": "ask_zoro",
                "payload": {"query": query, "capability": capability},
                "log": f"ask_zoro: {capability} {query!r}",
            },
        )


# ── Utilities ────────────────────────────────────────────────────────


def _build_date_context() -> str:
    """今日日期資訊，注入到 user message（而非 system）以保持 system prompt 可快取。

    形狀變更時必須同步更新 ``_DATE_BLOCK_RE`` — 否則 :func:`_refresh_context_preamble`
    會停止辨識舊區塊，跨日對話又會回到讀取過期日期的狀態。
    """
    _weekday_zh = {0: "週一", 1: "週二", 2: "週三", 3: "週四", 4: "週五", 5: "週六", 6: "週日"}
    now = datetime.now(ZoneInfo("Asia/Taipei"))
    today_str = now.strftime("%Y-%m-%d")
    today_zh = _weekday_zh[now.weekday()]
    date_lines = []
    for i in range(14):
        d = now + timedelta(days=i)
        label = "今天" if i == 0 else ("明天" if i == 1 else "")
        suffix = f"（{label}）" if label else ""
        date_lines.append(f"  {d.strftime('%Y-%m-%d')} {_weekday_zh[d.weekday()]}{suffix}")
    date_table = "\n".join(date_lines)
    return (
        f"## 今日資訊\n"
        f"今天是 {today_str}（{today_zh}）。\n\n"
        f"未來 14 天日期對照表（直接查，不要自行推算）：\n{date_table}"
    )


# messages[0] 開頭那段 context preamble 的形狀。這兩個 pattern 必須跟
# _build_date_context() / agent_memory.format_as_context() 的輸出對齊——
# tests/test_gateway_handlers.py 的 refresh 測試會抓形狀漂移。
_DATE_BLOCK_RE = re.compile(
    r"## 今日資訊\n"
    r"今天是 [^\n]*\n"
    r"\n"
    r"未來 \d+ 天日期對照表[^\n]*"
    r"(?:\n {2}\d{4}-\d{2}-\d{2}[^\n]*)+"
)
# 記憶區塊沒有固定行數，用「到第一個空行為止」界定——preamble 各段本來就是
# 用 "\n\n" 串接的，空行正好是段落邊界。
_MEMORY_BLOCK_RE = re.compile(r"## 你記得關於使用者的事(?:(?!\n\n).)*", re.DOTALL)


def _build_context_preamble(user_id: str) -> list[str]:
    """組出要放在使用者原話前面的 context 區塊（日期、記憶）。"""
    parts = [_build_date_context()]
    memory_context = agent_memory.format_as_context("nami", user_id)
    if memory_context:
        parts.append(memory_context)
    return parts


def _strip_context_preamble(content: str) -> str:
    """把 messages[0] 的 context 區塊拆掉，只留使用者原本說的話。"""
    stripped = _DATE_BLOCK_RE.sub("", content, count=1)
    stripped = _MEMORY_BLOCK_RE.sub("", stripped, count=1)
    return stripped.lstrip("\n")


def _refresh_context_preamble(messages: list[dict], user_id: str) -> list[dict]:
    """回傳把 messages[0] 的日期／記憶換成當下值的新 list。

    為什麼是「換掉」而不是「每輪再附一份」：conversation state 的 idle timeout 是
    24 小時（``gateway/conversation_state.py``），跨日續談時 messages[0] 裡那句
    「今天是 <昨天>」仍是 context 中唯一的日期權威，模型會照著用——2026-07-29
    就是這樣把電子報排到 07-28。附加新區塊只會讓 context 同時存在兩個互相矛盾的
    「今天」，這裡直接把過期那份換掉，全程只留一個日期事實。

    不影響 prompt caching：``call_claude_with_tools`` 的 cache_control 打在 system
    上，render order 是 tools → system → messages，改 messages 不會動到那個 prefix。
    """
    if not messages:
        return messages
    first = messages[0]
    content = first.get("content")
    if not isinstance(content, str):
        # tool_result 之類的 block list 不會是 preamble 的位置；保守跳過。
        return messages
    parts = [*_build_context_preamble(user_id), _strip_context_preamble(content)]
    return [{**first, "content": "\n\n".join(parts)}, *messages[1:]]


def _slugify(title: str) -> str:
    slug = re.sub(r"[^\w一-鿿\-]", " ", title)
    slug = re.sub(r"\s+", "-", slug.strip())
    return slug[:60] or "untitled"


# 修修 2026-08-29 稽核：行事曆建任務原本走 _slugify（空格→連字號），寫出
# 「寫訪綱---程世嘉.md」這種檔名。專案歸屬是雙寫慣例（檔名前綴「{專案} - 」+
# frontmatter projects:），slug 化把前綴的空格吃掉 ⇒ 連備援的檔名比對也失效。
# 實測 vault 26 個任務 0 個歸得到專案，主因就是這條路。改用與
# shared.project_writer.create_task 完全相同的檔名規則。
_FILENAME_UNSAFE = re.compile(r'[\\/:*?"<>|\r\n\t]')


def _task_project(fm: dict) -> str | None:
    """從 frontmatter 的 ``projects:`` 取出專案名（去 wikilink / 別名 / 路徑前綴）。"""
    raw = fm.get("projects")
    if isinstance(raw, list) and raw:
        raw = raw[0]
    name = strip_wikilink(raw)
    if "/" in name:  # [[Projects/肌酸的妙用]] 這種路徑式連結
        name = name.rsplit("/", 1)[-1]
    return unicodedata.normalize("NFC", name) or None


def _task_basename(title: str, project: str | None = None) -> str:
    """Task 檔名 — 與 ``shared.project_writer.create_task`` 同一條規則。"""
    title = unicodedata.normalize("NFC", title).strip()
    project = unicodedata.normalize("NFC", project).strip() if project else None
    base = f"{project} - {title}" if project else title
    base = _FILENAME_UNSAFE.sub(" ", base)
    base = re.sub(r"\s+", " ", base).strip()
    return base[:120] or _slugify(title)


# 撞名分流引導（is_done 分支）預設用 YYYY-MM-DD 帶日期新標題，但每週固定
# 節奏的任務用 ISO 週號比日期更好認、更好比對「這是哪一週那一篇」（修修
# 2026-08-10 裁決，例：「寫電子報 26W33」）。只對這個明確 allowlist 生效——
# 一次性撞名（如「訪問某人」）沒有週期性，日期比週號更直覺，不要一概而論。
_WEEKLY_RECURRING_TASK_TITLES = {"寫電子報"}


def _dated_title_suggestion(title: str, now: datetime) -> str:
    """撞名分流訊息裡建議的新標題後綴：週期性任務用 ISO 週號，其餘用日期。"""
    if title.strip() in _WEEKLY_RECURRING_TASK_TITLES:
        iso = now.isocalendar()
        return f"{title} {iso.year % 100:02d}W{iso.week:02d}"
    return f"{title} {now:%Y-%m-%d}"


def _stringify_fm_dates(fm: dict) -> dict:
    """yaml.safe_load 會把 2026-04-23 解析成 date 物件，寫回前先轉字串。"""
    import datetime as _dt

    return {
        k: v.isoformat() if isinstance(v, (_dt.date, _dt.datetime)) else v for k, v in fm.items()
    }


def _ambiguous_delete_outcome(kind: str, title: str, matches: list[tuple[str, dict]]):
    listing = "".join(f"\n  - {fm.get('title', rel)}（{rel}）" for rel, fm in matches)
    return _ToolOutcome(
        content=(
            f"沒有刪。標題含「{title}」的 {kind} 有 {len(matches)} 個：{listing}\n"
            "請問使用者要刪哪一個，再用完整標題呼叫。"
        ),
        is_error=True,
    )


def _title_matches(query_lower: str, candidate: object) -> bool:
    """標題雙向子字串比對（撞名 / 找既有 task、project 用）。

    2026-11-08 事故：vault 裡一個沒有 frontmatter 的 task 檔（直接貼逐字稿的
    「寫《財富階梯》書籍介紹逐字稿-v2-4700字.md」）title 取出來是空字串，
    而 ``"" in 任何字串`` 恆為 True —— 於是 Nami 排的每個行事曆（回覆課程留言、
    W46 電子報…）全被判成跟它撞名。空標題（含沒有 title、``title: null``）一律不算。
    """
    if candidate is None:
        return False
    cand = str(candidate).strip().lower()
    query = query_lower.strip()
    if not cand or not query:
        return False
    return cand == query or query in cand or cand in query


def _extract_frontmatter(content: str) -> dict:
    if not content.startswith("---"):
        return {}
    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}
    try:
        import yaml

        return yaml.safe_load(parts[1]) or {}
    except Exception:
        return {}


def _to_vault_relative(path: Path) -> str:
    """把 absolute Path 轉成 vault-relative 字串（供訊息顯示）。"""
    parts = path.parts
    for marker in ("Projects", "TaskNotes"):
        if marker in parts:
            idx = parts.index(marker)
            return "/".join(parts[idx:])
    return path.name


def _fmt_event_time(start: str, end: str) -> str:
    """格式化事件時間給使用者看（Asia/Taipei，精簡）。"""
    try:
        s = datetime.fromisoformat(start.replace("Z", "+00:00"))
        e = datetime.fromisoformat(end.replace("Z", "+00:00"))
        if s.tzinfo is not None:
            tz = ZoneInfo("Asia/Taipei")
            s = s.astimezone(tz)
            e = e.astimezone(tz)
        if s.date() == e.date():
            return f"{s.strftime('%m/%d %H:%M')}-{e.strftime('%H:%M')}"
        return f"{s.strftime('%m/%d %H:%M')} 至 {e.strftime('%m/%d %H:%M')}"
    except Exception:
        # 全日事件是 YYYY-MM-DD 格式，無時間
        return f"{start} 至 {end}"


def _parse_iso_local(s: str, tz: ZoneInfo) -> datetime:
    """ISO 字串轉 datetime，無時區時假設為 ``tz``。"""
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt


def _strip_tz(iso_str: str) -> str:
    """剝掉 ISO 字串的時區，對齊 Obsidian task scheduled 格式。

    ``2026-04-25T15:00:00+08:00`` → ``2026-04-25T15:00:00``
    ``2026-04-25T15:00:00Z``      → ``2026-04-25T15:00:00``
    無 tz 原樣回。全日事件 (``2026-04-25``) 原樣回。
    """
    if not iso_str:
        return iso_str
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    except ValueError:
        return iso_str
    if dt.tzinfo is None:
        return iso_str
    local = dt.astimezone(ZoneInfo("Asia/Taipei"))
    return local.strftime("%Y-%m-%dT%H:%M:%S")


# ── ADR-041 v3-D: Nami writes the per-entry plan[] projection, not the retired
#    task-level scheduled mirror. These build/read plan entries in the SAME shape
#    the Bridge writes (shared.weekly_writer): date + pomodoros + start/end with the
#    Asia/Taipei offset + calendar_event_id. One 🍅 = 30 min. ─────────────────────

_BLOCK_MIN_PER_POM = 30  # matches shared.weekly_writer.CALENDAR_BLOCK_MINUTES_PER_POMODORO


def _event_dt_taipei(iso_str: str) -> datetime | None:
    """Parse a Google RFC3339 datetime into an Asia/Taipei-aware datetime; None for
    an all-day date string or anything unparseable."""
    if not iso_str or "T" not in iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo("Asia/Taipei"))
    return dt.astimezone(ZoneInfo("Asia/Taipei"))


def _event_to_plan_entry(event: CalendarEvent) -> dict:
    """A v3 plan[] entry from a calendar event (ADR-041 v3-D): date + derived
    pomodoros (duration ÷ 30, ≥1) + start/end (ISO seconds WITH the Taipei offset,
    byte-aligned with shared.weekly_writer._iso_with_offset) + calendar_event_id.
    An all-day / unparseable start degrades to a bare linked entry (no time)."""
    start_dt = _event_dt_taipei(event.start)
    if start_dt is None:
        return {"calendar_event_id": event.id}
    end_dt = _event_dt_taipei(event.end)
    if end_dt is not None and end_dt > start_dt:
        pom = max(1, round((end_dt - start_dt).total_seconds() / 60 / _BLOCK_MIN_PER_POM))
    else:
        pom = 1
        end_dt = start_dt + timedelta(minutes=_BLOCK_MIN_PER_POM)
    return {
        "date": start_dt.date().isoformat(),
        "pomodoros": pom,
        "start": start_dt.isoformat(timespec="seconds"),
        "end": end_dt.isoformat(timespec="seconds"),
        "calendar_event_id": event.id,
    }


def find_task_by_title(title: str, directory: str = TASK_DIR) -> tuple[str, dict, str] | None:
    """以 title 搜尋 task 檔案，回傳 (relative_path, frontmatter, body) 或 None。

    模組層級（原 ``NamiHandler._find_task_by_title`` 的本體）——Sanji 開內部會議建 Task 前
    也要用它查撞名。"""
    title_lower = title.lower()
    for f in list_files(directory):
        rel = f"{directory}/{f.name}"
        content = read_page(rel)
        if not content:
            continue
        fm = _extract_frontmatter(content)
        if _title_matches(title_lower, fm.get("title")):
            parts = content.split("---", 2)
            body = parts[2].strip() if len(parts) >= 3 else ""
            return rel, fm, body
    return None


def write_calendar_linked_task(
    rel_path: str,
    event: CalendarEvent,
    category: str = "work",
    project: str | None = None,
    body: str = "",
) -> None:
    """建立 calendar-linked task。v3-D：排程寫進 per-entry ``plan[]``（date /
    pomodoros / start / end / calendar_event_id），不再寫 task 層級的
    scheduled 鏡像——與 Bridge 的多事件模型同一個來源（ADR-041 v3）。``category``
    由 LLM 依事件內容判斷（只有 work 計入 🍅 統計），與 ``create_task`` 同源。"""
    plan_entry = _event_to_plan_entry(event)
    # 修修 2026-08-29 稽核：frontmatter 改由 render_task 產生（＝ Bridge 新增任務 /
    # Nami create_task 用的同一個 renderer），這樣「{專案} - {任務}」的標題前綴與
    # projects: [[…]] 的雙寫慣例才會跟其他路徑一致；原本手寫的 dict 沒有 projects
    # 欄位，行事曆建的任務因此永遠歸不到專案。
    from shared.lifeos_writer import render_task

    frontmatter, _ = render_task(
        project,
        event.title,
        estimated_pomodoros=int(plan_entry.get("pomodoros") or 0),
        priority="normal",
        category=category,
    )
    frontmatter["plan"] = [plan_entry]
    write_page(rel_path, frontmatter, body)


def _plan_entries(fm: dict) -> list[dict]:
    """The task's plan[] as a list of dicts (defensive against None / scalars)."""
    return [e for e in (fm.get("plan") or []) if isinstance(e, dict)]


def _stringify_plan(plan: list[dict]) -> list[dict]:
    """yaml.safe_load turns ``date: 2026-06-05`` into a date object; normalise each
    entry's date/start/end back to ISO strings before write-back so the vault file
    stays string-uniform (matching what the Bridge writer produces)."""
    import datetime as _dt

    out = []
    for e in plan:
        out.append(
            {
                k: (v.isoformat() if isinstance(v, (_dt.date, _dt.datetime)) else v)
                for k, v in e.items()
            }
        )
    return out


def _plan_scheduled_display(fm: dict) -> str:
    """The earliest scheduled moment to show in list_tasks — derived from plan[]
    (v3) with a fallback to the legacy task-level ``scheduled`` mirror."""
    moments = []
    for e in _plan_entries(fm):
        when = e.get("start") or e.get("date")
        if when:
            moments.append(str(when))
    if moments:
        earliest = sorted(moments)[0]
        return _strip_tz(earliest) if "T" in earliest else earliest
    return str(fm.get("scheduled", ""))


# ── Deprecated alias（for backward-compat with old tests/imports） ─────

PROJECT_BOOTSTRAP_FLOW = NAMI_AGENT_FLOW  # 舊 flow name；保留以免 break import
