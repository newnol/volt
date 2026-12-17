"""CLI entrypoint wrapper keeping JSON/headless output clean before importing minisweagent."""

from __future__ import annotations

import os
import sys

if any(flag in sys.argv for flag in ("--json", "--json-stream", "--headless")):
    os.environ.setdefault("MSWEA_SILENT_STARTUP", "1")
    os.environ.setdefault("MSWEA_CONFIGURED", "true")

from minisweagent.harness.cli import app

__all__ = ["app"]

if __name__ == "__main__":
    app()
