# ADR 0008: Universal Adapter Protocol (`volt.adapters` & Canonical IR)

- **Status**: Accepted
- **Date**: 2026-12-17

## Context

New AI agent standards, tool wrappers, and vendor formats emerge rapidly (Claude Code plugins, Cursor `.mdc` rules, Pi `.pi` packages, Codex/Gemini configs, OpenAPI specs, LangChain/CrewAI/PydanticAI tool objects, OpenAI/Anthropic schemas, MCP configs). Hardcoding vendor parsers and framework dependencies inside `volt` core would bloat dependencies, couple `HarnessAgent` to third-party breaking changes, and inflate prompt/baseline overhead.

## Decision

1. Define a minimal, dependency-free **Adapter Protocol** in `src/minisweagent/harness/adapters.py`:
   - Canonical Intermediate Representation (`VoltBundle`, `AdaptedSkill`, `AdaptedRule`, `AdaptedExtensionStub`, `MCPServerConfig`, `ConversionDiagnostic`, `MaterializeReport`).
   - Two `Protocol` contracts: `EcosystemAdapter` (static conversion into `VoltBundle`) and `ToolAdapter` (runtime bridging into `ToolSpec`).
2. Keep only open, dependency-free standards built into `volt` core:
   - Static open standards: `AgentSkillsAdapter` (`SKILL.md` / `skill-package.json`) and `MCPJsonAdapter` (`.mcp.json` / `mcp.json` with literal credential redaction and shell-expansion rejection).
   - Runtime zero-dep tool bridges: `ToolSpecPassthroughAdapter`, `SchemaDictToolAdapter`, `DuckTypedToolAdapter`, and `CallableToolAdapter`.
3. Discover ecosystem- and technology-specific converters lazily via Python entry points (`volt.adapters`) in `AdapterRegistry.discover_entry_points()`, keeping vendor adapters in [`newnol/volt-extensions`](https://github.com/newnol/volt-extensions) or third-party packages.

## Consequences

- `HarnessAgent` remains completely unchanged with `+0.0` prompt overhead when adapters or converted rules are not activated.
- Converted skills and rules materialize lazily as `.volt/skills/<slug>/SKILL.md` (progressive disclosure) and sanitized `.volt/mcp.json` rather than bloating every system prompt turn.
- Supporting any future standard (e.g., A2A agent cards, GraphQL schemas, WASM tools) requires zero changes to `volt` core: ship a small package exposing an `EcosystemAdapter` or `ToolAdapter` via the `volt.adapters` entry-point group.
