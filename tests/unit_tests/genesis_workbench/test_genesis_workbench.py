"""Unit tests for jiuwenswarm.genesis_workbench (models, store, security, platform sync, router)."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import pytest

from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.models import (
    MAX_DOCK_ITEMS,
    normalize_http_url,
    normalize_icon_filename,
)
from jiuwenswarm.genesis_workbench.platform_client import (
    WorkbenchPlatformClient,
    clear_workbench_org_cache,
)
from jiuwenswarm.genesis_workbench.router import dispatch_genesis_workbench_request
from jiuwenswarm.genesis_workbench.store import WorkbenchStore
from jiuwenswarm.genesis_workbench.url_inspector import inspect_url_metadata


class _FakeHandler:
    """Minimal HTTP request handler double for router contract tests."""

    def __init__(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.command = method
        self.path = path
        raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
        self.headers = {
            "Host": "127.0.0.1:19000",
            "Content-Length": str(len(raw_body)),
            **(headers or {}),
        }
        self.rfile = io.BytesIO(raw_body)
        self.wfile = io.BytesIO()
        self.status_code: int | None = None
        self.response_headers: dict[str, str] = {}

    def send_response(self, status: int) -> None:
        self.status_code = status

    def send_header(self, key: str, value: str) -> None:
        self.response_headers[key] = value

    def end_headers(self) -> None:
        return None

    def json_body(self) -> dict[str, Any]:
        return json.loads(self.wfile.getvalue().decode("utf-8"))


class _FakeAuthService:
    """Stub GenesisAuthService for deterministic platform client tests."""

    def __init__(
        self,
        *,
        authenticated: bool = True,
        org_id: str = "org-1",
        org_name: str = "XX 科技集团",
        token: str = "fake-token",
    ) -> None:
        self._authenticated = authenticated
        self._org_id = org_id
        self._org_name = org_name
        self._token = token

    def get_status(self) -> dict[str, Any]:
        if not self._authenticated:
            return {"authenticated": False, "session": None}
        return {
            "authenticated": True,
            "session": {
                "user": {
                    "sub": "user-001",
                    "tenant_id": self._org_id,
                    "tenant_name": self._org_name,
                },
            },
        }

    def get_valid_access_token(self) -> str:
        return self._token


def test_normalize_http_url_valid_and_rejected() -> None:
    assert normalize_http_url("oa.company.com/home") == "https://oa.company.com/home"
    assert normalize_http_url("http://intranet.corp:8080/a") == "http://intranet.corp:8080/a"

    for bad in ("", "javascript:alert(1)", "file:///etc/passwd", "https://user:pass@example.com"):
        with pytest.raises(WorkbenchError):
            normalize_http_url(bad)


def test_store_personal_app_crud_and_dock_limit(tmp_path: Path) -> None:
    store = WorkbenchStore(base_dir=tmp_path / "workbench")
    created_ids: list[str] = []
    for idx in range(MAX_DOCK_ITEMS):
        app = store.create_personal_app(
            {
                "name": f"系统 {idx}",
                "url": f"https://sys{idx}.corp.example",
                "add_to_favorites": True,
                "pin_to_dock": True,
            },
        )
        created_ids.append(app.app_id)

    prefs = store.get_preferences()
    assert len(prefs.favorite_ids) == MAX_DOCK_ITEMS
    assert len(prefs.dock_ids) == MAX_DOCK_ITEMS

    # Adding a 6th app to dock must fail with DOCK_LIMIT_EXCEEDED while favorites remain unbounded.
    extra = store.create_personal_app(
        {
            "name": "第6个系统",
            "url": "https://sys6.corp.example",
            "add_to_favorites": True,
            "pin_to_dock": False,
        },
    )
    assert len(store.get_preferences().favorite_ids) == MAX_DOCK_ITEMS + 1

    with pytest.raises(WorkbenchError) as exc_info:
        store.update_preferences({"dock_ids": [*created_ids, extra.app_id]})
    assert exc_info.value.code == "DOCK_LIMIT_EXCEEDED"

    updated = store.update_personal_app(extra.app_id, {"name": "更名后的系统", "open_mode": "external"})
    assert updated.name == "更名后的系统"
    assert updated.open_mode == "external"

    # Deleting cleans up favorites/dock references.
    store.delete_personal_app(created_ids[0])
    after_prefs = store.get_preferences()
    assert created_ids[0] not in after_prefs.favorite_ids
    assert created_ids[0] not in after_prefs.dock_ids


def test_store_icon_upload_validation_and_svg_sanitization(tmp_path: Path) -> None:
    store = WorkbenchStore(base_dir=tmp_path / "workbench")
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode("ascii")
    saved = store.save_uploaded_icon(f"data:image/png;base64,{png_b64}", "image/png")
    resolved_path, mime = store.resolve_icon_file(saved["filename"])
    assert resolved_path.is_file()
    assert mime == "image/png"

    unsafe_svg = base64.b64encode(b"<svg onload='alert(1)'><script>x()</script></svg>").decode("ascii")
    with pytest.raises(WorkbenchError) as exc_info:
        store.save_uploaded_icon(unsafe_svg, "image/svg+xml")
    assert exc_info.value.code == "UNSAFE_SVG"

    with pytest.raises(WorkbenchError):
        normalize_icon_filename("../secret.png")


def test_store_import_bookmarks_html_dedupes_and_filters(tmp_path: Path) -> None:
    store = WorkbenchStore(base_dir=tmp_path / "workbench")
    html = """
    <DL><p>
      <DT><A HREF="https://oa.corp.example/todo">OA 审批</A>
      <DT><A HREF="https://oa.corp.example/todo/">OA 审批重复</A>
      <DT><A HREF="javascript:void(0)">非法脚本</A>
      <DT><A HREF="https://gitlab.corp.example">GitLab</A>
    </DL>
    """
    result = store.import_bookmarks_html(html)
    assert result["imported_count"] == 2
    assert result["skipped_count"] == 2
    assert len(store.list_personal_apps()) == 2


def test_inspect_url_blocks_loopback_and_parses_html() -> None:
    with pytest.raises(WorkbenchError) as exc_info:
        inspect_url_metadata("http://127.0.0.1:8080/admin")
    assert exc_info.value.code == "BLOCKED_URL"

    def _mock_transport(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text='<html><head><title>OA 审批中心</title><link rel="icon" href="/static/oa.ico"></head></html>',
            request=request,
        )

    def _factory(timeout: float) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(_mock_transport), timeout=timeout)

    meta = inspect_url_metadata("https://oa.example.com/home", client_factory=_factory)
    assert meta["title"] == "OA 审批中心"
    assert meta["favicon_url"] == "https://oa.example.com/static/oa.ico"
    assert meta["reachable"] is True


def test_platform_client_offline_and_fallback_and_sso(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.platform_client.get_genesis_auth_dir", lambda: tmp_path)
    clear_workbench_org_cache()

    class _Cfg:
        platform_base_url = "https://platform.genesis.test"
        assistant_url = "https://assistant.genesis.test"
        studio_url = "https://studio.genesis.test"

    monkeypatch.setattr("jiuwenswarm.genesis_workbench.platform_client.load_genesis_auth_config", lambda: _Cfg())

    offline_client = WorkbenchPlatformClient(auth_service=_FakeAuthService(authenticated=False))
    offline = offline_client.get_org_apps()
    assert offline["authenticated"] is False
    assert offline["apps"] == []

    def _transport_404(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, request=request)

    fallback_client = WorkbenchPlatformClient(
        auth_service=_FakeAuthService(authenticated=True),
        http_client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(_transport_404), timeout=t),
    )
    fallback = fallback_client.get_org_apps(force_refresh=True)
    assert fallback["authenticated"] is True
    assert fallback["sync_source"] == "configured_ecosystem"
    app_ids = {a["app_id"] for a in fallback["apps"]}
    assert {"genesis-assistant", "genesis-studio"}.issubset(app_ids)

    sso_fallback = fallback_client.request_sso_bootstrap(app_id="genesis-assistant")
    assert sso_fallback["supported"] is False

    def _transport_200(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/v1/workbench/apps"):
            return httpx.Response(
                200,
                json={
                    "org_name": "启元集团",
                    "apps": [
                        {
                            "app_id": "oa-1",
                            "name": "OA 审批",
                            "url": "https://oa.genesis.test",
                            "group": "办公协同",
                            "auth_mode": "oidc_sso",
                        },
                    ],
                },
                request=request,
            )
        return httpx.Response(
            200,
            json={"bootstrap_url": "https://auth.genesis.test/sso/bootstrap?code=abc", "expires_in": 30},
            request=request,
        )

    online_client = WorkbenchPlatformClient(
        auth_service=_FakeAuthService(authenticated=True),
        http_client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(_transport_200), timeout=t),
    )
    res = online_client.get_org_apps(force_refresh=True)
    assert res["sync_source"] == "platform"
    assert res["org_name"] == "启元集团"
    assert [a["app_id"] for a in res["apps"]] == ["oa-1"]

    sso_ok = online_client.request_sso_bootstrap(app_id="oa-1")
    assert sso_ok["supported"] is True
    assert sso_ok["bootstrap_url"] == "https://auth.genesis.test/sso/bootstrap?code=abc"


def test_router_end_to_end_and_csrf_origin_guard(tmp_path: Path) -> None:
    store = WorkbenchStore(base_dir=tmp_path / "wb")
    platform = WorkbenchPlatformClient(auth_service=_FakeAuthService(authenticated=False))

    # Reject cross-site mutating request.
    bad_origin = _FakeHandler(
        "POST",
        "/api/genesis/workbench/personal-apps",
        body={"name": "Bad", "url": "https://evil.example"},
        headers={"Origin": "https://attacker.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert dispatch_genesis_workbench_request(bad_origin, urlparse(bad_origin.path), store=store, platform_client=platform)
    assert bad_origin.status_code == 403

    # Create personal app via router.
    create_req = _FakeHandler(
        "POST",
        "/api/genesis/workbench/personal-apps",
        body={"name": "周报系统", "url": "https://weekly.corp.example", "add_to_favorites": True},
    )
    assert dispatch_genesis_workbench_request(create_req, urlparse(create_req.path), store=store, platform_client=platform)
    assert create_req.status_code == 201
    app_id = create_req.json_body()["app"]["app_id"]

    # Fetch merged catalog.
    get_req = _FakeHandler("GET", "/api/genesis/workbench/catalog")
    assert dispatch_genesis_workbench_request(get_req, urlparse(get_req.path), store=store, platform_client=platform)
    assert get_req.status_code == 200
    catalog = get_req.json_body()
    assert len(catalog["personal_apps"]) == 1
    assert app_id in catalog["preferences"]["favorite_ids"]

    # Delete app via router.
    del_req = _FakeHandler("DELETE", f"/api/genesis/workbench/personal-apps/{app_id}")
    assert dispatch_genesis_workbench_request(del_req, urlparse(del_req.path), store=store, platform_client=platform)
    assert del_req.status_code == 200
    assert del_req.json_body()["deleted"] is True


def test_create_personal_app_dock_limit_does_not_leave_ghost_record(tmp_path: Path) -> None:
    store = WorkbenchStore(base_dir=tmp_path / "wb")
    for idx in range(MAX_DOCK_ITEMS):
        store.create_personal_app(
            {"name": f"App {idx}", "url": f"https://a{idx}.corp.example", "pin_to_dock": True},
        )
    before_count = len(store.list_personal_apps())
    with pytest.raises(WorkbenchError) as exc_info:
        store.create_personal_app(
            {"name": "Overflow", "url": "https://overflow.corp.example", "pin_to_dock": True},
        )
    assert exc_info.value.code == "DOCK_LIMIT_EXCEEDED"
    assert len(store.list_personal_apps()) == before_count


def test_inspect_url_blocks_ssrf_redirect_to_loopback() -> None:
    def _redirect_transport(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"location": "http://127.0.0.1:19000/internal"},
            request=request,
        )

    def _factory(timeout: float) -> httpx.Client:
        return httpx.Client(
            transport=httpx.MockTransport(_redirect_transport),
            timeout=timeout,
            follow_redirects=False,
        )

    with pytest.raises(WorkbenchError) as exc_info:
        inspect_url_metadata("https://public.example.com/start", client_factory=_factory)
    assert exc_info.value.code == "BLOCKED_URL"


def test_platform_client_transient_error_preserves_stale_cache(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.platform_client.get_genesis_auth_dir", lambda: tmp_path)
    clear_workbench_org_cache()

    class _Cfg:
        platform_base_url = "https://platform.genesis.test"
        assistant_url = ""
        studio_url = ""

    monkeypatch.setattr("jiuwenswarm.genesis_workbench.platform_client.load_genesis_auth_config", lambda: _Cfg())

    call_count = {"n": 0}

    def _flaky_transport(request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        if call_count["n"] == 1:
            return httpx.Response(
                200,
                json={"org_name": "启元集团", "apps": [{"app_id": "oa-1", "name": "OA", "url": "https://oa.test"}]},
                request=request,
            )
        return httpx.Response(503, request=request)

    client = WorkbenchPlatformClient(
        auth_service=_FakeAuthService(authenticated=True),
        http_client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(_flaky_transport), timeout=t),
    )
    first = client.get_org_apps(force_refresh=True)
    assert first["sync_source"] == "platform"
    assert len(first["apps"]) == 1

    # Forced refresh hitting 503 should gracefully serve stale healthy cache instead of overwriting it.
    second = client.get_org_apps(force_refresh=True)
    assert second["sync_source"] == "stale_cache"
    assert len(second["apps"]) == 1
    assert second["error"] is not None


def test_agent_aggregator_reuses_experts_groups_and_colleagues(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.genesis_workbench.agents import list_workbench_agents, resolve_workbench_agent

    exp_root = tmp_path / "experts"
    exp_local = exp_root / "local"
    exp_builtin = exp_root / "builtin"
    (exp_local / "legal-pro").mkdir(parents=True)
    (exp_local / "legal-pro" / "manifest.json").write_text(
        json.dumps({"display_name": "法务合规专家", "description": "合同审查专家", "skills": ["合同风险排查"]}),
        encoding="utf-8",
    )
    (exp_local / "legal-pro" / "PROMPT.md").write_text("你是资深法务合规专家。", encoding="utf-8")
    (exp_root / "marketplace.json").write_text(
        json.dumps({"plugins": [{"id": "legal-pro", "installed": True}]}),
        encoding="utf-8",
    )

    grp_root = tmp_path / "groups"
    grp_local = grp_root / "local"
    grp_builtin = grp_root / "builtin"
    (grp_local / "finance-squad").mkdir(parents=True)
    (grp_local / "finance-squad" / "manifest.json").write_text(
        json.dumps({"display_name": "财务报销专家团", "description": "发票核验与填报"}),
        encoding="utf-8",
    )
    (grp_root / "marketplace.json").write_text(
        json.dumps({"plugins": [{"id": "finance-squad", "installed": True}]}),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "jiuwenswarm.genesis_workbench.agents.list_colleagues",
        lambda jm_dir=None: {
            "colleagues": [
                {"id": "alice-hr", "name": "HR 数字员工小爱", "description": "入职审核", "enabled": True},
            ],
        },
    )

    agents = list_workbench_agents(
        expert_roots=(exp_root / "marketplace.json", exp_local, exp_builtin),
        group_roots=(grp_root / "marketplace.json", grp_local, grp_builtin),
    )
    ids = {a.agent_id for a in agents}
    assert {"default-general", "expert:legal-pro", "group:finance-squad", "colleague:alice-hr"}.issubset(ids)

    resolved = resolve_workbench_agent(
        "legal-pro",
        expert_roots=(exp_root / "marketplace.json", exp_local, exp_builtin),
        group_roots=(grp_root / "marketplace.json", grp_local, grp_builtin),
    )
    assert resolved.agent_id == "expert:legal-pro"
    assert "法务合规" in resolved.system_prompt


def test_file_parser_supports_text_docx_and_enforces_boundaries(tmp_path: Path) -> None:
    import io
    import zipfile
    from jiuwenswarm.genesis_workbench.file_parser import (
        parse_local_allowed_file,
        parse_uploaded_file,
    )

    txt_b64 = base64.b64encode("甲方：启元科技\n合同金额：88000元".encode("utf-8")).decode("ascii")
    parsed_txt = parse_uploaded_file(filename="contract.txt", content_base64=txt_b64)
    assert "启元科技" in parsed_txt["text_excerpt"]
    assert parsed_txt["source"] == "upload"

    # Minimal valid DOCX zip archive.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>供应商名称：星河软件</w:t></w:r></w:p></w:body></w:document>",
        )
    docx_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    parsed_docx = parse_uploaded_file(filename="invoice.docx", content_base64=docx_b64)
    assert "星河软件" in parsed_docx["text_excerpt"]

    # Reject unsupported binary file.
    with pytest.raises(WorkbenchError) as bad_ext:
        parse_uploaded_file(filename="setup.exe", content_base64=base64.b64encode(b"MZ").decode("ascii"))
    assert bad_ext.value.code == "UNSUPPORTED_FILE"

    # Local file parser allows Downloads/Library and blocks arbitrary outside paths.
    dl_dir = tmp_path / "Downloads"
    lib_dir = tmp_path / "Library"
    outside = tmp_path / "secret.txt"
    dl_dir.mkdir()
    lib_dir.mkdir()
    outside.write_text("top-secret", encoding="utf-8")
    allowed_file = dl_dir / "bill.csv"
    allowed_file.write_text("item,amount\n差旅费,1200", encoding="utf-8")

    ok = parse_local_allowed_file(str(allowed_file), library_root=lib_dir, downloads_dir=dl_dir)
    assert "差旅费" in ok["text_excerpt"]

    with pytest.raises(WorkbenchError) as forbidden:
        parse_local_allowed_file(str(outside), library_root=lib_dir, downloads_dir=dl_dir)
    assert forbidden.value.code == "PATH_NOT_ALLOWED"


def test_archive_workbench_download_and_security_guards(tmp_path: Path) -> None:
    from jiuwenswarm.genesis_workbench.assistant import archive_workbench_download

    dl_dir = tmp_path / "Downloads"
    lib_dir = tmp_path / "Library"
    dl_dir.mkdir()
    lib_dir.mkdir()

    report = dl_dir / "2026财务报表.xlsx"
    report.write_bytes(b"mock-xlsx-bytes")

    archived = archive_workbench_download(
        source_path=str(report),
        target_dir="工作台下载",
        app_name="ERP 财务",
        library_root=lib_dir,
        downloads_dir=dl_dir,
        audit_base_dir=tmp_path / "wb",
    )
    assert archived["name"] == "2026财务报表.xlsx"
    assert (lib_dir / "工作台下载" / "2026财务报表.xlsx").is_file()

    # Block executable installer archival.
    exe_file = dl_dir / "installer.exe"
    exe_file.write_bytes(b"MZ")
    with pytest.raises(WorkbenchError) as bad_type:
        archive_workbench_download(
            source_path=str(exe_file),
            library_root=lib_dir,
            downloads_dir=dl_dir,
        )
    assert bad_type.value.code == "FORBIDDEN_FILE_TYPE"

    # Block archiving files outside Downloads directory.
    outside = tmp_path / "private.txt"
    outside.write_text("nope", encoding="utf-8")
    with pytest.raises(WorkbenchError) as bad_path:
        archive_workbench_download(
            source_path=str(outside),
            library_root=lib_dir,
            downloads_dir=dl_dir,
        )
    assert bad_path.value.code == "PATH_NOT_ALLOWED"


def test_router_phase2_endpoints(tmp_path: Path) -> None:
    store = WorkbenchStore(base_dir=tmp_path / "wb")
    platform = WorkbenchPlatformClient(auth_service=_FakeAuthService(authenticated=False))

    # GET /agents
    agents_req = _FakeHandler("GET", "/api/genesis/workbench/agents")
    assert dispatch_genesis_workbench_request(agents_req, urlparse(agents_req.path), store=store, platform_client=platform)
    assert agents_req.status_code == 200
    assert any(a["agent_id"] == "default-general" for a in agents_req.json_body()["agents"])

    # POST /assistant/parse-file
    txt_b64 = base64.b64encode("测试报销单：500元".encode("utf-8")).decode("ascii")
    parse_req = _FakeHandler(
        "POST",
        "/api/genesis/workbench/assistant/parse-file",
        body={"filename": "note.txt", "content_base64": txt_b64},
    )
    assert dispatch_genesis_workbench_request(parse_req, urlparse(parse_req.path), store=store, platform_client=platform)
    assert parse_req.status_code == 200
    assert "500元" in parse_req.json_body()["attachment"]["text_excerpt"]

    # POST /assistant/audit-log
    audit_req = _FakeHandler(
        "POST",
        "/api/genesis/workbench/assistant/audit-log",
        body={"action": "apply_fill_plan", "app_id": "oa", "agent_id": "default-general", "mode": "guided_auto"},
    )
    assert dispatch_genesis_workbench_request(audit_req, urlparse(audit_req.path), store=store, platform_client=platform)
    assert audit_req.status_code == 201
    assert audit_req.json_body()["recorded"] is True

    bad_audit = _FakeHandler(
        "POST",
        "/api/genesis/workbench/assistant/audit-log",
        body={"action": "arbitrary_evil"},
    )
    assert dispatch_genesis_workbench_request(bad_audit, urlparse(bad_audit.path), store=store, platform_client=platform)
    assert bad_audit.status_code == 400


def test_file_parser_zip_bomb_guard_and_audit_redaction(tmp_path: Path) -> None:
    import io
    import zipfile
    from jiuwenswarm.genesis_workbench import file_parser
    from jiuwenswarm.genesis_workbench.assistant import append_audit_event

    # Verify bounded ZIP member reader blocks oversized uncompressed XML payload.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "A" * 2048)
    with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as zf:
        with pytest.raises(WorkbenchError) as bomb_err:
            file_parser._read_zip_member_bounded(zf, "word/document.xml", max_bytes=1024)
        assert bomb_err.value.code == "FILE_TOO_LARGE"

    # Verify audit event strips secret keys from detail payload.
    rec = append_audit_event(
        "apply_fill_plan",
        app_id="oa",
        detail={"applied_count": 2, "password": "plain-text-secret", "api_token": "tok-999"},
        base_dir=tmp_path / "wb",
    )
    assert rec["detail"]["applied_count"] == 2
    assert rec["detail"]["password"] == "[REDACTED]"
    assert rec["detail"]["api_token"] == "[REDACTED]"
    written = (tmp_path / "wb" / "audit_logs.jsonl").read_text(encoding="utf-8")
    assert "plain-text-secret" not in written
    assert "tok-999" not in written


def test_vision_ocr_for_image_and_scanned_pdf_and_relative_library_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.genesis_workbench import file_parser

    captured_calls: list[list[dict[str, Any]]] = []

    def _mock_vision(messages: list[dict[str, Any]]) -> str:
        captured_calls.append(messages)
        return "发票号码：INV-2026-009\n购方名称：启元科技有限公司\n合计金额：12800.00元"

    # 1. Image upload triggers multimodal vision OCR.
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake-invoice-image").decode("ascii")
    parsed_img = file_parser.parse_uploaded_file(
        filename="invoice.png",
        content_base64=png_b64,
        vision_caller=_mock_vision,
    )
    assert parsed_img["ocr_used"] is True
    assert "INV-2026-009" in parsed_img["text_excerpt"]
    assert len(captured_calls) == 1

    # 2. Scanned PDF (no text layer) falls back to rendered page Vision OCR.
    monkeypatch.setattr(
        file_parser,
        "_render_pdf_pages_as_data_urls",
        lambda _raw, max_pages=3: ["data:image/jpeg;base64,/9j/4AAQ"],
    )
    pdf_b64 = base64.b64encode(b"%PDF-1.4 scanned-image-only").decode("ascii")
    parsed_pdf = file_parser.parse_uploaded_file(
        filename="scan.pdf",
        content_base64=pdf_b64,
        vision_caller=_mock_vision,
    )
    assert parsed_pdf["ocr_used"] is True
    assert "12800.00" in parsed_pdf["text_excerpt"]

    # 3. Relative path under source='library' resolves cleanly inside library_root and blocks traversal.
    lib_dir = tmp_path / "Library"
    (lib_dir / "合同").mkdir(parents=True)
    (lib_dir / "合同" / "协议.txt").write_text("乙方：星云智能", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("forbidden", encoding="utf-8")

    rel_parsed = file_parser.parse_local_allowed_file(
        "合同/协议.txt",
        source="library",
        library_root=lib_dir,
        downloads_dir=tmp_path / "Downloads",
    )
    assert "星云智能" in rel_parsed["text_excerpt"]

    with pytest.raises(WorkbenchError) as trav:
        file_parser.parse_local_allowed_file(
            "../outside.txt",
            source="library",
            library_root=lib_dir,
            downloads_dir=tmp_path / "Downloads",
        )
    assert trav.value.code == "PATH_NOT_ALLOWED"


def test_router_phase3_skills_and_vision_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.genesis_workbench.vision_ocr import validate_image_data_url

    skills_dir = tmp_path / "agent_skills"
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.skills_recorder.get_agent_skills_dir", lambda: skills_dir)

    store = WorkbenchStore(base_dir=tmp_path / "wb")
    platform = WorkbenchPlatformClient(auth_service=_FakeAuthService(authenticated=False))

    skill_dir = skills_dir / "travel-recorded"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: travel-recorded\nsource: workbench-recorder\n---\nRecorded guidance\n",
        encoding="utf-8",
    )

    # New recordings have a single compiler endpoint.
    synth_req = _FakeHandler(
        "POST",
        "/api/genesis/workbench/skills/synthesize",
        body={
            "name": "报销单录入",
            "app_name": "OA",
            "page_url": "javascript:alert(1)",
            "steps": [{"kind": "input", "tag": "input", "label": "事由", "valuePreview": "客户拜访"}],
        },
    )
    assert dispatch_genesis_workbench_request(synth_req, urlparse(synth_req.path), store=store, platform_client=platform)
    assert synth_req.status_code == 404

    # GET /skills lists the recorded skill.
    list_req = _FakeHandler("GET", "/api/genesis/workbench/skills")
    assert dispatch_genesis_workbench_request(list_req, urlparse(list_req.path), store=store, platform_client=platform)
    assert list_req.status_code == 200
    assert any(s["slug"] == "travel-recorded" for s in list_req.json_body()["skills"])

    # Invalid image data URLs are strictly rejected by O(n) validator.
    with pytest.raises(WorkbenchError):
        validate_image_data_url("data:image/svg+xml;base64,PHN2Zz4=")
    with pytest.raises(WorkbenchError):
        validate_image_data_url("data:image/png;base64,!!!not-base64!!!")


def test_platform_client_401_triggers_refresh_retry_and_updates_auth_degraded_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import time
    import jiuwenswarm.common.paths as paths_mod
    from jiuwenswarm.genesis_auth.oidc import GenesisAuthService
    from jiuwenswarm.genesis_auth.store import GenesisSessionRecord, GenesisSessionStore, GenesisUserProfile

    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GENESIS_AUTH_ISSUER", "http://127.0.0.1:9100/genesis-auth")
    monkeypatch.setenv("GENESIS_PLATFORM_BASE_URL", "http://127.0.0.1:8200")
    monkeypatch.setattr(paths_mod, "_workspace_base_dir", tmp_path)
    paths_mod.reset_path_caches()
    clear_workbench_org_cache()

    store = GenesisSessionStore(path=tmp_path / "auth" / "genesis_session.json")
    store.save(
        GenesisSessionRecord(
            issuer="http://127.0.0.1:9100/genesis-auth",
            client_id="genesis-workpal-native",
            access_token="expired-token",
            refresh_token="refresh-1",
            expires_at=time.time() + 3600,
            obtained_at=time.time(),
            login_generation="gen-wb",
            user=GenesisUserProfile(sub="u-1", tenant_id="t-1", tenant_name="默认租户"),
            platform_connected=True,
            platform_status_message="启元平台连接正常",
        ),
    )

    scenario = {"mode": "recover", "workbench_calls": 0}

    def _transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": "http://127.0.0.1:9100/genesis-auth",
                    "authorization_endpoint": "http://127.0.0.1:9100/genesis-auth/oauth2/authorize",
                    "token_endpoint": "http://127.0.0.1:9100/genesis-auth/oauth2/token",
                },
                request=request,
            )
        if url.endswith("/oauth2/token"):
            if scenario["mode"] == "revoked":
                return httpx.Response(400, json={"error": "invalid_grant"}, request=request)
            return httpx.Response(
                200,
                json={"access_token": "fresh-token", "refresh_token": "refresh-2", "expires_in": 3600},
                request=request,
            )
        if "/api/v1/workbench/apps" in url:
            scenario["workbench_calls"] += 1
            if scenario["mode"] == "recover" and request.headers.get("Authorization") == "Bearer fresh-token":
                return httpx.Response(
                    200,
                    json={
                        "org_name": "默认租户",
                        "apps": [
                            {"app_id": "genesis-studio", "name": "启元 Studio", "url": "http://127.0.0.1:8100/genesis-studio"},
                        ],
                    },
                    request=request,
                )
            return httpx.Response(401, json={"detail": "unauthorized"}, request=request)
        if url.endswith("/oauth2/web-sso-handoff"):
            return httpx.Response(
                200,
                json={"launch_url": "http://127.0.0.1:9100/genesis-auth/sso/handoff?ticket=wb-1", "expires_in": 30},
                request=request,
            )
        return httpx.Response(404, request=request)

    http_factory = lambda timeout: httpx.Client(transport=httpx.MockTransport(_transport), timeout=timeout)
    auth_svc = GenesisAuthService(store=store, http_client_factory=http_factory)
    client = WorkbenchPlatformClient(auth_service=auth_svc, http_client_factory=http_factory)

    # 1. 401 on workbench/apps triggers refresh + retry -> succeeds.
    ok_res = client.get_org_apps(force_refresh=True)
    assert ok_res["sync_source"] == "platform"
    assert ok_res["error"] is None
    assert scenario["workbench_calls"] == 2
    assert auth_svc.get_status()["session"]["platform_auth_degraded"] is False

    # 2. Native Auth web-sso-handoff is used by request_sso_bootstrap.
    sso = client.request_sso_bootstrap(app_id="genesis-studio", fallback_url="http://127.0.0.1:8100/genesis-studio")
    assert sso["supported"] is True
    assert sso["mode"] == "handoff_redirect"
    assert sso["launch_url"].endswith("ticket=wb-1")

    # 3. Persistent 401 after refresh flips auth status to platform_auth_degraded=True.
    scenario["mode"] = "persistent_401"
    clear_workbench_org_cache()
    degraded_res = client.get_org_apps(force_refresh=True)
    assert degraded_res["error"]["code"] == "PLATFORM_HTTP_401"
    assert auth_svc.get_status()["session"]["platform_auth_degraded"] is True

    # 4. Revoked refresh token (invalid_grant) clears local session and reports SESSION_EXPIRED.
    scenario["mode"] = "revoked"
    expired_res = client.get_org_apps(force_refresh=True)
    assert expired_res["authenticated"] is False
    assert expired_res["error"]["code"] == "SESSION_EXPIRED"
    assert store.load() is None
    paths_mod.reset_path_caches()









def test_phase1_default_agent_profile_yaml_and_skill_hydration(tmp_path: Path) -> None:
    from jiuwenswarm.genesis_workbench.agents import default_workbench_agent, hydrate_agent_skills

    agent = default_workbench_agent()
    assert agent.agent_id == "default-general"
    assert "click" in agent.tool_allowlist
    assert "navigate" in agent.tool_allowlist
    assert "shell" not in agent.tool_allowlist

    # Create a matching workbench recorded skill and verify hydration injects SKILL.md guidance.
    skills_root = tmp_path / "skills"
    skill_dir = skills_root / "wb-studio-agents"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: wb-studio-agents\n"
        "display_name: Studio智能体统计\n"
        "source: workbench-recorder\n"
        "app_name: 启元AI Studio\n"
        "target_url: http://127.0.0.1:8100/genesis-studio/agents\n"
        "---\n\n"
        "# Studio智能体统计\n1. 点击顶部导航「智能体」并统计总数。\n",
        encoding="utf-8",
    )

    hydrated = hydrate_agent_skills(
        agent,
        app_name="启元AI Studio",
        page_url="http://127.0.0.1:8100/genesis-studio/knowledge-base",
        skills_dir=skills_root,
    )
    assert "Studio智能体统计" in hydrated.loaded_skill_names
    assert "点击顶部导航「智能体」" in hydrated.loaded_skill_instructions


def test_agent_catalog_resolves_localized_dicts_and_capability_hub_layout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.genesis_workbench.agents import (
        DEFAULT_BROWSER_AUTOMATION_SKILL_ID,
        ensure_default_workbench_browser_skill,
        list_workbench_agents,
    )
    from jiuwenswarm.genesis_workbench.skills_recorder import list_recorded_workbench_skills

    # 1) Localized dict fields on built-in group must render clean Chinese strings, never raw Python dict repr.
    grp_root = tmp_path / "groups"
    grp_local = grp_root / "local"
    grp_builtin = grp_root / "built_in"
    (grp_builtin / "designer").mkdir(parents=True)
    (grp_builtin / "designer" / "manifest.json").write_text(
        json.dumps(
            {
                "package_type": "agent_group",
                "name": "designer",
                "display_name": {"zh": "设计专家团", "en": "Design Experts"},
                "display_description": {"zh": "专业视觉与交互设计团队", "en": "Visual design team"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (grp_root / "marketplace.json").write_text(
        json.dumps({"plugins": [{"id": "designer", "installed": True, "source": "builtin"}]}),
        encoding="utf-8",
    )

    # 2) Capability Hub local agent_template layout: persona/*.md, skills[].dir, mcps[].connector, quick_inputs, workbench_automation.
    exp_root = tmp_path / "experts"
    exp_local = exp_root / "local"
    exp_builtin = exp_root / "built_in"
    pkg = exp_local / "studio-helper"
    (pkg / "persona").mkdir(parents=True)
    (pkg / "persona" / "studio-helper.md").write_text("你是启元AI Studio专属协同专家。", encoding="utf-8")
    (pkg / "manifest.json").write_text(
        json.dumps(
            {
                "package_type": "agent_template",
                "name": "启元AI Studio专属助手",
                "display_name": {"zh": "启元AI Studio专属助手", "en": "Studio Helper"},
                "display_description": {"zh": "统计知识库并生成台账", "en": "KB stats"},
                "skills": [
                    {"dir": "./skills/workbench-browser-automation", "mode": "all"},
                    {"dir": "./skills/wb-studio-flow", "mode": "all"},
                ],
                "mcps": [{"connector": "github"}],
                "quick_inputs": [
                    {"zh": "统计当前知识库数量", "en": "Count KBs"},
                    {"zh": "导出今日智能体明细", "en": "Export agents"},
                ],
                "workbench_automation": {
                    "bound_app_ids": ["app-studio"],
                    "allowed_origins": ["http://127.0.0.1:8100"],
                    "default_exec_mode": "guided_auto",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (exp_root / "marketplace.json").write_text(
        json.dumps({"plugins": [{"id": "studio-helper", "installed": True, "source": "local"}]}),
        encoding="utf-8",
    )

    monkeypatch.setattr("jiuwenswarm.genesis_workbench.agents.list_colleagues", lambda jm_dir=None: {"colleagues": []})

    agents = list_workbench_agents(
        expert_roots=(exp_root / "marketplace.json", exp_local, exp_builtin),
        group_roots=(grp_root / "marketplace.json", grp_local, grp_builtin),
    )
    by_id = {a.agent_id: a for a in agents}

    designer = by_id["group:designer"]
    assert designer.name == "设计专家团"
    assert "{" not in designer.name
    assert designer.description == "专业视觉与交互设计团队"
    assert designer.editable is False

    studio = by_id["expert:studio-helper"]
    assert studio.name == "启元AI Studio专属助手"
    assert studio.description == "统计知识库并生成台账"
    assert "启元AI Studio专属协同专家" in studio.system_prompt
    assert studio.skills == ["workbench-browser-automation", "wb-studio-flow"]
    assert studio.mcps == ["github"]
    assert studio.suggested_prompts == ["统计当前知识库数量", "导出今日智能体明细"]
    assert studio.bound_app_ids == ["app-studio"]
    assert studio.allowed_origins == ["http://127.0.0.1:8100"]
    assert studio.default_exec_mode == "guided_auto"
    assert studio.editable is True
    assert studio.source == "local"

    # 3) ensure_default_workbench_browser_skill creates once, preserves user edits, and stays out of recorded skills.
    skills_dir = tmp_path / "skills"
    skill_id = ensure_default_workbench_browser_skill(skills_dir=skills_dir)
    assert skill_id == DEFAULT_BROWSER_AUTOMATION_SKILL_ID
    skill_md = skills_dir / skill_id / "SKILL.md"
    assert skill_md.is_file()
    assert list_recorded_workbench_skills(skills_dir=skills_dir) == []

    skill_md.write_text("---\nname: workbench-browser-automation\nsource: workbench-builtin\n---\n自定义内容\n", encoding="utf-8")
    ensure_default_workbench_browser_skill(skills_dir=skills_dir)
    assert "自定义内容" in skill_md.read_text(encoding="utf-8")


def test_extension_package_manager_sanitizes_workbench_automation() -> None:
    from jiuwenswarm.server.runtime.extension_package_manager import _sanitize_workbench_automation

    assert _sanitize_workbench_automation(None) is None
    assert _sanitize_workbench_automation({}) is None

    cleaned = _sanitize_workbench_automation(
        {
            "bound_app_ids": ["app-1", "app-1", "  "],
            "allowed_origins": [
                "http://127.0.0.1:8100/genesis-studio/agents",
                "javascript:alert(1)",
                "file:///etc/passwd",
                "HTTPS://OA.Corp.Example/home",
            ],
            "default_exec_mode": "read_only",
        },
    )
    assert cleaned == {
        "bound_app_ids": ["app-1"],
        "allowed_origins": ["http://127.0.0.1:8100", "https://oa.corp.example"],
        "default_exec_mode": "read_only",
    }


