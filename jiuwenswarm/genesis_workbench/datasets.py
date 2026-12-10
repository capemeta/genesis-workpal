"""Named, immutable datasets for the local Workbench session tools."""

from __future__ import annotations

import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.models import utc_now_iso

_DATASET_ID = re.compile(r"ds_[0-9a-f]{32}")
_CAMEL_CASE_BOUNDARY = re.compile(r"([a-z0-9])([A-Z])")
_SECRET_FIELD = re.compile(
    r"(?<![a-z0-9])(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|"
    r"authorization|cookies?|credentials?|pin|cvv|passcode)(?![a-z0-9])|密码|口令",
    re.IGNORECASE,
)
_MAX_RECORDS = 10_000
_MAX_BYTES = 4 * 1024 * 1024
_MAX_METADATA_BYTES = 16 * 1024
MAX_COMBINE_INPUTS = 64
VALID_SOURCE_KINDS = frozenset({
    "provided_records",
    "visible_table",
    "api_capture",
    "vision_extract",
    "exported_file",
    "reconciliation",
    "aggregation",
    "sql_query",
    "combined",
})
_VALID_COVERAGE_STATUSES = frozenset({"complete", "partial", "unknown"})
_VALID_COVERAGE_CHANNELS = frozenset({
    "api_capture",
    "url_pagination",
    "ui_pagination",
    "visible_table",
    "exported_file",
    "vision_extract",
})
_VALID_AGGREGATION_METRICS = frozenset({"count", "sum", "avg", "min", "max"})
_VALID_TIME_BUCKETS = frozenset({"day", "week", "month", "quarter"})


def _dataset_root(session_dir: Path) -> Path:
    try:
        root = session_dir.resolve() / "work" / "datasets"
        if root.resolve() != root:
            raise ValueError("Unexpected dataset root")
    except (OSError, ValueError, RuntimeError) as exc:
        raise WorkbenchError(403, "DATASET_PATH_NOT_ALLOWED", "数据集目录路径无效") from exc
    return root


def _redact_credentials(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _redact_credentials(item)
            for key, item in value.items()
            if not _SECRET_FIELD.search(_CAMEL_CASE_BOUNDARY.sub(r"\1_\2", key))
        }
    if isinstance(value, list):
        return [_redact_credentials(item) for item in value]
    return value


def _read_json(path: Path, max_bytes: int) -> Any:
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("Invalid dataset file path")
    with path.open("rb") as stream:
        content = stream.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise ValueError("Oversized dataset file")
    return json.loads(content)


def _read_metadata(directory: Path) -> dict[str, Any]:
    metadata = _read_json(directory / "metadata.json", _MAX_METADATA_BYTES)
    if not isinstance(metadata, dict) or metadata.get("dataset_id") != directory.name:
        raise ValueError("Invalid dataset metadata")
    # Only return schema fields from disk to the model.
    text_fields = ("dataset_id", "name", "source_app_id", "source_url", "created_at")
    int_fields = ("pages_fetched", "total_records")
    if any(not isinstance(metadata.get(key), str) for key in text_fields):
        raise ValueError("Invalid dataset metadata")
    if any(type(metadata.get(key)) is not int or metadata[key] < 0 for key in int_fields):
        raise ValueError("Invalid dataset counts")
    summary = {key: metadata[key] for key in (*text_fields, *int_fields)}
    source_kind = metadata.get("source_kind", "provided_records")
    input_ids = metadata.get("input_dataset_ids", [])
    if source_kind not in VALID_SOURCE_KINDS or not isinstance(input_ids, list):
        raise ValueError("Invalid dataset provenance")
    if len(input_ids) > MAX_COMBINE_INPUTS or any(not isinstance(item, str) or not _DATASET_ID.fullmatch(item) for item in input_ids):
        raise ValueError("Invalid input dataset IDs")
    columns = metadata.get("columns", [])
    if not isinstance(columns, list) or len(columns) > 40 or any(not isinstance(key, str) or len(key) > 120 for key in columns):
        raise ValueError("Invalid dataset columns")
    summary.update(source_kind=source_kind, input_dataset_ids=input_ids, columns=columns)
    fingerprint = metadata.get("page_fingerprint")
    if source_kind == "visible_table" and isinstance(fingerprint, str) and re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        summary["page_fingerprint"] = fingerprint
    source_tab_id = metadata.get("source_tab_id")
    if source_kind in {"visible_table", "api_capture", "vision_extract"} and isinstance(source_tab_id, str) and re.fullmatch(r"tab_[a-f0-9]{32}", source_tab_id):
        summary["source_tab_id"] = source_tab_id
    evidence = _page_evidence(metadata.get("page_evidence"))
    if source_kind == "visible_table" and evidence:
        summary["page_evidence"] = evidence
    coverage = _normalize_coverage(metadata.get("coverage"), fallback_pages=summary["pages_fetched"], fallback_rows=summary["total_records"])
    if coverage is not None:
        summary["coverage"] = coverage
    if source_kind == "reconciliation":
        join_fields = metadata.get("join_fields")
        cardinality = metadata.get("cardinality")
        if (not isinstance(join_fields, list) or len(join_fields) != 2
                or any(not isinstance(key, str) or not key or len(key) > 120 for key in join_fields)
                or cardinality not in ("one_to_one", "many_to_one")):
            raise ValueError("Invalid reconciliation metadata")
        summary.update(join_fields=join_fields, cardinality=cardinality)
    if source_kind == "aggregation":
        analysis = metadata.get("aggregation")
        if not isinstance(analysis, dict) or len(input_ids) != 1:
            raise ValueError("Invalid aggregation provenance")
        unit = analysis.get("unit")
        date_column = analysis.get("date_column")
        group_column = analysis.get("group_column")
        row_count = analysis.get("row_count")
        excluded_count = analysis.get("excluded_count")
        metric = analysis.get("metric", "count")
        value_column = analysis.get("value_column")
        if (
            (unit is not None and unit not in _VALID_TIME_BUCKETS)
            or bool(unit) != bool(date_column)
            or metric not in _VALID_AGGREGATION_METRICS
            or (metric != "count" and not (isinstance(value_column, str) and value_column and len(value_column) <= 120))
            or any(value is not None and (not isinstance(value, str) or len(value) > 120)
                   for value in (date_column, group_column, value_column))
            or type(row_count) is not int
            or type(excluded_count) is not int
            or not 0 <= excluded_count <= row_count <= _MAX_RECORDS
        ):
            raise ValueError("Invalid aggregation metadata")
        agg_summary: dict[str, Any] = {
            "unit": unit,
            "date_column": date_column,
            "group_column": group_column,
            "row_count": row_count,
            "excluded_count": excluded_count,
        }
        if metric != "count" or value_column is not None:
            agg_summary["metric"] = metric
            agg_summary["value_column"] = value_column
        summary["aggregation"] = agg_summary
    if source_kind == "sql_query":
        qmeta = metadata.get("query_meta")
        if isinstance(qmeta, dict):
            tables = qmeta.get("tables")
            sql_preview = qmeta.get("sql_preview")
            clean_qmeta: dict[str, Any] = {}
            if isinstance(tables, dict) and all(
                isinstance(k, str) and isinstance(v, str) and _DATASET_ID.fullmatch(v)
                for k, v in tables.items()
            ):
                clean_qmeta["tables"] = dict(tables)
            if isinstance(sql_preview, str) and sql_preview.strip():
                clean_qmeta["sql_preview"] = sql_preview.strip()[:400]
            if clean_qmeta:
                summary["query_meta"] = clean_qmeta
    return summary


def _normalize_coverage(
    value: Any,
    *,
    fallback_pages: int,
    fallback_rows: int,
) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    status = value.get("status")
    if status not in _VALID_COVERAGE_STATUSES:
        return None
    captured_pages = value.get("captured_pages", fallback_pages)
    captured_rows = value.get("captured_rows", fallback_rows)
    if type(captured_pages) is not int or captured_pages < 0 or type(captured_rows) is not int or captured_rows < 0:
        return None
    normalized: dict[str, Any] = {
        "status": status,
        "captured_pages": captured_pages,
        "captured_rows": captured_rows,
    }
    channel = value.get("channel")
    if isinstance(channel, str) and channel in _VALID_COVERAGE_CHANNELS:
        normalized["channel"] = channel
    expected_rows = value.get("expected_rows")
    if type(expected_rows) is int and expected_rows >= 0:
        normalized["expected_rows"] = expected_rows
    reason = value.get("reason")
    if isinstance(reason, str) and reason.strip():
        normalized["reason"] = reason.strip()[:240]
    return normalized


def _page_evidence(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    page, total_pages, total_rows, scope = (value.get(key) for key in ("page", "total_pages", "total_rows", "scope"))
    if (
        any(type(item) is not int for item in (page, total_pages, total_rows))
        or not 1 <= page <= total_pages or total_rows < 0
        or not isinstance(scope, str) or not re.fullmatch(r"[0-9a-f]{64}", scope)
    ):
        return None
    result: dict[str, Any] = {"page": page, "total_pages": total_pages, "total_rows": total_rows, "scope": scope}
    pagination_mode = value.get("pagination_mode")
    if pagination_mode in {"url", "ui"}:
        result["pagination_mode"] = pagination_mode
    return result


def save_dataset(
    session_dir: Path,
    records_json: str,
    *,
    name: str,
    source_app_id: str,
    source_url: str,
    pages_fetched: int,
    source_kind: str = "provided_records",
    input_dataset_ids: tuple[str, ...] = (),
    join_fields: tuple[str, ...] = (),
    cardinality: str = "",
    aggregation: dict[str, Any] | None = None,
    query_meta: dict[str, Any] | None = None,
    page_fingerprint: str | None = None,
    source_tab_id: str | None = None,
    page_evidence: dict[str, Any] | None = None,
    verified_coverage: bool = False,
    coverage: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], Path, list[dict[str, Any]]]:
    """Publish the records and their metadata together within one session."""
    try:
        if len(records_json.encode("utf-8")) > _MAX_BYTES:
            raise WorkbenchError(413, "DATASET_TOO_LARGE", "单个数据集不得超过 4 MiB")
        parsed = json.loads(records_json)
        if isinstance(parsed, dict):
            parsed = [parsed]
        if not isinstance(parsed, list) or any(not isinstance(row, dict) for row in parsed):
            raise ValueError("Expected a JSON object or an array of objects")
        if len(parsed) > _MAX_RECORDS:
            raise WorkbenchError(413, "DATASET_TOO_LARGE", "单个数据集最多保存 10000 条记录")
        records = _redact_credentials(parsed)
        content = json.dumps(records, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise WorkbenchError(400, "INVALID_DATASET_RECORDS", "数据集必须是有效的 JSON 对象或对象数组") from exc
    if len(content) > _MAX_BYTES:
        raise WorkbenchError(413, "DATASET_TOO_LARGE", "单个数据集不得超过 4 MiB")
    if pages_fetched < 1:
        raise WorkbenchError(400, "INVALID_DATASET_PAGES", "采集页数必须大于零")

    root = _dataset_root(session_dir)
    root.mkdir(parents=True, exist_ok=True)
    dataset_id = f"ds_{uuid4().hex}"
    directory = root / dataset_id
    metadata = {
        "dataset_id": dataset_id,
        "name": name.strip()[:100] or f"数据集 {dataset_id[-8:]}",
        "source_app_id": source_app_id[:120],
        "source_url": source_url[:240],
        "pages_fetched": pages_fetched,
        "total_records": len(records),
        "created_at": utc_now_iso(),
        "source_kind": source_kind,
        "input_dataset_ids": list(input_dataset_ids),
        "columns": list(dict.fromkeys(key for row in records[:20] for key in row if len(key) <= 120))[:40],
    }
    if join_fields:
        metadata.update(join_fields=list(join_fields), cardinality=cardinality)
    if aggregation is not None:
        metadata["aggregation"] = aggregation
    if query_meta is not None and source_kind == "sql_query":
        metadata["query_meta"] = query_meta
    if source_kind == "visible_table" and page_fingerprint and re.fullmatch(r"[0-9a-f]{64}", page_fingerprint):
        metadata["page_fingerprint"] = page_fingerprint
    if source_kind in {"visible_table", "api_capture", "vision_extract"} and source_tab_id and re.fullmatch(r"tab_[a-f0-9]{32}", source_tab_id):
        metadata["source_tab_id"] = source_tab_id
    evidence = _page_evidence(page_evidence)
    if source_kind == "visible_table" and evidence and evidence["total_rows"] >= len(records):
        metadata["page_evidence"] = evidence
    normalized_coverage = _normalize_coverage(coverage, fallback_pages=pages_fetched, fallback_rows=len(records))
    if normalized_coverage is not None:
        metadata["coverage"] = normalized_coverage
    elif source_kind == "combined" and verified_coverage:
        metadata["coverage"] = {"status": "complete", "captured_pages": pages_fetched, "captured_rows": len(records)}
    with TemporaryDirectory(prefix=".pending-", dir=root) as stage:
        staged = Path(stage) / dataset_id
        staged.mkdir(mode=0o700)
        (staged / "records.json").write_bytes(content)
        (staged / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
        staged.rename(directory)

    # Avoid echoing unusually large rows in the model context.
    sample = records[:3]
    while sample and len(json.dumps(sample, ensure_ascii=False)) > 2000:
        sample.pop()
    return metadata, directory / "records.json", sample


def list_datasets(session_dir: Path, *, query: str = "") -> list[dict[str, Any]]:
    """Return recent matching summaries without reading the records."""
    root = _dataset_root(session_dir)
    if not root.is_dir():
        return []
    needle = query.strip().casefold()
    matches = []
    for directory in root.iterdir():
        if not _DATASET_ID.fullmatch(directory.name):
            continue
        try:
            metadata = _read_metadata(directory)
        except (OSError, ValueError, RuntimeError):
            continue
        if needle in str(metadata.get("name", "")).casefold():
            matches.append(metadata)
    matches.sort(key=lambda item: (str(item.get("created_at", "")), item["dataset_id"]), reverse=True)
    return matches[:10]


def load_dataset(session_dir: Path, dataset_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Read a committed dataset belonging to the current Workbench session."""
    if not _DATASET_ID.fullmatch(dataset_id):
        raise WorkbenchError(400, "INVALID_DATASET_ID", "数据集标识无效")
    directory = _dataset_root(session_dir) / dataset_id
    try:
        metadata = _read_metadata(directory)
        records = _read_json(directory / "records.json", _MAX_BYTES)
        if not isinstance(records, list) or len(records) != metadata.get("total_records"):
            raise ValueError("Invalid dataset records")
        if any(not isinstance(row, dict) for row in records):
            raise ValueError("Invalid dataset records")
    except (OSError, ValueError, RuntimeError) as exc:
        raise WorkbenchError(404, "DATASET_UNAVAILABLE", "当前工作台会话没有此数据集，或数据集已损坏") from exc
    return metadata, records


def _verify_pagination(sources: list[dict[str, Any]]) -> None:
    if any(not item.get("source_tab_id") or "page_evidence" not in item for item in sources):
        raise WorkbenchError(409, "PAGINATION_EVIDENCE_MISSING", "仍有数据批次缺少浏览器确认的页码、总页数和总行数。")
    evidence = [item["page_evidence"] for item in sources]
    scopes = {
        (item["source_tab_id"], item["page_evidence"]["scope"], item["page_evidence"]["total_pages"],
         item["page_evidence"]["total_rows"])
        for item in sources
    }
    if len(scopes) != 1:
        raise WorkbenchError(409, "PAGINATION_SCOPE_MISMATCH", "数据批次不属于同一标签、查询范围或页面总量。")
    pages = sorted(item["page"] for item in evidence)
    total_pages = evidence[0]["total_pages"]
    total_rows = evidence[0]["total_rows"]
    if len(pages) != total_pages or any(index != page for index, page in enumerate(pages, start=1)):
        raise WorkbenchError(409, "PAGINATION_INCOMPLETE", f"已核对页码 {pages}，页面显示共 {total_pages} 页。")
    if sum(item["total_records"] for item in sources) != total_rows:
        raise WorkbenchError(409, "PAGINATION_ROW_COUNT_MISMATCH", f"采集行数与页面显示的 {total_rows} 条记录不符。")


def combine_datasets(
    session_dir: Path, dataset_ids: list[str], *, name: str, verify_pagination: bool = False,
) -> dict[str, Any]:
    """Append whole datasets with the same columns, preserving the order and input IDs."""
    minimum = 1 if verify_pagination else 2
    if not minimum <= len(dataset_ids) <= MAX_COMBINE_INPUTS or len(set(dataset_ids)) != len(dataset_ids):
        raise WorkbenchError(400, "INVALID_COMBINE_INPUTS", f"请选择 {minimum} 至 {MAX_COMBINE_INPUTS} 份不同的数据集")
    # Intermediate combined datasets are exact concatenations. Reusing one of
    # their inputs as a separate source would count the same saved rows twice.
    root = _dataset_root(session_dir)
    stack = list(dataset_ids)
    seen: set[str] = set()
    seen_pages: set[tuple[str, str]] = set()
    source_metadata: dict[str, dict[str, Any]] = {}
    while stack:
        dataset_id = stack.pop()
        if dataset_id in seen:
            raise WorkbenchError(400, "DATASET_INPUTS_OVERLAP", "所选数据集包含重复的来源批次")
        if not _DATASET_ID.fullmatch(dataset_id):
            raise WorkbenchError(400, "INVALID_DATASET_ID", "数据集标识无效")
        seen.add(dataset_id)
        try:
            metadata = _read_metadata(root / dataset_id)
        except (OSError, ValueError, RuntimeError) as exc:
            raise WorkbenchError(404, "DATASET_UNAVAILABLE", "当前工作台会话没有此数据集，或数据集已损坏") from exc
        source_metadata[dataset_id] = metadata
        if metadata["source_kind"] == "combined":
            stack.extend(metadata["input_dataset_ids"])
        fingerprint = metadata.get("page_fingerprint")
        if fingerprint:
            page_key = (metadata["source_app_id"], fingerprint)
            if page_key in seen_pages:
                raise WorkbenchError(400, "DATASET_PAGE_REPEATED", "采集到相同页面和记录，请确认翻页成功后再合并")
            seen_pages.add(page_key)
    records: list[dict[str, Any]] = []
    sources = set()
    columns = None
    pages = 0
    if verify_pagination:
        _verify_pagination([source_metadata[dataset_id] for dataset_id in dataset_ids])
        dataset_ids = sorted(dataset_ids, key=lambda dataset_id: source_metadata[dataset_id]["page_evidence"]["page"])
    for dataset_id in dataset_ids:
        metadata, rows = load_dataset(session_dir, dataset_id)
        sources.add((metadata["source_app_id"], metadata["source_url"]))
        pages += metadata["pages_fetched"]
        if len(records) + len(rows) > _MAX_RECORDS:
            raise WorkbenchError(413, "DATASET_TOO_LARGE", "合并后最多保存 10000 条记录")
        for row in rows:
            row_columns = row.keys()
            if columns is None:
                columns = set(row_columns)
            if row_columns != columns:
                raise WorkbenchError(400, "DATASET_COLUMNS_MISMATCH", "记录列不一致，请先确认或整理每份数据的列")
        records.extend(rows)

    app_ids = {app_id for app_id, _ in sources}
    source_app_id = next(iter(app_ids)) if len(app_ids) == 1 else ""
    source_url = next(iter(sources))[1] if len(sources) == 1 else ""
    metadata, _, _ = save_dataset(
        session_dir, json.dumps(records, ensure_ascii=False), name=name, source_app_id=source_app_id,
        source_url=source_url, pages_fetched=pages, source_kind="combined", input_dataset_ids=tuple(dataset_ids),
        verified_coverage=verify_pagination,
    )
    return metadata


def resolve_field_path(row: dict[str, Any], path: str) -> tuple[bool, Any]:
    """Resolve either a top-level column or a dot-separated nested path inside a record.

    Literal top-level keys always take precedence so flat columns containing dots remain intact.
    Integer path segments (e.g. ``cerUser.0.deptId``) index into lists safely.
    """
    if not isinstance(row, dict) or not path:
        return False, None
    if path in row:
        return True, row[path]
    if "." not in path:
        return False, None
    cur: Any = row
    for segment in path.split("."):
        if isinstance(cur, dict):
            if segment in cur:
                cur = cur[segment]
            else:
                return False, None
        elif isinstance(cur, list) and segment.isascii() and segment.isdigit():
            idx = int(segment)
            if 0 <= idx < len(cur):
                cur = cur[idx]
            else:
                return False, None
        else:
            return False, None
    return True, cur


def sql_column_name_for_path(path: str) -> str:
    """Convert a field path into a clean SQLite column identifier preserving CJK characters."""
    cleaned = str(path or "").strip().replace(".", "__").replace('"', "_").replace("\x00", "")
    cleaned = re.sub(r"[\r\n\t]+", "_", cleaned)
    if not cleaned:
        return "col"
    return cleaned[:120]


def _scalar_type_label(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    return "str"


def _walk_nested_scalar_paths(
    obj: Any,
    prefix: str,
    depth: int,
    max_depth: int,
    top_level_keys: set[str],
    out: list[tuple[str, Any]],
) -> None:
    if depth > max_depth:
        return
    if isinstance(obj, dict):
        for key, val in obj.items():
            if not isinstance(key, str) or not key or len(key) > 120:
                continue
            child_path = f"{prefix}.{key}"
            if len(child_path) > 120 or child_path in top_level_keys:
                continue
            if isinstance(val, dict):
                _walk_nested_scalar_paths(val, child_path, depth + 1, max_depth, top_level_keys, out)
            elif isinstance(val, list):
                if val and isinstance(val[0], dict) and depth < max_depth:
                    _walk_nested_scalar_paths(val[0], f"{child_path}.0", depth + 1, max_depth, top_level_keys, out)
            else:
                out.append((child_path, val))


def project_dataset_sql_schema(
    metadata: dict[str, Any] | None,
    records: list[dict[str, Any]],
    *,
    max_depth: int = 4,
    max_top_columns: int = 80,
    max_nested_columns: int = 60,
    scan_limit: int = 250,
) -> list[dict[str, Any]]:
    """Single source of truth mapping dataset top-level & nested fields to SQLite columns.

    Both ``build_field_catalog`` / ``inspect_dataset`` and ``sql_query`` consume this
    function so reported SQL column names always match the actual SQLite table schema.
    """
    sample_rows = records[:scan_limit]
    top_keys: list[str] = []
    seen_top: set[str] = set()
    for key in (metadata or {}).get("columns") or []:
        if isinstance(key, str) and key and len(key) <= 120 and key not in seen_top:
            top_keys.append(key)
            seen_top.add(key)
            if len(top_keys) >= max_top_columns:
                break
    if len(top_keys) < max_top_columns:
        for row in sample_rows:
            if not isinstance(row, dict):
                continue
            for key in row:
                if isinstance(key, str) and key and len(key) <= 120 and key not in seen_top:
                    top_keys.append(key)
                    seen_top.add(key)
                    if len(top_keys) >= max_top_columns:
                        break
            if len(top_keys) >= max_top_columns:
                break

    top_stats: dict[str, dict[str, Any]] = {
        key: {
            "path": key,
            "nested": False,
            "is_container": False,
            "non_null": 0,
            "types": set(),
            "samples": [],
            "distinct": set(),
            "distinct_capped": False,
        }
        for key in top_keys
    }
    nested_stats: dict[str, dict[str, Any]] = {}

    def _record_value(entry: dict[str, Any], val: Any) -> None:
        if isinstance(val, (dict, list)):
            entry["is_container"] = True
            return
        if val is not None and (not isinstance(val, str) or val.strip() != ""):
            entry["non_null"] += 1
            entry["types"].add(_scalar_type_label(val))
            text_val = str(val).strip()
            if len(text_val) > 60:
                text_val = text_val[:57] + "..."
            if not entry["distinct_capped"]:
                entry["distinct"].add(text_val)
                if len(entry["distinct"]) > 200:
                    entry["distinct_capped"] = True
            if text_val not in entry["samples"] and len(entry["samples"]) < 4:
                entry["samples"].append(text_val)

    for row in sample_rows:
        if not isinstance(row, dict):
            continue
        row_top_keys = set(row.keys())
        for key in top_keys:
            if key in row:
                _record_value(top_stats[key], row[key])
        for key, val in row.items():
            if not isinstance(key, str) or not key or len(key) > 120:
                continue
            nested_pairs: list[tuple[str, Any]] = []
            if isinstance(val, dict):
                _walk_nested_scalar_paths(val, key, 1, max_depth, row_top_keys, nested_pairs)
            elif isinstance(val, list) and val and isinstance(val[0], dict):
                _walk_nested_scalar_paths(val[0], f"{key}.0", 1, max_depth, row_top_keys, nested_pairs)
            for path, nval in nested_pairs:
                entry = nested_stats.get(path)
                if entry is None:
                    if len(nested_stats) >= max_nested_columns * 2:
                        continue
                    entry = {
                        "path": path,
                        "nested": True,
                        "is_container": False,
                        "non_null": 0,
                        "types": set(),
                        "samples": [],
                        "distinct": set(),
                        "distinct_capped": False,
                    }
                    nested_stats[path] = entry
                _record_value(entry, nval)

    projected: list[dict[str, Any]] = []
    used_sql_lower: set[str] = set()

    def _assign_sql_name(raw_path: str) -> str:
        base_sql = sql_column_name_for_path(raw_path)
        sql_col = base_sql
        suffix = 2
        while sql_col.casefold() in used_sql_lower or sql_col.casefold() == "_raw_json":
            sql_col = f"{base_sql}_{suffix}"
            suffix += 1
        used_sql_lower.add(sql_col.casefold())
        return sql_col

    # 1. Assign SQL column names to all top-level columns in deterministic insertion order.
    for key in top_keys:
        entry = top_stats[key]
        projected.append(
            {
                "path": key,
                "sql_column": _assign_sql_name(key),
                "nested": False,
                "is_top_level": True,
                "is_container": entry["is_container"] and entry["non_null"] == 0,
                "non_null": entry["non_null"],
                "scanned_rows": len(sample_rows),
                "types": (
                    ["json"]
                    if entry["is_container"] and not entry["types"]
                    else (sorted(entry["types"]) if entry["types"] else ["null"])
                ),
                "distinct_count": "200+" if entry["distinct_capped"] else len(entry["distinct"]),
                "samples": entry["samples"],
            },
        )

    # 2. Assign SQL column names to non-empty nested scalar paths in deterministic discovery order.
    nested_added = 0
    for path, entry in nested_stats.items():
        if entry["non_null"] == 0:
            continue
        projected.append(
            {
                "path": path,
                "sql_column": _assign_sql_name(path),
                "nested": True,
                "is_top_level": False,
                "is_container": False,
                "non_null": entry["non_null"],
                "scanned_rows": len(sample_rows),
                "types": sorted(entry["types"]) if entry["types"] else ["null"],
                "distinct_count": "200+" if entry["distinct_capped"] else len(entry["distinct"]),
                "samples": entry["samples"],
            },
        )
        nested_added += 1
        if nested_added >= max_nested_columns:
            break

    return projected


def build_field_catalog(
    records: list[dict[str, Any]],
    *,
    metadata: dict[str, Any] | None = None,
    max_depth: int = 4,
    max_fields: int = 80,
    scan_limit: int = 250,
) -> list[dict[str, Any]]:
    """Build a compact catalog of scalar field paths with SQL column names guaranteed to match sql_query."""
    if not records:
        return []
    projected = project_dataset_sql_schema(
        metadata,
        records,
        max_depth=max_depth,
        scan_limit=scan_limit,
    )
    catalog: list[dict[str, Any]] = []
    for item in projected:
        if item.get("is_container"):
            continue
        catalog.append(
            {
                "path": item["path"],
                "sql_column": item["sql_column"],
                "nested": item["nested"],
                "non_null": item["non_null"],
                "scanned_rows": item["scanned_rows"],
                "types": item["types"],
                "distinct_count": item["distinct_count"],
                "samples": item["samples"],
            },
        )
        if len(catalog) >= max_fields:
            break
    return catalog


def discover_nested_scalar_paths(records: list[dict[str, Any]], *, limit: int = 24) -> list[str]:
    """Return discovered nested dot-paths (e.g. certification.dept.deptName) that hold non-null scalar values."""
    if not isinstance(records, list):
        return []
    catalog = build_field_catalog(records, max_fields=max(limit * 2, 80))
    return [item["path"] for item in catalog if item["nested"]][:limit]


def _trim_record_for_preview(value: Any, *, depth: int = 0) -> Any:
    if isinstance(value, str):
        return value if len(value) <= 240 else value[:237] + "..."
    if isinstance(value, dict):
        if depth >= 4:
            return "{...}"
        return {k: _trim_record_for_preview(v, depth=depth + 1) for k, v in list(value.items())[:30]}
    if isinstance(value, list):
        if depth >= 4:
            return f"[{len(value)} items]"
        trimmed = [_trim_record_for_preview(v, depth=depth + 1) for v in value[:5]]
        if len(value) > 5:
            trimmed.append(f"...(+{len(value) - 5} more)")
        return trimmed
    return value


def inspect_dataset(
    session_dir: Path,
    dataset_id: str,
    *,
    offset: int = 0,
    limit: int = 20,
    include_fields: bool = True,
) -> dict[str, Any]:
    """Read-only inspection of a saved dataset's schema (including nested paths) and paginated rows."""
    if type(offset) is not int or offset < 0:
        raise WorkbenchError(400, "INVALID_OFFSET", "offset 须为大于等于 0 的整数")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise WorkbenchError(400, "INVALID_LIMIT", "limit 须为 1 至 100 的整数")
    metadata, records = load_dataset(session_dir, dataset_id)
    total = len(records)
    page_rows = [_trim_record_for_preview(row) for row in records[offset : offset + limit]]
    result: dict[str, Any] = {
        "dataset_id": metadata["dataset_id"],
        "name": metadata["name"],
        "source_kind": metadata["source_kind"],
        "total_records": total,
        "offset": offset,
        "limit": limit,
        "returned_records": len(page_rows),
        "has_more": (offset + len(page_rows)) < total,
        "columns": metadata.get("columns", []),
        **({"coverage": metadata["coverage"]} if metadata.get("coverage") else {}),
        "records": page_rows,
    }
    if include_fields:
        result["field_catalog"] = build_field_catalog(records, metadata=metadata)
    return result
