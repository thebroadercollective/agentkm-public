"""Launcher for the excerpt tool (the package `eval/tools/excerpt/`; plan step M0.8).

    PYTHONPATH=<checkout>/src python eval/tools/excerpt_tool.py cut --help

Puts this directory on the import path (the package and `build_run_manifest` are imported by bare
name, as the tests do) and runs `excerpt.cli.main`. A dry run unless `cut --apply` is given."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from excerpt.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
