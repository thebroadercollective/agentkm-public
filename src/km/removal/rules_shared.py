"""The SHARED rules for today's tables that no K3 lane writes (PLAN-W11DEL r1 DEL-1; P-1, P-5 .. P-8; DK 1.9).

One ``rule_<table>(conn, scope)`` per table and its read ``read_<table>(conn, scope)`` (P-8). Each runs on the
caller's connection inside the removal transaction, writes only its own table (the claims rule also files the
review item a NULLed human supersession pointer needs, A3.6), never commits, never touches a file, never writes an
audit row (the core writes the one row a document, A45.3) and returns counts and ids only. The order is the
registry's (``km.removal.census``); a rule relies on the rows of the scope, never on a mutated scope (P-6).

The SHARED policy is the ruled removal (R-147-71 .. R-147-73): the document's own rows, passages and vectors go; its
graph items follow their rules; what the rulings keep (past answers, audit rows, old page revisions, tensions) no
rule here touches (``contract.RULE_FORBIDDEN_TABLES``). Store: the corpus (no store predicate on km).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Mapping
from typing import Final, cast

from sqlalchemy import Connection, text

from km.graph.conflicts.removal import machine_pointers
from km.graph.contract.fragments import hide_predicate
from km.orchestrator.hold import HOLD_TABLE
from km.removal import census
from km.removal.contract import (
    CLUSTER_RECOMPUTE_ENTRY,
    Policy,
    RemovalScope,
    RuleResult,
    nothing,
    pair_token,
    relation_ids,
    scope_params,
)

#: The basis of the supersession item this removal files for a NULLed human pointer (A3.6). The review-items rule
#: closes an item of this basis only once its surviving fact is removed too: until then a person must look at it.
ORPHAN_BASIS: Final = "removal_orphan"
#: Who machine-closes a review item (status 'auto_resolved', never 'decided': INV.03, A3.10).
CLOSER: Final = "system:removal"


def _shared(scope: RemovalScope) -> dict[str, object]:
    if scope.policy is not Policy.SHARED:
        raise ValueError("a SHARED rule called under another policy")
    return scope_params(scope)


def _n(result: object) -> int:
    n = getattr(result, "rowcount", 0)
    return n if isinstance(n, int) and n > 0 else 0


def _count(conn: Connection, sql: str, p: Mapping[str, object]) -> int:
    return int(conn.execute(text(sql), dict(p)).scalar_one() or 0)


# =====================================================================================================================
# BEFORE: rows keyed by the document, a passage, a fact or a relation
# =====================================================================================================================


def rule_job_llm_usage(conn: Connection, scope: RemovalScope) -> RuleResult:
    """REM-3 (D-2133): the stored model-call BODIES of the document's jobs are deleted as derived text; the usage
    row (counts, cost, ids; no text) stays as audit. Runs before the jobs rule, so a row whose ``doc_id`` is NULL is
    still reached through its job."""
    p = _shared(scope)
    n = conn.execute(
        text(
            "UPDATE km.job_llm_usage SET bodies = NULL WHERE bodies IS NOT NULL"
            " AND (doc_id = ANY(:docs) OR job_id IN (SELECT job_id FROM km.jobs WHERE doc_id = ANY(:docs)))"
        ),
        p,
    )
    return RuleResult("job_llm_usage", counts={"job_llm_usage.bodies": _n(n)})


def read_job_llm_usage(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return {
        "job_llm_usage.bodies": _count(
            conn,
            "SELECT count(*) FROM km.job_llm_usage WHERE doc_id = ANY(:docs) AND bodies IS NOT NULL",
            scope_params(scope),
        )
    }


#: OI-1323 (b5): the call journal's rows of the removed documents' jobs (either key reaches them).
_JOURNAL_WHERE = (
    "(doc_id = ANY(:docs) OR job_id IN (SELECT job_id FROM km.jobs WHERE doc_id = ANY(:docs)))"
)


def rule_llm_call_journal(conn: Connection, scope: RemovalScope) -> RuleResult:
    """OI-1323 (b5, migration 0099): the per-job call journal holds RAW MODEL ANSWERS quoting the document and its
    frozen prompt inputs — derived text, deleted (both tables). Runs before the jobs rule, so a row whose ``doc_id`` is
    NULL is still reached through its job."""
    p = _shared(scope)
    n = conn.execute(text(f"DELETE FROM km.llm_call_journal WHERE {_JOURNAL_WHERE}"), p)
    m = conn.execute(text(f"DELETE FROM km.llm_call_journal_inputs WHERE {_JOURNAL_WHERE}"), p)
    return RuleResult(
        "llm_call_journal",
        counts={"llm_call_journal": _n(n), "llm_call_journal_inputs": _n(m)},
    )


def read_llm_call_journal(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    p = scope_params(scope)
    return {
        "llm_call_journal": _count(
            conn, f"SELECT count(*) FROM km.llm_call_journal WHERE {_JOURNAL_WHERE}", p
        ),
        "llm_call_journal_inputs": _count(
            conn, f"SELECT count(*) FROM km.llm_call_journal_inputs WHERE {_JOURNAL_WHERE}", p
        ),
    }


def rule_decide_records(conn: Connection, scope: RemovalScope) -> RuleResult:
    """REM-3's class (D-2133): ``state`` is what the decision model is SHOWN (a mention with its context, a claim with
    its passage lines), stored for a carried-state site until the record drains; the removed document's are NULLed.
    The record stays (hashes, ids, outcomes). An undrained record then drains as a state mismatch, its terminal path
    for an input it cannot rebuild. Runs before the documents rule: the key is the document's sha256."""
    p = _shared(scope)
    n = conn.execute(
        text(
            "UPDATE km.decide_records SET state = NULL WHERE state IS NOT NULL AND doc_sha256 IN"
            " (SELECT sha256 FROM km.documents WHERE doc_id = ANY(:docs))"
        ),
        p,
    )
    return RuleResult("decide_records", counts={"decide_records.state": _n(n)})


def read_decide_records(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    """Read while the documents rows stand (the rule's own key); after them it counts the states whose document is
    gone, the removed ones among them."""
    return {
        "decide_records.state": _count(
            conn,
            "SELECT count(*) FROM km.decide_records r WHERE r.state IS NOT NULL AND r.doc_sha256 IS NOT NULL"
            " AND NOT EXISTS (SELECT 1 FROM km.documents d WHERE d.sha256 = r.doc_sha256"
            " AND NOT (d.doc_id = ANY(:docs)))",
            scope_params(scope),
        )
    }


def rule_hold_table(conn: Connection, scope: RemovalScope) -> RuleResult:
    """The document's operator holds go (foreign key to documents). The table is named only through
    ``km.orchestrator.hold.HOLD_TABLE`` (its lockstep pin)."""
    p = _shared(scope)
    n = conn.execute(text(f"DELETE FROM km.{HOLD_TABLE} WHERE doc_id = ANY(:docs)"), p)
    return RuleResult(HOLD_TABLE, counts={HOLD_TABLE: _n(n)})


def read_hold_table(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return {
        HOLD_TABLE: _count(
            conn,
            f"SELECT count(*) FROM km.{HOLD_TABLE} WHERE doc_id = ANY(:docs)",
            scope_params(scope),
        )
    }


def rule_jobs(conn: Connection, scope: RemovalScope) -> RuleResult:
    """The document's jobs of every status go (foreign key). CD-4: the core refused the document before any write
    if one was RUNNING (it holds every job row of the document locked); queued ones go with it. A running job seen
    here means the core's check was bypassed: raise, so the document fails alone."""
    p = _shared(scope)
    running = _count(
        conn, "SELECT count(*) FROM km.jobs WHERE doc_id = ANY(:docs) AND status = 'running'", p
    )
    if running:
        raise RuntimeError("a running job of a document under removal (CD-4)")
    return RuleResult(
        "jobs",
        counts={"jobs": _n(conn.execute(text("DELETE FROM km.jobs WHERE doc_id = ANY(:docs)"), p))},
    )


def read_jobs(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return {
        "jobs": _count(
            conn, "SELECT count(*) FROM km.jobs WHERE doc_id = ANY(:docs)", scope_params(scope)
        )
    }


def rule_claim_sightings(conn: Connection, scope: RemovalScope) -> RuleResult:
    """A3.1: the document's sightings go (those whose exemplar is a removed fact go by the claims delete's cascade)."""
    p = _shared(scope)
    return RuleResult(
        "claim_sightings",
        counts={
            "claim_sightings": _n(
                conn.execute(text("DELETE FROM km.claim_sightings WHERE doc_id = ANY(:docs)"), p)
            )
        },
    )


def read_claim_sightings(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return {
        "claim_sightings": _count(
            conn,
            "SELECT count(*) FROM km.claim_sightings WHERE doc_id = ANY(:docs)"
            " OR exemplar_claim_id = ANY(CAST(:claims AS text[]))",
            scope_params(scope),
        )
    }


def rule_extraction_passes(conn: Connection, scope: RemovalScope) -> RuleResult:
    """A3.1: the document's extraction passes go (no teardown deletes them today: W11-DEL r1 2.2)."""
    p = _shared(scope)
    return RuleResult(
        "extraction_passes",
        counts={
            "extraction_passes": _n(
                conn.execute(text("DELETE FROM km.extraction_passes WHERE doc_id = ANY(:docs)"), p)
            )
        },
    )


def read_extraction_passes(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return {
        "extraction_passes": _count(
            conn,
            "SELECT count(*) FROM km.extraction_passes WHERE doc_id = ANY(:docs)",
            scope_params(scope),
        )
    }


def rule_chunk_extractions(conn: Connection, scope: RemovalScope) -> RuleResult:
    """A1.2: staged extractions of the document or keyed by a removed passage go (foreign keys to both)."""
    p = _shared(scope)
    n = conn.execute(
        text(
            "DELETE FROM km.chunk_extractions WHERE doc_id = ANY(:docs) OR chunk_id = ANY(:chunks)"
        ),
        p,
    )
    return RuleResult("chunk_extractions", counts={"chunk_extractions": _n(n)})


def read_chunk_extractions(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return {
        "chunk_extractions": _count(
            conn,
            "SELECT count(*) FROM km.chunk_extractions WHERE doc_id = ANY(:docs) OR chunk_id = ANY(:chunks)",
            scope_params(scope),
        )
    }


def rule_claims(conn: Connection, scope: RemovalScope) -> RuleResult:
    """A3.1, A3.3, A3.6. In this order:

    1. INBOUND: a SURVIVING fact whose human-confirmed ``superseded_by`` names a removed fact loses the pointer (the
       foreign key cannot point at a deleted row); each such pointer files one 'supersession' review item for a
       person (basis :data:`ORPHAN_BASIS`, the shape reextract files: winner NULL, the removed fact as loser, plus
       the surviving fact's id); the pair is reported (``claims.superseded_by``) for the audit row (INV.03).
    2. The facts go (by the scope's ids); the OUTBOUND pointers they carried to a SURVIVING fact are reported
       (``claims.superseded_outbound``): a person's supersession that the removal erased stays auditable (OI-85).
    3. ``entities.claim_count`` decremented for every entity that lost a fact (clamped at 0)."""
    p = _shared(scope)
    if not scope.claim_ids:
        return nothing("claims")
    removed = set(scope.claim_ids)
    inbound = conn.execute(
        text(
            "SELECT claim_id, superseded_by, entity_id, attribute_id FROM km.claims"
            " WHERE superseded_by = ANY(CAST(:claims AS text[])) AND NOT (claim_id = ANY(CAST(:claims AS text[])))"
            " ORDER BY claim_id"
        ),
        p,
    ).all()
    filed = 0
    # a pointer a MACHINE act wrote (M-4, K3 lane L5) is undone by the machine: no item is filed for a person
    machine = machine_pointers(conn, [(str(s), str(v)) for s, v, _e, _a in inbound])
    if inbound:
        conn.execute(
            text(
                "UPDATE km.claims SET superseded_by = NULL WHERE superseded_by = ANY(CAST(:claims AS text[]))"
                " AND NOT (claim_id = ANY(CAST(:claims AS text[])))"
            ),
            p,
        )
        for src, victim, entity_id, attribute_id in inbound:
            if (str(src), str(victim)) in machine:
                continue
            ref = {
                "basis": ORPHAN_BASIS,
                "winner_claim_id": None,
                "loser_claim_id": str(victim),
                "source_claim_id": str(src),
                "tension_id": None,
                "entity_id": str(entity_id) if entity_id else None,
                "attribute_id": str(attribute_id) if attribute_id else None,
                "new_doc_id": None,
                "old_doc_id": None,
            }
            conn.execute(
                text(
                    "INSERT INTO km.review_items (kind, ref) VALUES ('supersession', CAST(:ref AS jsonb))"
                ),
                {"ref": json.dumps(ref, sort_keys=True)},
            )
            filed += 1
    deleted = conn.execute(
        text(
            "DELETE FROM km.claims WHERE claim_id = ANY(CAST(:claims AS text[]))"
            " RETURNING claim_id, entity_id, superseded_by"
        ),
        p,
    ).all()
    lost: dict[str, int] = {}
    outbound: list[str] = []
    for claim_id, entity_id, superseded_by in deleted:
        lost[str(entity_id)] = lost.get(str(entity_id), 0) + 1
        if superseded_by is not None and str(superseded_by) not in removed:
            outbound.append(pair_token(claim_id, superseded_by))
    for entity_id, n in sorted(lost.items()):
        conn.execute(
            text(
                "UPDATE km.entities SET claim_count = GREATEST(claim_count - :n, 0) WHERE entity_id = :e"
            ),
            {"n": n, "e": entity_id},
        )
    return RuleResult(
        "claims",
        counts={
            "claims": len(deleted),
            "claims.superseded_by": len(inbound),
            "review_items.filed": filed,
            "entities.claim_count": len(lost),
        },
        ids={
            "claims.superseded_by": tuple(pair_token(src, victim) for src, victim, _, _ in inbound),
            "claims.superseded_outbound": tuple(outbound),
        },
    )


def read_claims(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    p = scope_params(scope)
    return {
        "claims": _count(
            conn,
            "SELECT count(*) FROM km.claims WHERE doc_id = ANY(:docs) OR claim_id = ANY(CAST(:claims AS text[]))",
            p,
        ),
        "claims.superseded_by": _count(
            conn,
            "SELECT count(*) FROM km.claims WHERE superseded_by = ANY(CAST(:claims AS text[]))",
            p,
        ),
        # A3.3: every entity that lost a fact holds the live count
        "entities.claim_count": _count(
            conn,
            "SELECT count(*) FROM km.entities e WHERE e.entity_id = ANY(:lost)"
            " AND e.claim_count <> (SELECT count(*) FROM km.claims k WHERE k.entity_id = e.entity_id)",
            p,
        ),
    }


def rule_relations(conn: Connection, scope: RemovalScope) -> RuleResult:
    """A3.1: the document's relations go. Both ends of each are in the scope (``relations``), for the page rule's
    queue (A38.3) and the retirement judgement (A3.4)."""
    p = _shared(scope)
    if not scope.relations:
        return nothing("relations")
    n = conn.execute(text("DELETE FROM km.relations WHERE relation_id = ANY(:rels)"), p)
    return RuleResult("relations", counts={"relations": _n(n)})


def read_relations(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return {
        "relations": _count(
            conn,
            "SELECT count(*) FROM km.relations WHERE doc_id = ANY(:docs) OR relation_id = ANY(:rels)",
            scope_params(scope),
        )
    }


def rule_entity_merge_unfiled(conn: Connection, scope: RemovalScope) -> RuleResult:
    """A1.2: unfiled merge rows naming the document or a removed passage go."""
    p = _shared(scope)
    n = conn.execute(
        text(
            "DELETE FROM km.entity_merge_unfiled WHERE doc_id = ANY(:docs) OR chunk_id = ANY(:chunks)"
        ),
        p,
    )
    return RuleResult("entity_merge_unfiled", counts={"entity_merge_unfiled": _n(n)})


def read_entity_merge_unfiled(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return {
        "entity_merge_unfiled": _count(
            conn,
            "SELECT count(*) FROM km.entity_merge_unfiled WHERE doc_id = ANY(:docs) OR chunk_id = ANY(:chunks)",
            scope_params(scope),
        )
    }


def rule_chunk_kw_tv(conn: Connection, scope: RemovalScope) -> RuleResult:
    """A1.2: the keyword vectors of a removed passage go (they would cascade; deleted explicitly to be counted)."""
    p = _shared(scope)
    if not scope.chunk_ids:
        return nothing("chunk_kw_tv")
    n = conn.execute(text("DELETE FROM km.chunk_kw_tv WHERE chunk_id = ANY(:chunks)"), p)
    return RuleResult("chunk_kw_tv", counts={"chunk_kw_tv": _n(n)})


def read_chunk_kw_tv(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return {
        "chunk_kw_tv": _count(
            conn,
            "SELECT count(*) FROM km.chunk_kw_tv WHERE chunk_id = ANY(:chunks)",
            scope_params(scope),
        )
    }


def rule_chunks(conn: Connection, scope: RemovalScope) -> RuleResult:
    """A1.1, A2.1 (R-145-87 (1), (2)): the passages go, and both vectors with the rows. ACT-I re-makes its passages
    through the chunk stage, not here: this rule removes every passage of the scope's documents."""
    p = _shared(scope)
    n = conn.execute(text("DELETE FROM km.chunks WHERE doc_id = ANY(:docs)"), p)
    return RuleResult("chunks", counts={"chunks": _n(n)})


def read_chunks(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    # markers included on purpose: a proof read counts every row of a removed document (must be 0)
    return {
        "chunks": _count(
            conn,
            "SELECT count(*) FROM km.chunks WHERE doc_id = ANY(:docs) OR chunk_id = ANY(:chunks)",
            scope_params(scope),
        )
    }


def rule_doc_regions(conn: Connection, scope: RemovalScope) -> RuleResult:
    p = _shared(scope)
    return RuleResult(
        "doc_regions",
        counts={
            "doc_regions": _n(
                conn.execute(text("DELETE FROM km.doc_regions WHERE doc_id = ANY(:docs)"), p)
            )
        },
    )


def read_doc_regions(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return {
        "doc_regions": _count(
            conn,
            "SELECT count(*) FROM km.doc_regions WHERE doc_id = ANY(:docs)",
            scope_params(scope),
        )
    }


def rule_doc_links(conn: Connection, scope: RemovalScope) -> RuleResult:
    """Links on either side of a removed document go (a kept child's link to a removed parent included: CD-3)."""
    p = _shared(scope)
    if scope.keeps_document_row:
        return nothing("doc_links")
    n = conn.execute(
        text(
            "DELETE FROM km.doc_links WHERE parent_doc_id = ANY(:docs) OR child_doc_id = ANY(:docs)"
        ),
        p,
    )
    return RuleResult("doc_links", counts={"doc_links": _n(n)})


def read_doc_links(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    if scope.keeps_document_row:
        return {}
    return {
        "doc_links": _count(
            conn,
            "SELECT count(*) FROM km.doc_links WHERE parent_doc_id = ANY(:docs) OR child_doc_id = ANY(:docs)",
            scope_params(scope),
        )
    }


def rule_documents(conn: Connection, scope: RemovalScope) -> RuleResult:
    """R-147-71: the documents row is DELETED (no tombstone). First every pointer naming it is NULLed in the same
    transaction (DK 1.9 POINTERS; INV.07: no constraint changed): ``documents.supersedes`` and
    ``documents.version_kept_of`` (MG-8). A document that pointed at a removed one is reported
    (``documents.replaced_by``, the personal delete's word). ACT-I keeps the row (R-147-71's scope)."""
    p = _shared(scope)
    if scope.keeps_document_row:
        return nothing("documents")
    pointed = (
        conn.execute(
            text(
                "UPDATE km.documents SET supersedes = NULL WHERE supersedes = ANY(:docs) RETURNING doc_id"
            ),
            p,
        )
        .scalars()
        .all()
    )
    replaced_by = tuple(str(d) for d in pointed if d not in set(scope.doc_ids))
    kept_of = _n(
        conn.execute(
            text(
                "UPDATE km.documents SET version_kept_of = NULL WHERE version_kept_of = ANY(:docs)"
            ),
            p,
        )
    )
    n = _n(conn.execute(text("DELETE FROM km.documents WHERE doc_id = ANY(:docs)"), p))
    return RuleResult(
        "documents",
        counts={
            "documents": n,
            "documents.supersedes": len(pointed),
            "documents.version_kept_of": kept_of,
        },
        ids={"documents.replaced_by": replaced_by},
    )


def read_documents(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    p = scope_params(scope)
    out = {
        "documents.supersedes": _count(
            conn, "SELECT count(*) FROM km.documents WHERE supersedes = ANY(:docs)", p
        ),
        "documents.version_kept_of": _count(
            conn, "SELECT count(*) FROM km.documents WHERE version_kept_of = ANY(:docs)", p
        ),
    }
    if not scope.keeps_document_row:
        out["documents"] = _count(
            conn, "SELECT count(*) FROM km.documents WHERE doc_id = ANY(:docs)", p
        )
    return out


# =====================================================================================================================
# AFTER: recomputation
# =====================================================================================================================


#: ``fn(conn, cluster_id)``: the cluster recompute entry's call shape (AL-4.1).
ClusterRecompute = Callable[[Connection, uuid.UUID], object]


def recompute_entry() -> ClusterRecompute:
    """The ONE cluster recompute entry the contract names (AL-4.1; ``contract.CLUSTER_RECOMPUTE_ENTRY``)."""
    fn = census.resolve(CLUSTER_RECOMPUTE_ENTRY)
    if fn is None:
        raise RuntimeError("the contract's cluster recompute entry does not import")
    return cast(ClusterRecompute, fn)


def rule_clusters(conn: Connection, scope: RemovalScope) -> RuleResult:
    """A3.2: every cluster that held a removed fact is DELETED when it is left empty, else recomputed (member count
    and primary from the live facts) through the contract's one entry. No ``primary_claim_id`` names a missing fact
    afterwards (today's teardowns never delete an emptied cluster: W11-DEL r1 2.2)."""
    p = _shared(scope)
    if not scope.cluster_ids:
        return nothing("clusters")
    emptied = set(
        conn.execute(
            text(
                "DELETE FROM km.clusters cl WHERE cl.cluster_id = ANY(:clusters)"
                " AND NOT EXISTS (SELECT 1 FROM km.claims k WHERE k.cluster_id = cl.cluster_id)"
                " RETURNING cl.cluster_id"
            ),
            p,
        ).scalars()
    )
    recompute = recompute_entry()
    kept = [c for c in scope.cluster_ids if c not in emptied]
    for cl in kept:
        recompute(conn, cl)
    return RuleResult(
        "clusters", counts={"clusters": len(emptied), "clusters.recomputed": len(kept)}
    )


def read_clusters(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    p = scope_params(scope)
    return {
        "clusters.empty": _count(
            conn,
            "SELECT count(*) FROM km.clusters cl WHERE cl.cluster_id = ANY(:clusters)"
            " AND NOT EXISTS (SELECT 1 FROM km.claims k WHERE k.cluster_id = cl.cluster_id)",
            p,
        ),
        "clusters.stale_count": _count(
            conn,
            "SELECT count(*) FROM km.clusters cl WHERE cl.cluster_id = ANY(:clusters)"
            " AND cl.member_count <> (SELECT count(*) FROM km.claims k WHERE k.cluster_id = cl.cluster_id"
            f" AND {hide_predicate('k')})",
            p,
        ),
        "clusters.dangling_primary": _count(
            conn,
            "SELECT count(*) FROM km.clusters cl WHERE cl.cluster_id = ANY(:clusters)"
            " AND cl.primary_claim_id IS NOT NULL"
            " AND NOT EXISTS (SELECT 1 FROM km.claims k WHERE k.claim_id = cl.primary_claim_id)",
            p,
        ),
    }


def _gone_ids(conn: Connection, scope: RemovalScope) -> list[str]:
    """What an open review item may not name any more (A3.10): the removed documents, passages, facts and relations,
    the scope's entities now RETIRED (lane L2's rule) and the scope's tensions now RETRACTED."""
    p = scope_params(scope)
    gone = [str(x) for x in (*scope.doc_ids, *scope.chunk_ids, *relation_ids(scope))] + list(
        scope.claim_ids
    )
    if scope.entity_ids:
        gone += [
            str(e)
            for e in conn.execute(
                text(
                    "SELECT entity_id FROM km.entities WHERE entity_id = ANY(:lost) AND standing = 'retired'"
                ),
                p,
            ).scalars()
        ]
    if scope.tension_ids:
        gone += [
            str(t)
            for t in conn.execute(
                text(
                    "SELECT tension_id FROM km.tensions WHERE tension_id = ANY(:tensions) AND retracted_at IS NOT NULL"
                ),
                p,
            ).scalars()
        ]
    return sorted(set(gone))


#: An item this routine FILED for a person (A3.6) is never machine-closed while the fact whose pointer it is about
#: still stands; once that fact (its ``source_claim_id``) is removed too, nothing is left for a person to decide.
_KEPT_FOR_A_PERSON: Final = (
    "(COALESCE(ri.ref ->> 'basis', '') = :orphan"
    " AND NOT (COALESCE(ri.ref ->> 'source_claim_id', '') = ANY(:ids)))"
)
#: The top-level keys of a review item's reference that list CONTEXT, not the thing a person decides
#: (km.claims.designator_split's and km.claims.translit_bind's entity_merge items: the moved facts and relations,
#: at most 50 of each): one of them removed leaves the item open (A3.10; REVIEW-DEL4 m-1, one rule for this core and
#: ACT-I's closer, km.claims.reextract._close_review_items). Bound as ``:context``. A reference that is not an object
#: (km.review_items.ref has no CHECK; ``jsonb - text[]`` refuses a scalar) is matched whole, as before.
_CONTEXT_KEYS: Final = ("claim_ids", "relation_ids")
_NAMES_GONE: Final = (
    "EXISTS (SELECT 1 FROM jsonb_path_query(CASE WHEN jsonb_typeof(ri.ref) = 'object'"
    " THEN ri.ref - CAST(:context AS text[]) ELSE ri.ref END, 'strict $.**') v"
    " WHERE jsonb_typeof(v) = 'string' AND (v #>> '{}') = ANY(:ids))"
)


def rule_review_items(conn: Connection, scope: RemovalScope) -> RuleResult:
    """A3.10: an OPEN item whose reference names anything the removal made gone is machine-closed: status
    'auto_resolved', ``decided_by`` :data:`CLOSER`, a decision with the reason 'source_removed' (never 'decided':
    INV.03). The reference shapes differ by kind, so the match is by value over every string in it but the CONTEXT
    lists of an entity item (:data:`_CONTEXT_KEYS`). A pointer item the claims rule filed (basis :data:`ORPHAN_BASIS`),
    now or in an earlier removal, stays open for a person while the surviving fact it names still stands
    (:data:`_KEPT_FOR_A_PERSON`)."""
    p = _shared(scope)
    gone = _gone_ids(conn, scope)
    closed = (
        conn.execute(
            text(
                "UPDATE km.review_items ri SET status = 'auto_resolved', decided_by = :by, decided_at = now(),"
                " decision = jsonb_build_object('action', 'auto_resolved', 'reason', 'source_removed', 'act', CAST(:act AS text))"
                " WHERE ri.status = 'open' AND NOT "
                + _KEPT_FOR_A_PERSON
                + " AND "
                + _NAMES_GONE
                + " RETURNING ri.item_id"
            ),
            {
                **p,
                "ids": gone,
                "by": CLOSER,
                "act": scope.act.value,
                "orphan": ORPHAN_BASIS,
                "context": list(_CONTEXT_KEYS),
            },
        )
        .scalars()
        .all()
    )
    return RuleResult(
        "review_items",
        counts={"review_items.closed": len(closed)},
        ids={"review_items.closed": tuple(str(i) for i in closed)},
    )


def read_review_items(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    gone = _gone_ids(conn, scope)
    return {
        "review_items.open": _count(
            conn,
            "SELECT count(*) FROM km.review_items ri WHERE ri.status = 'open' AND NOT "
            + _KEPT_FOR_A_PERSON
            + " AND "
            + _NAMES_GONE,
            {"ids": gone, "orphan": ORPHAN_BASIS, "context": list(_CONTEXT_KEYS)},
        )
    }


__all__ = [
    "CLOSER",
    "ORPHAN_BASIS",
    "read_chunk_extractions",
    "read_chunk_kw_tv",
    "read_chunks",
    "read_claim_sightings",
    "read_claims",
    "read_clusters",
    "read_decide_records",
    "read_doc_links",
    "read_doc_regions",
    "read_documents",
    "read_entity_merge_unfiled",
    "read_extraction_passes",
    "read_hold_table",
    "read_job_llm_usage",
    "read_jobs",
    "read_relations",
    "read_review_items",
    "rule_chunk_extractions",
    "rule_chunk_kw_tv",
    "rule_chunks",
    "rule_claim_sightings",
    "rule_claims",
    "rule_clusters",
    "rule_decide_records",
    "rule_doc_links",
    "rule_doc_regions",
    "rule_documents",
    "rule_entity_merge_unfiled",
    "rule_extraction_passes",
    "rule_hold_table",
    "rule_job_llm_usage",
    "rule_jobs",
    "rule_llm_call_journal",
    "rule_relations",
    "rule_review_items",
]
