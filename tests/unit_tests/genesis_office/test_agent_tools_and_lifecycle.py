"""Tests for Agent Office tools (§6.1), lease renewal, proposal pagination, feature flags (§6.2/§9), and 10k+ row hydration (§10)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
from pathlib import Path
import threading
import time
from urllib.parse import urlparse

import openpyxl
import pytest

from jiuwenswarm.genesis_office.agent_tools import (
    GenesisOfficeToolkit,
    _is_loopback_url,
    parse_a1_range_to_rect,
)
from jiuwenswarm.genesis_office.feature_flags import (
    get_office_feature_flags,
    set_office_flag_overrides_for_testing,
)
from jiuwenswarm.genesis_office.router import (
    dispatch_genesis_office_request,
    reset_office_services_for_testing,
)
from jiuwenswarm.genesis_office.service import (
    LocalFilesystemStorageAdapter,
    OfficeCollaborationService,
)
from jiuwenswarm.genesis_office.workbook_model import hydrate_xlsx_workbook


def _write_sample_xlsx(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "设备台账"
    ws["A1"], ws["B1"], ws["C1"], ws["D1"] = "设备名称", "型号", "Q2", "Q3"
    ws["A2"], ws["B2"], ws["C2"], ws["D2"] = "3m提升绞车", "JK-3", 400, 480
    ws["A3"], ws["B3"], ws["C3"], ws["D3"] = "猴车电机", "YBK2", 320, 368
    ws["D4"] = "=SUM(D2:D3)"
    wb.save(path)


class _FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now = self.now + timedelta(seconds=seconds)


@pytest.mark.asyncio
async def test_agent_tools_end_to_end_scoped_read_propose_confirm_and_reject(tmp_path: Path) -> None:
    """Tests office_get_state, excel_read, excel_edit with strict scope enforcement & decision tracking."""
    set_office_flag_overrides_for_testing(None)
    storage_root = tmp_path / "storage"
    doc_path = storage_root / "workspace" / "equip.xlsx"
    doc_path.parent.mkdir(parents=True, exist_ok=True)
    _write_sample_xlsx(doc_path)
    original_disk_bytes = doc_path.read_bytes()

    clock = _FakeClock()
    svc = OfficeCollaborationService(
        storage=LocalFilesystemStorageAdapter(storage_root, tmp_path / "snaps"),
        clock=clock,
        lease_ttl_seconds=120,
    )
    toolkit = GenesisOfficeToolkit(session_id="sess_demo", user_id="alice", service=svc)
    tools = {t.card.name: t for t in toolkit.get_tools()}

    # 1. Unbound conversation returns bound=False (never infers recent files)
    unbound = await tools["office_get_state"].invoke({})
    assert unbound["bound"] is False

    # 2. Open session with authorized range A1:D4 for read, A2:D2 for write
    session_msg = svc.open_session(
        storage_domain="workspace",
        canonical_locator="equip.xlsx",
        principal_id="alice",
        association_id="sess_demo",
        doc_format="xlsx",
        scopes=["read", "propose", "apply", "save", "save_copy", "undo"],
        actions=["xlsx.set_values", "xlsx.set_formula"],
        authorized_read_ranges=[{"sheetId": "1", "rowStart": 0, "rowEnd": 4, "colStart": 0, "colEnd": 4}],
        authorized_write_ranges=[{"sheetId": "1", "rowStart": 1, "rowEnd": 2, "colStart": 0, "colEnd": 4}],
    )
    binding = session_msg["binding"]

    state = await tools["office_get_state"].invoke({})
    assert state["bound"] is True
    assert state["fileName"] == "equip.xlsx"
    assert state["revision"] == 0
    assert state["authorizedReadRanges"][0]["a1Range"] == "A1:D4"
    assert state["authorizedWriteRanges"][0]["a1Range"] == "A2:D2"

    # 3. excel_read succeeds within authorized range and rejects outside range
    ok_read = await tools["excel_read"].invoke({"sheetId": "1", "a1Range": "A1:D2"})
    assert ok_read["a1Range"] == "A1:D2"
    assert ok_read["rows"][1][0]["value"] == "3m提升绞车"

    bad_read = await tools["excel_read"].invoke({"sheetId": "1", "a1Range": "A1:Z10"})
    assert bad_read["code"] == "NOT_ALLOWED"

    # 4. excel_edit rejects unauthorized write range & unsafe formula
    bad_write = await tools["excel_edit"].invoke(
        {
            "expectedRevision": 0,
            "summary": "Unauthorized row",
            "changes": [{"action": "xlsx.set_values", "a1Range": "A3", "values": [["hack"]]}],
        }
    )
    assert bad_write["code"] == "NOT_ALLOWED"

    bad_formula = await tools["excel_edit"].invoke(
        {
            "expectedRevision": 0,
            "summary": "Unauthorized read dep",
            "changes": [{"action": "xlsx.set_formula", "a1Range": "D2", "formula": "=SUM(Z1:Z5)"}],
        }
    )
    assert bad_formula["code"] == "NOT_ALLOWED"

    # 5. excel_edit submits structured proposal WITHOUT modifying disk
    prop_res = await tools["excel_edit"].invoke(
        {
            "expectedRevision": 0,
            "summary": "将 A2 改为 5m提升绞车",
            "changes": [{"action": "xlsx.set_values", "a1Range": "A2", "values": [["5m提升绞车"]]}],
        }
    )
    assert prop_res["status"] == "pending_user_confirmation"
    assert prop_res["requiresUserConfirmation"] is True
    prop_id = prop_res["proposalId"]
    assert doc_path.read_bytes() == original_disk_bytes

    # 6. Cursor-paginated proposal list returns summary only (no cell bodies or tickets)
    page = svc.list_proposals(edit_session_id=binding["editSessionId"], principal_id="alice", status="pending")
    assert len(page["items"]) == 1
    assert page["items"][0]["proposalId"] == prop_id
    assert page["items"][0]["summary"] == "将 A2 改为 5m提升绞车"
    assert "changes" not in page["items"][0]
    assert "ticket" not in page["items"][0]

    # 7. User rejects first proposal -> Agent sees rejection in recentDecisions
    rejected = svc.reject_proposal(prop_id, principal_id="alice")
    assert rejected["status"] == "rejected"
    state_after_reject = await tools["office_get_state"].invoke({})
    assert state_after_reject["pendingProposalCount"] == 0
    assert state_after_reject["recentDecisions"][-1]["status"] == "rejected"

    # 8. Execute-before clamping: ticket expiry never exceeds proposal/lease remaining lifetime (§6.1)
    prop2 = await tools["excel_edit"].invoke(
        {
            "expectedRevision": 0,
            "summary": "Clamped expiry check",
            "changes": [{"action": "xlsx.set_values", "a1Range": "A2", "values": [["7m提升绞车"]]}],
        }
    )
    assert prop2["status"] == "pending_user_confirmation"
    # Advance clock so only 20s remain on lease (< 75s default ticket TTL)
    clock.advance(100)
    granted = svc.grant_apply(
        {
            "schemaVersion": 1,
            "type": "office.apply",
            "binding": binding,
            "operationId": "op_apply_clamped",
            "expectedRevision": 0,
            "proposalId": prop2["proposalId"],
            "proposalDigest": prop2["proposalDigest"],
        },
        principal_id="alice",
    )
    exec_before = datetime.fromisoformat(granted["executeBefore"].replace("Z", "+00:00"))
    assert exec_before <= clock.now + timedelta(seconds=20)
    ack = svc.ack_apply(
        proposal_id=prop2["proposalId"],
        ticket=granted["ticket"],
        receipt={
            "schemaVersion": 1,
            "type": "office.applied",
            "binding": binding,
            "operationId": "op_apply_clamped",
            "revision": 1,
            "undoable": True,
        },
        principal_id="alice",
    )
    assert ack["type"] == "office.applied"
    state_applied = await tools["office_get_state"].invoke({})
    assert state_applied["revision"] == 1
    assert state_applied["recentDecisions"][-1]["status"] == "applied"

    # 9. Non-loopback URL raises structured OfficeContractError with OfficeProblem (not raw dict)
    with pytest.raises(Exception) as ssrf_exc:
        toolkit._ctx._loopback_request("https://evil.example.com", "GET", "/api/genesis/office/flags")
    assert ssrf_exc.value.problem.code == "NOT_ALLOWED"

    # 10. Lease renewal extends expiry; expired lease fails with STALE_BINDING
    renewed = svc.renew_lease(edit_session_id=binding["editSessionId"], binding=binding, principal_id="alice")
    assert renewed["bindingEpoch"] == 1
    assert renewed["renewIntervalSeconds"] >= 15

    clock.advance(130)
    with pytest.raises(Exception) as exc_info:
        svc.renew_lease(edit_session_id=binding["editSessionId"], binding=binding, principal_id="alice")
    assert "STALE_BINDING" in str(getattr(exc_info.value, "problem", exc_info.value))


@pytest.mark.asyncio
async def test_loopback_http_bridge_and_feature_flags_winding_down(tmp_path: Path) -> None:
    """End-to-end cross-process loopback HTTP test + feature flag winding-down mode (§9)."""
    reset_office_services_for_testing()
    set_office_flag_overrides_for_testing(None)
    assert _is_loopback_url("http://127.0.0.1:19199") is True
    assert _is_loopback_url("https://evil.example.com") is False
    assert parse_a1_range_to_rect("1", "B2:D4") == {
        "sheetId": "1",
        "rowStart": 1,
        "rowEnd": 4,
        "colStart": 1,
        "colEnd": 4,
    }

    xlsx_path = tmp_path / "loopback.xlsx"
    _write_sample_xlsx(xlsx_path)

    class _LoopbackHandler(BaseHTTPRequestHandler):
        project_root = tmp_path

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            del format, args

        def _dispatch(self) -> None:
            if not dispatch_genesis_office_request(self, urlparse(self.path)):
                self.send_response(404)
                self.end_headers()

        def do_GET(self) -> None:
            self._dispatch()

        def do_POST(self) -> None:
            self._dispatch()

        def do_PUT(self) -> None:
            self._dispatch()

        def do_DELETE(self) -> None:
            self._dispatch()

    server = HTTPServer(("127.0.0.1", 0), _LoopbackHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        from urllib.request import Request, urlopen

        base = f"http://127.0.0.1:{port}"
        headers = {
            "Host": f"127.0.0.1:{port}",
            "Origin": base,
            "Sec-Fetch-Site": "same-origin",
            "Content-Type": "application/json",
            "X-WorkPal-Principal": "bob",
        }

        def _http(method: str, path: str, body: dict | None = None, extra_headers: dict | None = None) -> tuple[int, dict]:
            h = dict(headers)
            if extra_headers:
                h.update(extra_headers)
            data = json.dumps(body).encode("utf-8") if body is not None else None
            req = Request(f"{base}{path}", data=data, headers=h, method=method)
            try:
                with urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except Exception as exc:
                code = getattr(exc, "code", 500)
                raw = exc.read().decode("utf-8") if hasattr(exc, "read") else "{}"
                return code, json.loads(raw)

        # Open session via HTTP (creates active binding pointer)
        st, opened = _http(
            "POST",
            "/api/genesis/office/sessions",
            {
                "path": "loopback.xlsx",
                "associationId": "chat_loop_1",
                "authorizedReadRanges": [{"sheetId": "1", "rowStart": 0, "rowEnd": 4, "colStart": 0, "colEnd": 4}],
                "authorizedWriteRanges": [{"sheetId": "1", "rowStart": 1, "rowEnd": 2, "colStart": 0, "colEnd": 4}],
            },
        )
        assert st == 200
        binding = opened["session"]["binding"]

        # Simulate separate AgentServer process (no in-process service injected -> uses loopback HTTP)
        toolkit = GenesisOfficeToolkit(session_id="chat_loop_1", user_id="bob", project_dir=tmp_path)
        tools = {t.card.name: t for t in toolkit.get_tools()}

        # Force loopback path by resetting in-process lookup on toolkit context via custom _find_in_process_service
        toolkit._ctx._find_in_process_service = lambda: None  # type: ignore[method-assign]

        state = await tools["office_get_state"].invoke({})
        assert state["bound"] is True
        assert state["fileName"] == "loopback.xlsx"

        prop = await tools["excel_edit"].invoke(
            {
                "expectedRevision": 0,
                "summary": "Loopback edit A2",
                "changes": [{"action": "xlsx.set_values", "a1Range": "A2", "values": [["6m提升绞车"]]}],
            }
        )
        assert prop["status"] == "pending_user_confirmation"

        # Verify proposal is visible via GET /sessions/{id}/proposals?status=pending
        st_list, listed = _http("GET", f"/api/genesis/office/sessions/{binding['editSessionId']}/proposals?status=pending")
        assert st_list == 200
        assert len(listed["items"]) == 1
        assert listed["items"][0]["proposalId"] == prop["proposalId"]

        # Now disable office.sheet flag -> NEW sessions are blocked (403), but EXISTING session enters windingDown and CAN STILL SAVE!
        set_office_flag_overrides_for_testing({"office.sheet": False})
        assert get_office_feature_flags()["office.sheet"] is False

        st_new, blocked = _http("POST", "/api/genesis/office/sessions", {"path": "loopback.xlsx"})
        assert st_new == 403
        assert blocked["error"]["detail_key"] == "office.error.featureDisabled"

        st_lease, lease_res = _http(
            "PUT",
            f"/api/genesis/office/sessions/{binding['editSessionId']}/lease",
            {"binding": binding},
        )
        assert st_lease == 200
        assert lease_res["windingDown"] is True

        st_save, save_res = _http(
            "POST",
            f"/api/genesis/office/documents/{binding['documentId']}/save",
            {
                "binding": binding,
                "operationId": "op_wind_down_save",
                "snapshotRevision": 1,
                "baseFileVersion": "v1",
                "changes": [
                    {
                        "action": "xlsx.set_values",
                        "range": {"sheetId": "1", "rowStart": 1, "rowEnd": 2, "colStart": 0, "colEnd": 1},
                        "values": [["6m提升绞车"]],
                    }
                ],
            },
            extra_headers={"If-Match": '"v1"'},
        )
        assert st_save == 200
        assert save_res["saved"]["fileVersion"] == "v2"
    finally:
        set_office_flag_overrides_for_testing(None)
        server.shutdown()
        server.server_close()


def test_large_10k_row_sparse_hydration_performance() -> None:
    """Validates §10 large-table support: 10,500 rows hydrate accurately and quickly without truncation."""
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "BigData"
    ws["A1"], ws["B1"], ws["C1"] = "序号", "设备", "功率"
    for row_idx in range(2, 10501, 5):
        ws.cell(row=row_idx, column=1, value=row_idx - 1)
        ws.cell(row=row_idx, column=2, value=f"设备-{row_idx}")
        ws.cell(row=row_idx, column=3, value=row_idx * 10)
    ws.cell(row=10500, column=1, value=10499)
    ws.cell(row=10500, column=2, value="末行设备")
    ws.cell(row=10500, column=3, value=9999)

    buf = io.BytesIO()
    wb.save(buf)

    t0 = time.perf_counter()
    hydrated = hydrate_xlsx_workbook(buf.getvalue())
    elapsed = time.perf_counter() - t0

    sheet = hydrated["sheets"][0]
    assert sheet["rowCount"] == 10500
    assert sheet["truncated"] is False
    assert sheet["cells"]["B10500"]["value"] == "末行设备"
    assert sheet["cells"]["C10500"]["value"] == 9999
    assert elapsed < 3.0, f"10.5k-row hydration took too long: {elapsed:.2f}s"


@pytest.mark.asyncio
async def test_excel_edit_coerces_llm_serialized_arguments_and_rejects_invalid_revisions(tmp_path: Path) -> None:
    """Regression test: tolerate stringified integer/JSON args from LLM tool-call adapters while rejecting bad types."""
    set_office_flag_overrides_for_testing(None)
    storage_root = tmp_path / "storage"
    doc_path = storage_root / "workspace" / "coerce.xlsx"
    doc_path.parent.mkdir(parents=True, exist_ok=True)
    _write_sample_xlsx(doc_path)

    svc = OfficeCollaborationService(storage=LocalFilesystemStorageAdapter(storage_root, tmp_path / "snaps"))
    session_msg = svc.open_session(
        storage_domain="workspace",
        canonical_locator="coerce.xlsx",
        principal_id="alice",
        association_id="sess_coerce",
        doc_format="xlsx",
        scopes=["read", "propose", "apply", "save", "save_copy", "undo"],
        actions=["xlsx.set_values", "xlsx.set_formula"],
        authorized_read_ranges=[{"sheetId": "1", "rowStart": 0, "rowEnd": 4, "colStart": 0, "colEnd": 4}],
        authorized_write_ranges=[{"sheetId": "1", "rowStart": 0, "rowEnd": 4, "colStart": 0, "colEnd": 4}],
    )
    binding = session_msg["binding"]
    svc.advance_manual_revision(binding, "alice", 2)

    toolkit = GenesisOfficeToolkit(session_id="sess_coerce", user_id="alice", service=svc)
    edit_tool = {t.card.name: t for t in toolkit.get_tools()}["excel_edit"]

    # 1. Stringified integers ("2", "2e0"), integer-valued float (2.0), omitted revision, nested args, JSON changes
    for payload in (
        {
            "expectedRevision": "2",
            "summary": "string int",
            "changes": [{"action": "xlsx.set_values", "sheetId": "1", "a1Range": "A2", "values": [["A"]]}],
        },
        {
            "expectedRevision": "2e0",
            "summary": "scientific string int",
            "changes": [{"action": "xlsx.set_values", "sheetId": "1", "a1Range": "A2", "values": [["B"]]}],
        },
        {
            "expectedRevision": 2.0,
            "summary": "float int",
            "changes": [{"action": "xlsx.set_values", "sheetId": "1", "a1Range": "A2", "values": [["C"]]}],
        },
        {
            "summary": "omitted expectedRevision defaults to active revision",
            "changes": [{"action": "xlsx.set_values", "sheetId": "1", "a1Range": "A2", "values": ["D"]}],
        },
        {
            "args": {
                "expectedRevision": "2",
                "summary": "wrapped args + JSON changes string",
                "changes": json.dumps(
                    [{"action": "xlsx.set_values", "sheetId": "1", "a1Range": "A2", "values": [["E"]]}]
                ),
            }
        },
    ):
        res = await edit_tool.invoke(payload)
        assert res.get("status") == "pending_user_confirmation", f"Unexpected failure for {payload}: {res}"
        assert res["expectedRevision"] == 2

    # 2. Invalid expectedRevision types/values are still rejected strictly
    for bad_rev in (True, False, 2.5, -1, "-1", "2.5", "abc", "", "nan", "inf"):
        res = await edit_tool.invoke(
            {
                "expectedRevision": bad_rev,
                "changes": [{"action": "xlsx.set_values", "sheetId": "1", "a1Range": "A2", "values": [["X"]]}],
            }
        )
        assert res.get("code") == "INVALID_REQUEST", f"Expected INVALID_REQUEST for {bad_rev!r}, got {res}"

