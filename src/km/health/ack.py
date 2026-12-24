"""OI-1330 (child (d) of OI-1328, owner R-147-279) — standing vs NEW failures and quarantines.

WHY. Incremental ingests into an existing store are the normal case. Before this module the store-wide
readers counted every failed job and every quarantine the same way: 60 failed ``regen_pages`` jobs from
the day before the 2026-12-20 ingest kept ``jobs.failed`` FAIL (and the wake's W2 lit) for the whole
run, so a new failure of the same class could not raise anything (an open alert key writes no second
row), while the run's one new document quarantine (CHUNK_STATS) showed only as a count delta.

THE MODEL.

* An EVENT is one failed job or one quarantine, with an IDENTITY and a FINGERPRINT read off the live
  row (:func:`read_failed_jobs`, :func:`read_quarantines`):

  - failed job: ``job:<job_id>``; fingerprint ``reason_code|claimed_at|finished_at`` (integer
    microseconds since the epoch, computed in SQL) — a requeued job
    that fails again carries new stamps, so it is a NEW event even under the same id;
  - document quarantine: ``doc:<doc_id>``; fingerprint ``<code>|<id of the newest 'quarantine' audit
    row for the document>`` — ``km.ingest.quarantine.apply_quarantine`` (the one writer) logs every
    document quarantine, so one that is lifted and comes back, even with the same code, is NEW;
  - region quarantine: ``region:<doc_id>:<page_start>-<page_end>:<code>``; fingerprint
    ``<code>|<region_id>``. A re-raise after a lift, or a re-extraction (which deletes and re-inserts a
    document's regions), writes a new row, so it is a NEW event.

* An ACKNOWLEDGEMENT is one append-only ``km.audit_log`` row, ``action = 'health.ack'``, written ONLY by
  ``km health-ack`` (dry-run by default; actor, ruling and reason REQUIRED, never defaulted — the
  ``km health-defer`` shape). It lists the events it covers, each with the fingerprint read LIVE at
  write time (never typed). It holds for an event only while the live fingerprint is the same. A later
  row with ``revokes = <audit id>`` ends it (reversible; nothing is UPDATEd or deleted). A row the CLI
  did not write (no ``via``) is inert; an unreadable acknowledgement store reads as NO acknowledgement
  (fail-safe: everything alerts).

* ACKNOWLEDGEMENT IS THE ONLY SILENCER. The BASELINE (the open, else newest, ingest session's start)
  only LABELS an unacknowledged event "new this ingest" or "from before it"; it never quiets one.
  Quarantine rows carry no timestamp, so for them the label reads the document's ``ingested_at``.

The read of acknowledgements is index-backed (migration 0095's partial index on the literal action,
the 0038 / 0072 shape): ``km.audit_log`` is large and an unindexed read is the OI-201 cost class.
"""

from __future__ import annotations

import datetime as _dt
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from km.common.degradations import census_scope
from km.common.jsonl import jsonl_lines

__all__ = [
    "ACK_ACTION",
    "ACK_KINDS",
    "ACK_VIA",
    "AckRefused",
    "WAKE_QUARANTINED_DOCS_SQL",
    "WAKE_UNACKED_FAILED_SQL",
    "AckSet",
    "Event",
    "Split",
    "baseline",
    "describe_acks",
    "describe_unacked",
    "names",
    "read_acks",
    "read_failed_jobs",
    "read_quarantines",
    "read_splits",
    "shown_order",
    "split",
    "write_ack",
    "write_revoke",
]

#: The audit action. ⚠ Migration 0095's partial-index predicate is the SAME literal; the reader inlines
#: it (a bound parameter defeats a partial index — store.py's session-57 finding).
ACK_ACTION = "health.ack"
ACK_VIA = "km health-ack"

#: What an acknowledgement may cover. CLOSED.
KIND_FAILED_JOBS = "failed_jobs"
KIND_QUARANTINES = "quarantines"
ACK_KINDS: tuple[str, ...] = (KIND_FAILED_JOBS, KIND_QUARANTINES)

_READ_SQL = text(
    "SELECT id, ts, actor, ref FROM km.audit_log"
    " WHERE action = 'health.ack' AND ref->>'via' = 'km health-ack'"
    " ORDER BY id"
)
assert f"action = '{ACK_ACTION}'" in str(_READ_SQL)
assert ACK_VIA in str(_READ_SQL)

_INSERT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref)"
    " VALUES (:actor, :action, CAST(:ref AS jsonb)) RETURNING id"
)

# A failed job's terminal stamps. `requeue_stale`'s STALE_MAX_ATTEMPTS arm sets no finished_at, so the
# "when" of a failure is finished_at, else claimed_at. No index on status='failed' exists; this is the
# same km.jobs pass `progress()` already makes on every `km health` / `km status` (GROUP BY status).
#: A failed job's FINGERPRINT, computed in SQL (integer microseconds, never a rendered timestamp) so the
#: wake's SQL-only reader (:data:`WAKE_UNACKED_FAILED_SQL`) and this module compare the same text.
_JOB_FP_SQL = (
    "COALESCE(j.reason_code, '') || '|'"
    " || COALESCE(((EXTRACT(EPOCH FROM j.claimed_at) * 1000000)::bigint)::text, '') || '|'"
    " || COALESCE(((EXTRACT(EPOCH FROM j.finished_at) * 1000000)::bigint)::text, '')"
)

_FAILED_JOBS_SQL = text(
    "SELECT j.job_id, j.stage, j.doc_id::text AS doc_id, j.reason_code, j.claimed_at,"
    " j.finished_at, " + _JOB_FP_SQL + " AS fp"
    " FROM km.jobs j WHERE j.status = 'failed' ORDER BY j.job_id"
)

#: The live acknowledgement items in SQL (newest live row per key wins; revoked rows dropped) — the
#: SAME derivation :func:`read_acks` makes in Python, for the drain wake (scripts/w8-5/drain/
#: wake_check.sh), which reads the store with psql only. Lockstep-pinned by
#: tests/unit/health/test_oi1330_ack.py. (A malformed ``revokes`` value fails this read loudly —
#: the wake records a failed read — where the Python reader skips it; the CLI never writes one.)
_WAKE_ACK_CTE = (
    "WITH a AS (SELECT id, ref FROM km.audit_log"
    "            WHERE action = 'health.ack' AND ref->>'via' = 'km health-ack'),"
    " r AS (SELECT (ref->>'revokes')::bigint AS id FROM a WHERE ref ? 'revokes'),"
    " i AS (SELECT DISTINCT ON (it->>'key') it->>'key' AS key, it->>'fp' AS fp"
    "         FROM a CROSS JOIN LATERAL jsonb_array_elements("
    "              CASE WHEN jsonb_typeof(a.ref->'items') = 'array' THEN a.ref->'items'"
    "                   ELSE '[]'::jsonb END) it"
    "        WHERE NOT (a.ref ? 'revokes')"
    "          AND a.id NOT IN (SELECT id FROM r WHERE id IS NOT NULL)"
    "          AND jsonb_typeof(it) = 'object' AND COALESCE(it->>'key', '') <> ''"
    "        ORDER BY it->>'key', a.id DESC)"
)

#: Wake read: ``stage|unacknowledged failed jobs`` (W2 reads only these, OI-1330).
WAKE_UNACKED_FAILED_SQL = (
    _WAKE_ACK_CTE + " SELECT j.stage, count(*) FROM km.jobs j"
    " LEFT JOIN i ON i.key = 'job:' || j.job_id::text"
    " WHERE j.status = 'failed' AND (i.fp IS NULL OR i.fp <> (" + _JOB_FP_SQL + "))"
    " GROUP BY 1 ORDER BY 1"
)

#: A document quarantine's FINGERPRINT (alias ``d``): the code and the id of the newest document-scope
#: ``quarantine`` audit row for it (``apply_quarantine`` writes one per quarantine; ``pages`` is null
#: for document scope). Migration 0095's ``audit_log_quarantine_doc_idx`` serves the lookup. Shared by
#: the Python reader and the wake read, so the two compare the same text.
_DOC_QFP_SQL = (
    "COALESCE(d.quarantine_code, 'UNKNOWN') || '|' || COALESCE(("
    "SELECT max(qa.id) FROM km.audit_log qa WHERE qa.action = 'quarantine'"
    " AND qa.ref->>'doc_id' = d.doc_id::text"
    " AND COALESCE(qa.ref->'pages', 'null'::jsonb) = 'null'::jsonb)::text, '')"
)

#: Wake read: ``doc_id|code|acknowledged(t/f)|instance`` for every document-scope quarantine
#: (OI-1330 (b)); ``instance`` is the fingerprint's audit id ('' when none), so a quarantine lifted and
#: raised again is a NEW wake row.
WAKE_QUARANTINED_DOCS_SQL = (
    _WAKE_ACK_CTE + " SELECT d.doc_id::text, COALESCE(d.quarantine_code, 'UNKNOWN') AS code,"
    " (i.fp IS NOT NULL AND i.fp = (" + _DOC_QFP_SQL + ")) AS acked,"
    " split_part((" + _DOC_QFP_SQL + "), '|', 2) AS instance"
    " FROM km.documents d LEFT JOIN i ON i.key = 'doc:' || d.doc_id::text"
    " WHERE d.status = 'quarantined' ORDER BY 1 LIMIT 1000"
)

_QUARANTINED_DOCS_SQL = text(
    "SELECT d.doc_id::text AS doc_id, COALESCE(d.quarantine_code, 'UNKNOWN') AS code,"
    " d.ingested_at, " + _DOC_QFP_SQL + " AS fp"
    " FROM km.documents d WHERE d.status = 'quarantined'"  # documents_status_idx
    " ORDER BY d.ingested_at, d.doc_id"
)

#: Region quarantines on LIVE documents only (OI-720's census scope: a rejected / superseded document's
#: regions are not in the corpus and are counted apart by the census line).
_QUARANTINED_REGIONS_SQL = text(
    "SELECT r.doc_id::text AS doc_id, r.page_start, r.page_end, r.region_id::text AS region_id,"
    "       COALESCE(r.quarantine_code, 'UNKNOWN') AS code, d.ingested_at"
    "  FROM km.doc_regions r JOIN km.documents d ON d.doc_id = r.doc_id"
    " WHERE r.status = 'quarantined' AND "
    + census_scope.live_doc_predicate("d")
    + " ORDER BY d.ingested_at, r.doc_id, r.page_start NULLS FIRST, r.page_end NULLS FIRST"
)

_BASELINE_SQL = text(
    "SELECT session_id, started_at FROM km.ingest_sessions"
    " ORDER BY (ended_at IS NULL) DESC, started_at DESC LIMIT 1"
)


class AckRefused(ValueError):
    """The write was refused; the message says why. Nothing was written."""


@dataclass(frozen=True)
class Event:
    """One failed job or one quarantine. Data only."""

    key: str
    fingerprint: str
    #: ``failed_job`` | ``doc_quarantine`` | ``region_quarantine``
    kind: str
    #: the moment the label "new this ingest" is read from (failure stamp, or the document's ingest)
    at: _dt.datetime | None
    doc_id: str | None = None
    code: str | None = None
    stage: str | None = None
    job_id: int | None = None
    pages: str | None = None

    def label(self) -> str:
        """The short human name: ``job 123 regen_pages`` / ``doc <uuid> CHUNK_STATS`` /
        ``doc <uuid> p3-7 OCR_RUNAWAY``."""
        if self.kind == "failed_job":
            return f"job {self.job_id} {self.stage}"
        if self.kind == "region_quarantine":
            return f"doc {self.doc_id} p{self.pages} {self.code}"
        return f"doc {self.doc_id} {self.code}"

    def as_item(self) -> dict[str, Any]:
        item: dict[str, Any] = {"key": self.key, "fp": self.fingerprint}
        for name in ("doc_id", "code", "stage", "job_id", "pages"):
            value = getattr(self, name)
            if value is not None:
                item[name] = value
        return item


def read_failed_jobs(conn: Any) -> list[Event]:
    out: list[Event] = []
    for r in conn.execute(_FAILED_JOBS_SQL).mappings():
        reason = str(r["reason_code"] or "")
        out.append(
            Event(
                key=f"job:{int(r['job_id'])}",
                fingerprint=str(r["fp"]),
                kind="failed_job",
                at=r["finished_at"] or r["claimed_at"],
                doc_id=r["doc_id"],
                code=reason or None,
                stage=str(r["stage"]),
                job_id=int(r["job_id"]),
            )
        )
    return out


def _pages(ps: Any, pe: Any) -> str:
    return f"{'' if ps is None else int(ps)}-{'' if pe is None else int(pe)}"


def read_quarantines(conn: Any) -> list[Event]:
    """Document-scope quarantines, then region-scope ones on live documents."""
    out: list[Event] = []
    for r in conn.execute(_QUARANTINED_DOCS_SQL).mappings():
        out.append(
            Event(
                key=f"doc:{r['doc_id']}",
                fingerprint=str(r["fp"]),
                kind="doc_quarantine",
                at=r["ingested_at"],
                doc_id=str(r["doc_id"]),
                code=str(r["code"]),
            )
        )
    for r in conn.execute(_QUARANTINED_REGIONS_SQL).mappings():
        pages = _pages(r["page_start"], r["page_end"])
        out.append(
            Event(
                key=f"region:{r['doc_id']}:{pages}:{r['code']}",
                fingerprint=f"{r['code']}|{r['region_id']}",
                kind="region_quarantine",
                at=r["ingested_at"],
                doc_id=str(r["doc_id"]),
                code=str(r["code"]),
                pages=pages,
            )
        )
    return out


@dataclass(frozen=True)
class AckSet:
    """Every live acknowledgement: event key -> (fingerprint, audit id). Data only."""

    by_key: dict[str, tuple[str, int]] = field(default_factory=dict)
    #: audit ids of the acknowledgement rows that are live (not revoked)
    live_rows: tuple[int, ...] = ()
    #: None = read fine; otherwise why the read failed (then nothing is acknowledged)
    error: str | None = None

    def covers(self, event: Event) -> int | None:
        """The audit id that acknowledges ``event`` as it stands now, else None."""
        hit = self.by_key.get(event.key)
        if hit is None or hit[0] != event.fingerprint:
            return None
        return hit[1]


def read_acks(conn: Any) -> AckSet:
    """Every live acknowledgement. NEVER raises: an unreadable store is reported in ``error`` and
    acknowledges nothing (fail-safe — a broken read must never silence an alert). The read runs in a
    SAVEPOINT so a failure does not abort the caller's transaction."""
    try:
        with conn.begin_nested():
            rows = list(conn.execute(_READ_SQL).mappings())
    except Exception as exc:  # noqa: BLE001 — reported, never raised
        first = (jsonl_lines(str(exc)) or [""])[0]  # OI-740: split on "\n" only
        return AckSet(error=f"{type(exc).__name__}: {first}"[:240])
    revoked: set[int] = set()
    acks: list[tuple[int, dict[str, Any]]] = []
    for row in rows:
        ref = row["ref"]
        if isinstance(ref, str):
            ref = json.loads(ref)
        if not isinstance(ref, dict):
            continue
        if ref.get("revokes") is not None:
            try:
                revoked.add(int(ref["revokes"]))
            except (TypeError, ValueError):
                continue
            continue
        acks.append((int(row["id"]), ref))
    by_key: dict[str, tuple[str, int]] = {}
    live: list[int] = []
    for audit_id, ref in acks:  # oldest first: a newer row covering the same key wins
        if audit_id in revoked:
            continue
        items = ref.get("items")
        if not isinstance(items, list):
            continue
        live.append(audit_id)
        for item in items:
            if isinstance(item, dict) and item.get("key"):
                by_key[str(item["key"])] = (str(item.get("fp") or ""), audit_id)
    return AckSet(by_key=by_key, live_rows=tuple(live))


@dataclass(frozen=True)
class Baseline:
    session_id: int | None
    started_at: _dt.datetime | None

    def describe(self) -> str:
        if self.started_at is None:
            return "no ingest session"
        return f"ingest session {self.session_id} start {self.started_at.isoformat(timespec='seconds')}"


def baseline(conn: Any) -> Baseline:
    """The open, else newest, ingest session's start. Never raises (a failed read = no baseline:
    every unacknowledged event then reads "new")."""
    try:
        with conn.begin_nested():
            row = conn.execute(_BASELINE_SQL).mappings().first()
    except Exception:  # noqa: BLE001
        return Baseline(None, None)
    if row is None:
        return Baseline(None, None)
    return Baseline(int(row["session_id"]), row["started_at"])


@dataclass(frozen=True)
class Split:
    """Events split three ways. ``new`` and ``before_baseline`` (the standing ones) are both UNACKNOWLEDGED (both alert).

    The field is not named ``standing``: tests/unit/graph/test_cf1_inert.py reserves that name for the entities column."""

    acknowledged: list[tuple[Event, int]]
    #: unacknowledged, at or after the baseline (or no baseline / no timestamp)
    new: list[Event]
    #: unacknowledged, from before the baseline
    before_baseline: list[Event]
    baseline: Baseline
    ack_error: str | None = None

    @property
    def unacknowledged(self) -> list[Event]:
        return [*self.new, *self.before_baseline]

    def only(self, kind: str) -> Split:
        """The same split restricted to one event kind (``doc_quarantine`` / ``region_quarantine``)."""
        return Split(
            [(e, a) for e, a in self.acknowledged if e.kind == kind],
            [e for e in self.new if e.kind == kind],
            [e for e in self.before_baseline if e.kind == kind],
            self.baseline,
            self.ack_error,
        )

    def counts(self) -> dict[str, Any]:
        return {
            "acknowledged": len(self.acknowledged),
            "unacknowledged": len(self.new) + len(self.before_baseline),
            "new_since_baseline": len(self.new),
            "standing_before_baseline": len(self.before_baseline),
            "baseline": self.baseline.describe(),
            "ack_rows": sorted({a for _e, a in self.acknowledged}),
            "ack_read_error": self.ack_error,
        }


def split(events: Iterable[Event], acks: AckSet, base: Baseline) -> Split:
    """PURE. Acknowledged (fingerprint unchanged) / new since the baseline / standing before it."""
    acked: list[tuple[Event, int]] = []
    new: list[Event] = []
    standing: list[Event] = []
    for ev in events:
        audit_id = acks.covers(ev)
        if audit_id is not None:
            acked.append((ev, audit_id))
        elif base.started_at is not None and ev.at is not None and ev.at < base.started_at:
            standing.append(ev)
        else:
            new.append(ev)
    return Split(acked, new, standing, base, acks.error)


def names(events: Iterable[Event], cap: int = 8) -> str:
    """``label, label, … +N more`` in the order given (callers pass newest first)."""
    evs = list(events)
    shown = ", ".join(e.label() for e in evs[:cap])
    if len(evs) > cap:
        shown += f", +{len(evs) - cap} more"
    return shown


def describe_acks(sp: Split) -> str:
    parts = []
    if sp.acknowledged:
        rows = sorted({a for _e, a in sp.acknowledged})
        parts.append(
            f"acknowledged {len(sp.acknowledged)} (km health-ack audit "
            + ", ".join(map(str, rows[:5]))
            + (f", +{len(rows) - 5} more" if len(rows) > 5 else "")
            + ")"
        )
    if sp.ack_error:
        parts.append(f"acknowledgements UNREADABLE ({sp.ack_error}) — none applied")
    return "".join(f" · {p}" for p in parts)


def describe_unacked(sp: Split, noun: str) -> str:
    """``unacknowledged N: NEW since <baseline> k (<names>) · from before it m``."""
    if not sp.unacknowledged:
        return f"0 unacknowledged {noun}"
    head = (
        f"unacknowledged {len(sp.unacknowledged)}: NEW since {sp.baseline.describe()} {len(sp.new)}"
    )
    if sp.new:
        head += f" ({names(shown_order(sp.new))})"
    if sp.before_baseline:
        head += f" · from before it {len(sp.before_baseline)} ({names(shown_order(sp.before_baseline), 3)})"
    return head


def shown_order(events: Iterable[Event]) -> list[Event]:
    """The order events are NAMED in: document-scope quarantines before region-scope ones (a whole
    document out of answers is the larger loss, and an OCR-heavy ingest can carry dozens of designed
    region quarantines), then newest first (the failure stamp, else the document's ingest)."""
    return sorted(
        events,
        key=lambda e: (
            e.kind == "region_quarantine",
            -(e.at.timestamp() if e.at is not None else 0.0),
            e.key,
        ),
    )


def read_splits(conn: Any) -> tuple[Split, Split]:
    """``(failed jobs, quarantines)`` split against one acknowledgement read and one baseline — the
    `km status` reader (the health checks read each half in their own producer)."""
    acks, base = read_acks(conn), baseline(conn)
    return split(read_failed_jobs(conn), acks, base), split(read_quarantines(conn), acks, base)


# --- the writers (km health-ack is the ONE caller) ---------------------------------------------


def _require(ruling: str, reason: str, actor: str) -> None:
    for name, value in (("ruling", ruling), ("reason", reason), ("actor", actor)):
        if not (value and value.strip()):
            raise AckRefused(f"--{name} is required and may not be blank")


def select_events(
    conn: Any,
    kind: str,
    *,
    stages: Iterable[str] = (),
    job_ids: Iterable[int] = (),
    codes: Iterable[str] = (),
    doc_ids: Iterable[str] = (),
) -> tuple[list[Event], AckSet]:
    """The UNACKNOWLEDGED live events an acknowledgement of ``kind`` would cover, filtered. Read live —
    an id that is not a current unacknowledged event is refused, never acknowledged blind."""
    if kind not in ACK_KINDS:
        raise AckRefused(f"--kind {kind!r} is not one of {', '.join(ACK_KINDS)}")
    acks = read_acks(conn)
    if acks.error:
        raise AckRefused(f"the acknowledgement store is unreadable ({acks.error}); nothing written")
    stages, job_ids = set(stages), {int(j) for j in job_ids}
    codes, doc_ids = set(codes), {str(d) for d in doc_ids}
    if kind == KIND_FAILED_JOBS:
        if codes or doc_ids:
            raise AckRefused(
                "--code / --doc-id select quarantines; failed jobs take --stage / --job-id"
            )
        events = read_failed_jobs(conn)
        pool = [e for e in events if acks.covers(e) is None]
        missing = sorted(j for j in job_ids if j not in {e.job_id for e in pool})
        if missing:
            raise AckRefused(
                "not a currently failed, unacknowledged job: " + ", ".join(map(str, missing))
            )
        chosen = [
            e
            for e in pool
            if (not stages or e.stage in stages) and (not job_ids or e.job_id in job_ids)
        ]
    else:
        if stages or job_ids:
            raise AckRefused(
                "--stage / --job-id select failed jobs; quarantines take --code / --doc-id"
            )
        events = read_quarantines(conn)
        pool = [e for e in events if acks.covers(e) is None]
        missing = sorted(d for d in doc_ids if d not in {e.doc_id for e in pool})
        if missing:
            raise AckRefused(
                "no current unacknowledged quarantine on document: " + ", ".join(missing)
            )
        chosen = [
            e
            for e in pool
            if (not codes or e.code in codes) and (not doc_ids or e.doc_id in doc_ids)
        ]
    if not chosen:
        raise AckRefused(
            f"no unacknowledged {kind.replace('_', ' ')} match — nothing to acknowledge"
        )
    return chosen, acks


def write_ack(
    conn: Any,
    *,
    kind: str,
    ruling: str,
    reason: str,
    actor: str,
    stages: Iterable[str] = (),
    job_ids: Iterable[int] = (),
    codes: Iterable[str] = (),
    doc_ids: Iterable[str] = (),
    expect_count: int | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    """Build (and with ``apply`` write) ONE ``health.ack`` row covering the selected live events.
    Returns the row's ``ref`` plus ``audit_id`` (None on a dry run) and ``actor``.

    ``expect_count`` (the dry run's ``n_items``) refuses when the selection moved since the dry run —
    a failure that landed in between is then never acknowledged unseen."""
    _require(ruling, reason, actor)
    stages, job_ids, codes, doc_ids = list(stages), list(job_ids), list(codes), list(doc_ids)
    chosen, _acks = select_events(
        conn, kind, stages=stages, job_ids=job_ids, codes=codes, doc_ids=doc_ids
    )
    if expect_count is not None and int(expect_count) != len(chosen):
        raise AckRefused(
            f"the selection holds {len(chosen)} event(s), not the expected {int(expect_count)} — "
            "it moved since the dry run; dry-run again"
        )
    ref: dict[str, Any] = {
        "kind": kind,
        "ruling": ruling.strip(),
        "reason": reason.strip(),
        "filters": {
            "stage": sorted(stages),
            "job_id": sorted(int(j) for j in job_ids),
            "code": sorted(codes),
            "doc_id": sorted(doc_ids),
        },
        "n_items": len(chosen),
        "items": [e.as_item() for e in chosen],
        "via": ACK_VIA,
    }
    audit_id = None
    if apply:
        audit_id = int(
            conn.execute(
                _INSERT_SQL,
                {"actor": actor.strip(), "action": ACK_ACTION, "ref": json.dumps(ref)},
            ).scalar_one()
        )
    return {**ref, "audit_id": audit_id, "actor": actor.strip()}


def write_revoke(
    conn: Any, *, revokes: int, ruling: str, reason: str, actor: str, apply: bool = False
) -> dict[str, Any]:
    """Build (and with ``apply`` write) ONE row ending acknowledgement row ``revokes``: its events
    alert again. The revoked row itself is never touched."""
    _require(ruling, reason, actor)
    acks = read_acks(conn)
    if acks.error:
        raise AckRefused(f"the acknowledgement store is unreadable ({acks.error}); nothing written")
    if int(revokes) not in acks.live_rows:
        raise AckRefused(
            f"audit row {revokes} is not a live acknowledgement (never one, or revoked)"
        )
    ref = {
        "revokes": int(revokes),
        "ruling": ruling.strip(),
        "reason": reason.strip(),
        "via": ACK_VIA,
    }
    audit_id = None
    if apply:
        audit_id = int(
            conn.execute(
                _INSERT_SQL,
                {"actor": actor.strip(), "action": ACK_ACTION, "ref": json.dumps(ref)},
            ).scalar_one()
        )
    return {**ref, "audit_id": audit_id, "actor": actor.strip()}
