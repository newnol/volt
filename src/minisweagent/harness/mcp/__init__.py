"""Optional Model Context Protocol (MCP) integration package."""

from minisweagent.harness.mcp.client import MCPClient, MCPToolSchema, wrap_untrusted_mcp_output
from minisweagent.harness.mcp.config import MCPServerConfig, load_mcp_configs
from minisweagent.harness.mcp.extension import MCPManager, create_mcp_extension
from minisweagent.harness.mcp.transport import (
    MCPTransportError,
    StdioMCPTransport,
    StreamableHTTPMCPTransport,
)

__all__ = [
    "MCPClient",
    "MCPManager",
    "MCPServerConfig",
    "MCPToolSchema",
    "MCPTransportError",
    "StdioMCPTransport",
    "StreamableHTTPMCPTransport",
    "create_mcp_extension",
    "load_mcp_configs",
    "wrap_untrusted_mcp_output",
]
