"""OI-29 — the degradation ledger writer and its reader.

Generalized from sprint wave 1's ``km/retrieval/degrade.py`` (OI-122), whose contract is
inherited VERBATIM because it was already correct. That module was dark — committed, never
deployed, no worker restarted — which is exactly why absorbing it now costs nothing and
prevents a second degradation mechanism from ever existing (design §4).

THE CONTRACT, and why each clause is load-bearing:

* **Never raises.** Telemetry must not break the operation it observes. A failed marker write
  is logged and swallowed; an ask still returns its answer, a sweep still commits its flip.
* **Opens its OWN transaction**, deliberately OUTSIDE any caller transaction, so the marker
  survives a caller rollback. It takes the caller's ``engine`` when offered so the write rides
  the pool the caller already holds rather than minting a second connection against D-IMPL-69's
  exactly-tight budget (worst case 116/120).
* **Wire-safety (T10-DA-1).** A detail payload may carry an exception's TYPE NAME only, never
  its text: raw exception text can carry DSNs and internal state, and retrieval details reach
  the client. This module cannot enforce what a caller puts in ``detail`` — it enforces what it
  puts there itself, and :func:`exception_detail` is the sanctioned way to record an exception.
* **Throttled per class and severity** (``MARKER_MIN_INTERVAL_S``, in-process; the window is
  keyed by ``(class, severity)`` so a designed-outcome ``info`` row never silences a ``warn``
  row of the same class — session 119 ALERTS A2.0). A phase mismatch is a
  STANDING condition: one marker every few minutes is the signal, one per ask is a flood that
  buries it. The consequence is that a rendered count is a LOWER BOUND — and N worker processes
  multiply markers — so every surface must phrase counts as "at least N in the last W"
  (design §3.5 rule 2). The throttle is disclosed, not hidden.
* **Closed vocabulary.** ``cls`` must be a registered class. An unknown id is refused and logged
  at ERROR rather than written: a ledger that accepts arbitrary strings cannot be rendered as a
  catalog, and adding a class is a registry edit (design §3.3).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any

from sqlalchemy import text

from km.common.degradations import registry
from km.common.degradations.census_scope import excluded_doc_predicate

logger = logging.getLogger(__name__)

__all__ = [
    "MARKER_MIN_INTERVAL_S",
    "SEVERITIES",
    "exception_detail",
    "record",
    "recent",
    "reset_marker_throttle",
    "would_write",
]

#: Event severities. NOT the class tier: the tier is the worst posture a class may render, the
#: severity is what THIS occurrence was.
SEVERITIES = ("info", "warn", "fail")

#: Severity ordering, shared by the writer's SQL and every reader. Kept as data because "fail",
#: "info", "warn" sort alphabetically into exactly the wrong order — a trap worth one constant.
_SEV_RANK = {"info": 1, "warn": 2, "fail": 3}
_SEV_BY_RANK = {v: k for k, v in _SEV_RANK.items()}

#: Minimum seconds between two ledger rows for the SAME class AND SEVERITY, per process. See the
#: module docstring's throttle clause.
MARKER_MIN_INTERVAL_S = 300.0

_throttle_lock = threading.Lock()
#: Keyed by ``(class, severity)`` — session 119 lane ALERTS row A2.0
#: (eval/reports/session-119/lanes/alerts/probes/p15_throttle_masks_severity.out). With one window
#: per class, a writer that records a DESIGNED outcome at ``info`` would throttle the ``warn`` row
#: of a real loss behind it for the whole interval, so a severity split would SILENCE exactly the
#: rows it keeps amber. Per severity, an info row can never hide a warn/fail row (and the reverse:
#: a warn row does not hide the info rows a window-rate reader may later count). The DROP counter
#: (:data:`_dropped_since_last`) stays per CLASS: a lost write must be disclosed on the next
#: successful row of that class, whatever its severity.
_last_write: dict[tuple[str, str], float] = {}

#: Design §3.5 rule 1 — the second-order guard for §2.8 ``meta.marker_write_failed``. When a
#: write FAILS the row is gone for good; what must not also be lost is the KNOWLEDGE that it is
#: gone, because a reader that sees a clean count for a window in which writes were dropped is
#: being lied to by the surface built to stop exactly that. So the failure increments an
#: in-process counter and the next SUCCESSFUL row for that class carries the accumulated total
#: and resets it. A ceiling on honesty, not on truth: the lost occurrences stay lost, but the
#: window is now labelled INCOMPLETE instead of silently under-counted.
#:
#: ⚠ THROTTLED writes are NOT drops. The throttle is deliberate and already disclosed by every
#: surface's "≥ N in the last W" phrasing; counting it here would raise the incomplete-ledger
#: qualifier on every rendered line and train the reader to ignore it.
_dropped_since_last: dict[str, int] = {}

_INSERT_SQL = text(
    "INSERT INTO km.degradations"
    " (class, plane, severity, subject_type, subject_id, oi, detail, dropped_since_last)"
    " VALUES (:class, :plane, :severity, :subject_type, :subject_id, :oi,"
    "         CAST(:detail AS jsonb), :dropped_since_last)"
)

#: Index-backed by ``degradations_class_ts_idx (class, ts DESC)``: the class list is an equality
#: predicate and the time window a range on the second key. The wave-1 reader this replaces
#: carried its own "⚠ NOT index-backed" caveat against a 392k-row km.audit_log; that caveat
#: disappears with the seq scan (design §4).
#:
#: ``sev_rank`` carries the WORST event severity in the window, because design §3.1 is explicit
#: that the severity belongs to the occurrence and the class POSTURE is computed from a window
#: of them. Without it a reader can only count rows, and "one info-severity baseline row" and
#: "one FAIL" become the same posture — which is how a surface starts crying wolf, and then
#: stops being read.
#: OI-720 (session 136): an occurrence whose SUBJECT is a document no longer in the corpus
#: (``census_scope.excluded_doc_predicate``: rejected / superseded) is not counted in ``n`` /
#: ``last_ts`` / ``sev_rank`` — it is counted beside them as ``n_on_excluded_docs``, so the
#: exclusion is visible, never silent. The join probes ``km.documents`` (bounded by document
#: count) only for ``subject_type = 'document'`` rows; ``dropped`` stays over EVERY row — it is a
#: ledger-completeness flag, not a per-document count. Rows with no document subject are
#: untouched.
_RECENT_SQL = text(
    "SELECT g.class,"
    "       count(*) FILTER (WHERE x.doc_id IS NULL) AS n,"
    "       max(g.ts) FILTER (WHERE x.doc_id IS NULL) AS last_ts,"
    "       COALESCE(sum(g.dropped_since_last), 0) AS dropped,"
    "       max(CASE g.severity WHEN 'fail' THEN 3 WHEN 'warn' THEN 2 ELSE 1 END)"
    "         FILTER (WHERE x.doc_id IS NULL) AS sev_rank,"
    "       count(*) FILTER (WHERE x.doc_id IS NOT NULL) AS n_on_excluded_docs"
    "  FROM km.degradations g"
    "  LEFT JOIN km.documents x"
    "    ON g.subject_type = 'document' AND x.doc_id::text = g.subject_id"
    "   AND " + excluded_doc_predicate("x") + " WHERE g.class = ANY(:classes)"
    "   AND g.ts > now() - make_interval(hours => :h)"
    " GROUP BY g.class"
)


def reset_marker_throttle() -> None:
    """Clear the in-process throttle AND the dropped-write counter (tests; process start)."""
    with _throttle_lock:
        _last_write.clear()
        _dropped_since_last.clear()


def would_write(cls: str, severity: str = "warn") -> bool:
    """Would a THROTTLED :func:`record` for ``cls`` at ``severity`` write a row right now? A PEEK —
    never a write.

    ``severity`` selects the throttle window read (the window is keyed by ``(class, severity)``,
    session 119 ALERTS A2.0); its default ``warn`` is what the one caller,
    ``km.ingest.chunk._record_spot_check_crossing``, writes — so that caller's behaviour is
    unchanged.

    OI-266 (m9). The caller is a producer whose READING is expensive and whose write is cheap:
    ``km.ingest.chunk._record_spot_check_crossing`` runs the whole-corpus ``DUE_COUNTS_SQL``
    aggregate before this module's 300 s per-class throttle decides whether to keep anything, so
    on a corpus carrying a SUPPORTED language every chunk job paid for a reading the writer then
    dropped.

    ⚠ **What asking first does and does not buy** (work review MINOR-4). The window is stamped by
    a WRITE, and only a CROSSING writes. So: inside a window a crossing has stamped, the reading
    is skipped entirely; but a candidate document whose language is NOT due (the ordinary state
    once a language has a current ``spot_check%`` row) crosses nothing, stamps nothing, and still
    pays one reading per job — the PRE-EXISTING cost, bounded by the candidate gate. The saving
    is real and it is scoped to a live crossing; the fuller fix (a per-process time-based cache
    of the reading itself) is a named follow-up, not this row.

    Three properties, each the reason this is a function and not an inlined check:

    * **It does not stamp the window.** ``_last_write`` is READ under the lock and never
      written, so asking is not writing and the answer cannot suppress the write it was asked
      about.
    * **It answers False for a class the writer would REFUSE** — unknown, or state-shaped (a
      class whose home is its own table, design §1) — or for a ``severity`` outside
      :data:`SEVERITIES` (logged, like the writer's refusal), so a caller cannot pay for a
      reading that had no destination.
    * **It moves no drop counter.** A throttled write is not a DROPPED one (see
      :data:`_dropped_since_last`'s note), and a peek is less than a throttled write.

    The race is benign and deliberate: two workers may both peek True and one then be throttled
    at write time. The outcome is identical to today's — one row, one stamp — and the peek has
    only removed work. A window can at most DELAY a crossing by one interval; the next chunk job
    re-asks, and ``km health``'s ``lang.spot_check_due`` computes the same fact on demand.
    """
    try:
        entry = registry.get(cls)
    except KeyError:
        return False
    if entry.shape == "S":
        return False
    if severity not in SEVERITIES:
        # S120 ALERTS branch review NIT-4: `record` refuses this severity, so the peek agrees —
        # and says so as loudly, rather than answering True off a never-stamped window.
        logger.error(
            "degradations.would_write refused class %s: unknown severity %r (expected one of %s)",
            cls,
            severity,
            ", ".join(SEVERITIES),
        )
        return False
    with _throttle_lock:
        last = _last_write.get((entry.id, severity))
    return last is None or (time.monotonic() - last) >= MARKER_MIN_INTERVAL_S


def _take_dropped(cls: str) -> int:
    """Claim the accumulated drop count for ``cls`` and reset it (design §3.5 rule 1)."""
    with _throttle_lock:
        return _dropped_since_last.pop(cls, 0)


def _note_drop(cls: str, n: int = 1) -> None:
    """Record that ``n`` ledger write(s) for ``cls`` were LOST."""
    with _throttle_lock:
        _dropped_since_last[cls] = _dropped_since_last.get(cls, 0) + n


def exception_detail(exc: BaseException) -> dict[str, str]:
    """The sanctioned way to put an exception in a ``detail`` payload: TYPE NAME ONLY.

    Never ``str(exc)`` — T10-DA-1. Raw exception text can carry DSNs and internal state, and
    retrieval-plane details are rendered to the client.
    """
    return {"exception": type(exc).__name__}


def record(
    cls: str,
    *,
    severity: str = "warn",
    subject_type: str | None = None,
    subject_id: Any = None,
    detail: dict[str, Any] | None = None,
    engine: Any = None,
    conn: Any = None,
    throttle: bool = True,
) -> bool:
    """Write one ledger row for degradation class ``cls``. Never raises.

    Returns ``True`` when a row was written, ``False`` when the write was throttled, refused
    (unknown class / unknown severity) or failed. Callers ignore the return value in
    production — it exists so tests can assert the throttle without reading the database.

    ``throttle=False`` bypasses the per-(class, severity) interval. Use it ONLY for genuinely rare,
    individually-meaningful events (a gate flip, an unexplained cluster restart); never on a
    per-request path, which is what the throttle exists to protect the ledger from.

    ``conn`` — write inside the CALLER'S transaction instead of opening a private one. The two
    modes answer opposite questions and the choice is not stylistic:

    * default (own transaction) — *"did this degradation OCCUR?"*. An ask degraded to point-only
      whether or not the ask later blew up, so the marker must survive the caller's rollback.
    * ``conn=`` — *"did this degradation take EFFECT?"*. An advisory gate flip is only true if
      the claim UPDATE it describes commits; recording it out-of-band would put a flip in the
      ledger that never happened to the claims. This is the mode that REPLACES an in-transaction
      ``km.audit_log`` write (design §2.0 MOVE), and it preserves that write's atomicity exactly.

    In ``conn`` mode a failure is re-raised, not swallowed: the row is part of the caller's
    transaction, and silently dropping it while the transaction commits would produce the
    unrecorded degradation this whole design exists to eliminate.

    PUS exception (DESIGN §1.7 write side, r3 F9): on the PERSONAL plane a class of a model plane
    (``CORPUS_WRITE_DEGRADATION_PLANES``: llm/embed/model) is a corpus-global row, so a caller's ``conn=``
    is IGNORED for it: the row takes its own short transaction on the corpus engine and a failure is
    logged and swallowed (returns ``False``), never re-raised. Do not rely on raise-on-failure there.
    """
    try:
        entry = registry.get(cls)
    except KeyError as exc:
        # Loud, but not fatal: an unregistered class is a programming error, and a telemetry
        # writer that raises would turn it into an outage. It is NOT silently written either —
        # a ledger row for a class no catalog knows about cannot be rendered anywhere.
        logger.error("degradations.record refused an unknown class: %s", exc)
        return False
    if severity not in SEVERITIES:
        logger.error(
            "degradations.record refused class %s: unknown severity %r (expected one of %s)",
            cls,
            severity,
            ", ".join(SEVERITIES),
        )
        return False
    if entry.shape == "S":
        # A state-shaped class is already durably recorded in its own home table. Writing a
        # ledger row for it would create the second source of truth design §1 rejects — the
        # exact failure mode a discoverability system must not have.
        logger.error(
            "degradations.record refused state-shaped class %s (its home is: %s)",
            cls,
            entry.persists,
        )
        return False

    if throttle:
        now = time.monotonic()
        key = (entry.id, severity)
        with _throttle_lock:
            last = _last_write.get(key)
            if last is not None and (now - last) < MARKER_MIN_INTERVAL_S:
                return False
            _last_write[key] = now

    # Claimed BEFORE the attempt and handed back on failure, so a drop count is never destroyed
    # by the very write that was supposed to disclose it (design §3.5 rule 1).
    dropped = _take_dropped(entry.id)
    params = {
        "class": entry.id,
        "plane": entry.plane,
        "severity": severity,
        "subject_type": subject_type,
        "subject_id": None if subject_id is None else str(subject_id),
        "oi": entry.oi,
        "detail": json.dumps(detail or {}, ensure_ascii=False, default=str),
        "dropped_since_last": dropped,
    }
    # PUS T1.5 (DESIGN §1.7 write side, r3 F9): on the personal plane a model-plane class is a
    # corpus-global row. It is written to km through its OWN short corpus transaction and never on
    # the caller's (personal stage) connection, so a stage rollback cannot drop it and a corpus-side
    # failure cannot fail the stage; per-document classes of every other plane stay in km_personal.
    from km.common import db as _db

    # PUS-DEC-2: one class of another plane goes too, BY CLASS (CORPUS_WRITE_DEGRADATION_CLASSES).
    corpus_global = _db.current_plane() == "personal" and (
        entry.plane in _db.CORPUS_WRITE_DEGRADATION_PLANES
        or entry.id in _db.CORPUS_WRITE_DEGRADATION_CLASSES
    )
    if corpus_global:
        conn = None
        engine = _db.get_corpus_engine()
    if conn is not None:
        # Caller's transaction: atomic with the change it describes, and NOT swallowed. The
        # drop is still COUNTED before re-raising — a caller that catches this loses the row,
        # and the next successful write must say the window is incomplete.
        try:
            conn.execute(_INSERT_SQL, params)
        except Exception:
            _note_drop(entry.id, dropped + 1)
            raise
        return True
    try:
        if engine is None:
            from km.common.db import get_engine

            engine = get_engine()
        # engine.begin() checks out a SEPARATE connection with its own transaction, so the row
        # survives whatever happens to the caller's transaction. That is the point.
        with engine.begin() as own:
            own.execute(_INSERT_SQL, params)
        return True
    except Exception as exc:  # noqa: BLE001 — telemetry must never break its caller
        # §2.8 meta.marker_write_failed: this swallow IS the second-order class, and the §3.5
        # guard is what stops it being invisible — the occurrence is lost, the fact of the loss
        # is not. The ERROR log stays: it is the only trace with a stack-adjacent timestamp.
        _note_drop(entry.id, dropped + 1)
        logger.error("degradations.record failed for %s (swallowed): %s", cls, exc)
        return False


def recent(conn: Any, classes: list[str] | tuple[str, ...], hours: int) -> dict[str, Any]:
    """Summarise the last ``hours`` of ledger rows for ``classes``. Read-only, index-backed.

    Returns ``{n_total, last_ts, dropped, worst_severity, n_on_excluded_docs, excluded_by_class,
    by_class: {class: {n, last_ts, dropped, worst_severity, n_on_excluded_docs}}}``.

    OI-720: ``n`` excludes occurrences on rejected / superseded documents; those are counted in
    ``n_on_excluded_docs`` / ``excluded_by_class``. A class seen ONLY on excluded documents is
    absent from ``by_class`` (presence there means "fired on a live subject").

    ``dropped`` > 0 means the ledger is INCOMPLETE for the window and the caller must say so
    rather than present the count as exact (design §3.5). ``worst_severity`` is the worst
    OCCURRENCE severity seen (``None`` when the window is empty) — a count alone cannot tell a
    routine info-severity row from a FAIL, and a posture computed from counts alone is a posture
    that either cries wolf or misses one.
    """
    by_class: dict[str, dict[str, Any]] = {}
    excluded_by_class: dict[str, int] = {}
    dropped_total = 0
    rows = conn.execute(_RECENT_SQL, {"classes": list(classes), "h": int(hours)}).mappings()
    for row in rows:
        # .get(), not [], so a caller's canned/older row shape degrades to "severity unknown"
        # instead of raising inside a telemetry reader.
        rank = row.get("sev_rank") if hasattr(row, "get") else None
        excluded = int((row.get("n_on_excluded_docs") if hasattr(row, "get") else None) or 0)
        if excluded:
            excluded_by_class[str(row["class"])] = excluded
        dropped_total += int(row["dropped"] or 0)
        # PRESENCE in `by_class` keeps its meaning — "fired on a live subject in the window":
        # callers test `by.get(cls)` / `c in by` as "it fired" (e.g. ask_degradations' FAIL on
        # retrieval.phase_mismatch). A class seen ONLY on excluded documents is therefore left
        # out of `by_class` and named in `excluded_by_class`.
        if not int(row["n"] or 0):
            continue
        by_class[str(row["class"])] = {
            "n": int(row["n"] or 0),
            "last_ts": row["last_ts"],
            "dropped": int(row["dropped"] or 0),
            "worst_severity": _SEV_BY_RANK.get(int(rank)) if rank else None,
            "n_on_excluded_docs": excluded,
        }
    ranks = [
        _SEV_RANK[v["worst_severity"]] for v in by_class.values() if v["worst_severity"] is not None
    ]
    return {
        "n_total": sum(v["n"] for v in by_class.values()),
        "last_ts": max((v["last_ts"] for v in by_class.values() if v["last_ts"]), default=None),
        # every row's lost writes, an excluded-only class's included: completeness, not a count
        "dropped": dropped_total,
        "worst_severity": _SEV_BY_RANK[max(ranks)] if ranks else None,
        "n_on_excluded_docs": sum(excluded_by_class.values()),
        "excluded_by_class": excluded_by_class,
        "by_class": by_class,
    }
