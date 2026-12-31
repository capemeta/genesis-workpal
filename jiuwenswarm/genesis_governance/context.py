"""Task-local governance context (retained as lightweight no-op compatibility helper)."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Iterator


@dataclass(frozen=True)
class TaskGovernanceContext:
    task_ref: str
    stream_id: str
    surface: str
    login_ref: str
    workspace_ref: str
    revision: int
    model_handle: str = ""
    owner_token: str = ""
    app_key: str = ""
    login_generation: str = ""


_CURRENT_TASK: ContextVar[TaskGovernanceContext | None] = ContextVar(
    "workpal_governance_task_context",
    default=None,
)


def current_task_context() -> TaskGovernanceContext | None:
    return _CURRENT_TASK.get()


@contextmanager
def bind_task_context(context: TaskGovernanceContext | None) -> Iterator[None]:
    token = _CURRENT_TASK.set(context)
    try:
        yield
    finally:
        _CURRENT_TASK.reset(token)


def set_task_context(context: TaskGovernanceContext | None) -> Any:
    return _CURRENT_TASK.set(context)


def reset_task_context(token: Any) -> None:
    _CURRENT_TASK.reset(token)
