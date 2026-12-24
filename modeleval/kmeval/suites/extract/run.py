"""km-extract run_item: ``prepare_extract`` -> ``run_saturation`` on one frozen document (DESIGN §5.1).

Production's DB-free prepare half runs unchanged; kmeval only builds the three inputs the stage handler would
have read
from the DB (``load_extract_doc``, extract.py:3719) out of the pack item — ExtractDoc, Job, StageContext — and
returns
the converged per-chunk ``chunk_extractions.payload`` AgentKM would persist before resolve
(extract.py:4572-4582).

Canonical offsets: the chunk offsets index the document's canonical text. A pack carries only ``canon_text``
from
``canon_base`` on, so the canonical string handed to km is ``" " * canon_base + canon_text`` — the same
offsets, and
every span km verifies lies inside the carried slice (pack invariant). The padding is whitespace on ONE line,
so it can
move only the ``formula_line_share`` measurement counter (doc_counters), never a request byte.
"""

from __future__ import annotations

import uuid
from typing import Any

from kmeval.packs import ExtractItem
from kmeval.suites.base import SuiteContext, jsonable


def build_inputs(item: ExtractItem, ctx: SuiteContext) -> tuple[Any, str, Any, Any]:
    from pathlib import Path

    from km.claims.extract import ExtractChunk, ExtractDoc
    from km.orchestrator.core import Job, StageContext

    chunks = [
        ExtractChunk(
            chunk_id=uuid.UUID(c.chunk_id),
            seq=c.seq,
            kind=c.kind,
            language=c.language,
            section=c.section,
            text=c.text,
            char_start=c.char_start,
            char_end=c.char_end,
            token_count=c.token_count,
            page=c.page,
        )
        for c in sorted(item.chunks, key=lambda c: c.seq)
    ]
    doc = ExtractDoc(
        doc_id=uuid.UUID(item.doc_id),
        sha256=item.doc_sha256,
        source_type=item.source_type,
        reference_plane=item.reference_plane,
        chunks=chunks,
        known_attributes=[dict(a) for a in item.known_attributes],
        known_concepts=list(item.known_concepts) if item.known_concepts is not None else None,
        known_attributes_meta={"selector": "kmeval-pack", "n_selected": len(item.known_attributes)},
    )
    canon = " " * item.canon_base + item.canon_text
    job = Job(job_id=0, stage="extract", doc_id=doc.doc_id, payload={}, attempts=1, priority=5)
    paths = ctx.cfg.paths
    sctx = StageContext(
        config=ctx.cfg,
        llm=ctx.llm,
        derived_dir=Path(paths.get("derived", "/srv/kmeval/km/derived")),
        raw_dir=Path(paths.get("raw", "/srv/kmeval/km/raw")),
        heartbeat=lambda: None,
    )
    return doc, canon, sctx, job


def run_item(item: ExtractItem, ctx: SuiteContext) -> dict[str, Any]:
    from km.claims.extract import prepare_extract

    doc, canon, sctx, job = build_inputs(item, ctx)
    prep = prepare_extract(doc, canon, sctx, job)
    return {
        "suite": "extract",
        "item_id": item.item_id,
        # the stored claim set, pre-resolve (extract.py:4572-4582), keyed by chunk id
        "payloads": {
            str(cid): jsonable(p) for cid, p in sorted(prep.payloads.items(), key=lambda kv: str(kv[0]))
        },
        "doc_counters": jsonable(prep.doc_counters),
        "pass_records": jsonable(prep.pass_records),
        "per_chunk_valid_passes": jsonable(prep.per_chunk_valid_passes),
        "citation_fail_rates": jsonable(prep.citation_fail_rates),
        "n_passes": prep.n_passes,
        "stop_reason": prep.stop_reason,
        "saturation_alert": prep.saturation_alert,
        "stop_signal": prep.stop_signal,
        "stop_epsilon": prep.stop_epsilon,
        "known_attributes_meta": jsonable(prep.known_attributes_meta),
        "degraded_regions": jsonable(prep.degraded_regions),
        "batch_shrink": jsonable(prep.batch_shrink),
        "scope_vote_stats": jsonable(prep.scope_vote_stats),
        "support_validator": prep.support_validator,
        "fanout_samples": jsonable(prep.fanout_samples),
        # run_id is a fresh uuid4 per saturation run (extract.py:3473): deliberately NOT in the artefact.
    }
