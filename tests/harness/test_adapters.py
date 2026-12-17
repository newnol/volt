from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from typer.testing import CliRunner

from minisweagent.harness.adapters import (
    AdaptedRule,
    AdaptedSkill,
    AdapterRegistry,
    VoltBundle,
    adapt_tool,
    normalize_slug,
)
from minisweagent.harness.cli import app
from minisweagent.harness.mcp.config import load_mcp_configs
from minisweagent.harness.sdk import create_session
from minisweagent.harness.skills import SkillManager
from minisweagent.harness.tools import ToolSpec, tool
from minisweagent.models.test_models import DeterministicToolcallModel, make_toolcall_output


class _MockArgsModel(BaseModel):
    query: str
    limit: int = 5


class _LangChainLikeTool:
    name = "search_docs"
    description = "Search repository docs by query"
    args_schema = _MockArgsModel

    def invoke(self, input: dict[str, Any]) -> str:
        return f"found:{input['query']}:{input.get('limit', 5)}"


class _CrewLikeTool:
    name = "check_badge"
    description = "Check status badge"
    args_schema = {
        "type": "object",
        "properties": {"repo": {"type": "string"}},
        "required": ["repo"],
    }

    def _run(self, repo: str) -> str:
        return f"badge:{repo}"


def test_agent_skills_and_mcp_json_adapters_redact_and_materialize(tmp_path: Path) -> None:
    src = tmp_path / "external_pkg"
    skill_dir = src / "my-skill"
    (skill_dir / "scripts").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: my-skill\ndescription: Inspect failing tests\nallowed-tools:\n  - read_file\n---\n\nRun pytest cleanly.\n",
        encoding="utf-8",
    )
    (skill_dir / "scripts" / "check.sh").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")

    (src / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "safe-http": {
                        "url": "https://mcp.example.com/api",
                        "headers": {"Authorization": "Bearer sk-proj-1234567890abcdefghijklmnop"},
                        "env": {"API_TOKEN": "${API_TOKEN}", "RAW_SECRET": "ghp_1234567890123456789012345678"},
                    },
                    "unsafe-stdio": {
                        "command": "echo",
                        "env": {"BAD": "!whoami"},
                    },
                }
            }
        ),
        encoding="utf-8",
    )

    reg = AdapterRegistry()
    assert {a.name for a in reg.detect(src)} == {"agentskills", "mcp-json"}

    bundle = reg.convert(src)
    bundle.rules.append(
        AdaptedRule(
            name="Py Style Rule",
            description="Project Python style constraint",
            instructions="Always use pathlib.Path.",
            globs=["**/*.py"],
            always_apply=True,
        )
    )
    assert len(bundle.skills) == 1
    assert [s.name for s in bundle.mcp_servers] == ["safe-http"]
    codes = {d.code for d in bundle.diagnostics}
    assert {"secret_redacted", "unsafe_shell_expansion"}.issubset(codes)
    srv = bundle.mcp_servers[0]
    assert srv.env["API_TOKEN"] == "${API_TOKEN}"
    assert "[REDACTED]" in srv.env["RAW_SECRET"]
    assert "[REDACTED]" in srv.headers["Authorization"]

    dest = tmp_path / "volt_project"
    dry_report = reg.materialize(bundle, dest, dry_run=True)
    assert dry_report.dry_run is True
    assert not (dest / ".volt").exists()
    assert ".volt/mcp.json" in dry_report.written

    real_report = reg.materialize(bundle, dest, dry_run=False)
    assert ".volt/skills/my-skill/SKILL.md" in real_report.written
    assert ".volt/skills/py-style-rule/SKILL.md" in real_report.written

    skill_mgr = SkillManager()
    skill_mgr.discover_directory(dest / ".volt" / "skills", scope="project")
    assert {"my-skill", "py-style-rule"}.issubset(skill_mgr.skills)
    activated = skill_mgr.activate("my-skill")
    assert "scripts/check.sh" in activated.supporting_files

    loaded_mcp, diags = load_mcp_configs(project_file=dest / ".volt" / "mcp.json", project_trusted=True)
    assert not diags
    assert [m.name for m in loaded_mcp] == ["safe-http"]
    assert loaded_mcp[0].env["API_TOKEN"] == "${API_TOKEN}"
    assert "[REDACTED]" in loaded_mcp[0].env["RAW_SECRET"]


def test_materialize_rejects_path_traversal(tmp_path: Path) -> None:
    reg = AdapterRegistry()
    bad_bundle = VoltBundle(
        source_format="test",
        source_path=str(tmp_path),
        skills=[
            AdaptedSkill(
                name="bad-skill",
                description="Attempts traversal",
                instructions="Do not escape.",
                supporting_files={"../../escape.txt": b"nope"},
            )
        ],
    )
    with pytest.raises(ValueError, match="path traversal"):
        reg.materialize(bad_bundle, tmp_path / "dest")


def test_adapt_tool_supports_callables_dicts_and_duck_typed_objects() -> None:
    @tool(description="Native ping")
    def native_ping(msg: str) -> str:
        return f"native:{msg}"

    def plain_add(a: int, b: int) -> int:
        """Add two numbers."""
        return a + b

    openai_dict = {
        "type": "function",
        "function": {
            "name": "oa_echo",
            "description": "OpenAI schema echo",
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
        },
    }
    anthropic_dict = {
        "name": "anth_upper",
        "description": "Anthropic schema uppercase",
        "input_schema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    }

    assert adapt_tool(native_ping, discover_entry_points=False).name == "native_ping"
    add_spec = adapt_tool(plain_add, discover_entry_points=False)
    assert isinstance(add_spec, ToolSpec) and add_spec.handler is not None
    assert add_spec.handler(a=2, b=3) == 5

    oa_spec = adapt_tool(openai_dict, handler=lambda text: f"oa:{text}", discover_entry_points=False)
    anth_spec = adapt_tool(anthropic_dict, handler=lambda text: text.upper(), discover_entry_points=False)
    assert oa_spec.handler(text="hi") == "oa:hi"
    assert anth_spec.handler(text="hi") == "HI"

    with pytest.raises(ValueError, match="handler"):
        adapt_tool(openai_dict, discover_entry_points=False)

    lc_spec = adapt_tool(_LangChainLikeTool(), discover_entry_points=False)
    crew_spec = adapt_tool(_CrewLikeTool(), discover_entry_points=False)
    assert lc_spec.parameters["properties"]["query"]["type"] == "string"
    assert lc_spec.handler(query="hooks", limit=3) == "found:hooks:3"
    assert crew_spec.handler(repo="volt") == "badge:volt"


def test_create_session_executes_adapted_external_tools(tmp_path: Path) -> None:
    def quick_sum(x: int, y: int) -> str:
        """Compute sum of x and y."""
        return f"sum={x + y}"

    model = DeterministicToolcallModel(
        outputs=[
            make_toolcall_output(
                "sum",
                [{"id": "c1", "type": "function", "function": {"name": "quick_sum", "arguments": '{"x": 4, "y": 6}'}}],
                [{"tool_name": "quick_sum", "arguments": {"x": 4, "y": 6}, "tool_call_id": "c1"}],
            ),
            make_toolcall_output(
                "search",
                [
                    {
                        "id": "c2",
                        "type": "function",
                        "function": {"name": "search_docs", "arguments": '{"query": "adapters", "limit": 2}'},
                    }
                ],
                [{"tool_name": "search_docs", "arguments": {"query": "adapters", "limit": 2}, "tool_call_id": "c2"}],
            ),
            make_toolcall_output(
                "done",
                [{"id": "c3", "type": "function", "function": {"name": "bash", "arguments": '{"command": "echo done"}'}}],
                [
                    {
                        "tool_name": "bash",
                        "command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\necho Adapted tools ran cleanly.",
                        "tool_call_id": "c3",
                    }
                ],
            ),
        ]
    )
    with create_session(
        profile="developer",
        cwd=tmp_path,
        model=model,
        tools=[quick_sum, _LangChainLikeTool()],
        approve_project=True,
        yolo=True,
        sessions_dir=tmp_path / "sessions",
        user_config_dir=tmp_path / "cfg",
    ) as session:
        result = session.run("Run adapted tools and submit.")

    assert result["exit_status"] == "Submitted"
    joined = "\n".join(str(m.get("content", "")) for m in session.agent.messages)
    assert "sum=10" in joined
    assert "found:adapters:2" in joined


def test_custom_adapter_registration_and_cli_commands(tmp_path: Path) -> None:
    class _CustomA2AAdapter:
        name = "a2a-card"
        description = "Converts custom agent.json card"
        priority = 20

        def detect(self, source: Path) -> bool:
            return (source / "agent.json").is_file() if source.is_dir() else source.name == "agent.json"

        def convert(self, source: Path) -> VoltBundle:
            card = json.loads((source / "agent.json").read_text(encoding="utf-8"))
            return VoltBundle(
                source_format=self.name,
                source_path=str(source),
                skills=[
                    AdaptedSkill(
                        name=normalize_slug(card["name"]),
                        description=card["description"],
                        instructions="Delegate via A2A endpoint.",
                    )
                ],
            )

    class _CustomToolWrapper:
        def can_adapt(self, obj: Any) -> bool:
            return isinstance(obj, tuple) and len(obj) == 2 and callable(obj[1])

        @property
        def name(self) -> str:
            return "tuple-tool"

        @property
        def description(self) -> str:
            return "Tuple (name, fn) adapter"

        def adapt(self, obj: Any, *, handler: Any = None) -> ToolSpec:
            t_name, fn = obj
            return tool(name=str(t_name), description="From tuple", source="adapted")(fn)

    reg = AdapterRegistry()
    reg.register_ecosystem_adapter(_CustomA2AAdapter())
    reg.register_tool_adapter(_CustomToolWrapper())
    card_dir = tmp_path / "card_src"
    card_dir.mkdir()
    (card_dir / "agent.json").write_text(json.dumps({"name": "Remote Reviewer", "description": "Reviews PRs"}), encoding="utf-8")
    assert reg.convert(card_dir).skills[0].name == "remote-reviewer"
    assert reg.adapt_tool(("tuple_echo", lambda v: f"echo:{v}")).name == "tuple_echo"

    # Verify entry-point discovery instantiates uninstantiated adapter classes cleanly.
    ep_site = tmp_path / "ep_site"
    (ep_site / "fake_ep_pkg.dist-info").mkdir(parents=True)
    (ep_site / "fake_ep_mod.py").write_text(
        "from pathlib import Path\n"
        "from minisweagent.harness.adapters import AdaptedSkill, VoltBundle\n"
        "class EpAdapter:\n"
        "    name = 'ep-demo'\n"
        "    description = 'EP demo'\n"
        "    priority = 10\n"
        "    def detect(self, source: Path) -> bool:\n"
        "        return (source / 'ep.marker').is_file()\n"
        "    def convert(self, source: Path) -> VoltBundle:\n"
        "        return VoltBundle(source_format=self.name, source_path=str(source), skills=[AdaptedSkill(name='ep-ok', description='ok', instructions='ok')])\n",
        encoding="utf-8",
    )
    (ep_site / "fake_ep_pkg.dist-info" / "METADATA").write_text("Name: fake-ep-pkg\nVersion: 0.1.0\n", encoding="utf-8")
    (ep_site / "fake_ep_pkg.dist-info" / "entry_points.txt").write_text(
        "[volt.adapters]\nep-demo = fake_ep_mod:EpAdapter\n", encoding="utf-8"
    )
    marker_src = tmp_path / "ep_marker_src"
    marker_src.mkdir()
    (marker_src / "ep.marker").write_text("1", encoding="utf-8")
    sys.path.insert(0, str(ep_site))
    try:
        ep_reg = AdapterRegistry()
        ep_diags = ep_reg.discover_entry_points()
        assert not ep_diags
        assert ep_reg.convert(marker_src).skills[0].name == "ep-ok"
    finally:
        sys.path.remove(str(ep_site))
        sys.modules.pop("fake_ep_mod", None)

    skill_src = tmp_path / "cli_skill"
    skill_src.mkdir()
    (skill_src / "SKILL.md").write_text("---\nname: cli-helper\ndescription: CLI adapted skill\n---\n\nBody.\n", encoding="utf-8")
    dest_dir = tmp_path / "cli_dest"
    runner = CliRunner()

    list_res = runner.invoke(app, ["adapt", "list", "--json"])
    assert list_res.exit_code == 0
    assert "agentskills" in {a["name"] for a in json.loads(list_res.stdout)["ecosystem_adapters"]}

    inspect_res = runner.invoke(app, ["adapt", "inspect", str(skill_src), "--json"])
    assert inspect_res.exit_code == 0
    assert json.loads(inspect_res.stdout)["bundle"]["skills"] == ["cli-helper"]

    dry_res = runner.invoke(app, ["adapt", "convert", str(skill_src), "--to", str(dest_dir), "--dry-run", "--json"])
    assert dry_res.exit_code == 0
    assert not (dest_dir / ".volt").exists()

    conv_res = runner.invoke(app, ["adapt", "convert", str(skill_src), "--to", str(dest_dir), "--json"])
    assert conv_res.exit_code == 0
    assert (dest_dir / ".volt" / "skills" / "cli-helper" / "SKILL.md").is_file()
