# Installation Guide

`mini-agent` runs on Python **3.10 or higher** and installs alongside upstream `mini-swe-agent` in the same package.

## Prerequisites

- Python `>= 3.10` (tested on Python `3.13.14` in the local workspace `.venv`).
- `git` (used for repository context and reproducibility metadata).
- Optional runtime tools depending on backend or extension choices:
  - Docker CLI (`docker`) for `docker_hardened` or upstream `docker` environments.
  - `kubectl` for `kubernetes` backend execution.
  - `modal` SDK for `modal` sandboxes.

## Install from Source (Editable Development Setup)

Using `uv` (recommended) or `pip`:

```bash
git clone https://github.com/SWE-agent/mini-agent.git
cd mini-agent

# Create an isolated virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install core package + dev tooling in editable mode
pip install -e ".[dev]"
```

If using a local pre-created `.venv`, invoke the environment binaries directly:

```bash
.venv/bin/mini-agent --help
.venv/bin/mini --help
.venv/bin/pytest --version
```

## Optional Dependency Extras

Extras declared in [`pyproject.toml`](../../pyproject.toml):

| Extra | Packages Added | Purpose |
| :--- | :--- | :--- |
| `dev` | `pytest`, `pytest-cov`, `pytest-asyncio`, `pytest-xdist`, `pre-commit`, `ruff`, `mkdocs*`, `portkey-ai`, `swe-rex` | Test suite, linting, docs, and additional adapters |
| `mcp` | `httpx>=0.27` | Streamable HTTP transport for MCP servers (`stdio` requires no extra) |
| `modal` | `modal`, `boto3` | Modal cloud sandbox execution backend |
| `k8s` | `pyyaml` | Kubernetes Pod and `NetworkPolicy` backend |
| `contree` | `contree-sdk>=0.2.0` | Upstream ConTree environment support |
| `full` | `[dev]`, `swe-rex>=1.4.0`, `[modal]`, `[contree]` | Full upstream + remote sandbox toolchain |

Install any combination as needed:

```bash
pip install -e ".[dev,mcp,k8s]"
```

## Installed Console Entrypoints

`pyproject.toml` registers both upstream commands and the harness CLI:

- `mini-agent` (`mini_agent.cli:app`) — Harness CLI (`run`, `config`, `session`, `ext`, `skill`, `mcp`, `doctor`, `bench`).
- `mini` / `mini-swe-agent` (`minisweagent.run.mini:app`) — Upstream interactive/CLI agent runner.
- `mini-extra` / `mini-e` (`minisweagent.run.utilities.mini_extra:main`) — Upstream utility subcommands.

## Verify Installation

Run `mini-agent doctor` and inspect active paths, backends, and trust status:

```bash
mini-agent doctor
mini-agent doctor --json
```

Run the baseline verification suite offline using the deterministic local benchmark suite:

```bash
mini-agent bench verify-baseline --attempts 3
```
