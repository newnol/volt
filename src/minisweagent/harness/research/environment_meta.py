"""Deterministic experiment metadata and reproducibility manifest capture."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import platform
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from minisweagent import __version__
from minisweagent.harness.security import SecretRedactor

_TRACKED_PACKAGES = (
    "litellm",
    "openai",
    "pydantic",
    "jinja2",
    "typer",
    "jsonschema",
    "pyyaml",
    "rich",
)


class ReproducibilityManifest(BaseModel):
    """Pinned environment, code, and configuration fingerprint for empirical runs."""

    experiment_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_utc: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    config_sha256: str
    git_commit: str = "unknown"
    git_dirty: bool = False
    python_version: str = Field(default_factory=lambda: sys.version.split()[0])
    platform_system: str = Field(default_factory=platform.system)
    platform_machine: str = Field(default_factory=platform.machine)
    platform_release: str = Field(default_factory=platform.release)
    mini_swe_agent_version: str = __version__
    package_versions: dict[str, str] = Field(default_factory=dict)
    backend_metadata: dict[str, Any] = Field(default_factory=dict)
    seed: int = 42


def _git_info(cwd: Path) -> tuple[str, bool]:
    try:
        commit = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "-C", str(cwd), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
        ).stdout.strip()
        return commit, bool(status)
    except Exception:
        return "unknown", False


def capture_reproducibility_manifest(
    cwd: Path,
    config: dict[str, Any],
    *,
    experiment_id: str = "",
    seed: int = 42,
    backend_metadata: dict[str, Any] | None = None,
) -> ReproducibilityManifest:
    """Capture deterministic config digest, git provenance, and dependency versions."""
    redacted_cfg = SecretRedactor().redact(config)
    canonical = json.dumps(redacted_cfg, sort_keys=True, default=str)
    cfg_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    git_commit, git_dirty = _git_info(cwd)

    pkg_versions: dict[str, str] = {}
    for pkg in _TRACKED_PACKAGES:
        try:
            pkg_versions[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            continue

    return ReproducibilityManifest(
        experiment_id=experiment_id or uuid.uuid4().hex[:12],
        config_sha256=cfg_hash,
        git_commit=git_commit,
        git_dirty=git_dirty,
        package_versions=pkg_versions,
        backend_metadata=backend_metadata or {},
        seed=seed,
    )
