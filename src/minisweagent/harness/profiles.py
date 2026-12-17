"""Configurable operating profiles sharing the same HarnessAgent core."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel

ProfileName = Literal["minimal", "developer", "research", "ci"]


class ProfileConfig(BaseModel):
    """Declarative feature composition profile for HarnessSession and HarnessAgent."""

    name: ProfileName
    description: str
    bash_only: bool = False
    enable_extensions: bool = False
    enable_skills: bool = False
    enable_context_pipeline: bool = False
    enable_sessions: bool = False
    enable_mcp: bool = False
    headless: bool = False
    structured_json_output: bool = False
    confirmation_mode: Literal["yolo", "confirm", "strict_allowlist"] = "confirm"
    backend: str = "sandboxed_local"
    project_trust_default: Literal["ask", "never", "always"] = "ask"
    record_atif_trajectory: bool = False
    freeze_config_snapshot: bool = False
    collect_step_telemetry: bool = True
    redact_trajectories: bool = True


BUILTIN_PROFILES: dict[ProfileName, ProfileConfig] = {
    "minimal": ProfileConfig(
        name="minimal",
        description="Upstream mini-swe-agent parity mode: Bash-only, extensions/skills/sessions disabled.",
        bash_only=True,
        enable_extensions=False,
        enable_skills=False,
        enable_context_pipeline=False,
        enable_sessions=False,
        enable_mcp=False,
        confirmation_mode="yolo",
        backend="local",
        project_trust_default="never",
        redact_trajectories=False,
    ),
    "developer": ProfileConfig(
        name="developer",
        description="Interactive developer mode with lazy skills, custom tools, context pipeline, and persistent sessions.",
        bash_only=False,
        enable_extensions=True,
        enable_skills=True,
        enable_context_pipeline=True,
        enable_sessions=True,
        enable_mcp=True,
        confirmation_mode="confirm",
        backend="sandboxed_local",
        project_trust_default="ask",
    ),
    "research": ProfileConfig(
        name="research",
        description="Empirical experimentation mode with frozen config snapshots, ATIF trajectories, and ablation telemetry.",
        bash_only=False,
        enable_extensions=True,
        enable_skills=True,
        enable_context_pipeline=True,
        enable_sessions=True,
        enable_mcp=False,
        headless=True,
        confirmation_mode="yolo",
        backend="sandboxed_local",
        project_trust_default="never",
        record_atif_trajectory=True,
        freeze_config_snapshot=True,
        collect_step_telemetry=True,
    ),
    "ci": ProfileConfig(
        name="ci",
        description="Headless CI validation mode with strict allowlist permissions, JSON output, and scrubbed CI backend.",
        bash_only=False,
        enable_extensions=True,
        enable_skills=True,
        enable_context_pipeline=True,
        enable_sessions=True,
        enable_mcp=False,
        headless=True,
        structured_json_output=True,
        confirmation_mode="strict_allowlist",
        backend="ci_runner",
        project_trust_default="never",
    ),
}


def get_profile(name: str = "developer", **overrides: Any) -> ProfileConfig:
    """Return a validated ProfileConfig with optional per-field overrides."""
    if name not in BUILTIN_PROFILES:
        raise ValueError(f"Unknown profile {name!r}; expected one of {sorted(BUILTIN_PROFILES)}")
    base = BUILTIN_PROFILES[name]  # type: ignore[index]
    clean = {k: v for k, v in overrides.items() if v is not None}
    return base.model_copy(update=clean)
