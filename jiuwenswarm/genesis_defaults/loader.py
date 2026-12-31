"""Load WorkPal standalone installation default settings from workpal-defaults.json."""

from __future__ import annotations

from copy import deepcopy
import json
import logging
import os
from pathlib import Path
import sys
import threading
from typing import Any

logger = logging.getLogger(__name__)

WORKPAL_DEFAULTS_FILENAME = "workpal-defaults.json"
_CACHE_LOCK = threading.RLock()
_CACHED_SOURCE: str | None = None
_CACHED_DATA: dict[str, Any] | None = None

_FALLBACK_DEFAULTS: dict[str, Any] = {
    "schema_version": 1,
    "profile_name": "workpal-default",
    "config_yaml": {
        "memory": {"builtin": {"jiuwen": {"portal": {"enabled": False}}}},
        "symphony": {
            "retrieval": {"enabled": True},
            "orchestration": {"experience": {"enabled": True}},
        },
        "react": {
            "evolution": {"skill_evolution": False},
            "ttse": {"enabled": False},
            "subagents": {"cua_agent": {"enabled": True}},
        },
        "browser": {"headless": False, "decision": {"mode": "llm"}},
        "a2ui": {"enabled": True},
        "trajectory_ui": {"enabled": False, "diagnosis_enabled": False},
        "experimental": {"team_organization_ui_enabled": True},
        "progressive_tool_enabled": True,
        "progressive_tool_optimize": True,
        "modes": {"team": {"jiuwen_team": {"dispatch_mode": "autonomous"}}},
        "rea": {"enabled": False},
        "rsi": {"enabled": False},
    },
    "env": {
        "FREE_SEARCH_DDG_ENABLED": "true",
        "FREE_SEARCH_BING_ENABLED": "true",
    },
    "personal_context": {
        "master_enabled": False,
        "collection_enabled": False,
        "agent_use_enabled": False,
    },
    "multimodal": {
        "vision_auto_enable": True,
        "vision_auto_bind_from_genesis": True,
    },
    "desktop": {
        "auto_launch": True,
    },
}


def _candidate_defaults_paths() -> list[Path]:
    candidates: list[Path] = []
    env_override = (os.environ.get("WORKPAL_DEFAULTS_PATH") or "").strip()
    if env_override:
        candidates.append(Path(env_override).expanduser())
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir / WORKPAL_DEFAULTS_FILENAME)
        candidates.append(exe_dir.parent / "app" / WORKPAL_DEFAULTS_FILENAME)
        candidates.append(exe_dir / "resources" / WORKPAL_DEFAULTS_FILENAME)
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "jiuwenswarm" / "resources" / WORKPAL_DEFAULTS_FILENAME)
    package_resource = Path(__file__).resolve().parent.parent / "resources" / WORKPAL_DEFAULTS_FILENAME
    candidates.append(package_resource)
    return candidates


def reset_workpal_defaults_cache() -> None:
    """Clear in-memory cached defaults (used by tests or after env path changes)."""
    global _CACHED_SOURCE, _CACHED_DATA
    with _CACHE_LOCK:
        _CACHED_SOURCE = None
        _CACHED_DATA = None


def load_workpal_defaults() -> dict[str, Any]:
    """Load WorkPal standalone defaults JSON with safe built-in fallback."""
    global _CACHED_SOURCE, _CACHED_DATA
    env_override = (os.environ.get("WORKPAL_DEFAULTS_PATH") or "").strip()
    with _CACHE_LOCK:
        if _CACHED_DATA is not None and _CACHED_SOURCE == env_override:
            return deepcopy(_CACHED_DATA)

        loaded: dict[str, Any] | None = None
        for path in _candidate_defaults_paths():
            if not path.is_file():
                continue
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    loaded = raw
                    break
                logger.warning("WorkPal defaults at %s is not a JSON object; skipping", path)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Failed to parse WorkPal defaults at %s: %s", path, exc)

        if loaded is None:
            loaded = deepcopy(_FALLBACK_DEFAULTS)
        _CACHED_SOURCE = env_override
        _CACHED_DATA = loaded
        return deepcopy(loaded)


def get_config_yaml_default(path: tuple[str, ...], fallback: Any = None) -> Any:
    """Query a nested default value inside workpal-defaults.json['config_yaml']."""
    data = load_workpal_defaults().get("config_yaml")
    current: Any = data
    for segment in path:
        if not isinstance(current, dict) or segment not in current:
            return fallback
        current = current[segment]
    return current


def get_env_default(key: str, fallback: str = "") -> str:
    """Query a default environment variable value inside workpal-defaults.json['env']."""
    env_map = load_workpal_defaults().get("env")
    if isinstance(env_map, dict) and key in env_map and env_map[key] is not None:
        return str(env_map[key]).strip()
    return fallback


def get_personal_context_defaults() -> dict[str, bool]:
    """Return initial default flags for personal_context.yaml."""
    raw = load_workpal_defaults().get("personal_context")
    raw = raw if isinstance(raw, dict) else {}
    master = bool(raw.get("master_enabled", False))
    collection = bool(raw.get("collection_enabled", master))
    agent_use = bool(raw.get("agent_use_enabled", False))
    if not master:
        collection = False
        agent_use = False
    return {
        "master_enabled": master,
        "collection_enabled": collection,
        "agent_use_enabled": agent_use,
    }


def get_multimodal_defaults() -> dict[str, bool]:
    """Return default multimodal activation policy flags."""
    raw = load_workpal_defaults().get("multimodal")
    raw = raw if isinstance(raw, dict) else {}
    return {
        "vision_auto_enable": bool(raw.get("vision_auto_enable", True)),
        "vision_auto_bind_from_genesis": bool(raw.get("vision_auto_bind_from_genesis", True)),
    }


def get_desktop_defaults() -> dict[str, bool]:
    """Return default desktop shell preferences (e.g. launch at login)."""
    raw = load_workpal_defaults().get("desktop")
    raw = raw if isinstance(raw, dict) else {}
    return {
        "auto_launch": bool(raw.get("auto_launch", True)),
    }
