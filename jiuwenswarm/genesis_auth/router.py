"""HTTP router for /api/genesis/auth/* endpoints."""

from __future__ import annotations

import base64
from functools import lru_cache
import html
import json
import logging
from pathlib import Path
from typing import Any
from urllib.parse import ParseResult, parse_qs, urlparse

from jiuwenswarm.common.brand import BRAND_FAMILY_ZH, PRODUCT_NAME_ZH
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


@lru_cache(maxsize=1)
def _get_brand_logo_data_uri() -> str:
    """Load and base64-encode the Genesis WorkPal PNG logo once for inline HTML use."""
    package_root = Path(__file__).resolve().parents[1]
    candidates = (
        package_root / "channels" / "web" / "frontend" / "public" / "genesis" / "logo@64x64.png",
        package_root / "channels" / "web" / "frontend" / "dist" / "genesis" / "logo@64x64.png",
        package_root / "channels" / "web" / "frontend" / "public" / "genesis" / "logo@128x128.png",
        package_root / "channels" / "web" / "frontend" / "dist" / "genesis" / "logo@128x128.png",
    )
    for candidate in candidates:
        try:
            if candidate.is_file():
                encoded = base64.b64encode(candidate.read_bytes()).decode("ascii")
                return f"data:image/png;base64,{encoded}"
        except OSError:
            continue
    return ""


def _safe_json_for_script(payload: Any) -> str:
    """Serialize JSON safely for inline <script> blocks."""
    return (
        json.dumps(payload, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def _extract_avatar_initial(name: str) -> str:
    cleaned = (name or "").strip()
    if not cleaned:
        return "元"
    return cleaned[0].upper()


def _render_callback_html(
    *,
    success: bool,
    title: str,
    message: str,
    hint: str = "",
    detail: str = "",
    user_name: str = "",
    user_subtitle: str = "",
    client_surface: str = "",
    return_url: str = "/",
) -> str:
    """Render a refined Genesis WorkPal HTML callback page.

    When authentication was initiated from the native desktop client, the system
    browser cannot programmatically close the tab or guarantee OS window focus,
    so the page omits any dead button and displays clear return guidance instead.
    When initiated from the web browser (or with a live window.opener), a real
    working return action is provided.
    """
    safe_title = html.escape(title)
    safe_msg = html.escape(message)
    safe_hint = html.escape(hint)
    safe_detail = html.escape(detail)
    safe_user = html.escape(user_name)
    safe_user_subtitle = html.escape(user_subtitle)
    safe_product = html.escape(PRODUCT_NAME_ZH)
    safe_brand = html.escape(BRAND_FAMILY_ZH)
    safe_return_url = html.escape(return_url if return_url.startswith("/") else "/", quote=True)
    normalized_surface = (client_surface or "").strip().lower()
    if normalized_surface not in {"desktop", "web"}:
        normalized_surface = ""
    show_web_action_by_default = normalized_surface == "web"

    logo_data_uri = _get_brand_logo_data_uri()
    favicon_tag = (
        f'<link rel="icon" type="image/png" href="{logo_data_uri}" />'
        if logo_data_uri
        else ""
    )
    brand_mark_html = (
        f'<img class="brand-logo" src="{logo_data_uri}" alt="" width="24" height="24" />'
        if logo_data_uri
        else (
            '<span class="brand-logo-fallback" aria-hidden="true">'
            '<svg width="16" height="16" viewBox="0 0 24 24" fill="none">'
            '<circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2"/>'
            '<path d="M8.5 12.2 11 14.7 16 9.5" stroke="currentColor" stroke-width="2" '
            'stroke-linecap="round" stroke-linejoin="round"/></svg></span>'
        )
    )

    state_class = "is-success" if success else "is-error"
    status_chip_text = "授权已同步" if success else "认证未完成"
    seal_svg = (
        '<svg class="seal-icon seal-icon--check" width="30" height="30" viewBox="0 0 24 24" fill="none" '
        'aria-hidden="true">'
        '<path class="check-path" d="M5.5 12.5 10 17 18.5 7.5" stroke="currentColor" stroke-width="2.4" '
        'stroke-linecap="round" stroke-linejoin="round"/></svg>'
        if success
        else '<svg class="seal-icon" width="28" height="28" viewBox="0 0 24 24" fill="none" aria-hidden="true">'
        '<circle cx="12" cy="12" r="9.5" stroke="currentColor" stroke-width="1.9"/>'
        '<path d="M12 7.8v5.2" stroke="currentColor" stroke-width="2.1" stroke-linecap="round"/>'
        '<circle cx="12" cy="16.2" r="1.15" fill="currentColor"/></svg>'
    )

    avatar_initial = html.escape(_extract_avatar_initial(user_name))
    user_subtitle_html = (
        f'<div class="account-meta">{safe_user_subtitle}</div>'
        if safe_user_subtitle
        else ""
    )
    user_block = (
        f"""<section class="account-card" aria-label="当前登录账号">
      <div class="account-avatar" aria-hidden="true">{avatar_initial}</div>
      <div class="account-info">
        <div class="account-name">{safe_user}</div>
        {user_subtitle_html}
      </div>
      <span class="account-verified">已验证</span>
    </section>"""
        if success and safe_user
        else ""
    )

    hint_tone = "notice--warn" if success else "notice--muted"
    hint_block = (
        f'<div class="notice {hint_tone}" role="status"><p>{safe_hint}</p></div>'
        if safe_hint
        else ""
    )
    detail_block = (
        f'<details class="detail"><summary>查看诊断详情</summary><code>{safe_detail}</code></details>'
        if safe_detail
        else ""
    )

    desktop_primary_copy = (
        f"正在切回 {safe_product}…"
        if success and normalized_surface == "desktop"
        else (
            f"登录已完成，请切回 {safe_product} 继续操作"
            if success
            else f"请返回 {safe_product} 重新发起登录"
        )
    )
    desktop_settled_copy = (
        f"请切回 {safe_product} 继续操作"
        if success
        else f"请返回 {safe_product} 重新发起登录"
    )
    web_action_label = f"返回 {safe_product}" if success else f"返回 {safe_product} 重试"
    web_action_sub = (
        "点击后将直接回到工作台页面"
        if success
        else "返回工作台后可重新发起登录或检查连接配置"
    )

    web_action_hidden = "" if show_web_action_by_default else " hidden"
    desktop_guide_hidden = " hidden" if show_web_action_by_default else ""

    runtime_config = _safe_json_for_script(
        {
            "success": success,
            "message": message,
            "clientSurface": normalized_surface,
            "returnUrl": return_url if return_url.startswith("/") else "/",
            "productName": PRODUCT_NAME_ZH,
            "settledGuidance": desktop_settled_copy,
        },
    )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="color-scheme" content="light" />
  {favicon_tag}
  <title>{safe_title} · {safe_product}</title>
  <style>
    :root {{
      --canvas: #f4f7fc;
      --canvas-deep: #ebf2fb;
      --surface: #ffffff;
      --surface-subtle: #f8fafd;
      --ink: #0f172a;
      --ink-secondary: #475569;
      --ink-muted: #64748b;
      --border-hairline: rgba(15, 23, 42, 0.08);
      --border-soft: #e4ecf7;
      --cobalt: #2563eb;
      --cobalt-strong: #1d4ed8;
      --cobalt-soft: #eff6ff;
      --cobalt-border: rgba(37, 99, 235, 0.18);
      --sky: #0ea5e9;
      --emerald: #059669;
      --emerald-soft: #ecfdf5;
      --emerald-border: rgba(5, 150, 105, 0.22);
      --crimson: #dc2626;
      --crimson-soft: #fef2f2;
      --crimson-border: rgba(220, 38, 38, 0.22);
      --amber-bg: #fffbeb;
      --amber-border: #fde68a;
      --amber-ink: #92400e;
      --font-sans: "PingFang SC", "HarmonyOS Sans SC", "Microsoft YaHei UI", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }}

    * {{ box-sizing: border-box; }}

    html, body {{
      margin: 0;
      min-height: 100%;
    }}

    body {{
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 28px 20px;
      position: relative;
      overflow-x: hidden;
      background:
        radial-gradient(ellipse 72% 58% at 50% 18%, rgba(255, 255, 255, 0.96) 0%, var(--canvas) 56%, var(--canvas-deep) 100%);
      font-family: var(--font-sans);
      color: var(--ink);
      -webkit-font-smoothing: antialiased;
      text-rendering: optimizeLegibility;
    }}

    .stage-bg {{
      position: fixed;
      inset: 0;
      pointer-events: none;
      overflow: hidden;
      z-index: 0;
    }}

    .dot-matrix {{
      position: absolute;
      inset: 0;
      background-image: radial-gradient(circle, rgba(37, 99, 235, 0.09) 1.1px, transparent 1.1px);
      background-size: 26px 26px;
      -webkit-mask-image: radial-gradient(ellipse 56% 52% at 50% 42%, rgba(0, 0, 0, 0.85) 0%, rgba(0, 0, 0, 0.2) 55%, transparent 86%);
      mask-image: radial-gradient(ellipse 56% 52% at 50% 42%, rgba(0, 0, 0, 0.85) 0%, rgba(0, 0, 0, 0.2) 55%, transparent 86%);
    }}

    .ambient-orb {{
      position: absolute;
      border-radius: 50%;
      filter: blur(72px);
      opacity: 0.72;
    }}

    .ambient-orb--primary {{
      width: 460px;
      height: 460px;
      top: -120px;
      left: calc(50% - 360px);
      background: radial-gradient(circle, rgba(59, 130, 246, 0.16) 0%, transparent 70%);
    }}

    .ambient-orb--secondary {{
      width: 420px;
      height: 420px;
      bottom: -140px;
      right: calc(50% - 360px);
      background: radial-gradient(circle, rgba(14, 165, 233, 0.12) 0%, transparent 70%);
    }}

    .sheet {{
      position: relative;
      z-index: 1;
      width: 100%;
      max-width: 444px;
      background: rgba(255, 255, 255, 0.94);
      backdrop-filter: blur(16px);
      -webkit-backdrop-filter: blur(16px);
      border: 1px solid var(--border-hairline);
      border-radius: 22px;
      box-shadow:
        0 24px 60px -18px rgba(15, 23, 42, 0.12),
        0 6px 18px -6px rgba(37, 99, 235, 0.07),
        inset 0 1px 0 rgba(255, 255, 255, 0.9);
      overflow: hidden;
      animation: sheetEnter 420ms cubic-bezier(0.16, 1, 0.3, 1) both;
    }}

    @keyframes sheetEnter {{
      from {{
        opacity: 0;
        transform: translateY(10px) scale(0.985);
      }}
      to {{
        opacity: 1;
        transform: translateY(0) scale(1);
      }}
    }}

    .sheet-bar {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 15px 22px;
      border-bottom: 1px solid #eef3fa;
      background: linear-gradient(180deg, rgba(248, 251, 255, 0.9) 0%, rgba(255, 255, 255, 0.6) 100%);
    }}

    .brand-lockup {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      min-width: 0;
    }}

    .brand-logo {{
      width: 24px;
      height: 24px;
      object-fit: contain;
      flex-shrink: 0;
    }}

    .brand-logo-fallback {{
      width: 24px;
      height: 24px;
      border-radius: 7px;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      background: var(--cobalt-soft);
      color: var(--cobalt);
      flex-shrink: 0;
    }}

    .brand-name {{
      font-size: 13.5px;
      font-weight: 700;
      letter-spacing: -0.01em;
      color: var(--ink);
    }}

    .brand-tag {{
      font-size: 11px;
      font-weight: 600;
      padding: 2px 7px;
      border-radius: 999px;
      background: var(--cobalt-soft);
      color: var(--cobalt);
      border: 1px solid var(--cobalt-border);
    }}

    .status-chip {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      font-size: 12px;
      font-weight: 500;
      color: var(--ink-muted);
      flex-shrink: 0;
    }}

    .status-dot {{
      width: 7px;
      height: 7px;
      border-radius: 50%;
    }}

    .is-success .status-dot {{
      background: var(--emerald);
      box-shadow: 0 0 0 3px rgba(5, 150, 105, 0.14);
    }}

    .is-error .status-dot {{
      background: var(--crimson);
      box-shadow: 0 0 0 3px rgba(220, 38, 38, 0.14);
    }}

    .sheet-body {{
      padding: 30px 26px 26px;
      display: flex;
      flex-direction: column;
      align-items: center;
      text-align: center;
    }}

    .seal-stage {{
      position: relative;
      width: 72px;
      height: 72px;
      display: flex;
      align-items: center;
      justify-content: center;
      margin-bottom: 18px;
    }}

    .seal-halo {{
      position: absolute;
      inset: 0;
      border-radius: 50%;
      opacity: 0;
      pointer-events: none;
    }}

    .is-success .seal-halo {{
      border: 1.5px solid rgba(5, 150, 105, 0.32);
      animation: sealHalo 900ms cubic-bezier(0.16, 1, 0.3, 1) 140ms both;
    }}

    @keyframes sealHalo {{
      0% {{
        opacity: 0.7;
        transform: scale(0.84);
      }}
      100% {{
        opacity: 0;
        transform: scale(1.42);
      }}
    }}

    .seal {{
      position: relative;
      width: 62px;
      height: 62px;
      border-radius: 50%;
      display: flex;
      align-items: center;
      justify-content: center;
    }}

    .is-success .seal {{
      color: var(--emerald);
      background: linear-gradient(155deg, #f0fdf8 0%, #dcfce7 100%);
      border: 1px solid var(--emerald-border);
      box-shadow:
        0 10px 24px -8px rgba(5, 150, 105, 0.28),
        inset 0 1px 0 rgba(255, 255, 255, 0.85);
    }}

    .is-error .seal {{
      color: var(--crimson);
      background: linear-gradient(155deg, #fff5f5 0%, #fee2e2 100%);
      border: 1px solid var(--crimson-border);
      box-shadow:
        0 10px 24px -8px rgba(220, 38, 38, 0.22),
        inset 0 1px 0 rgba(255, 255, 255, 0.85);
    }}

    .check-path {{
      stroke-dasharray: 28;
      stroke-dashoffset: 28;
      animation: drawCheck 480ms cubic-bezier(0.22, 1, 0.36, 1) 160ms forwards;
    }}

    @keyframes drawCheck {{
      to {{ stroke-dashoffset: 0; }}
    }}

    h1 {{
      margin: 0 0 8px;
      font-size: 22px;
      font-weight: 700;
      letter-spacing: -0.02em;
      line-height: 1.3;
      color: var(--ink);
    }}

    .lead {{
      margin: 0;
      max-width: 340px;
      font-size: 14px;
      line-height: 1.65;
      color: var(--ink-secondary);
    }}

    .account-card {{
      width: 100%;
      margin-top: 22px;
      padding: 12px 14px;
      border-radius: 14px;
      background: var(--surface-subtle);
      border: 1px solid var(--border-soft);
      display: flex;
      align-items: center;
      gap: 12px;
      text-align: left;
    }}

    .account-avatar {{
      width: 38px;
      height: 38px;
      border-radius: 50%;
      background: linear-gradient(145deg, #dbeafe 0%, #eff6ff 100%);
      border: 1px solid rgba(37, 99, 235, 0.2);
      color: var(--cobalt-strong);
      font-size: 15px;
      font-weight: 700;
      display: flex;
      align-items: center;
      justify-content: center;
      flex-shrink: 0;
    }}

    .account-info {{
      min-width: 0;
      flex: 1;
    }}

    .account-name {{
      font-size: 14px;
      font-weight: 600;
      color: var(--ink);
      line-height: 1.35;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}

    .account-meta {{
      margin-top: 2px;
      font-size: 12px;
      color: var(--ink-muted);
      line-height: 1.4;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}

    .account-verified {{
      font-size: 11.5px;
      font-weight: 600;
      padding: 3px 9px;
      border-radius: 999px;
      background: var(--emerald-soft);
      color: var(--emerald);
      border: 1px solid var(--emerald-border);
      flex-shrink: 0;
    }}

    .notice {{
      width: 100%;
      margin-top: 16px;
      padding: 11px 14px;
      border-radius: 12px;
      text-align: left;
      font-size: 13px;
      line-height: 1.6;
      word-break: break-word;
    }}

    .notice p {{
      margin: 0;
    }}

    .notice--warn {{
      background: var(--amber-bg);
      border: 1px solid var(--amber-border);
      color: var(--amber-ink);
    }}

    .notice--muted {{
      background: var(--surface-subtle);
      border: 1px solid var(--border-soft);
      color: var(--ink-secondary);
    }}

    .detail {{
      width: 100%;
      margin-top: 12px;
      text-align: left;
      font-size: 12px;
      color: var(--ink-muted);
    }}

    .detail summary {{
      cursor: pointer;
      user-select: none;
      padding: 4px 2px;
      font-weight: 500;
    }}

    .detail summary:hover {{
      color: var(--ink-secondary);
    }}

    .detail code {{
      display: block;
      margin-top: 6px;
      padding: 10px 12px;
      border-radius: 10px;
      background: #f1f5f9;
      border: 1px solid #e2e8f0;
      color: #475569;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 11.5px;
      line-height: 1.5;
      word-break: break-all;
    }}

    .return-zone {{
      width: 100%;
      margin-top: 22px;
    }}

    .guide-panel {{
      width: 100%;
      padding: 14px 16px;
      border-radius: 14px;
      background: linear-gradient(180deg, #f8fbff 0%, #f3f7fd 100%);
      border: 1px solid #e1ebf8;
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 8px;
    }}

    .guide-primary {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      font-size: 13.5px;
      font-weight: 600;
      color: var(--ink);
      line-height: 1.45;
    }}

    .guide-pulse {{
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: var(--cobalt);
      position: relative;
      flex-shrink: 0;
    }}

    .guide-pulse.is-active::after {{
      content: "";
      position: absolute;
      inset: -4px;
      border-radius: 50%;
      background: rgba(37, 99, 235, 0.26);
      animation: pulseRing 1.5s cubic-bezier(0, 0, 0.2, 1) infinite;
    }}

    .guide-pulse.is-settled,
    .is-success .guide-pulse:not(.is-active) {{
      background: var(--emerald);
    }}

    .is-error .guide-pulse {{
      background: var(--crimson);
    }}

    @keyframes pulseRing {{
      0% {{
        transform: scale(0.65);
        opacity: 0.9;
      }}
      100% {{
        transform: scale(2);
        opacity: 0;
      }}
    }}

    .guide-shortcut {{
      display: inline-flex;
      align-items: center;
      flex-wrap: wrap;
      justify-content: center;
      gap: 5px;
      font-size: 12px;
      color: var(--ink-muted);
      line-height: 1.5;
    }}

    kbd {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      min-width: 22px;
      height: 20px;
      padding: 0 6px;
      border-radius: 5px;
      border: 1px solid #cbd5e1;
      background: #ffffff;
      box-shadow: 0 1px 0 #cbd5e1;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 11px;
      font-weight: 600;
      color: #334155;
    }}

    .web-action {{
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 10px;
    }}

    .action-btn {{
      width: 100%;
      height: 44px;
      padding: 0 20px;
      border-radius: 12px;
      border: 1px solid transparent;
      background: linear-gradient(180deg, #2b6bf3 0%, var(--cobalt) 100%);
      color: #ffffff;
      text-decoration: none;
      font-size: 14px;
      font-weight: 600;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      cursor: pointer;
      box-shadow:
        0 8px 20px -8px rgba(37, 99, 235, 0.55),
        inset 0 1px 0 rgba(255, 255, 255, 0.22);
      transition: transform 140ms ease, box-shadow 140ms ease, background 140ms ease;
    }}

    .action-btn:hover {{
      background: linear-gradient(180deg, #2563eb 0%, var(--cobalt-strong) 100%);
      box-shadow:
        0 10px 24px -8px rgba(37, 99, 235, 0.65),
        inset 0 1px 0 rgba(255, 255, 255, 0.22);
      transform: translateY(-1px);
    }}

    .action-btn:active {{
      transform: translateY(0);
    }}

    .action-btn:focus-visible {{
      outline: 2px solid var(--cobalt);
      outline-offset: 2px;
    }}

    .action-sub {{
      margin: 0;
      font-size: 12px;
      color: var(--ink-muted);
      line-height: 1.5;
    }}

    [hidden] {{
      display: none !important;
    }}

    @media (max-width: 480px) {{
      .sheet {{ border-radius: 18px; }}
      .sheet-bar {{ padding: 14px 18px; }}
      .sheet-body {{ padding: 26px 20px 22px; }}
      h1 {{ font-size: 20px; }}
    }}

    @media (prefers-reduced-motion: reduce) {{
      .sheet, .seal-halo, .check-path, .guide-pulse.is-active::after {{
        animation: none !important;
      }}
      .check-path {{
        stroke-dashoffset: 0;
      }}
      .action-btn {{
        transition: none;
      }}
    }}
  </style>
</head>
<body class="{state_class}">
  <div class="stage-bg" aria-hidden="true">
    <div class="dot-matrix"></div>
    <div class="ambient-orb ambient-orb--primary"></div>
    <div class="ambient-orb ambient-orb--secondary"></div>
  </div>

  <main class="sheet" role="main" aria-live="polite">
    <header class="sheet-bar">
      <div class="brand-lockup">
        {brand_mark_html}
        <span class="brand-name">{safe_brand}</span>
        <span class="brand-tag">WorkPal</span>
      </div>
      <div class="status-chip">
        <span class="status-dot" aria-hidden="true"></span>
        <span>{status_chip_text}</span>
      </div>
    </header>

    <div class="sheet-body">
      <div class="seal-stage">
        <span class="seal-halo" aria-hidden="true"></span>
        <div class="seal">{seal_svg}</div>
      </div>

      <h1>{safe_title}</h1>
      <p class="lead">{safe_msg}</p>

      {user_block}
      {hint_block}
      {detail_block}

      <div class="return-zone">
        <div id="web-action" class="web-action"{web_action_hidden}>
          <a id="return-btn" class="action-btn" href="{safe_return_url}">{web_action_label}</a>
          <p id="web-action-sub" class="action-sub">{web_action_sub}</p>
        </div>

        <div id="desktop-guide" class="guide-panel"{desktop_guide_hidden}>
          <div class="guide-primary">
            <span id="guide-pulse" class="guide-pulse{' is-active' if success and normalized_surface == 'desktop' else ''}" aria-hidden="true"></span>
            <span id="guide-text">{desktop_primary_copy}</span>
          </div>
          <div class="guide-shortcut">
            <span>可安全关闭此标签页</span>
            <span aria-hidden="true">·</span>
            <span>快捷键</span>
            <kbd id="kbd-mod">Ctrl</kbd>
            <span>+</span>
            <kbd>W</kbd>
          </div>
        </div>
      </div>
    </div>
  </main>

  <script>
    (function() {{
      var cfg = {runtime_config};
      if (cfg.success) {{
        try {{
          if (window.history && typeof window.history.replaceState === "function" && window.location.search) {{
            window.history.replaceState(null, "", window.location.pathname);
          }}
        }} catch (e) {{}}
      }}

      var isMac = false;
      try {{
        var platformHint = (navigator.userAgentData && navigator.userAgentData.platform)
          || navigator.platform
          || navigator.userAgent
          || "";
        isMac = /mac|iphone|ipad|ipod/i.test(platformHint);
      }} catch (e) {{}}
      var modKey = document.getElementById("kbd-mod");
      if (modKey && isMac) {{
        modKey.textContent = "⌘";
      }}

      var hasLiveOpener = false;
      try {{
        hasLiveOpener = Boolean(window.opener && !window.opener.closed);
      }} catch (e) {{
        hasLiveOpener = false;
      }}

      var targetOrigin = (window.location && window.location.origin && window.location.origin !== "null")
        ? window.location.origin
        : "*";

      if (hasLiveOpener) {{
        try {{
          window.opener.postMessage(
            {{
              type: "genesis-auth-callback",
              success: Boolean(cfg.success),
              message: cfg.message || ""
            }},
            targetOrigin
          );
        }} catch (e) {{}}
      }}

      var webAction = document.getElementById("web-action");
      var desktopGuide = document.getElementById("desktop-guide");
      var returnBtn = document.getElementById("return-btn");
      var webActionSub = document.getElementById("web-action-sub");
      var guideText = document.getElementById("guide-text");
      var guidePulse = document.getElementById("guide-pulse");

      var canReturnInBrowser = hasLiveOpener || cfg.clientSurface === "web";
      if (canReturnInBrowser && webAction && desktopGuide) {{
        webAction.hidden = false;
        desktopGuide.hidden = true;
      }}

      function performBrowserReturn() {{
        if (hasLiveOpener) {{
          try {{
            window.opener.focus();
          }} catch (e) {{}}
          try {{
            window.close();
          }} catch (e) {{}}
          window.setTimeout(function() {{
            if (!window.closed) {{
              window.location.replace(cfg.returnUrl || "/");
            }}
          }}, 260);
          return;
        }}
        window.location.replace(cfg.returnUrl || "/");
      }}

      if (returnBtn && canReturnInBrowser) {{
        returnBtn.addEventListener("click", function(event) {{
          event.preventDefault();
          performBrowserReturn();
        }});
      }}

      if (cfg.success && hasLiveOpener) {{
        if (webActionSub) {{
          webActionSub.textContent = "正在自动返回 " + cfg.productName + "，若未自动关闭请点击上方按钮";
        }}
        window.setTimeout(function() {{
          try {{
            window.opener.focus();
          }} catch (e) {{}}
          try {{
            window.close();
          }} catch (e) {{}}
        }}, 1200);
      }} else if (cfg.success && !canReturnInBrowser && cfg.clientSurface === "desktop") {{
        window.setTimeout(function() {{
          if (guideText) {{
            guideText.textContent = cfg.settledGuidance;
          }}
          if (guidePulse) {{
            guidePulse.classList.remove("is-active");
            guidePulse.classList.add("is-settled");
          }}
        }}, 1800);
      }}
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
            if not _is_same_origin(handler):
                raise GenesisAuthError(
                    code="FORBIDDEN_ORIGIN",
                    message="拒绝跨站配置修改请求",
                    hint="请仅从本机工作台修改服务配置。",
                    http_status=403,
                    recoverable=False,
                )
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

        if method == "DELETE" and subpath == "/config":
            if not _is_same_origin(handler):
                raise GenesisAuthError(
                    code="FORBIDDEN_ORIGIN",
                    message="拒绝跨站配置重置请求",
                    hint="请仅从本机工作台重置服务配置。",
                    http_status=403,
                    recoverable=False,
                )
            restored = svc.reset_config()
            _write_json(
                handler,
                200,
                {
                    "ok": True,
                    "config": restored.to_public_dict(svc.resolve_redirect_uri(origin)),
                },
            )
            return True

        if method == "POST" and subpath == "/probe":
            body = _read_json_body(handler)
            result = svc.probe_connectivity(body if body else None)
            _write_json(handler, 200, result)
            return True

        if method == "POST" and subpath == "/login/start":
            try:
                from jiuwenswarm.genesis_governance.config import managed_login_block_reason

                block_reason = managed_login_block_reason()
            except Exception:  # noqa: BLE001
                block_reason = ""
            if block_reason:
                _write_json(
                    handler,
                    403,
                    {
                        "error": {
                            "code": block_reason,
                            "message": "受管组织配置未就绪或部署目标不匹配，无法发起登录",
                        }
                    },
                )
                return True
            body = _read_json_body(handler)
            req_origin = str(body.get("origin") or origin)
            client_surface = str(body.get("client_surface") or "").strip().lower()
            data = svc.start_login(request_origin=req_origin, client_surface=client_surface)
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
            state_param = (query.get("state") or "").strip()
            client_surface = svc.get_flow_client_surface(state_param)
            ok, record, err = svc.complete_callback(query)
            if ok and record is not None:
                try:
                    from jiuwenswarm.genesis_governance.remote import notify_agent_session_changed

                    notify_agent_session_changed("login")
                except Exception:  # noqa: BLE001
                    pass
                user_subtitle = (
                    record.user.tenant_name
                    or record.user.email
                    or (
                        record.user.username
                        if record.user.username and record.user.username != record.user.display_name
                        else ""
                    )
                )
                body_html = _render_callback_html(
                    success=True,
                    title="登录成功",
                    user_name=record.user.display_name,
                    user_subtitle=user_subtitle,
                    message=f"账号身份已安全同步至{PRODUCT_NAME_ZH}。",
                    hint=record.platform_status_message if not record.platform_connected else "",
                    client_surface=client_surface,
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
                    client_surface=client_surface,
                )
                _write_html(handler, error_obj.http_status if 400 <= error_obj.http_status < 600 else 400, body_html)
            return True

        if method == "POST" and subpath == "/refresh":
            body = _read_json_body(handler)
            force = bool(body.get("force", False))
            record = svc.refresh_session(force=force)
            if force:
                try:
                    cfg_for_boot = svc.get_config()
                    if cfg_for_boot.base_url:
                        from jiuwenswarm.genesis_env.bridge import refresh_bootstrap_from_platform

                        refresh_bootstrap_from_platform(timeout=min(cfg_for_boot.http_timeout_seconds, 2.0))
                except Exception:  # noqa: BLE001
                    logger.debug("Best-effort bootstrap refresh during session refresh skipped", exc_info=True)
            try:
                from jiuwenswarm.genesis_governance.remote import notify_agent_session_changed

                notify_agent_session_changed("refresh")
            except Exception:  # noqa: BLE001
                pass
            refreshed_cfg = svc.get_config()
            _write_json(
                handler,
                200,
                {
                    "ok": True,
                    "authenticated": True,
                    "session": record.to_public_summary(),
                    "config": refreshed_cfg.to_public_dict(svc.resolve_redirect_uri(origin)),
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
                target_path=str(body.get("target_path") or ""),
                surface=str(body.get("surface") or "external_browser"),
            )
            _write_json(handler, 200, result)
            return True

        if method == "POST" and subpath == "/logout":
            body = _read_json_body(handler)
            unified = bool(body.get("unified", False))
            result = svc.logout(unified=unified)
            try:
                from jiuwenswarm.genesis_governance.remote import notify_agent_session_changed

                notify_agent_session_changed("logout")
            except Exception:  # noqa: BLE001
                pass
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
