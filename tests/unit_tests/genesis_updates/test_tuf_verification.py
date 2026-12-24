"""P0-4 标准 TUF 客户端校验：根轮换、过期、冻结、回退、混用与身份/摘要校验。"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from tuf.api.exceptions import DownloadHTTPError
from tuf.ngclient.fetcher import FetcherInterface

from jiuwenswarm.genesis_updates.tuf_repository import (
    build_repository_files,
    build_root_metadata,
    write_repository_files,
    workpal_custom_metadata,
    generate_signer,
)
from jiuwenswarm.genesis_updates.tuf_verifier import (
    TufVerificationError,
    verify_tuf_staged_file,
    verify_tuf_update,
)


class MapFetcher(FetcherInterface):
    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files

    def _fetch(self, url: str):
        name = url.rsplit("/", 1)[-1]
        if name not in self.files:
            raise DownloadHTTPError(url, 404)
        yield self.files[name]


def _files_from_repo(repo_dir: Path, extra: dict[str, bytes] | None = None) -> dict[str, bytes]:
    files = {}
    for path in repo_dir.iterdir():
        if path.is_file():
            files[path.name] = path.read_bytes()
    files.update(extra or {})
    return files


def _role_signers():
    return {role: generate_signer() for role in ("root", "targets", "snapshot", "timestamp")}


def _target_data() -> bytes:
    return b"workpal-signed-installer-232" * 20


def _custom(data: bytes, **overrides):
    values = {
        "target_key": "wp-personal-win-x64-user-exe",
        "app_id": "workpal-personal-example",
        "edition": "personal",
        "series": "regular",
        "profile_id": "win-x64-user-exe",
        "os_profile": "windows-x64-desktop",
        "package_arch": "x86_64",
        "native_arch_tag": "x64",
        "package_type": "exe",
        "install_scope": "user",
        "update_method": "direct",
        "build_no": 232,
        "display_version": "0.2.10",
        "native_version": "0.2.10.232",
        "publisher_ref": "workpal-official",
        "trust_domain": "workpal-production",
        "metadata_ref": "release-232-win-x64",
        "sha256": hashlib.sha256(data).hexdigest(),
        "length": len(data),
    }
    values.update(overrides)
    return workpal_custom_metadata(**values)


def _expected(**overrides):
    values = {
        "installed_build_no": 231,
        "target_key": "wp-personal-win-x64-user-exe",
        "app_id": "workpal-personal-example",
        "edition": "personal",
        "series": "regular",
        "package_type": "exe",
        "package_arch": "x86_64",
        "native_arch_tag": "x64",
        "install_scope": "user",
        "update_method": "direct",
        "trust_domain": "workpal-production",
        "publisher_ref": "workpal-official",
        "metadata_ref": "release-232-win-x64",
        "build_no": 232,
        "display_version": "0.2.10",
        "native_version": "0.2.10.232",
    }
    values.update(overrides)
    return values


def _repo(tmp_path: Path, *, data: bytes | None = None, custom_overrides: dict | None = None,
          version: int = 1, now: datetime | None = None, signers=None, role_name: str = "repo"):
    signers = signers or _role_signers()
    payload = data if data is not None else _target_data()
    custom = _custom(payload, **(custom_overrides or {}))
    repo_files = build_repository_files(
        role_signers=signers,
        targets={"release/workpal-setup.exe": (payload, {"workpal": custom})},
        metadata_version=version,
        root_version=1 if signers is None or version == 1 else version,
        now=now,
    )
    repo_dir = tmp_path / role_name
    write_repository_files(repo_dir, repo_files)
    files = _files_from_repo(repo_dir, {"workpal-setup.exe": payload})
    return signers, repo_files, files, payload


def _verify(tmp_path: Path, files: dict[str, bytes], bootstrap_root: bytes, *, expected=None, post=None, name="state"):
    return verify_tuf_update(
        metadata_dir=tmp_path / f"{name}-metadata",
        staging_dir=tmp_path / f"{name}-staging",
        metadata_base_url="https://repo.example.test/metadata/",
        target_base_url="https://repo.example.test/targets/",
        target_path="release/workpal-setup.exe",
        bootstrap_root=bootstrap_root,
        expected=expected or _expected(),
        fetcher=MapFetcher(files),
        post_download_verifier=post,
    )


def test_verified_tuf_target_returns_integrity_and_identity_metadata(tmp_path: Path) -> None:
    _signers, repo_files, files, payload = _repo(tmp_path)
    seen = []
    result = _verify(
        tmp_path, files, repo_files.root,
        post=lambda path, meta: (seen.append((path.name, meta["build_no"])) or {"ok": True}),
    )
    assert result.build_no == 232
    assert result.sha256 == hashlib.sha256(payload).hexdigest()
    assert result.length == len(payload)
    assert result.target_key == "wp-personal-win-x64-user-exe"
    assert result.metadata_ref == "release-232-win-x64"
    assert Path(result.artifact_path).read_bytes() == payload
    assert seen == [("workpal-setup.exe", 232)]


def test_expired_metadata_and_frozen_timestamp_are_rejected(tmp_path: Path) -> None:
    old_now = datetime.now(timezone.utc) - timedelta(days=5)
    _signers, repo_files, files, _payload = _repo(tmp_path, now=old_now)
    with pytest.raises(TufVerificationError) as expired:
        _verify(tmp_path, files, repo_files.root, name="expired")
    assert expired.value.code == "METADATA_EXPIRED"


def test_rollback_to_older_signed_metadata_is_rejected(tmp_path: Path) -> None:
    signers = _role_signers()
    _s1, repo_v2, files_v2, _p = _repo(tmp_path, signers=signers, version=2, role_name="repo-v2")
    first = _verify(tmp_path, files_v2, repo_v2.root, name="rollback")
    assert first.build_no == 232
    _s0, repo_v1, files_v1, _p1 = _repo(tmp_path, signers=signers, version=1, role_name="repo-v1")
    with pytest.raises(TufVerificationError) as rollback:
        _verify(tmp_path, files_v1, repo_v1.root, name="rollback")
    assert rollback.value.code == "METADATA_ROLLBACK"


def test_mix_and_match_targets_with_other_snapshot_is_rejected(tmp_path: Path) -> None:
    signers = _role_signers()
    _s1, repo1, files1, _p1 = _repo(tmp_path, signers=signers, version=1, role_name="mix-1")
    _s2, repo2, files2, _p2 = _repo(
        tmp_path, signers=signers, version=2, role_name="mix-2",
        data=b"different-signed-target-bytes" * 10,
    )
    mixed = {
        **files2,
        "targets.json": files2["targets.json"],
        "snapshot.json": files1["snapshot.json"],
    }
    with pytest.raises(TufVerificationError) as rejected:
        _verify(tmp_path, mixed, repo1.root, name="mix")
    assert rejected.value.code == "METADATA_INVALID"


def test_wrong_publisher_identity_downgrade_and_tampered_target_are_rejected(tmp_path: Path) -> None:
    _signers, repo_files, files, payload = _repo(tmp_path, custom_overrides={"publisher_ref": "evil-publisher"})
    with pytest.raises(TufVerificationError) as publisher:
        _verify(tmp_path, files, repo_files.root, name="publisher")
    assert publisher.value.code == "PUBLISHER_MISMATCH"

    _s2, repo2, files2, payload2 = _repo(tmp_path, role_name="downgrade")
    with pytest.raises(TufVerificationError) as downgrade:
        _verify(tmp_path, files2, repo2.root, expected=_expected(installed_build_no=232), name="downgrade")
    assert downgrade.value.code == "TARGET_VERSION_NOT_HIGHER"

    _s3, repo3, files3, _p3 = _repo(tmp_path, role_name="tampered")
    tampered = dict(files3)
    tampered["workpal-setup.exe"] = payload2[:-1] + bytes([payload2[-1] ^ 0xFF])
    with pytest.raises(TufVerificationError) as integrity:
        _verify(tmp_path, tampered, repo3.root, name="tampered")
    assert integrity.value.code == "TARGET_INTEGRITY_MISMATCH"


def test_staged_file_is_verified_against_metadata_without_redownload(tmp_path: Path) -> None:
    _signers, repo_files, files, payload = _repo(tmp_path)
    staged = tmp_path / "staged" / "workpal-setup.exe"
    staged.parent.mkdir(parents=True)
    staged.write_bytes(payload)
    metadata_files = {k: v for k, v in files.items() if k != "workpal-setup.exe"}
    result = verify_tuf_staged_file(
        metadata_dir=tmp_path / "staged-metadata",
        metadata_base_url="https://repo.example.test/metadata/",
        target_path="release/workpal-setup.exe",
        bootstrap_root=repo_files.root,
        artifact_path=staged,
        expected=_expected(),
        fetcher=MapFetcher(metadata_files),
    )
    assert result.sha256 == hashlib.sha256(payload).hexdigest()
    assert result.build_no == 232
    tampered = tmp_path / "staged-tampered" / "workpal-setup.exe"
    tampered.parent.mkdir(parents=True)
    tampered.write_bytes(payload[:-1] + bytes([payload[-1] ^ 0xFF]))
    with pytest.raises(TufVerificationError) as mismatch:
        verify_tuf_staged_file(
            metadata_dir=tmp_path / "staged-metadata-2",
            metadata_base_url="https://repo.example.test/metadata/",
            target_path="release/workpal-setup.exe",
            bootstrap_root=repo_files.root,
            artifact_path=tampered,
            expected=_expected(),
            fetcher=MapFetcher(metadata_files),
        )
    assert mismatch.value.code == "TARGET_INTEGRITY_MISMATCH"


def test_post_download_verifier_failure_is_fail_closed(tmp_path: Path) -> None:
    _signers, repo_files, files, _payload = _repo(tmp_path)
    with pytest.raises(TufVerificationError) as rejected:
        _verify(
            tmp_path, files, repo_files.root, name="post",
            post=lambda _path, _meta: {"ok": False, "code": "OS_SIGNATURE_INVALID"},
        )
    assert rejected.value.code == "OS_SIGNATURE_INVALID"


def test_root_rotation_updates_trusted_root_via_standard_workflow(tmp_path: Path) -> None:
    old_signers = _role_signers()
    _s, repo_v1, files_v1, payload = _repo(tmp_path, signers=old_signers, version=1, role_name="rot-v1")
    first = _verify(tmp_path, files_v1, repo_v1.root, name="rot")
    assert first.build_no == 232

    new_signers = _role_signers()
    # 新根由旧根与新根共同签署，满足 TUF 根轮换双签要求；targets 等角色切到新密钥
    root_m = build_root_metadata(
        role_signers=new_signers,
        version=2,
        expires=datetime.now(timezone.utc) + timedelta(days=30),
        signers=[old_signers["root"], new_signers["root"]],
    )
    new_payload = payload + b"-next"
    custom = _custom(new_payload)
    repo_v2 = build_repository_files(
        role_signers=new_signers,
        targets={"release/workpal-setup.exe": (new_payload, {"workpal": custom})},
        metadata_version=2,
        root_version=2,
        root_signers=[old_signers["root"], new_signers["root"]],
    )
    repo_v2 = type(repo_v2)(
        root=root_m.to_bytes(),
        root_version=2,
        targets=repo_v2.targets,
        snapshot=repo_v2.snapshot,
        timestamp=repo_v2.timestamp,
        target_files=repo_v2.target_files,
    )
    dir_v2 = tmp_path / "rot-v2"
    write_repository_files(dir_v2, repo_v2)
    files_v2 = _files_from_repo(dir_v2, {"workpal-setup.exe": new_payload})
    files_v2["2.root.json"] = root_m.to_bytes()
    second = _verify(tmp_path, files_v2, repo_v1.root, name="rot")
    assert second.length == len(new_payload)
    assert second.sha256 == hashlib.sha256(new_payload).hexdigest()
