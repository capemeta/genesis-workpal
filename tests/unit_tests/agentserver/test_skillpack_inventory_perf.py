"""Regression tests for SkillPack inventory two-pass hashing and zero-pack fast paths."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.agents.harness.common.rails.symphony.skillpack_route import SkillPackRouter
from jiuwenswarm.server.runtime.skill import skillpack_inventory
from jiuwenswarm.server.runtime.skill.archive_store import (
    CHECKSUM_EXCLUDED_DIRNAMES,
    CHECKSUM_EXCLUDED_FILE_SUFFIXES,
    compute_content_checksum,
)
from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
from tests.unit_tests.agentserver.test_skillpack_backend import _write_pack, _write_skill


def _reference_checksum(content_root: Path) -> str:
    """Reference CHECKSUM_ALGO_VERSION=2 implementation using Path.rglob."""
    h = hashlib.sha256()
    if not content_root.is_dir():
        return h.hexdigest()
    root = content_root.resolve()
    files: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.resolve().relative_to(root)
        if any(part in CHECKSUM_EXCLUDED_DIRNAMES for part in rel.parts):
            continue
        if path.suffix.lower() in CHECKSUM_EXCLUDED_FILE_SUFFIXES:
            continue
        files.append(path)
    for path in sorted(files, key=lambda p: PurePosixPath(*p.resolve().relative_to(root).parts).as_posix()):
        rel = PurePosixPath(*path.resolve().relative_to(root).parts).as_posix()
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(path.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def test_compute_content_checksum_matches_v2_reference_and_prunes_excluded(tmp_path: Path):
    skill = tmp_path / "sample-skill"
    (skill / "nested" / "sub").mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: sample-skill\n---\nhello\n", encoding="utf-8")
    (skill / "nested" / "sub" / "helper.py").write_text("x = 1\n", encoding="utf-8")
    (skill / "nested" / "sub" / "helper.pyc").write_bytes(b"\x00\x01\x02")
    (skill / "__pycache__").mkdir()
    (skill / "__pycache__" / "mod.cpython-312.pyc").write_bytes(b"ignored")
    (skill / "__pycache__" / "keep.txt").write_text("ignored-dir", encoding="utf-8")
    (skill / ".archive" / "versions").mkdir(parents=True)
    (skill / ".archive" / "versions" / "index.json").write_text("{}", encoding="utf-8")

    assert compute_content_checksum(skill) == _reference_checksum(skill)
    assert compute_content_checksum(tmp_path / "missing") == hashlib.sha256().hexdigest()


def test_zero_skillpacks_skips_full_byte_hashing_for_ordinary_skills(tmp_path: Path, monkeypatch):
    skills = tmp_path / "skills"
    _write_skill(skills / "ordinary-a", "ordinary-a")
    _write_skill(skills / "ordinary-b", "ordinary-b")
    (skills / "ordinary-b" / "extra.bin").write_bytes(b"payload-123456")

    hashed_dirs: list[str] = []
    original = skillpack_inventory.compute_content_checksum

    def tracked_checksum(path: Path) -> str:
        hashed_dirs.append(path.name)
        return original(path)

    monkeypatch.setattr(skillpack_inventory, "compute_content_checksum", tracked_checksum)

    before = skillpack_inventory.skillpack_inventory_snapshot(skills, lambda _name: True)
    assert hashed_dirs == []
    assert before["inventory_revision"]
    assert {item["id"] for item in before["skills"]} == {"ordinary-a", "ordinary-b"}

    # Editing an ordinary skill still changes inventory_revision via metadata fingerprint.
    (skills / "ordinary-b" / "new-file.py").write_text("print('hi')\n", encoding="utf-8")
    after = skillpack_inventory.skillpack_inventory_snapshot(skills, lambda _name: True)
    assert hashed_dirs == []
    assert after["inventory_revision"] != before["inventory_revision"]


def test_skillpack_closure_hashes_pack_and_members_only_and_detects_same_mtime_tamper(
    tmp_path: Path, monkeypatch,
):
    skills = tmp_path / "skills"
    _write_skill(skills / "first-skill", "first-skill", description="ordinary")
    _write_skill(skills / "second-skill", "second-skill", description="ordinary")
    _write_skill(skills / "unrelated-huge", "unrelated-huge", description="unrelated")
    (skills / "unrelated-huge" / "big.txt").write_text("a" * 4096, encoding="utf-8")
    _write_pack(skills / "demo-pack")

    hashed_dirs: list[str] = []
    original = skillpack_inventory.compute_content_checksum

    def tracked_checksum(path: Path) -> str:
        hashed_dirs.append(path.name)
        return original(path)

    monkeypatch.setattr(skillpack_inventory, "compute_content_checksum", tracked_checksum)

    before = skillpack_inventory.skillpack_inventory_snapshot(skills, lambda _name: True)
    assert set(hashed_dirs) == {"demo-pack", "first-skill", "second-skill"}
    assert "unrelated-huge" not in hashed_dirs

    # Same-size, same-mtime tamper on a declared member MUST still change validation_revision.
    member_doc = skills / "first-skill" / "SKILL.md"
    stat_before = member_doc.stat()
    original_text = member_doc.read_text(encoding="utf-8")
    assert "ordinary" in original_text
    member_doc.write_text(original_text.replace("ordinary", "modified"), encoding="utf-8")
    os.utime(member_doc, ns=(stat_before.st_atime_ns, stat_before.st_mtime_ns))
    assert member_doc.stat().st_size == stat_before.st_size

    after = skillpack_inventory.skillpack_inventory_snapshot(skills, lambda _name: True)
    before_pack = next(item for item in before["skills"] if item["id"] == "demo-pack")
    after_pack = next(item for item in after["skills"] if item["id"] == "demo-pack")
    assert after_pack["validation_revision"] != before_pack["validation_revision"]


@pytest.mark.asyncio
async def test_choose_short_circuits_before_toolkit_when_no_eligible_skillpacks():
    snapshot = {
        "inventory_revision": "rev-1",
        "skills": [
            {"id": "ordinary-a", "skill_type": "skill", "enabled": True, "members": [], "blocked_members": []},
        ],
    }
    toolkit_factory = Mock(side_effect=AssertionError("toolkit must not be touched when no SkillPack is eligible"))
    router = SkillPackRouter(
        manager=lambda: SimpleNamespace(skillpack_inventory_snapshot=lambda **kwargs: snapshot),
        toolkit=toolkit_factory,
        model=lambda: None,
    )
    router.judge = AsyncMock(side_effect=AssertionError("judge must not be called"))

    assert await router.choose("你好", [], mode="confirm") is None
    toolkit_factory.assert_not_called()
    router.judge.assert_not_called()


def test_skill_manager_snapshot_reads_state_file_once_per_call(tmp_path: Path, monkeypatch):
    workspace = tmp_path / "workspace"
    skills = workspace / "skills"
    for idx in range(5):
        _write_skill(skills / f"skill-{idx}", f"skill-{idx}")
    manager = SkillManager(workspace_dir=str(workspace))
    manager.set_skill_enabled("skill-0", True)

    reads = 0
    original_read_text = Path.read_text

    def counting_read_text(path: Path, *args, **kwargs):
        nonlocal reads
        if path == manager._state_file:
            reads += 1
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting_read_text)
    snapshot = manager.skillpack_inventory_snapshot(lock_timeout=5)
    assert len(snapshot["skills"]) == 5
    assert reads == 1


@pytest.mark.asyncio
async def test_choose_skips_full_inventory_snapshot_when_no_skillpacks_exist(tmp_path: Path):
    workspace = tmp_path / "workspace"
    skills = workspace / "skills"
    _write_skill(skills / "ordinary-a", "ordinary-a")
    _write_skill(skills / "ordinary-b", "ordinary-b")
    manager = SkillManager(workspace_dir=str(workspace))

    snapshot_mock = Mock(side_effect=AssertionError("full inventory snapshot must not run when 0 SkillPacks exist"))
    manager.skillpack_inventory_snapshot = snapshot_mock  # type: ignore[method-assign]
    router = SkillPackRouter(
        manager=lambda: manager,
        toolkit=Mock(side_effect=AssertionError("toolkit must not be touched")),
        model=lambda: None,
    )

    assert await router.choose("你好", [], mode="confirm") is None
    snapshot_mock.assert_not_called()

    # Installing a SkillPack immediately invalidates the presence cache and triggers full snapshot.
    _write_pack(skills / "demo-pack")
    assert skillpack_inventory.has_any_skillpack(skills) is True
    assert manager.has_any_skillpack(lock_timeout=5) is True


def test_has_any_skillpack_detects_install_edit_and_removal_immediately(tmp_path: Path):
    skills = tmp_path / "skills"
    _write_skill(skills / "ordinary-a", "ordinary-a")
    skillpack_inventory.clear_skillpack_presence_cache()

    assert skillpack_inventory.has_any_skillpack(skills) is False
    # Second call hits stat-only signature cache cleanly.
    assert skillpack_inventory.has_any_skillpack(skills) is False

    # Adding a SkillPack is detected on the very next call without manual cache clear.
    _write_pack(skills / "demo-pack")
    assert skillpack_inventory.has_any_skillpack(skills) is True

    # Removing the SkillPack is detected immediately too.
    import shutil
    shutil.rmtree(skills / "demo-pack")
    assert skillpack_inventory.has_any_skillpack(skills) is False
