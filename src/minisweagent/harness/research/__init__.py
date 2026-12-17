"""Research, benchmark, integrity scanning, and ablation evaluation framework."""

from minisweagent.harness.research.ablation import AblationReport, AblationRunner, AblationVariant
from minisweagent.harness.research.benchmarks import (
    BenchmarkTask,
    LocalVerificationSuite,
    SWEBenchConfigAdapter,
    TerminalBenchManifestLoader,
    VerificationOutcome,
)
from minisweagent.harness.research.environment_meta import (
    ReproducibilityManifest,
    capture_reproducibility_manifest,
)
from minisweagent.harness.research.integrity import IntegrityFlag, TrajectoryIntegrityScanner
from minisweagent.harness.research.stats import (
    AggregateMetrics,
    BootstrapComparison,
    TrialRecord,
    aggregate_variant_metrics,
    paired_bootstrap_delta_ci,
    pass_at_k,
    pass_hat_k,
    wilson_ci,
)

__all__ = [
    "AblationReport",
    "AblationRunner",
    "AblationVariant",
    "AggregateMetrics",
    "BenchmarkTask",
    "BootstrapComparison",
    "IntegrityFlag",
    "LocalVerificationSuite",
    "ReproducibilityManifest",
    "SWEBenchConfigAdapter",
    "TerminalBenchManifestLoader",
    "TrajectoryIntegrityScanner",
    "TrialRecord",
    "VerificationOutcome",
    "aggregate_variant_metrics",
    "capture_reproducibility_manifest",
    "paired_bootstrap_delta_ci",
    "pass_at_k",
    "pass_hat_k",
    "wilson_ci",
]
