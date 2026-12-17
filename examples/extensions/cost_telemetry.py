"""Example observability extension: tracks token velocity, cost alerts, and run summaries."""

from __future__ import annotations

import logging

from minisweagent.harness.extensions import ExtensionAPI, ExtensionManifest, Permission
from minisweagent.harness.hooks import HookContext, HookType, ModelResponseEvent, TaskEvent
from minisweagent.harness.types import TokenUsage

MANIFEST = ExtensionManifest(
    name="cost-telemetry",
    version="1.0.0",
    description="Tracks per-turn token/cost telemetry and emits budget alerts.",
    permissions={Permission.HOOKS_READ, Permission.SESSION_WRITE},
    config_schema={
        "type": "object",
        "properties": {
            "warn_cost_usd": {"type": "number", "minimum": 0},
        },
        "additionalProperties": False,
    },
    load_priority=90,
)

logger = logging.getLogger("mini_agent.examples.cost_telemetry")


def activate(api: ExtensionAPI) -> None:
    """Subscribe to MODEL_RESPONSE and TASK_END for lightweight telemetry."""
    cfg = api.get_config()
    warn_threshold = float(cfg.get("warn_cost_usd", 1.0))
    step_events: list[dict[str, float | int]] = []

    def on_model_response(event: ModelResponseEvent, ctx: HookContext) -> None:
        extra = event.message.get("extra", {}) if isinstance(event.message, dict) else {}
        cost = float(extra.get("cost", 0.0) or 0.0)
        usage = TokenUsage.from_message(event.message)
        step_events.append(
            {
                "cost_usd": cost,
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
            }
        )
        total_cost = sum(float(item["cost_usd"]) for item in step_events)
        if warn_threshold > 0 and total_cost >= warn_threshold:
            logger.warning("cost-telemetry alert: cumulative cost $%.4f >= $%.4f", total_cost, warn_threshold)

    def on_task_end(event: TaskEvent, ctx: HookContext) -> None:
        summary = {
            "steps_observed": len(step_events),
            "total_cost_usd": sum(float(item["cost_usd"]) for item in step_events),
            "total_tokens": sum(int(item["input_tokens"]) + int(item["output_tokens"]) for item in step_events),
        }
        if ctx.session is not None:
            ctx.session.append_custom("cost_telemetry_summary", summary)
        elif ctx.agent is not None:
            ctx.agent.extra_template_vars["cost_telemetry_summary"] = summary

    api.on(HookType.MODEL_RESPONSE, on_model_response, read_only=True)
    api.on(HookType.TASK_END, on_task_end, read_only=True)
