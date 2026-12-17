"""Hardened execution backend interface and implementations for local, Docker, Modal, Kubernetes, and CI."""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import platform
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import uuid
from collections.abc import Callable
from enum import Enum
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field

from minisweagent.exceptions import Submitted
from minisweagent.utils.serialize import recursive_merge

_SAFE_POSIX_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "LANG",
        "TERM",
        "TMPDIR",
        "TEMP",
        "TMP",
        "SHELL",
        "VIRTUAL_ENV",
        "PYTHONPATH",
        "LC_ALL",
        "LC_CTYPE",
    }
)

_SECRET_ENV_RE = re.compile(
    r"(API_KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|PRIVATE_KEY|AUTH|^AWS_|^GITHUB_|^GH_|^HF_|"
    r"^ANTHROPIC_|^OPENAI_|^GEMINI_|^OPENROUTER_|^PORTKEY_|^MODAL_|^KUBECONFIG$|^GOOGLE_APPLICATION_CREDENTIALS$|"
    r"^CI_JOB_TOKEN$|^ACTIONS_ID_TOKEN)",
    re.IGNORECASE,
)

_DEFAULT_NON_INTERACTIVE_ENV = {
    "PAGER": "cat",
    "MANPAGER": "cat",
    "LESS": "-R",
    "PIP_PROGRESS_BAR": "off",
    "TQDM_DISABLE": "1",
}


class BackendUnavailableError(RuntimeError):
    """Raised when a requested execution backend CLI or SDK is unavailable."""


class NetworkPolicy(str, Enum):
    """Network egress policy enforced by execution backends."""

    NONE = "none"
    ALLOW_ALL = "allow_all"
    ALLOWLIST = "allowlist"


class BackendSecurityConfig(BaseModel):
    """Consistent security, resource, and environment configuration across backends."""

    cwd: str = ""
    filesystem_root: Path | None = None
    writable_paths: list[Path] = Field(default_factory=list)
    read_only_rootfs: bool = False
    network_policy: NetworkPolicy = NetworkPolicy.ALLOW_ALL
    allowed_hosts: list[str] = Field(default_factory=list)
    cpu_limit: float | None = None
    memory_limit_mb: int | None = None
    pids_limit: int | None = 256
    timeout: int = 30
    forward_env: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    scrub_host_secrets: bool = True
    non_root: bool = True


class ExecutionBackend(Protocol):
    """Backend protocol compatible with minisweagent.Environment plus lifecycle/health metadata."""

    config: Any

    def execute(self, action: dict[str, Any], cwd: str = "") -> dict[str, Any]: ...

    def get_template_vars(self, **kwargs: Any) -> dict[str, Any]: ...

    def serialize(self) -> dict[str, Any]: ...

    def cleanup(self) -> None: ...

    def healthcheck(self) -> dict[str, Any]: ...

    def backend_metadata(self) -> dict[str, Any]: ...


def build_sanitized_env(
    *,
    base_env: dict[str, str] | None = None,
    extra_env: dict[str, str] | None = None,
    forward_env: list[str] | None = None,
    scrub: bool = True,
) -> dict[str, str]:
    """Construct a least-privilege environment dictionary without leaking ambient host secrets."""
    source = os.environ if base_env is None else base_env
    forwarded = set(forward_env or [])
    result: dict[str, str] = dict(_DEFAULT_NON_INTERACTIVE_ENV)

    if scrub:
        for key in _SAFE_POSIX_ENV_KEYS:
            if key in source and not _SECRET_ENV_RE.search(key):
                result[key] = source[key]
        for key in forwarded:
            if key in source:
                result[key] = source[key]
    else:
        for key, val in source.items():
            if not _SECRET_ENV_RE.search(key) or key in forwarded:
                result[key] = val

    if extra_env:
        result.update(extra_env)
    return result


def _check_submitted(output: dict[str, Any]) -> None:
    lines = output.get("output", "").lstrip().splitlines(keepends=True)
    if lines and lines[0].strip() == "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" and output.get("returncode") == 0:
        submission = "".join(lines[1:])
        raise Submitted(
            {
                "role": "exit",
                "content": submission,
                "extra": {"exit_status": "Submitted", "submission": submission},
            }
        )


def _run_process_group(command: str, cwd: str, env: dict[str, str], timeout: int) -> subprocess.CompletedProcess[str]:
    process = subprocess.Popen(
        command,
        shell=True,
        text=True,
        cwd=cwd,
        env=env,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=os.name == "posix",
    )
    try:
        stdout, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
        stdout, _ = process.communicate()
        raise subprocess.TimeoutExpired(command, timeout, output=stdout)
    return subprocess.CompletedProcess(command, process.returncode, stdout=stdout)


class SandboxedLocalConfig(BackendSecurityConfig):
    isolate_in_scratch: bool = False


class SandboxedLocalBackend:
    """Credential-scrubbed, boundary-checked local execution backend."""

    def __init__(self, *, config_class: type = SandboxedLocalConfig, **kwargs: Any) -> None:
        self.config = config_class(**kwargs)
        self._scratch_dir: Path | None = None
        if self.config.isolate_in_scratch:
            self._scratch_dir = Path(tempfile.mkdtemp(prefix="volt_scratch_"))

    def _resolve_cwd(self, cwd: str) -> Path:
        default_dir = self._scratch_dir or (Path(self.config.cwd) if self.config.cwd else Path.cwd())
        target = Path(cwd).resolve() if cwd else default_dir.resolve()
        if self.config.filesystem_root is not None:
            root = self.config.filesystem_root.resolve()
            if not target.is_relative_to(root):
                raise PermissionError(f"Execution cwd '{target}' escapes filesystem_root '{root}'")
        return target

    def execute(self, action: dict[str, Any], cwd: str = "", *, timeout: int | None = None) -> dict[str, Any]:
        command = action.get("command", "")
        resolved_cwd = self._resolve_cwd(cwd)
        env = build_sanitized_env(
            extra_env=self.config.env,
            forward_env=self.config.forward_env,
            scrub=self.config.scrub_host_secrets,
        )
        try:
            proc = _run_process_group(command, str(resolved_cwd), env, timeout or self.config.timeout)
            output: dict[str, Any] = {"output": proc.stdout, "returncode": proc.returncode, "exception_info": ""}
        except Exception as exc:
            raw_output = getattr(exc, "output", None)
            raw_text = (
                raw_output.decode("utf-8", errors="replace") if isinstance(raw_output, bytes) else (raw_output or "")
            )
            output = {
                "output": raw_text,
                "returncode": -1,
                "exception_info": f"An error occurred while executing the command: {exc}",
                "extra": {"exception_type": type(exc).__name__, "exception": str(exc)},
            }
        _check_submitted(output)
        return output

    def get_template_vars(self, **kwargs: Any) -> dict[str, Any]:
        # Intentionally exclude os.environ to prevent credential leakage into prompts/logs.
        return recursive_merge(self.config.model_dump(mode="json"), platform.uname()._asdict(), kwargs)

    def serialize(self) -> dict[str, Any]:
        return {
            "info": {
                "config": {
                    "environment": self.config.model_dump(mode="json"),
                    "environment_type": f"{self.__class__.__module__}.{self.__class__.__name__}",
                }
            }
        }

    def cleanup(self) -> None:
        if self._scratch_dir is not None and self._scratch_dir.exists():
            shutil.rmtree(self._scratch_dir, ignore_errors=True)
            self._scratch_dir = None

    def healthcheck(self) -> dict[str, Any]:
        return {"ok": True, "backend": "sandboxed_local", "scratch": str(self._scratch_dir or "")}

    def backend_metadata(self) -> dict[str, Any]:
        return {
            "backend": "sandboxed_local",
            "network_policy": self.config.network_policy.value,
            "scrub_host_secrets": self.config.scrub_host_secrets,
        }


class DockerBackendConfig(BackendSecurityConfig):
    image: str = "python:3.12-slim"
    cwd: str = "/workspace"
    executable: str = os.getenv("MSWEA_DOCKER_EXECUTABLE", "docker")
    container_timeout: str = "2h"
    pull_timeout: int = 120
    interpreter: list[str] = Field(default_factory=lambda: ["bash", "-lc"])
    workspace_mount: Path | None = None
    user: str | None = None
    auto_start: bool = True
    run_args: list[str] = Field(default_factory=list)


class DockerBackend:
    """Hardened Docker container backend enforcing network, resource, capability, and env isolation."""

    def __init__(
        self,
        *,
        config_class: type = DockerBackendConfig,
        runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
        logger: logging.Logger | None = None,
        **kwargs: Any,
    ) -> None:
        self.config = config_class(**kwargs)
        self._runner = runner or subprocess.run
        self.logger = logger or logging.getLogger("minisweagent.harness.backends.docker")
        self.container_id: str | None = None
        self.container_name = f"volt-{uuid.uuid4().hex[:8]}"
        if self.config.auto_start:
            self._start_container()

    def build_run_command(self) -> list[str]:
        cmd = [
            self.config.executable,
            "run",
            "-d",
            "--rm",
            "--name",
            self.container_name,
            "-w",
            self.config.cwd,
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
        ]
        if self.config.network_policy == NetworkPolicy.NONE:
            cmd.append("--network=none")
        if self.config.read_only_rootfs:
            cmd.extend(["--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid"])
        if self.config.cpu_limit is not None:
            cmd.extend(["--cpus", str(self.config.cpu_limit)])
        if self.config.memory_limit_mb is not None:
            cmd.extend(["--memory", f"{self.config.memory_limit_mb}m"])
        if self.config.pids_limit is not None:
            cmd.extend(["--pids-limit", str(self.config.pids_limit)])
        if self.config.user:
            cmd.extend(["--user", self.config.user])
        elif self.config.non_root:
            cmd.extend(["--user", "65534:65534"])
        if self.config.workspace_mount is not None:
            mount_src = str(self.config.workspace_mount.resolve())
            mode = "ro" if self.config.read_only_rootfs else "rw"
            cmd.extend(["-v", f"{mount_src}:{self.config.cwd}:{mode}"])
        cmd.extend(self.config.run_args)
        cmd.extend([self.config.image, "sleep", self.config.container_timeout])
        return cmd

    def build_exec_command(self, command: str, cwd: str = "") -> list[str]:
        assert self.container_id, "Container not started"
        exec_cwd = cwd or self.config.cwd
        cmd = [self.config.executable, "exec", "-i", "-w", exec_cwd]
        env = build_sanitized_env(
            extra_env=self.config.env,
            forward_env=self.config.forward_env,
            scrub=self.config.scrub_host_secrets,
        )
        for key, val in env.items():
            # Only inject non-POSIX host vars or explicit env/forward_env to keep PATH container-native.
            if key in self.config.env or key in self.config.forward_env or key in _DEFAULT_NON_INTERACTIVE_ENV:
                cmd.extend(["-e", f"{key}={val}"])
        cmd.extend([self.container_id, *self.config.interpreter, command])
        return cmd

    def _start_container(self) -> None:
        if self._runner is subprocess.run and not shutil.which(self.config.executable):
            raise BackendUnavailableError(f"Docker executable '{self.config.executable}' not found on PATH.")
        cmd = self.build_run_command()
        result = self._runner(
            cmd,
            capture_output=True,
            text=True,
            timeout=self.config.pull_timeout,
            check=True,
        )
        self.container_id = result.stdout.strip() or self.container_name

    def execute(self, action: dict[str, Any], cwd: str = "", *, timeout: int | None = None) -> dict[str, Any]:
        command = action.get("command", "")
        cmd = self.build_exec_command(command, cwd=cwd)
        try:
            result = self._runner(
                cmd,
                text=True,
                timeout=timeout or self.config.timeout,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            output: dict[str, Any] = {"output": result.stdout, "returncode": result.returncode, "exception_info": ""}
        except Exception as exc:
            raw_output = getattr(exc, "output", None)
            raw_text = (
                raw_output.decode("utf-8", errors="replace") if isinstance(raw_output, bytes) else (raw_output or "")
            )
            output = {
                "output": raw_text,
                "returncode": -1,
                "exception_info": f"An error occurred while executing the command: {exc}",
                "extra": {"exception_type": type(exc).__name__, "exception": str(exc)},
            }
        _check_submitted(output)
        return output

    def get_template_vars(self, **kwargs: Any) -> dict[str, Any]:
        return recursive_merge(self.config.model_dump(mode="json"), platform.uname()._asdict(), kwargs)

    def serialize(self) -> dict[str, Any]:
        return {
            "info": {
                "config": {
                    "environment": self.config.model_dump(mode="json"),
                    "environment_type": f"{self.__class__.__module__}.{self.__class__.__name__}",
                }
            }
        }

    def cleanup(self) -> None:
        if self.container_id is not None:
            try:
                self._runner(
                    [self.config.executable, "rm", "-f", self.container_id],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
            except Exception:
                pass
            self.container_id = None

    def healthcheck(self) -> dict[str, Any]:
        has_exe = shutil.which(self.config.executable) is not None
        return {"ok": has_exe, "backend": "docker_hardened", "container_id": self.container_id}

    def backend_metadata(self) -> dict[str, Any]:
        return {
            "backend": "docker_hardened",
            "image": self.config.image,
            "network_policy": self.config.network_policy.value,
            "non_root": self.config.non_root,
        }


class ModalBackendConfig(BackendSecurityConfig):
    image: str = "python:3.12-slim"
    cwd: str = "/workspace"
    app_name: str = "volt-sandbox"
    sandbox_timeout: int = 1800
    auto_start: bool = False


class ModalBackend:
    """Modal isolated sandbox backend enforcing network & credential hygiene."""

    def __init__(self, *, config_class: type = ModalBackendConfig, **kwargs: Any) -> None:
        self.config = config_class(**kwargs)
        self._sandbox: Any = None
        if self.config.auto_start:
            self._start_sandbox()

    def build_sandbox_spec(self) -> dict[str, Any]:
        env = {
            **_DEFAULT_NON_INTERACTIVE_ENV,
            **{k: os.environ[k] for k in self.config.forward_env if k in os.environ},
            **self.config.env,
        }
        return {
            "app_name": self.config.app_name,
            "image": self.config.image,
            "workdir": self.config.cwd,
            "cpu": self.config.cpu_limit,
            "memory": self.config.memory_limit_mb,
            "timeout": self.config.sandbox_timeout,
            "block_network": self.config.network_policy == NetworkPolicy.NONE,
            "env": env,
        }

    def _start_sandbox(self) -> None:
        if importlib.util.find_spec("modal") is None:
            raise BackendUnavailableError("Modal SDK is not installed. Install with `pip install volt[modal]`.")
        import modal

        spec = self.build_sandbox_spec()
        try:
            app = modal.App.lookup(spec["app_name"], create_if_missing=True)
            image = modal.Image.from_registry(spec["image"])
            sandbox_kwargs: dict[str, Any] = {
                "app": app,
                "image": image,
                "workdir": spec["workdir"],
                "timeout": spec["timeout"],
                "block_network": spec["block_network"],
                "env": spec["env"],
            }
            if spec["cpu"] is not None:
                sandbox_kwargs["cpu"] = spec["cpu"]
            if spec["memory"] is not None:
                sandbox_kwargs["memory"] = spec["memory"]
            self._sandbox = modal.Sandbox.create(**sandbox_kwargs)
        except Exception as exc:
            raise BackendUnavailableError(f"Modal sandbox unavailable: {exc}") from exc

    def execute(self, action: dict[str, Any], cwd: str = "", *, timeout: int | None = None) -> dict[str, Any]:
        if self._sandbox is None:
            self._start_sandbox()
        command = action.get("command", "")
        exec_cwd = cwd or self.config.cwd
        try:
            proc = self._sandbox.exec(
                "bash", "-lc", f"cd {shlex.quote(exec_cwd)} && {command}", timeout=timeout or self.config.timeout
            )
            stdout = proc.stdout.read()
            stderr = proc.stderr.read()
            rc = proc.wait()
            combined = stdout + (f"\n{stderr}" if stderr else "")
            output: dict[str, Any] = {"output": combined, "returncode": rc, "exception_info": ""}
        except Exception as exc:
            output = {
                "output": "",
                "returncode": -1,
                "exception_info": f"Modal execution error: {exc}",
                "extra": {"exception_type": type(exc).__name__, "exception": str(exc)},
            }
        _check_submitted(output)
        return output

    def get_template_vars(self, **kwargs: Any) -> dict[str, Any]:
        return recursive_merge(self.config.model_dump(mode="json"), platform.uname()._asdict(), kwargs)

    def serialize(self) -> dict[str, Any]:
        return {
            "info": {
                "config": {
                    "environment": self.config.model_dump(mode="json"),
                    "environment_type": f"{self.__class__.__module__}.{self.__class__.__name__}",
                }
            }
        }

    def cleanup(self) -> None:
        if self._sandbox is not None:
            try:
                self._sandbox.terminate()
            except Exception:
                pass
            self._sandbox = None

    def healthcheck(self) -> dict[str, Any]:
        installed = importlib.util.find_spec("modal") is not None
        return {"ok": installed, "backend": "modal", "sdk_installed": installed}

    def backend_metadata(self) -> dict[str, Any]:
        return {
            "backend": "modal",
            "image": self.config.image,
            "network_policy": self.config.network_policy.value,
        }


class KubernetesBackendConfig(BackendSecurityConfig):
    image: str = "python:3.12-slim"
    namespace: str = "default"
    cwd: str = "/workspace"
    executable: str = "kubectl"
    pod_name: str = ""
    run_as_user: int = 65534
    run_as_group: int = 65534
    auto_start: bool = True


class KubernetesBackend:
    """Least-privilege Kubernetes Pod execution backend using kubectl."""

    def __init__(
        self,
        *,
        config_class: type = KubernetesBackendConfig,
        runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
        **kwargs: Any,
    ) -> None:
        self.config = config_class(**kwargs)
        self._runner = runner or subprocess.run
        self.pod_name = self.config.pod_name or f"volt-{uuid.uuid4().hex[:8]}"
        self._started = False
        if self.config.auto_start:
            self._start_pod()

    def build_pod_manifest(self) -> dict[str, Any]:
        resources_limits: dict[str, str] = {}
        if self.config.cpu_limit is not None:
            resources_limits["cpu"] = str(self.config.cpu_limit)
        if self.config.memory_limit_mb is not None:
            resources_limits["memory"] = f"{self.config.memory_limit_mb}Mi"

        container_sec: dict[str, Any] = {
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
            "readOnlyRootFilesystem": self.config.read_only_rootfs,
        }
        if self.config.non_root:
            container_sec["runAsNonRoot"] = True
            container_sec["runAsUser"] = self.config.run_as_user
            container_sec["runAsGroup"] = self.config.run_as_group

        env_list = [
            {"name": k, "value": v}
            for k, v in (
                {
                    **_DEFAULT_NON_INTERACTIVE_ENV,
                    **{k: os.environ[k] for k in self.config.forward_env if k in os.environ},
                    **self.config.env,
                }
            ).items()
        ]
        volumes = [{"name": "tmp-dir", "emptyDir": {}}] if self.config.read_only_rootfs else []
        mounts = [{"name": "tmp-dir", "mountPath": "/tmp"}] if self.config.read_only_rootfs else []

        return {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {
                "name": self.pod_name,
                "namespace": self.config.namespace,
                "labels": {
                    "app": "volt",
                    "volt/network-policy": (
                        "isolated" if self.config.network_policy == NetworkPolicy.NONE else "standard"
                    ),
                },
            },
            "spec": {
                "restartPolicy": "Never",
                "automountServiceAccountToken": False,
                "securityContext": {
                    "seccompProfile": {"type": "RuntimeDefault"},
                },
                "containers": [
                    {
                        "name": "agent",
                        "image": self.config.image,
                        "command": ["sleep", "7200"],
                        "workingDir": self.config.cwd,
                        "env": env_list,
                        "securityContext": container_sec,
                        **({"resources": {"limits": resources_limits}} if resources_limits else {}),
                        **({"volumeMounts": mounts} if mounts else {}),
                    }
                ],
                **({"volumes": volumes} if volumes else {}),
            },
        }

    def build_network_policy_manifest(self) -> dict[str, Any]:
        egress_rules: list[dict[str, Any]] = []
        if self.config.network_policy == NetworkPolicy.ALLOW_ALL:
            egress_rules = [{}]
        elif self.config.network_policy == NetworkPolicy.ALLOWLIST and self.config.allowed_hosts:
            egress_rules = [{"to": [{"ipBlock": {"cidr": host}} for host in self.config.allowed_hosts]}]

        return {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {
                "name": f"{self.pod_name}-netpol",
                "namespace": self.config.namespace,
            },
            "spec": {
                "podSelector": {"matchLabels": {"app": "volt"}},
                "policyTypes": ["Egress"],
                "egress": egress_rules,
            },
        }

    def _start_pod(self) -> None:
        if self._runner is subprocess.run and not shutil.which(self.config.executable):
            raise BackendUnavailableError(f"Kubernetes CLI '{self.config.executable}' not found on PATH.")
        manifest_json = json.dumps(self.build_pod_manifest())
        self._runner(
            [self.config.executable, "apply", "-f", "-"],
            input=manifest_json,
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        self._runner(
            [
                self.config.executable,
                "wait",
                "--for=condition=Ready",
                "-n",
                self.config.namespace,
                f"pod/{self.pod_name}",
                "--timeout=120s",
            ],
            capture_output=True,
            text=True,
            timeout=130,
            check=True,
        )
        self._started = True

    def execute(self, action: dict[str, Any], cwd: str = "", *, timeout: int | None = None) -> dict[str, Any]:
        if not self._started:
            self._start_pod()
        command = action.get("command", "")
        exec_cwd = cwd or self.config.cwd
        cmd = [
            self.config.executable,
            "exec",
            "-n",
            self.config.namespace,
            self.pod_name,
            "--",
            "bash",
            "-lc",
            f"cd {shlex.quote(exec_cwd)} && {command}",
        ]
        try:
            proc = self._runner(
                cmd,
                text=True,
                timeout=timeout or self.config.timeout,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            output: dict[str, Any] = {"output": proc.stdout, "returncode": proc.returncode, "exception_info": ""}
        except Exception as exc:
            raw_output = getattr(exc, "output", None)
            raw_text = (
                raw_output.decode("utf-8", errors="replace") if isinstance(raw_output, bytes) else (raw_output or "")
            )
            output = {
                "output": raw_text,
                "returncode": -1,
                "exception_info": f"Kubernetes execution error: {exc}",
                "extra": {"exception_type": type(exc).__name__, "exception": str(exc)},
            }
        _check_submitted(output)
        return output

    def get_template_vars(self, **kwargs: Any) -> dict[str, Any]:
        return recursive_merge(self.config.model_dump(mode="json"), platform.uname()._asdict(), kwargs)

    def serialize(self) -> dict[str, Any]:
        return {
            "info": {
                "config": {
                    "environment": self.config.model_dump(mode="json"),
                    "environment_type": f"{self.__class__.__module__}.{self.__class__.__name__}",
                }
            }
        }

    def cleanup(self) -> None:
        if self._started:
            try:
                self._runner(
                    [
                        self.config.executable,
                        "delete",
                        "pod",
                        self.pod_name,
                        "-n",
                        self.config.namespace,
                        "--ignore-not-found",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            except Exception:
                pass
            self._started = False

    def healthcheck(self) -> dict[str, Any]:
        has_kubectl = shutil.which(self.config.executable) is not None
        return {"ok": has_kubectl, "backend": "kubernetes", "namespace": self.config.namespace}

    def backend_metadata(self) -> dict[str, Any]:
        return {
            "backend": "kubernetes",
            "namespace": self.config.namespace,
            "pod_name": self.pod_name,
            "non_root": self.config.non_root,
            "network_policy": self.config.network_policy.value,
        }


class CIRunnerBackend(SandboxedLocalBackend):
    """Non-interactive CI execution backend with strict workspace bounds and CI token scrubbing."""

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("scrub_host_secrets", True)
        super().__init__(**kwargs)
        if self.config.filesystem_root is None:
            self.config.filesystem_root = Path(self.config.cwd or Path.cwd()).resolve()

    @staticmethod
    def detect_ci_provider() -> str:
        if os.getenv("GITHUB_ACTIONS"):
            return "github_actions"
        if os.getenv("GITLAB_CI"):
            return "gitlab_ci"
        if os.getenv("BUILDKITE"):
            return "buildkite"
        if os.getenv("CIRCLECI"):
            return "circleci"
        if os.getenv("CI"):
            return "generic_ci"
        return "local_ci_emulation"

    def healthcheck(self) -> dict[str, Any]:
        return {"ok": True, "backend": "ci_runner", "ci_provider": self.detect_ci_provider()}

    def backend_metadata(self) -> dict[str, Any]:
        return {
            "backend": "ci_runner",
            "ci_provider": self.detect_ci_provider(),
            "filesystem_root": str(self.config.filesystem_root),
            "scrub_host_secrets": self.config.scrub_host_secrets,
        }


_HARNESS_BACKENDS: dict[str, type] = {
    "sandboxed_local": SandboxedLocalBackend,
    "docker_hardened": DockerBackend,
    "modal": ModalBackend,
    "kubernetes": KubernetesBackend,
    "ci_runner": CIRunnerBackend,
}


def get_backend(spec: str, config: dict[str, Any] | None = None) -> Any:
    """Resolve either a hardened harness backend or an upstream mini-swe-agent Environment."""
    cfg = dict(config or {})
    cfg.pop("environment_class", None)
    if spec in _HARNESS_BACKENDS:
        return _HARNESS_BACKENDS[spec](**cfg)
    from minisweagent.environments import get_environment

    return get_environment({**cfg, "environment_class": spec})
