"""Unit tests for isolated Linux frozen runtime environment helpers."""

from __future__ import annotations

import os
from pathlib import Path

from jiuwenswarm.genesis_linux.runtime_env import (
    configure_linux_frozen_environment,
    detect_linux_ime_env,
    find_bundled_node_bin,
)


def test_find_bundled_node_bin_supports_electron_and_standalone_layouts(
    tmp_path: Path,
) -> None:
    electron_backend = tmp_path / "opt" / "workpal" / "resources" / "backend"
    electron_backend.mkdir(parents=True)
    electron_exe = electron_backend / "workswarm"
    electron_exe.write_bytes(b"")
    electron_node_bin = tmp_path / "opt" / "workpal" / "resources" / "node-runtime" / "bin"
    electron_node_bin.mkdir(parents=True)
    (electron_node_bin / "node").write_bytes(b"")

    assert find_bundled_node_bin(electron_exe) == electron_node_bin.resolve()

    standalone_dir = tmp_path / "standalone"
    standalone_dir.mkdir()
    standalone_exe = standalone_dir / "workswarm"
    standalone_exe.write_bytes(b"")
    standalone_node_bin = standalone_dir / "runtime" / "node-runtime" / "bin"
    standalone_node_bin.mkdir(parents=True)
    (standalone_node_bin / "node").write_bytes(b"")

    assert find_bundled_node_bin(standalone_exe) == standalone_node_bin.resolve()


def test_configure_linux_frozen_environment_is_idempotent_and_linux_only(
    tmp_path: Path,
) -> None:
    backend_dir = tmp_path / "resources" / "backend"
    backend_dir.mkdir(parents=True)
    exe_path = backend_dir / "workswarm"
    exe_path.write_bytes(b"")
    node_bin = tmp_path / "resources" / "node-runtime" / "bin"
    node_bin.mkdir(parents=True)
    (node_bin / "node").write_bytes(b"")

    win_env: dict[str, str] = {"PATH": "/usr/bin"}
    assert (
        configure_linux_frozen_environment(
            exe_path,
            win_env,
            platform_name="win32",
            frozen=True,
        )
        == {}
    )
    assert win_env == {"PATH": "/usr/bin"}

    linux_env: dict[str, str] = {"PATH": "/usr/bin"}
    applied = configure_linux_frozen_environment(
        exe_path,
        linux_env,
        platform_name="linux",
        frozen=True,
    )
    expected_node = str(node_bin.resolve())
    assert linux_env["PATH"].split(os.pathsep)[0] == expected_node
    assert applied["PYTHONUTF8"] == "1"
    assert applied["PYTHONIOENCODING"] == "utf-8"

    # Calling a second time must not duplicate the bundled node bin in PATH.
    configure_linux_frozen_environment(
        exe_path,
        linux_env,
        platform_name="linux",
        frozen=True,
    )
    assert linux_env["PATH"].split(os.pathsep).count(expected_node) == 1


def test_detect_linux_ime_env_prioritizes_fcitx_and_preserves_existing() -> None:
    assert detect_linux_ime_env(["fcitx", "dbus-daemon"], env={}) == {
        "GTK_IM_MODULE": "fcitx",
        "QT_IM_MODULE": "fcitx",
        "XMODIFIERS": "@im=fcitx",
    }
    assert detect_linux_ime_env(["ibus-daemon"], env={"GTK_IM_MODULE": "fcitx"}) == {
        "QT_IM_MODULE": "ibus",
        "XMODIFIERS": "@im=ibus",
    }
    assert detect_linux_ime_env(
        ["fcitx5"],
        env={
            "GTK_IM_MODULE": "fcitx",
            "QT_IM_MODULE": "fcitx",
            "XMODIFIERS": "@im=fcitx",
        },
    ) == {}
