"""Burn-in precision — the addendum-#7 formula, implemented EXACTLY ONCE (invariant 4).

FR-E3 keeps hard tensions admin-only until the engine's hard-tension classifier is trusted,
measured as *precision*:

    precision = |adjudicated hard tensions in {acknowledged, resolved, irreconcilable}|
              ÷ |all adjudicated hard tensions, INCLUDING dismissed_spurious|

over the window = **max(trailing ``window_weeks``, last ``window_min_adjudications``
adjudications)** — whichever covers MORE adjudications. Promotion is offered only once the
sample is at least ``min_sample`` AND precision ≥ ``min_precision``.

``compute_precision`` is the pure kernel (unit-tested on constructed adjudication sets).
``measure_burnin`` is its single DB call site — it feeds the kernel the adjudicated hard
tensions. Both ``/admin/burnin`` and ``km.reports.weekly`` call ``measure_burnin``; nothing
re-derives the figure. ``promotable_candidates`` / ``ELIGIBLE_WHERE`` single-source the set of
user-invisible hard tensions the burn-in offer would promote (also used by the promote txn).

⚠ **The measurement is ACTOR-AWARE** (OI-147 / Fable F2, session 54). A ``dismissed_spurious``
row dismissed by a ``system:%`` actor and never touched by a human is a MACHINE dismissal, not
an adjudication: it leaves the sample entirely and is reported as
``machine_dismissed_excluded``. Without that, the T5 renorm sweep's machine dismissals would
not merely move the number — they would change what the human-precision denominator MEANS.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from km.common.config import cfg_value

# The lifecycle statuses that count a hard tension as GENUINELY adjudicated (numerator).
ADJUDICATED_STATUSES = ("acknowledged", "resolved", "irreconcilable")

# The burn-in offer / promote set: user-invisible hard tensions the engine surfaced, minus
# the ones a human dismissed as spurious. Single-sourced so the GET candidate list and the
# POST promote UPDATE can never diverge (a spurious node is NEVER shown to users).
#
# K3 lane L5 (DESIGN-KG 1.8.2, "waits on a person"): a row the conflict plane set aside, holds, shows or has superseded,
# and a retracted one, is no offer to a person. The two columns are NULL on every row while [graph.conflict].acts has
# never been on, so the set is then exactly what it was.
ELIGIBLE_WHERE = (
    "ttype = 'hard' AND visibility <> 'user' AND dismissed_spurious = false"
    " AND machine_state IS NULL AND retracted_at IS NULL"
)


@dataclass(frozen=True)
class Adjudication:
    """One adjudicated hard tension. ``is_genuine`` = it counts toward the numerator
    (not dismissed_spurious AND status advanced past 'open'); every instance counts toward
    the denominator (the sample)."""

    tension_id: str
    adjudicated_at: datetime
    is_genuine: bool


@dataclass(frozen=True)
class BurninMeasurement:
    precision: float | None  # None when the sample is empty (0/0 is undefined, not 0.0)
    sample_size: int
    window: dict
    threshold: float
    promotable: bool
    #: OI-147 / Fable F2 — MACHINE dismissals dropped from the sample before the formula ran
    #: (see :data:`_MACHINE_DISMISSAL_SQL`). Reported, never silently swallowed: this is the
    #: OI-29 silent-degradation class, and a reader must be able to see that the denominator
    #: was filtered. Counted over the fetched window candidates.
    machine_dismissed_excluded: int = 0

    def as_dict(self) -> dict:
        return {
            "precision": self.precision,
            "sample_size": self.sample_size,
            "window": self.window,
            "threshold": self.threshold,
            "promotable": self.promotable,
            "machine_dismissed_excluded": self.machine_dismissed_excluded,
        }


def compute_precision(
    adjudications: list[Adjudication],
    *,
    now: datetime,
    window_weeks: int,
    window_min_adjudications: int,
    min_sample: int,
    min_precision: float,
) -> BurninMeasurement:
    """Pure addendum-#7 kernel. See module docstring for the formula + window."""
    # Most-recent first: both candidate windows are then prefixes of this list, so their
    # union (the "whichever is larger") is simply the longer prefix.
    ordered = sorted(adjudications, key=lambda a: a.adjudicated_at, reverse=True)
    cutoff = now - timedelta(weeks=window_weeks)
    in_time = [a for a in ordered if a.adjudicated_at >= cutoff]
    last_n = ordered[:window_min_adjudications]

    if len(in_time) >= len(last_n):
        windowed, basis = in_time, "weeks"
    else:
        windowed, basis = last_n, "adjudications"

    sample_size = len(windowed)
    genuine = sum(1 for a in windowed if a.is_genuine)
    precision = (genuine / sample_size) if sample_size else None
    promotable = sample_size >= min_sample and precision is not None and precision >= min_precision
    window = {
        "weeks": window_weeks,
        "min_adjudications": window_min_adjudications,
        "basis": basis,  # which bound governed: 'weeks' | 'adjudications'
        "size": sample_size,
        "start": windowed[-1].adjudicated_at.isoformat() if windowed else None,
    }
    return BurninMeasurement(
        precision=precision,
        sample_size=sample_size,
        window=window,
        threshold=min_precision,
        promotable=promotable,
    )


# adjudicated_at = updated_at (stamped on every adjudication write, tensions.py) with a
# created_at fallback; is_genuine = numerator membership; the WHERE clause keeps ONLY
# adjudicated hard tensions (denominator = numerator ∪ dismissed_spurious).
#
# BOUNDED (OI-35 / Global constraint 8): the addendum-#7 window is max(trailing
# ``window_weeks``, last ``window_min_adjudications`` adjudications) — whichever is LARGER.
# Unbounded, this fetched EVERY historical adjudicated hard tension into Python before
# ``compute_precision`` picked the subset it actually needed. Bounding to a single arm (only
# the time cutoff, or only a LIMIT) would silently drop rows the window logic depends on
# whenever the OTHER arm is the one that governs — so both candidate windows are fetched and
# UNIONed: `adjudicated_at >= :cutoff` (every row the time-window arm could ever use) and the
# `ORDER BY adjudicated_at DESC LIMIT :n` prefix (every row the last-N arm could ever use).
# Their union is an EXACT match for what ``compute_precision`` computes from — not just a
# safe superset — because it independently re-derives ``in_time`` (a re-filter on the SAME
# ``:cutoff``, a no-op over rows already `>= :cutoff`) and ``last_n`` (the first
# ``window_min_adjudications`` of the full ordered set, which the second arm already IS).
# Migration 0010 adds the supporting expression index (`COALESCE(updated_at, created_at)`,
# partial on `ttype = 'hard'`) both arms rely on.
#
# The last-N arm tie-breaks on `tension_id DESC` (OI-35 review fix 2): without it, which row
# lands at the `:n` boundary on an exact-microsecond tie was Postgres-arbitrary (the union with
# the time-window arm could then non-deterministically include/exclude a tied row across runs
# of the SAME underlying data, flipping `compute_precision`'s re-derived `last_n` set). Verified
# via EXPLAIN on km_e2e (2026-07-14, PG17, `enable_seqscan=off` to force the indexed plan since
# the fixture is tiny): the tie-break turns the plan from a bare `Index Scan Backward using
# tensions_hard_adjudicated_at_idx` into `Incremental Sort` (presorted key = the index's
# expression, groups sorted by `tension_id` only within a tie) directly on top of the SAME
# index scan — not a seq scan or a full-table sort. Cheap at any `:n`.
# OI-147 / Fable F2 — the ACTOR-AWARE half, a T5 PREREQUISITE.
#
# This clause used to be absent, and its absence would not merely have moved the number: the
# addendum-#7 formula measures whether HUMANS find the engine's hard tensions genuine, so
# counting a MACHINE dismissal in the denominator changes what "burn-in precision" MEANS. The
# T5 renorm sweep (owner-authorized 2026-08-25) dismisses machine-minted, admin-visible
# tensions under ``actor='system:oi147-renorm'``, so every such row must leave the sample —
# and be REPORTED leaving it (``machine_dismissed_excluded``), never silently swallowed.
#
# The predicate is deliberately narrow, in three ways:
#   * only DISMISSALS are filtered. A tension a human ACKNOWLEDGED that the engine also logged
#     against is a human adjudication and stays in the numerator.
#   * a human touch anywhere on the node WINS: if anyone non-``system:%`` acted on it, the
#     human owns it again (invariant 3) and it counts. A machine dismissal a human later
#     re-adjudicated is a human adjudication.
#   * only ``tension.%`` audit actions are consulted, so an unrelated row that happens to
#     carry a ``tension_id`` in its ``ref`` cannot flip a measurement.
#
# ⚠ ``km.audit_log`` has NO index on ``ref->>'tension_id'`` in the 0001 schema, and it is a
# ~400k-row/210MB table (migration 0025's measurement) — a correlated EXISTS without one is
# the OI-201 read-only-OOM class on a hot path (/admin/burnin, the weekly report). Migration
# 0035 adds the partial expression index both EXISTS clauses below use.
#
# ⚠⚠ **The ``a.ref ? 'tension_id'`` qualifier is LOAD-BEARING, not defensive.** 0035 is a
# PARTIAL index predicated on ``ref ? 'tension_id' AND action LIKE 'tension.%'``. The planner
# only uses a partial index when it can PROVE the query's qualifiers imply the index
# predicate, and it cannot prove ``ref ->> 'tension_id' = <x>`` implies ``ref ? 'tension_id'``
# (``->>`` yields NULL both for an absent key and for a JSON null, so the implication is not
# one the operator-class machinery knows). Measured on km_test: without the qualifier the plan
# is a Seq Scan even under ``enable_seqscan=off``; with it, an Index Scan. Removing it silently
# turns the F2 fix back into the OI-201 hazard it was written to avoid — with no test failure.
# ``test_machine_dismissal_sql_carries_the_partial_index_qualifier`` pins it.
_REF_HAS_TENSION_ID = "a.ref ? 'tension_id'"

_MACHINE_DISMISSAL_SQL = (
    "(dismissed_spurious = true"
    " AND EXISTS (SELECT 1 FROM km.audit_log a"
    f"              WHERE {_REF_HAS_TENSION_ID}"
    "                AND a.ref ->> 'tension_id' = t.tension_id::text"
    "                AND a.action LIKE 'tension.%'"
    "                AND a.actor LIKE 'system:%')"
    " AND NOT EXISTS (SELECT 1 FROM km.audit_log a"
    f"                  WHERE {_REF_HAS_TENSION_ID}"
    "                    AND a.ref ->> 'tension_id' = t.tension_id::text"
    "                    AND a.action LIKE 'tension.%'"
    "                    AND a.actor NOT LIKE 'system:%'))"
)

_ADJUDICATED_SQL = text(
    "(SELECT tension_id,"
    "        COALESCE(updated_at, created_at) AS adjudicated_at,"
    "        (dismissed_spurious = false"
    "         AND status IN ('acknowledged','resolved','irreconcilable')) AS is_genuine,"
    f"        {_MACHINE_DISMISSAL_SQL} AS is_machine_dismissal"
    "   FROM km.tensions t"
    "  WHERE ttype = 'hard'"
    "    AND (dismissed_spurious = true"
    "         OR status IN ('acknowledged','resolved','irreconcilable'))"
    "    AND COALESCE(updated_at, created_at) >= :cutoff)"
    " UNION"
    " (SELECT tension_id,"
    "         COALESCE(updated_at, created_at) AS adjudicated_at,"
    "         (dismissed_spurious = false"
    "          AND status IN ('acknowledged','resolved','irreconcilable')) AS is_genuine,"
    f"         {_MACHINE_DISMISSAL_SQL} AS is_machine_dismissal"
    "    FROM km.tensions t"
    "   WHERE ttype = 'hard'"
    "     AND (dismissed_spurious = true"
    "          OR status IN ('acknowledged','resolved','irreconcilable'))"
    "   ORDER BY COALESCE(updated_at, created_at) DESC, tension_id DESC"
    "   LIMIT :n)"
)


def measure_burnin(conn, cfg: dict) -> BurninMeasurement:
    """Single DB call site of the formula. ``cfg`` is the effective config dict (admin
    edits to the ``gates.*`` burn-in keys overlaid, M18)."""
    now = datetime.now(UTC)
    window_weeks = int(cfg_value(cfg, "gates.tension_burnin_window_weeks"))
    window_min_adjudications = int(cfg_value(cfg, "gates.tension_burnin_window_min_adjudications"))
    cutoff = now - timedelta(weeks=window_weeks)
    rows = (
        conn.execute(_ADJUDICATED_SQL, {"cutoff": cutoff, "n": window_min_adjudications})
        .mappings()
        .all()
    )
    # OI-147 / F2: machine dismissals never enter the sample — they are not adjudications, and
    # a burn-in precision computed over them measures something other than what it claims to.
    machine = sum(1 for r in rows if r["is_machine_dismissal"])
    adjs = [
        Adjudication(
            tension_id=str(r["tension_id"]),
            adjudicated_at=r["adjudicated_at"],
            is_genuine=bool(r["is_genuine"]),
        )
        for r in rows
        if not r["is_machine_dismissal"]
    ]
    measurement = compute_precision(
        adjs,
        now=now,
        window_weeks=window_weeks,
        window_min_adjudications=window_min_adjudications,
        min_sample=int(cfg_value(cfg, "gates.tension_burnin_min_sample")),
        min_precision=float(cfg_value(cfg, "gates.tension_burnin_min")),
    )
    return replace(measurement, machine_dismissed_excluded=machine)


# Cap on the bounded candidate/promote set (OI-35 / Global constraint 8): the display list
# (``promotable_candidates``) and the promote UPDATE (``burnin.py``) share this ONE cap +
# ORDER BY so they can never diverge — an admin can only ever promote tensions they were
# actually shown as candidates (invariant 3: humans adjudicate what they saw). Set far above
# any realistic burn-in offer size at the ~10-person/100-docs-week operating point; the
# ``truncated`` response flag (silent-degradation-discoverability) makes it visible
# immediately if that ever stops being true.
CANDIDATES_LIMIT = 2000

_CANDIDATES_ORDER_LIMIT_SQL = " ORDER BY impact DESC, tension_id LIMIT :cap"

_CANDIDATES_SQL = text(
    "SELECT tension_id, ttype, impact FROM km.tensions"
    f" WHERE {ELIGIBLE_WHERE}" + _CANDIDATES_ORDER_LIMIT_SQL
)

# Exposed so burnin.py's promote UPDATE can wrap this EXACT bounded id set in
# `WHERE tension_id IN (...)` — the SAME predicate + ORDER BY + LIMIT as the display list
# above, so the promote transaction can never touch a tension set different from (in
# particular: never a superset of) what the candidate list showed the admin.
CANDIDATE_IDS_SQL = (
    f"SELECT tension_id FROM km.tensions WHERE {ELIGIBLE_WHERE}" + _CANDIDATES_ORDER_LIMIT_SQL
)


def promotable_candidates(conn, *, cap: int = CANDIDATES_LIMIT) -> tuple[list[dict], bool]:
    """User-invisible hard tensions the burn-in offer would promote, impact DESC, bounded to
    ``cap`` rows (OI-35 / Global constraint 8). Returns ``(candidates, truncated)``.

    ``truncated`` uses the standard cap+1 peek (mirrors ``entities.py``'s graph bounding): a
    single query fetches ``cap + 1`` rows, so no second ``COUNT(*)`` scan is needed to know
    whether the cap clipped.
    """
    rows = conn.execute(_CANDIDATES_SQL, {"cap": cap + 1}).mappings().all()
    truncated = len(rows) > cap
    rows = rows[:cap]
    candidates = [
        {"tension_id": str(r["tension_id"]), "ttype": r["ttype"], "impact": r["impact"]}
        for r in rows
    ]
    return candidates, truncated
