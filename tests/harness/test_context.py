"""Tests for observable ContextPipeline, providers, filters, compression, and budgeting."""

from __future__ import annotations

from pathlib import Path

from minisweagent.harness.context import (
    ContextBudgeter,
    ContextCompressor,
    ContextPipeline,
    DropEmptyMessagesFilter,
    ElideStaleToolOutputsFilter,
    ExternalKnowledgeProvider,
    PromptTemplateRegistry,
    RepoContextProvider,
    SkillCatalogProvider,
)
from minisweagent.harness.hooks import HookBus, HookType
from minisweagent.harness.skills import SkillManager


def test_context_pipeline_providers_filters_and_metrics(tmp_path: Path):
    (tmp_path / "AGENTS.md").write_text("# Repo Guidelines\nUse pytest.\n", encoding="utf-8")
    skills_dir = tmp_path / "skills" / "fast-search"
    skills_dir.mkdir(parents=True)
    (skills_dir / "SKILL.md").write_text(
        "---\nname: fast-search\ndescription: Search code quickly.\n---\n\nFull body never eagerly injected.\n",
        encoding="utf-8",
    )
    skill_mgr = SkillManager()
    skill_mgr.discover_directory(tmp_path / "skills", scope="user")

    pipeline = ContextPipeline(
        providers=[
            RepoContextProvider(tmp_path, include_git_status=False),
            SkillCatalogProvider(skill_mgr),
            ExternalKnowledgeProvider(lambda msgs, ag: "Relevant API note: v2"),
        ],
        filters=[
            DropEmptyMessagesFilter(),
            ElideStaleToolOutputsFilter(keep_recent=1, max_stale_chars=120),
        ],
        injection_mode="append_system",
    )

    raw_messages = [
        {"role": "system", "content": "Base system prompt."},
        {"role": "user", "content": "Fix bug"},
        {"role": "assistant", "content": ""},  # should be dropped
        {"role": "tool", "tool_call_id": "c1", "content": "A" * 500},
        {"role": "tool", "tool_call_id": "c2", "content": "recent tool output"},
    ]

    res = pipeline.build(raw_messages)
    # Raw messages must remain untouched
    assert len(raw_messages) == 5
    assert raw_messages[0]["content"] == "Base system prompt."

    sys_content = res.messages[0]["content"]
    assert "Use pytest." in sys_content
    assert "fast-search" in sys_content
    assert "Full body never eagerly injected." not in sys_content
    assert any("Relevant API note: v2" in m.get("content", "") for m in res.messages)
    # Empty assistant message dropped and stale tool output elided
    assert len(res.messages) == 5  # system + user + external_knowledge + 2 tool msgs
    stale_tool = [m for m in res.messages if m.get("tool_call_id") == "c1"][0]
    assert "elided" in stale_tool["content"]
    assert res.metrics.providers_tokens_added > 0
    assert res.metrics.filtered_tokens_delta < 0
    assert "providers_ms" in res.metrics.stage_timings_ms


def test_context_budgeter_triggers_compaction_and_hooks():
    bus = HookBus()
    hook_events: list[str] = []
    bus.register(HookType.BEFORE_COMPACT, lambda ev: hook_events.append("before"))
    bus.register(HookType.AFTER_COMPACT, lambda ev: hook_events.append("after"))

    pipeline = ContextPipeline(
        compressor=ContextCompressor(),
        budgeter=ContextBudgeter(max_context_tokens=400, reserve_tokens=50, keep_recent_tokens=80),
        hook_bus=bus,
    )
    messages = [{"role": "system", "content": "System"}]
    for i in range(10):
        messages.append({"role": "user", "content": f"Step {i} " + ("detail " * 40)})
        messages.append({"role": "assistant", "content": f"Reply {i} " + ("work " * 40)})

    res = pipeline.build(messages)
    assert res.metrics.compacted is True
    assert res.compaction is not None
    assert res.metrics.estimated_tokens_after < res.metrics.estimated_tokens_before
    assert hook_events == ["before", "after"]
    assert any("Summary of earlier conversation turns" in str(m.get("content", "")) for m in res.messages)


def test_prompt_template_registry():
    reg = PromptTemplateRegistry({"greet": "Hello {{ name }}!"})
    reg.register("task", "Solve: {{ issue }}")
    assert reg.render("greet", name="world") == "Hello world!"
    assert reg.render("task", issue="42") == "Solve: 42"
