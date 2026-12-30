"""Secure local persistence for Genesis AI OIDC session credentials."""

from __future__ import annotations

import json
import logging
import os
import stat
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from jiuwenswarm.genesis_auth.config import get_genesis_auth_dir
from jiuwenswarm.genesis_auth.protector import (
    CredentialProtector,
    get_default_credential_protector,
)

logger = logging.getLogger(__name__)

AuthSessionIdentity = tuple[str, str, str, str, str]


def _protection_error(message: str) -> Exception:
    from jiuwenswarm.genesis_auth.errors import GenesisAuthError

    return GenesisAuthError(
        code="AUTH_PROTECTION_UNAVAILABLE",
        message=message,
        hint="受管模式需要本机操作系统密钥保护，请检查凭据保护设施后重试。",
        http_status=503,
        recoverable=True,
    )


def _managed_release_active() -> bool:
    try:
        from jiuwenswarm.genesis_governance.config import is_managed_release

        return bool(is_managed_release())
    except Exception:  # noqa: BLE001
        return False


def get_genesis_session_path() -> Path:
    """Return path to machine-scoped Genesis AI session file (<root>/auth/genesis_session.json)."""
    return get_genesis_auth_dir() / "genesis_session.json"


@dataclass
class GenesisUserProfile:
    """Sanitized user identity safe to expose to the frontend UI."""

    sub: str
    display_name: str = ""
    username: str = ""
    email: str = ""
    avatar_url: str = ""
    tenant_id: str = ""
    tenant_name: str = ""
    roles: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GenesisUserProfile:
        roles_raw = data.get("roles")
        roles = [str(item) for item in roles_raw] if isinstance(roles_raw, list) else []
        return cls(
            sub=str(data.get("sub", "")),
            display_name=str(data.get("display_name", "")),
            username=str(data.get("username", "")),
            email=str(data.get("email", "")),
            avatar_url=str(data.get("avatar_url", "")),
            tenant_id=str(data.get("tenant_id", "")),
            tenant_name=str(data.get("tenant_name", "")),
            roles=roles,
        )


@dataclass
class GenesisSessionRecord:
    """Persisted OIDC session record.

    Tokens stay strictly on the backend and are never serialized into public responses.
    """

    issuer: str
    client_id: str
    access_token: str
    refresh_token: str = ""
    id_token: str = ""
    token_type: str = "Bearer"
    scope: str = ""
    expires_at: float = 0.0
    obtained_at: float = 0.0
    auth_time: float = 0.0
    auth_session_id: str = ""
    user: GenesisUserProfile = field(default_factory=lambda: GenesisUserProfile(sub=""))
    platform_connected: bool = False
    platform_status_message: str = ""
    platform_auth_degraded: bool = False
    platform_auth_message: str = ""
    model_gateway_ready: bool = False
    login_generation: str = ""
    credentials_protection: str = ""
    governance_login_ref: str = ""
    governance_login_seq: int = 0
    governance_login_at: float = 0.0
    governance_client_ref: str = ""
    governance_pending: bool = False
    governance_verified_tenant_id: str = ""
    governance_verified_user_id: str = ""
    governance_verified_at: float = 0.0
    governance_scope_authoritative: bool = False
    governance_session_mode: str = "none"
    governance_deployment_id: str = ""

    @property
    def auth_identity(self) -> AuthSessionIdentity:
        """Identify the local login across token rotations."""
        return self.issuer, self.client_id, self.user.sub, self.auth_session_id, self.login_generation

    def proactive_refresh_skew_seconds(self) -> float:
        """Compute proactive renewal lead time (up to 5 minutes for long-lived tokens)."""
        if self.expires_at > 0 and self.obtained_at > 0 and self.expires_at > self.obtained_at:
            lifetime = self.expires_at - self.obtained_at
            return min(300.0, max(30.0, lifetime * 0.2))
        return 45.0

    def is_access_token_valid(self, skew_seconds: float | None = None) -> bool:
        """Return True if access_token is present and outside the proactive refresh window."""
        if not self.access_token:
            return False
        if self.expires_at <= 0:
            return True
        effective_skew = self.proactive_refresh_skew_seconds() if skew_seconds is None else skew_seconds
        return time.time() < (self.expires_at - effective_skew)

    def is_access_token_unexpired(self, grace_seconds: float = 5.0) -> bool:
        """Return True if access_token has not actually expired yet (used for transient refresh fallback)."""
        if not self.access_token:
            return False
        if self.expires_at <= 0:
            return True
        return time.time() < (self.expires_at - grace_seconds)

    def to_public_summary(self) -> dict[str, Any]:
        """Build a frontend-safe summary without leaking raw tokens."""
        now = time.time()
        expires_in = max(0, int(self.expires_at - now)) if self.expires_at > 0 else None
        effective_auth_time = self.auth_time if self.auth_time > 0 else self.obtained_at
        return {
            "issuer": self.issuer,
            "client_id": self.client_id,
            "scope": self.scope,
            "expires_at": self.expires_at,
            "expires_in": expires_in,
            "obtained_at": self.obtained_at,
            "auth_time": effective_auth_time,
            "has_refresh_token": bool(self.refresh_token),
            "user": self.user.to_dict(),
            "platform_connected": self.platform_connected,
            "platform_status_message": self.platform_status_message,
            "platform_auth_degraded": self.platform_auth_degraded,
            "platform_auth_message": self.platform_auth_message,
            "model_gateway_ready": self.model_gateway_ready,
            "credentials_protection": self.credentials_protection,
        }

    def to_storage_dict(self, protector: CredentialProtector | None = None) -> dict[str, Any]:
        """Serialize full record for local disk storage.

        When a CredentialProtector is provided, sensitive tokens are encrypted into
        ``protected_credentials`` (version 2) and omitted from top-level JSON.
        """
        base: dict[str, Any] = {
            "issuer": self.issuer,
            "client_id": self.client_id,
            "token_type": self.token_type,
            "scope": self.scope,
            "expires_at": self.expires_at,
            "obtained_at": self.obtained_at,
            "auth_time": self.auth_time if self.auth_time > 0 else self.obtained_at,
            "auth_session_id": self.auth_session_id,
            "login_generation": self.login_generation,
            "user": self.user.to_dict(),
            "platform_connected": self.platform_connected,
            "platform_status_message": self.platform_status_message,
            "platform_auth_degraded": self.platform_auth_degraded,
            "platform_auth_message": self.platform_auth_message,
            "model_gateway_ready": self.model_gateway_ready,
            "governance_login_ref": self.governance_login_ref,
            "governance_login_seq": self.governance_login_seq,
            "governance_login_at": self.governance_login_at,
            "governance_client_ref": self.governance_client_ref,
            "governance_pending": self.governance_pending,
            "governance_verified_tenant_id": self.governance_verified_tenant_id,
            "governance_verified_user_id": self.governance_verified_user_id,
            "governance_verified_at": self.governance_verified_at,
            "governance_scope_authoritative": self.governance_scope_authoritative,
            "governance_session_mode": self.governance_session_mode,
            "governance_deployment_id": self.governance_deployment_id,
        }
        if protector is not None:
            envelope = protector.protect(
                {
                    "access_token": self.access_token,
                    "refresh_token": self.refresh_token,
                    "id_token": self.id_token,
                },
            )
            return {
                "version": 2,
                **base,
                "protected_credentials": envelope,
            }
        return {
            "version": 1,
            **base,
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "id_token": self.id_token,
        }

    @classmethod
    def from_storage_dict(
        cls,
        data: dict[str, Any],
        protector: CredentialProtector | None = None,
    ) -> GenesisSessionRecord | None:
        """Deserialize session record from disk (supports encrypted v2 and legacy plaintext v1)."""
        if not isinstance(data, dict):
            return None
        issuer = data.get("issuer")
        if not isinstance(issuer, str) or not issuer:
            return None

        credentials_protection = ""
        protected = data.get("protected_credentials")
        managed = _managed_release_active()
        if isinstance(protected, dict):
            effective_protector = protector if protector is not None else get_default_credential_protector()
            decrypted = effective_protector.unprotect(protected)
            if not isinstance(decrypted, dict):
                return None
            access_token = decrypted.get("access_token")
            refresh_token = str(decrypted.get("refresh_token") or "")
            id_token = str(decrypted.get("id_token") or "")
            credentials_protection = str(protected.get("scheme") or "")
            if managed and credentials_protection == "plaintext_fallback_v1":
                return None
        else:
            if managed:
                # Managed mode never adopts a legacy plaintext session.
                return None
            access_token = data.get("access_token")
            refresh_token = str(data.get("refresh_token", ""))
            id_token = str(data.get("id_token", ""))
            credentials_protection = "legacy_plaintext_v1"

        if not isinstance(access_token, str) or not access_token:
            return None
        user_raw = data.get("user")
        user = (
            GenesisUserProfile.from_dict(user_raw)
            if isinstance(user_raw, dict)
            else GenesisUserProfile(sub="")
        )
        obtained_at = float(data.get("obtained_at", 0.0) or 0.0)
        raw_auth_time = float(data.get("auth_time", 0.0) or 0.0)
        return cls(
            issuer=issuer,
            client_id=str(data.get("client_id", "")),
            access_token=access_token,
            refresh_token=refresh_token,
            id_token=id_token,
            token_type=str(data.get("token_type", "Bearer")),
            scope=str(data.get("scope", "")),
            expires_at=float(data.get("expires_at", 0.0) or 0.0),
            obtained_at=obtained_at,
            auth_time=raw_auth_time if raw_auth_time > 0 else obtained_at,
            auth_session_id=str(data.get("auth_session_id", "")),
            user=user,
            platform_connected=bool(data.get("platform_connected", False)),
            platform_status_message=str(data.get("platform_status_message", "")),
            platform_auth_degraded=bool(data.get("platform_auth_degraded", False)),
            platform_auth_message=str(data.get("platform_auth_message", "")),
            model_gateway_ready=bool(data.get("model_gateway_ready", False)),
            login_generation=str(data.get("login_generation") or ""),
            credentials_protection=credentials_protection,
            governance_login_ref=str(data.get("governance_login_ref") or ""),
            governance_login_seq=int(data.get("governance_login_seq", 0) or 0),
            governance_login_at=float(data.get("governance_login_at", 0.0) or 0.0),
            governance_client_ref=str(data.get("governance_client_ref") or ""),
            governance_pending=bool(data.get("governance_pending", False)),
            governance_verified_tenant_id=str(data.get("governance_verified_tenant_id") or ""),
            governance_verified_user_id=str(data.get("governance_verified_user_id") or ""),
            governance_verified_at=float(data.get("governance_verified_at", 0.0) or 0.0),
            governance_scope_authoritative=bool(data.get("governance_scope_authoritative", False)),
            governance_session_mode=str(data.get("governance_session_mode") or "none"),
            governance_deployment_id=str(data.get("governance_deployment_id") or ""),
        )


def _restrict_permissions(path: Path) -> None:
    """Apply owner-only file mode on POSIX systems."""
    if os.name == "nt":
        return
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


class GenesisSessionStore:
    """Thread-safe atomic storage for Genesis AI OIDC sessions."""

    def __init__(
        self,
        path: Path | None = None,
        protector: CredentialProtector | None = None,
    ) -> None:
        self._path_override = path
        self._protector = protector if protector is not None else get_default_credential_protector()
        self._lock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._path_override if self._path_override is not None else get_genesis_session_path()

    @property
    def protector(self) -> CredentialProtector:
        return self._protector

    def load(self) -> GenesisSessionRecord | None:
        """Load the persisted session if present and well-formed."""
        with self._lock:
            target = self.path
            if not target.exists():
                return None
            try:
                raw = json.loads(target.read_text(encoding="utf-8"))
            except Exception as exc:
                logger.warning("Failed to read genesis_session.json: %s", exc)
                return None
            return GenesisSessionRecord.from_storage_dict(raw, protector=self._protector)

    def save(self, record: GenesisSessionRecord) -> None:
        """Atomically persist an encrypted session record with restricted permissions."""
        with self._lock:
            target = self.path
            target.parent.mkdir(parents=True, exist_ok=True)
            storage_dict = record.to_storage_dict(protector=self._protector)
            protected_env = storage_dict.get("protected_credentials")
            if isinstance(protected_env, dict):
                record.credentials_protection = str(protected_env.get("scheme") or "")
            if _managed_release_active():
                if not isinstance(protected_env, dict):
                    raise _protection_error("受管模式无法保护本机登录凭据")
                scheme = str(protected_env.get("scheme") or "")
                if not scheme or scheme == "plaintext_fallback_v1":
                    raise _protection_error("受管模式禁止明文回退保护登录凭据")
                verified = self._protector.unprotect(protected_env)
                if not isinstance(verified, dict) or verified.get("access_token") != record.access_token:
                    raise _protection_error("受管模式登录凭据保护校验失败")
            payload = json.dumps(storage_dict, ensure_ascii=False, indent=2)
            fd, tmp_name = tempfile.mkstemp(
                prefix="genesis_session_",
                suffix=".tmp",
                dir=str(target.parent),
            )
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(payload)
                _restrict_permissions(tmp_path)
                os.replace(tmp_name, target)
                _restrict_permissions(target)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise

    def clear(self) -> None:
        """Remove any stored session record."""
        with self._lock:
            self.path.unlink(missing_ok=True)
