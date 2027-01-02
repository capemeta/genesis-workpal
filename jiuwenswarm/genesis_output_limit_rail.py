# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Recover gracefully when a model call hits its single-response output limit.

When a reasoning model spends its entire ``max_tokens`` budget (e.g. 32,768
tokens) drafting large HTML/SVG code inside ``reasoning_content`` or an
unclosed ``write_file`` tool call, ``ReActAgent._raise_for_model_response_error``
raises ``StatusCode.MODEL_CALL_FAILED`` with ``finish_reason=length``. Without
recovery, an entire multi-minute agent session terminates abruptly with no
deliverable.

This rail intercepts output-limit exceptions during ``ON_MODEL_EXCEPTION``,
appends a concise steering message instructing the model to compress thinking
and write artifacts incrementally via scripts or smaller files, and requests a
bounded retry via ``ctx.request_retry``.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from openjiuwen.core.foundation.llm import UserMessage
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.base import DeepAgentRail

logger = logging.getLogger(__name__)

_OUTPUT_LIMIT_FINISH_REASONS = frozenset({"length", "max_tokens"})
_OUTPUT_LIMIT_MESSAGE_RE = re.compile(
    r"model hit its output limit\s*\(finish_reason=(length|max_tokens),\s*output_tokens=(\d+)\)",
    re.IGNORECASE,
)
_RECOVERY_SOURCE_KIND = "output_limit_recovery"
_CONSECUTIVE_COUNT_KEY = "_genesis_output_limit_consecutive_retries"
_TOTAL_COUNT_KEY = "_genesis_output_limit_total_retries"


def _exception_chain(exc: BaseException | None) -> list[BaseException]:
    chain: list[BaseException] = []
    seen: set[int] = set()
    current = exc
    while isinstance(current, BaseException) and id(current) not in seen:
        seen.add(id(current))
        chain.append(current)
        nxt = getattr(current, "__cause__", None)
        if not isinstance(nxt, BaseException):
            nxt = getattr(current, "cause", None)
        if not isinstance(nxt, BaseException) and not getattr(current, "__suppress_context__", False):
            ctx_exc = getattr(current, "__context__", None)
            nxt = ctx_exc if isinstance(ctx_exc, BaseException) else None
        current = nxt if isinstance(nxt, BaseException) else None
    return chain


def extract_output_limit_info(exc: BaseException | None) -> tuple[str, int] | None:
    """Return ``(finish_reason, output_tokens)`` if *exc* is an output-limit truncation error."""
    if exc is None:
        return None
    for item in _exception_chain(exc):
        details = getattr(item, "details", None)
        if isinstance(details, dict):
            finish_reason = str(details.get("finish_reason") or "").strip().lower()
            if finish_reason in _OUTPUT_LIMIT_FINISH_REASONS:
                try:
                    output_tokens = int(details.get("output_tokens") or 0)
                except (TypeError, ValueError):
                    output_tokens = 0
                return finish_reason, max(0, output_tokens)
        match = _OUTPUT_LIMIT_MESSAGE_RE.search(str(item))
        if match:
            return match.group(1).lower(), int(match.group(2))
    return None


def _resolve_language(ctx: AgentCallbackContext) -> str:
    agent = getattr(ctx, "agent", None)
    builder = getattr(agent, "system_prompt_builder", None) if agent is not None else None
    raw = str(getattr(builder, "language", "") or "cn").strip().lower()
    if raw.startswith("en"):
        return "en"
    return "cn"


def _build_recovery_message(
    *,
    language: str,
    output_tokens: int,
    attempt: int,
    max_retries: int,
    has_partial_visible_content: bool,
) -> str:
    token_label = f"{output_tokens} tokens" if output_tokens > 0 else "output token limit"
    if language == "en":
        if has_partial_visible_content:
            return (
                f"Your previous response hit the single-call output limit ({token_label}) and was truncated "
                f"(recovery retry {attempt}/{max_retries}). Do not repeat already-emitted text. "
                "Keep reasoning minimal and finish concisely, or generate large files via a short script "
                "rather than inline output."
            )
        return (
            f"Your previous response hit the single-call output limit ({token_label}) before completing "
            f"(recovery retry {attempt}/{max_retries}). Keep reasoning very brief — do NOT draft full "
            "HTML/CSS/JS/SVG code inside thinking, and do NOT emit huge single write_file payloads. "
            "Instead, write a concise generator script or split outputs into smaller incremental files "
            "(prefer standard chart libraries such as ECharts/Chart.js over large hand-coded SVG)."
        )
    if has_partial_visible_content:
        return (
            f"你上一次回复触达了单次最大输出上限（{token_label}）而被截断"
            f"（自动恢复重试 {attempt}/{max_retries}）。请不要重复已输出正文，"
            "立即精简思考并简短收尾；若需输出大文件请改用简短脚本或分步写入。"
        )
    return (
        f"你上一次响应在完成正文或工具调用前触达了单次最大输出上限（{token_label}）而被截断"
        f"（自动恢复重试 {attempt}/{max_retries}）。请立即大幅压缩思考过程——"
        "切勿在思考链中起草大段 HTML/CSS/JS/SVG 源码，也不要在单次 write_file 中内联超长内容；"
        "请改用简短脚本分步生成，图表优先采用 ECharts/Chart.js 等标准库而非手写大段内联 SVG。"
    )


class OutputLimitRecoveryRail(DeepAgentRail):
    """Steer and retry model calls truncated by ``finish_reason=length``."""

    # Run after StreamEventRail (default priority=50) so context repair runs first.
    priority = 65

    def __init__(
        self,
        *,
        max_consecutive_retries: int = 2,
        max_total_retries: int = 4,
        retry_delay_seconds: float = 0.5,
    ) -> None:
        super().__init__()
        self.max_consecutive_retries = max(0, int(max_consecutive_retries))
        self.max_total_retries = max(0, int(max_total_retries))
        self.retry_delay_seconds = max(0.0, float(retry_delay_seconds))

    async def after_model_call(self, ctx: AgentCallbackContext) -> None:
        """Reset consecutive counter only when the model call succeeded."""
        if getattr(ctx, "exception", None) is None and isinstance(getattr(ctx, "extra", None), dict):
            ctx.extra.pop(_CONSECUTIVE_COUNT_KEY, None)

    async def on_model_exception(self, ctx: AgentCallbackContext) -> None:
        """Inject concise splitting guidance and request retry on output-limit truncation."""
        info = extract_output_limit_info(getattr(ctx, "exception", None))
        if info is None:
            return

        extra = ctx.extra if isinstance(getattr(ctx, "extra", None), dict) else None
        if extra is None:
            return

        consecutive = int(extra.get(_CONSECUTIVE_COUNT_KEY, 0))
        total = int(extra.get(_TOTAL_COUNT_KEY, 0))
        max_allowed_consecutive = (
            min(1, self.max_consecutive_retries)
            if extra.get("_finalizing_max_iterations")
            else self.max_consecutive_retries
        )
        if consecutive >= max_allowed_consecutive or total >= self.max_total_retries:
            logger.warning(
                "[OutputLimitRecoveryRail] retry budget exhausted (consecutive=%d/%d, total=%d/%d); "
                "propagating output-limit error",
                consecutive,
                max_allowed_consecutive,
                total,
                self.max_total_retries,
            )
            return

        finish_reason, output_tokens = info
        response = getattr(getattr(ctx, "inputs", None), "response", None)
        partial_content = getattr(response, "content", None)
        has_partial_visible = isinstance(partial_content, str) and bool(partial_content.strip())

        next_consecutive = consecutive + 1
        next_total = total + 1
        guidance = _build_recovery_message(
            language=_resolve_language(ctx),
            output_tokens=output_tokens,
            attempt=next_consecutive,
            max_retries=max_allowed_consecutive,
            has_partial_visible_content=has_partial_visible,
        )

        context = getattr(ctx, "context", None)
        if context is not None:
            msg = UserMessage(
                content=guidance,
                metadata={"source_kind": _RECOVERY_SOURCE_KIND},
            )
            existing = list(context.get_messages()) if callable(getattr(context, "get_messages", None)) else []
            if (
                existing
                and isinstance(existing[-1], UserMessage)
                and isinstance(getattr(existing[-1], "metadata", None), dict)
                and existing[-1].metadata.get("source_kind") == _RECOVERY_SOURCE_KIND
                and callable(getattr(context, "set_messages", None))
            ):
                existing[-1] = msg
                context.set_messages(existing)
            elif callable(getattr(context, "add_messages", None)):
                await context.add_messages(msg)

        extra[_CONSECUTIVE_COUNT_KEY] = next_consecutive
        extra[_TOTAL_COUNT_KEY] = next_total
        logger.warning(
            "[OutputLimitRecoveryRail] recovered from finish_reason=%s output_tokens=%d "
            "(attempt %d/%d, total %d/%d); requesting guided retry",
            finish_reason,
            output_tokens,
            next_consecutive,
            max_allowed_consecutive,
            next_total,
            self.max_total_retries,
        )
        ctx.request_retry(delay_seconds=self.retry_delay_seconds)


__all__ = [
    "OutputLimitRecoveryRail",
    "extract_output_limit_info",
]
