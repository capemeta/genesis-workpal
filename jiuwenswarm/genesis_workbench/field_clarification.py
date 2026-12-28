"""Single-slot pre-execution field clarification state machine & crash-safe consumption (Round 4B).

Implements §6.1–6.3 and G3-01..06, G3-09..11, G4-06:
- Emits structured clarification cards ONLY when two candidate data plans agree on ordered sources,
  scope, exclusions, deliverables, and metric shapes, differing in EXACTLY ONE metric slot & role
  on the same authorized source with distinguishable live column labels.
- Persists at most one active `pending_clarification.json` per session with strict UTC expiry (10 min).
- Enforces atomic 3-step consumption (`pending -> consuming -> answered`) under session execution lock
  so double-clicks, dual windows, and mid-admission crashes never duplicate execution.
- Rejects cross-entry credential mixing (never authorizes writes, navigation, or resume tickets).
"""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Literal
import uuid

from .batch_store import atomic
from .errors import WorkbenchError
from .recipe_freshness import normalize_page_route

DEFAULT_CLARIFICATION_TTL_SECONDS = 600
_QUESTION_ID_RE = re.compile(r"^q_[0-9a-f]{16,32}$")
_OPTION_ID_RE = re.compile(r"^o_[0-9a-f]{12,32}$")
_METRIC_COLUMN_ROLES = ("group_column", "value_column", "date_column", "denominator_column", "unit_column")

_CANCEL_WORDS = frozenset({
    "算了", "取消", "不用了", "不要了", "放弃", "cancel", "nevermind", "never mind", "stop", "abort",
})
_GENERIC_NON_DISCRIMINATING = frozenset({
    "状态", "确认", "好的", "好", "是", "行", "可以", "继续", "status", "ok", "yes", "confirm", "continue",
})
_SCOPE_CHANGE_MARKERS = (
    "改成", "换成", "改为", "换为", "但是", "但改", "不过", "上个月", "上季度", "去年", "本周", "今天", "昨天",
    "导出为", "改为导出", "不要导出", "instead", "change to", "switch to", "last quarter", "last month",
)
_ORDINAL_MAP: dict[str, int] = {
    "1": 1, "一": 1, "第1": 1, "第1个": 1, "第1项": 1, "第1列": 1, "第一": 1, "第一个": 1, "第一项": 1, "第一列": 1, "first": 1, "1st": 1, "option 1": 1,
    "2": 2, "二": 2, "两": 2, "第2": 2, "第2个": 2, "第2项": 2, "第2列": 2, "第二": 2, "第二个": 2, "第二项": 2, "第二列": 2, "second": 2, "2nd": 2, "option 2": 2,
    "3": 3, "三": 3, "第3": 3, "第3个": 3, "第3项": 3, "第3列": 3, "第三": 3, "第三个": 3, "第三项": 3, "第三列": 3, "third": 3, "3rd": 3, "option 3": 3,
    "4": 4, "四": 4, "第4": 4, "第4个": 4, "第4项": 4, "第4列": 4, "第四": 4, "第四个": 4, "第四项": 4, "第四列": 4, "fourth": 4, "4th": 4, "option 4": 4,
    "5": 5, "五": 5, "第5": 5, "第5个": 5, "第5项": 5, "第5列": 5, "第五": 5, "第五个": 5, "第五项": 5, "第五列": 5, "fifth": 5, "5th": 5, "option 5": 5,
    "6": 6, "六": 6, "第6": 6, "第6个": 6, "第6项": 6, "第6列": 6, "第六": 6, "第六个": 6, "第六项": 6, "第六列": 6, "sixth": 6, "6th": 6, "option 6": 6,
}

FORBIDDEN_CLARIFICATION_MIX_FIELDS = frozenset({
    "nav_choice",
    "tab_choice",
    "resume_ticket_id",
    "plan_token",
    "intent_digest",
    "draft_trial",
    "observed_recipe_id",
    "continue_from_session_id",
    "resume_on_current_page",
    "explicit_skill_slug",
})


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def validate_clarification_reply_payload(raw: Any, full_payload: dict[str, Any] | None = None) -> dict[str, str]:
    """Strictly validate `clarification_reply` and forbid mixing with other execution-path fields (G3-03, G3-09)."""
    if not isinstance(raw, dict):
        raise WorkbenchError(400, "INVALID_WORKBENCH_REQUEST", "澄清回答参数格式无效")
    extra_keys = set(raw.keys()) - {"question_id", "option_id"}
    if extra_keys:
        raise WorkbenchError(400, "INVALID_WORKBENCH_REQUEST", "澄清回答包含不支持的字段")
    qid = raw.get("question_id")
    if not isinstance(qid, str) or not _QUESTION_ID_RE.fullmatch(qid):
        raise WorkbenchError(400, "INVALID_WORKBENCH_REQUEST", "澄清问题标识无效")
    out: dict[str, str] = {"question_id": qid}
    if "option_id" in raw and raw["option_id"] is not None:
        oid = raw["option_id"]
        if not isinstance(oid, str) or not _OPTION_ID_RE.fullmatch(oid):
            raise WorkbenchError(400, "INVALID_WORKBENCH_REQUEST", "澄清选项标识无效")
        out["option_id"] = oid
    if isinstance(full_payload, dict):
        mixed = [k for k in FORBIDDEN_CLARIFICATION_MIX_FIELDS if full_payload.get(k) not in (None, False, "", [], {})]
        if full_payload.get("attachments"):
            mixed.append("attachments")
        if mixed:
            raise WorkbenchError(
                409,
                "WORKBENCH_REQUEST_CONFLICT",
                "字段澄清回答不能与导航选择、续跑票据、试跑、常用任务或附件混用",
            )
    return out


def _human_prefix_for_column(column: str) -> str:
    parts = [p for p in column.split(".") if p]
    if len(parts) < 2:
        return ""
    head = parts[0].lower()
    mapping = {
        "order": "订单信息",
        "orders": "订单信息",
        "payment": "付款信息",
        "pay": "付款信息",
        "invoice": "发票信息",
        "shipping": "物流信息",
        "delivery": "物流信息",
        "customer": "客户信息",
        "buyer": "采购信息",
        "supplier": "供应商信息",
        "audit": "审核信息",
        "approval": "审批信息",
    }
    return mapping.get(head, parts[0])


def _build_distinguishable_label(
    column: str,
    *,
    header_map: dict[str, str],
    all_columns: list[str],
) -> str:
    header = str(header_map.get(column) or "").strip()
    prefix = _human_prefix_for_column(column)
    if header:
        # Check if another candidate shares the same display header
        same_header = sum(1 for c in all_columns if str(header_map.get(c) or "").strip() == header)
        if same_header > 1 and prefix:
            return f"{prefix} · {header}"
        if same_header > 1:
            return f"{header} ({column})"
        return header
    if prefix:
        leaf = column.split(".")[-1]
        return f"{prefix} · {leaf}"
    return column


def detect_single_slot_field_conflict(
    first: Any,
    second: Any,
    fresh_context: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Detect whether two TaskIntents differ in EXACTLY ONE metric slot/role on the same source (G3-01, G3-11).

    Rejects cross-source differences, role swaps, multi-slot differences, and missing live column evidence.
    """
    if getattr(first, "route", None) != "data" or getattr(second, "route", None) != "data":
        return None
    if bool(first.full_scope) != bool(second.full_scope):
        return None
    if sorted(first.exclusions or []) != sorted(second.exclusions or []):
        return None
    if set(first.kinds or ()) != set(second.kinds or ()):
        return None
    if getattr(first, "comparisons", None) or getattr(second, "comparisons", None):
        return None

    src_a = [s.model_dump(exclude_none=True) for s in (first.sources or [])]
    src_b = [s.model_dump(exclude_none=True) for s in (second.sources or [])]
    if not src_a or src_a != src_b:
        return None

    metrics_a = list(first.metrics or [])
    metrics_b = list(second.metrics or [])
    if not metrics_a or len(metrics_a) != len(metrics_b):
        return None

    diffs: list[tuple[int, str, str, str]] = []
    for idx, (ma, mb) in enumerate(zip(metrics_a, metrics_b)):
        if (
            ma.metric != mb.metric
            or ma.time_bucket != mb.time_bucket
            or ma.from_date != mb.from_date
            or ma.until_date != mb.until_date
            or ma.percent_decimals != mb.percent_decimals
        ):
            return None
        for role in _METRIC_COLUMN_ROLES:
            va = getattr(ma, role, None)
            vb = getattr(mb, role, None)
            if va != vb:
                if not isinstance(va, str) or not isinstance(vb, str) or not va.strip() or not vb.strip():
                    return None
                diffs.append((idx, role, va.strip(), vb.strip()))

    # Strict G3-01: EXACTLY ONE metric index and ONE field role may differ!
    if len(diffs) != 1:
        return None

    metric_idx, field_role, col_a, col_b = diffs[0]
    if col_a == col_b:
        return None

    # Verify BOTH candidates have verifiable evidence on the exact bound source!
    header_map: dict[str, str] = {}
    available_cols: set[str] = set()
    source_meta: dict[str, Any] = {}
    if isinstance(fresh_context, dict):
        apis = fresh_context.get("apis") if isinstance(fresh_context.get("apis"), list) else []
        primary_src = src_a[0]
        if primary_src.get("kind") == "api":
            req_id = primary_src.get("req_id")
            tab_id = primary_src.get("tab_id")
            api_entry = next(
                (a for a in apis if isinstance(a, dict) and a.get("reqId") == req_id and (not tab_id or not a.get("tab_id") or a.get("tab_id") == tab_id)),
                None,
            )
            if not isinstance(api_entry, dict):
                return None
            available_cols.update(str(k) for k in (api_entry.get("sampleKeys") or []) if isinstance(k, str))
            align = api_entry.get("tableAlignment")
            if isinstance(align, dict) and isinstance(align.get("columns"), list):
                for c in align["columns"]:
                    if isinstance(c, dict) and isinstance(c.get("field"), str) and isinstance(c.get("header"), str):
                        header_map[c["field"]] = c["header"]
            col_labels = api_entry.get("columnLabels")
            if isinstance(col_labels, dict):
                for k, v in col_labels.items():
                    if isinstance(k, str) and isinstance(v, str):
                        header_map.setdefault(k, v)
            source_meta = {
                "kind": "api",
                "tab_id": tab_id or api_entry.get("tab_id") or "",
                "req_id": req_id or "",
                "url_path": str(api_entry.get("urlPath") or ""),
                "page_route": normalize_page_route(fresh_context.get("url")).route_key,
                "document_generation": api_entry.get("documentGeneration"),
                "query_generation": api_entry.get("queryGeneration"),
                "query_scope_digest": api_entry.get("queryScopeDigest"),
                "schema_digest": _digest(sorted(available_cols)),
            }
        elif primary_src.get("kind") == "reuse":
            prior = fresh_context.get("prior_turn_summary")
            if isinstance(prior, dict):
                available_cols.update(str(k) for k in (prior.get("available_columns") or []) if isinstance(k, str))
            source_meta = {
                "kind": "reuse",
                "page_route": normalize_page_route(fresh_context.get("url")).route_key,
                "schema_digest": _digest(sorted(available_cols)),
            }
        else:
            return None

    if available_cols and (col_a not in available_cols or col_b not in available_cols):
        return None

    candidate_cols = [col_a, col_b]
    labels = [_build_distinguishable_label(c, header_map=header_map, all_columns=candidate_cols) for c in candidate_cols]
    if len(set(labels)) != len(candidate_cols):
        # Cannot distinguish labels -> fall back to full path labels if distinct, else block
        labels = [f"{lbl} ({col})" for lbl, col in zip(labels, candidate_cols)]
        if len(set(labels)) != len(candidate_cols):
            return None

    options = [
        {
            "option_id": f"o_{_digest([metric_idx, field_role, col])[:16]}",
            "column": col,
            "label": lbl,
        }
        for col, lbl in zip(candidate_cols, labels)
    ]
    role_zh = {
        "group_column": "分组统计",
        "value_column": "数值汇总",
        "date_column": "时间维度",
        "denominator_column": "比率分母",
        "unit_column": "单位列",
    }.get(field_role, "统计")
    question = f"检测到多个可匹配的列，请确认按哪一列进行{role_zh}？"
    return {
        "kind": "metric_field",
        "metric_index": metric_idx,
        "field_role": field_role,
        "question": question,
        "options": options,
        "source_meta": source_meta,
        "base_intent_dump": first.model_dump(exclude_none=True),
    }


def _has_scope_modification(user_prompt: str, chosen_label: str | None = None) -> bool:
    txt = str(user_prompt or "").strip().lower()
    if not txt:
        return False
    if chosen_label and txt == chosen_label.strip().lower():
        return False
    return any(marker in txt for marker in _SCOPE_CHANGE_MARKERS)


def resolve_clarification_option_from_reply(
    options: list[dict[str, Any]],
    *,
    user_prompt: str,
    option_id: str | None = None,
) -> tuple[Literal["matched", "cancelled", "scope_modified", "new_task", "ambiguous"], dict[str, Any] | None]:
    """Deterministically resolve click option_id or bounded ordinal/full-label short reply (G3-02, G3-03, G3-05)."""
    text = str(user_prompt or "").strip()
    low = re.sub(r"\s+", " ", text).strip().lower().rstrip("。！？!?.,，")

    if option_id is not None:
        chosen = next((o for o in options if o.get("option_id") == option_id), None)
        if chosen is None:
            return "ambiguous", None
        if _has_scope_modification(text, chosen.get("label")):
            return "scope_modified", None
        return "matched", chosen

    if low in _CANCEL_WORDS:
        return "cancelled", None
    if _has_scope_modification(text):
        return "scope_modified", None
    if not low or low in _GENERIC_NON_DISCRIMINATING:
        return "ambiguous", None

    # Exact ordinal match (strictly bounded by 1..len(options))
    ord_idx = _ORDINAL_MAP.get(low)
    if ord_idx is not None:
        if 1 <= ord_idx <= len(options):
            return "matched", options[ord_idx - 1]
        return "ambiguous", None

    # Exact unique full label match (case-insensitive)
    exact_hits = [o for o in options if str(o.get("label") or "").strip().lower() == low]
    if len(exact_hits) == 1:
        return "matched", exact_hits[0]

    if re.match(
        r"^(?:(?:请|麻烦)?(?:帮我|给我)?(?:查|搜索|统计|汇总|分析|导出|打开|生成|列出|计算).+"
        r"|(?:please )?(?:show|find|list|calculate|export|summarize|open|search)\s+.+)$", low,
    ):
        return "new_task", None
    return "ambiguous", None


def build_clarified_intent_dump(
    base_intent_dump: dict[str, Any],
    *,
    metric_index: int,
    field_role: str,
    chosen_column: str,
) -> dict[str, Any]:
    """Apply the user's chosen column to the exact metric slot while preserving all filters & deliverables (G3-02)."""
    rebuilt = copy.deepcopy(base_intent_dump)
    goals = rebuilt.get("goals") or []
    seen_metrics = 0
    applied = False
    for goal in goals:
        if isinstance(goal, dict) and goal.get("kind") == "metric" and isinstance(goal.get("metric"), dict):
            if seen_metrics == metric_index:
                goal["metric"][field_role] = chosen_column
                applied = True
                break
            seen_metrics += 1
    if not applied:
        raise WorkbenchError(409, "WORKBENCH_CLARIFICATION_INVALID", "无法还原原统计约束，请重新编辑需求")
    return rebuilt


class PendingClarificationStore:
    """Server-owned atomic single-slot clarification store (`pending_clarification.json`) per session."""

    def __init__(self, session_dir: Path) -> None:
        self.session_dir = session_dir
        self.path = session_dir / "pending_clarification.json"

    def load(self) -> dict[str, Any] | None:
        if not self.path.is_file():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def _save(self, record: dict[str, Any]) -> None:
        self.session_dir.mkdir(parents=True, exist_ok=True)
        atomic(self.path, json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8"))

    def is_expired(self, record: dict[str, Any], *, now: datetime | None = None) -> bool:
        raw = record.get("expires_at")
        if not isinstance(raw, str) or not raw.strip():
            return True
        try:
            exp = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        except ValueError:
            return True
        if exp.tzinfo is None:
            return True
        cur = now if now is not None else _utc_now()
        if cur.tzinfo is None:
            cur = cur.replace(tzinfo=timezone.utc)
        return cur >= exp

    def issue(
        self,
        *,
        wb_session_id: str,
        turn_id: str,
        owner_key: str,
        app_id: str,
        agent_id: str,
        mode: str,
        tab_id: str,
        original_prompt: str,
        conflict: dict[str, Any],
        ttl_seconds: int = DEFAULT_CLARIFICATION_TTL_SECONDS,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Atomically persist a new pending clarification (never overwriting an in-flight `consuming` record!)."""
        existing = self.load()
        if existing and existing.get("status") == "consuming":
            raise WorkbenchError(409, "WORKBENCH_CLARIFICATION_BUSY", "上一条字段选择正在受理中，请先核对原回合结果")
        issued_dt = now if now is not None else _utc_now()
        if issued_dt.tzinfo is None:
            issued_dt = issued_dt.replace(tzinfo=timezone.utc)
        expires_dt = issued_dt + timedelta(seconds=max(1, int(ttl_seconds)))
        qid = f"q_{uuid.uuid4().hex[:20]}"
        record = {
            "version": 1,
            "question_id": qid,
            "kind": str(conflict.get("kind") or "metric_field"),
            "wb_session_id": wb_session_id,
            "turn_id": turn_id,
            "owner_key": owner_key,
            "app_id": app_id,
            "agent_id": agent_id,
            "mode": mode,
            "tab_id": tab_id,
            "original_prompt": str(original_prompt or "")[:2000],
            "question": str(conflict.get("question") or "")[:300],
            "metric_index": int(conflict["metric_index"]),
            "field_role": str(conflict["field_role"]),
            "options": copy.deepcopy(conflict["options"][:6]),
            "source_meta": copy.deepcopy(conflict.get("source_meta") or {}),
            "base_intent_dump": copy.deepcopy(conflict["base_intent_dump"]),
            "issued_at": issued_dt.isoformat(),
            "expires_at": expires_dt.isoformat(),
            "status": "pending",
        }
        self._save(record)
        return record

    def invalidate(self, *, reason: str = "superseded") -> None:
        rec = self.load()
        if not rec or rec.get("status") == "consuming":
            return
        if rec.get("status") == "pending":
            rec["status"] = "invalidated"
            rec["invalidated_reason"] = reason
            rec.pop("base_intent_dump", None)
            self._save(rec)

    def project_public_card(
        self,
        record: dict[str, Any] | None,
        *,
        is_original_session: bool = True,
        owner_key: str | None = None,
        app_id: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        """Return safe UI card ONLY for the active original session while pending & unexpired (G3-04, G3-11)."""
        if not record or not is_original_session:
            return None
        if record.get("status") != "pending" or self.is_expired(record, now=now):
            return None
        if owner_key is not None and record.get("owner_key") != owner_key:
            return None
        if app_id is not None and record.get("app_id") != app_id:
            return None
        return {
            "question_id": str(record["question_id"]),
            "kind": str(record.get("kind") or "metric_field"),
            "question": str(record.get("question") or ""),
            "expires_at": str(record.get("expires_at") or ""),
            "options": [
                {"option_id": str(o["option_id"]), "label": str(o["label"])}
                for o in (record.get("options") or [])[:6]
                if isinstance(o, dict) and o.get("option_id") and o.get("label")
            ],
        }

    def begin_consume(
        self,
        *,
        question_id: str,
        option_id: str | None,
        user_prompt: str,
        turn_request_id: str,
        fingerprint: str,
        tabs_fingerprint: str,
        allocated_turn_id: str,
        wb_session_id: str,
        owner_key: str,
        app_id: str,
        agent_id: str,
        mode: str,
        live_source_schema_digest: str | None = None,
        live_query_generation: int | None = None,
        live_query_scope_digest: str | None = None,
        live_page_url: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Step 1 of atomic 3-step consumption (`pending -> consuming`) with crash recovery (G3-06, G3-10)."""
        rec = self.load()
        if not rec:
            raise WorkbenchError(409, "WORKBENCH_CLARIFICATION_EXPIRED", "当前没有待回答的字段澄清问题，请重新发起查询")
        if (
            rec.get("wb_session_id") != wb_session_id
            or rec.get("owner_key") != owner_key
            or rec.get("app_id") != app_id
            or rec.get("agent_id") != agent_id
            or rec.get("mode") != mode
        ):
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "该澄清问题不属于当前会话或身份范围")

        status = str(rec.get("status") or "")
        if rec.get("question_id") != question_id:
            # Rejecting an unrelated stale card MUST NOT invalidate the current active card (§6.3)!
            raise WorkbenchError(409, "WORKBENCH_CLARIFICATION_STALE", "该澄清卡片已失效，请查看最新问题")

        # Handle interrupted `consuming` or already `answered` states safely (G3-10)
        if status == "consuming":
            same_req = (
                rec.get("consuming_request_id") == turn_request_id
                and rec.get("consuming_fingerprint") == fingerprint
                and rec.get("consuming_tabs_fingerprint") == tabs_fingerprint
            )
            if not same_req:
                raise WorkbenchError(409, "WORKBENCH_CLARIFICATION_CONFLICT", "该字段选择已被另一请求受理，请勿重复提交")
            req_path = self.session_dir / "turn_requests" / (hashlib.sha256(turn_request_id.encode()).hexdigest()[:32] + ".json")
            if req_path.is_file():
                return {
                    "outcome": "already_accepted",
                    "turn_id": str(rec.get("allocated_turn_id") or allocated_turn_id),
                    "question_id": question_id,
                }
            if self.is_expired(rec, now=now):
                rec["status"] = "invalidated"
                rec["invalidated_reason"] = "expired_during_consume"
                rec.pop("base_intent_dump", None)
                self._save(rec)
                raise WorkbenchError(409, "WORKBENCH_CLARIFICATION_EXPIRED", "原澄清问题已过期，请重新发起查询")
            # Resume interrupted same-request admission before turn_requests was written
            chosen_opt = next((o for o in (rec.get("options") or []) if o.get("option_id") == rec.get("consuming_option_id")), None)
            if chosen_opt is None or not isinstance(rec.get("base_intent_dump"), dict):
                raise WorkbenchError(409, "WORKBENCH_CLARIFICATION_INVALID", "无法核实原受理状态，请刷新后重新发起查询")
            return {
                "outcome": "consume_ready",
                "turn_id": str(rec.get("allocated_turn_id") or allocated_turn_id),
                "chosen_option": chosen_opt,
                "source_meta": copy.deepcopy(rec.get("source_meta") or {}),
                "intent_dump": build_clarified_intent_dump(
                    rec["base_intent_dump"],
                    metric_index=int(rec["metric_index"]),
                    field_role=str(rec["field_role"]),
                    chosen_column=str(chosen_opt["column"]),
                ),
                "original_prompt": str(rec.get("original_prompt") or ""),
            }

        if status == "answered":
            if rec.get("consuming_request_id") == turn_request_id:
                return {
                    "outcome": "already_accepted",
                    "turn_id": str(rec.get("allocated_turn_id") or allocated_turn_id),
                    "question_id": question_id,
                }
            raise WorkbenchError(409, "WORKBENCH_CLARIFICATION_CONSUMED", "该字段澄清问题已回答，不能重复消费")

        if status != "pending":
            raise WorkbenchError(409, "WORKBENCH_CLARIFICATION_EXPIRED", "该字段澄清问题已失效")

        if self.is_expired(rec, now=now):
            rec["status"] = "invalidated"
            rec["invalidated_reason"] = "expired"
            rec.pop("base_intent_dump", None)
            self._save(rec)
            raise WorkbenchError(409, "WORKBENCH_CLARIFICATION_EXPIRED", "该字段澄清问题已过期，请重新发起查询")

        # G3-04 / G4-06: Source route, schema, or query generation/scope changed -> invalidate!
        src_meta = rec.get("source_meta") if isinstance(rec.get("source_meta"), dict) else {}
        if live_page_url and src_meta.get("page_route"):
            live_route = normalize_page_route(live_page_url).route_key
            if live_route and live_route != src_meta["page_route"]:
                rec["status"] = "invalidated"
                rec["invalidated_reason"] = "page_route_changed"
                rec.pop("base_intent_dump", None)
                self._save(rec)
                raise WorkbenchError(409, "WORKBENCH_CLARIFICATION_SOURCE_CHANGED", "当前页面已切换，原澄清问题已失效")
        if live_source_schema_digest and src_meta.get("schema_digest") and live_source_schema_digest != src_meta["schema_digest"]:
            rec["status"] = "invalidated"
            rec["invalidated_reason"] = "source_schema_changed"
            rec.pop("base_intent_dump", None)
            self._save(rec)
            raise WorkbenchError(409, "WORKBENCH_CLARIFICATION_SOURCE_CHANGED", "数据来源字段结构已变化，请重新选择或发起查询")
        if (
            live_query_generation is not None
            and src_meta.get("query_generation") is not None
            and int(live_query_generation) != int(src_meta["query_generation"])
        ):
            rec["status"] = "invalidated"
            rec["invalidated_reason"] = "query_generation_changed"
            rec.pop("base_intent_dump", None)
            self._save(rec)
            raise WorkbenchError(409, "WORKBENCH_CLARIFICATION_SOURCE_CHANGED", "页面筛选条件已变化，原澄清问题已失效")
        if (
            live_query_scope_digest
            and src_meta.get("query_scope_digest")
            and str(live_query_scope_digest) != str(src_meta["query_scope_digest"])
        ):
            rec["status"] = "invalidated"
            rec["invalidated_reason"] = "query_scope_changed"
            rec.pop("base_intent_dump", None)
            self._save(rec)
            raise WorkbenchError(409, "WORKBENCH_CLARIFICATION_SOURCE_CHANGED", "页面查询条件已变化，原澄清问题已失效")

        resolution_kind, chosen_opt = resolve_clarification_option_from_reply(
            rec.get("options") or [],
            user_prompt=user_prompt,
            option_id=option_id,
        )
        if resolution_kind == "cancelled":
            rec["status"] = "invalidated"
            rec["invalidated_reason"] = "user_cancelled"
            rec.pop("base_intent_dump", None)
            self._save(rec)
            return {"outcome": "cancelled", "question_id": question_id}
        if resolution_kind in {"scope_modified", "new_task"}:
            rec["status"] = "invalidated"
            rec["invalidated_reason"] = resolution_kind
            rec.pop("base_intent_dump", None)
            self._save(rec)
            return {"outcome": resolution_kind, "question_id": question_id}
        if resolution_kind != "matched" or chosen_opt is None:
            # Ambiguous answer ("状态", "确认", out-of-range) keeps card pending without invalidating! (G3-03)
            return {"outcome": "keep_pending", "question_id": question_id, "card": self.project_public_card(rec, now=now)}

        rebuilt_intent = build_clarified_intent_dump(
            rec["base_intent_dump"],
            metric_index=int(rec["metric_index"]),
            field_role=str(rec["field_role"]),
            chosen_column=str(chosen_opt["column"]),
        )
        # Atomic Step 1 commit: pending -> consuming
        rec["status"] = "consuming"
        rec["consuming_request_id"] = turn_request_id
        rec["consuming_fingerprint"] = fingerprint
        rec["consuming_tabs_fingerprint"] = tabs_fingerprint
        rec["consuming_option_id"] = chosen_opt["option_id"]
        rec["allocated_turn_id"] = allocated_turn_id
        self._save(rec)
        return {
            "outcome": "consume_ready",
            "turn_id": allocated_turn_id,
            "chosen_option": chosen_opt,
            "source_meta": copy.deepcopy(src_meta),
            "intent_dump": rebuilt_intent,
            "original_prompt": str(rec.get("original_prompt") or ""),
        }

    def mark_answered(self, *, question_id: str, turn_request_id: str) -> None:
        """Step 3 of atomic 3-step consumption (`consuming -> answered`), clearing executable intent dump."""
        rec = self.load()
        if not rec or rec.get("question_id") != question_id or rec.get("consuming_request_id") != turn_request_id:
            return
        chosen = next((o for o in (rec.get("options") or []) if o.get("option_id") == rec.get("consuming_option_id")), None)
        self._save({
            "version": 1,
            "question_id": rec["question_id"],
            "wb_session_id": rec.get("wb_session_id"),
            "owner_key": rec.get("owner_key"),
            "app_id": rec.get("app_id"),
            "agent_id": rec.get("agent_id"),
            "mode": rec.get("mode"),
            "status": "answered",
            "consuming_request_id": turn_request_id,
            "allocated_turn_id": rec.get("allocated_turn_id"),
            "selected_option_id": rec.get("consuming_option_id"),
            "selected_label": chosen.get("label") if isinstance(chosen, dict) else None,
            "answered_at": _utc_now().isoformat(),
        })
