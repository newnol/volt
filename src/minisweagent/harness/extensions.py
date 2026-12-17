"""Python-native extension runtime with manifests, permissions, dependency ordering, and fault containment."""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import inspect
import json
import logging
import re
import sys
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

import jsonschema
import yaml
from pydantic import BaseModel, Field, field_validator

from minisweagent.harness.hooks import MUTATING_HOOKS, HookBus, HookType, _run_awaitable_sync

HARNESS_API_VERSION = "1.0.0"
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SEMVER_RE = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?$")


class Permission(str, Enum):
    """Explicit capabilities an extension must declare in its manifest."""

    HOOKS_READ = "hooks:read"
    HOOKS_MUTATE = "hooks:mutate"
    TOOLS_REGISTER = "tools:register"
    COMMANDS_REGISTER = "commands:register"
    CONTEXT_PROVIDE = "context:provide"
    SESSION_WRITE = "session:write"
    SHELL_EXEC = "shell:exec"
    FILESYSTEM_READ = "filesystem:read"
    FILESYSTEM_WRITE = "filesystem:write"
    NETWORK = "network"
    ENV_READ = "env:read"
    MCP_REGISTER = "mcp:register"


class ExtensionError(Exception):
    """Base error for extension lifecycle failures."""


class PermissionDeniedError(ExtensionError):
    """Raised when an extension tries to use an undeclared capability."""


def _parse_version_tuple(raw: str) -> tuple[int, int, int]:
    match = _SEMVER_RE.match(raw.strip())
    if not match:
        raise ValueError(f"Invalid semantic version: {raw!r}")
    major = int(match.group(1))
    minor = int(match.group(2) or 0)
    patch = int(match.group(3) or 0)
    return (major, minor, patch)


def is_api_compatible(constraint: str, current: str = HARNESS_API_VERSION) -> bool:
    """Evaluate simple semver constraint strings like '>=1.0.0,<2.0.0', '^1.0', or '*'."""
    spec = constraint.strip()
    if not spec or spec == "*":
        return True
    cur = _parse_version_tuple(current)
    for part in (p.strip() for p in spec.split(",") if p.strip()):
        if part.startswith("^"):
            base = _parse_version_tuple(part[1:])
            upper = (base[0] + 1, 0, 0) if base[0] > 0 else (0, base[1] + 1, 0)
            if not (base <= cur < upper):
                return False
        elif part.startswith("~="):
            base = _parse_version_tuple(part[2:])
            upper = (base[0] + 1, 0, 0) if len(part[2:].split(".")) <= 2 else (base[0], base[1] + 1, 0)
            if not (base <= cur < upper):
                return False
        elif part.startswith(">="):
            if cur < _parse_version_tuple(part[2:]):
                return False
        elif part.startswith("<="):
            if cur > _parse_version_tuple(part[2:]):
                return False
        elif part.startswith("!="):
            if cur == _parse_version_tuple(part[2:]):
                return False
        elif part.startswith(">"):
            if cur <= _parse_version_tuple(part[1:]):
                return False
        elif part.startswith("<"):
            if cur >= _parse_version_tuple(part[1:]):
                return False
        elif part.startswith("=="):
            if cur != _parse_version_tuple(part[2:]):
                return False
        else:
            if cur != _parse_version_tuple(part):
                return False
    return True


class ExtensionManifest(BaseModel):
    """Declarative metadata and security contract for a mini-agent extension."""

    name: str
    version: str = "0.1.0"
    api_version: str = ">=1.0.0,<2.0.0"
    description: str = ""
    entrypoint: str = "activate"
    dependencies: list[str] = Field(default_factory=list)
    permissions: set[Permission] = Field(default_factory=set)
    config_schema: dict[str, Any] | None = None
    enabled: bool = True
    fail_closed_gates: bool = False
    load_priority: int = 100

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        if not _NAME_RE.match(value):
            raise ValueError(
                f"Invalid extension name {value!r}: must match ^[a-z0-9][a-z0-9_-]{{0,63}}$"
            )
        return value


@dataclass
class ExtensionDiagnostic:
    """Structured diagnostic emitted during extension discovery, validation, or activation."""

    extension_id: str
    severity: str  # "info" | "warning" | "error"
    code: str
    message: str
    source: str = ""


@dataclass
class RegisteredCommand:
    """Command registered by an extension."""

    name: str
    handler: Callable[..., Any]
    description: str = ""
    extension_id: str = ""


@dataclass
class LoadedExtension:
    """In-memory descriptor of a discovered/loaded extension."""

    manifest: ExtensionManifest
    factory: Callable[[ExtensionAPI], Any]
    source: str
    scope: str = "programmatic"  # "programmatic" | "user" | "project" | "entrypoint"
    config: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    active: bool = False
    load_order: int = 0
    error: str | None = None


class ExtensionAPI:
    """Capability-checked registration facade supplied to extension `activate(api)`."""

    def __init__(
        self,
        manifest: ExtensionManifest,
        runtime: ExtensionRuntime,
        config: dict[str, Any],
        load_order: int,
    ) -> None:
        self.manifest = manifest
        self._runtime = runtime
        self._config = dict(config)
        self._load_order = load_order

    def _require(self, perm: Permission, action: str) -> None:
        if perm not in self.manifest.permissions:
            raise PermissionDeniedError(
                f"Extension '{self.manifest.name}' lacks permission '{perm.value}' required to {action}."
            )

    def get_config(self) -> dict[str, Any]:
        return dict(self._config)

    def on(
        self,
        hook_type: HookType | str,
        handler: Callable[..., Any],
        *,
        priority: int | None = None,
        read_only: bool = False,
        fail_closed: bool | None = None,
    ) -> Any:
        ht = HookType(hook_type)
        if ht in MUTATING_HOOKS and not read_only:
            self._require(Permission.HOOKS_MUTATE, f"register mutating/gate hook '{ht.value}'")
        elif Permission.HOOKS_READ not in self.manifest.permissions and Permission.HOOKS_MUTATE not in self.manifest.permissions:
            raise PermissionDeniedError(
                f"Extension '{self.manifest.name}' must declare 'hooks:read' or 'hooks:mutate' to register '{ht.value}'."
            )
        return self._runtime.hook_bus.register(
            ht,
            handler,
            extension_id=self.manifest.name,
            priority=self.manifest.load_priority if priority is None else priority,
            load_order=self._load_order,
            read_only=read_only,
            fail_closed=self.manifest.fail_closed_gates if fail_closed is None else fail_closed,
        )

    def register_tool(self, tool_spec: Any) -> Any:
        self._require(Permission.TOOLS_REGISTER, "register a custom tool")
        return self._runtime._register_tool(self.manifest.name, tool_spec)

    def register_command(
        self,
        name: str,
        handler: Callable[..., Any],
        *,
        description: str = "",
    ) -> RegisteredCommand:
        self._require(Permission.COMMANDS_REGISTER, f"register command '{name}'")
        cmd = RegisteredCommand(
            name=name,
            handler=handler,
            description=description,
            extension_id=self.manifest.name,
        )
        self._runtime.commands[name] = cmd
        return cmd

    def register_context_provider(self, provider: Any) -> None:
        self._require(Permission.CONTEXT_PROVIDE, "register a context provider")
        self._runtime.context_providers.append((self.manifest.name, provider))

    def register_mcp_server(self, server_config: Any) -> None:
        self._require(Permission.MCP_REGISTER, "register an MCP server")
        self._runtime.mcp_servers.append((self.manifest.name, server_config))

    def append_session_entry(self, custom_type: str, data: dict[str, Any]) -> None:
        self._require(Permission.SESSION_WRITE, f"append session entry '{custom_type}'")
        self._runtime._pending_session_entries.append((self.manifest.name, custom_type, data))


class ExtensionRuntime:
    """Manages extension discovery, dependency resolution, validation, isolation, and lifecycle."""

    def __init__(
        self,
        *,
        hook_bus: HookBus | None = None,
        tool_registry: Any = None,
        extension_configs: dict[str, dict[str, Any]] | None = None,
        disabled_extensions: set[str] | None = None,
    ) -> None:
        self.hook_bus = hook_bus or HookBus()
        self.tool_registry = tool_registry
        self.extension_configs = dict(extension_configs or {})
        self.disabled_extensions = set(disabled_extensions or set())
        self.extensions: dict[str, LoadedExtension] = {}
        self.diagnostics: list[ExtensionDiagnostic] = []
        self.commands: dict[str, RegisteredCommand] = {}
        self.tools: list[tuple[str, Any]] = []
        self.context_providers: list[tuple[str, Any]] = []
        self.mcp_servers: list[tuple[str, Any]] = []
        self._pending_session_entries: list[tuple[str, str, dict[str, Any]]] = []
        self._discovery_sources: list[dict[str, Any]] = []
        self.logger = logging.getLogger("minisweagent.harness.extensions")

    def _register_tool(self, extension_id: str, tool_spec: Any) -> Any:
        self.tools.append((extension_id, tool_spec))
        if self.tool_registry is not None:
            self.tool_registry.register(tool_spec)
        return tool_spec

    def register_inline(
        self,
        manifest: ExtensionManifest | dict[str, Any],
        factory: Callable[[ExtensionAPI], Any],
        *,
        config: dict[str, Any] | None = None,
        source: str = "<inline>",
        scope: str = "programmatic",
    ) -> LoadedExtension:
        parsed = manifest if isinstance(manifest, ExtensionManifest) else ExtensionManifest(**manifest)
        if config is not None:
            self.extension_configs[parsed.name] = dict(config)
        record = LoadedExtension(
            manifest=parsed,
            factory=factory,
            source=source,
            scope=scope,
            config=dict(self.extension_configs.get(parsed.name, {})),
            enabled=parsed.enabled and parsed.name not in self.disabled_extensions,
        )
        self.extensions[parsed.name] = record
        return record

    def _load_module_from_file(self, module_path: Path, module_name: str) -> Any:
        spec = importlib.util.spec_from_file_location(module_name, str(module_path))
        if spec is None or spec.loader is None:
            raise ExtensionError(f"Unable to load extension module from '{module_path}'")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        return module

    def load_from_path(self, path: Path, *, scope: str = "user") -> LoadedExtension | None:
        resolved = path.resolve()
        try:
            if resolved.is_dir():
                manifest_file = next(
                    (
                        resolved / name
                        for name in ("manifest.json", "extension.json", "extension.yaml", "extension.yml")
                        if (resolved / name).is_file()
                    ),
                    None,
                )
                if manifest_file is None:
                    init_py = resolved / "__init__.py"
                    if init_py.is_file():
                        return self.load_from_path(init_py, scope=scope)
                    raise ExtensionError(f"No manifest or __init__.py found in '{resolved}'")
                raw_text = manifest_file.read_text(encoding="utf-8")
                raw_manifest = (
                    json.loads(raw_text) if manifest_file.suffix == ".json" else yaml.safe_load(raw_text)
                )
                manifest = ExtensionManifest(**raw_manifest)
                entry_spec = manifest.entrypoint
                if ":" in entry_spec:
                    file_or_mod, attr = entry_spec.split(":", 1)
                    target_file = resolved / file_or_mod
                    if target_file.is_file():
                        mod = self._load_module_from_file(target_file, f"mini_agent_ext_{manifest.name}")
                    else:
                        if str(resolved) not in sys.path:
                            sys.path.insert(0, str(resolved))
                        mod = importlib.import_module(file_or_mod)
                    factory = getattr(mod, attr)
                else:
                    init_py = resolved / "__init__.py"
                    if not init_py.is_file():
                        raise ExtensionError(f"Missing __init__.py for directory extension '{resolved}'")
                    mod = self._load_module_from_file(init_py, f"mini_agent_ext_{manifest.name}")
                    factory = getattr(mod, entry_spec)
                return self.register_inline(manifest, factory, source=str(resolved), scope=scope)

            if resolved.is_file() and resolved.suffix == ".py":
                mod_name = f"mini_agent_ext_file_{resolved.stem}_{abs(hash(str(resolved)))}"
                mod = self._load_module_from_file(resolved, mod_name)
                raw_manifest = getattr(mod, "MANIFEST", None)
                if raw_manifest is None:
                    raw_manifest = ExtensionManifest(name=resolved.stem.replace("_", "-"))
                manifest = (
                    raw_manifest
                    if isinstance(raw_manifest, ExtensionManifest)
                    else ExtensionManifest(**raw_manifest)
                )
                factory = getattr(mod, manifest.entrypoint)
                return self.register_inline(manifest, factory, source=str(resolved), scope=scope)

            raise ExtensionError(f"Unsupported extension path: '{resolved}'")
        except Exception as exc:
            self.diagnostics.append(
                ExtensionDiagnostic(
                    extension_id=resolved.stem,
                    severity="error",
                    code="load_failed",
                    message=f"{type(exc).__name__}: {exc}",
                    source=str(resolved),
                )
            )
            return None

    def discover(
        self,
        *,
        user_dir: Path | None = None,
        project_dir: Path | None = None,
        project_trusted: bool = False,
        explicit_paths: list[Path] | None = None,
        discover_entry_points: bool = False,
    ) -> list[LoadedExtension]:
        """Discover extensions from user, trusted project, explicit paths, and optional entry points."""
        self._discovery_sources.append(
            {
                "user_dir": user_dir,
                "project_dir": project_dir,
                "project_trusted": project_trusted,
                "explicit_paths": list(explicit_paths or []),
                "discover_entry_points": discover_entry_points,
            }
        )
        discovered: list[LoadedExtension] = []

        def _scan_dir(directory: Path | None, scope: str) -> None:
            if directory is None or not directory.is_dir():
                return
            for entry in sorted(directory.iterdir(), key=lambda p: p.name):
                if entry.name.startswith(".") or entry.name == "__pycache__":
                    continue
                if entry.is_file() and entry.suffix == ".py":
                    if ext := self.load_from_path(entry, scope=scope):
                        discovered.append(ext)
                elif entry.is_dir():
                    if ext := self.load_from_path(entry, scope=scope):
                        discovered.append(ext)

        _scan_dir(user_dir, "user")

        if project_dir is not None and project_dir.is_dir():
            has_entries = any(
                not p.name.startswith(".") and p.name != "__pycache__" for p in project_dir.iterdir()
            )
            if has_entries and not project_trusted:
                self.diagnostics.append(
                    ExtensionDiagnostic(
                        extension_id="project",
                        severity="warning",
                        code="untrusted_project",
                        message=(
                            f"Skipped project extensions in '{project_dir}' because project is not trusted."
                        ),
                        source=str(project_dir),
                    )
                )
            elif project_trusted:
                _scan_dir(project_dir, "project")

        for path in explicit_paths or []:
            if ext := self.load_from_path(path, scope="explicit"):
                discovered.append(ext)

        if discover_entry_points:
            for ep in importlib.metadata.entry_points(group="mini_agent.extensions"):
                try:
                    loaded = ep.load()
                    if isinstance(loaded, tuple) and len(loaded) == 2:
                        manifest, factory = loaded
                    else:
                        manifest = getattr(loaded, "MANIFEST", ExtensionManifest(name=ep.name))
                        factory = loaded if callable(loaded) else loaded.activate
                    ext = self.register_inline(manifest, factory, source=f"entrypoint:{ep.value}", scope="entrypoint")
                    discovered.append(ext)
                except Exception as exc:
                    self.diagnostics.append(
                        ExtensionDiagnostic(
                            extension_id=ep.name,
                            severity="error",
                            code="entrypoint_load_failed",
                            message=f"{type(exc).__name__}: {exc}",
                            source=f"entrypoint:{ep.value}",
                        )
                    )

        return discovered

    def _validate_extension(self, ext: LoadedExtension) -> str | None:
        if not is_api_compatible(ext.manifest.api_version):
            return (
                f"Incompatible api_version {ext.manifest.api_version!r} for harness {HARNESS_API_VERSION}"
            )
        if ext.manifest.config_schema is not None:
            try:
                jsonschema.validate(instance=ext.config, schema=ext.manifest.config_schema)
            except jsonschema.ValidationError as exc:
                return f"Invalid config: {exc.message}"
        return None

    def _resolve_activation_order(self) -> list[LoadedExtension]:
        candidates = {
            name: ext
            for name, ext in self.extensions.items()
            if ext.enabled and name not in self.disabled_extensions
        }

        valid: dict[str, LoadedExtension] = {}
        for name, ext in candidates.items():
            ext.config = dict(self.extension_configs.get(name, ext.config))
            if err := self._validate_extension(ext):
                ext.error = err
                self.diagnostics.append(
                    ExtensionDiagnostic(
                        extension_id=name,
                        severity="error",
                        code="validation_failed",
                        message=err,
                        source=ext.source,
                    )
                )
            else:
                valid[name] = ext

        # Prune extensions whose transitive dependencies are missing or invalid.
        changed = True
        while changed:
            changed = False
            for name in list(valid):
                missing = [dep for dep in valid[name].manifest.dependencies if dep not in valid]
                if missing:
                    ext = valid.pop(name)
                    msg = f"Missing or disabled dependencies: {', '.join(missing)}"
                    ext.error = msg
                    self.diagnostics.append(
                        ExtensionDiagnostic(
                            extension_id=name,
                            severity="error",
                            code="missing_dependency",
                            message=msg,
                            source=ext.source,
                        )
                    )
                    changed = True

        in_degree: dict[str, int] = {name: len(ext.manifest.dependencies) for name, ext in valid.items()}
        dependents: dict[str, list[str]] = {name: [] for name in valid}
        for name, ext in valid.items():
            for dep in ext.manifest.dependencies:
                dependents[dep].append(name)

        ready = sorted(
            [name for name, deg in in_degree.items() if deg == 0],
            key=lambda n: (valid[n].manifest.load_priority, n),
        )
        queue: deque[str] = deque(ready)
        ordered: list[LoadedExtension] = []

        while queue:
            current = queue.popleft()
            ordered.append(valid[current])
            newly_ready = []
            for dep_target in dependents[current]:
                in_degree[dep_target] -= 1
                if in_degree[dep_target] == 0:
                    newly_ready.append(dep_target)
            if newly_ready:
                combined = list(queue) + newly_ready
                combined.sort(key=lambda n: (valid[n].manifest.load_priority, n))
                queue = deque(combined)

        if len(ordered) < len(valid):
            resolved_names = {ext.manifest.name for ext in ordered}
            for name, ext in valid.items():
                if name not in resolved_names:
                    msg = "Circular dependency detected in extension graph"
                    ext.error = msg
                    self.diagnostics.append(
                        ExtensionDiagnostic(
                            extension_id=name,
                            severity="error",
                            code="circular_dependency",
                            message=msg,
                            source=ext.source,
                        )
                    )
        return ordered

    def activate_all(self) -> list[str]:
        """Validate, resolve dependencies, and activate enabled extensions with fault containment."""
        activated: list[str] = []
        ordered = self._resolve_activation_order()
        for idx, ext in enumerate(ordered):
            if ext.active:
                activated.append(ext.manifest.name)
                continue
            api = ExtensionAPI(ext.manifest, self, ext.config, load_order=idx)
            try:
                res = ext.factory(api)
                if inspect.isawaitable(res):
                    _run_awaitable_sync(res)
                ext.load_order = idx
                ext.active = True
                ext.error = None
                activated.append(ext.manifest.name)
            except Exception as exc:
                # Roll back partial registrations from a failed activation.
                self.hook_bus.unregister_extension(ext.manifest.name)
                self.commands = {
                    k: v for k, v in self.commands.items() if v.extension_id != ext.manifest.name
                }
                self.context_providers = [
                    (eid, p) for eid, p in self.context_providers if eid != ext.manifest.name
                ]
                self.mcp_servers = [(eid, s) for eid, s in self.mcp_servers if eid != ext.manifest.name]
                ext.active = False
                ext.error = f"{type(exc).__name__}: {exc}"
                self.diagnostics.append(
                    ExtensionDiagnostic(
                        extension_id=ext.manifest.name,
                        severity="error",
                        code="activation_failed",
                        message=ext.error,
                        source=ext.source,
                    )
                )
                self.logger.warning("Failed to activate extension '%s': %s", ext.manifest.name, exc)
        return activated

    def enable(self, name: str) -> bool:
        self.disabled_extensions.discard(name)
        if name not in self.extensions:
            return False
        self.extensions[name].enabled = True
        self.hook_bus.set_extension_enabled(name, True)
        if not self.extensions[name].active:
            self.activate_all()
        return self.extensions[name].active

    def disable(self, name: str) -> None:
        self.disabled_extensions.add(name)
        if name in self.extensions:
            self.extensions[name].enabled = False
            self.extensions[name].active = False
        self.hook_bus.unregister_extension(name)
        self.commands = {k: v for k, v in self.commands.items() if v.extension_id != name}
        self.context_providers = [(eid, p) for eid, p in self.context_providers if eid != name]
        self.mcp_servers = [(eid, s) for eid, s in self.mcp_servers if eid != name]
        self.tools = [(eid, t) for eid, t in self.tools if eid != name]
        if self.tool_registry is not None:
            self.tool_registry.unregister_source(f"extension:{name}")

    def shutdown_all(self, *, session_id: str = "", cwd: Path | None = None, reason: str = "quit") -> None:
        self.hook_bus.dispatch(
            HookType.SESSION_SHUTDOWN,
            {"session_id": session_id, "cwd": str(cwd or Path.cwd()), "reason": reason},
            cwd=cwd,
        )

    def reload(self) -> list[str]:
        """Clear file-discovered registrations and re-run discovery and activation."""
        programmatic = {
            name: ext
            for name, ext in self.extensions.items()
            if ext.scope == "programmatic"
        }
        for name in list(self.extensions):
            self.disable(name)
            self.disabled_extensions.discard(name)
        self.extensions = programmatic
        for ext in self.extensions.values():
            ext.enabled = ext.manifest.enabled and ext.manifest.name not in self.disabled_extensions
            ext.active = False
        for source in list(self._discovery_sources):
            self.discover(**source)
        return self.activate_all()
