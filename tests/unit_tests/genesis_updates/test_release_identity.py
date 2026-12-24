from __future__ import annotations

import json
from pathlib import Path

import pytest

from jiuwenswarm.genesis_updates import release
from jiuwenswarm.genesis_updates.identity import (
    IdentityError,
    PHASE1_TARGET_KEYS,
    derive_install_description,
    derive_native_version,
    load_installed_identity,
    target_profile_for,
    validate_install_description,
)
from jiuwenswarm.genesis_updates.signing import (
    build_trust_material,
    generate_ed25519_from_seed,
    make_trust_key,
    sha256_hex,
)

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests" / "fixtures" / "workpal_updates"
KEY = generate_ed25519_from_seed(b"unit-test-seed-for-workpal-updates!!"[:32].ljust(32, b"0"))


def _input(edition: str = "personal", target_key: str = "wp-personal-win-x64-user-exe", build_no: int = 230) -> dict:
    return {
        "product": "workpal",
        "edition": edition,
        "series": "regular",
        "build_no": build_no,
        "display_version": "0.2.10",
        "target_key": target_key,
        "app_id": f"workpal-{edition}-example",
        "source_ref": "unit-test",
    }


def test_phase1_targets_cover_two_platforms_and_both_editions() -> None:
    assert PHASE1_TARGET_KEYS == {
        "wp-personal-win-x64-user-exe",
        "wp-enterprise-win-x64-user-exe",
        "wp-personal-kylin10-la1-deb",
        "wp-enterprise-kylin10-la1-deb",
    }
    assert "wp-personal-kylin10-la2-deb" not in PHASE1_TARGET_KEYS


def test_native_version_derivation_per_package_type() -> None:
    win = target_profile_for("wp-personal-win-x64-user-exe")
    deb = target_profile_for("wp-personal-kylin10-la1-deb")
    assert derive_native_version(win, "0.2.10", 230) == "0.2.10.230"
    assert derive_native_version(win, "0.2.10", 231) == "0.2.10.231"
    assert derive_native_version(deb, "0.2.10", 230) == "0.2.10-230"
    assert derive_native_version(deb, "0.2.10", 231) == "0.2.10-231"


def test_two_builds_same_display_version_increment_native_version() -> None:
    first = derive_install_description(_input(build_no=230))
    second = derive_install_description(_input(build_no=231))
    assert first["display_version"] == second["display_version"] == "0.2.10"
    assert first["native_version"] == "0.2.10.230"
    assert second["native_version"] == "0.2.10.231"
    assert validate_install_description(first).status == "verified"
    assert validate_install_description(second).status == "verified"


def test_editions_and_targets_are_isolated() -> None:
    personal = derive_install_description(_input(edition="personal"))
    enterprise = derive_install_description(_input(edition="enterprise", target_key="wp-enterprise-win-x64-user-exe"))
    assert personal["target_key"] != enterprise["target_key"]
    assert personal["app_id"] != enterprise["app_id"]
    with pytest.raises(IdentityError) as exc:
        derive_install_description(_input(edition="personal", target_key="wp-enterprise-win-x64-user-exe"))
    assert exc.value.code == "TARGET_EDITION_MISMATCH"


def test_legacy_windows_app_id_is_not_claimed() -> None:
    bad = _input()
    bad["app_id"] = "{A7F3C2D1-8E4B-4F19-9A62-3E8D5B1C4F20}"
    with pytest.raises(IdentityError) as exc:
        derive_install_description(bad)
    assert exc.value.code == "APP_ID_LEGACY_UNCONFIRMED"


def test_abi2_target_is_rejected_for_first_phase_release(tmp_path: Path) -> None:
    abi2 = _input(target_key="wp-personal-kylin10-la2-deb")
    with pytest.raises(release.ReleaseError) as exc:
        release.prepare_release(
            tmp_path,
            abi2,
            private_key=KEY,
            key_id="unit-test-key",
            signer="Unit Test",
            trust_domain="workpal-production",
        )
    assert exc.value.code == "TARGET_NOT_ALLOWED"


def test_prepare_signs_description_and_verifies(tmp_path: Path) -> None:
    result = release.prepare_release(
        tmp_path,
        _input(),
        private_key=KEY,
        key_id="unit-test-key",
        signer="Unit Test",
        trust_domain="workpal-production",
    )
    assert result["description"]["native_version"] == "0.2.10.230"
    description = json.loads((tmp_path / "install-description.json").read_text(encoding="utf-8"))
    assert description["target_key"] == "wp-personal-win-x64-user-exe"
    assert json.loads((tmp_path / "trust.json").read_text(encoding="utf-8"))["test_only"] is False

    # Tampering with the description bytes breaks the detached signature.
    (tmp_path / "install-description.json").write_text(
        (tmp_path / "install-description.json").read_text(encoding="utf-8").replace("0.2.10", "0.2.11"),
        encoding="utf-8",
    )
    trust = json.loads((tmp_path / "trust.json").read_text(encoding="utf-8"))
    outcome = release.verify_file_pair(
        tmp_path / "install-description.json",
        tmp_path / "install-description.sig.json",
        trust,
    )
    assert outcome.ok is False
    assert outcome.code in {"SIGNATURE_PAYLOAD_DIGEST_MISMATCH", "SIGNATURE_INVALID"}


def test_production_refuses_test_key_material(tmp_path: Path) -> None:
    with pytest.raises(release.ReleaseError) as exc:
        release.prepare_release(
            tmp_path,
            _input(),
            private_key=KEY,
            key_id="test-workpal-update-release-v1",
            signer="WorkPal Test Fixture",
            trust_domain="workpal-production",
        )
    assert exc.value.code == "TEST_KEY_NOT_ALLOWED"


def test_finalize_bundle_verification_and_tamper_detection(tmp_path: Path) -> None:
    body = _input()
    release.prepare_release(
        tmp_path,
        body,
        private_key=KEY,
        key_id="unit-test-key",
        signer="Unit Test",
        trust_domain="workpal-production",
    )
    artifact = tmp_path / "workpal-personal-230-x64-user.exe"
    artifact.write_bytes(b"original-artifact-bytes")
    manifest = release.finalize_release(
        tmp_path,
        artifact,
        private_key=KEY,
        key_id="unit-test-key",
        signer="Unit Test",
        publisher={"kind": "unit-test"},
    )
    assert manifest["artifact"]["bytes"] == len(b"original-artifact-bytes")
    outcome = release.verify_release_bundle(
        tmp_path,
        expected_target_key="wp-personal-win-x64-user-exe",
        expected_edition="personal",
    )
    # A plain (non-fixture) exe is not a zip fixture; everything else must verify.
    assert outcome.ok, outcome.codes

    # Changing one byte invalidates the final artifact digest.
    artifact.write_bytes(b"original-artifact-bytez")
    tampered = release.verify_release_bundle(tmp_path, expected_target_key="wp-personal-win-x64-user-exe")
    assert tampered.ok is False
    assert "ARTIFACT_DIGEST_MISMATCH" in tampered.codes


def test_load_installed_identity_handles_valid_missing_and_corrupt_description(tmp_path: Path) -> None:
    fixture_dir = FIXTURES / "cases" / "valid-personal-win-x64-user-exe-230"
    identity = load_installed_identity(fixture_dir)
    assert identity.status == "verified"
    assert identity.product == "workpal"
    assert identity.display_version == "0.2.10"
    assert identity.build_no == 230
    assert identity.native_version == "0.2.10.230"

    missing = load_installed_identity(tmp_path / "missing")
    assert missing.status == "missing"
    assert missing.is_workpal is True
    assert missing.product == "workpal"

    corrupt_dir = tmp_path / "corrupt"
    corrupt_dir.mkdir()
    (corrupt_dir / "install-description.json").write_text("{not-json", encoding="utf-8")
    corrupt = load_installed_identity(corrupt_dir)
    assert corrupt.status == "invalid"
    assert corrupt.is_workpal is True
    assert corrupt.product == "workpal"


def test_runtime_version_uses_installed_description_when_available(tmp_path: Path, monkeypatch) -> None:
    from jiuwenswarm.common import version as version_module

    release.prepare_release(
        tmp_path,
        _input(),
        private_key=KEY,
        key_id="unit-test-key",
        signer="Unit Test",
        trust_domain="workpal-production",
    )
    monkeypatch.setenv("WORKPAL_UPDATE_DESCRIPTION_DIR", str(tmp_path))
    monkeypatch.setattr(version_module.metadata, "version", lambda _pkg: "1.2.3")
    assert version_module.get_runtime_version() == "0.2.10"

def test_load_installed_identity_rejects_tampered_signature(tmp_path: Path) -> None:
    import shutil

    source = FIXTURES / "cases" / "valid-personal-win-x64-user-exe-230"
    target = tmp_path / "tampered"
    shutil.copytree(source, target)
    sig_path = target / "install-description.sig.json"
    payload = json.loads(sig_path.read_text(encoding="utf-8"))
    import base64

    signature = bytearray(base64.b64decode(payload["signature"]))
    signature[0] ^= 0xFF
    payload["signature"] = base64.b64encode(bytes(signature)).decode("ascii")
    sig_path.write_text(json.dumps(payload), encoding="utf-8")
    identity = load_installed_identity(target)
    assert identity.status == "invalid"
    assert identity.reason == "SIGNATURE_INVALID"
    assert identity.is_workpal is True


def test_signed_builtin_update_source_endpoints_are_validated(tmp_path: Path) -> None:
    body = _input()
    body.update({
        "api_base_url": "https://updates.workpal.example/",
        "portal_url": "https://portal.workpal.example/client-downloads",
        "expected_publisher": "CN=WorkPal Corp",
        "auto_update_enabled": True,
    })
    prepared = release.prepare_release(
        tmp_path,
        body,
        private_key=KEY,
        key_id="unit-test-key",
        signer="Unit Test",
        trust_domain="workpal-production",
    )
    desc = prepared["description"]
    assert desc["update_source"]["api_base_url"] == "https://updates.workpal.example"
    assert desc["update_source"]["portal_url"] == "https://portal.workpal.example/client-downloads"
    assert desc["update_source"]["expected_publisher"] == "CN=WorkPal Corp"
    assert desc["update_source"]["auto_update_enabled"] is True
    assert load_installed_identity(tmp_path).status == "verified"

    insecure = _input()
    insecure["api_base_url"] = "http://insecure.example"
    with pytest.raises(release.ReleaseError) as exc:
        release.prepare_release(
            tmp_path / "insecure",
            insecure,
            private_key=KEY,
            key_id="unit-test-key",
            signer="Unit Test",
            trust_domain="workpal-production",
        )
    assert exc.value.code == "UPDATE_SOURCE_INVALID"
