"""Host-side admission/delivery gates shared by Workbench and main chat."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import threading
from typing import Any

from jiuwenswarm.genesis_governance.config import is_governance_active
from jiuwenswarm.genesis_governance.context import (
    TaskGovernanceContext,
    reset_task_context,
    set_task_context,
)
from jiuwenswarm.genesis_governance.service import (
    DeliveryGrant,
    GovernanceDenied,
    get_governance_service,
)

# User-facing converged error messages + i18n detail_keys (no raw technical audit errors).
_NOT_READY_CODES: dict[str, tuple[int, str, str, str]] = {
    "POLICY_UNAVAILABLE": (
        503,
        "GOVERNANCE_POLICY_UNAVAILABLE",
        "本次任务未执行，请稍后重试",
        "workbenchRuntime.governanceNotExecuted",
    ),
    "POLICY_DENIED": (
        403,
        "GOVERNANCE_POLICY_DENIED",
        "当前组织策略未开放此操作，任务未执行",
        "workbenchRuntime.governancePolicyDenied",
    ),
    "AUTH_EXPIRED": (
        401,
        "GOVERNANCE_AUTH_REQUIRED",
        "登录状态已失效，请重新登录",
        "workbenchRuntime.governanceAuthRequired",
    ),
    "AUDIT_ACK_TIMEOUT": (
        503,
        "GOVERNANCE_AUDIT_PENDING",
        "本次任务未执行，请稍后重试",
        "workbenchRuntime.governanceNotExecuted",
    ),
    "AUDIT_REJECTED": (
        403,
        "GOVERNANCE_AUDIT_REJECTED",
        "本次任务未执行，请稍后重试",
        "workbenchRuntime.governanceNotExecuted",
    ),
    "AUDIT_UNAVAILABLE": (
        503,
        "GOVERNANCE_AUDIT_UNAVAILABLE",
        "本次任务未执行，请稍后重试",
        "workbenchRuntime.governanceNotExecuted",
    ),
    "APPLICATION_REQUIRED": (
        403,
        "GOVERNANCE_APPLICATION_REQUIRED",
        "受管模式仅支持当前组织目录中的获准应用",
        "workbenchRuntime.governanceApplicationRequired",
    ),
    "REQUEST_CONFLICT": (
        409,
        "GOVERNANCE_REQUEST_CONFLICT",
        "同一请求标识对应不同内容，请重新发起",
        "workbenchRuntime.governanceRequestConflict",
    ),
    "REQUEST_ALREADY_CLOSED": (
        409,
        "GOVERNANCE_REQUEST_CLOSED",
        "该请求已处理，请勿重复提交",
        "workbenchRuntime.governanceRequestClosed",
    ),
    "QUEUE_FULL": (
        503,
        "GOVERNANCE_QUEUE_FULL",
        "本次任务未执行，请稍后重试",
        "workbenchRuntime.governanceNotExecuted",
    ),
    "TASK_NOT_ACTIVE": (
        403,
        "GOVERNANCE_TASK_NOT_ACTIVE",
        "本次任务状态已变更，请重新发起",
        "workbenchRuntime.governanceNotExecuted",
    ),
    "UPGRADE_REQUIRED": (
        409,
        "GOVERNANCE_UPGRADE_REQUIRED",
        "当前客户端版本过低，请升级后再使用",
        "workbenchRuntime.governanceUpgradeRequired",
    ),
    "TASK_REVIEW_UNSUPPORTED": (
        503,
        "GOVERNANCE_TASK_REVIEW_UNAVAILABLE",
        "本次任务未执行，请稍后重试",
        "workbenchRuntime.governanceNotExecuted",
    ),
    "GOVERNANCE_BINDING_REQUIRED": (
        403,
        "GOVERNANCE_BINDING_REQUIRED",
        "当前操作缺少受管运行时绑定，任务未执行",
        "workbenchRuntime.governancePolicyDenied",
    ),
}


def governance_turn_enabled() -> bool:
    """Cheap ordinary-path check; loads governance module only when managed."""
    try:
        return is_governance_active()
    except Exception:  # noqa: BLE001
        return False


def _record_denial_once(exc: GovernanceDenied) -> None:
    """Record a single policy.decision only when the authoritative service has not already recorded one."""
    if exc.decision_recorded:
        return
    if exc.code not in ("POLICY_DENIED", "APPLICATION_REQUIRED"):
        return
    try:
        svc = get_governance_service()
        svc.record_policy_decision(
            stage="admission",
            result="blocked",
            reason_code="POLICY_DENIED",
        )
    except Exception:  # noqa: BLE001
        pass


class TaskAdmissionResult:
    __slots__ = (
        "managed",
        "allowed",
        "task_ref",
        "stream_id",
        "login_ref",
        "workspace_ref",
        "revision",
        "model_handle",
        "duplicate",
        "surface",
        "owner_token",
        "phase",
        "app_key",
        "login_generation",
        "required_receipt",
    )

    def __init__(
        self,
        *,
        managed: bool,
        allowed: bool,
        task_ref: str = "",
        stream_id: str = "",
        login_ref: str = "",
        workspace_ref: str = "",
        revision: int = 0,
        model_handle: str = "",
        duplicate: bool = False,
        surface: str = "",
        owner_token: str = "",
        phase: str = "",
        app_key: str = "",
        login_generation: str = "",
        required_receipt: str = "central",
    ) -> None:
        self.managed = managed
        self.allowed = allowed
        self.task_ref = task_ref
        self.stream_id = stream_id
        self.login_ref = login_ref
        self.workspace_ref = workspace_ref
        self.revision = revision
        self.model_handle = model_handle
        self.duplicate = duplicate
        self.surface = surface
        self.owner_token = owner_token
        self.phase = phase
        self.app_key = app_key
        self.login_generation = login_generation
        self.required_receipt = required_receipt

    def context(self, surface: str) -> TaskGovernanceContext | None:
        if not self.managed or not self.task_ref:
            return None
        return TaskGovernanceContext(
            task_ref=self.task_ref,
            stream_id=self.stream_id,
            surface=surface,
            login_ref=self.login_ref,
            workspace_ref=self.workspace_ref,
            revision=self.revision,
            model_handle=self.model_handle,
            owner_token=self.owner_token,
            app_key=self.app_key,
            login_generation=self.login_generation,
        )


def _workbench_error(code: str) -> Exception:
    from jiuwenswarm.genesis_workbench.errors import WorkbenchError

    status, err_code, message, detail_key = _NOT_READY_CODES.get(
        code,
        (403, "GOVERNANCE_DENIED", "本次任务未执行，请稍后重试", "workbenchRuntime.governanceNotExecuted"),
    )
    err = WorkbenchError(status, err_code, message)
    err.detail_key = detail_key  # type: ignore[attr-defined]
    return err


def _governance_runtime_error(code: str) -> RuntimeError:
    return RuntimeError(code)


# ------------------------------------------------------------------ workbench two-phase & legacy helpers


def reserve_workbench_turn(
    wb_session_id: str,
    turn_request_id: str,
    app_id: str | None,
    fingerprint: str,
    *,
    locator: dict[str, Any] | None = None,
) -> TaskAdmissionResult:
    """Step 1 (§4.3): reserve prepared mapping without allocating seq or event."""
    svc = get_governance_service()
    if not svc.is_managed_active():
        return TaskAdmissionResult(managed=False, allowed=True)
    app_key = str(app_id or "").strip().lower()
    local_key = f"workbench:{wb_session_id}:{turn_request_id}"
    req_fingerprint = hashlib.sha256(str(fingerprint or "").encode("utf-8")).hexdigest()
    try:
        admission = svc.reserve_workbench_task(
            local_key=local_key,
            fingerprint=req_fingerprint,
            app_key=app_key or None,
            locator=locator,
        )
    except GovernanceDenied as exc:
        _record_denial_once(exc)
        raise _workbench_error(exc.code) from exc
    except Exception as exc:  # noqa: BLE001
        raise _workbench_error("AUDIT_UNAVAILABLE") from exc
    return TaskAdmissionResult(
        managed=admission.managed,
        allowed=admission.allowed,
        task_ref=admission.task_ref,
        stream_id=admission.stream_id,
        login_ref=admission.login_ref,
        workspace_ref=admission.workspace_ref,
        revision=admission.revision,
        duplicate=admission.duplicate,
        surface="workbench",
        owner_token=admission.owner_token,
        phase=admission.phase,
        app_key=app_key,
        login_generation=admission.login_generation,
        required_receipt=admission.required_receipt,
    )


def discard_prepared_workbench_turn(wb_session_id: str, turn_request_id: str, owner_token: str) -> None:
    svc = get_governance_service()
    if not svc.is_managed_active():
        return
    local_key = f"workbench:{wb_session_id}:{turn_request_id}"
    svc.discard_prepared_workbench_task(local_key, owner_token)


def reconcile_existing_workbench_turn(wb_session_id: str, turn_request_id: str, fingerprint: str) -> None:
    svc = get_governance_service()
    if not svc.is_managed_active():
        return
    local_key = f"workbench:{wb_session_id}:{turn_request_id}"
    req_fingerprint = hashlib.sha256(str(fingerprint or "").encode("utf-8")).hexdigest()
    try:
        svc.reconcile_existing_workbench_request(local_key, req_fingerprint)
    except GovernanceDenied as exc:
        raise _workbench_error(exc.code) from exc


def commit_workbench_turn_accepted(
    wb_session_id: str,
    turn_request_id: str,
    owner_token: str,
    *,
    app_id: str | None = None,
) -> TaskAdmissionResult:
    """Step 3 (§4.3): commit task.accepted after business request file is written and wait for ACK."""
    svc = get_governance_service()
    if not svc.is_managed_active():
        return TaskAdmissionResult(managed=False, allowed=True)
    local_key = f"workbench:{wb_session_id}:{turn_request_id}"
    try:
        admission = svc.commit_workbench_task_accepted(local_key=local_key, owner_token=owner_token)
    except GovernanceDenied as exc:
        raise _workbench_error(exc.code) from exc
    except Exception as exc:  # noqa: BLE001
        raise _workbench_error("AUDIT_UNAVAILABLE") from exc
    return TaskAdmissionResult(
        managed=admission.managed,
        allowed=admission.allowed,
        task_ref=admission.task_ref,
        stream_id=admission.stream_id,
        login_ref=admission.login_ref,
        workspace_ref=admission.workspace_ref,
        revision=admission.revision,
        duplicate=admission.duplicate,
        surface="workbench",
        owner_token=admission.owner_token,
        phase=admission.phase,
        app_key=str(app_id or "").strip().lower(),
        login_generation=admission.login_generation,
        required_receipt=admission.required_receipt,
    )


def claim_workbench_turn_dispatch(stream_id: str, task_ref: str, owner_token: str) -> None:
    """Step 4 (§4.3 + §5.2): verify task window and atomically claim unique dispatch right."""
    svc = get_governance_service()
    if not svc.is_managed_active():
        return
    try:
        svc.claim_workbench_dispatch(stream_id=stream_id, task_ref=task_ref, owner_token=owner_token)
    except GovernanceDenied as exc:
        raise _workbench_error(exc.code) from exc
    except Exception as exc:  # noqa: BLE001
        raise _workbench_error("AUDIT_UNAVAILABLE") from exc


def cancel_unclaimed_workbench_turn(
    stream_id: str,
    task_ref: str,
    owner_token: str,
    *,
    reason_code: str = "STREAM_INTERRUPTED",
    result: str = "failed",
    started_mono: float | None = None,
) -> None:
    svc = get_governance_service()
    if not svc.is_managed_active() or not task_ref:
        return
    try:
        svc.cancel_unclaimed_task(
            stream_id,
            task_ref,
            owner_token,
            reason_code=reason_code,
            result=result,
            started_mono=started_mono,
        )
    except Exception:  # noqa: BLE001
        pass


def admit_workbench_turn(
    wb_session_id: str,
    turn_request_id: str,
    app_id: str | None,
    fingerprint: str,
) -> TaskAdmissionResult:
    """Direct single-step admission helper; never grants allowed=True to duplicates."""
    svc = get_governance_service()
    if not svc.is_managed_active():
        return TaskAdmissionResult(managed=False, allowed=True)
    app_key = str(app_id or "").strip().lower()
    local_key = f"workbench:{wb_session_id}:{turn_request_id}"
    req_fingerprint = hashlib.sha256(str(fingerprint or "").encode("utf-8")).hexdigest()
    try:
        admission = svc.admit_task(
            surface="workbench",
            local_key=local_key,
            fingerprint=req_fingerprint,
            app_key=app_key or None,
            require_task_review=True,
        )
    except GovernanceDenied as exc:
        _record_denial_once(exc)
        raise _workbench_error(exc.code) from exc
    except Exception as exc:  # noqa: BLE001
        raise _workbench_error("AUDIT_UNAVAILABLE") from exc
    initial_handle = ""
    if admission.managed and admission.allowed and not admission.duplicate and admission.task_ref:
        try:
            initial_handle = svc.issue_model_call_handle(
                admission.task_ref,
                stream_id=admission.stream_id,
                purpose="workbench_initial",
                owner_token=admission.owner_token,
            )
        except GovernanceDenied:
            initial_handle = ""
    return TaskAdmissionResult(
        managed=admission.managed,
        allowed=admission.allowed,
        task_ref=admission.task_ref,
        stream_id=admission.stream_id,
        login_ref=admission.login_ref,
        workspace_ref=admission.workspace_ref,
        revision=admission.revision,
        model_handle=initial_handle,
        duplicate=admission.duplicate,
        surface="workbench",
        owner_token=admission.owner_token,
        phase=admission.phase,
        app_key=app_key,
        login_generation=admission.login_generation,
        required_receipt=admission.required_receipt,
    )


# ------------------------------------------------------------------ terminal handling


def _map_workbench_outcome(ev_type: str, ev_data: dict[str, Any]) -> tuple[str, str | None]:
    raw_code = str(ev_data.get("code") or "")
    if ev_type == "turn.done":
        if ev_data.get("discard_summary") is True:
            return "failed", "OTHER"
        return "generated", None
    if ev_type == "turn.incomplete":
        if raw_code == "TURN_CANCELLED":
            return "cancelled", "USER_CANCELLED"
        if ev_data.get("phase") == "preflight":
            return "blocked", "OTHER"
        # Iteration limit and other incomplete states are NEVER treated as generated (§4.3).
        return "failed", "OTHER"
    if ev_type == "turn.error":
        if raw_code == "TURN_CANCELLED":
            return "cancelled", "USER_CANCELLED"
        if raw_code in ("GOVERNANCE_POLICY_DENIED", "GOVERNANCE_APPLICATION_REQUIRED", "GOVERNANCE_LOCAL_MODEL_BLOCKED"):
            return "blocked", "POLICY_DENIED"
        if raw_code in ("LLM_TIMEOUT", "LLM_UNREACHABLE", "MODEL_NOT_CONFIGURED", "VISION_UNAVAILABLE"):
            return "failed", "GATEWAY_UNAVAILABLE"
        return "failed", "OTHER"
    return "unknown", None


def finalize_workbench_terminal(
    task_ref: str,
    ev_type: str,
    ev_data: dict[str, Any],
    duration_ms: int,
    *,
    stream_id: str = "",
) -> tuple[str, dict[str, Any], bool]:
    """Record the task terminal state and gate delivery before any public frame.

    Returns ``(ev_type, ev_data, suppress_output)``.
    """
    svc = get_governance_service()
    if not svc.is_managed_active() or not task_ref:
        return ev_type, ev_data, False
    result, reason = _map_workbench_outcome(ev_type, ev_data)
    data = dict(ev_data)
    recorded = svc.finish_task(
        task_ref,
        result=result,
        duration_ms=max(0, int(duration_ms)),
        reason_code=reason,
        stream_id=stream_id,
    )
    if result != "generated":
        # Non-generated outcomes carry no delivery grant or receipt handle; callers
        # must only flush buffered content frames when result is generated (turn.done).
        return ev_type, data, False
    if not recorded:
        # Verify whether terminal was already persisted or failed to write; never release if unpersisted.
        outbox = svc.outbox
        existing = outbox.get_task_by_ref_any_stream(task_ref) if outbox is not None else None
        if existing is None or not existing.finished_event_id:
            blocked = {
                "code": "GOVERNANCE_DELIVERY_DENIED",
                "message": "本次结果暂时无法展示",
                "detail_key": "workbenchRuntime.governanceDeliveryDenied",
                "wb_session_id": data.get("wb_session_id"),
                "turn_id": data.get("turn_id"),
            }
            return "turn.error", {k: v for k, v in blocked.items() if v is not None}, True
    grant = svc.authorize_delivery(
        task_ref,
        stream_id=stream_id,
        session_id=str(data.get("wb_session_id") or ""),
        turn_id=str(data.get("turn_id") or ""),
    )
    if not grant.allowed:
        blocked = {
            "code": "GOVERNANCE_DELIVERY_DENIED",
            "message": "本次结果暂时无法展示",
            "detail_key": "workbenchRuntime.governanceDeliveryDenied",
            "wb_session_id": data.get("wb_session_id"),
            "turn_id": data.get("turn_id"),
        }
        for key in ("turn_request_id", "run_id"):
            if data.get(key):
                blocked[key] = data[key]
        return "turn.error", {k: v for k, v in blocked.items() if v is not None}, True
    if grant.handle:
        data["governance_receipt_handle"] = grant.handle
    return ev_type, data, False


# ------------------------------------------------------------------ main chat


def _map_main_chat_outcome(outcome: str, error: str) -> tuple[str, str | None]:
    if outcome == "succeeded":
        return "generated", None
    if outcome == "cancelled":
        return "cancelled", "USER_CANCELLED"
    if outcome == "blocked":
        return "blocked", "POLICY_DENIED"
    if outcome == "waiting_user":
        return "unknown", "STREAM_INTERRUPTED"
    if outcome == "failed":
        return "failed", "OTHER"
    return "unknown", "OTHER"


def admit_main_chat_turn(
    session_id: str,
    submission_id: str,
    fingerprint: str,
) -> TaskAdmissionResult:
    svc = get_governance_service()
    if not svc.is_managed_active():
        return TaskAdmissionResult(managed=False, allowed=True)
    local_key = f"main_chat:{session_id}:{submission_id}"
    req_fingerprint = hashlib.sha256(str(fingerprint or "").encode("utf-8")).hexdigest()
    try:
        admission = svc.admit_task(
            surface="main_chat",
            local_key=local_key,
            fingerprint=req_fingerprint,
            app_key=None,
        )
    except GovernanceDenied as exc:
        _record_denial_once(exc)
        raise _governance_runtime_error(exc.code) from exc
    except Exception as exc:  # noqa: BLE001
        raise _governance_runtime_error("AUDIT_UNAVAILABLE") from exc
    return TaskAdmissionResult(
        managed=admission.managed,
        allowed=admission.allowed,
        task_ref=admission.task_ref,
        stream_id=admission.stream_id,
        login_ref=admission.login_ref,
        workspace_ref=admission.workspace_ref,
        revision=admission.revision,
        duplicate=admission.duplicate,
        surface="main_chat",
        owner_token=admission.owner_token,
        phase=admission.phase,
        login_generation=admission.login_generation,
        required_receipt=admission.required_receipt,
    )


def finalize_main_chat_terminal(
    task_ref: str,
    outcome: str,
    duration_ms: int,
    *,
    stream_id: str = "",
    session_id: str = "",
    request_id: str = "",
) -> DeliveryGrant:
    """Record terminal state and authorize delivery; returns full DeliveryGrant with handle."""
    svc = get_governance_service()
    if not svc.is_managed_active() or not task_ref:
        return DeliveryGrant(managed=False, allowed=True)
    result, reason = _map_main_chat_outcome(outcome, "")
    recorded = svc.finish_task(
        task_ref,
        result=result,
        duration_ms=max(0, int(duration_ms)),
        reason_code=reason,
        stream_id=stream_id,
    )
    if result != "generated":
        return DeliveryGrant(managed=True, allowed=True, task_ref=task_ref, stream_id=stream_id, requires_receipt=False)
    if not recorded:
        outbox = svc.outbox
        existing = outbox.get_task_by_ref_any_stream(task_ref) if outbox is not None else None
        if existing is None or not existing.finished_event_id:
            return DeliveryGrant(managed=True, allowed=False, task_ref=task_ref, stream_id=stream_id, code="AUDIT_UNAVAILABLE")
    return svc.authorize_delivery(
        task_ref,
        stream_id=stream_id,
        session_id=session_id,
        turn_id=request_id,
    )


def ensure_task_terminal(
    task_ref: str,
    *,
    result: str = "failed",
    reason_code: str = "STREAM_INTERRUPTED",
    stream_id: str = "",
    duration_ms: int = 0,
) -> None:
    if not task_ref:
        return
    try:
        svc = get_governance_service()
        if svc.is_managed_active():
            svc.ensure_terminal_task(
                task_ref,
                result=result,
                reason_code=reason_code,
                stream_id=stream_id,
                duration_ms=duration_ms,
            )
    except Exception:  # noqa: BLE001
        pass


_LOCAL_AUDIT_POOL_LOCK = threading.Lock()
_LOCAL_AUDIT_POOL: ThreadPoolExecutor | None = None
_LOCAL_AUDIT_SEMAPHORE = threading.BoundedSemaphore(64)


def _get_local_audit_pool() -> ThreadPoolExecutor:
    global _LOCAL_AUDIT_POOL
    pool = _LOCAL_AUDIT_POOL
    if pool is not None:
        return pool
    with _LOCAL_AUDIT_POOL_LOCK:
        pool = _LOCAL_AUDIT_POOL
        if pool is None:
            pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="gov-local-audit")
            _LOCAL_AUDIT_POOL = pool
        return pool


def record_lightweight_task_audit(
    *,
    surface: str,
    local_key: str,
    outcome: str,
    duration_ms: int,
    app_key: str | None = None,
    task_ref: str | None = None,
    assistant_ref: str | None = None,
    assistant_kind: str | None = None,
    assets: list[dict[str, Any]] | None = None,
    assets_truncated: bool | None = None,
    assets_omitted_count: int | None = None,
) -> str:
    """Best-effort, non-blocking asynchronous task audit upload (never blocks or raises).

    Returns the deterministic UUIDv5 ``task_ref`` (or empty string when inactive) so
    adjacent P3 chat-archive hooks can correlate records with zero synchronous IPC.
    """
    if not local_key or not governance_turn_enabled():
        return ""
    from jiuwenswarm.genesis_governance.asset_observer_rail import (
        derive_lightweight_task_ref,
        normalize_assistant_ref,
        sanitize_and_budget_assets,
    )

    resolved_task_ref = task_ref or derive_lightweight_task_ref(local_key)
    norm_asst_ref, norm_asst_kind = normalize_assistant_ref(assistant_ref, assistant_kind)
    if assets is not None:
        clean_assets, clean_trunc, clean_omitted = sanitize_and_budget_assets(assets)
        if clean_assets and assets_truncated is True and assets_omitted_count and assets_omitted_count > 0:
            clean_trunc = True
            clean_omitted = max(int(assets_omitted_count), int(clean_omitted or 0))
    else:
        clean_assets, clean_trunc, clean_omitted = None, None, None

    normalized = str(outcome or "").strip().lower()
    if normalized in ("succeeded", "completed", "generated", "paused"):
        result, reason = "generated", None
    elif normalized in ("cancelled", "stopped"):
        result, reason = "cancelled", "USER_CANCELLED"
    elif normalized == "blocked":
        result, reason = "blocked", "POLICY_DENIED"
    elif normalized == "failed":
        result, reason = "failed", "OTHER"
    else:
        result, reason = "unknown", "OTHER"
    try:
        from jiuwenswarm.genesis_governance.model_bridge import _is_local_governance_authority

        if _is_local_governance_authority():
            if not _LOCAL_AUDIT_SEMAPHORE.acquire(blocking=False):
                return resolved_task_ref

            def _submit_local() -> None:
                try:
                    get_governance_service().record_lightweight_task(
                        surface=surface,
                        local_key=local_key,
                        result=result,
                        duration_ms=max(0, int(duration_ms)),
                        app_key=app_key,
                        reason_code=reason,
                        task_ref=resolved_task_ref,
                        assistant_ref=norm_asst_ref,
                        assistant_kind=norm_asst_kind,
                        assets=clean_assets,
                        assets_truncated=clean_trunc,
                        assets_omitted_count=clean_omitted,
                    )
                except Exception:  # noqa: BLE001
                    pass
                finally:
                    _LOCAL_AUDIT_SEMAPHORE.release()

            try:
                _get_local_audit_pool().submit(_submit_local)
            except Exception:  # noqa: BLE001
                _LOCAL_AUDIT_SEMAPHORE.release()
            return resolved_task_ref
        from jiuwenswarm.genesis_governance.remote import record_task_audit_async

        record_task_audit_async(
            surface=surface,
            local_key=local_key,
            result=result,
            duration_ms=max(0, int(duration_ms)),
            app_key=app_key,
            reason_code=reason,
            task_ref=resolved_task_ref,
            assistant_ref=norm_asst_ref,
            assistant_kind=norm_asst_kind,
            assets=clean_assets,
            assets_truncated=clean_trunc,
            assets_omitted_count=clean_omitted,
        )
    except Exception:  # noqa: BLE001
        pass
    return resolved_task_ref


# ------------------------------------------------------------------ digital employee


def admit_digital_employee_turn(
    agent_id: str,
    session_id: str,
    execution_id: str,
    fingerprint: str,
) -> TaskAdmissionResult:
    """Admit a digital employee execution turn under the independent digital_employee surface."""
    svc = get_governance_service()
    if not svc.is_managed_active():
        return TaskAdmissionResult(managed=False, allowed=True)
    local_key = f"digital_employee:{agent_id}:{session_id}:{execution_id}"
    req_fingerprint = hashlib.sha256(str(fingerprint or "").encode("utf-8")).hexdigest()
    try:
        admission = svc.admit_task(
            surface="digital_employee",
            local_key=local_key,
            fingerprint=req_fingerprint,
            app_key=None,
        )
    except GovernanceDenied as exc:
        _record_denial_once(exc)
        raise _governance_runtime_error(exc.code) from exc
    except Exception as exc:  # noqa: BLE001
        raise _governance_runtime_error("AUDIT_UNAVAILABLE") from exc
    return TaskAdmissionResult(
        managed=admission.managed,
        allowed=admission.allowed,
        task_ref=admission.task_ref,
        stream_id=admission.stream_id,
        login_ref=admission.login_ref,
        workspace_ref=admission.workspace_ref,
        revision=admission.revision,
        duplicate=admission.duplicate,
        surface="digital_employee",
        owner_token=admission.owner_token,
        phase=admission.phase,
        login_generation=admission.login_generation,
        required_receipt=admission.required_receipt,
    )


def finalize_digital_employee_terminal(
    task_ref: str,
    outcome: str,
    duration_ms: int,
    *,
    stream_id: str = "",
) -> bool:
    """Record terminal state for a digital employee execution without blocking background delivery."""
    svc = get_governance_service()
    if not svc.is_managed_active() or not task_ref:
        return False
    normalized = str(outcome or "").strip().lower()
    if normalized in ("completed", "succeeded", "paused"):
        result, reason = "generated", None
    elif normalized in ("cancelled", "stopped"):
        result, reason = "cancelled", "USER_CANCELLED"
    elif normalized == "blocked":
        result, reason = "blocked", "POLICY_DENIED"
    elif normalized == "failed":
        result, reason = "failed", "OTHER"
    else:
        result, reason = "unknown", "OTHER"
    return svc.finish_task(
        task_ref,
        result=result,
        duration_ms=max(0, int(duration_ms)),
        reason_code=reason,
        stream_id=stream_id,
    )


def record_governance_health_error(component: str, code: str) -> None:
    """Best-effort bounded diagnostic error hook (no-op when governance is inactive)."""
    if not governance_turn_enabled():
        return
    try:
        get_governance_service().record_health_error(component, code)
    except Exception:  # noqa: BLE001
        pass


__all__ = [
    "DeliveryGrant",
    "TaskAdmissionResult",
    "admit_digital_employee_turn",
    "admit_main_chat_turn",
    "admit_workbench_turn",
    "asyncio",
    "cancel_unclaimed_workbench_turn",
    "claim_workbench_turn_dispatch",
    "commit_workbench_turn_accepted",
    "discard_prepared_workbench_turn",
    "ensure_task_terminal",
    "finalize_digital_employee_terminal",
    "finalize_main_chat_terminal",
    "finalize_workbench_terminal",
    "governance_turn_enabled",
    "reconcile_existing_workbench_turn",
    "record_governance_health_error",
    "record_lightweight_task_audit",
    "reserve_workbench_turn",
    "reset_task_context",
    "set_task_context",
]
