"""C7-aligned capability and tenant limit policy provider abstraction."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Protocol

from jiuwenswarm.genesis_workbench.models import utc_now_iso

ALL_CAPABILITY_KEYS: tuple[str, ...] = (
    "personal",
    "local_app",
    "flow",
    "share",
    "submit_review",
    "enterprise_dev",
)


@dataclass(frozen=True)
class CapabilityDecision:
    """Single C7 permission decision with optional denial reason code."""

    allowed: bool
    reason_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"allowed": self.allowed, "reason_code": self.reason_code}


@dataclass(frozen=True)
class TenantAssistantLimits:
    """Effective tenant limits aligned with Platform WorkpalAssistPolicy / MemberLimits."""

    share_max_term_days: int | None = 90
    share_max_recipients: int = 20
    package_max_bytes: int = 20 * 1024 * 1024
    storage_bytes_per_user: int | None = 200 * 1024 * 1024
    storage_used_bytes: int = 0
    local_app_host_allowlist: tuple[str, ...] = ()
    local_app_host_denylist: tuple[str, ...] = ()
    allow_personal_models: bool = True
    capability_cache_hours: int = 72

    def to_dict(self) -> dict[str, Any]:
        return {
            "share_max_term_days": self.share_max_term_days,
            "share_max_recipients": self.share_max_recipients,
            "package_max_bytes": self.package_max_bytes,
            "storage_bytes_per_user": self.storage_bytes_per_user,
            "storage_used_bytes": self.storage_used_bytes,
            "local_app_host_allowlist": list(self.local_app_host_allowlist),
            "local_app_host_denylist": list(self.local_app_host_denylist),
            "allow_personal_models": self.allow_personal_models,
            "capability_cache_hours": self.capability_cache_hours,
        }


@dataclass(frozen=True)
class EffectiveCapabilityPolicy:
    """Normalized C7 capability policy consumed by P6 workbench and resolver."""

    schema_version: str = "1.0"
    source: str = "local_unrestricted"  # local_unrestricted | fixture | platform_c7
    authenticated: bool = False
    offline_expired: bool = False
    etag: str | None = None
    issued_at: str = field(default_factory=utc_now_iso)
    expires_at: str | None = None
    capabilities: dict[str, CapabilityDecision] = field(default_factory=dict)
    limits: TenantAssistantLimits = field(default_factory=TenantAssistantLimits)

    def allows(self, key: str) -> bool:
        """Return True iff the requested capability is granted and not degraded by offline expiry."""
        decision = self.capabilities.get(key)
        if decision is None or not decision.allowed:
            return False
        if self.offline_expired and key in {"personal", "local_app", "flow", "share", "submit_review", "enterprise_dev"}:
            return False
        return True

    def denial_reason(self, key: str) -> str | None:
        """Return stable reason_code explaining why a capability is unavailable."""
        if self.offline_expired:
            return "OFFLINE_CACHE_EXPIRED"
        decision = self.capabilities.get(key)
        if decision is None:
            return "PERMISSION_DENIED"
        return None if decision.allowed else (decision.reason_code or "PERMISSION_DENIED")

    def to_dict(self) -> dict[str, Any]:
        eff_caps: dict[str, dict[str, Any]] = {}
        for key in ALL_CAPABILITY_KEYS:
            allowed = self.allows(key)
            eff_caps[key] = {
                "allowed": allowed,
                "reason_code": None if allowed else self.denial_reason(key),
            }
        return {
            "schema_version": self.schema_version,
            "source": self.source,
            "authenticated": self.authenticated,
            "offline_expired": self.offline_expired,
            "etag": self.etag,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "capabilities": eff_caps,
            "limits": self.limits.to_dict(),
        }


class CapabilityPolicyProvider(Protocol):
    """Abstract provider decoupling P6 local governance from P7 Platform C7 HTTP transport."""

    def get_effective_policy(self, owner_key: str) -> EffectiveCapabilityPolicy:
        """Return effective C7 capabilities and tenant limits for the given owner."""


class LocalUnrestrictedPolicy:
    """Default policy when running WorkPal standalone without enterprise sign-in."""

    def get_effective_policy(self, owner_key: str) -> EffectiveCapabilityPolicy:
        _ = owner_key
        return EffectiveCapabilityPolicy(
            source="local_unrestricted",
            authenticated=False,
            offline_expired=False,
            capabilities={
                "personal": CapabilityDecision(True),
                "local_app": CapabilityDecision(True),
                "flow": CapabilityDecision(True),
                "share": CapabilityDecision(False, "ENTERPRISE_LOGIN_REQUIRED"),
                "submit_review": CapabilityDecision(False, "ENTERPRISE_LOGIN_REQUIRED"),
                "enterprise_dev": CapabilityDecision(False, "ENTERPRISE_LOGIN_REQUIRED"),
            },
        )


def parse_c7_policy_payload(
    payload: dict[str, Any],
    *,
    source: str = "fixture",
    now: datetime | None = None,
) -> EffectiveCapabilityPolicy:
    """Parse a C7 JSON document into EffectiveCapabilityPolicy with offline expiry check."""
    current = now if now is not None else datetime.now(timezone.utc)
    expires_raw = payload.get("expires_at")
    offline_expired = False
    if isinstance(expires_raw, str) and expires_raw.strip():
        try:
            exp_dt = datetime.fromisoformat(expires_raw.replace("Z", "+00:00"))
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
            offline_expired = current >= exp_dt
        except ValueError:
            offline_expired = True

    raw_caps = payload.get("capabilities") if isinstance(payload.get("capabilities"), dict) else {}
    # Share, submit_review, and flow depend on personal or enterprise_dev base capability.
    parsed_raw: dict[str, CapabilityDecision] = {}
    for key in ALL_CAPABILITY_KEYS:
        item = raw_caps.get(key)
        if isinstance(item, dict):
            allowed = bool(item.get("allowed", False))
            reason = str(item.get("reason_code") or "").strip() or (None if allowed else "PERMISSION_DENIED")
            parsed_raw[key] = CapabilityDecision(allowed=allowed, reason_code=reason)
        elif isinstance(item, bool):
            parsed_raw[key] = CapabilityDecision(allowed=item, reason_code=None if item else "PERMISSION_DENIED")
        else:
            parsed_raw[key] = CapabilityDecision(allowed=False, reason_code="PERMISSION_DENIED")

    has_author_base = parsed_raw["personal"].allowed or parsed_raw["enterprise_dev"].allowed
    for dependent in ("flow", "share", "submit_review"):
        if parsed_raw[dependent].allowed and not has_author_base:
            parsed_raw[dependent] = CapabilityDecision(False, "BASE_AUTHOR_PERMISSION_REQUIRED")

    raw_limits = payload.get("limits") if isinstance(payload.get("limits"), dict) else {}
    limits = TenantAssistantLimits(
        share_max_term_days=raw_limits.get("share_max_term_days", 90),
        share_max_recipients=int(raw_limits.get("share_max_recipients", 20)),
        package_max_bytes=int(raw_limits.get("package_max_bytes", 20 * 1024 * 1024)),
        storage_bytes_per_user=raw_limits.get("storage_bytes_per_user", 200 * 1024 * 1024),
        storage_used_bytes=int(raw_limits.get("storage_used_bytes", 0) or 0),
        local_app_host_allowlist=tuple(str(x) for x in raw_limits.get("local_app_host_allowlist", [])),
        local_app_host_denylist=tuple(str(x) for x in raw_limits.get("local_app_host_denylist", [])),
        allow_personal_models=bool(raw_limits.get("allow_personal_models", True)),
        capability_cache_hours=int(raw_limits.get("capability_cache_hours", 72)),
    )
    return EffectiveCapabilityPolicy(
        schema_version=str(payload.get("schema_version") or "1.0"),
        source=source,
        authenticated=bool(payload.get("authenticated", True)),
        offline_expired=offline_expired,
        etag=str(payload.get("etag") or "").strip() or None,
        issued_at=str(payload.get("issued_at") or utc_now_iso()),
        expires_at=str(expires_raw) if isinstance(expires_raw, str) else None,
        capabilities=parsed_raw,
        limits=limits,
    )


class FixtureCapabilityPolicy:
    """Deterministic C7 policy provider backed by an in-memory dict or JSON fixture file."""

    def __init__(
        self,
        payload: dict[str, Any] | Path,
        *,
        now_fn: Any = None,
    ) -> None:
        self._payload = payload
        self._now_fn = now_fn

    def get_effective_policy(self, owner_key: str) -> EffectiveCapabilityPolicy:
        _ = owner_key
        if isinstance(self._payload, Path):
            data = json.loads(self._payload.read_text(encoding="utf-8"))
        else:
            data = self._payload
        now = self._now_fn() if callable(self._now_fn) else None
        return parse_c7_policy_payload(data, source="fixture", now=now)
