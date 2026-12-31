"""Read-only, allowlist-sanitized full-chain session diagnostic inspector for JiuwenSwarm.

Supports both Genesis Workbench (App Assistant) sessions and standard Agent/Task
sessions across Windows, macOS, and Linux using only the Python standard library.

Key design guarantees:
- Strict read-only access (never mutates runtime files or SQLite journals).
- Explicit permission-error surfacing (never silently masks sandbox PermissionError).
- Two-layer log collection: exact ID anchor matches + time-window cross-component
  anomalies (captures upstream warnings/errors that do not carry turn_id/session_id).
- Strict allowlist sanitization for session files, logs, and local paths.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any
import zlib

_DIAG_HEADER_RE = re.compile(r"workpal-diag\s+v\d+", re.IGNORECASE)
_DIAG_KV_RE = re.compile(r"\b(scope|session|turn|req|run|code|detail)=([A-Za-z0-9_.:-]+)")
_BEARER_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
_SECRET_KV_RE = re.compile(
    r"(?i)(['\"]?(?:authorization|cookie|set-cookie|token|access_token|refresh_token|id_token|api[_-]?key|secret|password|passwd)['\"]?\s*[:=]\s*)(?:'[^']*'|\"[^\"]*\"|[^\s,;}\]]+)",
)
_WIN_PATH_RE = re.compile(r"(?i)\b[a-z]:\\(?:[^\\/:*?\"<>|\r\n]+\\)*[^\\/:*?\"<>|\r\n]*")
_POSIX_PATH_RE = re.compile(r"(?<![A-Za-z0-9:/])/(?:Users|home|root|var|tmp|etc|opt|mnt)/[^\s'\",;)}\]]+")
_LOG_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,6})?)")
_ANOMALY_RE = re.compile(
    r"(?:\b(?:WARNING|WARN|ERROR|CRITICAL|FATAL|Traceback|Exception|TimeoutError|timed out|ConnectionRefused|ECONNREFUSED|EPERM)\b"
    r"|HTTP[^\n]{0,20}\b(?:502|503|504)\b|\bstatus[=: ]+(?:502|503|504)\b)",
    re.IGNORECASE,
)
_PERF_SIGNAL_RE = re.compile(
    r"(?:\[RailChain\]\s+slow callback:"
    r"|\[RailChain\]\s+\S+_AgentCallbackEvent\.(?:BEFORE_INVOKE|BEFORE_MODEL_CALL|AFTER_MODEL_CALL|AFTER_INVOKE)\s+callbacks="
    r"|runner streaming first chunk:"
    r"|runtime config applied\b"
    r"|\belapsed_ms=(?:[1-9]\d{3,}|[5-9]\d{2})(?:\.\d+)?\b)",
)
_SAFE_STATE_KEYS = frozenset({"model", "language", "lang", "mode", "work_mode", "provider", "session_id"})
_SAFE_OTLP_ATTR_KEYS = frozenset({
    "gen_ai.request.model",
    "gen_ai.response.model",
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens",
    "gen_ai.usage.cache_read_input_tokens",
    "llm.model_name",
    "llm.ttft_ms",
    "ttft_ms",
})
_MAX_LOG_SCAN_BYTES = 4 * 1024 * 1024


class _AccessTracker:
    """Record permission denials without leaking absolute home paths."""

    def __init__(self, data_root: Path) -> None:
        self._root = data_root.resolve()
        self.denied_paths: list[str] = []

    def record_denied(self, path: Path) -> None:
        try:
            rel = path.resolve().relative_to(self._root).as_posix()
        except ValueError:
            rel = path.name
        if rel not in self.denied_paths:
            self.denied_paths.append(rel)

    def summary(self) -> dict[str, Any] | None:
        if not self.denied_paths:
            return None
        return {
            "permission_denied_count": len(self.denied_paths),
            "sample_paths": self.denied_paths[:10],
            "action_hint": (
                "Sandbox blocked reading files outside workspace; re-run this single read-only "
                "inspect_session.py command with BypassSandbox=true."
            ),
        }


def _resolve_data_root(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env_dir = os.environ.get("JIUWENSWARM_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    env_home = os.environ.get("JIUWENSWARM_HOME", "").strip()
    if env_home:
        return (Path(env_home).expanduser() / ".jiuwenswarm").resolve()
    return (Path.home() / ".jiuwenswarm").resolve()


def _sanitize_text(raw: Any, *, max_len: int = 240) -> str:
    text = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not text:
        return ""
    text = _BEARER_RE.sub(r"\1 REDACTED", text)
    text = _SECRET_KV_RE.sub(r"\1REDACTED", text)
    text = _WIN_PATH_RE.sub("[PATH]", text)
    text = _POSIX_PATH_RE.sub("[PATH]", text)
    if len(text) > max_len:
        return text[: max_len - 3] + "..."
    return text


def _to_epoch_seconds(ts: float | int | str | None) -> float | None:
    if ts is None:
        return None
    if isinstance(ts, (int, float)):
        val = float(ts)
        if val > 1e12:
            val /= 1000.0
        return val if val > 0 else None
    if isinstance(ts, str):
        text = ts.strip()
        if not text:
            return None
        try:
            iso = text[:-1] + "+00:00" if text.endswith("Z") else text
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.astimezone()
            return dt.timestamp()
        except ValueError:
            pass
        try:
            return _to_epoch_seconds(float(text))
        except ValueError:
            return None
    return None


def _iso_time(ts: float | int | str | None) -> str | None:
    epoch = _to_epoch_seconds(ts)
    if epoch is None:
        return None
    try:
        return datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone().isoformat(timespec="seconds")
    except (OSError, OverflowError, ValueError):
        return None


def _parse_log_line_epoch(line: str) -> float | None:
    match = _LOG_TS_RE.match(line)
    if not match:
        return None
    raw = match.group(1).replace(",", ".")
    try:
        dt = datetime.fromisoformat(raw)
        return dt.astimezone().timestamp()
    except ValueError:
        return None


def parse_target_query(raw_query: str) -> dict[str, str]:
    """Parse either a `workpal-diag v1 | ...` string or a bare ID."""
    text = (raw_query or "").strip()
    result: dict[str, str] = {"scope": "auto", "session": "", "turn": "", "req": "", "run": "", "code": "", "detail": ""}
    if not text:
        return result
    if _DIAG_HEADER_RE.search(text) or ("|" in text and "=" in text):
        for key, value in _DIAG_KV_RE.findall(text):
            result[key] = value
        return result

    cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "", text)
    if cleaned.startswith("wbt_"):
        result["scope"] = "workbench"
        result["turn"] = cleaned
    elif cleaned.startswith("wb_"):
        result["scope"] = "workbench"
        result["session"] = cleaned
    elif cleaned.startswith("run_req_"):
        result["scope"] = "workbench"
        result["run"] = cleaned
    elif cleaned.startswith("u-"):
        result["scope"] = "workbench"
        result["req"] = cleaned
    elif cleaned.startswith(("web_", "session_", "health_check_")):
        result["scope"] = "agent"
        result["session"] = cleaned
    else:
        result["session"] = cleaned
    return result


def _workspace_roots(data_root: Path, tracker: _AccessTracker | None = None) -> list[Path]:
    profile = data_root / "profile"
    roots: list[Path] = []
    try:
        if profile.is_dir():
            roots.append(profile)
            for child in sorted(profile.iterdir()):
                if child.is_dir() and child.name.startswith("profile_"):
                    roots.append(child)
    except PermissionError:
        if tracker:
            tracker.record_denied(profile)
    except OSError:
        pass
    return roots


def _read_json_safe(path: Path, tracker: _AccessTracker | None = None) -> Any:
    try:
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except PermissionError:
        if tracker:
            tracker.record_denied(path)
        return None
    except (OSError, ValueError):
        return None


def _read_jsonl_safe(
    path: Path,
    *,
    max_lines: int = 2000,
    tracker: _AccessTracker | None = None,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    try:
        if not path.is_file():
            return records
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    item = json.loads(stripped)
                except ValueError:
                    # Skip partially flushed tail lines during concurrent writes.
                    continue
                if isinstance(item, dict):
                    records.append(item)
    except PermissionError:
        if tracker:
            tracker.record_denied(path)
        return records
    except OSError:
        return records
    if len(records) > max_lines:
        return records[-max_lines:]
    return records


def _iter_workbench_session_dirs(data_root: Path, tracker: _AccessTracker | None = None) -> list[Path]:
    dirs: list[Path] = []
    for root in _workspace_roots(data_root, tracker):
        wb_root = root / "workbench_sessions"
        if not wb_root.is_dir():
            continue
        try:
            for child in wb_root.iterdir():
                if child.is_dir() and not child.name.startswith("."):
                    dirs.append(child)
        except PermissionError:
            if tracker:
                tracker.record_denied(wb_root)
        except OSError:
            continue
    return dirs


def _iter_agent_session_dirs(data_root: Path, tracker: _AccessTracker | None = None) -> list[Path]:
    dirs: list[Path] = []
    for root in _workspace_roots(data_root, tracker):
        for rel in ("agent/sessions", "agent/sessions_archived"):
            base = root / rel
            if not base.is_dir():
                continue
            try:
                for child in base.iterdir():
                    if child.is_dir() and not child.name.startswith("."):
                        dirs.append(child)
            except PermissionError:
                if tracker:
                    tracker.record_denied(base)
            except OSError:
                continue
    return dirs


def _dir_mtime(path: Path) -> float:
    candidates = [path]
    for name in ("turns.jsonl", "messages.jsonl", "messages.json", "session_meta.json", "history.jsonl", "metadata.json"):
        p = path / name
        if p.is_file():
            candidates.append(p)
    best = 0.0
    for item in candidates:
        try:
            best = max(best, item.stat().st_mtime)
        except OSError:
            continue
    return best


def list_recent_sessions(
    data_root: Path,
    *,
    limit: int = 5,
    tracker: _AccessTracker | None = None,
) -> dict[str, Any]:
    wb_dirs = sorted(_iter_workbench_session_dirs(data_root, tracker), key=_dir_mtime, reverse=True)[:limit]
    agent_dirs = sorted(_iter_agent_session_dirs(data_root, tracker), key=_dir_mtime, reverse=True)[:limit]

    workbench_items: list[dict[str, Any]] = []
    for d in wb_dirs:
        meta = _read_json_safe(d / "session_meta.json", tracker) or {}
        turns = _read_jsonl_safe(d / "turns.jsonl", max_lines=50, tracker=tracker)
        last_turn = turns[-1] if turns else {}
        workbench_items.append({
            "wb_session_id": d.name,
            "app_id": meta.get("app_id"),
            "app_name": _sanitize_text(meta.get("app_name"), max_len=80) or None,
            "agent_name": _sanitize_text(meta.get("agent_name"), max_len=80) or None,
            "message_count": meta.get("message_count"),
            "last_turn_id": last_turn.get("turn_id"),
            "last_event": last_turn.get("event"),
            "updated_at": _iso_time(_dir_mtime(d)),
        })

    agent_items: list[dict[str, Any]] = []
    for d in agent_dirs:
        meta = _read_json_safe(d / "metadata.json", tracker) or {}
        agent_items.append({
            "session_id": d.name,
            "mode": meta.get("mode"),
            "work_mode": meta.get("work_mode"),
            "team_name": meta.get("team_name"),
            "updated_at": _iso_time(_dir_mtime(d)),
        })

    out: dict[str, Any] = {
        "data_root": str(data_root),
        "recent_workbench_sessions": workbench_items,
        "recent_agent_sessions": agent_items,
    }
    if tracker:
        warn = tracker.summary()
        if warn:
            out["access_warnings"] = warn
    return out


def _read_workbench_messages_safe(
    session_dir: Path,
    tracker: _AccessTracker | None = None,
) -> list[dict[str, Any]]:
    """Read Workbench messages with Dual-Read (folded messages.jsonl preferred, legacy messages.json fallback)."""
    jsonl_path = session_dir / "messages.jsonl"
    if jsonl_path.is_file():
        records = _read_jsonl_safe(jsonl_path, max_lines=2000, tracker=tracker)
        ordered: dict[str, dict[str, Any]] = {}
        for rec in records:
            if not isinstance(rec, dict):
                continue
            op = rec.get("op")
            if op == "msg" and isinstance(rec.get("message"), dict):
                msg = dict(rec["message"])
                mid = str(msg.get("id") or "").strip()
                if mid:
                    ordered[mid] = msg
            elif op == "patch" and isinstance(rec.get("fields"), dict):
                mid = str(rec.get("msg_id") or "").strip()
                if mid and mid in ordered:
                    merged = dict(ordered[mid])
                    merged.update(rec["fields"])
                    ordered[mid] = merged
        return list(ordered.values())
    raw = _read_json_safe(session_dir / "messages.json", tracker)
    return [m for m in raw if isinstance(m, dict)] if isinstance(raw, list) else []


def _find_workbench_dir(
    data_root: Path,
    query: dict[str, str],
    tracker: _AccessTracker | None = None,
) -> Path | None:
    dirs = _iter_workbench_session_dirs(data_root, tracker)
    target_session = query.get("session", "")
    if target_session:
        for d in dirs:
            if d.name == target_session:
                return d

    target_turn = query.get("turn", "")
    target_req = query.get("req", "")
    target_run = query.get("run", "")
    for d in sorted(dirs, key=_dir_mtime, reverse=True):
        if target_turn:
            for item in _read_jsonl_safe(d / "turns.jsonl", max_lines=500, tracker=tracker):
                if item.get("turn_id") == target_turn:
                    return d
            msgs = _read_workbench_messages_safe(d, tracker)
            if any(m.get("runtimeTurnId") == target_turn for m in msgs):
                return d
        if target_req:
            msgs = _read_workbench_messages_safe(d, tracker)
            if any(m.get("runtimeRequestId") == target_req or m.get("id") == target_req for m in msgs):
                return d
        if target_run:
            msgs = _read_workbench_messages_safe(d, tracker)
            if any(
                isinstance(m.get("runtimeRun"), dict) and m["runtimeRun"].get("runId") == target_run
                for m in msgs
            ):
                return d
    return None


def _log_candidate_files(data_root: Path) -> list[Path]:
    dirs_and_names: list[tuple[Path, tuple[str, ...]]] = [
        (data_root / "logs" / "agent", ("ws-dev.log", "agent_server.log", "full.log", "gateway.log")),
        (data_root / "logs", ("gateway.log", "agent_server.log", "full.log", "runner.log", "server.log", "llm.log")),
        (data_root / "logs" / "runtime", ("openjiuwen_runtime_worker.log", "openjiuwen_runtime.log")),
        (data_root / "logs" / "run", ("jiuwen.log",)),
        (data_root / "logs" / "core", ("jiuwen.log",)),
    ]
    gw_dir = os.environ.get("AGENTOS_GATEWAY_LOG_DIR", "").strip()
    if gw_dir:
        dirs_and_names.append((Path(gw_dir).expanduser().resolve(), ("gateway.log", "agent_server.log", "full.log")))
    files: list[Path] = []
    seen: set[Path] = set()
    for directory, names in dirs_and_names:
        if not directory.is_dir():
            continue
        for name in names:
            candidate = directory / name
            if candidate.is_file() and candidate.resolve() not in seen:
                seen.add(candidate.resolve())
                files.append(candidate)
    return files


def _log_display_label(data_root: Path, path: Path) -> str:
    logs_root = (data_root / "logs").resolve()
    try:
        return path.resolve().relative_to(logs_root).as_posix()
    except ValueError:
        return path.name


def _read_tail_text(path: Path, tracker: _AccessTracker | None = None) -> str | None:
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            if size > _MAX_LOG_SCAN_BYTES:
                handle.seek(size - _MAX_LOG_SCAN_BYTES)
                handle.readline()  # discard partial first line
            return handle.read().decode("utf-8", errors="replace")
    except PermissionError:
        if tracker:
            tracker.record_denied(path)
        return None
    except OSError:
        return None


def _fold_window_anomalies(items: list[dict[str, Any]], *, cap: int) -> list[dict[str, Any]]:
    """Collapse consecutive duplicate anomalies while preserving timestamps and counts."""
    folded: list[dict[str, Any]] = []
    for item in items:
        sig = re.sub(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\s*", "", item["line"])
        if folded and folded[-1]["_sig"] == sig and folded[-1]["file"] == item["file"]:
            folded[-1]["count"] += 1
            folded[-1]["last_at"] = item["at"]
        else:
            folded.append({
                "file": item["file"],
                "first_at": item["at"],
                "last_at": item["at"],
                "count": 1,
                "line": item["line"],
                "_sig": sig,
            })
    if len(folded) > cap:
        folded = folded[-cap:]
    for entry in folded:
        entry.pop("_sig", None)
    return folded


def _search_logs(
    data_root: Path,
    primary_tokens: list[str],
    *,
    fallback_tokens: list[str] | None = None,
    window: tuple[float, float] | None = None,
    max_lines: int = 40,
    tracker: _AccessTracker | None = None,
) -> dict[str, Any]:
    capped_lines = max(1, min(int(max_lines), 500))
    primary = [t for t in dict.fromkeys(primary_tokens) if t and len(t) >= 4]
    fallback = [t for t in dict.fromkeys(fallback_tokens or []) if t and len(t) >= 4 and t not in primary]

    scanned: list[str] = []
    freshness: list[dict[str, Any]] = []
    primary_matches: list[dict[str, str]] = []
    fallback_matches: list[dict[str, str]] = []
    window_anomalies_raw: list[dict[str, Any]] = []
    perf_signals_raw: list[dict[str, Any]] = []
    anchor_epochs: list[float] = []

    candidates = _log_candidate_files(data_root)
    loaded_files: list[tuple[str, list[str]]] = []
    for path in candidates:
        label = _log_display_label(data_root, path)
        scanned.append(label)
        try:
            st = path.stat()
            freshness.append({
                "file": label,
                "size_bytes": st.st_size,
                "updated_at": _iso_time(st.st_mtime),
            })
        except OSError:
            pass
        raw_text = _read_tail_text(path, tracker)
        if raw_text is None:
            continue
        lines = raw_text.splitlines()
        loaded_files.append((label, lines))
        for line in lines:
            if primary and any(tok in line for tok in primary):
                ep = _parse_log_line_epoch(line)
                if ep is not None:
                    anchor_epochs.append(ep)
                primary_matches.append({"file": label, "line": _sanitize_text(line, max_len=360)})
            elif fallback and any(tok in line for tok in fallback):
                fallback_matches.append({"file": label, "line": _sanitize_text(line, max_len=360)})

    # Refine window with any matched primary log timestamps if caller had no timestamps.
    effective_window = window
    if effective_window is None and anchor_epochs:
        effective_window = (min(anchor_epochs) - 35.0, max(anchor_epochs) + 5.0)

    if effective_window is not None:
        w_start, w_end = effective_window
        for label, lines in loaded_files:
            for line in lines:
                ep = _parse_log_line_epoch(line)
                if ep is None or ep < w_start or ep > w_end:
                    continue
                if _PERF_SIGNAL_RE.search(line):
                    perf_signals_raw.append({
                        "file": label,
                        "epoch": ep,
                        "at": _iso_time(ep),
                        "line": _sanitize_text(line, max_len=360),
                    })
                if not _ANOMALY_RE.search(line):
                    continue
                # Avoid duplicating lines already shown in primary_matches.
                if primary and any(tok in line for tok in primary):
                    continue
                window_anomalies_raw.append({
                    "file": label,
                    "epoch": ep,
                    "at": _iso_time(ep),
                    "line": _sanitize_text(line, max_len=320),
                })
        window_anomalies_raw.sort(key=lambda item: item["epoch"])
        perf_signals_raw.sort(key=lambda item: item["epoch"])

    if primary:
        matches = primary_matches[-capped_lines:] if primary_matches else fallback_matches[-capped_lines:]
    else:
        matches = fallback_matches[-capped_lines:]

    anomalies = _fold_window_anomalies(window_anomalies_raw, cap=capped_lines)
    perf_signals = _fold_window_anomalies(perf_signals_raw, cap=capped_lines)
    hint = None if matches else "no_matching_log_lines (may be rotated, stdout-only, or pre-instrumentation)"
    result: dict[str, Any] = {
        "matched_lines": matches,
        "window_anomalies": anomalies,
        "performance_signals": perf_signals,
        "scanned_files": scanned,
        "file_freshness": freshness,
    }
    if effective_window is not None:
        result["anomaly_window"] = {
            "from": _iso_time(effective_window[0]),
            "to": _iso_time(effective_window[1]),
        }
    if hint:
        result["log_hint"] = hint
    return result


def _inspect_browser_mcp_window(
    data_root: Path,
    window: tuple[float, float] | None,
    tracker: _AccessTracker | None = None,
) -> dict[str, Any]:
    """Summarize target_mcp_wrapper.log activity inside the turn window (and latest seen)."""
    path = data_root / "logs" / "agent" / "target_mcp_wrapper.log"
    if not path.is_file():
        return {"log_present": False, "events_in_window": []}
    records = _read_jsonl_safe(path, max_lines=400, tracker=tracker)
    if not records:
        return {"log_present": True, "events_in_window": [], "latest_event": None}

    def _compact_record(rec: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "at": _iso_time(rec.get("timestamp")),
            "pid": rec.get("pid"),
            "event": rec.get("event"),
        }
        if rec.get("event") in ("pager_target_unverified", "pager_target_recovered", "pager_end"):
            reason = rec.get("category") or rec.get("subReason")
            if reason in (
                "NEXT_TARGET_NOT_FOUND", "NEXT_TARGET_NO_ACTIONABLE_CHILD", "NEXT_TARGET_CONFLICT",
                "NEXT_TARGET_DISABLED", "NEXT_TARGET_OCCLUDED", "PAGINATION_END_CONFIRMED",
            ):
                out["pager_reason"] = reason
            if type(rec.get("page")) is int and 1 <= rec["page"] <= 200:
                out["page"] = rec["page"]
        if rec.get("url"):
            out["url"] = _sanitize_text(rec.get("url"), max_len=160)
        if rec.get("error") or rec.get("message"):
            out["error"] = _sanitize_text(rec.get("error") or rec.get("message"), max_len=180)
        return out

    in_window: list[dict[str, Any]] = []
    if window is not None:
        w_start, w_end = window
        for rec in records:
            ep = _to_epoch_seconds(rec.get("timestamp"))
            if ep is not None and w_start <= ep <= w_end:
                in_window.append(_compact_record(rec))

    return {
        "log_present": True,
        "events_in_window": in_window[-20:],
        "started_in_window": any(ev.get("event") == "startup" for ev in in_window),
        "latest_event": _compact_record(records[-1]),
    }


def _inspect_workbench_env_facts(
    data_root: Path,
    session_dir: Path | None,
    app_id: str | None,
    req_id: str,
    tracker: _AccessTracker | None = None,
) -> dict[str, Any]:
    facts: dict[str, Any] = {}
    if app_id:
        personal_found: bool | None = None
        for root in _workspace_roots(data_root, tracker):
            p_file = root / "workbench" / "personal_apps.json"
            if not p_file.is_file():
                continue
            data = _read_json_safe(p_file, tracker)
            if isinstance(data, list):
                ids = {item.get("app_id") for item in data if isinstance(item, dict)}
                personal_found = app_id in ids
                break
            if isinstance(data, dict) and isinstance(data.get("apps"), list):
                ids = {item.get("app_id") for item in data["apps"] if isinstance(item, dict)}
                personal_found = app_id in ids
                break
        facts["app_in_personal_catalog"] = personal_found
        if personal_found is False:
            facts["app_catalog_hint"] = "app_id not in personal_apps.json (likely an org app requiring platform catalog)"

    if session_dir is not None and req_id:
        req_file = session_dir / "turn_requests" / (sha256(req_id.encode("utf-8")).hexdigest()[:32] + ".json")
        if req_file.is_file():
            rec = _read_json_safe(req_file, tracker)
            if isinstance(rec, dict):
                facts["turn_request_record"] = {
                    "admitted": True,
                    "turn_id": rec.get("turn_id"),
                    "run_id": rec.get("run_id"),
                }
        else:
            facts["turn_request_record"] = {"admitted": False}

    browser_dir = data_root / ".browser"
    facts["browser_profile_dir_exists"] = browser_dir.is_dir()
    return facts


def _inspect_workbench(
    data_root: Path,
    query: dict[str, str],
    *,
    include_prompt: bool,
    log_lines: int,
    window_sec: int = 35,
    tracker: _AccessTracker | None = None,
) -> dict[str, Any]:
    session_dir = _find_workbench_dir(data_root, query, tracker)
    session_id = session_dir.name if session_dir else query.get("session", "")
    turn_filter = query.get("turn", "")
    req_filter = query.get("req", "")

    summary: dict[str, Any] = {
        "scope": "workbench",
        "found_on_disk": session_dir is not None,
        "wb_session_id": session_id or None,
        "query": {k: v for k, v in query.items() if v and k != "scope"},
    }

    epochs: list[float] = []
    app_id: str | None = None

    if session_dir is not None:
        meta = _read_json_safe(session_dir / "session_meta.json", tracker) or {}
        binding = _read_json_safe(session_dir / "binding.json", tracker) or {}
        app_id = meta.get("app_id") or binding.get("app_id")
        summary["session_meta"] = {
            "app_id": app_id,
            "app_name": _sanitize_text(meta.get("app_name"), max_len=80) or None,
            "agent_id": meta.get("agent_id") or binding.get("agent_id"),
            "agent_name": _sanitize_text(meta.get("agent_name"), max_len=80) or None,
            "mode": binding.get("mode"),
            "context_tab_id": binding.get("context_tab_id"),
            "binding_source": binding.get("binding_source"),
            "scene_key": binding.get("scene_key"),
            "session_instance_id": binding.get("session_instance_id"),
            "message_count": meta.get("message_count"),
            "created_at": _iso_time(meta.get("created_at")),
            "updated_at": _iso_time(meta.get("updated_at")),
        }

        turns = _read_jsonl_safe(session_dir / "turns.jsonl", max_lines=200, tracker=tracker)
        if turn_filter:
            turns = [t for t in turns if t.get("turn_id") == turn_filter]
        else:
            turns = turns[-20:]
        for item in turns:
            ep = _to_epoch_seconds(item.get("timestamp"))
            if ep is not None:
                epochs.append(ep)
        summary["turns"] = [
            {
                "turn_id": item.get("turn_id"),
                "event": item.get("event"),
                "mode": item.get("mode"),
                "timestamp": _iso_time(item.get("timestamp")),
                "receipt_digest_prefix": str(item.get("receipt_digest") or "")[:12] or None,
                "artifact_count": len(item.get("artifact_digests") or {})
                if isinstance(item.get("artifact_digests"), dict)
                else 0,
            }
            for item in turns
        ]

        raw_messages = _read_workbench_messages_safe(session_dir, tracker)
        sanitized_msgs: list[dict[str, Any]] = []
        if isinstance(raw_messages, list):
            selected = raw_messages
            if turn_filter or req_filter:
                matched_indices: list[int] = []
                for idx, item in enumerate(raw_messages):
                    if not isinstance(item, dict):
                        continue
                    if (
                        (turn_filter and item.get("runtimeTurnId") == turn_filter)
                        or (req_filter and (item.get("runtimeRequestId") == req_filter or item.get("id") == req_filter))
                    ):
                        if idx > 0 and idx - 1 not in matched_indices:
                            matched_indices.append(idx - 1)
                        matched_indices.append(idx)
                selected = [raw_messages[i] for i in matched_indices] if matched_indices else raw_messages[-6:]
            else:
                selected = raw_messages[-10:]

            for item in selected:
                if not isinstance(item, dict):
                    continue
                ep = _to_epoch_seconds(item.get("createdAt"))
                if ep is not None:
                    epochs.append(ep)
                entry: dict[str, Any] = {
                    "id": item.get("id"),
                    "role": item.get("role"),
                    "created_at": _iso_time(item.get("createdAt")),
                    "mode": item.get("mode"),
                    "agent_name": _sanitize_text(item.get("agentName"), max_len=80) or None,
                    "runtime_turn_id": item.get("runtimeTurnId"),
                    "runtime_request_id": item.get("runtimeRequestId"),
                    "turn_outcome": item.get("turnOutcome"),
                    "error": item.get("error"),
                    "error_code": item.get("errorCode"),
                    "error_detail_key": item.get("errorDetailKey"),
                }
                if isinstance(item.get("runtimeRun"), dict):
                    entry["run_id"] = item["runtimeRun"].get("runId")
                timeline = item.get("timeline")
                if isinstance(timeline, list) and timeline:
                    entry["timeline"] = [
                        {
                            "kind": s.get("kind"),
                            "label": _sanitize_text(s.get("label"), max_len=80) or None,
                            "tool": s.get("toolName"),
                            "status": s.get("status"),
                            "duration_ms": s.get("durationMs"),
                            **(
                                {"result_preview": _sanitize_text(s.get("resultPreview"), max_len=120)}
                                if s.get("status") == "error" and s.get("resultPreview")
                                else {}
                            ),
                        }
                        for s in timeline[-20:]
                        if isinstance(s, dict)
                    ]
                if include_prompt:
                    entry["content_preview"] = _sanitize_text(item.get("content"), max_len=200)
                sanitized_msgs.append(entry)
        summary["messages"] = sanitized_msgs

    window: tuple[float, float] | None = None
    if epochs:
        pad_before = max(5, min(int(window_sec), 600))
        window = (min(epochs) - pad_before, max(epochs) + 5.0)

    primary_tokens = [query.get("turn", ""), query.get("req", ""), query.get("run", "")]
    summary["logs"] = _search_logs(
        data_root,
        primary_tokens,
        fallback_tokens=[session_id],
        window=window,
        max_lines=log_lines,
        tracker=tracker,
    )
    summary["browser_mcp_window"] = _inspect_browser_mcp_window(data_root, window, tracker=tracker)
    summary["environment_facts"] = _inspect_workbench_env_facts(
        data_root,
        session_dir,
        app_id,
        req_filter,
        tracker=tracker,
    )
    if tracker:
        warn = tracker.summary()
        if warn:
            summary["access_warnings"] = warn
    return summary


def _read_safe_runtime_state(
    data_root: Path,
    session_id: str,
    tracker: _AccessTracker | None = None,
) -> dict[str, str]:
    state: dict[str, str] = {}
    for root in _workspace_roots(data_root, tracker):
        path = root / "runtime_state" / f"{session_id}.yaml"
        if not path.is_file():
            continue
        try:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if ":" not in line or line.lstrip().startswith("#"):
                    continue
                key, _, value = line.partition(":")
                clean_key = key.strip()
                if clean_key in _SAFE_STATE_KEYS:
                    state[clean_key] = _sanitize_text(value.strip().strip("'\""), max_len=120)
        except PermissionError:
            if tracker:
                tracker.record_denied(path)
            continue
        except OSError:
            continue
        break
    return state


def _inspect_team_db_ro(
    data_root: Path,
    team_name: str,
    tracker: _AccessTracker | None = None,
) -> dict[str, Any] | None:
    if not team_name:
        return None
    for root in _workspace_roots(data_root, tracker):
        db_path = root / ".agent_teams" / "team.db"
        if not db_path.is_file():
            continue
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        try:
            conn = sqlite3.connect(uri, uri=True, timeout=1.0)
            try:
                tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
                return {"db_found": True, "tables": tables[:20]}
            finally:
                conn.close()
        except sqlite3.Error as exc:
            return {"db_found": True, "read_error": type(exc).__name__}
    return None


def _inspect_trace_sqlite_ro(
    data_root: Path,
    session_id: str,
    tracker: _AccessTracker | None = None,
) -> dict[str, Any] | None:
    """Read-only OTLP span latency waterfall from `.trace/sessions/<h[:2]>/<h>.sqlite3`."""
    if not session_id:
        return None
    digest = sha256(session_id.encode("utf-8")).hexdigest()
    db_path = data_root / ".trace" / "sessions" / digest[:2] / f"{digest}.sqlite3"
    try:
        if not db_path.is_file():
            return None
    except PermissionError:
        if tracker:
            tracker.record_denied(db_path)
        return None
    except OSError:
        return None

    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    spans: list[dict[str, Any]] = []
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=1.0)
        try:
            rows = conn.execute(
                "SELECT span_id, parent_span_id, start_time_unix_nano, end_time_unix_nano, raw_json "
                "FROM otlp_span_records ORDER BY start_time_unix_nano DESC LIMIT 500"
            ).fetchall()
        finally:
            conn.close()
    except PermissionError:
        if tracker:
            tracker.record_denied(db_path)
        return None
    except sqlite3.Error as exc:
        return {"db_found": True, "read_error": type(exc).__name__}

    rows.reverse()
    for span_id, parent_id, st_ns, et_ns, raw in rows:
        name = ""
        trace_id = ""
        attrs: dict[str, Any] = {}
        try:
            if isinstance(raw, (bytes, bytearray)):
                try:
                    decoded = zlib.decompress(raw).decode("utf-8", errors="replace")
                except zlib.error:
                    decoded = raw.decode("utf-8", errors="replace")
            else:
                decoded = str(raw or "")
            payload = json.loads(decoded)
            for rs in payload.get("resourceSpans") or []:
                for ss in rs.get("scopeSpans") or []:
                    for sp in ss.get("spans") or []:
                        name = str(sp.get("name") or "")
                        trace_id = str(sp.get("traceId") or "")
                        for attr in sp.get("attributes") or []:
                            key = str(attr.get("key") or "")
                            if key not in _SAFE_OTLP_ATTR_KEYS:
                                continue
                            val_obj = attr.get("value")
                            val = next(iter(val_obj.values())) if isinstance(val_obj, dict) and val_obj else val_obj
                            attrs[key] = val
        except (ValueError, TypeError):
            pass
        dur_ms = round((et_ns - st_ns) / 1e6, 1) if (st_ns and et_ns and et_ns >= st_ns) else None
        spans.append({
            "span_id": str(span_id or "")[:16],
            "parent_span_id": str(parent_id or "")[:16] or None,
            "trace_id": trace_id,
            "name": _sanitize_text(name, max_len=120) or "unknown",
            "start_ns": int(st_ns or 0),
            "end_ns": int(et_ns or 0),
            "start_at": _iso_time(st_ns / 1e9) if st_ns else None,
            "end_at": _iso_time(et_ns / 1e9) if et_ns else None,
            "duration_ms": dur_ms,
            **({"attrs": attrs} if attrs else {}),
        })

    if not spans:
        return {"db_found": True, "span_count": 0}

    # Scope waterfall metrics to the latest turn (by trace_id or latest root span)
    # so multi-turn sessions do not mix idle gaps from earlier turns into latency.
    root_spans = [s for s in spans if not s["parent_span_id"]]
    latest_root = root_spans[-1] if root_spans else spans[-1]
    latest_trace_id = latest_root.get("trace_id") or ""
    if latest_trace_id:
        turn_spans = [s for s in spans if s.get("trace_id") == latest_trace_id]
    else:
        turn_spans = [s for s in spans if s["start_ns"] >= latest_root["start_ns"]]
    if not turn_spans:
        turn_spans = spans

    valid_starts = [s["start_ns"] for s in turn_spans if s["start_ns"] > 0]
    valid_ends = [s["end_ns"] for s in turn_spans if s["end_ns"] > 0]
    root_start = min(valid_starts) if valid_starts else 0
    root_end = max(valid_ends) if valid_ends else 0
    total_ms = round((root_end - root_start) / 1e6, 1) if (root_start and root_end >= root_start) else None

    llm_spans = [
        s for s in turn_spans
        if (
            bool((s.get("attrs") or {}).get("gen_ai.request.model"))
            or s["name"].lower().startswith("chat ")
            or any(tok in s["name"].lower() for tok in ("llm", "chat.completions", "model_call", "gen_ai"))
        )
        and "reasoning" not in s["name"].lower()
    ]
    first_llm = llm_spans[0] if llm_spans else None
    pre_llm_wait_ms = (
        round((first_llm["start_ns"] - root_start) / 1e6, 1)
        if (first_llm and root_start and first_llm["start_ns"] >= root_start)
        else None
    )

    def _public_span(item: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in item.items() if k not in ("start_ns", "end_ns", "trace_id")}

    slowest = sorted(
        (s for s in turn_spans if s.get("duration_ms") is not None),
        key=lambda item: float(item["duration_ms"]),
        reverse=True,
    )[:8]

    return {
        "db_found": True,
        "span_count": len(spans),
        "latest_turn_span_count": len(turn_spans),
        "total_ms": total_ms,
        "pre_llm_wait_ms": pre_llm_wait_ms,
        "first_llm_span": _public_span(first_llm) if first_llm else None,
        "slowest_spans": [_public_span(s) for s in slowest],
    }


def _parse_yaml_nested_bool(raw: str, key_path: tuple[str, ...]) -> bool | None:
    """Extract one allowlisted scalar bool/null along *key_path* without external YAML libs."""
    stack: list[tuple[int, str]] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        while stack and indent <= stack[-1][0]:
            stack.pop()
        if ":" not in stripped:
            continue
        key, _, rest = stripped.partition(":")
        key = key.strip().strip("'\"")
        val = rest.split("#", 1)[0].strip().strip("'\"").lower()
        cur_path = tuple(k for _, k in stack) + (key,)
        if cur_path == key_path:
            if val == "true":
                return True
            if val == "false":
                return False
            return None
        if not val:
            stack.append((indent, key))
    return None


def _inspect_agent_env_facts(
    data_root: Path,
    session_dir: Path | None = None,
    tracker: _AccessTracker | None = None,
) -> dict[str, Any]:
    """Collect allowlisted non-secret Agent environment facts (config switches & skill counts)."""
    facts: dict[str, Any] = {}
    skills_dir = (
        session_dir.parent.parent / "workspace" / "skills"
        if session_dir is not None
        else data_root / "profile" / "agent" / "workspace" / "skills"
    )
    if not skills_dir.is_dir():
        skills_dir = data_root / "profile" / "agent" / "workspace" / "skills"
    try:
        if skills_dir.is_dir():
            total_skills = 0
            skillpack_count = 0
            for child in skills_dir.iterdir():
                if child.name.startswith((".", "_")) or not child.is_dir():
                    continue
                skill_md = child / "SKILL.md"
                if not skill_md.is_file():
                    continue
                total_skills += 1
                try:
                    head = skill_md.read_text(encoding="utf-8", errors="replace")[:1024]
                    if re.search(r"(?im)^\s*kind\s*:\s*['\"]?skillpack['\"]?\s*$", head):
                        skillpack_count += 1
                except OSError:
                    pass
            facts["installed_skills_count"] = total_skills
            facts["installed_skillpacks_count"] = skillpack_count
    except PermissionError:
        if tracker:
            tracker.record_denied(skills_dir)
    except OSError:
        pass

    cfg_path = data_root / "config" / "config.yaml"
    try:
        if cfg_path.is_file():
            raw = cfg_path.read_text(encoding="utf-8", errors="replace")
            exp_val = _parse_yaml_nested_bool(raw, ("symphony", "orchestration", "experience", "enabled"))
            if exp_val is not None:
                facts["symphony_experience_enabled"] = exp_val
            orch_val = _parse_yaml_nested_bool(raw, ("symphony", "orchestration", "enabled"))
            if orch_val is not None:
                facts["symphony_orchestration_enabled"] = orch_val
    except PermissionError:
        if tracker:
            tracker.record_denied(cfg_path)
    except OSError:
        pass

    return facts


def _inspect_agent_session(
    data_root: Path,
    query: dict[str, str],
    *,
    include_prompt: bool,
    log_lines: int,
    window_sec: int = 35,
    tracker: _AccessTracker | None = None,
) -> dict[str, Any]:
    target_session = query.get("session", "")
    session_dir = None
    for d in _iter_agent_session_dirs(data_root, tracker):
        if d.name == target_session:
            session_dir = d
            break

    summary: dict[str, Any] = {
        "scope": "agent",
        "found_on_disk": session_dir is not None,
        "session_id": target_session or None,
    }

    epochs: list[float] = []
    last_user_epoch: float | None = None
    if session_dir is not None:
        meta = _read_json_safe(session_dir / "metadata.json", tracker) or {}
        summary["metadata"] = {
            "mode": meta.get("mode"),
            "work_mode": meta.get("work_mode"),
            "team_name": meta.get("team_name"),
            "session_team_dispatch_mode": meta.get("session_team_dispatch_mode"),
            "model_selection": meta.get("model_selection"),
            "updated_at": _iso_time(_dir_mtime(session_dir)),
        }
        summary["runtime_state"] = _read_safe_runtime_state(data_root, session_dir.name, tracker=tracker)

        events = _read_jsonl_safe(session_dir / "history.jsonl", max_lines=500, tracker=tracker)
        event_counts: dict[str, int] = {}
        recent_events: list[dict[str, Any]] = []
        for ev in events:
            ev_type = str(ev.get("event_type") or ev.get("type") or ev.get("event") or ev.get("role") or "unknown")
            event_counts[ev_type] = event_counts.get(ev_type, 0) + 1
        for ev in events[-25:]:
            ev_type = str(ev.get("event_type") or ev.get("type") or ev.get("event") or ev.get("role") or "unknown")
            ep = _to_epoch_seconds(ev.get("timestamp") or ev.get("created_at"))
            if ep is not None:
                epochs.append(ep)
                if ev_type in ("user", "chat.user"):
                    last_user_epoch = ep
            compact: dict[str, Any] = {
                "type": ev_type,
                "timestamp": _iso_time(ep),
            }
            if ev_type == "chat.tool_call" and isinstance(ev.get("tool_call"), dict):
                tc = ev["tool_call"]
                compact["tool_name"] = tc.get("name")
                args = tc.get("arguments")
                if isinstance(args, dict):
                    compact["arg_keys"] = sorted(str(k) for k in args.keys())[:20]
            elif ev_type == "chat.tool_result":
                compact["tool_name"] = ev.get("tool_name")
                compact["status"] = ev.get("status")
                rendered = ev.get("rendered_result")
                if isinstance(rendered, str):
                    compact["result_len"] = len(rendered)
            elif "error" in ev_type:
                compact["code"] = ev.get("code") or ev.get("error_code")
                compact["detail_key"] = ev.get("detail_key")
                compact["error"] = _sanitize_text(ev.get("error") or ev.get("message"), max_len=200) or None
            elif include_prompt and ev.get("content"):
                compact["content_preview"] = _sanitize_text(ev.get("content"), max_len=200)
            recent_events.append(compact)

        summary["history_event_counts"] = event_counts
        summary["recent_events"] = recent_events
        if meta.get("team_name"):
            summary["team_db"] = _inspect_team_db_ro(data_root, str(meta["team_name"]), tracker=tracker)

    trace_summary = _inspect_trace_sqlite_ro(data_root, target_session, tracker=tracker)
    if trace_summary is not None:
        summary["trace_summary"] = trace_summary

    window: tuple[float, float] | None = None
    if epochs:
        pad_before = max(5, min(int(window_sec), 600))
        window_start = min(epochs)
        if last_user_epoch is not None and (max(epochs) - window_start) > 600.0:
            window_start = last_user_epoch
        window = (window_start - pad_before, max(epochs) + 5.0)

    summary["logs"] = _search_logs(
        data_root,
        [target_session],
        window=window,
        max_lines=log_lines,
        tracker=tracker,
    )
    summary["environment_facts"] = _inspect_agent_env_facts(data_root, session_dir=session_dir, tracker=tracker)
    if tracker:
        warn = tracker.summary()
        if warn:
            summary["access_warnings"] = warn
    return summary


def _has_any_payload(output: dict[str, Any]) -> bool:
    if output.get("turns") or output.get("messages") or output.get("recent_events"):
        return True
    logs = output.get("logs") or {}
    if logs.get("matched_lines") or logs.get("window_anomalies"):
        return True
    if output.get("recent_workbench_sessions") or output.get("recent_agent_sessions"):
        for item in (output.get("recent_workbench_sessions") or []) + (output.get("recent_agent_sessions") or []):
            if item.get("app_id") or item.get("mode"):
                return True
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only diagnostic inspector for JiuwenSwarm sessions.")
    parser.add_argument("target", nargs="?", default="", help="workpal-diag string, wb_*, wbt_*, run_req_*, or web_* ID")
    parser.add_argument("--recent", type=int, default=0, help="List N most recent workbench and agent sessions")
    parser.add_argument("--scope", choices=("auto", "workbench", "agent"), default="auto")
    parser.add_argument("--data-dir", default=None, help="Override JIUWENSWARM_DATA_DIR")
    parser.add_argument("--log-lines", type=int, default=40, help="Max matching log lines to return")
    parser.add_argument("--window-sec", type=int, default=35, help="Seconds before turn start to collect upstream anomalies")
    parser.add_argument("--include-prompt", action="store_true", help="Include sanitized, truncated prompt previews")
    parser.add_argument("--json", action="store_true", help="Print compact JSON output")
    args = parser.parse_args(argv)

    data_root = _resolve_data_root(args.data_dir)
    tracker = _AccessTracker(data_root)
    if args.recent > 0 or not args.target.strip():
        limit = max(1, min(args.recent if args.recent > 0 else 5, 50))
        output = list_recent_sessions(data_root, limit=limit, tracker=tracker)
    else:
        query = parse_target_query(args.target)
        scope = args.scope if args.scope != "auto" else query["scope"]
        if scope == "workbench":
            output = _inspect_workbench(
                data_root,
                query,
                include_prompt=args.include_prompt,
                log_lines=args.log_lines,
                window_sec=args.window_sec,
                tracker=tracker,
            )
        elif scope == "agent":
            output = _inspect_agent_session(
                data_root,
                query,
                include_prompt=args.include_prompt,
                log_lines=args.log_lines,
                window_sec=args.window_sec,
                tracker=tracker,
            )
        else:
            wb = _inspect_workbench(
                data_root,
                query,
                include_prompt=args.include_prompt,
                log_lines=args.log_lines,
                window_sec=args.window_sec,
                tracker=tracker,
            )
            if wb["found_on_disk"] or wb["logs"]["matched_lines"]:
                output = wb
            else:
                output = _inspect_agent_session(
                    data_root,
                    query,
                    include_prompt=args.include_prompt,
                    log_lines=args.log_lines,
                    window_sec=args.window_sec,
                    tracker=tracker,
                )

    indent = None if args.json else 2
    print(json.dumps(output, ensure_ascii=False, indent=indent))
    if tracker.denied_paths and not _has_any_payload(output):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
