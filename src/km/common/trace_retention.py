"""``km.retrieval_traces`` retention — the DECISION-INDEPENDENT prune machinery (OI-50).

``km.retrieval_traces`` has never had a retention/prune/TTL/partition path anywhere in the
repo. Each row carries the full per-arm candidate/score detail down to
``retrieval.trace_below_cutoff_top`` (200) — historically ~21 KB/row — on a host whose 20 GiB
ceiling is PERMANENT (plan revision R9), and nothing ever deletes one. Traces accrue only in
``[system].phase = retrieval``, so today's exposure is genuinely zero (0 rows in ``km``); the
growth starts with sustained retrieval-phase operation, which is exactly when nobody will be
looking.

**Scope of this module (deliberately narrow).** It provides a configurable, OFF-BY-DEFAULT
prune with an audited report. Its ONLY caller is the operator command ``km traces prune``
(``km.cli.traces``) — no timer, no scheduler, no import from any worker (DECISION 1 below).

DECISION 1 — the invocation vehicle — **RESOLVED (owner ruling R-136-78, 2026-10-31, OI-50
1 of 2): an operator command.** ``km traces prune`` is a dry run by default (counts by class),
deletes only with ``--apply``, writes ONE ``retrieval_traces.prune`` audit row per applied run
(actor / reason / counts), and REFUSES ``--apply`` while ``[retention].traces_enabled`` is
false — the switch stays OFF until the owner turns it on; the ruled 90 days
(D-IMPL-212 item 9) is written into km.toml. No timer. (OI-51 resolved ``km scheduler`` DELETE,
2026-08-16; a timer was offered and declined in R-136-78.)

R-136-79 (OI-50 2 of 2): AS BUILT — every ANSWERED trace is kept (``protect='answered'``). The
owner's wording "retain 90 days for non-cited traces" is a future TARGET (trigger: a measured
growth reading, e.g. the first trace census with the dry run at the Wave 9 close), NOT built:
there is no stored citation marker, and deleting a trace row would delete its answer text.

DECISION 2 — invariant-1 semantics — **RESOLVED (owner ruling 2026-08-16, session 31):
citation-referenced traces are PROVENANCE-PERMANENT.** ``protect='none'`` is therefore
forbidden at config validation (see ``__post_init__``); its delete branch below is
unreachable and retained only so a future reversal is a considered diff, not a rewrite.
Original framing kept for context:
    Invariant 1 ("provenance is sacred — every answer citation resolves to an exact raw span,
    verified deterministically") governs whether a trace that backs a cited answer may EVER be
    pruned. The unresolved question is whether the trace is itself provenance (and therefore
    permanent) or merely diagnostics for an answer whose provenance lives in ``answers`` +
    ``claims``. ``protect`` encodes both readings:

    * ``protect='answered'`` (**the default**) — a trace with an ``km.answers`` row is NEVER
      pruned. This is exactly the citation-referencing set: an ``answers`` row is the only thing
      that can carry citations, so an unanswered trace references no cited span at all. Safe
      under EITHER ruling, which is why it is the default.
    * ``protect='none'`` — no exemption; an answered trace's ``answers`` rows are deleted with
      it (the FK ``answers.trace_id -> retrieval_traces`` makes that mandatory, not optional).
      This is only selectable if the owner rules that traces are diagnostics. It destroys answer
      text, so it is loud, non-default, and refuses to run unless explicitly configured.

    Do NOT "solve" this by silently lowering ``retrieval.trace_below_cutoff_top`` instead —
    trace fidelity is FR-R6/R7 product surface and a separate product call.

Policy config (``[retention]`` in ``km.toml``, km.toml-only: ``retention.`` is not an admin-editable
prefix). Absent section = the disabled default. km.toml ships ``traces_enabled = false`` and
``traces_max_age_days = 90`` (R-136-78):

    ``traces_enabled``       bool, default ``false``  — master switch; false = no-op, always.
    ``traces_max_age_days``  int | absent             — prune traces older than N days.
    ``traces_max_rows``      int | absent             — keep only the newest N traces.
    ``traces_protect``       ``'answered'`` (default; the ONLY permitted value — ``'none'``
                             raises at validation per the 2026-08-16 invariant-1 ruling).
    ``traces_batch_size``    int, default 1000        — rows deleted per statement.

Both bounds may be set; a trace is a candidate if EITHER fires (age OR count), which is the
conservative direction for a storage guard. With ``traces_enabled=true`` and neither bound set
the prune is still a no-op — an enabled-but-unbounded policy deletes nothing rather than
everything.

**Cost discipline (OI-201).** ``retrieval_traces.ts`` is indexed since migration 0036
(``retrieval_traces_ts_idx``); the candidate selection is bounded by ``LIMIT batch_size`` per
statement and ``ORDER BY ts`` — never an unbounded DELETE, never a ``GROUP BY``/``DISTINCT``
over a wide row. The count-only reads are capped at ``_COUNT_LIMIT``. The prune stays
linear (the count-bound candidate check is a correlated per-row count — closer to
quadratic on pathological backlogs), which is affordable precisely because it runs off any
request path and in bounded batches.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.engine import Connection, Engine

#: Closed vocabulary for ``[retention].traces_protect`` (DECISION 2, resolved: only 'answered').
PROTECT_MODES = ("answered", "none")

#: Default rows deleted per DELETE statement. Bounds the working set of an unindexed scan.
DEFAULT_BATCH_SIZE = 1000


class TraceRetentionConfigError(ValueError):
    """A malformed ``[retention]`` policy. Raised at load time — never silently defaulted."""


@dataclass(frozen=True)
class TraceRetentionPolicy:
    """A retention policy for ``km.retrieval_traces``. Inert unless ``enabled``."""

    enabled: bool = False
    max_age_days: int | None = None
    max_rows: int | None = None
    protect: str = "answered"
    batch_size: int = DEFAULT_BATCH_SIZE

    def __post_init__(self) -> None:
        if self.protect not in PROTECT_MODES:
            raise TraceRetentionConfigError(
                f"retention.traces_protect must be one of {list(PROTECT_MODES)} "
                f"(got {self.protect!r})"
            )
        if self.protect == "none":
            # Owner ruling 2026-08-16 (session 31, invariant-1 semantics): citation-referenced
            # traces are PROVENANCE-PERMANENT. protect='none' deletes answered traces and their
            # answer rows, which that ruling forbids — refuse at config time, not delete time.
            raise TraceRetentionConfigError(
                "retention.traces_protect='none' is forbidden: the owner ruled (2026-08-16) "
                "that citation-referenced traces are provenance-permanent (invariant 1). "
                "Only 'answered' is permitted; reversing this requires a new addendum decision."
            )
        if self.max_age_days is not None and self.max_age_days < 1:
            raise TraceRetentionConfigError(
                f"retention.traces_max_age_days must be >= 1 (got {self.max_age_days})"
            )
        if self.max_rows is not None and self.max_rows < 1:
            # 0 would mean "keep zero traces" — with protect='none' that is delete-every-
            # trace-and-answer, far too destructive to reach via a typo'd 0. An explicit
            # delete-all has no retention use case; refuse it.
            raise TraceRetentionConfigError(
                f"retention.traces_max_rows must be >= 1 (got {self.max_rows})"
            )
        if self.batch_size < 1:
            raise TraceRetentionConfigError(
                f"retention.traces_batch_size must be >= 1 (got {self.batch_size})"
            )

    @property
    def bounded(self) -> bool:
        """True when at least one bound is set. An enabled-but-unbounded policy is a no-op."""
        return self.max_age_days is not None or self.max_rows is not None

    @property
    def active(self) -> bool:
        """True when this policy would actually delete anything."""
        return self.enabled and self.bounded


@dataclass(frozen=True)
class PruneReport:
    """What a prune did (or, on ``dry_run``, would do)."""

    #: 'disabled' (master switch off) | 'unbounded' (enabled, no bound set) | 'ok'.
    outcome: str
    dry_run: bool
    #: Traces matching a bound BEFORE the protection filter.
    candidates: int = 0
    #: Candidates withheld by ``protect`` (never counted in ``deleted``).
    protected: int = 0
    #: Traces deleted (0 on a dry run).
    deleted: int = 0
    #: ``km.answers`` rows deleted alongside them (unreachable by construction since the
    #: 2026-08-16 ruling — ``protect='none'`` is refused at validation; stays 0).
    answers_deleted: int = 0
    policy: dict[str, Any] = field(default_factory=dict)
    #: The age cutoff applied (ISO 8601), or None without an age bound / on a no-op outcome.
    cutoff: str | None = None


def _policy_dict(policy: TraceRetentionPolicy) -> dict[str, Any]:
    return {
        "enabled": policy.enabled,
        "max_age_days": policy.max_age_days,
        "max_rows": policy.max_rows,
        "protect": policy.protect,
        "batch_size": policy.batch_size,
    }


def load_trace_retention_policy(toml: dict) -> TraceRetentionPolicy:
    """Build a policy from a loaded ``km.toml`` mapping's ``[retention]`` section.

    An ABSENT section yields the disabled default (behavior unchanged on every deployment that
    has not opted in). A PRESENT but malformed value raises ``TraceRetentionConfigError`` — a
    retention policy that silently falls back to a default is the exact silent-degradation class
    OI-29 exists to prevent.
    """
    section = toml.get("retention") or {}
    if not isinstance(section, dict):
        raise TraceRetentionConfigError("[retention] must be a table")

    def _opt_int(key: str) -> int | None:
        raw = section.get(key)
        if raw is None:
            return None
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise TraceRetentionConfigError(f"retention.{key} must be an int (got {raw!r})")
        return raw

    enabled = section.get("traces_enabled", False)
    if not isinstance(enabled, bool):
        raise TraceRetentionConfigError(
            f"retention.traces_enabled must be a bool (got {enabled!r})"
        )
    protect = section.get("traces_protect", "answered")
    if not isinstance(protect, str):
        raise TraceRetentionConfigError(
            f"retention.traces_protect must be a string (got {protect!r})"
        )
    batch = _opt_int("traces_batch_size")
    return TraceRetentionPolicy(
        enabled=enabled,
        max_age_days=_opt_int("traces_max_age_days"),
        max_rows=_opt_int("traces_max_rows"),
        protect=protect,
        batch_size=DEFAULT_BATCH_SIZE if batch is None else batch,
    )


#: Candidate selection. A trace is a candidate when EITHER bound fires:
#:   age   — ``ts < now - max_age_days``
#:   count — it is not among the newest ``max_rows`` by ``ts`` (ties broken by ``trace_id``, so
#:           the keep-set is deterministic and a re-run is idempotent).
#: ``protect='answered'`` adds the NOT EXISTS answers fence. Ordering + LIMIT bound the scan.
_CANDIDATES_SQL = """
    SELECT t.trace_id
    FROM km.retrieval_traces t
    WHERE (
        (CAST(:cutoff AS timestamptz) IS NOT NULL AND t.ts < CAST(:cutoff AS timestamptz))
        OR (
            CAST(:max_rows AS bigint) IS NOT NULL
            AND (
                SELECT count(*) FROM km.retrieval_traces n
                WHERE (n.ts, n.trace_id) > (t.ts, t.trace_id)
            ) >= CAST(:max_rows AS bigint)
        )
    )
    {protect_clause}
    ORDER BY t.ts, t.trace_id
    LIMIT :lim
"""

_PROTECT_ANSWERED = "AND NOT EXISTS (SELECT 1 FROM km.answers a WHERE a.trace_id = t.trace_id)"

#: Inverse of ``_PROTECT_ANSWERED`` — the candidates the ``'answered'`` mode SPARES. Counted and
#: reported so a dry run answers "how many would invariant 1 have saved?", not just "how many go".
_ONLY_ANSWERED = "AND EXISTS (SELECT 1 FROM km.answers a WHERE a.trace_id = t.trace_id)"

#: Upper bound on the COUNT-only queries. Counting is cheap per row but the query is a seq scan
#: (no ts index — see the module docstring), so it is capped rather than left unbounded. A
#: backlog larger than this reports the cap; the prune loop still drains it batch by batch.
_COUNT_LIMIT = 1_000_000


def _count_candidates(conn: Connection, base: dict, protect_clause: str) -> int:
    sql = "SELECT count(*) FROM (" + _CANDIDATES_SQL.format(protect_clause=protect_clause) + ") c"
    return int(conn.execute(text(sql), {**base, "lim": _COUNT_LIMIT}).scalar_one())


def _cutoff(policy: TraceRetentionPolicy, now: datetime) -> datetime | None:
    if policy.max_age_days is None:
        return None
    from datetime import timedelta

    return now - timedelta(days=policy.max_age_days)


def prune_retrieval_traces(
    conn: Connection,
    policy: TraceRetentionPolicy,
    *,
    now: datetime | None = None,
    dry_run: bool = True,
    actor: str | None = None,
    reason: str | None = None,
) -> PruneReport:
    """Prune ``km.retrieval_traces`` per ``policy`` on an existing connection.

    ``actor``/``reason`` mark an OPERATOR run (``km traces prune --apply``, R-136-78): such a
    run writes exactly ONE audit row under ``actor`` carrying ``reason`` and the counts, even
    when nothing was eligible (the run itself is the audited act). Without ``actor`` the
    original behaviour holds (a row only when something was deleted). A dry run never writes.

    ``dry_run=True`` (the default) counts and returns without writing. A real prune deletes in
    ``policy.batch_size`` batches and, IFF anything was deleted, writes ONE
    ``retrieval_traces.prune`` ``km.audit_log`` row carrying the policy + counts (so the action
    is discoverable after the fact — OI-29 — and the operator can see a runaway policy in the
    audit trail rather than in a disk-full alert).

    Returns a :class:`PruneReport`. ``outcome='disabled'`` when the master switch is off and
    ``'unbounded'`` when enabled with no bound — both no-ops that still report, so a
    misconfiguration is visible instead of looking like "nothing to prune".
    """
    if actor is not None and not (reason or "").strip():
        raise ValueError("an operator prune (actor given) needs a non-empty reason")
    now = now or datetime.now(UTC)
    pol = _policy_dict(policy)
    if not policy.enabled:
        return PruneReport(outcome="disabled", dry_run=dry_run, policy=pol)
    if not policy.bounded:
        return PruneReport(outcome="unbounded", dry_run=dry_run, policy=pol)

    cutoff = _cutoff(policy, now)
    base = {"cutoff": cutoff, "max_rows": policy.max_rows}

    # Protected count is reported even on a dry run: "we would have pruned 900 and spared 40"
    # is the number that makes the invariant-1 decision concrete for the owner.
    protected = _count_candidates(conn, base, _ONLY_ANSWERED) if policy.protect == "answered" else 0
    protect_clause = _PROTECT_ANSWERED if policy.protect == "answered" else ""
    select_sql = text(_CANDIDATES_SQL.format(protect_clause=protect_clause))

    if dry_run:
        prunable = _count_candidates(conn, base, protect_clause)
        return PruneReport(
            outcome="ok",
            dry_run=True,
            candidates=prunable + protected,
            protected=protected,
            deleted=0,
            policy=pol,
            cutoff=None if cutoff is None else cutoff.isoformat(),
        )

    deleted = 0
    answers_deleted = 0
    while True:
        ids = [
            r[0] for r in conn.execute(select_sql, {**base, "lim": policy.batch_size}).fetchall()
        ]
        if not ids:
            break
        if policy.protect == "none":
            # The two tables reference each other (answers.trace_id -> retrieval_traces AND
            # retrieval_traces.answer_id -> answers), so the pointer must be broken before
            # either delete can run: NULL the back-pointer, drop the answers, then the traces.
            # Deleting the answer rows is mandatory here, not a choice — the FK forbids
            # orphaning them. UNREACHABLE since the 2026-08-16 ruling (policy construction
            # refuses protect='none'); retained so a reversal is a considered diff.
            conn.execute(
                text("UPDATE km.retrieval_traces SET answer_id = NULL WHERE trace_id = ANY(:ids)"),
                {"ids": ids},
            )
            answers_deleted += int(
                conn.execute(
                    text("DELETE FROM km.answers WHERE trace_id = ANY(:ids) RETURNING answer_id"),
                    {"ids": ids},
                ).rowcount
                or 0
            )
        n = int(
            conn.execute(
                text("DELETE FROM km.retrieval_traces WHERE trace_id = ANY(:ids)"),
                {"ids": ids},
            ).rowcount
            or 0
        )
        deleted += n
        if n == 0:  # defensive: never spin if a concurrent writer took the rows
            break

    if deleted or actor is not None:
        ref: dict[str, Any] = {
            "policy": pol,
            "cutoff": None if cutoff is None else cutoff.isoformat(),
            "deleted": deleted,
            "protected": protected,
            "answers_deleted": answers_deleted,
            "filed_under": "OI-50",
        }
        if actor is not None:
            ref.update({"reason": reason, "via": "km traces prune", "ruling": "R-136-78"})
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref)"
                " VALUES (:actor, 'retrieval_traces.prune', CAST(:r AS jsonb))"
            ),
            {"actor": actor or "system:trace-retention", "r": json.dumps(ref)},
        )

    return PruneReport(
        outcome="ok",
        dry_run=False,
        candidates=deleted + protected,
        protected=protected,
        deleted=deleted,
        answers_deleted=answers_deleted,
        policy=pol,
        cutoff=None if cutoff is None else cutoff.isoformat(),
    )


def prune_retrieval_traces_engine(
    engine: Engine,
    policy: TraceRetentionPolicy,
    *,
    now: datetime | None = None,
    dry_run: bool = True,
    actor: str | None = None,
    reason: str | None = None,
) -> PruneReport:
    """:func:`prune_retrieval_traces` in ONE transaction on its own connection.

    Called by ``km traces prune`` (R-136-78): every delete batch and the audit row commit
    together or not at all.
    """
    with engine.begin() as conn:
        return prune_retrieval_traces(
            conn, policy, now=now, dry_run=dry_run, actor=actor, reason=reason
        )


@dataclass(frozen=True)
class TraceCensus:
    """Counts of ``km.retrieval_traces`` by retention class under a policy's BOUNDS.

    Computed whether or not the master switch is on (the dry run is the growth reading the
    owner asked for in R-136-79), and never writes.
    """

    total: int
    #: Traces with a ``km.answers`` row — kept forever as built (R-136-79, D-IMPL-170).
    answered: int
    #: Unanswered traces a bound selects — what an ENABLED ``--apply`` would delete.
    eligible: int
    #: Answered traces a bound selects — kept by ``protect='answered'``.
    answered_past_bound: int
    #: Unanswered traces no bound selects — kept. DERIVED (total - answered - eligible), so it is
    #: unreliable when ``capped``.
    unanswered_within_bound: int
    cutoff: datetime | None
    #: True when any count hit ``_COUNT_LIMIT`` (the counts are then lower bounds).
    capped: bool = False


def trace_census(
    conn: Connection, policy: TraceRetentionPolicy, *, now: datetime | None = None
) -> TraceCensus:
    """Count traces by class under ``policy``'s bounds, IGNORING its master switch. Read-only."""
    now = now or datetime.now(UTC)
    lim = {"lim": _COUNT_LIMIT}
    total = int(
        conn.execute(
            text("SELECT count(*) FROM (SELECT 1 FROM km.retrieval_traces LIMIT :lim) c"), lim
        ).scalar_one()
    )
    answered = int(
        conn.execute(
            text(
                "SELECT count(*) FROM (SELECT 1 FROM km.retrieval_traces t"
                " WHERE EXISTS (SELECT 1 FROM km.answers a WHERE a.trace_id = t.trace_id)"
                " LIMIT :lim) c"
            ),
            lim,
        ).scalar_one()
    )
    cutoff = _cutoff(policy, now)
    if policy.bounded:
        base = {"cutoff": cutoff, "max_rows": policy.max_rows}
        eligible = _count_candidates(conn, base, _PROTECT_ANSWERED)
        answered_past = _count_candidates(conn, base, _ONLY_ANSWERED)
    else:
        eligible = answered_past = 0
    return TraceCensus(
        total=total,
        answered=answered,
        eligible=eligible,
        answered_past_bound=answered_past,
        unanswered_within_bound=max(0, total - answered - eligible),
        cutoff=cutoff,
        capped=_COUNT_LIMIT in (total, answered, eligible, answered_past),
    )


#: Actor of a census row when the operator names none.
CENSUS_DEFAULT_ACTOR = "system:km-traces-prune"


def record_census(
    conn: Connection,
    census: TraceCensus,
    policy: TraceRetentionPolicy,
    *,
    actor: str | None = None,
    reason: str | None = None,
) -> None:
    """Write ONE ``retrieval_traces.census`` audit row for a dry run (R-136-78 "one audit row per
    run"; the census is R-136-79's trigger reading). Deletes nothing."""
    ref = {
        "dry_run": True,
        "switch_on": policy.enabled,
        "policy": _policy_dict(policy),
        "cutoff": None if census.cutoff is None else census.cutoff.isoformat(),
        "total": census.total,
        "answered": census.answered,
        "answered_past_bound": census.answered_past_bound,
        "unanswered_within_bound": census.unanswered_within_bound,
        "eligible": census.eligible,
        "capped": census.capped,
        "reason": reason,
        "via": "km traces prune",
        "ruling": "R-136-78",
        "filed_under": "OI-50",
    }
    conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref)"
            " VALUES (:actor, 'retrieval_traces.census', CAST(:r AS jsonb))"
        ),
        {"actor": actor or CENSUS_DEFAULT_ACTOR, "r": json.dumps(ref)},
    )
