"""Helpers for injecting managed model-gateway headers at every model exit."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any
import uuid

from jiuwenswarm.genesis_governance.config import is_governance_active
from jiuwenswarm.genesis_governance.context import current_task_context
from jiuwenswarm.genesis_governance.remote import (
    claim_model_handle,
    fetch_managed_policy,
    fetch_managed_stream,
)

logger = logging.getLogger(__name__)

HEADER_LOCAL_CALL = "X-WorkPal-Local-Call"
HEADER_STREAM = "X-WorkPal-Stream"
HEADER_TASK = "X-WorkPal-Task"
HEADER_SURFACE = "X-WorkPal-Surface"
HEADER_APP = "X-WorkPal-App"


def _is_local_governance_authority() -> bool:
    """True when this process hosts the active AgentServer governance authority."""
    try:
        from jiuwenswarm.genesis_governance.service import _DEFAULT_SERVICE

        svc = _DEFAULT_SERVICE
        if svc is None:
            return False
        return bool(getattr(svc, "_started", False) or svc.outbox is not None or getattr(svc, "_stream_id", ""))
    except Exception:  # noqa: BLE001
        return False


def issue_per_call_handle(*, target_model: str = "", purpose: str = "chat") -> str:
    """Mint a fresh single-use local call handle for the current managed task context."""
    if not is_governance_active():
        return ""
    ctx = current_task_context()
    if ctx is None or not ctx.task_ref:
        return ""
    try:
        from jiuwenswarm.genesis_governance.service import get_governance_service

        return get_governance_service().issue_model_call_handle(
            ctx.task_ref,
            stream_id=ctx.stream_id,
            target_model=target_model,
            purpose=purpose,
            owner_token=ctx.owner_token,
        )
    except Exception:  # noqa: BLE001
        return ""


def current_model_handle(*, target_model: str = "", purpose: str = "chat") -> str:
    """Return a fresh single-use handle for the current task, or explicit context handle if set."""
    if not is_governance_active():
        return ""
    fresh = issue_per_call_handle(target_model=target_model, purpose=purpose)
    if fresh:
        return fresh
    ctx = current_task_context()
    return ctx.model_handle if ctx is not None else ""


def claim_task_headers(
    handle: str,
    *,
    target_model: str = "",
    purpose: str = "chat",
    expected_login_ref: str = "",
    expected_generation: str = "",
) -> tuple[bool, dict[str, str], str]:
    """Atomically claim single-use task headers for one model call.

    Process role determines local vs remote claim: an explicit denial from the
    local authority never falls back to a second HTTP claim attempt.
    """
    if not is_governance_active():
        return False, {}, ""
    if not handle:
        return True, {}, "GOVERNANCE_DENIED"
    claim: dict[str, Any] | None = None
    if _is_local_governance_authority():
        try:
            from jiuwenswarm.genesis_governance.service import get_governance_service

            claim = get_governance_service().claim_model_handle(
                handle,
                target_model=target_model,
                purpose=purpose,
            )
        except Exception:  # noqa: BLE001
            claim = None
    else:
        managed, remote_claim = claim_model_handle(
            handle,
            target_model=target_model,
            purpose=purpose,
        )
        if not managed:
            return False, {}, ""
        claim = remote_claim

    if not claim or not claim.get("stream_id") or not claim.get("task_ref"):
        return True, {}, "GOVERNANCE_DENIED"
    if expected_login_ref and str(claim.get("login_ref") or "") != expected_login_ref:
        return True, {}, "GOVERNANCE_IDENTITY_MISMATCH"
    if expected_generation and claim.get("login_generation") and str(claim.get("login_generation")) != expected_generation:
        return True, {}, "GOVERNANCE_IDENTITY_MISMATCH"
    out_headers: dict[str, str] = {
        HEADER_STREAM: str(claim["stream_id"]),
        HEADER_TASK: str(claim["task_ref"]),
    }
    claim_surface = str(claim.get("surface") or "").strip().lower()
    if claim_surface:
        out_headers[HEADER_SURFACE] = claim_surface
    claim_app = str(claim.get("app_key") or "").strip().lower()
    if claim_surface == "workbench" and claim_app:
        out_headers[HEADER_APP] = claim_app
    return True, out_headers, ""


def _classify_unavailable_reason(status_info: dict[str, Any] | None) -> str:
    """Classify why a managed stream_id is unavailable into an actionable gate code."""
    if not isinstance(status_info, dict):
        return "GOVERNANCE_HANDSHAKING"
    state = str(status_info.get("state") or "").strip().lower()
    action = str(status_info.get("action_required") or "").strip().lower()
    if action == "reauth_required":
        return "GOVERNANCE_REAUTH_REQUIRED"
    if action == "notice_required" or state == "notice_required":
        return "GOVERNANCE_NOTICE_REQUIRED"
    if action == "upgrade_required":
        return "GOVERNANCE_UPGRADE_REQUIRED"
    if action == "permission_denied":
        return "GOVERNANCE_PERMISSION_DENIED"
    if action == "restricted" or state == "restricted":
        return "GOVERNANCE_RESTRICTED"
    if state == "paused":
        return "GOVERNANCE_PAUSED"
    if state in ("", "verifying", "login_pending", "context_pending"):
        return "GOVERNANCE_HANDSHAKING"
    return "GOVERNANCE_NOT_READY"


def managed_stream_headers() -> tuple[bool, dict[str, str], str]:
    """Return ``(managed, headers, error_code)`` for /models and /quota calls."""
    if not is_governance_active():
        return False, {}, ""
    stream_id = ""
    local_authority = _is_local_governance_authority()
    if local_authority:
        try:
            from jiuwenswarm.genesis_governance.service import get_governance_service

            stream_id = get_governance_service().current_managed_stream()
        except Exception:  # noqa: BLE001
            stream_id = ""
    else:
        managed, remote_stream = fetch_managed_stream()
        if not managed:
            return False, {}, ""
        stream_id = remote_stream
    if not stream_id:
        status_info: dict[str, Any] | None = None
        if local_authority:
            try:
                from jiuwenswarm.genesis_governance.service import get_governance_service

                status_info = get_governance_service().public_status()
            except Exception:  # noqa: BLE001
                status_info = None
        else:
            status_info = fetch_managed_policy()
        return True, {}, _classify_unavailable_reason(status_info)
    return True, {HEADER_STREAM: stream_id}, ""


_policy_cache_lock = threading.Lock()
_policy_cache: dict[str, Any] = {"at": 0.0, "value": None, "revision": 0}
_stream_cache_lock = threading.Lock()
_stream_cache: dict[str, Any] = {"at": 0.0, "stream_id": "", "key": ""}


def invalidate_policy_cache() -> None:
    with _policy_cache_lock:
        _policy_cache["at"] = 0.0
        _policy_cache["value"] = None
        _policy_cache["revision"] = 0
    with _stream_cache_lock:
        _stream_cache["at"] = 0.0
        _stream_cache["stream_id"] = ""
        _stream_cache["key"] = ""


def lightweight_gateway_headers(
    *,
    include_task: bool = False,
    surface: str = "main_chat",
    cache_key: str = "",
) -> dict[str, str]:
    """Attach lightweight non-blocking stream/task metadata for Platform gateway calls.

    Never mints per-call handles, never blocks when governance is warming up or
    offline, and keys the short-lived stream_id cache by ``cache_key`` (e.g.
    ``login_ref:login_generation``) so account switches invalidate immediately.
    """
    if not is_governance_active():
        return {}
    stream_id = ""
    if _is_local_governance_authority():
        try:
            from jiuwenswarm.genesis_governance.service import get_governance_service

            stream_id = get_governance_service().current_managed_stream()
        except Exception:  # noqa: BLE001
            stream_id = ""
    else:
        now = time.monotonic()
        with _stream_cache_lock:
            cached_id = str(_stream_cache.get("stream_id") or "")
            cached_at = float(_stream_cache.get("at") or 0.0)
            cached_key = str(_stream_cache.get("key") or "")
            if cached_id and cached_key == cache_key and (now - cached_at) < 5.0:
                stream_id = cached_id
        if not stream_id:
            managed, remote_stream = fetch_managed_stream()
            if managed and remote_stream:
                stream_id = remote_stream
                with _stream_cache_lock:
                    _stream_cache["at"] = time.monotonic()
                    _stream_cache["stream_id"] = stream_id
                    _stream_cache["key"] = cache_key
    if not stream_id:
        return {}
    headers: dict[str, str] = {HEADER_STREAM: stream_id}
    if include_task:
        headers[HEADER_TASK] = str(uuid.uuid4())
        normalized_surface = str(surface or "main_chat").strip().lower()
        if normalized_surface in ("main_chat", "workbench", "digital_employee"):
            headers[HEADER_SURFACE] = normalized_surface
    return headers


def policy_allows_personal_pool() -> bool | None:
    """Return policy permission, or None when the build is not managed."""
    if not is_governance_active():
        return None
    now = time.monotonic()
    with _policy_cache_lock:
        if _policy_cache.get("value") is not None and now - float(_policy_cache.get("at") or 0.0) < 2.0:
            return bool(_policy_cache.get("value"))
    value = False
    revision = 0
    if _is_local_governance_authority():
        try:
            from jiuwenswarm.genesis_governance.service import get_governance_service

            svc = get_governance_service()
            value = bool(svc.allow_personal_pool())
            revision = int((svc.status().get("policy") or {}).get("revision") or 0)
        except Exception:  # noqa: BLE001
            value = False
    else:
        remote = fetch_managed_policy()
        if isinstance(remote, dict):
            state = str(remote.get("state") or "")
            value = bool(remote.get("allow_personal_pool")) and state == "ready" and bool(remote.get("stream_id"))
            revision = int(remote.get("revision") or 0)
    with _policy_cache_lock:
        _policy_cache["at"] = now
        _policy_cache["value"] = value
        _policy_cache["revision"] = revision
    return value


def current_managed_policy_revision() -> int:
    if not is_governance_active():
        return 0
    if _is_local_governance_authority():
        try:
            from jiuwenswarm.genesis_governance.service import get_governance_service

            return int((get_governance_service().status().get("policy") or {}).get("revision") or 0)
        except Exception:  # noqa: BLE001
            return 0
    now = time.monotonic()
    with _policy_cache_lock:
        fresh = _policy_cache.get("value") is not None and now - float(_policy_cache.get("at") or 0.0) < 2.0
        cached_rev = int(_policy_cache.get("revision") or 0)
    if fresh:
        return cached_rev
    # Hydrate shared 2s policy cache from AgentServer so all worker/web processes
    # observe a consistent policy revision before matching disk model caches.
    policy_allows_personal_pool()
    with _policy_cache_lock:
        return int(_policy_cache.get("revision") or 0)


def filter_managed_models(models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop personal-pool models when managed policy forbids them."""
    allowed = policy_allows_personal_pool()
    if allowed is None or allowed:
        return models
    filtered: list[dict[str, Any]] = []
    for item in models:
        if not isinstance(item, dict):
            continue
        scope = str(item.get("resource_scope") or "").strip().lower()
        if not scope and str(item.get("owned_by") or "").strip().lower() == "user":
            scope = "user"
        if scope == "user":
            continue
        filtered.append(item)
    return filtered
