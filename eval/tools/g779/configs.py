"""The NAMED checker configurations of G-779 (STEP0-REGISTERED.txt A.3). A configuration not named here is not run.

THE ALIAS DOOR (review of card r1, m8; owner R-145-29: "km-verify excluded — it routes to Claude Opus"). Every
configuration is admitted through :func:`admit`, which REFUSES an alias that leaves the local engines. The refusal
sits here and not in ``checker.Config``: checker.py's bytes are inside the frozen configuration's sha256
(FREEZE-CHECKER-A.json), so a line added there would void checker A's DEV fit. This file is the one door of the
kit's CLI (``python -m g779 leg --config <name>``) and of the card's fit and freeze scripts (card/devfit.py admits
the frozen configuration it rebuilds), so a model B configuration cannot be named, fitted or frozen past it.
"""

from __future__ import annotations

from g779.checker import Config

#: Stable names that are NOT a local engine. ``km-verify`` routes to Claude Opus (R-145-29, R-141-19): a checker
#: on it would send answer and passage text off the network (INV.06) and spend the label budget silently.
FORBIDDEN_ALIASES: frozenset[str] = frozenset({"km-verify"})


class AliasRefused(ValueError):
    """The configuration names an alias the checker must never call."""


def admit(cfg: Config) -> Config:
    """``cfg`` unchanged, or :class:`AliasRefused`. Case and surrounding space do not open the door."""
    alias = cfg.alias.strip().lower()
    if not alias:
        raise AliasRefused(f"g779: configuration {cfg.name!r} names no alias")
    if alias in FORBIDDEN_ALIASES or any(alias.startswith(f + "-") for f in FORBIDDEN_ALIASES):
        raise AliasRefused(
            f"g779: configuration {cfg.name!r} names the alias {cfg.alias!r}, which is not a local engine "
            f"(R-145-29: km-verify routes to Claude Opus); the checker runs on local models only"
        )
    return cfg


CONFIGS: dict[str, Config] = {
    c.name: admit(c)
    for c in (
        Config("A1", "judge-v1", thinking=False),
        Config("A2", "judge-v1", thinking=True),
        Config("A3", "judge-v2", thinking=False),
        Config("A4", "judge-v2", thinking=True),
    )
}
