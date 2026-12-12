"""gateway/handlers/sanji.py — SanjiHandler 單元測試。"""

from __future__ import annotations

from unittest.mock import patch

from gateway.handlers.sanji import SanjiHandler


def test_sanji_handler_registered():
    """Sanji 有註冊進 handler registry。"""
    from gateway.handlers import get_handler

    handler = get_handler("sanji")
    assert isinstance(handler, SanjiHandler)


def test_sanji_handle_calls_facade_with_persona():
    handler = SanjiHandler()

    with patch("gateway.handlers.sanji.ask", return_value="Sanji 的回覆") as m_ask:
        response = handler.handle(intent="general", text="最近很累", user_id="U123")

    assert response.text == "Sanji 的回覆"
    assert response.continuation is None  # P1 不做多輪
    # 系統 prompt 應該是 persona（至少含「Sanji」或「廚師」）
    kwargs = m_ask.call_args.kwargs
    assert kwargs["prompt"] == "最近很累"
    system = kwargs.get("system", "")
    assert "Sanji" in system or "廚師" in system


def test_sanji_handle_catches_llm_error():
    """LLM 掛了要回一個友好的錯誤訊息，不能直接 raise 穿出 handler。"""
    handler = SanjiHandler()

    with patch("gateway.handlers.sanji.ask", side_effect=RuntimeError("xAI 503")):
        response = handler.handle(intent="general", text="hi", user_id="U123")

    assert "廚房" in response.text or "狀況" in response.text
    assert "xAI 503" in response.text  # 錯誤資訊要透傳方便 debug


def test_sanji_handle_declares_interactive_call_class():
    """ADR-070 D5：修修此刻在等 Slack 回覆，call_class 要是 interactive。"""
    handler = SanjiHandler()

    with patch("gateway.handlers.sanji.ask", return_value="ok") as m_ask:
        handler.handle(intent="general", text="hi", user_id="U123")

    assert m_ask.call_args.kwargs["call_class"] == "interactive"


def test_sanji_handle_routes_to_l1_under_gateway_group(monkeypatch):
    """ADR-070 S1a：gateway process 下，Sanji 的預設 Claude model 改走訂閱（L1）。"""
    from shared.llm_context import set_runtime_group

    monkeypatch.delenv("MODEL_SANJI", raising=False)
    set_runtime_group("gateway")
    handler = SanjiHandler()
    calls: list[tuple[str, str]] = []

    def _fake_run_text(prompt, **kwargs):
        calls.append((kwargs["model"], kwargs["call_class"]))
        return "Sanji 的回覆"

    with patch("shared.agent_sdk.run_text", side_effect=_fake_run_text):
        response = handler.handle(intent="general", text="最近很累", user_id="U123")

    assert response.text == "Sanji 的回覆"
    assert calls == [("claude-sonnet-4-6", "interactive")]


def test_sanji_handle_sets_current_agent_to_sanji():
    """thread-local agent 要在 ask 被呼叫前設成 'sanji'。

    這樣 llm facade 才會走 MODEL_SANJI env → Grok，cost DB 也會記對 agent。
    """
    handler = SanjiHandler()
    captured_agent: list[str | None] = []

    def fake_ask(**kwargs):
        from shared.llm_context import get_current_agent

        captured_agent.append(get_current_agent())
        return "x"

    with patch("gateway.handlers.sanji.ask", side_effect=fake_ask):
        handler.handle(intent="general", text="hi", user_id="U123")

    assert captured_agent == ["sanji"]


# ── 聊天模式沒有工具（2026-12-06：Sanji 在 Slack 上用文字假裝呼叫工具）──────────

FAKE_REPLY = """等一下，我先確認一下明天的行事曆狀況！

<function_calls>
<invoke name="bash">
<parameter name="cmd">which gcalcli</parameter>
</invoke>
</function_calls>
<function_returns>
/usr/bin/cal
</function_returns>

修修船長，我這邊找不到行事曆工具。"""


def test_sanji_chat_system_prompt_says_no_tools_after_memory():
    """「沒有工具」要放在記憶之後，壓過記憶裡「排程前必須呼叫工具查行事曆」。"""
    from gateway.handlers import sanji as sanji_mod

    with (
        patch.object(sanji_mod, "get_context", return_value="## 共用背景知識"),
        patch.object(
            sanji_mod.agent_memory,
            "format_as_context",
            return_value="- [decision] 排程前確認行事曆規則：排行程前必須先呼叫工具確認",
        ),
        patch("gateway.handlers.sanji.ask", return_value="ok") as m_ask,
    ):
        SanjiHandler().handle(intent="general", text="hi", user_id="U123")

    system = m_ask.call_args.kwargs["system"]
    assert system.endswith(sanji_mod.CHAT_MODE_NOTE)
    assert system.index("排程前確認行事曆規則") < system.index("沒有任何工具")


def test_sanji_chat_fake_tool_call_reply_is_replaced():
    from gateway.handlers import sanji as sanji_mod

    with patch("gateway.handlers.sanji.ask", return_value=FAKE_REPLY):
        response = SanjiHandler().handle(intent="general", text="聊聊", user_id="U123")

    assert response.text == sanji_mod.FAKE_TOOL_REPLY
    assert "<" not in response.text
    assert "開個會" in response.text


def test_sanji_chat_meeting_example_in_hint_really_triggers_meeting_flow():
    """提示裡教的那句話，一定要真的能進開會流程。"""
    from gateway.handlers import sanji_meeting
    from gateway.handlers.sanji import MEETING_EXAMPLE

    assert sanji_meeting.has_trigger_keyword(MEETING_EXAMPLE)


def test_sanji_chat_normal_reply_untouched():
    with patch("gateway.handlers.sanji.ask", return_value="睡得好嗎？先從睡前一小時關螢幕開始。"):
        response = SanjiHandler().handle(intent="general", text="最近很累", user_id="U123")

    assert response.text == "睡得好嗎？先從睡前一小時關螢幕開始。"


def test_has_fake_tool_call_variants():
    from gateway.handlers.sanji import has_fake_tool_call

    assert has_fake_tool_call("<function_calls>")
    assert has_fake_tool_call("</invoke>")
    assert has_fake_tool_call("< function_results >")
    assert not has_fake_tool_call("晚上 8 點 < 9 點")
    assert not has_fake_tool_call("")
