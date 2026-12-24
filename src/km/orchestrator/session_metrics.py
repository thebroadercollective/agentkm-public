"""OI-605 (owner ruling R-122-20) — maintained, constant-cost INGESTION-SESSION metrics.

Replaces whole-store census instruments (the retired ``advisory.rate_drift`` bounded census, OI-601;
R-121-10's cost flags; the OI-721 probes that cannot read at STORE-W's scale) with rows maintained as
the pipeline runs (migration 0059):

* ``km.ingest_sessions`` — one row per ingestion session; at most one OPEN (a partial unique index).
* ``km.ingest_session_metrics`` — per-(session, document, stage, metric, key) rows, written by
  :func:`km.orchestrator.core.run_job` INSIDE the stage transaction, under a SAVEPOINT: a telemetry
  failure degrades to one ``metrics_write_failed`` row and never rolls a stage back (the OI-392
  ``write_job_usage`` precedent). No open session ⇒ nothing is written.

Two writers feed it:

* GENERIC (every stage, from ``run_job``): the job outcome (``done`` / ``retry`` / ``failed`` / the
  three FREE requeue verdicts — timeouts are ``requeue_timeout``), the done job's gate
  ``reason_code`` (quarantines by code), model calls + slot-milliseconds per ENGINE and tokens per
  model ALIAS (the per-job accumulator books tokens by the client's pre-placement alias; per-ENGINE
  tokens are not recorded anywhere today — see the lane report).
* STAGE HOOKS: a handler MAY define ``session_metrics(conn, job, prep) -> list[Metric]``; ``run_job``
  calls it after ``commit`` in the same transaction and savepoint. A raising hook loses only its own
  metrics (one ``metrics_write_failed`` row); the generic half is written separately.

Session totals are a SUM over the session's rows — at most a few thousand documents × a few dozen
rows — read through the primary key's leading column; there is no single hot counter row, so the 16
concurrent extract workers never contend.

The vocabulary is CLOSED (:data:`FAMILIES`): a COUNTER adds across runs of a stage for a document (a
re-run spends again); a GAUGE is the stage's latest reading for the document and REPLACES the family's
whole key set (a stale key of an earlier run never survives beside the new reading).
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.engine import Connection

from km.common.logsafe import exc_shape

log = logging.getLogger(__name__)

Kind = Literal["counter", "gauge"]

#: The longest key a write may carry (engines, aliases, reason codes are all far shorter).
MAX_KEY_LEN = 128


@dataclass(frozen=True)
class Family:
    name: str
    kind: Kind
    keyed: bool
    doc: str


@dataclass(frozen=True)
class Metric:
    family: str
    key: str
    value: int


def _fam(name: str, kind: Kind, keyed: bool, doc: str) -> tuple[str, Family]:
    return name, Family(name=name, kind=kind, keyed=keyed, doc=doc)


#: The failure marker a savepoint-rolled-back write leaves instead of its metrics.
WRITE_FAILED_FAMILY = "metrics_write_failed"

#: The CLOSED registry. A new family is added HERE (and nowhere else); a write naming anything else
#: refuses in :func:`validate` before any SQL runs.
FAMILIES: dict[str, Family] = dict(
    [
        # --- generic, every stage (run_job) -------------------------------------------------------
        _fam(
            "job_outcome",
            "counter",
            True,
            "jobs of this stage for the document by outcome: done | retry | failed | "
            "requeue_outage | requeue_timeout | requeue_config (the FREE requeues, R-122-8/21)",
        ),
        _fam(
            "reason_code",
            "counter",
            True,
            "done jobs whose StageResult carried this gate reason_code (quarantines by code)",
        ),
        _fam("llm_calls", "counter", True, "final model calls per ENGINE (x-km-endpoint)"),
        _fam("llm_busy_ms", "counter", True, "dispatcher slot-milliseconds per ENGINE"),
        _fam("llm_tokens_in", "counter", True, "prompt tokens per model ALIAS (pre-placement)"),
        _fam(
            "llm_tokens_out", "counter", True, "completion tokens per model ALIAS (pre-placement)"
        ),
        _fam("llm_acquire_failed", "counter", False, "dispatcher acquires that raised"),
        # Session 143 lane s143-d3rec (km.decide.hooks; review r1 B3): the d3 recorders' hook-side counts, keyed
        # "<site>.<counter>". Written only when a recorder lever is on.
        _fam(
            "decide_record",
            "counter",
            True,
            "d3 recorder rows per site: enqueued | capped | refused_full | enqueue_failed | sampled_out "
            "(lever on only)",
        ),
        _fam(
            WRITE_FAILED_FAMILY,
            "counter",
            False,
            "a metric write (or a stage hook) failed and was rolled back to its savepoint",
        ),
        # --- parse --------------------------------------------------------------------------------
        _fam("parse_pages", "gauge", False, "pages in the document (documents.page_count)"),
        _fam("parse_ocr_pages", "gauge", False, "pages parse routed to OCR"),
        _fam("parse_graphics_dropped", "gauge", False, "graphics dropped at parse (A8 markers)"),
        # --- ocr (one job per page batch: counters) -----------------------------------------------
        _fam("ocr_pages_transcribed", "counter", False, "pages transcribed by OCR batches"),
        _fam("ocr_region", "counter", True, "region-scope OCR gate outcomes by code"),
        _fam("ocr_abstained", "counter", False, "OCR pages that abstained ([NO_TEXT])"),
        _fam("ocr_near_blank", "counter", False, "OCR pages transcribed near-blank"),
        _fam("ocr_runaway", "counter", False, "OCR pages with an untrustworthy (runaway) answer"),
        _fam(
            "ocr_hybrid_fallback", "counter", False, "OCR pages sent down the hybrid fallback leg"
        ),
        _fam(
            "ocr_table_grid_pages",
            "counter",
            False,
            "OI-433: dots pages whose canon the structured-table writer changed (lever on only)",
        ),
        _fam(
            "ocr_table_grid_tables",
            "counter",
            True,
            "OI-433: dots tables with a rowspan by guard outcome (grid | grid_span_clipped | legacy_<reason>; "
            "lever on only)",
        ),
        # --- chunk --------------------------------------------------------------------------------
        _fam("chunk_chunks", "gauge", False, "chunks drafted for the document"),
        _fam("chunk_oversized", "gauge", False, "chunks packed above chunk.target_tokens_max"),
        # --- extract ------------------------------------------------------------------------------
        _fam("extract_chunks", "gauge", False, "chunks with a staged extraction payload"),
        _fam("extract_claims_raw", "gauge", False, "claims the extractor emitted (pooled passes)"),
        _fam("extract_claims_grounded", "gauge", False, "claims that grounded"),
        _fam(
            "extract_claims_ungrounded",
            "gauge",
            False,
            "claims dropped as ungrounded (pooled grounding_failures; R-122-13's numerator)",
        ),
        _fam("extract_truncations", "gauge", False, "truncated batches (truncation_failures)"),
        _fam(
            "extract_support_drop",
            "gauge",
            True,
            "claims dropped by the v2 support validator, by reason (OI-603)",
        ),
        # ADOPT-XP2A (owner R-146-47; DESIGN-ADOPT-XP2A 4.5 / 7.3 (b); RV-ADOPT m5 (c)): the prompt variant's DROPS,
        # the claims passes (pooled EVENTS over the valid passes) and the relation step's own summed, so an ingestion
        # session's review reads the rate.
        _fam(
            "extract_variant_drop",
            "gauge",
            True,
            "prompt-variant drops, by counter: claims_subject_dangling | relations_end_dangling | relations_self_loop "
            "(events: the claims passes pooled PLUS the relation step's own; variant runs only)",
        ),
        # --- resolve ------------------------------------------------------------------------------
        _fam("resolve_claims", "gauge", False, "live claims of the document after resolve"),
        _fam(
            "resolve_claims_advisory",
            "gauge",
            True,
            "live advisory claims of the document at ingestion, by advisory_reason element",
        ),
    ]
)


def validate(metrics: Sequence[Metric]) -> None:
    """Refuse an unregistered family, a key on an unkeyed family, a missing key on a keyed one, a
    negative value, an over-long key, or one (family, key) twice in one write."""
    seen: set[tuple[str, str]] = set()
    for m in metrics:
        fam = FAMILIES.get(m.family)
        if fam is None:
            raise ValueError(f"unregistered session-metric family {m.family!r}")
        if fam.keyed and not m.key:
            raise ValueError(f"family {m.family!r} needs a key")
        if not fam.keyed and m.key:
            raise ValueError(f"family {m.family!r} is unkeyed; got key {m.key!r}")
        if len(m.key) > MAX_KEY_LEN:
            raise ValueError(f"key too long for {m.family!r} ({len(m.key)} > {MAX_KEY_LEN})")
        if not isinstance(m.value, int) or isinstance(m.value, bool):
            raise ValueError(f"value of {m.family!r} must be an int, got {type(m.value).__name__}")
        if m.value < 0:
            raise ValueError(f"negative value for {m.family!r}: {m.value}")
        if (m.family, m.key) in seen:
            raise ValueError(f"({m.family!r}, {m.key!r}) twice in one write")
        seen.add((m.family, m.key))


# ===============================================================================================
# Pure builders
# ===============================================================================================


def usage_metrics(usage: Any) -> list[Metric]:
    """The per-job accumulator (``km.common.timeline.JobUsage``) as generic metrics. Empty for None
    or an accumulator that made no attempt (the same write rule as ``job_llm_usage``)."""
    if usage is None or not usage.made_calls():
        return []
    out: list[Metric] = []
    for eng, d in sorted(usage.by_endpoint.items()):
        if not eng:
            continue
        out.append(Metric("llm_calls", str(eng)[:MAX_KEY_LEN], int(d.get("n_calls", 0) or 0)))
        out.append(
            Metric("llm_busy_ms", str(eng)[:MAX_KEY_LEN], int(round(d.get("busy_ms", 0.0) or 0.0)))
        )
    for alias, d in sorted(usage.by_model.items()):
        if not alias:
            continue
        if "tokens_in" in d or "tokens_out" in d:
            out.append(
                Metric("llm_tokens_in", str(alias)[:MAX_KEY_LEN], int(d.get("tokens_in", 0)))
            )
            out.append(
                Metric("llm_tokens_out", str(alias)[:MAX_KEY_LEN], int(d.get("tokens_out", 0)))
            )
    if usage.n_acquire_failed:
        out.append(Metric("llm_acquire_failed", "", int(usage.n_acquire_failed)))
    return out


def outcome_metric(outcome: str, *, verdict: str | None = None) -> Metric:
    """``run_job`` / ``_fail_or_retry``'s outcome as one ``job_outcome`` counter. A FREE requeue is
    keyed by its verdict, so a timeout is countable apart from an outage (R-122-21)."""
    if outcome == "outage_requeue":
        return Metric("job_outcome", f"requeue_{verdict or 'outage'}", 1)
    return Metric("job_outcome", outcome, 1)


def over_ungrounded_share(*, raw: int, ungrounded: int) -> bool:
    """R-122-13's REPORT-ONLY rule: a document is counted when STRICTLY more than half of the claims
    its extractor emitted were dropped as ungrounded."""
    return raw > 0 and ungrounded * 2 > raw


# ===============================================================================================
# The writer — inside the CALLER's (stage) transaction, under savepoints. Never raises.
# ===============================================================================================

_CURRENT_SQL = text(
    "SELECT session_id FROM km.ingest_sessions WHERE ended_at IS NULL ORDER BY session_id LIMIT 1"
)

_GAUGE_DELETE_SQL = text(
    "DELETE FROM km.ingest_session_metrics"
    " WHERE session_id = :s AND doc_id = :d AND stage = :st AND metric = :m"
)

_GAUGE_INSERT_SQL = text(
    "INSERT INTO km.ingest_session_metrics (session_id, doc_id, stage, metric, key, value)"
    " VALUES (:s, :d, :st, :m, :k, :v)"
)

_COUNTER_UPSERT_SQL = text(
    "INSERT INTO km.ingest_session_metrics (session_id, doc_id, stage, metric, key, value)"
    " VALUES (:s, :d, :st, :m, :k, :v)"
    " ON CONFLICT (session_id, doc_id, stage, metric, key) DO UPDATE"
    " SET value = km.ingest_session_metrics.value + EXCLUDED.value, updated_at = now()"
)


def current_session_id(conn: Connection) -> int | None:
    """The OPEN session's id, or None (index-backed: the one-open partial unique index)."""
    v = conn.execute(_CURRENT_SQL).scalar()
    return int(v) if v is not None else None


def _apply(
    conn: Connection, sid: int, doc_id: uuid.UUID | str, stage: str, ms: list[Metric]
) -> None:
    gauges: dict[str, list[Metric]] = {}
    for m in ms:
        if FAMILIES[m.family].kind == "gauge":
            gauges.setdefault(m.family, []).append(m)
        else:
            conn.execute(
                _COUNTER_UPSERT_SQL,
                {"s": sid, "d": doc_id, "st": stage, "m": m.family, "k": m.key, "v": m.value},
            )
    for family, rows in gauges.items():
        conn.execute(_GAUGE_DELETE_SQL, {"s": sid, "d": doc_id, "st": stage, "m": family})
        for m in rows:
            conn.execute(
                _GAUGE_INSERT_SQL,
                {"s": sid, "d": doc_id, "st": stage, "m": family, "k": m.key, "v": m.value},
            )


#: Fable r1 MAJOR-1 fold: a module-level latch so a worker running on a database WITHOUT migration 0059
#: (a merge is a latent deploy) logs the absence ONCE per process at WARNING instead of four ERROR lines
#: per done job. The writers keep TRYING (one failed statement per savepoint, cheap), so a worker that
#: was started before 0059 landed starts writing as soon as the tables exist.
_tables_absent_warned = False


def _is_undefined_table(exc: BaseException) -> bool:
    """True ONLY when ``exc`` (or the DBAPI error it wraps) is Postgres 42P01 undefined_table AND its
    message names one of migration 0059's two tables. A 42P01 on any OTHER relation (a hook's own SQL
    reading a missing table — a hook bug, or a later migration's latent deploy) is NOT the session
    tables' absence: it takes the ERROR + metrics_write_failed path every time (Fable r2 r2-MINOR-1)."""
    orig = getattr(exc, "orig", None)
    for e in (exc, orig):
        if e is not None and getattr(e, "sqlstate", None) == "42P01":
            msg = str(e)
            return any(f'"km.{t}"' in msg or f'"{t}"' in msg for t in _SESSION_TABLES)
    return False


#: Migration 0059's tables — the only relations whose absence the latch quiets.
_SESSION_TABLES = ("ingest_session_metrics", "ingest_sessions")


def _note_tables_absent(exc: BaseException) -> None:
    global _tables_absent_warned
    if not _tables_absent_warned:
        _tables_absent_warned = True
        log.warning(
            "session_metrics: the ingestion-session tables are absent (migration 0059 not applied to "
            "this database) — session metrics are NOT recorded; logged once per process: %s",
            exc_shape(exc),
        )


def _mark_failed(conn: Connection, doc_id: uuid.UUID | str, stage: str) -> None:
    try:
        with conn.begin_nested():
            sid = current_session_id(conn)
            if sid is not None:
                _apply(conn, sid, doc_id, stage, [Metric(WRITE_FAILED_FAMILY, "", 1)])
    except Exception as exc:  # noqa: BLE001 — telemetry must never fail a stage
        log.error("session_metrics: failure marker also failed (swallowed): %s", exc_shape(exc))


def _personal() -> bool:
    """PUS-T2.4 (DESIGN section 2.1, r2 #5): ingestion sessions are corpus operator bookkeeping and a personal job
    belongs to none, so on the personal plane neither writer runs. Both session tables are global-empty in the personal
    database and the app role has no grant on them."""
    from km.common.db import current_plane

    return current_plane() == "personal"


def write_stage_metrics(
    conn: Connection,
    *,
    doc_id: uuid.UUID | str | None,
    stage: str,
    metrics: Iterable[Metric],
) -> bool:
    """Write ``metrics`` for (open session, ``doc_id``, ``stage``) in the caller's transaction.

    Returns True when rows were written; False when there is no document, no open session, nothing to
    write, or the write failed (then one ``metrics_write_failed`` row is left under a second
    savepoint). NEVER raises. ⚠ The try sits OUTSIDE ``begin_nested()``: that context manager rolls
    back to the savepoint and re-raises, so a catch inside it would catch nothing.

    PUS-T2.4: on the personal plane it returns False at once and never touches ``conn`` (:func:`_personal`).
    """
    if doc_id is None or _personal():
        return False
    try:
        ms = list(metrics)
        if not ms:
            return False
        validate(ms)
        with conn.begin_nested():
            sid = current_session_id(conn)
            if sid is None:
                return False
            _apply(conn, sid, doc_id, stage, ms)
        return True
    except Exception as exc:  # noqa: BLE001 — a telemetry write must never fail a stage
        if _is_undefined_table(exc):
            _note_tables_absent(exc)  # no marker: there is nowhere to put one
            return False
        log.error(
            "session_metrics: write for doc %s stage %s failed (swallowed): %s",
            doc_id,
            stage,
            exc_shape(exc),
        )
    _mark_failed(conn, doc_id, stage)
    return False


def write_hook_metrics(conn: Connection, handler: object, job: Any, prep: object) -> bool:
    """Call the handler's optional ``session_metrics(conn, job, prep)`` hook and write what it
    returns. The hook runs INSIDE the savepoint, so a hook that raises — or reads SQL that fails —
    rolls back to it and leaves one ``metrics_write_failed`` row. Never raises."""
    hook = getattr(handler, "session_metrics", None)
    if hook is None or job.doc_id is None or _personal():
        return False
    try:
        with conn.begin_nested():
            sid = current_session_id(conn)
            if sid is None:
                return False
            ms = list(hook(conn, job, prep) or [])
            if not ms:
                return False
            validate(ms)
            _apply(conn, sid, job.doc_id, job.stage, ms)
        return True
    except Exception as exc:  # noqa: BLE001 — a stage hook bug must never fail the stage
        if _is_undefined_table(exc):
            _note_tables_absent(exc)
            return False
        log.error("session_metrics: %s hook failed (swallowed): %s", job.stage, exc_shape(exc))
    _mark_failed(conn, job.doc_id, job.stage)
    return False


# ===============================================================================================
# Lifecycle
# ===============================================================================================


def _audit(conn: Connection, actor: str, action: str, ref: dict[str, Any]) -> int:
    return int(
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref)"
                " VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"
            ),
            {"a": actor, "ac": action, "r": json.dumps(ref, default=str, sort_keys=True)},
        ).scalar_one()
    )


def open_session(
    conn: Connection,
    *,
    actor: str,
    reason: str,
    manifest_sha256: str | None = None,
    config_fingerprint: str | None = None,
    serve_identities: dict[str, Any] | None = None,
) -> int:
    """Open a session (one ``ingest_session.open`` audit row). Refuses while one is open — the
    partial unique index enforces it whatever the caller does; this check gives the message."""
    if not actor.strip() or not reason.strip():
        raise ValueError("an ingestion session needs an actor and a reason")
    open_id = current_session_id(conn)
    if open_id is not None:
        raise ValueError(f"ingestion session {open_id} is already open — close it first")
    sid = int(
        conn.execute(
            text(
                "INSERT INTO km.ingest_sessions"
                " (opened_by, reason, manifest_sha256, config_fingerprint, serve_identities)"
                " VALUES (:a, :r, :m, :c, CAST(:si AS jsonb)) RETURNING session_id"
            ),
            {
                "a": actor,
                "r": reason,
                "m": manifest_sha256,
                "c": config_fingerprint,
                "si": json.dumps(serve_identities or {}, sort_keys=True),
            },
        ).scalar_one()
    )
    _audit(
        conn,
        actor,
        "ingest_session.open",
        {
            "session_id": sid,
            "reason": reason,
            "manifest_sha256": manifest_sha256,
            "config_fingerprint": config_fingerprint,
        },
    )
    return sid


def close_session(conn: Connection, *, actor: str) -> int:
    """Close the open session (one ``ingest_session.close`` audit row); refuses when none is open."""
    sid = current_session_id(conn)
    if sid is None:
        raise ValueError("no open ingestion session to close")
    conn.execute(
        text(
            "UPDATE km.ingest_sessions SET ended_at = now(), closed_by = :a"
            " WHERE session_id = :s AND ended_at IS NULL"
        ),
        {"a": actor, "s": sid},
    )
    _audit(conn, actor, "ingest_session.close", {"session_id": sid})
    return sid


def file_sha256(path: Any) -> str | None:
    """sha256 of a file's bytes, or None when it cannot be read (the identity is then unrecorded,
    stated as null — never guessed)."""
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return None


# ===============================================================================================
# Readers — constant cost in the store's size (the session's own rows only)
# ===============================================================================================


@dataclass(frozen=True)
class Total:
    stage: str
    metric: str
    key: str
    value: int
    documents: int


TOTALS_SQL = (
    "SELECT stage, metric, key, sum(value)::bigint AS value, count(DISTINCT doc_id) AS documents"
    " FROM km.ingest_session_metrics WHERE session_id = :s"
    " GROUP BY stage, metric, key ORDER BY stage, metric, key"
)


def session_totals(conn: Connection, session_id: int) -> list[Total]:
    return [
        Total(r.stage, r.metric, r.key, int(r.value), int(r.documents))
        for r in conn.execute(text(TOTALS_SQL), {"s": session_id}).all()
    ]


_UNGROUNDED_SQL = text(
    "SELECT doc_id,"
    " sum(value) FILTER (WHERE metric = 'extract_claims_raw')::bigint AS raw,"
    " sum(value) FILTER (WHERE metric = 'extract_claims_ungrounded')::bigint AS ungrounded"
    " FROM km.ingest_session_metrics"
    " WHERE session_id = :s AND stage = 'extract'"
    " AND metric IN ('extract_claims_raw', 'extract_claims_ungrounded')"
    " GROUP BY doc_id"
)


def docs_over_ungrounded_share(conn: Connection, session_id: int) -> dict[str, int]:
    """R-122-13's REPORT-ONLY count for the session: documents with at least one emitted claim, and
    those over 50 % ungrounded (:func:`over_ungrounded_share`)."""
    with_claims = over = 0
    for r in conn.execute(_UNGROUNDED_SQL, {"s": session_id}).all():
        raw, ung = int(r.raw or 0), int(r.ungrounded or 0)
        if raw > 0:
            with_claims += 1
            if over_ungrounded_share(raw=raw, ungrounded=ung):
                over += 1
    return {"documents_with_claims": with_claims, "over_half_ungrounded": over}


def session_row(conn: Connection, session_id: int | None = None) -> dict[str, Any] | None:
    """The given session, or the open one, or (with none open) the newest."""
    if session_id is not None:
        sql, p = "SELECT * FROM km.ingest_sessions WHERE session_id = :s", {"s": session_id}
    else:
        sql, p = (
            "SELECT * FROM km.ingest_sessions ORDER BY (ended_at IS NULL) DESC, session_id DESC"
            " LIMIT 1",
            {},
        )
    row = conn.execute(text(sql), p).mappings().first()
    return dict(row) if row is not None else None


# ===============================================================================================
# Stage-hook builders — pure (duck-typed on each stage's prep carrier) except resolve's, which reads
# the document's own claims through claims_doc_idx. Each handler's ``session_metrics`` method is a
# one-line call to one of these, so the stage modules carry no metric logic.
# ===============================================================================================

#: Mirrors ``km.claims.extract.SUPPORT_DROP_PREFIX`` (lockstep-pinned by test; importing extract here
#: would make the orchestrator import the claim plane).
SUPPORT_DROP_PREFIX = "support_drop."
#: ADOPT-XP2A: mirrors ``km.claims.unit_extract_xp1.COUNTER_PREFIX`` (lockstep-pinned by test, for the same reason).
VARIANT_COUNTER_PREFIX = "xp1."
#: The prompt variant's DROP counters (``unit_extract_xp1.COUNTER_NAMES``' drop dispositions; a test pins them a
#: subset): one ``extract_variant_drop`` row each when the document's counters carry the variant prefix.
VARIANT_DROP_COUNTERS = (
    "claims_subject_dangling",
    "relations_end_dangling",
    "relations_self_loop",
)


def parse_metrics(prep: Any) -> list[Metric]:
    out = [
        Metric("parse_ocr_pages", "", len(getattr(prep, "ocr_pages", None) or [])),
        Metric("parse_graphics_dropped", "", len(getattr(prep, "drops", None) or [])),
    ]
    page_count = getattr(prep, "page_count", None)
    if page_count is not None:
        out.insert(0, Metric("parse_pages", "", int(page_count)))
    return out


def ocr_metrics(prep: Any) -> list[Metric]:
    out = [
        Metric("ocr_pages_transcribed", "", len(prep.transcribed or [])),
        Metric("ocr_abstained", "", len(prep.abstained or [])),
        Metric("ocr_near_blank", "", len(prep.near_blank or [])),
        Metric("ocr_runaway", "", len(prep.runaway or [])),
        Metric("ocr_hybrid_fallback", "", len(prep.hybrid_fallback or [])),
    ]
    by_code: dict[str, int] = {}
    for o in prep.outcomes or []:
        if not o.passed and o.pages is not None and o.code:
            by_code[str(o.code)] = by_code.get(str(o.code), 0) + 1
    out += [Metric("ocr_region", c[:MAX_KEY_LEN], n) for c, n in sorted(by_code.items())]
    # OI-433 r1 MINOR-6: lever on only, so a lever-off job writes exactly the rows it wrote before the build.
    if getattr(prep, "table_grid_on", False):
        out.append(Metric("ocr_table_grid_pages", "", len(prep.table_grid_pages or [])))
        counts = getattr(prep, "table_grid_counts", None) or {}
        out += [
            Metric("ocr_table_grid_tables", k[:MAX_KEY_LEN], int(n))
            for k, n in sorted(counts.items())
        ]
    return out


def chunk_metrics(prep: Any) -> list[Metric]:
    if getattr(prep, "too_long", None) is not None:
        return []  # CHUNK_TOO_LONG: nothing was chunked; the reason_code row carries the outcome
    return [
        Metric("chunk_chunks", "", len(prep.drafts or [])),
        Metric("chunk_oversized", "", int(getattr(prep, "oversized_chunks", 0) or 0)),
    ]


def extract_metrics(prep: Any) -> list[Metric]:
    if getattr(prep, "skip", False):
        return []
    c = getattr(prep, "doc_counters", None) or {}
    out = [
        Metric("extract_chunks", "", len(getattr(prep, "payloads", None) or {})),
        Metric("extract_claims_raw", "", int(c.get("raw_claims", 0) or 0)),
        Metric("extract_claims_grounded", "", int(c.get("grounded_claims", 0) or 0)),
        Metric("extract_claims_ungrounded", "", int(c.get("grounding_failures", 0) or 0)),
        Metric("extract_truncations", "", int(c.get("truncation_failures", 0) or 0)),
    ]
    for k in sorted(c):
        if k.startswith(SUPPORT_DROP_PREFIX) and k != SUPPORT_DROP_PREFIX:
            reason = k[len(SUPPORT_DROP_PREFIX) :][:MAX_KEY_LEN]
            out.append(Metric("extract_support_drop", reason, int(c[k])))
    # ADOPT-XP2A: only a prompt-variant run carries the prefix, so a base-prompt job writes exactly today's rows. The
    # relation step's drops sit in its record's ``xp1`` block (RV-ADOPT m5 (c)) and are summed in.
    rs = getattr(prep, "relation_step", None)
    step = (rs.get("xp1") if isinstance(rs, dict) else None) or {}
    if any(k.startswith(VARIANT_COUNTER_PREFIX) for k in (*c, *step)):
        for name in VARIANT_DROP_COUNTERS:
            key = VARIANT_COUNTER_PREFIX + name
            out.append(
                Metric(
                    "extract_variant_drop",
                    name,
                    int(c.get(key, 0) or 0) + int(step.get(key, 0) or 0),
                )
            )
    return out


_RESOLVE_CLAIMS_SQL = text(
    "SELECT count(*) FROM km.claims WHERE doc_id = :d AND superseded_by IS NULL"
)
_RESOLVE_ADVISORY_SQL = text(
    "SELECT r AS reason, count(*) AS n"
    " FROM km.claims c CROSS JOIN LATERAL unnest(c.advisory_reason) AS r"
    " WHERE c.doc_id = :d AND c.superseded_by IS NULL AND c.advisory"
    " GROUP BY r ORDER BY r"
)


def resolve_metrics(conn: Connection, doc_id: Any) -> list[Metric]:
    """The document's live claims and its advisory-at-ingestion split by reason element. Reads only
    this document's claims (claims_doc_idx). The 'advisory NOW' figure after a gate change is a
    separate maintained reading (OI-605's strata-sweep half — not built by this lane)."""
    if doc_id is None:
        return []
    n = int(conn.execute(_RESOLVE_CLAIMS_SQL, {"d": doc_id}).scalar_one())
    out = [Metric("resolve_claims", "", n)]
    for r in conn.execute(_RESOLVE_ADVISORY_SQL, {"d": doc_id}).all():
        if r.reason:
            out.append(Metric("resolve_claims_advisory", str(r.reason)[:MAX_KEY_LEN], int(r.n)))
    return out
