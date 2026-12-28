"""Deterministic Workbench analytics, counts, charts, and reports over saved datasets."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from fractions import Fraction
from hashlib import sha256
from .batch_store import MAX_GROUPS, desktop_job
import json
import math
from pathlib import Path
import re
from typing import Any

from jiuwenswarm.genesis_workbench.datasets import FieldBindings, ReadResult, SNAPSHOT_KINDS, is_masked, load_dataset, save_dataset
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.measurement import (
    DEFAULT_PERCENT_DECIMALS,
    allocate_percentages,
    as_decimal,
    normalize_percent_decimals,
    numeric_result,
    require_matching_inputs,
    resolve_metadata_percent_decimals,
    result_status,
)

_DATE_PREFIX = re.compile(r"^(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?(?=$|[T\s])")
_ISO_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
_ISO_QUARTER_RE = re.compile(r"^\d{4}-Q[1-4]$", re.IGNORECASE)
_NUMERIC_CLEAN_RE = re.compile(r"[,，\s¥￥$€%]+")


def _clean_opt_col(col: str | None) -> str | None:
    if col is None:
        return None
    stripped = str(col).strip()
    return stripped or None
_VALID_TIME_BUCKETS = frozenset({"day", "week", "month", "quarter"})
_VALID_METRICS = frozenset({"count", "sum", "avg", "min", "max", "ratio"})
_VALID_CHART_TYPES = frozenset({"auto", "line", "bar", "horizontal_bar", "donut", "pie", "stacked_bar"})


def _time_key(value: Any, unit: str) -> str | None:
    text = value.strip() if isinstance(value, str) else ""
    match = _DATE_PREFIX.match(text)
    if not match:
        return None
    try:
        day = date(*(int(field) for field in match.groups()))
        if match.end() < len(text):
            # Use the source's calendar date, after validating the timestamp syntax.
            datetime.fromisoformat(day.isoformat() + text[match.end():])
        if unit == "week":
            day -= timedelta(days=day.weekday())
    except ValueError:
        return None
    if unit == "week":
        return day.isoformat()
    if unit == "month":
        return day.isoformat()[:7]
    if unit == "quarter":
        quarter = (day.month - 1) // 3 + 1
        return f"{day.year}-Q{quarter}"
    return day.isoformat()


def _parse_numeric(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None
    if isinstance(value, str):
        cleaned = _NUMERIC_CLEAN_RE.sub("", value.strip())
        if not cleaned:
            return None
        try:
            num = float(cleaned)
        except ValueError:
            return None
        return num if math.isfinite(num) else None
    return None


def _round_metric(value: float) -> int | float:
    if float(value).is_integer():
        return int(value)
    return round(float(value), 4)


def _extract_source_coverage(session_dir: Path, source_metadata: dict[str, Any]) -> dict[str, Any]:
    """Propagate honest coverage metadata from the underlying source dataset."""
    target = source_metadata
    if (
        not isinstance(target.get("coverage"), dict)
        and target.get("source_kind") in {"aggregation", "sql_query"}
        and target.get("input_dataset_ids")
    ):
        try:
            target, _ = load_dataset(session_dir, target["input_dataset_ids"][0])
        except WorkbenchError:
            pass
    cov = target.get("coverage") if isinstance(target.get("coverage"), dict) else None
    source_kind = str(target.get("source_kind") or "provided_records")
    pages_fetched = int(target.get("pages_fetched") or 1)
    total_records = int(target.get("total_records") or 0)
    if cov:
        status = str(cov.get("status") or "unknown")
        channel = str(cov.get("channel") or source_kind)
        captured_rows = int(cov.get("captured_rows") if cov.get("captured_rows") is not None else total_records)
        captured_pages = int(cov.get("captured_pages") if cov.get("captured_pages") is not None else pages_fetched)
        expected_rows = cov.get("expected_rows")
        reason = cov.get("reason")
    else:
        page_ev = target.get("page_evidence") if isinstance(target.get("page_evidence"), dict) else None
        if source_kind == "visible_table":
            expected_rows = page_ev.get("total_rows") if page_ev else None
            status = "partial" if expected_rows is not None and expected_rows > total_records else "unknown"
            channel = "visible_table"
        elif source_kind == "exported_file":
            status = "unknown"
            channel = "exported_file"
            expected_rows = total_records
        elif source_kind == "vision_extract":
            status = "unknown"
            channel = "vision_extract"
            expected_rows = None
        else:
            status = "unknown"
            channel = source_kind
            expected_rows = None
        captured_rows = total_records
        captured_pages = pages_fetched
        reason = None
    if source_metadata.get("source_kind") == "aggregation" and status == "complete" and (
        (source_metadata.get("derivation") or {}).get("status") != "verified"
    ):
        status = "unknown"
        reason = "CALCULATION_UNVERIFIED"
    if source_metadata.get("source_kind") == "sql_query" and status == "complete":
        status = "unknown"
        reason = "来源快照覆盖已核对，SQL 输出范围仍需单独核验"
    out: dict[str, Any] = {
        "status": status,
        "channel": channel,
        "sourceKind": source_kind,
        "capturedPages": captured_pages,
        "capturedRows": captured_rows,
    }
    if isinstance(expected_rows, int):
        out["expectedRows"] = expected_rows
    if isinstance(reason, str) and reason:
        out["reason"] = reason
    return out


def _summarize_counts(
    rows: list[dict[str, Any]],
    grouped: bool,
    metric: str = "count",
    *,
    percent_decimals: int | None = None,
) -> dict[str, Any]:
    eff_decimals = normalize_percent_decimals(percent_decimals)
    by_period: dict[str, float] = defaultdict(float)
    by_group_frac: dict[str | None, Fraction] = defaultdict(Fraction)
    for row in rows:
        raw_val = row.get("value", row.get("count", 0))
        dec_val = as_decimal(raw_val)
        frac_val = Fraction(dec_val) if dec_val is not None else Fraction(0)
        if row.get("period") is not None:
            by_period[str(row["period"])] += float(frac_val)
        if grouped:
            by_group_frac[row.get("group")] += frac_val
    summary: dict[str, Any] = {}
    if by_period:
        peak_val = max(by_period.values())
        peak_periods = [period for period, value in by_period.items() if value == peak_val]
        summary.update(
            first_period=min(by_period),
            last_period=max(by_period),
            peak_count=_round_metric(peak_val),
            peak_periods=peak_periods[:8],
            tied_peak_periods=len(peak_periods),
        )
    if by_group_frac:
        ranked = sorted(by_group_frac.items(), key=lambda pair: (-pair[1], str(pair[0] or "")))
        allocated = (
            allocate_percentages(
                [val for _, val in ranked],
                decimals=eff_decimals,
                tie_keys=[str(label or "") for label, _ in ranked],
            )
            if metric in {"count", "sum"} and all(val >= 0 for _, val in ranked)
            else []
        )
        summary["groups"] = [
            {
                "label": label,
                "count": _round_metric(float(value)) if metric == "count" else None,
                "value": _round_metric(float(value)),
                **(
                    {"percent": int(allocated[idx]) if eff_decimals == 0 else float(allocated[idx])}
                    if idx < len(allocated)
                    else {}
                ),
            }
            for idx, (label, value) in enumerate(ranked[:100])
        ]
        if metric == "count":
            for item in summary["groups"]:
                item.pop("value", None)
        else:
            for item in summary["groups"]:
                item.pop("count", None)
        summary["total_groups"] = len(by_group_frac)
    return summary


def _group_label(present: bool, value: Any, labels: dict[str, str]) -> str:
    """Keep absent, null, blank and literal labels distinct in all projections."""
    if not present:
        return "（缺少字段）"
    if value is None:
        return "（空值）"
    if value == "":
        return "（空字符串）"
    code = str(value).strip()
    return labels.get(code, code) if code else "（仅空白）"


@desktop_job
def analyze_dataset(
    session_dir: Path,
    dataset_id: str,
    name: str,
    *,
    group_column: str | None = None,
    date_column: str | None = None,
    time_bucket: str | None = None,
    metric: str = "count",
    value_column: str | None = None,
    sort_by: str = "auto",
    top_n: int | None = None,
    value_labels: dict[str, str] | None = None,
    denominator_column: str | None = None,
    unit_column: str | None = None,
    from_date: str | None = None,
    until_date: str | None = None,
    percent_decimals: int | None = None,
    _persist: bool = True,
) -> dict[str, Any]:
    """Deterministically aggregate a saved dataset by group and/or time bucket.

    Supports both flat column names and dot-separated nested paths (e.g.
    ``certification.dept.deptName``), plus optional ``value_labels`` dictionary
    translation for coded group fields (e.g. ``{"2": "已回执"}``).
    """
    source, records = load_dataset(session_dir, dataset_id)
    group_column = _clean_opt_col(group_column)
    date_column = _clean_opt_col(date_column)
    value_column = _clean_opt_col(value_column)
    time_bucket = _clean_opt_col(time_bucket)
    denominator_column = _clean_opt_col(denominator_column)
    unit_column = _clean_opt_col(unit_column)
    clean_metric = str(metric or "count").strip().lower()
    if clean_metric not in _VALID_METRICS:
        raise WorkbenchError(400, "INVALID_METRIC", "统计指标仅支持 count、sum、avg、min、max 或 ratio")
    if (bool(date_column) != bool(time_bucket)) or (time_bucket is not None and time_bucket not in _VALID_TIME_BUCKETS):
        raise WorkbenchError(400, "INVALID_TIME_BUCKET", "请同时提供日期列及统计粒度 day、week、month 或 quarter")
    if clean_metric != "count" and not value_column:
        raise WorkbenchError(400, "VALUE_COLUMN_REQUIRED", f"计算 {clean_metric} 时必须指定数值列 value_column")
    if clean_metric == "count" and value_column:
        value_column = None
    if not records and (source.get("coverage") or {}).get("status") != "complete":
        raise WorkbenchError(400, "EMPTY_DATASET", "数据集没有记录可供统计")
    if (clean_metric == "ratio") != bool(denominator_column):
        raise WorkbenchError(400, "DENOMINATOR_REQUIRED", "比率必须指定分子列与分母列")
    for bound in (from_date, until_date):
        if bound is not None and (not date_column or not _ISO_DAY_RE.fullmatch(bound) or _time_key(bound, "day") is None):
            raise WorkbenchError(400, "INVALID_DATE_BOUNDARY", "日期边界必须为有效的 YYYY-MM-DD，并指定日期列")
    if from_date and until_date and from_date >= until_date:
        raise WorkbenchError(400, "INVALID_DATE_BOUNDARY", "起始日期必须早于结束日期")
    columns = tuple(dict.fromkeys(c for c in (
        date_column, group_column, value_column, denominator_column, unit_column,
    ) if c is not None))
    for column in columns:
        if not column or len(column) > 120:
            raise WorkbenchError(400, "ANALYSIS_COLUMN_NOT_FOUND", f"所选统计列 '{column}' 不在已采集的数据中")
    if top_n is not None and (type(top_n) is not int or not 2 <= top_n <= 50):
        raise WorkbenchError(400, "INVALID_TOP_N", "top_n 须为 2 至 50 的整数")
    eff_percent_decimals = normalize_percent_decimals(percent_decimals)
    clean_labels: dict[str, str] = {}
    if value_labels is not None:
        if not isinstance(value_labels, dict) or len(value_labels) > 200:
            raise WorkbenchError(400, "INVALID_VALUE_LABELS", "value_labels 须为最多 200 项的键值映射对象")
        for k, v in value_labels.items():
            key_s = str(k).strip()
            val_s = str(v).strip()
            if key_s and val_s:
                if key_s in clean_labels or val_s in clean_labels.values() or len(key_s) > 80 or len(val_s) > 80:
                    raise WorkbenchError(400, "INVALID_VALUE_LABELS", "字典映射必须唯一且标签长度不能超过 80 个字符")
                clean_labels[key_s] = val_s

    totals: dict[tuple[str | None, str | None], list[Fraction]] = {}
    counts: Counter[tuple[str | None, str | None]] = Counter()
    included = sha256()
    valid_inputs = group_present = True
    exclusions: Counter[str] = Counter()
    units: set[str] = set()
    label_origins: dict[str, tuple[bool, str, str]] = {}
    bindings = FieldBindings()
    unseen = set(columns)
    for index, row in enumerate(records):
        values = {column: bindings.read(row, column) for column in columns}
        if unseen:
            unseen.difference_update(k for k, (present, _) in values.items() if present)
        if date_column:
            day = _time_key(values[date_column][1], "day")
            if day is None:
                exclusions["invalid_date"] += 1
                continue
            if (from_date and day < from_date) or (until_date and day >= until_date):
                exclusions["outside_date_range"] += 1
                continue
        period = _time_key(values[date_column][1], time_bucket) if date_column else None
        present, group = values[group_column] if group_column else (True, None)
        if isinstance(group, (dict, list)):
            raise WorkbenchError(400, "INVALID_GROUP_VALUE", f"分组列 '{group_column}' 需要使用标量字段，可通过 workbench_inspect_dataset 查看子字段")
        label = _group_label(present, group, clean_labels) if group_column else None
        if label is not None:
            if len(str(group)) > 256 or (len(label_origins) >= MAX_GROUPS and label not in label_origins):
                raise WorkbenchError(413, "GROUP_LIMIT", "分组过多或过长，请选择更粗的分组维度")
            origin = (present, type(group).__name__, str(group))
            if label_origins.setdefault(label, origin) != origin:
                raise WorkbenchError(409, "AMBIGUOUS_GROUP_LABEL", "不同分组的显示名称相同，请核对分组列和字典")
        if unit_column:
            unit_value = values[unit_column][1]
            if not isinstance(unit_value, str) or not unit_value.strip():
                exclusions["missing_unit"] += 1
                continue
            if units and unit_value.strip() not in units:
                raise WorkbenchError(400, "MIXED_MEASUREMENT_UNITS", "数值包含不同单位或币种，请按单位分别计算")
            units.add(unit_value.strip())
        raw_value = 1 if clean_metric == "count" else values[value_column][1]
        number = as_decimal(raw_value)
        denominator = as_decimal(values[denominator_column][1]) if denominator_column else 1
        if number is None or denominator is None:
            exclusions["invalid_number"] += 1
            continue
        if denominator_column and denominator < 0:
            exclusions["invalid_denominator"] += 1
            continue
        if denominator_column and denominator == 0 and number != 0:
            exclusions["invalid_denominator"] += 1
            continue
        key = (period, label)
        if len(totals) >= MAX_GROUPS and key not in totals:
            raise WorkbenchError(413, "GROUP_LIMIT", "分组超过 10000，请选择更粗的分组维度")
        number, denominator = Fraction(number), Fraction(denominator)
        bucket = totals.setdefault(key, [Fraction(0), number, number, Fraction(0)])
        bucket[0] += number
        bucket[1] = min(number, bucket[1])
        bucket[2] = max(number, bucket[2])
        bucket[3] += denominator
        counts[key] += 1
        included.update(index.to_bytes(8, "big"))
        if not present:
            group_present = False
        if any(is_masked(value) for _, value in values.values()):
            valid_inputs = False

    if records and unseen:
        raise WorkbenchError(400, "ANALYSIS_COLUMN_NOT_FOUND", "所选统计列不在已采集的数据中")

    def build_metric(count: int, total: Fraction, minimum: Fraction, maximum: Fraction, denominator: Fraction) -> Any:
        if clean_metric == "count":
            return count
        if clean_metric == "ratio":
            return numeric_result(total / denominator * 100, 2) if denominator else None
        if clean_metric == "avg":
            return numeric_result(total / count, 4) if count else None
        return numeric_result({"min": minimum, "max": maximum, "sum": total}[clean_metric])

    def key_order(key: tuple[str | None, str | None]) -> tuple[str, str]:
        return key[0] or "", key[1] or ""

    # Control scan starts at the original snapshot. Do not reuse the primary admission decisions.
    controls = {}
    admitted = sha256()
    rejected: Counter[str] = Counter()
    control_units = set()
    control_paths = FieldBindings()
    for index, row in enumerate(records):
        date_value = control_paths.read(row, date_column)[1] if date_column else None
        day = _time_key(date_value, "day") if date_column else None
        unit = control_paths.read(row, unit_column)[1] if unit_column else None
        measure = as_decimal(control_paths.read(row, value_column)[1]) if value_column else 1
        base = as_decimal(control_paths.read(row, denominator_column)[1]) if denominator_column else 1
        if date_column and day is None:
            rejected["invalid_date"] += 1
        elif day and not ((from_date is None or from_date <= day) and (until_date is None or day < until_date)):
            rejected["outside_date_range"] += 1
        elif unit_column and not (isinstance(unit, str) and unit.strip()):
            rejected["missing_unit"] += 1
        else:
            if unit_column:
                control_units.add(unit.strip())
            if measure is None or base is None:
                rejected["invalid_number"] += 1
                continue
            if base < 0 or (not base and measure):
                rejected["invalid_denominator"] += 1
                continue
            label = _group_label(*control_paths.read(row, group_column), clean_labels) if group_column else None
            key = (_time_key(date_value, time_bucket) if date_column else None, label)
            x, y = Fraction(measure), Fraction(base)
            if key not in totals:
                raise WorkbenchError(409, "CALCULATION_CHECK_FAILED", "分组复算不一致")
            if key not in controls:
                controls[key] = [x, x, x, y, 1]
            else:
                total, low, high, denom, n = controls[key]
                controls[key] = [total + x, min(low, x), max(high, x), denom + y, n + 1]
            admitted.update(index.to_bytes(8, "big"))
    if admitted.digest() != included.digest() or rejected != exclusions or control_units != units:
        raise WorkbenchError(409, "CALCULATION_CHECK_FAILED", "两次复算的纳入范围或单位不一致")
    if set(totals) != set(controls) or any([*value, counts[key]] != controls[key] for key, value in totals.items()):
        raise WorkbenchError(409, "CALCULATION_CHECK_FAILED", "独立复算与分组统计有差异")

    rows: list[dict[str, Any]] = []
    for key, values in totals.items():
        row_item: dict[str, Any] = {"period": key[0], "group": key[1], "count": counts[key]}
        if clean_metric != "count":
            row_item["value"] = build_metric(counts[key], *values)
        if denominator_column:
            row_item.update(numerator=numeric_result(values[0]), denominator=numeric_result(values[3]))
        elif clean_metric == "avg":
            row_item["numerator"] = numeric_result(values[0])
        rows.append(row_item)

    grand_count = sum(counts.values())
    grand_total = sum((v[0] for v in totals.values()), Fraction(0))
    grand_denominator = sum((v[3] for v in totals.values()), Fraction(0))
    grand_value = build_metric(
        grand_count, grand_total, min((v[1] for v in totals.values()), default=None),
        max((v[2] for v in totals.values()), default=None), grand_denominator,
    ) if grand_count or clean_metric == "count" else None

    def sort_value(row: dict[str, Any]) -> Fraction:
        key = (row["period"], row["group"])
        if clean_metric == "count":
            return Fraction(counts[key])
        if clean_metric == "sum" and key in totals:
            return totals[key][0]
        return Fraction(as_decimal(row.get("value", row["count"])) or 0)

    clean_sort = str(sort_by or "auto").strip().lower()
    if clean_sort in {"value_desc", "value_asc"} or (clean_sort == "auto" and group_column and not time_bucket and clean_metric != "count"):
        sign = -1 if clean_sort != "value_asc" else 1
        rows.sort(key=lambda row: (row.get("value", 0) is None, sign * sort_value(row), *key_order((row["period"], row["group"]))))
    elif clean_sort == "label_asc":
        rows.sort(key=lambda row: (row["group"] or "", row["period"] or ""))
    else:
        rows.sort(key=lambda row: key_order((row["period"], row["group"])))

    if not time_bucket and group_column and clean_metric in {"count", "sum"} and rows:
        exact_vals = [sort_value(row) for row in rows]
        if sum(exact_vals, Fraction(0)) > 0 and all(v >= 0 for v in exact_vals):
            allocated_pcts = allocate_percentages(
                exact_vals,
                decimals=eff_percent_decimals,
                tie_keys=[str(row.get("group") or "") for row in rows],
            )
            for row, pct_dec in zip(rows, allocated_pcts):
                row["percent"] = int(pct_dec) if eff_percent_decimals == 0 else float(pct_dec)

    excluded = sum(exclusions.values())
    agg_meta = {
        "date_column": date_column, "group_column": group_column, "unit": time_bucket,
        "row_count": len(records), "excluded_count": excluded, "metric": clean_metric, "value_column": value_column,
        **({"percent_decimals": percent_decimals} if percent_decimals is not None else {}),
    }
    coverage = _extract_source_coverage(session_dir, source)
    # Coverage belongs to the immediate input grain, never to an ancestor's raw snapshot.
    if source["source_kind"] not in SNAPSHOT_KINDS:
        coverage.update(status="unknown" if coverage["status"] == "complete" else coverage["status"])
        if source.get("input_dataset_ids"):
            coverage.update(reason="DERIVED_SCOPE_UNVERIFIED", capturedRows=len(records))
            coverage.pop("expectedRows", None)
    checks = {
        "direct_snapshot": ReadResult.from_dataset(source).scope == "snapshot",
        "immutable_input": bool(source.get("records_sha256")),
        "keyed_recalculation": True,
        "row_accounting": grand_count + excluded == len(records),
        "valid_inputs": excluded == exclusions["outside_date_range"] and valid_inputs,
        "group_present": group_present,
        "independent_denominator": not denominator_column or (
            bindings.paths.get(denominator_column, denominator_column) != bindings.paths.get(value_column, value_column)
        ),
        "known_unit": clean_metric == "count" or (len(units) == 1 and unit_column not in {
            value_column, denominator_column,
        }),
        "defined_result": grand_value is not None and all(row.get("value", 0) is not None for row in rows),
        "label_mapping": not clean_labels,
    }
    definition = {
        "group_column": group_column, "date_column": date_column, "time_bucket": time_bucket,
        "metric": clean_metric, "value_column": value_column, "sort_by": clean_sort, "top_n": top_n,
        "value_labels": clean_labels, "denominator_column": denominator_column, "unit_column": unit_column,
        "from_date": from_date, "until_date": until_date,
        **({"percent_decimals": percent_decimals} if percent_decimals is not None else {}),
    }
    if bindings.paths:
        definition["field_paths"] = json.dumps(
            [bindings.paths.get(key) for key in columns if "." in key], ensure_ascii=False, separators=(",", ":"),
        )
    derivation = {
        "version": 1, "input_digests": [source.get("records_sha256")], "definition": definition,
        "checks": checks, "status": result_status(coverage["status"], checks),
        "excluded": dict(exclusions), "total": grand_value, "included_rows": grand_count,
        "grain": (source.get("collection") or {}).get("grain") or "row",
        "input_unit": next(iter(units), None),
        "measure_unit": "%" if clean_metric == "ratio" else next(iter(units), None),
        **({"numerator": numeric_result(grand_total), "denominator": numeric_result(grand_denominator)}
           if denominator_column else {}),
    }
    if not _persist:
        return {"rows": rows, "derivation": derivation, "coverage": coverage}
    metadata, _, sample = save_dataset(
        session_dir, json.dumps(rows, ensure_ascii=False), name=name,
        source_app_id=source["source_app_id"], source_url=source["source_url"], pages_fetched=source["pages_fetched"],
        source_kind="aggregation", input_dataset_ids=(dataset_id,), aggregation=agg_meta, derivation=derivation,
    )
    summary = (
        _summarize_counts(rows, bool(group_column), metric=clean_metric, percent_decimals=percent_decimals)
        if clean_metric == "count"
        else {}
    )
    if clean_metric != "count" and group_column and not time_bucket:
        summary["groups"] = [
            {"label": row["group"], "value": row["value"], **({"percent": row["percent"]} if "percent" in row else {})}
            for row in sorted(rows, key=lambda row: (row["value"] is None, -sort_value(row), row["group"] or ""))[:100]
        ]
        summary["total_groups"] = len(rows)
    if top_n and "groups" in summary:
        summary["groups"] = summary["groups"][:top_n]
    return {
        **metadata, "sample_records": sample, "coverage": coverage,
        "summary": {
            **summary,
            "total": grand_value, "included_rows": grand_count, "exclusions": dict(exclusions),
        },
    }


def read_calculation(
    session_dir: Path, metadata: dict[str, Any], rows: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Recompute a published aggregation over its pinned source before reuse."""
    evidence = metadata.get("derivation")
    if metadata["source_kind"] != "aggregation" or not evidence:
        return None
    source_id = metadata["input_dataset_ids"][0]
    source, _ = load_dataset(session_dir, source_id)
    require_matching_inputs(evidence, [source])
    definition = {key: value for key, value in evidence["definition"].items() if key != "field_paths"}
    replay = analyze_dataset(session_dir, source_id, metadata["name"], **definition, _persist=False)
    if replay["rows"] != rows or replay["derivation"] != evidence:
        raise WorkbenchError(409, "CALCULATION_CHECK_FAILED", "已保存结果与当前复算不一致")
    return evidence


_PERIOD_COL_HINTS = frozenset({
    "period", "date", "month", "week", "day", "quarter", "time_bucket",
    "日期", "月份", "时间段", "统计周期", "周期",
})
_PERCENT_COL_HINTS = frozenset({"percent", "pct", "ratio", "rate", "share", "占比", "比例", "百分比"})
_VALUE_COL_HINTS = frozenset({
    "count", "cnt", "total", "records", "record_count", "value", "amount", "sum", "num",
    "记录数", "数量", "总数", "合计", "数值", "金额", "件数", "条数",
})
_LABEL_COL_HINTS = frozenset({
    "label", "group", "group_name", "name", "category", "status", "status_name", "status_label",
    "dept", "dept_name", "department", "type", "title",
    "状态", "状态名称", "部门", "颁证部门", "部门名称", "分类", "名称", "类型", "维度",
})
_NON_ADDITIVE_VALUE_HINTS = (
    "avg", "mean", "rate", "ratio", "percent", "pct", "share", "min", "max",
    "均值", "平均", "占比", "比率", "比例", "百分比", "率",
)


def _infer_period_unit(values: list[str]) -> str | None:
    if not values:
        return None
    if all(_ISO_QUARTER_RE.fullmatch(v) for v in values):
        return "quarter"
    if all(_ISO_MONTH_RE.fullmatch(v) for v in values):
        return "month"
    if all(_ISO_DAY_RE.fullmatch(v) for v in values):
        return "day"
    return None


def _infer_sql_chart_input(
    metadata: dict[str, Any],
    rows: list[dict[str, Any]],
    coverage: dict[str, Any],
    *,
    label_column: str | None = None,
    value_column: str | None = None,
    period_column: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    _ = metadata, coverage
    if not rows:
        raise WorkbenchError(400, "EMPTY_DATASET", "数据集没有记录可供绘图")
    if len(rows) > 2000:
        raise WorkbenchError(400, "CHART_LIMIT", "SQL 汇总结果超过 2000 行，请先聚合后再绘图")

    label_column = _clean_opt_col(label_column)
    value_column = _clean_opt_col(value_column)
    period_column = _clean_opt_col(period_column)
    cols = list(dict.fromkeys(k for row in rows[:50] for k in row.keys()))

    def _is_numeric_col(col: str) -> bool:
        saw_non_null = False
        for row in rows[:100]:
            val = row.get(col)
            if val is None or (isinstance(val, str) and not val.strip()):
                continue
            saw_non_null = True
            if _parse_numeric(val) is None:
                return False
        return saw_non_null

    # 1. Resolve value_column
    chosen_val = value_column
    if chosen_val is not None:
        if chosen_val not in cols:
            raise WorkbenchError(400, "ANALYSIS_COLUMN_NOT_FOUND", f"数值列 '{chosen_val}' 不在数据集中")
    else:
        numeric_cols = [c for c in cols if _is_numeric_col(c)]
        non_pct_numeric = [c for c in numeric_cols if c.casefold() not in _PERCENT_COL_HINTS]
        preferred = [c for c in non_pct_numeric if c.casefold() in _VALUE_COL_HINTS]
        chosen_val = (preferred or non_pct_numeric or numeric_cols or [None])[0]
    if not chosen_val:
        raise WorkbenchError(400, "VALUE_COLUMN_REQUIRED", "无法在 SQL 查询结果中识别数值列，请显式指定 value_column")

    # 2. Resolve period_column (only keep as time-series when values match day/month/quarter format)
    chosen_period = period_column
    inferred_unit: str | None = None
    if chosen_period is not None:
        if chosen_period not in cols:
            raise WorkbenchError(400, "ANALYSIS_COLUMN_NOT_FOUND", f"时间列 '{chosen_period}' 不在数据集中")
        p_samples = [str(r.get(chosen_period)).strip() for r in rows if r.get(chosen_period) is not None and str(r.get(chosen_period)).strip()]
        inferred_unit = _infer_period_unit(p_samples) or "day"
    else:
        for c in cols:
            if c != chosen_val and c != label_column and c.casefold() in _PERIOD_COL_HINTS:
                p_samples = [str(r.get(c)).strip() for r in rows if r.get(c) is not None and str(r.get(c)).strip()]
                unit = _infer_period_unit(p_samples)
                if unit is not None:
                    chosen_period = c
                    inferred_unit = unit
                    break

    # 3. Resolve label_column
    chosen_label = label_column
    if chosen_label is not None:
        if chosen_label not in cols:
            raise WorkbenchError(400, "ANALYSIS_COLUMN_NOT_FOUND", f"分类列 '{chosen_label}' 不在数据集中")
    else:
        candidates = [c for c in cols if c not in {chosen_val, chosen_period} and c.casefold() not in _PERCENT_COL_HINTS]
        preferred_labels = [c for c in candidates if c.casefold() in _LABEL_COL_HINTS]
        non_num_labels = [c for c in candidates if not _is_numeric_col(c)]
        chosen_label = (preferred_labels or non_num_labels or candidates or [None])[0]

    if not chosen_period and not chosen_label:
        raise WorkbenchError(400, "CHART_DIMENSION_REQUIRED", "SQL 查询结果缺少分类列或时间列，无法绘制统计图表")

    val_lower = chosen_val.casefold()
    raw_val_strings = [str(r.get(chosen_val)) for r in rows if isinstance(r.get(chosen_val), str)]
    has_percent_sign = any("%" in s for s in raw_val_strings)
    parsed_nums = [_parse_numeric(r.get(chosen_val)) for r in rows]
    valid_nums = [n for n in parsed_nums if n is not None]
    has_negative_or_fraction = any(n < 0 or not float(n).is_integer() for n in valid_nums)
    is_non_additive = has_percent_sign or any(hint in val_lower for hint in _NON_ADDITIVE_VALUE_HINTS)
    if is_non_additive:
        metric = "avg"
    elif val_lower in {"count", "cnt", "records", "record_count", "记录数", "条数", "件数"} and not has_negative_or_fraction:
        metric = "count"
    else:
        metric = "sum"

    normalized_rows: list[dict[str, Any]] = []
    seen_keys: set[tuple[str | None, str | None]] = set()
    excluded = 0
    for row, num in zip(rows, parsed_nums):
        if num is None:
            excluded += 1
            continue
        period_val = None
        if chosen_period:
            raw_p = row.get(chosen_period)
            period_val = str(raw_p).strip() if raw_p is not None and str(raw_p).strip() else None
            if period_val is None:
                excluded += 1
                continue
        group_val = None
        if chosen_label:
            raw_g = row.get(chosen_label)
            group_val = str(raw_g).strip() if raw_g is not None and str(raw_g).strip() else None
        key = (period_val, group_val)
        if key in seen_keys:
            raise WorkbenchError(
                400,
                "DUPLICATE_CHART_KEYS",
                "SQL 查询结果存在重复的分类或时间键，请先在 SQL 中使用 GROUP BY 聚合后再绘图",
            )
        seen_keys.add(key)
        rounded = _round_metric(num)
        item: dict[str, Any] = {
            "period": period_val,
            "group": group_val,
            "count": int(round(num)) if metric == "count" else 1,
        }
        if metric != "count":
            item["value"] = rounded
        normalized_rows.append(item)

    if not normalized_rows:
        raise WorkbenchError(400, "NO_NUMERIC_RECORDS", "所选数值列没有可绘制的有效数值")

    details = {
        "unit": inferred_unit if chosen_period else None,
        "date_column": chosen_period,
        "group_column": chosen_label,
        "metric": metric,
        "value_column": None if metric == "count" else chosen_val,
        "row_count": len(rows),
        "excluded_count": excluded,
    }
    return details, normalized_rows


def build_chart_spec(
    session_dir: Path,
    dataset_id: str,
    *,
    chart_type: str = "auto",
    top_n: int = 12,
    label_column: str | None = None,
    value_column: str | None = None,
    period_column: str | None = None,
) -> dict[str, Any]:
    """Build a deterministic, declarative chart specification from an aggregation or SQL summary dataset."""
    clean_chart_type = str(chart_type or "auto").strip().lower()
    if clean_chart_type not in _VALID_CHART_TYPES:
        raise WorkbenchError(
            400,
            "INVALID_CHART_TYPE",
            "图表类型仅支持 auto、line、bar、horizontal_bar、donut、pie 或 stacked_bar",
        )
    if type(top_n) is not int or not 2 <= top_n <= 20:
        raise WorkbenchError(400, "INVALID_TOP_N", "图表展示项上限 top_n 须为 2 至 20 的整数")

    metadata, raw_rows = load_dataset(session_dir, dataset_id)
    coverage = _extract_source_coverage(session_dir, metadata)
    if metadata["source_kind"] == "aggregation":
        evidence = read_calculation(session_dir, metadata, raw_rows)
        details = metadata["aggregation"]
        rows = raw_rows
        if not rows:
            raise WorkbenchError(400, "EMPTY_DATASET", "当前结果没有可绘图的统计分组，可用表格查看")
        if (isinstance((evidence or {}).get("total"), str)
                or any(row.get("value", 0) is None or isinstance(row.get("value"), str) for row in rows)):
            raise WorkbenchError(400, "CHART_VALUES_REQUIRE_TABLE", "部分数值无定义或超出图表精度，请查看核验表格")
    elif metadata["source_kind"] == "sql_query":
        evidence = None
        details, rows = _infer_sql_chart_input(
            metadata,
            raw_rows,
            coverage,
            label_column=label_column,
            value_column=value_column,
            period_column=period_column,
        )
    else:
        raise WorkbenchError(400, "AGGREGATION_REQUIRED", "请选择统计结果数据集（由 workbench_analyze_dataset 或 workbench_query_datasets 生成）")
    metric = str(details.get("metric") or "count")
    resolved_value_column = details.get("value_column")

    if details["unit"]:
        periods = sorted({row["period"] for row in rows if row.get("period") is not None})
        groups = sorted({row["group"] for row in rows}, key=lambda item: item or "")
        if len(periods) > 2000 or len(groups) > 12:
            raise WorkbenchError(
                400,
                "CHART_LIMIT",
                "此图表最多显示 2000 个时间点和 12 条曲线，请缩小范围或改用更粗粒度",
            )
        values = {(row["period"], row["group"]): row.get("value", row["count"]) for row in rows}
        counts_map = {(row["period"], row["group"]): int(row["count"]) for row in rows}
        period_inputs: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            period_inputs[row["period"]].append(row)
        is_additive = metric in {"count", "sum"}
        has_negative = any(float(row.get("value", row["count"])) < 0 for row in rows)
        if clean_chart_type in {"donut", "pie", "horizontal_bar"}:
            raise WorkbenchError(400, "CHART_TYPE_INCOMPATIBLE", "时间序列统计请使用折线图、柱状图或堆叠柱状图展示")
        if clean_chart_type == "stacked_bar" and (not is_additive or not details["group_column"] or has_negative):
            raise WorkbenchError(
                400,
                "CHART_TYPE_INCOMPATIBLE",
                "堆叠柱状图仅支持含分组列的非负计数/求和趋势数据，请改用折线图或柱状图",
            )
        chosen_type = clean_chart_type
        if chosen_type == "auto":
            chosen_type = "line"
        if is_additive:
            supported_views = ["line", "stacked_bar" if (details["group_column"] and not has_negative) else "bar", "table"]
        else:
            supported_views = ["line", "table"]

        def _period_point_value(period: str) -> int | float:
            present = [float(values[(period, g)]) for g in groups if (period, g) in values]
            if not present:
                return 0
            if metric in {"count", "sum"}:
                return numeric_result(sum(Fraction(as_decimal(values[(period, g)])) for g in groups if (period, g) in values))
            if metric == "min":
                return min(present)
            if metric == "max":
                return max(present)
            if evidence and metric in {"avg", "ratio"}:
                entries = period_inputs[period]
                numerator = sum(Fraction(as_decimal(row["numerator"])) for row in entries)
                if metric == "ratio":
                    denominator = sum(Fraction(as_decimal(row["denominator"])) for row in entries)
                    return numeric_result(numerator / denominator * 100, 2)
                return numeric_result(numerator / sum(row["count"] for row in entries), 4)
            # Weighted average across groups in the period using exact row counts.
            total_w = sum(counts_map.get((period, g), 0) for g in groups if (period, g) in values)
            if total_w <= 0:
                return _round_metric(sum(present) / len(present))
            weighted_sum = sum(float(values[(period, g)]) * counts_map.get((period, g), 0) for g in groups if (period, g) in values)
            return _round_metric(weighted_sum / total_w)

        return {
            "chartType": chosen_type,
            "title": metric if evidence else metadata["name"],
            "dateColumn": details["date_column"],
            "unit": details["unit"],
            "metric": metric,
            **({"valueColumn": resolved_value_column} if resolved_value_column else {}),
            "rowCount": details["row_count"],
            "excludedCount": details["excluded_count"],
            **(
                {"total": evidence["total"] if evidence else _round_metric(sum(float(row.get("value", row["count"])) for row in rows))}
                if is_additive
                else {}
            ),
            "coverage": coverage,
            "supportedViews": supported_views,
            "points": [
                {"period": period, "count": values[(period, None)] if evidence and not details["group_column"]
                 else _period_point_value(period)}
                for period in periods
            ],
            **(
                {
                    "grouping": {
                        "column": details["group_column"],
                        "series": [
                            {
                                "label": group,
                                "counts": [values.get((period, group), 0 if metric == "count" else None) for period in periods],
                            }
                            for group in groups
                        ],
                    },
                }
                if details["group_column"]
                else {}
            ),
        }

    if not details["group_column"]:
        raise WorkbenchError(
            400,
            "CHART_DIMENSION_REQUIRED",
            "生成图表需要按分类列或日期列统计的结果，单一总计无需绘图",
        )

    if clean_chart_type in {"line", "stacked_bar"}:
        raise WorkbenchError(400, "TIME_SERIES_REQUIRED", "折线图或堆叠趋势图需要按日、周、月或季统计的结果")

    sorted_rows = sorted(
        rows,
        key=lambda row: (
            row.get("value", row["count"]) is None,
            -float(row.get("value", row["count"]) or 0),
            str(row.get("group") or ""),
        ),
    )
    if len(sorted_rows) > top_n and metric in {"count", "sum"}:
        head = sorted_rows[: top_n - 1]
        tail = sorted_rows[top_n - 1 :]
        tail_decimals = [as_decimal(item.get("value", item["count"])) for item in tail]
        folded_val = numeric_result(sum((Fraction(d) for d in tail_decimals if d is not None), Fraction(0)))
        folded_cnt = sum(int(item["count"]) for item in tail)
        existing_labels = {str(item.get("group") or "") for item in head}
        other_label = "其他"
        suffix = 0
        while other_label in existing_labels:
            suffix += 1
            other_label = "其他汇总" if suffix == 1 else f"其他汇总 {suffix}"
        sorted_rows = [*head, {"period": None, "group": other_label, "count": folded_cnt, "value": folded_val}]
    elif len(sorted_rows) > 20:
        if metric in {"count", "sum"}:
            raise WorkbenchError(400, "CHART_LIMIT", "分类图表最多展示 20 个分组，请缩小范围或指定 top_n")
        raise WorkbenchError(400, "CHART_LIMIT", "均值/极值图表最多展示 20 个分组，请先缩小范围或通过 SQL 筛选前 20 项")

    eff_decimals = resolve_metadata_percent_decimals(metadata)
    raw_decimals = [as_decimal(item.get("value", item["count"])) for item in sorted_rows]
    additive_non_neg = metric in {"count", "sum"} and all(d is not None and d >= 0 for d in raw_decimals)
    raw_vals = [Fraction(d) for d in raw_decimals if d is not None] if additive_non_neg else []
    total_val = sum(raw_vals, Fraction(0)) if additive_non_neg else None
    can_donut = additive_non_neg and total_val is not None and total_val > 0
    allocated_pcts = (
        allocate_percentages(
            raw_vals,
            decimals=eff_decimals,
            tie_keys=[str(item.get("group") or "") for item in sorted_rows],
        )
        if can_donut
        else []
    )
    categories: list[dict[str, Any]] = []
    for idx, item in enumerate(sorted_rows):
        val = item.get("value", item["count"])
        pct = (
            (int(allocated_pcts[idx]) if eff_decimals == 0 else float(allocated_pcts[idx]))
            if idx < len(allocated_pcts)
            else None
        )
        categories.append(
            {
                "label": item.get("group"),
                "value": val,
                "count": int(item["count"]),
                **({"percent": pct} if pct is not None else {}),
            },
        )

    max_label_len = max((len(str(cat["label"] or "")) for cat in categories), default=0)
    if clean_chart_type == "pie":
        chosen_type = "donut" if can_donut else "horizontal_bar"
    elif clean_chart_type == "auto":
        if can_donut and 1 <= len(categories) <= 6 and max_label_len <= 10:
            chosen_type = "donut"
        else:
            chosen_type = "horizontal_bar"
    else:
        if clean_chart_type == "donut" and not can_donut:
            chosen_type = "horizontal_bar"
        else:
            chosen_type = clean_chart_type

    supported_views = ["horizontal_bar", "bar", "table"]
    if can_donut:
        supported_views = ["donut", "horizontal_bar", "bar", "table"]
    if chosen_type in supported_views:
        supported_views = [chosen_type, *[v for v in supported_views if v != chosen_type]]

    return {
        "chartType": chosen_type,
        "title": metric if evidence else metadata["name"],
        "groupColumn": details["group_column"],
        "metric": metric,
        "percentDecimals": eff_decimals,
        **({"valueColumn": resolved_value_column} if resolved_value_column else {}),
        "rowCount": details["row_count"],
        "excludedCount": details["excluded_count"],
        **({"total": evidence["total"] if evidence else numeric_result(total_val)} if total_val is not None else {}),
        "coverage": coverage,
        "supportedViews": supported_views,
        "categories": categories,
    }
