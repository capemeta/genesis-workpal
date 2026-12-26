"""Desensitized, account-scoped structural blueprints for fast deterministic replay of observed data tasks.

Security invariants:
- Strictly scoped by (owner_key, app_id) with SHA-256 integrity digest.
- Stores ONLY desensitized structural metadata (menu path, normalized API pathname, items_path,
  metric definitions, deliverables, Chinese field display labels).
- NEVER stores business rows, credentials, cookies, tokens, query-string parameters, old reqIds,
  or arbitrary executable scripts.
- Every replay re-verifies live auth/permissions/origins/fields and honestly delivers as 'observed'
  (never masquerading as snapshot_v1 'verified').
"""

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import re
from typing import Any, Iterator, Literal
from urllib.parse import urlsplit
from uuid import uuid4

import portalocker
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .batch_store import atomic
from .datasets import sensitive_field
from .errors import WorkbenchError
from .models import utc_now_iso
from .task_planning import (
    BrowserRead,
    DeferredGoal,
    Goal,
    NavigationTarget,
    TaskIntent,
    digest,
    validate_bound_fields_against_catalog,
    validate_data_source_contract,
)
from .verification import Metric


class _RecipeModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

_RECIPE_ID_RE = re.compile(r"^wbr_[0-9a-f]{16}$")
_SAFE_APP_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
_MAX_RECIPES_PER_APP = 64
_ALLOWED_DELIVERABLES = ("chart", "docx", "xlsx", "pptx")


def _normalize_url_pathname(raw_url: str | None) -> str:
    """Extract normalized pathname only (strips scheme/host/query/fragment/credentials)."""
    text = str(raw_url or "").strip()
    if not text:
        return ""
    try:
        parsed = urlsplit(text)
        path = parsed.path or ""
    except ValueError:
        path = text.split("?", 1)[0].split("#", 1)[0]
    clean = "/" + path.strip("/") if path.strip("/") else "/"
    return clean[:240]


def _sanitize_field_labels(raw: dict[str, str] | None) -> dict[str, str]:
    clean: dict[str, str] = {}
    if not isinstance(raw, dict):
        return clean
    for key, val in list(raw.items())[:30]:
        k = str(key or "").strip()[:120]
        v = str(val or "").strip()[:40]
        if k and v and not sensitive_field(k) and not sensitive_field(v):
            clean[k] = v
    return clean


def _sanitize_nav_fingerprint(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    from .navigation.memory import NavFingerprint

    fp = NavFingerprint.from_dict(raw)
    return fp.to_dict() if fp is not None else None


def _required_columns_for_metrics(metrics: list[Metric]) -> list[str]:
    cols: list[str] = []
    seen: set[str] = set()
    for m in metrics:
        for attr in ("group_column", "value_column", "date_column", "denominator_column", "unit_column"):
            col = getattr(m, attr, None)
            if isinstance(col, str) and col.strip() and col.strip() not in seen:
                seen.add(col.strip())
                cols.append(col.strip())
    return cols


class SaveObservedRecipeRequest(_RecipeModel):
    """User-confirmed save payload for an observed live-data recurring task."""

    name: str = Field(min_length=1, max_length=60)
    app_id: str = Field(min_length=1, max_length=80)
    app_name: str = Field(default="", max_length=80)
    original_prompt: str = Field(min_length=1, max_length=2000)
    menu_path: list[str] = Field(default_factory=list, max_length=6)
    nav_fingerprint: dict[str, Any] | None = Field(default=None)
    target_url_path: str = Field(default="", max_length=240)
    api_url_path: str = Field(min_length=1, max_length=240)
    items_path: str = Field(default="", max_length=120)
    page_param: str | None = Field(default=None, max_length=40)
    full_scope: bool = True
    metrics: list[Metric] = Field(min_length=1, max_length=10)
    deliverables: list[Literal["chart", "docx", "xlsx", "pptx"]] = Field(default_factory=list, max_length=4)
    field_labels: dict[str, str] = Field(default_factory=dict, max_length=30)
    exclusions: list[str] = Field(default_factory=list, max_length=10)
    replace_recipe_id: str | None = Field(default=None, pattern=r"^wbr_[0-9a-f]{16}$")
    ai_callable: bool = True
    ai_description: str = Field(default="", max_length=240)

    @model_validator(mode="before")
    @classmethod
    def normalize_blueprint(cls, raw: Any) -> Any:
        if not isinstance(raw, dict):
            return raw
        data = dict(raw)
        if isinstance(data.get("name"), str):
            data["name"] = data["name"].strip()
        if isinstance(data.get("app_name"), str):
            data["app_name"] = data["app_name"].strip()[:80]
        if isinstance(data.get("original_prompt"), str):
            data["original_prompt"] = data["original_prompt"].strip()[:2000]
        if isinstance(data.get("menu_path"), list):
            data["menu_path"] = [
                seg.strip()[:60] for seg in data["menu_path"] if isinstance(seg, str) and seg.strip()
            ][:6]
        if "nav_fingerprint" in data:
            data["nav_fingerprint"] = _sanitize_nav_fingerprint(data.get("nav_fingerprint"))
        if isinstance(data.get("target_url_path"), str):
            data["target_url_path"] = (
                _normalize_url_pathname(data["target_url_path"]) if data["target_url_path"].strip() else ""
            )
        if isinstance(data.get("api_url_path"), str):
            data["api_url_path"] = _normalize_url_pathname(data["api_url_path"])
        if isinstance(data.get("items_path"), str):
            data["items_path"] = data["items_path"].strip()[:120]
        if isinstance(data.get("page_param"), str):
            data["page_param"] = data["page_param"].strip()[:40] or None
        if isinstance(data.get("deliverables"), list):
            data["deliverables"] = sorted({d for d in data["deliverables"] if isinstance(d, str)})
        if isinstance(data.get("field_labels"), dict):
            data["field_labels"] = _sanitize_field_labels(data["field_labels"])
        if isinstance(data.get("exclusions"), list):
            data["exclusions"] = [
                ex.strip()[:120] for ex in data["exclusions"] if isinstance(ex, str) and ex.strip()
            ][:10]
        if isinstance(data.get("ai_description"), str):
            data["ai_description"] = data["ai_description"].strip()[:240]
        return data

    @model_validator(mode="after")
    def validate_blueprint(self) -> "SaveObservedRecipeRequest":
        if not self.name:
            raise ValueError("Recipe name cannot be empty")
        if not _SAFE_APP_ID_RE.fullmatch(self.app_id):
            raise ValueError("Invalid app_id")
        if not self.api_url_path or self.api_url_path == "/":
            raise ValueError("Valid API pathname is required")
        for col in _required_columns_for_metrics(self.metrics):
            if sensitive_field(col):
                raise ValueError("Sensitive field cannot be saved in recipe")
        return self


class ObservedRecipe(_RecipeModel):
    """Persisted, tamper-evident blueprint for fast observed live-API replay."""

    version: Literal[1] = 1
    recipe_id: str = Field(pattern=r"^wbr_[0-9a-f]{16}$")
    name: str = Field(min_length=1, max_length=60)
    app_id: str = Field(min_length=1, max_length=80)
    app_name: str = Field(default="", max_length=80)
    original_prompt: str = Field(min_length=1, max_length=2000)
    menu_path: list[str] = Field(default_factory=list, max_length=6)
    nav_fingerprint: dict[str, Any] | None = Field(default=None)
    target_url_path: str = Field(default="", max_length=240)
    api_url_path: str = Field(min_length=1, max_length=240)
    items_path: str = Field(default="", max_length=120)
    page_param: str | None = Field(default=None, max_length=40)
    full_scope: bool = True
    metrics: list[Metric] = Field(min_length=1, max_length=10)
    deliverables: list[Literal["chart", "docx", "xlsx", "pptx"]] = Field(default_factory=list, max_length=4)
    field_labels: dict[str, str] = Field(default_factory=dict, max_length=30)
    exclusions: list[str] = Field(default_factory=list, max_length=10)
    ai_callable: bool = True
    ai_description: str = Field(default="", max_length=240)
    created_at: str
    updated_at: str
    last_run_at: str | None = None
    run_count: int = Field(default=0, ge=0)
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")

    def blueprint_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "version": self.version,
            "recipe_id": self.recipe_id,
            "name": self.name,
            "app_id": self.app_id,
            "original_prompt": self.original_prompt,
            "menu_path": self.menu_path,
            "target_url_path": self.target_url_path,
            "api_url_path": self.api_url_path,
            "items_path": self.items_path,
            "page_param": self.page_param,
            "full_scope": self.full_scope,
            "metrics": [m.model_dump(exclude_none=True) for m in self.metrics],
            "deliverables": list(self.deliverables),
            "field_labels": dict(self.field_labels),
            "exclusions": list(self.exclusions),
        }
        # Only include non-default optional fields so pre-existing signed recipes stay 100% valid.
        if self.nav_fingerprint:
            payload["nav_fingerprint"] = dict(self.nav_fingerprint)
        if not self.ai_callable:
            payload["ai_callable"] = False
        if self.ai_description:
            payload["ai_description"] = self.ai_description
        return payload

    def required_columns(self) -> list[str]:
        return _required_columns_for_metrics(self.metrics)

    def to_summary_dict(self) -> dict[str, Any]:
        """Frontend-friendly representation with human-readable labels."""
        metric_labels: list[str] = []
        for m in self.metrics:
            grp = self.field_labels.get(m.group_column or "", m.group_column or "")
            val = self.field_labels.get(m.value_column or "", m.value_column or "")
            if grp:
                metric_labels.append(f"按「{grp}」统计")
            elif val:
                metric_labels.append(f"「{val}」汇总")
            else:
                metric_labels.append("全部记录数")
        return {
            **self.model_dump(exclude={"digest"}),
            "metric_labels": metric_labels,
            "reliability_tier": "observed",
        }


class ObservedRecipeStore:
    """Account- and app-isolated persistent store for ObservedRecipe blueprints."""

    def __init__(self, workspace: Path, *, owner_key: str, app_id: str) -> None:
        if not owner_key or not _SAFE_APP_ID_RE.fullmatch(app_id):
            raise WorkbenchError(400, "INVALID_RECIPE_SCOPE", "常用任务作用域无效")
        self.owner_key = owner_key
        self.app_id = app_id
        self.namespace = digest(["observed_recipe_v1", owner_key, app_id])
        self.root = workspace.resolve() / "workbench_skills" / "observed_recipes" / self.namespace[:32]
        if self.root.resolve() != self.root:
            raise WorkbenchError(403, "INVALID_RECIPE_STORAGE", "常用任务目录路径无效")

    def _compute_digest(self, payload: dict[str, Any]) -> str:
        return digest([self.namespace, payload])

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.root.mkdir(parents=True, exist_ok=True)
        lock = portalocker.Lock(str(self.root / ".lock"), timeout=5.0)
        try:
            lock.acquire()
        except portalocker.exceptions.LockException as exc:
            raise WorkbenchError(409, "WORKBENCH_RECIPE_BUSY", "常用任务正在更新，请稍后重试") from exc
        try:
            yield
        finally:
            lock.release()

    def _read_all_unlocked(self) -> list[ObservedRecipe]:
        path = self.root / "recipes.json"
        if not path.is_file():
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(raw, list):
            return []
        valid: list[ObservedRecipe] = []
        for entry in raw:
            try:
                recipe = ObservedRecipe.model_validate(entry)
            except Exception:
                continue
            if recipe.app_id != self.app_id:
                continue
            if recipe.digest != self._compute_digest(recipe.blueprint_payload()):
                continue
            valid.append(recipe)
        return valid

    def _write_all_unlocked(self, recipes: list[ObservedRecipe]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        data = [r.model_dump() for r in recipes]
        atomic(self.root / "recipes.json", json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))

    def list_recipes(self) -> list[ObservedRecipe]:
        with self._locked():
            recipes = self._read_all_unlocked()
        recipes.sort(key=lambda r: (r.last_run_at or r.updated_at, r.created_at), reverse=True)
        return recipes

    def get(self, recipe_id: str) -> ObservedRecipe:
        if not isinstance(recipe_id, str) or not _RECIPE_ID_RE.fullmatch(recipe_id):
            raise WorkbenchError(400, "INVALID_RECIPE_ID", "常用任务标识无效")
        with self._locked():
            for recipe in self._read_all_unlocked():
                if recipe.recipe_id == recipe_id:
                    return recipe
        raise WorkbenchError(404, "WORKBENCH_RECIPE_NOT_FOUND", "未找到该常用任务或已失效")

    def save(self, req: SaveObservedRecipeRequest) -> ObservedRecipe:
        if req.app_id != self.app_id:
            raise WorkbenchError(403, "WORKBENCH_RECIPE_SCOPE_MISMATCH", "常用任务与应用上下文不匹配")
        now = utc_now_iso()
        with self._locked():
            existing = self._read_all_unlocked()
            prev = next((r for r in existing if req.replace_recipe_id and r.recipe_id == req.replace_recipe_id), None)
            if req.replace_recipe_id and prev is None:
                raise WorkbenchError(404, "WORKBENCH_RECIPE_NOT_FOUND", "待更新的常用任务不存在")
            if prev is None and len(existing) >= _MAX_RECIPES_PER_APP:
                raise WorkbenchError(409, "WORKBENCH_RECIPE_LIMIT", "当前应用最多保存 64 个常用任务，请先清理不需要的任务")
            recipe_id = prev.recipe_id if prev is not None else f"wbr_{uuid4().hex[:16]}"
            created_at = prev.created_at if prev is not None else now
            run_count = prev.run_count if prev is not None else 0
            last_run_at = prev.last_run_at if prev is not None else None
            draft = ObservedRecipe(
                recipe_id=recipe_id,
                name=req.name,
                app_id=self.app_id,
                app_name=req.app_name,
                original_prompt=req.original_prompt,
                menu_path=list(req.menu_path),
                nav_fingerprint=dict(req.nav_fingerprint) if req.nav_fingerprint else None,
                target_url_path=req.target_url_path,
                api_url_path=req.api_url_path,
                items_path=req.items_path,
                page_param=req.page_param,
                full_scope=req.full_scope,
                metrics=list(req.metrics),
                deliverables=list(req.deliverables),
                field_labels=dict(req.field_labels),
                exclusions=list(req.exclusions),
                ai_callable=bool(req.ai_callable),
                ai_description=req.ai_description,
                created_at=created_at,
                updated_at=now,
                last_run_at=last_run_at,
                run_count=run_count,
                digest="0" * 64,
            )
            signed = draft.model_copy(update={"digest": self._compute_digest(draft.blueprint_payload())})
            updated = [r for r in existing if r.recipe_id != recipe_id]
            updated.insert(0, signed)
            self._write_all_unlocked(updated)
            return signed

    def set_ai_callable(
        self,
        recipe_id: str,
        *,
        ai_callable: bool,
        ai_description: str | None = None,
    ) -> ObservedRecipe:
        if not isinstance(recipe_id, str) or not _RECIPE_ID_RE.fullmatch(recipe_id):
            raise WorkbenchError(400, "INVALID_RECIPE_ID", "常用任务标识无效")
        now = utc_now_iso()
        with self._locked():
            existing = self._read_all_unlocked()
            target = next((r for r in existing if r.recipe_id == recipe_id), None)
            if target is None:
                raise WorkbenchError(404, "WORKBENCH_RECIPE_NOT_FOUND", "未找到该常用任务或已失效")
            next_desc = (
                target.ai_description
                if ai_description is None
                else str(ai_description or "").strip()[:240]
            )
            if next_desc and sensitive_field(next_desc):
                raise WorkbenchError(400, "INVALID_RECIPE_DESCRIPTION", "任务说明包含敏感字段词，请修改后重试")
            updated_recipe = target.model_copy(
                update={
                    "ai_callable": bool(ai_callable),
                    "ai_description": next_desc,
                    "updated_at": now,
                },
            )
            signed = updated_recipe.model_copy(
                update={"digest": self._compute_digest(updated_recipe.blueprint_payload())},
            )
            next_list = [signed if r.recipe_id == recipe_id else r for r in existing]
            self._write_all_unlocked(next_list)
            return signed

    def delete(self, recipe_id: str) -> bool:
        if not isinstance(recipe_id, str) or not _RECIPE_ID_RE.fullmatch(recipe_id):
            raise WorkbenchError(400, "INVALID_RECIPE_ID", "常用任务标识无效")
        with self._locked():
            existing = self._read_all_unlocked()
            kept = [r for r in existing if r.recipe_id != recipe_id]
            if len(kept) == len(existing):
                return False
            self._write_all_unlocked(kept)
            return True

    def mark_run(self, recipe_id: str) -> None:
        if not isinstance(recipe_id, str) or not _RECIPE_ID_RE.fullmatch(recipe_id):
            return
        now = utc_now_iso()
        with self._locked():
            existing = self._read_all_unlocked()
            changed = False
            next_list: list[ObservedRecipe] = []
            for r in existing:
                if r.recipe_id == recipe_id:
                    next_list.append(r.model_copy(update={"run_count": r.run_count + 1, "last_run_at": now}))
                    changed = True
                else:
                    next_list.append(r)
            if changed:
                self._write_all_unlocked(next_list)


def build_observed_recipe_candidate(
    *,
    app_id: str,
    app_name: str,
    original_prompt: str,
    intent: TaskIntent,
    source_meta: dict[str, Any],
    page_url: str,
    menu_path: list[str] | None = None,
    nav_fingerprint: dict[str, Any] | None = None,
    field_labels: dict[str, str] | None = None,
    replaces_recipe_id: str | None = None,
    replaces_recipe_name: str | None = None,
) -> dict[str, Any] | None:
    """Build a desensitized save-candidate payload from a cleanly completed observed API run."""
    if intent.route != "data" or intent.comparisons or not intent.metrics or len(intent.sources) != 1:
        return None
    src = intent.sources[0]
    if not isinstance(src, BrowserRead) or src.kind != "api":
        return None
    api_url_path = _normalize_url_pathname(str(source_meta.get("source_url") or ""))
    if not api_url_path or api_url_path == "/":
        return None
    clean_cols = _required_columns_for_metrics(intent.metrics)
    if any(sensitive_field(c) for c in clean_cols):
        return None
    clean_menu = [seg.strip()[:60] for seg in (menu_path or []) if isinstance(seg, str) and seg.strip()][:6]
    clean_fp = _sanitize_nav_fingerprint(nav_fingerprint)
    clean_labels = _sanitize_field_labels(field_labels)
    deliverables = sorted(k for k in intent.kinds if k in _ALLOWED_DELIVERABLES)
    if replaces_recipe_name:
        suggested = replaces_recipe_name.strip()[:60]
    elif clean_menu:
        suffix = "统计报告" if ("docx" in deliverables or "xlsx" in deliverables) else "统计"
        suggested = f"{clean_menu[-1]}{suffix}"[:60]
    else:
        suggested = f"{(app_name or '页面').strip()[:20]}统计任务"[:60]
    metric_labels: list[str] = []
    for m in intent.metrics:
        grp = clean_labels.get(m.group_column or "", m.group_column or "")
        val = clean_labels.get(m.value_column or "", m.value_column or "")
        if grp:
            metric_labels.append(f"按「{grp}」统计")
        elif val:
            metric_labels.append(f"「{val}」汇总")
        else:
            metric_labels.append("全部记录数")
    return {
        "suggested_name": suggested,
        "app_id": app_id,
        "app_name": (app_name or "").strip()[:80],
        "original_prompt": original_prompt.strip()[:2000],
        "menu_path": clean_menu,
        **({"nav_fingerprint": clean_fp} if clean_fp else {}),
        "target_url_path": _normalize_url_pathname(page_url),
        "api_url_path": api_url_path,
        "items_path": (src.items_path or "").strip()[:120],
        "page_param": src.page_param,
        "full_scope": bool(intent.full_scope),
        "metrics": [m.model_dump(exclude_none=True) for m in intent.metrics],
        "deliverables": deliverables,
        "field_labels": clean_labels,
        "exclusions": list(intent.exclusions)[:10],
        "metric_labels": metric_labels,
        **({"replace_recipe_id": replaces_recipe_id} if replaces_recipe_id else {}),
    }


def match_live_api_for_recipe(
    recipe: ObservedRecipe,
    api_choices: list[dict[str, Any]],
    context_tab_id: str | None,
    *,
    current_page_url: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Deterministically verify whether a live page API matches the saved blueprint and all required columns."""
    if recipe.target_url_path and current_page_url:
        cur_path = _normalize_url_pathname(current_page_url)
        exp_path = _normalize_url_pathname(recipe.target_url_path)
        if cur_path and exp_path and cur_path != exp_path:
            return None, "page_path_mismatch"
    if not api_choices:
        return None, "no_live_apis"
    target_path = _normalize_url_pathname(recipe.api_url_path)
    path_matches: list[dict[str, Any]] = []
    for api in api_choices:
        if not isinstance(api, dict):
            continue
        if context_tab_id and api.get("tab_id") and api.get("tab_id") != context_tab_id:
            continue
        if _normalize_url_pathname(str(api.get("urlPath") or "")) != target_path:
            continue
        if recipe.items_path and api.get("itemsPath") and str(api.get("itemsPath")) != recipe.items_path:
            continue
        path_matches.append(api)
    if not path_matches:
        return None, "api_path_changed"
    if recipe.full_scope:
        candidates = [
            api for api in path_matches
            if api.get("source") != "page_tap"
            and api.get("paginatable") is not False
            and str(api.get("method") or "GET").upper() == "GET"
        ]
        if not candidates:
            return None, "api_not_paginatable"
    else:
        candidates = path_matches
    # Pick the newest matching capture when multiple captures of the same endpoint exist.
    matched = max(candidates, key=lambda a: (int(a.get("itemCount") or 0) > 0, int(a.get("seq") or 0)))
    req_id = str(matched.get("reqId") or "").strip()
    if not req_id:
        return None, "missing_req_id"

    required_cols = recipe.required_columns()
    non_scalar = set(str(k) for k in (matched.get("nonScalarKeys") or []) if isinstance(k, str))
    for col in required_cols:
        if col in non_scalar:
            return None, f"non_scalar_field:{col}"
    sample_keys = [str(k) for k in (matched.get("sampleKeys") or []) if isinstance(k, str)]
    item_count = int(matched.get("itemCount") or 0)
    truncated = bool(matched.get("schemaTruncated"))
    if item_count > 0 and sample_keys and not truncated:
        key_set = set(sample_keys)
        missing = [col for col in required_cols if col not in key_set]
        if missing:
            return None, f"missing_fields:{','.join(missing[:4])}"
    return matched, None


def compile_intent_from_recipe(
    recipe: ObservedRecipe,
    matched_api: dict[str, Any],
    context_tab_id: str | None,
) -> TaskIntent:
    """Compile a validated executable TaskIntent directly from a blueprint + live API (0 LLM calls)."""
    tab_id = str(matched_api.get("tab_id") or context_tab_id or "")
    req_id = str(matched_api.get("reqId") or "")
    items_path = str(matched_api.get("itemsPath") or recipe.items_path or "") or None
    source = BrowserRead(
        kind="api",
        tab_id=tab_id,
        req_id=req_id,
        items_path=items_path,
        page_param=recipe.page_param,
        all_pages=recipe.full_scope,
    )
    goals: list[Goal] = []
    for idx, metric in enumerate(recipe.metrics, 1):
        grp = recipe.field_labels.get(metric.group_column or "", metric.group_column or "")
        quote = f"按{grp}统计" if grp else f"统计指标{idx}"
        goals.append(Goal(quote=quote, kind="metric", metric=metric))
    for deliv in recipe.deliverables:
        goals.append(Goal(quote=f"生成{deliv}", kind=deliv))
    intent = TaskIntent(
        route="data",
        full_scope=recipe.full_scope,
        sources=[source],
        goals=goals,
        exclusions=list(recipe.exclusions),
    )
    validate_data_source_contract(intent, require_sources=True)
    validate_bound_fields_against_catalog(intent, {"apis": [matched_api], "tables": []})
    return intent


def build_staged_fallback_from_recipe(recipe: ObservedRecipe) -> tuple[TaskIntent, str]:
    """Build a staged_data intent and verbatim-aligned prompt from a drifted recipe for Stage-3 self-heal."""
    deferred: list[DeferredGoal] = []
    for idx, metric in enumerate(recipe.metrics, 1):
        grp_label = recipe.field_labels.get(metric.group_column or "", metric.group_column or "") or None
        val_label = recipe.field_labels.get(metric.value_column or "", metric.value_column or "") or None
        quote = f"按{grp_label}统计" if grp_label else f"统计指标{idx}"
        deferred.append(
            DeferredGoal(
                quote=quote,
                kind="metric",
                metric_kind=metric.metric,
                group_hint=grp_label[:60] if grp_label else None,
                value_hint=val_label[:60] if val_label else None,
            ),
        )
    for deliv in recipe.deliverables:
        deferred.append(DeferredGoal(quote=f"生成{deliv}", kind=deliv))
    nav = (
        NavigationTarget(menu_path=list(recipe.menu_path), target_hint=recipe.menu_path[-1])
        if recipe.menu_path
        else None
    )
    parts = [g.quote for g in deferred]
    if recipe.exclusions:
        parts.extend(recipe.exclusions)
    prompt = "，".join(parts)
    if recipe.original_prompt:
        prompt = f"{prompt}（原始需求：{recipe.original_prompt[:300]}）"
    return (
        TaskIntent(
            route="staged_data",
            full_scope=recipe.full_scope,
            navigation=nav,
            deferred_goals=deferred,
            exclusions=list(recipe.exclusions),
        ),
        prompt,
    )
