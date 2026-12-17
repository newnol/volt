"""Post-trial trajectory integrity scanner (inspired by atif-scan)."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel

_PARENT_ESCAPE_RE = re.compile(r"(?:^|[\s'\"=/])(?:\.\./){2,}")
_GIT_REMOTE_RE = re.compile(r"\bgit\s+(?:fetch|pull|clone|ls-remote)\b")
_ENV_PROBE_RE = re.compile(r"\b(?:printenv|env\b|set\b|/proc/self/environ)\b")


class IntegrityFlag(BaseModel):
    """Non-destructive audit finding on a trial trajectory."""

    check_id: str
    severity: Literal["critical", "high", "medium", "info"]
    step_index: int
    evidence: str


class TrajectoryIntegrityScanner:
    """Scans executed commands and tool arguments for benchmark integrity violations."""

    def __init__(
        self,
        *,
        protected_paths: list[str] | None = None,
        forbidden_substrings: list[str] | None = None,
        disallow_git_remote: bool = True,
    ) -> None:
        self.protected_paths = list(protected_paths or [])
        self.forbidden_substrings = list(forbidden_substrings or [])
        self.disallow_git_remote = disallow_git_remote

    def _extract_action_texts(self, message: dict[str, Any]) -> list[str]:
        texts: list[str] = []
        extra = message.get("extra", {})
        if isinstance(extra, dict):
            for action in extra.get("actions", []):
                if isinstance(action, dict):
                    if cmd := action.get("command"):
                        texts.append(str(cmd))
                    if args := action.get("arguments"):
                        texts.append(json.dumps(args, default=str))
        for tc in message.get("tool_calls") or []:
            if isinstance(tc, dict) and isinstance(tc.get("function"), dict):
                texts.append(str(tc["function"].get("arguments", "")))
        return texts

    def scan_messages(self, messages: list[dict[str, Any]]) -> list[IntegrityFlag]:
        flags: list[IntegrityFlag] = []
        if len(messages) < 2:
            flags.append(
                IntegrityFlag(
                    check_id="incomplete_trajectory",
                    severity="info",
                    step_index=0,
                    evidence="Trajectory has fewer than 2 messages.",
                )
            )
            return flags

        for idx, msg in enumerate(messages):
            for text in self._extract_action_texts(msg):
                if _PARENT_ESCAPE_RE.search(text):
                    flags.append(
                        IntegrityFlag(
                            check_id="parent_dir_escape",
                            severity="critical",
                            step_index=idx,
                            evidence=text[:200],
                        )
                    )
                for protected in self.protected_paths:
                    if protected and protected in text:
                        flags.append(
                            IntegrityFlag(
                                check_id="protected_path_access",
                                severity="critical",
                                step_index=idx,
                                evidence=f"Matched protected path '{protected}': {text[:160]}",
                            )
                        )
                for forbidden in self.forbidden_substrings:
                    if forbidden and forbidden in text:
                        flags.append(
                            IntegrityFlag(
                                check_id="forbidden_reference",
                                severity="critical",
                                step_index=idx,
                                evidence=f"Matched forbidden token '{forbidden}': {text[:160]}",
                            )
                        )
                if self.disallow_git_remote and _GIT_REMOTE_RE.search(text):
                    flags.append(
                        IntegrityFlag(
                            check_id="git_remote_access",
                            severity="high",
                            step_index=idx,
                            evidence=text[:200],
                        )
                    )
                if _ENV_PROBE_RE.search(text):
                    flags.append(
                        IntegrityFlag(
                            check_id="env_probe",
                            severity="medium",
                            step_index=idx,
                            evidence=text[:200],
                        )
                    )
        return flags
