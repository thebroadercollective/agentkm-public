"""regen_pages stage — entity/topic page projection (Wave 5 Task 8, Design §6).

The ``regen_pages`` stage is a non-chained, entity/topic-scoped recompute pass (modelled on
``advisory_sweep``): given a payload it reprojects ONE page from the current claim store and
rewrites its ``page_revisions`` row iff the entity's ``claim_set_hash`` changed, under the M31
per-entity advisory lock, in ONE transaction. The work is split so NO LLM call runs inside the
commit txn (Global constraint 8 / BLOCKER 1):

  prepare()  -> km.synth.revision.prepare_regen  (read + LLM/embed only, no writes)
  commit()   -> km.synth.revision.commit_regen   (M31 advisory lock + pure DB writes, one txn)

Payload: ``{"kind":"entity","entity_id":"..."}`` | ``{"kind":"topic","topic_slug":"..."}``
plus an optional ``"rerun"`` nonce (Global 9) and an optional ``"force": true`` (a FORCED
re-render at an unchanged freshness key — :func:`enqueue_forced_regen`, ``km pages rerender``;
anything but a literal JSON ``true`` is not a force). The lock entity is the entity itself for an
entity page, or the concept entity backing the slug for a topic page (``prepare_regen`` fills
``RegenDraft.lock_entity_id``). A page that no longer projects (entity gone/merged, or a
concept with no topic material) raises ``PageInputMissing`` in prepare -> the job no-ops to
``done`` (``reason_code='page_input_missing'``). OI-112: commit ALSO machine-closes that page's
open ``page_diff`` items on this path — no future regen can heal an unprojectable target and
``publish_page_diff`` 422s a lint item, so they would otherwise stay open forever.

TRIGGER (``enqueue_regen_pages``): after a ``resolve`` / ``contradict`` batch changes an
entity set E's claim store, enqueue an entity regen job for every entity in E AND a topic
regen job for every CONCEPT (reference-plane) entity in E (M12 dual pages; BLOCKER 3 — topic
pages must run live). Jobs carry NULL ``doc_id`` (they are entity-scoped, not doc-scoped) and
dedup via the M15 COALESCE/NULLS-NOT-DISTINCT index; the ``rerun`` nonce (now a sequence,
``km.regen_rerun_seq`` — OI-74/migration 0017) keeps a genuinely new batch from being
suppressed by a prior completed job's row, while ``claim_set_hash`` makes the redundant regens
cheap (M31).

OI-74 coalescing: before inserting, ``enqueue_regen_pages`` reads the set of ``(target, kind)``
pairs that already have a ``status='queued'`` regen job (via ``jobs_regen_queued_target_idx``)
and skips those targets. A queued job has not run yet; when it runs it reprojects the CURRENT
claim store, and the caller's writes commit atomically just before this enqueue — so one queued
job legitimately covers every pending dirty for that target. Coalescing is against ``queued``
ONLY (never ``running``/``done``): a running/done job may already have taken its ``prepare``
snapshot, so it cannot be trusted to cover a later dirty. The old scheme minted a FRESH nonce
per batch, defeating ``jobs_dedupe_uniq`` entirely (the 3.04× job-per-target headline); the
sequence nonce keeps done-row suppression working (M34: done rows are never pruned) while the
queued-target read collapses the in-flight duplicates.
"""

from __future__ import annotations

import logging
import threading
import uuid
from dataclasses import replace
from typing import TYPE_CHECKING

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from km.orchestrator.core import Job, StageContext, StageResult, enqueue
from km.orchestrator.registry import register
from km.orchestrator.stop import stop_requested
from km.removal import describe
from km.synth.project import page_levers, page_subject, slugify
from km.synth.revision import (
    PageInputMissing,
    auto_resolve_page_diffs,
    commit_regen,
    page_id_for_target,
    prepare_regen,
)
from km.synth.types import RegenDraft, SubjectLocked

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Collection, Iterable

    from sqlalchemy.engine import Connection

log = logging.getLogger(__name__)

#: M31: regen runs in a lower-priority lane than the per-doc chain (NextJob default = 5), so a
#: page recompute never starves live ingest/claim work.
_REGEN_PRIORITY = 8

#: OI-74: an explicit sentinel prepare() returns when the target no longer projects
#: (PageInputMissing — entity gone/merged, concept slug with no topic material). commit() turns
#: it into a LABELLED ``page_input_missing`` outcome instead of the old bare StageResult() whose
#: NULL reason_code was indistinguishable from "no outcome recorded" (283 such jobs in live km).
_NO_TARGET = object()

#: The CONCEPT (reference-plane) entities in an entity set E — each gets a topic regen job.
_CONCEPT_ENTITIES_SQL = text(
    "SELECT entity_id, canonical_name FROM km.entities"
    " WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
    "   AND entity_class = 'reference' AND status <> 'merged' AND merged_into IS NULL"
)

#: A per-batch rerun nonce from the O(1) sequence ``km.regen_rerun_seq`` (OI-74/migration 0017).
#: Replaces a MAX-scan over km.jobs that seq-scanned inside every resolve/contradict stage txn
#: (6.06 ms/18.5k rows, O(N)) and silently reset to 1 on row deletion. ``nextval`` is O(1),
#: monotonic, survives deletion, and — being a sequence, not a constraint — cannot abort a stage
#: transaction. Rollback gaps are irrelevant for a nonce.
_NEXT_NONCE_SQL = text("SELECT nextval('km.regen_rerun_seq')")

#: OI-74 coalescing lookup: the (target, kind) pairs that already have a status='queued' regen
#: job, restricted to the targets we are about to enqueue. Served by jobs_regen_queued_target_idx
#: (target expression first). ``:targets`` binds as text[] (house style: CAST inside the SQL so
#: SQLAlchemy text() + psycopg3 binds a Python list correctly, mirroring _CONCEPT_ENTITIES_SQL).
#: OI-197 / census R4: RETIRE an unprojectable page. Clearing ``embedding`` removes the row from
#: the page ANN arm (``router._ANN_PAGE_SQL`` selects on the vector) and resetting
#: ``current_rev = 0`` makes it unpublished, so ``GET /pages/{id}`` and every "published" read
#: stop serving it. ``page_revisions`` rows are LEFT INTACT — they are the audited history of a
#: page that really did exist, and invariant 2 (pages are projections) means the projection is
#: retired, not the record of it. Idempotent, and a no-op on an already-retired page (the
#: predicate makes the UPDATE skip rows that are already ``current_rev = 0`` with a NULL
#: embedding, so a repeated ``page_input_missing`` job does not churn the row).
_RETIRE_PAGE_SQL = text(
    "UPDATE km.pages SET embedding = NULL, current_rev = 0"
    " WHERE page_id = :p AND (current_rev <> 0 OR embedding IS NOT NULL)"
)

_QUEUED_TARGETS_SQL = text(
    "SELECT payload ->> 'kind' AS kind,"
    "       COALESCE(payload ->> 'entity_id', payload ->> 'topic_slug') AS target"
    " FROM km.jobs"
    " WHERE stage = 'regen_pages' AND status = 'queued'"
    "   AND COALESCE(payload ->> 'entity_id', payload ->> 'topic_slug')"
    "       = ANY(CAST(:targets AS text[]))"
)


#: OI-1339: how often a page job is turned away, free and before its render is paid for, while another transaction holds
#: its subject. After that it is rendered whatever holds it, from the worker's waiting seat: a subject that commits keep
#: taking must get its page too, and the pages of one long commit must not fill the worker's slots.
MAX_TURN_AWAYS = 5
#: How long the commit of a finished page waits for its subject: from the worker's waiting seat, longer than any link
#: commit measured (212 s); without it only a moment, because every one of these waits holds a pooled connection.
SEATED_WAIT_S = 600
UNSEATED_WAIT_S = 1


class _WaitingSeat:
    """THE one place in a worker process from which a finished page may wait for its subject (OI-1339). A commit that
    waits for a lock holds one of the worker's two connections; with one waiter at most, the other stays free for the
    claims, the lease heartbeats and the other pages. Waited for with NO connection held (prepare's end), else only
    taken when free (an overdue page's prepare, a commit); given back when the job is over, whatever its end (:meth:`RegenPagesHandler.job_over`)."""

    def __init__(self) -> None:
        self._free = threading.Semaphore(1)
        self._job: int | None = None

    def take(self, job_id: int, timeout_s: float = 0.0) -> bool:
        if self._job == job_id:
            return True
        if not self._free.acquire(timeout=timeout_s):
            return False
        self._job = job_id
        return True

    def held_by(self, job_id: int) -> bool:
        return self._job == job_id

    def leave(self, job_id: int) -> None:
        if self._job == job_id:
            self._job = None
            self._free.release()


_SEAT = _WaitingSeat()


def _try_subject(conn: Connection, entity_id) -> bool:
    """The M31 lock of a page's subject, if it is free now."""
    return bool(
        conn.execute(
            text("SELECT pg_try_advisory_xact_lock(hashtext(:e))"), {"e": str(entity_id)}
        ).scalar_one()
    )


def _subject_is_free(entity_id) -> bool:
    """ASKED, never held: a short transaction of its own, over before the answer is used."""
    from km.common.db import get_engine

    with get_engine().connect() as conn:
        return _try_subject(conn, entity_id)


def _take_subject(conn: Connection, entity_id, job_id: int) -> None:
    """The subject's lock for a commit (held to the end of its transaction, so ``commit_regen``'s own request is granted
    at once). A link commit holds the locks of every subject it moves for its whole length: the wait for it is bounded
    (:data:`SEATED_WAIT_S`), and past the bound the job goes back free (:class:`SubjectLocked`)."""
    if _try_subject(conn, entity_id):
        return
    wait_s = SEATED_WAIT_S if _SEAT.take(job_id) else UNSEATED_WAIT_S
    before = conn.execute(text("SELECT current_setting('lock_timeout')")).scalar_one()
    set_timeout = text("SELECT set_config('lock_timeout', :v, true)")
    conn.execute(set_timeout, {"v": f"{wait_s}s"})
    try:
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:e))"), {"e": str(entity_id)})
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) != "55P03":  # lock_not_available
            raise
        raise SubjectLocked(f"the page's subject was held for more than {wait_s} s") from None
    conn.execute(set_timeout, {"v": before})


def retire_page(conn: Connection, page_id) -> bool:
    """RETIRE a page's projection: ``current_rev = 0`` + ``embedding = NULL``. Returns whether a
    row actually changed.

    The ONE writer of the OI-197 retire idiom (:data:`_RETIRE_PAGE_SQL`), shared by the two
    situations in which a live page must stop serving:

    * ``page_input_missing`` — the target is GONE (merged entity, dead topic slug): permanent,
      so that path ALSO machine-closes the page's open ``page_diff`` items;
    * ``retired_no_citable_content`` (OI-245) — the target still exists but its projection went
      EMPTY, e.g. every contributing document was quarantined. This is REVERSIBLE, so that path
      deliberately does NOT close review items: the page republishes on the next enqueue once the
      claim store gives it content again (``commit_regen`` branch 1's ``current_rev`` guard lets
      a retired page fall through to the publish path).

    ``page_revisions`` rows are LEFT INTACT in both cases — invariant 2: the projection is
    retired, not the record of it. Runs in the CALLER's transaction (never commits), so the
    retire and the job-state transition share one commit, as the orchestrator requires.
    Idempotent: the SQL predicate skips an already-retired row.
    """
    return bool(conn.execute(_RETIRE_PAGE_SQL, {"p": page_id}).rowcount)


def end_unprojectable(conn: Connection, page_id) -> None:
    """The ``page_input_missing`` ending of a page whose target may have none (OI-112, OI-197): its open ``page_diff``
    items are machine-closed and it is retired; nothing to do where no page row exists. Shared by the stage's commit and
    by ``commit_regen``'s recheck under the lock (OI-1276). In the caller's transaction."""
    if page_id is None:
        return
    auto_resolve_page_diffs(
        conn,
        page_id,
        rev=None,
        claim_set_hash=None,
        reason="target_not_projectable",
        actor="system:regen",
    )
    if retire_page(conn, page_id):
        log.info("regen_pages: retired unprojectable page %s (OI-197)", page_id)


def enqueue_regen_pages(conn: Connection, entity_ids: Iterable, *, rerun: int | None = None) -> int:
    """Enqueue ``regen_pages`` jobs for a resolve/contradict batch's entity set E.

    One entity job per entity in E, plus one topic job per CONCEPT (reference-plane) entity in
    E (M12 dual pages; BLOCKER 3). All jobs carry NULL ``doc_id`` and a shared ``rerun`` nonce
    (from ``km.regen_rerun_seq`` unless one is supplied) so the M15 index dedups exact repeats
    within the batch while a genuinely new batch is not suppressed by a prior COMPLETED job.

    OI-74 coalescing: before inserting, read the set of ``(target, kind)`` pairs that already
    have a ``status='queued'`` regen job (``jobs_regen_queued_target_idx``) and skip those
    targets. A queued job has not run yet; when it runs it reprojects the CURRENT claim store,
    and the caller's writes commit atomically just before this enqueue — so one queued job
    legitimately covers every pending dirty for that target. Coalescing is against ``queued``
    ONLY. Under READ COMMITTED two CONCURRENT stage transactions dirtying the same target cannot
    see each other's uncommitted queued rows and will both insert; correctness is unaffected
    (both jobs re-project the current store) but dedup is best-effort under concurrency.

    Returns the number of jobs actually inserted (coalescing + ON CONFLICT DO NOTHING both drop
    duplicates).

    Called ONLY from in-transaction claim/page-store writers and from admin/offline tools that
    hold their own transaction — INSIDE the caller's transaction, AFTER its existing writes
    (never altering their semantics). The call-site set, kept current (D-IMPL-177 recorded it as
    owed hygiene; the OI-181 tool and the OI-245 quarantine paths were missing):

    * ``resolve._commit`` / ``contradict._apply`` — the resolve/contradict batch triggers;
    * ``reextract.reextract`` / ``reextract.teardown_doc_claims`` — entities that LOST claims when
      a chunk/doc's claim layer is torn down, so a stale page can't keep citing deleted ids;
    * ``revision.commit_regen``'s stale-prepare skip path — requeue a fresh regen when the page
      moved on under the lock;
    * ``km.ingest.quarantine.apply_quarantine`` (doc AND region scope) and ``force_accept``
      (OI-245) — the quarantined document's claims must leave, and on un-quarantine re-enter, the
      STORED page projection, not just retrieval (FR-I12);
    * ``km.claims.designator_split.apply_entity`` (OI-604) — the parent AND every new member
      entity of a designator split, with the split's audit id as the nonce;
    * :func:`enqueue_regen_pages_when_producer_off` (OI-1138) — the acts that refresh pages only
      through the contradict job they queue, ONLY while the tension producer is off (with it on,
      that job's ``_apply`` queues the regen): ``km.claims.attribute_merge.merge_attributes`` /
      ``unmerge_attributes`` (the affected entities; lane s147-pagefresh), ``km.claims.merge.
      merge_entities`` (the WINNER plus the other endpoints of the loser's relations it re-points
      or drops; lane s147-pagefresh2 F-1 / L-3; ``designator_split.rejoin_designator_family`` and
      ``format_twin_repair.apply`` reach it through ``merge_entities``) and the ``relate`` stage's
      commit (the document's touched entities, its contradict payload; lane s147-pagefresh2 L-4);
      ``km.claims.merge.unmerge_entities`` (the merge's neighbours from the reversal record; lane
      s147-relfresh R-2); and the acts that flip ``claims.advisory`` or supersede a claim, each
      over the entities of the contradict jobs it queues (lane s147-relfresh R-3):
      ``km.claims.advisory_sweep`` (the stratum flip), ``km.claims.ocr_confidence._cascade``
      (apply and revert), ``km.claims.figure_text.recover_document``,
      ``km.claims.judge_rescue.advisory_document`` and ``km.api.review._effect_supersession``;
    * ``km.claims.merge.merge_entities`` — the loser (its page retired, OI-197) in either lever
      state; ``unmerge_entities`` queues both pages in either state;
    * ``km.claims.contradict._producer_off_noop`` (OI-1138 F-2, lane s147-pagefresh2) — the
      payload's ``entity_ids`` of a contradict job drained while the producer is off (a job queued
      while it was on: the producer-flip race); never reached with the producer on;
    * the ``cluster`` stage's attribute-scoped re-key (OI-1138 F3) — every entity whose claims
      changed cluster under a new tolerance;
    * ``eval/tools/oi181_reenqueue_lint_blocked.py`` and
      ``scripts/reenqueue_floored_provisional_pages.py`` — the OI-181 healing-campaign and
      provisional-floor rollback drivers.

    Every call site holds the caller's txn, so the enqueue commits atomically with the writes
    that motivated it.
    """
    ids = sorted({str(e) for e in entity_ids})
    if not ids:
        return 0

    # Build the full (kind, target, payload) target list FIRST — one entity target per id, one
    # topic target per concept (reference-plane) entity with a non-empty slug — so the coalescing
    # read can be a single query over every target this batch would enqueue.
    targets: list[tuple[str, str, dict]] = [
        ("entity", eid, {"kind": "entity", "entity_id": eid}) for eid in ids
    ]
    for row in conn.execute(_CONCEPT_ENTITIES_SQL, {"ids": ids}).mappings():
        slug = slugify(row["canonical_name"])
        if not slug:
            continue
        targets.append(("topic", slug, {"kind": "topic", "topic_slug": slug}))

    # Coalesce: skip any (kind, target) that already has a status='queued' regen job.
    target_values = sorted({t for _, t, _ in targets})
    already: set[tuple[str, str]] = set()
    if target_values:
        for row in conn.execute(_QUEUED_TARGETS_SQL, {"targets": target_values}).mappings():
            already.add((row["kind"], row["target"]))

    nonce = rerun if rerun is not None else conn.execute(_NEXT_NONCE_SQL).scalar_one()
    inserted = 0
    for kind, target, payload in targets:
        if (kind, target) in already:
            continue
        if enqueue(
            conn,
            "regen_pages",
            doc_id=None,
            payload={**payload, "rerun": nonce},
            priority=_REGEN_PRIORITY,
        ):
            inserted += 1

    return inserted


def enqueue_topic_regen(
    conn: Connection, topic_slugs: Iterable[str], *, rerun: int | None = None
) -> int:
    """Enqueue a TOPIC ``regen_pages`` job per slug, coalesced against the queued ones as :func:`enqueue_regen_pages` is
    (K3 lane L6: a withdrawn topic page's rebuild, km.synth.removal; the page is addressed by its slug, which needs no
    plane-wide scan for its concept). A slug whose concept is gone ends ``page_input_missing``, as today. Returns the
    number of jobs inserted. CORPUS plane: the personal plane queues through km.removal.rules_personal.enqueue_regen,
    which coalesces within the store."""
    slugs = sorted({s for s in topic_slugs if s})
    if not slugs:
        return 0
    already = {
        row["target"]
        for row in conn.execute(_QUEUED_TARGETS_SQL, {"targets": slugs}).mappings()
        if row["kind"] == "topic"
    }
    nonce = rerun if rerun is not None else conn.execute(_NEXT_NONCE_SQL).scalar_one()
    inserted = 0
    for slug in slugs:
        if slug in already:
            continue
        if enqueue(
            conn,
            "regen_pages",
            doc_id=None,
            payload={"kind": "topic", "topic_slug": slug, "rerun": nonce},
            priority=_REGEN_PRIORITY,
        ):
            inserted += 1
    return inserted


def enqueue_regen_pages_when_producer_off(conn: Connection, entity_ids: Collection) -> int:
    """OI-1138: queue the page regen of ``entity_ids`` when the tension producer is OFF, and do nothing when it is
    ON. Returns the regen jobs inserted. Callers: ``attribute_merge.merge_attributes`` / ``unmerge_attributes`` (the
    affected entities; lane s147-pagefresh, review M-1), ``merge.merge_entities`` (the winner and the other endpoints
    of the loser's relations; lane s147-pagefresh2 F-1 / L-3), ``relate.RelateHandler.commit`` (the document's
    touched entities; L-4), ``merge.unmerge_entities`` (the merge's neighbours; lane s147-relfresh R-2) and the
    advisory-flip and supersession acts (the entities of the contradict jobs they queue; lane s147-relfresh R-3:
    ``advisory_sweep``, ``ocr_confidence._cascade``, ``figure_text.recover_document``,
    ``judge_rescue.advisory_document``, ``api.review._effect_supersession``). ``km.claims.merge`` re-exports it as
    ``_regen_when_producer_off`` (its earlier name).

    Each caller refreshes pages only through the contradict job it queues, so while the producer is off its pages
    stay stale: an attribute merge / unmerge re-keys clusters under unchanged claim ids, so a page keeps its
    freshness key while citing a tombstoned cluster (only a regen reaches ``prepare_regen``'s stale-citation guard);
    an entity merge moves the loser's claims onto the winner (content lag) and drops or re-points the loser's
    relations, so a neighbour's page cites a deleted ``[[rel:]]`` or names the retired loser; relate adds the
    document's relations after resolve's regen may already have run. With the producer ON that regen comes from the
    contradict job the act enqueues (``contradict._apply`` runs after the write and ends with
    ``enqueue_regen_pages`` over the payload plus one hop); queueing another here would add a second regen whose
    render can precede the contradict pass. With the producer OFF, or on a personal store (the plane guard C-0,
    R-147-287: ``tension_levers.contradict_runs``), ``km.orchestrator.core.enqueue`` refuses the contradict job, so
    nothing else queues the regen. Same lever reader as that refusal (the process-cached km.toml,
    no cfg), so exactly one path is live in either state; with it ON this returns before any statement. The regen
    ``rerun`` nonce comes from ``km.regen_rerun_seq`` (never an audit id, whose number space could collide with an
    earlier regen nonce for the same target and be deduplicated)."""
    # lazy import: the lever reader keeps this module's import surface as it was
    from km.common import tension_levers

    if not entity_ids or tension_levers.contradict_runs():
        return 0
    return enqueue_regen_pages(conn, entity_ids)


def forced_regen_targets(conn: Connection, entity_ids: Iterable) -> list[dict]:
    """The DISTINCT regen targets of ``entity_ids``: one entity target per id, and one topic target per distinct slug
    of the concept (reference-plane) entities among them — the targets of :func:`enqueue_regen_pages`. Distinct on
    purpose: two concept entities whose names slugify alike name ONE topic page, and two identical payloads under
    one nonce would make the second insert a dedupe (which :func:`enqueue_forced_regen` refuses). Reads only."""
    ids = sorted({str(e) for e in entity_ids})
    if not ids:
        return []
    slugs = {
        slugify(row["canonical_name"])
        for row in conn.execute(_CONCEPT_ENTITIES_SQL, {"ids": ids}).mappings()
    }
    return [{"kind": "entity", "entity_id": eid} for eid in ids] + [
        {"kind": "topic", "topic_slug": slug} for slug in sorted(slugs) if slug
    ]


def enqueue_forced_regen(conn: Connection, entity_ids: Iterable) -> int:
    """Enqueue FORCED ``regen_pages`` jobs for ``entity_ids``: an entity job per entity, plus a topic job per
    concept (reference-plane) entity with a slug — the same targets as :func:`enqueue_regen_pages`.

    FOR A CHANGE THE PAGE RENDERS BUT ITS FRESHNESS KEY DOES NOT CARRY (lane s143-trustrule, review D2 (b)): a
    claim's ``advisory`` flag is written into the stored markdown (the properties-table marker) and handed to the
    overview model, while the key was the claim-id set + relation tokens, so after an ``advisory_sweep`` an
    ordinary regen read ``skipped_unchanged`` and the stored marker stayed stale. Since OI-1090 the key carries the
    advisory rows (:func:`km.synth.types.advisory_tokens`); a forced job is still the remedy for a revision rendered
    under the pre-OI-1090 key whose flags have all cleared (that key equals today's). A forced job renders anyway
    and then takes the normal lint / diff-gate / publish path. It is a REGENERATION from the claim store
    (INV.02) — stored markdown is never edited in place.

    NOT coalesced against queued jobs: a queued UNFORCED job for the same target would skip and cover nothing.
    Every job carries a fresh ``km.regen_rerun_seq`` nonce, and EVERY enqueue must really insert: a job
    deduplicated against an existing row would be a silent no-op, so it RAISES (the caller's transaction rolls
    back). Returns the number of jobs enqueued. Each rendered page costs one ``km-generate`` and one ``km-embed``
    call — enqueue only while both are served."""
    return _enqueue_forced_targets(conn, forced_regen_targets(conn, entity_ids))


def enqueue_forced_entity_pages(conn: Connection, entity_ids: Iterable) -> int:
    """Force just the entity pages: topic pages have no Written as line."""
    ids = sorted({str(e) for e in entity_ids})
    return _enqueue_forced_targets(conn, [{"kind": "entity", "entity_id": e} for e in ids])


def _enqueue_forced_targets(conn: Connection, targets: list[dict]) -> int:
    if not targets:
        return 0
    nonce = conn.execute(_NEXT_NONCE_SQL).scalar_one()
    for payload in targets:
        if not enqueue(
            conn,
            "regen_pages",
            doc_id=None,
            payload={**payload, "force": True, "rerun": nonce},
            priority=_REGEN_PRIORITY,
        ):
            raise RuntimeError(
                f"forced regen for {payload} was NOT enqueued (deduplicated against an existing job row, "
                f"nonce {nonce}): refusing a silent no-op"
            )
    return len(targets)


@register("regen_pages")
class RegenPagesHandler:
    """Two-phase regen_pages stage (Wave 5 Task 8): prepare_regen -> commit_regen."""

    def prepare(self, job: Job, ctx: StageContext) -> object:
        """:meth:`_draft`, then the subject is asked for once more, with no connection held (OI-1339): a commit must not
        be the place where a page learns that its subject is held, because it waits there on one of the worker's two
        connections. A written page waits for the seat; one that cost no render leaves (:class:`SubjectLocked`)."""
        prep, owned = self._draft(job, ctx)
        if not owned:  # a caller's transaction (a test's fixture): nothing is asked on it
            return prep
        if isinstance(prep, RegenDraft) and prep.markdown:
            self._wait_for_a_seat(job, ctx, prep)
            return prep
        subject = (
            prep.lock_entity_id if isinstance(prep, RegenDraft) else job.payload.get("entity_id")
        )
        if subject is not None and not _SEAT.held_by(job.job_id) and not _subject_is_free(subject):
            if not (job.outage_requeues >= MAX_TURN_AWAYS and _SEAT.take(job.job_id)):
                raise SubjectLocked("the page's subject is held by another transaction")
        return prep

    def _draft(self, job: Job, ctx: StageContext) -> tuple[object, bool]:
        """Read + LLM/embed only (no writes). Returns a RegenDraft, or ``_NO_TARGET`` to no-op; and whether the
        connection it read on was its own.

        A page that no longer projects (entity gone/merged, or a concept slug with no topic
        material) raises ``PageInputMissing`` — swallowed here and mapped to the ``_NO_TARGET``
        sentinel so the job completes ``done`` (rather than burning retries on a permanently-absent
        target) with the LABELLED ``page_input_missing`` reason_code (OI-74).
        """
        from km.common.db import get_engine  # short read connection (prepare phase)

        kind = job.payload["kind"]
        entity_id = job.payload.get("entity_id")
        topic_slug = job.payload.get("topic_slug")
        eid = uuid.UUID(str(entity_id)) if entity_id is not None else None
        # A literal JSON true only: a truthy string ("false") must never force a paid render.
        force = job.payload.get("force") is True

        with get_engine().connect() as conn:
            # OI-239 / D-IMPL-205: a pooled connection arrives with NO transaction open — that
            # is how we know the one prepare_regen's reads autobegin is OURS to end before the
            # km-generate render (≈ 24 min at the 30720 cap vs Postgres'
            # idle_in_transaction_session_timeout of 10 min, which kills the backend and raises
            # IdleInTransactionSessionTimeout at this `with` block's exit). A connection handed
            # in mid-transaction (a caller's, a test fixture's) is never ended here.
            owned_txn = not conn.in_transaction()
            bare: tuple[str, str] | None = None
            released = False

            def _release_read_txn() -> None:
                """The LAST use of ``conn``. OI-1339: the connection itself goes back to the pool, so the pages a worker
                renders side by side hold none while the model works."""
                nonlocal bare, released
                if released:
                    return
                released = True
                # a removal described the subject again: its vector, embedded as a mint's is
                if kind == "entity" and eid:
                    bare = describe.without_vector(conn, eid)
                if owned_txn:
                    if conn.in_transaction():
                        conn.rollback()
                    conn.close()

            try:
                if owned_txn and eid is not None:
                    # Asked before the render is paid for: the commit that holds the subject is about to change it.
                    free = _try_subject(conn, eid)
                    conn.rollback()  # asked, not held: a commit that wants the subject never waits for these reads
                    overdue = job.outage_requeues >= MAX_TURN_AWAYS
                    if not free and not (overdue and _SEAT.take(job.job_id)):
                        raise SubjectLocked("the page's subject is held by another transaction")
                draft = prepare_regen(
                    conn,
                    ctx.llm,
                    ctx.config,
                    kind=kind,
                    entity_id=eid,
                    topic_slug=topic_slug,
                    release_read_txn=_release_read_txn,
                    force=force,
                )
                _release_read_txn()
                if bare is not None:
                    (vector,) = ctx.llm.embed_texts([" — ".join(bare)])
                    draft = replace(draft, description_vector=(bare[1], tuple(vector)))
                return draft, owned_txn
            except PageInputMissing:
                log.info(
                    "regen_pages: target no longer projectable "
                    "(kind=%s entity_id=%s topic_slug=%s); no-op",
                    kind,
                    entity_id,
                    topic_slug,
                )
                return _NO_TARGET, owned_txn

    @staticmethod
    def _wait_for_a_seat(job: Job, ctx: StageContext, draft: RegenDraft) -> None:
        """A page is written and its subject is held: wait HERE, with no connection, for the worker's one waiting seat, so
        that the commit can then wait for the lock itself. The render is never thrown away for the lock."""
        while not _subject_is_free(draft.lock_entity_id):
            if _SEAT.take(job.job_id, timeout_s=1.0):
                return
            if stop_requested():
                return  # run_job hands the job back
            ctx.heartbeat()

    def job_over(self, job: Job) -> None:
        """``run_job``'s last word on a job, whatever its end: the waiting seat is free again."""
        _SEAT.leave(job.job_id)

    def commit(self, conn: Connection, job: Job, ctx: StageContext, prep: object) -> StageResult:
        """Pure DB writes under the M31 lock, in this single txn. Non-chained (no next jobs).

        OI-74: the page-input-missing no-op returns a LABELLED ``page_input_missing`` reason_code
        (``prepare`` returns the ``_NO_TARGET`` sentinel) — previously a bare ``StageResult()``
        with a NULL reason_code, indistinguishable from "no outcome recorded" (283 such jobs in
        live km, the undefined publish-rate denominator). Any other ``prep`` that is not a
        RegenDraft (e.g. a defensive future ``None``) also completes labelled, never NULL.

        OI-112: on the not-projectable path the target no longer projects (merged entity / dead
        topic slug) and no future regen can EVER heal it — ``publish_page_diff`` also 422s a lint
        item — so any open ``page_diff`` on that page is permanently unactionable. Close it here
        (``auto_resolve_page_diffs``, ``reason='target_not_projectable'``, ``system:regen``) so it
        leaves the human review queue. The reason_code stays ``page_input_missing`` (OI-74's
        render-free telemetry label is unchanged); the close is surfaced by its own audited
        ``page_diff.auto_resolve`` row. Zero model cost — ``prepare`` raised before any render.

        OI-197: the page is also RETIRED here (``_RETIRE_PAGE_SQL`` — ``embedding = NULL``,
        ``current_rev = 0``). Closing the review items was only half of it: the census found
        **1,926 pages on merged-away entities still published and still embedded**, i.e. still in
        the page ANN arm and still servable by ``GET /pages/{id}``. Nothing else in the system
        ever clears them, because the ONLY code path that learns a target is gone is this one.
        Retiring is safe precisely where it fires: ``prepare`` raised ``PageInputMissing``, which
        for an entity page means the entity is merged or deleted — a permanent condition, not a
        transient. (The complementary half, enqueuing this job at all, belongs to
        ``km.claims.merge.merge_entities`` — before session 29 a merge never enqueued a regen for
        the loser, so this path was reached ~9 times in a 1.3M-job run; it now enqueues one for
        the loser on every merge, and ``unmerge_entities`` mirrors it to republish.)
        """
        # `not isinstance(prep, RegenDraft)` subsumes the `_NO_TARGET` sentinel and the
        # defensive `None`, and is exactly the docstring's contract: anything that is not a
        # draft completes with a LABELLED reason_code rather than reaching `commit_regen`.
        if prep is _NO_TARGET or not isinstance(prep, RegenDraft):
            kind = job.payload["kind"]
            entity_id = job.payload.get("entity_id")
            topic_slug = job.payload.get("topic_slug")
            eid = uuid.UUID(str(entity_id)) if entity_id is not None else None
            if kind == "entity" and eid is not None:
                # OI-1276: a promotion or an unmerge may have given the subject its page back since prepare, and a
                # newer job may have published it. Asked again under the page's lock; a fresh job then decides.
                _take_subject(conn, eid, job.job_id)
                if page_subject(conn, eid, page_levers(ctx.config).terms) is not None:
                    enqueue_regen_pages(conn, [eid])
                    return StageResult(reason_code="skipped_stale_draft")
            page_id = page_id_for_target(conn, kind=kind, entity_id=eid, topic_slug=topic_slug)
            end_unprojectable(conn, page_id)
            return StageResult(reason_code="page_input_missing")
        _take_subject(conn, prep.lock_entity_id, job.job_id)
        if prep.description_vector is not None and prep.entity_id is not None:
            describe.set_vector(conn, prep.entity_id, *prep.description_vector)
        outcome = commit_regen(conn, ctx.config, prep)
        if outcome.status == "published" and prep.overview_repair is not None:
            return StageResult(reason_code=f"published_{prep.overview_repair}")  # OI-1338
        return StageResult(reason_code=outcome.status)
