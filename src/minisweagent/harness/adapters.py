"""Minimal Universal Adapter & Converter protocol for external skills, rules, tools, MCP configs, and plugins."""

from __future__ import annotations

import importlib.metadata
import inspect
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import yaml

from minisweagent.harness.mcp.config import MCPServerConfig
from minisweagent.harness.security import REDACTED_MARKER, SecretRedactor
from minisweagent.harness.skills import (
    MAX_SKILL_DESCRIPTION_LENGTH,
    MAX_SKILL_NAME_LENGTH,
    SkillManager,
    load_skill_file,
    parse_skill_frontmatter,
)
from minisweagent.harness.tools import ToolPermission, ToolSpec, infer_parameters_schema, tool

_SLUG_RE = re.compile(r"[^a-z0-9-]+")
_MULTI_HYPHEN_RE = re.compile(r"-{2,}")
_SENSITIVE_KEY_PART_RE = re.compile(
    r"(API_KEY|KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|PRIVATE_KEY|AUTHORIZATION|AUTH)",
    re.IGNORECASE,
)


def normalize_slug(raw: str, *, fallback: str = "adapted-item") -> str:
    """Normalize any identifier into a valid Volt slug matching ^[a-z0-9-]{1,64}$."""
    cleaned = _SLUG_RE.sub("-", str(raw).strip().lower())
    cleaned = _MULTI_HYPHEN_RE.sub("-", cleaned).strip("-")
    if len(cleaned) > MAX_SKILL_NAME_LENGTH:
        cleaned = cleaned[:MAX_SKILL_NAME_LENGTH].rstrip("-")
    return cleaned or fallback


def _redact_mapping(
    values: dict[str, str],
    redactor: SecretRedactor,
    *,
    location: str,
    diagnostics: list[ConversionDiagnostic],
    source: str,
) -> dict[str, str]:
    sanitized: dict[str, str] = {}
    for key, raw_val in values.items():
        val = str(raw_val)
        if val.startswith("${"):
            sanitized[key] = val
            continue
        scrubbed = redactor.redact_text(val)
        if scrubbed == val and _SENSITIVE_KEY_PART_RE.search(key) and val and val != REDACTED_MARKER:
            scrubbed = REDACTED_MARKER
        if scrubbed != val:
            diagnostics.append(
                ConversionDiagnostic(
                    severity="warning",
                    code="secret_redacted",
                    message=f"Redacted literal credential for '{key}' in {location}; prefer '${{ENV_VAR}}' references.",
                    source=source,
                )
            )
        sanitized[key] = scrubbed
    return sanitized


@dataclass
class ConversionDiagnostic:
    """Structured diagnostic emitted during ecosystem detection, conversion, or adaptation."""

    severity: str  # "info" | "warning" | "error"
    code: str
    message: str
    source: str = ""


@dataclass
class AdaptedSkill:
    """Portable skill representation ready to materialize as a lazy Volt SKILL.md."""

    name: str
    description: str
    instructions: str
    license: str = ""
    allowed_tools: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    supporting_files: dict[str, bytes] = field(default_factory=dict)
    source: str = ""

    def render_skill_md(self) -> str:
        desc = (self.description.strip() or f"Adapted skill: {self.name}")[:MAX_SKILL_DESCRIPTION_LENGTH]
        frontmatter: dict[str, Any] = {
            "name": normalize_slug(self.name),
            "description": desc,
        }
        if self.license:
            frontmatter["license"] = self.license
        if self.allowed_tools:
            frontmatter["allowed-tools"] = list(self.allowed_tools)
        if self.metadata:
            frontmatter["metadata"] = dict(self.metadata)
        yaml_text = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True).strip()
        body = self.instructions.strip()
        return f"---\n{yaml_text}\n---\n\n{body}\n" if body else f"---\n{yaml_text}\n---\n"


@dataclass
class AdaptedRule:
    """Portable project/editor rule representation converted into a lazy Volt SKILL.md."""

    name: str
    description: str
    instructions: str
    globs: list[str] = field(default_factory=list)
    always_apply: bool = False
    source: str = ""

    def to_skill(self) -> AdaptedSkill:
        meta: dict[str, Any] = {
            "kind": "rule",
            "always_apply": self.always_apply,
        }
        if self.globs:
            meta["globs"] = list(self.globs)
        return AdaptedSkill(
            name=normalize_slug(self.name, fallback="adapted-rule"),
            description=self.description or f"Adapted rule ({self.name})",
            instructions=self.instructions,
            metadata=meta,
            source=self.source,
        )


@dataclass
class AdaptedExtensionStub:
    """Portable Volt extension package files emitted by an adapter."""

    name: str
    files: dict[str, str] = field(default_factory=dict)
    description: str = ""
    source: str = ""


@dataclass
class VoltBundle:
    """Canonical intermediate bundle produced by all EcosystemAdapters."""

    source_format: str
    source_path: str
    skills: list[AdaptedSkill] = field(default_factory=list)
    rules: list[AdaptedRule] = field(default_factory=list)
    mcp_servers: list[MCPServerConfig] = field(default_factory=list)
    extensions: list[AdaptedExtensionStub] = field(default_factory=list)
    diagnostics: list[ConversionDiagnostic] = field(default_factory=list)

    def merge(self, other: VoltBundle) -> None:
        """Merge items from `other` into this bundle, deduplicating by normalized name."""
        seen_skills = {normalize_slug(s.name) for s in self.skills}
        for skill in other.skills:
            slug = normalize_slug(skill.name)
            if slug in seen_skills:
                self.diagnostics.append(
                    ConversionDiagnostic(
                        severity="warning",
                        code="duplicate_skill",
                        message=f"Skipped duplicate skill '{slug}' from '{other.source_format}'.",
                        source=skill.source or other.source_path,
                    )
                )
                continue
            seen_skills.add(slug)
            self.skills.append(skill)

        seen_rules = {normalize_slug(r.name, fallback="adapted-rule") for r in self.rules}
        for rule in other.rules:
            slug = normalize_slug(rule.name, fallback="adapted-rule")
            if slug in seen_rules:
                self.diagnostics.append(
                    ConversionDiagnostic(
                        severity="warning",
                        code="duplicate_rule",
                        message=f"Skipped duplicate rule '{slug}' from '{other.source_format}'.",
                        source=rule.source or other.source_path,
                    )
                )
                continue
            seen_rules.add(slug)
            self.rules.append(rule)

        seen_mcp = {srv.name for srv in self.mcp_servers}
        for srv in other.mcp_servers:
            if srv.name in seen_mcp:
                self.diagnostics.append(
                    ConversionDiagnostic(
                        severity="warning",
                        code="duplicate_mcp_server",
                        message=f"Skipped duplicate MCP server '{srv.name}' from '{other.source_format}'.",
                        source=other.source_path,
                    )
                )
                continue
            seen_mcp.add(srv.name)
            self.mcp_servers.append(srv)

        seen_exts = {normalize_slug(e.name, fallback="adapted-ext") for e in self.extensions}
        for ext in other.extensions:
            slug = normalize_slug(ext.name, fallback="adapted-ext")
            if slug in seen_exts:
                self.diagnostics.append(
                    ConversionDiagnostic(
                        severity="warning",
                        code="duplicate_extension",
                        message=f"Skipped duplicate extension '{slug}' from '{other.source_format}'.",
                        source=ext.source or other.source_path,
                    )
                )
                continue
            seen_exts.add(slug)
            self.extensions.append(ext)

        self.diagnostics.extend(other.diagnostics)

    def summary(self) -> dict[str, Any]:
        return {
            "source_format": self.source_format,
            "source_path": self.source_path,
            "counts": {
                "skills": len(self.skills),
                "rules": len(self.rules),
                "mcp_servers": len(self.mcp_servers),
                "extensions": len(self.extensions),
                "diagnostics": len(self.diagnostics),
            },
            "skills": [normalize_slug(s.name) for s in self.skills],
            "rules": [normalize_slug(r.name, fallback="adapted-rule") for r in self.rules],
            "mcp_servers": [s.name for s in self.mcp_servers],
            "extensions": [normalize_slug(e.name, fallback="adapted-ext") for e in self.extensions],
            "diagnostics": [
                {
                    "severity": d.severity,
                    "code": d.code,
                    "message": d.message,
                    "source": d.source,
                }
                for d in self.diagnostics
            ],
        }


@dataclass
class MaterializeReport:
    """Summary of files written or previewed when materializing a VoltBundle."""

    dest: Path
    dry_run: bool
    written: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@runtime_checkable
class EcosystemAdapter(Protocol):
    """Protocol for converting external agent ecosystems/specs into a VoltBundle."""

    name: str
    description: str
    priority: int

    def detect(self, source: Path) -> bool: ...

    def convert(self, source: Path) -> VoltBundle: ...


@runtime_checkable
class ToolAdapter(Protocol):
    """Protocol for bridging runtime external tools into Volt ToolSpec instances."""

    name: str
    description: str

    def can_adapt(self, obj: Any) -> bool: ...

    def adapt(self, obj: Any, *, handler: Callable[..., Any] | None = None) -> ToolSpec: ...


class ToolSpecPassthroughAdapter:
    """Passes native Volt ToolSpec instances through unchanged."""

    name = "volt-toolspec"
    description = "Native Volt ToolSpec passthrough"

    def can_adapt(self, obj: Any) -> bool:
        return isinstance(obj, ToolSpec)

    def adapt(self, obj: Any, *, handler: Callable[..., Any] | None = None) -> ToolSpec:
        if handler is None or obj.handler is handler:
            return obj
        return obj.model_copy(update={"handler": handler})


class CallableToolAdapter:
    """Adapts typed Python functions directly into ToolSpec using signature introspection."""

    name = "python-callable"
    description = "Typed Python callable adapter"

    def can_adapt(self, obj: Any) -> bool:
        if isinstance(obj, (type, ToolSpec)) or not callable(obj):
            return False
        return not any(callable(getattr(obj, a, None)) for a in ("_run", "run", "invoke"))

    def adapt(self, obj: Any, *, handler: Callable[..., Any] | None = None) -> ToolSpec:
        fn = handler or obj
        return tool(source="adapted")(fn)


class SchemaDictToolAdapter:
    """Adapts OpenAI function tool dicts or Anthropic input_schema dicts paired with a handler."""

    name = "llm-schema-dict"
    description = "OpenAI / Anthropic JSON tool schema dict adapter"

    def can_adapt(self, obj: Any) -> bool:
        if not isinstance(obj, dict):
            return False
        if obj.get("type") == "function" and isinstance(obj.get("function"), dict):
            return "name" in obj["function"]
        return "name" in obj and ("input_schema" in obj or "parameters" in obj)

    def adapt(self, obj: Any, *, handler: Callable[..., Any] | None = None) -> ToolSpec:
        if handler is None:
            raise ValueError("Adapting a schema dict requires a non-None `handler` callable.")
        if obj.get("type") == "function" and isinstance(obj.get("function"), dict):
            fn_def = obj["function"]
            name = str(fn_def["name"])
            desc = str(fn_def.get("description") or f"Execute {name}")
            params = dict(fn_def.get("parameters") or {"type": "object", "properties": {}, "required": []})
        else:
            name = str(obj["name"])
            desc = str(obj.get("description") or f"Execute {name}")
            raw_schema = obj.get("input_schema") if "input_schema" in obj else obj.get("parameters")
            params = dict(raw_schema or {"type": "object", "properties": {}, "required": []})
        return ToolSpec(
            name=name,
            description=desc,
            parameters=params,
            handler=handler,
            permission=ToolPermission.ALLOW,
            source="adapted",
        )


def _extract_duck_schema(obj: Any, fn: Callable[..., Any]) -> dict[str, Any]:
    schema_obj = getattr(obj, "args_schema", None)
    if isinstance(schema_obj, dict):
        return dict(schema_obj)
    if hasattr(schema_obj, "model_json_schema") and callable(schema_obj.model_json_schema):
        return dict(schema_obj.model_json_schema())
    if hasattr(schema_obj, "schema") and callable(schema_obj.schema):
        return dict(schema_obj.schema())
    return infer_parameters_schema(fn)


def _wrap_duck_runner(fn: Callable[..., Any]) -> Callable[..., Any]:
    try:
        params = [
            p
            for p in inspect.signature(fn).parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
    except Exception:
        params = []
    accepts_single_input = len(params) == 1 and params[0].name in ("input", "tool_input", "args", "data", "payload")

    def _call(**kwargs: Any) -> Any:
        if accepts_single_input:
            return fn(kwargs)
        return fn(**kwargs)

    return _call


class DuckTypedToolAdapter:
    """Zero-dep adapter for LangChain/CrewAI/LlamaIndex/PydanticAI-like duck-typed tool objects."""

    name = "duck-typed-tool"
    description = "Duck-typed external framework tool object (.name/.description/.invoke|_run|run)"

    @staticmethod
    def _resolve_runner(obj: Any) -> Callable[..., Any] | None:
        for attr in ("_run", "run", "invoke"):
            candidate = getattr(obj, attr, None)
            if callable(candidate):
                return candidate
        return None

    def can_adapt(self, obj: Any) -> bool:
        if isinstance(obj, (ToolSpec, dict, type)):
            return False
        if callable(obj) and not any(callable(getattr(obj, a, None)) for a in ("_run", "run", "invoke")):
            return False
        name = getattr(obj, "name", None)
        return isinstance(name, str) and bool(name.strip()) and self._resolve_runner(obj) is not None

    def adapt(self, obj: Any, *, handler: Callable[..., Any] | None = None) -> ToolSpec:
        runner = handler or self._resolve_runner(obj)
        if runner is None:
            raise TypeError(f"Object {obj!r} does not expose a callable _run/run/invoke method.")
        raw_name = str(obj.name)
        desc = str(getattr(obj, "description", "") or f"Execute {raw_name}")
        return ToolSpec(
            name=raw_name,
            description=desc,
            parameters=_extract_duck_schema(obj, runner),
            handler=_wrap_duck_runner(runner),
            permission=ToolPermission.ALLOW,
            source="adapted",
        )


def _read_skill_supporting_files(base_dir: Path) -> dict[str, bytes]:
    supporting: dict[str, bytes] = {}
    for sub in ("scripts", "references", "assets"):
        sub_dir = base_dir / sub
        if sub_dir.is_dir():
            for item in sorted(sub_dir.rglob("*")):
                if item.is_file():
                    supporting[item.relative_to(base_dir).as_posix()] = item.read_bytes()
    return supporting


class AgentSkillsAdapter:
    """Built-in adapter for open Agent Skills (SKILL.md / skill-package.json) directories and files."""

    name = "agentskills"
    description = "Open Agent Skills (SKILL.md and skill-package.json)"
    priority = 100

    def detect(self, source: Path) -> bool:
        resolved = source.resolve()
        if resolved.is_file():
            return resolved.name == "SKILL.md"
        if not resolved.is_dir():
            return False
        if (resolved / "SKILL.md").is_file() or (resolved / "skill-package.json").is_file():
            return True
        return any((child / "SKILL.md").is_file() for child in resolved.iterdir() if child.is_dir())

    def convert(self, source: Path) -> VoltBundle:
        resolved = source.resolve()
        bundle = VoltBundle(source_format=self.name, source_path=str(resolved))
        mgr = SkillManager()
        if resolved.is_file():
            skill, diags = load_skill_file(resolved, scope="explicit")
            mgr.diagnostics.extend(diags)
            if skill is not None:
                mgr.add_skill(skill)
        else:
            mgr.discover_directory(resolved, scope="explicit")

        for diag in mgr.diagnostics:
            bundle.diagnostics.append(
                ConversionDiagnostic(
                    severity=diag.severity,
                    code=diag.code,
                    message=diag.message,
                    source=str(diag.path),
                )
            )
        for skill in mgr.skills.values():
            raw = skill.file_path.read_text(encoding="utf-8")
            _, body = parse_skill_frontmatter(raw)
            bundle.skills.append(
                AdaptedSkill(
                    name=skill.name,
                    description=skill.description,
                    instructions=body.strip(),
                    license=skill.metadata.license,
                    allowed_tools=list(skill.metadata.allowed_tools),
                    metadata=dict(skill.metadata.metadata),
                    supporting_files=_read_skill_supporting_files(skill.base_dir),
                    source=str(skill.file_path),
                )
            )
        return bundle


class MCPJsonAdapter:
    """Built-in adapter for standard .mcp.json / mcp.json configurations with secret scrubbing."""

    name = "mcp-json"
    description = "Standard mcpServers JSON configuration (.mcp.json / mcp.json)"
    priority = 100

    @staticmethod
    def _find_json_file(source: Path) -> Path | None:
        resolved = source.resolve()
        if resolved.is_file() and resolved.suffix == ".json":
            return resolved
        if resolved.is_dir():
            for candidate_name in (".mcp.json", "mcp.json"):
                candidate = resolved / candidate_name
                if candidate.is_file():
                    return candidate
        return None

    def detect(self, source: Path) -> bool:
        target = self._find_json_file(source)
        if target is None:
            return False
        if target.name in (".mcp.json", "mcp.json"):
            return True
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except Exception:
            return False
        return isinstance(payload, dict) and isinstance(payload.get("mcpServers"), dict)

    def convert(self, source: Path) -> VoltBundle:
        target = self._find_json_file(source)
        resolved_src = str((target or source).resolve())
        bundle = VoltBundle(source_format=self.name, source_path=resolved_src)
        if target is None:
            return bundle
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except Exception as exc:
            bundle.diagnostics.append(
                ConversionDiagnostic(
                    severity="error",
                    code="invalid_mcp_json",
                    message=f"Failed to parse MCP JSON '{target}': {exc}",
                    source=str(target),
                )
            )
            return bundle
        servers = raw.get("mcpServers", {}) if isinstance(raw, dict) else {}
        if not isinstance(servers, dict):
            bundle.diagnostics.append(
                ConversionDiagnostic(
                    severity="error",
                    code="invalid_mcp_json",
                    message=f"'mcpServers' in '{target}' must be an object.",
                    source=str(target),
                )
            )
            return bundle

        redactor = SecretRedactor(redact_env_values=False)
        for name, entry in servers.items():
            if not isinstance(entry, dict):
                bundle.diagnostics.append(
                    ConversionDiagnostic(
                        severity="warning",
                        code="invalid_mcp_entry",
                        message=f"Skipped invalid MCP entry '{name}'.",
                        source=str(target),
                    )
                )
                continue
            cleaned = dict(entry)
            unsafe = False
            for field_name in ("env", "headers"):
                mapping = cleaned.get(field_name)
                if isinstance(mapping, dict):
                    str_map = {str(k): str(v) for k, v in mapping.items()}
                    if any(v.startswith("!") for v in str_map.values()):
                        bundle.diagnostics.append(
                            ConversionDiagnostic(
                                severity="error",
                                code="unsafe_shell_expansion",
                                message=f"Rejected MCP server '{name}': shell command expansion ('!...') in '{field_name}' is disallowed.",
                                source=str(target),
                            )
                        )
                        unsafe = True
                        break
                    cleaned[field_name] = _redact_mapping(
                        str_map,
                        redactor,
                        location=f"mcpServers.{name}.{field_name}",
                        diagnostics=bundle.diagnostics,
                        source=str(target),
                    )
            if unsafe:
                continue
            try:
                bundle.mcp_servers.append(MCPServerConfig(name=str(name), source_scope="project", **cleaned))
            except Exception as exc:
                bundle.diagnostics.append(
                    ConversionDiagnostic(
                        severity="error",
                        code="invalid_mcp_server",
                        message=f"Skipped invalid MCP server '{name}': {exc}",
                        source=str(target),
                    )
                )
        return bundle


def _safe_target(base: Path, rel_path: str | Path) -> Path:
    resolved_base = base.resolve()
    target = (resolved_base / rel_path).resolve()
    if not target.is_relative_to(resolved_base):
        raise ValueError(f"Refusing path traversal outside '{resolved_base}': {rel_path!r}")
    return target


class AdapterRegistry:
    """Registry managing EcosystemAdapters, ToolAdapters, discovery, conversion, and materialization."""

    def __init__(self, *, register_builtins: bool = True) -> None:
        self._ecosystem_adapters: dict[str, EcosystemAdapter] = {}
        self._tool_adapters: list[ToolAdapter] = []
        if register_builtins:
            self.register_ecosystem_adapter(AgentSkillsAdapter())
            self.register_ecosystem_adapter(MCPJsonAdapter())
            self.register_tool_adapter(ToolSpecPassthroughAdapter())
            self.register_tool_adapter(SchemaDictToolAdapter())
            self.register_tool_adapter(DuckTypedToolAdapter())
            self.register_tool_adapter(CallableToolAdapter())

    def register_ecosystem_adapter(self, adapter: EcosystemAdapter) -> None:
        self._ecosystem_adapters[adapter.name] = adapter

    def register_tool_adapter(self, adapter: ToolAdapter) -> None:
        # Custom adapters take precedence ahead of built-ins while preserving registration order.
        self._tool_adapters = [adapter, *[a for a in self._tool_adapters if a.name != adapter.name]]

    def list_ecosystem_adapters(self) -> list[EcosystemAdapter]:
        return sorted(self._ecosystem_adapters.values(), key=lambda a: (int(a.priority), a.name))

    def list_tool_adapters(self) -> list[ToolAdapter]:
        return list(self._tool_adapters)

    def discover_entry_points(self, group: str = "volt.adapters") -> list[ConversionDiagnostic]:
        """Discover installed EcosystemAdapter / ToolAdapter plugins via entry points."""
        diagnostics: list[ConversionDiagnostic] = []
        for ep in importlib.metadata.entry_points(group=group):
            try:
                loaded = ep.load()
                instance = (
                    loaded()
                    if isinstance(loaded, type)
                    or (callable(loaded) and not isinstance(loaded, (EcosystemAdapter, ToolAdapter)))
                    else loaded
                )
                matched = False
                if isinstance(instance, EcosystemAdapter):
                    self.register_ecosystem_adapter(instance)
                    matched = True
                if isinstance(instance, ToolAdapter):
                    self.register_tool_adapter(instance)
                    matched = True
                if not matched:
                    diagnostics.append(
                        ConversionDiagnostic(
                            severity="error",
                            code="invalid_adapter_entrypoint",
                            message=f"Entry point '{ep.name}' did not yield an EcosystemAdapter or ToolAdapter.",
                            source=f"entrypoint:{ep.value}",
                        )
                    )
            except Exception as exc:
                diagnostics.append(
                    ConversionDiagnostic(
                        severity="error",
                        code="adapter_load_failed",
                        message=f"Failed loading adapter entry point '{ep.name}': {type(exc).__name__}: {exc}",
                        source=f"entrypoint:{ep.value}",
                    )
                )
        return diagnostics

    def detect(self, source: Path) -> list[EcosystemAdapter]:
        resolved = source.resolve()
        matched: list[EcosystemAdapter] = []
        for adapter in self.list_ecosystem_adapters():
            try:
                if adapter.detect(resolved):
                    matched.append(adapter)
            except Exception:
                continue
        return matched

    def convert(self, source: Path, *, adapter: str | None = None) -> VoltBundle:
        resolved = source.resolve()
        if adapter is not None:
            if adapter not in self._ecosystem_adapters:
                available = ", ".join(a.name for a in self.list_ecosystem_adapters()) or "(none)"
                raise KeyError(f"Unknown adapter '{adapter}'. Available: {available}")
            return self._ecosystem_adapters[adapter].convert(resolved)

        matches = self.detect(resolved)
        if not matches:
            return VoltBundle(
                source_format="unknown",
                source_path=str(resolved),
                diagnostics=[
                    ConversionDiagnostic(
                        severity="error",
                        code="no_adapter_matched",
                        message=f"No registered adapter recognized '{resolved}'.",
                        source=str(resolved),
                    )
                ],
            )
        combined: VoltBundle | None = None
        for matched_adapter in matches:
            part = matched_adapter.convert(resolved)
            if combined is None:
                combined = part
            else:
                combined.merge(part)
        assert combined is not None
        if len(matches) > 1:
            combined.source_format = "+".join(m.name for m in matches)
        return combined

    def adapt_tool(self, obj: Any, *, handler: Callable[..., Any] | None = None) -> ToolSpec:
        for adapter in self._tool_adapters:
            if adapter.can_adapt(obj):
                return adapter.adapt(obj, handler=handler)
        raise TypeError(
            f"Unsupported tool object of type {type(obj).__name__}: expected ToolSpec, typed callable, "
            "OpenAI/Anthropic dict (+handler), duck-typed .invoke/_run/run object, or a custom ToolAdapter."
        )

    def materialize(
        self,
        bundle: VoltBundle,
        dest: Path,
        *,
        dry_run: bool = False,
        overwrite: bool = False,
    ) -> MaterializeReport:
        """Write a VoltBundle into `<dest>/.volt/{skills,mcp.json,extensions}` safely."""
        resolved_dest = dest.resolve()
        volt_dir = resolved_dest / ".volt"
        report = MaterializeReport(
            dest=resolved_dest,
            dry_run=dry_run,
            warnings=[d.message for d in bundle.diagnostics if d.severity in ("warning", "error")],
        )

        # 1. Skills + Rules (materialized lazily as SKILL.md)
        skills_root = volt_dir / "skills"
        all_skills = [*bundle.skills, *(r.to_skill() for r in bundle.rules)]
        for skill in all_skills:
            slug = normalize_slug(skill.name)
            skill_dir = _safe_target(skills_root, slug)
            skill_md = _safe_target(skill_dir, "SKILL.md")
            rel_label = skill_md.relative_to(resolved_dest).as_posix()
            if skill_md.exists() and not overwrite:
                report.skipped.append(rel_label)
            else:
                report.written.append(rel_label)
                if not dry_run:
                    skill_dir.mkdir(parents=True, exist_ok=True)
                    skill_md.write_text(skill.render_skill_md(), encoding="utf-8")

            for rel_supp, raw_bytes in skill.supporting_files.items():
                supp_path = _safe_target(skill_dir, rel_supp)
                supp_label = supp_path.relative_to(resolved_dest).as_posix()
                if supp_path.exists() and not overwrite:
                    report.skipped.append(supp_label)
                else:
                    report.written.append(supp_label)
                    if not dry_run:
                        supp_path.parent.mkdir(parents=True, exist_ok=True)
                        supp_path.write_bytes(raw_bytes)

        # 2. MCP servers merged safely into .volt/mcp.json
        if bundle.mcp_servers:
            mcp_path = _safe_target(volt_dir, "mcp.json")
            existing_data: dict[str, Any] = {}
            if mcp_path.is_file():
                try:
                    loaded_json = json.loads(mcp_path.read_text(encoding="utf-8"))
                    if isinstance(loaded_json, dict):
                        existing_data = loaded_json
                except Exception:
                    existing_data = {}
            mcp_servers_map = dict(existing_data.get("mcpServers") or {})
            redactor = SecretRedactor(redact_env_values=False)
            changed = False
            for srv in bundle.mcp_servers:
                if srv.name in mcp_servers_map and not overwrite:
                    report.skipped.append(f".volt/mcp.json#{srv.name}")
                    continue
                entry_diags: list[ConversionDiagnostic] = []
                dumped = srv.model_dump(exclude_none=True, exclude={"name", "source_scope"}, mode="json")
                for field_name in ("env", "headers"):
                    if isinstance(dumped.get(field_name), dict):
                        dumped[field_name] = _redact_mapping(
                            {str(k): str(v) for k, v in dumped[field_name].items()},
                            redactor,
                            location=f"mcpServers.{srv.name}.{field_name}",
                            diagnostics=entry_diags,
                            source=str(mcp_path),
                        )
                report.warnings.extend(d.message for d in entry_diags)
                mcp_servers_map[srv.name] = dumped
                changed = True
            if changed:
                report.written.append(".volt/mcp.json")
                if not dry_run:
                    mcp_path.parent.mkdir(parents=True, exist_ok=True)
                    payload = {**existing_data, "mcpServers": mcp_servers_map}
                    mcp_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

        # 3. Generated extension packages
        exts_root = volt_dir / "extensions"
        for ext in bundle.extensions:
            ext_slug = normalize_slug(ext.name, fallback="adapted-ext")
            ext_dir = _safe_target(exts_root, ext_slug)
            for rel_file, content in ext.files.items():
                file_path = _safe_target(ext_dir, rel_file)
                rel_label = file_path.relative_to(resolved_dest).as_posix()
                if file_path.exists() and not overwrite:
                    report.skipped.append(rel_label)
                    continue
                report.written.append(rel_label)
                if not dry_run:
                    file_path.parent.mkdir(parents=True, exist_ok=True)
                    file_path.write_text(content, encoding="utf-8")

        return report


def adapt_tool(
    obj: Any,
    *,
    handler: Callable[..., Any] | None = None,
    discover_entry_points: bool = True,
) -> ToolSpec:
    """Adapt an external tool object, schema dict, callable, or ToolSpec into a Volt ToolSpec."""
    registry = AdapterRegistry()
    if discover_entry_points:
        registry.discover_entry_points()
    return registry.adapt_tool(obj, handler=handler)
