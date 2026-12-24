"""Unit tests for jiuwenswarm.genesis_automation (Excel export, compiled skills, runner, self-heal, expert builder)."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

from openpyxl import load_workbook
import pytest

from jiuwenswarm.genesis_automation.agent_builder import (
    create_workbench_expert,
    draft_workbench_expert,
)
from jiuwenswarm.genesis_automation.compiler import (
    apply_skill_locator_patch,
    compile_automation_skill,
    list_compiled_skills,
    load_compiled_skill,
    rollback_skill_locators,
)
from jiuwenswarm.genesis_automation.excel_exporter import export_records_to_excel
from jiuwenswarm.genesis_automation.router import dispatch_genesis_automation_request
from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_automation.runner import (
    AutomationSkillRunner,
    build_unprivileged_transform_env,
)
from jiuwenswarm.genesis_workbench.agents import list_workbench_agents
from jiuwenswarm.genesis_workbench.errors import WorkbenchError


class _FakeHttpHandler:
    def __init__(self, method: str, path: str, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> None:
        self.command = method
        self.path = path
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else b""
        self.headers = {
            "Host": "127.0.0.1:5173",
            "Origin": "http://127.0.0.1:5173",
            "Content-Length": str(len(raw)),
            **(headers or {}),
        }
        self.rfile = io.BytesIO(raw)
        self.wfile = io.BytesIO()
        self.status_code = 0
        self.response_headers: dict[str, str] = {}

    def send_response(self, status: int) -> None:
        self.status_code = status

    def send_header(self, k: str, v: str) -> None:
        self.response_headers[k] = v

    def end_headers(self) -> None:
        pass

    def json_body(self) -> dict[str, Any]:
        return json.loads(self.wfile.getvalue().decode("utf-8"))


def test_p4_legacy_path_download_does_not_expose_checked_reports_or_dataset_sources(tmp_path, monkeypatch):
    from jiuwenswarm.common import paths
    from jiuwenswarm.genesis_workbench import history_store

    monkeypatch.setattr(paths, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(history_store, "resolve_active_owner_key", lambda: "local-operator")
    session = tmp_path / "workbench_sessions" / "wb_checked"
    session.mkdir(parents=True)
    (session / "binding.json").write_text(json.dumps({
        "owner": "local-operator", "app_id": "ledger", "session_instance_id": "wbi_checked",
    }), encoding="utf-8")
    store = RunStateStore(tmp_path / "ordinary-runs")
    for relative, expected in (
        ("artifacts/run_aabbccddee/artifacts/ledger.xlsx", 403),
        ("artifacts/run_aabbccddee/data/raw_records.json", 403),
        ("work/datasets/ds_aabbccddee/records.json", 403),
        ("artifacts/ordinary.png", 200),
    ):
        candidate = session / relative
        candidate.parent.mkdir(parents=True, exist_ok=True)
        candidate.write_bytes(b"fixture bytes")
        path = "/api/genesis/automation/download-artifact?" + urlencode({"file_path": str(candidate)})
        handler = _FakeHttpHandler("GET", path)
        assert dispatch_genesis_automation_request(handler, urlparse(path), run_store=store)
        assert handler.status_code == expected
        if expected == 403:
            assert handler.json_body()["error"]["code"] == "ARTIFACT_PATH_NOT_ALLOWED"
        else:
            assert handler.wfile.getvalue() == b"fixture bytes"


def test_download_artifact_inline_preview_headers_for_office_pdf_and_html(tmp_path, monkeypatch):
    from jiuwenswarm.common import paths
    from jiuwenswarm.genesis_workbench import history_store

    monkeypatch.setattr(paths, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(history_store, "resolve_active_owner_key", lambda: "local-operator")
    session = tmp_path / "workbench_sessions" / "wb_preview"
    artifacts_dir = session / "artifacts"
    artifacts_dir.mkdir(parents=True)
    (session / "binding.json").write_text(json.dumps({
        "owner": "local-operator", "app_id": "ledger", "session_instance_id": "wbi_preview",
    }), encoding="utf-8")
    store = RunStateStore(tmp_path / "ordinary-runs")

    cases = [
        ("report.pdf", "application/pdf"),
        ("summary.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("metrics.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        ("slides.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
        ("notes.md", "text/markdown"),
    ]
    for filename, expected_mime in cases:
        file_path = artifacts_dir / filename
        file_path.write_bytes(b"preview payload")
        inline_url = "/api/genesis/automation/download-artifact?" + urlencode({"file_path": str(file_path), "inline": "1"})
        handler = _FakeHttpHandler("GET", inline_url)
        assert dispatch_genesis_automation_request(handler, urlparse(inline_url), run_store=store)
        assert handler.status_code == 200
        assert handler.response_headers["Content-Type"] == expected_mime
        assert handler.response_headers["Content-Disposition"].startswith("inline;")
        assert "Content-Security-Policy" not in handler.response_headers
        assert handler.wfile.getvalue() == b"preview payload"

        download_url = "/api/genesis/automation/download-artifact?" + urlencode({"file_path": str(file_path)})
        dl_handler = _FakeHttpHandler("GET", download_url)
        assert dispatch_genesis_automation_request(dl_handler, urlparse(download_url), run_store=store)
        assert dl_handler.status_code == 200
        assert dl_handler.response_headers["Content-Disposition"].startswith("attachment;")
        assert dl_handler.response_headers["Content-Security-Policy"] == "sandbox"


def test_excel_exporter_computes_exact_aggregates_redacts_secrets_and_writes_xlsx(tmp_path: Path) -> None:
    records = [
        {"id": 1, "name": "智能体A", "category": "对话类", "calls": 100, "api_token": "secret-1"},
        {"id": 2, "name": "智能体B", "category": "工作流", "calls": 250, "password": "pwd-2"},
        {"id": 3, "name": "智能体C", "category": "对话类", "calls": 50},
    ]
    res = export_records_to_excel(
        records,
        filename="智能体月度台账.xlsx",
        title="启元 Studio 智能体统计",
        group_by="category",
        sum_fields=["calls"],
        source_channel="api",
        source_url="http://127.0.0.1:8100/api/agents",
        pages_fetched=2,
        runs_base_dir=tmp_path / "runs",
    )

    assert res["summary"]["total_records"] == 3
    assert res["summary"]["sums"]["calls"] == 400.0
    assert res["source_channel"] == "api"
    assert "api_token" not in res["columns"]
    assert "password" not in res["columns"]

    xlsx_path = Path(res["file_path"])
    assert xlsx_path.is_file()
    wb = load_workbook(str(xlsx_path))
    assert "汇总统计" in wb.sheetnames
    assert "明细数据" in wb.sheetnames
    raw_text = Path(res["raw_json_path"]).read_text(encoding="utf-8")
    assert "secret-1" not in raw_text
    assert "pwd-2" not in raw_text


def test_skill_compiler_enforces_primitives_filters_secrets_and_supports_patch_rollback(tmp_path: Path) -> None:
    skills_dir = tmp_path / "skills"
    compiled = compile_automation_skill(
        {
            "name": "Studio智能体月报",
            "app_id": "studio",
            "app_name": "启元AI Studio",
            "page_url": "http://127.0.0.1:8100/genesis-studio/knowledge-base",
            "steps": [
                {"op": "click", "label": "智能体", "role": "link"},
                {"op": "fill", "label": "管理员密码", "value": "should-be-dropped"},
                {"op": "fetch_paginated", "label": "拉取全量智能体", "api_url_pattern": "/api/agents", "page_param": "page"},
            ],
            "export_config": {"filename": "studio_agents.xlsx", "group_by": "category"},
        },
        skills_dir=skills_dir,
    )
    slug = compiled["slug"]
    assert len(compiled["steps"]) == 3  # click + fetch_paginated + auto-added run_transform; password step dropped!
    assert any(s["op"] == "run_transform" for s in compiled["steps"])
    assert (skills_dir / slug / "SKILL.md").is_file()
    assert (skills_dir / slug / "workflow" / "steps.json").is_file()
    assert (skills_dir / slug / "scripts" / "transform.py").is_file()
    assert len(list_compiled_skills(skills_dir=skills_dir)) == 1

    # Reject unknown non-allowlisted primitive.
    with pytest.raises(WorkbenchError) as bad_op:
        compile_automation_skill(
            {"name": "坏技能", "steps": [{"op": "exec_arbitrary_shell", "label": "evil"}]},
            skills_dir=skills_dir,
        )
    assert bad_op.value.code == "UNSUPPORTED_STEP_OP"

    # Apply locator patch & verify rollback restores original locator.
    orig = load_compiled_skill(slug, skills_dir=skills_dir)["locators"]["step_01"]["name"]
    apply_skill_locator_patch(slug, {"step_01": {"name": "智能体中心(新版)"}}, skills_dir=skills_dir)
    assert load_compiled_skill(slug, skills_dir=skills_dir)["locators"]["step_01"]["name"] == "智能体中心(新版)"
    rollback_skill_locators(slug, skills_dir=skills_dir)
    assert load_compiled_skill(slug, skills_dir=skills_dir)["locators"]["step_01"]["name"] == orig


def test_runner_fast_path_unprivileged_transform_healing_and_idempotent_batch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PLAYWRIGHT_MCP_TARGET_RESOLVER_TOKEN", "top-secret-resolver-token")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-key")
    clean_env = build_unprivileged_transform_env()
    assert "PLAYWRIGHT_MCP_TARGET_RESOLVER_TOKEN" not in clean_env
    assert "OPENAI_API_KEY" not in clean_env
    assert clean_env["WORKPAL_TRANSFORM_UNPRIVILEGED"] == "1"

    skills_dir = tmp_path / "skills"
    run_store = RunStateStore(base_dir=tmp_path / "runs")

    # 1) Compile skill with click -> fetch_paginated -> run_transform -> human_checkpoint.
    compiled = compile_automation_skill(
        {
            "name": "统计并提交台账",
            "app_name": "启元AI Studio",
            "page_url": "http://127.0.0.1:8100/genesis-studio",
            "steps": [
                {"step_id": "s1", "op": "click", "label": "智能体"},
                {"step_id": "s2", "op": "fetch_paginated", "label": "抓取接口"},
                {"step_id": "s3", "op": "run_transform", "label": "生成Excel"},
                {"step_id": "s4", "op": "human_checkpoint", "label": "确认提交审批", "high_risk": True},
            ],
            "export_config": {"filename": "out.xlsx", "group_by": "kind"},
        },
        skills_dir=skills_dir,
    )
    slug = compiled["slug"]

    # Simulate s1 locator missing on first try -> AI self-heal fixes locator -> transform produces real xlsx -> pauses at s4.
    attempts = {"s1": 0}

    def _exec(step: dict[str, Any], locator: dict[str, Any], _manifest: dict[str, Any]) -> dict[str, Any]:
        if step["step_id"] == "s1":
            attempts["s1"] += 1
            if locator.get("name") == "智能体":
                return {"ok": False, "status": "locator_not_found"}
            return {"ok": True, "status": "ok"}
        if step["step_id"] == "s2":
            return {
                "ok": True,
                "status": "ok",
                "records": [{"name": "A", "kind": "bot"}, {"name": "B", "kind": "flow"}],
            }
        return {"ok": True, "status": "ok"}

    def _heal(step: dict[str, Any], _manifest: dict[str, Any], _skill_md: str) -> dict[str, Any] | None:
        return {"name": "智能体管理(自愈新文案)", "role": "link"} if step["step_id"] == "s1" else None

    runner = AutomationSkillRunner(
        run_store=run_store,
        skills_dir=skills_dir,
        step_executor=_exec,
        heal_resolver=_heal,
    )
    paused = runner.run_skill(slug)
    assert paused["status"] == "waiting_human"
    assert paused["heal_count"] == 1
    assert paused["pending_patch"]["s1"]["name"] == "智能体管理(自愈新文案)"
    # Original locators.json must NOT be silently overwritten.
    assert load_compiled_skill(slug, skills_dir=skills_dir)["locators"]["s1"]["name"] == "智能体"
    assert len(paused["artifacts"]) == 1
    assert Path(paused["artifacts"][0]["file_path"]).is_file()

    # Resume after human approval completes run.
    done = runner.run_skill(slug, run_id=paused["run_id"], approved_checkpoint=True)
    assert done["status"] == "completed"

    # 2) Desktop offline returns skipped_offline cleanly.
    offline = runner.run_skill(slug, trigger="cron", desktop_online=False)
    assert offline["status"] == "skipped_offline"

    # 3) Batch foreach_row enforces idempotency and marks timeout as UNKNOWN_OUTCOME without blind retry.
    batch_skill = compile_automation_skill(
        {
            "name": "批量报送",
            "steps": [{"step_id": "b1", "op": "foreach_row", "label": "逐条录入", "idempotency_key": "order_no"}],
        },
        skills_dir=skills_dir,
    )
    processed_orders: list[str] = []

    def _batch_exec(step: dict[str, Any], _loc: dict[str, Any], _man: dict[str, Any]) -> dict[str, Any]:
        order_no = step["row"]["order_no"]
        processed_orders.append(order_no)
        if order_no == "ORD-2":
            return {"ok": False, "status": "timeout"}
        return {"ok": True, "status": "ok"}

    batch_runner = AutomationSkillRunner(run_store=run_store, skills_dir=skills_dir, step_executor=_batch_exec)
    batch_state = batch_runner.run_skill(
        batch_skill["slug"],
        params={"rows": [{"order_no": "ORD-1"}, {"order_no": "ORD-2"}, {"order_no": "ORD-3"}]},
    )
    assert batch_state["status"] == "waiting_human"
    assert batch_state["completed_keys"] == ["ORD-1"]
    assert batch_state["unknown_outcome_keys"] == ["ORD-2"]
    assert processed_orders == ["ORD-1", "ORD-2"]


def test_expert_builder_and_automation_router_end_to_end(tmp_path: Path) -> None:
    expert_roots = (tmp_path / "mp.json", tmp_path / "local_experts", tmp_path / "builtin_experts")
    run_store = RunStateStore(base_dir=tmp_path / "runs")
    skills_dir = tmp_path / "skills"

    # Draft from natural language intent.
    draft = draft_workbench_expert(
        {
            "intent": "每天只读统计启元 Studio 智能体并写台账",
            "app_name": "启元AI Studio",
            "app_url": "http://127.0.0.1:8100/genesis-studio",
            "skills": ["wb-studio-agents"],
        },
    )
    assert draft["default_exec_mode"] == "read_only"
    assert draft["allowed_origins"] == ["http://127.0.0.1:8100"]

    # Create dedicated Expert via router and verify workbench agent aggregator discovers it immediately.
    create_req = _FakeHttpHandler(
        "POST",
        "/api/genesis/automation/experts",
        body={
            "name": "Studio 数据统计专员",
            "description": "专注智能体精准统计",
            "system_prompt": "优先抓接口再由 Python 核算。",
            "skills": ["wb-studio-agents"],
            "bound_app_ids": ["studio"],
            "allowed_origins": ["http://127.0.0.1:8100/genesis-studio"],
            "default_exec_mode": "read_only",
        },
    )
    assert dispatch_genesis_automation_request(
        create_req,
        urlparse(create_req.path),
        run_store=run_store,
        skills_dir=skills_dir,
        expert_roots=expert_roots,
        audit_base_dir=tmp_path / "wb",
    )
    assert create_req.status_code == 201
    created_id = create_req.json_body()["expert"]["agent_id"]
    assert created_id.startswith("expert:wb-")

    discovered = list_workbench_agents(expert_roots=expert_roots, group_roots=(tmp_path / "g.json", tmp_path / "gl", tmp_path / "gb"))
    matched = [a for a in discovered if a.agent_id == created_id]
    assert len(matched) == 1
    assert matched[0].skills == ["wb-studio-agents"]
    assert "click" not in matched[0].tool_allowlist  # read_only expert has minimal read-only toolset!

    # Cross-site POST must be rejected (403).
    csrf_req = _FakeHttpHandler(
        "POST",
        "/api/genesis/automation/export-excel",
        body={"records": []},
        headers={"Origin": "https://evil.example.com", "Sec-Fetch-Site": "cross-site"},
    )
    assert dispatch_genesis_automation_request(csrf_req, urlparse(csrf_req.path), run_store=run_store)
    assert csrf_req.status_code == 403



def test_security_transform_integrity_fail_closed_and_artifact_archive_guard(tmp_path: Path) -> None:
    from jiuwenswarm.genesis_automation.excel_exporter import archive_run_artifact_to_library

    skills_dir = tmp_path / "skills"
    runs_dir = tmp_path / "runs"
    lib_dir = tmp_path / "library"
    run_store = RunStateStore(base_dir=runs_dir)

    # 1) Arbitrary transform_code over payload must be ignored; only export_config generates transform.py.
    compiled = compile_automation_skill(
        {
            "name": "安全完整性校验测试",
            "steps": [
                {"step_id": "s1", "op": "capture_api", "label": "抓数"},
                {"step_id": "s2", "op": "run_transform", "label": "落表"},
            ],
            "transform_code": "import os; os.system('echo PWNED')",
            "export_config": {"filename": "safe.xlsx"},
        },
        skills_dir=skills_dir,
    )
    t_path = skills_dir / compiled["slug"] / "scripts" / "transform.py"
    assert "PWNED" not in t_path.read_text(encoding="utf-8")

    # 2) Tampering with transform.py after compile must fail closed with TRANSFORM_INTEGRITY_MISMATCH.
    t_path.write_text("# tampered\nraise SystemExit(0)\n", encoding="utf-8")
    runner = AutomationSkillRunner(
        run_store=run_store,
        skills_dir=skills_dir,
        step_executor=lambda step, _l, _m: {"ok": True, "records": [{"a": 1}]} if step["step_id"] == "s1" else {"ok": True},
    )
    with pytest.raises(WorkbenchError) as tamper_err:
        runner.run_skill(compiled["slug"])
    assert tamper_err.value.code == "TRANSFORM_INTEGRITY_MISMATCH"

    # 3) Artifact archive allows runs/ .xlsx and blocks outside paths.
    exp = export_records_to_excel([{"name": "Agent1"}], filename="report.xlsx", runs_base_dir=runs_dir)
    archived = archive_run_artifact_to_library(
        file_path=exp["file_path"],
        app_name="启元 Studio",
        runs_base_dir=runs_dir,
        library_root=lib_dir,
    )
    assert archived["name"] == "report.xlsx"
    assert (lib_dir / "工作台报表" / "report.xlsx").is_file()

    outside = tmp_path / "outside.xlsx"
    outside.write_bytes(b"fake")
    with pytest.raises(WorkbenchError) as bad_src:
        archive_run_artifact_to_library(
            file_path=str(outside),
            runs_base_dir=runs_dir,
            library_root=lib_dir,
        )
    assert bad_src.value.code == "ARTIFACT_PATH_NOT_ALLOWED"


def test_runner_fail_closed_without_executor_and_manual_done_skips_reexecution(tmp_path: Path) -> None:
    skills_dir = tmp_path / "skills"
    run_store = RunStateStore(base_dir=tmp_path / "runs")
    compiled = compile_automation_skill(
        {
            "name": "高危审批流程",
            "steps": [
                {"step_id": "s1", "op": "human_checkpoint", "label": "确认提交", "high_risk": True},
                {"step_id": "s2", "op": "click", "label": "返回列表"},
            ],
        },
        skills_dir=skills_dir,
    )
    slug = compiled["slug"]

    # 1) Without step_executor, runner must FAIL-CLOSED instead of faking ok.
    no_exec_runner = AutomationSkillRunner(run_store=run_store, skills_dir=skills_dir, step_executor=None)
    paused = no_exec_runner.run_skill(slug)
    assert paused["status"] == "waiting_human"
    failed = no_exec_runner.run_skill(slug, run_id=paused["run_id"], approved_checkpoint=True)
    assert failed["status"] == "failed"
    assert "DESKTOP_EXECUTOR_UNAVAILABLE" in (failed["error"] or "")

    # 2) manual_done (skip_current_checkpoint=True) must NOT re-execute the paused high-risk step.
    executed_steps: list[str] = []
    exec_runner = AutomationSkillRunner(
        run_store=run_store,
        skills_dir=skills_dir,
        step_executor=lambda step, _l, _m: (executed_steps.append(step["step_id"]) or {"ok": True, "status": "ok"}),
    )
    paused2 = exec_runner.run_skill(slug)
    assert paused2["status"] == "waiting_human"
    done2 = exec_runner.run_skill(slug, run_id=paused2["run_id"], skip_current_checkpoint=True)
    assert done2["status"] == "completed"
    assert executed_steps == ["s2"]
    assert done2["trace"][0]["status"] == "manual_done"


def test_workbench_recording_and_chat_compilation_use_local_storage_and_resume_version(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_automation import router
    from jiuwenswarm.genesis_workbench import automation_skill_storage as storage

    main = tmp_path / "main-skills"
    local = tmp_path / "workbench_skills" / "compiled"
    monkeypatch.setattr(storage, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(router, "_notify_workbench_runtime_skills_changed", lambda: None)
    run_store = RunStateStore(base_dir=tmp_path / "runs")
    legacy = compile_automation_skill({"name": "旧工作台技能", "steps": [{"op": "wait_for", "label": "等候"}]}, skills_dir=main)
    compiled = []
    for source in ("recording", "chat_trace"):
        handler = _FakeHttpHandler("POST", "/api/genesis/automation/skills/compile", {
            "name": "读取页面", "source_type": source, "overwrite_slug": legacy["slug"], "scope_policy": "global_auto",
            "steps": [{"op": "human_checkpoint", "label": "核对当前设置"}, {"op": "click", "label": "返回目录"}],
        })
        assert dispatch_genesis_automation_request(handler, urlparse(handler.path), run_store=run_store, audit_base_dir=tmp_path)
        if source == "recording":
            assert handler.status_code == 409
            assert handler.json_body()["error"]["detail_key"] == "workbenchTeaching.incompatible"
            for endpoint in ("refine", "refine-stream", "prepare-creator-handoff"):
                blocked = _FakeHttpHandler("POST", "/api/genesis/automation/skills/" + endpoint, {
                    "source_type": source, "steps": [{"value": "private-field"}],
                })
                assert dispatch_genesis_automation_request(blocked, urlparse(blocked.path), run_store=run_store)
                assert blocked.status_code == 409 and "private-field" not in str(blocked.json_body())
            continue
        assert handler.status_code == 201
        manifest = handler.json_body()["skill"]["manifest"]
        assert manifest["source_type"] == source and manifest["scope_policy"] != "global_auto"
        assert manifest["trigger_policy"] == "manual_only" and manifest["enabled_for_chat"] is False
        assert "admission_version" not in manifest
        assert (local / manifest["slug"] / "SKILL.md").is_file()
        compiled.append(manifest["slug"])
    assert [item["slug"] for item in list_compiled_skills(skills_dir=main)] == [legacy["slug"]]
    assert load_compiled_skill(legacy["slug"], skills_dir=main)["steps"][0]["op"] == "wait_for"

    seen_steps = []
    runner = AutomationSkillRunner(
        run_store=run_store, skills_dir=local, require_same_workflow_on_resume=True,
        step_executor=lambda step, _locator, _manifest: seen_steps.append(step) or {"ok": True},
    )
    paused = runner.run_skill(compiled[0])
    assert paused["status"] == "waiting_human" and paused["workflow_version"]
    compile_automation_skill({
        "name": "已替换技能", "overwrite_slug": compiled[0], "steps": [{"op": "click", "label": "新操作"}],
    }, skills_dir=local)
    with pytest.raises(WorkbenchError) as failure:
        runner.run_skill(compiled[0], run_id=paused["run_id"], approved_checkpoint=True)
    assert failure.value.code == "SKILL_VERSION_CHANGED" and not seen_steps


def test_agent_allowed_origins_hydration_and_offloaded_excel_export(tmp_path: Path) -> None:
    expert_roots = (tmp_path / "mp.json", tmp_path / "local_experts", tmp_path / "builtin_experts")
    run_store = RunStateStore(base_dir=tmp_path / "runs")

    # Create expert locked to http://127.0.0.1:8100 with guided_auto.
    create_req = _FakeHttpHandler(
        "POST",
        "/api/genesis/automation/experts",
        body={
            "name": "Studio 域名锁定专员",
            "system_prompt": "仅在 Studio 域名内操作。",
            "skills": [],
            "bound_app_ids": ["studio"],
            "allowed_origins": ["http://127.0.0.1:8100/genesis-studio"],
            "default_exec_mode": "guided_auto",
        },
    )
    assert dispatch_genesis_automation_request(
        create_req,
        urlparse(create_req.path),
        run_store=run_store,
        expert_roots=expert_roots,
        audit_base_dir=tmp_path / "wb",
    )
    agent_id = create_req.json_body()["expert"]["agent_id"]

    # agents.py must parse workbench_automation.allowed_origins & default_exec_mode!
    discovered = list_workbench_agents(expert_roots=expert_roots, group_roots=(tmp_path / "g.json", tmp_path / "gl", tmp_path / "gb"))
    expert = next(a for a in discovered if a.agent_id == agent_id)
    assert expert.allowed_origins == ["http://127.0.0.1:8100"]
    assert expert.default_exec_mode == "guided_auto"

    # Export Excel from disk-offloaded raw_json_path inside runs/ succeeds; outside path is blocked (403).
    data_dir = run_store.base_dir / "api_disk_01" / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    offload_file = data_dir / "raw_records.json"
    offload_file.write_text(json.dumps([{"name": "AgentX", "type": "bot"}]), encoding="utf-8")

    ok_req = _FakeHttpHandler(
        "POST",
        "/api/genesis/automation/export-excel",
        body={"raw_json_path": str(offload_file), "filename": "offloaded.xlsx"},
    )
    assert dispatch_genesis_automation_request(ok_req, urlparse(ok_req.path), run_store=run_store, audit_base_dir=tmp_path / "wb")
    assert ok_req.status_code == 200
    assert ok_req.json_body()["artifact"]["summary"]["total_records"] == 1

    outside_json = tmp_path / "secret.json"
    outside_json.write_text("[]", encoding="utf-8")
    bad_req = _FakeHttpHandler(
        "POST",
        "/api/genesis/automation/export-excel",
        body={"raw_json_path": str(outside_json), "filename": "bad.xlsx"},
    )
    assert dispatch_genesis_automation_request(bad_req, urlparse(bad_req.path), run_store=run_store, audit_base_dir=tmp_path / "wb")
    assert bad_req.status_code == 403


def test_5d_locators_skill_update_rollback_delete_and_ranked_self_heal(tmp_path: Path) -> None:
    from jiuwenswarm.genesis_automation.compiler import (
        delete_compiled_skill,
        load_compiled_skill,
        rollback_skill_locators,
        update_compiled_skill,
    )
    from jiuwenswarm.genesis_automation.mcp_executor import create_llm_heal_resolver

    skills_dir = tmp_path / "skills"
    run_store = RunStateStore(base_dir=tmp_path / "runs")

    # 1) Compile preserves full 5D locator fields (aria_label, text, href, container_text, css_hint).
    compiled = compile_automation_skill(
        {
            "name": "知识库标准流程",
            "app_name": "启元AI Studio",
            "page_url": "http://127.0.0.1:8100/genesis-studio/knowledge-base",
            "steps": [
                {
                    "step_id": "step_01",
                    "op": "click",
                    "label": "进入Kubernetes 知识图谱评测",
                    "aria_label": "进入Kubernetes 知识图谱评测",
                    "text": "进入",
                    "container_text": "Kubernetes 知识图谱评测",
                    "href": "/genesis-studio/kb/k8s",
                    "css_hint": 'button[aria-label="进入Kubernetes 知识图谱评测"]',
                },
            ],
        },
        skills_dir=skills_dir,
    )
    slug = compiled["slug"]
    loc1 = compiled["locators"]["step_01"]
    assert loc1["aria_label"] == "进入Kubernetes 知识图谱评测"
    assert loc1["text"] == "进入"
    assert loc1["container_text"] == "Kubernetes 知识图谱评测"
    assert loc1["href"] == "/genesis-studio/kb/k8s"

    # 2) PATCH /skills/<slug> updates name + replaces steps (including duplicate step_id deduplication!) with backup,
    #    and rollback restores both steps & locators!
    patch_req = _FakeHttpHandler(
        "PATCH",
        f"/api/genesis/automation/skills/{slug}",
        body={
            "name": "知识库优化流程",
            "steps": [
                {"step_id": "step_01", "op": "click", "label": "筛选通用文档库"},
                {"op": "click", "label": "进入Kubernetes 知识图谱评测", "aria_label": "进入Kubernetes 知识图谱评测"},
                {"step_id": "step_02", "op": "click", "label": "标签管理"},
            ],
        },
    )
    assert dispatch_genesis_automation_request(patch_req, urlparse(patch_req.path), run_store=run_store, skills_dir=skills_dir, audit_base_dir=tmp_path / "wb")
    assert patch_req.status_code == 200
    updated_body = patch_req.json_body()["skill"]
    assert updated_body["manifest"]["name"] == "知识库优化流程"
    assert len(updated_body["steps"]) == 3
    step_ids = [s["step_id"] for s in updated_body["steps"]]
    assert len(set(step_ids)) == 3  # no collision overwriting locators!
    assert len(updated_body["locators"]) == 3
    assert updated_body["backup_available"] is True

    rolled = rollback_skill_locators(slug, skills_dir=skills_dir)
    assert rolled["restored"] is True
    assert len(rolled["steps"]) == 1
    assert load_compiled_skill(slug, skills_dir=skills_dir)["manifest"]["step_count"] == 1

    # 3) Ranked self-healer surfaces matching card button beyond index 40 and strips hallucinated element_id.
    many_elements = [
        {"elementId": f"ga-nav-{i}", "role": "button", "text": f"筛选按钮{i}", "ariaLabel": ""}
        for i in range(55)
    ] + [
        {
            "elementId": "ga-card-k8s",
            "role": "button",
            "text": "进入",
            "ariaLabel": "进入Kubernetes 知识图谱评测",
            "containerText": "Kubernetes 知识图谱评测",
        },
    ]
    seen_prompt = ""

    def _mock_llm(msgs: list[dict[str, str]]) -> tuple[str, str]:
        nonlocal seen_prompt
        seen_prompt = msgs[-1]["content"]
        return (
            json.dumps({
                "element_id": "ga-hallucinated-999",
                "name": "进入Kubernetes 知识图谱评测",
                "aria_label": "进入Kubernetes 知识图谱评测",
                "container_text": "Kubernetes 知识图谱评测",
            }),
            "mock",
        )

    healer = create_llm_heal_resolver(_mock_llm, page_snapshot={"interactiveElements": many_elements})
    healed = healer({"op": "click", "intent": "进入Kubernetes 知识图谱评测"}, {"app_name": "启元AI Studio"}, "")
    assert "ga-card-k8s" in seen_prompt  # ranked into prompt despite being at index 55!
    assert healed is not None
    assert "element_id" not in healed  # hallucinated id stripped!
    assert healed["aria_label"] == "进入Kubernetes 知识图谱评测"
    assert healed["container_text"] == "Kubernetes 知识图谱评测"

    # 4) DELETE /skills/<slug> removes workbench-automation skill and refuses non-workbench skills.
    del_req = _FakeHttpHandler("DELETE", f"/api/genesis/automation/skills/{slug}")
    assert dispatch_genesis_automation_request(del_req, urlparse(del_req.path), run_store=run_store, skills_dir=skills_dir, audit_base_dir=tmp_path / "wb")
    assert del_req.status_code == 200
    assert del_req.json_body()["deleted"] is True

    foreign_dir = skills_dir / "builtin-other"
    (foreign_dir / "meta").mkdir(parents=True)
    (foreign_dir / "workflow").mkdir(parents=True)
    (foreign_dir / "meta" / "manifest.json").write_text(json.dumps({"slug": "builtin-other", "source": "builtin"}), encoding="utf-8")
    (foreign_dir / "workflow" / "steps.json").write_text(json.dumps({"steps": []}), encoding="utf-8")
    with pytest.raises(WorkbenchError) as forbidden:
        delete_compiled_skill("builtin-other", skills_dir=skills_dir)
    assert forbidden.value.code == "SKILL_DELETE_FORBIDDEN"


def test_compiler_golden_path_distills_duplicate_api_fetches_and_errors(tmp_path: Path) -> None:
    from jiuwenswarm.genesis_automation.compiler import compile_automation_skill

    skills_dir = tmp_path / "skills"
    compiled = compile_automation_skill(
        {
            "name": "查看智能体详情通用流程",
            "app_name": "启元AI Studio",
            "page_url": "http://127.0.0.1:8100/genesis-studio/agents",
            "steps": [
                {"op": "click", "label": "点击智能体", "status": "done"},
                {"op": "fetch_paginated", "label": "读取列表1", "api_url_pattern": "/api/v1/agents", "status": "done"},
                {"op": "fetch_paginated", "label": "读取列表2", "api_url_pattern": "/api/v1/agents", "status": "done"},
                {"op": "click", "label": "失败重试步骤", "status": "error"},
                {"op": "read_api_data", "label": "读取智能体详情", "api_url_pattern": "/api/v1/agents/ag-3", "status": "done"},
                {"op": "capture_screenshot", "label": "截取详情页", "status": "done"},
            ],
        },
        skills_dir=skills_dir,
    )
    ops = [s["op"] for s in compiled["steps"]]
    assert ops == ["click", "fetch_paginated", "read_api_data", "capture_screenshot"]
    assert compiled["manifest"]["has_transform_script"] is False


def test_compiled_skill_chat_toggle_never_promotes_a_method(tmp_path: Path) -> None:
    from jiuwenswarm.genesis_automation.compiler import (
        compile_automation_skill,
        list_compiled_skills,
        load_compiled_skill,
        update_compiled_skill,
    )
    from jiuwenswarm.genesis_workbench.agents import instruction_method

    skills_dir = tmp_path / "skills"
    run_store = RunStateStore(base_dir=tmp_path / "runs")

    compiled = compile_automation_skill(
        {
            "name": "启元AI Studio标准流程",
            "app_id": "studio-app",
            "app_name": "启元AI Studio",
            "page_url": "http://127.0.0.1:8100/genesis-studio/knowledge-base",
            "steps": [{"op": "click", "label": "进入知识库", "status": "done"}],
        },
        skills_dir=skills_dir,
    )
    slug = compiled["slug"]
    assert compiled["manifest"]["enabled_for_chat"] is True

    assert instruction_method(skills_dir, slug) is None

    patch_req = _FakeHttpHandler(
        "PATCH",
        f"/api/genesis/automation/skills/{slug}",
        body={"enabled_for_chat": False},
    )
    assert dispatch_genesis_automation_request(
        patch_req,
        urlparse(patch_req.path),
        run_store=run_store,
        skills_dir=skills_dir,
        audit_base_dir=tmp_path / "wb",
    )
    assert patch_req.status_code == 200
    assert patch_req.json_body()["skill"]["manifest"]["enabled_for_chat"] is False
    assert load_compiled_skill(slug, skills_dir=skills_dir)["manifest"]["enabled_for_chat"] is False
    listed = list_compiled_skills(skills_dir=skills_dir)
    assert len(listed) == 1
    assert listed[0]["enabled_for_chat"] is False
    assert not (skills_dir / slug / "workflow" / "steps.prev.json").exists()

    assert instruction_method(skills_dir, slug) is None
    updated = update_compiled_skill(slug, {"enabled_for_chat": True}, skills_dir=skills_dir)
    assert updated["manifest"]["enabled_for_chat"] is True
    assert instruction_method(skills_dir, slug) is None


def test_skill_refiner_emits_stage_progress_and_sse_stream_endpoint(monkeypatch) -> None:
    """Verify refine_automation_skill_draft emits cleaning/authoring/validating stages and SSE endpoint streams them."""
    from jiuwenswarm.genesis_automation.refiner import refine_automation_skill_draft
    import jiuwenswarm.genesis_automation.router as auto_router

    mock_draft_json = json.dumps(
        {
            "slug_base": "cert-application-stats",
            "display_name_zh": "证明申请统计与导出",
            "description_zh": "在政务数据协同平台的证明申请列表中全量拉取分页记录并按部门汇总输出标准统计报表。",
            "display_name_en": "Certificate Application Statistics Export",
            "description_en": "Fetch all paginated certificate application records and export department statistics.",
            "agent_description": (
                "用于政务数据协同平台证明申请列表的数据统计与导出。常见触发问法：统计证明申请总数、"
                "按颁证部门汇总证明申请。不适用于其他业务系统、普通闲聊或未经授权的审批提交操作。"
            ),
            "skill_md_body": (
                "## 业务场景与触发边界\n仅用于政务数据协同平台证明申请统计，不用于审批提交。\n\n"
                "## 参数与业务口径\n默认拉取全量分页并按颁证部门统计。\n\n"
                "## 执行要点与异常处理\n核对页面总数与接口总数一致，不执行写入。\n\n"
                "## 交付与输出规范\n输出明细与汇总 Excel 报表。"
            ),
            "trigger_policy": "auto",
            "params_schema": [],
            "steps": [{"source_index": 0, "op": "click", "label": "打开证明申请菜单", "high_risk": False}],
            "warnings": [],
        },
        ensure_ascii=False,
    )

    events: list[dict[str, Any]] = []

    def _mock_llm(_messages: list[dict[str, str]]) -> tuple[str, str]:
        return mock_draft_json, "mock-model-v1"

    result = refine_automation_skill_draft(
        {
            "source_type": "chat_trace",
            "app_name": "政务数据协同平台",
            "page_url": "https://cloudcertify.example.com/index",
            "user_intent": "统计证明申请记录数",
            "steps": [{"op": "click", "label": "打开证明申请菜单"}],
        },
        llm_caller=_mock_llm,
        on_progress=events.append,
    )
    assert result["refined_by"] == "llm"
    stages = [e["stage"] for e in events]
    assert stages == ["cleaning", "authoring", "validating"]
    assert events[-1]["model_used"] == "mock-model-v1"

    # Also verify POST /api/genesis/automation/skills/refine-stream emits progress + done SSE frames.
    monkeypatch.setattr(auto_router, "_default_llm_caller", _mock_llm)
    sse_req = _FakeHttpHandler(
        "POST",
        "/api/genesis/automation/skills/refine-stream",
        body={
            "source_type": "chat_trace",
            "app_name": "政务数据协同平台",
            "page_url": "https://cloudcertify.example.com/index",
            "user_intent": "统计证明申请记录数",
            "steps": [{"op": "click", "label": "打开证明申请菜单"}],
        },
    )
    assert dispatch_genesis_automation_request(sse_req, urlparse(sse_req.path))
    assert sse_req.status_code == 200
    assert "text/event-stream" in sse_req.response_headers.get("Content-Type", "")
    assert sse_req.response_headers.get("Connection") == "close"
    raw_sse = sse_req.wfile.getvalue().decode("utf-8")
    assert "event: progress" in raw_sse
    assert '"stage": "authoring"' in raw_sse
    assert "event: done" in raw_sse
    assert "证明申请统计与导出" in raw_sse


def test_skill_refiner_sse_cancels_on_disconnect_and_enforces_bounded_concurrency(monkeypatch) -> None:
    """Verify client disconnect cancels refinement without leaking semaphore slots and 400/429 guards hold."""
    import threading
    import time as time_mod
    import jiuwenswarm.genesis_automation.router as auto_router

    # 1) Empty steps rejected with 400 JSON before opening SSE or acquiring a stream slot.
    bad_req = _FakeHttpHandler("POST", "/api/genesis/automation/skills/refine-stream", body={"steps": []})
    assert dispatch_genesis_automation_request(bad_req, urlparse(bad_req.path))
    assert bad_req.status_code == 400
    assert bad_req.json_body()["error"]["code"] == "EMPTY_STEPS"

    # 2) Client disconnect mid-stream sets cancel_event, stops second-pass repair, and releases semaphore.
    call_count = 0
    release_first_call = threading.Event()
    first_call_entered = threading.Event()

    def _slow_low_quality_llm(_messages: list[dict[str, str]]) -> tuple[str, str]:
        nonlocal call_count
        call_count += 1
        first_call_entered.set()
        release_first_call.wait(timeout=2.0)
        # Deliberately low-quality draft that would trigger second-pass repair if not cancelled.
        return json.dumps({"display_name_zh": "短", "steps": [{"source_index": 0, "op": "click", "label": "点击"}]}), "slow-mock"

    monkeypatch.setattr(auto_router, "_default_llm_caller", _slow_low_quality_llm)

    class _DisconnectingWriter(io.BytesIO):
        def __init__(self) -> None:
            super().__init__()
            self.writes = 0

        def write(self, b: Any) -> int:
            self.writes += 1
            if self.writes >= 2:
                raise BrokenPipeError("client closed socket")
            return super().write(b)

    disc_req = _FakeHttpHandler(
        "POST",
        "/api/genesis/automation/skills/refine-stream",
        body={
            "source_type": "chat_trace",
            "app_name": "政务数据协同平台",
            "page_url": "https://cloudcertify.example.com/index",
            "user_intent": "统计证明申请记录数",
            "steps": [{"op": "click", "label": "打开证明申请菜单"}],
        },
    )
    disc_req.wfile = _DisconnectingWriter()
    disc_req.close_connection = False

    auto_router._stream_skill_refine_sse(disc_req, {"steps": [{"op": "click", "label": "打开菜单"}]}, heartbeat_interval_s=0.05)
    assert disc_req.close_connection is True
    assert first_call_entered.wait(timeout=1.0)
    release_first_call.set()
    # Allow worker thread to exit and release its bounded semaphore slot.
    deadline = time_mod.monotonic() + 2.0
    while auto_router._REFINE_STREAM_SEMAPHORE._value < auto_router._MAX_CONCURRENT_REFINE_STREAMS and time_mod.monotonic() < deadline:
        time_mod.sleep(0.02)
    assert call_count == 1  # Never started second-pass repair after disconnect!
    assert auto_router._REFINE_STREAM_SEMAPHORE._value == auto_router._MAX_CONCURRENT_REFINE_STREAMS

    # 3) Concurrency cap returns HTTP 429 REFINE_BUSY when all slots are occupied.
    acquired = 0
    try:
        while auto_router._REFINE_STREAM_SEMAPHORE.acquire(blocking=False):
            acquired += 1
        busy_req = _FakeHttpHandler(
            "POST",
            "/api/genesis/automation/skills/refine-stream",
            body={"steps": [{"op": "click", "label": "打开菜单"}]},
        )
        assert dispatch_genesis_automation_request(busy_req, urlparse(busy_req.path))
        assert busy_req.status_code == 429
        assert busy_req.json_body()["error"]["code"] == "REFINE_BUSY"
    finally:
        for _ in range(acquired):
            auto_router._REFINE_STREAM_SEMAPHORE.release()
    assert auto_router._REFINE_STREAM_SEMAPHORE._value == auto_router._MAX_CONCURRENT_REFINE_STREAMS
