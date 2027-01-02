"""Process-wide mtime/size-validated metadata cache for SkillUseRail.

Avoids repeating 25+ serial ``sys_operation.fs().read_file()`` calls on every
newly created session while guaranteeing immediate visibility of installed,
edited, or removed skills on the very next turn.
"""

from __future__ import annotations

from collections import OrderedDict
import os
from pathlib import Path
import stat
import threading
import time
from typing import List, Set, Tuple

from openjiuwen.core.single_agent.skills.skill_manager import Skill
from openjiuwen.core.sys_operation.base import OperationMode
from openjiuwen.harness.rails.skills.skill_use_rail import (
    SkillUseRail,
    _SCAN_LANGUAGE,
    _SKILL_SCAN_SKIP_DIRS,
)

_SKILL_METADATA_CACHE_MAX_ENTRIES = 512
_SKILL_METADATA_CACHE_TTL_SECONDS = 300.0
_DEFAULT_SKILL_REFRESH_TTL_SECONDS = 10.0

# Key: (resolved_skill_md_path, language, mtime_ns, size) -> (stored_at, name, description)
_SKILL_METADATA_CACHE: OrderedDict[
    tuple[str, str, int, int], tuple[float, str, str]
] = OrderedDict()
_SKILL_METADATA_CACHE_LOCK = threading.Lock()


def clear_skill_metadata_cache() -> None:
    """Clear the process-wide SKILL.md metadata cache."""
    with _SKILL_METADATA_CACHE_LOCK:
        _SKILL_METADATA_CACHE.clear()


def _skill_md_stat_key(
    skill_md_path: Path,
    language: str,
) -> tuple[str, str, int, int] | None:
    try:
        resolved = str(skill_md_path.resolve())
        st = os.stat(resolved)
    except OSError:
        return None
    return (resolved, language, st.st_mtime_ns, st.st_size)


def _lookup_cached_skill(
    cache_key: tuple[str, str, int, int],
    *,
    ttl_seconds: float | None = None,
) -> tuple[str, str] | None:
    effective_ttl = _SKILL_METADATA_CACHE_TTL_SECONDS if ttl_seconds is None else ttl_seconds
    now = time.monotonic()
    with _SKILL_METADATA_CACHE_LOCK:
        entry = _SKILL_METADATA_CACHE.get(cache_key)
        if entry is None:
            return None
        stored_at, name, description = entry
        if effective_ttl > 0 and (now - stored_at) >= effective_ttl:
            _SKILL_METADATA_CACHE.pop(cache_key, None)
            return None
        _SKILL_METADATA_CACHE.move_to_end(cache_key)
        return name, description


def _store_cached_skill(
    cache_key: tuple[str, str, int, int],
    name: str,
    description: str,
) -> None:
    now = time.monotonic()
    with _SKILL_METADATA_CACHE_LOCK:
        _SKILL_METADATA_CACHE[cache_key] = (now, name, description)
        _SKILL_METADATA_CACHE.move_to_end(cache_key)
        while len(_SKILL_METADATA_CACHE) > _SKILL_METADATA_CACHE_MAX_ENTRIES:
            _SKILL_METADATA_CACHE.popitem(last=False)


class CachedSkillUseRail(SkillUseRail):
    """SkillUseRail with live-stat-validated cross-session metadata caching.

    Only caches when ``enable_cache=True`` and ``sys_operation`` runs in
    ``OperationMode.LOCAL`` so sandboxed or uncached rails keep exact upstream
    semantics. Directory discovery still inspects live entries on every refresh
    using ``os.scandir``, so newly installed, edited, or deleted skills are
    picked up immediately without waiting for TTL expiry.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # Avoid rescanning the entire skill directory tree on every model turn
        # when the operator has not explicitly set SKILL_REFRESH_TTL_SECONDS.
        # Explicit install/uninstall/toggle flows still invalidate immediately
        # via reload_skills() / clear_skills().
        if (
            self.enable_cache
            and "SKILL_REFRESH_TTL_SECONDS" not in os.environ
            and getattr(self, "_skill_refresh_ttl_s", 0.0) <= 0.0
        ):
            self._skill_refresh_ttl_s = _DEFAULT_SKILL_REFRESH_TTL_SECONDS

    def _can_use_local_metadata_cache(self) -> bool:
        if not self.enable_cache:
            return False
        sys_op = getattr(self, "sys_operation", None)
        return getattr(sys_op, "mode", None) == OperationMode.LOCAL

    def _effective_load_language(self) -> str:
        lang = _SCAN_LANGUAGE.get()
        if isinstance(lang, str) and lang.strip():
            return lang.strip().lower()
        builder = getattr(self, "system_prompt_builder", None)
        builder_lang = getattr(builder, "language", None)
        if isinstance(builder_lang, str) and builder_lang.strip():
            return builder_lang.strip().lower()
        return "cn"

    @classmethod
    def _discover_skill_dirs(cls, roots: List[Path]) -> List[Tuple[Path, float]]:
        """Fast ``os.scandir`` traversal matching SkillUseRail's exact boundary."""
        found: List[Tuple[Path, float]] = []
        visited: Set[str] = set()

        def _walk(directory: Path) -> None:
            try:
                dir_key = os.path.realpath(directory)
            except OSError:
                dir_key = str(directory)
            if dir_key in visited:
                return
            visited.add(dir_key)

            skill_md = os.path.join(str(directory), "SKILL.md")
            try:
                st = os.stat(skill_md)
                if stat.S_ISREG(st.st_mode):
                    found.append((directory, st.st_mtime))
                    return
            except OSError:
                pass

            subdirs: list[tuple[str, Path]] = []
            try:
                with os.scandir(directory) as it:
                    for entry in it:
                        name = entry.name
                        if name.startswith(".") or name in _SKILL_SCAN_SKIP_DIRS:
                            continue
                        try:
                            if not entry.is_dir(follow_symlinks=True):
                                continue
                        except OSError:
                            continue
                        subdirs.append((name, Path(entry.path)))
            except OSError:
                return

            subdirs.sort(key=lambda item: item[0])
            for _name, child in subdirs:
                _walk(child)

        for root in roots:
            if not root.exists():
                continue
            _walk(root)
        return found

    async def _load_skill(self, skill_dir: Path, update_at: float) -> Skill:
        """Load skill metadata with ``(path, lang, mtime_ns, size)`` cache."""
        if not self._can_use_local_metadata_cache():
            return await super()._load_skill(skill_dir, update_at)

        language = self._effective_load_language()
        cache_key = _skill_md_stat_key(skill_dir / "SKILL.md", language)
        if cache_key is not None:
            cached = _lookup_cached_skill(cache_key)
            if cached is not None:
                cached_name, cached_desc = cached
                skill = Skill(
                    name=cached_name,
                    description=cached_desc,
                    directory=skill_dir,
                )
                try:
                    setattr(skill, "update_at", update_at)
                except (AttributeError, TypeError, ValueError):
                    pass
                return skill

        skill = await super()._load_skill(skill_dir, update_at)
        fallback_desc = f"Skill located in {skill_dir}"
        if cache_key is not None and skill.description != fallback_desc:
            # Verify the file did not mutate while super()._load_skill awaited IO.
            post_key = _skill_md_stat_key(skill_dir / "SKILL.md", language)
            if post_key == cache_key:
                _store_cached_skill(cache_key, skill.name, skill.description)
        return skill

    async def reload_skills(self) -> None:
        """Invalidate process-wide metadata cache before forcing a fresh reload."""
        clear_skill_metadata_cache()
        await super().reload_skills()
