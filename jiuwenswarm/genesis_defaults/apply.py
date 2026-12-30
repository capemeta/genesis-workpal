"""Apply WorkPal standalone defaults onto newly initialized config.yaml and .env files."""

from __future__ import annotations

import logging
import os
from pathlib import Path
import re
import tempfile
from typing import Any

from jiuwenswarm.genesis_defaults.loader import load_workpal_defaults

logger = logging.getLogger(__name__)


def _deep_merge_in_place(target: Any, patch: dict[str, Any]) -> None:
    """Recursively merge *patch* into *target* while preserving ruamel.yaml comments."""
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _deep_merge_in_place(target[key], value)
        else:
            target[key] = value


def apply_workpal_config_defaults(config_path: Path) -> bool:
    """Merge workpal-defaults.json['config_yaml'] into a freshly created config.yaml.

    Only called when config.yaml was newly initialized from the template, so
    existing user customizations on upgrade are never overwritten.
    """
    defaults = load_workpal_defaults().get("config_yaml")
    if not isinstance(defaults, dict) or not defaults:
        return False
    if not config_path.is_file():
        return False

    try:
        from ruamel.yaml import YAML

        yaml = YAML()
        yaml.preserve_quotes = True
        yaml.default_flow_style = False
        yaml.indent(mapping=2, sequence=4, offset=2)
        yaml.width = 4096
        with config_path.open("r", encoding="utf-8") as handle:
            data = yaml.load(handle)
        if not isinstance(data, dict):
            return False
        _deep_merge_in_place(data, defaults)

        fd, tmp_name = tempfile.mkstemp(prefix="workpal_cfg_", suffix=".tmp", dir=str(config_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                yaml.dump(data, out)
            os.replace(tmp_name, config_path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to apply WorkPal config defaults to %s: %s", config_path, exc)
        return False


def apply_workpal_env_defaults(env_path: Path) -> bool:
    """Apply workpal-defaults.json['env'] keys into a freshly created .env file."""
    env_defaults = load_workpal_defaults().get("env")
    if not isinstance(env_defaults, dict) or not env_defaults:
        return False
    if not env_path.is_file():
        return False

    try:
        raw_text = env_path.read_text(encoding="utf-8-sig")
        lines = raw_text.splitlines()
        updated_keys: set[str] = set()
        new_lines: list[str] = []

        for line in lines:
            matched_key: str | None = None
            stripped = line.strip()
            for key, val in env_defaults.items():
                if not isinstance(key, str) or not key.strip():
                    continue
                if re.match(rf"^(?:#\s*)?{re.escape(key)}\s*=", stripped):
                    matched_key = key
                    break
            if matched_key is not None and matched_key not in updated_keys:
                value_str = str(env_defaults[matched_key]).strip()
                new_lines.append(f'{matched_key}="{value_str}"')
                updated_keys.add(matched_key)
            else:
                new_lines.append(line)

        missing = [
            f'{key}="{str(val).strip()}"'
            for key, val in env_defaults.items()
            if isinstance(key, str) and key.strip() and key not in updated_keys
        ]
        if missing:
            if new_lines and new_lines[-1].strip():
                new_lines.append("")
            new_lines.append("# WorkPal installation defaults")
            new_lines.extend(missing)

        content = "\n".join(new_lines) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix="workpal_env_", suffix=".tmp", dir=str(env_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(content)
            os.replace(tmp_name, env_path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to apply WorkPal env defaults to %s: %s", env_path, exc)
        return False
