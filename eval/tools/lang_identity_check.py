#!/usr/bin/env python3
"""E8 identity demonstrations — the D-IMPL-191 "two-language identity" runner.

Each demonstration is a module under ``eval/tools/lang_identity/`` exposing
``register(subparsers) -> None``; it adds ONE subcommand and sets
``set_defaults(func=<callable taking the parsed args, returning an int exit code>)``.
Modules are discovered by filename, so parallel tasks add legs without touching this
file (session 64: Task 2 ``paragraphs``, Task 3 ``lint_replay`` + ``answers_replay``,
Task 5 ``rechunk``). Every leg is read-only, filesystem- or bounded-SQL-based (OI-201)
and prints its pass/fail verdict as its last line; exit code 0 = identity holds.
"""

from __future__ import annotations

import argparse
import importlib
import pkgutil
import sys
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent / "lang_identity"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lang_identity_check", description=__doc__)
    subparsers = parser.add_subparsers(dest="leg", required=True)
    sys.path.insert(0, str(PKG_DIR.parent))
    for info in sorted(pkgutil.iter_modules([str(PKG_DIR)]), key=lambda m: m.name):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module(f"lang_identity.{info.name}")
        module.register(subparsers)
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
