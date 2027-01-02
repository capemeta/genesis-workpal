"""Unit and integration tests for M1 teaching v3 hints, compilation, deletion, and contract security."""

from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
import httpx

from jiuwenswarm.genesis_auth import dev_server
from jiuwenswarm.genesis_workbench import runtime_bridge
from jiuwenswarm.genesis_workbench.automation_flow import (
    DEFAULT_MAX_PAGES,
    DEFAULT_MAX_ROWS,
    HARD_MAX_PAGES,
    HARD_MAX_ROWS,
    AutomationRevisionRequest,
    apply_automation_revision,
    compile_teaching_note,
    validate_automation_admission,
    derive_risk_tier,
    is_safe_css_selector,
    validate_automation_document,
)
from jiuwenswarm.genesis_workbench.automation_runner import UnifiedAutomationRunner
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.flow_contract import FlowError
from jiuwenswarm.genesis_workbench.skills_recorder import (
    PathDirHint,
    RecordedControlHint,
    SaveTeaching,
    TableContextHint,
    Teaching,
    TeachingStep,
)
from jiuwenswarm.genesis_workbench.task_drafts import DraftStore
from jiuwenswarm.genesis_workbench.task_lifecycle import Lifecycle


def _binding(owner: str = "operator-a", app_id: str = "app_cert") -> dict[str, str]:
    return {
        "owner": owner,
        "app_id": app_id,
        "agent_id": "default-general",
        "mode": "guided_auto",
        "policy_digest": "a" * 64,
    }


def _sample_controls() -> dict[str, RecordedControlHint]:
    return {
        "c_1_1": RecordedControlHint(
            tag="input",
            role="textbox",
            labelText="事项名称",
            idAttr="matter-name",
            stableClasses=["el-input__inner"],
            dataAttrs={"name": "matterName"},
        ),
        "c_1_2": RecordedControlHint(
            tag="button",
            role="button",
            accessibleName="提交",
            testId="btn-submit-row",
            textExact="提交",
            stableClasses=["el-button", "el-button--primary"],
            tableContext=TableContextHint(inTable=True, columnHeader="操作", rowTag="tr"),
            pathDirs=[
                PathDirHint(tag="tr", classes=["el-table__row"], nth=1),
                PathDirHint(tag="td", classes=[], nth=9),
                PathDirHint(tag="button", classes=["el-button"], nth=1),
            ],
        ),
    }


def test_teaching_model_validates_control_refs_and_rejects_raw_values():
    controls = _sample_controls()
    teaching = Teaching(
        version=3,
        page_path="/staging/proofApply",
        controls=controls,
        steps=[
            TeachingStep(kind="input", frame=1, frame_origin="main", control=1, control_ref="c_1_1"),
            TeachingStep(kind="click", frame=1, frame_origin="main", control=2, control_ref="c_1_2"),
        ],
        gaps=[],
    )
    assert teaching.page_path == "/staging/proofApply"
    assert set(teaching.controls or {}) == {"c_1_1", "c_1_2"}

    # Dangling control_ref must be rejected
    with pytest.raises(ValueError, match="Dangling control reference"):
        Teaching(
            version=3,
            controls=controls,
            steps=[TeachingStep(kind="click", frame=1, frame_origin="main", control=9, control_ref="c_1_9")],
            gaps=[],
        )

    # Extra raw value field must be rejected by StrictModel
    with pytest.raises(ValueError):
        TeachingStep.model_validate({"kind": "input", "frame": 1, "frame_origin": "main", "control": 1, "value": "secret-123"})

    with pytest.raises(ValueError):
        RecordedControlHint.model_validate({"tag": "input", "value": "secret-123"})


def _recorded_doc(kind: str = "click", *, origin: str | None = "main", gaps: list | None = None) -> dict:
    teaching = Teaching.model_validate({
        "version": 3,
        "controls": {"c_4_2": {"tag": "button", "testId": "submit", "dataAttrs": {"data-test": "approve"}}},
        "steps": [{"kind": kind, "frame": 4, "frame_origin": origin, "control": 2, "control_ref": "c_4_2"}],
        "gaps": gaps or [],
    })
    return compile_teaching_note(
        name="Review", teaching=teaching, source_draft_id="wbd_" + "1" * 64, namespace="a" * 64,
        app_id="app_cert",
    )[1]


@pytest.mark.parametrize("name,value", [
    ("data-test", "a" * 65), ("data-testid", "a" * 81), ("data-test", "token-12"),
    ("data-testid", " a "), ("data-test", "x@y"), ("data-test", "a  b"),
])
def test_recording_rejects_unsafe_test_attributes(name, value):
    hint = {"testId": value} if name == "data-testid" else {"dataAttrs": {name: value}}
    with pytest.raises(ValueError):
        RecordedControlHint(tag="button", **hint)


@pytest.mark.parametrize("kind,origin,reason", [
    ("enter", "main", "recording_enter_review"), ("click", None, "recording_frame_review"),
])
def test_unresolved_recording_blocks_every_runner_entry(kind, origin, reason):
    doc = _recorded_doc(kind, origin=origin)
    assert doc["revision"]["definition"]["steps"] == [{"id": "step_1", "op": "human.pause", "reason_code": reason}]
    assert doc["teaching"]["steps"][0]["kind"] == kind
    assert not doc["catalog"]["targets"]
    runner = UnifiedAutomationRunner(driver=object(), run_store=object())
    args = dict(document=doc, namespace="a" * 64, tab_id="tab", expected_origin="https://example.test")
    for fn, extra in [
        (runner.preflight, {}), (runner.execute, {"execution_mode": "dry_run"}),
        (runner.execute, {"resume_run_id": "run_unresolved", "checkpoint_id": "step_1"}),
        (runner.execute_single_step, {"step_id": "step_1"}),
    ]:
        with pytest.raises(FlowError, match="recording_review_required"):
            fn(**args, **extra)
    with pytest.raises(FlowError, match="no_convertible_pause_steps"):
        apply_automation_revision(doc, AutomationRevisionRequest(
            app_id="app_cert", agent_id="default-general", mode="guided_auto", expected_edit_version="0" * 64,
            action="convert_pause_to_click", payload={"convert_all": True},
        ), "a" * 64)


def test_table_upgrade_defaults_to_current_page_and_rejects_unknown_scope():
    scope = "a" * 64
    doc = _recorded_doc()

    def upgrade(**params):
        return apply_automation_revision(doc, AutomationRevisionRequest(
            app_id="app_cert", agent_id="default-general", mode="guided_auto", expected_edit_version="0" * 64,
            action="upgrade_batch", payload={"step_ids": ["step_1"], "key_header": "Order", **params},
        ), scope)

    loop = upgrade()["revision"]["definition"]["steps"][0]
    assert loop["pagination"] == {"mode": "current_page"}
    for invalid in ("all", "", None, True, ["next_button"]):
        with pytest.raises(FlowError, match="invalid_pagination_mode"):
            upgrade(pagination_mode=invalid)


def test_recording_contract_and_frame_chain_are_checked_before_dispatch():
    doc = _recorded_doc()
    namespace = "a" * 64
    validate_automation_admission(doc, namespace)
    assert doc["catalog"]["targets"]["t_1"]["strategies"] == [
        {"by": "test_id", "value": "submit"}, {"by": "attr", "name": "data-test", "value": "approve"},
    ]
    missing = copy.deepcopy(doc)
    missing["revision"]["definition"].pop("recording_contract")
    with pytest.raises(FlowError, match="unsupported_recording_contract"):
        validate_automation_admission(missing, namespace)
    missing = copy.deepcopy(doc)
    missing["revision"]["lock"] = [r for r in missing["revision"]["lock"] if r["key"] != "recording_identity_v2"]
    with pytest.raises(FlowError, match="lock_mismatch"):
        validate_automation_admission(missing, namespace)
    for chain in (["child"], None, "main"):
        invalid = copy.deepcopy(doc)
        invalid["catalog"]["targets"]["t_1"]["frame_chain"] = chain
        with pytest.raises(FlowError, match="unsupported_frame_chain"):
            validate_automation_admission(invalid, namespace)
        invalid = copy.deepcopy(doc)
        invalid["revision"]["definition"]["steps"][0]["frameChain"] = chain
        with pytest.raises(FlowError, match="unsupported_frame_chain"):
            validate_automation_admission(invalid, namespace)


def test_gap_requires_explicit_replacement_even_if_labels_or_teaching_change():
    doc = _recorded_doc(gaps=[{"after": 0, "reason": "frame"}, {"after": 1, "reason": "navigation"}])
    namespace = "a" * 64
    assert [s["op"] for s in doc["revision"]["definition"]["steps"]] == ["human.pause", "browser.click", "human.pause"]
    doc["teaching"]["gaps"] = []
    doc["catalog"]["review_items"] = []
    with pytest.raises(FlowError, match="recording_review_required"):
        validate_automation_admission(doc, namespace)
    for step_id in ("step_1", "step_3"):
        doc = apply_automation_revision(doc, AutomationRevisionRequest(
            app_id="app_cert", agent_id="default-general", mode="guided_auto", expected_edit_version="0" * 64,
            action="delete_step", payload={"step_id": step_id},
        ), namespace)
    validate_automation_admission(doc, namespace)
    assert doc["revision"]["flow_ref"]["revision"] == 3


def test_css_safe_whitelist_rejects_injections():
    assert is_safe_css_selector("table.el-table__body > tbody > tr.el-table__row")
    assert is_safe_css_selector('td:last-child button[data-action="submit"]')
    assert not is_safe_css_selector("")
    assert not is_safe_css_selector("button; alert(1)")
    assert not is_safe_css_selector("a[href='javascript:void(0)']")
    assert not is_safe_css_selector("div { background: url(x) }")
    assert not is_safe_css_selector("div /* comment */")
    assert not is_safe_css_selector("a" * 201)


def test_compile_teaching_note_produces_locked_automation_definition_and_detects_mutating():
    controls = _sample_controls()
    teaching = Teaching(
        version=3,
        page_path="/staging/proofApply",
        controls=controls,
        steps=[
            TeachingStep(kind="input", frame=1, frame_origin="main", control=1, control_ref="c_1_1"),
            TeachingStep(kind="click", frame=1, frame_origin="main", control=2, control_ref="c_1_2"),
        ],
        gaps=[],
    )
    namespace = "b" * 64
    source_id = "wbd_" + "1" * 64
    task_id, doc = compile_teaching_note(
        name="证明申请提交",
        teaching=teaching,
        source_draft_id=source_id,
        namespace=namespace,
        app_id="app_cert",
        compile_mode="direct",
    )
    assert task_id.startswith("task_")
    validate_automation_document(doc, namespace)

    body = doc["revision"]["definition"]
    catalog = doc["catalog"]
    assert body["purpose"] == "automation"
    assert body["policy"]["risk_tier"] == "write_batch"
    assert body["policy"]["max_pages"] == DEFAULT_MAX_PAGES
    assert body["policy"]["max_rows"] == DEFAULT_MAX_ROWS
    assert body["inputs"] == {"arg_1": {"type": "string"}}
    assert [s["op"] for s in body["steps"]] == ["browser.fill", "browser.click"]
    assert body["steps"][1]["mutating"] is True
    assert catalog["source_teaching_id"] == source_id
    assert catalog["entry_page"] == {"path_prefix": "/staging/proofApply"}
    assert any(item["code"] == "MUTATING_STEP" for item in catalog["review_items"])

    # Strategies prioritized: test_id -> role -> text -> class_tokens -> css_safe
    submit_target = catalog["targets"][body["steps"][1]["target_ref"]]
    assert submit_target["in_table"] is True
    assert submit_target["column_header"] == "操作"
    assert submit_target["strategies"][0] == {"by": "test_id", "value": "btn-submit-row"}


def test_validate_automation_document_rejects_tampering():
    teaching = Teaching(
        version=3,
        controls=_sample_controls(),
        steps=[TeachingStep(kind="click", frame=1, frame_origin="main", control=2, control_ref="c_1_2")],
        gaps=[],
    )
    namespace = "c" * 64
    _, doc = compile_teaching_note(
        name="单步提交",
        teaching=teaching,
        source_draft_id="wbd_" + "2" * 64,
        namespace=namespace,
        app_id="app_cert",
    )

    # Downgrading risk_tier must fail
    tampered_risk = copy.deepcopy(doc)
    tampered_risk["revision"]["definition"]["policy"]["risk_tier"] = "readonly"
    with pytest.raises(FlowError):
        validate_automation_document(tampered_risk, namespace)

    # Exceeding hard max_pages must fail
    tampered_pages = copy.deepcopy(doc)
    tampered_pages["revision"]["definition"]["policy"]["max_pages"] = HARD_MAX_PAGES + 1
    with pytest.raises(FlowError):
        validate_automation_document(tampered_pages, namespace)

    # Exceeding hard max_rows must fail
    tampered_rows = copy.deepcopy(doc)
    tampered_rows["revision"]["definition"]["policy"]["max_rows"] = HARD_MAX_ROWS + 1
    with pytest.raises(FlowError):
        validate_automation_document(tampered_rows, namespace)

    # Tampering target locator without updating lock must fail
    tampered_target = copy.deepcopy(doc)
    tid = tampered_target["revision"]["definition"]["steps"][0]["target_ref"]
    tampered_target["catalog"]["targets"][tid]["strategies"][0] = {"by": "id", "value": "evil-btn"}
    with pytest.raises(FlowError):
        validate_automation_document(tampered_target, namespace)


def test_draft_store_teaching_save_compile_directory_and_delete_lifecycle(tmp_path: Path):
    store = DraftStore(tmp_path, _binding())
    req = SaveTeaching(
        scope=store.namespace,
        name="新增证明申请",
        app_id="app_cert",
        agent_id="default-general",
        mode="guided_auto",
        read_only=False,
        version=3,
        page_path="/staging/proofApply",
        controls=_sample_controls(),
        steps=[
            TeachingStep(kind="input", frame=1, frame_origin="main", control=1, control_ref="c_1_1"),
            TeachingStep(kind="click", frame=1, frame_origin="main", control=2, control_ref="c_1_2"),
        ],
        gaps=[],
    )
    saved_note = store.save_teaching(req)
    assert saved_note["status"] == "needs_review"
    note_id = saved_note["draft_id"]

    # Compile into automation draft
    compiled = store.compile_teaching_note(note_id, app_id="app_cert", compile_mode="direct")
    assert compiled["status"] == "draft"
    assert compiled["purpose"] == "automation"
    assert compiled["summary"]["risk_tier"] == "write_batch"
    assert len(compiled["definition"]["steps"]) == 2

    # Lifecycle.directory() must expose both without errors
    fake_execution = SimpleNamespace(
        owner=lambda: "operator-a",
        task_access=lambda _owner: {"design": True, "favorite": True},
        flow_entries={},
    )
    directory = Lifecycle(store, fake_execution).directory()
    draft_ids = {d["draft_id"] for d in directory["drafts"]}
    assert note_id in draft_ids
    assert compiled["draft_id"] in draft_ids

    # Other owner cannot delete or compile this note
    other_store = DraftStore(tmp_path, _binding(owner="operator-b"))
    with pytest.raises(WorkbenchError) as exc_info:
        other_store.delete_teaching_note(note_id)
    assert exc_info.value.status == 404

    # Delete teaching note succeeds once, second time 404
    deleted = store.delete_teaching_note(note_id)
    assert deleted == {"deleted": True, "draft_id": note_id}
    with pytest.raises(WorkbenchError) as exc_info2:
        store.delete_teaching_note(note_id)
    assert exc_info2.value.status == 404

    # Compiled draft still survives and can be deleted cleanly
    deleted_draft = store.delete_automation_draft(compiled["draft_id"])
    assert deleted_draft == {"deleted": True, "draft_id": compiled["draft_id"]}
    after = Lifecycle(store, fake_execution).directory()
    assert after["drafts"] == []


def test_dev_server_proxy_routes_allow_teaching_compile_and_delete():
    wbd = "wbd_" + "a" * 64
    assert dev_server._RUNTIME_ROUTES["POST"].fullmatch(f"task-drafts/teaching/{wbd}/compile")
    assert dev_server._RUNTIME_ROUTES["DELETE"].fullmatch(f"task-drafts/teaching/{wbd}")
    assert dev_server._RUNTIME_ROUTES["DELETE"].fullmatch(f"task-drafts/automation/{wbd}")
    assert not dev_server._RUNTIME_ROUTES["DELETE"].fullmatch("task-drafts/teaching/invalid")


def test_derive_risk_tier_levels():
    assert derive_risk_tier([{"op": "browser.click", "mutating": False}]) == "readonly"
    assert derive_risk_tier([{"op": "browser.fill"}]) == "prefill"
    assert derive_risk_tier([{"op": "browser.click", "mutating": True}]) == "write_batch"
    assert derive_risk_tier([{"op": "table.for_each_row", "body": [{"op": "browser.fill"}]}]) == "write_batch"


async def test_http_routes_teaching_compile_delete_and_auth_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)

    owner_state = {"owner": "operator-a", "design": True}
    fake_execution = SimpleNamespace(
        owner=lambda: owner_state["owner"],
        draft_binding=lambda app_id, agent_id, mode, allow_cached_catalog=False: {
            "owner": owner_state["owner"],
            "app_id": app_id,
            "agent_id": agent_id,
            "mode": mode,
            "policy_digest": "a" * 64,
        },
        task_access=lambda _owner: {"design": owner_state["design"], "favorite": True},
        flow_entries={},
        agent_for=lambda _agent_id: SimpleNamespace(skills=[], tool_allowlist=[]),
        skills_dir=tmp_path / "skills",
    )
    fake_bridge = SimpleNamespace(
        execution=fake_execution,
        _resolve_skills_dir=lambda: tmp_path / "skills",
    )
    monkeypatch.setattr(runtime_bridge, "get_workbench_runtime_bridge", lambda: fake_bridge)
    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)

    ctx = {"app_id": "app_cert", "agent_id": "default-general", "mode": "guided_auto"}
    headers = {"Origin": "http://127.0.0.1:5173", "Host": "127.0.0.1:5173"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:5173",
    ) as client:
        # 1. Fetch scope
        dir_resp = await client.get("/api/v1/genesis/workbench/task-drafts", params=ctx)
        assert dir_resp.status_code == 200
        scope_hash = dir_resp.json()["scope"]

        # 2. Save teaching note with control hints
        save_resp = await client.post(
            "/api/v1/genesis/workbench/task-drafts/teaching",
            headers=headers,
            json={
                **ctx,
                "scope": scope_hash,
                "name": "HTTP示教测试",
                "read_only": False,
                "version": 3,
                "page_path": "/staging/proofApply",
                "controls": {k: v.model_dump(exclude_none=True) for k, v in _sample_controls().items()},
                "steps": [
                    {"kind": "input", "frame": 1, "frame_origin": "main", "control": 1, "control_ref": "c_1_1"},
                    {"kind": "click", "frame": 1, "frame_origin": "main", "control": 2, "control_ref": "c_1_2"},
                ],
                "gaps": [],
            },
        )
        assert save_resp.status_code == 200, save_resp.text
        note_id = save_resp.json()["draft_id"]

        # 3. Cross-origin CSRF attempt on compile & delete must be blocked with 403
        csrf_headers = {"Origin": "https://evil.example.test", "Host": "127.0.0.1:5173"}
        assert (
            await client.post(
                f"/api/v1/genesis/workbench/task-drafts/teaching/{note_id}/compile",
                headers=csrf_headers,
                json={**ctx, "compile_mode": "direct"},
            )
        ).status_code == 403
        assert (
            await client.delete(
                f"/api/v1/genesis/workbench/task-drafts/teaching/{note_id}",
                headers=csrf_headers,
                params=ctx,
            )
        ).status_code == 403

        # 4. Missing design permission must block compile with 403
        owner_state["design"] = False
        assert (
            await client.post(
                f"/api/v1/genesis/workbench/task-drafts/teaching/{note_id}/compile",
                headers=headers,
                json={**ctx, "compile_mode": "direct"},
            )
        ).status_code == 403
        owner_state["design"] = True

        # 5. Compile teaching note -> 200 automation draft
        comp_resp = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/teaching/{note_id}/compile",
            headers=headers,
            json={**ctx, "compile_mode": "direct"},
        )
        assert comp_resp.status_code == 200, comp_resp.text
        compiled_id = comp_resp.json()["draft_id"]
        assert comp_resp.json()["purpose"] == "automation"

        # 6. Delete teaching note -> 200 then 404
        del_note = await client.delete(
            f"/api/v1/genesis/workbench/task-drafts/teaching/{note_id}",
            headers=headers,
            params=ctx,
        )
        assert del_note.status_code == 200 and del_note.json()["deleted"] is True
        assert (
            await client.delete(
                f"/api/v1/genesis/workbench/task-drafts/teaching/{note_id}",
                headers=headers,
                params=ctx,
            )
        ).status_code == 404

        # 7. Delete automation draft -> 200 then 404
        del_auto = await client.delete(
            f"/api/v1/genesis/workbench/task-drafts/automation/{compiled_id}",
            headers=headers,
            params=ctx,
        )
        assert del_auto.status_code == 200 and del_auto.json()["deleted"] is True
        assert (
            await client.delete(
                f"/api/v1/genesis/workbench/task-drafts/automation/{compiled_id}",
                headers=headers,
                params=ctx,
            )
        ).status_code == 404


def test_picked_fields_use_the_same_parameter_and_batch_contract_as_recording():
    scope = "a" * 64

    def edit(doc, action, **payload):
        return apply_automation_revision(doc, AutomationRevisionRequest(
            app_id="app_cert", agent_id="default-general", mode="guided_auto", expected_edit_version="0" * 64,
            action=action, payload=payload,
        ), scope)

    target = [{"by": "test_id", "value": "region"}]
    doc = edit(_recorded_doc(), "insert_picked_field", op="browser.select", mode="native", strategies=target)
    step = doc["revision"]["definition"]["steps"][-1]
    assert step["option_binding"] == {"source": "input", "ref": "arg_1"}
    doc = edit(doc, "update_step", step_id=step["id"], option_by="label", parameter_label="Region")
    assert doc["catalog"]["input_meta"]["arg_1"]["label"] == "Region"
    assert doc["revision"]["definition"]["steps"][-1]["option_by"] == "label"
    for value in (None, 0, False, " ", [], {}, "a" * 4097, "a\x00b"):
        runner = UnifiedAutomationRunner(driver=object(), run_store=object())
        with pytest.raises(WorkbenchError) as exc:
            runner.execute_single_step(
                document=doc, namespace=scope, tab_id="tab", step_id=step["id"], inputs={"arg_1": value},
            )
        assert exc.value.code in {"WORKBENCH_INPUT_MISSING", "WORKBENCH_DRAFT_INVALID"}
    for mapping in ({"unknown": "city"}, {"arg_1": "city", step["id"]: "code"}, {step["id"]: "  "}):
        with pytest.raises(FlowError):
            edit(doc, "upgrade_dataset_batch", key_header="order", field_mapping=mapping, step_ids=[step["id"]])
    upgraded = edit(doc, "upgrade_dataset_batch", key_header="order", field_mapping={step["id"]: "city"},
                    step_ids=[step["id"]])
    original, loop = upgraded["revision"]["definition"]["steps"]
    assert original["op"] == "browser.click"
    assert loop["body"][0]["option_binding"]["source"] == "row_field"
    assert step["option_binding"]["source"] == "input"


@pytest.mark.parametrize("changes", [
    {"op": "browser.check", "checked": "false"},
    {"op": "browser.select", "mode": "custom", "option_by": "label"},
    {"op": "browser.select", "mode": "native", "option_by": "auto"},
    {"op": "browser.select"},
])
def test_picked_field_rejects_ambiguous_choice(changes):
    with pytest.raises(FlowError):
        apply_automation_revision(_recorded_doc(), AutomationRevisionRequest(
            app_id="app_cert", agent_id="default-general", mode="guided_auto", expected_edit_version="0" * 64,
            action="insert_picked_field", payload={"strategies": [{"by": "test_id", "value": "region"}], **changes},
        ), "a" * 64)
