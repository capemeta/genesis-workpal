"""P0-4 本地安装保护：校验暂存文件摘要、TUF 元数据以及 Windows Authenticode/发布者/版本。"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from jiuwenswarm.genesis_updates.transport import open_update_request, require_update_target
from jiuwenswarm.genesis_updates.signing import read_trust_file, verify_payload_bytes
from jiuwenswarm.genesis_updates.tuf_verifier import TufVerificationError, verify_tuf_staged_file


class VerificationError(Exception):
    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _powershell_authenticode(file_path: str) -> dict[str, Any]:
    script = (
        "$sig = Get-AuthenticodeSignature -LiteralPath $env:WORKPAL_VERIFY_FILE;"
        "$item = Get-Item -LiteralPath $env:WORKPAL_VERIFY_FILE;"
        "Write-Output (@{status=$sig.Status.ToString();"
        "publisher=if($sig.SignerCertificate){$sig.SignerCertificate.Subject}else{''};"
        "productVersion=$item.VersionInfo.ProductVersion} | ConvertTo-Json -Compress)"
    )
    env = {**os.environ, "WORKPAL_VERIFY_FILE": file_path}
    try:
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            env=env, capture_output=True, text=True, timeout=30, check=False,
        )
    except Exception as exc:  # noqa: BLE001
        raise VerificationError("SIGNATURE_VERIFIER_UNAVAILABLE", "无法启动 Windows 签名校验") from exc
    if completed.returncode != 0:
        raise VerificationError("SIGNATURE_VERIFIER_FAILED", "Windows 签名校验失败")
    try:
        payload = json.loads(completed.stdout.strip())
    except Exception as exc:  # noqa: BLE001
        raise VerificationError("SIGNATURE_VERIFIER_FAILED", "签名校验输出无效") from exc
    return payload if isinstance(payload, dict) else {}


def verify_windows_artifact(
    file_path: str | Path,
    *,
    expected_publisher: str,
    expected_native_version: str,
    require_signature: bool = True,
    authenticode_runner: Callable[[str], Mapping[str, Any]] | None = None,
    pe_version_reader: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    if not expected_native_version or (require_signature and not expected_publisher):
        raise VerificationError("VERIFICATION_CONFIG_MISSING", "缺少预期发布者或原生版本配置")
    path = str(Path(file_path))
    if authenticode_runner is not None:
        try:
            result = authenticode_runner(path)
        except VerificationError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise VerificationError("SIGNATURE_VERIFIER_UNAVAILABLE") from exc
        if not isinstance(result, Mapping):
            raise VerificationError("SIGNATURE_INVALID")
        status_raw = str(result.get("status") or "").strip()
        status_lower = status_raw.lower()
        sig_valid = result.get("valid") is True and status_lower in {"valid", ""}
        publisher = str(result.get("publisher") or "")
        pe_version = str(result.get("productVersion") or result.get("nativeVersion") or "")
    elif pe_version_reader is not None:
        payload = _powershell_authenticode(path)
        status_raw = str(payload.get("status") or "").strip()
        status_lower = status_raw.lower()
        sig_valid = status_lower == "valid"
        publisher = str(payload.get("publisher") or "")
        pe_version = str(pe_version_reader(path) or "")
    else:
        if sys_platform() != "win32":
            raise VerificationError("SIGNATURE_VERIFIER_UNAVAILABLE", "当前平台不支持 Windows 签名校验")
        payload = _powershell_authenticode(path)
        status_raw = str(payload.get("status") or "").strip()
        status_lower = status_raw.lower()
        sig_valid = status_lower == "valid"
        publisher = str(payload.get("publisher") or "")
        pe_version = str(payload.get("productVersion") or "")

    # 已签名但哈希损坏（疑似篡改）在任何模式下都必须阻断。
    if status_lower == "hashmismatch":
        raise VerificationError("SIGNATURE_TAMPERED", "安装包数字签名已损坏，可能被篡改")

    if require_signature:
        if not sig_valid:
            raise VerificationError("SIGNATURE_INVALID", "安装包签名无效或不受信任")
        if publisher != expected_publisher:
            raise VerificationError("PUBLISHER_MISMATCH", "安装包签名发布者与预期不一致")
        if pe_version != expected_native_version:
            raise VerificationError("NATIVE_VERSION_MISMATCH", "安装包原生版本与预期不一致")
        return {"signature_status": "signed", "warnings": []}

    # advisory 模式：PE 原生版本仍强制校验；若有商业签名则优先识别为已签名，未签名则给出明确告警但不阻断。
    if pe_version != expected_native_version:
        raise VerificationError("NATIVE_VERSION_MISMATCH", "安装包原生版本与预期不一致")
    if sig_valid:
        if expected_publisher and publisher != expected_publisher:
            raise VerificationError("PUBLISHER_MISMATCH", "安装包签名发布者与预期不一致")
        return {"signature_status": "signed", "warnings": []}
    signature_status = "unsigned" if status_lower in {"", "notsigned"} else "untrusted"
    return {
        "signature_status": signature_status,
        "warnings": ["WINDOWS_SIGNATURE_UNVERIFIED"],
    }


def sys_platform() -> str:
    import sys

    return sys.platform


def verify_signed_release_manifest(
    file_path: Path,
    manifest_config: Mapping[str, Any],
    *,
    expected_sha: str,
    auth_token: str | None = None,
    manifest_fetcher: Callable[[str, str | None], Mapping[str, Any]] | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """拉取并验签服务端 SignedReleaseManifest（Ed25519 + manifest_seq 单调防回滚 + 14 天有效期）。"""
    manifest_url = str(manifest_config.get("manifest_url") or "").strip()
    trust_path = Path(str(manifest_config.get("trust_path") or ""))
    seq_state_path = Path(str(manifest_config.get("seq_state_path") or "")) if manifest_config.get("seq_state_path") else None
    expected = dict(manifest_config.get("expected") or {})
    if not manifest_url or not trust_path.is_file():
        raise VerificationError("MANIFEST_CONFIG_MISSING", "缺少签名更新清单地址或信任公钥文件")
    try:
        trust_material = read_trust_file(trust_path)
    except Exception as exc:  # noqa: BLE001
        raise VerificationError("TRUST_ROOT_MISSING", "无法读取预置信任公钥") from exc
    from jiuwenswarm.genesis_env.bridge import is_trusted_genesis_endpoint

    try:
        require_update_target(manifest_url)
    except ValueError as exc:
        raise VerificationError("UNTRUSTED_UPDATE_ENDPOINT") from exc
    if not is_trusted_genesis_endpoint(manifest_url, kind="update"):
        auth_token = None
    if manifest_fetcher is not None:
        envelope = manifest_fetcher(manifest_url, auth_token)
    else:
        headers = {"accept": "application/json"}
        if auth_token:
            headers["authorization"] = f"Bearer {auth_token}"
        req = urllib.request.Request(manifest_url, headers=headers, method="GET")
        try:
            with open_update_request(req, timeout=20) as resp:
                envelope = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise VerificationError("MANIFEST_UNAVAILABLE", "无法获取签名更新清单") from exc
    if not isinstance(envelope, Mapping):
        raise VerificationError("MANIFEST_INVALID", "签名更新清单响应无效")
    raw_manifest = envelope.get("manifest_raw")
    sig_doc = envelope.get("signature")
    if not isinstance(raw_manifest, str) or not isinstance(sig_doc, Mapping):
        raise VerificationError("MANIFEST_INVALID", "签名更新清单缺少原始载荷或签名")
    payload_bytes = raw_manifest.encode("utf-8")
    verified = verify_payload_bytes(payload_bytes, sig_doc, trust_material)
    if not verified.ok:
        raise VerificationError(verified.code or "SIGNATURE_INVALID", "签名更新清单 Ed25519 验签失败")
    try:
        manifest = json.loads(raw_manifest)
    except ValueError as exc:
        raise VerificationError("MANIFEST_INVALID", "签名更新清单 JSON 无效") from exc
    if manifest.get("schema_version") != 1 or manifest.get("product") != "workpal":
        raise VerificationError("MANIFEST_INVALID", "签名更新清单协议版本不支持")
    manifest_seq = manifest.get("manifest_seq")
    if not isinstance(manifest_seq, int) or manifest_seq <= 0:
        raise VerificationError("MANIFEST_INVALID", "清单序号非法")
    current = (now_fn or (lambda: datetime.now(timezone.utc)))()
    try:
        expires_at = datetime.fromisoformat(str(manifest.get("expires_at") or "").replace("Z", "+00:00"))
    except ValueError as exc:
        raise VerificationError("MANIFEST_INVALID", "清单过期时间无效") from exc
    if expires_at + timedelta(minutes=5) < current:
        raise VerificationError("MANIFEST_EXPIRED", "签名更新清单已过期")
    trust_domain = str(manifest.get("trust_domain") or "")
    if expected.get("trust_domain") and trust_domain != expected.get("trust_domain"):
        raise VerificationError("TRUST_DOMAIN_MISMATCH", "清单信任域与安装身份不匹配")

    # 防回滚：检查并持久化 last_verified_manifest_seq
    last_seq = 0
    seq_map: dict[str, int] = {}
    if seq_state_path is not None and seq_state_path.is_file():
        try:
            raw_seq = json.loads(seq_state_path.read_text(encoding="utf-8"))
            if isinstance(raw_seq, dict):
                seq_map = {str(k): int(v) for k, v in raw_seq.items() if isinstance(v, int)}
                last_seq = seq_map.get(trust_domain, 0)
        except Exception:
            seq_map = {}
    if manifest_seq < last_seq:
        raise VerificationError("MANIFEST_ROLLBACK", "检测到旧代次更新清单，已拒绝回滚")

    target_key = str(expected.get("target_key") or "")
    build_no = expected.get("build_no")
    installed_build_no = expected.get("installed_build_no")
    if isinstance(installed_build_no, int) and isinstance(build_no, int) and build_no <= installed_build_no:
        raise VerificationError("TARGET_VERSION_NOT_HIGHER", "目标构建号未高于已装构建")
    matched = next(
        (
            item for item in (manifest.get("targets") or [])
            if isinstance(item, Mapping)
            and item.get("target_key") == target_key
            and item.get("build_no") == build_no
        ),
        None,
    )
    if matched is None:
        raise VerificationError("TARGET_NOT_FOUND", "签名更新清单未包含目标构建")
    if str(matched.get("sha256") or "") != expected_sha:
        raise VerificationError("TARGET_INTEGRITY_MISMATCH", "本地制品摘要与签名清单不一致")
    actual_size = file_path.stat().st_size
    if int(matched.get("bytes") or 0) != actual_size:
        raise VerificationError("TARGET_LENGTH_MISMATCH", "本地制品大小与签名清单不一致")
    if expected.get("native_version") and matched.get("native_version") != expected.get("native_version"):
        raise VerificationError("NATIVE_VERSION_MISMATCH", "原生版本与签名清单不一致")
    if expected.get("app_id") and matched.get("app_id") != expected.get("app_id"):
        raise VerificationError("TARGET_IDENTITY_MISMATCH", "应用标识与签名清单不一致")

    if seq_state_path is not None and manifest_seq > last_seq:
        seq_map[trust_domain] = manifest_seq
        seq_state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = seq_state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(seq_map, sort_keys=True), encoding="utf-8")
        os.replace(tmp, seq_state_path)
    return {
        "sha256": expected_sha,
        "build_no": int(matched["build_no"]),
        "manifest_seq": manifest_seq,
    }


def verify_staged_artifact(
    file_path: str | Path,
    attempt: Mapping[str, Any],
    *,
    authenticode_runner: Callable[[str], Mapping[str, Any]] | None = None,
    tuf_verifier: Callable[..., Any] = verify_tuf_staged_file,
    tuf_fetcher: Any | None = None,
    auth_token: str | None = None,
    manifest_fetcher: Callable[[str, str | None], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """安装助手交接前复核：支持轻量 SignedReleaseManifest 与既有 TUF 双模，始终强验摘要与原生版本。"""
    path = Path(file_path)
    if not path.is_file() or path.is_symlink():
        raise VerificationError("TARGET_REPLACED", "暂存安装包不存在或为符号链接")
    expected_sha = str(attempt.get("sha256") or "")
    if not expected_sha or _sha256_file(path) != expected_sha:
        raise VerificationError("TARGET_REPLACED", "暂存安装包摘要不匹配")
    verification = attempt.get("verification")
    if not isinstance(verification, Mapping) or not verification.get("windows"):
        raise VerificationError("VERIFICATION_CONFIG_MISSING", "缺少受信校验配置")

    manifest_config = verification.get("manifest")
    tuf_config = verification.get("tuf")
    if isinstance(manifest_config, Mapping) and str(manifest_config.get("manifest_url") or "").strip():
        manifest_result = verify_signed_release_manifest(
            path,
            manifest_config,
            expected_sha=expected_sha,
            auth_token=auth_token,
            manifest_fetcher=manifest_fetcher,
        )
        verified_sha = manifest_result["sha256"]
        verified_build_no = manifest_result["build_no"]
    elif isinstance(tuf_config, Mapping):
        try:
            require_update_target(str(tuf_config.get("metadata_base_url") or ""))
        except ValueError as exc:
            raise VerificationError("UNTRUSTED_UPDATE_ENDPOINT") from exc
        bootstrap_root = Path(str(tuf_config.get("bootstrap_root_path") or ""))
        try:
            bootstrap_bytes = bootstrap_root.read_bytes()
        except OSError as exc:
            raise VerificationError("TRUST_ROOT_MISSING", "缺少预置 TUF 信任根") from exc
        expected = dict(tuf_config.get("expected") or {})
        try:
            result = tuf_verifier(
                metadata_dir=str(tuf_config.get("metadata_dir") or ""),
                metadata_base_url=str(tuf_config.get("metadata_base_url") or ""),
                target_path=str(tuf_config.get("target_path") or ""),
                bootstrap_root=bootstrap_bytes,
                artifact_path=path,
                expected=expected,
                fetcher=tuf_fetcher,
            )
        except TufVerificationError as exc:
            raise VerificationError(exc.code, exc.message) from exc
        verified_sha = result.sha256
        verified_build_no = result.build_no
    else:
        raise VerificationError("VERIFICATION_CONFIG_MISSING", "缺少受信 Manifest 或 TUF 校验配置")

    warnings: list[str] = []
    signature_status = "not_applicable"
    windows_config = verification["windows"] if attempt.get("package_type") == "exe" else None
    if windows_config is not None:
        if not isinstance(windows_config, Mapping):
            raise VerificationError("VERIFICATION_CONFIG_MISSING", "Windows 校验配置无效")
        expected_publisher = str(windows_config.get("publisher") or "").strip()
        raw_require = windows_config.get("require_signature")
        require_signature = True if raw_require is None else bool(raw_require)
        win_result = verify_windows_artifact(
            path,
            expected_publisher=expected_publisher,
            expected_native_version=str(attempt.get("native_version") or ""),
            require_signature=require_signature,
            authenticode_runner=authenticode_runner,
        )
        signature_status = str(win_result.get("signature_status") or "signed")
        warnings.extend(str(w) for w in (win_result.get("warnings") or []))
    return {
        "ok": True,
        "sha256": verified_sha,
        "build_no": verified_build_no,
        "signature_status": signature_status,
        "warnings": warnings,
    }
