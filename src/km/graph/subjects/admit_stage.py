"""The `admit` stage's handler (DESIGN-KG r1.6 1.4; CONTRACT-K3 section 4 THE CHAIN; PLAN-K3 r1 3.2 L2: "the handler of stage
`admit`", L1a's stub handed over at CF-1). Lane L2's body; the registration (km.orchestrator.stages, L1's) never moves.

WHEN IT RUNS. relate queues it, with relate's payload, only while [graph].enabled is on (km.graph.contract.chain); a job
queued before a flip finishes its document's chain whichever way the lever went (only relate reads the lever).

WHAT IT DOES, in ONE commit:
* a HELD newer version (km.ingest.intake.HELD_META_KEY, R-147-74) is skipped: nothing is read or written, the payload is
  passed on unchanged;
* each row the payload names is followed through merged_into to the row that stands for it (a merge made by another
  document's link job between relate and this job moved its mentions there), the rows locked (M31, sorted), and the CODE
  rules of km.graph.subjects.admit run over them (STEP 1; the residue per cell; ledger rows; standing);
* the NEXT stage is `link` (always: admit and link route onward), with the rows as they stand after this commit, holders
  included, less the rows that hold nothing of this document any more (gone, retired, no fact, relation or mention of it).
  An empty list queues nothing;
* THE LISTED-ONLY MENTIONS of the names this commit gave or took a holder go to their only live holder here
  (km.graph.subjects.listed.reconcile_document) where no `link` commit of this document will do it: on a personal store,
  and where no row holds anything of the document any more (OI-1349);
* THE KIN (REVIEW-L2-FOLD F-2; REVIEW-L2-continuation m-5): the R-N1 holders of OTHER documents that share a (language,
  name key) with the rows (their latest ledger row's rule R-N1; at most :data:`KIN_MAX` a job), locked WITH the rows in
  one sorted pass before the first write and read again by admission after them: when R-N1's count by key reaches two
  they are promoted, and each one's document gets a `link` job with it (1.2: a promoted row "then enters the link stage
  like any new entity"). The stage queues only `link`, the next stage, for those documents too.

THE PERSONAL STORE (R-147-80): the code rules run there, the residue never. No model is called on either plane: the
model arm of the residue is not built (km.graph.subjects.admit)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Final

from sqlalchemy import Connection, text

from km.common.db import current_plane
from km.graph.contract.chain import chain_entity_ids, chain_payload, next_stage
from km.graph.contract.levers import graph_levers
from km.graph.contract.vocab import STAGE_ADMIT
from km.graph.subjects.admit import ACTOR, admit_rows
from km.graph.subjects.identity import record_counts
from km.graph.subjects.listed import reconcile_document
from km.ingest.intake import HELD_META_KEY
from km.orchestrator.core import Job, NextJob, StageContext, StageResult
from km.orchestrator.registry import register

__all__ = ["AdmitPrep", "AdmitStage"]

#: the row that stands for each given id (merged_into followed; cycle-safe)
_SURVIVOR_SQL = text(
    "WITH RECURSIVE up(start, entity_id, merged_into, depth) AS ("
    "SELECT e.entity_id, e.entity_id, e.merged_into, 0 FROM km.entities e WHERE e.entity_id = ANY(CAST(:ids AS uuid[]))"
    " UNION ALL SELECT up.start, e.entity_id, e.merged_into, up.depth + 1 FROM up JOIN km.entities e"
    " ON e.entity_id = up.merged_into WHERE up.depth < 64)"
    " SELECT DISTINCT ON (start) start, entity_id FROM up WHERE merged_into IS NULL ORDER BY start, depth DESC"
)
#: of the given rows, those that still hold something of the document and are not retired
_HOLDS_SQL = text(
    "SELECT e.entity_id FROM km.entities e WHERE e.entity_id = ANY(CAST(:ids AS uuid[]))"
    " AND e.standing IS DISTINCT FROM 'retired' AND e.merged_into IS NULL"
    " AND (EXISTS (SELECT 1 FROM km.claims k WHERE k.entity_id = e.entity_id AND k.doc_id = :d)"
    " OR EXISTS (SELECT 1 FROM km.relations r WHERE (r.subj_id = e.entity_id OR r.obj_id = e.entity_id)"
    " AND r.doc_id = :d)"
    " OR EXISTS (SELECT 1 FROM km.entity_mentions m WHERE m.entity_id = e.entity_id AND m.doc_id = :d"
    " AND m.listed_attach_id IS NULL))"
    " ORDER BY e.entity_id"
)
_HELD_SQL = text("SELECT COALESCE(meta ? :k, false) FROM km.documents WHERE doc_id = :d")
#: the KIN of the rows (the module text): live R-N1 holders of other rows that carry one of the rows' (language, name
#: key) pairs on a mention; served by entity_mentions_entity_idx, migration 0090's entity_mentions_bound_lang_key_idx and
#: admission_ledger_entity_idx
_KIN_SQL = text(
    "SELECT DISTINCT h.entity_id FROM km.entity_mentions p JOIN km.entity_mentions m ON m.language = p.language"
    " AND m.name_key = p.name_key AND m.entity_id IS NOT NULL JOIN km.entities h ON h.entity_id = m.entity_id"
    " WHERE p.entity_id = ANY(CAST(:ids AS uuid[])) AND NOT (h.entity_id = ANY(CAST(:ids AS uuid[])))"
    " AND p.listed_attach_id IS NULL AND m.listed_attach_id IS NULL"
    " AND h.standing = 'holder' AND h.merged_into IS NULL AND (SELECT l.rule_id FROM km.admission_ledger l"
    " WHERE l.entity_id = h.entity_id ORDER BY l.ledger_id DESC LIMIT 1) = 'R-N1' ORDER BY h.entity_id LIMIT :n"
)
#: the kin one admit job reads at most (the rest are read by the next job of a document with that key). The read asks
#: for one more, so that a cut window is COUNTED ('kin.truncated', REVIEW-L2F P-4): the window is ordered by id and a
#: kin admission reads and leaves stays in it, so a cut can recur on every job of that key (never silent).
KIN_MAX: Final = 200


@dataclass
class AdmitPrep:
    """The payload's rows; the stage reads everything else in its commit, under the locks."""

    doc_id: uuid.UUID
    entity_ids: tuple[uuid.UUID, ...] = ()
    counts: dict[str, int] = field(default_factory=dict)


@register(STAGE_ADMIT)
class AdmitStage:
    """Admission, STEP 1 (code). No model call."""

    def prepare(self, job: Job, ctx: StageContext) -> AdmitPrep:
        if job.doc_id is None:
            raise ValueError(f"admit job {job.job_id} has no doc_id")
        return AdmitPrep(job.doc_id, chain_entity_ids(job.payload))

    def commit(self, conn: Connection, job: Job, ctx: StageContext, prep: AdmitPrep) -> StageResult:
        payload_ids = prep.entity_ids
        if conn.execute(_HELD_SQL, {"k": HELD_META_KEY, "d": prep.doc_id}).scalar():
            return _onward(prep.doc_id, payload_ids)
        levers = graph_levers(ctx.config.toml)
        survivors, kin = _survivors(conn, payload_ids)
        truncated = len(kin) > KIN_MAX  # REVIEW-L2F P-4: the cut is counted, never silent
        kin = kin[:KIN_MAX]
        done = admit_rows(
            conn,
            levers,
            survivors,
            personal=current_plane() == "personal",
            cfg=ctx.config.toml,
            kin=kin,
        )
        if truncated:
            done.counts["kin.truncated"] += 1
        record_counts(conn, prep.doc_id, "admit", {"rows": len(survivors), **done.counts})
        held = conn.execute(_HOLDS_SQL, {"ids": [str(i) for i in survivors], "d": prep.doc_id})
        result = _onward(prep.doc_id, list(held.scalars()))
        if done.kin_promoted:
            from km.graph.subjects.promote import link_jobs_of

            for doc, rows in link_jobs_of(conn, done.kin_promoted, but=prep.doc_id).items():
                payload = chain_payload(rows)
                if payload is not None:
                    result.next_jobs.append(
                        NextJob(
                            next_stage(STAGE_ADMIT, graph_enabled=True), doc_id=doc, payload=payload
                        )
                    )
        if current_plane() == "personal" or all(j.doc_id != prep.doc_id for j in result.next_jobs):
            reconcile_document(
                conn, prep.doc_id, levers=levers, actor=ACTOR, rows=[*survivors, *done.kin_promoted]
            )
        return result


def _survivors(
    conn: Connection, ids: tuple[uuid.UUID, ...]
) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    """The rows that stand for ``ids`` and their KIN (the module text), M31-locked TOGETHER in one pass sorted by text (as
    km.claims.merge takes them: two jobs whose rows are each other's kin take the same locks in the same order) and read
    again after the locks until the answer holds: a merge committed between the read and the lock moved a row on, or a
    row became a kin (at most 4 rounds; the locks taken stay taken, which only widens what is held). Admission reads each
    kin again under its lock (a row that stopped being a holder is left)."""
    locked: set[str] = set()
    survivors: list[uuid.UUID] = []
    kin: list[uuid.UUID] = []
    for _round in range(4):
        survivors = sorted(
            {r.entity_id for r in conn.execute(_SURVIVOR_SQL, {"ids": [str(i) for i in ids]})},
            key=str,
        )
        kin = _kin(conn, survivors)
        fresh = sorted({str(e) for e in (*survivors, *kin)} - locked)
        if not fresh:
            return survivors, kin
        for e in fresh:
            conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:e))"), {"e": e})
        locked.update(fresh)
    return survivors, kin


def _kin(conn: Connection, survivors: list[uuid.UUID]) -> list[uuid.UUID]:
    """The KIN of the rows (the module text), read; :func:`_survivors` locks them with the rows."""
    if not survivors:
        return []
    return sorted(
        conn.execute(_KIN_SQL, {"ids": [str(i) for i in survivors], "n": KIN_MAX + 1}).scalars(),
        key=str,
    )


def _onward(doc_id: uuid.UUID, ids: Any) -> StageResult:
    payload = chain_payload(ids)
    if payload is None:
        return StageResult()
    return StageResult(
        next_jobs=[
            NextJob(next_stage(STAGE_ADMIT, graph_enabled=True), doc_id=doc_id, payload=payload)
        ]
    )
