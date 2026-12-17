#!/usr/bin/env python3
"""Check or report upstream mini-swe-agent updates relative to Volt's fork base."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import typer

UPSTREAM_URL = "https://github.com/SWE-agent/mini-swe-agent.git"
VOLT_TOUCHPOINTS = (
    "pyproject.toml",
    "src/minisweagent/agents/__init__.py",
    "src/minisweagent/models/litellm_model.py",
    "src/minisweagent/models/portkey_model.py",
    "src/minisweagent/models/portkey_response_model.py",
)

app = typer.Typer(add_completion=False, help="Check upstream SWE-agent/mini-swe-agent synchronization status.")


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=check,
    )


def ensure_upstream_remote(repo: Path, remote_name: str, upstream_url: str) -> None:
    if _git(repo, "remote", "get-url", remote_name, check=False).returncode != 0:
        _git(repo, "remote", "add", remote_name, upstream_url)


@app.command()
def check(
    repo: Path = typer.Option(Path("."), "--repo", help="Git repository root."),
    remote: str = typer.Option("upstream", "--remote", help="Upstream git remote name."),
    upstream_url: str = typer.Option(UPSTREAM_URL, "--upstream-url", help="Upstream git URL if remote is missing."),
    branch: str = typer.Option("main", "--branch", help="Upstream branch to compare."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON report."),
) -> None:
    """Fetch upstream and summarize pending commits and Volt touchpoint overlaps."""
    root = repo.resolve()
    ensure_upstream_remote(root, remote, upstream_url)
    _git(root, "fetch", remote, branch)

    ref = f"{remote}/{branch}"
    head_sha = _git(root, "rev-parse", "HEAD").stdout.strip()
    upstream_sha = _git(root, "rev-parse", ref).stdout.strip()
    merge_base = _git(root, "merge-base", "HEAD", ref).stdout.strip()

    commits_raw = _git(root, "log", "--oneline", f"HEAD..{ref}").stdout.strip()
    commits = [line for line in commits_raw.splitlines() if line.strip()]
    changed_raw = _git(root, "diff", "--name-only", f"{merge_base}..{ref}").stdout.strip()
    changed_files = [line for line in changed_raw.splitlines() if line.strip()]
    overlapping = [path for path in VOLT_TOUCHPOINTS if path in set(changed_files)]

    report = {
        "head": head_sha,
        "upstream_ref": ref,
        "upstream_sha": upstream_sha,
        "merge_base": merge_base,
        "commits_behind": len(commits),
        "pending_commits": commits,
        "changed_files": changed_files,
        "volt_touchpoint_overlaps": overlapping,
    }
    if json_output:
        typer.echo(json.dumps(report, indent=2))
        return

    typer.echo(f"HEAD={head_sha[:8]} merge-base={merge_base[:8]} {ref}={upstream_sha[:8]}")
    typer.echo(f"Pending upstream commits: {len(commits)}")
    if overlapping:
        typer.echo(f"Touchpoint overlaps: {', '.join(overlapping)}")


if __name__ == "__main__":
    app()
