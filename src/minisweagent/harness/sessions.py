"""Append-only JSONL tree sessions with checkpoints, forks, replay, compaction, and redacted exports."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from minisweagent import __version__
from minisweagent.harness.security import SecretRedactor

SESSION_FORMAT_VERSION = 1


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_entry_id() -> str:
    return uuid.uuid4().hex[:8]


class SessionHeader(BaseModel):
    """Line 0 metadata header for a JSONL session file."""

    type: Literal["session"] = "session"
    version: int = SESSION_FORMAT_VERSION
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: str = Field(default_factory=_utc_now)
    cwd: str = ""
    profile: str = "developer"
    parent_session: str | None = None
    config_snapshot: dict[str, Any] = Field(default_factory=dict)


class SessionEntry(BaseModel):
    """Tree-linked append-only session entry."""

    model_config = ConfigDict(extra="allow")

    type: str
    id: str = Field(default_factory=_new_entry_id)
    parent_id: str | None = None
    timestamp: str = Field(default_factory=_utc_now)


class SessionSummary(BaseModel):
    """Lightweight summary returned when listing persisted sessions."""

    session_id: str
    path: Path
    timestamp: str
    cwd: str
    profile: str
    entry_count: int


class SessionManager:
    """Manages tree-structured persistent sessions, branching, replay, and trajectory exports."""

    def __init__(
        self,
        header: SessionHeader,
        *,
        path: Path | None = None,
        entries: list[SessionEntry] | None = None,
        redactor: SecretRedactor | None = None,
        persist: bool = True,
    ) -> None:
        self.header = header
        self.path = path
        self.redactor = redactor or SecretRedactor()
        self.persist = persist
        self.entries: list[SessionEntry] = list(entries or [])
        self._by_id: dict[str, SessionEntry] = {entry.id: entry for entry in self.entries}
        self.leaf_id: str | None = self.entries[-1].id if self.entries else None
        if self.persist and self.path is not None and not self.path.exists():
            self._write_all()

    @classmethod
    def create(
        cls,
        sessions_dir: Path | None = None,
        *,
        session_id: str | None = None,
        cwd: Path | str | None = None,
        profile: str = "developer",
        config_snapshot: dict[str, Any] | None = None,
        parent_session: str | None = None,
        redactor: SecretRedactor | None = None,
        persist: bool = True,
    ) -> SessionManager:
        active_redactor = redactor or SecretRedactor()
        sid = session_id or str(uuid.uuid4())
        resolved_cwd = str(Path(cwd or Path.cwd()).resolve())
        clean_snapshot = active_redactor.redact(config_snapshot or {})
        header = SessionHeader(
            id=sid,
            cwd=resolved_cwd,
            profile=profile,
            parent_session=parent_session,
            config_snapshot=clean_snapshot,
        )
        session_path: Path | None = None
        if persist and sessions_dir is not None:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            session_path = sessions_dir.resolve() / f"{stamp}_{sid}.jsonl"
        return cls(
            header,
            path=session_path,
            redactor=active_redactor,
            persist=persist and session_path is not None,
        )

    @classmethod
    def load(cls, path: Path, *, redactor: SecretRedactor | None = None, persist: bool = True) -> SessionManager:
        resolved = path.resolve()
        lines = [line for line in resolved.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not lines:
            raise ValueError(f"Empty session file: '{resolved}'")
        header = SessionHeader(**json.loads(lines[0]))
        entries = [SessionEntry(**json.loads(line)) for line in lines[1:]]
        return cls(header, path=resolved, entries=entries, redactor=redactor, persist=persist)

    @classmethod
    def resume(
        cls,
        session_id_or_path: str | Path,
        *,
        sessions_dir: Path | None = None,
        redactor: SecretRedactor | None = None,
    ) -> SessionManager:
        candidate = Path(session_id_or_path)
        if candidate.is_file():
            return cls.load(candidate, redactor=redactor)
        if sessions_dir is not None and sessions_dir.is_dir():
            matches = sorted(sessions_dir.glob(f"*{session_id_or_path}*.jsonl"))
            if matches:
                return cls.load(matches[-1], redactor=redactor)
        raise FileNotFoundError(f"Session '{session_id_or_path}' not found")

    @staticmethod
    def list_sessions(sessions_dir: Path) -> list[SessionSummary]:
        if not sessions_dir.is_dir():
            return []
        summaries: list[SessionSummary] = []
        for path in sorted(sessions_dir.glob("*.jsonl")):
            lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
            if not lines:
                continue
            try:
                hdr = SessionHeader(**json.loads(lines[0]))
                summaries.append(
                    SessionSummary(
                        session_id=hdr.id,
                        path=path,
                        timestamp=hdr.timestamp,
                        cwd=hdr.cwd,
                        profile=hdr.profile,
                        entry_count=len(lines) - 1,
                    )
                )
            except Exception:
                continue
        return summaries

    def _serialize_line(self, model: BaseModel, *, redact: bool = False) -> str:
        payload = model.model_dump(mode="json")
        if redact:
            payload = self.redactor.redact(payload)
        return json.dumps(payload, ensure_ascii=False)

    def _write_all(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lines = [self._serialize_line(self.header)]
        lines.extend(self._serialize_line(entry) for entry in self.entries)
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _append_entry(self, entry_type: str, **fields: Any) -> SessionEntry:
        entry = SessionEntry(type=entry_type, parent_id=self.leaf_id, **fields)
        self.entries.append(entry)
        self._by_id[entry.id] = entry
        self.leaf_id = entry.id
        if self.persist and self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(self._serialize_line(entry) + "\n")
        return entry

    def append_message(self, message: dict[str, Any]) -> SessionEntry:
        return self._append_entry("message", message=message)

    def append_model_change(self, model_name: str, provider: str = "") -> SessionEntry:
        return self._append_entry("model_change", model_name=model_name, provider=provider)

    def append_thinking_level_change(self, reasoning_effort: str) -> SessionEntry:
        return self._append_entry("thinking_level_change", reasoning_effort=reasoning_effort)

    def append_usage(self, kind: str, model: str, usage: dict[str, Any]) -> SessionEntry:
        return self._append_entry("usage", kind=kind, model=model, usage=usage)

    def append_compaction(
        self,
        summary: str,
        first_kept_entry_id: str,
        tokens_before: int,
        tokens_after: int,
    ) -> SessionEntry:
        return self._append_entry(
            "compaction",
            summary=summary,
            first_kept_entry_id=first_kept_entry_id,
            tokens_before=tokens_before,
            tokens_after=tokens_after,
        )

    def append_context_edit(self, target_id: str, replacement: str | None) -> SessionEntry:
        if target_id not in self._by_id:
            raise KeyError(f"Unknown target entry ID '{target_id}'")
        return self._append_entry("context_edit", target_id=target_id, replacement=replacement)

    def checkpoint(self, label: str, metadata: dict[str, Any] | None = None) -> SessionEntry:
        return self._append_entry("checkpoint", label=label, metadata=metadata or {})

    def append_custom(self, custom_type: str, data: dict[str, Any]) -> SessionEntry:
        return self._append_entry("custom", custom_type=custom_type, data=data)

    def append_custom_message(self, custom_type: str, message: dict[str, Any]) -> SessionEntry:
        return self._append_entry("custom_message", custom_type=custom_type, message=message)

    def get_active_branch(self, leaf_id: str | None = None) -> list[SessionEntry]:
        cursor = leaf_id or self.leaf_id
        if cursor is None:
            return []
        branch: list[SessionEntry] = []
        visited: set[str] = set()
        while cursor is not None:
            if cursor in visited or cursor not in self._by_id:
                break
            visited.add(cursor)
            entry = self._by_id[cursor]
            branch.append(entry)
            cursor = entry.parent_id
        branch.reverse()
        return branch

    def rewind_to_checkpoint(self, label_or_id: str) -> SessionEntry:
        if label_or_id in self._by_id:
            self.leaf_id = label_or_id
            return self._by_id[label_or_id]
        for entry in reversed(self.entries):
            if entry.type == "checkpoint" and getattr(entry, "label", None) == label_or_id:
                self.leaf_id = entry.id
                return entry
        raise KeyError(f"Checkpoint '{label_or_id}' not found")

    def fork(
        self,
        from_entry_id: str | None = None,
        *,
        sessions_dir: Path | None = None,
        persist: bool = True,
    ) -> SessionManager:
        branch = self.get_active_branch(from_entry_id or self.leaf_id)
        new_id = str(uuid.uuid4())
        new_header = SessionHeader(
            id=new_id,
            cwd=self.header.cwd,
            profile=self.header.profile,
            parent_session=str(self.path) if self.path else self.header.id,
            config_snapshot=self.redactor.redact(self.header.config_snapshot),
        )
        new_path = None
        if persist and sessions_dir is not None:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            new_path = sessions_dir.resolve() / f"{stamp}_{new_id}.jsonl"
        cloned_entries = [SessionEntry(**entry.model_dump()) for entry in branch]
        return SessionManager(
            new_header,
            path=new_path,
            entries=cloned_entries,
            redactor=self.redactor,
            persist=persist and new_path is not None,
        )

    def replay(self, leaf_id: str | None = None) -> Iterator[SessionEntry]:
        """Yield entries along the active branch in chronological order."""
        return iter(self.get_active_branch(leaf_id))

    def reconstruct_messages(self, leaf_id: str | None = None) -> list[dict[str, Any]]:
        """Rebuild LLM context messages along active branch applying compaction and context_edit overlays."""
        branch = self.get_active_branch(leaf_id)
        edits: dict[str, str | None] = {}
        latest_compaction_idx = -1
        for idx, entry in enumerate(branch):
            if entry.type == "context_edit":
                edits[entry.target_id] = entry.replacement  # type: ignore[attr-defined]
            elif entry.type == "compaction":
                latest_compaction_idx = idx

        messages: list[dict[str, Any]] = []
        leading_system_id: str | None = None
        if latest_compaction_idx >= 0:
            comp = branch[latest_compaction_idx]
            # Preserve initial system prompt if present on branch.
            for entry in branch[:latest_compaction_idx]:
                if entry.type == "message" and getattr(entry, "message", {}).get("role") == "system":
                    messages.append(dict(entry.message))  # type: ignore[attr-defined]
                    leading_system_id = entry.id
                    break
            messages.append(
                {
                    "role": "user",
                    "content": f"Summary of earlier conversation:\n{getattr(comp, 'summary', '')}",
                }
            )
            first_kept_id = getattr(comp, "first_kept_entry_id", "")
            start_idx = next(
                (i for i, e in enumerate(branch) if e.id == first_kept_id),
                latest_compaction_idx + 1,
            )
            scan_entries = branch[start_idx:]
        else:
            scan_entries = branch

        for entry in scan_entries:
            if entry.id == leading_system_id or entry.type not in ("message", "custom_message"):
                continue
            if entry.id in edits:
                replacement = edits[entry.id]
                if replacement is None:
                    continue
                msg = dict(entry.message)  # type: ignore[attr-defined]
                msg["content"] = replacement
                messages.append(msg)
            else:
                messages.append(dict(entry.message))  # type: ignore[attr-defined]
        return messages

    def restore_context(self) -> list[dict[str, Any]]:
        """Restore the active branch as a conversation the model can continue."""
        messages: list[dict[str, Any]] = []
        pending: dict[str, dict[str, Any]] = {}
        missing = "No result was recorded for this historical tool call."
        for message in self.reconstruct_messages():
            role = message.get("role")
            if role == "tool" or message.get("type") == "function_call_output":
                call_id = message.get("tool_call_id") or message.get("call_id")
                if pending.pop(call_id, None) is not None:
                    messages.append(message)
                continue

            messages.extend(pending.values())
            pending.clear()
            if role == "exit" or (role == "system" and messages):
                continue
            messages.append(message)

            # Earlier versions did not record a tool result when Bash submitted the task.
            for call in message.get("tool_calls") or []:
                call_id = call["id"]
                pending[call_id] = {"role": "tool", "tool_call_id": call_id, "content": missing}
            if message.get("object") == "response":
                for item in message.get("output") or []:
                    if item.get("type") == "function_call":
                        call_id = item.get("call_id") or item["id"]
                        pending[call_id] = {"type": "function_call_output", "call_id": call_id, "output": missing}

        messages.extend(pending.values())
        return messages

    def export_session(self, dest_path: Path, *, redact: bool = True) -> Path:
        resolved = dest_path.resolve()
        resolved.parent.mkdir(parents=True, exist_ok=True)
        lines = [self._serialize_line(self.header, redact=redact)]
        lines.extend(self._serialize_line(entry, redact=redact) for entry in self.entries)
        resolved.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return resolved

    @classmethod
    def import_session(
        cls,
        src_path: Path,
        sessions_dir: Path,
        *,
        redactor: SecretRedactor | None = None,
        redact: bool = True,
    ) -> SessionManager:
        loaded = cls.load(src_path, redactor=redactor, persist=False)
        clean_header = SessionHeader(**(loaded.redactor.redact(loaded.header.model_dump()) if redact else loaded.header.model_dump()))
        clean_entries = [
            SessionEntry(**(loaded.redactor.redact(e.model_dump()) if redact else e.model_dump()))
            for e in loaded.entries
        ]
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        dest_path = sessions_dir.resolve() / f"{stamp}_{clean_header.id}.jsonl"
        return cls(clean_header, path=dest_path, entries=clean_entries, redactor=loaded.redactor, persist=True)

    def export_trajectory(
        self,
        output_format: Literal["mini-swe-agent-1.1", "atif"] = "mini-swe-agent-1.1",
        *,
        redact: bool = True,
        agent_info: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        branch = self.get_active_branch()
        raw_messages = [dict(e.message) for e in branch if e.type in ("message", "custom_message")]  # type: ignore[attr-defined]

        if output_format == "mini-swe-agent-1.1":
            traj: dict[str, Any] = {
                "info": {
                    "session_id": self.header.id,
                    "profile": self.header.profile,
                    "mini_version": __version__,
                    "config": self.header.config_snapshot,
                    **(agent_info or {}),
                },
                "messages": raw_messages,
                "trajectory_format": "mini-swe-agent-1.1",
            }
            return self.redactor.redact(traj) if redact else traj

        # ATIF v1.2 structured agent trajectory export
        steps: list[dict[str, Any]] = []
        total_cost = 0.0
        total_prompt = 0
        total_completion = 0
        for idx, msg in enumerate(raw_messages, start=1):
            extra = msg.get("extra", {}) if isinstance(msg.get("extra"), dict) else {}
            cost = float(extra.get("cost", 0.0) or 0.0)
            total_cost += cost
            usage = extra.get("usage", {}) if isinstance(extra.get("usage"), dict) else {}
            total_prompt += int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
            total_completion += int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
            steps.append(
                {
                    "step_id": idx,
                    "timestamp": extra.get("timestamp") or self.header.timestamp,
                    "source": msg.get("role", "unknown"),
                    "message": msg.get("content", ""),
                    "tool_calls": msg.get("tool_calls") or extra.get("actions") or [],
                    "metrics": {"cost_usd": cost, "usage": usage} if (cost or usage) else {},
                }
            )
        atif = {
            "schema_version": "ATIF-v1.2",
            "session_id": self.header.id,
            "agent": {
                "name": "volt",
                "version": __version__,
                "profile": self.header.profile,
                **(agent_info or {}),
            },
            "steps": steps,
            "final_metrics": {
                "total_steps": len(steps),
                "total_cost_usd": total_cost,
                "total_prompt_tokens": total_prompt,
                "total_completion_tokens": total_completion,
            },
        }
        return self.redactor.redact(atif) if redact else atif
