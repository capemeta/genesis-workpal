"""Named, immutable datasets for the local Workbench session tools."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
import json
from hashlib import sha256
from itertools import islice
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4
from urllib.parse import urlsplit

from .batch_store import (
    MAX_DATASET_ROWS, BatchWriter, DatasetRows, before_publish, check_disk, check_session, desktop_job, encode,
    session_usage,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.models import utc_now_iso

_DATASET_ID = re.compile(r"ds_[0-9a-f]{32}")
_CAMEL_CASE_BOUNDARY = re.compile(r"([a-z0-9])([A-Z])")
_SECRET_FIELD = re.compile(
    r"(?<![a-z0-9])(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|"
    r"authorization|cookies?|credentials?|pin|cvv|passcode)(?![a-z0-9])|密码|口令",
    re.IGNORECASE,
)
_EMBEDDED_SECRET = re.compile(
    r"password|passwd|pwd|secret|token|cookie|authorization|api_?key|private_?key|cvv", re.IGNORECASE,
)
_MAX_RECORDS = 10_000
INTERRUPTIONS = frozenset({
    "COLLECTION_INTERRUPTED", "COLLECTION_TIMEOUT", "PAGE_LIMIT_REACHED", "ROW_LIMIT_REACHED",
})
_BATCH_SIZE = 1_000
_MAX_BYTES = 4 * 1024 * 1024
_MAX_METADATA_BYTES = 16 * 1024
MAX_COMBINE_INPUTS = 64
VALID_SOURCE_KINDS = frozenset({
    "provided_records",
    "visible_table",
    "api_capture",
    "mcp_snapshot",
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
    "mcp_snapshot",
    "url_pagination",
    "ui_pagination",
    "virtual_grid",
    "visible_table",
    "exported_file",
    "vision_extract",
})
_VALID_AGGREGATION_METRICS = frozenset({"count", "sum", "avg", "min", "max", "ratio"})
_VALID_TIME_BUCKETS = frozenset({"day", "week", "month", "quarter"})


def _dataset_root(session_dir: Path) -> Path:
    try:
        root = session_dir.resolve() / "work" / "datasets"
        if root.resolve() != root:
            raise ValueError("Unexpected dataset root")
    except (OSError, ValueError, RuntimeError) as exc:
        raise WorkbenchError(403, "DATASET_PATH_NOT_ALLOWED", "数据集目录路径无效") from exc
    return root


def sensitive_field(key: str) -> bool:
    return bool(_SECRET_FIELD.search(_CAMEL_CASE_BOUNDARY.sub(r"\1_\2", key)) or _EMBEDDED_SECRET.search(key))


SNAPSHOT_KINDS = frozenset({"api_capture", "mcp_snapshot"})


@dataclass(frozen=True)
class ReadResult:
    """A reference to host evidence, independent of the channel that acquired it."""

    dataset_id: str
    kind: str
    rows: int
    scope: str
    reason: str | None

    @classmethod
    def from_dataset(cls, meta: dict[str, Any]) -> "ReadResult":
        kind = meta["source_kind"]
        coverage = meta.get("coverage") or {}
        proof = meta.get("collection") or {}
        verified = (kind in SNAPSHOT_KINDS and coverage.get("status") == "complete"
                    and proof.get("terminated") is True and bool(meta.get("records_sha256"))
                    and proof.get("received_rows") == meta.get("total_records")
                    and not coverage.get("reason") and not coverage.get("issues"))
        scope = "snapshot" if verified else "file" if kind == "exported_file" else "observed"
        return cls(meta["dataset_id"], kind, meta["total_records"], scope, coverage.get("reason"))


_BENIGN_OBSERVED_ISSUES = frozenset({"COLLECTION_KEY_REQUIRED", "COLLECTION_SCOPE_REQUIRED"})


def is_exhausted_observed_api_capture(meta: dict[str, Any]) -> bool:
    """Return True when a real host-paginated API or DOM table capture exhausted all pages cleanly."""
    if not isinstance(meta, dict):
        return False
    source_kind = meta.get("source_kind")
    coverage = meta.get("coverage")
    if not isinstance(coverage, dict):
        return False
    if source_kind == "api_capture":
        if coverage.get("channel") != "api_capture" or coverage.get("traversal") != "exhausted":
            return False
    elif source_kind == "visible_table":
        if coverage.get("channel") not in {"ui_pagination", "url_pagination"} or coverage.get("traversal") != "exhausted":
            return False
        reason = coverage.get("reason")
        if reason not in (None, "", "FULL_SCOPE_UNVERIFIED"):
            return False
        if coverage.get("missing_keys") not in (None, 0) or coverage.get("duplicate_keys") not in (None, 0):
            return False
    else:
        return False
    if coverage.get("status") == "partial":
        return False
    if coverage.get("previous_rows") == "changed" or coverage.get("consistency") == "changed":
        return False
    issues = coverage.get("issues")
    if isinstance(issues, list) and any(str(item) not in _BENIGN_OBSERVED_ISSUES for item in issues):
        return False
    captured = coverage.get("captured_rows")
    total_records = meta.get("total_records")
    if type(captured) is not int or captured < 0 or captured != total_records:
        return False
    expected = coverage.get("expected_rows")
    if expected is not None and (type(expected) is not int or expected != captured):
        return False
    return True


def is_clean_observed_sql_query(
    meta: dict[str, Any],
    sources: dict[str, dict[str, Any]],
    results: dict[str, dict[str, Any]] | None = None,
) -> bool:
    """Return True when a deterministic SQL result derives solely from verified or exhausted sources."""
    if not isinstance(meta, dict) or meta.get("source_kind") != "sql_query":
        return False
    if not meta.get("records_sha256"):
        return False
    input_ids = meta.get("input_dataset_ids")
    if not isinstance(input_ids, list) or not input_ids:
        return False
    result_map = results or {}
    queue = list(input_ids)
    visited: set[str] = set()
    leaf_count = 0
    while queue:
        ds_id = queue.pop(0)
        if not isinstance(ds_id, str) or not ds_id:
            return False
        if ds_id in visited:
            continue
        visited.add(ds_id)
        if ds_id in sources:
            src = sources[ds_id]
            if ReadResult.from_dataset(src).scope == "snapshot" or is_exhausted_observed_api_capture(src):
                leaf_count += 1
                continue
            return False
        upstream = result_map.get(ds_id)
        if isinstance(upstream, dict) and upstream.get("source_kind") == "sql_query" and upstream.get("records_sha256"):
            up_inputs = upstream.get("input_dataset_ids")
            if not isinstance(up_inputs, list) or not up_inputs:
                return False
            queue.extend(up_inputs)
            continue
        return False
    return leaf_count > 0


def is_clean_observed_aggregation(
    meta: dict[str, Any],
    sources: dict[str, dict[str, Any]],
    results: dict[str, dict[str, Any]] | None = None,
) -> bool:
    """Return True when a host aggregation passed all non-snapshot checks over exhausted source(s)."""
    if not isinstance(meta, dict) or meta.get("source_kind") != "aggregation":
        return False
    derivation = meta.get("derivation")
    if not isinstance(derivation, dict) or derivation.get("status") != "unverified":
        return False
    checks = derivation.get("checks")
    if not isinstance(checks, dict):
        return False
    if not all(
        checks.get(key) is True
        for key in ("immutable_input", "keyed_recalculation", "row_accounting", "valid_inputs")
    ):
        return False
    input_ids = meta.get("input_dataset_ids")
    if not isinstance(input_ids, list) or len(input_ids) != 1:
        return False
    src_id = input_ids[0]
    src = sources.get(src_id)
    if src is not None:
        return is_exhausted_observed_api_capture(src)
    if results is not None and src_id in results:
        return is_clean_observed_sql_query(results[src_id], sources, results)
    return False


class FieldCoverage:
    """Count distinct field paths before redaction with a bounded working set."""

    def __init__(self) -> None:
        self.fields = set()
        self.common = None
        self.removed = set()
        self.masked = set()
        self.overflow = False

    def observe(self, row: dict[str, Any]) -> None:
        present = set()

        def visit(node, prefix):
            if self.overflow:
                return
            if isinstance(node, dict):
                for name, value in node.items():
                    if len(self.fields) >= 2048 or len(name) > 512 or len(prefix) > 32:
                        self.overflow = True
                        return
                    path = (*prefix, name)
                    self.fields.add(path)
                    present.add(path)
                    if sensitive_field(name):
                        self.removed.add(path)
                    else:
                        visit(value, path)
            elif isinstance(node, list):
                for value in node:
                    visit(value, (*prefix, None))
            elif is_masked(node):
                self.masked.add(prefix)

        visit(row, ())
        if self.common is None:
            self.common = present
        else:
            self.common.intersection_update(present)

    def schema_digest(self) -> str:
        return sha256(encode(sorted(encode(path).decode("utf8") for path in self.fields))).hexdigest()

    def summary(self) -> dict[str, Any]:
        missing = len(self.fields - (self.common or set()))
        return {
            "version": 1, "status": "unknown" if self.overflow else (
                "partial" if missing or self.removed or self.masked else "complete"
            ),
            "observed_fields": len(self.fields), "missing_fields": missing,
            "removed_fields": len(self.removed), "masked_fields": len(self.masked),
        }


def _redact_credentials(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _redact_credentials(item)
            for key, item in value.items()
            if not sensitive_field(key)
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


def _sanitize_resume_checkpoint(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    cp_pages = raw.get("captured_pages")
    cp_rows = raw.get("captured_rows")
    if type(cp_pages) is not int or cp_pages < 1 or type(cp_rows) is not int or cp_rows < 1:
        return None
    clean_cp: dict[str, Any] = {
        "captured_pages": cp_pages,
        "captured_rows": cp_rows,
    }
    cp_exp = raw.get("expected_rows")
    if type(cp_exp) is int and cp_exp >= cp_rows:
        clean_cp["expected_rows"] = cp_exp
    cp_url = raw.get("canonical_url")
    if isinstance(cp_url, str) and cp_url.strip() and len(cp_url) <= 512:
        clean_cp["canonical_url"] = cp_url.strip()
    scope = raw.get("scope_digest")
    if isinstance(scope, str) and re.fullmatch(r"[0-9a-f]{64}", scope):
        clean_cp["scope_digest"] = scope
    # Rebuild only the capture parameters needed for the same table, never tool credentials or URLs.
    plan = raw.get("read_plan")
    if isinstance(plan, dict):
        from .dom_read import DomReadPlan

        try:
            validated = DomReadPlan.model_validate(plan)
        except ValueError:
            return None
        if validated.record_layout or not validated.collect_all_pages:
            return None
        clean_cp["read_plan"] = validated.model_dump(exclude_none=True)
        for key, limit in (("max_pages", 200), ("max_records", _MAX_RECORDS)):
            value = raw.get(key)
            if type(value) is not int or not 1 <= value <= limit:
                return None
            clean_cp[key] = value
        projection = raw.get("project_columns")
        if projection is not None:
            if not isinstance(projection, list) or not 1 <= len(projection) <= 40 or not all(
                isinstance(key, str) and 0 < len(key) <= 120 for key in projection
            ):
                return None
            clean_cp["project_columns"] = projection
    cp_last = raw.get("last_page_fingerprint")
    if isinstance(cp_last, str) and re.fullmatch(r"[0-9a-f]{64}", cp_last):
        clean_cp["last_page_fingerprint"] = cp_last
    cp_fps = raw.get("seen_fingerprints")
    if cp_fps is not None:
        if (not isinstance(cp_fps, list) or len(cp_fps) != cp_pages or cp_pages > 200
                or not all(isinstance(fp, str) and re.fullmatch(r"[0-9a-f]{64}", fp) for fp in cp_fps)
                or len(set(cp_fps)) != cp_pages or cp_fps[-1] != cp_last):
            return None
        clean_cp["seen_fingerprints"] = cp_fps
    if any(key in raw and key not in clean_cp for key in (
        "expected_rows", "canonical_url", "scope_digest", "last_page_fingerprint", "seen_fingerprints",
    )):
        return None
    return clean_cp


def _read_metadata(directory: Path, *, expected_id: str | None = None) -> dict[str, Any]:
    metadata = _read_json(directory / "metadata.json", _MAX_METADATA_BYTES)
    if not isinstance(metadata, dict) or metadata.get("dataset_id") != (expected_id or directory.name):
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
    if "field_coverage" in metadata or (directory / "fields.seal").exists():
        fields = metadata.get("field_coverage")
        schema = metadata.get("schema_digest")
        if not isinstance(schema, str) or not re.fullmatch(r"[0-9a-f]{64}", schema):
            raise ValueError("Missing schema digest")
        summary["schema_digest"] = schema
        counts = ("observed_fields", "removed_fields", "masked_fields", "missing_fields")
        if (not isinstance(fields, dict) or fields.get("version") != 1
                or fields.get("status") not in ("unknown", "partial", "complete")
                or any(type(fields.get(key)) is not int or fields[key] < 0 for key in counts)
                or fields["status"] == "complete" and any(fields[key] for key in counts[1:])):
            raise ValueError("Invalid field evidence")
        if "storage_version" not in metadata:
            seal = directory / "fields.seal"
            if (seal.resolve() != seal or seal.stat().st_size != 64
                    or seal.read_bytes() != sha256((directory / "metadata.json").read_bytes()).hexdigest().encode()):
                raise ValueError("Field evidence changed")
        summary["field_coverage"] = {key: fields[key] for key in ("version", "status", *counts)}
    if "storage_version" in metadata or (directory / "seal").exists():
        seal = directory / "seal"
        if (metadata.get("storage_version") != 2 or "batches" in metadata
                or type(metadata.get("storage_bytes")) is not int or metadata["storage_bytes"] < 2
                or any(not re.fullmatch(r"[0-9a-f]{64}", str(metadata.get(k))) for k in ("records_sha256", "manifest_sha256"))
                or seal.resolve() != seal or seal.stat().st_size != 64
                or seal.read_bytes() != sha256((directory / "metadata.json").read_bytes()).hexdigest().encode()):
            raise ValueError("Invalid dataset seal")
        summary.update(storage_version=2, storage_bytes=metadata["storage_bytes"], manifest_sha256=metadata["manifest_sha256"])
    if "batches" in metadata:
        batches = metadata["batches"]
        n = summary["total_records"]
        if not (isinstance(batches, list) and 0 < n <= _MAX_RECORDS
                and len(batches) == (n + _BATCH_SIZE - 1) // _BATCH_SIZE
                and all(isinstance(d, str) and re.fullmatch(r"[0-9a-f]{64}", d) for d in batches)):
            raise ValueError("Invalid batch manifest")
        summary["batches"] = batches
    derivation = metadata.get("derivation")
    if isinstance(derivation, dict) and derivation.get("version") == 1:
        summary["derivation"] = derivation
    fingerprint = metadata.get("page_fingerprint")
    if source_kind == "visible_table" and isinstance(fingerprint, str) and re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        summary["page_fingerprint"] = fingerprint
    resume_cp = _sanitize_resume_checkpoint(metadata.get("resume_checkpoint"))
    if source_kind == "visible_table" and resume_cp is not None:
        summary["resume_checkpoint"] = resume_cp
    source_tab_id = metadata.get("source_tab_id")
    if source_kind in {"visible_table", "api_capture", "vision_extract", "mcp_snapshot"} and isinstance(source_tab_id, str) and re.fullmatch(r"tab_[a-f0-9]{32}", source_tab_id):
        summary["source_tab_id"] = source_tab_id
    source_app_name = metadata.get("source_app_name")
    if isinstance(source_app_name, str):
        clean_app_name = source_app_name.strip()[:80]
        if clean_app_name and not sensitive_field(clean_app_name):
            summary["source_app_name"] = clean_app_name
    raw_menu_path = metadata.get("source_menu_path")
    if isinstance(raw_menu_path, list):
        clean_menu = [
            seg.strip()[:60]
            for seg in raw_menu_path[:5]
            if isinstance(seg, str) and seg.strip() and not sensitive_field(seg.strip())
        ]
        if clean_menu:
            summary["source_menu_path"] = clean_menu
    evidence = _page_evidence(metadata.get("page_evidence"))
    if source_kind == "visible_table" and evidence:
        summary["page_evidence"] = evidence
    coverage = _normalize_coverage(
        metadata.get("coverage"), fallback_pages=summary["pages_fetched"], fallback_rows=summary["total_records"],
        match_saved_counts=source_kind in {"api_capture", "visible_table", "mcp_snapshot"},
    )
    if coverage is not None:
        summary["coverage"] = coverage
    digest = metadata.get("records_sha256")
    if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest):
        summary["records_sha256"] = digest
    observed = _collection_evidence(metadata.get("collection"), summary["pages_fetched"], summary["total_records"], source_url=summary["source_url"], stream="storage_version" in summary)
    if observed:
        summary["collection"] = observed
    if source_kind == "mcp_snapshot" and (
        not observed or summary.get("storage_version") != 2 or not summary.get("source_tab_id")
        or not re.fullmatch(r"mcp://[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/[a-f0-9]{64}", summary["source_url"])
        or observed.get("items_path") != "items" or not observed.get("terminated")
        or not summary["total_records"] or not coverage or coverage.get("channel") != "mcp_snapshot"
        or coverage.get("status") != "complete" or coverage.get("reason") or coverage.get("issues")
        or coverage.get("distinct_keys") != summary["total_records"]
        or observed["received_rows"] != summary["total_records"]
        or coverage.get("expected_rows") != summary["total_records"]
        or (summary.get("field_coverage") or {}).get("status") != "complete"
        or summary.get("input_dataset_ids")
    ):
        raise ValueError("Invalid MCP snapshot")
    _apply_collection_coverage(summary)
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
            or not 0 <= excluded_count <= row_count <= MAX_DATASET_ROWS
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
    match_saved_counts: bool = False,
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
    if match_saved_counts and (captured_rows != fallback_rows or captured_pages != fallback_pages):
        return {
            "status": "unknown",
            "captured_pages": fallback_pages,
            "captured_rows": fallback_rows,
            "reason": "CAPTURE_METADATA_CONFLICT",
        }
    normalized: dict[str, Any] = {
        "status": status,
        "captured_pages": captured_pages,
        "captured_rows": captured_rows,
    }
    channel = value.get("channel")
    if isinstance(channel, str) and channel in _VALID_COVERAGE_CHANNELS:
        normalized["channel"] = channel
    key_counts = {key: value.get(key) for key in ("distinct_keys", "missing_keys", "duplicate_keys")}
    if all(type(n) is int and 0 <= n <= captured_rows for n in key_counts.values()) and sum(key_counts.values()) == captured_rows:
        normalized.update(key_counts)
    if status == "complete" and any(k in value for k in key_counts) and (
        "distinct_keys" not in normalized or normalized["distinct_keys"] != captured_rows
    ):
        normalized.update(status="unknown", reason="CAPTURE_METADATA_CONFLICT")
    expected_rows = value.get("expected_rows")
    if type(expected_rows) is int and expected_rows >= 0:
        normalized["expected_rows"] = expected_rows
        if status == "complete" and expected_rows != captured_rows:
            normalized["status"] = "partial" if expected_rows > captured_rows else "unknown"
            normalized["reason"] = "ROW_COUNT_CONFLICT"
    if "conflicting_rows" in value or "conflicting_page" in value or value.get("reason") == "COLLECTION_TOTAL_CONFLICT":
        normalized.update(status="partial", reason="COLLECTION_TOTAL_CONFLICT")
        for key in ("conflicting_rows", "conflicting_page"):
            if type(value.get(key)) is int and value[key] >= 0:
                normalized[key] = value[key]
    reason = value.get("reason")
    if isinstance(reason, str) and reason.strip():
        normalized.setdefault("reason", reason.strip()[:240])
    issues = value.get("issues")
    if isinstance(issues, list):
        normalized["issues"] = list(dict.fromkeys(
            code for code in issues[:12] if isinstance(code, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", code)
        ))
    file_digest = value.get("file_digest")
    if channel == "exported_file" and isinstance(file_digest, str) and re.fullmatch(r"[0-9a-f]{64}", file_digest):
        normalized["file_digest"] = file_digest
        if isinstance(value.get("sheet_name"), str):
            normalized["sheet_name"] = value["sheet_name"][:120]
    digest = value.get("scope_digest")
    if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest):
        normalized["scope_digest"] = digest
    if value.get("previous_rows") in ("matched", "changed", "unchecked"):
        normalized["previous_rows"] = value["previous_rows"]
    passes = value.get("passes")
    if type(passes) is int and passes in (1, 2):
        normalized["passes"] = passes
    traversal = value.get("traversal")
    if traversal in ("exhausted", "interrupted", "unknown"):
        normalized["traversal"] = traversal
    consistency = value.get("consistency")
    if consistency in ("unchecked", "changed", "matched"):
        valid_match = (
            status == "unknown" and channel in ("api_capture", "virtual_grid")
            and normalized.get("passes") == 2 and "scope_digest" in normalized
            and normalized.get("previous_rows") != "changed"
            and traversal == "exhausted" and issues == [] and reason == "FULL_SCOPE_UNVERIFIED"
            and captured_rows > 0 and normalized.get("distinct_keys") == captured_rows
            and (expected_rows is None or type(expected_rows) is int and captured_rows == expected_rows)
        )
        normalized["consistency"] = "unchecked" if consistency == "matched" and not valid_match else consistency
    if status == "complete" and (issues or consistency or traversal or key_counts["duplicate_keys"] or key_counts["missing_keys"]):
        normalized.update(status="unknown", reason="CAPTURE_METADATA_CONFLICT")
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


def verified_scope_pairs(filters: dict[str, str]) -> list[tuple[str, str]] | None:
    """Only accept filter data that can safely be persisted and reviewed verbatim."""
    if len(filters) > 32 or len(encode(filters)) > 2048 or any(
        not isinstance(v, str) or len(v) > 80 for v in filters.values()
    ):
        return None
    pairs = sorted(filters.items(), key=lambda kv: kv[0].encode("utf-16-be"))
    if any(sensitive_field(value) or re.search(
        r"bearer|session|signature|(?:^|[_-])(?:auth|sid|jwt|key|sig|otp)(?:$|[_-])|phone|mobile|email|"
        r"身份证|电话|手机|邮箱|姓名|证件|地址|\d{10}|[A-Za-z0-9_-]{32}|[^\w .,+: -]", value, re.I,
    ) for pair in pairs for value in pair):
        return None
    return pairs


def _collection_evidence(raw: Any, pages: int, rows: int, *, source_url: str, stream: bool = False) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or raw.get("protocol") != "snapshot_v1":
        return None
    counts, fields = raw.get("page_rows"), raw.get("scope_fields")
    if (
        not isinstance(counts, list) or not 1 <= pages == len(counts) <= (2000 if stream else 50)
        or any(type(n) is not int or not 0 <= n <= _MAX_RECORDS for n in counts) or sum(counts) != rows
        or type(raw.get("received_rows")) is not int or not rows <= raw["received_rows"] <= (MAX_DATASET_ROWS if stream else _MAX_RECORDS) + 2000
        or type(raw.get("terminated")) is not bool
        or not isinstance(raw.get("grain"), str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", raw["grain"])
        or (0 in counts and counts != [0])
        or not isinstance(raw.get("key_path"), str) or not 0 < len(raw["key_path"]) <= 120
        or not isinstance(fields, list) or len(fields) > 32
        or any(not isinstance(name, str) or len(name) > 80 or _SECRET_FIELD.search(
            _CAMEL_CASE_BOUNDARY.sub(r"\1_\2", name),
        ) for name in fields)
        or any(not isinstance(raw.get(k), str) or not re.fullmatch(r"[0-9a-f]{64}", raw[k])
               for k in ("scope_digest", "snapshot_digest", "key_digest"))
    ):
        return None
    evidence = {key: raw[key] for key in (
        "protocol", "scope_digest", "scope_fields", "snapshot_digest", "key_path",
        "page_rows", "received_rows", "terminated", "grain", "key_digest",
    )}
    if "scope_values" in raw:
        filters = raw["scope_values"]
        path = raw.get("items_path")
        if (not isinstance(filters, dict) or len(filters) != len(fields) or set(filters) != set(fields)
                or not isinstance(path, str) or not 0 < len(path) <= 240):
            return None
        location = urlsplit(source_url)
        pairs = verified_scope_pairs(filters)
        if pairs is None:
            return None
        scope = [f"{location.scheme}://{location.netloc}", location.path, path, pairs]
        if sha256(encode(scope)).hexdigest() != raw["scope_digest"]:
            return None
        evidence.update(items_path=path, scope_values=filters)
        # A comparison is only valid for the same explicit UTC instant and all
        # filters. Never accept an opaque digest from a bridge as the authority.
        instant = filters.get("as_of", "")
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", instant):
            try:
                datetime.fromisoformat(instant)
            except ValueError:
                return evidence
            expected = sha256(encode(pairs)).hexdigest()
            if raw.get("comparison_scope_digest") == expected:
                evidence["comparison_scope_digest"] = expected
    return evidence


def _apply_collection_coverage(metadata: dict[str, Any]) -> None:
    coverage = metadata.get("coverage")
    if not coverage or coverage["status"] != "complete":
        return
    kind = metadata["source_kind"]
    if kind == "aggregation":
        # New aggregations project source coverage at read time, never through a legacy cached assertion.
        coverage.update(status="unknown", reason="FULL_SCOPE_UNVERIFIED")
        return
    if ReadResult.from_dataset(metadata).scope == "snapshot":
        return
    coverage.update(status="unknown", reason="FILE_SCOPE_ONLY" if kind == "exported_file" else "FULL_SCOPE_UNVERIFIED")


def is_masked(value: Any) -> bool:
    """Recognize collector placeholders, including previously saved records."""
    return isinstance(value, str) and value.strip().upper() == "[REDACTED]"


def snapshot_key(row: dict[str, Any], path: str) -> str | int | None:
    value: Any = row
    remaining = path
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value or ("." in remaining and remaining in value):
            return None
        value = value[part]
        remaining = remaining[len(part) + 1:]
    if ((isinstance(value, str) and value.strip() and not is_masked(value) and len(value) <= 512)
            or (type(value) is int and abs(value) <= 2**53 - 1)):
        return value
    return None


def _scope_conflict() -> WorkbenchError:
    return WorkbenchError(409, "COLLECTION_SCOPE_MISMATCH", "筛选条件与返回数据不一致，请核对来源并重新查询")


def check_requested_scope(proof: object, expected: dict[str, str] | None) -> None:
    """Reject another query's snapshot before publishing any dataset."""
    if (expected is not None and isinstance(proof, dict) and proof.get("protocol") == "snapshot_v1"
            and proof.get("scope_values") != expected):
        raise _scope_conflict()


_ABSENT = object()


def _nested_echo(row: dict[str, Any], parts: list[str]) -> Any:
    value: Any = row
    for part in parts:
        if not isinstance(value, dict) or part not in value:
            return _ABSENT
        value = value[part]
    return value


def checked_scope_rows(
    rows: Iterable[dict[str, Any]], filters: dict[str, str] | None,
) -> Iterator[dict[str, Any]]:
    """Veto inconsistent API echoes. Missing query-only fields never add evidence."""
    if not filters:
        yield from rows
        return

    # A projected filter must be consistent across the whole scan, including batch boundaries.
    # No guessing by aliases, substrings or coercion of identifiers such as "01".
    paths = [(key, key.split("."), expected) for key, expected in filters.items()]
    projection = None
    for row in rows:
        present = []
        for key, parts, expected in paths:
            if key in row:
                value = row[key]
                present.append((key, "literal"))
                if len(parts) > 1 and _nested_echo(row, parts) is not _ABSENT:
                    raise _scope_conflict()
            elif len(parts) > 1:
                value = _nested_echo(row, parts)
                if value is _ABSENT:
                    continue
                present.append((key, "nested"))
            else:
                continue
            if type(value) in (int, bool):
                value = json.dumps(value)
            if not isinstance(value, str) or is_masked(value) or value != expected:
                raise _scope_conflict()
        if projection is not None and projection != present:
            raise _scope_conflict()
        projection = present
        yield row


def _verify_collection_keys(records: Iterable[dict[str, Any]], proof: dict[str, Any]) -> bool:
    keys: set[tuple[type, str | int]] = set()
    ordered: list[str | int] = []
    for row in records:
        value = snapshot_key(row, proof["key_path"])
        if value is None:
            return False
        key = (type(value), value)
        if key in keys:
            return False
        keys.add(key)
        ordered.append(value)
    if not proof["terminated"]:
        return True
    payload = json.dumps(ordered, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return sha256(payload).hexdigest() == proof["key_digest"]


def valid_recovery_key(record_key: str | list[str] | None) -> bool:
    """Accept only distinct, bounded and unambiguous field paths."""
    paths = [record_key] if isinstance(record_key, str) else record_key
    return (
        isinstance(paths, list) and 1 <= len(paths) <= 8
        and all(isinstance(p, str) and 0 < len(p) <= 120 and all(
            part.strip() and part == part.strip() and not re.search(r"[\x00-\x1f]", part)
            for part in p.split(".")
        ) for p in paths)
        and len(set(paths)) == len(paths)
    )


def load_recovery_input(
    session_dir: Path, dataset_id: str, app: str, tab: str, origins: list[str], record_key: str | list[str],
) -> tuple[dict, list[dict]]:
    """Reject streams, snapshots and contradictory evidence before scanning ordinary batches."""
    mismatch = WorkbenchError(409, "COLLECTION_SCOPE_MISMATCH", "无法核实原采集范围")
    if not _DATASET_ID.fullmatch(dataset_id) or not valid_recovery_key(record_key):
        raise mismatch
    try:
        meta = _read_metadata(_dataset_root(session_dir) / dataset_id)
        url = urlsplit(meta["source_url"])
    except (ValueError, OSError, RuntimeError) as exc:
        raise mismatch from exc
    cov = meta.get("coverage") or {}
    reason = cov.get("reason")
    if (
        "storage_version" in meta or meta.get("collection") or meta.get("input_dataset_ids")
        or meta.get("source_kind") != "api_capture" or meta.get("source_app_id") != app
        or meta.get("source_tab_id") != tab or not meta.get("records_sha256")
        or not 0 < meta["total_records"] <= _MAX_RECORDS or not 0 < meta["pages_fetched"] <= 50
        or len(meta["source_url"]) >= 240 or url.username is not None or url.query or url.fragment
        or f"{url.scheme}://{url.netloc}".lower() not in {o.lower() for o in origins}
        or cov.get("channel") != "api_capture" or not cov.get("scope_digest")
        or cov.get("status") != "partial" or reason not in INTERRUPTIONS
        or cov.get("captured_rows") != meta["total_records"] or cov.get("captured_pages") != meta["pages_fetched"]
        or cov.get("expected_rows", meta["total_records"]) < meta["total_records"]
        or cov.get("missing_keys") or cov.get("duplicate_keys")
        or cov.get("previous_rows") == "changed" or cov.get("consistency") == "changed"
        or set(cov.get("issues", [])) - INTERRUPTIONS
    ):
        raise mismatch
    stored, rows = load_dataset(session_dir, dataset_id)
    if stored != meta or not isinstance(rows, list) or _recovery_index(rows, record_key, FieldBindings()) is None:
        raise mismatch
    return stored, rows


def _recovery_index(rows: list[dict], record_key: str | list[str], bindings: "FieldBindings") -> dict | None:
    paths = [record_key] if isinstance(record_key, str) else record_key
    indexed = {}
    for row in rows:
        key = tuple(bindings.read(row, path)[1] for path in paths)
        if any(not (
            type(v) is int and abs(v) < 2 ** 53
            or isinstance(v, str) and v.strip() and len(v) <= 512 and not is_masked(v)
        ) for v in key) or key in indexed:
            return None
        indexed[key] = json.dumps(row, sort_keys=True, allow_nan=False)
    return indexed


def compare_recovered_rows(
    previous: list[dict[str, Any]], current: list[dict[str, Any]], record_key: str | list[str],
) -> str:
    """Check old observations against a fresh read without appending to either dataset."""
    if not valid_recovery_key(record_key):
        return "unchecked"
    bindings = FieldBindings()
    old = _recovery_index(previous, record_key, bindings)
    new = _recovery_index(_redact_credentials(current), record_key, bindings)
    if not old or new is None:
        return "unchecked"
    return "matched" if old.items() <= new.items() else "changed"


@desktop_job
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
    source_app_name: str | None = None,
    source_menu_path: list[str] | tuple[str, ...] | None = None,
    page_evidence: dict[str, Any] | None = None,
    verified_coverage: bool = False,
    coverage: dict[str, Any] | None = None,
    collection: dict[str, Any] | None = None,
    derivation: dict[str, Any] | None = None,
    resume_checkpoint: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], Path, list[dict[str, Any]]]:
    """Publish the records and their metadata together within one session."""
    if source_kind == "mcp_snapshot":
        raise WorkbenchError(403, "INVALID_SOURCE_KIND", "MCP requires a registered reader")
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
        if source_kind == "api_capture":
            fields = FieldCoverage()
            for row in parsed:
                fields.observe(row)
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
        "records_sha256": sha256(content).hexdigest(),
        "created_at": utc_now_iso(),
        "source_kind": source_kind,
        "input_dataset_ids": list(input_dataset_ids),
        "columns": list(dict.fromkeys(key for row in records[:20] for key in row if len(key) <= 120))[:40],
    }
    if join_fields:
        metadata.update(join_fields=list(join_fields), cardinality=cardinality)
    if aggregation is not None:
        metadata["aggregation"] = aggregation
    if derivation is not None:
        metadata["derivation"] = derivation
    if query_meta is not None and source_kind == "sql_query":
        metadata["query_meta"] = query_meta
    if source_kind == "visible_table" and page_fingerprint and re.fullmatch(r"[0-9a-f]{64}", page_fingerprint):
        metadata["page_fingerprint"] = page_fingerprint
    clean_cp = _sanitize_resume_checkpoint(resume_checkpoint)
    if source_kind == "visible_table" and clean_cp is not None:
        metadata["resume_checkpoint"] = clean_cp
    if source_kind in {"visible_table", "api_capture", "vision_extract"} and source_tab_id and re.fullmatch(r"tab_[a-f0-9]{32}", source_tab_id):
        metadata["source_tab_id"] = source_tab_id
    if isinstance(source_app_name, str):
        clean_app_name = source_app_name.strip()[:80]
        if clean_app_name and not sensitive_field(clean_app_name):
            metadata["source_app_name"] = clean_app_name
    if isinstance(source_menu_path, (list, tuple)):
        clean_menu = [
            seg.strip()[:60]
            for seg in list(source_menu_path)[:5]
            if isinstance(seg, str) and seg.strip() and not sensitive_field(seg.strip())
        ]
        if clean_menu:
            metadata["source_menu_path"] = clean_menu
    evidence = _page_evidence(page_evidence)
    if source_kind == "visible_table" and evidence and evidence["total_rows"] >= len(records):
        metadata["page_evidence"] = evidence
    normalized_coverage = _normalize_coverage(
        coverage, fallback_pages=pages_fetched, fallback_rows=len(records),
        match_saved_counts=source_kind in {"api_capture", "visible_table", "mcp_snapshot"},
    )
    if normalized_coverage is not None:
        metadata["coverage"] = normalized_coverage
    elif source_kind == "combined" and verified_coverage:
        metadata["coverage"] = {
            "status": "unknown", "captured_pages": pages_fetched, "captured_rows": len(records),
            "reason": "PAGE_COUNTS_ONLY",
        }
    if source_kind == "api_capture":
        metadata.update(field_coverage=fields.summary(), schema_digest=fields.schema_digest())
    observed = _collection_evidence(collection, pages_fetched, len(records), source_url=metadata["source_url"])
    if source_kind == "api_capture" and observed and _verify_collection_keys(
        checked_scope_rows(records, observed.get("scope_values")), observed,
    ):
        metadata["collection"] = observed
    _apply_collection_coverage(metadata)
    batches: list[bytes] = []
    # Registered rows expose records.json through the existing raw_json_path contract.
    if source_kind != "provided_records" and len(records) > 2 * _BATCH_SIZE:
        for start in range(0, len(records), _BATCH_SIZE):
            chunk = records[start:start + _BATCH_SIZE]
            batches.append(json.dumps(chunk, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))
        metadata["batches"] = [sha256(chunk).hexdigest() for chunk in batches]
    metadata_json = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
    if len(metadata_json) > _MAX_METADATA_BYTES:
        raise WorkbenchError(413, "DATASET_METADATA_TOO_LARGE", "数据集定义超出保存上限")
    check_disk(root, len(content) + len(metadata_json))
    storage_bytes = len(metadata_json) + (sum(map(len, batches)) if batches else len(content))
    check_session(session_usage(root) + storage_bytes + (64 if "field_coverage" in metadata else 0))
    with TemporaryDirectory(prefix=".pending-", dir=root) as stage:
        staged = Path(stage) / dataset_id
        staged.mkdir(mode=0o700)
        if batches:
            for index, chunk in enumerate(batches):
                (staged / f"batch-{index:04}.json").write_bytes(chunk)
        else:
            (staged / "records.json").write_bytes(content)
        (staged / "metadata.json").write_bytes(metadata_json)
        if "field_coverage" in metadata:
            (staged / "fields.seal").write_bytes(sha256(metadata_json).hexdigest().encode())
        check_session(session_usage(root))
        from .storage_manager import check_growth

        check_growth(root.parent.parent)
        before_publish()
        staged.rename(directory)

    # Avoid echoing unusually large rows in the model context.
    sample = records[:3]
    if source_kind == "visible_table" and len(records) > 3:
        sample = [records[0], records[len(records) // 2], records[-1]]
    while sample and len(json.dumps(sample, ensure_ascii=False)) > 2000:
        sample.pop()
    return metadata, directory / ("metadata.json" if batches else "records.json"), sample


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
    top = []
    for metadata in matches[:10]:
        coverage = metadata.get("coverage") or {}
        if metadata.get("storage_version") == 2:
            # A list entry is a sealed catalog hint, never evidence of content integrity.
            metadata = {key: metadata[key] for key in (
                "dataset_id", "name", "created_at", "source_kind", "columns", "total_records", "storage_bytes",
            )}
            metadata.update(verification="metadata_only", coverage={"status": "unknown"})
        elif coverage.get("status") == "complete" or coverage.get("consistency") == "matched" or "batches" in metadata:
            try:
                metadata, _ = load_dataset(session_dir, metadata["dataset_id"])
            except WorkbenchError:
                continue
        top.append(metadata)
    return top


def read_dom_predecessor(session_dir: Path, dataset_id: str) -> dict:
    """Read only bounded metadata. Normalization must not repair a damaged checkpoint."""
    if not _DATASET_ID.fullmatch(dataset_id):
        raise ValueError("Invalid predecessor")
    directory = _dataset_root(session_dir) / dataset_id
    meta = _read_metadata(directory)
    raw = _read_json(directory / "metadata.json", _MAX_METADATA_BYTES)
    if ("storage_version" in meta or meta.get("input_dataset_ids") or meta["source_kind"] != "visible_table"
            or not meta.get("records_sha256") or not meta.get("resume_checkpoint")
            or raw.get("resume_checkpoint") != meta["resume_checkpoint"] or raw.get("coverage") != meta.get("coverage")):
        raise ValueError("Incomplete checkpoint")
    return meta


def verify_dom_predecessor(session_dir: Path, meta: dict) -> None:
    """Check immutable inputs at publication without materializing the old records again."""
    if read_dom_predecessor(session_dir, meta["dataset_id"]) != meta:
        raise ValueError("Checkpoint changed")
    directory = _dataset_root(session_dir) / meta["dataset_id"]
    parts = meta.get("batches") or [meta["records_sha256"]]
    remaining = _MAX_BYTES + len(parts)
    for index, digest in enumerate(parts):
        path = directory / (f"batch-{index:04}.json" if "batches" in meta else "records.json")
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError("Dataset path changed")
        with path.open("rb") as stream:
            content = stream.read(remaining + 1)
        remaining -= len(content)
        if remaining < 0 or sha256(content).hexdigest() != digest:
            raise ValueError("Dataset content changed")


def load_dataset(session_dir: Path, dataset_id: str) -> tuple[dict[str, Any], list[dict[str, Any]] | DatasetRows]:
    """Read a committed dataset belonging to the current Workbench session."""
    if not _DATASET_ID.fullmatch(dataset_id):
        raise WorkbenchError(400, "INVALID_DATASET_ID", "数据集标识无效")
    directory = _dataset_root(session_dir) / dataset_id
    try:
        metadata = _read_metadata(directory)
        if metadata.get("storage_version") == 2:
            scan = DatasetRows(directory, metadata)
            if scan.size <= _MAX_BYTES and len(scan) <= _MAX_RECORDS:
                rows = list(scan)
                if scan.proof and not _verify_collection_keys(checked_scope_rows(rows, scan.filters), scan.proof):
                    raise ValueError("Invalid snapshot keys")
                return metadata, rows
            scan.verify()
            return metadata, scan
        if "batches" in metadata:
            records = []
            remaining = _MAX_BYTES + len(metadata["batches"])
            for index, expected in enumerate(metadata["batches"]):
                path = directory / f"batch-{index:04}.json"
                if path.resolve(strict=True) != path or not path.is_file():
                    raise ValueError("Invalid dataset batch")
                with path.open("rb") as stream:
                    content = stream.read(remaining + 1)
                remaining -= len(content)
                if remaining < 0 or sha256(content).hexdigest() != expected:
                    raise ValueError("Dataset batch changed")
                batch = json.loads(content)
                if not isinstance(batch, list) or len(batch) != min(_BATCH_SIZE, metadata["total_records"] - len(records)):
                    raise ValueError("Incomplete dataset batch")
                records.extend(batch)
        else:
            records = _read_json(directory / "records.json", _MAX_BYTES)
        if not isinstance(records, list) or len(records) != metadata.get("total_records"):
            raise ValueError("Invalid dataset records")
        if any(not isinstance(row, dict) for row in records):
            raise ValueError("Invalid dataset records")
        digest = metadata.get("records_sha256")
        if digest:
            content = json.dumps(records, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
            if sha256(content).hexdigest() != digest:
                raise ValueError("Dataset content changed")
        proof = metadata.get("collection")
        filters = (proof or {}).get("scope_values") if metadata["source_kind"] == "api_capture" else None
        if proof and not _verify_collection_keys(checked_scope_rows(records, filters), proof):
            raise ValueError("Invalid dataset collection keys")
    except (OSError, ValueError, RuntimeError) as exc:
        raise WorkbenchError(404, "DATASET_UNAVAILABLE", "当前工作台会话没有此数据集，或数据集已损坏") from exc
    return metadata, records


def dataset_browser_sources(
    session_dir: Path,
    dataset_ids: list[str],
    *,
    temporary_sources: set[tuple[str, str]] | None = None,
) -> dict[str, set[str]]:
    """Trace committed dataset lineage to the recorded browser application and URL."""
    root = _dataset_root(session_dir)
    sources: dict[str, set[str]] = {}
    pending = list(dataset_ids)
    seen: set[str] = set()
    while pending:
        dataset_id = pending.pop()
        if dataset_id in seen:
            continue
        if len(seen) >= 256 or not isinstance(dataset_id, str) or not _DATASET_ID.fullmatch(dataset_id):
            raise WorkbenchError(400, "INVALID_DATASET_ID", "无法核实数据集来源")
        try:
            metadata = _read_metadata(root / dataset_id)
        except (OSError, ValueError, RuntimeError) as exc:
            raise WorkbenchError(404, "DATASET_UNAVAILABLE", "当前会话的数据集来源无法读取") from exc
        seen.add(dataset_id)
        pending.extend(metadata["input_dataset_ids"])
        if metadata["source_kind"] in {"api_capture", "visible_table", "vision_extract"}:
            sources.setdefault(metadata["source_app_id"], set()).add(metadata["source_url"])
            if temporary_sources is not None and metadata["source_app_id"] == "temporary":
                temporary_sources.add((metadata.get("source_tab_id") or "", metadata["source_url"]))
    return sources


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


@desktop_job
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
    if verify_pagination:
        _verify_pagination([source_metadata[key] for key in dataset_ids])
        dataset_ids = sorted(dataset_ids, key=lambda key: source_metadata[key]["page_evidence"]["page"])
    sources = {(source_metadata[k]["source_app_id"], source_metadata[k]["source_url"]) for k in dataset_ids}
    app_ids = {app_id for app_id, _ in sources}
    pages = sum(source_metadata[k]["pages_fetched"] for k in dataset_ids)
    columns = None
    with BatchWriter(session_dir) as writer:
        for dataset_id in dataset_ids:
            metadata, rows = load_dataset(session_dir, dataset_id)
            if metadata != source_metadata[dataset_id]:
                raise WorkbenchError(409, "DATASET_CHANGED", "数据来源变化，请重新核对")
            for row in rows:
                if columns is None:
                    columns = set(row)
                if row.keys() != columns:
                    raise WorkbenchError(400, "DATASET_COLUMNS_MISMATCH", "记录列不一致，请先确认或整理每份数据的列")
                writer.add(row)
        metadata = writer.finish(
            name, "combined", source_app_id=next(iter(app_ids)) if len(app_ids) == 1 else "",
            source_url=next(iter(sources))[1] if len(sources) == 1 else "", pages_fetched=pages,
            provenance={"input_dataset_ids": dataset_ids, "coverage": {
                "status": "unknown", "reason": "PAGE_COUNTS_ONLY" if verify_pagination else "FULL_SCOPE_UNVERIFIED",
            }},
        )
    return metadata


def _nested_field(row: dict[str, Any], path: str) -> tuple[tuple[str | int, ...], Any]:
    parts: list[str | int] = []
    cur: Any = row
    remaining = path
    for segment in path.split("."):
        if parts and isinstance(cur, dict) and "." in remaining and remaining in cur:
            raise WorkbenchError(409, "AMBIGUOUS_FIELD_PATH", "嵌套记录内存在重名的点分字段，请核对结构")
        remaining = remaining[len(segment) + 1:]
        if isinstance(cur, dict) and segment in cur:
            parts.append(segment)
            cur = cur[segment]
        elif isinstance(cur, list) and segment.isascii() and segment.isdigit() and len(segment) <= 10:
            idx = int(segment)
            if idx >= len(cur):
                return (), None
            parts.append(idx)
            cur = cur[idx]
        else:
            return (), None
    return tuple(parts), cur


class FieldBindings:
    """Bind each requested column to a single typed path for the entire scan."""

    def __init__(self) -> None:
        self.paths: dict[str, tuple[str | int, ...]] = {}

    def read(self, row: dict[str, Any], path: str) -> tuple[bool, Any]:
        """Reject both same-row collisions and changes of identity across rows."""
        if not isinstance(row, dict) or not path:
            return False, None
        if "." not in path:
            return path in row, row.get(path)
        identity, value = _nested_field(row, path)
        if path in row:
            if identity:
                raise WorkbenchError(409, "AMBIGUOUS_FIELD_PATH", "平面字段与嵌套路径重名，请先明确字段")
            identity, value = (path,), row[path]
        if not identity:
            return False, None
        if self.paths.setdefault(path, identity) != identity:
            raise WorkbenchError(409, "AMBIGUOUS_FIELD_PATH", "同名字段在不同记录中的路径不一致，请先核对结构")
        return True, value


def resolve_field_path(row: dict[str, Any], path: str) -> tuple[bool, Any]:
    """Resolve an unambiguous flat column, dotted path or array index."""
    return FieldBindings().read(row, path)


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


def inspect_dataset_column_population(
    session_dir: Path,
    dataset_id: str,
    *,
    max_fields: int = 80,
    scan_limit: int = 250,
) -> tuple[list[str], list[str]]:
    """Return desensitized (populated_paths, empty_paths) scalar column names only (never row values)."""
    try:
        metadata, records = load_dataset(session_dir, dataset_id)
    except WorkbenchError:
        return [], []
    if not records:
        return [], []
    catalog = build_field_catalog(
        records,
        metadata=metadata,
        max_depth=4,
        max_fields=max_fields,
        scan_limit=scan_limit,
    )
    populated: list[str] = []
    empty: list[str] = []
    for item in catalog:
        path = item.get("path")
        if not isinstance(path, str) or not path or sensitive_field(path):
            continue
        if int(item.get("non_null") or 0) > 0:
            populated.append(path)
        else:
            empty.append(path)
    return populated, empty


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
    page_rows = []
    preview_size = 0
    for row in islice(records, offset, offset + limit):
        trimmed = _trim_record_for_preview(row)
        preview_size += len(encode(trimmed))
        if preview_size > 64 * 1024:
            if not page_rows:
                raise WorkbenchError(413, "DATASET_ROW_LIMIT", "记录预览过大，请选择更少的字段")
            break
        page_rows.append(trimmed)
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
        **({"field_coverage": metadata["field_coverage"]} if "field_coverage" in metadata else {}),
        **({"coverage": metadata["coverage"]} if metadata.get("coverage") else {}),
        **({"input_dataset_ids": metadata["input_dataset_ids"], "derivation": metadata["derivation"]}
           if metadata.get("derivation") else {}),
        "records": page_rows,
    }
    if include_fields:
        if isinstance(records, DatasetRows):
            sample = []
            sample_bytes = 0
            for row in islice(records, 200):
                sample_bytes += len(encode(row))
                if sample_bytes > 1024 * 1024:
                    break
                sample.append(row)
            result["catalog_sample_rows"] = len(sample)
            records = sample
        result["field_catalog"] = build_field_catalog(records, metadata=metadata)
    return result
