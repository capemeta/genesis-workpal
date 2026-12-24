"""P0-4 本地安装保护：校验暂存文件摘要、TUF 元数据以及 Windows Authenticode/发布者/版本。"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any, Callable, Mapping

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


def verify_staged_artifact(
    file_path: str | Path,
    attempt: Mapping[str, Any],
    *,
    authenticode_runner: Callable[[str], Mapping[str, Any]] | None = None,
    tuf_verifier: Callable[..., Any] = verify_tuf_staged_file,
    tuf_fetcher: Any | None = None,
) -> dict[str, Any]:
    """安装助手交接前复核：摘要、TUF 签名元数据、原生版本始终强校验；Windows 商业签名按模式严格或告警放行。"""
    path = Path(file_path)
    if not path.is_file() or path.is_symlink():
        raise VerificationError("TARGET_REPLACED", "暂存安装包不存在或为符号链接")
    expected_sha = str(attempt.get("sha256") or "")
    if not expected_sha or _sha256_file(path) != expected_sha:
        raise VerificationError("TARGET_REPLACED", "暂存安装包摘要不匹配")
    verification = attempt.get("verification")
    if not isinstance(verification, Mapping) or not verification.get("tuf") or not verification.get("windows"):
        raise VerificationError("VERIFICATION_CONFIG_MISSING", "缺少受信 TUF 或 Windows 校验配置")
    tuf_config = verification["tuf"]
    if not isinstance(tuf_config, Mapping):
        raise VerificationError("VERIFICATION_CONFIG_MISSING", "TUF 配置无效")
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
        "sha256": result.sha256,
        "build_no": result.build_no,
        "signature_status": signature_status,
        "warnings": warnings,
    }
