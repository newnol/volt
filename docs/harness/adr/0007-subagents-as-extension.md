# ADR 0007: Sub-Agents as an Opt-In Extension (Zero Core Orchestrator)

- **Status**: Accepted
- **Date**: 2026-12-17

## Context

Software engineering agents benefit from isolated delegation (for example, a read-only `scout` exploring a large codebase or a `reviewer` inspecting a diff without filling the parent agent's context window). However, baking a multi-agent orchestrator, role prompts, or planner hierarchy into `HarnessAgent` increases core complexity, bloats baseline system prompts, and risks violating the zero-overhead invariant verified against upstream `mini-swe-agent`.

In [`badlogic/pi-mono`](https://github.com/badlogic/pi-mono), sub-agents are intentionally excluded from core and implemented as external extensions (`pi-subagents`) built over clean SDK primitives.

## Decision

1. Keep `HarnessAgent` completely free of sub-agent orchestration logic.
2. Expose only minimal, composable primitives in Volt core/SDK:
   - `CancelToken.create_child()` (`src/minisweagent/harness/types.py`) for one-way parent-to-child cooperative cancellation.
   - `parent_session_id`, `parent_cancel_token`, and `allowed_tools` in `volt.create_session(...)` (`src/minisweagent/harness/sdk.py`) so an extension can launch depth-bounded, read-only or write-scoped child sessions linked cleanly in JSONL session headers.
3. Implement `subagents` (`scout`, `reviewer`, `worker`) as an optional extension in [`newnol/volt-extensions`](https://github.com/newnol/volt-extensions) via `volt.extensions` entry points.

## Consequences

- `minimal` profile and extension-free runs retain `+0.0` prompt token overhead and full `DefaultAgent` parity.
- Users wanting isolated sub-agent delegation or plan guards simply install `volt-extensions`, while empirical studies can cleanly ablate sub-agent delegation as a single controlled variable.
