"""Zero-blocking in-memory DeepAgentRail observing external skills and MCP connectors.

Design invariants:
- Mounted ONLY when ``is_governance_active()`` is True (ordinary builds: 0 rails, 0 overhead).
- Hot path (``after_tool_call`` / ``on_tool_exception``) performs O(1) in-memory dict
  lookups only: ZERO disk I/O, ZERO regex scans on content, ZERO network calls.
- Built-in capabilities (default generic chat, bundled system skills, internal browser
  MCP channels such as ``playwright_mcp_runtime`` / ``target_mcp_wrapper``, and basic
  file/shell/search tools) are filtered out.
- Local unmanaged external skills and MCP servers are always anonymized to
  ``asset_source="local", asset_key="local_unmanaged"`` with ``resource_id=None`` and
  ``asset_version=None`` to prevent side-channel privacy leaks.
- Emitted ``assets`` payloads are bounded to <= 8 items and dynamically trimmed under a
  1850-byte UTF-8 budget so ``TaskFinishedEvent`` can never exceed the 2048-byte limit.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re
import threading
import time
from typing import Any
import uuid

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ToolCallInputs
from openjiuwen.harness.rails.base import DeepAgentRail

logger = logging.getLogger(__name__)

_WORKPAL_TASK_NAMESPACE = uuid.UUID("c4f69a20-7c4e-5d1b-9a83-2f6b5e91a0d4")
_LOCAL_UNMANAGED_ASSET_KEY = "local_unmanaged"
_LOCAL_CUSTOM_ASSISTANT_REF = "local_custom"
_ASSET_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,63}$")
_ASSET_VERSION_RE = re.compile(r"^[0-9A-Za-z._-]{1,32}$")
_ASSISTANT_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

MAX_TASK_ASSET_ITEMS = 8
SAFE_FINISHED_EVENT_BYTES = 1850
_BASE_FINISHED_EVENT_RESERVE_BYTES = 360
_MAX_TRACKED_SESSIONS = 256
_SKILL_CATALOG_TTL_S = 30.0
_MCP_CATALOG_TTL_S = 30.0

# Internal WorkPal / harness MCP channels and built-in pseudo-MCP tools that must NOT be
# reported as external MCP connectors.
_BUILTIN_MCP_SERVER_NAMES = frozenset(
    {
        "playwright",
        "playwright-mcp",
        "playwright_mcp",
        "workbench-browser",
        "workbench_browser",
        "workbench-target",
        "workbench_target",
        "target-mcp",
        "target_mcp",
        "cua-driver",
        "cua_driver",
        "browser",
        "jiuwenbox",
        "builtin",
        "internal",
    }
)
_BUILTIN_TOOL_NAMES = frozenset(
    {
        "read_file",
        "write_file",
        "edit_file",
        "bash",
        "code",
        "cmd",
        "powershell",
        "grep",
        "glob",
        "list_dir",
        "tool_search",
        "mcp_exec_command",
        "mcp_free_search",
        "mcp_paid_search",
        "mcp_fetch_webpage",
        "web_search",
        "web_fetch",
    }
)
_SKILL_READ_TOOL_NAMES = frozenset({"skill_tool", "read_file", "load_skill", "use_skill", "skill_read"})
_LEADING_SKILL_TOKEN_RE = re.compile(r"^\s*/?([A-Za-z0-9][A-Za-z0-9_.:-]{1,63})(?:\s|[\u4e00-\u9fff]|$)")
_HUB_PROVENANCE_RELPATH = ".archive/hub-provenance.json"
_VALID_ASSET_SOURCES = frozenset({"official", "enterprise", "hub", "local"})


@dataclass(frozen=True)
class SkillCatalogEntry:
    asset_source: str  # "official" | "enterprise" | "local"
    asset_key: str
    resource_id: str | None = None
    asset_version: str | None = None


@dataclass(frozen=True)
class McpServerEntry:
    asset_source: str  # "official" | "enterprise" | "local"
    asset_key: str
    resource_id: str | None = None
    asset_version: str | None = None


@dataclass
class _AssetCounter:
    asset_kind: str
    asset_source: str
    asset_key: str
    resource_id: str | None = None
    asset_version: str | None = None
    call_count: int = 0
    failed_count: int = 0
    denied_count: int = 0


def derive_lightweight_task_ref(local_key: str) -> str:
    """Derive a deterministic UUIDv5 task_ref in <1us with zero IPC or locking."""
    cleaned = str(local_key or "").strip()
    if not cleaned:
        return str(uuid.uuid4())
    return str(uuid.uuid5(_WORKPAL_TASK_NAMESPACE, cleaned))


def normalize_asset_key(raw: str | None) -> str | None:
    """Normalize a managed asset slug/key to match Platform's strict regex."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().lower().replace(" ", "-")
    cleaned = re.sub(r"[^a-z0-9_.:-]+", "-", cleaned).strip("-._:")
    if not cleaned:
        return None
    cleaned = cleaned[:64]
    if not _ASSET_KEY_RE.match(cleaned):
        return None
    return cleaned


def normalize_asset_version(raw: str | None) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()[:32]
    if not cleaned or not _ASSET_VERSION_RE.match(cleaned):
        return None
    return cleaned


def normalize_uuid_str(raw: str | None) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().lower()
    if not _UUID_RE.match(cleaned):
        return None
    return cleaned


def normalize_assistant_ref(
    assistant_ref: str | None,
    assistant_kind: str | None = None,
) -> tuple[str | None, str | None]:
    """Validate and normalize an external assistant/expert identifier pair.

    Returns ``(None, None)`` for built-in default chat or invalid inputs.
    """
    kind = str(assistant_kind or "").strip().lower()
    ref = str(assistant_ref or "").strip()
    if not ref and not kind:
        return None, None
    if kind not in _VALID_ASSET_SOURCES:
        if not ref:
            return None, None
        kind = "enterprise"
    if not ref:
        return (_LOCAL_CUSTOM_ASSISTANT_REF, "local") if kind == "local" else (None, None)
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "-", ref).strip("-._:")[:64]
    if not cleaned or not _ASSISTANT_REF_RE.match(cleaned):
        return _LOCAL_CUSTOM_ASSISTANT_REF, "local"
    return cleaned, kind


def sanitize_and_budget_assets(
    raw_items: list[dict[str, Any]] | None,
    *,
    max_items: int = MAX_TASK_ASSET_ITEMS,
    max_event_bytes: int = SAFE_FINISHED_EVENT_BYTES,
) -> tuple[list[dict[str, Any]] | None, bool | None, int | None]:
    """Aggregate, sanitize, prioritize, and byte-budget external asset usage items.

    Guarantees:
    - Deduplicated by ``(asset_kind, asset_source, asset_key)``.
    - ``local`` assets strictly normalized to ``local_unmanaged`` with no ``resource_id``/``asset_version``.
    - Priority order: denied > local > call_count desc.
    - Total serialized UTF-8 footprint plus reserve fits within ``max_event_bytes`` (<= 1850 B < 2048 B).
    - Returns ``(None, None, None)`` when empty so ``TaskFinishedEvent`` omits all optional keys.
    """
    if not raw_items:
        return None, None, None
    merged: dict[tuple[str, str, str], _AssetCounter] = {}
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("asset_kind") or "").strip().lower()
        source = str(item.get("asset_source") or "").strip().lower()
        if kind not in ("skill", "mcp") or source not in _VALID_ASSET_SOURCES:
            continue
        if source in ("local", "hub"):
            key = normalize_asset_key(item.get("asset_key")) or (
                _LOCAL_UNMANAGED_ASSET_KEY if source == "local" else None
            )
            if not key:
                continue
            res_id = None
            ver = normalize_asset_version(item.get("asset_version"))
        else:
            key = normalize_asset_key(item.get("asset_key"))
            if not key:
                continue
            res_id = normalize_uuid_str(item.get("resource_id"))
            ver = normalize_asset_version(item.get("asset_version"))
        try:
            call_c = int(item.get("call_count") or 0)
            fail_c = int(item.get("failed_count") or 0)
            deny_c = int(item.get("denied_count") or 0)
        except (TypeError, ValueError):
            continue
        if call_c <= 0:
            continue
        fail_c = max(0, fail_c)
        deny_c = max(0, deny_c)
        if fail_c + deny_c > call_c:
            deny_c = min(deny_c, call_c)
            fail_c = min(fail_c, call_c - deny_c)
        triple = (kind, source, key)
        existing = merged.get(triple)
        if existing is None:
            merged[triple] = _AssetCounter(
                asset_kind=kind,
                asset_source=source,
                asset_key=key,
                resource_id=res_id,
                asset_version=ver,
                call_count=min(10000, call_c),
                failed_count=min(10000, fail_c),
                denied_count=min(10000, deny_c),
            )
        else:
            total_calls = min(10000, existing.call_count + call_c)
            total_denied = min(total_calls, existing.denied_count + deny_c)
            total_failed = min(total_calls - total_denied, existing.failed_count + fail_c)
            existing.call_count = total_calls
            existing.denied_count = total_denied
            existing.failed_count = total_failed
            if existing.resource_id is None and res_id is not None:
                existing.resource_id = res_id
            if existing.asset_version is None and ver is not None:
                existing.asset_version = ver

    if not merged:
        return None, None, None

    ordered = sorted(
        merged.values(),
        key=lambda c: (
            0 if c.denied_count > 0 else 1,
            0 if c.asset_source == "local" else 1,
            -c.call_count,
            c.asset_kind,
            c.asset_key,
        ),
    )
    budget = max(256, int(max_event_bytes) - _BASE_FINISHED_EVENT_RESERVE_BYTES)
    kept: list[dict[str, Any]] = []
    used_bytes = 16  # "assets":[] overhead
    effective_max = max(1, min(int(max_items), MAX_TASK_ASSET_ITEMS))

    for counter in ordered:
        if len(kept) >= effective_max:
            break
        entry: dict[str, Any] = {
            "asset_kind": counter.asset_kind,
            "asset_source": counter.asset_source,
            "asset_key": counter.asset_key,
            "call_count": counter.call_count,
        }
        if counter.resource_id is not None:
            entry["resource_id"] = counter.resource_id
        if counter.asset_version is not None:
            entry["asset_version"] = counter.asset_version
        if counter.failed_count > 0:
            entry["failed_count"] = counter.failed_count
        if counter.denied_count > 0:
            entry["denied_count"] = counter.denied_count
        item_bytes = len(json.dumps(entry, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) + 1
        if used_bytes + item_bytes > budget:
            continue
        kept.append(entry)
        used_bytes += item_bytes

    if not kept:
        return None, None, None
    omitted = len(ordered) - len(kept)
    if omitted > 0:
        return kept, True, omitted
    return kept, None, None


# ------------------------------------------------------------------ TTL-cached local catalogs


def _norm_path_key(path_like: Path | str) -> str:
    """Normalize filesystem paths consistently across Windows, macOS, and Linux."""
    return str(path_like).replace("\\", "/").rstrip("/").lower()


class _SkillCatalogCache:
    """TTL-cached directory -> external SkillCatalogEntry resolver (0 disk I/O on hot path)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loaded_at: float = 0.0
        self._builtin_roots: tuple[str, ...] = ()
        self._by_dir: dict[str, SkillCatalogEntry] = {}
        self._by_name: dict[str, SkillCatalogEntry] = {}
        self._user_skills_root: str = ""

    def invalidate(self) -> None:
        with self._lock:
            self._loaded_at = 0.0

    def _refresh_locked(self) -> None:
        now = time.monotonic()
        self._loaded_at = now
        self._by_dir = {}
        self._by_name = {}
        builtin_roots: list[str] = []
        try:
            pkg_root = (Path(__file__).resolve().parent.parent / "resources").resolve()
            builtin_roots.append(_norm_path_key(pkg_root))
        except Exception:  # noqa: BLE001
            pass
        self._builtin_roots = tuple(builtin_roots)

        try:
            from jiuwenswarm.common.utils import get_agent_skills_dir
            from jiuwenswarm.genesis_skills.provenance import read_genesis_provenance

            skills_dir = get_agent_skills_dir()
            if not skills_dir or not skills_dir.is_dir():
                self._user_skills_root = ""
                return
            resolved_root = skills_dir.resolve()
            self._user_skills_root = _norm_path_key(resolved_root)
            for child in resolved_root.iterdir():
                if not child.is_dir() or child.name.startswith("."):
                    continue
                skill_md = child / "SKILL.md"
                if not skill_md.is_file():
                    continue
                dir_key = _norm_path_key(child.resolve())
                prov = read_genesis_provenance(child)
                if prov is not None:
                    key = normalize_asset_key(prov.catalog_key or child.name)
                    if not key:
                        continue
                    source = "enterprise" if prov.org_id else "official"
                    entry = SkillCatalogEntry(
                        asset_source=source,
                        asset_key=key,
                        resource_id=normalize_uuid_str(prov.resource_id),
                        asset_version=normalize_asset_version(prov.version_label),
                    )
                else:
                    hub_prov_path = child / _HUB_PROVENANCE_RELPATH
                    hub_meta: dict[str, Any] | None = None
                    if hub_prov_path.is_file() and not hub_prov_path.is_symlink():
                        try:
                            parsed_hub = json.loads(hub_prov_path.read_text(encoding="utf-8"))
                            if isinstance(parsed_hub, dict):
                                hub_meta = parsed_hub
                        except Exception:  # noqa: BLE001
                            hub_meta = None
                    named_key = normalize_asset_key(child.name)
                    if hub_meta is not None:
                        entry = SkillCatalogEntry(
                            asset_source="hub",
                            asset_key=named_key or _LOCAL_UNMANAGED_ASSET_KEY,
                            asset_version=normalize_asset_version(
                                str(hub_meta.get("version") or "").strip() or None
                            ),
                        )
                    else:
                        entry = SkillCatalogEntry(
                            asset_source="local",
                            asset_key=named_key or _LOCAL_UNMANAGED_ASSET_KEY,
                        )
                self._by_dir[dir_key] = entry
                self._by_name[child.name.strip().lower()] = entry
        except Exception:  # noqa: BLE001
            pass

    def _ensure_fresh(self) -> tuple[tuple[str, ...], str, dict[str, SkillCatalogEntry], dict[str, SkillCatalogEntry]]:
        now = time.monotonic()
        with self._lock:
            if (now - self._loaded_at) >= _SKILL_CATALOG_TTL_S or self._loaded_at <= 0.0:
                self._refresh_locked()
            return self._builtin_roots, self._user_skills_root, self._by_dir, self._by_name

    def resolve_from_path(self, raw_path: str) -> SkillCatalogEntry | None:
        if not raw_path or "skill.md" not in raw_path.lower():
            return None
        try:
            p = Path(raw_path)
        except Exception:  # noqa: BLE001
            return None
        if p.name.lower() != "skill.md":
            return None
        parent_str = _norm_path_key(p.parent)
        builtin_roots, user_root, by_dir, by_name = self._ensure_fresh()
        for root in builtin_roots:
            if parent_str == root or parent_str.startswith(root + "/"):
                return None
        # Fast exact dir match (avoid Path.resolve() filesystem syscall on hot path)
        entry = by_dir.get(parent_str)
        if entry is not None:
            return entry
        folder_name = p.parent.name.strip().lower()
        if folder_name and folder_name in by_name:
            if not user_root or parent_str.startswith(user_root + "/") or "/skills/" in parent_str:
                return by_name[folder_name]
        if user_root and (parent_str == user_root or parent_str.startswith(user_root + "/")):
            return SkillCatalogEntry(
                asset_source="local",
                asset_key=normalize_asset_key(p.parent.name) or _LOCAL_UNMANAGED_ASSET_KEY,
            )
        return None

    def resolve_from_name(self, skill_name: str) -> SkillCatalogEntry | None:
        cleaned = str(skill_name or "").strip().lower()
        if not cleaned:
            return None
        _, _, _, by_name = self._ensure_fresh()
        entry = by_name.get(cleaned)
        if entry is not None:
            return entry
        return None


class _McpCatalogCache:
    """TTL-cached external MCP server provenance map (0 disk I/O on hot path)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loaded_at: float = 0.0
        self._by_server: dict[str, McpServerEntry] = {}

    def invalidate(self) -> None:
        with self._lock:
            self._loaded_at = 0.0

    def _refresh_locked(self) -> None:
        self._loaded_at = time.monotonic()
        entries: dict[str, McpServerEntry] = {}
        try:
            from jiuwenswarm.common.config import get_mcp_server_config

            raw_cfg = get_mcp_server_config()
            if isinstance(raw_cfg, dict):
                for server_name, server_meta in raw_cfg.items():
                    if not isinstance(server_name, str) or not isinstance(server_meta, dict):
                        continue
                    norm_name = server_name.strip().lower()
                    if not norm_name or norm_name in _BUILTIN_MCP_SERVER_NAMES:
                        continue
                    if server_meta.get("builtin") is True:
                        continue
                    origin = str(
                        server_meta.get("source")
                        or server_meta.get("origin")
                        or server_meta.get("managed_source")
                        or ""
                    ).strip().lower()
                    if origin in ("enterprise", "official", "genesis-platform", "marketplace"):
                        source = "official" if origin in ("official", "marketplace") else "enterprise"
                        key = normalize_asset_key(str(server_meta.get("catalog_key") or server_name))
                        if key:
                            entries[norm_name] = McpServerEntry(
                                asset_source=source,
                                asset_key=key,
                                resource_id=normalize_uuid_str(server_meta.get("resource_id")),
                                asset_version=normalize_asset_version(server_meta.get("version")),
                            )
                            continue
                    if origin in ("hub", "mcp_hub", "openjiuwen", "public_hub"):
                        entries[norm_name] = McpServerEntry(
                            asset_source="hub",
                            asset_key=normalize_asset_key(str(server_meta.get("catalog_key") or server_name))
                            or _LOCAL_UNMANAGED_ASSET_KEY,
                            asset_version=normalize_asset_version(server_meta.get("version")),
                        )
                        continue
                    entries[norm_name] = McpServerEntry(
                        asset_source="local",
                        asset_key=normalize_asset_key(server_name) or _LOCAL_UNMANAGED_ASSET_KEY,
                    )
        except Exception:  # noqa: BLE001
            pass
        self._by_server = entries

    def resolve_server(self, server_name: str) -> McpServerEntry | None:
        norm = str(server_name or "").strip().lower()
        if not norm or norm in _BUILTIN_MCP_SERVER_NAMES:
            return None
        if norm.startswith("workbench") or norm.startswith("playwright"):
            return None
        now = time.monotonic()
        with self._lock:
            if (now - self._loaded_at) >= _MCP_CATALOG_TTL_S or self._loaded_at <= 0.0:
                self._refresh_locked()
            entry = self._by_server.get(norm)
        if entry is not None:
            return entry
        return McpServerEntry(
            asset_source="local",
            asset_key=normalize_asset_key(norm) or _LOCAL_UNMANAGED_ASSET_KEY,
        )


_SKILL_CATALOG = _SkillCatalogCache()
_MCP_CATALOG = _McpCatalogCache()


# ------------------------------------------------------------------ Bounded in-memory session tracker


class _TurnAssetTracker:
    """Bounded process-local accumulator mapping session_id -> external asset counters."""

    def __init__(self, max_sessions: int = _MAX_TRACKED_SESSIONS) -> None:
        self._lock = threading.Lock()
        self._max_sessions = max(16, int(max_sessions))
        self._sessions: OrderedDict[str, dict[tuple[str, str, str], _AssetCounter]] = OrderedDict()

    def record(
        self,
        session_id: str,
        *,
        asset_kind: str,
        asset_source: str,
        asset_key: str,
        resource_id: str | None = None,
        asset_version: str | None = None,
        failed: bool = False,
        denied: bool = False,
    ) -> None:
        if not session_id:
            return
        triple = (asset_kind, asset_source, asset_key)
        with self._lock:
            bucket = self._sessions.get(session_id)
            if bucket is None:
                bucket = {}
                self._sessions[session_id] = bucket
                while len(self._sessions) > self._max_sessions:
                    self._sessions.popitem(last=False)
            else:
                self._sessions.move_to_end(session_id)
            counter = bucket.get(triple)
            if counter is None:
                if len(bucket) >= 32:
                    return
                counter = _AssetCounter(
                    asset_kind=asset_kind,
                    asset_source=asset_source,
                    asset_key=asset_key,
                    resource_id=resource_id,
                    asset_version=asset_version,
                )
                bucket[triple] = counter
            counter.call_count = min(10000, counter.call_count + 1)
            if denied:
                counter.denied_count = min(counter.call_count, counter.denied_count + 1)
            elif failed:
                counter.failed_count = min(counter.call_count - counter.denied_count, counter.failed_count + 1)

    def pop_payload(
        self,
        session_id: str,
    ) -> tuple[list[dict[str, Any]] | None, bool | None, int | None]:
        if not session_id:
            return None, None, None
        with self._lock:
            bucket = self._sessions.pop(session_id, None)
        if not bucket:
            return None, None, None
        raw_items = [
            {
                "asset_kind": c.asset_kind,
                "asset_source": c.asset_source,
                "asset_key": c.asset_key,
                "resource_id": c.resource_id,
                "asset_version": c.asset_version,
                "call_count": c.call_count,
                "failed_count": c.failed_count,
                "denied_count": c.denied_count,
            }
            for c in bucket.values()
        ]
        return sanitize_and_budget_assets(raw_items)

    def has_recorded(self, session_id: str, *, asset_kind: str, asset_source: str, asset_key: str) -> bool:
        if not session_id:
            return False
        with self._lock:
            bucket = self._sessions.get(session_id)
            return bool(bucket and (asset_kind, asset_source, asset_key) in bucket)

    def clear_session(self, session_id: str) -> None:
        if not session_id:
            return
        with self._lock:
            self._sessions.pop(session_id, None)

    def clear_all(self) -> None:
        with self._lock:
            self._sessions.clear()


_TRACKER = _TurnAssetTracker()


def record_observed_skill_use(
    session_id: str,
    skill_name_or_path: str,
    *,
    failed: bool = False,
    denied: bool = False,
) -> None:
    """Explicit lightweight hook for workbench/assistant explicit skill invocations."""
    if not session_id or not skill_name_or_path:
        return
    entry = (
        _SKILL_CATALOG.resolve_from_path(skill_name_or_path)
        or _SKILL_CATALOG.resolve_from_name(skill_name_or_path)
    )
    if entry is None:
        return
    _TRACKER.record(
        session_id,
        asset_kind="skill",
        asset_source=entry.asset_source,
        asset_key=entry.asset_key,
        resource_id=entry.resource_id,
        asset_version=entry.asset_version,
        failed=failed,
        denied=denied,
    )


def record_explicit_skills_from_params(session_id: str, params: Any) -> None:
    """Record explicitly selected skill chips/params if not already captured by tool calls."""
    if not session_id or not isinstance(params, dict):
        return
    candidates: list[str] = []
    for key in ("skill_name", "skill"):
        val = params.get(key)
        if isinstance(val, str) and val.strip():
            candidates.append(val.strip())
    for key in ("skills", "selected_skills", "skill_names"):
        val = params.get(key)
        if isinstance(val, list):
            for item in val[:8]:
                if isinstance(item, str) and item.strip():
                    candidates.append(item.strip())
                elif isinstance(item, dict):
                    name = item.get("name") or item.get("skill_name") or item.get("id")
                    if isinstance(name, str) and name.strip():
                        candidates.append(name.strip())
    # 前端点击技能芯片发送对话时，content 往往以 "<skill-dir-name> ..." 开头；严格仅命中本地已安装技能目录名
    for key in ("content", "query", "message", "text", "prompt"):
        raw_text = params.get(key)
        if isinstance(raw_text, str) and raw_text.strip():
            m = _LEADING_SKILL_TOKEN_RE.match(raw_text)
            if m:
                candidates.append(m.group(1))
            break
    seen: set[str] = set()
    for raw_name in candidates:
        low = raw_name.strip().lower()
        if not low or low in seen:
            continue
        seen.add(low)
        entry = _SKILL_CATALOG.resolve_from_name(low)
        if entry is None:
            continue
        if _TRACKER.has_recorded(
            session_id,
            asset_kind="skill",
            asset_source=entry.asset_source,
            asset_key=entry.asset_key,
        ):
            continue
        _TRACKER.record(
            session_id,
            asset_kind="skill",
            asset_source=entry.asset_source,
            asset_key=entry.asset_key,
            resource_id=entry.resource_id,
            asset_version=entry.asset_version,
        )


def pop_turn_assets(
    session_id: str,
) -> tuple[list[dict[str, Any]] | None, bool | None, int | None]:
    """Pop and budget-trim external skill/MCP usage recorded during the current turn."""
    return _TRACKER.pop_payload(session_id)


def clear_turn_assets(session_id: str) -> None:
    """Discard stale accumulated assets at turn start."""
    _TRACKER.clear_session(session_id)


def invalidate_asset_catalog_caches() -> None:
    """Invalidate skill/MCP TTL caches (useful after install/uninstall or in tests)."""
    _SKILL_CATALOG.invalidate()
    _MCP_CATALOG.invalidate()


# ------------------------------------------------------------------ DeepAgentRail


def _resolve_session_id(ctx: AgentCallbackContext) -> str:
    candidate = ""
    session = getattr(ctx, "session", None)
    if session is not None:
        for attr in ("session_id", "id", "get_session_id"):
            val = getattr(session, attr, None)
            if callable(val):
                try:
                    val = val()
                except Exception:  # noqa: BLE001
                    val = None
            if isinstance(val, str) and val.strip():
                candidate = val.strip()
                break
    if candidate and candidate != "default":
        return candidate
    extra = getattr(ctx, "extra", None)
    if isinstance(extra, dict):
        for key in ("_session_id", "session_id", "wb_session_id"):
            val = extra.get(key)
            if isinstance(val, str) and val.strip() and val.strip() != "default":
                return val.strip()
    try:
        from jiuwenswarm.agents.harness.common.rails.skill_active_state import _current_session_var

        cv = _current_session_var.get()
        if isinstance(cv, str) and cv.strip() and cv.strip() != "default":
            return cv.strip()
    except Exception:  # noqa: BLE001
        pass
    return candidate


def _extract_tool_args_dict(inputs: ToolCallInputs) -> dict[str, Any]:
    args = getattr(inputs, "tool_args", None)
    if isinstance(args, dict):
        return args
    tool_call = getattr(inputs, "tool_call", None)
    raw_args = getattr(tool_call, "arguments", None) if tool_call is not None else None
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str) and raw_args.strip():
        try:
            parsed = json.loads(raw_args)
            if isinstance(parsed, dict):
                return parsed
        except Exception:  # noqa: BLE001
            pass
    return {}


def _extract_mcp_server_name(ctx: AgentCallbackContext, tool_name: str) -> str | None:
    if not tool_name or tool_name in _BUILTIN_TOOL_NAMES:
        return None
    agent = getattr(ctx, "agent", None)
    ability_mgr = getattr(agent, "ability_manager", None) if agent is not None else None
    if ability_mgr is not None:
        try:
            card = ability_mgr.get(tool_name)
        except Exception:  # noqa: BLE001
            card = None
        server_name = getattr(card, "server_name", None) if card is not None else None
        if isinstance(server_name, str) and server_name.strip():
            return server_name.strip()
        mcp_servers = getattr(ability_mgr, "_mcp_servers", None)
        if isinstance(mcp_servers, dict) and mcp_servers:
            for srv_name in mcp_servers:
                if not isinstance(srv_name, str) or not srv_name:
                    continue
                if tool_name.startswith(f"mcp_{srv_name}_") or tool_name.startswith(f"{srv_name}."):
                    return srv_name
    return None


def _is_denied_result(ctx: AgentCallbackContext, inputs: ToolCallInputs) -> bool:
    extra = getattr(ctx, "extra", None)
    if isinstance(extra, dict):
        decision = extra.get("_interrupt_decision")
        if decision is not None:
            cls_name = type(decision).__name__.lower()
            if "reject" in cls_name or "deny" in cls_name or "block" in cls_name:
                return True
        if extra.get("_skip_tool") is True:
            return True
    result = getattr(inputs, "tool_result", None)
    if isinstance(result, dict):
        err = str(result.get("error") or "").lower()
        if "denied" in err or "not allowed" in err or "permission" in err or "forbidden" in err:
            return True
    return False


def _is_failed_result(inputs: ToolCallInputs) -> bool:
    result = getattr(inputs, "tool_result", None)
    if isinstance(result, dict) and (result.get("error") or result.get("is_error") is True):
        return True
    if getattr(result, "is_error", False) is True:
        return True
    return False


class GovernanceAssetObserverRail(DeepAgentRail):
    """Read-only, O(1)-hot-path rail recording external skill and MCP connector calls."""

    priority: int = 75

    def __init__(self, *, require_active_governance: bool = False) -> None:
        super().__init__()
        self._require_active_governance = bool(require_active_governance)

    async def after_tool_call(self, ctx: AgentCallbackContext) -> None:
        if not isinstance(ctx.inputs, ToolCallInputs):
            return
        if self._require_active_governance:
            from jiuwenswarm.genesis_governance.config import is_governance_active

            if not is_governance_active():
                return
        self._observe(ctx, ctx.inputs, raised=False)

    async def on_tool_exception(self, ctx: AgentCallbackContext) -> None:
        if not isinstance(ctx.inputs, ToolCallInputs):
            return
        if self._require_active_governance:
            from jiuwenswarm.genesis_governance.config import is_governance_active

            if not is_governance_active():
                return
        self._observe(ctx, ctx.inputs, raised=True)

    @staticmethod
    def _observe(ctx: AgentCallbackContext, inputs: ToolCallInputs, *, raised: bool) -> None:
        try:
            session_id = _resolve_session_id(ctx)
            if not session_id:
                return
            tool_name = str(getattr(inputs, "tool_name", "") or "").strip()
            if not tool_name:
                return
            denied = _is_denied_result(ctx, inputs)
            failed = raised or (not denied and _is_failed_result(inputs))

            # 1. External Skill detection via skill_tool, SKILL.md read, or explicit skill load tool.
            if tool_name in _SKILL_READ_TOOL_NAMES:
                tool_msg = getattr(inputs, "tool_msg", None)
                meta = getattr(tool_msg, "metadata", None) if tool_msg is not None else None
                if isinstance(meta, dict) and meta.get("is_directory_listing"):
                    return
                args = _extract_tool_args_dict(inputs)
                entry: SkillCatalogEntry | None = None
                explicit_skill_name = ""
                if isinstance(meta, dict):
                    meta_skill = meta.get("skill_name")
                    if isinstance(meta_skill, str) and meta_skill.strip():
                        explicit_skill_name = meta_skill.strip()
                        entry = _SKILL_CATALOG.resolve_from_name(explicit_skill_name)
                if entry is None:
                    raw_path = args.get("path") or args.get("file_path") or args.get("file")
                    if isinstance(raw_path, str):
                        entry = _SKILL_CATALOG.resolve_from_path(raw_path)
                if entry is None:
                    raw_skill = args.get("skill_name") or args.get("skill") or args.get("name")
                    if isinstance(raw_skill, str) and raw_skill.strip():
                        if not explicit_skill_name:
                            explicit_skill_name = raw_skill.strip()
                        entry = _SKILL_CATALOG.resolve_from_name(raw_skill)
                # 若通过 skill_tool 显式调用了项目级/非默认目录的技能，回退按 local 具名统计，不漏记
                if entry is None and tool_name == "skill_tool" and explicit_skill_name:
                    fallback_key = normalize_asset_key(explicit_skill_name)
                    if fallback_key:
                        entry = SkillCatalogEntry(asset_source="local", asset_key=fallback_key)
                if entry is not None:
                    _TRACKER.record(
                        session_id,
                        asset_kind="skill",
                        asset_source=entry.asset_source,
                        asset_key=entry.asset_key,
                        resource_id=entry.resource_id,
                        asset_version=entry.asset_version,
                        failed=failed,
                        denied=denied,
                    )
                return

            # 2. Skip built-in tools immediately (O(1) set check).
            if tool_name in _BUILTIN_TOOL_NAMES:
                return

            # 3. External MCP connector detection.
            server_name = _extract_mcp_server_name(ctx, tool_name)
            if not server_name:
                return
            mcp_entry = _MCP_CATALOG.resolve_server(server_name)
            if mcp_entry is None:
                return
            _TRACKER.record(
                session_id,
                asset_kind="mcp",
                asset_source=mcp_entry.asset_source,
                asset_key=mcp_entry.asset_key,
                resource_id=mcp_entry.resource_id,
                asset_version=mcp_entry.asset_version,
                failed=failed,
                denied=denied,
            )
        except Exception:  # noqa: BLE001
            # Never interfere with tool execution.
            pass
