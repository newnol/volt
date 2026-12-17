# ADR 0004: Append-Only JSONL Tree Sessions and Mandatory Secret Redaction

- **Status**: Accepted
- **Date**: 2026-12-17

## Context
Upstream `mini-swe-agent` saves flat `.traj.json` snapshots at the end of steps, which lack branching, checkpoints, non-destructive context edits, and secret scrubbing before export.

## Decision
Implement `SessionManager` backed by append-only JSONL files where line 0 is a `SessionHeader` (including a redacted `config_snapshot`) and subsequent entries form a tree via `id` and `parent_id`. Non-destructive `compaction` (`first_kept_entry_id`) and `context_edit` entries rewrite model-facing context on active-branch reconstruction while preserving full raw history for replay and auditing. All session exports and trajectories (`mini-swe-agent-1.1` and `atif` formats) pass through `SecretRedactor` by default.

## Consequences
- Supports resume, step-by-step replay, branching/forking, checkpoints, and dual trajectory formats without losing historical ground truth.
- Prevents accidental leakage of API keys, bearer tokens, or host env secrets in shared trajectories.
