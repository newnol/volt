"""Optional MCP extension integrating MCP servers into ExtensionRuntime and ToolRegistry."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from minisweagent.harness.extensions import ExtensionAPI, ExtensionManifest, Permission
from minisweagent.harness.hooks import HookType
from minisweagent.harness.mcp.client import MCPClient, MCPToolSchema
from minisweagent.harness.mcp.config import MCPServerConfig, load_mcp_configs
from minisweagent.harness.tools import ToolPermission, ToolRegistry, ToolSpec

_IDENT_SANITIZE_RE = re.compile(r"[^a-zA-Z0-9_]")


def _sanitize_tool_segment(raw: str) -> str:
    return _IDENT_SANITIZE_RE.sub("_", raw)


def mcp_qualified_tool_name(server_name: str, tool_name: str, existing: set[str]) -> str:
    base = f"mcp__{_sanitize_tool_segment(server_name)}__{_sanitize_tool_segment(tool_name)}"[:64]
    if base not in existing:
        return base
    suffix = hashlib.sha256(f"{server_name}:{tool_name}".encode()).hexdigest()[:6]
    return f"{base[:57]}_{suffix}"


class MCPManager:
    """Coordinates explicit MCP server registration, connection lifecycle, and tool exposure."""

    def __init__(self, tool_registry: ToolRegistry | None = None) -> None:
        self.tool_registry = tool_registry
        self.servers: dict[str, MCPServerConfig] = {}
        self.clients: dict[str, MCPClient] = {}
        self.diagnostics: list[str] = []
        self._deferred_tools: dict[str, tuple[str, MCPToolSchema, ToolPermission]] = {}
        self._registered_tool_names: set[str] = set()
        self.logger = logging.getLogger("minisweagent.harness.mcp")

    def register_server(self, config: MCPServerConfig | dict[str, Any]) -> MCPServerConfig:
        parsed = config if isinstance(config, MCPServerConfig) else MCPServerConfig(**config)
        self.servers[parsed.name] = parsed
        return parsed

    def load_files(
        self,
        *,
        user_file: Path | None = None,
        project_file: Path | None = None,
        project_trusted: bool = False,
    ) -> list[MCPServerConfig]:
        loaded, diags = load_mcp_configs(
            user_file=user_file,
            project_file=project_file,
            project_trusted=project_trusted,
        )
        self.diagnostics.extend(diags)
        for cfg in loaded:
            self.register_server(cfg)
        return loaded

    def connect_all(self) -> dict[str, list[MCPToolSchema]]:
        discovered: dict[str, list[MCPToolSchema]] = {}
        for name, cfg in self.servers.items():
            if not cfg.enabled:
                continue
            client = self.clients.get(name) or MCPClient(cfg)
            try:
                tools = client.connect()
                self.clients[name] = client
                discovered[name] = tools
                self._expose_server_tools(cfg, client, tools)
            except Exception as exc:
                self.diagnostics.append(f"Failed to connect MCP server '{name}': {exc}")
                self.logger.warning("Failed to connect MCP server '%s': %s", name, exc)
                client.close()

        if self._deferred_tools and self.tool_registry is not None and not self.tool_registry.bash_only:
            self._register_deferred_helpers()
        return discovered

    def _expose_server_tools(self, cfg: MCPServerConfig, client: MCPClient, tools: list[MCPToolSchema]) -> None:
        for t in tools:
            perm = cfg.tool_permissions.get(t.name, cfg.default_permission)
            qualified = mcp_qualified_tool_name(cfg.name, t.name, self._registered_tool_names)
            self._registered_tool_names.add(qualified)

            if cfg.exposure == "deferred":
                self._deferred_tools[qualified] = (cfg.name, t, perm)
                continue

            if self.tool_registry is None or self.tool_registry.bash_only:
                continue

            def _make_handler(c: MCPClient, remote_name: str) -> Callable[..., dict[str, Any]]:
                def _handler(**kwargs: Any) -> dict[str, Any]:
                    return c.call_tool(remote_name, kwargs)

                return _handler

            spec = ToolSpec(
                name=qualified,
                description=f"[MCP:{cfg.name}] {t.description}".strip(),
                parameters=t.input_schema,
                handler=_make_handler(client, t.name),
                permission=perm,
                timeout_seconds=cfg.timeout_seconds,
                source="mcp",
            )
            self.tool_registry.register(spec, replace=True)

    def _register_deferred_helpers(self) -> None:
        assert self.tool_registry is not None

        def mcp_tool_search(query: str) -> dict[str, Any]:
            terms = [tok.lower() for tok in query.split() if tok.strip()]
            matches = []
            for qname, (srv, schema, perm) in self._deferred_tools.items():
                haystack = f"{qname} {srv} {schema.name} {schema.description}".lower()
                if not terms or any(term in haystack for term in terms):
                    matches.append(
                        {
                            "tool": qname,
                            "server": srv,
                            "remote_name": schema.name,
                            "description": schema.description,
                            "permission": perm.value,
                            "parameters": schema.input_schema,
                        }
                    )
            return {"output": "[]" if not matches else json.dumps(matches, indent=2), "returncode": 0}

        def mcp_call_deferred(tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
            if tool_name not in self._deferred_tools:
                return {"output": f"Unknown deferred MCP tool '{tool_name}'.", "returncode": 1, "is_error": True}
            srv, schema, perm = self._deferred_tools[tool_name]
            if perm == ToolPermission.DENY:
                return {
                    "output": f"Deferred MCP tool '{tool_name}' is denied by permission policy.",
                    "returncode": -1,
                    "is_error": True,
                    "error_code": "permission_denied",
                }
            client = self.clients.get(srv)
            if client is None:
                return {"output": f"MCP server '{srv}' is not connected.", "returncode": 1, "is_error": True}
            return client.call_tool(schema.name, arguments or {})

        self.tool_registry.register(
            ToolSpec(
                name="mcp_tool_search",
                description="Search deferred MCP tools by keyword and inspect their JSON schemas.",
                parameters={
                    "type": "object",
                    "properties": {"query": {"type": "string", "description": "Keyword query"}},
                    "required": ["query"],
                },
                handler=mcp_tool_search,
                permission=ToolPermission.ALLOW,
                read_only=True,
                source="mcp",
            ),
            replace=True,
        )
        self.tool_registry.register(
            ToolSpec(
                name="mcp_call_deferred",
                description="Invoke a deferred MCP tool discovered via mcp_tool_search.",
                parameters={
                    "type": "object",
                    "properties": {
                        "tool_name": {"type": "string"},
                        "arguments": {"type": "object"},
                    },
                    "required": ["tool_name"],
                },
                handler=mcp_call_deferred,
                permission=ToolPermission.CONFIRM,
                source="mcp",
            ),
            replace=True,
        )

    def close_all(self) -> None:
        for client in self.clients.values():
            client.close()
        self.clients.clear()
        if self.tool_registry is not None:
            self.tool_registry.unregister_source("mcp")
        self._deferred_tools.clear()
        self._registered_tool_names.clear()


def create_mcp_extension(
    *,
    tool_registry: ToolRegistry | None = None,
    servers: list[MCPServerConfig | dict[str, Any]] | None = None,
    user_mcp_file: Path | None = None,
    project_mcp_file: Path | None = None,
    project_trusted: bool = False,
) -> tuple[ExtensionManifest, Callable[[ExtensionAPI], MCPManager]]:
    """Build an optional MCP extension manifest and factory for ExtensionRuntime."""
    manifest = ExtensionManifest(
        name="mcp",
        version="1.0.0",
        description="Optional Model Context Protocol (MCP) client extension",
        permissions={
            Permission.HOOKS_READ,
            Permission.TOOLS_REGISTER,
            Permission.MCP_REGISTER,
            Permission.NETWORK,
        },
    )

    def activate(api: ExtensionAPI) -> MCPManager:
        active_registry = tool_registry or api._runtime.tool_registry
        manager = MCPManager(tool_registry=active_registry)
        manager.load_files(
            user_file=user_mcp_file,
            project_file=project_mcp_file,
            project_trusted=project_trusted,
        )
        for srv in servers or []:
            manager.register_server(srv)
        for _, extra_srv in api._runtime.mcp_servers:
            manager.register_server(extra_srv)

        def _on_session_init(_ev: Any) -> None:
            for _, extra_srv in api._runtime.mcp_servers:
                if extra_srv.name not in manager.servers:
                    manager.register_server(extra_srv)
            manager.connect_all()

        api.on(HookType.SESSION_INIT, _on_session_init, read_only=True)
        api.on(HookType.SESSION_SHUTDOWN, lambda _ev: manager.close_all(), read_only=True)
        return manager

    return manifest, activate
