"""cluster stage — repair pass (Wave 4 Task 10; the D-IMPL-5 integrity backstop).

Not part of the extract->resolve->relate->contradict chain: `cluster` is enqueued only
to REPAIR corroboration clusters. Two scopes (payload-selected):

  * ``{"entity_ids": [...]}`` — full recompute for an entity set (member_count /
    primary_claim_id re-derived from the claims table) + orphan fix (a claim whose
    ``cluster_id`` points at a missing cluster row is re-attached);
  * ``{"attribute_id": ...}`` — attribute-scoped re-key after a tolerance change (plan
    minor-9, filed by Task 12's attribute-proposal accept): every non-text claim on the
    attribute is re-keyed under the NEW tolerance and re-attached; emptied old clusters
    recompute to tombstones (rows kept, never deleted — M30). The commit then queues a page regen for
    every entity one of whose claims CHANGED cluster (OI-1138 F3, lane s147-pagefresh review m-4): the
    claim ids, hence each page's freshness key, are unchanged, so without a regen a published page would
    keep citing the emptied clusters; the regen reaches ``prepare_regen``'s stale-citation guard. The
    accept's sibling contradict job is no substitute: the producer lever may refuse it, and when it runs
    its regen may precede this re-key.

Both scopes recompute affected clusters from the claims table (never a bump), which is the
only correct count when existing claims move between clusters (M6-style reasoning).
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import text

from km.claims import polarity_norm
from km.claims.compare import interval_compare_enabled
from km.claims.identity import norm_key
from km.claims.reextract import _lock_entities, _recompute_cluster
from km.claims.resolve import _polarity_fold_enabled
from km.claims.value_canon import value_canon_enabled
from km.orchestrator.core import Job, StageContext, StageResult
from km.orchestrator.registry import register

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection


def _find_or_create_cluster(
    conn: Connection, entity_id: uuid.UUID, attribute_id: uuid.UUID, key: str
) -> uuid.UUID:
    """Upsert the (entity, attribute, norm_key) cluster; return its id. member_count /
    primary are left for the recompute pass — repair never trusts a bump."""
    cid = conn.execute(
        text(
            "INSERT INTO km.clusters (entity_id, attribute_id, norm_key, "
            "primary_claim_id, member_count) VALUES (:e, :a, :k, NULL, 0) "
            "ON CONFLICT (entity_id, attribute_id, norm_key) DO NOTHING RETURNING cluster_id"
        ),
        {"e": entity_id, "a": attribute_id, "k": key},
    ).scalar()
    if cid is None:
        cid = conn.execute(
            text(
                "SELECT cluster_id FROM km.clusters "
                "WHERE entity_id = :e AND attribute_id = :a AND norm_key = :k"
            ),
            {"e": entity_id, "a": attribute_id, "k": key},
        ).scalar_one()
    return cid


def _repair_entities(
    conn: Connection,
    entity_ids: list[uuid.UUID],
    *,
    fold: bool = False,
    intervals: bool = False,
    canon: bool = False,
) -> None:
    _lock_entities(conn, entity_ids)
    affected: set[uuid.UUID] = set(
        conn.execute(
            text("SELECT cluster_id FROM km.clusters WHERE entity_id = ANY(:e)"),
            {"e": entity_ids},
        ).scalars()
    )

    # Orphan fix: a claim whose cluster_id points at a missing cluster row -> re-attach.
    orphans = (
        conn.execute(
            text(
                "SELECT c.claim_id, c.entity_id, c.attribute_id, c.value_type, c.value_raw, "
                "c.value_norm, c.modality, c.polarity, c.value_raw_extractor, c.language, a.tolerance "
                "FROM km.claims c JOIN km.attributes a ON a.attribute_id = c.attribute_id "
                "WHERE c.entity_id = ANY(:e) AND c.cluster_id IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM km.clusters cl WHERE cl.cluster_id = c.cluster_id)"
            ),
            {"e": entity_ids},
        )
        .mappings()
        .all()
    )
    for o in orphans:
        # OI-204 site threaded: `fold` mirrors resolve's _polarity_fold_enabled read of
        # [resolution].polarity_fold_enabled (via ctx.config.toml in commit), so a post-flip
        # repair re-keys token-carrying negates claims into the SAME folded cluster resolve
        # would produce — no cross-vintage fragmentation (see OI-204 for history).
        key = norm_key(
            o["value_type"],
            o["value_norm"],
            o["tolerance"],
            o["modality"],
            o["polarity"],
            # session 75 (review round 1, B1): the PRE-strip string when R1 stripped this row.
            # Folding on the stored (stripped) `value_raw` finds no token, keys the row
            # `negates|…` and moves it out of the folded cluster resolve minted.
            value_raw=polarity_norm.fold_source_for_row(o),
            fold=fold,
            intervals=intervals,
            canon=canon,
            # FA-27 wiring (lane H-VERSION): the repair keys a Farsi Jalali date as resolve does.
            language=o["language"],
        )
        if key is None:  # text / uncomparable -> no cluster
            conn.execute(
                text("UPDATE km.claims SET cluster_id = NULL WHERE claim_id = :id"),
                {"id": o["claim_id"]},
            )
            continue
        cid = _find_or_create_cluster(conn, o["entity_id"], o["attribute_id"], key)
        conn.execute(
            text("UPDATE km.claims SET cluster_id = :cid WHERE claim_id = :id"),
            {"cid": cid, "id": o["claim_id"]},
        )
        affected.add(cid)

    for cid in affected:
        _recompute_cluster(conn, cid)


def _repair_attribute(
    conn: Connection,
    attribute_id: uuid.UUID,
    *,
    fold: bool = False,
    intervals: bool = False,
    canon: bool = False,
) -> list[uuid.UUID]:
    """Re-key every claim on ``attribute_id`` under its current tolerance; return the sorted ids of the entities
    whose claims changed cluster (re-attached elsewhere, or declustered), the page-regen set (OI-1138 F3)."""
    tolerance = conn.execute(
        text("SELECT tolerance FROM km.attributes WHERE attribute_id = :a"),
        {"a": attribute_id},
    ).scalar_one()
    claims = (
        conn.execute(
            text(
                "SELECT claim_id, entity_id, value_type, value_raw, value_norm, "
                "modality, polarity, cluster_id, value_raw_extractor, language "
                "FROM km.claims WHERE attribute_id = :a"
            ),
            {"a": attribute_id},
        )
        .mappings()
        .all()
    )
    _lock_entities(conn, [c["entity_id"] for c in claims])

    affected: set[uuid.UUID] = {c["cluster_id"] for c in claims if c["cluster_id"] is not None}
    moved_entities: set[uuid.UUID] = set()
    for c in claims:
        # OI-204 site threaded: `fold` mirrors resolve's _polarity_fold_enabled (same config
        # key, same default) so an attribute re-key after the flip lands claims on resolve's
        # folded keys, not an unfolded vintage (see OI-204 for history).
        key = norm_key(
            c["value_type"],
            c["value_norm"],
            tolerance,
            c["modality"],
            c["polarity"],
            # session 75 (review round 1, B1): the PRE-strip string — see `_repair_orphans`.
            value_raw=polarity_norm.fold_source_for_row(c),
            fold=fold,
            intervals=intervals,
            canon=canon,
            language=c["language"],
        )
        if key is None:
            conn.execute(
                text("UPDATE km.claims SET cluster_id = NULL WHERE claim_id = :id"),
                {"id": c["claim_id"]},
            )
            if c["cluster_id"] is not None:
                moved_entities.add(c["entity_id"])
            continue
        cid = _find_or_create_cluster(conn, c["entity_id"], attribute_id, key)
        if cid != c["cluster_id"]:
            conn.execute(
                text("UPDATE km.claims SET cluster_id = :cid WHERE claim_id = :id"),
                {"cid": cid, "id": c["claim_id"]},
            )
            moved_entities.add(c["entity_id"])
        affected.add(cid)

    for cid in affected:
        _recompute_cluster(conn, cid)
    return sorted(moved_entities, key=str)


@register("cluster")
class ClusterHandler:
    """Wave 4 Task 10 repair handler. All work is DB writes -> commit() only."""

    def prepare(self, job: Job, ctx: StageContext) -> object:
        return {}

    def commit(self, conn, job: Job, ctx: StageContext, prep: object) -> StageResult:
        payload = job.payload or {}
        # OI-204: same flag read as resolve's _commit (ctx.config.toml ->
        # [resolution].polarity_fold_enabled, blocking._RES_DEFAULTS default) so repairs
        # always agree with resolve's identity keys, both sides of the flip.
        fold = _polarity_fold_enabled(ctx.config.toml)
        # OI-147: same threading reason as `fold` above — a repair must land claims on the
        # SAME identity keys resolve produces, or the flip fragments clusters by vintage.
        intervals = interval_compare_enabled(ctx.config.toml)
        # OI-487 lane Q2: the identifier canon key — same threading reason as `intervals`.
        canon = value_canon_enabled(ctx.config.toml)
        if payload.get("attribute_id"):
            moved = _repair_attribute(
                conn,
                uuid.UUID(str(payload["attribute_id"])),
                fold=fold,
                intervals=intervals,
                canon=canon,
            )
            if moved:
                # OI-1138 F3 (review m-4): the re-key moved claims under unchanged ids; queue their pages' regen
                # in this transaction, after the re-key (module docstring).
                from km.synth.regen_pages import enqueue_regen_pages  # lazy: avoids an import cycle

                enqueue_regen_pages(conn, moved)
                # C-7 (DESIGN-CONTRADICT-RETURN r1.2): a re-key moves a pair's key: its subjects are compared again
                # (queues nothing while the conflict plane's acts are off)
                from km.graph.conflicts import recheck

                recheck.subjects(conn, moved, nonce=f"cluster-rekey-{job.job_id}")
        elif payload.get("entity_ids"):
            repaired = [uuid.UUID(str(e)) for e in payload["entity_ids"]]
            _repair_entities(
                conn,
                repaired,
                fold=fold,
                intervals=intervals,
                canon=canon,
            )
            # C-7 (DESIGN-CONTRADICT-RETURN r1.2): an orphan's re-attachment moves a pair's key: compared again (queues
            # nothing while the conflict plane's acts are off)
            from km.graph.conflicts import recheck

            recheck.subjects(conn, repaired, nonce=f"cluster-repair-{job.job_id}")
        else:
            # T10-DA-6: never silently succeed on a scopeless / mistyped repair enqueue —
            # for an integrity backstop a no-op reported as done is the worst failure mode.
            # Fail visibly so the bad enqueue is caught (retries exhaust, job surfaces).
            raise ValueError(
                f"cluster repair job {job.job_id} has no recognized scope "
                f"(need 'attribute_id' or 'entity_ids'); payload={payload!r}"
            )
        return StageResult()
