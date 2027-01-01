"""LLM cost tracking 統一入口 — 把每次 call 的 usage 寫進 state.api_calls
+ 可選的 thread-local buffer。

各 provider client 在抽完 token 數後 call :func:`record_call`，不要再各自
``try: from shared.state import record_api_call`` 重複那段樣板。

設計約束：
- ``record_call`` 失敗（例如 SQLite 暫時不可寫）**不影響主流程**（保留既
  有語意，主路徑只記 debug log）。
- 不依賴任何 provider SDK — 只吃已抽好的整數 token 數，避免 leak provider
  細節到這層。
"""

from __future__ import annotations

from shared.llm_context import (
    get_current_agent,
    get_current_run_id,
    get_scope_json,
    get_usage_buffer,
)
from shared.log import get_logger

logger = get_logger("nakama.llm_observability")


def record_call(
    *,
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    latency_ms: int = 0,
    auth_requested: str | None = None,
    auth_actual: str | None = None,
    fallback_reason: str | None = None,
    cost_usd: float | None = None,
    lane_actual: str | None = None,
    model_actual: str | None = None,
    rate_limit_status: str | None = None,
    rate_limit_type: str | None = None,
    rate_limit_resets_at: int | None = None,
) -> None:
    """記錄一次 LLM call 的 usage。

    Agent / run_id 從 thread-local context 讀取（由
    :func:`shared.llm_context.set_current_agent` 設定）。沒有 agent
    context 時 fallback 到 ``"unknown"``。

    Args:
        model: model ID（``claude-sonnet-4-...``、``gemini-2.5-pro`` 等）
        input_tokens: 不含 cache_read 的實際計費 input
        output_tokens: 含 thinking / reasoning token（reasoning model 主成本）
        cache_read_tokens: 從 prompt cache 命中的 token（單獨計費）
        cache_write_tokens: 寫入 prompt cache 的 token（部分 provider 沒有
            這個概念，傳 0）
        latency_ms: end-to-end 含 retry 的延遲
        auth_requested: ADR-026 router 解析出的 policy（``api`` /
            ``subscription_preferred`` / ``subscription_required``）。``None``
            代表 caller 尚未升級到 auth-aware dispatch。
        auth_actual: 實際走的 dispatch path（``api`` / ``subscription``）。
            soft-downgrade 後與 requested 不一致時，搭配 ``fallback_reason``
            觀察。
        fallback_reason: 降級原因 enum（``NO_OAUTH_TOKEN`` /
            ``PROVIDER_NOT_SUPPORTED`` / ``CLI_BINARY_NOT_FOUND`` /
            ``CLI_SUBPROCESS_ERROR`` / ``CLI_AUTH_EXPIRED`` /
            ``TOOL_USE_NOT_SUPPORTED_VIA_CLI``）。沒降級時 ``None``。
        cost_usd: provider 回報的『實際』USD 花費（目前只有 OpenRouter transport
            帶值）。``None`` 表示無實際 cost，cost panel 改用 ``pricing.calc_cost`` 估算。
        lane_actual: ADR-070 的 lane（``subscription`` / ``openrouter``）；舊路徑 ``None``。
        model_actual: 實際跑的 model id（L1 讀 ``AssistantMessage.model``；別名在這裡
            才看得到解析結果）。
        rate_limit_status / rate_limit_type / rate_limit_resets_at: 該次呼叫最後一個
            ``RateLimitEvent.rate_limit_info`` 的 ``status`` / ``rate_limit_type`` /
            ``resets_at``（epoch 秒），給 ADR-070 D5 用。

    Side effects:
        - 若 context ``usage_buffer`` 已啟用（opt-in tracking），append
          一筆紀錄
        - 寫一筆 row 到 ``state.api_calls``（失敗時 debug log，不 raise）
    """
    # 1) Opt-in buffer（給 skill / script 算單次成本用）
    buf = get_usage_buffer()
    if buf is not None:
        buf.append(
            {
                "model": model,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_read_tokens": cache_read_tokens,
                "cache_write_tokens": cache_write_tokens,
                "cost_usd": cost_usd,
            }
        )

    # 2) 寫進 state.db（失敗不 raise — cost tracking 不可影響主流程）
    try:
        from shared.state import record_api_call

        agent = get_current_agent() or "unknown"
        run_id = get_current_run_id()
        # ADR-030 follow-up #700: surface per-call audit scope when caller
        # has populated it via contextvars. Mirrors agent/run_id
        # pattern. None for the typical non-scoped LLM call.
        scope_json = get_scope_json()
        record_api_call(
            agent=agent,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            run_id=run_id,
            cache_read_tokens=cache_read_tokens,
            cache_write_tokens=cache_write_tokens,
            latency_ms=latency_ms,
            auth_requested=auth_requested,
            auth_actual=auth_actual,
            fallback_reason=fallback_reason,
            scope_json=scope_json,
            cost_usd=cost_usd,
            lane_actual=lane_actual,
            model_actual=model_actual,
            rate_limit_status=rate_limit_status,
            rate_limit_type=rate_limit_type,
            rate_limit_resets_at=rate_limit_resets_at,
        )
    except Exception as e:
        logger.warning("cost tracking 失敗（忽略）：%s", e)
