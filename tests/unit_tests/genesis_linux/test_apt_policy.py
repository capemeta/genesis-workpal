"""P0-5 龙芯麒麟 APT 本机策略：主机 ABI、dpkg 版本比较、本机源/锁/候选与索引签名校验。"""
from __future__ import annotations

import hashlib
from types import SimpleNamespace

from jiuwenswarm.genesis_linux.apt_policy import (
    KylinHostFacts,
    compare_deb_versions,
    evaluate_local_apt_state,
    parse_apt_sources_uris,
    validate_kylin_host,
    verify_apt_release_index,
    verify_inrelease_signature,
)


def _facts(**overrides):
    values = dict(
        model="Loongson-3A6000",
        uname_machine="loongarch64",
        distribution="kylin-desktop",
        release="v10",
        sp="sp1",
        release_id="2403",
        abi="abi1",
        dpkg_arch="loongarch64",
        elf_interpreter="/lib64/ld.so.1",
        glibc="2.28",
        glibcxx="3.4.25",
        cpu_features=("lsx",),
    )
    values.update(overrides)
    return KylinHostFacts(**values)


def test_host_validation_only_accepts_3a6000_kylin_v10_sp1_2403_abi1():
    assert validate_kylin_host(_facts()) == (True, "")
    assert validate_kylin_host(_facts(abi="abi2", dpkg_arch="loong64"))[1] == "ABI_MISMATCH"
    assert validate_kylin_host(_facts(model="Loongson-3A5000"))[1] == "HOST_MODEL_UNVERIFIED"
    assert validate_kylin_host(_facts(uname_machine="loong64"))[1] == "ARCH_MISMATCH"
    assert validate_kylin_host(_facts(sp="sp0"))[1] == "PLATFORM_UNVERIFIED"
    assert validate_kylin_host(_facts(glibc="2.27"))[1] == "PLATFORM_UNVERIFIED"
    assert validate_kylin_host(_facts(cpu_features=()))[1] == "PLATFORM_UNVERIFIED"


def test_dpkg_version_comparison_handles_build_tilde_epoch_and_revision():
    assert compare_deb_versions("0.2.10-230", "0.2.10-229") > 0
    assert compare_deb_versions("0.2.10-229", "0.2.10-230") < 0
    assert compare_deb_versions("0.2.10-230", "0.2.10-230") == 0
    assert compare_deb_versions("1.0~rc1", "1.0") < 0
    assert compare_deb_versions("1:0.1", "2.0") > 0
    assert compare_deb_versions("0.2.10-230ubuntu1", "0.2.10-230") > 0


def test_local_apt_state_fails_closed_on_lock_sources_index_expiry_and_candidate():
    source = "deb [arch=loongarch64] https://repo.example.test/kylin stable main\n"
    assert "https://repo.example.test/kylin" in parse_apt_sources_uris(source)
    ok = evaluate_local_apt_state(
        _facts(), current_version="0.2.10-229", candidate_version="0.2.10-230",
        sources_text=source, expected_uri="https://repo.example.test/kylin/",
    )
    assert ok["action"] == "use_package_manager"
    locked = evaluate_local_apt_state(
        _facts(), current_version="0.2.10-229", candidate_version="0.2.10-230",
        sources_text=source, expected_uri="https://repo.example.test/kylin", dpkg_locked=True,
    )
    assert locked["reason"] == "DPKG_LOCKED"
    missing = evaluate_local_apt_state(
        _facts(), current_version="0.2.10-229", candidate_version="0.2.10-230",
        sources_text="# no sources\n", expected_uri="https://repo.example.test/kylin",
    )
    assert missing["reason"] == "SOURCE_NOT_CONFIGURED"
    multiple = evaluate_local_apt_state(
        _facts(), current_version="0.2.10-229", candidate_version="0.2.10-230",
        sources_text=source + "deb https://other.example.test/kylin stable main\n",
        expected_uri="https://repo.example.test/kylin",
    )
    assert multiple["reason"] == "MULTIPLE_SOURCES"
    expired = evaluate_local_apt_state(
        _facts(), current_version="0.2.10-229", candidate_version="0.2.10-230",
        sources_text=source, expected_uri="https://repo.example.test/kylin", index_expired=True,
    )
    assert expired["reason"] == "INDEX_EXPIRED"
    same = evaluate_local_apt_state(
        _facts(), current_version="0.2.10-230", candidate_version="0.2.10-230",
        sources_text=source, expected_uri="https://repo.example.test/kylin",
    )
    assert same["action"] == "none" and same["reason"] == "UP_TO_DATE"
    no_candidate = evaluate_local_apt_state(
        _facts(), current_version="0.2.10-229", candidate_version=None,
        sources_text=source, expected_uri="https://repo.example.test/kylin",
    )
    assert no_candidate["reason"] == "NO_CANDIDATE"
    abi2 = evaluate_local_apt_state(
        _facts(abi="abi2", dpkg_arch="loong64"), current_version="0.2.10-229", candidate_version="0.2.10-230",
        sources_text=source, expected_uri="https://repo.example.test/kylin",
    )
    assert abi2["reason"] == "ABI_MISMATCH"


def test_release_index_digest_and_inrelease_signature_checks():
    packages = b"Package: workpal\nVersion: 0.2.10-230\nArchitecture: loongarch64\n"
    digest = hashlib.sha256(packages).hexdigest()
    release = (
        "Suite: stable\nCodename: stable\nArchitectures: loongarch64 main\n"
        "SHA256:\n"
        f" {digest} 123 main/binary-loongarch64/Packages\n"
    )
    ok, reason = verify_apt_release_index(
        release, suite="stable", component="main", arch="loongarch64",
        packages_path="main/binary-loongarch64/Packages", packages_bytes=packages,
    )
    assert ok and reason == ""
    bad_digest, reason = verify_apt_release_index(
        release, suite="stable", component="main", arch="loongarch64",
        packages_path="main/binary-loongarch64/Packages", packages_bytes=packages + b"x",
    )
    assert not bad_digest and reason == "PACKAGE_INDEX_DIGEST_MISMATCH"
    assert verify_apt_release_index(release, suite="other", component="main", arch="loongarch64",
                                    packages_path="main/binary-loongarch64/Packages", packages_bytes=packages)[1] == "RELEASE_SUITE_MISMATCH"
    assert verify_inrelease_signature("InRelease", "keyring.gpg", gpg_runner=lambda _a: SimpleNamespace(returncode=0)) == (True, "")
    assert verify_inrelease_signature("InRelease", "keyring.gpg", gpg_runner=lambda _a: SimpleNamespace(returncode=1)) == (False, "INRELEASE_SIGNATURE_INVALID")
    assert verify_inrelease_signature("InRelease", "keyring.gpg", gpg_runner=lambda _a: (_ for _ in ()).throw(OSError("gpg missing"))) == (False, "GPG_UNAVAILABLE")


def test_isolated_apt_repository_builds_index_and_optional_inrelease_signature(tmp_path):
    from jiuwenswarm.genesis_linux.apt_policy import build_isolated_apt_repository

    packages = [{
        "Package": "workpal", "Version": "0.2.10-230", "Architecture": "loongarch64",
        "Filename": "pool/main/w/workpal/workpal_0.2.10-230_loongarch64.deb",
        "Size": 1234, "SHA256": "a" * 64, "Description": "WorkPal",
    }]
    result = build_isolated_apt_repository(
        tmp_path, suite="stable", component="main", arch="loongarch64",
        packages=packages, date_utc="Thu, 17 Dec 2026 10:00:00 UTC",
        signer=lambda data: b"-----BEGIN PGP SIGNED MESSAGE-----\n" + data + b"\n-----BEGIN PGP SIGNATURE-----\ntest\n",
    )
    assert tmp_path.joinpath("dists", "stable", "Release").is_file()
    assert tmp_path.joinpath("dists", "stable", "InRelease").is_file()
    assert tmp_path.joinpath("dists", "stable", "main", "binary-loongarch64", "Packages").read_bytes().startswith(b"Package: workpal\nVersion: 0.2.10-230")
    assert len(result["packages_sha256"]) == 64 and result["packages_sha256"] != "a" * 64
    unsigned = build_isolated_apt_repository(
        tmp_path / "unsigned", suite="stable", component="main", arch="loongarch64",
        packages=packages, date_utc="Thu, 17 Dec 2026 10:00:00 UTC",
    )
    assert unsigned["inrelease_path"] is None


def test_apt_probe_parses_packages_and_requires_matching_source():
    from jiuwenswarm.genesis_linux.apt_probe import evaluate_probe, parse_packages_versions

    packages_text = (
        "Package: workpal\nVersion: 0.2.10-229\nArchitecture: loongarch64\n\n"
        "Package: workpal\nVersion: 0.2.10-230\nArchitecture: loongarch64\n\n"
        "Package: other\nVersion: 9.9\nArchitecture: loongarch64\n"
    )
    versions = parse_packages_versions(packages_text, "workpal", "loongarch64")
    assert versions == ["0.2.10-229", "0.2.10-230"]
    source = "deb [arch=loongarch64] https://repo.example.test/kylin stable main\n"
    ok = evaluate_probe(
        destination_uri="https://repo.example.test/kylin", current_version="0.2.10-229",
        host_facts=_facts(), sources_text=source, packages_versions=versions,
    )
    assert ok["action"] == "use_package_manager" and ok["candidate_version"] == "0.2.10-230"
    bad_host = evaluate_probe(
        destination_uri="https://repo.example.test/kylin", current_version="0.2.10-229",
        host_facts=_facts(abi="abi2", dpkg_arch="loong64"), sources_text=source, packages_versions=versions,
    )
    assert bad_host["reason"] == "ABI_MISMATCH"
    missing_source = evaluate_probe(
        destination_uri="https://repo.example.test/kylin", current_version="0.2.10-229",
        host_facts=_facts(), sources_text="", packages_versions=versions,
    )
    assert missing_source["reason"] == "SOURCE_NOT_CONFIGURED"


def test_gpg_inrelease_signing_uses_isolated_home_and_fails_closed():
    import pytest
    from jiuwenswarm.genesis_linux.apt_policy import sign_inrelease_with_gpg

    captured = {}

    def runner(args, payload, env):
        captured["args"] = args
        captured["payload"] = payload
        captured["env"] = env
        return type("Done", (), {"returncode": 0, "stdout": b"signed-release"})()

    signed = sign_inrelease_with_gpg(
        b"Suite: stable\n", key_id="workpal-apt-release", gpg_home="/tmp/gnupg-isolated", gpg_runner=runner,
    )
    assert signed == b"signed-release"
    assert "--local-user" in captured["args"] and "workpal-apt-release" in captured["args"]
    assert "--passphrase" not in captured["args"]
    assert captured["env"] == {"GNUPGHOME": "/tmp/gnupg-isolated"}
    assert captured["payload"] == b"Suite: stable\n"
    with pytest.raises(ValueError):
        sign_inrelease_with_gpg(b"x", key_id="")
    with pytest.raises(RuntimeError):
        sign_inrelease_with_gpg(
            b"x", key_id="k",
            gpg_runner=lambda _a, _p, _e: type("Done", (), {"returncode": 2, "stdout": b""})(),
        )


def test_apt_probe_uses_deb_version_sort_and_ignores_unrelated_os_mirrors(tmp_path):
    from jiuwenswarm.genesis_linux.apt_probe import _read_sources, evaluate_probe

    # dpkg 版本比较：0.2.10-10 高于 0.2.10-9（字符串排序会误选 -9）
    source = "deb [arch=loongarch64] https://repo.example.test/workpal stable main\n"
    result = evaluate_probe(
        destination_uri="https://repo.example.test/workpal",
        current_version="0.2.10-9",
        host_facts=_facts(),
        sources_text=source,
        packages_versions=["0.2.10-2", "0.2.10-10", "0.2.10-9"],
    )
    assert result["action"] == "use_package_manager"
    assert result["candidate_version"] == "0.2.10-10"

    # 系统源含官方麒麟镜像，同时存在独立 workpal.list 时不应误报 MULTIPLE_SOURCES
    apt_root = tmp_path / "etc-apt"
    (apt_root / "sources.list.d").mkdir(parents=True)
    (apt_root / "sources.list").write_text(
        "deb http://archive.kylinos.cn/kylin/KYLIN-ALL 10.1 main restricted universe multiverse\n",
        encoding="utf-8",
    )
    (apt_root / "sources.list.d" / "workpal.list").write_text(source, encoding="utf-8")
    filtered = _read_sources(root=str(apt_root), expected_uri="https://repo.example.test/workpal")
    real_machine = evaluate_probe(
        destination_uri="https://repo.example.test/workpal",
        current_version="0.2.10-9",
        host_facts=_facts(),
        sources_text=filtered,
        packages_versions=["0.2.10-10"],
    )
    assert real_machine["action"] == "use_package_manager"
    assert real_machine["candidate_version"] == "0.2.10-10"
