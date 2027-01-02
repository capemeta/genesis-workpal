"""A-3 public admission, durable history and independent verification tests."""

import json
from pathlib import Path
import threading
from threading import Event
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
import httpx
import pytest

from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench import runtime_bridge
from jiuwenswarm.genesis_workbench.automation_dataset import AutomationDatasetStore
from jiuwenswarm.genesis_workbench.automation_flow import (
    AutomationRevisionRequest,
    apply_automation_revision,
    compile_teaching_note,
)
from jiuwenswarm.genesis_workbench.automation_runner import (
    RowLedger,
    UnifiedAutomationRunner,
    WriteContract,
    build_readonly_write_contract,
)
from jiuwenswarm.genesis_workbench.automation_safety import ConfirmationTokenStore, TrialEvidenceStore
from jiuwenswarm.genesis_workbench.callable_flows import (
    CallableFlowEntry,
    CallableFlowInput,
    CallableFlowProposalStore,
    CallableProposalBatchRunner,
    build_proposal_from_dataset,
)
from jiuwenswarm.genesis_workbench.datasets import save_dataset
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.skills_recorder import RecordedControlHint, Teaching, TeachingStep
from jiuwenswarm.genesis_workbench.task_drafts import DraftStore
from jiuwenswarm.genesis_workbench.task_planning import digest
from test_automation_a2 import NAMESPACE, ORIGIN, make_run, reseal


def setup_batch(tmp_path: Path, *, count=4, effect="confirmed"):
    runner, driver, args = make_run(tmp_path, "")
    document = args["document"]
    steps = document["revision"]["definition"]["steps"]
    steps[-1]["mutating"] = True
    steps[:] = [{"id": "rows", "op": "dataset.for_each", "body": list(steps), "key_column_ref": "ds_col_1",
                 "dataset_ref": "runtime_upload", "max_rows": 100}]
    document["catalog"]["dataset_columns"] = {"ds_col_1": {"header": "order"}}
    reseal(runner, args)
    runner.application_binding = {"owner": "A", "app_id": "app_orders"}
    runner.token_store = ConfirmationTokenStore(tmp_path, NAMESPACE)
    runner.evidence_store = TrialEvidenceStore(tmp_path, NAMESPACE)
    runner.dataset_store = AutomationDatasetStore(tmp_path, NAMESPACE)
    data = "order\n" + "".join(f"order-{idx}\n" for idx in range(count))
    args["dataset_id"] = runner.dataset_store.save_bytes(filename="orders.csv", raw_bytes=data.encode())["dataset_id"]
    args["sample_limit"] = 2
    saved = []
    original = driver.exec_step

    def dispatch(tab, payload):
        result = original(tab, payload)
        if payload["op"] == "browser.click" and not payload.get("dryRun"):
            saved.append(driver.current)
        return result

    def verify(request):
        phase = request["phase"]
        if phase == "before":
            driver.current = request["row"]["key"]
            status = "ready"
        elif phase == "resolve":
            status = "confirmed" if request["evidence_ref"] == "receipt" else "unknown"
        elif phase == "prior":
            status = "confirmed" if request["row"]["key"] in saved else "unknown"
        else:
            status = effect
        return {**request, "status": status, "proof": "receipt", "version": "v1"}

    driver.exec_step = dispatch
    definition = args["document"]["revision"]["flow_ref"]["definition_digest"]
    runner.write_contracts[("A", "app_orders", ORIGIN, definition)] = WriteContract("save-order", verify)
    return runner, args, saved


def approve(runner, args):
    return {**args, "confirmation_token": runner.preflight(**args)["confirmation_token"],
            "request_id": "req_a3_test_01"}


def test_a31_a32_sample_restart_and_full(tmp_path):
    runner, args, saved = setup_batch(tmp_path)
    sample = {**args, "execution_mode": "sample_trial"}
    with pytest.raises(WorkbenchError):
        runner.preflight(**sample)
    runner.execute(**{**args, "execution_mode": "dry_run"})
    request = approve(runner, sample)
    for change in ({"execution_mode": "execute"}, {"sample_limit": 3}, {"dataset_id": None}, {"inputs": {}}):
        with pytest.raises(WorkbenchError):
            runner.execute(**{**request, **change})
    assert saved == []
    trial = runner.execute(**request)
    assert trial["status"] == "completed"
    assert saved == ["order-0", "order-1"]
    cold = UnifiedAutomationRunner(driver=runner.driver, run_store=runner.run_store, field_rules=runner.field_rules,
                                   dataset_store=runner.dataset_store, evidence_store=runner.evidence_store)
    cold.application_binding = runner.application_binding
    cold.token_store = runner.token_store
    cold.write_contracts = runner.write_contracts
    assert cold.execute(**request)["run_id"] == trial["run_id"]
    full = cold.execute(**approve(cold, args))
    assert full["status"] == "completed"
    assert full["outcome_summary"]["prior_confirmed"] == full["outcome_summary"]["succeeded"] == 2
    assert saved == [f"order-{i}" for i in range(4)]


@pytest.mark.parametrize("fault", ["pending", "unknown"])
def test_unknown_stops_other_rows_and_requires_evidence(tmp_path, fault):
    runner, args, saved = setup_batch(tmp_path, effect=fault)
    runner.execute(**{**args, "execution_mode": "dry_run"})
    result = runner.execute(**approve(runner, args))
    assert result["status"] == "paused"
    assert result["outcome_summary"]["unknown_outcome"] == 1
    assert result["outcome_summary"]["not_started"] == 3
    assert saved == ["order-0"]
    with pytest.raises(WorkbenchError):
        runner.preflight(**args)
    resolve = dict(run_id=result["run_id"], namespace=NAMESPACE, row_key_hash=result["ledger_preview"][0]["row_key_hash"],
                   resolution="mark_succeeded")
    with pytest.raises(WorkbenchError):
        runner.resolve_unknown_row(**resolve, evidence_ref="guess")
    runner.resolve_unknown_row(**resolve, evidence_ref="receipt")
    with pytest.raises(WorkbenchError):
        runner.resolve_unknown_row(**resolve, evidence_ref="receipt")
    assert len(runner.preflight(**args)["approved_keys"]) == 3


def test_reopen_batch_uses_original_upload_and_rejects_changed_mapping(tmp_path):
    runner, args, saved = setup_batch(tmp_path, effect="unknown")
    args["draft_id"] = "wbd_" + "a" * 64
    meta = runner.dataset_store.get_meta(args["dataset_id"])
    args["dataset_binding"] = {
        "dataset_id": args["dataset_id"], "draft_id": args["draft_id"],
        "columns_digest": meta["columns_digest"], "column_indices": {"ds_col_1": 1},
        "key_column_index": 1,
    }
    runner.execute(**{**args, "execution_mode": "dry_run"})
    paused = runner.execute(**approve(runner, args))
    row = paused["ledger_preview"][0]
    runner.resolve_unknown_row(
        run_id=paused["run_id"], namespace=NAMESPACE, row_key_hash=row["row_key_hash"],
        expected_seq=row["seq"], resolution="mark_succeeded", evidence_ref="receipt",
    )
    resume = {**args, "resume_run_id": paused["run_id"]}
    with pytest.raises(WorkbenchError):
        runner.preflight(**{**resume, "sample_limit": 3})
    with pytest.raises(WorkbenchError):
        runner.preflight(**{**resume, "dataset_binding": {**args["dataset_binding"], "key_column_index": 2}})
    del resume["dataset_binding"], resume["dataset_id"]
    plan = runner.preflight(**resume)
    assert len(plan["approved_keys"]) == 3
    assert saved == ["order-0"]


def test_replay_after_dynamic_source_removed(tmp_path):
    runner, args, saved = setup_batch(tmp_path)
    args["draft_id"] = "wbd_" + "a" * 64
    meta = runner.dataset_store.get_meta(args["dataset_id"])
    args["dataset_binding"] = {
        "dataset_id": args["dataset_id"], "draft_id": args["draft_id"],
        "columns_digest": meta["columns_digest"], "column_indices": {"ds_col_1": 1},
        "key_column_index": 1,
    }
    runner.execute(**{**args, "execution_mode": "dry_run"})
    request = approve(runner, args)
    original = runner.execute(**request)
    runner.dataset_store._rows_path(args["dataset_id"]).unlink()
    assert runner.execute(**request)["run_id"] == original["run_id"]
    with pytest.raises(WorkbenchError):
        runner.execute(**{**request, "dataset_binding": {**args["dataset_binding"], "key_column_index": 2}})
    assert len(saved) == 4


def test_a31_replace_same_dataset(tmp_path):
    runner, args, saved = setup_batch(tmp_path)
    runner.execute(**{**args, "execution_mode": "dry_run"})
    request = approve(runner, args)
    path = runner.dataset_store._rows_path(args["dataset_id"])
    path.write_text(path.read_text().replace("order-0", "order-x"))
    with pytest.raises(WorkbenchError):
        runner.execute(**request)
    assert saved == []


@pytest.mark.parametrize("phase", ["dispatching", "final"])
def test_a29_failed_wal(tmp_path, monkeypatch, phase):
    runner, args, saved = setup_batch(tmp_path)
    runner.execute(**{**args, "execution_mode": "dry_run"})
    request = approve(runner, args)
    append = RowLedger.append

    def fail(self, record):
        if record["phase"] == phase:
            raise OSError("disk full")
        return append(self, record)

    monkeypatch.setattr(RowLedger, "append", fail)
    result = runner.execute(**request)
    assert result["status"] == "paused"
    assert len(saved) == int(phase == "final")
    assert runner.execute(**request)["replayed"]
    if phase == "final":
        assert result["outcome_summary"]["unknown_outcome"] == 1
        with pytest.raises(WorkbenchError):
            runner.preflight(**args)


def test_a24_cancel_after_first_field(tmp_path):
    runner, args, saved = setup_batch(tmp_path)
    runner.execute(**{**args, "execution_mode": "dry_run"})
    runner.cancel_event = Event()
    execute = runner.driver.exec_step

    def cancel(tab, payload):
        result = execute(tab, payload)
        if payload.get("fieldId") and not payload.get("dryRun"):
            runner.cancel_event.set()
        return result

    runner.driver.exec_step = cancel
    result = runner.execute(**approve(runner, args))
    assert result["status"] == "paused"
    assert runner.driver.writes == ["step_1"]
    assert not saved


def test_a31_missing_snapshot_blocks_replay_and_fresh_approval(tmp_path):
    runner, args, saved = setup_batch(tmp_path)
    runner.execute(**{**args, "execution_mode": "dry_run"})
    request = approve(runner, args)
    result = runner.execute(**request)
    (runner.run_store.base_dir / result["run_id"] / "state.json").unlink()
    replay = runner.execute(**request)
    assert replay["status"] == "paused" and replay["stop_reason"] == "ADMISSION_UNKNOWN"
    with pytest.raises(WorkbenchError):
        runner.preflight(**args)
    assert len(saved) == 4


def test_x03_mixed_outcomes_are_not_a_completed_batch(tmp_path):
    runner, args, saved = setup_batch(tmp_path, count=10)
    runner.execute(**{**args, "execution_mode": "dry_run"})
    key, contract = next(iter(runner.write_contracts.items()))

    def verify(request):
        result = contract.verify(request)
        if request["phase"] == "after" and len(saved) > 7:
            result["status"] = "rejected" if len(saved) < 10 else "pending"
        return result

    runner.write_contracts[key] = WriteContract(contract.action, verify)
    result = runner.execute(**approve(runner, args))
    assert result["status"] == "paused"
    summary = result["outcome_summary"]
    assert (summary["succeeded"], summary["failed"], summary["unknown_outcome"]) == (7, 2, 1)
    assert sum(summary.values()) == 10
    with pytest.raises(WorkbenchError):
        runner.preflight(**args)
    assert len(saved) == 10


def test_x04_multiple_commits_are_blocked_before_input(tmp_path):
    runner, args, saved = setup_batch(tmp_path)
    steps = args["document"]["revision"]["definition"]["steps"][0]["body"]
    steps.append({**steps[-1], "id": "second_submit"})
    reseal(runner, args)
    definition = args["document"]["revision"]["flow_ref"]["definition_digest"]
    runner.write_contracts[("A", "app_orders", ORIGIN, definition)] = next(iter(runner.write_contracts.values()))
    with pytest.raises(WorkbenchError):
        runner.preflight(**args)
    assert not runner.driver.writes and not saved


def test_a31_input_missing_mapping_truncation_duplicate_and_dataset_switch(tmp_path):
    runner, args, saved = setup_batch(tmp_path)
    runner.execute(**{**args, "execution_mode": "dry_run"})

    # 1. Missing required runtime input
    with pytest.raises(WorkbenchError) as exc_in:
        runner.preflight(**{**args, "inputs": {}})
    assert exc_in.value.code == "WORKBENCH_INPUT_MISSING"

    # 2. Truncated dataset rejected at preflight
    trunc_ds = runner.dataset_store.save_bytes(
        filename="trunc.csv", raw_bytes=b"order\norder-0\norder-1\norder-2\n", max_rows=2,
    )
    assert trunc_ds["truncated"] is True
    with pytest.raises(WorkbenchError):
        runner.preflight(**{**args, "dataset_id": trunc_ds["dataset_id"]})

    # 3. Duplicate business keys rejected at preflight
    dup_ds = runner.dataset_store.save_bytes(filename="dup.csv", raw_bytes=b"order\norder-0\norder-0\n")
    with pytest.raises(WorkbenchError):
        runner.preflight(**{**args, "dataset_id": dup_ds["dataset_id"]})

    # 4. Missing column mapping rejected at preflight
    bad_map_doc = args["document"]
    orig_binding = dict(bad_map_doc["revision"]["definition"]["steps"][0]["body"][0]["value_binding"])
    bad_map_doc["revision"]["definition"]["steps"][0]["body"][0]["value_binding"] = {
        "source": "row_field", "ref": "missing_col_ref",
    }
    from jiuwenswarm.genesis_workbench.flow_contract import FlowError
    with pytest.raises(FlowError, match="unbound_row_field"):
        reseal(runner, args)

    # Restore valid binding and verify dataset swap after approval is blocked
    bad_map_doc["revision"]["definition"]["steps"][0]["body"][0]["value_binding"] = orig_binding
    reseal(runner, args)
    defn = args["document"]["revision"]["flow_ref"]["definition_digest"]
    runner.write_contracts[("A", "app_orders", ORIGIN, defn)] = next(iter(runner.write_contracts.values()))
    runner.execute(**{**args, "execution_mode": "dry_run"})
    req = approve(runner, args)
    other_ds = runner.dataset_store.save_bytes(filename="other.csv", raw_bytes=b"order\norder-9\n")
    with pytest.raises(WorkbenchError):
        runner.execute(**{**req, "dataset_id": other_ds["dataset_id"]})
    assert saved == []


def test_a31_concurrent_same_ticket_and_busy_leaves_ticket_unconsumed(tmp_path):
    runner, args, saved = setup_batch(tmp_path, count=2)
    runner.execute(**{**args, "execution_mode": "dry_run"})
    req = approve(runner, args)

    # 1. External writer lock busy -> rejected without consuming the confirmation token
    identity = '["A", "app_orders"]'
    with runner.run_store.claim_workbench_writer(identity):
        with pytest.raises(WorkbenchError) as busy_exc:
            runner.execute(**req)
        assert busy_exc.value.code == "WORKBENCH_RUN_BUSY"
    assert saved == []

    # 2. Same ticket under concurrent threads:
    #    - same request_id replays the original run without dispatching twice
    #    - different request_id is rejected as WORKBENCH_CONFIRMATION_CONSUMED
    entered = Event()
    release = Event()
    orig_exec = runner.driver.exec_step

    def slow_exec(tab, payload):
        if payload.get("op") == "browser.click" and not payload.get("dryRun") and not entered.is_set():
            entered.set()
            release.wait(timeout=3.0)
        return orig_exec(tab, payload)

    runner.driver.exec_step = slow_exec
    first_out: dict[str, Any] = {}
    second_out: dict[str, Any] = {}
    third_err: list[str] = []

    def worker_one():
        first_out["res"] = runner.execute(**req)

    def worker_two():
        assert entered.wait(timeout=3.0)
        second_out["res"] = runner.execute(**req)
        try:
            runner.execute(**{**req, "request_id": "req_a3_other_99"})
        except WorkbenchError as exc:
            third_err.append(exc.code)
        finally:
            release.set()

    t1 = threading.Thread(target=worker_one)
    t2 = threading.Thread(target=worker_two)
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert second_out["res"]["replayed"] is True
    assert second_out["res"]["run_id"] == first_out["res"]["run_id"]
    assert third_err == ["WORKBENCH_CONFIRMATION_CONSUMED"]
    assert first_out["res"]["status"] == "completed"
    assert saved == ["order-0", "order-1"]
    replay = runner.execute(**req)
    assert replay["replayed"] is True and replay["run_id"] == first_out["res"]["run_id"]
    assert saved == ["order-0", "order-1"]


def test_a31_cross_namespace_history_revision_and_tenant_isolation(tmp_path):
    runner, args, saved = setup_batch(tmp_path, count=4)
    runner.execute(**{**args, "execution_mode": "dry_run"})
    sample = {**args, "execution_mode": "sample_trial"}
    trial = runner.execute(**approve(runner, sample))
    assert trial["status"] == "completed"
    assert saved == ["order-0", "order-1"]

    # Same owner + app_id under a DIFFERENT namespace (e.g. different agent) sees prior_confirmed=2
    ns2 = "d" * 64
    doc2 = args["document"]
    doc2["revision"]["flow_ref"]["namespace"] = ns2
    reseal_doc = dict(doc2)
    from jiuwenswarm.genesis_workbench.automation_flow import _seal_automation_revision
    _seal_automation_revision(reseal_doc, namespace=ns2, task_id="task_1", next_revision=2)
    def2 = reseal_doc["revision"]["flow_ref"]["definition_digest"]
    field_ids = [
        s["id"] for s in reseal_doc["revision"]["definition"]["steps"][0]["body"]
        if s.get("op") in {"browser.fill", "browser.select", "browser.check"}
    ]
    runner2 = UnifiedAutomationRunner(
        driver=runner.driver,
        run_store=runner.run_store,
        field_rules={(ns2, ORIGIN, def2, fid): {"effect": "local"} for fid in field_ids},
        dataset_store=AutomationDatasetStore(tmp_path, ns2),
        evidence_store=TrialEvidenceStore(tmp_path, ns2),
        sleep_fn=lambda _: None,
    )
    runner2.application_binding = {"owner": "A", "app_id": "app_orders"}
    runner2.token_store = ConfirmationTokenStore(tmp_path, ns2)
    runner2.write_contracts[("A", "app_orders", ORIGIN, def2)] = next(iter(runner.write_contracts.values()))
    ds2 = runner2.dataset_store.save_bytes(
        filename="orders.csv", raw_bytes=b"order\norder-0\norder-1\norder-2\norder-3\n",
    )["dataset_id"]
    args2 = {**args, "document": reseal_doc, "namespace": ns2, "dataset_id": ds2}
    runner2.execute(**{**args2, "execution_mode": "dry_run"})
    pre2 = runner2.preflight(**args2)
    assert pre2["prior_confirmed"] == 2
    assert len(pre2["approved_keys"]) == 2

    # Missing snapshot in namespace 1 blocks fresh preflight in namespace 2 (same identity)
    (runner.run_store.base_dir / trial["run_id"] / "state.json").unlink()
    with pytest.raises(WorkbenchError) as cross_exc:
        runner2.preflight(**args2)
    assert cross_exc.value.code == "WORKBENCH_RESUME_MISMATCH"

    # Different owner (tenant B) is completely isolated and unaffected
    ns_b = "b" * 64
    doc_b = dict(reseal_doc)
    _seal_automation_revision(doc_b, namespace=ns_b, task_id="task_1", next_revision=3)
    def_b = doc_b["revision"]["flow_ref"]["definition_digest"]
    runner_b = UnifiedAutomationRunner(
        driver=runner.driver,
        run_store=runner.run_store,
        field_rules={(ns_b, ORIGIN, def_b, fid): {"effect": "local"} for fid in field_ids},
        dataset_store=AutomationDatasetStore(tmp_path, ns_b),
        evidence_store=TrialEvidenceStore(tmp_path, ns_b),
        sleep_fn=lambda _: None,
    )
    runner_b.application_binding = {"owner": "B", "app_id": "app_orders"}
    runner_b.token_store = ConfirmationTokenStore(tmp_path, ns_b)
    runner_b.write_contracts[("B", "app_orders", ORIGIN, def_b)] = next(iter(runner.write_contracts.values()))
    ds_b = runner_b.dataset_store.save_bytes(filename="orders.csv", raw_bytes=b"order\norder-0\n")["dataset_id"]
    args_b = {**args, "document": doc_b, "namespace": ns_b, "dataset_id": ds_b}
    runner_b.execute(**{**args_b, "execution_mode": "dry_run"})
    pre_b = runner_b.preflight(**args_b)
    assert pre_b["prior_confirmed"] == 0 and len(pre_b["approved_keys"]) == 1


def test_a35_corrupted_ledger_missing_step_retry_grant_and_crash_after_consume(tmp_path):
    runner, args, saved = setup_batch(tmp_path, count=2, effect="pending")
    runner.execute(**{**args, "execution_mode": "dry_run"})
    first = runner.execute(**approve(runner, args))
    assert first["status"] == "paused"
    assert first["outcome_summary"]["unknown_outcome"] == 1
    row0_hash = first["ledger_preview"][0]["row_key_hash"]

    # Switch contract so resolve returns rejected (proving business never saved) -> retry_once allowed
    orig_contract = next(iter(runner.write_contracts.values()))
    key_tuple = next(iter(runner.write_contracts.keys()))
    state_flags = {"after_status": "pending"}

    def verify_v2(request):
        if request["phase"] == "resolve":
            status = "rejected" if request["evidence_ref"] == "not_saved_proof" else "unknown"
            return {**request, "status": status, "proof": "not_saved_proof", "version": "v1"}
        if request["phase"] == "after":
            return {**request, "status": state_flags["after_status"], "proof": "receipt", "version": "v2"}
        return orig_contract.verify(request)

    runner.write_contracts[key_tuple] = WriteContract(orig_contract.action, verify_v2)

    # Concurrent double resolution -> only one succeeds
    res_results: list[dict[str, Any]] = []
    res_errors: list[str] = []

    def do_resolve():
        try:
            res_results.append(
                runner.resolve_unknown_row(
                    run_id=first["run_id"],
                    namespace=NAMESPACE,
                    row_key_hash=row0_hash,
                    resolution="retry_once",
                    evidence_ref="not_saved_proof",
                )
            )
        except WorkbenchError as exc:
            res_errors.append(exc.code)

    t1 = threading.Thread(target=do_resolve)
    t2 = threading.Thread(target=do_resolve)
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    assert len(res_results) == 1 and len(res_errors) == 1
    grant_id = res_results[0]["retry_grant_id"]
    assert grant_id and grant_id.startswith("grant_")

    # Resume consumes grant_id and then crashes during dispatch -> dangling dispatching -> unknown_outcome
    resume_args = {**args, "resume_run_id": first["run_id"]}
    resume_req = {
        **resume_args,
        "confirmation_token": runner.preflight(**resume_args)["confirmation_token"],
        "request_id": "req_a35_resume_01",
    }
    orig_exec = runner.driver.exec_step

    def crash_on_click(tab, payload):
        if payload.get("op") == "browser.click" and not payload.get("dryRun"):
            raise RuntimeError("process killed right after dispatch")
        return orig_exec(tab, payload)

    runner.driver.exec_step = crash_on_click
    crashed = runner.execute(**resume_req)
    assert crashed["status"] == "paused"
    assert crashed["outcome_summary"]["unknown_outcome"] == 1
    ledger = RowLedger(runner.run_store.base_dir / first["run_id"] / "ledger.jsonl", recover_dangling=False)
    assert any(e.get("consumed_retry_grant_id") == grant_id for e in ledger.entries)

    # Cannot reuse the consumed grant or bypass unknown_outcome via fresh preflight
    with pytest.raises(WorkbenchError):
        runner.preflight(**args)
    with pytest.raises(WorkbenchError):
        runner.preflight(**resume_args)

    # Corrupted ledger and missing step_id both block loading
    corrupt_path = tmp_path / "corrupt_ledger.jsonl"
    corrupt_path.write_text("{not-json\n", encoding="utf-8")
    with pytest.raises(WorkbenchError):
        RowLedger(corrupt_path, recover_dangling=False)

    missing_step_path = tmp_path / "missing_step.jsonl"
    missing_step_path.write_text('{"seq":1,"row_key_hash":"hmac:' + "0" * 32 + '","phase":"final"}\n', encoding="utf-8")
    with pytest.raises(WorkbenchError):
        RowLedger(missing_step_path, recover_dangling=False)


def test_a10_crash_dangling_dispatching_restart_twice_and_resume_counts(tmp_path):
    runner, args, saved = setup_batch(tmp_path, count=4)
    runner.execute(**{**args, "execution_mode": "dry_run"})
    req = approve(runner, args)

    # Simulate crash after 2 succeeded and row-2 left in dangling dispatching
    orig_exec = runner.driver.exec_step

    def crash_on_third(tab, payload):
        if payload.get("op") == "browser.click" and not payload.get("dryRun") and len(saved) == 2:
            raise OSError("power lost")
        return orig_exec(tab, payload)

    runner.driver.exec_step = crash_on_third
    first = runner.execute(**req)
    assert first["status"] == "paused"
    assert first["outcome_summary"]["succeeded"] == 2
    assert first["outcome_summary"]["unknown_outcome"] == 1
    assert first["outcome_summary"]["not_started"] == 1
    assert len(saved) == 2

    # Two cold restarts cannot dispatch again while unknown_outcome remains
    for _ in range(2):
        with pytest.raises(WorkbenchError):
            runner.preflight(**{**args, "resume_run_id": first["run_id"]})
        with pytest.raises(WorkbenchError):
            runner.preflight(**args)
    assert len(saved) == 2

    # Resolve row-2 as confirmed with evidence, then resume SAME run_id -> prior_confirmed=0, succeeded=4!
    unknown_row = next(r for r in first["ledger_preview"] if r["outcome"] == "unknown_outcome")
    runner.resolve_unknown_row(
        run_id=first["run_id"],
        namespace=NAMESPACE,
        row_key_hash=unknown_row["row_key_hash"],
        resolution="mark_succeeded",
        evidence_ref="receipt",
    )
    runner.driver.exec_step = orig_exec
    resume_args = {**args, "resume_run_id": first["run_id"]}
    pre = runner.preflight(**resume_args)
    assert pre["prior_confirmed"] == 0
    assert len(pre["approved_keys"]) == 1  # only order-3 remains
    resumed = runner.execute(**{
        **resume_args,
        "confirmation_token": pre["confirmation_token"],
        "request_id": "req_a10_resume_02",
    })
    assert resumed["status"] == "completed"
    assert resumed["outcome_summary"]["prior_confirmed"] == 0
    assert resumed["outcome_summary"]["succeeded"] == 4
    assert resumed["outcome_summary"]["unknown_outcome"] == 0
    assert resumed["outcome_summary"]["not_started"] == 0
    assert saved == ["order-0", "order-1", "order-3"]


def test_a21_authorized_autosave_wal_and_disconnect_recovery(tmp_path):
    runner, driver, args = make_run(tmp_path, "")
    document = args["document"]
    # Build a single-field autosave flow (no submit button)
    field_step = document["revision"]["definition"]["steps"][0]
    wait_step = {
        "id": "step_after_save",
        "op": "browser.wait_for",
        "target_ref": field_step["target_ref"],
        "until": "visible",
        "timeout_ms": 500,
    }
    document["revision"]["definition"]["steps"] = [{
        "id": "rows",
        "op": "dataset.for_each",
        "body": [field_step, wait_step],
        "key_column_ref": "ds_col_1",
        "dataset_ref": "runtime_upload",
        "max_rows": 100,
    }]
    document["catalog"]["dataset_columns"] = {"ds_col_1": {"header": "order"}}
    reseal(runner, args)
    runner.application_binding = {"owner": "A", "app_id": "app_orders"}
    runner.token_store = ConfirmationTokenStore(tmp_path, NAMESPACE)
    runner.evidence_store = TrialEvidenceStore(tmp_path, NAMESPACE)
    runner.dataset_store = AutomationDatasetStore(tmp_path, NAMESPACE)
    ds_id = runner.dataset_store.save_bytes(filename="auto.csv", raw_bytes=b"order\nauto-0\nauto-1\n")["dataset_id"]
    args["dataset_id"] = ds_id
    args["sample_limit"] = 2

    saved_autosave: dict[str, dict[str, Any]] = {}
    definition = args["document"]["revision"]["flow_ref"]["definition_digest"]

    def query_record(request):
        key = (request.get("row") or {}).get("key") or "auto-0"
        rec = saved_autosave.get(key)
        if rec:
            return {
                "business_id": key,
                "org_id": "org-a",
                "state": rec["state"],
                "version": rec["version"],
                "proof": rec["proof"],
                "operation_id": request.get("operation_id"),
                "value_digest": request.get("value"),
            }
        return {"business_id": key, "org_id": "org-a", "state": "draft", "version": "v1", "proof": "p0"}

    runner.write_contracts[("A", "app_orders", ORIGIN, definition)] = build_readonly_write_contract(
        action="autosave-order",
        query_record=query_record,
        ready_states=frozenset({"draft"}),
        target_states=frozenset({"saved"}),
        expected_org="org-a",
    )

    # 1. Unauthorized autosave (missing autosaveAuthorized=True) -> rejected before any input!
    runner.field_rules = {(NAMESPACE, ORIGIN, definition, "step_1"): {"effect": "autosave"}}
    runner.execute(**{**args, "execution_mode": "dry_run"})
    with pytest.raises(WorkbenchError):
        runner.preflight(**args)
    assert driver.writes == []

    # 2. Authorized autosave: WAL dispatching written before input; disconnect on wait_for -> unknown_outcome
    runner.field_rules = {
        (NAMESPACE, ORIGIN, definition, "step_1"): {"effect": "autosave", "autosaveAuthorized": True},
    }
    orig_exec = driver.exec_step
    tracked_flags: list[bool] = []

    def autosave_exec(tab, payload):
        if payload.get("op") == "browser.fill" and not payload.get("dryRun"):
            tracked_flags.append(bool(payload.get("autosaveTracked")))
            return orig_exec(tab, payload)
        if payload.get("op") == "browser.wait_for":
            return {"ok": False, "status": "not_found"}
        return orig_exec(tab, payload)

    driver.exec_step = autosave_exec
    req = approve(runner, args)
    paused = runner.execute(**req)
    assert tracked_flags == [True]
    assert paused["status"] == "paused"
    assert paused["outcome_summary"]["unknown_outcome"] == 1
    assert paused["outcome_summary"]["not_started"] == 1
    # Restart cannot refill while unknown_outcome is unresolved
    with pytest.raises(WorkbenchError):
        runner.preflight(**args)
    assert len(driver.writes) == 1


def test_a29_diagnostic_failure_and_checkpoint_failure(tmp_path, monkeypatch):
    runner, args, saved = setup_batch(tmp_path, count=2)
    runner.execute(**{**args, "execution_mode": "dry_run"})

    # 1. Diagnostic hook raising exception must NOT alter verified business completion
    def broken_diag(_payload):
        raise RuntimeError("diag sink crashed")

    runner.diagnostic_hook = broken_diag
    res = runner.execute(**approve(runner, args))
    assert res["status"] == "completed"
    assert res["outcome_summary"]["succeeded"] == 2
    assert saved == ["order-0", "order-1"]

    # 2. Final checkpoint save failure returns paused + CHECKPOINT_FAILED without recording trial evidence
    runner2, args2, saved2 = setup_batch(tmp_path / "cp", count=1)
    runner2.execute(**{**args2, "execution_mode": "dry_run"})
    orig_save = runner2.run_store.save_state
    call_count = {"n": 0}

    def fail_final_save(run_id, state):
        call_count["n"] += 1
        if state.get("status") == "completed":
            raise OSError("checkpoint disk full")
        return orig_save(run_id, state)

    monkeypatch.setattr(runner2.run_store, "save_state", fail_final_save)
    sample_args = {**args2, "execution_mode": "sample_trial"}
    cp_res = runner2.execute(**approve(runner2, sample_args))
    assert cp_res["status"] == "paused"
    assert cp_res["stop_reason"] == "CHECKPOINT_FAILED"
    ev = runner2.evidence_store.get(args2["document"]["revision"]["flow_ref"]["definition_digest"])
    assert ev["sample_trial_count"] == 0


def test_a07_a08_table_loop_scan_error_false_empty_assert_fail_and_no_failed_reselect(tmp_path):
    ns = NAMESPACE
    teaching = Teaching(
        version=3,
        page_path="/orders",
        controls={
            "c_1_1": RecordedControlHint(tag="button", role="button", accessibleName="提交", testId="btn-submit"),
        },
        steps=[TeachingStep(kind="click", frame=1, frame_origin="main", control=1, control_ref="c_1_1")],
        gaps=[],
    )
    _, doc = compile_teaching_note(
        name="表格提交", teaching=teaching, source_draft_id="wbd_" + "1" * 64, namespace=ns, app_id="app_orders",
    )
    doc = apply_automation_revision(
        doc,
        AutomationRevisionRequest(
            app_id="app_orders", agent_id="default-general", mode="guided_auto",
            expected_edit_version="0" * 64, action="upgrade_batch",
            payload={
                "filter_header": "状态", "filter_comparator": "eq", "filter_value": "待提交",
                "key_header": "单号", "pagination_mode": "current_page", "handle_confirm_dialog": False,
            },
        ),
        ns,
    )
    definition = doc["revision"]["flow_ref"]["definition_digest"]
    loop_step = doc["revision"]["definition"]["steps"][0]
    key_col = loop_step["key_column_refs"][0]
    filter_col = next(c for c in loop_step["column_refs"] if c != key_col)

    class TableFaultDriver:
        def __init__(self, mode: str) -> None:
            self.mode = mode
            self.rows = [
                {"domIndex": 0, "rawKey": "ORD-1", "cells": {filter_col: "待提交", key_col: "ORD-1"},
                 "recordVersion": "v1", "tableInstance": "t1", "cellMissing": []},
                {"domIndex": 1, "rawKey": "ORD-2", "cells": {filter_col: "待提交", key_col: "ORD-2"},
                 "recordVersion": "v1", "tableInstance": "t1", "cellMissing": []},
            ]
            self.clicks: list[str] = []

        def scan_table(self, _tab, payload):
            if payload.get("highlightPlan"):
                return {"ok": True}
            # Distinguish post-assert verify scan (no nextStrategies key) from main loop scan
            is_verify = "nextStrategies" not in payload
            if is_verify and self.clicks:
                if self.mode == "layout_changed":
                    return {"ok": False, "status": "scope_ambiguous", "rows": []}
                if self.mode == "scan_error":
                    return {"ok": False, "status": "table_missing"}
                if self.mode == "false_empty":
                    return {"ok": True, "rows": [], "rowCount": 0, "tableInstance": "t1", "duplicateKeysDetected": False}
                if self.mode == "assert_fail":
                    return {"ok": True, "rows": list(self.rows), "rowCount": len(self.rows),
                            "tableInstance": "t1", "duplicateKeysDetected": False}
            return {"ok": True, "rows": list(self.rows), "rowCount": len(self.rows),
                    "tableInstance": "t1", "duplicateKeysDetected": False, "nextButtonState": "disabled"}

        def exec_step(self, _tab, payload):
            if payload.get("dryRun"):
                return {"ok": True, "status": "dry_run_matched"}
            key = (payload.get("withinRow") or {}).get("expectedKeyParts", [""])[0]
            self.clicks.append(key)
            return {"ok": True, "status": "applied"}

        def set_mask(self, _tab, _payload):
            return {"ok": True}

        def observe_candidates(self, _tab, _payload):
            return {"ok": True, "candidates": []}

    # 1. Business rejected on ORD-1 with skip_and_record -> ORD-1 is NEVER re-selected on rescan, ORD-2 succeeds!
    drv = TableFaultDriver("normal")
    runner = UnifiedAutomationRunner(
        driver=drv,
        run_store=RunStateStore(tmp_path / "tbl_reject"),
        evidence_store=TrialEvidenceStore(tmp_path / "tbl_reject", ns),
        sleep_fn=lambda _: None,
    )
    runner.application_binding = {"owner": "A", "app_id": "app_orders"}
    runner.token_store = ConfirmationTokenStore(tmp_path / "tbl_reject", ns)
    committed: set[str] = set()

    def tbl_verify(request):
        rk = (request.get("row") or {}).get("key")
        phase = request["phase"]
        if phase == "before":
            return {**request, "status": "ready", "proof": "p0", "version": "v1"}
        if phase == "after":
            if rk == "ORD-1":
                return {**request, "status": "rejected", "proof": "rej-1", "version": "v1"}
            committed.add(rk)
            return {**request, "status": "confirmed", "proof": f"ok-{rk}", "version": "v2"}
        return {**request, "status": "unknown", "proof": "", "version": ""}

    runner.write_contracts[("A", "app_orders", ORIGIN, definition)] = WriteContract("submit", tbl_verify)
    base_args = {
        "document": doc, "namespace": ns, "tab_id": "tab_1", "expected_origin": ORIGIN,
        "inputs": {}, "execution_mode": "execute", "sample_limit": 2, "dataset_id": None,
    }
    runner.execute(**{**base_args, "execution_mode": "dry_run"})
    out = runner.execute(**approve(runner, base_args))
    assert out["status"] == "failed"
    assert out["outcome_summary"]["failed"] == 1
    assert out["outcome_summary"]["succeeded"] == 1
    assert drv.clicks == ["ORD-1", "ORD-2"]  # ORD-1 was NEVER re-selected!

    # 2. Scan error / false empty / post_assert fail without confirmed business proof -> unknown_outcome & paused
    for fault_mode in ("scan_error", "false_empty", "assert_fail", "layout_changed"):
        f_drv = TableFaultDriver(fault_mode)
        f_runner = UnifiedAutomationRunner(
            driver=f_drv,
            run_store=RunStateStore(tmp_path / f"tbl_{fault_mode}"),
            evidence_store=TrialEvidenceStore(tmp_path / f"tbl_{fault_mode}", ns),
            sleep_fn=lambda _: None,
        )
        f_runner.application_binding = {"owner": "A", "app_id": "app_orders"}
        f_runner.token_store = ConfirmationTokenStore(tmp_path / f"tbl_{fault_mode}", ns)
        f_runner.write_contracts[("A", "app_orders", ORIGIN, definition)] = WriteContract(
            "submit",
            lambda r: {**r, "status": "ready" if r["phase"] == "before" else "unknown", "proof": "p", "version": "v1"},
        )
        f_runner.execute(**{**base_args, "execution_mode": "dry_run"})
        f_res = f_runner.execute(**approve(f_runner, base_args))
        assert f_res["status"] == "paused"
        assert f_res["outcome_summary"]["unknown_outcome"] == 1
        assert f_res["outcome_summary"]["succeeded"] == 0
        assert f_drv.clicks == ["ORD-1"]


async def test_a3_http_readonly_contract_permission_origin_and_readonly_single_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    allowed_origin = "https://orders.local"
    owner_state = {"owner": "op-a3", "design": True, "origins": [allowed_origin]}
    exec_contracts: dict[tuple[str, str, str, str], WriteContract] = {}
    exec_field_rules: dict[tuple[str, str, str, str], dict[str, Any]] = {}

    fake_execution = SimpleNamespace(
        owner=lambda: owner_state["owner"],
        draft_binding=lambda app_id, agent_id, mode, allow_cached_catalog=False: {
            "owner": owner_state["owner"], "app_id": app_id, "agent_id": agent_id,
            "mode": mode, "policy_digest": "f" * 64,
        },
        task_access=lambda _owner: {"design": owner_state["design"], "favorite": True},
        origins_for=lambda _app_id, _agent: list(owner_state["origins"]),
        agent_for=lambda _agent_id: SimpleNamespace(skills=[], tool_allowlist=[]),
        flow_entries={},
        skills_dir=tmp_path / "skills",
        automation_write_contracts=exec_contracts,
        automation_field_rules=exec_field_rules,
    )
    fake_bridge = SimpleNamespace(execution=fake_execution, _resolve_skills_dir=lambda: tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "get_workbench_runtime_bridge", lambda: fake_bridge)

    run_store = RunStateStore(tmp_path / "http_runs")
    business_db: dict[str, dict[str, Any]] = {
        f"ORD-{i}": {"business_id": f"ORD-{i}", "org_id": "org-1", "state": "open", "version": "v1", "proof": f"init-{i}"}
        for i in range(4)
    }
    driver_state = {"current": "", "dispatches": [], "mask_calls": []}

    class HttpBridgeDriver:
        def scan_table(self, _tab, _payload):
            return {"ok": True, "rows": [], "duplicateKeysDetected": False}

        def set_mask(self, _tab, payload):
            driver_state["mask_calls"].append(payload)
            return {"ok": True}

        def observe_candidates(self, _tab, _payload):
            return {"ok": True, "candidates": []}

        def exec_step(self, _tab, payload):
            op = payload.get("op")
            if op == "browser.wait_for":
                return {"ok": True, "status": "applied", "observed": {"matchCount": 1}}
            if op == "data.extract_fields":
                fields = payload.get("fields") or []
                extracted_map = {str(f.get("alias") or "order_no"): "ORD-0" for f in fields} or {"order_no": "ORD-0"}
                return {
                    "ok": True,
                    "status": "applied",
                    "observed": {
                        "extracted": extracted_map,
                        "effect": "read", "dispatch": "not_dispatched",
                        "readTargets": {key: "target-" + key for key in extracted_map},
                        "missing": [],
                        "missingReasons": {},
                        **({"actionCorrelationId": payload["actionCorrelationId"]} if payload.get("actionCorrelationId") else {}),
                    },
                }
            if op == "browser.fill":
                if payload.get("preflight"):
                    return {"ok": True, "status": "field_ready", "observed": {"dispatch": "not_dispatched"}}
                if payload.get("dryRun"):
                    return {"ok": True, "status": "dry_run_matched"}
                return {"ok": True, "status": "applied", "observed": {"verification": "confirmed", "dispatch": "dispatched"}}
            if op == "browser.click":
                if payload.get("dryRun"):
                    return {"ok": True, "status": "dry_run_matched"}
                k = driver_state["current"]
                driver_state["dispatches"].append(k)
                business_db[k].update({"state": "submitted", "version": "v2", "proof": f"rcpt-{k}"})
                return {"ok": True, "status": "applied", "observed": {"fieldsVerified": True}}
            return {"ok": True, "status": "applied"}

    drv = HttpBridgeDriver()
    monkeypatch.setattr(
        runtime_bridge,
        "UnifiedAutomationRunner",
        lambda: UnifiedAutomationRunner(driver=drv, run_store=run_store, sleep_fn=lambda _: None),
    )
    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)
    headers = {"Origin": "http://127.0.0.1:5173", "Host": "127.0.0.1:5173"}
    ctx = {"app_id": "app_orders", "agent_id": "default-general", "mode": "guided_auto"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:5173") as client:
        scope_hash = (await client.get("/api/v1/genesis/workbench/task-drafts", params=ctx)).json()["scope"]

        # Create form draft + dataset batch
        note = (await client.post(
            "/api/v1/genesis/workbench/task-drafts/teaching", headers=headers,
            json={
                **ctx, "scope": scope_hash, "name": "订单提交", "read_only": False, "version": 3,
                "controls": {
                    "c_1_1": {"tag": "input", "role": "textbox", "labelText": "单号", "testId": "in-no"},
                    "c_1_2": {"tag": "button", "role": "button", "accessibleName": "提交", "testId": "btn-ok"},
                },
                "steps": [
                    {"kind": "input", "frame": 1, "frame_origin": "main", "control": 1, "control_ref": "c_1_1"},
                    {"kind": "click", "frame": 1, "frame_origin": "main", "control": 2, "control_ref": "c_1_2"},
                ],
                "gaps": [],
            },
        )).json()
        draft = (await client.post(
            f"/api/v1/genesis/workbench/task-drafts/teaching/{note['draft_id']}/compile", headers=headers,
            json={**ctx, "compile_mode": "direct"},
        )).json()
        import base64
        ds = (await client.post(
            "/api/v1/genesis/workbench/task-drafts/automation/datasets/upload", headers=headers,
            json={**ctx, "filename": "ord.csv", "content_base64": base64.b64encode(b"order\nORD-0\nORD-1\nORD-2\nORD-3\n").decode()},
        )).json()
        batch_draft = (await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft['draft_id']}/revise", headers=headers,
            json={
                **ctx, "expected_edit_version": draft["edit_version"], "action": "upgrade_dataset_batch",
                "payload": {"dataset_id": ds["dataset_id"], "dataset_filename": "ord.csv",
                            "field_mapping": {"step_1": "order"}, "key_header": "order", "max_rows": 100},
            },
        )).json()
        draft_id = batch_draft["draft_id"]
        def_digest = batch_draft["flow_ref"]["definition_digest"]

        # Register real read-only verifier via build_readonly_write_contract
        def query_order(request):
            key = (request.get("row") or {}).get("key")
            if request["phase"] == "before" and key:
                driver_state["current"] = key
            rec = business_db.get(key or "")
            if not rec:
                return None
            return {**rec, "operation_id": request.get("operation_id"), "value_digest": request.get("value")}

        exec_contracts[("op-a3", "app_orders", allowed_origin, def_digest)] = build_readonly_write_contract(
            action="submit-order",
            query_record=query_order,
            ready_states=frozenset({"open"}),
            target_states=frozenset({"submitted"}),
            expected_org="org-1",
        )
        exec_field_rules[(scope_hash, allowed_origin, def_digest, "step_1")] = {"effect": "local"}

        # Dry run records trial evidence
        dry = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/run", headers=headers,
            json={**ctx, "tab_id": "tab_1", "expected_origin": allowed_origin, "execution_mode": "dry_run",
                  "dataset_id": ds["dataset_id"]},
        )
        assert dry.status_code == 200

        # Guard 1: read_only mode is blocked on preflight & write run even with design permission
        ro_pre = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/preflight", headers=headers,
            json={**ctx, "mode": "read_only", "tab_id": "tab_1", "expected_origin": allowed_origin,
                  "execution_mode": "sample_trial", "sample_limit": 2, "dataset_id": ds["dataset_id"]},
        )
        assert ro_pre.status_code == 403 and ro_pre.json()["error"]["code"] == "READ_ONLY_POLICY_BLOCKED"

        # Guard 2: spoofed / unauthorized origin is rejected by server
        bad_origin_pre = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/preflight", headers=headers,
            json={**ctx, "tab_id": "tab_1", "expected_origin": "https://evil.local",
                  "execution_mode": "sample_trial", "sample_limit": 2, "dataset_id": ds["dataset_id"]},
        )
        assert bad_origin_pre.status_code == 403 and bad_origin_pre.json()["error"]["code"] == "WORKBENCH_ORIGIN_MISMATCH"

        # Guard 2b: empty server-configured origins list also fails closed on write preflight
        saved_origins = list(owner_state["origins"])
        owner_state["origins"] = []
        empty_origin_pre = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/preflight", headers=headers,
            json={**ctx, "tab_id": "tab_1", "expected_origin": allowed_origin,
                  "execution_mode": "sample_trial", "sample_limit": 2, "dataset_id": ds["dataset_id"]},
        )
        assert empty_origin_pre.status_code == 403 and empty_origin_pre.json()["error"]["code"] == "WORKBENCH_ORIGIN_MISMATCH"
        owner_state["origins"] = saved_origins

        # Full authorized HTTP trial (2) + execute (remaining 2) -> all 4 submitted once
        pre_trial = (await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/preflight", headers=headers,
            json={**ctx, "tab_id": "tab_1", "expected_origin": allowed_origin,
                  "execution_mode": "sample_trial", "sample_limit": 2, "dataset_id": ds["dataset_id"]},
        )).json()
        assert pre_trial["total"] == 4 and pre_trial["prior_confirmed"] == 0 and len(pre_trial["approved_keys"]) == 2
        trial_res = (await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/run", headers=headers,
            json={**ctx, "tab_id": "tab_1", "expected_origin": allowed_origin, "execution_mode": "sample_trial",
                  "sample_limit": 2, "dataset_id": ds["dataset_id"], "confirm_write_batch": True,
                  "confirmation_token": pre_trial["confirmation_token"], "request_id": "req_http_trial_01"},
        )).json()
        assert trial_res["status"] == "completed" and driver_state["dispatches"] == ["ORD-0", "ORD-1"]

        pre_full = (await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/preflight", headers=headers,
            json={**ctx, "tab_id": "tab_1", "expected_origin": allowed_origin,
                  "execution_mode": "execute", "sample_limit": 2, "dataset_id": ds["dataset_id"]},
        )).json()
        assert pre_full["prior_confirmed"] == 2 and len(pre_full["approved_keys"]) == 2
        full_res = (await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/run", headers=headers,
            json={**ctx, "tab_id": "tab_1", "expected_origin": allowed_origin, "execution_mode": "execute",
                  "sample_limit": 2, "dataset_id": ds["dataset_id"], "confirm_write_batch": True,
                  "confirmation_token": pre_full["confirmation_token"], "request_id": "req_http_full_01"},
        )).json()
        assert full_res["status"] == "completed"
        assert full_res["outcome_summary"]["prior_confirmed"] == 2
        assert full_res["outcome_summary"]["succeeded"] == 2
        assert driver_state["dispatches"] == ["ORD-0", "ORD-1", "ORD-2", "ORD-3"]

        # Positive standalone read-only flow & safe single-step wait/extract (A33)
        ro_note = (await client.post(
            "/api/v1/genesis/workbench/task-drafts/teaching", headers=headers,
            json={
                **ctx, "scope": scope_hash, "name": "只读抽取", "read_only": False, "version": 3,
                "controls": {"c_1_1": {"tag": "span", "accessibleName": "订单号", "testId": "order-no"}},
                "steps": [{"kind": "manual", "frame": 1, "frame_origin": "main", "control": 1, "control_ref": "c_1_1"}],
                "gaps": [],
            },
        )).json()
        ro_draft = (await client.post(
            f"/api/v1/genesis/workbench/task-drafts/teaching/{ro_note['draft_id']}/compile", headers=headers,
            json={**ctx, "compile_mode": "direct"},
        )).json()
        ro_ext = (await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{ro_draft['draft_id']}/revise", headers=headers,
            json={
                **ctx, "expected_edit_version": ro_draft["edit_version"], "action": "insert_extract_fields",
                "payload": {"fields": [{"label": "单号", "selector": "[data-testid='order-no']", "extract": "text"}]},
            },
        )).json()
        ro_only = (await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{ro_ext['draft_id']}/revise", headers=headers,
            json={
                **ctx, "expected_edit_version": ro_ext["edit_version"], "action": "delete_step",
                "payload": {"step_id": "step_1"},
            },
        )).json()
        extract_step_id = ro_only["definition"]["steps"][0]["id"]
        # Standalone readonly flow runs in execute mode without confirmation_token!
        ro_exec = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{ro_only['draft_id']}/run", headers=headers,
            json={**ctx, "tab_id": "tab_1", "expected_origin": allowed_origin, "execution_mode": "execute"},
        )
        assert ro_exec.status_code == 200 and ro_exec.json()["status"] == "completed"
        assert ro_exec.json()["counters"]["extracted"] == 1
        # Safe single-step extract succeeds at HTTP route and records ZERO trial evidence
        step_ok = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{ro_only['draft_id']}/run", headers=headers,
            json={**ctx, "tab_id": "tab_1", "expected_origin": allowed_origin, "execution_mode": "dry_run",
                  "single_step_id": extract_step_id},
        )
        assert step_ok.status_code == 200 and step_ok.json()["status"] == "completed"
        ev_store = TrialEvidenceStore(tmp_path, scope_hash)
        assert ev_store.get(ro_only["flow_ref"]["definition_digest"]) is None

        # Safe single-step browser.wait_for positive control via public runner
        from jiuwenswarm.genesis_workbench.automation_flow import _seal_automation_revision
        wait_doc = json.loads(json.dumps(
            DraftStore(tmp_path, fake_execution.draft_binding(**ctx)).load_automation_document(ro_only["draft_id"])[0]
        ))
        wait_doc["catalog"]["targets"]["t_wait"] = {
            "label": "单号",
            "strategies": [{"by": "test_id", "value": "order-no"}],
        }
        wait_doc["revision"]["definition"]["steps"].insert(
            0, {"id": "step_wait", "op": "browser.wait_for", "target_ref": "t_wait", "until": "visible", "timeout_ms": 500},
        )
        wait_ref = wait_doc["revision"]["flow_ref"]
        wait_doc = _seal_automation_revision(
            wait_doc, namespace=scope_hash, task_id=wait_ref["task_id"], next_revision=wait_ref["revision"],
        )
        wait_runner = UnifiedAutomationRunner(driver=drv, run_store=run_store, evidence_store=ev_store, sleep_fn=lambda _: None)
        wait_res = wait_runner.execute_single_step(
            document=wait_doc, namespace=scope_hash, tab_id="tab_1", step_id="step_wait", expected_origin=allowed_origin,
        )
        assert wait_res["status"] == "completed" and ev_store.get(wait_doc["revision"]["flow_ref"]["definition_digest"]) is None

        # A parameterized page requires a completed preview bound to the current revision, tab and input.
        current = ro_only
        step_id = current["definition"]["steps"][0]["id"]
        target = current["definition"]["steps"][0]["fields"][0]["target_ref"]
        for action, payload in (
            ("update_target", {"target_id": target, "within_ref": "$current_row"}),
            ("upgrade_batch", {"step_ids": [step_id], "key_header": "Order", "filter_header": "Status",
                               "filter_parameter": True}),
        ):
            edited = await client.post(
                f"/api/v1/genesis/workbench/task-drafts/automation/{current['draft_id']}/revise", headers=headers,
                json={**ctx, "expected_edit_version": current["edit_version"], "action": action, "payload": payload},
            )
            assert edited.status_code == 200, edited.text
            current = edited.json()
        assert current["catalog"]["parameterized_page"]
        page_url = f"/api/v1/genesis/workbench/task-drafts/automation/{current['draft_id']}"
        params = {**ctx, "tab_id": "tab_1", "expected_origin": allowed_origin, "inputs": {"arg_1": "Open"}}
        rows = [{"domIndex": 0, "rawKey": "001", "cells": {"col_row_key": "001", "col_filter": "Open"},
                 "tableInstance": 1, "cellMissing": []}]
        scan = {"ok": True, "pageId": "page-1", "tableInstance": 1, "pageUrl": allowed_origin + "/orders",
                "rowCount": 1, "rows": rows, "duplicateKeysDetected": False}
        monkeypatch.setattr(drv, "scan_table", lambda _tab, _payload: scan)
        for inputs in ({}, {"arg_1": " "}, {"arg_1": False}, {"arg_1": "Open", "extra": "x"}):
            response = await client.post(page_url + "/run", headers=headers, json={**params, "inputs": inputs})
            assert response.status_code == 400, response.text
        preview = await client.post(page_url + "/run", headers=headers, json=params)
        assert preview.status_code == 200 and preview.json()["status"] == "completed", preview.text
        execute = {**params, "execution_mode": "execute", "preview_run_id": preview.json()["run_id"]}
        for override in ({"tab_id": "tab_2"}, {"inputs": {"arg_1": "Closed"}}, {"preview_run_id": None}):
            response = await client.post(page_url + "/run", headers=headers, json={**execute, **override})
            assert response.status_code == 409, response.text
        owner_state["design"] = False
        denied = await client.post(page_url + "/run", headers=headers, json=execute)
        assert denied.status_code == 403
        owner_state["design"] = True
        owner_state["origins"] = []
        denied = await client.post(page_url + "/run", headers=headers, json=execute)
        assert denied.status_code == 403
        owner_state["origins"] = [allowed_origin]
        scan["pageId"] = "page-2"
        drift = await client.post(page_url + "/run", headers=headers, json=execute)
        assert drift.json()["stop_reason"] == "READ_PAGE_CHANGED"
        scan["pageId"] = "page-1"
        result = await client.post(page_url + "/run", headers=headers, json=execute)
        assert result.json()["status"] == "completed", result.text
        history = await client.get(page_url + "/history", params=ctx)
        assert [r["run_id"] for r in history.json()["read_runs"]] == [result.json()["run_id"]]
        assert "Open" not in history.text
        detail = await client.get(f"/api/v1/genesis/workbench/task-drafts/automation/runs/{result.json()['run_id']}",
                                  params=ctx)
        assert detail.json()["read_page"] == {"scope": "current_page", "rows": 1, "matched": 1}
        run_id = result.json()["run_id"]
        assert run_store.get_state(run_id)["params"] == {}
        export_url = f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/extracted/export"
        assert (await client.get(export_url, params=ctx)).status_code == 200
        path = run_store._resolve_run_dir(run_id) / "extracted.jsonl"
        record = json.loads(path.read_text(encoding="utf-8"))
        record["values_by_alias"][next(iter(record["values_by_alias"]))] = "changed"
        path.write_text(json.dumps(record) + "\n", encoding="utf-8")
        assert (await client.get(export_url, params=ctx)).status_code == 409
        preview_export = export_url.replace(run_id, preview.json()["run_id"])
        assert (await client.get(preview_export, params=ctx)).status_code == 409
        stale = await client.post(
            page_url + "/revise", headers=headers,
            json={**ctx, "expected_edit_version": current["edit_version"], "action": "update_step",
                  "payload": {"step_id": step_id, "label": "Orders"}},
        )
        assert stale.status_code == 200, stale.text
        assert (await client.post(page_url + "/run", headers=headers, json=execute)).status_code == 409
        changed = page_url.replace(current["draft_id"], stale.json()["draft_id"])
        assert (await client.post(changed + "/run", headers=headers, json=execute)).status_code == 409
        # Unsafe single-step click is rejected with zero mask touch and zero extra dispatches
        mask_before = len(driver_state["mask_calls"])
        bad_step = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{batch_draft['draft_id']}/run", headers=headers,
            json={**ctx, "tab_id": "tab_1", "expected_origin": allowed_origin, "execution_mode": "dry_run",
                  "single_step_id": "step_2"},
        )
        assert bad_step.status_code == 200 and bad_step.json()["status"] == "failed"
        assert len(driver_state["mask_calls"]) == mask_before
        assert len(driver_state["dispatches"]) == 4

        # HTTP resolve-row rejects read_only mode even with design permission
        ro_resolve = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{full_res['run_id']}/resolve-row",
            headers=headers,
            json={
                **ctx, "mode": "read_only",
                "row_key_hash": f"hmac:{'0' * 32}",
                "expected_seq": 1,
                "resolution": "mark_succeeded",
                "evidence_ref": "ticket-1",
            },
        )
        assert ro_resolve.status_code == 403 and ro_resolve.json()["error"]["code"] == "READ_ONLY_POLICY_BLOCKED"


@pytest.mark.parametrize("mid_fault", ["waiting_human", "failed", "aborted", "paused", "exception"])
def test_a34_proposal_three_row_interrupt_mapping_failure_and_replay(tmp_path: Path, mid_fault: str):
    session_dir = tmp_path / "wb_session"
    session_dir.mkdir(parents=True)
    # 3-row source dataset
    import json
    ds_meta, _, _ = save_dataset(
        session_dir,
        json.dumps([
            {"order_no": "A-01", "amount": "100"},
            {"order_no": "A-02", "amount": "200"},
            {"order_no": "A-03", "amount": "300"},
        ]),
        name="orders",
        source_app_id="app_erp",
        source_url="https://erp.local/orders",
        pages_fetched=1,
    )
    entry = CallableFlowEntry(
        flow_id="flow:app_oa:wbd_1",
        kind="automation_flow",
        app_id="app_oa",
        app_name="OA",
        tab_id="tab_oa",
        ref_id="wbd_" + "1" * 64,
        task_id="task_oa",
        name="录入OA",
        risk_tier="prefill",
        inputs=(
            CallableFlowInput(ref="order_no", label="单号", required=True),
            CallableFlowInput(ref="amount", label="金额", required=True),
        ),
    )
    proposal = build_proposal_from_dataset(
        session_dir=session_dir,
        owner_key="op-1",
        entry=entry,
        source_dataset_id=ds_meta["dataset_id"],
        field_mapping={"order_no": "order_no", "amount": "amount"},
        inputs=None,
        expected_origin="https://oa.local",
    )
    CallableFlowProposalStore(session_dir).save(proposal)
    doc = {
        "revision": {"definition": {"steps": [
            {"id": "s1", "op": "browser.fill", "value_binding": {"source": "input", "ref": "order_no"}},
            {"id": "s2", "op": "browser.fill", "value_binding": {"source": "input", "ref": "amount"}},
        ]}},
        "catalog": {"input_meta": {"order_no": {"required": True}, "amount": {"required": True}}},
    }

    dispatched: list[int] = []

    def run_child(*, index: int, inputs: dict[str, str], request_id: str) -> dict[str, Any]:
        dispatched.append(index)
        if index == 0:
            return {"run_id": f"run_c{index}", "status": "completed", "counters": {"succeeded": 1}}
        if index == 1:
            if mid_fault == "exception":
                raise RuntimeError("disconnect")
            return {
                "run_id": f"run_c{index}",
                "status": mid_fault,
                "stop_reason": mid_fault.upper(),
                "human_instruction": "verify" if mid_fault == "waiting_human" else None,
                "counters": {"unknown_outcome": 1 if mid_fault == "paused" else 0},
            }
        # Third row would always succeed if mistakenly dispatched
        return {"run_id": "run_c2", "status": "completed", "counters": {"succeeded": 1}}

    coord = CallableProposalBatchRunner(tmp_path / "coord")
    res = coord.execute(
        request_id="req_prop_a34_01",
        session_dir=session_dir,
        proposal=proposal,
        doc=doc,
        execution_mode="execute",
        sample_limit=3,
        run_child=run_child,
    )
    assert res["ok"] is False
    assert dispatched == [0, 1]  # Third row NEVER dispatched!
    summary = res["outcome_summary"]
    assert summary["succeeded"] == 1
    assert summary["not_started"] == 1
    assert sum(summary.values()) == 3
    assert res["total_rows"] == 3 and res["not_started"] == 1

    # Replay with same request_id returns exact counts and adds ZERO child runs
    replayed = coord.execute(
        request_id="req_prop_a34_01",
        session_dir=session_dir,
        proposal=proposal,
        doc=doc,
        execution_mode="execute",
        sample_limit=3,
        run_child=run_child,
    )
    assert replayed["replayed"] is True
    assert dispatched == [0, 1]
    assert replayed["outcome_summary"] == summary

    # Mapping failure on row 2 blocks ALL child dispatches and counts failed=1, not_started=2
    bad_ds, _, _ = save_dataset(
        session_dir,
        json.dumps([
            {"order_no": "A-01", "amount": "100"},
            {"order_no": "A-02", "amount": ""},
            {"order_no": "A-03", "amount": "300"},
        ]),
        name="bad_orders",
        source_app_id="app_erp",
        source_url="https://erp.local/orders",
        pages_fetched=1,
    )
    bad_prop = build_proposal_from_dataset(
        session_dir=session_dir,
        owner_key="op-1",
        entry=entry,
        source_dataset_id=bad_ds["dataset_id"],
        field_mapping={"order_no": "order_no", "amount": "amount"},
        inputs=None,
        expected_origin="https://oa.local",
    )
    bad_dispatched: list[int] = []
    bad_res = coord.execute(
        request_id="req_prop_bad_map",
        session_dir=session_dir,
        proposal=bad_prop,
        doc=doc,
        execution_mode="execute",
        sample_limit=3,
        run_child=lambda **kw: bad_dispatched.append(kw["index"]) or {"status": "completed"},
    )
    assert bad_res["ok"] is False
    assert bad_dispatched == []
    assert bad_res["outcome_summary"]["failed"] == 1
    assert bad_res["outcome_summary"]["not_started"] == 2
    assert sum(bad_res["outcome_summary"].values()) == 3

    # Single proposal positive control through protected coordinator
    single_prop = build_proposal_from_dataset(
        session_dir=session_dir,
        owner_key="op-1",
        entry=entry,
        source_dataset_id=None,
        field_mapping=None,
        inputs={"order_no": "S-01", "amount": "50"},
        expected_origin="https://oa.local",
    )
    single_res = coord.execute(
        request_id="req_prop_single_01",
        session_dir=session_dir,
        proposal=single_prop,
        doc=doc,
        execution_mode="execute",
        sample_limit=1,
        run_child=lambda **kw: {"run_id": "run_s1", "status": "completed", "counters": {"succeeded": 1}},
    )
    assert single_res["ok"] is True
    assert single_res["outcome_summary"]["succeeded"] == 1
    assert sum(single_res["outcome_summary"].values()) == 1


def test_a09_formal_row_limit_and_trial_does_not_elevate_full(tmp_path: Path):
    runner, args, saved = setup_batch(tmp_path, count=5)
    # Set loop max_rows=3 so formal batch of 5 rows exceeds allowed cap at preflight
    args["document"]["revision"]["definition"]["steps"][0]["max_rows"] = 3
    reseal(runner, args)
    defn = args["document"]["revision"]["flow_ref"]["definition_digest"]
    runner.write_contracts[("A", "app_orders", ORIGIN, defn)] = next(iter(runner.write_contracts.values()))

    # Dry-run writes 0 and records eligibility evidence
    dry = runner.execute(**{**args, "execution_mode": "dry_run"})
    assert dry["status"] == "completed" and saved == []

    # Sample trial caps strictly at sample_limit=2
    sample = {**args, "execution_mode": "sample_trial", "sample_limit": 2}
    trial = runner.execute(**approve(runner, sample))
    assert trial["status"] == "completed"
    assert saved == ["order-0", "order-1"]

    # Trial evidence does NOT allow formal batch exceeding max_rows=3 (even with 3 remaining -> exact boundary ok, 4 exceeds)
    args["document"]["revision"]["definition"]["steps"][0]["max_rows"] = 2
    reseal(runner, args)
    defn2 = args["document"]["revision"]["flow_ref"]["definition_digest"]
    runner.write_contracts[("A", "app_orders", ORIGIN, defn2)] = next(iter(runner.write_contracts.values()))
    runner.execute(**{**args, "execution_mode": "dry_run"})
    with pytest.raises(WorkbenchError):
        runner.preflight(**args)
    assert saved == ["order-0", "order-1"]


def test_x03_independent_business_receipt_and_legacy_flow_compat(tmp_path: Path):
    # 1. Legacy flow without registered WriteContract: dry_run succeeds, preflight/execute blocked with 0 writes
    runner, args, saved = setup_batch(tmp_path / "legacy", count=3)
    runner.write_contracts.clear()
    dry = runner.execute(**{**args, "execution_mode": "dry_run"})
    assert dry["status"] == "completed" and saved == []
    with pytest.raises(WorkbenchError) as exc_legacy:
        runner.preflight(**args)
    assert exc_legacy.value.code == "WORKBENCH_WRITE_CONFIRMATION_REQUIRED"
    assert saved == []

    # 2. 10-order batch backed by build_readonly_write_contract (independent business ledger):
    #    7 confirmed, 2 explicitly rejected, 1 pending/unknown -> never completed, 0 re-dispatch
    runner2, args2, saved2 = setup_batch(tmp_path / "x03_real", count=10)
    defn2 = args2["document"]["revision"]["flow_ref"]["definition_digest"]
    business_ledger: dict[str, dict[str, Any]] = {
        f"order-{i}": {"business_id": f"order-{i}", "org_id": "org-fin", "state": "open", "version": "v1", "proof": f"init-{i}"}
        for i in range(10)
    }
    orig_exec = runner2.driver.exec_step

    def biz_exec(tab, payload):
        res = orig_exec(tab, payload)
        if payload.get("op") == "browser.click" and not payload.get("dryRun"):
            k = runner2.driver.current
            idx = int(k.split("-")[1])
            if idx < 7:
                business_ledger[k].update({"state": "posted", "version": "v2", "proof": f"biz-rcpt-{idx}"})
            elif idx < 9:
                business_ledger[k].update({"state": "rejected", "version": "v1", "proof": f"biz-rej-{idx}"})
            # idx == 9 remains "open" (async queue / unknown)
        return res

    runner2.driver.exec_step = biz_exec

    def query_biz(req):
        key = (req.get("row") or {}).get("key")
        if req["phase"] == "before" and key:
            runner2.driver.current = key
        rec = business_ledger.get(key or "")
        if not rec:
            return None
        return {**rec, "operation_id": req.get("operation_id"), "value_digest": req.get("value")}

    runner2.write_contracts[("A", "app_orders", ORIGIN, defn2)] = build_readonly_write_contract(
        action="save-order",
        query_record=query_biz,
        ready_states=frozenset({"open"}),
        target_states=frozenset({"posted"}),
        rejected_states=frozenset({"rejected"}),
        expected_org="org-fin",
    )
    runner2.execute(**{**args2, "execution_mode": "dry_run"})
    res = runner2.execute(**approve(runner2, args2))
    assert res["status"] == "paused"
    summary = res["outcome_summary"]
    assert (summary["succeeded"], summary["failed"], summary["unknown_outcome"]) == (7, 2, 1)
    assert sum(summary.values()) == 10
    assert len(saved2) == 10

