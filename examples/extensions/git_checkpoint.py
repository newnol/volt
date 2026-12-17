"""Example state extension: records git repository checkpoints at task start and after mutating tools."""

from __future__ import annotations

import subprocess
from pathlib import Path

from minisweagent.harness.extensions import ExtensionAPI, ExtensionManifest, Permission
from minisweagent.harness.hooks import HookContext, HookType

MANIFEST = ExtensionManifest(
    name="git-checkpoint",
    version="1.0.0",
    description="Captures lightweight git HEAD and working-tree status snapshots during task execution.",
    permissions={Permission.HOOKS_READ, Permission.SESSION_WRITE},
    load_priority=50,
)


def _git_snapshot(cwd: Path) -> dict[str, str]:
    try:
        head = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "-C", str(cwd), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
        ).stdout.strip()
        return {"git_repo": "true", "head": head, "status": status[:1000]}
    except Exception:
        return {"git_repo": "false", "head": "", "status": ""}


def activate(api: ExtensionAPI) -> None:
    """Record git snapshots into session custom entries and agent metadata."""

    def on_task_start(_event: object, ctx: HookContext) -> None:
        snap = _git_snapshot(ctx.cwd)
        if ctx.session is not None:
            ctx.session.append_custom("git_checkpoint_start", snap)
        elif ctx.agent is not None:
            ctx.agent.extra_template_vars["git_checkpoint_start"] = snap

    def on_tool_result(event: object, ctx: HookContext) -> None:
        snap = _git_snapshot(ctx.cwd)
        if ctx.session is not None:
            ctx.session.append_custom("git_checkpoint_step", snap)

    api.on(HookType.TASK_START, on_task_start, read_only=True)
    api.on(HookType.TOOL_RESULT, on_tool_result, read_only=True)
