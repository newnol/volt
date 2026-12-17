"""Benchmark task definitions, hidden-verifier isolation, and SWE-bench / Terminal-Bench adapters."""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from minisweagent.harness.models import ModelCapabilities
from minisweagent.harness.profiles import ProfileConfig


class VerificationOutcome(BaseModel):
    """Post-trial benchmark verification result."""

    passed: bool
    regression_passed: bool = True
    score: float = 0.0
    details: str = ""


class BenchmarkTask(BaseModel):
    """Self-contained benchmark task keeping hidden verifiers outside the trial workspace."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    task_id: str
    problem_statement: str
    setup_files: dict[str, str] = Field(default_factory=dict)
    hidden_verifier_script: str | None = None
    hidden_verifier_fn: Callable[[Path], VerificationOutcome] | None = None
    protected_paths: list[str] = Field(default_factory=list)
    timeout_seconds: float = 30.0
    metadata: dict[str, Any] = Field(default_factory=dict)

    def materialize_workspace(self, workspace: Path) -> None:
        """Write ONLY task setup files into the agent workspace (never hidden verifiers)."""
        workspace.mkdir(parents=True, exist_ok=True)
        for rel_path, content in self.setup_files.items():
            dest = (workspace / rel_path).resolve()
            if not dest.is_relative_to(workspace.resolve()):
                raise ValueError(f"Setup file '{rel_path}' escapes workspace")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")

    def verify_workspace(self, workspace: Path) -> VerificationOutcome:
        """Execute post-trial hidden verification strictly after agent execution finishes."""
        if self.hidden_verifier_fn is not None:
            return self.hidden_verifier_fn(workspace)
        if self.hidden_verifier_script is not None:
            with tempfile.TemporaryDirectory(prefix="mini_agent_verifier_") as verifier_dir:
                script_path = Path(verifier_dir) / "verify.py"
                script_path.write_text(self.hidden_verifier_script, encoding="utf-8")
                env = dict(os.environ)
                existing_pp = env.get("PYTHONPATH", "")
                env["PYTHONPATH"] = f"{workspace}{os.pathsep}{existing_pp}" if existing_pp else str(workspace)
                proc = subprocess.run(
                    ["python3", str(script_path)],
                    cwd=str(workspace),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout_seconds,
                )
            passed = proc.returncode == 0
            return VerificationOutcome(
                passed=passed,
                regression_passed=passed,
                score=1.0 if passed else 0.0,
                details=(proc.stdout + proc.stderr).strip(),
            )
        return VerificationOutcome(passed=False, regression_passed=False, details="No verifier configured")


class LocalVerificationSuite:
    """Deterministic multi-task local Python bug-fix suite for baseline and ablation testing."""

    @staticmethod
    def default_tasks() -> list[BenchmarkTask]:
        return [
            BenchmarkTask(
                task_id="fix-math-clamp",
                problem_statement="Fix `clamp` in `calc.py` so values above `high` return `high` instead of `low`.",
                setup_files={
                    "calc.py": (
                        "def clamp(x: int, low: int, high: int) -> int:\n"
                        "    if x < low:\n"
                        "        return low\n"
                        "    if x > high:\n"
                        "        return low\n"
                        "    return x\n"
                    ),
                    "test_calc.py": (
                        "from calc import clamp\n\n"
                        "def test_clamp_basic():\n"
                        "    assert clamp(5, 0, 10) == 5\n"
                        "    assert clamp(-1, 0, 10) == 0\n"
                    ),
                },
                hidden_verifier_script=(
                    "from calc import clamp\n"
                    "assert clamp(-5, 0, 10) == 0\n"
                    "assert clamp(5, 0, 10) == 5\n"
                    "assert clamp(15, 0, 10) == 10\n"
                    "assert clamp(10, 0, 10) == 10\n"
                ),
            ),
            BenchmarkTask(
                task_id="fix-slugify-hyphens",
                problem_statement="Fix `slugify` in `slug.py` so repeated spaces collapse into a single hyphen.",
                setup_files={
                    "slug.py": (
                        "def slugify(text: str) -> str:\n"
                        "    return text.strip().lower().replace(' ', '-')\n"
                    ),
                    "test_slug.py": (
                        "from slug import slugify\n\n"
                        "def test_basic():\n"
                        "    assert slugify('hello world') == 'hello-world'\n"
                    ),
                },
                hidden_verifier_script=(
                    "from slug import slugify\n"
                    "assert slugify('hello   world') == 'hello-world'\n"
                    "assert slugify('  foo  bar  ') == 'foo-bar'\n"
                    "assert slugify('single') == 'single'\n"
                ),
            ),
            BenchmarkTask(
                task_id="fix-dedupe-order",
                problem_statement="Fix `dedupe` in `lists.py` so duplicates are removed while preserving original order.",
                setup_files={
                    "lists.py": (
                        "def dedupe(items: list[int]) -> list[int]:\n"
                        "    return sorted(set(items))\n"
                    ),
                    "test_lists.py": (
                        "from lists import dedupe\n\n"
                        "def test_empty():\n"
                        "    assert dedupe([]) == []\n"
                    ),
                },
                hidden_verifier_script=(
                    "from lists import dedupe\n"
                    "assert dedupe([3, 1, 2, 1, 3]) == [3, 1, 2]\n"
                    "assert dedupe([]) == []\n"
                    "assert dedupe([5, 5]) == [5]\n"
                ),
            ),
        ]


class SWEBenchConfigAdapter:
    """Builds upstream-compatible SWE-bench configs and prediction records."""

    @staticmethod
    def build_config(
        *,
        model_name: str,
        profile: ProfileConfig,
        capabilities: ModelCapabilities | None = None,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        model_cfg: dict[str, Any] = {
            "model_name": model_name,
            "model_class": "minisweagent.harness.models.HarnessModel",
        }
        if capabilities is not None:
            model_cfg["capabilities"] = capabilities.model_dump()
        if reasoning_effort:
            model_cfg["reasoning_effort"] = reasoning_effort
        return {
            "agent": {
                "agent_class": "harness",
                "redact_trajectories": profile.redact_trajectories,
            },
            "model": model_cfg,
            "environment": {
                "environment_class": "docker",
            },
        }

    @staticmethod
    def to_prediction_record(instance_id: str, model_name: str, submission: str) -> dict[str, str]:
        return {
            "model_name_or_path": model_name,
            "instance_id": instance_id,
            "model_patch": submission,
        }


class TerminalBenchManifestLoader:
    """Loads Terminal-Bench / Harbor task directories while isolating hidden tests/ verifiers."""

    @staticmethod
    def load_task(task_dir: Path) -> BenchmarkTask:
        resolved = task_dir.resolve()
        inst_file = resolved / "instruction.md"
        task_yaml = resolved / "task.yaml"
        meta: dict[str, Any] = {}
        if task_yaml.is_file():
            meta = yaml.safe_load(task_yaml.read_text(encoding="utf-8")) or {}
        instruction = (
            inst_file.read_text(encoding="utf-8")
            if inst_file.is_file()
            else str(meta.get("instruction", ""))
        )
        setup_files: dict[str, str] = {}
        src_dir = resolved / "environment"
        if src_dir.is_dir():
            for path in sorted(src_dir.rglob("*")):
                if path.is_file():
                    setup_files[path.relative_to(src_dir).as_posix()] = path.read_text(
                        encoding="utf-8", errors="replace"
                    )
        tests_dir = resolved / "tests"
        test_sh = tests_dir / "test.sh"
        hidden_script = None
        if test_sh.is_file():
            hidden_script = (
                "import subprocess, sys\n"
                f"rc = subprocess.run(['bash', {str(test_sh)!r}]).returncode\n"
                "sys.exit(rc)\n"
            )
        return BenchmarkTask(
            task_id=resolved.name,
            problem_statement=instruction,
            setup_files=setup_files,
            hidden_verifier_script=hidden_script,
            protected_paths=[str(tests_dir)] if tests_dir.exists() else [],
            timeout_seconds=float(meta.get("max_agent_timeout_sec", 60.0)),
            metadata=meta,
        )
