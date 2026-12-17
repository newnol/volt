<div align="center">
  <img src="assets/volt-banner.svg" alt="Volt — Research-First Extensible Agent Harness" style="max-width: 100%; height: auto;" />
  <h1 style="margin-top: 0.75em; margin-bottom: 0.5em;">Minimal Core. High Potential.</h1>
  <p><strong>Volt</strong> (<code>1 V = 1 J/C</code>) is a Python-native, research-first extensible agent harness built by composition on <a href="https://github.com/SWE-agent/mini-swe-agent"><code>mini-swe-agent</code></a>.</p>
</div>

<div align="center" style="margin: 1.5em 0;">
  <a href="harness/index.md"><strong>Harness Documentation</strong></a> ·
  <a href="harness/installation.md"><strong>Installation</strong></a> ·
  <a href="harness/sdk.md"><strong>Python SDK</strong></a> ·
  <a href="harness/extensions.md"><strong>Extensions</strong></a> ·
  <a href="harness/benchmarking.md"><strong>Benchmarking</strong></a>
</div>

## Overview

Volt preserves full upstream compatibility with `minisweagent` protocols (`Agent`, `Model`, `Environment`) and the upstream `mini` CLI while layering composable, independently testable subsystems:

- **Minimal Agent Core (`HarnessAgent`)**: Matches upstream `DefaultAgent` with `+0.0` prompt token overhead in the `minimal` profile while adding execution phases, cooperative cancellation (`CancelToken`), and resource limits.
- **Extension Runtime & Typed Lifecycle Hooks**: Discover, dependency-order, permission-check, and isolate Python extensions with `HookBus` deterministic ordering (`(priority, load_order, seq)`) and fail-closed gates.
- **Lazy `SKILL.md` Skills & Typed Tools**: Discover `.volt/skills` and `~/.config/volt/skills` without bloating prompts, alongside `@tool`-decorated schema validation and `bash_only=True` upstream parity.
- **Observable Context & Tree Sessions**: Track every context transform through `ContextPipeline`, persist append-only JSONL tree sessions with checkpoints/forks/replay, and automatically scrub credentials with `SecretRedactor`.
- **Hardened Backends & Optional MCP**: Run locally, in hardened Docker containers, Modal sandboxes, Kubernetes pods, or CI runners with host-secret scrubbing and untrusted MCP boundary framing.
- **Empirical Ablation Suite**: Measure solve rates, Wilson 95% confidence intervals, `pass@k`, `pass^k`, extension overhead, and trajectory integrity across controlled variants.

## Quickstart

```bash
# Inspect environment, trust status, extensions, skills, and backends
volt doctor

# Run upstream-equivalent Bash-only baseline
volt run --profile minimal --headless -t "Inspect repository status"

# Run with Python SDK
python3 -c 'from volt import run_task; print(run_task.__name__)'
```

## Architecture

<div align="center">
  <img src="assets/volt-architecture.svg" alt="Volt Architecture" style="max-width: 100%; height: auto;" />
</div>

## Next Steps

- Read [Volt Harness Documentation](harness/index.md) for the full guide index and ADRs.
- See [Installation Guide](harness/installation.md) and [Configuration Reference](harness/configuration.md) for operating profiles (`minimal`, `developer`, `research`, `ci`).
- Browse the [Upstream `mini-swe-agent` Guide](quickstart.md) and [API Reference](reference/index.md) for underlying core protocols.
