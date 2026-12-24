"""P0-4 自有直发本地 CLI：仅接收尝试 ID/配置，不接受渲染层票据、路径或命令。"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Callable, Sequence

from jiuwenswarm.genesis_updates.direct_update import (
    AttemptLog,
    DirectUpdateError,
    download_with_resume,
    request_download_ticket,
    run_install_helper,
    update_lock,
)
from jiuwenswarm.genesis_updates.verification import (
    VerificationError,
    verify_staged_artifact,
)


def _verify_local(attempt: dict, file_path: str) -> dict:
    try:
        return verify_staged_artifact(file_path, attempt)
    except VerificationError as exc:
        return {"ok": False, "code": exc.code}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def command_download(args: argparse.Namespace) -> int:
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
        )
        verification = attempt.get("verification")
        if not isinstance(verification, dict) or not isinstance(verification.get("tuf"), dict):
            log.update(args.attempt_id, stage="failed", failure_category="VERIFICATION_CONFIG_MISSING")
            raise DirectUpdateError("VERIFICATION_CONFIG_MISSING", "缺少受信 TUF 校验配置")
        tuf_config = dict(verification["tuf"])
        if not tuf_config.get("target_path"):
            tuf_config["target_path"] = f"workpal/{attempt.get('target_key', '')}/{ticket['filename']}"
            verification = {**verification, "tuf": tuf_config}
            attempt = {**attempt, "verification": verification}
        result = download_with_resume(
            ticket=ticket,
            download_url=f"{api_base.rstrip('/')}/api/v1/client-updates/download-files",
            attempt_id=args.attempt_id,
            staging_root=Path(args.state_dir) / "staging",
            log=log,
        )
        log.update(args.attempt_id, verification=verification)
        verified = _verify_local(attempt, result["file_path"])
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
    log = AttemptLog(args.state_dir)
    attempt = log.read(args.attempt_id)
    file_path = str(attempt.get("file_path") or "")
    expected_sha = str(attempt.get("sha256") or "")

    def verify_local_file(path_value: str, state: dict) -> dict:
        return _verify_local(state, path_value)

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
        )
    except DirectUpdateError as exc:
        print(json.dumps({"ok": False, "code": exc.code}, ensure_ascii=False))
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="workpal-update-helper")
    sub = parser.add_subparsers(dest="command", required=True)

    download = sub.add_parser("download")
    download.add_argument("--state-dir", required=True)
    download.add_argument("--attempt-id", required=True)
    download.add_argument("--api-base", required=True)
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
    handoff.set_defaults(handler=command_handoff)

    args = parser.parse_args(argv)
    try:
        return int(args.handler(args))
    except DirectUpdateError as exc:
        print(json.dumps({"ok": False, "code": exc.code}, ensure_ascii=False))
        return 1
    except Exception:  # noqa: BLE001 - CLI 不输出令牌或路径细节
        print(json.dumps({"ok": False, "code": "UPDATE_HELPER_FAILED"}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
