"""Comprehensive M2 & M3 unit and end-to-end simulation tests.

Covers:
- Kleene 3-valued ConditionExpr evaluation (missing column / non-numeric -> unknown)
- Nesting depth & contract tamper protection (max depth 2, no nested loops, css_safe)
- Structured revisions: update_target, upgrade_batch, insert_if + optimistic concurrency
- 100-page static pagination conditional batch submit (1000 rows, 300 matched, 0 LLM calls)
- Shrink-on-mutate dynamic pagination (50/50 submitted, 0 skipped/missed, 0 duplicates)
- Dry-Run highlight (0 writes) and sample_trial (stops at exact sample_limit)
- Two-phase WAL crash recovery & idempotent resume (dangling dispatching -> unknown_outcome)
- Intra-page duplicate key hard block (ROW_KEY_COLLISION)
- FastAPI HTTP routes for /revise and /run (auth, CSRF, concurrency, proxy allowlist)
"""

from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
import httpx
import pytest

from automation_interpreter_fixture import run_interpreter
from jiuwenswarm.genesis_auth import dev_server
from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench import runtime_bridge
from jiuwenswarm.genesis_workbench.automation_flow import (
    AutomationRevisionRequest,
    apply_automation_revision,
    compile_teaching_note,
    evaluate_condition,
    validate_automation_document,
)
from jiuwenswarm.genesis_workbench.automation_runner import ElectronAutomationBridgeClient, RowLedger, UnifiedAutomationRunner
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.flow_contract import FlowError
from jiuwenswarm.genesis_workbench.skills_recorder import (
    RecordedControlHint,
    SaveTeaching,
    Teaching,
    TeachingStep,
)
from jiuwenswarm.genesis_workbench.task_drafts import DraftStore


def _binding(owner: str = "operator-a", app_id: str = "app_cert") -> dict[str, str]:
    return {
        "owner": owner,
        "app_id": app_id,
        "agent_id": "default-general",
        "mode": "guided_auto",
        "policy_digest": "a" * 64,
    }


def _compile_single_submit_doc(namespace: str = "b" * 64) -> dict[str, Any]:
    teaching = Teaching(
        version=3,
        page_path="/staging/proofApply",
        controls={
            "c_1_1": RecordedControlHint(
                tag="button",
                role="button",
                accessibleName="提交",
                testId="btn-submit",
                textExact="提交",
            ),
        },
        steps=[TeachingStep(kind="click", frame=1, frame_origin="main", control=1, control_ref="c_1_1")],
        gaps=[],
    )
    _, doc = compile_teaching_note(
        name="证明申请提交",
        teaching=teaching,
        source_draft_id="wbd_" + "1" * 64,
        namespace=namespace,
        app_id="app_cert",
    )
    return doc


def _upgrade_to_conditional_batch(doc: dict[str, Any], namespace: str = "b" * 64, *, with_dialog: bool = True) -> dict[str, Any]:
    req = AutomationRevisionRequest(
        app_id="app_cert",
        agent_id="default-general",
        mode="guided_auto",
        expected_edit_version="0" * 64,
        action="upgrade_batch",
        payload={
            "filter_header": "状态",
            "filter_comparator": "eq",
            "filter_value": "待提交",
            "key_header": "申请编号",
            "pagination_mode": "next_button",
            "max_pages": 150,
            "max_rows": 2000,
            "handle_confirm_dialog": with_dialog,
            "confirm_button_text": "确定",
        },
    )
    upgraded = apply_automation_revision(doc, req, namespace)
    # Add post_assert to verify mutation outcome on live rows
    upgraded["revision"]["definition"]["steps"][0]["post_assert"] = {
        "op": "cell_compare",
        "column_ref": "col_filter",
        "comparator": "neq",
        "value": {"source": "constant", "value": "待提交"},
        "trim": True,
    }
    from jiuwenswarm.genesis_workbench.automation_flow import _seal_automation_revision

    ref = upgraded["revision"]["flow_ref"]
    return _seal_automation_revision(
        upgraded, namespace=namespace, task_id=ref["task_id"], next_revision=ref["revision"],
    )


class SimulatedTableDriver:
    """In-memory multi-page web table simulator supporting static and shrink-on-mutate modes."""

    def __init__(
        self,
        records: list[dict[str, Any]],
        *,
        page_size: int = 10,
        shrink_on_mutate: bool = False,
        popup_every_n: int = 0,
        fail_after_submit_count: int | None = None,
    ) -> None:
        self.records = records
        self.page_size = page_size
        self.shrink_on_mutate = shrink_on_mutate
        self.popup_every_n = popup_every_n
        self.fail_after_submit_count = fail_after_submit_count
        self.current_page = 1
        self.submitted_ids: list[str] = []
        self.confirm_clicks = 0
        self.dialog_open = False
        self.pending_row_ref: dict[str, Any] | None = None
        self.dry_run_highlights: list[dict[str, Any]] = []
        self.write_calls = 0

    def _visible_records(self) -> list[dict[str, Any]]:
        if self.shrink_on_mutate:
            return [r for r in self.records if r["status"] == "待提交"]
        return self.records

    def _page_slice(self) -> tuple[list[dict[str, Any]], bool]:
        vis = self._visible_records()
        start = (self.current_page - 1) * self.page_size
        end = start + self.page_size
        page_rows = vis[start:end]
        has_next = end < len(vis)
        return page_rows, has_next

    def scan_table(self, _tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("highlightPlan"):
            self.dry_run_highlights.append(payload["highlightPlan"])
            return {"ok": True, "rows": [], "duplicateKeysDetected": False, "nextButtonState": "disabled"}

        page_rows, has_next = self._page_slice()
        rows_out = []
        seen = set()
        dup = False
        for i, rec in enumerate(page_rows):
            rk = rec["id"]
            if rk in seen:
                dup = True
            seen.add(rk)
            cells = {}
            missing = []
            for col_ref, col_spec in (payload.get("columns") or {}).items():
                hdr = col_spec.get("header")
                if hdr == "申请编号":
                    cells[col_ref] = rec["id"]
                elif hdr == "状态":
                    if rec.get("missing_status"):
                        missing.append(col_ref)
                    else:
                        cells[col_ref] = rec["status"]
            rows_out.append({"domIndex": i, "rawKey": rk, "cells": cells, "cellMissing": missing})
        vis_total = len(self._visible_records())
        page_count = max(1, (vis_total + self.page_size - 1) // self.page_size)
        next_state = "enabled" if has_next else "disabled"
        return {
            "ok": True,
            "pageUrl": f"https://demo.local/proofApply?page={self.current_page}",
            "rowCount": len(rows_out),
            "rows": rows_out,
            "duplicateKeysDetected": dup,
            "nextButtonState": next_state,
            "pager": {
                "current": self.current_page,
                "pageCount": page_count,
                "totalRows": vis_total,
                "nextState": next_state,
                "candidateCount": 1,
                "busy": False,
                "tableRef": "sim-tbl-1",
                "queryRef": "sim-q-1",
            },
        }

    def exec_step(self, _tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        op = payload.get("op")
        strategies = payload.get("strategies") or []
        strat_str = str(strategies)

        if op == "element_exists":
            if "el-message-box" in strat_str or "提示" in strat_str:
                return {"ok": True, "status": "applied", "observed": {"exists": self.dialog_open, "matchCount": 1 if self.dialog_open else 0}}
            return {"ok": True, "status": "applied", "observed": {"exists": True, "matchCount": 1}}

        if op == "browser.wait_for":
            return {"ok": True, "status": "applied", "observed": {"matchCount": 0}}

        if op == "browser.click":
            if payload.get("dryRun"):
                return {"ok": True, "status": "dry_run_matched", "observed": {"matchCount": 1}}

            # Next page button
            if "btn-next" in strat_str or "下一页" in strat_str:
                _, has_next = self._page_slice()
                if not has_next:
                    return {"ok": False, "status": "disabled"}
                self.current_page += 1
                return {"ok": True, "status": "applied", "observed": {"matchCount": 1}}

            # Confirm dialog OK button
            if "确定" in strat_str:
                self.write_calls += 1
                self.confirm_clicks += 1
                if self.pending_row_ref is not None:
                    self.pending_row_ref["status"] = "待审核"
                    self.submitted_ids.append(self.pending_row_ref["id"])
                    self.pending_row_ref = None
                self.dialog_open = False
                return {"ok": True, "status": "applied", "observed": {"matchCount": 1}}

            # Row submit button
            if "withinRow" in payload:
                self.write_calls += 1
                page_rows, _ = self._page_slice()
                dom_idx = payload["withinRow"]["domIndex"]
                rec = page_rows[dom_idx]
                if self.fail_after_submit_count is not None and len(self.submitted_ids) >= self.fail_after_submit_count:
                    raise RuntimeError("Simulated crash right after clicking submit!")
                if self.popup_every_n > 0 and (len(self.submitted_ids) + 1) % self.popup_every_n == 0:
                    self.dialog_open = True
                    self.pending_row_ref = rec
                else:
                    rec["status"] = "待审核"
                    self.submitted_ids.append(rec["id"])
                return {"ok": True, "status": "applied", "observed": {"matchCount": 1}}

        return {"ok": False, "status": "not_found"}


def test_condition_expr_three_valued_kleene_logic():
    # Exact match
    assert evaluate_condition(
        {"op": "cell_compare", "column_ref": "col_status", "comparator": "eq", "value": {"source": "constant", "value": "待提交"}},
        cells={"col_status": " 待提交 "},
    ) == "true"

    # Missing column MUST return unknown (never false or true)
    assert evaluate_condition(
        {"op": "cell_compare", "column_ref": "col_status", "comparator": "eq", "value": {"source": "constant", "value": "待提交"}},
        cells={},
        cell_missing={"col_status"},
    ) == "unknown"

    # Decimal numeric comparison: valid vs non-numeric
    gt_expr = {"op": "cell_compare", "column_ref": "col_amt", "comparator": "gt", "value": {"source": "constant", "value": "100.50"}}
    assert evaluate_condition(gt_expr, cells={"col_amt": "1,200.75"}) == "true"
    assert evaluate_condition(gt_expr, cells={"col_amt": "50"}) == "false"
    assert evaluate_condition(gt_expr, cells={"col_amt": "N/A"}) == "unknown"

    # Kleene logic: false AND unknown == false; true AND unknown == unknown; not(unknown) == unknown
    assert evaluate_condition(
        {"op": "all", "items": [
            {"op": "cell_compare", "column_ref": "col_a", "comparator": "eq", "value": {"source": "constant", "value": "X"}},
            {"op": "cell_compare", "column_ref": "col_missing", "comparator": "eq", "value": {"source": "constant", "value": "Y"}},
        ]},
        cells={"col_a": "Z"},
        cell_missing={"col_missing"},
    ) == "false"
    assert evaluate_condition(
        {"op": "all", "items": [
            {"op": "cell_compare", "column_ref": "col_a", "comparator": "eq", "value": {"source": "constant", "value": "X"}},
            {"op": "cell_compare", "column_ref": "col_missing", "comparator": "eq", "value": {"source": "constant", "value": "Y"}},
        ]},
        cells={"col_a": "X"},
        cell_missing={"col_missing"},
    ) == "unknown"
    assert evaluate_condition(
        {"op": "not", "item": {"op": "cell_compare", "column_ref": "col_missing", "comparator": "eq", "value": {"source": "constant", "value": "Y"}}},
        cells={},
        cell_missing={"col_missing"},
    ) == "unknown"


def test_nesting_depth_and_nested_loop_rejected():
    ns = "b" * 64
    doc = _upgrade_to_conditional_batch(_compile_single_submit_doc(ns), ns, with_dialog=True)
    # 2-level nesting (table.for_each_row -> flow.if) is valid
    validate_automation_document(doc, ns)

    # 3-level nesting (table.for_each_row -> flow.if -> flow.if) MUST fail
    deep = copy.deepcopy(doc)
    inner_if = deep["revision"]["definition"]["steps"][0]["body"][1]
    inner_if["then"].append({
        "id": "too_deep_if",
        "op": "flow.if",
        "when": {"op": "element_exists", "target_ref": "t_confirm_dialog"},
        "then": [{"id": "noop_deep", "op": "browser.wait_for", "until": "network_idle"}],
    })
    with pytest.raises(FlowError, match="max_nesting_exceeded"):
        validate_automation_document(deep, ns)

    # Loop inside loop MUST fail
    nested_loop = copy.deepcopy(doc)
    nested_loop["revision"]["definition"]["steps"][0]["body"].append({
        "id": "inner_loop",
        "op": "table.for_each_row",
        "table_ref": "t_batch_table",
        "row_ref": "t_batch_row",
        "column_refs": [],
        "body": [{"id": "inner_click", "op": "browser.click", "target_ref": "t_1"}],
    })
    with pytest.raises(FlowError, match="nested_loop_forbidden"):
        validate_automation_document(nested_loop, ns)


def test_100_page_conditional_batch_submit_static_pagination_zero_llm(tmp_path: Path):
    """Core M3 user scenario: 100 pages x 10 rows = 1000 rows, 300 match 状态==待提交, 0 LLM calls."""
    ns = "b" * 64
    doc = _upgrade_to_conditional_batch(_compile_single_submit_doc(ns), ns, with_dialog=True)

    records = []
    expected_ids = []
    for i in range(1, 1001):
        is_pending = (i % 10) in {1, 4, 7}  # exactly 3 per page -> 300 total
        rid = f"APPLY-{i:04d}"
        if is_pending:
            expected_ids.append(rid)
        records.append({"id": rid, "status": "待提交" if is_pending else "已回执"})

    driver = SimulatedTableDriver(records, page_size=10, shrink_on_mutate=False, popup_every_n=30)
    runner = UnifiedAutomationRunner(
        driver=driver,
        run_store=RunStateStore(tmp_path / "runs"),
        sleep_fn=lambda _s: None,
    )
    result = run_interpreter(runner,
        document=doc,
        namespace=ns,
        tab_id="tab_cert",
        execution_mode="execute",
    )

    assert result["status"] == "completed"
    assert result["llm_calls"] == 0
    assert result["counters"]["pages_scanned"] == 100
    assert result["counters"]["succeeded"] == 300
    assert result["counters"]["skipped_condition"] == 700
    assert result["counters"]["failed"] == 0
    assert result["counters"]["uncertain"] == 0
    assert driver.submitted_ids == expected_ids
    assert driver.confirm_clicks == 10


def test_shrink_on_mutate_requires_independent_verification(tmp_path: Path):
    """A disappearing record is insufficient evidence for the first write."""
    ns = "b" * 64
    doc = _upgrade_to_conditional_batch(_compile_single_submit_doc(ns), ns, with_dialog=False)

    records = [{"id": f"SHRINK-{i:03d}", "status": "待提交"} for i in range(1, 251)]
    driver = SimulatedTableDriver(records, page_size=10, shrink_on_mutate=True)
    runner = UnifiedAutomationRunner(
        driver=driver,
        run_store=RunStateStore(tmp_path / "runs"),
        sleep_fn=lambda _s: None,
    )
    result = run_interpreter(runner,
        document=doc,
        namespace=ns,
        tab_id="tab_cert",
        execution_mode="execute",
    )

    assert result["status"] == "paused"
    assert result["counters"]["succeeded"] == 0
    assert result["counters"]["unknown_outcome"] == 1
    assert driver.submitted_ids == ["SHRINK-001"]


def test_shrink_on_mutate_250_rows_with_verified_business_callback(tmp_path: Path):
    """250-row shrink_on_mutate list succeeds when backed by a verifiable read-only business query."""
    from jiuwenswarm.genesis_workbench.automation_runner import build_readonly_write_contract
    from jiuwenswarm.genesis_workbench.automation_safety import ConfirmationTokenStore, TrialEvidenceStore

    ns = "b" * 64
    doc = _upgrade_to_conditional_batch(_compile_single_submit_doc(ns), ns, with_dialog=False)
    # Single-page batch write of 250 shrinking records (page_size=250 keeps current_page boundary)
    doc["revision"]["definition"]["steps"][0]["pagination"] = {"mode": "current_page"}
    from jiuwenswarm.genesis_workbench.automation_flow import _seal_automation_revision
    _seal_automation_revision(doc, namespace=ns, task_id=doc["revision"]["flow_ref"]["task_id"], next_revision=3)
    def_digest = doc["revision"]["flow_ref"]["definition_digest"]

    records = [{"id": f"SHRINK-{i:03d}", "status": "待提交"} for i in range(1, 251)]
    driver = SimulatedTableDriver(records, page_size=250, shrink_on_mutate=True)
    orig_scan = driver.scan_table

    def scan_with_meta(tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        res = orig_scan(tab_id, payload)
        if res.get("ok") and "rows" in res:
            res["tableInstance"] = "shrink-table-1"
            res["rowCount"] = len(res["rows"])
            for r in res["rows"]:
                r["tableInstance"] = "shrink-table-1"
                r["recordVersion"] = "v1"
        return res

    driver.scan_table = scan_with_meta
    runner = UnifiedAutomationRunner(
        driver=driver,
        run_store=RunStateStore(tmp_path / "runs_shrink_ok"),
        evidence_store=TrialEvidenceStore(tmp_path / "runs_shrink_ok", ns),
        sleep_fn=lambda _s: None,
    )
    runner.application_binding = {"owner": "op-shrink", "app_id": "app_cert"}
    runner.token_store = ConfirmationTokenStore(tmp_path / "runs_shrink_ok", ns)

    def query_shrink(request: dict[str, Any]) -> dict[str, Any] | None:
        key = (request.get("row") or {}).get("key")
        if not key:
            return None
        submitted = key in driver.submitted_ids
        return {
            "business_id": key,
            "org_id": "org-cert",
            "state": "已提交" if submitted else "待提交",
            "version": "v2" if submitted else "v1",
            "proof": f"rcpt-{key}" if submitted else f"init-{key}",
            "operation_id": request.get("operation_id"),
            "value_digest": request.get("value"),
        }

    origin = "https://cert.local"
    runner.write_contracts[("op-shrink", "app_cert", origin, def_digest)] = build_readonly_write_contract(
        action="submit-shrink",
        query_record=query_shrink,
        ready_states=frozenset({"待提交"}),
        target_states=frozenset({"已提交"}),
        expected_org="org-cert",
    )
    runner.execute(
        document=doc, namespace=ns, tab_id="tab_cert", expected_origin=origin, execution_mode="dry_run",
    )
    pre = runner.preflight(
        document=doc, namespace=ns, tab_id="tab_cert", expected_origin=origin,
        inputs={}, execution_mode="execute", sample_limit=3, dataset_id=None,
    )
    assert pre["total"] == 250 and len(pre["approved_keys"]) == 250
    result = runner.execute(
        document=doc, namespace=ns, tab_id="tab_cert", expected_origin=origin,
        execution_mode="execute", confirmation_token=pre["confirmation_token"],
        request_id="req_shrink_250_ok",
    )
    assert result["status"] == "completed"
    assert result["outcome_summary"]["succeeded"] == 250
    assert result["outcome_summary"]["unknown_outcome"] == 0
    assert len(driver.submitted_ids) == 250
    assert len(set(driver.submitted_ids)) == 250


def test_insert_if_cell_compare_registers_column_ref_in_parent_loop():
    ns = "b" * 64
    doc = _upgrade_to_conditional_batch(_compile_single_submit_doc(ns), ns, with_dialog=False)
    loop_id = doc["revision"]["definition"]["steps"][0]["id"]
    req = AutomationRevisionRequest(
        app_id="app_cert",
        agent_id="default-general",
        mode="guided_auto",
        expected_edit_version="0" * 64,
        action="insert_if",
        payload={
            "parent_loop_id": loop_id,
            "condition_kind": "cell_compare",
            "column_header": "颁证部门",
            "comparator": "eq",
            "value": "行政审批局",
            "action_label": "加急提交",
        },
    )
    updated = apply_automation_revision(doc, req, ns)
    loop_step = updated["revision"]["definition"]["steps"][0]
    if_step = loop_step["body"][-1]
    added_col_ref = if_step["when"]["column_ref"]
    assert added_col_ref in loop_step["column_refs"]
    assert updated["catalog"]["columns"][added_col_ref]["header"] == "颁证部门"


def test_runner_enforces_exclusive_run_lock_on_concurrent_resume(tmp_path: Path):
    ns = "b" * 64
    doc = _upgrade_to_conditional_batch(_compile_single_submit_doc(ns), ns, with_dialog=False)
    run_store = RunStateStore(tmp_path / "runs")
    state = run_store.create_run(skill_slug="task_lock_test", run_id="run_locked_demo")
    driver = SimulatedTableDriver([{"id": "L-01", "status": "待提交"}])
    runner = UnifiedAutomationRunner(driver=driver, run_store=run_store, sleep_fn=lambda _s: None)
    with run_store.claim_workbench_execution(state["run_id"]):
        with pytest.raises(WorkbenchError) as exc_info:
            runner.execute(
                document=doc,
                namespace=ns,
                tab_id="tab_cert",
                execution_mode="dry_run",
                resume_run_id=state["run_id"],
            )
        assert exc_info.value.code == "WORKBENCH_RUN_BUSY"


def test_dry_run_zero_writes_and_sample_trial_caps_at_3(tmp_path: Path):
    ns = "b" * 64
    doc = _upgrade_to_conditional_batch(_compile_single_submit_doc(ns), ns, with_dialog=False)
    records = [
        {"id": "R-01", "status": "待提交"},
        {"id": "R-02", "status": "已回执"},
        {"id": "R-03", "status": "待提交"},
        {"id": "R-04", "status": "待提交", "missing_status": True},
        {"id": "R-05", "status": "待提交"},
        {"id": "R-06", "status": "待提交"},
    ]
    driver = SimulatedTableDriver(records, page_size=10)
    runner = UnifiedAutomationRunner(
        driver=driver,
        run_store=RunStateStore(tmp_path / "runs"),
        sleep_fn=lambda _s: None,
    )

    # 1. Dry-run: zero writes, 4 matched, 1 skipped, 1 uncertain (missing column), paints highlights
    dry = runner.execute(document=doc, namespace=ns, tab_id="tab_cert", execution_mode="dry_run")
    assert dry["status"] == "completed"
    assert driver.write_calls == 0
    assert dry["counters"]["matched"] == 4
    assert dry["counters"]["skipped_condition"] == 1
    assert dry["counters"]["uncertain"] == 1
    assert len(driver.dry_run_highlights) == 1
    assert driver.dry_run_highlights[0]["matchedDomIndices"] == [0, 2, 4, 5]
    assert driver.dry_run_highlights[0]["uncertainDomIndices"] == [3]

    # 2. Sample trial: executes exactly 3 matched rows and stops cleanly
    trial = run_interpreter(runner, document=doc, namespace=ns, tab_id="tab_cert", execution_mode="sample_trial", sample_limit=3)
    assert trial["status"] == "completed"
    assert trial["stop_reason"] == "SAMPLE_LIMIT_REACHED"
    assert trial["counters"]["succeeded"] == 3
    assert driver.submitted_ids == ["R-01", "R-03", "R-05"]


def test_wal_crash_recovery_and_idempotent_resume_never_double_submits(tmp_path: Path):
    ns = "b" * 64
    doc = _upgrade_to_conditional_batch(_compile_single_submit_doc(ns), ns, with_dialog=False)
    records = [{"id": f"WAL-{i:02d}", "status": "待提交"} for i in range(1, 11)]
    run_store = RunStateStore(tmp_path / "runs")

    # First run crashes right on the 6th submission
    driver1 = SimulatedTableDriver(copy.deepcopy(records), page_size=5, fail_after_submit_count=5)
    runner1 = UnifiedAutomationRunner(driver=driver1, run_store=run_store, sleep_fn=lambda _s: None)
    first = run_interpreter(runner1, document=doc, namespace=ns, tab_id="tab_cert", execution_mode="execute")
    assert first["status"] == "paused"
    assert first["stop_reason"] == "DISPATCH_EXCEPTION"
    assert driver1.submitted_ids == ["WAL-01", "WAL-02", "WAL-03", "WAL-04", "WAL-05"]

    # Also test dangling dispatching WAL entry convergence on cold restart
    ledger_path = run_store._resolve_run_dir(first["run_id"]) / "ledger.jsonl"
    raw_ledger = RowLedger(ledger_path)
    raw_ledger.append({
        "step_id": "batch_rows_1", "page_index": 2,
        "row_key_hash": "hmac:dangling_crash_key_000000000000",
        "display_label": "WAL-99", "phase": "dispatching", "outcome": None,
    })
    reloaded = RowLedger(ledger_path)
    assert reloaded.latest_by_key["hmac:dangling_crash_key_000000000000"]["outcome"] == "unknown_outcome"
    assert reloaded.is_processed("hmac:dangling_crash_key_000000000000") is True

    driver2 = SimulatedTableDriver(copy.deepcopy(records), page_size=5)
    runner2 = UnifiedAutomationRunner(driver=driver2, run_store=run_store, sleep_fn=lambda _s: None)
    for _ in range(2):
        with pytest.raises(WorkbenchError):
            run_interpreter(runner2, document=doc, namespace=ns, tab_id="tab_cert",
                            execution_mode="execute", resume_run_id=first["run_id"])
    assert driver2.submitted_ids == []
    assert runner2.snapshot_result(first["run_id"], ns)["status"] == "paused"


@pytest.mark.parametrize("mode", ["dry_run", "execute"])
def test_ambiguous_table_layout_blocks_before_any_row_action(tmp_path: Path, mode: str):
    class AmbiguousTableDriver(SimulatedTableDriver):
        def scan_table(self, _tab_id, payload):
            return {"ok": False, "status": "scope_ambiguous", "rows": []}

    ns = "b" * 64
    doc = _upgrade_to_conditional_batch(_compile_single_submit_doc(ns), ns, with_dialog=False)
    driver = AmbiguousTableDriver([{"id": "B", "status": "待提交"}], page_size=10)
    runner = UnifiedAutomationRunner(
        driver=driver,
        run_store=RunStateStore(tmp_path / "runs"),
        sleep_fn=lambda _: None,
    )
    result = run_interpreter(runner, document=doc, namespace=ns, tab_id="tab_cert", execution_mode=mode)
    assert result["stop_reason"] == "SCOPE_AMBIGUOUS"
    assert driver.write_calls == 0


def test_duplicate_row_key_collision_hard_blocks_with_zero_writes(tmp_path: Path):
    ns = "b" * 64
    doc = _upgrade_to_conditional_batch(_compile_single_submit_doc(ns), ns, with_dialog=False)
    records = [
        {"id": "SAME-KEY", "status": "待提交"},
        {"id": "SAME-KEY", "status": "待提交"},
    ]
    driver = SimulatedTableDriver(records, page_size=10)
    runner = UnifiedAutomationRunner(
        driver=driver,
        run_store=RunStateStore(tmp_path / "runs"),
        sleep_fn=lambda _s: None,
    )
    res = run_interpreter(runner, document=doc, namespace=ns, tab_id="tab_cert", execution_mode="execute")
    assert res["status"] == "paused"
    assert res["stop_reason"] == "ROW_KEY_COLLISION"
    assert driver.write_calls == 0


async def test_http_routes_revise_and_run_with_concurrency_and_csrf_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)

    owner_state = {"owner": "operator-a", "design": True}
    fake_execution = SimpleNamespace(
        owner=lambda: owner_state["owner"],
        draft_binding=lambda app_id, agent_id, mode, allow_cached_catalog=False: {
            "owner": owner_state["owner"],
            "app_id": app_id,
            "agent_id": agent_id,
            "mode": mode,
            "policy_digest": "a" * 64,
        },
        task_access=lambda _owner: {"design": owner_state["design"], "favorite": True},
        flow_entries={},
        agent_for=lambda _agent_id: SimpleNamespace(skills=[], tool_allowlist=[]),
        skills_dir=tmp_path / "skills",
    )
    fake_bridge = SimpleNamespace(
        execution=fake_execution,
        _resolve_skills_dir=lambda: tmp_path / "skills",
    )
    monkeypatch.setattr(runtime_bridge, "get_workbench_runtime_bridge", lambda: fake_bridge)

    sim_driver = SimulatedTableDriver([
        {"id": "HTTP-01", "status": "待提交"},
        {"id": "HTTP-02", "status": "已回执"},
    ])
    monkeypatch.setattr(
        runtime_bridge,
        "UnifiedAutomationRunner",
        lambda: UnifiedAutomationRunner(driver=sim_driver, run_store=RunStateStore(tmp_path / "runs"), sleep_fn=lambda _s: None),
    )

    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)

    ctx = {"app_id": "app_cert", "agent_id": "default-general", "mode": "guided_auto"}
    headers = {"Origin": "http://127.0.0.1:5173", "Host": "127.0.0.1:5173"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:5173",
    ) as client:
        scope_hash = (await client.get("/api/v1/genesis/workbench/task-drafts", params=ctx)).json()["scope"]
        note = (
            await client.post(
                "/api/v1/genesis/workbench/task-drafts/teaching",
                headers=headers,
                json={
                    **ctx,
                    "scope": scope_hash,
                    "name": "批量提交测试",
                    "read_only": False,
                    "version": 3,
                    "controls": {
                        "c_1_1": {"tag": "button", "role": "button", "accessibleName": "提交", "testId": "btn-submit"},
                    },
                    "steps": [{"kind": "click", "frame": 1, "frame_origin": "main", "control": 1, "control_ref": "c_1_1"}],
                    "gaps": [],
                },
            )
        ).json()
        draft = (
            await client.post(
                f"/api/v1/genesis/workbench/task-drafts/teaching/{note['draft_id']}/compile",
                headers=headers,
                json={**ctx, "compile_mode": "direct"},
            )
        ).json()

        # 1. Revise: update_target (r1 -> r2)
        r2 = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft['draft_id']}/revise",
            headers=headers,
            json={
                **ctx,
                "expected_edit_version": draft["edit_version"],
                "action": "update_target",
                "payload": {
                    "target_id": "t_1",
                    "label": "行内提交按钮",
                    "cardinality": "one",
                    "strategies": [
                        {"by": "role", "role": "button", "name": "提交", "exact": True},
                        {"by": "text", "tag": "button", "value": "提交", "match": "exact"},
                    ],
                },
            },
        )
        assert r2.status_code == 200, r2.text
        draft_r2 = r2.json()
        assert draft_r2["flow_ref"]["revision"] == 2

        # 2. Stale edit_version MUST return 409
        stale = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft['draft_id']}/revise",
            headers=headers,
            json={
                **ctx,
                "expected_edit_version": draft["edit_version"],
                "action": "update_target",
                "payload": {"target_id": "t_1", "label": "冲突更新"},
            },
        )
        assert stale.status_code == 409

        # 3. Revise: upgrade_batch (r2 -> r3)
        r3 = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_r2['draft_id']}/revise",
            headers=headers,
            json={
                **ctx,
                "expected_edit_version": draft_r2["edit_version"],
                "action": "upgrade_batch",
                "payload": {
                    "filter_header": "状态",
                    "filter_comparator": "eq",
                    "filter_value": "待提交",
                    "key_header": "申请编号",
                    "pagination_mode": "next_button",
                    "handle_confirm_dialog": True,
                },
            },
        )
        assert r3.status_code == 200, r3.text
        draft_r3 = r3.json()
        assert draft_r3["flow_ref"]["revision"] == 3
        assert draft_r3["definition"]["steps"][0]["op"] == "table.for_each_row"

        # 4. Run dry_run -> 200 with 1 matched, 1 skipped, 0 writes
        run_resp = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_r3['draft_id']}/run",
            headers=headers,
            json={**ctx, "tab_id": "tab_cert", "execution_mode": "dry_run"},
        )
        assert run_resp.status_code == 200, run_resp.text
        body = run_resp.json()
        assert body["status"] == "completed"
        assert body["counters"]["matched"] == 1
        assert body["counters"]["skipped_condition"] == 1
        assert sim_driver.write_calls == 0

        # 4b. Unconfirmed execute on write_batch MUST be blocked with 403
        unconfirmed = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_r3['draft_id']}/run",
            headers=headers,
            json={**ctx, "tab_id": "tab_cert", "execution_mode": "execute"},
        )
        assert unconfirmed.status_code == 403
        assert unconfirmed.json()["error"]["code"] == "WORKBENCH_WRITE_CONFIRMATION_REQUIRED"

        # 5. CSRF & missing design permission blocked with 403
        assert (
            await client.post(
                f"/api/v1/genesis/workbench/task-drafts/automation/{draft_r3['draft_id']}/run",
                headers={"Origin": "https://evil.example.test", "Host": "127.0.0.1:5173"},
                json={**ctx, "tab_id": "tab_cert", "execution_mode": "dry_run"},
            )
        ).status_code == 403

        owner_state["design"] = False
        assert (
            await client.post(
                f"/api/v1/genesis/workbench/task-drafts/automation/{draft_r3['draft_id']}/run",
                headers=headers,
                json={**ctx, "tab_id": "tab_cert", "execution_mode": "dry_run"},
            )
        ).status_code == 403


def test_dev_server_proxy_allows_automation_revise_and_run():
    wbd = "wbd_" + "f" * 64
    assert dev_server._RUNTIME_ROUTES["POST"].fullmatch(f"task-drafts/automation/{wbd}/revise")
    assert dev_server._RUNTIME_ROUTES["POST"].fullmatch(f"task-drafts/automation/{wbd}/run")
    assert not dev_server._RUNTIME_ROUTES["POST"].fullmatch(f"task-drafts/automation/{wbd}/eval")

def test_a1_row_dispatch_carries_validated_key_and_original_cells(tmp_path: Path):
    namespace = "b" * 64
    doc = _upgrade_to_conditional_batch(_compile_single_submit_doc(namespace), namespace, with_dialog=False)
    driver = SimulatedTableDriver([{"id": "001", "status": "待提交"}])
    calls = []
    original = driver.exec_step

    def capture(tab_id, payload):
        if payload["op"] == "browser.click":
            calls.append(payload["withinRow"])
        return original(tab_id, payload)

    driver.exec_step = capture
    runner = UnifiedAutomationRunner(driver=driver, run_store=RunStateStore(tmp_path / "runs"))
    run_interpreter(runner, document=doc, namespace=namespace, tab_id="tab_cert", execution_mode="execute")
    assert len(calls) == 1
    assert calls[0]["expectedKeyParts"] == ["001"]
    assert calls[0]["keyColumnRefs"] == ["col_row_key"]
    assert "待提交" in calls[0]["expectedCells"].values()
    assert driver.submitted_ids == ["001"]


def test_a30_serializes_owner_and_app_across_tabs_and_releases_on_error(tmp_path: Path):
    runner = UnifiedAutomationRunner(driver=SimulatedTableDriver([]), run_store=RunStateStore(tmp_path / "runs"))
    other = UnifiedAutomationRunner(driver=SimulatedTableDriver([]), run_store=RunStateStore(tmp_path / "runs"))
    runner.application_binding = _binding()
    other.application_binding = _binding()
    with pytest.raises(RuntimeError, match="interrupt"):
        with runner._claim_target("a" * 64, "run_owned", "tab_a", None):
            with pytest.raises(WorkbenchError) as busy:
                with other._claim_target("b" * 64, "run_other", "tab_b", None):
                    pytest.fail("competing writer entered")
            assert busy.value.status == 409
            other.application_binding = _binding(app_id="other_app")
            with other._claim_target("c" * 64, "run_other", "tab_b", None):
                pass
            raise RuntimeError("interrupt")
    other.application_binding = _binding()
    with other._claim_target("a" * 64, "run_owned", "tab_b", None):
        pass

@pytest.mark.parametrize("key", ["", "001|002", "00*", "00…", None])
def test_a16_rejects_incomplete_or_ambiguous_key_before_side_effects(tmp_path: Path, key: str | None):
    namespace = "b" * 64
    doc = _upgrade_to_conditional_batch(_compile_single_submit_doc(namespace), namespace, with_dialog=False)
    driver = SimulatedTableDriver([{"id": "001", "status": "待提交"}])
    scan = driver.scan_table

    def invalid_scan(tab_id, payload):
        result = scan(tab_id, payload)
        result["rows"][0]["cells"]["col_row_key"] = key
        return result

    driver.scan_table = invalid_scan
    runner = UnifiedAutomationRunner(driver=driver, run_store=RunStateStore(tmp_path / "runs"))
    res = run_interpreter(runner, document=doc, namespace=namespace, tab_id="tab_cert", execution_mode="execute")
    assert res["status"] == "paused"
    assert res["stop_reason"] == "ROW_KEY_MISSING"
    assert driver.submitted_ids == []


def test_a30_bridge_owns_each_call_and_releases_after_exception(monkeypatch: pytest.MonkeyPatch):
    bridge = ElectronAutomationBridgeClient()
    monkeypatch.setattr(bridge, "_load_endpoint", lambda: ("http://127.0.0.1:1", "test"))
    sent = []

    def receive(_client, url, **kwargs):
        sent.append((url, kwargs["json"]))
        return httpx.Response(200, json={"ok": True, "credential": "ephemeral"})

    monkeypatch.setattr(httpx.Client, "post", receive)
    with pytest.raises(RuntimeError, match="cancel"):
        with bridge.claim_tab("tab_cert", "run_bridge", "https://corp.example", "app_cert"):
            bridge.scan_table("tab_cert", {})
            bridge.exec_step("tab_cert", {"op": "browser.click"})
            bridge.observe_candidates("tab_cert", {})
            bridge.set_mask("tab_cert", {"mode": "off"})
            raise RuntimeError("cancel")
    assert [url.rsplit("/", 1)[1] for url, _ in sent] == [
        "begin", "scan-table", "exec-step", "observe-candidates", "mask", "end",
    ]
    assert all(p["runId"] == "run_bridge" and p["tabId"] == "tab_cert" for _, p in sent)
    assert "credential" not in sent[0][1]
    assert all(p["credential"] == "ephemeral" for _, p in sent[1:])
    assert not bridge.exec_step("tab_cert", {"op": "browser.click"})["ok"]
    assert not bridge.scan_table("tab_cert", {})["ok"]
    assert len(sent) == 6
