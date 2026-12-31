"""Unit tests for Workbench session history persistence, file retention, and @-mention resolution."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest

from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.history_store import (
    DEFAULT_SESSIONS_PAGE_SIZE,
    MAX_SESSIONS_PER_APP,
    claim_session_activity,
    delete_session,
    get_session_detail,
    list_app_deliverables,
    list_app_sessions,
    list_app_sessions_page,
    load_recent_history_turns,
    resolve_mentioned_open_tabs,
    resolve_session_file,
    save_session_snapshot,
    save_session_upload,
    update_session_meta,
)
from jiuwenswarm.genesis_workbench.router import dispatch_genesis_workbench_request
from jiuwenswarm.genesis_workbench.store import WorkbenchStore
from jiuwenswarm.genesis_workbench.workbench_context_rail import WorkbenchContextRail

# Minimal 1x1 transparent PNG
_SAMPLE_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)
_SAMPLE_PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(_SAMPLE_PNG_BYTES).decode("ascii")


class _FakeHandler:
    def __init__(self, method: str, path: str, body: dict | None = None) -> None:
        self.command = method
        self.path = path
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else b""
        self.headers = {
            "Content-Length": str(len(raw)),
            "Host": "127.0.0.1:5173",
            "Origin": "http://127.0.0.1:5173",
            "Sec-Fetch-Site": "same-origin",
        }
        self.rfile = io.BytesIO(raw)
        self.wfile = io.BytesIO()
        self.status = 0
        self.response_headers: dict[str, str] = {}

    def send_response(self, status: int) -> None:
        self.status = status

    def send_header(self, key: str, value: str) -> None:
        self.response_headers[key] = value

    def end_headers(self) -> None:
        return None

    def json_body(self) -> dict:
        return json.loads(self.wfile.getvalue().decode("utf-8"))


def test_history_shows_latest_five_without_deleting_older_sessions(tmp_path: Path) -> None:
    base_dir = tmp_path / "workbench_sessions"
    owner = "owner-a"

    # Save 7 sessions for app-video and 2 sessions for app-oa
    for idx in range(1, 8):
        sid = f"wb_video_{idx:02d}"
        save_session_upload(
            wb_session_id=sid,
            app_id="app-video",
            attachment_id=f"att-{idx}",
            filename=f"report_{idx}.txt",
            raw_bytes=f"hello {idx}".encode("utf-8"),
            owner_key=owner,
            base_dir=base_dir,
        )
        save_session_snapshot(
            wb_session_id=sid,
            app_id="app-video",
            app_name="视频办",
            messages=[
                {
                    "id": f"u-{idx}",
                    "role": "user",
                    "content": f"第 {idx} 次查询行政许可",
                    "createdAt": 1_700_000_000_000 + idx * 1000,
                },
                {
                    "id": f"a-{idx}",
                    "role": "assistant",
                    "content": f"第 {idx} 次结果",
                    "createdAt": 1_700_000_000_500 + idx * 1000,
                    "screenshots": [
                        {
                            "dataUrl": _SAMPLE_PNG_DATA_URL,
                            "title": f"截图{idx}",
                            "url": "https://poc.example/video",
                            "capturedAt": 1_700_000_000_500 + idx * 1000,
                        }
                    ],
                },
            ],
            owner_key=owner,
            base_dir=base_dir,
        )

    for idx in range(1, 3):
        save_session_snapshot(
            wb_session_id=f"wb_oa_{idx:02d}",
            app_id="app-oa",
            app_name="OA系统",
            messages=[{"id": f"u-{idx}", "role": "user", "content": f"OA任务 {idx}", "createdAt": 1000 + idx}],
            owner_key=owner,
            base_dir=base_dir,
        )

    video_sessions = list_app_sessions("app-video", owner_key=owner, base_dir=base_dir)
    oa_sessions = list_app_sessions("app-oa", owner_key=owner, base_dir=base_dir)
    paged_first = list_app_sessions_page("app-video", owner_key=owner, limit=5, offset=0, base_dir=base_dir)
    paged_second = list_app_sessions_page("app-video", owner_key=owner, limit=5, offset=5, base_dir=base_dir)

    assert len(video_sessions) == 7
    assert paged_first["total"] == 7
    assert paged_first["has_more"] is True
    assert paged_first["next_offset"] == 5
    assert [s["wb_session_id"] for s in paged_first["sessions"]] == [
        "wb_video_07",
        "wb_video_06",
        "wb_video_05",
        "wb_video_04",
        "wb_video_03",
    ]
    assert [s["wb_session_id"] for s in paged_second["sessions"]] == [
        "wb_video_02",
        "wb_video_01",
    ]
    assert paged_second["has_more"] is False
    assert len(oa_sessions) == 2

    # The list limit must not destroy evidence or user assets.
    assert (base_dir / "wb_video_01" / "uploads").is_dir()
    assert (base_dir / "wb_video_02" / "screenshots").is_dir()
    assert (base_dir / "wb_video_07" / "uploads").is_dir()
    assert (base_dir / "wb_video_07" / "screenshots").is_dir()


def test_history_pagination_search_source_filter_pin_rename_and_deliverables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base_dir = tmp_path / "workbench_sessions"
    owner = "owner-full-history"
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.history_store.resolve_active_owner_key", lambda: owner)
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.history_store._sessions_root", lambda base=None: (base or base_dir))
    base_dir.mkdir(parents=True, exist_ok=True)

    # Seed 8 sessions spanning official / shared / personal and with/without deliverables.
    sources = ["official", "shared", "personal", "official", "personal", "official", "shared", "personal"]
    for idx, src in enumerate(sources, start=1):
        sid = f"wb_full_{idx:02d}"
        sdir = base_dir / sid
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "binding.json").write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "owner": owner,
                    "app_id": "app-gov",
                    "binding_source": src,
                    "binding_id": f"bind-{src}",
                }
            ),
            encoding="utf-8",
        )
        artifacts = (
            [
                {
                    "filename": f"gov_report_{idx:02d}.xlsx",
                    "size_bytes": 1024 * idx,
                    "file_path": str(sdir / "artifacts" / f"gov_report_{idx:02d}.xlsx"),
                }
            ]
            if idx % 2 == 0
            else []
        )
        save_session_snapshot(
            wb_session_id=sid,
            app_id="app-gov",
            app_name="政务平台",
            agent_id=f"agent-{src}",
            agent_name=f"助理-{src}",
            messages=[
                {"id": f"u-{idx}", "role": "user", "content": f"第 {idx} 次政务统计", "createdAt": 1_700_000_000_000 + idx * 1000},
                {"id": f"a-{idx}", "role": "assistant", "content": "已完成", "createdAt": 1_700_000_000_500 + idx * 1000, "artifacts": artifacts},
            ],
            owner_key=owner,
            base_dir=base_dir,
        )

    # Pin and rename an older session without mutating updated_at.
    before = get_session_detail("wb_full_02", owner_key=owner, base_dir=base_dir)["session"]
    updated = update_session_meta(
        "wb_full_02",
        title="11月证明考核月报（置顶）",
        pinned=True,
        owner_key=owner,
        base_dir=base_dir,
    )
    assert updated["title"] == "11月证明考核月报（置顶）"
    assert updated["title_custom"] is True
    assert updated["pinned"] is True
    assert updated["updated_at"] == before["updated_at"]

    # Subsequent snapshot save must preserve custom title and pinned state.
    resaved = save_session_snapshot(
        wb_session_id="wb_full_02",
        app_id="app-gov",
        app_name="政务平台",
        agent_id="agent-shared",
        agent_name="助理-shared",
        messages=[
            {"id": "u-2", "role": "user", "content": "追问一句", "createdAt": 1_700_000_002_000},
        ],
        owner_key=owner,
        base_dir=base_dir,
    )["session"]
    assert resaved["title"] == "11月证明考核月报（置顶）"
    assert resaved["pinned"] is True

    # Pinned session sorts first, and pagination returns all 8 without 5-item truncation.
    page = list_app_sessions_page("app-gov", owner_key=owner, limit=DEFAULT_SESSIONS_PAGE_SIZE, base_dir=base_dir)
    assert page["total"] == 8
    assert page["sessions"][0]["wb_session_id"] == "wb_full_02"
    assert page["storage_summary"]["app_total_bytes"] > 0

    # Source & query & has_files filters work via HTTP router too.
    h_search = _FakeHandler("GET", "/api/genesis/workbench/sessions?app_id=app-gov&binding_source=official&has_files=true&q=gov_report_06")
    assert dispatch_genesis_workbench_request(h_search, urlparse(h_search.path)) is True
    assert h_search.status == 200
    body = h_search.json_body()
    assert [s["wb_session_id"] for s in body["sessions"]] == ["wb_full_06"]

    # Deliverables aggregation returns only sessions with files, and never truncates at 4-preview cache cap.
    save_session_snapshot(
        wb_session_id="wb_full_08",
        app_id="app-gov",
        app_name="政务平台",
        agent_id="agent-personal",
        agent_name="助理-personal",
        messages=[
            {"id": "u-8", "role": "user", "content": "批量产出6个报表", "createdAt": 1_700_000_008_000},
            {
                "id": "a-8",
                "role": "assistant",
                "content": "已生成6个报表",
                "createdAt": 1_700_000_008_500,
                "artifacts": [
                    {"filename": f"gov_batch_{i:02d}.xlsx", "size_bytes": 512 * i}
                    for i in range(1, 7)
                ],
            },
        ],
        owner_key=owner,
        base_dir=base_dir,
    )
    session_08_summary = next(
        s for s in list_app_sessions_page("app-gov", owner_key=owner, base_dir=base_dir)["sessions"]
        if s["wb_session_id"] == "wb_full_08"
    )
    assert len(session_08_summary["deliverable_previews"]) == 4

    h_deliv = _FakeHandler("GET", "/api/genesis/workbench/sessions/deliverables?app_id=app-gov")
    assert dispatch_genesis_workbench_request(h_deliv, urlparse(h_deliv.path)) is True
    assert h_deliv.status == 200
    deliv_body = h_deliv.json_body()
    assert deliv_body["total"] == 8  # wb_full_04 (1) + wb_full_06 (1) + wb_full_08 (6)
    assert {d["filename"] for d in deliv_body["deliverables"]} == {
        "gov_report_04.xlsx",
        "gov_report_06.xlsx",
        "gov_batch_01.xlsx",
        "gov_batch_02.xlsx",
        "gov_batch_03.xlsx",
        "gov_batch_04.xlsx",
        "gov_batch_05.xlsx",
        "gov_batch_06.xlsx",
    }

    # PATCH rejects invalid payload and cross-owner updates.
    h_bad = _FakeHandler("PATCH", "/api/genesis/workbench/sessions/wb_full_02", {"title": "   "})
    assert dispatch_genesis_workbench_request(h_bad, urlparse(h_bad.path)) is True
    assert h_bad.status == 400
    assert h_bad.json_body()["error"]["code"] == "INVALID_SESSION_TITLE"

    with pytest.raises(WorkbenchError) as cross_exc:
        update_session_meta("wb_full_02", pinned=False, owner_key="other-owner", base_dir=base_dir)
    assert cross_exc.value.code == "WORKBENCH_SESSION_NOT_FOUND"

    # Pinned session must be protected from automatic idle dataset expiration.
    from jiuwenswarm.genesis_workbench.storage_manager import _expire_idle_data

    pinned_ds = base_dir / "wb_full_02" / "work" / "datasets" / "ds_pinned"
    pinned_ds.mkdir(parents=True, exist_ok=True)
    (pinned_ds / "records.jsonl").write_text('{"id":1}\n', encoding="utf-8")
    _expire_idle_data(base_dir / "wb_full_02", owner, days=0)
    assert pinned_ds.is_dir()


def test_history_prune_and_delete_keep_inflight_session_files(tmp_path: Path) -> None:
    kwargs = {"base_dir": tmp_path, "owner_key": "owner-a", "app_id": "orders", "app_name": "Orders"}
    messages = [{"role": "user", "content": "读取订单", "createdAt": 1, "id": "msg"}]
    save_session_snapshot(wb_session_id="wb_old", messages=messages, **kwargs)
    with claim_session_activity("wb_old", base_dir=tmp_path):
        save_session_snapshot(wb_session_id="wb_new", messages=messages, **kwargs)
        with pytest.raises(WorkbenchError) as exc:
            delete_session("wb_old", owner_key="owner-a", base_dir=tmp_path)
        assert exc.value.code == "WORKBENCH_TURN_BUSY"
        assert (tmp_path / "wb_old" / "binding.json").is_file()
    assert delete_session("wb_old", owner_key="owner-a", base_dir=tmp_path)["deleted"]


def test_session_files_externalization_owner_isolation_and_existence_flags(tmp_path: Path) -> None:
    base_dir = tmp_path / "workbench_sessions"
    owner_a = "owner-a"
    owner_b = "owner-b"
    sid = "wb_assets_01"

    upload_info = save_session_upload(
        wb_session_id=sid,
        app_id="app-video",
        attachment_id="att-01",
        filename="审批清单.txt",
        raw_bytes="行政许可测试清单".encode("utf-8"),
        owner_key=owner_a,
        base_dir=base_dir,
    )
    artifact_dir = base_dir / sid / "artifacts"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    artifact_file = artifact_dir / "exported_report.xlsx"
    artifact_file.write_bytes(b"fake-xlsx-content")
    missing_file = artifact_dir / "deleted_report.docx"
    outside_secret = tmp_path / "outside_untrusted_secret.txt"
    outside_secret.write_text("should-not-be-probed", encoding="utf-8")

    saved = save_session_snapshot(
        wb_session_id=sid,
        app_id="app-video",
        app_name="视频办",
        referenced_apps=[{"app_id": "app-oa", "title": "OA"}],
        messages=[
            {
                "id": "u-1",
                "role": "user",
                "content": "结合附件核对 @OA 数据",
                "createdAt": 1000,
                "attachments": [
                    {
                        "attachment_id": "att-01",
                        "filename": "审批清单.txt",
                        "char_count": 8,
                        "local_path": upload_info["local_path"],
                        "download_url": upload_info["download_url"],
                        "source": "upload",
                    }
                ],
            },
            {
                "id": "a-1",
                "role": "assistant",
                "content": "核对完成并导出两份文件",
                "createdAt": 2000,
                "artifacts": [
                    {"kind": "excel", "filename": "exported_report.xlsx", "file_path": str(artifact_file)},
                    {"kind": "docx", "filename": "deleted_report.docx", "file_path": str(missing_file)},
                    {"kind": "file", "filename": "outside_untrusted_secret.txt", "file_path": str(outside_secret)},
                ],
                "screenshots": [
                    {"dataUrl": _SAMPLE_PNG_DATA_URL, "title": "核对截图", "url": "https://poc/1", "capturedAt": 2000}
                ],
            },
        ],
        owner_key=owner_a,
        base_dir=base_dir,
    )

    shot_url = saved["messages"][1]["screenshots"][0]["dataUrl"]
    assert shot_url.startswith(f"/api/genesis/workbench/sessions/{sid}/files/screenshots/shot_")
    assert saved["session"]["attachment_count"] == 1
    assert saved["session"]["artifact_count"] == 3
    assert saved["session"]["screenshot_count"] == 1
    assert saved["session"]["referenced_apps"] == [{"app_id": "app-oa", "title": "OA"}]

    detail = get_session_detail(sid, owner_key=owner_a, base_dir=base_dir)
    assert detail["messages"][0]["attachments"][0]["file_exists"] is True
    assert detail["messages"][1]["artifacts"][0]["file_exists"] is True
    assert detail["messages"][1]["artifacts"][1]["file_exists"] is False
    # Existing file outside trusted roots must NOT be reported as existing (prevents file-existence oracle).
    assert detail["messages"][1]["artifacts"][2]["file_exists"] is False

    # Uploaded file and screenshot can be resolved by owner_a.
    stored_shot_name = shot_url.rsplit("/", 1)[-1]
    shot_path, shot_mime = resolve_session_file(sid, "screenshots", stored_shot_name, owner_key=owner_a, base_dir=base_dir)
    assert shot_mime == "image/png"
    assert shot_path.read_bytes() == _SAMPLE_PNG_BYTES

    upload_path, _mime = resolve_session_file(
        sid,
        "uploads",
        upload_info["stored_name"],
        owner_key=owner_a,
        base_dir=base_dir,
    )
    assert upload_path.read_text(encoding="utf-8") == "行政许可测试清单"

    # Cross-owner access and path traversal must be rejected.
    with pytest.raises(WorkbenchError) as exc_owner:
        get_session_detail(sid, owner_key=owner_b, base_dir=base_dir)
    assert exc_owner.value.status == 404

    with pytest.raises(WorkbenchError) as exc_cat:
        resolve_session_file(sid, "work", "binding.json", owner_key=owner_a, base_dir=base_dir)
    assert exc_cat.value.status == 404

    with pytest.raises(WorkbenchError) as exc_trav:
        resolve_session_file(sid, "uploads", "../binding.json", owner_key=owner_a, base_dir=base_dir)
    assert exc_trav.value.status == 400

    # Cold-restart history summary loads turns and file names cleanly.
    turns = load_recent_history_turns(base_dir / sid, limit=6)
    assert len(turns) == 2
    assert any("审批清单.txt" in f for f in turns[0]["files"])
    assert any("exported_report.xlsx" in f for f in turns[1]["files"])

    deleted = delete_session(sid, owner_key=owner_a, base_dir=base_dir)
    assert deleted["deleted"] is True
    assert not (base_dir / sid).exists()


def test_resolve_mentioned_open_tabs_strictly_matches_opened_tabs_only() -> None:
    open_tabs = [
        {"app_id": "app-video", "title": "视频办", "url": "https://poc.example/video"},
        {"app_id": "app-studio", "title": "启元AI Studio", "url": "https://poc.example/studio"},
        {"app_id": "app-qiyuan", "title": "启元", "url": "https://poc.example/qiyuan"},
        {"app_id": "app-oa", "title": "OA系统", "url": "https://poc.example/oa"},
    ]

    # Longest match wins ("启元AI Studio" beats "启元"); ignores emails, self tab, and unopened systems.
    merged, mentioned = resolve_mentioned_open_tabs(
        "请把当前页面和 @启元AI Studio 以及 @OA系统 的记录核对，忽略 test@oa系统.com 和 @未打开财务系统 以及 @视频办",
        open_tabs,
        referenced_tabs=[{"app_id": "app-oa", "title": "OA系统", "snapshot": {"title": "OA"}}],
        current_app_id="app-video",
    )

    assert [item["app_id"] for item in mentioned] == ["app-studio", "app-oa"]
    assert len(merged) == 2
    by_id = {item["app_id"]: item for item in merged}
    assert by_id["app-oa"]["snapshot"] == {"title": "OA"}
    assert by_id["app-oa"]["mentioned_by_at"] is True
    assert by_id["app-studio"]["mentioned_by_at"] is True
    assert "app-qiyuan" not in by_id


def test_context_rail_injects_mentioned_tabs_and_prior_history() -> None:
    rail = WorkbenchContextRail()
    rail.set_turn_context(
        app_id="app-video",
        app_name="视频办",
        exec_mode="read_only",
        mentioned_tabs=[{"app_id": "app-oa", "title": "OA系统", "url": "https://oa.example"}],
        referenced_tabs=[{"app_id": "app-oa", "title": "OA系统", "mentioned_by_at": True}],
        prior_history=[
            {"role": "user", "content": "导出吉安市台账", "files": ["附件:清单.xlsx"]},
            {"role": "assistant", "content": "已导出完成", "files": ["Excel:台账.xlsx(/tmp/a.xlsx)"]},
        ],
    )
    assert "@OA系统" in rail._turn_context_text
    assert "app_id=app-oa" in rail._turn_context_text
    assert "<previous_conversation_history>" in rail._turn_context_text
    assert "导出吉安市台账" in rail._turn_context_text
    assert "台账.xlsx" in rail._turn_context_text


def test_router_session_endpoints_and_parse_file_persistence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sessions_root = tmp_path / "workbench_sessions"
    monkeypatch.setattr(
        "jiuwenswarm.genesis_workbench.history_store._sessions_root",
        lambda base_dir=None: (sessions_root.mkdir(parents=True, exist_ok=True) or sessions_root),
    )
    monkeypatch.setattr(
        "jiuwenswarm.genesis_workbench.history_store.resolve_active_owner_key",
        lambda: "test-owner",
    )
    store = WorkbenchStore(base_dir=tmp_path / "workbench")
    platform = SimpleNamespace()

    # 1. Upload & parse file bound to wb_router_01
    b64_txt = base64.b64encode("第一行测试内容\n第二行测试内容".encode("utf-8")).decode("ascii")
    h_upload = _FakeHandler(
        "POST",
        "/api/genesis/workbench/assistant/parse-file",
        {
            "filename": "核对材料.txt",
            "content_base64": b64_txt,
            "wb_session_id": "wb_router_01",
            "app_id": "app-video",
        },
    )
    assert dispatch_genesis_workbench_request(h_upload, urlparse(h_upload.path), store=store, platform_client=platform)
    assert h_upload.status == 200
    att = h_upload.json_body()["attachment"]
    assert Path(att["local_path"]).is_file()
    assert att["download_url"].startswith("/api/genesis/workbench/sessions/wb_router_01/files/uploads/")

    # 2. Save session snapshot via PUT
    h_put = _FakeHandler(
        "PUT",
        "/api/genesis/workbench/sessions/wb_router_01",
        {
            "app_id": "app-video",
            "app_name": "视频办",
            "agent_id": "default-general",
            "agent_name": "通用 AI 助手",
            "messages": [
                {
                    "id": "u-1",
                    "role": "user",
                    "content": "读取附件并截图",
                    "createdAt": 1000,
                    "attachments": [att],
                },
                {
                    "id": "a-1",
                    "role": "assistant",
                    "content": "已完成",
                    "createdAt": 2000,
                    "screenshots": [{"dataUrl": _SAMPLE_PNG_DATA_URL, "title": "页面", "url": "https://x", "capturedAt": 2000}],
                },
            ],
        },
    )
    assert dispatch_genesis_workbench_request(h_put, urlparse(h_put.path), store=store, platform_client=platform)
    assert h_put.status == 200
    saved_body = h_put.json_body()
    shot_url = saved_body["messages"][1]["screenshots"][0]["dataUrl"]

    # 3. List sessions via GET
    h_list = _FakeHandler("GET", "/api/genesis/workbench/sessions?app_id=app-video&limit=5")
    assert dispatch_genesis_workbench_request(h_list, urlparse(h_list.path), store=store, platform_client=platform)
    assert h_list.status == 200
    assert len(h_list.json_body()["sessions"]) == 1

    # 4. Fetch persisted screenshot file via GET
    h_file = _FakeHandler("GET", shot_url)
    assert dispatch_genesis_workbench_request(h_file, urlparse(h_file.path), store=store, platform_client=platform)
    assert h_file.status == 200
    assert h_file.response_headers["Content-Type"] == "image/png"
    assert h_file.wfile.getvalue() == _SAMPLE_PNG_BYTES

    # 5. Delete session via DELETE
    h_del = _FakeHandler("DELETE", "/api/genesis/workbench/sessions/wb_router_01")
    assert dispatch_genesis_workbench_request(h_del, urlparse(h_del.path), store=store, platform_client=platform)
    assert h_del.status == 200
    assert h_del.json_body()["deleted"] is True


def test_archive_and_download_workbench_session_artifacts_enforces_owner_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.genesis_automation.excel_exporter import (
        archive_run_artifact_to_library,
        resolve_workbench_artifact_for_user,
    )

    workspace_root = tmp_path / "workspace"
    session_dir = workspace_root / "workbench_sessions" / "wb_owned_01"
    artifacts_dir = session_dir / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "binding.json").write_text(
        json.dumps({"app_id": "app-video", "owner": "owner-a"}),
        encoding="utf-8",
    )
    docx_file = artifacts_dir / "统计说明.docx"
    docx_file.write_bytes(b"PK-fake-docx-bytes-12345")

    foreign_dir = workspace_root / "workbench_sessions" / "wb_foreign_02" / "artifacts"
    foreign_dir.mkdir(parents=True, exist_ok=True)
    (workspace_root / "workbench_sessions" / "wb_foreign_02" / "binding.json").write_text(
        json.dumps({"app_id": "app-video", "owner": "owner-b"}),
        encoding="utf-8",
    )
    foreign_file = foreign_dir / "secret.docx"
    foreign_file.write_bytes(b"foreign-secret")

    monkeypatch.setattr("jiuwenswarm.common.paths.get_workspace_root_dir", lambda: workspace_root)
    lib_root = tmp_path / "library"
    runs_base = tmp_path / "runs"

    # Owner A can archive & download DOCX from their workbench_sessions/<sid>/artifacts/
    resolved = resolve_workbench_artifact_for_user(
        str(docx_file),
        runs_base_dir=runs_base,
        owner_key="owner-a",
    )
    assert resolved == docx_file.resolve()

    archived = archive_run_artifact_to_library(
        file_path=str(docx_file),
        app_name="视频办",
        runs_base_dir=runs_base,
        library_root=lib_root,
        owner_key="owner-a",
    )
    assert archived["name"] == "统计说明.docx"
    assert (lib_root / archived["path"]).read_bytes() == b"PK-fake-docx-bytes-12345"

    # Owner A cannot archive/download Owner B's session artifact
    with pytest.raises(WorkbenchError) as exc_foreign:
        resolve_workbench_artifact_for_user(
            str(foreign_file),
            runs_base_dir=runs_base,
            owner_key="owner-a",
        )
    assert exc_foreign.value.status == 403


def test_load_recent_history_turns_summarizes_step_trace_and_normalizes_seed_messages(tmp_path: Path) -> None:
    from jiuwenswarm.genesis_workbench.runtime_bridge import _build_seed_messages_from_history

    base_dir = tmp_path / "workbench_sessions"
    sid = "wb_step_summary_01"
    save_session_snapshot(
        wb_session_id=sid,
        app_id="app-gov",
        app_name="政务数据协同平台",
        owner_key="owner-a",
        base_dir=base_dir,
        messages=[
            {"id": "a0", "role": "assistant", "content": "孤立开头助手消息"},
            {"id": "u1", "role": "user", "content": "统计当前页数据"},
            {
                "id": "a1",
                "role": "assistant",
                "content": "已统计完毕，共 46 行。",
                "stepTrace": [
                    {"step": 1, "type": "click", "label": "browser_click", "status": "done", "result": "浏览器工具执行成功"},
                    {"step": 2, "type": "visual", "label": "视觉观察当前页面", "status": "done", "result": "46行"},
                    {"step": 3, "type": "click", "label": "导出按钮", "status": "error", "result": ""},
                ],
            },
            {"id": "u2", "role": "user", "content": "继续导出"},
        ],
    )

    turns = load_recent_history_turns(base_dir / sid, limit=12)
    assert len(turns) == 4
    assistant_turn = turns[2]
    assert "steps" in assistant_turn
    assert "视觉观察当前页面(46行)" in assistant_turn["steps"]
    assert "导出按钮(失败)" in assistant_turn["steps"]
    assert "浏览器工具执行成功" not in assistant_turn["steps"]

    seeded = _build_seed_messages_from_history(turns)
    # Leading orphan assistant dropped; trailing orphan user closed with placeholder assistant.
    assert [m.role for m in seeded] == ["user", "assistant", "user", "assistant"]
    assert seeded[0].content == "统计当前页数据"
    assert "视觉观察当前页面(46行)" in seeded[1].content
    assert seeded[2].content == "继续导出"
    assert "未完成" in seeded[3].content


@pytest.mark.parametrize("from_library", [False, True])
async def test_workbench_defers_attachment_ocr_until_the_agent_requests_it(tmp_path, monkeypatch, from_library):
    from jiuwenswarm.genesis_workbench import file_parser, history_store, runtime_bridge as wb, vision_ocr

    workspace = tmp_path / "workspace"
    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: workspace)
    monkeypatch.setattr(history_store, "resolve_active_owner_key", lambda: "test-owner")
    monkeypatch.setattr(wb, "get_workspace_root_dir", lambda: workspace)
    monkeypatch.setattr(wb, "_active_owner_key", lambda: "test-owner")
    monkeypatch.setattr(wb, "_resolve_read_targets", lambda *_: {})
    monkeypatch.setattr(wb, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(wb, "resolve_workbench_browser_launch", lambda **_: None)
    vision_calls = []

    def recognize(messages):
        vision_calls.append(messages)
        return "测试图片内容"

    monkeypatch.setattr(vision_ocr, "_default_vision_caller", recognize)
    sid = "wb_deferred_attachment"
    upload = {"filename": "picture.png", "content_base64": _SAMPLE_PNG_DATA_URL}
    if from_library:
        library = tmp_path / "library"
        library.mkdir()
        (library / "picture.png").write_bytes(_SAMPLE_PNG_BYTES)
        monkeypatch.setattr(file_parser, "get_library_root", lambda: library)
        upload = {"local_path": "picture.png", "source": "library"}
    handler = _FakeHandler("POST", "/api/genesis/workbench/assistant/parse-file", {
        **upload, "wb_session_id": sid, "app_id": "app-demo", "defer_image_ocr": True,
    })
    assert dispatch_genesis_workbench_request(
        handler, urlparse(handler.path), store=WorkbenchStore(base_dir=tmp_path / "workbench"),
        platform_client=SimpleNamespace(),
    )
    assert handler.status == 200
    attachment = handler.json_body()["attachment"]
    assert attachment["image_ocr_pending"] is True
    assert not attachment["ocr_used"] and attachment["text_excerpt"] == ""
    assert Path(attachment["local_path"]).read_bytes() == _SAMPLE_PNG_BYTES
    assert vision_calls == []

    bridge = wb.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(bridge, "_build_model", object)
    observed = {}

    def create_agent(_model, *, tools, rails, **_kwargs):
        ocr_tool = next(tool for tool in tools if tool.card.name == "workbench_ocr_image_attachment")

        async def stream(inputs):
            query = inputs["query"]
            observed[query] = rails[0]._turn_context_text
            if query != "只把图片作为附件":
                observed[query + "_result"] = json.loads(await ocr_tool.invoke({"attachment_id": attachment["attachment_id"]}))
            yield {"type": "answer", "payload": {"content": "完成"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(wb, "create_deep_agent", create_agent)
    request = {"wb_session_id": sid, "app_id": "app-demo", "mode": "read_only"}
    try:
        _ = [frame async for frame in bridge.stream_turn({
            **request, "user_prompt": "只把图片作为附件", "attachments": [attachment],
        })]
        assert attachment["attachment_id"] in observed["只把图片作为附件"]
        assert _SAMPLE_PNG_DATA_URL not in observed["只把图片作为附件"]
        assert vision_calls == []
        _ = [frame async for frame in bridge.stream_turn({
            **request, "user_prompt": "识别图片文字", "attachments": [attachment],
        })]
        assert observed["识别图片文字_result"]["text_excerpt"] == "测试图片内容"
        assert len(vision_calls) == 1
        _ = [frame async for frame in bridge.stream_turn({**request, "user_prompt": "没有附件"})]
        assert observed["没有附件_result"]["code"] == "IMAGE_ATTACHMENT_NOT_AVAILABLE"
        assert len(vision_calls) == 1
    finally:
        await bridge._destroy_session(sid)


async def test_runtime_bridge_seeds_cold_history_into_context_engine_across_turns_without_duplication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openjiuwen.core.context_engine import ContextEngine
    from openjiuwen.core.foundation.llm import AssistantMessage, UserMessage
    from openjiuwen.core.session.agent import create_agent_session
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard

    from jiuwenswarm.genesis_workbench import runtime_bridge as wb

    workspace_root = tmp_path / "workspace"
    sessions_root = workspace_root / "workbench_sessions"
    sid = f"wb_seed_persist_{tmp_path.name}"
    save_session_snapshot(
        wb_session_id=sid,
        app_id="app-gov",
        app_name="政务数据协同平台",
        owner_key="owner-seed",
        base_dir=sessions_root,
        messages=[
            {"id": "u1", "role": "user", "content": "先查第一页有几行"},
            {
                "id": "a1",
                "role": "assistant",
                "content": "当前页有 10 行数据。",
                "stepTrace": [
                    {"step": 1, "type": "visual", "label": "视觉观察当前页面", "status": "done", "result": "10行"},
                ],
            },
        ],
    )

    bridge = wb.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(wb, "get_workspace_root_dir", lambda: workspace_root)
    monkeypatch.setattr(wb, "_active_owner_key", lambda: "owner-seed")
    monkeypatch.setattr(
        wb,
        "get_workbench_store",
        lambda: SimpleNamespace(list_personal_apps=lambda: [
            SimpleNamespace(app_id="app-gov", url="https://gov.example.test"),
        ]),
    )
    monkeypatch.setattr(wb, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(wb, "resolve_workbench_browser_launch", lambda **_: None)

    observed_turns: list[dict[str, Any]] = []
    build_count = 0

    async def fake_build(*, entry, agent, allowed_origins, collector):
        nonlocal build_count
        build_count += 1
        engine = ContextEngine()
        card = AgentCard(id=f"workbench:{entry.wb_session_id}", name="test", description="test")
        react_agent = SimpleNamespace(context_engine=engine, _config=SimpleNamespace(context_processors=None))

        async def stream(inputs):
            session = create_agent_session(session_id=inputs["conversation_id"], card=card)
            await session.pre_run()
            context = await engine.create_context(session=session)
            before_msgs = [(m.role, m.content) for m in context.get_messages()]
            observed_turns.append({
                "query": inputs["query"],
                "before_msgs": before_msgs,
                "prompt_has_prior_history": "<previous_conversation_history>" in entry.context_rail._turn_context_text,
            })
            await context.add_messages([
                UserMessage(content=inputs["query"]),
                AssistantMessage(content=f"已回复:{inputs['query']}"),
            ])
            await engine.save_contexts(session)
            await session.post_run()
            yield {"type": "answer", "payload": {"content": f"已回复:{inputs['query']}"}}

        return SimpleNamespace(card=card, _react_agent=react_agent, stream=stream)

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    # Turn 1 (cold start from disk): seeds ContextEngine cleanly and does not duplicate into prompt rail.
    frames_1 = [
        frame async for frame in bridge.stream_turn({
            "wb_session_id": sid,
            "app_id": "app-gov",
            "mode": "read_only",
            "user_prompt": "第二轮追问",
        })
    ]
    assert any("turn.done" in f for f in frames_1)

    # Turn 2 (hot follow-up): seeded history MUST still be present alongside Turn 1.
    frames_2 = [
        frame async for frame in bridge.stream_turn({
            "wb_session_id": sid,
            "app_id": "app-gov",
            "mode": "read_only",
            "user_prompt": "第三轮追问",
        })
    ]
    assert any("turn.done" in f for f in frames_2)

    # Turn 3 (mode switch rebuilds DeepAgent in same process): checkpointer restores without duplicating.
    frames_3 = [
        frame async for frame in bridge.stream_turn({
            "wb_session_id": sid,
            "app_id": "app-gov",
            "mode": "guided_auto",
            "user_prompt": "切协同后继续",
        })
    ]
    assert any("turn.done" in f for f in frames_3)

    assert build_count == 2
    assert observed_turns[0]["prompt_has_prior_history"] is False
    assert [role for role, _ in observed_turns[0]["before_msgs"]] == ["user", "assistant"]
    assert "先查第一页有几行" in observed_turns[0]["before_msgs"][0][1]
    assert "视觉观察当前页面(10行)" in observed_turns[0]["before_msgs"][1][1]

    # Turn 2 retains BOTH cold-seeded Turn 0 AND live Turn 1!
    assert observed_turns[1]["prompt_has_prior_history"] is False
    assert [role for role, _ in observed_turns[1]["before_msgs"]] == ["user", "assistant", "user", "assistant"]
    assert observed_turns[1]["before_msgs"][2] == ("user", "第二轮追问")

    # Turn 3 (rebuilt DeepAgent after mode switch) retains all 3 prior turns with ZERO duplication!
    assert observed_turns[2]["prompt_has_prior_history"] is False
    assert [role for role, _ in observed_turns[2]["before_msgs"]] == [
        "user", "assistant", "user", "assistant", "user", "assistant",
    ]
    assert observed_turns[2]["before_msgs"][4] == ("user", "第三轮追问")


async def test_runtime_bridge_fallback_retains_prior_history_when_context_engine_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.genesis_workbench import runtime_bridge as wb

    workspace_root = tmp_path / "workspace"
    sessions_root = workspace_root / "workbench_sessions"
    sid = "wb_fallback_history_01"
    save_session_snapshot(
        wb_session_id=sid,
        app_id="app-gov",
        app_name="政务数据协同平台",
        owner_key="owner-fb",
        base_dir=sessions_root,
        messages=[
            {"id": "u1", "role": "user", "content": "冷启动历史问题"},
            {"id": "a1", "role": "assistant", "content": "冷启动历史回答"},
        ],
    )

    bridge = wb.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(wb, "get_workspace_root_dir", lambda: workspace_root)
    monkeypatch.setattr(wb, "_active_owner_key", lambda: "owner-fb")
    monkeypatch.setattr(wb, "get_workbench_store", lambda: SimpleNamespace(list_personal_apps=lambda: []))
    monkeypatch.setattr(wb, "_list_app_skills_catalog", lambda *_: [])

    seen_prompts: list[str] = []

    async def fake_build(*, entry, agent, allowed_origins, collector):
        async def stream(_inputs):
            seen_prompts.append(entry.context_rail._turn_context_text)
            yield {"type": "answer", "payload": {"content": "ok"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    for q in ("第一轮", "第二轮"):
        frames = [
            frame async for frame in bridge.stream_turn({
                "wb_session_id": sid,
                "app_id": "app-gov",
                "mode": "read_only",
                "user_prompt": q,
            })
        ]
        assert any("turn.done" in f for f in frames)

    assert len(seen_prompts) == 2
    assert "<previous_conversation_history>" in seen_prompts[0]
    assert "冷启动历史问题" in seen_prompts[0]
    assert "<previous_conversation_history>" in seen_prompts[1]
    assert "冷启动历史问题" in seen_prompts[1]


async def test_runtime_bridge_marks_unverified_scope_incomplete_despite_model_success(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench import runtime_bridge as wb
    from jiuwenswarm.genesis_workbench.workbench_toolset import build_workbench_host_tools

    origin = "https://orders.example.test"
    bridge = wb.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(wb, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(wb, "_active_owner_key", lambda: "test-owner")
    monkeypatch.setattr(wb, "get_workbench_store", lambda: SimpleNamespace(list_personal_apps=lambda: []))
    monkeypatch.setattr(wb, "_list_app_skills_catalog", lambda *_: [])

    async def fake_build(*, entry, agent, allowed_origins, collector):
        async def stream(_inputs):
            collector.allowed_origins = [origin]
            collector.browser_snapshot_available = True

            async def read_browser(tool, args):
                assert tool == "workbench_capture_api"
                return True, json.dumps({
                    "ok": True, "source_url": origin + "/orders", "records": [{"id": "A"}],
                    "coverage": {"status": "unknown", "captured_rows": 1, "expected_rows": 1},
                })

            collector.read_registered_browser = read_browser
            tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
            await tools["workbench_capture_api_dataset"].invoke({
                "req_id": "p1", "dataset_name": "Orders", "fetch_all_pages": True,
            })
            yield {"type": "answer", "payload": {"content": "全量统计已完成"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)
    frames = [frame async for frame in bridge.stream_turn({
        "wb_session_id": "wb_orders_unverified", "app_id": "orders", "mode": "guided_auto", "user_prompt": "读取全部",
    })]
    assert frames[-1].startswith("event: turn.incomplete")
    assert "WORKBENCH_FULL_SCOPE_UNVERIFIED" in frames[-1]
    assert '"discard_summary": true' in frames[-1]
    assert not any("全量统计已完成" in frame for frame in frames)
    assert not any(frame.startswith("event: turn.done") for frame in frames)


async def test_runtime_bridge_emits_structured_reasoning_and_tool_span_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ToolCallInputs

    from jiuwenswarm.genesis_workbench import runtime_bridge as wb

    workspace_root = tmp_path / "workspace"
    bridge = wb.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(wb, "get_workspace_root_dir", lambda: workspace_root)
    monkeypatch.setattr(wb, "_active_owner_key", lambda: "owner-span")
    monkeypatch.setattr(wb, "get_workbench_store", lambda: SimpleNamespace(list_personal_apps=lambda: []))
    monkeypatch.setattr(wb, "_list_app_skills_catalog", lambda *_: [])

    async def fake_build(*, entry, agent, allowed_origins, collector):
        async def stream(_inputs):
            yield {"type": "llm_reasoning", "payload": {"content": "First let me inspect the menu."}}
            yield {"type": "llm_output", "payload": {"content": "先点击左侧菜单查看证明申请。"}}
            call = ToolCallInputs(
                tool_call=SimpleNamespace(id="call_1"),
                tool_name="workbench_browser_wb1__browser_click",
                tool_args={"element": "e19"},
            )
            await entry.context_rail.before_tool_call(AgentCallbackContext(agent=None, inputs=call))
            call.tool_result = {"result": "Clicked menu item"}
            await entry.context_rail.after_tool_call(AgentCallbackContext(agent=None, inputs=call))
            yield {"type": "llm_reasoning", "payload": {"content": "Menu opened, now summarizing."}}
            yield {"type": "llm_usage", "payload": {"content": "ignored usage"}}
            yield {"type": "answer", "payload": {"content": "共统计到 46 条证明申请。"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    parsed_frames: list[tuple[str, dict[str, Any]]] = []
    async for raw_frame in bridge.stream_turn({
        "wb_session_id": "wb_span_events_01",
        "app_id": "app-gov",
        "mode": "read_only",
        "user_prompt": "统计证明申请",
    }):
        lines = [line for line in raw_frame.splitlines() if line.strip()]
        ev = lines[0].removeprefix("event: ").strip()
        data = json.loads(lines[1].removeprefix("data: ").strip())
        parsed_frames.append((ev, data))

    event_names = [ev for ev, _ in parsed_frames]
    reasoning_frames = [data for ev, data in parsed_frames if ev == "reasoning.delta"]
    text_deltas = [data["delta"] for ev, data in parsed_frames if ev == "text.delta"]
    tool_starts = [data for ev, data in parsed_frames if ev == "tool.start"]
    tool_ends = [data for ev, data in parsed_frames if ev == "tool.end"]
    text_finals = [data["text"] for ev, data in parsed_frames if ev == "text.final"]

    # Reasoning never leaks into text.delta and gets distinct span IDs across tool calls.
    assert len(reasoning_frames) == 2
    assert reasoning_frames[0]["span_id"] != reasoning_frames[1]["span_id"]
    assert all("First let me inspect" not in delta for delta in text_deltas)
    assert all("ignored usage" not in delta for delta in text_deltas)
    assert text_deltas == ["先点击左侧菜单查看证明申请。"]

    # Tool start/end spans pair cleanly with friendly Chinese label & arg preview.
    assert len(tool_starts) == 1
    assert tool_starts[0]["kind"] == "browser"
    assert tool_starts[0]["label"] == "点击页面控件"
    assert "element=e19" in tool_starts[0]["args_preview"]
    assert len(tool_ends) == 1
    assert tool_ends[0]["span_id"] == tool_starts[0]["span_id"]
    assert tool_ends[0]["status"] == "done"
    assert "Clicked menu item" in tool_ends[0]["result_preview"]
    assert text_finals == ["共统计到 46 条证明申请。"]
    assert event_names.index("reasoning.delta") < event_names.index("tool.start") < event_names.index("tool.end")


def test_load_owned_continuation_history_turns_enforces_owner_and_app_isolation_and_strips_paths(
    tmp_path: Path,
) -> None:
    from jiuwenswarm.genesis_workbench.errors import WorkbenchError
    from jiuwenswarm.genesis_workbench.history_store import (
        load_owned_continuation_history_turns,
        load_recent_history_turns,
        save_session_snapshot,
    )

    base = tmp_path / "sessions"
    save_session_snapshot(
        wb_session_id="wb_cont_src_01",
        app_id="app-gov",
        app_name="政务平台",
        owner_key="owner-a",
        base_dir=base,
        messages=[
            {"id": "u1", "role": "user", "content": "统计证明申请并生成报告", "createdAt": 1000},
            {
                "id": "a1",
                "role": "assistant",
                "content": "已生成报告",
                "createdAt": 2000,
                "artifacts": [
                    {
                        "kind": "docx",
                        "filename": "数据统计分析报告.docx",
                        "file_path": "/secret/host/wb_cont_src_01/artifacts/report.docx",
                    },
                ],
            },
        ],
    )

    # Same owner + same app succeeds and strips source-session filesystem paths.
    turns = load_owned_continuation_history_turns(
        "wb_cont_src_01",
        owner_key="owner-a",
        app_id="app-gov",
        base_dir=base,
    )
    assert len(turns) == 2
    assert turns[0]["role"] == "user"
    assert turns[1]["files"] == ["产物:数据统计分析报告.docx"]
    assert "/secret/host/" not in str(turns)

    # Cross-owner continuation is rejected.
    with pytest.raises(WorkbenchError) as cross_owner:
        load_owned_continuation_history_turns(
            "wb_cont_src_01",
            owner_key="owner-b",
            app_id="app-gov",
            base_dir=base,
        )
    assert cross_owner.value.status == 403
    assert cross_owner.value.code == "WORKBENCH_CONTINUATION_FORBIDDEN"

    # Cross-app continuation is rejected.
    with pytest.raises(WorkbenchError) as cross_app:
        load_owned_continuation_history_turns(
            "wb_cont_src_01",
            owner_key="owner-a",
            app_id="app-other",
            base_dir=base,
        )
    assert cross_app.value.status == 403
    assert cross_app.value.code == "WORKBENCH_CONTINUATION_FORBIDDEN"

    # Deleted or missing source session degrades gracefully to empty list.
    assert load_owned_continuation_history_turns(
        "wb_missing_999",
        owner_key="owner-a",
        app_id="app-gov",
        base_dir=base,
    ) == []

    # Forked session snapshot derives title from new live prompt and skips carried-over deliverables.
    saved = save_session_snapshot(
        wb_session_id="wb_cont_fork_02",
        app_id="app-gov",
        app_name="政务平台",
        owner_key="owner-a",
        base_dir=base,
        messages=[
            {
                "id": "u1",
                "role": "user",
                "content": "旧历史的首条提问",
                "createdAt": 1000,
                "continuedFromSessionId": "wb_cont_src_01",
            },
            {
                "id": "a1",
                "role": "assistant",
                "content": "旧历史回复",
                "createdAt": 2000,
                "continuedFromSessionId": "wb_cont_src_01",
                "artifacts": [
                    {
                        "kind": "docx",
                        "filename": "旧报告.docx",
                        "file_path": "/secret/host/wb_cont_src_01/artifacts/old.docx",
                    },
                ],
            },
            {
                "id": "u2",
                "role": "user",
                "content": "补充按月份统计趋势图",
                "createdAt": 3000,
            },
            {
                "id": "a2",
                "role": "assistant",
                "content": "已补充趋势图",
                "createdAt": 4000,
            },
        ],
    )
    assert saved["session"]["title"] == "补充按月份统计趋势图"
    assert saved["session"]["artifact_count"] == 0
    assert saved["session"]["deliverable_previews"] == []

    reloaded_turns = load_recent_history_turns(base / "wb_cont_fork_02", limit=12)
    assert [t.get("continued", False) for t in reloaded_turns] == [True, True, False, False]
    # Carried-over messages never expose source-session filesystem paths on cold restart.
    assert reloaded_turns[1]["files"] == ["产物:旧报告.docx"]
    assert "/secret/host/" not in str(reloaded_turns)

    # Reloading a forked session preserves verified historyArtifactRef for owned source artifacts.
    from hashlib import sha256
    from jiuwenswarm.genesis_workbench.history_store import get_session_detail

    src_artifact = base / "wb_cont_src_01" / "artifacts" / "report.docx"
    src_artifact.parent.mkdir(parents=True, exist_ok=True)
    src_bytes = b"fake-docx-verified-payload"
    src_artifact.write_bytes(src_bytes)
    src_digest = sha256(src_bytes).hexdigest()
    (base / "wb_cont_src_01" / "turns.jsonl").write_text(
        json.dumps(
            {
                "turn_id": "wbt_src_01",
                "event": "turn.done",
                "artifact_digests": {"artifacts/report.docx": src_digest},
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    save_session_snapshot(
        wb_session_id="wb_cont_fork_03",
        app_id="app-gov",
        app_name="政务平台",
        owner_key="owner-a",
        base_dir=base,
        messages=[
            {
                "id": "a_src",
                "role": "assistant",
                "content": "旧报告",
                "createdAt": 1000,
                "runtimeTurnId": "wbt_src_01",
                "continuedFromSessionId": "wb_cont_src_01",
                "artifacts": [
                    {
                        "kind": "docx",
                        "filename": "report.docx",
                        "file_path": str(src_artifact),
                        "receiptSessionId": "wb_cont_src_01",
                    },
                ],
            },
            {"id": "u_new", "role": "user", "content": "追问详情", "createdAt": 2000},
        ],
    )
    detail = get_session_detail("wb_cont_fork_03", owner_key="owner-a", base_dir=base)
    carried_art = detail["messages"][0]["artifacts"][0]
    assert carried_art["historyIntegrity"] == "unchanged"
    assert carried_art["historyArtifactRef"] == "artifacts/report.docx"

    # Cross-owner forged continuedFromSessionId cannot verify another owner's artifacts.
    save_session_snapshot(
        wb_session_id="wb_cont_fork_other",
        app_id="app-gov",
        app_name="政务平台",
        owner_key="owner-b",
        base_dir=base,
        messages=[
            {
                "id": "a_forged",
                "role": "assistant",
                "content": "伪造承接",
                "createdAt": 1000,
                "runtimeTurnId": "wbt_src_01",
                "continuedFromSessionId": "wb_cont_src_01",
                "artifacts": [
                    {
                        "kind": "docx",
                        "filename": "report.docx",
                        "file_path": str(src_artifact),
                        "receiptSessionId": "wb_cont_src_01",
                    },
                ],
            },
        ],
    )
    forged_detail = get_session_detail("wb_cont_fork_other", owner_key="owner-b", base_dir=base)
    forged_art = forged_detail["messages"][0]["artifacts"][0]
    assert forged_art["historyIntegrity"] == "unknown"
    assert "historyArtifactRef" not in forged_art


def test_context_rail_injects_continued_history_verification_guardrail() -> None:
    from jiuwenswarm.genesis_workbench.workbench_context_rail import WorkbenchContextRail

    rail = WorkbenchContextRail()
    rail.set_turn_context(
        app_id="app-gov",
        app_name="政务平台",
        exec_mode="read_only",
        continued_history_notice=True,
    )
    assert "历史续聊实时核验铁律" in rail._turn_context_text
    assert "严禁直接复用历史数字" in rail._turn_context_text


async def test_runtime_bridge_continuation_stream_turn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openjiuwen.core.context_engine import ContextEngine
    from openjiuwen.core.foundation.llm import AssistantMessage, UserMessage
    from openjiuwen.core.session.agent import create_agent_session
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard

    from jiuwenswarm.genesis_workbench import history_store as hs
    from jiuwenswarm.genesis_workbench import runtime_bridge as wb

    workspace_root = tmp_path / "ws"
    sessions_root = workspace_root / "workbench_sessions"
    source_sid = "wb_c_src1"
    other_owner_sid = "wb_c_own"
    other_app_sid = "wb_c_app"

    save_session_snapshot(
        wb_session_id=source_sid,
        app_id="app-gov",
        app_name="政务平台",
        owner_key="owner-rt",
        base_dir=sessions_root,
        messages=[
            {"id": "u1", "role": "user", "content": "统计证明申请记录数", "createdAt": 1000},
            {
                "id": "a1",
                "role": "assistant",
                "content": "历史结果共 399 条",
                "createdAt": 2000,
                "artifacts": [
                    {
                        "kind": "docx",
                        "filename": "统计报告.docx",
                        "file_path": "/secret/source/wb_cont_rt_src_01/artifacts/report.docx",
                    },
                ],
            },
        ],
    )
    source_bytes_before = (sessions_root / source_sid / "messages.jsonl").read_bytes()

    save_session_snapshot(
        wb_session_id=other_owner_sid,
        app_id="app-gov",
        app_name="政务平台",
        owner_key="owner-foreign",
        base_dir=sessions_root,
        messages=[{"id": "u1", "role": "user", "content": "他人会话", "createdAt": 1000}],
    )
    save_session_snapshot(
        wb_session_id=other_app_sid,
        app_id="app-other",
        app_name="其他系统",
        owner_key="owner-rt",
        base_dir=sessions_root,
        messages=[{"id": "u1", "role": "user", "content": "其他应用会话", "createdAt": 1000}],
    )

    monkeypatch.setattr(wb, "get_workspace_root_dir", lambda: workspace_root)
    monkeypatch.setattr(hs, "get_workspace_root_dir", lambda: workspace_root)
    monkeypatch.setattr(wb, "_active_owner_key", lambda: "owner-rt")
    monkeypatch.setattr(hs, "resolve_active_owner_key", lambda: "owner-rt")
    monkeypatch.setattr(
        wb,
        "_resolve_read_targets",
        lambda app_id, *_args, **_kwargs: {app_id: ["https://gov.example.test"]},
    )
    monkeypatch.setattr(wb, "get_workbench_store", lambda: SimpleNamespace(list_personal_apps=lambda: []))
    monkeypatch.setattr(wb, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(wb, "resolve_workbench_browser_launch", lambda **_: None)
    bridge = wb.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")

    observed: list[dict[str, object]] = []
    build_calls: list[str] = []

    async def fake_build(*, entry, agent, allowed_origins, collector):
        build_calls.append(entry.wb_session_id)
        engine = ContextEngine()
        card = AgentCard(id=f"workbench:{entry.wb_session_id}", name="test", description="test")
        react_agent = SimpleNamespace(context_engine=engine, _config=SimpleNamespace(context_processors=None))

        async def stream(inputs):
            session = create_agent_session(session_id=inputs["conversation_id"], card=card)
            await session.pre_run()
            context = await engine.create_context(session=session)
            before_msgs = [(m.role, m.content) for m in context.get_messages()]
            observed.append({
                "sid": entry.wb_session_id,
                "before_msgs": before_msgs,
                "rail": entry.context_rail._turn_context_text,
            })
            await context.add_messages([
                UserMessage(content=inputs["query"]),
                AssistantMessage(content="已重新核验"),
            ])
            await engine.save_contexts(session)
            await session.post_run()
            yield {"type": "answer", "payload": {"content": "已重新核验"}}

        return SimpleNamespace(card=card, _react_agent=react_agent, stream=stream)

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    def _bind(session_id: str) -> dict[str, object]:
        ctx = {
            "wb_session_id": session_id,
            "request_id": session_id,
            "app_id": "app-gov",
            "context_tab_id": "tab_" + "a" * 32,
            "agent_id": "default-general",
            "mode": "read_only",
        }
        bound = bridge.execution.create_session(ctx)
        return {**ctx, "session_instance_id": bound["session_instance_id"], "_require_runtime_instance": True}

    # 1. Production _require_runtime_instance=True admits continue_from_session_id, seeds ContextEngine,
    #    strips source file paths, injects live-verification guardrail, and keeps original session immutable.
    fork_ctx = _bind("wb_c_fk1")
    frames_ok = [
        frame async for frame in bridge.stream_turn({
            **fork_ctx,
            "turn_request_id": "req_cont_ok_0001",
            "user_prompt": "解释一下上文提到的字段口径",
            "continue_from_session_id": source_sid,
        })
    ]
    assert any("event: turn.done" in f for f in frames_ok), frames_ok
    assert len(observed) == 1
    seeded = observed[0]["before_msgs"]
    assert isinstance(seeded, list) and len(seeded) == 2
    assert "[历史参考]" in seeded[0][1] and "统计证明申请记录数" in seeded[0][1]
    assert "[历史参考]" in seeded[1][1] and "产物:统计报告.docx" in seeded[1][1]
    assert "/secret/source/" not in str(seeded)
    assert "历史续聊实时核验铁律" in str(observed[0]["rail"])
    assert (sessions_root / source_sid / "messages.jsonl").read_bytes() == source_bytes_before

    # 2. Invalid continue_from_session_id is rejected at admission before agent build.
    bad_ctx = _bind("wb_c_bad")
    frames_bad = [
        frame async for frame in bridge.stream_turn({
            **bad_ctx,
            "turn_request_id": "req_cont_bad_0001",
            "user_prompt": "继续",
            "continue_from_session_id": "../escape",
        })
    ]
    assert any("INVALID_SESSION_ID" in f for f in frames_bad), frames_bad
    assert "wb_c_bad" not in build_calls

    # 3. Cross-owner continuation is rejected before building DeepAgent.
    cross_owner_ctx = _bind("wb_c_xown")
    frames_owner = [
        frame async for frame in bridge.stream_turn({
            **cross_owner_ctx,
            "turn_request_id": "req_cont_owner_01",
            "user_prompt": "继续",
            "continue_from_session_id": other_owner_sid,
        })
    ]
    assert any("WORKBENCH_CONTINUATION_FORBIDDEN" in f for f in frames_owner), frames_owner
    assert "wb_c_xown" not in build_calls

    # 4. Cross-app continuation is rejected before building DeepAgent.
    cross_app_ctx = _bind("wb_c_xapp")
    frames_app = [
        frame async for frame in bridge.stream_turn({
            **cross_app_ctx,
            "turn_request_id": "req_cont_app_0001",
            "user_prompt": "继续",
            "continue_from_session_id": other_app_sid,
        })
    ]
    assert any("WORKBENCH_CONTINUATION_FORBIDDEN" in f for f in frames_app), frames_app
    assert "wb_c_xapp" not in build_calls

    # 5. Missing/deleted continuation source degrades gracefully without blocking the new turn.
    missing_ctx = _bind("wb_c_miss")
    frames_missing = [
        frame async for frame in bridge.stream_turn({
            **missing_ctx,
            "turn_request_id": "req_cont_miss_001",
            "user_prompt": "继续",
            "continue_from_session_id": "wb_deleted_999999",
        })
    ]
    assert any("event: turn.done" in f for f in frames_missing), frames_missing
    assert observed[-1]["before_msgs"] == []
    assert "历史续聊实时核验铁律" not in str(observed[-1]["rail"])


def test_deliverables_gallery_resolves_preview_urls_local_paths_and_open_endpoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hashlib import sha256
    import os

    base_dir = tmp_path / "workbench_sessions"
    owner = "owner-deliv-open"
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.history_store.resolve_active_owner_key", lambda: owner)
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.history_store._sessions_root", lambda base=None: (base or base_dir))
    base_dir.mkdir(parents=True, exist_ok=True)

    sid = "wb_deliv_01"
    sdir = base_dir / sid
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "binding.json").write_text(
        json.dumps(
            {
                "schema_version": 2,
                "owner": owner,
                "app_id": "app-report",
                "binding_source": "personal",
                "binding_id": "bind-personal",
            }
        ),
        encoding="utf-8",
    )

    # 1. Verified history report file recorded in turns.jsonl under outputs/
    report_path = sdir / "outputs" / "数据统计分析报告.docx"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_bytes = b"PK\x03\x04mock-docx-bytes"
    report_path.write_bytes(report_bytes)
    report_rel = report_path.relative_to(sdir).as_posix()
    report_digest = sha256(report_bytes).hexdigest()

    # 1b. Outdated source-policy controlled report under outputs/ must NOT bypass receipt gate
    outdated_report_path = sdir / "outputs" / "旧版无完整凭据报告.docx"
    outdated_report_bytes = b"PK\x03\x04legacy-docx-bytes"
    outdated_report_path.write_bytes(outdated_report_bytes)
    outdated_report_rel = outdated_report_path.relative_to(sdir).as_posix()
    outdated_report_digest = sha256(outdated_report_bytes).hexdigest()

    # 2. Regular session artifact without turns.jsonl digest falls back to automation download-artifact
    plain_path = sdir / "artifacts" / "明细导出.xlsx"
    plain_path.parent.mkdir(parents=True, exist_ok=True)
    plain_path.write_bytes(b"PK\x03\x04mock-xlsx")

    # 3. Missing file (deleted after save)
    missing_path = sdir / "work" / "reports" / "deleted_report.xlsx"

    # 4. Uploaded attachment stored in session uploads/
    uploaded = save_session_upload(
        wb_session_id=sid,
        app_id="app-report",
        attachment_id="att_001",
        filename="参考底稿.pdf",
        raw_bytes=b"%PDF-1.4 mock",
        owner_key=owner,
        base_dir=base_dir,
    )

    # Write turns.jsonl publication receipt for the verified docx report
    (sdir / "turns.jsonl").write_text(
        json.dumps(
            {
                "event": "artifact.published",
                "turn_id": "wbt_001",
                "source_policy_version": 2,
                "artifact_digests": {report_rel: report_digest},
                "delivery_sources": {"app-report": ["https://example.test"]},
                "delivery_dataset_ids": ["ds_1"],
            }
        )
        + "\n"
        + json.dumps(
            {
                "event": "artifact.published",
                "turn_id": "wbt_001",
                "artifact_digests": {outdated_report_rel: outdated_report_digest},
            }
        )
        + "\n"
        + json.dumps(
            {
                "event": "turn.done",
                "turn_id": "wbt_001",
                "artifact_digests": {
                    report_rel: report_digest,
                    outdated_report_rel: outdated_report_digest,
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    save_session_snapshot(
        wb_session_id=sid,
        app_id="app-report",
        app_name="政务平台",
        agent_id="agent-personal",
        agent_name="通用 AI 助手 · WorkPal",
        messages=[
            {
                "id": "u-1",
                "role": "user",
                "content": "生成统计分析报告",
                "createdAt": 1_700_000_010_000,
                "attachments": [
                    {
                        "attachment_id": "att_001",
                        "filename": "参考底稿.pdf",
                        "size_bytes": 13,
                        "local_path": uploaded["local_path"],
                        "download_url": uploaded["download_url"],
                    }
                ],
            },
            {
                "id": "a-1",
                "role": "assistant",
                "content": "报告已生成",
                "runtimeTurnId": "wbt_001",
                "createdAt": 1_700_000_011_000,
                "artifacts": [
                    {
                        "filename": "数据统计分析报告.docx",
                        "file_path": str(report_path),
                        "size_bytes": len(report_bytes),
                    },
                    {
                        "filename": "旧版无完整凭据报告.docx",
                        "file_path": str(outdated_report_path),
                        "size_bytes": len(outdated_report_bytes),
                    },
                    {
                        "filename": "明细导出.xlsx",
                        "file_path": str(plain_path),
                        "size_bytes": 13,
                    },
                    {
                        "filename": "deleted_report.xlsx",
                        "file_path": str(missing_path),
                        "size_bytes": 100,
                    },
                ],
            },
        ],
        owner_key=owner,
        base_dir=base_dir,
    )

    result = list_app_deliverables("app-report", owner_key=owner, base_dir=base_dir)
    by_name = {item["filename"]: item for item in result["deliverables"]}

    # Verified report gets history-artifact preview URL + resolved local file_path
    docx_item = by_name["数据统计分析报告.docx"]
    assert docx_item["file_exists"] is True
    assert docx_item["file_path"] == str(report_path.resolve())
    assert docx_item["download_url"].startswith("/api/genesis/workbench/runtime/history-artifact?")
    assert "wb_session_id=wb_deliv_01" in docx_item["download_url"]
    assert "turn_id=wbt_001" in docx_item["download_url"]

    # Outdated source-policy controlled report MUST NOT fall back to /download-artifact
    outdated_item = by_name["旧版无完整凭据报告.docx"]
    assert outdated_item["file_exists"] is False
    assert outdated_item["file_path"] == ""
    assert outdated_item["download_url"] == ""

    # Regular session artifact gets automation download-artifact preview URL + resolved local file_path
    plain_item = by_name["明细导出.xlsx"]
    assert plain_item["file_exists"] is True
    assert plain_item["file_path"] == str(plain_path.resolve())
    assert plain_item["download_url"].startswith("/api/genesis/automation/download-artifact?")

    # Deleted file is marked missing with empty download_url and file_path
    missing_item = by_name["deleted_report.xlsx"]
    assert missing_item["file_exists"] is False
    assert missing_item["file_path"] == ""
    assert missing_item["download_url"] == ""

    # Uploaded attachment keeps its download_url and resolves local_path
    att_item = by_name["参考底稿.pdf"]
    assert att_item["file_exists"] is True
    assert att_item["file_path"] == uploaded["local_path"]
    assert att_item["download_url"] == uploaded["download_url"]

    # POST /sessions/<sid>/open-file opens trusted local file on loopback and blocks unsafe requests
    opened_paths: list[str] = []
    if hasattr(os, "startfile"):
        monkeypatch.setattr(os, "startfile", lambda p: opened_paths.append(str(p)))
    else:
        monkeypatch.setattr(
            "jiuwenswarm.genesis_workbench.history_store.subprocess.Popen",
            lambda cmd: opened_paths.append(str(cmd[-1])),
        )

    h_open = _FakeHandler(
        "POST",
        f"/api/genesis/workbench/sessions/{sid}/open-file",
        {"file_path": str(report_path)},
    )
    h_open.client_address = ("127.0.0.1", 54321)
    assert dispatch_genesis_workbench_request(h_open, urlparse(h_open.path)) is True
    assert h_open.status == 200
    assert h_open.json_body()["ok"] is True
    assert opened_paths == [str(report_path.resolve())]

    # Non-loopback caller is rejected with 403
    h_remote = _FakeHandler(
        "POST",
        f"/api/genesis/workbench/sessions/{sid}/open-file",
        {"file_path": str(report_path)},
    )
    h_remote.client_address = ("10.0.0.2", 54321)
    assert dispatch_genesis_workbench_request(h_remote, urlparse(h_remote.path)) is True
    assert h_remote.status == 403
    assert h_remote.json_body()["error"]["code"] == "LOOPBACK_REQUIRED"

    # Forbidden executable suffix is rejected with 403
    bad_script = sdir / "work" / "bad.bat"
    bad_script.parent.mkdir(parents=True, exist_ok=True)
    bad_script.write_text("@echo hi\n", encoding="utf-8")
    h_script = _FakeHandler(
        "POST",
        f"/api/genesis/workbench/sessions/{sid}/open-file",
        {"file_path": str(bad_script)},
    )
    h_script.client_address = ("127.0.0.1", 54321)
    assert dispatch_genesis_workbench_request(h_script, urlparse(h_script.path)) is True
    assert h_script.status == 403
    assert h_script.json_body()["error"]["code"] == "FORBIDDEN_FILE_TYPE"

    # Arbitrary path outside trusted roots is rejected with 404
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    h_outside = _FakeHandler(
        "POST",
        f"/api/genesis/workbench/sessions/{sid}/open-file",
        {"file_path": str(outside)},
    )
    h_outside.client_address = ("127.0.0.1", 54321)
    assert dispatch_genesis_workbench_request(h_outside, urlparse(h_outside.path)) is True
    assert h_outside.status == 404





