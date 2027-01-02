"""Web-host -> AgentServer governance bridge (loopback + shared secret).

Only used in managed release mode. Ordinary builds never call these helpers.
"""

from __future__ import annotations

import atexit
from concurrent.futures import ThreadPoolExecutor
import logging
import threading
import time
from typing import Any

import httpx

from jiuwenswarm.genesis_governance.config import is_governance_active
from jiuwenswarm.genesis_governance.identity import read_or_create_internal_secret

logger = logging.getLogger(__name__)

AGENT_GOVERNANCE_PREFIX = "/api/v1/genesis/governance"
_SECRET_HEADER = "X-WorkPal-Governance-Secret"

_HTTP_CLIENT_LOCK = threading.Lock()
_HTTP_CLIENT: httpx.Client | None = None
_AUDIT_EXECUTOR_LOCK = threading.Lock()
_AUDIT_EXECUTOR: ThreadPoolExecutor | None = None
_MAX_PENDING_AUDIT_SUBMITS = 64
_PENDING_AUDIT_SEMAPHORE = threading.BoundedSemaphore(_MAX_PENDING_AUDIT_SUBMITS)
_UNREACHABLE_LOCK = threading.Lock()
_UNREACHABLE_UNTIL: dict[str, float] = {}
_UNREACHABLE_COOLDOWN_S = 0.8
_LOOPBACK_CONNECT_TIMEOUT_S = 0.5


def _is_unreachable_cooling(base: str) -> bool:
    if not base:
        return False
    now = time.monotonic()
    with _UNREACHABLE_LOCK:
        until = _UNREACHABLE_UNTIL.get(base, 0.0)
        if until <= now:
            _UNREACHABLE_UNTIL.pop(base, None)
            return False
        return True


def _record_unreachable(base: str) -> None:
    if not base:
        return
    with _UNREACHABLE_LOCK:
        _UNREACHABLE_UNTIL[base] = time.monotonic() + _UNREACHABLE_COOLDOWN_S


def _clear_unreachable(base: str) -> None:
    if not base:
        return
    with _UNREACHABLE_LOCK:
        _UNREACHABLE_UNTIL.pop(base, None)


def reset_remote_state() -> None:
    """Clear loopback reachability cooldown state (primarily for tests)."""
    with _UNREACHABLE_LOCK:
        _UNREACHABLE_UNTIL.clear()


def _loopback_timeout(timeout: float) -> httpx.Timeout:
    return httpx.Timeout(
        connect=min(_LOOPBACK_CONNECT_TIMEOUT_S, timeout),
        read=timeout,
        write=timeout,
        pool=min(_LOOPBACK_CONNECT_TIMEOUT_S, timeout),
    )


def _get_audit_executor() -> ThreadPoolExecutor:
    global _AUDIT_EXECUTOR
    executor = _AUDIT_EXECUTOR
    if executor is not None:
        return executor
    with _AUDIT_EXECUTOR_LOCK:
        executor = _AUDIT_EXECUTOR
        if executor is None:
            executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="gov-audit")
            _AUDIT_EXECUTOR = executor
        return executor


def _get_http_client() -> httpx.Client:
    """Return a shared keep-alive loopback httpx.Client to avoid per-call TCP setup overhead."""
    global _HTTP_CLIENT
    client = _HTTP_CLIENT
    if client is not None and not client.is_closed:
        return client
    with _HTTP_CLIENT_LOCK:
        client = _HTTP_CLIENT
        if client is None or client.is_closed:
            # Keep expiry below Uvicorn's 5s default keep-alive timeout to avoid reusing
            # half-closed loopback sockets while still pooling burst requests.
            client = httpx.Client(
                trust_env=False,
                limits=httpx.Limits(
                    max_connections=16,
                    max_keepalive_connections=8,
                    keepalive_expiry=3.0,
                ),
            )
            _HTTP_CLIENT = client
        return client


def _close_http_client() -> None:
    global _HTTP_CLIENT, _AUDIT_EXECUTOR
    with _HTTP_CLIENT_LOCK:
        client = _HTTP_CLIENT
        _HTTP_CLIENT = None
    if client is not None and not client.is_closed:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass
    with _AUDIT_EXECUTOR_LOCK:
        executor = _AUDIT_EXECUTOR
        _AUDIT_EXECUTOR = None
    if executor is not None:
        try:
            executor.shutdown(wait=False, cancel_futures=True)
        except Exception:  # noqa: BLE001
            pass
    reset_remote_state()


atexit.register(_close_http_client)


def _agent_base() -> str:
    try:
        from jiuwenswarm.genesis_workbench.runtime_endpoint import resolve_workbench_runtime_base

        return resolve_workbench_runtime_base().rstrip("/")
    except Exception:  # noqa: BLE001
        return ""


def _headers() -> dict[str, str]:
    return {_SECRET_HEADER: read_or_create_internal_secret(), "Accept": "application/json"}


def _request(
    method: str,
    path: str,
    payload: dict[str, Any] | None,
    *,
    timeout: float = 4.0,
    use_cooldown: bool | None = None,
) -> dict[str, Any] | None:
    base = _agent_base()
    if not base:
        return None
    apply_cooldown = (method.upper() == "GET") if use_cooldown is None else use_cooldown
    if apply_cooldown and _is_unreachable_cooling(base):
        return None
    url = f"{base}{AGENT_GOVERNANCE_PREFIX}{path}"
    for attempt in range(2):
        try:
            client = _get_http_client()
            headers = _headers()
            if payload is not None:
                headers["Content-Type"] = "application/json"
            resp = client.request(
                method,
                url,
                json=payload,
                headers=headers,
                timeout=_loopback_timeout(timeout),
            )
            _clear_unreachable(base)
            if resp.status_code != 200:
                return None
            data = resp.json()
            return data if isinstance(data, dict) else None
        except httpx.RemoteProtocolError:
            if attempt == 0:
                continue
            return None
        except (httpx.ConnectError, httpx.ConnectTimeout):
            _record_unreachable(base)
            return None
        except Exception:  # noqa: BLE001
            return None
    return None


def notify_agent_session_changed(action: str = "changed") -> None:
    """Fire-and-forget notification after login/logout/refresh in the web host."""
    if action not in ("login", "logout", "wakeup") and not is_governance_active():
        return

    def _send() -> None:
        _request("POST", "/internal/session-changed", {"action": action[:32]}, timeout=2.0, use_cooldown=False)

    threading.Thread(target=_send, name="gov-notify", daemon=True).start()


def claim_model_handle(
    handle: str,
    *,
    target_model: str = "",
    purpose: str = "",
) -> tuple[bool, dict[str, Any] | None]:
    """Return ``(managed, claim_result)`` for a single-use model call handle."""
    if not is_governance_active():
        return False, None
    if not handle:
        return True, None
    payload: dict[str, Any] = {"handle": handle[:256]}
    if target_model:
        payload["target_model"] = target_model[:128]
    if purpose:
        payload["purpose"] = purpose[:64]
    result = _request("POST", "/internal/claim-model-call", payload, timeout=2.0)
    if not result or not result.get("allowed"):
        return True, None
    return True, result


def record_task_audit_async(
    *,
    surface: str,
    local_key: str,
    result: str = "generated",
    duration_ms: int = 0,
    app_key: str | None = None,
    reason_code: str | None = None,
    task_ref: str | None = None,
    assistant_ref: str | None = None,
    assistant_kind: str | None = None,
    assets: list[dict[str, Any]] | None = None,
    assets_truncated: bool | None = None,
    assets_omitted_count: int | None = None,
) -> None:
    """Fire-and-forget asynchronous task audit report to the Front AgentServer.

    Drops gracefully when governance is inactive, queue is saturated, or Front is unreachable.
    """
    if not is_governance_active() or not local_key:
        return
    if not _PENDING_AUDIT_SEMAPHORE.acquire(blocking=False):
        return
    payload: dict[str, Any] = {
        "surface": str(surface or "main_chat")[:32],
        "local_key": str(local_key)[:256],
        "result": str(result or "unknown")[:32],
        "duration_ms": max(0, int(duration_ms)),
    }
    if app_key:
        payload["app_key"] = str(app_key)[:64]
    if reason_code:
        payload["reason_code"] = str(reason_code)[:64]
    if task_ref:
        payload["task_ref"] = str(task_ref)[:64]
    if assistant_ref and assistant_kind:
        payload["assistant_ref"] = str(assistant_ref)[:64]
        payload["assistant_kind"] = str(assistant_kind)[:16]
    if assets:
        payload["assets"] = assets
    if assets_truncated is True and assets_omitted_count and assets_omitted_count > 0:
        payload["assets_truncated"] = True
        payload["assets_omitted_count"] = int(assets_omitted_count)

    def _send() -> None:
        try:
            _request("POST", "/internal/record-task-audit", payload, timeout=2.0, use_cooldown=True)
        except Exception:  # noqa: BLE001
            pass
        finally:
            _PENDING_AUDIT_SEMAPHORE.release()

    try:
        _get_audit_executor().submit(_send)
    except Exception:  # noqa: BLE001
        _PENDING_AUDIT_SEMAPHORE.release()


def fetch_managed_stream() -> tuple[bool, str]:
    """Return ``(managed, stream_id)``; stream_id is empty when policy is not ready."""
    if not is_governance_active():
        return False, ""
    result = _request("GET", "/internal/stream", None, timeout=2.0)
    if not result:
        return True, ""
    return True, str(result.get("stream_id") or "")


def fetch_managed_policy() -> dict[str, Any] | None:
    """Return the current managed policy summary from the AgentServer authority."""
    if not is_governance_active():
        return None
    return _request("GET", "/internal/policy", None, timeout=2.0)


def enable_managed_app_open() -> bool:
    return is_governance_active()


def prepare_open_ref(app_key: str) -> str:
    if not is_governance_active():
        return ""
    result = _request("POST", "/internal/app-open-intent", {"app_key": app_key[:64]}, timeout=2.0)
    return str((result or {}).get("open_ref") or "")


def prepare_web_host_app_open(app_key: str) -> str:
    return prepare_open_ref(app_key)


def record_web_host_app_open(app_key: str, result: str) -> None:
    if not is_governance_active():
        return
    _request("POST", "/internal/app-open", {"app_key": app_key[:64], "result": result[:32]}, timeout=2.0)


def forward_public(method: str, subpath: str, payload: dict[str, Any] | None, *, timeout: float = 5.0) -> tuple[int, dict[str, Any]]:
    """Forward a whitelisted public governance route to the AgentServer authority."""
    base = _agent_base()
    if not base:
        return 503, {"error": {"code": "GOVERNANCE_UNAVAILABLE", "message": "受管治理服务暂不可用"}}
    is_read_only = method.upper() == "GET"
    if is_read_only and _is_unreachable_cooling(base):
        return 503, {"error": {"code": "GOVERNANCE_UNAVAILABLE", "message": "受管治理服务暂不可用"}}
    url = f"{base}{AGENT_GOVERNANCE_PREFIX}{subpath}"
    resp = None
    for attempt in range(2):
        try:
            client = _get_http_client()
            headers = _headers()
            if payload is not None:
                headers["Content-Type"] = "application/json"
            resp = client.request(
                method,
                url,
                json=payload,
                headers=headers,
                timeout=_loopback_timeout(timeout),
            )
            _clear_unreachable(base)
            break
        except httpx.RemoteProtocolError:
            if attempt == 0:
                continue
            return 503, {"error": {"code": "GOVERNANCE_UNAVAILABLE", "message": "受管治理服务暂不可用"}}
        except (httpx.ConnectError, httpx.ConnectTimeout):
            _record_unreachable(base)
            return 503, {"error": {"code": "GOVERNANCE_UNAVAILABLE", "message": "受管治理服务暂不可用"}}
        except Exception:  # noqa: BLE001
            return 503, {"error": {"code": "GOVERNANCE_UNAVAILABLE", "message": "受管治理服务暂不可用"}}
    if resp is None:
        return 503, {"error": {"code": "GOVERNANCE_UNAVAILABLE", "message": "受管治理服务暂不可用"}}
    try:
        data = resp.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        data = {"error": {"code": "GOVERNANCE_UNAVAILABLE", "message": "受管治理服务返回无效"}}
    return resp.status_code, data
