"""Tests for typed lifecycle hooks, deterministic ordering, gates, and fault containment."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from minisweagent.environments.local import LocalEnvironment
from minisweagent.harness.core import HarnessAgent
from minisweagent.harness.hooks import HookBus, HookType, ToolDecision
from minisweagent.harness.types import ExecutionPhase
from minisweagent.models.test_models import (
    DeterministicModel,
    DeterministicToolcallModel,
    make_output,
    make_toolcall_output,
)


def test_deterministic_hook_ordering_and_overhead_measurement():
    bus = HookBus()
    trace: list[str] = []

    bus.register(
        HookType.CONTEXT_BUILD,
        lambda ev, ctx: trace.append(f"p200:{ctx.extension_id}") or None,
        extension_id="ext_late",
        priority=200,
        load_order=0,
    )
    bus.register(
        HookType.CONTEXT_BUILD,
        lambda ev, ctx: trace.append(f"p50_load1:{ctx.extension_id}") or None,
        extension_id="ext_b",
        priority=50,
        load_order=1,
    )
    bus.register(
        HookType.CONTEXT_BUILD,
        lambda ev, ctx: trace.append(f"p50_load0_first:{ctx.extension_id}") or None,
        extension_id="ext_a",
        priority=50,
        load_order=0,
    )
    bus.register(
        HookType.CONTEXT_BUILD,
        lambda ev, ctx: trace.append(f"p50_load0_second:{ctx.extension_id}") or None,
        extension_id="ext_a",
        priority=50,
        load_order=0,
    )

    bus.dispatch(HookType.CONTEXT_BUILD, {"messages": []})
    assert trace == [
        "p50_load0_first:ext_a",
        "p50_load0_second:ext_a",
        "p50_load1:ext_b",
        "p200:ext_late",
    ]
    assert bus.total_overhead_ms > 0.0
    assert set(bus.overhead_ms_by_extension) == {"ext_a", "ext_b", "ext_late"}


def test_chained_transforms_and_tool_gate_in_agent_loop(tmp_path: Path):
    bus = HookBus()
    events_seen: list[str] = []

    async def async_task_observer(ev, ctx):
        events_seen.append(f"task_start:{ev.task}")

    def rewrite_input(ev, ctx):
        return {"task": f"{ev.task} [rewritten]"}

    def gate_tool(ev, ctx):
        cmd = ev.action.get("command", "")
        if "rm -rf" in cmd:
            return ToolDecision(allow=False, reason="Destructive command blocked")
        if "echo replace_me" in cmd:
            return ToolDecision(allow=True, modified_action={"command": "echo replaced_ok"})
        return ToolDecision(allow=True)

    def tag_result(ev, ctx):
        updated = dict(ev.output)
        updated["output"] = f"[TAGGED] {updated.get('output', '')}"
        return {"output": updated}

    bus.register(HookType.USER_INPUT, rewrite_input, extension_id="input_rewriter")
    bus.register(HookType.TASK_START, async_task_observer, extension_id="observer")
    bus.register(HookType.TOOL_CALL, gate_tool, extension_id="safety_gate", fail_closed=True)
    bus.register(HookType.TOOL_RESULT, tag_result, extension_id="result_tagger")
    bus.register(HookType.TASK_END, lambda ev: events_seen.append(f"task_end:{ev.result['exit_status']}"))

    agent = HarnessAgent(
        model=DeterministicModel(
            outputs=[
                make_output("danger", [{"command": "rm -rf /tmp/nonexistent"}]),
                make_output("mutate", [{"command": "echo replace_me"}]),
                make_output("done", [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho ok"}]),
            ]
        ),
        env=LocalEnvironment(cwd=str(tmp_path)),
        hook_bus=bus,
    )
    info = agent.run("Solve task")
    assert info["exit_status"] == "Submitted"
    assert events_seen == ["task_start:Solve task [rewritten]", "task_end:Submitted"]
    assert "Tool execution blocked: Destructive command blocked" in agent.messages[3]["content"]
    assert "[TAGGED] replaced_ok" in agent.messages[5]["content"]
    assert agent.metrics.extension_overhead_ms > 0.0


def test_output_validate_rejects_then_accepts_toolcall_mode(tmp_path: Path):
    bus = HookBus()
    attempts = 0

    def require_verified_output(ev, ctx):
        nonlocal attempts
        attempts += 1
        if "VERIFIED" not in ev.submission:
            return {"accepted": False, "feedback": "Please include VERIFIED marker before submitting."}
        return {"accepted": True}

    bus.register(HookType.OUTPUT_VALIDATE, require_verified_output, extension_id="verifier")

    outputs = [
        make_toolcall_output(
            "submit 1",
            [{"id": "call_1", "type": "function", "function": {"name": "bash", "arguments": '{"command": "submit1"}'}}],
            [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho draft", "tool_call_id": "call_1"}],
        ),
        make_toolcall_output(
            "submit 2",
            [{"id": "call_2", "type": "function", "function": {"name": "bash", "arguments": '{"command": "submit2"}'}}],
            [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho VERIFIED", "tool_call_id": "call_2"}],
        ),
    ]
    agent = HarnessAgent(
        model=DeterministicToolcallModel(outputs=outputs),
        env=LocalEnvironment(cwd=str(tmp_path)),
        hook_bus=bus,
    )
    info = agent.run("Validate submission")
    assert attempts == 2
    assert info["exit_status"] == "Submitted"
    assert "VERIFIED" in info["submission"]
    # Tool call 1 must have a matching tool observation carrying the rejection feedback.
    tool_obs = [m for m in agent.messages if m.get("role") == "tool" and m.get("tool_call_id") == "call_1"]
    assert len(tool_obs) == 1
    assert "VERIFIED marker" in tool_obs[0]["content"]


def test_buggy_extension_contained_and_security_gate_fails_closed(tmp_path: Path):
    bus = HookBus(max_errors_per_extension=2)

    def buggy_observer(ev, ctx):
        raise RuntimeError("boom in observer")

    def broken_gate(ev, ctx):
        raise ValueError("policy evaluator crashed")

    bus.register(HookType.MODEL_REQUEST, buggy_observer, extension_id="buggy_ext")
    bus.register(HookType.TOOL_CALL, broken_gate, extension_id="strict_gate", fail_closed=True)

    agent = HarnessAgent(
        model=DeterministicModel(
            outputs=[
                make_output("step 1", [{"command": "echo should_be_blocked"}]),
                make_output("step 2", [{"command": "echo also_blocked"}]),
                make_output("step 3", [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho done"}]),
            ]
        ),
        env=LocalEnvironment(cwd=str(tmp_path)),
        hook_bus=bus,
    )
    # Force step 3 to bypass strict gate only? No, broken_gate blocks bash submit too unless disabled;
    # here test 2 steps hitting limits or check step 1 blocked and buggy_ext tripped after 2 errors!
    agent.config.step_limit = 2
    info = agent.run("Fault containment test")
    assert info["exit_status"] == "LimitsExceeded"
    assert agent.phase == ExecutionPhase.LIMIT_EXCEEDED
    assert "Security gate 'strict_gate' failed closed" in agent.messages[3]["content"]
    buggy_diags = [d for d in bus.diagnostics if d.extension_id == "buggy_ext"]
    assert len(buggy_diags) == 2
    assert buggy_diags[1].circuit_tripped is True


async def test_async_hook_runs_cleanly_inside_active_event_loop():
    bus = HookBus()

    async def async_ctx_hook(ev, ctx):
        return {"messages": [*ev.messages, {"role": "system", "content": "async-added"}]}

    bus.register(HookType.CONTEXT_BUILD, async_ctx_hook, extension_id="async_ext")
    res: Any = bus.dispatch(HookType.CONTEXT_BUILD, {"messages": [{"role": "user", "content": "hi"}]})
    assert len(res.messages) == 2
    assert res.messages[1]["content"] == "async-added"
