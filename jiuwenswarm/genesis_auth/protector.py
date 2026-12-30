"""OS-native local credential protection for Genesis AI OIDC tokens.

Protects sensitive tokens (access_token, refresh_token, id_token) stored inside
<root>/auth/genesis_session.json:
- Windows: native DPAPI (CryptProtectData / CryptUnprotectData) bound to the
  current Windows user account with application entropy.
- macOS: Keychain-stored 256-bit master key + AES-256-GCM authenticated encryption.
- Linux / headless fallback: base64 envelope protected by OS 0600 file permissions.
"""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import json
import logging
import os
import secrets
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Protocol

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

logger = logging.getLogger(__name__)

SCHEME_WIN_DPAPI = "win_dpapi_v1"
SCHEME_MACOS_KEYCHAIN_AESGCM = "macos_keychain_aesgcm_v1"
SCHEME_LINUX_FILE_KEY_AESGCM = "linux_file_key_aesgcm_v1"
SCHEME_PLAINTEXT_FALLBACK = "plaintext_fallback_v1"

_DPAPI_ENTROPY = b"genesis-workpal-auth-session-v1"
_LINUX_AUTH_AAD = b"genesis-workpal-auth-cred-v1"
_LINUX_CRED_KEY_FILE_ENV = "WORKPAL_AUTH_CREDENTIAL_KEY_FILE"
_LINUX_CRED_KEY_ENV = "WORKPAL_AUTH_CREDENTIAL_KEY"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01
_MACOS_KEYCHAIN_SERVICE = "ai.genesis.workpal.auth"
_MACOS_KEYCHAIN_ACCOUNT = "session-master-key-v1"
_AESGCM_NONCE_BYTES = 12


class CredentialProtector(Protocol):
    """Protocol for protecting and unprotecting serialized credential payloads."""

    @property
    def active_scheme(self) -> str: ...

    def protect(self, secrets_payload: dict[str, str]) -> dict[str, str]: ...

    def unprotect(self, envelope: dict[str, Any]) -> dict[str, str] | None: ...


def _serialize_secrets(payload: dict[str, str]) -> bytes:
    cleaned = {
        "access_token": str(payload.get("access_token") or ""),
        "refresh_token": str(payload.get("refresh_token") or ""),
        "id_token": str(payload.get("id_token") or ""),
    }
    return json.dumps(cleaned, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _deserialize_secrets(raw: bytes) -> dict[str, str] | None:
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    if not isinstance(parsed, dict):
        return None
    return {
        "access_token": str(parsed.get("access_token") or ""),
        "refresh_token": str(parsed.get("refresh_token") or ""),
        "id_token": str(parsed.get("id_token") or ""),
    }


if os.name == "nt":

    class _DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL

    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL

    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p


def _windows_dpapi_encrypt(plaintext: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("Windows DPAPI is only available on Windows")
    if not plaintext:
        raise ValueError("Cannot DPAPI-encrypt empty payload")
    in_buf = ctypes.create_string_buffer(plaintext, len(plaintext))
    entropy_buf = ctypes.create_string_buffer(_DPAPI_ENTROPY, len(_DPAPI_ENTROPY))
    in_blob = _DataBlob(len(plaintext), in_buf)
    entropy_blob = _DataBlob(len(_DPAPI_ENTROPY), entropy_buf)
    out_blob = _DataBlob()
    ok = _crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "Genesis WorkPal Auth Session",
        ctypes.byref(entropy_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(f"CryptProtectData failed with error {ctypes.get_last_error()}")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            _kernel32.LocalFree(out_blob.pbData)


def _windows_dpapi_decrypt(ciphertext: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("Windows DPAPI is only available on Windows")
    if not ciphertext:
        raise ValueError("Cannot DPAPI-decrypt empty payload")
    in_buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    entropy_buf = ctypes.create_string_buffer(_DPAPI_ENTROPY, len(_DPAPI_ENTROPY))
    in_blob = _DataBlob(len(ciphertext), in_buf)
    entropy_blob = _DataBlob(len(_DPAPI_ENTROPY), entropy_buf)
    out_blob = _DataBlob()
    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(entropy_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(f"CryptUnprotectData failed with error {ctypes.get_last_error()}")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            _kernel32.LocalFree(out_blob.pbData)


class _MacOsKeychainBackend:
    """Manage a 256-bit AES-GCM master key in macOS Keychain via /usr/bin/security."""

    def __init__(self) -> None:
        self._cached_key: bytes | None = None

    def get_or_create_key(self, *, create_if_missing: bool, bypass_cache: bool = False) -> bytes:
        if not bypass_cache and self._cached_key is not None:
            return self._cached_key
        if sys.platform != "darwin":
            raise RuntimeError("macOS Keychain is only available on Darwin")
        existing = self._read_key()
        if existing is not None:
            self._cached_key = existing
            return existing
        if not create_if_missing:
            raise KeyError("Master key not found in macOS Keychain")
        new_key = secrets.token_bytes(32)
        if self._try_create_key(new_key):
            self._cached_key = new_key
            return new_key
        # Another WorkPal process may have raced and created the Keychain item first; re-read it.
        raced = self._read_key()
        if raced is not None:
            self._cached_key = raced
            return raced
        raise OSError("macOS security add-generic-password failed")

    def invalidate_cache(self) -> None:
        self._cached_key = None

    @staticmethod
    def _read_key() -> bytes | None:
        proc = subprocess.run(
            [
                "/usr/bin/security",
                "find-generic-password",
                "-s",
                _MACOS_KEYCHAIN_SERVICE,
                "-a",
                _MACOS_KEYCHAIN_ACCOUNT,
                "-w",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode != 0:
            return None
        raw_b64 = (proc.stdout or "").strip()
        if not raw_b64:
            return None
        key = base64.b64decode(raw_b64.encode("ascii"))
        return key if len(key) == 32 else None

    @staticmethod
    def _try_create_key(key: bytes) -> bool:
        """Create Keychain item atomically without -U so concurrent processes never overwrite each other."""
        encoded = base64.b64encode(key).decode("ascii")
        proc = subprocess.run(
            [
                "/usr/bin/security",
                "add-generic-password",
                "-s",
                _MACOS_KEYCHAIN_SERVICE,
                "-a",
                _MACOS_KEYCHAIN_ACCOUNT,
                "-w",
                encoded,
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.returncode == 0


class _LinuxFileKeyBackend:
    """Deployment-approved Linux/Kylin 0600 key-file AES-256-GCM backend for auth credentials.

    Strictly isolated from governance audit seal keys: reads only
    ``WORKPAL_AUTH_CREDENTIAL_KEY_FILE`` or ``WORKPAL_AUTH_CREDENTIAL_KEY``.
    """

    def load_key(self) -> bytes | None:
        raw_b64 = os.environ.get(_LINUX_CRED_KEY_ENV, "").strip()
        if raw_b64:
            try:
                key = base64.urlsafe_b64decode(raw_b64.encode("ascii"))
            except Exception:
                return None
            return key if len(key) == 32 else None
        key_file = os.environ.get(_LINUX_CRED_KEY_FILE_ENV, "").strip()
        if not key_file:
            return None
        path = Path(key_file)
        if not path.is_file():
            return None
        try:
            if os.name != "nt":
                mode = path.stat().st_mode
                if mode & (stat.S_IRWXG | stat.S_IRWXO):
                    logger.warning("Linux auth credential key file permissions are too open")
                    return None
            raw = path.read_bytes()
        except OSError:
            return None
        if len(raw) != 32:
            try:
                raw = base64.urlsafe_b64decode(raw.strip())
            except Exception:
                return None
        return raw if len(raw) == 32 else None


class CompositeCredentialProtector:
    """Cross-platform credential protector with automatic OS selection and safe fallback."""

    def __init__(self, *, allow_os_crypto: bool = True) -> None:
        self._allow_os_crypto = allow_os_crypto
        self._macos_keychain = _MacOsKeychainBackend()
        self._linux_file_key = _LinuxFileKeyBackend()
        self._fallback_warned = False

    @property
    def active_scheme(self) -> str:
        if not self._allow_os_crypto:
            return SCHEME_PLAINTEXT_FALLBACK
        if os.name == "nt":
            return SCHEME_WIN_DPAPI
        if sys.platform == "darwin":
            return SCHEME_MACOS_KEYCHAIN_AESGCM
        if self._linux_file_key.load_key() is not None:
            return SCHEME_LINUX_FILE_KEY_AESGCM
        return SCHEME_PLAINTEXT_FALLBACK

    def protect(self, secrets_payload: dict[str, str]) -> dict[str, str]:
        raw = _serialize_secrets(secrets_payload)
        if self._allow_os_crypto and os.name == "nt":
            try:
                encrypted = _windows_dpapi_encrypt(raw)
                return {
                    "scheme": SCHEME_WIN_DPAPI,
                    "ciphertext": base64.b64encode(encrypted).decode("ascii"),
                }
            except Exception as exc:
                self._warn_fallback_once("Windows DPAPI", exc)

        if self._allow_os_crypto and sys.platform == "darwin":
            try:
                key = self._macos_keychain.get_or_create_key(create_if_missing=True)
                nonce = secrets.token_bytes(_AESGCM_NONCE_BYTES)
                ct = AESGCM(key).encrypt(nonce, raw, _DPAPI_ENTROPY)
                return {
                    "scheme": SCHEME_MACOS_KEYCHAIN_AESGCM,
                    "ciphertext": base64.b64encode(nonce + ct).decode("ascii"),
                }
            except Exception as exc:
                self._warn_fallback_once("macOS Keychain", exc)

        if self._allow_os_crypto and os.name != "nt" and sys.platform != "darwin":
            key = self._linux_file_key.load_key()
            if key is not None:
                try:
                    nonce = secrets.token_bytes(_AESGCM_NONCE_BYTES)
                    ct = AESGCM(key).encrypt(nonce, raw, _LINUX_AUTH_AAD)
                    return {
                        "scheme": SCHEME_LINUX_FILE_KEY_AESGCM,
                        "ciphertext": base64.b64encode(nonce + ct).decode("ascii"),
                    }
                except Exception as exc:
                    self._warn_fallback_once("Linux File Key", exc)

        return {
            "scheme": SCHEME_PLAINTEXT_FALLBACK,
            "ciphertext": base64.b64encode(raw).decode("ascii"),
        }

    def unprotect(self, envelope: dict[str, Any]) -> dict[str, str] | None:
        if not isinstance(envelope, dict):
            return None
        scheme = str(envelope.get("scheme") or "").strip()
        ciphertext_b64 = envelope.get("ciphertext")
        if not isinstance(ciphertext_b64, str) or not ciphertext_b64:
            return None
        try:
            blob = base64.b64decode(ciphertext_b64.encode("ascii"))
        except Exception:
            logger.warning("Failed to base64-decode protected credentials (scheme=%s)", scheme)
            return None

        try:
            if scheme == SCHEME_WIN_DPAPI:
                plaintext = _windows_dpapi_decrypt(blob)
                return _deserialize_secrets(plaintext)
            if scheme == SCHEME_MACOS_KEYCHAIN_AESGCM:
                if len(blob) <= _AESGCM_NONCE_BYTES:
                    return None
                nonce = blob[:_AESGCM_NONCE_BYTES]
                ct = blob[_AESGCM_NONCE_BYTES:]
                key = self._macos_keychain.get_or_create_key(create_if_missing=False)
                try:
                    plaintext = AESGCM(key).decrypt(nonce, ct, _DPAPI_ENTROPY)
                except Exception:
                    # Retry once bypassing in-process cache in case key rotated externally.
                    self._macos_keychain.invalidate_cache()
                    fresh_key = self._macos_keychain.get_or_create_key(
                        create_if_missing=False,
                        bypass_cache=True,
                    )
                    plaintext = AESGCM(fresh_key).decrypt(nonce, ct, _DPAPI_ENTROPY)
                return _deserialize_secrets(plaintext)
            if scheme == SCHEME_LINUX_FILE_KEY_AESGCM:
                if len(blob) <= _AESGCM_NONCE_BYTES:
                    return None
                key = self._linux_file_key.load_key()
                if key is None:
                    return None
                nonce = blob[:_AESGCM_NONCE_BYTES]
                ct = blob[_AESGCM_NONCE_BYTES:]
                plaintext = AESGCM(key).decrypt(nonce, ct, _LINUX_AUTH_AAD)
                return _deserialize_secrets(plaintext)
            if scheme == SCHEME_PLAINTEXT_FALLBACK:
                return _deserialize_secrets(blob)
        except Exception as exc:
            logger.warning("Failed to unprotect credentials (scheme=%s): %s", scheme, type(exc).__name__)
            return None

        logger.warning("Unsupported credential protection scheme: %s", scheme)
        return None

    def _warn_fallback_once(self, backend: str, exc: Exception) -> None:
        if not self._fallback_warned:
            self._fallback_warned = True
            logger.warning(
                "%s unavailable (%s); falling back to permission-restricted local credential storage",
                backend,
                type(exc).__name__,
            )


_DEFAULT_PROTECTOR: CompositeCredentialProtector | None = None


def get_default_credential_protector() -> CompositeCredentialProtector:
    """Return process-wide default cross-platform credential protector."""
    global _DEFAULT_PROTECTOR
    if _DEFAULT_PROTECTOR is None:
        _DEFAULT_PROTECTOR = CompositeCredentialProtector()
    return _DEFAULT_PROTECTOR
