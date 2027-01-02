"""Turn-local proof obligations. Only host records can satisfy an explicit contract."""

from dataclasses import dataclass, field, replace
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
import unicodedata
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from jiuwenswarm.genesis_workbench.datasets import (
    ReadResult,
    is_clean_observed_aggregation,
    load_dataset,
    sensitive_field,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.measurement import (
    DEFAULT_PERCENT_DECIMALS,
    MAX_PERCENT_DECIMALS,
    MIN_PERCENT_DECIMALS,
    format_percent,
)


if TYPE_CHECKING:
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent, TabReadPlan
    from .collection_state import ReadTask


@dataclass(frozen=True)
class RequestHints:
    """Conservative text hints for missing evidence, never authority to act or verify."""

    advice: bool
    full_scope: bool
    reconcile: bool
    count: bool
    metric: bool
    action: bool
    charts: bool
    formats: frozenset[str]


def request_hints(prompt: str) -> RequestHints:
    """Keep instructions separate from questions and exclusions within the same turn."""
    text = unicodedata.normalize("NFKC", prompt).casefold()
    clauses = re.split(r"[,，;。!?\n]+|然后|接着|并且|同时请|再帮我|\b(?:and then|then|but)\b", text)
    work = []
    advice = False
    for clause in clauses:
        part = clause.strip()
        if not part:
            continue
        # Ignore a negated instruction only up to the next positive request.
        part = re.sub(
            r"(?:不要|不用|无需|^(?:请)?别|不需要|禁止|\b(?:do not|don't|no need to|without)\b)"
            r"[^,;。!?\n]*?(?=只需|只要|只想|只告诉我|请|帮我|改为|而是|并生成|\binstead\b|$)", " ", part,
        ).strip()
        if not part:
            continue
        instructional = re.search(
            r"^(?:请问|请|我想知道|能否)?(?:什么叫|如何|怎么|怎样|为什么|解释|说明|只想了解|仅说明)"
            r"|(?:怎么用|是什么意思|有什么用|什么用途|有什么区别|的用途|在哪里)$"
            r"|^(?:how (?:do|can|should|would|to)\b|why\b|what does\b|where (?:is|can)\b)", part,
        )
        if instructional and not re.search(r"(?:并|再|顺便|并且)(?:请|帮我|执行|生成|提交|导出)|\band (?:please|also)\b", part):
            advice = True
            continue
        work.append(part)
    active = " ".join(work)

    def has(pattern: str) -> bool:
        return bool(re.search(pattern, active))

    delivery = has(r"生成|导出|交付|报告|文档|报表|文件|输出|附一份|\b(?:generate|make|export|deliver|report|document|create|save|file)\b")
    formats = set()
    for fmt, brand in (("docx", "word"), ("xlsx", "excel"), ("pptx", "ppt|powerpoint")):
        tokens = f"{fmt}|{brand}" if delivery else fmt
        if has(rf"(?<![a-z0-9_])(?:{tokens})(?![a-z0-9_])"):
            formats.add(fmt)
    count = has(r"多少(?:条|笔|行|个|项|份|单|页)|总数|条数|笔数|记录数|\b(?:how many|count|number of)\b")
    metric = has(r"汇总|合计|计算|总额|求和|平均|分组|按.{1,24}统计|\b(?:sum|average|calculate|aggregate|group by)\b")
    dataset = count or metric or has(
        r"统计|记录|订单|明细|数据|工单|申请|分页|采集|导出|报表|对账|"
        r"\b(?:records?|rows?|pages?|data|entries|orders?|tickets?|reports?|export)\b"
    )
    return RequestHints(
        advice=advice and not active,
        full_scope=has(r"全量|每一(?:条|页|笔)|一条不漏|\bcomplete list\b") or (
            dataset and has(r"所有|全部|从头到尾|\b(?:all|every|entire)\b")
        ),
        reconcile=has(r"对账|逐键逐值|逐笔核对|核对(?:两个|两套|两份|双方)|\breconcil(?:e|iation)\b"),
        count=count or has(r"统计"),
        metric=metric,
        action=has(r"送审|提交|审批通过|发送|发给|整理成表格|上报|转账|删除|付款|上传|已办结|导出|生成报告"
                   r"|\b(?:submit|approve|send|delete|upload|export|transfer|pay)\b"),
        charts=has(r"图表|折线图|柱状图|饼图|\bcharts?\b"),
        formats=frozenset(formats),
    )


def claims_execution(answer: str) -> bool:
    """Veto unsupported claims without treating a conditional status label as a receipt."""
    text = unicodedata.normalize("NFKC", answer).casefold()
    claim = (
        r"已(?:经)?(?:帮你|为您|为你|全部)?(?:成功)?(?:受理|送审|完成|提交|发送|审批|通过|上报|付款|生成|交付|删除|导出|核验|核对)"
        r"|审批通过|提交成功|处理完毕|\b(?:submitted|approved|delivered|verified|completed|exported|sent)\b"
    )
    # Explanations can quote a hypothetical UI state. Ignore only the label,
    # not any independent claim in the rest of the sentence.
    text = re.sub(r"(?:若|如果|当)(?:页面|系统)?(?:上)?(?:显示|提示|出现)[“「\"]?(?:" + claim + ")", "", text)
    text = re.sub(r"(?:没有证据确认|无法确认)是否已提交", "", text)
    return bool(re.search(claim, text))


def group_preview(rows) -> dict:
    """Serialize only bounded display values, keeping Office and JS precision identical."""
    items = []
    for row in rows:
        if len(items) >= 100:
            break
        items.append({
            "period": str(row.get("period") or ""), "label": row.get("group"),
            "value": str(row.get("value", row["count"])),
        })
    return {"items": items, "count": len(rows)}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, str_min_length=1, str_max_length=240)


class Source(StrictModel):
    app_id: str
    tab_id: str = Field(pattern=r"^tab_[0-9a-f]{32}$")
    url: str
    scope_values: dict[str, Annotated[str, Field(min_length=0, max_length=80)]] = Field(max_length=32)
    scope_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    grain: str
    key_path: str


class PathBinding(StrictModel):
    field_paths: str | None = Field(default=None, max_length=4096)

    def validate_paths(self, columns: list[str | None]) -> None:
        if self.field_paths is None:
            return
        paths = json.loads(self.field_paths)
        dotted = [c for c in columns if c and "." in c]
        if not dotted or not isinstance(paths, list) or len(paths) != len(dotted):
            raise ValueError("Unexpected field paths")
        for path, column in zip(paths, dotted):
            if (not isinstance(path, list) or not all(isinstance(key, str) and key for key in path)
                    or ".".join(path) != column):
                raise ValueError("Invalid field identity")


class Metric(PathBinding):
    metric: Literal["count", "sum", "avg", "min", "max", "ratio"]
    group_column: str | None = None
    value_column: str | None = None
    unit_column: str | None = None
    denominator_column: str | None = None
    date_column: str | None = None
    time_bucket: Literal["day", "week", "month", "quarter"] | None = None
    from_date: str | None = None
    until_date: str | None = None
    input_unit: str | None = None
    measure_unit: str | None = None
    percent_decimals: int | None = Field(default=None, ge=MIN_PERCENT_DECIMALS, le=MAX_PERCENT_DECIMALS)

    @model_validator(mode="after")
    def validate_metric(self) -> "Metric":
        if ((self.metric != "count") != bool(self.value_column)
                or (self.metric == "ratio") != bool(self.denominator_column)
                or self.denominator_column and self.denominator_column == self.value_column
                or bool(self.date_column) != bool(self.time_bucket)):
            raise ValueError("Invalid metric operands")
        for bound in (self.from_date, self.until_date):
            if bound and (not self.date_column or date.fromisoformat(bound).isoformat() != bound):
                raise ValueError("Invalid date")
        if self.from_date and self.until_date and self.from_date >= self.until_date:
            raise ValueError("Empty interval")
        self.validate_paths(list(dict.fromkeys([
            self.date_column, self.group_column, self.value_column, self.denominator_column, self.unit_column,
        ])))
        return self


class Comparison(PathBinding):
    left: str
    right: str
    type: Literal["decimal", "text"]
    left_unit: str | None = None
    right_unit: str | None = None

    @model_validator(mode="after")
    def validate_comparison(self) -> "Comparison":
        self.validate_paths([self.left, self.right, self.left_unit, self.right_unit])
        if bool(self.left_unit) != bool(self.right_unit):
            raise ValueError("Unpaired units")
        return self


class TaskContract(StrictModel):
    version: Literal[2]
    sources: list[Source] = Field(min_length=1, max_length=2)
    metrics: list[Metric] = Field(default_factory=list, max_length=10)
    comparisons: list[Comparison] = Field(default_factory=list, max_length=10)
    formats: list[Literal["docx", "xlsx", "pptx"]] = Field(default_factory=list, max_length=3)
    charts: bool = False
    detail_schema: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @classmethod
    def parse(cls, raw: Any) -> "TaskContract | None":
        if raw is None:
            return None
        try:
            plan = cls.model_validate(raw)
            if (type(raw["version"]) is not int or bool(plan.comparisons) != (len(plan.sources) == 2)
                    or len({source.tab_id for source in plan.sources}) != len(plan.sources)
                    or len(set(plan.metrics)) != len(plan.metrics)
                    or len(set(plan.comparisons)) != len(plan.comparisons)
                    or (plan.metrics and plan.comparisons) or (plan.charts and not plan.metrics)
                    or (not plan.metrics and not plan.comparisons and set(plan.formats) - {"xlsx"})
                    or bool(plan.detail_schema) != (not plan.metrics and not plan.comparisons)
                    or len(set(plan.formats)) != len(plan.formats)):
                raise ValueError
            return plan
        except (ValidationError, ValueError, TypeError) as exc:
            raise WorkbenchError(400, "INVALID_TASK_CONTRACT", "无法核实任务要求，请重新选择范围和指标。") from exc


@dataclass
class TurnEvidence:
    """Keep identity, data, calculations and delivery separate from model text."""

    contract: TaskContract | None = None
    sources: dict[str, dict[str, Any]] = field(default_factory=dict)
    results: dict[str, dict[str, Any]] = field(default_factory=dict)
    outputs: dict[str, set[str]] = field(default_factory=dict)
    charts: set[str] = field(default_factory=set)
    embedded: set[str] = field(default_factory=set)
    count_observed: bool = False
    pending_operations: dict[str, tuple[str, str]] = field(default_factory=dict)
    failed_tools: set[str] = field(default_factory=set)

    intent: "TaskIntent | None" = None
    turn_id: str = ""
    deliveries: list[dict[str, Any]] = field(default_factory=list)
    checked_datasets: dict[str, str] = field(default_factory=dict)
    navigation_via_spa_click: bool = False
    app_names: dict[str, str] = field(default_factory=dict)
    field_labels: dict[str, str] = field(default_factory=dict)
    fill_plan_target_tab: str | None = None
    fill_plan_count: int = 0
    reconciled_sources: dict[str, str] = field(default_factory=dict)
    external_web_browsing: bool = False
    planned_inputs: list["ReadTask"] = field(default_factory=list)

    def covers_tabs(self, plans: list["TabReadPlan"]) -> bool:
        """Require one host-bound position per alias, even when two reads share a tab."""
        assigned = [
            key for task in self.planned_inputs for key in ([task.successor] if task.successor else task.ids)
        ]
        if len(assigned) != len(set(assigned)):
            return False
        return bool(plans) and len(plans) == len(self.planned_inputs) and all(
            task.alias == plan.alias and (not plan.tab_id or task.tab == plan.tab_id)
            and task.settled and not task.active and not task.hard and task.ids
            and all(key in self.sources and task.accepts(self.sources[key])
                    for key in ([task.successor] if task.successor else task.ids))
            for plan, task in zip(plans, self.planned_inputs)
        )

    def record_output(self, artifact: dict[str, Any], ids: list[str]) -> None:
        if not re.fullmatch(r"[a-f0-9]{64}", str(artifact.get("delivery_sha256"))) or not artifact.get("checked_artifact_ref"):
            return
        fmt = Path(artifact["file_path"]).suffix.lower().lstrip(".")
        self.deliveries.append({
            "format": fmt, "ref": artifact["checked_artifact_ref"], "sha256": artifact["delivery_sha256"],
            "dataset_ids": list(ids), "embedded": list(artifact.get("embedded_dataset_ids", [])),
        })
        self.outputs.setdefault(fmt, set()).update(ids)
        self.embedded.update(artifact.get("embedded_dataset_ids", []))

    @staticmethod
    def _binding(meta: dict[str, Any]) -> dict[str, Any]:
        proof = meta.get("collection") or {}
        return {
            "app_id": meta.get("source_app_id"), "tab_id": meta.get("source_tab_id"),
            "url": meta.get("source_url"), "scope_digest": proof.get("scope_digest"),
            "scope_values": proof.get("scope_values"), "grain": proof.get("grain"), "key_path": proof.get("key_path"),
        }

    @staticmethod
    def _metric(evidence: dict[str, Any]) -> dict[str, Any]:
        actual = {**evidence["definition"], "measure_unit": evidence.get("measure_unit"), "input_unit": evidence.get("input_unit")}
        return {key: actual[key] for key in Metric.model_fields if actual.get(key) is not None}

    def _candidate(self) -> dict[str, Any] | None:
        """Offer a repeatable scope for explicit confirmation on a future turn only."""
        if not self.sources or len(self.sources) > 2 or len(self.results) > 10:
            return None
        first = next(iter(self.results.values()), {})
        sources = [self._binding(self.sources.get(key, {})) for key in first.get("input_dataset_ids") or self.sources]
        metrics, comparisons = [], []
        for meta in self.results.values():
            evidence = meta.get("derivation") or {}
            definition = evidence.get("definition") or {}
            if meta.get("source_kind") == "reconciliation":
                comparisons = definition.get("value_fields")
            else:
                metrics.append(self._metric(evidence))
        try:
            plan = TaskContract.parse({
                "version": 2, "sources": sources, "metrics": metrics, "comparisons": comparisons,
                "detail_schema": None if self.results else next(iter(self.sources.values())).get("schema_digest"),
                "charts": bool(self.charts or self.embedded), "formats": sorted(self.outputs),
            })
        except WorkbenchError:
            return None
        if plan and not replace(self, contract=plan)._missing("", True):
            return plan.model_dump(exclude_none=True)
        return None

    def required_results(self) -> list[str] | None:
        plan = self.contract
        if not plan:
            return None
        ordered = []
        for source in plan.sources:
            matches = []
            for key, meta in self.sources.items():
                if (ReadResult.from_dataset(meta).scope == "snapshot"
                        and self._binding(meta) == source.model_dump()):
                    matches.append(key)
            if len(matches) != 1:
                return None
            ordered.append(matches[0])
        if len(set(ordered)) != len(ordered) or set(ordered) != set(self.sources):
            return None
        if not plan.metrics and not plan.comparisons:
            fields = self.sources[ordered[0]].get("field_coverage") or {}
            if self.results or fields.get("status") != "complete" or self.sources[ordered[0]].get("schema_digest") != plan.detail_schema:
                return None
            return ordered
        if len(self.results) != (1 if plan.comparisons else len(plan.metrics)):
            return None
        required = []
        for key, meta in self.results.items():
            evidence = meta.get("derivation") or {}
            if (evidence.get("status") != "verified" or meta.get("input_dataset_ids") != ordered
                    or evidence.get("input_digests") != [self.sources[item].get("records_sha256") for item in ordered]):
                return None
            definition = evidence["definition"]
            if plan.comparisons:
                if (meta["source_kind"] != "reconciliation" or meta["cardinality"] != "one_to_one"
                        or meta["join_fields"] != [source.key_path for source in plan.sources]
                        or definition["value_fields"] != [item.model_dump(exclude_none=True) for item in plan.comparisons]):
                    return None
            elif meta["source_kind"] != "aggregation":
                return None
            required.append(key)
        actual = [self._metric(item["derivation"]) for item in self.results.values()]
        if any(metric.model_dump(exclude_none=True) not in actual for metric in plan.metrics):
            return None
        return required or None

    def _missing(self, prompt: str, has_answer: bool) -> list[str]:
        # Text hints can only withhold a verdict. They cannot create one in any language.
        required = self.required_results()
        formats = set(self.contract.formats if self.contract else ())
        charts = bool(self.contract and self.contract.charts)
        hints = (
            None
            if self.contract or self.intent or self.external_web_browsing
            else request_hints(prompt)
        )
        if hints:
            formats.update(hints.formats)
            charts = hints.charts
        missing = sorted(fmt for fmt in formats if not self.outputs.get(fmt)
                         or (required and not set(required).issubset(self.outputs[fmt])))
        if charts:
            plotted = self.embedded if ({"docx", "pptx"} & formats) else self.charts | self.embedded
            chartable = {
                key for key in (required or ())
                if (
                    (self.results.get(key, {}).get("derivation") or {}).get("definition", {}).get("group_column")
                    or (self.results.get(key, {}).get("derivation") or {}).get("definition", {}).get("time_bucket")
                )
            }
            expected_charts = chartable or set(required or ())
            if not plotted or (expected_charts and not expected_charts.issubset(plotted)):
                missing.append("chart")
        if self.intent:
            missing.extend(self.intent.gaps(self))
            if (
                self.intent.route == "multi_source"
                and len(self.intent.tab_plans) >= 2
                and self.intent.fill_target is None
                and not any(
                    str(r.get("source_kind") or "") in {"sql_query", "reconciliation", "aggregation"}
                    for r in self.results.values()
                )
            ):
                missing.append("metric")
        if hints and hints.action and not (self.sources or self.results or self.outputs):
            missing.append("execution")
        if (len({item["ref"] for item in self.deliveries}) != len(self.deliveries)
                or self.sources.keys() & self.results.keys()):
            missing.append("scope")
        if self.failed_tools or self.pending_operations or not has_answer:
            missing.append("execution")
        if self.contract and not required:
            missing.append("scope")
        if hints and hints.reconcile and not any(r["source_kind"] == "reconciliation" for r in self.results.values()):
            missing.append("scope")
        if hints and (hints.metric or (hints.count and not self.count_observed)):
            if not any(item["source_kind"] == "aggregation" for item in self.results.values()):
                missing.append("metric")
        if required and (set(self.outputs) - formats or not self.charts.issubset(required) or any(
            not ids or not ids.issubset(required) for ids in self.outputs.values()
        )):
            missing.append("scope")
        if required and (
            any(not item["dataset_ids"] or not set(item["dataset_ids"]).issubset(required)
                or not set(item["embedded"]).issubset(item["dataset_ids"]) for item in self.deliveries)
            or any(not any(item["format"] == fmt and key in item["dataset_ids"] for item in self.deliveries)
                   for fmt in formats for key in required)
            or not charts and (self.charts or self.embedded)
        ):
            missing.append("scope")
        return list(dict.fromkeys(missing))

    def evaluate(self, directory: Path, prompt: str, has_answer: bool) -> dict[str, Any]:
        missing = self._missing(prompt, has_answer)
        facts = []
        sql_summaries: list[dict[str, Any]] = []
        is_multi_source = bool(self.intent is not None and self.intent.route == "multi_source")
        self.checked_datasets.clear()
        for key, meta in (self.sources | self.results).items():
            stored, rows = load_dataset(directory, key)
            if (not meta.get("records_sha256") or stored.get("records_sha256") != meta["records_sha256"]
                    or any(stored.get(k) != meta.get(k) for k in (
                        "source_kind", "source_url", "source_app_id", "source_tab_id", "collection",
                        "input_dataset_ids", "derivation", "join_fields", "cardinality", "field_coverage", "schema_digest",
                    ))):
                raise WorkbenchError(409, "WORKBENCH_EVIDENCE_CHANGED", "数据证据已变化，请重新采集。")
            if key in self.sources and stored.get("coverage") != meta.get("coverage"):
                raise WorkbenchError(409, "WORKBENCH_EVIDENCE_CHANGED", "来源覆盖范围已变化，请重新采集。")
            # The in-memory tool result may include presentation fields omitted on disk.
            self.checked_datasets[key] = sha256(json.dumps(
                stored, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest()
            result = stored.get("derivation") or {}
            is_verified_fact = result.get("status") == "verified"
            is_observed_fact = not self.contract and is_clean_observed_aggregation(stored, self.sources, self.results)
            if is_multi_source and key in self.results and stored.get("source_kind") == "sql_query" and len(sql_summaries) < 4:
                sql_summaries.append(self._build_sql_summary(key, stored, rows))
            if is_verified_fact or is_observed_fact:
                definition = result["definition"]
                grouped = definition.get("group_column") or definition.get("time_bucket")
                if is_verified_fact and grouped and len(rows) > 100 and key not in self.outputs.get("xlsx", set()):
                    if "xlsx" not in missing:
                        missing.append("xlsx")
                val_col = definition.get("value_column")
                grp_col = definition.get("group_column")
                val_label = self.field_labels.get(val_col) if isinstance(val_col, str) else None
                grp_label = self.field_labels.get(grp_col) if isinstance(grp_col, str) else None
                raw_pd = definition.get("percent_decimals")
                percent_decimals = (
                    raw_pd
                    if type(raw_pd) is int and MIN_PERCENT_DECIMALS <= raw_pd <= MAX_PERCENT_DECIMALS
                    else None
                )
                eff_decimals = percent_decimals if percent_decimals is not None else DEFAULT_PERCENT_DECIMALS
                shares: list[str] | None = None
                if grouped and not definition.get("time_bucket") and rows:
                    preview_slice = rows[:100]
                    if all(row.get("percent") is not None for row in preview_slice):
                        shares = [format_percent(row["percent"], eff_decimals) for row in preview_slice]
                facts.append({
                    **({"breakdown": group_preview(rows)} if grouped else {}),
                    **({"shares": shares} if shares else {}),
                    **({"percent_decimals": percent_decimals} if percent_decimals is not None else {}),
                    "dataset_id": key, "metric": definition.get("metric", "reconciliation"),
                    "definition": definition.get("value_fields") or self._metric(result),
                    "inputs": meta["input_dataset_ids"], "input_digests": result["input_digests"],
                    "digest": stored["records_sha256"],
                    "field": val_col, "group": grp_col,
                    **({"field_label": val_label} if val_label and val_label != val_col else {}),
                    **({"group_label": grp_label} if grp_label and grp_label != grp_col else {}),
                    "unit": result.get("measure_unit"), "total": str(result.get("total", "")),
                    "numerator": str(result["numerator"]) if result.get("numerator") is not None else None,
                    "denominator": str(result["denominator"]) if result.get("denominator") is not None else None,
                    "comparisons": [item["left"] for item in definition.get("value_fields", [])],
                })
        if len(sql_summaries) > 1 and any(item.get("total_records", 0) > 0 for item in sql_summaries):
            sql_summaries = [item for item in sql_summaries if item.get("total_records", 0) > 0]
        status = "incomplete" if missing else "verified" if self.contract else (
            "observed" if self.sources or self.results or self.outputs or self.count_observed else "reply"
        )
        scopes = [{
            "dataset_id": key, "app": meta.get("source_app_id"),
            **({"app_name": self.app_names[meta["source_app_id"]]}
               if isinstance(meta.get("source_app_id"), str) and meta["source_app_id"] in self.app_names else {}),
            "url": meta.get("source_url"),
            "binding": self._binding(meta), "digest": meta["records_sha256"],
            "schema_digest": meta.get("schema_digest"),
            "field_status": (meta.get("field_coverage") or {}).get("status", "unknown"),
            "rows": meta["total_records"], "filters": (meta.get("collection") or {}).get("scope_fields", []),
        } for key, meta in self.sources.items()]
        plan = self.contract.model_dump(exclude_none=True) if self.contract else None
        return {
            **({"goals": [goal.quote for goal in self.intent.goals]} if self.intent else {}),
            **({"navigation_via_spa_click": True} if self.navigation_via_spa_click else {}),
            "version": 2, "turn_id": self.turn_id, "status": status, "missing": missing,
            "facts": facts, "sources": scopes, "deliveries": self.deliveries, "charts": sorted(self.charts),
            **({"sql_summaries": sql_summaries} if sql_summaries else {}),
            "contract": plan, "contract_digest": sha256(json.dumps(
                plan, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
            ).encode()).hexdigest() if plan else None,
            "candidate": self._candidate() if status == "observed" and (not self.intent or self.intent.route == "data") else None,
        }

    def _build_sql_summary(self, dataset_id: str, stored: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
        """Build a host-signed desensitized SQL summary for ``route='multi_source'``."""
        raw_cols = [
            str(col)[:80] for col in (stored.get("columns") or [])
            if isinstance(col, str) and col.strip() and not sensitive_field(col)
        ][:20]
        if not raw_cols and rows:
            raw_cols = [
                str(col)[:80] for col in rows[0].keys()
                if isinstance(col, str) and col.strip() and not sensitive_field(col)
            ][:20]
        preview_rows: list[dict[str, str | int | float | None]] = []
        for row in rows[:20]:
            if not isinstance(row, dict):
                continue
            item: dict[str, str | int | float | None] = {}
            for col in raw_cols:
                val = row.get(col)
                if val is None or isinstance(val, (int, float)) and not isinstance(val, bool):
                    item[col] = val
                elif isinstance(val, bool):
                    item[col] = "true" if val else "false"
                else:
                    item[col] = str(val)[:120]
            preview_rows.append(item)
        # Resolve leaf source datasets transitively so chained SQL queries (ds_sql_2 -> ds_sql_1 -> [ds_a, ds_b])
        # still report accurate source provenance, captured_at timestamps, and partial coverage warnings.
        raw_inputs = stored.get("input_dataset_ids") if isinstance(stored.get("input_dataset_ids"), list) else []
        leaf_source_ids: list[str] = []
        queue = list(raw_inputs)
        visited: set[str] = set()
        while queue and len(visited) < 32:
            cur_id = queue.pop(0)
            if not isinstance(cur_id, str) or cur_id in visited:
                continue
            visited.add(cur_id)
            if cur_id in self.sources:
                leaf_source_ids.append(cur_id)
            elif cur_id in self.results:
                parent_meta = self.results[cur_id]
                parent_inputs = parent_meta.get("input_dataset_ids") if isinstance(parent_meta, dict) else None
                if isinstance(parent_inputs, list):
                    queue.extend(parent_inputs)
        source_notes: list[dict[str, Any]] = []
        seen_src: set[str] = set()
        for src_id in leaf_source_ids or list(self.sources.keys()):
            if src_id in seen_src:
                continue
            src_meta = self.sources.get(src_id)
            if not isinstance(src_meta, dict):
                continue
            seen_src.add(src_id)
            src_app_id = str(src_meta.get("source_app_id") or "")
            src_app_name = (
                str(src_meta.get("source_app_name") or "").strip()
                or self.app_names.get(src_app_id, "")
                or src_app_id
                or "未知系统"
            )[:80]
            cov = src_meta.get("coverage") if isinstance(src_meta.get("coverage"), dict) else {}
            cov_status = str(cov.get("status") or "unknown")
            cov_reason = str(cov.get("reason") or "").strip()[:64]
            raw_expected = cov.get("expected_rows")
            expected_rows = raw_expected if type(raw_expected) is int and raw_expected >= 0 else None
            src_rows_count = int(src_meta.get("total_records") or 0)
            src_pages_fetched = int(src_meta.get("pages_fetched") or 1)
            suspected_single_page_cap = bool(
                src_pages_fetched == 1
                and cov_status == "unknown"
                and src_rows_count in {10, 15, 20, 25, 30, 50, 100}
            )
            note: dict[str, Any] = {
                "dataset_id": src_id,
                "app_name": src_app_name,
                "captured_at": str(src_meta.get("created_at") or ""),
                "rows": src_rows_count,
                "expected_rows": expected_rows,
                "coverage_status": cov_status if cov_status in {"complete", "partial", "unknown"} else "unknown",
                **({"coverage_reason": cov_reason} if cov_reason else {}),
                **({"suspected_single_page_cap": True} if suspected_single_page_cap else {}),
            }
            if isinstance(src_meta.get("source_menu_path"), list) and src_meta["source_menu_path"]:
                note["menu_path"] = [str(seg)[:60] for seg in src_meta["source_menu_path"][:5] if seg]
            source_notes.append(note)
        return {
            "dataset_id": dataset_id,
            "name": str(stored.get("name") or dataset_id)[:120],
            "total_records": int(stored.get("total_records") or len(rows)),
            "columns": raw_cols,
            "preview_rows": preview_rows,
            "source_notes": source_notes,
        }
