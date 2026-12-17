---
name: empirical-ablation
description: Run controlled harness or extension ablations against the upstream baseline with statistical confidence intervals and integrity scans.
allowed-tools: bash read_file
---

# Empirical Ablation Checklist

1. Define one baseline variant (`upstream_default` or `harness_minimal`) and change only one factor per treatment variant.
2. Pin model parameters, reasoning effort, and random seed (`seed=42`).
3. Run multiple independent attempts (`k >= 3`) when measuring reliability (`pass@k`, `pass^k`, and Wilson 95% CIs).
4. Inspect `mean_extension_overhead_ms`, `extension_prompt_token_overhead`, `cost_per_successful_task`, and `integrity_flag_count`.
5. Never report benchmark gains without paired bootstrap uncertainty bounds and clean `TrajectoryIntegrityScanner` results.
