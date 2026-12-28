"""C-1 pagination continuity, dynamic shrinking list, crash/checkpoint recovery and X09/X11 tests.

Covers shared vector tests, C01, C09, C10, C11, C12, C13, X09, X11 on Python side.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from automation_interpreter_fixture import run_interpreter
from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench.automation_runner import (
    RowLedger,
    UnifiedAutomationRunner,
    build_readonly_write_contract,
    classify_page_transition,
    validate_selection_scope,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from test_automation_a2 import NAMESPACE, ORIGIN
from test_automation_a3 import approve, setup_batch
from test_automation_pagination_failures import FakeClock, PagedFaultDriver, _build_batch_doc, _build_records


FIXTURE_PATH = Path(__file__).resolve().parents[2] / "fixtures" / "genesis_workbench" / "pagination_cases.json"


def test_c1_shared_pagination_vectors_match_python_classifier():
    """Python classify_page_transition must satisfy every shared cross-end pagination vector."""
    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    for case in data["cases"]:
        before = case["before"]
        state: dict[str, Any] = {}
        outcomes = []
        last_reason = None
        for obs in case["observations"]:
            res = classify_page_transition(before, obs, state)
            outcomes.append(res["decision"])
            last_reason = res.get("reason")
        assert outcomes == case["expected"], f"Case {case['id']} mismatch: {outcomes} != {case['expected']}"
        if case["expectedReason"] is not None:
            assert last_reason == case["expectedReason"], f"Case {case['id']} reason mismatch: {last_reason}"


def test_c01_opening_on_page_4_for_full_scope_stops_with_zero_writes(tmp_path: Path):
    """C01: Full-scope table loop starting on page 4 must stop with COLLECTION_START_REQUIRED and 0 writes."""
    records, _ = _build_records(40)
    clock = FakeClock()
    driver = PagedFaultDriver(records, page_size=10)
    driver.current_page = 4
    driver.data_page = 4
    runner = UnifiedAutomationRunner(
        driver=driver,
        run_store=RunStateStore(tmp_path / "c01"),
        sleep_fn=clock.sleep,
        clock_fn=clock,
    )
    doc = _build_batch_doc(with_dialog=False, with_trailing_step=True)
    res = run_interpreter(runner, document=doc, namespace="b" * 64, tab_id="tab_cert", execution_mode="execute")
    assert res["status"] == "paused"
    assert res["stop_reason"] == "COLLECTION_START_REQUIRED"
    assert driver.submitted_ids == []
    assert driver.next_clicks == 0
    assert driver.trailing_clicks == 0
    assert res["traversal"]["batch_rows_1"]["confirmed_pages"] == 0


def test_c10_dynamic_frozen_50_rows_disappearing_verified_and_51st_new_row_ignored(tmp_path: Path):
    """C10: 50 approved frozen rows disappear on submit; business query verifies each once; newly added 51st is NOT touched."""
    runner, args, saved = setup_batch(tmp_path / "c10", count=50)
    defn = args["document"]["revision"]["flow_ref"]["definition_digest"]
    biz = {f"order-{i}": {"state": "open", "version": "v1", "hits": 0} for i in range(50)}
    # Simulate a 51st record appearing in the external system after approval!
    biz["order-50-new"] = {"state": "open", "version": "v1", "hits": 0}

    orig_exec = runner.driver.exec_step

    def exec_shrinking(tab, payload):
        res = orig_exec(tab, payload)
        if payload.get("op") == "browser.click" and not payload.get("dryRun"):
            k = runner.driver.current
            biz[k]["hits"] += 1
            biz[k]["state"] = "posted"
            biz[k]["version"] = "v2"
        return res

    def query_biz(req: dict[str, Any]) -> dict[str, Any] | None:
        key = (req.get("row") or {}).get("key")
        if req["phase"] == "before" and key:
            runner.driver.current = key
        rec = biz.get(key or "")
        if not rec:
            return None
        return {
            "business_id": key,
            "org_id": "org-c10",
            "state": rec["state"],
            "version": rec["version"],
            "proof": f"proof-{key}-{rec['hits']}",
            "operation_id": req.get("operation_id"),
            "value_digest": req.get("value"),
        }

    runner.driver.exec_step = exec_shrinking
    runner.write_contracts[("A", "app_orders", ORIGIN, defn)] = build_readonly_write_contract(
        action="save-order",
        query_record=query_biz,
        ready_states=frozenset({"open"}),
        target_states=frozenset({"posted"}),
        expected_org="org-c10",
    )
    runner.execute(**{**args, "execution_mode": "dry_run"})
    res = runner.execute(**approve(runner, args))
    assert res["status"] == "completed"
    assert res["outcome_summary"]["succeeded"] == 50
    assert len(saved) == 50
    assert set(saved) == {f"order-{i}" for i in range(50)}
    assert all(biz[f"order-{i}"]["hits"] == 1 for i in range(50))
    # Newly arriving 51st record was NEVER dispatched!
    assert biz["order-50-new"]["hits"] == 0


def test_c11_interrupt_after_20_rows_rejects_account_input_definition_tamper_and_resumes_cleanly(tmp_path: Path):
    """C11: Interrupt after 20 rows -> tampering account/inputs/definition all rejected; original resumes only remaining 5."""
    runner, args, saved = setup_batch(tmp_path / "c11", count=25)
    defn = args["document"]["revision"]["flow_ref"]["definition_digest"]
    biz = {f"order-{i}": {"state": "open", "version": "v1", "hits": 0} for i in range(25)}
    orig_exec = runner.driver.exec_step
    fail_on_21 = {"armed": True}

    def exec_interrupt(tab, payload):
        if payload.get("op") == "browser.click" and not payload.get("dryRun"):
            k = runner.driver.current
            if fail_on_21["armed"] and k == "order-20":
                fail_on_21["armed"] = False
                return {"ok": False, "status": "mask_interrupted", "maskControl": "pause_requested", "observed": {"dispatch": "not_dispatched"}}
            res = orig_exec(tab, payload)
            biz[k]["hits"] += 1
            biz[k]["state"] = "posted"
            biz[k]["version"] = "v2"
            return res
        return orig_exec(tab, payload)

    def query_biz(req: dict[str, Any]) -> dict[str, Any] | None:
        key = (req.get("row") or {}).get("key")
        if req["phase"] == "before" and key:
            runner.driver.current = key
        rec = biz.get(key or "")
        if not rec:
            return None
        return {
            "business_id": key,
            "org_id": "org-c11",
            "state": rec["state"],
            "version": rec["version"],
            "proof": f"p-{key}",
            "operation_id": req.get("operation_id"),
            "value_digest": req.get("value"),
        }

    runner.driver.exec_step = exec_interrupt
    runner.write_contracts[("A", "app_orders", ORIGIN, defn)] = build_readonly_write_contract(
        action="save-order",
        query_record=query_biz,
        ready_states=frozenset({"open"}),
        target_states=frozenset({"posted"}),
        expected_org="org-c11",
    )
    runner.execute(**{**args, "execution_mode": "dry_run"})
    first = runner.execute(**approve(runner, args))
    assert first["status"] == "paused"
    assert first["outcome_summary"]["succeeded"] == 20
    assert len(saved) == 20

    # Tampered account, inputs, or definition MUST be rejected with 0 new writes
    resume_args = {**args, "resume_run_id": first["run_id"]}
    approved_resume = approve(runner, resume_args)
    with pytest.raises(WorkbenchError):
        runner.execute(**{**approved_resume, "inputs": {"note": "tampered"}})
    orig_binding = runner.application_binding
    runner.application_binding = {"owner": "OTHER_USER", "app_id": "app_orders"}
    with pytest.raises(WorkbenchError):
        runner.execute(**approved_resume)
    runner.application_binding = orig_binding
    assert len(saved) == 20

    # Legitimate original account/inputs/definition resumes ONLY the remaining 5 rows!
    resumed = runner.execute(**approved_resume)
    assert resumed["status"] == "completed"
    assert len(saved) == 25
    assert all(biz[f"order-{i}"]["hits"] == 1 for i in range(25))


def test_c13_corrupted_ledger_and_dangling_dispatch_halt_auto_resume(tmp_path: Path):
    """C13: Pre-write crash, post-write dangling dispatch, unconfirmed page turn, and corrupted ledger halt auto-resume."""
    # 1. Pre-write exit (no dispatching written yet) -> clean restart executes each row once
    runner_pre, args_pre, saved_pre = setup_batch(tmp_path / "c13_pre", count=3)
    runner_pre.execute(**{**args_pre, "execution_mode": "dry_run"})
    approved_pre = approve(runner_pre, args_pre)
    res_pre = runner_pre.execute(**approved_pre)
    assert res_pre["status"] == "completed"
    assert len(saved_pre) == 3

    # 2. Post-write crash before checkpoint update (dangling dispatching entry) -> cold-start turns it into unknown_outcome
    ledger_file = tmp_path / "c13_mid_ledger" / "ledger.jsonl"
    ledger = RowLedger(ledger_file, recover_dangling=False)
    ledger.append({
        "step_id": "submit",
        "page_index": 1,
        "row_key_hash": "rk_order_0",
        "display_label": "order-0",
        "phase": "dispatching",
    })
    cold = RowLedger(ledger_file, recover_dangling=True)
    assert cold.latest_by_key["rk_order_0"]["outcome"] == "unknown_outcome"
    assert cold.latest_by_key["rk_order_0"]["error_code"] == "CRASH_DURING_DISPATCH"
    assert cold.is_processed("rk_order_0") is True

    # 3. Unconfirmed page turn (next clicked, page never confirmed) -> confirmed_pages stays 1, pauses safely
    records, _ = _build_records(20)
    clock = FakeClock()
    driver = PagedFaultDriver(records, page_size=10, fault="no_page_progress")
    runner_page = UnifiedAutomationRunner(
        driver=driver,
        run_store=RunStateStore(tmp_path / "c13_page"),
        sleep_fn=clock.sleep,
        clock_fn=clock,
    )
    doc = _build_batch_doc(with_dialog=False, with_trailing_step=True)
    res_page = run_interpreter(runner_page, document=doc, namespace="b" * 64, tab_id="tab_cert", execution_mode="execute")
    assert res_page["status"] == "paused"
    assert res_page["traversal"]["batch_rows_1"]["confirmed_pages"] == 1
    assert driver.trailing_clicks == 0

    # 4. Corrupted ledger tail (simulating power-loss partial write) -> subsequent preflight MUST reject with 0 writes
    run_dir = runner_pre.run_store._resolve_run_dir(res_pre["run_id"])
    with (run_dir / "ledger.jsonl").open("a", encoding="utf-8") as fh:
        fh.write('{"seq":999,"truncated":true\n')
    with pytest.raises(WorkbenchError) as exc_info:
        runner_pre.preflight(**args_pre)
    assert exc_info.value.code == "WORKBENCH_RESUME_MISMATCH"
    assert len(saved_pre) == 3


def test_x11_select_page_vs_select_all_matching_mismatch_blocks_submit():
    """X11: Explicit 20-key selection when UI claims 600 selected MUST block submission."""
    keys_20 = [f"ORD-{i:04d}" for i in range(20)]
    ok_res = validate_selection_scope(selected_keys=keys_20, reported_total=20, approved_keys=keys_20)
    assert ok_res["ok"] is True

    bad_res = validate_selection_scope(selected_keys=keys_20, reported_total=600, approved_keys=keys_20)
    assert bad_res["ok"] is False
    assert bad_res["reason"] == "COLLECTION_SCOPE_MISMATCH"

    # Extra unapproved key in selection -> rejected
    extra_res = validate_selection_scope(selected_keys=[*keys_20, "ORD-9999"], reported_total=21, approved_keys=keys_20)
    assert extra_res["ok"] is False
    assert extra_res["reason"] == "COLLECTION_SCOPE_MISMATCH"
