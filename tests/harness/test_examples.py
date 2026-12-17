"""Tests verifying all example extensions, starter template, and example SKILL.md files."""

from __future__ import annotations

import subprocess
from pathlib import Path

from mini_agent import create_session
from minisweagent.harness.extensions import ExtensionRuntime
from minisweagent.harness.skills import SkillManager
from minisweagent.harness.tools import ToolExecutor, ToolRegistry
from minisweagent.models.test_models import DeterministicToolcallModel, make_toolcall_output

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_example_extensions_and_skills_integration(tmp_path: Path):
    # Initialize a real git repo in tmp_path so git_checkpoint records real HEAD metadata
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "test"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "t@example.com"], check=True, capture_output=True)
    (tmp_path / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "README.md"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "init"], check=True, capture_output=True)

    ext_paths = [
        REPO_ROOT / "examples" / "extensions" / "permission_gate.py",
        REPO_ROOT / "examples" / "extensions" / "protected_paths.py",
        REPO_ROOT / "examples" / "extensions" / "git_checkpoint.py",
        REPO_ROOT / "examples" / "extensions" / "cost_telemetry.py",
    ]
    outputs = [
        make_toolcall_output(
            "dangerous bash",
            [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": '{"command": "rm"}'}}],
            [{"tool_name": "bash", "command": "rm -rf /", "tool_call_id": "c1"}],
        ),
        make_toolcall_output(
            "protected write",
            [{"id": "c2", "type": "function", "function": {"name": "write_file", "arguments": '{"path": ".env", "content": "x"}'}}],
            [{"tool_name": "write_file", "arguments": {"path": ".env", "content": "x"}, "tool_call_id": "c2"}],
        ),
        make_toolcall_output(
            "submit",
            [{"id": "c3", "type": "function", "function": {"name": "bash", "arguments": '{"command": "sub"}'}}],
            [{"tool_name": "bash", "command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho safe", "tool_call_id": "c3"}],
        ),
    ]
    for out in outputs:
        out["extra"]["usage"] = {"input_tokens": 50, "output_tokens": 20, "total_tokens": 70}

    with create_session(
        profile="developer",
        cwd=tmp_path,
        user_config_dir=tmp_path / "cfg",
        sessions_dir=tmp_path / "sessions",
        extensions=ext_paths,
        skills_dirs=[REPO_ROOT / "examples" / "skills"],
        yolo=True,
        model=DeterministicToolcallModel(outputs=outputs),
    ) as session:
        res = session.run("Run example extensions")
        assert res["exit_status"] == "Submitted"
        msg_texts = [str(m.get("content", "")) for m in session.agent.messages]
        assert any("permission-gate" in t for t in msg_texts)
        assert any("protected path" in t for t in msg_texts)
        assert session.session_manager is not None
        custom_types = [getattr(e, "custom_type", "") for e in session.session_manager.entries if e.type == "custom"]
        assert "git_checkpoint_start" in custom_types
        assert "cost_telemetry_summary" in custom_types
        assert session.skill_manager is not None
        assert {"systematic-debugging", "empirical-ablation"} <= set(session.skill_manager.skills)

    # Starter extension template works standalone
    reg = ToolRegistry()
    rt = ExtensionRuntime(tool_registry=reg, extension_configs={"starter-extension": {"greeting": "hola"}})
    assert rt.load_from_path(REPO_ROOT / "examples" / "extension_template") is not None
    assert rt.activate_all() == ["starter-extension"]
    assert ToolExecutor(reg).execute({"tool_name": "starter_echo", "arguments": {"message": "agent"}})["output"] == "hola: agent"

    # Example skills validate cleanly
    sm = SkillManager()
    loaded = sm.discover_directory(REPO_ROOT / "examples" / "skills", scope="explicit")
    assert len(loaded) == 2
