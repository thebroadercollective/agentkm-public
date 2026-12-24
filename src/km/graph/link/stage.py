"""The `link` stage's handler (DESIGN-KG r1.6 1.5.3 to 1.5.6; CONTRACT-K3 section 4; lane L3a): for one document, propose,
decide and, where a cell may, merge; then hand the document on to `contradict`.

ROUTING IS ALL IT DOES, with no read before it, in two cases: ON A PERSONAL STORE (R-147-80: no merge plane there), and WHILE
[graph].enabled IS OFF (a job queued before the lever went off finishes its document's chain, CONTRACT-K3 4). Lane L3b's
generators and vetoes are imported only past that point.

WHAT IT HANDS ON: the document's rows as they stand AFTER its own merges (a merged-away row replaced by its survivor), to the
next stage and to the page regen that runs while the tension producer is off; no row, no hop. The work itself is
:mod:`km.graph.link.run`'s, the same for a rebuild.

A JOB WITHOUT A DOCUMENT asks open pairs again (:mod:`km.graph.link.reask`, OI-1364): each document's commit leaves one
read of them in the queue."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable

from sqlalchemy import Connection, text

from km.common.db import current_plane
from km.graph.contract.chain import chain_entity_ids, chain_payload, next_stage
from km.graph.contract.levers import graph_levers
from km.graph.contract.vocab import STAGE_LINK
from km.graph.link import reask
from km.graph.link.apply import ACTOR
from km.graph.link.run import LinkWork, built_parts, commit_work, plan_document
from km.graph.subjects.listed import document_targets, reconcile_document
from km.orchestrator.core import Job, NextJob, StageContext, StageResult
from km.orchestrator.registry import register

__all__ = ["LinkStage"]

#: documents.meta.link: the run's record (counts, the calls made and whether each bypassed the response cache, the roots).
_RECORD_SQL = text(
    "UPDATE km.documents SET meta = jsonb_set(COALESCE(meta, '{}'::jsonb), '{link}', CAST(:r AS jsonb)) WHERE doc_id = :d"
)


@register(STAGE_LINK)
class LinkStage:
    def prepare(self, job: Job, ctx: StageContext) -> LinkWork | reask.Read | None:
        """``None``: there is nothing to do but route."""
        again = job.doc_id is None and reask.is_open_job(job.payload)
        if job.doc_id is None and not again:
            raise ValueError(f"link job {job.job_id} has no doc_id")
        if current_plane() != "corpus" or not graph_levers(ctx.config.toml).enabled:
            return None
        from km.common.db import get_engine

        parts = built_parts()
        with get_engine().connect() as conn:

            def release() -> None:
                if conn.in_transaction():
                    conn.rollback()  # reads only so far; the next one begins afresh

            if job.doc_id is None:
                pairs = reask.pairs_of(job.payload)
                if pairs is None:
                    return reask.read_open(
                        conn,
                        job.job_id,
                        job.payload,
                        toml=ctx.config.toml,
                        parts=parts,
                        release=release,
                        heartbeat=ctx.heartbeat,
                    )
                return reask.plan_batch(
                    conn,
                    job.job_id,
                    pairs,
                    toml=ctx.config.toml,
                    llm=ctx.llm,
                    parts=parts,
                    release=release,
                    heartbeat=ctx.heartbeat,
                )
            work = plan_document(
                conn,
                job.doc_id,
                chain_entity_ids(job.payload),
                toml=ctx.config.toml,
                llm=ctx.llm,
                parts=parts,
                release=release,
                heartbeat=ctx.heartbeat,
            )
            # OI-1299: the rows this commit's listed-only attach goes to, locked with the plan's (reads only)
            work.listed_targets = document_targets(
                conn,
                job.doc_id,
                levers=graph_levers(ctx.config.toml),
                rows=chain_entity_ids(job.payload),
            )
            release()
            return work

    def commit(self, conn: Connection, job: Job, ctx: StageContext, prep: object) -> StageResult:
        if job.doc_id is None and reask.is_open_job(job.payload):
            return self._open(conn, job, prep)
        if prep is None:
            return self._hand_on(conn, job, chain_entity_ids(job.payload))
        assert isinstance(prep, LinkWork)
        if job.doc_id is None:
            raise ValueError(f"link job {job.job_id} has no doc_id")
        done = commit_work(conn, prep)
        # OI-1299 (owner R-147-279): every ingest gives the listed-only mentions of the names it touched to their name's
        # only live holder, and gives back those whose name no longer has one: the keys of this document's mentions and
        # the alias keys of its rows as they stand now, each survivor of its merges included
        # (km.graph.subjects.listed.reconcile_document)
        survivors = {done.applied.now(w) for w in done.applied.merged.values()}
        listed = reconcile_document(
            conn,
            job.doc_id,
            levers=graph_levers(prep.toml),
            actor=ACTOR,
            rows=sorted({*done.entity_ids, *survivors}, key=str),
        )
        record = {**done.record, "listed": listed}
        conn.execute(_RECORD_SQL, {"d": job.doc_id, "r": json.dumps(record, sort_keys=True)})
        result = self._hand_on(conn, job, done.entity_ids)
        reask.arm_after(conn, job.job_id, prep.toml)
        return result

    def _open(self, conn: Connection, job: Job, prep: object) -> StageResult:
        if prep is None:  # the lever went off since: nothing is asked
            return StageResult()
        if isinstance(prep, reask.Read):
            reask.commit_read(conn, job.job_id, prep)
            return StageResult(reason_code=prep.outcome)
        assert isinstance(prep, LinkWork)
        reask.commit_batch(conn, job.job_id, job.payload, prep)
        return (
            StageResult()
        )  # no document's chain goes on from here: a merge queues its own pages and checks

    def _hand_on(self, conn: Connection, job: Job, ids: Iterable[uuid.UUID]) -> StageResult:
        from km.synth.regen_pages import enqueue_regen_pages_when_producer_off

        payload = chain_payload(ids)
        if payload is None:
            return StageResult()
        # with the lever on, relate leaves this to the handler that queues `contradict` (OI-1138 L-4)
        enqueue_regen_pages_when_producer_off(conn, payload["entity_ids"])
        follows = next_stage(STAGE_LINK, graph_enabled=True)
        return StageResult(next_jobs=[NextJob(follows, job.doc_id, payload)])
