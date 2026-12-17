"""Typed custom tool registration, JSON Schema validation, permissions, and execution."""

from __future__ import annotations

import concurrent.futures
import inspect
import re
import time
from collections.abc import Callable
from enum import Enum
from types import UnionType
from typing import Any, Union, get_args, get_origin, get_type_hints

import jsonschema
from pydantic import BaseModel, ConfigDict, Field, field_validator

from minisweagent.exceptions import InterruptAgentFlow
from minisweagent.models.utils.actions_toolcall import BASH_TOOL

_TOOL_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


class ToolPermission(str, Enum):
    """Per-tool execution authorization level."""

    ALLOW = "allow"
    CONFIRM = "confirm"
    DENY = "deny"


class ToolSpec(BaseModel):
    """Declarative specification for a model-callable tool."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str
    description: str
    parameters: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}, "required": []}
    )
    output_schema: dict[str, Any] | None = None
    handler: Callable[..., Any] | None = None
    permission: ToolPermission = ToolPermission.ALLOW
    timeout_seconds: float = 30.0
    read_only: bool = False
    source: str = "builtin"

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        if not _TOOL_NAME_RE.match(value):
            raise ValueError(f"Invalid tool name {value!r}: must match ^[a-zA-Z0-9_-]{{1,64}}$")
        return value

    def to_openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


def _python_type_to_json_schema(tp: Any) -> dict[str, Any]:
    origin = get_origin(tp)
    if origin in (Union, UnionType):
        non_none = [arg for arg in get_args(tp) if arg is not type(None)]
        if len(non_none) == 1:
            return _python_type_to_json_schema(non_none[0])
        return {"anyOf": [_python_type_to_json_schema(arg) for arg in non_none]}
    if tp is str:
        return {"type": "string"}
    if tp is int:
        return {"type": "integer"}
    if tp is float:
        return {"type": "number"}
    if tp is bool:
        return {"type": "boolean"}
    if origin is list or tp is list:
        args = get_args(tp)
        item_schema = _python_type_to_json_schema(args[0]) if args else {}
        return {"type": "array", "items": item_schema} if item_schema else {"type": "array"}
    if origin is dict or tp is dict:
        return {"type": "object"}
    return {}


def infer_parameters_schema(fn: Callable[..., Any]) -> dict[str, Any]:
    """Infer a JSON Schema object definition from a Python callable's signature."""
    sig = inspect.signature(fn)
    try:
        hints = get_type_hints(fn)
    except Exception:
        hints = {}
    properties: dict[str, Any] = {}
    required: list[str] = []
    for param_name, param in sig.parameters.items():
        if param_name in ("self", "cls", "env") or param.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            continue
        prop_schema = _python_type_to_json_schema(hints.get(param_name, Any))
        properties[param_name] = prop_schema
        if param.default is inspect.Parameter.empty:
            required.append(param_name)
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def tool(
    *,
    name: str | None = None,
    description: str | None = None,
    parameters: dict[str, Any] | None = None,
    output_schema: dict[str, Any] | None = None,
    permission: ToolPermission = ToolPermission.ALLOW,
    timeout_seconds: float = 30.0,
    read_only: bool = False,
    source: str = "custom",
) -> Callable[[Callable[..., Any]], ToolSpec]:
    """Decorator converting a typed Python function into a validated ToolSpec."""

    def _decorator(fn: Callable[..., Any]) -> ToolSpec:
        tool_name = name or fn.__name__
        tool_desc = description or inspect.getdoc(fn) or f"Execute {tool_name}"
        tool_params = parameters if parameters is not None else infer_parameters_schema(fn)
        return ToolSpec(
            name=tool_name,
            description=tool_desc,
            parameters=tool_params,
            output_schema=output_schema,
            handler=fn,
            permission=permission,
            timeout_seconds=timeout_seconds,
            read_only=read_only,
            source=source,
        )

    return _decorator


class ToolRegistry:
    """Registry holding typed tools and managing bash-only operating mode."""

    def __init__(self, *, bash_only: bool = False) -> None:
        self.bash_only = bash_only
        self._tools: dict[str, ToolSpec] = {}
        if bash_only:
            self.register_bash_placeholder()

    def register_bash_placeholder(self) -> None:
        bash_fn = BASH_TOOL["function"]
        self.register(
            ToolSpec(
                name="bash",
                description=bash_fn["description"],
                parameters=bash_fn["parameters"],
                handler=None,
                permission=ToolPermission.ALLOW,
                source="builtin",
            ),
            replace=True,
        )

    def register(self, spec: ToolSpec, *, replace: bool = False) -> ToolSpec:
        jsonschema.Draft202012Validator.check_schema(spec.parameters)
        if spec.output_schema is not None:
            jsonschema.Draft202012Validator.check_schema(spec.output_schema)
        if spec.name in self._tools and not replace:
            raise ValueError(f"Tool '{spec.name}' is already registered")
        self._tools[spec.name] = spec
        return spec

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)

    def unregister_source(self, source: str) -> None:
        for name in [n for n, s in self._tools.items() if s.source == source]:
            del self._tools[name]

    def get(self, name: str) -> ToolSpec | None:
        if self.bash_only and name != "bash":
            return None
        return self._tools.get(name)

    def list_tools(self) -> list[ToolSpec]:
        if self.bash_only:
            return [self._tools["bash"]] if "bash" in self._tools else []
        return list(self._tools.values())

    def list_openai_tools(self) -> list[dict[str, Any]]:
        if self.bash_only:
            return [BASH_TOOL]
        return [spec.to_openai_tool() for spec in self._tools.values()]


class ToolExecutor:
    """Validates, authorizes, timeouts, and executes tool actions."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        approval_callback: Callable[[ToolSpec, dict[str, Any]], bool] | None = None,
        non_interactive: bool = False,
        permission_overrides: dict[str, ToolPermission] | None = None,
    ) -> None:
        self.registry = registry
        self.approval_callback = approval_callback
        self.non_interactive = non_interactive
        self.permission_overrides = dict(permission_overrides or {})

    @staticmethod
    def _error_result(message: str, *, error_code: str, duration_ms: float = 0.0) -> dict[str, Any]:
        return {
            "output": message,
            "returncode": -1 if error_code in ("permission_denied", "timeout", "unknown_tool") else 1,
            "is_error": True,
            "error_code": error_code,
            "exception_info": message,
            "duration_ms": duration_ms,
            "extra": {"error_code": error_code},
        }

    def _effective_permission(self, spec: ToolSpec) -> ToolPermission:
        return self.permission_overrides.get(spec.name, spec.permission)

    def _run_with_timeout(self, fn: Callable[..., Any], args: dict[str, Any], timeout: float) -> Any:
        if timeout <= 0:
            return fn(**args)
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        future = pool.submit(fn, **args)
        try:
            return future.result(timeout=timeout)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def execute(self, action: dict[str, Any], *, env: Any = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        tool_name = str(action.get("tool_name") or ("bash" if "command" in action else ""))
        spec = self.registry.get(tool_name)
        if spec is None:
            return self._error_result(
                f"Unknown or disallowed tool '{tool_name}'.",
                error_code="unknown_tool",
                duration_ms=(time.perf_counter() - t0) * 1000.0,
            )

        if "arguments" in action and isinstance(action["arguments"], dict):
            arguments = dict(action["arguments"])
        elif tool_name == "bash" and "command" in action:
            arguments = {"command": action["command"]}
        else:
            arguments = {
                k: v for k, v in action.items() if k not in ("tool_name", "tool_call_id", "arguments")
            }

        try:
            jsonschema.validate(instance=arguments, schema=spec.parameters)
        except jsonschema.ValidationError as exc:
            return self._error_result(
                f"Input validation error for tool '{tool_name}': {exc.message}",
                error_code="validation_error",
                duration_ms=(time.perf_counter() - t0) * 1000.0,
            )

        perm = self._effective_permission(spec)
        if perm == ToolPermission.DENY:
            return self._error_result(
                f"Tool '{tool_name}' is denied by permission policy.",
                error_code="permission_denied",
                duration_ms=(time.perf_counter() - t0) * 1000.0,
            )
        if perm == ToolPermission.CONFIRM:
            approved = False
            if not self.non_interactive and self.approval_callback is not None:
                approved = bool(self.approval_callback(spec, arguments))
            if not approved:
                return self._error_result(
                    f"Tool '{tool_name}' execution was not approved.",
                    error_code="permission_denied",
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                )

        if tool_name == "bash" and spec.handler is None:
            if env is None:
                return self._error_result(
                    "No execution environment configured for 'bash' tool.",
                    error_code="execution_error",
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                )
            env_action = {"command": arguments["command"]}
            if "tool_call_id" in action:
                env_action["tool_call_id"] = action["tool_call_id"]
            # Allow Submitted / InterruptAgentFlow to propagate directly.
            result = env.execute(env_action)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            result.setdefault("is_error", result.get("returncode", 0) != 0)
            result["duration_ms"] = dt_ms
            return result

        if spec.handler is None:
            return self._error_result(
                f"Tool '{tool_name}' has no executable handler.",
                error_code="execution_error",
                duration_ms=(time.perf_counter() - t0) * 1000.0,
            )

        try:
            raw_result = self._run_with_timeout(spec.handler, arguments, spec.timeout_seconds)
        except InterruptAgentFlow:
            raise
        except concurrent.futures.TimeoutError:
            return self._error_result(
                f"Tool '{tool_name}' timed out after {spec.timeout_seconds}s.",
                error_code="timeout",
                duration_ms=(time.perf_counter() - t0) * 1000.0,
            )
        except Exception as exc:
            return self._error_result(
                f"Tool '{tool_name}' failed: {type(exc).__name__}: {exc}",
                error_code="execution_error",
                duration_ms=(time.perf_counter() - t0) * 1000.0,
            )

        dt_ms = (time.perf_counter() - t0) * 1000.0
        if spec.output_schema is not None:
            to_validate = raw_result if isinstance(raw_result, dict) else {"output": raw_result}
            try:
                jsonschema.validate(instance=to_validate, schema=spec.output_schema)
            except jsonschema.ValidationError as exc:
                return self._error_result(
                    f"Output validation error for tool '{tool_name}': {exc.message}",
                    error_code="output_validation_error",
                    duration_ms=dt_ms,
                )

        if isinstance(raw_result, dict):
            normalized = {
                "output": raw_result.get("output", ""),
                "returncode": int(raw_result.get("returncode", 0)),
                "is_error": bool(raw_result.get("is_error", raw_result.get("returncode", 0) != 0)),
                "exception_info": raw_result.get("exception_info", ""),
                "duration_ms": dt_ms,
                "extra": dict(raw_result.get("extra", {})),
            }
            if "error_code" in raw_result:
                normalized["error_code"] = raw_result["error_code"]
            return normalized

        return {
            "output": "" if raw_result is None else str(raw_result),
            "returncode": 0,
            "is_error": False,
            "exception_info": "",
            "duration_ms": dt_ms,
            "extra": {},
        }
