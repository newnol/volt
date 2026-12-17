# Adapters & Converters

Volt keeps `HarnessAgent` minimal (`+0.0` overhead in `minimal` profile) while letting you adapt external plugins, skills, rules, OpenAPI specs, MCP configs, and third-party Python tools into native Volt primitives.

## Architecture Overview

Every external artifact maps into one compact **Canonical Intermediate Representation** ([`adapters.py`](https://github.com/newnol/volt/blob/main/src/minisweagent/harness/adapters.py)):

- `AdaptedSkill` / `AdaptedRule` -> lazily materialized as `.volt/skills/<slug>/SKILL.md` (no system prompt bloat until activated).
- `MCPServerConfig` -> merged safely into `.volt/mcp.json` (literal credentials scrubbed via `SecretRedactor`, `!cmd` shell expansions rejected).
- `AdaptedExtensionStub` -> written under `.volt/extensions/<name>/` (inspectable Python + `manifest.json`).
- Runtime tools -> adapted on the fly via `adapt_tool()` into `ToolSpec` without importing external frameworks.

Volt core ships built-in adapters for open standards (`agentskills`, `mcp-json`) plus zero-dependency runtime `ToolAdapter`s. Vendor and protocol converters (`claude-code`, `cursor`, `pi-mono`, `codex-gemini`, `openapi`) live in [`newnol/volt-extensions`](https://github.com/newnol/volt-extensions) and register automatically via `volt.adapters` entry points.

---

## CLI Usage (`volt adapt`)

```bash
# List built-in and installed entry-point adapters
volt adapt list

# Preview detection & conversion without writing files
volt adapt inspect /path/to/external-plugin

# Dry-run conversion to inspect target paths under .volt/
volt adapt convert /path/to/external-plugin --to . --dry-run

# Materialize skills, rules, MCP servers, and extensions into ./.volt/
volt adapt convert /path/to/external-plugin --to .
```

After materializing `.volt/` artifacts, trust and inspect the workspace normally:

```bash
volt ext list
volt skill list --approve
```

---

## Runtime Tool Bridging (`adapt_tool` & `create_session`)

`volt.create_session(tools=[...])` automatically runs `adapt_tool()` on each item, accepting:

1. **Native `ToolSpec`** (created directly or with `@tool`).
2. **Typed Python functions**:
   ```python
   def lookup_ticket(ticket_id: str) -> str:
       """Fetch ticket status by ID."""
       return f"Ticket {ticket_id}: open"
   ```
3. **OpenAI or Anthropic tool schema dicts** via `adapt_tool(schema_dict, handler=fn)`:
   ```python
   from volt import adapt_tool

   spec = adapt_tool(
       {
           "name": "ping_service",
           "description": "Ping an internal endpoint",
           "input_schema": {
               "type": "object",
               "properties": {"host": {"type": "string"}},
               "required": ["host"],
           },
       },
       handler=lambda host: f"pong:{host}",
   )
   ```
4. **Duck-typed external tool instances** (objects exposing `.name`, `.description`, optional `.args_schema`, and `.invoke` / `._run` / `.run`, such as LangChain/CrewAI/PydanticAI tools) without installing those frameworks in Volt core.

---

## Writing a Custom Adapter for Future Technologies

Implement `EcosystemAdapter` (static conversion) or `ToolAdapter` (runtime objects) and expose it via `[project.entry-points."volt.adapters"]`:

```python
from pathlib import Path
from volt import AdaptedSkill, VoltBundle


class MyProtocolAdapter:
    name = "my-protocol"
    description = "Converts my-protocol.json manifests into Volt skills"
    priority = 50

    def detect(self, source: Path) -> bool:
        return (source / "my-protocol.json").is_file() if source.is_dir() else source.name == "my-protocol.json"

    def convert(self, source: Path) -> VoltBundle:
        return VoltBundle(
            source_format=self.name,
            source_path=str(source.resolve()),
            skills=[
                AdaptedSkill(
                    name="my-protocol-helper",
                    description="Converted workflow from my-protocol.json",
                    instructions="Follow the converted workflow instructions.",
                )
            ],
        )
```

In your `pyproject.toml`:

```toml
[project.entry-points."volt.adapters"]
my-protocol = "my_pkg.adapter:MyProtocolAdapter"
```

Once installed in the same Python environment, `volt adapt list`, `volt adapt inspect`, and `volt adapt convert` discover it automatically.
