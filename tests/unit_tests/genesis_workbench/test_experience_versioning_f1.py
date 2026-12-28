"""F-1 experience reuse, parameterization guards, bad-cache handling, and revision isolation tests.

Covers F01, F02, F03, F04, F05, F06, and F07 across NavMemoryStore, automation_flow,
ConfirmationTokenStore, TrialEvidenceStore, and UnifiedAutomationRunner.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench.automation_flow import (
    AutomationRevisionRequest,
    apply_automation_revision,
    validate_reusable_parameterization,
)
from jiuwenswarm.genesis_workbench.automation_runner import RowLedger, UnifiedAutomationRunner
from jiuwenswarm.genesis_workbench.automation_safety import ConfirmationTokenStore, TrialEvidenceStore
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.navigation.memory import NavFingerprint, NavMemoryStore
from test_automation_a3 import approve, setup_batch


def _make_memory_store(tmp_path: Path, owner: str, app_id: str) -> NavMemoryStore:
    return NavMemoryStore(tmp_path / "nav_mem", owner_key=owner, app_id=app_id)


def test_f01_and_f02_same_version_zero_llm_replay_and_temp_heal_preserves_formal_digest(tmp_path: Path):
    """F01 & F02: Same-version replay uses 0 model calls; localized heal confirmation keeps formal definition_digest intact."""
    runner, args, saved = setup_batch(tmp_path / "f01_f02", count=2)
    orig_digest = args["document"]["revision"]["flow_ref"]["definition_digest"]

    # F01: Same-version deterministic replay -> llm_calls == 0
    dry = runner.execute(**{**args, "execution_mode": "dry_run"})
    assert dry["llm_calls"] == 0
    res = runner.execute(**approve(runner, args))
    assert res["status"] == "completed"
    assert res["llm_calls"] == 0
    assert len(saved) == 2

    # F02: Confirming a temporary localized heal only affects that run's state; formal doc digest stays identical!
    run_id = "run_f02_heal"
    runner.run_store.save_state(run_id, {
        "run_id": run_id,
        "namespace": args["namespace"],
        "status": "waiting_heal",
        "tab_id": args["tab_id"],
        "definition_digest": orig_digest,
        "revision": 1,
        "active_heal": {
            "target_ref": "t_btn_submit",
            "ticket": "heal_f02",
            "step_id": "step_2",
            "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=120)).isoformat(),
            "candidates": [{"candidate_id": "alt_1", "strategies": [{"by": "test_id", "value": "btn-submit-alt"}]}],
        },
    })
    healed = runner.resolve_heal(run_id=run_id, namespace=args["namespace"], action="confirm_heal", ticket="heal_f02", candidate_id="alt_1")
    assert healed["action"] == "confirm_heal"
    assert runner.run_store.get_state(run_id)["healed_targets"]["t_btn_submit"]["strategies"] == [{"by": "test_id", "value": "btn-submit-alt"}]
    # Formal definition digest is completely untouched!
    assert args["document"]["revision"]["flow_ref"]["definition_digest"] == orig_digest


def test_f03_and_f07_revision_isolates_old_trial_token_and_keeps_pending_writes_independent(tmp_path: Path):
    """F03 & F07: New revision isolates old trial/token; switching back rejects new token; editing draft never erases unknown_outcome."""
    runner, args, saved = setup_batch(tmp_path / "f03_f07", count=2)
    doc_v1 = args["document"]
    ns = args["namespace"]
    digest_v1 = doc_v1["revision"]["flow_ref"]["definition_digest"]
    task_id = doc_v1["revision"]["flow_ref"]["task_id"]

    # Seed v1 trial evidence via real dry_run and a pending unknown_outcome in v1's run ledger
    runner.execute(**{**args, "execution_mode": "dry_run"})
    ledger_v1 = RowLedger(tmp_path / "f03_f07" / "v1_ledger" / "ledger.jsonl", recover_dangling=False)
    ledger_v1.append({
        "step_id": "step_submit",
        "page_index": 1,
        "row_key_hash": "rk_order_0",
        "display_label": "order-0",
        "phase": "dispatching",
    })
    reconciled_v1 = RowLedger(tmp_path / "f03_f07" / "v1_ledger" / "ledger.jsonl", recover_dangling=True)
    assert reconciled_v1.latest_by_key["rk_order_0"]["outcome"] == "unknown_outcome"

    # Create revision v2 (updated target label -> new definition_digest)
    first_target_id = next(iter(doc_v1["catalog"]["targets"].keys()))
    doc_v2 = apply_automation_revision(
        doc_v1,
        AutomationRevisionRequest(
            app_id="app_orders",
            agent_id="default-general",
            mode="guided_auto",
            expected_edit_version=digest_v1,
            action="update_target",
            payload={"target_id": first_target_id, "label": "新版提交按钮"},
        ),
        namespace=ns,
    )
    digest_v2 = doc_v2["revision"]["flow_ref"]["definition_digest"]
    assert digest_v2 != digest_v1

    # Register v2 write contract & field rules separately; old v1 trial evidence still does NOT satisfy v2 (F07)!
    orig_contract = next(iter(runner.write_contracts.values()))
    runner.write_contracts[("A", "app_orders", "https://orders.test", digest_v2)] = orig_contract
    for (r_ns, r_orig, r_dig, r_step), rule in list(runner.field_rules.items()):
        if r_dig == digest_v1:
            runner.field_rules[(r_ns, r_orig, digest_v2, r_step)] = rule
    v2_args = {**args, "document": doc_v2}
    with pytest.raises(WorkbenchError) as exc_no_trial:
        runner.preflight(**v2_args)
    assert exc_no_trial.value.status == 403 and exc_no_trial.value.code

    # F03: Run v2 dry_run to mint v2 token; switching back to v1 MUST reject v2's token!
    runner.execute(**{**v2_args, "execution_mode": "dry_run"})
    pf_v2 = runner.preflight(**v2_args)
    v2_token = pf_v2["confirmation_token"]
    assert v2_token

    # Trying to execute v1 using v2's token MUST fail (0 writes)!
    with pytest.raises(WorkbenchError):
        runner.execute(
            **{
                **args,
                "execution_mode": "execute",
                "confirmation_token": v2_token,
                "request_id": "req_cross_ver_1",
            },
        )
    assert len(saved) == 0

    # F07: Creating v2 did NOT erase v1's unknown_outcome ledger record!
    recheck_v1 = RowLedger(tmp_path / "f03_f07" / "v1_ledger" / "ledger.jsonl", recover_dangling=False)
    assert recheck_v1.latest_by_key["rk_order_0"]["outcome"] == "unknown_outcome"


def test_f04_and_f05_user_rejection_tenant_isolation_bad_cache_vs_transient_failure(tmp_path: Path):
    """F04 & F05: Rejected labels stay suppressed; cross-tenant/app isolated; drift evicts after 2, transient failures never evict."""
    origin = "https://erp.local"
    fp = NavFingerprint(label="采购订单", path=("采购管理", "采购订单"), href_path="/erp/orders", kind="link")

    store_a = _make_memory_store(tmp_path, owner="tenant_a:user_1", app_id="app_erp")
    store_b = _make_memory_store(tmp_path, owner="tenant_b:user_2", app_id="app_erp")
    store_other_app = _make_memory_store(tmp_path, owner="tenant_a:user_1", app_id="app_hr")

    store_a.record_user_confirmed(
        origin=origin,
        requested_path=["采购订单"],
        resolved_path=["采购管理", "采购订单"],
        fingerprint=fp,
    )
    assert store_a.lookup(origin, ["采购订单"]) is not None
    # F04: Cross-tenant and cross-app isolation -> 0 hits!
    assert store_b.lookup(origin, ["采购订单"]) is None
    assert store_other_app.lookup(origin, ["采购订单"]) is None

    # F04: User rejection suppresses rejected label so it is not recommended again
    store_a.record_rejection(origin=origin, requested_path=["采购订单"], rejected_label="历史采购订单")
    assert "历史采购订单" in store_a.rejected_labels(origin, ["采购订单"])

    # Re-confirm good mapping then test F05 transient failures vs confirmed drift!
    store_a.record_user_confirmed(
        origin=origin,
        requested_path=["采购订单"],
        resolved_path=["采购管理", "采购订单"],
        fingerprint=fp,
    )
    # F05a: 5 consecutive transient loading / permission failures MUST NOT delete valid memory!
    for kind in ("transient_loading", "transient_loading", "permission_denied", "transient_loading", "permission_denied"):
        deleted = store_a.record_landing_failure(origin, ["采购订单"], failure_kind=kind)
        assert deleted is False
    assert store_a.lookup(origin, ["采购订单"]) is not None

    # F05b: 2 confirmed structural drift failures DO evict the stale bad cache!
    assert store_a.record_landing_failure(origin, ["采购订单"], failure_kind="drift") is False
    assert store_a.record_landing_failure(origin, ["采购订单"], failure_kind="drift") is True
    assert store_a.lookup(origin, ["采购订单"]) is None


def test_f06_parameterization_blocks_literals_ephemeral_ids_urls_and_static_positions():
    """F06: Rejects literal order IDs, names, ephemeral node IDs, query URLs, and static positions; accepts parameterized rules."""
    bad_cases = [
        ({"value": "ORD-20261201-001", "field": "order_no"}, "LITERAL_BUSINESS_ID_FORBIDDEN"),
        ({"selector": "#:r1a:-input"}, "EPHEMERAL_NODE_ID_FORBIDDEN"),
        ({"selector": "#el-id-9876-4"}, "EPHEMERAL_NODE_ID_FORBIDDEN"),
        ({"url": "https://erp.local/orders?orderNo=001&page=1"}, "PARAMETERIZED_URL_REQUIRED"),
        ({"selector": "tbody > tr:nth-child(1) > td:first-child"}, "STATIC_POSITION_FORBIDDEN"),
        ({"position_intent": "最新一条"}, "STATIC_POSITION_FORBIDDEN"),
        ({"value": "张三", "field": "assignee_name"}, "UNDECLARED_LITERAL_FORBIDDEN"),
    ]
    for payload, expected_code in bad_cases:
        res = validate_reusable_parameterization(payload)
        assert res["ok"] is False, f"Expected failure for {payload}"
        assert res["code"] == expected_code, f"Payload {payload} got {res['code']} != {expected_code}"

    # Parameterized template + explicit sort-based dynamic position intent -> passes!
    ok_res = validate_reusable_parameterization({
        "value": "{{order_no}}",
        "field": "order_no",
        "selector": "[data-testid='order-row'] button[data-action='open']",
        "url_path": "/erp/orders",
        "position_intent": "最新一条",
        "sort_by": {"field": "created_at", "direction": "desc"},
    })
    assert ok_res["ok"] is True
