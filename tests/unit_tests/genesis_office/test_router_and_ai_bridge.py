"""Integration tests for /api/genesis/office/* HTTP router and AI bridge."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import openpyxl
from openpyxl.chart import BarChart, Reference

from jiuwenswarm.genesis_office.router import (
    dispatch_genesis_office_request,
    reset_office_services_for_testing,
)


class _FakeHandler:
    """Minimal HTTP handler double matching BaseHTTPRequestHandler contract."""

    def __init__(
        self,
        *,
        method: str,
        path: str,
        project_root: Path,
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.command = method
        self.path = path
        self.project_root = project_root
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else b""
        self.headers: dict[str, str] = {
            "Host": "localhost:19000",
            "Origin": "http://localhost:19000",
            "Sec-Fetch-Site": "same-origin",
            "Content-Length": str(len(raw)),
        }
        if headers:
            self.headers.update(headers)
        self.rfile = io.BytesIO(raw)
        self.wfile = io.BytesIO()
        self.status_code: int | None = None
        self.response_headers: dict[str, str] = {}

    def send_response(self, status: int) -> None:
        self.status_code = status

    def send_header(self, key: str, value: str) -> None:
        self.response_headers[key] = value

    def end_headers(self) -> None:
        pass

    def json(self) -> dict[str, Any]:
        return json.loads(self.wfile.getvalue().decode("utf-8"))


def _dispatch(
    *,
    method: str,
    path: str,
    project_root: Path,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> _FakeHandler:
    handler = _FakeHandler(
        method=method,
        path=path,
        project_root=project_root,
        body=body,
        headers=headers,
    )
    handled = dispatch_genesis_office_request(handler, urlparse(path))
    assert handled is True
    return handler


def _write_hero_workbook(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "华东区"
    ws["A3"], ws["B3"], ws["C3"], ws["D3"], ws["E3"] = "编号", "城市", "Q2", "Q3", "环比"
    ws["A4"], ws["B4"], ws["C4"], ws["D4"] = "EC-01", "上海", 400, 480
    ws["A5"], ws["B5"], ws["C5"], ws["D5"] = "EC-02", "杭州", 320, 368
    ws["D4"].number_format = "¥#,##0"
    ws["E4"].number_format = "0.0%"
    ws["E5"].number_format = "0.0%"
    ws["D6"] = "=SUM(D4:D5)"

    chart = BarChart()
    chart.title = "营收"
    chart.add_data(Reference(ws, min_col=3, max_col=4, min_row=3, max_row=5), titles_from_data=True)
    ws.add_chart(chart, "G2")
    wb.save(path)


def test_http_end_to_end_session_ai_proposal_grant_save_and_restore(tmp_path: Path) -> None:
    """Full HTTP lifecycle: open -> scoped read -> AI propose -> HTTP grant -> ack -> diff save -> restore v1."""
    reset_office_services_for_testing()
    xlsx_path = tmp_path / "east_q3.xlsx"
    _write_hero_workbook(xlsx_path)

    # 1. Open session
    open_res = _dispatch(
        method="POST",
        path="/api/genesis/office/sessions",
        project_root=tmp_path,
        body={"path": "east_q3.xlsx"},
    )
    assert open_res.status_code == 200
    assert open_res.response_headers["ETag"] == '"v1"'
    open_body = open_res.json()
    binding = open_body["session"]["binding"]
    doc_id = binding["documentId"]
    sheet_id = open_body["workbook"]["sheets"][0]["sheetId"]
    assert sheet_id == "1"
    assert open_body["workbook"]["sheets"][0]["name"] == "华东区"
    assert open_body["workbook"]["report"]["editable"] is True
    assert open_body["workbook"]["report"]["chartCount"] == 1
    assert open_body["workbook"]["sheets"][0]["cells"]["D4"]["value"] == 480

    # Grant explicit read & write ranges using protocol-valid sheetId
    scope_res = _dispatch(
        method="POST",
        path=f"/api/genesis/office/documents/{doc_id}/scopes",
        project_root=tmp_path,
        body={
            "binding": binding,
            "readRanges": [
                {"sheetId": sheet_id, "rowStart": 3, "rowEnd": 5, "colStart": 2, "colEnd": 5},
            ],
            "writeRanges": [
                {"sheetId": sheet_id, "rowStart": 3, "rowEnd": 5, "colStart": 3, "colEnd": 5},
            ],
        },
    )
    assert scope_res.status_code == 200

    # 2. Scoped read authorized C4:D5 succeeds; unauthorized Z99 rejected 403
    ok_read = _dispatch(
        method="POST",
        path=f"/api/genesis/office/documents/{doc_id}/read-range",
        project_root=tmp_path,
        body={
            "binding": binding,
            "range": {"sheetId": sheet_id, "rowStart": 3, "rowEnd": 5, "colStart": 2, "colEnd": 4},
        },
    )
    assert ok_read.status_code == 200
    assert ok_read.json()["cells"][0][1]["value"] == 480

    denied_read = _dispatch(
        method="POST",
        path=f"/api/genesis/office/documents/{doc_id}/read-range",
        project_root=tmp_path,
        body={
            "binding": binding,
            "range": {"sheetId": sheet_id, "rowStart": 20, "rowEnd": 21, "colStart": 10, "colEnd": 11},
        },
    )
    assert denied_read.status_code == 403
    assert denied_read.json()["error"]["code"] == "NOT_ALLOWED"

    # 3. AI registers proposal (D4=440 + E4 formula)
    changes = [
        {
            "action": "xlsx.set_values",
            "range": {"sheetId": sheet_id, "rowStart": 3, "rowEnd": 4, "colStart": 3, "colEnd": 4},
            "values": [[440]],
        },
        {
            "action": "xlsx.set_formula",
            "range": {"sheetId": sheet_id, "rowStart": 3, "rowEnd": 4, "colStart": 4, "colEnd": 5},
            "formula": '=IF(C4=0,"",(D4-C4)/C4)',
        },
    ]
    prop_res = _dispatch(
        method="POST",
        path=f"/api/genesis/office/documents/{doc_id}/proposals",
        project_root=tmp_path,
        body={
            "binding": binding,
            "expectedRevision": 0,
            "changes": changes,
            "summary": "调减上海 Q3 营收并补全增长率公式",
        },
    )
    assert prop_res.status_code == 200
    prop_body = prop_res.json()
    assert prop_body["requiresUserConfirmation"] is True
    proposed = prop_body["proposed"]
    assert prop_body["changesPreview"][1]["dependencies"] == ["C4", "D4"]

    # 4. Inspect proposal before confirming
    get_prop = _dispatch(
        method="GET",
        path=f"/api/genesis/office/proposals/{proposed['proposalId']}",
        project_root=tmp_path,
    )
    assert get_prop.status_code == 200
    assert get_prop.json()["proposal"]["status"] == "pending"

    # 5. User confirms -> HTTP apply grant issues one-time ticket
    grant_res = _dispatch(
        method="POST",
        path=f"/api/genesis/office/documents/{doc_id}/apply",
        project_root=tmp_path,
        body={
            "schemaVersion": 1,
            "type": "office.apply",
            "binding": binding,
            "operationId": "op_apply_http_1",
            "expectedRevision": 0,
            "proposalId": proposed["proposalId"],
            "proposalDigest": proposed["proposalDigest"],
        },
    )
    assert grant_res.status_code == 200
    granted = grant_res.json()["granted"]
    assert len(granted["ticket"]) >= 24

    # 6. Acknowledge execution with one-time ticket
    ack_res = _dispatch(
        method="POST",
        path=f"/api/genesis/office/proposals/{proposed['proposalId']}/ack",
        project_root=tmp_path,
        body={
            "ticket": granted["ticket"],
            "receipt": {
                "schemaVersion": 1,
                "type": "office.applied",
                "binding": binding,
                "operationId": "op_apply_http_1",
                "revision": 1,
                "undoable": True,
            },
        },
    )
    assert ack_res.status_code == 200
    assert ack_res.json()["verification"]["canProceedNextStep"] is True

    # 7. Differential save with If-Match "v1" -> preserves chart & styles on disk
    save_res = _dispatch(
        method="POST",
        path=f"/api/genesis/office/documents/{doc_id}/save",
        project_root=tmp_path,
        headers={"If-Match": '"v1"'},
        body={
            "binding": binding,
            "operationId": "op_save_http_1",
            "snapshotRevision": 1,
            "baseFileVersion": "v1",
            "changes": changes,
        },
    )
    assert save_res.status_code == 200
    assert save_res.response_headers["ETag"] == '"v2"'
    assert save_res.json()["workbook"]["report"]["chartCount"] == 1
    assert save_res.json()["workbook"]["sheets"][0]["cells"]["D4"]["value"] == 440
    assert save_res.json()["workbook"]["sheets"][0]["cells"]["E4"]["formula"] == '=IF(C4=0,"",(D4-C4)/C4)'

    # 8. Restore historical version v1 -> becomes v3 without deleting history
    restore_res = _dispatch(
        method="POST",
        path=f"/api/genesis/office/documents/{doc_id}/versions/v1/restore",
        project_root=tmp_path,
        headers={"If-Match": '"v2"'},
        body={
            "binding": binding,
            "operationId": "op_restore_v1",
            "snapshotRevision": 2,
            "baseFileVersion": "v2",
        },
    )
    assert restore_res.status_code == 200
    assert restore_res.response_headers["ETag"] == '"v3"'
    assert restore_res.json()["workbook"]["sheets"][0]["cells"]["D4"]["value"] == 480
    assert [v["fileVersion"] for v in restore_res.json()["versions"]] == ["v1", "v2", "v3"]
    assert restore_res.json()["versions"][2]["restoredFrom"] == "v1"


def test_http_csrf_origin_block_and_path_escape_block(tmp_path: Path) -> None:
    """Cross-origin mutating requests and path traversal attempts are blocked with 403."""
    reset_office_services_for_testing()
    csrf_res = _dispatch(
        method="POST",
        path="/api/genesis/office/sessions",
        project_root=tmp_path,
        headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
        body={"path": "east_q3.xlsx"},
    )
    assert csrf_res.status_code == 403
    assert csrf_res.json()["error"]["code"] == "NOT_ALLOWED"

    escape_res = _dispatch(
        method="POST",
        path="/api/genesis/office/sessions",
        project_root=tmp_path,
        body={"path": "../../etc/passwd.xlsx"},
    )
    assert escape_res.status_code == 403
    assert escape_res.json()["error"]["code"] == "NOT_ALLOWED"


def test_http_a17_diff_save_idempotency_a20_cross_session_draft_and_principal_isolation(tmp_path: Path) -> None:
    """Regression suite for Round-1 review findings: A17 diff save retry, A20 latest draft, principal isolation, bool/scope guards."""
    reset_office_services_for_testing()
    xlsx_path = tmp_path / "finance.xlsx"
    _write_hero_workbook(xlsx_path)

    # Principal A opens session 1
    s1 = _dispatch(
        method="POST",
        path="/api/genesis/office/sessions",
        project_root=tmp_path,
        headers={"X-WorkPal-Principal": "user_a"},
        body={"path": "finance.xlsx"},
    )
    assert s1.status_code == 200
    binding_1 = s1.json()["session"]["binding"]
    doc_id = binding_1["documentId"]
    sheet_id = s1.json()["workbook"]["sheets"][0]["sheetId"]

    # Cross-principal B cannot read content, versions, or drafts -> 403 NOT_ALLOWED
    for method, route in [
        ("GET", f"/api/genesis/office/documents/{doc_id}/content"),
        ("GET", f"/api/genesis/office/documents/{doc_id}/versions"),
        ("GET", f"/api/genesis/office/documents/{doc_id}/drafts/latest"),
        ("DELETE", f"/api/genesis/office/documents/{doc_id}/drafts/latest"),
    ]:
        res_b = _dispatch(
            method=method,
            path=route,
            project_root=tmp_path,
            headers={"X-WorkPal-Principal": "user_b"},
        )
        assert res_b.status_code == 403, f"Expected 403 on {method} {route}"
        assert res_b.json()["error"]["code"] == "NOT_ALLOWED"

    # A20: Principal A saves a recovery draft in session 1, then reloads into session 2 (new editSessionId)
    changes = [
        {
            "action": "xlsx.set_values",
            "range": {"sheetId": sheet_id, "rowStart": 3, "rowEnd": 4, "colStart": 3, "colEnd": 4},
            "values": [[440]],
        }
    ]
    draft_post = _dispatch(
        method="POST",
        path=f"/api/genesis/office/documents/{doc_id}/drafts",
        project_root=tmp_path,
        headers={"X-WorkPal-Principal": "user_a"},
        body={
            "binding": binding_1,
            "revision": 1,
            "baseFileVersion": "v1",
            "draftState": {"changes": changes},
        },
    )
    assert draft_post.status_code == 200

    s2 = _dispatch(
        method="POST",
        path="/api/genesis/office/sessions",
        project_root=tmp_path,
        headers={"X-WorkPal-Principal": "user_a"},
        body={"path": "finance.xlsx"},
    )
    binding_2 = s2.json()["session"]["binding"]
    assert binding_2["bindingEpoch"] == 2
    assert binding_2["editSessionId"] != binding_1["editSessionId"]

    latest_draft = _dispatch(
        method="GET",
        path=f"/api/genesis/office/documents/{doc_id}/drafts/latest",
        project_root=tmp_path,
        headers={"X-WorkPal-Principal": "user_a"},
    )
    assert latest_draft.status_code == 200
    assert latest_draft.json()["draft"]["revision"] == 1
    assert latest_draft.json()["draft"]["sourceDrifted"] is False
    assert latest_draft.json()["draft"]["draftState"]["changes"] == changes

    # Reject bool masquerading as integer snapshotRevision
    bad_bool = _dispatch(
        method="POST",
        path=f"/api/genesis/office/documents/{doc_id}/save",
        project_root=tmp_path,
        headers={"X-WorkPal-Principal": "user_a", "If-Match": '"v1"'},
        body={
            "binding": binding_2,
            "operationId": "op_bad_bool",
            "snapshotRevision": True,
            "baseFileVersion": "v1",
            "changes": changes,
        },
    )
    assert bad_bool.status_code == 400

    # A17: Differential save succeeds (v1 -> v2), clears drafts, and exact retry with old If-Match "v1" returns v2
    save_body = {
        "binding": binding_2,
        "operationId": "op_diff_save_a17",
        "snapshotRevision": 1,
        "baseFileVersion": "v1",
        "changes": changes,
    }
    first_save = _dispatch(
        method="POST",
        path=f"/api/genesis/office/documents/{doc_id}/save",
        project_root=tmp_path,
        headers={"X-WorkPal-Principal": "user_a", "If-Match": '"v1"'},
        body=save_body,
    )
    assert first_save.status_code == 200
    assert first_save.response_headers["ETag"] == '"v2"'

    # Drafts are automatically cleared after successful save
    after_save_draft = _dispatch(
        method="GET",
        path=f"/api/genesis/office/documents/{doc_id}/drafts/latest",
        project_root=tmp_path,
        headers={"X-WorkPal-Principal": "user_a"},
    )
    assert after_save_draft.json()["draft"] is None

    # Exact retry after simulated network timeout returns cached v2 instead of SOURCE_CHANGED or OPERATION_MISMATCH
    retry_save = _dispatch(
        method="POST",
        path=f"/api/genesis/office/documents/{doc_id}/save",
        project_root=tmp_path,
        headers={"X-WorkPal-Principal": "user_a", "If-Match": '"v1"'},
        body=save_body,
    )
    assert retry_save.status_code == 200
    assert retry_save.response_headers["ETag"] == '"v2"'
    assert retry_save.json()["saved"]["fileVersion"] == "v2"

    # Reusing the same operationId with a mutated payload returns 409 OPERATION_MISMATCH
    mismatch_save = _dispatch(
        method="POST",
        path=f"/api/genesis/office/documents/{doc_id}/save",
        project_root=tmp_path,
        headers={"X-WorkPal-Principal": "user_a", "If-Match": '"v1"'},
        body={
            **save_body,
            "changes": [
                {
                    "action": "xlsx.set_values",
                    "range": {"sheetId": sheet_id, "rowStart": 3, "rowEnd": 4, "colStart": 3, "colEnd": 4},
                    "values": [[999]],
                }
            ],
        },
    )
    assert mismatch_save.status_code == 409
    assert mismatch_save.json()["error"]["code"] == "OPERATION_MISMATCH"


def test_http_library_source_and_agent_profile_alias_resolution(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Library source (~/.jiuwenswarm/library) and agent/... -> profile/agent/... alias open and save cleanly."""
    reset_office_services_for_testing()
    lib_root = tmp_path / "library"
    lib_root.mkdir(parents=True, exist_ok=True)
    lib_file = lib_root / "设备明细表.xlsx"
    _write_hero_workbook(lib_file)

    monkeypatch.setattr("jiuwenswarm.genesis_library.storage.get_library_root", lambda: lib_root)

    # 1. Open and save via source="library"
    open_lib = _dispatch(
        method="POST",
        path="/api/genesis/office/sessions",
        project_root=tmp_path,
        body={"path": "设备明细表.xlsx", "source": "library"},
    )
    assert open_lib.status_code == 200
    lib_body = open_lib.json()
    lib_binding = lib_body["session"]["binding"]
    sheet_id = lib_body["workbook"]["sheets"][0]["sheetId"]

    save_lib = _dispatch(
        method="POST",
        path=f"/api/genesis/office/documents/{lib_binding['documentId']}/save",
        project_root=tmp_path,
        headers={"If-Match": lib_body["etag"]},
        body={
            "binding": lib_binding,
            "operationId": "op_save_lib_1",
            "snapshotRevision": 1,
            "baseFileVersion": "v1",
            "changes": [
                {
                    "action": "xlsx.set_values",
                    "range": {"sheetId": sheet_id, "rowStart": 3, "rowEnd": 4, "colStart": 3, "colEnd": 4},
                    "values": [[520]],
                }
            ],
        },
    )
    assert save_lib.status_code == 200
    assert openpyxl.load_workbook(lib_file)["华东区"]["D4"].value == 520

    # 2. Open via WorkPal agent/... alias -> profile/agent/...
    agent_dir = tmp_path / "profile" / "agent" / "sessions" / "s1"
    agent_dir.mkdir(parents=True, exist_ok=True)
    agent_file = agent_dir / "设备明细表.xlsx"
    _write_hero_workbook(agent_file)

    open_agent = _dispatch(
        method="POST",
        path="/api/genesis/office/sessions",
        project_root=tmp_path,
        body={"path": "agent/sessions/s1/设备明细表.xlsx", "source": "artifact"},
    )
    assert open_agent.status_code == 200
    assert open_agent.json()["workbook"]["sheets"][0]["cells"]["D4"]["value"] == 480


def test_http_style_persistence_and_version_compare_endpoint(tmp_path: Path) -> None:
    """Style updates persist to xl/styles.xml while preserving charts, and /compare returns structured diffs."""
    reset_office_services_for_testing()
    xlsx_path = tmp_path / "styled_report.xlsx"
    _write_hero_workbook(xlsx_path)

    open_res = _dispatch(
        method="POST",
        path="/api/genesis/office/sessions",
        project_root=tmp_path,
        body={"path": "styled_report.xlsx"},
    )
    assert open_res.status_code == 200
    body = open_res.json()
    binding = body["session"]["binding"]
    doc_id = binding["documentId"]
    sheet_id = body["workbook"]["sheets"][0]["sheetId"]

    save_res = _dispatch(
        method="POST",
        path=f"/api/genesis/office/documents/{doc_id}/save",
        project_root=tmp_path,
        headers={"If-Match": body["etag"]},
        body={
            "binding": binding,
            "operationId": "op_style_save_1",
            "snapshotRevision": 1,
            "baseFileVersion": "v1",
            "changes": [
                {
                    "action": "xlsx.set_values",
                    "range": {"sheetId": sheet_id, "rowStart": 3, "rowEnd": 4, "colStart": 3, "colEnd": 4},
                    "values": [[440]],
                }
            ],
            "styleUpdates": [
                {
                    "sheetId": sheet_id,
                    "rowStart": 3,
                    "rowEnd": 4,
                    "colStart": 3,
                    "colEnd": 4,
                    "style": {
                        "bold": True,
                        "italic": True,
                        "fontFamily": "Microsoft YaHei",
                        "fontSize": 14,
                        "textColor": "#DC2626",
                        "bgColor": "#FEF2F2",
                        "wrapText": True,
                        "align": "center",
                    },
                }
            ],
        },
    )
    assert save_res.status_code == 200
    saved_cell = save_res.json()["workbook"]["sheets"][0]["cells"]["D4"]
    assert saved_cell["value"] == 440
    assert saved_cell["bold"] is True
    assert saved_cell["italic"] is True
    assert saved_cell["fontFamily"] == "Microsoft YaHei"
    assert saved_cell["fontSize"] == 14.0
    assert saved_cell["textColor"] == "#DC2626"
    assert saved_cell["bgColor"] == "#FEF2F2"
    assert saved_cell["wrapText"] is True
    assert saved_cell["align"] == "center"
    assert save_res.json()["workbook"]["report"]["chartCount"] == 1

    # Compare v1 vs current (v2)
    cmp_res = _dispatch(
        method="GET",
        path=f"/api/genesis/office/documents/{doc_id}/versions/v1/compare?against=current",
        project_root=tmp_path,
    )
    assert cmp_res.status_code == 200
    cmp_body = cmp_res.json()
    assert cmp_body["leftVersion"] == "v1"
    assert cmp_body["rightVersion"] == "v2"
    d4_diff = next((d for d in cmp_body["diffs"] if d["ref"] == "D4"), None)
    assert d4_diff is not None
    assert d4_diff["leftDisplay"] == "¥480"
    assert d4_diff["rightDisplay"] == "¥440"


def test_http_reload_after_external_ai_disk_edit_recovers_and_saves(tmp_path: Path) -> None:
    """Reproduces the live UI flow: external AI edits disk -> 412 SOURCE_CHANGED -> reload -> edit & save succeeds."""
    from jiuwenswarm.genesis_office.xlsx_package import patch_xlsx_bytes

    reset_office_services_for_testing()
    wb_path = tmp_path / "equipment.xlsx"
    _write_hero_workbook(wb_path)
    initial_bytes = wb_path.read_bytes()

    # 1. Open v1 in editor
    s1 = _dispatch(method="POST", path="/api/genesis/office/sessions", project_root=tmp_path, body={"path": "equipment.xlsx"})
    assert s1.status_code == 200
    s1_body = s1.json()
    doc_id = s1_body["session"]["binding"]["documentId"]
    sheet_id = s1_body["workbook"]["sheets"][0]["sheetId"]
    assert s1_body["session"]["fileVersion"] == "v1"
    assert s1_body["etag"] == '"v1"'

    # 2. External AI modifies D4 on disk directly (bypassing web editor)
    ai_patched = patch_xlsx_bytes(
        initial_bytes,
        [
            {
                "action": "xlsx.set_values",
                "range": {"sheetId": sheet_id, "rowStart": 3, "rowEnd": 4, "colStart": 3, "colEnd": 4},
                "values": [[499]],
            }
        ],
    )
    wb_path.write_bytes(ai_patched)

    # 3. User tries to save stale v1 edits -> 412 SOURCE_CHANGED
    conflict = _dispatch(
        method="POST",
        path=f"/api/genesis/office/documents/{doc_id}/save",
        project_root=tmp_path,
        headers={"If-Match": s1_body["etag"]},
        body={
            "binding": s1_body["session"]["binding"],
            "operationId": "op_conflict_save",
            "snapshotRevision": 1,
            "baseFileVersion": "v1",
            "changes": [
                {
                    "action": "xlsx.set_values",
                    "range": {"sheetId": sheet_id, "rowStart": 1, "rowEnd": 2, "colStart": 3, "colEnd": 4},
                    "values": [[350]],
                }
            ],
        },
    )
    assert conflict.status_code == 412
    assert conflict.json()["error"]["code"] == "SOURCE_CHANGED"

    # 4. User clicks "重新加载最新版" (POST /sessions) -> advances to v2 with AI's disk content
    s2 = _dispatch(method="POST", path="/api/genesis/office/sessions", project_root=tmp_path, body={"path": "equipment.xlsx"})
    assert s2.status_code == 200
    s2_body = s2.json()
    assert s2_body["session"]["fileVersion"] == "v2"
    assert s2_body["etag"] == '"v2"'
    assert [v["fileVersion"] for v in s2_body["versions"]] == ["v1", "v2"]
    assert s2_body["workbook"]["sheets"][0]["cells"]["D4"]["value"] == 499

    # 5. User edits D2 and clicks Save -> 200 OK (v3), preserving AI's D4=499 + user's D2=350
    saved = _dispatch(
        method="POST",
        path=f"/api/genesis/office/documents/{doc_id}/save",
        project_root=tmp_path,
        headers={"If-Match": s2_body["etag"]},
        body={
            "binding": s2_body["session"]["binding"],
            "operationId": "op_after_reload_save",
            "snapshotRevision": 1,
            "baseFileVersion": "v2",
            "changes": [
                {
                    "action": "xlsx.set_values",
                    "range": {"sheetId": sheet_id, "rowStart": 1, "rowEnd": 2, "colStart": 3, "colEnd": 4},
                    "values": [[350]],
                }
            ],
        },
    )
    assert saved.status_code == 200
    saved_body = saved.json()
    assert saved_body["saved"]["fileVersion"] == "v3"
    assert saved_body["etag"] == '"v3"'
    assert [v["fileVersion"] for v in saved_body["versions"]] == ["v1", "v2", "v3"]
    assert saved_body["workbook"]["sheets"][0]["cells"]["D4"]["value"] == 499
    assert saved_body["workbook"]["sheets"][0]["cells"]["D2"]["value"] == 350

    # 6. POST /export returns patched .xlsx bytes in memory without modifying the on-disk file or creating clutter
    before_files = sorted(p.name for p in tmp_path.iterdir() if p.is_file())
    before_disk_bytes = wb_path.read_bytes()
    exp = _dispatch(
        method="POST",
        path=f"/api/genesis/office/documents/{doc_id}/export",
        project_root=tmp_path,
        body={
            "changes": [
                {
                    "action": "xlsx.set_values",
                    "range": {"sheetId": sheet_id, "rowStart": 1, "rowEnd": 2, "colStart": 3, "colEnd": 4},
                    "values": [[777]],
                }
            ]
        },
    )
    assert exp.status_code == 200
    exported_bytes = exp.wfile.getvalue()
    assert exported_bytes.startswith(b"PK")
    from jiuwenswarm.genesis_office.workbook_model import hydrate_xlsx_workbook

    hydrated_export = hydrate_xlsx_workbook(exported_bytes)
    assert hydrated_export["sheets"][0]["cells"]["D2"]["value"] == 777
    assert hydrated_export["sheets"][0]["cells"]["D4"]["value"] == 499
    assert wb_path.read_bytes() == before_disk_bytes
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == before_files

    # 7. GET /api/genesis/office/raw streams the live saved on-disk .xlsx bytes (not a stale staged snapshot)
    raw_res = _dispatch(
        method="GET",
        path="/api/genesis/office/raw?path=equipment.xlsx&source=workspace&v=1",
        project_root=tmp_path,
    )
    assert raw_res.status_code == 200
    assert raw_res.response_headers.get("Cache-Control") == "no-store"
    hydrated_raw = hydrate_xlsx_workbook(raw_res.wfile.getvalue())
    assert hydrated_raw["sheets"][0]["cells"]["D4"]["value"] == 499
    assert hydrated_raw["sheets"][0]["cells"]["D2"]["value"] == 350






