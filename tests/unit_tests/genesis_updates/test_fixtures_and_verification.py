from __future__ import annotations

import hashlib
import json
from pathlib import Path

from jiuwenswarm.genesis_updates import release

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests" / "fixtures" / "workpal_updates"


def _tree_hashes(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_fixture_generation_is_reproducible() -> None:
    assert (FIXTURES / "index.json").is_file(), "run scripts/workpal_release.py fixtures"
    committed = _tree_hashes(FIXTURES)
    rebuilt_root = FIXTURES.parent / "_workpal_updates_rebuild"
    if rebuilt_root.exists():
        import shutil

        shutil.rmtree(rebuilt_root)
    try:
        release.generate_fixtures(rebuilt_root)
        rebuilt = _tree_hashes(rebuilt_root)
    finally:
        import shutil

        shutil.rmtree(rebuilt_root, ignore_errors=True)
    assert committed == rebuilt


def test_fixture_index_covers_required_positive_and_negative_cases() -> None:
    index = json.loads((FIXTURES / "index.json").read_text(encoding="utf-8"))
    cases = {case["id"]: case for case in index["cases"]}
    assert index["fixture_notice"].startswith("SANITIZED TEST FIXTURES ONLY")
    assert index["trust_domain"] == "workpal-test"

    valid_win = [case for case in cases.values() if case["kind"] == "valid" and case["profile_id"] == "win-x64-user-exe"]
    valid_deb = [case for case in cases.values() if case["kind"] == "valid" and case["profile_id"] == "kylin10-la1-deb"]
    assert len(valid_win) == 4 and len(valid_deb) == 4
    assert {case["edition"] for case in valid_win} == {"personal", "enterprise"}
    assert {case["build_no"] for case in valid_win} == {230, 231}

    for edition in ("personal", "enterprise"):
        first = cases[f"valid-{edition}-win-x64-user-exe-230"]
        second = cases[f"valid-{edition}-win-x64-user-exe-231"]
        assert first["display_version"] == second["display_version"] == "0.2.10"
        assert first["native_version"] == "0.2.10.230"
        assert second["native_version"] == "0.2.10.231"
        assert first["artifact_sha256"] != second["artifact_sha256"]

        first_deb = cases[f"valid-{edition}-kylin10-la1-deb-230"]
        second_deb = cases[f"valid-{edition}-kylin10-la1-deb-231"]
        assert first_deb["native_version"] == "0.2.10-230"
        assert second_deb["native_version"] == "0.2.10-231"

    assert cases["negative-tampered-byte"]["expected"]["error_codes"] == ["ARTIFACT_DIGEST_MISMATCH"]
    assert cases["negative-bad-signature"]["expected"]["error_codes"] == ["SIGNATURE_INVALID"]
    assert cases["negative-wrong-target"]["expected"]["error_codes"] == ["TARGET_MISMATCH"]
    assert cases["negative-abi2"]["expected"]["error_codes"] == ["TARGET_NOT_ALLOWED"]
    assert cases["negative-abi2"]["target_key"] == "wp-personal-kylin10-la2-deb"


def test_all_fixture_cases_match_expected_verification_outcomes() -> None:
    failures = release.run_fixture_verification(FIXTURES / "index.json")
    assert failures == []


def test_deb_fixture_carries_real_native_package_fields() -> None:
    deb = next((FIXTURES / "cases" / "valid-enterprise-kylin10-la1-deb-230").glob("*.deb"))
    control = release.read_deb_control(deb.read_bytes())
    assert control["Package"] == "workpal"
    assert control["Version"] == "0.2.10-230"
    assert control["Architecture"] == "loongarch64"

    abi2 = next((FIXTURES / "cases" / "negative-abi2").glob("*.deb"))
    abi2_control = release.read_deb_control(abi2.read_bytes())
    assert abi2_control["Architecture"] == "loong64"
    outcome = release.verify_release_bundle(FIXTURES / "cases" / "negative-abi2", allow_test=True, require_phase1=True)
    assert outcome.ok is False
    assert "TARGET_NOT_ALLOWED" in outcome.codes
