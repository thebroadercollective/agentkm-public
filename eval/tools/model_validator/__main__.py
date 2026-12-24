"""``python -m model_validator <subcommand>`` — the one entry point for every E6 tier.

Each tier module defines ``register(sub)`` and is imported HERE. Sibling lanes land their
modules over time, so a missing module is tolerated — but ONLY when it is that module that is
missing: an ImportError raised from INSIDE a merged module (a real bug in a lane's code) must
surface, not be swallowed into "not built yet". That is what the ``exc.name`` test does.

Usage::

    source .venv/bin/activate && set -a && . /etc/km/env && set +a
    export PYTHONPATH=$PWD/src:$PWD/eval/tools
    python -m model_validator soak --run-root … --window w1b-ingestion --arm incumbent \\
        --minutes 120                       # OI-289: before tier 0, writes ONLY soak.json
    python -m model_validator tier0 --run-root … \\
        --window w1b-ingestion --arm incumbent \\
        --dispatch-url "$KM_DISPATCH_URL"
    python -m model_validator arm-register --run-root … --window w1b-ingestion \\
        --arm incumbent --soak-minutes 120 --attestation-json '{…}'   # five keys, see arms.py
    # …or, where an OWNER RULING waived that arm's soak (R11), the mutually exclusive carrier
    # `--soak-waived-by-owner R11` in place of `--soak-minutes` — accepted only for a
    # (window, arm) pair `arms.SOAK_WAIVERS` already carries, and recorded as `soak_waiver`.
    python eval/tools/model_validator/ceiling_probe.py --run-root … --window w1b-ingestion \\
        --arm incumbent --all             # between the incumbent's last leg and pinned_utc

``--aliases`` defaults to ``[extraction].endpoints`` (OI-434, 2026-09-20) — the runline above
carried the literal ``km-extract-1,km-extract-2`` while the machine served two extract engines;
it now serves ONE tensor-parallel engine and the flag follows the config.

``--window`` is an ENUM (`common.WINDOWS`), and it selects the window's PRE-REGISTERED bars file
and scope overlay (`bars.bars_rel` / `bars.overlay_rel`) — one pin, one tag and one frozen pair
per window `[B1]`. `--bars` / `--overlay` exist only to point at a non-canonical copy, which a
CANDIDATE arm and the scorecard both refuse.
"""

from __future__ import annotations

import argparse
import logging
import sys

#: module name -> what it contributes, in the order the subcommands should be listed.
#:
#: `m12`: two entries here are NOT subcommands and are listed on purpose.
#: ``model_validator.scope_scorer`` defines no ``register`` — it is the pure scoring library the
#: scope probe imports, and it is named here so `build_parser` IMPORTS it, which is what makes a
#: real ImportError inside it surface at CLI start-up instead of at the first run. It
#: contributes no subcommand, and a reader looking for ``scope-score`` will not find one.
#: ``model_validator.pack_merge`` is absent for the opposite reason: it carries its OWN
#: ``argparse`` parser and ``main``, and is run as ``python -m model_validator.pack_merge`` — a
#: label-lane tool with no arm, no run root and no bars, deliberately outside this entry point.
TIER_MODULES = (
    "model_validator.tier0",
    "model_validator.arms",
    "model_validator.scope_probe",
    "model_validator.scope_scorer",
    "model_validator.gfail_probe",
    "model_validator.collapse_check",
    "model_validator.polarity_probe",
    "model_validator.tier2",
    "model_validator.tier3",
    "model_validator.soak",
    "model_validator.scorecard",
    "model_validator.ceiling_probe",
)


def _load(name: str):  # noqa: ANN202 - a module or None
    import importlib

    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        if exc.name == name:  # this module is simply not built yet
            return None
        raise  # a REAL import bug inside a merged lane's module


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="model_validator", description=__doc__)
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in TIER_MODULES:
        mod = _load(name)
        if mod is not None and hasattr(mod, "register"):
            mod.register(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
