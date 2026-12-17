"""Tests for SKILL.md discovery, validation, compatibility, packages, and lazy activation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from minisweagent.harness.skills import SkillManager, validate_skill_name


def _write_skill(root: Path, rel_dir: str, frontmatter: str, body: str) -> Path:
    skill_dir = root / rel_dir
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text(f"---\n{frontmatter.strip()}\n---\n\n{body.strip()}\n", encoding="utf-8")
    return skill_dir


def test_skill_name_validation_rules():
    assert validate_skill_name("valid-skill-1") == []
    assert validate_skill_name("Bad_Name")
    assert validate_skill_name("-leading")
    assert validate_skill_name("trailing-")
    assert validate_skill_name("double--hyphen")
    assert validate_skill_name("a" * 65)


def test_lazy_loading_and_on_demand_activation(tmp_path: Path):
    user_dir = tmp_path / "user" / "skills"
    secret_body = "FULL SECRET INSTRUCTIONS: step 1 run scripts/analyze.py\n" + ("detailed line\n" * 40)
    sdir = _write_skill(
        user_dir,
        "code-audit",
        "name: code-audit\ndescription: Audit Python modules for bugs.\nallowed-tools: read_file search_code",
        secret_body,
    )
    (sdir / "scripts").mkdir()
    (sdir / "scripts" / "analyze.py").write_text("print('ok')\n", encoding="utf-8")
    _write_skill(
        user_dir,
        "manual-only",
        "name: manual-only\ndescription: Explicit command skill.\ndisable-model-invocation: true",
        "Manual body",
    )

    mgr = SkillManager()
    mgr.discover_directory(user_dir, scope="user")

    catalog = mgr.render_catalog()
    assert "code-audit" in catalog
    assert "Audit Python modules for bugs." in catalog
    # Full body and disable-model-invocation skills must NOT appear in catalog.
    assert "FULL SECRET INSTRUCTIONS" not in catalog
    assert "manual-only" not in catalog

    activated = mgr.activate("code-audit", args="check src/")
    assert "FULL SECRET INSTRUCTIONS" in activated.instructions
    assert "check src/" in activated.instructions
    assert activated.supporting_files == ["scripts/analyze.py"]
    assert activated.allowed_tools == ["read_file", "search_code"]
    assert mgr.activated_history == ["code-audit"]


def test_project_skill_trust_gate_and_packages(tmp_path: Path):
    user_base = tmp_path / "user_cfg"
    cwd = tmp_path / "repo"
    (user_base / "skills").mkdir(parents=True)
    proj_skills = cwd / ".mini-agent" / "skills"
    _write_skill(
        proj_skills,
        "repo-helper",
        "name: repo-helper\ndescription: Project workflow helper.",
        "Project instructions",
    )

    untrusted_mgr = SkillManager()
    untrusted_mgr.discover_standard_locations(cwd=cwd, user_config_dir=user_base, project_trusted=False)
    assert "repo-helper" not in untrusted_mgr.skills
    assert any(d.code == "untrusted_project" for d in untrusted_mgr.diagnostics)

    trusted_mgr = SkillManager()
    trusted_mgr.discover_standard_locations(cwd=cwd, user_config_dir=user_base, project_trusted=True)
    assert "repo-helper" in trusted_mgr.skills

    # Skill package discovery via skill-package.json
    pkg_dir = tmp_path / "pkg"
    _write_skill(pkg_dir, "bundled/alpha", "name: alpha\ndescription: Alpha skill.", "Alpha body")
    (pkg_dir / "skill-package.json").write_text(json.dumps({"skills": ["bundled/alpha"]}), encoding="utf-8")
    pkg_mgr = SkillManager()
    pkg_mgr.discover_directory(pkg_dir, scope="package")
    assert "alpha" in pkg_mgr.skills
    assert pkg_mgr.skills["alpha"].scope == "package"


def test_compatibility_validation_and_gitignore_honoring(tmp_path: Path):
    root = tmp_path / "skills"
    _write_skill(
        root,
        "missing-bin",
        "name: missing-bin\ndescription: Needs nonexistent binary.\ncompatibility:\n  requires_bins: [definitely_missing_binary_xyz_999]",
        "Body",
    )
    _write_skill(root, "ignored-skill", "name: ignored-skill\ndescription: Should be ignored.", "Ignored")
    (root / ".gitignore").write_text("ignored-skill/\n", encoding="utf-8")

    mgr = SkillManager()
    mgr.discover_directory(root, scope="user")
    assert "ignored-skill" not in mgr.skills
    assert "missing-bin" in mgr.skills
    assert mgr.skills["missing-bin"].compatible is False
    assert mgr.render_catalog() == ""
    with pytest.raises(RuntimeError, match="incompatible"):
        mgr.activate("missing-bin")
