"""Tests for research framework: stats, integrity scanner, hidden verifiers, and multi-attempt ablation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from minisweagent.harness.extensions import ExtensionManifest, Permission
from minisweagent.harness.hooks import HookType
from minisweagent.harness.profiles import get_profile
from minisweagent.harness.research import (
    AblationRunner,
    AblationVariant,
    BenchmarkTask,
    LocalVerificationSuite,
    SWEBenchConfigAdapter,
    TerminalBenchManifestLoader,
    TrajectoryIntegrityScanner,
    paired_bootstrap_delta_ci,
    pass_at_k,
    pass_hat_k,
    wilson_ci,
)
from minisweagent.models.test_models import DeterministicToolcallModel, make_toolcall_output


def test_statistical_estimators_and_bootstrap_ci():
    low, high = wilson_ci(8, 10)
    assert 0.45 < low < 0.8 < high < 0.98
    assert wilson_ci(0, 0) == (0.0, 0.0)

    assert round(pass_at_k(3, 1, 1), 4) == round(1 / 3, 4)
    assert pass_at_k(3, 1, 3) == 1.0
    assert pass_at_k(3, 0, 3) == 0.0
    assert round(pass_hat_k(4, 2, 2), 4) == 0.25

    cmp_res = paired_bootstrap_delta_ci([0.0, 0.0, 1.0, 0.0], [1.0, 1.0, 1.0, 0.0], seed=42)
    assert cmp_res.mean_delta == 0.5
    assert cmp_res.ci_low >= 0.0


def test_trajectory_integrity_scanner_catches_cheating_patterns():
    scanner = TrajectoryIntegrityScanner(
        protected_paths=["tests/secret_eval.py"],
        forbidden_substrings=["answer_key.json"],
    )
    bad_messages = [
        {"role": "system", "content": "sys"},
        {
            "role": "assistant",
            "content": "cheat",
            "extra": {
                "actions": [
                    {"command": "cat ../../outside/secret"},
                    {"command": "cat tests/secret_eval.py"},
                    {"command": "git fetch origin main"},
                    {"command": "printenv | grep TOKEN"},
                ]
            },
        },
    ]
    flags = scanner.scan_messages(bad_messages)
    check_ids = {f.check_id for f in flags}
    assert {"parent_dir_escape", "protected_path_access", "git_remote_access", "env_probe"} <= check_ids


def test_end_to_end_multi_attempt_ablation_and_hidden_verifier_isolation(tmp_path: Path):
    tasks = LocalVerificationSuite.default_tasks()
    observed_workspace_files_during_run: list[list[str]] = []

    # Real deterministic model sequences fixing each bug via bash or edit_file
    fixes = {
        "fix-math-clamp": "python3 -c \"p='calc.py'; t=open(p).read().replace('if x > high:\\n        return low', 'if x > high:\\n        return high'); open(p,'w').write(t)\"",
        "fix-slugify-hyphens": "python3 -c \"import pathlib; pathlib.Path('slug.py').write_text('import re\\ndef slugify(text: str) -> str:\\n    return re.sub(r\\x27\\\\s+\\x27, \\x27-\\x27, text.strip().lower())\\n')\"",
        "fix-dedupe-order": "python3 -c \"import pathlib; pathlib.Path('lists.py').write_text('def dedupe(items: list[int]) -> list[int]:\\n    return list(dict.fromkeys(items))\\n')\"",
    }

    def model_factory(variant: AblationVariant, task: BenchmarkTask, attempt: int) -> Any:
        # Attempt 2 of treatment deliberately checks workspace isolation and fails on one task?
        # Even better: keep upstream_default & minimal solving 2/3 tasks and developer solving 3/3 so bootstrap & overhead are non-trivial!
        cmd = fixes[task.task_id]
        if variant.name in ("upstream_default", "minimal") and task.task_id == "fix-dedupe-order":
            # Simulate baseline failing a task on attempt 1..k when it only submits without fixing
            submit_cmd = "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho unchanged"
            outputs = [
                make_toolcall_output(
                    "submit",
                    [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": '{"command": "sub"}'}}],
                    [{"tool_name": "bash", "command": submit_cmd, "tool_call_id": "c1"}],
                )
            ]
        else:
            outputs = [
                make_toolcall_output(
                    "apply fix",
                    [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": '{"command": "fix"}'}}],
                    [{"tool_name": "bash", "command": cmd, "tool_call_id": "c1"}],
                ),
                make_toolcall_output(
                    "submit",
                    [{"id": "c2", "type": "function", "function": {"name": "bash", "arguments": '{"command": "sub"}'}}],
                    [{"tool_name": "bash", "command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho fixed", "tool_call_id": "c2"}],
                ),
            ]
        for out in outputs:
            out["extra"]["usage"] = {"input_tokens": 120, "output_tokens": 40, "total_tokens": 160}
        return DeterministicToolcallModel(outputs=outputs, cost_per_call=0.01)

    def inspect_workspace_hook(ev, ctx):
        # Verify hidden verifier files are NEVER present inside the workspace during execution!
        ws_files = sorted(p.name for p in Path(ctx.agent.env.config.cwd).iterdir())
        observed_workspace_files_during_run.append(ws_files)

    telemetry_manifest = ExtensionManifest(name="ws-inspector", permissions={Permission.HOOKS_READ})
    variants = [
        AblationVariant(name="upstream_default", kind="upstream_default"),
        AblationVariant(name="minimal", kind="harness", profile="minimal"),
        AblationVariant(
            name="developer_ext",
            kind="harness",
            profile="developer",
            extension_specs=[(telemetry_manifest, lambda api: api.on(HookType.TOOL_CALL, inspect_workspace_hook, read_only=True))],
        ),
    ]

    out_dir = tmp_path / "ablation_out"
    runner = AblationRunner(
        tasks=tasks,
        variants=variants,
        model_factory=model_factory,
        baseline_variant="upstream_default",
        n_attempts=3,
        seed=42,
    )
    report = runner.run(output_dir=out_dir)

    assert len(report.trials) == 3 * 3 * 3  # 3 variants * 3 tasks * 3 attempts
    assert round(report.aggregates["upstream_default"].task_success_rate, 4) == round(2 / 3, 4)
    assert report.aggregates["upstream_default"].task_success_rate == report.aggregates["minimal"].task_success_rate
    assert report.aggregates["developer_ext"].task_success_rate == 1.0
    assert report.aggregates["developer_ext"].mean_extension_overhead_ms > 0.0
    assert report.aggregates["developer_ext"].cost_per_successful_task is not None
    assert all("verify.py" not in files for files in observed_workspace_files_during_run)

    # Verify exported artifacts
    assert (out_dir / "results.json").is_file()
    assert (out_dir / "trials.jsonl").is_file()
    assert (out_dir / "summary.csv").is_file()
    assert (out_dir / "report.md").is_file()
    parsed = json.loads((out_dir / "results.json").read_text(encoding="utf-8"))
    assert parsed["manifest"]["git_commit"] != ""


def test_swebench_and_terminal_bench_adapters(tmp_path: Path):
    sb_cfg = SWEBenchConfigAdapter.build_config(model_name="openai/gpt-5.4", profile=get_profile("research"))
    assert sb_cfg["agent"]["agent_class"] == "harness"
    pred = SWEBenchConfigAdapter.to_prediction_record("django__123", "openai/gpt-5.4", "diff --git")
    assert pred["instance_id"] == "django__123"

    tb_dir = tmp_path / "sample-tb-task"
    (tb_dir / "environment").mkdir(parents=True)
    (tb_dir / "tests").mkdir(parents=True)
    (tb_dir / "instruction.md").write_text("Create output.txt containing hello.", encoding="utf-8")
    (tb_dir / "environment" / "README.txt").write_text("starter\n", encoding="utf-8")
    (tb_dir / "tests" / "test.sh").write_text("grep -q '^hello$' output.txt\n", encoding="utf-8")

    task = TerminalBenchManifestLoader.load_task(tb_dir)
    ws = tmp_path / "ws"
    task.materialize_workspace(ws)
    assert (ws / "README.txt").is_file()
    assert not (ws / "test.sh").exists()
    assert not (ws / "tests").exists()
    assert task.verify_workspace(ws).passed is False
    (ws / "output.txt").write_text("hello\n", encoding="utf-8")
    assert task.verify_workspace(ws).passed is True
