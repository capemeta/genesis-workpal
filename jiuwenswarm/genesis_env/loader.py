"""Layered resolver and bootstrap cache for the unified Genesis environment contract.

Resolution priority (lowest to highest):
- Layer 0: Code defaults (standard mode only; private mode has no public hub fallback)
- Layer 0.5: Cached Platform bootstrap topology (GET ${base_url}/api/v1/workpal/bootstrap)
  only supplies same-origin relative paths and never relaxes local security bounds
- Layer 1: Packaged read-only genesis-env.json (v1 and v2 compatible)
- Layer 2: Deployment environment variables (GENESIS_BASE_URL, GENESIS_DEPLOYMENT_MODE,
  GENESIS_*, and compatible TEAM_SKILLS_HUB_* when not marked as derived compat output)
- Layer 3: Local sparse developer overrides (<root>/auth/genesis_config.json),
  ignored whenever config_locked or managed release lock is active
- Final Guard: Managed release (workpal-governance.json with managed=true) forces
  config_locked=true and ignores Layer 2/3 endpoint overrides
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import ssl
import sys
import tempfile
import threading
from typing import Any, Mapping
from urllib.parse import urlsplit

from jiuwenswarm.genesis_env.schema import (
    BLOCKED_PUBLIC_HUB_HOSTS,
    LOOPBACK_HOSTS,
    DEFAULT_ADMIN_WEB_URL,
    DEFAULT_ASSISTANT_WEB_URL,
    DEFAULT_AUTH_ISSUER,
    DEFAULT_BROWSER_HOME_PRIVATE_FALLBACK,
    DEFAULT_BROWSER_HOME_STANDARD,
    DEFAULT_CLIENT_ID,
    DEFAULT_HTTP_TIMEOUT_SECONDS,
    DEFAULT_PLATFORM_BASE_URL,
    DEFAULT_PORTAL_WEB_URL,
    DEFAULT_SCOPES,
    DEFAULT_STUDIO_WEB_URL,
    EDITABLE_ENV_FIELDS,
    GENESIS_COMPAT_ENV_DERIVED_ENV,
    GENESIS_ENV_CONFIG_FILENAME,
    GENESIS_ENV_CONFIG_PATH_ENV,
    LEGACY_HUB_SOURCE_ID,
    LEGACY_PUBLIC_DOWNLOAD_HOSTS,
    PRIVATE_HUB_SOURCE_ID,
    PUBLIC_HUB_DEFAULT_BASE_URL,
    CaBundleMode,
    DeploymentMode,
    GenesisEndpoints,
    GenesisEnvironment,
    GenesisHubPolicy,
    GenesisNetworkPolicy,
    compute_environment_fingerprint,
    normalize_client_id,
)

logger = logging.getLogger(__name__)

_TRUE_VALUES = frozenset({"1", "true", "yes", "on", "enabled"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off", "disabled"})
_LEGACY_V1_ENDPOINT_KEYS: tuple[str, ...] = (
    "auth_issuer",
    "platform_base_url",
    "admin_web_url",
    "studio_web_url",
    "assistant_web_url",
    "portal_web_url",
    "redirect_uri",
)
_OPTIONAL_EMPTY_ENDPOINTS = frozenset(
    {
        "platform_base_url",
        "admin_web_url",
        "studio_web_url",
        "assistant_web_url",
        "portal_web_url",
        "update_api_base_url",
        "update_portal_url",
        "update_apt_source_uri",
        "browser_home_url",
        "redirect_uri",
    },
)
_CACHE_LOCK = threading.RLock()
_CACHE_ENTRY: dict[str, Any] = {"key": None, "env": None}


def _parse_optional_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _TRUE_VALUES:
            return True
        if normalized in _FALSE_VALUES:
            return False
    return None


def _has_unsafe_chars(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text) or "\\" in text


def validate_ca_pem(content: str) -> None:
    """Parse the enterprise trust bundle before any client starts."""
    ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=content)


def try_normalize_http_url(
    value: Any,
    *,
    allow_empty: bool = False,
    allow_about_blank: bool = False,
) -> str | None:
    """Validate and normalize an HTTP(S) URL; returns None if malformed."""
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    if not trimmed:
        return "" if allow_empty else None
    if allow_about_blank and trimmed == "about:blank":
        return "about:blank"
    if _has_unsafe_chars(trimmed):
        return None
    cleaned = trimmed.rstrip("/")
    try:
        parsed = urlsplit(cleaned)
        if not parsed.hostname or parsed.port == 0:
            return None
    except ValueError:
        return None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        return None
    return cleaned


def try_normalize_base_url(value: Any) -> str | None:
    """Normalize a deployment base_url (HTTP/HTTPS, optional port/path, no query/creds)."""
    return try_normalize_http_url(value, allow_empty=True)


def _normalize_host_rule(raw: str) -> str:
    text = str(raw or "").strip().lower()
    if not text or _has_unsafe_chars(text) or "/" in text or " " in text:
        return ""
    if ":" in text and not text.startswith("["):
        # Strip accidental port suffixes; downloader matches hostnames only.
        text = text.split(":", 1)[0].strip()
    return text


def is_upstream_host(host: str) -> bool:
    """Identify upstream service domains, including regional OBS and wildcard rules."""
    normalized = host.lower().strip(".").removeprefix("*.")
    if normalized == "119.8.233.112":
        return True
    return any(
        normalized == suffix or normalized.endswith("." + suffix)
        for suffix in ("openjiuwen.com", "myhuaweicloud.com", "huaweicloud.com", "cloud.huawei.com", "modelarts-maas.com")
    )


def _extract_hostname(url: str) -> str:
    if not url or url == "about:blank":
        return ""
    try:
        parsed = urlsplit(url)
        return (parsed.hostname or "").strip().lower()
    except ValueError:
        return ""


def _origin_of(url: str) -> tuple[str, str, int] | None:
    if not url or url == "about:blank":
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    host = parsed.hostname.lower()
    if host in {"localhost", "::1"}:
        host = "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return (parsed.scheme, host, port)


def _join_base_path(base_url: str, relative_path: str) -> str:
    base = base_url.rstrip("/")
    rel = relative_path.strip()
    if not rel or rel == "/":
        return base
    if not rel.startswith("/"):
        rel = "/" + rel
    return f"{base}{rel}".rstrip("/")


def _resolve_bootstrap_endpoint(
    raw_value: Any,
    *,
    base_url: str,
    allow_empty: bool = False,
) -> str | None:
    """Resolve a bootstrap endpoint strictly within same-origin bounds."""
    if raw_value is None:
        return None
    if not isinstance(raw_value, str):
        return None
    trimmed = raw_value.strip()
    if not trimmed:
        return "" if allow_empty else None
    if _has_unsafe_chars(trimmed):
        return None
    if trimmed.startswith("/"):
        if trimmed.startswith("//") or "?" in trimmed or "#" in trimmed:
            return None
        if not base_url:
            return None
        return _join_base_path(base_url, trimmed)
    normalized = try_normalize_http_url(trimmed, allow_empty=False)
    if normalized is None or not base_url:
        return None
    # Reject cross-origin absolute URLs from bootstrap to prevent token/traffic hijacking.
    if _origin_of(normalized) != _origin_of(base_url):
        logger.warning("Ignoring cross-origin bootstrap endpoint: %s", normalized)
        return None
    return normalized


def _get_workspace_dir(env_map: Mapping[str, str]) -> Path:
    data_dir = (env_map.get("JIUWENSWARM_DATA_DIR") or "").strip()
    if data_dir:
        return Path(data_dir).expanduser()
    home_dir = (env_map.get("JIUWENSWARM_HOME") or "").strip()
    base_home = Path(home_dir).expanduser() if home_dir else Path.home()
    return base_home / ".jiuwenswarm"


def get_local_overrides_path(env_map: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env_map is None else env_map
    return _get_workspace_dir(source) / "auth" / "genesis_config.json"


def get_bootstrap_cache_path(base_url: str, env_map: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env_map is None else env_map
    digest = hashlib.sha256(base_url.strip().rstrip("/").encode("utf-8")).hexdigest()[:12]
    return _get_workspace_dir(source) / "runtime" / f"bootstrap-{digest}.json"


def discover_packaged_env_path(
    env_map: Mapping[str, str] | None = None,
    *,
    resource_root: Path | None = None,
) -> tuple[Path | None, str]:
    """Locate packaged genesis-env.json using the canonical 4-level lookup order.

    Returns:
        (path, explicit_missing_path) where explicit_missing_path is non-empty when
        GENESIS_ENV_CONFIG_PATH was set to a nonexistent file.
    """
    source = os.environ if env_map is None else env_map
    explicit = str(source.get(GENESIS_ENV_CONFIG_PATH_ENV, "")).strip()
    if explicit:
        candidate = Path(explicit)
        if candidate.is_file():
            return candidate, ""
        logger.warning("Configured %s does not exist: %s", GENESIS_ENV_CONFIG_PATH_ENV, explicit)
        return None, explicit

    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.extend(
            [
                exe_dir / GENESIS_ENV_CONFIG_FILENAME,
                exe_dir.parent / "app" / GENESIS_ENV_CONFIG_FILENAME,
                exe_dir.parent / GENESIS_ENV_CONFIG_FILENAME,
            ],
        )

    base_res = resource_root or (Path(__file__).resolve().parents[1] / "resources")
    candidates.append(base_res / GENESIS_ENV_CONFIG_FILENAME)

    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate, ""
            if candidate.with_suffix(".required").is_file():
                return None, str(candidate)
        except OSError:
            continue
    return None, ""


def _read_json_dict(path: Path | None) -> tuple[dict[str, Any], bool, str]:
    if path is None:
        return {}, False, ""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {}, False, f"JSON_PARSE_ERROR:{exc}"
    if not isinstance(raw, dict):
        return {}, False, "JSON_NOT_OBJECT"
    return raw, True, ""


def _detect_managed_release(
    env_map: Mapping[str, str],
    packaged_path: Path | None,
) -> bool:
    """Detect managed release mode without importing heavy governance runtime."""
    req = str(env_map.get("WORKPAL_GOVERNANCE_REQUIRED", "")).strip().lower()
    if req in _TRUE_VALUES:
        return True
    candidates: list[Path] = []
    explicit = str(env_map.get("WORKPAL_GOVERNANCE_RELEASE_CONFIG", "")).strip()
    if explicit:
        candidates.append(Path(explicit))
    else:
        if packaged_path is not None:
            candidates.append(packaged_path.parent / "workpal-governance.json")
        candidates.append(Path(__file__).resolve().parents[1] / "resources" / "workpal-governance.json")
    for path in candidates:
        try:
            if not path.is_file():
                continue
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("managed") is True:
                return True
        except Exception:  # noqa: BLE001
            # Corrupt managed file fails closed as managed.
            if explicit:
                return True
            continue
    if packaged_path is not None and packaged_path.is_file():
        try:
            raw_pkg = json.loads(packaged_path.read_text(encoding="utf-8-sig"))
            gov_block = raw_pkg.get("governance") if isinstance(raw_pkg, dict) else None
            if isinstance(gov_block, dict) and gov_block.get("required") is True:
                return True
        except Exception:  # noqa: BLE001
            pass
    return False


def _extract_packaged_endpoints(raw: Mapping[str, Any]) -> dict[str, Any]:
    endpoints_block = raw.get("endpoints")
    out: dict[str, Any] = {}
    for key in _LEGACY_V1_ENDPOINT_KEYS:
        if key in raw:
            out[key] = raw[key]
    if isinstance(endpoints_block, Mapping):
        for key, value in endpoints_block.items():
            if key in out and out[key] != value:
                logger.warning(
                    "genesis-env.json defines both top-level '%s' and 'endpoints.%s'; preferring endpoints.%s",
                    key,
                    key,
                    key,
                )
            out[key] = value
    return out


def _read_bootstrap_cache(base_url: str, env_map: Mapping[str, str]) -> dict[str, Any]:
    if not base_url:
        return {}
    path = get_bootstrap_cache_path(base_url, env_map)
    if not path.is_file():
        return {}
    data, ok, _ = _read_json_dict(path)
    if not ok or data.get("schema_version") != 1:
        return {}
    return data


def save_bootstrap_cache(
    base_url: str,
    payload: Mapping[str, Any],
    *,
    env_map: Mapping[str, str] | None = None,
) -> Path:
    """Atomically persist a validated Platform /api/v1/workpal/bootstrap snapshot."""
    if not isinstance(payload, Mapping) or payload.get("schema_version") != 1:
        raise ValueError("Invalid WorkPal bootstrap payload")
    path = get_bootstrap_cache_path(base_url, env_map)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(dict(payload), ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix="bootstrap_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    reset_genesis_environment_cache()
    return path


def _parse_compat_derived_state(env_map: Mapping[str, str]) -> tuple[bool, dict[str, str]]:
    """Parse GENESIS_COMPAT_ENV_DERIVED marker.

    Supports both:
    - ``"1"`` / truthy boolean (all compat keys treated as derived, e.g. from Electron)
    - ``"v1:KEY1=sha8,KEY2=sha8"`` (per-key snapshot: a key is treated as derived
      only while its value still matches the derived hash, so explicit runtime/test
      overrides take effect immediately).
    """
    raw = str(env_map.get(GENESIS_COMPAT_ENV_DERIVED_ENV, "")).strip()
    if not raw:
        return False, {}
    if raw.lower() in _TRUE_VALUES:
        return True, {}
    if raw.startswith("v1:"):
        entries: dict[str, str] = {}
        for pair in raw[3:].split(","):
            if "=" in pair:
                key, digest = pair.split("=", 1)
                if key.strip() and digest.strip():
                    entries[key.strip()] = digest.strip()
        return False, entries
    return False, {}


def _is_compat_key_derived(
    env_map: Mapping[str, str],
    key: str,
    *,
    all_derived: bool,
    derived_hashes: Mapping[str, str],
) -> bool:
    if all_derived:
        return True
    expected = derived_hashes.get(key)
    if not expected:
        return False
    current = str(env_map.get(key, ""))
    return hashlib.sha256(current.encode("utf-8")).hexdigest()[:8] == expected


def resolve_genesis_environment(
    *,
    env_map: Mapping[str, str] | None = None,
    packaged_raw: Mapping[str, Any] | None = None,
    packaged_path: Path | None = None,
    local_overrides: Mapping[str, Any] | None = None,
    bootstrap_payload: Mapping[str, Any] | None = None,
    managed_override: bool | None = None,
    resource_root: Path | None = None,
) -> GenesisEnvironment:
    """Resolve the complete effective GenesisEnvironment from all configuration layers."""
    source_env = os.environ if env_map is None else env_map
    all_compat_derived, compat_derived_hashes = _parse_compat_derived_state(source_env)

    def _key_is_derived(key: str) -> bool:
        return _is_compat_key_derived(
            source_env,
            key,
            all_derived=all_compat_derived,
            derived_hashes=compat_derived_hashes,
        )

    validation_errors: list[str] = []

    # Layer 1: Packaged genesis-env.json
    has_packaged = False
    resolved_packaged_path = packaged_path
    explicit_missing = ""
    if packaged_raw is not None:
        raw_packaged = dict(packaged_raw)
        has_packaged = True
    else:
        resolved_packaged_path, explicit_missing = discover_packaged_env_path(
            source_env, resource_root=resource_root,
        )
        if explicit_missing:
            validation_errors.append("GENESIS_ENV_CONFIG_MISSING")
        raw_packaged, has_packaged, parse_err = _read_json_dict(resolved_packaged_path)
        if parse_err:
            validation_errors.append(f"GENESIS_ENV_INVALID:{parse_err}")

    managed_release = (
        managed_override
        if managed_override is not None
        else _detect_managed_release(source_env, resolved_packaged_path)
    )
    # Lock out Layer 2 env overrides only when a packaged genesis-env.json exists
    # as the authoritative managed source of truth.
    managed_locked = bool(managed_release and has_packaged)

    schema_version = 2 if raw_packaged.get("schema_version") == 2 else 1

    # Resolve deployment_mode (Layer 1 -> Layer 2 unless managed_locked)
    raw_mode = str(raw_packaged.get("deployment_mode") or "").strip().lower()
    if raw_mode not in {"", "standard", "private"}:
        validation_errors.append("INVALID_DEPLOYMENT_MODE")
    deployment_mode: DeploymentMode = "private" if raw_mode == "private" else "standard"
    if not managed_locked:
        env_mode = str(source_env.get("GENESIS_DEPLOYMENT_MODE") or "").strip().lower()
        if env_mode and env_mode not in {"standard", "private"}:
            validation_errors.append("INVALID_DEPLOYMENT_MODE")
        if env_mode in {"standard", "private"}:
            deployment_mode = env_mode  # type: ignore[assignment]

    is_private = deployment_mode == "private"

    # Resolve config_locked
    packaged_lock = _parse_optional_bool(raw_packaged.get("config_locked"))
    config_locked = packaged_lock if packaged_lock is not None else is_private
    if not managed_locked:
        env_lock = _parse_optional_bool(source_env.get("GENESIS_AUTH_CONFIG_LOCKED"))
        if env_lock is not None:
            config_locked = env_lock
    if managed_locked:
        config_locked = True

    # Layer 3: Local sparse overrides (only when not locked)
    raw_local: dict[str, Any] = {}
    if not config_locked:
        if local_overrides is not None:
            raw_local = {
                k: v for k, v in local_overrides.items()
                if k in EDITABLE_ENV_FIELDS and isinstance(v, str)
            }
        else:
            local_path = get_local_overrides_path(source_env)
            if local_path.is_file():
                parsed_local, ok_local, _ = _read_json_dict(local_path)
                if ok_local:
                    raw_local = {
                        k: v for k, v in parsed_local.items()
                        if k in EDITABLE_ENV_FIELDS and isinstance(v, str)
                    }

    # Resolve base_url (Layer 1 -> Layer 2 -> Layer 3)
    field_sources: dict[str, str] = {key: "default" for key in EDITABLE_ENV_FIELDS}
    base_url = ""
    if "base_url" in raw_packaged and raw_packaged["base_url"] is not None:
        cleaned_base = try_normalize_base_url(raw_packaged["base_url"])
        if cleaned_base is not None:
            base_url = cleaned_base
            if cleaned_base:
                field_sources["base_url"] = "packaged"
        else:
            validation_errors.append("INVALID_BASE_URL")
    if not managed_locked:
        env_base_raw = str(source_env.get("GENESIS_BASE_URL") or "").strip()
        if env_base_raw:
            cleaned_base = try_normalize_base_url(env_base_raw)
            if cleaned_base:
                base_url = cleaned_base
                field_sources["base_url"] = "env"
            else:
                validation_errors.append("INVALID_ENV_BASE_URL")
    if not config_locked and "base_url" in raw_local:
        cleaned_base = try_normalize_base_url(raw_local["base_url"])
        if cleaned_base is not None:
            base_url = cleaned_base
            if cleaned_base:
                field_sources["base_url"] = "override"

    # Layer 0.5: Bootstrap cache (read-only topology hint bound to base_url origin)
    bootstrap_data = (
        dict(bootstrap_payload)
        if bootstrap_payload is not None
        else _read_bootstrap_cache(base_url, source_env)
    )
    boot_auth = bootstrap_data.get("auth") if isinstance(bootstrap_data.get("auth"), Mapping) else {}
    boot_ep = bootstrap_data.get("endpoints") if isinstance(bootstrap_data.get("endpoints"), Mapping) else {}
    boot_feat = bootstrap_data.get("features") if isinstance(bootstrap_data.get("features"), Mapping) else {}

    # Environment name & timeout
    environment_name = str(boot_auth.get("environment_name") or bootstrap_data.get("environment_name") or "").strip()
    if isinstance(raw_packaged.get("environment_name"), str) and raw_packaged["environment_name"].strip():
        environment_name = raw_packaged["environment_name"].strip()
    if not managed_locked:
        env_name = str(source_env.get("GENESIS_ENV_NAME") or "").strip()
        if env_name:
            environment_name = env_name

    timeout = DEFAULT_HTTP_TIMEOUT_SECONDS
    if "http_timeout_seconds" in raw_packaged:
        try:
            parsed_to = float(raw_packaged["http_timeout_seconds"])
            if 1.0 <= parsed_to <= 60.0:
                timeout = parsed_to
        except (TypeError, ValueError):
            pass
    if not managed_locked:
        raw_to = str(source_env.get("GENESIS_AUTH_HTTP_TIMEOUT") or "").strip()
        if raw_to:
            try:
                parsed_to = float(raw_to)
                if 1.0 <= parsed_to <= 60.0:
                    timeout = parsed_to
            except ValueError:
                pass

    # Client ID & Scopes
    client_id = DEFAULT_CLIENT_ID
    if isinstance(boot_auth.get("client_id"), str) and boot_auth["client_id"].strip():
        client_id = normalize_client_id(boot_auth["client_id"])
        field_sources["client_id"] = "bootstrap"
    if isinstance(raw_packaged.get("client_id"), str) and raw_packaged["client_id"].strip():
        client_id = normalize_client_id(raw_packaged["client_id"])
        field_sources["client_id"] = "packaged"
    if not managed_locked:
        env_cid = str(source_env.get("GENESIS_AUTH_CLIENT_ID") or "").strip()
        if env_cid:
            client_id = normalize_client_id(env_cid)
            field_sources["client_id"] = "env"
    has_local_overrides = False
    if not config_locked and "client_id" in raw_local and raw_local["client_id"].strip():
        client_id = normalize_client_id(raw_local["client_id"])
        field_sources["client_id"] = "override"
        has_local_overrides = True

    scopes = DEFAULT_SCOPES
    if isinstance(boot_auth.get("scopes"), str):
        cleaned_sc = " ".join(boot_auth["scopes"].split())
        if "openid" in cleaned_sc.split():
            scopes = cleaned_sc
            field_sources["scopes"] = "bootstrap"
    if isinstance(raw_packaged.get("scopes"), str):
        cleaned_sc = " ".join(raw_packaged["scopes"].split())
        if "openid" in cleaned_sc.split():
            scopes = cleaned_sc
            field_sources["scopes"] = "packaged"
    if not managed_locked:
        env_sc = " ".join(str(source_env.get("GENESIS_AUTH_SCOPES") or "").split())
        if env_sc and "openid" in env_sc.split():
            scopes = env_sc
            field_sources["scopes"] = "env"
    if not config_locked and "scopes" in raw_local:
        cleaned_sc = " ".join(raw_local["scopes"].split())
        if cleaned_sc and "openid" in cleaned_sc.split():
            scopes = cleaned_sc
            field_sources["scopes"] = "override"
            has_local_overrides = True

    # Collect explicit endpoint overrides from Layer 0.5, Layer 1, Layer 2, Layer 3
    packaged_ep = _extract_packaged_endpoints(raw_packaged)
    explicit_ep: dict[str, str] = {}
    ep_sources: dict[str, str] = {}

    # Layer 0.5 bootstrap endpoints
    bootstrap_map = (
        ("auth_issuer", boot_auth.get("issuer"), False),
        ("hub_base_url", boot_ep.get("hub_gateway_base"), False),
        ("admin_web_url", boot_ep.get("admin_web_url"), True),
        ("studio_web_url", boot_ep.get("studio_web_url"), True),
        ("assistant_web_url", boot_ep.get("assistant_web_url"), True),
        ("portal_web_url", boot_ep.get("portal_web_url"), True),
        ("update_portal_url", boot_ep.get("update_portal_url"), True),
        ("browser_home_url", boot_ep.get("browser_home_url"), True),
    )
    for field_name, raw_val, allow_empty in bootstrap_map:
        resolved = _resolve_bootstrap_endpoint(raw_val, base_url=base_url, allow_empty=allow_empty)
        if resolved is not None:
            explicit_ep[field_name] = resolved
            ep_sources[field_name] = "bootstrap"
    if isinstance(boot_feat.get("apt_source_uri"), str) and boot_feat["apt_source_uri"].strip():
        resolved_apt = _resolve_bootstrap_endpoint(boot_feat["apt_source_uri"], base_url=base_url, allow_empty=True)
        if resolved_apt:
            explicit_ep["update_apt_source_uri"] = resolved_apt
            ep_sources["update_apt_source_uri"] = "bootstrap"

    # Layer 1 packaged endpoints
    for key in (
        "auth_issuer",
        "platform_base_url",
        "hub_base_url",
        "update_api_base_url",
        "admin_web_url",
        "studio_web_url",
        "assistant_web_url",
        "portal_web_url",
        "update_portal_url",
        "update_apt_source_uri",
        "browser_home_url",
        "redirect_uri",
    ):
        if key not in packaged_ep or packaged_ep[key] is None:
            continue
        allow_empty = key in _OPTIONAL_EMPTY_ENDPOINTS
        cleaned = try_normalize_http_url(
            packaged_ep[key],
            allow_empty=allow_empty,
            allow_about_blank=(key == "browser_home_url"),
        )
        if cleaned is not None:
            explicit_ep[key] = cleaned
            ep_sources[key] = "packaged"
        else:
            validation_errors.append(f"INVALID_ENDPOINT:{key}")

    # Layer 2 deployment environment variables (skipped if managed_locked)
    if not managed_locked:
        env_ep_specs = (
            ("GENESIS_AUTH_ISSUER", "auth_issuer", False),
            ("GENESIS_PLATFORM_BASE_URL", "platform_base_url", True),
            ("GENESIS_HUB_BASE_URL", "hub_base_url", False),
            ("GENESIS_ADMIN_WEB_URL", "admin_web_url", True),
            ("GENESIS_STUDIO_WEB_URL", "studio_web_url", True),
            ("GENESIS_ASSISTANT_WEB_URL", "assistant_web_url", True),
            ("GENESIS_PORTAL_WEB_URL", "portal_web_url", True),
            ("GENESIS_AUTH_REDIRECT_URI", "redirect_uri", True),
            ("WORKPAL_UPDATE_API_BASE_URL", "update_api_base_url", True),
            ("WORKPAL_UPDATE_PORTAL_URL", "update_portal_url", True),
            ("WORKPAL_APT_SOURCE_URI", "update_apt_source_uri", True),
            ("GENESIS_BROWSER_HOME_URL", "browser_home_url", True),
        )
        for env_key, field_name, allow_empty in env_ep_specs:
            raw_val = str(source_env.get(env_key) or "").strip()
            if not raw_val:
                continue
            cleaned = try_normalize_http_url(
                raw_val,
                allow_empty=allow_empty,
                allow_about_blank=(field_name == "browser_home_url"),
            )
            if cleaned is not None:
                explicit_ep[field_name] = cleaned
                ep_sources[field_name] = "env"
            else:
                if is_private:
                    validation_errors.append(f"INVALID_ENDPOINT:{field_name}")
                else:
                    logger.warning("Ignoring invalid URL in environment variable %s", env_key)

        # Compatible TEAM_SKILLS_HUB_BASE_URL only when not self-derived compat output
        hub_env_derived = _key_is_derived("TEAM_SKILLS_HUB_BASE_URL")
        if not hub_env_derived and ep_sources.get("hub_base_url") != "env":
            raw_hub_env = str(source_env.get("TEAM_SKILLS_HUB_BASE_URL") or "").strip()
            if raw_hub_env:
                cleaned_hub = try_normalize_http_url(raw_hub_env, allow_empty=False)
                if cleaned_hub is not None:
                    explicit_ep["hub_base_url"] = cleaned_hub
                    ep_sources["hub_base_url"] = "env"
                elif is_private:
                    validation_errors.append("INVALID_ENDPOINT:hub_base_url")

    # Layer 3 local developer overrides
    if not config_locked:
        for key in (
            "auth_issuer",
            "platform_base_url",
            "assistant_web_url",
            "studio_web_url",
            "admin_web_url",
            "portal_web_url",
            "redirect_uri",
        ):
            if key not in raw_local:
                continue
            cleaned = try_normalize_http_url(
                raw_local[key],
                allow_empty=(key in _OPTIONAL_EMPTY_ENDPOINTS),
            )
            if cleaned is not None:
                explicit_ep[key] = cleaned
                ep_sources[key] = "override"
                has_local_overrides = True
        if "base_url" in raw_local and raw_local["base_url"].strip():
            has_local_overrides = True

    # Deterministic endpoint derivation (same 127.0.0.1 fallback regardless of deployment_mode)
    def _derive(
        key: str,
        derived_fn,
        standard_default: str,
    ) -> str:
        if key in explicit_ep:
            if key in field_sources:
                field_sources[key] = ep_sources[key]
            return explicit_ep[key]
        if base_url:
            val = derived_fn()
            if key in field_sources:
                field_sources[key] = "derived" if val else "default"
            return val
        if key in field_sources:
            field_sources[key] = "default"
        return standard_default

    auth_issuer = _derive(
        "auth_issuer",
        lambda: _join_base_path(base_url, "/genesis-auth"),
        DEFAULT_AUTH_ISSUER,
    )
    platform_base_url = _derive(
        "platform_base_url",
        lambda: base_url,
        DEFAULT_PLATFORM_BASE_URL,
    )
    if "hub_base_url" in explicit_ep:
        hub_base_url = explicit_ep["hub_base_url"]
    elif platform_base_url and (base_url or is_private or ep_sources.get("platform_base_url") in {"packaged", "env", "override"}):
        hub_base_url = _join_base_path(platform_base_url, "/api/hub-gateway")
        ep_sources["hub_base_url"] = "derived"
    else:
        hub_base_url = "" if is_private else PUBLIC_HUB_DEFAULT_BASE_URL

    if "update_api_base_url" in explicit_ep:
        update_api_base_url = explicit_ep["update_api_base_url"]
    elif platform_base_url and (base_url or is_private or ep_sources.get("platform_base_url") in {"packaged", "env", "override"}):
        update_api_base_url = platform_base_url
        ep_sources["update_api_base_url"] = "derived"
    else:
        update_api_base_url = ""

    admin_web_url = _derive(
        "admin_web_url",
        lambda: _join_base_path(base_url, "/genesis-admin"),
        DEFAULT_ADMIN_WEB_URL,
    )
    studio_web_url = _derive(
        "studio_web_url",
        lambda: _join_base_path(base_url, "/genesis-ai-platform"),
        DEFAULT_STUDIO_WEB_URL,
    )
    assistant_web_url = _derive(
        "assistant_web_url",
        lambda: _join_base_path(base_url, "/genesis-assistant"),
        DEFAULT_ASSISTANT_WEB_URL,
    )
    portal_web_url = _derive(
        "portal_web_url",
        lambda: _join_base_path(base_url, "/genesis-portal"),
        DEFAULT_PORTAL_WEB_URL,
    )
    if "update_portal_url" in explicit_ep:
        update_portal_url = explicit_ep["update_portal_url"]
    elif portal_web_url:
        update_portal_url = _join_base_path(portal_web_url, "/downloads")
    else:
        update_portal_url = ""

    if "update_apt_source_uri" in explicit_ep:
        update_apt_source_uri = explicit_ep["update_apt_source_uri"]
    elif base_url:
        update_apt_source_uri = _join_base_path(base_url, "/apt/workpal")
    else:
        update_apt_source_uri = ""

    if "browser_home_url" in explicit_ep:
        browser_home_url = explicit_ep["browser_home_url"]
    elif is_private:
        has_explicit_portal = bool(base_url) or ep_sources.get("portal_web_url") in {
            "bootstrap",
            "packaged",
            "env",
            "override",
        }
        browser_home_url = (
            portal_web_url if (has_explicit_portal and portal_web_url) else DEFAULT_BROWSER_HOME_PRIVATE_FALLBACK
        )
    else:
        browser_home_url = DEFAULT_BROWSER_HOME_STANDARD

    redirect_uri = explicit_ep.get("redirect_uri", "")
    if "redirect_uri" in ep_sources:
        field_sources["redirect_uri"] = ep_sources["redirect_uri"]

    endpoints = GenesisEndpoints(
        auth_issuer=auth_issuer,
        platform_base_url=platform_base_url,
        hub_base_url=hub_base_url,
        update_api_base_url=update_api_base_url,
        admin_web_url=admin_web_url,
        studio_web_url=studio_web_url,
        assistant_web_url=assistant_web_url,
        portal_web_url=portal_web_url,
        update_portal_url=update_portal_url,
        update_apt_source_uri=update_apt_source_uri,
        browser_home_url=browser_home_url,
        redirect_uri=redirect_uri,
    )

    # Network policy resolution
    raw_net = raw_packaged.get("network") if isinstance(raw_packaged.get("network"), Mapping) else {}

    def _net_bool(key: str, default: bool, env_var: str = "") -> bool:
        val = _parse_optional_bool(raw_net.get(key))
        resolved = default if val is None else val
        if env_var and not managed_locked and not _key_is_derived(env_var):
            env_val = _parse_optional_bool(source_env.get(env_var))
            if env_val is not None:
                resolved = env_val
        return resolved

    allow_public_egress = _net_bool("allow_public_egress", not is_private, "GENESIS_ALLOW_PUBLIC_EGRESS")
    private_hub_lock = _net_bool("private_hub_lock", is_private, "GENESIS_PRIVATE_HUB_LOCK")
    allow_private_http = _net_bool(
        "allow_private_http", False, "GENESIS_ALLOW_PRIVATE_HTTP",
    )
    if (
        not allow_private_http
        and not is_private and not private_hub_lock
        and not managed_locked
        and not _key_is_derived("TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP")
    ):
        if _parse_optional_bool(source_env.get("TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP")) is True:
            allow_private_http = True
    bypass_proxy_for_genesis = _net_bool(
        "bypass_proxy_for_genesis", True, "GENESIS_BYPASS_PROXY",
    )
    external_diagram_render = _net_bool(
        "external_diagram_render", not is_private, "WORKPAL_EXTERNAL_DIAGRAM_RENDER",
    )
    third_party_skill_sources = _net_bool(
        "third_party_skill_sources", not is_private, "WORKPAL_THIRD_PARTY_SKILL_SOURCES",
    )

    # Private CA bundle resolution (relative to packaged genesis-env.json directory)
    raw_ca = str(raw_net.get("ca_bundle_path") or "").strip()
    if not managed_locked and not _key_is_derived("GENESIS_CA_BUNDLE_PATH"):
        env_ca = str(source_env.get("GENESIS_CA_BUNDLE_PATH") or "").strip()
        if env_ca:
            raw_ca = env_ca
    resolved_ca_path = ""
    if raw_ca:
        ca_candidate = Path(raw_ca)
        if not ca_candidate.is_absolute() and resolved_packaged_path is not None:
            ca_candidate = (resolved_packaged_path.parent / ca_candidate).resolve()
        else:
            ca_candidate = ca_candidate.expanduser().resolve()
        resolved_ca_path = str(ca_candidate)

    raw_ca_mode = str(raw_net.get("ca_bundle_mode") or "").strip().lower()
    ca_bundle_mode: CaBundleMode = "replace" if raw_ca_mode == "replace" else "append"

    extra_hosts_list: list[str] = []
    raw_extra = raw_net.get("extra_download_hosts")
    if isinstance(raw_extra, (list, tuple)):
        for item in raw_extra:
            rule = _normalize_host_rule(str(item))
            if rule and rule not in extra_hosts_list:
                extra_hosts_list.append(rule)
    if not managed_locked and not _key_is_derived("TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS"):
        raw_env_hosts = str(source_env.get("TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS") or "").strip()
        if raw_env_hosts:
            for item in raw_env_hosts.split(","):
                rule = _normalize_host_rule(item)
                if rule and rule not in extra_hosts_list:
                    extra_hosts_list.append(rule)

    network = GenesisNetworkPolicy(
        allow_public_egress=allow_public_egress,
        private_hub_lock=private_hub_lock,
        allow_private_http=allow_private_http,
        ca_bundle_path=resolved_ca_path,
        ca_bundle_mode=ca_bundle_mode,
        bypass_proxy_for_genesis=bypass_proxy_for_genesis,
        extra_download_hosts=tuple(extra_hosts_list),
        external_diagram_render=external_diagram_render,
        third_party_skill_sources=third_party_skill_sources,
    )

    # Hub policy
    raw_hub = raw_packaged.get("hub") if isinstance(raw_packaged.get("hub"), Mapping) else {}
    hub_host = _extract_hostname(endpoints.hub_base_url)
    is_private_hub = bool(endpoints.hub_base_url) and hub_host not in BLOCKED_PUBLIC_HUB_HOSTS
    default_source_id = PRIVATE_HUB_SOURCE_ID if (is_private or is_private_hub) else LEGACY_HUB_SOURCE_ID
    source_id = str(raw_hub.get("source_id") or "").strip() or default_source_id
    if not managed_locked and not _key_is_derived("GENESIS_HUB_SOURCE_ID"):
        env_sid = str(source_env.get("GENESIS_HUB_SOURCE_ID") or "").strip()
        if env_sid:
            source_id = env_sid

    raw_edition = str(raw_hub.get("edition") or "").strip().lower()
    edition = raw_edition if raw_edition in {"personal", "enterprise"} else ("enterprise" if is_private else "personal")
    if not managed_locked and not _key_is_derived("GENESIS_WORKPAL_EDITION"):
        env_ed = str(source_env.get("GENESIS_WORKPAL_EDITION") or "").strip().lower()
        if env_ed in {"personal", "enterprise"}:
            edition = env_ed

    hub_policy = GenesisHubPolicy(
        source_id=source_id,
        edition=edition,  # type: ignore[arg-type]
    )

    # Effective download host allowlist
    download_hosts: list[str] = []
    for url_val in (
        endpoints.platform_base_url,
        endpoints.hub_base_url,
        endpoints.update_api_base_url,
    ):
        host = _extract_hostname(url_val)
        if host and host not in download_hosts:
            download_hosts.append(host)
    for host in network.extra_download_hosts:
        if host and host not in download_hosts:
            download_hosts.append(host)
    if not is_private and not network.private_hub_lock and not network.extra_download_hosts:
        for legacy_host in LEGACY_PUBLIC_DOWNLOAD_HOSTS:
            if legacy_host not in download_hosts:
                download_hosts.append(legacy_host)
    else:
        for local_host in ("127.0.0.1", "localhost"):
            if local_host not in download_hosts:
                download_hosts.append(local_host)

    # Fail-closed validation for private mode
    if is_private or network.private_hub_lock:
        if not endpoints.hub_base_url:
            validation_errors.append("PRIVATE_HUB_URL_MISSING")
        elif _extract_hostname(endpoints.hub_base_url) in BLOCKED_PUBLIC_HUB_HOSTS:
            validation_errors.append("PRIVATE_HUB_POINTS_TO_PUBLIC")
    if is_private or network.private_hub_lock:
        for name, url in endpoints.to_dict().items():
            if not url or url == "about:blank":
                continue
            host = _extract_hostname(url).rstrip(".")
            if name != "hub_base_url" or host not in BLOCKED_PUBLIC_HUB_HOSTS:
                if is_upstream_host(host):
                    validation_errors.append(f"UPSTREAM_ENDPOINT:{name}")
            if urlsplit(url).scheme == "http" and host not in LOOPBACK_HOSTS and not allow_private_http:
                validation_errors.append(f"HTTP_NOT_ALLOWED:{name}")
        if any(is_upstream_host(rule) for rule in network.extra_download_hosts):
            validation_errors.append("UPSTREAM_DOWNLOAD_HOST")
    if is_private:
        if not endpoints.auth_issuer:
            validation_errors.append("PRIVATE_AUTH_ISSUER_MISSING")
        if not endpoints.platform_base_url:
            validation_errors.append("PRIVATE_PLATFORM_URL_MISSING")
        if resolved_ca_path:
            ca_file = Path(resolved_ca_path)
            try:
                validate_ca_pem(ca_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                validation_errors.append("GENESIS_CA_BUNDLE_INVALID")

    fingerprint = compute_environment_fingerprint(
        deployment_mode=deployment_mode,
        auth_issuer=endpoints.auth_issuer,
        platform_base_url=endpoints.platform_base_url,
        hub_base_url=endpoints.hub_base_url,
        client_id=client_id,
    )

    return GenesisEnvironment(
        schema_version=schema_version,
        environment_name=environment_name,
        deployment_mode=deployment_mode,
        base_url=base_url,
        client_id=client_id,
        scopes=scopes,
        config_locked=config_locked,
        http_timeout_seconds=timeout,
        endpoints=endpoints,
        network=network,
        hub=hub_policy,
        has_packaged_env=has_packaged,
        packaged_env_path=str(resolved_packaged_path) if resolved_packaged_path else "",
        has_local_overrides=has_local_overrides,
        managed_locked=managed_locked,
        field_sources=field_sources,
        effective_download_hosts=tuple(download_hosts),
        environment_fingerprint=fingerprint,
        validation_errors=tuple(dict.fromkeys(validation_errors)),
    )


_WATCHED_ENV_KEYS: tuple[str, ...] = (
    GENESIS_ENV_CONFIG_PATH_ENV,
    GENESIS_COMPAT_ENV_DERIVED_ENV,
    "GENESIS_BASE_URL",
    "GENESIS_DEPLOYMENT_MODE",
    "GENESIS_ENV_NAME",
    "GENESIS_AUTH_CONFIG_LOCKED",
    "GENESIS_AUTH_HTTP_TIMEOUT",
    "GENESIS_AUTH_ISSUER",
    "GENESIS_PLATFORM_BASE_URL",
    "GENESIS_HUB_BASE_URL",
    "GENESIS_ADMIN_WEB_URL",
    "GENESIS_STUDIO_WEB_URL",
    "GENESIS_ASSISTANT_WEB_URL",
    "GENESIS_PORTAL_WEB_URL",
    "GENESIS_AUTH_CLIENT_ID",
    "GENESIS_AUTH_SCOPES",
    "GENESIS_AUTH_REDIRECT_URI",
    "GENESIS_ALLOW_PUBLIC_EGRESS",
    "GENESIS_PRIVATE_HUB_LOCK",
    "GENESIS_ALLOW_PRIVATE_HTTP",
    "GENESIS_CA_BUNDLE_PATH",
    "GENESIS_BYPASS_PROXY",
    "GENESIS_HUB_SOURCE_ID",
    "GENESIS_WORKPAL_EDITION",
    "GENESIS_BROWSER_HOME_URL",
    "TEAM_SKILLS_HUB_BASE_URL",
    "TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS",
    "TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP",
    "WORKPAL_UPDATE_API_BASE_URL",
    "WORKPAL_UPDATE_PORTAL_URL",
    "WORKPAL_APT_SOURCE_URI",
    "WORKPAL_EXTERNAL_DIAGRAM_RENDER",
    "WORKPAL_THIRD_PARTY_SKILL_SOURCES",
    "WORKPAL_GOVERNANCE_REQUIRED",
    "WORKPAL_GOVERNANCE_RELEASE_CONFIG",
    "JIUWENSWARM_DATA_DIR",
    "JIUWENSWARM_HOME",
)


def _file_mtime_ns(path: Path | None) -> int:
    if path is None:
        return 0
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _dependency_mtimes(env: GenesisEnvironment) -> tuple[int, int]:
    bootstrap = get_bootstrap_cache_path(env.base_url) if env.base_url else None
    ca_path = Path(env.network.ca_bundle_path) if env.network.ca_bundle_path else None
    return _file_mtime_ns(bootstrap), _file_mtime_ns(ca_path)


def load_genesis_environment(*, refresh: bool = False, strict: bool = False) -> GenesisEnvironment:
    """Return cached GenesisEnvironment, refreshing automatically when env or files change."""
    env_snapshot = tuple((k, os.environ.get(k, "")) for k in _WATCHED_ENV_KEYS)
    pkg_path, missing = discover_packaged_env_path(os.environ)
    local_path = get_local_overrides_path(os.environ)
    cache_key = (
        env_snapshot,
        str(pkg_path or missing),
        _file_mtime_ns(pkg_path),
        _file_mtime_ns(local_path),
    )
    with _CACHE_LOCK:
        cached = _CACHE_ENTRY["env"]
        if (
            not refresh and cached is not None and _CACHE_ENTRY["key"] == cache_key
            and _CACHE_ENTRY.get("dependencies") == _dependency_mtimes(cached)
        ):
            resolved: GenesisEnvironment = cached
        else:
            resolved = resolve_genesis_environment()
            _CACHE_ENTRY["key"] = cache_key
            _CACHE_ENTRY["env"] = resolved
            _CACHE_ENTRY["dependencies"] = _dependency_mtimes(resolved)
    if strict:
        resolved.require_valid()
    return resolved


def reset_genesis_environment_cache() -> None:
    """Clear the process-local environment resolution cache."""
    with _CACHE_LOCK:
        _CACHE_ENTRY["key"] = None
        _CACHE_ENTRY["env"] = None
