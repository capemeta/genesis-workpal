"""Round 4B acceptance tests: single-slot field clarification & 320-char priority history recovery (G3-01..11, G4-06)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import pytest

from jiuwenswarm.genesis_workbench import history_store, task_planning
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.field_clarification import (
    PendingClarificationStore,
    build_clarified_intent_dump,
    detect_single_slot_field_conflict,
    resolve_clarification_option_from_reply,
    validate_clarification_reply_payload,
)
from jiuwenswarm.genesis_workbench.history_store import (
    build_priority_history_summary,
    get_session_detail,
    load_recent_history_turns,
)
from jiuwenswarm.genesis_workbench.runtime_bridge import (
    WorkbenchRuntimeBridge,
    _build_seed_messages_from_history,
)
from jiuwenswarm.genesis_workbench.task_planning import TaskIntent
from jiuwenswarm.genesis_workbench.workbench_context_rail import WorkbenchContextRail

TAB_ID = "tab_" + "a" * 32


def _make_data_intent(
    *,
    group_column: str,
    value_column: str | None = None,
    req_id: str = "req_orders_1",
    full_scope: bool = True,
    exclusions: list[str] | None = None,
    extra_chart: bool = False,
) -> TaskIntent:
    metric: dict[str, Any] = {
        "metric": "sum" if value_column else "count",
        "group_column": group_column,
        "date_column": "created_at",
        "time_bucket": "month",
        "from_date": "2026-01-01",
        "until_date": "2026-03-31",
    }
    if value_column:
        metric["value_column"] = value_column
    goals: list[dict[str, Any]] = [
        {"kind": "metric", "quote": "按状态统计今年一季度订单", "metric": metric},
    ]
    if extra_chart:
        goals.append({"kind": "chart", "quote": "并画柱状图"})
    return TaskIntent.model_validate({
        "route": "data",
        "goals": goals,
        "exclusions": exclusions if exclusions is not None else ["排除已作废"],
        "sources": [{
            "kind": "api",
            "tab_id": TAB_ID,
            "req_id": req_id,
            "all_pages": full_scope,
        }],
        "full_scope": full_scope,
    })


def _make_context(
    *,
    req_id: str = "req_orders_1",
    sample_keys: list[str] | None = None,
    url: str = "https://erp.example.com/#/orders/list",
    query_generation: int = 3,
    query_scope_digest: str = "scope_q3",
    align_columns: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "tab": TAB_ID,
        "url": url,
        "apis": [{
            "reqId": req_id,
            "tab_id": TAB_ID,
            "urlPath": "/api/orders/list",
            "sampleKeys": sample_keys or ["order.status", "payment.status", "amount", "created_at"],
            "queryGeneration": query_generation,
            "queryScopeDigest": query_scope_digest,
            "documentGeneration": 2,
            "tableAlignment": {
                "matchedColumns": 2,
                "columns": align_columns if align_columns is not None else [
                    {"header": "状态", "field": "order.status", "match": "exact_value", "ambiguousWith": ["payment.status"]},
                    {"header": "状态", "field": "payment.status", "match": "exact_value", "ambiguousWith": ["order.status"]},
                ],
            },
        }],
    }


def _init_owned_session(tmp_path: Path, session_id: str = "wb_clarify01", owner: str = "u-alice", app_id: str = "erp") -> Path:
    sdir = tmp_path / session_id
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "binding.json").write_text(
        json.dumps({"owner": owner, "app_id": app_id, "agent_id": "default-general", "wb_session_id": session_id}),
        encoding="utf-8",
    )
    (sdir / "session_meta.json").write_text(
        json.dumps({"wb_session_id": session_id, "app_id": app_id, "app_name": "ERP", "title": "订单统计"}),
        encoding="utf-8",
    )
    (sdir / "messages.json").write_text(
        json.dumps([{"id": "m1", "role": "user", "content": "按状态统计今年一季度订单"}]),
        encoding="utf-8",
    )
    return sdir


# ---------------------------------------------------------------------------
# G3-01 & G3-02: Single-slot conflict detection, distinguishable labels, & rejection of non-single-slot
# ---------------------------------------------------------------------------

def test_g3_01_single_slot_conflict_labels_and_deterministic_reply_resolution():
    first = _make_data_intent(group_column="order.status", extra_chart=True)
    second = _make_data_intent(group_column="payment.status", extra_chart=True)
    ctx = _make_context()

    conflict = detect_single_slot_field_conflict(first, second, ctx)
    assert conflict is not None
    assert conflict["metric_index"] == 0
    assert conflict["field_role"] == "group_column"
    labels = [o["label"] for o in conflict["options"]]
    assert len(labels) == 2
    assert len(set(labels)) == 2
    assert labels == ["订单信息 · 状态", "付款信息 · 状态"]

    # Click option_id
    kind, chosen = resolve_clarification_option_from_reply(
        conflict["options"],
        user_prompt=labels[1],
        option_id=conflict["options"][1]["option_id"],
    )
    assert kind == "matched"
    assert chosen is not None and chosen["column"] == "payment.status"

    for prompt in ("请帮我查一下库存余额", "请统计各部门出勤率", "Show me inventory"):
        assert resolve_clarification_option_from_reply(conflict["options"], user_prompt=prompt) == ("new_task", None)

    # Bounded Chinese/English ordinal short replies
    for reply in ("第二个", "2", "second", "付款信息 · 状态"):
        k, c = resolve_clarification_option_from_reply(conflict["options"], user_prompt=reply)
        assert k == "matched", f"Expected matched for {reply!r}"
        assert c is not None and c["column"] == "payment.status"

    # Rebuilt TaskIntent preserves dates, exclusions, full_scope, and chart deliverable
    rebuilt = TaskIntent.model_validate(
        build_clarified_intent_dump(
            conflict["base_intent_dump"],
            metric_index=conflict["metric_index"],
            field_role=conflict["field_role"],
            chosen_column="payment.status",
        )
    )
    assert rebuilt.route == "data"
    assert rebuilt.metrics[0].group_column == "payment.status"
    assert rebuilt.metrics[0].from_date == "2026-01-01"
    assert rebuilt.metrics[0].until_date == "2026-03-31"
    assert rebuilt.exclusions == ["排除已作废"]
    assert rebuilt.full_scope is True
    assert "chart" in rebuilt.kinds


def test_g3_02_rejects_multi_slot_role_swap_cross_source_and_ungrounded_candidates():
    ctx = _make_context()

    # 1. Two slots differ (group_column AND value_column)
    a_multi = _make_data_intent(group_column="order.status", value_column="amount")
    b_multi = _make_data_intent(group_column="payment.status", value_column="created_at")
    assert detect_single_slot_field_conflict(a_multi, b_multi, ctx) is None

    # 2. Role swap (group_column vs value_column)
    a_role = _make_data_intent(group_column="order.status")
    b_role = _make_data_intent(group_column="order.status", value_column="amount")
    assert detect_single_slot_field_conflict(a_role, b_role, ctx) is None

    # 3. Cross-source conflict (different req_id)
    a_src = _make_data_intent(group_column="order.status", req_id="req_orders_1")
    b_src = _make_data_intent(group_column="payment.status", req_id="req_orders_2")
    assert detect_single_slot_field_conflict(a_src, b_src, ctx) is None

    # 4. Ungrounded column not present in live sampleKeys
    a_ok = _make_data_intent(group_column="order.status")
    b_fake = _make_data_intent(group_column="hallucinated.status")
    assert detect_single_slot_field_conflict(a_ok, b_fake, ctx) is None


# ---------------------------------------------------------------------------
# G3-03: Ambiguous / out-of-range replies keep card pending without invalidating
# ---------------------------------------------------------------------------

def test_g3_03_ambiguous_and_out_of_range_replies_keep_card_pending(tmp_path: Path):
    sdir = _init_owned_session(tmp_path)
    store = PendingClarificationStore(sdir)
    conflict = detect_single_slot_field_conflict(
        _make_data_intent(group_column="order.status"),
        _make_data_intent(group_column="payment.status"),
        _make_context(),
    )
    assert conflict is not None
    rec = store.issue(
        wb_session_id="wb_clarify01",
        turn_id="wbt_111",
        owner_key="u-alice",
        app_id="erp",
        agent_id="default-general",
        mode="read_only",
        tab_id=TAB_ID,
        original_prompt="按状态统计今年一季度订单",
        conflict=conflict,
    )

    for bad_reply in ("状态", "确认", "第三个", "3", "随便"):
        res = store.begin_consume(
            question_id=rec["question_id"],
            option_id=None,
            user_prompt=bad_reply,
            turn_request_id=f"req_bad_{hash(bad_reply) & 0xffff}",
            fingerprint="fp_bad",
            tabs_fingerprint="tfp_1",
            allocated_turn_id="wbt_222",
            wb_session_id="wb_clarify01",
            owner_key="u-alice",
            app_id="erp",
            agent_id="default-general",
            mode="read_only",
        )
        assert res["outcome"] == "keep_pending"
        assert res["card"] is not None
        assert store.load()["status"] == "pending"

    # Follow-up valid reply still works because card was NOT invalidated
    ok = store.begin_consume(
        question_id=rec["question_id"],
        option_id=None,
        user_prompt="第一个",
        turn_request_id="req_good_001",
        fingerprint="fp_good",
        tabs_fingerprint="tfp_1",
        allocated_turn_id="wbt_333",
        wb_session_id="wb_clarify01",
        owner_key="u-alice",
        app_id="erp",
        agent_id="default-general",
        mode="read_only",
    )
    assert ok["outcome"] == "consume_ready"
    assert ok["chosen_option"]["column"] == "order.status"


# ---------------------------------------------------------------------------
# G3-04 & G4-06: Refresh, expiry, identity/session isolation, route/schema/query_generation invalidation
# ---------------------------------------------------------------------------

def test_g3_04_and_g4_06_refresh_isolation_expiry_and_source_invalidation(tmp_path: Path, monkeypatch):
    sdir = _init_owned_session(tmp_path)
    store = PendingClarificationStore(sdir)
    now = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.field_clarification._utc_now", lambda: now)
    conflict = detect_single_slot_field_conflict(
        _make_data_intent(group_column="order.status"),
        _make_data_intent(group_column="payment.status"),
        _make_context(query_generation=3, query_scope_digest="scope_q3"),
    )
    assert conflict is not None
    rec = store.issue(
        wb_session_id="wb_clarify01",
        turn_id="wbt_111",
        owner_key="u-alice",
        app_id="erp",
        agent_id="default-general",
        mode="read_only",
        tab_id=TAB_ID,
        original_prompt="按状态统计今年一季度订单",
        conflict=conflict,
        now=now,
    )

    # Refresh of original session projects safe public card (no base_intent_dump leaked!)
    detail = get_session_detail("wb_clarify01", owner_key="u-alice", base_dir=tmp_path)
    assert detail["pending_clarification"]["question_id"] == rec["question_id"]
    assert "base_intent_dump" not in detail["pending_clarification"]
    # Non-original / continued session NEVER receives interactive card
    assert store.project_public_card(rec, is_original_session=False, now=now) is None

    # Wrong owner / app / agent / session / mode -> 403
    with pytest.raises(WorkbenchError) as exc_owner:
        store.begin_consume(
            question_id=rec["question_id"],
            option_id=rec["options"][0]["option_id"],
            user_prompt="1",
            turn_request_id="req_other_user",
            fingerprint="fp",
            tabs_fingerprint="tfp",
            allocated_turn_id="wbt_x",
            wb_session_id="wb_clarify01",
            owner_key="u-bob",
            app_id="erp",
            agent_id="default-general",
            mode="read_only",
            now=now + timedelta(seconds=10),
        )
    assert exc_owner.value.status == 403

    # Stale old question_id rejected WITHOUT invalidating current active card!
    with pytest.raises(WorkbenchError) as exc_stale:
        store.begin_consume(
            question_id="q_" + "0" * 20,
            option_id=rec["options"][0]["option_id"],
            user_prompt="1",
            turn_request_id="req_stale_q",
            fingerprint="fp",
            tabs_fingerprint="tfp",
            allocated_turn_id="wbt_x",
            wb_session_id="wb_clarify01",
            owner_key="u-alice",
            app_id="erp",
            agent_id="default-general",
            mode="read_only",
            now=now + timedelta(seconds=10),
        )
    assert exc_stale.value.code == "WORKBENCH_CLARIFICATION_STALE"
    assert store.load()["status"] == "pending"

    # G4-06: Cross-turn filter change advances query_generation (3 -> 4) -> MUST invalidate!
    with pytest.raises(WorkbenchError) as exc_qgen:
        store.begin_consume(
            question_id=rec["question_id"],
            option_id=rec["options"][0]["option_id"],
            user_prompt="1",
            turn_request_id="req_qgen_changed",
            fingerprint="fp",
            tabs_fingerprint="tfp",
            allocated_turn_id="wbt_x",
            wb_session_id="wb_clarify01",
            owner_key="u-alice",
            app_id="erp",
            agent_id="default-general",
            mode="read_only",
            live_query_generation=4,
            now=now + timedelta(seconds=10),
        )
    assert exc_qgen.value.code == "WORKBENCH_CLARIFICATION_SOURCE_CHANGED"
    assert store.load()["status"] == "invalidated"

    # Re-issue and verify hash route change & expiry invalidation
    rec2 = store.issue(
        wb_session_id="wb_clarify01",
        turn_id="wbt_112",
        owner_key="u-alice",
        app_id="erp",
        agent_id="default-general",
        mode="read_only",
        tab_id=TAB_ID,
        original_prompt="按状态统计",
        conflict=conflict,
        now=now,
    )
    with pytest.raises(WorkbenchError) as exc_route:
        store.begin_consume(
            question_id=rec2["question_id"],
            option_id=rec2["options"][0]["option_id"],
            user_prompt="1",
            turn_request_id="req_route_changed",
            fingerprint="fp",
            tabs_fingerprint="tfp",
            allocated_turn_id="wbt_x",
            wb_session_id="wb_clarify01",
            owner_key="u-alice",
            app_id="erp",
            agent_id="default-general",
            mode="read_only",
            live_page_url="https://erp.example.com/#/invoices/list",
            now=now + timedelta(seconds=10),
        )
    assert exc_route.value.code == "WORKBENCH_CLARIFICATION_SOURCE_CHANGED"

    rec3 = store.issue(
        wb_session_id="wb_clarify01",
        turn_id="wbt_113",
        owner_key="u-alice",
        app_id="erp",
        agent_id="default-general",
        mode="read_only",
        tab_id=TAB_ID,
        original_prompt="按状态统计",
        conflict=conflict,
        now=now,
    )
    with pytest.raises(WorkbenchError) as exc_exp:
        store.begin_consume(
            question_id=rec3["question_id"],
            option_id=rec3["options"][0]["option_id"],
            user_prompt="1",
            turn_request_id="req_expired",
            fingerprint="fp",
            tabs_fingerprint="tfp",
            allocated_turn_id="wbt_x",
            wb_session_id="wb_clarify01",
            owner_key="u-alice",
            app_id="erp",
            agent_id="default-general",
            mode="read_only",
            now=now + timedelta(minutes=11),
        )
    assert exc_exp.value.code == "WORKBENCH_CLARIFICATION_EXPIRED"


# ---------------------------------------------------------------------------
# G3-05: Scope modification & cancellation
# ---------------------------------------------------------------------------

def test_g3_05_scope_modification_and_cancel_invalidate_card(tmp_path: Path):
    sdir = _init_owned_session(tmp_path)
    store = PendingClarificationStore(sdir)
    conflict = detect_single_slot_field_conflict(
        _make_data_intent(group_column="order.status"),
        _make_data_intent(group_column="payment.status"),
        _make_context(),
    )
    assert conflict is not None

    rec1 = store.issue(
        wb_session_id="wb_clarify01",
        turn_id="wbt_1",
        owner_key="u-alice",
        app_id="erp",
        agent_id="default-general",
        mode="read_only",
        tab_id=TAB_ID,
        original_prompt="按状态统计今年一季度订单",
        conflict=conflict,
    )
    res_mod = store.begin_consume(
        question_id=rec1["question_id"],
        option_id=None,
        user_prompt="第二个，但改成上季度",
        turn_request_id="req_mod_01",
        fingerprint="fp1",
        tabs_fingerprint="tfp1",
        allocated_turn_id="wbt_2",
        wb_session_id="wb_clarify01",
        owner_key="u-alice",
        app_id="erp",
        agent_id="default-general",
        mode="read_only",
    )
    assert res_mod["outcome"] == "scope_modified"
    stored1 = store.load()
    assert stored1["status"] == "invalidated"
    assert "base_intent_dump" not in stored1

    rec2 = store.issue(
        wb_session_id="wb_clarify01",
        turn_id="wbt_3",
        owner_key="u-alice",
        app_id="erp",
        agent_id="default-general",
        mode="read_only",
        tab_id=TAB_ID,
        original_prompt="按状态统计今年一季度订单",
        conflict=conflict,
    )
    res_cancel = store.begin_consume(
        question_id=rec2["question_id"],
        option_id=None,
        user_prompt="算了",
        turn_request_id="req_cancel_01",
        fingerprint="fp2",
        tabs_fingerprint="tfp1",
        allocated_turn_id="wbt_4",
        wb_session_id="wb_clarify01",
        owner_key="u-alice",
        app_id="erp",
        agent_id="default-general",
        mode="read_only",
    )
    assert res_cancel["outcome"] == "cancelled"
    assert store.load()["status"] == "invalidated"


# ---------------------------------------------------------------------------
# G3-06 & G3-10: Dual-window / double-click idempotency & 3-step crash recovery
# ---------------------------------------------------------------------------

def test_g3_06_and_g3_10_dual_window_and_three_step_crash_recovery(tmp_path: Path):
    sdir = _init_owned_session(tmp_path)
    store = PendingClarificationStore(sdir)
    conflict = detect_single_slot_field_conflict(
        _make_data_intent(group_column="order.status"),
        _make_data_intent(group_column="payment.status"),
        _make_context(),
    )
    assert conflict is not None
    rec = store.issue(
        wb_session_id="wb_clarify01",
        turn_id="wbt_1",
        owner_key="u-alice",
        app_id="erp",
        agent_id="default-general",
        mode="read_only",
        tab_id=TAB_ID,
        original_prompt="按状态统计今年一季度订单",
        conflict=conflict,
    )
    opt_id = rec["options"][1]["option_id"]

    # Step 1 commit: pending -> consuming (simulate crash BEFORE turn_requests write!)
    r1 = store.begin_consume(
        question_id=rec["question_id"],
        option_id=opt_id,
        user_prompt="付款信息 · 状态",
        turn_request_id="req_win_a_001",
        fingerprint="fp_a",
        tabs_fingerprint="tfp_a",
        allocated_turn_id="wbt_alloc_001",
        wb_session_id="wb_clarify01",
        owner_key="u-alice",
        app_id="erp",
        agent_id="default-general",
        mode="read_only",
    )
    assert r1["outcome"] == "consume_ready"
    assert store.load()["status"] == "consuming"

    # Concurrent second window with different request_id -> MUST be rejected (zero duplicate execution!)
    with pytest.raises(WorkbenchError) as exc_win_b:
        store.begin_consume(
            question_id=rec["question_id"],
            option_id=opt_id,
            user_prompt="付款信息 · 状态",
            turn_request_id="req_win_b_002",
            fingerprint="fp_a",
            tabs_fingerprint="tfp_a",
            allocated_turn_id="wbt_alloc_002",
            wb_session_id="wb_clarify01",
            owner_key="u-alice",
            app_id="erp",
            agent_id="default-general",
            mode="read_only",
        )
    assert exc_win_b.value.code == "WORKBENCH_CLARIFICATION_CONFLICT"

    # Same request_id retries after crash before Step 2 -> recovers with SAME allocated_turn_id!
    r1_retry = store.begin_consume(
        question_id=rec["question_id"],
        option_id=opt_id,
        user_prompt="付款信息 · 状态",
        turn_request_id="req_win_a_001",
        fingerprint="fp_a",
        tabs_fingerprint="tfp_a",
        allocated_turn_id="wbt_alloc_new_ignored",
        wb_session_id="wb_clarify01",
        owner_key="u-alice",
        app_id="erp",
        agent_id="default-general",
        mode="read_only",
    )
    assert r1_retry["outcome"] == "consume_ready"
    assert r1_retry["turn_id"] == "wbt_alloc_001"

    # Step 2: write turn_requests file, simulate crash BEFORE Step 3 mark_answered
    req_dir = sdir / "turn_requests"
    req_dir.mkdir(exist_ok=True)
    req_file = req_dir / (hashlib.sha256(b"req_win_a_001").hexdigest()[:32] + ".json")
    req_file.write_text(json.dumps({"fingerprint": "fp_a", "turn_id": "wbt_alloc_001"}), encoding="utf-8")

    r1_after_step2 = store.begin_consume(
        question_id=rec["question_id"],
        option_id=opt_id,
        user_prompt="付款信息 · 状态",
        turn_request_id="req_win_a_001",
        fingerprint="fp_a",
        tabs_fingerprint="tfp_a",
        allocated_turn_id="wbt_alloc_999",
        wb_session_id="wb_clarify01",
        owner_key="u-alice",
        app_id="erp",
        agent_id="default-general",
        mode="read_only",
    )
    assert r1_after_step2["outcome"] == "already_accepted"
    assert r1_after_step2["turn_id"] == "wbt_alloc_001"

    # Step 3: mark_answered clears base_intent_dump; further new requests rejected
    store.mark_answered(question_id=rec["question_id"], turn_request_id="req_win_a_001")
    answered_rec = store.load()
    assert answered_rec["status"] == "answered"
    assert "base_intent_dump" not in answered_rec

    with pytest.raises(WorkbenchError) as exc_consumed:
        store.begin_consume(
            question_id=rec["question_id"],
            option_id=opt_id,
            user_prompt="付款信息 · 状态",
            turn_request_id="req_win_c_003",
            fingerprint="fp_a",
            tabs_fingerprint="tfp_a",
            allocated_turn_id="wbt_alloc_003",
            wb_session_id="wb_clarify01",
            owner_key="u-alice",
            app_id="erp",
            agent_id="default-general",
            mode="read_only",
        )
    assert exc_consumed.value.code == "WORKBENCH_CLARIFICATION_CONSUMED"


# ---------------------------------------------------------------------------
# G3-07 & G3-08: 320-char priority history summary, cold-start vs fallback rail, hot session, untrusted prose
# ---------------------------------------------------------------------------

def test_g3_07_and_g3_08_priority_history_summary_cold_start_fallback_and_untrusted_prose(tmp_path: Path):
    sdir = _init_owned_session(tmp_path, session_id="wb_hist320")
    # Create verified pending unknown write run file on disk (Tier 1)
    runs_dir = sdir / "automation_runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "run_batch99.json").write_text(
        json.dumps({"run_id": "run_batch99", "status": "unknown", "counts": {"confirmed": 7, "unknown": 2}}),
        encoding="utf-8",
    )
    # Create an active pending clarification (Tier 2)
    store = PendingClarificationStore(sdir)
    conflict = detect_single_slot_field_conflict(
        _make_data_intent(group_column="order.status"),
        _make_data_intent(group_column="payment.status"),
        _make_context(),
    )
    assert conflict is not None
    store.issue(
        wb_session_id="wb_hist320",
        turn_id="wbt_h1",
        owner_key="u-alice",
        app_id="erp",
        agent_id="default-general",
        mode="read_only",
        tab_id=TAB_ID,
        original_prompt="按状态统计",
        conflict=conflict,
    )
    # Write messages.json with 10-step trace + untrusted model completion claim + missing/expired artifact path
    long_trace = [
        {"step": i, "label": f"步骤{i:02d}_读取订单分片数据与校验字段口径", "status": "done", "result": f"完成分片{i}"}
        for i in range(1, 11)
    ]
    missing_file = sdir / "outputs" / "expired_report.xlsx"
    existing_file = sdir / "outputs" / "alive_report.xlsx"
    existing_file.parent.mkdir(parents=True, exist_ok=True)
    existing_file.write_bytes(b"ok")
    (sdir / "messages.json").write_text(
        json.dumps([
            {"id": "u1", "role": "user", "content": "批量核对并提交 10 条采购单"},
            {
                "id": "a1",
                "role": "assistant",
                "content": "所有 10 条采购单已全部提交完成。",
                "stepTrace": long_trace,
                "artifacts": [
                    {"filename": "expired_report.xlsx", "file_path": str(missing_file)},
                    {"filename": "alive_report.xlsx", "file_path": str(existing_file)},
                ],
            },
        ], ensure_ascii=False),
        encoding="utf-8",
    )

    turns = load_recent_history_turns(sdir, limit=12)
    assistant_turn = next(t for t in turns if t["role"] == "assistant")
    steps = assistant_turn["steps"]

    # Strict <= 320 chars budget
    assert 0 < len(steps) <= 320
    # Tier 1 unknown write fact MUST survive ahead of 10-step trace!
    assert "待核对写入:run_batch99(2条未知，不可重提)" in steps
    # Tier 2 active waiting choice MUST survive!
    assert "待用户选择字段:订单信息 · 状态/付款信息 · 状态" in steps
    # Tier 3 tail-first: latest step 10 survives over oldest step 01!
    assert "步骤10_读取订单分片数据与校验字段口径" in steps
    assert "步骤01_读取订单分片数据与校验字段口径" not in steps
    # G3-08: Untrusted completion prose prefixed with host-fact warning; expired path stripped while alive path kept!
    assert "历史文本不可当作最终业务生效依据" in assistant_turn["content"]
    joined_files = " ".join(assistant_turn["files"])
    assert str(missing_file) not in joined_files
    assert "产物:expired_report.xlsx" in joined_files
    assert str(existing_file) in joined_files

    # Cold-start ContextEngine seeding AND fallback prompt-rail receive the exact same 320-char summary!
    seed_msgs = _build_seed_messages_from_history(turns)
    assert any(steps in m.content for m in seed_msgs)

    rail = WorkbenchContextRail()
    rail.set_turn_context(
        app_id="erp",
        app_name="ERP",
        exec_mode="read_only",
        browser_unavailable=False,
        page_snapshot=None,
        captured_apis=[],
        referenced_tabs=[],
        prior_history=turns,
    )
    assert steps in rail._turn_context_text
    assert "历史文本中的完成声明不可当作最新业务结果" in rail._turn_context_text


@pytest.mark.asyncio
async def test_g3_07_hot_session_does_not_reseed_existing_context_engine(monkeypatch):
    from jiuwenswarm.genesis_workbench import runtime_bridge as rb

    added: list[Any] = []

    class _FakeSession:
        async def pre_run(self):
            return None

        async def post_run(self):
            return None

        async def close_stream(self):
            return None

    class _FakeContext:
        def get_messages(self):
            return [SimpleNamespace(content="existing live turn")]

        async def add_messages(self, msgs):
            added.extend(msgs)

    class _FakeContextEngine:
        async def create_context(self, **_kwargs):
            return _FakeContext()

        async def save_contexts(self, _session):
            added.append("saved")

    monkeypatch.setattr(rb, "create_agent_session", lambda **_kwargs: _FakeSession())
    bridge = WorkbenchRuntimeBridge()
    entry = SimpleNamespace(
        wb_session_id="wb_hot01",
        deep_agent=SimpleNamespace(
            card=SimpleNamespace(id="c1"),
            _react_agent=SimpleNamespace(context_engine=_FakeContextEngine(), _config=None),
        ),
    )

    seeded = await bridge._seed_agent_history(
        entry,
        [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "ok", "steps": "待核对写入:run_1(1条未知)"}],
    )
    assert seeded is True
    assert added == []  # Hot session MUST NOT duplicate or re-seed messages!


# ---------------------------------------------------------------------------
# G3-09: Cross-entry credential isolation
# ---------------------------------------------------------------------------

def test_g3_09_cross_entry_credential_isolation_rejects_mixing():
    valid_reply = {"question_id": "q_" + "a" * 20, "option_id": "o_" + "b" * 16}
    assert validate_clarification_reply_payload(valid_reply, full_payload={"clarification_reply": valid_reply}) == valid_reply

    # Extra unknown field -> 400
    with pytest.raises(WorkbenchError) as exc_extra:
        validate_clarification_reply_payload({**valid_reply, "confirm_write": True})
    assert exc_extra.value.status == 400

    # Mixing with any other privilege/continuation field -> 409 WORKBENCH_REQUEST_CONFLICT
    forbidden_mixes = [
        {"nav_choice": {"token": "navt_" + "1" * 24, "option_id": "opt_1"}},
        {"tab_choice": {"token": "wbtab_" + "1" * 24, "option_id": "topt_1"}},
        {"resume_ticket_id": "ctrt_" + "1" * 24},
        {"plan_token": "tok_123"},
        {"intent_digest": "dig_123"},
        {"draft_trial": {"draft_id": "d1"}},
        {"observed_recipe_id": "wbr_" + "1" * 16},
        {"continue_from_session_id": "wb_other01"},
        {"attachments": [{"filename": "a.xlsx"}]},
    ]
    for extra in forbidden_mixes:
        with pytest.raises(WorkbenchError) as exc_mix:
            validate_clarification_reply_payload(valid_reply, full_payload={"clarification_reply": valid_reply, **extra})
        assert exc_mix.value.status == 409
        assert exc_mix.value.code == "WORKBENCH_REQUEST_CONFLICT"


# ---------------------------------------------------------------------------
# G3-11: Both direct interpret() AND staged bind_data_intent() emit single-slot clarification cards
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_g3_11_direct_and_staged_planning_both_emit_single_slot_clarification(monkeypatch):
    ctx = _make_context()
    first = _make_data_intent(group_column="order.status")
    second = _make_data_intent(group_column="payment.status")

    # 1. Direct interpret() path
    calls_direct = iter([(first.model_dump(exclude_none=True), first), (second.model_dump(exclude_none=True), second)])

    async def _fake_ask_with_repair_direct(*_args, **_kwargs):
        return next(calls_direct)

    monkeypatch.setattr(task_planning, "_ask_with_repair", _fake_ask_with_repair_direct)
    res_direct = await task_planning.interpret(
        model=object(),
        prompt="按状态统计今年一季度订单",
        context=ctx,
    )
    assert res_direct.route == "clarify"
    assert isinstance(res_direct.clarification, dict)
    assert [o["label"] for o in res_direct.clarification["options"]] == ["订单信息 · 状态", "付款信息 · 状态"]

    # 2. Staged bind_data_intent() path
    staged = TaskIntent.model_validate({
        "route": "staged_data",
        "deferred_goals": [{"kind": "metric", "quote": "按状态统计今年一季度订单", "metric_kind": "count", "group_hint": "状态"}],
        "exclusions": ["排除已作废"],
        "full_scope": True,
        "navigation": {"app_hint": "ERP", "menu_path": ["订单管理"], "target_hint": "订单列表"},
    })
    calls_staged = iter([(first.model_dump(exclude_none=True), first), (second.model_dump(exclude_none=True), second)])

    async def _fake_ask_with_repair_staged(*_args, **_kwargs):
        return next(calls_staged)

    async def _fake_ask_arb(*_args, **_kwargs):
        return {"route": "clarify", "question": "请确认按哪个状态列统计"}

    monkeypatch.setattr(task_planning, "_ask_with_repair", _fake_ask_with_repair_staged)
    monkeypatch.setattr(task_planning, "_ask", _fake_ask_arb)
    res_staged = await task_planning.bind_data_intent(
        model=object(),
        prompt="按状态统计今年一季度订单",
        staged=staged,
        fresh_context=ctx,
    )
    assert res_staged.route == "clarify"
    assert isinstance(res_staged.clarification, dict)
    assert [o["label"] for o in res_staged.clarification["options"]] == ["订单信息 · 状态", "付款信息 · 状态"]


def test_build_priority_history_summary_respects_tier_order_under_tight_budget():
    summary = build_priority_history_summary(
        [{"label": f"步{i}", "status": "done", "result": f"输出{i}"} for i in range(1, 20)],
        pending_unknown_writes=["待核对写入:run_x(3条未知，不可重提)"],
        waiting_choice="待用户选择字段:A/B",
        pause_reason="CLARIFY_WAIT",
        goal_summary="这是一个很长的背景说明文字" * 20,
        max_chars=160,
    )
    assert len(summary) <= 160
    assert "待核对写入:run_x(3条未知，不可重提)" in summary
    assert "待用户选择字段:A/B" in summary
    assert "步19(输出19)" in summary
    assert "步1(输出1)" not in summary


@pytest.mark.asyncio
async def test_stream_turn_end_to_end_clarification_admission_and_supersede(tmp_path: Path, monkeypatch):
    from jiuwenswarm.genesis_workbench import runtime_bridge as rb

    sdir = _init_owned_session(tmp_path, session_id="wb_e2eclar01")
    store = PendingClarificationStore(sdir)
    conflict = detect_single_slot_field_conflict(
        _make_data_intent(group_column="order.status"),
        _make_data_intent(group_column="payment.status"),
        _make_context(),
    )
    assert conflict is not None
    rec = store.issue(
        wb_session_id="wb_e2eclar01",
        turn_id="wbt_init01",
        owner_key="u-alice",
        app_id="erp",
        agent_id="default-general",
        mode="read_only",
        tab_id=TAB_ID,
        original_prompt="按状态统计今年一季度订单",
        conflict=conflict,
    )

    monkeypatch.setattr(rb, "get_workspace_root_dir", lambda: tmp_path)
    (tmp_path / "workbench_sessions").mkdir(exist_ok=True)
    # Link session under workbench_sessions for claim_execution
    ws_sdir = _init_owned_session(tmp_path / "workbench_sessions", session_id="wb_e2eclar01")
    PendingClarificationStore(ws_sdir)._save(rec)

    fake_session = SimpleNamespace(
        directory=ws_sdir,
        binding={"owner": "u-alice", "app_id": "erp", "agent_id": "default-general"},
        instance_id="inst_1",
        origins=["https://erp.example.com"],
    )
    bridge = WorkbenchRuntimeBridge()
    bridge.execution = SimpleNamespace(match_context=lambda _p, **_k: fake_session)

    received_payloads: list[dict[str, Any]] = []

    async def _fake_stream_session_turn(payload: dict[str, Any], _wb_sid: str):
        received_payloads.append(payload)
        yield 'event: turn.done\ndata: {"ok": true}\n\n'

    monkeypatch.setattr(bridge, "_stream_session_turn", _fake_stream_session_turn)

    async def _collect(payload: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        out: list[tuple[str, dict[str, Any]]] = []
        async for raw_frame in bridge.stream_turn(payload):
            ev = ""
            data_obj: dict[str, Any] = {}
            for line in raw_frame.splitlines():
                if line.startswith("event: "):
                    ev = line[7:].strip()
                elif line.startswith("data: "):
                    data_obj = json.loads(line[6:])
            out.append((ev, data_obj))
        return out

    base_req = {
        "wb_session_id": "wb_e2eclar01",
        "session_instance_id": "inst_1",
        "app_id": "erp",
        "agent_id": "default-general",
        "mode": "read_only",
        "_require_runtime_instance": True,
    }

    # 1. Mixing clarification_reply + nav_choice -> rejected 409 WORKBENCH_REQUEST_CONFLICT
    frames_mix = await _collect({
        **base_req,
        "turn_request_id": "req_e2e_mix_001",
        "user_prompt": "第一个",
        "clarification_reply": {"question_id": rec["question_id"]},
        "nav_choice": {"token": "navt_" + "a" * 24, "option_id": "opt_1"},
    })
    assert frames_mix[0][0] == "turn.error"
    assert frames_mix[0][1]["code"] == "WORKBENCH_REQUEST_CONFLICT"
    assert received_payloads == []

    # 2. Ambiguous reply "状态" -> turn.incomplete keep_pending, card remains pending on disk!
    frames_amb = await _collect({
        **base_req,
        "turn_request_id": "req_e2e_amb_002",
        "user_prompt": "状态",
        "clarification_reply": {"question_id": rec["question_id"]},
    })
    assert frames_amb[0][0] == "turn.incomplete"
    assert frames_amb[0][1]["reason_code"] == "clarify"
    assert frames_amb[0][1]["clarification"]["question_id"] == rec["question_id"]
    assert PendingClarificationStore(ws_sdir).load()["status"] == "pending"
    assert received_payloads == []

    # 3. Valid reply "第二个" -> consumes atomically, writes turn_requests, injects clarified intent & original prompt!
    frames_ok = await _collect({
        **base_req,
        "turn_request_id": "req_e2e_ok_003",
        "user_prompt": "第二个",
        "clarification_reply": {"question_id": rec["question_id"]},
    })
    assert frames_ok[0][0] == "turn.done"
    assert len(received_payloads) == 1
    assert received_payloads[0]["_clarified_column"] == "payment.status"
    assert received_payloads[0]["_clarified_original_prompt"] == "按状态统计今年一季度订单"
    assert PendingClarificationStore(ws_sdir).load()["status"] == "answered"

    # 4. Second window / duplicate click with new turn_request_id -> WORKBENCH_CLARIFICATION_CONSUMED
    frames_dup = await _collect({
        **base_req,
        "turn_request_id": "req_e2e_dup_004",
        "user_prompt": "第二个",
        "clarification_reply": {"question_id": rec["question_id"]},
    })
    assert frames_dup[0][0] == "turn.error"
    assert frames_dup[0][1]["code"] == "WORKBENCH_CLARIFICATION_CONSUMED"
    assert len(received_payloads) == 1

    # 5. Normal new turn without clarification_reply supersedes abandoned pending clarification
    ws_store = PendingClarificationStore(ws_sdir)
    rec2 = ws_store.issue(
        wb_session_id="wb_e2eclar01",
        turn_id="wbt_init02",
        owner_key="u-alice",
        app_id="erp",
        agent_id="default-general",
        mode="read_only",
        tab_id=TAB_ID,
        original_prompt="按状态统计",
        conflict=conflict,
    )
    assert ws_store.load()["status"] == "pending"
    frames_new = await _collect({
        **base_req,
        "turn_request_id": "req_e2e_new_005",
        "user_prompt": "帮我换个问题：查一下供应商列表",
    })
    assert frames_new[0][0] == "turn.done"
    assert ws_store.load()["status"] == "invalidated"
    assert ws_store.load()["invalidated_reason"] == "superseded_by_new_turn"
    assert rec2["question_id"] == ws_store.load()["question_id"]

