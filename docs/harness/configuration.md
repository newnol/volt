# Configuration Reference

**Volt** (`volt`) composes a single core engine (`HarnessAgent`) using declarative **operating profiles**, CLI overrides, YAML/JSON config specs, and environment variables.

## Operating Profiles (`BUILTIN_PROFILES`)

Profiles are defined in [`src/minisweagent/harness/profiles.py`](https://github.com/newnol/volt/blob/main/src/minisweagent/harness/profiles.py) as validated `ProfileConfig` models. Switching profiles reconfigures components on the same agent core rather than selecting a separate agent implementation.

| Field | `minimal` | `developer` | `research` | `ci` |
| :--- | :--- | :--- | :--- | :--- |
| `bash_only` | `True` | `False` | `False` | `False` |
| `enable_extensions` | `False` | `True` | `True` | `True` |
| `enable_skills` | `False` | `True` | `True` | `True` |
| `enable_context_pipeline` | `False` | `True` | `True` | `True` |
| `enable_sessions` | `False` | `True` | `True` | `True` |
| `enable_mcp` | `False` | `True` | `False` | `False` |
| `headless` | `False` | `False` | `True` | `True` |
| `structured_json_output` | `False` | `False` | `False` | `True` |
| `confirmation_mode` | `"yolo"` | `"confirm"` | `"yolo"` | `"strict_allowlist"` |
| `backend` | `"local"` | `"sandboxed_local"` | `"sandboxed_local"` | `"ci_runner"` |
| `project_trust_default` | `"never"` | `"ask"` | `"never"` | `"never"` |
| `record_atif_trajectory` | `False` | `False` | `True` | `False` |
| `freeze_config_snapshot` | `False` | `False` | `True` | `False` |
| `collect_step_telemetry` | `True` | `True` | `True` | `True` |
| `redact_trajectories` | `False` | `True` | `True` | `True` |

Inspect built-in profiles anytime via CLI:

```bash
volt config profiles
volt config profiles --json
```

## Continuing a Run

Use `volt run --resume SESSION_ID -t "Follow-up task"` to continue the session's active branch. Use `volt session list` to find the ID. Saved turns and tool results are included in the model's context.

For scripts, `volt run` exits with code 0 on submission and code 1 when the agent stops without submitting. JSON output and trajectory export remain available for stopped runs.

## Configuration Locations

1. **Upstream Global Config Directory** (`minisweagent.global_config_dir`):
   Resolved via `platformdirs` (for example, `~/Library/Application Support/mini-swe-agent` on macOS unless overridden with `MSWEA_GLOBAL_CONFIG_DIR`). Stores:
   - `.env` (written by `volt config set`)
   - `trust.json` (`ProjectTrustManager` canonical project trust decisions)
   - `extensions_state.json` (enabled/disabled extension IDs managed by `volt ext enable|disable`)
2. **User Harness Config Directory** (`~/.config/volt/`):
   - Extensions: `~/.config/volt/extensions/`
   - Skills: `~/.config/volt/skills/` (also discovers `~/.agents/skills/`)
   - MCP servers: `~/.config/volt/mcp.json`
3. **Project-Local Config Directory** (`<cwd>/.volt/`):
   Loaded **only when the project is trusted** (see [Security Model](./security.md)):
   - Extensions: `.volt/extensions/`
   - Skills: `.volt/skills/` (also discovers `.agents/skills/`)
   - MCP servers: `.volt/mcp.json`
   - Settings: `.volt/settings.json`

## CLI Configuration Overrides (`-c` / `--config`)

`volt run` accepts repeatable `-c / --config` specs, merged in order via `recursive_merge`:

```bash
# YAML config file
volt run -c path/to/config.yaml -t "Solve task"

# JSON config file
volt run -c path/to/config.json -t "Solve task"

# Inline dot-path key=value overrides
volt run -c agent.step_limit=25 -c model.model_kwargs.temperature=0.0 -t "Solve task"
```

Validate one or more config specs without running an agent:

```bash
volt config validate my_config.yaml agent.step_limit=20
```

## Model Configuration (`HarnessModelConfig`)

`HarnessModel` (`minisweagent.harness.models.HarnessModel`) decouples model capabilities from model names via `ModelCapabilities`:

- `model_name`: Model identifier (for example `gpt-4o`, `anthropic/claude-sonnet-4-5`, or local endpoint model ID).
- `provider` / `custom_llm_provider`: Explicit provider override for LiteLLM or OpenAI-compatible servers.
- `api_base`: Custom OpenAI-compatible or local inference base URL (`volt run --api-base http://localhost:8000/v1`).
- `api_key_env` / `api_key`: Explicit API key or environment variable name.
- `reasoning_effort`: `"low" | "medium" | "high" | "max"` (`--effort` on `volt run`).
- `stream`: Enable SSE streaming (`HookType.MODEL_STREAM_DELTA` events emitted per token delta).
- `capabilities`: `ModelCapabilities(context_window, max_output_tokens, strict_window, input_modalities, supports_reasoning_effort, supports_streaming, supports_native_tools)`.
  - Setting `strict_window=True` clamps `max_tokens` so `prompt_tokens + max_tokens <= context_window`.
- `cost_tracking`: `"default"` or `"ignore_errors"` (defaults from `MSWEA_COST_TRACKING`).

## Agent Core Resource Limits (`HarnessAgentConfig`)

- `step_limit`: Maximum model steps (`--step-limit`).
- `cost_limit`: Maximum cumulative USD spend (`--cost-limit`).
- `wall_time_limit_seconds`: Total wall-clock timeout for the run.
- `token_limit`: Total token budget across input + output tokens.
- `max_consecutive_format_errors`: Abort threshold for malformed tool outputs.
- `redact_trajectories`: Scrub secrets in serialized trajectory outputs (`True` in `developer`, `research`, and `ci` profiles).

## Environment Variables

- `MSWEA_GLOBAL_CONFIG_DIR`: Override global config directory location (`trust.json`, `extensions_state.json`, `.env`).
- `MSWEA_COST_TRACKING`: Set to `"ignore_errors"` when evaluating custom or local endpoints whose per-token pricing is unknown to LiteLLM.
- `MSWEA_SILENT_STARTUP` / `MSWEA_CONFIGURED`: Automatically set before `minisweagent` import when running `volt` CLI commands (`--json`, `--json-stream`, `--headless`, or direct `volt` invocations) so structured output stays clean.

Persist API keys or settings via:

```bash
volt config set OPENAI_API_KEY sk-...
volt config show
```
