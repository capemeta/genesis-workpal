"""Unit tests for OutputLimitRecoveryRail (finish_reason=length recovery)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.common.exception.errors import build_error
from openjiuwen.core.foundation.llm import AssistantMessage, UserMessage
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, AgentCallbackEvent, rail

from jiuwenswarm.genesis_output_limit_rail import (
    OutputLimitRecoveryRail,
    extract_output_limit_info,
)


class _FakeContext:
    def __init__(self, messages=None) -> None:
        self._messages = list(messages or [])

    def get_messages(self):
        return list(self._messages)

    async def add_messages(self, msg):
        if isinstance(msg, list):
            self._messages.extend(msg)
        else:
            self._messages.append(msg)

    def set_messages(self, messages):
        self._messages = list(messages)


def _make_ctx(*, language: str = "cn", content: str = "", extra: dict | None = None):
    agent = SimpleNamespace(system_prompt_builder=SimpleNamespace(language=language))
    inputs = SimpleNamespace(response=AssistantMessage(content=content, tool_calls=[]))
    context = _FakeContext([UserMessage(content="analyze orders")])
    return AgentCallbackContext(
        agent=agent,
        inputs=inputs,
        session=SimpleNamespace(),
        context=context,
        extra=extra if extra is not None else {},
    )


def _make_length_error(output_tokens: int = 32768, finish_reason: str = "length"):
    return build_error(
        StatusCode.MODEL_CALL_FAILED,
        error_msg=(
            f"model hit its output limit (finish_reason={finish_reason}, output_tokens={output_tokens}) "
            "before completing the response"
        ),
        details={"finish_reason": finish_reason, "output_tokens": output_tokens},
    )


def test_extract_output_limit_info_matches_details_message_and_ignores_other_errors() -> None:
    err = _make_length_error(32768, "length")
    assert extract_output_limit_info(err) == ("length", 32768)

    wrapped = RuntimeError("outer")
    wrapped.__cause__ = _make_length_error(16384, "max_tokens")
    assert extract_output_limit_info(wrapped) == ("max_tokens", 16384)

    text_only = RuntimeError("model hit its output limit (finish_reason=length, output_tokens=8192) before completing")
    assert extract_output_limit_info(text_only) == ("length", 8192)

    assert extract_output_limit_info(RuntimeError("rate limit 429")) is None
    assert extract_output_limit_info(None) is None


@pytest.mark.asyncio
async def test_output_limit_recovery_retries_up_to_limit_and_replaces_guidance() -> None:
    recovery_rail = OutputLimitRecoveryRail(max_consecutive_retries=2, max_total_retries=4, retry_delay_seconds=0.0)
    ctx = _make_ctx(language="cn", content="")

    # Attempt 1: requests retry and injects guidance message.
    ctx.exception = _make_length_error(32768)
    await recovery_rail.on_model_exception(ctx)
    req1 = ctx.consume_retry_request()
    assert req1 is not None
    msgs1 = ctx.context.get_messages()
    assert len(msgs1) == 2
    assert "32768 tokens" in msgs1[-1].content
    assert "1/2" in msgs1[-1].content

    # Failed after_model_call MUST NOT reset the consecutive retry counter.
    await recovery_rail.after_model_call(ctx)

    # Attempt 2: replaces previous recovery message instead of stacking duplicates.
    ctx.exception = _make_length_error(32768)
    await recovery_rail.on_model_exception(ctx)
    req2 = ctx.consume_retry_request()
    assert req2 is not None
    msgs2 = ctx.context.get_messages()
    assert len(msgs2) == 2
    assert "2/2" in msgs2[-1].content

    # Attempt 3: consecutive budget exhausted -> does NOT request retry.
    ctx.exception = _make_length_error(32768)
    await recovery_rail.on_model_exception(ctx)
    assert ctx.consume_retry_request() is None


@pytest.mark.asyncio
async def test_output_limit_recovery_resets_consecutive_on_success_but_enforces_total_cap() -> None:
    recovery_rail = OutputLimitRecoveryRail(max_consecutive_retries=2, max_total_retries=2, retry_delay_seconds=0.0)
    ctx = _make_ctx(language="en", content="Partial answer already printed...")

    for _ in range(2):
        ctx.exception = _make_length_error(32768)
        await recovery_rail.on_model_exception(ctx)
        assert ctx.consume_retry_request() is not None
        assert "Do not repeat already-emitted text" in ctx.context.get_messages()[-1].content
        # Simulate subsequent successful call resetting consecutive counter.
        ctx.exception = None
        await recovery_rail.after_model_call(ctx)

    # Total retry budget (2) is now exhausted even though consecutive was reset.
    ctx.exception = _make_length_error(32768)
    await recovery_rail.on_model_exception(ctx)
    assert ctx.consume_retry_request() is None


@pytest.mark.asyncio
async def test_output_limit_recovery_end_to_end_with_rail_decorator() -> None:
    recovery_rail = OutputLimitRecoveryRail(max_consecutive_retries=2, retry_delay_seconds=0.0)
    ctx = _make_ctx(language="cn", content="")

    async def fake_fire(event: AgentCallbackEvent) -> None:
        if event == AgentCallbackEvent.ON_MODEL_EXCEPTION:
            await recovery_rail.on_model_exception(ctx)
        elif event == AgentCallbackEvent.AFTER_MODEL_CALL:
            await recovery_rail.after_model_call(ctx)

    ctx.fire = fake_fire  # type: ignore[method-assign]

    calls = 0

    class _DummyAgent:
        @rail(
            before=AgentCallbackEvent.BEFORE_MODEL_CALL,
            after=AgentCallbackEvent.AFTER_MODEL_CALL,
            on_exception=AgentCallbackEvent.ON_MODEL_EXCEPTION,
        )
        async def call_model(self, cb_ctx: AgentCallbackContext):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise _make_length_error(32768)
            return AssistantMessage(content="recovered concise answer", tool_calls=[])

    result = await _DummyAgent().call_model(ctx)
    assert calls == 2
    assert isinstance(result, AssistantMessage)
    assert result.content == "recovered concise answer"
    assert len(ctx.context.get_messages()) == 2
