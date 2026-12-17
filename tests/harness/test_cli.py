"""Tests for unified volt CLI subcommands via Typer CliRunner."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from typer.testing import CliRunner

from minisweagent.harness.cli import app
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
