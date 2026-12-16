"""PyInstaller runtime hook for frozen Linux WorkPal backend executables."""

from __future__ import annotations

try:
    from jiuwenswarm.genesis_linux.runtime_env import configure_linux_frozen_environment

    configure_linux_frozen_environment()
except Exception:  # noqa: BLE001 - never block frozen startup if hook fails
    pass
