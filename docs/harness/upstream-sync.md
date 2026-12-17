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
  3. Additive entries in `pyproject.toml` (`name = "volt"`, `jsonschema>=4.20`, optional extras `[mcp]` and `[k8s]`, `volt*` package discovery, and `volt` entrypoint), `NOTICE.md`, and Volt brand assets / `README.md`.

## Automated Upstream Sync Pipeline

Volt includes both a local inspection script ([`scripts/sync_upstream.py`](https://github.com/newnol/volt/blob/main/scripts/sync_upstream.py)) and a scheduled GitHub Actions workflow ([`.github/workflows/upstream-sync.yaml`](https://github.com/newnol/volt/blob/main/.github/workflows/upstream-sync.yaml), weekly on Mondays at `06:00 UTC` + manual `workflow_dispatch`):

```bash
# Inspect pending upstream commits and touchpoint overlaps locally
python scripts/sync_upstream.py
python scripts/sync_upstream.py --json
```

When upstream commits are detected, CI performs a dry-run `git merge --no-commit --no-ff upstream/main`, runs the Volt core/harness `pytest` suite and `volt bench verify-baseline`, and opens a tracking issue labeled `upstream-sync`.

## Manual Merge Workflow

```bash
git checkout -b sync/upstream-main
python scripts/sync_upstream.py
git merge upstream/main
```

Expected merge touchpoints:

- `pyproject.toml` (keep `name = "volt"`, `jsonschema>=4.20`, `volt*` package discovery, `volt` script, and `[mcp]`/`[k8s]` extras alongside upstream dependency changes).
- `src/minisweagent/agents/__init__.py` (retain the `"harness"` mapping entry).
- `src/minisweagent/models/*` (verify whether newer `litellm` releases still require explicit `import litellm.cost_calculator`).

## Compatibility Contract with `volt-extensions`

Extensions hosted in [`newnol/volt-extensions`](https://github.com/newnol/volt-extensions) declare semantic compatibility against `HARNESS_API_VERSION` (`"1.0.0"` in `minisweagent.harness.extensions`):

- Extension manifests use `api_version = ">=1.0.0,<2.0.0"`.
- Breaking changes to `HookBus`, `ExtensionAPI`, `ToolSpec`, or `volt.create_session` require bumping `HARNESS_API_VERSION` major version, keeping upstream `minisweagent` updates backwards-compatible for extension packages.

## Post-Merge Verification Gate

```bash
MSWEA_SILENT_STARTUP=1 MSWEA_CONFIGURED=true .venv/bin/pytest \
  tests/harness examples/extension_template/test_extension.py \
  tests/agents tests/config tests/models tests/utils \
  tests/environments/test_local.py tests/environments/test_init.py tests/test_init.py -q

.venv/bin/ruff check src tests/harness examples scripts
.venv/bin/mkdocs build --strict -d /tmp/volt-site && rm -rf /tmp/volt-site
.venv/bin/mini --help
.venv/bin/volt doctor --json
.venv/bin/volt bench verify-baseline --attempts 3
```
