# ADR 0003: Lazy `SKILL.md` Loading and Observable Context Budgeting

- **Status**: Accepted
- **Date**: 2026-12-17

## Context
Injecting full markdown instructions for dozens of skills or verbose repo files into every turn degrades reasoning accuracy, wastes tokens, and invalidates KV caches.

## Decision
1. Adopt the `SKILL.md` frontmatter specification (`name`, `description`, `license`, `compatibility`, `metadata`, `allowed-tools`, `disable-model-invocation`).
2. `SkillCatalogProvider` exposes only a compact `<available_skills>` summary (`name` + `description` + path) for eligible skills; full `SKILL.md` bodies load only upon explicit invocation (`activate_skill` tool or `/skill:<name>`).
3. `ContextPipeline` composes ordered `ContextProvider`, `MessageFilter`, `ContextCompressor`, and `ContextBudgeter` stages, returning both the constructed messages and `ContextBuildMetrics` (per-stage token/char deltas and latency).

## Consequences
- Baseline prompt size stays minimal regardless of how many skills are installed locally.
- Every context mutation can be measured during empirical ablation runs.
