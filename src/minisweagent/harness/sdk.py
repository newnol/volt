"""Ergonomic Python SDK (create_session / HarnessSession / run_task) composing all harness layers."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from minisweagent import global_config_dir
from minisweagent.harness.adapters import adapt_tool
from minisweagent.harness.backends import get_backend
from minisweagent.harness.builtin_tools import register_builtin_tools
from minisweagent.harness.context import (
    ContextPipeline,
    RepoContextProvider,
    SkillCatalogProvider,
)
from minisweagent.harness.core import HarnessAgent, HarnessAgentConfig
from minisweagent.harness.extensions import ExtensionManifest, ExtensionRuntime
from minisweagent.harness.hooks import HookBus, HookType
from minisweagent.harness.mcp.config import MCPServerConfig
from minisweagent.harness.mcp.extension import MCPManager, create_mcp_extension
from minisweagent.harness.models import HarnessModel
from minisweagent.harness.profiles import ProfileConfig, ProfileName, get_profile
from minisweagent.harness.security import ProjectTrustManager, SecretRedactor, TrustDecision
from minisweagent.harness.sessions import SessionEntry, SessionManager
from minisweagent.harness.skills import ActivatedSkill, SkillManager
from minisweagent.harness.tools import ToolExecutor, ToolPermission, ToolRegistry, ToolSpec
from minisweagent.harness.types import CancelToken
from minisweagent.models import get_model


class HarnessSession:
    """High-level controllable agent session matching Pi's SDK philosophy."""

    def __init__(
        self,
        *,
        profile: ProfileConfig,
        agent: HarnessAgent,
        model: Any,
        backend: Any,
        cwd: Path,
        hook_bus: HookBus | None = None,
        extension_runtime: ExtensionRuntime | None = None,
        skill_manager: SkillManager | None = None,
        tool_registry: ToolRegistry | None = None,
        tool_executor: ToolExecutor | None = None,
        context_pipeline: ContextPipeline | None = None,
        session_manager: SessionManager | None = None,
        mcp_manager: MCPManager | None = None,
        trust_decision: TrustDecision | None = None,
        redactor: SecretRedactor | None = None,
        cancel_token: CancelToken | None = None,
    ) -> None:
        self.profile = profile
        self.agent = agent
        self.model = model
        self.backend = backend
        self.cwd = cwd
        self.hook_bus = hook_bus
        self.extension_runtime = extension_runtime
        self.skill_manager = skill_manager
        self.tool_registry = tool_registry
        self.tool_executor = tool_executor
        self.context_pipeline = context_pipeline
        self.session_manager = session_manager
        self.mcp_manager = mcp_manager
        self.trust_decision = trust_decision
        self.redactor = redactor or SecretRedactor()
        self.cancel_token = cancel_token or agent.cancel_token
        self._started = False
        self._closed = False

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        if self.hook_bus is not None:
            sid = self.session_manager.header.id if self.session_manager is not None else ""
            self.hook_bus.dispatch(
                HookType.SESSION_INIT,
                {"session_id": sid, "cwd": str(self.cwd), "reason": "startup"},
                agent=self.agent,
                session=self.session_manager,
                cwd=self.cwd,
            )

    def subscribe(
        self,
        listener: Callable[[Any], Any],
        *,
        hook_types: list[HookType | str] | None = None,
    ) -> HookBus:
        if self.hook_bus is None:
            self.hook_bus = HookBus()
            self.agent.hook_bus = self.hook_bus
        targets = hook_types or [
            HookType.TASK_START,
            HookType.MODEL_REQUEST,
            HookType.MODEL_RESPONSE,
            HookType.MODEL_STREAM_DELTA,
            HookType.TOOL_CALL,
            HookType.TOOL_RESULT,
            HookType.ERROR,
            HookType.TASK_END,
        ]
        for ht in targets:
            self.hook_bus.register(ht, listener, extension_id="sdk_subscriber", read_only=True)
        return self.hook_bus

    def activate_skill(self, name: str, args: str = "") -> ActivatedSkill:
        if self.skill_manager is None:
            raise RuntimeError("Skills are disabled in the active profile.")
        return self.skill_manager.activate(name, args=args)

    def _expand_skill_command(self, task: str) -> str:
        stripped = task.strip()
        if not stripped.startswith("/skill:") or self.skill_manager is None:
            return task
        body = stripped[len("/skill:") :]
        parts = body.split(None, 1)
        skill_name = parts[0]
        skill_args = parts[1] if len(parts) > 1 else ""
        activated = self.skill_manager.activate(skill_name, args=skill_args)
        return (
            f'<activated_skill name="{activated.name}" base_dir="{activated.base_dir}">\n'
            f"{activated.instructions}\n</activated_skill>\n\n"
            f"User request: {skill_args or f'Execute skill {activated.name}'}"
        )

    def run(self, task: str, **kwargs: Any) -> dict[str, Any]:
        self.start()
        expanded_task = self._expand_skill_command(task)
        return self.agent.run(expanded_task, **kwargs)

    def checkpoint(self, label: str, metadata: dict[str, Any] | None = None) -> SessionEntry:
        if self.session_manager is None:
            raise RuntimeError("Sessions are disabled in the active profile.")
        return self.session_manager.checkpoint(label, metadata=metadata)

    def fork(self, from_entry_id: str | None = None, *, sessions_dir: Path | None = None) -> SessionManager:
        if self.session_manager is None:
            raise RuntimeError("Sessions are disabled in the active profile.")
        return self.session_manager.fork(from_entry_id=from_entry_id, sessions_dir=sessions_dir)

    def export_trajectory(self, output_format: str = "mini-swe-agent-1.1", *, redact: bool = True) -> dict[str, Any]:
        if self.session_manager is not None:
            fmt = "atif" if output_format == "atif" else "mini-swe-agent-1.1"
            return self.session_manager.export_trajectory(
                output_format=fmt,
                redact=redact,
                agent_info={
                    "exit_status": (
                        self.agent.messages[-1].get("extra", {}).get("exit_status", "")
                        if self.agent.messages
                        else ""
                    ),
                    "cost_usd": self.agent.cost,
                    "model_calls": self.agent.n_calls,
                },
            )
        data = self.agent.serialize()
        return self.redactor.redact(data) if redact else data

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        sid = self.session_manager.header.id if self.session_manager is not None else ""
        if self.extension_runtime is not None:
            self.extension_runtime.shutdown_all(session_id=sid, cwd=self.cwd)
        elif self.hook_bus is not None and self._started:
            self.hook_bus.dispatch(
                HookType.SESSION_SHUTDOWN,
                {"session_id": sid, "cwd": str(self.cwd), "reason": "quit"},
                cwd=self.cwd,
            )
        if self.mcp_manager is not None:
            self.mcp_manager.close_all()
        if hasattr(self.backend, "cleanup"):
            self.backend.cleanup()

    def __enter__(self) -> HarnessSession:
        self.start()
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


def _load_disabled_extensions(config_dir: Path) -> set[str]:
    state_file = config_dir / "extensions_state.json"
    if not state_file.is_file():
        return set()
    try:
        import json

        data = json.loads(state_file.read_text(encoding="utf-8"))
        return set(data.get("disabled", []))
    except Exception:
        return set()


def create_session(
    *,
    profile: ProfileName = "developer",
    cwd: Path | str | None = None,
    model: Any | str | None = None,
    model_config: dict[str, Any] | None = None,
    backend: Any | str | None = None,
    backend_config: dict[str, Any] | None = None,
    extensions: list[Path | tuple[ExtensionManifest, Callable[..., Any]]] | None = None,
    disabled_extensions: set[str] | None = None,
    extension_configs: dict[str, dict[str, Any]] | None = None,
    skills_dirs: list[Path] | None = None,
    tools: list[Any] | None = None,
    allowed_tools: list[str] | set[str] | None = None,
    mcp_servers: list[MCPServerConfig | dict[str, Any]] | None = None,
    sessions_dir: Path | None = None,
    resume_session: str | Path | None = None,
    parent_session_id: str | None = None,
    parent_cancel_token: CancelToken | None = None,
    approve_project: bool | None = None,
    bash_only: bool | None = None,
    headless: bool | None = None,
    yolo: bool | None = None,
    approval_callback: Callable[[ToolSpec, dict[str, Any]], bool] | None = None,
    config_overrides: dict[str, Any] | None = None,
    user_config_dir: Path | None = None,
) -> HarnessSession:
    """Create a fully wired HarnessSession composed from the selected operating profile."""
    resolved_cwd = Path(cwd or Path.cwd()).resolve()
    cfg_dir = (user_config_dir or global_config_dir).resolve()
    redactor = SecretRedactor()

    profile_overrides: dict[str, Any] = {}
    if bash_only is not None:
        profile_overrides["bash_only"] = bash_only
    if headless is not None:
        profile_overrides["headless"] = headless
    if yolo is True:
        profile_overrides["confirmation_mode"] = "yolo"
    active_profile = get_profile(profile, **profile_overrides)

    trust_mgr = ProjectTrustManager(trust_file=cfg_dir / "trust.json")
    trust_decision = trust_mgr.resolve_trust(
        resolved_cwd,
        explicit_approve=approve_project,
        default_policy=active_profile.project_trust_default,
        interactive=not active_profile.headless,
    )

    # 1. Execution backend
    if backend is not None and not isinstance(backend, str):
        resolved_backend = backend
    else:
        be_spec = backend if isinstance(backend, str) else active_profile.backend
        be_cfg = {"cwd": str(resolved_cwd), **(backend_config or {})}
        resolved_backend = get_backend(be_spec, be_cfg)

    # 2. Optional HookBus, Tools, Skills, Extensions, MCP, Context, Sessions
    has_custom_ext = bool(extensions)
    has_custom_tools = bool(tools)
    has_custom_skills = bool(skills_dirs)
    has_custom_mcp = bool(mcp_servers)

    hook_bus: HookBus | None = (
        HookBus() if (active_profile.enable_extensions or has_custom_ext or has_custom_mcp) else None
    )

    skill_mgr: SkillManager | None = None
    if active_profile.enable_skills or has_custom_skills:
        skill_mgr = SkillManager()
        skill_mgr.discover_standard_locations(
            cwd=resolved_cwd,
            user_config_dir=cfg_dir,
            project_trusted=trust_decision.trusted,
            extra_dirs=skills_dirs,
        )

    tool_registry: ToolRegistry | None = None
    tool_executor: ToolExecutor | None = None
    confirm_bash = active_profile.confirmation_mode == "confirm"
    if not active_profile.bash_only or has_custom_tools or has_custom_mcp or confirm_bash:
        tool_registry = ToolRegistry(bash_only=active_profile.bash_only)
        register_builtin_tools(tool_registry, workspace_root=resolved_cwd, skill_manager=skill_mgr)
        for custom_tool in tools or []:
            tool_registry.register(adapt_tool(custom_tool), replace=True)

        def _default_confirm(spec: ToolSpec, args: dict[str, Any]) -> bool:
            if active_profile.confirmation_mode == "yolo":
                return True
            if spec.permission != ToolPermission.DENY and approval_callback is not None:
                return approval_callback(spec, args)
            return False

        permission_overrides: dict[str, ToolPermission] = {}
        if confirm_bash:
            permission_overrides["bash"] = ToolPermission.CONFIRM
        elif active_profile.confirmation_mode == "yolo":
            permission_overrides = {t.name: ToolPermission.ALLOW for t in tool_registry.list_tools()}
        tool_executor = ToolExecutor(
            tool_registry,
            approval_callback=_default_confirm,
            non_interactive=(active_profile.headless and active_profile.confirmation_mode == "strict_allowlist"),
            permission_overrides=permission_overrides,
        )

    ext_runtime: ExtensionRuntime | None = None
    mcp_manager: MCPManager | None = None
    if active_profile.enable_extensions or has_custom_ext or has_custom_mcp:
        disabled = _load_disabled_extensions(cfg_dir) | set(disabled_extensions or set())
        ext_runtime = ExtensionRuntime(
            hook_bus=hook_bus,
            tool_registry=tool_registry,
            extension_configs=extension_configs,
            disabled_extensions=disabled,
        )
        explicit_paths = [item for item in (extensions or []) if isinstance(item, Path)]
        ext_runtime.discover(
            user_dir=cfg_dir / "extensions" if active_profile.enable_extensions else None,
            project_dir=resolved_cwd / ".volt" / "extensions" if active_profile.enable_extensions else None,
            project_trusted=trust_decision.trusted,
            explicit_paths=explicit_paths,
            discover_entry_points=active_profile.enable_extensions,
        )
        for item in extensions or []:
            if isinstance(item, tuple):
                ext_runtime.register_inline(item[0], item[1])

        if active_profile.enable_mcp or has_custom_mcp:
            manifest, factory = create_mcp_extension(
                tool_registry=tool_registry,
                servers=mcp_servers,
                user_mcp_file=cfg_dir / "mcp.json" if active_profile.enable_mcp else None,
                project_mcp_file=resolved_cwd / ".volt" / "mcp.json" if active_profile.enable_mcp else None,
                project_trusted=trust_decision.trusted,
            )
            ext_runtime.register_inline(manifest, factory)

        ext_runtime.activate_all()

    if allowed_tools is not None and tool_registry is not None:
        allowed = set(allowed_tools)
        for existing in list(tool_registry.list_tools()):
            if existing.name not in allowed:
                tool_registry.unregister(existing.name)

    context_pipeline: ContextPipeline | None = None
    if active_profile.enable_context_pipeline:
        providers: list[Any] = [RepoContextProvider(resolved_cwd)]
        if skill_mgr is not None:
            providers.append(SkillCatalogProvider(skill_mgr))
        if ext_runtime is not None:
            for _, custom_provider in ext_runtime.context_providers:
                providers.append(custom_provider)
        context_pipeline = ContextPipeline(providers=providers, hook_bus=hook_bus)

    session_mgr: SessionManager | None = None
    if active_profile.enable_sessions or resume_session is not None:
        s_dir = (sessions_dir or (cfg_dir / "sessions")).resolve()
        if resume_session is not None:
            session_mgr = SessionManager.resume(resume_session, sessions_dir=s_dir, redactor=redactor)
        else:
            session_mgr = SessionManager.create(
                s_dir,
                cwd=resolved_cwd,
                profile=active_profile.name,
                parent_session=parent_session_id,
                config_snapshot={
                    "profile": active_profile.model_dump(mode="json"),
                    "model_config": model_config or {},
                },
                redactor=redactor,
                persist=True,
            )

    # 3. Model resolution
    m_cfg = dict(model_config or {})
    if model is not None and not isinstance(model, str):
        resolved_model = model
        if hasattr(resolved_model, "tool_registry") and tool_registry is not None:
            resolved_model.tool_registry = tool_registry
        if hasattr(resolved_model, "hook_bus") and hook_bus is not None:
            resolved_model.hook_bus = hook_bus
    else:
        model_name = model if isinstance(model, str) else m_cfg.pop("model_name", None) or os.getenv("MSWEA_MODEL_NAME")
        if not model_name:
            raise ValueError("No model specified. Pass `model=...`, `model_config={'model_name': ...}`, or set MSWEA_MODEL_NAME.")
        model_cls = m_cfg.pop("model_class", "")
        if not model_cls or model_cls == "harness":
            resolved_model = HarnessModel(
                model_name=model_name,
                tool_registry=tool_registry,
                hook_bus=hook_bus,
                **m_cfg,
            )
        else:
            resolved_model = get_model(model_name, {**m_cfg, "model_class": model_cls})

    # 4. Agent Core
    agent_cfg = dict((config_overrides or {}).get("agent", {}))
    agent_cfg.setdefault("redact_trajectories", active_profile.redact_trajectories)
    valid_fields = set(HarnessAgentConfig.model_fields)
    filtered_agent_cfg = {k: v for k, v in agent_cfg.items() if k in valid_fields}

    cancel_token = parent_cancel_token.create_child() if parent_cancel_token is not None else CancelToken()
    agent = HarnessAgent(
        model=resolved_model,
        env=resolved_backend,
        hook_bus=hook_bus,
        tool_executor=tool_executor,
        context_pipeline=context_pipeline,
        session_manager=session_mgr,
        cancel_token=cancel_token,
        secret_redactor=redactor,
        **filtered_agent_cfg,
    )

    return HarnessSession(
        profile=active_profile,
        agent=agent,
        model=resolved_model,
        backend=resolved_backend,
        cwd=resolved_cwd,
        hook_bus=hook_bus,
        extension_runtime=ext_runtime,
        skill_manager=skill_mgr,
        tool_registry=tool_registry,
        tool_executor=tool_executor,
        context_pipeline=context_pipeline,
        session_manager=session_mgr,
        mcp_manager=mcp_manager,
        trust_decision=trust_decision,
        redactor=redactor,
        cancel_token=cancel_token,
    )


def run_task(task: str, **kwargs: Any) -> dict[str, Any]:
    """Convenience one-shot helper creating, running, and closing a HarnessSession."""
    with create_session(**kwargs) as session:
        return session.run(task)
