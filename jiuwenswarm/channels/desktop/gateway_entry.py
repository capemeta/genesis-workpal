# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Start the WorkPal Gateway with the shared deployment policy."""

import os


def configure_gateway_environment() -> None:
    # Resolve the instance before either workspace paths or Gateway config are loaded.
    from agent_gateway import dotenv_early as gateway_dotenv
    from jiuwenswarm.dotenv_early import DEPLOY_PRESERVED_ENV_KEYS
    from jiuwenswarm.genesis_env.bridge import apply_compat_env_to_process, refresh_bootstrap_from_platform

    # Gateway reloads its own dotenv in startup and in Web handlers. Extend its
    # process-local preservation list before any of these imports or reloads.
    gateway_dotenv.DEPLOY_PRESERVED_ENV_KEYS = tuple(dict.fromkeys((
        *gateway_dotenv.DEPLOY_PRESERVED_ENV_KEYS,
        *DEPLOY_PRESERVED_ENV_KEYS,
        "EXTENSION_DIRS",
    )))
    gateway_dotenv.parse_dotenv_early()
    from agent_gateway.common.paths import get_env_file
    from dotenv import dotenv_values

    # The standalone CLI may only have a workspace dotenv. Resolve its deployment
    # keys before loading Gateway modules, preserving launcher-provided values.
    for key, value in dotenv_values(get_env_file(), encoding="utf-8-sig").items():
        if key in DEPLOY_PRESERVED_ENV_KEYS and value is not None:
            os.environ.setdefault(key, value)
    apply_compat_env_to_process()
    refresh_bootstrap_from_platform(timeout=2.0)
    apply_compat_env_to_process()


def main() -> None:
    configure_gateway_environment()

    from jiuwenswarm.common.utils import prepare_local_gateway_config
    from jiuwenswarm.genesis_updates.isolation import configure_isolation_env

    env = os.environ.copy()
    prepare_local_gateway_config(env)
    configure_isolation_env(env)
    os.environ.update(env)

    from jiuwenswarm.genesis_gateway_patch import install_web_lineage_patch

    install_web_lineage_patch()

    from agent_gateway.app_gateway import main as gateway_main

    gateway_main()


if __name__ == "__main__":
    main()
