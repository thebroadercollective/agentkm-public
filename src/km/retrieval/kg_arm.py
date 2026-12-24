"""Knowledge-graph arm, part 2 — admitted entities -> the arm's chunks (session 111 lane r3; RD C.3/C.4/C.5).

For the admitted entities E (``km.retrieval.kg_match``): live claims (``superseded_by IS NULL``) -> their chunks, eligible
only when ``chunks.retrievable``, the document is active/degraded and the chunk is not a graphic-drop marker; at most
``per_entity_doc_cap`` chunks per (entity, document) (by claims-in-chunk desc, chunk_id) so the arm spreads across
documents; ONE relation hop — a relation touching e contributes its OWN chunk (``relations.chunk_id``, NOT NULL by schema)
at ``relation_weight``, the neighbour entity is never expanded (the explosion guard).

    score(chunk) = sum_e  match(e) x w_status(e) x damp(df(e)) x log(1 + n_claims(e, chunk))
    damp(df) = 1 / log2(2 + df)     (1 when damping is off)      w_status: active w_active, provisional w_provisional

A relation contribution counts as n_claims = 1 times ``relation_weight``. The top ``quota`` chunks (score desc, chunk_id)
become the arm, rank 1..n. EVERY hit records its entity's status (R-110-13). Runs in the CALLER's read transaction.

H-MAP (K3 lane L7; DESIGN-KG r1.6 1.10.2): with ``KgParams.link`` on, the arm is THE MAP ARM: a linked entity's passages
through the entity-to-passage map, i.e. the chunks that NAME it (km.entity_mentions, ``via = 'mention'``), that hold its
live, visible facts (``via = 'claim'``) or that hold one of its relations whose far end has standing (``via = 'relation'``,
at ``relation_weight``). The per-(entity, document) cap and the score above are kept; a mention counts like one fact. The
chunk-level filters are the same (retrievable, active / degraded document, not a graphic-drop marker). Its quota is
[graph.retrieval].map_quota: its places ADD to the one rerank call (the union pool), where a passage that does not answer
loses its place like any other.

F-3 (DESIGN-KG r1.6 1.10.1): with the link on, ONE hop from each linked entity over km.relations to the far ends that
stand (the standing predicate on the far end; the relation's passage retrievable), most relations first, at most
``neighbours_max`` per linked entity, each passing the specificity rule (1 <= df < hub_df, the link's counts): their
passages (the chunks that name them and hold their facts; never their own relations: one hop) join the map arm at
``relation_weight`` (``via = 'neighbour'``), and their pages follow the link's (km.retrieval.router). The neighbour is
never expanded further (the explosion guard).
"""

from __future__ import annotations

import math
import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import text

from km.graph.contract.fragments import hide_predicate, standing_predicate
from km.retrieval.kg_match import (
    DEFAULT_PARAMS,
    ROUTE_BRIDGE,
    EntityMatch,
    KgParams,
    match_entities,
)
from km.retrieval.types import ArmCandidate

__all__ = ["KgArmResult", "KgHit", "expand", "run_kg_arm"]


@dataclass(frozen=True)
class KgHit:
    """One (chunk, entity) contribution — the trace's per-hit record."""

    chunk_id: UUID
    entity_id: UUID
    status: str
    routes: tuple[str, ...]
    df: int
    contribution: float
    via: str  # 'claim' | 'relation'


@dataclass(frozen=True)
class KgArmResult:
    candidates: list[ArmCandidate]  # rank-ordered, len <= quota
    hits: tuple[KgHit, ...]  # contributions to the SELECTED candidates only
    matches: tuple[EntityMatch, ...]  # every candidate entity with its verdict
    timings_ms: dict[str, float] = field(default_factory=dict)
    #: the ORIGINAL question's text embedding the arm used — the router reuses it (no second embed of the same string).
    qvec_text: tuple[float, ...] | None = field(default=None, repr=False, compare=False)
    #: session 112 lane r3b: the cross-script bridge's counts (km.retrieval.kg_bridge stats + rejected_by_df_n) when a
    #: bridge carrying ``stats`` ran; None otherwise (the lever-off trace keeps its shape). Counts only, never strings.
    bridge: dict[str, Any] | None = None
    #: K3 lane L7 F-3: the far ends one relation away from the linked entities (THE LINK only; () otherwise)
    neighbours: tuple[UUID, ...] = ()

    @property
    def admitted(self) -> tuple[EntityMatch, ...]:
        return tuple(m for m in self.matches if m.admitted)


_EXPAND_SQL = text(
    f"""
WITH ent AS (SELECT unnest(CAST(:ids AS uuid[])) AS entity_id),
cl AS (
  SELECT c.entity_id, c.doc_id, c.chunk_id, count(*) AS n_claims
    FROM km.claims c JOIN ent USING (entity_id)
    JOIN km.chunks ch ON ch.chunk_id = c.chunk_id
    JOIN km.documents d ON d.doc_id = ch.doc_id
   WHERE c.superseded_by IS NULL AND {hide_predicate("c")} AND ch.retrievable AND NOT ch.graphic_dropped
     AND d.status IN ('active', 'degraded')
   GROUP BY c.entity_id, c.doc_id, c.chunk_id),
ranked AS (
  SELECT cl.*, row_number() OVER (PARTITION BY cl.entity_id, cl.doc_id
                                  ORDER BY cl.n_claims DESC, cl.chunk_id) AS rn
    FROM cl)
SELECT 'claim' AS via, entity_id, chunk_id, n_claims FROM ranked WHERE rn <= :cap
UNION ALL
SELECT DISTINCT 'relation' AS via, ent.entity_id, r.chunk_id, 1 AS n_claims
  FROM ent JOIN km.relations r ON ent.entity_id IN (r.subj_id, r.obj_id)
  JOIN km.chunks ch ON ch.chunk_id = r.chunk_id
  JOIN km.documents d ON d.doc_id = ch.doc_id
 WHERE :rel AND ch.retrievable AND NOT ch.graphic_dropped AND d.status IN ('active', 'degraded')
"""
)


#: H-MAP (module docstring): the map arm's passages of the linked entities. Facts and mentions are pooled per (entity,
#: document, chunk) before the per-(entity, document) cap; a relation's chunk joins when its FAR end passes the standing
#: predicate (a TRAVERSAL reader, DESIGN-KG 1.2).
_MAP_SQL = text(
    f"""
WITH ent AS (SELECT unnest(CAST(:ids AS uuid[])) AS entity_id),
src AS (
  SELECT c.entity_id, c.doc_id, c.chunk_id, 'claim' AS via
    FROM km.claims c JOIN ent USING (entity_id)
   WHERE c.superseded_by IS NULL AND {hide_predicate("c")}
  UNION ALL
  SELECT m.entity_id, m.doc_id, m.chunk_id, 'mention' AS via
    FROM km.entity_mentions m JOIN ent USING (entity_id)),
cl AS (
  SELECT s.entity_id, s.doc_id, s.chunk_id, count(*) AS n_claims,
         CASE WHEN bool_or(s.via = 'claim') THEN 'claim' ELSE 'mention' END AS via
    FROM src s
    JOIN km.chunks ch ON ch.chunk_id = s.chunk_id
    JOIN km.documents d ON d.doc_id = ch.doc_id
   WHERE ch.retrievable AND NOT ch.graphic_dropped AND d.status IN ('active', 'degraded')
   GROUP BY s.entity_id, s.doc_id, s.chunk_id),
ranked AS (
  SELECT cl.*, row_number() OVER (PARTITION BY cl.entity_id, cl.doc_id
                                  ORDER BY cl.n_claims DESC, cl.chunk_id) AS rn
    FROM cl)
SELECT via, entity_id, chunk_id, n_claims FROM ranked WHERE rn <= :cap
UNION ALL
SELECT DISTINCT 'relation' AS via, ent.entity_id, r.chunk_id, 1 AS n_claims
  FROM ent JOIN km.relations r ON ent.entity_id IN (r.subj_id, r.obj_id)
  JOIN km.entities far ON far.entity_id = CASE WHEN r.subj_id = ent.entity_id THEN r.obj_id ELSE r.subj_id END
   AND far.merged_into IS NULL AND {standing_predicate("far")}
  JOIN km.chunks ch ON ch.chunk_id = r.chunk_id
  JOIN km.documents d ON d.doc_id = ch.doc_id
 WHERE :rel AND ch.retrievable AND NOT ch.graphic_dropped AND d.status IN ('active', 'degraded')
"""
)


#: F-3: the far ends one relation away from the linked entities that stand (module docstring), most relations first.
_NEIGHBOURS_SQL = text(
    f"""
WITH ent AS (SELECT unnest(CAST(:ids AS uuid[])) AS entity_id)
SELECT ent.entity_id AS via_id, far.entity_id AS far_id, count(*) AS n_rel
  FROM ent JOIN km.relations r ON ent.entity_id IN (r.subj_id, r.obj_id)
  JOIN km.entities far ON far.entity_id = CASE WHEN r.subj_id = ent.entity_id THEN r.obj_id ELSE r.subj_id END
   AND far.merged_into IS NULL AND {standing_predicate("far")}
  JOIN km.chunks ch ON ch.chunk_id = r.chunk_id
  JOIN km.documents d ON d.doc_id = ch.doc_id
 WHERE ch.retrievable AND NOT ch.graphic_dropped AND d.status IN ('active', 'degraded')
   AND far.entity_id <> ALL(CAST(:ids AS uuid[]))
 GROUP BY ent.entity_id, far.entity_id
 ORDER BY ent.entity_id, n_rel DESC, far.entity_id
"""
)


def neighbours(
    conn, admitted: Sequence[EntityMatch], params: KgParams
) -> dict[UUID, tuple[EntityMatch, int]]:
    """F-3: far end -> (the linked entity it was reached from, its df), in hop order (module docstring)."""
    ents = {m.entity_id: m for m in admitted if m.admitted}
    if not params.link or not params.relation_hop or not ents or params.neighbours_max <= 0:
        return {}
    from km.retrieval.kg_match import _LINK_DF_SQL

    per_via: dict[UUID, int] = defaultdict(int)
    order: dict[UUID, EntityMatch] = {}
    for r in conn.execute(_NEIGHBOURS_SQL, {"ids": [str(e) for e in ents]}).all():
        if per_via[r.via_id] >= params.neighbours_max or r.far_id in order:
            continue
        per_via[r.via_id] += 1
        order[r.far_id] = ents[r.via_id]
    if not order:
        return {}
    df = {
        r.entity_id: int(r.df)
        for r in conn.execute(_LINK_DF_SQL, {"ids": [str(f) for f in order]}).all()
    }
    return {f: (via, df.get(f, 0)) for f, via in order.items() if 1 <= df.get(f, 0) < params.hub_df}


def _weight(m: EntityMatch, params: KgParams) -> float:
    w = params.w_provisional if m.status == "provisional" else params.w_active
    damp = 1.0 / math.log2(2 + m.df) if params.damping else 1.0
    return m.match * w * damp


def expand(
    conn,
    admitted: Sequence[EntityMatch],
    params: KgParams = DEFAULT_PARAMS,
    *,
    hop: dict[UUID, tuple[EntityMatch, int]] | None = None,
) -> tuple[list[ArmCandidate], tuple[KgHit, ...]]:
    """Admitted entities -> (rank-ordered candidates, hits of the selected candidates). ``hop`` (F-3, the link only):
    the neighbours' passages join at ``relation_weight``."""
    ents = {m.entity_id: m for m in admitted if m.admitted}
    if not ents:
        return [], ()
    rows = conn.execute(
        _MAP_SQL if params.link else _EXPAND_SQL,
        {
            "ids": [str(e) for e in ents],
            "cap": params.per_entity_doc_cap,
            "rel": params.relation_hop,
        },
    ).all()
    score: dict[UUID, float] = defaultdict(float)
    hits: dict[UUID, list[KgHit]] = defaultdict(list)
    for r in rows:
        m = ents[r.entity_id]
        base = _weight(m, params) * math.log(1 + int(r.n_claims))
        c = base * (params.relation_weight if r.via == "relation" else 1.0)
        score[r.chunk_id] += c
        hits[r.chunk_id].append(
            KgHit(
                chunk_id=r.chunk_id,
                entity_id=m.entity_id,
                status=m.status,
                routes=m.routes,
                df=m.df,
                contribution=c,
                via=r.via,
            )
        )
    if hop:
        for r in conn.execute(
            _MAP_SQL,
            {"ids": [str(f) for f in hop], "cap": params.per_entity_doc_cap, "rel": False},
        ).all():
            via, df = hop[r.entity_id]
            c = _weight(via, params) * params.relation_weight * math.log(1 + int(r.n_claims))
            score[r.chunk_id] += c
            hits[r.chunk_id].append(
                KgHit(
                    chunk_id=r.chunk_id,
                    entity_id=r.entity_id,
                    status=via.status,
                    routes=("neighbour",),
                    df=df,
                    contribution=c,
                    via="neighbour",
                )
            )
    order = sorted(score.items(), key=lambda kv: (-kv[1], str(kv[0])))
    if params.quota is not None:
        order = order[: params.quota]
    cands = [ArmCandidate(chunk_id=cid, score=s, rank=i + 1) for i, (cid, s) in enumerate(order)]
    sel = tuple(h for cid, _s in order for h in sorted(hits[cid], key=lambda h: str(h.entity_id)))
    return cands, sel


def run_kg_arm(
    conn,
    queries: Sequence[str],
    qvec: Sequence[float] | None,
    params: KgParams = DEFAULT_PARAMS,
    *,
    bridge: Callable[[object, list[EntityMatch]], list[EntityMatch]] | None = None,
) -> KgArmResult:
    """match_entities + expand, timed. ``queries[0]`` is the original question (never replaced)."""
    t0 = time.perf_counter()
    matches = match_entities(conn, queries, qvec, params, bridge=bridge)
    t1 = time.perf_counter()
    # F-3 (THE LINK only): the one-hop neighbours, for the map arm's passages and the router's pages
    hop = neighbours(conn, matches, params) if params.link else {}
    # THE LINK with no map places (map_quota 0) hands over its entities only: no passage is expanded
    if params.link and params.quota == 0:
        cands, hits = [], ()
    else:
        cands, hits = expand(conn, matches, params, **({"hop": hop} if hop else {}))
    t2 = time.perf_counter()
    timings = {"kg_match": (t1 - t0) * 1000.0, "kg_expand": (t2 - t1) * 1000.0}
    bridge_rec: dict[str, Any] | None = None
    stats = getattr(bridge, "stats", None) if bridge is not None else None
    if isinstance(stats, dict) and stats:
        bridge_rec = {k: v for k, v in stats.items() if k != "ms"}
        bridge_rec["rejected_by_df_n"] = sum(
            1 for m in matches if m.routes == (ROUTE_BRIDGE,) and not m.admitted
        )
        if "ms" in stats:
            timings["kg_bridge"] = float(stats["ms"])
    return KgArmResult(
        candidates=cands,
        hits=hits,
        matches=tuple(matches),
        timings_ms=timings,
        qvec_text=tuple(qvec) if qvec is not None else None,
        bridge=bridge_rec,
        neighbours=tuple(hop),
    )
