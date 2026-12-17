"""Typed lifecycle event and deterministic hook dispatch system."""

from __future__ import annotations

import asyncio
import concurrent.futures
import inspect
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class HookType(str, Enum):
    """Typed lifecycle hooks emitted across a harness session and task run."""

    SESSION_INIT = "session_init"
    SESSION_SHUTDOWN = "session_shutdown"
    TASK_START = "task_start"
    TASK_END = "task_end"
    USER_INPUT = "user_input"
    CONTEXT_BUILD = "context_build"
    MODEL_REQUEST = "model_request"
    MODEL_RESPONSE = "model_response"
    MODEL_STREAM_DELTA = "model_stream_delta"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    ERROR = "error"
    BEFORE_COMPACT = "before_compact"
    AFTER_COMPACT = "after_compact"
    OUTPUT_VALIDATE = "output_validate"


MUTATING_HOOKS: frozenset[HookType] = frozenset(
    {
        HookType.USER_INPUT,
        HookType.CONTEXT_BUILD,
        HookType.MODEL_REQUEST,
        HookType.MODEL_RESPONSE,
        HookType.TOOL_CALL,
        HookType.TOOL_RESULT,
        HookType.BEFORE_COMPACT,
        HookType.OUTPUT_VALIDATE,
    }
)

GATE_HOOKS: frozenset[HookType] = frozenset(
    {
        HookType.USER_INPUT,
        HookType.TOOL_CALL,
        HookType.BEFORE_COMPACT,
        HookType.OUTPUT_VALIDATE,
    }
)


class HookEvent(BaseModel):
    """Base typed hook payload supporting both attribute and dict-style access."""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="allow")

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    def __getitem__(self, key: str) -> Any:
        if hasattr(self, key):
            return getattr(self, key)
        raise KeyError(key)

    def __setitem__(self, key: str, value: Any) -> None:
        setattr(self, key, value)


class SessionEvent(HookEvent):
    session_id: str = ""
    cwd: str = ""
    reason: str = "startup"


class TaskEvent(HookEvent):
    task: str = ""
    metrics: Any = None
    result: dict[str, Any] = Field(default_factory=dict)


class UserInputEvent(HookEvent):
    task: str = ""
    kwargs: dict[str, Any] = Field(default_factory=dict)
    abort: bool = False
    reason: str = ""


class ContextBuildEvent(HookEvent):
    messages: list[dict[str, Any]] = Field(default_factory=list)


class ModelRequestEvent(HookEvent):
    messages: list[dict[str, Any]] = Field(default_factory=list)
    kwargs: dict[str, Any] = Field(default_factory=dict)


class ModelResponseEvent(HookEvent):
    message: dict[str, Any] = Field(default_factory=dict)


class ModelStreamDeltaEvent(HookEvent):
    delta_type: str = "text"
    text: str = ""
    tool_call_index: int | None = None
    raw: Any = None


class ToolDecision(BaseModel):
    """Structured gate verdict returned by a TOOL_CALL hook."""

    allow: bool = True
    reason: str = ""
    modified_action: dict[str, Any] | None = None


class ToolCallEvent(HookEvent):
    action: dict[str, Any] = Field(default_factory=dict)
    allow: bool = True
    reason: str = ""
    modified_action: dict[str, Any] | None = None


class ToolResultEvent(HookEvent):
    action: dict[str, Any] = Field(default_factory=dict)
    output: dict[str, Any] = Field(default_factory=dict)


class ErrorEvent(HookEvent):
    error: Any = None
    error_type: str = ""


class CompactionEvent(HookEvent):
    messages: list[dict[str, Any]] = Field(default_factory=list)
    cancel: bool = False
    custom_summary: str | None = None
    first_kept_index: int | None = None
    tokens_before: int = 0
    tokens_after: int = 0


class OutputValidateEvent(HookEvent):
    submission: str = ""
    accepted: bool = True
    feedback: str = ""


EVENT_MODELS: dict[HookType, type[HookEvent]] = {
    HookType.SESSION_INIT: SessionEvent,
    HookType.SESSION_SHUTDOWN: SessionEvent,
    HookType.TASK_START: TaskEvent,
    HookType.TASK_END: TaskEvent,
    HookType.USER_INPUT: UserInputEvent,
    HookType.CONTEXT_BUILD: ContextBuildEvent,
    HookType.MODEL_REQUEST: ModelRequestEvent,
    HookType.MODEL_RESPONSE: ModelResponseEvent,
    HookType.MODEL_STREAM_DELTA: ModelStreamDeltaEvent,
    HookType.TOOL_CALL: ToolCallEvent,
    HookType.TOOL_RESULT: ToolResultEvent,
    HookType.ERROR: ErrorEvent,
    HookType.BEFORE_COMPACT: CompactionEvent,
    HookType.AFTER_COMPACT: CompactionEvent,
    HookType.OUTPUT_VALIDATE: OutputValidateEvent,
}


@dataclass
class HookContext:
    """Context passed to lifecycle hook handlers."""

    extension_id: str
    hook_type: HookType
    agent: Any = None
    session: Any = None
    cwd: Path = field(default_factory=Path.cwd)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class HookDiagnostic:
    """Recorded error or circuit-breaker event during hook execution."""

    extension_id: str
    hook_type: HookType
    error: str
    fail_closed: bool = False
    circuit_tripped: bool = False
    timestamp: float = field(default_factory=time.time)


@dataclass
class HookRegistration:
    """Single registered hook handler with deterministic sort key."""

    hook_type: HookType
    handler: Callable[..., Any]
    extension_id: str = "core"
    priority: int = 100
    load_order: int = 0
    seq: int = 0
    read_only: bool = False
    fail_closed: bool = False
    accepts_context: bool = True

    @property
    def sort_key(self) -> tuple[int, int, int]:
        return (self.priority, self.load_order, self.seq)


def _accepts_two_args(fn: Callable[..., Any]) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return True
    positional = [
        p
        for p in sig.parameters.values()
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
    return has_varargs or len(positional) >= 2


def _run_awaitable_sync(awaitable: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(awaitable)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, awaitable).result()


class HookBus:
    """Deterministic, fault-contained typed hook dispatcher."""

    def __init__(self, *, max_errors_per_extension: int = 5) -> None:
        self._hooks: dict[HookType, list[HookRegistration]] = {ht: [] for ht in HookType}
        self._seq = 0
        self._disabled_extensions: set[str] = set()
        self._error_counts: dict[str, int] = {}
        self._max_errors = max_errors_per_extension
        self.diagnostics: list[HookDiagnostic] = []
        self.overhead_ms_by_extension: dict[str, float] = {}
        self.total_overhead_ms: float = 0.0
        self.logger = logging.getLogger("minisweagent.harness.hooks")

    def register(
        self,
        hook_type: HookType | str,
        handler: Callable[..., Any],
        *,
        extension_id: str = "core",
        priority: int = 100,
        load_order: int = 0,
        read_only: bool = False,
        fail_closed: bool = False,
    ) -> HookRegistration:
        ht = HookType(hook_type)
        self._seq += 1
        reg = HookRegistration(
            hook_type=ht,
            handler=handler,
            extension_id=extension_id,
            priority=priority,
            load_order=load_order,
            seq=self._seq,
            read_only=read_only,
            fail_closed=fail_closed,
            accepts_context=_accepts_two_args(handler),
        )
        self._hooks[ht].append(reg)
        self._hooks[ht].sort(key=lambda r: r.sort_key)
        return reg

    def unregister_extension(self, extension_id: str) -> None:
        for ht in HookType:
            self._hooks[ht] = [r for r in self._hooks[ht] if r.extension_id != extension_id]
        self._disabled_extensions.discard(extension_id)
        self._error_counts.pop(extension_id, None)

    def set_extension_enabled(self, extension_id: str, enabled: bool) -> None:
        if enabled:
            self._disabled_extensions.discard(extension_id)
            self._error_counts[extension_id] = 0
        else:
            self._disabled_extensions.add(extension_id)

    def list_registrations(self, hook_type: HookType | str | None = None) -> list[HookRegistration]:
        if hook_type is not None:
            return list(self._hooks[HookType(hook_type)])
        return [reg for ht in HookType for reg in self._hooks[ht]]

    def _coerce_event(self, ht: HookType, payload: HookEvent | dict[str, Any]) -> HookEvent:
        model_cls = EVENT_MODELS[ht]
        if isinstance(payload, model_cls):
            return payload
        if isinstance(payload, HookEvent):
            return model_cls(**payload.model_dump())
        return model_cls(**payload)

    def _apply_result(self, ht: HookType, event: HookEvent, result: Any, *, read_only: bool) -> HookEvent:
        if read_only or ht not in MUTATING_HOOKS or result is None:
            return event
        if isinstance(result, ToolDecision) and isinstance(event, ToolCallEvent):
            return event.model_copy(
                update={
                    "allow": result.allow,
                    "reason": result.reason or event.reason,
                    "modified_action": result.modified_action if result.modified_action is not None else event.modified_action,
                }
            )
        if isinstance(result, HookEvent):
            return self._coerce_event(ht, result)
        if isinstance(result, dict):
            return event.model_copy(update=result)
        return event

    def _is_gate_blocked(self, ht: HookType, event: HookEvent) -> bool:
        if ht == HookType.TOOL_CALL and isinstance(event, ToolCallEvent):
            return not event.allow
        if ht == HookType.USER_INPUT and isinstance(event, UserInputEvent):
            return event.abort
        if ht == HookType.OUTPUT_VALIDATE and isinstance(event, OutputValidateEvent):
            return not event.accepted
        if ht == HookType.BEFORE_COMPACT and isinstance(event, CompactionEvent):
            return event.cancel
        return False

    def _fail_closed_event(self, ht: HookType, event: HookEvent, reg: HookRegistration, exc: Exception) -> HookEvent:
        msg = f"Security gate '{reg.extension_id}' failed closed: {exc}"
        if ht == HookType.TOOL_CALL and isinstance(event, ToolCallEvent):
            return event.model_copy(update={"allow": False, "reason": msg})
        if ht == HookType.OUTPUT_VALIDATE and isinstance(event, OutputValidateEvent):
            return event.model_copy(update={"accepted": False, "feedback": msg})
        if ht == HookType.USER_INPUT and isinstance(event, UserInputEvent):
            return event.model_copy(update={"abort": True, "reason": msg})
        if ht == HookType.BEFORE_COMPACT and isinstance(event, CompactionEvent):
            return event.model_copy(update={"cancel": True})
        return event

    def dispatch(
        self,
        hook_type: HookType | str,
        payload: HookEvent | dict[str, Any] | None = None,
        *,
        agent: Any = None,
        session: Any = None,
        cwd: Path | None = None,
    ) -> HookEvent:
        """Dispatch hooks in deterministic (priority, load_order, seq) order."""
        ht = HookType(hook_type)
        event = self._coerce_event(ht, payload if payload is not None else {})
        registrations = self._hooks[ht]
        if not registrations:
            return event

        resolved_cwd = cwd or Path.cwd()
        for reg in list(registrations):
            if reg.extension_id in self._disabled_extensions:
                continue
            ctx = HookContext(
                extension_id=reg.extension_id,
                hook_type=ht,
                agent=agent,
                session=session,
                cwd=resolved_cwd,
            )
            t0 = time.perf_counter()
            try:
                raw_res = reg.handler(event, ctx) if reg.accepts_context else reg.handler(event)
                if inspect.isawaitable(raw_res):
                    raw_res = _run_awaitable_sync(raw_res)
                event = self._apply_result(ht, event, raw_res, read_only=reg.read_only)
                if ht == HookType.TOOL_CALL and isinstance(event, ToolCallEvent) and event.modified_action is not None:
                    event = event.model_copy(update={"action": event.modified_action})
            except Exception as exc:
                self._error_counts[reg.extension_id] = self._error_counts.get(reg.extension_id, 0) + 1
                tripped = 0 < self._max_errors <= self._error_counts[reg.extension_id]
                if tripped and not reg.fail_closed:
                    self._disabled_extensions.add(reg.extension_id)
                self.diagnostics.append(
                    HookDiagnostic(
                        extension_id=reg.extension_id,
                        hook_type=ht,
                        error=f"{type(exc).__name__}: {exc}",
                        fail_closed=reg.fail_closed and ht in GATE_HOOKS,
                        circuit_tripped=tripped,
                    )
                )
                self.logger.warning(
                    "Hook error in extension '%s' on %s: %s",
                    reg.extension_id,
                    ht.value,
                    exc,
                )
                if reg.fail_closed and ht in GATE_HOOKS:
                    event = self._fail_closed_event(ht, event, reg, exc)
                    break
            finally:
                dt_ms = (time.perf_counter() - t0) * 1000.0
                self.overhead_ms_by_extension[reg.extension_id] = (
                    self.overhead_ms_by_extension.get(reg.extension_id, 0.0) + dt_ms
                )
                self.total_overhead_ms += dt_ms

            if self._is_gate_blocked(ht, event):
                break
        return event
