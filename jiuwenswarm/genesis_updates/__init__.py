"""WorkPal client update identity, release metadata and upstream isolation."""

from jiuwenswarm.genesis_updates.identity import (
    INSTALL_DESCRIPTION_FILENAME,
    PHASE1_TARGET_KEYS,
    PRODUCT,
    InstallIdentity,
    IdentityError,
    derive_install_description,
    load_installed_identity,
    validate_install_description,
)

__all__ = [
    "INSTALL_DESCRIPTION_FILENAME",
    "PHASE1_TARGET_KEYS",
    "PRODUCT",
    "InstallIdentity",
    "IdentityError",
    "derive_install_description",
    "load_installed_identity",
    "validate_install_description",
]
