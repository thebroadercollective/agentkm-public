"""The PERSONAL rules (PLAN-W11DEL r1 DEL-1; P-7: nothing derived from the document remains; R-141b-5, R-141b-17).

The personal delete of ``km.pus.delete`` re-based on the core (R-145-88; W11-DEL r1 I-4, A45.6): each step of its
purge order is now one ``rule_<table>`` here, run by the core in the registry's PERSONAL order, with its read
``read_<table>`` (P-8). Every statement names the store (``store_id = :s``); row-level security applies as well under
the app role. The caller's transaction is scoped to the store (``SET LOCAL km.store``) and holds the per-store lock;
no rule here sets the scope, commits or touches a file.

THE HARD DELETE of a retired entity, its aliases, its page with the revisions, and what names it is W11-DEL's PERMANENT
personal rule (:func:`rule_entities`; AL-2.2, R-147-79): lane L2's standing rule only returns the set.

INTERIM RULES. For the other tables a K3 lane writes (tensions, pages) the rule is that lane's
(``km.graph.contract.removal.K3_RULES`` through ``km.removal.census``); until it is merged, the core runs the
``interim_<table>`` function here, which is EXACTLY today's personal behaviour: the tensions delete (R-141b-17) and the
page regeneration queue.

Count labels are the personal delete's own (``DocumentDeleteResult.counts`` and its audit row are unchanged).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from typing import Final, cast

from sqlalchemy import Connection, text

from km.orchestrator.core import enqueue
from km.orchestrator.hold import HOLD_TABLE
from km.removal import census
from km.removal.contract import (
    RETIRE_SET_LABEL,
    Policy,
    RemovalRule,
    RemovalScope,
    RuleResult,
    nothing,
    relation_ids,
    scope_params,
)
from km.removal.rules_shared import recompute_entry
from km.synth.project import slugify

#: regen_pages runs in the lower-priority lane: equal to km.synth.regen_pages._REGEN_PRIORITY (pinned by
#: tests/integration/test_pus_delete.py::test_regen_priority_is_the_stages_own through km.pus.delete).
REGEN_PRIORITY: Final = 8

#: The count label of the regeneration jobs queued (the personal result reports it apart from the table counts).
REGEN_LABEL: Final = "regen_pages.queued"
#: The id label of the retired entities (the personal result reports their number).
RETIRED_LABEL: Final = "entities.retired"
#: The id label of the documents that pointed at a deleted one (``DocumentDeleteResult.replaced_by``).
REPLACED_LABEL: Final = "documents.replaced_by"


def _personal(scope: RemovalScope) -> dict[str, object]:
    if scope.policy is not Policy.PERSONAL:
        raise ValueError("a PERSONAL rule called under another policy")
    return scope_params(scope)


def _n(result: object) -> int:
    n = getattr(result, "rowcount", 0)
    return n if isinstance(n, int) and n > 0 else 0


def _count(conn: Connection, sql: str, p: Mapping[str, object]) -> int:
    return int(conn.execute(text(sql), dict(p)).scalar_one() or 0)


def _delete_by_doc(conn: Connection, scope: RemovalScope, table: str, label: str) -> RuleResult:
    p = _personal(scope)
    n = conn.execute(text(f"DELETE FROM km.{table} WHERE store_id = :s AND doc_id = ANY(:docs)"), p)
    return RuleResult(table, counts={label: _n(n)})


def _count_by_doc(
    conn: Connection, scope: RemovalScope, table: str, label: str
) -> Mapping[str, int]:
    return {
        label: _count(
            conn,
            f"SELECT count(*) FROM km.{table} WHERE store_id = :s AND doc_id = ANY(:docs)",
            scope_params(scope),
        )
    }


# =====================================================================================================================
# BEFORE (the personal delete's steps 2, 3, 4, 8)
# =====================================================================================================================


def rule_job_llm_usage(conn: Connection, scope: RemovalScope) -> RuleResult:
    """Step 2: the document's usage rows go (personal: nothing derived remains)."""
    return _delete_by_doc(conn, scope, "job_llm_usage", "job_llm_usage")


def read_job_llm_usage(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return _count_by_doc(conn, scope, "job_llm_usage", "job_llm_usage")


def rule_hold_table(conn: Connection, scope: RemovalScope) -> RuleResult:
    return _delete_by_doc(conn, scope, HOLD_TABLE, HOLD_TABLE)


def read_hold_table(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return _count_by_doc(conn, scope, HOLD_TABLE, HOLD_TABLE)


def rule_jobs(conn: Connection, scope: RemovalScope) -> RuleResult:
    """Step 2: the document's jobs of every status (the foreign key admits no other way)."""
    return _delete_by_doc(conn, scope, "jobs", "jobs")


def read_jobs(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return _count_by_doc(conn, scope, "jobs", "jobs")


def rule_claim_sightings(conn: Connection, scope: RemovalScope) -> RuleResult:
    return _delete_by_doc(conn, scope, "claim_sightings", "claim_sightings")


def read_claim_sightings(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return _count_by_doc(conn, scope, "claim_sightings", "claim_sightings")


def rule_extraction_passes(conn: Connection, scope: RemovalScope) -> RuleResult:
    return _delete_by_doc(conn, scope, "extraction_passes", "extraction_passes")


def read_extraction_passes(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return _count_by_doc(conn, scope, "extraction_passes", "extraction_passes")


def rule_chunk_extractions(conn: Connection, scope: RemovalScope) -> RuleResult:
    """Step 3 (b): staged extractions (no cascade from chunks)."""
    return _delete_by_doc(conn, scope, "chunk_extractions", "chunk_extractions")


def read_chunk_extractions(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return _count_by_doc(conn, scope, "chunk_extractions", "chunk_extractions")


def rule_claims(conn: Connection, scope: RemovalScope) -> RuleResult:
    """Step 4 (c): the document's facts go; a surviving fact that a deleted one superseded loses that pointer (the
    owner's own supersession; the foreign key cannot point at a deleted row); ``entities.claim_count`` follows."""
    p = _personal(scope)
    if not scope.claim_ids:
        return nothing("claims")
    deleted = conn.execute(
        text(
            "DELETE FROM km.claims WHERE store_id = :s AND claim_id = ANY(CAST(:claims AS text[]))"
            " RETURNING claim_id, entity_id"
        ),
        p,
    ).all()
    cleared = conn.execute(
        text(
            "UPDATE km.claims SET superseded_by = NULL WHERE store_id = :s"
            " AND superseded_by = ANY(CAST(:claims AS text[]))"
        ),
        p,
    )
    lost: dict[str, int] = {}
    for _, entity_id in deleted:
        lost[str(entity_id)] = lost.get(str(entity_id), 0) + 1
    for entity_id, n in sorted(lost.items()):
        conn.execute(
            text(
                "UPDATE km.entities SET claim_count = GREATEST(claim_count - :n, 0)"
                " WHERE store_id = :s AND entity_id = :e"
            ),
            {"s": scope.store, "e": entity_id, "n": n},
        )
    return RuleResult(
        "claims", counts={"claims": len(deleted), "claims.superseded_by": _n(cleared)}
    )


def read_claims(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    p = scope_params(scope)
    return {
        "claims": _count(
            conn,
            "SELECT count(*) FROM km.claims WHERE store_id = :s"
            " AND (doc_id = ANY(:docs) OR claim_id = ANY(CAST(:claims AS text[])))",
            p,
        ),
        "claims.superseded_by": _count(
            conn,
            "SELECT count(*) FROM km.claims WHERE store_id = :s AND superseded_by = ANY(CAST(:claims AS text[]))",
            p,
        ),
    }


def rule_relations(conn: Connection, scope: RemovalScope) -> RuleResult:
    """Step 4: the document's relations (both ends are judged for retirement: the scope's ``entity_ids``)."""
    p = _personal(scope)
    if not scope.relations:
        return nothing("relations")
    n = conn.execute(
        text("DELETE FROM km.relations WHERE store_id = :s AND relation_id = ANY(:rels)"), p
    )
    return RuleResult("relations", counts={"relations": _n(n)})


def read_relations(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return {
        "relations": _count(
            conn,
            "SELECT count(*) FROM km.relations WHERE store_id = :s AND (doc_id = ANY(:docs) OR relation_id = ANY(:rels))",
            scope_params(scope),
        )
    }


def rule_entity_merge_unfiled(conn: Connection, scope: RemovalScope) -> RuleResult:
    """Step 7: the document's unfiled merge rows (a retired entity's go with it, in the retirement)."""
    p = _personal(scope)
    n = conn.execute(
        text(
            "DELETE FROM km.entity_merge_unfiled WHERE store_id = :s"
            " AND (doc_id = ANY(:docs) OR chunk_id = ANY(:chunks))"
        ),
        p,
    )
    return RuleResult("entity_merge_unfiled", counts={"entity_merge_unfiled": _n(n)})


def read_entity_merge_unfiled(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return {
        "entity_merge_unfiled": _count(
            conn,
            "SELECT count(*) FROM km.entity_merge_unfiled WHERE store_id = :s"
            " AND (doc_id = ANY(:docs) OR chunk_id = ANY(:chunks))",
            scope_params(scope),
        )
    }


def rule_chunk_kw_tv(conn: Connection, scope: RemovalScope) -> RuleResult:
    """Step 8 (e): the keyword vectors of the document's passages."""
    p = _personal(scope)
    if not scope.chunk_ids:
        return nothing("chunk_kw_tv")
    n = conn.execute(
        text("DELETE FROM km.chunk_kw_tv WHERE store_id = :s AND chunk_id = ANY(:chunks)"), p
    )
    return RuleResult("chunk_kw_tv", counts={"chunk_kw_tv": _n(n)})


def read_chunk_kw_tv(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return {
        "chunk_kw_tv": _count(
            conn,
            "SELECT count(*) FROM km.chunk_kw_tv WHERE store_id = :s AND chunk_id = ANY(:chunks)",
            scope_params(scope),
        )
    }


def rule_chunks(conn: Connection, scope: RemovalScope) -> RuleResult:
    """Step 8 (e): the passages, and their vectors with the rows."""
    p = _personal(scope)
    n = conn.execute(text("DELETE FROM km.chunks WHERE store_id = :s AND doc_id = ANY(:docs)"), p)
    return RuleResult("chunks", counts={"chunks": _n(n)})


def read_chunks(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    # markers included on purpose: a proof read counts every row of a deleted document (must be 0)
    return {
        "chunks": _count(
            conn,
            "SELECT count(*) FROM km.chunks WHERE store_id = :s AND (doc_id = ANY(:docs) OR chunk_id = ANY(:chunks))",
            scope_params(scope),
        )
    }


def rule_doc_regions(conn: Connection, scope: RemovalScope) -> RuleResult:
    return _delete_by_doc(conn, scope, "doc_regions", "doc_regions")


def read_doc_regions(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return _count_by_doc(conn, scope, "doc_regions", "doc_regions")


def rule_doc_flags(conn: Connection, scope: RemovalScope) -> RuleResult:
    return _delete_by_doc(conn, scope, "doc_flags", "doc_flags")


def read_doc_flags(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return _count_by_doc(conn, scope, "doc_flags", "doc_flags")


def rule_personal_folder_files(conn: Connection, scope: RemovalScope) -> RuleResult:
    return _delete_by_doc(conn, scope, "personal_folder_files", "personal_folder_files")


def read_personal_folder_files(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return _count_by_doc(conn, scope, "personal_folder_files", "personal_folder_files")


def rule_doc_links(conn: Connection, scope: RemovalScope) -> RuleResult:
    """Step 8: ``doc_links`` on either side of the document."""
    p = _personal(scope)
    n = conn.execute(
        text(
            "DELETE FROM km.doc_links WHERE store_id = :s"
            " AND (parent_doc_id = ANY(:docs) OR child_doc_id = ANY(:docs))"
        ),
        p,
    )
    return RuleResult("doc_links", counts={"doc_links": _n(n)})


def read_doc_links(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return {
        "doc_links": _count(
            conn,
            "SELECT count(*) FROM km.doc_links WHERE store_id = :s"
            " AND (parent_doc_id = ANY(:docs) OR child_doc_id = ANY(:docs))",
            scope_params(scope),
        )
    }


def rule_documents(conn: Connection, scope: RemovalScope) -> RuleResult:
    """Step 8 (f): a document that ``supersedes`` this one loses the pointer (reported as ``replaced_by``), as does
    one kept beside it as a version (``version_kept_of``, MG-8: a foreign key with no action); the row goes. The
    upload record's pointer is NULLed by its own foreign key (ON DELETE SET NULL)."""
    p = _personal(scope)
    replaced = (
        conn.execute(
            text(
                "UPDATE km.documents SET supersedes = NULL WHERE store_id = :s AND supersedes = ANY(:docs)"
                " RETURNING doc_id"
            ),
            p,
        )
        .scalars()
        .all()
    )
    kept_of = _n(
        conn.execute(
            text(
                "UPDATE km.documents SET version_kept_of = NULL WHERE store_id = :s"
                " AND version_kept_of = ANY(:docs)"
            ),
            p,
        )
    )
    n = conn.execute(
        text("DELETE FROM km.documents WHERE store_id = :s AND doc_id = ANY(:docs)"), p
    )
    return RuleResult(
        "documents",
        counts={
            "documents.supersedes": len(replaced),
            "documents.version_kept_of": kept_of,
            "documents": _n(n),
        },
        ids={REPLACED_LABEL: tuple(str(d) for d in replaced if d not in set(scope.doc_ids))},
    )


def read_documents(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    p = scope_params(scope)
    return {
        "documents": _count(
            conn, "SELECT count(*) FROM km.documents WHERE store_id = :s AND doc_id = ANY(:docs)", p
        ),
        "documents.supersedes": _count(
            conn,
            "SELECT count(*) FROM km.documents WHERE store_id = :s AND supersedes = ANY(:docs)",
            p,
        ),
    }


# =====================================================================================================================
# AFTER
# =====================================================================================================================


def rule_clusters(conn: Connection, scope: RemovalScope) -> RuleResult:
    """Step 4: a cluster left empty is deleted; the others are recomputed through the contract's one entry."""
    p = _personal(scope)
    if not scope.cluster_ids:
        return nothing("clusters")
    emptied = set(
        conn.execute(
            text(
                "DELETE FROM km.clusters cl WHERE cl.store_id = :s AND cl.cluster_id = ANY(:clusters)"
                " AND NOT EXISTS (SELECT 1 FROM km.claims k WHERE k.cluster_id = cl.cluster_id)"
                " RETURNING cl.cluster_id"
            ),
            p,
        ).scalars()
    )
    recompute = recompute_entry()
    for cl in scope.cluster_ids:
        if cl not in emptied:
            recompute(conn, cl)
    return RuleResult("clusters", counts={"clusters": len(emptied)})


def read_clusters(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return {
        "clusters.empty": _count(
            conn,
            "SELECT count(*) FROM km.clusters cl WHERE cl.store_id = :s AND cl.cluster_id = ANY(:clusters)"
            " AND NOT EXISTS (SELECT 1 FROM km.claims k WHERE k.cluster_id = cl.cluster_id)",
            scope_params(scope),
        )
    }


# --- retirement (the personal hard delete; R-147-79 keeps it there) --------------------------------------------------

#: Candidates for retirement: entities among ``ids`` that have no claim and that no relation names.
_UNREFERENCED_SQL = text(
    "SELECT e.entity_id FROM km.entities e WHERE e.store_id = :s AND e.entity_id = ANY(:ids)"
    " AND NOT EXISTS (SELECT 1 FROM km.claims k WHERE k.entity_id = e.entity_id)"
    " AND NOT EXISTS (SELECT 1 FROM km.relations r WHERE r.subj_id = e.entity_id OR r.obj_id = e.entity_id)"
)
#: Merged entities that point at a member of ``r`` and are not in ``c`` (the candidate set so far).
_MERGED_INTO_SQL = text(
    "SELECT entity_id FROM km.entities WHERE store_id = :s AND merged_into = ANY(:r)"
    " AND NOT (entity_id = ANY(:c))"
)
#: The candidates' own pointers.
_OWN_POINTERS_SQL = text(
    "SELECT entity_id, parent_id, merged_into FROM km.entities WHERE store_id = :s AND entity_id = ANY(:r)"
)
#: Entities OUTSIDE the candidate set that point into it: a child (parent_id) or a merged entity (merged_into).
_POINTERS_INTO_SQL = text(
    "SELECT entity_id, parent_id, merged_into FROM km.entities WHERE store_id = :s"
    " AND (parent_id = ANY(:r) OR merged_into = ANY(:r)) AND NOT (entity_id = ANY(:r))"
)


def retirement_set(conn: Connection, store_id: str, judged: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """The entities to retire, in two phases (both terminate: each loop only grows a set bounded by the store).

    1. Candidates: the ``judged`` entities that are now unreferenced (no claim, no relation), plus, transitively, the
       unreferenced merged entities that point at a candidate.
    2. The kept set is closed BEFORE anything is retired: a candidate that an entity outside the candidates points at
       is kept; whatever a kept candidate points at is kept; a merged candidate whose survivor is kept (or is not a
       candidate at all) is kept, because a merged entity goes only with its survivor. The rest are retired.

    So no kept row is left pointing at a deleted one (the foreign keys hold) and the result does not depend on the
    order rows are read in. (Moved unchanged from km.pus.delete._retirement_set.)"""
    ids = sorted(set(judged), key=str)
    if not ids:
        return set()
    p = {"s": store_id}
    cand: set[uuid.UUID] = set(conn.execute(_UNREFERENCED_SQL, {**p, "ids": ids}).scalars())
    frontier = set(cand)
    while frontier:
        merged = list(
            conn.execute(_MERGED_INTO_SQL, {**p, "r": list(frontier), "c": list(cand)}).scalars()
        )
        frontier = (
            set(conn.execute(_UNREFERENCED_SQL, {**p, "ids": merged}).scalars()) - cand
            if merged
            else set()
        )
        cand |= frontier
    if not cand:
        return set()
    own = {
        row[0]: (row[1], row[2])
        for row in conn.execute(_OWN_POINTERS_SQL, {**p, "r": list(cand)}).all()
    }
    kept = {
        target
        for _, parent, merged_into in conn.execute(_POINTERS_INTO_SQL, {**p, "r": list(cand)}).all()
        for target in (parent, merged_into)
        if target in cand
    }
    changed = True
    while changed:
        changed = False
        for e in sorted(cand - kept, key=str):
            survivor = own.get(e, (None, None))[1]
            if survivor is not None and (survivor not in cand or survivor in kept):
                kept.add(e)
                changed = True
        for e in sorted(kept, key=str):
            for target in own.get(e, (None, None)):
                if target in cand and target not in kept:
                    kept.add(target)
                    changed = True
    return cand - kept


_RETIRE_STATEMENTS: Final[tuple[tuple[str, str], ...]] = (
    ("page_revisions", "DELETE FROM km.page_revisions WHERE store_id = :s AND page_id = ANY(:p)"),
    ("pages", "DELETE FROM km.pages WHERE store_id = :s AND page_id = ANY(:p)"),
    ("entity_aliases", "DELETE FROM km.entity_aliases WHERE store_id = :s AND entity_id = ANY(:r)"),
    ("clusters", "DELETE FROM km.clusters WHERE store_id = :s AND entity_id = ANY(:r)"),
    (
        "entity_merge_unfiled",
        "DELETE FROM km.entity_merge_unfiled WHERE store_id = :s"
        " AND (left_entity_id = ANY(:r) OR right_entity_id = ANY(:r))",
    ),
    ("entities", "DELETE FROM km.entities WHERE store_id = :s AND entity_id = ANY(:r)"),
)


def _names_retired(
    conn: Connection, p: Mapping[str, object], retire: list[uuid.UUID]
) -> dict[str, int]:
    """Delete, BEFORE the retired rows go, what NAMES one of them: the tensions, their verdicts and the review items.

    ``retire`` is the whole set, the MERGED rows that go with their survivor included. Those are in no scope (they lost
    nothing of their own), so no later rule can find what names only them; a review item's reference carries surfaces,
    names and evidence text (R-141b-5, R-141b-17)."""
    tensions = list(
        conn.execute(
            text(
                "SELECT tension_id FROM km.tensions WHERE store_id = :s AND entity_ids && CAST(:r AS uuid[])"
            ),
            {**p, "r": retire},
        ).scalars()
    )
    verdicts = conn.execute(
        text("DELETE FROM km.semantic_verdicts WHERE store_id = :s AND tension_id = ANY(:t)"),
        {**p, "t": tensions},
    )
    items = conn.execute(
        text("DELETE FROM km.review_items ri WHERE ri.store_id = :s AND " + _NAMES_GONE),
        {**p, "ids": sorted({str(x) for x in (*retire, *tensions)})},
    )
    gone = conn.execute(
        text("DELETE FROM km.tensions WHERE store_id = :s AND tension_id = ANY(:t)"),
        {**p, "t": tensions},
    )
    return {"semantic_verdicts": _n(verdicts), "review_items": _n(items), "tensions": _n(gone)}


def _retire_set(conn: Connection, scope: RemovalScope) -> list[uuid.UUID]:
    """The entities to hard-delete. Lane L2's standing rule RETURNS the personal set under the contract's
    ``RETIRE_SET_LABEL`` and writes nothing (AL-2.2): its ids are taken once that rule is merged. While it is not, or
    when it returns none (an empty list is dropped from a result, and the SHARED retirement's lever must not stop this
    delete), the set is computed here as it always was (:func:`retirement_set`)."""
    assert scope.store is not None
    standing = census.resolve(census.STANDING_RULE.rule_path)
    if standing is not None:
        got = cast(RemovalRule, standing)(conn, scope).ids.get(RETIRE_SET_LABEL, ())
        if got:
            return [uuid.UUID(e) for e in got]
    return sorted(retirement_set(conn, scope.store, scope.entity_ids), key=str)


def rule_entities(conn: Connection, scope: RemovalScope) -> RuleResult:
    """Step 5, W11-DEL's PERMANENT personal rule of ``entities`` (AL-2.2; REVIEW-DEL01 R-5): the scope's judged entities
    (those that lost a fact or a relation end) left with no fact and no relation are RETIRED by hard delete with their
    aliases, their entity page and its revisions, their clusters and their unfiled merge rows, after the kept-set
    closure, and what names any of them goes first (:func:`_names_retired`): the rules of the tensions and the pages
    cannot know the retired set. "Retired" has no status value in a personal store: R-141b-5 and R-147-79."""
    p = _personal(scope)
    retire = _retire_set(conn, scope)
    if not retire:
        return nothing("entities")
    pages = list(
        conn.execute(
            text("SELECT page_id FROM km.pages WHERE store_id = :s AND entity_id = ANY(:r)"),
            {**p, "r": retire},
        ).scalars()
    )
    counts = _names_retired(conn, p, retire)
    for label, sql in _RETIRE_STATEMENTS:
        counts[label] = counts.get(label, 0) + _n(
            conn.execute(text(sql), {**p, "r": retire, "p": pages})
        )
    return RuleResult("entities", counts=counts, ids={RETIRED_LABEL: tuple(str(e) for e in retire)})


def read_entities(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    """Idempotence as the proof: after the rule, the same judged set retires nothing more; and no alias names an
    entity of the scope that no longer exists, no revision a page that no longer does (the two COVERED tables)."""
    assert scope.store is not None
    p = scope_params(scope)
    return {
        "entities.retirable": len(retirement_set(conn, scope.store, scope.entity_ids)),
        "entity_aliases.orphaned": _count(
            conn,
            "SELECT count(*) FROM km.entity_aliases a WHERE a.store_id = :s AND a.entity_id = ANY(:lost)"
            " AND NOT EXISTS (SELECT 1 FROM km.entities e WHERE e.entity_id = a.entity_id)",
            p,
        ),
        "page_revisions.orphaned": _count(
            conn,
            "SELECT count(*) FROM km.page_revisions r WHERE r.store_id = :s"
            " AND NOT EXISTS (SELECT 1 FROM km.pages p WHERE p.page_id = r.page_id)",
            p,
        ),
    }


def _gone_entities(conn: Connection, scope: RemovalScope) -> list[uuid.UUID]:
    """The scope's judged entities that no longer exist (retired by hard delete earlier in this transaction)."""
    if not scope.entity_ids:
        return []
    live = set(
        conn.execute(
            text(
                "SELECT entity_id FROM km.entities WHERE store_id = :s AND entity_id = ANY(:lost)"
            ),
            scope_params(scope),
        ).scalars()
    )
    return [e for e in scope.entity_ids if e not in live]


def tension_set(conn: Connection, scope: RemovalScope) -> list[uuid.UUID]:
    """Step 6's tensions: those a deleted fact was a pole of, and those naming a retired entity (R-141b-17)."""
    gone = _gone_entities(conn, scope)
    if not scope.claim_ids and not gone:
        return []
    return list(
        conn.execute(
            text(
                "SELECT tension_id FROM km.tensions WHERE store_id = :s"
                " AND (pole_claims && CAST(:claims AS text[]) OR entity_ids && CAST(:gone AS uuid[]))"
            ),
            {**scope_params(scope), "gone": gone},
        ).scalars()
    )


#: A review item goes when ANY string anywhere in its reference is the id of something that is gone. The reference
#: shapes differ by kind (``tension_id``, ``new``/``old``, ``left_entity_id``, lists of ids ...), so the match is by
#: value, not by key.
_NAMES_GONE: Final = (
    "EXISTS (SELECT 1 FROM jsonb_path_query(ri.ref, 'strict $.**') v"
    " WHERE jsonb_typeof(v) = 'string' AND (v #>> '{}') = ANY(:ids))"
)


def _review_gone_ids(conn: Connection, scope: RemovalScope) -> list[str]:
    return sorted(
        {
            *(str(d) for d in scope.doc_ids),
            *(str(c) for c in scope.chunk_ids),
            *scope.claim_ids,
            *(str(r) for r in relation_ids(scope)),
            *(str(t) for t in tension_set(conn, scope)),
            *(str(e) for e in _gone_entities(conn, scope)),
        }
    )


def rule_review_items(conn: Connection, scope: RemovalScope) -> RuleResult:
    """Step 7: review items whose reference names anything that is gone (the document, a passage, a fact, a
    relation, a tension of step 6, a retired entity) are deleted (R-141b-5: nothing derived remains)."""
    p = _personal(scope)
    n = conn.execute(
        text("DELETE FROM km.review_items ri WHERE ri.store_id = :s AND " + _NAMES_GONE),
        {**p, "ids": _review_gone_ids(conn, scope)},
    )
    return RuleResult("review_items", counts={"review_items": _n(n)})


def read_review_items(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return {
        "review_items": _count(
            conn,
            "SELECT count(*) FROM km.review_items ri WHERE ri.store_id = :s AND " + _NAMES_GONE,
            {**scope_params(scope), "ids": _review_gone_ids(conn, scope)},
        )
    }


def rule_semantic_verdicts(conn: Connection, scope: RemovalScope) -> RuleResult:
    """Step 6 (R-141b-17): the verdicts of a tension of :func:`tension_set` and those that judged a deleted fact."""
    p = _personal(scope)
    tensions = tension_set(conn, scope)
    if not tensions and not scope.claim_ids:
        return nothing("semantic_verdicts")
    n = conn.execute(
        text(
            "DELETE FROM km.semantic_verdicts WHERE store_id = :s"
            " AND (tension_id = ANY(:t) OR claim_ids && CAST(:claims AS text[]))"
        ),
        {**p, "t": tensions},
    )
    return RuleResult("semantic_verdicts", counts={"semantic_verdicts": _n(n)})


def read_semantic_verdicts(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return {
        "semantic_verdicts": _count(
            conn,
            "SELECT count(*) FROM km.semantic_verdicts WHERE store_id = :s"
            " AND (tension_id = ANY(:t) OR claim_ids && CAST(:claims AS text[]))",
            {**scope_params(scope), "t": tension_set(conn, scope)},
        )
    }


def interim_tensions(conn: Connection, scope: RemovalScope) -> RuleResult:
    """Step 6, today's personal behaviour (interim for lane L5's rule): the tensions of :func:`tension_set` are
    DELETED (R-141b-17: personal deletes delete the tensions)."""
    p = _personal(scope)
    tensions = tension_set(conn, scope)
    if not tensions:
        return nothing("tensions")
    n = conn.execute(
        text("DELETE FROM km.tensions WHERE store_id = :s AND tension_id = ANY(:t)"),
        {**p, "t": tensions},
    )
    return RuleResult("tensions", counts={"tensions": _n(n)})


def read_interim_tensions(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    return {"tensions": len(tension_set(conn, scope))}


# --- pages: today's regeneration queue (interim for lane L6's rule) --------------------------------------------------

_CITING_PAGES_SQL = text(
    "SELECT p.page_id, p.kind, p.entity_id, p.topic_slug FROM km.pages p"
    " JOIN km.page_revisions r ON r.page_id = p.page_id AND r.rev = p.current_rev"
    " WHERE p.store_id = :s AND r.contributing_claim_ids && CAST(:claims AS text[])"
)
#: The concept (reference-plane) entities among the regeneration targets: each also has a topic page (M12; the same
#: rule as km.synth.regen_pages.enqueue_regen_pages, read with the store filter).
_CONCEPTS_SQL = text(
    "SELECT canonical_name FROM km.entities WHERE store_id = :s AND entity_id = ANY(:ids)"
    " AND entity_class = 'reference' AND status <> 'merged' AND merged_into IS NULL"
)
#: Coalescing against this STORE's queued regen jobs only. (km.synth.regen_pages.enqueue_regen_pages reads the
#: queued targets of the whole jobs table, which in km_personal holds every store: a topic slug queued in another
#: store would swallow this store's job. So this module does not call it.)
_QUEUED_TARGETS_SQL = text(
    "SELECT payload ->> 'kind', COALESCE(payload ->> 'entity_id', payload ->> 'topic_slug') FROM km.jobs"
    " WHERE store_id = :s AND stage = 'regen_pages' AND status = 'queued'"
    " AND COALESCE(payload ->> 'entity_id', payload ->> 'topic_slug') = ANY(:t)"
)
_NONCE_SQL = text("SELECT nextval('km.regen_rerun_seq')")


def enqueue_regen(
    conn: Connection,
    store_id: str,
    entities: Iterable[object],
    citing: Iterable[tuple[object, ...]],
    nonce: int,
) -> int:
    """One ``regen_pages`` job per target (entity pages of ``entities``, the topic page of each concept entity among
    them, and the topic pages in ``citing``), all with the one ``rerun`` nonce, skipping a target that already has a
    queued job IN THIS STORE. Returns the number of jobs inserted. (Moved unchanged from km.pus.delete.)"""
    ids = sorted({str(e) for e in entities})
    targets: list[tuple[str, str]] = [("entity", e) for e in ids]
    if ids:
        for name in conn.execute(_CONCEPTS_SQL, {"s": store_id, "ids": ids}).scalars():
            slug = slugify(str(name))
            if slug:
                targets.append(("topic", slug))
    targets.extend(("topic", str(r[3])) for r in citing if r[1] == "topic" and r[3])
    targets = sorted(set(targets))
    if not targets:
        return 0
    queued = {
        (str(k), str(t))
        for k, t in conn.execute(
            _QUEUED_TARGETS_SQL, {"s": store_id, "t": sorted({t for _, t in targets})}
        ).all()
    }
    inserted = 0
    for kind, target in targets:
        if (kind, target) in queued:
            continue
        key = "entity_id" if kind == "entity" else "topic_slug"
        if enqueue(
            conn,
            "regen_pages",
            doc_id=None,
            payload={"kind": kind, key: target, "rerun": nonce},
            priority=REGEN_PRIORITY,
        ):
            inserted += 1
    return inserted


def _regen_targets(
    conn: Connection, scope: RemovalScope
) -> tuple[set[object], list[tuple[object, ...]]]:
    p = scope_params(scope)
    citing = [tuple(r) for r in conn.execute(_CITING_PAGES_SQL, p)] if scope.claim_ids else []
    kept_lost: set[object] = (
        set(
            conn.execute(
                text(
                    "SELECT entity_id FROM km.entities WHERE store_id = :s AND entity_id = ANY(:lost)"
                ),
                p,
            ).scalars()
        )
        if scope.entity_ids
        else set()
    )
    entity_targets = kept_lost | {r[2] for r in citing if r[1] == "entity" and r[2] is not None}
    return entity_targets, citing


def interim_pages(conn: Connection, scope: RemovalScope) -> RuleResult:
    """Step 9, today's personal behaviour (interim for lane L6's rule, which runs the same endings on this plane,
    AL-6.7): ``regen_pages`` jobs for the pages whose current revision cited a deleted fact and for every KEPT entity
    that lost a fact or a relation (an entity page renders its relations, which carry no claim id). A retired
    entity's page is already gone (:func:`rule_entities`)."""
    _personal(scope)
    assert scope.store is not None
    nonce = int(conn.execute(_NONCE_SQL).scalar_one())
    entity_targets, citing = _regen_targets(conn, scope)
    return RuleResult(
        "pages",
        counts={REGEN_LABEL: enqueue_regen(conn, scope.store, entity_targets, citing, nonce)},
    )


def read_interim_pages(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    """Every regeneration target of the scope has a queued (or since run) ``regen_pages`` job in this store: the
    count of entity targets with none (0 after the rule, until a worker drains them)."""
    entity_targets, _ = _regen_targets(conn, scope)
    if not entity_targets:
        return {"regen_pages.missing": 0}
    return {
        "regen_pages.missing": _count(
            conn,
            "SELECT count(*) FROM unnest(CAST(:t AS text[])) AS t(e) WHERE NOT EXISTS (SELECT 1 FROM km.jobs j"
            " WHERE j.store_id = :s AND j.stage = 'regen_pages' AND j.payload ->> 'entity_id' = t.e)",
            {"s": scope.store, "t": sorted(str(e) for e in entity_targets)},
        )
    }


def rule_stores_mirror(conn: Connection, scope: RemovalScope) -> RuleResult:
    """Step 9: both mirror counters RECOMPUTED, never decremented (CONTRACTS 4.5): ``chunk_count`` = the store's
    retrievable chunks, ``bytes_used`` = the sum of its document bytes."""
    p = _personal(scope)
    conn.execute(
        text(
            "UPDATE km.stores_mirror SET"
            " chunk_count = (SELECT count(*) FROM km.chunks c WHERE c.store_id = :s AND c.retrievable),"
            " bytes_used = (SELECT COALESCE(sum(d.bytes), 0) FROM km.documents d WHERE d.store_id = :s)"
            " WHERE store_id = :s"
        ),
        p,
    )
    return nothing("stores_mirror")


def read_stores_mirror(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    """The two counters equal their recomputation (0 = equal)."""
    return {
        "stores_mirror.stale": _count(
            conn,
            "SELECT count(*) FROM km.stores_mirror m WHERE m.store_id = :s AND (m.bytes_used <>"
            " (SELECT COALESCE(sum(d.bytes), 0) FROM km.documents d WHERE d.store_id = :s)"
            " OR m.chunk_count <> (SELECT count(*) FROM km.chunks c WHERE c.store_id = :s AND c.retrievable))",
            scope_params(scope),
        )
    }


__all__ = [
    "REGEN_LABEL",
    "REGEN_PRIORITY",
    "REPLACED_LABEL",
    "RETIRED_LABEL",
    "enqueue_regen",
    "interim_pages",
    "interim_tensions",
    "retirement_set",
    "rule_entities",
    "tension_set",
]
