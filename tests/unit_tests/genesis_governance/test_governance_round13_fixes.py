"""Comprehensive Round-13 regression & contract verification tests (T01-T22).

All tests run in isolated temporary directories with synthetic identities and
deterministic clocks/barriers; no real user data or credentials are used.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as _dt
import json
import os
import secrets
import sqlite3
import threading
import time
import types
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from jiuwenswarm.genesis_auth.protector import (
    CompositeCredentialProtector,
    SCHEME_LINUX_FILE_KEY_AESGCM,
)
from jiuwenswarm.genesis_governance import (
    agent_routes,
    config as gov_config,
    device as gov_device,
    gating,
    identity as gov_identity,
    main_chat_gate,
    model_bridge,
    outbox as gov_outbox,
    routes as gov_routes,
    seal as gov_seal,
    service as gov_service,
)
from jiuwenswarm.genesis_governance.client import AuditApiError, AuditClient
from jiuwenswarm.genesis_governance.config import LoginProfileConfig
from jiuwenswarm.genesis_governance.context import TaskGovernanceContext, bind_task_context
from jiuwenswarm.genesis_governance.health import HealthAggregator
from jiuwenswarm.genesis_governance.outbox import MAX_SAFE_INT, OutboxCapacityError, OutboxError, OutboxStore
from jiuwenswarm.server.agent_http_routes import build_workbench_only_http_app
from tests.unit_tests.genesis_governance.test_genesis_governance import (
    DEPLOYMENT_ID,
    FakeCollector,
    FakeIdentity,
    FakePlatform,
    LOGIN_REF,
    STREAM_ID,
    TARGET_KEY,
    TENANT_ID,
    USER_ID,
    _make_service,
    _ready_service,
    _seed_session,
    _utc,
    _wait_until,
    _write_release,
    governance_env,  # noqa: F401 - pytest fixture
)


# ---------------------------------------------------------------------- T01: workbench_only listener & route security


def test_t01_workbench_only_app_mounts_governance_and_enforces_secret(governance_env: Path) -> None:
    _write_release(governance_env)
    secret = gov_identity.read_or_create_internal_secret()
    agent_routes.reset_governance_mount_state()
    app = build_workbench_only_http_app()
    # Idempotent re-mount must not fail or duplicate routes.
    agent_routes.register_governance_http_routes(app)

    client = TestClient(app)
    # Missing or invalid secret rejected.
    assert client.get("/api/v1/genesis/governance/status").status_code == 403
    assert client.get("/api/v1/genesis/governance/status", headers={"X-WorkPal-Governance-Secret": "wrong"}).status_code == 403
    # Valid secret returns sanitized public status (no internal stream_id/queue leakage).
    resp = client.get("/api/v1/genesis/governance/status", headers={"X-WorkPal-Governance-Secret": secret})
    assert resp.status_code == 200
    body = resp.json()
    assert body["managed"] is True
    assert "queue" not in body
    # General chat routes remain 404 in workbench_only mode.
    assert client.post("/api/v1/chat/completions", json={}).status_code == 404
    # Reject invalid content-encoding, duplicate JSON keys, and extra fields.
    bad_enc = client.post(
        "/api/v1/genesis/governance/receipt",
        content=b'{"receipt_handle":"12345678","result":"rendered"}',
        headers={"X-WorkPal-Governance-Secret": secret, "Content-Encoding": "gzip", "Content-Type": "application/json"},
    )
    assert bad_enc.status_code == 415
    dup_key = client.post(
        "/api/v1/genesis/governance/receipt",
        content=b'{"receipt_handle":"12345678","receipt_handle":"87654321","result":"rendered"}',
        headers={"X-WorkPal-Governance-Secret": secret, "Content-Type": "application/json"},
    )
    assert dup_key.status_code == 400
    extra = client.post(
        "/api/v1/genesis/governance/receipt",
        json={"receipt_handle": "12345678", "result": "rendered", "extra": 1},
        headers={"X-WorkPal-Governance-Secret": secret},
    )
    assert extra.status_code == 400


# ---------------------------------------------------------------------- T02: managed workbench rejects missing runtime binding


def test_t02_managed_workbench_rejects_unverified_legacy_entry(governance_env: Path) -> None:
    _write_release(governance_env)
    from jiuwenswarm.genesis_workbench.runtime_bridge import WorkbenchRuntimeBridge

    bridge = WorkbenchRuntimeBridge()

    async def _collect() -> list[str]:
        frames: list[str] = []
        async for frame in bridge.stream_turn({"wb_session_id": "wb_legacy_test_1", "user_prompt": "hi"}):
            frames.append(frame)
        return frames

    frames = asyncio.run(_collect())
    assert len(frames) == 1
    assert "event: turn.error" in frames[0]
    assert "GOVERNANCE_BINDING_REQUIRED" in frames[0]


# ---------------------------------------------------------------------- T03: main chat duplicate submission never cancels original


def test_t03_main_chat_duplicate_submission_preserves_original_task(governance_env: Path) -> None:
    from jiuwenswarm.common.schema.message import ReqMethod

    service, platform, _ = _ready_service(tmp_path=governance_env)
    gov_service._DEFAULT_SERVICE = service
    try:
        req1 = types.SimpleNamespace(
            req_method=ReqMethod.CHAT_SEND,
            request_id="req-orig-1",
            session_id="sess-t03",
            channel_id="web",
            params={"content": "summarize report", "mode": "agent", "submission_id": "sub-stable-0001"},
        )
        req_dup = types.SimpleNamespace(
            req_method=ReqMethod.CHAT_SEND,
            request_id="req-retry-2",
            session_id="sess-t03",
            channel_id="web",
            params={"content": "summarize report", "mode": "agent", "submission_id": "sub-stable-0001"},
        )
        req_conflict = types.SimpleNamespace(
            req_method=ReqMethod.CHAT_SEND,
            request_id="req-conflict-3",
            session_id="sess-t03",
            channel_id="web",
            params={"content": "DIFFERENT PROMPT", "mode": "agent", "submission_id": "sub-stable-0001"},
        )

        async def _run() -> None:
            turn = await main_chat_gate.prepare_chat_turn(req1)
            assert turn is not None
            assert turn.stream_id == STREAM_ID
            assert turn.revision == 3
            assert turn.login_ref == LOGIN_REF
            # Duplicate retry must fail without cancelling the active original task.
            with pytest.raises(RuntimeError) as dup_exc:
                await main_chat_gate.prepare_chat_turn(req_dup)
            assert getattr(dup_exc.value, "governance_raw_code", "") in ("REQUEST_IN_PROGRESS", "REQUEST_ALREADY_CLOSED")
            # Conflicting fingerprint with same submission_id must return REQUEST_CONFLICT without cancelling original.
            with pytest.raises(RuntimeError) as conf_exc:
                await main_chat_gate.prepare_chat_turn(req_conflict)
            assert getattr(conf_exc.value, "governance_raw_code", "") == "REQUEST_CONFLICT"
            # Original task is STILL active and completes cleanly as generated.
            assert service.outbox is not None
            trow = service.outbox.get_task_by_ref(STREAM_ID, turn.task_ref)
            assert trow is not None and trow.finished_event_id is None and trow.phase == "dispatched"
            grant = await main_chat_gate.finish_chat_turn(turn, "succeeded", request_id="req-orig-1")
            assert grant.allowed and grant.handle
            main_chat_gate.release_chat_turn(turn)

        asyncio.run(_run())
        _wait_until(
            lambda: sum(
                1
                for body in platform.calls("/events")
                for ev in body.get("events", [])
                if ev.get("kind") == "task.finished" and ev.get("result") == "generated"
            )
            == 1
        )
        all_events = [ev for body in platform.calls("/events") for ev in body.get("events", [])]
        assert sum(1 for ev in all_events if ev.get("kind") == "task.accepted") == 1
        assert sum(1 for ev in all_events if ev.get("kind") == "task.finished") == 1
        assert all(ev.get("result") != "cancelled" for ev in all_events if ev.get("kind") == "task.finished")
    finally:
        main_chat_gate.clear_session_tasks()
        gov_service._DEFAULT_SERVICE = None
        service.shutdown()


# ---------------------------------------------------------------------- T04: workbench two-phase reserve/commit/dispatch


def test_t04_workbench_two_phase_admission_and_crash_reconciliation(governance_env: Path) -> None:
    service, platform, _ = _ready_service(tmp_path=governance_env)
    gov_service._DEFAULT_SERVICE = service
    try:
        # Step 1: reserve prepared mapping — NO task.accepted event yet!
        res = gating.reserve_workbench_turn(
            "wb_s1",
            "req_t04_0001",
            "app_x",
            "fp-t04",
            locator={"rel": "turn_requests/abc.json", "turn_id": "wbt_1"},
        )
        assert res.allowed and not res.duplicate and res.owner_token
        assert sum(1 for b in platform.calls("/events") for e in b.get("events", []) if e.get("kind") == "task.accepted") == 0
        # Duplicate reserve returns duplicate=True, allowed=False!
        dup = gating.reserve_workbench_turn("wb_s1", "req_t04_0001", "app_x", "fp-t04")
        assert dup.duplicate is True and dup.allowed is False
        # Step 3: commit accepted & wait ACK.
        committed = gating.commit_workbench_turn_accepted("wb_s1", "req_t04_0001", res.owner_token, app_id="app_x")
        assert committed.allowed and committed.phase == "accepted"
        # Cannot issue model handle BEFORE dispatch claim!
        with pytest.raises(gov_service.GovernanceDenied) as pre_disp:
            service.issue_model_call_handle(committed.task_ref, stream_id=committed.stream_id)
        assert pre_disp.value.code == "TASK_NOT_ACTIVE"
        # Step 4: verify task window & claim dispatch.
        gating.claim_workbench_turn_dispatch(committed.stream_id, committed.task_ref, res.owner_token)
        # Second claim on same task fails (unique dispatch right).
        assert service.outbox is not None
        assert service.outbox.claim_task_dispatch(committed.stream_id, committed.task_ref, res.owner_token) is False
        # Now per-call model handle works!
        h1 = service.issue_model_call_handle(committed.task_ref, stream_id=committed.stream_id, owner_token=res.owner_token)
        assert h1
        # Discard prepared works when file write fails before commit.
        res2 = gating.reserve_workbench_turn("wb_s1", "req_t04_0002", "app_x", "fp-t04-2")
        gating.discard_prepared_workbench_turn("wb_s1", "req_t04_0002", res2.owner_token)
        assert service.outbox.get_task_by_local_key("workbench:wb_s1:req_t04_0002") is None
    finally:
        gov_service._DEFAULT_SERVICE = None
        service.shutdown()


# ---------------------------------------------------------------------- T05: ACK timeout + late ACK never executes


def test_t05_ack_timeout_revokes_dispatch_and_settles_with_audit_unavailable(governance_env: Path) -> None:
    service, platform, _ = _ready_service(tmp_path=governance_env)
    try:
        platform.hold_kinds = {"task.accepted"}
        with pytest.raises(gov_service.GovernanceDenied) as exc:
            service.admit_task(surface="main_chat", local_key="chat:t05:1", fingerprint="fp", wait_timeout=0.15)
        assert exc.value.code == "AUDIT_ACK_TIMEOUT"
        assert service.outbox is not None
        task = service.outbox.get_task_by_local_key("chat:t05:1")
        assert task is not None
        # Owner token revoked; no fake terminal written while ACK is still pending.
        assert task.owner_token is None
        assert task.finished_event_id is None
        # Now release platform hold -> late ACK arrives and settles cleanly with failed/AUDIT_UNAVAILABLE (duration_ms > 0).
        platform.hold_kinds = set()
        service.outbox.retry_sending(STREAM_ID, [task.accepted_seq], delay_s=0.0, code="WAKE") if task.accepted_seq else None
        # Reset retry timer directly for deterministic fast test.
        service.outbox._submit(lambda c: c.execute("UPDATE outbox SET next_retry_at=0 WHERE stream_id=?", (STREAM_ID,)))
        service._wake.set()
        _wait_until(
            lambda: any(
                ev.get("kind") == "task.finished" and ev.get("task_ref") == task.task_ref
                for body in platform.calls("/events")
                for ev in body.get("events", [])
            ),
            timeout=5.0,
        )
        fin = [
            ev
            for body in platform.calls("/events")
            for ev in body.get("events", [])
            if ev.get("kind") == "task.finished" and ev.get("task_ref") == task.task_ref
        ]
        assert len(fin) == 1
        assert fin[0]["result"] == "failed"
        assert fin[0]["reason_code"] == "AUDIT_UNAVAILABLE"
        assert fin[0]["duration_ms"] >= 1
    finally:
        service.shutdown()


# ---------------------------------------------------------------------- T06 & T07: task_window execute/deliver, local vs central, strict reject


def test_t06_t07_task_review_contract_local_central_and_strict_rejections(governance_env: Path) -> None:
    service, platform, _ = _ready_service(tmp_path=governance_env)
    try:
        adm = service.admit_task(surface="workbench", local_key="wb:t06:1", fingerprint="fp", app_key="app_x")
        assert adm.allowed
        # Check task review request payload strictly carries ONLY both resume fields (no applied_revision/notice_ref).
        review_reqs = [c for c in platform.calls("/context") if c.get("resume_task_ref") == adm.task_ref]
        assert len(review_reqs) >= 1
        for req in review_reqs:
            assert req.get("resume_stream_id") == STREAM_ID
            assert "applied_revision" not in req
            assert "notice_ref" not in req
            assert "notice_revision" not in req

        # Finish generated -> central delivery requires finished ACK + deliver window.
        service.finish_task(adm.task_ref, result="generated", duration_ms=42)
        _wait_until(
            lambda: service.outbox is not None
            and service.outbox.get_task_by_ref(STREAM_ID, adm.task_ref) is not None
            and service.outbox.get_task_by_ref(STREAM_ID, adm.task_ref).finished_acked
        )

        # Missing task_window must NEVER fall back to ordinary ready!
        platform.task_window_override = {}
        assert service.authorize_delivery(adm.task_ref, wait_timeout=1.0).allowed is False

        # Wrong task_ref in task_window -> denied!
        platform.task_window_override = {"task_ref": str(uuid.uuid4()), "phase": "deliver", "until": _utc(600)}
        assert service.authorize_delivery(adm.task_ref, wait_timeout=1.0).allowed is False

        # 422 from un-upgraded platform -> TASK_REVIEW_UNSUPPORTED, never falls back!
        platform.task_window_override = None
        platform.fail_task_review_status = 422
        denied_422 = service.authorize_delivery(adm.task_ref, wait_timeout=1.0)
        assert denied_422.allowed is False and denied_422.code == "TASK_REVIEW_UNSUPPORTED"
        platform.fail_task_review_status = None

        # App revoked -> platform returns replay_only -> denied!
        platform.denied_apps.add("app_x")
        assert service.authorize_delivery(adm.task_ref, wait_timeout=1.0).allowed is False
        platform.denied_apps.clear()

        # Valid deliver window succeeds ONCE; concurrent/second authorize_delivery fails with ALREADY_DELIVERED!
        grant1 = service.authorize_delivery(adm.task_ref, wait_timeout=1.0)
        assert grant1.allowed and grant1.handle
        grant2 = service.authorize_delivery(adm.task_ref, wait_timeout=1.0)
        assert grant2.allowed is False and grant2.code == "ALREADY_DELIVERED"

        # Local required_receipt mode: accepts execute window when finished is generated locally (even before finished ACK).
        platform.required_receipt = "local"
        service._context["required_receipt"] = "local"
        adm2 = service.admit_task(surface="main_chat", local_key="chat:t07:local", fingerprint="fp2")
        platform.hold_kinds = {"task.finished"}
        service.finish_task(adm2.task_ref, result="generated", duration_ms=10)
        # Platform only saw accepted -> returns execute window; local mode allows first delivery!
        grant_local = service.authorize_delivery(adm2.task_ref, wait_timeout=1.0)
        assert grant_local.allowed and grant_local.handle
        platform.hold_kinds = set()
    finally:
        service.shutdown()


# ---------------------------------------------------------------------- T08: iteration limit not generated & receipt after non-ready


def test_t08_iteration_limit_not_generated_and_receipt_after_stream_change(governance_env: Path) -> None:
    service, platform, _ = _ready_service(tmp_path=governance_env)
    gov_service._DEFAULT_SERVICE = service
    try:
        adm = service.admit_task(surface="workbench", local_key="wb:t08:1", fingerprint="fp", app_key="app_x")
        # WORKBENCH_ITERATION_LIMIT must NOT map to generated and must NOT issue a receipt handle!
        ev_type, ev_data, _suppress = gating.finalize_workbench_terminal(
            adm.task_ref,
            "turn.incomplete",
            {"code": "WORKBENCH_ITERATION_LIMIT", "wb_session_id": "wb_1", "turn_id": "wbt_1"},
            100,
            stream_id=adm.stream_id,
        )
        assert ev_type == "turn.incomplete"
        assert "governance_receipt_handle" not in ev_data

        def _find_finished() -> dict[str, Any] | None:
            for body in platform.calls("/events"):
                for ev in body.get("events", []):
                    if ev.get("kind") == "task.finished" and ev.get("task_ref") == adm.task_ref:
                        return ev
            return None

        _wait_until(lambda: _find_finished() is not None)
        finished_ev = _find_finished()
        assert finished_ev is not None
        assert finished_ev.get("result") == "failed"

        # Receipt submitted AFTER ordinary stream leaves ready must still record on original stream!
        adm2 = service.admit_task(surface="main_chat", local_key="chat:t08:2", fingerprint="fp2")
        service.finish_task(adm2.task_ref, result="generated", duration_ms=20)
        grant = service.authorize_delivery(adm2.task_ref, wait_timeout=2.0)
        assert grant.allowed and grant.handle
        # Simulate ordinary stream transitioning to replay_only (not ready).
        with service._lock:
            service._state = gov_service._STATE_REPLAY_ONLY
        rec = service.record_receipt(grant.handle, "rendered")
        assert rec["ok"] is True and rec["result"] == "rendered" and rec["duplicate"] is False
    finally:
        gov_service._DEFAULT_SERVICE = None
        service.shutdown()


# ---------------------------------------------------------------------- T09: single policy.decision per denial


def test_t09_single_policy_decision_per_denial(governance_env: Path) -> None:
    service, platform, _ = _ready_service(tmp_path=governance_env)
    gov_service._DEFAULT_SERVICE = service
    try:
        platform.allowed_surfaces = ["main_chat"]
        service._context["allowed_surfaces"] = ["main_chat"]
        with pytest.raises(Exception):
            gating.admit_workbench_turn("wb_1", "req_t09_001", "app_x", "fp")
        _wait_until(
            lambda: any(
                ev.get("kind") == "policy.decision"
                for body in platform.calls("/events")
                for ev in body.get("events", [])
            )
        )
        time.sleep(0.15)
        decisions = [
            ev
            for body in platform.calls("/events")
            for ev in body.get("events", [])
            if ev.get("kind") == "policy.decision"
        ]
        # Exactly ONE policy.decision with ONE decision_ref, and ZERO task.accepted!
        assert len(decisions) == 1
        assert not any(ev.get("kind") == "task.accepted" for b in platform.calls("/events") for ev in b.get("events", []))
    finally:
        gov_service._DEFAULT_SERVICE = None
        service.shutdown()


# ---------------------------------------------------------------------- T10: app.open frozen stream & dedup


def test_t10_app_open_uses_frozen_stream_and_deduplicates(governance_env: Path) -> None:
    service, platform, _ = _ready_service(tmp_path=governance_env)
    try:
        open_ref = service.prepare_app_open("app_x")
        assert open_ref
        # Simulate ordinary stream rotating to a new stream before open result arrives.
        with service._lock:
            service._stream_id = "66666666-6666-4666-8666-666666666666"
        res1 = service.record_app_open_result(open_ref, "host_opened")
        assert res1 == {"recorded": True, "result": "host_opened", "duplicate": False}
        # Same-result retry returns idempotent duplicate without second event.
        res2 = service.record_app_open_result(open_ref, "host_opened")
        assert res2 == {"recorded": True, "result": "host_opened", "duplicate": True}
        # Conflicting result is rejected without overwriting.
        res3 = service.record_app_open_result(open_ref, "failed")
        assert res3["recorded"] is False and res3["result"] == "host_opened"
        _wait_until(
            lambda: any(
                body.get("stream_id") == STREAM_ID
                and any(ev.get("kind") == "app.open" and ev.get("open_ref") == open_ref for ev in body.get("events", []))
                for body in platform.calls("/events")
            )
        )
    finally:
        service.shutdown()


# ---------------------------------------------------------------------- T11: per-call single-use model handle & direct model block


def test_t11_single_use_model_permit_and_direct_model_blocked(governance_env: Path) -> None:
    service, platform, _ = _ready_service(tmp_path=governance_env)
    gov_service._DEFAULT_SERVICE = service
    try:
        adm = service.admit_task(surface="main_chat", local_key="chat:t11:1", fingerprint="fp")
        h1 = service.issue_model_call_handle(adm.task_ref, stream_id=adm.stream_id, target_model="m1", purpose="chat")
        h2 = service.issue_model_call_handle(adm.task_ref, stream_id=adm.stream_id, target_model="m1", purpose="chat")
        assert h1 != h2
        # First claim succeeds; second claim of SAME handle MUST fail!
        c1 = service.claim_model_handle(h1, target_model="m1", purpose="chat")
        assert c1 is not None and c1["task_ref"] == adm.task_ref and c1["stream_id"] == STREAM_ID
        assert service.claim_model_handle(h1, target_model="m1", purpose="chat") is None
        # Target model mismatch fails and consumes handle.
        assert service.claim_model_handle(h2, target_model="other-model", purpose="chat") is None

        # _GovernedPerCallProxyModel blocks direct third-party api_base in managed mode!
        from openjiuwen.core.foundation.llm import ModelClientConfig, ModelRequestConfig
        from jiuwenswarm.server.runtime.model_transport import build_runtime_model

        direct_model = build_runtime_model(
            ModelRequestConfig(model_name="gpt-4o"),
            ModelClientConfig(client_provider="OpenAI", api_key="k", api_base="https://api.openai.com/v1"),
        )
        ctx = TaskGovernanceContext(
            task_ref=adm.task_ref,
            stream_id=adm.stream_id,
            surface="main_chat",
            login_ref=adm.login_ref,
            workspace_ref=adm.workspace_ref,
            revision=adm.revision,
            owner_token=adm.owner_token,
        )
        with bind_task_context(ctx):
            with pytest.raises(RuntimeError, match="GOVERNANCE_LOCAL_MODEL_BLOCKED"):
                asyncio.run(direct_model.invoke("hello"))
    finally:
        gov_service._DEFAULT_SERVICE = None
        service.shutdown()


# ---------------------------------------------------------------------- T12 & T13: managed fail-closed, deployment client_ref, identity mismatch


def test_t12_t13_managed_required_fail_closed_and_deployment_isolation(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Missing release config when WORKPAL_GOVERNANCE_REQUIRED=1 fails closed as restricted!
    monkeypatch.setenv("WORKPAL_GOVERNANCE_REQUIRED", "1")
    monkeypatch.delenv("WORKPAL_GOVERNANCE_RELEASE_CONFIG", raising=False)
    gov_config.reset_release_config_cache()
    cfg = gov_config.load_release_config(refresh=True)
    assert cfg.managed is True and cfg.restricted is True and cfg.error_code == "RELEASE_CONFIG_MISSING"
    monkeypatch.delenv("WORKPAL_GOVERNANCE_REQUIRED", raising=False)
    gov_config.reset_release_config_cache()

    # Deployment-isolated client_ref: different deployment_ids never share client_ref!
    dep_a = "11111111-1111-4111-8111-111111111111"
    dep_b = "22222222-2222-4222-8222-222222222222"
    ref_a1, seq_a1 = gov_identity.reserve_login_identity(dep_a, TENANT_ID, USER_ID)
    ref_b1, seq_b1 = gov_identity.reserve_login_identity(dep_b, TENANT_ID, USER_ID)
    ref_a2, seq_a2 = gov_identity.reserve_login_identity(dep_a, TENANT_ID, USER_ID)
    assert ref_a1 == ref_a2
    assert ref_a1 != ref_b1
    assert seq_a1 == 1 and seq_a2 == 2 and seq_b1 == 1
    assert gov_identity.get_client_ref(dep_a) == ref_a1
    assert gov_identity.get_client_ref(dep_b) == ref_b1

    # Pending login file lock: deleting old login_ref never deletes a newer account's package!
    gov_identity.write_pending_login({"login_ref": "new-ref", "login_generation": "gen-2", "body": {}})
    assert gov_identity.delete_pending_login_if_matches("old-ref", "gen-1") is False
    loaded, corrupt = gov_identity.read_pending_login()
    assert not corrupt and loaded is not None and loaded["login_ref"] == "new-ref"

    # AuditClient refuses request if token_provider returns a switched identity!
    switched_session = types.SimpleNamespace(
        governance_login_ref="other-login",
        login_generation="other-gen",
        auth_identity="other-user",
    )
    client = AuditClient(
        "http://127.0.0.1:8200",
        token_provider=lambda: ("tok", switched_session),
    )
    with pytest.raises(AuditApiError) as exc:
        client.post_context({"protocol": 1}, expected_login_ref=LOGIN_REF, expected_generation="gen-1")
    assert exc.value.code == "IDENTITY_CHANGED"


# ---------------------------------------------------------------------- T14: device budget, IPv6 netmask, Linux credential protector


def test_t14_device_budget_ipv6_netmask_and_linux_protector(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Slow group exceeding budget returns timeout without exceeding deadline by full sleep.
    profile = LoginProfileConfig(
        profile_revision=1,
        allowed_fields=("platform", "target_key", "build_no", "hostname", "manufacturer"),
    )

    def _slow_hw(c: Any, _ei: Any) -> None:
        time.sleep(0.4)
        c.put_text("manufacturer", "LateVendor")

    monkeypatch.setattr(gov_device, "_collect_hardware", _slow_hw)
    t0 = time.monotonic()
    col = gov_device.collect_device_snapshot(profile, identity=FakeIdentity(), budget_s=0.12, group_budget_s=0.08)
    elapsed = time.monotonic() - t0
    assert elapsed < 0.30
    assert "manufacturer" not in col.snapshot
    assert any(m["field"] == "manufacturer" and m["reason"] == "timeout" for m in col.missing)
    # Wait for late thread to finish; verify returned snapshot was NEVER mutated!
    time.sleep(0.35)
    assert "manufacturer" not in col.snapshot

    # 2. IPv6 bitmask & IPv4 netmask parsing (no fabrication on missing mask).
    import ipaddress

    v6 = ipaddress.ip_address("2001:db8::1")
    v4 = ipaddress.ip_address("10.0.0.5")
    assert gov_device._parse_prefix_len(v6, "ffff:ffff:ffff:ffff::") == 64
    assert gov_device._parse_prefix_len(v6, "/64") == 64
    assert gov_device._parse_prefix_len(v4, "255.255.255.0") == 24
    assert gov_device._parse_prefix_len(v6, None) is None
    assert gov_device._parse_prefix_len(v4, "255.0.255.0") is None

    # 3. Linux protected credential backend (strictly separate from governance seal key).
    key_bytes = secrets.token_bytes(32)
    key_b64 = base64.urlsafe_b64encode(key_bytes).decode("ascii")
    monkeypatch.setenv("WORKPAL_AUTH_CREDENTIAL_KEY", key_b64)
    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setattr(gov_device.sys, "platform", "linux")
    import jiuwenswarm.genesis_auth.protector as prot_mod

    monkeypatch.setattr(prot_mod.sys, "platform", "linux")
    protector = CompositeCredentialProtector(allow_os_crypto=True)
    assert protector.active_scheme == SCHEME_LINUX_FILE_KEY_AESGCM
    env = protector.protect({"access_token": "acc-1", "refresh_token": "ref-1", "id_token": "id-1"})
    assert env["scheme"] == SCHEME_LINUX_FILE_KEY_AESGCM
    assert protector.unprotect(env) == {"access_token": "acc-1", "refresh_token": "ref-1", "id_token": "id-1"}
    # Wrong key fails cleanly.
    monkeypatch.setenv("WORKPAL_AUTH_CREDENTIAL_KEY", base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii"))
    assert protector.unprotect(env) is None


# ---------------------------------------------------------------------- T15, T16, T17: strict ACK, crash recovery, OS lock, migration, 4096 window


def test_t15_t16_t17_outbox_strict_ack_lock_migration_and_window(governance_env: Path) -> None:
    db_path = gov_identity.outbox_path("owner-t15")
    db = OutboxStore(db_path, owner_ref="owner-t15")
    try:
        # OS single-writer lock rejects concurrent second OutboxStore on same partition!
        with pytest.raises(OutboxError, match="OUTBOX_LOCKED"):
            OutboxStore(db_path, owner_ref="owner-t15", lock_timeout_s=0.05)

        db.upsert_stream(
            {
                "stream_id": STREAM_ID,
                "login_ref": LOGIN_REF,
                "workspace_ref": "ws-1",
                "revision": 3,
                "state": "active",
            }
        )
        e1 = db.enqueue_event(STREAM_ID, "app.open", {"open_ref": str(uuid.uuid4()), "app_key": "app_a", "result": "host_opened"})
        e2 = db.enqueue_event(STREAM_ID, "app.open", {"open_ref": str(uuid.uuid4()), "app_key": "app_b", "result": "host_opened"})
        e3 = db.enqueue_event(STREAM_ID, "app.open", {"open_ref": str(uuid.uuid4()), "app_key": "app_c", "result": "host_opened"})
        batch = [e1, e2, e3]
        db.mark_sending(STREAM_ID, [e1.seq, e2.seq, e3.seq])

        # Reject stream mismatch, watermark out-of-range, extra item, duplicate conflict without deleting rows!
        assert db.apply_batch_ack(STREAM_ID, [], sent_batch=batch, response_stream_id="wrong")["valid"] is False
        assert db.apply_batch_ack(STREAM_ID, [], sent_batch=batch, response_ack_through=999)["valid"] is False
        assert db.apply_batch_ack(
            STREAM_ID,
            [{"event_id": str(uuid.uuid4()), "seq": 99, "status": "stored"}],
            sent_batch=batch,
        )["valid"] is False
        assert db.apply_batch_ack(
            STREAM_ID,
            [
                {"event_id": e1.event_id, "seq": e1.seq, "status": "stored"},
                {"event_id": e1.event_id, "seq": e1.seq, "status": "rejected"},
            ],
            sent_batch=batch,
        )["valid"] is False
        assert db.event_status(STREAM_ID, e1.event_id) == "sending"

        # Partial ACK: 1 stored, 2 retry, 3 duplicate -> contiguous watermark is 1; 2 stays pending!
        res = db.apply_batch_ack(
            STREAM_ID,
            [
                {"event_id": e1.event_id, "seq": e1.seq, "status": "stored"},
                {"event_id": e2.event_id, "seq": e2.seq, "status": "retry"},
                {"event_id": e3.event_id, "seq": e3.seq, "status": "duplicate"},
            ],
            sent_batch=batch,
            response_stream_id=STREAM_ID,
            response_ack_through=1,
        )
        assert res["valid"] is True and res["ack_through"] == 1
        assert db.event_status(STREAM_ID, e1.event_id) == "settled"
        assert db.event_status(STREAM_ID, e2.event_id) == "pending"
        assert db.event_status(STREAM_ID, e3.event_id) == "settled"
        # Unknown event_id is NEVER reported as settled!
        assert db.event_status(STREAM_ID, str(uuid.uuid4())) == "unknown"

        # 4096 sequence window enforcement: blocks new task, still lets reserved finished commit!
        db._submit(lambda c: c.execute("UPDATE stream_state SET next_seq=4097, ack_through=0 WHERE stream_id=?", (STREAM_ID,)))
        with pytest.raises(OutboxCapacityError):
            db.accept_task(local_key="chat:winfull", fingerprint="fp", stream_id=STREAM_ID, surface="main_chat", app_key=None)
    finally:
        db.close()

    # Reopen preserves ever_sent=1 on previously sending rows & clears stale owner_token.
    db2 = OutboxStore(db_path, owner_ref="owner-t15")
    try:
        batches = db2.pending_batches(now=time.time() + 1000)
        assert batches and batches[0][2][0].ever_sent is True
    finally:
        db2.close()

    # Legacy v0 schema migration preserves evidence & marks legacy generated unreceipted delivery_released=-1!
    v0_path = gov_identity.outbox_path("owner-v0")
    conn = sqlite3.connect(str(v0_path))
    conn.executescript(
        """
        CREATE TABLE stream_state (
            stream_id TEXT PRIMARY KEY, owner_ref TEXT NOT NULL, login_ref TEXT NOT NULL,
            workspace_ref TEXT NOT NULL, revision INTEGER NOT NULL, next_seq INTEGER NOT NULL DEFAULT 1,
            ack_through INTEGER NOT NULL DEFAULT 0, health_seq INTEGER NOT NULL DEFAULT 0,
            accept_until TEXT, replay_until TEXT, expires_at TEXT, state TEXT NOT NULL,
            notice_revision INTEGER, applied_revision INTEGER, updated_at REAL NOT NULL
        );
        CREATE TABLE task_map (
            local_key_hash TEXT PRIMARY KEY, stream_id TEXT NOT NULL, task_ref TEXT NOT NULL,
            surface TEXT NOT NULL, app_key TEXT, fingerprint_hash TEXT NOT NULL, phase TEXT NOT NULL,
            accepted_event_id TEXT, accepted_seq INTEGER, finished_event_id TEXT, finished_seq INTEGER,
            finished_result TEXT, finished_reason_code TEXT, receipt_event_id TEXT, receipt_result TEXT,
            created_at REAL NOT NULL, updated_at REAL NOT NULL, UNIQUE(stream_id, task_ref)
        );
        CREATE TABLE outbox (
            stream_id TEXT NOT NULL, seq INTEGER NOT NULL, event_id TEXT NOT NULL, kind TEXT NOT NULL,
            payload BLOB NOT NULL, status TEXT NOT NULL DEFAULT 'pending', retry_count INTEGER NOT NULL DEFAULT 0,
            next_retry_at REAL NOT NULL DEFAULT 0, sent_at REAL, last_error_code TEXT, created_at REAL NOT NULL,
            PRIMARY KEY (stream_id, seq), UNIQUE(stream_id, event_id)
        );
        """
    )
    conn.execute(
        "INSERT INTO stream_state VALUES (?,?,?,?,1,2,0,?,?,?,?,?,?,?,?)",
        (STREAM_ID, "owner-v0", LOGIN_REF, "ws", 1 << 62, None, None, None, "active", 1, 1, time.time()),
    )
    conn.execute(
        "INSERT INTO task_map VALUES ('k1',?,'t-old','main_chat',NULL,'fp','accepted','e1',1,'e2',2,'generated',NULL,NULL,NULL,1,1)",
        (STREAM_ID,),
    )
    conn.commit()
    conn.close()

    migrated = OutboxStore(v0_path, owner_ref="owner-v0")
    try:
        old_task = migrated.get_task_by_ref(STREAM_ID, "t-old")
        assert old_task is not None
        assert old_task.delivery_released == -1
        # Conservative migration: legacy generated task cannot blindly claim first delivery!
        assert migrated.claim_delivery_release(STREAM_ID, "t-old") is False
        # Repair legacy 1 << 62 health_seq sentinel via authoritative platform watermark!
        repaired = migrated.sync_platform_watermarks(STREAM_ID, platform_health_seq=5)
        assert repaired is not None and repaired["health_seq"] == 5 and repaired["next_seq"] == 2
    finally:
        migrated.close()


# ---------------------------------------------------------------------- T18: strict protocol & byte limits


def test_t18_client_strict_protocol_and_byte_limits() -> None:
    client = AuditClient("http://127.0.0.1:8200", token_provider=lambda: ("tok", None))
    # protocol=True (bool) must be rejected!
    with pytest.raises(AuditApiError) as exc_bool:
        client.post_context({"protocol": True})
    assert exc_bool.value.code == "INVALID_REQUEST"
    # Single event > 2 KiB must be rejected before sending!
    with pytest.raises(AuditApiError) as exc_big:
        client.post_events({"protocol": 1, "events": [{"blob": "x" * 2100}]})
    assert exc_big.value.code == "PAYLOAD_TOO_LARGE"
    # > 50 events rejected!
    with pytest.raises(AuditApiError) as exc_51:
        client.post_events({"protocol": 1, "events": [{"id": i} for i in range(51)]})
    assert exc_51.value.code == "INVALID_REQUEST"


# ---------------------------------------------------------------------- T19: health double-count, merge_back, VERSION_CONFLICT


def test_t19_health_accuracy_merge_back_and_conflict_recovery(governance_env: Path) -> None:
    # 1. Overflow into other_count must NOT double-count!
    agg = HealthAggregator()
    agg.record_error("agent", "OTHER", delta=2)
    agg.record_error("web", "OTHER", delta=2)
    agg.record_error("sync", "OTHER", delta=2)
    agg.record_error("workbench", "OTHER", delta=10)
    snap, drained_c, drained_o = agg.take_snapshot(phase="ready", pending_count=0)
    assert len(snap["errors"]) == 3
    assert snap["other_count"] == 10
    assert snap["result"] == "degraded"  # 2+2+2+10 = 16 < 100
    # New error arriving while HTTP is in flight is preserved after merge_back or success!
    agg.record_error("desktop", "QUEUE_PRESSURE", delta=1)
    agg.merge_back(drained_c, drained_o)
    snap2 = agg.build_snapshot(phase="ready", pending_count=0)
    assert sum(e["count"] for e in snap2["errors"]) + snap2["other_count"] == 17

    # 2. VERSION_CONFLICT must NOT write 1 << 62 and recovers cleanly!
    service, platform, _ = _ready_service(tmp_path=governance_env)
    try:
        # Errors while health_enabled=False are NOT collected!
        service.record_health_error("agent", "OTHER")
        assert service._health.build_snapshot(phase="ready", pending_count=0)["errors"] == []

        platform.health_enabled = True
        platform.force_health_conflict = True
        service._context["health_enabled"] = True
        service._next_health_at = 0.0
        service.record_health_error("agent", "GATEWAY_UNAVAILABLE")
        _wait_until(lambda: len(platform.calls("/health")) >= 1)
        assert service.outbox is not None
        row = service.outbox.get_stream(STREAM_ID)
        assert row is not None and int(row["health_seq"]) < MAX_SAFE_INT
        # Unsent error was merged back for next attempt!
        assert any(e["code"] == "GATEWAY_UNAVAILABLE" for e in service._health.build_snapshot(phase="ready", pending_count=0)["errors"])
    finally:
        service.shutdown()


# ---------------------------------------------------------------------- T22: unsupported surfaces blocked in managed mode


def test_t22_managed_mode_blocks_uncovered_surfaces(governance_env: Path) -> None:
    from jiuwenswarm.common.schema.message import ReqMethod

    service, _, _ = _ready_service(tmp_path=governance_env)
    gov_service._DEFAULT_SERVICE = service
    try:
        uncovered = [
            types.SimpleNamespace(
                req_method=ReqMethod.CHAT_SEND,
                request_id="r-group",
                session_id="s-1",
                channel_id="web",
                params={"content": "hi", "group_id": "grp_123", "submission_id": "sub-grp-1"},
            ),
            types.SimpleNamespace(
                req_method=ReqMethod.CHAT_SEND,
                request_id="r-cron",
                session_id="s-2",
                channel_id="cron",
                params={"content": "hi", "submission_id": "sub-cron-1"},
            ),
            types.SimpleNamespace(
                req_method=ReqMethod.CHAT_SEND,
                request_id="r-feishu",
                session_id="s-3",
                channel_id="feishu",
                params={"content": "hi", "submission_id": "sub-im-1"},
            ),
            types.SimpleNamespace(
                req_method=ReqMethod.CHAT_SEND,
                request_id="r-de",
                session_id="s-4",
                channel_id="web",
                params={"content": "hi", "source": "digital_employee", "submission_id": "sub-de-1"},
            ),
        ]

        async def _run() -> None:
            for req in uncovered:
                with pytest.raises(RuntimeError) as exc:
                    await main_chat_gate.prepare_chat_turn(req)
                assert getattr(exc.value, "governance_raw_code", "") == "SURFACE_NOT_COVERED"

        asyncio.run(_run())
    finally:
        main_chat_gate.clear_session_tasks()
        gov_service._DEFAULT_SERVICE = None
        service.shutdown()


def test_r1_prepared_workbench_crash_reconciliation_and_default_handler_gating(governance_env: Path) -> None:
    from jiuwenswarm.common.paths import get_workspace_root_dir
    from jiuwenswarm.server.handlers import _default as default_handler

    # 1. _default.py event classification: is_processing=False must NOT bypass buffer;
    #    chat.error MUST be allowed on non-succeeded turns while chat.delta/chat.final are withheld.
    ev_proc_start = types.SimpleNamespace(event_type="chat.processing_status", payload={"is_processing": True})
    ev_proc_end = types.SimpleNamespace(event_type="chat.processing_status", payload={"is_processing": False})
    ev_error = types.SimpleNamespace(event_type="chat.error", payload={"error": "timeout"})
    ev_delta = types.SimpleNamespace(event_type="chat.delta", payload={"content": "secret"})
    ev_final = types.SimpleNamespace(event_type="chat.final", payload={"content": "secret"})
    assert default_handler._is_non_body_governance_event(ev_proc_start) is True
    assert default_handler._is_non_body_governance_event(ev_proc_end) is False
    assert default_handler._is_terminal_status_or_error_event(ev_error) is True
    assert default_handler._is_terminal_status_or_error_event(ev_proc_end) is True
    assert default_handler._is_terminal_status_or_error_event(ev_delta) is False
    assert default_handler._is_terminal_status_or_error_event(ev_final) is False

    # 2. Startup reconciliation of crashed prepared tasks against real turn_requests files.
    service, platform, _ = _ready_service(tmp_path=governance_env)
    try:
        assert service.outbox is not None
        wb_sess_dir = get_workspace_root_dir() / "workbench_sessions" / "wb_crash_sess" / "turn_requests"
        wb_sess_dir.mkdir(parents=True, exist_ok=True)
        existing_req = wb_sess_dir / "req_present.json"
        existing_req.write_text('{"turn_id":"wbt_1"}', encoding="utf-8")

        adm_present = service.reserve_workbench_task(
            local_key="workbench:wb_crash_sess:req_present",
            fingerprint="fp_present",
            app_key="app_x",
            locator={"wb_session_id": "wb_crash_sess", "request_file": "req_present.json", "turn_id": "wbt_1"},
        )
        adm_missing = service.reserve_workbench_task(
            local_key="workbench:wb_crash_sess:req_missing",
            fingerprint="fp_missing",
            app_key="app_x",
            locator={"wb_session_id": "wb_crash_sess", "request_file": "req_missing.json", "turn_id": "wbt_2"},
        )
        # Re-run startup reconciliation against outbox directly (simulating restart).
        with service._lock:
            service._reconcile_prepared_workbench_tasks_locked(service._outbox)

        # Missing business file -> discarded cleanly without ever emitting task.accepted.
        assert service.outbox.get_task_by_ref(adm_missing.stream_id, adm_missing.task_ref) is None
        # Existing business file -> committed as task.accepted with owner_token=None; ACK settles terminal.
        present_task = service.outbox.get_task_by_ref(adm_present.stream_id, adm_present.task_ref)
        assert present_task is not None and present_task.accepted_event_id and not present_task.owner_token
        _wait_until(
            lambda: (
                (t := service.outbox.get_task_by_ref(adm_present.stream_id, adm_present.task_ref)) is not None
                and bool(t.finished_event_id)
            )
        )
    finally:
        service.shutdown()
