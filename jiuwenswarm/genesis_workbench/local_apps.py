"""Whitelist-only detection and launch helpers for local desktop apps (e.g., WPS Office)."""

from __future__ import annotations

import ipaddress
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

ALLOWED_LOCAL_APP_IDS: dict[str, str] = {
    "wps": "WPS Office",
}

_WINDOWS_REGISTRY_KEYS: tuple[tuple[str, str], ...] = (
    ("HKCU", r"SOFTWARE\Kingsoft\Office\6.0\Common"),
    ("HKLM", r"SOFTWARE\Kingsoft\Office\6.0\Common"),
    ("HKLM", r"SOFTWARE\WOW6432Node\Kingsoft\Office\6.0\Common"),
)

_WINDOWS_LAUNCHER_CANDIDATES: tuple[Path, ...] = (
    Path("office6") / "ksolaunch.exe",
    Path("office6") / "wps.exe",
    Path("office6") / "wpsoffice.exe",
    Path("ksolaunch.exe"),
)

_MACOS_APP_NAMES: tuple[str, ...] = ("wpsoffice.app", "WPS Office.app")

_LINUX_CANDIDATES: tuple[Path, ...] = (
    Path("/usr/bin/wps"),
    Path("/usr/local/bin/wps"),
    Path("/opt/kingsoft/wps-office/office6/wps"),
)

_VERSION_DIR_RE = re.compile(r"^\d+(?:\.\d+)+$")


def is_loopback_client(handler: Any) -> bool:
    """Return True only when the HTTP request originates from the local loopback interface."""
    client_address = getattr(handler, "client_address", None)
    if not client_address:
        return False
    raw_host = str(client_address[0] or "").strip()
    if not raw_host:
        return False
    try:
        addr = ipaddress.ip_address(raw_host)
    except ValueError:
        return raw_host.lower() == "localhost"
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped.is_loopback
    return addr.is_loopback


def _version_sort_key(name: str) -> tuple[int, ...]:
    parts: list[int] = []
    for token in name.split("."):
        try:
            parts.append(int(token))
        except ValueError:
            parts.append(0)
    return tuple(parts)


def _pick_launcher_under_root(root_dir: Path, is_file_fn: Callable[[Path], bool]) -> Path | None:
    for rel in _WINDOWS_LAUNCHER_CANDIDATES:
        candidate = root_dir / rel
        if is_file_fn(candidate):
            return candidate
    return None


def _query_windows_registry_install_roots() -> list[str]:
    if sys.platform != "win32":
        return []
    try:
        import winreg
    except ImportError:
        return []
    roots: list[str] = []
    hive_map = {
        "HKCU": winreg.HKEY_CURRENT_USER,
        "HKLM": winreg.HKEY_LOCAL_MACHINE,
    }
    for hive_name, subkey in _WINDOWS_REGISTRY_KEYS:
        hive = hive_map.get(hive_name)
        if hive is None:
            continue
        try:
            with winreg.OpenKey(hive, subkey) as handle:
                value, _ = winreg.QueryValueEx(handle, "InstallRoot")
                cleaned = str(value or "").strip().strip('"')
                if cleaned:
                    roots.append(cleaned)
        except OSError:
            continue
    return roots


def _resolve_windows_wps_executable(
    *,
    env: dict[str, str] | None = None,
    is_file_fn: Callable[[Path], bool] | None = None,
    list_dir_fn: Callable[[Path], list[Path]] | None = None,
    query_registry_roots_fn: Callable[[], list[str]] | None = None,
) -> Path | None:
    active_env = env if env is not None else os.environ
    check_file = is_file_fn if is_file_fn is not None else lambda p: p.is_file()
    list_dir = list_dir_fn if list_dir_fn is not None else _safe_list_subdirs
    query_roots = (
        query_registry_roots_fn
        if query_registry_roots_fn is not None
        else _query_windows_registry_install_roots
    )

    base_dirs = [
        Path(base) / "Kingsoft" / "WPS Office"
        for base in (
            active_env.get("LOCALAPPDATA"),
            active_env.get("ProgramFiles"),
            active_env.get("ProgramFiles(x86)"),
        )
        if base
    ]

    for base_dir in base_dirs:
        launcher = base_dir / "ksolaunch.exe"
        if check_file(launcher):
            return launcher

    for root in query_roots():
        found = _pick_launcher_under_root(Path(root), check_file)
        if found is not None:
            return found

    for base_dir in base_dirs:
        version_dirs = [
            entry for entry in list_dir(base_dir) if _VERSION_DIR_RE.match(entry.name)
        ]
        version_dirs.sort(key=lambda entry: _version_sort_key(entry.name), reverse=True)
        for version_dir in version_dirs:
            found = _pick_launcher_under_root(version_dir, check_file)
            if found is not None:
                return found

    return None


def _safe_list_subdirs(directory: Path) -> list[Path]:
    try:
        return [entry for entry in directory.iterdir() if entry.is_dir()]
    except OSError:
        return []


def _resolve_macos_wps_bundle(
    *,
    home_dir: Path | None = None,
    is_dir_fn: Callable[[Path], bool] | None = None,
) -> Path | None:
    home = home_dir if home_dir is not None else Path.home()
    check_dir = is_dir_fn if is_dir_fn is not None else lambda p: p.is_dir()
    for base in (Path("/Applications"), home / "Applications"):
        for app_name in _MACOS_APP_NAMES:
            candidate = base / app_name
            if check_dir(candidate):
                return candidate
    return None


def _resolve_linux_wps_executable(
    *,
    is_file_fn: Callable[[Path], bool] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
) -> Path | None:
    check_file = is_file_fn if is_file_fn is not None else lambda p: p.is_file()
    for candidate in _LINUX_CANDIDATES:
        if check_file(candidate):
            return candidate
    lookup = which_fn if which_fn is not None else shutil.which
    resolved = lookup("wps")
    if resolved:
        resolved_path = Path(resolved)
        if check_file(resolved_path):
            return resolved_path
    return None


def resolve_local_app_target(
    app_id: str,
    *,
    platform: str | None = None,
    env: dict[str, str] | None = None,
    home_dir: Path | None = None,
    is_file_fn: Callable[[Path], bool] | None = None,
    is_dir_fn: Callable[[Path], bool] | None = None,
    list_dir_fn: Callable[[Path], list[Path]] | None = None,
    query_registry_roots_fn: Callable[[], list[str]] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
) -> Path | None:
    """Resolve the launchable target path for a whitelisted local app ID."""
    normalized = (app_id or "").strip().lower()
    if normalized != "wps":
        return None
    active_platform = platform if platform is not None else sys.platform
    if active_platform == "win32":
        return _resolve_windows_wps_executable(
            env=env,
            is_file_fn=is_file_fn,
            list_dir_fn=list_dir_fn,
            query_registry_roots_fn=query_registry_roots_fn,
        )
    if active_platform == "darwin":
        return _resolve_macos_wps_bundle(home_dir=home_dir, is_dir_fn=is_dir_fn)
    return _resolve_linux_wps_executable(is_file_fn=is_file_fn, which_fn=which_fn)


def detect_local_app(
    app_id: str,
    *,
    platform: str | None = None,
    env: dict[str, str] | None = None,
    home_dir: Path | None = None,
    is_file_fn: Callable[[Path], bool] | None = None,
    is_dir_fn: Callable[[Path], bool] | None = None,
    list_dir_fn: Callable[[Path], list[Path]] | None = None,
    query_registry_roots_fn: Callable[[], list[str]] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Return installation status without exposing absolute filesystem paths."""
    normalized = (app_id or "").strip().lower()
    if normalized not in ALLOWED_LOCAL_APP_IDS:
        return {"app_id": normalized, "installed": False, "name": ""}
    target = resolve_local_app_target(
        normalized,
        platform=platform,
        env=env,
        home_dir=home_dir,
        is_file_fn=is_file_fn,
        is_dir_fn=is_dir_fn,
        list_dir_fn=list_dir_fn,
        query_registry_roots_fn=query_registry_roots_fn,
        which_fn=which_fn,
    )
    return {
        "app_id": normalized,
        "installed": target is not None,
        "name": ALLOWED_LOCAL_APP_IDS[normalized],
    }


def open_local_app(
    app_id: str,
    *,
    platform: str | None = None,
    env: dict[str, str] | None = None,
    home_dir: Path | None = None,
    is_file_fn: Callable[[Path], bool] | None = None,
    is_dir_fn: Callable[[Path], bool] | None = None,
    list_dir_fn: Callable[[Path], list[Path]] | None = None,
    query_registry_roots_fn: Callable[[], list[str]] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
    popen_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Launch a whitelisted local app as a detached process."""
    normalized = (app_id or "").strip().lower()
    if normalized not in ALLOWED_LOCAL_APP_IDS:
        return {"ok": False, "error": "unsupported_app"}
    target = resolve_local_app_target(
        normalized,
        platform=platform,
        env=env,
        home_dir=home_dir,
        is_file_fn=is_file_fn,
        is_dir_fn=is_dir_fn,
        list_dir_fn=list_dir_fn,
        query_registry_roots_fn=query_registry_roots_fn,
        which_fn=which_fn,
    )
    if target is None:
        return {"ok": False, "error": "not_installed"}

    active_platform = platform if platform is not None else sys.platform
    command = ["open", "-a", str(target)] if active_platform == "darwin" else [str(target)]
    launcher = popen_fn if popen_fn is not None else subprocess.Popen
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if active_platform == "win32":
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
        kwargs["creationflags"] = creationflags
    else:
        kwargs["start_new_session"] = True
    try:
        launcher(command, **kwargs)
    except OSError:
        return {"ok": False, "error": "launch_failed"}
    return {"ok": True}
