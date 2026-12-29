"""Tests for unified volt CLI subcommands via Typer CliRunner."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from minisweagent.harness.cli import app
from minisweagent.harness.sessions import SessionManager
from minisweagent.models.test_models import make_toolcall_output

runner = CliRunner()


def test_cli_run_headless_json_and_sessions(tmp_path: Path):
    cfg_dir = tmp_path / "cfg"
    sessions_dir = tmp_path / "sessions"
    cfg_file = tmp_path / "run_cfg.json"
    outputs = [
        make_toolcall_output(
            "submit",
            [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": '{"command": "sub"}'}}],
            [{"tool_name": "bash", "command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho cli-ok", "tool_call_id": "c1"}],
        )
    ]
    cfg_file.write_text(
        json.dumps({"model": {"model_class": "deterministic", "outputs": outputs}}),
        encoding="utf-8",
    )

    out_traj = tmp_path / "out.traj.json"
    res = runner.invoke(
        app,
        [
            "run",
            "-t",
            "CLI test task",
            "--profile",
            "ci",
            "--cwd",
            str(tmp_path),
            "--session-dir",
            str(sessions_dir),
            "--config-dir",
            str(cfg_dir),
            "-c",
            str(cfg_file),
            "-o",
            str(out_traj),
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    data = json.loads(res.stdout)
    assert data["profile"] == "ci"
    assert data["result"]["exit_status"] == "Submitted"
    assert out_traj.is_file()

    # Session list, show, checkpoint, fork, export, import
    sid = data["session_id"]
    assert runner.invoke(app, ["session", "list", "--dir", str(sessions_dir), "--json"]).exit_code == 0
    assert runner.invoke(app, ["session", "show", sid, "--dir", str(sessions_dir)]).exit_code == 0
    assert runner.invoke(app, ["session", "checkpoint", sid, "cp1", "--dir", str(sessions_dir)]).exit_code == 0
    assert runner.invoke(app, ["session", "fork", sid, "--dir", str(sessions_dir)]).exit_code == 0
    exp_file = tmp_path / "exported.jsonl"
    assert (
        runner.invoke(app, ["session", "export", sid, "--dir", str(sessions_dir), "-o", str(exp_file)]).exit_code == 0
    )
    assert runner.invoke(app, ["session", "import", str(exp_file), "--dir", str(tmp_path / "imp")]).exit_code == 0


def test_cli_ext_skill_mcp_config_doctor_and_bench(tmp_path: Path):
    cfg_dir = tmp_path / "cfg"
    # config show & profiles
    assert json.loads(runner.invoke(app, ["config", "show", "--config-dir", str(cfg_dir), "--json"]).stdout)["mini_swe_agent_version"]
    assert "minimal" in json.loads(runner.invoke(app, ["config", "profiles", "--json"]).stdout)

    # ext init + validate + enable/disable
    ext_dir = tmp_path / "my_ext"
    assert runner.invoke(app, ["ext", "init", str(ext_dir), "--name", "my-ext"]).exit_code == 0
    assert json.loads(runner.invoke(app, ["ext", "validate", str(ext_dir)]).stdout)["valid"] is True
    assert runner.invoke(app, ["ext", "disable", "my-ext", "--config-dir", str(cfg_dir)]).exit_code == 0
    assert runner.invoke(app, ["ext", "enable", "my-ext", "--config-dir", str(cfg_dir)]).exit_code == 0

    # skill init + validate
    skill_parent = tmp_path / "skills"
    assert runner.invoke(app, ["skill", "init", str(skill_parent), "--name", "my-skill"]).exit_code == 0
    assert json.loads(runner.invoke(app, ["skill", "validate", str(skill_parent / "my-skill")]).stdout)["valid"] is True

    # mcp add + list + test (real minimal stdio MCP script) + remove
    srv_script = tmp_path / "tiny_mcp.py"
    srv_script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    req = json.loads(line)\n"
        "    m = req.get('method')\n"
        "    if m == 'initialize':\n"
        "        r = {'protocolVersion': '2024-11-05', 'serverInfo': {'name': 'tiny'}}\n"
        "    elif m == 'notifications/initialized':\n"
        "        continue\n"
        "    elif m == 'tools/list':\n"
        "        r = {'tools': [{'name': 'ping', 'description': 'p', 'inputSchema': {'type': 'object', 'properties': {}}}]}\n"
        "    else:\n"
        "        r = {}\n"
        "    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': req['id'], 'result': r}) + '\\n')\n"
        "    sys.stdout.flush()\n",
        encoding="utf-8",
    )
    assert (
        runner.invoke(
            app,
            ["mcp", "add", "tiny", "--command", sys.executable, "--arg", str(srv_script), "--config-dir", str(cfg_dir)],
        ).exit_code
        == 0
    )
    test_mcp_res = runner.invoke(app, ["mcp", "test", "tiny", "--config-dir", str(cfg_dir)])
    assert test_mcp_res.exit_code == 0, test_mcp_res.output
    assert json.loads(test_mcp_res.stdout)["tools"] == ["ping"]
    assert runner.invoke(app, ["mcp", "remove", "tiny", "--config-dir", str(cfg_dir)]).exit_code == 0

    # doctor --json
    doc_res = runner.invoke(app, ["doctor", "--cwd", str(tmp_path), "--config-dir", str(cfg_dir), "--json"])
    assert doc_res.exit_code == 0
    doc_data = json.loads(doc_res.stdout)
    assert doc_data["secret_redaction_self_test"] is True
    assert doc_data["volt_version"]

    # bench verify-baseline + scan
    report_path = tmp_path / "baseline_report.json"
    bench_res = runner.invoke(app, ["bench", "verify-baseline", "-o", str(report_path), "--json"])
    assert bench_res.exit_code == 0
    report_data = json.loads(bench_res.stdout)
    assert report_data["aggregates"]["harness_minimal"]["task_success_rate"] == 1.0
    assert runner.invoke(app, ["bench", "report", str(report_path)]).exit_code == 0


def _bash_reply(command: str, call_id: str) -> dict:
    return make_toolcall_output(
        None,
        [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": "bash", "arguments": json.dumps({"command": command})},
            }
        ],
        [{"tool_name": "bash", "command": command, "tool_call_id": call_id}],
    )


def test_cli_resume_restores_legacy_branch_and_submitted_output(tmp_path: Path):
    sessions_dir = tmp_path / "sessions"
    original = SessionManager.create(sessions_dir, cwd=tmp_path)
    original.append_message({"role": "system", "content": "Original system prompt"})
    original.append_message({"role": "user", "content": "Original user request"})
    checkpoint = original.checkpoint("before-branch")
    original.append_message({"role": "user", "content": "Off-branch content"})
    original.rewind_to_checkpoint(checkpoint.id)
    legacy_reply = _bash_reply("echo legacy", "legacy")
    original.append_message(legacy_reply)

    cfg_file = tmp_path / "model.json"
    submitted = _bash_reply("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT; echo latest-answer", "new")
    cfg_file.write_text(json.dumps({"model": {"model_class": "deterministic", "outputs": [submitted]}}))
    args = [
        "run",
        "--config-dir",
        str(tmp_path / "config"),
        "--cwd",
        str(tmp_path),
        "--session-dir",
        str(sessions_dir),
        "--resume",
        original.header.id,
        "--json-stream",
        "--yolo",
        "-c",
        str(cfg_file),
    ]

    for task in ("First follow-up", "Second follow-up"):
        result = runner.invoke(app, [*args, "-t", task])
        assert result.exit_code == 0, result.output
        events = [json.loads(line) for line in result.stdout.splitlines()]
        messages = next(event["data"]["messages"] for event in events if event["event"] == "ModelRequestEvent")
        assert [m["content"] for m in messages if m["role"] == "system"] == ["Original system prompt"]
        assert [m["content"] for m in messages if m["role"] == "user"] == (
            ["Original user request", task]
            if task == "First follow-up"
            else ["Original user request", "First follow-up", task]
        )
        legacy_observation = next(m for m in messages if m.get("tool_call_id") == "legacy")
        assert legacy_observation["role"] == "tool"
        assert "No result was recorded" in legacy_observation["content"]
        if task == "Second follow-up":
            assert any(m.get("tool_call_id") == "new" and "latest-answer" in m["content"] for m in messages)


@pytest.mark.parametrize(
    ("profile", "mode", "allows_bash"),
    [
        ("developer", "--json", False),
        ("developer", "--json-stream", False),
        ("developer", "--headless", False),
        ("ci", "--json", True),
    ],
)
def test_cli_headless_bash_policy_and_limit_exit_code(tmp_path: Path, profile: str, mode: str, allows_bash: bool):
    cfg_file = tmp_path / "model.json"
    command = "echo touched > marker"
    cfg_file.write_text(
        json.dumps({"model": {"model_class": "deterministic", "outputs": [_bash_reply(command, "mark")]}})
    )
    output = tmp_path / "trajectory.json"
    result = runner.invoke(
        app,
        [
            "run",
            "-t",
            "Create marker",
            "--profile",
            profile,
            "--cwd",
            str(tmp_path),
            "--config-dir",
            str(tmp_path / "config"),
            "--bash-only",
            "--step-limit",
            "1",
            "-c",
            str(cfg_file),
            "-o",
            str(output),
            mode,
        ],
    )
    assert result.exit_code == 1, result.output
    assert (tmp_path / "marker").exists() == allows_bash
    assert ("was not approved" in output.read_text()) != allows_bash
    if mode == "--json":
        assert json.loads(result.stdout)["result"]["exit_status"] == "LimitsExceeded"
    elif mode == "--json-stream":
        events = [json.loads(line) for line in result.stdout.splitlines()]
        assert events[-1]["data"]["result"]["exit_status"] == "LimitsExceeded"
    else:
        assert "Stopped (LimitsExceeded)" in result.stdout


def test_cli_terminal_prompts_for_bash_in_bash_only_mode(tmp_path: Path):
    pty = pytest.importorskip("pty")
    cfg_file = tmp_path / "model.json"
    denied = "echo touched > denied-marker"
    approved = "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT; echo approved"
    outputs = [_bash_reply(denied, "denied"), _bash_reply(approved, "approved")]
    cfg_file.write_text(json.dumps({"model": {"model_class": "deterministic", "outputs": outputs}}))
    master, terminal = pty.openpty()
    try:
        os.write(master, b"\ny\n")
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "volt.cli",
                "run",
                "--bash-only",
                "--no-approve",
                "-t",
                "Check approval",
                "--config-dir",
                str(tmp_path / "config"),
                "--cwd",
                str(tmp_path),
                "-c",
                str(cfg_file),
            ],
            stdin=terminal,
            capture_output=True,
            text=True,
            timeout=45,
        )
    finally:
        os.close(terminal)
        os.close(master)
    assert result.returncode == 0, result.stderr
    assert f"Allow bash to run {denied!r}? [y/N]" in result.stderr
    assert f"Allow bash to run {approved!r}? [y/N]" in result.stderr
    assert not (tmp_path / "denied-marker").exists()
    assert "Completed (Submitted)" in result.stdout
