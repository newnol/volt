# Upstream Synchronization Strategy

**Volt** (`volt`) is designed around **composition over fork divergence** ([ADR 0001](./adr/0001-composition-and-upstream-compatibility.md)) so upstream improvements from `SWE-agent/mini-swe-agent` can be merged cleanly.

## Baseline & Attribution (`NOTICE.md`)

As recorded in [`NOTICE.md`](https://github.com/newnol/volt/blob/main/NOTICE.md):

- **Upstream repository**: `https://github.com/SWE-agent/mini-swe-agent` (MIT License, Copyright (c) 2025 Kilian A. Lieret and Carlos E. Jimenez)
- **Forked baseline commit**: `04d809ceab9df28f9adaed044884180159172930` (`v2.4.6`)
- **Architectural inspiration**: `https://github.com/badlogic/pi-mono` (MIT License) and `harness-hub/harness-leaderboard` (Apache-2.0); all harness modules under `src/minisweagent/harness/` and `src/volt/` are original Python implementations.

## Minimal Upstream Footprint

The upstream tree remains isolated from harness additions:

- **Untouched upstream packages**: `src/minisweagent/{__init__.py,environments,config,run,utils,exceptions.py}` remain upstream-identical.
- **Additive upstream changes only**:
  1. Explicit `import litellm.cost_calculator  # noqa: F401` in `src/minisweagent/models/{litellm_model.py,portkey_model.py,portkey_response_model.py}` for `litellm==1.114.0` lazy-import compatibility.
  2. Registration of `"harness": "minisweagent.harness.core.HarnessAgent"` in `src/minisweagent/agents/__init__.py`.
  3. Additive entries in `pyproject.toml` (`name = "volt"`, `jsonschema>=4.20`, optional extras `[mcp]` and `[k8s]`, `volt*` package discovery, and `volt` entrypoint) plus `NOTICE.md`.
- **Unmodified root `README.md`**: Kept identical to upstream in accordance with `AGENTS.md` Rule 6.

## Merging Upstream Changes

Configure and fetch the `upstream` remote:

```bash
git remote -v
# upstream  https://github.com/SWE-agent/mini-swe-agent.git

git fetch upstream
git log --oneline HEAD..upstream/main
```

Merge upstream updates on a dedicated branch:

```bash
git checkout -b sync/upstream-main
git merge upstream/main
```

Expected merge touchpoints:

- `pyproject.toml` (keep `name = "volt"`, `jsonschema>=4.20`, `volt*` package discovery, `volt` script, and `[mcp]`/`[k8s]` extras alongside upstream dependency changes).
- `src/minisweagent/agents/__init__.py` (retain the `"harness"` mapping entry).
- `src/minisweagent/models/*` (verify whether newer `litellm` releases still require explicit `import litellm.cost_calculator`).

## Post-Merge Verification Gate

After resolving any merge conflicts, verify both upstream parity and harness extensions:

```bash
MSWEA_SILENT_STARTUP=1 MSWEA_CONFIGURED=true .venv/bin/pytest \
  tests/harness examples/extension_template/test_extension.py \
  tests/agents tests/config tests/models tests/utils \
  tests/environments/test_local.py tests/environments/test_init.py tests/test_init.py -q

.venv/bin/mini --help
.venv/bin/volt doctor --json
.venv/bin/volt bench verify-baseline --attempts 3
```
