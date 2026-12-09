"""HTTP router for /api/genesis/channels/* integrated with app_web.py."""

from __future__ import annotations

import json
import logging
from typing import Any
from urllib.parse import ParseResult, parse_qs, unquote, urlparse

from jiuwenswarm.genesis_channels.service import (
    ChannelSessionError,
    bind_channel_session_project,
    get_channel_session_status,
    list_channel_sessions,
)

logger = logging.getLogger(__name__)

GENESIS_CHANNELS_PREFIX = "/api/genesis/channels"
_MAX_JSON_BODY_BYTES = 1 * 1024 * 1024


def _is_same_origin(handler: Any) -> bool:
    """Reject cross-site mutating requests while permitting local Vite dev proxy."""
    fetch_site = (handler.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if fetch_site and fetch_site not in {"same-origin", "same-site", "none"}:
        return False
    origin = (handler.headers.get("Origin") or "").strip()
    host = (handler.headers.get("Host") or "").strip().lower()
    if origin and host:
        parsed_origin = urlparse(origin)
        origin_host = (parsed_origin.netloc or "").strip().lower()
        if origin_host and origin_host != host:
            local_hosts = {"localhost", "127.0.0.1", "[::1]"}
            origin_hostname = (parsed_origin.hostname or "").lower()
            req_hostname = host.split(":", 1)[0].lower()
            if not (origin_hostname in local_hosts and req_hostname in local_hosts):
                return False
    return True


def _write_json(handler: Any, status: int, payload: dict[str, Any]) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    if getattr(handler, "command", "GET") != "HEAD":
        handler.wfile.write(data)


def _read_json_body(handler: Any) -> dict[str, Any]:
    raw_len = handler.headers.get("Content-Length", "0")
    try:
        length = int(raw_len)
    except ValueError as exc:
        raise ChannelSessionError(400, "INVALID_CONTENT_LENGTH", "请求长度头无效") from exc
    if length < 0 or length > _MAX_JSON_BODY_BYTES:
        raise ChannelSessionError(413, "PAYLOAD_TOO_LARGE", "请求体超出限制")
    if length == 0:
        return {}
    raw = handler.rfile.read(length)
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ChannelSessionError(400, "INVALID_JSON", "请求体不是合法的 JSON 格式") from exc
    if not isinstance(parsed, dict):
        raise ChannelSessionError(400, "INVALID_JSON", "请求体必须是 JSON 对象")
    return parsed


def _parse_int(query: dict[str, list[str]], key: str, default: int) -> int:
    values = query.get(key)
    if not values:
        return default
    raw = str(values[0] or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ChannelSessionError(400, "BAD_REQUEST", f"参数 {key} 必须是整数") from exc


def _parse_bool(query: dict[str, list[str]], key: str, default: bool = False) -> bool:
    values = query.get(key)
    if not values:
        return default
    raw = str(values[0] or "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return default


def dispatch_genesis_channels_request(handler: Any, parsed: ParseResult) -> bool:
    """Dispatch /api/genesis/channels/* routes. Returns True if handled."""
    path = parsed.path
    if not path.startswith(GENESIS_CHANNELS_PREFIX):
        return False

    method = str(getattr(handler, "command", "GET")).upper()
    if method in {"POST", "PUT", "PATCH", "DELETE"} and not _is_same_origin(handler):
        _write_json(handler, 403, {"code": "FORBIDDEN_ORIGIN", "error": "拒绝跨站请求"})
        return True

    subpath = path[len(GENESIS_CHANNELS_PREFIX):].rstrip("/")
    query = parse_qs(parsed.query, keep_blank_values=True)

    try:
        if subpath == "/sessions" and method in {"GET", "HEAD"}:
            channel = (query.get("channel") or [""])[0].strip() or None
            project_id = (query.get("project_id") or [""])[0].strip() or None
            include_pinned = _parse_bool(query, "include_pinned", False)
            limit = _parse_int(query, "limit", 50)
            offset = _parse_int(query, "offset", 0)
            payload = list_channel_sessions(
                channel=channel,
                project_id=project_id,
                include_pinned=include_pinned,
                limit=limit,
                offset=offset,
            )
            _write_json(handler, 200, payload)
            return True

        if subpath.startswith("/sessions/") and subpath.endswith("/project") and method in {"POST", "PUT", "PATCH"}:
            raw_sid = subpath[len("/sessions/"):-len("/project")]
            session_id = unquote(raw_sid).strip()
            body = _read_json_body(handler)
            project_id = body.get("project_id")
            if project_id is not None and not isinstance(project_id, str):
                raise ChannelSessionError(400, "BAD_REQUEST", "project_id 必须是字符串")
            payload = bind_channel_session_project(
                session_id=session_id,
                project_id=project_id,
            )
            _write_json(handler, 200, payload)
            return True

        if subpath.startswith("/sessions/") and method in {"GET", "HEAD"}:
            raw_sid = subpath[len("/sessions/"):]
            if "/" not in raw_sid:
                session_id = unquote(raw_sid).strip()
                payload = get_channel_session_status(session_id=session_id)
                _write_json(handler, 200, payload)
                return True

        _write_json(handler, 404, {"code": "NOT_FOUND", "error": "not_found"})
        return True
    except ChannelSessionError as exc:
        _write_json(handler, exc.status, {"code": exc.code, "error": exc.message})
        return True
    except Exception as exc:  # noqa: BLE001
        logger.exception("[genesis_channels] unhandled error on %s %s", method, path)
        _write_json(handler, 500, {"code": "INTERNAL_ERROR", "error": str(exc)})
        return True
