"""The production side of the d3 recorders: an in-stage collector and the bounded, savepointed writer.

DESIGN r1 §1, §4, §7. The contract, every line of which a production path relies on:

* LEVER OFF (no ``[decide.record]`` table, ``enabled = false``, or every site off): :func:`collecting` yields
  ``None`` without reading anything, every ``note_*`` returns at its first line (one ContextVar read), and
  :func:`write_stage_records` returns before touching ``conn``. No statement names ``km.decide_records``.
* NO d3 HERE: nothing in this module calls d3, reads its identity, or waits on the drainer.
* NEVER RAISES into the stage: every hook body is guarded whole (review r0 point (2) b); a recorder fault is
  counted and the stage carries on.
* BOUNDED: the rows of one (document, stage, site) enter in ONE INSERT whose WHERE clause carries the per-site
  bound (MAJOR-1), under a SAVEPOINT with a bounded lock wait and statement time (m1), the previous GUC values
  restored inside the savepoint. The counts are written OUTSIDE that savepoint (review r1 B3).
* PERSONAL PLANE: nothing is collected and nothing is written (review Q2 / point (3)).
* READ-ONLY ON PRODUCTION (R-143-61, lane s143-d3rec2): a hook only READS what the stage hands it — the support hook
  runs after the claim's outcome and id are settled, the disambiguation post-guard hook after ``decide_with_llm`` —
  and returns nothing the stage reads. ``production_detail`` (migration 0075) holds closed codes of what production
  did; ``state`` holds what d3 is shown, and ``state_sha256`` covers exactly that.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from km.decide import sites as S

log = logging.getLogger(__name__)

#: The degradation EVENT class of the recorders (km.common.degradations.registry).
EVENT_CLASS = "llm.decide_recorder_event"
#: The ingestion-session metrics family the hook counters are written to (km.orchestrator.session_metrics).
METRIC_FAMILY = "decide_record"
#: How much of a candidate description a carried disambiguation state keeps — the length the drainer renders
#: (km.decide.state.DESCRIPTION_CHARS, pinned equal by a test).
DESCRIPTION_CHARS = 400


@dataclass
class Row:
    """One record row as the hook builds it (DESIGN r1 §3). ``state`` is set only for a carried-state site."""

    site: str
    subject_key: str
    doc_sha256: str | None
    question_id: str
    question_sha256: str
    option_count: int | None
    state_sha256: str
    production_outcome: str
    subject_ids: dict[str, Any] | None
    state: dict[str, Any] | None = None
    #: Migration 0075 (R-143-61): what production did after the decision point, closed text-free codes
    #: (km.decide.sites ``production_detail`` vocabularies). Never part of ``state`` / ``state_sha256``.
    production_detail: dict[str, Any] | None = None


@dataclass
class PendingRecords:
    """What a stage hands from prepare to commit: the kept rows per site and the hook-side counts."""

    levers: S.RecordLevers
    rows: dict[str, list[Row]] = field(default_factory=dict)
    counts: dict[str, dict[str, int]] = field(default_factory=dict)

    def bump(self, site: str, counter: str, n: int = 1) -> None:
        if n:
            per = self.counts.setdefault(site, {})
            per[counter] = per.get(counter, 0) + n

    def empty(self) -> bool:
        return not any(self.rows.values()) and not any(
            v for per in self.counts.values() for v in per.values()
        )


@dataclass
class Collector:
    """One document's collection for one stage (set in a ContextVar while the stage prepares)."""

    levers: S.RecordLevers
    doc_sha256: str
    #: The sites that are ON and whose sample holds this document.
    sites: dict[str, S.SiteLever]
    candidates: dict[str, list[Row]] = field(default_factory=dict)
    pending: PendingRecords | None = None
    #: The row the LAST hook call of a site built (None when that call built none). A later hook of the SAME
    #: decision (:func:`note_disambig_post_guard`) completes it; the stage's prepare is serial on one context.
    last: dict[str, Row | None] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.pending = PendingRecords(levers=self.levers)

    def add(self, row: Row) -> None:
        pending = self.pending
        assert pending is not None
        if row.state is not None:
            row.state = S.strip_nul(row.state)
            size = len(S.canonical_json(row.state).encode("utf-8"))
            if size > self.levers.state_max_bytes:
                # R-143-61: an oversize input is counted apart from the per-document cap
                pending.bump(row.site, "oversize")
                return
        # code review m6: keep only the best `max_per_doc` rows by the seeded hash AS THEY ARRIVE (never a whole
        # document's states in memory); the kept set equals a sort-then-cut over all rows.
        rows = self.candidates.setdefault(row.site, [])
        rows.append(row)
        cap = self.sites[row.site].max_per_doc
        if len(rows) > cap:
            worst = max(rows, key=lambda r: S.unit_hash(self.levers.seed, "cap", r.subject_key))
            rows.remove(worst)
            pending.bump(row.site, "capped")

    def finish(self) -> PendingRecords:
        """Apply max_per_doc by a SEEDED HASH of the subject (review m4: never arrival order) and hand over."""
        pending = self.pending
        assert pending is not None
        for site, rows in self.candidates.items():
            cap = self.sites[site].max_per_doc
            if len(rows) > cap:
                rows = sorted(
                    rows, key=lambda r: S.unit_hash(self.levers.seed, "cap", r.subject_key)
                )
                pending.bump(site, "capped", len(rows) - cap)
                rows = rows[:cap]
            pending.rows[site] = rows
        return pending


_COLLECTOR: contextvars.ContextVar[Collector | None] = contextvars.ContextVar(
    "km_decide_collector", default=None
)


def _corpus_plane() -> bool:
    from km.common.db import current_plane

    return current_plane() == "corpus"


def active_sites(toml: Mapping[str, Any] | None, wanted: Sequence[str]) -> dict[str, S.SiteLever]:
    """The sites of ``wanted`` whose lever is ON (config only; no statement)."""
    lv = S.levers(toml)
    if not lv.enabled:
        return {}
    out: dict[str, S.SiteLever] = {}
    for site in wanted:
        lever = lv.site(site)
        if lever is not None:
            out[site] = lever
    return out


@contextlib.contextmanager
def collecting(
    toml: Mapping[str, Any] | None,
    wanted: Sequence[str],
    *,
    store_id: Any,
    doc_sha256: Callable[[], str | None] | str | None,
) -> Iterator[Collector | None]:
    """Collect record rows for ``wanted`` sites while the body (a stage's prepare) runs.

    Yields ``None`` — and the body runs exactly as without this wrapper — when no wanted site is on, on the
    personal plane, for a personal-store job, or when the document's sha256 cannot be had. ``doc_sha256`` may be
    a callable, called ONLY when a site is on (so the lever-off path issues no read). Never raises its own error.
    """
    collector: Collector | None = None
    try:
        on = active_sites(toml, wanted)
        if on and store_id in (None, "corpus") and _corpus_plane():
            sha = doc_sha256() if callable(doc_sha256) else doc_sha256
            if sha:
                lv = S.levers(toml)
                sampled = {
                    site: lever
                    for site, lever in on.items()
                    if S.in_sample(lv.seed, site, sha, lever.share)
                }
                collector = Collector(levers=lv, doc_sha256=sha, sites=sampled)
                assert collector.pending is not None
                for site in on:
                    if site not in sampled:
                        collector.pending.bump(site, "sampled_out")
    except Exception as exc:  # noqa: BLE001 — a recorder never fails the stage
        log.warning("decide recorder: collection setup failed (swallowed): %s", type(exc).__name__)
        collector = None
    if collector is None:
        yield None
        return
    token = _COLLECTOR.set(collector)
    try:
        yield collector
    finally:
        _COLLECTOR.reset(token)


def doc_sha256_of(doc_id: Any) -> str | None:
    """The document's sha256, read on a SHORT connection of its own — called by :func:`collecting` only when a
    site is on (so the lever-off path reads nothing)."""
    from km.common.db import get_engine

    with get_engine().connect() as conn:
        v = conn.execute(
            text("SELECT sha256 FROM km.documents WHERE doc_id = :d"), {"d": doc_id}
        ).scalar()
    return str(v) if v else None


def finish(collector: Collector | None) -> PendingRecords | None:
    """The collector's pending rows (None when nothing was collected or counted). Never raises."""
    if collector is None:
        return None
    try:
        pending = collector.finish()
        return None if pending.empty() else pending
    except Exception as exc:  # noqa: BLE001
        log.warning("decide recorder: finish failed (swallowed): %s", type(exc).__name__)
        return None


def collecting_now() -> bool:
    """True while a collector is active on this context (the cheap guard a hook point reads first)."""
    return _COLLECTOR.get() is not None


def _site_of(collector: Collector, site: str) -> bool:
    return site in collector.sites


def _guarded(site: str, build: Callable[[Collector], Row | None]) -> None:
    collector = _COLLECTOR.get()
    if collector is None or not _site_of(collector, site):
        return
    collector.last[site] = None
    try:
        row = build(collector)
        if row is not None:
            collector.last[site] = row
            collector.add(row)
    except Exception as exc:  # noqa: BLE001 — review r0 point (2) b: the WHOLE hook is guarded
        assert collector.pending is not None
        collector.last[site] = None
        # R-143-61: a row the hook could not build is counted apart from the per-document cap
        collector.pending.bump(site, "build_failed")
        log.warning("decide recorder: %s row not built (swallowed): %s", site, type(exc).__name__)


# ------------------------------------------------------------------------------------------- the ingest hook points


def note_disambig(
    *,
    surface: str,
    context: str,
    candidates: Sequence[Mapping[str, Any]],
    candidate_ids: Sequence[Any],
    outcome: str,
    pick_index: int | None,
) -> None:
    """resolve.py ``_disambiguate``: one disambiguation call and production's reading of it.

    ``outcome`` is production's class (``pick`` / ``new`` / ``unparsed`` / ``empty``); ``pick_index`` the
    0-based position of the pick among ``candidate_ids``. The candidates' display rows are CARRIED (DESIGN §4)."""

    def build(c: Collector) -> Row | None:
        n = len(candidate_ids)
        if n < 1:
            return None
        if n > S.MAX_CANDIDATES:
            # more candidates than a question can show: an OVERSIZE input, never build_failed (R-143-61)
            assert c.pending is not None
            c.pending.bump("disambig", "oversize")
            return None
        state = {
            "mention": surface,
            "context": context,
            "candidates": [
                {
                    "name": str(d.get("canonical_name") or ""),
                    "type": str(d.get("entity_type") or ""),
                    # code review m6: trimmed to what the drainer sends (state.DESCRIPTION_CHARS)
                    "description": str(d.get("description") or "")[:DESCRIPTION_CHARS],
                }
                for d in candidates
            ],
        }
        qid, qsha = S.question_stamp("disambig", option_count=n + 1)
        prod = f"pick:{pick_index + 1}" if outcome == "pick" and pick_index is not None else outcome
        return Row(
            site="disambig",
            subject_key=S.subject_key(
                "disambig", c.doc_sha256, surface.casefold(), S.sha256_hex(context)
            ),
            doc_sha256=c.doc_sha256,
            question_id=qid,
            question_sha256=qsha,
            option_count=n + 1,
            state_sha256=S.sha256_hex(S.canonical_json(S.strip_nul(state))),
            production_outcome=prod,
            subject_ids={"candidate_entity_ids": [str(i) for i in candidate_ids]},
            state=state,
        )

    _guarded("disambig", build)


def disambig_post_guard_code(decision_path: str) -> str:
    """The ``post_guard`` code of a decide_with_llm path (km.decide.sites.DISAMBIG_POST_GUARD). An unknown path raises
    (the caller's hook swallows it and leaves the detail NULL: never a guessed code)."""
    if decision_path == "two_high_llm":
        return "bound"
    if decision_path == "llm_new":
        return "new"
    if decision_path in S.DISAMBIG_POST_GUARD_VETO_PATHS:
        return f"vetoed:{decision_path}"
    raise ValueError("unknown disambiguation decision path")


def note_disambig_post_guard(*, decision_path: str) -> None:
    """resolve.py, right after ``decide_with_llm`` on the reply :func:`note_disambig` recorded: production's outcome
    AFTER the guards, set on that same row as ``production_detail = {"post_guard": <code>}``. A no-op when no
    collector is active or the call's row was not built. Never raises."""
    collector = _COLLECTOR.get()
    if collector is None or "disambig" not in collector.sites:
        return
    try:
        row = collector.last.pop("disambig", None)
        if row is not None:
            row.production_detail = {"post_guard": disambig_post_guard_code(decision_path)}
    except Exception as exc:  # noqa: BLE001 — a recorder never fails the stage
        log.warning(
            "decide recorder: disambig post-guard not noted (swallowed): %s", type(exc).__name__
        )


def note_support(
    *,
    raw_claim: Mapping[str, Any],
    chunk_char_start: int,
    claim_index: int,
    lines: Sequence[str],
    section: str,
    production: str,
    claim_id: Any = None,
    detail: Mapping[str, Any] | None = None,
) -> None:
    """extract.py ``_stage_claim_v2``: one judged claim (the VERDICT question only), the judge's answer as
    ``production`` (``judge:<answer>``), the claim id production minted (None when it stored none) and ``detail``
    (km.decide.sites: what the judge and the stage then did). ``section`` and ``lines`` are what the judge was shown
    (render parity, R-143-61); together with the claim fields they are the whole ``state`` its hash covers."""

    def build(c: Collector) -> Row | None:
        fields = {
            k: raw_claim.get(k)
            for k in (
                "entity_surface",
                "attribute_surface",
                "value_raw",
                "value_type",
                "unit",
                "scope",
                "polarity",
            )
            if raw_claim.get(k) not in (None, "")
        }
        state = {"claim": fields, "section": str(section), "lines": [str(x) for x in lines]}
        claim_sha = S.sha256_hex(S.canonical_json(S.strip_nul(dict(raw_claim))))
        qid, qsha = S.question_stamp("support")
        return Row(
            site="support",
            subject_key=S.subject_key(
                "support", c.doc_sha256, chunk_char_start, claim_index, claim_sha
            ),
            doc_sha256=c.doc_sha256,
            question_id=qid,
            question_sha256=qsha,
            option_count=None,
            state_sha256=S.sha256_hex(S.canonical_json(S.strip_nul(state))),
            production_outcome=production,
            subject_ids={"claim_id": str(claim_id) if claim_id is not None else None},
            state=state,
            production_detail=dict(detail) if detail is not None else None,
        )

    _guarded("support", build)


def note_figures(asked: Sequence[tuple[str, int, int, str | None]]) -> None:
    """figure_stage.py ``prepare_figures``: every asked figure ``(derived-relative path, size, mtime_ns,
    production decision)``. RE-DERIVED at drain (the crop file); refused at config load in this build (Q4)."""
    collector = _COLLECTOR.get()
    if collector is None or "figure_gate" not in collector.sites:
        return
    for ordinal, (path, size, mtime_ns, decision) in enumerate(asked):

        def build(
            c: Collector,
            path=path,
            size=size,
            mtime_ns=mtime_ns,
            decision=decision,
            ordinal=ordinal,
        ) -> Row:
            ref = {"path": path, "size": size, "mtime_ns": mtime_ns}
            qid, qsha = S.question_stamp("figure_gate")
            return Row(
                site="figure_gate",
                subject_key=S.subject_key("figure_gate", c.doc_sha256, path),
                doc_sha256=c.doc_sha256,
                question_id=qid,
                question_sha256=qsha,
                option_count=None,
                state_sha256=S.sha256_hex(S.canonical_json(ref)),
                production_outcome=_figure_outcome(decision),
                subject_ids={**ref, "ordinal": ordinal},
            )

        _guarded("figure_gate", build)


def _figure_outcome(decision: str | None) -> str:
    """Production's decision on the figure as a closed code: ``ocr:kept`` / ``ocr:refused:<reason>`` / ...
    (the figure stage's own ``FigureCall.decision`` vocabulary, prefixed)."""
    if decision == "accepted":
        return "ocr:kept"
    return f"ocr:{decision}" if decision else "ocr:unknown"


# ------------------------------------------------------------------------------------------- the writer

_GUC_READ = text(
    "SELECT current_setting('lock_timeout') AS lt, current_setting('statement_timeout') AS st"
)
_GUC_SET = text(
    "SELECT set_config('lock_timeout', :lt, true), set_config('statement_timeout', :st, true)"
)

_COLS = (
    "site",
    "subject_key",
    "doc_sha256",
    "question_id",
    "question_sha256",
    "option_count",
    "state_sha256",
    "production_outcome",
    "subject_ids",
    "state",
    "production_detail",  # migration 0075 (R-143-61)
)


def bounded_insert_sql(n_rows: int) -> str:
    """The ONE statement a batch enters by (MAJOR-1): the batch goes in only while the site's open rows are at
    most ``hard_max - n``. The bounded count reads at most ``hard_max + 1`` index entries' worth of visible rows
    of decide_records_open_idx; ⚠ its predicate is the literal :data:`km.decide.sites.OPEN_OUTCOMES_SQL` (B2)."""
    if n_rows < 1:
        raise ValueError("bounded insert of no rows")
    values = ", ".join(
        f"(:site, :sk{i}, :doc{i}, :qid{i}, :qsha{i}, CAST(:oc{i} AS int), :ssha{i}, :prod{i}, "
        f"CAST(:sid{i} AS jsonb), CAST(:st{i} AS jsonb), CAST(:pd{i} AS jsonb))"
        for i in range(n_rows)
    )
    return (
        "INSERT INTO km.decide_records (" + ", ".join(_COLS) + ") "
        "SELECT v.* FROM (VALUES " + values + ") AS v(" + ", ".join(_COLS) + ") "
        "WHERE (SELECT count(*) FROM (SELECT 1 FROM km.decide_records "
        "WHERE site = :site AND " + S.OPEN_OUTCOMES_SQL + " LIMIT :lim) s) <= :room"
    )


def _params(site: str, rows: Sequence[Row], hard_max: int) -> dict[str, Any]:
    p: dict[str, Any] = {"site": site, "lim": hard_max + 1, "room": hard_max - len(rows)}
    for i, r in enumerate(rows):
        p[f"sk{i}"] = r.subject_key
        p[f"doc{i}"] = r.doc_sha256
        p[f"qid{i}"] = r.question_id
        p[f"qsha{i}"] = r.question_sha256
        p[f"oc{i}"] = r.option_count
        p[f"ssha{i}"] = r.state_sha256
        p[f"prod{i}"] = r.production_outcome
        p[f"sid{i}"] = (
            json.dumps(r.subject_ids, ensure_ascii=False, default=str)
            if r.subject_ids is not None
            else None
        )
        p[f"st{i}"] = (
            json.dumps(r.state, ensure_ascii=False, default=str) if r.state is not None else None
        )
        p[f"pd{i}"] = (
            json.dumps(r.production_detail, ensure_ascii=False, sort_keys=True)
            if r.production_detail is not None
            else None
        )
    return p


@dataclass
class WriteResult:
    enqueued: int = 0
    refused_full: int = 0
    enqueue_failed: int = 0


def write_site_batch(
    conn: Any, site: str, rows: Sequence[Row], levers: S.RecordLevers, lever: S.SiteLever
) -> WriteResult:
    """One site's batch, in the CALLER's transaction, under its own savepoint. Never raises.

    Admitted whole (``enqueued`` = n) or refused whole (``refused_full`` = n: the bound held), or failed
    (``enqueue_failed`` = n: a lock or statement timeout, a missing table, any statement error — rolled back to
    the savepoint, the caller's transaction intact). The lock and statement timeouts are set INSIDE the
    savepoint and the previous values restored inside it too, so the statements after this one in the caller's
    transaction run under the old values (review m1: a released SET LOCAL would otherwise leak)."""
    res = WriteResult()
    if not rows:
        return res
    n = len(rows)
    try:
        with conn.begin_nested():
            old = conn.execute(_GUC_READ).one()
            conn.execute(
                _GUC_SET,
                {"lt": f"{levers.lock_timeout_ms}ms", "st": f"{levers.statement_timeout_ms}ms"},
            )
            got = conn.execute(
                text(bounded_insert_sql(n)), _params(site, rows, lever.hard_max_pending)
            ).rowcount
            conn.execute(_GUC_SET, {"lt": str(old.lt), "st": str(old.st)})
        if got == n:
            res.enqueued = n
        else:
            res.refused_full = n
    except Exception as exc:  # noqa: BLE001 — try OUTSIDE begin_nested (it re-raises after its rollback)
        res.enqueue_failed = n
        # m9: the TYPE NAME only — a statement error's detail can carry the row (corpus text).
        log.warning(
            "decide recorder: %s batch of %d not written (swallowed): %s",
            site,
            n,
            type(exc).__name__,
        )
    return res


def _metrics(pending: PendingRecords) -> list[Any]:
    from km.orchestrator.session_metrics import Metric

    out = []
    for site, per in sorted(pending.counts.items()):
        for counter, value in sorted(per.items()):
            if value:
                out.append(Metric(METRIC_FAMILY, f"{site}.{counter}", int(value)))
    return out


def _event_in_txn(conn: Any, detail: dict[str, Any]) -> None:
    """m15: a degradation notice inside the stage transaction, on ITS connection, under its OWN savepoint.

    Code review m1 (D-513): in ``conn=`` mode the ledger writer runs on the caller's connection and re-raises, so a
    failed ledger INSERT outside a savepoint would leave the STAGE transaction aborted and run_job's COMMIT would
    silently roll the stage back. The savepoint contains it; the try sits OUTSIDE ``begin_nested()`` (the context
    manager re-raises after its rollback — the session_metrics._mark_failed precedent)."""
    try:
        from km.common.degradations.record import record as record_degradation

        with conn.begin_nested():
            record_degradation(
                EVENT_CLASS,
                severity="warn",
                subject_type="decide_site",
                subject_id=str(detail.get("site") or ""),
                detail=detail,
                conn=conn,
            )
    except Exception as exc:  # noqa: BLE001
        log.warning("decide recorder: notice failed (swallowed): %s", type(exc).__name__)


def write_pending(conn: Any, pending: PendingRecords, *, doc_id: Any, stage: str) -> None:
    """Write every site batch of ``pending`` (each in its own savepoint), then the counts — OUTSIDE those
    savepoints (review r1 B3) — through the ingestion-session metrics writer. Never raises."""
    try:
        failed: dict[str, int] = {}
        for site, rows in sorted(pending.rows.items()):
            lever = pending.levers.sites.get(site)
            if lever is None or not rows:
                continue
            res = write_site_batch(conn, site, rows, pending.levers, lever)
            pending.bump(site, "enqueued", res.enqueued)
            pending.bump(site, "refused_full", res.refused_full)
            pending.bump(site, "enqueue_failed", res.enqueue_failed)
            if res.enqueue_failed:
                failed[site] = res.enqueue_failed
        from km.orchestrator import session_metrics as _sm

        _sm.write_stage_metrics(conn, doc_id=doc_id, stage=stage, metrics=_metrics(pending))
        for site, n in failed.items():
            _event_in_txn(
                conn, {"site": site, "cause": "enqueue_failed", "rows": n, "stage": stage}
            )
    except Exception as exc:  # noqa: BLE001
        log.warning("decide recorder: write_pending failed (swallowed): %s", type(exc).__name__)


def write_stage_records(conn: Any, job: Any, prep: object) -> None:
    """``run_job``'s one call (beside the session-metrics hook): write the prep's pending records, if any.

    Lever off: ``prep`` carries none (``decide_records`` is None) and this returns before touching ``conn``."""
    pending = getattr(prep, "decide_records", None)
    if pending is None:
        return
    if not isinstance(pending, PendingRecords) or getattr(job, "doc_id", None) is None:
        return
    if not _corpus_plane():
        return
    write_pending(conn, pending, doc_id=job.doc_id, stage=str(job.stage))


# ------------------------------------------------------------------------------------------- non-stage counters

_PROC_COUNTS: dict[tuple[str, str], int] = {}
_PROC_LOCK = threading.Lock()
_PROC_LAST_NOTICE: list[float] = [0.0]
#: How often an accumulated retrieval-site drop count is written as one event row (B3: the retrieval sites have
#: no session-metrics home; the throttled ledger row carries the accumulated count since the last one).
PROC_NOTICE_INTERVAL_S = 300.0


def count_process(site: str, counter: str, n: int) -> None:
    if n <= 0:
        return
    with _PROC_LOCK:
        _PROC_COUNTS[(site, counter)] = _PROC_COUNTS.get((site, counter), 0) + n


def flush_process_counts(*, force: bool = False, engine: Any = None) -> dict[str, int] | None:
    """Write the accumulated drop counts as ONE event row on its own short transaction (never in /ask's), at
    most every :data:`PROC_NOTICE_INTERVAL_S`. Returns the flushed counts (tests). Never raises."""
    now = time.monotonic()
    with _PROC_LOCK:
        if not _PROC_COUNTS or (not force and now - _PROC_LAST_NOTICE[0] < PROC_NOTICE_INTERVAL_S):
            return None
        counts = {f"{s}.{c}": v for (s, c), v in sorted(_PROC_COUNTS.items())}
        _PROC_COUNTS.clear()
        _PROC_LAST_NOTICE[0] = now
    try:
        from km.common.degradations.record import record as record_degradation

        record_degradation(
            EVENT_CLASS,
            severity="warn",
            subject_type="decide_site",
            subject_id="retrieval",
            detail={"cause": "retrieval_drops", "counts": counts},
            engine=engine,
            throttle=False,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "decide recorder: process count flush failed (swallowed): %s", type(exc).__name__
        )
    return counts


def process_counts_reset() -> None:
    with _PROC_LOCK:
        _PROC_COUNTS.clear()
        _PROC_LAST_NOTICE[0] = 0.0
