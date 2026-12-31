# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Regression tests for Windows uninstall helpers and untrusted junction safety."""

from __future__ import annotations

import os
from pathlib import Path
import sys

import pytest

from jiuwenswarm.common import paths
from jiuwenswarm.common.windows_upgrade_config import (
    RESTORE_CONFIG_FLAG,
    is_windows_installer_helper,
)


@pytest.mark.parametrize(
    "flag, expected",
    [
        (RESTORE_CONFIG_FLAG, True),
        ("--desktop-reset-external-cli-config", True),
        ("--desktop-remove-office-addins", True),
        ("--desktop-run-agent", False),
        ("--desktop-prepare-runtime-workspace", False),
    ],
)
def test_windows_installer_helper_matches_setup_and_uninstall_flags(
    monkeypatch: pytest.MonkeyPatch,
    flag: str,
    expected: bool,
) -> None:
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "argv", ["workswarm.exe", flag])
    assert is_windows_installer_helper() is expected


def test_windows_installer_helper_false_when_not_frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(sys, "argv", ["workswarm.exe", "--desktop-reset-external-cli-config"])
    assert is_windows_installer_helper() is False


def test_compat_link_checks_do_not_traverse_untrusted_junction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / ".jiuwenswarm"
    profile = root / "profile"
    profile.mkdir(parents=True)
    blocked_junction = root / "workspace"

    orig_exists = Path.exists
    orig_is_migration_link = paths._is_migration_link

    def fake_is_migration_link(p: Path) -> bool:
        if p == blocked_junction:
            return True
        return orig_is_migration_link(p)

    def fake_exists(self: Path) -> bool:
        if self == blocked_junction:
            err = OSError("untrusted mount point")
            err.winerror = 448
            raise err
        return orig_exists(self)

    monkeypatch.setattr(paths, "_is_migration_link", fake_is_migration_link)
    monkeypatch.setattr(Path, "exists", fake_exists)

    # _ensure_compat_symlink must short-circuit via _is_migration_link without stat/exists.
    paths._ensure_compat_symlink(blocked_junction, Path("profile"))

    # _compat_links_missing must not raise WinError 448 on blocked_junction.
    paths._compat_links_missing(root)

    # _has_unmigrated_legacy_layout must not raise WinError 448 on blocked_junction.
    assert paths._has_unmigrated_legacy_layout(root) is False
