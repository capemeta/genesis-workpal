"""Immutable data models and constants for the unified Genesis environment contract."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from typing import Any, Literal

DeploymentMode = Literal["standard", "private"]
CaBundleMode = Literal["append", "replace"]
FieldSource = Literal["default", "bootstrap", "packaged", "env", "override", "derived"]

GENESIS_ENV_CONFIG_FILENAME = "genesis-env.json"
GENESIS_ENV_CONFIG_PATH_ENV = "GENESIS_ENV_CONFIG_PATH"
GENESIS_COMPAT_ENV_DERIVED_ENV = "GENESIS_COMPAT_ENV_DERIVED"

PUBLIC_HUB_DEFAULT_BASE_URL = "https://swarmskills.openjiuwen.com"
BLOCKED_PUBLIC_HUB_HOSTS: frozenset[str] = frozenset(
    {
        "swarmskills.openjiuwen.com",
        "agentichub.openjiuwen.com",
    },
)
BLOCKED_PUBLIC_REMOTE_CONFIG_HOSTS: frozenset[str] = frozenset(
    {
        "aigw.openjiuwen.com",
    },
)

DEFAULT_AUTH_ISSUER = "http://127.0.0.1:9100/genesis-auth"
DEFAULT_PLATFORM_BASE_URL = "http://127.0.0.1:8200"
DEFAULT_ASSISTANT_WEB_URL = "http://127.0.0.1:8101/genesis-assistant"
DEFAULT_STUDIO_WEB_URL = "http://127.0.0.1:8100/genesis-studio"
DEFAULT_ADMIN_WEB_URL = "http://127.0.0.1:8103/genesis-admin"
DEFAULT_PORTAL_WEB_URL = "http://127.0.0.1:8104/genesis-portal"
DEFAULT_BROWSER_HOME_STANDARD = "https://cn.bing.com/"
DEFAULT_BROWSER_HOME_PRIVATE_FALLBACK = "about:blank"

DEFAULT_CLIENT_ID = "genesis-workpal-native"
LEGACY_WORKPAL_CLIENT_ID = "genesis-worker-native"
ASSIST_SCOPE = "platform.assist.use"
AUDIT_WRITE_SCOPE = "platform.workpal.audit.write"
DEFAULT_SCOPES = (
    "openid profile offline_access platform.models.invoke "
    "platform.skills.read platform.assist.use " + AUDIT_WRITE_SCOPE
)
DEFAULT_HTTP_TIMEOUT_SECONDS = 10.0

PRIVATE_HUB_SOURCE_ID = "genesis-platform"
LEGACY_HUB_SOURCE_ID = "openjiuwen-hub"

LEGACY_PUBLIC_DOWNLOAD_HOSTS: tuple[str, ...] = (
    "openjiuwen-market.obs.*.myhuaweicloud.com",
    "openjiuwen-market-test.obs.*.myhuaweicloud.com",
    "*.obs.*.myhuaweicloud.com",
    "127.0.0.1",
    "localhost",
)
LOOPBACK_HOSTS: tuple[str, ...] = ("127.0.0.1", "localhost", "::1")

EDITABLE_ENV_FIELDS: tuple[str, ...] = (
    "base_url",
    "auth_issuer",
    "platform_base_url",
    "assistant_web_url",
    "studio_web_url",
    "admin_web_url",
    "portal_web_url",
    "client_id",
    "scopes",
    "redirect_uri",
)


class GenesisEnvError(RuntimeError):
    """Raised when private or managed environment validation fails closed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def normalize_client_id(client_id: str) -> str:
    """Resolve the renamed WorkPal client ID from saved or supplied configuration."""
    cleaned = str(client_id or "").strip()
    return DEFAULT_CLIENT_ID if cleaned == LEGACY_WORKPAL_CLIENT_ID else cleaned


@dataclass(frozen=True)
class GenesisEndpoints:
    """Resolved endpoint URLs across all Genesis WorkPal capabilities."""

    auth_issuer: str = DEFAULT_AUTH_ISSUER
    platform_base_url: str = DEFAULT_PLATFORM_BASE_URL
    hub_base_url: str = PUBLIC_HUB_DEFAULT_BASE_URL
    update_api_base_url: str = ""
    admin_web_url: str = DEFAULT_ADMIN_WEB_URL
    studio_web_url: str = DEFAULT_STUDIO_WEB_URL
    assistant_web_url: str = DEFAULT_ASSISTANT_WEB_URL
    portal_web_url: str = DEFAULT_PORTAL_WEB_URL
    update_portal_url: str = ""
    update_apt_source_uri: str = ""
    browser_home_url: str = DEFAULT_BROWSER_HOME_STANDARD
    redirect_uri: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "auth_issuer": self.auth_issuer,
            "platform_base_url": self.platform_base_url,
            "hub_base_url": self.hub_base_url,
            "update_api_base_url": self.update_api_base_url,
            "admin_web_url": self.admin_web_url,
            "studio_web_url": self.studio_web_url,
            "assistant_web_url": self.assistant_web_url,
            "portal_web_url": self.portal_web_url,
            "update_portal_url": self.update_portal_url,
            "update_apt_source_uri": self.update_apt_source_uri,
            "browser_home_url": self.browser_home_url,
            "redirect_uri": self.redirect_uri,
        }


@dataclass(frozen=True)
class GenesisNetworkPolicy:
    """Network isolation, private TLS CA, proxy bypass, and download policy."""

    allow_public_egress: bool = True
    private_hub_lock: bool = False
    allow_private_http: bool = False
    ca_bundle_path: str = ""
    ca_bundle_mode: CaBundleMode = "append"
    bypass_proxy_for_genesis: bool = True
    extra_download_hosts: tuple[str, ...] = ()
    external_diagram_render: bool = True
    third_party_skill_sources: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "allow_public_egress": self.allow_public_egress,
            "private_hub_lock": self.private_hub_lock,
            "allow_private_http": self.allow_private_http,
            "ca_bundle_path": self.ca_bundle_path,
            "ca_bundle_mode": self.ca_bundle_mode,
            "bypass_proxy_for_genesis": self.bypass_proxy_for_genesis,
            "extra_download_hosts": list(self.extra_download_hosts),
            "external_diagram_render": self.external_diagram_render,
            "third_party_skill_sources": self.third_party_skill_sources,
        }


@dataclass(frozen=True)
class GenesisHubPolicy:
    """Marketplace source identity and client edition headers."""

    source_id: str = LEGACY_HUB_SOURCE_ID
    edition: Literal["personal", "enterprise"] = "personal"

    def to_dict(self) -> dict[str, str]:
        return {
            "source_id": self.source_id,
            "edition": self.edition,
        }


@dataclass(frozen=True)
class GenesisEnvironment:
    """Single source of truth for the active WorkPal runtime environment."""

    schema_version: int = 2
    environment_name: str = ""
    deployment_mode: DeploymentMode = "standard"
    base_url: str = ""
    client_id: str = DEFAULT_CLIENT_ID
    scopes: str = DEFAULT_SCOPES
    config_locked: bool = False
    http_timeout_seconds: float = DEFAULT_HTTP_TIMEOUT_SECONDS
    endpoints: GenesisEndpoints = field(default_factory=GenesisEndpoints)
    network: GenesisNetworkPolicy = field(default_factory=GenesisNetworkPolicy)
    hub: GenesisHubPolicy = field(default_factory=GenesisHubPolicy)
    has_packaged_env: bool = False
    packaged_env_path: str = ""
    has_local_overrides: bool = False
    managed_locked: bool = False
    field_sources: dict[str, str] = field(default_factory=dict)
    effective_download_hosts: tuple[str, ...] = ()
    environment_fingerprint: str = ""
    validation_errors: tuple[str, ...] = ()

    @property
    def is_private(self) -> bool:
        return self.deployment_mode == "private"

    def require_valid(self) -> None:
        """Block runtime consumers while allowing diagnostics to describe invalid input."""
        if self.validation_errors:
            raise GenesisEnvError(
                self.validation_errors[0],
                f"Genesis environment validation failed: {', '.join(self.validation_errors)}",
            )

    def to_diagnostic_dict(self) -> dict[str, Any]:
        """Serialize full non-secret state for diagnostics and contract parity tests."""
        return {
            "schema_version": self.schema_version,
            "environment_name": self.environment_name,
            "deployment_mode": self.deployment_mode,
            "base_url": self.base_url,
            "client_id": self.client_id,
            "scopes": self.scopes,
            "config_locked": self.config_locked,
            "http_timeout_seconds": self.http_timeout_seconds,
            "endpoints": self.endpoints.to_dict(),
            "network": self.network.to_dict(),
            "hub": self.hub.to_dict(),
            "has_packaged_env": self.has_packaged_env,
            "has_local_overrides": self.has_local_overrides,
            "managed_locked": self.managed_locked,
            "field_sources": dict(self.field_sources),
            "effective_download_hosts": list(self.effective_download_hosts),
            "environment_fingerprint": self.environment_fingerprint,
            "validation_errors": list(self.validation_errors),
        }


def compute_environment_fingerprint(
    *,
    deployment_mode: str,
    auth_issuer: str,
    platform_base_url: str,
    hub_base_url: str,
    client_id: str,
) -> str:
    """Compute a stable 16-hex fingerprint identifying the active deployment."""
    payload = json.dumps(
        [
            deployment_mode,
            auth_issuer,
            platform_base_url,
            hub_base_url,
            client_id,
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]
