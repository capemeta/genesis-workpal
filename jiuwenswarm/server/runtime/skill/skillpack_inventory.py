# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Fresh typed local state for routing; retrieval scores are never health evidence."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from jiuwenswarm.server.runtime.skill.archive_store import (
    compute_content_checksum,
    iter_checksum_files,
)
from jiuwenswarm.server.runtime.skill.skillpack import (
    SkillPackValidationError,
    compute_skillpack_status,
    load_skillpack,
    read_skill_kind,
    read_skillpack_section,
)
from jiuwenswarm.server.runtime.skill.skill_type import (
    SKILL_TYPE_SKILL,
    SKILL_TYPE_SKILLPACK,
    SKILL_TYPE_SWARM,
)

_ROUTING_SECTIONS = {
    "when_to_use": "When to use",
    "do_not_use": "Do not use",
    "required_inputs": "Required inputs",
    "side_effects": "Side effects and confirmation",
    "final_output": "Final output",
}
_SWARM_KINDS = frozenset({"swarm-skill", "team-skill"})
_PRESENCE_CACHE_TTL_SECONDS = 60.0
_PRESENCE_CACHE_LOCK = threading.Lock()
_PRESENCE_CACHE: dict[str, tuple[float, tuple[tuple[str, int, int], ...], bool]] = {}


def clear_skillpack_presence_cache() -> None:
    """Clear the lightweight direct-child SkillPack presence cache."""
    with _PRESENCE_CACHE_LOCK:
        _PRESENCE_CACHE.clear()


def _direct_skill_md_signature(skills_dir: Path) -> tuple[tuple[str, int, int], ...]:
    """Build a stat-only signature of direct-child ``SKILL.md`` files."""
    entries: list[tuple[str, int, int]] = []
    try:
        with os.scandir(skills_dir) as it:
            for entry in it:
                name = entry.name
                if name.startswith((".", "_")):
                    continue
                try:
                    if not entry.is_dir(follow_symlinks=True):
                        continue
                    st = os.stat(os.path.join(entry.path, "SKILL.md"))
                except OSError:
                    continue
                entries.append((name, st.st_mtime_ns, st.st_size))
    except OSError:
        return ()
    entries.sort(key=lambda item: item[0])
    return tuple(entries)


def has_any_skillpack(skills_dir: Path) -> bool:
    """Return True if any direct child skill declares ``skillpack`` kind.

    Uses a direct-child ``SKILL.md`` ``(name, mtime_ns, size)`` signature cache
    with a bounded safety TTL so zero-pack turns avoid recursively statting
    thousands of files inside ordinary skills while still detecting newly
    installed, edited, or removed SkillPacks immediately.
    """
    if not skills_dir.is_dir():
        return False
    try:
        cache_key = str(skills_dir.resolve())
    except OSError:
        cache_key = str(skills_dir)
    signature = _direct_skill_md_signature(skills_dir)
    if not signature:
        with _PRESENCE_CACHE_LOCK:
            _PRESENCE_CACHE[cache_key] = (time.monotonic(), (), False)
        return False
    now = time.monotonic()
    with _PRESENCE_CACHE_LOCK:
        cached = _PRESENCE_CACHE.get(cache_key)
        if (
            cached is not None
            and cached[1] == signature
            and (now - cached[0]) < _PRESENCE_CACHE_TTL_SECONDS
        ):
            return cached[2]

    found = False
    for name, _mtime_ns, _size in signature:
        if _fast_routing_skill_type(skills_dir / name) == SKILL_TYPE_SKILLPACK:
            found = True
            break
    with _PRESENCE_CACHE_LOCK:
        _PRESENCE_CACHE[cache_key] = (now, signature, found)
    return found


def _fast_routing_skill_type(skill_dir: Path) -> str:
    """Classify skill type from SKILL.md frontmatter only (no deep asset rglob)."""
    kind = read_skill_kind(skill_dir)
    if kind == SKILL_TYPE_SKILLPACK:
        return SKILL_TYPE_SKILLPACK
    if kind in _SWARM_KINDS:
        return SKILL_TYPE_SWARM
    return SKILL_TYPE_SKILL


def _compute_metadata_fingerprint(content_root: Path) -> str:
    """Cheap stat-only fingerprint for ordinary skills outside any SkillPack closure.

    Reuses ``iter_checksum_files`` (``os.scandir``, no file opens, no content
    reads) so unrelated large skills such as ``workswarm-builtin`` cannot stall
    every user turn while still reflecting installs, removals, and file edits
    in ``inventory_revision``.
    """
    h = hashlib.sha256()
    for rel, entry in iter_checksum_files(content_root):
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        h.update(f"{rel}\0{st.st_size}\0{st.st_mtime_ns}\0".encode("utf-8"))
    return h.hexdigest()


def skillpack_inventory_snapshot(
    skills_dir: Path,
    enabled_for: Callable[[str], bool],
) -> dict[str, Any]:
    """Hash live content for SkillPack closures and lightweight fingerprints elsewhere."""
    candidates: list[tuple[Path, dict[str, Any]]] = []
    protected_closure: set[str] = set()

    # Pass 1: Read direct-child SKILL.md metadata only to discover SkillPacks
    # and the exact set of declared members that require live byte hashing.
    for child in sorted(skills_dir.iterdir() if skills_dir.is_dir() else []):
        if child.name.startswith((".", "_")) or not child.is_dir():
            continue
        if not (child / "SKILL.md").is_file():
            continue
        skill_type = _fast_routing_skill_type(child)
        record: dict[str, Any] = {
            "id": child.name,
            "name": child.name,
            "skill_type": skill_type,
            "enabled": enabled_for(child.name),
            "content_sha256": "",
            "members": [],
            "blocked_members": [],
            "routing": {},
        }
        if skill_type == SKILL_TYPE_SKILLPACK:
            protected_closure.add(child.name)
            try:
                definition = load_skillpack(child, expected_name=child.name)
                status = compute_skillpack_status(
                    definition, skills_dir=skills_dir, enabled_for=enabled_for,
                )
                protected_closure.update(definition.members)
                record.update(
                    description=definition.description,
                    enabled=status.enabled,
                    members=list(definition.members),
                    blocked_members=list(status.blocked_members),
                    routing={
                        key: read_skillpack_section(child, section)
                        for key, section in _ROUTING_SECTIONS.items()
                    },
                )
            except (SkillPackValidationError, OSError):
                record.update(enabled=False, blocked_members=[{"name": child.name, "reason": "invalid"}])
        candidates.append((child, record))

    # Pass 2: Full live content SHA-256 for every SkillPack and its declared
    # members (tamper-resistant even against same-size/same-mtime edits);
    # stat-only fingerprint for unrelated ordinary skills.
    records: list[dict[str, Any]] = []
    for child, record in candidates:
        if child.name in protected_closure:
            record["content_sha256"] = compute_content_checksum(child)
        else:
            record["content_sha256"] = _compute_metadata_fingerprint(child)
        records.append(record)

    # A confirmed Pack authorizes only its root and declared members. Keep the
    # global revision for inventory consumers, but do not let unrelated edits
    # revoke an in-flight Pack. Derive every closure before adding revisions so
    # the result cannot depend on directory iteration order.
    by_id = {record["id"]: record for record in records}
    validation_revisions = {
        record["id"]: hashlib.sha256(json.dumps(
            [by_id[name] for name in sorted({record["id"], *record["members"]}) if name in by_id],
            ensure_ascii=False, sort_keys=True,
        ).encode("utf-8")).hexdigest()
        for record in records if record["skill_type"] == SKILL_TYPE_SKILLPACK
    }
    for record in records:
        if record["id"] in validation_revisions:
            record["validation_revision"] = validation_revisions[record["id"]]
    revision = hashlib.sha256(
        json.dumps(records, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return {"inventory_revision": revision, "skills": records}
