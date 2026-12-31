"""Protected managed-release configuration for WorkPal governance.

Ordinary builds carry no release config and stay on the original code path
(zero collection, zero audit networking, zero queue). A deployed managed build
provides a read-only ``workpal-governance.json``. Invalid or incomplete managed
configuration fails closed as ``restricted`` and never falls back to ordinary.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

RELEASE_CONFIG_FILENAME = "workpal-governance.json"
RELEASE_CONFIG_ENV = "WORKPAL_GOVERNANCE_RELEASE_CONFIG"
RELEASE_REQUIRED_ENV = "WORKPAL_GOVERNANCE_REQUIRED"
_GENESIS_ENV_FILENAME = "genesis-env.json"

SNAPSHOT_FIELD_NAMES: frozenset[str] = frozenset(
    {
        "platform",
        "target_key",
        "build_no",
        "display_version",
        "native_version",
        "edition",
        "package_type",
        "install_scope",
        "electron_version",
        "python_version",
        "hostname",
        "os_username",
        "os_domain",
        "manufacturer",
        "model",
        "chassis",
        "virtualization",
        "local_ip",
        "interfaces",
        "os_name",
        "os_version",
        "os_build",
        "kernel",
        "distribution",
        "os_arch",
        "process_arch",
        "locale",
        "timezone",
        "cpu_vendor",
        "cpu_model",
        "cpu_arch",
        "sockets",
        "physical_cores",
        "logical_cores",
        "max_mhz",
        "memory_total_bytes",
        "memory_available_bytes",
        "swap_total_bytes",
        "system_disk_total_bytes",
        "system_disk_free_bytes",
        "data_disk_total_bytes",
        "data_disk_free_bytes",
        "same_volume",
        "gpus",
        "displays",
        "asset_tag",
        "serial_number",
        "bios_version",
    }
)
REQUIRED_SNAPSHOT_FIELDS: frozenset[str] = frozenset({"platform", "target_key", "build_no"})
ASSET_FIELD_NAMES: frozenset[str] = frozenset({"asset_tag", "serial_number", "bios_version"})
BUILTIN_STANDARD_ALLOWED_FIELDS: tuple[str, ...] = (
    "platform",
    "target_key",
    "build_no",
    "display_version",
    "native_version",
    "edition",
    "package_type",
    "install_scope",
    "electron_version",
    "python_version",
    "hostname",
    "os_username",
    "os_domain",
    "manufacturer",
    "model",
    "chassis",
    "virtualization",
    "local_ip",
    "interfaces",
    "os_name",
    "os_version",
    "os_build",
    "kernel",
    "distribution",
    "os_arch",
    "process_arch",
    "locale",
    "timezone",
    "cpu_vendor",
    "cpu_model",
    "cpu_arch",
    "sockets",
    "physical_cores",
    "logical_cores",
    "max_mhz",
    "memory_total_bytes",
    "memory_available_bytes",
    "swap_total_bytes",
    "system_disk_total_bytes",
    "system_disk_free_bytes",
    "data_disk_total_bytes",
    "data_disk_free_bytes",
    "same_volume",
    "gpus",
    "displays",
)
BUILTIN_ASSET_ALLOWED_FIELDS: tuple[str, ...] = BUILTIN_STANDARD_ALLOWED_FIELDS + (
    "asset_tag",
    "serial_number",
    "bios_version",
)
NESTED_FIELD_MODELS: dict[str, frozenset[str]] = {
    "interfaces": frozenset({"type", "up", "speed_mbps", "addresses", "mac"}),
    "gpus": frozenset({"vendor", "model", "driver_version", "vram_bytes"}),
    "displays": frozenset({"width_px", "height_px", "scale_percent", "primary"}),
}
_FIELD_PATH_RE = re.compile(r"^[a-z][a-z0-9_]*(\[\]\.[a-z][a-z0-9_]*)?$")
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


@dataclass(frozen=True)
class LoginProfileConfig:
    profile_revision: int
    allowed_fields: tuple[str, ...]
    asset_fields_enabled: bool = False
    max_first_report_delay_s: int = 300
    clock_skew_tolerance_s: int = 300
    login_validity_s: int = 28800
    dedup_window_s: int = 86400

    def allows(self, field: str) -> bool:
        return field in self.allowed_fields

    def to_missing_paths(self) -> tuple[str, ...]:
        paths: list[str] = []
        for field in self.allowed_fields:
            nested = NESTED_FIELD_MODELS.get(field)
            if nested:
                paths.extend(f"{field}[].{sub}" for sub in sorted(nested))
            else:
                paths.append(field)
        return tuple(paths)


@dataclass(frozen=True)
class GovernanceReleaseConfig:
    """Resolved governance release configuration."""

    managed: bool = False
    restricted: bool = False
    error_code: str = ""
    deployment_id: str = ""
    platform_base_url: str = ""
    auth_issuer: str = ""
    client_id: str = ""
    tenant_ids: tuple[str, ...] = ()
    login_profile: LoginProfileConfig | None = None
    notice: dict[str, str] | None = None
    source_path: str = ""
    task_wait_timeout_s: float = 2.0
    health_interval_s: float = 1800.0
    workspace_space: str = "org"
    # Optional recovery helper toggle; mandatory task review checks never bypass.
    task_recovery_enabled: bool = True

    def tenant_allowed(self, tenant_id: str) -> bool:
        return bool(tenant_id) and tenant_id.lower() in {item.lower() for item in self.tenant_ids}


_LOCAL_OVERRIDES_ALLOWED = False
_CACHE_LOCK = threading.RLock()
_CACHE: dict[str, Any] = {"key": None, "config": None}


def _parse_bool(value: Any, *, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    return default


def _parse_positive_int(value: Any, *, default: int, maximum: int = 9007199254740991) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    if value < 1 or value > maximum:
        return default
    return value


def _valid_url(value: Any, *, allow_empty: bool = True) -> str | None:
    if value is None:
        return "" if allow_empty else None
    if not isinstance(value, str):
        return None
    trimmed = value.strip().rstrip("/")
    if not trimmed:
        return "" if allow_empty else None
    parsed = urlsplit(trimmed)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    return trimmed


def validate_allowed_fields(raw: Any, *, asset_fields_enabled: bool) -> tuple[str, ...]:
    if not isinstance(raw, list) or len(raw) < 3 or len(raw) > 64:
        raise ValueError("LOGIN_PROFILE_FIELDS_INVALID")
    names = [str(item).strip() for item in raw if isinstance(item, str) and item.strip()]
    if len(names) != len(raw):
        raise ValueError("LOGIN_PROFILE_FIELDS_INVALID")
    unique = tuple(dict.fromkeys(names))
    if set(unique) - SNAPSHOT_FIELD_NAMES:
        raise ValueError("LOGIN_PROFILE_FIELDS_UNKNOWN")
    if REQUIRED_SNAPSHOT_FIELDS - set(unique):
        raise ValueError("LOGIN_PROFILE_FIELDS_REQUIRED")
    if not asset_fields_enabled and set(unique) & ASSET_FIELD_NAMES:
        raise ValueError("LOGIN_PROFILE_ASSET_FIELDS_FORBIDDEN")
    return unique


def validate_missing_paths(profile: LoginProfileConfig, paths: list[dict[str, Any]]) -> bool:
    """Validate local missing entries before sealing the login package."""
    seen: set[str] = set()
    for item in paths:
        if not isinstance(item, dict):
            return False
        field = item.get("field")
        reason = item.get("reason")
        if not isinstance(field, str) or not _FIELD_PATH_RE.match(field) or len(field) > 64:
            return False
        if reason not in {"unsupported", "denied", "timeout", "unavailable", "truncated"}:
            return False
        if field in seen:
            return False
        seen.add(field)
        if "[]." in field:
            parent, _, sub = field.partition("[].")
            if parent not in NESTED_FIELD_MODELS or sub not in NESTED_FIELD_MODELS[parent]:
                return False
            if parent not in profile.allowed_fields:
                return False
            if parent == "interfaces" and sub == "mac" and not profile.asset_fields_enabled:
                return False
        elif field not in profile.allowed_fields:
            return False
    return True


def _parse_login_profile(raw: Any) -> LoginProfileConfig:
    if not isinstance(raw, dict):
        raise ValueError("LOGIN_PROFILE_MISSING")
    revision = _parse_positive_int(raw.get("profile_revision"), default=-1)
    if revision < 0:
        raise ValueError("LOGIN_PROFILE_REVISION_INVALID")
    asset_enabled = _parse_bool(raw.get("asset_fields_enabled"), default=False)
    allowed = validate_allowed_fields(raw.get("allowed_fields"), asset_fields_enabled=asset_enabled)
    max_delay = _parse_positive_int(raw.get("max_first_report_delay_s"), default=300)
    skew = _parse_positive_int(raw.get("clock_skew_tolerance_s"), default=300)
    validity = _parse_positive_int(raw.get("login_validity_s"), default=28800)
    dedup = _parse_positive_int(raw.get("dedup_window_s"), default=86400)
    return LoginProfileConfig(
        profile_revision=revision,
        allowed_fields=allowed,
        asset_fields_enabled=asset_enabled,
        max_first_report_delay_s=max_delay,
        clock_skew_tolerance_s=skew,
        login_validity_s=validity,
        dedup_window_s=dedup,
    )


def default_login_profile(*, asset_fields_enabled: bool = False, profile_revision: int = 1) -> LoginProfileConfig:
    """Return built-in standard or asset login profile without requiring hand-written JSON."""
    return LoginProfileConfig(
        profile_revision=max(1, int(profile_revision)),
        allowed_fields=BUILTIN_ASSET_ALLOWED_FIELDS if asset_fields_enabled else BUILTIN_STANDARD_ALLOWED_FIELDS,
        asset_fields_enabled=bool(asset_fields_enabled),
    )


def _parse_release(raw: dict[str, Any], *, source_path: str) -> GovernanceReleaseConfig:
    if raw.get("schema_version") != 1:
        raise ValueError("RELEASE_SCHEMA_UNSUPPORTED")
    managed = _parse_bool(raw.get("managed"), default=False)
    if not managed:
        return GovernanceReleaseConfig(managed=False, source_path=source_path)
    deployment_id = str(raw.get("deployment_id") or "").strip()
    if not _UUID_RE.match(deployment_id):
        raise ValueError("DEPLOYMENT_ID_INVALID")
    tenant_ids_raw = raw.get("tenant_ids") if raw.get("tenant_ids") is not None else raw.get("allowed_tenant_ids")
    if not isinstance(tenant_ids_raw, list) or not tenant_ids_raw:
        raise ValueError("TENANT_IDS_REQUIRED")
    tenant_ids = tuple(str(item).strip() for item in tenant_ids_raw if isinstance(item, str) and item.strip())
    if not tenant_ids or any(not _UUID_RE.match(item) for item in tenant_ids):
        raise ValueError("TENANT_IDS_INVALID")
    profile = _parse_login_profile(raw.get("login_profile")) if raw.get("login_profile") is not None else default_login_profile()
    platform_url = _valid_url(raw.get("platform_base_url"))
    if platform_url is None:
        raise ValueError("PLATFORM_URL_INVALID")
    auth_issuer = _valid_url(raw.get("auth_issuer"))
    if auth_issuer is None:
        raise ValueError("AUTH_ISSUER_INVALID")
    client_id = str(raw.get("client_id") or "").strip()
    notice_raw = raw.get("notice") if raw.get("notice") is not None else raw.get("prelogin_notice")
    notice: dict[str, str] | None = None
    if notice_raw is not None:
        if not isinstance(notice_raw, dict):
            raise ValueError("NOTICE_INVALID")
        notice = {str(k): str(v).strip() for k, v in notice_raw.items() if isinstance(k, str) and isinstance(v, str)}
        for required in ("purpose", "collected_scope", "recipients", "rights_channel"):
            if not notice.get(required):
                raise ValueError("NOTICE_INCOMPLETE")
    workspace_space = str(raw.get("workspace_space") or "org").strip() or "org"
    return GovernanceReleaseConfig(
        managed=True,
        deployment_id=deployment_id,
        platform_base_url=platform_url,
        auth_issuer=auth_issuer,
        client_id=client_id,
        tenant_ids=tenant_ids,
        login_profile=profile,
        notice=notice,
        source_path=source_path,
        workspace_space=workspace_space,
        task_recovery_enabled=_parse_bool(raw.get("task_recovery_enabled"), default=True),
    )


def _discover_embedded_governance_in_env() -> tuple[Path, dict[str, Any]] | None:
    """Read optional Track B `governance` block embedded inside `genesis-env.json`."""
    candidates: list[Path] = []
    env_cfg = os.environ.get("GENESIS_ENV_CONFIG_PATH", "").strip()
    if env_cfg:
        candidates.append(Path(env_cfg))
    try:
        from jiuwenswarm.genesis_auth.config import discover_packaged_env_path

        packaged = discover_packaged_env_path()
        if packaged is not None and packaged not in candidates:
            candidates.append(packaged)
    except Exception:  # noqa: BLE001
        pass
    for candidate in candidates:
        try:
            if not candidate.is_file():
                continue
            parsed = json.loads(candidate.read_text(encoding="utf-8-sig"))
        except Exception:  # noqa: BLE001
            continue
        if isinstance(parsed, dict) and isinstance(parsed.get("governance"), dict):
            gov = parsed["governance"]
            if _parse_bool(gov.get("required"), default=False):
                return candidate, gov
    return None


def _installed_package_requires_managed() -> bool:
    """Check independent trusted release indicators so missing config fails closed on managed builds."""
    req_env = os.environ.get(RELEASE_REQUIRED_ENV, "").strip().lower()
    if req_env in ("1", "true", "yes", "on"):
        return True
    try:
        from jiuwenswarm.genesis_updates.identity import load_installed_identity

        identity = load_installed_identity()
        if identity is not None and getattr(identity, "status", "") == "verified":
            if bool(getattr(identity, "managed_release", False)):
                return True
            edition = str(getattr(identity, "edition", "") or "").strip().lower()
            if edition in ("managed", "enterprise_managed", "gov_managed"):
                return True
            target_key = str(getattr(identity, "target_key", "") or "").strip().lower()
            if target_key.startswith("wp-managed-") or target_key.startswith("wp-gov-"):
                return True
    except Exception:  # noqa: BLE001
        pass
    return False


def _candidate_paths() -> list[Path]:
    explicit = os.environ.get(RELEASE_CONFIG_ENV, "").strip()
    if explicit:
        return [Path(explicit)]
    candidates: list[Path] = []
    env_cfg = os.environ.get("GENESIS_ENV_CONFIG_PATH", "").strip()
    if env_cfg:
        candidates.append(Path(env_cfg).parent / RELEASE_CONFIG_FILENAME)
    try:
        from jiuwenswarm.genesis_auth.config import discover_packaged_env_path

        packaged = discover_packaged_env_path()
        if packaged is not None:
            sibling = packaged.parent / RELEASE_CONFIG_FILENAME
            if sibling not in candidates:
                candidates.append(sibling)
    except Exception:  # noqa: BLE001
        pass
    try:
        resources = Path(__file__).resolve().parents[1] / "resources" / RELEASE_CONFIG_FILENAME
        if resources not in candidates:
            candidates.append(resources)
    except Exception:  # noqa: BLE001
        pass
    return candidates


def load_release_config(*, refresh: bool = False) -> GovernanceReleaseConfig:
    """Resolve the managed-release configuration; fail closed on invalid managed config."""
    candidates = _candidate_paths()
    required_flag = os.environ.get(RELEASE_REQUIRED_ENV, "").strip().lower()
    cache_key = (required_flag, tuple(str(item) for item in candidates))
    with _CACHE_LOCK:
        if not refresh and _CACHE["key"] == cache_key and _CACHE["config"] is not None:
            return _CACHE["config"]
        config: GovernanceReleaseConfig
        explicit = os.environ.get(RELEASE_CONFIG_ENV, "").strip()
        chosen: Path | None = None
        for candidate in candidates:
            try:
                if candidate.is_file():
                    chosen = candidate
                    break
            except OSError:
                continue
        if chosen is None:
            embedded = _discover_embedded_governance_in_env() if not explicit else None
            if embedded is not None:
                env_path, gov_raw = embedded
                try:
                    adapted = {
                        "schema_version": 1,
                        "managed": True,
                        "deployment_id": gov_raw.get("deployment_id"),
                        "tenant_ids": gov_raw.get("allowed_tenant_ids") or gov_raw.get("tenant_ids"),
                        "notice": gov_raw.get("prelogin_notice") or gov_raw.get("notice"),
                        "login_profile": gov_raw.get("login_profile"),
                        "workspace_space": gov_raw.get("workspace_space"),
                        "task_recovery_enabled": gov_raw.get("task_recovery_enabled", True),
                    }
                    config = _parse_release(adapted, source_path=str(env_path))
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Embedded governance block in genesis-env.json rejected: %s", exc)
                    code = str(exc) if isinstance(exc, ValueError) else "RELEASE_CONFIG_UNREADABLE"
                    config = GovernanceReleaseConfig(
                        managed=True,
                        restricted=True,
                        error_code=code,
                        source_path=str(env_path),
                    )
            elif explicit or _installed_package_requires_managed():
                config = GovernanceReleaseConfig(
                    managed=True,
                    restricted=True,
                    error_code="RELEASE_CONFIG_MISSING",
                    source_path=explicit,
                )
            else:
                config = GovernanceReleaseConfig(managed=False)
        else:
            try:
                raw = json.loads(chosen.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    raise ValueError("RELEASE_CONFIG_NOT_OBJECT")
                config = _parse_release(raw, source_path=str(chosen))
            except Exception as exc:  # noqa: BLE001
                logger.warning("Managed governance release config rejected: %s", exc)
                code = str(exc) if isinstance(exc, ValueError) else "RELEASE_CONFIG_UNREADABLE"
                config = GovernanceReleaseConfig(
                    managed=True,
                    restricted=True,
                    error_code=code,
                    source_path=str(chosen),
                )
        _CACHE["key"] = cache_key
        _CACHE["config"] = config
        return config


_SESSION_MODE_CACHE: dict[str, Any] = {
    "path": "",
    "mtime_ns": -1,
    "active": False,
    "mode": "",
    "deployment_id": "",
    "login_ref": "",
    "user_sub": "",
}


def reset_release_config_cache() -> None:
    with _CACHE_LOCK:
        _CACHE["key"] = None
        _CACHE["config"] = None
        _SESSION_MODE_CACHE["path"] = ""
        _SESSION_MODE_CACHE["mtime_ns"] = -1
        _SESSION_MODE_CACHE["active"] = False
        _SESSION_MODE_CACHE["mode"] = ""
        _SESSION_MODE_CACHE["deployment_id"] = ""
        _SESSION_MODE_CACHE["login_ref"] = ""
        _SESSION_MODE_CACHE["user_sub"] = ""


def is_locked_managed_release() -> bool:
    """Return True when static Track B release lock (workpal-governance.json or genesis-env.json) is active."""
    cfg = load_release_config()
    return cfg.managed


def is_managed_release() -> bool:
    return is_locked_managed_release()


def _read_session_governance_meta() -> tuple[bool, str, str, str, str]:
    """Read non-secret governance metadata from genesis_session.json with mtime caching."""
    try:
        from jiuwenswarm.genesis_auth.store import get_genesis_session_path

        path = get_genesis_session_path()
    except Exception:  # noqa: BLE001
        return False, "", "", "", ""
    try:
        st = path.stat()
    except OSError:
        with _CACHE_LOCK:
            _SESSION_MODE_CACHE["path"] = str(path)
            _SESSION_MODE_CACHE["mtime_ns"] = -1
            _SESSION_MODE_CACHE["active"] = False
            _SESSION_MODE_CACHE["mode"] = ""
            _SESSION_MODE_CACHE["deployment_id"] = ""
            _SESSION_MODE_CACHE["login_ref"] = ""
            _SESSION_MODE_CACHE["user_sub"] = ""
        return False, "", "", "", ""
    path_str = str(path)
    mtime_ns = st.st_mtime_ns
    with _CACHE_LOCK:
        if _SESSION_MODE_CACHE["path"] == path_str and _SESSION_MODE_CACHE["mtime_ns"] == mtime_ns:
            return (
                bool(_SESSION_MODE_CACHE["active"]),
                str(_SESSION_MODE_CACHE["mode"] or ""),
                str(_SESSION_MODE_CACHE["deployment_id"] or ""),
                str(_SESSION_MODE_CACHE["login_ref"] or ""),
                str(_SESSION_MODE_CACHE["user_sub"] or ""),
            )
    active = False
    mode = ""
    deployment_id = ""
    login_ref = ""
    user_sub = ""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            mode = str(raw.get("governance_session_mode") or "").strip().lower()
            active = mode in ("verifying", "managed")
            deployment_id = str(raw.get("governance_deployment_id") or "").strip()
            login_ref = str(raw.get("governance_login_ref") or "").strip()
            raw_user = raw.get("user")
            if isinstance(raw_user, dict):
                user_sub = str(raw_user.get("sub") or "").strip()
    except Exception:  # noqa: BLE001
        active = False
        mode = ""
        deployment_id = ""
        login_ref = ""
        user_sub = ""
    with _CACHE_LOCK:
        _SESSION_MODE_CACHE["path"] = path_str
        _SESSION_MODE_CACHE["mtime_ns"] = mtime_ns
        _SESSION_MODE_CACHE["active"] = active
        _SESSION_MODE_CACHE["mode"] = mode
        _SESSION_MODE_CACHE["deployment_id"] = deployment_id
        _SESSION_MODE_CACHE["login_ref"] = login_ref
        _SESSION_MODE_CACHE["user_sub"] = user_sub
    return active, mode, deployment_id, login_ref, user_sub


def read_session_governance_binding(*, expected_user_sub: str = "") -> tuple[str, str]:
    """Return ``(governance_deployment_id, governance_login_ref)`` for the active session on disk."""
    _, _, deployment_id, login_ref, user_sub = _read_session_governance_meta()
    if expected_user_sub and user_sub and expected_user_sub != user_sub:
        return "", ""
    return deployment_id, login_ref


def _session_governance_active() -> bool:
    """Fast cross-process check of Track A session-driven governance mode without decrypting tokens."""
    active, _, _, _, _ = _read_session_governance_meta()
    return active


def is_governance_active() -> bool:
    """Return True when static Track B lock OR Track A dynamic session governance is active."""
    return is_locked_managed_release() or _session_governance_active()


def managed_login_block_reason() -> str:
    """Return a stable reason when managed login must be blocked, otherwise ''."""
    cfg = load_release_config()
    if not cfg.managed:
        return ""
    if cfg.restricted:
        return cfg.error_code or "GOVERNANCE_RESTRICTED"
    try:
        from jiuwenswarm.genesis_auth.config import load_genesis_auth_config

        auth_cfg = load_genesis_auth_config()
    except Exception:  # noqa: BLE001
        return "MANAGED_TARGET_MISMATCH"
    if cfg.auth_issuer and auth_cfg.auth_issuer.rstrip("/") != cfg.auth_issuer.rstrip("/"):
        return "MANAGED_TARGET_MISMATCH"
    if cfg.client_id and auth_cfg.client_id != cfg.client_id:
        return "MANAGED_TARGET_MISMATCH"
    if cfg.platform_base_url and auth_cfg.platform_base_url.rstrip("/") != cfg.platform_base_url.rstrip("/"):
        return "MANAGED_TARGET_MISMATCH"
    return ""


def missing_path_allowed(field: str, profile: LoginProfileConfig) -> bool:
    if "[]." in field:
        parent, _, sub = field.partition("[].")
        if parent not in NESTED_FIELD_MODELS or sub not in NESTED_FIELD_MODELS[parent]:
            return False
        if parent not in profile.allowed_fields:
            return False
        if parent == "interfaces" and sub == "mac" and not profile.asset_fields_enabled:
            return False
        return True
    return field in profile.allowed_fields
