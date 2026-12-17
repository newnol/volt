# Execution Environments Guide

Execution backends implement the upstream `minisweagent.Environment` protocol plus lifecycle/health helpers (`cleanup()`, `healthcheck()`, `backend_metadata()`, `serialize()`).

Defined in [`src/minisweagent/harness/backends.py`](https://github.com/newnol/volt/blob/main/src/minisweagent/harness/backends.py).

## Shared Security & Resource Controls (`BackendSecurityConfig`)

Every hardened harness backend accepts `BackendSecurityConfig` fields:

| Field | Default | Purpose |
| :--- | :--- | :--- |
| `cwd` | `""` | Default working directory |
| `filesystem_root` | `None` | Enforces boundary checks so execution `cwd` cannot escape this directory |
| `writable_paths` | `[]` | Declared writable paths |
| `read_only_rootfs` | `False` | Mount container root filesystem read-only (with `/tmp` tmpfs) where supported |
| `network_policy` | `NetworkPolicy.ALLOW_ALL` | `"none"`, `"allow_all"`, or `"allowlist"` |
| `allowed_hosts` | `[]` | Allowed CIDR blocks / hosts under `NetworkPolicy.ALLOWLIST` |
| `cpu_limit` | `None` | CPU core quota |
| `memory_limit_mb` | `None` | Memory limit in MiB |
| `pids_limit` | `256` | Process count cap |
| `timeout` | `30` | Default per-command timeout in seconds |
| `forward_env` | `[]` | Explicit host environment variables allowed into the backend |
| `env` | `{}` | Explicit static environment variables injected into the backend |
| `scrub_host_secrets` | `True` | Strip ambient credentials (`*API_KEY*`, `*TOKEN*`, `*SECRET*`, `AWS_*`, `GITHUB_*`, etc.) |
| `non_root` | `True` | Drop root privileges inside containers/pods (`65534:65534` by default) |

## Sanitized Environment Builder (`build_sanitized_env`)

When `scrub=True` (default), `build_sanitized_env`:

1. Starts with non-interactive defaults (`PAGER=cat`, `MANPAGER=cat`, `LESS=-R`, `PIP_PROGRESS_BAR=off`, `TQDM_DISABLE=1`).
2. Copies only safe POSIX keys (`PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`, `TERM`, `TMPDIR`, `TEMP`, `TMP`, `SHELL`, `VIRTUAL_ENV`, `PYTHONPATH`, `LC_ALL`, `LC_CTYPE`) that do not match secret patterns.
3. Explicitly forwards only host variables named in `forward_env`, then applies `extra_env`.

## Available Backends (`get_backend`)

`get_backend(spec, config)` resolves harness backends directly and falls back to upstream `minisweagent.environments.get_environment` for upstream specs (`local`, `docker`, `singularity`, `bubblewrap`, `swerex_docker`, `swerex_modal`, `contree`).

| Spec | Class | Isolation Mechanism & Notes |
| :--- | :--- | :--- |
| `sandboxed_local` | `SandboxedLocalBackend` | Scrubbed process environment (`build_sanitized_env`), POSIX process-group timeout kills (`os.killpg`), `filesystem_root` boundary enforcement, optional `isolate_in_scratch=True` tempdir. |
| `docker_hardened` | `DockerBackend` | Launches detached container with `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--pids-limit`, non-root `--user 65534:65534`, optional `--network=none` and `--read-only --tmpfs /tmp:rw,noexec,nosuid`. |
| `modal` | `ModalBackend` | Creates `modal.Sandbox` (requires `volt[modal]`) with explicit `cpu`, `memory`, `timeout`, `block_network=(network_policy == NetworkPolicy.NONE)`, and non-interactive scrubbed `env`. |
| `kubernetes` | `KubernetesBackend` | Builds `v1/Pod` manifest (`runAsNonRoot: True`, `allowPrivilegeEscalation: False`, `capabilities.drop=["ALL"]`, `automountServiceAccountToken: False`, `seccompProfile: RuntimeDefault`) and matching `networking.k8s.io/v1/NetworkPolicy` egress rules via `kubectl`. |
| `ci_runner` | `CIRunnerBackend` | Subclasses `SandboxedLocalBackend` for headless CI environments (`github_actions`, `gitlab_ci`, `buildkite`, `circleci`, `generic_ci`, `local_ci_emulation`), pinning `filesystem_root` and scrubbing host/CI tokens. |

## Selecting Backends via CLI or SDK

CLI:

```bash
volt run --backend sandboxed_local -t "Run pytest"
volt run --profile ci --backend ci_runner --headless -t "Validate patch"
```

SDK:

```python
from volt import NetworkPolicy, create_session

session = create_session(
    backend="docker_hardened",
    backend_config={
        "image": "python:3.12-slim",
        "network_policy": NetworkPolicy.NONE,
        "memory_limit_mb": 1024,
        "pids_limit": 128,
    },
)
```
