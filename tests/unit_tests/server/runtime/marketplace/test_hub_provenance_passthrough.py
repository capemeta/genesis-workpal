# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for unified marketplace provenance passthrough in WorkPal."""

from __future__ import annotations

from jiuwenswarm.extensions.swarm_connector_hub.provider import _provenance_metadata
from jiuwenswarm.extensions_v2.management.hub_catalog import hub_metric_fields as sys_metric_fields
from jiuwenswarm.server.runtime.extension_package_manager import _hub_metric_fields as equip_metric_fields
from jiuwenswarm.server.runtime.marketplace.hub_asset_port import HubAssetDetail, HubAssetSummary
from jiuwenswarm.server.runtime.marketplace.hub_models import HubCatalogItem, HubVersionDetail
from jiuwenswarm.server.runtime.mcp.marketplace import _hub_metric_fields as mcp_metric_fields
from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager


def test_hub_models_parse_provenance_and_default_safely() -> None:
    item = HubCatalogItem.from_payload(
        {
            "asset_id": "asset-1",
            "asset_type": "agent-template",
            "plugin_type": "agent-template",
            "name": "legal-expert",
            "display_name": "法务专家",
            "short_desc": "合同审查专家",
            "latest_version": "1.2.0",
            "public_latest_version": "1.2.0",
            "publisher_name": "启元官方",
            "origin_type": "synced",
            "origin_label": "生态精选 · OpenJiuwen 生态",
            "origin_source_key": "openjiuwen-official",
            "publisher_type": "platform",
            "publisher_official": True,
            "publisher_verified": True,
            "upstream_author": "openjiuwen-legal",
            "badges": ["official_pick"],
            "install_count": 42,
        }
    )
    assert item.origin_type == "synced"
    assert item.origin_label == "生态精选 · OpenJiuwen 生态"
    assert item.origin_source_key == "openjiuwen-official"
    assert item.publisher_type == "platform"
    assert item.publisher_official is True
    assert item.publisher_verified is True
    assert item.upstream_author == "openjiuwen-legal"
    assert item.badges == ("official_pick",)

    legacy_detail = HubVersionDetail.from_payload(
        {
            "asset_id": "asset-2",
            "version": "1.0.0",
            "name": "legacy-skill",
            "publisher_display_name": "研发组",
        }
    )
    assert legacy_detail.publisher_name == "研发组"
    assert legacy_detail.origin_type == ""
    assert legacy_detail.publisher_official is None
    assert legacy_detail.publisher_verified is None
    assert legacy_detail.badges == ()


def test_metric_serializers_preserve_provenance_across_all_surfaces() -> None:
    summary = HubAssetSummary(
        kind="mcp",
        asset_id="mcp-1",
        display_name="企业知识连接器",
        short_description="连接企业内部知识库",
        public_latest_version="1.0.0",
        icon_uri="",
        tags=("知识库",),
        package_name="kb-mcp",
        publisher_name="平台架构组",
        origin_type="org",
        origin_label="组织内部发布",
        origin_source_key="tenant-upload",
        publisher_type="tenant",
        publisher_official=False,
        publisher_verified=True,
        upstream_author="",
        badges=("featured",),
    )

    for fields in (
        equip_metric_fields(summary),
        sys_metric_fields(summary),
        mcp_metric_fields(summary),
    ):
        assert fields["publisher_name"] == "平台架构组"
        assert fields["origin_type"] == "org"
        assert fields["origin_label"] == "组织内部发布"
        assert fields["origin_source_key"] == "tenant-upload"
        assert fields["publisher_type"] == "tenant"
        assert fields["publisher_official"] is False
        assert fields["publisher_verified"] is True
        assert fields["badges"] == ["featured"]

    meta = _provenance_metadata(summary)
    assert meta["origin_type"] == "org"
    assert meta["publisher_verified"] is True
    assert meta["badges"] == ["featured"]


def test_skill_manager_mappers_preserve_provenance() -> None:
    rec = SkillManager._map_swarmskills_recommend_item(
        {
            "asset_id": "sk-1",
            "name": "contract-review",
            "display_name": "合同审查",
            "short_desc": "自动识别合同风险点",
            "latest_version": "2.0.0",
            "plugin_type": "skill",
            "publisher_name": "张三",
            "origin_type": "org",
            "origin_label": "组织内部发布",
            "origin_source_key": "tenant-upload",
            "publisher_type": "tenant",
            "publisher_official": False,
            "publisher_verified": True,
            "upstream_author": "",
            "badges": ["new"],
        }
    )
    assert rec is not None
    assert rec["origin_type"] == "org"
    assert rec["origin_label"] == "组织内部发布"
    assert rec["publisher_name"] == "张三"
    assert rec["publisher_official"] is False
    assert rec["publisher_verified"] is True
    assert rec["badges"] == ["new"]

    legacy_rec = SkillManager._map_swarmskills_recommend_item(
        {
            "asset_id": "sk-legacy",
            "name": "legacy-skill",
            "display_name": "旧协议技能",
            "short_desc": "无来源字段",
            "latest_version": "1.0.0",
            "plugin_type": "skill",
            "publisher_name": "启元官方",
        }
    )
    assert legacy_rec is not None
    assert legacy_rec["publisher_official"] is None
    assert legacy_rec["publisher_verified"] is None

    merged = SkillManager._merge_skillhub_public_detail(
        {
            "asset_id": "sk-1",
            "origin_type": "synced",
            "origin_label": "生态精选 · OpenJiuwen 生态",
            "publisher_verified": True,
            "upstream_author": "orig-author",
        },
        {
            "asset_id": "sk-1",
            "version": "2.0.0",
            "name": "contract-review",
            "display_name": "合同审查",
            "short_desc": "简介",
            "detail_desc": "详情",
            "publisher_name": "启元官方",
        },
    )
    assert merged["origin_type"] == "synced"
    assert merged["origin_label"] == "生态精选 · OpenJiuwen 生态"
    assert merged["publisher_official"] is None
    assert merged["publisher_verified"] is True
    assert merged["upstream_author"] == "orig-author"

    detail = HubAssetDetail(
        kind="app",
        asset_id="app-1",
        version="1.0.0",
        display_name="财务对账应用",
        short_description="对账",
        detail_description="详细说明",
        icon_uri="",
        tags=(),
        publisher_name="财务部",
        origin_type="org",
        origin_label="组织内部发布",
        publisher_verified=True,
    )
    assert detail.origin_type == "org"
    assert detail.publisher_verified is True


def test_hub_catalog_cache_preserves_provenance_fields(tmp_path) -> None:
    """Verify safe_metadata & HubCatalogCache round-trip preserve all provenance fields."""
    from jiuwenswarm.server.runtime.marketplace.hub_catalog_cache import (
        HubCatalogCache,
        safe_metadata,
    )

    sample = {
        "complete": True,
        "items": [
            {
                "kind": "agent_group",
                "asset_id": "ag-1",
                "display_name": "PPT 生成专家团",
                "short_description": "生成 PPT",
                "public_latest_version": "1.0.0",
                "icon_uri": "",
                "tags": ["演示文稿"],
                "package_name": "presentation-generation",
                "category_name": "办公效率",
                "category_id": "office-productivity",
                "publisher_name": "启元官方",
                "origin_type": "synced",
                "origin_label": "生态精选 · OpenJiuwen 生态",
                "origin_source_key": "openjiuwen-official",
                "publisher_type": "platform",
                "publisher_official": True,
                "publisher_verified": True,
                "upstream_author": "jiuwen-team",
                "badges": ["official_pick"],
            }
        ],
    }
    sanitized = safe_metadata(sample)
    card = sanitized["items"][0]
    assert card["origin_type"] == "synced"
    assert card["origin_label"] == "生态精选 · OpenJiuwen 生态"
    assert card["origin_source_key"] == "openjiuwen-official"
    assert card["publisher_type"] == "platform"
    assert card["publisher_official"] is True
    assert card["publisher_verified"] is True
    assert card["upstream_author"] == "jiuwen-team"
    assert card["badges"] == ["official_pick"]

    cache = HubCatalogCache(tmp_path / "catalog-cache.sqlite")
    cache._put("k1", sample, public=True)
    _, stored = cache.entries["k1"]
    assert stored["items"][0]["origin_type"] == "synced"
    assert stored["items"][0]["publisher_official"] is True
    if cache.db:
        cache.db.close()
