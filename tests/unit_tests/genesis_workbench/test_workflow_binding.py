"""P5.8: hostile values, clock changes and incomplete workplace runs."""

from copy import deepcopy
from datetime import datetime, timezone

import pytest

from jiuwenswarm.genesis_automation.runner import AutomationSkillRunner
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.flow_contract import FlowError, check_value
from jiuwenswarm.genesis_workbench.read_plan import ReadPlan
from jiuwenswarm.genesis_workbench.read_workflow import freeze, link
from jiuwenswarm.genesis_workbench.task_drafts import prepare_trial
from jiuwenswarm.genesis_workbench.task_planning import digest

TAB = "tab_" + "a" * 32
ORIGIN = "https://orders.example.test"


def monthly():
    return ReadPlan.model_validate({
        "name": "Orders", "time_zone": "Asia/Shanghai",
        "sources": [{"kind": "api", "app_id": "orders", "grain": "record", "key_path": "id",
                     "items_path": "items", "dependency": digest(ORIGIN + "/list")}],
        "goals": [{"kind": "metric", "metric": {"metric": "count", "date_column": "day", "time_bucket": "day"}}],
        "parameters": [{"target": "s1.q", "type": "string", "mode": "ask", "choices": ["足球", "篮球"]},
                       *[{"target": "g1." + key, "type": "date", "mode": "relative_date", "period": "previous_month"}
                         for key in ("from_date", "until_date")]],
        "checks": ["source_identity", "scope", "snapshot", "unique_keys", "complete", "no_external_delivery", "g1.metric"],
        "context": [], "exclusions": [],
    })


def test_calendar_roundtrip_and_no_residual_values(monkeypatch):
    from jiuwenswarm.genesis_workbench import read_plan

    plan = monthly()
    doc = freeze(plan, "b"*64, "task_" + "a"*48, 1)
    reloaded = link(doc, "b"*64)
    assert reloaded == plan
    assert doc["revision"]["definition"]["inputs"]["arg_1"]["enum"] == ["足球", "篮球"]
    monkeypatch.setattr(read_plan, "_now", lambda: datetime(2024, 2, 29, 16, 1, tzinfo=timezone.utc))
    for word in ["足球", "篮球"]:
        query = {"tab_id": TAB, "reqId": "read", "urlPath": "/list", "trial_query": "q=" + word,
                 "method": "GET", "itemsPath": "items"}
        args = ({TAB: "orders"}, {"orders": [ORIGIN]}, [query], {}, TAB)
        intent, contract = prepare_trial(reloaded, {"s1.q": word}, *args)
        assert intent.sources[0].scope_filters == {"q": word}
        assert (contract.metrics[0].from_date, contract.metrics[0].until_date) == ("2024-02-01", "2024-03-01")
        for invalid in [{}, {"s1.q": "baseball"}, {"s1.q": False}, {"s1.q": word, "exclude_returns": True}]:
            with pytest.raises((ValueError, WorkbenchError)):
                prepare_trial(reloaded, invalid, *args)
    assert monthly() == plan
    partial = plan.model_dump()
    partial["parameters"].pop()
    with pytest.raises(ValueError):
        ReadPlan.model_validate(partial)


def test_ambiguous_values_and_template_reentry():
    for spec, bad in [({"type": "string"}, "   "), ({"type": "integer", "enum": [True]}, 1),
                      ({"type": "boolean", "enum": [0]}, False), ({"type": "integer"}, 2**53),
                      ({"type": "date_range"}, {"start": "2025-02-29", "end_exclusive": "2025-03-01"}),
                      ({"type": "decimal", "scale": 2}, "9.900")]:
        with pytest.raises(FlowError):
            check_value(spec, bad, "input")
    params = {"q": "{{other}}", "other": "足球"}
    for step in ({"value": "{{q}}"}, {"value": "足球", "param_name": "q"}):
        assert AutomationSkillRunner._bind_step_params(step, params)["value"] == "{{other}}"
    with pytest.raises(WorkbenchError):
        AutomationSkillRunner._bind_step_params({"value": "足球", "param_name": "q"}, {})
    with pytest.raises(WorkbenchError):
        AutomationSkillRunner._bind_locator_params({"text": "{{missing}}"}, params)


def test_workflow_prefix_requires_actual_step_evidence():
    from jiuwenswarm.genesis_workbench.runtime_execution import WorkbenchExecution

    steps = [{"step_id": "s1", "op": "navigate"}, {"step_id": "s2", "op": "capture_api"}]
    state = {"params": {"q": "篮球"}, "skill_slug": "orders", "current_step_index": 1,
             "trace": [{"step_id": "s1", "status": "done", "op": "navigate"}],
             "requirements": {"goals": [digest([i, s]) for i, s in enumerate(steps)],
                              "step_order": [[s["step_id"], s["op"]] for s in steps]}}
    WorkbenchExecution.validate_prefix(state, steps)
    for change in [{"current_step_index": 2}, {"current_step_index": -1}, {"current_step_index": True},
                   {"trace": []}, {"trace": [{"step_id": "s1", "op": "navigate", "status": "skipped"}]},
                   {"trace": [{"step_id": "s2", "op": "navigate", "status": "done"}]}]:
        with pytest.raises(WorkbenchError):
            WorkbenchExecution.validate_prefix({**deepcopy(state), **change}, steps)


def test_query_binding_is_unambiguous_before_any_step():
    from jiuwenswarm.genesis_workbench.runtime_execution import WorkbenchExecution

    spec = {"name": "q", "type": "string", "required": True}
    loaded = {"manifest": {"params_schema": [spec], "allowed_origins": [ORIGIN]}, "locators": {}}
    for suffix in ("?q=football&%71={{q}}", "?q={{q}}&q={{q}}", "/{{q}}", "?q={{other}}", "?q=football"):
        loaded["steps"] = [{"op": "navigate", "url": ORIGIN}, {"op": "navigate", "url": ORIGIN + suffix}]
        with pytest.raises(WorkbenchError):
            WorkbenchExecution._validate_inputs(loaded, {"q": "篮球"})


@pytest.mark.parametrize(("instant", "expected"), [
    ("2024-03-11T04:01:00+00:00", ("2024-03-10", "2024-03-11")),
    ("2024-11-04T05:01:00+00:00", ("2024-11-03", "2024-11-04")),
])
def test_previous_day_across_dst(monkeypatch, instant, expected):
    from jiuwenswarm.genesis_workbench import read_plan

    monkeypatch.setattr(read_plan, "_now", lambda: datetime.fromisoformat(instant))
    data = monthly().model_dump()
    data["time_zone"] = "America/New_York"
    for param in data["parameters"][1:]:
        param["period"] = "previous_day"
    plan = ReadPlan.model_validate(data)
    bound = plan.bind({"s1.q": "篮球"}, plan.calendar())
    assert (bound["g1.from_date"], bound["g1.until_date"]) == expected


def test_p59_same_candidate_survives_simple_and_expert_changes(tmp_path):
    from jiuwenswarm.genesis_workbench.task_drafts import DraftStore, RevisionRequest

    store = DraftStore(tmp_path, dict.fromkeys(["owner", "app_id", "agent_id", "mode", "policy_digest"], "x"))
    initial = store._persist(monthly(), "base")

    def revise(row, action, **changes):
        return store.revise(RevisionRequest.model_validate({
            "app_id": "app", "agent_id": "default", "mode": "read_only", "draft_id": row["draft_id"],
            "version": row["edit_version"], "action": action, **changes,
        }))

    first = revise(initial, "configure", settings={"timeout_ms": 8000})
    assert first["pending"]["steps"][0]["timeout_ms"] == 8000
    with pytest.raises(WorkbenchError):
        revise(initial, "freeze")
    second = revise(first, "configure", settings={"groups": {"g1": "department"}})
    assert second["pending"]["steps"][0]["timeout_ms"] == 8000
    assert second["pending_summary"]["goals"][0]["metric"]["group_column"] == "department"
    for bad in ({"groups": {"g3": "wrong"}}, {"timeout_ms": 60001}, {"groups": {"g1": "password"}},
                {"remove": "g1"}, {"steps": []}):
        with pytest.raises((ValueError, WorkbenchError)):
            revise(second, "configure", settings=bad)
    third = revise(second, "configure", settings={"append": "count"})
    assert len(third["pending_summary"]["goals"]) == 2
    with pytest.raises((ValueError, WorkbenchError)):
        revise(third, "configure", settings={"append": "count"})
    fourth = revise(third, "configure", settings={"append": "xlsx"})
    with pytest.raises((ValueError, WorkbenchError)):
        revise(fourth, "configure", settings={"remove": "g2"})
    frozen = revise(fourth, "freeze")
    assert revise(fourth, "freeze") == frozen
    with pytest.raises(WorkbenchError):
        revise(third, "freeze")
    assert frozen["flow_ref"]["revision"] == 2 and not frozen["pending"]
    assert frozen["definition"] == fourth["pending"]
    assert store.load(frozen["draft_id"]).parameters == monthly().parameters
    assert store.load(frozen["draft_id"]).timeout_ms == 8000


@pytest.mark.asyncio
async def test_p59_late_read_is_never_accepted_after_adapter_swallows_cancel():
    import asyncio

    from jiuwenswarm.genesis_workbench.task_execution import read_budget

    with pytest.raises(TimeoutError):
        async with read_budget(0.01):
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                pass
    async with read_budget(None):
        await asyncio.sleep(0)


def test_p59_enterprise_authoring_does_not_grant_personal_editing(monkeypatch):
    from types import SimpleNamespace

    from jiuwenswarm.genesis_workbench.assistants import distribution_routes
    from jiuwenswarm.genesis_workbench.runtime_execution import WorkbenchExecution

    flags = {"enterprise_dev", "flow"}
    policy = SimpleNamespace(allows=flags.__contains__)
    service = SimpleNamespace(get_effective_policy=lambda owner: policy)
    monkeypatch.setattr(distribution_routes, "get_platform_capability_policy", lambda: service)
    assert WorkbenchExecution.task_access("operator") == {"design": False, "favorite": False}
    flags.add("personal")
    assert WorkbenchExecution.task_access("operator") == {"design": True, "favorite": True}
    flags.remove("flow")
    assert WorkbenchExecution.task_access("operator") == {"design": False, "favorite": True}


def test_p510_bound_planner_never_gets_screen_or_computer_control():
    from jiuwenswarm.genesis_workbench.execution_contract import permitted_tools

    forbidden = {"workbench_visual_inspect", "browser_take_screenshot", "workbench_capture_screenshot_data",
                 "computer_use", "browser_evaluate"}
    for route in (None, "general", "navigation", "action", "data", "skill"):
        tools = permitted_tools({"capture_screenshot", "click", "inspect_page"}, guided=True, knowledge=True, route=route)
        assert not forbidden.intersection(tools)
