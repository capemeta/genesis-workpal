"""Regression tests for Workbench single-file messages.jsonl storage, anchoring, patching, and Lazy Upgrade."""

from __future__ import annotations

import base64
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

import pytest

from jiuwenswarm.genesis_workbench import history_store as hs
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.router import dispatch_genesis_workbench_request
from jiuwenswarm.genesis_workbench.session_storage import session_storage_summary
from jiuwenswarm.genesis_workbench.store import WorkbenchStore

_TINY_PNG_B64 = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc`\x00\x00"
    b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
).decode("ascii")


class _FakeHttpHandler:
    def __init__(self, method: str, path: str, body: dict[str, Any] | None = None) -> None:
        self.command = method
        self.path = path
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else b""
        self.headers = {"Content-Length": str(len(raw))}
        self.rfile = BytesIO(raw)
        self.wfile = BytesIO()
        self.status_code: int | None = None
        self.response_headers: dict[str, str] = {}
        self.client_address = ("127.0.0.1", 51234)

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, key: str, value: str) -> None:
        self.response_headers[key] = value

    def end_headers(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return json.loads(self.wfile.getvalue().decode("utf-8"))


def test_backend_turn_anchor_persists_without_frontend_save_and_is_idempotent(tmp_path: Path) -> None:
    base = tmp_path / "workbench_sessions"
    sid = "wb_anchor_only_01"

    u_res = hs.append_turn_anchor_message(
        wb_session_id=sid,
        app_id="app-oa",
        app_name="OA 审批",
        agent_id="default-general",
        agent_name="通用助手",
        owner_key="owner-1",
        base_dir=base,
        message={
            "id": "u-req-001",
            "role": "user",
            "content": "核对本月报销单",
            "createdAt": 1000,
            "runtimeTurnId": "wbt_001",
        },
    )
    assert u_res["deduped"] is False

    a_res = hs.append_turn_anchor_message(
        wb_session_id=sid,
        app_id="app-oa",
        app_name="OA 审批",
        agent_id="default-general",
        agent_name="通用助手",
        owner_key="owner-1",
        base_dir=base,
        message={
            "id": "a-wbt_001",
            "role": "assistant",
            "runtimeTurnId": "wbt_001",
            "runtimeRequestId": "u-req-001",
            "content": "已核对完成，共 12 笔报销。",
            "createdAt": 2000,
            "turnOutcome": "completed",
        },
    )
    assert a_res["deduped"] is False
    assert (base / sid / "messages.jsonl").is_file()
    assert not (base / sid / "messages.json").exists()

    # Even with zero frontend save calls, detail/list/meta-update all work cleanly.
    detail = hs.get_session_detail(sid, owner_key="owner-1", base_dir=base)
    assert [m["id"] for m in detail["messages"]] == ["u-req-001", "a-wbt_001"]
    assert detail["messages"][1]["content"] == "已核对完成，共 12 笔报销。"
    assert detail["pagination"]["total_messages"] == 2
    assert detail["pagination"]["has_more"] is False

    page = hs.list_app_sessions_page("app-oa", owner_key="owner-1", base_dir=base)
    assert len(page["sessions"]) == 1
    assert page["sessions"][0]["wb_session_id"] == sid
    assert page["sessions"][0]["message_count"] == 2

    updated = hs.update_session_meta(sid, title="十月报销核对", pinned=True, owner_key="owner-1", base_dir=base)
    assert updated["title"] == "十月报销核对"
    assert updated["pinned"] is True

    # Re-anchoring same id is idempotent and does not duplicate or overwrite enriched fields.
    hs.patch_session_message(
        wb_session_id=sid,
        app_id="app-oa",
        owner_key="owner-1",
        base_dir=base,
        operations=[{"op": "patch", "msg_id": "a-wbt_001", "fields": {"compiledSkillSlug": "reimburse-check"}}],
    )
    dup_res = hs.append_turn_anchor_message(
        wb_session_id=sid,
        app_id="app-oa",
        owner_key="owner-1",
        base_dir=base,
        message={
            "id": "a-wbt_001",
            "role": "assistant",
            "content": "should not overwrite",
            "createdAt": 3000,
        },
    )
    assert dup_res["deduped"] is True
    detail_after = hs.get_session_detail(sid, owner_key="owner-1", base_dir=base)
    assert len(detail_after["messages"]) == 2
    assert detail_after["messages"][1]["compiledSkillSlug"] == "reimburse-check"
    assert detail_after["messages"][1]["content"] == "已核对完成，共 12 笔报销。"


def test_patch_session_message_merges_fields_without_lost_update_strips_secrets_and_externalizes_screenshots(
    tmp_path: Path,
) -> None:
    base = tmp_path / "workbench_sessions"
    sid = "wb_patch_merge_01"

    hs.append_turn_anchor_message(
        wb_session_id=sid,
        app_id="app-crm",
        owner_key="owner-1",
        base_dir=base,
        message={"id": "u-1", "role": "user", "content": "填写客户单", "createdAt": 1000},
    )
    hs.append_turn_anchor_message(
        wb_session_id=sid,
        app_id="app-crm",
        owner_key="owner-1",
        base_dir=base,
        message={"id": "a-wbt_1", "role": "assistant", "content": "已生成填写方案", "createdAt": 2000},
    )

    # Patch 1: frontend turn enrichment with timeline, screenshot, and forbidden transient secrets.
    p1 = hs.patch_session_message(
        wb_session_id=sid,
        app_id="app-crm",
        owner_key="owner-1",
        base_dir=base,
        operations=[
            {
                "op": "patch",
                "msg_id": "a-wbt_1",
                "fields": {
                    "timeline": [{"spanId": "s1", "kind": "tool", "label": "读取页面", "status": "done"}],
                    "screenshots": [
                        {
                            "dataUrl": f"data:image/png;base64,{_TINY_PNG_B64}",
                            "title": "表单截图",
                            "url": "https://crm.example.test/form",
                            "capturedAt": 2100,
                        }
                    ],
                    "taskPlan": {"token": "secret-plan"},
                    "verifiedInput": {"original": "secret-verified"},
                    "verificationCandidate": {"url": "secret-candidate"},
                    "fillPlanGuard": {"nonce": "secret-guard"},
                    "clarification": {"question_id": "secret-clar"},
                },
            }
        ],
    )
    assert p1["applied"] == 1
    assert p1["session"]["screenshot_count"] == 1

    # Patch 2 (Tab A): apply fill plan + OA readback review.
    hs.patch_session_message(
        wb_session_id=sid,
        app_id="app-crm",
        owner_key="owner-1",
        base_dir=base,
        operations=[
            {
                "op": "patch",
                "msg_id": "a-wbt_1",
                "fields": {
                    "fillAppliedCount": 4,
                    "oaReview": {"status": "passed", "checkedCount": 4},
                },
            }
        ],
    )

    # Patch 3 (Tab B): compile skill slug on the same message -> must NOT overwrite Tab A's fillAppliedCount/oaReview.
    hs.patch_session_message(
        wb_session_id=sid,
        app_id="app-crm",
        owner_key="owner-1",
        base_dir=base,
        operations=[
            {
                "op": "patch",
                "msg_id": "a-wbt_1",
                "fields": {"compiledSkillSlug": "crm-fill-v1"},
            }
        ],
    )

    # Patch 4: client-only cancelled message via op='msg'.
    hs.patch_session_message(
        wb_session_id=sid,
        app_id="app-crm",
        owner_key="owner-1",
        base_dir=base,
        operations=[
            {
                "op": "msg",
                "message": {
                    "id": "a-cancel-1",
                    "role": "assistant",
                    "content": "已中止当前协同执行。",
                    "turnOutcome": "cancelled",
                    "createdAt": 3000,
                },
            }
        ],
    )

    raw_jsonl = (base / sid / "messages.jsonl").read_text(encoding="utf-8")
    assert "secret-" not in raw_jsonl
    assert "data:image/png;base64," not in raw_jsonl

    detail = hs.get_session_detail(sid, owner_key="owner-1", base_dir=base)
    assert [m["id"] for m in detail["messages"]] == ["u-1", "a-wbt_1", "a-cancel-1"]
    msg = detail["messages"][1]
    assert msg["fillAppliedCount"] == 4
    assert msg["oaReview"] == {"status": "passed", "checkedCount": 4}
    assert msg["compiledSkillSlug"] == "crm-fill-v1"
    assert msg["timeline"][0]["label"] == "读取页面"
    assert msg["screenshots"][0]["dataUrl"].startswith(f"/api/genesis/workbench/sessions/{sid}/files/screenshots/")

    # Validation errors: unknown msg_id -> 404; mutating id/role -> 400.
    with pytest.raises(WorkbenchError) as missing_exc:
        hs.patch_session_message(
            wb_session_id=sid,
            app_id="app-crm",
            owner_key="owner-1",
            base_dir=base,
            operations=[{"op": "patch", "msg_id": "nonexistent", "fields": {"fillAppliedCount": 1}}],
        )
    assert missing_exc.value.status == 404
    assert missing_exc.value.code == "WORKBENCH_MESSAGE_NOT_FOUND"

    with pytest.raises(WorkbenchError) as bad_role:
        hs.patch_session_message(
            wb_session_id=sid,
            app_id="app-crm",
            owner_key="owner-1",
            base_dir=base,
            operations=[{"op": "patch", "msg_id": "a-wbt_1", "fields": {"role": "user"}}],
        )
    assert bad_role.value.status == 400


def test_over_80_messages_preserved_with_before_seq_pagination_and_snapshot_prefix_retention(tmp_path: Path) -> None:
    base = tmp_path / "workbench_sessions"
    sid = "wb_long_history_01"

    all_msgs = [
        {
            "id": f"m-{i}",
            "role": "user" if i % 2 == 1 else "assistant",
            "content": f"第 {i} 条消息",
            "createdAt": 1000 + i,
        }
        for i in range(1, 106)
    ]
    hs.save_session_snapshot(
        wb_session_id=sid,
        app_id="app-erp",
        app_name="ERP",
        owner_key="owner-1",
        base_dir=base,
        messages=all_msgs,
    )

    # Default detail page returns latest 80 messages with pagination metadata.
    page1 = hs.get_session_detail(sid, owner_key="owner-1", base_dir=base)
    assert len(page1["messages"]) == 80
    assert page1["messages"][0]["id"] == "m-26"
    assert page1["messages"][-1]["id"] == "m-105"
    assert page1["pagination"] == {
        "total_messages": 105,
        "has_more": True,
        "oldest_seq": 26,
        "newest_seq": 105,
        "limit": 80,
    }

    # Loading older history via before_seq retrieves messages 1..25 without loss.
    page2 = hs.get_session_detail(sid, owner_key="owner-1", base_dir=base, before_seq=26, limit=80)
    assert len(page2["messages"]) == 25
    assert page2["messages"][0]["id"] == "m-1"
    assert page2["messages"][-1]["id"] == "m-25"
    assert page2["pagination"]["has_more"] is False
    assert page2["pagination"]["oldest_seq"] == 1

    # Saving a recent snapshot window preserves earlier unshown messages 1..25.
    hs.save_session_snapshot(
        wb_session_id=sid,
        app_id="app-erp",
        app_name="ERP",
        owner_key="owner-1",
        base_dir=base,
        messages=all_msgs[25:] + [{"id": "m-106", "role": "assistant", "content": "第 106 条", "createdAt": 2106}],
    )
    page_after = hs.get_session_detail(sid, owner_key="owner-1", base_dir=base, before_seq=26, limit=80)
    assert page_after["pagination"]["total_messages"] == 106
    assert page_after["messages"][0]["id"] == "m-1"


def test_legacy_messages_json_dual_read_and_atomic_lazy_upgrade(tmp_path: Path) -> None:
    base = tmp_path / "workbench_sessions"
    sid = "wb_legacy_upgrade_01"
    sdir = base / sid
    sdir.mkdir(parents=True)

    (sdir / "binding.json").write_text(
        json.dumps({"owner": "owner-legacy", "app_id": "app-legacy"}),
        encoding="utf-8",
    )
    legacy_msgs = [
        {"id": "u-old-1", "role": "user", "content": "历史老对话提问", "createdAt": 1000},
        {"id": "a-old-1", "role": "assistant", "content": "历史老对话回答", "createdAt": 2000},
    ]
    (sdir / "messages.json").write_text(json.dumps(legacy_msgs, ensure_ascii=False), encoding="utf-8")
    (sdir / "session_meta.json").write_text(
        json.dumps(
            {
                "wb_session_id": sid,
                "app_id": "app-legacy",
                "app_name": "老系统",
                "title": "历史老对话提问",
                "message_count": 2,
                "created_at": 1000,
                "updated_at": 2000,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # Read-only access works via Dual-Read WITHOUT mutating disk yet.
    detail_ro = hs.get_session_detail(sid, owner_key="owner-legacy", base_dir=base)
    assert [m["id"] for m in detail_ro["messages"]] == ["u-old-1", "a-old-1"]
    assert hs.load_recent_history_turns(sdir)[0]["content"] == "历史老对话提问"
    assert (sdir / "messages.json").is_file()
    assert not (sdir / "messages.jsonl").exists()

    # Next write triggers atomic Lazy Upgrade and deletes legacy messages.json.
    hs.patch_session_message(
        wb_session_id=sid,
        app_id="app-legacy",
        owner_key="owner-legacy",
        base_dir=base,
        operations=[{"op": "patch", "msg_id": "a-old-1", "fields": {"fillAppliedCount": 2}}],
    )
    assert (sdir / "messages.jsonl").is_file()
    assert not (sdir / "messages.json").exists()

    detail_upgraded = hs.get_session_detail(sid, owner_key="owner-legacy", base_dir=base)
    assert len(detail_upgraded["messages"]) == 2
    assert detail_upgraded["messages"][1]["fillAppliedCount"] == 2
    # Storage accounting counts only messages.jsonl (no double billing).
    summary = session_storage_summary(sdir)
    assert summary["history_bytes"] > 0


def test_lazy_compaction_triggers_above_threshold_and_preserves_seq_and_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = tmp_path / "workbench_sessions"
    sid = "wb_compact_01"
    monkeypatch.setattr(hs, "COMPACT_LINE_THRESHOLD", 6)

    hs.append_turn_anchor_message(
        wb_session_id=sid,
        app_id="app-oa",
        owner_key="owner-1",
        base_dir=base,
        message={"id": "u-1", "role": "user", "content": "问题", "createdAt": 1000},
    )
    hs.append_turn_anchor_message(
        wb_session_id=sid,
        app_id="app-oa",
        owner_key="owner-1",
        base_dir=base,
        message={"id": "a-1", "role": "assistant", "content": "回答", "createdAt": 2000},
    )
    # Apply 5 patches -> 7 total lines > threshold 6 -> triggers compaction back to 2 lines!
    for idx in range(1, 6):
        hs.patch_session_message(
            wb_session_id=sid,
            app_id="app-oa",
            owner_key="owner-1",
            base_dir=base,
            operations=[{"op": "patch", "msg_id": "a-1", "fields": {"fillAppliedCount": idx}}],
        )

    lines = [ln for ln in (base / sid / "messages.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 2
    detail = hs.get_session_detail(sid, owner_key="owner-1", base_dir=base)
    assert detail["messages"][1]["fillAppliedCount"] == 5
    assert detail["pagination"]["oldest_seq"] == 1
    assert detail["pagination"]["newest_seq"] == 2


def test_router_messages_patch_and_paginated_get_endpoints(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws_root = tmp_path / "ws"
    monkeypatch.setattr(hs, "get_workspace_root_dir", lambda: ws_root)
    monkeypatch.setattr(hs, "resolve_active_owner_key", lambda: "owner-http")
    wb_store = WorkbenchStore(base_dir=tmp_path / "store")
    wb_platform = SimpleNamespace(get_org_apps=lambda **_: {"apps": []})

    sid = "wb_http_patch_01"
    # POST /messages/patch with two op='msg' records.
    h1 = _FakeHttpHandler(
        "POST",
        f"/api/genesis/workbench/sessions/{sid}/messages/patch",
        {
            "app_id": "app-oa",
            "app_name": "OA",
            "operations": [
                {"op": "msg", "message": {"id": "u-1", "role": "user", "content": "第1问", "createdAt": 1000}},
                {"op": "msg", "message": {"id": "a-1", "role": "assistant", "content": "第1答", "createdAt": 2000}},
            ],
        },
    )
    assert dispatch_genesis_workbench_request(h1, urlparse(h1.path), store=wb_store, platform_client=wb_platform) is True
    assert h1.status_code == 200
    assert h1.json()["applied"] == 2

    # POST /messages/patch single-op shortcut for op='patch'.
    h2 = _FakeHttpHandler(
        "POST",
        f"/api/genesis/workbench/sessions/{sid}/messages/patch",
        {
            "app_id": "app-oa",
            "op": "patch",
            "msg_id": "a-1",
            "fields": {"fillAppliedCount": 7},
        },
    )
    assert dispatch_genesis_workbench_request(h2, urlparse(h2.path), store=wb_store, platform_client=wb_platform) is True
    assert h2.status_code == 200
    assert h2.json()["updated_messages"][0]["fillAppliedCount"] == 7

    # GET /sessions/<id>?limit=1 returns latest message + pagination info.
    h3 = _FakeHttpHandler("GET", f"/api/genesis/workbench/sessions/{sid}?limit=1")
    assert dispatch_genesis_workbench_request(h3, urlparse(h3.path), store=wb_store, platform_client=wb_platform) is True
    assert h3.status_code == 200
    body3 = h3.json()
    assert len(body3["messages"]) == 1
    assert body3["messages"][0]["id"] == "a-1"
    assert body3["messages"][0]["fillAppliedCount"] == 7
    assert body3["pagination"]["has_more"] is True
    assert body3["pagination"]["oldest_seq"] == 2

    # GET /sessions/<id>?limit=1&before_seq=2 returns the older message.
    h4 = _FakeHttpHandler("GET", f"/api/genesis/workbench/sessions/{sid}?limit=1&before_seq=2")
    assert dispatch_genesis_workbench_request(h4, urlparse(h4.path), store=wb_store, platform_client=wb_platform) is True
    assert h4.status_code == 200
    body4 = h4.json()
    assert [m["id"] for m in body4["messages"]] == ["u-1"]
    assert body4["pagination"]["has_more"] is False


@pytest.mark.asyncio
async def test_runtime_bridge_stream_turn_anchors_messages_jsonl_before_frontend_save(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard
    from jiuwenswarm.genesis_workbench import runtime_bridge as wb

    workspace_root = tmp_path / "workspace"
    sessions_root = workspace_root / "workbench_sessions"
    sid = "wb_bridge_anchor_e2e_01"

    bridge = wb.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(wb, "get_workspace_root_dir", lambda: workspace_root)
    monkeypatch.setattr(hs, "get_workspace_root_dir", lambda: workspace_root)
    monkeypatch.setattr(wb, "_active_owner_key", lambda: "owner-e2e")
    monkeypatch.setattr(hs, "resolve_active_owner_key", lambda: "owner-e2e")
    monkeypatch.setattr(
        wb,
        "get_workbench_store",
        lambda: SimpleNamespace(list_personal_apps=lambda: [
            SimpleNamespace(app_id="app-oa", url="https://oa.example.test"),
        ]),
    )
    monkeypatch.setattr(wb, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(wb, "resolve_workbench_browser_launch", lambda **_: None)

    async def fake_build(*, entry, agent, allowed_origins, collector):
        card = AgentCard(id=f"workbench:{entry.wb_session_id}", name="test", description="test")

        async def stream(inputs):
            yield {"type": "answer", "payload": {"content": "服务端直写锚定回答"}}

        return SimpleNamespace(card=card, _react_agent=None, stream=stream)

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    frames = [
        frame async for frame in bridge.stream_turn({
            "wb_session_id": sid,
            "app_id": "app-oa",
            "app_name": "OA 系统",
            "mode": "read_only",
            "turn_request_id": "u-e2e-req-0001",
            "user_prompt": "帮我查一下今天的审批单",
        })
    ]
    assert any("event: turn.done" in f for f in frames), frames

    # Without any frontend persistTabSession/patch call, the turn is ALREADY durably saved!
    assert (sessions_root / sid / "messages.jsonl").is_file()
    detail = hs.get_session_detail(sid, owner_key="owner-e2e", base_dir=sessions_root)
    assert len(detail["messages"]) == 2
    assert detail["messages"][0]["id"] == "u-e2e-req-0001"
    assert detail["messages"][0]["content"] == "帮我查一下今天的审批单"
    assert detail["messages"][1]["id"].startswith("a-wbt_")
    assert detail["messages"][1]["content"] == "服务端直写锚定回答"
    assert detail["messages"][1]["runtimeRequestId"] == "u-e2e-req-0001"


def test_inspect_session_reads_folded_workbench_messages_jsonl(tmp_path: Path) -> None:
    import importlib.util

    script_path = Path(".agents/skills/jw-session-debug/scripts/inspect_session.py").resolve()
    spec = importlib.util.spec_from_file_location("inspect_session_mod", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    base = tmp_path / "profile" / "workbench_sessions"
    sid = "wb_diag_jsonl_01"
    hs.append_turn_anchor_message(
        wb_session_id=sid,
        app_id="app-oa",
        owner_key="owner-diag",
        base_dir=base,
        message={"id": "u-diag-1", "role": "user", "content": "诊断提问", "createdAt": 1000},
    )
    hs.append_turn_anchor_message(
        wb_session_id=sid,
        app_id="app-oa",
        owner_key="owner-diag",
        base_dir=base,
        message={
            "id": "a-wbt_diag1",
            "role": "assistant",
            "runtimeTurnId": "wbt_diag1",
            "runtimeRequestId": "u-diag-1",
            "content": "初始回答",
            "createdAt": 2000,
        },
    )
    hs.patch_session_message(
        wb_session_id=sid,
        app_id="app-oa",
        owner_key="owner-diag",
        base_dir=base,
        operations=[{"op": "patch", "msg_id": "a-wbt_diag1", "fields": {"turnOutcome": "completed", "errorCode": None}}],
    )

    msgs = mod._read_workbench_messages_safe(base / sid)
    assert len(msgs) == 2
    assert msgs[1]["id"] == "a-wbt_diag1"
    assert msgs[1]["turnOutcome"] == "completed"
    found = mod._find_workbench_dir(tmp_path, {"turn": "wbt_diag1"})
    assert found == base / sid


def test_torn_trailing_jsonl_line_recovers_and_corrupted_legacy_json_is_not_shadowed_and_agent_id_preserved(
    tmp_path: Path,
) -> None:
    base = tmp_path / "workbench_sessions"

    # 1. Torn trailing line (simulated crash mid-write) does not break reading valid prior records,
    #    and custom agent_id is preserved when patch omits agent_id.
    sid = "wb_torn_recover_01"
    hs.append_turn_anchor_message(
        wb_session_id=sid,
        app_id="app-oa",
        agent_id="expert-finance",
        agent_name="财务专家",
        owner_key="owner-1",
        base_dir=base,
        message={"id": "u-1", "role": "user", "content": "核对凭证", "createdAt": 1000},
    )
    with (base / sid / "messages.jsonl").open("ab") as fh:
        fh.write(b'{"op":"patch","msg_id":"u-1","fields":{"truncated')

    detail = hs.get_session_detail(sid, owner_key="owner-1", base_dir=base)
    assert [m["id"] for m in detail["messages"]] == ["u-1"]

    patched = hs.patch_session_message(
        wb_session_id=sid,
        app_id="app-oa",
        owner_key="owner-1",
        base_dir=base,
        operations=[{"op": "patch", "msg_id": "u-1", "fields": {"explicitSkill": {"slug": "s1", "name": "核对"}}}],
    )
    assert patched["session"]["agent_id"] == "expert-finance"
    assert patched["session"]["agent_name"] == "财务专家"

    # 2. Corrupted legacy messages.json is NOT silently shadowed by an empty messages.jsonl on write.
    corrupt_sid = "wb_corrupt_legacy_01"
    cdir = base / corrupt_sid
    cdir.mkdir(parents=True)
    (cdir / "binding.json").write_text(json.dumps({"owner": "owner-1", "app_id": "app-oa"}), encoding="utf-8")
    (cdir / "messages.json").write_text("{corrupt json", encoding="utf-8")
    with pytest.raises(WorkbenchError) as corrupt_exc:
        hs.patch_session_message(
            wb_session_id=corrupt_sid,
            app_id="app-oa",
            owner_key="owner-1",
            base_dir=base,
            operations=[{"op": "msg", "message": {"id": "u-new", "role": "user", "content": "hi"}}],
        )
    assert corrupt_exc.value.status == 500
    assert corrupt_exc.value.code == "CORRUPTED_SESSION_HISTORY"
    assert not (cdir / "messages.jsonl").exists()


@pytest.mark.asyncio
async def test_v2_binding_fields_admit_and_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard
    from jiuwenswarm.genesis_workbench import runtime_bridge as wb

    workspace_root = tmp_path / "ws"
    sid = "wb_v2_01"

    bridge = wb.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(wb, "get_workspace_root_dir", lambda: workspace_root)
    monkeypatch.setattr(hs, "get_workspace_root_dir", lambda: workspace_root)
    monkeypatch.setattr(wb, "_active_owner_key", lambda: "owner-v2")
    monkeypatch.setattr(hs, "resolve_active_owner_key", lambda: "owner-v2")
    monkeypatch.setattr(
        wb,
        "get_workbench_store",
        lambda: SimpleNamespace(list_personal_apps=lambda: [
            SimpleNamespace(app_id="app-oa", url="https://oa.example.test"),
        ]),
    )
    monkeypatch.setattr(wb, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(wb, "resolve_workbench_browser_launch", lambda **_: None)

    async def fake_build(*, entry, agent, allowed_origins, collector):
        card = AgentCard(id=f"workbench:{entry.wb_session_id}", name="test", description="test")

        async def stream(inputs):
            yield {"type": "answer", "payload": {"content": "已通过 v2 绑定受理"}}

        return SimpleNamespace(card=card, _react_agent=None, stream=stream)

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    v2_context = {
        "wb_session_id": sid,
        "request_id": sid,
        "context_tab_id": "tab_f8e9f689a30f6a641d6805dd4445d19b",
        "app_id": "app-oa",
        "agent_id": "default-general",
        "mode": "read_only",
        "binding_source": "personal",
        "binding_id": "default-general",
        "app_instance_id": "inst-oa-01",
        "environment": "prod",
        "scene_key": "proof_apply",
        "assistant_ref": {
            "package_key": "pkg-oa",
            "revision_no": 2,
            "content_digest": "sha256:abcdef",
        },
    }
    created = bridge.execution.create_session(v2_context)
    instance_id = created["session_instance_id"]

    turn_payload = {
        **{k: v for k, v in v2_context.items() if k != "request_id"},
        "session_instance_id": instance_id,
        "turn_request_id": "u-v2-req-0001",
        "app_name": "OA 系统",
        "user_prompt": "你好",
        "_require_runtime_instance": True,
    }
    frames = [frame async for frame in bridge.stream_turn(turn_payload)]
    assert any("event: turn.started" in f for f in frames), frames
    assert not any("WORKBENCH_REQUEST_CONFLICT" in f for f in frames), frames

    # Tampered assistant_ref (both value mismatch and invalid non-int revision_no) MUST be rejected with 409 TARGET_CHANGED.
    for bad_ref in (
        {"package_key": "pkg-oa", "revision_no": 99, "content_digest": "sha256:tampered"},
        {"package_key": "pkg-oa", "revision_no": "not-an-int", "content_digest": "sha256:abcdef"},
    ):
        bad_frames = [
            frame async for frame in bridge.stream_turn({
                **turn_payload,
                "turn_request_id": f"u-v2-bad-{bad_ref['revision_no']}",
                "assistant_ref": bad_ref,
            })
        ]
        assert any("WORKBENCH_SESSION_TARGET_CHANGED" in f for f in bad_frames), bad_frames


