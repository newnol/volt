"""Tests for configurable operating profiles (minimal, developer, research, ci)."""

from __future__ import annotations

import pytest

from minisweagent.harness.profiles import BUILTIN_PROFILES, get_profile


def test_builtin_profiles_cover_required_modes():
    assert set(BUILTIN_PROFILES) == {"minimal", "developer", "research", "ci"}

    minimal = get_profile("minimal")
    assert minimal.bash_only is True
    assert minimal.enable_extensions is False
    assert minimal.enable_skills is False
    assert minimal.enable_sessions is False

    developer = get_profile("developer")
    assert developer.bash_only is False
    assert developer.enable_extensions is True
    assert developer.enable_skills is True
    assert developer.enable_context_pipeline is True
    assert developer.enable_sessions is True

    research = get_profile("research")
    assert research.record_atif_trajectory is True
    assert research.freeze_config_snapshot is True
    assert research.collect_step_telemetry is True

    ci = get_profile("ci")
    assert ci.headless is True
    assert ci.structured_json_output is True
    assert ci.confirmation_mode == "strict_allowlist"
    assert ci.backend == "ci_runner"
    assert ci.project_trust_default == "never"


def test_profile_overrides_and_unknown_rejection():
    custom = get_profile("research", bash_only=True, backend="docker_hardened")
    assert custom.bash_only is True
    assert custom.backend == "docker_hardened"
    assert custom.record_atif_trajectory is True

    with pytest.raises(ValueError, match="Unknown profile"):
        get_profile("nonexistent")
