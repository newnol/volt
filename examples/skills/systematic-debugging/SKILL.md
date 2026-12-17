---
name: systematic-debugging
description: Reproduce a bug, isolate root cause via minimal test, apply targeted fix, and verify regression tests before submitting.
allowed-tools: bash read_file edit_file search_code
---

# Systematic Debugging Workflow

1. Inspect the failing symptom and locate relevant source and test files using `search_code` and `read_file`.
2. Write or run a minimal reproduction command before changing any production file.
3. Identify the root cause rather than masking symptoms.
4. Apply the minimal, clean edit using `edit_file`.
5. Run both the reproduction check and the existing test suite to ensure zero regressions before submitting.
