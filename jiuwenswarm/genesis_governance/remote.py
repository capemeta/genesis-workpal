"""Web-host -> AgentServer governance bridge (loopback + shared secret).

Only used in managed release mode. Ordinary builds never call these helpers.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

import httpx

from jiuwenswarm.genesis_governance.config import is_governance_active
from jiuwenswarm.genesis_governance.identity import read_or_create_internal_secret

logger = logging.getLogger(__name__)

AGENT_GOVERNANCE_PREFIX = "/api/v1/genesis/governance"
_SECRET_HEADER = "X-WorkPal-Governance-Secret"


def _agent_base() -> str:
    try:
        from jiuwenswarm.genesis_workbench.runtime_endpoint import resolve_workbench_runtime_base

        return resolve_workbench_runtime_base().rstrip("/")
    except Exception:  # noqa: BLE001
        return ""


def _headers() -> dict[str, str]:
    return {_SECRET_HEADER: read_or_create_internal_secret(), "Accept": "application/json"}


def _request(method: str, path: str, payload: dict[str, Any] | None, *, timeout: float = 4.0) -> dict[str, Any] | None:
    base = _agent_base()
    if not base:
        return None
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            headers = _headers()
            if payload is not None:
                headers["Content-Type"] = "application/json"
            resp = client.request(method, f"{base}{AGENT_GOVERNANCE_PREFIX}{path}", json=payload, headers=headers)
        if resp.status_code != 200:
            return None
        data = resp.json()
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None


def notify_agent_session_changed(action: str = "changed") -> None:
    """Fire-and-forget notification after login/logout/refresh in the web host."""
    if action not in ("login", "logout", "wakeup") and not is_governance_active():
        return

    def _send() -> None:
        _request("POST", "/internal/session-changed", {"action": action[:32]}, timeout=2.0)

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
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            headers = _headers()
            if payload is not None:
                headers["Content-Type"] = "application/json"
            resp = client.request(method, f"{base}{AGENT_GOVERNANCE_PREFIX}{subpath}", json=payload, headers=headers)
    except Exception:  # noqa: BLE001
        return 503, {"error": {"code": "GOVERNANCE_UNAVAILABLE", "message": "受管治理服务暂不可用"}}
    try:
        data = resp.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        data = {"error": {"code": "GOVERNANCE_UNAVAILABLE", "message": "受管治理服务返回无效"}}
    return resp.status_code, data
