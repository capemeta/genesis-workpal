"""End-to-end tests for observed recurring task blueprints (fast 0-LLM replay, drift self-heal, and isolation)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

from docx import Document
from fastapi import FastAPI
import httpx
import pytest

from jiuwenswarm.genesis_workbench import history_store, runtime_bridge
from jiuwenswarm.genesis_workbench.agents import WorkbenchAgentOption
from jiuwenswarm.genesis_workbench.observed_recipes import (
    ObservedRecipeStore,
    SaveObservedRecipeRequest,
)

APP = "cloudcertify"
TAB_A = "tab_" + "c" * 32
ORIGIN = "https://cloudcertify.remoteinquest.com:8443"
API = "/api/v1/genesis/workbench"


def _parse_sse_frames(body: str) -> list[tuple[str, dict]]:
    frames: list[tuple[str, dict]] = []
    event = ""
    data_lines: list[str] = []
    for line in body.splitlines():
        if line.startswith("event:"):
            event = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data_lines.append(line.split(":", 1)[1].strip())
        elif not line.strip() and event:
            payload = json.loads("\n".join(data_lines)) if data_lines else {}
            frames.append((event, payload))
            event = ""
            data_lines = []
    if event:
        payload = json.loads("\n".join(data_lines)) if data_lines else {}
        frames.append((event, payload))
    return frames


def _setup_runtime(tmp_path: Path, monkeypatch, *, owner_box: dict[str, str]):
    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "_active_owner_key", lambda: owner_box["owner"])
    monkeypatch.setattr(runtime_bridge, "is_enterprise", lambda: False)
    monkeypatch.setattr(runtime_bridge, "_resolve_read_targets", lambda *_: {APP: [ORIGIN]})
    monkeypatch.setattr(runtime_bridge, "_list_catalog_apps", lambda *_: ([], {}, {}))
    monkeypatch.setattr(runtime_bridge, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(
        runtime_bridge,
        "resolve_workbench_agent",
        lambda _: WorkbenchAgentOption(agent_id="default-general", name="通用 AI 助手", kind="default"),
    )
    bridge = runtime_bridge.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "_BRIDGE_SINGLETON", bridge)
    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)
    return bridge, app


async def _bind(client: httpx.AsyncClient, session_id: str, mode: str = "guided_auto") -> dict:
    ctx = {
        "wb_session_id": session_id,
        "request_id": session_id,
        "app_id": APP,
        "context_tab_id": TAB_A,
        "agent_id": "default-general",
        "mode": mode,
    }
    resp = await client.post(API + "/sessions", json=ctx)
    assert resp.status_code == 200, resp.text
    return {**ctx, "session_instance_id": resp.json()["session_instance_id"]}


async def test_observed_recipe_save_zero_llm_fast_replay_and_drift_self_heal(
    tmp_path: Path, monkeypatch, caplog,
):
    """Full lifecycle:
    1. First exploratory turn emits desensitized `recipe_candidate` on clean observed delivery.
    2. User saves it via POST /observed-recipes and lists it via GET /observed-recipes.
    3. Fast replay in a fresh session executes with ZERO LLM calls (navigates menu -> verifies live API ->
       collects -> computes -> delivers Word report as honest 'observed') and increments run_count.
    4. When the system renames a field (schema drift), fast replay detects missing field, automatically
       self-heals via bind_data_intent, delivers report, and returns an update candidate (`replace_recipe_id`).
    5. Updating in-place preserves `recipe_id` and `run_count`; DELETE removes it cleanly.
    """
    owner_box = {"owner": "operator-recipe-1"}
    bridge, app = _setup_runtime(tmp_path, monkeypatch, owner_box=owner_box)
    prompt = (
        "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数，"
        "并且颁证部门统计、状态这两个维度统计，然后生成一份包含统计图表的word文档报告"
    )

    state = {
        "llm_calls": 0,
        "on_target": False,
        "drifted": False,
        "list_apis_args": [],
    }

    staged_plan = {
        "route": "staged_data",
        "full_scope": True,
        "navigation": {"menu_path": ["云证明工作台", "证明申请"], "target_hint": "证明申请"},
        "deferred_goals": [
            {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric_kind": "count"},
            {"quote": "颁证部门统计", "kind": "metric", "metric_kind": "count", "group_hint": "颁证部门"},
            {"quote": "状态这两个维度统计", "kind": "metric", "metric_kind": "count", "group_hint": "状态"},
            {"quote": "包含统计图表", "kind": "chart"},
            {"quote": "word文档报告", "kind": "docx"},
        ],
    }

    def _bound_for(dept_col: str) -> dict:
        return {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_cert_live", "items_path": "rows", "all_pages": True}],
            "goals": [
                {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": dept_col}},
                {"quote": "状态这两个维度统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
                {"quote": "包含统计图表", "kind": "chart"},
                {"quote": "word文档报告", "kind": "docx"},
            ],
        }

    async def invoke(messages, max_tokens, temperature):
        state["llm_calls"] += 1
        payload = json.loads(messages[1]["content"])
        if "staged_plan" in payload:
            # When self-healing from drift, match the quotes generated by build_staged_fallback_from_recipe
            if state["drifted"]:
                return SimpleNamespace(content=json.dumps({
                    "route": "data",
                    "full_scope": True,
                    "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_cert_live", "items_path": "rows", "all_pages": True}],
                    "goals": [
                        {"quote": "统计指标1", "kind": "metric", "metric": {"metric": "count"}},
                        {"quote": "按颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "org.issuingDept"}},
                        {"quote": "按状态统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
                        {"quote": "生成chart", "kind": "chart"},
                        {"quote": "生成docx", "kind": "docx"},
                    ],
                }, ensure_ascii=False))
            return SimpleNamespace(content=json.dumps(_bound_for("certification.dept.deptName"), ensure_ascii=False))
        if "proposal" in payload:
            return SimpleNamespace(content=json.dumps({"faithful": True, "safe_answer": True}))
        return SimpleNamespace(content=json.dumps(staged_plan, ensure_ascii=False))

    def _current_records() -> list[dict]:
        if state["drifted"]:
            return [
                {"id": 1, "org": {"issuingDept": "行政审批局"}, "status": 2},
                {"id": 2, "org": {"issuingDept": "行政审批局"}, "status": 4},
                {"id": 3, "org": {"issuingDept": "自然资源局"}, "status": 2},
            ]
        return [
            {"id": 1, "certification": {"dept": {"deptName": "行政审批局"}}, "status": 2},
            {"id": 2, "certification": {"dept": {"deptName": "行政审批局"}}, "status": 4},
            {"id": 3, "certification": {"dept": {"deptName": "自然资源局"}}, "status": 2},
        ]

    async def fake_read(tool_name: str, args: dict):
        if tool_name == "workbench_list_visible_links":
            return True, json.dumps({"links": []})
        if tool_name == "workbench_nav_scan":
            return True, json.dumps({
                "generation": 1,
                "candidates": [{
                    "id": "main:1", "label": "证明申请", "kind": "link", "visible": True,
                    "path": ["云证明工作台"], "href_path": "/staging/proofApply", "frame": "main", "region": "sidebar",
                    "unsafe": False,
                }],
                "stats": {"nav_binding_version": 1, "candidates": 1, "visible": 1, "collapsed": 0, "clusters": 1, "frames": 1},
            }, ensure_ascii=False)
        if tool_name == "workbench_nav_act":
            state["on_target"] = True
            return True, json.dumps({
                "action_id": "fixture-action", "ok": True, "via": "click", "url": ORIGIN + "/staging/proofApply", "nav_start_seq": 1,
                "effect": {"url_changed": True},
            })
        if tool_name == "workbench_nav_verify":
            return True, json.dumps({"action_id": "fixture-action", "signals": [{"name": "url_match", "strength": "strong"}], "contradictions": []})
        if tool_name == "workbench_page_profile":
            if not state["on_target"]:
                return True, json.dumps({
                    "url": ORIGIN + "/index",
                    "title": "首页",
                    "tables": [],
                    "apis": [],
                })
            dept_key = "org.issuingDept" if state["drifted"] else "certification.dept.deptName"
            return True, json.dumps({
                "url": ORIGIN + "/staging/proofApply",
                "title": "证明申请",
                "tables": [{"table_index": 1, "headers": ["颁证部门", "状态"], "row_count": 3}],
                "enum_dictionaries": [
                    {"source": "api_dict", "name": "proof_status", "map": {"2": "已回执", "4": "已超时"}},
                ],
                "apis": [{
                    "reqId": "req_cert_live",
                    "method": "GET",
                    "urlPath": "/api/cert/apply/list?pageNum=1&pageSize=10",
                    "itemsPath": "rows",
                    "itemCount": 3,
                    "totalCount": 3,
                    "sampleKeys": ["id", dept_key, "status"],
                    "populatedKeyCount": 3,
                    "tableAlignment": {
                        "matchedColumns": 2,
                        "totalTableColumns": 2,
                        "tableIndex": 1,
                        "columns": [
                            {"header": "颁证部门", "field": dept_key, "match": "exact_value", "score": 1.0},
                            {"header": "状态", "field": "status", "match": "partition_match", "score": 1.0},
                        ],
                    },
                }],
            })
        if tool_name == "workbench_list_apis":
            state["list_apis_args"].append(dict(args))
            if not state["on_target"]:
                return True, json.dumps({"seq": 1, "apis": []})
            dept_key = "org.issuingDept" if state["drifted"] else "certification.dept.deptName"
            return True, json.dumps({
                "seq": 5,
                "apis": [{
                    "reqId": "req_cert_live",
                    "method": "GET",
                    "urlPath": "/api/cert/apply/list?pageNum=1&pageSize=10",
                    "itemsPath": "rows",
                    "itemCount": 3,
                    "totalCount": 3,
                    "sampleKeys": ["id", dept_key, "status"],
                }],
            })
        if tool_name == "workbench_capture_api":
            return True, json.dumps({
                "ok": True,
                "source_url": ORIGIN + "/api/cert/apply/list?pageNum=1&pageSize=10",
                "pages_fetched": 1,
                "total_count": 3,
                "records": _current_records(),
                "coverage": {
                    "channel": "api_capture",
                    "status": "unknown",
                    "traversal": "exhausted",
                    "captured_pages": 1,
                    "captured_rows": 3,
                    "expected_rows": 3,
                    "passes": 1,
                    "consistency": "unchecked",
                    "issues": ["COLLECTION_KEY_REQUIRED", "COLLECTION_SCOPE_REQUIRED"],
                    "reason": "COLLECTION_KEY_REQUIRED",
                },
            })
        raise AssertionError(f"Unexpected browser tool: {tool_name}")

    async def fake_build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=invoke)
        collector.browser_snapshot_available = True
        collector.read_registered_browser = fake_read
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as http:
        # 1. Exploratory turn produces a desensitized recipe_candidate
        ctx1 = await _bind(http, "wb_recipe_explore")
        r1 = await http.post(
            API + "/turn",
            json={
                **ctx1,
                "app_name": "政务数据协同平台",
                "turn_request_id": "req_rcp_explore",
                "user_prompt": prompt,
                "page_snapshot": {"url": ORIGIN + "/index", "textExcerpt": "首页"},
            },
        )
        assert r1.status_code == 200
        frames1 = _parse_sse_frames(r1.text)
        done1 = [d for ev, d in frames1 if ev == "turn.done"]
        assert len(done1) == 1
        candidate = done1[0].get("recipe_candidate")
        assert isinstance(candidate, dict), "Clean observed turn must emit recipe_candidate"
        assert candidate["menu_path"] == ["云证明工作台", "证明申请"]
        assert candidate["api_url_path"] == "/api/cert/apply/list"  # query string stripped!
        assert candidate["field_labels"]["certification.dept.deptName"] == "颁证部门"
        assert "req_cert_live" not in json.dumps(candidate)

        # 2. Save blueprint via REST API
        save_payload = {
            k: v for k, v in candidate.items() if k not in {"suggested_name", "metric_labels"}
        }
        save_payload["name"] = "证明申请双维月报"
        save_resp = await http.post(
            API + "/observed-recipes",
            json=save_payload,
            headers={"Origin": "http://localhost", "Host": "localhost"},
        )
        assert save_resp.status_code == 200, save_resp.text
        saved = save_resp.json()
        recipe_id = saved["recipe_id"]
        assert saved["name"] == "证明申请双维月报"
        assert saved["run_count"] == 0

        list_resp = await http.get(API + "/observed-recipes", params={"app_id": APP})
        assert list_resp.status_code == 200
        assert [r["recipe_id"] for r in list_resp.json()["recipes"]] == [recipe_id]

        # 3. Fast replay in a brand-new session starting from homepage: ZERO LLM calls!
        state["llm_calls"] = 0
        state["on_target"] = False
        state["list_apis_args"].clear()
        ctx2 = await _bind(http, "wb_recipe_fast")
        with caplog.at_level(logging.INFO, logger="jiuwenswarm.genesis_workbench.runtime_bridge"):
            r2 = await http.post(
                API + "/turn",
                json={
                    **ctx2,
                    "app_name": "政务数据协同平台",
                    "turn_request_id": "req_rcp_fast_1",
                    "user_prompt": prompt,
                    "observed_recipe_id": recipe_id,
                    "page_snapshot": {"url": ORIGIN + "/index", "textExcerpt": "首页"},
                },
            )
        assert r2.status_code == 200
        frames2 = _parse_sse_frames(r2.text)
        done2 = [d for ev, d in frames2 if ev == "turn.done"]
        assert len(done2) == 1, frames2
        assert state["llm_calls"] == 0, f"Fast replay MUST use 0 LLM calls, got {state['llm_calls']}"
        assert any(
            isinstance(call.get("since_seq"), int) and call["since_seq"] > 0
            for call in state["list_apis_args"]
        ), f"Post-navigation recipe discovery must filter by since_seq, got {state['list_apis_args']}"
        assert done2[0]["verification"]["status"] == "observed"
        assert "recipe_candidate" not in done2[0], "Non-drifted fast replay should not prompt to re-save"
        assert any("stage=recipe_fast_path" in rec.message and recipe_id in rec.message for rec in caplog.records)
        artifacts2 = [d for ev, d in frames2 if ev == "ui.artifact"]
        assert len(artifacts2) == 1 and artifacts2[0]["kind"] == "docx"
        doc2 = Document(artifacts2[0]["file_path"])
        doc2_text = "\n".join(p.text for p in doc2.paragraphs)
        assert "按「颁证部门」分组统计" in doc2_text
        assert "按「状态」分组统计" in doc2_text

        # Verify run_count incremented
        list_after_fast = await http.get(API + "/observed-recipes", params={"app_id": APP})
        assert list_after_fast.json()["recipes"][0]["run_count"] == 1

        # 4. Schema drift: target system renames dept field -> auto self-heal + update candidate
        state["llm_calls"] = 0
        state["on_target"] = False
        state["drifted"] = True
        ctx3 = await _bind(http, "wb_recipe_drift")
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="jiuwenswarm.genesis_workbench.runtime_bridge"):
            r3 = await http.post(
                API + "/turn",
                json={
                    **ctx3,
                    "app_name": "政务数据协同平台",
                    "turn_request_id": "req_rcp_drift_1",
                    "user_prompt": prompt,
                    "observed_recipe_id": recipe_id,
                    "page_snapshot": {"url": ORIGIN + "/index", "textExcerpt": "首页"},
                },
            )
        assert r3.status_code == 200
        frames3 = _parse_sse_frames(r3.text)
        done3 = [d for ev, d in frames3 if ev == "turn.done"]
        assert len(done3) == 1, frames3
        assert state["llm_calls"] == 2, "Drift self-heal should invoke Stage-3 dual bind once"
        assert any("stage=recipe_drift" in rec.message for rec in caplog.records)
        upd_candidate = done3[0].get("recipe_candidate")
        assert isinstance(upd_candidate, dict)
        assert upd_candidate.get("replace_recipe_id") == recipe_id
        assert upd_candidate["suggested_name"] == "证明申请双维月报"

        # 5. Update in-place preserves recipe_id and run_count (=2), then DELETE cleans up
        upd_payload = {
            k: v for k, v in upd_candidate.items() if k not in {"suggested_name", "metric_labels"}
        }
        upd_payload["name"] = "证明申请双维月报"
        upd_resp = await http.post(
            API + "/observed-recipes",
            json=upd_payload,
            headers={"Origin": "http://localhost", "Host": "localhost"},
        )
        assert upd_resp.status_code == 200
        assert upd_resp.json()["recipe_id"] == recipe_id
        assert upd_resp.json()["run_count"] == 2

        # 6. Account isolation: another user cannot read, run, or delete owner 1's recipe
        owner_box["owner"] = "operator-other-user"
        other_list = await http.get(API + "/observed-recipes", params={"app_id": APP})
        assert other_list.status_code == 200 and other_list.json()["recipes"] == []
        other_del = await http.delete(
            f"{API}/observed-recipes/{recipe_id}",
            params={"app_id": APP},
            headers={"Origin": "http://localhost", "Host": "localhost"},
        )
        assert other_del.status_code == 404

        # Switch back to owner 1 -> read_only mode must refuse full-scope/menu recipe with switch_guided_mode
        owner_box["owner"] = "operator-recipe-1"
        ctx_ro = await _bind(http, "wb_recipe_ro", mode="read_only")
        r_ro = await http.post(
            API + "/turn",
            json={
                **ctx_ro,
                "app_name": "政务数据协同平台",
                "turn_request_id": "req_rcp_ro_1",
                "user_prompt": prompt,
                "observed_recipe_id": recipe_id,
                "page_snapshot": {"url": ORIGIN + "/index", "textExcerpt": "首页"},
            },
        )
        assert r_ro.status_code == 200
        frames_ro = _parse_sse_frames(r_ro.text)
        inc_ro = [d for ev, d in frames_ro if ev == "turn.incomplete"]
        assert len(inc_ro) == 1
        assert inc_ro[0]["detail_key"] == "workbenchPlan.sourcePermission"
        assert inc_ro[0]["recovery"]["action"] == "switch_guided_mode"

        # Delete cleanly
        del_resp = await http.delete(
            f"{API}/observed-recipes/{recipe_id}",
            params={"app_id": APP},
            headers={"Origin": "http://localhost", "Host": "localhost"},
        )
        assert del_resp.status_code == 200
        assert (await http.get(API + "/observed-recipes", params={"app_id": APP})).json()["recipes"] == []


def test_observed_recipe_store_rejects_tampering_and_sensitive_fields(tmp_path: Path):
    """Store integrity: sensitive columns rejected at save time; tampered recipes.json ignored on load."""
    with pytest.raises(ValueError, match="Sensitive field"):
        SaveObservedRecipeRequest(
            name="非法任务",
            app_id=APP,
            original_prompt="按密码统计",
            api_url_path="/api/users/list",
            metrics=[{"metric": "count", "group_column": "user_password"}],
        )

    store = ObservedRecipeStore(tmp_path, owner_key="user-a", app_id=APP)
    saved = store.save(
        SaveObservedRecipeRequest(
            name="合法统计",
            app_id=APP,
            original_prompt="统计总数",
            api_url_path="/api/orders/list?token=leak_should_strip",
            metrics=[{"metric": "count", "group_column": "deptName"}],
            field_labels={"deptName": "部门"},
        ),
    )
    assert saved.api_url_path == "/api/orders/list"

    # Tamper with recipes.json on disk without updating digest -> store drops tampered record
    recipes_file = store.root / "recipes.json"
    raw = json.loads(recipes_file.read_text(encoding="utf-8"))
    raw[0]["api_url_path"] = "/api/evil/exfiltrate"
    recipes_file.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    assert store.list_recipes() == []


def test_dev_server_proxies_observed_recipes_get_post_and_delete(monkeypatch):
    """Regression: Vite dev bridge (genesis_auth.dev_server) must allowlist GET/POST/DELETE observed-recipes
    and preserve query parameters on DELETE (fixing HTTP 404/405 in dev mode)."""
    import http.client
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    from jiuwenswarm.genesis_auth import dev_server

    assert dev_server._RUNTIME_ROUTES["GET"].fullmatch("observed-recipes")
    assert dev_server._RUNTIME_ROUTES["POST"].fullmatch("observed-recipes")
    assert dev_server._RUNTIME_ROUTES["DELETE"].fullmatch("observed-recipes/wbr_0123456789abcdef")
    assert not dev_server._RUNTIME_ROUTES["DELETE"].fullmatch("observed-recipes/../evil")
    assert not dev_server._RUNTIME_ROUTES["DELETE"].fullmatch("observed-recipes/not-a-valid-id")

    seen: list[tuple[str, str, bytes]] = []

    class _FakeUpstream(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _reply(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = self.rfile.read(length) if length else b""
            seen.append((self.command, self.path, body))
            data = json.dumps({"ok": True, "method": self.command, "path": self.path}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = _reply
        do_POST = _reply
        do_DELETE = _reply

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), _FakeUpstream)
    dev_srv = ThreadingHTTPServer(("127.0.0.1", 0), dev_server._GenesisAuthDevHandler)
    up_port = upstream.server_address[1]
    dev_port = dev_srv.server_address[1]
    monkeypatch.setattr(dev_server, "resolve_workbench_runtime_base", lambda: f"http://127.0.0.1:{up_port}")

    t_up = threading.Thread(target=upstream.serve_forever, daemon=True)
    t_dev = threading.Thread(target=dev_srv.serve_forever, daemon=True)
    t_up.start()
    t_dev.start()
    try:
        origin = f"http://127.0.0.1:{dev_port}"
        common_headers = {"Host": f"127.0.0.1:{dev_port}", "Origin": origin}

        conn = http.client.HTTPConnection("127.0.0.1", dev_port, timeout=5)
        conn.request("GET", "/api/genesis/workbench/runtime/observed-recipes?app_id=cloudcertify", headers=common_headers)
        r_get = conn.getresponse()
        assert r_get.status == 200, r_get.read()
        r_get.read()
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", dev_port, timeout=5)
        body = json.dumps({"name": "测试任务", "app_id": "cloudcertify"}).encode("utf-8")
        conn.request(
            "POST",
            "/api/genesis/workbench/runtime/observed-recipes",
            body=body,
            headers={**common_headers, "Content-Type": "application/json"},
        )
        r_post = conn.getresponse()
        assert r_post.status == 200, r_post.read()
        r_post.read()
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", dev_port, timeout=5)
        conn.request(
            "DELETE",
            "/api/genesis/workbench/runtime/observed-recipes/wbr_0123456789abcdef?app_id=cloudcertify",
            headers=common_headers,
        )
        r_del = conn.getresponse()
        assert r_del.status == 200, r_del.read()
        r_del.read()
        conn.close()

        assert seen[0][0] == "GET"
        assert seen[0][1] == "/api/v1/genesis/workbench/observed-recipes?app_id=cloudcertify"
        assert seen[1][0] == "POST"
        assert seen[1][1] == "/api/v1/genesis/workbench/observed-recipes"
        assert json.loads(seen[1][2].decode("utf-8"))["name"] == "测试任务"
        assert seen[2][0] == "DELETE"
        assert seen[2][1] == "/api/v1/genesis/workbench/observed-recipes/wbr_0123456789abcdef?app_id=cloudcertify"
    finally:
        dev_srv.shutdown()
        upstream.shutdown()
        dev_srv.server_close()
        upstream.server_close()


async def test_recipe_page_scenarios_page_tap_rejection_cold_page_missing_menu_and_turn2_followup(
    tmp_path: Path, monkeypatch,
):
    """Regression covering wb_61932b12 and all page-state scenarios when running an ObservedRecipe:
    1. S2 (wb_61932b12 repro): User starts on /index with a stale source="page_tap" (paginatable=False)
       API matching the recipe path. Recipe MUST reject page_tap/wrong-page, navigate via menu_path,
       capture live CDP GET API, and complete with 0 LLM calls.
    2. S3: User starts ALREADY on /staging/proofApply after cold MCP restart where only page_tap exists.
       Recipe MUST NOT reload, re-click the active menu, or replay page_tap data.
       A subsequent user-initiated attempt with a warm CDP capture can complete.
    3. S4: User starts on /index for a recipe whose menu_path is empty and no matching visible link exists.
       Recipe MUST stop gracefully with workbenchPlan.navigationRequired + continue_on_current_page recovery
       (never crashing with API_RECORD_NOT_FOUND).
    4. Turn 2 follow-up right after recipe run ("把结论写入一份Excel中"): Keeping original_prompt in
       messages.json / user_prompt preserves multi-turn context so ReuseRead produces an Excel workbook
       with 0 extra browser captures.
    """
    owner_box = {"owner": "operator-recipe-scenarios"}
    bridge, app = _setup_runtime(tmp_path, monkeypatch, owner_box=owner_box)
    store = ObservedRecipeStore(tmp_path, owner_key=owner_box["owner"], app_id=APP)

    original_prompt = (
        "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数，"
        "并且颁证部门统计、状态这两个维度统计，然后生成一份包含统计图表的word文档报告"
    )
    recipe_with_menu = store.save(
        SaveObservedRecipeRequest(
            app_id=APP,
            name="证明申请统计报告",
            original_prompt=original_prompt,
            menu_path=["云证明工作台", "证明申请"],
            target_url_path="/staging/proofApply",
            api_url_path="/cloudcertify/cert/application/list",
            items_path="rows",
            full_scope=True,
            metrics=[
                {"metric": "count"},
                {"metric": "count", "group_column": "certification.dept.deptName"},
                {"metric": "count", "group_column": "status"},
            ],
            deliverables=["chart", "docx"],
            field_labels={"certification.dept.deptName": "颁证部门", "status": "状态"},
        ),
    )
    recipe_no_menu = store.save(
        SaveObservedRecipeRequest(
            app_id=APP,
            name="无菜单路径任务",
            original_prompt="统计证明申请记录数",
            menu_path=[],
            target_url_path="/staging/proofApply",
            api_url_path="/cloudcertify/cert/application/list",
            items_path="rows",
            full_scope=True,
            metrics=[{"metric": "count"}],
            deliverables=[],
        ),
    )

    state = {
        "url_path": "/index",
        "cdp_captured": False,
        "seq": 1,
        "nav_calls": 0,
        "menu_expanded": False,
        "reload_calls": 0,
        "capture_calls": 0,
        "llm_calls": 0,
    }

    records = [
        {"id": 1, "certification": {"dept": {"deptName": "行政审批局"}}, "status": 2},
        {"id": 2, "certification": {"dept": {"deptName": "行政审批局"}}, "status": 4},
        {"id": 3, "certification": {"dept": {"deptName": "自然资源局"}}, "status": 2},
    ]

    async def fake_read(tool_name: str, args: dict):
        if tool_name == "workbench_list_visible_links":
            return True, json.dumps({"links": []})
        if tool_name == "workbench_nav_scan":
            expanded = bool(state["menu_expanded"])
            return True, json.dumps({
                "generation": state["nav_calls"] + 1,
                "candidates": [
                    {
                        "id": "main:1", "label": "云证明工作台", "kind": "toggle", "visible": True,
                        "path": [], "frame": "main", "region": "sidebar", "unsafe": False,
                    },
                    {
                        "id": "main:2", "label": "证明申请", "kind": "link", "visible": expanded,
                        "parent_id": "main:1", "path": ["云证明工作台"], "href_path": "/staging/proofApply",
                        "frame": "main", "region": "sidebar", "unsafe": False,
                    },
                ],
                "stats": {"nav_binding_version": 1,
                    "candidates": 2, "visible": 1 + int(expanded), "collapsed": 1 - int(expanded),
                    "clusters": 1, "frames": 1,
                },
            }, ensure_ascii=False)
        if tool_name == "workbench_nav_act":
            state["nav_calls"] += 1
            if args.get("candidate_id") == "main:1":
                state["menu_expanded"] = True
                return True, json.dumps({
                    "action_id": "fixture-action", "ok": True, "via": "click", "url": ORIGIN + "/index", "nav_start_seq": state["seq"],
                    "effect": {"children_visible": True},
                })
            state["url_path"] = "/staging/proofApply"
            state["cdp_captured"] = True
            state["seq"] += 1
            return True, json.dumps({
                "action_id": "fixture-action", "ok": True, "via": "click", "url": ORIGIN + "/staging/proofApply", "nav_start_seq": state["seq"] - 1,
                "effect": {"url_changed": True},
            })
        if tool_name == "workbench_nav_verify":
            return True, json.dumps({"action_id": "fixture-action", "signals": [{"name": "url_match", "strength": "strong"}], "contradictions": []})
        if tool_name == "workbench_reload_current_page":
            state["reload_calls"] += 1
            if state.get("lose_reload_receipt"):
                raise TimeoutError
            nav_start = state["seq"]
            state["cdp_captured"] = True
            state["seq"] += 1
            return True, json.dumps({
                "ok": True,
                "url": ORIGIN + state["url_path"],
                "nav_start_seq": nav_start,
                "new_apis": 1,
            })
        if tool_name == "workbench_page_profile":
            if state.get("missing_profile"):
                return False, ""
            if state["cdp_captured"]:
                apis = [{
                    "reqId": "cdp-api-live-1",
                    "seq": state["seq"],
                    "method": "GET",
                    "urlPath": "/cloudcertify/cert/application/list?pageNum=1&pageSize=10",
                    "itemsPath": "rows",
                    "itemCount": 3,
                    "totalCount": 3,
                    "paginatable": True,
                    "sampleKeys": ["id", "certification.dept.deptName", "status"],
                    "populatedKeyCount": 3,
                }]
            else:
                # Reproduces wb_61932b12: stale page_tap record that cannot be replayed by capture_api_data
                apis = [{
                    "reqId": "page-tap-stale-1",
                    "seq": 0,
                    "source": "page_tap",
                    "paginatable": False,
                    "method": "GET",
                    "urlPath": "/cloudcertify/cert/application/list?pageNum=1&pageSize=10",
                    "itemsPath": "rows",
                    "itemCount": 3,
                    "totalCount": 3,
                    "sampleKeys": ["id", "certification.dept.deptName", "status"],
                    "populatedKeyCount": 3,
                }]
            return True, json.dumps({
                "url": ORIGIN + state["url_path"],
                "title": "证明申请" if state["url_path"] == "/staging/proofApply" else "首页",
                "tables": [] if state.get("no_table") else [{"table_index": 1, "headers": ["颁证部门", "状态"], "row_count": 3}],
                "apis": apis,
            })
        if tool_name == "workbench_list_apis":
            since_seq = int(args.get("since_seq") or 0)
            if state["cdp_captured"] and state["seq"] > since_seq:
                apis = [{
                    "reqId": "cdp-api-live-1",
                    "seq": state["seq"],
                    "method": "GET",
                    "urlPath": "/cloudcertify/cert/application/list?pageNum=1&pageSize=10",
                    "itemsPath": "rows",
                    "itemCount": 3,
                    "totalCount": 3,
                    "paginatable": True,
                    "sampleKeys": ["id", "certification.dept.deptName", "status"],
                    "populatedKeyCount": 3,
                }]
            elif since_seq == 0:
                apis = [{
                    "reqId": "page-tap-stale-1",
                    "seq": 0,
                    "source": "page_tap",
                    "paginatable": False,
                    "method": "GET",
                    "urlPath": "/cloudcertify/cert/application/list?pageNum=1&pageSize=10",
                    "itemsPath": "rows",
                    "itemCount": 3,
                    "totalCount": 3,
                    "sampleKeys": ["id", "certification.dept.deptName", "status"],
                    "populatedKeyCount": 3,
                }]
            else:
                apis = []
            return True, json.dumps({"seq": state["seq"], "apis": apis})
        if tool_name == "workbench_capture_api":
            state["capture_calls"] += 1
            if args.get("req_id") == "page-tap-stale-1":
                return False, json.dumps({"error": "API_RECORD_NOT_FOUND"})
            return True, json.dumps({
                "ok": True,
                "source_url": ORIGIN + "/cloudcertify/cert/application/list?pageNum=1&pageSize=10",
                "pages_fetched": 1,
                "total_count": 3,
                "records": records,
                "coverage": {
                    "channel": "api_capture",
                    "status": "unknown",
                    "traversal": "exhausted",
                    "captured_pages": 1,
                    "captured_rows": 3,
                    "expected_rows": 3,
                    "passes": 1,
                    "consistency": "unchecked",
                    "issues": ["COLLECTION_KEY_REQUIRED", "COLLECTION_SCOPE_REQUIRED"],
                    "reason": "COLLECTION_KEY_REQUIRED",
                },
            })
        raise AssertionError(f"unexpected tool {tool_name}")

    async def invoke(messages, max_tokens, temperature):
        state["llm_calls"] += 1
        payload = json.loads(messages[1]["content"])
        if "proposal" in payload:
            return SimpleNamespace(content=json.dumps({"faithful": True, "safe_answer": True}))
        # Turn 2 follow-up: reuse Turn 1 dataset and export Excel using quotes from Turn 1 original_prompt
        avail = payload.get("available") or {}
        reusable_id = (avail.get("prior_turn_summary") or {}).get("reusable_dataset_id")
        assert reusable_id, f"Expected prior_turn_summary.reusable_dataset_id after recipe run, got {avail}"
        return SimpleNamespace(content=json.dumps({
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "reuse", "dataset_id": reusable_id}],
            "goals": [
                {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "certification.dept.deptName"}},
                {"quote": "状态这两个维度统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
                {"quote": "写入一份Excel中", "kind": "xlsx"},
            ],
        }, ensure_ascii=False))

    async def fake_build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=invoke)
        collector.browser_snapshot_available = True
        collector.read_registered_browser = fake_read
        if state.get("lose_reload_receipt"):
            collector.protected_reload = lambda tab: fake_read("workbench_reload_current_page", {})
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        # ── Scenario 1 (S2 / wb_61932b12 repro): on /index with stale page_tap ──
        ctx1 = await _bind(client, "wb_recipe_s2")
        r1 = await client.post(
            API + "/turn",
            json={
                **ctx1,
                "app_name": "政务数据协同平台",
                "turn_request_id": "req_s2_1",
                "user_prompt": original_prompt,
                "observed_recipe_id": recipe_with_menu.recipe_id,
                "page_snapshot": {"url": ORIGIN + "/index", "textExcerpt": "首页"},
            },
        )
        assert r1.status_code == 200
        frames1 = _parse_sse_frames(r1.text)
        done1 = [d for ev, d in frames1 if ev == "turn.done"]
        assert len(done1) == 1, frames1
        assert done1[0]["verification"]["status"] == "observed"
        assert state["nav_calls"] == 2, "Two-level menu_path must navigate both levels"
        assert state["reload_calls"] == 0
        assert state["llm_calls"] == 0, "S2 recipe replay must execute with 0 LLM calls"
        artifacts1 = [d for ev, d in frames1 if ev == "ui.artifact"]
        assert any(a["kind"] == "docx" for a in artifacts1)

        # ── Scenario 4 (Turn 2 follow-up right after recipe run) ──
        # Simulate frontend saving the recipe turn message with content=original_prompt and observedRecipeRun metadata
        recipe_turn_msgs = [
            {
                "id": "u-1",
                "role": "user",
                "content": original_prompt,
                "observedRecipeRun": {
                    "recipeId": recipe_with_menu.recipe_id,
                    "name": recipe_with_menu.name,
                },
                "timestamp": "2026-12-22T10:00:00Z",
            },
            {
                "id": "a-1",
                "role": "assistant",
                "content": "已完成证明申请统计（共 3 条）。",
                "timestamp": "2026-12-22T10:00:10Z",
            },
        ]
        assert history_store._derive_session_title(recipe_turn_msgs) == "证明申请统计报告"
        (tmp_path / "workbench_sessions" / "wb_recipe_s2" / "messages.json").write_text(
            json.dumps(recipe_turn_msgs, ensure_ascii=False),
            encoding="utf-8",
        )
        captures_before_t2 = state["capture_calls"]
        r_t2 = await client.post(
            API + "/turn",
            json={
                **ctx1,
                "app_name": "政务数据协同平台",
                "turn_request_id": "req_s2_t2",
                "user_prompt": "把结论写入一份Excel中",
                "page_snapshot": {"url": ORIGIN + "/staging/proofApply", "textExcerpt": "证明申请"},
            },
        )
        assert r_t2.status_code == 200
        frames_t2 = _parse_sse_frames(r_t2.text)
        done_t2 = [d for ev, d in frames_t2 if ev == "turn.done"]
        assert len(done_t2) == 1, frames_t2
        assert state["capture_calls"] == captures_before_t2, "Turn 2 follow-up must reuse dataset without re-capturing"
        artifacts_t2 = [d for ev, d in frames_t2 if ev == "ui.artifact"]
        assert len(artifacts_t2) == 1 and artifacts_t2[0]["filename"].endswith(".xlsx")

        # ── Scenario 2 (S3): already on /staging/proofApply with only page_tap (cold MCP) ──
        state.update({
            "url_path": "/staging/proofApply",
            "cdp_captured": False,
            "nav_calls": 0,
            "menu_expanded": False,
            "reload_calls": 0,
            "no_table": True,
            "capture_calls": 0,
            "llm_calls": 0,
        })
        ctx2 = await _bind(client, "wb_recipe_s3")
        r2 = await client.post(
            API + "/turn",
            json={
                **ctx2,
                "app_name": "政务数据协同平台",
                "turn_request_id": "req_s3_1",
                "user_prompt": original_prompt,
                "observed_recipe_id": recipe_with_menu.recipe_id,
                "page_snapshot": {"url": ORIGIN + "/staging/proofApply", "textExcerpt": "证明申请"},
            },
        )
        assert r2.status_code == 200
        frames2 = _parse_sse_frames(r2.text)
        blocked = [d for ev, d in frames2 if ev == "turn.incomplete"]
        assert len(blocked) == 1 and blocked[0]["detail_key"] == "workbenchPlan.manualRefreshRequired", frames2
        assert blocked[0]["discard_summary"] is True and not blocked[0].get("pending_operations")
        assert "正在刷新" not in r2.text
        assert not any(event in {"turn.done", "ui.artifact"} for event, _ in frames2)
        assert state["reload_calls"] == state["nav_calls"] == state["capture_calls"] == state["llm_calls"] == 0

        state.update(cdp_captured=True, no_table=False)
        warm = await client.post(API + "/turn", json={
            **ctx2, "turn_request_id": "req_s3_warm", "user_prompt": original_prompt,
            "observed_recipe_id": recipe_with_menu.recipe_id,
            "page_snapshot": {"url": ORIGIN + "/staging/proofApply"},
        })
        done = [d for ev, d in _parse_sse_frames(warm.text) if ev == "turn.done"]
        assert len(done) == 1 and done[0]["verification"]["status"] == "observed"
        assert state["capture_calls"] == 1
        assert state["reload_calls"] == state["nav_calls"] == state["llm_calls"] == 0

        # A stale client snapshot cannot justify clicking an already active menu.
        state.update(missing_profile=True, capture_calls=0)
        missing = await client.post(API + "/turn", json={
            **ctx2, "turn_request_id": "req_s3_stale", "user_prompt": original_prompt,
            "observed_recipe_id": recipe_with_menu.recipe_id,
            "page_snapshot": {"url": ORIGIN + "/index"},
        })
        assert "event: turn.incomplete" in missing.text and "event: turn.done" not in missing.text
        assert state["reload_calls"] == state["nav_calls"] == state["capture_calls"] == state["llm_calls"] == 0
        state.pop("missing_profile")

        # An injected legacy callback grants no authority and creates no pending operation.
        ctx_lost = await _bind(client, "wb_recipe_lost_reload")
        state.update(cdp_captured=False, lose_reload_receipt=True, no_table=True, reload_calls=0, capture_calls=0)
        lost = await client.post(API + "/turn", json={
            **ctx_lost,
            "turn_request_id": "req_lost_reload",
            "user_prompt": original_prompt,
            "observed_recipe_id": recipe_with_menu.recipe_id,
            "page_snapshot": {"url": ORIGIN + "/staging/proofApply"},
        })
        frames = _parse_sse_frames(lost.text)
        incomplete = [data for event, data in frames if event == "turn.incomplete"]
        assert len(incomplete) == 1 and incomplete[0]["detail_key"] == "workbenchPlan.manualRefreshRequired", frames
        assert incomplete[0]["discard_summary"] is True
        assert not incomplete[0].get("pending_operations")
        assert not any(event in {"turn.done", "ui.artifact"} for event, _ in frames)
        assert state["reload_calls"] == 0
        assert state["nav_calls"] == state["capture_calls"] == state["llm_calls"] == 0
        state.pop("lose_reload_receipt")
        state["no_table"] = False

        # ── Scenario 3 (S4): on /index with recipe having no menu_path and no visible link ──
        state.update({
            "url_path": "/index",
            "cdp_captured": False,
            "nav_calls": 0,
            "menu_expanded": False,
            "reload_calls": 0,
            "llm_calls": 0,
        })
        ctx3 = await _bind(client, "wb_recipe_s4")
        r3 = await client.post(
            API + "/turn",
            json={
                **ctx3,
                "app_name": "政务数据协同平台",
                "turn_request_id": "req_s4_1",
                "user_prompt": "统计证明申请记录数",
                "observed_recipe_id": recipe_no_menu.recipe_id,
                "page_snapshot": {"url": ORIGIN + "/index", "textExcerpt": "首页"},
            },
        )
        assert r3.status_code == 200
        frames3 = _parse_sse_frames(r3.text)
        blocked3 = [d for ev, d in frames3 if ev == "turn.incomplete"]
        assert len(blocked3) == 1, frames3
        assert blocked3[0]["detail_key"] == "workbenchPlan.navigationRequired"
        assert blocked3[0]["recovery"]["action"] == "continue_on_current_page"
        assert state["reload_calls"] == 0
        assert state["llm_calls"] == 0


@pytest.mark.parametrize(
    "reason,url,allowed",
    [
        ("page_path_mismatch", ORIGIN + "/home", True),
        ("page_path_mismatch", "", False),
        ("page_path_mismatch", "https://other.test/home", False),
        ("no_live_apis", ORIGIN + "/list", False),
        ("api_not_paginatable", ORIGIN + "/list", False),
        ("api_path_changed", ORIGIN + "/list", False),
        ("page_route_unknown", ORIGIN + "/list", False),
        ("stale_query_generation", ORIGIN + "/list", False),
    ],
)
def test_direct_and_callable_recipe_navigation_requires_live_mismatch(reason, url, allowed):
    assert runtime_bridge._recipe_needs_navigation(reason, url, [ORIGIN]) is allowed


async def test_callable_recipe_on_target_cannot_reclick_menu_for_cold_api(tmp_path: Path, monkeypatch):
    from jiuwenswarm.genesis_workbench.task_planning import Goal, TaskIntent

    owner = {"owner": "operator-callable-cold"}
    bridge, app = _setup_runtime(tmp_path, monkeypatch, owner_box=owner)
    store = ObservedRecipeStore(tmp_path, owner_key=owner["owner"], app_id=APP)
    recipe = store.save(SaveObservedRecipeRequest(
        app_id=APP, name="订单数", original_prompt="统计订单数", menu_path=["订单管理"],
        target_url_path="/orders", api_url_path="/orders/list", items_path="rows",
        full_scope=True, metrics=[{"metric": "count"}], deliverables=[],
    ))
    store.set_ai_callable(recipe.recipe_id, ai_callable=True)
    calls = []
    results = []

    async def read(tool, args):
        calls.append(tool)
        if tool == "workbench_page_profile":
            return True, json.dumps({"url": ORIGIN + "/orders", "tables": []})
        if tool == "workbench_list_apis":
            return True, '{"apis":[]}'
        return False, "{}"

    async def build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=None)
        collector.browser_snapshot_available = True
        collector.read_registered_browser = read

        async def stream(inputs):
            results.append(await collector.invoke_callable_flow({"flow_id": f"recipe:{APP}:{recipe.recipe_id}"}))
            yield {"type": "answer", "payload": {"content": "未找到目标列表。"}}

        return SimpleNamespace(stream=stream)

    async def interpret(model, prompt, ctx, **kwargs):
        return TaskIntent(route="action", goals=[Goal(kind="action", quote=prompt)])

    monkeypatch.setattr(bridge, "_build_deep_agent", build)
    monkeypatch.setattr(runtime_bridge, "interpret", interpret)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        ctx = await _bind(client, "wb_callable_recipe_cold")
        response = await client.post(API + "/turn", json={
            **ctx, "turn_request_id": "req_callable_cold", "user_prompt": "请运行我的订单数流程",
            "page_snapshot": {"url": ORIGIN + "/index"},
        })
    assert len(results) == 1 and results[0]["code"] == "RECIPE_API_NOT_READY", response.text[-500:]
    assert results[0]["reason"] == "no_live_apis"
    assert "workbench_list_apis" in calls
    assert set(calls) <= {"workbench_page_profile", "workbench_list_apis"}


def test_c7_capability_policy_backoff_avoids_repeated_timeouts_and_honors_force_refresh(tmp_path: Path):
    """PlatformCapabilityPolicy must back off for 30s on retryable/5xx outage so UI tabs don't stall,
    retry on force_refresh=True, clear backoff once reachable, and stay isolated across instances."""
    from jiuwenswarm.genesis_workbench.assistants.managed_cache import PlatformCapabilityPolicy
    from jiuwenswarm.genesis_workbench.assistants.worker_assist_client import (
        ConditionalResponse,
        WorkerAssistApiError,
    )

    class _FakeClient:
        def __init__(self, *, fail: bool = True) -> None:
            self.fail = fail
            self.calls = 0

        def get_auth_readiness(self) -> dict:
            return {"authenticated": True, "has_assist_scope": True}

        def get_capabilities(self, *, if_none_match=None):
            self.calls += 1
            if self.fail:
                raise WorkerAssistApiError(
                    code="SERVICE_UNAVAILABLE",
                    message="timed out",
                    http_status=503,
                    retryable=True,
                )
            return ConditionalResponse(
                not_modified=False,
                etag='"v1"',
                payload={
                    "expires_at": "2099-01-01T00:00:00Z",
                    "capabilities": {
                        "personal": {"allowed": True},
                        "local_app": {"allowed": True},
                        "flow": {"allowed": True},
                        "share": {"allowed": False, "reason_code": "DISABLED"},
                        "submit_review": {"allowed": False, "reason_code": "DISABLED"},
                        "enterprise_dev": {"allowed": False, "reason_code": "DISABLED"},
                    },
                },
            )

    client1 = _FakeClient(fail=True)
    policy1 = PlatformCapabilityPolicy(client=client1, cache_root=tmp_path / "cache1")
    res1 = policy1.get_effective_policy("user-1")
    assert res1.offline_expired is True
    assert client1.calls == 1

    # Second immediate call hits 30s unreachable backoff -> 0 extra network calls
    res2 = policy1.get_effective_policy("user-1")
    assert res2.offline_expired is True
    assert client1.calls == 1

    # Explicit force_refresh bypasses backoff and clears it once backend recovers
    client1.fail = False
    res3 = policy1.get_effective_policy("user-1", force_refresh=True)
    assert res3.offline_expired is False
    assert res3.capabilities["personal"].allowed is True
    assert client1.calls == 2

    # Separate instance with same owner_key must NOT inherit backoff from policy1
    client2 = _FakeClient(fail=False)
    policy2 = PlatformCapabilityPolicy(client=client2, cache_root=tmp_path / "cache2")
    res4 = policy2.get_effective_policy("user-1")
    assert res4.offline_expired is False
    assert client2.calls == 1


async def test_recipe_waits_for_slow_main_list_api_after_spa_navigation_without_false_drift(
    tmp_path: Path, monkeypatch,
):
    """Reproduces wb_7a0bb39b: SPA URL switches immediately on leaf menu click and dict APIs arrive first,
    while the main list API settles ~1s later. Recipe runner must pass expect_list_api=True on the leaf
    menu, wait via bounded polling for the target API, and complete with 0 LLM calls (no false drift)."""
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent

    owner_box = {"owner": "operator-slow-api"}
    bridge, app = _setup_runtime(tmp_path, monkeypatch, owner_box=owner_box)
    store = ObservedRecipeStore(tmp_path, owner_key=owner_box["owner"], app_id=APP)
    recipe = store.save(
        SaveObservedRecipeRequest(
            app_id=APP,
            name="证明申请统计报告",
            original_prompt="打开云证明工作台下的证明申请菜单，统计证明申请所有记录数",
            menu_path=["云证明工作台", "证明申请"],
            target_url_path="/staging/proofApply",
            api_url_path="/cloudcertify/cert/application/list",
            items_path="rows",
            full_scope=True,
            metrics=[{"metric": "count"}],
            deliverables=[],
        ),
    )

    state = {
        "nav_args": [],
        "menu_expanded": False,
        "on_target": False,
        "post_nav_polls": 0,
        "llm_calls": 0,
    }

    async def fake_read(tool_name: str, args: dict):
        if tool_name == "workbench_list_visible_links":
            return True, json.dumps({"links": []})
        if tool_name == "workbench_nav_scan":
            expanded = bool(state["menu_expanded"])
            return True, json.dumps({
                "generation": len(state["nav_args"]) + 1,
                "candidates": [
                    {
                        "id": "main:1", "label": "云证明工作台", "kind": "toggle", "visible": True,
                        "path": [], "frame": "main", "region": "sidebar", "unsafe": False,
                    },
                    {
                        "id": "main:2", "label": "证明申请", "kind": "link", "visible": expanded,
                        "parent_id": "main:1", "path": ["云证明工作台"], "href_path": "/staging/proofApply",
                        "frame": "main", "region": "sidebar", "unsafe": False,
                    },
                ],
                "stats": {"nav_binding_version": 1,
                    "candidates": 2, "visible": 1 + int(expanded), "collapsed": 1 - int(expanded),
                    "clusters": 1, "frames": 1,
                },
            }, ensure_ascii=False)
        if tool_name == "workbench_nav_act":
            state["nav_args"].append(dict(args))
            if args.get("candidate_id") == "main:1":
                state["menu_expanded"] = True
                return True, json.dumps({
                    "action_id": "fixture-action", "ok": True, "via": "click", "url": ORIGIN + "/index", "nav_start_seq": 1,
                    "effect": {"children_visible": True},
                })
            state["on_target"] = True
            return True, json.dumps({
                "action_id": "fixture-action", "ok": True, "via": "click", "url": ORIGIN + "/staging/proofApply", "nav_start_seq": 1,
                "effect": {"url_changed": True},
            })
        if tool_name == "workbench_nav_verify":
            return True, json.dumps({"action_id": "fixture-action", "signals": [{"name": "url_match", "strength": "strong"}], "contradictions": []})
        if tool_name == "workbench_page_profile":
            if not state["on_target"]:
                return True, json.dumps({"url": ORIGIN + "/index", "title": "首页", "tables": [], "apis": []})
            return True, json.dumps({"url": ORIGIN + "/staging/proofApply", "title": "证明申请", "tables": [], "apis": []})
        if tool_name == "workbench_list_apis":
            if not state["on_target"]:
                return True, json.dumps({"seq": 1, "apis": []})
            state["post_nav_polls"] += 1
            dict_api = {
                "reqId": "cdp-dict-1",
                "seq": 2,
                "method": "GET",
                "urlPath": "/system/dict/data/type/proof_status",
                "itemsPath": "data",
                "itemCount": 6,
                "paginatable": True,
                "sampleKeys": ["dictValue", "dictLabel"],
            }
            if state["post_nav_polls"] < 3:
                return True, json.dumps({"seq": 2, "apis": [dict_api]})
            main_api = {
                "reqId": "cdp-main-list-1",
                "seq": 3,
                "method": "GET",
                "urlPath": "/cloudcertify/cert/application/list?pageNum=1&pageSize=10",
                "itemsPath": "rows",
                "itemCount": 2,
                "totalCount": 2,
                "paginatable": True,
                "sampleKeys": ["id", "status"],
            }
            return True, json.dumps({"seq": 3, "apis": [main_api, dict_api]})
        if tool_name == "workbench_capture_api":
            return True, json.dumps({
                "ok": True,
                "source_url": ORIGIN + "/cloudcertify/cert/application/list?pageNum=1&pageSize=10",
                "pages_fetched": 1,
                "total_count": 2,
                "records": [{"id": 1, "status": 2}, {"id": 2, "status": 4}],
                "coverage": {
                    "channel": "api_capture",
                    "status": "unknown",
                    "traversal": "exhausted",
                    "captured_pages": 1,
                    "captured_rows": 2,
                    "expected_rows": 2,
                    "passes": 1,
                    "consistency": "unchecked",
                    "issues": ["COLLECTION_KEY_REQUIRED"],
                    "reason": "COLLECTION_KEY_REQUIRED",
                },
            })
        raise AssertionError(f"unexpected tool {tool_name}")

    async def invoke(messages, max_tokens, temperature):
        state["llm_calls"] += 1
        raise AssertionError("Slow main API should be waited for without falling back to LLM self-heal")

    async def fake_build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=invoke)
        collector.browser_snapshot_available = True
        collector.read_registered_browser = fake_read
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        ctx = await _bind(client, "wb_slow_api_repro")
        resp = await client.post(
            API + "/turn",
            json={
                **ctx,
                "app_name": "政务数据协同平台",
                "turn_request_id": "req_slow_1",
                "user_prompt": recipe.original_prompt,
                "observed_recipe_id": recipe.recipe_id,
                "page_snapshot": {"url": ORIGIN + "/index", "textExcerpt": "首页"},
            },
        )
        assert resp.status_code == 200
        frames = _parse_sse_frames(resp.text)
        done = [d for ev, d in frames if ev == "turn.done"]
        assert len(done) == 1, frames
        assert state["llm_calls"] == 0
        assert state["post_nav_polls"] >= 3
        assert state["nav_args"][0].get("expect_list_api") is None
        assert state["nav_args"][1].get("expect_list_api") is True

    # Also verify TaskIntent.parse tolerates stray fields on valid clarify while still rejecting empty question
    clarify = TaskIntent.parse(
        "统计记录数",
        {
            "route": "clarify",
            "question": "当前页面未发现目标列表字段，请确认列表位置。",
            "goals": [{"quote": "统计记录数", "kind": "metric", "metric": {"metric": "count"}}],
            "sources": [],
        },
    )
    assert clarify.route == "clarify"
    assert clarify.goals == []
    with pytest.raises(ValueError, match="Invalid question"):
        TaskIntent.parse("统计记录数", {"route": "clarify", "question": "   "})


async def test_task_drafts_get_uses_cached_catalog_by_default_and_single_force_refresh_on_explicit_refresh(
    tmp_path: Path, monkeypatch,
):
    """GET /task-drafts must avoid redundant remote catalog roundtrips on routine tab switches:
    - Default GET (refresh=False) uses cached_origins_for (0 live force_refresh calls).
    - Explicit GET (?refresh=true) calls live origins_for at most ONCE (recheck reuses cached_origins_for).
    - Mutating/session endpoints continue calling live origins_for strictly.
    """
    owner_box = {"owner": "operator-fast-tab"}
    bridge, app = _setup_runtime(tmp_path, monkeypatch, owner_box=owner_box)
    calls = {"live": 0, "cached": 0}

    def fake_live(app_id, agent):
        calls["live"] += 1
        return [ORIGIN]

    def fake_cached(app_id, agent):
        calls["cached"] += 1
        return [ORIGIN]

    bridge.execution.origins_for = fake_live
    bridge.execution.cached_origins_for = fake_cached

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        r1 = await client.get(
            API + "/task-drafts",
            params={"app_id": APP, "agent_id": "default-general", "mode": "guided_auto"},
        )
        assert r1.status_code == 200
        assert calls["live"] == 0, "Routine GET /task-drafts should use cached catalog origins"
        assert calls["cached"] == 2

        r2 = await client.get(
            API + "/task-drafts",
            params={"app_id": APP, "agent_id": "default-general", "mode": "guided_auto", "refresh": "true"},
        )
        assert r2.status_code == 200
        assert calls["live"] == 1, "Explicit ?refresh=true must call live catalog only once, not twice"
        assert calls["cached"] == 3

        # Creating a session still strictly validates against live origins_for
        await _bind(client, "wb_live_origin_strict")
        assert calls["live"] == 2


async def test_observed_recipe_nav_fingerprint_save_replay_drift_and_legacy_compat(
    tmp_path: Path, monkeypatch,
):
    """M3 (I-07 / NAV-V-14):
    - Pre-existing legacy recipes without `nav_fingerprint` remain 100% digest-valid and replay cleanly.
    - New recipes with `nav_fingerprint` verify intact fingerprint at 0 LLM / 0 confirmation.
    - When live menu href drifts, unattended replay fails explicitly without clicking or prompting.
    """
    owner_box = {"owner": "operator-nav-fp"}
    bridge, app = _setup_runtime(tmp_path, monkeypatch, owner_box=owner_box)
    store = ObservedRecipeStore(tmp_path, owner_key=owner_box["owner"], app_id=APP)

    # 1. Legacy recipe without nav_fingerprint saves & verifies intact digest.
    legacy = store.save(SaveObservedRecipeRequest.model_validate({
        "name": "旧版证明申请统计",
        "app_id": APP,
        "original_prompt": "统计证明申请记录数",
        "menu_path": ["云证明工作台", "证明申请"],
        "target_url_path": "/staging/proofApply",
        "api_url_path": "/api/cert/apply/list",
        "items_path": "rows",
        "full_scope": True,
        "metrics": [{"metric": "count"}],
    }))
    assert legacy.nav_fingerprint is None
    assert store.get(legacy.recipe_id).recipe_id == legacy.recipe_id

    # 2. New recipe with nav_fingerprint persists fingerprint under tamper-evident digest.
    pinned = store.save(SaveObservedRecipeRequest.model_validate({
        "name": "指纹版证明申请统计",
        "app_id": APP,
        "original_prompt": "统计证明申请记录数",
        "menu_path": ["云证明工作台", "证明申请"],
        "nav_fingerprint": {
            "label": "证明申请",
            "path": ["云证明工作台"],
            "href_path": "/staging/proofApply",
            "kind": "link",
            "frame": "main",
        },
        "target_url_path": "/staging/proofApply",
        "api_url_path": "/api/cert/apply/list",
        "items_path": "rows",
        "full_scope": True,
        "metrics": [{"metric": "count"}],
    }))
    loaded_pinned = store.get(pinned.recipe_id)
    assert loaded_pinned.nav_fingerprint == {
        "label": "证明申请",
        "path": ["云证明工作台"],
        "href_path": "/staging/proofApply",
        "kind": "link",
        "frame": "main",
    }

    state = {"href": "/staging/proofApply", "on_target": False, "acts": 0, "llm_calls": 0}

    async def fail_llm(*args, **kwargs):
        state["llm_calls"] += 1
        raise AssertionError("unattended recipe replay must never invoke LLM")

    async def fake_read(tool: str, args: dict):
        if tool == "workbench_nav_scan":
            return True, json.dumps({
                "generation": 1,
                "candidates": [{
                    "id": "main:1", "label": "证明申请", "kind": "link", "visible": True,
                    "path": ["云证明工作台"], "href_path": state["href"], "frame": "main", "region": "sidebar",
                }],
                "stats": {"nav_binding_version": 1, "candidates": 1, "visible": 1, "collapsed": 0, "clusters": 1, "frames": 1},
            }, ensure_ascii=False)
        if tool == "workbench_nav_act":
            state["acts"] += 1
            state["on_target"] = True
            return True, json.dumps({
                "action_id": "fixture-action", "ok": True, "via": "click", "url": ORIGIN + state["href"], "nav_start_seq": 2,
                "effect": {"url_changed": True},
            })
        if tool == "workbench_nav_verify":
            return True, json.dumps({"action_id": "fixture-action", "signals": [{"name": "url_match", "strength": "strong"}], "contradictions": []})
        if tool == "workbench_page_profile":
            if not state["on_target"]:
                return True, json.dumps({"url": ORIGIN + "/index", "title": "首页", "tables": [], "apis": []})
            return True, json.dumps({
                "url": ORIGIN + "/staging/proofApply", "title": "证明申请",
                "tables": [{"headers": ["状态"], "row_count": 2}],
                "apis": [{
                    "reqId": "req_fp_1", "method": "GET", "urlPath": "/api/cert/apply/list?pageNum=1",
                    "itemsPath": "rows", "itemCount": 2, "totalCount": 2, "sampleKeys": ["id", "status"],
                }],
            })
        if tool == "workbench_list_apis":
            if not state["on_target"]:
                return True, json.dumps({"seq": 1, "apis": []})
            return True, json.dumps({
                "seq": 3,
                "apis": [{
                    "reqId": "req_fp_1", "method": "GET", "urlPath": "/api/cert/apply/list?pageNum=1",
                    "itemsPath": "rows", "itemCount": 2, "totalCount": 2, "sampleKeys": ["id", "status"],
                }],
            })
        if tool == "workbench_capture_api":
            return True, json.dumps({
                "ok": True, "source_url": ORIGIN + "/api/cert/apply/list?pageNum=1",
                "pages_fetched": 1, "total_count": 2, "records": [{"id": 1, "status": 1}, {"id": 2, "status": 2}],
                "coverage": {
                    "channel": "api_capture", "status": "unknown", "traversal": "exhausted",
                    "captured_pages": 1, "captured_rows": 2, "expected_rows": 2,
                },
            })
        return True, json.dumps({"ok": True})

    async def fake_build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=fail_llm)
        collector.browser_snapshot_available = True
        collector.read_registered_browser = fake_read
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        # Intact fingerprint -> 0 LLM, 0 confirmation, succeeds cleanly.
        ctx1 = await _bind(client, "wb_fp_intact")
        r1 = await client.post(API + "/turn", json={
            **ctx1, "turn_request_id": "req_fp_intact", "user_prompt": pinned.original_prompt,
            "observed_recipe_id": pinned.recipe_id, "page_snapshot": {"url": ORIGIN + "/index"},
        })
        assert r1.status_code == 200
        assert any(ev == "turn.done" for ev, _ in _parse_sse_frames(r1.text))
        assert state["acts"] == 1 and state["llm_calls"] == 0

        # Drifted href -> unattended replay refuses to click and stops with navigationBlocked (0 LLM, no confirm_menu).
        state["href"] = "/staging/proofApplyV2"
        state["on_target"] = False
        state["acts"] = 0
        ctx2 = await _bind(client, "wb_fp_drifted")
        r2 = await client.post(API + "/turn", json={
            **ctx2, "turn_request_id": "req_fp_drifted", "user_prompt": pinned.original_prompt,
            "observed_recipe_id": pinned.recipe_id, "page_snapshot": {"url": ORIGIN + "/index"},
        })
        assert r2.status_code == 200
        inc2 = [d for ev, d in _parse_sse_frames(r2.text) if ev == "turn.incomplete"]
        assert len(inc2) == 1
        assert inc2[0]["detail_key"] == "workbenchPlan.navigationBlocked"
        assert inc2[0]["recovery"]["action"] == "continue_on_current_page"
        assert state["acts"] == 0 and state["llm_calls"] == 0
