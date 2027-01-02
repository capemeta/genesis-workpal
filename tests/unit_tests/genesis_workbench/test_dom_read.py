"""DOM observation contracts must not authorize verified scope."""

from copy import deepcopy

import pytest

from jiuwenswarm.genesis_workbench.task_planning import BrowserRead
from jiuwenswarm.genesis_workbench.workbench_toolset import _dom_limit_notice

LAYOUT = {
    "region": {"by": "id", "value": "orders"},
    "samples": [{"by": "id", "value": "first"}, {"by": "id", "value": "last"}],
    "fields": [
        {"by": "class", "value": "code", "name": "code", "cardinality": "one"},
        {"by": "class", "value": "note", "name": "note", "cardinality": "optional"},
        {"by": "class", "value": "tags", "name": "tags", "cardinality": "many"},
    ],
}
PLAN = {"kind": "dom", "tab_id": "tab_" + "a" * 32, "all_pages": True, "record_layout": LAYOUT,
        "record_key": "code", "required_headers": ["code", "note", "tags"]}


def test_bind_dom_read():
    source = BrowserRead.model_validate(PLAN)
    assert source.dom_plan().model_dump(exclude_none=True)["record_layout"] == LAYOUT
    for patch in ({"kind": "api", "req_id": "x", "required_headers": []}, {"record_key": "note"},
                  {"table_index": 1}, {"record_key": None}, {"record_key": ["code", "code"]},
                  {"record_layout": {**LAYOUT, "row": {"by": "tag", "value": "div"}}},
                  {"record_layout": {**LAYOUT, "samples": LAYOUT["samples"][:1] * 2}},
                  {"required_headers": ["unknown"]}):
        with pytest.raises(ValueError):
            BrowserRead.model_validate({**PLAN, **patch})


def test_check_receipt():
    plan = BrowserRead.model_validate(PLAN).dom_plan()
    receipt = {"mode": "detail", "records": [{"code": "A", "note": None, "tags": []}], "pages_fetched": 1,
               "columns": ["code", "note", "tags"], "record_evidence": {"matched": 1, "excluded": 2, "examined": 3},
               "coverage": {"status": "unknown", "captured_rows": 1, "captured_pages": 1, "distinct_keys": 1,
                            "duplicate_keys": 0, "missing_keys": 0, "reason": "FULL_SCOPE_UNVERIFIED"}}
    plan.check_receipt(receipt, "detail", None)
    for k, v in (("record_evidence", {}), ("coverage", {"status": "complete"}), ("columns", ["code"]),
                 ("records", [{"code": "A", "note": None, "tags": "B"}]), ("records", [])):
        with pytest.raises(ValueError):
            plan.check_receipt({**receipt, k: v}, "detail", None)
    duplicate = deepcopy(receipt)
    duplicate["records"] *= 2
    duplicate["record_evidence"].update(matched=2, examined=4)
    duplicate["coverage"].update(captured_rows=2, distinct_keys=2)
    with pytest.raises(ValueError):
        plan.check_receipt(duplicate, "detail", None)


def test_host_rechecks_predicted_and_actual_limits():
    args = {"mode": "detail", "max_pages": 200, "max_records": 10000}
    for key, n in (("expected_pages", 200), ("expected_rows", 10000)):
        response = {"coverage": {"status": "complete", key: n}}
        assert _dom_limit_notice(response, args)["reason"] == "DOM_LIMIT_PREDICTED"
    assert _dom_limit_notice({"error": "COLLECTION_TIMEOUT"}, args)["reason"] == "COLLECTION_TIMEOUT"
    assert _dom_limit_notice({"records": ["量" * 1048576]}, args)["reason"] == "API_CAPTURE_LIMIT"


async def test_dom_tool_validates_before_publishing_and_shows_bounded_preview(tmp_path):
    import json

    from jiuwenswarm.genesis_workbench.datasets import list_datasets
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools

    origin = "https://orders.example.test"
    events = []
    rows = [{"code": str(i), "note": None, "tags": []} for i in range(5)]
    data = {"source_url": origin + "/list", "columns": ["code", "note", "tags"], "records": rows,
            "record_evidence": {"examined": 6, "matched": 5, "excluded": 1}}

    async def browser(name, args):
        assert name == "workbench_read_visible_table" and args["record_layout"] == LAYOUT
        return "error" not in data, json.dumps(data)

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="orders", app_name="Orders", exec_mode="guided_auto",
        allowed_origins=[origin], browser_snapshot_available=True, read_registered_browser=browser,
        read_targets={"orders": [origin]}, emit=lambda event, detail: events.append((event, detail)),
    )
    tool = next(x for x in build_workbench_host_tools(collector) if x.card.name == "workbench_capture_visible_table")
    args = {"dataset_name": "Orders", "record_layout": LAYOUT, "record_key": "code"}
    result = json.loads(await tool.invoke(args))
    assert result["sample_records"] == [rows[0], rows[2], rows[4]]
    assert result["record_evidence"] == data["record_evidence"]
    data["record_evidence"]["matched"] = 4
    rejected = json.loads(await tool.invoke(args))
    assert not rejected["ok"] and rejected["code"] == "CAPTURE_METADATA_CONFLICT"
    data.clear()
    data.update(error="TABLE_ROWS_UNSUPPORTED", position=3, text="irrelevant")
    assert not json.loads(await tool.invoke(args))["ok"]
    assert events[-1][1]["coverage"]["issue"] == {"page": 1, "position": 3}
    assert "irrelevant" not in str(events)
    assert len(list_datasets(tmp_path)) == 1 and collector.full_scope_unverified


def test_plain_dom_observations_bind_keys_headers_and_frame():
    plain = {k: v for k, v in PLAN.items() if k != "record_layout"}
    plan = BrowserRead.model_validate({
        **plain, "all_pages": False, "frame_id": "frame_1", "required_headers": ["code"],
    }).dom_plan()
    assert plan.browser_args()["record_key"] == "code"
    receipt = {"frame_id": "frame_1", "records": [{"code": "A"}]}
    plan.check_receipt(receipt, "detail", None)
    for patch in ({"frame_id": "frame_2"}, {"records": []}, {"records": [{"x": "A"}]},
                  {"records": [{"code": ""}]}, {"records": receipt["records"] * 2}):
        with pytest.raises(ValueError):
            plan.check_receipt({**receipt, **patch}, "detail", None)


def test_counts_without_empty_state_evidence_cannot_report_zero_or_hide_duplicates():
    from jiuwenswarm.genesis_workbench.errors import WorkbenchError
    from jiuwenswarm.genesis_workbench.workbench_toolset import _count_observation

    limits = {"max_records": 10000, "max_pages": 200}
    for counts in ({"captured_rows": 0}, {"captured_rows": 5, "duplicate_keys": 1,
                                           "missing_keys": 0, "distinct_keys": 4}):
        reply = {"records": [], "pages_fetched": 1, "mode": "count", "coverage": {
            **counts, "status": "complete", "reason": "FULL_SCOPE_UNVERIFIED",
        }}
        with pytest.raises(WorkbenchError) as error:
            _count_observation(None, reply, "count", "orders", limits)
        assert error.value.code == "CAPTURE_METADATA_CONFLICT"


def test_resume_byte_limit_includes_prior_rows_only_when_merged():
    from jiuwenswarm.genesis_workbench.workbench_toolset import _dom_limit_notice

    args = {"mode": "detail", "max_pages": 4, "max_records": 8}
    prior = [{"id": "1", "text": "a" * (2 * 1024 * 1024)}]
    receipt = {"records": [{"id": "2", "text": "b" * (1024 * 1024)}], "pages_fetched": 2}
    assert _dom_limit_notice(receipt, args) is None
    receipt["records"] = [*prior, *receipt["records"]]
    assert _dom_limit_notice(receipt, args)["reason"] == "API_CAPTURE_LIMIT"


def test_structural_and_pagination_failures_preserve_the_reason_without_offering_resume():
    from jiuwenswarm.genesis_workbench.dom_resume import RESUMABLE_COLLECTION_REASONS
    from jiuwenswarm.genesis_workbench.runtime_bridge import _SURFACED_COLLECTION_REASON_KEYS

    reasons = {
        "TABLE_HEADERS_UNSUPPORTED", "TABLE_ROWS_UNSUPPORTED", "COLLECTION_TOTAL_CONFLICT",
        "COLLECTION_SNAPSHOT_CHANGED", "COLLECTION_PAGE_EVIDENCE_LOST",
    }
    assert reasons <= _SURFACED_COLLECTION_REASON_KEYS
    assert reasons.isdisjoint(RESUMABLE_COLLECTION_REASONS)


def test_collection_scope_mismatch_is_surfaced_and_safe_pager_env_is_guided_auto_only(monkeypatch):
    from dataclasses import dataclass

    from jiuwenswarm.agents.harness.common.electron_sideview import apply_session_sideview_target
    from jiuwenswarm.genesis_automation.mcp_executor import resolve_workbench_browser_launch
    from jiuwenswarm.genesis_workbench.runtime_bridge import _SURFACED_COLLECTION_REASON_KEYS

    assert "COLLECTION_SCOPE_MISMATCH" in _SURFACED_COLLECTION_REASON_KEYS

    monkeypatch.setenv("PLAYWRIGHT_MCP_TARGET_RESOLVER", "http://127.0.0.1:43210")
    monkeypatch.setenv("PLAYWRIGHT_MCP_CDP_ENDPOINT", "http://127.0.0.1:9222")
    monkeypatch.setenv("JIUWENSWARM_ELECTRON", "1")
    monkeypatch.setenv("PLAYWRIGHT_MCP_COMMAND", "node")
    monkeypatch.setenv("PLAYWRIGHT_MCP_ARGS", "[]")
    monkeypatch.setenv("PLAYWRIGHT_MCP_ENV_JSON", "{}")

    class _DummyMcpCfg:
        def __init__(self, params):
            self.params = params

        def model_copy(self, *, update):
            return _DummyMcpCfg(update["params"])

    @dataclass
    class _DummySettings:
        mcp_cfg: _DummyMcpCfg

    guided_settings = apply_session_sideview_target(
        _DummySettings(mcp_cfg=_DummyMcpCfg({"env": {}})),
        session_id="wb_sess_1",
        action_policy="guided_auto",
    )
    assert guided_settings.mcp_cfg.params["env"]["WORKBENCH_ACTION_POLICY"] == "guided_auto"
    assert guided_settings.mcp_cfg.params["env"]["WORKBENCH_SAFE_INTERACTIVE_PAGER"] == "1"

    readonly_settings = apply_session_sideview_target(
        _DummySettings(mcp_cfg=_DummyMcpCfg({"env": {"WORKBENCH_SAFE_INTERACTIVE_PAGER": "1"}})),
        session_id="wb_sess_1",
        action_policy="read_only",
    )
    assert readonly_settings.mcp_cfg.params["env"]["WORKBENCH_ACTION_POLICY"] == "read_only"
    assert "WORKBENCH_SAFE_INTERACTIVE_PAGER" not in readonly_settings.mcp_cfg.params["env"]

    guided_launch = resolve_workbench_browser_launch(app_id="app1", exec_mode="guided_auto")
    assert guided_launch is not None
    assert guided_launch[1]["WORKBENCH_ACTION_POLICY"] == "guided_auto"
    assert guided_launch[1]["WORKBENCH_SAFE_INTERACTIVE_PAGER"] == "1"

    readonly_launch = resolve_workbench_browser_launch(app_id="app1", exec_mode="read_only")
    assert readonly_launch is not None
    assert readonly_launch[1]["WORKBENCH_ACTION_POLICY"] == "read_only"
    assert "WORKBENCH_SAFE_INTERACTIVE_PAGER" not in readonly_launch[1]


def test_prompt_authorizes_notice_dialog_dismiss_strict_matching():
    from jiuwenswarm.genesis_workbench.dom_read import prompt_authorizes_notice_dialog_dismiss

    for positive in (
        "打开待审核列表，如果遇到弹窗，直接点确定，然后统计各区县数量",
        "出现提示框直接点关闭",
        "弹窗自动点我知道了",
        "统计全部数据，auto dismiss any popup dialog if shown",
    ):
        assert prompt_authorizes_notice_dialog_dismiss(positive) is True, positive

    for negative in (
        "",
        "打开云视频预约待审核菜单，统计每个区县的数量并做成图表",
        "如果遇到弹窗不要自动点确定，先停下来问我",
        "遇到弹窗别点，让我人工处理",
        "do not auto dismiss any popup dialog",
    ):
        assert prompt_authorizes_notice_dialog_dismiss(negative) is False, negative


async def _resume_on_new_turn(collector, dataset_id, browser):
    from jiuwenswarm.genesis_workbench.collection_state import CollectionState
    from jiuwenswarm.genesis_workbench.workbench_toolset import resume_paginated_capture

    collector.collections.seal()
    collector.collections = CollectionState()
    collector.paused_pager = None
    collector.read_target_tabs = {collector.context_tab_id: collector.app_id}
    collector.runtime_permissions = frozenset({"inspect_page", "fetch_paginated"})
    collector.read_observation = lambda tab, name, args: browser(name, args)
    collector.resume_dom_dataset_id = dataset_id
    return await resume_paginated_capture(collector)


async def test_l2_dialog_flag_and_l3_resume_merge_and_recovery_payload(tmp_path):
    import json

    from jiuwenswarm.genesis_workbench.datasets import load_dataset
    from jiuwenswarm.genesis_workbench.runtime_bridge import _build_collection_resume_recovery
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools

    origin = "https://poc.example.test"
    seen_calls: list[dict] = []
    phase = {"step": 1}

    async def browser(name, args):
        seen_calls.append({"name": name, "args": dict(args)})
        if phase["step"] == 1:
            return True, json.dumps({
                "ok": True,
                "mode": "detail",
                "source_url": origin + "/list",
                "frame_id": "main",
                "pages_fetched": 1,
                "columns": ["单号", "区县"],
                "records": [{"单号": "A-1", "区县": "章贡区"}, {"单号": "A-2", "区县": "上犹县"}],
                "resume_checkpoint": {
                    "captured_pages": 1,
                    "captured_rows": 2,
                    "expected_rows": 4,
                    "canonical_url": origin + "/list",
                    "scope_digest": "c" * 64,
                    "last_page_fingerprint": "a" * 64,
                    "seen_fingerprints": ["a" * 64],
                },
                "coverage": {
                    "status": "partial",
                    "reason": "WORKBENCH_TARGET_UNVERIFIED",
                    "channel": "ui_pagination",
                    "captured_pages": 1,
                    "captured_rows": 2,
                    "expected_rows": 4,
                },
            })
        return True, json.dumps({
            "ok": True,
            "mode": "detail",
            "source_url": origin + "/list",
            "resume_mode": "same_page", "resume_scope_digest": "c" * 64,
            "frame_id": "main",
            "pages_fetched": 2,
            "resumed_from_pages": 1,
            "columns": ["单号", "区县"],
            "records": [{"单号": "A-3", "区县": "章贡区"}, {"单号": "A-4", "区县": "龙南市"}],
            "coverage": {
                "status": "unknown", "reason": "FULL_SCOPE_UNVERIFIED", "traversal": "exhausted",
                "channel": "ui_pagination",
                "captured_pages": 2,
                "captured_rows": 4,
                "expected_rows": 4,
            },
        })

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path,
        app_id="cloudvideo",
        app_name="视频办",
        exec_mode="guided_auto",
        allowed_origins=[origin],
        browser_snapshot_available=True,
        read_registered_browser=browser,
        read_targets={"cloudvideo": [origin]},
        context_tab_id="tab_" + "b" * 32,
        allow_notice_dialog_dismiss=True,
    )
    tool = next(x for x in build_workbench_host_tools(collector) if x.card.name == "workbench_capture_visible_table")

    # Step 1: Partial pause persists resume_checkpoint and builds resume_collection recovery payload
    r1 = json.loads(await tool.invoke({
        "dataset_name": "DOM",
        "required_headers": ["单号", "区县"],
        "record_key": "单号",
        "collect_all_pages": True,
    }))
    assert r1["ok"] is True
    assert seen_calls[0]["args"].get("allow_notice_dialog_dismiss") is True
    partial_ds_id = r1["dataset_id"]
    p_meta, p_rows = load_dataset(tmp_path, partial_ds_id)
    assert p_meta["resume_checkpoint"]["captured_pages"] == 1
    assert len(p_rows) == 2

    recovery = _build_collection_resume_recovery(
        collector,
        reason="WORKBENCH_TARGET_UNVERIFIED",
        original_prompt="统计各区县数量",
        context_tab_id=collector.context_tab_id,
    )
    assert recovery is not None
    assert recovery["action"] == "resume_collection"
    assert recovery["resume_dataset_id"] == partial_ds_id
    assert recovery["captured_pages"] == 1
    assert recovery["captured_rows"] == 2
    assert recovery["expected_rows"] == 4
    assert _build_collection_resume_recovery(
        collector,
        reason="COLLECTION_DUPLICATE_KEY",
        original_prompt="统计各区县数量",
        context_tab_id=collector.context_tab_id,
    ) is None

    # Step 2: Resume merges prev_rows + tail rows cleanly and passes host key/receipt checks
    phase["step"] = 2
    r2 = await _resume_on_new_turn(collector, partial_ds_id, browser)
    assert "allow_notice_dialog_dismiss" not in seen_calls[1]["args"]
    assert r2["ok"] is True
    assert "resume_state" in seen_calls[1]["args"]
    assert seen_calls[1]["args"]["resume_state"]["captured_pages"] == 1
    assert len(seen_calls[1]["args"]["resume_state"]["seen_keys"]) == 2
    merged_meta, merged_rows = load_dataset(tmp_path, r2["dataset_id"])
    assert merged_meta["total_records"] == 4
    assert merged_meta["pages_fetched"] == 2
    assert [row["单号"] for row in merged_rows] == ["A-1", "A-2", "A-3", "A-4"]
    assert merged_meta["coverage"]["status"] != "partial"
    assert merged_meta["coverage"]["captured_rows"] == 4
    assert merged_meta["coverage"]["captured_pages"] == 2


async def test_l3_resume_rejects_cross_path_or_mismatched_resume_and_preserves_access_flag(tmp_path):
    import json

    from jiuwenswarm.genesis_workbench.errors import WorkbenchError
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools

    origin = "https://poc.example.test"
    scenario = {"mode": "partial"}

    async def browser(name, args):
        if scenario["mode"] == "partial":
            return True, json.dumps({
                "ok": True,
                "mode": "detail",
                "source_url": origin + "/list-a",
                "frame_id": "main",
                "pages_fetched": 1,
                "columns": ["单号", "区县"],
                "records": [{"单号": "A-1", "区县": "章贡区"}],
                "resume_checkpoint": {
                    "captured_pages": 1,
                    "captured_rows": 1,
                    "expected_rows": 2,
                    "canonical_url": origin + "/list-a",
                    "scope_digest": "c" * 64,
                    "last_page_fingerprint": "b" * 64,
                },
                "coverage": {
                    "status": "partial",
                    "reason": "WORKBENCH_TARGET_UNVERIFIED",
                    "channel": "ui_pagination",
                    "captured_pages": 1,
                    "captured_rows": 1,
                    "expected_rows": 2,
                },
            })
        if scenario["mode"] == "cross_path":
            return True, json.dumps({
                "ok": True,
                "mode": "detail",
                "source_url": origin + "/list-other?page=2",
                "frame_id": "main",
                "pages_fetched": 2,
                "resumed_from_pages": 1,
                "resume_mode": "next_page", "resume_scope_digest": "c" * 64,
                "columns": ["单号", "区县"],
                "records": [{"单号": "A-2", "区县": "上犹县"}],
                "coverage": {
                    "status": "unknown",
                    "channel": "ui_pagination",
                    "captured_pages": 2,
                    "captured_rows": 2,
                },
            })
        if scenario["mode"] == "bad_resumed_count":
            return True, json.dumps({
                "ok": True,
                "mode": "detail",
                "source_url": origin + "/list-a?page=2",
                "frame_id": "main",
                "pages_fetched": 3,
                "resumed_from_pages": 2,
                "resume_mode": "same_page", "resume_scope_digest": "c" * 64,
                "columns": ["单号", "区县"],
                "records": [{"单号": "A-2", "区县": "上犹县"}],
                "coverage": {
                    "status": "unknown",
                    "channel": "ui_pagination",
                    "captured_pages": 3,
                    "captured_rows": 2,
                },
            })
        return True, json.dumps({
            "ok": True,
            "mode": "detail",
            "source_url": origin + "/list-a",
            "frame_id": "main",
            "pages_fetched": 1,
            "columns": ["单号", "区县"],
            "records": [{"单号": "A-1", "区县": "章贡区"}, {"单号": "A-2", "区县": "上犹县"}],
            "coverage": {
                "status": "unknown",
                "channel": "ui_pagination",
                "captured_pages": 1,
                "captured_rows": 2,
            },
        })

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path,
        app_id="cloudvideo",
        app_name="视频办",
        exec_mode="guided_auto",
        allowed_origins=[origin],
        browser_snapshot_available=True,
        read_registered_browser=browser,
        read_targets={"cloudvideo": [origin]},
        context_tab_id="tab_" + "d" * 32,
    )
    tool = next(x for x in build_workbench_host_tools(collector) if x.card.name == "workbench_capture_visible_table")

    r_part = json.loads(await tool.invoke({
        "dataset_name": "DOM",
        "required_headers": ["单号", "区县"],
        "record_key": "单号",
        "collect_all_pages": True,
    }))
    partial_id = r_part["dataset_id"]

    # 1. Cross-path same-origin resume rejected as COLLECTION_SCOPE_MISMATCH
    scenario["mode"] = "cross_path"
    r_cross = await _resume_on_new_turn(collector, partial_id, browser)
    assert r_cross["ok"] is False
    assert r_cross["code"] == "COLLECTION_SCOPE_MISMATCH"

    # 2. Unexpected resumed_from_pages count rejected as COLLECTION_SCOPE_MISMATCH
    scenario["mode"] = "bad_resumed_count"
    r_bad = await _resume_on_new_turn(collector, partial_id, browser)
    assert r_bad["ok"] is False
    assert r_bad["code"] == "COLLECTION_SCOPE_MISMATCH"

    # 3. A revoked checkpoint must not silently issue a fresh read on the current tab.
    async def deny_old_ds(ids):
        raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "denied")

    collector.authorize_dataset_sources = deny_old_ds
    scenario["mode"] = "fresh"
    r_fresh = await _resume_on_new_turn(collector, partial_id, browser)
    assert r_fresh["code"] == "COLLECTION_SCOPE_MISMATCH"
    assert collector.dataset_access_denied is False
