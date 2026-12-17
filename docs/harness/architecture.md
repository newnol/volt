# Architecture Overview

## Layered Design

`mini-agent` separates responsibilities into modular, independently testable layers composed around upstream `mini-swe-agent` protocols:

```text
+-------------------------------------------------------------------------+
| Developer Interfaces: mini-agent CLI (Typer)  |  Python SDK (mini_agent) |
+-------------------------------------------------------------------------+
| Operating Profiles: minimal | developer | research | ci                 |
+-------------------------------------------------------------------------+
| Research & Benchmark Layer: AblationRunner, Stats, IntegrityScanner     |
+-------------------------------------------------------------------------+
| Optional Capabilities:                                                  |
|   - ExtensionRuntime (manifests, permissions, dep topo-sort, isolation) |
|   - HookBus (typed lifecycle events, priority + load ordering, timings) |
|   - SkillManager (SKILL.md lazy discovery & on-demand activation)       |
|   - ToolRegistry / ToolExecutor (JSON Schema validation, permissions)   |
|   - ContextPipeline (providers, filters, compression, token budgeting)  |
|   - SessionManager (append-only JSONL tree, checkpoints, ATIF export)   |
|   - MCPExtension (optional stdio / streamable-http, untrusted framing)  |
+-------------------------------------------------------------------------+
| Agent Core (`minisweagent.harness.core.HarnessAgent`):                  |
|   - ExecutionPhase state machine, CancelToken, ResourceLimits           |
|   - Loop: query -> parse actions -> execute -> format observations      |
|   - Parity mode: identical to DefaultAgent when subsystems are None     |
+-------------------------------------------------------------------------+
| Adapters:                                                               |
|   - Model (`HarnessModel`, `LitellmModel`, `DeterministicModel`, ...)   |
|   - ExecutionBackend (`SandboxedLocal`, `Docker`, `Modal`, `K8s`, `CI`) |
+-------------------------------------------------------------------------+
```

## Upstream Patterns Analyzed & Adopted

### From `SWE-agent/mini-swe-agent` (`v2.4.6`)
- **Adopted**: Structural `typing.Protocol` interfaces (`Agent`, `Model`, `Environment`), Pydantic v2 configuration models, Jinja2 `StrictUndefined` templates, `InterruptAgentFlow` control exceptions (`Submitted`, `LimitsExceeded`, `TimeExceeded`, `UserInterruption`, `FormatError`), `"mini-swe-agent-1.1"` trajectory schema, and offline `DeterministicModel` test fixtures.
- **Improved via Composition**: Added `token_limit`, `CancelToken`, `ExecutionPhase`, typed lifecycle hook points, non-destructive tree sessions, multi-tool execution, and credential-scrubbing `ExecutionBackend` implementations without altering `DefaultAgent` or `LocalEnvironment`.

### From `badlogic/pi-mono`
- **Adopted**:
  - Unified `ExtensionAPI` factory (`activate(api)`), allowing extensions to register hooks, custom tools, commands, and context providers without modifying core.
  - Project trust boundary (`ProjectTrustManager`) gating `.mini-agent/` and `.agents/` project executables/configs before loading.
  - Agent Skills spec (`SKILL.md`) with lazy routing summary + on-demand activation (`activate_skill` / `/skill:<name>`).
  - Append-only JSONL tree session log (`id`/`parent_id`, non-destructive `compaction` and `context_edit` entries, checkpoints, forks).
  - Optional MCP extension with `direct` vs `deferred` (`mcp_tool_search`) tool exposure to control prompt size.
- **Rejected / Adapted for Python**:
  - Rejected TypeScript/Node `jiti` runtime and TUI-coupled widgets inside core; replaced with Python module/entrypoint loading, explicit permission manifests, and decoupled CLI/SDK layers.

### From `harness-hub/harness-leaderboard`
- **Adopted**:
  - Zero-overhead `minimal` baseline profile guaranteeing unmodified prompt/tool shape when extensions are off.
  - Model capability metadata (`context_window`, `max_output_tokens`, `strict_window`, `input_modalities`, `reasoning_effort`) replacing brittle model-name special cases.
  - Isolated hidden benchmark verifiers (never present in agent workspace during run) and `TrajectoryIntegrityScanner` (inspired by `atif-scan`).

## Extensibility Performance Regression Risks & Mitigations

| Regression Risk | Mitigation in `mini-agent` |
|---|---|
| Prompt bloat from eager skill/tool/MCP injection | Lazy skill catalog (`name` + `description` only); `deferred` MCP exposure + `mcp_tool_search`; `bash_only=True` mode |
| KV cache invalidation from dynamic per-turn system prompts | Keep system prompt static by default; inject turn-level context updates via user/context messages or explicit context providers |
| Hook latency slowing tight execution loops | `HookBus` measures per-hook wall-clock `overhead_ms`, skips empty hook lists in O(1), and exposes `extension_overhead_ms` in `RunMetrics` |
| Crashing agent runs due to buggy extensions | `ExtensionRuntime` contains exceptions with circuit breakers; security gates fail closed while non-security hooks log diagnostics and continue |
| Strict endpoint HTTP 400 (`input + max_tokens > window`) | `HarnessModel` leaves `max_tokens` unset unless configured, and clamps `max_tokens` safely when `strict_window=True` |
