"""Quarantine + admin data ops (FR-I12/I13, addendum M15). apply_quarantine's
ONE home (review P-11.1). Every action is audit-logged to `km.audit_log`.

All functions take a live Connection and run inside the CALLER's transaction —
for pipeline stages that is the orchestrator's single commit-phase transaction;
never commit/rollback here.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from km.common.degradations.record import record as record_degradation
from km.ingest.digit_region import REGION_AUDIT, REGION_CODE, page_ranges
from km.ingest.gates import FIGURE_RECOVERY_EXEMPT_CODES, GateOutcome
from km.ingest.mojibake import ENCODING_RESIDUE, ENCODING_RESIDUE_AUDIT
from km.ingest.read_pass import set_ocr_pending
from km.orchestrator.core import DEDUPE_BATCH_CAP, batched_list, enqueue

SYSTEM_ACTOR = "system"

#: The page-bounds test EVERY region-scoped statement in this module uses, and the SQL half of
#: the truth table ``chunk._covers_page`` pins on the Python side (OI-315, owner-scheduled
#: 2026-09-08 — catalogue row 30).
#:
#: ``migrations/0001`` leaves ``doc_regions.page_start``/``page_end`` NULLABLE and the admin
#: dashboard orders regions ``NULLS FIRST``, so the shape is representable; the naive
#: ``page BETWEEN :ps AND :pe`` reads a NULL bound as matching NOTHING while the Python
#: comparison raised ``TypeError`` on it — two different wrong answers to one question. Both
#: now read an open bound as UNBOUNDED in that direction, i.e. a NULL-bounds region is DOCUMENT
#: scope. That is the fail-safe direction for all three readers (the hide hides more, the
#: searchable-only flip suppresses more, the page-regen fan-out dirties more) and it is what an
#: operator writing a row with no bounds plainly means. Chosen over a CHECK constraint because
#: a constraint is a migration and a schema-fingerprint change (out of scope here).
#:
#: ``c.page IS NOT NULL`` is the leading conjunct and it is NOT redundant (round-2 verify,
#: NEW-1). With at least one bound set a NULL page falls out on its own (``NULL >= :ps`` is
#: NULL) — but under a NULL/NULL region both disjuncts short-circuit TRUE, the comparison is
#: never evaluated, and the row would MATCH. Python answers the opposite there
#: (``insert_params``: ``if cd.page is None: return True``, i.e. not hidden; and
#: ``_on_exempt_region`` returns False), so without this conjunct the two halves disagree on
#: exactly the shape OI-315 is about. A page-less chunk belongs to no page, therefore to no
#: region, on both sides.
#: The ``CAST``s are required, not decoration: a bare ``:ps IS NULL`` gives psycopg an
#: untyped parameter and the server refuses the statement
#: (``psycopg.errors.IndeterminateDatatype``).
_PAGE_IN_REGION = (
    "c.page IS NOT NULL"
    " AND (CAST(:ps AS int) IS NULL OR c.page >= :ps)"
    " AND (CAST(:pe AS int) IS NULL OR c.page <= :pe)"
)

#: OI-245 — entities carrying a claim of a document, i.e. the entity pages whose stored
#: projection may be serving that document's claims. Index-backed (``claims_doc_idx``): EXPLAIN
#: on corpus A shows Index Scan -> HashAggregate, cost ~126, so this is safe on the live box
#: (OI-201: query COST, not read-only-ness, is the safety property here).
_DOC_ENTITIES_SQL = text("SELECT DISTINCT entity_id FROM km.claims WHERE doc_id = :doc_id")

#: :func:`reject`'s page targets (PLAN-W11DEL r1 DEL-4): the entities of the document's facts AND both ends of each of
#: its relations (A38.3: a relation is cited on the pages of both its ends), sorted for a stable enqueue order.
_DOC_PAGE_TARGETS_SQL = text(
    "SELECT e FROM (SELECT entity_id AS e FROM km.claims WHERE doc_id = :doc_id"
    " UNION SELECT subj_id FROM km.relations WHERE doc_id = :doc_id"
    " UNION SELECT obj_id FROM km.relations WHERE doc_id = :doc_id) t WHERE e IS NOT NULL ORDER BY e::text"
)

#: The region-scoped twin: only the claims whose backing chunk sits in the quarantined page
#: range. A region quarantine must not dirty the whole document's page fan-out.
_REGION_ENTITIES_SQL = text(
    "SELECT DISTINCT c.entity_id FROM km.claims c"
    " JOIN km.chunks ch ON ch.chunk_id = c.chunk_id"
    " WHERE c.doc_id = :doc_id"
    # `_PAGE_IN_REGION` hard-codes alias `c`; this is its `ch` twin and must move WITH it.
    " AND ch.page IS NOT NULL"
    " AND (CAST(:ps AS int) IS NULL OR ch.page >= :ps)"
    " AND (CAST(:pe AS int) IS NULL OR ch.page <= :pe)"
)

#: Entities per ``enqueue_regen_pages`` call. Corpus-A fan-out is mean 236 / p50 128 / p90 608 /
#: max 2,295 distinct entities per document, so the worst case is batched rather than held in one
#: long statement (the ``scripts/reenqueue_floored_provisional_pages.py`` pattern). Every batch
#: still runs inside the CALLER's single transaction — this module never commits.
_REGEN_BATCH = 500

#: The region-scope ``retrievable`` clear. ``apply_quarantine`` re-runs on every batch that
#: re-quarantines the same page (T7 per-batch OCR gating), so this UPDATE — not only
#: ``chunk.insert_params`` — decides the steady state: an unscoped re-apply would silently
#: undo the S75 decision-10 scoping the chunk stage had just applied.
_REGION_HIDE_SQL = text(
    "UPDATE km.chunks c SET retrievable = false WHERE c.doc_id = :doc_id AND " + _PAGE_IN_REGION
)

#: The same clear for an ``OCR_NO_TEXT`` / ``OCR_NEAR_BLANK`` region (owner ruling, S75
#: decision 10, FR-I12): every chunk on the page EXCEPT the A8 figure recovery mounted on it.
#: The DB-side twin of ``chunk.ChunkDraft.figure_derived``, deriving the same predicate from
#: the same two facts — the chunk is a ``visual`` carrying a recovered image, or it lies wholly
#: inside one of the document's ``meta.figure_text_spans`` (the ``figure`` stage's machine-
#: derived transcription bodies, A8/L2). Nothing is stored on the chunk row, so no migration and
#: nothing for the ``figure`` stage to wire beyond the meta key it already writes.
#: ``jsonb_typeof`` guards the array cast: an absent key is SQL NULL (COALESCE catches it) but a
#: JSON ``null`` or a scalar would make ``jsonb_array_elements`` raise mid-transaction.
#:
#: The span test is OVERLAP, where the Python side (``chunk._figure_text_derived``) tests
#: CONTAINMENT of the chunk's content span — deliberately, and in the safe direction. A
#: ``figure-text`` block reaches the chunker as one fence block, so its chunk's raw span covers
#: the fence DELIMITERS while ``meta.figure_text_spans`` marks the fence BODY; a raw-span
#: containment test would answer False for every real figure-text chunk, and re-hiding on a
#: re-apply exactly what the chunk stage had just kept is the one failure this UPDATE must not
#: have. Overlap is strictly more permissive, so the re-apply can never undo the ruling.
#:
#: The two tests can only DIVERGE on a chunk that straddles the edge of a fence body (overlap
#: keeps it, containment hides it). That chunk was REACHABLE — it was the common case on a
#: recovered page followed by a transcribed one — until round-1 fold B1 made a figure-text
#: body a hard packing boundary in ``chunk._chunk_markdown``'s ``emit_run``, exactly as
#: front-matter is. It is that BOUNDARY, not any property of fences, that makes the two agree;
#: the equivalence is pinned on the real three-page shape in
#: ``tests/integration/test_region_figure_scoping.py`` (twin-agreement test), so a regression
#: in the boundary shows up as a twin disagreement rather than as silent hiding.
#:
#: Cost (OI-201): ``chunks_doc_idx`` bounds the outer scan to one document, and the EXISTS runs
#: over one ``documents`` pkey row's span array.
#: The two facts of the figure-recovery predicate, as fragments over alias ``c`` (OI-642: factored out so
#: ``region_unaccept_preview``'s dry run reads the SAME predicate the hide and its twin below write with; the statement
#: texts are byte-identical to the pre-factoring literals — eval/reports/session-130/unaccept/probes/p01_sql_bytes).
_FIGURE_VISUAL = "(c.kind = 'visual' AND c.image_path IS NOT NULL)"
_FIGURE_SPAN_EXISTS = (
    "EXISTS ("
    "     SELECT 1 FROM km.documents d,"
    "       LATERAL jsonb_array_elements("
    "         CASE WHEN jsonb_typeof(d.meta -> 'figure_text_spans') = 'array'"
    "              THEN d.meta -> 'figure_text_spans' ELSE '[]'::jsonb END) s"
    "      WHERE d.doc_id = c.doc_id"
    "        AND c.char_start < (s ->> 1)::int AND c.char_end > (s ->> 0)::int)"
)
_REGION_HIDE_KEEPING_FIGURES_SQL = text(
    "UPDATE km.chunks c SET retrievable = false"
    " WHERE c.doc_id = :doc_id AND "
    + _PAGE_IN_REGION
    + "   AND NOT "
    + _FIGURE_VISUAL
    + "   AND NOT "
    + _FIGURE_SPAN_EXISTS
)

#: The COMPLEMENT of that clear, and the second half of the same page's verdict (owner ruling,
#: session 76, catalogue row 9 — the OI-45 residual). The chunks the clear above SKIPS are the
#: A8 figure recovery; they stay retrievable, and this UPDATE makes them SEARCHABLE ONLY by
#: clearing ``extract_eligible``. The page's own transcription was declared untrustworthy, so a
#: machine transcription mounted on it is findable evidence for a human and never extractor
#: input — ``extract`` selects on ``extract_eligible AND retrievable``.
#:
#: It is the DB twin of ``chunk._on_exempt_region`` and its predicate is the exact negation of
#: the one above (same two facts, same overlap test), so the two UPDATEs partition the page and
#: neither can touch a row the other owns. Runs ONLY on the exempt codes, only ever writes
#: ``false`` (idempotent under T7's re-gating), and is scoped by ``chunks_doc_idx`` exactly as
#: its sibling. Needed in addition to the chunk-stage flip because a region can be applied
#: AFTER the chunks exist (the T7 per-batch re-gating path), where ``insert_params`` never runs.
#:
#: REVERSAL is written once, in ``km.ingest.chunk``'s module docstring — read it there. In
#: short: ``UPDATE km.chunks SET extract_eligible = true`` over
#: ``documents.meta.figure_recovery_searchable_only.seqs`` (or this statement's own predicate),
#: THEN ``km reextract --doc <id>`` / ``<chunk_id>``. NEVER
#: ``POST /admin/quarantine/{doc_id}/rerun`` — that re-runs the full pipeline from ``identify``,
#: which deletes the region row, lets ``ocr`` re-assert it and re-applies this flip. "A human
#: clears the page" is the audited act ``km ingest region-accept`` (OI-624, :func:`region_accept`
#: below): it lifts this flip on the accepted range and re-extracts it; its audited undo, ``km ingest region-unaccept``
#: (OI-642, :func:`region_unaccept`), re-applies this flip through :func:`apply_quarantine`.
_REGION_SEARCHABLE_ONLY_SQL = text(
    "UPDATE km.chunks c SET extract_eligible = false"
    " WHERE c.doc_id = :doc_id AND " + _PAGE_IN_REGION + "   AND c.extract_eligible"
    "   AND (" + _FIGURE_VISUAL + "        OR " + _FIGURE_SPAN_EXISTS + ")"
    " RETURNING c.seq, c.page"
)


#: ``documents.meta`` key AND the ``detail.reason`` both searchable-only carriers name (S76
#: catalogue row 9). One literal, so an operator grepping the reason out of a `km status` line
#: finds the per-document rollup that explains it, and a rename cannot desynchronise the two.
SEARCHABLE_ONLY_REASON = "figure_recovery_searchable_only"

#: The ``documents.meta`` key holding that rollup.
SEARCHABLE_ONLY_META_KEY = "figure_recovery_searchable_only"


def record_searchable_only(
    conn: Connection,
    doc_id: uuid.UUID,
    entries: list[tuple[int, int | None]],
    *,
    replace: bool,
) -> None:
    """Write the searchable-only flip's TWO disclosure carriers (session-46 rule).

    ONE writer for BOTH decision points — the chunk stage's insert and this module's re-apply
    twin — because a carrier that only one of them writes is a count whose meaning depends on
    which path the document happened to take (review round 1, MINOR-3).

    * ``documents.meta.figure_recovery_searchable_only`` — UNCAPPED, per document: the reason,
      the chunk count, the pages and the ``seqs``. ``km.chunks`` has no ``meta`` column, so this
      is where the per-chunk REASON lives, and ``seqs`` is the exact reversal list.
    * one THROTTLED ``ingest.figure_text_searchable_only`` ledger row — the only carrier that
      reaches a fleet surface, since nothing renders a per-document jsonb key.

    ``replace`` is the difference between the two callers, and it is load-bearing. The chunk
    stage has just DELETEd every chunk of the document and re-derived the flip over all of
    them, so its rollup replaces (``replace=True``) — a merge would accumulate ``seq`` values
    from a previous run's numbering. The twin fires on ONE region row and knows only the rows
    that row flipped, so it merges (``replace=False``) into whatever the chunk stage wrote.

    ``entries`` is ``(seq, page)`` for the rows actually flipped. Empty means nothing happened:
    under ``replace=False`` nothing is written at all, while under ``replace=True`` the rollup key
    is REMOVED — an empty re-derivation is still the whole truth for that document. Both writes ride the CALLER's transaction, so a rolled-back stage
    loses both — which is why the class note calls its count a lower bound.
    """
    if not entries:
        if replace:
            # Round-2 verify, NEW-2. `replace=True` means "this re-derivation is the whole truth
            # for this document", so an EMPTY re-derivation must CLEAR the key rather than leave
            # the previous run's standing. The path that produces it is the documented reversal
            # itself: the operator closes the region row by hand, and the next chunk-stage re-run
            # flips nothing — leaving a rollup whose `seqs` name chunks that are eligible again,
            # under a `reason` saying they are not. `seqs` IS the reversal list, and a lying
            # reversal list is worse than none. No ledger row: nothing degraded, nothing to
            # announce. `-` on an absent key is a no-op, so the common case stays one.
            conn.execute(
                text("UPDATE km.documents SET meta = meta - CAST(:k AS text) WHERE doc_id = :d"),
                {"d": doc_id, "k": SEARCHABLE_ONLY_META_KEY},
            )
        return
    seqs = {seq for seq, _ in entries}
    pages = {page for _, page in entries if page is not None}
    if not replace:
        prior = conn.execute(
            text("SELECT meta -> CAST(:k AS text) FROM km.documents WHERE doc_id = :d"),
            {"d": doc_id, "k": SEARCHABLE_ONLY_META_KEY},
        ).scalar_one_or_none()
        if isinstance(prior, dict):
            seqs |= {int(x) for x in prior.get("seqs") or ()}
            pages |= {int(x) for x in prior.get("pages") or ()}
    rollup = {
        "reason": SEARCHABLE_ONLY_REASON,
        "chunk_count": len(seqs),
        "pages": sorted(pages),
        "seqs": sorted(seqs),
    }
    conn.execute(
        text(
            "UPDATE km.documents SET meta ="
            " meta || jsonb_build_object(CAST(:k AS text), CAST(:v AS jsonb))"
            " WHERE doc_id = :d"
        ),
        {"d": doc_id, "k": SEARCHABLE_ONLY_META_KEY, "v": json.dumps(rollup)},
    )
    # Severity `info` (session 119 ALERTS A2.1, R-120-4): the flip is the D-IMPL-267 ruling
    # working — a DESIGNED outcome. The row and its count stay; only the glyph it drives changes.
    record_degradation(
        "ingest.figure_text_searchable_only",
        severity="info",
        subject_type="document",
        subject_id=doc_id,
        detail={**rollup, "flipped_now": len(entries)},
        conn=conn,
    )


def _enqueue_page_regen(conn: Connection, sql, params: dict) -> tuple[int, int]:
    """Dirty the entity pages projecting the affected claims. Returns ``(entities, jobs)``.

    OI-245 (S54 ruling 2, candidate (a)). FR-I12 requires quarantined material to be excluded
    from retrieval **and synthesis**; the chunk half was already enforced, but nothing enqueued
    page work, so every already-published page kept serving the excluded claims until something
    unrelated regenerated it — measured live in the session-53 AC-4 sub-experiment (an honest-
    absence question answered "approximately 7 h" from three pages projected off a quarantined
    document, with 0 chunk citations). ``km.synth.project`` already filters by document status,
    so a page REGENERATED after the quarantine is correct; this is the missing trigger.

    Goes through ``km.synth.regen_pages.enqueue_regen_pages`` — the ONE writer — so the topic
    fan-out, the OI-74 queued-job coalescing (this is the required dedup) and the
    ``regen_rerun_seq`` nonce all come for free; the session-30 hand-crafted ``{"pages": […]}``
    payload ``KeyError``'d 1,926/1,926 times. Imported lazily: the synthesis stack is not an
    ingest-worker import, and the stage registration it performs should not be a side effect of
    importing ``km.ingest``.
    """
    from km.synth.regen_pages import enqueue_regen_pages

    entity_ids = [row[0] for row in conn.execute(sql, params)]
    jobs = 0
    for i in range(0, len(entity_ids), _REGEN_BATCH):
        jobs += enqueue_regen_pages(conn, entity_ids[i : i + _REGEN_BATCH])
    return len(entity_ids), jobs


def _recheck_conflicts(conn: Connection, sql, params: dict, nonce: str) -> int:
    """C-7 (DESIGN-CONTRADICT-RETURN r1.2): the document's facts left the candidates (its status or its region), so the
    subjects that held them are compared again and what no longer stands is retracted. Through
    ``km.graph.conflicts.recheck.subjects``, which queues nothing while the conflict plane's acts are off. Lazy import,
    as for the page regen."""
    from km.graph.conflicts import recheck

    # no statement while the acts are off; km.jobs dedupes on the payload whatever a job's status, so each act's nonce
    # is its own (a second quarantine of the same document and code queues again)
    return recheck.subjects_where(conn, sql, params, nonce=f"{nonce}-{uuid.uuid4()}")


def _regen_ref(entities: int, jobs: int) -> dict:
    """The OI-29 disclosure half of OI-245: the fan-out is queryable audit state, not a log line.

    An operator who quarantines a document can read, from ``km.audit_log``, how many entity pages
    the action dirtied and how many regen jobs that actually minted (the two differ when the
    OI-74 coalescing finds a job already queued for a target).
    """
    return {"regen_entities": entities, "regen_jobs": jobs}


def _audit(conn: Connection, actor: str, action: str, ref: dict) -> int:
    """Insert an audit row; returns its ``id`` (used as a repeatable-enqueue nonce)."""
    return conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref)"
            " VALUES (:actor, :action, CAST(:ref AS jsonb)) RETURNING id"
        ),
        {"actor": actor, "action": action, "ref": json.dumps(ref, default=str)},
    ).scalar_one()


def apply_quarantine(conn: Connection, doc_id: uuid.UUID, outcome: GateOutcome) -> None:
    """Doc scope (outcome.pages is None): documents.status='quarantined' +
    quarantine_code, and chunks.retrievable cleared (M15 contract row 12:
    retrievable is maintained on quarantine transitions; usually a no-op since
    most doc-scope gates fire before chunks exist, but Gate B fires after).
    An admin-'rejected' doc is never flipped back — humans adjudicate; a
    straggler pipeline job must not undo the admin decision (review F4).
    OI-245: BOTH scopes now also enqueue ``regen_pages`` for the entities carrying
    the affected claims (:func:`_enqueue_page_regen`) — FR-I12 excludes quarantined
    material from retrieval AND synthesis, and only the first half was enforced.
    Region scope: doc_regions row (status 'quarantined') + clear
    chunks.retrievable for pages in the inclusive range — a no-op if chunks
    don't exist yet (the chunk handler consults doc_regions at insert time and
    lands such chunks retrievable=false, review P-5). Idempotent: re-applying
    an identical region outcome does not duplicate the region row.

    **S75 decision 10 (owner ruling, FR-I12).** For the two OCR-transcription codes in
    ``gates.FIGURE_RECOVERY_EXEMPT_CODES`` the region row is written unchanged — it is the
    alertable record that the page's transcription failed — but the clear SKIPS the A8
    figure recovery mounted on that page (``_REGION_HIDE_KEEPING_FIGURES_SQL``), so the
    row no longer hides the repair it caused. A text chunk on the same page is still
    cleared, every other region code still clears unconditionally, and the doc-scope branch
    above is untouched.

    **S76 catalogue row 9 (owner ruling, the OI-45 residual).** The kept recovery is
    SEARCHABLE ONLY: the same two exempt codes also clear ``extract_eligible`` on exactly the
    chunks the clear skipped (``_REGION_SEARCHABLE_ONLY_SQL``), so a transcription of a page
    whose transcription is mistrusted is findable but mints no claims until a human clears the
    page. Reversal is the manual UPDATE + ``km reextract`` written out in ``km.ingest.chunk``'s
    module docstring — never the admin rerun endpoint, which re-applies the flip.
    """
    if outcome.passed:
        raise ValueError("apply_quarantine called with a passing GateOutcome")
    if outcome.code is None:
        raise ValueError("failing GateOutcome must carry a reason code")

    ref = {
        "doc_id": doc_id,
        "code": outcome.code,
        "pages": list(outcome.pages) if outcome.pages else None,
        "detail": outcome.detail,
    }

    if outcome.pages is None:
        conn.execute(
            text(
                "UPDATE km.documents SET status = 'quarantined', quarantine_code = :code"
                " WHERE doc_id = :doc_id AND status <> 'rejected'"
            ),
            {"doc_id": doc_id, "code": outcome.code},
        )
        conn.execute(
            text("UPDATE km.chunks SET retrievable = false WHERE doc_id = :doc_id"),
            {"doc_id": doc_id},
        )
        entities, jobs = _enqueue_page_regen(conn, _DOC_ENTITIES_SQL, {"doc_id": doc_id})
        _recheck_conflicts(
            conn, _DOC_ENTITIES_SQL, {"doc_id": doc_id}, f"quarantine-{doc_id}-{outcome.code}"
        )
        _audit(conn, SYSTEM_ACTOR, "quarantine", {**ref, **_regen_ref(entities, jobs)})
    else:
        page_start, page_end = outcome.pages
        exists = conn.execute(
            text(
                "SELECT 1 FROM km.doc_regions WHERE doc_id = :doc_id"
                " AND page_start IS NOT DISTINCT FROM CAST(:ps AS int)"
                " AND page_end IS NOT DISTINCT FROM CAST(:pe AS int)"
                " AND status = 'quarantined' AND quarantine_code = :code"
            ),
            {"doc_id": doc_id, "ps": page_start, "pe": page_end, "code": outcome.code},
        ).first()
        if not exists:
            conn.execute(
                text(
                    "INSERT INTO km.doc_regions (doc_id, page_start, page_end, status,"
                    " quarantine_code) VALUES (:doc_id, :ps, :pe, 'quarantined', :code)"
                ),
                {"doc_id": doc_id, "ps": page_start, "pe": page_end, "code": outcome.code},
            )
            # Audit ONLY on the first insert: T7's per-batch OCR gating re-quarantines a
            # low-conf page from every batch that sees it; the doc_regions row dedupes, so
            # the audit must too (else N duplicate rows per region — final-review Minor).
            # OI-245: the page-regen enqueue rides the SAME first-insert gate, for the same
            # reason (the OI-74 coalescing would drop the repeats anyway, but a re-quarantine
            # after the queued job has already run must not silently re-dirty the plane).
            entities, jobs = _enqueue_page_regen(
                conn, _REGION_ENTITIES_SQL, {"doc_id": doc_id, "ps": page_start, "pe": page_end}
            )
            _recheck_conflicts(
                conn,
                _REGION_ENTITIES_SQL,
                {"doc_id": doc_id, "ps": page_start, "pe": page_end},
                f"quarantine-{doc_id}-{outcome.code}-{page_start}-{page_end}",
            )
            _audit(conn, SYSTEM_ACTOR, "quarantine", {**ref, **_regen_ref(entities, jobs)})
        exempt = outcome.code in FIGURE_RECOVERY_EXEMPT_CODES
        hide = _REGION_HIDE_KEEPING_FIGURES_SQL if exempt else _REGION_HIDE_SQL
        params = {"doc_id": doc_id, "ps": page_start, "pe": page_end}
        conn.execute(hide, params)
        if exempt:
            flipped = conn.execute(_REGION_SEARCHABLE_ONLY_SQL, params).all()
            # The carriers ride THIS transaction and this path, so the T7 re-gating sequence
            # (chunks first, region after) is counted exactly as the chunk-first one is.
            record_searchable_only(conn, doc_id, [(r[0], r[1]) for r in flipped], replace=False)


#: ``documents.meta`` key carrying a quarantine decision that has been DEFERRED by one stage
#: (S75 seam 2, OI-307). Written by ``parse``/``ocr`` when ``gates.split_deferred_coverage``
#: holds back a ``PARSE_COVERAGE`` outcome, read and always CLEARED by the ``figure`` stage,
#: which re-takes the decision over the transcribed pages. It is the control flag AND the
#: record: a document sitting with this key has not yet had its coverage decision taken.
DEFERRED_QUARANTINE_META_KEY = "parse_coverage_deferred"


def defer_quarantine(conn: Connection, doc_id: uuid.UUID, outcome: GateOutcome, stage: str) -> None:
    """Record a doc-scope gate decision HELD BACK for the ``figure`` stage to re-take.

    Two carriers, both in the caller's stage transaction:

    * ``documents.meta.parse_coverage_deferred`` — the flag ``figure`` reads. Nothing else in
      the pipeline consults it, and ``figure`` removes it whichever way the re-check lands.
      A stale flag cannot outlive one hop in EITHER direction: ``figure`` clears it when it
      re-takes the decision, and ``parse``/``ocr`` clear it unconditionally whenever they
      evaluate the decision again — so a deferral superseded by a later pass that quarantines
      OR passes is gone before ``figure`` could act on it (review round 1, M2).
    * an ``audit_log`` row, action ``quarantine_deferred``, carrying the outcome's own ref
      shape. The owner's standing rule is that a silent fail-safe must be discoverable
      (session-46 ruling); the inverse — a gate that did NOT fire when it would have — is
      exactly as owed, and this row is where an operator reads it.

    The document's ``status`` is untouched: nothing has been quarantined yet.
    """
    conn.execute(
        text("UPDATE km.documents SET meta = meta || CAST(:m AS jsonb) WHERE doc_id = :doc_id"),
        {
            "doc_id": doc_id,
            "m": json.dumps(
                {
                    DEFERRED_QUARANTINE_META_KEY: {
                        "code": outcome.code,
                        "detail": outcome.detail,
                        "stage": stage,
                    }
                },
                default=str,
            ),
        },
    )
    _audit(
        conn,
        SYSTEM_ACTOR,
        "quarantine_deferred",
        {
            "doc_id": doc_id,
            "code": outcome.code,
            "detail": outcome.detail,
            "stage": stage,
            "deferred_to": "figure",
        },
    )


def clear_deferred_quarantine(conn: Connection, doc_id: uuid.UUID) -> None:
    """Drop :data:`DEFERRED_QUARANTINE_META_KEY` — the deferred decision has been re-taken, or
    superseded because the stage that deferred it has since evaluated the decision again.

    Idempotent, and a no-op on a document that never carried the key: the ``jsonb_exists``
    predicate means the common case (every document that never deferred) writes no row at all,
    which is what lets ``parse``/``ocr`` call this UNCONDITIONALLY on every commit (review
    round 1, M2) without adding a row rewrite to every parse."""
    conn.execute(
        text(
            "UPDATE km.documents SET meta = meta - :k"
            " WHERE doc_id = :doc_id AND jsonb_exists(meta, :k)"
        ),
        {"doc_id": doc_id, "k": DEFERRED_QUARANTINE_META_KEY},
    )


#: ``documents.meta`` key carrying the REGION-HOLD reading of plan pcov (R-122-10 / R-125-1): what the
#: coverage family decided over the complete page set — held pages, OCR-coded LOW pages, good pages,
#: the floor and the verdict (``returned`` / ``doc_scope``) — plus the stage that decided it. Written
#: only when ``[gates_ingest.region]`` is ON and the region rule RAN; cleared by the OCR commit (the
#: first complete-set evaluation) before it decides again, so a re-run never shows a stale reading.
COVERAGE_REGION_META_KEY = "coverage_region"


def record_coverage_region(conn: Connection, doc_id: uuid.UUID, detail: dict, stage: str) -> None:
    """Write the region-hold carrier + ONE summary audit row (action ``coverage_region``), in the
    caller's stage transaction. The per-page ``quarantine`` audit rows are ``apply_quarantine``'s own
    (first insert only); this row is the document-level record that a coverage verdict was REPLACED by
    page holds (or confirmed at document scope by the floor) — a gate that did not fire at document
    scope must be as discoverable as one that did (session-46 rule)."""
    reading = {**detail, "stage": stage}
    conn.execute(
        text("UPDATE km.documents SET meta = meta || CAST(:m AS jsonb) WHERE doc_id = :doc_id"),
        {"doc_id": doc_id, "m": json.dumps({COVERAGE_REGION_META_KEY: reading}, default=str)},
    )
    _audit(conn, SYSTEM_ACTOR, "coverage_region", {"doc_id": doc_id, **reading})


#: ``documents.meta`` key of the pptx structural-completeness reading (R-120-3 (c), plan pcov row 2) — the
#: same string as ``km.ingest.pptx_structural.META_KEY`` (that module is the producer; this one writes).
COVERAGE_STRUCTURAL_META_KEY = "coverage_structural"


def record_coverage_structural(conn: Connection, doc_id: uuid.UUID, detail: dict) -> None:
    """Write the pptx structural reading (meta key overwritten — parse re-decides it every run) + ONE audit
    row (action ``coverage_structural``), in parse's stage transaction. A ``complete`` verdict means a
    PARSE_COVERAGE verdict was NOT taken; that must be as discoverable as one that was (session-46)."""
    conn.execute(
        text("UPDATE km.documents SET meta = meta || CAST(:m AS jsonb) WHERE doc_id = :doc_id"),
        {"doc_id": doc_id, "m": json.dumps({COVERAGE_STRUCTURAL_META_KEY: detail}, default=str)},
    )
    _audit(conn, SYSTEM_ACTOR, "coverage_structural", {"doc_id": doc_id, **detail})


def clear_coverage_region(conn: Connection, doc_id: uuid.UUID) -> None:
    """Drop :data:`COVERAGE_REGION_META_KEY`; a no-op row-wise when absent (``jsonb_exists``)."""
    conn.execute(
        text(
            "UPDATE km.documents SET meta = meta - :k"
            " WHERE doc_id = :doc_id AND jsonb_exists(meta, :k)"
        ),
        {"doc_id": doc_id, "k": COVERAGE_REGION_META_KEY},
    )


def mark_region_degraded(
    conn: Connection, doc_id: uuid.UUID, page_start: int, page_end: int, code: str, detail: dict
) -> None:
    """Record a DEGRADED (not quarantined) region for a page range whose claim extraction
    partially failed (Track 1, EXTRACT_TRUNCATED). Unlike ``apply_quarantine``'s region branch,
    this DOES NOT clear ``chunks.retrievable``: the chunk TEXT is intact and stays searchable —
    only claim extraction was lost — so degrading, not hiding, is correct (invariant: split over
    merge; humans adjudicate; degraded regions are never auto-promoted to canonical). Idempotent:
    an identical (doc, range, code) region is not duplicated; the audit row is written only on the
    first insert. The audit action is ``'extract_truncated_region'``, deliberately NOT
    ``'quarantine'`` (which admin.py groups on) — a degrade must not read as a quarantine.
    Runs inside the caller's transaction — never commits."""
    exists = conn.execute(
        text(
            "SELECT 1 FROM km.doc_regions WHERE doc_id = :d AND page_start = :ps"
            " AND page_end = :pe AND status = 'degraded' AND quarantine_code = :code"
        ),
        {"d": doc_id, "ps": page_start, "pe": page_end, "code": code},
    ).first()
    if exists:
        return
    conn.execute(
        text(
            "INSERT INTO km.doc_regions (doc_id, page_start, page_end, status, quarantine_code)"
            " VALUES (:d, :ps, :pe, 'degraded', :code)"
        ),
        {"d": doc_id, "ps": page_start, "pe": page_end, "code": code},
    )
    _audit(
        conn,
        SYSTEM_ACTOR,
        "extract_truncated_region",
        {"doc_id": doc_id, "code": code, "pages": [page_start, page_end], "detail": detail},
    )


def sync_encoding_residue_region(conn: Connection, doc_id: uuid.UUID, detail: dict | None) -> None:
    """Make the document's ``ENCODING_RESIDUE`` degraded region match THIS parse's reading.

    ``detail`` set: one region over page 0 (an e-mail body is one page-0 text) exists after the
    call; the audit row (action :data:`ENCODING_RESIDUE_AUDIT`, deliberately not
    ``'quarantine'``) is written only when the row is first inserted. ``detail`` None: any such
    region is deleted, so a re-parse that reads clean, or whose document a doc-scope quarantine
    took, leaves no residue row (identify reruns do not clear doc_regions). Scoped to this code:
    a degraded region of another mechanism is never touched. Chunk retrievability is not
    changed. Runs inside the caller's transaction."""
    if detail is None:
        conn.execute(
            text(
                "DELETE FROM km.doc_regions WHERE doc_id = :d AND status = 'degraded'"
                " AND quarantine_code = :code"
            ),
            {"d": doc_id, "code": ENCODING_RESIDUE},
        )
        return
    exists = conn.execute(
        text(
            "SELECT 1 FROM km.doc_regions WHERE doc_id = :d AND status = 'degraded'"
            " AND quarantine_code = :code"
        ),
        {"d": doc_id, "code": ENCODING_RESIDUE},
    ).first()
    if exists:
        return
    conn.execute(
        text(
            "INSERT INTO km.doc_regions (doc_id, page_start, page_end, status, quarantine_code)"
            " VALUES (:d, 0, 0, 'degraded', :code)"
        ),
        {"d": doc_id, "code": ENCODING_RESIDUE},
    )
    _audit(
        conn,
        SYSTEM_ACTOR,
        ENCODING_RESIDUE_AUDIT,
        {"doc_id": doc_id, "code": ENCODING_RESIDUE, "pages": [0, 0], "detail": detail},
    )


def sync_digit_map_region(
    conn: Connection, doc_id: uuid.UUID, pages: Sequence[int], detail: dict | None
) -> None:
    """Make the document's ``TEXT_LAYER_DIGIT_MAP`` degraded regions match THIS parse (OI-1230): one row per run of
    ``pages``, none when it is empty (a re-parse that repairs or reads clean, or a document a doc-scope quarantine took).
    The audit row is written only when a row is new. Scoped to this code, like :func:`sync_encoding_residue_region`; the
    pages stay retrievable, and ``km.claims.resolve`` mints their claims advisory."""
    want = set(page_ranges(pages))
    have = {
        (r.page_start, r.page_end)
        for r in conn.execute(
            text(
                "SELECT page_start, page_end FROM km.doc_regions WHERE doc_id = :d"
                " AND status = 'degraded' AND quarantine_code = :code"
            ),
            {"d": doc_id, "code": REGION_CODE},
        )
    }
    for lo, hi in have - want:
        conn.execute(
            text(
                "DELETE FROM km.doc_regions WHERE doc_id = :d AND status = 'degraded' AND quarantine_code = :code"
                " AND page_start IS NOT DISTINCT FROM :ps AND page_end IS NOT DISTINCT FROM :pe"
            ),
            {"d": doc_id, "code": REGION_CODE, "ps": lo, "pe": hi},
        )
    new = sorted(want - have)
    if not new:
        return
    conn.execute(
        text(
            "INSERT INTO km.doc_regions (doc_id, page_start, page_end, status, quarantine_code)"
            " VALUES (:d, :ps, :pe, 'degraded', :code)"
        ),
        [{"d": doc_id, "ps": lo, "pe": hi, "code": REGION_CODE} for lo, hi in new],
    )
    _audit(
        conn,
        SYSTEM_ACTOR,
        REGION_AUDIT,
        {"doc_id": doc_id, "code": REGION_CODE, "pages": [list(p) for p in new], "detail": detail},
    )


def record_digit_map_events(
    conn: Connection, doc_id: uuid.UUID, stamp: Mapping[str, Any] | None
) -> None:
    """The two ledger rows of the PDF digit-map check (OI-1230; its code review's m-1 and m-2, D-2207), from THIS parse's
    stamp and in its transaction: ``ingest.digit_map_check_failed`` (warn) when the check itself failed or could not read
    a font, so digits of this document stand unchecked with no region and canonical claims;
    ``ingest.digit_map_repaired`` (info) for every repaired document. Counts, page numbers and an exception class only."""
    if not stamp:
        return
    if stamp["error"] or stamp["fonts_unreadable"]:
        record_degradation(
            "ingest.digit_map_check_failed",
            severity="warn",
            subject_type="document",
            subject_id=doc_id,
            detail={k: stamp[k] for k in ("mode", "error", "fonts_unreadable")},
            conn=conn,
            throttle=False,
        )
    if stamp["entries_repaired"]:
        keys = ("fonts_wrong", "entries_repaired", "entries_own_alone", "evidence")
        record_degradation(
            "ingest.digit_map_repaired",
            severity="info",
            subject_type="document",
            subject_id=doc_id,
            detail={k: stamp[k] for k in (*keys, "chars_changed", "pages_changed")},
            conn=conn,
            throttle=False,
        )


def record_letter_damage(
    conn: Connection, doc_id: uuid.UUID, record: Mapping[str, Any] | None
) -> None:
    """``documents.meta.letter_damage`` from THIS parse (OI-1284), in its transaction: written when there is a reading,
    retracted otherwise (no row without the key is touched). Pages that KEPT letters their font does not name also get
    one ``ingest.letter_damage_kept`` ledger row (warn): they stay searchable and claim-eligible. Another format's count
    gets one too (info). Counts and page numbers only."""
    if record is None:
        conn.execute(
            text(
                "UPDATE km.documents SET meta = meta - 'letter_damage'"
                " WHERE doc_id = :d AND jsonb_exists(meta, 'letter_damage')"
            ),
            {"d": doc_id},
        )
        return
    conn.execute(
        text("UPDATE km.documents SET meta = meta || CAST(:m AS jsonb) WHERE doc_id = :d"),
        {"m": json.dumps({"letter_damage": dict(record)}), "d": doc_id},
    )
    kept = record.get("kept_pages") or {}
    detail: dict[str, Any] = {"foreign_letters": record.get("foreign_letters")}
    if kept:
        detail = {
            "pages": sorted(int(p) for p in kept),
            "unnamed_letters": sum(int(c["unnamed_letters"]) for c in kept.values()),
            "unnamed_glyphs": sum(int(c["unnamed_glyphs"]) for c in kept.values()),
            "max_share": max(float(c["unnamed_share"]) for c in kept.values()),
        }
    elif not detail["foreign_letters"]:
        return
    record_degradation(
        "ingest.letter_damage_kept",
        severity="warn" if kept else "info",
        subject_type="document",
        subject_id=doc_id,
        detail=detail,
        conn=conn,
        throttle=False,
    )


def record_margin_lines(
    conn: Connection, doc_id: uuid.UUID, record: Mapping[str, Any] | None
) -> None:
    """This parse's margin counts, cleared when absent. Log retained numbers only;
    D-3058 also records drops alongside new OCR referrals in document metadata.
    Counts and page numbers only.
    """
    if record is None:
        conn.execute(
            text(
                "UPDATE km.documents SET meta = meta - 'margin_lines'"
                " WHERE doc_id = :d AND jsonb_exists(meta, 'margin_lines')"
            ),
            {"d": doc_id},
        )
        return
    conn.execute(
        text("UPDATE km.documents SET meta = meta || CAST(:m AS jsonb) WHERE doc_id = :d"),
        {"m": json.dumps({"margin_lines": dict(record)}), "d": doc_id},
    )
    kept = record["kept_pages"]
    if not kept:  # D-3058: metadata can record removals alone; this notice is for retained lines.
        return
    record_degradation(
        "ingest.margin_numbers_kept",
        severity="info",
        subject_type="document",
        subject_id=doc_id,
        detail={"pages": sorted(int(p) for p in kept), "lines": sum(kept.values())},
        conn=conn,
        throttle=False,
    )


#: Document-scope holds taken on the READ text, before any chunk exists: a release must queue the rest of the ingest.
_HELD_BEFORE_CHUNKS = frozenset({"PARSE_COVERAGE", "ENCODING", "GARBLED", "FA_REVERSED_TEXT"})


def _continue_ingest(conn: Connection, doc_id: uuid.UUID) -> list[str]:
    """Queue what a hold before chunking stopped (REVIEW-FONTMAP M4): the pages still owed to OCR, else ``figure``, which
    goes on to normalize. Returns the stages queued; nothing when the document has chunks or another kind of hold."""
    row = conn.execute(
        text(
            "SELECT quarantine_code, meta->'ocr_pending'->'pages' AS pages,"
            " EXISTS (SELECT 1 FROM km.chunks c WHERE c.doc_id = d.doc_id) AS chunked,"
            " (SELECT COALESCE(MAX((payload ->> 'rerun')::int), 0) + 1 FROM km.jobs j"
            "   WHERE j.doc_id = d.doc_id AND payload ->> 'rerun' IS NOT NULL) AS nonce"
            " FROM km.documents d WHERE doc_id = :d"
        ),
        {"d": doc_id},
    ).one()
    if row.chunked or row.quarantine_code not in _HELD_BEFORE_CHUNKS:
        return []
    if not row.pages:
        enqueue(conn, "figure", doc_id=doc_id, payload={"rerun": row.nonce})
        return ["figure"]
    set_ocr_pending(conn, doc_id, row.pages, row.nonce)
    for batch in batched_list(row.pages, DEDUPE_BATCH_CAP):
        enqueue(conn, "ocr", doc_id=doc_id, payload={"pages": batch, "rerun": row.nonce})
    return ["ocr"]


#: The preview's four reads, all index-backed (OI-201: query COST is the safety property, not
#: read-only-ness) — ``documents_pkey``, ``doc_regions_doc_idx``, ``chunks_doc_idx``,
#: ``claims_doc_idx``. Deliberately absent: a tension count. The only predicate available for
#: "tensions touching this document's claims" is an ``unnest(pole_claims)`` scan, which is not
#: index-backed at corpus scale — so the preview reports what it can read cheaply and the
#: applied summary reports the tension flips from the write's own rowcount.
_PREVIEW_DOC_SQL = text(
    "SELECT filename, status::text AS status, quarantine_code"
    " FROM km.documents WHERE doc_id = :doc_id"
)
#: The same read, taking the document's pkey row FOR UPDATE. Preview-then-act is a
#: check-then-act: under READ COMMITTED a concurrent :func:`apply_quarantine` (doc scope),
#: :func:`reject` or the ``identify`` rerun flip landing between the preview's SELECT and
#: :func:`force_accept`'s UPDATE would be silently overwritten, and the refusal table is the
#: safety mechanism of this path. The CLI previews under the lock when it is about to write
#: (``--apply``) and reads unlocked for a dry run, which writes nothing to protect.
#: Serialisation is against writers that touch the DOCUMENT row — which includes the rerun
#: path, because ``identify`` flips ``documents.status`` BEFORE it deletes the doc's
#: quarantined ``doc_regions`` rows (``identify.py``). A region INSERT by a region-scope
#: ``apply_quarantine`` is NOT serialised by this lock; that direction only ever adds a reason
#: to proceed, never removes one. No retry loop (recon §9.3): a blocked act waits, and the
#: refusal is then computed on the row as the winner left it.
_PREVIEW_DOC_LOCKED_SQL = text(
    "SELECT filename, status::text AS status, quarantine_code"
    " FROM km.documents WHERE doc_id = :doc_id FOR UPDATE"
)
#: :func:`force_accept` re-reads the status it is about to overwrite under the same lock, so
#: the ``prior_status`` it reports is the one its UPDATE actually replaced.
_PRIOR_STATUS_SQL = text("SELECT status::text FROM km.documents WHERE doc_id = :doc_id FOR UPDATE")
_PREVIEW_REGIONS_SQL = text(
    "SELECT count(*) FILTER (WHERE status = 'quarantined') AS quarantined,"
    "       count(*) FILTER (WHERE status = 'degraded') AS degraded"
    " FROM km.doc_regions WHERE doc_id = :doc_id"
)
#: OI-323 / D-IMPL-272: drop markers are excluded. They land `retrievable = false` by
#: construction, so counting them would report every one as a HIDDEN chunk and show the
#: operator a document far more damaged than it is (445 of them on one live html document).
_PREVIEW_CHUNKS_SQL = text(
    "SELECT count(*) AS n, count(*) FILTER (WHERE NOT retrievable) AS hidden"
    " FROM km.chunks WHERE doc_id = :doc_id AND NOT graphic_dropped"
)
_PREVIEW_CLAIMS_SQL = text(
    "SELECT count(*) AS n,"
    "       count(*) FILTER (WHERE NOT ('force_accept' = ANY(advisory_reason))) AS would_flip,"
    "       count(DISTINCT entity_id) AS entities"
    " FROM km.claims WHERE doc_id = :doc_id"
)

#: Force-accept accepts a document DESPITE a failed gate. The act is unconditional
#: (:func:`force_accept` stamps every claim of the document permanently advisory), so the
#: precondition table lives HERE rather than in the CLI — main.py is orchestrator-only (AM-2)
#: and any other surface gets the same answers for free.
#:
#: ``rejected`` refuses on purpose: it mirrors :func:`apply_quarantine`'s never-flip-a-rejected-doc
#: asymmetry (humans adjudicate; a straggler must not undo the admin decision). A rejection is
#: TERMINAL on this store (OI-707): identify's status flip skips a rejected document
#: (``km.ingest.identify``: ``status NOT IN ('rejected', 'superseded')``), so a re-run completes
#: 'done' and schedules nothing, and intake dedupes identical bytes onto this same row
#: (``km.ingest.intake``, the sha256 short-circuit). The document comes back only as a NEW row:
#: a re-ingest after a reset, or a new revision with different bytes. Pinned by
#: tests/unit/ingest/test_quarantine_rejected_refusal.py.
_REJECTED_IS_TERMINAL = (
    "it is terminal on"
    " this store: no re-run reverses it (identify skips a rejected document). It returns only"
    " as a new document — re-ingested after a reset, or submitted as a new revision with"
    " different bytes (the same bytes dedupe onto this rejected row)."
)
_REJECTED_REFUSAL = (
    "document is 'rejected' — a human rejection is not force-accepted, and " + _REJECTED_IS_TERMINAL
)
#: OI-992: document status -> why the admin re-run route refuses it. These are the statuses identify skips (above), so
#: a re-run would be answered 'queued' and do nothing.
RERUN_REFUSALS: dict[str, str] = {
    "rejected": "document is 'rejected' — a human rejection is not re-run: "
    + _REJECTED_IS_TERMINAL,
    "superseded": "document is 'superseded' — a newer version stands in its place, and a re-run"
    " would do nothing (identify skips a superseded document).",
}
_NOTHING_REFUSAL = (
    "nothing to accept: status is {status!r} with no quarantined region."
    " force-accept applies to a quarantined document, or to an active/processing one"
    " carrying a quarantined doc_regions row."
)


def force_accept_preview(conn: Connection, doc_id: uuid.UUID, *, lock: bool = False) -> dict:
    """Read-only precondition + fan-out report for the CLI's dry run (A12 / OI-251).

    Returns the counts an operator needs BEFORE accepting a failed gate — how many claims of
    this document would become permanently advisory, and how many entity pages that
    re-projects — plus ``refusal``: ``None`` when the act may proceed, otherwise the
    human-readable reason it may not. ``found`` is False for an unknown ``doc_id`` (the
    caller's bad-usage case, deliberately distinct from a refusal).

    Every read is index-backed (see the ``_PREVIEW_*`` constants above); this runs on the live
    box against documents with up to ~2,295 distinct entities.

    ``lock=True`` takes the document's pkey row FOR UPDATE, so the status the refusal is
    computed on is the status :func:`force_accept` then overwrites in the same transaction
    (see ``_PREVIEW_DOC_LOCKED_SQL`` for what that does and does not serialise). The CLI sets
    it under ``--apply`` only: a dry run has nothing to protect.
    """
    sql = _PREVIEW_DOC_LOCKED_SQL if lock else _PREVIEW_DOC_SQL
    doc = conn.execute(sql, {"doc_id": doc_id}).mappings().first()
    if doc is None:
        return {"found": False, "refusal": f"no document {doc_id}"}

    regions = conn.execute(_PREVIEW_REGIONS_SQL, {"doc_id": doc_id}).mappings().one()
    chunks = conn.execute(_PREVIEW_CHUNKS_SQL, {"doc_id": doc_id}).mappings().one()
    claims = conn.execute(_PREVIEW_CLAIMS_SQL, {"doc_id": doc_id}).mappings().one()

    status = doc["status"]
    refusal: str | None = None
    note: str | None = None
    if status == "rejected":
        refusal = _REJECTED_REFUSAL
    elif status == "quarantined":
        pass  # the ruled case
    elif status == "degraded":
        note = "already force-accepted — this re-enqueues regen/republish only."
    elif status in ("active", "processing") and regions["quarantined"]:
        # The TRIGGER is a region; the ACT is not. force_accept flips the WHOLE document to
        # 'degraded' and stamps every claim of it advisory (unchanged Wave-4 semantics). Say so
        # rather than let "region-scoped" read as "only that region": the counts printed above
        # are the document's, and they are the ones that move.
        article = "an" if status[0] in "aeiou" else "a"
        note = (
            f"{regions['quarantined']} quarantined region(s) on {article} {status} document"
            " — but the ACT is document-scoped: the whole document goes 'degraded' and ALL"
            " the claims counted above become advisory, not just the region's."
        )
    else:
        refusal = _NOTHING_REFUSAL.format(status=status)

    return {
        "found": True,
        "filename": doc["filename"],
        "status": status,
        "quarantine_code": doc["quarantine_code"],
        "regions_quarantined": regions["quarantined"],
        "regions_degraded": regions["degraded"],
        "chunks": chunks["n"],
        "chunks_hidden": chunks["hidden"],
        "claims": claims["n"],
        "claims_would_flip": claims["would_flip"],
        "entities": claims["entities"],
        "refusal": refusal,
        "note": note,
    }


def force_accept(
    conn: Connection,
    doc_id: uuid.UUID,
    actor: str,
    *,
    reason: str | None = None,
    via: str | None = None,
) -> dict:
    """FR-I13 force-accept: doc → 'degraded' (its claims become advisory in
    Wave 4), quarantined regions → 'degraded', chunks restored retrievable, and
    (OI-245) ``regen_pages`` enqueued for the document's entities so the stored page
    projections pick the restored claims back up — the mirror of the quarantine path.

    Retroactive half (plan Rev 2 M3): when the doc ALREADY has claims (force-accept
    AFTER extraction), add the ``'force_accept'`` source to their ``advisory_reason``
    (multi-source array — never clobbering ``born_advisory`` / ``stratum_gate``),
    set ``advisory=true``, and requeue ``contradict`` for the affected entities so
    the newly-advisory poles drop out of the contradiction join. All in the caller's
    single transaction, alongside the status flip. The prospective half (claims of a
    'degraded' doc born advisory) lives in the resolve stage. Force-accept BEFORE
    extraction touches no claims here — resolve stamps them at insert.

    A12 / OI-251 additions (session 74), both additive and both for the CLI that is this
    function's FIRST production caller:

    * ``reason`` (the durable why — an override without one is unreviewable, the
      ``km adjudicate gate --reason`` precedent) and ``via`` (which surface acted) are folded
      into the audit ref alongside the existing keys, which are untouched;
    * the summary of what the act did is RETURNED instead of ``None`` so the caller can print
      it. Nothing read the old ``None``, and positional call sites are unaffected;
    * the ``prior_status`` read takes the document's pkey row FOR UPDATE (``_PRIOR_STATUS_SQL``),
      which is what makes the CLI's preview-then-act atomic against the other writers of
      ``documents.status`` — see ``_PREVIEW_DOC_LOCKED_SQL``."""
    prior_status = conn.execute(_PRIOR_STATUS_SQL, {"doc_id": doc_id}).scalar_one()
    conn.execute(
        text("UPDATE km.documents SET status = 'degraded' WHERE doc_id = :doc_id"),
        {"doc_id": doc_id},
    )
    conn.execute(
        text(
            "UPDATE km.doc_regions SET status = 'degraded'"
            " WHERE doc_id = :doc_id AND status = 'quarantined'"
        ),
        {"doc_id": doc_id},
    )
    # OI-323 / D-IMPL-272: one of the TWO `SET retrievable = true` writers in the codebase (the
    # other is region_accept's `_RA_UNHIDE_SQL`, OI-624), and therefore one of the two places a
    # drop marker could be un-hidden. The chunker's clear is one-way; both twins carry the same
    # predicate so no admin act reverses it.
    conn.execute(
        text(
            "UPDATE km.chunks SET retrievable = true WHERE doc_id = :doc_id AND NOT graphic_dropped"
        ),
        {"doc_id": doc_id},
    )
    flipped = conn.execute(
        text(
            "UPDATE km.claims"
            " SET advisory_reason = array_append(advisory_reason, 'force_accept'),"
            "     advisory = true"
            " WHERE doc_id = :doc_id AND NOT ('force_accept' = ANY(advisory_reason))"
            " RETURNING claim_id, entity_id, cardinality(advisory_reason) AS card"
        ),
        {"doc_id": doc_id},
    ).all()
    # A claim crossed advisory false→true iff it now sits at cardinality 1 (it carried
    # no prior reason). Only those changed contradiction eligibility, so — mirroring the
    # advisory_sweep retroactive half + addendum M20/§4.5 cascade (T13-DA-4) — flag any
    # open/resolved tension whose poles intersect those claims for re-evaluation. Claims
    # already advisory via another source (e.g. reference_plane) did NOT change status.
    boundary_claim_ids = [r.claim_id for r in flipped if r.card == 1]
    tensions_flagged = 0
    if boundary_claim_ids:
        tensions_flagged = conn.execute(
            text(
                "UPDATE km.tensions SET needs_reeval = true, updated_at = now()"
                " WHERE EXISTS ("
                "   SELECT 1 FROM unnest(pole_claims) pc WHERE pc = ANY(:claim_ids))"
            ),
            {"claim_ids": boundary_claim_ids},
        ).rowcount
    # OI-245: un-quarantine is the mirror asymmetry — the document's claims become eligible for
    # synthesis again, but every published page that dropped them at its last regen keeps the
    # stale projection until something else dirties it. Enqueue over the WHOLE document's entity
    # set (not just ``flipped``): a claim that was already advisory for another reason still
    # re-enters the page projection when the document leaves 'quarantined'.
    regen_entities, regen_jobs = _enqueue_page_regen(conn, _DOC_ENTITIES_SQL, {"doc_id": doc_id})
    continued = _continue_ingest(conn, doc_id) if prior_status == "quarantined" else []
    audit_id = _audit(
        conn,
        actor,
        "force_accept",
        {
            "doc_id": doc_id,
            "reason": reason,
            "via": via,
            "continued": continued,
            **_regen_ref(regen_entities, regen_jobs),
        },
    )
    entities = sorted({str(r.entity_id) for r in flipped})
    contradict_jobs = 0
    for i in range(0, len(entities), 500):
        enqueue(
            conn,
            "contradict",
            doc_id=None,
            payload={"entity_ids": entities[i : i + 500], "rerun": audit_id},
        )
        contradict_jobs += 1
    return {
        "doc_id": str(doc_id),
        "prior_status": prior_status,
        "claims_flipped": len(flipped),
        "boundary_flips": len(boundary_claim_ids),
        "tensions_flagged": tensions_flagged,
        "regen_entities": regen_entities,
        "regen_jobs": regen_jobs,
        "contradict_jobs": contradict_jobs,
        "continued": continued,
        "audit_id": audit_id,
    }


def reject(conn: Connection, doc_id: uuid.UUID, actor: str) -> None:
    """FR-I13 reject: doc → 'rejected'; chunks excluded from retrieval (M15); and the document's facts and relations
    leave the STORED pages too (PLAN-W11DEL r1 DEL-4, W11-DEL r1 2.1: until now a rejection queued no page, so every
    published page kept citing the rejected document's facts until something unrelated regenerated it). The page
    projection reads only active / degraded documents (``km.synth.project``), so the trigger is the missing half, as
    :func:`apply_quarantine`'s doc scope has it (OI-245): every entity holding one of the document's facts AND both
    ends of each of its relations is queued for regeneration; the counts ride the ``reject`` audit row.

    A rejection DELETES NOTHING and is terminal on this store (:data:`_REJECTED_REFUSAL`): taking a document out of the
    store is the removal routine's act (``km.removal.core.remove_documents``, ACT-R). No caller in ``src/km`` today."""
    conn.execute(
        text("UPDATE km.documents SET status = 'rejected' WHERE doc_id = :doc_id"),
        {"doc_id": doc_id},
    )
    conn.execute(
        text("UPDATE km.chunks SET retrievable = false WHERE doc_id = :doc_id"),
        {"doc_id": doc_id},
    )
    entities, jobs = _enqueue_page_regen(conn, _DOC_PAGE_TARGETS_SQL, {"doc_id": doc_id})
    _recheck_conflicts(conn, _DOC_ENTITIES_SQL, {"doc_id": doc_id}, f"reject-{doc_id}")
    _audit(conn, actor, "reject", {"doc_id": doc_id, **_regen_ref(entities, jobs)})


def rerun(conn: Connection, doc_id: uuid.UUID, stage: str, actor: str) -> None:
    """FR-I13 admin re-run: enqueue `stage` for the doc with a fresh
    {"rerun": n} payload nonce — deliberately distinct from prior payloads so
    `jobs_dedupe_uniq` doesn't suppress it (done rows are never pruned, M34).
    The orchestrator propagates the rerun key into every downstream NextJob
    (review P-3/P-4), so the nonce is computed per doc across ALL stages: a
    fresh nonce is then globally unused for the doc and a propagated payload
    can never collide with a prior direct rerun of a downstream stage
    (review F1). Direct `ocr` reruns are invalid — the pinned ocr payload is
    {"pages": [...]}; re-transcription is reached via rerun('parse'), which
    re-enqueues ocr with pages plus the propagated rerun key (review F2).

    Doc-scope-quarantined docs (wave-gate W-2b): **rerun('identify') is the
    remedy path** — it re-runs the full pipeline, and identify's status flip
    restores 'processing' AND clears `quarantine_code` (the doc simply
    re-quarantines if still bad). Rerunning a DOWNSTREAM stage on a
    quarantined doc will NOT restore 'active': embed only activates from
    'processing', and W-2a keeps rerun-inserted chunks retrievable=false
    while the doc stays hidden. That asymmetry is deliberate — FR-I13's
    re-run is a post-fix full re-evaluation, while `force_accept` is the
    accept-despite-failure action.

    A RERUN THAT NEVER REACHES THE CHUNK STAGE TEARS DOWN FIRST (PLAN-W11DEL r1
    DEL-4; W11-DEL r1 2.2, last bullet; DESIGN-KG 1.11): from ``embed``,
    ``extract`` or ``resolve`` (``km.claims.reextract.TEARDOWN_FIRST_STAGES``)
    the document's claim layer is torn down in THIS transaction
    (``km.claims.reextract.rerun_teardown``, the payload-keeping teardown with
    the re-ingest-in-place steps) before the job is queued, because resolve and
    relate only insert: a fact the new run no longer extracts would otherwise
    survive. From ``resolve`` the job carries the recovered extraction run id
    (and pass count), and a document with no staged extraction or no
    recoverable run id is REFUSED (ValueError) before any write. The ``rerun``
    audit row names the teardown's counts and the run id's source."""
    if stage == "ocr":
        raise ValueError(
            "direct 'ocr' rerun is invalid (ocr jobs require a page list);"
            " rerun 'parse' to force re-transcription"
        )
    nonce = conn.execute(
        text(
            "SELECT COALESCE(MAX((payload ->> 'rerun')::int), 0) + 1 FROM km.jobs"
            " WHERE doc_id = :doc_id AND payload ->> 'rerun' IS NOT NULL"
        ),
        {"doc_id": doc_id},
    ).scalar_one()
    from km.claims.reextract import TEARDOWN_FIRST_STAGES, rerun_teardown

    extra: dict = {}
    ref: dict = {"doc_id": doc_id, "stage": stage, "rerun": nonce}
    if stage in TEARDOWN_FIRST_STAGES:
        torn = rerun_teardown(conn, doc_id, stage, actor=actor)  # refuses before any write
        extra = dict(torn["payload"])
        ref["teardown"] = torn["teardown"]
        if "run_id" in extra:
            ref["run_id"] = extra["run_id"]
            ref["run_id_source"] = torn["run_id_source"]
            ref["run_id_warning"] = torn["run_id_warning"]
    enqueue(conn, stage, doc_id=doc_id, payload={**extra, "rerun": nonce})
    _audit(conn, actor, "rerun", ref)


# ------------------------------------------------------------------------------------------------
# OI-624 — `km ingest region-accept`: the audited PER-REGION accept (owner rulings R-126-2, R-129-1, R-129-2).
# Plan eval/reports/session-129/oi624/PLAN.txt (r3). force_accept's region-scoped sibling: ONE held page range of a
# returned document goes back to retrieval without degrading the document or stamping a claim advisory.
# ------------------------------------------------------------------------------------------------

#: ``documents.meta`` key: a LIST of the accepts this document carries, one entry per act
#: ``{region_ids, pages, codes, audit_id}``. The chunk stage's boundary read (``chunk._BOUNDARY_REGIONS_SQL``) keeps an
#: accepted OCR-failure page a split page while its region_id is listed; identify's rerun drops the key
#: (:func:`clear_region_accept`).
REGION_ACCEPT_META_KEY = "region_accept"

#: The act's audit action. ONE row per act.
REGION_ACCEPT_ACTION = "region_accept"

#: The extract-job payload key that tags the act's targeted re-extract; ``ExtractHandler.commit`` scopes a tagged run's
#: gate writes to the accepted range (plan ROW 4). Same literal as ``km.claims.extract.REGION_ACCEPT_PAYLOAD_KEY``.
REGION_ACCEPT_PAYLOAD_KEY = "region_accept"

#: Document statuses the act proceeds on. 'quarantined' (a doc-scope hide stands — the path is force-accept),
#: 'rejected' (a human rejection), 'superseded', and 'intake'/'processing' (the pipeline is in flight: a concurrent chunk
#: commit re-derives the chunks this act edits) refuse.
_REGION_ACCEPT_STATUSES = ("active", "degraded")

_RA_DOC_SQL = text(
    "SELECT filename, status::text AS status, meta FROM km.documents WHERE doc_id = :doc_id"
)
_RA_DOC_LOCKED_SQL = text(
    "SELECT filename, status::text AS status, meta FROM km.documents WHERE doc_id = :doc_id FOR UPDATE"
)
#: The exact-bounds 'quarantined' rows the act selects (plan SELECTION; deviation D2: every same-bounds row).
_RA_ROWS_SQL = text(
    "SELECT region_id, quarantine_code FROM km.doc_regions"
    " WHERE doc_id = :doc_id AND status = 'quarantined' AND page_start = :ps AND page_end = :pe"
    " ORDER BY quarantine_code, region_id"
)
_RA_ROWS_LOCKED_SQL = text(
    "SELECT region_id, quarantine_code FROM km.doc_regions"
    " WHERE doc_id = :doc_id AND status = 'quarantined' AND page_start = :ps AND page_end = :pe"
    " ORDER BY quarantine_code, region_id FOR UPDATE"
)
#: Every 'quarantined' row of the document, for the refusal text (doc_regions_doc_idx).
_RA_ALL_ROWS_SQL = text(
    "SELECT page_start, page_end, quarantine_code FROM km.doc_regions"
    " WHERE doc_id = :doc_id AND status = 'quarantined' ORDER BY page_start NULLS FIRST, page_end"
)

#: "No REMAINING quarantined row of this document covers c.page" — every quarantined row except the selected ones
#: (``:ids``; after W1 they are 'degraded' and drop out on their own). The open-bound shape of ``_PAGE_IN_REGION``: a
#: NULL bound is UNBOUNDED, so a NULL-bounds sibling (OI-315 DOCUMENT scope) holds every page — never ``BETWEEN``.
_NOT_COVERED_BY_REMAINING = (
    " NOT EXISTS (SELECT 1 FROM km.doc_regions r WHERE r.doc_id = c.doc_id AND r.status = 'quarantined'"
    "  AND r.region_id <> ALL(CAST(:ids AS uuid[]))"
    "  AND (r.page_start IS NULL OR c.page >= r.page_start) AND (r.page_end IS NULL OR c.page <= r.page_end))"
)
#: The same test restricted to a remaining EXEMPT-code row (the searchable-only flip's owner, S76 row 9).
_NOT_COVERED_BY_REMAINING_EXEMPT = (
    " NOT EXISTS (SELECT 1 FROM km.doc_regions r WHERE r.doc_id = c.doc_id AND r.status = 'quarantined'"
    "  AND r.region_id <> ALL(CAST(:ids AS uuid[])) AND r.quarantine_code = ANY(CAST(:exempt AS text[]))"
    "  AND (r.page_start IS NULL OR c.page >= r.page_start) AND (r.page_end IS NULL OR c.page <= r.page_end))"
)
_IN_RANGE = " c.page IS NOT NULL AND c.page >= :ps AND c.page <= :pe"

#: Hidden chunks of the range W2 would un-hide (never a drop marker; chunks_doc_idx).
_RA_UNHIDE_PREVIEW_SQL = text(
    "SELECT c.seq FROM km.chunks c WHERE c.doc_id = :doc_id AND"
    + _IN_RANGE
    + " AND NOT c.retrievable"
    " AND NOT c.graphic_dropped AND" + _NOT_COVERED_BY_REMAINING + " ORDER BY c.seq"
)
#: W2 — the un-hide. The SECOND `SET retrievable = true` writer (force_accept's is the first); it carries the same
#: `NOT graphic_dropped` (OI-323: a drop marker is never a retrieval candidate). extract_eligible is untouched.
_RA_UNHIDE_SQL = text(
    "UPDATE km.chunks c SET retrievable = true WHERE c.doc_id = :doc_id AND"
    + _IN_RANGE
    + " AND NOT c.retrievable AND NOT c.graphic_dropped AND"
    + _NOT_COVERED_BY_REMAINING
    + " RETURNING c.seq"
)
#: W3 — the searchable-only seqs of the range the act lifts (R-129-1): listed in the rollup, still ineligible, never a
#: marker, and on a page no remaining EXEMPT row covers.
_RA_LIFT_PREVIEW_SQL = text(
    "SELECT c.seq FROM km.chunks c WHERE c.doc_id = :doc_id AND c.seq = ANY(:seqs) AND"
    + _IN_RANGE
    + " AND NOT c.extract_eligible AND NOT c.graphic_dropped AND"
    + _NOT_COVERED_BY_REMAINING_EXEMPT
    + " ORDER BY c.seq"
)
_RA_LIFT_SQL = text(
    "UPDATE km.chunks c SET extract_eligible = true WHERE c.doc_id = :doc_id AND c.seq = ANY(:lift)"
    " AND NOT c.graphic_dropped RETURNING c.seq"
)
#: The rollup's surviving entries after a lift: (seq, page) read from the chunks still listed.
_RA_REMAINING_SQL = text(
    "SELECT c.seq, c.page FROM km.chunks c WHERE c.doc_id = :doc_id AND c.seq = ANY(:seqs)"
    " AND NOT c.graphic_dropped ORDER BY c.seq"
)
#: W7 — the extract targets: the loader's own filter (``extract.load_extract_doc``: kind, NOT quoted, extract_eligible,
#: retrievable) over the range, seq order. `NOT graphic_dropped` is implied by retrievable and stated anyway.
_RA_TARGETS_SQL = text(
    "SELECT c.chunk_id, c.seq FROM km.chunks c WHERE c.doc_id = :doc_id AND"
    + _IN_RANGE
    + " AND c.kind = ANY(:kinds) AND NOT c.quoted AND c.extract_eligible AND c.retrievable"
    " AND NOT c.graphic_dropped ORDER BY c.seq"
)
#: The dry run's target count: the same filter evaluated as it WILL stand after W2/W3 (hidden-but-unhideable chunks
#: count as retrievable, lifted seqs as eligible).
_RA_TARGETS_PREVIEW_SQL = text(
    "SELECT count(*) FROM km.chunks c WHERE c.doc_id = :doc_id AND"
    + _IN_RANGE
    + " AND c.kind = ANY(:kinds) AND NOT c.quoted AND NOT c.graphic_dropped"
    " AND (c.extract_eligible OR c.seq = ANY(:lift)) AND (c.retrievable OR c.seq = ANY(:unhide))"
)
_RA_CLAIMS_ON_SQL = text("SELECT count(*) FROM km.claims WHERE chunk_id = ANY(:ids)")
_RA_REGION_ENTITY_COUNT_SQL = text(
    "SELECT count(DISTINCT c.entity_id) FROM km.claims c JOIN km.chunks ch ON ch.chunk_id = c.chunk_id"
    " WHERE c.doc_id = :doc_id AND ch.page IS NOT NULL AND ch.page >= :ps AND ch.page <= :pe"
)
_RA_META_APPEND_SQL = text(
    "UPDATE km.documents SET meta = meta || jsonb_build_object(CAST(:k AS text),"
    " (CASE WHEN jsonb_typeof(meta -> CAST(:k AS text)) = 'array' THEN meta -> CAST(:k AS text)"
    "  ELSE '[]'::jsonb END) || jsonb_build_array(CAST(:entry AS jsonb)))"
    " WHERE doc_id = :doc_id"
)


class RegionAcceptRefused(ValueError):
    """The act's precondition table refused (the preview's ``refusal`` text)."""


def _check_bounds(page_start: int, page_end: int) -> None:
    if (
        isinstance(page_start, bool)
        or isinstance(page_end, bool)
        or not isinstance(page_start, int)
        or not isinstance(page_end, int)
        or page_start < 1
        or page_end < page_start
    ):
        raise ValueError(
            f"region-accept pages must be 1 <= a <= b, got {page_start!r}-{page_end!r}"
        )


def _fmt_bounds(ps: int | None, pe: int | None) -> str:
    return f"{'*' if ps is None else ps}-{'*' if pe is None else pe}"


def _extract_kinds() -> list[str]:
    # Lazy: km.claims.extract imports this module at load time.
    from km.claims.extract import ELIGIBLE_KINDS

    return list(ELIGIBLE_KINDS)


def _searchable_only_seqs(meta: object) -> list[int]:
    rollup = meta.get(SEARCHABLE_ONLY_META_KEY) if isinstance(meta, dict) else None
    if not isinstance(rollup, dict):
        return []
    return sorted({int(s) for s in rollup.get("seqs") or ()})


def region_accept_preview(
    conn: Connection, doc_id: uuid.UUID, page_start: int, page_end: int, *, lock: bool = False
) -> dict:
    """Read-only precondition + effect report for ``km ingest region-accept`` (OI-624).

    ``found`` is False for an unknown document (the caller's usage error); ``refusal`` is None when the act may proceed,
    else the human-readable reason. ``lock=True`` (the act itself) takes the document row AND the selected region rows
    FOR UPDATE, so the refusal is computed on the rows the act then writes (the force-accept preview-then-act shape,
    ``_PREVIEW_DOC_LOCKED_SQL``). Every read is index-backed (documents_pkey, doc_regions_doc_idx, chunks_doc_idx,
    claims_chunk / claims_doc indexes)."""
    _check_bounds(page_start, page_end)
    doc = (
        conn.execute(_RA_DOC_LOCKED_SQL if lock else _RA_DOC_SQL, {"doc_id": doc_id})
        .mappings()
        .first()
    )
    if doc is None:
        return {"found": False, "refusal": f"no document {doc_id}"}
    params = {"doc_id": doc_id, "ps": page_start, "pe": page_end}
    rows = conn.execute(_RA_ROWS_LOCKED_SQL if lock else _RA_ROWS_SQL, params).all()
    ids = [r[0] for r in rows]
    codes = [r[1] for r in rows]
    status = doc["status"]
    out: dict = {
        "found": True,
        "filename": doc["filename"],
        "status": status,
        "pages": [page_start, page_end],
        "region_ids": [str(i) for i in ids],
        "codes": codes,
        "refusal": None,
    }
    if status not in _REGION_ACCEPT_STATUSES:
        hint = {
            "quarantined": " A doc-scope quarantine stands: the path is `km ingest force-accept`.",
            # W11-DEL r1 review N6: a rerun does NOT reverse a rejection (identify skips a rejected document), so the
            # hint no longer names the rerun route; the words are force-accept's refusal's (OI-707).
            "rejected": " A human rejection is terminal on this store: no re-run reverses it (identify skips a"
            " rejected document); it returns only as a new document.",
            "processing": " The pipeline is in flight; accept once the document is active.",
            "intake": " The pipeline is in flight; accept once the document is active.",
        }.get(status, "")
        out["refusal"] = (
            f"document status is {status!r}; region-accept applies to an active or degraded document.{hint}"
        )
        return out
    if not ids:
        held = conn.execute(_RA_ALL_ROWS_SQL, {"doc_id": doc_id}).all()
        listed = ", ".join(f"{_fmt_bounds(r[0], r[1])} {r[2]}" for r in held) or "none"
        out["refusal"] = (
            f"no quarantined region with EXACTLY pages {page_start}-{page_end} (quarantined rows: {listed})."
            " A NULL-bounds row is document scope: the path is `km ingest force-accept`."
        )
        return out
    sq = {**params, "ids": ids}
    unhide = [r[0] for r in conn.execute(_RA_UNHIDE_PREVIEW_SQL, sq)]
    rollup = _searchable_only_seqs(doc["meta"])
    lift = (
        [
            r[0]
            for r in conn.execute(
                _RA_LIFT_PREVIEW_SQL,
                {**sq, "seqs": rollup, "exempt": sorted(FIGURE_RECOVERY_EXEMPT_CODES)},
            )
        ]
        if rollup
        else []
    )
    out["would_unhide"] = unhide
    out["would_lift"] = lift
    out["extract_targets"] = int(
        conn.execute(
            _RA_TARGETS_PREVIEW_SQL,
            {**params, "kinds": _extract_kinds(), "lift": lift, "unhide": unhide},
        ).scalar_one()
    )
    out["regen_entities"] = int(conn.execute(_RA_REGION_ENTITY_COUNT_SQL, params).scalar_one())
    return out


def region_accept(
    conn: Connection,
    doc_id: uuid.UUID,
    page_start: int,
    page_end: int,
    actor: str,
    *,
    reason: str,
    via: str,
) -> dict:
    """OI-624 ``km ingest region-accept --apply`` — in the CALLER's transaction (never commits). Order fixed (plan W0-W7):

    W0 lock + re-check (:func:`region_accept_preview` ``lock=True``; a refusal raises :class:`RegionAcceptRefused`);
    W1 the exact-bounds rows -> 'degraded'; W2 the range's hidden chunks -> retrievable (never a drop marker, never a
    page a remaining quarantined row covers); W3 the range's searchable-only figure recovery -> extract-eligible
    (R-129-1), the rollup rewritten ONLY through :func:`record_searchable_only` (``replace=True``); W4 regen for the
    entities with claims on the range; W5 ONE ``region_accept`` audit row (its id is the extract nonce); W6 the
    ``documents.meta.region_accept`` entry; W7 ONE extract job for exactly the range's extractable chunks, tagged
    ``region_accept`` — direct when no target carries a claim, through ``reextract_chunks`` (teardown) otherwise.
    The document's status and every claim's advisory state are untouched (R-129-2: the act writes no advisory reason)."""
    pre = region_accept_preview(conn, doc_id, page_start, page_end, lock=True)
    if not pre["found"] or pre["refusal"]:
        raise RegionAcceptRefused(pre["refusal"])
    params = {"doc_id": doc_id, "ps": page_start, "pe": page_end}
    ids = [uuid.UUID(i) for i in pre["region_ids"]]
    # W1
    conn.execute(
        text(
            "UPDATE km.doc_regions SET status = 'degraded'"
            " WHERE region_id = ANY(:ids) AND status = 'quarantined'"
        ),
        {"ids": ids},
    )
    sq = {**params, "ids": ids}
    # W2
    unhidden = sorted(r[0] for r in conn.execute(_RA_UNHIDE_SQL, sq))
    # W3
    meta = conn.execute(_RA_DOC_SQL, {"doc_id": doc_id}).mappings().one()["meta"]
    rollup = _searchable_only_seqs(meta)
    lifted: list[int] = []
    if rollup:
        lift = [
            r[0]
            for r in conn.execute(
                _RA_LIFT_PREVIEW_SQL,
                {**sq, "seqs": rollup, "exempt": sorted(FIGURE_RECOVERY_EXEMPT_CODES)},
            )
        ]
        if lift:
            lifted = sorted(
                r[0] for r in conn.execute(_RA_LIFT_SQL, {"doc_id": doc_id, "lift": lift})
            )
            remaining = [
                (int(r[0]), r[1])
                for r in conn.execute(
                    _RA_REMAINING_SQL, {"doc_id": doc_id, "seqs": sorted(set(rollup) - set(lifted))}
                )
            ]
            # The ONE writer of the rollup (r1 MINOR-5): an empty remainder REMOVES the key; a non-empty one is
            # rewritten and its own info ledger row records the re-derivation (as every chunk-commit one does). The
            # earlier `ingest.figure_text_searchable_only` rows are not reversed: they record the flip, not the state.
            record_searchable_only(conn, doc_id, remaining, replace=True)
    # targets (W7's set, read before the audit so the ref carries it)
    targets = conn.execute(_RA_TARGETS_SQL, {**params, "kinds": _extract_kinds()}).all()
    target_ids = [r[0] for r in targets]
    claims_on = (
        int(conn.execute(_RA_CLAIMS_ON_SQL, {"ids": target_ids}).scalar_one()) if target_ids else 0
    )
    path = "none" if not target_ids else ("reextract" if claims_on else "direct")
    # W4
    regen_entities, regen_jobs = _enqueue_page_regen(conn, _REGION_ENTITIES_SQL, params)
    # W5 — the act's ONE audit row
    audit_id = _audit(
        conn,
        actor,
        REGION_ACCEPT_ACTION,
        {
            "doc_id": doc_id,
            "region_ids": pre["region_ids"],
            "pages": [page_start, page_end],
            "codes": pre["codes"],
            "reason": reason,
            "via": via,
            "prior_doc_status": pre["status"],
            "chunks_unhidden": unhidden,
            "extract_eligible_restored": lifted,
            "extract_chunks": len(target_ids),
            "extract_path": path,
            **_regen_ref(regen_entities, regen_jobs),
        },
    )
    # W6
    entry = {
        "region_ids": pre["region_ids"],
        "pages": [page_start, page_end],
        "codes": pre["codes"],
        "audit_id": audit_id,
    }
    conn.execute(
        _RA_META_APPEND_SQL,
        {"doc_id": doc_id, "k": REGION_ACCEPT_META_KEY, "entry": json.dumps(entry)},
    )
    # W7
    tag = {REGION_ACCEPT_PAYLOAD_KEY: {"audit_id": audit_id, "pages": [page_start, page_end]}}
    if path == "direct":
        enqueue(
            conn,
            "extract",
            doc_id=doc_id,
            payload={
                "only_chunks": [str(c) for c in target_ids],
                "relink": {},
                "rerun": audit_id,
                **tag,
            },
        )
    elif path == "reextract":
        from km.claims.reextract import reextract_chunks

        reextract_chunks(conn, None, doc_id, target_ids, actor=actor, payload_extra=tag)
    return {
        "doc_id": str(doc_id),
        "prior_status": pre["status"],
        "region_ids": pre["region_ids"],
        "codes": pre["codes"],
        "chunks_unhidden": unhidden,
        "extract_eligible_restored": lifted,
        "extract_chunks": len(target_ids),
        "extract_path": path,
        "regen_entities": regen_entities,
        "regen_jobs": regen_jobs,
        "audit_id": audit_id,
    }


def clear_region_accept(conn: Connection, doc_id: uuid.UUID) -> None:
    """Drop :data:`REGION_ACCEPT_META_KEY` (identify's rerun: a re-evaluation from OCR; the accepted rows stay as
    'degraded' residue and must add no boundary). A no-op row-wise when absent."""
    conn.execute(
        text(
            "UPDATE km.documents SET meta = meta - :k"
            " WHERE doc_id = :doc_id AND jsonb_exists(meta, :k)"
        ),
        {"doc_id": doc_id, "k": REGION_ACCEPT_META_KEY},
    )


# ------------------------------------------------------------------------------------------------
# OI-642 — `km ingest region-unaccept`: the audited UNDO of a region-accept (owner ruling R-130-1).
# Lane UNACCEPT (session 130), REPORT eval/reports/session-130/unaccept/REPORT.txt. region_accept's mirror: the accepted
# exact-bounds row(s) go back to 'quarantined' and the range is re-hidden THROUGH apply_quarantine's own hide (+ its
# searchable-only twin for an exempt code); the range's claims are torn down by the re-extract teardown body
# (km.claims.reextract.teardown_chunks — no re-extract follows); the carrier entries are removed; ONE audit row.
# ------------------------------------------------------------------------------------------------

#: The act's audit action. ONE row per act (a teardown's per-chunk reextract.* rows belong to that sub-act — the OI-624 D3
#: reading).
REGION_UNACCEPT_ACTION = "region_unaccept"

#: Job statuses that mean "the pipeline is in flight for this document": the accept's own tagged extract -> resolve
#: chain mints INTO the range, so a teardown under it would race the re-mint (a commit after the teardown re-creates
#: claims on chunks the act just hid). The act refuses until the document's jobs are idle.
_IN_FLIGHT_JOB_STATUSES = ("queued", "running")

#: The figure-recovery predicate (``_FIGURE_VISUAL`` OR ``_FIGURE_SPAN_EXISTS``) — the one apply_quarantine's
#: keeping-figures hide skips and its twin flips (same fragments, so the dry run reads what the act writes).
_FIGURE_RECOVERY = "(" + _FIGURE_VISUAL + " OR " + _FIGURE_SPAN_EXISTS + ")"

#: The accepted rows the act re-holds: the exact-bounds 'degraded' rows the selected meta entries list (region_id is the
#: pkey; doc_id + bounds + status are re-asserted so a stale entry can never move another row).
_RU_ROWS_SQL = text(
    "SELECT region_id, quarantine_code FROM km.doc_regions"
    " WHERE doc_id = :doc_id AND region_id = ANY(CAST(:ids AS uuid[])) AND status = 'degraded'"
    "   AND page_start = :ps AND page_end = :pe ORDER BY quarantine_code, region_id"
)
_RU_ROWS_LOCKED_SQL = text(
    "SELECT region_id, quarantine_code FROM km.doc_regions"
    " WHERE doc_id = :doc_id AND region_id = ANY(CAST(:ids AS uuid[])) AND status = 'degraded'"
    "   AND page_start = :ps AND page_end = :pe ORDER BY quarantine_code, region_id FOR UPDATE"
)
#: In-flight jobs of the document, per stage (jobs_doc_idx).
_RU_JOBS_SQL = text(
    "SELECT stage, count(*) FROM km.jobs WHERE doc_id = :doc_id AND status = ANY(CAST(:st AS text[]))"
    " GROUP BY stage ORDER BY stage"
)
#: The range's chunk state (chunks_doc_idx), read before and after the re-hide.
_RU_RANGE_STATE_SQL = text(
    "SELECT c.seq, c.retrievable, c.extract_eligible FROM km.chunks c WHERE c.doc_id = :doc_id AND"
    + _IN_RANGE
    + " ORDER BY c.seq"
)
#: Dry run: the chunks the re-hide would clear — every retrievable chunk of the range under a non-exempt code, every
#: retrievable non-figure chunk under an exempt one (apply_quarantine's two hides over the same bounds).
_RU_HIDE_PREVIEW_SQL = text(
    "SELECT c.seq FROM km.chunks c WHERE c.doc_id = :doc_id AND"
    + _IN_RANGE
    + " AND c.retrievable AND NOT c.graphic_dropped AND (CAST(:hide_all AS boolean) OR NOT "
    + _FIGURE_RECOVERY
    + ") ORDER BY c.seq"
)
#: Dry run: the figure chunks the exempt twin would make searchable-only again.
_RU_CLEAR_PREVIEW_SQL = text(
    "SELECT c.seq FROM km.chunks c WHERE c.doc_id = :doc_id AND"
    + _IN_RANGE
    + " AND c.extract_eligible AND NOT c.graphic_dropped AND "
    + _FIGURE_RECOVERY
    + " ORDER BY c.seq"
)
#: The chunks of the range carrying claim-layer state (a claim, a staged extraction or a relation) — the teardown's
#: input (claims_chunk_idx, chunk_extractions_pkey, relations_chunk_idx). A chunk with none needs no teardown and
#: writes no reextract.* audit row.
_RU_TEARDOWN_SQL = text(
    "SELECT c.chunk_id, c.seq FROM km.chunks c WHERE c.doc_id = :doc_id AND"
    + _IN_RANGE
    + " AND (EXISTS (SELECT 1 FROM km.claims k WHERE k.chunk_id = c.chunk_id)"
    "   OR EXISTS (SELECT 1 FROM km.chunk_extractions ce WHERE ce.chunk_id = c.chunk_id)"
    "   OR EXISTS (SELECT 1 FROM km.relations r WHERE r.chunk_id = c.chunk_id))"
    " ORDER BY c.seq"
)
#: The tagged run's EXTRACT_TRUNCATED rows of the range: the same predicate the tagged run's own writer deletes on
#: every run (``extract._write_region_truncated_regions``: degraded, wholly inside [a,b]). They describe the
#: extraction of claims this act tears down; left behind, km status would count a "claims KEPT" region whose claims
#: are gone.
_RU_TRUNCATED_SQL = text(
    "SELECT region_id, page_start, page_end FROM km.doc_regions WHERE doc_id = :doc_id AND status = 'degraded'"
    " AND quarantine_code = :code AND page_start >= :ps AND page_end <= :pe"
    " AND region_id <> ALL(CAST(:ids AS uuid[])) ORDER BY page_start, page_end, region_id"
)
_RU_META_SET_SQL = text(
    "UPDATE km.documents SET meta = jsonb_set(meta, ARRAY[CAST(:k AS text)], CAST(:v AS jsonb))"
    " WHERE doc_id = :doc_id"
)
_RU_META_DROP_SQL = text(
    "UPDATE km.documents SET meta = meta - CAST(:k AS text) WHERE doc_id = :doc_id"
)


class RegionUnacceptRefused(ValueError):
    """The undo's precondition table refused (the preview's ``refusal`` text)."""


def _accept_entries(meta: object) -> list[dict]:
    raw = meta.get(REGION_ACCEPT_META_KEY) if isinstance(meta, dict) else None
    return [e for e in raw if isinstance(e, dict)] if isinstance(raw, list) else []


def _truncated_rows(conn: Connection, params: dict) -> list:
    # Lazy: km.claims.extract imports this module at load time.
    from km.claims.extract import TRUNCATED_REGION_CODE

    return list(conn.execute(_RU_TRUNCATED_SQL, {**params, "code": TRUNCATED_REGION_CODE}).all())


def region_unaccept_preview(
    conn: Connection, doc_id: uuid.UUID, page_start: int, page_end: int, *, lock: bool = False
) -> dict:
    """Read-only precondition + effect report for ``km ingest region-unaccept`` (OI-642).

    SELECTION: the ``documents.meta.region_accept`` entries whose ``pages`` are EXACTLY ``[a, b]`` (every such entry —
    the accept's D2 reading: two accepts of the same bounds are undone together) and the 'degraded' rows they list. A
    'degraded' row no accept lists (force-accept, EXTRACT_TRUNCATED) is never selected. ``found`` False = unknown
    document (the caller's usage error); ``refusal`` None = the act may proceed. ``lock=True`` (the act) takes the
    document row and the selected region rows FOR UPDATE, as :func:`region_accept_preview` does. Every read is
    index-backed (documents_pkey, doc_regions_pkey, jobs_doc_idx, chunks_doc_idx, claims_chunk_idx)."""
    _check_bounds(page_start, page_end)
    doc = (
        conn.execute(_RA_DOC_LOCKED_SQL if lock else _RA_DOC_SQL, {"doc_id": doc_id})
        .mappings()
        .first()
    )
    if doc is None:
        return {"found": False, "refusal": f"no document {doc_id}"}
    status = doc["status"]
    pages = [page_start, page_end]
    entries = _accept_entries(doc["meta"])
    selected = [e for e in entries if e.get("pages") == pages]
    listed = sorted({str(i) for e in selected for i in (e.get("region_ids") or ())})
    params = {"doc_id": doc_id, "ps": page_start, "pe": page_end, "ids": listed}
    rows = (
        conn.execute(_RU_ROWS_LOCKED_SQL if lock else _RU_ROWS_SQL, params).all() if listed else []
    )
    ids = [str(r[0]) for r in rows]
    codes = [r[1] for r in rows]
    out: dict = {
        "found": True,
        "filename": doc["filename"],
        "status": status,
        "pages": pages,
        "region_ids": ids,
        "codes": codes,
        "accept_audit_ids": [e.get("audit_id") for e in selected],
        "refusal": None,
    }
    if status not in _REGION_ACCEPT_STATUSES:
        hint = {
            "quarantined": " A doc-scope quarantine stands and already hides every page.",
            "rejected": " A human rejection stands.",
            "processing": " The pipeline is in flight; un-accept once the document is active.",
            "intake": " The pipeline is in flight; un-accept once the document is active.",
        }.get(status, "")
        out["refusal"] = (
            f"document status is {status!r}; region-unaccept applies to an active or degraded document.{hint}"
        )
        return out
    if not selected:
        accepted = sorted(
            {
                (e["pages"][0], e["pages"][1])
                for e in entries
                if isinstance(e.get("pages"), list) and len(e["pages"]) == 2
            }
        )
        shown = ", ".join(f"{a}-{b}" for a, b in accepted) or "none"
        out["refusal"] = (
            f"no region-accept with EXACTLY pages {page_start}-{page_end} on this document (accepted: {shown})."
        )
        return out
    if not listed:
        # Review r1 NIT-3: not a shape region_accept writes; without this the rows check below passes vacuously.
        out["refusal"] = (
            f"the region-accept entry for pages {page_start}-{page_end} lists no region; nothing to re-hold"
            " (inspect documents.meta.region_accept)."
        )
        return out
    if sorted(ids) != listed:
        gone = sorted(set(listed) - set(ids))
        out["refusal"] = (
            f"the accept entry lists region(s) {gone} that are no longer 'degraded' with bounds"
            f" {page_start}-{page_end}; nothing is un-accepted (inspect km.doc_regions)."
        )
        return out
    in_flight = {
        r[0]: int(r[1])
        for r in conn.execute(_RU_JOBS_SQL, {"doc_id": doc_id, "st": list(_IN_FLIGHT_JOB_STATUSES)})
    }
    out["jobs_in_flight"] = sum(in_flight.values())
    if in_flight:
        shown = ", ".join(f"{s}={n}" for s, n in sorted(in_flight.items()))
        out["refusal"] = (
            f"the pipeline is in flight for this document ({shown} queued/running); un-accept once its jobs are"
            " idle (the accept's own re-extract mints into the range)."
        )
        return out
    hide_all = any(c not in FIGURE_RECOVERY_EXEMPT_CODES for c in codes)
    out["would_hide"] = [
        r[0] for r in conn.execute(_RU_HIDE_PREVIEW_SQL, {**params, "hide_all": hide_all})
    ]
    out["would_clear"] = (
        [r[0] for r in conn.execute(_RU_CLEAR_PREVIEW_SQL, params)]
        if any(c in FIGURE_RECOVERY_EXEMPT_CODES for c in codes)
        else []
    )
    td_ids = [r[0] for r in conn.execute(_RU_TEARDOWN_SQL, params)]
    out["teardown_chunks"] = len(td_ids)
    out["claims"] = (
        int(conn.execute(_RA_CLAIMS_ON_SQL, {"ids": td_ids}).scalar_one()) if td_ids else 0
    )
    out["regen_entities"] = int(conn.execute(_RA_REGION_ENTITY_COUNT_SQL, params).scalar_one())
    out["truncated_rows"] = len(_truncated_rows(conn, params))
    return out


def region_unaccept(
    conn: Connection,
    doc_id: uuid.UUID,
    page_start: int,
    page_end: int,
    actor: str,
    *,
    reason: str,
    via: str,
) -> dict:
    """OI-642 ``km ingest region-unaccept --apply`` — in the CALLER's transaction (never commits). Order fixed:

    U0 a blank ``reason`` refuses; lock + re-check (:func:`region_unaccept_preview` ``lock=True``; a refusal raises
    :class:`RegionUnacceptRefused`); U1 the range's claim layer torn down (``reextract.teardown_chunks``: the re-extract
    teardown body, no re-extract — its entity locks precede its first write, M31; with its re-ingest-in-place steps, the
    pages of BOTH ends of every relation it deletes are queued, OI-1217's site of this act); U2 the selected rows ->
    'quarantined'; U3 the re-hide THROUGH :func:`apply_quarantine` once per code (its region branch's dedupe finds the
    row U2 restored, so it inserts no row and writes no 'quarantine' audit row — what runs is its own hide and, for an
    exempt code, its searchable-only twin + rollup merge); U4 the tagged run's EXTRACT_TRUNCATED rows inside [a,b]
    removed; U5 the selected ``documents.meta.region_accept`` entries removed (the key removed when empty) and the
    tagged run's per-accept records (``extract_gate_region_accept`` / ``extract_grounding_region_accept`` entries of
    those audit ids); U6 ONE ``region_unaccept`` audit row (everything removed is listed in it); U7 contradiction
    requeued for the entities that lost claims (force_accept's mirror). The document's status is untouched."""
    from km.claims.extract import REGION_GATE_META_KEY, REGION_GROUNDING_META_KEY
    from km.claims.reextract import teardown_chunks

    if not isinstance(reason, str) or not reason.strip():
        raise RegionUnacceptRefused(
            "a --reason is required: an override without one is unreviewable."
        )
    pre = region_unaccept_preview(conn, doc_id, page_start, page_end, lock=True)
    if not pre["found"] or pre["refusal"]:
        raise RegionUnacceptRefused(pre["refusal"])
    pages = [page_start, page_end]
    params = {"doc_id": doc_id, "ps": page_start, "pe": page_end, "ids": pre["region_ids"]}
    before = {r[0]: (r[1], r[2]) for r in conn.execute(_RU_RANGE_STATE_SQL, params)}
    # U1
    td_ids = [r[0] for r in conn.execute(_RU_TEARDOWN_SQL, params)]
    td = teardown_chunks(conn, doc_id, td_ids, actor=actor, via=REGION_UNACCEPT_ACTION)
    # U2
    conn.execute(
        text(
            "UPDATE km.doc_regions SET status = 'quarantined'"
            " WHERE region_id = ANY(CAST(:ids AS uuid[])) AND status = 'degraded'"
        ),
        {"ids": pre["region_ids"]},
    )
    # U3 — apply_quarantine's own hide (+ twin), one call per distinct code of the re-held rows
    for code in sorted(set(pre["codes"])):
        apply_quarantine(
            conn,
            doc_id,
            GateOutcome(
                passed=False,
                code=code,
                pages=(page_start, page_end),
                detail={"via": REGION_UNACCEPT_ACTION},
            ),
        )
    after = {r[0]: (r[1], r[2]) for r in conn.execute(_RU_RANGE_STATE_SQL, params)}
    hidden = sorted(s for s, (r, _e) in before.items() if r and s in after and not after[s][0])
    cleared = sorted(s for s, (_r, e) in before.items() if e and s in after and not after[s][1])
    # U4
    trunc = _truncated_rows(conn, params)
    if trunc:
        conn.execute(
            text("DELETE FROM km.doc_regions WHERE region_id = ANY(CAST(:t AS uuid[]))"),
            {"t": [str(r[0]) for r in trunc]},
        )
    # U5
    meta = conn.execute(_RA_DOC_SQL, {"doc_id": doc_id}).mappings().one()["meta"]
    meta = meta if isinstance(meta, dict) else {}
    keep = [e for e in _accept_entries(meta) if e.get("pages") != pages]
    if keep:
        conn.execute(
            _RU_META_SET_SQL, {"doc_id": doc_id, "k": REGION_ACCEPT_META_KEY, "v": json.dumps(keep)}
        )
    else:
        conn.execute(_RU_META_DROP_SQL, {"doc_id": doc_id, "k": REGION_ACCEPT_META_KEY})
    audit_keys = {str(a) for a in pre["accept_audit_ids"]}
    records_removed: dict[str, list[str]] = {}
    for key in (REGION_GATE_META_KEY, REGION_GROUNDING_META_KEY):
        cur = meta.get(key)
        if not isinstance(cur, dict):
            continue
        gone = sorted(k for k in cur if k in audit_keys)
        if not gone:
            continue
        records_removed[key] = gone
        rest = {k: v for k, v in cur.items() if k not in audit_keys}
        if rest:
            conn.execute(_RU_META_SET_SQL, {"doc_id": doc_id, "k": key, "v": json.dumps(rest)})
        else:
            conn.execute(_RU_META_DROP_SQL, {"doc_id": doc_id, "k": key})
    # U6 — the act's ONE audit row
    entities = list(td["entities"])
    summary = {
        "region_ids": pre["region_ids"],
        "codes": pre["codes"],
        "accept_audit_ids": pre["accept_audit_ids"],
        "chunks_hidden": hidden,
        "extract_eligible_cleared": cleared,
        "teardown_chunks": td["chunks"],
        "claims_deleted": td["claims_deleted"],
        "relations_deleted": td["relations_deleted"],
        "pointers_orphaned": td["pointers_orphaned"],
        "truncated_rows_removed": [[r[1], r[2]] for r in trunc],
        "region_records_removed": records_removed,
    }
    audit_id = _audit(
        conn,
        actor,
        REGION_UNACCEPT_ACTION,
        {
            "doc_id": doc_id,
            "pages": pages,
            "reason": reason,
            "via": via,
            "prior_doc_status": pre["status"],
            **summary,
            "contradict_entities": len(entities),
            # OI-1217: the regen set is the entities that lost a fact AND both ends of every deleted relation
            **_regen_ref(td["regen_targets"], td["regen_jobs"]),
        },
    )
    # U7 — the removed poles leave the contradiction join (force_accept's batching)
    contradict_jobs = 0
    for i in range(0, len(entities), 500):
        enqueue(
            conn,
            "contradict",
            doc_id=None,
            payload={"entity_ids": entities[i : i + 500], "rerun": audit_id},
        )
        contradict_jobs += 1
    return {
        "doc_id": str(doc_id),
        "prior_status": pre["status"],
        **summary,
        "regen_entities": td["regen_targets"],
        "regen_jobs": td["regen_jobs"],
        "contradict_jobs": contradict_jobs,
        "audit_id": audit_id,
    }
