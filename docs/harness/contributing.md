# Contributing Guide

**Volt** (`volt`) preserves the simplicity of `mini-swe-agent` while maintaining strict engineering and testing discipline across both upstream modules and `minisweagent.harness`.

## Repository Rules (`AGENTS.md`)

All contributions must follow the conventions in [`AGENTS.md`](https://github.com/newnol/volt/blob/main/AGENTS.md):

1. **Python version & typing**: Target Python `>= 3.10`. Use built-in generics (`list[...]`, `dict[...]`) and full type annotations.
2. **File & path handling**: Prefer `pathlib.Path` (`Path.read_text`, `Path.write_text`) over `os.path` or `with open(...)` constructs.
3. **Configuration & CLI**: Use `typer` for CLI interfaces and `pydantic` / `dataclass` for structured config state; format templates with `jinja2`.
4. **Minimalism & error propagation**: Write concise, single-purpose functions; pass expressions directly instead of intermediate single-use variables; do not swallow exceptions silently unless fault containment explicitly requires it.
5. **Documentation separation**: Keep harness guides and ADRs under [`docs/harness/`](./index.md) and update [`README.md`](https://github.com/newnol/volt/blob/main/README.md) cleanly only for project-wide overview changes.

## Test Standards

- Use `pytest` (never `unittest`).
- Follow `AGENTS.md` test rules:
  - Do not mock or patch internal dependencies unless explicitly required; prefer real local HTTP servers, real stdio subprocesses, real git repos, and real temporary workspaces.
  - Assert meaningful failure modes rather than trivial getters.
  - Pass a `tuple` as the first argument to `@pytest.mark.parametrize(...)` and a `list` as the second argument.

## Local Verification Commands

Before committing, run both unit/harness tests and Ruff lint checks:

```bash
# Harness test suite + starter extension template tests
MSWEA_SILENT_STARTUP=1 MSWEA_CONFIGURED=true .venv/bin/pytest \
  tests/harness examples/extension_template/test_extension.py -q

# Offline upstream regression tests
MSWEA_SILENT_STARTUP=1 MSWEA_CONFIGURED=true .venv/bin/pytest \
  tests/agents tests/config tests/models tests/utils \
  tests/environments/test_local.py tests/environments/test_init.py tests/test_init.py -q

# Linter check (rules configured in pyproject.toml)
.venv/bin/ruff check src tests/harness examples
```

## Architecture & Extension Discipline

- Put extensible core runtime features in [`src/minisweagent/harness/`](https://github.com/newnol/volt/tree/main/src/minisweagent/harness/) and top-level SDK/CLI exports in [`src/volt/`](https://github.com/newnol/volt/tree/main/src/volt/).
- Keep [`src/minisweagent/`](https://github.com/newnol/volt/tree/main/src/minisweagent/) upstream files untouched aside from minimal compatibility shims so upstream merges remain conflict-free.
- New capabilities that belong outside the minimal loop (telemetry, custom safety policies, domain tools) should be authored as extensions using [`examples/extension_template/`](https://github.com/newnol/volt/tree/main/examples/extension_template/).

## Commit Conventions

Use conventional commit prefixes defined in `AGENTS.md`:

- `feat(component): ...`, `fix(component): ...`, `enh(component): ...`, `ref(component): ...`
- `ci: ...`, `dev: ...`, `docs: ...`, `chore: ...`
- Valid components: `models`, `agents`, `env`, `config`, `run`, `benchmarks`, `cli`, `deps`
- Do not include `Co-authored-by: Cursor` trailers in commit messages.
