"""Synthesis-path selection + scaffolding — Wave 5 Task 10 (Design §7 synthesis path).

Given the router's :class:`RouteDecision`, gather the context composer-v2 renders into a
synthesis answer: the matched pages (CURRENT PUBLISHED revision only), the matched entities'
authority-capped property clusters, the user-visible tensions covering the referenced
entities, and — GATED on measured link precision — instance→concept scaffolding topic pages.

Pinned behaviours (plan Task 10):

* **Published pages only.** A page contributes iff ``pages.current_rev >= 1`` and its
  ``page_revisions`` row at that rev exists; unpublished/orphan pages (``current_rev = 0``,
  the Phase-B lint-fail / diff-flag carry-forward) are EXCLUDED, and ``PageRef.markdown`` is
  always a published revision's markdown. Pages backing a merged/gone entity are dropped.
* **Clusters authority-capped.** Per matched entity, keep the top ``[synth].top_clusters_per_attr``
  clusters per attribute by authority tier (tier asc = authority desc), reusing the M15-safe
  projection so quarantined members never inflate a row.
* **Tensions are user-visible only (Global 6 / FR-E3).** ``visibility = 'user'`` AND NOT
  ``dismissed_spurious``, keyed by the routed entity ids UNION the entities referenced by the
  selected point-path chunks (FR-R5 minor 12) UNION the entities backing the matched entity-pages
  (FR-R5 finding 9) — so the post-check can enforce a callout for a tension whose entity was a
  chunk hit OR a page-only ANN match, not only a routed entity.
* **Scaffolding is measured-not-assumed (invariant 5, major 6).** The machinery
  (:func:`scaffold_topic_pages`) is always built and unit-tested, but live injection is GATED:
  when ``[scaffolding].link_precision_measured < link_precision_trust_min`` the scaffold set is
  EMPTY and ``scaffold_advisory`` is True (machinery ready, injection withheld). On synthetic the
  measured value is 0.333 < 0.85, so scaffolding is OFF this wave.

Every query is keyed by page/entity id and LIMITed (Global 14); relation traversal and cluster
reads apply the M15 retrievable/active-document quarantine filter.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import text

from km.common import tension_levers
from km.common.config import cfg_value
from km.common.db import on_corpus_plane
from km.graph.conflicts.plane import machine_show
from km.graph.contract.fragments import (
    hide_predicate,
    poles_exist_predicate,
    shown_tension_predicate,
    standing_predicate,
)
from km.ingest.embed import vector_literal
from km.retrieval.claim_table import (
    MODE_ROWS,
    build_claim_rows,
    claim_table_max_rows,
    claim_table_mode,
)
from km.retrieval.graph import current_request
from km.retrieval.types import PageRef, RouteDecision, SynthContext
from km.synth.project import build_entity_page_input
from km.synth.types import ClusterView, PoleView, TensionView, plain_words

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

    from km.common.config import Config

# Global 14 (16 GB dev profile): bound every keyed read. Generous — a single routed answer
# never legitimately references this many pages/entities/tensions.
_MAX_ROWS = 500

# M15 quarantine filter: only claims/relations under a retrievable chunk of an active
# (or degraded — advisory-but-retrievable) document reach a synthesis answer.
_ACTIVE_STATUSES = ("active", "degraded")

#: K3 lane L7 (EVAL.28): the lever view an evaluation's A3 rung hands km.graph.conflicts.plane.machine_show, so that what
#: decides a machine-settled conflict's showing is the request and the stored certificates, never a production lever.
_REQUEST_SHOW_TOML: dict = {
    "graph": {"conflict": {"acts": True}},
    "contradiction": {"user_visible": True},
}


# --------------------------------------------------------------------------- pure helpers
def _cap_clusters_by_attr(clusters: tuple[ClusterView, ...], cap: int) -> tuple[ClusterView, ...]:
    """Keep at most ``cap`` clusters per attribute, preserving input order.

    The projection hands clusters already ordered by authority tier ascending (tier 1 =
    highest authority) within each attribute, so keeping the first ``cap`` per
    ``attribute_id`` yields the top-``cap`` by authority (properties-table scope).
    """
    seen: dict[UUID, int] = {}
    out: list[ClusterView] = []
    for c in clusters:
        n = seen.get(c.attribute_id, 0)
        if n < cap:
            out.append(c)
            seen[c.attribute_id] = n + 1
    return tuple(out)


def _to_page_ref(row) -> PageRef:
    """The page as the answer path reads it: its links are names, the ids stay behind (OI-1390)."""
    return PageRef(
        page_id=row["page_id"],
        kind=row["kind"],
        title=row["title"],
        markdown=plain_words(row["markdown"]),
        rev=int(row["rev"]),
        entity_id=row["entity_id"],
        topic_slug=row["topic_slug"],
    )


# --------------------------------------------------------------------------- DB readers
def _matched_pages(conn: Connection, page_ids: tuple[UUID, ...]) -> tuple[PageRef, ...]:
    """The matched pages' CURRENT PUBLISHED revision (current_rev >= 1) markdown.

    Joins ``page_revisions`` at ``rev = current_rev`` so the markdown is always the published
    revision; ``current_rev = 0`` (unpublished/orphan — a lint-fail or diff-flag carry-forward)
    matches no revision row and is excluded, reinforced by the explicit ``current_rev >= 1``
    guard. A page whose backing entity was merged away is dropped (M15 / invariant 3).

    OI-498 (session 111 lane r1): pages come back in the order they were HANDED — the router's
    best-cosine-first order (``router._ordered_ids``) — because ``fit_context_v2`` trims from the
    tail assuming relevance order, and ``LIMIT`` must keep the most relevant pages too. (It used to
    be ``ORDER BY p.page_id``, so a trim dropped the highest-UUID pages, not the weakest matches.)
    A duplicated id in ``page_ids`` would repeat a row; the router's ids are dict keys, so unique.
    """
    if not page_ids:
        return ()
    rows = (
        conn.execute(
            text(
                "SELECT p.page_id, p.kind, p.entity_id, p.topic_slug, p.current_rev AS rev,"
                "       pr.markdown,"
                "       COALESCE(e.canonical_name, p.topic_slug) AS title"
                " FROM unnest(CAST(:ids AS uuid[])) WITH ORDINALITY AS o(page_id, ord)"
                " JOIN km.pages p ON p.page_id = o.page_id"
                " JOIN km.page_revisions pr"
                "   ON pr.page_id = p.page_id AND pr.rev = p.current_rev"
                " LEFT JOIN km.entities e ON e.entity_id = p.entity_id"
                " WHERE p.current_rev >= 1"
                "   AND (e.entity_id IS NULL"
                "        OR (e.status <> 'merged' AND e.merged_into IS NULL))"
                " ORDER BY o.ord"
                " LIMIT :lim"
            ),
            {"ids": list(page_ids), "lim": _MAX_ROWS},
        )
        .mappings()
        .all()
    )
    return tuple(_to_page_ref(r) for r in rows)


def _entity_clusters_by_entity(
    conn: Connection, cfg: Config, entity_ids: tuple[UUID, ...]
) -> list[tuple[UUID, str, tuple[ClusterView, ...]]]:
    """Authority-capped property clusters per matched entity, with its id and name: the claim-table tier's input
    (session 111 lane r4). Reuses the M15-safe projection (``build_entity_page_input``) so a quarantined corroborating
    member never inflates a row, then applies the per-attribute cap PER ENTITY (ClusterView carries no entity_id), in
    ``entity_ids`` order; a merged / gone entity is skipped.

    K3 lane L7 (DESIGN-KG r1.6 1.10.3 "clusters": the per-ask cluster projection that composed nothing, Q9 A04, is
    REMOVED from the ask path): this is now the ONLY per-ask projection, and it runs only for the claim-table tier.
    """
    cap = int(cfg_value(cfg.toml, "synth.top_clusters_per_attr"))
    out: list[tuple[UUID, str, tuple[ClusterView, ...]]] = []
    for eid in entity_ids:
        page_input = build_entity_page_input(conn, eid, cfg)
        if page_input is None:
            continue
        out.append((eid, page_input.entity_name, _cap_clusters_by_attr(page_input.clusters, cap)))
    return out


def _resolve_poles(conn: Connection, claim_ids: tuple[str, ...]) -> dict[str, PoleView]:
    """Resolve pole claim_ids to :class:`PoleView`s (FR-R5: value, source, authority tier, date).

    ONE keyed query over ``km.claims`` JOIN ``km.documents`` for the whole answer's pole set
    (deduped, LIMITed — Global 14). ``value_display`` is the pole claim's ``value_raw`` verbatim
    (Global 10, matching km.synth.project's cluster value_display), with its polarity, R1's pre-strip value and its
    language beside it so the renderers show a negating pole negated (N2); ``source_title`` is the doc's
    meta title or filename; ``date`` is ``effective_at``/``asserted_at`` as text ("" when neither).
    ONLY LIVE POLES resolve (K3 lane L7; PLAN-W11DEL r1 AL-7.2): a pole whose fact a removal deleted, that a hide
    reason hides, or whose passage is no longer retrievable from an active / degraded document (the M15 filter every
    other synthesis read applies) is omitted from the map, and :func:`_user_visible_tensions` renders no tension left
    with fewer than two live poles.
    """
    if not claim_ids:
        return {}
    rows = (
        conn.execute(
            text(
                "SELECT c.claim_id, c.value_raw, c.authority_tier,"
                "       c.polarity, c.value_raw_extractor, c.language,"
                "       COALESCE(c.effective_at, c.asserted_at)::text AS pole_date,"
                "       COALESCE(d.title, d.filename) AS source_title"
                " FROM km.claims c"
                " JOIN km.documents d USING (doc_id)"
                " JOIN km.chunks ch ON ch.chunk_id = c.chunk_id AND ch.retrievable"
                f" WHERE c.claim_id = ANY(:ids) AND {hide_predicate('c')}"
                "   AND d.status = ANY(:statuses)"
                " LIMIT :lim"
            ),
            {
                "ids": list(dict.fromkeys(claim_ids)),
                "lim": _MAX_ROWS,
                "statuses": list(_ACTIVE_STATUSES),
            },
        )
        .mappings()
        .all()
    )
    return {
        r["claim_id"]: PoleView(
            claim_id=r["claim_id"],
            value_display=r["value_raw"],
            source_title=r["source_title"],
            authority_tier=int(r["authority_tier"]),
            date=r["pole_date"] or "",
            # N2 (s147-n2): a negating pole is shown negated (km.claims.polarity_display.pole_texts; F3)
            polarity=r["polarity"],
            value_raw_extractor=r["value_raw_extractor"],
            claim_language=r["language"],
        )
        for r in rows
    }


def _user_visible_tensions(
    conn: Connection, entity_ids: tuple[UUID, ...]
) -> tuple[TensionView, ...]:
    """Open, user-visible, non-dismissed tensions touching any of ``entity_ids`` (Global 6).

    Array-overlap keyed on the GIN index; a tension touching several referenced entities is
    returned once (PK). ``visibility = 'user'`` gates FR-E3 — admin-only tensions never surface
    in an answer; ``dismissed_spurious`` false-positives are excluded. ``status = 'open'`` gates
    lifecycle (FR-R5 / Design §7 both say "open user-visible tensions" verbatim): a tension a
    human has already adjudicated to ``resolved`` (with a resolution rationale), ``acknowledged``
    or ``irreconcilable`` must NOT be re-surfaced as a live "Conflicting sources" callout — the
    answer would present a settled/adjudicated conflict as unresolved. Each tension's
    ``pole_claims`` are resolved to :class:`PoleView`s (FR-R5 poles/authority-tier/date/link) via
    ONE keyed query over the whole answer's pole set (``_resolve_poles``).

    R-133-10: while ``[contradiction] user_visible`` is false (``km.common.tension_levers``, read from
    THIS process's km.toml — the key is km.toml-only, so km-api's merged view and every instrument read
    the same value) NO tension is user-visible — the answer gets no ``<tension>`` block, the FR-R5
    coverage check has nothing to enforce and no callout is appended, on the synthesis path and the
    point path alike. A read-time lever: nothing is written. The two-argument signature is kept on
    purpose: instruments wrap this reader by name (``eval/tools/claimvalue/seams.py``).

    K3 lane L7: under an EVALUATION'S rung (km.retrieval.graph.graph_arms_request) the rung decides the tension block
    and whether a machine-settled conflict may show; no production lever is read (EVAL.28). In production every
    lever reads as before. And in BOTH, a tension with fewer than two LIVE poles is not rendered, and a dead pole is
    not rendered beside two live ones (PLAN-W11DEL r1 AL-7.2; :func:`_resolve_poles`); ``poles_exist_predicate``.
    """
    req = current_request()
    if req is not None:
        if not entity_ids or not req.tensions or not on_corpus_plane():
            return ()  # C-0 (R-147-287): a personal store shows no tension
        show = req.conflict_acts and machine_show(conn, _REQUEST_SHOW_TOML)
    else:
        if not entity_ids or not tension_levers.tensions_shown():
            return ()
        show = machine_show(conn)
    rows = (
        conn.execute(
            text(
                "SELECT tension_id, ttype::text AS ttype, status::text AS status, visibility,"
                "       dismissed_spurious, pole_claims, engine_rationale, impact"
                " FROM km.tensions t"
                " WHERE entity_ids && CAST(:ids AS uuid[])"
                f"   AND {shown_tension_predicate('t')} AND status = 'open' AND NOT dismissed_spurious"
                f"   AND retracted_at IS NULL AND {poles_exist_predicate('t')}"
                " ORDER BY impact DESC, tension_id"
                " LIMIT :lim"
            ),
            {"ids": list(entity_ids), "lim": _MAX_ROWS, "machine_show": show},
        )
        .mappings()
        .all()
    )
    all_poles = tuple(pc for r in rows for pc in r["pole_claims"])
    pole_by_id = _resolve_poles(conn, all_poles)
    out: list[TensionView] = []
    for r in rows:
        live = tuple(pc for pc in r["pole_claims"] if pc in pole_by_id)
        if len(set(live)) < 2:  # AL-7.2: no tension with fewer than two live poles
            continue
        out.append(
            TensionView(
                tension_id=r["tension_id"],
                ttype=r["ttype"],
                status=r["status"],
                visibility=r["visibility"],
                dismissed_spurious=r["dismissed_spurious"],
                pole_claims=live,
                engine_rationale=r["engine_rationale"],
                impact=float(r["impact"]),
                poles=tuple(pole_by_id[pc] for pc in live),
            )
        )
    return tuple(out)


# ----------------------------------------------------------------------- scaffolding
def scaffold_topic_pages(
    conn: Connection,
    cfg: Config,
    *,
    entity_ids: tuple[UUID, ...],
    query_embedding,
) -> tuple[PageRef, ...]:
    """Instance→concept scaffolding machinery (Design §9; independent of the trust gate).

    Follows ONLY ``[scaffolding].concept_edge_predicates`` from the matched (instance) entities
    to reference-plane concept entities, attaches each concept's PUBLISHED topic page, ranks by
    query↔page cosine, and caps at ``[scaffolding].topic_pages_cap``. The relation traversal
    applies the M15 quarantine filter (retrievable chunk + active document). Callers apply the
    measured-precision trust gate; this function ALWAYS returns candidates so the machinery is
    unit-testable in isolation (plan Step 3).
    """
    if not entity_ids:
        return ()
    scaf = cfg.toml.get("scaffolding", {})
    predicates = list(scaf.get("concept_edge_predicates", []))
    cap = int(scaf.get("topic_pages_cap", 2))
    if not predicates or query_embedding is None:
        return ()

    rows = (
        conn.execute(
            text(
                "SELECT DISTINCT p.page_id, p.kind, p.entity_id, p.topic_slug,"
                "       p.current_rev AS rev, pr.markdown,"
                "       COALESCE(ce.canonical_name, p.topic_slug) AS title,"
                "       1 - (p.embedding <=> CAST(:qvec AS vector)) AS sim"
                " FROM km.relations r"
                " JOIN km.chunks ch ON ch.chunk_id = r.chunk_id AND ch.retrievable"
                " JOIN km.documents d ON d.doc_id = r.doc_id AND d.status = ANY(:statuses)"
                " JOIN km.entities ce ON ce.entity_id = r.obj_id"
                "   AND ce.entity_class = 'reference'"
                "   AND ce.status <> 'merged' AND ce.merged_into IS NULL"
                # K3 lane L2's reader census (DESIGN-KG 1.2 TRAVERSAL): the far end passes the standing predicate
                f"   AND {standing_predicate('ce')}"
                " JOIN km.pages p ON p.entity_id = r.obj_id AND p.kind = 'topic'"
                "   AND p.current_rev >= 1 AND p.embedding IS NOT NULL"
                " JOIN km.page_revisions pr"
                "   ON pr.page_id = p.page_id AND pr.rev = p.current_rev"
                " WHERE r.subj_id = ANY(:ids) AND r.predicate = ANY(:preds)"
                " ORDER BY sim DESC, p.page_id"
                " LIMIT :cap"
            ),
            {
                "qvec": vector_literal(list(query_embedding)),
                "ids": list(entity_ids),
                "preds": predicates,
                "statuses": list(_ACTIVE_STATUSES),
                "cap": cap,
            },
        )
        .mappings()
        .all()
    )
    return tuple(_to_page_ref(r) for r in rows)


# --------------------------------------------------------------------------- entrypoint
def select_synthesis(
    conn: Connection,
    cfg: Config,
    *,
    decision: RouteDecision,
    query_embedding,
    chunk_entity_ids: tuple[UUID, ...],
) -> SynthContext:
    """Gather the synthesis-path context for composer-v2 (Fixed interfaces / Task 10)."""
    pages = _matched_pages(conn, decision.page_ids)
    # Finding 9 (FR-R5): an entity matched ONLY via the router's page-ANN probe (its page markdown
    # is injected into the answer, but its id is absent from decision.entity_ids and the chunk-hit
    # set) still REFERENCES its backing entity. Seed the referenced-entity set with those page-backing
    # ids so the coverage check/append enforce their open user tensions too.
    page_entity_ids = tuple({p.entity_id for p in pages if p.entity_id})

    # Clusters: routed entities + the matched entity-pages' backing entities (symmetric with the
    # tension keying below), so the referenced-entity set is consistent across both reads.
    # Session 111 lane r4 (redesign row 4, DARK): under claim_table_mode = "rows" the per-entity projection feeds the
    # claim-table tier — one build_entity_page_input per entity — in a DETERMINISTIC entity order (the router's, then
    # page-backing ids), so the rows' order is reproducible. K3 lane L7 (DESIGN-KG 1.10.3): with the tier off NO
    # projection runs: SynthContext.clusters had no reader on the answer path (the composer takes pages, passages and
    # tensions only), so the per-entity page projection was a cost that composed nothing (Q9 A04).
    claim_rows: tuple = ()
    claim_table = None
    clusters: tuple[ClusterView, ...] = ()
    if claim_table_mode(cfg.toml) == MODE_ROWS:
        ordered = tuple(dict.fromkeys([*decision.entity_ids, *page_entity_ids]))
        per_entity = _entity_clusters_by_entity(conn, cfg, ordered)
        clusters = tuple(c for _eid, _name, cs in per_entity for c in cs)
        claim_table = build_claim_rows(conn, per_entity, max_rows=claim_table_max_rows(cfg.toml))
        claim_rows = claim_table.rows

    tension_entities = tuple({*decision.entity_ids, *chunk_entity_ids, *page_entity_ids})
    tensions = _user_visible_tensions(conn, tension_entities)

    trust_min = float(cfg_value(cfg.toml, "scaffolding.link_precision_trust_min"))
    measured = float(cfg_value(cfg.toml, "scaffolding.link_precision_measured"))
    scaffold_advisory = measured < trust_min
    if scaffold_advisory:
        # Measured-not-assumed (major 6): below trust, withhold injection entirely — do not
        # even run the machinery. On synthetic 0.333 < 0.85, so scaffolding is OFF this wave.
        scaffold_pages: tuple[PageRef, ...] = ()
    else:
        scaffold_pages = scaffold_topic_pages(
            conn, cfg, entity_ids=decision.entity_ids, query_embedding=query_embedding
        )

    return SynthContext(
        pages=pages,
        clusters=clusters,
        tensions=tensions,
        scaffold_topic_pages=scaffold_pages,
        scaffold_advisory=scaffold_advisory,
        claim_rows=claim_rows,
        claim_table=claim_table,
    )
