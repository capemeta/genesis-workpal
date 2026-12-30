"""Web host public governance routes (/api/genesis/governance/*).

Same-origin checked, fixed methods, closed DTOs; forwards to the AgentServer
governance authority. Ordinary builds answer status locally with zero audit calls.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import ParseResult

from jiuwenswarm.genesis_governance.config import is_governance_active
from jiuwenswarm.genesis_governance.remote import forward_public

GOVERNANCE_PREFIX = "/api/genesis/governance"
_MAX_BODY_BYTES = 4096
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_ALLOWED_RESULTS_OPEN = frozenset({"host_opened", "handed_off", "denied", "failed", "unknown"})
_ALLOWED_RESULTS_RECEIPT = frozenset({"rendered", "failed"})


def _write_json(handler: Any, status: int, payload: dict[str, Any]) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    if getattr(handler, "command", "GET") != "HEAD":
        handler.wfile.write(data)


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


def _read_json(handler: Any) -> tuple[int, dict[str, Any] | None]:
    if str(handler.headers.get("Content-Encoding") or "").strip():
        return 415, None
    try:
        length = int(handler.headers.get("Content-Length", "0"))
    except ValueError:
        return 400, None
    if length < 0:
        return 400, None
    if length > _MAX_BODY_BYTES:
        return 413, None
    content_type = str(handler.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if length > 0 and content_type and content_type != "application/json":
        return 415, None
    if length == 0:
        return 200, {}
    raw = handler.rfile.read(length)
    if len(raw) > _MAX_BODY_BYTES:
        return 413, None
    parsed = _strict_loads_object(raw)
    if parsed is None:
        return 400, None
    return 200, parsed


def dispatch_genesis_governance_request(handler: Any, parsed: ParseResult) -> bool:
    path = parsed.path or ""
    if path != GOVERNANCE_PREFIX and not path.startswith(GOVERNANCE_PREFIX + "/"):
        return False
    subpath = path[len(GOVERNANCE_PREFIX):] or "/"
    method = str(getattr(handler, "command", "GET")).upper()
    from jiuwenswarm.genesis_workbench.router import _is_same_origin

    if method == "GET" and subpath == "/status":
        if not is_governance_active():
            _write_json(handler, 200, {"managed": False, "mode": "ordinary", "state": "ordinary"})
            return True
        status, data = forward_public("GET", "/status", None, timeout=2.0)
        _write_json(handler, status, data)
        return True
    if method != "POST":
        _write_json(handler, 405, {"error": {"code": "METHOD_NOT_ALLOWED"}})
        return True
    if not _is_same_origin(handler):
        _write_json(handler, 403, {"error": {"code": "FORBIDDEN_ORIGIN"}})
        return True
    if not is_governance_active():
        _write_json(handler, 404, {"error": {"code": "NOT_FOUND"}})
        return True
    parse_status, body = _read_json(handler)
    if parse_status != 200 or body is None:
        code = "PAYLOAD_TOO_LARGE" if parse_status == 413 else ("UNSUPPORTED_MEDIA_TYPE" if parse_status == 415 else "INVALID_REQUEST")
        _write_json(handler, parse_status, {"error": {"code": code}})
        return True
    if subpath == "/notice/ack":
        if set(body.keys()) != {"notice_ref"} or not isinstance(body.get("notice_ref"), str) or not _UUID_RE.match(body["notice_ref"]):
            _write_json(handler, 400, {"error": {"code": "INVALID_REQUEST"}})
            return True
        status, data = forward_public("POST", "/notice/ack", {"notice_ref": body["notice_ref"]}, timeout=6.0)
        _write_json(handler, status, data)
        return True
    if subpath == "/app-open":
        if set(body.keys()) != {"open_ref", "result"}:
            _write_json(handler, 400, {"error": {"code": "INVALID_REQUEST"}})
            return True
        open_ref = body.get("open_ref")
        result = body.get("result")
        if not isinstance(open_ref, str) or not _UUID_RE.match(open_ref) or result not in _ALLOWED_RESULTS_OPEN:
            _write_json(handler, 400, {"error": {"code": "INVALID_REQUEST"}})
            return True
        status, data = forward_public("POST", "/app-open", {"open_ref": open_ref, "result": result}, timeout=5.0)
        _write_json(handler, status, data)
        return True
    if subpath == "/receipt":
        if set(body.keys()) != {"receipt_handle", "result"}:
            _write_json(handler, 400, {"error": {"code": "INVALID_REQUEST"}})
            return True
        handle = body.get("receipt_handle")
        result = body.get("result")
        if not isinstance(handle, str) or not (8 <= len(handle) <= 256) or result not in _ALLOWED_RESULTS_RECEIPT:
            _write_json(handler, 400, {"error": {"code": "INVALID_REQUEST"}})
            return True
        status, data = forward_public(
            "POST",
            "/receipt",
            {"receipt_handle": handle, "result": result},
            timeout=5.0,
        )
        _write_json(handler, status, data)
        return True
    _write_json(handler, 404, {"error": {"code": "NOT_FOUND"}})
    return True
