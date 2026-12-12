# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Verify built-in tool discovery and message catalogs in the frozen backend."""

import argparse
import logging
import sys
from importlib import import_module
from pathlib import Path

def verify_swarm_resources_bundle() -> None:
    """Check resources whose absence silently disables user-facing features."""
    if not getattr(sys, "frozen", False):
        raise RuntimeError("Swarm resources verification must run inside the frozen executable")
    tools = import_module("jiuwenswarm.agents.harness.common.tools")
    registry = import_module("jiuwenswarm.agents.harness.common.tools.builtin_tool_registry")
    discovered = {spec.name for spec in registry.discover_builtin_tool_specs()}
    if "diff_files" not in discovered or "diff_files" not in tools.__all__:
        raise RuntimeError("Frozen built-in tool discovery is missing diff_files")

    translate = import_module("jiuwenswarm.common.i18n.translate")
    catalog = Path(translate.__file__).resolve().parent / "catalog"
    for language in ("en", "zh"):
        if not (catalog / f"{language}.yaml").is_file():
            raise RuntimeError(f"Missing frozen i18n catalog: {language}")
        message_id = "tools.send_file.sent"
        if translate.t(message_id, language=language, count=2) == message_id:
            raise RuntimeError(f"Frozen i18n translation failed: {language}")


def run_isolated(executable: Path) -> int:
    """Isolate configuration before the frozen entrypoint initializes paths."""
    if __package__:
        from .verify_frozen_script import run_frozen_script
    else:
        from verify_frozen_script import run_frozen_script

    return run_frozen_script(executable, Path(__file__), "Swarm resources")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if getattr(sys, "frozen", False):
        verify_swarm_resources_bundle()
        logging.info("Swarm resources frozen bundle verification passed")
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", required=True, type=Path)
    return run_isolated(parser.parse_args().executable)


if __name__ == "__main__":
    raise SystemExit(main())
