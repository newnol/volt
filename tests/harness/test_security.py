"""Tests for SecretRedactor and ProjectTrustManager."""

from __future__ import annotations

from pathlib import Path

from minisweagent.harness.security import REDACTED_MARKER, ProjectTrustManager, SecretRedactor


def test_secret_redactor_scrubs_patterns_keys_and_env_values(monkeypatch):
    monkeypatch.setenv("CUSTOM_SERVICE_TOKEN", "my_super_secret_env_token_987654")
    redactor = SecretRedactor()

    payload = {
        "api_key": "raw-secret-key",
        "headers": {"Authorization": "Bearer abcdefghijklmnopqrstuvwxyz123456"},
        "url": "https://alice:s3cr3tpass@example.com/repo.git",
        "stdout": (
            "openai=sk-proj-1234567890abcdefghij1234 "
            "anth=sk-ant-api03-1234567890abcdef "
            "gh=ghp_1234567890abcdefghij1234567890ab "
            "aws=AKIAIOSFODNN7EXAMPLE "
            "env=my_super_secret_env_token_987654"
        ),
        "pem": "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA12345\n-----END RSA PRIVATE KEY-----",
        "safe_env_template": "${GITHUB_TOKEN}",
    }

    clean = redactor.redact(payload)
    assert clean["api_key"] == REDACTED_MARKER
    assert clean["safe_env_template"] == "${GITHUB_TOKEN}"
    assert "s3cr3tpass" not in clean["url"]
    assert "alice:" in clean["url"]
    assert redactor.contains_secret(clean) is False
    assert redactor.contains_secret(payload) is True


def test_project_trust_manager_fail_closed_and_canonical_ancestors(tmp_path: Path):
    trust_file = tmp_path / "trust.json"
    mgr = ProjectTrustManager(trust_file=trust_file)

    project_root = tmp_path / "repo"
    sub_dir = project_root / "packages" / "sub"
    (project_root / ".mini-agent" / "extensions").mkdir(parents=True)
    (project_root / ".mini-agent" / "extensions" / "ext.py").write_text("# ext\n", encoding="utf-8")
    sub_dir.mkdir(parents=True)

    # Non-interactive with protected resources fails closed
    headless = mgr.resolve_trust(project_root, interactive=False)
    assert headless.trusted is False
    assert headless.has_protected_resources is True
    assert headless.source == "non_interactive_fail_closed"

    # Explicit approval with remember=True persists for canonical root and applies to descendants
    approved = mgr.resolve_trust(project_root, explicit_approve=True, remember=True)
    assert approved.trusted is True
    descendant = mgr.resolve_trust(sub_dir, interactive=False)
    assert descendant.trusted is True
    assert descendant.source == "saved"

    # Explicit override always wins over saved decision
    denied = mgr.resolve_trust(project_root, explicit_approve=False)
    assert denied.trusted is False
    assert denied.source == "explicit"
