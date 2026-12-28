"""A-6 cross-consumer consistency (A12), evidence truth (A28), and section 14.4 performance baseline tests."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import time
import tracemalloc
from typing import Any

import openpyxl
import pytest

from automation_interpreter_fixture import run_interpreter
from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench.automation_runner import (
    RowLedger,
    UnifiedAutomationRunner,
    build_readonly_write_contract,
    build_run_receipt,
)
from jiuwenswarm.genesis_workbench.automation_safety import export_ledger_xlsx
from jiuwenswarm.genesis_workbench.datasets import save_dataset
from jiuwenswarm.genesis_workbench.verification import Metric, Source, TaskContract, TurnEvidence
from test_automation_a2 import NAMESPACE, ORIGIN
from test_automation_a3 import approve, setup_batch
from test_automation_pagination_failures import (
    FakeClock,
    PagedFaultDriver,
    _build_batch_doc,
    _build_records,
)


def _read_xlsx_summary(raw_bytes: bytes) -> dict[str, Any]:
    wb = openpyxl.load_workbook(BytesIO(raw_bytes))
    ws = wb["运行摘要"]
    return {row[0]: row[1] for row in ws.iter_rows(min_row=2, values_only=True) if row[0] is not None}


def test_a12_first_return_refresh_replay_resolve_and_export_consistency(tmp_path: Path):
    """First return, snapshot refresh, idempotent replay, post-resolution snapshot, and Excel export must agree."""
    runner, args, saved = setup_batch(tmp_path / "a12", count=4)
    defn = args["document"]["revision"]["flow_ref"]["definition_digest"]

    biz: dict[str, dict[str, Any]] = {
        f"order-{i}": {"business_id": f"order-{i}", "org_id": "org-a12", "state": "open", "version": "v1", "proof": f"init-{i}"}
        for i in range(4)
    }
    orig_exec = runner.driver.exec_step

    def biz_exec(tab, payload):
        res = orig_exec(tab, payload)
        if payload.get("op") == "browser.click" and not payload.get("dryRun"):
            k = runner.driver.current
            if k == "order-0":
                biz[k].update({"state": "posted", "version": "v2", "proof": "rcpt-0"})
            elif k == "order-1":
                biz[k].update({"state": "rejected", "version": "v1", "proof": "rej-1"})
            # order-2 stays "open" -> unknown_outcome; order-3 never started!
        return res

    runner.driver.exec_step = biz_exec

    def query_biz(req: dict[str, Any]) -> dict[str, Any] | None:
        key = (req.get("row") or {}).get("key")
        if req["phase"] == "before" and key:
            runner.driver.current = key
        rec = biz.get(key or "")
        if not rec:
            # Resolve phase passes hmac key without raw row; map by operation/evidence
            if req["phase"] == "resolve" and req.get("evidence_ref") == "rcpt-2-verified":
                return {
                    "business_id": "order-2", "org_id": "org-a12", "state": "posted",
                    "version": "v2", "proof": "rcpt-2-verified", "evidence_ref": "rcpt-2-verified",
                }
            return None
        return {**rec, "operation_id": req.get("operation_id"), "value_digest": req.get("value")}

    runner.write_contracts[("A", "app_orders", ORIGIN, defn)] = build_readonly_write_contract(
        action="save-order",
        query_record=query_biz,
        ready_states=frozenset({"open"}),
        target_states=frozenset({"posted"}),
        rejected_states=frozenset({"rejected"}),
        expected_org="org-a12",
    )

    runner.execute(**{**args, "execution_mode": "dry_run"})
    approved = approve(runner, args)
    first = runner.execute(**approved)

    # 1. First return
    assert first["status"] == "paused"
    assert first["outcome_summary"] == {
        "prior_confirmed": 0,
        "succeeded": 1,
        "failed": 1,
        "skipped_condition": 0,
        "uncertain": 0,
        "unknown_outcome": 1,
        "not_started": 1,
    }
    assert saved == ["order-0", "order-1", "order-2"]

    # 2. Refresh (snapshot_result) matches first return identically
    refreshed = runner.snapshot_result(first["run_id"], NAMESPACE)
    assert refreshed["status"] == first["status"]
    assert refreshed["stop_reason"] == first["stop_reason"]
    assert refreshed["outcome_summary"] == first["outcome_summary"]
    assert refreshed["counters"] == first["counters"]

    # 3. Same-request replay matches identically with ZERO additional side effects
    replayed = runner.execute(**approved)
    assert replayed["replayed"] is True
    assert replayed["status"] == first["status"]
    assert replayed["outcome_summary"] == first["outcome_summary"]
    assert saved == ["order-0", "order-1", "order-2"]

    # 4. Exported Excel matches canonical receipt (never "正常完成", preserves explicit 0s)
    state = runner.run_store.get_state(first["run_id"])
    ledger = RowLedger(runner.run_store._resolve_run_dir(first["run_id"]) / "ledger.jsonl", recover_dangling=False)
    receipt = build_run_receipt(first["run_id"], state, ledger)
    xlsx_before = _read_xlsx_summary(export_ledger_xlsx(
        run_id=first["run_id"], state=state,
        ledger_rows=[r for r in ledger.entries if r.get("phase") == "final"],
        receipt=receipt,
    ))
    assert xlsx_before["当前状态"] == "paused"
    assert xlsx_before["停止原因"] != "正常完成"
    assert xlsx_before["前次已确认(prior_confirmed)"] == 0
    assert xlsx_before["本次成功(outcome.succeeded)"] == 1
    assert xlsx_before["明确拒绝/失败(outcome.failed)"] == 1
    assert xlsx_before["待核对(outcome.unknown_outcome)"] == 1
    assert xlsx_before["未开始(outcome.not_started)"] == 1

    # 5. Human resolution updates snapshot AND exported Excel consistently
    unknown_row = next(r for r in first["ledger_preview"] if r["outcome"] == "unknown_outcome")
    resolved = runner.resolve_unknown_row(
        run_id=first["run_id"],
        namespace=NAMESPACE,
        row_key_hash=unknown_row["row_key_hash"],
        resolution="mark_succeeded",
        evidence_ref="rcpt-2-verified",
    )
    assert resolved["outcome_summary"]["succeeded"] == 2
    assert resolved["outcome_summary"]["unknown_outcome"] == 0
    after_refresh = runner.snapshot_result(first["run_id"], NAMESPACE)
    assert after_refresh["outcome_summary"] == resolved["outcome_summary"]
    state_after = runner.run_store.get_state(first["run_id"])
    ledger_after = RowLedger(runner.run_store._resolve_run_dir(first["run_id"]) / "ledger.jsonl", recover_dangling=False)
    xlsx_after = _read_xlsx_summary(export_ledger_xlsx(
        run_id=first["run_id"], state=state_after,
        ledger_rows=[r for r in ledger_after.entries if r.get("phase") == "final"],
        receipt=build_run_receipt(first["run_id"], state_after, ledger_after),
    ))
    assert xlsx_after["本次成功(outcome.succeeded)"] == 2
    assert xlsx_after["待核对(outcome.unknown_outcome)"] == 0
    assert xlsx_after["未开始(outcome.not_started)"] == 1


def test_a12_export_preserves_explicit_zero_vs_null_and_legacy_notice():
    # Null last_page/expected_rows -> "未知", explicit distinct_keys=0 -> 0
    raw = export_ledger_xlsx(
        run_id="run_trav_null",
        state={"status": "paused", "execution_mode": "execute", "stop_reason": "PAGER_NOT_FOUND"},
        ledger_rows=[],
        receipt={
            "status": "paused",
            "execution_mode": "execute",
            "stop_reason": "PAGER_NOT_FOUND",
            "counters": {},
            "traversal": {
                "batch_rows_1": {
                    "scope": "all_pages",
                    "state": "blocked",
                    "confirmed_pages": 1,
                    "last_page": None,
                    "expected_rows": None,
                    "distinct_keys": 0,
                    "reason": "PAGER_NOT_FOUND",
                },
            },
        },
    )
    summary = _read_xlsx_summary(raw)
    assert summary["遍历[batch_rows_1]最后确认页码(last_page)"] == "未知"
    assert summary["遍历[batch_rows_1]预期总行数(expected_rows)"] == "未知"
    assert summary["遍历[batch_rows_1]去重业务键数(distinct_keys)"] == 0

    # Legacy run without outcome_summary or traversal
    legacy_raw = export_ledger_xlsx(
        run_id="run_legacy_1",
        state={"status": "paused", "execution_mode": "execute", "stop_reason": None, "counters": {}},
        ledger_rows=[],
    )
    legacy_sum = _read_xlsx_summary(legacy_raw)
    assert legacy_sum["停止原因"] == "未知"
    assert legacy_sum["覆盖与统计口径"] == "旧版运行，覆盖范围未记录"


def test_a28_stale_banner_late_rejection_missing_file_and_pure_data_zero_llm(tmp_path: Path):
    # 1. Stale page success banner cannot prove new write; late business rejection is NOT auto-resubmitted
    runner, args, saved = setup_batch(tmp_path / "a28_rej", count=1)
    defn = args["document"]["revision"]["flow_ref"]["definition_digest"]
    orig_exec = runner.driver.exec_step

    def banner_exec(tab, payload):
        res = orig_exec(tab, payload)
        if payload.get("op") == "browser.click":
            # Page DOM shows an old green banner even though business system rejects the op!
            return {**res, "observed": {**(res.get("observed") or {}), "bannerText": "保存成功"}}
        return res

    def query_a28(req: dict[str, Any]) -> dict[str, Any]:
        if req["phase"] == "before":
            runner.driver.current = (req.get("row") or {}).get("key")
        return {
            "business_id": "order-0",
            "org_id": "org-1",
            "state": "open" if req["phase"] == "before" else "rejected",
            "version": "v1",
            "proof": "late-reject-422",
            "operation_id": req.get("operation_id"),
            "value_digest": req.get("value"),
        }

    runner.driver.exec_step = banner_exec
    runner.write_contracts[("A", "app_orders", ORIGIN, defn)] = build_readonly_write_contract(
        action="save-order",
        query_record=query_a28,
        ready_states=frozenset({"open"}),
        target_states=frozenset({"posted"}),
        rejected_states=frozenset({"rejected"}),
        expected_org="org-1",
    )
    runner.execute(**{**args, "execution_mode": "dry_run"})
    res = runner.execute(**approve(runner, args))
    assert res["status"] != "completed"
    assert res["outcome_summary"]["succeeded"] == 0
    assert res["outcome_summary"]["failed"] == 1
    assert saved == ["order-0"]  # Dispatched once, NEVER auto-resubmitted on rejection!

    # 2. Missing required deliverable file -> TurnEvidence marks incomplete; pure data verify uses 0 LLM / 0 screenshots
    sess = tmp_path / "a28_ev"
    sess.mkdir(parents=True)
    meta, _, _ = save_dataset(
        sess,
        json.dumps([{"id": "1", "amt": 100}, {"id": "2", "amt": 200}]),
        name="订单",
        source_app_id="app_a",
        source_url="https://a.example.com/orders",
        pages_fetched=1,
        source_kind="api_capture",
        source_tab_id="tab_" + "a" * 32,
        coverage={"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 2},
        collection={
            "terminated": True,
            "scope_digest": "c" * 64,
            "scope_values": {},
            "scope_fields": [],
            "grain": "row",
            "key_path": "id",
        },
    )
    contract = TaskContract.parse({
        "version": 2,
        "sources": [{
            "app_id": "app_a",
            "tab_id": "tab_" + "a" * 32,
            "url": "https://a.example.com/orders",
            "scope_values": {},
            "scope_digest": "c" * 64,
            "grain": "row",
            "key_path": "id",
        }],
        "metrics": [{"metric": "count"}],
        "comparisons": [],
        "formats": ["docx"],
        "charts": False,
    })
    ev = TurnEvidence(
        contract=contract,
        turn_id="wbt_a28",
        sources={meta["dataset_id"]: meta},
        deliveries=[],  # Missing required docx!
    )
    verdict = ev.evaluate(sess, "统计订单总数并生成 Word 报告", has_answer=True)
    assert verdict["status"] == "incomplete"
    assert "docx" in verdict["missing"]


def test_section_14_4_performance_baseline_single_page_vs_100_pages_1000_rows(tmp_path: Path):
    """Compare single-page (10 rows) vs 100-page (1000 rows) throughput, memory, bridge calls, and 0 LLM calls."""
    doc = _build_batch_doc(with_dialog=False, with_trailing_step=False)
    ns = "b" * 64
    metrics: dict[str, dict[str, Any]] = {}

    for label, total_rows, expected_ok in [("single_page_10", 10, 3), ("hundred_pages_1000", 1000, 300)]:
        records, expected_ids = _build_records(total_rows)
        clock = FakeClock()
        driver = PagedFaultDriver(records, page_size=10)
        scan_calls = 0
        orig_scan = driver.scan_table

        def counting_scan(tab, payload):
            nonlocal scan_calls
            scan_calls += 1
            return orig_scan(tab, payload)

        driver.scan_table = counting_scan
        runner = UnifiedAutomationRunner(
            driver=driver,
            run_store=RunStateStore(tmp_path / label),
            sleep_fn=clock.sleep,
            clock_fn=clock,
        )
        tracemalloc.start()
        t0 = time.perf_counter()
        res = run_interpreter(runner, document=doc, namespace=ns, tab_id="tab_cert", execution_mode="execute")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        assert res["status"] == "completed"
        assert res["llm_calls"] == 0
        assert driver.submitted_ids == expected_ids
        assert len(driver.submitted_ids) == expected_ok
        metrics[label] = {
            "elapsed_ms": round(elapsed_ms, 2),
            "peak_kb": round(peak_bytes / 1024.0, 1),
            "scan_calls": scan_calls,
            "next_clicks": driver.next_clicks,
        }

    # Bridge scans per page must stay O(1) bounded (not O(N^2) re-scanning):
    # Skipping non-matching rows in place keeps 100 pages with 3 matched rows/page <= 900 scans.
    print(f"[SECTION_14_4_METRICS] {json.dumps(metrics, ensure_ascii=False)}")
    assert metrics["hundred_pages_1000"]["scan_calls"] <= 900
    assert metrics["hundred_pages_1000"]["next_clicks"] == 99
    assert metrics["hundred_pages_1000"]["elapsed_ms"] < 15000.0


def test_a12_chat_automation_flow_partial_run_is_not_reported_ok(tmp_path: Path):
    """Blocked traversal and failed readonly runs must never yield strict_ok=True and must match snapshot/export."""
    records, _ = _build_records(25)
    for rec in records[:10]:
        rec["status"] = "已回执"
    driver = PagedFaultDriver(records, page_size=10, fault="missing_next_with_remaining")
    clock = FakeClock()
    run_store = RunStateStore(tmp_path / "chat_flow")
    ns = "b" * 64
    runner = UnifiedAutomationRunner(driver=driver, run_store=run_store, sleep_fn=clock.sleep, clock_fn=clock)
    doc = _build_batch_doc(with_dialog=False, with_trailing_step=False)
    res = run_interpreter(runner, document=doc, namespace=ns, tab_id="tab_cert", execution_mode="execute")
    assert res["status"] == "paused"
    assert res["stop_reason"] == "PAGES_MISSING"
    assert res["traversal"]["batch_rows_1"]["state"] == "blocked"
    assert res["traversal"]["batch_rows_1"]["confirmed_pages"] == 1
    # Verify canonical receipt matches runtime_bridge chat automation_flow strict ok rule
    outcome = res.get("outcome_summary")
    trav = res.get("traversal") or {}
    has_incomplete_trav = any(isinstance(v, dict) and v.get("state") in {"blocked", "limited"} for v in trav.values())
    strict_ok = (
        res.get("status") == "completed"
        and not has_incomplete_trav
        and not (
            isinstance(outcome, dict)
            and any(int(outcome.get(k) or 0) > 0 for k in ("failed", "uncertain", "unknown_outcome", "not_started"))
        )
    )
    assert strict_ok is False
    # Snapshot refresh & Excel export agree 100%
    snap = runner.snapshot_result(res["run_id"], ns)
    assert snap["status"] == "paused"
    assert snap["stop_reason"] == "PAGES_MISSING"
    assert snap["traversal"] == res["traversal"]
    state = run_store.get_state(res["run_id"])
    ledger = RowLedger(run_store._resolve_run_dir(res["run_id"]) / "ledger.jsonl", recover_dangling=False)
    summary = _read_xlsx_summary(export_ledger_xlsx(
        run_id=res["run_id"],
        state=state,
        ledger_rows=[r for r in ledger.entries if r.get("phase") == "final"],
        receipt=build_run_receipt(res["run_id"], state, ledger),
    ))
    assert summary["当前状态"] == "paused"
    assert summary["停止原因"] == "PAGES_MISSING"
    assert summary["遍历[batch_rows_1]已确认页数(confirmed_pages)"] == 1
