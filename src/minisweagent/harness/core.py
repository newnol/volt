"""Minimal extensible agent core preserving upstream mini-swe-agent parity."""

from __future__ import annotations

import json
import logging
import time
import traceback
from pathlib import Path
from typing import Any

from jinja2 import StrictUndefined, Template
from pydantic import BaseModel

from minisweagent import Environment, Model, __version__
from minisweagent.exceptions import (
    FormatError,
    InterruptAgentFlow,
    LimitsExceeded,
    Submitted,
    TimeExceeded,
    UserInterruption,
)
from minisweagent.harness.types import (
    CancelledExecution,
    CancelToken,
    ExecutionPhase,
    ResourceLimits,
    RunMetrics,
    TokenUsage,
)
from minisweagent.utils.serialize import recursive_merge


class HarnessAgentConfig(BaseModel):
    """Configuration for HarnessAgent, backward-compatible with AgentConfig."""

    system_template: str = "You are a helpful assistant that can interact with a computer."
    instance_template: str = "{{task}}"
    step_limit: int = 0
    cost_limit: float = 3.0
    wall_time_limit_seconds: int = 0
    token_limit: int = 0
    max_consecutive_format_errors: int = 3
    output_path: Path | None = None
    redact_trajectories: bool = False

    def to_resource_limits(self) -> ResourceLimits:
        return ResourceLimits(
            step_limit=self.step_limit,
            cost_limit=self.cost_limit,
            wall_time_limit_seconds=self.wall_time_limit_seconds,
            token_limit=self.token_limit,
            max_consecutive_format_errors=self.max_consecutive_format_errors,
        )


class HarnessAgent:
    """Composable agent core that matches DefaultAgent when optional subsystems are disabled."""

    def __init__(
        self,
        model: Model,
        env: Environment,
        *,
        config_class: type = HarnessAgentConfig,
        hook_bus: Any = None,
        tool_executor: Any = None,
        context_pipeline: Any = None,
        session_manager: Any = None,
        cancel_token: CancelToken | None = None,
        secret_redactor: Any = None,
        **kwargs: Any,
    ) -> None:
        self.config = config_class(**kwargs)
        self.messages: list[dict[str, Any]] = []
        self.model = model
        self.env = env
        self.hook_bus = hook_bus
        self.tool_executor = tool_executor
        self.context_pipeline = context_pipeline
        self.session_manager = session_manager
        self.cancel_token = cancel_token or CancelToken()
        self.secret_redactor = secret_redactor
        self.extra_template_vars: dict[str, Any] = {}
        self.logger = logging.getLogger("minisweagent.harness.core")
        self.cost = 0.0
        self.n_calls = 0
        self.n_consecutive_format_errors = 0
        self._start_time = time.time()
        self.phase = ExecutionPhase.IDLE
        self.metrics = RunMetrics()

    def get_template_vars(self, **kwargs: Any) -> dict[str, Any]:
        return recursive_merge(
            self.config.model_dump(),
            self.env.get_template_vars(),
            self.model.get_template_vars(),
            {
                "n_model_calls": self.n_calls,
                "model_cost": self.cost,
                "elapsed_seconds": int(time.time() - self._start_time),
            },
            self.extra_template_vars,
            kwargs,
        )

    def _render_template(self, template: str) -> str:
        return Template(template, undefined=StrictUndefined).render(**self.get_template_vars())

    def add_messages(self, *messages: dict[str, Any]) -> list[dict[str, Any]]:
        self.logger.debug(messages)
        self.messages.extend(messages)
        if self.session_manager is not None:
            for msg in messages:
                if msg.get("role") != "exit":
                    self.session_manager.append_message(msg)
        return list(messages)

    def handle_uncaught_exception(self, e: Exception) -> list[dict[str, Any]]:
        return self.add_messages(
            self.model.format_message(
                role="exit",
                content=str(e),
                extra={
                    "exit_status": type(e).__name__,
                    "submission": "",
                    "exception_str": str(e),
                    "traceback": traceback.format_exc(),
                },
            )
        )

    def _emit_hook(self, hook_name: str, payload: Any) -> Any:
        if self.hook_bus is None:
            return payload
        env_cwd = getattr(getattr(self.env, "config", None), "cwd", None)
        result = self.hook_bus.dispatch(
            hook_name,
            payload,
            cwd=Path(env_cwd) if env_cwd else None,
            agent=self,
            session=self.session_manager,
        )
        self.metrics.extension_overhead_ms = self.hook_bus.total_overhead_ms
        return result

    def _set_phase(self, phase: ExecutionPhase) -> None:
        self.phase = phase
        self.metrics.phase = phase

    def _record_usage(self, message: dict[str, Any]) -> None:
        usage = TokenUsage.from_message(message)
        self.metrics.tokens.add(usage)

    def _prepare_context(self) -> list[dict[str, Any]]:
        if self.context_pipeline is not None:
            built = self.context_pipeline.build(self.messages, agent=self)
            working_messages = built.messages
            self.metrics.context_tokens_peak = max(
                self.metrics.context_tokens_peak, built.metrics.estimated_tokens_after
            )
        else:
            working_messages = self.messages
        if self.hook_bus is not None:
            working_messages = self._emit_hook("context_build", {"messages": working_messages})["messages"]
        return working_messages

    def run(self, task: str = "", **kwargs: Any) -> dict[str, Any]:
        """Run step() until task completes, hits a limit, or is cancelled."""
        self._start_time = time.time()
        self.metrics = RunMetrics(phase=ExecutionPhase.INITIALIZING)
        self._set_phase(ExecutionPhase.INITIALIZING)
        self.extra_template_vars |= {"task": task, **kwargs}
        self.messages = self.session_manager.restore_context() if self.session_manager is not None else []

        if self.hook_bus is not None:
            user_input = self._emit_hook("user_input", {"task": task, "kwargs": kwargs, "abort": False, "reason": ""})
            if user_input.get("abort"):
                reason = user_input.get("reason") or "Aborted by user_input hook"
                self._set_phase(ExecutionPhase.CANCELLED)
                self.add_messages(
                    {
                        "role": "exit",
                        "content": reason,
                        "extra": {"exit_status": "CancelledExecution", "submission": ""},
                    }
                )
                return self.messages[-1].get("extra", {})
            task = user_input.get("task", task)
            self.extra_template_vars["task"] = task

        if not self.messages or self.messages[0].get("role") != "system":
            system_message = self.model.format_message(
                role="system", content=self._render_template(self.config.system_template)
            )
            if self.messages:
                self.messages.insert(0, system_message)
            else:
                self.add_messages(system_message)
        self.add_messages(
            self.model.format_message(role="user", content=self._render_template(self.config.instance_template))
        )
        self._set_phase(ExecutionPhase.RUNNING)
        self._emit_hook("task_start", {"task": task})

        try:
            while True:
                try:
                    self.cancel_token.check()
                    self.step()
                    self.n_consecutive_format_errors = 0
                except FormatError as e:
                    self.cost += e.messages[0].get("extra", {}).get("cost", 0.0)
                    self.metrics.cost_usd = self.cost
                    self.metrics.format_errors += 1
                    self.metrics.errors += 1
                    self._record_usage(e.messages[0])
                    self._emit_hook("error", {"error": e, "error_type": "FormatError"})
                    self.n_consecutive_format_errors += 1
                    if 0 < self.config.max_consecutive_format_errors <= self.n_consecutive_format_errors:
                        self._set_phase(ExecutionPhase.FAILED)
                        self.add_messages(
                            *e.messages,
                            {
                                "role": "exit",
                                "content": "RepeatedFormatError",
                                "extra": {"exit_status": "RepeatedFormatError", "submission": ""},
                            },
                        )
                    else:
                        self.add_messages(*e.messages)
                except (LimitsExceeded, TimeExceeded) as e:
                    self._set_phase(ExecutionPhase.LIMIT_EXCEEDED)
                    self.add_messages(*e.messages)
                except (CancelledExecution, UserInterruption) as e:
                    self._set_phase(ExecutionPhase.CANCELLED)
                    self.add_messages(*e.messages)
                except Submitted as e:
                    if self.hook_bus is not None and not getattr(e, "_validated", False):
                        submission = e.messages[0].get("extra", {}).get("submission", "")
                        verdict = self._emit_hook(
                            "output_validate",
                            {"submission": submission, "accepted": True, "feedback": ""},
                        )
                        if not verdict.get("accepted", True):
                            feedback = verdict.get("feedback") or "Submission rejected by output_validate hook."
                            self.add_messages({"role": "user", "content": feedback})
                            continue
                    self._set_phase(ExecutionPhase.COMPLETED)
                    self.add_messages(*e.messages)
                except InterruptAgentFlow as e:
                    self._set_phase(ExecutionPhase.COMPLETED)
                    self.add_messages(*e.messages)
                except Exception as e:
                    self._set_phase(ExecutionPhase.FAILED)
                    self.metrics.errors += 1
                    self._emit_hook("error", {"error": e, "error_type": type(e).__name__})
                    self.handle_uncaught_exception(e)
                    raise
                finally:
                    self.metrics.elapsed_seconds = time.time() - self._start_time
                    self.save(self.config.output_path)
                if self.messages[-1].get("role") == "exit":
                    break
        finally:
            self.metrics.elapsed_seconds = time.time() - self._start_time
            self.metrics.model_calls = self.n_calls
            self.metrics.cost_usd = self.cost
            if self.hook_bus is not None:
                self._emit_hook("task_end", {"metrics": self.metrics, "result": self.messages[-1].get("extra", {})})

        return self.messages[-1].get("extra", {})

    def step(self) -> list[dict[str, Any]]:
        """Query the model and execute resulting actions."""
        return self.execute_actions(self.query())

    def query(self) -> dict[str, Any]:
        """Enforce limits, build context, query the model, and update metrics."""
        self.cancel_token.check()
        if 0 < self.config.step_limit <= self.n_calls or 0 < self.config.cost_limit <= self.cost:
            raise LimitsExceeded(
                {
                    "role": "exit",
                    "content": "LimitsExceeded",
                    "extra": {"exit_status": "LimitsExceeded", "submission": ""},
                }
            )
        if 0 < self.config.token_limit <= self.metrics.tokens.total_tokens:
            raise LimitsExceeded(
                {
                    "role": "exit",
                    "content": "TokenLimitExceeded",
                    "extra": {"exit_status": "LimitsExceeded", "submission": ""},
                }
            )
        if 0 < self.config.wall_time_limit_seconds <= int(time.time() - self._start_time):
            raise TimeExceeded(
                {
                    "role": "exit",
                    "content": "TimeExceeded",
                    "extra": {"exit_status": "TimeExceeded", "submission": ""},
                }
            )

        context_messages = self._prepare_context()
        query_kwargs: dict[str, Any] = {}
        if self.hook_bus is not None:
            req = self._emit_hook("model_request", {"messages": context_messages, "kwargs": query_kwargs})
            context_messages = req["messages"]
            query_kwargs = req["kwargs"]

        self.n_calls += 1
        self.metrics.model_calls = self.n_calls
        message = self.model.query(context_messages, **query_kwargs)
        if self.hook_bus is not None:
            message = self._emit_hook("model_response", {"message": message})["message"]

        self.cost += message.get("extra", {}).get("cost", 0.0)
        self.metrics.cost_usd = self.cost
        self._record_usage(message)
        self.add_messages(message)
        return message

    def _execute_single_action(self, action: dict[str, Any]) -> dict[str, Any]:
        self.cancel_token.check()
        if self.hook_bus is not None:
            decision = self._emit_hook(
                "tool_call",
                {"action": action, "allow": True, "reason": "", "modified_action": None},
            )
            if not decision.get("allow", True):
                reason = decision.get("reason") or "Blocked by tool_call hook"
                return {
                    "output": f"Tool execution blocked: {reason}",
                    "returncode": -1,
                    "exception_info": reason,
                    "extra": {"blocked": True},
                }
            if decision.get("modified_action") is not None:
                action = decision["modified_action"]

        self.metrics.tool_calls += 1
        if self.tool_executor is not None:
            output = self.tool_executor.execute(action, env=self.env)
        else:
            output = self.env.execute(action)

        if output.get("extra", {}).get("exception_type") == "TimeoutExpired" or "timed out" in str(
            output.get("exception_info", "")
        ).lower():
            self.metrics.timeouts += 1

        if self.hook_bus is not None:
            output = self._emit_hook("tool_result", {"action": action, "output": output})["output"]
        return output

    def execute_actions(self, message: dict[str, Any]) -> list[dict[str, Any]]:
        """Execute actions from a model message and record observations."""
        actions = message.get("extra", {}).get("actions", [])
        if self.hook_bus is None and self.tool_executor is None and self.session_manager is None:
            outputs = [self.env.execute(action) for action in actions]
            self.metrics.tool_calls += len(outputs)
            return self.add_messages(*self.model.format_observation_messages(message, outputs, self.get_template_vars()))

        outputs: list[dict[str, Any]] = []
        for action in actions:
            try:
                outputs.append(self._execute_single_action(action))
            except Submitted as e:
                submission = e.messages[0].get("extra", {}).get("submission", "")
                if self.hook_bus is not None:
                    verdict = self._emit_hook(
                        "output_validate",
                        {"submission": submission, "accepted": True, "feedback": ""},
                    )
                    if not verdict.get("accepted", True):
                        feedback = verdict.get("feedback") or "Submission rejected by output_validate hook."
                        outputs.append(
                            {
                                "output": f"Submission rejected: {feedback}",
                                "returncode": 1,
                                "exception_info": feedback,
                                "extra": {"validation_rejected": True},
                            }
                        )
                        continue
                    e._validated = True  # type: ignore[attr-defined]
                if self.session_manager is not None:
                    outputs.append({"output": submission, "returncode": 0, "exception_info": ""})
                if outputs:
                    self.add_messages(
                        *self.model.format_observation_messages(message, outputs, self.get_template_vars())
                    )
                raise
        return self.add_messages(*self.model.format_observation_messages(message, outputs, self.get_template_vars()))

    def serialize(self, *extra_dicts: dict[str, Any]) -> dict[str, Any]:
        """Serialize agent state to a mini-swe-agent-1.1 compatible dictionary."""
        last_message = self.messages[-1] if self.messages else {}
        last_extra = last_message.get("extra", {})
        agent_data = {
            "info": {
                "model_stats": {
                    "instance_cost": self.cost,
                    "api_calls": self.n_calls,
                },
                "config": {
                    "agent": self.config.model_dump(mode="json"),
                    "agent_type": f"{self.__class__.__module__}.{self.__class__.__name__}",
                },
                "mini_version": __version__,
                "exit_status": last_extra.get("exit_status", ""),
                "submission": last_extra.get("submission", ""),
            },
            "messages": self.messages,
            "trajectory_format": "mini-swe-agent-1.1",
        }
        data = recursive_merge(agent_data, self.model.serialize(), self.env.serialize(), *extra_dicts)
        if self.config.redact_trajectories and self.secret_redactor is not None:
            data = self.secret_redactor.redact(data)
        return data

    def save(self, path: Path | None, *extra_dicts: dict[str, Any]) -> dict[str, Any]:
        """Save the trajectory of the agent to `path` if given and return serialized data."""
        data = self.serialize(*extra_dicts)
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=2))
        return data
