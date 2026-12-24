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
    compile_teaching_note,
    derive_risk_tier,
    is_safe_css_selector,
    validate_automation_document,
)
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
        version=2,
        page_path="/staging/proofApply",
        controls=controls,
        steps=[
            TeachingStep(kind="input", frame=1, control=1, control_ref="c_1_1"),
            TeachingStep(kind="click", frame=1, control=2, control_ref="c_1_2"),
        ],
        gaps=[],
    )
    assert teaching.page_path == "/staging/proofApply"
    assert set(teaching.controls or {}) == {"c_1_1", "c_1_2"}

    # Dangling control_ref must be rejected
    with pytest.raises(ValueError, match="Dangling control reference"):
        Teaching(
            version=2,
            controls=controls,
            steps=[TeachingStep(kind="click", frame=1, control=9, control_ref="c_1_9")],
            gaps=[],
        )

    # Extra raw value field must be rejected by StrictModel
    with pytest.raises(ValueError):
        TeachingStep.model_validate({"kind": "input", "frame": 1, "control": 1, "value": "secret-123"})

    with pytest.raises(ValueError):
        RecordedControlHint.model_validate({"tag": "input", "value": "secret-123"})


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
        version=2,
        page_path="/staging/proofApply",
        controls=controls,
        steps=[
            TeachingStep(kind="input", frame=1, control=1, control_ref="c_1_1"),
            TeachingStep(kind="click", frame=1, control=2, control_ref="c_1_2"),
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
        version=2,
        controls=_sample_controls(),
        steps=[TeachingStep(kind="click", frame=1, control=2, control_ref="c_1_2")],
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
        version=2,
        page_path="/staging/proofApply",
        controls=_sample_controls(),
        steps=[
            TeachingStep(kind="input", frame=1, control=1, control_ref="c_1_1"),
            TeachingStep(kind="click", frame=1, control=2, control_ref="c_1_2"),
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
                "version": 2,
                "page_path": "/staging/proofApply",
                "controls": {k: v.model_dump(exclude_none=True) for k, v in _sample_controls().items()},
                "steps": [
                    {"kind": "input", "frame": 1, "control": 1, "control_ref": "c_1_1"},
                    {"kind": "click", "frame": 1, "control": 2, "control_ref": "c_1_2"},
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
