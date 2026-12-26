# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Workbench menu-navigation engine (design D-20261224-0905).

The browser-side primitives (scan / act / verify / shot) live in
``jiuwenswarm/channels/desktop/electron/workbench_nav``. This package owns every
decision: which candidate to open, how confident the match is, whether the page was
really reached, and how a failure is classified.
"""

from jiuwenswarm.genesis_workbench.navigation.adapter import run_guided_navigation
from jiuwenswarm.genesis_workbench.navigation.ask import NavOption, NavTokenStore, ResolvedNavChoice
from jiuwenswarm.genesis_workbench.navigation.config import llm_repair_enabled, memory_enabled
from jiuwenswarm.genesis_workbench.navigation.memory import (
    NavFingerprint,
    NavMemoryEntry,
    NavMemoryStore,
    PendingNavMemory,
)
from jiuwenswarm.genesis_workbench.navigation.models import FailureClass, NavResult
from jiuwenswarm.genesis_workbench.navigation.strategies import (
    LlmNavProposal,
    LlmStrategy,
    VisionNavProposal,
    VisionStrategy,
    is_page_vision_available,
    page_vision_policy,
)

__all__ = [
    "FailureClass",
    "LlmNavProposal",
    "LlmStrategy",
    "NavFingerprint",
    "NavMemoryEntry",
    "NavMemoryStore",
    "NavOption",
    "NavResult",
    "NavTokenStore",
    "PendingNavMemory",
    "ResolvedNavChoice",
    "VisionNavProposal",
    "VisionStrategy",
    "is_page_vision_available",
    "llm_repair_enabled",
    "memory_enabled",
    "page_vision_policy",
    "run_guided_navigation",
]
