"""Built-in developer tools (bash, read_file, write_file, edit_file, search_code, activate_skill)."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from minisweagent.harness.skills import SkillManager
from minisweagent.harness.tools import ToolPermission, ToolRegistry, ToolSpec, tool


def _resolve_safe_path(path_str: str, workspace_root: Path | None) -> Path:
    base = workspace_root.resolve() if workspace_root is not None else Path.cwd().resolve()
    candidate = Path(path_str)
    resolved = candidate.resolve() if candidate.is_absolute() else (base / candidate).resolve()
    if workspace_root is not None and not resolved.is_relative_to(base):
        raise PermissionError(f"Path '{path_str}' escapes workspace root '{base}'")
    return resolved


def register_builtin_tools(
    registry: ToolRegistry,
    *,
    workspace_root: Path | None = None,
    skill_manager: SkillManager | None = None,
    allow_file_writes: bool = True,
) -> list[ToolSpec]:
    """Register standard developer tools onto `registry` (respecting bash_only mode)."""
    registry.register_bash_placeholder()
    if registry.bash_only:
        return registry.list_tools()

    registered: list[ToolSpec] = [registry.get("bash")]  # type: ignore[list-item]

    @tool(
        name="read_file",
        description="Read a UTF-8 text file with optional 1-based line bounds.",
        read_only=True,
        permission=ToolPermission.ALLOW,
        source="builtin",
    )
    def read_file(path: str, start_line: int = 1, end_line: int = 400) -> dict[str, Any]:
        target = _resolve_safe_path(path, workspace_root)
        if not target.is_file():
            return {"output": f"File not found: {path}", "returncode": 1, "is_error": True}
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, start_line)
        end = min(len(lines), max(start, end_line))
        numbered = [f"{idx}: {lines[idx - 1]}" for idx in range(start, end + 1)]
        footer = f"\n... ({len(lines) - end} more lines)" if end < len(lines) else ""
        return {"output": "\n".join(numbered) + footer, "returncode": 0, "is_error": False}

    @tool(
        name="write_file",
        description="Create or overwrite a UTF-8 file at path.",
        read_only=False,
        permission=ToolPermission.ALLOW if allow_file_writes else ToolPermission.DENY,
        source="builtin",
    )
    def write_file(path: str, content: str) -> dict[str, Any]:
        target = _resolve_safe_path(path, workspace_root)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {"output": f"Wrote {len(content)} bytes to {path}", "returncode": 0, "is_error": False}

    @tool(
        name="edit_file",
        description="Replace an exact unique target string inside an existing UTF-8 file.",
        read_only=False,
        permission=ToolPermission.ALLOW if allow_file_writes else ToolPermission.DENY,
        source="builtin",
    )
    def edit_file(path: str, target: str, replacement: str) -> dict[str, Any]:
        resolved = _resolve_safe_path(path, workspace_root)
        if not resolved.is_file():
            return {"output": f"File not found: {path}", "returncode": 1, "is_error": True}
        text = resolved.read_text(encoding="utf-8", errors="replace")
        count = text.count(target)
        if count == 0:
            return {"output": f"Target string not found in {path}", "returncode": 1, "is_error": True}
        if count > 1:
            return {
                "output": f"Target string matched {count} times in {path}; provide more context.",
                "returncode": 1,
                "is_error": True,
            }
        resolved.write_text(text.replace(target, replacement, 1), encoding="utf-8")
        return {"output": f"Updated {path}", "returncode": 0, "is_error": False}

    @tool(
        name="search_code",
        description="Search for a regex or literal pattern across files in the workspace.",
        read_only=True,
        permission=ToolPermission.ALLOW,
        source="builtin",
    )
    def search_code(pattern: str, path: str = ".", max_results: int = 50) -> dict[str, Any]:
        search_root = _resolve_safe_path(path, workspace_root)
        if not search_root.exists():
            return {"output": f"Path not found: {path}", "returncode": 1, "is_error": True}
        cap = max(1, min(max_results, 200))
        if rg_bin := shutil.which("rg"):
            proc = subprocess.run(
                [rg_bin, "--line-number", "--no-heading", "--max-count", str(cap), pattern, str(search_root)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            lines = proc.stdout.splitlines()[:cap]
            return {"output": "\n".join(lines) or "(no matches)", "returncode": 0, "is_error": False}

        regex = re.compile(pattern)
        matches: list[str] = []
        files = [search_root] if search_root.is_file() else sorted(search_root.rglob("*"))
        for file_path in files:
            if not file_path.is_file() or any(p.startswith(".") for p in file_path.parts):
                continue
            for idx, line in enumerate(file_path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if regex.search(line):
                    matches.append(f"{file_path}:{idx}:{line}")
                    if len(matches) >= cap:
                        return {"output": "\n".join(matches), "returncode": 0, "is_error": False}
        return {"output": "\n".join(matches) or "(no matches)", "returncode": 0, "is_error": False}

    for spec in (read_file, write_file, edit_file, search_code):
        registry.register(spec, replace=True)
        registered.append(spec)

    if skill_manager is not None:

        @tool(
            name="activate_skill",
            description="Load full instructions and supporting files for a skill listed in <available_skills>.",
            read_only=True,
            permission=ToolPermission.ALLOW,
            source="builtin",
        )
        def activate_skill(name: str, args: str = "") -> dict[str, Any]:
            activated = skill_manager.activate(name, args=args)
            files_block = (
                "\n".join(f"- {f}" for f in activated.supporting_files)
                if activated.supporting_files
                else "(none)"
            )
            body = (
                f'<skill name="{activated.name}" base_dir="{activated.base_dir}">\n'
                f"{activated.instructions}\n\n"
                f"## Supporting Files\n{files_block}\n"
                "</skill>"
            )
            return {
                "output": body,
                "returncode": 0,
                "is_error": False,
                "extra": {"skill_name": activated.name, "base_dir": str(activated.base_dir)},
            }

        registry.register(activate_skill, replace=True)
        registered.append(activate_skill)

    return registered
