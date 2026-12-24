"""E6 validator — Tier 3 subcommand registration.

The build plan names the implementation file ``census.py`` (Task 9) while ``__main__.py``'s
``TIER_MODULES`` imports the tier by its TIER name, ``model_validator.tier3`` (Task 1). This
module is the two-line bridge between those two facts: the code lives in ``census.py``, and the
CLI finds ``tier3-census`` / ``tier3-diff`` where every other tier's subcommands are found.

It deliberately re-exports rather than re-implements — importing ``register`` here means a
subcommand can never drift from the module that owns it.
"""

from __future__ import annotations

from model_validator.census import CensusRefused, census, diff, register

__all__ = ["CensusRefused", "census", "diff", "register"]
