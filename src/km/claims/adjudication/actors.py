"""Actor vocabulary for the machine-adjudication plane (Package 4, session-39 Task 0).

ONE place names every actor string the plane writes or screens on. Two rules live here:

**The campaign actor (plan §1, MF-4).** Every campaign writes
``decided_by = 'system:llm-adjudication:<campaign_id>'``. That single choice buys the
``system:%`` shape 2d's refile predicate and the QA sampler key on, per-campaign
selectivity in ``km.audit_log.actor`` (``merge_entities`` stamps its ``entity.merge``
reversal row with the caller's actor — ``src/km/claims/merge.py``), and the standing
stage for free as ``campaign_id = standing-<ISOyear>-W<ww>``.

**The machine-actor allowlist (plan §14 AM-4).** The human-touched screen asks THIS
module, never an inline ``LIKE`` written at the call site. ``dev-llm-adjudication`` is a
machine actor that does NOT carry the ``system:`` prefix (v1 predates the convention and
is frozen), so a screen that only checks the prefix classifies every v1-audited item as
human-touched — permanently and silently excluding them from the v2 plane. The rule is
one constant, spelled once in Python and once in SQL, and pinned by a test.
"""

from __future__ import annotations

import datetime as dt
import re

#: Prefix of every v2 campaign actor. The suffix is the campaign_id.
CAMPAIGN_ACTOR_PREFIX = "system:llm-adjudication:"

#: The FROZEN v1 tool's actor (``eval/tools/dev_adjudicate.py``). Machine, but prefix-less.
V1_MACHINE_ACTOR = "dev-llm-adjudication"

#: Machine actors that do not carry the ``system:`` prefix. Additions are a governance
#: decision (they widen what the plane is allowed to re-decide) — record them in the
#: addendum, never quietly here.
NAMED_MACHINE_ACTORS: frozenset[str] = frozenset({V1_MACHINE_ACTOR})

#: OI-963 (owner R-142-295): a ``km.audit_log`` row whose ``actor`` is NULL counts as HUMAN in
#: every SQL screen — fail closed. ``audit_log.actor`` is nullable (migration 0001) and a NULL
#: makes ``NOT LIKE`` / ``<>`` NULL, so without this clause such a row was neither human nor
#: machine and could not make a screen refuse. ONE literal, shared by the three reset checks:
#: :data:`HUMAN_ACTOR_SQL` here, ``deploy/reset-dev.sh`` guard 3 (the same name, ``readonly``
#: literal) and ``scripts/store-p/clone_reset.py`` (the same name);
#: tests/unit/test_reset_dev.py pins the three equal. An EMPTY actor (``''``) already reads
#: as human in all three (``'' NOT LIKE 'system:%'`` is true), so NULL is the only hole.
NULL_ACTOR_HUMAN_SQL = "actor IS NULL"

#: "Written by a person": the complement of :func:`is_machine_actor`, for bounded SQL scans over
#: ``km.audit_log.actor`` that cannot round-trip through Python (the §8.2 snapshot-time audit
#: screen, the campaign's human-touched screen, the gold draw's screen). It DIFFERS from
#: :func:`is_human_actor` on a blank actor, by design: an audit row with no actor is an
#: unknown writer and counts as human (fail closed, OI-963), while ``is_human_actor`` reads
#: ``review_items.decided_by``, where NULL means "not decided yet" (``qa_gate``).
HUMAN_ACTOR_SQL = (
    f"({NULL_ACTOR_HUMAN_SQL} OR (actor NOT LIKE 'system:%' AND actor <> '{V1_MACHINE_ACTOR}'))"
)

#: campaign_id grammar: slug characters only, so the actor string stays greppable and the
#: audit_log ``actor`` equality scan cannot be confused by whitespace or quoting.
_CAMPAIGN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def is_machine_actor(actor: str | None) -> bool:
    """True when ``actor`` is one of OUR writers (any ``system:`` actor, or a named one)."""
    if not actor:
        return False
    return actor.startswith("system:") or actor in NAMED_MACHINE_ACTORS


def is_human_actor(actor: str | None) -> bool:
    """True when ``actor`` is a person. AM-4's single definition; a blank actor is not human.

    Callers pass ``review_items.decided_by``, where NULL means undecided. The SQL screens over
    ``audit_log.actor`` count a NULL actor as human instead (:data:`HUMAN_ACTOR_SQL`, OI-963).
    """
    if not actor:
        return False
    return not is_machine_actor(actor)


def campaign_actor(campaign_id: str) -> str:
    """``'c2026-08-slice1'`` -> ``'system:llm-adjudication:c2026-08-slice1'``."""
    if not _CAMPAIGN_ID_RE.match(campaign_id or ""):
        raise ValueError(
            f"campaign_id must match {_CAMPAIGN_ID_RE.pattern!r} (got {campaign_id!r}) — "
            "it becomes an audit_log actor and a revert selector"
        )
    return f"{CAMPAIGN_ACTOR_PREFIX}{campaign_id}"


def campaign_id_from_actor(actor: str | None) -> str | None:
    """Inverse of :func:`campaign_actor`; ``None`` when ``actor`` is not a campaign actor."""
    if not actor or not actor.startswith(CAMPAIGN_ACTOR_PREFIX):
        return None
    return actor[len(CAMPAIGN_ACTOR_PREFIX) :] or None


def standing_campaign_id(when: dt.date | dt.datetime | None = None) -> str:
    """The standing stage's campaign_id — ``standing-<ISOyear>-W<ww>`` (plan §14 AD-E).

    ISO week rules govern, which is why this is a function and not an ``strftime`` at the
    call site: 2027-01-01 belongs to ISO week 53 of ISO YEAR **2026**, and ``%Y-W%W``
    would spell it ``2027-W00``. One spelling everywhere.
    """
    if when is None:
        when = dt.date.today()
    if isinstance(when, dt.datetime):
        when = when.date()
    iso_year, iso_week, _ = when.isocalendar()
    return f"standing-{iso_year}-W{iso_week:02d}"
