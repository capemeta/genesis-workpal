"""A-2 exercises the actual interpreter with a recording driver and local-only field contracts."""

from pathlib import Path

import pytest

from automation_interpreter_fixture import run_interpreter
from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench.automation_flow import compile_teaching_note
from jiuwenswarm.genesis_workbench.automation_runner import ElectronAutomationBridgeClient, UnifiedAutomationRunner
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.skills_recorder import RecordedControlHint, Teaching, TeachingStep


NAMESPACE = "e" * 64
ORIGIN = "https://orders.test"


class FieldDriver:
    def __init__(self, fault: str = "") -> None:
        self.fault = fault
        self.calls = []
        self.writes = []
        self.saved = []

    def set_mask(self, tab_id, payload):
        return {"ok": True}

    def exec_step(self, tab_id, payload):
        self.calls.append(payload.copy())
        if payload["op"] == "element_exists":
            return {"ok": True, "observed": {"exists": True}}
        field_id = payload.get("fieldId")
        if payload.get("preflight"):
            if self.fault == "missing" and field_id == "step_3":
                return {"ok": False, "status": "not_found"}
            return {"ok": True, "status": "field_ready"}
        if payload.get("dryRun"):
            return {"ok": True, "status": "dry_run_matched"}
        if field_id:
            if not payload.get("verifyOnly"):
                self.writes.append(field_id)
            if self.fault == "changed" and payload.get("verifyOnly"):
                return {"ok": False, "observed": {"verification": "contradicted", "dispatch": "not_dispatched"}}
            if self.fault == "legacy":
                return {"ok": True, "status": "applied"}
            if self.fault == "rollback":
                return {"ok": True, "observed": {"verification": "contradicted"}}
            dispatch = "not_dispatched" if payload.get("verifyOnly") else "dispatched"
            return {"ok": True, "observed": {"verification": "confirmed", "dispatch": dispatch}}
        if payload["op"] == "browser.click":
            if self.fault == "dialog":
                return {"ok": False, "status": "dialog_outcome_unknown"}
            if self.fault == "reset":
                return {"ok": False, "status": "field_dependency_changed"}
            if self.fault == "legacy_submit":
                return {"ok": True, "status": "applied"}
            self.saved.append(payload.get("requiredFields"))
            return {"ok": True, "status": "applied", "observed": {"fieldsVerified": True}}
        return {"ok": True, "status": "applied"}


def form_document():
    teaching = Teaching(
        version=3,
        page_path="/orders",
        controls={
            **{
                f"c_1_{i}": RecordedControlHint(tag="input", role="textbox", labelText=f"Field {i}", testId=f"name-{i}")
                for i in range(1, 4)
            },
            "c_1_4": RecordedControlHint(tag="button", role="button", accessibleName="Save", testId="save"),
        },
        steps=[
            TeachingStep(kind="click" if i == 4 else "input", frame=1, frame_origin="main", control=i, control_ref=f"c_1_{i}")
            for i in range(1, 5)
        ],
        gaps=[],
    )
    _, doc = compile_teaching_note(
        name="Order entry", teaching=teaching, source_draft_id="wbd_" + "1" * 64,
        namespace=NAMESPACE, app_id="app_orders",
    )
    return doc


def make_run(tmp_path: Path, fault: str):
    document = form_document()
    driver = FieldDriver(fault)
    digest = document["revision"]["flow_ref"]["definition_digest"]
    steps = document["revision"]["definition"]["steps"]
    fields = steps[:3]
    rules = {(NAMESPACE, ORIGIN, digest, step["id"]): {"effect": "local"} for step in fields}
    inputs = {step["value_binding"]["ref"]: "001" for step in fields}
    runner = UnifiedAutomationRunner(driver=driver, run_store=RunStateStore(tmp_path / "runs"), field_rules=rules)
    args = dict(document=document, namespace=NAMESPACE, tab_id="tab_orders", expected_origin=ORIGIN,
                inputs=inputs, execution_mode="execute")
    return runner, driver, args


@pytest.mark.parametrize(("fault", "expected", "n"), [
    ("missing", "FIELD_PREFLIGHT_FAILED", 0),
    ("legacy", "FIELD_UNVERIFIED", 1),
    ("legacy_submit", "FIELD_UNVERIFIED", 3),
    ("rollback", "FIELD_UNVERIFIED", 1),
    ("reset", "FIELD_DEPENDENCY_CHANGED", 3),
    ("dialog", "DIALOG_OUTCOME_UNKNOWN", 3),
    ("", None, 3),
])
def test_field_chain(tmp_path: Path, fault: str, expected: str | None, n: int):
    runner, driver, args = make_run(tmp_path, fault)
    result = run_interpreter(runner, **args)
    assert result["stop_reason"] == expected
    assert driver.writes == ["step_1", "step_2", "step_3"][:n]
    assert driver.saved == ([] if expected else [["step_1", "step_2", "step_3"]])
    if fault == "dialog":
        with pytest.raises(WorkbenchError):
            run_interpreter(runner, **args, resume_run_id=result["run_id"])
        assert len(driver.writes) == 3


def test_failed_readback_cannot_overwrite_manual_correction_on_resume(tmp_path: Path):
    runner, driver, args = make_run(tmp_path, "rollback")
    first = run_interpreter(runner, **args)
    driver.fault = "changed"
    second = run_interpreter(runner, **args, resume_run_id=first["run_id"])
    assert second["stop_reason"] == "FIELD_UNVERIFIED"
    assert driver.writes == ["step_1"]
    assert driver.saved == []


def test_legacy_desktop_stops_before_first_action(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    runner, _, args = make_run(tmp_path, "")
    calls = []
    bridge = ElectronAutomationBridgeClient()

    def receive(route, tab_id, payload):
        calls.append(route)
        return {"ok": True, "credential": "fixture"}

    monkeypatch.setattr(bridge, "_post", receive)
    runner.driver = bridge
    result = run_interpreter(runner, **args)
    assert result["stop_reason"] == "FIELD_CONTEXT_MISSING"
    assert calls == ["/automation/begin", "/automation/mask", "/automation/mask", "/automation/end"]


def test_unknown_or_autosaving_control_never_gets_input(tmp_path: Path):
    runner, driver, args = make_run(tmp_path, "")
    for rule in runner.field_rules.values():
        rule["effect"] = "autosave"
    assert run_interpreter(runner, **args)["stop_reason"] == "FIELD_EFFECT_UNKNOWN"
    runner.field_rules.clear()
    assert run_interpreter(runner, **args)["stop_reason"] == "FIELD_EFFECT_UNKNOWN"
    assert driver.calls == []


def test_late_bound_control_restarts_preflight_after_parent(tmp_path: Path):
    runner, driver, args = make_run(tmp_path, "")
    list(runner.field_rules.values())[1]["dependsOn"] = "step_1"
    assert run_interpreter(runner, **args)["status"] == "completed"
    assert [(req["fieldId"], req.get("preflight", False)) for req in driver.calls if req.get("fieldId")] == [
        ("step_1", True), ("step_1", False), ("step_2", True), ("step_3", True),
        ("step_2", False), ("step_3", False),
    ]
    assert driver.saved == [["step_1", "step_2", "step_3"]]


@pytest.mark.parametrize("fault", ["", "changed"])
def test_resume_rechecks_without_overwriting_human_input(tmp_path: Path, fault: str):
    runner, driver, args = make_run(tmp_path, fault)
    driver.fault = "reset"
    first = run_interpreter(runner, **args)
    assert first["stop_reason"] == "FIELD_DEPENDENCY_CHANGED"
    driver.fault = fault
    second = run_interpreter(runner, **args, resume_run_id=first["run_id"])
    assert driver.writes == ["step_1", "step_2", "step_3"]
    assert driver.saved == ([] if fault else [["step_1", "step_2", "step_3"]])
    assert second["stop_reason"] == ("FIELD_UNVERIFIED" if fault else None)
    assert all(payload.get("verifyOnly") for payload in driver.calls[-(4 if fault else 7):] if payload.get("fieldId"))


@pytest.mark.parametrize("fault", ["", "rollback"])
def test_conditional_fields_inherit_context_and_stop_before_parent_save(tmp_path: Path, fault: str):
    runner, driver, args = make_run(tmp_path, fault)
    document = args["document"]
    definition = document["revision"]["definition"]
    a, b, c, save = definition["steps"]
    definition["steps"] = [
        a,
        {"op": "flow.if", "id": "verify_department",
         "when": {"op": "element_exists", "target_ref": a["target_ref"]}, "then": [b, c]},
        save,
    ]
    reseal(runner, args)
    result = run_interpreter(runner, **args)
    assert result["status"] == ("paused" if fault else "completed"), result.get("stop_reason")
    assert driver.saved == ([] if fault else [["step_1", "step_2", "step_3"]])


def reseal(runner, args):
    from jiuwenswarm.genesis_workbench.automation_flow import _seal_automation_revision

    doc = args["document"]
    ref = doc["revision"]["flow_ref"]
    args["document"] = _seal_automation_revision(
        doc, namespace=NAMESPACE, task_id=ref["task_id"], next_revision=ref["revision"],
    )
    digest = args["document"]["revision"]["flow_ref"]["definition_digest"]
    runner.field_rules = {(ns, origin, digest, step): rule for (ns, origin, _, step), rule in runner.field_rules.items()}


def test_dataset_cannot_reuse_a_successful_row_or_skip_a_broken_dependent_row(tmp_path: Path):
    from test_automation_a3 import approve, setup_batch

    runner, args, _ = setup_batch(tmp_path, count=2)
    driver = runner.driver
    runner.execute(**{**args, "execution_mode": "dry_run"})
    driver.calls.clear()
    submitted = []
    execute = driver.exec_step

    def record_request(tab_id, request):
        if request["op"] == "browser.click":
            if submitted:
                return {"ok": False, "status": "field_dependency_changed"}
            submitted.append("A")
        return execute(tab_id, request)

    driver.exec_step = record_request
    output = runner.execute(**approve(runner, args))
    assert submitted == ["A"]
    assert output["stop_reason"] == "FIELD_DEPENDENCY_CHANGED"
    assert output["counters"]["succeeded"] == 1
    assert driver.writes == ["step_1", "step_2", "step_3"] * 2
    groups = [event["requiredFields"] for event in driver.calls if event.get("preflight") and event["fieldId"] == "step_1"]
    assert groups == [[], []]
