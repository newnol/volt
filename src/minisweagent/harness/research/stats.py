"""Statistical metrics, confidence intervals, pass@k/pass^k, and paired bootstrap comparisons."""

from __future__ import annotations

import math
import random
from statistics import NormalDist
from typing import Any

from pydantic import BaseModel, Field


def wilson_ci(successes: int, total: int, confidence: float = 0.95) -> tuple[float, float]:
    """Wilson score interval for binomial proportions (safe on 0% and 100%)."""
    if total <= 0:
        return (0.0, 0.0)
    z = NormalDist().inv_cdf(0.5 + confidence / 2.0)
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def pass_at_k(n: int, c: int, k: int) -> float:
    """Unbiased pass@k estimator: 1 - comb(n - c, k) / comb(n, k)."""
    if n <= 0 or k <= 0 or c <= 0:
        return 0.0
    effective_k = min(k, n)
    if n - c < effective_k:
        return 1.0
    return 1.0 - (math.comb(n - c, effective_k) / math.comb(n, effective_k))


def pass_hat_k(n: int, c: int, k: int) -> float:
    """Consistency reliability estimator pass^k = (c / n) ** k across repeated attempts."""
    if n <= 0 or k <= 0:
        return 0.0
    return (c / n) ** min(k, n)


class TrialRecord(BaseModel):
    """Per-(variant, task, attempt) measurement record."""

    experiment_id: str
    variant_name: str
    task_id: str
    attempt: int
    passed: bool
    regression_passed: bool = True
    exit_status: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    model_calls: int = 0
    tool_calls: int = 0
    wall_time_seconds: float = 0.0
    cost_usd: float = 0.0
    context_tokens_peak: int = 0
    extension_overhead_ms: float = 0.0
    initial_prompt_tokens: int = 0
    had_error: bool = False
    had_timeout: bool = False
    integrity_flags: list[dict[str, Any]] = Field(default_factory=list)


class AggregateMetrics(BaseModel):
    """Summary empirical statistics for one harness/model variant."""

    variant_name: str
    n_tasks: int
    n_attempts_per_task: int
    n_trials: int
    task_success_rate: float
    success_ci_95: tuple[float, float]
    pass_at_1: float
    pass_at_k: float
    pass_hat_k: float
    k_value: int
    regression_pass_rate: float
    mean_input_tokens: float
    mean_output_tokens: float
    mean_model_calls: float
    mean_wall_time_s: float
    cost_per_task: float
    cost_per_successful_task: float | None
    mean_peak_context_tokens: float
    mean_extension_overhead_ms: float
    mean_initial_prompt_tokens: float
    extension_prompt_token_overhead: float = 0.0
    error_rate: float
    timeout_rate: float
    integrity_flag_count: int


class BootstrapComparison(BaseModel):
    """Seeded paired bootstrap comparison against baseline."""

    baseline_name: str
    treatment_name: str
    metric: str
    mean_delta: float
    ci_low: float
    ci_high: float
    p_value_two_sided: float
    n_paired_tasks: int
    seed: int


def paired_bootstrap_delta_ci(
    baseline_scores: list[float],
    treatment_scores: list[float],
    *,
    baseline_name: str = "baseline",
    treatment_name: str = "treatment",
    metric: str = "success_rate",
    n_resamples: int = 5000,
    seed: int = 42,
) -> BootstrapComparison:
    """Compute paired bootstrap confidence interval for mean(treatment - baseline)."""
    if len(baseline_scores) != len(treatment_scores) or not baseline_scores:
        raise ValueError("Paired bootstrap requires non-empty equal-length score lists.")
    deltas = [t - b for b, t in zip(baseline_scores, treatment_scores)]
    n = len(deltas)
    observed = sum(deltas) / n
    rng = random.Random(seed)
    boot_means: list[float] = []
    for _ in range(n_resamples):
        sample = [deltas[rng.randrange(n)] for _ in range(n)]
        boot_means.append(sum(sample) / n)
    boot_means.sort()
    low_idx = max(0, int(0.025 * n_resamples))
    high_idx = min(n_resamples - 1, int(0.975 * n_resamples))
    # Two-sided bootstrap p-value relative to zero delta
    pos = sum(1 for x in boot_means if x >= 0.0) / n_resamples
    neg = sum(1 for x in boot_means if x <= 0.0) / n_resamples
    p_val = min(1.0, 2.0 * min(pos, neg))
    return BootstrapComparison(
        baseline_name=baseline_name,
        treatment_name=treatment_name,
        metric=metric,
        mean_delta=observed,
        ci_low=boot_means[low_idx],
        ci_high=boot_means[high_idx],
        p_value_two_sided=p_val,
        n_paired_tasks=n,
        seed=seed,
    )


def aggregate_variant_metrics(variant_name: str, trials: list[TrialRecord]) -> AggregateMetrics:
    """Aggregate TrialRecord entries into AggregateMetrics with uncertainty intervals."""
    if not trials:
        raise ValueError(f"No trials recorded for variant '{variant_name}'")
    by_task: dict[str, list[TrialRecord]] = {}
    for t in trials:
        by_task.setdefault(t.task_id, []).append(t)

    n_trials = len(trials)
    n_tasks = len(by_task)
    max_k = max(len(ts) for ts in by_task.values())
    successes = sum(1 for t in trials if t.passed)
    reg_successes = sum(1 for t in trials if t.regression_passed)

    p_at_1 = sum(pass_at_k(len(ts), sum(1 for x in ts if x.passed), 1) for ts in by_task.values()) / n_tasks
    p_at_k = sum(pass_at_k(len(ts), sum(1 for x in ts if x.passed), max_k) for ts in by_task.values()) / n_tasks
    p_hat_k = sum(pass_hat_k(len(ts), sum(1 for x in ts if x.passed), max_k) for ts in by_task.values()) / n_tasks

    total_cost = sum(t.cost_usd for t in trials)
    return AggregateMetrics(
        variant_name=variant_name,
        n_tasks=n_tasks,
        n_attempts_per_task=max_k,
        n_trials=n_trials,
        task_success_rate=successes / n_trials,
        success_ci_95=wilson_ci(successes, n_trials),
        pass_at_1=p_at_1,
        pass_at_k=p_at_k,
        pass_hat_k=p_hat_k,
        k_value=max_k,
        regression_pass_rate=reg_successes / n_trials,
        mean_input_tokens=sum(t.input_tokens for t in trials) / n_trials,
        mean_output_tokens=sum(t.output_tokens for t in trials) / n_trials,
        mean_model_calls=sum(t.model_calls for t in trials) / n_trials,
        mean_wall_time_s=sum(t.wall_time_seconds for t in trials) / n_trials,
        cost_per_task=total_cost / n_trials,
        cost_per_successful_task=(total_cost / successes) if successes > 0 else None,
        mean_peak_context_tokens=sum(t.context_tokens_peak for t in trials) / n_trials,
        mean_extension_overhead_ms=sum(t.extension_overhead_ms for t in trials) / n_trials,
        mean_initial_prompt_tokens=sum(t.initial_prompt_tokens for t in trials) / n_trials,
        error_rate=sum(1 for t in trials if t.had_error) / n_trials,
        timeout_rate=sum(1 for t in trials if t.had_timeout) / n_trials,
        integrity_flag_count=sum(len(t.integrity_flags) for t in trials),
    )
