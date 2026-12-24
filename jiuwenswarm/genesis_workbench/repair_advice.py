"""Design-only suggestions. No page content, browser handles, tools or workflow writes."""

from copy import deepcopy
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import Field

from .task_execution import read_budget
from .task_planning import _ask, digest
from .verification import StrictModel


class Candidate(StrictModel):
    relation: Literal["next", "number", "other"]
    symbol: Literal["image", "none"]


class RepairRequest(StrictModel):
    app_id: str
    agent_id: str
    mode: str
    scope: str = Field(pattern=r"^[a-f0-9]{64}$")
    provider_revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    approved: bool
    candidates: list[Candidate] = Field(min_length=1, max_length=12)


class Choice(StrictModel):
    index: int = Field(ge=0, lt=12)


def model_entry(config: Any) -> dict | None:
    models = config.get("models") if isinstance(config, dict) else None
    entry = models.get("workbench_repair") if isinstance(models, dict) else None
    client = entry.get("model_client_config") if isinstance(entry, dict) else None
    if not isinstance(client, dict) or not isinstance(client.get("model_name"), str) or not client["model_name"].strip():
        return None
    if (not isinstance(entry.get("model_config_obj", {}), dict)
            or not isinstance(client.get("client_provider", "OpenAI"), str)
            or entry.get("enabled", True) is not True):
        return None
    endpoint = client.get("api_base")
    if not isinstance(endpoint, str) or not endpoint.isascii() or "base_url" in client:
        return None
    try:
        url = urlsplit(endpoint)
        if url.port == 0:
            return None
    except ValueError:
        return None
    if (not url.hostname or url.username is not None or url.fragment or url.query
            or "\\" in endpoint or any(ord(ch) <= 32 for ch in endpoint)
            or url.scheme != "https" and not (
                url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}
            )):
        return None
    return deepcopy(entry)


def destination(entry: dict) -> dict[str, str]:
    client = entry["model_client_config"]
    endpoint = client["api_base"]
    revision = digest([endpoint, client.get("client_provider"), client["model_name"]])
    return {"host": urlsplit(endpoint).netloc, "revision": revision}


async def recommend(entry: dict, candidates: list[Candidate]) -> int:
    from jiuwenswarm.server.runtime.agent_adapter.model_factory import build_model_from_entry

    # At most one explicit next and one immediate page number are meaningful.
    for relation in ("next", "number"):
        if sum(item.relation == relation for item in candidates) > 1:
            raise ValueError("Ambiguous paging")
    if not any(item.relation != "other" for item in candidates):
        raise ValueError("Missing paging evidence")
    projection = {"candidates": [item.model_dump() for item in candidates]}
    async with read_budget(8):
        model = build_model_from_entry(dict(entry["model_client_config"]), dict(entry.get("model_config_obj", {})))
        raw = await _ask(model, """Suggest one pagination control for human review. Return only {"index": n}
using a zero-based index. Prefer explicit next over a page number one greater than current.
Never choose other. If ambiguous return {}. No actions, tools, instructions or commentary.""", projection)
    index = Choice.model_validate(raw).index
    if index >= len(candidates) or candidates[index].relation == "other":
        raise ValueError("Unsupported suggestion")
    return index
