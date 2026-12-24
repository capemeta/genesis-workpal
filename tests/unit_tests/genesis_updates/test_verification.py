"""P0-4 本地安装保护：摘要、TUF 配置、Windows 签名/发布者/原生版本 fail-closed。"""
from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.genesis_updates.verification import (
    VerificationError,
    verify_staged_artifact,
    verify_windows_artifact,
)


def _file(tmp_path: Path, data: bytes = b"installer-bytes") -> Path:
    path = tmp_path / "setup.exe"
    path.write_bytes(data)
    return path


def test_windows_signature_publisher_and_native_version_are_all_checked(tmp_path: Path) -> None:
    artifact = _file(tmp_path)
    ok = lambda _path: {"valid": True, "status": "Valid", "publisher": "WorkPal Publisher", "productVersion": "0.2.10.232"}
    verify_windows_artifact(
        artifact, expected_publisher="WorkPal Publisher",
        expected_native_version="0.2.10.232", authenticode_runner=ok,
    )
    with pytest.raises(VerificationError) as missing:
        verify_windows_artifact(artifact, expected_publisher="", expected_native_version="0.2.10.232", authenticode_runner=ok)
    assert missing.value.code == "VERIFICATION_CONFIG_MISSING"
    with pytest.raises(VerificationError) as invalid:
        verify_windows_artifact(
            artifact, expected_publisher="WorkPal Publisher", expected_native_version="0.2.10.232",
            authenticode_runner=lambda _p: {"valid": False, "status": "NotSigned", "publisher": "WorkPal Publisher"},
        )
    assert invalid.value.code == "SIGNATURE_INVALID"
    with pytest.raises(VerificationError) as publisher:
        verify_windows_artifact(
            artifact, expected_publisher="WorkPal Publisher", expected_native_version="0.2.10.232",
            authenticode_runner=lambda _p: {**ok(_p), "publisher": "Other Publisher"},
        )
    assert publisher.value.code == "PUBLISHER_MISMATCH"
    with pytest.raises(VerificationError) as version:
        verify_windows_artifact(
            artifact, expected_publisher="WorkPal Publisher", expected_native_version="0.2.10.232",
            authenticode_runner=lambda _p: {**ok(_p), "productVersion": "0.2.10.231"},
        )
    assert version.value.code == "NATIVE_VERSION_MISMATCH"


def test_staged_artifact_requires_tuf_and_windows_config_and_checks_digest(tmp_path: Path) -> None:
    artifact = _file(tmp_path)
    data = artifact.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    attempt = {"sha256": sha, "package_type": "exe", "native_version": "0.2.10.232"}
    with pytest.raises(VerificationError) as missing:
        verify_staged_artifact(artifact, attempt)
    assert missing.value.code == "VERIFICATION_CONFIG_MISSING"

    root = tmp_path / "root.json"
    root.write_text("{}", encoding="utf-8")
    verified_attempt = {
        **attempt,
        "verification": {
            "tuf": {
                "metadata_dir": str(tmp_path / "metadata"),
                "metadata_base_url": "https://repo.example.test/metadata/",
                "target_path": "workpal/pkg/setup.exe",
                "bootstrap_root_path": str(root),
                "expected": {"build_no": 232},
            },
            "windows": {"publisher": "WorkPal Publisher"},
        },
    }
    calls = []
    def tuf_verify(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(sha256=sha, build_no=232)
    result = verify_staged_artifact(
        artifact, verified_attempt, tuf_verifier=tuf_verify,
        authenticode_runner=lambda _p: {"valid": True, "status": "Valid", "publisher": "WorkPal Publisher", "productVersion": "0.2.10.232"},
    )
    assert result["ok"] is True and result["build_no"] == 232
    assert calls and calls[0]["artifact_path"] == artifact

    tampered = {**verified_attempt, "sha256": "0" * 64}
    with pytest.raises(VerificationError) as replaced:
        verify_staged_artifact(artifact, tampered)
    assert replaced.value.code == "TARGET_REPLACED"


def test_windows_advisory_mode_warns_without_blocking_and_still_blocks_tamper_and_version_mismatch(tmp_path: Path) -> None:
    artifact = _file(tmp_path)
    data = artifact.read_bytes()
    sha = hashlib.sha256(data).hexdigest()

    # 1) 未签名包在 advisory 模式下告警但不阻断
    unsigned_res = verify_windows_artifact(
        artifact,
        expected_publisher="",
        expected_native_version="0.2.10.232",
        require_signature=False,
        authenticode_runner=lambda _p: {"valid": False, "status": "NotSigned", "publisher": "", "productVersion": "0.2.10.232"},
    )
    assert unsigned_res == {"signature_status": "unsigned", "warnings": ["WINDOWS_SIGNATURE_UNVERIFIED"]}

    # 2) 将来升级为已商业签名新版时，老客户端在 advisory 模式下无缝识别为 signed 且无警告
    signed_res = verify_windows_artifact(
        artifact,
        expected_publisher="",
        expected_native_version="0.2.10.233",
        require_signature=False,
        authenticode_runner=lambda _p: {"valid": True, "status": "Valid", "publisher": "CN=WorkPal Corp", "productVersion": "0.2.10.233"},
    )
    assert signed_res == {"signature_status": "signed", "warnings": []}

    # 3) 已签名文件被篡改（HashMismatch）与 PE 版本不匹配在 advisory 模式下仍严格阻断
    with pytest.raises(VerificationError) as tampered_sig:
        verify_windows_artifact(
            artifact,
            expected_publisher="",
            expected_native_version="0.2.10.232",
            require_signature=False,
            authenticode_runner=lambda _p: {"valid": False, "status": "HashMismatch", "publisher": "", "productVersion": "0.2.10.232"},
        )
    assert tampered_sig.value.code == "SIGNATURE_TAMPERED"

    with pytest.raises(VerificationError) as bad_ver:
        verify_windows_artifact(
            artifact,
            expected_publisher="",
            expected_native_version="0.2.10.232",
            require_signature=False,
            authenticode_runner=lambda _p: {"valid": False, "status": "NotSigned", "publisher": "", "productVersion": "0.2.10.231"},
        )
    assert bad_ver.value.code == "NATIVE_VERSION_MISMATCH"

    # 4) verify_staged_artifact 组合 TUF（强制）+ Windows advisory（提示不阻断）
    root = tmp_path / "root.json"
    root.write_text("{}", encoding="utf-8")
    advisory_attempt = {
        "sha256": sha,
        "package_type": "exe",
        "native_version": "0.2.10.232",
        "verification": {
            "tuf": {
                "metadata_dir": str(tmp_path / "metadata"),
                "metadata_base_url": "https://repo.example.test/metadata/",
                "target_path": "workpal/pkg/setup.exe",
                "bootstrap_root_path": str(root),
                "expected": {"build_no": 232},
            },
            "windows": {"publisher": "", "require_signature": False},
        },
    }
    staged = verify_staged_artifact(
        artifact,
        advisory_attempt,
        tuf_verifier=lambda **_kw: SimpleNamespace(sha256=sha, build_no=232),
        authenticode_runner=lambda _p: {"valid": False, "status": "NotSigned", "publisher": "", "productVersion": "0.2.10.232"},
    )
    assert staged["ok"] is True
    assert staged["signature_status"] == "unsigned"
    assert staged["warnings"] == ["WINDOWS_SIGNATURE_UNVERIFIED"]

