"""Browse/graph/search backend endpoints (Wave 6a Task A2a; Design §8, FR-K6/K7).

Read-only surface over the entity/relation/tension store powering the Browse UI
(invariant 2 — nothing here writes a claim, page, or entity; `require_user` is enough
for every route):

* ``GET /entities?q=&entity_class?=&limit=`` — bounded ``pg_trgm`` search/list over
  ``canonical_name``, the aliases and their romanised forms, active-status filtered, ``claim_count DESC``.
* ``GET /entities/{id}``            — header (name/class/type/description/identifiers/
  claim_count/status) + ``page_id`` if an entity page is PUBLISHED (``current_rev > 0``: a page taken off is none, here
  and in the graph's ``has_page``; ``km.api.entity_view`` is what such an entity opens to); ``survivor_id`` for a merged
  one, so that a link written before the merge opens the thing that holds its content now.
* ``GET /entities/{id}/graph?hops=`` — 1–2 hop neighborhood (nodes + edges), SQL-level
  bounded (see below).
* ``GET /entities/{id}/tensions``   — per-entity **open** tensions (``status = 'open'``,
  excluding the ``dismissed_spurious`` verdict), burn-in gated to ``visibility = 'user'``
  (FR-E3, invariant 3 — mirrors ``km.retrieval.synth_select._user_visible_tensions``'s
  ``visibility = 'user' AND status = 'open' AND NOT dismissed_spurious`` filter; this
  route is ``require_user`` so it must never leak ``visibility = 'admin'`` tensions, and a
  resolved/acknowledged/irreconcilable tension — ``resolve()`` sets ``status='resolved'``
  but leaves ``visibility='user'`` — must never surface as a live per-entity tension),
  impact DESC. Empty while ``[contradiction] user_visible`` is false (R-133-10,
  ``km.common.tension_levers``).

**Graph OOM bounding (Global constraint 8 / invariant 8, 16 GB LXC OOM discipline).**
A high-degree hub entity (10⁴–10⁵+ relations) must NEVER have its full edge set
materialized then truncated in Python — that is exactly the shape of query that fires
the cgroup OOM killer and restarts the whole Postgres cluster (CLAUDE.md "LXC quirk").
So every relations fetch here carries a SQL-level ``LIMIT`` keyed off
``km.toml [browse]``:

* The 1-hop fetch is TWO index-aligned legs — ``WHERE subj_id = :e LIMIT
  graph_max_edges + 1`` and ``WHERE obj_id = :e LIMIT graph_max_edges + 1`` — merged and
  deduped in Python (see ``_fetch_edges``). Each leg matches its serving index
  (``relations_subj_idx``/``relations_obj_idx``) EXACTLY with no cross-column sort. **What
  makes this OOM-safe is the absence of an ``ORDER BY``: with no sort key the plan streams
  rows one-by-one and stops the moment ``LIMIT`` is satisfied, so peak memory is constant
  (~``cap + 1`` rows) regardless of a hub's true degree — never a Sort-before-Limit that
  would first materialize the whole hub edge set (the OOM shape a single ``subj_id = :e OR
  obj_id = :e ORDER BY relation_id`` would have forced).** The ``LIMIT``'s *early
  short-circuit* of the index scan (bounding how many index entries are even walked) is a
  latency optimization that only holds for rows that SURVIVE the ``ch.retrievable`` /
  ``d.status = ANY(:statuses)`` join filters: a hub all of whose edges are backed by
  non-retrievable chunks or inactive/quarantined docs yields no surviving rows, so the
  ``LIMIT`` is never reached and the leg walks the hub's full index-entry list — a latency
  cliff, NOT an OOM (streaming keeps memory flat throughout). The ``+1`` is the standard
  "did we clip" probe — the merged distinct count ``> cap`` means truncated, so no second
  COUNT query is needed.
* The 2-hop expansion issues the SAME per-node-bounded query once per hop-1 frontier
  node (at most ``graph_max_nodes`` queries, each individually capped at
  ``graph_max_edges + 1`` rows) — never a join/union that could multiply a hub's
  fan-out unbounded. Accumulation stops the instant the combined edge set reaches the
  cap, so a remaining frontier node's query is skipped entirely once the response is
  already full.
* Node growth is capped at ``graph_max_nodes`` the same way (checked before each new
  neighbor is admitted); any edge whose far endpoint didn't make the node cut is
  dropped from the final edge list (no dangling edges referencing an absent node).

``truncated=true`` is set the moment ANY of the above caps clip. All three ``[browse]``
keys are read from ``km.toml`` (not admin-editable — a cap edit is a restart, not a
runtime knob, consistent with the "do not invent others" pinned-config note).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.engine import Connection

from km.api.auth import UserCtx
from km.api.deps import Scope, request_engine, require_scope, require_scope_user
from km.common import tension_levers
from km.common.config import cfg_value
from km.graph.contract.fragments import standing_predicate

router = APIRouter(tags=["entities"])

#: Relations backed by a non-retrievable chunk or an inactive/quarantined document are
#: excluded from the graph — mirrors km.synth.project._relations' M15 filter exactly.
_ACTIVE_DOC_STATUSES = ("active", "degraded")

_ENTITY_CLASSES = ("reference", "instance")  # km.plane enum values


# ---------------------------------------------------------------------------
# response models (pydantic at the boundary)
# ---------------------------------------------------------------------------
class EntitySummary(BaseModel):
    entity_id: str
    canonical_name: str
    entity_class: str
    entity_type: str
    claim_count: int


class EntityHeader(BaseModel):
    entity_id: str
    canonical_name: str
    entity_class: str
    entity_type: str
    description: str
    identifiers: dict
    claim_count: int
    status: str
    page_id: str | None
    #: a merged entity: the one that holds its content now, at the end of the chain (OI-1390)
    survivor_id: str | None


class GraphNode(BaseModel):
    entity_id: str
    canonical_name: str
    entity_class: str
    entity_type: str
    claim_count: int
    has_page: bool


class GraphEdge(BaseModel):
    subj_id: str
    obj_id: str
    predicate: str
    quote: str
    extraction_conf: float


class GraphView(BaseModel):
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    truncated: bool


class TensionSummary(BaseModel):
    tension_id: str
    ttype: str
    status: str
    visibility: str
    impact: float
    entity_ids: list[str]
    engine_rationale: str
    created_at: datetime | None


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------
def _browse_caps() -> tuple[int, int, int]:
    """(graph_max_nodes, graph_max_edges, graph_default_hops) from km.toml [browse].

    Lazy import of ``km.api.app.load_config`` (test-patchable seam; same pattern as
    ``km.api.auth._auth_cfg``) — defaults mirror the pinned values so a missing
    section degrades safely rather than 500ing.
    """
    from km.api.app import load_config

    toml = load_config().toml
    return (
        int(cfg_value(toml, "browse.graph_max_nodes", default=60)),
        int(cfg_value(toml, "browse.graph_max_edges", default=200)),
        int(cfg_value(toml, "browse.graph_default_hops", default=1)),
    )


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _escape_ilike(q: str) -> str:
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _entity_exists(conn: Connection, entity_id: uuid.UUID) -> bool:
    return (
        conn.execute(
            text("SELECT 1 FROM km.entities WHERE entity_id = :e"), {"e": entity_id}
        ).scalar_one_or_none()
        is not None
    )


# Two SEPARATE, index-aligned legs — one per direction — instead of a single
# ``subj_id = :e OR obj_id = :e`` with a cross-column ``ORDER BY relation_id``.
# The old shape forced the planner to either Sort-before-Limit (materializing the
# FULL hub edge set of wide ``quote`` rows before the LIMIT clipped — the mega-hub
# OOM the module docstring promises never happens) or pkey-scan with a residual
# filter that walks a large fraction of ``relations`` for sparse nodes. Each leg
# below matches its serving index EXACTLY (``relations_subj_idx`` / ``relations_obj_idx``,
# migration 0001) with NO cross-column sort. OOM-safety comes from that MISSING ``ORDER BY``:
# with no sort key the plan streams rows row-by-row and halts as soon as ``LIMIT`` is met, so
# peak memory is ~``cap + 1`` rows per leg regardless of a hub's true degree (no
# Sort-before-Limit materialization). The LIMIT's *early short-circuit* of the index scan
# only bounds the index-entry walk for rows that SURVIVE the ``ch.retrievable`` /
# ``d.status = ANY(:statuses)`` join filters: a hub whose edges are all non-retrievable /
# inactive yields no surviving rows, so the LIMIT is never reached and the leg walks the
# hub's full index-entry list — a latency cliff, not an OOM. The two legs are
# merged/deduped/clipped in Python.
_EDGE_SQL_SUBJ = text(
    "SELECT r.relation_id, r.subj_id, r.obj_id, r.predicate, r.quote, r.extraction_conf"
    " FROM km.relations r"
    " JOIN km.chunks ch ON ch.chunk_id = r.chunk_id AND ch.retrievable"
    " JOIN km.documents d ON d.doc_id = r.doc_id AND d.status = ANY(:statuses)"
    " WHERE r.subj_id = :e"
    " LIMIT :lim"
)
_EDGE_SQL_OBJ = text(
    "SELECT r.relation_id, r.subj_id, r.obj_id, r.predicate, r.quote, r.extraction_conf"
    " FROM km.relations r"
    " JOIN km.chunks ch ON ch.chunk_id = r.chunk_id AND ch.retrievable"
    " JOIN km.documents d ON d.doc_id = r.doc_id AND d.status = ANY(:statuses)"
    " WHERE r.obj_id = :e"
    " LIMIT :lim"
)


def _fetch_edges(conn: Connection, node_id: uuid.UUID, cap: int) -> tuple[list[dict], bool]:
    """Edge rows touching ``node_id`` (retrievable-chunk + active-doc filtered), capped at
    ``cap``. Runs the two index-bounded legs (outgoing = ``subj_id``, incoming = ``obj_id``),
    each fetching ``cap + 1`` rows so a hub never streams more than ``2 * (cap + 1)`` rows out
    of Postgres no matter its true degree. The legs are merged and deduped by ``relation_id``
    (a self-loop ``subj_id = obj_id = :e`` matches both), ordered by ``relation_id`` for a
    stable result, then clipped to ``cap``. Clipping is detected from the merged set alone
    (``> cap``) — no second COUNT(*) round trip, preserving the ``cap + 1`` probe semantics."""
    params = {"e": node_id, "statuses": list(_ACTIVE_DOC_STATUSES), "lim": cap + 1}
    by_rel: dict = {}
    for sql in (_EDGE_SQL_SUBJ, _EDGE_SQL_OBJ):
        for r in conn.execute(sql, params).mappings():
            by_rel.setdefault(r["relation_id"], dict(r))
    merged = sorted(by_rel.values(), key=lambda r: r["relation_id"])
    clipped = len(merged) > cap
    return merged[:cap], clipped


def _build_graph(
    conn: Connection, center_id: uuid.UUID, hops: int, max_nodes: int, max_edges: int
) -> tuple[list[uuid.UUID], list[dict], bool]:
    """Bounded 1- or 2-hop BFS. Every Postgres round trip is capped (see module
    docstring); node/edge growth is capped in Python over an already-bounded row set —
    NEVER over a raw fetch-everything result."""
    truncated = False
    edges: dict[uuid.UUID, dict] = {}
    node_order: list[uuid.UUID] = [center_id]
    seen = {center_id}

    def add_edges(rows: list[dict], origin: uuid.UUID) -> None:
        nonlocal truncated
        for row in rows:
            if len(edges) >= max_edges:
                truncated = True
                return
            edges.setdefault(row["relation_id"], row)
            other = row["obj_id"] if row["subj_id"] == origin else row["subj_id"]
            if other not in seen:
                if len(node_order) >= max_nodes:
                    truncated = True
                    continue
                seen.add(other)
                node_order.append(other)

    rows, clipped = _fetch_edges(conn, center_id, max_edges)
    truncated = truncated or clipped
    add_edges(rows, center_id)

    if hops >= 2:
        frontier = list(node_order[1:])  # snapshot hop-1 neighbors before hop-2 growth
        for nid in frontier:
            if len(edges) >= max_edges:
                truncated = True
                break  # response is already full — skip the remaining per-node queries
            rows, clipped = _fetch_edges(conn, nid, max_edges)
            truncated = truncated or clipped
            add_edges(rows, nid)

    # Drop any edge whose far endpoint didn't make the node cut (node-cap truncation) —
    # the graph returned to the client must never reference an absent node.
    kept_nodes = set(node_order)
    final_edges = [
        e for e in edges.values() if e["subj_id"] in kept_nodes and e["obj_id"] in kept_nodes
    ]
    if len(final_edges) < len(edges):
        truncated = True
    return node_order, final_edges, truncated


def _fetch_nodes(
    conn: Connection, node_ids: list[uuid.UUID], cap: int, centre: uuid.UUID | None = None
) -> list[dict]:
    """Entity rows for an explicit, already-bounded id list (``LIMIT`` here is
    defensive — the list itself is never longer than ``graph_max_nodes``).

    K3 lane L2 (DESIGN-KG 1.2 TRAVERSAL): a FAR END reached through a relation is shown only when it passes the standing
    predicate (no holder, no retired row); the ``centre`` was asked for by its id and is exempt."""
    if not node_ids:
        return []
    rows = (
        conn.execute(
            text(
                "SELECT e.entity_id, e.canonical_name, e.entity_class::text AS entity_class,"
                " e.entity_type, e.claim_count, (p.page_id IS NOT NULL) AS has_page"
                " FROM km.entities e"
                " LEFT JOIN km.pages p ON p.entity_id = e.entity_id AND p.kind = 'entity' AND p.current_rev > 0"
                " WHERE e.entity_id = ANY(:ids)"
                f" AND (e.entity_id = CAST(:centre AS uuid) OR {standing_predicate('e')})"
                " LIMIT :lim"
            ),
            {"ids": list(node_ids), "lim": cap, "centre": str(centre) if centre else None},
        )
        .mappings()
        .all()
    )
    by_id = {r["entity_id"]: dict(r) for r in rows}
    # Concurrently-deleted entities (rare) are silently dropped rather than 500ing.
    return [by_id[n] for n in node_ids if n in by_id]


def _like(column: str) -> str:
    return f"{column} % :q OR {column} ILIKE :pat ESCAPE '\\'"


# ---------------------------------------------------------------------------
# GET /entities?q=&entity_class?=&limit=
# ---------------------------------------------------------------------------
@router.get("/entities")
def search_entities(
    user: Annotated[UserCtx, Depends(require_scope_user)],
    q: str = "",
    entity_class: str | None = None,
    limit: int = Query(20, ge=1, le=100),
) -> list[EntitySummary]:
    if entity_class is not None and entity_class not in _ENTITY_CLASSES:
        raise HTTPException(
            status_code=422,
            detail=f"unknown entity_class {entity_class!r}; valid: {sorted(_ENTITY_CLASSES)}",
        )
    where = ["status = 'active'"]  # merged/provisional excluded (router.py's search convention)
    where.append(standing_predicate("e"))  # K3 lane L2 (DESIGN-KG 1.2): no holder, no retired row
    params: dict = {"limit": limit}
    q_stripped = q.strip()
    if q_stripped:
        # pg_trgm `%` (similarity-threshold operator) catches fuzzy/typo matches;
        # ILIKE catches exact substrings the trigram threshold would miss on short
        # queries — both are bounded by the outer LIMIT, no ORDER BY score (Fixed
        # interfaces pins claim_count DESC as the order key, not similarity).
        # A name stands in its own script (OI-1395): what is typed in Latin letters finds a Cyrillic name by its
        # romanised aliases, and what is typed in Russian a thing of a Latin name by its Russian one. A union of ids, so
        # that each arm reads its own trigram index.
        where.append(
            f"e.entity_id IN (SELECT n.entity_id FROM km.entities n WHERE {_like('n.canonical_name')}"
            f" UNION SELECT a.entity_id FROM km.entity_aliases a WHERE {_like('a.alias')}"
            f" OR {_like('a.alias_translit')}"
            f" OR {_like('a.alias_translit_en')})"
        )
        params["q"] = q_stripped
        params["pat"] = f"%{_escape_ilike(q_stripped)}%"
    if entity_class is not None:
        where.append("entity_class = CAST(:ec AS km.plane)")
        params["ec"] = entity_class
    clause = " AND ".join(where)
    sql = (
        "SELECT entity_id, canonical_name, entity_class::text AS entity_class,"
        " entity_type, claim_count"
        f" FROM km.entities e WHERE {clause}"
        " ORDER BY claim_count DESC, canonical_name LIMIT :limit"
    )
    with request_engine().connect() as conn:
        rows = conn.execute(text(sql), params).mappings().all()
    return [
        EntitySummary(
            entity_id=str(r["entity_id"]),
            canonical_name=r["canonical_name"],
            entity_class=r["entity_class"],
            entity_type=r["entity_type"],
            claim_count=r["claim_count"],
        )
        for r in rows
    ]


# ---------------------------------------------------------------------------
# GET /entities/{entity_id}
# ---------------------------------------------------------------------------
@router.get("/entities/{entity_id}")
def get_entity(
    entity_id: uuid.UUID, user: Annotated[UserCtx, Depends(require_scope_user)]
) -> EntityHeader:
    with request_engine().connect() as conn:
        row = (
            conn.execute(
                text(
                    "SELECT e.entity_id, e.canonical_name,"
                    " e.entity_class::text AS entity_class, e.entity_type, e.description,"
                    " e.identifiers, e.claim_count, e.status, p.page_id,"
                    " (WITH RECURSIVE up AS (SELECT e.merged_into AS id"
                    "   UNION SELECT x.merged_into FROM km.entities x JOIN up ON x.entity_id = up.id)"
                    "  SELECT x.entity_id FROM up JOIN km.entities x ON x.entity_id = up.id"
                    "   WHERE x.merged_into IS NULL AND x.status <> 'merged') AS survivor_id"
                    " FROM km.entities e"
                    " LEFT JOIN km.pages p ON p.entity_id = e.entity_id AND p.kind = 'entity' AND p.current_rev > 0"
                    " WHERE e.entity_id = :e"
                ),
                {"e": entity_id},
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        raise HTTPException(status_code=404, detail=f"unknown entity {entity_id}")
    return EntityHeader(
        entity_id=str(row["entity_id"]),
        canonical_name=row["canonical_name"],
        entity_class=row["entity_class"],
        entity_type=row["entity_type"],
        description=row["description"],
        identifiers=row["identifiers"] or {},
        claim_count=row["claim_count"],
        status=row["status"],
        page_id=None if row["page_id"] is None else str(row["page_id"]),
        survivor_id=None if row["survivor_id"] is None else str(row["survivor_id"]),
    )


# ---------------------------------------------------------------------------
# GET /entities/{entity_id}/graph?hops=1|2
# ---------------------------------------------------------------------------
@router.get("/entities/{entity_id}/graph")
def entity_graph(
    entity_id: uuid.UUID,
    user: Annotated[UserCtx, Depends(require_scope_user)],
    hops: Annotated[int | None, Query(ge=1, le=2)] = None,
) -> GraphView:
    max_nodes, max_edges, default_hops = _browse_caps()
    effective_hops = hops if hops is not None else default_hops
    with request_engine().connect() as conn:
        if not _entity_exists(conn, entity_id):
            raise HTTPException(status_code=404, detail=f"unknown entity {entity_id}")
        node_ids, edge_rows, truncated = _build_graph(
            conn, entity_id, effective_hops, max_nodes, max_edges
        )
        node_rows = _fetch_nodes(conn, node_ids, max_nodes, centre=entity_id)
    shown = {r["entity_id"] for r in node_rows}
    # K3 lane L2: an edge whose far end is not shown (a holder or a retired row) goes with it.
    edge_rows = [r for r in edge_rows if r["subj_id"] in shown and r["obj_id"] in shown]
    nodes = [
        GraphNode(
            entity_id=str(r["entity_id"]),
            canonical_name=r["canonical_name"],
            entity_class=r["entity_class"],
            entity_type=r["entity_type"],
            claim_count=r["claim_count"],
            has_page=r["has_page"],
        )
        for r in node_rows
    ]
    edges = [
        GraphEdge(
            subj_id=str(r["subj_id"]),
            obj_id=str(r["obj_id"]),
            predicate=r["predicate"],
            quote=r["quote"],
            extraction_conf=r["extraction_conf"],
        )
        for r in edge_rows
    ]
    return GraphView(nodes=nodes, edges=edges, truncated=truncated)


# ---------------------------------------------------------------------------
# GET /entities/{entity_id}/tensions
# ---------------------------------------------------------------------------
@router.get("/entities/{entity_id}/tensions")
def entity_tensions(
    entity_id: uuid.UUID,
    user: Annotated[UserCtx, Depends(require_scope_user)],
    limit: int = Query(50, ge=1, le=500),
) -> list[TensionSummary]:
    with request_engine().connect() as conn:
        if not _entity_exists(conn, entity_id):
            raise HTTPException(status_code=404, detail=f"unknown entity {entity_id}")
        if not tension_levers.tensions_shown():
            # R-133-10: tension visibility is OFF ([contradiction] user_visible = false) — no
            # tension is user-visible. Read-time; reviewer routes (/admin/tensions*) are untouched.
            return []
        rows = (
            conn.execute(
                text(
                    "SELECT tension_id, ttype::text AS ttype, status::text AS status,"
                    " visibility, impact, entity_ids, engine_rationale, created_at"
                    " FROM km.tensions"
                    " WHERE entity_ids @> ARRAY[:e]::uuid[] AND NOT dismissed_spurious"
                    "   AND visibility = 'user' AND status = 'open'"
                    " ORDER BY impact DESC, tension_id LIMIT :lim"
                ),
                {"e": entity_id, "lim": limit},
            )
            .mappings()
            .all()
        )
    return [
        TensionSummary(
            tension_id=str(r["tension_id"]),
            ttype=r["ttype"],
            status=r["status"],
            visibility=r["visibility"],
            impact=r["impact"],
            entity_ids=[str(e) for e in r["entity_ids"]],
            engine_rationale=r["engine_rationale"],
            created_at=r["created_at"],
        )
        for r in rows
    ]


# ---------------------------------------------------------------------------
# The owner's entity split (scope ``mine`` only; IMPLEMENTATION-PLAN section 9, R-141b-18)
#
# Machine entity merge is automatic in a personal store, and the store's owner can split a wrong merge from his
# entity page. This is the EXISTING split path (``km.claims.merge.unmerge_entities``, the exact replay of one
# merge by its audit record), run on the request's own connection: every statement is scoped to the caller's
# store by row-level security, and a merge of another store is not there to be found. There is no campaign and
# no certified-root check: a personal store has no adjudication plane.
#
# The corpus keeps its owner-approved path (``km entities unmerge``); these two routes refuse the corpus scope.
# ---------------------------------------------------------------------------
_SPLIT_CORPUS_DETAIL = "entity split is available in scope mine only"


class SplitBody(BaseModel):
    audit_id: int
    note: str | None = None


def _require_mine(scope: Scope) -> None:
    if not scope.personal:
        raise HTTPException(status_code=403, detail=_SPLIT_CORPUS_DETAIL)


_MERGES_SQL = text(
    "SELECT a.id AS audit_id, a.ts AS merged_at, a.ref"
    "  FROM km.audit_log a"
    "  JOIN km.entities l ON l.entity_id = CAST(a.ref->>'loser' AS uuid)"
    " WHERE a.action = 'entity.merge' AND a.ref->>'winner' = :w"
    "   AND l.status = 'merged' AND l.merged_into = CAST(:w AS uuid)"
    " ORDER BY a.id DESC"
)


def _merges_in_force(conn: Connection, entity_id: uuid.UUID) -> list[dict]:
    """The merges INTO ``entity_id`` that are still in force, newest first (one per loser: its latest merge)."""
    if (
        conn.execute(
            text("SELECT 1 FROM km.entities WHERE entity_id = :e"), {"e": entity_id}
        ).first()
        is None
    ):
        raise HTTPException(status_code=404, detail=f"unknown entity {entity_id}")
    out, seen = [], set()
    for r in conn.execute(_MERGES_SQL, {"w": str(entity_id)}).mappings():
        loser = str(r["ref"]["loser"])
        if loser in seen:
            continue
        seen.add(loser)
        out.append(
            {"audit_id": int(r["audit_id"]), "merged_at": r["merged_at"], "ref": dict(r["ref"])}
        )
    return out


@router.get("/entities/{entity_id}/merges")
def entity_merges(
    entity_id: uuid.UUID, scope: Annotated[Scope, Depends(require_scope)]
) -> list[dict]:
    """The merges the owner can split, as ids and a time only."""
    _require_mine(scope)
    with request_engine().connect() as conn:
        merges = _merges_in_force(conn, entity_id)
    return [
        {
            "audit_id": m["audit_id"],
            "winner_id": str(entity_id),
            "loser_id": str(m["ref"]["loser"]),
            "merged_at": m["merged_at"],
        }
        for m in merges
    ]


@router.post("/entities/{entity_id}/split")
def split_entity(
    entity_id: uuid.UUID, body: SplitBody, scope: Annotated[Scope, Depends(require_scope)]
) -> dict:
    """Split one merge into ``entity_id`` by its audit id. The owner decides, whatever the corpus roles say."""
    from km.api import app as app_module
    from km.api.config import require_note
    from km.api.deps import audit, corpus_engine
    from km.claims.compare import interval_compare_enabled
    from km.claims.merge import unmerge_entities
    from km.claims.resolve import _polarity_fold_enabled
    from km.claims.value_canon import value_canon_enabled
    from km.common.config import effective_config

    _require_mine(scope)
    note = require_note(body.note)
    # the identity levers are corpus configuration (one lever governs both planes): read on the corpus engine
    with corpus_engine().connect() as cconn:
        toml = effective_config(cconn, app_module.load_config().toml)
    with request_engine().begin() as conn:
        merges = {m["audit_id"]: m for m in _merges_in_force(conn, entity_id)}
        merge = merges.get(body.audit_id)
        if merge is None:
            still_there = conn.execute(
                text(
                    "SELECT 1 FROM km.audit_log WHERE id = :i AND action = 'entity.merge'"
                    " AND ref->>'winner' = :w"
                ),
                {"i": body.audit_id, "w": str(entity_id)},
            ).first()
            if still_there is not None:
                raise HTTPException(status_code=409, detail="that merge is no longer in force")
            raise HTTPException(status_code=404, detail="unknown merge")
        try:
            unmerge_entities(
                conn,
                audit_ref=merge["ref"],
                actor=scope.user.user_id,
                by="person",
                graph=None,  # a personal store: no merge plane (R-147-80)
                fold=_polarity_fold_enabled(toml),
                intervals=interval_compare_enabled(toml),
                canon=value_canon_enabled(toml),
            )
        except ValueError:
            raise HTTPException(
                status_code=409, detail="that merge is no longer in force"
            ) from None
        audit(
            conn,
            actor=scope.user.user_id,
            action="pus.entity.split",
            ref={"audit_id": body.audit_id, "winner": str(entity_id), "note": note},
        )
    return {"split": True, "winner_id": str(entity_id), "loser_id": str(merge["ref"]["loser"])}
