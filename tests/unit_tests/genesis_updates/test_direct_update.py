"""P0-4 自有直发：可恢复下载、暂存防替换、单写者锁、助手交接与重启健康状态。"""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from jiuwenswarm.genesis_updates.direct_update import (
    AttemptLog,
    DirectUpdateError,
    DownloadResponse,
    download_with_resume,
    observe_startup_health,
    request_download_ticket,
    request_install_check,
    run_install_helper,
    update_lock,
)


def _payload() -> bytes:
    return bytes(range(256)) * 16


def _ticket(payload: bytes, *, etag: str | None = None) -> dict:
    sha = hashlib.sha256(payload).hexdigest()
    return {
        "download_ref": "ticket-ref-private",
        "artifact_id": "artifact-232",
        "mode": "direct",
        "bytes": len(payload),
        "sha256": sha,
        "etag": etag or f'"sha256-{sha}"',
        "filename": "workpal-setup-232.exe",
        "expires_at": "2026-12-17T10:05:00Z",
    }


def _serve_slice(payload: bytes, start: int, end: int | None = None) -> bytes:
    return payload[start:end]


def test_resumable_download_uses_range_if_range_and_verifies_integrity(tmp_path: Path) -> None:
    payload = _payload()
    ticket = _ticket(payload)
    calls: list[tuple[str, dict[str, str]]] = []
    half = len(payload) // 2

    def transport(url, headers):
        calls.append((url, dict(headers)))
        range_header = headers.get("Range")
        if range_header:
            assert headers.get("If-Range") == ticket["etag"]
            start = int(range_header.removeprefix("bytes=").split("-")[0])
            chunk = payload[start:]
            return DownloadResponse(
                status=206,
                headers={
                    "etag": ticket["etag"],
                    "content-range": f"bytes {start}-{len(payload) - 1}/{len(payload)}",
                    "content-length": str(len(chunk)),
                },
                body=[chunk],
            )
        # 首次连接只读到一半后断开，模拟网络中断
        return DownloadResponse(
            status=200,
            headers={"etag": ticket["etag"], "content-length": str(len(payload))},
            body=[payload[:half]],
        )

    log = AttemptLog(tmp_path / "state")
    log.create("attempt-1", target_key="wp-personal-win-x64-user-exe", build_no=232, native_version="0.2.10.232")
    result = download_with_resume(
        ticket=ticket,
        download_url="https://platform.example.test/api/v1/client-updates/download-files",
        attempt_id="attempt-1",
        staging_root=tmp_path / "staging",
        log=log,
        transport=transport,
    )
    assert result["sha256"] == ticket["sha256"]
    assert Path(result["file_path"]).read_bytes() == payload
    assert len(calls) == 2
    assert calls[0][1]["X-Workpal-Download-Ref"] == "ticket-ref-private"
    assert "Range" not in calls[0][1]
    assert calls[1][1]["Range"] == f"bytes={half}-"
    assert calls[1][1]["If-Range"] == ticket["etag"]
    assert log.read("attempt-1")["stage"] == "verified"
    assert not list((tmp_path / "staging").rglob("*.part"))


def test_download_200_reset_object_change_digest_and_space_fail_closed(tmp_path: Path) -> None:
    payload = _payload()
    ticket = _ticket(payload)
    # 遗留旧分片，服务端返回 200 时必须从头重置旧分片
    staging = tmp_path / "staging" / "attempt-reset"
    staging.mkdir(parents=True)
    part = staging / "workpal-setup-232.exe.part"
    part.write_bytes(b"stale-part" * 10)
    (staging / "workpal-setup-232.exe.part.meta.json").write_text(
        json.dumps({"etag": ticket["etag"], "total": len(payload)}), encoding="utf-8",
    )
    def full_transport(_url, _headers):
        return DownloadResponse(status=200, headers={"etag": ticket["etag"]}, body=[payload])
    result = download_with_resume(
        ticket=ticket, download_url="https://platform.example.test/download-files",
        attempt_id="attempt-reset", staging_root=tmp_path / "staging", transport=full_transport,
    )
    assert Path(result["file_path"]).read_bytes() == payload

    # ETag 变化：旧分片丢弃并拒绝继续拼接
    staging2 = tmp_path / "staging" / "attempt-changed"
    staging2.mkdir(parents=True)
    (staging2 / "workpal-setup-232.exe.part").write_bytes(b"old-slice")
    with pytest.raises(DirectUpdateError) as changed:
        download_with_resume(
            ticket=ticket, download_url="https://platform.example.test/download-files",
            attempt_id="attempt-changed", staging_root=tmp_path / "staging",
            transport=lambda _u, _h: DownloadResponse(status=206, headers={"etag": '"changed"', "content-range": f"bytes 9-{len(payload)-1}/{len(payload)}"}, body=[payload[9:]]),
        )
    assert changed.value.code == "OBJECT_CHANGED"
    assert not list(staging2.glob("*.part"))

    with pytest.raises(DirectUpdateError) as space:
        download_with_resume(
            ticket=ticket, download_url="https://platform.example.test/download-files",
            attempt_id="attempt-space", staging_root=tmp_path / "staging",
            transport=lambda _u, _h: DownloadResponse(status=200, headers={"etag": ticket["etag"]}, body=[payload]),
            disk_free_bytes=lambda _p: 1,
        )
    assert space.value.code == "INSUFFICIENT_SPACE"

    bad_ticket = {**ticket, "sha256": "0" * 64}
    with pytest.raises(DirectUpdateError) as bad_digest:
        download_with_resume(
            ticket=bad_ticket, download_url="https://platform.example.test/download-files",
            attempt_id="attempt-bad-digest", staging_root=tmp_path / "staging",
            transport=full_transport,
        )
    assert bad_digest.value.code == "TARGET_INTEGRITY_MISMATCH"

    with pytest.raises(DirectUpdateError) as unsatisfiable:
        download_with_resume(
            ticket=ticket, download_url="https://platform.example.test/download-files",
            attempt_id="attempt-416", staging_root=tmp_path / "staging",
            transport=lambda _u, _h: DownloadResponse(status=416, headers={}, body=[]),
        )
    assert unsatisfiable.value.code == "RANGE_NOT_SATISFIABLE"


def test_single_writer_lock_blocks_second_window(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    entered = threading.Event()
    release = threading.Event()
    errors: list[str] = []

    def holder():
        with update_lock(state_dir):
            entered.set()
            release.wait(timeout=5)

    thread = threading.Thread(target=holder)
    thread.start()
    assert entered.wait(timeout=5)
    try:
        with pytest.raises(DirectUpdateError) as locked:
            with update_lock(state_dir):
                pass
        errors.append(locked.value.code)
    finally:
        release.set()
        thread.join(timeout=5)
    assert errors == ["UPDATE_IN_PROGRESS"]
    with update_lock(state_dir):
        pass


def test_ticket_and_install_check_requests_use_expected_contract(tmp_path: Path) -> None:
    posted = []
    def post(url, payload):
        posted.append((url, dict(payload)))
        if url.endswith("/download-tickets"):
            return 200, _ticket(_payload())
        if url.endswith("/install-checks"):
            return 200, {
                "permit_ref": "permit-1", "decision_ref": payload["decision_ref"],
                "attempt_id": payload["attempt_id"], "target_key": "wp-personal-win-x64-user-exe",
                "artifact_id": "artifact-232", "build_no": 232, "native_version": "0.2.10.232",
                "sha256": payload["sha256"], "expires_at": "2026-12-17T10:05:00Z",
            }
        return 404, {}
    ticket = request_download_ticket(
        "https://platform.example.test", decision_ref="decision-1",
        artifact_id="artifact-232", attempt_id="attempt-1", post=post,
    )
    assert ticket["mode"] == "direct"
    permit = request_install_check(
        "https://platform.example.test", decision_ref="decision-1", attempt_id="attempt-1",
        sha256=hashlib.sha256(_payload()).hexdigest(), installed_build_no=231, post=post,
    )
    assert permit["permit_ref"] == "permit-1"
    assert posted[0][1]["decision_ref"] == "decision-1"
    assert posted[1][1]["installed_build_no"] == 231
    with pytest.raises(DirectUpdateError) as rejected:
        request_install_check(
            "https://platform.example.test", decision_ref="decision-1", attempt_id="attempt-1",
            sha256="0" * 64, installed_build_no=231,
            post=lambda _u, _p: (409, {"detail": {"code": "RECHECK_REQUIRED"}}),
        )
    assert rejected.value.code == "RECHECK_REQUIRED"


def test_helper_waits_rechecks_file_and_permit_then_marks_handed_off(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    log = AttemptLog(state_dir)
    payload = _payload()
    artifact = tmp_path / "staging" / "setup.exe"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(payload)
    sha = hashlib.sha256(payload).hexdigest()
    log.create(
        "attempt-1", stage="verified", target_key="wp-personal-win-x64-user-exe",
        build_no=232, native_version="0.2.10.232", sha256=sha, decision_ref="decision-1",
        file_path=str(artifact), from_build_no=231,
    )
    events = []
    verifications = []

    def verify_file(path, attempt):
        verifications.append(path)
        return {"ok": True} if Path(path).read_bytes() == payload else {"ok": False, "code": "TARGET_REPLACED"}

    def post(url, body):
        events.append("install-check")
        assert url.endswith("/install-checks")
        assert body["decision_ref"].startswith("decision-")
        assert body["sha256"] == sha
        assert body["installed_build_no"] == 231
        return 200, {
            "permit_ref": "permit-1", "decision_ref": body["decision_ref"],
            "attempt_id": body["attempt_id"], "target_key": "wp-personal-win-x64-user-exe",
            "artifact_id": "artifact-232", "build_no": 232, "native_version": "0.2.10.232",
            "sha256": sha, "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=3)).isoformat().replace("+00:00", "Z"),
        }

    result = run_install_helper(
        attempt_id="attempt-1", state_dir=state_dir, api_base="https://platform.example.test",
        installed_build_no=231, verify_local_file=verify_file,
        wait_exit=lambda: (events.append("wait-exit") or True),
        wait_ports=lambda: (events.append("wait-ports") or True),
        launch_installer=lambda path: events.append(f"launch:{Path(path).name}"),
        post=post,
    )
    assert result["stage"] == "handed_off"
    assert result["permit_ref"] == "permit-1"
    assert events == ["wait-exit", "wait-ports", "install-check", "launch:setup.exe"]
    assert len(verifications) == 2

    # 等待退出失败、许可过期、启动前文件被替换均停止交接并保持可恢复状态
    log.create("attempt-exit", stage="verified", target_key="wp-personal-win-x64-user-exe",
               build_no=232, native_version="0.2.10.232", sha256=sha, decision_ref="decision-2",
               file_path=str(artifact), from_build_no=231)
    with pytest.raises(DirectUpdateError) as exit_timeout:
        run_install_helper(
            attempt_id="attempt-exit", state_dir=state_dir, api_base="https://platform.example.test",
            installed_build_no=231, verify_local_file=verify_file, launch_installer=lambda _p: None,
            wait_exit=lambda: False,
        )
    assert exit_timeout.value.code == "EXIT_NOT_CONFIRMED"
    assert log.read("attempt-exit")["stage"] == "failed"

    log.create("attempt-expired", stage="verified", target_key="wp-personal-win-x64-user-exe",
               build_no=232, native_version="0.2.10.232", sha256=sha, decision_ref="decision-3",
               file_path=str(artifact), from_build_no=231)
    expired_post = lambda _u, body: (200, {
        "permit_ref": "permit-expired", "decision_ref": body["decision_ref"],
        "attempt_id": body["attempt_id"], "target_key": "wp-personal-win-x64-user-exe",
        "artifact_id": "artifact-232", "build_no": 232, "native_version": "0.2.10.232",
        "sha256": sha, "expires_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat().replace("+00:00", "Z"),
    })
    with pytest.raises(DirectUpdateError) as expired:
        run_install_helper(
            attempt_id="attempt-expired", state_dir=state_dir, api_base="https://platform.example.test",
            installed_build_no=231, verify_local_file=verify_file, launch_installer=lambda _p: None,
            post=expired_post,
        )
    assert expired.value.code == "PERMIT_EXPIRED"
    assert log.read("attempt-expired")["stage"] == "failed"

    log.create("attempt-replaced", stage="verified", target_key="wp-personal-win-x64-user-exe",
               build_no=232, native_version="0.2.10.232", sha256=sha, decision_ref="decision-4",
               file_path=str(artifact), from_build_no=231)
    calls = {"count": 0, "launched": False}
    def second_verify_fails(_path, _attempt):
        calls["count"] += 1
        return {"ok": True} if calls["count"] == 1 else {"ok": False, "code": "TARGET_REPLACED"}
    with pytest.raises(DirectUpdateError) as replaced:
        run_install_helper(
            attempt_id="attempt-replaced", state_dir=state_dir, api_base="https://platform.example.test",
            installed_build_no=231, verify_local_file=second_verify_fails,
            launch_installer=lambda _p: calls.__setitem__("launched", True), post=post,
        )
    assert replaced.value.code == "TARGET_REPLACED"
    assert calls["launched"] is False
    assert log.read("attempt-replaced")["stage"] == "failed"


def test_startup_health_stays_uncertain_until_all_evidence_arrives(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    log = AttemptLog(state_dir)
    log.create(
        "attempt-1", stage="handed_off", target_key="wp-personal-win-x64-user-exe",
        build_no=232, native_version="0.2.10.232", sha256="a" * 64,
    )
    wrong_identity = {
        "status": "verified", "target_key": "wp-personal-win-x64-user-exe",
        "build_no": 231, "native_version": "0.2.10.231",
    }
    uncertain = observe_startup_health(
        state_dir=state_dir, attempt_id="attempt-1", installed_identity=wrong_identity,
        services_healthy=True, migration_complete=True, data_readable=True,
    )
    assert uncertain["stage"] == "uncertain"
    assert "BUILD_MISMATCH" in uncertain["health_blockers"]
    assert "NATIVE_VERSION_MISMATCH" in uncertain["health_blockers"]

    still_uncertain = observe_startup_health(
        state_dir=state_dir, attempt_id="attempt-1", installed_identity=wrong_identity,
        services_healthy=None, migration_complete=True, data_readable=True,
    )
    assert still_uncertain["stage"] == "uncertain"
    assert "SERVICES_UNKNOWN" in still_uncertain["health_blockers"]

    healthy_identity = {
        "status": "verified", "target_key": "wp-personal-win-x64-user-exe",
        "build_no": 232, "native_version": "0.2.10.232",
    }
    healthy = observe_startup_health(
        state_dir=state_dir, attempt_id="attempt-1", installed_identity=healthy_identity,
        services_healthy=True, migration_complete=True, data_readable=True,
    )
    assert healthy["stage"] == "healthy"
    with pytest.raises(DirectUpdateError) as terminal:
        log.update("attempt-1", stage="uncertain")
    assert terminal.value.code == "ATTEMPT_TERMINAL"


def test_helper_cli_imports_and_download_command_runs_under_lock(tmp_path: Path, monkeypatch) -> None:
    from jiuwenswarm.genesis_updates import helper_cli

    state_dir = tmp_path / "state"
    log = AttemptLog(state_dir)
    payload = _payload()
    ticket = _ticket(payload)
    log.create(
        "attempt-cli-1",
        stage="downloading",
        target_key="wp-personal-win-x64-user-exe",
        artifact_id="artifact-232",
        build_no=232,
        native_version="0.2.10.232",
        decision_ref="decision-1",
        verification={"tuf": {"metadata_dir": str(tmp_path / "m")}, "windows": {"publisher": "WorkPal"}},
    )
    monkeypatch.setattr(helper_cli, "request_download_ticket", lambda *a, **kw: ticket)
    monkeypatch.setattr(
        helper_cli,
        "download_with_resume",
        lambda **kw: {
            "file_path": str(tmp_path / "staged.exe"),
            "sha256": ticket["sha256"],
            "bytes": ticket["bytes"],
            "etag": ticket["etag"],
        },
    )
    seen_target_paths: list[str] = []

    def fake_verify(attempt, file_path):
        seen_target_paths.append(attempt["verification"]["tuf"]["target_path"])
        return {"ok": True}

    monkeypatch.setattr(helper_cli, "_verify_local", fake_verify)
    rc = helper_cli.main([
        "download",
        "--state-dir", str(state_dir),
        "--attempt-id", "attempt-cli-1",
        "--api-base", "https://platform.example.test",
    ])
    assert rc == 0
    assert seen_target_paths == [f"workpal/wp-personal-win-x64-user-exe/{ticket['filename']}"]
    final_state = log.read("attempt-cli-1")
    assert final_state["stage"] == "verified"
    assert final_state["sha256"] == ticket["sha256"]
