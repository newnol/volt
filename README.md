<div align="center">
  <a href="https://github.com/newnol/volt">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="docs/assets/volt-banner-dark.svg" />
      <source media="(prefers-color-scheme: light)" srcset="docs/assets/volt-banner-light.svg" />
      <img alt="Volt — Research-First Extensible Agent Harness" src="docs/assets/volt-banner-dark.svg" width="100%" />
    </picture>
  </a>

  <p>
    <strong>Volt</strong> (<code>1 V = 1 J/C</code>) — Minimal, extensible, Python-native research agent harness built via composition on <a href="https://github.com/SWE-agent/mini-swe-agent"><code>mini-swe-agent</code></a>.
  </p>

  <p>
    <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/Python-%3E%3D3.10-0F172A?style=for-the-badge&logo=python&logoColor=FBBF24&labelColor=0F172A" alt="Python >= 3.10" /></a>
    <a href="LICENSE.md"><img src="https://img.shields.io/badge/License-MIT-F59E0B?style=for-the-badge&labelColor=0F172A" alt="MIT License" /></a>
    <a href="docs/harness/index.md"><img src="https://img.shields.io/badge/Docs-Volt%20Harness-38BDF8?style=for-the-badge&logo=materialformkdocs&logoColor=0F172A&labelColor=0F172A" alt="Volt Harness Docs" /></a>
  </p>
</div>

---

In physics, **1 Volt (`1 V = 1 J/C`)** measures the electric potential available per unit charge. **Volt** brings that same principle to AI software-engineering agents: preserve a tiny, deterministic core with zero unnecessary abstraction overhead while delivering high extensible potential through isolated, composable subsystems.

- **Minimal Core, Full Upstream Parity**: Keeps [`minisweagent`](src/minisweagent/) protocols (`Agent`, `Model`, `Environment`) intact; running with `--profile minimal` matches upstream `mini-swe-agent` step-for-step with `+0.0` prompt token overhead.
- **Python-Native Extension Runtime & Typed Hooks**: Manifests, semantic API compatibility, JSON Schema config validation, dependency ordering, circuit-breaker fault containment, and fail-closed security gates via `HookBus` and `ExtensionRuntime`.
- **Lazy `SKILL.md` Skills & Typed Tools**: Progressive skill discovery (injecting metadata catalogs only until activation) alongside `@tool`-decorated schema-checked tools and `bash_only=True` upstream mode.
- **Observable Context & JSONL Tree Sessions**: Context providers/filters/budgeting (`ContextPipeline`), append-only JSONL tree sessions with checkpoints, forks, replay, `SecretRedactor`, and `ATIF-v1.2` / `mini-swe-agent-1.1` exports.
- **Hardened Execution Backends & Optional MCP**: Least-privilege `SandboxedLocalBackend`, `DockerBackend`, `ModalBackend`, `KubernetesBackend`, and `CIRunnerBackend` with host-secret scrubbing, plus optional MCP (`stdio` / `streamable-http`) with `<untrusted_mcp_output>` boundary framing.
- **Empirical Research & Ablation Framework**: `AblationRunner`, `LocalVerificationSuite`, `SWEBenchConfigAdapter`, `TerminalBenchManifestLoader`, `TrajectoryIntegrityScanner`, Wilson 95% CIs, `pass@k` / `pass^k`, and paired bootstrap deltas.

## Architecture

<div align="center">
  <img src="docs/assets/volt-architecture.svg" alt="Volt Layered Architecture" width="100%" />
</div>

## Operating Profiles

Switch capabilities declaratively on the same `HarnessAgent` core via `--profile`:

| Profile | Bash Only | Extensions & Skills | Context & Sessions | MCP | Confirmation | Default Backend |
| :--- | :---: | :---: | :---: | :---: | :--- | :--- |
| `minimal` | Yes | Off | Off | Off | `yolo` | `local` |
| `developer` | No | On | On | On | `confirm` | `sandboxed_local` |
| `research` | No | On | On | Off | `yolo` | `sandboxed_local` |
| `ci` | No | On | On | Off | `strict_allowlist` | `ci_runner` |

## Installation

```bash
git clone https://github.com/newnol/volt.git
cd volt

# Editable development install (Python >= 3.10)
pip install -e ".[dev]"

# Optional extras: mcp, k8s, modal, contree, full
pip install -e ".[dev,mcp,k8s]"
```

## Quickstart

### CLI (`volt` & upstream `mini`)

```bash
# Diagnose Python, config trust, backends, extensions, skills, and redaction
volt doctor

# Upstream-equivalent Bash-only baseline run
volt run --profile minimal --headless -t "Inspect repo status"

# Developer workflow with JSON telemetry
volt run --profile developer --headless --json -t "Fix failing test"

# Extensions, skills, MCP, and persistent sessions
volt ext list
volt skill list
volt mcp list
volt session list

# Reproducible multi-attempt ablation baseline verification
volt bench verify-baseline --attempts 3
```

Upstream `mini`, `mini-swe-agent`, `mini-extra`, and `mini-e` remain available for upstream workflows.

### Python SDK (`import volt`)

```python
from volt import create_session, run_task

# One-shot execution
result = run_task("Run pytest and summarize failures", profile="ci", headless=True)

# Session lifecycle with skills, checkpoints, and redacted trajectory export
with create_session(profile="developer", cwd=".") as session:
    session.activate_skill("systematic-debugging")
    outcome = session.run("Investigate parser edge case")
    session.checkpoint("after-fix")
    trajectory = session.export_trajectory(output_format="mini-swe-agent-1.1", redact=True)
```

## Official Extension Ecosystem (`volt-extensions`)

In keeping with Pi's minimalist philosophy (*minimal core, everything extensible*), capabilities such as sub-agent delegation (`subagents` with read-only `scout`, `reviewer`, and bounded `worker` roles) and read-only planning gates (`plan-guard`) ship in the companion repository [`newnol/volt-extensions`](https://github.com/newnol/volt-extensions) rather than bloating the agent core ([ADR 0007](docs/harness/adr/0007-subagents-as-extension.md)):

```bash
pip install "git+https://github.com/newnol/volt-extensions.git"
volt ext list
```

## Documentation

Start at [docs/harness/index.md](docs/harness/index.md):

- [Project Vision](docs/harness/vision.md) & [Architecture Overview](docs/harness/architecture.md)
- [Installation Guide](docs/harness/installation.md) & [Configuration Reference](docs/harness/configuration.md)
- [Extension Development Guide](docs/harness/extensions.md) & [Starter Template](examples/extension_template/)
- [Python SDK Reference](docs/harness/sdk.md) & [Execution Environments Guide](docs/harness/environments.md)
- [Security Model](docs/harness/security.md), [Benchmark Methodology](docs/harness/benchmarking.md), & [Reproducibility Guide](docs/harness/reproducibility.md)
- [Contributing Guide](docs/harness/contributing.md), [Upstream Sync Strategy](docs/harness/upstream-sync.md), & [ADRs 0001–0007](docs/harness/adr/)

## Attribution & License

Volt is released under the [MIT License](LICENSE.md). Full provenance and notices are maintained in [NOTICE.md](NOTICE.md).

- Built by composition on [`SWE-agent/mini-swe-agent`](https://github.com/SWE-agent/mini-swe-agent) (`v2.4.6`, MIT License).
- Extension runtime, `SKILL.md` lazy discovery, append-only JSONL tree sessions, project trust model, and optional MCP design inspired by [`badlogic/pi-mono`](https://github.com/badlogic/pi-mono) (MIT License).
- Empirical ablation, strict context-window clamping, and trajectory integrity concepts informed by [`harness-hub/harness-leaderboard`](https://huggingface.co/spaces/harness-hub/harness-leaderboard) (Apache-2.0).

```bibtex
@inproceedings{yang2024sweagent,
  title={{SWE}-agent: Agent-Computer Interfaces Enable Automated Software Engineering},
  author={John Yang and Carlos E Jimenez and Alexander Wettig and Kilian Lieret and Shunyu Yao and Karthik R Narasimhan and Ofir Press},
  booktitle={The Thirty-eighth Annual Conference on Neural Information Processing Systems},
  year={2024},
  url={https://arxiv.org/abs/2405.15793}
}
```
