# Python SDK Reference

The top-level `volt` package (`src/volt/__init__.py`) re-exports the high-level session API and all harness building blocks.

## Quickstart (`create_session` & `run_task`)

```python
from volt import create_session, run_task

# One-shot task run (creates, runs, and closes a session)
result = run_task(
    "Fix failing unit test in calc.py",
    profile="developer",
    model="gpt-4o",
    cwd=".",
    headless=True,
    yolo=True,
)
print(result["exit_status"], result["submission"])
```

Using `HarnessSession` as a context manager for multi-turn workflows, event subscription, checkpoints, forks, and redacted trajectory exports:

```python
from volt import HookType, create_session

with create_session(profile="developer", cwd=".") as session:
    session.subscribe(
        lambda event: print(event.action),
        hook_types=[HookType.TOOL_CALL],
    )
    session.activate_skill("systematic-debugging", args="focus on parser.py")
    outcome = session.run("Investigate edge case in parser.py")
    ckpt = session.checkpoint("after-fix")
    trajectory = session.export_trajectory(
        output_format="mini-swe-agent-1.1",
        redact=True,
    )
```

## `create_session(...)` Signature

Defined in [`src/minisweagent/harness/sdk.py`](https://github.com/newnol/volt/blob/main/src/minisweagent/harness/sdk.py):

```python
create_session(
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
    tools: list[ToolSpec] | None = None,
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
) -> HarnessSession
```

- `extensions`: Accepts paths on disk or inline `(ExtensionManifest, activate_fn)` tuples.
- `allowed_tools`: Optional whitelist restricting tools registered in `ToolRegistry` (used cleanly by extensions like `subagents` to isolate read-only roles).
- `parent_session_id` / `parent_cancel_token`: Links a child session header and one-way `CancelToken.create_child()` cancellation without coupling core to orchestration logic.
- `approve_project`: Set `True` to allow project-local `.volt/` resources in trusted directories, `False` to block them, or `None` to apply the profile default via `ProjectTrustManager`.
- `backend`: String spec (`"sandboxed_local"`, `"docker_hardened"`, `"modal"`, `"kubernetes"`, `"ci_runner"`, or upstream names like `"local"`, `"docker"`) or an already-instantiated backend object.
- `model`: Model ID string, upstream `Model` instance, or `HarnessModel`.

## `HarnessSession` Methods

- `start()`: Dispatches `HookType.SESSION_INIT` idempotently.
- `subscribe(listener, *, hook_types=None)`: Registers an observer on `HookBus` (defaults to core lifecycle events when `hook_types` is omitted).
- `activate_skill(name, args="")`: Lazily loads full `SKILL.md` instructions via `SkillManager` and appends a `SessionEntry` if sessions are enabled.
- `run(task, **kwargs)`: Starts the session if needed and invokes `HarnessAgent.run(task, **kwargs)`.
- `checkpoint(label, metadata=None)`: Records a named `checkpoint` entry in the JSONL session tree.
- `fork(from_entry_id=None, *, sessions_dir=None)`: Branches a new `SessionManager` from the current leaf or specified `entry_id`.
- `export_trajectory(output_format="mini-swe-agent-1.1", *, redact=True)`: Exports `"mini-swe-agent-1.1"` or `"atif"` format, applying `SecretRedactor` when `redact=True`.
- `close()`: Emits `HookType.SESSION_SHUTDOWN`, shuts down `ExtensionRuntime`, closes `MCPManager` clients, and invokes `backend.cleanup()`.

## Direct Composition Primitives (`volt.__all__`)

For custom harnesses or benchmark runners, compose components directly:

- **Agent Core**: `HarnessAgent`, `HarnessAgentConfig`, `ExecutionPhase`, `CancelToken`, `ResourceLimits`, `RunMetrics`, `TokenUsage`
- **Extensions & Hooks**: `ExtensionRuntime`, `ExtensionManifest`, `ExtensionAPI`, `Permission`, `HookBus`, `HookContext`, `HookType`, `ToolDecision`
- **Tools & Skills**: `ToolRegistry`, `ToolExecutor`, `ToolSpec`, `ToolPermission`, `@tool`, `SkillManager`
- **Context & Sessions**: `ContextPipeline`, `RepoContextProvider`, `SkillCatalogProvider`, `ContextCompressor`, `ContextBudgeter`, `SessionManager`
- **Models**: `HarnessModel`, `HarnessModelConfig`, `ModelCapabilities`
- **Backends**: `SandboxedLocalBackend`, `DockerBackend`, `ModalBackend`, `KubernetesBackend`, `CIRunnerBackend`, `BackendSecurityConfig`, `NetworkPolicy`, `get_backend`
- **Security**: `ProjectTrustManager`, `SecretRedactor`, `TrustDecision`
- **MCP**: `MCPServerConfig`, `MCPClient`, `MCPManager`, `create_mcp_extension`
- **Research**: `AblationRunner`, `AblationVariant`, `AblationReport`, `BenchmarkTask`, `VerificationOutcome`, `LocalVerificationSuite`, `TrajectoryIntegrityScanner`
