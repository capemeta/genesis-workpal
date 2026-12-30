"""WorkPal 自有直发本地 CLI：支持 stdin 注入短效认证令牌、实时进度输出、交接复核与启动健康自检。"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Sequence

from jiuwenswarm.genesis_updates.direct_update import (
    AttemptLog,
    DirectUpdateError,
    download_with_resume,
    observe_startup_health,
    request_download_ticket,
    run_install_helper,
    update_lock,
)
from jiuwenswarm.genesis_updates.identity import load_installed_identity
from jiuwenswarm.genesis_updates.verification import (
    VerificationError,
    verify_staged_artifact,
)


def _read_auth_token_from_stdin(enabled: bool) -> str | None:
    """仅从 stdin 读取一次短效 Bearer Token 并立即关闭，绝不通过命令行或环境变量传递凭据。"""
    if not enabled:
        return None
    try:
        line = sys.stdin.readline()
    except Exception:
        return None
    if not line:
        return None
    try:
        payload = json.loads(line)
        token = payload.get("auth_token") if isinstance(payload, dict) else None
        return str(token).strip() if isinstance(token, str) and token.strip() else None
    except Exception:
        return None


def _verify_local(attempt: dict, file_path: str, *, auth_token: str | None = None) -> dict:
    try:
        return verify_staged_artifact(file_path, attempt, auth_token=auth_token)
    except VerificationError as exc:
        return {"ok": False, "code": exc.code}


def _emit_json_line(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def command_download(args: argparse.Namespace) -> int:
    auth_token = _read_auth_token_from_stdin(bool(getattr(args, "auth_stdin", False)))
    log = AttemptLog(args.state_dir)
    with update_lock(args.state_dir):
        attempt = log.read(args.attempt_id)
        api_base = args.api_base
        decision_ref = str(attempt.get("decision_ref") or "")
        artifact_id = str(attempt.get("artifact_id") or "")
        if not api_base or not decision_ref or not artifact_id:
            raise DirectUpdateError("ATTEMPT_INCOMPLETE", "尝试缺少下载信息")
        ticket = request_download_ticket(
            api_base,
            decision_ref=decision_ref,
            artifact_id=artifact_id,
            attempt_id=args.attempt_id,
            auth_token=auth_token,
        )
        verification = attempt.get("verification")
        if not isinstance(verification, dict) or (
            not isinstance(verification.get("tuf"), dict)
            and not isinstance(verification.get("manifest"), dict)
        ):
            log.update(args.attempt_id, stage="failed", failure_category="VERIFICATION_CONFIG_MISSING")
            raise DirectUpdateError("VERIFICATION_CONFIG_MISSING", "缺少受信 Manifest 或 TUF 校验配置")
        if isinstance(verification.get("tuf"), dict):
            tuf_config = dict(verification["tuf"])
            if not tuf_config.get("target_path"):
                tuf_config["target_path"] = f"workpal/{attempt.get('target_key', '')}/{ticket['filename']}"
                verification = {**verification, "tuf": tuf_config}
                attempt = {**attempt, "verification": verification}

        def on_progress(downloaded: int, total: int, speed_bps: int) -> None:
            percent = min(100, int((downloaded * 100) / total)) if total > 0 else 0
            _emit_json_line({
                "event": "progress",
                "attempt_id": args.attempt_id,
                "downloaded": downloaded,
                "total": total,
                "percent": percent,
                "speed_bps": speed_bps,
            })

        def refresh_ticket() -> dict:
            return request_download_ticket(
                api_base,
                decision_ref=decision_ref,
                artifact_id=artifact_id,
                attempt_id=args.attempt_id,
                auth_token=auth_token,
            )

        result = download_with_resume(
            ticket=ticket,
            download_url=f"{api_base.rstrip('/')}/api/v1/client-updates/download-files",
            attempt_id=args.attempt_id,
            staging_root=Path(args.state_dir) / "staging",
            log=log,
            auth_token=auth_token,
            trusted_api_base=api_base,
            refresh_ticket=refresh_ticket,
            on_progress=on_progress,
        )
        log.update(args.attempt_id, verification=verification)
        verified = (
            _verify_local(attempt, result["file_path"], auth_token=auth_token)
            if auth_token
            else _verify_local(attempt, result["file_path"])
        )
        if verified.get("ok") is not True:
            code = str(verified.get("code") or "TARGET_VERIFICATION_FAILED")
            log.update(args.attempt_id, stage="failed", failure_category=code)
            raise DirectUpdateError(code, "下载后本地复核失败")
        log.update(
            args.attempt_id, stage="verified", file_path=result["file_path"],
            sha256=result["sha256"], bytes=result["bytes"], failure_category="",
            signature_status=str(verified.get("signature_status") or ""),
            warnings=list(verified.get("warnings") or []),
        )
    return 0


def command_handoff(args: argparse.Namespace) -> int:
    auth_token = _read_auth_token_from_stdin(bool(getattr(args, "auth_stdin", False)))
    log = AttemptLog(args.state_dir)
    _ = log.read(args.attempt_id)

    def verify_local_file(path_value: str, state: dict) -> dict:
        return (
            _verify_local(state, path_value, auth_token=auth_token)
            if auth_token
            else _verify_local(state, path_value)
        )

    def wait_exit() -> bool:
        if args.parent_pid <= 0:
            return True
        from jiuwenswarm.common.utils import wait_for_pid_exit

        try:
            wait_for_pid_exit(args.parent_pid, timeout=args.exit_timeout)
            return True
        except Exception:  # noqa: BLE001
            return False

    def wait_ports() -> bool:
        ports = [int(value) for value in (args.ports or "").split(",") if value.strip()]
        if not ports:
            return True
        from jiuwenswarm.common.utils import wait_for_tcp_port

        return all(
            wait_for_tcp_port("127.0.0.1", port, timeout=args.port_timeout, target_state="disconnected")
            for port in ports
        )

    def launch_installer(path_value: str) -> None:
        if args.launcher != "auto":
            raise DirectUpdateError("LAUNCHER_UNSUPPORTED", "仅支持自动启动已验暂存安装器")
        subprocess.Popen([path_value], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    try:
        run_install_helper(
            attempt_id=args.attempt_id,
            state_dir=args.state_dir,
            api_base=args.api_base,
            installed_build_no=args.installed_build_no,
            verify_local_file=verify_local_file,
            launch_installer=launch_installer,
            wait_exit=wait_exit if args.parent_pid > 0 else None,
            wait_ports=wait_ports if args.ports else None,
            auth_token=auth_token,
        )
    except DirectUpdateError as exc:
        # 交接失败时若配置了重拉当前版本入口，尝试拉起旧版以便用户感知失败原因
        relaunch_exe = str(getattr(args, "relaunch_exe", "") or "").strip()
        if relaunch_exe and Path(relaunch_exe).is_file():
            try:
                subprocess.Popen([relaunch_exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                pass
        _emit_json_line({"ok": False, "code": exc.code})
        return 1
    return 0


def command_health(args: argparse.Namespace) -> int:
    """新进程启动后核实所有处于 handed_off / checking_health / uncertain 的更新尝试。"""
    log = AttemptLog(args.state_dir)
    identity = load_installed_identity(Path(args.install_dir)).to_dict()
    services_healthy = args.services_healthy == "true" if args.services_healthy in {"true", "false"} else None
    migration_complete = args.migration_complete == "true" if args.migration_complete in {"true", "false"} else None
    data_readable = args.data_readable == "true" if args.data_readable in {"true", "false"} else None
    evaluated: list[dict] = []
    for attempt in log.list_attempts():
        if attempt.get("stage") in {"handed_off", "checking_health", "uncertain"}:
            updated = observe_startup_health(
                state_dir=args.state_dir,
                attempt_id=str(attempt["attempt_id"]),
                installed_identity=identity,
                services_healthy=services_healthy,
                migration_complete=migration_complete,
                data_readable=data_readable,
            )
            evaluated.append({
                "attempt_id": updated.get("attempt_id"),
                "stage": updated.get("stage"),
                "failure_category": updated.get("failure_category", ""),
                "health_blockers": updated.get("health_blockers", []),
                "build_no": updated.get("build_no"),
                "from_build_no": updated.get("from_build_no"),
                "target_key": updated.get("target_key"),
            })
    _emit_json_line({"ok": True, "evaluated": evaluated})
    return 0


def command_auth_token(args: argparse.Namespace) -> int:
    """安全读取并按需刷新当前本机 Genesis OIDC Access Token（仅输出给可信主进程，不落日志）。"""
    min_ttl = max(0, int(getattr(args, "min_ttl_seconds", 60)))
    try:
        from jiuwenswarm.genesis_auth.store import load_genesis_session

        session = load_genesis_session()
    except Exception:
        _emit_json_line({"ok": False, "reason": "AUTH_UNAVAILABLE"})
        return 0
    if session is None or not session.access_token:
        _emit_json_line({"ok": False, "reason": "NOT_LOGGED_IN"})
        return 0
    remaining = float(session.expires_at or 0.0) - time.time()
    if remaining < min_ttl and session.refresh_token:
        try:
            import asyncio
            from jiuwenswarm.genesis_auth.oidc import ensure_fresh_session

            refreshed = asyncio.run(ensure_fresh_session())
            if refreshed is not None and refreshed.access_token:
                session = refreshed
                remaining = float(session.expires_at or 0.0) - time.time()
        except Exception:
            _emit_json_line({"ok": False, "reason": "TOKEN_REFRESH_FAILED"})
            return 0
    if remaining < min_ttl:
        _emit_json_line({"ok": False, "reason": "TOKEN_EXPIRED"})
        return 0
    _emit_json_line({
        "ok": True,
        "access_token": session.access_token,
        "expires_in": int(max(0.0, remaining)),
        "tenant_id": session.user.tenant_id if session.user else "",
    })
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    from jiuwenswarm.genesis_env.bridge import apply_compat_env_to_process

    apply_compat_env_to_process()
    parser = argparse.ArgumentParser(prog="workpal-update-helper")
    sub = parser.add_subparsers(dest="command", required=True)

    download = sub.add_parser("download")
    download.add_argument("--state-dir", required=True)
    download.add_argument("--attempt-id", required=True)
    download.add_argument("--api-base", required=True)
    download.add_argument("--auth-stdin", action="store_true")
    download.set_defaults(handler=command_download)

    handoff = sub.add_parser("handoff")
    handoff.add_argument("--state-dir", required=True)
    handoff.add_argument("--attempt-id", required=True)
    handoff.add_argument("--api-base", required=True)
    handoff.add_argument("--installed-build-no", required=True, type=int)
    handoff.add_argument("--parent-pid", type=int, default=0)
    handoff.add_argument("--ports", default="")
    handoff.add_argument("--exit-timeout", type=float, default=60.0)
    handoff.add_argument("--port-timeout", type=float, default=15.0)
    handoff.add_argument("--launcher", default="auto")
    handoff.add_argument("--auth-stdin", action="store_true")
    handoff.add_argument("--relaunch-exe", default="")
    handoff.set_defaults(handler=command_handoff)

    health = sub.add_parser("health")
    health.add_argument("--state-dir", required=True)
    health.add_argument("--install-dir", required=True)
    health.add_argument("--services-healthy", default="true")
    health.add_argument("--migration-complete", default="true")
    health.add_argument("--data-readable", default="true")
    health.set_defaults(handler=command_health)

    auth_token = sub.add_parser("auth-token")
    auth_token.add_argument("--min-ttl-seconds", type=int, default=60)
    auth_token.set_defaults(handler=command_auth_token)

    args = parser.parse_args(argv)
    try:
        return int(args.handler(args))
    except DirectUpdateError as exc:
        _emit_json_line({"ok": False, "code": exc.code})
        return 1
    except Exception:  # noqa: BLE001 - CLI 不输出令牌或路径细节
        _emit_json_line({"ok": False, "code": "UPDATE_HELPER_FAILED"})
        return 1


if __name__ == "__main__":
    sys.exit(main())
