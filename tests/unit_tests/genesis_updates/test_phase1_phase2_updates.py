"""阶段 1 + 阶段 2 WorkPal 端更新单元测试：SignedReleaseManifest 防回滚、进度与 409 续票、启动自检。"""
from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from jiuwenswarm.genesis_updates.direct_update import (
    AttemptLog,
    DownloadResponse,
    download_with_resume,
)
from jiuwenswarm.genesis_updates.helper_cli import main as helper_main
from jiuwenswarm.genesis_updates.release import prepare_release
from jiuwenswarm.genesis_updates.signing import build_trust_material, canonical_json_bytes, make_trust_key
from jiuwenswarm.genesis_updates.verification import (
    VerificationError,
    verify_signed_release_manifest,
)


def _signed_envelope(private_key: Ed25519PrivateKey, key_id: str, manifest: dict) -> dict:
    raw_bytes = canonical_json_bytes(manifest)
    return {
        "schema_version": 1,
        "manifest_raw": raw_bytes.decode("utf-8"),
        "signature": {
            "schema_version": 1,
            "algorithm": "ed25519",
            "key_id": key_id,
            "signer": "WorkPal Test",
            "payload_sha256": hashlib.sha256(raw_bytes).hexdigest(),
            "signature": base64.b64encode(private_key.sign(raw_bytes)).decode("ascii"),
        },
    }


def test_verify_signed_release_manifest_enforces_rollback_and_expiry(tmp_path: Path) -> None:
    private_key = Ed25519PrivateKey.generate()
    trust_path = tmp_path / "trust.json"
    trust = build_trust_material([make_trust_key(private_key, key_id="k1", signer="WorkPal Test")], trust_domain="workpal-prod")
    trust_path.write_bytes(canonical_json_bytes(trust))

    artifact = tmp_path / "workpal.exe"
    artifact.write_bytes(b"hello-workpal-binary")
    sha = hashlib.sha256(artifact.read_bytes()).hexdigest()
    seq_state = tmp_path / "manifest-seq.json"
    now = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)

    def make_manifest(seq: int, expires: datetime) -> dict:
        return {
            "schema_version": 1,
            "product": "workpal",
            "trust_domain": "workpal-prod",
            "channel_key": "stable",
            "manifest_seq": seq,
            "issued_at": now.isoformat().replace("+00:00", "Z"),
            "expires_at": expires.isoformat().replace("+00:00", "Z"),
            "targets": [{
                "target_key": "wp-personal-win-x64-user-exe",
                "app_id": "workpal.personal",
                "build_no": 232,
                "native_version": "0.2.12.232",
                "sha256": sha,
                "bytes": artifact.stat().st_size,
            }],
        }

    cfg = {
        "manifest_url": "https://platform.example.com/api/v1/client-updates/manifests/workpal-prod",
        "trust_path": str(trust_path),
        "seq_state_path": str(seq_state),
        "expected": {
            "trust_domain": "workpal-prod",
            "target_key": "wp-personal-win-x64-user-exe",
            "app_id": "workpal.personal",
            "installed_build_no": 231,
            "build_no": 232,
            "native_version": "0.2.12.232",
        },
    }

    # seq=5 校验通过并持久化
    res = verify_signed_release_manifest(
        artifact, cfg, expected_sha=sha,
        manifest_fetcher=lambda _u, _t: _signed_envelope(private_key, "k1", make_manifest(5, now + timedelta(days=14))),
        now_fn=lambda: now,
    )
    assert res["manifest_seq"] == 5

    # 重放旧 seq=4 必须报 MANIFEST_ROLLBACK
    with pytest.raises(VerificationError) as rollback_err:
        verify_signed_release_manifest(
            artifact, cfg, expected_sha=sha,
            manifest_fetcher=lambda _u, _t: _signed_envelope(private_key, "k1", make_manifest(4, now + timedelta(days=14))),
            now_fn=lambda: now,
        )
    assert rollback_err.value.code == "MANIFEST_ROLLBACK"

    # 过期清单必须报 MANIFEST_EXPIRED
    with pytest.raises(VerificationError) as expired_err:
        verify_signed_release_manifest(
            artifact, cfg, expected_sha=sha,
            manifest_fetcher=lambda _u, _t: _signed_envelope(private_key, "k1", make_manifest(6, now - timedelta(hours=1))),
            now_fn=lambda: now,
        )
    assert expired_err.value.code == "MANIFEST_EXPIRED"


def test_download_with_resume_reports_progress_and_refreshes_expired_ticket(tmp_path: Path) -> None:
    payload = b"ABCD" * 2048
    sha = hashlib.sha256(payload).hexdigest()
    etag = f'"sha256-{sha}"'
    ticket = {
        "download_ref": "ticket-1",
        "bytes": len(payload),
        "sha256": sha,
        "etag": etag,
        "filename": "workpal-setup.exe",
    }
    calls: list[dict[str, str]] = []
    progress_events: list[tuple[int, int]] = []

    def transport(_url: str, headers: dict[str, str]) -> DownloadResponse:
        calls.append(dict(headers))
        if headers.get("X-Workpal-Download-Ref") == "ticket-1":
            return DownloadResponse(status=409, headers={}, body=[])
        return DownloadResponse(
            status=200,
            headers={"ETag": etag},
            body=[payload[:4096], payload[4096:]],
        )

    result = download_with_resume(
        ticket=ticket,
        download_url="https://platform.example.com/api/v1/client-updates/download-files",
        attempt_id="att-1",
        staging_root=tmp_path / "staging",
        trusted_api_base="https://platform.example.com",
        auth_token="ent-token-xyz",
        refresh_ticket=lambda: {**ticket, "download_ref": "ticket-2"},
        on_progress=lambda downloaded, total, _speed: progress_events.append((downloaded, total)),
        transport=transport,
    )
    assert result["sha256"] == sha
    assert calls[0]["Authorization"] == "Bearer ent-token-xyz"
    assert calls[1]["X-Workpal-Download-Ref"] == "ticket-2"
    assert progress_events[-1] == (len(payload), len(payload))


def test_helper_cli_health_converges_handed_off_attempt(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    private_key = Ed25519PrivateKey.generate()
    install_dir = tmp_path / "install"
    prepare_release(
        install_dir,
        {
            "edition": "enterprise",
            "target_key": "wp-enterprise-win-x64-user-exe",
            "build_no": 232,
            "display_version": "0.2.12",
            "app_id": "workpal.enterprise",
        },
        private_key=private_key,
        key_id="k1",
        signer="WorkPal Test",
        trust_domain="workpal-prod",
        allow_test_keys=True,
    )
    state_dir = tmp_path / "direct"
    log = AttemptLog(state_dir)
    log.create(
        "att-health-1",
        stage="handed_off",
        target_key="wp-enterprise-win-x64-user-exe",
        build_no=232,
        from_build_no=231,
        native_version="0.2.12.232",
    )
    rc = helper_main([
        "health",
        "--state-dir", str(state_dir),
        "--install-dir", str(install_dir),
        "--services-healthy", "true",
        "--migration-complete", "true",
        "--data-readable", "true",
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out.strip())
    assert out["ok"] is True
    assert out["evaluated"][0]["stage"] == "healthy"
    assert log.read("att-health-1")["stage"] == "healthy"
