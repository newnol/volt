"""Starter test suite for a custom mini-agent extension."""

from __future__ import annotations

from pathlib import Path

from minisweagent.harness.extensions import ExtensionRuntime
from minisweagent.harness.tools import ToolExecutor, ToolRegistry


def test_starter_extension_registers_and_runs_tool():
    registry = ToolRegistry()
    runtime = ExtensionRuntime(
        tool_registry=registry,
        extension_configs={"starter-extension": {"greeting": "hi"}},
    )
    ext = runtime.load_from_path(Path(__file__).resolve().parent)
    assert ext is not None
    assert runtime.activate_all() == ["starter-extension"]

    executor = ToolExecutor(registry)
    res = executor.execute({"tool_name": "starter_echo", "arguments": {"message": "world"}})
    assert res["returncode"] == 0
    assert res["output"] == "hi: world"
