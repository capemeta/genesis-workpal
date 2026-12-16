"""Linux frozen runtime environment configuration helpers.

Kept isolated under ``jiuwenswarm.genesis_linux`` so Windows and macOS
packaging/runtime paths stay completely untouched.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable, Mapping, MutableMapping
from pathlib import Path


def find_bundled_node_bin(executable_path: Path) -> Path | None:
    """Locate the bundled Node.js ``bin`` directory for a frozen Linux backend.

    Supports both the Electron package layout
    (``<app>/resources/backend/<exe>`` -> ``<app>/resources/node-runtime/bin``)
    and the standalone backend layout
    (``<backend>/<exe>`` -> ``<backend>/runtime/node-runtime/bin``).

    Args:
        executable_path: Path to the frozen backend executable.

    Returns:
        Path to the bundled Node ``bin`` directory if a ``node`` binary is found,
        otherwise ``None``.
    """
    exe_dir = executable_path.resolve().parent
    candidates = [
        exe_dir.parent / "node-runtime" / "bin",
        exe_dir / "runtime" / "node-runtime" / "bin",
    ]
    for candidate in candidates:
        if (candidate / "node").is_file():
            return candidate
    return None


def _prepend_path(env: MutableMapping[str, str], directory: Path) -> None:
    """Prepend *directory* to ``PATH`` in *env* without duplicating entries."""
    dir_str = str(directory)
    existing = env.get("PATH", "")
    parts = [part for part in existing.split(os.pathsep) if part]
    if dir_str in parts:
        return
    env["PATH"] = os.pathsep.join([dir_str, *parts]) if parts else dir_str


def configure_linux_frozen_environment(
    executable_path: Path | None = None,
    env: MutableMapping[str, str] | None = None,
    *,
    platform_name: str | None = None,
    frozen: bool | None = None,
) -> dict[str, str]:
    """Configure environment variables for a frozen Linux backend process.

    Prepends the bundled Node.js ``bin`` directory to ``PATH`` so Playwright MCP
    and agent skills resolve the packaged Node runtime without requiring a
    system-wide Node installation.

    Args:
        executable_path: Frozen executable path; defaults to ``sys.executable``.
        env: Target environment mapping; defaults to ``os.environ``.
        platform_name: Optional platform override for testing.
        frozen: Optional ``sys.frozen`` override for testing.

    Returns:
        Mapping of environment variables applied or updated by this helper.
    """
    current_platform = platform_name if platform_name is not None else sys.platform
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if not current_platform.startswith("linux") or not is_frozen:
        return {}

    target_env = os.environ if env is None else env
    applied: dict[str, str] = {}

    exe = executable_path if executable_path is not None else Path(sys.executable)
    node_bin = find_bundled_node_bin(exe)
    if node_bin is not None:
        _prepend_path(target_env, node_bin)
        applied["PATH"] = target_env["PATH"]

    if not target_env.get("PYTHONIOENCODING"):
        target_env["PYTHONIOENCODING"] = "utf-8"
        applied["PYTHONIOENCODING"] = "utf-8"
    if not target_env.get("PYTHONUTF8"):
        target_env["PYTHONUTF8"] = "1"
        applied["PYTHONUTF8"] = "1"

    return applied


def detect_linux_ime_env(
    running_processes: Iterable[str],
    env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Infer missing X11/Wayland Chinese IME environment variables on Linux.

    Mirrors the shell fallback logic used by ``workpal-launcher.sh`` so desktop
    diagnostics and unit tests share one authoritative priority order:
    ``fcitx5`` -> ``fcitx`` -> ``ibus``.

    Args:
        running_processes: Iterable of process names currently running.
        env: Existing environment variables; already-set keys are preserved.

    Returns:
        Dictionary of missing IME variables that should be exported.
    """
    current_env = os.environ if env is None else env
    if (
        current_env.get("GTK_IM_MODULE")
        and current_env.get("QT_IM_MODULE")
        and current_env.get("XMODIFIERS")
    ):
        return {}

    names = {name.strip().lower() for name in running_processes if name and name.strip()}
    detected: dict[str, str] = {}
    if "fcitx5" in names:
        detected = {
            "GTK_IM_MODULE": "fcitx",
            "QT_IM_MODULE": "fcitx",
            "XMODIFIERS": "@im=fcitx",
        }
    elif "fcitx" in names:
        detected = {
            "GTK_IM_MODULE": "fcitx",
            "QT_IM_MODULE": "fcitx",
            "XMODIFIERS": "@im=fcitx",
        }
    elif "ibus-daemon" in names or "ibus" in names:
        detected = {
            "GTK_IM_MODULE": "ibus",
            "QT_IM_MODULE": "ibus",
            "XMODIFIERS": "@im=ibus",
        }

    return {
        key: value
        for key, value in detected.items()
        if not current_env.get(key)
    }
