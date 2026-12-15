"""Feature flag evaluation for WorkPal Office editing & AI collaboration (§9).

Controls independent rollout gates:
- ``office.editor``   — master switch for opening new online editing sessions
- ``office.sheet``    — Excel (.xlsx) editing gate
- ``office.word``     — Word (.docx) editing gate (Phase 2, default off)
- ``office.slides``   — PowerPoint (.pptx) editing gate (Phase 3, default off)
- ``office.aiEdit``   — controlled AI proposal/apply gate
- ``office.pdfStudy`` — PDF study/citation gate (Phase 2, default off)

When a flag is disabled while an editor already holds an active dirty session,
only opening *new* sessions is blocked; existing sessions enter winding-down mode
and retain Save, Save As, and recovery capabilities.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

OFFICE_FLAG_NAMES: tuple[str, ...] = (
    "office.editor",
    "office.sheet",
    "office.word",
    "office.slides",
    "office.aiEdit",
    "office.pdfStudy",
)

DEFAULT_OFFICE_FLAGS: dict[str, bool] = {
    "office.editor": True,
    "office.sheet": True,
    "office.word": True,
    "office.slides": True,
    "office.aiEdit": True,
    "office.pdfStudy": True,
}

_RUNTIME_OVERRIDES: dict[str, bool] = {}


def _parse_bool(raw: Any) -> bool | None:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int):
        return raw != 0
    if isinstance(raw, str):
        val = raw.strip().lower()
        if val in {"1", "true", "yes", "on"}:
            return True
        if val in {"0", "false", "no", "off"}:
            return False
    return None


def _env_var_for_flag(flag_name: str) -> str:
    return "WORKPAL_OFFICE_FLAG_" + flag_name.replace(".", "_").upper()


def _load_config_file_flags(config_path: Path | None = None) -> dict[str, bool]:
    path = config_path
    if path is None:
        try:
            from jiuwenswarm.common.paths import get_config_dir

            path = Path(get_config_dir()) / "office_flags.json"
        except Exception:
            return {}
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    parsed: dict[str, bool] = {}
    for name in OFFICE_FLAG_NAMES:
        if name in raw:
            b = _parse_bool(raw[name])
            if b is not None:
                parsed[name] = b
    return parsed


def get_office_feature_flags(config_path: Path | None = None) -> dict[str, bool]:
    """Return effective feature flags (defaults < config file < env < runtime test overrides)."""
    flags = dict(DEFAULT_OFFICE_FLAGS)
    flags.update(_load_config_file_flags(config_path))

    raw_json = os.environ.get("WORKPAL_OFFICE_FLAGS", "").strip()
    if raw_json:
        try:
            env_map = json.loads(raw_json)
            if isinstance(env_map, dict):
                for name in OFFICE_FLAG_NAMES:
                    if name in env_map:
                        b = _parse_bool(env_map[name])
                        if b is not None:
                            flags[name] = b
        except Exception:
            pass

    for name in OFFICE_FLAG_NAMES:
        env_val = os.environ.get(_env_var_for_flag(name))
        if env_val is not None:
            b = _parse_bool(env_val)
            if b is not None:
                flags[name] = b

    flags.update(_RUNTIME_OVERRIDES)
    return flags


def is_office_flag_enabled(flag_name: str, config_path: Path | None = None) -> bool:
    """Return whether a specific Office feature flag is currently enabled."""
    flags = get_office_feature_flags(config_path)
    return bool(flags.get(flag_name, False))


def set_office_flag_overrides_for_testing(overrides: dict[str, bool] | None) -> None:
    """Set or clear in-process flag overrides (for deterministic unit testing)."""
    _RUNTIME_OVERRIDES.clear()
    if overrides:
        for key, value in overrides.items():
            if key in DEFAULT_OFFICE_FLAGS:
                _RUNTIME_OVERRIDES[key] = bool(value)
