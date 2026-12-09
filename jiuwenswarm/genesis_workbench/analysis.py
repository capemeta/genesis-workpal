"""Deterministic Workbench analytics, counts, charts, and reports over saved datasets."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, timedelta
import json
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Any
from zipfile import ZipFile

from jiuwenswarm.genesis_workbench.datasets import load_dataset, save_dataset
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

_DATE_PREFIX = re.compile(r"^(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?(?=$|[T\s])")
_NUMERIC_CLEAN_RE = re.compile(r"[,，\s¥￥$€%]+")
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
    if target.get("source_kind") == "aggregation" and target.get("input_dataset_ids"):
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
            for label, value in ranked[:12]
        ]
        if metric == "count":
            for item in summary["groups"]:
                item.pop("value", None)
        else:
            for item in summary["groups"]:
                item.pop("count", None)
        summary["total_groups"] = len(by_group)
    return summary


def aggregate_counts(
    session_dir: Path,
    dataset_id: str,
    name: str,
    *,
    group_column: str | None = None,
    date_column: str | None = None,
    time_bucket: str | None = None,
) -> dict[str, Any]:
    """Count source rows with optional grouping and date buckets."""
    return analyze_dataset(
        session_dir,
        dataset_id,
        name,
        group_column=group_column,
        date_column=date_column,
        time_bucket=time_bucket,
        metric="count",
    )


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
) -> dict[str, Any]:
    """Deterministically aggregate a saved dataset by group and/or time bucket."""
    source, records = load_dataset(session_dir, dataset_id)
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
        if column is not None and (not column or len(column) > 120 or not any(column in row for row in records)):
            raise WorkbenchError(400, "ANALYSIS_COLUMN_NOT_FOUND", "所选统计列不在已采集的数据中")
    if top_n is not None and (type(top_n) is not int or not 2 <= top_n <= 50):
        raise WorkbenchError(400, "INVALID_TOP_N", "top_n 须为 2 至 50 的整数")

    counts: Counter[tuple[str | None, str | None]] = Counter()
    numeric_values: dict[tuple[str | None, str | None], list[float]] = defaultdict(list)
    excluded = 0
    for row in records:
        period = _time_key(row.get(date_column), time_bucket) if date_column and time_bucket else None
        if date_column and period is None:
            excluded += 1
            continue
        group = row.get(group_column) if group_column else None
        if isinstance(group, (dict, list)):
            raise WorkbenchError(400, "INVALID_GROUP_VALUE", "分组列需要文本或数值，不能是嵌套字段")
        label = (str(group).strip() or None) if group is not None else None
        key = (period, label)
        if clean_metric != "count":
            num = _parse_numeric(row.get(value_column))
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
        other_row: dict[str, Any] = {"period": None, "group": "其他", "count": other_count}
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


def _load_aggregation(session_dir: Path, dataset_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    metadata, rows = load_dataset(session_dir, dataset_id)
    if metadata["source_kind"] != "aggregation":
        raise WorkbenchError(400, "AGGREGATION_REQUIRED", "请选择统计结果数据集")
    return metadata, rows


def build_chart_spec(
    session_dir: Path,
    dataset_id: str,
    *,
    chart_type: str = "auto",
    top_n: int = 12,
) -> dict[str, Any]:
    """Build a deterministic, declarative chart specification from a saved aggregation."""
    clean_chart_type = str(chart_type or "auto").strip().lower()
    if clean_chart_type not in _VALID_CHART_TYPES:
        raise WorkbenchError(
            400,
            "INVALID_CHART_TYPE",
            "图表类型仅支持 auto、line、bar、horizontal_bar、donut、pie 或 stacked_bar",
        )
    if type(top_n) is not int or not 2 <= top_n <= 20:
        raise WorkbenchError(400, "INVALID_TOP_N", "图表展示项上限 top_n 须为 2 至 20 的整数")

    metadata, rows = _load_aggregation(session_dir, dataset_id)
    details = metadata["aggregation"]
    metric = str(details.get("metric") or "count")
    value_column = details.get("value_column")
    coverage = _extract_source_coverage(session_dir, metadata)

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
        if clean_chart_type in {"donut", "pie"}:
            raise WorkbenchError(400, "CHART_TYPE_INCOMPATIBLE", "时间序列统计请使用折线图或柱状图展示")
        if clean_chart_type == "stacked_bar" and not is_additive:
            raise WorkbenchError(400, "CHART_TYPE_INCOMPATIBLE", "均值或极值指标不支持堆叠柱状图，请使用折线图")
        chosen_type = clean_chart_type
        if chosen_type == "auto":
            chosen_type = "line"
        if is_additive:
            supported_views = ["line", "stacked_bar" if details["group_column"] else "bar", "table"]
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
            **({"valueColumn": value_column} if value_column else {}),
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
        sorted_rows = [*head, {"period": None, "group": "其他", "count": folded_cnt, "value": folded_val}]
    elif len(sorted_rows) > 20:
        raise WorkbenchError(400, "CHART_LIMIT", "分类图表最多展示 20 个分组，请缩小范围或指定 top_n")

    raw_vals = [float(item.get("value", item["count"])) for item in sorted_rows]
    additive_non_neg = metric in {"count", "sum"} and all(v >= 0 for v in raw_vals)
    total_val = sum(raw_vals) if additive_non_neg else None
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
        chosen_type = "donut"
    elif clean_chart_type == "auto":
        if additive_non_neg and 1 <= len(categories) <= 6 and max_label_len <= 10:
            chosen_type = "donut"
        else:
            chosen_type = "horizontal_bar"
    else:
        if clean_chart_type == "donut" and not additive_non_neg:
            chosen_type = "horizontal_bar"
        else:
            chosen_type = clean_chart_type

    supported_views = ["horizontal_bar", "bar", "table"]
    if additive_non_neg:
        supported_views = ["donut", "horizontal_bar", "bar", "table"]
    if chosen_type in supported_views:
        supported_views = [chosen_type, *[v for v in supported_views if v != chosen_type]]

    return {
        "chartType": chosen_type,
        "title": metadata["name"],
        "groupColumn": details["group_column"],
        "metric": metric,
        **({"valueColumn": value_column} if value_column else {}),
        "rowCount": details["row_count"],
        "excludedCount": details["excluded_count"],
        **({"total": _round_metric(total_val)} if total_val is not None else {}),
        "coverage": coverage,
        "supportedViews": supported_views,
        "categories": categories,
    }


def build_count_chart(session_dir: Path, dataset_id: str) -> dict[str, Any]:
    """Describe a chart using only already computed rows (supports time-series and grouped counts)."""
    return build_chart_spec(session_dir, dataset_id, chart_type="auto")


def write_count_report(session_dir: Path, dataset_id: str) -> Path:
    """Publish a Word document based on the same committed aggregation."""
    from docx import Document

    metadata, rows = _load_aggregation(session_dir, dataset_id)
    if len(rows) > 2000:
        raise WorkbenchError(400, "WORD_ROW_LIMIT", "Word 说明最多包含 2000 项统计，请缩小范围或导出表格明细")
    source, _ = load_dataset(session_dir, metadata["input_dataset_ids"][0])
    details = metadata["aggregation"]
    metric = str(details.get("metric") or "count")
    value_column = details.get("value_column")
    folder = session_dir.resolve() / "outputs" / dataset_id
    if folder.resolve() != folder:
        raise WorkbenchError(403, "INVALID_OUTPUT_PATH", "工作台交付文件路径无效")
    folder.mkdir(parents=True, exist_ok=True)
    output = folder / "统计说明.docx"
    unit_labels = {"day": "日", "week": "周（周一开始）", "month": "月", "quarter": "季"}
    metric_labels = {"count": "记录数", "sum": "合计", "avg": "均值", "min": "最小值", "max": "最大值"}
    doc = Document()
    doc.add_heading(metadata["name"], 0)
    doc.add_paragraph(f"来源数据集 {source['name']}（{source['dataset_id']}）")
    if source["source_url"]:
        doc.add_paragraph(f"来源页面 {source['source_url']}")
    coverage = _extract_source_coverage(session_dir, source)
    if coverage["status"] == "complete":
        doc.add_paragraph(
            f"取数覆盖：完整覆盖（共 {coverage['capturedPages']} 页，{coverage['capturedRows']} 条记录）。",
        )
    elif source["source_kind"] == "visible_table":
        doc.add_paragraph("取数范围为采集时当前页的可见表格。")
    elif source["source_kind"] == "vision_extract":
        doc.add_paragraph("取数来源为多模态视觉识别，建议结合原页面复核关键数值。")
    doc.add_paragraph(
        f"源记录 {details['row_count']} 条，纳入统计 {details['row_count'] - details['excluded_count']} 条，"
        f"排除 {details['excluded_count']} 条。",
    )
    if details["unit"]:
        doc.add_paragraph(f"日期列 {details['date_column']}，按{unit_labels[details['unit']]}统计。")
    if details["group_column"]:
        doc.add_paragraph(f"分组维度：{details['group_column']}。")
    summary = _summarize_counts(rows, bool(details["group_column"]), metric=metric)
    if "peak_count" in summary:
        doc.add_paragraph(
            f"覆盖 {summary['first_period']} 至 {summary['last_period']}，"
            f"最高时段为 {summary['peak_count']}，达到峰值的时段有 {summary['tied_peak_periods']} 个。",
        )
    fields: list[tuple[str, str]] = []
    if details["unit"]:
        fields.append(("period", "时间段"))
    if details["group_column"]:
        fields.append(("group", details["group_column"]))
    if metric == "count":
        fields.append(("count", "记录数"))
    else:
        fields.append(("value", f"{value_column or ''}({metric_labels.get(metric, metric)})"))
        fields.append(("count", "样本数"))
    if any("percent" in row for row in rows):
        fields.append(("percent", "占比(%)"))
    table = doc.add_table(rows=1, cols=len(fields))
    table.style = "Table Grid"
    for cell, (_, label) in zip(table.rows[0].cells, fields):
        cell.text = label
    for row in rows:
        for cell, (field, _) in zip(table.add_row().cells, fields):
            value = row.get(field)
            if field == "percent" and value is not None:
                cell.text = f"{value}%"
            else:
                cell.text = str(value) if value is not None else "未填写"
    with TemporaryDirectory(prefix=".pending-", dir=folder) as temp_dir:
        staged = Path(temp_dir) / output.name
        doc.save(staged)
        with ZipFile(staged) as archive:
            if "word/document.xml" not in archive.namelist() or archive.testzip() is not None:
                raise WorkbenchError(500, "INVALID_REPORT", "Word 文件校验失败")
        staged.replace(output)
    return output
