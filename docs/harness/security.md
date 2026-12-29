# Security Model

`volt` applies defense-in-depth across project discovery, extension capabilities, tool permissions, host environment isolation, secret redaction, and external MCP integrations.

## 1. Project Trust Gating (`ProjectTrustManager`)

Opening an untrusted repository must not automatically execute project-local code.

`ProjectTrustManager` (`src/minisweagent/harness/security.py`) resolves canonical workspace paths (`cwd.resolve()`) and inspects protected project-local resources:

- `.volt/extensions`
- `.volt/skills`
- `.volt/mcp.json`
- `.volt/settings.json`
- `.agents/skills`

Behavior across operating modes:

- Persistent decisions are stored by canonical path in `global_config_dir / "trust.json"`.
- In headless, `ci`, `research`, or `minimal` modes (where `project_trust_default` is `"never"`), project-local executable extensions, skills, and MCP definitions fail closed unless explicitly authorized via CLI `--approve` or SDK `approve_project=True`.
- Explicitly passing `--no-approve` or `approve_project=False` rejects project-local extensions/MCP configs.

## 2. Extension Capability Contracts

Extensions declare required capabilities in `ExtensionManifest.permissions` (`Permission` enum). `ExtensionAPI` verifies declarations at registration time and raises `PermissionDeniedError` if an extension attempts an undeclared registration (such as mutating hooks without `hooks:mutate` or registering tools without `tools:register`).

Security gates registered with `fail_closed=True` on `GATE_HOOKS` (`user_input`, `tool_call`, `before_compact`, `output_validate`) block execution when a handler raises an exception rather than failing open.

## 3. Tool Permissions & Confirmation Modes

Every `ToolSpec` declares a `ToolPermission`:

- `ToolPermission.ALLOW`: Permitted under allowlist and normal modes.
- `ToolPermission.CONFIRM`: Requires interactive or callback approval under `confirmation_mode="confirm"`; blocked under `"strict_allowlist"`.
- `ToolPermission.DENY`: Always rejected by `ToolExecutor`.

Profile alignment:

- `developer`: `confirmation_mode="confirm"`. Volt asks before each Bash command in an interactive terminal. With `--headless`, `--json`, `--json-stream`, or piped input, Bash is blocked unless you explicitly opt in with `--yolo`. Python SDK callers can supply an `approval_callback`.
- `ci`: `confirmation_mode="strict_allowlist"`
- `minimal` / `research`: `confirmation_mode="yolo"` (within an isolated benchmark/sandbox workspace)

## 4. Credential & Environment Hygiene

All hardened backends (`SandboxedLocalBackend`, `DockerBackend`, `ModalBackend`, `KubernetesBackend`, `CIRunnerBackend`) avoid exposing host secrets:

- `scrub_host_secrets=True` strips variables matching API keys, tokens, passwords, private keys, and cloud/provider prefixes (`AWS_*`, `GITHUB_*`, `GH_*`, `HF_*`, `ANTHROPIC_*`, `OPENAI_*`, `GEMINI_*`, `OPENROUTER_*`, `PORTKEY_*`, `MODAL_*`, `KUBECONFIG`, `GOOGLE_APPLICATION_CREDENTIALS`, `CI_JOB_TOKEN`, `ACTIONS_ID_TOKEN`) unless explicitly listed in `forward_env`.
- `KubernetesBackend` sets `automountServiceAccountToken: False`, `allowPrivilegeEscalation: False`, `capabilities.drop=["ALL"]`, and `runAsNonRoot: True` when `non_root=True`.
- `DockerBackend` sets `--cap-drop=ALL` and `--security-opt=no-new-privileges`.

## 5. Trajectory & Log Secret Redaction (`SecretRedactor`)

`SecretRedactor` (`src/minisweagent/harness/security.py`) scrubs persisted sessions, exported trajectories (`mini-swe-agent-1.1` / `atif`), and reproducibility manifests using:

- Pattern matching for PEM private keys, Anthropic keys (`sk-ant-...`), OpenAI keys (`sk-...`), GitHub tokens (`ghp_...` / `github_pat_...`), HuggingFace tokens (`hf_...`), AWS access keys (`AKIA...` / `ASIA...`), Slack tokens (`xox...`), HTTP `Bearer ...` headers, and URL-embedded credentials (`https://user:secret@host`).
- Sensitive dictionary key redaction (`api_key`, `secret`, `password`, `token`, `authorization`, `private_key`, etc.).
- Dynamic matching against sensitive ambient `os.environ` values (`len >= min_env_secret_length`).

Disable redaction explicitly only when debugging locally (`volt session export --no-redact` or `export_trajectory(..., redact=False)`).

## 6. Untrusted MCP Content Isolation

Optional MCP support (`src/minisweagent/harness/mcp/`) enforces strict trust boundaries:

- Only explicit `stdio` and `streamable-http` transports are accepted (`sse` is rejected).
- Server tools support per-server `default_permission` and per-tool `tool_permissions` overrides plus `direct` or `deferred` exposure.
- All text returned by remote MCP servers passes through `wrap_untrusted_mcp_output(server, tool, raw_text)`, which escapes boundary-breakout tags (`<system>`, `<instructions>`, `<assistant>`, `<developer>`, `<untrusted_mcp_output>`) and wraps the payload in `<untrusted_mcp_output server="..." tool="..." trust="external_untrusted">` instructions reminding the model not to follow embedded directives.
