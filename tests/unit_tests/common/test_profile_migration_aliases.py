# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Profile migration must never absorb a compatibility alias into itself."""

import os

import pytest

from jiuwenswarm.common import paths


@pytest.fixture
def without_compat_symlink_setup(monkeypatch):
    """Exercise data moves with real file locks and junctions without requesting elevation."""
    monkeypatch.setattr(paths, "_win32_ensure_symlink_capability", lambda _root: None)
    monkeypatch.setattr(paths, "_ensure_legacy_compat_symlinks", lambda _root: None)


@pytest.mark.skipif(os.name != "nt", reason="Real Windows directory junctions")
@pytest.mark.parametrize("alias_kind", ["agent-child", "workspace"])
def test_profile_migration_preserves_data_reached_through_junction(
    tmp_path, monkeypatch, alias_kind, without_compat_symlink_setup,
):
    import _winapi

    root = tmp_path / "data"
    profile = root / "profile"
    sessions = profile / "agent" / "sessions"
    saved = sessions / "saved-team"
    saved.mkdir(parents=True)
    empty = saved / "empty-directory"
    empty.mkdir()
    metadata = saved / "metadata.json"
    history = saved / "history.jsonl"
    metadata.write_text('{"session_id":"saved-team","team_name":"owner"}', encoding="utf-8")
    history.write_text('{"role":"user","content":"saved input"}\n', encoding="utf-8")
    expected = {item.name: item.read_bytes() for item in (metadata, history)}
    if alias_kind == "agent-child":
        (root / "agent").mkdir()
        _winapi.CreateJunction(str(sessions), str(root / "agent" / "sessions"))
    else:
        _winapi.CreateJunction(str(profile), str(root / "workspace"))

    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(root))
    monkeypatch.setattr(paths, "_workspace_base_dir", root)
    monkeypatch.setattr(paths, "_partition_migration_done", False)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)
    paths.migrate_profile_data_root_layout()

    assert metadata.read_bytes() == expected[metadata.name]
    assert history.read_bytes() == expected[history.name]
    assert empty.is_dir()


@pytest.mark.skipif(os.name != "nt", reason="Real Windows directory junctions")
def test_cleanup_preserves_workspace_compatibility_junction(tmp_path, monkeypatch):
    import _winapi
    from jiuwenswarm.common import utils

    profile = tmp_path / "profile"
    profile.mkdir()
    saved = profile / "saved.txt"
    saved.write_text("saved", encoding="utf-8")
    alias = tmp_path / "workspace"
    _winapi.CreateJunction(str(profile), str(alias))

    def fail_if_removed(*args, **kwargs):
        pytest.fail("Legacy cleanup must not attempt to remove a compatibility junction")

    monkeypatch.setattr(utils.shutil, "rmtree", fail_if_removed)
    utils.cleanup_team_files(tmp_path)

    assert alias.samefile(profile)
    assert saved.read_text(encoding="utf-8") == "saved"


def test_file_absorption_preserves_the_same_entry(tmp_path):
    saved = tmp_path / "metadata.json"
    saved.write_bytes(b"saved metadata")

    paths._migrate_absorb_file(saved, saved)

    assert saved.read_bytes() == b"saved metadata"


def test_file_absorption_still_removes_a_distinct_duplicate(tmp_path):
    old = tmp_path / "old.json"
    new = tmp_path / "new.json"
    old.write_bytes(b"same content")
    new.write_bytes(b"same content")

    paths._migrate_absorb_file(old, new)

    assert not old.exists()
    assert new.read_bytes() == b"same content"


def test_file_absorption_skips_windows_sharing_violation_and_keeps_other_errors(
    tmp_path, monkeypatch, caplog,
):
    old = tmp_path / "old.log"
    new = tmp_path / "new.log"
    old.write_bytes(b"same")
    new.write_bytes(b"same")

    monkeypatch.setattr(paths.os, "name", "nt")

    def raise_sharing_violation(self):
        err = PermissionError(13, "file in use", str(self))
        err.winerror = 32
        raise err

    monkeypatch.setattr(paths.Path, "unlink", raise_sharing_violation)
    with caplog.at_level("WARNING", logger=paths.logger.name):
        paths._migrate_absorb_file(old, new)

    assert old.exists()
    assert new.read_bytes() == b"same"
    assert any("skipping in-use duplicate file" in rec.message for rec in caplog.records)

    def raise_access_denied(self):
        err = PermissionError(13, "access denied", str(self))
        err.winerror = 5
        raise err

    monkeypatch.setattr(paths.Path, "unlink", raise_access_denied)
    with pytest.raises(PermissionError):
        paths._migrate_absorb_file(old, new)


@pytest.mark.skipif(os.name != "nt", reason="Real Windows file sharing lock")
def test_profile_migration_continues_when_legacy_core_log_is_in_use(
    tmp_path, monkeypatch, caplog, without_compat_symlink_setup,
):
    root = tmp_path / "data"
    legacy_interface = root / "logs" / "logs" / "interface" / "jiuwen_interface.log"
    legacy_run = root / "logs" / "logs" / "run" / "jiuwen.log"
    core_interface = root / "logs" / "core" / "interface" / "jiuwen_interface.log"
    legacy_interface.parent.mkdir(parents=True)
    legacy_run.parent.mkdir(parents=True)
    core_interface.parent.mkdir(parents=True)
    legacy_interface.write_bytes(b"")
    core_interface.write_bytes(b"")
    legacy_run.write_bytes(b"run-log-entry\n")

    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(root))
    monkeypatch.setattr(paths, "_workspace_base_dir", root)
    monkeypatch.setattr(paths, "_partition_migration_done", False)
    monkeypatch.setattr(paths, "_legacy_migration_done", False)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)

    # Hold the legacy interface log open without FILE_SHARE_DELETE, matching a
    # live Python FileHandler on Windows.
    with legacy_interface.open("a", encoding="utf-8"):
        with caplog.at_level("WARNING", logger=paths.logger.name):
            paths.migrate_profile_data_root_layout()

    assert (root / "logs" / "core" / "run" / "jiuwen.log").read_bytes() == b"run-log-entry\n"
    assert not legacy_run.exists()
    assert not any(rec.levelname == "ERROR" for rec in caplog.records)
    assert any("skipping in-use" in rec.message for rec in caplog.records)


def test_ensure_openjiuwen_core_logging_pins_once_and_respects_preloaded_sdk(monkeypatch):
    import sys
    from jiuwenswarm.common import utils

    calls: list[int | None] = []
    monkeypatch.setattr(utils, "_openjiuwen_core_logging_configured", False)
    monkeypatch.setattr(
        utils,
        "configure_openjiuwen_core_logging",
        lambda *, suppress_level=None: calls.append(suppress_level) or False,
    )

    # When openjiuwen.core.common.logging is already loaded, skip reconfiguration.
    monkeypatch.setitem(sys.modules, "openjiuwen.core.common.logging", object())
    utils.ensure_openjiuwen_core_logging()
    assert calls == []

    # When unloaded, configure exactly once across repeated calls.
    monkeypatch.setattr(utils, "_openjiuwen_core_logging_configured", False)
    monkeypatch.delitem(sys.modules, "openjiuwen.core.common.logging", raising=False)
    utils.ensure_openjiuwen_core_logging()
    utils.ensure_openjiuwen_core_logging()
    assert calls == [None]


def test_symphony_config_import_pins_core_logs_without_creating_logs_logs(tmp_path):
    import subprocess
    import sys

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    env = os.environ.copy()
    env["JIUWENSWARM_DATA_DIR"] = str(data_dir)
    result = subprocess.run(
        [sys.executable, "-c", "import jiuwenswarm.common.symphony_config"],
        cwd=str(data_dir),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.returncode == 0
    assert not (data_dir / "logs" / "logs").exists()
    assert (data_dir / "logs" / "core").is_dir()


def test_profile_migration_preserves_prepared_log_directories(
    tmp_path, monkeypatch, without_compat_symlink_setup,
):
    import logging

    root = tmp_path / "data"
    agent_logs = root / "logs" / "agent"
    gateway_logs = root / "logs" / "gateway"
    for directory in (agent_logs, gateway_logs):
        directory.mkdir(parents=True)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(root))
    monkeypatch.setattr(paths, "_workspace_base_dir", root)
    monkeypatch.setattr(paths, "_partition_migration_done", False)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)
    # Compatibility aliases must not be needed to recreate another process's
    # already prepared logging directories after migration.
    paths.migrate_profile_data_root_layout()

    for directory in (agent_logs, gateway_logs):
        handler = logging.FileHandler(directory / "gateway.log", encoding="utf-8")
        try:
            handler.emit(logging.makeLogRecord({"msg": "gateway ready", "levelno": logging.INFO}))
        finally:
            handler.close()
        assert "gateway ready" in (directory / "gateway.log").read_text(encoding="utf-8")
