"""G-VEC (lane L3b; DESIGN-KG r1.6 1.5.3, 1.11): the description vector's CROSS-SCRIPT neighbours, a candidate only.

THE LIST IS AN INDEX'S ANSWER (entities_desc_hnsw, approximate), so two copies of one store need not give one list. A
recorded rebuild therefore LOGS each list and the test switch REPLAYS it: with a
:class:`~km.graph.contract.replay.ReplaySource` this module queries no index and makes no other list; a miss raises
ReplayMiss there. :class:`GvecCall` is what a recorder logs (lane L9b). The cosine is computed the same way in both modes, from
the two stored vectors by their ids, so that a replayed pair has the recorded score. No embed call in any mode: the query
vector is the entity's stored one."""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Final

from sqlalchemy import Connection, text

from km.graph.contract.fragments import standing_predicate
from km.graph.contract.replay import EntityAddress, ReplaySource, entity_address
from km.graph.link.generators.forms import HUB_DOCUMENTS
from km.graph.link.generators.search import partner_languages
from km.graph.link.generators.sides import Proposal, Side, Sides

__all__ = ["BUDGET", "COSINE_FLOOR", "KEEP", "GvecCall", "cross_script", "founding_address"]

#: [BUDGET] The neighbours kept for one entity (1.5.3 BOUNDS): the list LOGGED for it (GvecCall), so that a replay
#: reads the same 20.
BUDGET: Final = 20
#: Of the logged list only the first KEEP are PROPOSED, the rest counted (g_vec.below_keep): controller ruling D-2277
#: (REVIEW-L3b-code C-2, "log 20, propose the first 5"); a replay cuts the same way.
KEEP: Final = 5
#: How deep into the neighbour list a name in another script is looked for (today's cross_script_ann_probe_k): the
#: nearest neighbours are of the entity's own script.
PROBE_DEPTH: Final = 100
#: [BUDGET] Today's cross_script_ann_cosine.
COSINE_FLOOR: Final = 0.55


@dataclass(frozen=True)
class GvecCall:
    """One neighbour list as it was used: the entity asked about, the ordinal of the call for it, and the list, best
    first. The log's key is (the entity's address, the ordinal), its row the neighbours' addresses (km.graph.contract.replay)."""

    query: uuid.UUID
    ordinal: int
    neighbours: tuple[uuid.UUID, ...]


#: iterative_scan: a merged or retired neighbour must not eat a place of the list (OI-482, km.claims.twin_sweep).
_SETTINGS = text(
    "SELECT set_config('hnsw.ef_search', :ef, true), set_config('hnsw.iterative_scan', 'strict_order', true)"
)
_READ_SETTINGS = text(
    "SELECT current_setting('hnsw.ef_search', true), current_setting('hnsw.iterative_scan', true)"
)
_RESTORE = text(
    "SELECT set_config('hnsw.ef_search', :ef, true), set_config('hnsw.iterative_scan', :scan, true)"
)
_VECTOR_SQL = text(
    "SELECT e.entity_id, CAST(e.description_embedding AS text) AS v FROM km.entities e"
    " WHERE e.entity_id = ANY(CAST(:ids AS uuid[])) AND e.description_embedding IS NOT NULL AND e.description <> ''"
)


def _neighbours_sql(*, terms: bool) -> str:
    return (
        "SELECT e.entity_id FROM km.entities e WHERE e.description_embedding IS NOT NULL AND e.description <> ''"
        f" AND e.merged_into IS NULL AND e.status <> 'merged' AND {standing_predicate('e', include_terms=terms)}"
        " AND e.entity_id <> :q ORDER BY e.description_embedding <=> CAST(:v AS vector) LIMIT :k"
    )


_COSINE_SQL = text(
    "SELECT o.entity_id, 1 - (q.description_embedding <=> o.description_embedding) AS cosine"
    " FROM km.entities q, km.entities o WHERE q.entity_id = :q AND o.entity_id = ANY(CAST(:ids AS uuid[]))"
    " AND q.description_embedding IS NOT NULL AND o.description_embedding IS NOT NULL"
)
#: The place of this document among the entity's, in a rebuild's fixed order of documents (1.11 (ii)): the ordinal of the
#: call. No state is kept between calls: the entity's documents only grow, so a later document gives a later ordinal.
_ORDINAL_SQL = text(
    "SELECT u.entity_id, (SELECT count(DISTINCT m.doc_id) FROM km.entity_mentions m JOIN km.documents d USING (doc_id)"
    "   WHERE m.entity_id = u.entity_id AND (d.ingested_at, d.doc_id) < (t.ingested_at, t.doc_id)) AS ordinal"
    " FROM unnest(CAST(:ids AS uuid[])) AS u(entity_id), km.documents t WHERE t.doc_id = :doc"
)
_FOUNDING_SQL = text(
    "SELECT m.chunk_id, m.surface FROM km.entity_mentions m JOIN km.documents d ON d.doc_id = m.doc_id"
    " JOIN km.chunks c ON c.chunk_id = m.chunk_id WHERE m.entity_id = :e"
    ' ORDER BY d.ingested_at, d.doc_id, c.seq, m.char_start NULLS LAST, m.surface COLLATE "C" LIMIT 1'
)


def founding_address(conn: Connection, entity_id: uuid.UUID) -> EntityAddress | None:
    """The entity's address AS THIS STORE CAN SAY IT: the first of its mentions in the fixed order. It is the recorded
    founding mention of a row that was never merged; only the run's own mint map knows a survivor's (1.11 THE ADDRESSES).
    A wrong address is a miss, and a miss stops the switch: never another list in silence."""
    row = conn.execute(_FOUNDING_SQL, {"e": entity_id}).first()
    return entity_address(founding=(row.chunk_id, row.surface)) if row else None


def _address(conn: Connection, replay: ReplaySource, entity_id: uuid.UUID) -> EntityAddress | None:
    # The contract's ReplaySource resolves an address to an id and not the other way round; lane L9b's source, which holds
    # the run's mint map, is asked first where it can say (the fragment for I-e, handed to lane L1).
    of: Callable[[uuid.UUID], EntityAddress] | None = getattr(replay, "address_of", None)
    return of(entity_id) if of is not None else founding_address(conn, entity_id)


def _cosines(
    conn: Connection, query: uuid.UUID, ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, float]:
    rows = conn.execute(_COSINE_SQL, {"q": query, "ids": sorted(set(ids), key=str)})
    return {
        r.entity_id: float(r.cosine) for r in rows if r.cosine is not None and r.cosine == r.cosine
    }


def _live_list(
    conn: Connection, query: Side, vector: str, sides: Sides, *, terms: bool
) -> tuple[uuid.UUID, ...]:
    """The index's neighbours that are written in another script and may have a cell with the query, above the floor, at
    most :data:`BUDGET`, best first (ties by the fixed order)."""
    params = {"q": query.entity_id, "v": vector, "k": PROBE_DEPTH}
    near = list(conn.execute(text(_neighbours_sql(terms=terms)), params).scalars())
    sides.need(near)
    partners = partner_languages(query.language)
    cosine = _cosines(conn, query.entity_id, near)
    kept: list[tuple[float, Side]] = []
    for e in near:
        side = sides.get(e)
        score = cosine.get(e)
        if side is None or side.key is None or score is None or score < COSINE_FLOOR:
            continue
        if side.language in partners and side.scripts and side.scripts != query.scripts:
            kept.append((score, side))
    kept.sort(key=lambda x: (-x[0], x[1].order))
    return tuple(s.entity_id for _c, s in kept[:BUDGET])


def cross_script(
    conn: Connection,
    doc_id: uuid.UUID,
    queries: Sequence[Side],
    sides: Sides,
    dropped: Counter[str],
    calls: list[GvecCall],
    *,
    terms: bool,
    replay: ReplaySource | None = None,
) -> Iterator[Proposal]:
    """G-VEC for the document's entities. ``calls`` receives every list as used. With ``replay`` each list is the logged
    one and the index is not queried."""
    asked = [s for s in queries if s.scripts and s.key is not None]
    hubs = [s for s in asked if s.n_documents > HUB_DOCUMENTS]
    dropped["g_vec.hub"] += len(hubs)
    asked = [s for s in asked if s.n_documents <= HUB_DOCUMENTS]
    if not asked:
        return
    ids = [s.entity_id for s in asked]
    vectors = {r.entity_id: r.v for r in conn.execute(_VECTOR_SQL, {"ids": ids})}
    ordinals = {
        r.entity_id: int(r.ordinal) for r in conn.execute(_ORDINAL_SQL, {"ids": ids, "doc": doc_id})
    }
    dropped["g_vec.no_vector"] += len(asked) - len(vectors)
    before = None
    if replay is None and vectors:
        before = conn.execute(_READ_SETTINGS).one()
        conn.execute(_SETTINGS, {"ef": str(2 * PROBE_DEPTH)})
    for s in sorted(asked, key=lambda x: x.order):
        if s.entity_id not in vectors:
            continue
        ordinal = ordinals.get(s.entity_id, 0)
        if replay is None:
            found = _live_list(conn, s, vectors[s.entity_id], sides, terms=terms)
        else:
            address = _address(conn, replay, s.entity_id)
            logged = replay.gvec_candidates(address or "", ordinal)
            found = tuple(replay.resolve_address(a) for a in logged)
            sides.need(found)
        calls.append(GvecCall(s.entity_id, ordinal, found))
        dropped["g_vec.below_keep"] += len(found[KEEP:])
        found = found[:KEEP]
        cosine = _cosines(conn, s.entity_id, found) if found else {}
        for e in found:
            other = sides.get(e)
            if s.key is not None and other is not None and other.key is not None:
                score = cosine.get(e, 0.0)
                yield Proposal("g_vec", s.entity_id, e, score, frozenset({s.key, other.key}))
    if before is not None:
        conn.execute(_RESTORE, {"ef": before[0] or "40", "scan": before[1] or "off"})
