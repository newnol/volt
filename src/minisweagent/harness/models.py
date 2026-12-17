"""Multi-provider model adapter with streaming, reasoning effort, strict-window clamping, and multi-tool support."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Literal

import litellm
import litellm.cost_calculator  # noqa: F401
from jinja2 import StrictUndefined, Template
from pydantic import BaseModel, Field

from minisweagent.exceptions import FormatError
from minisweagent.harness.hooks import HookBus, HookType
from minisweagent.harness.tools import ToolRegistry
from minisweagent.models import GLOBAL_MODEL_STATS
from minisweagent.models.utils.actions_toolcall import (
    BASH_TOOL,
    format_toolcall_observation_messages,
)
from minisweagent.models.utils.anthropic_utils import _reorder_anthropic_thinking_blocks
from minisweagent.models.utils.cache_control import set_cache_control
from minisweagent.models.utils.openai_multimodal import expand_multimodal_content
from minisweagent.models.utils.retry import retry

logger = logging.getLogger("minisweagent.harness.models")

_DEFAULT_OBSERVATION_TEMPLATE = (
    "{%- if output.output | length < 10000 -%}\n"
    "{\n"
    '  "returncode": {{ output.returncode }},\n'
    '  "output": {{ output.output | tojson }}\n'
    "  {%- if output.exception_info %}, \"exception_info\": {{ output.exception_info | tojson }}{% endif %}\n"
    "}\n"
    "{%- else -%}\n"
    "{\n"
    '  "returncode": {{ output.returncode }},\n'
    '  "output_head": {{ output.output[:5000] | tojson }},\n'
    '  "output_tail": {{ output.output[-5000:] | tojson }},\n'
    '  "elided_chars": {{ output.output | length - 10000 }},\n'
    '  "warning": "Output too long."\n'
    "  {%- if output.exception_info %}, \"exception_info\": {{ output.exception_info | tojson }}{% endif %}\n"
    "}\n"
    "{%- endif -%}"
)

_DEFAULT_FORMAT_ERROR_TEMPLATE = (
    "{% if finish_reason is defined and (finish_reason == 'length' or (finish_reason == 'tool_calls' and not has_tool_calls)) -%}\n"
    "Your previous response reached the output token limit (finish_reason={{ finish_reason }}) before completing a tool call. Respond more concisely.\n"
    "{%- else -%}\n"
    "Tool call error: {{error}}\n"
    "Every response must call one of the available tools with valid JSON arguments.\n"
    "{%- endif %}"
)


class ModelCapabilities(BaseModel):
    """Explicit provider/model capability facts (avoids brittle model-name assumptions)."""

    context_window: int | None = None
    max_output_tokens: int | None = None
    strict_window: bool = False
    input_modalities: list[Literal["text", "image"]] = Field(default_factory=lambda: ["text"])
    supports_reasoning_effort: bool = False
    supports_streaming: bool = True
    supports_native_tools: bool = True


class HarnessModelConfig(BaseModel):
    """Configuration for multi-provider HarnessModel."""

    model_name: str
    provider: str = ""
    api_base: str | None = None
    api_key_env: str | None = None
    api_key: str | None = None
    custom_llm_provider: str | None = None
    model_kwargs: dict[str, Any] = Field(default_factory=dict)
    reasoning_effort: Literal["low", "medium", "high", "max"] | None = None
    stream: bool = False
    capabilities: ModelCapabilities = Field(default_factory=ModelCapabilities)
    cost_tracking: Literal["default", "ignore_errors"] = os.getenv("MSWEA_COST_TRACKING", "default")
    set_cache_control: Literal["default_end"] | None = None
    observation_template: str = _DEFAULT_OBSERVATION_TEMPLATE
    format_error_template: str = _DEFAULT_FORMAT_ERROR_TEMPLATE
    multimodal_regex: str = ""
    litellm_model_registry: Path | str | None = os.getenv("LITELLM_MODEL_REGISTRY_PATH")


def _estimate_messages_tokens(messages: list[dict[str, Any]]) -> int:
    total_chars = 0
    for msg in messages:
        total_chars += len(json.dumps(msg, default=str))
    return max(1, total_chars // 4 + 16 * len(messages))


class HarnessModel:
    """Multi-provider, streaming-capable Model implementation supporting typed tools."""

    abort_exceptions: list[type[Exception]] = [
        litellm.exceptions.UnsupportedParamsError,
        litellm.exceptions.NotFoundError,
        litellm.exceptions.PermissionDeniedError,
        litellm.exceptions.ContextWindowExceededError,
        litellm.exceptions.AuthenticationError,
        KeyboardInterrupt,
    ]

    def __init__(
        self,
        *,
        config_class: type = HarnessModelConfig,
        tool_registry: ToolRegistry | None = None,
        hook_bus: HookBus | None = None,
        **kwargs: Any,
    ) -> None:
        self.config = config_class(**kwargs)
        self.tool_registry = tool_registry
        self.hook_bus = hook_bus
        if self.config.litellm_model_registry and Path(self.config.litellm_model_registry).is_file():
            litellm.utils.register_model(
                json.loads(Path(self.config.litellm_model_registry).read_text(encoding="utf-8"))
            )

    def _is_local_or_custom_endpoint(self) -> bool:
        name = self.config.model_name.lower()
        if any(name.startswith(prefix) for prefix in ("ollama/", "vllm/", "sglang/", "llamacpp/", "lm_studio/")):
            return True
        if self.config.api_base:
            return True
        return False

    def _resolved_api_key(self) -> str | None:
        if self.config.api_key:
            return self.config.api_key
        if self.config.api_key_env:
            return os.getenv(self.config.api_key_env)
        return None

    def _prepare_messages_for_api(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        prepared = [{k: v for k, v in msg.items() if k != "extra"} for msg in messages]
        prepared = _reorder_anthropic_thinking_blocks(prepared)
        return set_cache_control(prepared, mode=self.config.set_cache_control)

    def _active_tools(self) -> list[dict[str, Any]]:
        if not self.config.capabilities.supports_native_tools:
            return []
        if self.tool_registry is not None:
            return self.tool_registry.list_openai_tools()
        return [BASH_TOOL]

    def _allowed_tool_names(self) -> set[str]:
        if self.tool_registry is not None:
            return {t.name for t in self.tool_registry.list_tools()}
        return {"bash"}

    def _build_completion_kwargs(self, prepared: list[dict[str, Any]], **extra_kwargs: Any) -> dict[str, Any]:
        kwargs = dict(self.config.model_kwargs)
        kwargs.update(extra_kwargs)
        kwargs.setdefault("drop_params", True)

        if self.config.api_base:
            kwargs.setdefault("api_base", self.config.api_base)
        if api_key := self._resolved_api_key():
            kwargs.setdefault("api_key", api_key)
        if self.config.custom_llm_provider:
            kwargs.setdefault("custom_llm_provider", self.config.custom_llm_provider)
        elif self.config.api_base and "/" not in self.config.model_name:
            kwargs.setdefault("custom_llm_provider", "openai")

        if self.config.reasoning_effort is not None:
            kwargs.setdefault("reasoning_effort", self.config.reasoning_effort)

        tools = self._active_tools()
        if tools and "tools" not in kwargs:
            kwargs["tools"] = tools

        cap = self.config.capabilities
        if cap.max_output_tokens is not None and "max_tokens" not in kwargs:
            desired_max = cap.max_output_tokens
            if cap.strict_window and cap.context_window:
                est_input = _estimate_messages_tokens(prepared)
                safety_room = max(256, cap.context_window - est_input - 1024)
                desired_max = max(128, min(desired_max, safety_room))
            kwargs["max_tokens"] = desired_max
        return kwargs

    def _stream_completion(self, prepared: list[dict[str, Any]], completion_kwargs: dict[str, Any]) -> Any:
        stream_kwargs = dict(completion_kwargs)
        stream_kwargs["stream"] = True
        stream_kwargs.setdefault("stream_options", {"include_usage": True})
        stream_iter = litellm.completion(
            model=self.config.model_name,
            messages=prepared,
            **stream_kwargs,
        )
        chunks: list[Any] = []
        for chunk in stream_iter:
            chunks.append(chunk)
            if self.hook_bus is not None:
                choices = getattr(chunk, "choices", None) or []
                if choices:
                    delta = getattr(choices[0], "delta", None)
                    text = getattr(delta, "content", None) if delta is not None else None
                    if text:
                        self.hook_bus.dispatch(
                            HookType.MODEL_STREAM_DELTA,
                            {"delta_type": "text", "text": text, "raw": chunk},
                        )
                    tool_calls = getattr(delta, "tool_calls", None) if delta is not None else None
                    if tool_calls:
                        for tc in tool_calls:
                            self.hook_bus.dispatch(
                                HookType.MODEL_STREAM_DELTA,
                                {
                                    "delta_type": "tool_call",
                                    "text": "",
                                    "tool_call_index": getattr(tc, "index", None),
                                    "raw": tc,
                                },
                            )
        return litellm.stream_chunk_builder(chunks, messages=prepared)

    def _query(self, messages: list[dict[str, Any]], **kwargs: Any) -> Any:
        completion_kwargs = self._build_completion_kwargs(messages, **kwargs)
        try:
            if self.config.stream and self.config.capabilities.supports_streaming:
                return self._stream_completion(messages, completion_kwargs)
            return litellm.completion(
                model=self.config.model_name,
                messages=messages,
                **completion_kwargs,
            )
        except litellm.exceptions.AuthenticationError as e:
            e.message += " Configure your API key via environment variables or `mini-extra config set KEY VALUE`."
            raise

    def _extract_usage(self, response: Any) -> dict[str, int]:
        usage_obj = getattr(response, "usage", None)
        if usage_obj is None:
            return {}
        if hasattr(usage_obj, "model_dump"):
            return usage_obj.model_dump()
        if isinstance(usage_obj, dict):
            return dict(usage_obj)
        return {}

    def _calculate_cost(self, response: Any) -> dict[str, float]:
        try:
            cost = float(litellm.cost_calculator.completion_cost(response, model=self.config.model_name))
            if cost <= 0.0:
                raise ValueError(f"Cost must be > 0.0, got {cost}")
        except Exception as e:
            cost = 0.0
            ignore_missing = self.config.cost_tracking == "ignore_errors" or self._is_local_or_custom_endpoint()
            if not ignore_missing:
                msg = (
                    f"Error calculating cost for model {self.config.model_name}: {e}. "
                    "Set `cost_tracking='ignore_errors'` for custom/local models."
                )
                logger.critical(msg)
                raise RuntimeError(msg) from e
        return {"cost": cost}

    def _parse_actions(self, response: Any) -> list[dict[str, Any]]:
        choice = response.choices[0]
        tool_calls = getattr(choice.message, "tool_calls", None) or []
        finish_reason = getattr(choice, "finish_reason", None)
        if not tool_calls:
            raise FormatError(
                {
                    "role": "user",
                    "content": Template(self.config.format_error_template, undefined=StrictUndefined).render(
                        error="No tool calls found in the response. Every response MUST include at least one tool call.",
                        actions=[],
                        has_tool_calls=False,
                        finish_reason=finish_reason,
                    ),
                    "extra": {"interrupt_type": "FormatError"},
                }
            )

        allowed = self._allowed_tool_names()
        actions: list[dict[str, Any]] = []
        for tc in tool_calls:
            fn_name = tc.function.name
            error_msg = ""
            args: Any = {}
            try:
                args = json.loads(tc.function.arguments or "{}")
            except Exception as exc:
                error_msg = f"Error parsing arguments for '{fn_name}': {exc}."
            if fn_name not in allowed:
                error_msg += f" Unknown tool '{fn_name}' (allowed: {sorted(allowed)})."
            if not isinstance(args, dict):
                error_msg += f" Arguments for '{fn_name}' must be a JSON object."
            if fn_name == "bash" and isinstance(args, dict) and "command" not in args:
                error_msg += " Missing 'command' argument in bash tool call."
            if error_msg:
                raise FormatError(
                    {
                        "role": "user",
                        "content": Template(self.config.format_error_template, undefined=StrictUndefined).render(
                            actions=[],
                            error=error_msg.strip(),
                            has_tool_calls=True,
                            finish_reason=finish_reason,
                        ),
                        "extra": {"interrupt_type": "FormatError"},
                    }
                )
            action: dict[str, Any] = {
                "tool_name": fn_name,
                "arguments": args,
                "tool_call_id": tc.id,
            }
            if fn_name == "bash":
                action["command"] = args["command"]
            actions.append(action)
        return actions

    def query(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        prepared = self._prepare_messages_for_api(messages)
        for attempt in retry(logger=logger, abort_exceptions=self.abort_exceptions):
            with attempt:
                response = self._query(prepared, **kwargs)
        cost_output = self._calculate_cost(response)
        usage_dict = self._extract_usage(response)
        GLOBAL_MODEL_STATS.add(cost_output["cost"])
        try:
            actions = self._parse_actions(response)
        except FormatError as e:
            e.messages[0]["extra"].update(cost_output)
            if usage_dict:
                e.messages[0]["extra"]["usage"] = usage_dict
            try:
                e.messages[0]["extra"]["response"] = response.model_dump(mode="json")
            except Exception:
                e.messages[0]["extra"]["response"] = repr(response)
            raise
        message = response.choices[0].message.model_dump()
        message["extra"] = {
            "actions": actions,
            "response": response.model_dump(),
            **cost_output,
            "usage": usage_dict,
            "timestamp": time.time(),
        }
        return message

    def format_message(self, **kwargs: Any) -> dict[str, Any]:
        return expand_multimodal_content(kwargs, pattern=self.config.multimodal_regex)

    def format_observation_messages(
        self, message: dict[str, Any], outputs: list[dict[str, Any]], template_vars: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        actions = message.get("extra", {}).get("actions", [])
        return format_toolcall_observation_messages(
            actions=actions,
            outputs=outputs,
            observation_template=self.config.observation_template,
            template_vars=template_vars,
            multimodal_regex=self.config.multimodal_regex,
        )

    def get_template_vars(self, **kwargs: Any) -> dict[str, Any]:
        dumped = self.config.model_dump(exclude={"api_key"})
        return dumped | kwargs

    def serialize(self) -> dict[str, Any]:
        return {
            "info": {
                "config": {
                    "model": self.config.model_dump(mode="json", exclude={"api_key"}),
                    "model_type": f"{self.__class__.__module__}.{self.__class__.__name__}",
                }
            }
        }
