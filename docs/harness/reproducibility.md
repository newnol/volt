# Reproducibility Guide

Every experiment executed through `AblationRunner` or `mini-agent bench` captures deterministic provenance and exports structured artifacts so results can be audited, compared, and replayed.

## Provenance Manifest (`ReproducibilityManifest`)

Defined in [`src/minisweagent/harness/research/environment_meta.py`](../../src/minisweagent/harness/research/environment_meta.py). Before trials begin, `capture_reproducibility_manifest(...)` records:

- `experiment_id` and UTC ISO-8601 `created_utc`
- `config_sha256`: SHA-256 of canonicalized, `SecretRedactor`-redacted experiment config (`sort_keys=True`)
- `git_commit` (`git rev-parse HEAD`) and `git_dirty` (`git status --porcelain`)
- `python_version`, `platform_system`, `platform_machine`, `platform_release`
- `mini_swe_agent_version` (`2.4.6`)
- `package_versions` queried via `importlib.metadata.version(...)` for pinned runtime packages (`litellm`, `openai`, `pydantic`, `jinja2`, `typer`, `jsonschema`, `pyyaml`, `rich`)
- `backend_metadata` and random `seed` (default `42`)

In [`verified_baseline_report.json`](./verified_baseline_report.json) (`exp_f68b6870bd`), for instance:
- `git_commit`: `e5fd684494fe01b08a5bc3ca44652fb48dd6b4fd`
- `python_version`: `3.13.14` (`Darwin` `arm64`)
- `config_sha256`: `5597e4a2525e4885cbed0566eaaf30c8841193927389e52d2bc6121ae7e49515`
- `litellm`: `1.114.0`, `openai`: `3.72.0`, `pydantic`: `2.14.4`

## Running Controlled Ablations (`AblationRunner`)

### Via CLI (`mini-agent bench ablate`)

Provide a YAML ablation specification containing `tasks` (or omit to use `LocalVerificationSuite.default_tasks()`), `variants`, `baseline_variant`, `n_attempts`, and `seed`:

```bash
mini-agent bench ablate experiment.yaml -o ./ablation_results
mini-agent bench report ./ablation_results/results.json
```

### Via Python SDK

```python
from pathlib import Path
from mini_agent import AblationRunner, AblationVariant, LocalVerificationSuite

variants = [
    AblationVariant(name="upstream_default", kind="upstream_default"),
    AblationVariant(name="harness_minimal", kind="harness", profile="minimal"),
    AblationVariant(name="harness_developer", kind="harness", profile="developer"),
]

runner = AblationRunner(
    tasks=LocalVerificationSuite.default_tasks(),
    variants=variants,
    model_factory=my_model_factory,
    baseline_variant="upstream_default",
    n_attempts=3,
    seed=42,
)
report = runner.run(output_dir=Path("ablation_results"))
```

## Exported Experiment Artifacts

Calling `AblationRunner.export_report(report, output_dir)` writes four synchronized artifacts:

1. `results.json` — Complete Pydantic-serialized `AblationReport` (`manifest`, `aggregates`, `comparisons`, `trials`).
2. `trials.jsonl` — One `TrialRecord` JSON line per `(variant, task, attempt)` execution.
3. `summary.csv` — Tabular per-variant summary (`variant`, `n_trials`, `success_rate`, `ci95_low`, `ci95_high`, `pass_at_k`, `pass_hat_k`, `cost_per_task`, `cost_per_solved`, `mean_calls`, `mean_ext_overhead_ms`, `prompt_token_delta`).
4. `report.md` — Human-readable Markdown summary with Markdown tables and paired bootstrap comparison bullets.

## Reproducibility Practices

1. **Snapshot configurations automatically**: Use the `research` profile (`freeze_config_snapshot=True`, `record_atif_trajectory=True`, `redact_trajectories=True`).
2. **Pin versions & model capabilities explicitly**: Specify `ModelCapabilities` (including `context_window`, `max_output_tokens`, `strict_window`) and `--effort` rather than relying on dynamic model heuristics.
3. **Audit clean working trees for publishable runs**: Check `manifest.git_dirty == False` when producing formal benchmark artifacts.
4. **Control variables one ablation at a time**: Compare `upstream_default` -> `harness_minimal` -> `harness_developer` -> custom extensions to isolate prompt token deltas (`extension_prompt_token_overhead`) and execution latency (`mean_extension_overhead_ms`).
5. **Preserve redacted session trees**: Replay and fork JSONL session trees (`mini-agent session replay <id>`) or inspect ATIF exports (`mini-agent session export <id> -o out.atif.json --format atif`).
