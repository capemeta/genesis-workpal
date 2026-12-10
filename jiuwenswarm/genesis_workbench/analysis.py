"""Deterministic Workbench analytics, counts, charts, and reports over saved datasets."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, timedelta
import json
import math
from pathlib import Path
import re
from typing import Any

from jiuwenswarm.genesis_workbench.datasets import load_dataset, resolve_field_path, save_dataset
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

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
_VALID_METRICS = frozenset({"count", "sum", "avg", "min", "max"})
_VALID_CHART_TYPES = frozenset({"auto", "line", "bar", "horizontal_bar", "donut", "pie", "stacked_bar"})


def _time_key(value: Any, unit: str) -> str | None:
    match = _DATE_PREFIX.match(value.strip()) if isinstance(value, str) else None
    if not match:
        return None
    try:
        day = date(*(int(field) for field in match.groups()))
    except ValueError:
        return None
    if unit == "week":
        day -= timedelta(days=day.weekday())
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
            if page_ev and page_ev.get("total_pages") == 1 and expected_rows == total_records:
                status = "complete"
            else:
                status = "partial"
            channel = "visible_table"
        elif source_kind == "exported_file":
            status = "complete"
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


def _summarize_counts(rows: list[dict[str, Any]], grouped: bool, metric: str = "count") -> dict[str, Any]:
    by_period: dict[str, float] = defaultdict(float)
    by_group: dict[str | None, float] = defaultdict(float)
    for row in rows:
        val = float(row.get("value", row.get("count", 0)) or 0)
        if row.get("period") is not None:
            by_period[str(row["period"])] += val
        if grouped:
            by_group[row.get("group")] += val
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
    if by_group:
        ranked = sorted(by_group.items(), key=lambda pair: (-pair[1], str(pair[0] or "")))
        total = sum(v for v in by_group.values() if v > 0)
        summary["groups"] = [
            {
                "label": label,
                "count": _round_metric(value) if metric == "count" else None,
                "value": _round_metric(value),
                **(
                    {"percent": round((value / total) * 100.0, 2)}
                    if metric in {"count", "sum"} and total > 0 and value >= 0
                    else {}
                ),
            }
            for label, value in ranked[:100]
        ]
        if metric == "count":
            for item in summary["groups"]:
                item.pop("value", None)
        else:
            for item in summary["groups"]:
                item.pop("count", None)
        summary["total_groups"] = len(by_group)
    return summary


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
    clean_metric = str(metric or "count").strip().lower()
    if clean_metric not in _VALID_METRICS:
        raise WorkbenchError(400, "INVALID_METRIC", "统计指标仅支持 count、sum、avg、min 或 max")
    if (bool(date_column) != bool(time_bucket)) or (time_bucket is not None and time_bucket not in _VALID_TIME_BUCKETS):
        raise WorkbenchError(400, "INVALID_TIME_BUCKET", "请同时提供日期列及统计粒度 day、week、month 或 quarter")
    if clean_metric != "count" and not value_column:
        raise WorkbenchError(400, "VALUE_COLUMN_REQUIRED", f"计算 {clean_metric} 时必须指定数值列 value_column")
    if clean_metric == "count" and value_column:
        value_column = None
    if not records:
        raise WorkbenchError(400, "EMPTY_DATASET", "数据集没有记录可供统计")
    for column in (date_column, group_column, value_column):
        if column is not None and (
            not column
            or len(column) > 120
            or not any(resolve_field_path(row, column)[0] for row in records)
        ):
            raise WorkbenchError(400, "ANALYSIS_COLUMN_NOT_FOUND", f"所选统计列 '{column}' 不在已采集的数据中")
    if top_n is not None and (type(top_n) is not int or not 2 <= top_n <= 50):
        raise WorkbenchError(400, "INVALID_TOP_N", "top_n 须为 2 至 50 的整数")
    clean_labels: dict[str, str] = {}
    if value_labels is not None:
        if not isinstance(value_labels, dict) or len(value_labels) > 200:
            raise WorkbenchError(400, "INVALID_VALUE_LABELS", "value_labels 须为最多 200 项的键值映射对象")
        for k, v in value_labels.items():
            key_s = str(k).strip()
            val_s = str(v).strip()
            if key_s and val_s:
                clean_labels[key_s] = val_s[:80]

    counts: Counter[tuple[str | None, str | None]] = Counter()
    numeric_values: dict[tuple[str | None, str | None], list[float]] = defaultdict(list)
    excluded = 0
    for row in records:
        if date_column and time_bucket:
            _, raw_date = resolve_field_path(row, date_column)
            period = _time_key(raw_date, time_bucket)
        else:
            period = None
        if date_column and period is None:
            excluded += 1
            continue
        if group_column:
            _, group = resolve_field_path(row, group_column)
        else:
            group = None
        if isinstance(group, (dict, list)):
            raise WorkbenchError(
                400,
                "INVALID_GROUP_VALUE",
                f"分组列 '{group_column}' 是嵌套对象或数组，请改用其子字段路径（如 {group_column}.deptName）或先用 workbench_inspect_dataset 查看嵌套路径",
            )
        label = (str(group).strip() or None) if group is not None else None
        if label is not None and clean_labels:
            label = clean_labels.get(label, label)
        key = (period, label)
        if clean_metric != "count" and value_column:
            _, raw_val = resolve_field_path(row, value_column)
            num = _parse_numeric(raw_val)
            if num is None:
                excluded += 1
                continue
            numeric_values[key].append(num)
        counts[key] += 1

    if not counts:
        if date_column:
            raise WorkbenchError(400, "NO_DATED_RECORDS", "所选日期列没有可识别的日期")
        raise WorkbenchError(400, "NO_NUMERIC_RECORDS", "所选数值列没有可计算的数值")

    rows: list[dict[str, Any]] = []
    for (period, label), cnt in counts.items():
        if clean_metric == "count":
            val: int | float = cnt
        else:
            vals = numeric_values[(period, label)]
            if clean_metric == "sum":
                val = _round_metric(sum(vals))
            elif clean_metric == "avg":
                val = _round_metric(sum(vals) / len(vals))
            elif clean_metric == "min":
                val = _round_metric(min(vals))
            else:
                val = _round_metric(max(vals))
        row_item: dict[str, Any] = {"period": period, "group": label, "count": cnt}
        if clean_metric != "count":
            row_item["value"] = val
        rows.append(row_item)

    # Fold long tail into "其他" for pure categorical additive metrics when top_n is requested.
    if top_n is not None and not time_bucket and group_column and len(rows) > top_n and clean_metric in {"count", "sum"}:
        rows.sort(key=lambda item: (-float(item.get("value", item["count"])), str(item["group"] or "")))
        head = rows[: top_n - 1]
        tail = rows[top_n - 1 :]
        other_count = sum(int(item["count"]) for item in tail)
        existing_labels = {str(item.get("group") or "") for item in head}
        other_label = "其他汇总" if "其他" in existing_labels else "其他"
        other_row: dict[str, Any] = {"period": None, "group": other_label, "count": other_count}
        if clean_metric != "count":
            other_row["value"] = _round_metric(sum(float(item.get("value", 0)) for item in tail))
        rows = [*head, other_row]

    clean_sort = str(sort_by or "auto").strip().lower()
    if clean_sort == "value_desc":
        rows.sort(key=lambda item: (-float(item.get("value", item["count"])), str(item["group"] or "")))
    elif clean_sort == "value_asc":
        rows.sort(key=lambda item: (float(item.get("value", item["count"])), str(item["group"] or "")))
    elif clean_sort == "label_asc":
        rows.sort(key=lambda item: (str(item["group"] or ""), str(item["period"] or "")))
    elif clean_sort == "period_asc" or time_bucket:
        rows.sort(key=lambda item: (item["period"] or "", item["group"] or ""))
    elif group_column and clean_metric != "count":
        rows.sort(key=lambda item: (-float(item.get("value", item["count"])), str(item["group"] or "")))
    else:
        rows.sort(key=lambda item: (item["period"] or "", item["group"] or ""))

    # Attach exact percent for pure categorical additive breakdowns.
    if not time_bucket and group_column and clean_metric in {"count", "sum"}:
        total_val = sum(float(item.get("value", item["count"])) for item in rows if float(item.get("value", item["count"])) > 0)
        if total_val > 0 and all(float(item.get("value", item["count"])) >= 0 for item in rows):
            for item in rows:
                item["percent"] = round((float(item.get("value", item["count"])) / total_val) * 100.0, 2)

    agg_meta: dict[str, Any] = {
        "date_column": date_column,
        "group_column": group_column,
        "unit": time_bucket,
        "row_count": len(records),
        "excluded_count": excluded,
    }
    if clean_metric != "count" or value_column is not None:
        agg_meta["metric"] = clean_metric
        agg_meta["value_column"] = value_column

    metadata, _, sample = save_dataset(
        session_dir,
        json.dumps(rows, ensure_ascii=False),
        name=name,
        source_app_id=source["source_app_id"],
        source_url=source["source_url"],
        pages_fetched=source["pages_fetched"],
        source_kind="aggregation",
        input_dataset_ids=(dataset_id,),
        aggregation=agg_meta,
    )
    return {
        **metadata,
        "sample_records": sample,
        "summary": _summarize_counts(rows, bool(group_column), metric=clean_metric),
        "coverage": _extract_source_coverage(session_dir, source),
    }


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
        details = metadata["aggregation"]
        rows = raw_rows
    elif metadata["source_kind"] == "sql_query":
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
                return _round_metric(sum(present))
            if metric == "min":
                return _round_metric(min(present))
            if metric == "max":
                return _round_metric(max(present))
            # Weighted average across groups in the period using exact row counts.
            total_w = sum(counts_map.get((period, g), 0) for g in groups if (period, g) in values)
            if total_w <= 0:
                return _round_metric(sum(present) / len(present))
            weighted_sum = sum(float(values[(period, g)]) * counts_map.get((period, g), 0) for g in groups if (period, g) in values)
            return _round_metric(weighted_sum / total_w)

        return {
            "chartType": chosen_type,
            "title": metadata["name"],
            "dateColumn": details["date_column"],
            "unit": details["unit"],
            "metric": metric,
            **({"valueColumn": resolved_value_column} if resolved_value_column else {}),
            "rowCount": details["row_count"],
            "excludedCount": details["excluded_count"],
            **(
                {"total": _round_metric(sum(float(row.get("value", row["count"])) for row in rows))}
                if is_additive
                else {}
            ),
            "coverage": coverage,
            "supportedViews": supported_views,
            "points": [
                {"period": period, "count": _period_point_value(period)}
                for period in periods
            ],
            **(
                {
                    "grouping": {
                        "column": details["group_column"],
                        "series": [
                            {
                                "label": group,
                                "counts": [values.get((period, group), 0) for period in periods],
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
        key=lambda row: (-float(row.get("value", row["count"])), str(row.get("group") or "")),
    )
    if len(sorted_rows) > top_n and metric in {"count", "sum"}:
        head = sorted_rows[: top_n - 1]
        tail = sorted_rows[top_n - 1 :]
        folded_val = _round_metric(sum(float(item.get("value", item["count"])) for item in tail))
        folded_cnt = sum(int(item["count"]) for item in tail)
        existing_labels = {str(item.get("group") or "") for item in head}
        other_label = "其他汇总" if "其他" in existing_labels else "其他"
        sorted_rows = [*head, {"period": None, "group": other_label, "count": folded_cnt, "value": folded_val}]
    elif len(sorted_rows) > 20:
        if metric in {"count", "sum"}:
            raise WorkbenchError(400, "CHART_LIMIT", "分类图表最多展示 20 个分组，请缩小范围或指定 top_n")
        raise WorkbenchError(400, "CHART_LIMIT", "均值/极值图表最多展示 20 个分组，请先缩小范围或通过 SQL 筛选前 20 项")

    raw_vals = [float(item.get("value", item["count"])) for item in sorted_rows]
    additive_non_neg = metric in {"count", "sum"} and all(v >= 0 for v in raw_vals)
    total_val = sum(raw_vals) if additive_non_neg else None
    can_donut = additive_non_neg and total_val is not None and total_val > 0
    categories: list[dict[str, Any]] = []
    for item in sorted_rows:
        val = item.get("value", item["count"])
        pct = round((float(val) / total_val) * 100.0, 2) if total_val and total_val > 0 else None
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
        "title": metadata["name"],
        "groupColumn": details["group_column"],
        "metric": metric,
        **({"valueColumn": resolved_value_column} if resolved_value_column else {}),
        "rowCount": details["row_count"],
        "excludedCount": details["excluded_count"],
        **({"total": _round_metric(total_val)} if total_val is not None else {}),
        "coverage": coverage,
        "supportedViews": supported_views,
        "categories": categories,
    }
