"""User shortcuts to host-authorized task entries. No stored inputs, grants or workflow copies."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import Field

from .errors import WorkbenchError
from .flow_contract import check_value
from .task_planning import digest
from .verification import StrictModel

if TYPE_CHECKING:
    from .task_lifecycle import Lifecycle


class Entry(StrictModel):
    """Only the trusted host supplies mappings, separately from the personal definition."""

    flow_ref: dict
    revision: int = Field(ge=1)
    required_values: dict[str, str | bool | int]
    label: str | None = Field(default=None, max_length=80)


class FavoriteRequest(StrictModel):
    app_id: str
    agent_id: str
    mode: str
    scope: str = Field(pattern=r"^[a-f0-9]{64}$")
    key: str = Field(pattern=r"^[a-f0-9]{64}$")
    enabled: bool


def entry_key(entry_id: str, entry: Entry, activation: str) -> str:
    return digest([entry_id, entry.model_dump(), activation])


def favorites(lifecycle: Lifecycle) -> set[str]:
    store = lifecycle.store
    path = store.root / "favorites.json"
    if not path.exists():
        return set()
    data = store._read_file(path.name)
    keys = data.get("keys")
    if (not isinstance(keys, list) or len(keys) > 256 or data.get("digest") != digest([store.namespace, keys])
            or not all(isinstance(key, str) and len(key) == 64 for key in keys)):
        raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Invalid shortcuts")
    return set(keys)


def entries(lifecycle: Lifecycle, drafts: list[dict], selected: set[str]) -> list[dict]:
    """Expose just the launch form. Never provide an editable definition through an entry."""
    active = {digest(d["flow_ref"]): d for d in drafts if d.get("activation", {}).get("status") == "active"}
    rows = []
    for (namespace, name), value in list(lifecycle.execution.flow_entries.items()):
        if namespace != lifecycle.store.namespace:
            continue
        try:
            entry = Entry.model_validate(value)
            row = active.get(digest(entry.flow_ref))
            if not row:
                continue
            plan = lifecycle.store.load(row["draft_id"])
            fields = {p.target: p for p in plan.parameters if p.mode == "ask"}
            if entry.required_values.keys() - fields.keys():
                continue
            for k, v in entry.required_values.items():
                check_value(fields[k].input_spec(), v, k)
            token = row["activation"]["activation_id"]
            key = entry_key(name, entry, token)
            rows.append({
                "key": key, "entry_id": name, "flow_ref": entry.flow_ref, "activation_id": token,
                "draft_id": row["draft_id"], "name": entry.label or name, "prompt": plan.prompt(),
                "fields": [p.model_dump(exclude_none=True) for k, p in fields.items() if k not in entry.required_values],
                "favorite": key in selected,
            })
        except (ValueError, WorkbenchError):
            continue
    return sorted(rows, key=lambda row: (not row["favorite"], row["name"], row["entry_id"]))


def set_favorite(lifecycle: Lifecycle, request: FavoriteRequest) -> dict:
    store = lifecycle.store
    if request.scope != store.namespace:
        raise WorkbenchError(409, "WORKBENCH_ACTIVATION_CHANGED", "Scope changed")
    with store.writing("task_" + digest(["shortcuts", store.namespace])[:48]):
        access = lifecycle.access()
        selected = favorites(lifecycle)
        if request.enabled:
            if not access["favorite"]:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Favorite permission required")
            current = entries(lifecycle, lifecycle.catalog(), selected)
            if not any(item["key"] == request.key for item in current):
                raise WorkbenchError(409, "WORKBENCH_ACTIVATION_CHANGED", "Entry unavailable")
            selected.add(request.key)
        else:
            selected.discard(request.key)
        if len(selected) > 256:
            raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Shortcut limit reached")
        keys = sorted(selected)
        store._write_file("favorites.json", {"keys": keys, "digest": digest([store.namespace, keys])})
        return {"key": request.key, "enabled": request.enabled}
