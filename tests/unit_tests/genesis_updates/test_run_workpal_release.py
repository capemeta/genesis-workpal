# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unit tests for config-driven WorkPal Windows & Kylin LoongArch64 release launcher."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import run_workpal_release

ROOT = Path(__file__).resolve().parents[3]


def test_kylin_release_wrapper_uses_lf_and_targets_kylin_platform() -> None:
    wrapper = ROOT / "build-kylin-release.sh"
    raw = wrapper.read_bytes()
    assert b"\r\n" not in raw
    text = raw.decode("utf-8")
    assert "run_workpal_release.py" in text
    assert "--platform kylin" in text


def test_windows_release_wrapper_exists_and_invokes_launcher() -> None:
    wrapper = ROOT / "build-win-release.bat"
    text = wrapper.read_text(encoding="utf-8")
    assert "run_workpal_release.py" in text
    assert "--platform windows" in text


def test_example_configs_are_valid_json_with_expected_defaults() -> None:
    release_cfg = json.loads((ROOT / "packaging" / "release-config.example.json").read_text(encoding="utf-8"))
    assert release_cfg["edition"] in ("personal", "enterprise")
    assert isinstance(release_cfg["display_version"], str) and release_cfg["display_version"]
    assert isinstance(release_cfg["build_no"], int) and release_cfg["build_no"] > 0
    assert release_cfg["kylin"]["target"] == "loongarch64-abi1"

    env_cfg = json.loads((ROOT / "packaging" / "genesis-env.local.example.json").read_text(encoding="utf-8"))
    assert env_cfg["schema_version"] == 2
    assert env_cfg["deployment_mode"] == "private"
    assert env_cfg["endpoints"]["update_api_base_url"]
    assert env_cfg["endpoints"]["update_portal_url"]


def test_init_key_and_build_commands_for_windows_and_kylin(tmp_path: Path) -> None:
    key_path = tmp_path / "workpal-release.pem"
    assert run_workpal_release.main(["--init-key", str(key_path)]) == 0
    assert key_path.is_file()
    assert key_path.with_suffix(".pub.pem").is_file()

    env_path = tmp_path / "genesis-env.json"
    env_path.write_text('{"schema_version": 2, "base_url": "http://127.0.0.1:8200"}\n', encoding="utf-8")

    cfg_path = tmp_path / "release-config.local.json"
    cfg_data = {
        "edition": "enterprise",
        "display_version": "0.3.1",
        "build_no": 12,
        "app_id": "com.genesis.workpal.enterprise",
        "release_signing_key": str(key_path),
        "genesis_env_config_path": str(env_path),
        "windows": {"auto_update_enabled": True, "reuse_backend": True},
        "kylin": {"target": "loongarch64-abi1", "skip_pyinstaller": True},
    }
    cfg_path.write_text(json.dumps(cfg_data), encoding="utf-8")

    win_cmd = run_workpal_release.build_command(
        "windows",
        cfg_data,
        config_path=cfg_path,
        project_root=ROOT,
        display_version_override="0.3.2",
        build_no_override=15,
    )
    assert "-DisplayVersion" in win_cmd and "0.3.2" in win_cmd
    assert "-BuildNo" in win_cmd and "15" in win_cmd
    assert "-Edition" in win_cmd and "enterprise" in win_cmd
    assert "-GenesisEnvConfigPath" in win_cmd and str(env_path) in win_cmd
    assert "-AutoUpdateEnabled" in win_cmd
    assert "-ReuseBackend" in win_cmd

    kylin_cmd = run_workpal_release.build_command(
        "kylin",
        cfg_data,
        config_path=cfg_path,
        project_root=ROOT,
    )
    assert kylin_cmd[0] == "bash"
    assert "--target" in kylin_cmd and "loongarch64-abi1" in kylin_cmd
    assert "--display-version" in kylin_cmd and "0.3.1" in kylin_cmd
    assert "--build-no" in kylin_cmd and "12" in kylin_cmd
    assert "--genesis-env-config" in kylin_cmd and str(env_path) in kylin_cmd
    assert "--skip-pyinstaller" in kylin_cmd


def test_missing_config_raises_helpful_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="未找到发布配置文件"):
        run_workpal_release.load_release_config(tmp_path / "does-not-exist.json")


def test_build_no_exceeding_pe_limit_is_rejected(tmp_path: Path) -> None:
    key_path = tmp_path / "k.pem"
    key_path.write_text("dummy", encoding="utf-8")
    cfg_path = tmp_path / "cfg.json"
    cfg_data = {
        "edition": "personal",
        "display_version": "0.2.10",
        "build_no": 70000,
        "app_id": "com.genesis.workpal.personal",
        "release_signing_key": str(key_path),
    }
    with pytest.raises(ValueError, match="65535"):
        run_workpal_release.build_command("windows", cfg_data, config_path=cfg_path, project_root=ROOT)


def test_profile_resolution_precedence_and_isolation(tmp_path: Path) -> None:
    profiles_root = tmp_path / "packaging" / "profiles"
    for name, build_no in (("local", 2), ("test", 1)):
        pdir = profiles_root / name
        pdir.mkdir(parents=True)
        key_file = tmp_path / "packaging" / "keys" / name / "release.pem"
        key_file.parent.mkdir(parents=True, exist_ok=True)
        key_file.write_text("dummy", encoding="utf-8")
        (pdir / "genesis-env.json").write_text(
            json.dumps({"schema_version": 2, "environment_name": f"env-{name}", "base_url": f"https://{name}.example.com"}),
            encoding="utf-8",
        )
        (pdir / "release-config.json").write_text(
            json.dumps({
                "edition": "personal",
                "display_version": "0.2.10",
                "build_no": build_no,
                "app_id": "workpal-personal-example",
                "release_signing_key": f"packaging/keys/{name}/release.pem",
                "genesis_env_config_path": "genesis-env.json",
            }),
            encoding="utf-8",
        )

    assert run_workpal_release.list_available_profiles(tmp_path) == ["local", "test"]

    # Default resolves profiles/local when present
    cfg_path, active = run_workpal_release.resolve_config_target(project_root=tmp_path, env={})
    assert active == "local"
    assert cfg_path == (profiles_root / "local" / "release-config.json").resolve()

    # Env var selects profile
    cfg_path, active = run_workpal_release.resolve_config_target(
        project_root=tmp_path,
        env={"WORKPAL_RELEASE_PROFILE": "test"},
    )
    assert active == "test"
    assert cfg_path == (profiles_root / "test" / "release-config.json").resolve()

    # CLI --profile isolates output dir and resolves profile-local genesis-env.json
    cfg_data = run_workpal_release.load_release_config(cfg_path)
    win_cmd = run_workpal_release.build_command(
        "windows",
        cfg_data,
        config_path=cfg_path,
        project_root=tmp_path,
        profile_name=active,
    )
    out_idx = win_cmd.index("-OutDir") + 1
    expected_out = (tmp_path / "dist" / "workpal-release" / "test" / "personal" / "win-x64-user-exe" / "build-1").resolve()
    assert Path(win_cmd[out_idx]) == expected_out
    env_idx = win_cmd.index("-GenesisEnvConfigPath") + 1
    assert Path(win_cmd[env_idx]) == (profiles_root / "test" / "genesis-env.json").resolve()

    # Mutually exclusive --profile and --config
    with pytest.raises(ValueError, match="不能同时指定"):
        run_workpal_release.resolve_config_target(
            profile="test",
            config_arg="packaging/release-config.local.json",
            project_root=tmp_path,
            env={},
        )

    # Path traversal rejected
    with pytest.raises(ValueError, match="非法"):
        run_workpal_release.resolve_config_target(profile="../evil", project_root=tmp_path, env={})

    # Missing profile raises helpful error listing available profiles
    with pytest.raises(FileNotFoundError, match="local, test"):
        run_workpal_release.resolve_config_target(profile="prod", project_root=tmp_path, env={})
