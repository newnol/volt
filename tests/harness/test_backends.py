"""Tests for hardened execution backends (SandboxedLocal, Docker, Modal, Kubernetes, CIRunner)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from minisweagent.exceptions import Submitted
from minisweagent.harness.backends import (
    BackendUnavailableError,
    CIRunnerBackend,
    DockerBackend,
    KubernetesBackend,
    ModalBackend,
    NetworkPolicy,
    SandboxedLocalBackend,
    get_backend,
)


def test_sandboxed_local_scrubs_host_secrets_and_enforces_root(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-openai-999999")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret-999999")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret_github_token_123456")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-secret-value-xyz")
    monkeypatch.setenv("ALLOWED_CUSTOM_VAR", "safe-custom-value")

    backend = SandboxedLocalBackend(
        cwd=str(tmp_path),
        filesystem_root=tmp_path,
        forward_env=["ALLOWED_CUSTOM_VAR"],
    )
    res = backend.execute({"command": "python3 -c 'import os; print(sorted(os.environ.keys()))'"})
    assert res["returncode"] == 0
    for leaked in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY"):
        assert leaked not in res["output"]
    assert "ALLOWED_CUSTOM_VAR" in res["output"]

    # Template vars and serialize must NOT dump os.environ secrets
    tvars_text = json.dumps(backend.get_template_vars())
    ser_text = json.dumps(backend.serialize())
    for secret_val in ("sk-secret-openai", "sk-ant-secret", "ghp_secret", "aws-secret-value"):
        assert secret_val not in tvars_text
        assert secret_val not in ser_text

    # Escaping filesystem_root is blocked
    outside = tmp_path.parent
    with pytest.raises(PermissionError, match="escapes filesystem_root"):
        backend.execute({"command": "pwd"}, cwd=str(outside))

    # Submitted signal works
    with pytest.raises(Submitted) as exc_info:
        backend.execute({"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho clean-done"})
    assert exc_info.value.messages[0]["extra"]["submission"] == "clean-done\n"


def test_sandboxed_local_scratch_isolation_and_cleanup():
    backend = SandboxedLocalBackend(isolate_in_scratch=True)
    scratch = backend._scratch_dir
    assert scratch is not None and scratch.is_dir()
    out = backend.execute({"command": "pwd"})
    assert str(scratch.resolve()) in out["output"]
    backend.cleanup()
    assert not scratch.exists()


def test_docker_backend_hardened_flags_and_lifecycle(tmp_path: Path):
    recorded: list[list[str]] = []

    def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded.append(list(cmd))
        if cmd[1] == "run":
            return subprocess.CompletedProcess(cmd, 0, stdout="cid_123456\n", stderr="")
        if cmd[1] == "exec":
            return subprocess.CompletedProcess(cmd, 0, stdout="ok-inside-docker\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    backend = DockerBackend(
        image="python:3.12-slim",
        network_policy=NetworkPolicy.NONE,
        read_only_rootfs=True,
        cpu_limit=1.5,
        memory_limit_mb=512,
        pids_limit=64,
        workspace_mount=tmp_path,
        runner=fake_runner,
    )
    run_cmd = recorded[0]
    assert "--network=none" in run_cmd
    assert "--cap-drop=ALL" in run_cmd
    assert "--security-opt=no-new-privileges" in run_cmd
    assert "--read-only" in run_cmd
    assert "--cpus" in run_cmd and "1.5" in run_cmd
    assert "--memory" in run_cmd and "512m" in run_cmd
    assert "--pids-limit" in run_cmd and "64" in run_cmd
    assert "--user" in run_cmd and "65534:65534" in run_cmd

    out = backend.execute({"command": "echo hi"})
    assert out["output"] == "ok-inside-docker\n"
    backend.cleanup()
    assert recorded[-1][:3] == ["docker", "rm", "-f"]


def test_kubernetes_backend_least_privilege_manifest_and_exec():
    calls: list[tuple[list[str], str | None]] = []

    def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((list(cmd), kwargs.get("input")))
        if "exec" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="k8s-ok\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    backend = KubernetesBackend(
        namespace="sandbox-ns",
        image="python:3.12-slim",
        network_policy=NetworkPolicy.NONE,
        read_only_rootfs=True,
        cpu_limit=2.0,
        memory_limit_mb=1024,
        runner=fake_runner,
    )
    manifest = json.loads(calls[0][1] or "{}")
    assert manifest["kind"] == "Pod"
    assert manifest["spec"]["automountServiceAccountToken"] is False
    c_sec = manifest["spec"]["containers"][0]["securityContext"]
    assert c_sec["runAsNonRoot"] is True
    assert c_sec["allowPrivilegeEscalation"] is False
    assert c_sec["capabilities"]["drop"] == ["ALL"]
    assert c_sec["readOnlyRootFilesystem"] is True
    assert manifest["spec"]["containers"][0]["resources"]["limits"] == {"cpu": "2.0", "memory": "1024Mi"}

    netpol = backend.build_network_policy_manifest()
    assert netpol["kind"] == "NetworkPolicy"
    assert netpol["spec"]["egress"] == []

    res = backend.execute({"command": "ls"})
    assert res["output"] == "k8s-ok\n"
    backend.cleanup()
    assert calls[-1][0][:3] == ["kubectl", "delete", "pod"]


def test_modal_and_ci_runner_and_factory(monkeypatch, tmp_path: Path):
    modal_be = ModalBackend(network_policy=NetworkPolicy.NONE, cpu_limit=2.0, memory_limit_mb=2048, auto_start=False)
    spec = modal_be.build_sandbox_spec()
    assert spec["block_network"] is True
    assert spec["cpu"] == 2.0
    assert spec["memory"] == 2048
    with pytest.raises(BackendUnavailableError, match="Modal SDK"):
        modal_be.execute({"command": "echo hi"})

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_TOKEN", "ghs_secret_ci_token_123456")
    ci_be = CIRunnerBackend(cwd=str(tmp_path))
    assert ci_be.detect_ci_provider() == "github_actions"
    out = ci_be.execute({"command": "python3 -c 'import os; print(\"GITHUB_TOKEN\" in os.environ)'"})
    assert out["output"].strip() == "False"

    resolved = get_backend("sandboxed_local", {"cwd": str(tmp_path)})
    assert isinstance(resolved, SandboxedLocalBackend)
    upstream_local = get_backend("local", {"cwd": str(tmp_path)})
    assert upstream_local.execute({"command": "echo up"})["output"].strip() == "up"
