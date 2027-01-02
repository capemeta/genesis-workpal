"""A-4 pagination termination, stability wait, traversal projection and public cross-page gate tests.

Covers A01-A06, A09, A24 (during page transition wait) and public entry rejection of unapproved
cross-page writes. Uses an injectable monotonic clock so tests run deterministically with zero real sleep.
"""

from __future__ import annotations

import copy
from pathlib import Path
from threading import Event
from typing import Any

import pytest

from automation_interpreter_fixture import run_interpreter
from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench.automation_flow import _seal_automation_revision
from jiuwenswarm.genesis_workbench.automation_runner import UnifiedAutomationRunner, WriteContract
from jiuwenswarm.genesis_workbench.automation_safety import ConfirmationTokenStore, TrialEvidenceStore
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from test_automation_m2_m3 import _compile_single_submit_doc, _upgrade_to_conditional_batch


NAMESPACE = "b" * 64
ORIGIN = "https://cert.local"


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(0.0, float(seconds))


def _build_records(total: int = 30) -> tuple[list[dict[str, Any]], list[str]]:
    records: list[dict[str, Any]] = []
    expected_ids: list[str] = []
    for i in range(1, total + 1):
        pending = (i % 10) in {1, 4, 7}
        rid = f"APPLY-{i:04d}"
        if pending:
            expected_ids.append(rid)
        records.append({"id": rid, "status": "待提交" if pending else "已回执"})
    return records, expected_ids


def _build_batch_doc(
    *,
    with_dialog: bool = True,
    max_pages: int = 150,
    max_rows: int = 2000,
    with_trailing_step: bool = True,
) -> dict[str, Any]:
    doc = _upgrade_to_conditional_batch(_compile_single_submit_doc(NAMESPACE), NAMESPACE, with_dialog=with_dialog)
    loop = doc["revision"]["definition"]["steps"][0]
    loop["max_pages"] = max_pages
    loop["max_rows"] = max_rows
    if with_trailing_step:
        doc["catalog"]["targets"]["t_trailing_export"] = {
            "label": "导出汇总",
            "cardinality": "one",
            "strategies": [{"by": "test_id", "value": "btn-trailing-export"}],
        }
        doc["revision"]["definition"]["steps"].append({
            "id": "step_trailing_export",
            "op": "browser.click",
            "target_ref": "t_trailing_export",
            "mutating": False,
        })
    ref = doc["revision"]["flow_ref"]
    return _seal_automation_revision(doc, namespace=NAMESPACE, task_id=ref["task_id"], next_revision=ref["revision"])


class PagedFaultDriver:
    """Deterministic multi-page table simulator with realistic pager telemetry and fault injection."""

    def __init__(
        self,
        records: list[dict[str, Any]],
        *,
        page_size: int = 10,
        fault: str | None = None,
        late_data_samples: int = 0,
        cancel_event: Event | None = None,
        cancel_on_poll: int | None = None,
    ) -> None:
        self.records = records
        self.page_size = page_size
        self.fault = fault
        self.late_data_samples = late_data_samples
        self.cancel_event = cancel_event
        self.cancel_on_poll = cancel_on_poll

        self.current_page = 1
        self.data_page = 1
        self.stale_polls_remaining = 0
        self.polls_since_turn = 0
        self.submitted_ids: list[str] = []
        self.next_clicks = 0
        self.trailing_clicks = 0
        self.confirm_clicks = 0
        self.dialog_open = False
        self.pending_row: dict[str, Any] | None = None
        self.total_rows_override: int | None = None

    @property
    def page_count(self) -> int:
        return max(1, (len(self.records) + self.page_size - 1) // self.page_size)

    def _slice(self, page: int) -> list[dict[str, Any]]:
        start = (page - 1) * self.page_size
        return self.records[start : start + self.page_size]

    def scan_table(self, _tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("highlightPlan"):
            return {"ok": True, "rows": [], "duplicateKeysDetected": False, "nextButtonState": "disabled"}

        if self.stale_polls_remaining > 0:
            self.stale_polls_remaining -= 1
            rows_source = self._slice(self.data_page)
            if self.stale_polls_remaining == 0:
                self.data_page = self.current_page
        else:
            rows_source = self._slice(self.data_page)

        if self.next_clicks > 0:
            self.polls_since_turn += 1
            if self.cancel_event is not None and self.cancel_on_poll == self.polls_since_turn:
                self.cancel_event.set()
            if self.fault == "mask_abort_during_wait" and self.polls_since_turn == 2:
                return {"ok": False, "status": "mask_interrupted", "maskControl": "abort_requested"}

        rows_out = []
        for idx, rec in enumerate(rows_source):
            cells: dict[str, str] = {}
            for col_ref, spec in (payload.get("columns") or {}).items():
                hdr = spec.get("header")
                if hdr == "申请编号":
                    cells[col_ref] = rec["id"]
                elif hdr == "状态":
                    cells[col_ref] = rec["status"]
            rows_out.append({
                "domIndex": idx,
                "rawKey": rec["id"],
                "tableInstance": "tbl-1",
                "recordVersion": "v1",
                "cells": cells,
                "cellMissing": [],
            })

        has_next = self.current_page < self.page_count
        next_state = "enabled" if has_next else "disabled"
        candidate_count = 1
        total_rows = self.total_rows_override if self.total_rows_override is not None else len(self.records)

        # Inject specific pager anomalies after page 1 rows are done
        page1_done = all(r["status"] != "待提交" for r in self._slice(1))
        if self.fault == "missing_next_with_remaining" and self.current_page == 1 and page1_done:
            next_state = "missing"
            candidate_count = 0
        elif self.fault == "missing_next_no_proof" and self.current_page == 1 and page1_done:
            next_state = "missing"
            candidate_count = 0
        elif self.fault == "ambiguous_next" and self.current_page == 1 and page1_done:
            next_state = "ambiguous"
            candidate_count = 2
        elif self.fault == "total_conflict_enabled_on_last" and self.current_page == self.page_count:
            next_state = "enabled"
        elif self.fault == "total_conflict_disabled_early" and self.current_page == 1 and page1_done:
            next_state = "disabled"
        elif self.fault == "short_last_page":
            total_rows = len(self.records) + 7
        elif self.fault == "snapshot_total_changed" and self.current_page == 2:
            total_rows = len(self.records) + 5

        pager: dict[str, Any] = {
            "current": None if self.fault == "missing_next_no_proof" else self.current_page,
            "pageCount": None if self.fault == "missing_next_no_proof" else self.page_count,
            "totalRows": None if self.fault == "missing_next_no_proof" else total_rows,
            "nextState": next_state,
            "candidateCount": candidate_count,
            "busy": False,
            "tableRef": "tbl-1",
            "queryRef": "q-1",
        }
        return {
            "ok": True,
            "pageUrl": f"https://cert.local/proofApply?page={self.current_page}",
            "rowCount": len(rows_out),
            "tableInstance": "tbl-1",
            "rows": rows_out,
            "duplicateKeysDetected": False,
            "nextButtonState": next_state,
            "pager": pager,
        }

    def exec_step(self, _tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        op = payload.get("op")
        strat_str = str(payload.get("strategies") or [])

        if op == "element_exists":
            if "el-message-box" in strat_str or "提示" in strat_str:
                return {"ok": True, "status": "applied", "observed": {"exists": self.dialog_open, "matchCount": 1 if self.dialog_open else 0}}
            return {"ok": True, "status": "applied", "observed": {"exists": True, "matchCount": 1}}

        if op == "browser.wait_for":
            return {"ok": True, "status": "applied", "observed": {"matchCount": 0}}

        if op == "browser.click":
            if payload.get("dryRun"):
                return {"ok": True, "status": "dry_run_matched", "observed": {"matchCount": 1}}

            if "btn-trailing-export" in strat_str:
                self.trailing_clicks += 1
                return {"ok": True, "status": "applied", "observed": {"matchCount": 1}}

            if "btn-next" in strat_str or "下一页" in strat_str:
                self.next_clicks += 1
                self.polls_since_turn = 0
                if self.fault == "next_click_failed":
                    return {"ok": False, "status": "not_found"}
                if self.fault == "no_page_progress":
                    return {"ok": True, "status": "applied", "observed": {"matchCount": 1}}
                if self.fault == "jump_1_to_3" and self.current_page == 1:
                    self.current_page = 3
                    self.data_page = 3
                    return {"ok": True, "status": "applied", "observed": {"matchCount": 1}}
                if self.fault == "jump_2_to_1" and self.current_page == 2:
                    self.current_page = 1
                    self.data_page = 1
                    return {"ok": True, "status": "applied", "observed": {"matchCount": 1}}
                if self.fault == "mask_abort_during_wait":
                    # Page hasn't finished transitioning yet; polling will hit mask abort
                    self.stale_polls_remaining = 10
                    return {"ok": True, "status": "applied", "observed": {"matchCount": 1}}
                if self.current_page >= self.page_count:
                    return {"ok": False, "status": "disabled"}
                prev_page = self.current_page
                self.current_page += 1
                if self.late_data_samples > 0:
                    self.data_page = prev_page
                    self.stale_polls_remaining = self.late_data_samples
                else:
                    self.data_page = self.current_page
                return {"ok": True, "status": "applied", "observed": {"matchCount": 1}}

            if "确定" in strat_str:
                self.confirm_clicks += 1
                if self.pending_row is not None:
                    self.pending_row["status"] = "待审核"
                    self.submitted_ids.append(self.pending_row["id"])
                    self.pending_row = None
                self.dialog_open = False
                return {"ok": True, "status": "applied", "observed": {"matchCount": 1}}

            if "withinRow" in payload:
                dom_idx = payload["withinRow"]["domIndex"]
                rec = self._slice(self.data_page)[dom_idx]
                rec["status"] = "待审核"
                self.submitted_ids.append(rec["id"])
                return {"ok": True, "status": "applied", "observed": {"matchCount": 1}}

        return {"ok": False, "status": "not_found"}


def _make_runner(tmp_path: Path, driver: PagedFaultDriver, clock: FakeClock) -> UnifiedAutomationRunner:
    return UnifiedAutomationRunner(
        driver=driver,
        run_store=RunStateStore(tmp_path / "runs"),
        sleep_fn=clock.sleep,
        clock_fn=clock,
    )


def test_a01_three_pages_nine_rows_and_100_pages_300_keys_zero_llm(tmp_path: Path):
    # Part 1: 3 pages x 10 rows = 30 rows, 9 matched
    records30, expected9 = _build_records(30)
    clock = FakeClock()
    driver30 = PagedFaultDriver(records30, page_size=10)
    doc = _build_batch_doc(with_dialog=False, with_trailing_step=True)
    runner = _make_runner(tmp_path / "p3", driver30, clock)
    res = run_interpreter(runner, document=doc, namespace=NAMESPACE, tab_id="tab_cert", execution_mode="execute")

    assert res["status"] == "completed"
    assert res["llm_calls"] == 0
    assert driver30.submitted_ids == expected9
    assert len(set(driver30.submitted_ids)) == 9
    assert driver30.next_clicks == 2
    assert driver30.trailing_clicks == 1
    trav = res["traversal"]["batch_rows_1"]
    assert trav["scope"] == "all_pages"
    assert trav["state"] == "exhausted"
    assert trav["confirmed_pages"] == 3
    assert trav["last_page"] == 3
    assert trav["expected_rows"] == 30
    assert trav["distinct_keys"] == 30
    assert trav["reason"] == "LAST_PAGE_CONFIRMED"
    assert runner.snapshot_result(res["run_id"], NAMESPACE)["traversal"] == res["traversal"]

    # Part 2: 100 pages x 10 rows = 1000 rows, 300 expected keys exact match
    records1000, expected300 = _build_records(1000)
    clock2 = FakeClock()
    driver1000 = PagedFaultDriver(records1000, page_size=10)
    runner2 = _make_runner(tmp_path / "p100", driver1000, clock2)
    res2 = run_interpreter(runner2, document=doc, namespace=NAMESPACE, tab_id="tab_cert", execution_mode="execute")

    assert res2["status"] == "completed"
    assert res2["llm_calls"] == 0
    assert driver1000.submitted_ids == expected300
    assert len(set(driver1000.submitted_ids)) == 300
    assert driver1000.next_clicks == 99
    assert res2["traversal"]["batch_rows_1"]["confirmed_pages"] == 100
    assert res2["traversal"]["batch_rows_1"]["distinct_keys"] == 1000


@pytest.mark.parametrize(
    ("fault", "expected_reason"),
    [
        ("missing_next_with_remaining", "PAGES_MISSING"),
        ("missing_next_no_proof", "PAGER_NOT_FOUND"),
        ("ambiguous_next", "PAGER_AMBIGUOUS"),
    ],
)
def test_a02_missing_or_ambiguous_next_pauses_and_blocks_trailing_step(tmp_path: Path, fault: str, expected_reason: str):
    records, expected9 = _build_records(30)
    clock = FakeClock()
    driver = PagedFaultDriver(records, page_size=10, fault=fault)
    doc = _build_batch_doc(with_dialog=False, with_trailing_step=True)
    runner = _make_runner(tmp_path, driver, clock)

    res = run_interpreter(runner, document=doc, namespace=NAMESPACE, tab_id="tab_cert", execution_mode="execute")
    assert res["status"] == "paused"
    assert res["stop_reason"] == expected_reason
    assert driver.submitted_ids == expected9[:3]
    assert driver.next_clicks == 0
    assert driver.trailing_clicks == 0
    trav = res["traversal"]["batch_rows_1"]
    assert trav["state"] == "blocked"
    assert trav["confirmed_pages"] == 1
    assert trav["reason"] == expected_reason


def test_a03_next_click_failure_pauses_once_without_retry(tmp_path: Path):
    records, expected9 = _build_records(30)
    clock = FakeClock()
    driver = PagedFaultDriver(records, page_size=10, fault="next_click_failed")
    doc = _build_batch_doc(with_dialog=False, with_trailing_step=True)
    runner = _make_runner(tmp_path, driver, clock)

    res = run_interpreter(runner, document=doc, namespace=NAMESPACE, tab_id="tab_cert", execution_mode="execute")
    assert res["status"] == "paused"
    assert res["stop_reason"] in {"PAGER_ACTION_FAILED", "WORKBENCH_TARGET_UNVERIFIED"}
    assert driver.submitted_ids == expected9[:3]
    assert driver.next_clicks == 1
    assert driver.trailing_clicks == 0
    assert res["traversal"]["batch_rows_1"]["confirmed_pages"] == 1
    assert res["traversal"]["batch_rows_1"]["state"] == "blocked"


def test_a04_no_page_progress_clicks_once_and_pauses_after_wait(tmp_path: Path):
    records, expected9 = _build_records(30)
    clock = FakeClock()
    driver = PagedFaultDriver(records, page_size=10, fault="no_page_progress")
    doc = _build_batch_doc(with_dialog=False, with_trailing_step=True)
    runner = _make_runner(tmp_path, driver, clock)

    res = run_interpreter(runner, document=doc, namespace=NAMESPACE, tab_id="tab_cert", execution_mode="execute")
    assert res["status"] == "paused"
    assert res["stop_reason"] == "NO_PAGE_PROGRESS"
    assert driver.submitted_ids == expected9[:3]
    assert driver.next_clicks == 1
    assert driver.trailing_clicks == 0
    trav = res["traversal"]["batch_rows_1"]
    assert trav["confirmed_pages"] == 1
    assert trav["last_page"] == 1
    assert trav["state"] == "blocked"
    assert trav["reason"] == "NO_PAGE_PROGRESS"


@pytest.mark.parametrize(("fault", "expected_confirmed", "expected_submits"), [
    ("jump_1_to_3", 1, 3),
    ("jump_2_to_1", 2, 6),
])
def test_a05_page_gap_stops_before_processing_wrong_page(
    tmp_path: Path, fault: str, expected_confirmed: int, expected_submits: int,
):
    records, expected9 = _build_records(30)
    clock = FakeClock()
    driver = PagedFaultDriver(records, page_size=10, fault=fault)
    doc = _build_batch_doc(with_dialog=False, with_trailing_step=True)
    runner = _make_runner(tmp_path, driver, clock)

    res = run_interpreter(runner, document=doc, namespace=NAMESPACE, tab_id="tab_cert", execution_mode="execute")
    assert res["status"] == "paused"
    assert res["stop_reason"] == "COLLECTION_PAGE_GAP"
    assert driver.submitted_ids == expected9[:expected_submits]
    assert driver.trailing_clicks == 0
    assert res["traversal"]["batch_rows_1"]["confirmed_pages"] == expected_confirmed
    assert res["traversal"]["batch_rows_1"]["state"] == "blocked"


def test_a06_late_arriving_stale_data_waits_for_stability_without_reclick(tmp_path: Path):
    records, expected9 = _build_records(30)
    clock = FakeClock()
    # Page number updates immediately on click, old data lingers for 2 probes, then new data stabilizes
    driver = PagedFaultDriver(records, page_size=10, late_data_samples=2)
    doc = _build_batch_doc(with_dialog=False, with_trailing_step=True)
    runner = _make_runner(tmp_path, driver, clock)

    res = run_interpreter(runner, document=doc, namespace=NAMESPACE, tab_id="tab_cert", execution_mode="execute")
    assert res["status"] == "completed"
    assert driver.submitted_ids == expected9
    assert len(set(driver.submitted_ids)) == 9
    assert driver.next_clicks == 2  # Exactly 1 click per page transition!
    assert driver.trailing_clicks == 1
    assert res["traversal"]["batch_rows_1"]["confirmed_pages"] == 3
    assert res["traversal"]["batch_rows_1"]["state"] == "exhausted"


def test_a09_limits_and_total_or_snapshot_conflicts_never_report_completed(tmp_path: Path):
    # 1. max_pages=2 on 3-page table -> PAGE_LIMIT_REACHED (paused, limited)
    records, expected9 = _build_records(30)
    clock = FakeClock()
    driver = PagedFaultDriver(copy.deepcopy(records), page_size=10)
    doc_p2 = _build_batch_doc(with_dialog=False, max_pages=2, with_trailing_step=True)
    runner = _make_runner(tmp_path / "maxp", driver, clock)
    res_p2 = run_interpreter(runner, document=doc_p2, namespace=NAMESPACE, tab_id="tab_cert", execution_mode="execute")
    assert res_p2["status"] == "paused"
    assert res_p2["stop_reason"] == "PAGE_LIMIT_REACHED"
    assert driver.submitted_ids == expected9[:6]
    assert driver.trailing_clicks == 0
    assert res_p2["traversal"]["batch_rows_1"]["state"] == "limited"
    assert res_p2["traversal"]["batch_rows_1"]["confirmed_pages"] == 2

    # 2. max_rows=5 on 3-page table -> MAX_ROWS_REACHED (paused, limited)
    driver_r5 = PagedFaultDriver(copy.deepcopy(records), page_size=10)
    doc_r5 = _build_batch_doc(with_dialog=False, max_rows=5, with_trailing_step=True)
    runner_r5 = _make_runner(tmp_path / "maxr", driver_r5, FakeClock())
    res_r5 = run_interpreter(runner_r5, document=doc_r5, namespace=NAMESPACE, tab_id="tab_cert", execution_mode="execute")
    assert res_r5["status"] == "paused"
    assert res_r5["stop_reason"] == "MAX_ROWS_REACHED"
    assert driver_r5.submitted_ids == expected9[:5]
    assert driver_r5.trailing_clicks == 0
    assert res_r5["traversal"]["batch_rows_1"]["state"] == "limited"

    # 3. Total/last-page conflicts & snapshot total change -> paused
    for fault, code in [
        ("short_last_page", "PAGES_MISSING"),
        ("total_conflict_enabled_on_last", "COLLECTION_TOTAL_CONFLICT"),
        ("total_conflict_disabled_early", "COLLECTION_TOTAL_CONFLICT"),
        ("snapshot_total_changed", "COLLECTION_SNAPSHOT_CHANGED"),
    ]:
        drv = PagedFaultDriver(copy.deepcopy(records), page_size=10, fault=fault)
        doc_c = _build_batch_doc(with_dialog=False, with_trailing_step=True)
        run_c = _make_runner(tmp_path / fault, drv, FakeClock())
        res_c = run_interpreter(run_c, document=doc_c, namespace=NAMESPACE, tab_id="tab_cert", execution_mode="execute")
        assert res_c["status"] == "paused"
        assert res_c["stop_reason"] == code
        assert drv.trailing_clicks == 0


def test_a24_cancel_and_mask_abort_during_page_stabilization_stop_without_page2_writes(tmp_path: Path):
    records, expected9 = _build_records(30)
    doc = _build_batch_doc(with_dialog=False, with_trailing_step=True)

    # 1. Cancel event set during stabilization polling
    cancel_ev = Event()
    drv1 = PagedFaultDriver(
        copy.deepcopy(records), page_size=10, late_data_samples=5, cancel_event=cancel_ev, cancel_on_poll=2,
    )
    runner1 = _make_runner(tmp_path / "cancel", drv1, FakeClock())
    runner1.cancel_event = cancel_ev
    res1 = run_interpreter(runner1, document=doc, namespace=NAMESPACE, tab_id="tab_cert", execution_mode="execute")
    assert res1["status"] == "paused"
    assert drv1.submitted_ids == expected9[:3]
    assert drv1.next_clicks == 1
    assert drv1.trailing_clicks == 0

    # 2. Mask abort during stabilization polling
    drv2 = PagedFaultDriver(copy.deepcopy(records), page_size=10, fault="mask_abort_during_wait")
    runner2 = _make_runner(tmp_path / "mask", drv2, FakeClock())
    res2 = run_interpreter(runner2, document=doc, namespace=NAMESPACE, tab_id="tab_cert", execution_mode="execute")
    assert res2["status"] == "aborted"
    assert res2["stop_reason"] == "MASK_ABORTED"
    assert drv2.submitted_ids == expected9[:3]
    assert drv2.next_clicks == 1
    assert drv2.trailing_clicks == 0


def test_public_entry_rejects_unapproved_cross_page_write(tmp_path: Path):
    """Public preflight/execute must continue rejecting pagination.mode == 'next_button' writes with 0 dispatches."""
    records, _ = _build_records(30)
    doc = _build_batch_doc(with_dialog=False, with_trailing_step=False)
    def_digest = doc["revision"]["flow_ref"]["definition_digest"]
    driver = PagedFaultDriver(records, page_size=10)
    runner = UnifiedAutomationRunner(
        driver=driver,
        run_store=RunStateStore(tmp_path / "pub"),
        evidence_store=TrialEvidenceStore(tmp_path / "pub", NAMESPACE),
        sleep_fn=lambda _: None,
    )
    runner.application_binding = {"owner": "op-a4", "app_id": "app_cert"}
    runner.token_store = ConfirmationTokenStore(tmp_path / "pub", NAMESPACE)
    runner.write_contracts[("op-a4", "app_cert", ORIGIN, def_digest)] = WriteContract(
        "submit",
        lambda r: {**r, "status": "ready" if r["phase"] == "before" else "confirmed", "proof": "p1", "version": "v1"},
    )
    # Dry-run succeeds on current page with 0 writes
    dry = runner.execute(
        document=doc, namespace=NAMESPACE, tab_id="tab_cert", expected_origin=ORIGIN, execution_mode="dry_run",
    )
    assert dry["status"] == "completed" and driver.submitted_ids == []

    # Public preflight for next_button write MUST fail closed
    with pytest.raises(WorkbenchError) as exc_pre:
        runner.preflight(
            document=doc, namespace=NAMESPACE, tab_id="tab_cert", expected_origin=ORIGIN,
            inputs={}, execution_mode="execute", sample_limit=3, dataset_id=None,
        )
    assert exc_pre.value.code == "WORKBENCH_DRAFT_INVALID"
    assert driver.submitted_ids == [] and driver.next_clicks == 0
