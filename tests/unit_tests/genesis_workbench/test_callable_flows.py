"""Unit and HTTP integration tests for AI-callable flows, toggles, and cross-system proposals."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
import httpx
import pytest

from jiuwenswarm.genesis_workbench import runtime_bridge
from jiuwenswarm.genesis_workbench.automation_flow import (
    AutomationRevisionRequest,
    apply_automation_revision,
    compile_teaching_note,
    describe_automation_draft,
)
from jiuwenswarm.genesis_workbench.callable_flows import (
    CallableFlowEntry,
    CallableFlowInput,
    CallableFlowProposalStore,
    _extract_automation_inputs_and_loop,
    build_proposal_from_dataset,
    discover_callable_flows,
    extract_mapped_rows_from_dataset,
    format_callable_flows_section,
)
from jiuwenswarm.genesis_workbench.datasets import save_dataset
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.observed_recipes import (
    ObservedRecipeStore,
    SaveObservedRecipeRequest,
)
from jiuwenswarm.genesis_workbench.skills_recorder import (
    RecordedControlHint,
    SaveTeaching,
    Teaching,
    TeachingStep,
)
from jiuwenswarm.genesis_workbench.task_drafts import DraftStore

APP_A = "system_a_cert"
APP_B = "system_b_archive"
TAB_A = "tab_" + "a" * 32
TAB_B = "tab_" + "b" * 32
ORIGIN_A = "https://system-a.example.gov.cn:8443"
ORIGIN_B = "https://system-b.example.gov.cn:8443"
API = "/api/v1/genesis/workbench"
HEADERS = {"Origin": "http://127.0.0.1:5173", "Host": "127.0.0.1:5173"}


def _binding(owner: str, app_id: str) -> dict[str, str]:
    return {
        "owner": owner,
        "app_id": app_id,
        "agent_id": "default-general",
        "mode": "guided_auto",
        "policy_digest": "a" * 64,
    }


def _recipe_request(name: str = "证明申请取数") -> SaveObservedRecipeRequest:
    return SaveObservedRecipeRequest(
        name=name,
        app_id=APP_A,
        original_prompt="统计全部证明申请记录",
        menu_path=["云证明工作台", "证明申请"],
        api_url_path="/api/cert/list",
        metrics=[{"metric": "count", "group_column": "deptName"}],
        field_labels={"deptName": "颁证部门"},
    )


def _teaching() -> Teaching:
    return Teaching(
        version=2,
        page_path="/archive/new",
        controls={
            "c_1_1": RecordedControlHint(
                tag="button", role="button", accessibleName="提交", testId="btn-submit", textExact="提交",
            ),
        },
        steps=[TeachingStep(kind="click", frame=1, control=1, control_ref="c_1_1")],
        gaps=[],
    )


def _create_automation_draft(workspace: Path, binding: dict[str, str], name: str) -> tuple[DraftStore, dict[str, Any]]:
    store = DraftStore(workspace, binding)
    t = _teaching()
    note = store.save_teaching(
        SaveTeaching(
            **t.model_dump(),
            scope=store.namespace,
            name=name,
            app_id=binding["app_id"],
            agent_id=binding["agent_id"],
            mode=binding["mode"],
            read_only=False,
        ),
    )
    draft = store.compile_teaching_note(note["draft_id"], app_id=binding["app_id"], compile_mode="direct")
    return store, draft


def _revision(binding: dict[str, str], edit_version: str, callable_: bool, desc: str | None) -> AutomationRevisionRequest:
    payload: dict[str, Any] = {"ai_callable": callable_}
    if desc is not None:
        payload["ai_description"] = desc
    return AutomationRevisionRequest(
        app_id=binding["app_id"], agent_id=binding["agent_id"], mode=binding["mode"],
        expected_edit_version=edit_version, action="set_ai_callable", payload=payload,
    )


def test_observed_recipe_ai_callable_toggle_and_backward_compat(tmp_path: Path):
    store = ObservedRecipeStore(tmp_path, owner_key="user-1", app_id=APP_A)
    saved = store.save(_recipe_request())
    assert saved.ai_callable is True
    assert saved.ai_description == ""

    # Default values are omitted from the signed payload, so recipes signed before this feature stay valid.
    assert "ai_callable" not in saved.blueprint_payload()
    assert store.get(saved.recipe_id).ai_callable is True

    updated = store.set_ai_callable(saved.recipe_id, ai_callable=False, ai_description="仅手动运行")
    assert updated.ai_callable is False
    assert store.get(saved.recipe_id).ai_description == "仅手动运行"

    with pytest.raises(WorkbenchError) as exc_info:
        store.set_ai_callable(saved.recipe_id, ai_callable=True, ai_description="使用密码 password 登录")
    assert exc_info.value.code == "INVALID_RECIPE_DESCRIPTION"


def test_automation_revision_set_ai_callable(tmp_path: Path):
    binding = _binding("user-1", APP_B)
    store, draft = _create_automation_draft(tmp_path, binding, "新增归档申请")
    assert draft["summary"]["ai_callable"] is True
    doc, _, head = store.load_automation_document(draft["draft_id"])
    revised = apply_automation_revision(
        doc,
        _revision(binding, draft["edit_version"], False, "暂停 AI 调用"),
        store.namespace,
    )
    view = describe_automation_draft("k", revised, head, store.namespace)
    assert view["summary"]["ai_callable"] is False
    assert view["summary"]["ai_description"] == "暂停 AI 调用"


def test_extract_inputs_and_loop_from_view():
    view = {
        "definition": {
            "steps": [
                {
                    "op": "dataset.for_each",
                    "body": [
                        {"op": "browser.fill", "target_ref": "t1", "value_binding": {"source": "input", "ref": "owner_name"}},
                    ],
                },
            ],
        },
        "catalog": {
            "targets": {"t1": {"label": "所属人姓名"}},
            "input_meta": {"owner_phone": {"label": "手机号码", "required": False}},
        },
    }
    inputs, loop = _extract_automation_inputs_and_loop(view)
    assert loop is True
    assert [(i.ref, i.label, i.required) for i in inputs] == [
        ("owner_name", "所属人姓名", True),
        ("owner_phone", "手机号码", False),
    ]


def test_discover_callable_flows_isolation_and_toggle(tmp_path: Path):
    owner = "user-1"
    r_store = ObservedRecipeStore(tmp_path, owner_key=owner, app_id=APP_A)
    r_on = r_store.save(_recipe_request("证明申请取数"))
    r_off = r_store.save(_recipe_request("停用取数"))
    r_store.set_ai_callable(r_off.recipe_id, ai_callable=False)
    ObservedRecipeStore(tmp_path, owner_key="user-other", app_id=APP_A).save(_recipe_request("他人取数"))

    b_binding = _binding(owner, APP_B)
    d_store, d_on = _create_automation_draft(tmp_path, b_binding, "新增归档申请")
    _, d_off = _create_automation_draft(tmp_path, b_binding, "关闭AI调用流程")
    off_doc, _, _ = d_store.load_automation_document(d_off["draft_id"])
    d_store.revise_automation_draft(
        d_off["draft_id"],
        _revision(b_binding, d_off["edit_version"], False, None),
    )

    flows = discover_callable_flows(
        tmp_path,
        owner_key=owner,
        read_targets={APP_A: [ORIGIN_A], APP_B: [ORIGIN_B]},
        read_target_tabs={TAB_A: APP_A, TAB_B: APP_B},
        app_titles={APP_A: "系统A", APP_B: "系统B"},
        draft_bindings_by_app={APP_B: b_binding},
    )
    names = {f.name for f in flows}
    assert names == {"证明申请取数", "新增归档申请"}
    assert all(f.tab_id == (TAB_A if f.app_id == APP_A else TAB_B) for f in flows)
    assert {f.kind for f in flows} == {"data_recipe", "automation_flow"}

    # Unauthorized apps never appear.
    only_a = discover_callable_flows(
        tmp_path,
        owner_key=owner,
        read_targets={APP_A: [ORIGIN_A]},
        read_target_tabs={TAB_A: APP_A, TAB_B: APP_B},
        draft_bindings_by_app={APP_B: b_binding},
    )
    assert {f.app_id for f in only_a} == {APP_A}

    section = format_callable_flows_section(flows)
    assert "workbench_invoke_saved_flow" in section
    assert r_on.recipe_id in section
    assert d_on["draft_id"] in section


def test_proposal_validation_masking_and_tamper_protection(tmp_path: Path):
    session_dir = tmp_path / "workbench_sessions" / "wb_proposal_test"
    session_dir.mkdir(parents=True)
    records = [
        {"applicant_name": "张三", "mobile": "13812345678", "password": "secret-value-999"},
        {"applicant_name": "李四", "mobile": "13987654321", "password": "secret-value-888"},
    ]
    meta, _, _ = save_dataset(
        session_dir,
        json.dumps(records, ensure_ascii=False),
        name="系统A数据",
        source_app_id=APP_A,
        source_url=f"{ORIGIN_A}/api/list",
        pages_fetched=1,
    )
    ds_id = meta["dataset_id"]
    entry = CallableFlowEntry(
        flow_id=f"flow:{APP_B}:draft_001",
        kind="automation_flow",
        app_id=APP_B,
        app_name="系统B",
        tab_id=TAB_B,
        ref_id="draft_001",
        task_id="task_001",
        name="新增归档",
        risk_tier="prefill",
        inputs=(
            CallableFlowInput(ref="owner_name", label="所属人姓名", required=True),
            CallableFlowInput(ref="owner_phone", label="手机号码", required=True),
            CallableFlowInput(ref="secret_note", label="备注", required=False),
        ),
    )

    def build(**over: Any) -> dict[str, Any]:
        args: dict[str, Any] = {
            "session_dir": session_dir, "owner_key": "user-1", "entry": entry, "source_dataset_id": ds_id,
            "field_mapping": {"owner_name": "applicant_name", "owner_phone": "mobile"}, "inputs": None,
        }
        args.update(over)
        return build_proposal_from_dataset(**args)

    with pytest.raises(WorkbenchError) as e1:
        build(field_mapping={"owner_name": "nonexistent_col", "owner_phone": "mobile"})
    assert e1.value.code == "WORKBENCH_UNKNOWN_SOURCE_COLUMN"
    with pytest.raises(WorkbenchError) as e2:
        build(field_mapping={"owner_name": "applicant_name"})
    assert e2.value.code == "WORKBENCH_MISSING_REQUIRED_MAPPING"
    loop_entry = CallableFlowEntry(**{**entry.__dict__, "has_batch_loop": True})
    with pytest.raises(WorkbenchError) as e3:
        build(entry=loop_entry)
    assert e3.value.code == "WORKBENCH_BATCH_FLOW_REQUIRES_STUDIO"

    # Sensitive columns are excluded from the field catalog, so they can never be mapped.
    with pytest.raises(WorkbenchError) as e_sens:
        build(field_mapping={"owner_name": "applicant_name", "owner_phone": "mobile", "secret_note": "password"})
    assert e_sens.value.code == "WORKBENCH_UNKNOWN_SOURCE_COLUMN"

    proposal = build(
        field_mapping={"owner_name": "applicant_name", "owner_phone": "mobile"},
        source_app_name="系统A",
        expected_origin=ORIGIN_B,
    )
    assert proposal["mode"] == "batch_from_dataset"
    assert proposal["source_row_count"] == 2
    row0 = proposal["sample_preview"][0]
    assert row0["所属人姓名"] == "张三"
    assert row0["手机号码"] == "138****5678"
    assert "13812345678" not in json.dumps(CallableFlowProposalStore.public_card_payload(proposal), ensure_ascii=False)

    store = CallableFlowProposalStore(session_dir)
    store.save(proposal)
    assert store.load(proposal["proposal_id"], owner_key="user-1")["expected_origin"] == ORIGIN_B
    with pytest.raises(WorkbenchError) as e4:
        store.load(proposal["proposal_id"], owner_key="user-2")
    assert e4.value.code == "WORKBENCH_PERMISSION_CHANGED"

    path = store.root / f"{proposal['proposal_id']}.json"
    tampered = json.loads(path.read_text(encoding="utf-8"))
    tampered["source_row_count"] = 999
    path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(WorkbenchError) as e5:
        store.load(proposal["proposal_id"], owner_key="user-1")
    assert e5.value.code == "WORKBENCH_PROPOSAL_TAMPERED"

    rows = extract_mapped_rows_from_dataset(
        session_dir, ds_id, {"owner_name": "applicant_name", "owner_phone": "mobile"},
    )
    assert rows == [
        {"owner_name": "张三", "owner_phone": "13812345678"},
        {"owner_name": "李四", "owner_phone": "13987654321"},
    ]


async def test_http_toggle_and_execute_proposal_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    owner_state = {"owner": "operator-a"}
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "_active_owner_key", lambda: owner_state["owner"])
    monkeypatch.setattr(runtime_bridge, "_resolve_read_targets", lambda app_id, *_: {app_id: [ORIGIN_B]})
    monkeypatch.setattr(
        runtime_bridge, "resolve_workbench_agent", lambda _id: SimpleNamespace(agent_id="default-general"),
    )
    fake_execution = SimpleNamespace(
        owner=lambda: owner_state["owner"],
        draft_binding=lambda app_id, agent_id, mode, allow_cached_catalog=False: _binding(owner_state["owner"], app_id),
        task_access=lambda _o: {"design": True, "favorite": True},
        flow_entries={},
        agent_for=lambda _a: SimpleNamespace(skills=[], tool_allowlist=[]),
        skills_dir=tmp_path / "skills",
    )
    fake_bridge = SimpleNamespace(execution=fake_execution, _resolve_skills_dir=lambda: tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "get_workbench_runtime_bridge", lambda: fake_bridge)

    calls: list[dict[str, Any]] = []

    class FakeRunner:
        evidence_store: Any = None
        dataset_store: Any = None

        def execute(self, **kwargs: Any) -> dict[str, Any]:
            calls.append(kwargs)
            return {"status": "completed"}

    monkeypatch.setattr(runtime_bridge, "UnifiedAutomationRunner", FakeRunner)

    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)

    recipe = ObservedRecipeStore(tmp_path, owner_key=owner_state["owner"], app_id=APP_A).save(_recipe_request())
    _, draft = _create_automation_draft(tmp_path, _binding(owner_state["owner"], APP_B), "系统B新增归档")

    sid = "wb_callable_exec_001"
    session_dir = tmp_path / "workbench_sessions" / sid
    session_dir.mkdir(parents=True)
    meta, _, _ = save_dataset(
        session_dir,
        json.dumps([{"name": f"市民{i}", "mobile": f"1380000100{i}"} for i in range(1, 6)], ensure_ascii=False),
        name="系统A导出", source_app_id=APP_A, source_url=f"{ORIGIN_A}/api/list", pages_fetched=1,
    )
    entry = CallableFlowEntry(
        flow_id=f"flow:{APP_B}:{draft['draft_id']}", kind="automation_flow", app_id=APP_B, app_name="系统B",
        tab_id=TAB_B, ref_id=draft["draft_id"], task_id=draft["flow_ref"]["task_id"], name="系统B新增归档",
        risk_tier="prefill",
        inputs=(CallableFlowInput("owner_name", "所属人姓名"), CallableFlowInput("owner_phone", "手机号码")),
    )
    proposal = build_proposal_from_dataset(
        session_dir=session_dir, owner_key=owner_state["owner"], entry=entry, source_dataset_id=meta["dataset_id"],
        field_mapping={"owner_name": "name", "owner_phone": "mobile"}, inputs=None, expected_origin=ORIGIN_B,
    )
    CallableFlowProposalStore(session_dir).save(proposal)
    body = {"wb_session_id": sid, "proposal_id": proposal["proposal_id"], "agent_id": "default-general"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:5173",
    ) as client:
        patched = await client.patch(
            f"{API}/observed-recipes/{recipe.recipe_id}/callable",
            headers=HEADERS, json={"app_id": APP_A, "ai_callable": False, "ai_description": "手动专用"},
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["ai_callable"] is False

        ro = await client.post(
            f"{API}/callable-flows/execute-proposal", headers=HEADERS,
            json={**body, "mode": "read_only", "execution_mode": "sample_trial"},
        )
        assert ro.status_code == 403

        evil = await client.post(
            f"{API}/callable-flows/execute-proposal", headers=HEADERS,
            json={**body, "mode": "guided_auto", "execution_mode": "sample_trial", "expected_origin": "https://evil.example.com"},
        )
        assert evil.status_code == 403

        # Sample trial: 3 rows, proposal tab/origin win over client-supplied tab.
        trial = await client.post(
            f"{API}/callable-flows/execute-proposal", headers=HEADERS,
            json={**body, "mode": "guided_auto", "execution_mode": "sample_trial", "tab_id": TAB_A},
        )
        assert trial.status_code == 200, trial.text
        assert trial.json()["succeeded_rows"] == 3
        assert len(calls) == 3
        assert all(c["tab_id"] == TAB_B and c["expected_origin"] == ORIGIN_B for c in calls)
        assert calls[0]["inputs"] == {"owner_name": "市民1", "owner_phone": "13800001001"}

        calls.clear()
        full = await client.post(
            f"{API}/callable-flows/execute-proposal", headers=HEADERS,
            json={**body, "mode": "guided_auto", "execution_mode": "execute"},
        )
        assert full.json()["succeeded_rows"] == 5 and len(calls) == 5

        owner_state["owner"] = "other-operator"
        other = await client.post(
            f"{API}/callable-flows/execute-proposal", headers=HEADERS,
            json={**body, "mode": "guided_auto", "execution_mode": "sample_trial"},
        )
        assert other.status_code == 403
