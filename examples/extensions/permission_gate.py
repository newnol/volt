"""Example security extension: fail-closed TOOL_CALL gate blocking destructive shell commands."""

from __future__ import annotations

import re

from minisweagent.harness.extensions import ExtensionAPI, ExtensionManifest, Permission
from minisweagent.harness.hooks import HookType, ToolCallEvent, ToolDecision

MANIFEST = ExtensionManifest(
    name="permission-gate",
    version="1.0.0",
    description="Blocks destructive bash commands such as recursive root deletion, mkfs, or force pushes.",
    permissions={Permission.HOOKS_MUTATE},
    fail_closed_gates=True,
    load_priority=10,
)

_DANGEROUS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("recursive_root_rm", re.compile(r"\brm\s+-[^\s]*r[^\s]*f[^\s]*\s+/(?:\s|$|\*)")),
    ("fork_bomb", re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;")),
    ("mkfs_format", re.compile(r"\bmkfs(?:\.[a-z0-9]+)?\b")),
    ("force_push_main", re.compile(r"\bgit\s+push\b[^\n]*(?:--force|-f)\b[^\n]*\b(?:main|master)\b")),
    ("world_writable_root", re.compile(r"\bchmod\s+-R\s+777\s+/")),
)


def activate(api: ExtensionAPI) -> None:
    """Register a fail-closed TOOL_CALL permission gate."""

    def check_command(event: ToolCallEvent) -> ToolDecision:
        cmd = str(event.action.get("command") or event.action.get("arguments", {}).get("command") or "")
        for rule_id, pattern in _DANGEROUS_PATTERNS:
            if pattern.search(cmd):
                return ToolDecision(
                    allow=False,
                    reason=f"Blocked by permission-gate rule '{rule_id}': {cmd[:120]}",
                )
        return ToolDecision(allow=True)

    api.on(HookType.TOOL_CALL, check_command, priority=10, fail_closed=True)
