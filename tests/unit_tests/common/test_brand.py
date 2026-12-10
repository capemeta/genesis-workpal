# Copyright (c) Genesis AI. All rights reserved.

"""Unit tests for centralized downstream brand configuration and prompts."""

from __future__ import annotations

from jiuwenswarm.agents.harness.code.prompt.code_prompt_builder import (
    build_code_system_prompt,
)
from jiuwenswarm.agents.harness.common.prompt.prompt_builder import (
    build_agent_identity_prompt,
)
from jiuwenswarm.common.brand import (
    BRAND_FAMILY_EN,
    BRAND_FAMILY_ZH,
    DEFAULT_COLLEAGUE_NAME_ZH,
    PRODUCT_NAME_EN,
    PRODUCT_NAME_ZH,
    get_brand_family,
    get_product_name,
)
from jiuwenswarm.server.jiuwenmate.service import DEFAULT_COLLEAGUE


def test_brand_defaults_and_language_resolution(monkeypatch) -> None:
    monkeypatch.delenv("GENESIS_PRODUCT_NAME_ZH", raising=False)
    monkeypatch.delenv("GENESIS_PRODUCT_NAME_EN", raising=False)
    monkeypatch.delenv("GENESIS_BRAND_FAMILY_ZH", raising=False)
    monkeypatch.delenv("GENESIS_BRAND_FAMILY_EN", raising=False)

    assert get_product_name("cn") == "启元AI WorkPal"
    assert get_product_name("zh-CN") == PRODUCT_NAME_ZH
    assert get_product_name("en") == "genesis WorkPal"
    assert get_brand_family("zh") == BRAND_FAMILY_ZH
    assert get_brand_family("en") == BRAND_FAMILY_EN


def test_brand_env_overrides(monkeypatch) -> None:
    monkeypatch.setenv("GENESIS_PRODUCT_NAME_ZH", "自定义WorkPal")
    monkeypatch.setenv("GENESIS_PRODUCT_NAME_EN", "Custom WorkPal")
    monkeypatch.setenv("GENESIS_BRAND_FAMILY_ZH", "自定义品牌")
    monkeypatch.setenv("GENESIS_BRAND_FAMILY_EN", "Custom Brand")

    assert get_product_name("cn") == "自定义WorkPal"
    assert get_product_name("en") == "Custom WorkPal"
    assert get_brand_family("cn") == "自定义品牌"
    assert get_brand_family("en") == "Custom Brand"


def test_general_identity_prompt_uses_genesis_workpal_branding(monkeypatch) -> None:
    monkeypatch.delenv("GENESIS_PRODUCT_NAME_ZH", raising=False)
    monkeypatch.delenv("GENESIS_PRODUCT_NAME_EN", raising=False)

    cn_prompt = build_agent_identity_prompt("cn")
    en_prompt = build_agent_identity_prompt("en")

    assert PRODUCT_NAME_ZH in cn_prompt
    assert "JiuwenSwarm" not in cn_prompt
    assert PRODUCT_NAME_EN in en_prompt
    assert "JiuwenSwarm" not in en_prompt


def test_code_system_prompt_uses_genesis_workpal_branding(monkeypatch) -> None:
    monkeypatch.delenv("GENESIS_PRODUCT_NAME_EN", raising=False)

    prompt = build_code_system_prompt()

    assert f"You are {PRODUCT_NAME_EN} (Code Mode)" in prompt
    assert f"by {BRAND_FAMILY_EN} that helps users" in prompt
    assert "You are JiuwenSwarm" not in prompt


def test_default_digital_colleague_uses_xiaoyuan() -> None:
    assert DEFAULT_COLLEAGUE.name == DEFAULT_COLLEAGUE_NAME_ZH == "小元"
    assert f"你是{DEFAULT_COLLEAGUE_NAME_ZH}" in DEFAULT_COLLEAGUE.persona
    assert "小九" not in DEFAULT_COLLEAGUE.persona
