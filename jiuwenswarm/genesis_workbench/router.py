"""HTTP router for /api/genesis/workbench/* integrated with app_web.py."""

from __future__ import annotations

import json
import logging
from typing import Any
from urllib.parse import ParseResult, parse_qs, unquote, urlparse

from jiuwenswarm.genesis_workbench.agents import (
    ensure_default_workbench_browser_skill,
    get_default_workbench_skill_ids,
    list_workbench_agents,
)
from jiuwenswarm.genesis_workbench.assistant import (
    append_audit_event,
    archive_workbench_download,
)
from jiuwenswarm.genesis_workbench.assistants.router import dispatch_assistant_workbench_request
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.file_parser import (
    decode_uploaded_file_bytes,
    parse_attachment_bytes,
    read_local_allowed_file,
)
from jiuwenswarm.genesis_workbench.history_store import (
    DEFAULT_SESSIONS_PAGE_SIZE,
    delete_session,
    get_session_detail,
    list_app_deliverables,
    list_app_sessions_page,
    open_session_local_file,
    patch_session_message,
    resolve_session_file,
    save_session_snapshot,
    save_session_upload,
    session_storage_for_owner,
    update_session_meta,
)
from jiuwenswarm.genesis_workbench.local_apps import (
    ALLOWED_LOCAL_APP_IDS,
    detect_local_app,
    is_loopback_client,
    open_local_app,
)
from jiuwenswarm.genesis_workbench.models import MAX_DOCK_ITEMS
from jiuwenswarm.genesis_workbench.platform_client import (
    WorkbenchPlatformClient,
    get_workbench_platform_client,
)
from jiuwenswarm.genesis_workbench.store import WorkbenchStore, get_workbench_store
from jiuwenswarm.genesis_workbench.url_inspector import inspect_url_metadata

logger = logging.getLogger(__name__)

GENESIS_WORKBENCH_PREFIX = "/api/genesis/workbench"
_MAX_JSON_BODY_BYTES = 6 * 1024 * 1024
_MAX_FILE_PARSE_BODY_BYTES = 12 * 1024 * 1024
_MAX_ASSISTANT_PACKAGE_BODY_BYTES = 28 * 1024 * 1024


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


def _read_json_body(handler: Any, *, max_bytes: int = _MAX_JSON_BODY_BYTES) -> dict[str, Any]:
    raw_len = handler.headers.get("Content-Length", "0")
    try:
        length = int(raw_len)
    except ValueError as exc:
        raise WorkbenchError(400, "INVALID_CONTENT_LENGTH", "请求长度头无效") from exc
    if length < 0 or length > max_bytes:
        raise WorkbenchError(413, "PAYLOAD_TOO_LARGE", "请求体体积超出限制")
    if length == 0:
        return {}
    raw = handler.rfile.read(length)
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise WorkbenchError(400, "INVALID_JSON", "请求体不是合法的 JSON 格式") from exc
    if not isinstance(parsed, dict):
        raise WorkbenchError(400, "INVALID_JSON", "请求体必须是 JSON 对象")
    return parsed


def _build_merged_catalog(
    store: WorkbenchStore,
    platform_client: WorkbenchPlatformClient,
    *,
    force_refresh: bool = False,
) -> dict[str, Any]:
    org_result = platform_client.get_org_apps(force_refresh=force_refresh)
    personal_apps = [app.to_dict() for app in store.list_personal_apps()]
    prefs = store.get_preferences().to_dict()
    return {
        "authenticated": org_result["authenticated"],
        "org_id": org_result["org_id"],
        "org_name": org_result["org_name"],
        "sync_source": org_result["sync_source"],
        "synced_at": org_result["synced_at"],
        "sync_error": org_result["error"],
        "max_dock_items": MAX_DOCK_ITEMS,
        "org_apps": org_result["apps"],
        "personal_apps": personal_apps,
        "preferences": prefs,
    }


def dispatch_genesis_workbench_request(
    handler: Any,
    parsed: ParseResult,
    *,
    store: WorkbenchStore | None = None,
    platform_client: WorkbenchPlatformClient | None = None,
) -> bool:
    """Dispatch /api/genesis/workbench/* HTTP requests."""
    path = parsed.path.rstrip("/") or "/"
    if path != GENESIS_WORKBENCH_PREFIX and not path.startswith(f"{GENESIS_WORKBENCH_PREFIX}/"):
        return False

    method = getattr(handler, "command", "GET").upper()
    subpath = path[len(GENESIS_WORKBENCH_PREFIX):] or "/"
    wb_store = store if store is not None else get_workbench_store()
    wb_platform = platform_client if platform_client is not None else get_workbench_platform_client()

    if method in {"POST", "PUT", "PATCH", "DELETE"} and not _is_same_origin(handler):
        _write_json(handler, 403, WorkbenchError(403, "FORBIDDEN_ORIGIN", "拒绝跨站修改请求").to_dict())
        return True

    try:
        # /api/genesis/workbench/assistants/* (P6/P7 isolated assistant assembly & distribution router)
        assistant_body_limit = (
            _MAX_ASSISTANT_PACKAGE_BODY_BYTES
            if subpath.startswith("/assistants/packages/")
            else _MAX_JSON_BODY_BYTES
        )
        if dispatch_assistant_workbench_request(
            method=method,
            subpath=subpath,
            parsed=parsed,
            read_json_body=lambda: _read_json_body(handler, max_bytes=assistant_body_limit),
            write_json=lambda status, payload: _write_json(handler, status, payload),
            wb_store=wb_store,
            wb_platform=wb_platform,
        ):
            return True

        # GET /api/genesis/workbench/local-apps/<app_id>/status
        # POST /api/genesis/workbench/local-apps/<app_id>/open
        if subpath.startswith("/local-apps/"):
            if not is_loopback_client(handler):
                _write_json(
                    handler,
                    403,
                    WorkbenchError(403, "LOOPBACK_ONLY", "仅允许本机请求访问本地应用接口").to_dict(),
                )
                return True
            parts = [unquote(part).strip().lower() for part in subpath[len("/local-apps/"):].split("/") if part]
            if len(parts) == 2:
                app_id, action = parts
                if app_id not in ALLOWED_LOCAL_APP_IDS:
                    _write_json(handler, 404, WorkbenchError(404, "UNSUPPORTED_APP", "不支持的本地应用").to_dict())
                    return True
                if method == "GET" and action == "status":
                    _write_json(handler, 200, detect_local_app(app_id))
                    return True
                if method == "POST" and action == "open":
                    result = open_local_app(app_id)
                    status = 200 if result.get("ok") else (404 if result.get("error") == "not_installed" else 500)
                    _write_json(handler, status, result)
                    return True

        # POST /api/genesis/workbench/apps/<app_key>/open-intent
        # Host validates the catalog item and issues a one-time governance open_ref.
        if subpath.startswith("/apps/") and method == "POST":
            parts = [unquote(part).strip() for part in subpath[len("/apps/"):].split("/") if part]
            if len(parts) == 2 and parts[1] == "open-intent":
                app_key = parts[0].lower()
                from jiuwenswarm.genesis_governance.config import is_governance_active

                if not is_governance_active():
                    _write_json(handler, 200, {"open_ref": None})
                    return True
                org_result = wb_platform.get_org_apps(force_refresh=False)
                known = {
                    str(item.get("app_id") or "").strip().lower()
                    for item in (org_result.get("apps") or [])
                    if isinstance(item, dict)
                }
                if app_key not in known:
                    _write_json(handler, 404, WorkbenchError(404, "APP_NOT_FOUND", "应用不在当前可用目录中").to_dict())
                    return True
                open_ref = ""
                try:
                    from jiuwenswarm.genesis_governance.remote import prepare_web_host_app_open

                    open_ref = prepare_web_host_app_open(app_key)
                except Exception:  # noqa: BLE001
                    open_ref = ""
                _write_json(handler, 200, {"open_ref": open_ref})
                return True

        # GET /api/genesis/workbench/catalog
        if method == "GET" and subpath == "/catalog":
            _write_json(handler, 200, _build_merged_catalog(wb_store, wb_platform, force_refresh=False))
            return True

        # POST /api/genesis/workbench/platform/refresh
        if method == "POST" and subpath == "/platform/refresh":
            _write_json(handler, 200, _build_merged_catalog(wb_store, wb_platform, force_refresh=True))
            return True

        # POST /api/genesis/workbench/personal-apps
        if method == "POST" and subpath == "/personal-apps":
            body = _read_json_body(handler)
            created = wb_store.create_personal_app(body)
            _write_json(
                handler,
                201,
                {
                    "app": created.to_dict(),
                    "preferences": wb_store.get_preferences().to_dict(),
                },
            )
            return True

        # PUT / DELETE /api/genesis/workbench/personal-apps/<app_id>
        if subpath.startswith("/personal-apps/"):
            app_id = unquote(subpath[len("/personal-apps/"):]).strip()
            if not app_id or "/" in app_id:
                raise WorkbenchError(400, "INVALID_APP_ID", "应用 ID 格式无效")
            if method == "PUT":
                body = _read_json_body(handler)
                updated = wb_store.update_personal_app(app_id, body)
                _write_json(handler, 200, {"app": updated.to_dict()})
                return True
            if method == "DELETE":
                wb_store.delete_personal_app(app_id)
                _write_json(
                    handler,
                    200,
                    {
                        "deleted": True,
                        "app_id": app_id,
                        "preferences": wb_store.get_preferences().to_dict(),
                    },
                )
                return True

        # PUT /api/genesis/workbench/preferences
        if method == "PUT" and subpath == "/preferences":
            body = _read_json_body(handler)
            prefs = wb_store.update_preferences(body)
            _write_json(handler, 200, {"preferences": prefs.to_dict()})
            return True

        # POST /api/genesis/workbench/inspect-url
        if method == "POST" and subpath == "/inspect-url":
            body = _read_json_body(handler)
            result = inspect_url_metadata(str(body.get("url") or ""))
            _write_json(handler, 200, result)
            return True

        # POST /api/genesis/workbench/icons/upload
        if method == "POST" and subpath == "/icons/upload":
            body = _read_json_body(handler)
            saved = wb_store.save_uploaded_icon(
                str(body.get("data_base64") or ""),
                str(body.get("mime_type") or ""),
            )
            _write_json(handler, 201, saved)
            return True

        # GET /api/genesis/workbench/icons/<filename>
        if method in {"GET", "HEAD"} and subpath.startswith("/icons/"):
            filename = unquote(subpath[len("/icons/"):]).strip()
            file_path, mime = wb_store.resolve_icon_file(filename)
            raw = file_path.read_bytes()
            handler.send_response(200)
            handler.send_header("Content-Type", mime)
            handler.send_header("X-Content-Type-Options", "nosniff")
            handler.send_header("Content-Security-Policy", "sandbox")
            handler.send_header("Cache-Control", "public, max-age=31536000, immutable")
            handler.send_header("Content-Length", str(len(raw)))
            handler.end_headers()
            if method != "HEAD":
                handler.wfile.write(raw)
            return True

        # POST /api/genesis/workbench/import-bookmarks
        if method == "POST" and subpath == "/import-bookmarks":
            body = _read_json_body(handler)
            result = wb_store.import_bookmarks_html(
                str(body.get("html") or ""),
                default_group=str(body.get("group") or "导入书签"),
            )
            _write_json(handler, 200, result)
            return True

        # POST /api/genesis/workbench/sso/bootstrap
        if method == "POST" and subpath == "/sso/bootstrap":
            body = _read_json_body(handler)
            raw_app_id = body.get("app_id")
            raw_fallback = body.get("fallback_url")
            raw_surface = body.get("surface")
            result = wb_platform.request_sso_bootstrap(
                app_id=str(raw_app_id).strip() if isinstance(raw_app_id, str) and raw_app_id.strip() else None,
                fallback_url=str(raw_fallback).strip() if isinstance(raw_fallback, str) else "",
                surface=str(raw_surface).strip() if isinstance(raw_surface, str) and raw_surface.strip() else "workpal_embedded",
            )
            _write_json(handler, 200, result)
            return True

        # GET /api/genesis/workbench/agents
        if method == "GET" and subpath == "/agents":
            ensure_default_workbench_browser_skill()
            agents = [agent.to_public_dict() for agent in list_workbench_agents()]
            _write_json(
                handler,
                200,
                {
                    "agents": agents,
                    "default_expert_skill_ids": get_default_workbench_skill_ids(),
                },
            )
            return True

        # POST /api/genesis/workbench/assistant/parse-file
        if method == "POST" and subpath == "/assistant/parse-file":
            body = _read_json_body(handler, max_bytes=_MAX_FILE_PARSE_BODY_BYTES)
            local_path = str(body.get("local_path") or "").strip()
            if local_path:
                resolved, raw_bytes, source = read_local_allowed_file(
                    local_path,
                    source=str(body.get("source") or "download").strip(),
                )
                filename = resolved.name
                local_path = str(resolved)
            else:
                source = "upload"
                filename, raw_bytes = decode_uploaded_file_bytes(
                    filename=str(body.get("filename") or ""), content_base64=str(body.get("content_base64") or ""),
                )
            attachment = parse_attachment_bytes(
                filename, raw_bytes, source=source, defer_image_ocr=body.get("defer_image_ocr") is True,
            )
            wb_session_id = str(body.get("wb_session_id") or "").strip()
            app_id = str(body.get("app_id") or "").strip()
            if attachment.get("image_ocr_pending") and not (wb_session_id and app_id):
                raise WorkbenchError(400, "INVALID_SESSION", "图片附件需要绑定工作台会话")
            if wb_session_id and app_id and (not local_path or attachment.get("image_ocr_pending")):
                stored = save_session_upload(
                    wb_session_id=wb_session_id, app_id=app_id, attachment_id=attachment["attachment_id"],
                    filename=filename, raw_bytes=raw_bytes,
                    session_instance_id=body.get("session_instance_id"),
                )
                attachment["local_path"] = stored["local_path"]
                attachment["download_url"] = stored["download_url"]
            elif local_path:
                attachment["local_path"] = local_path
            _write_json(handler, 200, {"attachment": attachment})
            return True

        if subpath == "/storage" and method in {"GET", "POST"}:
            from .storage_manager import manage

            _write_json(handler, 200, manage(_read_json_body(handler) if method == "POST" else None))
            return True

        # GET /api/genesis/workbench/sessions?app_id=<app_id>&limit=20&offset=0&q=&binding_source=&has_files=
        if method == "GET" and subpath == "/sessions":
            qs = parse_qs(parsed.query or "")
            app_id = str((qs.get("app_id") or [""])[0] or "").strip()
            raw_limit = str((qs.get("limit") or [str(DEFAULT_SESSIONS_PAGE_SIZE)])[0] or "").strip()
            raw_offset = str((qs.get("offset") or ["0"])[0] or "").strip()
            query_text = str((qs.get("q") or [""])[0] or "")
            binding_source = str((qs.get("binding_source") or [""])[0] or "").strip() or None
            raw_has_files = str((qs.get("has_files") or [""])[0] or "").strip().lower()
            has_files = raw_has_files in {"1", "true", "yes"}
            try:
                limit = int(raw_limit)
            except ValueError:
                limit = DEFAULT_SESSIONS_PAGE_SIZE
            try:
                offset = int(raw_offset)
            except ValueError:
                offset = 0
            page = list_app_sessions_page(
                app_id,
                limit=limit,
                offset=offset,
                query=query_text,
                binding_source=binding_source,
                has_files=has_files,
            )
            _write_json(handler, 200, page)
            return True

        # GET /api/genesis/workbench/sessions/deliverables?app_id=<app_id>&limit=50&offset=0&q=&binding_source=
        if method == "GET" and subpath == "/sessions/deliverables":
            qs = parse_qs(parsed.query or "")
            app_id = str((qs.get("app_id") or [""])[0] or "").strip()
            raw_limit = str((qs.get("limit") or ["50"])[0] or "").strip()
            raw_offset = str((qs.get("offset") or ["0"])[0] or "").strip()
            query_text = str((qs.get("q") or [""])[0] or "")
            binding_source = str((qs.get("binding_source") or [""])[0] or "").strip() or None
            try:
                limit = int(raw_limit)
            except ValueError:
                limit = 50
            try:
                offset = int(raw_offset)
            except ValueError:
                offset = 0
            result = list_app_deliverables(
                app_id,
                limit=limit,
                offset=offset,
                query=query_text,
                binding_source=binding_source,
            )
            _write_json(handler, 200, result)
            return True

        # /api/genesis/workbench/sessions/<wb_session_id>[/files/<category>/<filename>]
        if subpath.startswith("/sessions/"):
            rest = subpath[len("/sessions/"):]
            parts = [unquote(part) for part in rest.split("/") if part]
            if len(parts) == 2 and parts[1] == "storage" and method in {"GET", "POST"}:
                body = _read_json_body(handler) if method == "POST" else {}
                if method == "POST" and (body.get("action") != "cleanup_expired" or set(body) - {"action", "preview"}):
                    raise WorkbenchError(400, "INVALID_STORAGE_ACTION", "请明确选择清理过期暂存")
                _write_json(handler, 200, session_storage_for_owner(
                    parts[0], cleanup=method == "POST", preview=body.get("preview"),
                ))
                return True
            if len(parts) == 2 and parts[1] == "open-file" and method == "POST":
                if not is_loopback_client(handler):
                    raise WorkbenchError(403, "LOOPBACK_REQUIRED", "仅支持在本机打开本地文件")
                body = _read_json_body(handler)
                result = open_session_local_file(parts[0], str(body.get("file_path") or ""))
                _write_json(handler, 200, result)
                return True
            if len(parts) == 4 and parts[1] == "files" and method in {"GET", "HEAD"}:
                session_id, _files_kw, category, filename = parts
                qs = parse_qs(parsed.query or "")
                inline_mode = str((qs.get("inline") or [""])[0] or "").strip().lower() in {"1", "true", "yes"}
                file_path, mime = resolve_session_file(session_id, category, filename)
                raw = file_path.read_bytes()
                handler.send_response(200)
                handler.send_header("Content-Type", mime)
                handler.send_header("X-Content-Type-Options", "nosniff")
                if inline_mode:
                    if mime in {"text/html", "application/xhtml+xml", "image/svg+xml"}:
                        handler.send_header(
                            "Content-Security-Policy",
                            "sandbox allow-scripts allow-forms allow-popups allow-modals allow-downloads",
                        )
                else:
                    handler.send_header("Content-Security-Policy", "sandbox")
                handler.send_header("Cache-Control", "private, max-age=3600")
                handler.send_header("Content-Length", str(len(raw)))
                handler.end_headers()
                if method != "HEAD":
                    handler.wfile.write(raw)
                return True
            if len(parts) == 3 and parts[1] == "messages" and parts[2] == "patch" and method == "POST":
                session_id = parts[0].strip()
                body = _read_json_body(handler, max_bytes=_MAX_FILE_PARSE_BODY_BYTES)
                raw_ops = body.get("operations")
                if isinstance(raw_ops, list):
                    operations = raw_ops
                elif body.get("op") in {"msg", "patch"}:
                    operations = [body]
                else:
                    raise WorkbenchError(400, "INVALID_MESSAGE_PATCH", "请提供有效的增量消息操作")
                patched = patch_session_message(
                    wb_session_id=session_id,
                    app_id=str(body.get("app_id") or ""),
                    app_name=str(body.get("app_name") or ""),
                    operations=operations,
                    agent_id=str(body.get("agent_id") or ""),
                    agent_name=str(body.get("agent_name") or ""),
                    title=str(body.get("title") or ""),
                    referenced_apps=body.get("referenced_apps") if isinstance(body.get("referenced_apps"), list) else None,
                    session_instance_id=body.get("session_instance_id"),
                )
                _write_json(handler, 200, patched)
                return True
            if len(parts) == 1:
                session_id = parts[0].strip()
                if method == "GET":
                    qs = parse_qs(parsed.query or "")
                    raw_limit = str((qs.get("limit") or [""])[0] or "").strip()
                    raw_before_seq = str((qs.get("before_seq") or [""])[0] or "").strip()
                    limit_val: int | None = None
                    before_seq_val: int | None = None
                    if raw_limit:
                        try:
                            limit_val = int(raw_limit)
                        except ValueError:
                            raise WorkbenchError(400, "INVALID_PAGINATION", "limit 参数必须为整数")
                    if raw_before_seq:
                        try:
                            before_seq_val = int(raw_before_seq)
                        except ValueError:
                            raise WorkbenchError(400, "INVALID_PAGINATION", "before_seq 参数必须为整数")
                    detail = get_session_detail(
                        session_id,
                        limit=limit_val,
                        before_seq=before_seq_val,
                    )
                    _write_json(handler, 200, detail)
                    return True
                if method == "PUT":
                    body = _read_json_body(handler, max_bytes=_MAX_FILE_PARSE_BODY_BYTES)
                    saved = save_session_snapshot(
                        wb_session_id=session_id,
                        app_id=str(body.get("app_id") or ""),
                        app_name=str(body.get("app_name") or ""),
                        messages=body.get("messages") if isinstance(body.get("messages"), list) else [],
                        agent_id=str(body.get("agent_id") or "default-general"),
                        agent_name=str(body.get("agent_name") or ""),
                        title=str(body.get("title") or ""),
                        referenced_apps=body.get("referenced_apps") if isinstance(body.get("referenced_apps"), list) else None,
                        session_instance_id=body.get("session_instance_id"),
                    )
                    _write_json(handler, 200, saved)
                    return True
                if method == "PATCH":
                    body = _read_json_body(handler)
                    if set(body) - {"title", "pinned"}:
                        raise WorkbenchError(400, "INVALID_SESSION_UPDATE", "仅支持修改标题或置顶状态")
                    updated = update_session_meta(
                        session_id,
                        title=body.get("title") if "title" in body else None,
                        pinned=body.get("pinned") if "pinned" in body else None,
                    )
                    _write_json(handler, 200, {"session": updated})
                    return True
                if method == "DELETE":
                    deleted = delete_session(session_id)
                    _write_json(handler, 200, deleted)
                    return True

        # POST /api/genesis/workbench/assistant/audit-log
        if method == "POST" and subpath == "/assistant/audit-log":
            body = _read_json_body(handler)
            action = str(body.get("action") or "").strip()
            if action not in {
                "apply_fill_plan",
                "undo_last_fill",
                "mode_switch",
                "clear_highlights",
                "execute_action",
                "human_approval",
            }:
                raise WorkbenchError(400, "INVALID_AUDIT_ACTION", "审计动作类型无效")
            record = append_audit_event(
                action,
                app_id=str(body.get("app_id") or ""),
                agent_id=str(body.get("agent_id") or ""),
                mode=str(body.get("mode") or "read_only"),
                page_url=str(body.get("page_url") or ""),
                detail=body.get("detail") if isinstance(body.get("detail"), dict) else {},
                base_dir=wb_store.root_dir,
            )
            _write_json(handler, 201, {"recorded": True, "event": record})
            return True

        # POST /api/genesis/workbench/downloads/archive-to-library
        if method == "POST" and subpath == "/downloads/archive-to-library":
            body = _read_json_body(handler)
            item = archive_workbench_download(
                source_path=str(body.get("source_path") or ""),
                target_dir=str(body.get("target_dir") or "工作台下载"),
                app_name=str(body.get("app_name") or ""),
                audit_base_dir=wb_store.root_dir,
            )
            _write_json(handler, 201, {"item": item})
            return True

        _write_json(handler, 404, WorkbenchError(404, "NOT_FOUND", "未找到对应的工作台接口").to_dict())
        return True
    except WorkbenchError as exc:
        _write_json(handler, exc.status, exc.to_dict())
        return True
    except Exception:
        logger.exception("Unhandled error in genesis_workbench router")
        _write_json(handler, 500, WorkbenchError(500, "INTERNAL_ERROR", "工作台服务内部错误").to_dict())
        return True
