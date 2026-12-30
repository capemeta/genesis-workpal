"""Helpers for resolving live local proxy endpoints and attaching per-call governance headers."""

from __future__ import annotations

from jiuwenswarm.genesis_governance.model_bridge import HEADER_LOCAL_CALL, current_model_handle

GENESIS_PROXY_PATH_MARKER = "/api/genesis/model-proxy/"


def is_genesis_proxy_url(api_base: str | None) -> bool:
    """Return True when *api_base* targets WorkPal's local Genesis model proxy."""
    if not api_base:
        return False
    return GENESIS_PROXY_PATH_MARKER in str(api_base).strip()


def resolve_genesis_proxy_credentials(
    api_base: str | None,
    api_key: str | None,
) -> tuple[str, str]:
    """Refresh stale loopback proxy URL/key to the active local proxy on every call.

    Non-proxy endpoints are returned unchanged. This prevents port/key drift
    across restarts when Electron binds a fresh loopback port independently of
    previously projected .env values.
    """
    base = str(api_base or "").strip()
    key = str(api_key or "").strip()
    if not is_genesis_proxy_url(base):
        return base, key
    try:
        from jiuwenswarm.genesis_models.proxy_state import get_local_proxy_config

        live_base, live_key = get_local_proxy_config()
        if live_base:
            base = live_base
        if live_key:
            key = live_key
    except Exception:  # noqa: BLE001
        pass
    return base, key


def build_genesis_proxy_headers(
    api_base: str | None,
    *,
    target_model: str = "",
    purpose: str = "chat",
) -> dict[str, str]:
    """Build per-attempt extra headers for local Genesis proxy calls.

    Must be invoked inside each individual request attempt (never reused across
    retries), because ``current_model_handle`` mints a single-use handle in
    managed releases.
    """
    if not is_genesis_proxy_url(api_base):
        return {}
    handle = current_model_handle(target_model=str(target_model or "").strip(), purpose=purpose)
    if not handle:
        return {}
    return {HEADER_LOCAL_CALL: handle}
