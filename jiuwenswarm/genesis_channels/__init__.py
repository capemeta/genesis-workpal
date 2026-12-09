"""Genesis external channel sessions package.

Keep package __init__ dependency-free so importing ``jiuwenswarm.genesis_channels.catalog``
from ``session_info`` / ``session_metadata`` never pulls in ``project_queries``.
"""

from jiuwenswarm.genesis_channels.catalog import (
    EXTERNAL_CHANNEL_IDS,
    extract_channel_meta,
    is_external_channel_id,
    normalize_external_channel_id,
)

__all__ = [
    "EXTERNAL_CHANNEL_IDS",
    "extract_channel_meta",
    "is_external_channel_id",
    "normalize_external_channel_id",
]
