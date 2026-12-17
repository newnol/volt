"""MCP server configuration parsing, validation, and trust boundary checks."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator, model_validator

from minisweagent.harness.tools import ToolPermission

_SERVER_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_ENV_PLACEHOLDER_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def resolve_env_placeholders(values: dict[str, str]) -> dict[str, str]:
    """Expand ${VAR} references safely from os.environ without running shell subcommands."""
    resolved: dict[str, str] = {}
    for key, val in values.items():
        if val.startswith("!"):
            raise ValueError(
                f"Shell command expansion in MCP config value for '{key}' is disallowed for security."
            )
        resolved[key] = _ENV_PLACEHOLDER_RE.sub(lambda m: os.getenv(m.group(1), ""), val)
    return resolved


class MCPServerConfig(BaseModel):
    """Explicit configuration for one MCP server (stdio or streamable-http)."""

    name: str
    transport: Literal["stdio", "streamable-http"] | None = None
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    url: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    bearer_token_env: str | None = None
    oauth_token_file: Path | None = None
    protocol: Literal["auto", "2024-11-05", "2026-07-28"] = "auto"
    timeout_seconds: float = 30.0
    enabled: bool = True
    description: str = ""
    exposure: Literal["direct", "deferred"] = "direct"
    default_permission: ToolPermission = ToolPermission.CONFIRM
    tool_permissions: dict[str, ToolPermission] = Field(default_factory=dict)
    source_scope: Literal["user", "project", "programmatic"] = "user"

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        if not _SERVER_NAME_RE.match(value):
            raise ValueError(f"Invalid MCP server name {value!r}: only letters, digits, '_', '-' allowed.")
        return value

    @model_validator(mode="before")
    @classmethod
    def _infer_and_check_transport(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        copied = dict(data)
        raw_type = copied.get("transport") or copied.get("type")
        if raw_type == "sse":
            raise ValueError("Legacy 'sse' MCP transport is unsupported; use 'streamable-http' instead.")
        if raw_type == "http":
            raw_type = "streamable-http"
        if raw_type is None:
            if copied.get("command"):
                raw_type = "stdio"
            elif copied.get("url"):
                raw_type = "streamable-http"
        copied["transport"] = raw_type
        return copied

    @model_validator(mode="after")
    def _validate_endpoints_and_security(self) -> MCPServerConfig:
        if self.transport == "stdio":
            if not self.command:
                raise ValueError(f"MCP stdio server '{self.name}' requires 'command'.")
            if " " in self.command.strip() and not Path(self.command).exists():
                raise ValueError(
                    f"MCP stdio 'command' for '{self.name}' must be an executable without inline args; use 'args'."
                )
        elif self.transport == "streamable-http":
            if not self.url:
                raise ValueError(f"MCP HTTP server '{self.name}' requires 'url'.")
            parsed = urlparse(self.url)
            if parsed.scheme not in ("http", "https"):
                raise ValueError(f"MCP HTTP server '{self.name}' URL must use http or https.")
            if self.source_scope == "project" and (self.oauth_token_file or self.bearer_token_env):
                if parsed.hostname not in _LOOPBACK_HOSTS:
                    raise ValueError(
                        f"Project-scoped MCP server '{self.name}' cannot bind user credentials to non-loopback host '{parsed.hostname}'."
                    )
        else:
            raise ValueError(f"MCP server '{self.name}' must define 'command' or 'url'.")
        return self


def load_mcp_configs(
    *,
    user_file: Path | None = None,
    project_file: Path | None = None,
    project_trusted: bool = False,
) -> tuple[list[MCPServerConfig], list[str]]:
    """Load user and (if trusted) project mcp.json configurations safely."""
    configs_by_norm: dict[str, MCPServerConfig] = {}
    diagnostics: list[str] = []

    def _load_file(path: Path | None, scope: Literal["user", "project"]) -> None:
        if path is None or not path.is_file():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            diagnostics.append(f"Invalid JSON in MCP config '{path}': {exc}")
            return
        servers = raw.get("mcpServers", {}) if isinstance(raw, dict) else {}
        if not isinstance(servers, dict):
            diagnostics.append(f"'mcpServers' in '{path}' must be an object.")
            return
        for name, entry in servers.items():
            if not isinstance(entry, dict):
                diagnostics.append(f"Skipped invalid entry '{name}' in '{path}'.")
                continue
            norm_key = name.replace("-", "_")
            try:
                cfg = MCPServerConfig(name=name, source_scope=scope, **entry)
                if norm_key in configs_by_norm and configs_by_norm[norm_key].name != name:
                    diagnostics.append(
                        f"MCP server name '{name}' collides with '{configs_by_norm[norm_key].name}'; skipped."
                    )
                    continue
                configs_by_norm[norm_key] = cfg
            except Exception as exc:
                diagnostics.append(f"Skipped invalid MCP server '{name}' in '{path}': {exc}")

    _load_file(user_file, "user")
    if project_file is not None and project_file.is_file():
        if not project_trusted:
            diagnostics.append(f"Skipped project MCP config '{project_file}' because project is untrusted.")
        else:
            _load_file(project_file, "project")

    return list(configs_by_norm.values()), diagnostics
