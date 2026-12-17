"""Observable context engineering: providers, filters, compression, budgeting, and templates."""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from jinja2 import StrictUndefined, Template
from pydantic import BaseModel, Field

from minisweagent.harness.hooks import HookBus, HookType
from minisweagent.harness.skills import SkillManager
from minisweagent.models.utils.content_string import get_content_string


def estimate_message_tokens(messages: list[dict[str, Any]]) -> int:
    """Fast deterministic token estimator (~4 chars per token plus per-message framing)."""
    total_chars = 0
    for msg in messages:
        total_chars += len(json.dumps(msg, default=str))
    return max(0, total_chars // 4 + 8 * len(messages))


class ContextContribution(BaseModel):
    """Structured context fragment returned by a ContextProvider."""

    provider_name: str
    role: Literal["system", "user"] = "system"
    content: str
    priority: int = 100
    cacheable: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)


class ContextProvider(Protocol):
    """Protocol for pluggable context providers."""

    name: str

    def provide(self, messages: list[dict[str, Any]], *, agent: Any = None) -> list[ContextContribution]: ...


class MessageFilter(Protocol):
    """Protocol for non-destructive working-context message filters."""

    name: str

    def filter(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]: ...


class RepoContextProvider:
    """Discovers project instruction files (AGENTS.md, CLAUDE.md) and git repository summary."""

    name = "repo_context"

    def __init__(
        self,
        cwd: Path | None = None,
        *,
        include_git_status: bool = True,
        max_chars: int = 6000,
    ) -> None:
        self.cwd = (cwd or Path.cwd()).resolve()
        self.include_git_status = include_git_status
        self.max_chars = max_chars

    def provide(self, messages: list[dict[str, Any]], *, agent: Any = None) -> list[ContextContribution]:
        parts: list[str] = []
        for filename in ("AGENTS.override.md", "AGENTS.md", "CLAUDE.md"):
            candidate = self.cwd / filename
            if candidate.is_file():
                text = candidate.read_text(encoding="utf-8", errors="replace").strip()
                if text:
                    parts.append(f'<context_file path="{candidate}">\n{text[:2500]}\n</context_file>')
                    break

        if self.include_git_status:
            try:
                branch = subprocess.run(
                    ["git", "-C", str(self.cwd), "rev-parse", "--abbrev-ref", "HEAD"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=True,
                ).stdout.strip()
                status = subprocess.run(
                    ["git", "-C", str(self.cwd), "status", "--short"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=True,
                ).stdout.splitlines()[:25]
                status_text = "\n".join(status) if status else "(clean)"
                parts.append(f"<git_status branch=\"{branch}\">\n{status_text}\n</git_status>")
            except Exception:
                pass

        if not parts:
            return []
        joined = "\n\n".join(parts)[: self.max_chars]
        return [
            ContextContribution(
                provider_name=self.name,
                role="system",
                content=joined,
                priority=50,
                cacheable=True,
                metadata={"cwd": str(self.cwd)},
            )
        ]


class SkillCatalogProvider:
    """Injects compact <available_skills> routing catalog without full SKILL.md bodies."""

    name = "skill_catalog"

    def __init__(self, skill_manager: SkillManager) -> None:
        self.skill_manager = skill_manager

    def provide(self, messages: list[dict[str, Any]], *, agent: Any = None) -> list[ContextContribution]:
        catalog = self.skill_manager.render_catalog()
        if not catalog:
            return []
        return [
            ContextContribution(
                provider_name=self.name,
                role="system",
                content=catalog,
                priority=60,
                cacheable=True,
                metadata={"skill_count": len(self.skill_manager.list_eligible_for_model())},
            )
        ]


class ExternalKnowledgeProvider:
    """Adapter for external documentation, retrieval indices, or custom knowledge snippets."""

    name = "external_knowledge"

    def __init__(
        self,
        loader: Callable[[list[dict[str, Any]], Any], str | list[str]],
        *,
        name: str = "external_knowledge",
        max_chars: int = 4000,
    ) -> None:
        self.name = name
        self.loader = loader
        self.max_chars = max_chars

    def provide(self, messages: list[dict[str, Any]], *, agent: Any = None) -> list[ContextContribution]:
        raw = self.loader(messages, agent)
        snippets = [raw] if isinstance(raw, str) else list(raw)
        text = "\n\n".join(s.strip() for s in snippets if s and s.strip())[: self.max_chars]
        if not text:
            return []
        return [
            ContextContribution(
                provider_name=self.name,
                role="user",
                content=f'<external_knowledge source="{self.name}">\n{text}\n</external_knowledge>',
                priority=120,
                cacheable=False,
            )
        ]


class DropEmptyMessagesFilter:
    """Drops empty conversational messages that have no text and no tool calls."""

    name = "drop_empty_messages"

    def filter(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        kept: list[dict[str, Any]] = []
        for msg in messages:
            if msg.get("role") == "system" or msg.get("tool_calls") or get_content_string(msg).strip():
                kept.append(msg)
        return kept


class ElideStaleToolOutputsFilter:
    """Shortens older verbose tool outputs while leaving recent tool outputs verbatim."""

    name = "elide_stale_tool_outputs"

    def __init__(self, *, keep_recent: int = 4, max_stale_chars: int = 600) -> None:
        self.keep_recent = keep_recent
        self.max_stale_chars = max_stale_chars

    def filter(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        tool_indices = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
        stale_indices = set(tool_indices[: max(0, len(tool_indices) - self.keep_recent)])
        result: list[dict[str, Any]] = []
        for idx, msg in enumerate(messages):
            if idx in stale_indices:
                text = get_content_string(msg)
                if len(text) > self.max_stale_chars:
                    head = text[: self.max_stale_chars // 2]
                    tail = text[-(self.max_stale_chars // 2) :]
                    copied = dict(msg)
                    copied["content"] = (
                        f"{head}\n... [elided {len(text) - self.max_stale_chars} chars from stale tool output] ...\n{tail}"
                    )
                    result.append(copied)
                    continue
            result.append(msg)
        return result


@dataclass
class CompactionOutcome:
    """Result of compacting conversation history."""

    summary: str
    first_kept_index: int
    tokens_before: int
    tokens_after: int
    compacted_messages: list[dict[str, Any]]
    kept_messages: list[dict[str, Any]]


class ContextCompressor:
    """Deterministic observation & history compaction."""

    @staticmethod
    def compress_text(text: str, max_chars: int = 10000) -> str:
        if len(text) <= max_chars:
            return text
        half = max_chars // 2
        elided = len(text) - (half * 2)
        return f"{text[:half]}\n... [{elided} chars elided] ...\n{text[-half:]}"

    @staticmethod
    def extractive_summary(messages: list[dict[str, Any]], max_chars: int = 2400) -> str:
        lines = ["<compacted_history>"]
        for msg in messages:
            role = msg.get("role", "unknown")
            text = get_content_string(msg).strip().replace("\n", " ")
            if text:
                lines.append(f"- [{role}] {text[:220]}")
            elif tool_calls := msg.get("tool_calls"):
                names = [tc.get("function", {}).get("name", "?") for tc in tool_calls if isinstance(tc, dict)]
                lines.append(f"- [{role}] tool_calls={','.join(names)}")
        lines.append("</compacted_history>")
        joined = "\n".join(lines)
        return joined[:max_chars]

    def compact(
        self,
        messages: list[dict[str, Any]],
        *,
        keep_recent_tokens: int = 4000,
        summarizer: Callable[[list[dict[str, Any]]], str] | None = None,
    ) -> CompactionOutcome:
        tokens_before = estimate_message_tokens(messages)
        if len(messages) <= 2:
            return CompactionOutcome(
                summary="",
                first_kept_index=0,
                tokens_before=tokens_before,
                tokens_after=tokens_before,
                compacted_messages=[],
                kept_messages=list(messages),
            )

        lead_system = [messages[0]] if messages and messages[0].get("role") == "system" else []
        start_idx = len(lead_system)
        kept_rev: list[dict[str, Any]] = []
        running_tokens = 0
        split_idx = len(messages)

        # Walk backward so recent turns stay intact up to keep_recent_tokens.
        for idx in range(len(messages) - 1, start_idx - 1, -1):
            msg = messages[idx]
            msg_tokens = estimate_message_tokens([msg])
            if kept_rev and running_tokens + msg_tokens > keep_recent_tokens:
                # Never split an assistant tool_call from its trailing tool result.
                if msg.get("role") != "assistant" or not msg.get("tool_calls"):
                    break
            kept_rev.append(msg)
            running_tokens += msg_tokens
            split_idx = idx

        kept = list(reversed(kept_rev))
        older = messages[start_idx:split_idx]
        if not older:
            return CompactionOutcome(
                summary="",
                first_kept_index=start_idx,
                tokens_before=tokens_before,
                tokens_after=tokens_before,
                compacted_messages=[],
                kept_messages=list(messages),
            )

        summary = summarizer(older) if summarizer is not None else self.extractive_summary(older)
        summary_msg = {"role": "user", "content": f"Summary of earlier conversation turns:\n{summary}"}
        new_messages = [*lead_system, summary_msg, *kept]
        return CompactionOutcome(
            summary=summary,
            first_kept_index=split_idx,
            tokens_before=tokens_before,
            tokens_after=estimate_message_tokens(new_messages),
            compacted_messages=older,
            kept_messages=new_messages,
        )


@dataclass
class ContextBudgeter:
    """Tracks context token budget and decides when compaction triggers."""

    max_context_tokens: int = 0
    reserve_tokens: int = 4096
    keep_recent_tokens: int = 4000

    def needs_compaction(self, messages: list[dict[str, Any]]) -> bool:
        if self.max_context_tokens <= 0:
            return False
        threshold = max(256, self.max_context_tokens - self.reserve_tokens)
        return estimate_message_tokens(messages) > threshold


class PromptTemplateRegistry:
    """Registry of named Jinja2 StrictUndefined prompt templates."""

    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._templates: dict[str, str] = dict(initial or {})

    def register(self, name: str, template: str) -> None:
        self._templates[name] = template

    def get(self, name: str) -> str:
        if name not in self._templates:
            raise KeyError(f"Unknown prompt template '{name}'")
        return self._templates[name]

    def render(self, template_name: str, /, **variables: Any) -> str:
        return Template(self.get(template_name), undefined=StrictUndefined).render(**variables)


@dataclass
class ContextBuildMetrics:
    """Observable telemetry emitted for every context pipeline execution."""

    estimated_tokens_before: int = 0
    estimated_tokens_after: int = 0
    providers_tokens_added: int = 0
    filtered_tokens_delta: int = 0
    compacted: bool = False
    provider_names: list[str] = field(default_factory=list)
    filter_names: list[str] = field(default_factory=list)
    stage_timings_ms: dict[str, float] = field(default_factory=dict)
    duration_ms: float = 0.0


@dataclass
class ContextBuildResult:
    messages: list[dict[str, Any]]
    metrics: ContextBuildMetrics
    compaction: CompactionOutcome | None = None


class ContextPipeline:
    """Observable, non-destructive context assembly pipeline."""

    def __init__(
        self,
        *,
        providers: list[ContextProvider] | None = None,
        filters: list[MessageFilter] | None = None,
        compressor: ContextCompressor | None = None,
        budgeter: ContextBudgeter | None = None,
        hook_bus: HookBus | None = None,
        injection_mode: Literal["append_system", "context_user_message"] = "append_system",
        templates: PromptTemplateRegistry | None = None,
    ) -> None:
        self.providers = list(providers or [])
        self.filters = list(filters or [])
        self.compressor = compressor or ContextCompressor()
        self.budgeter = budgeter or ContextBudgeter()
        self.hook_bus = hook_bus
        self.injection_mode = injection_mode
        self.templates = templates or PromptTemplateRegistry()

    def build(
        self,
        raw_messages: list[dict[str, Any]],
        *,
        agent: Any = None,
        force_compact: bool = False,
    ) -> ContextBuildResult:
        t0 = time.perf_counter()
        stage_timings: dict[str, float] = {}
        working = [dict(m) for m in raw_messages]
        tokens_before = estimate_message_tokens(working)

        # 1. Context providers
        t_prov = time.perf_counter()
        contributions: list[ContextContribution] = []
        provider_names: list[str] = []
        for provider in self.providers:
            items = provider.provide(working, agent=agent)
            if items:
                provider_names.append(provider.name)
                contributions.extend(items)
        contributions.sort(key=lambda c: c.priority)

        system_additions = [c.content for c in contributions if c.role == "system" and c.content.strip()]
        user_additions = [c.content for c in contributions if c.role != "system" and c.content.strip()]

        if system_additions:
            sys_block = "\n\n".join(system_additions)
            if self.injection_mode == "append_system" and working and working[0].get("role") == "system":
                working[0]["content"] = f"{working[0].get('content', '')}\n\n{sys_block}".strip()
            else:
                insert_at = 1 if (working and working[0].get("role") == "system") else 0
                working.insert(insert_at, {"role": "user", "content": sys_block})
        if user_additions:
            insert_at = 2 if len(working) >= 2 else len(working)
            working.insert(insert_at, {"role": "user", "content": "\n\n".join(user_additions)})

        tokens_after_providers = estimate_message_tokens(working)
        stage_timings["providers_ms"] = (time.perf_counter() - t_prov) * 1000.0

        # 2. Message filters
        t_filt = time.perf_counter()
        filter_names: list[str] = []
        for msg_filter in self.filters:
            working = msg_filter.filter(working)
            filter_names.append(msg_filter.name)
        tokens_after_filters = estimate_message_tokens(working)
        stage_timings["filters_ms"] = (time.perf_counter() - t_filt) * 1000.0

        # 3. Budgeting & Compaction
        t_comp = time.perf_counter()
        compaction_outcome: CompactionOutcome | None = None
        compacted = False
        if force_compact or self.budgeter.needs_compaction(working):
            proceed = True
            if self.hook_bus is not None:
                ev = self.hook_bus.dispatch(
                    HookType.BEFORE_COMPACT,
                    {"messages": working, "cancel": False},
                    agent=agent,
                )
                if ev.get("cancel"):
                    proceed = False
                elif ev.get("custom_summary"):
                    custom_text = str(ev["custom_summary"])
                    compaction_outcome = self.compressor.compact(
                        working,
                        keep_recent_tokens=self.budgeter.keep_recent_tokens,
                        summarizer=lambda _older: custom_text,
                    )
                    working = compaction_outcome.kept_messages
                    compacted = True
                    proceed = False
            if proceed:
                compaction_outcome = self.compressor.compact(
                    working,
                    keep_recent_tokens=self.budgeter.keep_recent_tokens,
                )
                if compaction_outcome.compacted_messages:
                    working = compaction_outcome.kept_messages
                    compacted = True
            if compacted and self.hook_bus is not None and compaction_outcome is not None:
                self.hook_bus.dispatch(
                    HookType.AFTER_COMPACT,
                    {
                        "messages": working,
                        "tokens_before": compaction_outcome.tokens_before,
                        "tokens_after": compaction_outcome.tokens_after,
                    },
                    agent=agent,
                )
        stage_timings["compaction_ms"] = (time.perf_counter() - t_comp) * 1000.0

        tokens_after = estimate_message_tokens(working)
        metrics = ContextBuildMetrics(
            estimated_tokens_before=tokens_before,
            estimated_tokens_after=tokens_after,
            providers_tokens_added=max(0, tokens_after_providers - tokens_before),
            filtered_tokens_delta=tokens_after_filters - tokens_after_providers,
            compacted=compacted,
            provider_names=provider_names,
            filter_names=filter_names,
            stage_timings_ms=stage_timings,
            duration_ms=(time.perf_counter() - t0) * 1000.0,
        )
        return ContextBuildResult(messages=working, metrics=metrics, compaction=compaction_outcome)
