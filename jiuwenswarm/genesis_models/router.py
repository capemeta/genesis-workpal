"""HTTP router for /api/genesis/models/* and /api/genesis/model-proxy/v1/*."""

from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib.parse import ParseResult, parse_qs, urlencode

from jiuwenswarm.genesis_models.catalog import (
    GenesisModelCatalogService,
    get_genesis_model_catalog_service,
)
from jiuwenswarm.genesis_models.proxy import GenesisModelProxy

logger = logging.getLogger(__name__)

MODELS_PREFIX = "/api/genesis/models"
PROXY_PREFIX = "/api/genesis/model-proxy"
_MAX_CHAT_BODY_BYTES = 24 * 1024 * 1024
_MAX_MEDIA_BODY_BYTES = 24 * 1024 * 1024
_UUID_RE = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_VIDEO_TASK_RE = re.compile(rf"^/v1/videos/({_UUID_RE})$")
_VIDEO_CONTENT_RE = re.compile(rf"^/v1/videos/({_UUID_RE})/content$")
_MEDIA_TASK_RE = re.compile(rf"^/v1/media/tasks/({_UUID_RE})$")
_MEDIA_ASSET_RE = re.compile(rf"^/v1/media/tasks/({_UUID_RE})/assets/(\d+)$")


def _write_json(handler: Any, status: int, payload: dict[str, Any]) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    if getattr(handler, "command", "GET") != "HEAD":
        handler.wfile.write(data)


def _read_body(handler: Any, max_bytes: int) -> bytes:
    raw_len = handler.headers.get("Content-Length", "0")
    try:
        length = int(raw_len)
    except ValueError:
        return b""
    if length <= 0:
        return b""
    if length > max_bytes:
        raise ValueError("payload_too_large")
    return handler.rfile.read(length)


def _sanitize_index_query(query: str) -> str:
    if not query:
        return ""
    parsed_qs = parse_qs(query, keep_blank_values=False)
    raw_idx = parsed_qs.get("index", ["0"])[0]
    if not raw_idx.isdigit():
        raise ValueError("invalid_index")
    return urlencode({"index": raw_idx})


def dispatch_genesis_models_request(
    handler: Any,
    parsed: ParseResult,
    *,
    catalog_service: GenesisModelCatalogService | None = None,
    proxy: GenesisModelProxy | None = None,
) -> bool:
    """Dispatch /api/genesis/models/* and /api/genesis/model-proxy/* requests."""
    path = parsed.path.rstrip("/") or "/"
    method = getattr(handler, "command", "GET").upper()

    if path == MODELS_PREFIX or path.startswith(f"{MODELS_PREFIX}/"):
        svc = catalog_service if catalog_service is not None else get_genesis_model_catalog_service()
        subpath = path[len(MODELS_PREFIX):] or "/"
        if method == "GET" and subpath == "/catalog":
            _write_json(handler, 200, svc.get_catalog(force_refresh=False))
            return True
        if method == "POST" and subpath == "/sync":
            _write_json(handler, 200, svc.get_catalog(force_refresh=True))
            return True
        if method == "GET" and subpath == "/quota":
            catalog = svc.get_catalog(force_refresh=False)
            _write_json(
                handler,
                200,
                {
                    "authenticated": catalog.get("authenticated", False),
                    "quota": catalog.get("quota"),
                    "error": catalog.get("error"),
                },
            )
            return True
        _write_json(handler, 404, {"error": {"code": "NOT_FOUND", "message": "未找到对应的企业模型接口"}})
        return True

    if path == PROXY_PREFIX or path.startswith(f"{PROXY_PREFIX}/"):
        px = proxy if proxy is not None else GenesisModelProxy()
        subpath = path[len(PROXY_PREFIX):] or "/"
        if method == "GET" and subpath == "/v1/models":
            px.handle_models_list(handler)
            return True
        if method == "POST" and subpath == "/v1/chat/completions":
            try:
                body = _read_body(handler, _MAX_CHAT_BODY_BYTES)
            except ValueError:
                _write_json(
                    handler,
                    413,
                    {"error": {"message": "请求体超过大小限制", "type": "invalid_request_error", "code": "payload_too_large"}},
                )
                return True
            px.handle_chat_completions(handler, body)
            return True
        if method == "POST" and subpath == "/v1/images/generations":
            try:
                body = _read_body(handler, _MAX_MEDIA_BODY_BYTES)
            except ValueError:
                _write_json(
                    handler,
                    413,
                    {"error": {"message": "图像生成请求体超过大小限制", "type": "invalid_request_error", "code": "payload_too_large"}},
                )
                return True
            px.handle_media_post(
                handler,
                body,
                upstream_subpath="/images/generations",
                purpose="image_gen",
                timeout=180.0,
            )
            return True
        if method == "POST" and subpath == "/v1/videos":
            try:
                body = _read_body(handler, _MAX_MEDIA_BODY_BYTES)
            except ValueError:
                _write_json(
                    handler,
                    413,
                    {"error": {"message": "视频生成请求体超过大小限制", "type": "invalid_request_error", "code": "payload_too_large"}},
                )
                return True
            px.handle_media_post(
                handler,
                body,
                upstream_subpath="/videos",
                purpose="video_gen",
                timeout=60.0,
            )
            return True
        if method == "GET":
            match = _VIDEO_TASK_RE.match(subpath)
            if match:
                px.handle_media_get(handler, upstream_subpath=f"/videos/{match.group(1)}", stream_binary=False)
                return True
            match = _VIDEO_CONTENT_RE.match(subpath)
            if match:
                try:
                    safe_query = _sanitize_index_query(parsed.query)
                except ValueError:
                    _write_json(
                        handler,
                        400,
                        {"error": {"message": "产物索引参数无效", "type": "invalid_request_error", "code": "invalid_request"}},
                    )
                    return True
                px.handle_media_get(
                    handler,
                    upstream_subpath=f"/videos/{match.group(1)}/content",
                    query=safe_query,
                    stream_binary=True,
                )
                return True
            match = _MEDIA_TASK_RE.match(subpath)
            if match:
                px.handle_media_get(handler, upstream_subpath=f"/media/tasks/{match.group(1)}", stream_binary=False)
                return True
            match = _MEDIA_ASSET_RE.match(subpath)
            if match:
                px.handle_media_get(
                    handler,
                    upstream_subpath=f"/media/tasks/{match.group(1)}/assets/{match.group(2)}",
                    stream_binary=True,
                )
                return True
        _write_json(handler, 404, {"error": {"message": "Not found", "type": "invalid_request_error", "code": "not_found"}})
        return True

    return False
