"""Genesis private Hub policy facade backed by the unified ``genesis_env`` contract.

Provides a thin, backwards-compatible adapter consumed by HubClient,
HubPackageDownloader, SkillManager, SwarmSkillHub, and SwarmConnectorHub.
"""

from __future__ import annotations

import os
import platform
import sys
from urllib.parse import urlsplit

from jiuwenswarm.genesis_env.bridge import (
    is_trusted_genesis_endpoint,
    resolve_hub_asset_url,
)
from jiuwenswarm.genesis_env.loader import load_genesis_environment
from jiuwenswarm.genesis_env.schema import (
    BLOCKED_PUBLIC_HUB_HOSTS,
    GenesisEnvError,
    LEGACY_HUB_SOURCE_ID,
    PRIVATE_HUB_SOURCE_ID,
    PUBLIC_HUB_DEFAULT_BASE_URL,
)



class PrivateHubPolicyError(RuntimeError):
    """Raised when private Hub policy rejects falling back to public defaults."""


def _is_public_hub_url(url: str) -> bool:
    cleaned = str(url or "").strip().rstrip("/")
    if not cleaned:
        return True
    if cleaned == PUBLIC_HUB_DEFAULT_BASE_URL:
        return True
    host = (urlsplit(cleaned).hostname or "").strip().lower()
    return host in BLOCKED_PUBLIC_HUB_HOSTS


def private_hub_locked() -> bool:
    env = load_genesis_environment(strict=True)
    return env.network.private_hub_lock or env.is_private


def configured_base_url() -> str:
    env = load_genesis_environment(strict=True)
    hub_url = env.endpoints.hub_base_url.strip().rstrip("/")
    if hub_url:
        return hub_url
    return (os.getenv("TEAM_SKILLS_HUB_BASE_URL") or "").strip().rstrip("/")


def is_private_hub_configured() -> bool:
    base = configured_base_url()
    return bool(base) and not _is_public_hub_url(base)


def is_trusted_genesis_hub_url(url: str) -> bool:
    """Return True only when *url* matches the configured private Genesis Hub."""
    if not url or _is_public_hub_url(url):
        return False
    return is_trusted_genesis_endpoint(url, kind="hub")


def resolve_base_url(
    override: str | None = None,
    *,
    default: str = PUBLIC_HUB_DEFAULT_BASE_URL,
) -> str:
    """Resolve the active Hub base URL while enforcing private Hub lock.

    Package defaults (e.g. swarm_skill_hub/config.yaml pointing to the public
    OpenJiuwen Hub) must never override a configured private Genesis Hub.
    """
    try:
        configured = configured_base_url()
    except GenesisEnvError as exc:
        raise PrivateHubPolicyError(exc.code) from exc
    cleaned_override = str(override or "").strip().rstrip("/")
    locked = private_hub_locked()

    if cleaned_override:
        if _is_public_hub_url(cleaned_override):
            if configured and not _is_public_hub_url(configured):
                return configured
            if locked:
                raise PrivateHubPolicyError(
                    "企业策略锁定私有 Hub：禁止回退公网 Hub 地址，请配置 genesis-env.json 的 base_url 或 TEAM_SKILLS_HUB_BASE_URL",
                )
        raw = cleaned_override
    else:
        raw = (configured or default).strip().rstrip("/")

    if locked and raw and not _is_public_hub_url(raw) and raw != configured:
        raise PrivateHubPolicyError("Hub endpoint is outside the configured private market")
    if locked and (not raw or _is_public_hub_url(raw)):
        raise PrivateHubPolicyError(
            "企业策略锁定私有 Hub：必须配置私有 Hub 地址，禁止回退公网默认",
        )
    return raw


def effective_download_hosts(extra_endpoint: str = "") -> tuple[str, ...]:
    """Return the active download host allowlist from ``genesis_env``."""
    env = load_genesis_environment(strict=True)
    hosts: list[str] = list(env.effective_download_hosts)
    if extra_endpoint and not private_hub_locked():
        host = (urlsplit(str(extra_endpoint).strip()).hostname or "").strip().lower()
        if host and host not in hosts:
            hosts.insert(0, host)
    return tuple(hosts)


def resolve_hub_download_url(raw_url: str, *, base_url: str = "") -> str:
    """Resolve a relative Hub download_url against the active Hub origin."""
    return resolve_hub_asset_url(raw_url, base_url=base_url)


def allow_private_http() -> bool:
    env = load_genesis_environment(strict=True)
    return env.network.allow_private_http


def third_party_skill_sources_enabled() -> bool:
    env = load_genesis_environment(strict=True)
    return env.network.third_party_skill_sources


def external_diagram_render_enabled() -> bool:
    env = load_genesis_environment(strict=True)
    return env.network.external_diagram_render


def hub_source_id() -> str:
    env = load_genesis_environment(strict=True)
    if env.hub.source_id:
        return env.hub.source_id
    return PRIVATE_HUB_SOURCE_ID if is_private_hub_configured() else LEGACY_HUB_SOURCE_ID


def workpal_edition() -> str:
    env = load_genesis_environment(strict=True)
    return env.hub.edition


def workpal_platform() -> str:
    override = os.getenv("GENESIS_WORKPAL_PLATFORM", "").strip()
    if override:
        return override
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    return platform.system().lower() or "unknown"


def genesis_access_token() -> str:
    """Reuse WorkPal's Genesis OIDC access token when signed in; empty otherwise."""
    try:
        from jiuwenswarm.genesis_auth.oidc import get_genesis_auth_service

        token = get_genesis_auth_service().get_valid_access_token()
        return str(token or "").strip()
    except Exception:  # noqa: BLE001 - treat as anonymous when not signed in
        return ""


def genesis_publish_session() -> tuple[str, str] | None:
    """Return ``(access_token, stable_scope_key)`` for the active Genesis OIDC session.

    The scope key is bound to ``(issuer, tenant_id, sub)`` instead of the rotating
    access token so local publish drafts and history survive token refresh while
    remaining isolated across users, tenants, and environments.
    """
    try:
        from jiuwenswarm.genesis_auth.oidc import get_genesis_auth_service

        session = get_genesis_auth_service().get_valid_session()
    except Exception:  # noqa: BLE001 - treat as signed out when unavailable
        return None
    token = str(getattr(session, "access_token", "") or "").strip()
    user = getattr(session, "user", None)
    sub = str(getattr(user, "sub", "") or "").strip()
    if not token or not sub:
        return None
    issuer = str(getattr(session, "issuer", "") or "").strip().rstrip("/")
    tenant_id = str(getattr(user, "tenant_id", "") or "").strip()
    return token, f"{issuer}|{tenant_id}|{sub}"


def hub_client_headers() -> dict[str, str]:
    """Client declaration headers attached to Hub requests; server only caps privileges."""
    headers = {
        "X-WorkPal-Edition": workpal_edition(),
        "X-WorkPal-Platform": workpal_platform(),
    }
    version = os.getenv("GENESIS_WORKPAL_VERSION", "").strip()
    if version:
        headers["X-WorkPal-Version"] = version
    return headers
