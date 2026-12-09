"""External channel session discovery and project binding for Genesis WorkPal."""

from __future__ import annotations

import logging
from typing import Any

from agent_gateway.common.work_mode import (
    DEFAULT_PROJECT_ID_WORK,
    is_default_project_id,
)
from jiuwenswarm.genesis_channels.catalog import (
    EXTERNAL_CHANNEL_IDS,
    extract_channel_meta,
    is_external_channel_id,
    normalize_external_channel_id,
)
from jiuwenswarm.server.control.store.project_queries import (
    attribute_session_project,
    split_project_ids,
)
from jiuwenswarm.server.runtime.session import lifecycle as session_lifecycle
from jiuwenswarm.server.runtime.session import project_store
from jiuwenswarm.server.runtime.session import session_history
from jiuwenswarm.server.runtime.session.session_metadata import (
    collect_all_sessions_metadata,
    get_session_metadata,
    rebind_session_project,
)

logger = logging.getLogger(__name__)


class ChannelSessionError(Exception):
    """Domain error mapped to structured HTTP error responses."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _activity_timestamp(session: dict[str, Any]) -> float:
    for key in ("last_user_message_at", "last_message_at", "created_at"):
        value = session.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return float(value)
    return 0.0


def _recency_sort_key(session: dict[str, Any]) -> tuple[float, str]:
    return _activity_timestamp(session), str(session.get("session_id") or "")


def _project_external_session(
    raw_session: dict[str, Any],
    *,
    visible_projects: dict[str, Any],
    visible_project_ids: set[str],
    removed_project_ids: set[str],
) -> dict[str, Any]:
    from jiuwenswarm.server.runtime.session.session_info import to_session_info

    info = to_session_info(raw_session)
    info["channel_id"] = str(raw_session.get("channel_id") or "").strip()
    info["channel_meta"] = extract_channel_meta(raw_session)
    info["is_processing"] = str(raw_session.get("status") or "").strip().lower() == "processing"
    owner_project_id = attribute_session_project(
        raw_session, visible_project_ids, removed_project_ids,
    )
    if owner_project_id and not is_default_project_id(owner_project_id):
        project = visible_projects.get(owner_project_id)
        if project is not None:
            info["project_id"] = project.project_id
            info["project_dir"] = project.project_dir
            info["project_name"] = project.name
        else:
            info["project_id"] = DEFAULT_PROJECT_ID_WORK
            info["project_dir"] = ""
            info["project_name"] = ""
    else:
        info["project_id"] = DEFAULT_PROJECT_ID_WORK
        info["project_dir"] = ""
        info["project_name"] = ""
    return info


def list_channel_sessions(
    *,
    channel: str | None = None,
    project_id: str | None = None,
    include_pinned: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """List external IM channel sessions with per-channel counts and project linkage."""
    safe_limit = max(1, min(int(limit), 200))
    safe_offset = max(0, int(offset))
    filter_channel = normalize_external_channel_id(channel) if channel else ""
    filter_project = str(project_id or "").strip()

    all_projects = project_store.list_projects(include_hidden=True, cache_bust=True)
    visible_project_ids, removed_project_ids = split_project_ids(all_projects)
    visible_projects = {
        p.project_id: p for p in all_projects if not getattr(p, "hidden", False)
    }

    all_external: list[dict[str, Any]] = []
    channel_stats: dict[str, dict[str, Any]] = {}
    project_channel_counts: dict[str, int] = {}

    for session in collect_all_sessions_metadata():
        if session.get("cron_id"):
            continue
        platform = normalize_external_channel_id(session.get("channel_id"))
        if not platform:
            continue
        is_pinned = bool(session.get("pinned"))
        if is_pinned and not include_pinned:
            continue

        owner_project_id = attribute_session_project(
            session, visible_project_ids, removed_project_ids,
        )
        if owner_project_id and not is_default_project_id(owner_project_id):
            project_channel_counts[owner_project_id] = (
                project_channel_counts.get(owner_project_id, 0) + 1
            )

        ts = _activity_timestamp(session)
        stat = channel_stats.setdefault(
            platform,
            {"channel": platform, "count": 0, "latest_at": 0.0},
        )
        stat["count"] += 1
        if ts > stat["latest_at"]:
            stat["latest_at"] = ts

        if filter_channel and platform != filter_channel:
            continue
        if filter_project and owner_project_id != filter_project:
            continue
        all_external.append(session)

    all_external.sort(key=_recency_sort_key, reverse=True)
    total = len(all_external)
    page = all_external[safe_offset:safe_offset + safe_limit]

    projected = [
        _project_external_session(
            item,
            visible_projects=visible_projects,
            visible_project_ids=visible_project_ids,
            removed_project_ids=removed_project_ids,
        )
        for item in page
    ]
    channels = sorted(
        channel_stats.values(),
        key=lambda item: (-float(item["latest_at"]), str(item["channel"])),
    )

    return {
        "sessions": projected,
        "total": total,
        "limit": safe_limit,
        "offset": safe_offset,
        "channels": channels,
        "project_channel_counts": project_channel_counts,
    }


def _get_history_file_size(session_id: str) -> int:
    """Return current history file byte size for lightweight change detection."""
    try:
        path = session_history.get_read_history_path(session_id)
        if path.is_file():
            return int(path.stat().st_size)
    except OSError:
        return 0
    return 0


def get_channel_session_status(*, session_id: str) -> dict[str, Any]:
    """Return latest metadata projection and history byte size for one external channel session."""
    sid = str(session_id or "").strip()
    if not sid:
        raise ChannelSessionError(400, "BAD_REQUEST", "session_id is required")

    try:
        session_lifecycle.validate_id(sid)
    except session_lifecycle.LifecycleError as exc:
        raise ChannelSessionError(400, exc.code, str(exc)) from exc

    state = session_lifecycle.state("session", sid)
    if session_lifecycle.logically_deleted(state) or session_lifecycle.logically_archived(state):
        raise ChannelSessionError(404, "NOT_FOUND", "会话已归档或不存在")

    metadata = get_session_metadata(sid, cache_bust=True, enable_writeback=False)
    if not metadata:
        raise ChannelSessionError(404, "NOT_FOUND", "未找到目标会话")

    if not is_external_channel_id(metadata.get("channel_id")):
        raise ChannelSessionError(400, "UNSUPPORTED_CHANNEL", "仅外部渠道会话支持此状态查询接口")

    all_projects = project_store.list_projects(include_hidden=True, cache_bust=True)
    visible_project_ids, removed_project_ids = split_project_ids(all_projects)
    visible_projects = {
        p.project_id: p for p in all_projects if not getattr(p, "hidden", False)
    }
    projected = _project_external_session(
        metadata,
        visible_projects=visible_projects,
        visible_project_ids=visible_project_ids,
        removed_project_ids=removed_project_ids,
    )
    return {
        "session": projected,
        "history_size": _get_history_file_size(sid),
    }


def bind_channel_session_project(
    *,
    session_id: str,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Bind or unbind an external channel session to a local project workspace."""
    sid = str(session_id or "").strip()
    if not sid:
        raise ChannelSessionError(400, "BAD_REQUEST", "session_id is required")

    try:
        session_lifecycle.validate_id(sid)
    except session_lifecycle.LifecycleError as exc:
        raise ChannelSessionError(400, exc.code, str(exc)) from exc

    state = session_lifecycle.state("session", sid)
    if session_lifecycle.logically_deleted(state) or session_lifecycle.logically_archived(state):
        raise ChannelSessionError(404, "NOT_FOUND", "会话已归档或不存在")

    metadata = get_session_metadata(sid, cache_bust=True, enable_writeback=False)
    if not metadata:
        raise ChannelSessionError(404, "NOT_FOUND", "未找到目标会话")

    if not is_external_channel_id(metadata.get("channel_id")):
        raise ChannelSessionError(400, "UNSUPPORTED_CHANNEL", "仅外部渠道会话支持此项目绑定接口")

    if str(metadata.get("status") or "").strip().lower() == "processing":
        raise ChannelSessionError(409, "SESSION_BUSY", "会话正在执行中，请等待当前回复完成后再切换项目")

    raw_project_id = str(project_id or "").strip()
    if not raw_project_id or is_default_project_id(raw_project_id):
        target_project_id = DEFAULT_PROJECT_ID_WORK
        target_project_dir = ""
        target_work_mode = str(metadata.get("work_mode") or "work")
    else:
        project = project_store.get_project_by_id(raw_project_id, cache_bust=True)
        if project is None or getattr(project, "hidden", False):
            raise ChannelSessionError(404, "PROJECT_NOT_FOUND", "目标项目不存在或已被移除")
        target_project_id = project.project_id
        target_project_dir = project.project_dir
        target_work_mode = project.work_mode or "work"

    updated = rebind_session_project(
        session_id=sid,
        project_id=target_project_id,
        project_dir=target_project_dir,
        work_mode=target_work_mode,
    )
    if updated is None:
        raise ChannelSessionError(404, "NOT_FOUND", "未找到目标会话")

    all_projects = project_store.list_projects(include_hidden=True, cache_bust=True)
    visible_project_ids, removed_project_ids = split_project_ids(all_projects)
    visible_projects = {
        p.project_id: p for p in all_projects if not getattr(p, "hidden", False)
    }
    projected = _project_external_session(
        updated,
        visible_projects=visible_projects,
        visible_project_ids=visible_project_ids,
        removed_project_ids=removed_project_ids,
    )
    logger.info(
        "[genesis_channels] bound session=%s channel=%s -> project_id=%s project_dir=%s",
        sid,
        updated.get("channel_id"),
        target_project_id,
        target_project_dir,
    )
    return {"session": projected}
