"""Private operands of the verified reader, never an on-disk workflow format."""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import re
from typing import Any, Literal
from urllib.parse import parse_qsl

from pydantic import Field, model_validator

from jiuwenswarm.genesis_automation.compiler import compile_read_checks
from .datasets import sensitive_field
from .flow_contract import check_value
from .skills_recorder import Teaching
from .task_planning import McpRead, TaskIntent, digest
from .verification import Comparison, Metric, StrictModel


def _now() -> datetime:
    return datetime.now(timezone.utc)


def previous_period(day: date, period: str) -> dict[str, str]:
    """Use calendar boundaries in business time, never elapsed 24-hour intervals."""
    end = day if period == "previous_day" else day.replace(day=1)
    start = end - timedelta(days=1)
    if period == "previous_month":
        start = start.replace(day=1)
    return {"start": start.isoformat(), "end_exclusive": end.isoformat()}


class Parameter(StrictModel):
    target: str
    type: Literal["string", "integer", "boolean", "date"]
    mode: Literal["ask", "fixed", "relative_date"]
    value: str | int | bool | None = None
    period: Literal["previous_day", "previous_month"] | None = None
    choices: list[str | int | bool] | None = Field(default=None, min_length=1, max_length=80)

    def input_spec(self) -> dict:
        return {"type": self.type, "required": True, **({"enum": self.choices} if self.choices else {})}


class Reader(StrictModel):
    kind: Literal["api", "mcp"]
    app_id: str
    key_path: str
    grain: str
    items_path: str
    dependency: str = Field(pattern=r"^[a-f0-9]{64}$")
    server: str | None = None
    tool: str | None = None
    page_param: str | None = None


class Operation(StrictModel):
    kind: Literal["metric", "compare", "detail", "docx", "xlsx", "pptx", "chart"]
    metric: Metric | None = None
    comparisons: list[Comparison] = Field(default_factory=list)


class ReadPlan(StrictModel):
    name: str
    sources: list[Reader] = Field(min_length=1, max_length=2)
    parameters: list[Parameter] = Field(max_length=80)
    goals: list[Operation] = Field(min_length=1, max_length=16)
    exclusions: list[str]
    context: list[str]
    detail_schema: str | None = None
    destination: Literal["local"] = "local"
    checks: list[str]
    teaching: Teaching | None = None
    time_zone: str = "UTC"
    timeout_ms: int | None = Field(default=None, ge=1000, le=45000)

    def calendar(self) -> dict | None:
        periods = {p.target.split(".")[0]: p.period for p in self.parameters if p.period}
        if not periods:
            return None
        today = _now().astimezone(ZoneInfo(self.time_zone)).date()
        return {
            "time_zone": self.time_zone, "business_date": today.isoformat(),
            "ranges": {goal: {"period": period, **previous_period(today, period)} for goal, period in periods.items()},
        }

    def bind(self, values: dict, calendar: dict | None) -> dict:
        if set(values) != {p.target for p in self.parameters if p.mode == "ask"}:
            raise ValueError("Input slots changed")
        result = {}
        for param in self.parameters:
            if param.period:
                goal, endpoint = param.target.split(".")
                if calendar is None or calendar["ranges"][goal]["period"] != param.period:
                    raise ValueError("Missing calendar binding")
                value = calendar["ranges"][goal]["start" if endpoint == "from_date" else "end_exclusive"]
            else:
                value = values[param.target] if param.mode == "ask" else param.value
            check_value(param.input_spec(), value, param.target)
            result[param.target] = value
        return result

    @model_validator(mode="after")
    def validate_recipe(self) -> "ReadPlan":
        if self.teaching:
            if len(self.sources) != 1 or self.sources[0].kind != "api":
                raise ValueError("A demonstration is scoped to a single browser source")
            self.teaching.check_mapping({p.target: p.type for p in self.parameters if p.mode == "ask"})
        required = compile_read_checks([op.kind for op in self.goals], len(self.sources))
        try:
            ZoneInfo(self.time_zone)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("Unknown business time zone") from exc
        periods = {p.target: p.period for p in self.parameters if p.period}
        for parameter in self.parameters:
            if (parameter.mode == "relative_date") != bool(parameter.period):
                raise ValueError("Missing or unexpected period")
            if parameter.choices:
                if parameter.mode != "ask" or len(set(parameter.choices)) != len(parameter.choices):
                    raise ValueError("Ambiguous choices")
                for choice in parameter.choices:
                    check_value(parameter.input_spec(), choice, parameter.target)
                    if isinstance(choice, str) and not _portable(choice):
                        raise ValueError("Unsafe choice")
            role, _, key = parameter.target.partition(".")
            if not key or not re.fullmatch(r"[sg][1-9][0-9]?", role):
                raise ValueError("Invalid parameter target")
            index = int(role[1:]) - 1
            if role.startswith("g"):
                if (index >= len(self.goals) or not self.goals[index].metric or not self.goals[index].metric.date_column
                        or key not in {"from_date", "until_date"} or parameter.type != "date"):
                    raise ValueError("Invalid metric parameter")
            elif (index >= len(self.sources) or parameter.type == "date" or sensitive_field(key)
                  or self.sources[index].kind == "api" and parameter.type != "string"):
                raise ValueError("Invalid source parameter")
            if parameter.period and (not role.startswith("g") or any(
                periods.get(role + "." + endpoint) != parameter.period for endpoint in ("from_date", "until_date")
            )):
                raise ValueError("Both metric endpoints must use the same period")
            if parameter.mode == "fixed":
                value = parameter.value
                check_value(parameter.input_spec(), value, parameter.target)
                if (value is None or _type(value) != ("string" if parameter.type == "date" else parameter.type)
                        or isinstance(value, str) and not _portable(value)
                        or parameter.type == "date" and date.fromisoformat(value).isoformat() != value):
                    raise ValueError("Invalid fixed value")
        if (self.checks != required or len({p.target for p in self.parameters}) != len(self.parameters)
                or any((p.mode == "fixed") != (p.value is not None) for p in self.parameters)
                or any((op.kind == "metric") != bool(op.metric) or (op.kind == "compare") != bool(op.comparisons)
                       for op in self.goals)):
            raise ValueError("Invalid read recipe")
        for text in [self.name, *self.context, *self.exclusions]:
            if not _portable(text):
                raise ValueError("Unsafe task label")
        if any(text in self.name for text in self.context + self.exclusions):
            raise ValueError("The task name overlaps a restriction")
        return self

    def recheck_sources(self, intent: TaskIntent, targets: dict, origins: dict, catalog: list[dict]) -> None:
        for source, reader in zip(intent.sources, self.sources, strict=True):
            if isinstance(source, McpRead):
                continue
            item, _, _ = _locate(reader, source.scope_filters, targets, origins, catalog)
            if item["tab_id"] != source.tab_id or item["reqId"] != source.req_id:
                raise ValueError("Source changed")

    def prompt(self) -> str:
        return "\n".join([self.name, *self.context, *self.exclusions])


def _portable(value: str) -> bool:
    # Never persist a session reference, a captured address or an executable body.
    return not (sensitive_field(value) or re.search(
        r"://|(?:^|\s)/|[a-z]:[\\/]|[/\\]{2}|(?:tab|ds|wb|wbi|wbt|run_req)_[\w-]+|[a-f0-9]{32,}|[\x00-\x1f]", value, re.I,
    ))


def _type(value: Any) -> str:
    return {bool: "boolean", str: "string", int: "integer"}[type(value)]


def _locate(reader: Reader, scope: dict, targets: dict, origins: dict, catalog: list[dict]) -> tuple[dict, str, str]:
    """Match only an observed GET. The desktop collector independently checks the full query."""
    matches = []
    for item in catalog:
        path = item["urlPath"]
        if (targets.get(item["tab_id"]) != reader.app_id or item["method"].upper() != "GET"
                or not path.startswith("/") or item["itemsPath"] != reader.items_path):
            continue
        query = parse_qsl(item["trial_query"], keep_blank_values=True, max_num_fields=64, errors="strict")
        # Only the exact pagination slot may vary independently of the verified scope.
        page = reader.page_param or "page"
        if len(dict(query)) != len(query) or page in scope:
            continue
        if {k: v for k, v in query if k != page} != scope:
            continue
        for origin in origins.get(reader.app_id, []):
            if digest(origin + path) == reader.dependency:
                matches.append((item, origin, path))
    if len(matches) != 1:
        raise ValueError("Expected one current read target")
    return matches[0]
