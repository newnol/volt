# Upstream Baseline Analysis & Verification

## Upstream Provenance

- **Repository**: `https://github.com/SWE-agent/mini-swe-agent`
- **Upstream Commit**: `04d809ceab9df28f9adaed044884180159172930` (`mini-swe-agent` `2.4.6`)
- **License**: MIT (`LICENSE.md`)
- **Architectural Inspiration**: `https://github.com/badlogic/pi-mono` (commit `8931f28e272c848a624c7530b0be3631dbb305bb`, MIT License; see `NOTICE.md`)

## Environment & Dependency Notes

- **Python**: `3.13.14` (macOS `arm64`)
- **`litellm` compatibility (`1.114.0`)**: Upstream's `pyproject.toml` allows `litellm >= 1.75.5, != 1.82.7, != 1.82.8`. In `litellm==1.114.0`, `litellm/__init__.py` switched to `_lazy_imports.py`, where `cost_calculator` is not listed in `_lazy_imports_registry.LAZY_ATTRIBUTES` and `litellm.__version__` is not exposed via `__getattr__`. Adding `import litellm.cost_calculator  # noqa: F401` right after `import litellm` in `src/minisweagent/models/litellm_model.py`, `src/minisweagent/models/portkey_model.py`, and `src/minisweagent/models/portkey_response_model.py` fixes both runtime `_calculate_cost()` and the 12 upstream model tests that patch `litellm.cost_calculator.completion_cost`.

## Reproducible Offline Baseline Test Run

Command:

```bash
MSWEA_SILENT_STARTUP=1 MSWEA_CONFIGURED=true .venv/bin/pytest \
  tests/agents tests/config tests/models tests/utils \
  tests/environments/test_local.py tests/environments/test_init.py tests/test_init.py -q
```

Result:

- **Total collected**: `405` tests
- **Passed**: `405 passed` (`1 warning` from existing `test_set_cache_control_offset_deprecated` deprecation test)
- **Failed**: `0`
- **Duration**: `22.83s`

Isolated verification of `tests/models/test_litellm_model.py` and `tests/models/test_anthropic_model_integration.py` (which failed prior to the `litellm.cost_calculator` import fix): `15 passed in 1.36s`.

## Key Upstream Findings Driving the Harness Architecture

1. **Protocol-first duck typing (`src/minisweagent/__init__.py`)**: `Agent`, `Model`, and `Environment` are structural `typing.Protocol` interfaces. Keeping all upstream modules intact and composing new capabilities around `HarnessAgent` prevents fork drift and keeps `mini`, `mini-swe-agent`, and `mini-extra` operational.
2. **Model-owned action parsing & observation formatting**: In v2, `Model` owns tool-call/regex parsing and observation rendering, while `DefaultAgent` manages the linear message history, limit checks, `FormatError` consecutive-error accounting, and `"mini-swe-agent-1.1"` trajectory serialization.
3. **Host credential exposure in `LocalEnvironment`**: Upstream `LocalEnvironment.execute()` passes `os.environ | self.config.env` to subprocesses and `get_template_vars()` merges `os.environ` into Jinja template variables. To preserve 100% upstream test compatibility, `LocalEnvironment` stays unmodified while all new `ExecutionBackend` classes in `minisweagent.harness.backends` scrub host secret variables (`*_API_KEY`, `*_TOKEN`, `*_SECRET*`, `AWS_*`, etc.) unless explicitly allowed via `forward_env`, and never merge `os.environ` into template vars or serialized configs.
4. **Zero-overhead `minimal` mode**: Adopting Pi's extensibility without hurting open-model accuracy (a core finding in `harness-hub/harness-leaderboard`) requires that when extensions, skills, and custom tools are disabled (`minimal` profile), `HarnessAgent` adds zero prompt tokens, exposes only `bash`, and matches `DefaultAgent` step-for-step.
