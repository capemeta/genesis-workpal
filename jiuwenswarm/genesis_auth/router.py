"""HTTP router for /api/genesis/auth/* endpoints."""

from __future__ import annotations

import html
import json
import logging
from typing import Any
from urllib.parse import ParseResult, parse_qs, urlparse

from jiuwenswarm.common.brand import PRODUCT_NAME_ZH
from jiuwenswarm.genesis_auth.errors import GenesisAuthError
from jiuwenswarm.genesis_auth.oidc import GenesisAuthService, get_genesis_auth_service

logger = logging.getLogger(__name__)

AUTH_PREFIX = "/api/genesis/auth"
_MAX_BODY_BYTES = 16 * 1024


def _read_json_body(handler: Any) -> dict[str, Any]:
    raw_len = handler.headers.get("Content-Length", "0")
    try:
        length = int(raw_len)
    except ValueError as exc:
        raise GenesisAuthError(
            code="INVALID_REQUEST",
            message="请求格式无效",
            hint="请检查请求头与内容格式后重试。",
            http_status=400,
        ) from exc
    if length <= 0:
        return {}
    if length > _MAX_BODY_BYTES:
        raise GenesisAuthError(
            code="INVALID_REQUEST",
            message="请求体过大",
            http_status=413,
        )
    raw = handler.rfile.read(length)
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise GenesisAuthError(
            code="INVALID_REQUEST",
            message="请求体不是有效的 JSON",
            http_status=400,
        ) from exc
    if not isinstance(parsed, dict):
        raise GenesisAuthError(
            code="INVALID_REQUEST",
            message="请求体必须为 JSON 对象",
            http_status=400,
        )
    return parsed


def _write_json(handler: Any, status: int, payload: dict[str, Any]) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    if getattr(handler, "command", "GET") != "HEAD":
        handler.wfile.write(data)


def _write_html(handler: Any, status: int, body_html: str) -> None:
    data = body_html.encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    if getattr(handler, "command", "GET") != "HEAD":
        handler.wfile.write(data)


def _is_same_origin(handler: Any) -> bool:
    """Reject cross-site mutating requests while permitting local loopback dev proxies."""
    fetch_site = (handler.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if fetch_site and fetch_site not in {"same-origin", "same-site", "none"}:
        return False
    origin = (handler.headers.get("Origin") or "").strip()
    host = (handler.headers.get("Host") or "").strip().lower()
    forwarded_host = (handler.headers.get("X-Forwarded-Host") or "").split(",")[0].strip().lower()
    if origin and host:
        parsed_origin = urlparse(origin)
        origin_host = (parsed_origin.netloc or "").strip().lower()
        local_hosts = {"localhost", "127.0.0.1", "[::1]"}
        req_hostname = host.split(":", 1)[0].lower()
        accepted_hosts = {host}
        if req_hostname in local_hosts and forwarded_host:
            accepted_hosts.add(forwarded_host)
        if origin_host and origin_host not in accepted_hosts:
            origin_hostname = (parsed_origin.hostname or "").lower()
            if not (origin_hostname in local_hosts and req_hostname in local_hosts):
                return False
    return True


def _infer_request_origin(handler: Any) -> str:
    """Resolve the browser-facing origin from forwarded or Host headers."""
    origin = (handler.headers.get("X-Genesis-Origin") or handler.headers.get("Origin") or "").strip()
    if origin.startswith(("http://", "https://")):
        return origin.rstrip("/")
    proto = (handler.headers.get("X-Forwarded-Proto") or "http").split(",")[0].strip()
    host = (handler.headers.get("X-Forwarded-Host") or handler.headers.get("Host") or "").split(",")[0].strip()
    if host:
        return f"{proto}://{host}"
    return ""


def _render_callback_html(
    *,
    success: bool,
    title: str,
    message: str,
    hint: str = "",
    detail: str = "",
    user_name: str = "",
) -> str:
    """Render a polished Genesis-themed HTML callback page."""
    safe_title = html.escape(title)
    safe_msg = html.escape(message)
    safe_hint = html.escape(hint)
    safe_detail = html.escape(detail)
    safe_user = html.escape(user_name)
    accent = "#2563EB" if success else "#DC2626"
    badge_bg = "#EFF6FF" if success else "#FEF2F2"
    badge_border = "#BFDBFE" if success else "#FECACA"
    icon_svg = (
        '<svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="#2563EB" stroke-width="2.2" '
        'stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></svg>'
        if success
        else '<svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="#DC2626" stroke-width="2.2" '
        'stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/>'
        '<line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>'
    )
    post_payload = json.dumps(
        {
            "type": "genesis-auth-callback",
            "success": success,
            "message": message,
        },
        ensure_ascii=False,
    )
    auto_close_script = (
        "setTimeout(function(){ try { window.close(); } catch (e) {} }, 1200);"
        if success
        else ""
    )
    user_block = f'<div class="user-pill">{safe_user}</div>' if safe_user else ""
    hint_block = f'<p class="hint">{safe_hint}</p>' if safe_hint else ""
    detail_block = (
        f'<details class="detail"><summary>诊断详情</summary><code>{safe_detail}</code></details>'
        if safe_detail
        else ""
    )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{safe_title} · {PRODUCT_NAME_ZH}</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 24px;
      background: linear-gradient(180deg, #F4F7FC 0%, #FFFFFF 100%);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
      color: #0F172A;
    }}
    .card {{
      width: 100%;
      max-width: 440px;
      background: #FFFFFF;
      border: 1px solid #E6ECF5;
      border-radius: 16px;
      padding: 32px 28px;
      box-shadow: 0 12px 32px rgba(15, 23, 42, 0.08);
      text-align: center;
    }}
    .badge {{
      width: 56px;
      height: 56px;
      margin: 0 auto 18px;
      border-radius: 16px;
      display: flex;
      align-items: center;
      justify-content: center;
      background: {badge_bg};
      border: 1px solid {badge_border};
    }}
    h1 {{
      margin: 0 0 10px;
      font-size: 20px;
      font-weight: 600;
      color: #0F172A;
    }}
    .msg {{
      margin: 0 0 12px;
      font-size: 14px;
      line-height: 1.6;
      color: #334155;
    }}
    .user-pill {{
      display: inline-block;
      margin: 4px 0 12px;
      padding: 4px 12px;
      border-radius: 999px;
      background: #EFF6FF;
      color: #1D4ED8;
      font-size: 13px;
      font-weight: 500;
    }}
    .hint {{
      margin: 0 0 18px;
      font-size: 13px;
      line-height: 1.6;
      color: #64748B;
      background: #F8FAFC;
      border: 1px solid #E2E8F0;
      border-radius: 10px;
      padding: 10px 12px;
      text-align: left;
      word-break: break-word;
    }}
    .detail {{
      margin: 0 0 18px;
      text-align: left;
      font-size: 12px;
      color: #64748B;
    }}
    .detail code {{
      display: block;
      margin-top: 6px;
      padding: 8px 10px;
      background: #F1F5F9;
      border-radius: 8px;
      word-break: break-all;
      color: #475569;
    }}
    .btn {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      height: 38px;
      padding: 0 20px;
      border-radius: 10px;
      border: none;
      background: {accent};
      color: #FFFFFF;
      font-size: 14px;
      font-weight: 500;
      cursor: pointer;
    }}
    .btn:hover {{ opacity: 0.92; }}
    .foot {{
      margin-top: 16px;
      font-size: 12px;
      color: #94A3B8;
    }}
  </style>
</head>
<body>
  <main class="card">
    <div class="badge">{icon_svg}</div>
    <h1>{safe_title}</h1>
    {user_block}
    <p class="msg">{safe_msg}</p>
    {hint_block}
    {detail_block}
    <button class="btn" type="button" onclick="window.close()">返回{PRODUCT_NAME_ZH}</button>
    <p class="foot">如果此页面未自动关闭，请直接关闭标签页并切回{PRODUCT_NAME_ZH}。</p>
  </main>
  <script>
    (function() {{
      try {{
        if (window.opener && !window.opener.closed) {{
          window.opener.postMessage({post_payload}, "*");
        }}
      }} catch (e) {{}}
      {auto_close_script}
    }})();
  </script>
</body>
</html>"""


def dispatch_genesis_auth_request(
    handler: Any,
    parsed: ParseResult,
    service: GenesisAuthService | None = None,
) -> bool:
    """Dispatch /api/genesis/auth/* HTTP requests.

    Returns:
        True if the request path matched and was handled, False otherwise.
    """
    path = parsed.path.rstrip("/") or "/"
    if path != AUTH_PREFIX and not path.startswith(f"{AUTH_PREFIX}/"):
        return False

    svc = service if service is not None else get_genesis_auth_service()
    method = getattr(handler, "command", "GET").upper()
    subpath = path[len(AUTH_PREFIX):] or "/"
    origin = _infer_request_origin(handler)

    try:
        if method == "GET" and subpath == "/status":
            _write_json(handler, 200, svc.get_status(request_origin=origin))
            return True

        if method == "GET" and subpath == "/config":
            cfg = svc.get_config()
            _write_json(
                handler,
                200,
                {"config": cfg.to_public_dict(svc.resolve_redirect_uri(origin))},
            )
            return True

        if method in {"PUT", "POST"} and subpath == "/config":
            body = _read_json_body(handler)
            updated = svc.update_config(body)
            _write_json(
                handler,
                200,
                {
                    "ok": True,
                    "config": updated.to_public_dict(svc.resolve_redirect_uri(origin)),
                },
            )
            return True

        if method == "POST" and subpath == "/probe":
            body = _read_json_body(handler)
            result = svc.probe_connectivity(body if body else None)
            _write_json(handler, 200, result)
            return True

        if method == "POST" and subpath == "/login/start":
            body = _read_json_body(handler)
            req_origin = str(body.get("origin") or origin)
            data = svc.start_login(request_origin=req_origin)
            _write_json(handler, 200, data)
            return True

        if method == "GET" and subpath == "/login/poll":
            query = parse_qs(parsed.query, keep_blank_values=True)
            flow_id = (query.get("flow_id") or [""])[0].strip()
            if not flow_id:
                raise GenesisAuthError(
                    code="INVALID_REQUEST",
                    message="缺少 flow_id 参数",
                    http_status=400,
                )
            _write_json(handler, 200, svc.poll_login(flow_id))
            return True

        if method == "POST" and subpath == "/login/cancel":
            body = _read_json_body(handler)
            flow_id = str(body.get("flow_id") or "").strip()
            _write_json(handler, 200, svc.cancel_login(flow_id))
            return True

        if method == "GET" and subpath == "/callback":
            query = {
                key: values[0]
                for key, values in parse_qs(parsed.query, keep_blank_values=True).items()
            }
            ok, record, err = svc.complete_callback(query)
            if ok and record is not None:
                body_html = _render_callback_html(
                    success=True,
                    title="登录成功",
                    user_name=record.user.display_name,
                    message=f"您已成功登录启元AI账号，正在自动返回{PRODUCT_NAME_ZH}…",
                    hint=record.platform_status_message if not record.platform_connected else "",
                )
                _write_html(handler, 200, body_html)
            else:
                error_obj = err if err is not None else GenesisAuthError(
                    code="LOGIN_FAILED",
                    message="登录未完成",
                    hint=f"请返回{PRODUCT_NAME_ZH}重新发起登录。",
                )
                body_html = _render_callback_html(
                    success=False,
                    title="未能完成登录",
                    message=error_obj.message,
                    hint=error_obj.hint,
                    detail=error_obj.detail,
                )
                _write_html(handler, error_obj.http_status if 400 <= error_obj.http_status < 600 else 400, body_html)
            return True

        if method == "POST" and subpath == "/refresh":
            body = _read_json_body(handler)
            force = bool(body.get("force", False))
            record = svc.refresh_session(force=force)
            _write_json(
                handler,
                200,
                {
                    "ok": True,
                    "authenticated": True,
                    "session": record.to_public_summary(),
                },
            )
            return True

        if method == "POST" and subpath == "/sso/launch":
            if not _is_same_origin(handler):
                raise GenesisAuthError(
                    code="FORBIDDEN_ORIGIN",
                    message="拒绝跨站 SSO 启动请求",
                    hint="请仅从本机工作台发起单点登录跳转。",
                    http_status=403,
                    recoverable=False,
                )
            body = _read_json_body(handler)
            result = svc.request_sso_launch(
                target_app=str(body.get("target_app") or ""),
                fallback_url=str(body.get("fallback_url") or ""),
                surface=str(body.get("surface") or "external_browser"),
            )
            _write_json(handler, 200, result)
            return True

        if method == "POST" and subpath == "/logout":
            body = _read_json_body(handler)
            unified = bool(body.get("unified", False))
            result = svc.logout(unified=unified)
            try:
                from jiuwenswarm.genesis_workbench.platform_client import clear_workbench_org_cache

                clear_workbench_org_cache()
            except Exception:
                logger.debug("Failed to clear genesis workbench org cache on logout", exc_info=True)
            _write_json(handler, 200, result)
            return True

        _write_json(
            handler,
            404,
            {
                "error": {
                    "code": "NOT_FOUND",
                    "message": "未找到对应的启元认证接口",
                    "hint": "",
                    "detail": subpath,
                    "recoverable": False,
                },
            },
        )
        return True
    except GenesisAuthError as exc:
        _write_json(handler, exc.http_status, {"error": exc.to_dict()})
        return True
    except Exception as exc:
        logger.exception("Unhandled error in genesis_auth router")
        _write_json(
            handler,
            500,
            {
                "error": {
                    "code": "INTERNAL_ERROR",
                    "message": "启元认证服务内部异常",
                    "hint": "请稍后重试，或查看本地日志定位原因。",
                    "detail": str(exc)[:200],
                    "recoverable": True,
                },
            },
        )
        return True
