"""Process-wide governance arbiter (single sampler/delivery authority).

Runs in the AgentServer process. Ordinary builds and unauthenticated states do
no collection, no queue access and no audit networking. Managed flows follow
the approved login profile, strict platform context/task-window contracts,
single-use model call permits, and reliable per-item ACK reconciliation.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable

from jiuwenswarm.genesis_governance import seal
from jiuwenswarm.genesis_governance.client import (
    AuditApiError,
    AuditClient,
    MAX_LOGIN_BYTES,
    MAX_SAFE_INT,
    parse_utc,
    strict_bool,
    strict_int,
    utc_iso,
)
from jiuwenswarm.genesis_governance.config import (
    GovernanceReleaseConfig,
    LoginProfileConfig,
    SNAPSHOT_FIELD_NAMES,
    default_login_profile,
    load_release_config,
    missing_path_allowed,
    validate_allowed_fields,
    validate_missing_paths,
)
from jiuwenswarm.genesis_governance.device import (
    DeviceCollection,
    DeviceCollectionError,
    collect_device_snapshot,
    snapshot_field_present,
)
from jiuwenswarm.genesis_governance.health import HealthAggregator
from jiuwenswarm.genesis_governance.identity import (
    IdentityStoreError,
    clear_pending_login_unconditional,
    delete_pending_login_if_matches,
    get_or_create_owner_ref,
    get_or_create_workspace_ref,
    outbox_path,
    read_pending_login,
    reserve_login_identity,
    write_pending_login,
)
from jiuwenswarm.genesis_governance.outbox import (
    OutboxCapacityError,
    OutboxConflict,
    OutboxError,
    OutboxStore,
    TaskRecord,
)

logger = logging.getLogger(__name__)

AUDIT_WRITE_SCOPE = "platform.workpal.audit.write"
MODEL_INVOKE_SCOPE = "platform.models.invoke"
SURFACES = frozenset({"workbench", "main_chat", "digital_employee"})
_APP_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_PURPOSE_LOGIN_PENDING = "login-pending-v1"
_MAX_EVENT_BATCH = 50
_MAX_OPEN_REFS = 256
_MAX_RECEIPT_HANDLES = 512
_MAX_MODEL_HANDLES = 512
_MAX_MISSING_ITEMS = 96

_STATE_ORDINARY = "ordinary"
_STATE_UNAUTHENTICATED = "unauthenticated"
_STATE_VERIFYING = "verifying"
_STATE_LOGIN_PENDING = "login_pending"
_STATE_NOTICE_REQUIRED = "notice_required"
_STATE_READY = "ready"
_STATE_PAUSED = "paused"
_STATE_REPLAY_ONLY = "replay_only"
_STATE_BLOCKED = "blocked"
_STATE_RESTRICTED = "restricted"

_LOGIN_TERMINAL_ERRORS = frozenset(
    {
        "LOGIN_REPORT_REJECTED",
        "LOGIN_WINDOW_EXPIRED",
        "LOGIN_PENDING_CORRUPT",
        "INSTALL_IDENTITY_UNAVAILABLE",
        "DEVICE_COLLECTION_FAILED",
        "LOGIN_PENDING_STORE_FAILED",
        "LOGIN_REQUIRED",
        "PROFILE_CHANGED",
        "LOGIN_CONFLICT",
        "AUDIT_SCOPE_MISSING",
        "TENANT_NOT_APPROVED",
        "STRONG_ADMISSION_DISABLED",
        "PERMISSION_DENIED",
        "IDENTITY_STORE_UNAVAILABLE",
        "CONTEXT_IDENTITY_MISMATCH",
        "CONTRACT_UNSUPPORTED",
        "BODY_MODE_UNSUPPORTED",
        "MANAGED_TARGET_MISMATCH",
    }
)

_REPLAY_ALLOWED_DEFAULT = frozenset({"task.finished", "ui.receipt", "policy.decision"})
_REASON_CODES = frozenset(
    {
        "AUTH_EXPIRED",
        "POLICY_DENIED",
        "POLICY_UNAVAILABLE",
        "GATEWAY_UNAVAILABLE",
        "USER_CANCELLED",
        "STREAM_INTERRUPTED",
        "DELIVERY_FAILED",
        "AUDIT_UNAVAILABLE",
        "OTHER",
    }
)


class GovernanceDenied(RuntimeError):
    """Raised when a managed gate rejects an operation."""

    def __init__(self, code: str, resource: str = "", *, decision_recorded: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.resource = resource
        self.decision_recorded = decision_recorded


@dataclass(frozen=True)
class TaskAdmission:
    managed: bool
    allowed: bool
    task_ref: str = ""
    stream_id: str = ""
    surface: str = ""
    login_ref: str = ""
    workspace_ref: str = ""
    revision: int = 0
    duplicate: bool = False
    owner_token: str = ""
    phase: str = ""
    login_generation: str = ""
    required_receipt: str = "central"


@dataclass(frozen=True)
class TaskWindowGrant:
    allowed: bool
    task_ref: str = ""
    stream_id: str = ""
    phase: str = ""
    deadline_mono: float = 0.0
    code: str = ""
    revision: int = 0


@dataclass(frozen=True)
class DeliveryGrant:
    managed: bool
    allowed: bool
    task_ref: str = ""
    stream_id: str = ""
    handle: str = ""
    requires_receipt: bool = False
    code: str = ""

    def __iter__(self):
        yield self.allowed
        yield self.code


@dataclass(frozen=True)
class ReceiptGrant:
    handle: str
    task_ref: str
    stream_id: str
    login_ref: str
    login_generation: str
    expires_mono: float
    window_id: str = ""
    session_id: str = ""
    turn_id: str = ""
    message_version: str = ""
    consumed_result: str = ""


def _now_utc() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def _iso_ts(epoch: float) -> str:
    return utc_iso(_dt.datetime.fromtimestamp(epoch, tz=_dt.timezone.utc))


def _uuid_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = value.strip().lower()
    return cleaned if _UUID_RE.match(cleaned) else ""


def _backoff_with_jitter(retry_count: int) -> float:
    base = min(300.0, float(2 ** max(0, min(retry_count - 1, 8))))
    jitter = (secrets.randbelow(250) / 1000.0) * min(base, 4.0)
    return min(300.0, base + jitter)


class GovernanceService:
    """Single arbiter for managed identity, context, tasks, receipts and delivery."""

    def __init__(
        self,
        *,
        config: GovernanceReleaseConfig | None = None,
        http_client_factory: Callable[[float], Any] | None = None,
        identity_loader: Callable[[], Any] | None = None,
        device_collector: Callable[..., DeviceCollection] | None = None,
    ) -> None:
        self._cfg = config if config is not None else load_release_config()
        self._http_client_factory = http_client_factory
        self._identity_loader = identity_loader
        self._device_collector = device_collector or collect_device_snapshot
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._dynamic_managed = False
        self._dynamic_deployment_id = ""
        self._dynamic_login_profile: LoginProfileConfig | None = None
        self._pre_login_notice_pending = False
        self._notice_acked_at = 0.0
        self._state = _STATE_ORDINARY if not self._cfg.managed else _STATE_UNAUTHENTICATED
        self._error_code = ""
        self._reason_code = ""
        self._state_changed_at = time.monotonic()
        self._stopping = False
        self._login_status = "none"
        self._login_missing_count = 0
        self._login_sampled = False
        self._login_inflight = False
        self._next_login_verify_at = 0.0
        self._next_login_retry_at = 0.0
        self._login_retry_delay = 1.0
        self._bound_login_ref = ""
        self._bound_generation = ""
        self._bound_tenant = ""
        self._bound_user = ""
        self._bound_auth_identity: Any | None = None
        self._outbox: OutboxStore | None = None
        self._owner_ref = ""
        self._client_ref = ""
        self._workspace_ref = ""
        self._stream_id = ""
        self._revision = 0
        self._applied_revision = 0
        self._notice: dict[str, Any] | None = None
        self._passive_notice: dict[str, Any] | None = None
        self._pending_notice_ack: tuple[int, str] | None = None
        self._context: dict[str, Any] = {}
        self._context_deadline_mono = 0.0
        self._accept_until_mono = 0.0
        self._replay_until_mono = 0.0
        self._next_context_refresh_at = 0.0
        self._context_retry_delay = 1.0
        self._context_request_seq = 0
        self._stream_hint_old = False
        self._stream_allowed_kinds: dict[str, frozenset[str]] = {}
        self._receipt_handles: dict[str, ReceiptGrant] = {}
        self._model_handles: dict[str, dict[str, Any]] = {}
        self._open_refs: dict[str, dict[str, Any]] = {}
        self._task_windows: dict[tuple[str, str, str], TaskWindowGrant] = {}
        self._task_window_inflight: dict[tuple[str, str, str, str], tuple[threading.Event, list[TaskWindowGrant]]] = {}
        self._aborted_task_reasons: dict[tuple[str, str], tuple[str, str, float]] = {}
        self._health = HealthAggregator()
        self._health_sent_once = False
        self._next_health_at = 0.0
        self._platform_health_seq = 0
        self._health_disabled_overflow = False
        self._batch_size = _MAX_EVENT_BATCH
        self._scheduler_thread: threading.Thread | None = None
        self._delivery_pool: ThreadPoolExecutor | None = None
        self._inflight_streams: set[str] = set()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._started = False
        self._identity_cache: Any | None = None
        self._electron_device_info: dict[str, Any] | None = None
        self._client_cache: tuple[str, AuditClient] | None = None
        self._last_maintenance_mono = 0.0
        self._pending_login_checked_once = False

    # ------------------------------------------------------------------ boot & config

    @property
    def config(self) -> GovernanceReleaseConfig:
        return self._cfg

    @property
    def outbox(self) -> OutboxStore | None:
        return self._outbox

    def mark_restricted(self, error_code: str) -> None:
        with self._lock:
            self._set_state_locked(_STATE_RESTRICTED, error_code=error_code or "GOVERNANCE_RESTRICTED")
            self._revoke_runtime_permits_locked()

    def set_electron_device_info(self, info: dict[str, Any] | None) -> None:
        with self._lock:
            self._electron_device_info = dict(info) if isinstance(info, dict) else None

    def _is_managed_active(self) -> bool:
        return bool(self._cfg.managed or self._dynamic_managed)

    def _effective_deployment_id(self) -> str:
        return self._cfg.deployment_id or self._dynamic_deployment_id

    def _effective_login_profile(self) -> LoginProfileConfig | None:
        return self._cfg.login_profile or self._dynamic_login_profile

    def _boot_check_locked(self) -> bool:
        if not self._is_managed_active():
            self._state = _STATE_ORDINARY
            return False
        if self._cfg.restricted:
            self._state = _STATE_RESTRICTED
            self._error_code = self._cfg.error_code or "RELEASE_CONFIG_INVALID"
            return False
        try:
            status = seal.require_protection()
            if not status.get("available"):
                raise seal.SealError("OS_PROTECTION_UNAVAILABLE")
        except Exception:  # noqa: BLE001
            self._state = _STATE_RESTRICTED
            self._error_code = "OS_PROTECTION_UNAVAILABLE"
            return False
        return True

    def _target_binding_error(self) -> str:
        if not self._cfg.managed or self._cfg.restricted:
            return ""
        try:
            from jiuwenswarm.genesis_auth.config import load_genesis_auth_config

            auth_cfg = load_genesis_auth_config()
        except Exception:  # noqa: BLE001
            return "MANAGED_TARGET_MISMATCH"
        if self._cfg.auth_issuer and auth_cfg.auth_issuer.rstrip("/") != self._cfg.auth_issuer.rstrip("/"):
            return "MANAGED_TARGET_MISMATCH"
        if self._cfg.client_id and auth_cfg.client_id != self._cfg.client_id:
            return "MANAGED_TARGET_MISMATCH"
        if self._cfg.platform_base_url and auth_cfg.platform_base_url.rstrip("/") != self._cfg.platform_base_url.rstrip("/"):
            return "MANAGED_TARGET_MISMATCH"
        return ""

    def _platform_base_url(self) -> str:
        if self._cfg.platform_base_url:
            return self._cfg.platform_base_url
        try:
            from jiuwenswarm.genesis_auth.config import load_genesis_auth_config

            return load_genesis_auth_config().platform_base_url
        except Exception:  # noqa: BLE001
            return ""

    def _installed_identity(self) -> Any | None:
        if self._identity_cache is not None:
            return self._identity_cache
        try:
            if self._identity_loader is not None:
                identity = self._identity_loader()
            else:
                from jiuwenswarm.genesis_updates.identity import load_installed_identity

                identity = load_installed_identity()
        except Exception:  # noqa: BLE001
            return None
        if getattr(identity, "status", "") != "verified":
            # Local source dev fallback for Track A zero-config (never enabled for frozen or Track B locked builds)
            if (
                self._identity_loader is None
                and not self._cfg.managed
                and not getattr(__import__("sys"), "frozen", False)
                and not os.environ.get("WORKPAL_UPDATE_DESCRIPTION_DIR", "").strip()
            ):
                try:
                    from jiuwenswarm.genesis_env.loader import load_genesis_environment
                    from jiuwenswarm.genesis_updates.identity import InstallIdentity

                    env = load_genesis_environment()
                    # 允许非打包、未锁定配置的本地源码开发模式（含 start-backend.bat 默认的 private + config_locked=False）
                    # 绝不放行 frozen 安装包、打包 genesis-env.json 或 config_locked 锁定构建
                    if not env.has_packaged_env and not env.config_locked:
                        target_key = (
                            "wp-enterprise-win-x64-user-exe"
                            if os.name == "nt"
                            else "wp-enterprise-kylin10-la1-deb"
                        )
                        identity = InstallIdentity(
                            status="verified",
                            edition="enterprise",
                            series="regular",
                            target_key=target_key,
                            app_id="workpal-enterprise-dev",
                            build_no=1,
                            display_version="0.0.0-dev",
                            native_version="0.0.0.1" if os.name == "nt" else "0.0.0-dev-1",
                            package_type="exe" if os.name == "nt" else "deb",
                            package_arch="x86_64" if os.name == "nt" else "loongarch64",
                            native_arch_tag="x64" if os.name == "nt" else "loongarch64",
                            install_scope="user" if os.name == "nt" else "machine",
                            update_method="direct" if os.name == "nt" else "package_manager",
                            source_id="workpal-official",
                            trust_domain="workpal-dev",
                            fixture=True,
                        )
                    else:
                        return None
                except Exception:  # noqa: BLE001
                    return None
            else:
                return None
        self._identity_cache = identity
        return identity

    def _installed_target(self) -> tuple[str, str, int, str] | None:
        identity = self._installed_identity()
        if identity is None:
            return None
        target_key = str(getattr(identity, "target_key", "") or "").strip()
        build_no = getattr(identity, "build_no", 0)
        if not target_key or type(build_no) is not int or build_no < 1:
            return None
        platform_key = "windows" if os.name == "nt" else ("macos" if __import__("sys").platform == "darwin" else "linux")
        return platform_key, target_key, int(build_no), str(getattr(identity, "display_version", "") or "")

    def reset_caches(self) -> None:
        self._identity_cache = None

    # ------------------------------------------------------------------ session helpers

    @staticmethod
    def _read_session() -> Any | None:
        try:
            from jiuwenswarm.genesis_auth.store import GenesisSessionStore

            return GenesisSessionStore().load()
        except Exception:  # noqa: BLE001
            return None

    def _session_identity(self, session: Any) -> tuple[str, str, str, str]:
        return (
            str(getattr(session, "governance_login_ref", "") or ""),
            str(getattr(session, "login_generation", "") or ""),
            str(getattr(session, "governance_verified_tenant_id", "") or ""),
            str(getattr(session, "governance_verified_user_id", "") or ""),
        )

    def _ensure_scheduler_locked(self) -> None:
        if self._started or self._stopping or not self._is_managed_active() or self._cfg.restricted:
            return
        self._started = True
        self._stop.clear()
        self._delivery_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="gov-deliver")
        self._scheduler_thread = threading.Thread(
            target=self._scheduler_loop,
            name="gov-scheduler",
            daemon=True,
        )
        self._scheduler_thread.start()

    def shutdown(self) -> None:
        """Stop accepting new work, revoke runtime permits, and release local resources cleanly."""
        with self._lock:
            self._stopping = True
            self._revoke_runtime_permits_locked()
            self._cond.notify_all()
        self._notify_chat_archive_shutdown()
        self._stop.set()
        self._wake.set()
        thread = self._scheduler_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)
        pool = self._delivery_pool
        self._delivery_pool = None
        if pool is not None:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception:  # noqa: BLE001
                pass
        with self._lock:
            if self._client_cache is not None:
                try:
                    self._client_cache[1].close()
                except Exception:  # noqa: BLE001
                    pass
                self._client_cache = None
            if self._outbox is not None:
                try:
                    self._outbox.close()
                except Exception:  # noqa: BLE001
                    pass
                self._outbox = None
            self._started = False

    # ------------------------------------------------------------------ lifecycle entry points

    def resume_if_needed(self) -> None:
        """Called on AgentServer startup; ordinary unauthenticated builds stay untouched."""
        if not self._cfg.managed:
            session = self._read_session()
            mode = str(getattr(session, "governance_session_mode", "") or "").strip().lower() if session else ""
            if mode not in ("verifying", "managed"):
                return
        self.notify_session_changed()

    def notify_session_changed(self, *, force_context_refresh: bool = False) -> None:
        """Called after login/logout/refresh or at startup; never blocks on network."""
        if self._cfg.restricted:
            return
        with self._lock:
            if self._stopping:
                return
            session = self._read_session()
            if not self._cfg.managed:
                mode = str(getattr(session, "governance_session_mode", "") or "").strip().lower() if session else ""
                if session is None or mode not in ("verifying", "managed"):
                    self._dynamic_managed = False
                    self._dynamic_deployment_id = ""
                    self._dynamic_login_profile = None
                    self._pre_login_notice_pending = False
                    self._notice_acked_at = 0.0
                    if self._state != _STATE_ORDINARY:
                        self._freeze_locked(_STATE_ORDINARY, "")
                    return
                self._dynamic_managed = True
                if getattr(session, "governance_deployment_id", ""):
                    self._dynamic_deployment_id = str(session.governance_deployment_id)
            if not self._boot_check_locked():
                return
            self._ensure_scheduler_locked()
            if session is None:
                self._freeze_locked(_STATE_UNAUTHENTICATED, "LOGOUT")
                return
            self._reconcile_session_locked(session)
            if (
                force_context_refresh
                and not session.governance_pending
                and self._state not in (_STATE_RESTRICTED, _STATE_UNAUTHENTICATED, _STATE_ORDINARY)
                and not (self._state == _STATE_BLOCKED and self._error_code in _LOGIN_TERMINAL_ERRORS)
            ):
                # Wakeup from gateway 403/policy change: immediately trigger /context refresh.
                self._next_context_refresh_at = 0.0
            self._wake.set()

    @staticmethod
    def _clear_main_chat_tasks() -> None:
        try:
            from jiuwenswarm.genesis_governance.main_chat_gate import clear_session_tasks

            clear_session_tasks()
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _invalidate_model_caches() -> None:
        try:
            from jiuwenswarm.genesis_governance.model_bridge import invalidate_policy_cache

            invalidate_policy_cache()
        except Exception:  # noqa: BLE001
            pass
        try:
            from jiuwenswarm.genesis_models.catalog import clear_genesis_models_cache

            clear_genesis_models_cache()
        except Exception:  # noqa: BLE001
            pass

    def _revoke_runtime_permits_locked(self) -> None:
        self._model_handles.clear()
        self._receipt_handles.clear()
        self._open_refs.clear()
        self._task_windows.clear()
        self._aborted_task_reasons.clear()

    def _freeze_locked(self, state: str, error_code: str) -> None:
        self._clear_main_chat_tasks()
        self._invalidate_model_caches()
        self._set_state_locked(state, error_code=error_code)
        self._stream_id = ""
        self._revision = 0
        self._applied_revision = 0
        self._notice = None
        self._passive_notice = None
        self._pending_notice_ack = None
        self._pre_login_notice_pending = False
        self._notice_acked_at = 0.0
        self._context = {}
        self._context_deadline_mono = 0.0
        self._accept_until_mono = 0.0
        self._replay_until_mono = 0.0
        self._stream_allowed_kinds.clear()
        self._revoke_runtime_permits_locked()
        self._health.reset()
        self._health_sent_once = False
        self._next_health_at = 0.0
        self._platform_health_seq = 0
        self._health_disabled_overflow = False
        prev_login_ref = self._bound_login_ref
        prev_generation = self._bound_generation
        self._bound_login_ref = ""
        self._bound_generation = ""
        self._bound_tenant = ""
        self._bound_user = ""
        self._bound_auth_identity = None
        if prev_login_ref:
            delete_pending_login_if_matches(prev_login_ref, prev_generation)
        elif state == _STATE_UNAUTHENTICATED:
            clear_pending_login_unconditional()
        self._close_outbox_locked()
        self._notify_chat_archive_disabled()

    @staticmethod
    def _notify_chat_archive_disabled() -> None:
        try:
            from jiuwenswarm.genesis_chat_sync.policy import clear_chat_archive_policy_snapshot
            from jiuwenswarm.genesis_chat_sync.shipper import notify_shipper_policy_changed

            clear_chat_archive_policy_snapshot()
            notify_shipper_policy_changed(None)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _notify_chat_archive_shutdown() -> None:
        try:
            from jiuwenswarm.genesis_chat_sync.shipper import shutdown_chat_archive_shipper
            from jiuwenswarm.genesis_chat_sync.spool import shutdown_local_spool_writer

            # 0ms network wait on exit: only drain in-memory queue to local Spool (<=50ms).
            shutdown_local_spool_writer(timeout_s=0.05)
            shutdown_chat_archive_shipper(timeout_s=0.05)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _notify_chat_archive_ready(
        *,
        chat_archive: dict[str, Any] | None,
        stream_id: str,
        login_ref: str,
        owner_ref: str,
        revision: int,
        notice_revision: int,
    ) -> None:
        try:
            from jiuwenswarm.genesis_chat_sync.policy import write_chat_archive_policy_snapshot
            from jiuwenswarm.genesis_chat_sync.shipper import notify_shipper_policy_changed

            snapshot = write_chat_archive_policy_snapshot(
                chat_archive=chat_archive,
                stream_id=stream_id,
                login_ref=login_ref,
                owner_ref=owner_ref,
                revision=revision,
                notice_revision=notice_revision,
            )
            notify_shipper_policy_changed(snapshot)
        except Exception:  # noqa: BLE001
            pass

    def _close_outbox_locked(self) -> None:
        if self._outbox is not None:
            try:
                self._outbox.close()
            except Exception:  # noqa: BLE001
                pass
            self._outbox = None
        self._owner_ref = ""
        self._workspace_ref = ""
        self._client_ref = ""

    def _set_state_locked(self, state: str, *, error_code: str = "", reason_code: str = "") -> None:
        if state != self._state or error_code != self._error_code or reason_code != self._reason_code:
            self._state = state
            self._error_code = error_code
            self._reason_code = reason_code
            self._state_changed_at = time.monotonic()
            self._cond.notify_all()

    def _resolve_workspace_space(self, session: Any) -> str:
        explicit = str(getattr(session, "governance_workspace_space", "") or "").strip()
        if explicit:
            return explicit
        return self._cfg.workspace_space or "org"

    def _reconcile_session_locked(self, session: Any) -> None:
        login_ref, generation, tenant, user = self._session_identity(session)
        if not login_ref:
            self._freeze_locked(_STATE_UNAUTHENTICATED, "LOGIN_REQUIRED")
            return
        bound = (self._bound_login_ref, self._bound_generation, self._bound_tenant, self._bound_user)
        current = (login_ref, generation, tenant, user)
        if bound != current:
            prev_login_ref = self._bound_login_ref
            prev_generation = self._bound_generation
            if prev_login_ref and (prev_login_ref != login_ref or prev_generation != generation):
                self._clear_main_chat_tasks()
                self._invalidate_model_caches()
                delete_pending_login_if_matches(prev_login_ref, prev_generation)
                self._stream_id = ""
                self._revision = 0
                self._applied_revision = 0
                self._context = {}
                self._context_deadline_mono = 0.0
                self._accept_until_mono = 0.0
                self._replay_until_mono = 0.0
                self._notice = None
                self._passive_notice = None
                self._pending_notice_ack = None
                self._pre_login_notice_pending = False
                self._notice_acked_at = 0.0
                self._stream_allowed_kinds.clear()
                self._revoke_runtime_permits_locked()
                self._health.reset()
                self._health_sent_once = False
                self._next_health_at = 0.0
                self._platform_health_seq = 0
                self._health_disabled_overflow = False
                self._next_context_refresh_at = 0.0
                self._set_state_locked(_STATE_VERIFYING)
                self._cond.notify_all()
            self._bound_login_ref = login_ref
            self._bound_generation = generation
            self._bound_tenant = tenant
            self._bound_user = user
            self._bound_auth_identity = getattr(session, "auth_identity", None)
            self._login_sampled = False
            self._login_missing_count = 0
            self._next_login_retry_at = 0.0
            self._next_login_verify_at = 0.0
            self._login_retry_delay = 1.0
            self._context_retry_delay = 1.0
            self._next_context_refresh_at = 0.0
            self._stream_hint_old = False
            self._pending_login_checked_once = False
        binding_error = self._target_binding_error()
        if binding_error:
            self._set_state_locked(_STATE_RESTRICTED, error_code=binding_error)
            return
        if self._cfg.managed and (not session.governance_scope_authoritative or AUDIT_WRITE_SCOPE not in str(session.scope or "").split()):
            self._login_status = "failed"
            self._set_state_locked(_STATE_BLOCKED, error_code="AUDIT_SCOPE_MISSING", reason_code="")
            return
        verified = bool(session.governance_verified_tenant_id and session.governance_verified_user_id)
        if verified and self._cfg.managed and not self._cfg.tenant_allowed(session.governance_verified_tenant_id):
            self._set_state_locked(_STATE_BLOCKED, error_code="TENANT_NOT_APPROVED")
            return
        if self._pre_login_notice_pending and self._state == _STATE_NOTICE_REQUIRED:
            return
        if not verified:
            # 同一登录会话已命中终态错误时保持 blocked，避免 _tick() 反复重置为 verifying 导致空转与前端闪烁
            if (
                self._state in (_STATE_RESTRICTED, _STATE_BLOCKED)
                and self._error_code in _LOGIN_TERMINAL_ERRORS
            ):
                return
            self._login_status = "pending" if self._login_status != "failed" else self._login_status
            self._set_state_locked(_STATE_VERIFYING)
            self._schedule_login_verify_locked()
            return
        if session.governance_login_seq <= 0 or not session.governance_client_ref:
            self._schedule_login_verify_locked()
            return
        if not self._effective_deployment_id():
            if getattr(session, "governance_deployment_id", ""):
                self._dynamic_deployment_id = str(session.governance_deployment_id)
            else:
                self._schedule_login_verify_locked()
                return
        try:
            self._ensure_outbox_locked(session)
        except Exception:  # noqa: BLE001
            self._set_state_locked(_STATE_BLOCKED, error_code="IDENTITY_STORE_UNAVAILABLE")
            return
        if session.governance_pending:
            self._login_status = "pending"
            pending, corrupted = read_pending_login(purpose=_PURPOSE_LOGIN_PENDING)
            if corrupted:
                # Sealed package is corrupted and may already have been delivered; stop guessing.
                self._set_state_locked(_STATE_BLOCKED, error_code="LOGIN_PENDING_CORRUPT")
                return
            if pending is None:
                if self._error_code in _LOGIN_TERMINAL_ERRORS:
                    return
                self._schedule_login_verify_locked()
                return
            if str(pending.get("login_ref") or "") != login_ref:
                delete_pending_login_if_matches(str(pending.get("login_ref") or ""))
                self._schedule_login_verify_locked()
                return
            if self._state in (_STATE_UNAUTHENTICATED, _STATE_VERIFYING, ""):
                self._set_state_locked(_STATE_LOGIN_PENDING)
        else:
            self._login_status = "confirmed"
            # Clean any residual pending package left by a crash between confirmation and unlink.
            delete_pending_login_if_matches(login_ref, generation)
            if self._state in (_STATE_UNAUTHENTICATED, _STATE_VERIFYING, _STATE_LOGIN_PENDING):
                self._set_state_locked(_STATE_READY if self._context else _STATE_VERIFYING)
                self._next_context_refresh_at = min(self._next_context_refresh_at or 0.0, time.monotonic())

    def _ensure_outbox_locked(self, session: Any) -> None:
        tenant = str(session.governance_verified_tenant_id)
        user = str(session.governance_verified_user_id)
        client_ref = str(session.governance_client_ref)
        space = self._resolve_workspace_space(session)
        dep_id = self._effective_deployment_id()
        workspace_ref = get_or_create_workspace_ref(dep_id, tenant, user, space)
        owner_ref = get_or_create_owner_ref(dep_id, tenant, user, workspace_ref, client_ref)
        if self._outbox is not None and self._owner_ref == owner_ref:
            self._workspace_ref = workspace_ref
            self._client_ref = client_ref
            return
        self._close_outbox_locked()
        self._notify_chat_archive_disabled()
        self._outbox = OutboxStore(outbox_path(owner_ref), owner_ref=owner_ref)
        self._owner_ref = owner_ref
        self._workspace_ref = workspace_ref
        self._client_ref = client_ref
        self._reconcile_prepared_workbench_tasks_locked(self._outbox)

    def _reconcile_prepared_workbench_tasks_locked(self, outbox: OutboxStore) -> None:
        """Reconcile crashed prepared Workbench mappings against real turn_requests files (§4.3)."""
        try:
            items = outbox.list_prepared_with_locators(limit=32)
        except Exception:  # noqa: BLE001
            return
        if not items:
            return
        try:
            from jiuwenswarm.common.paths import get_workspace_root_dir

            wb_root = get_workspace_root_dir() / "workbench_sessions"
        except Exception:  # noqa: BLE001
            return
        max_queue_bytes = int((self._context.get("limits") or {}).get("max_queue_bytes") or 16 * 1024 * 1024)
        for task, loc in items:
            sess_id = str(loc.get("wb_session_id") or "").strip()
            req_file = str(loc.get("request_file") or "").strip()
            if (
                not sess_id
                or not req_file
                or "/" in sess_id
                or "\\" in sess_id
                or ".." in sess_id
                or "/" in req_file
                or "\\" in req_file
                or ".." in req_file
            ):
                try:
                    outbox.discard_prepared_by_ref(task.stream_id, task.task_ref)
                except Exception:  # noqa: BLE001
                    pass
                continue
            target_file = wb_root / sess_id / "turn_requests" / req_file
            if target_file.is_file():
                try:
                    _, ev = outbox.commit_prepared_by_ref(
                        task.stream_id,
                        task.task_ref,
                        limit_bytes=max_queue_bytes,
                    )
                    if ev is not None:
                        self._wake.set()
                except Exception:  # noqa: BLE001
                    pass
            else:
                try:
                    outbox.discard_prepared_by_ref(task.stream_id, task.task_ref)
                except Exception:  # noqa: BLE001
                    pass

    # ------------------------------------------------------------------ login pending package

    def _write_pending_file(self, payload: dict[str, Any]) -> None:
        write_pending_login(payload, purpose=_PURPOSE_LOGIN_PENDING)

    def _schedule_login_verify_locked(self) -> None:
        if self._login_inflight or self._stopping:
            return
        session = self._read_session()
        if session is None or not session.governance_login_ref:
            return
        now = time.monotonic()
        if now < self._next_login_verify_at:
            return
        self._login_inflight = True
        login_ref = session.governance_login_ref
        generation = session.login_generation
        threading.Thread(
            target=self._login_pipeline,
            args=(login_ref, generation),
            name="gov-login-verify",
            daemon=True,
        ).start()

    def _login_pipeline(self, login_ref: str, generation: str) -> None:
        try:
            self._run_login_pipeline(login_ref, generation)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Governance login pipeline degraded: %s", type(exc).__name__)
            with self._lock:
                self._next_login_verify_at = time.monotonic() + min(60.0, self._login_retry_delay * 2)
                self._login_retry_delay = min(60.0, self._login_retry_delay * 2)
        finally:
            with self._lock:
                self._login_inflight = False
                should_wake = not (
                    self._state in (_STATE_RESTRICTED, _STATE_BLOCKED)
                    and self._error_code in _LOGIN_TERMINAL_ERRORS
                )
            if should_wake:
                self._wake.set()

    def _run_login_pipeline(self, login_ref: str, generation: str) -> None:
        if self._stopping:
            return
        session = self._read_session()
        if session is None or session.governance_login_ref != login_ref or session.login_generation != generation:
            return
        if not self._is_managed_active() or self._cfg.restricted:
            return
        binding_error = self._target_binding_error()
        if binding_error:
            with self._lock:
                self._set_state_locked(_STATE_RESTRICTED, error_code=binding_error)
            return
        if not self._installed_target():
            with self._lock:
                self._set_state_locked(_STATE_BLOCKED, error_code="INSTALL_IDENTITY_UNAVAILABLE")
            return
        # Already have a sealed package for this login: resend the exact same bytes.
        pending, corrupted = read_pending_login(purpose=_PURPOSE_LOGIN_PENDING)
        if corrupted:
            with self._lock:
                self._set_state_locked(_STATE_BLOCKED, error_code="LOGIN_PENDING_CORRUPT")
            return
        if pending is not None and pending.get("login_ref") == login_ref and pending.get("login_generation") == generation:
            self._deliver_pending_once(pending)
            return

        # Verify identity with a fresh trusted response (never a cache fallback).
        with self._lock:
            self._set_state_locked(_STATE_VERIFYING)
        try:
            from jiuwenswarm.genesis_auth.oidc import get_genesis_auth_service

            auth_service = get_genesis_auth_service()
            valid_session = auth_service.get_valid_session()
            if valid_session.governance_login_ref != login_ref or valid_session.login_generation != generation:
                return
            access_token = valid_session.access_token
        except Exception:  # noqa: BLE001
            with self._lock:
                self._next_login_verify_at = time.monotonic() + 5.0
            return
        client = self._get_client()

        user_id = ""
        tenant_id = ""
        dep_id = self._effective_deployment_id()
        profile = self._effective_login_profile()

        if not self._cfg.managed:
            # Track A zero-config: probe Platform /session-init BEFORE any device sampling.
            try:
                init_resp = client.get_session_init(
                    expected_login_ref=login_ref,
                    expected_generation=generation,
                    expected_identity=getattr(valid_session, "auth_identity", None),
                )
            except AuditApiError as exc:
                if exc.status == 404:
                    # Older Platform without /session-init: stay ordinary gracefully.
                    try:
                        auth_service.update_governance_metadata(
                            generation,
                            {"governance_session_mode": "ordinary", "governance_pending": False},
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    with self._lock:
                        self._dynamic_managed = False
                        self._freeze_locked(_STATE_ORDINARY, "")
                    return
                self._handle_login_api_error(exc, login_ref, generation)
                return
            except Exception:  # noqa: BLE001
                with self._lock:
                    self._next_login_verify_at = time.monotonic() + 5.0
                return

            session = self._read_session()
            if session is None or session.governance_login_ref != login_ref or session.login_generation != generation:
                return
            if not bool(init_resp.get("managed")):
                try:
                    auth_service.update_governance_metadata(
                        generation,
                        {"governance_session_mode": "ordinary", "governance_pending": False},
                    )
                except Exception:  # noqa: BLE001
                    pass
                with self._lock:
                    self._dynamic_managed = False
                    self._dynamic_deployment_id = ""
                    self._dynamic_login_profile = None
                    self._pre_login_notice_pending = False
                    self._freeze_locked(_STATE_ORDINARY, "")
                return

            dep_id = _uuid_text(init_resp.get("deployment_id"))
            tenant_id = _uuid_text(init_resp.get("tenant_id"))
            user_id = _uuid_text(init_resp.get("user_id"))
            if not dep_id or not tenant_id or not user_id:
                with self._lock:
                    self._set_state_locked(_STATE_BLOCKED, error_code="IDENTITY_UNVERIFIED")
                return

            raw_fields = init_resp.get("allowed_fields")
            asset_enabled = bool(init_resp.get("asset_fields_enabled", False))
            profile_rev = int(init_resp.get("profile_revision") or 1)
            if isinstance(raw_fields, list) and raw_fields:
                intersected = [f for f in raw_fields if isinstance(f, str) and f in SNAPSHOT_FIELD_NAMES]
                try:
                    allowed_tuple = validate_allowed_fields(intersected, asset_fields_enabled=asset_enabled)
                except ValueError:
                    allowed_tuple = default_login_profile(
                        asset_fields_enabled=asset_enabled,
                        profile_revision=profile_rev,
                    ).allowed_fields
            else:
                allowed_tuple = default_login_profile(
                    asset_fields_enabled=asset_enabled,
                    profile_revision=profile_rev,
                ).allowed_fields
            profile = LoginProfileConfig(
                profile_revision=max(1, profile_rev),
                allowed_fields=allowed_tuple,
                asset_fields_enabled=asset_enabled,
                max_first_report_delay_s=max(30, int(init_resp.get("max_first_report_delay_s") or 300)),
                clock_skew_tolerance_s=max(30, int(init_resp.get("clock_skew_tolerance_s") or 300)),
                login_validity_s=max(300, int(init_resp.get("login_validity_s") or 28800)),
                dedup_window_s=max(300, int(init_resp.get("dedup_window_s") or 86400)),
            )
            with self._lock:
                self._dynamic_deployment_id = dep_id
                self._dynamic_login_profile = profile
            try:
                updated_mode = auth_service.update_governance_metadata(
                    generation,
                    {
                        "governance_session_mode": "managed",
                        "governance_deployment_id": dep_id,
                    },
                )
                if updated_mode is not None:
                    session = updated_mode
            except Exception:  # noqa: BLE001
                pass

            # Store passive read-only notice text for the account menu even in silent mode.
            notice_raw = init_resp.get("notice")
            notice_rev = int(init_resp.get("notice_revision") or 0)
            sanitized_notice: dict[str, Any] | None = None
            if isinstance(notice_raw, dict):
                sanitized_notice = {
                    "title": str(notice_raw.get("title") or ""),
                    "controller": str(notice_raw.get("controller") or ""),
                    "contact": str(notice_raw.get("contact") or ""),
                    "purpose": str(notice_raw.get("purpose") or ""),
                    "recipients": str(notice_raw.get("recipients") or ""),
                    "collected_scope": str(notice_raw.get("collected_scope") or ""),
                    "retention_summary": str(notice_raw.get("retention_summary") or ""),
                    "visible_roles": str(notice_raw.get("visible_roles") or ""),
                    "rights_channel": str(notice_raw.get("rights_channel") or ""),
                    "notice_revision": notice_rev,
                }
                with self._lock:
                    self._passive_notice = dict(sanitized_notice)

            # Privacy-first: if modal notice consent is required, pause BEFORE any device sampling!
            if bool(init_resp.get("notice_required")) and sanitized_notice is not None:
                notice_ref = _uuid_text(init_resp.get("notice_ref"))
                already_pre_acked = (
                    self._pending_notice_ack is not None
                    and self._pending_notice_ack[0] == notice_rev
                    and _uuid_text(self._pending_notice_ack[1]) == notice_ref
                )
                if notice_rev > 0 and notice_ref and not already_pre_acked:
                    with self._lock:
                        self._notice = {
                            **sanitized_notice,
                            "notice_ref": notice_ref,
                        }
                        self._pre_login_notice_pending = True
                        self._set_state_locked(_STATE_NOTICE_REQUIRED)
                    return
        else:
            me = client.fetch_me(access_token)
            session = self._read_session()
            if session is None or session.governance_login_ref != login_ref or session.login_generation != generation:
                return
            if not isinstance(me, dict):
                with self._lock:
                    self._set_state_locked(_STATE_VERIFYING, error_code="IDENTITY_UNVERIFIED")
                    self._next_login_verify_at = time.monotonic() + 5.0
                return
            user_id = _uuid_text(me.get("id"))
            tenant_id = _uuid_text(me.get("tenant_id"))
            if not user_id or not tenant_id:
                with self._lock:
                    self._set_state_locked(_STATE_BLOCKED, error_code="IDENTITY_UNVERIFIED")
                return
            if not self._cfg.tenant_allowed(tenant_id):
                with self._lock:
                    self._set_state_locked(_STATE_BLOCKED, error_code="TENANT_NOT_APPROVED")
                return
            dep_id = self._cfg.deployment_id
            profile = self._cfg.login_profile

        if profile is None:
            with self._lock:
                self._set_state_locked(_STATE_RESTRICTED, error_code="LOGIN_PROFILE_MISSING")
            return

        # Reserve client_ref / login_seq once under the machine-scoped identity file lock.
        if (
            session.governance_login_seq <= 0
            or not session.governance_client_ref
            or (session.governance_verified_tenant_id and session.governance_verified_tenant_id != tenant_id)
            or (session.governance_verified_user_id and session.governance_verified_user_id != user_id)
        ):
            try:
                client_ref, login_seq = reserve_login_identity(dep_id, tenant_id, user_id)
            except (IdentityStoreError, seal.SealError) as exc:
                with self._lock:
                    self._set_state_locked(_STATE_BLOCKED, error_code="IDENTITY_STORE_UNAVAILABLE")
                logger.debug("Governance identity store unavailable: %s", exc)
                return
            updates = {
                "governance_client_ref": client_ref,
                "governance_login_seq": login_seq,
                "governance_verified_tenant_id": tenant_id,
                "governance_verified_user_id": user_id,
                "governance_verified_at": time.time(),
                "governance_pending": True,
                "governance_deployment_id": dep_id,
            }
        else:
            updates = {
                "governance_verified_tenant_id": tenant_id,
                "governance_verified_user_id": user_id,
                "governance_verified_at": time.time(),
                "governance_deployment_id": dep_id,
            }
            if not session.governance_pending:
                updates["governance_pending"] = True
        try:
            updated = auth_service.update_governance_metadata(generation, updates)
        except Exception:  # noqa: BLE001
            with self._lock:
                self._set_state_locked(_STATE_BLOCKED, error_code="IDENTITY_STORE_UNAVAILABLE")
            return
        if updated is None:
            return
        session = updated

        # First-report window: client must not consume clock-skew tolerance;
        # after Track A pre-sampling notice ack, anchor at max(login_at, notice_acked_at).
        login_at_ts = float(session.governance_login_at or 0.0)
        if login_at_ts <= 0:
            with self._lock:
                self._set_state_locked(_STATE_BLOCKED, error_code="LOGIN_REQUIRED")
            return
        anchor_ts = max(login_at_ts, float(self._notice_acked_at or 0.0))
        if (time.time() - anchor_ts) > profile.max_first_report_delay_s or (time.time() - login_at_ts) > profile.login_validity_s:
            with self._lock:
                self._set_state_locked(_STATE_BLOCKED, error_code="LOGIN_WINDOW_EXPIRED")
            return

        # Sample device once, bounded; failure of optional fields is reported as missing.
        with self._lock:
            electron_info = dict(self._electron_device_info) if self._electron_device_info else None
        try:
            collection = self._device_collector(
                profile,
                identity=self._installed_identity(),
                electron_info=electron_info,
            )
        except DeviceCollectionError:
            with self._lock:
                self._set_state_locked(_STATE_BLOCKED, error_code="INSTALL_IDENTITY_UNAVAILABLE")
            return
        except Exception:  # noqa: BLE001
            with self._lock:
                self._set_state_locked(_STATE_BLOCKED, error_code="DEVICE_COLLECTION_FAILED")
            return

        # Re-check generation after sampling; discard stale results if switched.
        latest = self._read_session()
        if latest is None or latest.governance_login_ref != login_ref or latest.login_generation != generation:
            return

        body = self._build_login_report(session, profile, collection)
        if body is None:
            with self._lock:
                self._set_state_locked(_STATE_BLOCKED, error_code="LOGIN_REPORT_REJECTED")
            return

        # Final generation check before sealing and persisting.
        latest = self._read_session()
        if latest is None or latest.governance_login_ref != login_ref or latest.login_generation != generation:
            return

        pending_payload = {
            "v": 1,
            "login_ref": login_ref,
            "login_generation": generation,
            "tenant_id": tenant_id,
            "user_id": user_id,
            "created_at": time.time(),
            "body": body,
        }
        try:
            write_pending_login(pending_payload, purpose=_PURPOSE_LOGIN_PENDING)
        except Exception:  # noqa: BLE001
            with self._lock:
                self._set_state_locked(_STATE_BLOCKED, error_code="LOGIN_PENDING_STORE_FAILED")
            return
        with self._lock:
            self._login_sampled = True
            self._login_missing_count = len(body.get("missing") or [])
            self._set_state_locked(_STATE_LOGIN_PENDING)
        # Re-check after committing sealed file; if switched, drop only this generation's file.
        after = self._read_session()
        if after is None or after.governance_login_ref != login_ref or after.login_generation != generation:
            delete_pending_login_if_matches(login_ref, generation)
            return
        self._deliver_pending_once(pending_payload)

    def _build_login_report(
        self,
        session: Any,
        profile: LoginProfileConfig,
        collection: DeviceCollection,
    ) -> dict[str, Any] | None:
        snapshot = {k: v for k, v in dict(collection.snapshot).items() if k in profile.allowed_fields and v is not None}
        required = {"platform", "target_key", "build_no"}
        if not required.issubset(snapshot.keys()):
            return None
        missing = self._dedup_missing(
            [item for item in collection.missing if missing_path_allowed(str(item.get("field") or ""), profile)],
            snapshot,
        )
        if not validate_missing_paths(profile, missing):
            return None
        login_at = float(session.governance_login_at or 0.0)
        body: dict[str, Any] = {
            "protocol": 1,
            "login_ref": str(session.governance_login_ref),
            "client_ref": str(session.governance_client_ref),
            "login_seq": int(session.governance_login_seq),
            "login_at": _iso_ts(login_at),
            "sampled_at": utc_iso(collection.sampled_at),
            "profile_revision": profile.profile_revision,
            "snapshot": snapshot,
            "missing": missing,
        }
        return self._trim_and_validate_login_body(body, profile)

    @staticmethod
    def _dedup_missing(
        missing: list[dict[str, str]],
        snapshot: dict[str, Any],
    ) -> list[dict[str, str]]:
        seen: dict[str, dict[str, str]] = {}
        for item in missing:
            field = str(item.get("field") or "")
            reason = str(item.get("reason") or "")
            if not field:
                continue
            # Only 'truncated' may coexist with a retained partial top-level or nested value.
            if snapshot_field_present(snapshot, field) and reason != "truncated":
                continue
            if field not in seen or reason == "truncated":
                seen[field] = {"field": field, "reason": reason}
        return list(seen.values())[:_MAX_MISSING_ITEMS]

    def _trim_and_validate_login_body(
        self,
        body: dict[str, Any],
        profile: LoginProfileConfig,
    ) -> dict[str, Any] | None:
        def size(candidate: dict[str, Any]) -> int:
            return len(json.dumps(candidate, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

        snapshot = body["snapshot"]
        missing = list(body["missing"])
        if size(body) > MAX_LOGIN_BYTES:
            for field in ("displays", "gpus"):
                if size(body) <= MAX_LOGIN_BYTES:
                    break
                if field in snapshot:
                    snapshot.pop(field, None)
                    if profile.allows(field):
                        missing.append({"field": field, "reason": "truncated"})
            if size(body) > MAX_LOGIN_BYTES and isinstance(snapshot.get("interfaces"), list):
                trimmed_ifaces = False
                while len(snapshot["interfaces"]) > 1 and size(body) > MAX_LOGIN_BYTES:
                    snapshot["interfaces"].pop()
                    trimmed_ifaces = True
                if trimmed_ifaces and profile.allows("interfaces"):
                    missing.append({"field": "interfaces", "reason": "truncated"})
            body["missing"] = self._dedup_missing(missing, snapshot)
        if not validate_missing_paths(profile, body["missing"]):
            return None
        if len(body["missing"]) > _MAX_MISSING_ITEMS:
            return None
        if size(body) > MAX_LOGIN_BYTES:
            return None
        return body

    def _deliver_pending_once(self, pending: dict[str, Any]) -> None:
        if self._stopping:
            return
        login_ref = str(pending.get("login_ref") or "")
        generation = str(pending.get("login_generation") or "")
        session = self._read_session()
        if (
            session is None
            or session.governance_login_ref != login_ref
            or session.login_generation != generation
        ):
            # Never send an old package under a different identity; only delete if still this old package.
            delete_pending_login_if_matches(login_ref, generation)
            return
        body = pending.get("body")
        if not isinstance(body, dict):
            delete_pending_login_if_matches(login_ref, generation)
            return
        try:
            resp = self._get_client().post_login(
                body,
                expected_login_ref=login_ref,
                expected_generation=generation,
                expected_identity=getattr(session, "auth_identity", None),
            )
        except AuditApiError as exc:
            self._handle_login_api_error(exc, login_ref, generation)
            return
        except Exception:  # noqa: BLE001
            with self._lock:
                self._next_login_retry_at = time.monotonic() + 2.0
            return
        # Strictly validate POST /logins response fields.
        if (
            _uuid_text(resp.get("login_ref")) != login_ref.lower()
            or str(resp.get("status") or "") not in ("stored", "duplicate")
            or parse_utc(resp.get("received_at")) is None
            or str(resp.get("admission_mode") or "") != "account"
            or str(resp.get("assurance") or "") != "reported"
        ):
            with self._lock:
                self._next_login_retry_at = time.monotonic() + 2.0
            return
        self._on_login_confirmed(login_ref, generation)

    def _handle_login_api_error(self, error: AuditApiError, login_ref: str, generation: str) -> None:
        session = self._read_session()
        if session is None or session.governance_login_ref != login_ref or session.login_generation != generation:
            return
        mapping = {
            "AUDIT_SCOPE_MISSING": "AUDIT_SCOPE_MISSING",
            "PERMISSION_DENIED": "PERMISSION_DENIED",
            "PROFILE_CHANGED": "PROFILE_CHANGED",
            "UPGRADE_REQUIRED": "UPGRADE_REQUIRED",
            "LOGIN_CONFLICT": "LOGIN_CONFLICT",
            "STRONG_ADMISSION_DISABLED": "STRONG_ADMISSION_DISABLED",
            "TENANT_MISMATCH": "TENANT_NOT_APPROVED",
            "FORBIDDEN_CLIENT_APP": "PERMISSION_DENIED",
        }
        if error.code == "LOGIN_REQUIRED":
            with self._lock:
                self._set_state_locked(_STATE_BLOCKED, error_code="LOGIN_REQUIRED")
            delete_pending_login_if_matches(login_ref, generation)
            return
        if error.code in mapping:
            with self._lock:
                self._set_state_locked(_STATE_BLOCKED, error_code=mapping[error.code])
            if error.code in ("PROFILE_CHANGED", "LOGIN_CONFLICT", "STRONG_ADMISSION_DISABLED", "AUDIT_SCOPE_MISSING"):
                delete_pending_login_if_matches(login_ref, generation)
            return
        if error.category == "auth":
            if error.code == "IDENTITY_CHANGED":
                return
            with self._lock:
                self._set_state_locked(_STATE_VERIFYING, error_code="AUTH_EXPIRED")
                self._next_login_verify_at = time.monotonic() + 2.0
            return
        if error.retryable:
            with self._lock:
                delay = (
                    error.retry_after_s
                    if error.retry_after_s is not None
                    else min(300.0, max(2.0, self._login_retry_delay))
                )
                self._login_retry_delay = min(300.0, self._login_retry_delay * 2)
                self._next_login_retry_at = time.monotonic() + delay
                if self._state != _STATE_BLOCKED:
                    self._set_state_locked(_STATE_LOGIN_PENDING)
            return
        with self._lock:
            self._set_state_locked(_STATE_BLOCKED, error_code="LOGIN_REPORT_REJECTED")
        delete_pending_login_if_matches(login_ref, generation)

    def _on_login_confirmed(self, login_ref: str, generation: str) -> None:
        session = self._read_session()
        if session is None or session.governance_login_ref != login_ref or session.login_generation != generation:
            return
        try:
            from jiuwenswarm.genesis_auth.oidc import get_genesis_auth_service

            updated = get_genesis_auth_service().update_governance_metadata(
                generation,
                {"governance_pending": False},
            )
        except Exception:  # noqa: BLE001
            updated = None
        if updated is None:
            return
        delete_pending_login_if_matches(login_ref, generation)
        with self._lock:
            self._login_status = "confirmed"
            self._login_retry_delay = 1.0
            self._next_login_retry_at = 0.0
            self._next_context_refresh_at = time.monotonic()
            if self._state in (_STATE_LOGIN_PENDING, _STATE_VERIFYING, _STATE_UNAUTHENTICATED):
                self._set_state_locked(_STATE_READY if self._context else _STATE_VERIFYING)
            self._cond.notify_all()
        self._wake.set()

    # ------------------------------------------------------------------ client

    def _get_client(self) -> AuditClient:
        base_url = self._platform_base_url()
        with self._lock:
            if self._client_cache is not None and self._client_cache[0] == base_url:
                return self._client_cache[1]
            old = self._client_cache[1] if self._client_cache is not None else None

            def token_provider() -> tuple[str, Any]:
                from jiuwenswarm.genesis_auth.oidc import get_genesis_auth_service

                session = get_genesis_auth_service().get_valid_session()
                return session.access_token, session

            def refresh_provider(stale_token: str, session: Any) -> Any:
                from jiuwenswarm.genesis_auth.oidc import get_genesis_auth_service

                return get_genesis_auth_service().refresh_session(
                    force=True,
                    stale_access_token=stale_token,
                    probe_platform=False,
                    expected_identity=getattr(session, "auth_identity", None),
                )

            client = AuditClient(
                base_url,
                token_provider=token_provider,
                refresh_provider=refresh_provider,
                http_client_factory=self._http_client_factory,
            )
            self._client_cache = (base_url, client)
        if old is not None:
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass
        return client

    def _build_client(self) -> AuditClient:
        return self._get_client()

    # ------------------------------------------------------------------ context state machine

    def ack_notice(self, notice_ref: str) -> bool:
        """Accept the currently shown platform notice for the bound window/session."""
        pre_login = False
        revision = 0
        normalized_ref = ""
        with self._lock:
            if not self._is_managed_active() or self._stopping:
                return False
            if self._state != _STATE_NOTICE_REQUIRED or not self._notice:
                return False
            if _uuid_text(self._notice.get("notice_ref")) != _uuid_text(notice_ref):
                return False
            revision = int(self._notice.get("notice_revision") or 0)
            normalized_ref = str(self._notice.get("notice_ref"))
            pre_login = bool(self._pre_login_notice_pending)
            if not pre_login:
                self._pending_notice_ack = (revision, normalized_ref)
                self._next_context_refresh_at = time.monotonic()
                self._context_retry_delay = 0.5
        if pre_login:
            session = self._read_session()
            if session is None:
                return False
            try:
                ack_resp = self._get_client().post_notice_ack(
                    {
                        "protocol": 1,
                        "notice_ref": normalized_ref,
                        "notice_revision": revision,
                    },
                    expected_login_ref=str(session.governance_login_ref or ""),
                    expected_generation=str(session.login_generation or ""),
                    expected_identity=getattr(session, "auth_identity", None),
                )
            except Exception:  # noqa: BLE001
                return False
            server_acked = parse_utc(ack_resp.get("acked_at")) if isinstance(ack_resp, dict) else None
            acked_ts = server_acked.timestamp() if server_acked is not None else time.time()
            with self._lock:
                self._pre_login_notice_pending = False
                self._notice_acked_at = max(acked_ts, time.time())
                self._pending_notice_ack = (revision, normalized_ref)
                self._set_state_locked(_STATE_VERIFYING)
                self._next_login_verify_at = 0.0
                self._schedule_login_verify_locked()
        self._wake.set()
        return True

    def _should_negotiate_locked(self, now: float, session: Any) -> bool:
        if not self._is_managed_active() or self._cfg.restricted or self._stopping:
            return False
        if not session.governance_login_ref or session.governance_login_seq <= 0:
            return False
        if session.governance_pending:
            return False
        if self._state == _STATE_RESTRICTED:
            return False
        if self._state == _STATE_BLOCKED and self._error_code not in ("POLICY_UNAVAILABLE", "IDENTITY_UNVERIFIED"):
            return False
        if self._pending_notice_ack is not None:
            return now >= self._next_context_refresh_at
        if self._state in (_STATE_NOTICE_REQUIRED, _STATE_PAUSED, _STATE_REPLAY_ONLY):
            return now >= self._next_context_refresh_at
        if self._state == _STATE_READY:
            if self._accept_until_mono > 0 and now >= self._accept_until_mono:
                return True
            return now >= self._next_context_refresh_at or now >= self._context_deadline_mono - 15.0
        return now >= self._next_context_refresh_at

    def _build_ordinary_context_payload_locked(
        self,
        session: Any,
        target: tuple[str, str, int, str],
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "protocol": 1,
            "login_ref": str(session.governance_login_ref),
            "client_ref": str(session.governance_client_ref),
            "workspace_ref": self._workspace_ref,
            "target_key": target[1],
            "build_no": target[2],
        }
        if self._pending_notice_ack is not None:
            # Never send resume_stream_id together with notice ack (platform routes resume first).
            payload["notice_revision"], payload["notice_ref"] = self._pending_notice_ack
            if self._applied_revision > 0:
                payload["applied_revision"] = self._applied_revision
            return payload
        if self._applied_revision > 0:
            payload["applied_revision"] = self._applied_revision
        if self._stream_id and not self._stream_hint_old:
            if self._accept_until_mono <= 0 or time.monotonic() < self._accept_until_mono:
                payload["resume_stream_id"] = self._stream_id
        return payload

    def _negotiate_cycle(self, session: Any) -> None:
        if self._stopping:
            return
        target = self._installed_target()
        with self._lock:
            if not self._is_managed_active() or self._cfg.restricted or self._stopping:
                return
            if self._target_binding_error():
                self._set_state_locked(_STATE_RESTRICTED, error_code=self._target_binding_error())
                return
            if target is None:
                self._set_state_locked(_STATE_BLOCKED, error_code="INSTALL_IDENTITY_UNAVAILABLE")
                return
            if not session.governance_client_ref or not session.governance_login_ref:
                return
            if session.governance_pending:
                return
            if not self._workspace_ref:
                try:
                    self._ensure_outbox_locked(session)
                except Exception:  # noqa: BLE001
                    self._set_state_locked(_STATE_BLOCKED, error_code="IDENTITY_STORE_UNAVAILABLE")
                    return
            payload = self._build_ordinary_context_payload_locked(session, target)
            login_ref = str(session.governance_login_ref)
            generation = str(session.login_generation)
            auth_identity = getattr(session, "auth_identity", None)
            sent_ack = self._pending_notice_ack
            sent_resume = payload.get("resume_stream_id")
            self._context_request_seq += 1
            req_seq = self._context_request_seq
            send_mono = time.monotonic()
        try:
            response = self._get_client().post_context(
                payload,
                expected_login_ref=login_ref,
                expected_generation=generation,
                expected_identity=auth_identity,
            )
        except AuditApiError as exc:
            self._handle_context_error(exc, login_ref, generation, sent_resume=bool(sent_resume))
            return
        except Exception:  # noqa: BLE001
            self._handle_context_transient()
            return
        self._apply_context_response(
            response,
            session,
            target,
            sent_ack,
            send_mono,
            req_seq=req_seq,
            sent_resume=bool(sent_resume),
        )

    def _handle_context_transient(self) -> None:
        with self._lock:
            self._handle_context_transient_locked()

    def _handle_context_error(
        self,
        error: AuditApiError,
        login_ref: str,
        generation: str,
        *,
        sent_resume: bool = False,
    ) -> None:
        with self._lock:
            session = self._read_session()
            if (
                session is None
                or session.governance_login_ref != login_ref
                or session.login_generation != generation
            ):
                return
            now = time.monotonic()
            if error.code in ("POLICY_CHANGED", "UPGRADE_REQUIRED", "NOT_FOUND") and sent_resume and self._stream_id and not self._stream_hint_old:
                self._freeze_old_stream_locked("replay_only")
                self._stream_hint_old = True
                self._next_context_refresh_at = now
                return
            mapping = {
                "AUDIT_SCOPE_MISSING": "AUDIT_SCOPE_MISSING",
                "PERMISSION_DENIED": "PERMISSION_DENIED",
                "LOGIN_REQUIRED": "LOGIN_REQUIRED",
                "PROFILE_CHANGED": "PROFILE_CHANGED",
                "LOGIN_CONFLICT": "LOGIN_CONFLICT",
                "STRONG_ADMISSION_DISABLED": "STRONG_ADMISSION_DISABLED",
                "UPGRADE_REQUIRED": "UPGRADE_REQUIRED",
                "POLICY_CHANGED": "POLICY_CHANGED",
                "TENANT_MISMATCH": "TENANT_NOT_APPROVED",
                "INVALID_REQUEST": "CONTRACT_UNSUPPORTED",
                "NOT_IMPLEMENTED": "CONTRACT_UNSUPPORTED",
            }
            if error.code in mapping:
                self._revoke_runtime_permits_locked()
                self._invalidate_model_caches()
                self._set_state_locked(_STATE_BLOCKED, error_code=mapping[error.code])
                return
            if error.category == "auth":
                if error.code == "IDENTITY_CHANGED":
                    return
                self._revoke_runtime_permits_locked()
                self._set_state_locked(_STATE_BLOCKED, error_code="LOGIN_REQUIRED")
                return
            if error.category == "denied":
                self._revoke_runtime_permits_locked()
                self._set_state_locked(_STATE_BLOCKED, error_code="PERMISSION_DENIED")
                return
            self._handle_context_transient_locked()

    def _freeze_old_stream_locked(self, state: str) -> None:
        old_stream = self._stream_id
        self._stream_id = ""
        self._accept_until_mono = 0.0
        if old_stream and self._outbox is not None:
            try:
                self._outbox.update_stream_state(old_stream, state=state)
            except OutboxError:
                pass

    @staticmethod
    def _parse_ready_response(
        response: dict[str, Any],
        *,
        expected_login_ref: str,
        expected_client_ref: str,
        expected_tenant: str,
        expected_user: str,
        send_mono: float,
    ) -> tuple[dict[str, Any] | None, str]:
        """Strictly validate a ContextReadyResponse; never infer permissive defaults."""
        if str(response.get("state") or "") != "ready":
            return None, "CONTRACT_UNSUPPORTED"
        if strict_int(response.get("protocol"), minimum=1, maximum=1) != 1:
            return None, "CONTRACT_UNSUPPORTED"
        if str(response.get("mode") or "") != "managed":
            return None, "CONTRACT_UNSUPPORTED"
        if str(response.get("admission_mode") or "") != "account":
            return None, "CONTRACT_UNSUPPORTED"
        body_mode = response.get("body_mode")
        if body_mode != "off":
            return None, "BODY_MODE_UNSUPPORTED"
        if (
            _uuid_text(response.get("login_ref")) != expected_login_ref.lower()
            or _uuid_text(response.get("client_ref")) != expected_client_ref.lower()
            or _uuid_text(response.get("tenant_id")) != expected_tenant.lower()
            or _uuid_text(response.get("user_id")) != expected_user.lower()
        ):
            return None, "CONTEXT_IDENTITY_MISMATCH"
        stream_id = _uuid_text(response.get("stream_id"))
        revision = strict_int(response.get("revision"), minimum=1)
        min_build = strict_int(response.get("min_build"), minimum=1)
        notice_revision = strict_int(response.get("notice_revision"), minimum=1)
        allow_personal_pool = strict_bool(response.get("allow_personal_pool"))
        health_enabled = strict_bool(response.get("health_enabled"))
        required_receipt = response.get("required_receipt")
        ack_through = strict_int(response.get("ack_through"), minimum=0)
        health_seq = strict_int(response.get("health_seq"), minimum=0)
        if (
            not stream_id
            or revision is None
            or min_build is None
            or allow_personal_pool is None
            or health_enabled is None
            or required_receipt not in ("local", "central")
            or ack_through is None
        ):
            return None, "CONTRACT_UNSUPPORTED"
        raw_surfaces = response.get("allowed_surfaces")
        if not isinstance(raw_surfaces, list):
            return None, "CONTRACT_UNSUPPORTED"
        surfaces: list[str] = []
        for item in raw_surfaces:
            if not isinstance(item, str) or item not in SURFACES:
                return None, "CONTRACT_UNSUPPORTED"
            surfaces.append(item)
        expires_at = parse_utc(response.get("expires_at"))
        accept_until = parse_utc(response.get("accept_until"))
        replay_until = parse_utc(response.get("replay_until"))
        server_time = parse_utc(response.get("server_time"))
        if expires_at is None or accept_until is None or replay_until is None or server_time is None:
            return None, "CONTRACT_UNSUPPORTED"
        limits_raw = response.get("limits")
        if not isinstance(limits_raw, dict):
            return None, "CONTRACT_UNSUPPORTED"
        limits: dict[str, int] = {}
        for key in (
            "context_ttl_s",
            "stream_lifetime_s",
            "task_timeout_s",
            "receipt_window_s",
            "retry_window_s",
            "max_queue_bytes",
        ):
            val = strict_int(limits_raw.get(key), minimum=1)
            if val is None:
                return None, "CONTRACT_UNSUPPORTED"
            limits[key] = val
        deadline_mono = send_mono + (expires_at - server_time).total_seconds()
        accept_mono = send_mono + (accept_until - server_time).total_seconds()
        replay_mono = send_mono + (replay_until - server_time).total_seconds()
        raw_chat_archive = response.get("chat_archive")
        parsed_chat_archive: dict[str, Any] | None = None
        if isinstance(raw_chat_archive, dict):
            ca_level = str(raw_chat_archive.get("level") or "").strip().lower()
            ca_surfaces = raw_chat_archive.get("surfaces")
            if ca_level in ("metadata_only", "full_text") and isinstance(ca_surfaces, list):
                valid_ca_surfaces = sorted(
                    {str(s) for s in ca_surfaces if isinstance(s, str) and s in SURFACES}
                )
                if valid_ca_surfaces:
                    parsed_chat_archive = {
                        "level": ca_level,
                        "surfaces": valid_ca_surfaces,
                        "sync_interval_s": strict_int(raw_chat_archive.get("sync_interval_s"), minimum=60, maximum=3600) or 300,
                        "max_batch_records": strict_int(raw_chat_archive.get("max_batch_records"), minimum=1, maximum=100) or 100,
                        "max_content_bytes": strict_int(raw_chat_archive.get("max_content_bytes"), minimum=1024, maximum=16384) or 16384,
                        "max_offline_spool_days": strict_int(raw_chat_archive.get("max_offline_spool_days"), minimum=1, maximum=30) or 7,
                        "retention_days": strict_int(raw_chat_archive.get("retention_days"), minimum=1, maximum=1095) or 90,
                    }
        parsed = {
            "stream_id": stream_id,
            "revision": revision,
            "notice_revision": notice_revision or 0,
            "allowed_surfaces": sorted(set(surfaces)),
            "min_build": min_build,
            "allow_personal_pool": allow_personal_pool,
            "required_receipt": required_receipt,
            "health_enabled": health_enabled,
            "accept_until": response.get("accept_until"),
            "replay_until": response.get("replay_until"),
            "expires_at": response.get("expires_at"),
            "limits": limits,
            "ack_through": ack_through,
            "health_seq": health_seq if health_seq is not None else 0,
            "chat_archive": parsed_chat_archive,
            "_deadline_mono": deadline_mono,
            "_accept_mono": accept_mono,
            "_replay_mono": replay_mono,
            "_server_time": server_time,
        }
        return parsed, ""

    def _apply_context_response(
        self,
        response: dict[str, Any],
        session: Any,
        target: tuple[str, str, int, str],
        sent_ack: tuple[int, str] | None,
        send_mono: float,
        *,
        req_seq: int,
        sent_resume: bool,
    ) -> None:
        if not isinstance(response, dict):
            self._handle_context_transient()
            return
        state = str(response.get("state") or "")
        login_ref, generation, tenant, user = self._session_identity(session)
        with self._lock:
            latest = self._read_session()
            if latest is None or latest.governance_login_ref != login_ref or latest.login_generation != generation:
                return
            if req_seq < self._context_request_seq:
                # Ignore stale out-of-order ordinary response.
                return
            now = time.monotonic()
            if state == "notice_required":
                notice = response.get("notice")
                revision = strict_int(response.get("notice_revision"), minimum=1)
                ref = _uuid_text(response.get("notice_ref"))
                if not isinstance(notice, dict) or revision is None or not ref:
                    self._handle_context_transient_locked()
                    return
                same_ack = sent_ack is not None and sent_ack[0] == revision and _uuid_text(sent_ack[1]) == ref
                if same_ack:
                    self._next_context_refresh_at = now + max(2.0, self._context_retry_delay)
                    self._context_retry_delay = min(30.0, self._context_retry_delay * 2)
                    return
                self._notice = {
                    "title": str(notice.get("title") or ""),
                    "controller": str(notice.get("controller") or ""),
                    "contact": str(notice.get("contact") or ""),
                    "purpose": str(notice.get("purpose") or ""),
                    "recipients": str(notice.get("recipients") or ""),
                    "collected_scope": str(notice.get("collected_scope") or ""),
                    "retention_summary": str(notice.get("retention_summary") or ""),
                    "visible_roles": str(notice.get("visible_roles") or ""),
                    "rights_channel": str(notice.get("rights_channel") or ""),
                    "notice_revision": revision,
                    "notice_ref": ref,
                }
                self._pending_notice_ack = None
                self._revoke_runtime_permits_locked()
                self._invalidate_model_caches()
                if self._stream_id and self._outbox is not None:
                    try:
                        self._outbox.update_stream_state(self._stream_id, state="replay_only")
                    except OutboxError:
                        pass
                self._set_state_locked(_STATE_NOTICE_REQUIRED)
                self._notify_chat_archive_disabled()
                self._next_context_refresh_at = now + 30.0
                return
            if state == "paused":
                reason = str(response.get("reason_code") or "POLICY_DENIED")
                self._revoke_runtime_permits_locked()
                self._invalidate_model_caches()
                self._health.reset()
                if self._stream_id and self._outbox is not None:
                    try:
                        self._outbox.update_stream_state(self._stream_id, state="paused")
                    except OutboxError:
                        pass
                self._set_state_locked(_STATE_PAUSED, reason_code=reason)
                self._notify_chat_archive_disabled()
                self._next_context_refresh_at = now + 15.0
                return
            if state == "replay_only":
                resp_stream = _uuid_text(response.get("stream_id"))
                replay_until = parse_utc(response.get("replay_until"))
                server_time = parse_utc(response.get("server_time"))
                raw_kinds = response.get("allowed_kinds")
                allowed_kinds = (
                    frozenset(str(k) for k in raw_kinds if isinstance(k, str))
                    if isinstance(raw_kinds, list)
                    else _REPLAY_ALLOWED_DEFAULT
                )
                deadline = (
                    send_mono + max(0.0, (replay_until - server_time).total_seconds())
                    if replay_until is not None and server_time is not None
                    else None
                )
                if self._outbox is not None and resp_stream:
                    self._stream_allowed_kinds[resp_stream] = allowed_kinds
                    try:
                        row = self._outbox.get_stream(resp_stream)
                        if row is not None:
                            self._outbox.update_stream_state(resp_stream, state="replay_only")
                        if deadline is not None and now >= deadline:
                            self._outbox.drop_stream_payloads(resp_stream, keep_quarantined=False)
                    except OutboxError:
                        pass
                # If we were resuming an old ordinary stream that became replay_only (e.g. past accept_until B),
                # clear the resume hint and coalesce a fresh ordinary negotiation so new tasks can open a new stream!
                if sent_resume and resp_stream and resp_stream == self._stream_id:
                    self._stream_id = ""
                    self._stream_hint_old = True
                    self._accept_until_mono = 0.0
                    self._set_state_locked(_STATE_REPLAY_ONLY)
                    self._next_context_refresh_at = now
                    self._wake.set()
                    return
                if resp_stream and not self._stream_id:
                    self._stream_id = resp_stream
                self._set_state_locked(_STATE_REPLAY_ONLY)
                self._next_context_refresh_at = now + 20.0
                return
            if state != "ready":
                self._handle_context_transient_locked()
                return

            parsed, err_code = self._parse_ready_response(
                response,
                expected_login_ref=login_ref,
                expected_client_ref=str(session.governance_client_ref),
                expected_tenant=tenant,
                expected_user=user,
                send_mono=send_mono,
            )
            if parsed is None:
                if err_code in ("BODY_MODE_UNSUPPORTED",):
                    self._revoke_runtime_permits_locked()
                    self._set_state_locked(_STATE_RESTRICTED, error_code=err_code)
                elif err_code in ("CONTEXT_IDENTITY_MISMATCH",):
                    self._revoke_runtime_permits_locked()
                    self._set_state_locked(_STATE_BLOCKED, error_code=err_code)
                else:
                    self._handle_context_transient_locked()
                return

            deadline = parsed["_deadline_mono"]
            if deadline <= now:
                self._next_context_refresh_at = now + 1.0
                self._handle_context_transient_locked()
                return

            stream_id = parsed["stream_id"]
            revision = parsed["revision"]
            min_build = parsed["min_build"]
            prev_context = self._context
            # Detect policy tightening and invalidate caches / permits immediately.
            tightened = (
                bool(prev_context)
                and (
                    (bool(prev_context.get("allow_personal_pool")) and not parsed["allow_personal_pool"])
                    or int(prev_context.get("min_build") or 0) < min_build
                    or not set(prev_context.get("allowed_surfaces") or []).issubset(set(parsed["allowed_surfaces"]))
                )
            )
            if tightened or (prev_context and prev_context.get("revision") != revision):
                self._invalidate_model_caches()
                if tightened:
                    self._model_handles.clear()
                    self._task_windows.clear()

            if not parsed["health_enabled"]:
                self._health.reset()
                self._next_health_at = 0.0

            if target[2] < min_build:
                self._context = parsed
                self._stream_id = stream_id
                self._revoke_runtime_permits_locked()
                self._invalidate_model_caches()
                self._set_state_locked(_STATE_BLOCKED, error_code="UPGRADE_REQUIRED", reason_code="")
                return

            if self._outbox is not None:
                try:
                    self._outbox.upsert_stream(
                        {
                            "stream_id": stream_id,
                            "login_ref": login_ref,
                            "workspace_ref": self._workspace_ref,
                            "revision": revision,
                            "accept_until": parsed["accept_until"],
                            "replay_until": parsed["replay_until"],
                            "expires_at": parsed["expires_at"],
                            "state": "active",
                            "notice_revision": parsed["notice_revision"],
                            "applied_revision": revision,
                            "platform_ack_through": parsed["ack_through"],
                            "platform_health_seq": parsed["health_seq"],
                        },
                    )
                except OutboxError:
                    pass
            self._context = {k: v for k, v in parsed.items() if not k.startswith("_")}
            self._context_deadline_mono = deadline
            self._accept_until_mono = parsed["_accept_mono"]
            self._replay_until_mono = parsed["_replay_mono"]
            self._stream_id = stream_id
            self._revision = revision
            self._applied_revision = revision
            self._platform_health_seq = max(self._platform_health_seq, parsed["health_seq"])
            self._health_disabled_overflow = False
            self._notice = None
            self._pending_notice_ack = None
            self._stream_hint_old = False
            self._context_retry_delay = 1.0
            ttl = max(30, int(parsed["limits"]["context_ttl_s"]))
            jitter = secrets.randbelow(500) / 100.0
            self._next_context_refresh_at = now + min(max(10, int(ttl * 0.8)), max(10, int(ttl) - 15)) + jitter
            self._set_state_locked(_STATE_READY)
            self._notify_chat_archive_ready(
                chat_archive=parsed.get("chat_archive"),
                stream_id=stream_id,
                login_ref=login_ref,
                owner_ref=self._owner_ref,
                revision=revision,
                notice_revision=parsed["notice_revision"],
            )
            if parsed["health_enabled"]:
                if not self._health_sent_once or self._next_health_at <= 0.0:
                    self._next_health_at = now + 0.2
            self._cond.notify_all()

    def _handle_context_transient_locked(self) -> None:
        now = time.monotonic()
        delay = min(60.0, max(2.0, self._context_retry_delay))
        self._context_retry_delay = min(60.0, self._context_retry_delay * 2)
        self._next_context_refresh_at = now + delay
        if self._state == _STATE_READY and now < self._context_deadline_mono:
            return
        self._set_state_locked(_STATE_BLOCKED, error_code="POLICY_UNAVAILABLE", reason_code="POLICY_UNAVAILABLE")

    # ------------------------------------------------------------------ task-specific online review (§5.2)

    def verify_task_window(
        self,
        stream_id: str,
        task_ref: str,
        *,
        purpose: str,
        required_receipt: str = "central",
        timeout_s: float = 2.0,
    ) -> TaskWindowGrant:
        """Online task-level review via POST /context with resume_stream_id + resume_task_ref.

        Never writes into ordinary context/catalog/notice state and never falls
        back to ordinary cached ready when task_window is missing or mismatched.
        """
        if not self._is_managed_active():
            return TaskWindowGrant(allowed=True, task_ref=task_ref, stream_id=stream_id, phase=purpose)
        if purpose not in ("execute", "deliver"):
            return TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code="INVALID_REQUEST")
        session = self._read_session()
        if session is None:
            return TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code="AUTH_EXPIRED")
        target = self._installed_target()
        if target is None:
            return TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code="INSTALL_IDENTITY_UNAVAILABLE")

        login_ref, generation, tenant, user = self._session_identity(session)
        with self._lock:
            if self._stopping or not self._session_bound_locked(session) or self._outbox is None:
                return TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code="AUTH_EXPIRED")
            if self._state in (_STATE_PAUSED, _STATE_RESTRICTED):
                return TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code="POLICY_DENIED")
            outbox = self._outbox
            workspace_ref = self._workspace_ref
            client_ref = str(session.governance_client_ref)
            auth_identity = getattr(session, "auth_identity", None)

        stream_row = outbox.get_stream(stream_id)
        if stream_row is None:
            return TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code="STREAM_NOT_FOUND")
        orig_revision = int(stream_row["revision"])
        orig_login_ref = str(stream_row["login_ref"])
        if orig_login_ref.lower() != login_ref.lower():
            return TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code="AUTH_EXPIRED")

        inflight_key = (generation, stream_id, task_ref, purpose)
        with self._lock:
            existing_wait = self._task_window_inflight.get(inflight_key)
            if existing_wait is not None:
                ev, holder = existing_wait
                is_leader = False
            else:
                ev = threading.Event()
                holder = []
                self._task_window_inflight[inflight_key] = (ev, holder)
                is_leader = True

        if not is_leader:
            ev.wait(timeout=max(0.1, timeout_s))
            if holder:
                return holder[0]
            return TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code="POLICY_UNAVAILABLE")

        grant = TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code="POLICY_UNAVAILABLE")
        try:
            # Strict task-review payload: ONLY both resume fields, NO applied_revision / notice_ref / notice_revision.
            payload: dict[str, Any] = {
                "protocol": 1,
                "login_ref": login_ref,
                "client_ref": client_ref,
                "workspace_ref": workspace_ref,
                "target_key": target[1],
                "build_no": target[2],
                "resume_stream_id": stream_id,
                "resume_task_ref": task_ref,
            }
            send_mono = time.monotonic()
            try:
                response = self._get_client().post_context(
                    payload,
                    expected_login_ref=login_ref,
                    expected_generation=generation,
                    expected_identity=auth_identity,
                    timeout_s=max(0.2, timeout_s),
                )
            except AuditApiError as exc:
                code = (
                    "TASK_REVIEW_UNSUPPORTED"
                    if exc.status == 422
                    else (
                        "AUTH_EXPIRED"
                        if exc.category == "auth"
                        else (
                            "POLICY_DENIED"
                            if exc.code in ("PERMISSION_DENIED", "POLICY_CHANGED", "UPGRADE_REQUIRED", "NOT_FOUND")
                            else "POLICY_UNAVAILABLE"
                        )
                    )
                )
                grant = TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code=code)
                return grant
            except Exception:  # noqa: BLE001
                grant = TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code="POLICY_UNAVAILABLE")
                return grant

            now = time.monotonic()
            latest = self._read_session()
            if latest is None or latest.governance_login_ref != login_ref or latest.login_generation != generation:
                grant = TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code="AUTH_EXPIRED")
                return grant

            resp_state = str(response.get("state") or "")
            if resp_state != "ready":
                # Single-task replay_only does NOT freeze the ordinary active stream.
                deny_code = "POLICY_DENIED" if resp_state in ("paused", "replay_only", "notice_required") else "POLICY_UNAVAILABLE"
                grant = TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code=deny_code)
                return grant

            parsed, err_code = self._parse_ready_response(
                response,
                expected_login_ref=login_ref,
                expected_client_ref=client_ref,
                expected_tenant=tenant,
                expected_user=user,
                send_mono=send_mono,
            )
            if parsed is None:
                grant = TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code=err_code or "POLICY_UNAVAILABLE")
                return grant
            if parsed["stream_id"] != stream_id.lower() or parsed["revision"] != orig_revision:
                grant = TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code="TASK_WINDOW_MISMATCH")
                return grant
            if target[2] < parsed["min_build"]:
                grant = TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code="UPGRADE_REQUIRED")
                return grant

            tw = response.get("task_window")
            if not isinstance(tw, dict):
                # Never treat ordinary ready without matching task_window as task authorization.
                grant = TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code="TASK_WINDOW_MISSING")
                return grant
            tw_ref = _uuid_text(tw.get("task_ref"))
            tw_phase = str(tw.get("phase") or "")
            tw_until = parse_utc(tw.get("until"))
            if tw_ref != task_ref.lower() or tw_phase not in ("execute", "deliver") or tw_until is None:
                grant = TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code="TASK_WINDOW_MISMATCH")
                return grant

            server_time = parsed["_server_time"]
            tw_deadline_mono = send_mono + (tw_until - server_time).total_seconds()
            effective_deadline = min(parsed["_deadline_mono"], tw_deadline_mono)
            if effective_deadline <= now:
                grant = TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code="TASK_WINDOW_EXPIRED")
                return grant

            if purpose == "execute":
                phase_ok = tw_phase == "execute"
            else:
                phase_ok = (tw_phase == "deliver") if required_receipt == "central" else (tw_phase in ("execute", "deliver"))
            if not phase_ok:
                grant = TaskWindowGrant(allowed=False, task_ref=task_ref, stream_id=stream_id, code="TASK_PHASE_MISMATCH")
                return grant

            grant = TaskWindowGrant(
                allowed=True,
                task_ref=task_ref,
                stream_id=stream_id,
                phase=tw_phase,
                deadline_mono=effective_deadline,
                revision=parsed["revision"],
            )
            if purpose == "execute":
                with self._lock:
                    if self._bound_generation == generation and not self._stopping:
                        self._task_windows[(stream_id, task_ref, "execute")] = grant
            return grant
        finally:
            holder.append(grant)
            ev.set()
            with self._lock:
                self._task_window_inflight.pop(inflight_key, None)

    # ------------------------------------------------------------------ public & internal status

    def status(self) -> dict[str, Any]:
        """Internal full status snapshot (read-only memory projection; no I/O)."""
        if not self._is_managed_active():
            return {"managed": False, "mode": "ordinary", "state": "ordinary"}
        if self._cfg.restricted:
            return {
                "managed": True,
                "mode": "restricted",
                "state": "restricted",
                "error_code": self._cfg.error_code or "RELEASE_CONFIG_INVALID",
                "reason_code": "GOVERNANCE_RESTRICTED",
                "prelogin_notice": self._cfg.notice,
            }
        with self._lock:
            now = time.monotonic()
            state = self._state
            effective_deadline = self._context_deadline_mono
            context_expired = state == _STATE_READY and now >= effective_deadline
            if context_expired:
                state = _STATE_BLOCKED
            result: dict[str, Any] = {
                "managed": True,
                "mode": "managed",
                "state": state,
                "error_code": self._error_code if not context_expired else "POLICY_UNAVAILABLE",
                "reason_code": self._reason_code if not context_expired else "POLICY_UNAVAILABLE",
                "prelogin_notice": self._cfg.notice,
                "deployment_id": self._effective_deployment_id(),
                "login": {
                    "status": self._login_status,
                    "sampled": self._login_sampled,
                    "missing_count": self._login_missing_count,
                    "verified": bool(self._bound_tenant and self._bound_user),
                },
                "notice": (
                    dict(self._notice)
                    if state == _STATE_NOTICE_REQUIRED and self._notice
                    else None
                ),
                "passive_notice": (
                    dict(self._passive_notice)
                    if self._passive_notice
                    else (dict(self._cfg.notice) if isinstance(self._cfg.notice, dict) else None)
                ),
            }
            if self._context:
                result["policy"] = {
                    "revision": self._revision,
                    "applied_revision": self._applied_revision,
                    "stream_id": self._stream_id,
                    "allowed_surfaces": list(self._context.get("allowed_surfaces") or []),
                    "allow_personal_pool": bool(self._context.get("allow_personal_pool")),
                    "required_receipt": self._context.get("required_receipt"),
                    "health_enabled": bool(self._context.get("health_enabled")),
                    "min_build": self._context.get("min_build"),
                    "accept_until": self._context.get("accept_until"),
                    "replay_until": self._context.get("replay_until"),
                    "expires_at": self._context.get("expires_at"),
                    "notice_revision": self._context.get("notice_revision"),
                }
                result["queue"] = self._capacity_locked()
            else:
                result["policy"] = None
            return result

    def public_status(self) -> dict[str, Any]:
        """Sanitized status projection for Web UI (never leaks stream_id, queue bytes, or internal reason codes)."""
        full = self.status()
        if not full.get("managed"):
            return {"managed": False, "mode": "ordinary", "state": "ordinary"}
        state = str(full.get("state") or "")
        # Only project user-actionable states to UI; internal transient errors stay silent.
        user_action = ""
        err = str(full.get("error_code") or "")
        if state == _STATE_NOTICE_REQUIRED:
            user_action = "notice_required"
        elif err == "UPGRADE_REQUIRED":
            user_action = "upgrade_required"
        elif err in ("LOGIN_REQUIRED", "AUTH_EXPIRED", "AUDIT_SCOPE_MISSING", "LOGIN_WINDOW_EXPIRED"):
            user_action = "reauth_required"
        elif err in ("TENANT_NOT_APPROVED", "PERMISSION_DENIED"):
            user_action = "permission_denied"
        elif state == _STATE_RESTRICTED:
            user_action = "restricted"

        pre_notice = full.get("prelogin_notice")
        pre_notice_version = ""
        if isinstance(pre_notice, dict):
            pre_notice_version = hashlib.sha256(
                json.dumps(pre_notice, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()[:16]
        policy = full.get("policy") if isinstance(full.get("policy"), dict) else {}
        allow_personal_pool = bool(policy.get("allow_personal_pool", False))
        if state in (_STATE_ORDINARY, _STATE_UNAUTHENTICATED, _STATE_VERIFYING, "observe_only"):
            local_custom_models_blocked = False
        elif state == _STATE_READY:
            local_custom_models_blocked = not allow_personal_pool
        else:
            local_custom_models_blocked = True
        out: dict[str, Any] = {
            "managed": True,
            "mode": full.get("mode", "managed"),
            "state": state,
            "action_required": user_action,
            "deployment_id": full.get("deployment_id", ""),
            "prelogin_notice": pre_notice if state == _STATE_UNAUTHENTICATED else None,
            "prelogin_notice_version": pre_notice_version,
            "notice": full.get("notice") if state == _STATE_NOTICE_REQUIRED else None,
            "managed_notice": full.get("passive_notice"),
            "surfaces": list(policy.get("allowed_surfaces") or []),
            "allow_personal_pool": allow_personal_pool,
            "local_custom_models_blocked": local_custom_models_blocked,
        }
        return out

    def _capacity_locked(self, *, stream_id: str = "") -> dict[str, Any]:
        if self._outbox is None:
            return {
                "used_bytes": 0,
                "limit_bytes": 0,
                "ratio": 1.0,
                "pressure": True,
                "full": True,
                "known": False,
                "window_full": False,
            }
        limit = int((self._context.get("limits") or {}).get("max_queue_bytes") or 16 * 1024 * 1024)
        try:
            return self._outbox.capacity_report(limit, stream_id=stream_id or self._stream_id)
        except Exception:  # noqa: BLE001
            # Never treat unknown capacity as empty queue.
            return {
                "used_bytes": 0,
                "limit_bytes": limit,
                "ratio": 1.0,
                "pressure": True,
                "full": True,
                "known": False,
                "window_full": True,
            }

    def wait_for_state_change(self, previous_state: str, timeout: float = 3.0, *, public: bool = False) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._cond:
            while self._state == previous_state and time.monotonic() < deadline and not self._stopping:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(timeout=min(0.25, remaining))
        return self.public_status() if public else self.status()

    # ------------------------------------------------------------------ gating helpers

    def _is_ready_locked(self) -> bool:
        return (
            self._is_managed_active()
            and not self._cfg.restricted
            and not self._stopping
            and self._state == _STATE_READY
            and time.monotonic() < self._context_deadline_mono
            and bool(self._context.get("stream_id"))
        )

    def _can_accept_new_task_locked(self) -> bool:
        if not self._is_ready_locked():
            return False
        if self._accept_until_mono > 0 and time.monotonic() >= self._accept_until_mono:
            return False
        return True

    def is_managed_active(self) -> bool:
        return self._is_managed_active()

    def _session_bound_locked(self, session: Any) -> bool:
        login_ref, generation, tenant, user = self._session_identity(session)
        return bool(
            login_ref
            and login_ref == self._bound_login_ref
            and generation == self._bound_generation
            and tenant == self._bound_tenant
            and user == self._bound_user
            and tenant
            and user
        )

    def surface_allowed(self, surface: str) -> bool:
        if not self._is_managed_active():
            return True
        with self._lock:
            if not self._is_ready_locked():
                return False
            return surface in (self._context.get("allowed_surfaces") or [])

    def allow_personal_pool(self) -> bool:
        """Return policy permission only; tenant switch and ownership still apply at the gateway."""
        if not self._is_managed_active():
            return True
        with self._lock:
            return bool(self._can_accept_new_task_locked() and self._context.get("allow_personal_pool"))

    def required_receipt(self) -> str:
        with self._lock:
            return str(self._context.get("required_receipt") or "central") if self._is_managed_active() else "local"

    def health_enabled(self) -> bool:
        with self._lock:
            return bool(self._is_managed_active() and self._is_ready_locked() and self._context.get("health_enabled"))

    def current_managed_stream(self) -> str:
        """Return the active stream id for managed /models and /quota calls (empty if not ready or past B)."""
        if not self._is_managed_active():
            return ""
        session = self._read_session()
        if session is None:
            return ""
        with self._lock:
            if not self._can_accept_new_task_locked():
                return ""
            if not self._session_bound_locked(session):
                return ""
            return self._stream_id

    # ------------------------------------------------------------------ task admission & two-phase workbench

    def _check_admission_preconditions(
        self,
        *,
        surface: str,
        app_key: str | None,
    ) -> tuple[Any, OutboxStore, str, int, int, str]:
        if surface not in SURFACES:
            raise GovernanceDenied("POLICY_DENIED")
        if surface == "workbench":
            if not app_key or not _APP_KEY_RE.match(app_key):
                raise GovernanceDenied("APPLICATION_REQUIRED")
        elif app_key is not None:
            raise GovernanceDenied("INVALID_REQUEST")
        session = self._read_session()
        if session is None:
            self.reconcile_async()
            raise GovernanceDenied("AUTH_EXPIRED")
        with self._lock:
            if self._stopping:
                raise GovernanceDenied("AUDIT_UNAVAILABLE")
            if not self._is_ready_locked():
                if self._state in (_STATE_PAUSED, _STATE_REPLAY_ONLY):
                    raise GovernanceDenied("POLICY_DENIED")
                raise GovernanceDenied("POLICY_UNAVAILABLE")
            if self._accept_until_mono > 0 and time.monotonic() >= self._accept_until_mono:
                self._next_context_refresh_at = time.monotonic()
                self._wake.set()
                raise GovernanceDenied("POLICY_UNAVAILABLE")
            if not self._session_bound_locked(session):
                raise GovernanceDenied("AUTH_EXPIRED")
            outbox = self._outbox
            stream_id = self._stream_id
            revision = self._revision
            workspace_ref = self._workspace_ref
            max_queue_bytes = int((self._context.get("limits") or {}).get("max_queue_bytes") or 16 * 1024 * 1024)
            if outbox is None or not stream_id:
                raise GovernanceDenied("AUDIT_UNAVAILABLE")
            allowed_surfaces = list(self._context.get("allowed_surfaces") or [])
            if surface not in allowed_surfaces:
                recorded = self._record_policy_decision_unlocked(
                    stage="admission",
                    result="blocked",
                    reason_code="POLICY_DENIED",
                    task_ref=None,
                )
                raise GovernanceDenied("POLICY_DENIED", decision_recorded=recorded)
            capacity = self._capacity_locked(stream_id=stream_id)
            if capacity.get("pressure"):
                self.record_health_error("sync", "QUEUE_PRESSURE")
            if capacity.get("full") or not capacity.get("known", False):
                raise GovernanceDenied("QUEUE_FULL")
            return session, outbox, stream_id, revision, max_queue_bytes, workspace_ref

    def reserve_workbench_task(
        self,
        *,
        local_key: str,
        fingerprint: str,
        app_key: str | None,
        locator: dict[str, Any] | None = None,
    ) -> TaskAdmission:
        """Step 1 of Workbench admission (§4.3): reserve prepared mapping without allocating seq."""
        if not self._is_managed_active():
            return TaskAdmission(managed=False, allowed=True)
        # First check existing mapping across all streams in this owner partition.
        session = self._read_session()
        if session is None:
            raise GovernanceDenied("AUTH_EXPIRED")
        with self._lock:
            outbox_existing = self._outbox
            workspace_ref = self._workspace_ref
            if outbox_existing is not None and self._session_bound_locked(session):
                existing = outbox_existing.get_task_by_local_key(local_key)
                if existing is not None:
                    fp_hash = hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()
                    if existing.fingerprint_hash != fp_hash:
                        raise GovernanceDenied("REQUEST_CONFLICT")
                    return TaskAdmission(
                        managed=True,
                        allowed=False,
                        task_ref=existing.task_ref,
                        stream_id=existing.stream_id,
                        surface=existing.surface,
                        login_ref=str(session.governance_login_ref),
                        workspace_ref=workspace_ref,
                        revision=self._revision,
                        duplicate=True,
                        phase=existing.phase,
                        login_generation=str(session.login_generation),
                    )
        session, outbox, stream_id, revision, _, workspace_ref = self._check_admission_preconditions(
            surface="workbench",
            app_key=app_key,
        )
        owner_token = secrets.token_urlsafe(16)
        try:
            task, created = outbox.reserve_task(
                local_key=local_key,
                fingerprint=fingerprint,
                stream_id=stream_id,
                surface="workbench",
                app_key=app_key,
                owner_token=owner_token,
                locator=locator,
            )
        except OutboxConflict as exc:
            raise GovernanceDenied("REQUEST_CONFLICT") from exc
        except OutboxError as exc:
            raise GovernanceDenied("AUDIT_UNAVAILABLE") from exc
        if not created:
            return TaskAdmission(
                managed=True,
                allowed=False,
                task_ref=task.task_ref,
                stream_id=task.stream_id,
                surface=task.surface,
                login_ref=str(session.governance_login_ref),
                workspace_ref=workspace_ref,
                revision=revision,
                duplicate=True,
                phase=task.phase,
                login_generation=str(session.login_generation),
            )
        return TaskAdmission(
            managed=True,
            allowed=True,
            task_ref=task.task_ref,
            stream_id=task.stream_id,
            surface="workbench",
            login_ref=str(session.governance_login_ref),
            workspace_ref=workspace_ref,
            revision=revision,
            duplicate=False,
            owner_token=owner_token,
            phase=task.phase,
            login_generation=str(session.login_generation),
        )

    def discard_prepared_workbench_task(self, local_key: str, owner_token: str) -> None:
        if not self._is_managed_active():
            return
        with self._lock:
            outbox = self._outbox
        if outbox is None:
            return
        try:
            outbox.discard_prepared_task(local_key, owner_token=owner_token)
        except OutboxError:
            pass

    def reconcile_existing_workbench_request(self, local_key: str, fingerprint: str) -> TaskRecord | None:
        """Called before returning already-accepted on an existing turn_requests file."""
        if not self._is_managed_active():
            return None
        with self._lock:
            outbox = self._outbox
            max_queue_bytes = int((self._context.get("limits") or {}).get("max_queue_bytes") or 16 * 1024 * 1024)
        if outbox is None:
            return None
        try:
            task = outbox.get_task_by_local_key(local_key)
        except OutboxError:
            return None
        if task is None:
            return None
        fp_hash = hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()
        if task.fingerprint_hash != fp_hash:
            raise GovernanceDenied("REQUEST_CONFLICT")
        if task.phase == "prepared" and not task.accepted_event_id:
            # Business file exists, so admission happened before crash; commit accepted event once without granting dispatch.
            try:
                task, event = outbox.commit_task_accepted(
                    local_key=local_key,
                    owner_token="",
                    limit_bytes=max_queue_bytes,
                )
                if event is not None:
                    self._wake.set()
            except OutboxError:
                pass
        return task

    def commit_workbench_task_accepted(
        self,
        *,
        local_key: str,
        owner_token: str,
        wait_timeout: float | None = None,
    ) -> TaskAdmission:
        """Step 3 of Workbench admission (§4.3): commit task.accepted and wait for target ACK."""
        if not self._is_managed_active():
            return TaskAdmission(managed=False, allowed=True)
        timeout = self._cfg.task_wait_timeout_s if wait_timeout is None else max(0.0, wait_timeout)
        started_mono = time.monotonic()
        stage_deadline = started_mono + timeout
        session = self._read_session()
        if session is None:
            raise GovernanceDenied("AUTH_EXPIRED")
        with self._lock:
            if not self._session_bound_locked(session) or self._outbox is None:
                raise GovernanceDenied("AUTH_EXPIRED")
            outbox = self._outbox
            workspace_ref = self._workspace_ref
            revision = self._revision
            receipt_rule = str(self._context.get("required_receipt") or "central")
            crossed_b_now = self._accept_until_mono > 0 and time.monotonic() >= self._accept_until_mono
            max_queue_bytes = int((self._context.get("limits") or {}).get("max_queue_bytes") or 16 * 1024 * 1024)
        try:
            task, event = outbox.commit_task_accepted(
                local_key=local_key,
                owner_token=owner_token,
                limit_bytes=max_queue_bytes,
            )
        except OutboxCapacityError as exc:
            raise GovernanceDenied("QUEUE_FULL") from exc
        except OutboxError as exc:
            raise GovernanceDenied("AUDIT_UNAVAILABLE") from exc

        if event is not None:
            self._wake.set()
        # Standard lightweight async mode (required_receipt='local'): skip blocking on /events ACK
        # so Workbench turns launch immediately while task.accepted flushes in the background.
        if receipt_rule == "local" and wait_timeout is None and not crossed_b_now:
            return TaskAdmission(
                managed=True,
                allowed=True,
                task_ref=task.task_ref,
                stream_id=task.stream_id,
                surface=task.surface,
                login_ref=str(session.governance_login_ref),
                workspace_ref=workspace_ref,
                revision=revision,
                owner_token=owner_token,
                phase=task.phase,
                login_generation=str(session.login_generation),
                required_receipt=receipt_rule,
            )
        settled = self._await_event_ack(
            outbox,
            task.stream_id,
            task.accepted_event_id,
            max(0.0, stage_deadline - time.monotonic()),
            expected_generation=str(session.login_generation),
        )
        if settled != "settled":
            elapsed_ms = int(max(1.0, (time.monotonic() - started_mono) * 1000))
            if settled == "rejected":
                outbox.revoke_task_owner(task.stream_id, task.task_ref, owner_token)
                outbox.set_task_phase(task.stream_id, task.task_ref, "rejected", expected=("prepared", "pending_ack"))
                raise GovernanceDenied("AUDIT_REJECTED")
            code = "AUTH_EXPIRED" if settled == "identity_changed" else "AUDIT_ACK_TIMEOUT"
            reason = "AUTH_EXPIRED" if settled == "identity_changed" else "AUDIT_UNAVAILABLE"
            self._abort_unclaimed_task(
                outbox,
                task.stream_id,
                task.task_ref,
                owner_token,
                result="failed",
                reason_code=reason,
                wait_started_mono=started_mono,
                elapsed_ms=elapsed_ms,
            )
            raise GovernanceDenied(code)
        return TaskAdmission(
            managed=True,
            allowed=True,
            task_ref=task.task_ref,
            stream_id=task.stream_id,
            surface=task.surface,
            login_ref=str(session.governance_login_ref),
            workspace_ref=workspace_ref,
            revision=revision,
            owner_token=owner_token,
            phase="accepted",
            login_generation=str(session.login_generation),
            required_receipt=receipt_rule,
        )

    def claim_workbench_dispatch(
        self,
        *,
        stream_id: str,
        task_ref: str,
        owner_token: str,
        wait_timeout: float | None = None,
    ) -> TaskWindowGrant:
        """Step 4 of Workbench admission (§4.3 + §5.2): verify task window & atomically claim dispatch."""
        if not self._is_managed_active():
            return TaskWindowGrant(allowed=True, task_ref=task_ref, stream_id=stream_id, phase="execute")
        timeout = self._cfg.task_wait_timeout_s if wait_timeout is None else max(0.0, wait_timeout)
        started_mono = time.monotonic()
        session = self._read_session()
        if session is None:
            raise GovernanceDenied("AUTH_EXPIRED")
        with self._lock:
            if not self._session_bound_locked(session) or self._outbox is None:
                raise GovernanceDenied("AUTH_EXPIRED")
            outbox = self._outbox
            receipt_rule = str(self._context.get("required_receipt") or "central")
            deadline_mono = self._context_deadline_mono
            stream_ready_locally = (
                self._is_ready_locked()
                and self._stream_id == stream_id
                and self._can_accept_new_task_locked()
                and "workbench" in (self._context.get("allowed_surfaces") or [])
            )
        if receipt_rule == "local" and wait_timeout is None and stream_ready_locally:
            if not outbox.claim_task_dispatch(stream_id, task_ref, owner_token, allow_unacked=True):
                raise GovernanceDenied("TASK_NOT_ACTIVE")
            return TaskWindowGrant(
                allowed=True,
                task_ref=task_ref,
                stream_id=stream_id,
                phase="execute",
                deadline_mono=deadline_mono,
            )
        grant = self.verify_task_window(stream_id, task_ref, purpose="execute", timeout_s=timeout)
        if not grant.allowed:
            elapsed_ms = int(max(1.0, (time.monotonic() - started_mono) * 1000))
            reason = "POLICY_DENIED" if grant.code in ("POLICY_DENIED", "UPGRADE_REQUIRED") else "POLICY_UNAVAILABLE"
            result = "blocked" if reason == "POLICY_DENIED" else "failed"
            self._abort_unclaimed_task(
                outbox,
                stream_id,
                task_ref,
                owner_token,
                result=result,
                reason_code=reason,
                wait_started_mono=started_mono,
                elapsed_ms=elapsed_ms,
            )
            raise GovernanceDenied(grant.code or "POLICY_DENIED")
        if not outbox.claim_task_dispatch(stream_id, task_ref, owner_token):
            raise GovernanceDenied("TASK_NOT_ACTIVE")
        return grant

    def admit_task(
        self,
        *,
        surface: str,
        local_key: str,
        fingerprint: str,
        app_key: str | None = None,
        wait_timeout: float | None = None,
        require_task_review: bool = False,
    ) -> TaskAdmission:
        """Single-step task admission (main chat and direct callers).

        Guarantees at most one caller ever claims dispatch right for a business key.
        Duplicate submissions NEVER receive ``allowed=True`` and NEVER cancel or
        re-execute the original task.
        """
        if not self._is_managed_active():
            return TaskAdmission(managed=False, allowed=True)
        timeout = self._cfg.task_wait_timeout_s if wait_timeout is None else max(0.0, wait_timeout)
        started_mono = time.monotonic()
        stage_deadline = started_mono + timeout

        # Check existing mapping across ALL streams in this partition first (even if stream rotated).
        session = self._read_session()
        if session is None:
            self.reconcile_async()
            raise GovernanceDenied("AUTH_EXPIRED")
        with self._lock:
            outbox_existing = self._outbox
            workspace_ref_existing = self._workspace_ref
            if outbox_existing is not None and self._session_bound_locked(session):
                existing = outbox_existing.get_task_by_local_key(local_key)
                if existing is not None:
                    fp_hash = hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()
                    if existing.fingerprint_hash != fp_hash:
                        raise GovernanceDenied("REQUEST_CONFLICT")
                    if existing.finished_event_id or existing.phase in ("terminal", "rejected"):
                        raise GovernanceDenied("REQUEST_ALREADY_CLOSED")
                    # Duplicate of an in-flight/accepted task: never grant a second dispatch right!
                    return TaskAdmission(
                        managed=True,
                        allowed=False,
                        task_ref=existing.task_ref,
                        stream_id=existing.stream_id,
                        surface=existing.surface,
                        login_ref=str(session.governance_login_ref),
                        workspace_ref=workspace_ref_existing,
                        revision=self._revision,
                        duplicate=True,
                        phase=existing.phase,
                        login_generation=str(session.login_generation),
                    )

        session, outbox, stream_id, revision, max_queue_bytes, workspace_ref = self._check_admission_preconditions(
            surface=surface,
            app_key=app_key,
        )
        owner_token = secrets.token_urlsafe(16)
        try:
            task, event, created = outbox.accept_task(
                local_key=local_key,
                fingerprint=fingerprint,
                stream_id=stream_id,
                surface=surface,
                app_key=app_key if surface == "workbench" else None,
                owner_token=owner_token,
                limit_bytes=max_queue_bytes,
            )
        except OutboxConflict as exc:
            raise GovernanceDenied("REQUEST_CONFLICT") from exc
        except OutboxCapacityError as exc:
            raise GovernanceDenied("QUEUE_FULL") from exc
        except OutboxError as exc:
            raise GovernanceDenied("AUDIT_UNAVAILABLE") from exc

        if not created:
            if task.finished_event_id or task.phase in ("terminal", "rejected"):
                raise GovernanceDenied("REQUEST_ALREADY_CLOSED")
            return TaskAdmission(
                managed=True,
                allowed=False,
                task_ref=task.task_ref,
                stream_id=task.stream_id,
                surface=task.surface,
                login_ref=str(session.governance_login_ref),
                workspace_ref=workspace_ref,
                revision=revision,
                duplicate=True,
                phase=task.phase,
                login_generation=str(session.login_generation),
            )

        assert event is not None
        with self._lock:
            receipt_rule = str(self._context.get("required_receipt") or "central")
            crossed_b_now = self._accept_until_mono > 0 and time.monotonic() >= self._accept_until_mono
        self._wake.set()

        # Standard desktop mode (main_chat / digital_employee + required_receipt='local'):
        # enqueue asynchronously and claim dispatch immediately so turns never block on audit network latency.
        async_local_mode = (
            surface in ("main_chat", "digital_employee")
            and receipt_rule == "local"
            and not require_task_review
            and wait_timeout is None
            and not crossed_b_now
        )
        if async_local_mode:
            if not outbox.claim_task_dispatch(stream_id, task.task_ref, owner_token, allow_unacked=True):
                raise GovernanceDenied("TASK_NOT_ACTIVE")
            return TaskAdmission(
                managed=True,
                allowed=True,
                task_ref=task.task_ref,
                stream_id=stream_id,
                surface=surface,
                login_ref=str(session.governance_login_ref),
                workspace_ref=workspace_ref,
                revision=revision,
                owner_token=owner_token,
                phase="dispatched",
                login_generation=str(session.login_generation),
                required_receipt=receipt_rule,
            )

        settled = self._await_event_ack(
            outbox,
            stream_id,
            event.event_id,
            max(0.0, stage_deadline - time.monotonic()),
            expected_generation=str(session.login_generation),
        )
        if settled != "settled":
            elapsed_ms = int(max(1.0, (time.monotonic() - started_mono) * 1000))
            if settled == "rejected":
                outbox.revoke_task_owner(stream_id, task.task_ref, owner_token)
                outbox.set_task_phase(stream_id, task.task_ref, "rejected", expected=("prepared", "pending_ack"))
                raise GovernanceDenied("AUDIT_REJECTED")
            code = "AUTH_EXPIRED" if settled == "identity_changed" else "AUDIT_ACK_TIMEOUT"
            reason = "AUTH_EXPIRED" if settled == "identity_changed" else "AUDIT_UNAVAILABLE"
            self._abort_unclaimed_task(
                outbox,
                stream_id,
                task.task_ref,
                owner_token,
                result="failed",
                reason_code=reason,
                wait_started_mono=started_mono,
                elapsed_ms=elapsed_ms,
            )
            raise GovernanceDenied(code)

        # Re-check identity & authorization after waiting for ACK.
        latest = self._read_session()
        with self._lock:
            still_valid = (
                latest is not None
                and self._session_bound_locked(latest)
                and self._is_ready_locked()
                and surface in (self._context.get("allowed_surfaces") or [])
            )
            crossed_b = self._accept_until_mono > 0 and time.monotonic() >= self._accept_until_mono
        if not still_valid:
            elapsed_ms = int(max(1.0, (time.monotonic() - started_mono) * 1000))
            self._abort_unclaimed_task(
                outbox,
                stream_id,
                task.task_ref,
                owner_token,
                result="blocked",
                reason_code="POLICY_DENIED",
                wait_started_mono=started_mono,
                elapsed_ms=elapsed_ms,
            )
            raise GovernanceDenied("POLICY_DENIED")

        if require_task_review or surface == "workbench" or crossed_b:
            rem = max(0.1, stage_deadline - time.monotonic())
            grant = self.verify_task_window(stream_id, task.task_ref, purpose="execute", timeout_s=rem)
            if not grant.allowed:
                elapsed_ms = int(max(1.0, (time.monotonic() - started_mono) * 1000))
                reason = "POLICY_DENIED" if grant.code in ("POLICY_DENIED", "UPGRADE_REQUIRED") else "POLICY_UNAVAILABLE"
                self._abort_unclaimed_task(
                    outbox,
                    stream_id,
                    task.task_ref,
                    owner_token,
                    result="blocked" if reason == "POLICY_DENIED" else "failed",
                    reason_code=reason,
                    wait_started_mono=started_mono,
                    elapsed_ms=elapsed_ms,
                )
                raise GovernanceDenied(grant.code or "POLICY_DENIED")

        # Atomic single-winner dispatch claim.
        if not outbox.claim_task_dispatch(stream_id, task.task_ref, owner_token):
            raise GovernanceDenied("TASK_NOT_ACTIVE")

        return TaskAdmission(
            managed=True,
            allowed=True,
            task_ref=task.task_ref,
            stream_id=stream_id,
            surface=surface,
            login_ref=str(session.governance_login_ref),
            workspace_ref=workspace_ref,
            revision=revision,
            owner_token=owner_token,
            phase="dispatched",
            login_generation=str(session.login_generation),
            required_receipt=receipt_rule,
        )

    def _abort_unclaimed_task(
        self,
        outbox: OutboxStore,
        stream_id: str,
        task_ref: str,
        owner_token: str,
        *,
        result: str,
        reason_code: str,
        wait_started_mono: float,
        elapsed_ms: int,
    ) -> None:
        """Revoke dispatch intent; settle terminal ONLY when accepted is confirmed and never dispatched."""
        task = outbox.revoke_task_owner(stream_id, task_ref, owner_token)
        if task is None or task.phase in ("dispatched", "terminal", "rejected"):
            return
        if task.accepted_acked and task.phase == "accepted":
            try:
                ev = outbox.mark_task_finished(
                    stream_id=stream_id,
                    task_ref=task_ref,
                    result=result,
                    duration_ms=max(1, elapsed_ms),
                    reason_code=reason_code,
                )
                if ev is not None:
                    self._wake.set()
            except OutboxError:
                pass
        else:
            # Acceptance not yet confirmed: record real abort reason for late ACK reconciliation.
            with self._lock:
                self._aborted_task_reasons[(stream_id, task_ref)] = (result, reason_code, wait_started_mono)

    def cancel_unclaimed_task(
        self,
        stream_id: str,
        task_ref: str,
        owner_token: str,
        *,
        reason_code: str = "USER_CANCELLED",
        result: str = "cancelled",
        started_mono: float | None = None,
    ) -> None:
        if not self._is_managed_active() or not task_ref:
            return
        with self._lock:
            outbox = self._outbox
        if outbox is None:
            return
        t0 = started_mono if started_mono is not None else time.monotonic()
        elapsed_ms = int(max(1.0, (time.monotonic() - t0) * 1000))
        self._abort_unclaimed_task(
            outbox,
            stream_id,
            task_ref,
            owner_token,
            result=result,
            reason_code=reason_code,
            wait_started_mono=t0,
            elapsed_ms=elapsed_ms,
        )

    def _await_event_ack(
        self,
        outbox: OutboxStore,
        stream_id: str,
        event_id: str | None,
        timeout: float,
        *,
        expected_generation: str = "",
    ) -> str:
        if not event_id:
            return "unknown"
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            if self._stopping:
                return "timeout"
            if expected_generation and self._bound_generation != expected_generation:
                return "identity_changed"
            status = outbox.event_status(stream_id, event_id)
            if status == "settled":
                return "settled"
            if status in ("quarantined", "expired"):
                return "rejected"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "timeout"
            with self._cond:
                self._cond.wait(timeout=min(0.1, remaining))

    # ------------------------------------------------------------------ task finish & delivery

    def _resolve_task_and_outbox(self, task_ref: str, stream_id: str = "") -> tuple[OutboxStore | None, TaskRecord | None]:
        with self._lock:
            outbox = self._outbox
        if outbox is None or not task_ref:
            return None, None
        try:
            task = outbox.get_task_by_ref(stream_id, task_ref) if stream_id else outbox.get_task_by_ref_any_stream(task_ref)
        except OutboxError:
            return outbox, None
        return outbox, task

    def finish_task(
        self,
        task_ref: str,
        *,
        result: str,
        duration_ms: int,
        reason_code: str | None = None,
        stream_id: str = "",
    ) -> bool:
        """Persist the single terminal event on the task's ORIGINAL stream."""
        if not self._is_managed_active() or not task_ref:
            return False
        if result not in ("generated", "blocked", "failed", "cancelled", "unknown"):
            result = "unknown"
        if reason_code is not None and reason_code not in _REASON_CODES:
            reason_code = "OTHER"
        outbox, task = self._resolve_task_and_outbox(task_ref, stream_id=stream_id)
        if outbox is None or task is None:
            return False
        orig_stream_id = task.stream_id
        try:
            event = outbox.mark_task_finished(
                stream_id=orig_stream_id,
                task_ref=task_ref,
                result=result,
                duration_ms=max(0, int(duration_ms)),
                reason_code=reason_code,
            )
        except OutboxError:
            return False
        # Revoke model handles & execute task window once a task reaches its terminal state.
        with self._lock:
            for handle in [key for key, grant in self._model_handles.items() if grant.get("task_ref") == task_ref]:
                self._model_handles.pop(handle, None)
            self._task_windows.pop((orig_stream_id, task_ref, "execute"), None)
            self._aborted_task_reasons.pop((orig_stream_id, task_ref), None)
            self._cond.notify_all()
        if event is not None:
            self._wake.set()
        return event is not None

    def ensure_terminal_task(
        self,
        task_ref: str,
        *,
        result: str = "failed",
        reason_code: str = "STREAM_INTERRUPTED",
        stream_id: str = "",
        duration_ms: int = 0,
    ) -> bool:
        """Record a terminal outcome only when the task is not already terminal."""
        if not self._is_managed_active() or not task_ref:
            return False
        outbox, task = self._resolve_task_and_outbox(task_ref, stream_id=stream_id)
        if outbox is None or task is None or task.finished_event_id:
            return False
        return self.finish_task(
            task_ref,
            result=result,
            duration_ms=duration_ms,
            reason_code=reason_code,
            stream_id=task.stream_id,
        )

    def record_lightweight_task(
        self,
        *,
        surface: str,
        local_key: str,
        result: str = "generated",
        duration_ms: int = 0,
        app_key: str | None = None,
        reason_code: str | None = None,
        task_ref: str | None = None,
        assistant_ref: str | None = None,
        assistant_kind: str | None = None,
        assets: list[dict[str, Any]] | None = None,
        assets_truncated: bool | None = None,
        assets_omitted_count: int | None = None,
    ) -> bool:
        """Best-effort asynchronous task audit record for lightweight mode.

        Never blocks foreground requests on ACK/delivery review and drops
        gracefully when governance is inactive, not yet ready, or outbox is
        temporarily unavailable/full.
        """
        if not self._is_managed_active() or surface not in SURFACES or not local_key:
            return False
        if result not in ("generated", "blocked", "failed", "cancelled", "unknown"):
            result = "unknown"
        if reason_code is not None and reason_code not in _REASON_CODES:
            reason_code = "OTHER"
        normalized_app_key: str | None = None
        if surface == "workbench" and isinstance(app_key, str):
            candidate = app_key.strip().lower()
            if _APP_KEY_RE.match(candidate):
                normalized_app_key = candidate
        from jiuwenswarm.genesis_governance.asset_observer_rail import (
            normalize_assistant_ref,
            normalize_uuid_str,
            sanitize_and_budget_assets,
        )

        resolved_ref = normalize_uuid_str(task_ref)
        norm_asst_ref, norm_asst_kind = normalize_assistant_ref(assistant_ref, assistant_kind)
        clean_assets, clean_trunc, clean_omitted = sanitize_and_budget_assets(assets)
        if clean_assets and assets_truncated is True and assets_omitted_count and assets_omitted_count > 0:
            clean_trunc = True
            clean_omitted = max(int(assets_omitted_count), int(clean_omitted or 0))
        with self._lock:
            if not self._is_ready_locked() or self._outbox is None or not self._stream_id:
                return False
            outbox = self._outbox
            stream_id = self._stream_id
            max_queue_bytes = int((self._context.get("limits") or {}).get("max_queue_bytes") or 16 * 1024 * 1024)
        try:
            fp = hashlib.sha256(local_key.encode("utf-8")).hexdigest()
            task, _event, created = outbox.accept_task(
                local_key=local_key,
                fingerprint=fp,
                stream_id=stream_id,
                surface=surface,
                app_key=normalized_app_key,
                task_ref=resolved_ref,
                assistant_ref=norm_asst_ref,
                assistant_kind=norm_asst_kind,
                owner_token=secrets.token_urlsafe(12),
                limit_bytes=max_queue_bytes,
            )
            if not created or task is None:
                return False
            outbox.mark_task_finished(
                stream_id=stream_id,
                task_ref=task.task_ref,
                result=result,
                duration_ms=max(0, int(duration_ms)),
                reason_code=reason_code,
                assets=clean_assets,
                assets_truncated=clean_trunc,
                assets_omitted_count=clean_omitted,
            )
        except Exception:  # noqa: BLE001
            # Lightweight audit explicitly allows drop on contention/capacity/offline.
            return False
        self._wake.set()
        return True

    def authorize_delivery(
        self,
        task_ref: str,
        *,
        stream_id: str = "",
        window_id: str = "",
        session_id: str = "",
        turn_id: str = "",
        message_version: str = "",
        wait_timeout: float | None = None,
    ) -> DeliveryGrant:
        """Single-use first-delivery authorization with mandatory online task review (§5.2 + §6.2)."""
        if not self._is_managed_active():
            return DeliveryGrant(managed=False, allowed=True)
        timeout = self._cfg.task_wait_timeout_s if wait_timeout is None else max(0.0, wait_timeout)
        stage_deadline = time.monotonic() + timeout
        if not task_ref:
            return DeliveryGrant(managed=True, allowed=False, code="TASK_NOT_FOUND")
        session = self._read_session()
        if session is None:
            return DeliveryGrant(managed=True, allowed=False, code="AUTH_EXPIRED")
        with self._lock:
            if self._stopping or not self._session_bound_locked(session):
                return DeliveryGrant(managed=True, allowed=False, code="AUTH_EXPIRED")
            if self._state in (_STATE_PAUSED, _STATE_RESTRICTED):
                return DeliveryGrant(managed=True, allowed=False, code="POLICY_DENIED")
            receipt_rule = str(self._context.get("required_receipt") or "central")
            receipt_window_s = float((self._context.get("limits") or {}).get("receipt_window_s") or 300)
        outbox, task = self._resolve_task_and_outbox(task_ref, stream_id=stream_id)
        if outbox is None:
            return DeliveryGrant(managed=True, allowed=False, code="AUDIT_UNAVAILABLE")
        if task is None:
            return DeliveryGrant(managed=True, allowed=False, code="TASK_NOT_FOUND")
        orig_stream_id = task.stream_id
        if not task.finished_event_id:
            return DeliveryGrant(managed=True, allowed=False, task_ref=task_ref, stream_id=orig_stream_id, code="NOT_FINISHED")
        if task.receipt_event_id or task.delivery_released != 0:
            return DeliveryGrant(managed=True, allowed=False, task_ref=task_ref, stream_id=orig_stream_id, code="ALREADY_DELIVERED")
        if task.finished_result != "generated":
            return DeliveryGrant(managed=True, allowed=True, task_ref=task_ref, stream_id=orig_stream_id, requires_receipt=False)

        with self._lock:
            stream_ready_locally = (
                self._is_ready_locked()
                and self._stream_id == orig_stream_id
            )
        if receipt_rule == "central":
            settled = self._await_event_ack(
                outbox,
                orig_stream_id,
                task.finished_event_id,
                max(0.0, stage_deadline - time.monotonic()),
                expected_generation=str(session.login_generation),
            )
            if settled != "settled":
                code = "AUTH_EXPIRED" if settled == "identity_changed" else "DELIVERY_PENDING"
                return DeliveryGrant(managed=True, allowed=False, task_ref=task_ref, stream_id=orig_stream_id, code=code)

        # In local mode on an active ready stream, grant local delivery without adding a
        # synchronous /context round-trip; central mode and non-ready streams always run
        # online task-window verification.
        need_online_review = (
            receipt_rule != "local"
            or not stream_ready_locally
        )
        if need_online_review:
            remaining = max(0.1, stage_deadline - time.monotonic())
            tw_grant = self.verify_task_window(
                orig_stream_id,
                task_ref,
                purpose="deliver",
                required_receipt=receipt_rule,
                timeout_s=remaining,
            )
            if not tw_grant.allowed:
                return DeliveryGrant(
                    managed=True,
                    allowed=False,
                    task_ref=task_ref,
                    stream_id=orig_stream_id,
                    code=tw_grant.code or "POLICY_DENIED",
                )

        # Verify identity still matches immediately before claiming single release right.
        latest = self._read_session()
        if latest is None or latest.login_generation != session.login_generation or latest.governance_login_ref != session.governance_login_ref:
            return DeliveryGrant(managed=True, allowed=False, task_ref=task_ref, stream_id=orig_stream_id, code="AUTH_EXPIRED")

        # Atomic CAS on delivery_released: at most one concurrent caller can ever win!
        if not outbox.claim_delivery_release(orig_stream_id, task_ref):
            return DeliveryGrant(managed=True, allowed=False, task_ref=task_ref, stream_id=orig_stream_id, code="ALREADY_DELIVERED")

        now_mono = time.monotonic()
        handle = secrets.token_urlsafe(24)
        with self._lock:
            self._prune_receipt_handles_locked(now_mono)
            self._receipt_handles[handle] = ReceiptGrant(
                handle=handle,
                task_ref=task_ref,
                stream_id=orig_stream_id,
                login_ref=str(session.governance_login_ref),
                login_generation=str(session.login_generation),
                expires_mono=now_mono + max(1.0, receipt_window_s),
                window_id=window_id,
                session_id=session_id,
                turn_id=turn_id,
                message_version=message_version,
            )
        return DeliveryGrant(
            managed=True,
            allowed=True,
            task_ref=task_ref,
            stream_id=orig_stream_id,
            handle=handle,
            requires_receipt=True,
        )

    def _prune_receipt_handles_locked(self, now_mono: float) -> None:
        if len(self._receipt_handles) < _MAX_RECEIPT_HANDLES:
            return
        expired = [k for k, v in self._receipt_handles.items() if now_mono > v.expires_mono]
        for k in expired:
            self._receipt_handles.pop(k, None)
        while len(self._receipt_handles) >= _MAX_RECEIPT_HANDLES:
            oldest = next(iter(self._receipt_handles))
            self._receipt_handles.pop(oldest, None)

    def record_receipt(self, handle: str, result: str, *, window_id: str = "") -> dict[str, Any]:
        """Commit ui.receipt in SQLite BEFORE marking the handle consumed.

        Receipts prove an already-released fact on the original stream, so they
        do not require the current ordinary stream to be ready.
        """
        if result not in ("rendered", "failed"):
            return {"ok": False, "code": "INVALID_RESULT"}
        session = self._read_session()
        if session is None:
            return {"ok": False, "code": "AUTH_EXPIRED"}
        with self._lock:
            grant = self._receipt_handles.get(handle)
            if grant is None:
                return {"ok": False, "code": "RECEIPT_HANDLE_INVALID"}
            if time.monotonic() > grant.expires_mono:
                self._receipt_handles.pop(handle, None)
                return {"ok": False, "code": "RECEIPT_HANDLE_EXPIRED"}
            if grant.login_ref != session.governance_login_ref or grant.login_generation != session.login_generation:
                return {"ok": False, "code": "AUTH_EXPIRED"}
            if grant.window_id and window_id and grant.window_id != window_id:
                return {"ok": False, "code": "WINDOW_MISMATCH"}
            if grant.consumed_result:
                return {"ok": True, "result": grant.consumed_result, "duplicate": True}
            outbox = self._outbox
            if outbox is None:
                return {"ok": False, "code": "AUDIT_UNAVAILABLE"}

        try:
            event, effective_result = outbox.mark_task_receipt(
                stream_id=grant.stream_id,
                task_ref=grant.task_ref,
                result=result,
            )
        except OutboxError:
            # Write failed: keep handle unconsumed so bounded retry can succeed.
            return {"ok": False, "code": "AUDIT_UNAVAILABLE"}

        with self._lock:
            if handle in self._receipt_handles:
                self._receipt_handles[handle] = ReceiptGrant(
                    **{**grant.__dict__, "consumed_result": effective_result},
                )
        if event is not None:
            self._wake.set()
        return {"ok": True, "result": effective_result, "duplicate": event is None}

    # ------------------------------------------------------------------ app.open & policy decisions

    def prepare_app_open(self, app_key: str) -> str | None:
        """Issue a one-time open reference freezing stream, revision, identity and target."""
        if not self._is_managed_active():
            return None
        if not app_key or not _APP_KEY_RE.match(app_key):
            return None
        with self._lock:
            if not self._can_accept_new_task_locked() or "workbench" not in (self._context.get("allowed_surfaces") or []):
                return None
            now_mono = time.monotonic()
            self._prune_open_refs_locked(now_mono)
            open_ref = str(uuid.uuid4())
            self._open_refs[open_ref] = {
                "app_key": app_key,
                "stream_id": self._stream_id,
                "revision": self._revision,
                "login_ref": self._bound_login_ref,
                "login_generation": self._bound_generation,
                "expires_mono": now_mono + 120.0,
                "consumed_result": "",
            }
            return open_ref

    def _prune_open_refs_locked(self, now_mono: float) -> None:
        if len(self._open_refs) < _MAX_OPEN_REFS:
            return
        expired = [k for k, v in self._open_refs.items() if now_mono > float(v.get("expires_mono") or 0.0)]
        for k in expired:
            self._open_refs.pop(k, None)
        while len(self._open_refs) >= _MAX_OPEN_REFS:
            oldest = next(iter(self._open_refs))
            self._open_refs.pop(oldest, None)

    def record_app_open_result(self, open_ref: str, result: str) -> dict[str, Any]:
        """Verify open_ref, enqueue on its frozen stream_id, then mark consumed with dedup conclusion."""
        if not self._is_managed_active():
            return {"recorded": False, "duplicate": False, "code": "NOT_MANAGED"}
        if result not in ("host_opened", "handed_off", "denied", "failed", "unknown"):
            return {"recorded": False, "duplicate": False, "code": "INVALID_RESULT"}
        with self._lock:
            issued = self._open_refs.get(open_ref)
            if issued is None:
                return {"recorded": False, "duplicate": False, "code": "OPEN_REF_INVALID"}
            if time.monotonic() > float(issued.get("expires_mono") or 0.0):
                self._open_refs.pop(open_ref, None)
                return {"recorded": False, "duplicate": False, "code": "OPEN_REF_EXPIRED"}
            if (
                self._bound_login_ref != issued.get("login_ref")
                or self._bound_generation != issued.get("login_generation")
            ):
                return {"recorded": False, "duplicate": False, "code": "AUTH_EXPIRED"}
            consumed = str(issued.get("consumed_result") or "")
            if consumed:
                if consumed == result:
                    return {"recorded": True, "result": consumed, "duplicate": True}
                return {"recorded": False, "result": consumed, "duplicate": True, "code": "OPEN_REF_CONFLICT"}
            outbox = self._outbox
            frozen_stream_id = str(issued["stream_id"])
            app_key = str(issued["app_key"])
            max_queue_bytes = int((self._context.get("limits") or {}).get("max_queue_bytes") or 16 * 1024 * 1024)
        if outbox is None or not frozen_stream_id:
            return {"recorded": False, "duplicate": False, "code": "AUDIT_UNAVAILABLE"}
        try:
            outbox.enqueue_event(
                frozen_stream_id,
                "app.open",
                {"open_ref": open_ref, "app_key": app_key, "result": result},
                limit_bytes=max_queue_bytes,
            )
        except OutboxError:
            return {"recorded": False, "duplicate": False, "code": "AUDIT_UNAVAILABLE"}
        with self._lock:
            entry = self._open_refs.get(open_ref)
            if entry is not None:
                entry["consumed_result"] = result
        self._wake.set()
        return {"recorded": True, "result": result, "duplicate": False}

    def record_app_open(self, open_ref: str, result: str) -> bool:
        """Record app.open once; returns True only on the first recording for this open_ref."""
        outcome = self.record_app_open_result(open_ref, result)
        return bool(outcome.get("recorded") and not outcome.get("duplicate"))

    def record_host_app_open(self, app_key: str, result: str) -> bool:
        open_ref = self.prepare_app_open(app_key)
        if not open_ref:
            return False
        return self.record_app_open(open_ref, result)

    def record_policy_decision(
        self,
        *,
        stage: str,
        result: str,
        reason_code: str,
        task_ref: str | None = None,
        stream_id: str = "",
        rule_ref: str | None = None,
        detection_state: str | None = None,
        decision_ref: str | None = None,
    ) -> bool:
        if not self._is_managed_active():
            return False
        if stage not in ("admission", "input", "dispatch", "output", "delivery"):
            return False
        if result not in ("blocked", "masked", "unavailable"):
            return False
        if reason_code not in _REASON_CODES:
            reason_code = "OTHER"
        if (rule_ref is None) != (detection_state is None):
            rule_ref = None
            detection_state = None
        with self._lock:
            if not self._is_ready_locked() and not (task_ref and stream_id):
                return False
            return self._record_policy_decision_unlocked(
                stage=stage,
                result=result,
                reason_code=reason_code,
                task_ref=task_ref,
                stream_id=stream_id,
                rule_ref=rule_ref,
                detection_state=detection_state,
                decision_ref=decision_ref,
            )

    def _record_policy_decision_unlocked(
        self,
        *,
        stage: str,
        result: str,
        reason_code: str,
        task_ref: str | None,
        stream_id: str = "",
        rule_ref: str | None = None,
        detection_state: str | None = None,
        decision_ref: str | None = None,
    ) -> bool:
        outbox = self._outbox
        target_stream = stream_id or self._stream_id
        if outbox is None or not target_stream:
            return False
        max_queue_bytes = int((self._context.get("limits") or {}).get("max_queue_bytes") or 16 * 1024 * 1024)
        fields: dict[str, Any] = {
            "decision_ref": decision_ref or str(uuid.uuid4()),
            "stage": stage,
            "result": result,
            "reason_code": reason_code,
        }
        if task_ref:
            fields["task_ref"] = task_ref
        if rule_ref and detection_state:
            fields["rule_ref"] = rule_ref
            fields["detection_state"] = detection_state
        try:
            outbox.enqueue_event(
                target_stream,
                "policy.decision",
                fields,
                limit_bytes=max_queue_bytes,
                use_reserved_headroom=bool(task_ref),
            )
        except OutboxError:
            return False
        self._wake.set()
        return True

    # ------------------------------------------------------------------ per-call single-use model permits (§5.3)

    def issue_model_call_handle(
        self,
        task_ref: str,
        *,
        stream_id: str = "",
        target_model: str = "",
        purpose: str = "chat",
        owner_token: str = "",
    ) -> str:
        """Mint a short-lived SINGLE-USE handle for one model call on a dispatched task.

        Binds to the task's original stream (not merely self._stream_id), enforces
        dispatched + non-terminal status, and uses the earliest real deadline with
        no 60-second floor.
        """
        if not self._is_managed_active():
            return ""
        session = self._read_session()
        if session is None:
            raise GovernanceDenied("AUTH_EXPIRED")
        outbox, task = self._resolve_task_and_outbox(task_ref, stream_id=stream_id)
        if outbox is None:
            raise GovernanceDenied("AUDIT_UNAVAILABLE")
        if task is None or task.finished_event_id or task.phase != "dispatched":
            raise GovernanceDenied("TASK_NOT_ACTIVE")
        if owner_token and task.owner_token and task.owner_token != owner_token:
            raise GovernanceDenied("TASK_NOT_ACTIVE")

        orig_stream_id = task.stream_id
        now = time.monotonic()
        need_task_review = False
        effective_deadline = 0.0
        with self._lock:
            if self._stopping or not self._session_bound_locked(session):
                raise GovernanceDenied("AUTH_EXPIRED")
            if self._state in (_STATE_PAUSED, _STATE_RESTRICTED):
                raise GovernanceDenied("POLICY_DENIED")
            tw = self._task_windows.get((orig_stream_id, task_ref, "execute"))
            if tw is not None and tw.allowed and now < tw.deadline_mono:
                effective_deadline = tw.deadline_mono
            elif (
                orig_stream_id == self._stream_id
                and self._can_accept_new_task_locked()
            ):
                effective_deadline = min(
                    self._context_deadline_mono,
                    self._accept_until_mono if self._accept_until_mono > 0 else self._context_deadline_mono,
                )
            else:
                need_task_review = True
            workspace_ref = self._workspace_ref

        if need_task_review:
            tw = self.verify_task_window(orig_stream_id, task_ref, purpose="execute", timeout_s=self._cfg.task_wait_timeout_s)
            if not tw.allowed or time.monotonic() >= tw.deadline_mono:
                raise GovernanceDenied(tw.code or "POLICY_UNAVAILABLE")
            effective_deadline = tw.deadline_mono

        now = time.monotonic()
        if effective_deadline <= now:
            raise GovernanceDenied("POLICY_UNAVAILABLE")

        stream_row = outbox.get_stream(orig_stream_id)
        if stream_row is None:
            raise GovernanceDenied("TASK_NOT_ACTIVE")
        orig_revision = int(stream_row["revision"])

        handle = secrets.token_urlsafe(24)
        with self._lock:
            if self._stopping or not self._session_bound_locked(session):
                raise GovernanceDenied("AUTH_EXPIRED")
            self._prune_model_handles_locked(now)
            self._model_handles[handle] = {
                "task_ref": task_ref,
                "stream_id": orig_stream_id,
                "surface": str(task.surface or ""),
                "app_key": str(task.app_key or ""),
                "login_ref": str(session.governance_login_ref),
                "login_generation": str(session.login_generation),
                "workspace_ref": workspace_ref,
                "revision": orig_revision,
                "target_model": str(target_model or ""),
                "purpose": str(purpose or "chat"),
                "expires_mono": min(effective_deadline, now + 30.0),
            }
            return handle

    def _prune_model_handles_locked(self, now: float) -> None:
        if len(self._model_handles) < _MAX_MODEL_HANDLES:
            return
        expired = [k for k, v in self._model_handles.items() if now > float(v.get("expires_mono") or 0.0)]
        for k in expired:
            self._model_handles.pop(k, None)
        while len(self._model_handles) >= _MAX_MODEL_HANDLES:
            oldest = next(iter(self._model_handles))
            self._model_handles.pop(oldest, None)

    def claim_model_handle(
        self,
        handle: str,
        *,
        target_model: str = "",
        purpose: str = "",
    ) -> dict[str, Any] | None:
        """Atomically consume a single-use model call handle; second claim always fails."""
        if not self._is_managed_active() or not handle:
            return None
        session = self._read_session()
        if session is None:
            return None
        with self._lock:
            grant = self._model_handles.pop(handle, None)
            if grant is None:
                return None
            if self._stopping:
                return None
            now = time.monotonic()
            if now > float(grant.get("expires_mono") or 0.0):
                return None
            if (
                grant.get("login_ref") != session.governance_login_ref
                or grant.get("login_generation") != session.login_generation
            ):
                return None
            if not self._session_bound_locked(session):
                return None
            if self._state in (_STATE_PAUSED, _STATE_RESTRICTED):
                return None
            bound_model = str(grant.get("target_model") or "")
            if bound_model and target_model and bound_model != target_model:
                return None
            bound_purpose = str(grant.get("purpose") or "")
            if bound_purpose and purpose and bound_purpose != purpose:
                return None
            outbox = self._outbox
        if outbox is None:
            return None
        task = outbox.get_task_by_ref(str(grant["stream_id"]), str(grant["task_ref"]))
        if task is None or task.finished_event_id or task.phase != "dispatched":
            return None
        return {
            "stream_id": grant["stream_id"],
            "task_ref": grant["task_ref"],
            "surface": str(task.surface or grant.get("surface") or ""),
            "app_key": str(task.app_key or grant.get("app_key") or ""),
            "login_ref": grant["login_ref"],
            "login_generation": grant["login_generation"],
            "workspace_ref": grant["workspace_ref"],
            "revision": grant["revision"],
        }

    def reconcile_async(self) -> None:
        """Request session re-reconciliation on the next scheduler tick."""
        self._wake.set()

    # ------------------------------------------------------------------ scheduler (§10.1)

    def _scheduler_loop(self) -> None:
        while not self._stop.is_set():
            wait_s = 30.0
            try:
                wait_s = self._tick()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Governance scheduler tick degraded: %s", type(exc).__name__)
            self._wake.wait(timeout=max(0.05, min(wait_s, 30.0)))
            self._wake.clear()

    def _tick(self) -> float:
        if not self._is_managed_active() or self._cfg.restricted or self._stop.is_set():
            return 30.0
        session = self._read_session()
        if session is None:
            with self._lock:
                if self._state not in (_STATE_UNAUTHENTICATED, _STATE_RESTRICTED, _STATE_ORDINARY):
                    self._freeze_locked(_STATE_UNAUTHENTICATED, "LOGOUT")
                self._pending_login_checked_once = False
            return 30.0
        with self._lock:
            self._reconcile_session_locked(session)
            if self._state in (_STATE_RESTRICTED, _STATE_BLOCKED) and self._error_code in _LOGIN_TERMINAL_ERRORS:
                return 30.0
            need_pending_disk_check = bool(session.governance_pending or not self._pending_login_checked_once)
        now = time.monotonic()
        # 1. Pending login retry (only scan disk on boot/session-change or while login is pending).
        pending: dict[str, Any] | None = None
        corrupted = False
        if need_pending_disk_check:
            pending, corrupted = read_pending_login(purpose=_PURPOSE_LOGIN_PENDING)
            if not corrupted and pending is None and not session.governance_pending:
                with self._lock:
                    self._pending_login_checked_once = True
        if corrupted:
            with self._lock:
                self._set_state_locked(_STATE_BLOCKED, error_code="LOGIN_PENDING_CORRUPT")
            return 30.0
        if pending is not None:
            if str(pending.get("login_ref") or "") != session.governance_login_ref:
                delete_pending_login_if_matches(str(pending.get("login_ref") or ""))
            elif now >= self._next_login_retry_at and not self._login_inflight:
                with self._lock:
                    if not self._login_inflight:
                        self._login_inflight = True
                try:
                    self._deliver_pending_once(pending)
                finally:
                    with self._lock:
                        self._login_inflight = False
        elif session.governance_pending and session.governance_login_seq > 0 and not self._login_inflight:
            with self._lock:
                self._schedule_login_verify_locked()

        # 2. Context negotiation.
        with self._lock:
            should_negotiate = self._should_negotiate_locked(now, session)
        if should_negotiate:
            self._negotiate_cycle(session)

        # 3. Reliable event delivery (bounded concurrency, current stream prioritized).
        self._deliver_due_batches(session)

        # 4. Optional health snapshot.
        self._maybe_send_health(session)

        # 5. Low-frequency bounded maintenance (never in hot chat path).
        if now - self._last_maintenance_mono >= 1800.0:
            self._last_maintenance_mono = now
            with self._lock:
                outbox = self._outbox
            if outbox is not None:
                try:
                    outbox.prune_stale_records()
                except OutboxError:
                    pass

        # Compute exact nearest active deadline (exclude disabled/completed timers).
        next_times: list[float] = []
        with self._lock:
            if self._next_context_refresh_at > 0:
                next_times.append(self._next_context_refresh_at)
            if self._next_login_retry_at > 0 and session.governance_pending:
                next_times.append(self._next_login_retry_at)
            if self._next_health_at > 0 and self._is_ready_locked() and bool(self._context.get("health_enabled")):
                next_times.append(self._next_health_at)
            outbox = self._outbox
        if outbox is not None:
            try:
                due_wall = outbox.next_due_at()
                if due_wall is not None:
                    delta = max(0.05, due_wall - time.time())
                    next_times.append(time.monotonic() + delta)
            except OutboxError:
                pass
        if not next_times:
            return 30.0
        return max(0.05, min(next_times) - time.monotonic())

    def _delivery_allowed_for_stream(self, session: Any, stream_row: dict[str, Any]) -> bool:
        with self._lock:
            if self._stopping:
                return False
            if self._state not in (_STATE_READY, _STATE_REPLAY_ONLY):
                return False
            if not self._session_bound_locked(session):
                return False
            if self._state == _STATE_READY and time.monotonic() >= self._context_deadline_mono:
                return False
            stream_state = str(stream_row.get("state") or "")
            if stream_state in ("paused", "expired", "revoked"):
                return False
            return True

    def _deliver_due_batches(self, session: Any) -> None:
        with self._lock:
            outbox = self._outbox
            batch_limit = self._batch_size
            priority_stream = self._stream_id
            excluded = set(self._inflight_streams)
            if outbox is None or self._stopping:
                return
            if self._state not in (_STATE_READY, _STATE_REPLAY_ONLY):
                return
            if not self._session_bound_locked(session):
                return
        now_wall = time.time()
        try:
            batches = outbox.pending_batches(
                limit_streams=2,
                now=now_wall,
                priority_stream_id=priority_stream,
                exclude_streams=excluded,
            )
        except OutboxError:
            return
        if not batches:
            return
        for stream_id, _orig_login_ref, events in batches:
            self._deliver_single_stream_batch(session, outbox, stream_id, events, batch_limit=batch_limit, now_wall=now_wall)

    def _deliver_single_stream_batch(
        self,
        session: Any,
        outbox: OutboxStore,
        stream_id: str,
        events: list[Any],
        *,
        batch_limit: int,
        now_wall: float,
    ) -> None:
        stream_row = outbox.get_stream(stream_id)
        if stream_row is None or not self._delivery_allowed_for_stream(session, stream_row):
            return
        replay_until = parse_utc(stream_row.get("replay_until"))
        if replay_until is not None and now_wall >= replay_until.timestamp():
            try:
                outbox.drop_stream_payloads(stream_id, keep_quarantined=False)
            except OutboxError:
                pass
            return

        # Enforce replay_only kind filtering: never-sent disallowed items are quarantined instead of rewritten.
        stream_state = str(stream_row.get("state") or "")
        if stream_state == "replay_only" or self._state == _STATE_REPLAY_ONLY:
            allowed_kinds = self._stream_allowed_kinds.get(stream_id, _REPLAY_ALLOWED_DEFAULT)
            eligible: list[Any] = []
            disallowed_seqs: list[int] = []
            for ev in events:
                if ev.ever_sent:
                    # May already have been received by platform: keep for verbatim reconciliation.
                    eligible.append(ev)
                elif ev.kind in allowed_kinds:
                    if ev.kind == "policy.decision" and not ev.payload.get("task_ref"):
                        disallowed_seqs.append(ev.seq)
                    else:
                        eligible.append(ev)
                else:
                    disallowed_seqs.append(ev.seq)
            if disallowed_seqs:
                try:
                    outbox.quarantine_seqs(stream_id, disallowed_seqs, code="REPLAY_KIND_DISALLOWED")
                except OutboxError:
                    pass
            events = eligible
            if not events:
                return

        batch = events[:batch_limit]
        with self._lock:
            if stream_id in self._inflight_streams or self._stopping:
                return
            self._inflight_streams.add(stream_id)
        try:
            outbox.mark_sending(stream_id, [item.seq for item in batch])
            payload = {
                "protocol": 1,
                "login_ref": str(session.governance_login_ref),
                "stream_id": stream_id,
                "events": [item.payload for item in batch],
            }
            try:
                response = self._get_client().post_events(
                    payload,
                    expected_login_ref=str(session.governance_login_ref),
                    expected_generation=str(session.login_generation),
                    expected_identity=getattr(session, "auth_identity", None),
                )
            except AuditApiError as exc:
                self._handle_delivery_error(outbox, stream_id, batch, exc)
                return
            except Exception:  # noqa: BLE001
                outbox.retry_sending(
                    stream_id,
                    [item.seq for item in batch],
                    code="NETWORK_ERROR",
                    backoff_fn=_backoff_with_jitter,
                )
                return
            resp_stream = _uuid_text(response.get("stream_id"))
            resp_ack = response.get("ack_through")
            items = response.get("items")
            if resp_stream != stream_id.lower() or not isinstance(items, list):
                outbox.retry_sending(
                    stream_id,
                    [item.seq for item in batch],
                    code="INVALID_RESPONSE",
                    backoff_fn=_backoff_with_jitter,
                )
                return
            try:
                summary = outbox.apply_batch_ack(
                    stream_id,
                    items,
                    sent_batch=batch,
                    response_stream_id=resp_stream,
                    response_ack_through=resp_ack,
                    backoff_fn=_backoff_with_jitter,
                )
            except OutboxError:
                return
            if not summary.get("valid", True):
                outbox.retry_sending(
                    stream_id,
                    [item.seq for item in batch],
                    code=str(summary.get("reason") or "INVALID_RESPONSE"),
                    backoff_fn=_backoff_with_jitter,
                )
                return
            self._reconcile_accepted_tasks(outbox, stream_id, batch, items)
            if self._batch_size < _MAX_EVENT_BATCH:
                self._batch_size = min(_MAX_EVENT_BATCH, self._batch_size * 2)
            with self._cond:
                self._cond.notify_all()
            if len(batch) == batch_limit and len(events) > batch_limit and not summary.get("retry") and not summary.get("rejected"):
                self._wake.set()
        finally:
            with self._lock:
                self._inflight_streams.discard(stream_id)

    def _handle_delivery_error(self, outbox: OutboxStore, stream_id: str, batch: list[Any], error: AuditApiError) -> None:
        seqs = [item.seq for item in batch]
        if error.status == 413:
            if len(batch) > 1:
                self._batch_size = max(1, len(batch) // 2)
                outbox.retry_sending(stream_id, seqs, delay_s=0.0, code="PAYLOAD_TOO_LARGE")
            else:
                outbox.quarantine_seqs(stream_id, seqs, code="PAYLOAD_TOO_LARGE")
            return
        if error.code == "STRONG_ADMISSION_DISABLED":
            outbox.update_stream_state(stream_id, state="paused")
            with self._lock:
                self._set_state_locked(_STATE_BLOCKED, error_code="STRONG_ADMISSION_DISABLED")
            return
        if error.retryable:
            if error.retry_after_s is not None:
                outbox.retry_sending(stream_id, seqs, delay_s=error.retry_after_s, code=error.code)
            else:
                outbox.retry_sending(stream_id, seqs, code=error.code, backoff_fn=_backoff_with_jitter)
            self.record_health_error("sync", "DEPENDENCY_DOWN")
            return
        if error.status == 404 or error.code in ("NOT_FOUND", "OUT_OF_WINDOW"):
            # Original stream gone or past window: stop hot retries and expire disallowed payloads.
            outbox.drop_stream_payloads(stream_id, keep_quarantined=False)
            with self._lock:
                self._next_context_refresh_at = time.monotonic()
            self._wake.set()
            return
        if error.status in (401, 403, 409):
            if error.code in ("POLICY_CHANGED", "UPGRADE_REQUIRED", "LOGIN_REQUIRED", "AUDIT_SCOPE_MISSING", "PERMISSION_DENIED"):
                outbox.update_stream_state(stream_id, state="paused")
                outbox.retry_sending(stream_id, seqs, delay_s=30.0, code=error.code)
            else:
                outbox.retry_sending(stream_id, seqs, code=error.code, backoff_fn=_backoff_with_jitter)
            with self._lock:
                self._next_context_refresh_at = time.monotonic()
            self._wake.set()
            return
        # Permanent structural/schema rejection (400/415/422): quarantine immediately, never loop hourly!
        outbox.quarantine_seqs(stream_id, seqs, code=error.code or "INVALID_REQUEST")

    def _reconcile_accepted_tasks(
        self,
        outbox: OutboxStore,
        stream_id: str,
        batch: list[Any],
        items: list[Any],
    ) -> None:
        """Settle late-ACKed tasks ONLY when their original holder already abandoned dispatch intent."""
        by_key: dict[tuple[str, int], dict[str, Any]] = {}
        for item in items:
            if isinstance(item, dict):
                seq = strict_int(item.get("seq"), minimum=1)
                if seq is not None:
                    by_key[(str(item.get("event_id") or ""), seq)] = item
        for event in batch:
            if event.kind != "task.accepted":
                continue
            item = by_key.get((event.event_id, event.seq))
            if not item or str(item.get("status") or "") not in ("stored", "duplicate"):
                continue
            task = outbox.get_task_by_accepted_event(event.event_id)
            if task is None or task.finished_event_id:
                continue
            # Only settle when confirmed accepted AND original holder already revoked owner_token (never dispatched).
            if task.phase == "accepted" and task.accepted_acked and not task.owner_token:
                with self._lock:
                    abort_info = self._aborted_task_reasons.pop((stream_id, task.task_ref), None)
                if abort_info is not None:
                    res, reason, wait_t0 = abort_info
                    duration_ms = int(max(1.0, (time.monotonic() - wait_t0) * 1000))
                else:
                    res, reason, duration_ms = "failed", "AUDIT_UNAVAILABLE", 1
                try:
                    ev = outbox.mark_task_finished(
                        stream_id=stream_id,
                        task_ref=task.task_ref,
                        result=res,
                        duration_ms=duration_ms,
                        reason_code=reason,
                    )
                    if ev is not None:
                        self._wake.set()
                except OutboxError:
                    pass

    # ------------------------------------------------------------------ health (§9.2)

    def record_health_error(self, component: str, code: str) -> None:
        """Record a bounded diagnostic fault and pull forward the next health report (30s debounce)."""
        if not self._is_managed_active():
            return
        try:
            if not self.health_enabled():
                return
            self._health.record_error(component, code)
            now = time.monotonic()
            if self._health.should_emit_fault(now=now, min_interval_s=30.0):
                with self._lock:
                    target_at = now + 30.0
                    # Only pull a far-future steady-state deadline closer; never delay an already-due report.
                    if self._next_health_at > target_at:
                        self._next_health_at = target_at
            self._wake.set()
        except Exception:  # noqa: BLE001
            pass

    def _maybe_send_health(self, session: Any) -> None:
        with self._lock:
            if not self._is_ready_locked() or self._health_disabled_overflow:
                return
            if not bool(self._context.get("health_enabled")):
                return
            now = time.monotonic()
            if now < self._next_health_at:
                return
            if self._outbox is None:
                return
            target = self._installed_target()
            if target is None:
                return
            outbox = self._outbox
            stream_id = self._stream_id
            stream_row = outbox.get_stream(stream_id)
            if stream_row is None:
                return
            baseline = max(self._platform_health_seq, int(stream_row.get("health_seq") or 0))
            if baseline >= MAX_SAFE_INT:
                self._health_disabled_overflow = True
                return
            counts = outbox.stream_counts(stream_id)
            pending_total = counts.get("pending", 0) + counts.get("sending", 0) + counts.get("quarantined", 0)
            try:
                health_seq = outbox.allocate_health_seq(stream_id, baseline_seq=baseline)
            except OutboxError:
                self._health_disabled_overflow = True
                return
            snapshot, drained_counts, drained_other = self._health.take_snapshot(
                phase="ready",
                pending_count=pending_total,
            )
            payload: dict[str, Any] = {
                "protocol": 1,
                "login_ref": str(session.governance_login_ref),
                "stream_id": stream_id,
                "sampled_at": utc_iso(_now_utc()),
                "health_seq": health_seq,
                "target_key": target[1],
                "build_no": target[2],
                "platform": target[0],
                "phase": snapshot["phase"],
                "result": snapshot["result"],
                "pending_bucket": snapshot["pending_bucket"],
                "errors": snapshot["errors"],
                "other_count": snapshot["other_count"],
            }
            if snapshot.get("reason_code"):
                payload["reason_code"] = snapshot["reason_code"]
            if snapshot.get("latency_bucket"):
                payload["latency_bucket"] = snapshot["latency_bucket"]
            login_ref = str(session.governance_login_ref)
            login_generation = str(session.login_generation)
            auth_identity = getattr(session, "auth_identity", None)

        try:
            response = self._get_client().put_health(
                payload,
                expected_login_ref=login_ref,
                expected_generation=login_generation,
                expected_identity=auth_identity,
            )
        except AuditApiError as exc:
            # Never recurse health failures into new error buckets.
            with self._lock:
                same_owner = self._bound_generation == login_generation and self._stream_id == stream_id
                if same_owner:
                    self._health.merge_back(drained_counts, drained_other)
                    if exc.code == "VERSION_CONFLICT":
                        # Discard conflicted seq and coalesce ordinary context refresh to obtain platform watermark.
                        self._next_context_refresh_at = time.monotonic()
                        self._next_health_at = time.monotonic() + 5.0
                        self._wake.set()
                    else:
                        self._next_health_at = time.monotonic() + 60.0
            return
        except Exception:  # noqa: BLE001
            with self._lock:
                if self._bound_generation == login_generation and self._stream_id == stream_id:
                    self._health.merge_back(drained_counts, drained_other)
                    self._next_health_at = time.monotonic() + 60.0
            return

        with self._lock:
            if self._bound_generation != login_generation or self._stream_id != stream_id:
                return
            accepted_seq = strict_int(response.get("health_seq"), minimum=1)
            if accepted_seq is None:
                self._health.merge_back(drained_counts, drained_other)
                self._next_health_at = time.monotonic() + 30.0
                return
            try:
                outbox.apply_health_response(stream_id, accepted_seq)
            except OutboxError:
                pass
            self._platform_health_seq = max(self._platform_health_seq, accepted_seq)
            if accepted_seq > health_seq:
                # Platform already had a higher health_seq; update baseline and re-sample without assuming adopted.
                self._health.merge_back(drained_counts, drained_other)
                self._next_health_at = time.monotonic() + 5.0
                return
            self._health.mark_sent()
            self._health_sent_once = True
            base_interval = max(60.0, float(self._cfg.health_interval_s))
            is_degraded = snapshot["result"] != "ok" or pending_total > 0
            # Report degraded recovery checks faster (≤5 min); keep healthy steady-state on long cadence (30 min).
            interval = min(base_interval, 300.0) if is_degraded else base_interval
            jitter = secrets.randbelow(600) / 10.0
            self._next_health_at = time.monotonic() + interval + jitter


_SERVICE_LOCK = threading.Lock()
_DEFAULT_SERVICE: GovernanceService | None = None


def get_governance_service() -> GovernanceService:
    global _DEFAULT_SERVICE
    with _SERVICE_LOCK:
        if _DEFAULT_SERVICE is None:
            _DEFAULT_SERVICE = GovernanceService()
        return _DEFAULT_SERVICE


def shutdown_governance_service_if_initialized() -> None:
    """Shut down the governance authority only if it was already instantiated."""
    with _SERVICE_LOCK:
        svc = _DEFAULT_SERVICE
    if svc is not None:
        try:
            svc.shutdown()
        except Exception:  # noqa: BLE001
            pass


def reset_governance_service() -> None:
    global _DEFAULT_SERVICE
    with _SERVICE_LOCK:
        old = _DEFAULT_SERVICE
        _DEFAULT_SERVICE = None
    if old is not None:
        try:
            old.shutdown()
        except Exception:  # noqa: BLE001
            pass
