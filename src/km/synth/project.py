"""Projection read layer — deterministic PageInput construction (Wave 5 Task 1, Design §6).

Pure reads over the claim store: given an entity_id (or a topic slug backed by a concept
entity) build the mechanical ``PageInput`` the page composer projects into markdown. NO LLM,
NO writes. Every query is keyed by entity id and bounded; claims/relations under quarantined
documents or regions are excluded via ``chunks.retrievable`` (M15) and the document status
filter, so nothing behind a quarantine reaches a page.

Provenance (minor 11): ``resolvable_ids`` returns ONLY span-backed cluster/claim ids — a
cluster is included in the properties table only when it has a real (non-tombstone) primary
claim, and every persisted claim satisfies the deterministic grounding gate, so a marker that
lint passes always resolves to an exact raw span (NFR-5).
"""

from __future__ import annotations

import dataclasses
import json
import logging
import re
import unicodedata
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from sqlalchemy import text

from km.claims import reference_plane
from km.claims.entity_lint import sql_clean_surface
from km.claims.polarity_display import NEGATES
from km.claims.support import DENIAL_RULE
from km.common import tension_levers
from km.common.degradations.record import record as record_degradation
from km.graph.conflicts.plane import machine_show
from km.graph.contract.fragments import (
    hide_predicate,
    poles_exist_predicate,
    shown_tension_predicate,
    standing_predicate,
)
from km.graph.contract.levers import GraphLevers, graph_levers
from km.synth.relation_span import locate_relation_span
from km.synth.types import (
    ClusterView,
    PageInput,
    RelationView,
    ResolvableIds,
    TensionView,
    UnclusteredClaimView,
    claim_set_hash,
    overview_withheld,
    page_advisory_tokens,
    relation_tokens,
)

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection, RowMapping

    from km.common.config import Config

_log = logging.getLogger(__name__)

# Global constraint 14: bound every ENTITY-KEYED read (this host is a permanent 20 GiB / 16-core
# ceiling — plan revision R9; the old "16 GB dev profile" note was never true of this box).
# It is NOT a bound on plane-wide scans: OI-195 was exactly that misuse (see ``_concept_by_slug``),
# where the cap silently hid 84% of the reference plane.
#
# OI-195 RESIDUE (Wave-7 G2 — this change). The sibling per-entity sites were audited in
# eval/reports/session-25/oi195-sibling-maxrows-census.md and the cap was found BINDING on live
# `km`: 3 entity pages published SILENTLY TRUNCATED claim sets against the old 1000 (Schumacher
# 1,934 clusters / 2,451 members / 3,106 unclustered; Michael Schumacher 1,166 / 1,593 / 1,998;
# Bitwig Studio 302 / 421 / 1,414). Two changes close it:
#   1. the cap is RAISED and made configurable (``[synth].projection_max_rows``), so an operator
#      can move it without a code change; and
#   2. truncation is DETECTED and DISCLOSED (``PageInput.truncated_sites`` ->
#      ``render_provenance_footer``), so a truncated page SAYS so in persisted markdown instead
#      of publishing as if complete.
# Raising the number alone would only move the silent boundary — (2) is the actual fix, and it is
# what lets the cap stay finite (an unbounded entity page is an unbounded LLM context, and Global
# 14 exists because this box's memory ceiling is permanent). Census headroom: on the worst site
# 11 entities have >=500 rows and 3 have >=1,000, so 5,000 clears the live corpus with ~1.6x
# margin on its worst entity — and the next overflow is visible rather than silent.
_DEFAULT_MAX_ROWS = 5000

#: Back-compat alias: importers get the DEFAULT. The LIVE value is ``projection_max_rows(cfg)``.
_MAX_ROWS = _DEFAULT_MAX_ROWS

#: Stable ``truncated_sites`` labels, one per per-entity cap site in the census table. These are
#: persisted into page markdown by the provenance footer, so they are a contract — rename only
#: together with the footer format.
TRUNCATION_SITES = (
    "relations",
    "tensions",
    "clusters",
    "cluster_members",
    "unclustered_claims",
)


def projection_max_rows(cfg: Config) -> int:
    """The per-entity projection row cap — ``[synth].projection_max_rows``, default 5000.

    Admin-editable by the ``synth.`` prefix once seeded, so it is a real operator lever. A
    non-numeric or <1 value falls back to the default: an empty projection is a worse failure
    than an unraised cap, and it would be silent.
    """
    raw = (cfg.toml.get("synth") or {}).get("projection_max_rows", _DEFAULT_MAX_ROWS)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_MAX_ROWS
    return value if value >= 1 else _DEFAULT_MAX_ROWS


def _note_truncation(sink: list[str] | None, site: str, rows: int, limit: int) -> None:
    """Record + log that ``site`` returned ``limit`` rows, i.e. the cap MAY have bound.

    Deliberately conservative: ``rows == limit`` cannot distinguish "exactly at the cap" from
    "over it" without a second count, so a page sitting exactly on the cap discloses a truncation
    it did not suffer. That is the correct direction — a false disclosure costs one footer line;
    a missed one is the silent-truncation defect this exists to close (OI-195 residue, OI-29).
    """
    if rows < limit:
        return
    if sink is not None and site not in sink:
        sink.append(site)
    _log.warning(
        "projection truncated: site=%s rows=%d cap=%d — the page will DISCLOSE the truncation "
        "(OI-195 residue); raise [synth].projection_max_rows if this is legitimate",
        site,
        rows,
        limit,
    )


# Keyset page size for plane-wide scans (``_concept_by_slug``). Bounds the working set per
# round-trip WITHOUT bounding the scan: every row is visited, 1,000 at a time.
_SCAN_BATCH = 1000

# Reference-plane claim modalities that back a topic page's sections (Design §6, §10 planes).
_TOPIC_MODALITIES = ("principle", "finding")

# Retrieval-eligible document statuses (contract row 12): quarantined/rejected/superseded
# documents' claims never contribute to a page.
_ACTIVE_STATUSES = ("active", "degraded")


def slugify(name: str) -> str:
    """Topic-slug derivation (pinned): lowercase, non-alphanumeric runs -> single hyphen.

    Unicode letters/digits are preserved (Cyrillic concept names keep their letters); only
    punctuation and whitespace collapse to hyphens, with no leading/trailing hyphen.
    """
    name = unicodedata.normalize("NFC", name).casefold()
    slug = re.sub(r"[^\w]+", "-", name, flags=re.UNICODE)
    slug = re.sub(r"_+", "-", slug)  # \w includes '_'; treat it as a separator too
    return slug.strip("-")


# --------------------------------------------------------------------------- pure helpers
def contributing_claim_ids(page_input: PageInput) -> tuple[str, ...]:
    """The sorted, de-duplicated contributing claim_ids computed by the builder.

    Cannot be recomputed from the views alone (ClusterView carries only the primary claim, not
    every member), so the builder stores the full set on the PageInput and this returns it —
    it is what feeds ``claim_set_hash`` (idempotency contract).
    """
    return page_input.contributing_claim_ids


def resolvable_ids(page_input: PageInput) -> ResolvableIds:
    """The SPAN-BACKED cluster/claim/relation ids a citation marker on this page may resolve to.

    cluster_ids: every rendered cluster (each has a real, grounded primary claim).
    claim_ids:   every contributing claim id — cluster primaries + members, tension pole claims,
                 AND the entity's unclustered/text claims (``[[claim:CLAIM_ID]]`` targets, marker
                 grammar). All are grounded persisted claims (each satisfies the deterministic
                 grounding gate), so every id here resolves to an exact raw span (NFR-5 / minor 11);
                 lint rejects any ``[[c:...]]``/``[[claim:...]]`` outside this set. Text-valued and
                 otherwise unclustered claims never enter ``clusters``/``tensions``, so they are
                 threaded in via ``contributing_claim_ids`` (built by ``build_entity_page_input``).
    relation_ids: ONLY the relation edges whose stored quote deterministically located in their
                 chunk's canonical text (``RelationView.citable_span is not None``, recovered by
                 ``km.synth.relation_span`` — OI-181 P1 / S54 ruling 1). A relation with no
                 recovered span is absent here, so ``[[rel:<its id>]]`` is reported unresolved
                 and its sentence is rejected exactly as an uncited one was before. Topic pages
                 project no relations, so their set is always empty.
    """
    cluster_ids = {str(c.cluster_id) for c in page_input.clusters}
    claim_ids = {c.primary_claim_id for c in page_input.clusters}
    for t in page_input.tensions:
        claim_ids.update(t.pole_claims)
    # OI-1255: an unconfirmed denial is cited from its row alone (a conflict that already holds it keeps its own
    # citation), so on its own it is nothing to write about or to publish
    table_claim_ids = {c.claim_id for c in page_input.unconfirmed_denials}
    claim_ids.update(set(page_input.contributing_claim_ids) - table_claim_ids)
    relation_ids = {str(r.relation_id) for r in page_input.relations if r.citable_span is not None}
    # Session 120 (R-120-4, packet Q4 (A)): the neighbour names render_relations interpolates
    # VERBATIM into its ``- → [[<id>|<other_name>]]`` bullets (the lint reads them without the id) — same attribute, no normalisation — so
    # the lint can tell a mechanical bullet naming ``std::fmt`` from a fabricated marker.
    relation_bullet_names = {r.other_name for r in page_input.relations if r.other_name}
    return ResolvableIds(
        cluster_ids=frozenset(cluster_ids),
        claim_ids=frozenset(claim_ids),
        relation_ids=frozenset(relation_ids),
        relation_bullet_names=frozenset(relation_bullet_names),
        table_claim_ids=frozenset(table_claim_ids),
    )


def projection_hash(page_input: PageInput) -> str:
    """Freshness key for regen: contributing claim_ids UNION each relation's stable identity UNION each ADVISORY
    row's token (OI-1090, :func:`km.synth.types.advisory_tokens`: the page renders the flag, so a flip must re-key
    it; a page with no advisory row keeps the pre-OI-1090 key byte for byte) UNION, only while the page is projected
    with [synth].overview_excludes_advisory on, the token of each fact the overview leaves out (OI-1246,
    :func:`km.synth.types.overview_advisory_tokens`) and of each source text it leaves out with them (OI-1318,
    :func:`km.synth.types.overview_quote_tokens`).

    ``claim_set_hash`` alone (over contributing_claim_ids) misses relation-only changes —
    relations carry NO contributing claim (``RelationView.claim_id`` is always None), so adding,
    removing or re-predicating an edge leaves ``contributing_claim_ids`` unchanged, the hash
    unchanged, and the regen SKIPPED — the page's relations section going permanently stale.
    Folding a stable per-relation token (direction/predicate/other-entity/relation_id) into the
    key makes a relation-only change republish. The tokens ride ONLY in the hash input; the
    stored ``page_revisions.contributing_claim_ids`` and ``resolvable_ids`` stay pure claim ids,
    so the diff-gate delta and citation lint are unaffected. Topic pages carry no relations
    (``relations=()``), so their key is identical to ``claim_set_hash``.

    The key carries NO cluster ids (OI-1138 F3, lane s147-pagefresh): a claim that keeps its id while its attribute
    or norm_key moves lands in another cluster with the key unchanged. ``km.synth.revision.prepare_regen`` closes
    that gap at the skip instead of here: it skips only when the published revision's markers all resolve against
    the fresh projection. Folding cluster ids in would re-key every page with a rendered cluster and move the
    relation-delta re-hash and the review-hygiene stale-hash sweep with it.
    """
    # OI-226: the token shape lives in `km.synth.types.relation_token` — ONE definition shared
    # with `diff_gate.relation_delta`, which recovers "did the edge set move?" by re-hashing a
    # stored revision's claim ids against a draft's tokens. Two copies of this f-string would
    # make that recovery silently wrong.
    return claim_set_hash(
        [
            *page_input.contributing_claim_ids,
            *relation_tokens(page_input.relations),
            *page_advisory_tokens(page_input),
        ]
    )


#: OI-1246 (REVIEW-W17-SAFE-r0 M1): the [synth] lever that keeps ADVISORY facts out of the entity-page overview's input.
#: km.toml-only (config.ADMIN_EDITABLE_EXCLUDE); absent = False = today's overview input byte for byte.
OVERVIEW_EXCLUDES_ADVISORY_KEY = "overview_excludes_advisory"


def overview_excludes_advisory(cfg: Config) -> bool:
    """[synth].overview_excludes_advisory of ``cfg`` (absent: False). A value that is not a boolean refuses loudly,
    so a typo never reads as either state."""
    synth = cfg.toml.get("synth", {})
    value = (
        synth.get(OVERVIEW_EXCLUDES_ADVISORY_KEY, False) if isinstance(synth, Mapping) else False
    )
    if not isinstance(value, bool):
        raise ValueError(f"[synth].{OVERVIEW_EXCLUDES_ADVISORY_KEY} must be a boolean")
    return value


def overview_without_advisory(page_input: PageInput) -> PageInput:
    """OI-1246: the PageInput the entity page's OVERVIEW model is composed from.

    An advisory fact is displayable and retrievable but measured or checked short of the store's bar (INV.05: weak
    strata "degrade to advisory rather than poisoning synthesis"); the properties table shows such a row with its
    "⚠ advisory" marker, while an overview sentence citing it reads as an ordinary sourced statement and no rule of the
    prompt or the lint can mark it. So under [synth].overview_excludes_advisory the view holds only the rows whose
    primary claim is NOT advisory and the text claims that are NOT advisory; the cite numbering, the budget and the
    lines are the view's. Tensions are kept: a tension line carries its poles' ids and no value, and the prompt makes
    poles uncitable (the engine mints a pole only from a non-advisory fact, INV.05f; a pole a later sweep made advisory
    stays a pole, with no value in the input). The properties table, relations, tensions and footer still render from
    the FULL page.

    OI-1318: the source's own words reach the model twice more, as the entity's description and as the quote of a negating
    fact (OI-1289), and a sentence can state an unconfirmed fact beside a confirmed one. The view leaves out such a
    description and such a negating fact (:data:`_BESIDE_UNCONFIRMED_SQL` decides, by the character spans of the facts).

    Returned AS IS (the same object) when the lever is off or none of this is on the page."""
    if not page_input.overview_excludes_advisory:
        return page_input
    clusters = tuple(c for c in page_input.clusters if not c.advisory and not c.quote_unconfirmed)
    claims = tuple(
        cl for cl in page_input.unclustered_claims if not cl.advisory and not cl.quote_unconfirmed
    )
    if (
        len(clusters) == len(page_input.clusters)
        and len(claims) == len(page_input.unclustered_claims)
        and not page_input.description_unconfirmed
    ):
        return page_input
    return dataclasses.replace(
        page_input,
        clusters=clusters,
        unclustered_claims=claims,
        description="" if page_input.description_unconfirmed else page_input.description,
    )


def overview_view(page_input: PageInput) -> PageInput:
    """W1-7 / OI-1132 (owner R-147-149; DESIGN-W17-SAFE-r1 S8 (b), 2.12): the PageInput the OVERVIEW model is composed
    from: the page without the rows a recovered fact leads (``ClusterView.boundary``), so its cite numbering, budget and
    lines are the lever-off ones. The properties table, relations, tensions and footer still render from the FULL page.
    A page with no such row is returned AS IS (the same object)."""
    if not any(c.boundary for c in page_input.clusters):
        return page_input
    return dataclasses.replace(
        page_input, clusters=tuple(c for c in page_input.clusters if not c.boundary)
    )


def _overview_if_citable(page_input: PageInput, view: PageInput) -> PageInput | None:
    if view is page_input:
        r = resolvable_ids(page_input)
        return page_input if (r.cluster_ids or r.claim_ids) else None
    if view.clusters or view.unclustered_claims:
        return view
    # a conflict's poles alone state nothing to cite: no call where they are left because a denial was withheld
    return view if view.tensions and not overview_withheld(page_input) else None


def overview_input(page_input: PageInput) -> PageInput | None:
    """W1-7 S8 (c): the topic prose's input (:func:`overview_view`), or None when the model call is SKIPPED (nothing to
    cite: the page is its mechanical sections alone)."""
    return _overview_if_citable(page_input, overview_view(page_input))


def overview_source(page_input: PageInput) -> PageInput | None:
    """OI-1246: the input the overview model is called with (:func:`overview_without_advisory`), or None when the call
    is SKIPPED. A page the view leaves whole keeps today's session-11 test (no resolvable cluster or claim id: no
    call); a page it narrows is called only when the VIEW holds a row, a text claim or a tension, so a page whose
    citable facts are all advisory publishes its mechanical sections with no overview (never a call with nothing
    legal to cite: the session-11 E1/T lint-failure mode)."""
    # with W1-7 (OI-1132 S8): the rows a recovered fact leads are left out first, keyed on the boundary key and
    # never on a lever; every recovered fact is advisory, so under the lever the advisory view leaves them out too
    return _overview_if_citable(page_input, overview_without_advisory(overview_view(page_input)))


# --------------------------------------------------------------------------- shared reads
def _majority_language(languages: list[str], min_fraction: float) -> str:
    """Majority claim language; below min_fraction (or a tie at the top) -> 'en' (Global 10)."""
    if not languages:
        return "en"
    counts: dict[str, int] = {}
    for lang in languages:
        counts[lang] = counts.get(lang, 0) + 1
    top = max(counts.values())
    winners = [lang for lang, n in counts.items() if n == top]
    if len(winners) != 1:
        return "en"
    if top / len(languages) < min_fraction:
        return "en"
    return winners[0]


#: The rows of one read of the relation scan: what bounds its memory (each row carries its passage).
_RELATION_BATCH = 500


def _relations(
    conn: Connection,
    entity_id: UUID,
    *,
    max_rows: int = _DEFAULT_MAX_ROWS,
    trunc: list[str] | None = None,
    include_terms: bool = True,
    citable_only: bool = False,
) -> tuple[RelationView, ...]:
    """In/out relation edges whose backing chunk is retrievable and doc active (M15).

    ``max_rows``/``trunc``: OI-195 residue — the cap is configurable and a hit is disclosed.

    ``citable_only`` (D-IMPL-431; what a page is built from): only the edges whose quote locates, and the cap counts THEM:
    the rows are read in the same order, :data:`_RELATION_BATCH` at a time from one server-side cursor, until the cap is
    passed or the rows end. So an edge that cannot be cited never takes the place of one that can, and a truncation is
    noted only when a citable edge was left out.

    K3 lane L6 (PLAN-W11DEL AL-6.8; DESIGN-KG 1.2): a page shows no relation whose FAR END the standing predicate stops
    (a 'retired' or 'holder' row; a 'term' row when ``include_terms`` is False, [graph].terms = "holder"). The predicate
    reads no lever and passes the NULL standing every row of today's store has, so with the levers off the edge set is
    today's, and a retired row is skipped whatever [graph].enabled says (AL-2.4).
    """
    result = conn.execute(
        text(
            "SELECT r.relation_id, r.predicate, r.subj_id, r.obj_id, r.quote,"
            "       ch.text AS chunk_text, ch.char_start AS chunk_char_start,"
            "       ch.char_end AS chunk_char_end,"
            "       CASE WHEN r.subj_id = :e THEN r.obj_id ELSE r.subj_id END AS other_id,"
            "       CASE WHEN r.subj_id = :e THEN 'out' ELSE 'in' END AS direction,"
            "       oe.canonical_name AS other_name"
            " FROM km.relations r"
            # ch.kind: OI-181 P1 — a relation whose evidence chunk is a VISUAL caption can never
            # be citable. km.ingest.embed rewrites a visual chunk's text to the VLM caption while
            # leaving its canonical char offsets in place, so the span verifier's length check is
            # only a coincidental defense; the real contract is km.claims.extract.ELIGIBLE_KINDS
            # ("text","table") — a caption is a derived, non-verbatim span whose grounding gate is
            # unsatisfiable. Enforced HERE so it is a property of the projection, not a hope.
            " JOIN km.chunks ch ON ch.chunk_id = r.chunk_id AND ch.retrievable"
            "      AND ch.kind IN ('text', 'table')"
            " JOIN km.documents d ON d.doc_id = r.doc_id AND d.status = ANY(:statuses)"
            " JOIN km.entities oe ON oe.entity_id ="
            "      (CASE WHEN r.subj_id = :e THEN r.obj_id ELSE r.subj_id END)"
            f"      AND {standing_predicate('oe', include_terms=include_terms)}"
            " WHERE (r.subj_id = :e OR r.obj_id = :e)"
            " ORDER BY direction, r.predicate, oe.canonical_name, r.relation_id"
            " LIMIT :lim"  # NULL: no limit
        ).execution_options(yield_per=_RELATION_BATCH),
        {
            "e": entity_id,
            "statuses": list(_ACTIVE_STATUSES),
            "lim": None if citable_only else max_rows,
        },
    )
    views: list[RelationView] = []
    over = False
    try:
        for row in result.mappings():
            view = _relation_view(row)
            if citable_only and view.citable_span is None:
                continue
            if len(views) == max_rows:
                over = True
                break
            views.append(view)
    finally:
        result.close()
    if over or not citable_only:
        _note_truncation(trunc, "relations", len(views), max_rows)
    return tuple(views)


def _relation_view(row: RowMapping) -> RelationView:
    """One row of :func:`_relations`, its quote located."""
    return RelationView(
        predicate=row["predicate"],
        other_entity_id=row["other_id"],
        other_name=row["other_name"],
        direction=row["direction"],
        claim_id=None,  # relations carry no claim; provenance is the relation_id
        relation_id=row["relation_id"],
        # OI-181 P1 / S54 ruling 1 — the STRICT SPAN CONDITION. km.relations stores no char
        # span, so it is RECOVERED here, deterministically and without fuzz, from the stored
        # quote inside the chunk's canonical slice. None => this edge stays UNCITABLE: it is
        # not numbered into the prompt's cite-id domain and not admitted to resolvable_ids,
        # so a [[rel:…]] marker naming it is reported unresolved (invariant 1 holds).
        citable_span=locate_relation_span(
            chunk_text=row["chunk_text"],
            chunk_char_start=row["chunk_char_start"],
            chunk_char_end=row["chunk_char_end"],
            quote=row["quote"],
        ),
    )


def _tension_rows(
    conn: Connection,
    entity_id: UUID,
    *,
    max_rows: int = _DEFAULT_MAX_ROWS,
    trunc: list[str] | None = None,
    cfg: Config | dict | None = None,
):
    """Open, non-dismissed, USER-visible tension rows touching the entity, impact-ordered,
    LIVE poles only.

    R-133-10: while ``[contradiction] user_visible`` is false (``km.common.tension_levers``; ``cfg``
    names the config to read it from, None = this process's km.toml) NO tension projects onto any
    page — no query runs and the page carries no ``## Open tensions`` section, no pole marker and no
    pole claim id in ``contributing_claim_ids``. A read-time lever: nothing is written.

    ``status = 'open'`` mirrors the answer-path filter (km.retrieval.synth_select): a
    resolved/acknowledged/irreconcilable tension is not an active contradiction and must not
    render on a page as one.

    Visibility (C1, FR-E3, invariant 3): ``visibility = 'user'`` is enforced HERE, in the
    projection query, so an ``admin``-visibility tension never reaches a user-readable page —
    neither its rationale/pole markers (``render_tensions``) nor its pole claim_ids
    (``contributing_claim_ids`` / ``resolvable_ids`` / citation-lint). This is the same fence
    the other two tension surfaces apply (``retrieval.synth_select``, ``api.entities``).

    Provenance (invariant #1): ``pole_claims`` is rewritten to only its LIVE poles — claims that
    still exist and are non-superseded. reextract/teardown DELETE claims but leave the tension
    row open (``needs_reeval=true``); without this a dangling pole id would be threaded into
    ``contributing_claim_ids`` and ``resolvable_ids``, pass citation lint, and publish a page that
    cites a deleted/superseded claim. A tension left with fewer than two live poles is no longer
    a contradiction and is dropped from the projection until the requeued contradict re-evaluates
    it. One that lost a pole for good (no row) is dropped whatever is left (``poles_exist_predicate``, R-147-193).

    ``entity_ids @> ARRAY[:e]::uuid[]`` (array-contains) is served by tensions_entity_gin; the
    prior ``:e = ANY(entity_ids)`` could not use the GIN index and forced a seq scan per page.
    """
    if not tension_levers.tensions_shown(cfg):
        return []
    rows = (
        conn.execute(
            text(
                "SELECT t.tension_id, t.ttype::text AS ttype, t.status::text AS status,"
                "       t.visibility, t.dismissed_spurious, lp.live_poles AS pole_claims,"
                "       t.engine_rationale, t.impact"
                " FROM km.tensions t"
                " CROSS JOIN LATERAL ("
                "   SELECT array_agg(u.pc ORDER BY u.ord) AS live_poles"
                "   FROM unnest(t.pole_claims) WITH ORDINALITY AS u(pc, ord)"
                "   JOIN km.claims cl ON cl.claim_id = u.pc AND cl.superseded_by IS NULL"
                f"     AND {hide_predicate('cl')}"
                " ) lp"
                " WHERE t.entity_ids @> ARRAY[:e]::uuid[]"
                "   AND NOT t.dismissed_spurious"
                "   AND t.status = 'open'"
                "   AND t.retracted_at IS NULL"
                # C1 (FR-E3, invariant 3): pages are user-visible (GET /pages/{id} =
                # require_user), so only 'user'-visibility tensions may project. This
                # query is the fence — it keeps admin pole claim_ids out of pole_claims,
                # contributing_claim_ids and resolvable_ids entirely (mirrors the
                # answer-path km.retrieval.synth_select and api/entities.entity_tensions).
                # K3 lane L5: or the MACHINE disclosed / preferred it and the owner's levers show that (P-1, R-147-82)
                f"   AND {shown_tension_predicate('t')} AND {poles_exist_predicate('t')}"
                "   AND lp.live_poles IS NOT NULL"
                "   AND cardinality(lp.live_poles) >= 2"
                " ORDER BY t.impact DESC, t.tension_id"
                " LIMIT :lim"
            ),
            {"e": entity_id, "lim": max_rows, "machine_show": machine_show(conn, cfg)},
        )
        .mappings()
        .all()
    )
    _note_truncation(trunc, "tensions", len(rows), max_rows)
    return rows


def _to_tension_view(row) -> TensionView:
    return TensionView(
        tension_id=row["tension_id"],
        ttype=row["ttype"],
        status=row["status"],
        visibility=row["visibility"],
        dismissed_spurious=row["dismissed_spurious"],
        pole_claims=tuple(row["pole_claims"]),
        engine_rationale=row["engine_rationale"],
        impact=float(row["impact"]),
    )


def _cluster_views(
    conn: Connection,
    entity_id: UUID,
    *,
    modalities: tuple[str, ...] | None,
    advisory_only: bool = False,
    max_rows: int = _DEFAULT_MAX_ROWS,
    trunc: list[str] | None = None,
):
    """Clusters for the entity with a real primary claim, joined to that claim + attribute.

    Only clusters whose primary claim is non-superseded, retrievable (chunk) and under an
    active document are rendered. ``modalities`` (topic pages) restricts to principle/finding;
    ``advisory_only`` (topic pages) further restricts to advisory-primary clusters — the recipe's
    "advisory principle/finding cluster members" (plan lines 254-255). Ordered by the primary
    claim's authority tier then attribute name (properties-table order).

    ``member_count`` is the count of RETRIEVABLE, active-doc, non-superseded members (M15) —
    NOT the stored ``clusters.member_count`` — so a quarantined corroborating member never inflates
    the member cardinality. ``member_count`` is AUDIT-ONLY here; ``distinct_doc_count`` (the count
    of DISTINCT ``doc_id``s among those same members) is what feeds the "primary + N corroborating"
    figure the properties table shows (design §5.6) — N extraction passes of one document must never
    fake corroboration.
    Returns (list[ClusterView], list[member_claim_id], list[claim_language]).
    """
    modality_clause = ""
    params: dict = {"e": entity_id, "statuses": list(_ACTIVE_STATUSES), "lim": max_rows}
    if modalities is not None:
        modality_clause = " AND pc.modality = ANY(:mods)"
        params["mods"] = list(modalities)
    advisory_clause = " AND pc.advisory" if advisory_only else ""

    rows = (
        conn.execute(
            text(
                "SELECT cl.cluster_id, cl.attribute_id, cl.norm_key,"
                "       cl.primary_claim_id, at.canonical_name AS attribute_name,"
                "       pc.value_raw, pc.authority_tier, pc.advisory,"
                # W1-7 / OI-1132 S8 (b): the row a recovered fact leads (keyed on the claim's boundary key, never the
                # lever, so it holds for stored recovered facts after the lever is turned off)
                "       (pc.support -> 'boundary' IS NOT NULL) AS boundary,"
                "       pc.polarity, pc.value_raw_extractor, pc.language AS primary_language, pc.quote"
                " FROM km.clusters cl"
                " JOIN km.claims pc ON pc.claim_id = cl.primary_claim_id"
                " JOIN km.chunks pch ON pch.chunk_id = pc.chunk_id AND pch.retrievable"
                " JOIN km.documents pd ON pd.doc_id = pc.doc_id AND pd.status = ANY(:statuses)"
                " JOIN km.attributes at ON at.attribute_id = cl.attribute_id"
                " WHERE cl.entity_id = :e AND cl.primary_claim_id IS NOT NULL"
                "   AND pc.superseded_by IS NULL" + modality_clause + advisory_clause + ""
                " ORDER BY pc.authority_tier, at.canonical_name, cl.cluster_id"
                " LIMIT :lim"
            ),
            params,
        )
        .mappings()
        .all()
    )

    _note_truncation(trunc, "clusters", len(rows), max_rows)

    cluster_ids: list[UUID] = [row["cluster_id"] for row in rows]

    member_ids: list[str] = []
    languages: list[str] = []
    retrievable_counts: dict[UUID, int] = {}
    distinct_docs: dict[UUID, set[UUID]] = {}
    if cluster_ids:
        member_rows = (
            conn.execute(
                text(
                    "SELECT c.claim_id, c.cluster_id, c.language, c.doc_id,"
                    "       (c.support -> 'boundary' IS NOT NULL) AS boundary"
                    " FROM km.claims c"
                    " JOIN km.chunks ch ON ch.chunk_id = c.chunk_id AND ch.retrievable"
                    " JOIN km.documents d ON d.doc_id = c.doc_id AND d.status = ANY(:statuses)"
                    " WHERE c.cluster_id = ANY(:cids) AND c.superseded_by IS NULL"
                    f" AND {hide_predicate('c')}"
                    " LIMIT :lim"
                ),
                {"cids": cluster_ids, "statuses": list(_ACTIVE_STATUSES), "lim": max_rows},
            )
            .mappings()
            .all()
        )
        # Site D of the census: the cap is over the UNION of every cluster's members, so a
        # wide entity truncates member counts (and therefore corroboration breadth) here.
        _note_truncation(trunc, "cluster_members", len(member_rows), max_rows)
        primary_of = {row["cluster_id"]: row["primary_claim_id"] for row in rows}
        for r in member_rows:
            if r["boundary"]:
                # W1-7 / OI-1132 S8 (b) (REVIEW-W17-SAFE-r1-SCOPED n2): a member the safe form recovered adds nothing
                # to the row's "+N corroborating", its member count or the page's language vote; it counts among the
                # contributing claims ONLY as its row's main fact (the footer, the removal preview, regen freshness)
                if primary_of.get(r["cluster_id"]) == r["claim_id"]:
                    member_ids.append(r["claim_id"])
                continue
            member_ids.append(r["claim_id"])
            languages.append(r["language"])
            retrievable_counts[r["cluster_id"]] = retrievable_counts.get(r["cluster_id"], 0) + 1
            # Corroboration strength = DISTINCT documents, not raw members (design §5.6).
            distinct_docs.setdefault(r["cluster_id"], set()).add(r["doc_id"])

    views: list[ClusterView] = [
        ClusterView(
            cluster_id=row["cluster_id"],
            attribute_id=row["attribute_id"],
            attribute_name=row["attribute_name"],
            norm_key=row["norm_key"],
            value_display=row["value_raw"],  # verbatim value + units (Global 10)
            primary_claim_id=row["primary_claim_id"],
            # retrievable member cardinality (M15), never the stored raw count — AUDIT ONLY
            member_count=retrievable_counts.get(row["cluster_id"], 1),
            authority_tier=int(row["authority_tier"]),
            advisory=bool(row["advisory"]),
            # corroboration strength = DISTINCT doc_ids among those members (design §5.6)
            distinct_doc_count=len(distinct_docs.get(row["cluster_id"], ())) or 1,
            boundary=bool(row["boundary"]),
            # N2 (s147-n2): what a renderer needs to show a negating primary claim negated (display only)
            polarity=row["polarity"],
            value_raw_extractor=row["value_raw_extractor"],
            claim_language=row["primary_language"],
            quote=_negating_quote(row),
        )
        for row in rows
    ]

    return views, member_ids, languages


def _unclustered_claims(
    conn: Connection,
    entity_id: UUID,
    *,
    max_rows: int = _DEFAULT_MAX_ROWS,
    trunc: list[str] | None = None,
    denials: bool = False,
):
    """The entity's non-superseded, retrievable, active-doc claims that carry NO cluster.
    ``denials``: ONLY the unconfirmed ones of the denial rule (OI-1255; ``PageInput.unconfirmed_denials``).

    These are the text-valued and otherwise uncomparable (``si:null``) claims: ``norm_key`` is
    None for them (identity.py), so ``cluster``/resolve never assigns a ``cluster_id``, and they
    are invisible to ``_cluster_views``. The pinned recipe (plan lines 252-253) folds "its text
    claims" into an ENTITY page's contributing set so that adding/editing/removing one changes
    ``claim_set_hash`` (regen freshness) and so a ``[[claim:CLAIM_ID]]`` marker on it resolves.

    Session 11 (fix 2): also carries each claim's attribute name + verbatim ``value_raw`` as an
    :class:`UnclusteredClaimView`, so the composer can SUPPLY these ids to the overview model
    (previously they were resolvable but never handed over — the E2 lint-failure mode). Ordered
    ``authority_tier, claim_id`` so the OI-92 budget's greedy prefix keeps the highest-authority
    claims and the model-facing prompt is deterministic. Returns (tuple[UnclusteredClaimView],
    list[language]).
    """
    rows = (
        conn.execute(
            text(
                "SELECT c.claim_id, c.language, c.value_raw, c.advisory,"
                "       c.polarity, c.value_raw_extractor, c.quote,"
                "       at.canonical_name AS attribute_name"
                " FROM km.claims c"
                " JOIN km.chunks ch ON ch.chunk_id = c.chunk_id AND ch.retrievable"
                " JOIN km.documents d ON d.doc_id = c.doc_id AND d.status = ANY(:statuses)"
                " JOIN km.attributes at ON at.attribute_id = c.attribute_id"
                " WHERE c.entity_id = :e AND c.cluster_id IS NULL AND c.superseded_by IS NULL"
                f" AND {hide_predicate('c')}"
                # W1-7 / OI-1132 S8 (a): a recovered fact with no row (a word fact) is never an overview claim line,
                # never citable on the page and no part of its freshness key: it changes no page
                # (owner R-147-348: a denial of DENIAL_RULE is read apart, for its row in the table)
                + (
                    " AND c.support #>> '{boundary,rule}' = :rule"
                    if denials
                    else " AND c.support -> 'boundary' IS NULL"
                )
                + " ORDER BY c.authority_tier, c.claim_id"
                " LIMIT :lim"
            ),
            {
                "e": entity_id,
                "statuses": list(_ACTIVE_STATUSES),
                "lim": max_rows,
                **({"rule": DENIAL_RULE} if denials else {}),
            },
        )
        .mappings()
        .all()
    )
    _note_truncation(trunc, "unclustered_claims", len(rows), max_rows)
    views = tuple(
        UnclusteredClaimView(
            claim_id=r["claim_id"],
            attribute_name=r["attribute_name"],
            value_display=r["value_raw"],
            advisory=bool(r["advisory"]),
            polarity=r["polarity"],
            value_raw_extractor=r["value_raw_extractor"],
            claim_language=r["language"],
            quote=_negating_quote(r),
        )
        for r in rows
    )
    return views, [r["language"] for r in rows]


def _negating_quote(row: RowMapping) -> str | None:
    """OI-1289: the source's own words, for a NEGATING fact only (every other view stays as small as it was)."""
    return row["quote"] if row["polarity"] == NEGATES else None


# --------------------------------------------------------------------------- source text beside an unconfirmed fact
#: OI-1318: which of the spans ``s(k, doc_id, a, b)`` also state an UNCONFIRMED fact: an advisory fact, of whatever
#: entity, whose own quote overlaps the span. Unconfirmed as the lever reads it: a fact whose row is led by a
#: non-advisory fact the store shows says what that row says, so it is confirmed. By spans, never by words.
_BESIDE_UNCONFIRMED_SQL = (
    "SELECT DISTINCT s.k FROM ({spans}) s"
    " JOIN km.chunks ch ON ch.doc_id = s.doc_id AND ch.char_start < s.b AND s.a < ch.char_end"
    " JOIN km.claims u ON u.chunk_id = ch.chunk_id AND u.advisory"
    "  AND u.char_start < s.b AND s.a < u.char_end"
    " WHERE NOT EXISTS (SELECT 1 FROM km.clusters k JOIN km.claims p ON p.claim_id = k.primary_claim_id"
    "  JOIN km.chunks pch ON pch.chunk_id = p.chunk_id AND pch.retrievable"
    "  JOIN km.documents pd ON pd.doc_id = p.doc_id AND pd.status = ANY(:statuses)"
    "  WHERE k.cluster_id = u.cluster_id AND NOT p.advisory AND p.superseded_by IS NULL)"
)
_QUOTES_BESIDE_UNCONFIRMED_SQL = _BESIDE_UNCONFIRMED_SQL.format(
    spans="SELECT claim_id AS k, doc_id, char_start AS a, char_end AS b FROM km.claims"
    " WHERE claim_id = ANY(CAST(:ids AS text[]))"
)
_SPANS_BESIDE_UNCONFIRMED_SQL = _BESIDE_UNCONFIRMED_SQL.format(
    spans="SELECT 1 AS k, x.* FROM unnest(CAST(:docs AS uuid[]), CAST(:a AS int[]), CAST(:b AS int[]))"
    " AS x(doc_id, a, b)"
)
#: Where the description stands in the documents: it is the quote of the fact or relation the entity was minted from (or
#: described again from, km.removal.describe), cleaned and cut at 2,000 characters.
_DESCRIPTION_SOURCES_SQL = (
    "SELECT c.doc_id, c.char_start, c.char_end, NULL AS quote, NULL AS chunk_text FROM km.claims c"
    " JOIN km.chunks ch ON ch.chunk_id = c.chunk_id AND ch.retrievable"
    " JOIN km.documents d ON d.doc_id = c.doc_id AND d.status = ANY(:statuses)"
    f" WHERE c.entity_id = :e AND c.superseded_by IS NULL AND {hide_predicate('c')}"
    f" AND left({sql_clean_surface('c.quote')}, 2000) = :description"
    " UNION ALL"
    " SELECT r.doc_id, ch.char_start, ch.char_end, r.quote, ch.text FROM km.relations r"
    " JOIN km.chunks ch ON ch.chunk_id = r.chunk_id AND ch.retrievable AND ch.kind IN ('text', 'table')"
    " JOIN km.documents d ON d.doc_id = r.doc_id AND d.status = ANY(:statuses)"
    " WHERE (r.subj_id = :e OR r.obj_id = :e)"
    f" AND left({sql_clean_surface('r.quote')}, 2000) = :description"
)
#: A description a PERSON wrote (``km concepts seed``: its audit row names no document) quotes no document.
_DESCRIBED_BY_A_PERSON_SQL = (
    "SELECT EXISTS (SELECT 1 FROM km.audit_log WHERE action = 'concepts.seed'"
    " AND ref ->> 'entity_id' = :e AND NOT ref ? 'doc_id')"
)


def description_unconfirmed(conn: Connection, entity_id: UUID, description: str) -> bool:
    """OI-1318: may the description state something no confirmed fact states? It is a verbatim quote, so it is looked for
    among the quotes of the entity's own shown facts and relations: True when an unconfirmed fact overlaps one of those
    places, and when there is no such place (the fact it came from is gone, hidden or another entity's: nothing on this
    page stands behind it), unless a person wrote it."""
    if not description.strip():
        return False
    statuses = list(_ACTIVE_STATUSES)
    rows = conn.execute(
        text(_DESCRIPTION_SOURCES_SQL),
        {"e": entity_id, "description": description, "statuses": statuses},
    ).all()
    spans: set[tuple[UUID, int, int]] = set()
    for doc_id, start, end, quote, chunk_text in rows:
        span = (
            (start, end)
            if quote is None
            else locate_relation_span(
                chunk_text=chunk_text, chunk_char_start=start, chunk_char_end=end, quote=quote
            )
        )
        if span is not None:
            spans.add((doc_id, span[0], span[1]))
    if not spans:
        return not conn.execute(
            text(_DESCRIBED_BY_A_PERSON_SQL), {"e": str(entity_id)}
        ).scalar_one()
    docs, a, b = zip(*spans, strict=True)
    beside = conn.execute(
        text(_SPANS_BESIDE_UNCONFIRMED_SQL),
        {"docs": [str(d) for d in docs], "a": list(a), "b": list(b), "statuses": statuses},
    ).first()
    return beside is not None


def quotes_beside_unconfirmed(conn: Connection, claim_ids: Iterable[str]) -> frozenset[str]:
    """OI-1318: those of ``claim_ids`` whose quote also states an unconfirmed fact."""
    ids = sorted(set(claim_ids))
    if not ids:
        return frozenset()
    p = {"ids": ids, "statuses": list(_ACTIVE_STATUSES)}
    return frozenset(conn.execute(text(_QUOTES_BESIDE_UNCONFIRMED_SQL), p).scalars())


def _distinct_doc_count(conn: Connection, claim_ids: list[str]) -> int:
    if not claim_ids:
        return 0
    return conn.execute(
        text("SELECT count(DISTINCT doc_id) FROM km.claims WHERE claim_id = ANY(:ids)"),
        {"ids": claim_ids},
    ).scalar_one()


# --------------------------------------------------------------------------- page standing (K3 lane L6)
def page_levers(cfg: Config | Mapping[str, Any] | None) -> GraphLevers:
    """The [graph] levers of ``cfg`` (a Config, its toml dict, or None = every lever off), read through the contract's
    one strict reader (km.graph.contract.levers; CONTRACT-K3 3.5). A worker passes its effective view (ctx.config)."""
    if cfg is None:
        return graph_levers({})
    toml = cfg if isinstance(cfg, Mapping) else getattr(cfg, "toml", None)
    return graph_levers(toml if isinstance(toml, Mapping) else {})


def page_subject_stands(standing: str | None, terms: str) -> bool:
    """May a row of this ``standing`` be a page's subject (DESIGN-KG 1.6, 1.2 H-4)? NULL (no rule has read the row: every
    row of today's store) and 'entity' may; a 'term' only while [graph].terms is "entity"; a 'holder' never has a page,
    and a 'retired' row never does whatever [graph].enabled says (PLAN-W11DEL AL-2.4, AL-2.8)."""
    if standing is None or standing == "entity":
        return True
    return standing == "term" and terms == "entity"


#: The VISIBLE facts of each entity (DESIGN-KG 1.6 P-a, the floor while page standing is off): not superseded, on a
#: retrievable passage of a live document (the projection's own population, M15), and not hidden (1.7).
_VISIBLE_FACTS_FROM = (
    " JOIN km.chunks ch ON ch.chunk_id = c.chunk_id AND ch.retrievable"
    " JOIN km.documents d ON d.doc_id = c.doc_id AND d.status = ANY(:statuses)"
    " WHERE c.entity_id = ANY(CAST(:ids AS uuid[])) AND c.superseded_by IS NULL"
    f" AND {hide_predicate('c')}"
)
_VISIBLE_FACTS_SQL = (
    "SELECT c.entity_id, count(*) AS facts, count(DISTINCT c.chunk_id) AS chunks FROM km.claims c"
    + _VISIBLE_FACTS_FROM
    + " GROUP BY c.entity_id"
)


def visible_facts(conn: Connection, entity_ids: Iterable[UUID]) -> dict[UUID, tuple[int, int]]:
    """``{entity_id: (visible facts, distinct chunks they come from)}``; an entity with none is absent."""
    ids = sorted({str(e) for e in entity_ids})
    if not ids:
        return {}
    return {
        r[0]: (int(r[1]), int(r[2]))
        for r in conn.execute(
            text(_VISIBLE_FACTS_SQL), {"ids": ids, "statuses": list(_ACTIVE_STATUSES)}
        ).all()
    }


def passage_identity_sql(column: str) -> str:
    """WHAT MAKES TWO PASSAGES ONE (OI-1379, R-147-354): their text in ``column`` with spaces, line breaks, no-break
    and zero-width signs left out. So the same passage stored again (a copy of a document) adds no second one."""
    return (
        f"md5(regexp_replace({column}, "
        "'[\\s\\u00a0\\u202f\\u200b\\u200c\\u200d\\u2060\\ufeff]+', '', 'g'))"
    )


#: The passage floor's two counts, over the same visible facts. Grouped to (thing, passage row) first: the text is
#: read and hashed once a passage, not once a fact (a thing may have thousands of facts on a few dozen passages).
_FLOOR_SQL = (
    f"SELECT t.entity_id, sum(t.facts) AS facts, count(DISTINCT {passage_identity_sql('p.text')}) AS passages FROM"
    " (SELECT c.entity_id, c.chunk_id, count(*) AS facts FROM km.claims c"
    + _VISIBLE_FACTS_FROM
    + " GROUP BY c.entity_id, c.chunk_id) t JOIN km.chunks p ON p.chunk_id = t.chunk_id GROUP BY t.entity_id"
)


def below_off_floor(
    conn: Connection, entity_ids: Iterable[UUID], *, levers: GraphLevers
) -> set[UUID]:
    """The entities under the floor that applies while page standing is off (DESIGN-KG 1.6 (i)): fewer than
    [graph.pages].off_floor_min_facts visible facts, or facts from fewer than off_floor_min_passages passages."""
    ids = {UUID(str(e)) for e in entity_ids}
    if not ids:
        return set()
    passages = levers.pages_off_floor_min_passages
    if passages > 1:
        rows = conn.execute(
            text(_FLOOR_SQL),
            {"ids": sorted(map(str, ids)), "statuses": list(_ACTIVE_STATUSES)},
        ).all()
        counts = {r[0]: (int(r[1]), int(r[2])) for r in rows}
    else:  # one passage is any fact at all: no text is read
        counts = visible_facts(conn, ids)
    return {
        e
        for e in ids
        if counts.get(e, (0, 0))[0] < levers.pages_off_floor_min_facts
        or counts.get(e, (0, 0))[1] < passages
    }


#: P-b: the distinct name keys of each entity whose mentions are LOCATED (DESIGN-KG 1.3: an unlocated surface never
#: counts toward page standing), on a retrievable passage of a live document.
_NAME_FORMS_SQL = (
    "SELECT m.entity_id, count(DISTINCT m.name_key) FROM km.entity_mentions m"
    " JOIN km.chunks ch ON ch.chunk_id = m.chunk_id AND ch.retrievable"
    " JOIN km.documents d ON d.doc_id = m.doc_id AND d.status = ANY(:statuses)"
    " WHERE m.entity_id = ANY(CAST(:ids AS uuid[])) AND m.char_start IS NOT NULL"
    " GROUP BY m.entity_id"
)
#: P-c: the relations of each entity to a row with entity standing (the far end passes the standing predicate and is
#: not merged away), on a retrievable passage of a live document; each end read through its own index.
_RELATIONS_TO_STANDING_SQL = (
    "SELECT x.e, count(DISTINCT x.relation_id) FROM ("
    " SELECT r.subj_id AS e, r.obj_id AS other, r.relation_id, r.chunk_id, r.doc_id FROM km.relations r"
    " WHERE r.subj_id = ANY(CAST(:ids AS uuid[]))"
    " UNION ALL"
    " SELECT r.obj_id, r.subj_id, r.relation_id, r.chunk_id, r.doc_id FROM km.relations r"
    " WHERE r.obj_id = ANY(CAST(:ids AS uuid[]))) x"
    " JOIN km.chunks ch ON ch.chunk_id = x.chunk_id AND ch.retrievable"
    " JOIN km.documents d ON d.doc_id = x.doc_id AND d.status = ANY(:statuses)"
    " JOIN km.entities oe ON oe.entity_id = x.other AND oe.merged_into IS NULL AND x.other <> x.e"
    " AND {standing}"
    " GROUP BY x.e"
)
#: P-d: a TIMELINE: one property (category + qualifier, DESIGN-KG 1.7) with two or more visible facts that differ in
#: asserted date or in version scope.
_TIMELINE_SQL = (
    "SELECT DISTINCT c.entity_id FROM km.claims c"
    " JOIN km.chunks ch ON ch.chunk_id = c.chunk_id AND ch.retrievable"
    " JOIN km.documents d ON d.doc_id = c.doc_id AND d.status = ANY(:statuses)"
    " WHERE c.entity_id = ANY(CAST(:ids AS uuid[])) AND c.superseded_by IS NULL"
    f" AND {hide_predicate('c')}"
    " GROUP BY c.entity_id, COALESCE(c.property_category, ''), lower(c.attribute_surface)"
    " HAVING count(DISTINCT c.asserted_at) >= 2 OR count(DISTINCT c.subject_scope) >= 2"
)
#: P-e: a statement pair the conflict plane SHOWS (M-2 disclosed or M-3 preferred, DESIGN-KG 1.8), asked only when the
#: shown-tension predicate's machine bind is true (km.graph.conflicts.plane.machine_show).
_SHOWN_PAIR_SQL = (
    "SELECT DISTINCT x.e FROM unnest(CAST(:ids AS uuid[])) AS x(e)"
    " JOIN km.tensions t ON t.entity_ids @> ARRAY[x.e]"
    " WHERE COALESCE(t.machine_state IN ('disclosed', 'preferred'), false)"
    f" AND {shown_tension_predicate('t')}"
)


def page_standing(
    conn: Connection,
    entity_ids: Iterable[UUID],
    *,
    levers: GraphLevers,
    show_machine: bool,
) -> dict[UUID, tuple[str, ...]]:
    """PAGE STANDING (DESIGN-KG 1.6), computed in code from the store, no model: ``{entity_id: the clauses that hold}``
    over ``entity_ids`` (km.graph.contract.vocab.PAGE_STANDING_CLAUSES order); an entity none holds for maps to ``()``.

      P-a  its visible facts come from two or more chunks;
      P-b  two or more span-backed name forms (located mentions of two name keys);
      P-c  two or more relations to rows with entity standing;
      P-d  a timeline (:data:`_TIMELINE_SQL`);
      P-e  a pair the conflict plane shows (``show_machine``: the caller's machine_show() bind).

    Set-based: one statement per clause for the whole id list, so the census (km.synth.removal) and one regeneration
    share it."""
    ids = sorted({str(e) for e in entity_ids})
    out: dict[UUID, list[str]] = {UUID(e): [] for e in ids}
    if not ids:
        return {}
    p = {"ids": ids, "statuses": list(_ACTIVE_STATUSES)}
    for e, (_facts, chunks) in visible_facts(conn, out).items():
        if chunks >= 2:
            out[e].append("P-a")
    for e, n in conn.execute(text(_NAME_FORMS_SQL), p).all():
        if int(n) >= 2:
            out[e].append("P-b")
    rel_sql = _RELATIONS_TO_STANDING_SQL.format(
        standing=standing_predicate("oe", include_terms=levers.terms != "holder")
    )
    for e, n in conn.execute(text(rel_sql), p).all():
        if int(n) >= 2:
            out[e].append("P-c")
    for (e,) in conn.execute(text(_TIMELINE_SQL), p).all():
        out[e].append("P-d")
    if show_machine:
        for (e,) in conn.execute(text(_SHOWN_PAIR_SQL), {**p, "machine_show": True}).all():
            out[e].append("P-e")
    return {e: tuple(c) for e, c in out.items()}


#: DESIGN-KG 1.6 (iii): each LOCATED name form of the entity with one visible fact of it whose ``entity_surface`` is
#: that form (the fact must be among the page's contributing facts), the lowest claim id per form.
_WRITTEN_AS_SQL = (
    "SELECT DISTINCT ON (m.surface) m.surface, c.claim_id FROM km.entity_mentions m"
    " JOIN km.claims c ON c.entity_id = m.entity_id AND c.entity_surface = m.surface"
    " WHERE m.entity_id = :e AND m.char_start IS NOT NULL"
    " AND c.claim_id = ANY(CAST(:cids AS text[]))"
    f" AND {hide_predicate('c')}"
    # W1-7 / OI-1132 (REVIEW-W17-code m-WA): a fact the safe form recovered cites no name form (its row shows, marked,
    # in the table; the line would show the form unmarked)
    " AND c.support -> 'boundary' IS NULL"
    " ORDER BY m.surface, c.claim_id"
    " LIMIT :lim"
)
#: The most name forms one "written as" line shows.
WRITTEN_AS_MAX = 24


def written_as(
    conn: Connection, entity_id: UUID, contributing: Iterable[str]
) -> tuple[tuple[str, str], ...]:
    """The "written as" line's ``(form, claim id)`` pairs (DESIGN-KG 1.6 (iii)); a form no contributing fact cites is
    used for lookup and not shown. Empty without contributing facts."""
    cids = sorted(set(contributing))
    if not cids:
        return ()
    rows = conn.execute(
        text(_WRITTEN_AS_SQL), {"e": entity_id, "cids": cids, "lim": WRITTEN_AS_MAX}
    ).all()
    return tuple((str(r[0]), str(r[1])) for r in rows)


# --------------------------------------------------------------------------- entity page
def page_subject(conn: Connection, entity_id: UUID, terms: str) -> RowMapping | None:
    """The row of an entity page's subject, or None if it may have no page: gone, merged, or stopped by its standing
    (:func:`page_subject_stands`). Asked by prepare, and by the commit under the page's lock (OI-1276)."""
    ent = (
        conn.execute(
            text(
                "SELECT canonical_name, entity_class::text AS entity_class, description, status,"
                "       merged_into, standing"
                " FROM km.entities WHERE entity_id = :e"
            ),
            {"e": entity_id},
        )
        .mappings()
        .first()
    )
    if ent is None or ent["status"] == "merged" or ent["merged_into"] is not None:
        return None
    return ent if page_subject_stands(ent["standing"], terms) else None


def build_entity_page_input(conn: Connection, entity_id: UUID, cfg: Config) -> PageInput | None:
    """Project an entity's current claim store into a PageInput (None if gone/merged, or if its standing gives it no
    page: K3 lane L6, :func:`page_subject`)."""
    levers = page_levers(cfg)
    ent = page_subject(conn, entity_id, levers.terms)
    if ent is None:
        return None

    synth = cfg.toml.get("synth", {})
    min_fraction = float(synth.get("page_lang_min_fraction", 0.5))

    # OI-195 residue: one cap value + one truncation sink for the whole projection, so a page
    # that hit ANY per-entity cap can disclose it (silent truncation was the defect).
    cap = projection_max_rows(cfg)
    trunc: list[str] = []

    clusters, member_ids, languages = _cluster_views(
        conn, entity_id, modalities=None, max_rows=cap, trunc=trunc
    )
    unclustered, text_languages = _unclustered_claims(conn, entity_id, max_rows=cap, trunc=trunc)
    # OI-1255 (R-147-348): rows of the table only; their languages do not vote on the page's
    denials, _ = _unclustered_claims(conn, entity_id, max_rows=cap, trunc=trunc, denials=True)
    # D-IMPL-431 (INV.01): a page states no relation it cannot point to. An edge whose stored quote does not locate in
    # its chunk stays in km.relations and in the graph; it is not on the page, so what the page shows, what it may cite
    # and what its revision records (AL-6.8) are one set.
    relations = _relations(
        conn,
        entity_id,
        max_rows=cap,
        trunc=trunc,
        include_terms=levers.terms != "holder",
        citable_only=True,
    )
    tension_rows = _tension_rows(conn, entity_id, max_rows=cap, trunc=trunc, cfg=cfg)
    tensions = tuple(_to_tension_view(r) for r in tension_rows)

    # Recipe (plan lines 252-253): entity contributing = cluster primary+members AND text/
    # unclustered claims, UNION relation-backing claims + open-tension pole claims.
    contributing: set[str] = set(member_ids)
    contributing.update(c.claim_id for c in unclustered)
    for r in relations:
        if r.claim_id is not None:
            contributing.add(r.claim_id)
    for r in tension_rows:
        contributing.update(r["pole_claims"])

    # Majority page language spans every one of the entity's claims, clustered or not (Global 10).
    languages = languages + text_languages

    # OI-1318: read only while the lever that acts on it is on
    lever = overview_excludes_advisory(cfg)
    beside: frozenset[str] = frozenset()
    if lever:
        beside = quotes_beside_unconfirmed(
            conn,
            [
                *(c.primary_claim_id for c in clusters if c.quote and not c.advisory),
                *(c.claim_id for c in unclustered if c.quote and not c.advisory),
            ],
        )

    # K3 lane L6 (DESIGN-KG 1.6 (iii)): the "written as" line exists only on the graph's store (the mentions do).
    forms = written_as(conn, entity_id, contributing) if levers.enabled else ()
    # OI-1255: after the name forms (none is cited by such a fact); the key and a document's removal read this set
    contributing.update(c.claim_id for c in denials)

    return PageInput(
        kind="entity",
        entity_id=entity_id,
        topic_slug=None,
        entity_name=ent["canonical_name"],
        entity_class=ent["entity_class"],
        description=ent["description"],
        language=_majority_language(languages, min_fraction),
        clusters=tuple(
            dataclasses.replace(c, quote_unconfirmed=True) if c.primary_claim_id in beside else c
            for c in clusters
        ),
        relations=relations,
        tensions=tensions,
        linked_topic_titles=(),
        contributing_claim_ids=tuple(sorted(contributing)),
        unclustered_claims=tuple(
            dataclasses.replace(c, quote_unconfirmed=True) if c.claim_id in beside else c
            for c in unclustered
        ),
        unconfirmed_denials=denials,
        truncated_sites=tuple(trunc),
        written_as=forms,
        overview_excludes_advisory=lever,
        description_unconfirmed=lever
        and description_unconfirmed(conn, entity_id, ent["description"]),
    )


# --------------------------------------------------------------------------- topic page
def _concept_by_slug(
    conn: Connection, topic_slug: str, *, include_terms: bool = True
) -> tuple[UUID, dict, tuple[UUID, ...]] | None:
    """The active reference-plane concept whose slugify(canonical_name) == topic_slug.

    Returns ``(entity_id, row, colliding_entity_ids)`` or None. ``colliding_entity_ids`` is the
    sorted tuple of the OTHER concepts that slugify to the same slug (empty in the normal case).

    OI-195: this used to read only the first ``_MAX_ROWS`` reference-plane entities
    (``ORDER BY entity_id LIMIT 1000``) and slug-match them in Python — with 6,289 live concepts
    84% were unreachable and the visible 1,000 drifted with every ``gen_random_uuid()`` insert,
    which is 143,757 of 143,766 ``page_input_missing`` regen outcomes (census §5.1). The scan is
    now COMPLETE: keyset pagination on ``entity_id`` in ``_SCAN_BATCH`` chunks, no cap. Matching
    stays in Python — ``slugify`` (NFC + casefold + Unicode ``\\w``) has no proven byte-equivalent
    SQL expression over Cyrillic concept names, and a mismatched SQL slug would silently
    re-introduce exactly this class of unreachability. A persisted slug column + index is the
    Wave-7 G2 optimisation; the honest cost today is ~6.3k rows per topic regen.

    Collisions (census: 111 collisions over 6,159 distinct slugs) resolve DETERMINISTICALLY to
    the lowest ``entity_id`` among ALL matches — well defined only because the full plane is
    scanned, and identical to the old first-hit winner whenever every match was in-window, so
    already-published pages keep their concept identity. The losers are returned rather than
    discarded so the caller can make the collision discoverable state (OI-29): a topic page that
    silently represents one of two same-slug concepts must say so.
    """
    winner: tuple[UUID, dict] | None = None
    others: list[UUID] = []
    after: UUID | None = None
    while True:
        rows = (
            conn.execute(
                text(
                    "SELECT entity_id, canonical_name, entity_class::text AS entity_class,"
                    " description"
                    " FROM km.entities"
                    " WHERE entity_class = 'reference' AND status <> 'merged'"
                    "   AND merged_into IS NULL"
                    # K3 lane L6: a topic page's subject follows standing and the term lever (DESIGN-KG 1.6)
                    f"   AND {standing_predicate('entities', include_terms=include_terms)}"
                    "   AND (CAST(:after AS uuid) IS NULL OR entity_id > CAST(:after AS uuid))"
                    " ORDER BY entity_id"
                    " LIMIT :lim"
                ),
                {"after": str(after) if after is not None else None, "lim": _SCAN_BATCH},
            )
            .mappings()
            .all()
        )
        if not rows:
            break
        for row in rows:
            if slugify(row["canonical_name"]) == topic_slug:
                if winner is None:  # rows arrive in entity_id order -> first match is lowest
                    winner = (row["entity_id"], dict(row))
                else:
                    others.append(row["entity_id"])
        after = rows[-1]["entity_id"]
        if len(rows) < _SCAN_BATCH:
            break
    if winner is None:
        return None
    return winner[0], winner[1], tuple(others)


def _topic_promoted(conn: Connection, topic_slug: str) -> bool:
    """Has this topic had its first human advisory-promotion (``promote_topic_advisory``)?

    Signalled by the audit row that promotion writes (``action='promote_topic_advisory'``,
    ``ref.topic_slug``). Before promotion a topic page projects the concept's ADVISORY
    principle/finding clusters (while ``[claims].reference_plane_advisory`` is on); after
    promotion those same clusters are now authoritative (non-advisory), so the ``advisory_only``
    restriction would exclude them and leave the page empty (0 clusters -> citation lint
    rejects). See ``build_topic_page_input``.
    """
    return (
        conn.execute(
            text(
                "SELECT 1 FROM km.audit_log"
                " WHERE action = 'promote_topic_advisory'"
                "   AND ref->>'topic_slug' = :s LIMIT 1"
            ),
            {"s": topic_slug},
        ).first()
        is not None
    )


def build_topic_page_input(conn: Connection, topic_slug: str, cfg: Config) -> PageInput | None:
    """Project a concept's principle/finding clusters + cross-paper tensions.

    Returns None when no active concept entity slugifies to ``topic_slug``. Tensions are the
    concept's cross-paper ones (pole claims spanning >1 document); relations are not part of
    the topic-page template (Design §6) and are omitted.

    Cluster selection is advisory-only UNTIL the topic's first human advisory-promotion: before
    promotion the reference-plane material is born advisory and rendered with advisory markers;
    after ``promote_topic_advisory`` the concept's now-authoritative principle/finding clusters
    are no longer advisory, so restricting to ``advisory`` would exclude them and publish an
    EMPTY page. Post-promotion we keep those clusters (``advisory_only=False``).

    C-1 (OI-1191, owner R-147-18 / R-147-20): the advisory-only restriction holds only while
    ``[claims].reference_plane_advisory`` is on (``km.claims.reference_plane``). With it off no
    principle/finding claim is born advisory, so restricting to ``advisory`` would leave an
    unpromoted topic EMPTY in every cell with no other advisory reason; every principle/finding
    cluster projects instead, and a cluster advisory for another reason (``stratum_gate``,
    ``force_accept``, a legacy ``reference_plane`` mark ...) keeps its advisory marker (the
    renderers mark by ``ClusterView.advisory``). Lever on: unchanged.
    """
    found = _concept_by_slug(conn, topic_slug, include_terms=page_levers(cfg).terms == "entity")
    if found is None:
        return None
    concept_id, ent, slug_collisions = found

    synth = cfg.toml.get("synth", {})
    min_fraction = float(synth.get("page_lang_min_fraction", 0.5))

    cap = projection_max_rows(cfg)
    trunc: list[str] = []

    clusters, member_ids, languages = _cluster_views(
        conn,
        concept_id,
        modalities=_TOPIC_MODALITIES,
        advisory_only=(
            reference_plane.advisory_enabled(cfg.toml) and not _topic_promoted(conn, topic_slug)
        ),
        max_rows=cap,
        trunc=trunc,
    )

    tension_rows = _tension_rows(conn, concept_id, max_rows=cap, trunc=trunc, cfg=cfg)
    cross_paper = [r for r in tension_rows if _distinct_doc_count(conn, list(r["pole_claims"])) > 1]
    tensions = tuple(_to_tension_view(r) for r in cross_paper)

    contributing: set[str] = set(member_ids)
    for r in cross_paper:
        contributing.update(r["pole_claims"])

    return PageInput(
        kind="topic",
        entity_id=concept_id,
        topic_slug=topic_slug,
        entity_name=ent["canonical_name"],
        entity_class=ent["entity_class"],
        description=ent["description"],
        language=_majority_language(languages, min_fraction),
        clusters=tuple(clusters),
        relations=(),
        tensions=tensions,
        linked_topic_titles=(),
        contributing_claim_ids=tuple(sorted(contributing)),
        slug_collision_entity_ids=slug_collisions,
        truncated_sites=tuple(trunc),
    )


# ----------------------------------------------------------------- advisory promotion
def promote_topic_advisory(conn: Connection, topic_slug: str, actor_user_id) -> int:
    """HUMAN-only advisory-promotion on a topic's first human touch (baseline §6.3, Global 4).

    Removes the ``'reference_plane'`` (born-advisory) source from ``advisory_reason`` for the
    topic's supporting reference-plane claims — the advisory members of the concept's
    advisory-primary principle/finding clusters, i.e. exactly the claims that back the rendered
    topic sections (mirrors ``_cluster_views(..., modalities=_TOPIC_MODALITIES,
    advisory_only=True)`` member selection, including the M15 retrievable/active-doc visibility
    filter). ``advisory`` follows the REMAINING sources (M20 multi-source array): a claim also
    degraded by ``stratum_gate`` / ``force_accept`` stays advisory — human promotion never
    silently overrides those measured degradations (invariant #5). Writes ONE ``audit_log`` row
    (``ref.basis='topic_first_touch'``, carrying the promoted claim_ids for reversibility) and
    returns the number of claims promoted.

    Idempotent (baseline: promotion is a first-touch event): a re-invocation finds the supporting
    claims no longer carry ``'reference_plane'``, promotes 0, and writes NO audit row. Returns 0
    when no active concept slugifies to ``topic_slug``.

    NOT invoked by any orchestrator stage (Global constraint 4) — only the human adjudication
    route (Task 14) calls it. The caller owns the transaction (this does DB writes only).

    C-1 (OI-1191): unchanged in both states of ``[claims].reference_plane_advisory``. With the
    lever off no NEW claim carries ``'reference_plane'``, so a touch promotes 0 and writes no audit
    row (the topic page already projects every principle/finding cluster); a claim minted while
    the lever was on keeps the reason and stays promotable here.
    """
    found = _concept_by_slug(conn, topic_slug)
    if found is None:
        return 0
    concept_id, _ent, _slug_collisions = found

    promoted = (
        conn.execute(
            text(
                # Remove ONLY the 'reference_plane' (born-advisory) source — mirror the M20
                # advisory_sweep RECOVER pattern — and let ``advisory`` follow whatever measured
                # sources remain (stratum_gate / force_accept). Wholesale-clearing would silently
                # override those measured degradations (invariant #5). The
                # ``'reference_plane' = ANY(...)`` guard both scopes promotion to born-advisory
                # reference-plane claims and makes it idempotent: a re-touch finds the source
                # already removed and promotes 0 (RETURNING is empty), writing no audit row.
                "UPDATE km.claims"
                " SET advisory_reason = array_remove(advisory_reason, 'reference_plane'),"
                "     advisory = (array_remove(advisory_reason, 'reference_plane') <> '{}')"
                " WHERE claim_id IN ("
                "   SELECT c.claim_id FROM km.claims c"
                "   JOIN km.clusters cl ON cl.cluster_id = c.cluster_id"
                "   JOIN km.claims pc ON pc.claim_id = cl.primary_claim_id"
                "   JOIN km.chunks pch ON pch.chunk_id = pc.chunk_id AND pch.retrievable"
                "   JOIN km.documents pd ON pd.doc_id = pc.doc_id AND pd.status = ANY(:statuses)"
                "   JOIN km.chunks ch ON ch.chunk_id = c.chunk_id AND ch.retrievable"
                "   JOIN km.documents d ON d.doc_id = c.doc_id AND d.status = ANY(:statuses)"
                "   WHERE cl.entity_id = :e AND c.superseded_by IS NULL AND c.advisory"
                "     AND 'reference_plane' = ANY(c.advisory_reason)"
                "     AND pc.modality = ANY(:mods) AND pc.advisory"
                " )"
                " RETURNING claim_id"
            ),
            {
                "e": concept_id,
                "statuses": list(_ACTIVE_STATUSES),
                "mods": list(_TOPIC_MODALITIES),
            },
        )
        .scalars()
        .all()
    )

    n = len(promoted)
    if n:
        # C-7 (DESIGN-CONTRADICT-RETURN r1.2): facts left advisory, so they are candidates now: the subject is compared
        # again (queues nothing while the conflict plane's acts are off)
        from km.graph.conflicts import recheck

        recheck.subjects(conn, [concept_id], nonce=f"topic-promote-{concept_id}-{uuid4()}")
    if n:
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref)"
                " VALUES (:actor, 'promote_topic_advisory', CAST(:ref AS jsonb))"
            ),
            {
                "actor": None if actor_user_id is None else str(actor_user_id),
                "ref": json.dumps(
                    {
                        "topic_slug": topic_slug,
                        "basis": "topic_first_touch",
                        "promoted_claim_ids": list(promoted),
                    }
                ),
            },
        )
        # OI-29 session B, class `claims.reference_plane_recover` (design §2.2). The ledger row
        # closes an AUDIT ASYMMETRY, and the asymmetry is the whole point: the reference-plane
        # DEGRADE direction is recorded (advisory_sweep writes a ledger row of its own) while
        # the RECOVER direction left only claim columns, so the advisory-state trail could be
        # reconstructed in one direction and not the other. The audit row above is a HUMAN
        # action record (who promoted what, with the id list a revert needs) and STAYS where it
        # is — this is not a MOVE (design §2.0); the ledger row is the fleet-posture half.
        #
        # `conn=` so the row is atomic with the claim UPDATE it describes: a promotion that
        # rolls back must not leave a recovery in the ledger. `throttle=False` because a topic's
        # first human touch is rare and each one is individually meaningful — throttling would
        # silently drop real recoveries, which is the opposite of what the throttle is for.
        record_degradation(
            "claims.reference_plane_recover",
            severity="info",
            subject_type="topic",
            subject_id=topic_slug,
            detail={"claims_promoted": n, "basis": "topic_first_touch"},
            conn=conn,
            throttle=False,
        )
    return n
