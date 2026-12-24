"""标准 TUF 元数据构建工具：生成测试/隔离仓库并保持签名链可验证。"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from securesystemslib.signer import CryptoSigner
from tuf.api.metadata import (
    Key,
    Metadata,
    MetaFile,
    Root,
    Snapshot,
    TargetFile,
    Targets,
    Timestamp,
)


def generate_signer() -> CryptoSigner:
    return CryptoSigner.generate_ed25519()


def _key_dict(signer: CryptoSigner) -> dict[str, str]:
    public = signer.public_key
    return {
        "keytype": public.keytype,
        "scheme": public.scheme,
        "keyval": {"public": public.keyval["public"]},
    }


def _key(signer: CryptoSigner) -> Key:
    return Key.from_dict(signer.public_key.keyid, _key_dict(signer))


def _signed_metadata(signed: Any, signers: Iterable[CryptoSigner]) -> Metadata:
    metadata = Metadata(signed)
    for index, signer in enumerate(signers):
        metadata.sign(signer, append=index > 0)
    return metadata


def build_root_metadata(
    *,
    role_signers: Mapping[str, CryptoSigner],
    version: int,
    expires: datetime,
    consistent_snapshot: bool = False,
    signers: Iterable[CryptoSigner] | None = None,
) -> Metadata:
    root = Root(version=version, expires=expires, consistent_snapshot=consistent_snapshot)
    for role in ("root", "targets", "snapshot", "timestamp"):
        signer = role_signers.get(role)
        if signer is None:
            raise ValueError(f"missing signer for role {role}")
        root.add_key(_key(signer), role)
    signing = list(signers) if signers is not None else [role_signers["root"]]
    return _signed_metadata(root, signing)


def build_targets_metadata(
    *,
    signer: CryptoSigner,
    version: int,
    expires: datetime,
    targets: Mapping[str, tuple[bytes, Mapping[str, Any]]],
    signers: Iterable[CryptoSigner] | None = None,
) -> Metadata:
    files: dict[str, TargetFile] = {}
    for path, (data, custom) in targets.items():
        target = TargetFile(
            length=len(data),
            hashes={"sha256": hashlib.sha256(data).hexdigest()},
            path=path,
            unrecognized_fields={"custom": dict(custom)},
        )
        files[path] = target
    targets_obj = Targets(version=version, expires=expires, targets=files)
    return _signed_metadata(targets_obj, signers if signers is not None else [signer])


def build_snapshot_metadata(
    *,
    signer: CryptoSigner,
    version: int,
    expires: datetime,
    targets_bytes: bytes,
    signers: Iterable[CryptoSigner] | None = None,
) -> Metadata:
    snapshot = Snapshot(
        version=version,
        expires=expires,
        meta={
            "targets.json": MetaFile(
                version=version,
                length=len(targets_bytes),
                hashes={"sha256": hashlib.sha256(targets_bytes).hexdigest()},
            ),
        },
    )
    return _signed_metadata(snapshot, signers if signers is not None else [signer])


def build_timestamp_metadata(
    *,
    signer: CryptoSigner,
    version: int,
    expires: datetime,
    snapshot_bytes: bytes,
    signers: Iterable[CryptoSigner] | None = None,
) -> Metadata:
    timestamp = Timestamp(
        version=version,
        expires=expires,
        snapshot_meta=MetaFile(
            version=version,
            length=len(snapshot_bytes),
            hashes={"sha256": hashlib.sha256(snapshot_bytes).hexdigest()},
        ),
    )
    return _signed_metadata(timestamp, signers if signers is not None else [signer])


@dataclass(frozen=True)
class RepositoryFiles:
    root: bytes
    root_version: int
    targets: bytes
    snapshot: bytes
    timestamp: bytes
    target_files: dict[str, bytes]


def build_repository_files(
    *,
    role_signers: Mapping[str, CryptoSigner],
    targets: Mapping[str, tuple[bytes, Mapping[str, Any]]],
    metadata_version: int = 1,
    root_version: int | None = None,
    now: datetime | None = None,
    root_expires_days: int = 30,
    snapshot_expires_days: int = 7,
    timestamp_expires_days: int = 1,
    consistent_snapshot: bool = False,
    root_signers: Iterable[CryptoSigner] | None = None,
) -> RepositoryFiles:
    current = now or datetime.now(timezone.utc)
    root_version = root_version or metadata_version
    root_m = build_root_metadata(
        role_signers=role_signers,
        version=root_version,
        expires=current + timedelta(days=root_expires_days),
        consistent_snapshot=consistent_snapshot,
        signers=root_signers,
    )
    targets_m = build_targets_metadata(
        signer=role_signers["targets"],
        version=metadata_version,
        expires=current + timedelta(days=snapshot_expires_days),
        targets=targets,
    )
    targets_bytes = targets_m.to_bytes()
    snapshot_m = build_snapshot_metadata(
        signer=role_signers["snapshot"],
        version=metadata_version,
        expires=current + timedelta(days=snapshot_expires_days),
        targets_bytes=targets_bytes,
    )
    snapshot_bytes = snapshot_m.to_bytes()
    timestamp_m = build_timestamp_metadata(
        signer=role_signers["timestamp"],
        version=metadata_version,
        expires=current + timedelta(days=timestamp_expires_days),
        snapshot_bytes=snapshot_bytes,
    )
    return RepositoryFiles(
        root=root_m.to_bytes(),
        root_version=root_version,
        targets=targets_bytes,
        snapshot=snapshot_bytes,
        timestamp=timestamp_m.to_bytes(),
        target_files={path: data for path, (data, _custom) in targets.items()},
    )


def write_repository_files(
    directory: str | Path,
    files: RepositoryFiles,
    *,
    consistent_snapshot: bool = False,
    write_bootstrap_root: bool = True,
) -> Path:
    root_dir = Path(directory)
    root_dir.mkdir(parents=True, exist_ok=True)
    if write_bootstrap_root:
        (root_dir / "root.json").write_bytes(files.root)
    (root_dir / f"{files.root_version}.root.json").write_bytes(files.root)
    if consistent_snapshot:
        (root_dir / f"1.targets.json").write_bytes(files.targets)
        (root_dir / f"1.snapshot.json").write_bytes(files.snapshot)
    else:
        (root_dir / "targets.json").write_bytes(files.targets)
        (root_dir / "snapshot.json").write_bytes(files.snapshot)
    (root_dir / "timestamp.json").write_bytes(files.timestamp)
    for target_path, data in files.target_files.items():
        target_file = root_dir / target_path
        target_file.parent.mkdir(parents=True, exist_ok=True)
        target_file.write_bytes(data)
    return root_dir


def workpal_custom_metadata(
    *,
    target_key: str,
    app_id: str,
    edition: str,
    series: str,
    profile_id: str,
    os_profile: str,
    package_arch: str,
    native_arch_tag: str,
    package_type: str,
    install_scope: str,
    update_method: str,
    build_no: int,
    display_version: str,
    native_version: str,
    publisher_ref: str,
    trust_domain: str,
    metadata_ref: str,
    sha256: str,
    length: int,
    requirements: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "product": "workpal",
        "target_key": target_key,
        "app_id": app_id,
        "edition": edition,
        "series": series,
        "profile_id": profile_id,
        "os_profile": os_profile,
        "package_arch": package_arch,
        "native_arch_tag": native_arch_tag,
        "package_type": package_type,
        "install_scope": install_scope,
        "update_method": update_method,
        "build_no": build_no,
        "display_version": display_version,
        "native_version": native_version,
        "publisher_ref": publisher_ref,
        "trust_domain": trust_domain,
        "metadata_ref": metadata_ref,
        "sha256": sha256,
        "length": length,
        "requirements": dict(requirements or {}),
    }


def custom_metadata_json(custom: Mapping[str, Any]) -> str:
    return json.dumps(dict(custom), ensure_ascii=False, sort_keys=True)
