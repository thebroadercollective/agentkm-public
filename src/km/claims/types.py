"""Cross-task claim-layer contracts (Wave 4 Phase-A/B bootstrap; bootstrap-owned).

Pinned in docs/plans/wave-4-claim-layer.md "Fixed interfaces". The identity
serialization recipe (US / canonical_scope / claim_id) has exactly ONE
implementation — km.claims.identity — re-exported here so the pinned import
site (km.claims.types) and the implementation can never diverge (Phase-A
review T2-DA-2 disposition).

The Staged* dataclasses are the shape of `chunk_extractions.payload` entries:
the extract stage (Task 6) writes them; resolve (Task 7) and relate (Task 8)
consume them.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from km.claims.identity import US, canonical_scope, claim_id, norm_key

__all__ = [
    "US",
    "canonical_scope",
    "claim_id",
    "norm_key",
    "StagedClaim",
    "StagedRelation",
    "StagedEntity",
    "PassRecord",
]


@dataclass(frozen=True)
class StagedClaim:
    """One validated + grounded claim inside chunk_extractions.payload."""

    claim_id: str
    char_start: int  # CANONICAL offsets (chunk base already added)
    char_end: int
    quote: str
    entity_surface: str
    attribute_surface: str
    attribute_hint: str  # canonical attr name | "new"
    value_type: str
    value_raw: str
    value_norm: dict | str | None
    modality: str
    polarity: str
    scope: dict
    source_confidence: str
    extraction_conf: float
    language: str  # chunk language
    #: §5.1 FACT: a reference-plane principle/finding claim, staged in EVERY lever state; resolve appends the
    #: 'reference_plane' reason only while [claims].reference_plane_advisory is on (km.claims.reference_plane).
    #: Always False under a claims prompt of unit_extract.NO_REFERENCE_PLANE (xp2d; R-147-54): no document is
    #: reference-plane for extraction there.
    born_advisory: bool
    #: Part A (Task 3): the set of saturation passes this converged assertion was sighted
    #: in (1-based valid-pass numbers, sorted). Empty for a single-pass extract (the live
    #: eval adapter / any non-saturation caller). Resolve keys claim_sightings on it to
    #: vote-count, and demotes a singleton (votes == 1, per-chunk effective-N >= 3) to
    #: advisory (Task 4). Kept LAST with a default so every existing keyword construction
    #: of StagedClaim (e.g. _stage_claim) stays valid.
    sighting_passes: list[int] = field(default_factory=list)
    #: Lane CODELABEL row CL-2 (R-126-8 option A): the claim's canonical span lies wholly inside a
    #: figure-text fence of the shared scanner (``km.claims.figure_text.span_in_figure_text``).
    #: A FACT, staged by extract in every lever state; resolve turns it into advisory_reason
    #: 'figure_text' only when ``[claims].figure_text_advisory`` is on and the source type is
    #: claim-eligible. Defaulted and LAST, so a pre-CL-2 payload dict still rebuilds (False).
    figure_text: bool = False
    #: OI-603 lane L2 (PLAN-r5 Q2 / Q15): the v2 support record (verdict, reason, missing, the
    #: span + secondary anchors incl. the REQUIRED value anchor, all CANON offsets), set only
    #: when ``[extraction].support_validator = "v2"`` minted the claim; None otherwise. The
    #: extract payload writer drops the key when None (a v1 payload is unchanged), resolve writes
    #: it to ``km.claims.support``. Defaulted and LAST, so every existing construction still works.
    support: dict | None = None
    #: OI-1250 F-A (D-2375): the ADMISSION stamp of a claim the #11 overlap-ownership rule held and the document-level
    #: admission let in (``km.claims.overlap_admit``): ``{"rule", "owner_chunk_id", "via"}``; None for every other
    #: claim. The payload writers drop the key when None, so every other payload record is unchanged. Defaulted and LAST.
    overlap_admit: dict | None = None


@dataclass
class PassRecord:
    """One extraction pass's audit row — the shape of an ``km.extraction_passes`` row
    (Task 3 / migration 0012). Mutable: ``stop_reason`` is stamped on the terminal record
    once the saturation loop settles. A pass is written for BOTH valid and invalid passes
    (m1 — Trap-3 alerting), but only valid passes advance N and contribute claims."""

    pass_no: int  # 1-based ordinal over ALL passes (valid + invalid) — extraction_passes PK
    phase: int  # batch-composition permutation seed (0 = identity; valid pass 1 runs at 0, F2a)
    invalid_pass: bool  # discarded, not counted toward N (json failure only since R-122-13)
    group_size: int  # chunks covered this pass
    citation_fail_rate: float
    claims_emitted: int  # raw staged claims this pass (post within-pass Tier-1 collapse)
    claims_new: int  # NEW assertions vs union-so-far (Tier-1.5 granularity)
    stop_reason: str | None = None  # terminal row only: 'epsilon'|'passes_max_unsaturated'|…
    #: OI-80 walk telemetry (NON-ACTING): span-granularity novelty for this pass — the count of
    #: NEW char-span islands (range-Jaccard >= 0.5, NO proxy key), i.e. how much of this pass's
    #: novelty touched text not already claimed. Measured: ~85% of pass-6 ``claims_new`` touches
    #: no new span (extractor re-carving, not new recall). The stop rule keeps using ``claims_new``;
    #: this is observed-only pending the post-walk epsilon decision. Default 0 so every existing
    #: construction of PassRecord stays valid.
    spans_new: int = 0
    #: WHY the pass was discarded — 'json_failure' (unparseable/truncated after bisect); None for
    #: a valid pass. The second value 'cfr_ceiling' (a JSON-valid pass above the D-4 0.50 ceiling,
    #: F1) is RETIRED (R-122-13, plan citefail R1) and is never written any more; historical
    #: km.extraction_passes rows may still carry it. The all-invalid fallback is EXTRACT_JSON-only.
    invalid_reason: str | None = None
    #: F4: the VALID-pass ordinal (1-based over valid passes only), or None for an invalid pass.
    #: This is the domain sighting_passes / group_meta.valid_passes / claim_sightings.pass_no live
    #: in — persisted so a forensic join (claim_sightings.pass_no = extraction_passes.valid_pass_no)
    #: works even when an invalid pass sits between two valid ones. pass_no stays the executed
    #: ordinal (PK); vote counting remains count(distinct pass_no) and is unaffected.
    valid_pass_no: int | None = None
    #: Track 3 (2026-07-24): per-pass JSON-health telemetry, persisted to km.extraction_passes
    #: (migration 0021) so a future EXTRACT_JSON / truncation storm is diagnosable from the DB.
    #: json_validity is validated_chunks/judged THIS pass (None only for a zero-chunk pass);
    #: truncation_failures/budget_overflow/salvaged_chunks are that pass's counters. Defaults keep
    #: every existing PassRecord(...) construction valid.
    json_validity: float | None = None
    truncation_failures: int = 0
    budget_overflow: int = 0
    salvaged_chunks: int = 0


@dataclass(frozen=True)
class StagedRelation:
    subj_surface: str
    predicate: str
    obj_surface: str
    quote: str
    extraction_conf: float
    #: Prompt variant ONLY (DESIGN-XPROMPT r1.1 5.3; session 146 B1; production under the xp2a lever, R-146-47): the number of the unit the model says
    #: states the relation (None = the model named a unit outside its chunk: kept, counted), and whether the quote is
    #: found by TODAY's rule (exact, exactly once, in its own chunk; ``km.synth.relation_span``) as the MODEL wrote it
    #: (relate may still ground it: ``km.claims.relation_quote``). Defaulted and LAST;
    #: a record without the variant (``quote_located is None``) is written WITHOUT both keys
    #: (``unit_extract.staged_relation_dict``), so every v2 / v1 payload keeps today's shape byte for byte.
    unit: int | None = None
    quote_located: bool | None = None


@dataclass(frozen=True)
class StagedEntity:
    """Extractor 'entities' block entry, used for descriptions/identifiers."""

    surface: str
    entity_class: str
    type_guess: str
    identifiers: dict
    #: Prompt variant ONLY (DESIGN-XPROMPT r1.1 5.3; session 146 B1; production under the xp2a lever, R-146-47): named | generic, the closed type (None
    #: for a generic entry or a named one that fits no type), and the valid claims passes that listed the record
    #: (filled by ``extract._merge_aux``; empty for a record only the relation step listed). Defaulted and LAST; a
    #: record without the variant (``kind is None``) is written WITHOUT the three keys
    #: (``unit_extract.staged_entity_dict``), so every v2 / v1 payload keeps today's shape byte for byte.
    kind: str | None = None
    coarse_type: str | None = None
    passes: list[int] = field(default_factory=list)
