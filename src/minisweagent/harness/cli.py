"""Unified Typer CLI for Volt: run, config, session, ext, skill, mcp, doctor, bench."""

from __future__ import annotations

import importlib.metadata
import json
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import typer
import yaml
from dotenv import set_key
from rich.console import Console
from rich.table import Table

from minisweagent import __version__, global_config_dir, global_config_file
from minisweagent.config import get_config_from_spec
from minisweagent.harness.adapters import AdapterRegistry
from minisweagent.harness.backends import get_backend
from minisweagent.harness.extensions import ExtensionManifest, ExtensionRuntime
from minisweagent.harness.hooks import HookType
from minisweagent.harness.mcp.client import MCPClient
from minisweagent.harness.mcp.config import MCPServerConfig, load_mcp_configs
from minisweagent.harness.profiles import BUILTIN_PROFILES, ProfileName
from minisweagent.harness.research import (
    AblationReport,
    AblationRunner,
    AblationVariant,
    BenchmarkTask,
    LocalVerificationSuite,
    TrajectoryIntegrityScanner,
)
from minisweagent.harness.sdk import create_session
from minisweagent.harness.security import ProjectTrustManager, SecretRedactor
from minisweagent.harness.sessions import SessionManager
from minisweagent.harness.skills import SkillManager, load_skill_file
from minisweagent.harness.tools import ToolSpec
from minisweagent.models.test_models import DeterministicToolcallModel, make_toolcall_output
from minisweagent.utils.serialize import recursive_merge

console = Console(highlight=False)

app = typer.Typer(
    name="volt",
    help="Volt — Research-First Extensible Agent Harness (1 V = 1 J/C).",
    no_args_is_help=True,
    rich_markup_mode="rich",
    add_completion=False,
)
config_app = typer.Typer(help="Manage configurations and operating profiles.", no_args_is_help=True)
session_app = typer.Typer(help="Manage persistent tree sessions.", no_args_is_help=True)
ext_app = typer.Typer(help="Discover, validate, enable, disable, and scaffold extensions.", no_args_is_help=True)
skill_app = typer.Typer(help="Discover, validate, inspect, and scaffold SKILL.md skills.", no_args_is_help=True)
mcp_app = typer.Typer(help="Configure and test optional MCP servers.", no_args_is_help=True)
adapt_app = typer.Typer(help="Adapt and convert external plugins, skills, MCP configs, and tools.", no_args_is_help=True)
bench_app = typer.Typer(help="Run baseline verification, ablations, integrity scans, and reports.", no_args_is_help=True)

app.add_typer(config_app, name="config")
app.add_typer(session_app, name="session")
app.add_typer(ext_app, name="ext")
app.add_typer(skill_app, name="skill")
app.add_typer(mcp_app, name="mcp")
app.add_typer(adapt_app, name="adapt")
app.add_typer(bench_app, name="bench")


def _emit_json(data: Any) -> None:
    typer.echo(json.dumps(data, indent=2, default=str))


def _silence_logs_for_json() -> None:
    logging.getLogger("minisweagent").setLevel(logging.WARNING)


def _load_config_spec(spec: str) -> dict[str, Any]:
    candidate = Path(spec)
    if "=" not in spec and candidate.is_file() and candidate.suffix == ".json":
        return json.loads(candidate.read_text(encoding="utf-8"))
    return get_config_from_spec(spec)


def _resolve_config_dir(config_dir: Path | None) -> Path:
    return (config_dir or global_config_dir).resolve()


def _extension_state_path(cfg_dir: Path) -> Path:
    return cfg_dir / "extensions_state.json"


def _load_ext_state(cfg_dir: Path) -> dict[str, list[str]]:
    path = _extension_state_path(cfg_dir)
    if not path.is_file():
        return {"disabled": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {"disabled": list(data.get("disabled", []))}
    except Exception:
        return {"disabled": []}


def _save_ext_state(cfg_dir: Path, state: dict[str, list[str]]) -> None:
    path = _extension_state_path(cfg_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


@app.command("run")
def cmd_run(
    task: str | None = typer.Option(None, "-t", "--task", help="Task prompt (reads stdin if omitted in headless mode)."),
    model: str | None = typer.Option(None, "-m", "--model", help="Model name (e.g., openai/gpt-5.4)."),
    model_class: str | None = typer.Option(None, "--model-class", help="Model class or 'deterministic'."),
    api_base: str | None = typer.Option(None, "--api-base", help="Custom OpenAI-compatible base URL."),
    profile: ProfileName = typer.Option("developer", "--profile", help="Operating profile."),  # type: ignore[assignment]
    effort: str | None = typer.Option(None, "--effort", help="Reasoning effort (low|medium|high|max)."),
    backend: str | None = typer.Option(None, "--backend", help="Execution backend name."),
    cwd: Path | None = typer.Option(None, "--cwd", help="Workspace directory."),
    headless: bool = typer.Option(False, "--headless", help="Run non-interactively."),
    json_output: bool = typer.Option(False, "--json", help="Emit structured JSON summary."),
    json_stream: bool = typer.Option(False, "--json-stream", help="Emit JSONL lifecycle events during execution."),
    bash_only: bool | None = typer.Option(None, "--bash-only/--no-bash-only", help="Restrict tools to bash only."),
    extension: list[Path] | None = typer.Option(None, "-e", "--extension", help="Extension file/directory path."),
    skill: list[Path] | None = typer.Option(None, "--skill", help="Additional skill directory."),
    session_dir: Path | None = typer.Option(None, "--session-dir", help="Directory for persistent JSONL sessions."),
    resume: str | None = typer.Option(None, "--resume", help="Resume existing session ID or path."),
    approve: bool | None = typer.Option(None, "--approve/--no-approve", help="Trust project resources."),
    yolo: bool = typer.Option(False, "-y", "--yolo", help="Approve tool confirmations automatically."),
    config_spec: list[str] | None = typer.Option(None, "-c", "--config", help="YAML config path or key=value spec."),
    output: Path | None = typer.Option(None, "-o", "--output", help="Save trajectory JSON to path."),
    step_limit: int | None = typer.Option(None, "--step-limit", help="Maximum model steps."),
    cost_limit: float | None = typer.Option(None, "--cost-limit", help="Maximum cost in USD."),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
) -> None:
    """Execute a task using the selected operating profile, extensions, and backend."""
    is_headless = headless or json_output or json_stream or BUILTIN_PROFILES[profile].headless or not sys.stdin.isatty()
    if task is None:
        if is_headless:
            task = sys.stdin.read().strip()
        else:
            task = typer.prompt("Task")
    if not task:
        raise typer.BadParameter("Task prompt must not be empty.")

    merged_cfg: dict[str, Any] = {}
    if config_spec:
        merged_cfg = recursive_merge(*(_load_config_spec(spec) for spec in config_spec))

    model_cfg = dict(merged_cfg.get("model", {}))
    if model_class:
        model_cfg["model_class"] = model_class
    if api_base:
        model_cfg["api_base"] = api_base
    if effort:
        model_cfg["reasoning_effort"] = effort
    if model:
        model_cfg["model_name"] = model

    agent_cfg = dict(merged_cfg.get("agent", {}))
    if step_limit is not None:
        agent_cfg["step_limit"] = step_limit
    if cost_limit is not None:
        agent_cfg["cost_limit"] = cost_limit
    if output is not None:
        agent_cfg["output_path"] = output

    resolved_model: Any = None
    if model_cfg.get("model_class") == "deterministic" and model_cfg.get("outputs"):
        resolved_model = DeterministicToolcallModel(**{k: v for k, v in model_cfg.items() if k != "model_class"})

    def confirm_tool(spec: ToolSpec, arguments: dict[str, Any]) -> bool:
        detail = repr(arguments["command"]) if spec.name == "bash" else repr(arguments)
        return typer.confirm(f"Allow {spec.name} to run {detail}?", default=False, err=True)

    if json_output or json_stream:
        _silence_logs_for_json()
    with create_session(
        profile=profile,
        cwd=cwd,
        model=resolved_model if resolved_model is not None else model,
        model_config=model_cfg,
        backend=backend,
        extensions=list(extension or []),
        skills_dirs=list(skill or []),
        sessions_dir=session_dir,
        resume_session=resume,
        approve_project=approve,
        bash_only=bash_only,
        headless=is_headless,
        yolo=yolo,
        approval_callback=None if is_headless else confirm_tool,
        config_overrides={"agent": agent_cfg},
        user_config_dir=config_dir,
    ) as session:
        if json_stream:

            def _stream_listener(ev: Any) -> None:
                typer.echo(json.dumps({"event": type(ev).__name__, "data": ev.model_dump(mode="json")}, default=str))

            session.subscribe(_stream_listener)

        result = session.run(task)
        if output is not None:
            fmt = "atif" if session.profile.record_atif_trajectory else "mini-swe-agent-1.1"
            traj = session.export_trajectory(output_format=fmt, redact=True)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(traj, indent=2, default=str), encoding="utf-8")

        status = result.get("exit_status", "")
        succeeded = status == "Submitted"
        if json_output or session.profile.structured_json_output:
            _emit_json(
                {
                    "profile": session.profile.name,
                    "session_id": session.session_manager.header.id if session.session_manager else None,
                    "phase": session.agent.phase.value,
                    "result": result,
                    "metrics": session.agent.metrics.model_dump(mode="json"),
                }
            )
        elif not json_stream:
            if succeeded:
                console.print(f"[bold green]Completed[/bold green] ({status})")
            else:
                console.print(f"[bold red]Stopped[/bold red] ({status})")
            if sub := result.get("submission"):
                console.print(sub)

    if not succeeded:
        raise typer.Exit(1)


@config_app.command("show")
def cmd_config_show(
    cwd: Path | None = typer.Option(None, "--cwd"),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Show active configuration paths, trust status, and model defaults."""
    cfg_dir = _resolve_config_dir(config_dir)
    resolved_cwd = (cwd or Path.cwd()).resolve()
    trust_mgr = ProjectTrustManager(trust_file=cfg_dir / "trust.json")
    decision = trust_mgr.resolve_trust(resolved_cwd, interactive=False)
    payload = {
        "volt_version": __version__,
        "mini_swe_agent_version": __version__,
        "global_config_dir": str(cfg_dir),
        "global_env_file": str(global_config_file),
        "default_model": os.getenv("MSWEA_MODEL_NAME", ""),
        "cwd": str(resolved_cwd),
        "project_trusted": decision.trusted,
        "protected_resources": [str(p) for p in decision.protected_resources],
    }
    if json_output:
        _emit_json(payload)
        return
    for key, val in payload.items():
        console.print(f"[bold]{key}[/bold]: {val}")


@config_app.command("profiles")
def cmd_config_profiles(json_output: bool = typer.Option(False, "--json")) -> None:
    """List built-in operating profiles."""
    data = {name: cfg.model_dump(mode="json") for name, cfg in BUILTIN_PROFILES.items()}
    if json_output:
        _emit_json(data)
        return
    table = Table(title="Operating Profiles")
    table.add_column("Name")
    table.add_column("Bash Only")
    table.add_column("Extensions")
    table.add_column("Skills")
    table.add_column("Backend")
    table.add_column("Description")
    for cfg in BUILTIN_PROFILES.values():
        table.add_row(
            cfg.name,
            str(cfg.bash_only),
            str(cfg.enable_extensions),
            str(cfg.enable_skills),
            cfg.backend,
            cfg.description,
        )
    console.print(table)


@config_app.command("validate")
def cmd_config_validate(specs: list[str] = typer.Argument(..., help="Config specs or files to validate.")) -> None:
    """Validate and merge one or more config files or key=value overrides."""
    merged = recursive_merge(*(_load_config_spec(s) for s in specs))
    _emit_json({"valid": True, "merged_keys": sorted(merged.keys())})


@config_app.command("set")
def cmd_config_set(key: str, value: str, env_file: Path | None = typer.Option(None, "--env-file")) -> None:
    """Set a key in the global .env configuration file."""
    target = (env_file or global_config_file).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    set_key(target, key, value)
    console.print(f"Updated {key} in '{target}'.")


@session_app.command("list")
def cmd_session_list(
    sessions_dir: Path | None = typer.Option(None, "--dir"),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """List persisted JSONL sessions."""
    target_dir = (sessions_dir or (_resolve_config_dir(config_dir) / "sessions")).resolve()
    summaries = SessionManager.list_sessions(target_dir)
    if json_output:
        _emit_json([s.model_dump(mode="json") for s in summaries])
        return
    if not summaries:
        console.print("No sessions found.")
        return
    table = Table(title="Sessions")
    table.add_column("ID")
    table.add_column("Profile")
    table.add_column("Entries")
    table.add_column("Timestamp")
    table.add_column("Path")
    for s in summaries:
        table.add_row(s.session_id, s.profile, str(s.entry_count), s.timestamp, str(s.path))
    console.print(table)


def _load_session_arg(session_ref: str, sessions_dir: Path | None, config_dir: Path | None) -> SessionManager:
    s_dir = (sessions_dir or (_resolve_config_dir(config_dir) / "sessions")).resolve()
    return SessionManager.resume(session_ref, sessions_dir=s_dir)


@session_app.command("show")
def cmd_session_show(
    session_ref: str,
    sessions_dir: Path | None = typer.Option(None, "--dir"),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
) -> None:
    """Display session header and active-branch message count."""
    mgr = _load_session_arg(session_ref, sessions_dir, config_dir)
    _emit_json(
        {
            "header": mgr.header.model_dump(mode="json"),
            "active_branch_entries": len(mgr.get_active_branch()),
            "reconstructed_messages": len(mgr.reconstruct_messages()),
        }
    )


@session_app.command("replay")
def cmd_session_replay(
    session_ref: str,
    sessions_dir: Path | None = typer.Option(None, "--dir"),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
) -> None:
    """Replay entries along the active branch as JSON."""
    mgr = _load_session_arg(session_ref, sessions_dir, config_dir)
    _emit_json([entry.model_dump(mode="json") for entry in mgr.replay()])


@session_app.command("fork")
def cmd_session_fork(
    session_ref: str,
    entry_id: str | None = typer.Option(None, "--entry-id"),
    sessions_dir: Path | None = typer.Option(None, "--dir"),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
) -> None:
    """Fork a session branch into a new child JSONL session."""
    s_dir = (sessions_dir or (_resolve_config_dir(config_dir) / "sessions")).resolve()
    mgr = _load_session_arg(session_ref, s_dir, config_dir)
    forked = mgr.fork(from_entry_id=entry_id, sessions_dir=s_dir)
    _emit_json({"session_id": forked.header.id, "path": str(forked.path), "parent": forked.header.parent_session})


@session_app.command("checkpoint")
def cmd_session_checkpoint(
    session_ref: str,
    label: str,
    sessions_dir: Path | None = typer.Option(None, "--dir"),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
) -> None:
    """Record a named checkpoint entry in an existing session."""
    mgr = _load_session_arg(session_ref, sessions_dir, config_dir)
    cp = mgr.checkpoint(label)
    _emit_json({"checkpoint_id": cp.id, "label": label})


@session_app.command("export")
def cmd_session_export(
    session_ref: str,
    output: Path = typer.Option(..., "-o", "--output"),
    fmt: str = typer.Option("jsonl", "--format", help="Export format: jsonl|mini|atif"),
    no_redact: bool = typer.Option(False, "--no-redact"),
    sessions_dir: Path | None = typer.Option(None, "--dir"),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
) -> None:
    """Export a session or structured trajectory with secret redaction."""
    mgr = _load_session_arg(session_ref, sessions_dir, config_dir)
    redact = not no_redact
    if fmt == "jsonl":
        dest = mgr.export_session(output, redact=redact)
        _emit_json({"exported": str(dest), "format": "jsonl", "redacted": redact})
        return
    traj_fmt = "atif" if fmt == "atif" else "mini-swe-agent-1.1"
    data = mgr.export_trajectory(output_format=traj_fmt, redact=redact)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    _emit_json({"exported": str(output), "format": traj_fmt, "redacted": redact})


@session_app.command("import")
def cmd_session_import(
    src_path: Path,
    sessions_dir: Path | None = typer.Option(None, "--dir"),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
) -> None:
    """Import and redact an exported JSONL session into the local sessions store."""
    s_dir = (sessions_dir or (_resolve_config_dir(config_dir) / "sessions")).resolve()
    imported = SessionManager.import_session(src_path, s_dir, redact=True)
    _emit_json({"session_id": imported.header.id, "path": str(imported.path)})


@ext_app.command("list")
def cmd_ext_list(
    cwd: Path | None = typer.Option(None, "--cwd"),
    approve: bool = typer.Option(False, "--approve"),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """List discovered extensions and their activation/validation status."""
    cfg_dir = _resolve_config_dir(config_dir)
    resolved_cwd = (cwd or Path.cwd()).resolve()
    disabled = set(_load_ext_state(cfg_dir)["disabled"])
    rt = ExtensionRuntime(disabled_extensions=disabled)
    rt.discover(
        user_dir=cfg_dir / "extensions",
        project_dir=resolved_cwd / ".volt" / "extensions",
        project_trusted=approve,
        discover_entry_points=True,
    )
    rt.activate_all()
    payload = {
        "extensions": [
            {
                "name": ext.manifest.name,
                "version": ext.manifest.version,
                "enabled": ext.enabled,
                "active": ext.active,
                "scope": ext.scope,
                "source": ext.source,
                "permissions": sorted(p.value for p in ext.manifest.permissions),
                "error": ext.error,
            }
            for ext in rt.extensions.values()
        ],
        "diagnostics": [vars(d) for d in rt.diagnostics],
    }
    if json_output:
        _emit_json(payload)
        return
    if not payload["extensions"]:
        console.print("No extensions found.")
        return
    for item in payload["extensions"]:
        console.print(f"- {item['name']} ({item['version']}) active={item['active']} [{item['scope']}]")


@ext_app.command("inspect")
def cmd_ext_inspect(path: Path) -> None:
    """Load and inspect a single extension file or directory."""
    rt = ExtensionRuntime()
    ext = rt.load_from_path(path, scope="explicit")
    if ext is None:
        _emit_json({"valid": False, "diagnostics": [vars(d) for d in rt.diagnostics]})
        raise typer.Exit(code=1)
    _emit_json(
        {
            "valid": True,
            "manifest": ext.manifest.model_dump(mode="json"),
            "source": ext.source,
        }
    )


@ext_app.command("validate")
def cmd_ext_validate(path: Path) -> None:
    """Validate an extension manifest, API compatibility, and activation."""
    rt = ExtensionRuntime()
    ext = rt.load_from_path(path, scope="explicit")
    if ext is None:
        _emit_json({"valid": False, "diagnostics": [vars(d) for d in rt.diagnostics]})
        raise typer.Exit(code=1)
    activated = rt.activate_all()
    ok = ext.manifest.name in activated
    _emit_json({"valid": ok, "name": ext.manifest.name, "error": ext.error, "diagnostics": [vars(d) for d in rt.diagnostics]})
    if not ok:
        raise typer.Exit(code=1)


@ext_app.command("enable")
def cmd_ext_enable(name: str, config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True)) -> None:
    """Enable an extension by name."""
    cfg_dir = _resolve_config_dir(config_dir)
    state = _load_ext_state(cfg_dir)
    state["disabled"] = [x for x in state["disabled"] if x != name]
    _save_ext_state(cfg_dir, state)
    _emit_json({"extension": name, "enabled": True})


@ext_app.command("disable")
def cmd_ext_disable(name: str, config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True)) -> None:
    """Disable an extension by name without uninstalling it."""
    cfg_dir = _resolve_config_dir(config_dir)
    state = _load_ext_state(cfg_dir)
    if name not in state["disabled"]:
        state["disabled"].append(name)
    _save_ext_state(cfg_dir, state)
    _emit_json({"extension": name, "enabled": False})


@ext_app.command("init")
def cmd_ext_init(
    dest_dir: Path,
    name: str = typer.Option(..., "--name", help="Extension identifier (lowercase letters, digits, hyphens)."),
) -> None:
    """Scaffold a new extension package from the starter template."""
    ExtensionManifest(name=name)  # validate name
    target = dest_dir.resolve()
    target.mkdir(parents=True, exist_ok=True)
    manifest = {
        "name": name,
        "version": "0.1.0",
        "api_version": ">=1.0.0,<2.0.0",
        "description": f"Custom extension {name}",
        "entrypoint": "__init__.py:activate",
        "permissions": ["hooks:read", "tools:register"],
    }
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (target / "__init__.py").write_text(
        f'"""Starter extension: {name}."""\n\n'
        "from minisweagent.harness.extensions import ExtensionAPI\n"
        "from minisweagent.harness.hooks import HookType\n"
        "from minisweagent.harness.tools import tool\n\n\n"
        "def activate(api: ExtensionAPI) -> None:\n"
        "    @tool(description='Sample ping tool from starter extension')\n"
        "    def starter_ping(message: str) -> str:\n"
        "        return f'pong: {message}'\n\n"
        "    api.register_tool(starter_ping)\n"
        "    api.on(HookType.TASK_START, lambda ev: None, read_only=True)\n",
        encoding="utf-8",
    )
    (target / "test_extension.py").write_text(
        "from pathlib import Path\n"
        "from minisweagent.harness.extensions import ExtensionRuntime\n"
        "from minisweagent.harness.tools import ToolRegistry\n\n\n"
        "def test_extension_loads_and_registers_tool():\n"
        "    reg = ToolRegistry()\n"
        "    rt = ExtensionRuntime(tool_registry=reg)\n"
        "    ext = rt.load_from_path(Path(__file__).parent)\n"
        "    assert ext is not None\n"
        "    assert rt.activate_all() == [ext.manifest.name]\n"
        "    assert reg.get('starter_ping') is not None\n",
        encoding="utf-8",
    )
    _emit_json({"created": str(target), "name": name})


@skill_app.command("list")
def cmd_skill_list(
    cwd: Path | None = typer.Option(None, "--cwd"),
    approve: bool = typer.Option(False, "--approve"),
    extra_dir: list[Path] | None = typer.Option(None, "--dir"),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """List discovered SKILL.md skills and compatibility status."""
    cfg_dir = _resolve_config_dir(config_dir)
    resolved_cwd = (cwd or Path.cwd()).resolve()
    mgr = SkillManager()
    mgr.discover_standard_locations(
        cwd=resolved_cwd,
        user_config_dir=cfg_dir,
        project_trusted=approve,
        extra_dirs=list(extra_dir or []),
    )
    payload = [
        {
            "name": s.name,
            "description": s.description,
            "scope": s.scope,
            "compatible": s.compatible,
            "path": str(s.file_path),
        }
        for s in mgr.skills.values()
    ]
    if json_output:
        _emit_json(payload)
        return
    if not payload:
        console.print("No skills found.")
        return
    for item in payload:
        console.print(f"- {item['name']} [{item['scope']}] compatible={item['compatible']}: {item['description']}")


@skill_app.command("validate")
def cmd_skill_validate(path: Path) -> None:
    """Validate a SKILL.md file or skill directory."""
    target = path / "SKILL.md" if path.is_dir() else path
    skill, diags = load_skill_file(target)
    ok = skill is not None and not any(d.severity == "error" for d in diags)
    _emit_json(
        {
            "valid": ok,
            "name": skill.name if skill else None,
            "compatible": skill.compatible if skill else False,
            "diagnostics": [{"severity": d.severity, "code": d.code, "message": d.message} for d in diags],
        }
    )
    if not ok:
        raise typer.Exit(code=1)


@skill_app.command("inspect")
def cmd_skill_inspect(
    name: str,
    cwd: Path | None = typer.Option(None, "--cwd"),
    approve: bool = typer.Option(False, "--approve"),
    extra_dir: list[Path] | None = typer.Option(None, "--dir"),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
) -> None:
    """Inspect metadata and supporting files for a discovered skill."""
    cfg_dir = _resolve_config_dir(config_dir)
    mgr = SkillManager()
    mgr.discover_standard_locations(
        cwd=(cwd or Path.cwd()).resolve(),
        user_config_dir=cfg_dir,
        project_trusted=approve,
        extra_dirs=list(extra_dir or []),
    )
    activated = mgr.activate(name)
    _emit_json(
        {
            "name": activated.name,
            "description": activated.description,
            "base_dir": str(activated.base_dir),
            "supporting_files": activated.supporting_files,
            "allowed_tools": activated.allowed_tools,
        }
    )


@skill_app.command("activate")
def cmd_skill_activate(
    name: str,
    args: str = typer.Option("", "--args"),
    cwd: Path | None = typer.Option(None, "--cwd"),
    approve: bool = typer.Option(False, "--approve"),
    extra_dir: list[Path] | None = typer.Option(None, "--dir"),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
) -> None:
    """Load and print full instructions for a skill."""
    cfg_dir = _resolve_config_dir(config_dir)
    mgr = SkillManager()
    mgr.discover_standard_locations(
        cwd=(cwd or Path.cwd()).resolve(),
        user_config_dir=cfg_dir,
        project_trusted=approve,
        extra_dirs=list(extra_dir or []),
    )
    activated = mgr.activate(name, args=args)
    typer.echo(activated.instructions)


@skill_app.command("init")
def cmd_skill_init(dest_dir: Path, name: str = typer.Option(..., "--name")) -> None:
    """Create a starter SKILL.md skill directory."""
    target = (dest_dir / name).resolve()
    target.mkdir(parents=True, exist_ok=True)
    (target / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Describe when and how to use {name}.\n---\n\n"
        f"# {name}\n\n1. Step-by-step instructions here.\n",
        encoding="utf-8",
    )
    _emit_json({"created": str(target / "SKILL.md"), "name": name})


def _mcp_file_path(local: bool, cwd: Path, cfg_dir: Path) -> Path:
    return (cwd / ".volt" / "mcp.json") if local else (cfg_dir / "mcp.json")


@mcp_app.command("list")
def cmd_mcp_list(
    cwd: Path | None = typer.Option(None, "--cwd"),
    approve: bool = typer.Option(False, "--approve"),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """List configured user and (trusted) project MCP servers."""
    cfg_dir = _resolve_config_dir(config_dir)
    resolved_cwd = (cwd or Path.cwd()).resolve()
    servers, diags = load_mcp_configs(
        user_file=cfg_dir / "mcp.json",
        project_file=resolved_cwd / ".volt" / "mcp.json",
        project_trusted=approve,
    )
    payload = {
        "servers": [s.model_dump(mode="json") for s in servers],
        "diagnostics": diags,
    }
    if json_output:
        _emit_json(payload)
        return
    if not servers:
        console.print("No MCP servers configured.")
        return
    for s in servers:
        console.print(f"- {s.name} ({s.transport}) exposure={s.exposure} enabled={s.enabled}")


@mcp_app.command("add")
def cmd_mcp_add(
    name: str,
    command: str | None = typer.Option(None, "--command"),
    arg: list[str] | None = typer.Option(None, "--arg"),
    url: str | None = typer.Option(None, "--url"),
    exposure: str = typer.Option("direct", "--exposure"),
    local: bool = typer.Option(False, "--local"),
    cwd: Path | None = typer.Option(None, "--cwd"),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
) -> None:
    """Register an MCP server in user or project mcp.json."""
    cfg_dir = _resolve_config_dir(config_dir)
    resolved_cwd = (cwd or Path.cwd()).resolve()
    entry: dict[str, Any] = {"exposure": exposure}
    if command:
        entry["command"] = command
        entry["args"] = list(arg or [])
    if url:
        entry["url"] = url
    MCPServerConfig(name=name, source_scope="project" if local else "user", **entry)

    target_file = _mcp_file_path(local, resolved_cwd, cfg_dir)
    doc = json.loads(target_file.read_text(encoding="utf-8")) if target_file.is_file() else {"mcpServers": {}}
    doc.setdefault("mcpServers", {})[name] = entry
    target_file.parent.mkdir(parents=True, exist_ok=True)
    target_file.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    _emit_json({"added": name, "file": str(target_file)})


@mcp_app.command("remove")
def cmd_mcp_remove(
    name: str,
    local: bool = typer.Option(False, "--local"),
    cwd: Path | None = typer.Option(None, "--cwd"),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
) -> None:
    """Remove a configured MCP server."""
    cfg_dir = _resolve_config_dir(config_dir)
    target_file = _mcp_file_path(local, (cwd or Path.cwd()).resolve(), cfg_dir)
    if not target_file.is_file():
        raise typer.BadParameter(f"MCP config file not found: '{target_file}'")
    doc = json.loads(target_file.read_text(encoding="utf-8"))
    removed = doc.get("mcpServers", {}).pop(name, None)
    if removed is None:
        raise typer.BadParameter(f"MCP server '{name}' not found in '{target_file}'")
    target_file.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    _emit_json({"removed": name, "file": str(target_file)})


@mcp_app.command("inspect")
def cmd_mcp_inspect(
    name: str,
    cwd: Path | None = typer.Option(None, "--cwd"),
    approve: bool = typer.Option(False, "--approve"),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
) -> None:
    """Show configuration for one MCP server."""
    cfg_dir = _resolve_config_dir(config_dir)
    servers, _ = load_mcp_configs(
        user_file=cfg_dir / "mcp.json",
        project_file=(cwd or Path.cwd()).resolve() / ".volt" / "mcp.json",
        project_trusted=approve,
    )
    match = next((s for s in servers if s.name == name), None)
    if match is None:
        raise typer.BadParameter(f"MCP server '{name}' not found.")
    _emit_json(match.model_dump(mode="json"))


@mcp_app.command("test")
def cmd_mcp_test(
    name: str,
    cwd: Path | None = typer.Option(None, "--cwd"),
    approve: bool = typer.Option(False, "--approve"),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
) -> None:
    """Connect to an MCP server, validate discovered tools, and disconnect cleanly."""
    cfg_dir = _resolve_config_dir(config_dir)
    servers, _ = load_mcp_configs(
        user_file=cfg_dir / "mcp.json",
        project_file=(cwd or Path.cwd()).resolve() / ".volt" / "mcp.json",
        project_trusted=approve,
    )
    match = next((s for s in servers if s.name == name), None)
    if match is None:
        raise typer.BadParameter(f"MCP server '{name}' not found.")
    client = MCPClient(match)
    try:
        tools = client.connect()
        _emit_json(
            {
                "server": name,
                "connected": True,
                "protocol_version": client.protocol_version,
                "tool_count": len(tools),
                "tools": [t.name for t in tools],
            }
        )
    finally:
        client.close()


@app.command("doctor")
def cmd_doctor(
    cwd: Path | None = typer.Option(None, "--cwd"),
    config_dir: Path | None = typer.Option(None, "--config-dir", hidden=True),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Run diagnostics on configuration, trust, extensions, skills, MCP, backends, and redaction."""
    if json_output:
        _silence_logs_for_json()
    cfg_dir = _resolve_config_dir(config_dir)
    resolved_cwd = (cwd or Path.cwd()).resolve()
    trust_mgr = ProjectTrustManager(trust_file=cfg_dir / "trust.json")
    trust = trust_mgr.resolve_trust(resolved_cwd, interactive=False)

    ext_rt = ExtensionRuntime(disabled_extensions=set(_load_ext_state(cfg_dir)["disabled"]))
    ext_rt.discover(
        user_dir=cfg_dir / "extensions",
        project_dir=resolved_cwd / ".volt" / "extensions",
        project_trusted=trust.trusted,
        discover_entry_points=True,
    )
    skill_mgr = SkillManager()
    skill_mgr.discover_standard_locations(cwd=resolved_cwd, user_config_dir=cfg_dir, project_trusted=trust.trusted)
    mcp_servers, mcp_diags = load_mcp_configs(
        user_file=cfg_dir / "mcp.json",
        project_file=resolved_cwd / ".volt" / "mcp.json",
        project_trusted=trust.trusted,
    )
    adapter_reg = AdapterRegistry()
    adapter_diags = adapter_reg.discover_entry_points()

    backends_status = {
        "sandboxed_local": get_backend("sandboxed_local", {"cwd": str(resolved_cwd)}).healthcheck(),
        "docker_hardened": {"ok": shutil.which("docker") is not None},
        "kubernetes": {"ok": shutil.which("kubectl") is not None},
        "modal": get_backend("modal", {"auto_start": False}).healthcheck(),
        "ci_runner": get_backend("ci_runner", {"cwd": str(resolved_cwd)}).healthcheck(),
    }

    redactor = SecretRedactor(redact_env_values=False)
    sample_scrubbed = redactor.redact("sk-proj-1234567890abcdefghijklmnop")
    redaction_ok = not redactor.contains_secret(sample_scrubbed)

    report = {
        "python_version": sys.version.split()[0],
        "volt_version": __version__,
        "mini_swe_agent_version": __version__,
        "litellm_version": importlib.metadata.version("litellm"),
        "config_dir": str(cfg_dir),
        "project_trust": {
            "cwd": str(resolved_cwd),
            "trusted": trust.trusted,
            "source": trust.source,
            "protected_resources": [str(p) for p in trust.protected_resources],
        },
        "extensions": {
            "discovered": len(ext_rt.extensions),
            "diagnostics": [vars(d) for d in ext_rt.diagnostics],
        },
        "skills": {
            "discovered": len(skill_mgr.skills),
            "diagnostics": [{"path": str(d.path), "code": d.code, "message": d.message} for d in skill_mgr.diagnostics],
        },
        "mcp": {"configured_servers": len(mcp_servers), "diagnostics": mcp_diags},
        "adapters": {
            "ecosystem": len(adapter_reg.list_ecosystem_adapters()),
            "tool": len(adapter_reg.list_tool_adapters()),
            "diagnostics": [vars(d) for d in adapter_diags],
        },
        "backends": backends_status,
        "secret_redaction_self_test": redaction_ok,
    }
    if json_output:
        _emit_json(report)
        return
    console.print("[bold yellow]volt doctor[/bold yellow]")
    console.print(json.dumps(report, indent=2))


@bench_app.command("verify-baseline")
def cmd_bench_verify_baseline(
    output: Path | None = typer.Option(None, "-o", "--output", help="Write full AblationReport JSON here."),
    attempts: int = typer.Option(1, "--attempts", help="Attempts per task."),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Run deterministic baseline parity and extension overhead verification across local tasks."""
    if json_output:
        _silence_logs_for_json()
    tasks = LocalVerificationSuite.default_tasks()
    fixes = {
        "fix-math-clamp": (
            "python3 -c \"p='calc.py'; t=open(p).read().replace('if x > high:\\n        return low', "
            "'if x > high:\\n        return high'); open(p,'w').write(t)\""
        ),
        "fix-slugify-hyphens": (
            "python3 -c \"import pathlib; pathlib.Path('slug.py').write_text("
            "'import re\\ndef slugify(text: str) -> str:\\n    return re.sub(r\\x27\\\\s+\\x27, \\x27-\\x27, text.strip().lower())\\n')\""
        ),
        "fix-dedupe-order": (
            "python3 -c \"import pathlib; pathlib.Path('lists.py').write_text("
            "'def dedupe(items: list[int]) -> list[int]:\\n    return list(dict.fromkeys(items))\\n')\""
        ),
    }

    def model_factory(_variant: AblationVariant, task: BenchmarkTask, _attempt: int) -> Any:
        outputs = [
            make_toolcall_output(
                "fix",
                [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": '{"command": "fix"}'}}],
                [{"tool_name": "bash", "command": fixes[task.task_id], "tool_call_id": "c1"}],
            ),
            make_toolcall_output(
                "submit",
                [{"id": "c2", "type": "function", "function": {"name": "bash", "arguments": '{"command": "sub"}'}}],
                [
                    {
                        "tool_name": "bash",
                        "command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho ok",
                        "tool_call_id": "c2",
                    }
                ],
            ),
        ]
        for out in outputs:
            out["extra"]["usage"] = {"input_tokens": 100, "output_tokens": 30, "total_tokens": 130}
        return DeterministicToolcallModel(outputs=outputs)

    telemetry_manifest = ExtensionManifest(name="baseline-telemetry")
    variants = [
        AblationVariant(name="upstream_default", kind="upstream_default"),
        AblationVariant(name="harness_minimal", kind="harness", profile="minimal"),
        AblationVariant(name="harness_developer", kind="harness", profile="developer"),
        AblationVariant(
            name="harness_developer_ext",
            kind="harness",
            profile="developer",
            extension_specs=[
                (
                    telemetry_manifest.model_copy(update={"permissions": {"hooks:read"}}),
                    lambda api: api.on(HookType.TOOL_CALL, lambda _ev: None, read_only=True),
                )
            ],
        ),
    ]
    runner = AblationRunner(
        tasks=tasks,
        variants=variants,
        model_factory=model_factory,
        baseline_variant="upstream_default",
        n_attempts=attempts,
    )
    report = runner.run()
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(report.model_dump_json(indent=2), encoding="utf-8")

    if json_output:
        _emit_json(report.model_dump(mode="json"))
        return

    table = Table(title=f"Baseline & Overhead Verification ({report.experiment_id})")
    table.add_column("Variant")
    table.add_column("Trials")
    table.add_column("Success")
    table.add_column("95% CI")
    table.add_column("Mean Ext Overhead (ms)")
    table.add_column("Prompt Token Delta")
    for agg in report.aggregates.values():
        table.add_row(
            agg.variant_name,
            str(agg.n_trials),
            f"{agg.task_success_rate:.1%}",
            f"[{agg.success_ci_95[0]:.1%}, {agg.success_ci_95[1]:.1%}]",
            f"{agg.mean_extension_overhead_ms:.3f}",
            f"{agg.extension_prompt_token_overhead:+.1f}",
        )
    console.print(table)


@bench_app.command("ablate")
def cmd_bench_ablate(
    spec_path: Path,
    output_dir: Path = typer.Option(Path("ablation_results"), "-o", "--output"),
) -> None:
    """Execute a YAML-defined ablation experiment specification."""
    raw = yaml.safe_load(spec_path.read_text(encoding="utf-8"))
    tasks = [BenchmarkTask(**t) for t in raw.get("tasks", [])] or LocalVerificationSuite.default_tasks()
    variants = [AblationVariant(**v) for v in raw.get("variants", [])]
    model_outputs = raw.get("deterministic_outputs")

    def model_factory(_v: AblationVariant, _t: BenchmarkTask, _a: int) -> Any:
        if model_outputs:
            return DeterministicToolcallModel(outputs=model_outputs)
        raise ValueError("Ablation spec requires 'deterministic_outputs' or SDK runner.")

    runner = AblationRunner(
        tasks=tasks,
        variants=variants,
        model_factory=model_factory,
        baseline_variant=raw.get("baseline_variant"),
        n_attempts=int(raw.get("n_attempts", 1)),
        seed=int(raw.get("seed", 42)),
    )
    report = runner.run(output_dir=output_dir)
    _emit_json({"experiment_id": report.experiment_id, "output_dir": str(output_dir.resolve())})


@bench_app.command("scan")
def cmd_bench_scan(
    trajectory_path: Path,
    protected_path: list[str] | None = typer.Option(None, "--protected-path"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Scan a .traj.json or ATIF trajectory for integrity violations."""
    if json_output:
        _silence_logs_for_json()
    data = json.loads(trajectory_path.read_text(encoding="utf-8"))
    messages = data.get("messages", [])
    if not messages and "steps" in data:
        messages = [
            {"role": s.get("source", ""), "content": s.get("message", ""), "extra": {"actions": s.get("tool_calls", [])}}
            for s in data["steps"]
        ]
    scanner = TrajectoryIntegrityScanner(protected_paths=list(protected_path or []))
    flags = [f.model_dump(mode="json") for f in scanner.scan_messages(messages)]
    if json_output:
        _emit_json({"path": str(trajectory_path), "flag_count": len(flags), "flags": flags})
        return
    console.print(f"Scanned '{trajectory_path}': {len(flags)} flag(s)")


@bench_app.command("report")
def cmd_bench_report(results_json: Path) -> None:
    """Render statistical summary table from an AblationReport results.json file."""
    report = AblationReport(**json.loads(results_json.read_text(encoding="utf-8")))
    for name, agg in report.aggregates.items():
        console.print(
            f"{name}: {agg.task_success_rate:.1%} [{agg.success_ci_95[0]:.1%}, {agg.success_ci_95[1]:.1%}] "
            f"pass@k={agg.pass_at_k:.1%} pass^k={agg.pass_hat_k:.1%} "
            f"ext_ms={agg.mean_extension_overhead_ms:.3f}"
        )


@adapt_app.command("list")
def cmd_adapt_list(
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """List built-in and installed entry-point ecosystem/tool adapters."""
    if json_output:
        _silence_logs_for_json()
    reg = AdapterRegistry()
    diags = reg.discover_entry_points()
    payload = {
        "ecosystem_adapters": [
            {"name": a.name, "priority": int(a.priority), "description": a.description}
            for a in reg.list_ecosystem_adapters()
        ],
        "tool_adapters": [
            {"name": a.name, "description": a.description}
            for a in reg.list_tool_adapters()
        ],
        "diagnostics": [vars(d) for d in diags],
    }
    if json_output:
        _emit_json(payload)
        return
    table = Table(title="Volt Adapters")
    table.add_column("Kind")
    table.add_column("Name")
    table.add_column("Priority")
    table.add_column("Description")
    for item in payload["ecosystem_adapters"]:
        table.add_row("ecosystem", str(item["name"]), str(item["priority"]), str(item["description"]))
    for item in payload["tool_adapters"]:
        table.add_row("tool", str(item["name"]), "-", str(item["description"]))
    console.print(table)


@adapt_app.command("inspect")
def cmd_adapt_inspect(
    source: Path,
    adapter: str | None = typer.Option(None, "--adapter", help="Force a specific ecosystem adapter name."),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Detect matching adapters and preview conversion without writing files."""
    if json_output:
        _silence_logs_for_json()
    reg = AdapterRegistry()
    ep_diags = reg.discover_entry_points()
    resolved = source.resolve()
    matched = [a.name for a in reg.detect(resolved)]
    try:
        bundle = reg.convert(resolved, adapter=adapter)
    except KeyError as exc:
        raise typer.BadParameter(str(exc)) from exc
    payload = {
        "detected_adapters": matched,
        "bundle": bundle.summary(),
        "entrypoint_diagnostics": [vars(d) for d in ep_diags],
    }
    has_error = bundle.source_format == "unknown" or any(d.severity == "error" for d in bundle.diagnostics)
    if json_output:
        _emit_json(payload)
    else:
        console.print(f"Detected: {', '.join(matched) or '(none)'}")
        console.print(json.dumps(bundle.summary(), indent=2))
    if has_error:
        raise typer.Exit(code=1)


@adapt_app.command("convert")
def cmd_adapt_convert(
    source: Path,
    to: Path | None = typer.Option(None, "--to", help="Destination project directory (defaults to current working directory)."),
    adapter: str | None = typer.Option(None, "--adapter", help="Force a specific ecosystem adapter name."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview files to write without modifying disk."),
    overwrite: bool = typer.Option(False, "--overwrite", help="Overwrite existing converted files."),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Convert an external plugin/skill/config directory or file into .volt/ artifacts."""
    if json_output:
        _silence_logs_for_json()
    reg = AdapterRegistry()
    ep_diags = reg.discover_entry_points()
    resolved_src = source.resolve()
    try:
        bundle = reg.convert(resolved_src, adapter=adapter)
    except KeyError as exc:
        raise typer.BadParameter(str(exc)) from exc

    no_match = bundle.source_format == "unknown"
    report = reg.materialize(bundle, (to or Path.cwd()).resolve(), dry_run=dry_run, overwrite=overwrite) if not no_match else None
    payload = {
        "bundle": bundle.summary(),
        "materialize": (
            {
                "dest": str(report.dest),
                "dry_run": report.dry_run,
                "written": report.written,
                "skipped": report.skipped,
                "warnings": report.warnings,
            }
            if report is not None
            else None
        ),
        "entrypoint_diagnostics": [vars(d) for d in ep_diags],
    }
    if json_output:
        _emit_json(payload)
    else:
        if report is not None:
            console.print(
                f"Converted via '{bundle.source_format}' -> {report.dest} "
                f"(written={len(report.written)}, skipped={len(report.skipped)}, dry_run={report.dry_run})"
            )
        for diag in bundle.diagnostics:
            console.print(f"[{diag.severity}] {diag.code}: {diag.message}")
    if no_match:
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
