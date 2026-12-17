# ADR 0002: Deterministic Lifecycle Hooks, Capability Permissions, and Fault Containment

- **Status**: Accepted
- **Date**: 2026-12-17

## Context
Unconstrained monkey-patching or unordered event callbacks make agent behavior non-reproducible and let a single extension crash the entire harness or silently bypass security checks.

## Decision
1. **Deterministic Ordering**: Every registered hook carries `(priority: int, load_order: int, registration_seq: int)`. Lower tuples execute first, guaranteeing reproducible execution across runs.
2. **Explicit Composition Semantics**:
   - *Notification* (`SESSION_INIT`, `SESSION_SHUTDOWN`, `TASK_START`, `TASK_END`, `MODEL_STREAM_DELTA`, `ERROR`, `AFTER_COMPACT`): return values ignored; exceptions logged and contained.
   - *Chained Transform* (`USER_INPUT`, `CONTEXT_BUILD`, `MODEL_REQUEST`, `MODEL_RESPONSE`, `TOOL_RESULT`): each handler receives the output of the prior handler.
   - *Gate / Veto* (`TOOL_CALL`, `BEFORE_COMPACT`, `OUTPUT_VALIDATE`): any handler can reject/block with a structured reason. Security gates (`fail_closed=True`) deny the operation if the handler raises an exception.
3. **Capability Manifests & Circuit Breakers**: Extensions declare `Permission` flags in `ExtensionManifest` checked by `ExtensionAPI` at registration time. Repeated handler failures trip a per-extension circuit breaker without crashing `HarnessAgent`.

## Consequences
- Reproducible behavior and measurable per-extension `overhead_ms`.
- Clear separation between read-only telemetry extensions and state-mutating or security-gating extensions.
