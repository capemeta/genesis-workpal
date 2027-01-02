"""End-to-end tests for the 4 runtime wirings across D-2, D-3, E-1/E-2, and F-1."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench import multi_source, runtime_bridge
from jiuwenswarm.genesis_workbench.automation_flow import (
    AutomationRevisionRequest,
    FlowError,
    apply_automation_revision,
)
from jiuwenswarm.genesis_workbench.automation_runner import UnifiedAutomationRunner
from jiuwenswarm.genesis_workbench.browser_pool import WorkbenchBrowserPool
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.observed_recipes import (
    ObservedRecipeStore,
    SaveObservedRecipeRequest,
)
from jiuwenswarm.genesis_workbench.resume_ticket import InspectedTargetForm
from jiuwenswarm.genesis_workbench.task_planning import TabFillTarget
from jiuwenswarm.genesis_workbench.verification import Metric
from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector
from openjiuwen.core.foundation.tool import McpToolResult


# ---------------------------------------------------------------------------
# Wiring 1: D-2 UnifiedAutomationRunner controlled_export -> Electron download binding -> table_ingest
# ---------------------------------------------------------------------------

def _make_download_flow(namespace: str, step_overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    step: dict[str, Any] = {
        "id": "dl_orders",
        "op": "browser.download",
        "target_ref": "t_export_btn",
        "controlled_export": True,
        "query_digest": "q_orders_202604",
        "export_scope": "all",
        "expected_total_rows": 2,
        "required_full": False,  # This scenario verifies the file, not completeness of the source.
        "download_timeout_ms": 500,
    }
    if step_overrides:
        step.update(step_overrides)
    definition = {
        "schema_version": 2,
        "kind": "workbench_automation_flow",
        "purpose": "automation",
        "recording_contract": 2,
        "app_ref": "app_erp",
        "inputs": {},
        "policy": {"risk_tier": "readonly", "max_pages": 1, "max_rows": 100},
        "steps": [step],
    }
    catalog = {
        "app_id": "app_erp",
        "entry_page": {"path_prefix": "/orders"},
        "input_meta": {},
        "step_labels": {"dl_orders": "导出采购订单"},
        "columns": {},
        "targets": {
            "t_export_btn": {
                "label": "导出按钮",
                "cardinality": "one",
                "frame_chain": [],
                "strategies": [{"by": "role", "role": "button", "name": "导出", "exact": True}],
            },
        },
        "review_items": [],
    }
    from jiuwenswarm.genesis_workbench.automation_flow import _build_lock, fingerprint

    lock = _build_lock(definition, catalog)
    return {
        "revision": {
            "flow_ref": {
                "namespace": namespace,
                "task_id": "task_dl_1",
                "revision": 1,
                "definition_digest": fingerprint(definition, lock),
            },
            "definition": definition,
            "lock": lock,
        },
        "catalog": catalog,
        "name": "受控导出测试",
    }


class _MockDownloadDriver:
    def __init__(self, export_dir: Path, *, pending_once: bool = False, duplicate_count: int = 0) -> None:
        self.export_dir = export_dir
        self.pending_once = pending_once
        self.duplicate_count = duplicate_count
        self.exec_calls: list[dict[str, Any]] = []
        self.begin_calls: list[dict[str, Any]] = []
        self.consume_calls: int = 0
        self._active_binding: dict[str, Any] | None = None
        self._written_path: Path | None = None

    def set_mask(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True}

    def begin_controlled_download(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.begin_calls.append(payload)
        self._active_binding = dict(payload)
        return {"ok": True, "bindingId": payload["bindingId"]}

    def exec_step(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.exec_calls.append(payload)
        if payload.get("op") == "browser.download" and self._active_binding is not None:
            bid = self._active_binding["bindingId"]
            out = self.export_dir / f"{bid}_orders.csv"
            out.write_text("order_no,amount\nPO001,100.00\nPO002,200.00\n", encoding="utf-8")
            self._written_path = out
        return {"ok": True}

    def consume_controlled_download(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.consume_calls += 1
        if self.pending_once and self.consume_calls == 1:
            return {"ok": False, "error": "EXPORT_PENDING"}
        assert self._active_binding is not None and self._written_path is not None
        return {
            "ok": True,
            "duplicateCount": self.duplicate_count,
            "receipt": {
                "binding_id": self._active_binding["bindingId"],
                "download_id": f"dl_{self._active_binding['bindingId']}",
                "tab_id": tab_id,
                "origin": self._active_binding["origin"],
                "query_digest": self._active_binding["queryDigest"],
                "state": "completed",
                "file_path": str(self._written_path),
                "filename": self._written_path.name,
                "total_bytes": self._written_path.stat().st_size,
                "received_bytes": self._written_path.stat().st_size,
                "mtime_ms": int(self._written_path.stat().st_mtime * 1000) + 5,
                "export_scope": self._active_binding["exportScope"],
                "expected_total_rows": self._active_binding["expectedTotalRows"],
            },
        }


def test_wiring_d2_controlled_export_end_to_end_and_unauthorized_zero_clicks(tmp_path: Path):
    ns = "ns_d2_e2e"
    doc = _make_download_flow(ns)
    export_dir = tmp_path / "session_exports"
    export_dir.mkdir(parents=True, exist_ok=True)

    # 1. Unauthorized controlled export -> 0 clicks, raises EXPORT_NOT_AUTHORIZED
    unauth_driver = _MockDownloadDriver(export_dir)
    unauth_runner = UnifiedAutomationRunner(
        driver=unauth_driver,
        run_store=RunStateStore(tmp_path / "runs_unauth"),
    )
    unauth_runner.export_session_dir = export_dir
    unauth_runner.authorized_export_steps = set()
    with pytest.raises(WorkbenchError) as exc_unauth:
        unauth_runner.execute(
            document=doc,
            namespace=ns,
            tab_id="tab_1",
            expected_origin="https://erp.example.local",
            inputs={},
            execution_mode="execute",
        )
    assert exc_unauth.value.code == "EXPORT_NOT_AUTHORIZED"
    assert len(unauth_driver.exec_calls) == 0
    assert len(unauth_driver.begin_calls) == 0

    # 2. Authorized controlled export with async EXPORT_PENDING poll -> completes & ingests dataset
    ok_driver = _MockDownloadDriver(export_dir, pending_once=True)
    ok_runner = UnifiedAutomationRunner(
        driver=ok_driver,
        run_store=RunStateStore(tmp_path / "runs_ok"),
    )
    ok_runner.export_session_dir = export_dir
    ok_runner.authorized_export_steps = {"dl_orders"}
    res_ok = ok_runner.execute(
        document=doc,
        namespace=ns,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        inputs={},
        execution_mode="execute",
    )
    assert res_ok["status"] == "completed", res_ok
    assert res_ok["counters"]["controlled_exports"] == 1
    assert ok_driver.consume_calls == 2

    # 3. Duplicate arrival from Electron host fails closed with EXPORT_DUPLICATE_ARRIVAL
    dup_driver = _MockDownloadDriver(export_dir, duplicate_count=1)
    dup_runner = UnifiedAutomationRunner(
        driver=dup_driver,
        run_store=RunStateStore(tmp_path / "runs_dup"),
    )
    dup_runner.export_session_dir = export_dir
    dup_runner.authorized_export_steps = {"dl_orders"}
    res_dup = dup_runner.execute(
        document=doc,
        namespace=ns,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        inputs={},
        execution_mode="execute",
    )
    assert res_dup["status"] != "completed"
    assert res_dup["stop_reason"] == "EXPORT_DUPLICATE_ARRIVAL"


# ---------------------------------------------------------------------------
# Wiring 2: D-3 runtime_bridge._summarize_tool_result & WorkbenchBrowserPool loop_guard
# ---------------------------------------------------------------------------

def test_wiring_d3_summarize_tool_result_preserves_status_and_strips_cursors_and_secrets():
    huge_payload = {
        "status": "partial",
        "reason": "PAGE_LIMIT_REACHED",
        "failed_count": 2,
        "pending_count": 1,
        "coverage": {"status": "partial", "pages": 5, "next_cursor": "CUR_SECRET_1"},
        "next_cursor": "CUR_SECRET_2",
        "continuation": "CONT_SECRET_3",
        "session_token": "Bearer_SHOULD_NEVER_LEAK",
        "records": [{"id": f"PO{i:04d}", "note": "x" * 120, "token": "SECRET_ROW_TOK"} for i in range(40)],
    }
    succeeded, preview, detail = runtime_bridge._summarize_tool_result(huge_payload)
    assert succeeded is True
    assert "CUR_SECRET_1" not in preview and "CUR_SECRET_1" not in detail
    assert "CUR_SECRET_2" not in preview and "CUR_SECRET_2" not in detail
    assert "CONT_SECRET_3" not in preview and "CONT_SECRET_3" not in detail
    assert "Bearer_SHOULD_NEVER_LEAK" not in detail
    assert "SECRET_ROW_TOK" not in detail
    parsed = json.loads(detail)
    assert parsed["status"] == "partial"
    assert parsed["failed_count"] == 2
    assert parsed["pending_count"] == 1
    assert parsed["data_truncated"] is True
    assert parsed["preview_truncated"] is True

    # Small normal status payloads retain user-visible fields such as message/url
    ok_small, small_preview, small_detail = runtime_bridge._summarize_tool_result(
        {"status": "ok", "message": "已打开采购订单页面", "url": "/orders"},
    )
    assert ok_small is True
    assert "已打开采购订单页面" in small_preview
    assert "/orders" in small_detail


@pytest.mark.asyncio
async def test_wiring_d3_browser_pool_loop_guard_blocks_stagnation_and_oscillation_without_blocking_progress(tmp_path: Path):
    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path,
        app_id="app_erp",
        app_name="ERP",
        exec_mode="guided_auto",
        context_tab_id="tab_main",
    )

    class _FakePrimary:
        def __init__(self) -> None:
            self.calls = 0
            self.responses: list[McpToolResult] = []

        async def call_tool(self, tool_name: str, args: dict[str, Any], *, timeout: float = 0) -> McpToolResult:
            self.calls += 1
            if self.responses:
                return self.responses.pop(0)
            return McpToolResult(success=False, data={"result": "still disabled"}, error="CLICK_FAILED")

    primary = _FakePrimary()
    pool = WorkbenchBrowserPool(primary, collector, lambda *_: None)

    # 1. Legitimate distinct clicks returning identical "Clicked" text do NOT trip stagnation
    primary.responses = [
        McpToolResult(success=True, data={"result": "Clicked"})
        for _ in range(6)
    ]
    for i in range(6):
        res = await pool.call_tool("browser_click", {"selector": f"#btn-{i}"})
        assert res.success is True

    # 2. 5 stagnant retries with rotating random `ref` trip STAGNATION_LIMIT_REACHED; 6th call has 0 dispatch
    calls_before = primary.calls
    last_res = None
    for i in range(5):
        last_res = await pool.call_tool("browser_click", {"selector": ".next-btn", "ref": f"e{i + 10}"})
    assert last_res is not None and last_res.success is False
    assert "STAGNATION_LIMIT_REACHED" in str(last_res.error)
    assert primary.calls == calls_before + 5

    # 6th call for the same stagnant target is blocked BEFORE reaching primary.call_tool
    sixth = await pool.call_tool("browser_click", {"selector": ".next-btn", "ref": "e999"})
    assert sixth.success is False
    assert "STAGNATION_LIMIT_REACHED" in str(sixth.error)
    assert primary.calls == calls_before + 5

    # Switching to a DIFFERENT valid selector is NOT permanently locked out
    primary.responses = [McpToolResult(success=True, data={"result": "Clicked other"})]
    other_res = await pool.call_tool("browser_click", {"selector": "#other-valid-btn"})
    assert other_res.success is True

    # 3. A -> B -> A -> B oscillation blocks on the 4th step with OSCILLATION_DETECTED
    collector_osc = WorkbenchTurnEventCollector(
        session_dir=tmp_path,
        app_id="app_erp",
        app_name="ERP",
        exec_mode="guided_auto",
        context_tab_id="tab_main",
    )
    primary_osc = _FakePrimary()
    pool_osc = WorkbenchBrowserPool(primary_osc, collector_osc, lambda *_: None)
    osc_res = None
    for page in ("1", "2", "1", "2"):
        osc_res = await pool_osc.call_tool("browser_navigate", {"page": page})
    assert osc_res is not None and osc_res.success is False
    assert "OSCILLATION_DETECTED" in str(osc_res.error)


# ---------------------------------------------------------------------------
# Wiring 3: E-1 -> E-2 multi_source.prepare_reconciled_oa_draft orchestration
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_wiring_e1_e2_multi_source_prepare_reconciled_oa_draft(tmp_path: Path, monkeypatch):
    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path,
        app_id="erp",
        app_name="ERP",
        exec_mode="guided_auto",
        context_tab_id="tab_erp",
        runtime_permissions=frozenset({"read", "fill"}),
    )
    stopped: list[tuple[str, str]] = []
    inspect_calls: list[str] = []

    async def _fake_inspect(tab_id: str) -> InspectedTargetForm:
        inspect_calls.append(tab_id)
        return InspectedTargetForm(
            tab_id=tab_id,
            app_id="oa_app",
            app_name="OA",
            url="https://oa.example.local/draft",
            url_path="/draft",
            title="OA 草稿",
            fill_guard="guard_oa_1",
            valid_field_ids=frozenset({"f_order_no", "f_diff_yuan"}),
            forms_for_prompt=(
                {"field_id": "f_order_no", "input_type": "text", "label": "订单编号", "current_value": ""},
                {"field_id": "f_diff_yuan", "input_type": "number", "label": "差额(元)", "current_value": ""},
            ),
            inspected_at=1000.0,
        )

    stage_tracker = SimpleNamespace(start=lambda *a, **k: None, finish=lambda *a, **k: None)
    ctx = SimpleNamespace(
        collector=collector,
        exec_mode="guided_auto",
        user_prompt="核对 2026-04 采购应付与实付差异并生成 OA 草稿",
        inspect_target_form=_fake_inspect,
        stage_tracker=stage_tracker,
        chosen_nav_choice=None,
        resume_on_current_page=False,
        resumed_ticket=None,
        stop_plan=lambda kind, msg, **kw: stopped.append((kind, msg)),
    )
    tab_oa = "tab_" + "a" * 32
    fill_target = TabFillTarget(app_hint="OA", tab_id=tab_oa, menu_path=[])

    orders = [
        {"order_no": "PO-001", "payable_yuan": "100.00", "currency": "CNY", "acceptance_status": "ACCEPTED"},
        {"order_no": "PO-002", "payable_yuan": "200.00", "currency": "CNY", "acceptance_status": "ACCEPTED"},
        {"order_no": "PO-003", "payable_yuan": "50.00", "currency": "CNY", "acceptance_status": "ACCEPTED"},
    ]
    payments = [
        {"payment_id": "PAY-1", "source_order_no": "001", "net_paid_fen": 7000, "currency": "CNY", "posting_status": "POSTED"},
        {"payment_id": "PAY-2", "source_order_no": "002", "net_paid_fen": 20000, "currency": "CNY", "posting_status": "POSTED"},
        {"payment_id": "PAY-3", "source_order_no": "004", "net_paid_fen": 2000, "currency": "CNY", "posting_status": "POSTED"},
    ]

    # 1. Partial source blocks BEFORE touching target OA form (0 inspect_target_form calls)
    ok_partial, out_partial = await multi_source.prepare_reconciled_oa_draft(
        ctx,
        fill_target,
        orders=orders,
        payments=payments,
        orders_meta={"dataset_id": "ds_po", "coverage": {"status": "partial"}, "captured_at": "2026-04-30T10:00:00Z"},
        payments_meta={"dataset_id": "ds_pay", "coverage": {"status": "complete"}, "captured_at": "2026-04-30T10:05:00Z"},
        source_app_ids=["erp", "fin"],
        allowed_source_app_ids={"erp", "fin"},
        resolved_fill=(tab_oa, "oa_app", "OA"),
        order_key_rule={"strip_prefix": "PO-"},
    )
    assert ok_partial is False
    assert out_partial["prefill_plan"] is None
    assert len(inspect_calls) == 0
    assert len(stopped) == 1

    # 2. Full verified sources -> inspects OA form once & generates draft-only plan for PO 001 (diff 30.00)
    ok_full, out_full = await multi_source.prepare_reconciled_oa_draft(
        ctx,
        fill_target,
        orders=orders,
        payments=payments,
        orders_meta={"dataset_id": "ds_po", "coverage": {"status": "complete"}, "captured_at": "2026-04-30T10:00:00Z"},
        payments_meta={"dataset_id": "ds_pay", "coverage": {"status": "complete"}, "captured_at": "2026-04-30T10:05:00Z"},
        source_app_ids=["erp", "fin"],
        allowed_source_app_ids={"erp", "fin"},
        resolved_fill=(tab_oa, "oa_app", "OA"),
        order_key_rule={"strip_prefix": "PO-"},
    )
    assert ok_full is True, out_full
    assert len(inspect_calls) == 1
    plan = out_full["prefill_plan"]
    assert plan["allow_submit"] is False
    assert plan["excluded_review_count"] == 2
    assert len(plan["drafts"]) == 1
    by_id = {f["field_id"]: f for f in plan["drafts"][0]["fields"]}
    assert by_id["f_order_no"]["proposed_value"] == "001"
    assert by_id["f_diff_yuan"]["proposed_value"] == "30.00"

    # Exercise the runtime binding, including independently authorized source snapshots.
    ctx.user_prompt = "核对采购应付与实付差额，生成 OA 草稿"
    tables = {"erp": [{**orders[0], "order_no": "001"}], "fin": payments[:1]}
    snapshots = {}
    steps = []
    for aid, rows in tables.items():
        collector.read_target_tabs[aid] = aid
        captured = {
            "source_kind": "api_capture", "dataset_id": aid, "source_app_id": aid, "records_sha256": aid,
            "columns": list(rows[0]), "coverage": {"status": "complete"}, "total_records": 1,
            "collection": {"terminated": True, "received_rows": 1}, "created_at": "2026-04-30T10:00:00Z",
        }
        snapshots[aid] = (captured, rows)
        steps.append(SimpleNamespace(dataset_id=aid, tab_id=aid, app_id=aid, records_sha256=aid))
    monkeypatch.setattr(multi_source, "load_dataset", lambda directory, key: snapshots[key])
    target = (tab_oa, "oa_app", "OA")
    assert multi_source._purchase_reconciliation(ctx.user_prompt)
    assert await multi_source._prepare_purchase_review(ctx, fill_target, steps, [], target)
    assert [field["value"] for field in collector.fill_plan] == ["001", "30.00"]
    assert collector.oa_draft_review["submit_dispatched"] == 0
    assert collector.evidence.reconciled_sources == {"erp": "erp", "fin": "fin"}
    assert collector.requires_human_submit
    snapshots["erp"][0]["records_sha256"] = "changed"
    assert not await multi_source._prepare_purchase_review(ctx, fill_target, steps, [], target)
    assert len(inspect_calls) == 2



# ---------------------------------------------------------------------------
# Wiring 4: F-1 parameterization guard wired into apply_automation_revision & ObservedRecipeStore.save
# ---------------------------------------------------------------------------

def test_wiring_f1_parameterization_enforced_in_revision_and_recipe_save(tmp_path: Path):
    # 1. automation_flow.apply_automation_revision rejects ephemeral node IDs & :nth-child selectors
    ns = "ns_f1_e2e"
    doc = _make_download_flow(ns)
    base_req = {
        "app_id": "app_erp",
        "agent_id": "default-general",
        "mode": "guided_auto",
        "expected_edit_version": "a" * 64,
        "action": "update_target",
    }
    with pytest.raises(FlowError) as exc_ephemeral:
        apply_automation_revision(
            doc,
            AutomationRevisionRequest(
                **base_req,
                payload={
                    "target_id": "t_export_btn",
                    "strategies": [{"by": "css_safe", "selector": "#el-id-9876-4"}],
                },
            ),
            ns,
        )
    assert exc_ephemeral.value.reason == "EPHEMERAL_NODE_ID_FORBIDDEN"

    with pytest.raises(FlowError) as exc_pos:
        apply_automation_revision(
            doc,
            AutomationRevisionRequest(
                **base_req,
                payload={
                    "target_id": "t_export_btn",
                    "strategies": [{"by": "css_safe", "selector": "tr:nth-child(1) button"}],
                },
            ),
            ns,
        )
    assert exc_pos.value.reason == "STATIC_POSITION_FORBIDDEN"

    # Parameterized semantic strategy succeeds
    revised = apply_automation_revision(
        doc,
        AutomationRevisionRequest(
            **base_req,
            payload={
                "target_id": "t_export_btn",
                "strategies": [{"by": "role", "role": "button", "name": "导出全部", "exact": True}],
            },
        ),
        ns,
    )
    assert revised["revision"]["flow_ref"]["revision"] == 2

    # 2. ObservedRecipeStore.save rejects static position intent & literal business IDs
    store = ObservedRecipeStore(tmp_path / "recipes", owner_key="user_a", app_id="app_erp")
    metric = Metric(metric="count")
    with pytest.raises(WorkbenchError) as exc_static:
        store.save(
            SaveObservedRecipeRequest(
                name="坏配方",
                app_id="app_erp",
                original_prompt="统计最新一条订单",
                menu_path=["采购管理", "最新一条"],
                api_url_path="/api/orders/list",
                metrics=[metric],
            ),
        )
    assert exc_static.value.code == "STATIC_POSITION_FORBIDDEN"

    with pytest.raises(WorkbenchError) as exc_lit:
        store.save(
            SaveObservedRecipeRequest(
                name="含单号配方",
                app_id="app_erp",
                original_prompt="排除 PO20260401001",
                menu_path=["采购管理", "订单列表"],
                exclusions=["PO20260401001"],
                api_url_path="/api/orders/list",
                metrics=[metric],
            ),
        )
    assert exc_lit.value.code == "LITERAL_BUSINESS_ID_FORBIDDEN"

    # Valid parameterized recipe (including numeric year-month menu label) saves cleanly
    saved = store.save(
        SaveObservedRecipeRequest(
            name="正常采购订单统计",
            app_id="app_erp",
            original_prompt="统计采购订单总数",
            menu_path=["202604", "订单列表"],
            exclusions=["已作废"],
            api_url_path="/api/orders/list",
            metrics=[metric],
        ),
    )
    assert saved.recipe_id.startswith("wbr_")
