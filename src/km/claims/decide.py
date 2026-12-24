"""Decide-band logic + the resolver audit vocabulary for entity resolution (Task 4) — pure.

Turns the merged blocking `Candidate` list into a resolution `Decision` under the pinned
accept/reject bands. Split-over-merge (Global constraint 5) is structural here: the middle
band never auto-merges — it mints a PROVISIONAL entity and files an `entity_merge` review
item against the top candidate (the accept path performs the merge later, M5). Two or more
candidates at/above the accept band require an LLM disambiguation pass before deciding.

Boundary semantics (pinned):
  * ``best.score <= reject_band``  → mint (== reject_band mints);
  * ``best.score >= accept_band``  → resolve (== accept_band resolves), single candidate;
  * ``>= 2`` candidates ``>= accept_band`` → ``needs_llm`` (caller runs the disambiguator,
    then calls :func:`decide_with_llm`);
  * ``reject_band < best.score < accept_band`` → ``mint_provisional_review``.

OI-110 invariant-4 (split-over-merge) guards on the single-accept branch:
  * **homonym guard (OI-17, hardened B2)** — an EXACT-surface trigram win whose winning entity's
    description cosine does not corroborate diverts to review, UNLESS the entity's description is
    provably unassessable (``desc_len == 0``), which would divert every re-encounter by construction.
  * **ANN guard (B1)** — an ANN-arm top candidate at/above accept whose surface is NOT corroborated
    by a trigram hit (``trgm_score < reject_band``) is riding the description embedding alone. Because
    a serving-window anomaly can collapse unrelated entities' embeddings to cosine ≈ 1.0
    (CURRENT-STATE §8; 130 pairs > 0.999, 104 with unrelated names, measured 2026-07-21), a single
    such candidate would auto-merge two unrelated entities with no review item. It is downgraded to a
    provisional mint + entity_merge review instead of auto-resolving — detection of the collapse is
    not required, only the structural guard.

OI-156 recurring-event guard on the ``two_high_llm`` arm (owner-ratified 2026-08-01):
  * **year-token veto** — all five smoke false merges rode this arm, the largest of them
    ``European Grand Prix`` → ``1997 European Grand Prix`` (32 claims, 3 docs, one artefact hard
    tension), and the class is predicted ~90%+ structurally recurrent at run scale. Before the
    LLM's pick is accepted, 4-digit year tokens are compared between the incoming surface and the
    picked candidate's ``canonical_name`` + aliases; a mismatch (or an asymmetry — exactly one side
    dated) DOWNGRADES to the same ``mint_provisional_review`` outcome the B1 guard uses. Fail toward
    review, never toward merge (invariant 4).

Section-label guard (smoke T7 condition 2 branch ii, owner-ratified 2026-08-01):
  * **document-structure label divert** — smoke gate-4 failed on entity ``Appendix B``, which
    accreted 6 claim surfaces and 9 alias forms by absorbing its own sibling section labels
    (``Appendix B.1``, ``B.2.2``, ``B.3`` …) through the ordinary prefix-similarity arms. A
    surface that is *nothing but* a document-structure label is not an entity, so before ANY
    non-hard-id arm can bind it, :func:`section_label_reason` diverts it: mint PROVISIONAL +
    review item + a ``resolver.section_label_divert`` audit row. Fail toward review, never
    toward a merge (invariant 4). The hard-identifier arm and human-adjudicated paths are
    untouched — they are not the accretion mechanism.

Audit vocabulary (OI-150 / OI-151, one design for both gaps). :func:`build_bind_audit_ref` and
:func:`build_mint_audit_ref` live here — pure, no ``conn`` — because BOTH producers
(``resolve.py``, ``relate.py``) already import this module and must emit the byte-same shape;
the field NAMES mirror ``review_refs.build_entity_merge_ref`` so one query reads the bind plane
and the review plane together.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from uuid import UUID

from km.claims.blocking import ANN_CROSS_SCRIPT_VIA, Candidate
from km.claims.false_merge_census import guard_disposition
from km.claims.hardid import harvest_identifiers, normalize_identifier
from km.claims.translit import translit_variants
from km.common.config import ConfigError, cfg_value
from km.common.lang import Script, dominant_script

#: OI-110 B1 / OI-683: the `via` labels whose candidate evidence is the description EMBEDDING
#: alone — the plain ANN arm and arm 4's relabelled cross-script ANN hit (lane O71, R-131-26).
#: ONE set, read by BOTH B1 sites — :func:`decide` (single-candidate branch) and
#: :func:`llm_accept_veto_reason` (the disambiguator-pick guard) — so the two cannot drift apart
#: again (OI-683: the second site tested ``via == "ann"`` after the first was widened).
EMBEDDING_ONLY_VIAS: frozenset[str] = frozenset({"ann", ANN_CROSS_SCRIPT_VIA})

#: audit_log actions this vocabulary owns. ``resolver.bind`` is written by EVERY no-review bind
#: (OI-151 paths B–G; path A keeps its own ``resolver.hard_id_bind``); ``resolver.year_veto``
#: records an OI-156 downgrade. jsonb payload — no migration (km.audit_log.ref is jsonb).
BIND_ACTION = "resolver.bind"
YEAR_VETO_ACTION = "resolver.year_veto"
#: T7 condition 2(ii): a document-structure section label was refused a bind / forced provisional.
SECTION_LABEL_ACTION = "resolver.section_label_divert"
#: OI-170 / R16 condition 2: a near-identifier (designator-token or part_no) collision was refused.
DESIGNATOR_VETO_ACTION = "resolver.designator_veto"
#: OI-151 residual (2): the disambiguator's pick failed a bar a SINGLE-candidate accept must clear.
LLM_ACCEPT_VETO_ACTION = "resolver.llm_accept_veto"

#: The ONE arm both vetoes are exempt from (OI-170 §5(a) rule 4, second clause). Translit /
#: cross-language coalescing is *supposed* to fold `М4272` onto `M4272`; running a
#: designator veto there would fight the machinery that owns the case.
CROSS_LANGUAGE_COALESCE_PATH = "cross_language_coalesce"

#: OI-1087 (session 143): the in-batch coalesce of two would-be MINTS whose surfaces are one name
#: written with a format character where the other has a separator (``km.claims.entity_lint.
#: mint_twin_key``). The same machinery as the cross-language arm, so the same exemption.
FORMAT_VARIANT_COALESCE_PATH = "format_variant_coalesce"

#: OI-1154 D2 (session 146, owner R-146-49; DESIGN-OI1154-1155 r1 D2d): relate's in-document claim-subject arm, applied
#: AFTER decide. A relation end whose exact key (cleaned surface casefold + chunk language) is a claim subject of the
#: SAME document bound to exactly one live entity E is bound to E when decide reached a BAND outcome (mint, middle_band,
#: two_high_llm: no guard spoke) — INDOC_CLAIM_SUBJECT_PATH — or, only where [relate].indoc_bind_over_guard says so,
#: over a GUARD verdict — INDOC_OVER_GUARD_PATH. decide's own accept is never replaced. Both are census paths of their
#: own (km.claims.false_merge_census.DISPOSITION_BY_PATH): the band path is exempt like a copy of resolve's decision;
#: the over-guard path stays in the residual's view.
INDOC_CLAIM_SUBJECT_PATH = "indoc_claim_subject"
INDOC_OVER_GUARD_PATH = "indoc_claim_subject_over_guard"

#: The in-batch coalesce arms (both exempt from the vetoes by rule 4).
COALESCE_PATHS: frozenset[str] = frozenset(
    {CROSS_LANGUAGE_COALESCE_PATH, FORMAT_VARIANT_COALESCE_PATH}
)

#: producer → ``ref.source``. Mirrors ``review_refs._SOURCE_BY_PRODUCER`` deliberately: the two
#: planes are queried together, so a producer must not spell its source differently per plane.
_SOURCE_BY_PRODUCER = {"relate": "relate", "resolve": "resolver"}

#: evidence excerpt cap on a mint row. audit_log is a decision trail, not a text store; the quote
#: itself is reachable through doc_id/chunk_id.
_EVIDENCE_MAX = 200

#: candidate list cap — same 5 ``build_entity_merge_ref`` uses.
_CANDIDATES_MAX = 5


@dataclass(frozen=True)
class Decision:
    action: str  # 'resolve' | 'mint' | 'mint_provisional_review'
    entity_id: UUID | None  # set for 'resolve'
    needs_llm: (
        bool  # True when >=2 candidates >= accept_band (caller runs LLM, then decide_with_llm)
    )
    homonym_divert: bool = False  # OI-17: True only on the exact-trgm homonym guard divert, so the
    # resolve stage's AC-5 provisional-dedup does NOT re-swallow it into a prior provisional target.
    path: str = ""  # OI-110: which band/guard produced this decision — 'mint' | 'resolve' |
    # 'middle_band' | 'two_high_llm' | 'homonym_divert' | 'ann_uncorroborated' | 'llm_new' |
    # 'year_veto' (OI-156).
    # Persisted into the entity_merge review-item ref so the queue is diagnosable (was undiagnosable).
    veto_reason: str | None = None  # OI-156: 'year_mismatch' | 'year_asymmetry' when path ==
    # 'year_veto'. Carried onto the resolver.year_veto audit row so the DECLINE is as legible as
    # the bind would have been. T7-2(ii) reuses it for the matched section-label KEYWORD; OI-170
    # reuses it for 'designator_suffix' | 'designator_substitution' | 'part_no_mismatch'.
    veto_form: str | None = None  # OI-170: the candidate FORM (canonical_name or alias) the
    # surface collided with. Recorded on the veto audit row so BOTH surfaces of the refused merge
    # are in the ledger — the census that found this defect had to re-join entities to get it.
    divert_left_entity_id: UUID | None = None  # OI-151/OI-219: on an LLM-arm veto the entity
    # REFUSED is the disambiguator's pick, which is generally NOT candidates[0]. Both the
    # divert-dedup read and the entity_merge ref must key on it, or the queue asks a human to merge
    # into an unassessed entity and the dedup key disagrees with the ref it is meant to match.
    # None on a genuine OI-17 homonym divert (no LLM pick — candidates[0] IS the refused entity).
    force_provisional: bool = False  # T7-2(ii): this mint must be PROVISIONAL + reviewed even
    # when extraction_conf would have licensed an ACTIVE one. A document-structure label is not
    # a registry entity; it must never be born active and never become a blocking magnet.


def decide(
    candidates: list[Candidate],
    cfg,
    *,
    surface: str = "",
    candidate_names: Iterable[str] | None = None,
    candidate_identifiers: dict | None = None,
) -> Decision:
    """First-pass decision. Returns needs_llm=True when the caller must disambiguate.

    ``surface`` enables the T7-2(ii) section-label guard; it defaults to "nothing to inspect"
    so ad-hoc/eval callers keep the pre-guard behaviour. Both stages always pass it.

    ``candidate_names`` (``canonical_name`` + aliases) and ``candidate_identifiers``
    (``entities.identifiers``) describe **candidates[0]** — the only candidate the single-accept
    branch can bind — and enable the OI-170 pre-accept hook (designator/part_no veto) and, for
    the first time on this arm, the OI-156 year veto. Both default to "nothing to compare", so
    ad-hoc/eval callers keep the pre-guard behaviour; both stages always pass them.
    """
    accept_band = float(cfg_value(cfg, "resolution.accept_band"))
    reject_band = float(cfg_value(cfg, "resolution.reject_band"))

    # T7 condition 2(ii): a BARE document-structure label short-circuits every arm below except
    # hard-id (which the caller has already settled). It never binds and never mints active.
    # `mint_provisional_review` when there is a candidate the normal bands would have taken
    # seriously (an entity_merge item needs a left side worth adjudicating), plain
    # forced-provisional `mint` otherwise — filing a merge item against a sub-reject-band
    # candidate would just be queue noise.
    label = section_label_reason(surface, cfg)
    if label is not None:
        collides = bool(candidates) and candidates[0].score > reject_band
        return Decision(
            action="mint_provisional_review" if collides else "mint",
            entity_id=None,
            needs_llm=False,  # never spend a disambiguation on a section label
            path="section_label_divert",
            veto_reason=label,
            force_provisional=True,
        )

    if not candidates or candidates[0].score <= reject_band:
        return Decision(action="mint", entity_id=None, needs_llm=False, path="mint")

    high = [c for c in candidates if c.score >= accept_band]
    if len(high) >= 2:
        # Ambiguous top-band: defer to the LLM disambiguator. The action here is the
        # conservative fallback (provisional + review) should a caller ignore needs_llm.
        return Decision(
            action="mint_provisional_review", entity_id=None, needs_llm=True, path="two_high_llm"
        )

    best = candidates[0]
    if best.score >= accept_band:  # single candidate at/above accept
        # OI-17 homonym guard: an EXACT-surface trigram win (score 1.0) whose winning entity's
        # description cosine does NOT corroborate is the first-encounter homonym signature — divert
        # to human review (mint provisional B + entity_merge) instead of auto-merging. A non-finite
        # cosine ("cannot assess semantics" — zero/missing description embedding) preserves
        # auto-resolve. Reading with default=None means the guard is a no-op when the key is absent
        # (no KeyError for any cfg lacking it) and only exact-trgm accepts touch the key.
        homonym_min = cfg_value(cfg, "resolution.homonym_min_cosine", None)
        if (
            homonym_min is not None
            and best.via == "trgm"
            and best.score >= 1.0 - 1e-6  # exact pg_trgm surface match (returns 1.0; nearest
            # non-exact ≈ 0.545 — nothing legitimate sits in this band); 1e-6 mirrors the
            # blocking test's own approx(1.0, abs=1e-6) hedge against a locale/pg_trgm shift.
            and best.ann_cosine is not None
            and math.isfinite(best.ann_cosine)
            and best.ann_cosine < float(homonym_min)
            # OI-110 B2: an entity minted with an empty description (desc_len == 0) has an embedding
            # but no assessable semantics — its cosine fails by construction and would divert every
            # re-encounter. None = unknown → preserve the divert; 0 = provably unassessable → don't.
            and (best.desc_len is None or best.desc_len > 0)
        ):
            return Decision(
                action="mint_provisional_review",
                entity_id=None,
                needs_llm=False,
                homonym_divert=True,
                path="homonym_divert",
            )
        # OI-110 B1: invariant-4 guard against collapsed description embeddings. An ANN-arm top
        # candidate at/above accept whose surface is NOT corroborated by a trigram hit
        # (trgm_score < reject_band) is riding the embedding alone. On 2026-07-21 130 entity pairs
        # sat at description-cosine > 0.999 (104 with unrelated names) from a serving-window anomaly
        # (CURRENT-STATE §8): a single such candidate would auto-resolve two unrelated entities with
        # no review item. Downgrade to a provisional mint + entity_merge review (split-over-merge)
        # — never a silent auto-merge. It does NOT require detecting the collapse.
        # Lane O71 (Fable r2 MAJOR-1, owner R-131-26): the guard keys on EMBEDDING-ONLY evidence, not on one
        # label. Relabel-on-tie hands arm 3's opposite-script hits the `ann_cross_script` label; the cross-script
        # cap normally keeps them below accept_band, but with `cross_script_auto_accept` on the cap is lifted and
        # such a hit would otherwise resolve on the embedding alone.
        if (
            best.via in EMBEDDING_ONLY_VIAS
            and best.score >= accept_band
            and best.trgm_score < reject_band
        ):
            return Decision(
                action="mint_provisional_review",
                entity_id=None,
                needs_llm=False,
                path="ann_uncorroborated",
            )
        # OI-170 / R16 condition 2: the LAST gate before the resolver's only guard-free
        # auto-merge. The shared hook runs the OI-156 year veto (unreachable from this arm until
        # now — 60% of all binds) AND the designator/part_no vetoes. Same outcome every other
        # guard on this branch uses: provisional mint + entity_merge review, never a bind.
        veto = pre_accept_veto(
            surface,
            candidate_names,
            identifiers=candidate_identifiers,
            decision_path="resolve",
            member_of_parent=member_of_parent_enabled(cfg),
            one_char_classes=one_char_classes_of(cfg),
        )
        if veto is not None:
            return Decision(
                action="mint_provisional_review",
                entity_id=None,
                needs_llm=False,
                path=veto.path,
                veto_reason=veto.reason,
                veto_form=veto.form,
            )
        return Decision(action="resolve", entity_id=best.entity_id, needs_llm=False, path="resolve")

    # reject_band < best.score < accept_band — middle band: never auto-merge.
    return Decision(
        action="mint_provisional_review", entity_id=None, needs_llm=False, path="middle_band"
    )


def decide_with_llm(
    candidates: list[Candidate],
    llm_pick: UUID | None,
    cfg,
    *,
    surface: str = "",
    picked_names: Iterable[str] | None = None,
    picked_identifiers: dict | None = None,
) -> Decision:
    """Second pass after LLM disambiguation of a >=2-high-candidate surface.

    ``llm_pick`` is the disambiguator's chosen entity_id, or None for NEW. A pick that is
    not among the candidates is treated as NEW (split-over-merge).

    ``surface`` + ``picked_names`` (the picked entity's ``canonical_name`` + aliases) enable the
    OI-156 year-token veto. Both default to "nothing to compare", so ad-hoc/eval callers keep the
    pre-veto behaviour; the stage always passes them.
    """
    valid = {c.entity_id for c in candidates}
    if llm_pick is not None and llm_pick in valid:
        # OI-156 year veto + OI-170 designator/part_no veto, in that order, through the ONE hook
        # `decide()` also uses — an LLM pick is membership-checked only, which is how all five
        # smoke false merges and 5 of the census's 40 designator collisions bound.
        veto = pre_accept_veto(
            surface,
            picked_names,
            identifiers=picked_identifiers,
            decision_path="two_high_llm",
            member_of_parent=member_of_parent_enabled(cfg),
            one_char_classes=one_char_classes_of(cfg),
        )
        if veto is not None:
            # Downgrade to the SAME outcome the B1 ANN guard uses — provisional mint +
            # entity_merge review item — so a human decides. Never bind (invariant 4).
            return Decision(
                action="mint_provisional_review",
                entity_id=None,
                needs_llm=False,
                path=veto.path,
                veto_reason=veto.reason,
                veto_form=veto.form,
                # OI-219: the refused entity is the PICK — carried so the entity_merge ref
                # names it (ref-left fidelity). Deliberately NOT a homonym divert: the
                # divert-dedup path stays keyed off homonym_divert (session-34 caution).
                divert_left_entity_id=llm_pick,
            )
        # OI-151 residual (2): the LLM-accept guard. Runs LAST so every deployed veto keeps its
        # vocabulary and priority; it only ever converts an accept into the same
        # provisional+review outcome the other guards use.
        reason = llm_accept_veto_reason(
            next((c for c in candidates if c.entity_id == llm_pick), None), cfg
        )
        if reason is not None:
            return Decision(
                action="mint_provisional_review",
                entity_id=None,
                needs_llm=False,
                # `homonym_divert` is the EXISTING seam (resolve.py 2b) that makes a divert skip
                # AC-5 provisional dedup. Without it the divert is swallowed straight back into
                # the entity this guard just refused — the Fable-F1 contradiction the year veto
                # hit — writing a veto row and a bind row for the same entity in one transaction.
                homonym_divert=True,
                path="llm_accept_veto",
                veto_reason=reason,
                # OI-151: the refused entity is the PICK, not candidates[0] — carried so the
                # divert-dedup key and the entity_merge ref both name it.
                divert_left_entity_id=llm_pick,
            )
        return Decision(action="resolve", entity_id=llm_pick, needs_llm=False, path="two_high_llm")
    return Decision(
        action="mint_provisional_review", entity_id=None, needs_llm=False, path="llm_new"
    )


def llm_accept_veto_reason(picked: Candidate | None, cfg) -> str | None:
    """OI-151 residual (2): does the disambiguator's pick clear the SINGLE-accept bars? Pure.

    The row's prescription verbatim — *"The LLM's pick is checked only for membership in the
    candidate set, and neither the OI-17 homonym guard nor the OI-110 B1 ANN guard is reachable
    from that branch (both live on the single-candidate branch)."* This is that reachability, not
    a new heuristic: it re-uses the bands and thresholds already pinned in ``[resolution]`` and
    adds no number of its own.

      * ``below_accept_band`` — :func:`decide` can only ever bind a candidate at/above
        ``accept_band``; ``decide_with_llm`` membership-checks only, so ANY candidate in the list
        can be bound, including one below ``reject_band``. Measured on the run's bind ledger
        (2026-08-07, live ``km``, 5,404 ``two_high_llm`` binds): **314 (5.8%)** bound a
        sub-``accept_band`` candidate, **70 (1.3%)** a sub-``reject_band`` one.
      * ``homonym_uncorroborated`` — the OI-17 guard, same predicate and same two exemptions
        (non-finite cosine = unassessable; ``desc_len == 0`` = provably unassessable). Measured:
        **1,258 (23.3%)**. Entity #2 of the OI-149 sample is this case exactly: the resolver's own
        homonym guard diverted the MINT to provisional and the disambiguator then bound onto it
        three times, because the guard was unreachable here.
      * ``ann_uncorroborated`` — the OI-110 B1 guard: an ANN-arm pick whose surface is not
        corroborated by a trigram hit is riding the description embedding alone. Measured:
        **426 (7.9%)** (on the plain ``ann`` label; since OI-683 the clause keys on
        :data:`EMBEDDING_ONLY_VIAS`, which also holds arm 4's ``ann_cross_script`` label).

    Union **1,785 of 5,404 = 33.0%** of LLM-arm binds would divert to review — which is why this
    shipped DARK (``resolution.llm_accept_guard``, code default False) with its flip gated on a replay;
    km.toml now arms it (``llm_accept_guard = true``).

    Two alternatives were MEASURED on the OI-149 labelled sample (30 entities / 43 ``two_high_llm``
    bind rows) and deliberately NOT implemented: a bare description-cosine floor does not separate
    the class (false-bind cosines median 0.760 vs true-synonym 0.707; a 0.65 floor fires on 2/9
    false rows and 8/20 synonym rows — worse than the base rate), and a proper-token-subset
    containment veto fires on 4/9 false rows but also on 8/20 synonym and 14/14 extraction-variant
    rows. The residual whole↔part / hypernym class (OI-149 §3) has no lexical signal to veto on;
    its lever is the disambiguator PROMPT, which is not this seam.
    """
    if picked is None:
        return None
    if not bool(cfg_value(cfg, "resolution.llm_accept_guard", False)):
        return None
    accept_band = float(cfg_value(cfg, "resolution.accept_band"))
    reject_band = float(cfg_value(cfg, "resolution.reject_band"))
    if picked.score < accept_band:
        return "below_accept_band"
    homonym_min = cfg_value(cfg, "resolution.homonym_min_cosine", None)
    if (
        homonym_min is not None
        and picked.via == "trgm"
        and picked.score >= 1.0 - 1e-6
        and picked.ann_cosine is not None
        and math.isfinite(picked.ann_cosine)
        and picked.ann_cosine < float(homonym_min)
        and (picked.desc_len is None or picked.desc_len > 0)
    ):
        return "homonym_uncorroborated"
    # OI-683: keyed on EMBEDDING-ONLY evidence, the same set `decide` reads — arm 4's relabelled
    # `ann_cross_script` hit rides the embedding alone exactly as a plain `ann` hit does.
    if picked.via in EMBEDDING_ONLY_VIAS and picked.trgm_score < reject_band:
        return "ann_uncorroborated"
    return None


# ---------------------------------------------------------------------------
# OI-156 year-token veto (pure)
# ---------------------------------------------------------------------------

#: A 4-digit year in [1800, 2099], bounded by non-digits so a longer digit run ("ISO 19011",
#: "part 12000") never yields one. Script-agnostic: it matches inside RU forms
#: ("26 октября 1997 года") exactly as it does inside EN ones.
_YEAR_RE = re.compile(r"(?<!\d)(1[89]\d{2}|20\d{2})(?!\d)")


def year_tokens(value: str | None) -> frozenset[str]:
    """Every 4-digit year token in ``value`` (a SET — a range or a conflated name yields all)."""
    if not value:
        return frozenset()
    return frozenset(_YEAR_RE.findall(value))


def year_veto_reason(surface: str, names: Iterable[str] | None) -> str | None:
    """OI-156: should this surface be BLOCKED from binding to a candidate with these names?

    ``names`` = the candidate's ``canonical_name`` + every alias, unioned into ONE token set:
    an intersecting year is agreement (an entity that legitimately spans editions does not veto
    a surface naming one of them).

    * ``'year_mismatch'`` — both sides dated, no year in common (``1997 …`` vs ``2004 …``);
    * ``'year_asymmetry'`` — exactly one side dated (``European Grand Prix`` vs
      ``1997 European Grand Prix``) — the class that produced the largest smoke false merge;
    * ``None`` — years agree, neither side is dated, or ``names`` is empty/None (the candidate's
      names could not be assessed; vetoing on ABSENCE of information would divert every pick).
    """
    name_list = [n for n in (names or []) if n]
    if not name_list:
        return None
    surface_years = year_tokens(surface)
    name_years: frozenset[str] = frozenset().union(*(year_tokens(n) for n in name_list))
    if surface_years and name_years:
        return "year_mismatch" if surface_years.isdisjoint(name_years) else None
    if surface_years or name_years:
        return "year_asymmetry"
    return None


# ---------------------------------------------------------------------------
# OI-170 designator-token veto + part_no set-mismatch veto (pure)
# ---------------------------------------------------------------------------
#
# Root cause (docs/progress/session-24/oi170-root-cause.md): `decide()`'s single-accept branch
# is the resolver's ONLY guard-free auto-merge path and also its busiest (16,334 of 27,670
# binds). `Kaltvind KV-880S reefer unit` vs `Kaltvind KV-880 reefer unit` scores pg_trgm 0.8966
# — one trailing `S` in a 27-character phrase is 10% of the trigram signal — and every existing
# guard is attached to a different arm. A corpus-wide read-only census found 40 such bind events
# across 32 entities carrying 489 claims (§4.2/§4.3): recurring events (`1994/1996/1999` folded
# into `1997 European Grand Prix`), standards revisions (`800-38C` ↔ `800-38D`), vaccine dose
# schedules (`Dose 1..4`), engine/part designators (`Ferrari 046…055`, `Ford HB` ↔ `HBA4`).
#
# Band tuning is the wrong lever (§2): raising accept_band 0.83 → 0.90 diverts 501 binds and
# still misses the collisions that scored 0.90–0.94. **The signal is not similarity magnitude,
# it is that the difference lands inside an identifier token.**
#
# The rule is deliberately NARROW, because the same census measured the other side: 170 of the
# 203 in-entity one-token suffix pairs are legitimate morphological alias folding (EN plurals,
# RU case endings, DE adjective inflection). Four independent narrowings keep them out:
# equal token counts, exactly one differing position, an identifier-shaped pair (≥1 side has a
# digit), and a cross-script exemption. A fifth (exact re-encounter) keeps the 15,635 score-1.0
# re-binds untouched.
#
# Direction matters: a veto can ONLY produce a split (provisional mint + entity_merge review),
# never a merge, so it cannot re-open the session-16b over-collapse. Measured cost on the run
# corpus: 40 extra review items over 27,670 binds = 0.14%.

#: Unicode word tokens. `KV-880S` tokenizes to `kv` + `880s`, which is the point: the designator
#: is isolated from the words around it, so the comparison is per-token rather than per-phrase.
_TOKEN_RE = re.compile(r"\w+", re.UNICODE)

#: Cyrillic block test — the cross-script exemption (rule 4). `М4272` (Cyrillic М) vs `M4272`
#: (Latin M) is a homoglyph/transliteration equivalence the translit arm owns, not a designator
#: collision; 20 such binds appear in the census and every one of them is correct.
_CYRILLIC_RE = re.compile(r"[Ѐ-ӿ]")

#: Max trailing characters that still read as a designator SUFFIX rather than a different word
#: (`KV-880`→`KV-880S`, `HB`→`HBA4`, `F92A`→`F92AT`). Bounded so `HB` → `HBA4TURBO` is not one.
_MAX_SUFFIX_CHARS = 3


#: E9 B4 W4.2. Any character in a Han block — the cheap pre-test that keeps `_tokens` on its
#: deployed cost for the RU/EN population. A token with no Han LETTER cannot be Han-dominant
#: (`km.common.lang.script_shares` counts letters and maps them by codepoint range), so the
#: regex miss and `dominant_script(...) is not Script.HAN` are the same answer.
_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]|[\U00020000-\U0002fa1f]")

#: Han numerals, the magnitudes, and the ordinal marker `第`. A one-character difference between
#: `第一阶段` and `第二阶段` is a designator substitution even though neither side carries an
#: ASCII digit — the case `_has_digit` (rule 2) swallows on spaceless Han text.
#: Frozen here with the code (`docs/plans/evolution-2/e9-zh-first-class-plan.md:968`), so a later
#: edit is a visible diff; pinned by `tests/unit/claims/test_han_designator_veto.py`.
_HAN_NUMERALS = frozenset("〇一二三四五六七八九十百千万亿零两第")


def _tokens(value: str | None) -> list[str]:
    r"""Unicode word tokens, with Han runs split PER CHARACTER (E9 B4 W4.2).

    A Han name has no spaces, so ``\w+`` returns ONE token and every per-token comparison below
    is vacuous — E4 hazard 5, and the reason the whole designator veto was inert on Han
    (`eval/reports/session-102/zh-rehearsal/plan-probes/32-w42-veto.txt`). One character per
    token restores the comparison the veto was built for.

    **RU/EN identity:** no Latin or Cyrillic token is Han-dominant, so the returned list is the
    plain ``\w+`` list for every existing surface — asserted on the OI-170 census fixtures by
    `tests/unit/claims/test_designator_veto.py` (unchanged) and directly by
    `test_ru_en_tokenisation_is_byte_identical`.
    """
    if not value:
        return []
    out: list[str] = []
    for tok in _TOKEN_RE.findall(value.casefold()):
        if _HAN_RE.search(tok) and dominant_script(tok)[0] is Script.HAN:
            out.extend(tok)
        else:
            out.append(tok)
    return out


def _has_cyrillic(value: str) -> bool:
    return _CYRILLIC_RE.search(value) is not None


def _has_digit(value: str) -> bool:
    return any(ch.isdigit() for ch in value)


def _identifier_shaped(a: str, b: str, diff: tuple[str, str] | None) -> bool:
    """Rule 2, E9 B4 W4.2: is this pair identifier-shaped rather than morphological?

    Either side carries a DIGIT (today's rule 2, unchanged), **or** the single differing
    character is a Han numeral / ordinal marker. A one-character difference in a spaceless Han
    name carries no digit, so the deployed rule swallowed exactly the class W4.2 exists for.

    **RU/EN identity:** for any non-Han pair the differing characters are never in
    :data:`_HAN_NUMERALS`, so this reduces to ``_has_digit(a) or _has_digit(b)`` — the original
    rule 2 exactly.
    """
    if _has_digit(a) or _has_digit(b):
        return True
    return diff is not None and (diff[0] in _HAN_NUMERALS or diff[1] in _HAN_NUMERALS)


def _designator_pair_kind(a: str, b: str) -> str | None:
    """The veto kind for a single differing (case-folded) token pair, or None.

    ``'designator_substitution'`` — equal length, exactly one character differs
    (`1994`↔`1997`, `800-38c`↔`800-38d`, `046`↔`047`, `dose 1`↔`dose 2`, and — since
    E9 B4 W4.2, on the per-character Han tokens — `第一`↔`第二`, `一号`↔`二号`, `三期`↔`四期`).
    ``'designator_suffix'``       — one is the other plus 1–3 trailing alphanumerics.

    The identifier test now runs BEFORE the cross-script test; outcomes are unchanged because
    both are ``return None`` guards. ⚠ **Rule 4 stays the CYRILLIC test, deliberately**
    (`docs/plans/evolution-2/e9-zh-first-class-plan.md:1040`): it exempts cross-script pairs
    *because the translit arm owns them*, and there is no Han translit arm, so generalising it to
    script inequality would silently disable the veto on the Han↔Latin pairs that have no other
    guard.

    ⚠ **Narrows E4 hazard 5, never closes it.** A same-length pair differing in one NON-numeral
    Han character (`北京…` vs `南京…`) is outside this rule by design and belongs to the W4.1
    trigram fence; SR-1's (c) reachability computation counts that slice.
    """
    if len(a) == len(b):
        diffs = [(x, y) for x, y in zip(a, b, strict=True) if x != y]
        if len(diffs) != 1:
            return None
        if not _identifier_shaped(a, b, diffs[0]):
            return None  # rule 2 (W4.2-widened): not identifier-shaped — the morphology fence
        if _has_cyrillic(a) != _has_cyrillic(b):
            return None  # rule 4: cross-script pair — the translit arm owns it
        return "designator_substitution"
    if not _identifier_shaped(a, b, None):
        return None  # rule 2, verbatim: a SUFFIX pair is identifier-shaped by digit alone
    if _has_cyrillic(a) != _has_cyrillic(b):
        return None  # rule 4
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    extra = long_[len(short) :]
    if 1 <= len(extra) <= _MAX_SUFFIX_CHARS and long_.startswith(short) and extra.isalnum():
        return "designator_suffix"
    return None


def is_known_form(surface: str | None, candidate_forms: Iterable[str] | None) -> bool:
    """Is ``surface`` already an EXACT known form (canonical name or alias) of the candidate?

    Compared on the case-folded token list, so casing and whitespace/punctuation typography do
    not manufacture a "new" surface. A re-encounter is not a merge — see rule 5.
    """
    tokens = _tokens(surface)
    if not tokens:
        return False
    return any(_tokens(form) == tokens for form in (candidate_forms or []) if form)


def designator_veto_reason(
    surface: str,
    candidate_forms: Iterable[str] | None,
    *,
    decision_path: str | None = None,
) -> str | None:
    """OI-170: should ``surface`` be BLOCKED from binding to a candidate with these forms?

    ``candidate_forms`` = the candidate's ``canonical_name`` + every alias (the census keyed on
    ``canonical_name`` alone, which is why its 40 is a lower bound — §4.5).

    Returns ``'designator_suffix'`` / ``'designator_substitution'``, or ``None`` when the pair is
    outside the rule, is a re-encounter, is cross-script, or the arm is exempt. ``None`` on empty
    input: vetoing on ABSENCE of information would divert every bind.
    """
    if decision_path in COALESCE_PATHS:
        return None
    forms = [f for f in (candidate_forms or []) if f]
    surface_tokens = _tokens(surface)
    if not surface_tokens or not forms:
        return None
    if is_known_form(surface, forms):
        return None
    for form in forms:
        form_tokens = _tokens(form)
        if len(form_tokens) != len(surface_tokens):
            continue  # rule 1: equal token counts only
        diff = [(a, b) for a, b in zip(surface_tokens, form_tokens, strict=True) if a != b]
        if len(diff) != 1:
            continue  # rule 1: exactly one differing position
        kind = _designator_pair_kind(*diff[0])
        if kind is not None:
            return kind
    return None


# ---------------------------------------------------------------------------
# OI-604 / R-122-18 / R-126-5 — the MEMBER-OF-PARENT rule (plan numbered Rev 3, row 1)
# ---------------------------------------------------------------------------
# R-122-18: "a numbered member bound into an UNNUMBERED parent IS a false merge (invariant 4)".
# R-126-5 (confirmed): "The reverse direction on a false merge should be treated the same (A)" —
# so the rule reads the UNORDERED pair {surface, form}: it fires when one side equals the other
# plus ONE inserted contiguous DESIGNATOR RUN. Rule 1 above compares equal token counts only, so
# a member one token LONGER than its parent fell outside every arm (plan RC-1, probe p13 (A)).
#
# Kept SEPARATE from designator_veto_reason (not a sixth rule inside it) so that function's
# fixtures read exactly as today and the lever gate sits in ONE place (pre_accept_veto).
# The census readers call member_of_parent_reason DIRECTLY, never through the lever.
#
# Shape vocabulary (the plan's v2 predicate, probes p05/p07/p19; mirrored exactly so the repair's
# dry-run reproduces the planning populations):
#   designator run = 1..3 tokens that are ALL digit-bearing ('digit'; a run of 4-digit years only
#     is the year veto's, never this rule's), OR connector tokens followed by a digit token
#     ('conn'), OR Han numerals / Han counters with >= 1 numeral or digit ('han').
#   the NUMBERED side is also tried through translit_variants (a Cyrillic member vs a GOST/BGN-
#     romanised parent); the base side never is INSIDE designator_member_class (the repair's
#     predicate). member_of_parent_reason adds the cross-script arm (OI-670): a Cyrillic base vs a
#     non-Cyrillic numbered side is also tried through the BASE's translit variants.
#   excluded shapes: the run sits inside ()/[] (acronym, citation marker); a digit glued after a
#     closing bracket at the end (footnote marker); a leading bare integer (section / reference
#     numbers, addresses — the planner's labels split on it, so it is never acted on).
#   general=False (the census v2 reading, used by the repair): the base carries no designator
#     token at all. general=True (MIP-g, used by the veto): the base may carry digits elsewhere.

#: The veto reason (path 'designator_veto', so the outcome and the resolver.designator_veto audit
#: action are the existing ones — never a bind).
MEMBER_OF_PARENT_REASON = "designator_member_of_parent"

#: The km.toml-only lever (ADMIN_EDITABLE_EXCLUDE); code default False.
MEMBER_OF_PARENT_LEVER = "resolution.member_of_parent_veto"

_MOP_CONNECTORS = frozenset({"no", "nr", "number", "num", "n", "номер", "nos"})
_MOP_ROMAN = frozenset(
    {
        "ii",
        "iii",
        "iv",
        "vi",
        "vii",
        "viii",
        "ix",
        "xi",
        "xii",
        "xiii",
        "xiv",
        "xv",
        "xvi",
        "xvii",
        "xviii",
        "xix",
        "xx",
    }
)
_MOP_HAN_COUNTERS = frozenset("号期机组台座条线")
_MOP_MAX_RUN = 3
_MOP_CORE_CLASSES = frozenset({"digit", "conn", "han"})
_MOP_BRACKETED_RE = re.compile(r"\([^)]*\)|\[[^\]]*\]")
_MOP_GLUED_AFTER_BRACKET_RE = re.compile(r"[)\]]\s?\d+\s*$")


def _mop_designator_token(token: str) -> bool:
    return _has_digit(token) or token in _MOP_ROMAN or (len(token) == 1 and token in _HAN_NUMERALS)


def is_unnumbered(form: str | None) -> bool:
    """A non-empty form none of whose deployed tokens is designator-shaped (digit, roman, Han
    numeral) — the census's "unnumbered parent"."""
    tokens = _tokens(form)
    return bool(tokens) and not any(_mop_designator_token(t) for t in tokens)


def _mop_run_class(run: list[str]) -> str | None:
    """The class of an inserted run, or None. Non-core classes ('digit_year_only', 'roman',
    'letter') are RETURNED so the first-match order mirrors the census predicate (p05 run_class);
    the caller keeps only the core ones."""
    if not run:
        return None
    if all(_has_digit(t) for t in run):
        if all(year_tokens(t) and len(t) == 4 for t in run):
            return "digit_year_only"
        return "digit"
    if _has_digit(run[-1]) and all(t in _MOP_CONNECTORS or _has_digit(t) for t in run):
        return "conn"
    if len(run) == 1 and run[0] in _MOP_ROMAN:
        return "roman"
    han_ok = all(
        (len(t) == 1 and (t in _HAN_NUMERALS or t in _MOP_HAN_COUNTERS)) or t.isdigit() for t in run
    )
    if (
        han_ok
        and any(_HAN_RE.search(t) for t in run)
        and any(t in _HAN_NUMERALS or t.isdigit() for t in run)
    ):
        return "han"
    if len(run) == 1 and len(run[0]) == 1 and run[0].isalpha():
        return "letter"
    return None


def _mop_insertion_class(numbered: list[str], base: list[str], *, general: bool) -> str | None:
    """``numbered`` == ``base`` with ONE contiguous run of 1..3 tokens inserted -> its class."""
    if not base or len(numbered) <= len(base):
        return None
    if not general and any(_mop_designator_token(t) for t in base):
        return None
    k = len(numbered) - len(base)
    if k > _MOP_MAX_RUN:
        return None
    for i in range(len(base) + 1):
        if numbered[:i] + numbered[i + k :] == base:
            cls = _mop_run_class(numbered[i : i + k])
            if cls is not None:
                return cls
    return None


def designator_member_class(numbered: str, base: str, *, general: bool = False) -> str | None:
    """Is ``numbered`` = ``base`` + ONE inserted designator run? -> 'digit' | 'conn' | 'han'
    (suffixed '_translit' when only a translit variant of ``numbered`` matched), or None. PURE.

    Mirrors the planning census predicate (probe p07 ``classify``; p19 for ``general``): the
    candidates are ``numbered`` then its other translit variants in sorted order, and the FIRST
    candidate with any insertion class decides — an excluded shape (bracketed / footnote /
    leading bare integer) or a non-core class returns None rather than trying the next variant.
    """
    base_tokens = _tokens(base)
    if not base_tokens or not numbered:
        return None
    candidates = [numbered, *sorted(translit_variants(numbered) - {numbered})]
    for cand in candidates:
        cand_tokens = _tokens(cand)
        cls = _mop_insertion_class(cand_tokens, base_tokens, general=general)
        if cls is None:
            continue
        if cls not in _MOP_CORE_CLASSES:
            return None
        if _tokens(_MOP_BRACKETED_RE.sub(" ", cand)) == base_tokens:
            return None  # the run sits inside ()/[]: an acronym or a citation marker
        if _MOP_GLUED_AFTER_BRACKET_RE.search(cand):
            return None  # a digit glued after a closing bracket: a footnote marker
        n = len(cand_tokens) - len(base_tokens)
        if cls != "han" and cand_tokens[n:] == base_tokens and cand_tokens[0].isdigit():
            # a leading bare integer: section / reference number, address. NOT for a Han run:
            # `2号机组` (unit No. 2) leads with its numeral + counter by grammar, not a bare int.
            return None
        return cls if cand is numbered else f"{cls}_translit"
    return None


def member_of_parent_reason(
    surface: str,
    candidate_forms: Iterable[str] | None,
    *,
    decision_path: str | None = None,
) -> str | None:
    """OI-604: does ``surface`` and some candidate form differ by ONE inserted designator run,
    in EITHER direction (R-126-5)? -> :data:`MEMBER_OF_PARENT_REASON` or None. PURE, ungated.

    Rule 5 (an exact known form is a re-encounter, never a merge) is applied here as in
    :func:`designator_veto_reason`, so a census reader calling this directly sees the same
    exemption the hook applies. ``cross_language_coalesce`` is exempt like rule 4's arm.
    """
    if decision_path in COALESCE_PATHS:
        return None
    forms = [f for f in (candidate_forms or []) if f]
    if not surface or not _tokens(surface) or not forms:
        return None
    if is_known_form(surface, forms):
        return None
    for form in forms:
        if _member_class_any_script(surface, form) or _member_class_any_script(form, surface):
            return MEMBER_OF_PARENT_REASON
    return None


def _member_class_any_script(numbered: str, base: str) -> bool:
    """``designator_member_class(numbered, base, general=True)``, plus the CROSS-SCRIPT arm
    (OI-670, W9EA-459): that function transliterates the NUMBERED side only, so a bare CYRILLIC
    base vs a romanised numbered side (`Ангара` vs `Angara 5`, an entity with no Cyrillic
    numbered alias) matched nothing and the hook bound the bare name into the numbered entity.
    When the base is Cyrillic and the numbered side is not, the base's translit variants are
    tried as the base too. :func:`designator_member_class` itself is unchanged — it is the
    repair's predicate (``designator_split.repair_member_class``) and pins the planning census."""
    if designator_member_class(numbered, base, general=True) is not None:
        return True
    if not _has_cyrillic(base) or _has_cyrillic(numbered):
        return False
    return any(
        designator_member_class(numbered, variant, general=True) is not None
        for variant in sorted(translit_variants(base))
    )


def one_char_classes_of(cfg) -> frozenset[str] | None:
    """OI-457: ``[resolution].one_char_guard_classes`` (absent = None = the guard is dark).

    km.toml-only: the key is in ``config.ADMIN_EDITABLE_EXCLUDE`` (the companion handoff patch
    oi457-config-admin-exclude.patch, landed). km.toml ships ``["arabic_script_end_letter"]``
    (R-142-171). Read like
    :func:`member_of_parent_enabled` beside it: ``cfg or {}``, so a non-dict config is never
    silently read as dark."""
    from km.claims.one_char_guard import classes_from_config

    return classes_from_config(cfg or {})


def member_of_parent_enabled(cfg) -> bool:
    """``[resolution].member_of_parent_veto`` — km.toml-only, STRICT bool, code default False.

    A non-boolean value raises: a quoted ``"true"`` (or a ``1``) silently reading as ON or OFF
    is exactly the lever drift the strict-bool levers exist to refuse."""
    value = cfg_value(cfg or {}, MEMBER_OF_PARENT_LEVER, False)
    if not isinstance(value, bool):
        raise ConfigError(f"{MEMBER_OF_PARENT_LEVER} must be a boolean (true/false), got {value!r}")
    return value


def part_no_veto_reason(
    surface: str,
    identifiers: dict | None,
    *,
    candidate_forms: Iterable[str] | None = None,
    decision_path: str | None = None,
) -> str | None:
    """OI-170: a ``part_no`` SET MISMATCH between the incoming surface and the candidate entity.

    Entity `a767ef26` stored ``{"part_no": ["KV-880"]}`` and then absorbed a surface whose
    part_no is ``KV-880S`` — the one deterministic signal separating the two units was harvested,
    persisted, and never compared. This vetoes even when the token rule does not fire.

    ``part_no`` stays BIND-ineligible (session-16b: it was the mechanism behind 100% of the
    ≥7-surface over-collapse). It becomes VETO-eligible only, which is the opposite direction —
    a veto can only ever produce a split, so it cannot re-open that defect.

    Requires BOTH sides non-empty: a one-sided absence is not evidence of difference.
    """
    if decision_path in COALESCE_PATHS:
        return None
    if candidate_forms is not None and is_known_form(surface, candidate_forms):
        return None
    entity_parts = {
        normalize_identifier(v) for v in ((identifiers or {}).get("part_no") or []) if v
    }
    surface_parts = set(harvest_identifiers(surface or "", "").get("part_no") or [])
    if not entity_parts or not surface_parts:
        return None
    if entity_parts & surface_parts:
        return None
    if any(map(_has_cyrillic, surface_parts)) != any(map(_has_cyrillic, entity_parts)):
        return None  # `КВ-880` vs `KV-880` — transliteration, not a different part
    return "part_no_mismatch"


@dataclass(frozen=True)
class Veto:
    """A pre-accept veto: the decision ``path``, its ``reason``, and the candidate form that
    triggered it (``None`` for the year veto, whose evidence is the UNION of the names)."""

    path: str
    reason: str
    form: str | None = None


def pre_accept_veto(
    surface: str,
    names: Iterable[str] | None,
    *,
    identifiers: dict | None = None,
    decision_path: str | None = None,
    member_of_parent: bool = False,
    one_char_classes: frozenset[str] | None = None,
) -> Veto | None:
    """The shared pre-accept hook — run on BOTH arms before ANY auto-bind is accepted.

    Arm-agnosticism is the OI-170 §4.4 finding: the OI-156 year veto lived only in
    :func:`decide_with_llm`, which relate never calls at all, so **60% of all binds ran on a path
    the veto could not see** and ~50 binds of exactly the class it owns went through unguarded
    while the campaign recorded its 24 firings as evidence the class was handled.

    Ordering is deliberate: the year veto keeps priority so its `resolver.year_veto` vocabulary
    and reasons are preserved verbatim where it already fired. ``None`` when nothing to compare.

    **Rule 5 is UNIFORM across all three vetoes** (Fable review F1). It was initially applied to
    the designator/part_no clauses only, on the reading that the year veto's deployed semantics
    must not change. That was wrong, and measurably so: on live `km` **every** year divert the
    deployed hook produced was an exact re-encounter, and for a PROVISIONAL target the
    `mint_provisional_review` outcome then falls into AC-5 dedup (``resolve.py`` /
    ``relate.py``), whose exact-surface+language lookup returns **the very entity the veto just
    refused** — writing a `resolver.year_veto` row and a `resolver.bind`
    (``provisional_dedup``) to the same entity in the same transaction. The veto was inert on
    exactly the poisoned population it had been extended to reach, contradicted itself in the
    ledger, and forked behaviour between provisional and active targets.

    Exempting re-encounters here kills that swallow-back **by construction**: a firing veto now
    implies the surface is not an exact known form of the candidate, so AC-5's exact-alias
    lookup cannot resolve to it. Nothing is lost — a surface that is already a form of the
    entity is a re-encounter, not a merge, and the year veto's whole purpose is to stop a NEW
    edition being folded in.
    """
    name_list = [n for n in (names or []) if n]
    if not name_list and not identifiers:
        return None
    # OI-457 (lane h-ruled): the one-character-bind guard — DARK unless
    # [resolution].one_char_guard_classes names classes (absent key = None = byte-identical hook).
    # It runs BEFORE rule 5 because rule 5's TOKEN equality reads a sigil / separator pair
    # ("&foo" vs "foo") as a re-encounter; the guard keeps its own EXACT (case-folded)
    # re-encounter exemption, so AC-5's exact-surface dedup cannot swallow its divert back.
    if one_char_classes:
        from km.claims.one_char_guard import one_char_guard_reason

        oc = one_char_guard_reason(surface, name_list, classes=one_char_classes)
        if oc is not None:
            return Veto(path="designator_veto", reason=oc.reason, form=oc.form)
    if is_known_form(surface, name_list):
        return None  # rule 5, uniform: a re-encounter is not a merge — never veto it
    reason = year_veto_reason(surface, name_list)
    if reason is not None:
        return Veto(path="year_veto", reason=reason)
    designator = designator_veto_reason(surface, name_list, decision_path=decision_path)
    if designator is not None:
        form = next(
            (
                n
                for n in name_list
                if designator_veto_reason(surface, [n], decision_path=decision_path) == designator
            ),
            None,
        )
        return Veto(path="designator_veto", reason=designator, form=form)
    part_no = part_no_veto_reason(
        surface, identifiers, candidate_forms=name_list, decision_path=decision_path
    )
    if part_no is not None:
        return Veto(path="designator_veto", reason=part_no)
    # OI-604 / R-126-5: the member-of-parent rule — the ONLY site the
    # [resolution].member_of_parent_veto lever gates (decide / decide_with_llm pass its value;
    # translit_bind passes nothing, so its exact-translit arm reads as today). LAST, so every
    # deployed veto keeps its vocabulary and priority; with the lever OFF this hook is
    # byte-identical to the pre-OI-604 one.
    if member_of_parent:
        member = member_of_parent_reason(surface, name_list, decision_path=decision_path)
        if member is not None:
            form = next(
                (
                    n
                    for n in name_list
                    if member_of_parent_reason(surface, [n], decision_path=decision_path)
                    is not None
                ),
                None,
            )
            return Veto(path="designator_veto", reason=member, form=form)
    return None


# ---------------------------------------------------------------------------
# T7 condition 2(ii) document-structure section-label guard (pure)
# ---------------------------------------------------------------------------

#: Default keyword set, mirrored in ``km.toml [resolution].section_label_keywords`` (the mirror
#: exists so bare-dict callers — eval adapters, ad-hoc ``resolve_entity`` — land on the deployed
#: behaviour, exactly as ``blocking._RES_DEFAULTS`` does for ``accept_band``).
#:
#: ``part`` / ``section`` / ``chapter`` (and RU ``часть`` / ``глава``) are DELIBERATELY EXCLUDED.
#: Census of the live smoke ``km`` (2026-08-01, read-only): the corpus carries a real regulatory
#: citation class — ``40 CFR part 85 subpart F``, ``40 CFR section 85.510``, ``Title 15, CFR Part
#: 742``, ``NIST SP 800-57, Part 1``, ``CAA section 203(a)(3)`` — and bare ``Part <n>`` names
#: (FCC Part 15) are a genuine entity class. Adding those three keywords would have caught only
#: 6 more entities and 4 more claims corpus-wide (42 vs 36 entities, 110 vs 106 claims) while
#: putting that whole family at risk of a wrong divert. RU ``раздел`` stays in: Russian
#: regulatory citation uses ``статья`` / ``пункт`` / ``ГОСТ … п. 5.2``, not ``Раздел <n>``.
SECTION_LABEL_KEYWORDS_DEFAULT: tuple[str, ...] = (
    "appendix",
    "annex",
    "table",
    "figure",
    "приложение",
    "таблица",
    "рисунок",
    "раздел",
)

#: BARE-label shape. ``<keyword>`` + optional ``.``/``:`` + whitespace + ONE designator
#: (a single letter — Latin or Cyrillic — or a digit run) + optional ``.<n>`` segments, then
#: nothing but optional trailing ``.``/``:`` and whitespace. Case-insensitive on the keyword.
#:
#: Deliberately NOT matched (each fails toward "leave it alone", the safe direction):
#: a longer real name (``Appendix B of IMCC-7``), a caption with content (``Table 1: Results``),
#: a non-initial occurrence (``EQ section``), a multi-letter designator (``Annex IV``,
#: ``Figure eight``), an inflected RU form (``Приложении А``) and a bare keyword with no
#: designator (``Appendix``).
_SECTION_LABEL_TEMPLATE = r"^\s*(?:{kw})\s*[.:]?\s+(?:[^\W\d_]|\d+)(?:\.\d+)*\s*[.:]?\s*$"


@lru_cache(maxsize=8)
def _section_label_re(keywords: tuple[str, ...]) -> re.Pattern[str]:
    # Longest-first so a keyword that prefixes another ("прил" before "приложение" would shadow
    # it) cannot win the alternation on a shorter match.
    alt = "|".join(re.escape(k) for k in sorted(keywords, key=len, reverse=True))
    return re.compile(_SECTION_LABEL_TEMPLATE.format(kw=alt), re.IGNORECASE)


def section_label_keywords(cfg) -> tuple[str, ...]:
    raw = cfg_value(cfg, "resolution.section_label_keywords", None) if cfg is not None else None
    if not raw:
        return SECTION_LABEL_KEYWORDS_DEFAULT
    return tuple(str(k).strip().casefold() for k in raw if str(k).strip())


def section_label_reason(surface: str | None, cfg=None) -> str | None:
    """The matched keyword (casefolded) when ``surface`` is a BARE document-structure label.

    ``None`` = not a label, or the guard is switched off via
    ``[resolution].section_label_guard = false``. Pure: no DB, no config mutation.
    """
    if not surface:
        return None
    if cfg is not None and not bool(cfg_value(cfg, "resolution.section_label_guard", True)):
        return None
    m = _section_label_re(section_label_keywords(cfg)).match(surface)
    if m is None:
        return None
    # Re-derive the keyword from the matched text rather than a capture group: the alternation is
    # built per-config, and casefold() keeps the RU/EN answer stable regardless of source casing.
    head = surface.strip()
    for kw in sorted(section_label_keywords(cfg), key=len, reverse=True):
        if head.casefold().startswith(kw):
            return kw
    return None


# ---------------------------------------------------------------------------
# audit refs (OI-150 / OI-151) — pure builders shared by resolve.py + relate.py
# ---------------------------------------------------------------------------


def _finite(value: float | None) -> float | None:
    """NaN/±inf → None. A zero/absent description embedding yields a NaN cosine (which is why
    the OI-17 guard tests ``math.isfinite``), and ``json.dumps(nan)`` emits the bare token ``NaN``
    — which PostgreSQL's jsonb cast REJECTS. Un-sanitized, one such candidate would abort the
    whole resolve/relate stage transaction on the audit INSERT: an observability row must never
    be able to fail the pipeline."""
    if value is None:
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _thresholds(cfg) -> dict:
    accept_band = cfg_value(cfg, "resolution.accept_band", None) if cfg is not None else None
    reject_band = cfg_value(cfg, "resolution.reject_band", None) if cfg is not None else None
    homonym_min = cfg_value(cfg, "resolution.homonym_min_cosine", None) if cfg is not None else None
    # _finite, not bare float(): these land in the same stage-transaction jsonb as the
    # candidate scores, and a malformed config value (TOML accepts a literal nan) must not
    # be able to abort the stage on the audit INSERT.
    return {
        "accept_band": _finite(accept_band),
        "reject_band": _finite(reject_band),
        "homonym_min_cosine": _finite(homonym_min),
    }


def _candidate_records(candidates: list[Candidate]) -> list[dict]:
    # Same sub-record shape review_refs.build_entity_merge_ref emits (one vocabulary).
    return [
        {
            "entity_id": str(c.entity_id),
            "score": _finite(c.score),
            "via": c.via,
            "ann_cosine": _finite(c.ann_cosine),
        }
        for c in candidates[:_CANDIDATES_MAX]
    ]


def build_bind_audit_ref(
    *,
    producer: str,
    entity_id: UUID | str | None,
    surface: str,
    language: str,
    decision_path: str,
    candidates: list[Candidate],
    cfg=None,
    chosen: Candidate | None = None,
    doc_id: UUID | str | None = None,
    chunk_id: UUID | str | None = None,
    resolver_version: str = "",
    llm_pick_index: int | None = None,
    veto_reason: str | None = None,
    target_name: str | None = None,
) -> dict:
    """The ``resolver.bind`` ref — ONE shape for every no-review bind (OI-151 paths B–G).

    ``entity_id`` is the entity the surface was attached to. ``chosen`` is the Candidate that
    won; when omitted it is looked up in ``candidates`` by id (paths E/F/G have no candidate for
    the target, so its arm/score fields are simply null). ``llm_pick_index`` is the 1-based index
    of the disambiguator's pick in the ordered candidate list (path D only).

    ``None`` is legal ONLY on a DECLINE row that refused nothing — a T7-2(ii) section-label
    divert with no candidate at all. Every ``resolver.bind`` row still carries a real id.

    **A6 / OI-170.** Two fields exist for the standing census
    (:mod:`km.claims.false_merge_census`) and are written HERE because this builder is the one
    choke point all six ``resolver.bind`` writers already pass through — a non-model mechanism
    (D-IMPL-191), not a convention every writer has to remember:

    * ``guards`` — what the arm-agnostic hook does on this ``decision_path``. The coverage
      check FAILS on a post-epoch row that carries ``unknown`` or lacks the key entirely, which
      is the fail-open direction OI-170 §4.4 was answered wrongly on (the year veto was inert
      on 60 % of binds while its 24 firings read as evidence the class was handled).
    * ``target_name`` — the entity's name AT BIND TIME, when the caller already holds it (no
      new read here). The census falls back to the live ``km.entities`` join when it is null,
      which is what made the deployed line's reading drift under a later rename or merge.
    """
    if producer not in _SOURCE_BY_PRODUCER:
        raise ValueError(f"unknown producer {producer!r}")
    if chosen is None and entity_id is not None:
        chosen = next((c for c in candidates if str(c.entity_id) == str(entity_id)), None)
    return {
        "guards": guard_disposition(decision_path),
        "target_name": target_name,
        "producer": producer,
        "source": _SOURCE_BY_PRODUCER[producer],
        "entity_id": str(entity_id) if entity_id is not None else None,
        "surface": surface,
        "language": language,
        "decision_path": decision_path,
        "via": chosen.via if chosen is not None else None,
        "score": _finite(chosen.score) if chosen is not None else None,
        "ann_cosine": _finite(chosen.ann_cosine) if chosen is not None else None,
        "trgm_score": _finite(chosen.trgm_score) if chosen is not None else None,
        "desc_len": chosen.desc_len if chosen is not None else None,
        "thresholds": _thresholds(cfg),
        "candidate_count": len(candidates),
        "candidates": _candidate_records(candidates),
        "llm_pick_index": llm_pick_index,
        "doc_id": str(doc_id) if doc_id is not None else None,
        "chunk_id": str(chunk_id) if chunk_id is not None else None,
        "resolver_version": resolver_version,
        "veto_reason": veto_reason,
    }


#: Decision paths the pre-accept hook produces, and the audit action each is recorded under.
#: Both are DECLINE rows built from the bind vocabulary: the veto and the bind it refused must
#: be readable by one query (§4.1's census had to reconstruct that join by hand).
VETO_ACTION_BY_PATH: dict[str, str] = {
    "year_veto": YEAR_VETO_ACTION,
    "designator_veto": DESIGNATOR_VETO_ACTION,
    "llm_accept_veto": LLM_ACCEPT_VETO_ACTION,
}
VETO_PATHS: frozenset[str] = frozenset(VETO_ACTION_BY_PATH)


def build_veto_audit_row(
    decision: Decision,
    *,
    producer: str,
    entity_id: UUID | str | None,
    surface: str,
    language: str,
    candidates: list[Candidate],
    cfg=None,
    doc_id: UUID | str | None = None,
    chunk_id: UUID | str | None = None,
    resolver_version: str = "",
    llm_pick_index: int | None = None,
) -> dict:
    """The ``{"action", "ref"}`` audit row for a pre-accept veto — ONE shape for both arms.

    ``entity_id`` is the entity the resolver REFUSED to bind to. ``ref.veto_form`` carries the
    candidate form that triggered a designator veto, so BOTH surfaces of the refused merge are
    in the ledger (``None`` for the year veto, whose evidence is the union of the names).
    """
    ref = build_bind_audit_ref(
        producer=producer,
        entity_id=entity_id,
        surface=surface,
        language=language,
        decision_path=decision.path,
        candidates=candidates,
        cfg=cfg,
        doc_id=doc_id,
        chunk_id=chunk_id,
        resolver_version=resolver_version,
        llm_pick_index=llm_pick_index,
        veto_reason=decision.veto_reason,
    )
    ref["veto_form"] = decision.veto_form
    return {"action": VETO_ACTION_BY_PATH[decision.path], "ref": ref}


def build_mint_audit_ref(
    *,
    producer: str,
    entity_id: UUID | str,
    surface: str,
    language: str,
    status: str,
    canonical_name: str | None = None,
    decision_path: str = "",
    doc_id: UUID | str | None = None,
    chunk_id: UUID | str | None = None,
    evidence: str | None = None,
    resolver_version: str = "",
    coalesced_surfaces: list[dict] | None = None,
) -> dict:
    """The mint ref (OI-150) for ``resolver.mint(_provisional)`` / ``relate.mint(_provisional)``.

    ``entity_id`` + ``surface`` are the pre-existing keys — never drop them, legacy readers key
    off them. ``coalesced_surfaces`` records EVERY source surface folded onto this mint by the
    cross-language coalesce (the survivor used to record only its own).
    """
    if producer not in _SOURCE_BY_PRODUCER:
        raise ValueError(f"unknown producer {producer!r}")
    return {
        "entity_id": str(entity_id),
        "surface": surface,
        "producer": producer,
        "source": _SOURCE_BY_PRODUCER[producer],
        "language": language,
        "status": status,
        "canonical_name": canonical_name,
        "decision_path": decision_path,
        "doc_id": str(doc_id) if doc_id is not None else None,
        "chunk_id": str(chunk_id) if chunk_id is not None else None,
        "evidence": evidence[:_EVIDENCE_MAX] if evidence else None,
        "resolver_version": resolver_version,
        "coalesced_surfaces": coalesced_surfaces,
    }
