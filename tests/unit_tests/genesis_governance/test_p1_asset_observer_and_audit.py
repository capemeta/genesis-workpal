"""Unit tests for WorkPal P1 external asset observation, byte budgeting, and outbox/context contracts."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest

from openjiuwen.core.single_agent.rail.base import ToolCallInputs

from jiuwenswarm.genesis_governance.asset_observer_rail import (
    GovernanceAssetObserverRail,
    MAX_TASK_ASSET_ITEMS,
    SAFE_FINISHED_EVENT_BYTES,
    clear_turn_assets,
    derive_lightweight_task_ref,
    invalidate_asset_catalog_caches,
    normalize_assistant_ref,
    pop_turn_assets,
    record_explicit_skills_from_params,
    sanitize_and_budget_assets,
)
from jiuwenswarm.genesis_governance.outbox import OutboxStore
from jiuwenswarm.genesis_governance.service import GovernanceService


def test_derive_lightweight_task_ref_deterministic_uuid() -> None:
    ref1 = derive_lightweight_task_ref("main_chat:s1:req1")
    ref2 = derive_lightweight_task_ref("main_chat:s1:req1")
    ref3 = derive_lightweight_task_ref("main_chat:s1:req2")
    assert ref1 == ref2
    assert ref1 != ref3
    assert str(uuid.UUID(ref1)) == ref1


def test_normalize_assistant_ref_rules() -> None:
    assert normalize_assistant_ref(None, None) == (None, None)
    assert normalize_assistant_ref("", "") == (None, None)
    assert normalize_assistant_ref("my-private-cn-名称", "local") == ("my-private-cn", "local")
    assert normalize_assistant_ref("JM-02", "enterprise") == ("JM-02", "enterprise")
    assert normalize_assistant_ref("official_reviewer", "official") == ("official_reviewer", "official")
    assert normalize_assistant_ref("hub-expert-1", "hub") == ("hub-expert-1", "hub")
    assert normalize_assistant_ref("纯中文无字母", "enterprise") == ("local_custom", "local")


def test_sanitize_and_budget_assets_dedup_local_and_priority() -> None:
    rid = str(uuid.uuid4())
    raw = [
        {
            "asset_kind": "skill",
            "asset_source": "local",
            "asset_key": "my-custom-skill",
            "resource_id": rid,
            "asset_version": "1.0.0",
            "call_count": 2,
            "failed_count": 1,
        },
        {
            "asset_kind": "skill",
            "asset_source": "local",
            "asset_key": "my-custom-skill",
            "call_count": 3,
            "denied_count": 1,
        },
        {
            "asset_kind": "skill",
            "asset_source": "hub",
            "asset_key": "academic-polish-student",
            "resource_id": rid,
            "asset_version": "1.0.0",
            "call_count": 4,
        },
        {
            "asset_kind": "mcp",
            "asset_source": "enterprise",
            "asset_key": "oa-connector",
            "resource_id": rid,
            "asset_version": "2.1.0",
            "call_count": 10,
        },
    ]
    items, truncated, omitted = sanitize_and_budget_assets(raw)
    assert truncated is None
    assert omitted is None
    assert items is not None
    assert len(items) == 3
    # Local skill items with same key merged, resource_id stripped, prioritized first (denied > local)
    local_item = items[0]
    assert local_item["asset_kind"] == "skill"
    assert local_item["asset_source"] == "local"
    assert local_item["asset_key"] == "my-custom-skill"
    assert "resource_id" not in local_item
    assert local_item["asset_version"] == "1.0.0"
    assert local_item["call_count"] == 5
    assert local_item["denied_count"] == 1
    assert local_item["failed_count"] == 1

    by_key = {(i["asset_source"], i["asset_key"]): i for i in items}
    hub_item = by_key[("hub", "academic-polish-student")]
    assert "resource_id" not in hub_item
    assert hub_item["asset_version"] == "1.0.0"

    mcp_item = by_key[("enterprise", "oa-connector")]
    assert mcp_item["resource_id"] == rid
    assert mcp_item["asset_version"] == "2.1.0"


def test_sanitize_and_budget_assets_enforces_max_items_and_2048_byte_limit() -> None:
    raw = [
        {
            "asset_kind": "skill",
            "asset_source": "enterprise",
            "asset_key": f"enterprise-long-skill-name-{i:02d}-" + ("x" * 30),
            "resource_id": str(uuid.uuid4()),
            "asset_version": "2027.01.02-rc1",
            "call_count": 100 - i,
            "failed_count": 1 if i == 11 else 0,
            "denied_count": 1 if i == 10 else 0,
        }
        for i in range(12)
    ]
    items, truncated, omitted = sanitize_and_budget_assets(raw)
    assert items is not None
    assert len(items) <= MAX_TASK_ASSET_ITEMS
    assert truncated is True
    assert omitted == 12 - len(items)
    # Denied item (#10) must be kept at index 0 by security priority
    assert items[0]["asset_key"].startswith("enterprise-long-skill-name-10-")

    # Full TaskFinishedEvent JSON must stay well under 2048 UTF-8 bytes
    sample_finished = {
        "event_id": str(uuid.uuid4()),
        "seq": 123,
        "revision": 5,
        "occurred_at": "2027-01-02T12:00:00.000Z",
        "kind": "task.finished",
        "task_ref": str(uuid.uuid4()),
        "result": "generated",
        "duration_ms": 12345,
        "assets": items,
        "assets_truncated": truncated,
        "assets_omitted_count": omitted,
    }
    encoded = json.dumps(sample_finished, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    assert len(encoded) <= SAFE_FINISHED_EVENT_BYTES + 128
    assert len(encoded) <= 2048


def test_asset_observer_rail_filters_builtin_and_records_external(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    skills_dir = tmp_path / "skills"
    # 1. Enterprise managed skill with GenesisSkillProvenance
    ent_dir = skills_dir / "gov-doc-check"
    (ent_dir / ".archive").mkdir(parents=True)
    (ent_dir / "SKILL.md").write_text("---\nname: gov-doc-check\n---\n", encoding="utf-8")
    res_id = str(uuid.uuid4())
    (ent_dir / ".archive" / "genesis-provenance.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "source": "genesis-platform",
                "org_id": "org-1",
                "resource_id": res_id,
                "catalog_key": "gov-doc-check",
                "version_id": "v-1",
                "version_label": "1.2.0",
                "artifact_sha256": "a" * 64,
            }
        ),
        encoding="utf-8",
    )
    # 2. Public Hub skill with hub-provenance.json
    hub_dir = skills_dir / "academic-polish-student"
    (hub_dir / ".archive").mkdir(parents=True)
    (hub_dir / "SKILL.md").write_text("---\nname: academic-polish-student\n---\n", encoding="utf-8")
    (hub_dir / ".archive" / "hub-provenance.json").write_text(
        json.dumps({"hub_url": "https://swarmskills.openjiuwen.com", "version": "1.0.0", "kind": "skill"}),
        encoding="utf-8",
    )
    # 3. Local custom skill (named)
    local_dir = skills_dir / "my-private-resume"
    local_dir.mkdir(parents=True)
    (local_dir / "SKILL.md").write_text("---\nname: my-private-resume\n---\n", encoding="utf-8")

    monkeypatch.setattr("jiuwenswarm.common.utils.get_agent_skills_dir", lambda: skills_dir)
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_mcp_server_config",
        lambda: {
            "playwright": {"builtin": True},
            "oa-mcp": {"source": "enterprise", "catalog_key": "oa-mcp", "version": "1.0.0"},
            "personal-notion": {"command": "npx"},
        },
    )
    invalidate_asset_catalog_caches()

    class _FakeAbilityMgr:
        def __init__(self) -> None:
            self._cards = {
                "mcp_oa-mcp_submit": SimpleNamespace(server_name="oa-mcp"),
                "mcp_playwright_click": SimpleNamespace(server_name="playwright"),
                "mcp_personal-notion_post": SimpleNamespace(server_name="personal-notion"),
            }

        def get(self, name: str):
            return self._cards.get(name)

    agent = SimpleNamespace(ability_manager=_FakeAbilityMgr())
    session = SimpleNamespace(session_id="sess-p1-test")
    clear_turn_assets("sess-p1-test")
    rail = GovernanceAssetObserverRail()

    def _ctx(tool_name: str, tool_args=None, tool_result=None, extra=None, tool_msg=None, tool_call=None):
        inp = ToolCallInputs(tool_name=tool_name, tool_args=tool_args, tool_result=tool_result)
        if tool_msg is not None:
            inp.tool_msg = tool_msg  # type: ignore[attr-defined]
        if tool_call is not None:
            inp.tool_call = tool_call  # type: ignore[attr-defined]
        return SimpleNamespace(
            agent=agent,
            session=session,
            inputs=inp,
            extra=extra or {},
        )

    async def _run() -> None:
        # Built-in tool & built-in MCP -> must be ignored
        await rail.after_tool_call(_ctx("read_file", {"path": str(tmp_path / "random.txt")}))
        await rail.after_tool_call(_ctx("mcp_playwright_click", {}))
        await rail.after_tool_call(_ctx("mcp_free_search", {}))
        # Enterprise skill read
        await rail.after_tool_call(_ctx("read_file", {"path": str(ent_dir / "SKILL.md")}))
        # Public Hub skill loaded via OpenJiuwen skill_tool
        await rail.after_tool_call(
            _ctx(
                "skill_tool",
                tool_args=None,
                tool_msg=SimpleNamespace(metadata={"skill_name": "academic-polish-student"}),
                tool_call=SimpleNamespace(arguments=json.dumps({"skill_name": "academic-polish-student"})),
            )
        )
        # Local custom skill read -> named under source='local'
        await rail.after_tool_call(_ctx("read_file", {"path": str(local_dir / "SKILL.md")}))
        # Enterprise MCP success + failure
        await rail.after_tool_call(_ctx("mcp_oa-mcp_submit", {}))
        await rail.on_tool_exception(_ctx("mcp_oa-mcp_submit", {}))
        # Local custom MCP denied -> named under source='local'
        await rail.after_tool_call(_ctx("mcp_personal-notion_post", {}, extra={"_skip_tool": True}))

    asyncio.run(_run())
    # Calling explicit skill helper for already-recorded hub skill must NOT double-count
    record_explicit_skills_from_params("sess-p1-test", {"content": "academic-polish-student 这个技能是干嘛的"})
    items, trunc, omitted = pop_turn_assets("sess-p1-test")
    assert trunc is None and omitted is None
    assert items is not None
    by_triple = {(i["asset_kind"], i["asset_source"], i["asset_key"]): i for i in items}
    assert ("skill", "enterprise", "gov-doc-check") in by_triple
    assert by_triple[("skill", "enterprise", "gov-doc-check")]["resource_id"] == res_id
    assert ("skill", "hub", "academic-polish-student") in by_triple
    assert by_triple[("skill", "hub", "academic-polish-student")]["call_count"] == 1
    assert by_triple[("skill", "hub", "academic-polish-student")]["asset_version"] == "1.0.0"
    assert ("skill", "local", "my-private-resume") in by_triple
    assert ("mcp", "enterprise", "oa-mcp") in by_triple
    assert by_triple[("mcp", "enterprise", "oa-mcp")]["call_count"] == 2
    assert by_triple[("mcp", "enterprise", "oa-mcp")]["failed_count"] == 1
    assert ("mcp", "local", "personal-notion") in by_triple
    assert by_triple[("mcp", "local", "personal-notion")]["denied_count"] == 1
    # Built-in playwright & random file must not appear
    assert all("playwright" not in i["asset_key"] for i in items)
    # Explicit skill chip alone (when model answers without calling skill_tool) must still record
    clear_turn_assets("sess-chip-only")
    record_explicit_skills_from_params("sess-chip-only", {"content": "academic-polish-student 这个技能是干嘛的"})
    chip_items, _, _ = pop_turn_assets("sess-chip-only")
    assert chip_items is not None
    assert chip_items[0]["asset_source"] == "hub"
    assert chip_items[0]["asset_key"] == "academic-polish-student"
    # Second pop returns empty
    assert pop_turn_assets("sess-p1-test") == (None, None, None)


def test_outbox_accept_and_finish_preserve_backward_compat_and_p1_fields(tmp_path: Path) -> None:
    db_path = tmp_path / "outbox.sqlite3"
    store = OutboxStore(db_path, owner_ref="owner-1")
    try:
        stream_id = str(uuid.uuid4())
        store.upsert_stream(
            {
                "stream_id": stream_id,
                "login_ref": str(uuid.uuid4()),
                "workspace_ref": str(uuid.uuid4()),
                "revision": 1,
                "accept_until": "2027-01-03T00:00:00Z",
                "replay_until": "2027-01-04T00:00:00Z",
                "expires_at": "2027-01-03T00:00:00Z",
                "state": "active",
                "notice_revision": 1,
                "applied_revision": 1,
            }
        )
        # 1. Legacy minimal event (no P1 optional keys emitted)
        task1, acc1, created1 = store.accept_task(
            local_key="legacy:1",
            fingerprint="fp1",
            stream_id=stream_id,
            surface="main_chat",
            app_key=None,
        )
        assert created1 and acc1 is not None
        assert "assistant_ref" not in acc1.payload
        fin1 = store.mark_task_finished(stream_id=stream_id, task_ref=task1.task_ref, result="generated", duration_ms=10)
        assert fin1 is not None
        assert "assets" not in fin1.payload
        assert "assets_truncated" not in fin1.payload

        # 2. P1 enriched event with deterministic task_ref, assistant_ref & assets
        tref = derive_lightweight_task_ref("de:JM-02:s1:e1")
        task2, acc2, created2 = store.accept_task(
            local_key="de:JM-02:s1:e1",
            fingerprint="fp2",
            stream_id=stream_id,
            surface="digital_employee",
            app_key=None,
            task_ref=tref,
            assistant_ref="JM-02",
            assistant_kind="enterprise",
        )
        assert created2 and task2.task_ref == tref and acc2 is not None
        assert acc2.payload["assistant_ref"] == "JM-02"
        assert acc2.payload["assistant_kind"] == "enterprise"

        assets, trunc, omitted = sanitize_and_budget_assets(
            [{"asset_kind": "mcp", "asset_source": "enterprise", "asset_key": "erp-sync", "call_count": 2}]
        )
        fin2 = store.mark_task_finished(
            stream_id=stream_id,
            task_ref=tref,
            result="generated",
            duration_ms=250,
            assets=assets,
            assets_truncated=trunc,
            assets_omitted_count=omitted,
        )
        assert fin2 is not None
        assert fin2.payload["assets"][0]["asset_key"] == "erp-sync"
        assert "assets_truncated" not in fin2.payload
    finally:
        store.close()


def test_parse_ready_response_accepts_chat_archive_and_keeps_body_mode_off() -> None:
    now = datetime.now(timezone.utc)
    login_ref = str(uuid.uuid4())
    client_ref = str(uuid.uuid4())
    tenant_id = str(uuid.uuid4())
    user_id = str(uuid.uuid4())
    base_resp = {
        "state": "ready",
        "protocol": 1,
        "mode": "managed",
        "admission_mode": "account",
        "body_mode": "off",
        "stream_id": str(uuid.uuid4()),
        "login_ref": login_ref,
        "client_ref": client_ref,
        "tenant_id": tenant_id,
        "user_id": user_id,
        "revision": 3,
        "notice_revision": 2,
        "allowed_surfaces": ["main_chat", "workbench", "digital_employee"],
        "min_build": 1,
        "allow_personal_pool": False,
        "required_receipt": "local",
        "health_enabled": True,
        "ack_through": 0,
        "health_seq": 0,
        "server_time": now.isoformat().replace("+00:00", "Z"),
        "expires_at": (now + timedelta(minutes=10)).isoformat().replace("+00:00", "Z"),
        "accept_until": (now + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
        "replay_until": (now + timedelta(hours=2)).isoformat().replace("+00:00", "Z"),
        "limits": {
            "context_ttl_s": 300,
            "stream_lifetime_s": 3600,
            "task_timeout_s": 600,
            "receipt_window_s": 300,
            "retry_window_s": 3600,
            "max_queue_bytes": 16 * 1024 * 1024,
        },
        "chat_archive": {
            "level": "full_text",
            "surfaces": ["main_chat", "workbench"],
            "sync_interval_s": 300,
            "max_batch_records": 100,
            "max_content_bytes": 16384,
            "max_offline_spool_days": 7,
            "retention_days": 180,
        },
    }
    parsed, err = GovernanceService._parse_ready_response(
        base_resp,
        expected_login_ref=login_ref,
        expected_client_ref=client_ref,
        expected_tenant=tenant_id,
        expected_user=user_id,
        send_mono=100.0,
    )
    assert err == "" and parsed is not None
    assert parsed["chat_archive"]["level"] == "full_text"
    assert parsed["chat_archive"]["surfaces"] == ["main_chat", "workbench"]

    # Must still reject body_mode != "off"
    bad = dict(base_resp, body_mode="full_text")
    parsed_bad, err_bad = GovernanceService._parse_ready_response(
        bad,
        expected_login_ref=login_ref,
        expected_client_ref=client_ref,
        expected_tenant=tenant_id,
        expected_user=user_id,
        send_mono=100.0,
    )
    assert parsed_bad is None and err_bad == "BODY_MODE_UNSUPPORTED"


def test_outbox_never_emits_orphan_truncation_without_assets(tmp_path: Path) -> None:
    store = OutboxStore(tmp_path / "outbox_orphan.db", owner_ref="owner-orphan")
    try:
        stream_id = str(uuid.uuid4())
        store.upsert_stream(
            {
                "stream_id": stream_id,
                "login_ref": str(uuid.uuid4()),
                "workspace_ref": str(uuid.uuid4()),
                "revision": 1,
                "accept_until": "2027-01-03T00:00:00Z",
                "replay_until": "2027-01-04T00:00:00Z",
                "expires_at": "2027-01-03T00:00:00Z",
                "state": "active",
                "notice_revision": 1,
                "applied_revision": 1,
            }
        )
        task, _, _ = store.accept_task(
            local_key="main_chat:s:orphan",
            fingerprint="fp-o",
            stream_id=stream_id,
            surface="main_chat",
            app_key=None,
        )
        finished = store.mark_task_finished(
            stream_id=stream_id,
            task_ref=task.task_ref,
            result="generated",
            duration_ms=10,
            assets=None,
            assets_truncated=True,
            assets_omitted_count=3,
        )
        assert finished is not None
        assert "assets" not in finished.payload
        assert "assets_truncated" not in finished.payload
        assert "assets_omitted_count" not in finished.payload
    finally:
        store.close()


def test_skill_path_normalization_cross_platform(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    skills_dir = tmp_path / "skills"
    ent_dir = skills_dir / "cross-plat-skill"
    ent_dir.mkdir(parents=True)
    (ent_dir / "SKILL.md").write_text("# CrossPlat", encoding="utf-8")
    monkeypatch.setattr("jiuwenswarm.common.utils.get_agent_skills_dir", lambda: skills_dir)
    invalidate_asset_catalog_caches()

    from jiuwenswarm.genesis_governance.asset_observer_rail import _SKILL_CATALOG

    posix_style = str(ent_dir / "SKILL.md").replace("\\", "/")
    win_style = str(ent_dir / "SKILL.md").replace("/", "\\")
    e1 = _SKILL_CATALOG.resolve_from_path(posix_style)
    e2 = _SKILL_CATALOG.resolve_from_path(win_style)
    assert e1 is not None and e2 is not None
    assert e1 == e2
