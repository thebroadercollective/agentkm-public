"""Suite registry: suite name -> its ``run_item`` (lazy: km imports need the per-run KM_TOML)."""

from __future__ import annotations

import importlib
from typing import Any

from kmeval.packs import Pack
from kmeval.suites.base import RunItem, SuiteContext, jsonable

SUITES = ("extract", "generate", "adjudication")


def run_item_for(suite: str) -> RunItem:
    if suite not in SUITES:
        raise KeyError(f"unknown suite {suite!r}")
    mod = importlib.import_module(f"kmeval.suites.{suite}.run")
    return mod.run_item


def check_pack_for(suite: str, pack: Pack, cfg: Any) -> None:
    """Raise when this km cannot run ``pack`` as production would (a suite without a ``check_pack`` renders
    all its inputs with the pinned km, so there is nothing to compare)."""
    mod = importlib.import_module(f"kmeval.suites.{suite}.run")
    if (check := getattr(mod, "check_pack", None)) is not None:
        check(pack, cfg)


__all__ = ["SUITES", "RunItem", "SuiteContext", "check_pack_for", "jsonable", "run_item_for"]
