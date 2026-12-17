# ADR 0005: Optional MCP Extension with Per-Tool Permissions and Untrusted Output Framing

- **Status**: Accepted
- **Date**: 2026-12-17

## Context
Bundling MCP as a mandatory core dependency bloats the minimal harness, while connecting unchecked remote MCP servers exposes the agent to prompt injection and unintended side effects or credential theft.

## Decision
Implement MCP as an optional built-in extension (`MCPExtension`) using Python stdlib (`subprocess`, `urllib.request`, `json`) plus `jsonschema`, supporting both `stdio` (argument list, never `shell=True`) and `streamable-http` JSON-RPC 2.0 servers. Enforce:
- Project `.mini-agent/mcp.json` loading requires `ProjectTrustManager` approval and cannot direct user-level credential files to non-loopback URLs.
- Default `ToolPermission.CONFIRM` on remote tools unless explicitly configured.
- `direct` (`mcp__<server>__<tool>`) vs `deferred` (`mcp_tool_search`) exposure modes.
- Mandatory `<untrusted_mcp_output>` boundary wrapping and tag-escape neutralization on all remote tool output.

## Consequences
- Minimal profile pays zero dependency or prompt-token cost for MCP.
- Remote tool responses are explicitly marked untrusted data, mitigating indirect prompt injection.
