# Project Vision: Research-First Extensible Agent Harness

## Purpose

**Volt** (`1 V = 1 J/C`) evolves `mini-swe-agent` into a minimal, Python-native, research-first extensible agent harness inspired by Pi's extension philosophy (`badlogic/pi-mono`) and informed by empirical harness evaluation findings (`harness-hub/harness-leaderboard`).

## Core Thesis

1. **Minimal Core, Composable Extensions**: The core agent loop stays small (~200 lines), deterministic, and easy to reason about. When extensions, skills, and custom tools are disabled (`minimal` profile), the harness behaves identically to upstream `mini-swe-agent`.
2. **Empirical Rigor Over Feature Bloat**: Every added capability—skills, custom tools, context compression, MCP servers, or guardrails—introduces potential latency, token overhead, or prompt-prefix instability. No extension is assumed beneficial without controlled ablation experiments measuring solve rate, token consumption, cost per solved task, reliability across repeated attempts (`pass@k` / `pass^k`), and extension overhead.
3. **Explicit Security & Trust Boundaries**: Extensions, project skills, and MCP servers carry executable authority. Project-level capabilities require explicit trust, execution environments scrub ambient host secrets unless explicitly forwarded, external MCP outputs are framed as untrusted data, and exported logs/sessions undergo mandatory secret redaction.
4. **Upstream Synchronization**: New harness capabilities live under `minisweagent.harness` and `volt` via composition against upstream `Model`, `Environment`, and `Agent` protocols, keeping merges from `SWE-agent/mini-swe-agent` clean.
