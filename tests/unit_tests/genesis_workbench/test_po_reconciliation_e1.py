"""E-1 purchase order payable vs. paid difference reconciliation tests.

Covers E01, E02, E03, E04, E05, E06, E10, E11, E13, X08, and §13.1 end-to-end arithmetic conservation.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.reconciliation import (
    convert_amount_exact,
    normalize_join_keys,
    reconcile_purchase_payment_difference,
    resolve_purchase_diff_slots,
    verify_user_constraints,
)


def _sample_orders():
    return [
        {"order_no": "001", "payable_yuan": "100.00", "currency": "CNY", "acceptance_status": "ACCEPTED", "_row_id": "ord_r1"},
        {"order_no": "002", "payable_yuan": "80.00", "currency": "CNY", "acceptance_status": "ACCEPTED", "_row_id": "ord_r2"},
        {"order_no": "003", "payable_yuan": "20.00", "currency": "CNY", "acceptance_status": "ACCEPTED", "_row_id": "ord_r3"},
    ]


def _sample_payments():
    return [
        {"payment_id": "P1", "source_order_no": "001", "net_paid_fen": "3000", "currency": "CNY", "posting_status": "POSTED", "_row_id": "pay_r1"},
        {"payment_id": "P2", "source_order_no": "001", "net_paid_fen": "4000", "currency": "CNY", "posting_status": "POSTED", "_row_id": "pay_r2"},
        {"payment_id": "P3", "source_order_no": "002", "net_paid_fen": "8000", "currency": "CNY", "posting_status": "POSTED", "_row_id": "pay_r3"},
        {"payment_id": "P4", "source_order_no": "999", "net_paid_fen": "500", "currency": "CNY", "posting_status": "POSTED", "_row_id": "pay_r4"},
    ]


def test_e01_e02_e10_slot_clarification_cross_month_freeze_and_veto_preserves_confirmed_fields():
    """E01/E02/E10: Ambiguous date/amount asks minimal options; unique spec asks 0; veto keeps confirmed month and invalidates cache."""
    # E01a: Multiple date/amount candidates -> produces targeted business options
    amb = resolve_purchase_diff_slots(
        period={"start_inclusive": "2026-12-01T00:00:00+08:00", "end_exclusive": "2027-01-01T00:00:00+08:00", "timezone": "Asia/Shanghai"},
        date_candidates=[{"ref": "orders.accepted_at", "label": "验收日期"}, {"ref": "payments.posted_at", "label": "入账日期"}],
        amount_candidates=[{"ref": "orders.contract_yuan", "label": "合同额"}, {"ref": "orders.payable_yuan", "label": "应付额"}],
    )
    assert amb["needs_clarification"] is True
    assert len(amb["questions"]) == 2
    assert all("都不是，手动指定" in q["options"] for q in amb["questions"])

    # E01b: Official metric uniquely bound -> 0 extra questions!
    uniq = resolve_purchase_diff_slots(
        period={"start_inclusive": "2026-12-01T00:00:00+08:00", "end_exclusive": "2027-01-01T00:00:00+08:00", "timezone": "Asia/Shanghai"},
        date_candidates=[{"ref": "orders.accepted_at", "label": "验收日期"}],
        amount_candidates=[{"ref": "orders.payable_yuan", "label": "应付额"}],
        currency="CNY",
        order_unit="yuan",
        payment_unit="fen",
    )
    assert uniq["needs_clarification"] is False
    assert uniq["questions"] == []
    rev1 = uniq["spec_revision"]

    # E02: Resuming across month boundary preserves frozen December period (does NOT reinterpret as January!)
    resumed = resolve_purchase_diff_slots(
        frozen_spec=uniq["spec"],
        current_wall_month="2027-01",
    )
    assert resumed["spec"]["period"]["start_inclusive"] == "2026-12-01T00:00:00+08:00"
    assert resumed["spec_revision"] == rev1
    assert resumed["invalidated_downstream"] is False

    # E02/E10: User vetoes date field ("都不是") or switches to payment month -> keeps confirmed month, invalidates old calc/prefill!
    vetoed = resolve_purchase_diff_slots(
        frozen_spec=uniq["spec"],
        user_override={"date_field": "__NONE_OF_ABOVE__"},
    )
    assert vetoed["spec"]["period"]["start_inclusive"] == "2026-12-01T00:00:00+08:00"  # Month preserved!
    assert vetoed["slots"]["date_field"]["status"] == "missing"
    assert vetoed["needs_clarification"] is True
    assert vetoed["spec_revision"] > rev1
    assert vetoed["invalidated_downstream"] is True


def test_e03_unknown_or_conflicting_status_codes_never_silently_accepted():
    """E03: Unknown or conflicting status codes are isolated into unknown_status_rows and never merged into accepted/posted."""
    orders = [
        *_sample_orders(),
        {"order_no": "004", "payable_yuan": "50.00", "currency": "CNY", "acceptance_status": "APPROVED_PENDING_CHECK", "_row_id": "ord_r4"},
    ]
    res = reconcile_purchase_payment_difference(
        orders=orders,
        payments=_sample_payments(),
        orders_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T17:55:00+08:00"},
        payments_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T17:58:00+08:00"},
    )
    assert res["summary"]["unknown_status_count"] == 1
    assert [r["order_no"] for r in res["exceptions"]["unknown_status_rows"]] == ["004"]
    # 004 MUST NOT be silently counted as accepted payable or prefill-eligible!
    assert res["summary"]["order_payable_total"] == "200.00"
    assert all(r["order_no"] != "004" for r in res["prefill_eligible_rows"])


def test_e04_and_13_1_exact_arithmetic_conservation_and_exception_isolation():
    """E04 & §13.1: Verify exact 200.00, 155.00, 150.00, 180.00, 30.00; preserve '001' vs '1'; only 001 enters prefill."""
    res = reconcile_purchase_payment_difference(
        orders=_sample_orders(),
        payments=_sample_payments(),
        orders_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T17:55:00+08:00"},
        payments_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T17:58:00+08:00"},
    )
    s = res["summary"]
    assert s["order_count"] == 3
    assert s["order_payable_total"] == "200.00"
    assert s["payment_count"] == 4
    assert s["payment_paid_total"] == "155.00"
    assert s["matched_count"] == 2
    assert s["matched_payable_total"] == "180.00"
    assert s["matched_paid_total"] == "150.00"
    assert s["verified_difference_total"] == "30.00"
    assert s["left_only_count"] == 1
    assert s["right_only_count"] == 1
    # Conservation identity: matched_payable - matched_paid == verified_difference (NEVER 45.00!)
    assert Decimal(s["matched_payable_total"]) - Decimal(s["matched_paid_total"]) == Decimal(s["verified_difference_total"])

    # Only 001 (diff 30.00) is prefill-eligible; 003 (missing payment) and 999 (orphan) NEVER enter prefill!
    assert len(res["prefill_eligible_rows"]) == 1
    assert res["prefill_eligible_rows"][0]["order_no"] == "001"
    assert res["prefill_eligible_rows"][0]["difference_yuan"] == "30.00"
    assert res["prefill_eligible_rows"][0]["source_row_refs"] == {"order_rows": ["ord_r1"], "payment_rows": ["pay_r1", "pay_r2"]}

    # '001' MUST NOT merge with '1'!
    orders_with_1 = [*_sample_orders(), {"order_no": "1", "payable_yuan": "10.00", "currency": "CNY", "acceptance_status": "ACCEPTED", "_row_id": "ord_r_one"}]
    res_lz = reconcile_purchase_payment_difference(
        orders=orders_with_1,
        payments=_sample_payments(),
        orders_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T17:55:00+08:00"},
        payments_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T17:58:00+08:00"},
    )
    assert res_lz["summary"]["left_only_count"] == 2  # both '003' and '1' are unmatched!


def test_e05_and_x08_duplicate_order_blocks_1to1_currency_mix_and_exact_unit_precision():
    """E05 & X08: Duplicate order key blocks 1-to-1; mixed currency blocked; wan_yuan/fen exact; excess precision never silently rounds."""
    # Duplicate order 001 blocks 1-to-1 reconciliation and prefill!
    dup_orders = [
        *_sample_orders(),
        {"order_no": "001", "payable_yuan": "100.00", "currency": "CNY", "acceptance_status": "ACCEPTED", "_row_id": "ord_dup"},
    ]
    res_dup = reconcile_purchase_payment_difference(
        orders=dup_orders,
        payments=_sample_payments(),
        orders_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T17:55:00+08:00"},
        payments_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T17:58:00+08:00"},
    )
    assert res_dup["summary"]["duplicate_count"] >= 1
    assert res_dup["prefill_eligible_rows"] == []

    # Mixed currency (CNY order vs USD payment) isolated -> currency_conflict_count == 1, 0 prefill!
    mixed_payments = [
        {"payment_id": "P1", "source_order_no": "001", "net_paid_fen": "3000", "currency": "USD", "posting_status": "POSTED", "_row_id": "pay_usd"},
    ]
    res_cur = reconcile_purchase_payment_difference(
        orders=[_sample_orders()[0]],
        payments=mixed_payments,
        orders_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T17:55:00+08:00"},
        payments_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T17:58:00+08:00"},
    )
    assert res_cur["summary"]["currency_conflict_count"] == 1
    assert res_cur["prefill_eligible_rows"] == []

    # X08: Exact wan_yuan -> yuan and fen -> yuan conversions, NO silent rounding on excess precision!
    assert convert_amount_exact("1.25", unit="wan_yuan", target_unit="yuan") == Decimal("12500.00")
    assert convert_amount_exact("3005", unit="fen", target_unit="yuan") == Decimal("30.05")
    with pytest.raises(WorkbenchError) as exc_info:
        convert_amount_exact("100.123", unit="yuan", target_unit="yuan", max_scale=2)
    assert exc_info.value.code == "PRECISION_EXCEEDED"


def test_e06_partial_source_or_timestamp_drift_blocks_full_cert_and_prefill():
    """E06: Partial coverage or capture timestamp drift > tolerance blocks full certification and yields 0 prefill rows."""
    res_partial = reconcile_purchase_payment_difference(
        orders=_sample_orders(),
        payments=_sample_payments(),
        orders_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T17:55:00+08:00"},
        payments_meta={"coverage": {"status": "partial", "reason": "PAGES_MISSING"}, "captured_at": "2026-12-26T17:56:00+08:00"},
    )
    assert res_partial["can_certify_full"] is False
    assert res_partial["prefill_eligible_rows"] == []

    # Timestamp drift 2 hours (> 1800s tolerance) -> blocked!
    res_drift = reconcile_purchase_payment_difference(
        orders=_sample_orders(),
        payments=_sample_payments(),
        orders_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T10:00:00+08:00"},
        payments_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T12:30:00+08:00"},
        max_time_drift_seconds=1800,
    )
    assert res_drift["can_certify_full"] is False
    assert res_drift["blocking_reason"] == "CAPTURE_TIME_DRIFT"
    assert res_drift["prefill_eligible_rows"] == []

    # Missing capture timestamp -> CAPTURE_TIME_MISSING and 0 prefill rows!
    res_missing_ts = reconcile_purchase_payment_difference(
        orders=_sample_orders(),
        payments=_sample_payments(),
        orders_meta={"coverage": {"status": "complete"}},
        payments_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T12:30:00+08:00"},
    )
    assert res_missing_ts["can_certify_full"] is False
    assert res_missing_ts["blocking_reason"] == "CAPTURE_TIME_MISSING"
    assert res_missing_ts["prefill_eligible_rows"] == []

    # Invalid amount row is isolated cleanly and blocks prefill!
    bad_orders = [*_sample_orders(), {"order_no": "005", "payable_yuan": "12.345", "currency": "CNY", "acceptance_status": "ACCEPTED", "_row_id": "ord_bad_amt"}]
    res_bad_amt = reconcile_purchase_payment_difference(
        orders=bad_orders,
        payments=_sample_payments(),
        orders_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T17:55:00+08:00"},
        payments_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T17:56:00+08:00"},
    )
    assert res_bad_amt["summary"]["invalid_amount_count"] == 1
    assert res_bad_amt["can_certify_full"] is False
    assert res_bad_amt["prefill_eligible_rows"] == []


def test_e11_explicit_key_transform_collision_and_required_prefix_rules():
    """E11: ORD-00123 -> 00123 matches; same-side collision ORD-00123 + 00123 blocks; missing required prefix marked invalid."""
    # Valid transform preserving leading zeros
    ok = normalize_join_keys(
        ["ORD-00123", "ORD-00456"],
        strip_prefix="ORD-",
        require_prefix=True,
    )
    assert ok["normalized"] == ["00123", "00456"]
    assert ok["collisions"] == []
    assert ok["invalid_indices"] == []

    # Same-side collision when both ORD-00123 and 00123 exist under optional prefix strip
    coll = normalize_join_keys(
        ["ORD-00123", "00123"],
        strip_prefix="ORD-",
        require_prefix=False,
    )
    assert len(coll["collisions"]) == 1
    assert coll["collisions"][0]["normalized_key"] == "00123"

    # Missing required prefix -> invalid key!
    inv = normalize_join_keys(
        ["ORD-00123", "00999"],
        strip_prefix="ORD-",
        require_prefix=True,
    )
    assert inv["invalid_indices"] == [1]

    # End-to-end E11 reconciliation with ORD- prefix on orders matching 00123 on payments
    res = reconcile_purchase_payment_difference(
        orders=[{"order_no": "ORD-00123", "payable_yuan": "100.00", "currency": "CNY", "acceptance_status": "ACCEPTED", "_row_id": "o1"}],
        payments=[{"payment_id": "P1", "source_order_no": "00123", "net_paid_fen": "7000", "currency": "CNY", "posting_status": "POSTED", "_row_id": "p1"}],
        orders_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T17:55:00+08:00"},
        payments_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T17:58:00+08:00"},
        order_key_rule={"strip_prefix": "ORD-", "require_prefix": True},
    )
    assert res["summary"]["matched_count"] == 1
    assert res["summary"]["verified_difference_total"] == "30.00"
    assert res["prefill_eligible_rows"][0]["order_no"] == "00123"


def test_e13_user_constraint_audit_catches_every_omitted_requirement():
    """E13: Removing each user constraint one-by-one is detected; complete plan passes with 0 extra questions."""
    required = {
        "sources": ["orders", "payments"],
        "exclusions": ["voided"],
        "full_scope": True,
        "action_cap": "draft_only",
        "deliverables": ["diff_table"],
    }
    assert verify_user_constraints(required, dict(required))["ok"] is True

    for field, broken_val in [
        ("sources", ["orders"]),
        ("exclusions", []),
        ("full_scope", False),
        ("action_cap", "auto_submit"),
        ("deliverables", []),
    ]:
        plan = {**required, field: broken_val}
        audit = verify_user_constraints(required, plan)
        assert audit["ok"] is False
        assert field in audit["missing_or_violated"]
