# Extension Development Guide

`volt` provides a Python-native extension system (`minisweagent.harness.extensions`) that lets you add custom tools, lifecycle hooks, context providers, commands, and MCP servers without modifying `HarnessAgent`.

For a ready-to-copy starter, see [`examples/extension_template/`](https://github.com/newnol/volt/tree/main/examples/extension_template/) and [`examples/extensions/`](https://github.com/newnol/volt/tree/main/examples/extensions/).

## Extension Structure & Discovery

An extension can be:

1. A directory containing a manifest (`manifest.json`, `extension.json`, `extension.yaml`, or `extension.yml`) and Python code referenced by `entrypoint` (for example `"__init__.py:activate"`).
2. A standalone Python module exporting `MANIFEST: ExtensionManifest` and `activate(api: ExtensionAPI)`.
3. An installed Python package exposing the `volt.extensions` entry-point group.
4. An inline extension registered programmatically via `ExtensionRuntime.register_inline(manifest, factory)` or passed to `create_session(extensions=[...])`.

Discovery locations scanned by `ExtensionRuntime`:

- **User extensions**: `~/.config/volt/extensions/`
- **Project extensions** *(only when project is trusted)*: `<cwd>/.volt/extensions/`
- **Explicit paths**: passed via CLI (`-e/--extension`) or SDK (`extensions=[...]`)
- **Entry points**: Python package entry points in group `volt.extensions`

## Manifest Contract (`ExtensionManifest`)

`ExtensionManifest` validates metadata and declares required permissions:

```json
{
  "name": "starter-extension",
  "version": "0.1.0",
  "api_version": ">=1.0.0,<2.0.0",
  "description": "Starter Volt extension template with custom tool and lifecycle observer.",
  "entrypoint": "__init__.py:activate",
  "permissions": [
    "hooks:read",
    "tools:register"
  ],
  "config_schema": {
    "type": "object",
    "properties": {
      "greeting": {
        "type": "string",
        "default": "hello"
      }
    },
    "additionalProperties": false
  }
}
```

Key manifest fields (`src/minisweagent/harness/extensions.py`):

- `name`: `^[a-z0-9][a-z0-9_-]{0,63}$`
- `api_version`: Semver constraint checked against `HARNESS_API_VERSION` (`"1.0.0"`)
- `entrypoint`: Callable reference inside the extension directory/module (`"__init__.py:activate"` or `"activate"`)
- `dependencies`: List of other extension names; `ExtensionRuntime` topologically orders activation and prunes extensions whose dependencies are missing or disabled
- `permissions`: Set of `Permission` values
- `config_schema`: Optional JSON Schema validated via `jsonschema` before activation
- `enabled`: Default activation flag (`True`)
- `fail_closed_gates`: Default fail-closed setting for gate hooks (`False`)
- `load_priority`: Default hook priority (`100`)

## Capability Permissions (`Permission`)

`ExtensionAPI` checks permissions before accepting registrations (`PermissionDeniedError` is raised on violation):

| Permission | Required For |
| :--- | :--- |
| `hooks:read` | Observing non-mutating hooks or `read_only=True` hooks |
| `hooks:mutate` | Registering mutating or gate handlers (`MUTATING_HOOKS`) |
| `tools:register` | `api.register_tool(...)` |
| `commands:register` | `api.register_command(...)` |
| `context:provide` | `api.register_context_provider(...)` |
| `session:write` | `api.append_session_entry(...)` |
| `mcp:register` | `api.register_mcp_server(...)` |
| `shell:exec` / `filesystem:read` / `filesystem:write` / `network` / `env:read` | Declared host capability metadata |

## Lifecycle Hooks & Deterministic Ordering

### Typed Hook Events (`HookType`)

`HookBus` dispatches typed Pydantic events (`HookEvent` subclasses):

- Session & Task: `session_init` (`SessionEvent`), `session_shutdown` (`SessionEvent`), `task_start` (`TaskEvent`), `task_end` (`TaskEvent`)
- Input & Context: `user_input` (`UserInputEvent`, mutating/gate), `context_build` (`ContextBuildEvent`, mutating)
- Model: `model_request` (`ModelRequestEvent`, mutating), `model_response` (`ModelResponseEvent`, mutating), `model_stream_delta` (`ModelStreamDeltaEvent`)
- Tools: `tool_call` (`ToolCallEvent`, mutating/gate), `tool_result` (`ToolResultEvent`, mutating)
- Lifecycle Control: `before_compact` (`CompactionEvent`, mutating/gate), `after_compact` (`CompactionEvent`), `output_validate` (`OutputValidateEvent`, mutating/gate), `error` (`ErrorEvent`)

### Deterministic Dispatch Order

Registered handlers execute sequentially in strict sorted key order:

`(priority, load_order, seq)`

where `priority` defaults to `manifest.load_priority` (`100`), `load_order` reflects dependency-resolved activation order, and `seq` is registration sequence. Both sync and async (`async def`) handlers are supported.

### Fault Containment & Fail-Closed Gates

- **Default fault containment (`fail_closed=False`)**: Exceptions inside a hook handler are recorded in `HookBus.diagnostics` and counted per `extension_id`. Reaching `max_errors_per_extension` (default `5`) trips the circuit breaker and disables further callbacks from that extension without crashing `HarnessAgent`.
- **Fail-closed security gates (`fail_closed=True` on `GATE_HOOKS`)**: On `user_input`, `tool_call`, `before_compact`, or `output_validate`, an unhandled exception converts to an explicit block/abort verdict (`ToolCallEvent(allow=False)`, `OutputValidateEvent(accepted=False)`, `UserInputEvent(abort=True)`, `CompactionEvent(cancel=True)`) and halts rather than permitting an unchecked action.

## Authoring Tools with `@tool`

From [`examples/extension_template/__init__.py`](https://github.com/newnol/volt/blob/main/examples/extension_template/__init__.py):

```python
from minisweagent.harness.extensions import ExtensionAPI
from minisweagent.harness.hooks import HookType, TaskEvent
from minisweagent.harness.tools import ToolPermission, tool


def activate(api: ExtensionAPI) -> None:
    cfg = api.get_config()
    greeting = str(cfg.get("greeting", "hello"))

    @tool(
        name="starter_echo",
        description="Echo a message prefixed with the configured greeting.",
        permission=ToolPermission.ALLOW,
        read_only=True,
    )
    def starter_echo(message: str) -> str:
        return f"{greeting}: {message}"

    api.register_tool(starter_echo)
    api.on(HookType.TASK_START, lambda event: None, read_only=True)
```

## Validating, Managing, and Testing Extensions

```bash
# Scaffold a new extension directory from the starter template pattern
volt ext init ./my-ext --name my-ext

# Validate manifest syntax, semver api_version, and entrypoint
volt ext validate ./my-ext

# Inspect discovered metadata, permissions, and diagnostics
volt ext inspect ./my-ext

# Enable or disable an extension persistently in extensions_state.json
volt ext disable my-ext
volt ext enable my-ext

# Run the template's pytest suite
.venv/bin/pytest examples/extension_template/test_extension.py
```

Example extensions included in [`examples/extensions/`](https://github.com/newnol/volt/tree/main/examples/extensions/):

- [`permission_gate.py`](https://github.com/newnol/volt/blob/main/examples/extensions/permission_gate.py) — Fail-closed `tool_call` safety gate blocking destructive command patterns.
- [`protected_paths.py`](https://github.com/newnol/volt/blob/main/examples/extensions/protected_paths.py) — Blocks reads/writes targeting protected benchmark/secret paths.
- [`git_checkpoint.py`](https://github.com/newnol/volt/blob/main/examples/extensions/git_checkpoint.py) — Records session checkpoints on task/tool events.
- [`cost_telemetry.py`](https://github.com/newnol/volt/blob/main/examples/extensions/cost_telemetry.py) — Observes model requests/responses and task metrics.

## Official Extension Ecosystem (`volt-extensions`)

Install curated Pi-inspired extensions (including `subagents` for isolated `scout`/`reviewer`/`worker` delegation, `plan-guard` for read-only planning, and production safety/telemetry extensions) from [`newnol/volt-extensions`](https://github.com/newnol/volt-extensions):

```bash
pip install "git+https://github.com/newnol/volt-extensions.git"
volt ext list
```

See [ADR 0007](./adr/0007-subagents-as-extension.md) for why sub-agent delegation lives in `volt-extensions` rather than inside `HarnessAgent`.
