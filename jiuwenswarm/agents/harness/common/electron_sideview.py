# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Opt-in Electron binding: independent pages, shared persistent login state.

Resolve targets when the MCP subprocess starts, not when an agent spec is
built. A spec may outlive an evicted page or an Electron restart.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

from jiuwenswarm.common.paths import get_runtime_state_dir, get_user_workspace_dir

if TYPE_CHECKING:
    from openjiuwen.harness.tools.browser_move.playwright_runtime.config import RuntimeSettings

# 发现文件由 Electron 每 10s 心跳刷新；超过该窗口视为陈旧（崩溃残留）。
DISCOVERY_FILE_NAME = "electron-browser-endpoints.json"
DISCOVERY_MAX_AGE_S = 30.0
# Set in the launcher environment to keep the external managed browser.
FORCE_MANAGED_ENV = "JIUWENSWARM_BROWSER_FORCE_MANAGED"
DISCOVERY_OPT_IN_ENV = "JIUWENSWARM_ELECTRON_BROWSER"
ELECTRON_HOST_PID_ENV = "JIUWENSWARM_ELECTRON_PID"
_discovery_lock = threading.RLock()
_discovery_original: dict[str, str | None] = {}
_discovery_applied: dict[str, str] = {}


def _enabled(name: str) -> bool:
    return (os.getenv(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def _restore_discovery_env() -> None:
    # Do not overwrite configuration changed by the user since injection.
    for key, injected in _discovery_applied.items():
        if os.environ.get(key) != injected:
            continue
        original = _discovery_original.get(key)
        if original is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = original
    _discovery_applied.clear()
    _discovery_original.clear()


def electron_target_resolver_base() -> str:
    """Refresh owned discovery values before returning a resolver URL."""
    apply_electron_discovery_browser_env()
    if _enabled(FORCE_MANAGED_ENV) or os.getenv("BROWSER_DRIVER", "").strip().lower() not in {"", "remote"}:
        return ""
    env_base = (os.getenv("PLAYWRIGHT_MCP_TARGET_RESOLVER") or "").strip().rstrip("/")
    return env_base


def electron_browser_selected() -> bool:
    """Whether an explicit Electron runtime currently owns browser launch."""
    resolver = electron_target_resolver_base()
    if _enabled(FORCE_MANAGED_ENV) or os.getenv("BROWSER_DRIVER", "").strip().lower() not in {"", "remote"}:
        return False
    return bool(resolver or (os.getenv("PLAYWRIGHT_MCP_TARGET_ID") or "").strip())


def electron_discovery_file_path() -> Path:
    """Return the discovery file path under the workspace-root runtime_state.

    发现态是本机 Electron 进程的心跳（pid/CDP endpoint 均为机器本地），
    随工作空间根隔离（个人版 profile/runtime_state、企业版
    profile/profile_{tk}/runtime_state），不跨 Pod 共享。
    """
    return get_runtime_state_dir() / DISCOVERY_FILE_NAME


def _pid_alive(pid: int) -> bool:
    """Best-effort cross-platform liveness check (never raises)."""
    if pid <= 0:
        return False
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            process_query_limited_information = 0x1000
            still_active = 259
            kernel32 = ctypes.windll.kernel32
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
            if not handle:
                return False
            try:
                exit_code = wintypes.DWORD()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return exit_code.value == still_active
                return True
            finally:
                kernel32.CloseHandle(handle)
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False


def _candidate_discovery_paths() -> list[Path]:
    primary = electron_discovery_file_path()
    legacy = get_user_workspace_dir() / "runtime_state" / DISCOVERY_FILE_NAME
    if legacy == primary:
        return [primary]
    return [primary, legacy]


def electron_spawn_host_stale(env_map: Mapping[str, str] | None = None) -> bool:
    """Return True when an Electron-spawned process outlived its spawning Electron host."""
    source = os.environ if env_map is None else env_map
    if (source.get("JIUWENSWARM_ELECTRON") or "").strip() != "1":
        return False
    raw_pid = (source.get(ELECTRON_HOST_PID_ENV) or "").strip()
    if not raw_pid:
        return False
    try:
        pid = int(raw_pid)
    except ValueError:
        return False
    return pid <= 0 or not _pid_alive(pid)


def load_electron_browser_endpoints(
    *,
    max_age_s: float = DISCOVERY_MAX_AGE_S,
    require_opt_in: bool = True,
    ignore_driver_mode: bool = False,
) -> dict[str, Any] | None:
    """Return the fresh Electron browser endpoints payload, or None.

    跳过条件（返回 None）：
    - 本进程由当前存活的 Electron 亲自 spawn（env 已是权威，无需发现）；
      若原宿主 Electron 进程已退出（如常驻 Worker 跨重启残留），则允许读取最新发现文件自愈
    - 逃生开关 JIUWENSWARM_BROWSER_FORCE_MANAGED=1
    - require_opt_in=True 时未开启 JIUWENSWARM_ELECTRON_BROWSER
    - ignore_driver_mode=False 时当前 BROWSER_DRIVER 不由 Electron 驱动
    - 文件缺失/损坏、心跳超时、pid 已退出
    """
    if (os.getenv("JIUWENSWARM_ELECTRON") or "").strip() == "1" and not electron_spawn_host_stale():
        return None
    if _enabled(FORCE_MANAGED_ENV) or (require_opt_in and not _enabled(DISCOVERY_OPT_IN_ENV)):
        return None
    if not ignore_driver_mode and os.getenv("BROWSER_DRIVER", "").strip().lower() not in {"", "remote"}:
        return None
    payload: Any = None
    for path in _candidate_discovery_paths():
        try:
            # utf-8-sig：容忍编辑器/工具链写入的 BOM 头。
            raw = path.read_text(encoding="utf-8-sig")
            parsed = json.loads(raw)
        except (OSError, ValueError):
            continue
        if isinstance(parsed, dict):
            payload = parsed
            break
    if not isinstance(payload, dict):
        return None
    cdp_endpoint = str(payload.get("cdp_endpoint") or "").strip()
    target_resolver = str(payload.get("target_resolver") or "").strip()
    written_at = payload.get("written_at")
    pid = payload.get("pid")
    if not cdp_endpoint or not target_resolver:
        return None
    try:
        age_s = abs(time.time() * 1000 - float(written_at)) / 1000.0
    except (TypeError, ValueError):
        return None
    if age_s > max_age_s:
        return None
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return None
    if not _pid_alive(pid_int):
        return None
    return payload


def apply_electron_discovery_browser_env() -> bool:
    """Apply explicit discovery, restoring only our own overrides when stale."""
    with _discovery_lock:
        stale_host = electron_spawn_host_stale()
        # Spawned and explicitly configured remote runtimes are authoritative,
        # unless the spawning Electron host has already exited (e.g. reattached Worker).
        explicit_resolver = os.environ.get("PLAYWRIGHT_MCP_TARGET_RESOLVER")
        if (
            not stale_host
            and explicit_resolver
            and explicit_resolver != _discovery_applied.get("PLAYWRIGHT_MCP_TARGET_RESOLVER")
        ):
            _restore_discovery_env()
            return False
        if _apply_discovered_env(require_opt_in=not stale_host):
            return True
        _restore_discovery_env()
        return False


def _apply_discovered_env(*, require_opt_in: bool = True) -> bool:
    endpoints = load_electron_browser_endpoints(require_opt_in=require_opt_in)
    if endpoints is None:
        return False
    cdp_endpoint = str(endpoints.get("cdp_endpoint") or "").strip()
    target_resolver = str(endpoints.get("target_resolver") or "").strip()
    if not cdp_endpoint or not target_resolver:
        return False

    command = str(endpoints.get("mcp_command") or "").strip()
    raw_args = endpoints.get("mcp_args")
    if not command or not isinstance(raw_args, list) or not raw_args:
        return False
    raw_env = endpoints.get("env_json")
    if not isinstance(raw_env, dict):
        return False
    merged = {str(key): str(value) for key, value in raw_env.items()}
    merged.update(PLAYWRIGHT_MCP_CDP_ENDPOINT=cdp_endpoint, PLAYWRIGHT_MCP_TARGET_RESOLVER=target_resolver)
    values = {
        "BROWSER_DRIVER": "remote",
        "BROWSER_SHARED_CONTROL": "1",
        "PLAYWRIGHT_MCP_CDP_ENDPOINT": cdp_endpoint,
        "PLAYWRIGHT_MCP_TARGET_RESOLVER": target_resolver,
        "PLAYWRIGHT_MCP_COMMAND": command,
        "PLAYWRIGHT_MCP_ARGS": json.dumps([str(arg) for arg in raw_args]),
        "PLAYWRIGHT_MCP_ENV_JSON": json.dumps(merged),
    }
    for key, value in values.items():
        _discovery_original.setdefault(key, os.environ.get(key))
        _discovery_applied[key] = value
        os.environ[key] = value
    return True


def apply_session_sideview_target(
    settings: "RuntimeSettings",
    session_id: str,
    *,
    member_id: str = "",
    label: str = "",
    allowed_targets: list[str] | None = None,
    action_policy: str = "",
    auto_open: bool = False,
) -> "RuntimeSettings":
    """Bind MCP identity to a panel; its wrapper resolves and leases the live page.

    A separate server_id is essential even for single-agent conversations:
    the SDK otherwise reuses the first registered MCP process across sessions.
    """
    resolver = electron_target_resolver_base()
    session_id = session_id.strip()
    if not resolver or not session_id:
        return settings
    mcp_cfg = settings.mcp_cfg
    params: dict[str, Any] = dict(getattr(mcp_cfg, "params", {}) or {})
    env_map: dict[str, str] = dict(params.get("env") or {})
    env_map.pop("PLAYWRIGHT_MCP_TARGET_ID", None)
    member_id = member_id.strip()
    env_map.update({
        "PLAYWRIGHT_MCP_TARGET_RESOLVER": resolver,
        "PLAYWRIGHT_MCP_SESSION_ID": session_id,
        "PLAYWRIGHT_MCP_MEMBER_ID": member_id,
        "PLAYWRIGHT_MCP_PANEL_LABEL": label.strip() or member_id,
    })
    clean_allowed = [str(t).strip() for t in (allowed_targets or []) if str(t).strip()]
    if clean_allowed:
        env_map["PLAYWRIGHT_MCP_ALLOWED_TARGETS"] = ",".join(clean_allowed)
    if action_policy.strip().lower() in {"read_only", "guided_auto"}:
        normalized_policy = action_policy.strip().lower()
        env_map["WORKBENCH_ACTION_POLICY"] = normalized_policy
        if normalized_policy == "guided_auto":
            env_map["WORKBENCH_SAFE_INTERACTIVE_PAGER"] = "1"
        else:
            env_map.pop("WORKBENCH_SAFE_INTERACTIVE_PAGER", None)
    if auto_open:
        env_map["PLAYWRIGHT_MCP_AUTO_OPEN"] = "1"
    params["env"] = env_map
    identity_parts: list[Any] = [session_id, member_id]
    if clean_allowed:
        identity_parts.append(clean_allowed)
    identity = json.dumps(identity_parts, ensure_ascii=False, separators=(",", ":"))
    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    new_cfg = mcp_cfg.model_copy(update={
        "params": params,
        "server_id": f"playwright_electron_{key}",
        # Registry ownership is by server_id. Preserve the SDK model-facing
        # namespace and permission classification, without overlong tool names.
        "server_name": "playwright-official",
    })
    return replace(settings, mcp_cfg=new_cfg)


__all__ = [
    "ELECTRON_HOST_PID_ENV",
    "apply_electron_discovery_browser_env",
    "apply_session_sideview_target",
    "electron_discovery_file_path",
    "electron_browser_selected",
    "electron_spawn_host_stale",
    "electron_target_resolver_base",
    "load_electron_browser_endpoints",
]
