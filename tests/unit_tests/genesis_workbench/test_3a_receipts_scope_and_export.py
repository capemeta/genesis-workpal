"""Round 3A acceptance tests: operation receipts, per-field extract scoping & lossless export.

Covers: G1-05, G1-06, G1-11, G1-12, G1-13, G1-14, G1-18, G1-19, G1-21 (scenarios 1, 4, 5).
(G1-01..03 and G1-10 are regression-verified alongside this suite in pagination/recipe/A3 suites.)
"""

from __future__ import annotations

import copy
from decimal import Decimal
from io import BytesIO
import json
from pathlib import Path
from typing import Any

import openpyxl
import pytest

from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench.automation_dataset import export_extracted_xlsx
from jiuwenswarm.genesis_workbench.automation_flow import (
    AutomationRevisionRequest,
    _seal_automation_revision,
    validate_automation_document,
)
from jiuwenswarm.genesis_workbench.automation_runner import UnifiedAutomationRunner
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.extraction_contract import (
    classify_field_reading,
    disambiguate_export_headers,
    validate_extract_receipt,
)
from jiuwenswarm.genesis_workbench.flow_contract import FlowError
from jiuwenswarm.genesis_workbench.jsonl_integrity import JsonlIntegrityError, read_extracted_jsonl_strict
from jiuwenswarm.genesis_workbench.skills_recorder import SaveTeaching
from jiuwenswarm.genesis_workbench.task_drafts import DraftStore
from test_automation_a2 import NAMESPACE, ORIGIN


def _scope(owner: str = "owner-3a", app_id: str = "app_erp") -> dict[str, Any]:
    return {"owner": owner, "app_id": app_id, "agent_id": "default-general", "mode": "guided_auto", "policy_digest": "p-3a"}


def _compile_base_draft(store: DraftStore, *, name: str = "详情抽取流程") -> dict[str, Any]:
    req = SaveTeaching.model_validate({
        "app_id": "app_erp",
        "agent_id": "default-general",
        "mode": "guided_auto",
        "scope": store.namespace,
        "name": name,
        "read_only": False,
        "version": 3,
        "page_path": "/orders",
        "controls": {"c_1_1": {"tag": "span", "accessibleName": "占位", "testId": "stub"}},
        "steps": [{"kind": "manual", "frame": 1, "frame_origin": "main", "control": 1, "control_ref": "c_1_1"}],
        "gaps": [],
    })
    saved = store.save_teaching(req)
    return store.compile_teaching_note(saved["draft_id"], app_id="app_erp", name=name)


def _rev_req(edit_version: str, action: str, payload: dict[str, Any]) -> AutomationRevisionRequest:
    return AutomationRevisionRequest(
        app_id="app_erp",
        agent_id="default-general",
        mode="guided_auto",
        expected_edit_version=edit_version,
        action=action,
        payload=payload,
    )


class _ScriptedExtractDriver:
    def __init__(self, responses: list[dict[str, Any]], *, table_rows: list[dict[str, Any]] | None = None) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.heal_calls: list[dict[str, Any]] = []
        self.table_rows = table_rows or []

    def set_mask(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True}

    def scan_table(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "ok": True,
            "tableInstance": "tbl_1",
            "rowCount": len(self.table_rows),
            "rows": self.table_rows,
            "nextButtonState": "disabled",
            "pager": {"current": 1, "pageCount": 1, "totalRows": len(self.table_rows), "nextState": "disabled"},
        }

    def exec_step(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(copy.deepcopy(payload))
        if not self.responses:
            return {"ok": True, "status": "applied", "observed": {}}
        resp = copy.deepcopy(self.responses.pop(0))
        if resp.get("_echo_corr") and payload.get("actionCorrelationId"):
            resp.pop("_echo_corr", None)
            resp.setdefault("observed", {})["actionCorrelationId"] = payload["actionCorrelationId"]
        return resp

    def observe_candidates(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.heal_calls.append(copy.deepcopy(payload))
        return {
            "ok": True,
            "ticket": "heal_tok_1",
            "candidates": [{"candidate_id": "c1", "label": "状态", "strategies": [{"by": "id", "value": "st_new"}]}],
        }


def test_g1_05_network_idle_rejected_in_single_step_and_full_run(tmp_path: Path):
    body = {
        "schema_version": 2,
        "app_ref": "local_app",
        "purpose": "automation",
        "recording_contract": 2,
        "scope": {"filters": "explicit_only", "time_zone": "Asia/Shanghai"},
        "inputs": {},
        "policy": {"risk_tier": "readonly", "max_pages": 1, "max_rows": 10, "enable_execution_mask": False},
        "steps": [
            {"id": "w_net", "op": "browser.wait_for", "target_ref": "t1", "until": "network_idle", "timeout_ms": 1000},
            {"id": "ext_after", "op": "data.extract_fields", "fields": [{"alias": "a1", "target_ref": "t1", "extract": "text"}]},
        ],
        "require": {"outputs": ["ext_after"], "checks": ["origin_lock"]},
    }
    doc = {
        "revision": {"flow_ref": {"namespace": NAMESPACE, "task_id": "task_g105", "revision": 1, "definition_digest": ""}, "definition": body, "lock": []},
        "catalog": {
            "app_id": "app_orders",
            "entry_page": {"path_prefix": "/"},
            "input_meta": {},
            "step_labels": {"w_net": "等待网络空闲", "ext_after": "抽取"},
            "columns": {},
            "targets": {"t1": {"label": "表", "cardinality": "one", "frame_chain": [], "strategies": [{"by": "id", "value": "tbl"}]}},
            "review_items": [],
        },
        "name": "network_idle 阻断测试",
    }
    _seal_automation_revision(doc, namespace=NAMESPACE, task_id="task_g105", next_revision=1)
    drv = _ScriptedExtractDriver([])
    runner = UnifiedAutomationRunner(driver=drv, run_store=RunStateStore(tmp_path / "runs"))

    # Single-step rejects network_idle without calling driver
    ss = runner.execute_single_step(
        document=doc, namespace=NAMESPACE, tab_id="tab_1", step_id="w_net", expected_origin=ORIGIN,
    )
    assert ss["status"] == "failed"
    assert ss["stop_reason"] == "WAIT_NETWORK_IDLE_UNVERIFIABLE"
    assert drv.calls == []

    # Full run rejects network_idle and NEVER runs downstream extract step
    full = runner.execute(
        document=doc, namespace=NAMESPACE, tab_id="tab_1", expected_origin=ORIGIN, execution_mode="execute",
    )
    assert full["status"] != "completed"
    assert full["stop_reason"] == "WAIT_NETWORK_IDLE_UNVERIFIABLE"
    assert drv.calls == []


@pytest.mark.parametrize("policy", ["abort", "skip_and_record"])
def test_g1_06_no_previous_row_leak_and_genuine_values_and_dedupe(tmp_path: Path, policy: str):
    body = {
        "schema_version": 2,
        "app_ref": "local_app",
        "purpose": "automation",
        "recording_contract": 2,
        "scope": {"filters": "explicit_only", "time_zone": "Asia/Shanghai"},
        "inputs": {},
        "policy": {"risk_tier": "readonly", "max_pages": 1, "max_rows": 10, "enable_execution_mask": False},
        "steps": [
            {
                "id": "loop_1",
                "op": "table.for_each_row",
                "table_ref": "t_tbl",
                "row_ref": "t_row",
                "column_refs": ["c_no"],
                "key_column_refs": ["c_no"],
                "pagination": {"mode": "current_page"},
                "on_row_error": policy,
                "max_pages": 1,
                "max_rows": 10,
                "body": [
                    {
                        "id": "ext_row",
                        "op": "data.extract_fields",
                        "fields": [
                            {"alias": "st", "target_ref": "t_st", "extract": "text"},
                            {"alias": "qty", "target_ref": "t_qty", "extract": "text"},
                            {"alias": "flag", "target_ref": "t_flag", "extract": "text"},
                            {"alias": "note", "target_ref": "t_note", "extract": "text"},
                        ],
                        "required_aliases": ["st"],
                    },
                    {
                        "id": "if_use_st",
                        "op": "flow.if",
                        "when": {"op": "var_compare", "var_ref": "st", "comparator": "eq", "value": {"source": "constant", "value": "已发货"}},
                        "on_unknown": "pause_human",
                        "then": [{"id": "w_ok", "op": "browser.wait_for", "target_ref": "t_tbl", "until": "visible", "timeout_ms": 200}],
                    },
                ],
            },
        ],
        "require": {"outputs": ["loop_1"], "checks": ["origin_lock", "extract_required_aliases"]},
    }
    doc = {
        "revision": {"flow_ref": {"namespace": NAMESPACE, "task_id": "task_g106", "revision": 1, "definition_digest": ""}, "definition": body, "lock": []},
        "catalog": {
            "app_id": "app_orders",
            "entry_page": {"path_prefix": "/"},
            "input_meta": {},
            "step_labels": {"loop_1": "逐行抽取", "ext_row": "抽取行", "if_use_st": "检查状态", "w_ok": "确认"},
            "columns": {"c_no": {"header": "单号"}},
            "extract_step_labels": {
                "ext_row": {
                    "st": {"label": "状态"},
                    "qty": {"label": "数量"},
                    "flag": {"label": "标志"},
                    "note": {"label": "备注"},
                },
            },
            "targets": {
                "t_tbl": {"label": "表", "cardinality": "one", "frame_chain": [], "strategies": [{"by": "id", "value": "tbl"}]},
                "t_row": {"label": "行", "cardinality": "many", "frame_chain": [], "strategies": [{"by": "css_safe", "selector": "tr"}]},
                "t_st": {"label": "状态", "cardinality": "one", "frame_chain": [], "within_ref": "$current_row", "strategies": [{"by": "css_safe", "selector": ".st"}]},
                "t_qty": {"label": "数量", "cardinality": "one", "frame_chain": [], "within_ref": "$current_row", "strategies": [{"by": "css_safe", "selector": ".qty"}]},
                "t_flag": {"label": "标志", "cardinality": "one", "frame_chain": [], "within_ref": "$current_row", "strategies": [{"by": "css_safe", "selector": ".flag"}]},
                "t_note": {"label": "备注", "cardinality": "one", "frame_chain": [], "within_ref": "$current_row", "strategies": [{"by": "css_safe", "selector": ".note"}]},
            },
            "review_items": [],
        },
        "name": "两行抽取隔离",
    }
    _seal_automation_revision(doc, namespace=NAMESPACE, task_id="task_g106", next_revision=1)
    rows = [
        {"rawKey": "ORD-1", "domIndex": 0, "tableInstance": "tbl_1", "recordVersion": "v1", "cells": {"c_no": "ORD-1"}},
        {"rawKey": "ORD-2", "domIndex": 1, "tableInstance": "tbl_1", "recordVersion": "v1", "cells": {"c_no": "ORD-2"}},
    ]
    drv = _ScriptedExtractDriver(
        responses=[
            # Row 1: st="已发货", qty="0", flag="false", note=""
            {"_echo_corr": True, "ok": True, "status": "applied", "observed": {"extracted": {"st": "已发货", "qty": "0", "flag": "false", "note": ""}, "missing": [], "missingReasons": {}}},
            # Row 1 then-branch wait_for succeeds
            {"ok": True, "status": "applied", "observed": {"state": "visible"}},
            # Row 2: required `st` is missing!
            {"_echo_corr": True, "ok": True, "status": "applied", "observed": {"extracted": {"qty": "5", "flag": "true", "note": "x"}, "missing": ["st"], "missingReasons": {"st": "missing"}}},
        ],
        table_rows=rows,
    )
    run_store = RunStateStore(tmp_path / "runs")
    runner = UnifiedAutomationRunner(driver=drv, run_store=run_store)
    # Disable auto-heal for this assertion so we verify exact stop_reason EXTRACT_REQUIRED_MISSING
    doc["revision"]["definition"]["policy"]["max_heals_per_run"] = 0
    _seal_automation_revision(doc, namespace=NAMESPACE, task_id="task_g106", next_revision=1)

    res = runner.execute(
        document=doc, namespace=NAMESPACE, tab_id="tab_1", expected_origin=ORIGIN, execution_mode="execute",
    )
    assert res["status"] != "completed"
    assert res["stop_reason"] == ("EXTRACT_REQUIRED_MISSING" if policy == "abort" else "COLLECTION_INCOMPLETE")
    assert [r["outcome"] for r in res["ledger_preview"]] == ["succeeded", "failed"]
    # Row 2 MUST NOT run `if_use_st`'s wait_for using Row 1's leaked `st="已发货"`!
    wait_calls = [c for c in drv.calls if c["op"] == "browser.wait_for"]
    assert len(wait_calls) == 1

    # Exactly 1 verified v2 record persisted for Row 1 (preserving "0", "false", "")
    ext_path = run_store._resolve_run_dir(res["run_id"]) / "extracted.jsonl"
    _, _, deduped = read_extracted_jsonl_strict(ext_path)
    assert len(deduped) == 1
    assert deduped[0]["schema_version"] == 2
    assert deduped[0]["values_by_alias"] == {"st": "已发货", "qty": "0", "flag": "false", "note": ""}


def test_g1_11_g1_14_duplicate_status_titles_swap_order_metadata_formula_and_legacy_v1(tmp_path: Path):
    # Two distinct aliases both titled "状态", plus metadata collision ("序号"), truncation collision, and formula prefix
    long_base = "超长字段标题用于验证四十八字符截断后依然保持唯一性测试前缀数据内容ABCD"
    records = [
        {
            "schema_version": 2,
            "output_id": "ext_1",
            "step_id": "read_order",
            "display_label": "ORD-1",
            "columns": [
                {"alias": "order_state", "label": "状态", "source_label": "订单"},
                {"alias": "pay_state", "label": "状态", "source_label": "付款"},
                {"alias": "seq_col", "label": "序号"},
                {"alias": "long_a", "label": long_base + "1"},
                {"alias": "long_b", "label": long_base + "2"},
                {"alias": "formula_col", "label": "=SUM(A1)"},
            ],
            "values_by_alias": {
                "order_state": "已发货",
                "pay_state": "未付款",
                "seq_col": "001",
                "long_a": "VAL-A",
                "long_b": "VAL-B",
                "formula_col": "=1+1",
            },
            "missing": [],
            "missing_reasons": {},
            "ts": "2026-12-28T03:00:00Z",
        },
        # Row 2 swaps column order in `columns` AND has missing pay_state (G1-11 + G1-18)
        {
            "schema_version": 2,
            "output_id": "ext_2",
            "step_id": "read_order",
            "display_label": "ORD-2",
            "columns": [
                {"alias": "pay_state", "label": "状态", "source_label": "付款"},
                {"alias": "order_state", "label": "状态", "source_label": "订单"},
            ],
            "values_by_alias": {"order_state": "已完成"},
            "missing": ["pay_state"],
            "missing_reasons": {"pay_state": "missing"},
            "ts": "2026-12-28T03:01:00Z",
        },
        # Legacy v1 record with only one stored value (must go to separate sheet, never fabricate missing col!)
        {
            "step_id": "old_step",
            "display_label": "OLD-1",
            "fields": {"状态": "历史单值"},
            "ts": "2026-12-27T00:00:00Z",
        },
    ]

    xlsx_bytes = export_extracted_xlsx(run_id="run_g111", records=records)
    wb = openpyxl.load_workbook(BytesIO(xlsx_bytes))
    assert "详情抽取结果" in wb.sheetnames
    assert "历史格式记录" in wb.sheetnames
    assert "缺失与异常说明" in wb.sheetnames

    ws = wb["详情抽取结果"]
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    # All headers strictly unique!
    assert len(headers) == len(set(headers))
    assert headers[4] == "订单 · 状态"
    assert headers[5] == "付款 · 状态"
    assert headers[6] == "序号 (2)"  # avoided metadata "序号" collision
    assert headers[9].startswith("'=SUM(A1)")  # formula-safe header

    # Row 1 values match by alias identity (NOT merged by title!)
    assert ws.cell(2, 5).value == "已发货"
    assert ws.cell(2, 6).value == "未付款"
    assert ws.cell(2, 8).value == "VAL-A"
    assert ws.cell(2, 9).value == "VAL-B"
    assert ws.cell(2, 10).value == "'=1+1"

    # Row 2 (swapped column order) STILL places order_state in col 5 and empty in col 6 (missing noted in gap sheet!)
    assert ws.cell(3, 5).value == "已完成"
    assert ws.cell(3, 6).value in (None, "")

    # Gap sheet records exact missing reason
    ws_gap = wb["缺失与异常说明"]
    assert ws_gap.cell(2, 3).value == "付款 · 状态"
    assert ws_gap.cell(2, 4).value == "missing"

    # Legacy sheet preserves v1 honestly without fabricating extra columns
    ws_old = wb["历史格式记录"]
    assert ws_old.max_row == 2
    assert ws_old.cell(2, 5).value == "历史单值"

    # Future unsupported schema_version MUST reject cleanly (never silently export empty sheet!)
    p_future = tmp_path / "future.jsonl"
    p_future.write_text('{"schema_version":99,"step_id":"s1","columns":[],"values_by_alias":{}}\n', encoding="utf-8")
    with pytest.raises(JsonlIntegrityError) as exc_fut:
        read_extracted_jsonl_strict(p_future)
    assert exc_fut.value.reason == "unsupported_schema_version"


def test_g1_12_g1_21_revision_required_aliases_duplicates_21_cap_and_legacy_30(tmp_path: Path):
    store = DraftStore(tmp_path, _scope())
    base = _compile_base_draft(store)

    # 1. Checked `required: True` with auto alias converts to matching `required_aliases` + lock feature!
    rev1 = store.revise_automation_draft(
        base["draft_id"],
        _rev_req(
            base["edit_version"],
            "insert_extract_fields",
            {
                "fields": [
                    {"label": "状态", "source_label": "订单", "selector": ".ord-st", "required": True},
                    {"label": "状态", "source_label": "付款", "selector": ".pay-st", "required": False},
                ],
            },
        ),
    )
    ext_step = rev1["definition"]["steps"][-1]
    auto_a1 = ext_step["fields"][0]["alias"]
    assert ext_step["required_aliases"] == [auto_a1]
    assert "extract_required_aliases" in rev1["definition"]["require"]["checks"]
    doc_r1, _, _ = store.load_automation_document(rev1["draft_id"])
    assert any(item["kind"] == "feature" and item["key"] == "extract_required_aliases" for item in doc_r1["revision"]["lock"])

    # 2. Empty `required_aliases: []` is allowed (optional partial display)
    rev2 = store.revise_automation_draft(
        rev1["draft_id"],
        _rev_req(
            rev1["edit_version"],
            "insert_extract_fields",
            {"fields": [{"label": "备注", "alias": "memo_opt", "selector": ".memo"}], "required_aliases": []},
        ),
    )
    assert "required_aliases" not in rev2["definition"]["steps"][-1]

    # 3. Rejects: explicit null required_aliases, unknown alias, contradicting item flag, duplicate normalized alias, cross-step duplicate alias, >20 fields
    bad_payloads = [
        ("invalid_required_aliases", {"fields": [{"label": "X", "alias": "x1", "selector": ".x"}], "required_aliases": None}),
        ("unknown_required_alias", {"fields": [{"label": "X", "alias": "x1", "selector": ".x"}], "required_aliases": ["nonexistent"]}),
        ("conflicting_required_aliases", {"fields": [{"label": "X", "alias": "x1", "selector": ".x", "required": False}], "required_aliases": ["x1"]}),
        ("duplicate_extract_alias", {"fields": [{"label": "A", "alias": "Order_No", "selector": ".a"}, {"label": "B", "alias": "order_no", "selector": ".b"}]}),
        ("cross_step_duplicate_extract_alias", {"fields": [{"label": "新备注", "alias": "memo_opt", "selector": ".m2"}]}),
        ("too_many_extract_fields", {"fields": [{"label": f"F{i}", "alias": f"f_{i}", "selector": f".f{i}"} for i in range(1, 22)]}),
    ]
    for expected_reason, bad_pl in bad_payloads:
        with pytest.raises(FlowError) as exc_bad:
            store.revise_automation_draft(rev2["draft_id"], _rev_req(rev2["edit_version"], "insert_extract_fields", bad_pl))
        assert exc_bad.value.reason == expected_reason

    # 4. Existing valid legacy definition with 21 fields STILL validates (<= 30 cap)!
    doc_leg = copy.deepcopy(doc_r1)
    leg_fields = []
    for i in range(1, 22):
        tid = f"t_leg_{i}"
        doc_leg["catalog"]["targets"][tid] = {"label": f"L{i}", "cardinality": "one", "frame_chain": [], "strategies": [{"by": "id", "value": f"id_{i}"}]}
        leg_fields.append({"alias": f"leg_{i}", "target_ref": tid, "extract": "text"})
    doc_leg["revision"]["definition"]["steps"] = [{"id": "ext_legacy_21", "op": "data.extract_fields", "fields": leg_fields}]
    _seal_automation_revision(doc_leg, namespace=store.namespace, task_id=doc_leg["revision"]["flow_ref"]["task_id"], next_revision=10)
    validate_automation_document(doc_leg, store.namespace)


@pytest.mark.parametrize(
    "bad_response,expected_code",
    [
        ({"ok": True, "observed": {"extracted": {"a": "1", "extra": "9"}, "missing": []}}, "EXTRACT_PROTOCOL_INVALID"),
        ({"ok": True, "observed": {"extracted": {}, "missing": []}}, "EXTRACT_PROTOCOL_INVALID"),
        ({"ok": True, "observed": {"extracted": {}, "missing": ["a", "a"]}}, "EXTRACT_PROTOCOL_INVALID"),
        ({"ok": True, "observed": {"extracted": {"a": "1"}, "missing": ["a"]}}, "EXTRACT_PROTOCOL_INVALID"),
        ({"ok": True, "observed": {"extracted": {"a": None}, "missing": []}}, "EXTRACT_PROTOCOL_INVALID"),
        ({"ok": True, "observed": {"extracted": {"a": {"nested": 1}}, "missing": []}}, "EXTRACT_PROTOCOL_INVALID"),
        ({"ok": True, "observed": {"extracted": {"a": "1"}, "missing": [], "missingReasons": {"a": "missing"}}}, "EXTRACT_PROTOCOL_INVALID"),
        ({"ok": True, "observed": {"extracted": {"a": "1"}, "missing": [], "actionCorrelationId": "wrong-corr"}}, "STALE_ACTION_RECEIPT"),
    ],
)
def test_g1_13_malformed_extract_receipts_never_publish_write_or_heal(
    tmp_path: Path, bad_response: dict[str, Any], expected_code: str,
):
    body = {
        "schema_version": 2,
        "app_ref": "local_app",
        "purpose": "automation",
        "recording_contract": 2,
        "scope": {"filters": "explicit_only", "time_zone": "Asia/Shanghai"},
        "inputs": {},
        "policy": {"risk_tier": "readonly", "max_pages": 1, "max_rows": 10, "max_heals_per_run": 3, "enable_execution_mask": False},
        "steps": [
            {"id": "ext_1", "op": "data.extract_fields", "fields": [{"alias": "a", "target_ref": "t_a", "extract": "text"}], "required_aliases": ["a"]},
        ],
        "require": {"outputs": ["ext_1"], "checks": ["origin_lock", "extract_required_aliases"]},
    }
    doc = {
        "revision": {"flow_ref": {"namespace": NAMESPACE, "task_id": "task_g113", "revision": 1, "definition_digest": ""}, "definition": body, "lock": []},
        "catalog": {
            "app_id": "app_orders",
            "entry_page": {"path_prefix": "/"},
            "input_meta": {},
            "step_labels": {"ext_1": "抽取"},
            "columns": {},
            "targets": {"t_a": {"label": "A", "cardinality": "one", "frame_chain": [], "strategies": [{"by": "id", "value": "a"}]}},
            "review_items": [],
        },
        "name": "异常回执测试",
    }
    _seal_automation_revision(doc, namespace=NAMESPACE, task_id="task_g113", next_revision=1)
    drv = _ScriptedExtractDriver([bad_response])
    run_store = RunStateStore(tmp_path / "runs")
    runner = UnifiedAutomationRunner(driver=drv, run_store=run_store)

    res = runner.execute(
        document=doc, namespace=NAMESPACE, tab_id="tab_1", expected_origin=ORIGIN, execution_mode="execute",
    )
    assert res["status"] != "completed"
    assert res["stop_reason"] == expected_code
    assert drv.heal_calls == []  # Protocol anomaly NEVER triggers heal card!
    ext_path = run_store._resolve_run_dir(res["run_id"]) / "extracted.jsonl"
    assert not ext_path.exists()  # ZERO records written!


def test_g1_18_classified_field_readings_preserve_zero_vs_gaps():
    assert classify_field_reading("0", expect_numeric=True) == classify_field_reading(0, expect_numeric=True)
    r_zero = classify_field_reading("0", expect_numeric=True)
    assert r_zero.kind == "value" and r_zero.value == Decimal("0")

    r_false = classify_field_reading(False)
    assert r_false.kind == "value" and r_false.value is False

    r_empty = classify_field_reading("")
    assert r_empty.kind == "value" and r_empty.value == ""

    assert classify_field_reading(None, present=False).reason == "missing"
    assert classify_field_reading("abc", expect_numeric=True).reason == "not_a_number"
    assert classify_field_reading("***", expect_numeric=True).reason == "redacted"
    assert classify_field_reading("100", restricted=True).reason == "restricted"
    assert classify_field_reading("100", truncated=True).reason == "truncated"


def test_g1_19_single_step_rejects_current_row_field_scope_before_lease(tmp_path: Path):
    body = {
        "schema_version": 2,
        "app_ref": "local_app",
        "purpose": "automation",
        "recording_contract": 2,
        "scope": {"filters": "explicit_only", "time_zone": "Asia/Shanghai"},
        "inputs": {},
        "policy": {"risk_tier": "readonly", "max_pages": 1, "max_rows": 10, "enable_execution_mask": False},
        "steps": [
            {"id": "ext_row_only", "op": "data.extract_fields", "fields": [{"alias": "st", "target_ref": "t_st", "extract": "text"}]},
        ],
        "require": {"outputs": ["ext_row_only"], "checks": ["origin_lock"]},
    }
    doc = {
        "revision": {"flow_ref": {"namespace": NAMESPACE, "task_id": "task_g119", "revision": 1, "definition_digest": ""}, "definition": body, "lock": []},
        "catalog": {
            "app_id": "app_orders",
            "entry_page": {"path_prefix": "/"},
            "input_meta": {},
            "step_labels": {"ext_row_only": "行内抽取"},
            "columns": {},
            "targets": {
                "t_st": {"label": "行状态", "cardinality": "one", "frame_chain": [], "within_ref": "$current_row", "strategies": [{"by": "css_safe", "selector": ".st"}]},
            },
            "review_items": [],
        },
        "name": "单步缺行上下文阻断",
    }
    _seal_automation_revision(doc, namespace=NAMESPACE, task_id="task_g119", next_revision=1)
    drv = _ScriptedExtractDriver([])
    runner = UnifiedAutomationRunner(driver=drv, run_store=RunStateStore(tmp_path / "runs"))

    with pytest.raises(WorkbenchError) as exc_info:
        runner.execute_single_step(
            document=doc, namespace=NAMESPACE, tab_id="tab_1", step_id="ext_row_only", expected_origin=ORIGIN,
        )
    assert exc_info.value.code == "WORKBENCH_SINGLE_STEP_UNSUPPORTED"
    assert drv.calls == []


def test_g1_19_single_missing_required_field_heal_inherits_row_scope(tmp_path: Path):
    """When one required row-scoped extract field drifts, observe_candidates MUST receive withinRow (never page root)."""
    body = {
        "schema_version": 2,
        "app_ref": "local_app",
        "purpose": "automation",
        "recording_contract": 2,
        "scope": {"filters": "explicit_only", "time_zone": "Asia/Shanghai"},
        "inputs": {},
        "policy": {"risk_tier": "readonly", "max_pages": 1, "max_rows": 10, "max_heals_per_run": 2, "enable_execution_mask": False},
        "steps": [
            {
                "id": "loop_r",
                "op": "table.for_each_row",
                "table_ref": "t_tbl",
                "row_ref": "t_row",
                "column_refs": ["c_no"],
                "key_column_refs": ["c_no"],
                "pagination": {"mode": "current_page"},
                "on_row_error": "abort",
                "max_pages": 1,
                "max_rows": 10,
                "body": [
                    {
                        "id": "ext_r",
                        "op": "data.extract_fields",
                        "fields": [{"alias": "st", "target_ref": "t_st", "extract": "text"}],
                        "required_aliases": ["st"],
                    },
                ],
            },
        ],
        "require": {"outputs": ["loop_r"], "checks": ["origin_lock", "extract_required_aliases"]},
    }
    doc = {
        "revision": {"flow_ref": {"namespace": NAMESPACE, "task_id": "task_g119_heal", "revision": 1, "definition_digest": ""}, "definition": body, "lock": []},
        "catalog": {
            "app_id": "app_orders",
            "entry_page": {"path_prefix": "/"},
            "input_meta": {},
            "step_labels": {"loop_r": "行循环", "ext_r": "行抽取"},
            "columns": {"c_no": {"header": "单号"}},
            "targets": {
                "t_tbl": {"label": "表", "cardinality": "one", "frame_chain": [], "strategies": [{"by": "id", "value": "tbl"}]},
                "t_row": {"label": "行", "cardinality": "many", "frame_chain": [], "strategies": [{"by": "css_safe", "selector": "tr"}]},
                "t_st": {"label": "状态", "cardinality": "one", "frame_chain": [], "within_ref": "$current_row", "strategies": [{"by": "css_safe", "selector": ".st"}]},
            },
            "review_items": [],
        },
        "name": "行内抽取自愈限域",
    }
    _seal_automation_revision(doc, namespace=NAMESPACE, task_id="task_g119_heal", next_revision=1)
    drv = _ScriptedExtractDriver(
        responses=[
            {"_echo_corr": True, "ok": True, "status": "applied", "observed": {"extracted": {}, "missing": ["st"], "missingReasons": {"st": "missing"}}},
        ],
        table_rows=[
            {"rawKey": "ORD-1", "domIndex": 0, "tableInstance": "tbl_1", "recordVersion": "v1", "cells": {"c_no": "ORD-1"}},
        ],
    )
    runner = UnifiedAutomationRunner(driver=drv, run_store=RunStateStore(tmp_path / "runs"))
    res = runner.execute(
        document=doc, namespace=NAMESPACE, tab_id="tab_1", expected_origin=ORIGIN, execution_mode="execute",
    )
    assert res["status"] == "waiting_heal"
    assert len(drv.heal_calls) == 1
    assert drv.heal_calls[0]["failedTargetRef"] == "t_st"
    assert "withinRow" in drv.heal_calls[0]
    assert drv.heal_calls[0]["withinRow"]["expectedKeyParts"] == ["ORD-1"]
