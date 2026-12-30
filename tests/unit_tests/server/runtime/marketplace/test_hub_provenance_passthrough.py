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
            "origin_label": "生态同步 · OpenJiuwen 生态",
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
    assert item.origin_label == "生态同步 · OpenJiuwen 生态"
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
    assert legacy_detail.publisher_verified is False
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
            "origin_type": "community",
            "origin_label": "成员投稿上架",
            "origin_source_key": "tenant-upload",
            "publisher_type": "user",
            "publisher_official": False,
            "publisher_verified": False,
            "upstream_author": "",
            "badges": ["new"],
        }
    )
    assert rec is not None
    assert rec["origin_type"] == "community"
    assert rec["origin_label"] == "成员投稿上架"
    assert rec["publisher_name"] == "张三"
    assert rec["publisher_verified"] is False
    assert rec["badges"] == ["new"]

    merged = SkillManager._merge_skillhub_public_detail(
        {
            "asset_id": "sk-1",
            "origin_type": "synced",
            "origin_label": "生态同步 · OpenJiuwen 生态",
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
    assert merged["origin_label"] == "生态同步 · OpenJiuwen 生态"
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
