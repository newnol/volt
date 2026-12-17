"""Tests for the volt Python SDK (create_session, HarnessSession, run_task)."""

from __future__ import annotations

from pathlib import Path

from minisweagent.models.test_models import DeterministicToolcallModel, make_toolcall_output
from volt import (
    ExtensionManifest,
    HookType,
    Permission,
    ToolSpec,
    create_session,
    run_task,
)


def test_sdk_create_session_minimal_and_developer_with_skills_and_sessions(tmp_path: Path):
    cfg_dir = tmp_path / "cfg"
    skills_dir = tmp_path / "skills" / "demo-guide"
    skills_dir.mkdir(parents=True)
    (skills_dir / "SKILL.md").write_text(
        "---\nname: demo-guide\ndescription: Demo guide skill.\n---\n\nAlways echo SKILL_OK.\n",
        encoding="utf-8",
    )

    events: list[str] = []
    outputs = [
        make_toolcall_output(
            "run",
            [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": '{"command": "sub"}'}}],
            [{"tool_name": "bash", "command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho SKILL_OK", "tool_call_id": "c1"}],
        )
    ]

    with create_session(
        profile="developer",
        cwd=tmp_path,
        model=DeterministicToolcallModel(outputs=outputs),
        skills_dirs=[tmp_path / "skills"],
        sessions_dir=tmp_path / "sessions",
        user_config_dir=cfg_dir,
        yolo=True,
    ) as session:
        session.subscribe(lambda ev: events.append(type(ev).__name__))
        session.checkpoint("start")
        res = session.run("/skill:demo-guide execute check")
        assert res["exit_status"] == "Submitted"
        assert "SKILL_OK" in res["submission"]
        assert "SKILL_OK" in session.agent.messages[1]["content"]
        traj = session.export_trajectory("atif", redact=True)
        assert traj["schema_version"] == "ATIF-v1.2"
        assert "TaskEvent" in events

    # Minimal profile disables optional layers
    minimal_res = run_task(
        "simple task",
        profile="minimal",
        cwd=tmp_path,
        user_config_dir=cfg_dir,
        model=DeterministicToolcallModel(
            outputs=[
                make_toolcall_output(
                    "submit",
                    [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": '{"command": "sub"}'}}],
                    [{"tool_name": "bash", "command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho min-ok", "tool_call_id": "c1"}],
                )
            ]
        ),
    )
    assert minimal_res["submission"] == "min-ok\n"


def test_sdk_custom_tools_and_inline_extensions(tmp_path: Path):
    custom_tool = ToolSpec(
        name="custom_ping",
        description="Ping",
        parameters={"type": "object", "properties": {"v": {"type": "string"}}, "required": ["v"]},
        handler=lambda v: f"PONG:{v}",
    )
    ext_manifest = ExtensionManifest(name="sdk-ext", permissions={Permission.HOOKS_READ})
    seen: list[str] = []

    with create_session(
        profile="research",
        cwd=tmp_path,
        user_config_dir=tmp_path / "cfg",
        sessions_dir=tmp_path / "sessions",
        tools=[custom_tool],
        extensions=[(ext_manifest, lambda api: api.on(HookType.SESSION_INIT, lambda ev: seen.append("init"), read_only=True))],
        model=DeterministicToolcallModel(
            outputs=[
                make_toolcall_output(
                    "use custom",
                    [{"id": "c1", "type": "function", "function": {"name": "custom_ping", "arguments": '{"v": "42"}'}}],
                    [{"tool_name": "custom_ping", "arguments": {"v": "42"}, "tool_call_id": "c1"}],
                ),
                make_toolcall_output(
                    "submit",
                    [{"id": "c2", "type": "function", "function": {"name": "bash", "arguments": '{"command": "sub"}'}}],
                    [{"tool_name": "bash", "command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho done", "tool_call_id": "c2"}],
                ),
            ]
        ),
    ) as session:
        res = session.run("ping")
        assert res["exit_status"] == "Submitted"
        assert "init" in seen
        assert any("PONG:42" in str(m.get("content", "")) for m in session.agent.messages)


def test_sdk_child_session_primitives_cancel_parenting_and_tool_filter(tmp_path: Path):
    parent = create_session(
        profile="developer",
        cwd=tmp_path,
        user_config_dir=tmp_path / "cfg",
        sessions_dir=tmp_path / "sessions",
        model=DeterministicToolcallModel(outputs=[]),
    )
    assert parent.session_manager is not None
    child = create_session(
        profile="developer",
        cwd=tmp_path,
        user_config_dir=tmp_path / "cfg",
        sessions_dir=tmp_path / "sessions",
        parent_session_id=parent.session_manager.header.id,
        parent_cancel_token=parent.cancel_token,
        allowed_tools=["read_file", "search_code"],
        model=DeterministicToolcallModel(outputs=[]),
    )
    assert child.session_manager is not None
    assert child.session_manager.header.parent_session == parent.session_manager.header.id
    assert child.tool_registry is not None
    assert {t.name for t in child.tool_registry.list_tools()} == {"read_file", "search_code"}

    # Cancelling child does NOT cancel parent
    child.cancel_token.cancel("child only")
    assert child.cancel_token.is_cancelled is True
    assert parent.cancel_token.is_cancelled is False

    # Cancelling parent DOES propagate to child
    child_two = create_session(
        profile="developer",
        cwd=tmp_path,
        user_config_dir=tmp_path / "cfg",
        sessions_dir=tmp_path / "sessions",
        parent_cancel_token=parent.cancel_token,
        model=DeterministicToolcallModel(outputs=[]),
    )
    parent.cancel_token.cancel("parent aborted")
    assert child_two.cancel_token.is_cancelled is True

    # New child created from an already-cancelled parent starts cancelled
    child_three = parent.cancel_token.create_child()
    assert child_three.is_cancelled is True

    child_two.close()
    child.close()
    parent.close()
