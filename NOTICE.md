# Attribution and Notices

This project (**Volt**, `https://github.com/newnol/volt`) is forked from and preserves full compatibility with **mini-swe-agent**:

- Repository: https://github.com/SWE-agent/mini-swe-agent
- Baseline Commit: `04d809ceab9df28f9adaed044884180159172930` (`v2.4.6`)
- License: MIT License (`LICENSE.md`)
- Copyright (c) 2025 Kilian A. Lieret and Carlos E. Jimenez

## Architectural Inspiration

The extension system, lifecycle hooks, `SKILL.md` lazy discovery, append-only JSONL tree sessions, project trust model, and optional MCP integration are inspired by **Pi** (`pi-mono`):

- Repository: https://github.com/badlogic/pi-mono
- Reference Commit: `8931f28e272c848a624c7530b0be3631dbb305bb`
- License: MIT License — Copyright (c) 2026 Earendil Inc.

All new Python modules in `src/minisweagent/harness/` and `src/volt/` are original Python implementations designed for empirical research and upstream compatibility; no TypeScript source code from `pi-mono` was copied verbatim.

The benchmark conformity, strict context-window clamping, and trajectory integrity scanning concepts are informed by **Harness Leaderboard** (`harness-hub/harness-leaderboard`, Apache-2.0).
