"""Main chat root-task governance gate (admission, context binding, delivery)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass
from typing import Any

from jiuwenswarm.genesis_governance.context import (
    TaskGovernanceContext,
    reset_task_context,
    set_task_context,
)
from jiuwenswarm.genesis_governance.gating import (
    TaskAdmissionResult,
    admit_main_chat_turn,
    ensure_task_terminal,
    finalize_main_chat_terminal,
    governance_turn_enabled,
)
from jiuwenswarm.genesis_governance.service import DeliveryGrant

_SUBMISSION_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

# Converged user-facing messages + i18n detail_keys (no raw technical audit failures).
_ERROR_MESSAGES: dict[str, tuple[str, str, str]] = {
    "POLICY_UNAVAILABLE": (
        "GOVERNANCE_POLICY_UNAVAILABLE",
        "受管组织策略暂未就绪，本次任务未执行，请稍后重试",
        "genesisGovernance.taskNotExecuted",
    ),
    "POLICY_DENIED": (
        "GOVERNANCE_POLICY_DENIED",
        "当前组织策略未开放此操作，任务未执行",
        "genesisGovernance.taskPolicyDenied",
    ),
    "AUTH_EXPIRED": (
        "GOVERNANCE_AUTH_REQUIRED",
        "登录状态已失效，请重新登录",
        "genesisGovernance.authRequired",
    ),
    "AUDIT_ACK_TIMEOUT": (
        "GOVERNANCE_AUDIT_PENDING",
        "本次任务未执行，请稍后重试",
        "genesisGovernance.taskNotExecuted",
    ),
    "AUDIT_REJECTED": (
        "GOVERNANCE_AUDIT_REJECTED",
        "本次任务未执行，请稍后重试",
        "genesisGovernance.taskNotExecuted",
    ),
    "AUDIT_UNAVAILABLE": (
        "GOVERNANCE_AUDIT_UNAVAILABLE",
        "本次任务未执行，请稍后重试",
        "genesisGovernance.taskNotExecuted",
    ),
    "REQUEST_CONFLICT": (
        "GOVERNANCE_REQUEST_CONFLICT",
        "同一请求标识对应不同内容，请重新发起",
        "genesisGovernance.requestConflict",
    ),
    "REQUEST_ALREADY_CLOSED": (
        "GOVERNANCE_REQUEST_CLOSED",
        "该请求已处理，请勿重复提交",
        "genesisGovernance.requestDuplicate",
    ),
    "REQUEST_IN_PROGRESS": (
        "GOVERNANCE_REQUEST_CLOSED",
        "该请求正在处理中，请勿重复提交",
        "genesisGovernance.requestInProgress",
    ),
    "QUEUE_FULL": (
        "GOVERNANCE_QUEUE_FULL",
        "本次任务未执行，请稍后重试",
        "genesisGovernance.taskNotExecuted",
    ),
    "TASK_NOT_ACTIVE": (
        "GOVERNANCE_TASK_NOT_ACTIVE",
        "本次任务状态已变更，请重新发起",
        "genesisGovernance.taskNotExecuted",
    ),
    "UPGRADE_REQUIRED": (
        "GOVERNANCE_UPGRADE_REQUIRED",
        "当前客户端版本过低，请升级后再使用",
        "genesisGovernance.upgradeRequired",
    ),
    "SURFACE_NOT_COVERED": (
        "GOVERNANCE_SURFACE_NOT_COVERED",
        "受管模式当前不支持此渠道或任务入口",
        "genesisGovernance.surfaceNotCovered",
    ),
    "INVALID_SUBMISSION_ID": (
        "GOVERNANCE_INVALID_REQUEST",
        "提交标识无效，请重新发起",
        "genesisGovernance.taskNotExecuted",
    ),
    "DELIVERY_DENIED": (
        "GOVERNANCE_DELIVERY_DENIED",
        "本次结果暂时无法展示",
        "genesisGovernance.deliveryDenied",
    ),
}

_TASKS_LOCK = threading.Lock()
_SESSION_TASKS: dict[str, "_GovernedTurn"] = {}
_SUBMISSION_LOCKS_GUARD = threading.Lock()
_SESSION_REG_LOCKS: dict[str, threading.Lock] = {}
_SESSION_REG_WAITERS: dict[str, int] = {}

_DISALLOWED_CHANNELS = frozenset(
    {
        "feishu",
        "dingtalk",
        "wecom",
        "wechat",
        "slack",
        "telegram",
        "discord",
        "whatsapp",
        "email",
        "cron",
        "digital_employee",
        "webhook",
    }
)


@dataclass
class _GovernedTurn:
    session_id: str
    scope_key: str
    submission_id: str
    fingerprint: str
    task_ref: str
    stream_id: str
    login_ref: str
    workspace_ref: str
    revision: int
    owner_token: str
    login_generation: str
    finalize: bool
    started_mono: float
    required_receipt: str = "central"
    context_token: Any = None
    settled: bool = False

    @property
    def requires_buffered_delivery(self) -> bool:
        """Buffer streaming body chunks only under strict central-receipt policy."""
        return self.required_receipt == "central"

    def context(self) -> TaskGovernanceContext:
        return TaskGovernanceContext(
            task_ref=self.task_ref,
            stream_id=self.stream_id,
            surface="main_chat",
            login_ref=self.login_ref,
            workspace_ref=self.workspace_ref,
            revision=self.revision,
            owner_token=self.owner_token,
            login_generation=self.login_generation,
        )


def _acquire_scope_reg_lock(scope_key: str) -> threading.Lock:
    with _SUBMISSION_LOCKS_GUARD:
        lock = _SESSION_REG_LOCKS.get(scope_key)
        if lock is None:
            lock = threading.Lock()
            _SESSION_REG_LOCKS[scope_key] = lock
        _SESSION_REG_WAITERS[scope_key] = _SESSION_REG_WAITERS.get(scope_key, 0) + 1
        return lock


def _release_scope_reg_lock(scope_key: str) -> None:
    with _SUBMISSION_LOCKS_GUARD:
        remaining = _SESSION_REG_WAITERS.get(scope_key, 1) - 1
        if remaining <= 0:
            _SESSION_REG_WAITERS.pop(scope_key, None)
            _SESSION_REG_LOCKS.pop(scope_key, None)
        else:
            _SESSION_REG_WAITERS[scope_key] = remaining


def _resolve_turn_scope_key(request: Any, session_id: str, params: dict[str, Any]) -> str:
    """Isolate targeted non-owner expert streams from the main owner chat on the same session_id."""
    team_id = str(params.get("target_team_id") or "").strip()
    if not team_id:
        return session_id
    try:
        from jiuwenswarm.server.management.teams import TeamsManagement

        pair = TeamsManagement._team_target_and_owner(request)
        if pair is not None:
            resolved_team, owner_team_id = pair
            if owner_team_id and resolved_team == owner_team_id:
                return session_id
    except Exception:  # noqa: BLE001
        pass
    return f"{session_id}::organization::{team_id}"


def governance_error_payload(code: str) -> tuple[str, str]:
    err_code, message, _ = _ERROR_MESSAGES.get(
        code,
        ("GOVERNANCE_DENIED", "本次任务未执行，请稍后重试", "genesisGovernance.taskNotExecuted"),
    )
    return err_code, message


def governance_error_detail_key(code: str) -> str:
    _, _, detail_key = _ERROR_MESSAGES.get(
        code,
        ("GOVERNANCE_DENIED", "本次任务未执行，请稍后重试", "genesisGovernance.taskNotExecuted"),
    )
    return detail_key


def _is_root_submission(request: Any) -> bool:
    params = getattr(request, "params", None)
    if not isinstance(params, dict):
        return False
    input_mode = str(params.get("input_mode") or "").strip().lower()
    if input_mode == "steer":
        return False
    return True


def _is_unsupported_managed_surface(request: Any) -> bool:
    """Reject uncovered surfaces (group chat, cron, digital employee, external IM) in managed mode (§2.1)."""
    channel_id = str(getattr(request, "channel_id", "") or "").strip().lower()
    if channel_id in _DISALLOWED_CHANNELS or channel_id.startswith(("im_", "bot_", "cron_", "digital_")):
        return True
    params = getattr(request, "params", None)
    if isinstance(params, dict):
        if params.get("group_id"):
            return True
        if params.get("cron") or params.get("cron_job_id") or params.get("is_cron"):
            return True
        source = str(params.get("source") or "").strip().lower()
        if source in ("cron", "scheduled", "digital_employee", "external_channel", "group_chat"):
            return True
        meta = params.get("metadata")
        if isinstance(meta, dict):
            if meta.get("cron_job_id") or meta.get("digital_employee_id") or meta.get("group_id"):
                return True
    return False


def _compute_submission_fingerprint(session_id: str, params: dict[str, Any]) -> str:
    """Hash all execution-meaningful parameters locally; never transmitted to platform."""
    payload = {
        "session": session_id,
        "content": str(params.get("content") or params.get("content_delta") or params.get("query") or ""),
        "mode": str(params.get("mode") or ""),
        "agent_template_name": params.get("agent_template_name"),
        "agent_group_name": params.get("agent_group_name"),
        "skills": params.get("skills"),
        "attachments": params.get("attachments"),
        "files": params.get("files"),
        "media_items": params.get("media_items"),
        "work_mode": params.get("work_mode"),
        "execution_settings": params.get("execution_settings"),
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _extract_submission_id(request: Any, params: dict[str, Any]) -> str:
    raw = params.get("submission_id")
    if isinstance(raw, str) and raw.strip():
        candidate = raw.strip()
        if not _SUBMISSION_ID_RE.match(candidate):
            err_code, msg = governance_error_payload("INVALID_SUBMISSION_ID")
            raise _gated_error(err_code, msg, "INVALID_SUBMISSION_ID", detail_key=governance_error_detail_key("INVALID_SUBMISSION_ID"))
        return candidate
    req_id = str(getattr(request, "request_id", "") or "").strip()
    if req_id and _SUBMISSION_ID_RE.match(req_id):
        return req_id
    err_code, msg = governance_error_payload("INVALID_SUBMISSION_ID")
    raise _gated_error(err_code, msg, "INVALID_SUBMISSION_ID", detail_key=governance_error_detail_key("INVALID_SUBMISSION_ID"))


def _admit_root_serialized(
    session_id: str,
    scope_key: str,
    submission_id: str,
    fingerprint: str,
) -> _GovernedTurn:
    """Serialize first registration per scope so concurrent retries never cancel or duplicate."""
    reg_lock = _acquire_scope_reg_lock(scope_key)
    try:
        with reg_lock:
            with _TASKS_LOCK:
                existing = _SESSION_TASKS.get(scope_key)
            if existing is not None and not existing.settled and existing.submission_id == submission_id:
                if existing.fingerprint != fingerprint:
                    err_code, msg = governance_error_payload("REQUEST_CONFLICT")
                    raise _gated_error(err_code, msg, "REQUEST_CONFLICT", detail_key=governance_error_detail_key("REQUEST_CONFLICT"))
                err_code, msg = governance_error_payload("REQUEST_IN_PROGRESS")
                raise _gated_error(err_code, msg, "REQUEST_IN_PROGRESS", detail_key=governance_error_detail_key("REQUEST_IN_PROGRESS"))

            try:
                admission: TaskAdmissionResult = admit_main_chat_turn(
                    scope_key,
                    submission_id,
                    fingerprint,
                )
            except RuntimeError as exc:
                code = str(exc) or "AUDIT_UNAVAILABLE"
                err_code, msg = governance_error_payload(code)
                raise _gated_error(err_code, msg, code, detail_key=governance_error_detail_key(code)) from exc

            if admission.duplicate or not admission.allowed:
                raw_code = "REQUEST_IN_PROGRESS" if admission.phase in ("prepared", "pending_ack", "accepted", "dispatched") else "REQUEST_ALREADY_CLOSED"
                err_code, msg = governance_error_payload(raw_code)
                raise _gated_error(err_code, msg, raw_code, detail_key=governance_error_detail_key(raw_code))

            turn = _GovernedTurn(
                session_id=session_id,
                scope_key=scope_key,
                submission_id=submission_id,
                fingerprint=fingerprint,
                task_ref=admission.task_ref,
                stream_id=admission.stream_id,
                login_ref=admission.login_ref,
                workspace_ref=admission.workspace_ref,
                revision=admission.revision,
                owner_token=admission.owner_token,
                login_generation=admission.login_generation,
                finalize=True,
                started_mono=time.monotonic(),
                required_receipt=admission.required_receipt,
            )
            with _TASKS_LOCK:
                _SESSION_TASKS[scope_key] = turn
            return turn
    finally:
        _release_scope_reg_lock(scope_key)


async def prepare_chat_turn(request: Any) -> _GovernedTurn | None:
    """Admit a new root chat.send or re-bind an existing session task for continuations."""
    if not governance_turn_enabled():
        return None
    from jiuwenswarm.common.schema.message import ReqMethod

    if _is_unsupported_managed_surface(request):
        err_code, msg = governance_error_payload("SURFACE_NOT_COVERED")
        raise _gated_error(err_code, msg, "SURFACE_NOT_COVERED", detail_key=governance_error_detail_key("SURFACE_NOT_COVERED"))

    session_id = str(getattr(request, "session_id", "") or "").strip()
    params = getattr(request, "params", None)
    params = params if isinstance(params, dict) else {}
    if not session_id:
        session_id = str(params.get("session_id") or "").strip()
    if not session_id:
        err_code, msg = governance_error_payload("POLICY_DENIED")
        raise _gated_error(err_code, msg, "POLICY_DENIED", detail_key=governance_error_detail_key("POLICY_DENIED"))
    scope_key = _resolve_turn_scope_key(request, session_id, params)
    method = getattr(request, "req_method", None)

    if method == ReqMethod.CHAT_SEND and _is_root_submission(request):
        submission_id = _extract_submission_id(request, params)
        fingerprint = _compute_submission_fingerprint(scope_key, params)
        turn = await asyncio.to_thread(_admit_root_serialized, session_id, scope_key, submission_id, fingerprint)
        turn.context_token = set_task_context(turn.context())
        return turn

    # Continuations (steer/answer/resume): inherit active root task; fail closed if unverified.
    with _TASKS_LOCK:
        existing = _SESSION_TASKS.get(scope_key)
    if existing is None or existing.settled:
        err_code, msg = governance_error_payload("TASK_NOT_ACTIVE")
        raise _gated_error(err_code, msg, "TASK_NOT_ACTIVE", detail_key=governance_error_detail_key("TASK_NOT_ACTIVE"))
    finalize = method != ReqMethod.CHAT_SEND and str(params.get("input_mode") or "").lower() != "steer"
    turn = _GovernedTurn(
        session_id=session_id,
        scope_key=scope_key,
        submission_id=existing.submission_id,
        fingerprint=existing.fingerprint,
        task_ref=existing.task_ref,
        stream_id=existing.stream_id,
        login_ref=existing.login_ref,
        workspace_ref=existing.workspace_ref,
        revision=existing.revision,
        owner_token=existing.owner_token,
        login_generation=existing.login_generation,
        finalize=finalize,
        started_mono=existing.started_mono,
        required_receipt=existing.required_receipt,
    )
    turn.context_token = set_task_context(turn.context())
    return turn


def release_chat_turn(turn: _GovernedTurn | None) -> None:
    if turn is None:
        return
    if turn.context_token is not None:
        reset_task_context(turn.context_token)
        turn.context_token = None


async def finish_chat_turn(
    turn: _GovernedTurn | None,
    outcome: str,
    *,
    request_id: str = "",
) -> DeliveryGrant:
    """Finish a governed root task; returns DeliveryGrant (including receipt handle)."""
    if turn is None:
        return DeliveryGrant(managed=False, allowed=True)
    if outcome == "waiting_user":
        # Keep the task in progress; the continuation answer completes it.
        return DeliveryGrant(managed=True, allowed=True, task_ref=turn.task_ref, stream_id=turn.stream_id)
    duration_ms = int(max(0.0, time.monotonic() - turn.started_mono) * 1000)
    if turn.finalize:
        grant = await asyncio.to_thread(
            finalize_main_chat_terminal,
            turn.task_ref,
            outcome,
            duration_ms,
            stream_id=turn.stream_id,
            session_id=turn.session_id,
            request_id=request_id,
        )
        turn.settled = True
        with _TASKS_LOCK:
            current = _SESSION_TASKS.get(turn.scope_key)
            if current is not None and current.task_ref == turn.task_ref:
                _SESSION_TASKS.pop(turn.scope_key, None)
        return grant
    return DeliveryGrant(managed=True, allowed=True, task_ref=turn.task_ref, stream_id=turn.stream_id)


async def abandon_chat_turn(turn: _GovernedTurn | None, *, outcome: str = "unknown") -> None:
    if turn is None or turn.settled:
        return
    turn.settled = True
    duration_ms = int(max(0.0, time.monotonic() - turn.started_mono) * 1000)
    with _TASKS_LOCK:
        current = _SESSION_TASKS.get(turn.scope_key)
        if current is not None and current.task_ref == turn.task_ref:
            _SESSION_TASKS.pop(turn.scope_key, None)
    try:
        await asyncio.to_thread(
            ensure_task_terminal,
            turn.task_ref,
            result=outcome if outcome in ("failed", "cancelled", "unknown") else "unknown",
            reason_code="STREAM_INTERRUPTED",
            stream_id=turn.stream_id,
            duration_ms=duration_ms,
        )
    except Exception:  # noqa: BLE001
        pass


def clear_session_tasks() -> None:
    with _TASKS_LOCK:
        _SESSION_TASKS.clear()
    with _SUBMISSION_LOCKS_GUARD:
        _SESSION_REG_LOCKS.clear()
        _SESSION_REG_WAITERS.clear()


def _gated_error(err_code: str, message: str, raw_code: str, *, detail_key: str = "") -> RuntimeError:
    err = RuntimeError(message)
    err.governance_code = err_code  # type: ignore[attr-defined]
    err.governance_raw_code = raw_code  # type: ignore[attr-defined]
    err.governance_detail_key = detail_key  # type: ignore[attr-defined]
    return err


def attach_receipt_handle_to_event(event: Any, handle: str) -> bool:
    """Attach governance_receipt_handle onto a single event payload/metadata."""
    if not handle or event is None:
        return False
    payload = getattr(event, "payload", None)
    if isinstance(payload, dict):
        payload["governance_receipt_handle"] = handle
        return True
    meta = getattr(event, "metadata", None)
    if isinstance(meta, dict):
        meta["governance_receipt_handle"] = handle
        return True
    return False


def attach_receipt_handle_to_events(events: list[Any], handle: str) -> None:
    """Attach governance_receipt_handle onto the final deliverable chat event."""
    if not handle or not events:
        return
    for event in reversed(events):
        if getattr(event, "event_type", None) in ("chat.final", "chat.delta", "chat.message") or getattr(event, "is_complete", False):
            if attach_receipt_handle_to_event(event, handle):
                return
    attach_receipt_handle_to_event(events[-1], handle)


def error_response_payload(exc: BaseException) -> dict[str, Any]:
    code = getattr(exc, "governance_code", None)
    raw = getattr(exc, "governance_raw_code", None)
    detail_key = getattr(exc, "governance_detail_key", "")
    if code and raw:
        _, localized = governance_error_payload(str(raw))
        default_key = governance_error_detail_key(str(raw))
        return {
            "code": str(code),
            "error": localized,
            "message": localized,
            "detail_key": str(detail_key or default_key),
            "recoverable": True,
        }
    return {
        "code": "GOVERNANCE_DENIED",
        "error": "本次任务未执行，请稍后重试",
        "message": "本次任务未执行，请稍后重试",
        "detail_key": "genesisGovernance.taskNotExecuted",
        "recoverable": True,
    }
