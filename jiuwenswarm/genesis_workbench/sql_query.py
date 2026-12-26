"""Ephemeral, read-only in-memory SQLite query engine over saved Workbench datasets.

Each invocation constructs an isolated ``:memory:`` SQLite database, projects only the
explicitly referenced ``ds_*`` datasets (using the exact same schema projection as
``datasets.inspect_dataset``), enforces C-level ``setlimit`` caps, read-only authorization,
and wall-clock timeout, persists results as a new immutable ``ds_*`` dataset, and immediately
closes the connection to free all memory.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
import sqlite3
import time
from typing import Any

from jiuwenswarm.genesis_workbench.datasets import (
    _trim_record_for_preview,
    load_dataset,
    project_dataset_sql_schema,
    resolve_field_path,
    save_dataset,
    sensitive_field,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

MAX_QUERY_TABLES = 8
MAX_QUERY_INPUT_ROWS = 50_000
MAX_QUERY_INPUT_BYTES = 20 * 1024 * 1024
MAX_QUERY_OUTPUT_ROWS = 10_000
MAX_QUERY_OUTPUT_BYTES = 4 * 1024 * 1024
MAX_PREVIEW_BYTES = 24 * 1024
MAX_SQL_LENGTH = 8_000
QUERY_TIMEOUT_SECONDS = 5.0

_SQLITE_INT64_MIN = -(1 << 63)
_SQLITE_INT64_MAX = (1 << 63) - 1

_ALIAS_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_LEADING_COMMENT_RE = re.compile(r"^(?:\s+|--[^\n]*(?:\n|$)|/\*[\s\S]*?\*/)+")
_ALLOWED_JSON_VTABLES = frozenset({"json_each", "json_tree"})
_BLOCKED_FUNCTIONS = frozenset({
    "load_extension",
    "randomblob",
    "zeroblob",
    "printf",
    "format",
    "unhex",
    "sqlite_log",
    "sqlite_version",
    "sqlite_source_id",
    "sqlite_compileoption_used",
    "sqlite_compileoption_get",
    "sqlite_offset",
})
_BLOCKED_FUNCTION_PREFIXES = ("sqlite_", "fts", "geopoly_", "rtree")


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _normalize_datasets_arg(datasets: dict[str, str] | list[str]) -> dict[str, str]:
    if isinstance(datasets, list):
        if not 1 <= len(datasets) <= MAX_QUERY_TABLES:
            raise WorkbenchError(400, "INVALID_QUERY_TABLES", f"请提供 1 至 {MAX_QUERY_TABLES} 份数据集")
        mapping: dict[str, str] = {}
        for idx, ds_id in enumerate(datasets, start=1):
            if not isinstance(ds_id, str) or not ds_id.strip():
                raise WorkbenchError(400, "INVALID_DATASET_ID", "数据集标识无效")
            mapping[f"t{idx}"] = ds_id.strip()
        return mapping
    if isinstance(datasets, dict):
        if not 1 <= len(datasets) <= MAX_QUERY_TABLES:
            raise WorkbenchError(400, "INVALID_QUERY_TABLES", f"请提供 1 至 {MAX_QUERY_TABLES} 份数据集")
        mapping = {}
        seen_lower: set[str] = set()
        for raw_alias, ds_id in datasets.items():
            alias = str(raw_alias or "").strip()
            if not _ALIAS_RE.fullmatch(alias) or alias.casefold().startswith("sqlite_"):
                raise WorkbenchError(
                    400,
                    "INVALID_TABLE_ALIAS",
                    f"表别名 '{alias}' 无效，请使用字母或下划线开头的英文标识符",
                )
            if alias.casefold() in seen_lower:
                raise WorkbenchError(400, "DUPLICATE_TABLE_ALIAS", f"表别名 '{alias}' 重复（不区分大小写）")
            if not isinstance(ds_id, str) or not ds_id.strip():
                raise WorkbenchError(400, "INVALID_DATASET_ID", "数据集标识无效")
            seen_lower.add(alias.casefold())
            mapping[alias] = ds_id.strip()
        return mapping
    raise WorkbenchError(400, "INVALID_QUERY_TABLES", "datasets 须为别名映射对象或数据集 ID 列表")


def _validate_select_sql(sql: str) -> str:
    if not isinstance(sql, str) or not sql.strip():
        raise WorkbenchError(400, "EMPTY_SQL", "请提供有效的只读 SELECT 查询语句")
    cleaned = sql.strip()
    if len(cleaned) > MAX_SQL_LENGTH:
        raise WorkbenchError(400, "SQL_TOO_LONG", f"SQL 语句不得超过 {MAX_SQL_LENGTH} 字符")
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].rstrip()
    if not cleaned:
        raise WorkbenchError(400, "EMPTY_SQL", "请提供有效的只读 SELECT 查询语句")
    stripped_head = _LEADING_COMMENT_RE.sub("", cleaned).lstrip()
    head_token = stripped_head.split(None, 1)[0].upper() if stripped_head else ""
    if head_token not in {"SELECT", "WITH"}:
        raise WorkbenchError(400, "READONLY_SQL_ONLY", "仅允许执行只读 SELECT / WITH 查询语句")
    return cleaned


def _to_sqlite_cell(value: Any) -> str | int | float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        if _SQLITE_INT64_MIN <= value <= _SQLITE_INT64_MAX:
            return value
        return str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _project_table_schema(
    metadata: dict[str, Any],
    records: list[dict[str, Any]],
) -> list[tuple[str, str | None, bool]]:
    """Return list of (sql_col_name, source_path_or_None_for_raw, is_top_level) via shared schema projection."""
    projected = project_dataset_sql_schema(metadata, records)
    specs: list[tuple[str, str | None, bool]] = [
        (str(item["sql_column"]), str(item["path"]), bool(item["is_top_level"]))
        for item in projected
    ]
    specs.append(("_raw_json", None, False))
    return specs


def _dataset_coverage_status(meta: dict[str, Any]) -> str:
    cov = meta.get("coverage")
    if isinstance(cov, dict) and isinstance(cov.get("status"), str):
        return cov["status"]
    if meta.get("source_kind") == "visible_table":
        ev = meta.get("page_evidence")
        if isinstance(ev, dict) and ev.get("total_rows", 0) > meta.get("total_records", 0):
            return "partial"
    return "unknown"


def _propagate_query_coverage(loaded_metas: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not loaded_metas:
        return None
    # Pick the largest dataset as primary fact table (so {"dict": 5, "apps": 399} tracks 399, not 5).
    primary = max(loaded_metas, key=lambda m: (int(m.get("total_records") or 0), int(m.get("pages_fetched") or 0)))
    statuses = [_dataset_coverage_status(m) for m in loaded_metas]
    any_partial = any(s == "partial" for s in statuses)
    primary_cov = primary.get("coverage") if isinstance(primary.get("coverage"), dict) else None
    primary_status = _dataset_coverage_status(primary)

    if primary_cov:
        status = "partial" if any_partial else "unknown"
        out: dict[str, Any] = {
            "status": status,
            "captured_pages": int(primary_cov.get("captured_pages") or primary.get("pages_fetched") or 1),
            "captured_rows": int(primary_cov.get("captured_rows") or primary.get("total_records") or 0),
        }
        if isinstance(primary_cov.get("channel"), str):
            out["channel"] = primary_cov["channel"]
        if isinstance(primary_cov.get("expected_rows"), int):
            out["expected_rows"] = primary_cov["expected_rows"]
        if any_partial:
            out["reason"] = "参与关联计算的部分上游数据集仅覆盖部分页面"
        elif primary_status == "complete":
            out["reason"] = "来源快照覆盖已核对，SQL 输出范围仍需单独核验"
        elif isinstance(primary_cov.get("reason"), str) and primary_cov["reason"]:
            out["reason"] = primary_cov["reason"]
        return out

    if any_partial:
        return {
            "status": "partial",
            "captured_pages": int(primary.get("pages_fetched") or 1),
            "captured_rows": int(primary.get("total_records") or 0),
            "reason": "参与关联计算的部分上游数据集仅覆盖部分页面",
        }
    return None


def _apply_sqlite_limits(conn: sqlite3.Connection) -> None:
    limit_specs = (
        ("SQLITE_LIMIT_LENGTH", 1_048_576),
        ("SQLITE_LIMIT_SQL_LENGTH", MAX_SQL_LENGTH),
        ("SQLITE_LIMIT_EXPR_DEPTH", 64),
        ("SQLITE_LIMIT_COMPOUND_SELECT", 16),
        ("SQLITE_LIMIT_LIKE_PATTERN_LENGTH", 256),
        ("SQLITE_LIMIT_FUNCTION_ARG", 32),
        ("SQLITE_LIMIT_ATTACHED", 0),
        ("SQLITE_LIMIT_WORKER_THREADS", 0),
    )
    for attr, val in limit_specs:
        code = getattr(sqlite3, attr, None)
        if code is not None:
            conn.setlimit(code, val)


def _bound_preview_rows(rows: list[dict[str, Any]], limit: int) -> tuple[list[dict[str, Any]], bool]:
    preview: list[dict[str, Any]] = []
    used_bytes = 2
    for idx, row in enumerate(rows[:limit]):
        trimmed = _trim_record_for_preview(row)
        encoded = len(json.dumps(trimmed, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if preview and (used_bytes + encoded + 1) > MAX_PREVIEW_BYTES:
            return preview, True
        preview.append(trimmed)
        used_bytes += encoded + 1
    return preview, len(rows) > len(preview)


_PII_DIGITS_RE = re.compile(r"\d{11,}")
_PII_EMAIL_RE = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
_PII_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-+/=]{24,}$")
_SQL_IDENT_TOKEN_RE = re.compile(r'"([^"]{1,120})"|\b([A-Za-z_][A-Za-z0-9_]{0,119})\b')


def _is_safe_diagnostic_sample(text: str) -> bool:
    """Reject raw values that resemble phones, ID cards, emails, or opaque tokens."""
    stripped = text.strip()
    if not stripped or len(stripped) > 40:
        return False
    if _PII_DIGITS_RE.search(stripped):
        return False
    if _PII_EMAIL_RE.search(stripped):
        return False
    if _PII_TOKEN_RE.fullmatch(stripped) and not stripped.isalpha():
        return False
    return True


def _describe_value_shape(text: str) -> str:
    """Describe a string's structural shape without exposing raw PII characters."""
    stripped = text.strip()
    has_pad = text != stripped
    n = len(stripped)
    if not stripped:
        kind = "empty"
    elif stripped.isdigit():
        kind = f"digits({n})"
    elif stripped.isascii() and stripped.isalnum():
        kind = f"alnum({n})"
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?", stripped):
        kind = f"datetime({n})" if n > 10 else "date(10)"
    else:
        kind = f"text({n})"
    return f"{kind}+space" if has_pad else kind


def _build_empty_result_hint(
    loaded: list[tuple[str, dict[str, Any], list[dict[str, Any]]]],
    clean_sql: str,
    table_col_specs: dict[str, list[tuple[str, str | None, bool]]],
) -> dict[str, Any] | None:
    """Produce a desensitized diagnostic hint when a multi-table SQL query returns 0 rows."""
    if len(loaded) < 2:
        return None
    input_counts = {alias: len(recs) for alias, _, recs in loaded}
    empty_tables = [alias for alias, count in input_counts.items() if count == 0]
    if empty_tables:
        return {
            "reason": "empty_input_table",
            "empty_tables": empty_tables,
            "input_row_counts": input_counts,
            "suggestion": (
                "部分输入数据集为空，导致关联查询返回 0 行。"
                "请核对上游采集条件，或改用 LEFT JOIN 保留非空主表记录。"
            ),
        }

    sql_tokens_lower: set[str] = set()
    for q_match, bare_match in _SQL_IDENT_TOKEN_RE.findall(clean_sql):
        tok = (q_match or bare_match).strip().casefold()
        if tok:
            sql_tokens_lower.add(tok)

    column_profiles: dict[str, dict[str, Any]] = {}
    for alias, _meta, recs in loaded:
        specs = [
            spec for spec in table_col_specs.get(alias, ())
            if spec[0] != "_raw_json" and not sensitive_field(spec[0])
        ]
        referenced = [spec for spec in specs if spec[0].casefold() in sql_tokens_lower]
        chosen_specs = referenced[:4] if referenced else specs[:3]
        if not chosen_specs:
            continue
        alias_profile: dict[str, Any] = {}
        sample_rows = recs[:50]
        for col_name, path, is_top in chosen_specs:
            types_seen: set[str] = set()
            non_null = 0
            has_pad = False
            safe_samples: list[Any] = []
            seen_samples: set[str] = set()
            shapes: list[str] = []
            seen_shapes: set[str] = set()
            for row in sample_rows:
                if path is None:
                    continue
                if is_top:
                    raw_val = row.get(path)
                else:
                    _, raw_val = resolve_field_path(row, path)
                cell = _to_sqlite_cell(raw_val)
                if cell is None:
                    types_seen.add("null")
                    continue
                non_null += 1
                if isinstance(cell, int):
                    types_seen.add("int")
                    key = f"i:{cell}"
                    if len(safe_samples) < 3 and key not in seen_samples:
                        if _is_safe_diagnostic_sample(str(cell)):
                            seen_samples.add(key)
                            safe_samples.append(cell)
                        else:
                            shp = _describe_value_shape(str(cell))
                            if shp not in seen_shapes and len(shapes) < 3:
                                seen_shapes.add(shp)
                                shapes.append(shp)
                elif isinstance(cell, float):
                    types_seen.add("float")
                    key = f"f:{cell}"
                    if len(safe_samples) < 3 and key not in seen_samples:
                        seen_samples.add(key)
                        safe_samples.append(cell)
                else:
                    types_seen.add("str")
                    s_val = str(cell)
                    if s_val != s_val.strip():
                        has_pad = True
                    if _is_safe_diagnostic_sample(s_val):
                        if len(safe_samples) < 3 and s_val not in seen_samples:
                            seen_samples.add(s_val)
                            safe_samples.append(s_val)
                    else:
                        shp = _describe_value_shape(s_val)
                        if shp not in seen_shapes and len(shapes) < 3:
                            seen_shapes.add(shp)
                            shapes.append(shp)
            entry: dict[str, Any] = {
                "types": sorted(types_seen),
                "non_null_in_sample": non_null,
            }
            if has_pad:
                entry["has_whitespace_padding"] = True
            if safe_samples:
                entry["samples"] = safe_samples
            if shapes:
                entry["shapes"] = shapes
            alias_profile[col_name] = entry
        if alias_profile:
            column_profiles[alias] = alias_profile

    return {
        "reason": "zero_rows_on_non_empty_inputs",
        "input_row_counts": input_counts,
        "column_profiles": column_profiles,
        "suggestion": (
            "多表查询返回 0 行，但各输入表均有数据。常见原因为关联键存在前后空格、前缀/日期格式差异、"
            "文本与数字类型不一致或 WHERE 条件过严。请核对 column_profiles，必要时使用 TRIM()/CAST()/REPLACE()/SUBSTR() "
            "或改用 LEFT JOIN 后重新查询。"
        ),
    }


def query_datasets(
    session_dir: Path,
    datasets: dict[str, str] | list[str],
    sql: str,
    name: str,
    *,
    save_as_dataset: bool = True,
    preview_limit: int = 50,
) -> dict[str, Any]:
    """Run a single read-only SQL query across saved datasets in an ephemeral in-memory SQLite DB."""
    if type(preview_limit) is not int or not 1 <= preview_limit <= 100:
        raise WorkbenchError(400, "INVALID_PREVIEW_LIMIT", "preview_limit 须为 1 至 100 的整数")
    alias_map = _normalize_datasets_arg(datasets)
    clean_sql = _validate_select_sql(sql)

    loaded: list[tuple[str, dict[str, Any], list[dict[str, Any]]]] = []
    total_input_rows = 0
    total_input_bytes = 0
    for alias, ds_id in alias_map.items():
        meta, recs = load_dataset(session_dir, ds_id)
        total_input_rows += len(recs)
        raw_size = meta.get("storage_bytes") or len(json.dumps(recs, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        total_input_bytes += raw_size
        if total_input_rows > MAX_QUERY_INPUT_ROWS or total_input_bytes > MAX_QUERY_INPUT_BYTES:
            raise WorkbenchError(
                413,
                "QUERY_INPUT_TOO_LARGE",
                f"单次 SQL 查询输入数据超出上限（最多 {MAX_QUERY_INPUT_ROWS} 行或 20 MiB）",
            )
        loaded.append((alias, meta, recs))

    conn = sqlite3.connect(":memory:")
    try:
        tables_info: dict[str, list[str]] = {}
        table_col_specs: dict[str, list[tuple[str, str | None, bool]]] = {}
        allowed_tables_lower: set[str] = set()

        for alias, meta, recs in loaded:
            col_specs = _project_table_schema(meta, recs)
            col_names = [spec[0] for spec in col_specs]
            tables_info[alias] = col_names
            table_col_specs[alias] = col_specs
            allowed_tables_lower.add(alias.casefold())

            col_defs = ", ".join(f"{_quote_ident(col)}" for col in col_names)
            conn.execute(f"CREATE TABLE {_quote_ident(alias)} ({col_defs})")
            if recs:
                placeholders = ", ".join("?" for _ in col_names)
                insert_sql = f"INSERT INTO {_quote_ident(alias)} VALUES ({placeholders})"
                batch: list[tuple[Any, ...]] = []
                for row in recs:
                    values: list[Any] = []
                    for _col_name, path, is_top in col_specs:
                        if path is None:
                            values.append(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
                        elif is_top:
                            values.append(_to_sqlite_cell(row.get(path)))
                        else:
                            _, resolved = resolve_field_path(row, path)
                            values.append(_to_sqlite_cell(resolved))
                    batch.append(tuple(values))
                    if len(batch) == 500:
                        conn.executemany(insert_sql, batch)
                        batch.clear()
                if batch:
                    conn.executemany(insert_sql, batch)
        conn.commit()

        # Apply C-level SQLite resource limits, read-only authorizer, and timeout BEFORE executing user SQL.
        _apply_sqlite_limits(conn)

        def _readonly_authorizer(
            action_code: int,
            arg1: str | None,
            arg2: str | None,
            dbname: str | None,
            source: str | None,
        ) -> int:
            _ = source
            if action_code == sqlite3.SQLITE_SELECT:
                return sqlite3.SQLITE_OK
            if action_code == sqlite3.SQLITE_READ:
                if dbname not in (None, "", "main"):
                    return sqlite3.SQLITE_DENY
                if not arg1:
                    return sqlite3.SQLITE_DENY
                low_tbl = arg1.casefold()
                if low_tbl.startswith("sqlite_"):
                    return sqlite3.SQLITE_DENY
                if low_tbl in allowed_tables_lower or low_tbl in _ALLOWED_JSON_VTABLES:
                    return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY
            if action_code == sqlite3.SQLITE_FUNCTION:
                fn = str(arg2 or "").casefold()
                if not fn or fn in _BLOCKED_FUNCTIONS or fn.startswith(_BLOCKED_FUNCTION_PREFIXES):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        deadline = time.monotonic() + QUERY_TIMEOUT_SECONDS

        def _progress_handler() -> int:
            return 1 if time.monotonic() > deadline else 0

        conn.set_authorizer(_readonly_authorizer)
        conn.set_progress_handler(_progress_handler, 10_000)

        try:
            cursor = conn.execute(clean_sql)
            raw_rows = []
            result_bytes = 0
            for item in cursor:
                result_bytes += sum(len(value.encode("utf-8")) if isinstance(value, str)
                                    else len(value) if isinstance(value, bytes) else 1 for value in item)
                if result_bytes > MAX_QUERY_OUTPUT_BYTES:
                    raise WorkbenchError(413, "SQL_RESULT_TOO_LARGE", "查询结果超过 4 MiB，请先做聚合")
                raw_rows.append(item)
                if len(raw_rows) > MAX_QUERY_OUTPUT_ROWS:
                    break
            description = cursor.description or ()
        except sqlite3.OperationalError as exc:
            msg = str(exc)
            low = msg.lower()
            if "interrupted" in low:
                raise WorkbenchError(408, "SQL_QUERY_TIMEOUT", "SQL 查询执行超时（上限 5 秒），请简化关联或添加过滤条件") from exc
            if "not authorized" in low or "is prohibited" in low:
                raise WorkbenchError(403, "SQL_NOT_AUTHORIZED", "查询包含被安全策略禁止的操作，仅允许只读 SELECT 查询") from exc
            if "string or blob too big" in low or "too many" in low or "expression tree is too large" in low:
                raise WorkbenchError(400, "SQL_LIMIT_EXCEEDED", f"SQL 查询触发安全资源上限：{msg}") from exc
            raise WorkbenchError(400, "SQL_EXECUTION_ERROR", f"SQL 执行失败：{msg}") from exc
        except sqlite3.DatabaseError as exc:
            msg = str(exc)
            low = msg.lower()
            if "not authorized" in low or "is prohibited" in low:
                raise WorkbenchError(403, "SQL_NOT_AUTHORIZED", "查询包含被安全策略禁止的操作，仅允许只读 SELECT 查询") from exc
            if "string or blob too big" in low:
                raise WorkbenchError(400, "SQL_LIMIT_EXCEEDED", f"SQL 查询触发安全资源上限：{msg}") from exc
            raise WorkbenchError(400, "SQL_EXECUTION_ERROR", f"SQL 语法或执行错误：{msg}") from exc
        except sqlite3.ProgrammingError as exc:
            raise WorkbenchError(400, "SQL_EXECUTION_ERROR", f"SQL 语句无效（仅支持单条只读 SELECT）：{exc}") from exc
        finally:
            conn.set_progress_handler(None, 0)
            conn.set_authorizer(None)

        if len(raw_rows) > MAX_QUERY_OUTPUT_ROWS:
            raise WorkbenchError(
                400,
                "SQL_RESULT_TOO_LARGE",
                f"查询结果超过 {MAX_QUERY_OUTPUT_ROWS} 行，请使用 GROUP BY 聚合或添加 LIMIT",
            )

        out_cols: list[str] = []
        seen_out: set[str] = set()
        for idx, desc in enumerate(description):
            base = str(desc[0] or f"col_{idx + 1}").strip()[:120] or f"col_{idx + 1}"
            col = base
            suffix = 2
            while col in seen_out:
                col = f"{base}_{suffix}"
                suffix += 1
            seen_out.add(col)
            out_cols.append(col)

        result_records: list[dict[str, Any]] = []
        for tup in raw_rows:
            rec: dict[str, Any] = {}
            for col, val in zip(out_cols, tup):
                if isinstance(val, bytes):
                    rec[col] = val.decode("utf-8", errors="replace")
                elif isinstance(val, float) and not math.isfinite(val):
                    rec[col] = None
                else:
                    rec[col] = val
            result_records.append(rec)
    finally:
        # Always close immediately so ephemeral in-memory pages are released back to the OS.
        conn.close()

    serialized_out = json.dumps(result_records, ensure_ascii=False, separators=(",", ":"))
    if len(serialized_out.encode("utf-8")) > MAX_QUERY_OUTPUT_BYTES:
        raise WorkbenchError(
            413,
            "SQL_RESULT_TOO_LARGE",
            "SQL 查询结果体积超过 4 MiB，请只选择必要列（避免 SELECT * 或 _raw_json）并先聚合",
        )

    unique_input_ids = tuple(dict.fromkeys(alias_map.values()))
    primary_meta = max(
        (meta for _, meta, _ in loaded),
        key=lambda m: (int(m.get("total_records") or 0), int(m.get("pages_fetched") or 0)),
    )
    propagated_cov = _propagate_query_coverage([meta for _, meta, _ in loaded])
    digests = {meta["dataset_id"]: meta.get("records_sha256") for _, meta, _ in loaded}

    saved_meta: dict[str, Any] | None = None
    if save_as_dataset:
        saved_meta, _, _ = save_dataset(
            session_dir,
            serialized_out,
            name=name or "SQL 查询结果",
            source_app_id=primary_meta["source_app_id"],
            source_url=primary_meta["source_url"],
            pages_fetched=primary_meta["pages_fetched"],
            source_kind="sql_query",
            input_dataset_ids=unique_input_ids,
            query_meta={"tables": alias_map, "sql_preview": clean_sql[:400]},
            coverage=propagated_cov,
            derivation={
                "version": 1, "definition": {"tables": alias_map, "sql": clean_sql},
                "input_digests": [digests[dataset_id] for dataset_id in unique_input_ids],
                "status": "unverified",
            },
        )

    preview, truncated_preview = _bound_preview_rows(result_records, preview_limit)
    empty_hint = (
        _build_empty_result_hint(loaded, clean_sql, table_col_specs)
        if not result_records
        else None
    )
    return {
        **(saved_meta if saved_meta else {"name": name}),
        "source_kind": "sql_query",
        "columns": out_cols,
        "total_records": len(result_records),
        "preview_rows": preview,
        "truncated_preview": truncated_preview,
        "tables_loaded": tables_info,
        **({"empty_result_hint": empty_hint} if empty_hint is not None else {}),
    }
