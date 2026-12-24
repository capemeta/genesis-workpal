"""Isolate the upstream Gateway updater for WorkPal desktop packages."""

from __future__ import annotations

from typing import Any

from agent_gateway.extensions.sdk import ApplicationPluginExtension

from jiuwenswarm.genesis_updates.isolation import register_updater_isolation


class WorkPalUpdatesIsolationPlugin(ApplicationPluginExtension):
    plugin_id = "workpal-updates-isolation"

    async def initialize(self, config: Any) -> None:
        del config

    async def shutdown(self) -> None:
        return None

    def bind_web_channel(self, channel: Any, services: Any) -> None:
        del services
        register_updater_isolation(channel)


async def register_extensions(registry: Any) -> list[WorkPalUpdatesIsolationPlugin]:
    extension = WorkPalUpdatesIsolationPlugin()
    registry.register_application_plugin(extension)
    return [extension]
