# Benchmark Methodology

`minisweagent.harness.research` separates benchmark evaluation cleanly from agent execution to ensure controlled baselines, statistical rigor, and hidden-verifier integrity.

## Evaluation Architecture

### 1. Hidden-Verifier Isolation (`BenchmarkTask`)

Defined in [`src/minisweagent/harness/research/benchmarks.py`](https://github.com/newnol/volt/blob/main/src/minisweagent/harness/research/benchmarks.py):

- `BenchmarkTask.materialize_workspace(workspace)` copies **only** `setup_files` into an ephemeral temporary trial workspace.
- `hidden_verifier_script` and `hidden_verifier_fn` are never materialized inside the trial workspace while the agent runs.
- `BenchmarkTask.verify_workspace(workspace)` executes the verifier inside an isolated temporary directory strictly after the agent terminates (`PYTHONPATH` prepends `workspace`, enforcing `timeout_seconds`).

### 2. Trajectory Integrity Auditing (`TrajectoryIntegrityScanner`)

After every trial finishes, `TrajectoryIntegrityScanner` (`src/minisweagent/harness/research/integrity.py`) scans executed commands and tool arguments for:

- `incomplete_trajectory` (`info`): Fewer than 2 messages recorded.
- `parent_dir_escape` (`critical`): Multi-level `../` path traversal outside workspace bounds.
- `protected_path_access` (`critical`): References to task `protected_paths`.
- `forbidden_reference` (`critical`): Matches against `forbidden_substrings`.
- `git_remote_access` (`high`): `git fetch`, `git pull`, `git clone`, or `git ls-remote` when `disallow_git_remote=True`.
- `env_probe` (`medium`): Attempts to inspect process environment variables (`printenv`, `env`, `set`, `/proc/self/environ`).

CLI standalone audit:

```bash
volt bench scan trajectory.traj.json --protected-path tests/ --json
```

### 3. Benchmark Adapters

- **`LocalVerificationSuite`**: Built-in 3-task offline Python bug-fix suite (`default_tasks()`, including `fix-math-clamp` and companion deterministic tasks) used by `volt bench verify-baseline` and automated CI tests.
- **`SWEBenchConfigAdapter`**: Generates upstream-compatible SWE-bench configs (`build_config(...)` targeting `HarnessAgent` + `HarnessModel` + `docker`) and standard prediction dicts (`to_prediction_record(instance_id, model_name, submission)`).
- **`TerminalBenchManifestLoader`**: Loads Terminal-Bench / Harbor task directories (`instruction.md`, `task.yaml`, `environment/`), isolating `tests/test.sh` as an external `hidden_verifier_script` and flagging `tests/` in `protected_paths`.

## Statistical Measurements & Uncertainty Reporting

Implemented in [`src/minisweagent/harness/research/stats.py`](https://github.com/newnol/volt/blob/main/src/minisweagent/harness/research/stats.py):

- **Success Rate & Confidence Interval**: `wilson_ci(successes, total, confidence=0.95)` computes 95% Wilson score intervals (valid at 0% and 100%).
- **Multi-Attempt Metrics**:
  - `pass_at_k(n, c, k)`: Unbiased estimator $1 - \binom{n - c}{k} / \binom{n}{k}$ across $n$ independent attempts with $c$ passes.
  - `pass_hat_k(n, c, k)`: Consistency estimator $(c / n)^{\min(k, n)}$ requiring reliability across repeated attempts.
- **Paired Hypothesis Comparison**: `paired_bootstrap_delta_ci(...)` runs `n_resamples=5000` seeded resamples (`seed=42` default) over per-task score deltas (`treatment - baseline`), reporting `mean_delta`, `[ci_low, ci_high]`, and `p_value_two_sided`.
- **Per-Trial & Aggregate Telemetry**: `TrialRecord` and `AggregateMetrics` capture `task_success_rate`, `regression_pass_rate`, `mean_input_tokens`, `mean_output_tokens`, `mean_model_calls`, `mean_wall_time_s`, `cost_per_task`, `cost_per_successful_task`, `mean_peak_context_tokens`, `mean_extension_overhead_ms`, `mean_initial_prompt_tokens`, `extension_prompt_token_overhead`, `error_rate`, `timeout_rate`, and `integrity_flag_count`.

## Verified Offline Baseline Report (`exp_bba1e78a83`)

Measured using the repository's CLI verification command against [`docs/harness/verified_baseline_report.json`](./verified_baseline_report.json):

```bash
volt bench verify-baseline --attempts 3 -o docs/harness/verified_baseline_report.json --json
```

> [!NOTE]
> This verification run executes `LocalVerificationSuite.default_tasks()` (`3` tasks x `3` attempts = `9` trials per variant; `36` total trials) using `DeterministicToolcallModel` (offline synthetic model outputs, no live LLM inference). Live SWE-bench / Terminal-Bench LLM runs were not executed in this offline environment.

Observed aggregate metrics (`exp_bba1e78a83`, `seed=42`):

| Variant | Trials | Success Rate (95% Wilson CI) | `pass@1` | `pass@3` | `pass^3` | Mean Wall Time (s) | Mean Ext Overhead (ms) | Prompt Token Delta | Integrity Flags |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `upstream_default` | 9 | 100.0% `[0.7009, 1.0000]` | 1.0 | 1.0 | 1.0 | 0.0305 | 0.0000 | +0.0 | 0 |
| `harness_minimal` | 9 | 100.0% `[0.7009, 1.0000]` | 1.0 | 1.0 | 1.0 | 0.0275 | 0.0000 | +0.0 | 0 |
| `harness_developer` | 9 | 100.0% `[0.7009, 1.0000]` | 1.0 | 1.0 | 1.0 | 0.0303 | 0.0000 | +0.0 | 0 |
| `harness_developer_ext` | 9 | 100.0% `[0.7009, 1.0000]` | 1.0 | 1.0 | 1.0 | 0.0295 | 0.0148 | +0.0 | 0 |

All paired bootstrap comparisons against `upstream_default` recorded `mean_delta=0.0`, `95% CI=[0.0, 0.0]`, and `p_value_two_sided=1.0` across `n_paired_tasks=3`.
