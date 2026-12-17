"""Security primitives: secret redaction for logs/trajectories and canonical project trust."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from minisweagent import global_config_dir

REDACTED_MARKER = "[REDACTED]"

_SENSITIVE_KEY_RE = re.compile(
    r"^(api[_-]?key|secret|secret[_-]?key|password|passwd|token|access[_-]?token|"
    r"refresh[_-]?token|client[_-]?secret|bearer[_-]?token|authorization|private[_-]?key)$",
    re.IGNORECASE,
)

_SENSITIVE_ENV_NAME_RE = re.compile(
    r"(API_KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|PRIVATE_KEY|AUTH_HEADER)",
    re.IGNORECASE,
)

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pem_private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{12,}\b")),
    ("openai_key", re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{16,}\b")),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("huggingface_token", re.compile(r"\bhf_[A-Za-z0-9]{16,}\b")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("bearer_token", re.compile(r"(?i)(Bearer\s+)(?!\[REDACTED\])[A-Za-z0-9._\-+/=]{12,}")),
    ("url_credentials", re.compile(r"(https?://[^:\s/@]+:)(?!\[REDACTED\]@)([^@\s/]+)(@)")),
)

_PROTECTED_PROJECT_RELPATHS = (
    ".mini-agent/extensions",
    ".mini-agent/skills",
    ".mini-agent/mcp.json",
    ".mini-agent/settings.json",
    ".agents/skills",
)


class SecretRedactor:
    """Recursively scrubs API keys, tokens, private keys, and sensitive env values."""

    def __init__(
        self,
        *,
        extra_secrets: list[str] | None = None,
        redact_env_values: bool = True,
        min_env_secret_length: int = 8,
    ) -> None:
        self.extra_secrets = [s for s in (extra_secrets or []) if len(s) >= 4]
        self.redact_env_values = redact_env_values
        self.min_env_secret_length = min_env_secret_length

    def _dynamic_secret_values(self) -> list[str]:
        values: list[str] = list(self.extra_secrets)
        if self.redact_env_values:
            for key, val in os.environ.items():
                if _SENSITIVE_ENV_NAME_RE.search(key) and len(val) >= self.min_env_secret_length:
                    values.append(val)
        # Longest first so prefix substrings don't leave tails behind.
        return sorted(set(values), key=len, reverse=True)

    def redact_text(self, text: str) -> str:
        result = text
        for name, pattern in _SECRET_PATTERNS:
            if name == "bearer_token":
                result = pattern.sub(rf"\1{REDACTED_MARKER}", result)
            elif name == "url_credentials":
                result = pattern.sub(rf"\1{REDACTED_MARKER}\3", result)
            else:
                result = pattern.sub(REDACTED_MARKER, result)
        for literal in self._dynamic_secret_values():
            if literal in result:
                result = result.replace(literal, REDACTED_MARKER)
        return result

    def redact(self, obj: Any) -> Any:
        if isinstance(obj, str):
            return self.redact_text(obj)
        if isinstance(obj, dict):
            redacted: dict[Any, Any] = {}
            for k, v in obj.items():
                key_str = str(k)
                if (
                    _SENSITIVE_KEY_RE.match(key_str)
                    and isinstance(v, str)
                    and v
                    and v != REDACTED_MARKER
                    and not v.startswith("${")
                ):
                    redacted[k] = REDACTED_MARKER
                else:
                    redacted[k] = self.redact(v)
            return redacted
        if isinstance(obj, list):
            return [self.redact(item) for item in obj]
        if isinstance(obj, tuple):
            return tuple(self.redact(item) for item in obj)
        return obj

    def contains_secret(self, obj: Any) -> bool:
        """Return True if any known secret pattern or configured literal secret remains unredacted."""
        serialized = obj if isinstance(obj, str) else json.dumps(obj, default=str)
        for _, pattern in _SECRET_PATTERNS:
            if pattern.search(serialized):
                return True
        for literal in self._dynamic_secret_values():
            if literal in serialized:
                return True
        return False


@dataclass
class TrustDecision:
    """Result of resolving whether project-local executable resources are trusted."""

    cwd: Path
    trusted: bool
    source: str
    has_protected_resources: bool
    protected_resources: list[Path] = field(default_factory=list)


class ProjectTrustManager:
    """Manages canonical-path project trust decisions (fail-closed in non-interactive modes)."""

    def __init__(self, trust_file: Path | None = None) -> None:
        self.trust_file = (trust_file or (global_config_dir / "trust.json")).resolve()

    def _read_store(self) -> dict[str, dict[str, Any]]:
        if not self.trust_file.is_file():
            return {}
        try:
            data = json.loads(self.trust_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _write_store(self, data: dict[str, dict[str, Any]]) -> None:
        self.trust_file.parent.mkdir(parents=True, exist_ok=True)
        self.trust_file.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")

    def save_decision(self, directory: Path, *, trusted: bool, note: str = "") -> None:
        canonical = str(directory.resolve())
        store = self._read_store()
        store[canonical] = {
            "trusted": trusted,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "note": note,
        }
        self._write_store(store)

    def get_saved_decision(self, directory: Path) -> bool | None:
        store = self._read_store()
        canonical = directory.resolve()
        for candidate in (canonical, *canonical.parents):
            key = str(candidate)
            if key in store and "trusted" in store[key]:
                return bool(store[key]["trusted"])
        return None

    def detect_protected_resources(self, cwd: Path) -> list[Path]:
        resolved = cwd.resolve()
        found: list[Path] = []
        for rel in _PROTECTED_PROJECT_RELPATHS:
            target = resolved / rel
            if target.exists():
                if target.is_file() or (target.is_dir() and any(target.iterdir())):
                    found.append(target)
        return found

    def resolve_trust(
        self,
        cwd: Path,
        *,
        explicit_approve: bool | None = None,
        default_policy: Literal["ask", "never", "always"] = "ask",
        interactive: bool = False,
        prompt_fn: Callable[[Path, list[Path]], bool] | None = None,
        remember: bool = False,
    ) -> TrustDecision:
        resolved = cwd.resolve()
        resources = self.detect_protected_resources(resolved)
        has_protected = bool(resources)

        if explicit_approve is not None:
            if remember:
                self.save_decision(resolved, trusted=explicit_approve, note="explicit_cli")
            return TrustDecision(
                cwd=resolved,
                trusted=explicit_approve,
                source="explicit",
                has_protected_resources=has_protected,
                protected_resources=resources,
            )

        if (saved := self.get_saved_decision(resolved)) is not None:
            return TrustDecision(
                cwd=resolved,
                trusted=saved,
                source="saved",
                has_protected_resources=has_protected,
                protected_resources=resources,
            )

        if default_policy == "always":
            return TrustDecision(
                cwd=resolved,
                trusted=True,
                source="default_policy",
                has_protected_resources=has_protected,
                protected_resources=resources,
            )

        if not has_protected:
            return TrustDecision(
                cwd=resolved,
                trusted=False,
                source="no_protected_resources",
                has_protected_resources=False,
                protected_resources=[],
            )

        if default_policy == "never" or not interactive or prompt_fn is None:
            return TrustDecision(
                cwd=resolved,
                trusted=False,
                source="non_interactive_fail_closed",
                has_protected_resources=True,
                protected_resources=resources,
            )

        approved = bool(prompt_fn(resolved, resources))
        if remember:
            self.save_decision(resolved, trusted=approved, note="interactive_prompt")
        return TrustDecision(
            cwd=resolved,
            trusted=approved,
            source="interactive_prompt",
            has_protected_resources=True,
            protected_resources=resources,
        )
