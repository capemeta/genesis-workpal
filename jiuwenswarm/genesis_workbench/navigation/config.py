# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Engine switches. Environment variables follow the WORKPAL_* convention."""

from __future__ import annotations

import os


def llm_repair_enabled(env: dict[str, str] | None = None) -> bool:
    """``WORKPAL_NAV_LLM=0`` disables the model-assisted repair step."""
    source = os.environ if env is None else env
    return str(source.get("WORKPAL_NAV_LLM", "1") or "1").strip().lower() not in {"0", "false", "off", "no"}


def memory_enabled(env: dict[str, str] | None = None) -> bool:
    """``WORKPAL_NAV_MEMORY=0`` disables reading and writing persistent navigation memory."""
    source = os.environ if env is None else env
    return str(source.get("WORKPAL_NAV_MEMORY", "1") or "1").strip().lower() not in {"0", "false", "off", "no"}
