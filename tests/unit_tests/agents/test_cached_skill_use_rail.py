"""Regression tests for CachedSkillUseRail live-validated cross-session caching."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from openjiuwen.core.sys_operation.base import OperationMode

from jiuwenswarm.agents.harness.common.rails import cached_skill_use_rail
from jiuwenswarm.agents.harness.common.rails.cached_skill_use_rail import (
    CachedSkillUseRail,
    clear_skill_metadata_cache,
)


def _write_skill_md(skill_dir: Path, name: str, description: str, description_en: str = "") -> Path:
    skill_dir.mkdir(parents=True, exist_ok=True)
    lines = ["---", f"name: {name}", f"description: {description}"]
    if description_en:
        lines.append(f"description_en: {description_en}")
    lines.extend(["---", "", f"# {name}", ""])
    path = skill_dir / "SKILL.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


class _CountingLocalFS:
    def __init__(self) -> None:
        self.read_calls: list[str] = []

    async def read_file(self, path: str, head: int = 0, **_kwargs):
        self.read_calls.append(path)
        text = Path(path).read_text(encoding="utf-8")
        if head > 0:
            text = "\n".join(text.splitlines()[:head])
        return SimpleNamespace(code=0, message="ok", data=SimpleNamespace(content=text))


def _make_rail(skills_dir: Path, *, mode: OperationMode = OperationMode.LOCAL, enable_cache: bool = True, lang: str = "cn"):
    fs = _CountingLocalFS()
    rail = CachedSkillUseRail(skills_dir=str(skills_dir), enable_cache=enable_cache, include_tools=False)
    rail.sys_operation = SimpleNamespace(mode=mode, fs=lambda: fs)
    rail.system_prompt_builder = SimpleNamespace(language=lang)
    return rail, fs


@pytest.mark.asyncio
async def test_cached_skill_use_rail_reuses_metadata_across_instances_and_invalidates_on_change(tmp_path: Path):
    clear_skill_metadata_cache()
    skills = tmp_path / "skills"
    alpha_md = _write_skill_md(skills / "alpha", "alpha", "初始描述")
    _write_skill_md(skills / "beta", "beta", "Beta 描述")

    rail1, fs1 = _make_rail(skills)
    discovered = CachedSkillUseRail._discover_skill_dirs([skills])
    assert [p.name for p, _ in discovered] == ["alpha", "beta"]

    s1 = await rail1._load_skill(skills / "alpha", alpha_md.stat().st_mtime)
    assert s1.description == "初始描述"
    assert len(fs1.read_calls) == 1

    # Brand new rail instance (simulating a brand new session) hits process cache with 0 disk reads.
    rail2, fs2 = _make_rail(skills)
    s2 = await rail2._load_skill(skills / "alpha", alpha_md.stat().st_mtime)
    assert s2.description == "初始描述"
    assert s2 is not s1
    assert fs2.read_calls == []

    # Editing SKILL.md immediately invalidates cache via (mtime_ns, size) change.
    _write_skill_md(skills / "alpha", "alpha", "更新后的描述内容更长")
    s3 = await rail2._load_skill(skills / "alpha", alpha_md.stat().st_mtime)
    assert s3.description == "更新后的描述内容更长"
    assert len(fs2.read_calls) == 1

    # Adding a brand new skill directory is discovered immediately.
    _write_skill_md(skills / "gamma", "gamma", "新安装技能")
    discovered_after_add = CachedSkillUseRail._discover_skill_dirs([skills])
    assert [p.name for p, _ in discovered_after_add] == ["alpha", "beta", "gamma"]

    # Deleting a skill directory is reflected immediately.
    import shutil
    shutil.rmtree(skills / "beta")
    discovered_after_del = CachedSkillUseRail._discover_skill_dirs([skills])
    assert [p.name for p, _ in discovered_after_del] == ["alpha", "gamma"]


@pytest.mark.asyncio
async def test_cached_skill_use_rail_separates_languages_and_respects_ttl_and_sandbox(tmp_path: Path, monkeypatch):
    clear_skill_metadata_cache()
    skills = tmp_path / "skills"
    md = _write_skill_md(skills / "alpha", "alpha", "中文描述", description_en="English description")

    rail_cn, fs_cn = _make_rail(skills, lang="cn")
    skill_cn = await rail_cn._load_skill(skills / "alpha", md.stat().st_mtime)
    assert skill_cn.description == "中文描述"
    assert len(fs_cn.read_calls) == 1

    # Different language must not reuse the cn cache entry.
    rail_en, fs_en = _make_rail(skills, lang="en")
    skill_en = await rail_en._load_skill(skills / "alpha", md.stat().st_mtime)
    assert len(fs_en.read_calls) == 1
    assert skill_en.name == "alpha"

    # Non-local (sandbox) mode must never reuse host cache.
    rail_sandbox, fs_sandbox = _make_rail(skills, mode=OperationMode.SANDBOX, lang="cn")
    await rail_sandbox._load_skill(skills / "alpha", md.stat().st_mtime)
    assert len(fs_sandbox.read_calls) == 1

    # enable_cache=False must bypass cache.
    rail_nocache, fs_nocache = _make_rail(skills, enable_cache=False, lang="cn")
    await rail_nocache._load_skill(skills / "alpha", md.stat().st_mtime)
    assert len(fs_nocache.read_calls) == 1

    # Safety TTL expiry forces reload even when mtime_ns and size match.
    monkeypatch.setattr(cached_skill_use_rail, "_SKILL_METADATA_CACHE_TTL_SECONDS", 0.001)
    rail_ttl, fs_ttl = _make_rail(skills, lang="cn")
    # Advance stored_at backwards to simulate TTL expiry deterministically.
    with cached_skill_use_rail._SKILL_METADATA_CACHE_LOCK:
        for k, (ts, name, desc) in list(cached_skill_use_rail._SKILL_METADATA_CACHE.items()):
            cached_skill_use_rail._SKILL_METADATA_CACHE[k] = (ts - 10.0, name, desc)
    await rail_ttl._load_skill(skills / "alpha", md.stat().st_mtime)
    assert len(fs_ttl.read_calls) == 1


def test_managed_memory_tokenizer_warmup_is_idempotent_and_fail_open(monkeypatch):
    import sys
    import threading
    from jiuwenswarm.server.runtime import managed_memory_http

    called = threading.Event()
    call_count = 0

    class _FakeJieba:
        @staticmethod
        def initialize():
            nonlocal call_count
            call_count += 1
            called.set()

    monkeypatch.setattr(managed_memory_http, "_JIEBA_WARMUP_STARTED", False)
    monkeypatch.setitem(sys.modules, "jieba", _FakeJieba())

    managed_memory_http._schedule_tokenizer_warmup()
    managed_memory_http._schedule_tokenizer_warmup()
    assert called.wait(timeout=3.0)
    assert call_count == 1
