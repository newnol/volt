# ADR 0001: Composition Over Fork Divergence and Upstream Compatibility

- **Status**: Accepted
- **Date**: 2026-12-17

## Context
Forking `SWE-agent/mini-swe-agent` directly by rewriting `DefaultAgent`, `LocalEnvironment`, or `LitellmModel` would create continuous merge conflicts with upstream improvements and risk breaking the `mini` / `mini-extra` CLI and upstream test suite.

## Decision
Keep upstream modules (`minisweagent/{__init__.py,agents,models,environments,config,run,utils,exceptions.py}`) intact (except minimal additive compatibility fixes such as explicit `litellm.cost_calculator` import and registering `"harness"` in `agents._AGENT_MAPPING`). Implement all extensible harness layers in `src/minisweagent/harness/` with a clean public SDK package `src/mini_agent/`, strictly adhering to upstream's `Agent`, `Model`, and `Environment` protocols.

## Consequences
- Upstream tests (`405` offline tests) continue passing untouched.
- `HarnessAgent` runs with zero extensions (`minimal` profile) match `DefaultAgent` step-for-step.
- Upstream merges stay localized to bugfix/model/env updates while harness innovation proceeds independently.
