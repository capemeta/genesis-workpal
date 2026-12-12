# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Verify Gateway imports and physical extension resources in the frozen backend."""

import argparse
import logging
import os
import sys
from importlib import import_module
from importlib.metadata import version
from importlib.util import find_spec
from pathlib import Path

_EXTENSION_FILES = ("extension.yaml", "extension.py")
_LEGACY_ADX_REQUIRED_ENV = "JIUWENSWARM_VERIFY_LEGACY_ADX"


def verify_gateway_extensions() -> None:
    """Exercise the package's file-based loader without starting extensions."""
    package = import_module("agent_gateway")
    import_module("agent_gateway.app_gateway")
    version("agent-gateway")
    extension_loader = import_module("agent_gateway.extensions.loader").ExtensionLoader

    class VerificationLoader(extension_loader):
        """Expose import-only verification without registering or starting plugins."""

        @classmethod
        def import_entry(cls, root: Path):
            return cls._import_module(root)

    loader = VerificationLoader
    extension_dir = Path(package.__file__).resolve().parent / "extensions"
    # The launcher detects legacy ADX in the installed dependency before examining the bundle.
    expected_extensions = ["agentos", "runtime_management_extension"]
    if os.environ.get(_LEGACY_ADX_REQUIRED_ENV) == "1":
        expected_extensions.append("adx")
    for name in expected_extensions:
        root = extension_dir / name
        for filename in _EXTENSION_FILES:
            if not (root / filename).is_file():
                raise RuntimeError(f"Missing frozen Gateway extension resource: {root / filename}")
        if not loader.load_manifest(root):
            raise RuntimeError(f"Empty frozen Gateway extension manifest: {root}")
        module = loader.import_entry(root)
        if not callable(getattr(module, "register_extensions", None)):
            raise RuntimeError(f"Missing Gateway extension registration entry: {root}")


def verify_gateway_adapter_bundle() -> None:
    """Fail if a lazy adapter implementation or its imports was not frozen."""
    if not getattr(sys, "frozen", False):
        raise RuntimeError("Gateway adapter verification must run inside the frozen executable")
    gateway_adapter = import_module("jiuwenswarm.server.runtime.gateway_adapter")
    for export_name in gateway_adapter.__all__:
        getattr(gateway_adapter, export_name)
    # The Front port can be ready before this lazy backend import succeeds.
    for module_name in (
        "jiuwenswarm.server.agent_ws_server",
        "agent_gateway.app_gateway",
        "agent_gateway.channel_manager.im_platforms.welink.welink_runtime",
        "openjiuwen.harness.persistent_agent",
        "openjiuwen_runtime.foundation.security.link_mtls_config",
        "jiuwenswarm.server.jiuwenmate.agent_mail_local_provider",
        "jiuwenswarm.server.jiuwenmate.dingtalk_cli_local_provider",
        "jiuwenswarm.gateway.channel_manager.web.rea_setup_handlers",
    ):
        import_module(module_name)
    verify_gateway_extensions()


def run_isolated(executable: Path) -> int:
    """Set paths before the frozen entrypoint can import or cache user settings."""
    if __package__:
        from .verify_frozen_script import run_frozen_script
    else:
        from verify_frozen_script import run_frozen_script

    gateway_spec = find_spec("agent_gateway")
    if gateway_spec is None or not gateway_spec.submodule_search_locations:
        raise RuntimeError("Cannot find the installed Gateway package to verify its frozen extensions")
    require_adx = any(
        (Path(package_dir) / "extensions" / "adx" / filename).is_file()
        for package_dir in gateway_spec.submodule_search_locations
        for filename in _EXTENSION_FILES
    )
    env = os.environ.copy()
    env[_LEGACY_ADX_REQUIRED_ENV] = "1" if require_adx else "0"
    return run_frozen_script(
        executable, Path(__file__), "Gateway", environment=env, gateway_log_dir="logs/agent",
    )


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if getattr(sys, "frozen", False):
        verify_gateway_adapter_bundle()
        logging.getLogger(__name__).info("Gateway adapter frozen bundle verification passed")
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", required=True, type=Path)
    args = parser.parse_args()
    return run_isolated(args.executable)


if __name__ == "__main__":
    raise SystemExit(main())
