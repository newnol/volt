# Volt Harness Documentation

> **Volt** (`1 V = 1 J/C`) extends [`SWE-agent/mini-swe-agent`](https://github.com/SWE-agent/mini-swe-agent) via composition—keeping upstream `minisweagent` intact while adding a Python-native extension runtime, typed lifecycle hooks, lazy `SKILL.md` skills, JSONL session trees, hardened execution backends, optional MCP integration, and an ablation/reproducibility framework.

## Architecture & Vision

- [Project Vision](./vision.md) — Goals, design principles, and inspiration from `mini-swe-agent` and `pi-mono`.
- [Architecture Overview](./architecture.md) — Layered design separating Agent Core, Extension Runtime, Hooks, Skills, Tools, Context, Sessions, Backends, MCP, and Research.
- [Upstream Baseline Report](./baseline.md) — Initial upstream source analysis and test baseline.
- Architectural Decision Records:
  - [ADR 0001: Composition and Upstream Compatibility](./adr/0001-composition-and-upstream-compatibility.md)
  - [ADR 0002: Deterministic Hooks and Fault Containment](./adr/0002-deterministic-hooks-and-fault-containment.md)
  - [ADR 0003: Lazy Skills and Context Budgeting](./adr/0003-lazy-skills-and-context-budgeting.md)
  - [ADR 0004: JSONL Tree Sessions and Secret Redaction](./adr/0004-jsonl-tree-sessions-and-secret-redaction.md)
  - [ADR 0005: Optional MCP and Untrusted Output Framing](./adr/0005-optional-mcp-and-untrusted-output-framing.md)
  - [ADR 0006: Empirical Ablation and Model Conformity](./adr/0006-empirical-ablation-and-model-conformity.md)
  - [ADR 0007: Sub-Agents as an Opt-In Extension](./adr/0007-subagents-as-extension.md)

## User & Developer Guides

- [Installation Guide](./installation.md) — Installing `volt` with Python `>= 3.10`, optional extras (`mcp`, `k8s`, `modal`, `dev`), and `.venv` setup.
- [Configuration Reference](./configuration.md) — Operating profiles (`minimal`, `developer`, `research`, `ci`), CLI flags, YAML/JSON/key-value overrides, and environment variables.
- [Extension Development Guide](./extensions.md) — `ExtensionManifest`, `Permission`, `ExtensionAPI`, `HookType` ordering, fault containment, and starter templates.
- [Python SDK Reference](./sdk.md) — Programmatic usage with `create_session`, `HarnessSession`, `run_task`, and core harness primitives.
- [Execution Environments Guide](./environments.md) — `SandboxedLocalBackend`, `DockerBackend`, `ModalBackend`, `KubernetesBackend`, `CIRunnerBackend`, and environment sanitization.
- [Security Model](./security.md) — Project trust gating, `SecretRedactor`, permission enforcement, and untrusted MCP output isolation.

## Research, Benchmarking & Maintenance

- [Benchmark Methodology](./benchmarking.md) — `LocalVerificationSuite`, `SWEBenchConfigAdapter`, `TerminalBenchManifestLoader`, statistical metrics, and [Verified Baseline Report JSON](./verified_baseline_report.json).
- [Reproducibility Guide](./reproducibility.md) — Deterministic seeds, `ReproducibilityManifest`, `TrajectoryIntegrityScanner`, and ablation studies (`AblationRunner`).
- [Contributing Guide](./contributing.md) — Code style (`AGENTS.md`), `pytest` / `ruff` workflow, and commit conventions.
- [Upstream Synchronization Strategy](./upstream-sync.md) — Merging upstream `SWE-agent/mini-swe-agent` cleanly and preserving attribution (`NOTICE.md` & `LICENSE.md`).

## Quickstart

### CLI (`volt` & upstream `mini`)

Upstream `mini` remains available alongside the harness CLI `volt`:

```bash
# Check environment, config, backends, and trust state
volt doctor

# Run with the minimal profile (upstream-equivalent Bash-only execution)
volt run --profile minimal --headless -t "Inspect repo status"

# Run with developer profile, structured JSON output, and specific extensions
volt run --profile developer --headless --json -t "Fix failing test"

# Run reproducible baseline verification
volt bench verify-baseline --attempts 3
```

### Python SDK (`volt`)

```python
from volt import create_session, run_task

# One-shot task execution
result = run_task("Run pytest and summarize failures", profile="ci", headless=True)

# Managed session lifecycle with checkpoints and trajectory export
with create_session(profile="developer", cwd=".") as session:
    session.activate_skill("systematic-debugging")
    outcome = session.run("Investigate parser edge case")
    ckpt = session.checkpoint("after-fix")
    trajectory = session.export_trajectory(output_format="mini-swe-agent-1.1", redact=True)
```

### Examples & Starter Template

- Starter template: [`examples/extension_template/`](https://github.com/newnol/volt/tree/main/examples/extension_template/)
- Example extensions: [`examples/extensions/`](https://github.com/newnol/volt/tree/main/examples/extensions/) (`permission_gate.py`, `protected_paths.py`, `git_checkpoint.py`, `cost_telemetry.py`)
- Example skills: [`examples/skills/`](https://github.com/newnol/volt/tree/main/examples/skills/) (`systematic-debugging`, `empirical-ablation`)
