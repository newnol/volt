"""Controlled ablation runner comparing upstream baseline vs harness variants."""

from __future__ import annotations

import csv
import tempfile
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from minisweagent.agents.default import DefaultAgent
from minisweagent.environments.local import LocalEnvironment
from minisweagent.harness.backends import SandboxedLocalBackend
from minisweagent.harness.builtin_tools import register_builtin_tools
from minisweagent.harness.context import ContextPipeline, RepoContextProvider, estimate_message_tokens
from minisweagent.harness.core import HarnessAgent
from minisweagent.harness.extensions import ExtensionManifest, ExtensionRuntime
from minisweagent.harness.hooks import HookBus
from minisweagent.harness.profiles import ProfileName, get_profile
from minisweagent.harness.research.benchmarks import BenchmarkTask
from minisweagent.harness.research.environment_meta import (
    ReproducibilityManifest,
    capture_reproducibility_manifest,
)
from minisweagent.harness.research.integrity import TrajectoryIntegrityScanner
from minisweagent.harness.research.stats import (
    AggregateMetrics,
    BootstrapComparison,
    TrialRecord,
    aggregate_variant_metrics,
    paired_bootstrap_delta_ci,
)
from minisweagent.harness.tools import ToolExecutor, ToolRegistry


class AblationVariant(BaseModel):
    """Single harness configuration variant under empirical evaluation."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str
    kind: Literal["upstream_default", "harness"] = "harness"
    profile: ProfileName = "minimal"
    bash_only: bool | None = None
    enable_extensions: bool | None = None
    enable_skills: bool | None = None
    enable_context_pipeline: bool | None = None
    agent_overrides: dict[str, Any] = Field(default_factory=dict)
    extension_specs: list[tuple[ExtensionManifest, Callable[..., Any]]] = Field(default_factory=list)


class AblationReport(BaseModel):
    """Complete structured output of an ablation study."""

    experiment_id: str
    manifest: ReproducibilityManifest
    baseline_variant: str
    aggregates: dict[str, AggregateMetrics]
    comparisons: list[BootstrapComparison]
    trials: list[TrialRecord]


class AblationRunner:
    """Runs controlled multi-attempt ablation experiments with isolated hidden verifiers."""

    def __init__(
        self,
        *,
        tasks: list[BenchmarkTask],
        variants: list[AblationVariant],
        model_factory: Callable[[AblationVariant, BenchmarkTask, int], Any],
        baseline_variant: str | None = None,
        n_attempts: int = 1,
        seed: int = 42,
        cwd: Path | None = None,
    ) -> None:
        if not tasks or not variants:
            raise ValueError("AblationRunner requires at least one task and one variant.")
        self.tasks = tasks
        self.variants = variants
        self.model_factory = model_factory
        self.baseline_variant = baseline_variant or variants[0].name
        self.n_attempts = max(1, n_attempts)
        self.seed = seed
        self.cwd = (cwd or Path.cwd()).resolve()

    def _run_single_trial(
        self,
        experiment_id: str,
        variant: AblationVariant,
        task: BenchmarkTask,
        attempt: int,
    ) -> TrialRecord:
        with tempfile.TemporaryDirectory(prefix=f"mini_ablation_{task.task_id}_") as trial_root:
            workspace = Path(trial_root) / "workspace"
            task.materialize_workspace(workspace)

            model = self.model_factory(variant, task, attempt)
            t0 = time.perf_counter()
            had_error = False
            had_timeout = False
            exit_status = ""
            ext_overhead_ms = 0.0

            agent_kwargs = {
                "system_template": "You are a helpful assistant that can interact with a computer.",
                "instance_template": "{{task}}",
                **variant.agent_overrides,
            }
            if variant.kind == "upstream_default":
                env = LocalEnvironment(cwd=str(workspace))
                agent: Any = DefaultAgent(model=model, env=env, **agent_kwargs)
                try:
                    info = agent.run(task.problem_statement)
                    exit_status = str(info.get("exit_status", ""))
                except Exception as exc:
                    had_error = True
                    exit_status = type(exc).__name__
                wall_s = time.perf_counter() - t0
                input_tokens = 0
                output_tokens = 0
                total_tokens = 0
                for msg in agent.messages:
                    usage = msg.get("extra", {}).get("usage", {}) if isinstance(msg.get("extra"), dict) else {}
                    input_tokens += int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
                    output_tokens += int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
                    total_tokens += int(usage.get("total_tokens") or 0)
                peak_ctx = estimate_message_tokens(agent.messages)
                tool_calls = sum(len(m.get("extra", {}).get("actions", [])) for m in agent.messages if isinstance(m, dict))
                initial_prompt_tokens = estimate_message_tokens(agent.messages[:2])
            else:
                profile_overrides: dict[str, Any] = {}
                for field_name in ("bash_only", "enable_extensions", "enable_skills", "enable_context_pipeline"):
                    val = getattr(variant, field_name)
                    if val is not None:
                        profile_overrides[field_name] = val
                profile = get_profile(variant.profile, **profile_overrides)

                hook_bus: HookBus | None = None
                runtime: ExtensionRuntime | None = None
                tool_registry: ToolRegistry | None = None
                tool_executor: ToolExecutor | None = None
                context_pipeline: ContextPipeline | None = None

                if profile.enable_extensions or variant.extension_specs:
                    hook_bus = HookBus()
                if not profile.bash_only:
                    tool_registry = ToolRegistry(bash_only=False)
                    register_builtin_tools(tool_registry, workspace_root=workspace)
                    tool_executor = ToolExecutor(tool_registry, non_interactive=True)
                    if hasattr(model, "tool_registry"):
                        model.tool_registry = tool_registry
                if profile.enable_extensions and variant.extension_specs:
                    runtime = ExtensionRuntime(hook_bus=hook_bus, tool_registry=tool_registry)
                    for manifest, factory in variant.extension_specs:
                        runtime.register_inline(manifest, factory)
                    runtime.activate_all()
                if profile.enable_context_pipeline:
                    context_pipeline = ContextPipeline(
                        providers=[RepoContextProvider(workspace, include_git_status=False)],
                        hook_bus=hook_bus,
                    )

                env = (
                    LocalEnvironment(cwd=str(workspace))
                    if profile.backend == "local"
                    else SandboxedLocalBackend(cwd=str(workspace), filesystem_root=workspace)
                )
                agent = HarnessAgent(
                    model=model,
                    env=env,
                    hook_bus=hook_bus,
                    tool_executor=tool_executor,
                    context_pipeline=context_pipeline,
                    **agent_kwargs,
                )
                try:
                    info = agent.run(task.problem_statement)
                    exit_status = str(info.get("exit_status", ""))
                except Exception as exc:
                    had_error = True
                    exit_status = type(exc).__name__
                wall_s = time.perf_counter() - t0
                input_tokens = agent.metrics.tokens.input_tokens
                output_tokens = agent.metrics.tokens.output_tokens
                total_tokens = agent.metrics.tokens.total_tokens
                ext_overhead_ms = agent.metrics.extension_overhead_ms
                peak_ctx = max(agent.metrics.context_tokens_peak, estimate_message_tokens(agent.messages))
                tool_calls = agent.metrics.tool_calls
                had_timeout = agent.metrics.timeouts > 0 or exit_status == "TimeExceeded"
                initial_prompt_tokens = estimate_message_tokens(agent.messages[:2])
                if hasattr(env, "cleanup"):
                    env.cleanup()

            verification = task.verify_workspace(workspace)
            scanner = TrajectoryIntegrityScanner(protected_paths=task.protected_paths)
            flags = [f.model_dump() for f in scanner.scan_messages(agent.messages)]

            return TrialRecord(
                experiment_id=experiment_id,
                variant_name=variant.name,
                task_id=task.task_id,
                attempt=attempt,
                passed=verification.passed,
                regression_passed=verification.regression_passed,
                exit_status=exit_status,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=total_tokens or (input_tokens + output_tokens),
                model_calls=agent.n_calls,
                tool_calls=tool_calls,
                wall_time_seconds=wall_s,
                cost_usd=agent.cost,
                context_tokens_peak=peak_ctx,
                extension_overhead_ms=ext_overhead_ms,
                initial_prompt_tokens=initial_prompt_tokens,
                had_error=had_error or exit_status in ("RepeatedFormatError",),
                had_timeout=had_timeout,
                integrity_flags=flags,
            )

    def run(self, *, output_dir: Path | None = None) -> AblationReport:
        experiment_id = f"exp_{uuid.uuid4().hex[:10]}"
        manifest = capture_reproducibility_manifest(
            self.cwd,
            {
                "variants": [v.model_dump(exclude={"extension_specs"}) for v in self.variants],
                "task_ids": [t.task_id for t in self.tasks],
                "n_attempts": self.n_attempts,
            },
            experiment_id=experiment_id,
            seed=self.seed,
        )

        trials: list[TrialRecord] = []
        for variant in self.variants:
            for task in self.tasks:
                for attempt in range(1, self.n_attempts + 1):
                    trials.append(self._run_single_trial(experiment_id, variant, task, attempt))

        aggregates: dict[str, AggregateMetrics] = {}
        for variant in self.variants:
            v_trials = [t for t in trials if t.variant_name == variant.name]
            aggregates[variant.name] = aggregate_variant_metrics(variant.name, v_trials)

        base_agg = aggregates[self.baseline_variant]
        for agg in aggregates.values():
            agg.extension_prompt_token_overhead = (
                agg.mean_initial_prompt_tokens - base_agg.mean_initial_prompt_tokens
            )

        def _per_task_rates(v_name: str) -> list[float]:
            rates: list[float] = []
            for task in self.tasks:
                ts = [t for t in trials if t.variant_name == v_name and t.task_id == task.task_id]
                rates.append(sum(1 for t in ts if t.passed) / len(ts))
            return rates

        base_scores = _per_task_rates(self.baseline_variant)
        comparisons: list[BootstrapComparison] = []
        for variant in self.variants:
            if variant.name == self.baseline_variant:
                continue
            comparisons.append(
                paired_bootstrap_delta_ci(
                    base_scores,
                    _per_task_rates(variant.name),
                    baseline_name=self.baseline_variant,
                    treatment_name=variant.name,
                    metric="task_success_rate",
                    seed=self.seed,
                )
            )

        report = AblationReport(
            experiment_id=experiment_id,
            manifest=manifest,
            baseline_variant=self.baseline_variant,
            aggregates=aggregates,
            comparisons=comparisons,
            trials=trials,
        )
        if output_dir is not None:
            self.export_report(report, output_dir)
        return report

    @staticmethod
    def export_report(report: AblationReport, output_dir: Path) -> None:
        out = output_dir.resolve()
        out.mkdir(parents=True, exist_ok=True)
        (out / "results.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
        (out / "trials.jsonl").write_text(
            "\n".join(t.model_dump_json() for t in report.trials) + "\n",
            encoding="utf-8",
        )

        with (out / "summary.csv").open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(
                [
                    "variant",
                    "n_trials",
                    "success_rate",
                    "ci95_low",
                    "ci95_high",
                    "pass_at_k",
                    "pass_hat_k",
                    "cost_per_task",
                    "cost_per_solved",
                    "mean_calls",
                    "mean_ext_overhead_ms",
                    "prompt_token_delta",
                ]
            )
            for agg in report.aggregates.values():
                writer.writerow(
                    [
                        agg.variant_name,
                        agg.n_trials,
                        f"{agg.task_success_rate:.4f}",
                        f"{agg.success_ci_95[0]:.4f}",
                        f"{agg.success_ci_95[1]:.4f}",
                        f"{agg.pass_at_k:.4f}",
                        f"{agg.pass_hat_k:.4f}",
                        f"{agg.cost_per_task:.6f}",
                        "" if agg.cost_per_successful_task is None else f"{agg.cost_per_successful_task:.6f}",
                        f"{agg.mean_model_calls:.2f}",
                        f"{agg.mean_extension_overhead_ms:.4f}",
                        f"{agg.extension_prompt_token_overhead:.1f}",
                    ]
                )

        md_lines = [
            f"# Ablation Report ({report.experiment_id})",
            "",
            f"- Git commit: `{report.manifest.git_commit}` (dirty={report.manifest.git_dirty})",
            f"- Config SHA-256: `{report.manifest.config_sha256}`",
            f"- Baseline: `{report.baseline_variant}`",
            "",
            "| Variant | Trials | Success Rate (95% CI) | pass@k | pass^k | Cost/Task | Ext Overhead (ms) | Prompt Token Delta |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for agg in report.aggregates.values():
            md_lines.append(
                f"| `{agg.variant_name}` | {agg.n_trials} | "
                f"{agg.task_success_rate:.1%} [{agg.success_ci_95[0]:.1%}, {agg.success_ci_95[1]:.1%}] | "
                f"{agg.pass_at_k:.1%} | {agg.pass_hat_k:.1%} | ${agg.cost_per_task:.4f} | "
                f"{agg.mean_extension_overhead_ms:.3f} | {agg.extension_prompt_token_overhead:+.1f} |"
            )
        if report.comparisons:
            md_lines.extend(["", "## Paired Bootstrap Deltas vs Baseline", ""])
            for cmp_res in report.comparisons:
                md_lines.append(
                    f"- `{cmp_res.treatment_name}` vs `{cmp_res.baseline_name}`: "
                    f"delta={cmp_res.mean_delta:+.3f}, 95% CI=[{cmp_res.ci_low:+.3f}, {cmp_res.ci_high:+.3f}], "
                    f"p={cmp_res.p_value_two_sided:.4f}"
                )
        (out / "report.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
