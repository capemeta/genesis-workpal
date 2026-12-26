# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Structured navigation diagnostics. Counts and classes only; never page data."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

_ALLOWED_VALUE_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-:=/")


def _safe(value: Any) -> str:
    text = "-" if value is None or value == "" else str(value)
    return "".join(ch if ch in _ALLOWED_VALUE_CHARS else "_" for ch in text)[:64]


def log_nav_diag(diag_context: dict[str, str] | None, stage: str, **fields: Any) -> None:
    """Emit one ``[workbench.diag]`` line for the navigation engine."""
    ctx = diag_context or {}
    parts = " ".join(f"{key}={_safe(value)}" for key, value in fields.items())
    logger.info(
        "[workbench.diag] session=%s turn=%s req=%s stage=%s %s",
        _safe(ctx.get("session")), _safe(ctx.get("turn")), _safe(ctx.get("req")), stage, parts,
    )
