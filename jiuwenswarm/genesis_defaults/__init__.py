"""WorkPal standalone installation default configuration loader and hooks."""

from jiuwenswarm.genesis_defaults.apply import (
    apply_workpal_config_defaults,
    apply_workpal_env_defaults,
)
from jiuwenswarm.genesis_defaults.loader import (
    WORKPAL_DEFAULTS_FILENAME,
    get_config_yaml_default,
    get_desktop_defaults,
    get_env_default,
    get_multimodal_defaults,
    get_personal_context_defaults,
    load_workpal_defaults,
    reset_workpal_defaults_cache,
)
from jiuwenswarm.genesis_defaults.vision_auto_enable import (
    maybe_auto_enable_vision_tool,
    reset_vision_auto_enable_state,
    schedule_vision_auto_enable,
)

__all__ = [
    "WORKPAL_DEFAULTS_FILENAME",
    "apply_workpal_config_defaults",
    "apply_workpal_env_defaults",
    "get_config_yaml_default",
    "get_desktop_defaults",
    "get_env_default",
    "get_multimodal_defaults",
    "get_personal_context_defaults",
    "load_workpal_defaults",
    "maybe_auto_enable_vision_tool",
    "reset_vision_auto_enable_state",
    "reset_workpal_defaults_cache",
    "schedule_vision_auto_enable",
]
