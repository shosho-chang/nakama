"""Sanji handler — 社群廚師角色的對話回覆。

第一版（Q3 P1）：不做 tool use，單純載 persona + 走 facade 生回覆。
facade 依 MODEL_SANJI env 自動把 Sanji 路到 Grok（見 shared/llm_router.py）。

之後（P2/P3）可加社群監控 tool（讀 Fluent Community REST、偵測未回覆）。

多輪流程（執行端在 freedom-fleet，見 ``shared/fleet_events.py``）：
- 建社群活動：含建活動關鍵字（``sanji_event.TRIGGER_KEYWORDS``）→ ``sanji_event``
  （flow_name = ``event_draft``，發「待審核」活動）
- 開內部會議：含開會關鍵字（``sanji_meeting.TRIGGER_KEYWORDS``）或一般說法
  （「安排明天 2 點的週會」，見 ``sanji_meeting.is_meeting_request``）→ ``sanji_meeting``
  （flow_name = ``internal_meeting``，只開 Zoom＋開會前私訊提醒與會者；誰叫 Sanji 開會誰就是發起人）
其他訊息照舊走聊天。

聊天模式**沒有任何工具**（L1 ``tools=[]``，見 ``shared/agent_sdk.py``）。2026-12-06 Sanji 被記憶裡
「排程前必須呼叫工具查行事曆」帶著，在 Slack 上用文字假裝呼叫工具、自己編結果；所以 system prompt
最後加 :data:`CHAT_MODE_NOTE`，回覆裡要是還出現工具呼叫格式就整段換成 :data:`FAKE_TOOL_REPLY`。

私訊另外先問 freedom-fleet（``preempt_dm``）：會議紀錄送審中，核准人（曉宣）回「核准」或說要改哪裡；
有行動項目的人回「1 做完了」「待辦」——這些由 freedom-fleet 記錄，Sanji 只轉回覆。
私訊「直播做成字幕版」（直播錄影 → 字幕版課程）也走同一條 ``preempt_dm``：
``fleet.minutes.tracker dm`` 會先轉給 ``fleet.livestream.queue``，由 freedom-fleet 在桌機背景
照 ``livestream-course`` skill 跑（見 ``docs/plans/2026-11-19-livestream-to-course.md`` S4）。
"""

from __future__ import annotations

import re

from gateway.handlers import sanji_event, sanji_meeting
from gateway.handlers.base import BaseHandler, HandlerResponse
from shared import agent_memory, fleet_events
from shared.llm import ask
from shared.llm_context import set_current_agent
from shared.log import get_logger
from shared.memory import get_context
from shared.prompt_loader import load_prompt

logger = get_logger("nakama.gateway.sanji")

SANJI_MAX_TOKENS = 1024

MEETING_EXAMPLE = "開個會：週會，下週一 14:00，與會者 曉宣、修修"

# 放在 system prompt 最後：記憶裡的規則（例如 Nami 的「排程前必須呼叫工具查行事曆」）壓不過它
CHAT_MODE_NOTE = f"""## 這段對話的限制（系統說明，優先於上面所有內容與記憶）

你現在是純聊天模式，**手上沒有任何工具**：不能查行事曆、不能執行指令、不能讀檔案、不能建立任何東西。
- 絕對不要輸出工具呼叫的格式（例如 <function_calls>、<invoke>），也不要假裝查過、做過任何事。
- 記憶裡「排程前要先查行事曆」這類規則，是開會／建活動流程自動會做的事，不是你在聊天裡要做的。
- 對方想開內部會議：請他用一句話重講，例如「{MEETING_EXAMPLE}」，
  這樣會進開會流程，自動查修修的行事曆、開 Zoom、寄邀請。
- 對方想建社群活動：請他說「建活動」，加上活動內容。"""

FAKE_TOOL_REPLY = (
    "（剛剛差點假裝去查資料——聊天模式我手上其實沒有工具，什麼都查不了。）\n"
    f"要開內部會議，請用一句話重講，例如：「{MEETING_EXAMPLE}」，"
    "我會自動查修修的行事曆、開 Zoom、寄邀請。\n"
    "要建社群活動，請說「建活動」，加上活動內容。"
)

# 模型在沒有工具時用文字「演」出來的工具呼叫（含結果區塊）
_FAKE_TOOL_RE = re.compile(
    r"<\s*/?\s*(?:antml:)?(?:function_calls|invoke|function_results|function_returns)\b",
    re.IGNORECASE,
)


def has_fake_tool_call(reply: str) -> bool:
    """回覆裡有沒有用文字寫出來的工具呼叫格式。"""
    return bool(_FAKE_TOOL_RE.search(reply or ""))


class SanjiHandler(BaseHandler):
    """Sanji：社群對話 handler（第一版無 tool use）。"""

    agent_name = "sanji"
    supported_intents = ["general", "community_chat", "wellness_qa", "brainstorm_participant"]

    def handle(self, intent: str, text: str, user_id: str) -> HandlerResponse:
        set_current_agent("sanji")

        if sanji_event.is_event_request(text):
            return sanji_event.start_flow(text, user_id)
        if sanji_meeting.is_meeting_request(text):
            return sanji_meeting.start_flow(text, user_id)

        try:
            system = load_prompt("sanji", "persona")
        except FileNotFoundError:
            logger.error("sanji persona prompt missing — fallback minimal")
            system = "你是 Sanji，張修修海賊團的廚師，負責自由艦隊社群。用繁體中文。"

        # 注入 shared 記憶（修修是誰）+ Sanji 的 SQLite 記憶
        mem_parts = [
            p for p in [get_context("sanji"), agent_memory.format_as_context("sanji", user_id)] if p
        ]
        if mem_parts:
            system = system + "\n\n" + "\n\n".join(mem_parts)
        system = system + "\n\n" + CHAT_MODE_NOTE

        try:
            reply = ask(
                prompt=text, system=system, max_tokens=SANJI_MAX_TOKENS, call_class="interactive"
            )
        except Exception as e:
            logger.error(f"sanji ask failed: {e}", exc_info=True)
            reply = f"（抱歉，廚房臨時出狀況：{e}。稍後再試一次。）"

        if has_fake_tool_call(reply):
            logger.warning(
                f"sanji chat reply contained fake tool-call markup; replaced user={user_id} "
                f"chars={len(reply)}"
            )
            reply = FAKE_TOOL_REPLY

        return HandlerResponse(text=reply)

    def preempt_dm(self, text: str, user_id: str, *, in_flow: bool) -> HandlerResponse | None:
        """會議紀錄審核／行動項目的私訊先交給 freedom-fleet 判斷；建活動、開會議照原本流程。"""
        if not text.strip():
            return None
        if sanji_event.is_event_request(text) or sanji_meeting.has_trigger_keyword(text):
            return None
        reply = fleet_events.minutes_dm(user_id, text, in_flow=in_flow)
        return HandlerResponse(text=reply) if reply else None

    def preempt_mention(self, text: str, user_id: str) -> HandlerResponse | None:
        """頻道裡「@Sanji 3 做完了」「@Sanji 待辦」先交給 freedom-fleet；其他照原本流程。"""
        if not text.strip():
            return None
        if sanji_event.is_event_request(text) or sanji_meeting.has_trigger_keyword(text):
            return None
        reply = fleet_events.minutes_mention(user_id, text)
        return HandlerResponse(text=reply) if reply else None

    def continue_flow(
        self,
        flow_name: str,
        state: dict,
        text: str,
        user_id: str,
    ) -> HandlerResponse:
        """接續建活動／開會議流程；其他 flow 不支援（bot 會結束該 conversation）。"""
        if flow_name == sanji_event.FLOW_NAME:
            set_current_agent("sanji")
            return sanji_event.continue_flow(state, text, user_id)
        if flow_name == sanji_meeting.FLOW_NAME:
            set_current_agent("sanji")
            return sanji_meeting.continue_flow(state, text, user_id)
        return super().continue_flow(flow_name, state, text, user_id)
