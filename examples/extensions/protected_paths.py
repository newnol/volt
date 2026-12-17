"""Example security extension: blocks writes or edits to sensitive files (.env, .git/config, SSH keys)."""

from __future__ import annotations

import re

from minisweagent.harness.extensions import ExtensionAPI, ExtensionManifest, Permission
from minisweagent.harness.hooks import HookType, ToolCallEvent, ToolDecision

MANIFEST = ExtensionManifest(
    name="protected-paths",
    version="1.0.0",
    description="Protects sensitive config, credential, and VCS metadata paths from accidental modification.",
    permissions={Permission.HOOKS_MUTATE},
    fail_closed_gates=True,
    load_priority=15,
)

_PROTECTED_PATH_RE = re.compile(
    r"(^|/)(?:\.env(?:\.[^/\s]+)?|\.git/config|id_rsa|id_ed25519|\.ssh/|secrets?\.(?:json|ya?ml))(?:\s|$|['\"])"
)
_WRITE_REDIRECT_RE = re.compile(r"(?:>>?|tee\s+|cp\s+\S+\s+|mv\s+\S+\s+|rm\s+[^\n]*)\s*([^\s;|&]+)")


def activate(api: ExtensionAPI) -> None:
    """Register fail-closed TOOL_CALL check against protected paths."""

    def guard_paths(event: ToolCallEvent) -> ToolDecision:
        tool_name = str(event.action.get("tool_name") or ("bash" if "command" in event.action else ""))
        args = event.action.get("arguments", {})
        candidates: list[str] = []
        if tool_name in ("write_file", "edit_file") and isinstance(args, dict):
            if path_val := args.get("path"):
                candidates.append(str(path_val))
        elif tool_name == "bash":
            cmd = str(event.action.get("command") or (args.get("command") if isinstance(args, dict) else "") or "")
            candidates.extend(_WRITE_REDIRECT_RE.findall(cmd))

        for target in candidates:
            if _PROTECTED_PATH_RE.search(target):
                return ToolDecision(
                    allow=False,
                    reason=f"Blocked write/modification to protected path '{target}'.",
                )
        return ToolDecision(allow=True)

    api.on(HookType.TOOL_CALL, guard_paths, priority=15, fail_closed=True)
