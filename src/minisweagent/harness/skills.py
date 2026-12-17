"""Agent Skills (SKILL.md) discovery, validation, compatibility checking, and lazy activation."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pathspec
import yaml
from pydantic import BaseModel, Field

MAX_SKILL_NAME_LENGTH = 64
MAX_SKILL_DESCRIPTION_LENGTH = 1024
_SKILL_NAME_RE = re.compile(r"^[a-z0-9-]+$")
_IGNORE_FILES = (".gitignore", ".ignore")


class SkillMetadata(BaseModel):
    """Parsed and validated SKILL.md frontmatter metadata."""

    name: str
    description: str
    license: str = ""
    compatibility: dict[str, Any] | str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    allowed_tools: list[str] = Field(default_factory=list)
    disable_model_invocation: bool = False


@dataclass
class SkillDiagnostic:
    """Validation, compatibility, or collision diagnostic emitted during skill discovery."""

    path: Path
    severity: str  # "info" | "warning" | "error"
    code: str
    message: str


@dataclass
class Skill:
    """Lightweight metadata descriptor for a discovered skill (body stays unloaded until activation)."""

    metadata: SkillMetadata
    file_path: Path
    base_dir: Path
    scope: str  # "user" | "project" | "package" | "explicit"
    compatible: bool = True
    compatibility_reasons: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.metadata.name

    @property
    def description(self) -> str:
        return self.metadata.description


@dataclass
class ActivatedSkill:
    """Full skill instructions loaded lazily on explicit invocation."""

    name: str
    description: str
    base_dir: Path
    file_path: Path
    instructions: str
    args: str = ""
    supporting_files: list[str] = field(default_factory=list)
    allowed_tools: list[str] = field(default_factory=list)


def validate_skill_name(name: str) -> list[str]:
    """Validate skill name against the Agent Skills specification."""
    errors: list[str] = []
    if not isinstance(name, str) or not name.strip():
        return ["name is required"]
    if len(name) > MAX_SKILL_NAME_LENGTH:
        errors.append(f"name exceeds {MAX_SKILL_NAME_LENGTH} characters ({len(name)})")
    if not _SKILL_NAME_RE.match(name):
        errors.append("name must contain only lowercase a-z, 0-9, and hyphens")
    if name.startswith("-") or name.endswith("-"):
        errors.append("name must not start or end with a hyphen")
    if "--" in name:
        errors.append("name must not contain consecutive hyphens")
    return errors


def validate_skill_description(description: Any) -> list[str]:
    """Validate skill description against the Agent Skills specification."""
    if not isinstance(description, str) or not description.strip():
        return ["description is required"]
    if len(description) > MAX_SKILL_DESCRIPTION_LENGTH:
        return [f"description exceeds {MAX_SKILL_DESCRIPTION_LENGTH} characters ({len(description)})"]
    return []


def parse_skill_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Split YAML frontmatter from Markdown body in a SKILL.md document."""
    normalized = text.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        return {}, normalized
    end_idx = normalized.find("\n---", 4)
    if end_idx == -1:
        return {}, normalized
    raw_yaml = normalized[4:end_idx]
    rest = normalized[end_idx + 4 :]
    if rest.startswith("\n"):
        rest = rest[1:]
    parsed = yaml.safe_load(raw_yaml) or {}
    if not isinstance(parsed, dict):
        raise ValueError("SKILL.md frontmatter must be a YAML mapping")
    return parsed, rest


def check_skill_compatibility(compatibility: dict[str, Any] | str | None) -> tuple[bool, list[str]]:
    """Evaluate structured compatibility constraints (os, min_python, requires_bins, requires_env)."""
    if not compatibility or isinstance(compatibility, str):
        return True, []

    reasons: list[str] = []
    if allowed_os := compatibility.get("os"):
        os_list = [str(x).lower() for x in (allowed_os if isinstance(allowed_os, list) else [allowed_os])]
        current_sys = platform.system().lower()
        aliases = {current_sys, sys.platform.lower()}
        if current_sys == "darwin":
            aliases.add("macos")
        if not (aliases & set(os_list)):
            reasons.append(f"requires OS in {os_list}, running on {current_sys}")

    if min_py := compatibility.get("min_python"):
        parts = tuple(int(p) for p in str(min_py).split(".")[:3])
        if sys.version_info[: len(parts)] < parts:
            reasons.append(f"requires Python >= {min_py}")

    if req_bins := compatibility.get("requires_bins"):
        bins = req_bins if isinstance(req_bins, list) else [req_bins]
        missing_bins = [b for b in bins if not shutil.which(str(b))]
        if missing_bins:
            reasons.append(f"missing executables: {', '.join(missing_bins)}")

    if req_env := compatibility.get("requires_env"):
        env_keys = req_env if isinstance(req_env, list) else [req_env]
        missing_env = [k for k in env_keys if not os.environ.get(str(k))]
        if missing_env:
            reasons.append(f"missing environment variables: {', '.join(missing_env)}")

    return len(reasons) == 0, reasons


def load_skill_file(file_path: Path, *, scope: str = "explicit") -> tuple[Skill | None, list[SkillDiagnostic]]:
    """Parse and validate a single SKILL.md file without caching its full Markdown body."""
    diagnostics: list[SkillDiagnostic] = []
    try:
        raw_text = file_path.read_text(encoding="utf-8")
        frontmatter, _ = parse_skill_frontmatter(raw_text)
    except Exception as exc:
        diagnostics.append(
            SkillDiagnostic(
                path=file_path,
                severity="error",
                code="invalid_frontmatter",
                message=f"Failed to parse SKILL.md: {exc}",
            )
        )
        return None, diagnostics

    name = frontmatter.get("name") or file_path.parent.name
    name_errors = validate_skill_name(str(name))
    desc_errors = validate_skill_description(frontmatter.get("description"))
    if name_errors or desc_errors:
        diagnostics.append(
            SkillDiagnostic(
                path=file_path,
                severity="error",
                code="invalid_skill_spec",
                message="; ".join(name_errors + desc_errors),
            )
        )
        return None, diagnostics

    raw_allowed = frontmatter.get("allowed-tools") or frontmatter.get("allowed_tools") or []
    if isinstance(raw_allowed, str):
        allowed_tools = [t.strip() for t in re.split(r"[\s,]+", raw_allowed) if t.strip()]
    elif isinstance(raw_allowed, list):
        allowed_tools = [str(t) for t in raw_allowed]
    else:
        allowed_tools = []

    raw_meta = frontmatter.get("metadata")
    meta_dict = dict(raw_meta) if isinstance(raw_meta, dict) else {}

    metadata = SkillMetadata(
        name=str(name),
        description=str(frontmatter["description"]).strip(),
        license=str(frontmatter.get("license") or ""),
        compatibility=frontmatter.get("compatibility"),
        metadata=meta_dict,
        allowed_tools=allowed_tools,
        disable_model_invocation=bool(frontmatter.get("disable-model-invocation", False)),
    )
    compatible, reasons = check_skill_compatibility(metadata.compatibility)
    if not compatible:
        diagnostics.append(
            SkillDiagnostic(
                path=file_path,
                severity="warning",
                code="incompatible_skill",
                message=f"Skill '{metadata.name}' incompatible: {'; '.join(reasons)}",
            )
        )

    return (
        Skill(
            metadata=metadata,
            file_path=file_path.resolve(),
            base_dir=file_path.resolve().parent,
            scope=scope,
            compatible=compatible,
            compatibility_reasons=reasons,
        ),
        diagnostics,
    )


def _build_ignore_spec(root: Path, directory: Path) -> pathspec.PathSpec | None:
    patterns: list[str] = []
    rel_dir = directory.relative_to(root)
    prefix = "" if str(rel_dir) == "." else f"{rel_dir.as_posix()}/"
    for name in _IGNORE_FILES:
        ignore_file = directory / name
        if ignore_file.is_file():
            for line in ignore_file.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                if stripped.startswith("!"):
                    patterns.append(f"!{prefix}{stripped[1:].lstrip('/')}")
                else:
                    patterns.append(f"{prefix}{stripped.lstrip('/')}")
    if not patterns:
        return None
    return pathspec.PathSpec.from_lines("gitignore", patterns)


class SkillManager:
    """Discovers, validates, catalogs, and lazily activates SKILL.md skills."""

    def __init__(self) -> None:
        self.skills: dict[str, Skill] = {}
        self.diagnostics: list[SkillDiagnostic] = []
        self.activated_history: list[str] = []

    def add_skill(self, skill: Skill) -> bool:
        if skill.name in self.skills:
            existing = self.skills[skill.name]
            self.diagnostics.append(
                SkillDiagnostic(
                    path=skill.file_path,
                    severity="warning",
                    code="name_collision",
                    message=f"Skill '{skill.name}' ignored; already loaded from '{existing.file_path}'",
                )
            )
            return False
        self.skills[skill.name] = skill
        return True

    def discover_directory(self, directory: Path, *, scope: str = "user") -> list[Skill]:
        """Recursively discover SKILL.md roots and skill packages under `directory`."""
        loaded: list[Skill] = []
        root = directory.resolve()
        if not root.is_dir():
            return loaded

        # Support skill package manifest (`skill-package.json` pointing to skill subdirs).
        package_file = root / "skill-package.json"
        if package_file.is_file():
            try:
                pkg_data = json.loads(package_file.read_text(encoding="utf-8"))
                for rel_skill in pkg_data.get("skills", []):
                    candidate = (root / str(rel_skill)).resolve()
                    skill_file = candidate / "SKILL.md" if candidate.is_dir() else candidate
                    if skill_file.is_file():
                        skill, diags = load_skill_file(skill_file, scope="package")
                        self.diagnostics.extend(diags)
                        if skill is not None and self.add_skill(skill):
                            loaded.append(skill)
            except Exception as exc:
                self.diagnostics.append(
                    SkillDiagnostic(
                        path=package_file,
                        severity="error",
                        code="invalid_package",
                        message=f"Failed to read skill-package.json: {exc}",
                    )
                )

        def _walk(current: Path, specs: list[pathspec.PathSpec]) -> None:
            local_spec = _build_ignore_spec(root, current)
            active_specs = [*specs, local_spec] if local_spec is not None else specs
            skill_md = current / "SKILL.md"
            if skill_md.is_file():
                rel_posix = skill_md.relative_to(root).as_posix()
                if not any(sp.match_file(rel_posix) for sp in active_specs):
                    skill, diags = load_skill_file(skill_md, scope=scope)
                    self.diagnostics.extend(diags)
                    if skill is not None and self.add_skill(skill):
                        loaded.append(skill)
                # Skill root stops deeper recursion per Agent Skills spec.
                return

            for child in sorted(current.iterdir(), key=lambda p: p.name):
                if child.name.startswith(".") or child.name in ("__pycache__", "node_modules"):
                    continue
                if child.is_dir():
                    rel_dir = f"{child.relative_to(root).as_posix()}/"
                    if any(sp.match_file(rel_dir) for sp in active_specs):
                        continue
                    _walk(child, active_specs)

        _walk(root, [])
        return loaded

    def discover_standard_locations(
        self,
        *,
        cwd: Path,
        user_config_dir: Path | None = None,
        project_trusted: bool = False,
        extra_dirs: list[Path] | None = None,
    ) -> list[Skill]:
        """Discover skills across user directories, trusted project directories, and explicit dirs."""
        discovered: list[Skill] = []
        user_base = user_config_dir or (Path.home() / ".config" / "mini-agent")
        for user_dir in (user_base / "skills", Path.home() / ".agents" / "skills"):
            discovered.extend(self.discover_directory(user_dir, scope="user"))

        project_dirs = [cwd / ".mini-agent" / "skills", cwd / ".agents" / "skills"]
        for proj_dir in project_dirs:
            if proj_dir.is_dir():
                if not project_trusted:
                    self.diagnostics.append(
                        SkillDiagnostic(
                            path=proj_dir,
                            severity="warning",
                            code="untrusted_project",
                            message=f"Skipped project skills in '{proj_dir}' because project is not trusted.",
                        )
                    )
                else:
                    discovered.extend(self.discover_directory(proj_dir, scope="project"))

        for extra in extra_dirs or []:
            discovered.extend(self.discover_directory(extra, scope="explicit"))
        return discovered

    def list_eligible_for_model(self) -> list[Skill]:
        """Return compatible skills allowed for automatic model routing."""
        return [
            skill
            for skill in self.skills.values()
            if skill.compatible and not skill.metadata.disable_model_invocation
        ]

    def render_catalog(self) -> str:
        """Render a compact lazy routing catalog (names + descriptions only, never full bodies)."""
        eligible = self.list_eligible_for_model()
        if not eligible:
            return ""
        lines = [
            "<available_skills>",
            "Invoke `activate_skill` with a skill `name` only when a task matches its description.",
        ]
        for skill in eligible:
            lines.append(
                f'  <skill name="{skill.name}" path="{skill.file_path}">{skill.description}</skill>'
            )
        lines.append("</available_skills>")
        return "\n".join(lines)

    def activate(self, name: str, args: str = "") -> ActivatedSkill:
        """Lazily load full SKILL.md instructions and list supporting files on demand."""
        if name not in self.skills:
            available = ", ".join(sorted(self.skills)) or "(none)"
            raise KeyError(f"Unknown skill '{name}'. Available skills: {available}")
        skill = self.skills[name]
        if not skill.compatible:
            raise RuntimeError(
                f"Skill '{name}' is incompatible in this environment: {'; '.join(skill.compatibility_reasons)}"
            )
        raw_text = skill.file_path.read_text(encoding="utf-8")
        _, body = parse_skill_frontmatter(raw_text)
        instructions = body.strip()
        if args.strip():
            instructions = f"{instructions}\n\n## Invocation Arguments\n{args.strip()}"

        supporting: list[str] = []
        for sub in ("scripts", "references", "assets"):
            sub_dir = skill.base_dir / sub
            if sub_dir.is_dir():
                for item in sorted(sub_dir.rglob("*")):
                    if item.is_file():
                        supporting.append(item.relative_to(skill.base_dir).as_posix())

        self.activated_history.append(name)
        return ActivatedSkill(
            name=skill.name,
            description=skill.description,
            base_dir=skill.base_dir,
            file_path=skill.file_path,
            instructions=instructions,
            args=args,
            supporting_files=supporting,
            allowed_tools=list(skill.metadata.allowed_tools),
        )
