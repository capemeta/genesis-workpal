"""Safe URL metadata inspection (title + favicon) with SSRF guardrails."""

from __future__ import annotations

import ipaddress
import re
import socket
from html import unescape
from typing import Any, Callable
from urllib.parse import urljoin, urlparse

import httpx

from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.models import normalize_http_url

_INSPECT_TIMEOUT_SECONDS = 3.5
_MAX_HTML_BYTES = 256 * 1024
_MAX_REDIRECTS = 3
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_LINK_RE = re.compile(r"<link\b[^>]*>", re.IGNORECASE)
_ATTR_RE = re.compile(r'([a-zA-Z0-9_-]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]+))')

HttpClientFactory = Callable[[float], httpx.Client]


def _default_client(timeout: float) -> httpx.Client:
    return httpx.Client(
        timeout=timeout,
        follow_redirects=False,
        headers={"User-Agent": "GenesisWorkPal/1.0 (+WorkbenchInspector)"},
    )


def _validate_target_host(url: str) -> None:
    """Block loopback and cloud metadata link-local addresses while allowing enterprise intranet hosts."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise WorkbenchError(400, "INVALID_URL", "网址缺少有效主机名")
    if host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
        raise WorkbenchError(400, "BLOCKED_URL", "不支持抓取本机回环地址元信息")
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror:
        # DNS resolution may fail in offline environments; fall back gracefully without raising 500.
        return
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        ip_str = sockaddr[0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_unspecified or ip_obj.is_multicast:
            raise WorkbenchError(400, "BLOCKED_URL", "目标地址属于受限网络范围，已拒绝自动抓取")


def _extract_title_and_icon(html_text: str, base_url: str) -> tuple[str, str | None]:
    title = ""
    title_match = _TITLE_RE.search(html_text)
    if title_match:
        title = re.sub(r"\s+", " ", unescape(title_match.group(1))).strip()[:64]

    icon_href: str | None = None
    for link_match in _LINK_RE.finditer(html_text):
        attrs: dict[str, str] = {}
        for attr_match in _ATTR_RE.finditer(link_match.group(0)):
            key = attr_match.group(1).lower()
            val = attr_match.group(2) or attr_match.group(3) or attr_match.group(4) or ""
            attrs[key] = unescape(val.strip())
        rel = attrs.get("rel", "").lower()
        href = attrs.get("href", "")
        if href and ("icon" in rel or "apple-touch-icon" in rel):
            candidate = urljoin(base_url, href)
            parsed_cand = urlparse(candidate)
            if (parsed_cand.scheme or "").lower() in {"http", "https"} and parsed_cand.hostname:
                icon_href = candidate
                if "apple-touch-icon" not in rel:
                    break
    return title, icon_href


def inspect_url_metadata(
    raw_url: str,
    *,
    client_factory: HttpClientFactory | None = None,
) -> dict[str, Any]:
    """Fetch page title and favicon hint for a web URL with strict bounds and graceful fallback."""
    url = normalize_http_url(raw_url)
    _validate_target_host(url)
    parsed = urlparse(url)
    hostname = parsed.hostname or "App"
    fallback_title = hostname.split(".")[0].upper() if hostname else "新应用"
    fallback_favicon = f"{parsed.scheme}://{parsed.netloc}/favicon.ico"

    factory = client_factory or _default_client
    title = ""
    favicon_url: str | None = None
    reachable = False

    try:
        current_url = url
        with factory(_INSPECT_TIMEOUT_SECONDS) as client:
            for _ in range(_MAX_REDIRECTS + 1):
                with client.stream("GET", current_url) as resp:
                    if resp.status_code in {301, 302, 303, 307, 308}:
                        location = (resp.headers.get("location") or "").strip()
                        if not location:
                            break
                        next_url = normalize_http_url(urljoin(current_url, location))
                        _validate_target_host(next_url)
                        current_url = next_url
                        continue
                    if 200 <= resp.status_code < 400:
                        reachable = True
                        content_type = (resp.headers.get("content-type") or "").lower()
                        if "html" in content_type or not content_type:
                            chunks: list[bytes] = []
                            total = 0
                            for chunk in resp.iter_bytes():
                                chunks.append(chunk)
                                total += len(chunk)
                                if total >= _MAX_HTML_BYTES:
                                    break
                            raw_bytes = b"".join(chunks)
                            html_text = raw_bytes.decode(resp.encoding or "utf-8", errors="replace")
                            title, favicon_url = _extract_title_and_icon(html_text, current_url)
                    break
    except WorkbenchError:
        raise
    except Exception:
        # Network timeout or TLS error should never block the user from manually adding an app.
        reachable = False

    final_title = title or fallback_title
    return {
        "url": url,
        "title": final_title,
        "short_name": final_title[:2],
        "favicon_url": favicon_url or (fallback_favicon if reachable else None),
        "reachable": reachable,
    }
