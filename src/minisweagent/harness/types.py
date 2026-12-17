"""Core execution state, cancellation, resource limits, and telemetry types."""

from __future__ import annotations

import threading
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from minisweagent.exceptions import InterruptAgentFlow


class ExecutionPhase(str, Enum):
    """Lifecycle phase of a harness agent execution."""

    IDLE = "idle"
    INITIALIZING = "initializing"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    LIMIT_EXCEEDED = "limit_exceeded"


class CancelledExecution(InterruptAgentFlow):
    """Raised when cooperative cancellation is triggered via CancelToken."""


class CancelToken:
    """Thread-safe cooperative cancellation token with one-way parent-to-child propagation."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._reason = ""
        self._children: list[CancelToken] = []

    def cancel(self, reason: str = "Cancelled by caller") -> None:
        with self._lock:
            self._reason = reason
            self._event.set()
            children = list(self._children)
        for child in children:
            child.cancel(reason)

    def create_child(self) -> CancelToken:
        """Create a child CancelToken linked to parent cancellation (one-way)."""
        child = CancelToken()
        with self._lock:
            cancelled = self._event.is_set()
            reason = self._reason
            self._children.append(child)
        if cancelled:
            child.cancel(reason or "Parent cancelled")
        return child

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason

    def check(self) -> None:
        """Raise CancelledExecution if cancellation has been requested."""
        if self._event.is_set():
            reason = self.reason or "CancelledExecution"
            raise CancelledExecution(
                {
                    "role": "exit",
                    "content": reason,
                    "extra": {"exit_status": "CancelledExecution", "submission": ""},
                }
            )


class ResourceLimits(BaseModel):
    """Execution bounds enforced by HarnessAgent."""

    step_limit: int = 0
    cost_limit: float = 3.0
    wall_time_limit_seconds: int = 0
    token_limit: int = 0
    max_consecutive_format_errors: int = 3


class TokenUsage(BaseModel):
    """Token consumption accounting across model calls."""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0

    def add(self, other: TokenUsage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cached_tokens += other.cached_tokens
        self.reasoning_tokens += other.reasoning_tokens
        self.total_tokens += other.total_tokens

    @classmethod
    def from_message(cls, message: dict[str, Any]) -> TokenUsage:
        extra = message.get("extra", {})
        if isinstance(usage := extra.get("usage"), dict):
            return cls._from_usage_dict(usage)
        response = extra.get("response")
        if isinstance(response, dict) and isinstance(resp_usage := response.get("usage"), dict):
            return cls._from_usage_dict(resp_usage)
        return cls()

    @classmethod
    def _from_usage_dict(cls, usage: dict[str, Any]) -> TokenUsage:
        input_tokens = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
        prompt_details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
        output_details = usage.get("completion_tokens_details") or usage.get("output_tokens_details") or {}
        cached_tokens = int(
            usage.get("cached_tokens")
            or usage.get("cache_read_input_tokens")
            or (prompt_details.get("cached_tokens") if isinstance(prompt_details, dict) else 0)
            or 0
        )
        reasoning_tokens = int(
            usage.get("reasoning_tokens")
            or (output_details.get("reasoning_tokens") if isinstance(output_details, dict) else 0)
            or 0
        )
        total_tokens = int(usage.get("total_tokens") or (input_tokens + output_tokens))
        return cls(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=cached_tokens,
            reasoning_tokens=reasoning_tokens,
            total_tokens=total_tokens,
        )


class RunMetrics(BaseModel):
    """Observable execution metrics recorded over a single task run."""

    phase: ExecutionPhase = ExecutionPhase.IDLE
    model_calls: int = 0
    tool_calls: int = 0
    cost_usd: float = 0.0
    tokens: TokenUsage = Field(default_factory=TokenUsage)
    elapsed_seconds: float = 0.0
    extension_overhead_ms: float = 0.0
    context_tokens_peak: int = 0
    errors: int = 0
    timeouts: int = 0
    format_errors: int = 0
