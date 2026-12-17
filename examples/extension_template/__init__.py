"""Starter mini-agent extension template."""

from __future__ import annotations

from minisweagent.harness.extensions import ExtensionAPI
from minisweagent.harness.hooks import HookType, TaskEvent
from minisweagent.harness.tools import ToolPermission, tool


def activate(api: ExtensionAPI) -> None:
    """Register tools and lifecycle hooks using the capability-checked ExtensionAPI."""
    cfg = api.get_config()
    greeting = str(cfg.get("greeting", "hello"))

    @tool(
        name="starter_echo",
        description="Echo a message prefixed with the configured greeting.",
        permission=ToolPermission.ALLOW,
        read_only=True,
    )
    def starter_echo(message: str) -> str:
        return f"{greeting}: {message}"

    api.register_tool(starter_echo)

    def on_task_start(event: TaskEvent) -> None:
        _ = event.task

    api.on(HookType.TASK_START, on_task_start, read_only=True)
