"""Standalone Genesis AI OIDC authentication package for genesis WorkPal."""

from jiuwenswarm.genesis_auth.config import (
    GenesisAuthConfig,
    load_genesis_auth_config,
    reset_genesis_auth_config,
    save_genesis_auth_config,
)
from jiuwenswarm.genesis_auth.errors import GenesisAuthError
from jiuwenswarm.genesis_auth.oidc import GenesisAuthService, get_genesis_auth_service
from jiuwenswarm.genesis_auth.store import GenesisSessionRecord, GenesisSessionStore, GenesisUserProfile

__all__ = [
    "GenesisAuthConfig",
    "GenesisAuthError",
    "GenesisAuthService",
    "GenesisSessionRecord",
    "GenesisSessionStore",
    "GenesisUserProfile",
    "get_genesis_auth_service",
    "load_genesis_auth_config",
    "reset_genesis_auth_config",
    "save_genesis_auth_config",
]
