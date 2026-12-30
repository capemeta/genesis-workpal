"""标准 TUF 客户端校验：刷新受信元数据并验证 WorkPal 目标身份、摘要、长度与回退保护。"""
from __future__ import annotations

import hashlib
import os
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from tuf.api.exceptions import (
    BadVersionNumberError,
    DownloadHTTPError,
    EqualVersionNumberError,
    ExpiredMetadataError,
    LengthOrHashMismatchError,
    RepositoryError,
    UnsignedMetadataError,
)
from tuf.ngclient import Updater
from tuf.ngclient.fetcher import FetcherInterface

from jiuwenswarm.genesis_env.loader import load_genesis_environment
from jiuwenswarm.genesis_updates.transport import open_update_request


class _PrivateUpdateFetcher(FetcherInterface):
    """Keep TUF metadata and artifact requests on the same private transport."""

    def _fetch(self, url: str) -> Iterator[bytes]:
        try:
            with open_update_request(urllib.request.Request(url), timeout=30) as response:
                yield from iter(lambda: response.read(64 * 1024), b"")
        except urllib.error.HTTPError as exc:
            exc.close()
            raise DownloadHTTPError("Failed to download private update metadata", exc.code) from exc


class _NonAdminSafeUpdater(Updater):
    """Compatible with non-admin Windows where os.symlink raises WinError 1314.

    python-tuf 6.x creates a symlink ``root.json -> root_history/<v>.root.json``
    on every initialization and root rotation. Standard per-user Windows installs
    run with ``PrivilegesRequired=lowest`` without SeCreateSymbolicLinkPrivilege,
    so we fall back to atomically persisting the verified root bytes to
    ``root.json`` when symlink creation is denied by the OS.
    """

    def _update_root_symlink(self) -> None:
        try:
            super()._update_root_symlink()
        except OSError:
            version = self._trusted_set.root.version
            source = Path(self._dir) / "root_history" / f"{version}.root.json"
            linkname = os.path.join(self._dir, "root.json")
            self._persist_file(linkname, source.read_bytes())


class TufVerificationError(Exception):
    def __init__(self, code: str, message: str = "", detail: Mapping[str, Any] | None = None) -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.detail = dict(detail or {})


@dataclass(frozen=True)
class TufVerificationResult:
    artifact_path: str
    target_path: str
    sha256: str
    length: int
    build_no: int
    display_version: str
    native_version: str
    metadata_ref: str
    target_key: str
    publisher_ref: str
    trust_domain: str
    custom: dict[str, Any]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_target_path(target_path: str) -> None:
    if not target_path or target_path.startswith("/") or "\\" in target_path:
        raise TufVerificationError("TARGET_PATH_INVALID", "目标路径非法")
    parts = target_path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise TufVerificationError("TARGET_PATH_INVALID", "目标路径非法")


def _validate_workpal_custom(
    custom: Mapping[str, Any], expected: Mapping[str, Any],
) -> dict[str, Any]:
    meta = custom.get("workpal")
    if not isinstance(meta, dict):
        raise TufVerificationError("TARGET_METADATA_INVALID", "目标缺少 WorkPal 身份声明")
    if meta.get("schema_version") != 1 or meta.get("product") != "workpal":
        raise TufVerificationError("TARGET_METADATA_INVALID", "目标身份声明格式不支持")
    string_fields = (
        "target_key", "app_id", "edition", "series", "package_type", "package_arch",
        "native_arch_tag", "install_scope", "update_method", "publisher_ref",
        "trust_domain", "metadata_ref", "display_version", "native_version",
    )
    for field in string_fields:
        if not isinstance(meta.get(field), str) or not meta[field]:
            raise TufVerificationError("TARGET_METADATA_INVALID", f"目标缺少字段 {field}")
        expected_value = expected.get(field)
        if expected_value is not None and meta[field] != expected_value:
            code = "PUBLISHER_MISMATCH" if field == "publisher_ref" else "TARGET_IDENTITY_MISMATCH"
            raise TufVerificationError(code, f"目标字段 {field} 与预期不一致", {"field": field})
    build_no = meta.get("build_no")
    if not isinstance(build_no, int) or build_no <= 0:
        raise TufVerificationError("TARGET_METADATA_INVALID", "构建号非法")
    installed_build_no = expected.get("installed_build_no")
    if isinstance(installed_build_no, int):
        if build_no <= installed_build_no:
            raise TufVerificationError(
                "TARGET_VERSION_NOT_HIGHER",
                "目标构建号未高于已装构建，拒绝降级或同版重装",
                {"installed_build_no": installed_build_no, "build_no": build_no},
            )
    expected_build_no = expected.get("build_no")
    if expected_build_no is not None and build_no != expected_build_no:
        raise TufVerificationError("TARGET_BUILD_MISMATCH", "目标构建号与获准决策不一致")
    return meta


def _refresh_target(
    *,
    metadata_dir: str | Path,
    metadata_base_url: str,
    target_path: str,
    bootstrap_root: bytes,
    staging_dir: str | Path,
    target_base_url: str,
    fetcher: Any | None,
    config: Any | None,
):
    _validate_target_path(target_path)
    metadata_path = Path(metadata_dir)
    metadata_path.mkdir(parents=True, exist_ok=True)
    staging_path = Path(staging_dir)
    staging_path.mkdir(parents=True, exist_ok=True)
    if not bootstrap_root:
        raise TufVerificationError("TRUST_ROOT_MISSING", "缺少预置信任根")
    updater_kwargs: dict[str, Any] = {
        "metadata_dir": str(metadata_path),
        "metadata_base_url": metadata_base_url,
        "target_dir": str(staging_path),
        "target_base_url": target_base_url,
        "bootstrap": bootstrap_root,
    }
    if fetcher is not None:
        updater_kwargs["fetcher"] = fetcher
    elif load_genesis_environment(strict=True).is_private:
        updater_kwargs["fetcher"] = _PrivateUpdateFetcher()
    if config is not None:
        updater_kwargs["config"] = config
    try:
        updater = _NonAdminSafeUpdater(**updater_kwargs)
        targetinfo = updater.get_targetinfo(target_path)
    except ExpiredMetadataError as exc:
        raise TufVerificationError("METADATA_EXPIRED", "受信元数据已过期") from exc
    except (BadVersionNumberError, EqualVersionNumberError) as exc:
        raise TufVerificationError("METADATA_ROLLBACK", "受信元数据版本回退或重复") from exc
    except UnsignedMetadataError as exc:
        raise TufVerificationError("SIGNATURE_INVALID", "受信元数据签名无效") from exc
    except DownloadHTTPError as exc:
        if getattr(exc, "status_code", None) == 404:
            raise TufVerificationError("METADATA_NOT_FOUND", "受信元数据不存在") from exc
        raise TufVerificationError("METADATA_DOWNLOAD_FAILED", "受信元数据下载失败") from exc
    except RepositoryError as exc:
        raise TufVerificationError("METADATA_INVALID", "受信元数据校验失败") from exc
    except Exception as exc:  # noqa: BLE001 - 对上层只暴露稳定失败码
        raise TufVerificationError("METADATA_UNAVAILABLE", "无法获取受信元数据") from exc
    if targetinfo is None:
        raise TufVerificationError("TARGET_NOT_FOUND", "受信仓库未提供目标")
    custom = targetinfo.unrecognized_fields.get("custom")
    if not isinstance(custom, dict):
        raise TufVerificationError("TARGET_METADATA_INVALID", "目标缺少自定义声明")
    return updater, targetinfo, custom


def verify_tuf_staged_file(
    *,
    metadata_dir: str | Path,
    metadata_base_url: str,
    target_path: str,
    bootstrap_root: bytes,
    artifact_path: str | Path,
    expected: Mapping[str, Any],
    fetcher: Any | None = None,
    config: Any | None = None,
    post_download_verifier: Callable[[Path, Mapping[str, Any]], Mapping[str, Any]] | None = None,
) -> TufVerificationResult:
    """校验已通过受控下载落到本地的文件与 TUF 元数据、身份、摘要、长度一致（不再次整包下载）。"""
    staging_dir = Path(artifact_path).parent
    updater, targetinfo, custom = _refresh_target(
        metadata_dir=metadata_dir,
        metadata_base_url=metadata_base_url,
        target_path=target_path,
        bootstrap_root=bootstrap_root,
        staging_dir=staging_dir,
        target_base_url=metadata_base_url,
        fetcher=fetcher,
        config=config,
    )
    del updater
    meta = _validate_workpal_custom(custom, expected)
    expected_length = meta.get("length")
    if isinstance(expected_length, int) and expected_length != targetinfo.length:
        raise TufVerificationError("TARGET_LENGTH_MISMATCH", "目标声明长度与元数据不一致")
    target_sha = targetinfo.hashes.get("sha256")
    if not target_sha or target_sha != meta.get("sha256"):
        raise TufVerificationError("TARGET_DIGEST_MISMATCH", "目标声明摘要与元数据不一致")
    expected_build_no = expected.get("build_no")
    if expected_build_no is not None and meta.get("build_no") != expected_build_no:
        raise TufVerificationError("TARGET_BUILD_MISMATCH", "目标构建号与获准决策不一致")
    artifact_file = Path(artifact_path)
    if artifact_file.is_symlink():
        raise TufVerificationError("TARGET_PATH_INVALID", "暂存目标不能是符号链接")
    try:
        actual_length = artifact_file.stat().st_size
        actual_sha = _sha256_file(artifact_file)
    except OSError as exc:
        raise TufVerificationError("TARGET_UNREADABLE", "本地目标不可读") from exc
    if actual_length != targetinfo.length or actual_length != meta["length"]:
        raise TufVerificationError("TARGET_LENGTH_MISMATCH", "本地目标长度不一致")
    if actual_sha != target_sha:
        raise TufVerificationError("TARGET_INTEGRITY_MISMATCH", "本地目标摘要不一致")
    if post_download_verifier is not None:
        verdict = post_download_verifier(artifact_file, meta)
        if not isinstance(verdict, Mapping) or verdict.get("ok") is not True:
            code = str((verdict or {}).get("code") or "TARGET_VERIFICATION_FAILED") if isinstance(verdict, Mapping) else "TARGET_VERIFICATION_FAILED"
            detail = dict(verdict) if isinstance(verdict, Mapping) else {}
            raise TufVerificationError(code, "本目标未通过附加本地校验", detail)
    return TufVerificationResult(
        artifact_path=str(artifact_file),
        target_path=target_path,
        sha256=actual_sha,
        length=actual_length,
        build_no=int(meta["build_no"]),
        display_version=str(meta["display_version"]),
        native_version=str(meta["native_version"]),
        metadata_ref=str(meta["metadata_ref"]),
        target_key=str(meta["target_key"]),
        publisher_ref=str(meta["publisher_ref"]),
        trust_domain=str(meta["trust_domain"]),
        custom=dict(meta),
    )


def verify_tuf_update(
    *,
    metadata_dir: str | Path,
    staging_dir: str | Path,
    metadata_base_url: str,
    target_base_url: str,
    target_path: str,
    bootstrap_root: bytes,
    expected: Mapping[str, Any],
    fetcher: Any | None = None,
    config: Any | None = None,
    post_download_verifier: Callable[[Path, Mapping[str, Any]], Mapping[str, Any]] | None = None,
) -> TufVerificationResult:
    """用 python-tuf 刷新并校验目标；失败一律 fail closed，不改变已装身份。"""
    _validate_target_path(target_path)
    metadata_path = Path(metadata_dir)
    staging_path = Path(staging_dir)
    metadata_path.mkdir(parents=True, exist_ok=True)
    staging_path.mkdir(parents=True, exist_ok=True)
    if not bootstrap_root:
        raise TufVerificationError("TRUST_ROOT_MISSING", "缺少预置信任根")
    updater_kwargs: dict[str, Any] = {
        "metadata_dir": str(metadata_path),
        "metadata_base_url": metadata_base_url,
        "target_dir": str(staging_path),
        "target_base_url": target_base_url,
        "bootstrap": bootstrap_root,
    }
    if fetcher is not None:
        updater_kwargs["fetcher"] = fetcher
    elif load_genesis_environment(strict=True).is_private:
        updater_kwargs["fetcher"] = _PrivateUpdateFetcher()
    if config is not None:
        updater_kwargs["config"] = config
    try:
        updater = _NonAdminSafeUpdater(**updater_kwargs)
        targetinfo = updater.get_targetinfo(target_path)
    except ExpiredMetadataError as exc:
        raise TufVerificationError("METADATA_EXPIRED", "受信元数据已过期") from exc
    except (BadVersionNumberError, EqualVersionNumberError) as exc:
        raise TufVerificationError("METADATA_ROLLBACK", "受信元数据版本回退或重复") from exc
    except UnsignedMetadataError as exc:
        raise TufVerificationError("SIGNATURE_INVALID", "受信元数据签名无效") from exc
    except DownloadHTTPError as exc:
        if getattr(exc, "status_code", None) == 404:
            raise TufVerificationError("METADATA_NOT_FOUND", "受信元数据不存在") from exc
        raise TufVerificationError("METADATA_DOWNLOAD_FAILED", "受信元数据下载失败") from exc
    except RepositoryError as exc:
        raise TufVerificationError("METADATA_INVALID", "受信元数据校验失败") from exc
    except Exception as exc:  # noqa: BLE001 - 对上层只暴露稳定失败码
        raise TufVerificationError("METADATA_UNAVAILABLE", "无法获取受信元数据") from exc
    if targetinfo is None:
        raise TufVerificationError("TARGET_NOT_FOUND", "受信仓库未提供目标")
    custom = targetinfo.unrecognized_fields.get("custom")
    if not isinstance(custom, dict):
        raise TufVerificationError("TARGET_METADATA_INVALID", "目标缺少自定义声明")
    meta = _validate_workpal_custom(custom, expected)

    expected_length = meta.get("length")
    if isinstance(expected_length, int) and expected_length != targetinfo.length:
        raise TufVerificationError("TARGET_LENGTH_MISMATCH", "目标声明长度与元数据不一致")
    target_sha = targetinfo.hashes.get("sha256")
    if not target_sha or target_sha != meta.get("sha256"):
        raise TufVerificationError("TARGET_DIGEST_MISMATCH", "目标声明摘要与元数据不一致")

    filename = Path(target_path).name
    if not filename or filename in {".", ".."}:
        raise TufVerificationError("TARGET_PATH_INVALID", "目标文件名非法")
    destination = (staging_path / filename).resolve()
    try:
        destination.relative_to(staging_path.resolve())
    except ValueError as exc:
        raise TufVerificationError("TARGET_PATH_INVALID", "目标路径越界") from exc
    try:
        downloaded = updater.download_target(targetinfo, filepath=str(destination))
    except ExpiredMetadataError as exc:
        raise TufVerificationError("METADATA_EXPIRED", "受信元数据已过期") from exc
    except (BadVersionNumberError, EqualVersionNumberError) as exc:
        raise TufVerificationError("METADATA_ROLLBACK", "受信元数据版本回退或重复") from exc
    except UnsignedMetadataError as exc:
        raise TufVerificationError("SIGNATURE_INVALID", "受信元数据签名无效") from exc
    except LengthOrHashMismatchError as exc:
        raise TufVerificationError("TARGET_INTEGRITY_MISMATCH", "下载目标长度或摘要不匹配") from exc
    except DownloadHTTPError as exc:
        raise TufVerificationError("TARGET_DOWNLOAD_FAILED", "目标下载失败") from exc
    except RepositoryError as exc:
        raise TufVerificationError("TARGET_INTEGRITY_MISMATCH", "目标校验失败") from exc
    except Exception as exc:  # noqa: BLE001
        raise TufVerificationError("TARGET_DOWNLOAD_FAILED", "目标下载失败") from exc
    artifact_file = Path(downloaded)
    try:
        actual_length = artifact_file.stat().st_size
        actual_sha = _sha256_file(artifact_file)
    except OSError as exc:
        raise TufVerificationError("TARGET_UNREADABLE", "下载目标不可读") from exc
    if actual_length != targetinfo.length or actual_length != meta["length"]:
        raise TufVerificationError("TARGET_LENGTH_MISMATCH", "目标实际长度不一致")
    if actual_sha != target_sha:
        raise TufVerificationError("TARGET_INTEGRITY_MISMATCH", "目标实际摘要不一致")
    if post_download_verifier is not None:
        verdict = post_download_verifier(artifact_file, meta)
        if not isinstance(verdict, Mapping) or verdict.get("ok") is not True:
            code = str((verdict or {}).get("code") or "TARGET_VERIFICATION_FAILED") if isinstance(verdict, Mapping) else "TARGET_VERIFICATION_FAILED"
            detail = dict(verdict) if isinstance(verdict, Mapping) else {}
            raise TufVerificationError(code, "下载目标未通过附加本地校验", detail)
    return TufVerificationResult(
        artifact_path=str(artifact_file),
        target_path=target_path,
        sha256=actual_sha,
        length=actual_length,
        build_no=int(meta["build_no"]),
        display_version=str(meta["display_version"]),
        native_version=str(meta["native_version"]),
        metadata_ref=str(meta["metadata_ref"]),
        target_key=str(meta["target_key"]),
        publisher_ref=str(meta["publisher_ref"]),
        trust_domain=str(meta["trust_domain"]),
        custom=dict(meta),
    )
