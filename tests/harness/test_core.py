"""Tests for Agent Core (HarnessAgent) parity with DefaultAgent, cancellation, and limits."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from minisweagent.agents import get_agent_class
from minisweagent.agents.default import DefaultAgent
from minisweagent.environments.local import LocalEnvironment
from minisweagent.exceptions import FormatError
from minisweagent.harness.core import HarnessAgent, HarnessAgentConfig
from minisweagent.harness.types import CancelToken, ExecutionPhase
from minisweagent.models.test_models import (
    DeterministicModel,
    DeterministicResponseAPIToolcallModel,
    DeterministicToolcallModel,
    make_output,
    make_response_api_output,
    make_toolcall_output,
)


def _strip_timestamps(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cleaned = []
    for msg in messages:
        copy_msg = dict(msg)
        if isinstance(copy_msg.get("extra"), dict):
            extra = dict(copy_msg["extra"])
            extra.pop("timestamp", None)
            copy_msg["extra"] = extra
        cleaned.append(copy_msg)
    return cleaned


def _make_text(outputs_spec: list[tuple[str, list[dict[str, Any]]]]) -> DeterministicModel:
    return DeterministicModel(outputs=[make_output(content, actions) for content, actions in outputs_spec])


def _make_toolcall(outputs_spec: list[tuple[str, list[dict[str, Any]]]]) -> DeterministicToolcallModel:
    outputs = []
    for i, (content, actions) in enumerate(outputs_spec):
        tc_actions = []
        tool_calls = []
        for j, action in enumerate(actions):
            tc_id = f"call_{i}_{j}"
            tc_actions.append({"command": action["command"], "tool_call_id": tc_id})
            tool_calls.append(
                {
                    "id": tc_id,
                    "type": "function",
                    "function": {"name": "bash", "arguments": f'{{"command": "{action["command"]}"}}'},
                }
            )
        outputs.append(make_toolcall_output(content, tool_calls, tc_actions))
    return DeterministicToolcallModel(outputs=outputs)


def _make_response_api(outputs_spec: list[tuple[str, list[dict[str, Any]]]]) -> DeterministicResponseAPIToolcallModel:
    outputs = []
    for i, (content, actions) in enumerate(outputs_spec):
        api_actions = []
        for j, action in enumerate(actions):
            api_actions.append({"command": action["command"], "tool_call_id": f"call_resp_{i}_{j}"})
        outputs.append(make_response_api_output(content, api_actions))
    return DeterministicResponseAPIToolcallModel(outputs=outputs)


@pytest.fixture
def upstream_agent_configs() -> dict[str, dict[str, Any]]:
    default_cfg = yaml.safe_load(Path("src/minisweagent/config/default.yaml").read_text())["agent"]
    mini_cfg = yaml.safe_load(Path("src/minisweagent/config/mini.yaml").read_text())["agent"]
    return {
        "text": {k: v for k, v in default_cfg.items() if k in HarnessAgentConfig.model_fields},
        "toolcall": {k: v for k, v in mini_cfg.items() if k in HarnessAgentConfig.model_fields},
        "response_api": {k: v for k, v in mini_cfg.items() if k in HarnessAgentConfig.model_fields},
    }


@pytest.mark.parametrize("mode", ["text", "toolcall", "response_api"])
def test_harness_agent_parity_with_default_agent(mode: str, upstream_agent_configs: dict[str, dict[str, Any]], tmp_path: Path):
    factories = {
        "text": _make_text,
        "toolcall": _make_toolcall,
        "response_api": _make_response_api,
    }
    factory = factories[mode]
    cfg = upstream_agent_configs[mode]
    steps = [
        ("Step 1", [{"command": "echo alpha"}]),
        ("Step 2 empty", []),
        ("Step 3 submit", [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho 'final-ok'"}]),
    ]

    default_agent = DefaultAgent(
        model=factory(steps),
        env=LocalEnvironment(cwd=str(tmp_path)),
        **cfg,
    )
    harness_agent = HarnessAgent(
        model=factory(steps),
        env=LocalEnvironment(cwd=str(tmp_path)),
        **cfg,
    )

    default_info = default_agent.run("Solve parity check")
    harness_info = harness_agent.run("Solve parity check")

    assert harness_info == default_info
    assert harness_info["exit_status"] == "Submitted"
    assert harness_info["submission"] == "final-ok\n"
    assert harness_agent.n_calls == default_agent.n_calls == 3
    assert harness_agent.cost == default_agent.cost == 3.0
    assert harness_agent.phase == ExecutionPhase.COMPLETED
    assert _strip_timestamps(harness_agent.messages) == _strip_timestamps(default_agent.messages)
    assert harness_agent.serialize()["trajectory_format"] == "mini-swe-agent-1.1"


class _FormatErrorThenRecoverModel(DeterministicToolcallModel):
    def query(self, messages: list[dict[str, str]], **kwargs: Any) -> dict[str, Any]:
        self.current_index += 1
        output = self.config.outputs[self.current_index]
        if output.get("_format_error"):
            raise FormatError(
                {
                    "role": "user",
                    "content": "Format error occurred",
                    "extra": {"interrupt_type": "FormatError", "cost": 0.5},
                }
            )
        return output


def test_format_error_recovery_and_limit_parity(tmp_path: Path):
    outputs = [
        {"_format_error": True},
        _make_toolcall([("Recovered", [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho ok"}])]).config.outputs[0],
    ]
    default_agent = DefaultAgent(
        model=_FormatErrorThenRecoverModel(outputs=outputs),
        env=LocalEnvironment(cwd=str(tmp_path)),
        max_consecutive_format_errors=2,
        system_template="sys",
        instance_template="{{task}}",
    )
    harness_agent = HarnessAgent(
        model=_FormatErrorThenRecoverModel(outputs=outputs),
        env=LocalEnvironment(cwd=str(tmp_path)),
        max_consecutive_format_errors=2,
        system_template="sys",
        instance_template="{{task}}",
    )

    assert harness_agent.run("Recover task") == default_agent.run("Recover task")
    assert harness_agent.cost == default_agent.cost == 1.5
    assert harness_agent.metrics.format_errors == 1
    assert harness_agent.phase == ExecutionPhase.COMPLETED


def test_repeated_format_error_fails_like_default(tmp_path: Path):
    outputs = [{"_format_error": True}, {"_format_error": True}, {"_format_error": True}]
    agent = HarnessAgent(
        model=_FormatErrorThenRecoverModel(outputs=outputs),
        env=LocalEnvironment(cwd=str(tmp_path)),
        max_consecutive_format_errors=2,
    )
    info = agent.run("Fail repeatedly")
    assert info["exit_status"] == "RepeatedFormatError"
    assert agent.phase == ExecutionPhase.FAILED
    assert agent.n_calls == 2


def test_cancel_token_aborts_execution_cleanly(tmp_path: Path):
    cancel_token = CancelToken()

    class _CancellingModel(DeterministicModel):
        def query(self, messages: list[dict[str, str]], **kwargs: Any) -> dict[str, Any]:
            result = super().query(messages, **kwargs)
            if self.current_index == 0:
                cancel_token.cancel("Stop requested by test")
            return result

    agent = HarnessAgent(
        model=_CancellingModel(
            outputs=[
                make_output("step 1", [{"command": "echo first"}]),
                make_output("step 2", [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho second"}]),
            ]
        ),
        env=LocalEnvironment(cwd=str(tmp_path)),
        cancel_token=cancel_token,
    )
    info = agent.run("Cancel mid-run")
    assert info["exit_status"] == "CancelledExecution"
    assert agent.phase == ExecutionPhase.CANCELLED
    assert agent.n_calls == 1


def test_token_limit_and_cost_limit_enforcement(tmp_path: Path):
    output_with_tokens = make_output("step 1", [{"command": "echo one"}], cost=0.2)
    output_with_tokens["extra"]["usage"] = {"input_tokens": 60, "output_tokens": 50, "total_tokens": 110}
    output_submit = make_output("step 2", [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho done"}], cost=0.2)
    output_submit["extra"]["usage"] = {"input_tokens": 80, "output_tokens": 40, "total_tokens": 120}

    agent = HarnessAgent(
        model=DeterministicModel(outputs=[output_with_tokens, output_submit]),
        env=LocalEnvironment(cwd=str(tmp_path)),
        token_limit=100,
    )
    info = agent.run("Token bounded run")
    assert info["exit_status"] == "LimitsExceeded"
    assert agent.phase == ExecutionPhase.LIMIT_EXCEEDED
    assert agent.metrics.tokens.total_tokens == 110
    assert agent.n_calls == 1


def test_agent_registry_resolves_harness():
    assert get_agent_class("harness") is HarnessAgent
