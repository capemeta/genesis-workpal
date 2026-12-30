"""Cross-process compat environment bridge, CA materialization, and endpoint trust guards."""

from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path
import tempfile
from typing import Any, Literal, Mapping
from urllib.parse import unquote, urljoin, urlsplit

from jiuwenswarm.genesis_env.loader import load_genesis_environment, validate_ca_pem
from jiuwenswarm.genesis_env.schema import (
    BLOCKED_PUBLIC_HUB_HOSTS,
    GENESIS_COMPAT_ENV_DERIVED_ENV,
    GENESIS_ENV_CONFIG_PATH_ENV,
    LOOPBACK_HOSTS,
    GenesisEnvError,
    GenesisEnvironment,
)

logger = logging.getLogger(__name__)

TrustedEndpointKind = Literal["platform", "hub", "update", "any"]


def _get_runtime_dir(env_map: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env_map is None else env_map
    data_dir = (source.get("JIUWENSWARM_DATA_DIR") or "").strip()
    if data_dir:
        root = Path(data_dir).expanduser()
    else:
        home_dir = (source.get("JIUWENSWARM_HOME") or "").strip()
        root = (Path(home_dir).expanduser() if home_dir else Path.home()) / ".jiuwenswarm"
    return root / "runtime"


def _read_base_ca_pem() -> str:
    try:
        import certifi

        ca_path = Path(certifi.where())
        if ca_path.is_file():
            return ca_path.read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    return ""


def materialize_ca_bundle(
    env: GenesisEnvironment,
    *,
    env_map: Mapping[str, str] | None = None,
) -> str:
    """Validate and materialize the effective CA PEM path for Python TLS clients.

    In ``append`` mode, combines certifi's root store with the enterprise CA and
    atomically writes a content-addressed file under ``<root>/runtime/merged-ca-<sha8>.pem``
    so concurrent multi-process launches cannot corrupt each other.
    """
    ca_path_str = env.network.ca_bundle_path.strip()
    if not ca_path_str:
        return ""
    ca_path = Path(ca_path_str)
    try:
        custom_pem = ca_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise GenesisEnvError(
            "GENESIS_CA_BUNDLE_INVALID",
            f"Unable to read configured CA bundle: {ca_path}",
        ) from exc
    try:
        validate_ca_pem(custom_pem)
    except (OSError, ValueError) as exc:
        raise GenesisEnvError(
            "GENESIS_CA_BUNDLE_INVALID",
            f"Configured CA bundle is not a valid PEM certificate: {ca_path}",
        ) from exc

    if env.network.ca_bundle_mode == "replace":
        return str(ca_path)

    base_pem = _read_base_ca_pem()
    combined = (base_pem.rstrip() + "\n\n" + custom_pem.strip() + "\n") if base_pem else (custom_pem.strip() + "\n")
    digest = hashlib.sha256(combined.encode("utf-8")).hexdigest()[:8]
    runtime_dir = _get_runtime_dir(env_map)
    runtime_dir.mkdir(parents=True, exist_ok=True)
    target = runtime_dir / f"merged-ca-{digest}.pem"
    if target.is_file():
        return str(target)

    fd, tmp_name = tempfile.mkstemp(prefix="merged_ca_", suffix=".tmp", dir=str(runtime_dir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(combined)
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return str(target)


def build_no_proxy_value(env: GenesisEnvironment, existing: str = "") -> str:
    """Build a deduplicated NO_PROXY string covering loopback and all Genesis hosts."""
    tokens: list[str] = []

    def _add(item: str) -> None:
        cleaned = str(item or "").strip()
        if not cleaned:
            return
        if cleaned.startswith("*."):
            cleaned = cleaned[1:]
        if cleaned not in tokens:
            tokens.append(cleaned)

    for item in str(existing or "").split(","):
        _add(item)
    for host in LOOPBACK_HOSTS:
        _add(host)

    candidate_urls = (
        env.base_url,
        env.endpoints.auth_issuer,
        env.endpoints.platform_base_url,
        env.endpoints.hub_base_url,
        env.endpoints.update_api_base_url,
        env.endpoints.admin_web_url,
        env.endpoints.studio_web_url,
        env.endpoints.assistant_web_url,
        env.endpoints.portal_web_url,
        env.endpoints.update_portal_url,
        env.endpoints.update_apt_source_uri,
    )
    for raw_url in candidate_urls:
        if not raw_url or raw_url == "about:blank":
            continue
        try:
            host = (urlsplit(raw_url).hostname or "").strip().lower()
        except ValueError:
            continue
        if host and host not in BLOCKED_PUBLIC_HUB_HOSTS:
            _add(host)

    for host_rule in env.network.extra_download_hosts:
        rule = host_rule.strip().lower()
        if not rule or "*" in rule.lstrip("*."):
            continue
        _add(rule)

    return ",".join(tokens)


def derive_compat_env(
    env: GenesisEnvironment,
    *,
    existing_env: Mapping[str, str] | None = None,
    materialize_ca: bool = True,
) -> dict[str, str]:
    """Generate upstream/Gateway compatible environment variables from GenesisEnvironment."""
    env.require_valid()
    base_env = os.environ if existing_env is None else existing_env
    compat: dict[str, str] = {
        GENESIS_COMPAT_ENV_DERIVED_ENV: "1",
        "GENESIS_HUB_SOURCE_ID": env.hub.source_id,
        "GENESIS_WORKPAL_EDITION": env.hub.edition,
    }
    if env.packaged_env_path:
        compat[GENESIS_ENV_CONFIG_PATH_ENV] = env.packaged_env_path

    if env.is_private:
        compat["GENESIS_DEPLOYMENT_MODE"] = "private"
    if env.is_private or not env.network.allow_public_egress:
        compat["JIUWENSWARM_CONFIG_URL"] = "off"
        compat["WORKPAL_UPDATES_ISOLATION"] = "1"

    if env.is_private or env.network.private_hub_lock:
        compat["GENESIS_PRIVATE_HUB_LOCK"] = "1"
        compat["IMPORT_LOCAL_ALLOWED_DOWNLOAD_HOSTS"] = ",".join(env.effective_download_hosts)
        compat["TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP"] = "0"

    if env.endpoints.hub_base_url:
        compat["TEAM_SKILLS_HUB_BASE_URL"] = env.endpoints.hub_base_url

    if env.effective_download_hosts:
        compat["TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS"] = ",".join(env.effective_download_hosts)

    if env.network.allow_private_http:
        compat["TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP"] = "1"

    if not env.network.external_diagram_render:
        compat["WORKPAL_EXTERNAL_DIAGRAM_RENDER"] = "0"

    if not env.network.third_party_skill_sources:
        compat["WORKPAL_THIRD_PARTY_SKILL_SOURCES"] = "0"

    if env.network.ca_bundle_path and materialize_ca:
        resolved_ca = materialize_ca_bundle(env, env_map=base_env)
        if resolved_ca:
            compat["SSL_CERT_FILE"] = resolved_ca
            compat["REQUESTS_CA_BUNDLE"] = resolved_ca

    if env.network.bypass_proxy_for_genesis:
        existing_no_proxy = base_env.get("NO_PROXY") or base_env.get("no_proxy") or ""
        merged = build_no_proxy_value(env, existing_no_proxy)
        if merged:
            compat["NO_PROXY"] = merged
            compat["no_proxy"] = merged

    compat[GENESIS_COMPAT_ENV_DERIVED_ENV] = _encode_compat_derived_snapshot(compat, base_env)
    return compat


def _encode_compat_derived_snapshot(compat: Mapping[str, str], existing: Mapping[str, str]) -> str:
    from jiuwenswarm.genesis_env.loader import _parse_compat_derived_state, _is_compat_key_derived

    all_derived, hashes = _parse_compat_derived_state(existing)
    # An explicit deployment input must survive a second resolution in a child.
    explicit = {
        key for key in compat
        if existing.get(key) and not _is_compat_key_derived(
            existing, key, all_derived=all_derived, derived_hashes=hashes,
        )
    }
    pairs = [
        f"{key}={hashlib.sha256(str(val).encode('utf-8')).hexdigest()[:8]}"
        for key, val in sorted(compat.items())
        if key != GENESIS_COMPAT_ENV_DERIVED_ENV and key not in explicit
    ]
    return "v1:" + ",".join(pairs)


def apply_compat_env_to_process(env: GenesisEnvironment | None = None) -> dict[str, str]:
    """Apply derived upstream-compatible variables to os.environ in-place."""
    resolved = env or load_genesis_environment()
    if resolved.is_private or resolved.validation_errors or not resolved.network.allow_public_egress:
        os.environ["JIUWENSWARM_CONFIG_URL"] = "off"
        os.environ["WORKPAL_UPDATES_ISOLATION"] = "1"
    resolved.require_valid()
    if (
        not resolved.has_packaged_env
        and not resolved.is_private
        and not resolved.base_url
        and not resolved.has_local_overrides
        and not resolved.network.private_hub_lock
        and not resolved.network.ca_bundle_path
    ):
        # Vanilla unconfigured standard/dev mode: leave os.environ untouched so
        # callers and tests can freely set upstream compat env vars directly.
        return {}
    if resolved.is_private and resolved.network.ca_bundle_path:
        # Fail closed when private deployment configures an unreadable/invalid CA file.
        compat = derive_compat_env(resolved, existing_env=os.environ, materialize_ca=True)
    else:
        try:
            compat = derive_compat_env(resolved, existing_env=os.environ, materialize_ca=True)
        except GenesisEnvError as exc:
            logger.warning("Skipping invalid optional CA bundle in standard mode: %s", exc.message)
            compat = derive_compat_env(resolved, existing_env=os.environ, materialize_ca=False)
    for key, value in compat.items():
        os.environ[key] = value
    return compat


def _canonical_endpoint(url: str) -> tuple[str, str, int, str] | None:
    trimmed = str(url or "").strip()
    if not trimmed:
        return None
    try:
        parsed = urlsplit(trimmed)
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    host = parsed.hostname.lower()
    if host in {"localhost", "::1"}:
        host = "127.0.0.1"
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return None
    path = unquote(parsed.path).rstrip("/")
    if "\\" in path or any(part in {".", ".."} for part in path.split("/")):
        return None
    return (parsed.scheme, host, port, path)


def _matches_prefix(target_path: str, allowed_path: str) -> bool:
    if not allowed_path:
        return True
    return target_path == allowed_path or target_path.startswith(f"{allowed_path}/")


def is_trusted_genesis_endpoint(
    url: str,
    *,
    kind: TrustedEndpointKind = "any",
    env: GenesisEnvironment | None = None,
) -> bool:
    """Verify that *url* matches a configured, trusted Genesis origin and path prefix.

    Used as the mandatory token-binding guard before attaching Genesis OIDC Bearer
    tokens to Hub, update manifest, or Platform requests.
    """
    target = _canonical_endpoint(url)
    if target is None:
        return False
    _, target_host, _, _ = target
    if target_host in BLOCKED_PUBLIC_HUB_HOSTS:
        return False

    resolved = env or load_genesis_environment()
    if resolved.validation_errors:
        return False
    candidates: list[str] = []
    if kind in {"platform", "any"} and resolved.endpoints.platform_base_url:
        candidates.append(resolved.endpoints.platform_base_url)
    if kind in {"hub", "any"} and resolved.endpoints.hub_base_url:
        candidates.append(resolved.endpoints.hub_base_url)
    if kind in {"update", "any"}:
        if resolved.endpoints.update_api_base_url:
            candidates.append(resolved.endpoints.update_api_base_url)
        elif resolved.endpoints.platform_base_url:
            candidates.append(resolved.endpoints.platform_base_url)

    for candidate in candidates:
        allowed = _canonical_endpoint(candidate)
        if allowed is None:
            continue
        if (
            target[0] == allowed[0]
            and target[1] == allowed[1]
            and target[2] == allowed[2]
            and _matches_prefix(target[3], allowed[3])
        ):
            return True
    return False


def resolve_hub_asset_url(
    raw_url: str,
    *,
    base_url: str = "",
    env: GenesisEnvironment | None = None,
) -> str:
    """Resolve a Hub download_url or icon_uri that may be a same-origin relative path.

    Rejects protocol-relative URLs (``//evil.com``) so relative paths can never
    redirect downloads to an untrusted host.
    """
    text = str(raw_url or "").strip()
    if not text:
        return ""
    if text.startswith("//"):
        raise ValueError("Protocol-relative URL is not allowed")
    parsed = urlsplit(text)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return text
    if not text.startswith("/"):
        return text
    anchor = str(base_url or "").strip()
    if not anchor:
        resolved = env or load_genesis_environment()
        anchor = resolved.endpoints.hub_base_url or resolved.endpoints.platform_base_url
    anchor_parsed = urlsplit(anchor)
    if anchor_parsed.scheme not in {"http", "https"} or not anchor_parsed.netloc:
        return text
    origin = f"{anchor_parsed.scheme}://{anchor_parsed.netloc}/"
    return urljoin(origin, text)


def refresh_bootstrap_from_platform(
    env: GenesisEnvironment | None = None,
    *,
    timeout: float = 4.0,
) -> dict[str, Any] | None:
    """Best-effort fetch of ``GET /api/v1/workpal/bootstrap`` into the local Layer 0.5 cache.

    Network, HTTP and TLS failures leave the previous cached topology intact.
    """
    resolved = env or load_genesis_environment()
    base_url = resolved.base_url
    platform_base = resolved.endpoints.platform_base_url
    if resolved.validation_errors or not base_url or not platform_base:
        return None
    if not is_trusted_genesis_endpoint(platform_base, kind="platform", env=resolved):
        return None

    bootstrap_url = f"{platform_base.rstrip('/')}/api/v1/workpal/bootstrap"
    verify: bool | str = True
    try:
        ca_bundle = materialize_ca_bundle(resolved)
        if ca_bundle:
            verify = str(ca_bundle)
    except Exception:
        logger.debug("Skipping bootstrap refresh because custom CA bundle failed to materialize", exc_info=True)
        return None

    try:
        import httpx

        with httpx.Client(timeout=max(1.0, min(float(timeout), 10.0)), verify=verify, follow_redirects=False) as client:
            response = client.get(bootstrap_url, headers={"Accept": "application/json"})
        if response.status_code != 200:
            return None
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("schema_version") != 1:
            return None
        from jiuwenswarm.genesis_env.loader import reset_genesis_environment_cache, save_bootstrap_cache

        save_bootstrap_cache(base_url, payload)
        reset_genesis_environment_cache()
        apply_compat_env_to_process()
        return payload
    except Exception:
        logger.debug("Best-effort WorkPal bootstrap refresh skipped/failed", exc_info=True)
        return None
