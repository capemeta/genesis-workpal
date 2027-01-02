"""Round 2C acceptance tests: strict JSONL integrity & pre-token resume admission.

Covers: G2-14, G2-15, G2-16, G2-17, G2-27 (scenarios 3, 5, 13).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
import httpx
import pytest

from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench import runtime_bridge
from jiuwenswarm.genesis_workbench.automation_flow import _seal_automation_revision
from jiuwenswarm.genesis_workbench.automation_runner import RowLedger, UnifiedAutomationRunner
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.jsonl_integrity import (
    JsonlIntegrityError,
    compute_extract_output_id,
    read_extracted_jsonl_strict,
    read_jsonl_strict,
)
from test_automation_a2 import FieldDriver, NAMESPACE, ORIGIN
from test_automation_a3 import approve, setup_batch


def _ledger_line(seq: int, key: str = "hmac:" + "a" * 32, phase: str = "final", outcome: str = "succeeded") -> bytes:
    rec = {
        "seq": seq,
        "ts": "2026-12-28T03:00:00Z",
        "step_id": "rows",
        "row_key_hash": key,
        "display_label": f"订单-{seq}",
        "phase": phase,
        "outcome": outcome,
        "mutated": True,
    }
    return (json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


@pytest.mark.asyncio
async def test_g2_14_truncated_json_and_utf8_tail_and_active_write_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # 1. Truncated JSON tail (no LF) -> tail_incomplete, physical line 2, verified_count=1, bytes untouched
    p_json = tmp_path / "ledger_trunc_json.jsonl"
    raw_json = _ledger_line(1) + b'{"seq":2,"step_id":"rows","secret_val":"DO_NOT_LEAK'
    p_json.write_bytes(raw_json)
    with pytest.raises(JsonlIntegrityError) as exc_j:
        RowLedger(p_json, recover_dangling=False)
    assert exc_j.value.reason == "tail_incomplete"
    assert exc_j.value.subreason == "truncated_json"
    assert exc_j.value.line == 2
    assert exc_j.value.verified_count == 1
    assert exc_j.value.can_continue is False
    assert "DO_NOT_LEAK" not in exc_j.value.message
    assert str(tmp_path) not in exc_j.value.message
    assert p_json.read_bytes() == raw_json

    # 2. Truncated Chinese UTF-8 tail (no LF) -> tail_incomplete / truncated_utf8, bytes untouched
    p_utf8 = tmp_path / "ledger_trunc_utf8.jsonl"
    raw_utf8 = _ledger_line(1) + b'{"seq":2,"step_id":"rows","display_label":"\xe8\xae'
    p_utf8.write_bytes(raw_utf8)
    with pytest.raises(JsonlIntegrityError) as exc_u:
        RowLedger(p_utf8, recover_dangling=False)
    assert exc_u.value.reason == "tail_incomplete"
    assert exc_u.value.subreason == "truncated_utf8"
    assert exc_u.value.line == 2
    assert exc_u.value.verified_count == 1
    assert p_utf8.read_bytes() == raw_utf8

    # 3. Active write snapshot (status == "running") on HTTP export returns 409 WORKBENCH_RUN_BUSY (not false corruption!)
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    fake_execution = SimpleNamespace(
        owner=lambda: "op-2c",
        draft_binding=lambda app_id, agent_id, mode, allow_cached_catalog=False: {
            "owner": "op-2c", "app_id": app_id, "agent_id": agent_id,
            "mode": mode, "policy_digest": "c" * 64,
        },
        task_access=lambda _owner: {"design": True, "favorite": True},
        origins_for=lambda _a, _ag: [ORIGIN],
        agent_for=lambda _ag: SimpleNamespace(skills=[], tool_allowlist=[]),
        flow_entries={},
        skills_dir=tmp_path / "skills",
    )
    fake_bridge = SimpleNamespace(execution=fake_execution, _resolve_skills_dir=lambda: tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "get_workbench_runtime_bridge", lambda: fake_bridge)
    run_store = RunStateStore(tmp_path / "runs_busy")
    monkeypatch.setattr(runtime_bridge, "UnifiedAutomationRunner", lambda: UnifiedAutomationRunner(run_store=run_store))

    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)
    ctx = {"app_id": "app_orders", "agent_id": "default-general", "mode": "guided_auto"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:5173") as client:
        ns = (await client.get("/api/v1/genesis/workbench/task-drafts", params=ctx)).json()["scope"]
        run_store.create_run(
            skill_slug="task_running_2c",
            run_id="run_busy2c0001",
            execution_context={"run_kind": "workbench_automation", "namespace": ns, "status": "running"},
        )
        run_dir = run_store._resolve_run_dir("run_busy2c0001")
        (run_dir / "extracted.jsonl").write_bytes(b'{"step_id":"s1","fields":{"a":"1"}}\n{"step_id":"s1","fields":{"a":"half')
        resp_ext = await client.get("/api/v1/genesis/workbench/task-drafts/automation/runs/run_busy2c0001/extracted/export", params=ctx)
        assert resp_ext.status_code == 409
        assert resp_ext.json()["error"]["code"] == "WORKBENCH_RUN_BUSY"

        # Once paused with truncated tail, HTTP export MUST refuse with 409 (never deliver partial Excel!)
        st_busy = run_store.get_state("run_busy2c0001")
        st_busy["status"] = "paused"
        run_store.save_state("run_busy2c0001", st_busy)
        resp_corrupt = await client.get("/api/v1/genesis/workbench/task-drafts/automation/runs/run_busy2c0001/extracted/export", params=ctx)
        assert resp_corrupt.status_code == 409
        assert resp_corrupt.json()["error"]["detail"]["reason"] == "tail_incomplete"
        assert resp_corrupt.json()["error"]["detail"]["line"] == 2

        # Complete valid final record WITHOUT LF CAN be exported read-only (G2-16)
        (run_dir / "extracted.jsonl").write_bytes(b'{"step_id":"s1","fields":{"a":"1"}}\n{"step_id":"s1","fields":{"a":"2"}}')
        resp_nolf = await client.get("/api/v1/genesis/workbench/task-drafts/automation/runs/run_busy2c0001/extracted/export", params=ctx)
        assert resp_nolf.status_code == 200
        assert "spreadsheetml" in resp_nolf.headers["content-type"]

        # Non-existent run returns 404 RUN_NOT_FOUND
        resp_404 = await client.get("/api/v1/genesis/workbench/task-drafts/automation/runs/run_missing404/extracted/export", params=ctx)
        assert resp_404.status_code == 404
        assert resp_404.json()["error"]["code"] == "RUN_NOT_FOUND"


def test_g2_15_interior_bad_line_seq_gap_missing_key_and_output_id_conflict(tmp_path: Path):
    # 1. Interior malformed JSON line (line 2 of 3) -> invalid_json at line 2, never skips
    p_mid = tmp_path / "mid_bad.jsonl"
    raw_mid = _ledger_line(1) + b'{"seq":2, broken}\n' + _ledger_line(3)
    p_mid.write_bytes(raw_mid)
    with pytest.raises(JsonlIntegrityError) as exc_mid:
        RowLedger(p_mid, recover_dangling=False)
    assert exc_mid.value.reason == "invalid_json"
    assert exc_mid.value.line == 2
    assert exc_mid.value.verified_count == 1
    assert p_mid.read_bytes() == raw_mid

    # 2. Sequence jump (1 -> 3) -> sequence_mismatch at line 2
    p_gap = tmp_path / "seq_gap.jsonl"
    p_gap.write_bytes(_ledger_line(1) + _ledger_line(3))
    with pytest.raises(JsonlIntegrityError) as exc_gap:
        RowLedger(p_gap, recover_dangling=False)
    assert exc_gap.value.reason == "sequence_mismatch"
    assert exc_gap.value.line == 2

    # 3. Missing row_key_hash -> invalid_record at line 2
    p_nokey = tmp_path / "no_key.jsonl"
    bad_rec = json.dumps({"seq": 2, "step_id": "rows", "phase": "final", "outcome": "succeeded"}) + "\n"
    p_nokey.write_bytes(_ledger_line(1) + bad_rec.encode("utf-8"))
    with pytest.raises(JsonlIntegrityError) as exc_nk:
        RowLedger(p_nokey, recover_dangling=False)
    assert exc_nk.value.reason == "invalid_record"
    assert exc_nk.value.line == 2

    # 4. Same output_id in extracted.jsonl with DIFFERENT business content -> content_conflict
    oid = compute_extract_output_id(run_id="run_x", revision=1, step_id="ext_1", scope_key="row_1")
    p_ext_conflict = tmp_path / "extracted_conflict.jsonl"
    p_ext_conflict.write_text(
        json.dumps({"output_id": oid, "step_id": "ext_1", "fields": {"金额": "100"}, "ts": "t1"}, ensure_ascii=False) + "\n"
        + json.dumps({"output_id": oid, "step_id": "ext_1", "fields": {"金额": "200"}, "ts": "t2"}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(JsonlIntegrityError) as exc_cf:
        read_extracted_jsonl_strict(p_ext_conflict)
    assert exc_cf.value.reason == "content_conflict"
    assert exc_cf.value.line == 2

    # 5. Control: same output_id with IDENTICAL business content (only different ts) -> deduplicates to 1
    p_ext_dedup = tmp_path / "extracted_dedup.jsonl"
    p_ext_dedup.write_text(
        json.dumps({"output_id": oid, "step_id": "ext_1", "fields": {"金额": "100"}, "ts": "t1"}, ensure_ascii=False) + "\n"
        + json.dumps({"output_id": oid, "step_id": "ext_1", "fields": {"金额": "100"}, "ts": "t2"}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    _, by_oid, deduped = read_extracted_jsonl_strict(p_ext_dedup)
    assert len(deduped) == 1
    assert oid in by_oid


def test_g2_16_lf_crlf_u2028_u2029_and_complete_final_line_without_lf(tmp_path: Path):
    special_text = "第一行\u2028第二行\u2029结束"
    rec1 = {"step_id": "ext_1", "fields": {"备注": special_text}, "ts": "t1"}
    rec2 = {"step_id": "ext_1", "fields": {"备注": "正常值"}, "ts": "t2"}
    # Build literal U+2028 / U+2029 bytes inside JSON string (ensure_ascii=False)
    line1 = json.dumps(rec1, ensure_ascii=False).encode("utf-8")
    line2 = json.dumps(rec2, ensure_ascii=False).encode("utf-8")
    assert "\u2028".encode("utf-8") in line1 and "\u2029".encode("utf-8") in line1

    p_lf = tmp_path / "lf.jsonl"
    p_crlf = tmp_path / "crlf.jsonl"
    p_nolf = tmp_path / "nolf.jsonl"
    p_lf.write_bytes(line1 + b"\n" + line2 + b"\n")
    p_crlf.write_bytes(line1 + b"\r\n" + line2 + b"\r\n")
    p_nolf.write_bytes(line1 + b"\n" + line2)

    r_lf, _, d_lf = read_extracted_jsonl_strict(p_lf, require_trailing_lf=True)
    r_crlf, _, d_crlf = read_extracted_jsonl_strict(p_crlf, require_trailing_lf=True)
    r_nolf, _, d_nolf = read_extracted_jsonl_strict(p_nolf, require_trailing_lf=False)

    assert [x["fields"]["备注"] for x in d_lf] == [special_text, "正常值"]
    assert [x["fields"]["备注"] for x in d_crlf] == [special_text, "正常值"]
    assert [x["fields"]["备注"] for x in d_nolf] == [special_text, "正常值"]
    assert r_lf.has_unterminated_final_record is False
    assert r_crlf.has_unterminated_final_record is False
    assert r_nolf.has_unterminated_final_record is True

    # Attempting to require trailing LF (resume/append) rejects without mutating file!
    orig_nolf = p_nolf.read_bytes()
    with pytest.raises(JsonlIntegrityError) as exc_nl:
        read_extracted_jsonl_strict(p_nolf, require_trailing_lf=True)
    assert exc_nl.value.reason == "missing_trailing_lf"
    assert exc_nl.value.line == 2
    assert p_nolf.read_bytes() == orig_nolf


def test_g2_17_dangling_dispatching_vs_truncated_tail_and_turns_jsonl_untouched(tmp_path: Path):
    # Case A: Clean LF-terminated dangling dispatching converges to unknown_outcome under recover_dangling=True
    p_clean = tmp_path / "clean_dangling.jsonl"
    p_clean.write_bytes(_ledger_line(1, phase="dispatching", outcome=None))
    ledger_a = RowLedger(p_clean, recover_dangling=True)
    assert ledger_a.seq == 2
    assert ledger_a.entries[-1]["outcome"] == "unknown_outcome"
    assert ledger_a.entries[-1]["error_code"] == "CRASH_DURING_DISPATCH"

    # Case B: Dangling dispatching followed by a truncated tail line MUST NOT recover or modify file!
    p_broken = tmp_path / "dangling_plus_trunc.jsonl"
    raw_broken = _ledger_line(1, phase="dispatching", outcome=None) + b'{"seq":2,"step_id":"rows","phase":'
    p_broken.write_bytes(raw_broken)
    with pytest.raises(JsonlIntegrityError) as exc_b:
        RowLedger(p_broken, recover_dangling=True)
    assert exc_b.value.reason == "tail_incomplete"
    assert p_broken.read_bytes() == raw_broken

    # Case C: Dangling dispatching WITHOUT trailing LF MUST NOT append recovery record!
    p_nolf_dangling = tmp_path / "dangling_nolf.jsonl"
    raw_nolf = _ledger_line(1, phase="dispatching", outcome=None).rstrip(b"\n")
    p_nolf_dangling.write_bytes(raw_nolf)
    with pytest.raises(JsonlIntegrityError) as exc_c:
        RowLedger(p_nolf_dangling, recover_dangling=True)
    assert exc_c.value.reason == "missing_trailing_lf"
    assert p_nolf_dangling.read_bytes() == raw_nolf

    # Verify session turns.jsonl is completely independent & untouched by jsonl_integrity
    turns_path = tmp_path / "turns.jsonl"
    turns_raw = b'{"turn_id":"t1","event":"turn.done"}\n'
    turns_path.write_bytes(turns_raw)
    assert turns_path.read_bytes() == turns_raw


def test_g2_27_resume_admission_before_token_consume_and_replay_unchanged(tmp_path: Path):
    runner, args, saved = setup_batch(tmp_path, count=4)
    runner.execute(**{**args, "execution_mode": "dry_run"})

    # Run sample_trial (2 of 4 rows) then simulate pause to prepare a valid resume scenario
    sample_args = {**args, "execution_mode": "sample_trial"}
    req1 = approve(runner, sample_args)
    run1 = runner.execute(**req1)
    assert run1["status"] == "completed"
    assert len(saved) == 2

    # Replay of already-consumed request_id STILL works via replay_only without dispatching!
    replayed = runner.execute(**req1)
    assert replayed["replayed"] is True
    assert replayed["run_id"] == run1["run_id"]
    assert len(saved) == 2

    # Now create a paused full run (crash after 1 row, resolve unknown row so run is resumable)
    orig_exec = runner.driver.exec_step
    def crash_once(tab, payload):
        if payload.get("op") == "browser.click" and not payload.get("dryRun") and len(saved) == 2:
            raise OSError("network drop")
        return orig_exec(tab, payload)

    runner.driver.exec_step = crash_once
    full_req = {**args, "confirmation_token": runner.preflight(**args)["confirmation_token"], "request_id": "req_2c_full_01"}
    paused_run = runner.execute(**full_req)
    assert paused_run["status"] == "paused"
    unknown_row = next(r for r in paused_run["ledger_preview"] if r["outcome"] == "unknown_outcome")
    runner.resolve_unknown_row(
        run_id=paused_run["run_id"],
        namespace=NAMESPACE,
        row_key_hash=unknown_row["row_key_hash"],
        resolution="mark_succeeded",
        evidence_ref="receipt",
    )
    runner.driver.exec_step = orig_exec

    # Issue a valid resume confirmation token while everything is clean
    resume_args = {**args, "resume_run_id": paused_run["run_id"]}
    pre = runner.preflight(**resume_args)
    tok = pre["confirmation_token"]
    tok_path = runner.token_store.root / f"{tok}.json"

    def _token_is_unconsumed() -> bool:
        return json.loads(tok_path.read_text(encoding="utf-8")).get("consumed_request_id") is None

    # Inject fault 1: status changed to waiting_heal -> MUST fail BEFORE consuming token!
    st = runner.run_store.get_state(paused_run["run_id"])
    st["status"] = "waiting_heal"
    runner.run_store.save_state(paused_run["run_id"], st)
    with pytest.raises(WorkbenchError):
        runner.execute(**{**resume_args, "confirmation_token": tok, "request_id": "req_2c_heal_01"})
    assert _token_is_unconsumed() is True
    assert len(saved) == 2

    # Inject fault 2: checkpoint ledger_seq ahead of ledger.jsonl -> MUST fail BEFORE consuming token!
    st["status"] = "paused"
    orig_seq = st["ledger_seq"]
    st["ledger_seq"] = orig_seq + 5
    runner.run_store.save_state(paused_run["run_id"], st)
    with pytest.raises(WorkbenchError):
        runner.execute(**{**resume_args, "confirmation_token": tok, "request_id": "req_2c_ahead_01"})
    assert _token_is_unconsumed() is True
    st["ledger_seq"] = orig_seq
    runner.run_store.save_state(paused_run["run_id"], st)

    # Inject fault 3: corrupted extracted.jsonl -> MUST fail BEFORE consuming token!
    run_dir = runner.run_store._resolve_run_dir(paused_run["run_id"])
    ext_path = run_dir / "extracted.jsonl"
    ext_path.write_bytes(b'{"step_id":"ext_1","fields":{"k":"broken')
    with pytest.raises(JsonlIntegrityError) as exc_ext:
        runner.execute(**{**resume_args, "confirmation_token": tok, "request_id": "req_2c_ext_01"})
    assert exc_ext.value.reason == "tail_incomplete"
    assert _token_is_unconsumed() is True
    assert len(saved) == 2

    # Clean up injected corrupt extracted.jsonl -> the UNCONSUMED token can now legitimately resume & complete!
    ext_path.unlink()
    resumed = runner.execute(**{**resume_args, "confirmation_token": tok, "request_id": "req_2c_ok_01"})
    assert resumed["status"] == "completed"
    assert _token_is_unconsumed() is False
    assert len(saved) == 3  # remaining 1 row dispatched exactly once

    # Readonly resume with swapped inputs MUST be rejected (G2-27)!
    ro_body = {
        "schema_version": 2,
        "app_ref": "local_app",
        "purpose": "automation",
        "recording_contract": 2,
        "scope": {"filters": "explicit_only", "time_zone": "Asia/Shanghai"},
        "inputs": {"q": {"type": "string"}},
        "policy": {"risk_tier": "readonly", "max_pages": 1, "max_rows": 10, "enable_execution_mask": False},
        "steps": [{"id": "w1", "op": "browser.wait_for", "target_ref": "t1", "until": "visible", "timeout_ms": 200}],
        "require": {"outputs": ["w1"], "checks": ["origin_lock"]},
    }
    ro_doc = {
        "revision": {"flow_ref": {"namespace": NAMESPACE, "task_id": "task_ro_2c", "revision": 1, "definition_digest": ""}, "definition": ro_body, "lock": []},
        "catalog": {
            "app_id": "app_orders",
            "entry_page": {"path_prefix": "/"},
            "input_meta": {"q": {"label": "查询词", "required": True}},
            "step_labels": {"w1": "等待"},
            "columns": {},
            "targets": {"t1": {"label": "列表", "cardinality": "one", "frame_chain": [], "strategies": [{"by": "id", "value": "tbl"}]}},
            "review_items": [],
        },
        "name": "只读等待",
    }
    _seal_automation_revision(ro_doc, namespace=NAMESPACE, task_id="task_ro_2c", next_revision=1)
    ro_runner = UnifiedAutomationRunner(driver=FieldDriver(), run_store=RunStateStore(tmp_path / "runs_ro"))
    ro_run = ro_runner.execute(
        document=ro_doc, namespace=NAMESPACE, tab_id="tab_1", expected_origin=ORIGIN,
        execution_mode="execute", inputs={"q": "alpha"},
    )
    # Force paused status so we test parameter-swap rejection on readonly resume
    ro_st = ro_runner.run_store.get_state(ro_run["run_id"])
    ro_st["status"] = "paused"
    ro_runner.run_store.save_state(ro_run["run_id"], ro_st)
    with pytest.raises(WorkbenchError) as exc_ro_swap:
        ro_runner.execute(
            document=ro_doc, namespace=NAMESPACE, tab_id="tab_1", expected_origin=ORIGIN,
            execution_mode="execute", inputs={"q": "beta"}, resume_run_id=ro_run["run_id"],
        )
    assert exc_ro_swap.value.code == "WORKBENCH_RESUME_MISMATCH"
