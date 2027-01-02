"""Round 3B acceptance tests: DOM short-code classification, D-3 failure wiring, shared budget & short-cycle loop guard.

Covers: G1-07, G1-08, G1-09, G2-01, G2-02, G2-03, G2-04, G2-10, G2-11, G2-18, G2-19, G2-30 (budget).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Any

import pytest

from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench.automation_flow import _seal_automation_revision
from jiuwenswarm.genesis_workbench.automation_runner import (
    RowLedger,
    UnifiedAutomationRunner,
    build_run_receipt,
    decide_run_status,
)
from jiuwenswarm.genesis_workbench.recovery_policy import (
    ActionLoopGuard,
    RecoveryBudget,
    choose_recovery,
    classify_failure_evidence,
)
from test_automation_a2 import NAMESPACE, ORIGIN


def test_g1_07_g1_08_loop_guard_stagnation_ab_oscillation_abc_cycle_and_scope_isolation():
    guard = ActionLoopGuard(hint_threshold=3, block_threshold=5)

    # 1. G1-07: Rotating random refs cannot reset stagnation -> hint at 3, block at 5; switching target works!
    outcomes = []
    for i in range(1, 6):
        v = guard.check_and_record(
            action="browser_click",
            business_object="tab_1",
            query_digest="q1",
            page_pos="p1",
            intent="submit_order",
            progressed=False,
            ref=f"e_rand_{i}",
        )
        outcomes.append((v["action"], v["reason"]))
    assert outcomes == [
        ("allow", None),
        ("allow", None),
        ("hint", "STAGNATION_WARNING"),
        ("hint", "STAGNATION_WARNING"),
        ("block", "STAGNATION_LIMIT_REACHED"),
    ]
    # Different valid target (or progress) is allowed cleanly
    v_new = guard.check_and_record(
        action="browser_click",
        business_object="tab_1",
        query_digest="q1",
        page_pos="p1",
        intent="other_valid_selector",
        progressed=True,
        ref="e_ok",
    )
    assert v_new["action"] == "allow"

    # 2. G1-08: A -> B -> A -> B oscillation blocks immediately
    g_osc = ActionLoopGuard()
    for pos in ("p1", "p2", "p1"):
        assert g_osc.check_and_record(
            action="browser_click", business_object="tab_1", query_digest="q1",
            page_pos=pos, intent="nav", progressed=False,
        )["action"] == "allow"
    v_ab = g_osc.check_and_record(
        action="browser_click", business_object="tab_1", query_digest="q1",
        page_pos="p2", intent="nav", progressed=False,
    )
    assert v_ab["action"] == "block" and v_ab["reason"] == "OSCILLATION_DETECTED"

    # 3. G1-08: ABC period-3 cycle hints on first full repeat, blocks on next repeat; distinct tab unaffected!
    g_abc = ActionLoopGuard(hint_threshold=10, block_threshold=20)
    for pos in ("A", "B", "C", "A", "B"):
        assert g_abc.check_and_record(
            action="browser_click", business_object="tab_1", query_digest="q1",
            page_pos=pos, intent=f"step_{pos}", progressed=False,
        )["action"] == "allow"
    v_c1 = g_abc.check_and_record(
        action="browser_click", business_object="tab_1", query_digest="q1",
        page_pos="C", intent="step_C", progressed=False,
    )
    assert v_c1["action"] == "hint" and v_c1["reason"] == "CYCLE_DETECTED_3"
    # Unrelated tab_2 is NOT polluted by tab_1's cycle!
    assert g_abc.check_and_record(
        action="browser_click", business_object="tab_2", query_digest="q1",
        page_pos="C", intent="step_C", progressed=False,
    )["action"] == "allow"
    # Second ABC repeat in tab_1 blocks!
    for pos in ("A", "B"):
        g_abc.check_and_record(
            action="browser_click", business_object="tab_1", query_digest="q1",
            page_pos=pos, intent=f"step_{pos}", progressed=False,
        )
    v_c2 = g_abc.check_and_record(
        action="browser_click", business_object="tab_1", query_digest="q1",
        page_pos="C", intent="step_C", progressed=False,
    )
    assert v_c2["action"] == "block" and v_c2["reason"] == "CYCLE_DETECTED_3"

    # 4. G1-08: Same "click" succeeding across distinct business orders NEVER false-stops!
    g_orders = ActionLoopGuard()
    for idx in range(10):
        v_ord = g_orders.check_and_record(
            action="browser_click", business_object=f"ORD-{idx}", query_digest="q1",
            page_pos="p1", intent="approve", progressed=True,
        )
        assert v_ord["action"] == "allow"


def test_g2_02_g2_11_g2_18_dom_shortcodes_missing_dispatch_and_occlusion_classification():
    # DOM short codes map accurately
    assert classify_failure_evidence({"effect": "read", "dispatch": "not_dispatched", "reason": "not_found"})["reason"] == "ELEMENT_NOT_FOUND"
    assert classify_failure_evidence({"effect": "read", "dispatch": "not_dispatched", "reason": "ambiguous"})["reason"] == "TARGET_AMBIGUOUS"
    assert classify_failure_evidence({"effect": "read", "dispatch": "not_dispatched", "reason": "occluded"})["category"] == "occluded"
    assert classify_failure_evidence({"effect": "read", "dispatch": "not_dispatched", "reason": "scope_missing"})["category"] == "source_changed"

    # Missing dispatch on potential write MUST stay write_unknown (NEVER heal or retry dispatch!)
    ev_missing_disp = classify_failure_evidence({"effect": "business_write", "reason": "not_found"})
    assert ev_missing_disp["category"] == "write_unknown"
    budget = RecoveryBudget(max_model_calls=0, max_vision_calls=0, max_readonly_retries=2)
    dec_write = choose_recovery(ev_missing_disp, budget, has_candidates=True, vision_egress_allowed=False)
    assert dec_write["next_action"] == "verify_readonly"
    assert dec_write["allow_retry_dispatch"] is False

    # Occluded -> ask_user, 0 screenshots, 0 retry
    dec_occ = choose_recovery(
        classify_failure_evidence({"effect": "read", "dispatch": "not_dispatched", "reason": "occluded"}),
        budget,
        has_candidates=True,
    )
    assert dec_occ["next_action"] == "ask_user"
    assert dec_occ["skip_reason"] == "occluded"
    assert dec_occ["allow_screenshot"] is False

    # Security gate (CAPTCHA / MFA / auth_expired) -> ask_user, 0 screenshots
    for raw in (
        {"effect": "read", "dispatch": "not_dispatched", "reason": "CAPTCHA_REQUIRED"},
        {"effect": "read", "dispatch": "not_dispatched", "http_status": 401, "reason": "HTTP_401"},
        {"effect": "read", "dispatch": "not_dispatched", "http_status": 403, "reason": "HTTP_403"},
    ):
        dec = choose_recovery(classify_failure_evidence(raw), budget, has_candidates=True)
        assert dec["next_action"] == "ask_user"
        assert dec["allow_screenshot"] is False


def test_g2_03_g2_30_shared_budget_concurrency_backoff_and_restart_persistence():
    now = [100.0]
    cancel = Event()
    parent = RecoveryBudget(
        max_model_calls=0,
        max_vision_calls=0,
        max_readonly_retries=1,
        deadline_monotonic=110.0,
        cancel_event=cancel,
        clock_fn=lambda: now[0],
    )
    # 429 backoff within remaining (5s < 10s) allowed; backoff >= remaining (12s) or negative rejected!
    ev_429_ok = classify_failure_evidence({"effect": "read", "dispatch": "not_dispatched", "http_status": 429, "retry_after_s": 5.0})
    assert choose_recovery(ev_429_ok, parent)["next_action"] == "retry_readonly"
    ev_429_over = classify_failure_evidence({"effect": "read", "dispatch": "not_dispatched", "http_status": 429, "retry_after_s": 12.0})
    assert choose_recovery(ev_429_over, parent)["next_action"] == "stop"
    ev_429_neg = classify_failure_evidence({"effect": "read", "dispatch": "not_dispatched", "http_status": 429, "retry_after_s": -1.0})
    assert choose_recovery(ev_429_neg, parent)["next_action"] == "stop"

    # G2-30: Parent + 2 delegates race concurrently for the single remaining readonly_retry -> AT MOST 1 granted!
    d1 = parent.create_shared_child(max_readonly_retries=1)
    d2 = parent.create_shared_child(max_readonly_retries=1)
    with ThreadPoolExecutor(max_workers=3) as pool:
        futs = [
            pool.submit(parent.acquire, "readonly_retry", caller="main"),
            pool.submit(d1.acquire, "readonly_retry", caller="delegate_1"),
            pool.submit(d2.acquire, "readonly_retry", caller="delegate_2"),
        ]
        results = [f.result() for f in futs]
    granted = [r for r in results if r["granted"]]
    assert len(granted) == 1
    assert parent.remaining("readonly_retry") == 0
    assert d1.remaining("readonly_retry") == 0
    assert d2.remaining("readonly_retry") == 0

    # Restart persistence: exporting & restoring usage NEVER refreshes quota!
    exported = parent.export_usage()
    restarted = RecoveryBudget(max_model_calls=0, max_vision_calls=0, max_readonly_retries=1, clock_fn=lambda: now[0])
    restarted.restore_usage(exported)
    assert restarted.remaining("readonly_retry") == 0
    assert restarted.acquire("readonly_retry", caller="after_restart")["granted"] is False


def test_g2_04_unknown_write_suppresses_heal_card_in_status_and_projection(tmp_path: Path):
    # 1. decide_run_status: unknown_outcome ALWAYS wins over HEAL_SUGGESTED
    st, reason = decide_run_status(
        ok_all=False,
        err_all="HEAL_SUGGESTED",
        stop_reason="HEAL_SUGGESTED",
        execution_mode="execute",
        counters={"unknown_outcome": 1},
        traversal=None,
    )
    assert st == "paused"

    # 2. build_run_receipt strips any stale active_heal when ledger has unknown_outcome
    ledger_path = tmp_path / "ledger.jsonl"
    ledger = RowLedger(ledger_path, recover_dangling=False)
    ledger.append({
        "step_id": "rows",
        "page_index": 1,
        "row_key_hash": "hmac:" + "a" * 32,
        "display_label": "ORD-1",
        "phase": "final",
        "outcome": "unknown_outcome",
        "mutated": True,
        "error_code": "DISPATCH_EXCEPTION",
    })
    receipt = build_run_receipt(
        "run_g204_01",
        {
            "status": "waiting_heal",
            "execution_mode": "execute",
            "stop_reason": "HEAL_SUGGESTED",
            "active_heal": {"ticket": "heal_stale", "target_ref": "t_1", "candidates": [{"label": "提交"}]},
            "counters": {"unknown_outcome": 1},
        },
        ledger,
    )
    assert receipt["status"] == "paused"
    assert receipt["active_heal"] is None

    # 3. Runner with missing `dispatch` on a mutating click does NOT call observe_candidates (G2-02)
    observe_calls: list[dict[str, Any]] = []

    class _LegacyMissingDispatchDriver:
        def set_mask(self, _tab: str, _pl: dict[str, Any]) -> dict[str, Any]:
            return {"ok": True}

        def exec_step(self, _tab: str, _pl: dict[str, Any]) -> dict[str, Any]:
            # Legacy bridge returns not_found WITHOUT observed.dispatch!
            return {"ok": False, "status": "not_found", "observed": {"matchCount": 0}}

        def observe_candidates(self, _tab: str, pl: dict[str, Any]) -> dict[str, Any]:
            observe_calls.append(pl)
            return {"ok": True, "ticket": "heal_should_not_exist", "candidates": [{"label": "X", "strategies": [{"by": "id", "value": "x"}]}]}

    body = {
        "schema_version": 2,
        "app_ref": "local_app",
        "purpose": "automation",
        "recording_contract": 2,
        "scope": {"filters": "explicit_only", "time_zone": "Asia/Shanghai"},
        "inputs": {},
        "policy": {"risk_tier": "write_batch", "max_pages": 1, "max_rows": 10, "max_heals_per_run": 3, "enable_execution_mask": False},
        "steps": [{"id": "s_submit", "op": "browser.click", "target_ref": "t_sub", "mutating": True}],
        "require": {"outputs": ["s_submit"], "checks": ["origin_lock", "row_ledger"]},
    }
    doc = {
        "revision": {"flow_ref": {"namespace": NAMESPACE, "task_id": "task_g202_leg", "revision": 1, "definition_digest": ""}, "definition": body, "lock": []},
        "catalog": {
            "app_id": "app_orders",
            "entry_page": {"path_prefix": "/"},
            "input_meta": {},
            "step_labels": {"s_submit": "提交"},
            "columns": {},
            "targets": {"t_sub": {"label": "提交", "cardinality": "one", "frame_chain": [], "strategies": [{"by": "id", "value": "sub"}]}},
            "review_items": [],
        },
        "name": "旧桥缺派发字段不进自愈",
    }
    _seal_automation_revision(doc, namespace=NAMESPACE, task_id="task_g202_leg", next_revision=1)
    runner = UnifiedAutomationRunner(driver=_LegacyMissingDispatchDriver(), run_store=RunStateStore(tmp_path / "runs_leg"))
    # Execute in dry_run=False via _execute_locked directly to test failure-site classification on legacy bridge
    res = runner._execute_locked(
        run_id="run_leg_g202",
        document=doc,
        namespace=NAMESPACE,
        tab_id="tab_1",
        execution_mode="execute",
        expected_origin=ORIGIN,
    )
    assert res["status"] != "waiting_heal"
    assert res["active_heal"] is None
    assert observe_calls == []
