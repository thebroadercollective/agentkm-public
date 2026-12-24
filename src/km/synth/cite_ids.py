"""Short, stable citation ids for the page-synthesis prompts (OI-96).

**The problem.** The synth prompts used to hand the model raw ``cluster_id``/``claim_id``
values (36-char UUIDs, 64-char sha256 hexes) and demand a verbatim echo:
``[[c:123e4567-e89b-12d3-a456-426614174000]]``. Models mangle long opaque ids — one retyped
character and ``km.synth.lint`` rejects the marker, the revision is never published and the
page sits as an open ``page_diff``. The failure is SIZE-CORRELATED (more facts → more ids to
echo → more chances to slip), so it hits the largest, highest-value entity pages hardest.

**The fix.** Every fact supplied to the model carries a SHORT sequential id instead
(``<cluster id="7" …>``), and the model cites ``[[c:7]]``. The composer expands those tokens
back to the real ids the moment the model returns, BEFORE the page markdown is assembled — so
the stored page, the citation lint, the embedding, the diff gate, the API and retrieval all
still see real cluster/claim ids. Provenance (invariant 1) is untouched; the model simply
never sees or emits an id it could mangle.

**The follow-on defect (OI-181 R2 / census D3 — "kind confusion").** v4 numbered the two kinds
in SEPARATE 1-based namespaces, so ``1`` meant *both* "cluster #1" and "claim #1" and the
marker KIND (``c:`` vs ``claim:``) was load-bearing. The model does not reliably carry it: the
scored 500-doc run produced **1,710 lint items (32.2% of all lint failures)** whose residual
token was a ``[[c:N]]`` naming a **claim** — 94.6% of a 1,294-token sample was in range of the
claim domain and only 2.8% in range of the cluster domain, and **72.1% of the affected pages
have zero clusters**, i.e. the ``c:`` namespace was empty and *every* such marker was
unresolvable by construction (census §4.2). ``expand_cite_ids`` then left the token verbatim,
the lint reported it, and the page never published.

**The fix (v5): ONE numbering domain.** Clusters and claims share a single 1-based sequence
(clusters first, then claims — each sorted), so a short id names exactly ONE fact and the kind
the model writes is **not load-bearing**: ``expand_cite_ids`` resolves ``N`` in the unified
domain and emits the marker kind the fact ACTUALLY is. Kind confusion is impossible by
construction — and this is *not* the "kind-tolerant expansion" the census rejected, which would
have let a ``claim:`` marker resolve to whichever fact happened to sit at that index in the
*other* namespace. Here there is no other namespace to be wrong about.

Three properties this module guarantees:

1. **Deterministic numbering** — the short id of an id is a pure function of the id SET:
   sorted, de-duplicated, 1-based, clusters then claims (ONE domain, v5). Input order does not
   matter, so the lint-regen retry (``revision.prepare_regen`` re-renders from the SAME
   ``PageInput``) numbers identically and a token means the same thing on both attempts.
   Numbering covers EVERY id on the page, not just the budgeted subset — otherwise the
   numbering would depend on the OI-92 budget, which is itself computed from the rendered line
   lengths, i.e. circularly.
2. **Expansion is supplied-scoped** — short ids are guessable in a way UUIDs are not, so
   ``expand`` rewrites a token ONLY when the id it names was actually handed to THAT generation
   call (``supplying()`` narrows the map to the budget-admitted facts). A citation to a fact the
   model never saw cannot become a resolvable real id.
3. **Nothing is silently dropped** — a token that is out of range, or names an unsupplied fact,
   is left VERBATIM in the prose. It reaches the assembled markdown and ``km.synth.lint``
   reports it as an unresolved marker, which is the loud, auditable failure path (page_diff,
   nothing published). Dropping the token would hide a fabricated citation.

Pure and deterministic: no DB, no LLM, no config.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Iterable

    from km.synth.types import PageInput

#: The SHORT citation-marker form the synth prompts now ask for: ``[[c:7]]`` / ``[[claim:3]]``.
#: Deliberately numeric-only, so it can never collide with the real-id form matched by
#: ``km.synth.types.CITE_MARKER_RE`` (``[0-9a-f-]{8,64}``) — a UUID/sha256 marker emitted by an
#: older generation, or by a model that copied a real id from elsewhere, passes through
#: ``expand_cite_ids`` untouched (backward compatibility).
#:
#: OI-487 (session 108, platform site P1) — the KIND FOLD. The composers render every citable fact
#: under a context tag named ``<cluster id="N">`` / ``<claim id="N">`` / ``<relation id="N">``, so
#: the model's natural spelling of a citation is the TAG name: ``[[cluster:N]]``,
#: ``[[relation:N]]``. Those two spellings are admitted here and nothing else: they are EXACTLY the
#: tag names the composers render (a derived, closed set — ``claim`` was already legal), and the
#: written kind is not load-bearing anyway (one numbering domain; :meth:`CiteIdMap.resolve` ignores
#: it and :func:`expand_cite_ids` rewrites it to the kind the fact IS). What is VERIFIED is
#: unchanged: ``N`` must name a SUPPLIED fact, else the token stays verbatim and the lint fails the
#: page. ``[[relation:<predicate>]]`` (no id), ``[[tension:N]]``, invented or capitalised kinds are
#: untouched. Measured on the E-final store: 416 open lint items carried the shape, <= 400 failed
#: ONLY on it (eval/reports/session-108/lanes/q1/probes/p02).
#:
#: ⚠ SECOND READER NOT WIDENED, BY DECISION (branch review r1, finding 3): the lint's legal-kind set
#: (``lint._LEGAL_MARKER_KINDS`` / ``_MALFORMED_MARKER_RE``) stays ``c|claim|rel``. So an UNSUPPLIED
#: or out-of-range ``[[cluster:N]]`` / ``[[relation:N]]`` (left verbatim here) is reported under
#: ``unknown_kind_markers`` rather than ``unresolved_markers`` — still ``ok=False``, never published —
#: and the re-enqueue tool's ``--marker-kinds cluster,relation`` re-selects such a page at every
#: window, where the R5 same-generator skip makes the render a no-op. Adding the two words to the
#: legal set is NOT safe: ``[[relation:uses]]`` (the OI-181 P1 sanitizer's class) would then be
#: skipped by the unknown-kind reporter AND missed by the malformed-marker pattern — invisible again.
#: Any future widening must be NUMERIC-body-scoped and pin both of those cases.
SHORT_CITE_MARKER_RE = re.compile(r"\[\[(c|claim|rel|cluster|relation):([0-9]{1,9})\]\]")


def _key(value: object) -> str:
    """Canonical string form of an id.

    ``ClusterView.cluster_id`` is a ``UUID`` while ``resolvable_ids``/the lint work in strings;
    normalizing here means a caller may pass either form and get the same short id.
    """
    return str(value)


@dataclass(frozen=True)
class CiteIdMap:
    """The short-id ↔ real-id map for ONE page generation.

    ``cluster_ids``/``claim_ids``/``relation_ids`` are the three arms of ONE numbering DOMAIN
    (OI-181 R2; the relation arm is OI-181 P1): each sorted and de-duplicated, concatenated
    clusters-then-claims-then-relations and numbered 1-based across the concatenation, so short
    id ``n`` names exactly one fact of exactly one kind. ``supplied_*``
    are the ids actually rendered into the prompt for this call — the only ones ``expand`` will
    rewrite. A freshly built map supplies NOTHING (fail-closed: forgetting to call
    :meth:`supplying` expands nothing and the lint fails loudly, rather than silently reopening
    the guessable-id hole).
    """

    cluster_ids: tuple[str, ...]
    claim_ids: tuple[str, ...]
    #: OI-181 P1 (S54 ruling 1): the THIRD arm of the same one domain — the page's SPAN-CITABLE
    #: relation edges (``RelationView.citable_span is not None``). Numbered AFTER clusters and
    #: claims so every pre-existing short id keeps its number, and defaulted empty so a caller
    #: that supplies no relations behaves exactly as before.
    relation_ids: tuple[str, ...] = ()
    supplied_clusters: frozenset[str] = frozenset()
    supplied_claims: frozenset[str] = frozenset()
    supplied_relations: frozenset[str] = frozenset()

    def cluster_short(self, cluster_id: object) -> int:
        """The short id for ``cluster_id``. Raises ``KeyError`` if it was never numbered."""
        return self._short(self.cluster_ids, _key(cluster_id), "cluster")

    def claim_short(self, claim_id: object) -> int:
        """The short id for ``claim_id``. Raises ``KeyError`` if it was never numbered.

        Claims are numbered AFTER every cluster (one shared domain, v5), so the first claim's
        short id is ``len(cluster_ids) + 1``.
        """
        return len(self.cluster_ids) + self._short(self.claim_ids, _key(claim_id), "claim")

    def relation_short(self, relation_id: object) -> int:
        """The short id for ``relation_id``. Raises ``KeyError`` if it was never numbered.

        Relations are numbered AFTER every cluster and every claim (one shared domain), so the
        first relation's short id is ``len(cluster_ids) + len(claim_ids) + 1``.
        """
        return (
            len(self.cluster_ids)
            + len(self.claim_ids)
            + self._short(self.relation_ids, _key(relation_id), "relation")
        )

    @staticmethod
    def _short(domain: tuple[str, ...], key: str, kind: str) -> int:
        try:
            return domain.index(key) + 1
        except ValueError:  # a line rendered from an id outside the map = programming error
            raise KeyError(f"{kind} id not in the cite-id map: {key!r}") from None

    def resolve(self, short: int) -> tuple[str, str] | None:
        """``(marker_kind, real_id)`` for an EXPANDABLE short id, else ``None``.

        The single point of truth for the unified domain: ``short`` is looked up WITHOUT
        reference to whatever kind the model wrote, and the returned ``marker_kind`` (``'c'`` /
        ``'claim'``) is the kind the fact actually IS. That is what makes OI-181's D3 kind
        confusion impossible: the model can write either marker form and still cite the fact it
        was shown under that number. Returns ``None`` when the id is out of range OR names a
        fact that was not supplied to this generation call (fail-loud, see ``expand_cite_ids``).
        """
        n_clusters = len(self.cluster_ids)
        if 1 <= short <= n_clusters:
            real = self.cluster_ids[short - 1]
            return ("c", real) if real in self.supplied_clusters else None
        n_claims = len(self.claim_ids)
        if n_clusters < short <= n_clusters + n_claims:
            real = self.claim_ids[short - n_clusters - 1]
            return ("claim", real) if real in self.supplied_claims else None
        base = n_clusters + n_claims
        if base < short <= base + len(self.relation_ids):
            real = self.relation_ids[short - base - 1]
            return ("rel", real) if real in self.supplied_relations else None
        return None

    def supplying(
        self,
        *,
        cluster_ids: Iterable[object] = (),
        claim_ids: Iterable[object] = (),
        relation_ids: Iterable[object] = (),
    ) -> CiteIdMap:
        """A view of this map whose expandable ids are exactly the ones supplied to the model."""
        return CiteIdMap(
            cluster_ids=self.cluster_ids,
            claim_ids=self.claim_ids,
            relation_ids=self.relation_ids,
            supplied_clusters=frozenset(_key(c) for c in cluster_ids),
            supplied_claims=frozenset(_key(c) for c in claim_ids),
            supplied_relations=frozenset(_key(r) for r in relation_ids),
        )

    def real_cluster(self, short: int) -> str | None:
        """The real cluster_id for an EXPANDABLE short id that names a CLUSTER, else ``None``."""
        hit = self.resolve(short)
        return hit[1] if hit is not None and hit[0] == "c" else None

    def real_claim(self, short: int) -> str | None:
        """The real claim_id for an EXPANDABLE short id that names a CLAIM, else ``None``."""
        hit = self.resolve(short)
        return hit[1] if hit is not None and hit[0] == "claim" else None


def build_cite_id_map(
    *,
    cluster_ids: Iterable[object],
    claim_ids: Iterable[object],
    relation_ids: Iterable[object] = (),
) -> CiteIdMap:
    """Number a page's cluster/claim/relation ids into ONE domain: clusters, then claims, then
    relations, each sorted, de-duplicated, 1-based over the concatenation, order-independent
    (OI-181 R2; the relation arm is OI-181 P1 / S54 ruling 1)."""
    return CiteIdMap(
        cluster_ids=tuple(sorted({_key(c) for c in cluster_ids})),
        claim_ids=tuple(sorted({_key(c) for c in claim_ids})),
        relation_ids=tuple(sorted({_key(r) for r in relation_ids})),
    )


def page_cite_id_map(page_input: PageInput) -> CiteIdMap:
    """The numbering domain of a page: every id a composer can render into its prompt.

    Clusters, the entity's text/unclustered claims, AND tension pole claim ids (the entity
    composer renders ``<pole claim="…"/>``; the topic composer does not, but keeping ONE domain
    definition keeps the two composers' numbering rules identical). Dismissed tensions are
    included so the domain stays a pure function of the ``PageInput`` — the composers' dismissed
    filter changes what is SUPPLIED, never what is numbered.
    """
    return build_cite_id_map(
        cluster_ids=[c.cluster_id for c in page_input.clusters],
        claim_ids=[cl.claim_id for cl in page_input.unclustered_claims]
        + [pc for t in page_input.tensions for pc in t.pole_claims],
        # ONLY span-citable edges are numbered: a relation whose quote does not deterministically
        # locate in its chunk must never be offered to the model as a citable id (invariant 1).
        relation_ids=[r.relation_id for r in page_input.relations if r.citable_span is not None],
    )


def expand_cite_ids(text: str, cite_ids: CiteIdMap) -> str:
    """Rewrite the model's ``[[c:N]]``/``[[claim:N]]`` tokens to real cluster/claim ids.

    The tag-name spellings ``[[cluster:N]]`` / ``[[relation:N]]`` expand exactly like ``c`` / ``rel``
    (OI-487 kind fold, :data:`SHORT_CITE_MARKER_RE`).

    Applied to the model's raw output BEFORE the page is assembled, so everything downstream of
    the composer (lint, storage, embedding, diff gate, API, retrieval) is unchanged. A token
    that is out of range, or that names a fact NOT supplied to this call, is left verbatim for
    the citation lint to reject — never dropped, never guessed.

    OI-181 R2: the marker KIND the model wrote is **ignored** on input and **rewritten** to the
    kind the resolved fact actually is (``[[claim:7]]`` on a cluster becomes ``[[c:<uuid>]]``).
    The id is unambiguous — one domain, one fact per number — so this substitutes zero guessing;
    it removes the 32.2% lint-failure class in which the model cited a claim as ``[[c:N]]`` and
    the token was left unexpanded because the CLUSTER namespace had no such index (often none
    at all: 72.1% of the affected pages have zero clusters).
    """

    def _sub(m: re.Match[str]) -> str:
        hit = cite_ids.resolve(int(m.group(2)))
        return m.group(0) if hit is None else f"[[{hit[0]}:{hit[1]}]]"

    return SHORT_CITE_MARKER_RE.sub(_sub, text)
