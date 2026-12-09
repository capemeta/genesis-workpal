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
    MAX_SESSIONS_PER_APP,
    claim_session_activity,
    delete_session,
    get_session_detail,
    list_app_sessions,
    load_recent_history_turns,
    resolve_mentioned_open_tabs,
    resolve_session_file,
    save_session_snapshot,
    save_session_upload,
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


def test_history_keeps_latest_five_sessions_per_app_and_prunes_stale_directories(tmp_path: Path) -> None:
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

    assert len(video_sessions) == MAX_SESSIONS_PER_APP == 5
    assert [s["wb_session_id"] for s in video_sessions] == [
        "wb_video_07",
        "wb_video_06",
        "wb_video_05",
        "wb_video_04",
        "wb_video_03",
    ]
    assert len(oa_sessions) == 2

    # Pruned session directories and their uploads/screenshots must be cleaned from disk.
    assert not (base_dir / "wb_video_01").exists()
    assert not (base_dir / "wb_video_02").exists()
    assert (base_dir / "wb_video_07" / "uploads").is_dir()
    assert (base_dir / "wb_video_07" / "screenshots").is_dir()


def test_history_prune_and_delete_keep_inflight_session_files(tmp_path: Path) -> None:
    kwargs = {"base_dir": tmp_path, "owner_key": "owner-a", "app_id": "orders", "app_name": "Orders", "keep_limit": 1}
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

