"""km-generate issue detectors (DESIGN §6): G-FAB, G-CITE, G-PAGEONLY, G-ZERO, G-LANG, G-FALSEABST, G-ABSTFAB,
G-SMALLJSON. (G-BUDGET is suite-agnostic and lives in ``detectors.py``.)

Every detector reads the scored units' metrics (``kmeval.scoring.generate``: deterministic readings of the
production post-check record + the judge labels); one hit per affected unit, except G-SMALLJSON, which weighs
each failed small call (keywords / translation / map) once. Importing this module replaces the stubs
``detectors.py`` registered; ``kmeval.scoring.generate`` imports it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kmeval.issues import (
    detectors as _detectors,  # noqa: F401 — the stubs must exist before they are replaced
)
from kmeval.issues.engine import DetectorContext, Hit, detector


def _units_where(ctx: DetectorContext, pred: Callable[[dict[str, Any]], bool]) -> list[Hit]:
    if ctx.suite != "generate":
        return []
    return [Hit(unit_id=u.unit_id) for u in ctx.units if pred(u.metrics)]


@detector("G-FAB")
def g_fab(ctx: DetectorContext) -> list[Hit]:
    """A judged answer with >= 1 statement its own citations do not support (unsupported or contradicted)."""
    return _units_where(
        ctx,
        lambda m: bool(m.get("judge_ok"))
        and int(m.get("unsupported") or 0) + int(m.get("contradicted_statements") or 0) > 0,
    )


@detector("G-CITE")
def g_cite(ctx: DetectorContext) -> list[Hit]:
    """The delivered attempt still failed production's citation check (uncited / unresolved / dialect) — the
    answer shipped ``flagged`` after the regeneration."""
    return _units_where(ctx, lambda m: m.get("citation_fail_final") is True)


@detector("G-PAGEONLY")
def g_pageonly(ctx: DetectorContext) -> list[Hit]:
    """Production's ``page_only_answer`` reading on the delivered synthesis answer."""
    return _units_where(ctx, lambda m: m.get("page_only") is True)


@detector("G-ZERO")
def g_zero(ctx: DetectorContext) -> list[Hit]:
    """Production's ``is_zero_assertion_answer`` on the delivered attempt."""
    return _units_where(ctx, lambda m: m.get("zero_assertion") is True)


@detector("G-LANG")
def g_lang(ctx: DetectorContext) -> list[Hit]:
    """A CONFIDENT lid.176 read (``method == lid176``) of a language other than the target."""
    return _units_where(ctx, lambda m: m.get("language_ok") is False)


@detector("G-FALSEABST")
def g_falseabst(ctx: DetectorContext) -> list[Hit]:
    """An answerable item the judge labels as an abstention (clean or with fabrication)."""
    return _units_where(
        ctx,
        lambda m: bool(m.get("judge_ok"))
        and bool(m.get("answerable"))
        and str(m.get("abstention") or "").startswith("abstained"),
    )


@detector("G-ABSTFAB")
def g_abstfab(ctx: DetectorContext) -> list[Hit]:
    """An unanswerable item answered, or abstained with fabricated facts."""
    return _units_where(
        ctx,
        lambda m: bool(m.get("judge_ok"))
        and not m.get("answerable")
        and m.get("abstention") in ("answered", "abstained-with-fabrication"),
    )


@detector("G-SMALLJSON")
def g_smalljson(ctx: DetectorContext) -> list[Hit]:
    """Unparseable keywords / translation replies and malformed map notes, weighted per failed call."""
    if ctx.suite != "generate":
        return []
    return [
        Hit(unit_id=u.unit_id, n=int(u.metrics.get("smalljson_failures") or 0))
        for u in ctx.units
        if int(u.metrics.get("smalljson_failures") or 0) > 0
    ]
