"""Pinned shared types for the Wave 5 synthesis layer.

These are the fixed interfaces of docs/plans/wave-5-synthesis.md — parallel task
agents import them; do not change shapes without updating the plan. Synthesis-side
types live here; the retrieval-side synthesis types (PageRef, RouteDecision,
SynthContext, TensionCoverageResult) live in km.retrieval.types (Phase C).

Provenance contract: page prose cites the claim store via CITE_MARKER_RE markers,
resolved by the deterministic citation lint (km.synth.lint). Idempotency contract:
claim_set_hash is a pure function of the SORTED contributing claim_ids and EXCLUDES
prose, so an unchanged claim store yields an unchanged hash and regen is skipped.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from uuid import UUID

#: NFR-7 version stamps. Module constants (house style, cf. composer.COMPOSER_VERSION);
#: km.toml mirrors them for admin visibility but the persisted stamp uses these.
GENERATOR_VERSION = (
    "synth-v8"  # -> page_revisions.generator_version (v8: s147-n2 / N2 (REVIEW-V213-code
)
#   section 4, F4) — a NEGATING fact is shown negated on every page surface (km.claims.polarity_display): the
#   properties table and topic sections show R1's pre-strip value or an explicit marker in the page's language, and
#   the overview model's lines carry polarity="negates" with a rule in the user message on a page that has one. The
#   claim store is unchanged, so no claim_set_hash moves: only this bump lets a regen render a page whose claims did not
#   move (the prepare skip is scoped to the CURRENT generator); the v6 prompt file is unchanged. v7: OI-487, owner ruling
#   R-108-10 — the v6 prompt unchanged + the short-id KIND FOLD ([[cluster:N]] / [[relation:N]]
#   expand like c/rel, cite_ids.SHORT_CITE_MARKER_RE) + the German determiner+ordinal lint rejoin
#   (lint._de_ordinal_continues). The bump is what lets the lint-blocked synth-v6 cohort re-render:
#   the R5 prepare skip is scoped to the CURRENT generator. v6: OI-181 S54 campaign —
#   span-verified [[rel:<id>]] citations + entity-page-v6 prompt + continuation-only lint rejoin,
#   all keyed to this constant via entity_page._PROMPT_BY_GENERATOR — the single atomic
#   activation lever, D-IMPL-220. v5: OI-181 R2 + R3 — the
#   short cite ids of v4 are numbered in ONE domain (clusters then claims) so the marker KIND the
#   model writes is no longer load-bearing and `expand_cite_ids` emits the kind the fact actually
#   is (closes census D3 = 1,710 lint items / 32.2%); and the citation lint re-joins sentence
#   fragments the shared bilingual splitter cut on an abbreviation / unbalanced delimiter before
#   applying the per-sentence rule (closes 264 pure splitter false positives, census §4.3). The
#   bump matters because generator_version is part of the regen freshness key: the 1,362
#   never-published and 835 silently-stale pages become re-renderable under v5 instead of
#   re-failing at the same claim_set_hash. v4: OI-96 short cite ids —
#   the model is handed SHORT sequential ids instead of cluster/claim UUIDs and the composer maps
#   its [[c:<n>]] tokens back to real ids before assembly, so a mangled id can no longer sink a
#   page; prompts synth/{entity,topic}-page-v4.md. v3: session-11 lint-fail fixes — unclustered-
#   claim ids supplied to the model, nothing-citable LLM skip, and generator_version joined the
#   regen freshness key so a sweep re-render under a new generator can heal pages the old one
#   could never publish. NB the bump does NOT enqueue anything: regen jobs are minted by
#   resolve/contradict/reextract, and the freshness key only decides whether an already-queued
#   regen renders instead of skipping. km.toml [synth].generator_version mirrors this constant
#   for admin visibility and must be updated alongside it.)
COMPOSER_V2_VERSION = "composer-v2"  # -> answers.composer_version (synthesis answers)
ROUTER_VERSION = "router-v1"  # -> retrieval_traces.router.version

#: Page-prose citation markers (provenance contract). THREE forms, all lint-resolved:
#:   [[c:<cluster_id>]]     cluster_id is a uuid   — the normal clustered-claim case
#:   [[claim:<claim_id>]]   claim_id is the sha256 text PK — text/unclustered claims
#:   [[rel:<relation_id>]]  relation_id is a uuid  — ONE relation edge (OI-181 P1, S54 ruling 1)
#:
#: The ``rel`` form is admitted under the STRICT SPAN CONDITION only: ``km.relations`` carries no
#: char span, so ``km.synth.project`` recovers one deterministically from the stored quote
#: (``km.synth.relation_span``) and offers ONLY the relations whose span was recovered. A relation
#: whose quote does not locate never reaches ``ResolvableIds.relation_ids``, so a ``[[rel:…]]``
#: marker naming it is reported unresolved and the sentence is rejected exactly as before —
#: invariant 1 (every citation resolves to an exact raw span, verified deterministically) holds.
CITE_MARKER_RE = re.compile(r"\[\[(c|claim|rel):([0-9a-f-]{8,64})\]\]")

#: The id in a link to another thing, ``[[<entity_id>|<name>]]`` (OI-1390), with its separator: the name is everything
#: after it, whatever it holds (a pipe, a bracket). A page written before the ids has ``[[<name>]]``.
_LINK_ID_RE = re.compile(r"(?<=\[\[)[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\|")


def plain_links(markdown: str) -> str:
    """``markdown`` with every link as its name alone, as pages were before the ids. The id is for opening the thing: who
    reads the words of a page (a prompt, an embedding, the lint, a line diff) reads them through this."""
    return _LINK_ID_RE.sub("", markdown)


#: The source mark at the end of a line of the relations section (km.synth.render.render_relations).
_RELATION_LINE_MARK_RE = re.compile(
    r"(?m)^(- [→←] \[\[.*\]\]) \[\[rel:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\]\]$"
)


def plain_words(markdown: str) -> str:
    """:func:`plain_links` without the source marks of the relations section either (OI-1396): for a page's embedding,
    which has room for so many characters, and for the comparison of two revisions, where a relation read again has
    another id and says the same. The lint reads the marks: it resolves them."""
    return _RELATION_LINE_MARK_RE.sub(r"\1", plain_links(markdown))


def claim_set_hash(claim_ids: Iterable[str]) -> str:
    """sha256 over the SORTED, newline-joined, de-duplicated contributing claim_ids.

    Prose is deliberately NOT included (plan Global constraint 9): identical claim
    store -> identical hash -> regen skipped. This is what makes regen_pages idempotent.
    """
    joined = "\n".join(sorted(set(claim_ids)))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def relation_token(r: RelationView) -> str:
    """The stable identity of ONE relation edge: direction, predicate, other entity, edge id.

    Extracted (OI-226) so ``km.synth.project.projection_hash`` and
    ``km.synth.diff_gate.relation_delta`` can never disagree about a page's edge set. The delta
    is computed by RE-HASHING a stored revision's claim ids against these tokens, so a shape
    change here silently turns every relation delta into "changed" — the two call sites must
    keep sharing this one function (pinned by an equivalence test).
    """
    return f"rel:{r.direction}:{r.predicate}:{r.other_entity_id}:{r.relation_id}"


def relation_tokens(relations: Iterable[RelationView]) -> tuple[str, ...]:
    """:func:`relation_token` over a page's edges, in projection order."""
    return tuple(relation_token(r) for r in relations)


def advisory_tokens(clusters: Iterable[ClusterView]) -> tuple[str, ...]:
    """OI-1090: the freshness-key tokens of a page's ADVISORY rows — ``adv:<primary_claim_id>`` for every rendered
    cluster whose primary claim is advisory (the row the renderer marks ``⚠ advisory``), sorted and de-duplicated.

    The page RENDERS the flag (``render_properties`` / ``render_topic_sections``) while the key was the claim-id set +
    the relation tokens, so an ``advisory_sweep`` flip left a rendered page ``skipped_unchanged`` with its old marker
    (D-764: 254 live pages still carry it). Folding these tokens into :func:`km.synth.project.projection_hash` makes
    a flip re-key the page in EITHER direction for a revision rendered under this key.

    Tokens exist ONLY for advisory rows, so a page with no advisory row keeps a byte-identical key (no store-wide
    re-key at deploy). The cost of that choice: a revision rendered with a marker under the PRE-OI-1090 key whose
    flags have since ALL cleared hashes to the same value and still skips; ``km pages rerender`` (a forced
    regeneration, D-761) stays the remedy for that legacy population.
    """
    return tuple(sorted({f"adv:{c.primary_claim_id}" for c in clusters if c.advisory}))


def overview_advisory_tokens(page_input: PageInput) -> tuple[str, ...]:
    """OI-1246: the freshness-key tokens of the facts the OVERVIEW leaves out — ``ovx:<claim_id>`` for every advisory
    row's primary claim and every advisory text claim — ONLY while the page is projected with
    ``overview_excludes_advisory`` on; ``()`` otherwise, so with the lever off (and on a page with no advisory fact)
    the key is byte for byte today's.

    Why the key needs them: under the lever the overview's INPUT depends on each fact's flag, and a text claim's flag
    is in no other token (:func:`advisory_tokens` covers rows only). Without them a text fact that ``advisory_sweep``
    DEGRADES would stay stated in a page's overview (``skipped_unchanged``), and at the switch itself a page whose
    claim set did not move would keep the overview composed with its advisory facts. ``ovx:`` is not ``adv:``: a row's
    ``adv:`` token exists in both lever states, so only the ``ovx:`` one re-keys the page when the lever moves."""
    if not page_input.overview_excludes_advisory:
        return ()
    left_out = {c.primary_claim_id for c in page_input.clusters if c.advisory}
    left_out |= {cl.claim_id for cl in page_input.unclustered_claims if cl.advisory}
    return tuple(sorted(f"ovx:{i}" for i in left_out))


def overview_withheld(page_input: PageInput) -> tuple[str, ...]:
    """OI-1318: the NEGATING facts the overview leaves out although they are confirmed: the sentence each stands in also
    states an unconfirmed fact. A negating fact is given to the model with its sentence or not at all (OI-1289: with its
    value alone the model stated the opposite), so it goes with the sentence. The page still shows it: a row has its place
    in the properties table, and a text one is given a row there (:func:`km.synth.render.render_properties_table`)."""
    if not page_input.overview_excludes_advisory:
        return ()
    ids = {c.primary_claim_id for c in page_input.clusters if c.quote_unconfirmed}
    ids |= {cl.claim_id for cl in page_input.unclustered_claims if cl.quote_unconfirmed}
    return tuple(sorted(ids))


def overview_quote_tokens(page_input: PageInput) -> tuple[str, ...]:
    """OI-1318: the freshness-key tokens of what the overview leaves out because its source text also states an
    unconfirmed fact: ``ovdesc`` (the description) and ``ovquote:<claim_id>`` (:func:`overview_withheld`). Only under
    ``overview_excludes_advisory`` and only on such a page: the flag of a fact of ANOTHER entity decides them too, and
    no other token carries it."""
    left_out = page_input.overview_excludes_advisory and page_input.description_unconfirmed
    return (("ovdesc",) if left_out else ()) + tuple(
        f"ovquote:{i}" for i in overview_withheld(page_input)
    )


def denial_tokens(page_input: PageInput) -> tuple[str, ...]:
    """OI-1255 (R-147-348): the freshness-key tokens of the ``⚠ advisory`` marks of ``PageInput.unconfirmed_denials``
    rows, as :func:`advisory_tokens`: their claim ids are in the key already, their flag is not."""
    return tuple(
        sorted(f"adv:{cl.claim_id}" for cl in page_input.unconfirmed_denials if cl.advisory)
    )


def page_advisory_tokens(page_input: PageInput) -> tuple[str, ...]:
    """Advisory rows, advisory overview exclusions and the source text left out with them. ONE definition for
    ``km.synth.project.projection_hash`` and the drafts' ``advisory_tokens`` (``km.synth.revision``), so commit's
    ``relation_delta`` re-hash reproduces the key."""
    return (
        advisory_tokens(page_input.clusters)
        + denial_tokens(page_input)
        + overview_advisory_tokens(page_input)
        + overview_quote_tokens(page_input)
    )


@dataclass(frozen=True)
class ClusterView:
    """One attribute row of a page's mechanical properties table (from a corroboration cluster)."""

    cluster_id: UUID
    attribute_id: UUID
    attribute_name: str
    norm_key: str
    value_display: str  # rendered value_norm/value_raw of the PRIMARY claim, verbatim units
    primary_claim_id: str
    member_count: int  # retrievable/active/non-superseded member cardinality — AUDIT ONLY
    authority_tier: int  # of the primary claim; the properties table orders by this
    advisory: bool  # primary claim advisory -> row rendered with an advisory marker
    #: Corroboration strength = count of DISTINCT ``doc_id``s among the (retrievable, active,
    #: non-superseded) members (design §5.6). This — NOT ``member_count`` — is what the properties
    #: table consumes for the "+N corroborating" badge: N extraction passes of ONE document must
    #: never fake corroboration. Sentinel ``-1`` (default) means "not explicitly sourced"; it then
    #: falls back to ``member_count`` in ``__post_init__`` so every existing ClusterView constructor
    #: keeps its current behavior. ``km.synth.project._cluster_views`` sets the real distinct-doc
    #: value from the members query.
    distinct_doc_count: int = -1
    #: W1-7 / OI-1132 (owner R-147-149; DESIGN-W17-SAFE-r1 S8 (b), 2.12): the row's PRIMARY claim carries the safe
    #: form's boundary key (a fact recovered under R-FA-SB, stored PARTIAL). Such a row stays in the properties table,
    #: marked advisory as today, but is never one of the overview's input rows (``km.synth.project.overview_view``).
    #: Defaulted, so every existing constructor and golden is unchanged.
    boundary: bool = False
    #: N2 (s147-n2): the PRIMARY claim's stored polarity, R1's pre-strip value (``km.claims.value_raw_extractor``,
    #: ``None`` where R1 did not strip) and its language label, so a renderer shows a negating fact negated
    #: (:mod:`km.claims.polarity_display`). Defaulted: an affirming row renders exactly as before.
    polarity: str = "affirms"
    value_raw_extractor: str | None = None
    claim_language: str | None = None
    #: OI-1289: the source's own words of a NEGATING primary claim (``None`` for an affirming one), given to the overview
    #: model with it. OI-1318: ``quote_unconfirmed`` = these words also state an unconfirmed fact; read only while
    #: [synth].overview_excludes_advisory is on (:func:`km.synth.project.overview_without_advisory` leaves the fact out).
    quote: str | None = None
    quote_unconfirmed: bool = False

    def __post_init__(self) -> None:
        if self.distinct_doc_count < 0:
            # frozen dataclass: bypass immutability to backfill the sentinel.
            object.__setattr__(self, "distinct_doc_count", self.member_count)


@dataclass(frozen=True)
class UnclusteredClaimView:
    """A text/unclustered claim supplied to the overview model as a citable fact (session 11).

    These are the entity's ``cluster_id IS NULL`` claims (text-valued / ``si:null`` — no
    ``norm_key``, so resolve never clusters them). Their ids have ALWAYS been lint-resolvable
    (``resolvable_ids`` folds ``contributing_claim_ids`` in), but the composer never handed
    them to the model — on a zero-cluster page it demanded cited prose while supplying nothing
    legal to cite, guaranteeing a lint failure by construction (the E2 mode, 42% of the 83.8%
    never-published pages). The projection now carries the id + display value so the composer
    can emit ``<claim id=… value=…>`` lines the model may cite as ``[[claim:<id>]]``.
    """

    claim_id: str
    attribute_name: str
    value_display: str  # value_raw verbatim (source language, Global 10)
    #: OI-1246: ``km.claims.advisory`` of the claim. Read by the overview's view only while
    #: [synth].overview_excludes_advisory is on (:func:`km.synth.project.overview_without_advisory`); never rendered
    #: into a prompt line. Defaulted, so every existing constructor and golden is unchanged.
    advisory: bool = False
    #: N2 (s147-n2): as :class:`ClusterView`'s three fields, for this claim.
    polarity: str = "affirms"
    value_raw_extractor: str | None = None
    claim_language: str | None = None
    #: OI-1289 / OI-1318: as :class:`ClusterView`'s two fields, for this claim.
    quote: str | None = None
    quote_unconfirmed: bool = False


@dataclass(frozen=True)
class RelationView:
    """One in/out relation edge rendered in a page's relations section."""

    predicate: str
    other_entity_id: UUID
    other_name: str
    direction: str  # 'out' (subj=this) | 'in' (obj=this)
    claim_id: str | None  # relations carry no claim_id; provenance is relation_id
    relation_id: UUID
    #: OI-181 P1 (S54 ruling 1): the CANONICAL-TEXT span recovered from this edge's stored
    #: ``quote`` by ``km.synth.relation_span.locate_relation_span``, or ``None`` when the quote
    #: does not deterministically locate in its chunk. Only a span-bearing relation is offered
    #: as a ``[[rel:<relation_id>]]`` citation target (``project.resolvable_ids``) and only such
    #: an edge stands on a page at all (D-IMPL-431) and is numbered into the prompt's cite-id domain — so a citable relation always
    #: resolves to an exact raw span, like a claim (invariant 1). Defaulted, and deliberately
    #: EXCLUDED from :func:`relation_token`: the freshness key must not move when a span is
    #: recovered, or every page on the plane would republish on this change alone.
    citable_span: tuple[int, int] | None = None


@dataclass(frozen=True)
class PoleView:
    """One resolved pole of an answer-path tension (FR-R5: poles, authority tiers, dates, links).

    Built answer-side (km.retrieval.synth_select) by resolving a ``pole_claims`` id against
    ``km.claims`` JOIN ``km.documents``, so a tension callout can render each pole's value, its
    source, authority tier and effective/asserted date — not just the bare ``[[claim:id]]`` link.
    ``date`` is a display string (``effective_at``/``asserted_at`` rendered, may be ``""``).
    """

    claim_id: str
    value_display: str  # the pole claim's value_raw, verbatim units (Global 10)
    source_title: str  # documents.title (migration 0068) or filename
    authority_tier: int
    date: str  # effective_at/asserted_at as a display string, "" when neither is set
    #: N2 (s147-n2): as :class:`ClusterView`'s three fields, for the pole claim. A pole shows no attribute, so its
    #: negation is shown by the pre-strip value or the marker (in the claim's own language), never left bare (F3).
    polarity: str = "affirms"
    value_raw_extractor: str | None = None
    claim_language: str | None = None


@dataclass(frozen=True)
class TensionView:
    """A tension touching this entity. Pages render all non-dismissed; answers only user-visible."""

    tension_id: UUID
    ttype: str
    status: str
    visibility: str  # 'admin' | 'user'
    dismissed_spurious: bool
    pole_claims: tuple[str, ...]
    engine_rationale: str
    impact: float
    #: Answer-path FR-R5 enrichment: each ``pole_claims`` id resolved to its value/source/tier/date.
    #: OPTIONAL + default empty so the page-path projection (km.synth.project) is unaffected — it
    #: constructs TensionView without poles and the page-side renderer keys on ``pole_claims``.
    poles: tuple[PoleView, ...] = ()


@dataclass(frozen=True)
class PageInput:
    """The deterministic projection handed to the page composer (km.synth.project builds it)."""

    kind: str  # 'entity' | 'topic'
    entity_id: UUID | None
    topic_slug: str | None
    entity_name: str
    entity_class: str
    description: str
    language: str  # majority claim language (plan Global 10)
    clusters: tuple[ClusterView, ...]
    relations: tuple[RelationView, ...]
    tensions: tuple[
        TensionView, ...
    ]  # non-dismissed; rendered mechanically in the tensions section
    linked_topic_titles: tuple[str, ...]
    contributing_claim_ids: tuple[str, ...]  # feeds claim_set_hash
    #: Session 11 (fix 2): the entity's text/unclustered claims as citable views for the
    #: overview model. Their ids are ALREADY in ``contributing_claim_ids`` (hash unchanged);
    #: this is purely the model-facing enrichment. Default () keeps every existing
    #: constructor (and topic pages, which project none today) working unchanged.
    unclustered_claims: tuple[UnclusteredClaimView, ...] = ()
    #: OI-1255 (owner R-147-348; entity pages only): the entity's text denials with no word like "not", stored
    #: UNCONFIRMED under ``km.claims.support.DENIAL_RULE``. Shown in the properties table and nowhere else
    #: (:func:`km.synth.render._unconfirmed_denial_rows`): no overview composer reads this field, whatever the levers.
    #: Their ids are in ``contributing_claim_ids`` (the key, a removal's finder), citable only from that table.
    unconfirmed_denials: tuple[UnclusteredClaimView, ...] = ()
    #: OI-195 (topic pages only): the OTHER active reference-plane concepts whose canonical name
    #: slugifies to this same ``topic_slug``. One slug can only ever address ONE page, so these
    #: concepts are silently unrepresented — a degradation that must be DISCOVERABLE, not
    #: log-only (OI-29). ``render_provenance_footer`` discloses the count, which persists in
    #: ``page_revisions.markdown``; the ids ride here for any downstream consumer. Sorted, and
    #: excluded from ``projection_hash`` (it is over claim_ids + relation tokens), so a
    #: collision never perturbs the freshness key. Empty for entity pages and the normal case.
    slug_collision_entity_ids: tuple[UUID, ...] = ()
    #: OI-195 RESIDUE: the per-entity projection cap sites (``km.synth.project.TRUNCATION_SITES``)
    #: that came back FULL, i.e. this page's claim set may be TRUNCATED. Three live entity pages
    #: published silently truncated sets against the old ``LIMIT 1000`` (census:
    #: eval/reports/session-25/oi195-sibling-maxrows-census.md) and NOTHING said so. Same
    #: disclosure channel as ``slug_collision_entity_ids``: ``render_provenance_footer`` names the
    #: sites, which persists in ``page_revisions.markdown``, so a truncated page becomes queryable
    #: state instead of a log line (OI-29). Projection order, not sorted. Excluded from
    #: ``claim_set_hash`` (that hash is over claim_ids) — but the truncation itself already
    #: changes WHICH claim_ids contribute, so raising the cap re-hashes the page and it
    #: re-renders naturally. Empty in the normal case, keeping the footer byte-stable.
    truncated_sites: tuple[str, ...] = ()
    #: K3 lane L6 (DESIGN-KG 1.6 (iii)): the "written as" line, ``(name form, claim id)`` pairs: each a SPAN-BACKED name
    #: form of the entity (a located mention, DESIGN-KG 1.3) cited by a visible fact whose ``entity_surface`` is that
    #: form; a form with no such fact is not shown. Built only while [graph].enabled is on (the mentions exist only
    #: then); empty otherwise, so the page is byte-identical with the levers off. The claim ids are already in
    #: ``contributing_claim_ids``, so the freshness key does not move for it.
    written_as: tuple[tuple[str, str], ...] = ()
    #: OI-1246 ([synth].overview_excludes_advisory, read by ``km.synth.project.build_entity_page_input``; entity pages
    #: only): the OVERVIEW is composed without the page's advisory facts (rows whose primary is advisory, advisory
    #: text claims; :func:`km.synth.project.overview_without_advisory`). The properties table, relations, tensions and
    #: footer still render from the full page. False (the code default, and every topic page) = today's page byte for
    #: byte.
    overview_excludes_advisory: bool = False
    #: OI-1318: the entity's description may state something no confirmed fact states
    #: (:func:`km.synth.project.description_unconfirmed`); under the lever the overview's input goes without it.
    description_unconfirmed: bool = False


@dataclass(frozen=True)
class ResolvableIds:
    """The SPAN-BACKED cluster/claim/relation ids citable on a page (km.synth.project builds;
    lint consumes).

    Only ids that resolve to an exact raw span are included, so the citation lint cannot pass a
    marker that would violate the provenance invariant (NFR-5). For clusters and claims that is
    the persisted claim's own ``char_start``/``char_end``; for a RELATION (OI-181 P1, S54 ruling
    1) it is the span RECOVERED from its stored quote by ``km.synth.relation_span`` — a relation
    whose quote does not locate is absent here and stays uncitable.

    ``relation_ids`` is defaulted so every pre-existing constructor keeps working AND fails
    CLOSED: a caller that supplies none rejects every ``[[rel:…]]`` marker.

    ``relation_bullet_names`` (session 120, R-120-4 / packet Q4 (A)) — the EXACT neighbour names
    ``km.synth.render.render_relations`` writes in ``- → [[<id>|<other_name>]]`` bullets on THIS page (the lint reads a
    link as its name, :func:`plain_links`).
    The citation lint exempts an unknown-kind-SHAPED token (``[[std::fmt]]``,
    ``[[https://…]]``) only when it equals ``[[`` + one of these names + ``]]`` AND sits on a
    mechanical relation-bullet line — the relation-bullet render<->lint seam. These are NOT
    citation targets (no provenance rides them). Defaulted empty, so every pre-existing
    constructor keeps working and fails CLOSED: with no names supplied the lint is unchanged.
    The set is the CURRENT projection's: a consumer that re-lints a published revision against a
    fresh projection (``pages.lint_spot``) reads a bullet naming a since-merged-away neighbour as
    unknown-kind — a stale bullet to re-render, not an invariant-1 breach. The merge's own
    contradict -> regen_pages chain (1-hop over the re-pointed relations) re-renders that page, so
    the stale bullet is transient, standing only under entity-set truncation, a failed job, or a
    re-render that did not publish (e.g. diff-gate held, lint-failed, overview-degraded, floored,
    no citable content — see ``km.synth.lint`` for the remedy per case).
    """

    cluster_ids: frozenset[str]
    claim_ids: frozenset[str]
    relation_ids: frozenset[str] = frozenset()
    relation_bullet_names: frozenset[str] = frozenset()
    #: OI-1255: claim ids a ``[[claim:…]]`` marker may name ONLY in a row of the mechanical properties table
    #: (``PageInput.unconfirmed_denials``: the row carries the marks, a sentence would not). Never in ``claim_ids``.
    table_claim_ids: frozenset[str] = frozenset()


@dataclass(frozen=True)
class LintResult:
    ok: bool
    unresolved_markers: tuple[str, ...]  # markers that do not resolve to a span-backed id
    uncited_sentences: tuple[
        str, ...
    ]  # assertive prose sentences (outside the interpretive lead) w/o a marker
    #: OI-181 P1: marker-shaped tokens whose KIND is outside the legal set (``c``/``claim``/
    #: ``rel``) — ``[[relation:uses]]``, ``[[cluster:7]]``, a future fabricated kind. Before this
    #: they were INVISIBLE to both checks: not a citation (so the sentence read as uncited, with
    #: no named cause), and not an unresolved marker (so a sentence carrying one BESIDE a good
    #: marker published silently). They are REPORTED, never stripped (R1 strip/downgrade was
    #: rejected by design note — it publishes uncited prose), and they make ``ok`` False.
    #: Defaulted + appended LAST, so existing constructors/comparisons are unaffected.
    unknown_kind_markers: tuple[str, ...] = ()


@dataclass(frozen=True)
class RenderResult:
    """Output of the entity/topic page composers (OI-92).

    The composers used to return a bare ``str``; they now return the assembled ``markdown``
    plus two signals that ``prepare_regen``/``commit_regen`` thread through:

    * ``overview_overflow`` — the overview ``km-generate`` call was rejected with a
      body-matched context-overflow 400 (``is_context_overflow_400``) EVEN under the Layer-1
      budget (a config>server window mismatch). The overview is empty and the page must NOT be
      published (``commit_regen`` files a deduped ``overview_degraded`` page_diff and keeps the
      prior current revision — the degradation is discoverable, OI-29, and re-renderable later).
    * ``capped`` — ``(shown, total)`` fact counts when Layer 1 bounded the overview's INPUT
      context (``shown < total``); ``None`` when every fact fit. It is surfaced in the
      provenance footer (``· overview summarizes N of M facts``), a lint-exempt disclosure. The
      MECHANICAL sections always render every fact, so no page information is lost.
    """

    markdown: str
    overview_overflow: bool = False
    capped: tuple[int, int] | None = None
    #: OI-1338: the page's parts in order and the place of the model's prose among them, so that a prose the citation
    #: lint refuses can be repaired without another render (:meth:`with_overview`). Empty = not recorded.
    sections: tuple[str, ...] = ()
    overview_at: int = -1

    @classmethod
    def of(
        cls,
        sections: Sequence[str],
        *,
        overview_at: int,
        overview_overflow: bool,
        capped: tuple[int, int] | None,
    ) -> RenderResult:
        """The page of ``sections`` (an empty one is left out)."""
        return cls(
            markdown="\n\n".join(s for s in sections if s.strip()),
            overview_overflow=overview_overflow,
            capped=capped,
            sections=tuple(sections),
            overview_at=overview_at,
        )

    @property
    def overview(self) -> str:
        return self.sections[self.overview_at] if self.sections else ""

    def with_overview(self, overview: str, *, footer: str | None = None) -> RenderResult:
        """The same page with another model prose (and ``footer``, its last section); every other section is untouched."""
        i = self.overview_at
        rest = self.sections[i + 1 :]
        return RenderResult.of(
            (*self.sections[:i], overview, *(rest if footer is None else (*rest[:-1], footer))),
            overview_at=i,
            overview_overflow=self.overview_overflow,
            capped=self.capped,
        )


@dataclass(frozen=True)
class RegenDraft:
    """Output of km.synth.revision.prepare_regen (read + LLM only); input to commit_regen (pure writes)."""

    kind: str  # 'entity' | 'topic'
    page_id: UUID | None  # None until the page's first birth (commit creates it)
    entity_id: UUID | None
    topic_slug: str | None
    lock_entity_id: UUID  # entity to advisory-lock (concept entity for topic pages)
    markdown: str
    embedding: tuple[float, ...]
    lint_ok: bool
    new_hash: str  # claim_set_hash(contributing) — prose EXCLUDED (Global 9)
    contributing_claim_ids: tuple[str, ...]
    prev_hash_seen: str | None  # optimistic read in prepare; commit re-reads authoritatively
    #: OI-92: the overview call overflowed the model window even under the Layer-1 budget. When
    #: True, commit_regen takes the NO-PUBLISH ``overview_degraded`` path (keep prior current,
    #: file a deduped page_diff), never publishing a permanently-pinned empty-overview revision.
    overview_overflow: bool = False
    #: Session 11 (fix 1): the projection yields NO citable id (no clusters, no tensions, no
    #: claims) AND no mechanical body (no relations) — there is nothing to publish and nothing
    #: an LLM could legally cite. prepare short-circuits (no render, no embed); commit returns
    #: the 'no_citable_content' outcome with no writes (discoverable via jobs.reason_code, NOT
    #: a page_diff — nothing here is human-actionable; the fix is upstream extraction).
    no_citable_content: bool = False
    #: Session 11 (fix 5, OI-29 class): the FINAL lint failure detail, persisted into the
    #: page_diff ref by _file_page_diff so diagnosing a lint-failed page is one SQL query,
    #: not a live re-render. Empty on a passing draft.
    lint_unresolved: tuple[str, ...] = ()
    lint_uncited: tuple[str, ...] = ()
    #: OI-181 P1: the FINAL attempt's unknown-KIND findings (``[[relation:…]]``, ``[[cluster:N]]``
    #: — see ``LintResult.unknown_kind_markers``), persisted into the page_diff ref by
    #: ``_file_page_diff``. Without this the dominant corpus-A failure class (997 of 1,283 blocked
    #: pages) is diagnosable only by re-reading the markdown: the token appears in NEITHER
    #: ``lint_unresolved`` nor, once the sanitizer fires, as a self-explaining uncited sentence.
    lint_unknown_kinds: tuple[str, ...] = ()
    #: OI-181 R5: prepare found an OPEN no-publish page_diff (basis 'lint'/'overview_degraded')
    #: at THIS (page_id, claim_set_hash) filed by the CURRENT generator, so the render + embed
    #: were skipped before they were paid for (the census's 24,544 discarded renders, 29.2%).
    #: Generator-scoped on purpose: a diff filed by an OLDER generator must NOT suppress the
    #: render — that re-render is the healing path. commit_regen returns the distinct
    #: 'skipped_open_page_diff_prepare' outcome for such a draft (never publishes it, never
    #: treats it as an old worker's coalescing draft).
    open_page_diff_skip: bool = False
    #: FORCED re-render (lane s143-trustrule, review D2 (b)): the job asked for a render although the page's
    #: freshness key is unchanged. The key was the claim-id set + the relation tokens under the current generator,
    #: so a change the page RENDERS but the key does not carry — a claim's ``advisory`` flag, flipped by an
    #: ``advisory_sweep`` — skipped forever and the stored marker went stale. OI-1090 folded the advisory rows into
    #: the key; forcing remains the remedy for a pre-OI-1090 revision whose flags have all cleared. A forced draft WAS rendered
    #: by prepare; ``commit_regen`` lets it past the same-hash idempotency skip and it then takes the normal
    #: lint / diff-gate / publish path (a regeneration from the claim store: INV.02, never an edit of stored
    #: markdown). Set only by a ``regen_pages`` payload carrying ``"force": true`` (``enqueue_forced_regen``).
    forced: bool = False
    #: OI-1138 F3 (session 147 lane s147-pagefresh, controller D-1702): prepare found the freshness key UNCHANGED
    #: under this generator, but the CURRENT published revision, which is also the page's latest revision, carries
    #: a citation marker that no longer resolves against the fresh projection (``km.synth.lint.unresolved_markers``,
    #: the unresolved class of ``pages.lint_spot``'s hard test). The key covers claim ids, relation tokens and advisory tokens but no
    #: cluster ids, so a claim that keeps its deterministic id while its attribute or norm_key moves (an attribute
    #: merge; a re-extract that re-mints the same id) lands in another cluster, and the old cluster becomes a
    #: tombstone the page still cites. Prepare then does NOT return the render-free skip; ``commit_regen`` lets the
    #: draft past the same-hash idempotency skip (as for ``forced``) and it takes the normal stale-prepare / R5 /
    #: lint / diff-gate / publish path. Never set on a floored draft: the floor is evaluated first.
    stale_citations: bool = False
    #: OI-1138 F3 (review m-2): the revision number prepare linted for a ``stale_citations`` draft (its current =
    #: latest revision); ``None`` on every other draft. ``commit_regen`` discards a stale-citations draft whose page
    #: gained a revision since (``skipped_stale_prepare`` + requeue): its key did not move, so the hash-based
    #: stale-prepare guard alone would let two such drafts of one page both publish.
    prev_rev_seen: int | None = None
    #: 2b (session-39 Package 2 §3): the target is a PROVISIONAL entity below
    #: ``[synth].provisional_page_min_claims``, so prepare short-circuited BEFORE the render and
    #: the embed — zero LLM cost by construction. commit_regen returns the labelled
    #: ``below_provisional_claim_floor`` outcome and performs ZERO writes: no pages row is
    #: fabricated on a first birth, and an EXISTING published page is left exactly as-is
    #: (keep-last-projection). Entity kind only; ACTIVE entities and TOPIC pages are never
    #: floored in v1. AM-1: commit branch 1b explicitly excludes these drafts — they are
    #: render-free BY DESIGN and requeueing one spins forever on a job prepare will floor again.
    floored: bool = False
    #: OI-226: the projection's RELATION EDGE tokens (:func:`relation_tokens`), carried from
    #: prepare so commit can compute the relation-aware delta persisted on every filed
    #: ``page_diff``. Relations contribute no claim id, so ``contributing_claim_ids`` — and
    #: therefore ``claim_delta`` — cannot see an edge change; these tokens re-derive it against
    #: the prior published revision's stored ``claim_set_hash``. Empty default: a draft that
    #: files no page_diff needs none, and an absent/stale set reads as "changed" (fail-safe).
    relation_tokens: tuple[str, ...] = ()
    #: OI-1090: the projection's ADVISORY-row tokens (:func:`advisory_tokens`), carried from prepare beside
    #: ``relation_tokens`` so commit's ``relation_delta`` re-hash reproduces the key, which folds them in. Without
    #: them every page with an advisory row would read "changed" forever. Empty default = no advisory row.
    #: OI-1246: built by :func:`page_advisory_tokens`, so the overview's ``ovx:`` tokens ride here too (lever on).
    advisory_tokens: tuple[str, ...] = ()
    #: K3 lane L6 (DESIGN-KG 1.6 (iv); W11-DEL A38.3; PLAN-W11DEL AL-6.8): the ids of EVERY relation the projection
    #: shows (cited by a marker or only rendered as a bullet), written to ``page_revisions.contributing_relation_ids`` so
    #: that a relation delete finds its pages without parsing markdown, and checked by the stale-draft guard (AL-6.4).
    relation_ids: tuple[str, ...] = ()
    #: K3 lane L6 (AL-6.4): the ids of the clusters the projection rendered. With ``contributing_claim_ids`` and
    #: ``relation_ids`` it is every id the draft can cite: the citation lint admits a marker only from the projection's
    #: pool (km.synth.project.resolvable_ids), so the stale-draft check reads these and never the markdown.
    cluster_ids: tuple[str, ...] = ()
    #: K3 lane L6 (DESIGN-KG 1.6 (iv), MG-7): the page-standing clauses that held (``P-a`` .. ``P-e``), computed only
    #: while [graph].enabled is on and [graph.pages].standing is "on"; None = not computed (the column stays NULL).
    standing_clauses: tuple[str, ...] | None = None
    #: the digest of the description the page was written from; None = not recorded (a render-free draft)
    description_sha256: str | None = None
    #: (description, its vector) of a subject a document removal described again (km.removal.describe, R-147-193)
    description_vector: tuple[str, tuple[float, ...]] | None = None
    #: K3 lane L6 (DESIGN-KG 1.6 (iv); KG-REQ 7.8 X-2): the engine root the generating endpoint reported, read only
    #: while [graph].enabled is on; None = not read or unreadable (the column stays NULL: "not recorded").
    generator_root: str | None = None
    #: K3 lane L6 (DESIGN-KG 1.6 (i); RC-1): WHICH floor a ``floored`` draft fell under, and so the outcome status:
    #: today's provisional floor, or one of the graph's two endings (km.graph.contract.vocab.PAGE_ENDINGS).
    floor_ending: str = "below_provisional_claim_floor"
    #: OI-1338: how the model's prose was repaired after it failed the citation lint (km.synth.lint.OVERVIEW_REPAIRS),
    #: None = the prose is as the model wrote it. A published repair is the job's reason_code ``published_<repair>``.
    overview_repair: str | None = None
    #: OI-1339: prepare rendered this page and saw NO revision of it (no page row, or the row an old lint failure left).
    #: A revision that is there at the commit was then written since: the draft is stale (``skipped_stale_prepare``).
    first_revision: bool = False


class SubjectLocked(RuntimeError):
    """OI-1339: another transaction (a link commit, a merge, a removal) holds the page's subject. Nothing was written; the
    job goes back to the queue FREE (km.orchestrator.outage) a few seconds later. Raised before the render, and at the
    commit only past its bound (km.synth.regen_pages)."""


@dataclass(frozen=True)
class RegenOutcome:
    #: Closed set: 'skipped_unchanged' | 'skipped_generator_requeue' | 'skipped_stale_prepare' |
    #: 'skipped_open_page_diff' | 'published' | 'lint_failed' | 'diff_flagged' |
    #: 'overview_degraded' | 'no_citable_content' | 'retired_no_citable_content'.
    #: OI-74 split the former single 'skipped' into four distinct causes so the walk can measure
    #: real render amplification (all four share the ``skipped_%`` prefix, so ``LIKE 'skipped%'``
    #: still matches the whole family):
    #:   'skipped_unchanged'          — render-free; claim store unchanged under this generator.
    #:   'skipped_generator_requeue'  — render-free; old worker's coalescing draft, generator
    #:                                  mismatch; a fresh regen is requeued.
    #:   'skipped_stale_prepare'      — MAY have rendered; draft built against a superseded store
    #:                                  view, discarded; a fresh regen is requeued.
    #:   'skipped_open_page_diff'     — ALWAYS rendered; the render is discarded because an open
    #:                                  page_diff at this hash already exists (the ONLY LLM-costing
    #:                                  skip).
    #:   'skipped_open_page_diff_prepare' (OI-181 R5) — render-FREE twin of the above: prepare saw
    #:                                  the same open no-publish page_diff at this hash, filed by
    #:                                  THIS generator, and skipped the render entirely. The two
    #:                                  labels are kept distinct so the campaign can measure how
    #:                                  much of the 29.2% discarded-render class actually moved.
    #: 'page_input_missing' (OI-74) is emitted by the STAGE HANDLER (regen_pages.commit) and, for a
    #: subject that lost its page standing after prepare, by commit_regen (OI-1276) — it is the
    #: labelled no-op when the target no longer projects (entity gone/merged, concept slug with no material); it replaced a bare NULL-reason_code StageResult.
    #: OI-112: this same handler path now ALSO machine-closes the page's open page_diff items
    #: (auto_resolve_page_diffs, reason='target_not_projectable') — the reason_code label is
    #: unchanged, but the page leaves the human review queue with an audited close.
    #: 'overview_degraded' (OI-92) is a no-publish outcome shaped like 'lint_failed': the overview
    #: overflowed the window, so the prior current revision is kept and a deduped page_diff
    #: (basis='overview_degraded') is filed for human review + later re-render.
    #: 'no_citable_content' (session 11) is a no-publish, no-page_diff outcome: the projection
    #: has nothing citable and nothing mechanical to render, so the job completes 'done' with
    #: this reason_code (the discoverability surface) and the page stays unpublished until the
    #: claim store gives it content. It writes NOTHING — correct only for a page that was never
    #: published.
    #: 'retired_no_citable_content' (OI-245, S54) is its LIVE-PAGE twin: same empty projection,
    #: but the page HAS a published revision, so leaving it alone means it goes on serving claims
    #: the projection would no longer include — measured, after quarantining a document, as three
    #: pages still naming the quarantined product (FR-I12 requires exclusion from synthesis, not
    #: just retrieval). commit_regen RETIRES the projection instead (``regen_pages.retire_page``:
    #: current_rev = 0, embedding = NULL, page_revisions untouched — invariant 2) and returns this
    #: distinct label so a census can separate a never-published no-op from a real retirement.
    #: Unlike 'page_input_missing' it does NOT close the page's review items: the condition is
    #: REVERSIBLE and un-quarantine republishes the page.
    #: 'below_provisional_claim_floor' (2b, session 39) — render-FREE and WRITE-FREE: the target
    #: is a PROVISIONAL entity below [synth].provisional_page_min_claims. Deliberately NOT
    #: 'page_input_missing' (that path retires the page and closes its diffs — the wrong side
    #: effects): the last projection, if any, is KEPT, and the page renders again on the first
    #: enqueue at or above the floor. One SQL count over km.jobs.reason_code sizes the cohort.
    #: K3 lane L6 (DESIGN-KG 1.6 (i), (ii); RC-1, R-147-77):
    #:   'below_off_floor'  — [graph].enabled on, page standing off: fewer than [graph.pages].off_floor_min_facts
    #:                        VISIBLE facts, or facts from fewer than off_floor_min_passages passages (OI-1379);
    #:                        render-free and write-free, like today's floor (which it supersedes then).
    #:   'no_page_standing' — [graph].enabled on, page standing on: none of P-a .. P-e holds; render- and write-free.
    #:   'skipped_stale_draft' (AL-6.4) — the draft cites a row that no longer resolves (removed since prepare, or now
    #:                        hidden or on a document that is no longer live): nothing is written; a fresh regen is
    #:                        queued, as for 'skipped_stale_prepare'.
    #:   'withdrawn_<ending>' — [graph.pages].withdraw_on_nonpublish on: the ending <ending> (a floor ending of a
    #:                        published page; or a non-publishing ending of a page whose CURRENT revision cites a
    #:                        missing or hidden row) took the page OFF (``regen_pages.retire_page``: unpublished, out of
    #:                        the page vector arm, history kept). The rest of the ending is unchanged (a diff-flagged
    #:                        revision is still stored, a page_diff still filed).
    status: str
    page_id: UUID | None  # None when the page row was never created (no_citable_content)
    rev: int | None  # the new/flagged rev number, None on skip / no-publish
