# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""对话的两种回法。

一次性回包：等整段话说完，再一次性送回去。
流式回包：一边生成一边往外送，对方不用干等。

这两种是默认路径。别的命令没接住的请求，也会走到这里。
编辑器工具的回执不在这里，仍留在 WebSocket 接入里。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from websockets.exceptions import ConnectionClosed as WebSocketConnectionClosed

from jiuwenswarm.common.schema.agent import AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime.interaction import InteractionAnswerError, validate_skill_approval_actions
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.server.worker.execution_services import TransportClosed

logger = logging.getLogger(__name__)


async def _reject_invalid_skill_approval(ctx: RequestContext) -> bool:
    request = ctx.request
    if request.req_method != ReqMethod.CHAT_SEND:
        return False
    try:
        validate_skill_approval_actions(request.params)
    except InteractionAnswerError as exc:
        await ctx.sink.send_response(AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload={"code": exc.code, "error": str(exc)},
            metadata=request.metadata,
        ))
        return True
    return False


def _is_non_body_governance_event(event: Any) -> bool:
    """Progress/heartbeat/cancel/interaction events without generated content may pass in strict mode."""
    ev_type = str(getattr(event, "event_type", "") or "").strip().lower()
    if ev_type == "chat.processing_status":
        payload = getattr(event, "payload", None)
        if isinstance(payload, dict) and payload.get("is_processing") is False:
            return False
        return True
    if ev_type in (
        "chat.heartbeat",
        "chat.cancelled",
        "chat.interrupt",
        "chat.interaction_request",
        "chat.waiting_user",
        "context.usage",
    ):
        return True
    return False


def _is_terminal_status_or_error_event(event: Any) -> bool:
    """Non-content error/status events safe to emit when a governed turn does not succeed."""
    ev_type = str(getattr(event, "event_type", "") or "").strip().lower()
    return ev_type in (
        "chat.error",
        "execution.error",
        "chat.cancelled",
        "chat.interrupt",
        "chat.processing_status",
    )


def _attach_governance_receipt_handle(events: list[Any], handle: str) -> None:
    """Attach the host-issued governance_receipt_handle to the final assistant event metadata."""
    if not handle or not events:
        return
    for event in reversed(events):
        ev_type = str(getattr(event, "event_type", "") or "").strip().lower()
        if ev_type == "chat.final" or getattr(event, "is_complete", False):
            payload = getattr(event, "payload", None)
            if isinstance(payload, dict):
                payload["governance_receipt_handle"] = handle
                return
            meta = getattr(event, "metadata", None)
            if isinstance(meta, dict):
                meta["governance_receipt_handle"] = handle
                return


_GOVERNED_MAX_BUFFER_EVENTS = 4096
_GOVERNED_MAX_BUFFER_BYTES = 8 * 1024 * 1024


def _estimate_event_bytes(event: Any) -> int:
    payload = getattr(event, "payload", None)
    if isinstance(payload, dict):
        return sum(len(str(v).encode("utf-8", errors="ignore")) for v in payload.values()) + 64
    return len(str(payload or "").encode("utf-8", errors="ignore")) + 64


async def handle_unary(ctx: RequestContext) -> None:
    """非流式处理：调用 process_message，返回一条 E2AResponse 线 JSON。"""
    if await _reject_invalid_skill_approval(ctx):
        return
    request = ctx.request
    services = ctx.services
    from jiuwenswarm.server.worker.execution_support import _TurnOutcomeTracker
    runtime = services.execution_runtime()
    resume_state = await services.open_session_message_resume(request)
    resume_outcome = "unknown"
    resume_error = "resumed turn ended before its outcome was confirmed"

    async def _send_control_event(event: Any) -> None:
        await services.send_runtime_event(
            ctx.sink,
            event,
            streaming=False,
            sequence=0,
        )

    outcome_tracker = _TurnOutcomeTracker()
    governed_turn = None
    try:
        from jiuwenswarm.genesis_governance import main_chat_gate

        try:
            governed_turn = await main_chat_gate.prepare_chat_turn(request)
        except RuntimeError as exc:
            await ctx.sink.send_response(AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload=main_chat_gate.error_response_payload(exc),
                metadata=request.metadata,
            ))
            return
        try:
            if request.req_method == ReqMethod.CHAT_ANSWER:
                events = await runtime.answer_interaction(
                    request,
                    trigger_hook=False,
                    on_control_event=_send_control_event,
                )
            else:
                events = await runtime.invoke(
                    request,
                    trigger_hook=False,
                    on_control_event=_send_control_event,
                )
            for event in events:
                outcome_tracker.observe(event)
            if resume_state is not None and resume_state.waiting_user:
                outcome_tracker.waiting_user = True
            resume_outcome = outcome_tracker.outcome()
            resume_error = (
                outcome_tracker.error
                if resume_outcome == "failed"
                else outcome_tracker.unconfirmed_error()
                if resume_outcome == "unknown"
                else ""
            )
            grant = await main_chat_gate.finish_chat_turn(
                governed_turn,
                resume_outcome,
                request_id=request.request_id,
            )
            if not grant.allowed:
                await ctx.sink.send_response(AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={
                        "code": "GOVERNANCE_DELIVERY_DENIED",
                        "error": "本次结果暂时无法展示",
                        "message": "本次结果暂时无法展示",
                        "detail_key": "genesisGovernance.deliveryDenied",
                        "recoverable": False,
                    },
                    metadata=request.metadata,
                ))
                return
            if grant.handle:
                _attach_governance_receipt_handle(events, grant.handle)
            for event in events:
                if (
                    governed_turn is not None
                    and resume_outcome != "succeeded"
                    and not _is_non_body_governance_event(event)
                    and not _is_terminal_status_or_error_event(event)
                ):
                    continue
                await services.persist_repeated_session_question(event, resume_state)
                await services.send_runtime_event(
                    ctx.sink,
                    event,
                    streaming=False,
                    sequence=0,
                )
        except BaseException:
            if governed_turn is not None:
                try:
                    from jiuwenswarm.genesis_governance.service import get_governance_service

                    get_governance_service().record_health_error("agent", "OTHER")
                except Exception:  # noqa: BLE001
                    pass
            await main_chat_gate.abandon_chat_turn(governed_turn)
            raise
        finally:
            main_chat_gate.release_chat_turn(governed_turn)
    finally:
        try:
            await services.finalize_session_message_resume(
                request,
                resume_state,
                outcome=resume_outcome,
                error=resume_error,
            )
        except Exception:
            logger.exception(
                "[SessionMessaging] failed to finalize resumed unary turn: "
                "request_id=%s",
                request.request_id,
            )
    logger.info(
        "[AgentWebSocketServer] 非流式响应已发送: request_id=%s",
        request.request_id,
    )


async def handle_stream(ctx: RequestContext) -> None:
    """流式处理：调用 process_message_stream，逐条发送 E2AResponse 线 JSON。"""
    if await _reject_invalid_skill_approval(ctx):
        return
    request = ctx.request
    services = ctx.services
    from jiuwenswarm.server.worker.execution_support import _TurnOutcomeTracker
    from jiuwenswarm.agents.harness.code.prompt.plan_approval import (
        PLAN_MODE_EXITED_EVENT_TYPE,
    )
    from jiuwenswarm.runtime import AgentRuntime
    from jiuwenswarm.server.handlers.organization import (
        is_targeted_expert_chat,
        organization_stream_key,
        targeted_expert_runtime_stream,
    )

    session_id = organization_stream_key(request)
    resume_state = await services.open_session_message_resume(request)
    resume_outcome = "unknown"
    resume_error = "resumed turn ended before its outcome was confirmed"
    current_task = asyncio.current_task()
    stream_stop_event = asyncio.Event()
    request = AgentRuntime.normalize_request(request)
    uses_session_runtime = AgentRuntime.uses_session_runtime(request)
    if current_task is not None and not uses_session_runtime:
        services.session_stream_tasks.setdefault(session_id, {})[current_task] = stream_stop_event

    chunk_count = 0
    outcome_tracker = _TurnOutcomeTracker()
    keepalive = ctx.sink.open_stream_keepalive(request)
    runtime_stream: Any | None = None
    governed_turn = None
    governed_settled = False

    async def _send_control_event(event: Any) -> None:
        await services.send_runtime_event(
            ctx.sink,
            event,
            streaming=True,
            sequence=chunk_count,
        )

    async def _emit_event(event: Any) -> bool:
        nonlocal chunk_count
        await services.persist_repeated_session_question(event, resume_state)
        chunk_count += 1
        keepalive.notify_activity(terminal=event.is_complete)
        sent = await services.send_runtime_event(
            ctx.sink,
            event,
            streaming=True,
            sequence=chunk_count - 1,
        )
        if not sent:
            logger.warning(
                "[AgentWebSocketServer] 流式响应因单个 chunk 超限而停止: request_id=%s seq=%s",
                request.request_id,
                chunk_count - 1,
            )
        return sent

    try:
        from jiuwenswarm.genesis_governance import main_chat_gate

        try:
            governed_turn = await main_chat_gate.prepare_chat_turn(request)
        except RuntimeError as exc:
            governed_settled = True
            await ctx.sink.send_response(AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload=main_chat_gate.error_response_payload(exc),
                metadata=request.metadata,
            ))
            return
        if is_targeted_expert_chat(request):
            runtime_stream = targeted_expert_runtime_stream(request)
        else:
            runtime_stream = services.execution_runtime().stream(
                request,
                trigger_hook=False,
                on_control_event=_send_control_event,
            )
        keepalive.start()
        buffered_events: list[Any] = []
        buffered_bytes = 0
        buffer_overflow = False
        held_final_event: Any | None = None
        require_buffered = bool(governed_turn is not None and governed_turn.requires_buffered_delivery)
        async for event in runtime_stream:
            # Runtime control events normally use the callback above. Keep
            # compatibility with custom Runtime implementations without
            # consuming a wire sequence number or resetting the keepalive timer.
            if event.event_type == PLAN_MODE_EXITED_EVENT_TYPE:
                await _send_control_event(event)
                continue
            outcome_tracker.observe(event)
            if require_buffered:
                if _is_non_body_governance_event(event):
                    keepalive.notify_activity(terminal=event.is_complete)
                    if not await _emit_event(event):
                        return
                    continue
                ev_size = _estimate_event_bytes(event)
                if len(buffered_events) >= _GOVERNED_MAX_BUFFER_EVENTS or (buffered_bytes + ev_size) > _GOVERNED_MAX_BUFFER_BYTES:
                    buffer_overflow = True
                    break
                buffered_events.append(event)
                buffered_bytes += ev_size
                keepalive.notify_activity(terminal=event.is_complete)
                continue
            if governed_turn is not None and event.event_type == "chat.final":
                if held_final_event is not None:
                    try:
                        if not await _emit_event(held_final_event):
                            return
                    except (WebSocketConnectionClosed, TransportClosed):
                        logger.info(
                            "[AgentWebSocketServer] 流式响应停止，WebSocket 已关闭: request_id=%s",
                            request.request_id,
                        )
                        return
                held_final_event = event
                keepalive.notify_activity(terminal=event.is_complete)
                continue
            await services.persist_repeated_session_question(event, resume_state)
            chunk_count += 1
            # 通知 keepalive 有真实 chunk 发送，重置空闲计时。
            keepalive.notify_activity(terminal=event.is_complete)
            try:
                sent_original = await services.send_runtime_event(
                    ctx.sink,
                    event,
                    streaming=True,
                    sequence=chunk_count - 1,
                )
                if not sent_original:
                    logger.warning(
                        "[AgentWebSocketServer] 流式响应因单个 chunk 超限而停止: "
                        "request_id=%s seq=%s",
                        request.request_id,
                        chunk_count - 1,
                    )
                    return
            except (WebSocketConnectionClosed, TransportClosed):
                logger.info(
                    "[AgentWebSocketServer] 流式响应停止，WebSocket 已关闭: request_id=%s",
                    request.request_id,
                )
                return
        if resume_state is not None and resume_state.waiting_user:
            outcome_tracker.waiting_user = True
        if buffer_overflow:
            resume_outcome = "failed"
            resume_error = "governed output buffer exceeded"
        else:
            resume_outcome = outcome_tracker.outcome()
            resume_error = (
                outcome_tracker.error
                if resume_outcome == "failed"
                else outcome_tracker.unconfirmed_error()
                if resume_outcome == "unknown"
                else ""
            )
        if governed_turn is not None:
            grant = await main_chat_gate.finish_chat_turn(
                governed_turn,
                resume_outcome,
                request_id=request.request_id,
            )
            governed_settled = True
            if require_buffered:
                if buffer_overflow or not grant.allowed:
                    buffered_events.clear()
                    await ctx.sink.send_response(AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=False,
                        payload={
                            "code": "GOVERNANCE_OUTPUT_LIMIT" if buffer_overflow else "GOVERNANCE_DELIVERY_DENIED",
                            "error": "本次结果暂时无法展示",
                            "message": "本次结果暂时无法展示",
                            "detail_key": "genesisGovernance.deliveryDenied",
                            "recoverable": False,
                        },
                        metadata=request.metadata,
                    ))
                    return
                if resume_outcome != "succeeded":
                    # Never flush buffered body content on failed, cancelled, unknown, or waiting_user;
                    # only forward non-content error/status frames so the client exits processing cleanly.
                    safe_events = [ev for ev in buffered_events if _is_terminal_status_or_error_event(ev)]
                    buffered_events.clear()
                    try:
                        for event in safe_events:
                            if not await _emit_event(event):
                                return
                    except (WebSocketConnectionClosed, TransportClosed):
                        logger.info(
                            "[AgentWebSocketServer] 流式响应停止，WebSocket 已关闭: request_id=%s",
                            request.request_id,
                        )
                    return
                if grant.handle:
                    _attach_governance_receipt_handle(buffered_events, grant.handle)
                try:
                    for event in buffered_events:
                        if not await _emit_event(event):
                            return
                except (WebSocketConnectionClosed, TransportClosed):
                    logger.info(
                        "[AgentWebSocketServer] 流式响应停止，WebSocket 已关闭: request_id=%s",
                        request.request_id,
                    )
                    return
            elif held_final_event is not None:
                if grant.allowed and grant.handle and resume_outcome == "succeeded":
                    main_chat_gate.attach_receipt_handle_to_event(held_final_event, grant.handle)
                try:
                    await _emit_event(held_final_event)
                except (WebSocketConnectionClosed, TransportClosed):
                    logger.info(
                        "[AgentWebSocketServer] 流式响应停止，WebSocket 已关闭: request_id=%s",
                        request.request_id,
                    )
                    return
    finally:
        if governed_turn is not None:
            from jiuwenswarm.genesis_governance import main_chat_gate as _gate

            if not governed_settled:
                await _gate.abandon_chat_turn(governed_turn)
            _gate.release_chat_turn(governed_turn)
        try:
            # 尽早阻止新的 keepalive；Runtime 清理仍先完成，以尽快释放其资源。
            keepalive.signal_stop()
            try:
                if runtime_stream is not None:
                    close_stream = getattr(runtime_stream, "aclose", None)
                    if callable(close_stream):
                        await close_stream()
            finally:
                try:
                    # 显式停止并唤醒 keepalive；Task.cancel 只作为有界的兜底。
                    await keepalive.stop()
                finally:
                    # 清除自身的宿主生命周期记录；同 session 的其它请求不受影响。
                    entries = services.session_stream_tasks.get(session_id)
                    if entries is not None and current_task is not None:
                        entries.pop(current_task, None)
                        if not entries:
                            services.session_stream_tasks.pop(session_id, None)
        finally:
            try:
                await services.finalize_session_message_resume(
                    request,
                    resume_state,
                    outcome=resume_outcome,
                    error=resume_error,
                )
            except Exception:
                logger.exception(
                    "[SessionMessaging] failed to finalize resumed stream turn: "
                    "request_id=%s",
                    request.request_id,
                )
    logger.info(
        "[AgentWebSocketServer] 流式响应已发送: request_id=%s 共 %s 个 chunk",
        request.request_id,
        chunk_count,
    )
