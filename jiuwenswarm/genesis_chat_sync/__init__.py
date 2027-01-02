"""Genesis WorkPal managed conversation terminal-state async archiving (P3).

Public surface:
- ``is_chat_archive_surface_enabled(surface)``: <1us cached check for foreground hooks.
- ``enqueue_chat_turn_nowait(...)``: <10us non-blocking foreground enqueue.
- ``notify_shipper_policy_changed(snapshot)``: AgentServer-only shipper lifecycle hook.
- ``shutdown_local_spool_writer(...)`` / ``shutdown_chat_archive_shipper(...)``: 0ms network-wait exit hooks.
"""

from jiuwenswarm.genesis_chat_sync.policy import (
    ChatArchivePolicySnapshot,
    clear_chat_archive_policy_snapshot,
    read_chat_archive_policy,
    write_chat_archive_policy_snapshot,
)
from jiuwenswarm.genesis_chat_sync.shipper import (
    notify_shipper_policy_changed,
    shutdown_chat_archive_shipper,
)
from jiuwenswarm.genesis_chat_sync.spool import (
    enqueue_chat_turn_nowait,
    is_chat_archive_surface_enabled,
    shutdown_local_spool_writer,
)

__all__ = [
    "ChatArchivePolicySnapshot",
    "clear_chat_archive_policy_snapshot",
    "enqueue_chat_turn_nowait",
    "is_chat_archive_surface_enabled",
    "notify_shipper_policy_changed",
    "read_chat_archive_policy",
    "shutdown_chat_archive_shipper",
    "shutdown_local_spool_writer",
    "write_chat_archive_policy_snapshot",
]
