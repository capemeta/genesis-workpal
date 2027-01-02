"""AgentServer governance HTTP routes (authority + internal loopback endpoints)."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
import threading
from typing import Any

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse

from jiuwenswarm.genesis_governance.identity import read_or_create_internal_secret
from jiuwenswarm.genesis_governance.remote import AGENT_GOVERNANCE_PREFIX
from jiuwenswarm.genesis_governance.service import get_governance_service

logger = logging.getLogger(__name__)

_SECRET_HEADER = "X-WorkPal-Governance-Secret"
_MAX_BODY = 8192
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_OPEN_RESULTS = frozenset({"host_opened", "handed_off", "denied", "failed", "unknown"})
_RECEIPT_RESULTS = frozenset({"rendered", "failed"})
_LIGHTWEIGHT_SURFACES = frozenset({"main_chat", "workbench", "digital_employee"})
_LIGHTWEIGHT_RESULTS = frozenset({"generated", "blocked", "failed", "cancelled", "unknown"})
_MAX_DURATION_MS = 86_400_000


_APP_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
_MOUNT_LOCK = threading.Lock()
_RESUME_STARTED = False


def _require_internal_secret(
    request: Request,
    secret: str | None = Header(default=None, alias=_SECRET_HEADER),
) -> None:
    expected = read_or_create_internal_secret()
    if not expected or not secret or not hmac.compare_digest(secret, expected):
        from fastapi import HTTPException

        raise HTTPException(status_code=403, detail="forbidden")
    client_host = getattr(getattr(request, "client", None), "host", "") or ""
    if client_host and client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        from fastapi import HTTPException

        raise HTTPException(status_code=403, detail="forbidden")


def _strict_loads_object(raw: bytes) -> dict[str, Any] | None:
    def _reject_dups(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in pairs:
            if k in out:
                raise ValueError("duplicate key")
            out[k] = v
        return out

    def _reject_const(_: str) -> Any:
        raise ValueError("invalid constant")

    try:
        parsed = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_reject_dups,
            parse_constant=_reject_const,
        )
    except Exception:  # noqa: BLE001
        return None
    return parsed if isinstance(parsed, dict) else None


async def _read_json_object(request: Request) -> tuple[int, dict[str, Any] | None]:
    if (request.headers.get("content-encoding") or "").strip():
        return 415, None
    raw = await request.body()
    if len(raw) > _MAX_BODY:
        return 413, None
    if not raw:
        return 200, {}
    ctype = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if ctype and ctype != "application/json":
        return 415, None
    parsed = _strict_loads_object(raw)
    if parsed is None:
        return 400, None
    return 200, parsed


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code}})


def _parse_error_response(status: int) -> JSONResponse:
    code = "PAYLOAD_TOO_LARGE" if status == 413 else ("UNSUPPORTED_MEDIA_TYPE" if status == 415 else "INVALID_REQUEST")
    return _error(status, code)


def _is_non_negative_int(value: Any, *, maximum: int = _MAX_DURATION_MS) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and 0 <= value <= maximum


def build_governance_router() -> APIRouter:
    router = APIRouter(
        prefix=AGENT_GOVERNANCE_PREFIX,
        tags=["genesis-governance"],
        dependencies=[Depends(_require_internal_secret)],
    )

    @router.get("/status")
    async def governance_status() -> dict[str, Any]:
        return await asyncio.to_thread(get_governance_service().public_status)

    @router.post("/notice/ack")
    async def governance_notice_ack(request: Request) -> JSONResponse:
        pstatus, body = await _read_json_object(request)
        if pstatus != 200 or body is None:
            return _parse_error_response(pstatus)
        if set(body.keys()) != {"notice_ref"}:
            return _error(400, "INVALID_REQUEST")
        notice_ref = body.get("notice_ref")
        if not isinstance(notice_ref, str) or not _UUID_RE.match(notice_ref):
            return _error(400, "INVALID_REQUEST")
        service = get_governance_service()

        def _work() -> tuple[bool, dict[str, Any]]:
            before = service.public_status()
            accepted = service.ack_notice(notice_ref)
            if not accepted:
                return False, before
            after = service.wait_for_state_change(str(before.get("state") or ""), 3.0, public=True)
            return True, after

        accepted, status = await asyncio.to_thread(_work)
        return JSONResponse({"accepted": accepted, **status})

    @router.post("/app-open")
    async def governance_app_open(request: Request) -> JSONResponse:
        pstatus, body = await _read_json_object(request)
        if pstatus != 200 or body is None:
            return _parse_error_response(pstatus)
        if set(body.keys()) != {"open_ref", "result"}:
            return _error(400, "INVALID_REQUEST")
        open_ref = body.get("open_ref")
        result = body.get("result")
        if not isinstance(open_ref, str) or not _UUID_RE.match(open_ref) or result not in _OPEN_RESULTS:
            return _error(400, "INVALID_REQUEST")
        outcome = await asyncio.to_thread(get_governance_service().record_app_open_result, open_ref, result)
        return JSONResponse(outcome)

    @router.post("/receipt")
    async def governance_receipt(request: Request) -> JSONResponse:
        pstatus, body = await _read_json_object(request)
        if pstatus != 200 or body is None:
            return _parse_error_response(pstatus)
        if set(body.keys()) != {"receipt_handle", "result"}:
            return _error(400, "INVALID_REQUEST")
        handle = body.get("receipt_handle")
        result = body.get("result")
        if not isinstance(handle, str) or not (8 <= len(handle) <= 256) or result not in _RECEIPT_RESULTS:
            return _error(400, "INVALID_REQUEST")
        outcome = await asyncio.to_thread(get_governance_service().record_receipt, handle, result)
        return JSONResponse(outcome)

    @router.post("/internal/session-changed")
    async def governance_session_changed(request: Request) -> JSONResponse:
        pstatus, body = await _read_json_object(request)
        if pstatus != 200 or body is None:
            return _parse_error_response(pstatus)
        if set(body.keys()) - {"action"}:
            return _error(400, "INVALID_REQUEST")
        action = str(body.get("action") or "").strip().lower()
        await asyncio.to_thread(
            get_governance_service().notify_session_changed,
            force_context_refresh=(action == "wakeup"),
        )
        return JSONResponse({"ok": True})

    @router.post("/internal/claim-model-call")
    async def governance_claim_model_call(request: Request) -> JSONResponse:
        pstatus, body = await _read_json_object(request)
        if pstatus != 200 or body is None:
            return _parse_error_response(pstatus)
        if set(body.keys()) - {"handle", "target_model", "purpose"} or not isinstance(body.get("handle"), str):
            return _error(400, "INVALID_REQUEST")
        target_model = body.get("target_model")
        purpose = body.get("purpose")
        if target_model is not None and not isinstance(target_model, str):
            return _error(400, "INVALID_REQUEST")
        if purpose is not None and not isinstance(purpose, str):
            return _error(400, "INVALID_REQUEST")
        claim = await asyncio.to_thread(
            get_governance_service().claim_model_handle,
            body["handle"],
            target_model=str(target_model or ""),
            purpose=str(purpose or ""),
        )
        if not claim:
            return JSONResponse({"allowed": False})
        return JSONResponse({"allowed": True, **claim})

    @router.post("/internal/record-task-audit")
    async def governance_internal_record_task_audit(request: Request) -> JSONResponse:
        pstatus, body = await _read_json_object(request)
        if pstatus != 200 or body is None:
            return _parse_error_response(pstatus)
        allowed_keys = {
            "surface",
            "local_key",
            "result",
            "duration_ms",
            "app_key",
            "reason_code",
            "task_ref",
            "assistant_ref",
            "assistant_kind",
            "assets",
            "assets_truncated",
            "assets_omitted_count",
        }
        if set(body.keys()) - allowed_keys:
            return _error(400, "INVALID_REQUEST")
        surface = body.get("surface")
        local_key = body.get("local_key")
        result = body.get("result", "generated")
        duration_ms = body.get("duration_ms", 0)
        app_key = body.get("app_key")
        reason_code = body.get("reason_code")
        task_ref = body.get("task_ref")
        assistant_ref = body.get("assistant_ref")
        assistant_kind = body.get("assistant_kind")
        assets = body.get("assets")
        assets_truncated = body.get("assets_truncated")
        assets_omitted_count = body.get("assets_omitted_count")
        if (
            not isinstance(surface, str)
            or surface not in _LIGHTWEIGHT_SURFACES
            or not isinstance(local_key, str)
            or not (1 <= len(local_key) <= 256)
            or not isinstance(result, str)
            or result not in _LIGHTWEIGHT_RESULTS
            or not _is_non_negative_int(duration_ms)
            or (app_key is not None and (not isinstance(app_key, str) or len(app_key) > 64))
            or (reason_code is not None and (not isinstance(reason_code, str) or len(reason_code) > 64))
            or (task_ref is not None and (not isinstance(task_ref, str) or not _UUID_RE.match(task_ref)))
            or (assistant_ref is not None and (not isinstance(assistant_ref, str) or len(assistant_ref) > 64))
            or (assistant_kind is not None and assistant_kind not in ("official", "enterprise", "hub", "local"))
            or (assets is not None and (not isinstance(assets, list) or len(assets) > 8))
            or (assets_truncated is not None and type(assets_truncated) is not bool)
            or (assets_omitted_count is not None and (type(assets_omitted_count) is not int or assets_omitted_count < 0))
        ):
            return _error(400, "INVALID_REQUEST")
        recorded = await asyncio.to_thread(
            get_governance_service().record_lightweight_task,
            surface=surface,
            local_key=local_key,
            result=result,
            duration_ms=duration_ms,
            app_key=app_key,
            reason_code=reason_code,
            task_ref=task_ref,
            assistant_ref=assistant_ref,
            assistant_kind=assistant_kind,
            assets=assets,
            assets_truncated=assets_truncated,
            assets_omitted_count=assets_omitted_count,
        )
        return JSONResponse({"ok": True, "recorded": bool(recorded)})

    @router.get("/internal/stream")
    async def governance_internal_stream() -> JSONResponse:
        stream_id = await asyncio.to_thread(get_governance_service().current_managed_stream)
        return JSONResponse({"stream_id": stream_id})

    @router.get("/internal/policy")
    async def governance_internal_policy() -> JSONResponse:
        def _work() -> dict[str, Any]:
            service = get_governance_service()
            status = service.status()
            public = service.public_status()
            policy = status.get("policy") if isinstance(status, dict) else None
            return {
                "state": status.get("state"),
                "action_required": public.get("action_required") or "",
                "login_status": (status.get("login") or {}).get("status"),
                "stream_id": (policy or {}).get("stream_id") or "",
                "revision": (policy or {}).get("revision") or 0,
                "allow_personal_pool": bool((policy or {}).get("allow_personal_pool")),
                "surfaces": (policy or {}).get("allowed_surfaces") or [],
            }

        return JSONResponse(await asyncio.to_thread(_work))

    @router.post("/internal/app-open-intent")
    async def governance_internal_app_open_intent(request: Request) -> JSONResponse:
        pstatus, body = await _read_json_object(request)
        if pstatus != 200 or body is None:
            return _parse_error_response(pstatus)
        if set(body.keys()) != {"app_key"} or not isinstance(body.get("app_key"), str):
            return _error(400, "INVALID_REQUEST")
        app_key = body["app_key"].strip().lower()
        if not _APP_KEY_RE.match(app_key):
            return _error(400, "INVALID_REQUEST")
        open_ref = await asyncio.to_thread(get_governance_service().prepare_app_open, app_key)
        return JSONResponse({"open_ref": open_ref or ""})

    @router.post("/internal/app-open")
    async def governance_internal_app_open(request: Request) -> JSONResponse:
        pstatus, body = await _read_json_object(request)
        if pstatus != 200 or body is None:
            return _parse_error_response(pstatus)
        if set(body.keys()) != {"app_key", "result"} or not isinstance(body.get("app_key"), str) or body.get("result") not in _OPEN_RESULTS:
            return _error(400, "INVALID_REQUEST")
        app_key = body["app_key"].strip().lower()
        if not _APP_KEY_RE.match(app_key):
            return _error(400, "INVALID_REQUEST")
        recorded = await asyncio.to_thread(
            get_governance_service().record_host_app_open,
            app_key,
            body["result"],
        )
        return JSONResponse({"recorded": bool(recorded)})

    return router


def ensure_governance_resumed_async() -> None:
    """Idempotently start background governance session resume in the Worker authority.

    Safe to invoke early in Worker startup (zero OpenJiuwen SDK imports) so
    platform context negotiation overlaps with heavy SDK module loading.
    """
    global _RESUME_STARTED
    from jiuwenswarm.genesis_governance.config import is_governance_active

    if not is_governance_active():
        return
    # Ensure shared loopback secret exists for Web host -> AgentServer forwarding.
    read_or_create_internal_secret()
    with _MOUNT_LOCK:
        if not _RESUME_STARTED:
            _RESUME_STARTED = True
            threading.Thread(
                target=get_governance_service().resume_if_needed,
                name="gov-startup",
                daemon=True,
            ).start()
        else:
            # Re-mount in tests or restarts still wakes the single authority idempotently.
            get_governance_service().reconcile_async()


def register_governance_http_routes(app: Any) -> None:
    """Idempotently mount governance routes on the AgentServer FastAPI app and resume managed state."""
    if not getattr(app.state, "_governance_routes_mounted", False):
        router = build_governance_router()
        app.include_router(router)
        app.state._governance_routes_mounted = True
    ensure_governance_resumed_async()


def reset_governance_mount_state() -> None:
    """Test helper to reset the one-shot startup resume flag."""
    global _RESUME_STARTED
    with _MOUNT_LOCK:
        _RESUME_STARTED = False
