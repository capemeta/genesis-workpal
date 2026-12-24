"""Gateway-side isolation of the upstream updater for WorkPal desktop.

The upstream Gateway registers ``updater.*`` handlers which fetch release
metadata from GitCode/GitHub/PyPI. WorkPal desktop packages own their update
source and must never reach that chain. This module uses the public
application-plugin contract (``channel.register_method(..., local_only=True)``)
so the handlers are replaced after upstream registration and before the Web
listener starts accepting requests.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

ISOLATION_ENV = "WORKPAL_UPDATES_ISOLATION"

# Every method registered by the locked agent-gateway updater handler block.
UPSTREAM_UPDATER_METHODS: tuple[str, ...] = (
    "updater.get_status",
    "updater.check",
    "updater.download",
    "updater.upgrade",
    "updater.get_conf",
    "updater.reset_source",
    "updater.set_conf",
)

DENIAL_CODE = "FORBIDDEN"
DENIAL_ERROR = "WorkPal updates are managed by the WorkPal desktop update module."


def isolation_enabled(env: dict[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    explicit = str(source.get(ISOLATION_ENV, "")).strip().lower()
    if explicit:
        return explicit in {"1", "true", "yes", "on"}
    # WorkPal desktop shells set JIUWENSWARM_DESKTOP=1; pure web/pip runs do not.
    desktop = str(source.get("JIUWENSWARM_DESKTOP", "")).strip().lower()
    return desktop in {"1", "true", "yes", "on"}


def bundled_extension_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "extensions"


def configure_isolation_env(env: dict[str, str]) -> None:
    """Guarantee extension discovery sees the bundled WorkPal isolation plugin.

    Runs in the WorkPal gateway entry before the Gateway server reads its
    configuration. Missing plugin files fail startup instead of silently
    serving the upstream updater.
    """

    if not isolation_enabled(env):
        return
    extension_root = bundled_extension_dir()
    plugin_dir = extension_root / "workpal_updates"
    if not (plugin_dir / "extension.py").is_file() or not (plugin_dir / "extension.yaml").is_file():
        raise RuntimeError(f"WorkPal updater isolation extension is missing: {plugin_dir}")
    entries = [item.strip() for item in str(env.get("EXTENSION_DIRS", "")).split(";") if item.strip()]
    root_text = str(extension_root)
    if root_text not in entries:
        entries.insert(0, root_text)
    env["EXTENSION_DIRS"] = ";".join(entries)
    logger.info("[WorkPalUpdates] isolation extension dir=%s", extension_root)


def _make_deny_handler(channel: Any, method: str):
    async def deny(ws, req_id, params, session_id):  # noqa: ANN001 - gateway handler signature
        logger.warning("[WorkPalUpdates] denied upstream updater method=%s", method)
        await channel.send_response(
            ws,
            req_id,
            ok=False,
            error=DENIAL_ERROR,
            code=DENIAL_CODE,
        )

    deny.__name__ = f"deny_{method.replace('.', '_')}"
    return deny


def _request_method_name(message: Any) -> str:
    req_method = getattr(message, "req_method", None)
    if req_method is None:
        return ""
    value = getattr(req_method, "value", req_method)
    return value if isinstance(value, str) else str(value)


def install_unknown_updater_guard(channel: Any) -> bool:
    """Stop unknown ``updater.*`` names from taking the default forward path.

    The locked Gateway forwards unknown Web methods to AgentServer by default.
    Wrapping the channel message callback makes any non-whitelisted updater
    method fall through to a local METHOD_NOT_FOUND instead of forwarding.
    """

    wrap = getattr(channel, "wrap_message_callback", None)
    if not callable(wrap):
        return False
    if getattr(channel, "_workpal_updater_guard_installed", False):
        return True

    def guard(original: Any, message: Any) -> Any:
        method = _request_method_name(message)
        if method == "updater" or method.startswith("updater."):
            logger.warning("[WorkPalUpdates] blocked unknown upstream updater method=%s", method)
            return False
        if original is None:
            return False
        return original(message)

    wrap(guard)
    try:
        setattr(channel, "_workpal_updater_guard_installed", True)
    except Exception:  # noqa: BLE001 - read-only channel wrappers still keep the guard
        pass
    return True


def register_updater_isolation(channel: Any, *, env: dict[str, str] | None = None) -> bool:
    """Replace upstream ``updater.*`` handlers with local-only denials.

    Returns True when isolation was applied. When disabled, upstream behavior
    is preserved unchanged for non-WorkPal runs.
    """

    if not isolation_enabled(env):
        return False
    registrations = getattr(channel, "_local_only_methods", None)
    for method in UPSTREAM_UPDATER_METHODS:
        channel.register_method(method, _make_deny_handler(channel, method), local_only=True)
    if isinstance(registrations, set):
        registrations.update(UPSTREAM_UPDATER_METHODS)
    install_unknown_updater_guard(channel)
    logger.info(
        "[WorkPalUpdates] upstream updater isolated methods=%d",
        len(UPSTREAM_UPDATER_METHODS),
    )
    return True
