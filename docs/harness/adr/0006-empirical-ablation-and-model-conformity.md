# ADR 0006: Empirical Ablation Framework and Model Conformity

- **Status**: Accepted
- **Date**: 2026-12-17

## Context
Comparing harnesses or extensions across single runs without confidence intervals, hidden verifier isolation, or uniform model settings yields misleading conclusions (as documented by `harness-hub/harness-leaderboard`).

## Decision
Build `minisweagent.harness.research` with:
1. Isolated post-trial hidden verifiers (kept outside agent workspaces during execution) and `TrajectoryIntegrityScanner` checks.
2. Multi-attempt (`k` trials) execution capturing `ReproducibilityManifest` (SHA-256 config hash, git commit, Python/package versions, seed) and computing Wilson 95% CIs, paired bootstrap delta CIs, `pass@k`, `pass^k`, cost per solved task, and measured extension latency/token overhead.
3. Explicit `ModelCapabilities` (`context_window`, `max_output_tokens`, `strict_window`, `input_modalities`, `reasoning_effort`) so runs across models and endpoints stay uniform and avoid strict-window rejections.

## Consequences
- Every extension, skill, or context strategy can be empirically validated against the upstream `DefaultAgent` baseline.
