"""P0-4 自有直发：尝试日志、可恢复下载、受控暂存、交接复核与重启健康状态。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping

from jiuwenswarm.genesis_updates.transport import open_update_request

try:
    import portalocker
except Exception:  # pragma: no cover - 运行环境缺依赖时由 _file_lock 失败关闭
    portalocker = None  # type: ignore[assignment]


STAGES = (
    "downloading", "verified", "waiting_exit", "handed_off",
    "checking_health", "healthy", "cancelled", "failed", "uncertain",
)
TERMINAL_AFTER_HANDOFF = {"handed_off", "checking_health", "healthy", "uncertain"}
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


class DirectUpdateError(Exception):
    def __init__(self, code: str, message: str = "", detail: Mapping[str, Any] | None = None) -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.detail = dict(detail or {})


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp-{os.getpid()}-{time.monotonic_ns()}")
    data = json.dumps(dict(payload), ensure_ascii=False, sort_keys=True).encode("utf-8")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    finally:
        temporary.unlink(missing_ok=True)


class AttemptLog:
    """按安装实例保存的本地尝试日志，仅保存短效引用与阶段，不写入登录凭据。"""

    def __init__(self, state_dir: str | Path) -> None:
        self.state_dir = Path(state_dir)
        self.attempts_dir = self.state_dir / "attempts"
        self.lock_path = self.state_dir / "update.lock"

    def _path(self, attempt_id: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", attempt_id or ""):
            raise DirectUpdateError("ATTEMPT_ID_INVALID", "尝试 ID 非法")
        return self.attempts_dir / f"{attempt_id}.json"

    def read(self, attempt_id: str) -> dict[str, Any]:
        path = self._path(attempt_id)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise DirectUpdateError("ATTEMPT_NOT_FOUND", "本地尝试日志不存在") from exc
        except Exception as exc:  # noqa: BLE001
            raise DirectUpdateError("ATTEMPT_LOG_INVALID", "本地尝试日志损坏") from exc
        if not isinstance(payload, dict) or payload.get("attempt_id") != attempt_id:
            raise DirectUpdateError("ATTEMPT_LOG_INVALID", "本地尝试日志损坏")
        return payload

    def create(self, attempt_id: str, **fields: Any) -> dict[str, Any]:
        path = self._path(attempt_id)
        if path.exists():
            raise DirectUpdateError("ATTEMPT_EXISTS", "尝试 ID 已存在")
        now = _iso(utcnow())
        payload: dict[str, Any] = {
            "schema_version": 1,
            "attempt_id": attempt_id,
            "stage": "downloading",
            "created_at": now,
            "updated_at": now,
            "failure_category": "",
        }
        payload.update(fields)
        stage = payload.get("stage")
        if stage not in STAGES:
            raise DirectUpdateError("ATTEMPT_STAGE_INVALID", "尝试阶段非法")
        _atomic_write_json(path, payload)
        return payload

    def update(self, attempt_id: str, **fields: Any) -> dict[str, Any]:
        current = self.read(attempt_id)
        if "stage" in fields and fields["stage"] not in STAGES:
            raise DirectUpdateError("ATTEMPT_STAGE_INVALID", "尝试阶段非法")
        if current.get("stage") in {"healthy", "cancelled"} and fields.get("stage") not in {None, current.get("stage")}:
            raise DirectUpdateError("ATTEMPT_TERMINAL", "尝试已处于不可逆终态")
        current.update(fields)
        current["updated_at"] = _iso(utcnow())
        _atomic_write_json(self._path(attempt_id), current)
        return current

    def list_attempts(self) -> list[dict[str, Any]]:
        if not self.attempts_dir.is_dir():
            return []
        attempts = []
        for path in sorted(self.attempts_dir.glob("*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            if isinstance(payload, dict):
                attempts.append(payload)
        return attempts


@contextmanager
def update_lock(state_dir: str | Path, *, timeout: float = 0.0) -> Iterator[None]:
    """跨进程单写者锁；拿不到锁立即失败，避免两个窗口同时安装。"""
    root = Path(state_dir)
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / "update.lock"
    if portalocker is None:
        descriptor = None
        try:
            descriptor = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc:
            raise DirectUpdateError("UPDATE_IN_PROGRESS", "已有更新在不同窗口或进程中进行") from exc
        try:
            yield
        finally:
            if descriptor is not None:
                try:
                    os.close(descriptor)
                finally:
                    lock_path.unlink(missing_ok=True)
        return
    handle = lock_path.open("a+")
    try:
        try:
            portalocker.lock(handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
        except Exception as exc:  # noqa: BLE001
            raise DirectUpdateError("UPDATE_IN_PROGRESS", "已有更新在不同窗口或进程中进行") from exc
        yield
    finally:
        try:
            portalocker.unlock(handle)
        except Exception:
            pass
        handle.close()


def safe_artifact_filename(filename: str) -> str:
    base = os.path.basename(str(filename or "").replace("\\", "/"))
    cleaned = _SAFE_FILENAME_RE.sub("_", base).strip("._")
    if not cleaned:
        raise DirectUpdateError("ARTIFACT_FILENAME_INVALID", "制品文件名非法")
    return cleaned[:120]


def _headers_lower(headers: Mapping[str, str] | None) -> dict[str, str]:
    return {str(k).lower(): str(v) for k, v in dict(headers or {}).items()}


def _parse_content_range(value: str | None) -> tuple[int, int, int] | None:
    match = re.fullmatch(r"bytes\s+(\d+)-(\d+)/(\d+)", (value or "").strip())
    if not match:
        return None
    start, end, total = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    if start > end or total <= 0 or end >= total:
        return None
    return start, end, total


@dataclass(frozen=True)
class DownloadResponse:
    status: int
    headers: dict[str, str]
    body: Iterable[bytes]


def urllib_transport(url: str, headers: Mapping[str, str]) -> DownloadResponse:
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        response = open_update_request(request, timeout=30)
    except urllib.error.HTTPError as exc:
        with exc:
            return DownloadResponse(status=exc.code, headers=dict(exc.headers.items()), body=[])
    return DownloadResponse(
        status=response.status,
        headers=dict(response.headers.items()),
        body=iter(lambda: response.read(64 * 1024), b""),
    )


def post_json_transport(
    url: str,
    payload: Mapping[str, Any],
    *,
    auth_token: str | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(dict(payload), ensure_ascii=False).encode("utf-8")
    headers = {"content-type": "application/json", "accept": "application/json"}
    if auth_token:
        headers["authorization"] = f"Bearer {auth_token}"
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with open_update_request(request, timeout=30) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        with exc:
            raw = exc.read()
            status = exc.code
    try:
        document = json.loads(raw.decode("utf-8")) if raw else {}
    except Exception:
        document = {}
    return status, document if isinstance(document, dict) else {}


def _invoke_post(
    post: Callable[..., tuple[int, dict[str, Any]]],
    url: str,
    payload: Mapping[str, Any],
    auth_token: str | None,
) -> tuple[int, dict[str, Any]]:
    if auth_token and post is post_json_transport:
        return post_json_transport(url, payload, auth_token=auth_token)
    return post(url, payload)


def request_download_ticket(
    api_base: str,
    *,
    decision_ref: str,
    artifact_id: str,
    attempt_id: str,
    auth_token: str | None = None,
    post: Callable[[str, Mapping[str, Any]], tuple[int, dict[str, Any]]] = post_json_transport,
) -> dict[str, Any]:
    url = f"{api_base.rstrip('/')}/api/v1/client-updates/download-tickets"
    status, document = _invoke_post(
        post,
        url,
        {
            "decision_ref": decision_ref,
            "artifact_id": artifact_id,
            "attempt_id": attempt_id,
        },
        auth_token,
    )
    if status == 409:
        raise DirectUpdateError("RECHECK_REQUIRED", "下载选择已失效，请重新检查更新")
    if status == 401:
        raise DirectUpdateError("ENTERPRISE_AUTH_REQUIRED", "登录凭证已过期，请重新登录")
    if status == 403:
        raise DirectUpdateError("DECISION_SUBJECT_MISMATCH", "决策引用属于其他登录主体")
    if not 200 <= status < 300:
        raise DirectUpdateError("DOWNLOAD_TICKET_REJECTED", "签发下载票据失败", {"status": status})
    if document.get("mode") != "direct":
        raise DirectUpdateError("DOWNLOAD_TICKET_MODE_INVALID", "下载票据用途不是自有直发")
    for key in ("download_ref", "artifact_id", "bytes", "sha256", "etag", "filename", "expires_at"):
        if key not in document:
            raise DirectUpdateError("DOWNLOAD_TICKET_INVALID", "下载票据响应不完整")
    if not isinstance(document.get("bytes"), int) or document["bytes"] <= 0:
        raise DirectUpdateError("DOWNLOAD_TICKET_INVALID", "下载票据长度非法")
    if not str(document.get("etag", "")).startswith('"') or not str(document.get("etag", "")).endswith('"'):
        raise DirectUpdateError("DOWNLOAD_TICKET_INVALID", "缺少强 ETag")
    return document


def request_install_check(
    api_base: str,
    *,
    decision_ref: str,
    attempt_id: str,
    sha256: str,
    installed_build_no: int,
    auth_token: str | None = None,
    post: Callable[[str, Mapping[str, Any]], tuple[int, dict[str, Any]]] = post_json_transport,
) -> dict[str, Any]:
    url = f"{api_base.rstrip('/')}/api/v1/client-updates/install-checks"
    status, document = _invoke_post(
        post,
        url,
        {
            "decision_ref": decision_ref,
            "attempt_id": attempt_id,
            "sha256": sha256,
            "installed_build_no": installed_build_no,
        },
        auth_token,
    )
    if status == 409:
        code = str(document.get("code") or (document.get("detail") or {}).get("code") or "RECHECK_REQUIRED")
        if code == "INSTALL_CHECK_ALREADY_ISSUED":
            raise DirectUpdateError("INSTALL_CHECK_ALREADY_ISSUED", "该安装尝试已签发过许可")
        raise DirectUpdateError("RECHECK_REQUIRED", "安装前复核未通过，请重新检查更新")
    if status == 401:
        raise DirectUpdateError("ENTERPRISE_AUTH_REQUIRED", "登录凭证已过期，请重新打开当前版本登录")
    if status == 403:
        raise DirectUpdateError("DECISION_SUBJECT_MISMATCH", "决策引用属于其他登录主体")
    if not 200 <= status < 300:
        raise DirectUpdateError("INSTALL_CHECK_REJECTED", "安装前复核失败", {"status": status})
    for key in ("permit_ref", "decision_ref", "attempt_id", "target_key", "artifact_id", "build_no", "native_version", "sha256", "expires_at"):
        if key not in document:
            raise DirectUpdateError("INSTALL_CHECK_INVALID", "安装许可响应不完整")
    if document.get("sha256") != sha256:
        raise DirectUpdateError("INSTALL_CHECK_INVALID", "安装许可摘要不匹配")
    return document


def _should_attach_download_auth(download_url: str, trusted_api_base: str | None) -> bool:
    from urllib.parse import urlsplit

    parsed = urlsplit(str(download_url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    from jiuwenswarm.genesis_env.schema import BLOCKED_PUBLIC_HUB_HOSTS

    if host in BLOCKED_PUBLIC_HUB_HOSTS:
        return False
    if not trusted_api_base:
        from jiuwenswarm.genesis_env.bridge import is_trusted_genesis_endpoint

        return is_trusted_genesis_endpoint(download_url, kind="update")
    base = urlsplit(str(trusted_api_base).strip())
    if base.scheme in {"http", "https"} and base.hostname:
        port_dl = parsed.port or (443 if parsed.scheme == "https" else 80)
        port_base = base.port or (443 if base.scheme == "https" else 80)
        if (
            parsed.scheme == base.scheme and host == base.hostname.lower() and port_dl == port_base
            and parsed.path.startswith(base.path.rstrip("/") + "/")
        ):
            return True
    from jiuwenswarm.genesis_env.bridge import is_trusted_genesis_endpoint

    return is_trusted_genesis_endpoint(download_url, kind="update")


def download_with_resume(
    *,
    ticket: Mapping[str, Any],
    download_url: str,
    attempt_id: str,
    staging_root: str | Path,
    log: AttemptLog | None = None,
    transport: Callable[[str, Mapping[str, str]], DownloadResponse] = urllib_transport,
    disk_free_bytes: Callable[[Path], int] | None = None,
    auth_token: str | None = None,
    trusted_api_base: str | None = None,
    refresh_ticket: Callable[[], Mapping[str, Any]] | None = None,
    on_progress: Callable[[int, int, int], None] | None = None,
    max_retries: int = 4,
    chunk_size: int = 64 * 1024,
) -> dict[str, Any]:
    """受控 Range 下载：校验强 ETag/If-Range/206/200 重置/416、长度与摘要，支持实时进度与 409 续票。"""
    filename = safe_artifact_filename(str(ticket.get("filename") or "artifact.bin"))
    total = int(ticket["bytes"])
    sha256_expected = str(ticket["sha256"])
    etag = str(ticket["etag"])
    download_ref = str(ticket["download_ref"])
    staging_base = Path(staging_root)
    staging_base.mkdir(parents=True, exist_ok=True)
    for parent in (staging_base, staging_base / attempt_id):
        if parent.exists() and parent.is_symlink():
            raise DirectUpdateError("STAGING_PATH_UNSAFE", "暂存目录不能是符号链接")
        parent.mkdir(parents=True, exist_ok=True)
    final_path = staging_base / attempt_id / filename
    if final_path.is_symlink():
        raise DirectUpdateError("STAGING_PATH_UNSAFE", "暂存目标不能是符号链接")
    part_path = final_path.with_name(f"{filename}.part")
    meta_path = final_path.with_name(f"{filename}.part.meta.json")

    existing_etag = ""
    try:
        meta_document = json.loads(meta_path.read_text(encoding="utf-8"))
        existing_etag = str(meta_document.get("etag") or "")
    except Exception:
        existing_etag = ""
    if existing_etag and existing_etag != etag:
        part_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
    offset = part_path.stat().st_size if part_path.exists() else 0
    if offset > total:
        part_path.unlink(missing_ok=True)
        offset = 0
    if log is not None:
        log.update(attempt_id, stage="downloading", bytes_downloaded=offset)
    free_bytes = disk_free_bytes(staging_base) if disk_free_bytes else shutil.disk_usage(staging_base).free
    if free_bytes < total - offset:
        raise DirectUpdateError("INSUFFICIENT_SPACE", "磁盘可用空间不足", {"free_bytes": free_bytes, "required": total - offset})
    _atomic_write_json(meta_path, {"etag": etag, "total": total, "sha256": sha256_expected})

    attempts = 0
    refreshed_once = False
    started_at = time.monotonic()
    start_offset = offset
    last_report_at = started_at
    last_report_bytes = offset
    if on_progress is not None:
        on_progress(offset, total, 0)
    while offset < total and attempts <= max_retries:
        attempts += 1
        headers = {
            "accept": "application/octet-stream",
            "X-Workpal-Download-Ref": download_ref,
        }
        if auth_token and _should_attach_download_auth(download_url, trusted_api_base):
            headers["Authorization"] = f"Bearer {auth_token}"
        if offset > 0:
            headers["Range"] = f"bytes={offset}-"
            headers["If-Range"] = etag
        try:
            response = transport(download_url, headers)
        except Exception as exc:  # noqa: BLE001
            if attempts > max_retries:
                raise DirectUpdateError("DOWNLOAD_FAILED", "下载传输失败") from exc
            continue
        status = int(response.status)
        response_headers = _headers_lower(response.headers)
        response_etag = response_headers.get("etag", "")
        if status == 409 and refresh_ticket is not None and not refreshed_once:
            refreshed_once = True
            next_ticket = refresh_ticket()
            if str(next_ticket.get("etag") or "") != etag:
                part_path.unlink(missing_ok=True)
                meta_path.unlink(missing_ok=True)
                raise DirectUpdateError("OBJECT_CHANGED", "下载对象已变化，请重新检查更新")
            download_ref = str(next_ticket["download_ref"])
            continue
        if status == 416:
            raise DirectUpdateError("RANGE_NOT_SATISFIABLE", "续传范围不可满足，请重新检查更新")
        if status in {401, 403, 404, 409}:
            raise DirectUpdateError("RECHECK_REQUIRED", "下载资格或制品已失效，请重新检查更新")
        if status >= 500:
            if attempts > max_retries:
                raise DirectUpdateError("SERVICE_UNAVAILABLE", "下载服务暂不可用")
            continue
        if response_etag and response_etag != etag:
            # 对象已变化：丢弃旧分片并要求重新检查/重新出票
            part_path.unlink(missing_ok=True)
            meta_path.unlink(missing_ok=True)
            raise DirectUpdateError("OBJECT_CHANGED", "下载对象已变化，请重新检查更新")
        if status == 206:
            parsed = _parse_content_range(response_headers.get("content-range"))
            if parsed is None or parsed[0] != offset or parsed[2] != total:
                part_path.unlink(missing_ok=True)
                meta_path.unlink(missing_ok=True)
                raise DirectUpdateError("RANGE_MISMATCH", "续传分片起点或总长不一致")
            mode = "ab"
        elif status == 200:
            # 服务端忽略 Range 或重置：必须从头写，丢弃旧分片
            if offset > 0:
                part_path.unlink(missing_ok=True)
                offset = 0
                start_offset = 0
                _atomic_write_json(meta_path, {"etag": etag, "total": total, "sha256": sha256_expected})
            mode = "wb"
        else:
            raise DirectUpdateError("DOWNLOAD_RESPONSE_INVALID", "下载响应状态异常", {"status": status})
        try:
            with part_path.open(mode) as stream:
                for chunk in response.body:
                    if not chunk:
                        continue
                    payload = bytes(chunk)
                    if offset + len(payload) > total:
                        raise DirectUpdateError("TARGET_LENGTH_MISMATCH", "下载内容超过票据长度")
                    stream.write(payload)
                    offset += len(payload)
                    if on_progress is not None:
                        now_mono = time.monotonic()
                        if (offset - last_report_bytes) >= 256 * 1024 or (now_mono - last_report_at) >= 0.3 or offset == total:
                            elapsed = max(now_mono - started_at, 0.001)
                            speed_bps = int(max(0, offset - start_offset) / elapsed)
                            on_progress(offset, total, speed_bps)
                            last_report_at = now_mono
                            last_report_bytes = offset
                stream.flush()
                os.fsync(stream.fileno())
        except DirectUpdateError:
            raise
        except Exception as exc:  # noqa: BLE001 - 流中断按剩余重试
            if attempts > max_retries:
                raise DirectUpdateError("DOWNLOAD_INTERRUPTED", "下载中断且重试耗尽") from exc
            continue
        if log is not None:
            log.update(attempt_id, stage="downloading", bytes_downloaded=offset)

    if offset != total:
        raise DirectUpdateError("DOWNLOAD_INCOMPLETE", "下载未完成，请重试续传")
    actual_sha = _sha256_file(part_path)
    if actual_sha != sha256_expected:
        part_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
        raise DirectUpdateError("TARGET_INTEGRITY_MISMATCH", "下载制品摘要不匹配")
    if final_path.exists() and final_path.is_symlink():
        raise DirectUpdateError("STAGING_PATH_UNSAFE", "暂存目标不能是符号链接")
    os.replace(part_path, final_path)
    meta_path.unlink(missing_ok=True)
    try:
        os.chmod(final_path, 0o600)
    except OSError:
        pass
    if log is not None:
        log.update(
            attempt_id, stage="verified", file_path=str(final_path),
            sha256=actual_sha, bytes=total, bytes_downloaded=total,
        )
    return {
        "file_path": str(final_path),
        "sha256": actual_sha,
        "bytes": total,
        "etag": etag,
    }


def fail_attempt(log: AttemptLog, attempt_id: str, code: str, **extra: Any) -> dict[str, Any]:
    try:
        from jiuwenswarm.genesis_governance.gating import record_governance_health_error

        record_governance_health_error("updater", "UPDATE_FAILED")
    except Exception:  # noqa: BLE001
        pass
    return log.update(attempt_id, stage="failed", failure_category=code, **extra)


def run_install_helper(
    *,
    attempt_id: str,
    state_dir: str | Path,
    api_base: str,
    installed_build_no: int,
    verify_local_file: Callable[[str, Mapping[str, Any]], Mapping[str, Any]],
    launch_installer: Callable[[str], Any],
    wait_exit: Callable[[], bool] | None = None,
    wait_ports: Callable[[], bool] | None = None,
    auth_token: str | None = None,
    post: Callable[[str, Mapping[str, Any]], tuple[int, dict[str, Any]]] = post_json_transport,
    now_fn: Callable[[], datetime] = utcnow,
) -> dict[str, Any]:
    """受信助手：等待退出/端口释放，最后时刻在线复核并再验文件后启动安装器。"""
    log = AttemptLog(state_dir)
    with update_lock(state_dir):
        attempt = log.read(attempt_id)
        if attempt.get("stage") in TERMINAL_AFTER_HANDOFF:
            return attempt
        if attempt.get("stage") in {"cancelled", "failed"}:
            raise DirectUpdateError("ATTEMPT_TERMINAL", "尝试已终止，不能继续交接")
        if attempt.get("stage") == "waiting_exit":
            pass
        else:
            log.update(attempt_id, stage="waiting_exit")
        decision_ref = str(attempt.get("decision_ref") or "")
        file_path = str(attempt.get("file_path") or "")
        sha256_expected = str(attempt.get("sha256") or "")
        if not decision_ref or not file_path or not sha256_expected:
            fail_attempt(log, attempt_id, "ATTEMPT_INCOMPLETE")
            raise DirectUpdateError("ATTEMPT_INCOMPLETE", "尝试缺少交接必要信息")
        if wait_exit is not None and wait_exit() is not True:
            fail_attempt(log, attempt_id, "EXIT_NOT_CONFIRMED")
            raise DirectUpdateError("EXIT_NOT_CONFIRMED", "未确认旧进程正常退出")
        if wait_ports is not None and wait_ports() is not True:
            fail_attempt(log, attempt_id, "PORTS_NOT_RELEASED")
            raise DirectUpdateError("PORTS_NOT_RELEASED", "端口仍被占用，停止交接")
        first_verify = verify_local_file(file_path, attempt)
        if not isinstance(first_verify, Mapping) or first_verify.get("ok") is not True:
            code = str((first_verify or {}).get("code") or "TARGET_REPLACED") if isinstance(first_verify, Mapping) else "TARGET_REPLACED"
            fail_attempt(log, attempt_id, code)
            raise DirectUpdateError(code, "交接前文件校验失败")
        try:
            permit = request_install_check(
                api_base,
                decision_ref=decision_ref,
                attempt_id=attempt_id,
                sha256=sha256_expected,
                installed_build_no=installed_build_no,
                auth_token=auth_token,
                post=post,
            )
        except DirectUpdateError as exc:
            fail_attempt(log, attempt_id, exc.code)
            raise
        permit_expires = _parse_iso(str(permit["expires_at"]))
        if permit_expires <= now_fn():
            fail_attempt(log, attempt_id, "PERMIT_EXPIRED")
            raise DirectUpdateError("PERMIT_EXPIRED", "安装许可已过期，请重新打开当前版本检查")
        second_verify = verify_local_file(file_path, attempt)
        if not isinstance(second_verify, Mapping) or second_verify.get("ok") is not True:
            code = str((second_verify or {}).get("code") or "TARGET_REPLACED") if isinstance(second_verify, Mapping) else "TARGET_REPLACED"
            fail_attempt(log, attempt_id, code, permit_ref=str(permit["permit_ref"]))
            raise DirectUpdateError(code, "启动安装器前文件被替换或校验失败")
        log.update(
            attempt_id, permit_ref=str(permit["permit_ref"]),
            permit_expires_at=str(permit["expires_at"]),
        )
        try:
            launch_installer(file_path)
        except Exception as exc:  # noqa: BLE001 - 启动失败时保持可由当前版本重开
            fail_attempt(log, attempt_id, "LAUNCH_FAILED", permit_ref=str(permit["permit_ref"]))
            raise DirectUpdateError("LAUNCH_FAILED", "启动安装器失败，请使用当前版本重新尝试") from exc
        return log.update(
            attempt_id, stage="handed_off", handed_off_at=_iso(now_fn()),
            failure_category="",
        )


def evaluate_startup_health(
    *,
    attempt: Mapping[str, Any],
    installed_identity: Mapping[str, Any],
    services_healthy: bool | None,
    migration_complete: bool | None,
    data_readable: bool | None,
) -> tuple[bool, list[str]]:
    blockers: list[str] = []
    if installed_identity.get("status") != "verified":
        blockers.append("IDENTITY_UNVERIFIED")
    if installed_identity.get("target_key") != attempt.get("target_key"):
        blockers.append("TARGET_MISMATCH")
    if installed_identity.get("build_no") != attempt.get("build_no"):
        blockers.append("BUILD_MISMATCH")
    if installed_identity.get("native_version") != attempt.get("native_version"):
        blockers.append("NATIVE_VERSION_MISMATCH")
    if services_healthy is not True:
        blockers.append("SERVICES_UNKNOWN" if services_healthy is None else "SERVICES_UNHEALTHY")
    if migration_complete is not True:
        blockers.append("MIGRATION_UNKNOWN" if migration_complete is None else "MIGRATION_INCOMPLETE")
    if data_readable is not True:
        blockers.append("DATA_UNREADABLE" if data_readable is False else "DATA_UNVERIFIED")
    return not blockers, blockers


def observe_startup_health(
    *,
    state_dir: str | Path,
    attempt_id: str,
    installed_identity: Mapping[str, Any],
    services_healthy: bool | None,
    migration_complete: bool | None,
    data_readable: bool | None,
) -> dict[str, Any]:
    """新进程核实健康；证据不足保持 uncertain，迟到健康证据可收敛为 healthy。"""
    log = AttemptLog(state_dir)
    attempt = log.read(attempt_id)
    if attempt.get("stage") not in {"handed_off", "checking_health", "uncertain"}:
        return attempt
    log.update(attempt_id, stage="checking_health")
    healthy, blockers = evaluate_startup_health(
        attempt=attempt,
        installed_identity=installed_identity,
        services_healthy=services_healthy,
        migration_complete=migration_complete,
        data_readable=data_readable,
    )
    if healthy:
        return log.update(attempt_id, stage="healthy", health_blockers=[], failure_category="")
    return log.update(attempt_id, stage="uncertain", health_blockers=blockers, failure_category="HEALTH_UNKNOWN")
