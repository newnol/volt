"""Tests for typed ToolRegistry, ToolExecutor, builtin tools, permissions, timeouts, and bash_only mode."""

from __future__ import annotations

import time
from pathlib import Path

from minisweagent.environments.local import LocalEnvironment
from minisweagent.harness.builtin_tools import register_builtin_tools
from minisweagent.harness.core import HarnessAgent
from minisweagent.harness.skills import SkillManager
from minisweagent.harness.tools import ToolExecutor, ToolPermission, ToolRegistry, tool
from minisweagent.models.test_models import DeterministicToolcallModel, make_toolcall_output


def test_custom_tool_schema_validation_timeout_and_permissions():
    @tool(
        name="add_numbers",
        description="Add two integers",
        output_schema={
            "type": "object",
            "properties": {"output": {"type": "string"}, "sum": {"type": "integer"}},
            "required": ["sum"],
        },
        permission=ToolPermission.ALLOW,
    )
    def add_numbers(a: int, b: int) -> dict:
        return {"output": str(a + b), "sum": a + b, "returncode": 0}

    @tool(name="slow_tool", timeout_seconds=0.05)
    def slow_tool() -> str:
        time.sleep(0.5)
        return "never"

    @tool(name="confirm_tool", permission=ToolPermission.CONFIRM)
    def confirm_tool(target: str) -> str:
        return f"confirmed:{target}"

    @tool(name="denied_tool", permission=ToolPermission.DENY)
    def denied_tool() -> str:
        return "never"

    registry = ToolRegistry()
    for spec in (add_numbers, slow_tool, confirm_tool, denied_tool):
        registry.register(spec)

    executor = ToolExecutor(
        registry,
        approval_callback=lambda spec, args: args.get("target") == "safe",
    )

    ok_res = executor.execute({"tool_name": "add_numbers", "arguments": {"a": 2, "b": 5}})
    assert ok_res["output"] == "7"
    assert ok_res["is_error"] is False

    bad_in = executor.execute({"tool_name": "add_numbers", "arguments": {"a": "not-int", "b": 5}})
    assert bad_in["is_error"] is True
    assert bad_in["error_code"] == "validation_error"

    timeout_res = executor.execute({"tool_name": "slow_tool", "arguments": {}})
    assert timeout_res["is_error"] is True
    assert timeout_res["error_code"] == "timeout"

    denied_res = executor.execute({"tool_name": "denied_tool", "arguments": {}})
    assert denied_res["error_code"] == "permission_denied"

    confirm_reject = executor.execute({"tool_name": "confirm_tool", "arguments": {"target": "unsafe"}})
    assert confirm_reject["error_code"] == "permission_denied"

    confirm_ok = executor.execute({"tool_name": "confirm_tool", "arguments": {"target": "safe"}})
    assert confirm_ok["output"] == "confirmed:safe"


def test_bash_only_mode_preserves_single_bash_tool():
    registry = ToolRegistry(bash_only=True)
    register_builtin_tools(registry)
    assert [t.name for t in registry.list_tools()] == ["bash"]
    openai_tools = registry.list_openai_tools()
    assert len(openai_tools) == 1
    assert openai_tools[0]["function"]["name"] == "bash"

    executor = ToolExecutor(registry)
    disallowed = executor.execute({"tool_name": "read_file", "arguments": {"path": "foo.txt"}})
    assert disallowed["error_code"] == "unknown_tool"


def test_builtin_tools_and_skill_activation_in_agent_loop(tmp_path: Path):
    skills_dir = tmp_path / "skills" / "demo-skill"
    skills_dir.mkdir(parents=True)
    (skills_dir / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: Demo workflow.\n---\n\nFollow step A.\n",
        encoding="utf-8",
    )
    skill_mgr = SkillManager()
    skill_mgr.discover_directory(tmp_path / "skills", scope="user")

    registry = ToolRegistry()
    register_builtin_tools(registry, workspace_root=tmp_path, skill_manager=skill_mgr)
    executor = ToolExecutor(registry)

    outputs = [
        make_toolcall_output(
            "write and activate",
            [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "write_file", "arguments": '{"path": "hello.txt", "content": "alpha\\nbeta"}'},
                }
            ],
            [{"tool_name": "write_file", "arguments": {"path": "hello.txt", "content": "alpha\nbeta"}, "tool_call_id": "call_1"}],
        ),
        make_toolcall_output(
            "edit and read",
            [
                {
                    "id": "call_2",
                    "type": "function",
                    "function": {"name": "edit_file", "arguments": '{"path": "hello.txt", "target": "beta", "replacement": "gamma"}'},
                },
                {
                    "id": "call_3",
                    "type": "function",
                    "function": {"name": "activate_skill", "arguments": '{"name": "demo-skill"}'},
                },
            ],
            [
                {"tool_name": "edit_file", "arguments": {"path": "hello.txt", "target": "beta", "replacement": "gamma"}, "tool_call_id": "call_2"},
                {"tool_name": "activate_skill", "arguments": {"name": "demo-skill"}, "tool_call_id": "call_3"},
            ],
        ),
        make_toolcall_output(
            "submit",
            [{"id": "call_4", "type": "function", "function": {"name": "bash", "arguments": '{"command": "submit"}'}}],
            [{"tool_name": "bash", "command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\ncat hello.txt", "tool_call_id": "call_4"}],
        ),
    ]

    agent = HarnessAgent(
        model=DeterministicToolcallModel(outputs=outputs),
        env=LocalEnvironment(cwd=str(tmp_path)),
        tool_executor=executor,
    )
    info = agent.run("Use developer tools")
    assert info["exit_status"] == "Submitted"
    assert info["submission"] == "alpha\ngamma"
    assert any("Follow step A." in m.get("content", "") for m in agent.messages if m.get("role") == "tool")

    # Workspace boundary prevents reading outside tmp_path
    escape = executor.execute({"tool_name": "read_file", "arguments": {"path": "../outside.txt"}})
    assert escape["is_error"] is True
    assert "escapes workspace root" in escape["output"]
