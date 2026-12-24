#!/usr/bin/env python3
"""Loader + validator for the synthetic-corpus worldspec (Wave 1, Task 12).

The worldspec (`eval/corpus/worldspec.json`) is THE ground truth the synthetic
corpus and every gold suite derive from: entities, attributes, facts assigned
to concrete corpus document paths, and planted anomalies (contradictions,
homonym traps, cross-script twins, alias variants, scope traps).

This module is a repo tool, not part of the shipped `km` package; other tools
(`generate_corpus.py`, gold-suite builders) and `km-eval validate` load it via
importlib. It validates:

- structural integrity (unique ids, resolvable references, doc-path grammar
  `docs/<source_type>/<slug>-<lang>.<ext>`, doc/fact language consistency);
- value_norm shape per attribute value_type (quantity {mag, unit, si} / ISO
  date / canonical token / "true"|"false");
- RU aliases are real Cyrillic (no transliteration);
- every contradiction/scope-trap anomaly's `expected_tension` agrees with the
  addendum-#6 modality-pair matrix via `km.claims.modality_matrix.classify_pair`
  (the addendum governs); `bounds_exceeded` usage is only legal on
  principle x {requirement, specification, observation} pairs;
- scope traps expecting "none" really agree within the attribute tolerance;
  scope traps expecting "scope_mismatch" really carry differing scopes;
- the AC-3 planted-anomaly floor and the Wave-1 volume floors.

**Profiles.** A spec declares ``"profile"`` (default ``"w1"`` — the shipped
world). The ``w2*`` profiles carry the run-corpus floors AND enable the three
§2.1.1 gate conditions of the R14 machine-gold plan, which the declared-anomaly
check alone does NOT cover:

  (a) **global pairwise consistency sweep** — EVERY same-``(entity, attribute)``
      fact pair is classified by the *engine's own*
      ``contradict._structured_ttype`` (scope gate -> ``values_conflict`` ->
      polarity XOR -> ``classify_pair``). An undeclared pair that mints is a
      validation ERROR; a declared pair that mints something other than its
      ``expected_tension`` is also an ERROR (this is what the hand-patch of
      ``con-0011``/``con-0015`` papered over).
  (b) **scaffolding sterility** — every generator-owned document must declare
      ``render.scaffold_sterility`` explicitly: ``sterile`` (the facts-removed
      rendering yields zero claims) or ``declared`` (its scaffold claims are
      enumerated and carved out of the precision denominator by name).
  (c) **tolerance parity** — every attribute tolerance must EQUAL the engine's
      live band (``compare._DEFAULT_QUANTITY_TOLERANCE`` for quantities,
      ``km.toml``'s ``contradiction.date_band_days`` for dates), because the
      worldspec copy is otherwise an independent, silently-drifting duplicate.
      ⚠ **Generation-time parity is against `km.toml` ONLY.** The live engine
      reads ``effective_config``, and ``contradiction.date_band_days`` IS
      seeded as an admin-editable row in ``km.config`` — so a DB-row edit
      drifts the engine away from the toml *silently*. Re-asserting parity
      against the RUN DATABASE via
      :func:`effective_config_parity_violations` (or the read-only
      :func:`assert_live_config_parity` wrapper) is **MANDATORY at run
      pre-flight**, before any W2 gold is scored. Generation cannot do it: the
      run DB does not exist yet when the corpus is built.

Violations are returned as strings (empty list == valid). Exit code 1 from the
CLI when invalid. No network access (NFR-1); pure file I/O.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tomllib
import uuid
from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import date
from itertools import combinations
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from km.claims import contradict as _contradict
from km.claims.compare import _DEFAULT_QUANTITY_TOLERANCE, _FALLBACK_DATE_BAND_DAYS
from km.claims.modality_matrix import TENSION_TYPES, classify_pair

MODALITIES = (
    "requirement",
    "specification",
    "observation",
    "decision",
    "projection",
    "principle",
    "finding",
)
INSTANCE_PLANE_MODALITIES = ("requirement", "specification", "observation")
VALUE_TYPES = ("quantity", "enum", "boolean", "date", "identifier", "text")
SOURCE_TYPES = (
    "contract",
    "standard",
    "techdoc",
    "textbook",
    "paper",
    "email",
    "chat",
    "code",
    "spreadsheet",
    "html",
    "other",
)
ANOMALY_KINDS = (
    "contradiction",
    "homonym",
    "cross_script_twin",
    "alias_variant",
    "scope_trap",
    "near_dupe",
)

_REPO_ROOT = Path(__file__).resolve().parents[2]

DOC_PATH_RE = re.compile(
    r"^docs/(?P<source_type>[a-z]+)/(?P<slug>[a-z0-9][a-z0-9-]*)-(?P<lang>en|ru)\.(?P<ext>[a-z0-9]+)$"
)
CYRILLIC_RE = re.compile(r"[Ѐ-ӿ]")
LATIN_RE = re.compile(r"[A-Za-z]")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Volume + planted-anomaly floors (wave plan, "Corpus layout + worldspec" and
# Task 12; AC-3). This is the SHIPPED world's (w1) floor table and stays the
# module-level default so existing callers keep their meaning.
FLOORS: dict[str, int] = {
    "entities": 25,
    "ru_alias_entities": 8,
    "attributes": 15,
    "facts": 120,
    "contradictions": 12,
    "contradiction_cross_language": 4,
    "tension_types_covered": len(TENSION_TYPES),  # all six
    "homonyms": 6,
    "cross_script_twins": 6,
    "scope_traps": 8,
}

#: W2 anomaly + volume budget — §1.4 of the R14 run-corpus/machine-gold plan
#: (24 hard / 12 requirement_gap / 12 governance / 10 bounds_anomaly /
#: 10 semantic_advisory contradictions = 68; 40 scope traps; 24 cross-script
#: twins; 14 homonyms; 10 alias variants; 7 near-dupes; >= 40 cross-language).
W2_FLOORS: dict[str, int] = {
    "entities": 70,
    "ru_alias_entities": 24,
    "attributes": 34,
    "facts": 420,
    "documents": 150,
    "contradictions": 68,
    "contradiction_cross_language": 40,
    "tension_types_covered": len(TENSION_TYPES),
    "homonyms": 14,
    "cross_script_twins": 24,
    "alias_variants": 10,
    "scope_traps": 40,
    "near_dupes": 7,
    # PER-CLASS floors. The aggregate `contradictions: 68` is satisfiable by a
    # skewed world (68 `hard`, nothing else), which would leave four tension
    # classes below D-IMPL-34's n<5 report-only threshold while the build
    # reported green. §1.4's per-class targets are therefore floors in their
    # own right, and so are the two scope-trap ARMS (recall vs precision).
    "contradiction_hard": 24,
    "contradiction_requirement_gap": 12,
    "contradiction_governance": 12,
    "contradiction_bounds_anomaly": 10,
    "contradiction_semantic_advisory": 10,
    "scope_trap_scope_mismatch": 20,
    "scope_trap_none": 20,
}

#: Fragment/pilot floors. The W2 world is built in fragments (plan T-W2:
#: "one agent per family writes one fragment"); a fragment cannot satisfy the
#: whole world's budget, so the pilot profile keeps every §2.1.1 GATE and
#: relaxes only the VOLUME floors. Merging fragments must re-validate under
#: ``w2``.
W2_PILOT_FLOORS: dict[str, int] = {
    "entities": 6,
    "ru_alias_entities": 2,
    "attributes": 3,
    "facts": 10,
    "documents": 6,
    "contradictions": 2,
    "contradiction_cross_language": 1,
    "scope_traps": 1,
}


@dataclass(frozen=True)
class Profile:
    """A worldspec profile: volume floors + which gate conditions apply."""

    name: str
    floors: dict[str, int]
    #: §2.1.1(a) global pairwise consistency sweep over EVERY same-(entity,
    #: attribute) pair, using the engine's own classifier.
    consistency_sweep: bool = False
    #: §2.1.1(b) every generator-owned document declares its scaffold sterility.
    scaffold_sterility: bool = False
    #: §2.1.1(c) attribute tolerances must equal the engine's live bands.
    tolerance_parity: bool = False
    #: bounds_anomaly reachability (session-18 resolution, corpus plan
    #: Amendment A1): every planted bounds anomaly must be detectable by the
    #: REAL engine — constraint-4 source_type, cross-document single-doc
    #: poles, range-in-text derivability, in-envelope principle ``si``.
    #: ``w2``-only so the shipped pilot stays green; wave-2 fragment tests
    #: should call :func:`bounds_reachability_violations` directly.
    bounds_reachability: bool = False
    #: generator self-check: per-cell passage floor and which cells must exist.
    passage_floor_per_cell: int = 12
    require_all_claim_cells: bool = True
    tag_floors: dict[str, int] = dc_field(
        default_factory=lambda: {
            "scope_bearing": 60,
            "hedged": 40,
            "homonym": 30,
            "cross_plane": 30,
        }
    )
    require_both_entity_classes: bool = True
    #: May this profile's output be shipped as RUN gold? Only the complete W2
    #: world may — a pilot/fragment satisfies the §2.1.1 gates but not the
    #: volume budget, and gold measured on it would carry the full world's
    #: authority with a fragment's sample size.
    emits_run_gold: bool = False


PROFILES: dict[str, Profile] = {
    "w1": Profile(name="w1", floors=FLOORS),
    "w2": Profile(
        name="w2",
        floors=W2_FLOORS,
        consistency_sweep=True,
        scaffold_sterility=True,
        tolerance_parity=True,
        bounds_reachability=True,
        passage_floor_per_cell=12,
        require_all_claim_cells=True,
        emits_run_gold=True,
    ),
    "w2-pilot": Profile(
        name="w2-pilot",
        floors=W2_PILOT_FLOORS,
        consistency_sweep=True,
        scaffold_sterility=True,
        tolerance_parity=True,
        passage_floor_per_cell=0,
        require_all_claim_cells=False,
        tag_floors={"scope_bearing": 6, "hedged": 2, "homonym": 0, "cross_plane": 0},
        require_both_entity_classes=False,
    ),
}


def get_profile(name: str) -> Profile:
    try:
        return PROFILES[name]
    except KeyError:  # pragma: no cover - CLI guard
        raise SystemExit(f"worldspec: unknown profile {name!r} (have {sorted(PROFILES)})") from None


class RunGoldNotPermitted(RuntimeError):
    """A non-``w2`` profile tried to emit RUN gold."""


def assert_run_gold_allowed(profile: Profile) -> None:
    """Guard every run-gold emission path (minor, review wave 1).

    ``w2-pilot`` clears all three §2.1.1 gates, which makes its output *look*
    like run gold. It is not: it is a 10-document fragment, and a strata gate
    or precision figure measured on it would carry the full world's authority
    with a fragment's sample size.
    """
    if not profile.emits_run_gold:
        raise RunGoldNotPermitted(
            f"profile {profile.name!r} may not emit RUN gold — only the complete 'w2' world "
            f"satisfies §1.4's volume budget. Re-validate the merged world under --profile w2."
        )


# ---------------------------------------------------------------------------
# render blocks (T-W1): the generator's per-document / per-fact / world-level
# lexicon, lifted out of generate_corpus.py so a SECOND worldspec drives the
# generator without a code edit. Every block is OPTIONAL; a spec that omits it
# (i.e. the shipped w1 world) falls back to the in-code tables, which is what
# keeps eval/corpus/docs/** byte-identical at seed 42.
# ---------------------------------------------------------------------------


class WsNarrativeClaim(BaseModel):
    """A gold claim asserted inside a scaffolding narrative sentence.

    ``quote`` must be a verbatim substring of the narrative text; the generator
    computes the span. This is §2.1.1(b)'s ``expected_scaffold_claims``
    carve-out in machine-readable form.
    """

    model_config = ConfigDict(extra="forbid")

    quote: str
    entity_surface: str
    attribute_surface: str
    value_type: Literal["quantity", "enum", "boolean", "date", "identifier", "text"]
    value_raw: str
    value_norm: dict[str, Any] | str | None = None
    modality: Literal[
        "requirement",
        "specification",
        "observation",
        "decision",
        "projection",
        "principle",
        "finding",
    ]
    polarity: Literal["affirms", "negates"] = "affirms"
    scope: dict[str, str] = Field(default_factory=dict)
    source_confidence: Literal["asserted", "approximate", "tentative", "tbd"] = "asserted"


class WsNarrative(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    #: ``[entity_id, surface as written]`` pairs.
    mentions: list[tuple[str, str]] = Field(default_factory=list)
    #: ``[subject surface, predicate, object surface]`` triples.
    relations: list[tuple[str, str, str]] = Field(default_factory=list)
    claims: list[WsNarrativeClaim] = Field(default_factory=list)


class WsSterility(BaseModel):
    """§2.1.1(b) declaration. Silence is not an option — the mode is required."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["sterile", "declared"]
    note: str = ""


class WsEmailRender(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    from_: str = Field(alias="From")
    to: str = Field(alias="To")
    subject: str = Field(alias="Subject")
    date: str = Field(alias="Date")
    message_id: str = Field(alias="Message-ID")
    greeting: str
    signature: str


class WsChatRender(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nicks: list[str]
    fillers: list[str]


class WsDocRender(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    sections: list[str] = Field(default_factory=list)
    narratives: list[WsNarrative] = Field(default_factory=list)
    email: WsEmailRender | None = None
    chat: WsChatRender | None = None
    scaffold_sterility: WsSterility | None = None


class WsFactFrame(BaseModel):
    """One hand-written sentence template for a single fact (``PER_FACT_FRAMES``).

    ``mention_surface`` pins the (possibly inflected) surface as rendered;
    ``claim_surface`` pins the CLAIM's ``entity_surface`` separately when the
    rendered mention is inflected (adjudication.md convention 1).
    """

    model_config = ConfigDict(extra="forbid")

    template: str
    mention_surface: str | None = None
    claim_surface: str | None = None


class WsScopePhrase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    value: str
    en: str
    ru: str


class WsLeadin(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    surface: str
    entity: str | None = None  # instance lead-ins pin the mentioned entity id


class WsWorldRender(BaseModel):
    """World-level generator lexicon. Every field falls back to the in-code table."""

    model_config = ConfigDict(extra="forbid")

    scope_phrases: list[WsScopePhrase] = Field(default_factory=list)
    #: attribute name -> concept entity id whose lead-in makes a passage cross-plane
    attr_concept: dict[str, str] = Field(default_factory=dict)
    #: concept entity id -> language -> lead-ins
    concept_leadins: dict[str, dict[str, list[WsLeadin]]] = Field(default_factory=dict)
    #: language -> instance lead-ins (each pins ``entity``)
    instance_leadins: dict[str, list[WsLeadin]] = Field(default_factory=dict)
    #: "<source_type>/<lang>" -> render count
    cell_renders: dict[str, int] = Field(default_factory=dict)
    default_renders: int | None = None
    scoped_renders: int | None = None
    #: "<modality>/<lang>" -> value-neutral enum frames
    status_frames: dict[str, list[str]] = Field(default_factory=dict)
    #: "<modality>/<lang>" -> date frames
    date_frames: dict[str, list[str]] = Field(default_factory=dict)
    #: language -> hedge words
    hedges: dict[str, list[str]] = Field(default_factory=dict)
    #: worldspec entity type -> RU genitive container noun
    ru_noun_by_type: dict[str, str] = Field(default_factory=dict)


class WsAlias(BaseModel):
    model_config = ConfigDict(extra="forbid")

    alias: str
    language: Literal["en", "ru"]


class WsEntity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    canonical_name: str
    entity_class: Literal["instance", "concept"]
    type: str
    aliases: list[WsAlias] = Field(default_factory=list)
    identifiers: dict[str, str] = Field(default_factory=dict)
    #: RU genitive container noun used before the surface in generic frames
    #: ("максимальный расход насоса Насос-3000"). Falls back to the in-code
    #: per-entity / per-type tables.
    ru_noun: str | None = None


class WsAttribute(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    value_type: Literal["quantity", "enum", "boolean", "date", "identifier", "text"]
    unit: str | None = None
    #: {"rel": x} | {"abs": x} | {"days": n}. Under a ``tolerance_parity``
    #: profile this must EQUAL the engine's live band (§2.1.1c).
    tolerance: dict[str, float] | None = None
    #: language -> attribute surface phrase (``ATTR_SURFACE`` lifted to data).
    surface: dict[str, str] | None = None
    #: which sentence-frame family renders this attribute.
    frame_family: Literal["generic", "status", "date"] | None = None
    #: {"min": si, "max": si} — the principle envelope a `bounds_anomaly` pole
    #: must carry (the field whose absence forced the con-0011/con-0015 patch).
    bounds_envelope: dict[str, float] | None = None


class WsDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    source_type: Literal[
        "contract",
        "standard",
        "techdoc",
        "textbook",
        "paper",
        "email",
        "chat",
        "code",
        "spreadsheet",
        "html",
        "other",
    ]
    language: Literal["en", "ru"]
    format: Literal["text", "binary"]
    owner: Literal["generator", "authored"]
    description: str = ""
    #: RU/EN twin pairing (D2): the other-language document this one twins.
    twin_of: str | None = None
    render: WsDocRender | None = None


class WsFact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    entity: str
    attribute: str
    value_raw: str  # verbatim source language (language policy)
    value_norm: dict[str, Any] | str | None  # {mag,unit,si} | token | ISO date | None
    modality: Literal[
        "requirement",
        "specification",
        "observation",
        "decision",
        "projection",
        "principle",
        "finding",
    ]
    polarity: Literal["affirms", "negates"] = "affirms"
    scope: dict[str, str] = Field(default_factory=dict)  # canonical EN tokens
    source_confidence: Literal["asserted", "approximate", "tentative", "tbd"] = "asserted"
    language: Literal["en", "ru"]
    docs: list[str]
    #: hand-written sentence templates for this fact (``PER_FACT_FRAMES``).
    render: list[WsFactFrame] | None = None


class WsAnomaly(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    kind: Literal[
        "contradiction",
        "homonym",
        "cross_script_twin",
        "alias_variant",
        "scope_trap",
        "near_dupe",
    ]
    note: str = ""
    # contradiction / scope_trap
    expected_tension: str | None = None  # tension type, or "none" (scope_trap only)
    cross_language: bool | None = None
    fact_ids: list[str] = Field(default_factory=list)
    docs: list[str] = Field(default_factory=list)
    scope_compatible: bool | None = None
    bounds_exceeded: bool | None = None
    # homonym / cross_script_twin / alias_variant
    entities: list[str] = Field(default_factory=list)
    surface: str | None = None  # homonym: the shared surface form
    # near_dupe (gap G-c): the two near-identical documents and what diverges
    divergence: Literal["value", "scope", "date"] | None = None
    #: How much of the anomaly is actually EXERCISED by the current build.
    #: ``declared-only`` = the registry row exists but the render mode that
    #: makes it measurable is not built yet (T-W6/T-W7). Anything scored
    #: against a ``declared-only`` row is measuring the declaration, not the
    #: system.
    coverage: Literal["declared-only", "rendered"] | None = None


class WorldSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str
    domain: str
    #: which floor table + gate conditions apply (see PROFILES).
    profile: Literal["w1", "w2", "w2-pilot"] = "w1"
    documents: list[WsDocument]
    entities: list[WsEntity]
    attributes: list[WsAttribute]
    facts: list[WsFact]
    anomalies: list[WsAnomaly]
    render: WsWorldRender | None = None


def load_worldspec(path: Path) -> WorldSpec:
    """Load and pydantic-validate a worldspec file (structural layer only)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return WorldSpec.model_validate(data)


def _entity_surfaces(entity: WsEntity) -> list[str]:
    return [entity.canonical_name, *(a.alias for a in entity.aliases)]


def _has_ru_cyrillic_alias(entity: WsEntity) -> bool:
    return any(a.language == "ru" and CYRILLIC_RE.search(a.alias) for a in entity.aliases)


def _norm_mag(value_norm: dict[str, Any] | str | None) -> float | None:
    if isinstance(value_norm, dict) and isinstance(value_norm.get("mag"), int | float):
        return float(value_norm["mag"])
    return None


def values_within_tolerance(attr: WsAttribute, a: WsFact, b: WsFact) -> bool:
    """True when two facts' values agree within the attribute tolerance.

    NOTE this is the *validator's* copy of the comparison. Under a
    ``tolerance_parity`` profile it is provably the engine's band as well,
    because §2.1.1(c) forces ``attr.tolerance`` to equal the engine's; the
    authoritative verdict for gating always comes from :func:`engine_pair_ttype`.
    """
    if attr.value_type == "quantity":
        ma, mb = _norm_mag(a.value_norm), _norm_mag(b.value_norm)
        if ma is None or mb is None:
            return False
        tol = attr.tolerance or {}
        if "rel" in tol:
            return abs(ma - mb) <= tol["rel"] * max(abs(ma), abs(mb))
        if "abs" in tol:
            return abs(ma - mb) <= tol["abs"]
        return ma == mb
    if attr.value_type == "date":
        da, db = _as_iso_date(a.value_norm), _as_iso_date(b.value_norm)
        if da is None or db is None:
            return False
        band = int((attr.tolerance or {}).get("days", engine_date_band_days()))
        return abs((da - db).days) <= band
    return a.value_norm == b.value_norm


def _as_iso_date(value) -> date | None:
    if isinstance(value, str) and ISO_DATE_RE.match(value):
        return date.fromisoformat(value)
    return None


# ---------------------------------------------------------------------------
# engine bridge — §2.1.1(a)/(c). The gates below must be the ENGINE's verdict,
# never a validator-local re-implementation, so both import the real thing:
# ``contradict._structured_ttype`` (scope gate -> values_conflict -> polarity
# XOR -> classify_pair) and ``compare._DEFAULT_QUANTITY_TOLERANCE``.
# ---------------------------------------------------------------------------

#: A stable synthetic namespace so two facts on the same worldspec entity get
#: the same engine ``entity_id`` (the engine groups pairs on it).
_NS = uuid.UUID("6b3f1d2a-9c4e-4f0b-8a7d-1e2c3b4a5d60")


def _stable_uuid(*parts: str) -> uuid.UUID:
    return uuid.uuid5(_NS, "|".join(parts))


def engine_date_band_days(toml_path: Path | None = None) -> int:
    """``contradiction.date_band_days`` as the LIVE engine reads it (km.toml).

    Read straight from the toml (``KM_TOML`` honoured) — no DB, no env file,
    so validation stays a pure-CPU, offline operation (NFR-1).
    """
    path = toml_path or Path(os.environ.get("KM_TOML") or _REPO_ROOT / "km.toml")
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return _FALLBACK_DATE_BAND_DAYS
    return int(data.get("contradiction", {}).get("date_band_days", _FALLBACK_DATE_BAND_DAYS))


def _engine_cfg(toml_path: Path | None = None) -> dict:
    return {"contradiction": {"date_band_days": engine_date_band_days(toml_path)}}


def to_engine_claim(fact: WsFact, attr: WsAttribute, *, doc: str) -> Any:
    """A worldspec fact as the engine's ``contradict._Claim``.

    Only the fields that steer ``_structured_ttype`` matter: entity/attribute
    identity, value_type/value_norm, modality, polarity, scope, tolerance.
    Span fields are given DISJOINT offsets so the OI-109 same-span guard (which
    ``_structured_ttype`` does not apply anyway) can never mask a verdict.
    """
    return _contradict._Claim(
        claim_id=fact.id,
        entity_id=_stable_uuid("entity", fact.entity),
        attribute_id=_stable_uuid("attribute", fact.attribute),
        value_type=attr.value_type,
        value_norm=fact.value_norm,
        modality=fact.modality,
        polarity=fact.polarity,
        scope=dict(fact.scope),
        cluster_id=_stable_uuid("cluster", fact.id),
        authority_tier=2,
        asserted_at=None,
        created_at=None,
        quote=fact.value_raw,
        value_raw=fact.value_raw,
        doc_id=_stable_uuid("doc", doc),
        char_start=0,
        char_end=0,
        doc_title=doc,
        tolerance=dict(attr.tolerance or {}),
    )


def engine_pair_ttype(
    fa: WsFact, fb: WsFact, attr: WsAttribute, *, cfg: dict | None = None
) -> str | None:
    """The tension the LIVE engine would mint for this fact pair (None == no tension)."""
    ca = to_engine_claim(fa, attr, doc=fa.docs[0] if fa.docs else "")
    cb = to_engine_claim(fb, attr, doc=fb.docs[0] if fb.docs else "")
    return _contradict._structured_ttype(ca, cb, cfg or _engine_cfg())


def _check_value_norm(fact: WsFact, attr: WsAttribute, out: list[str]) -> None:
    vt = attr.value_type
    vn = fact.value_norm
    if vt == "text":
        return  # free text -> null allowed
    if vn is None:
        out.append(f"{fact.id}: value_norm required for value_type {vt!r}")
        return
    if vt == "quantity":
        ok = (
            isinstance(vn, dict)
            and isinstance(vn.get("mag"), int | float)
            and isinstance(vn.get("unit"), str)
            and isinstance(vn.get("si"), int | float)
        )
        if not ok:
            out.append(f"{fact.id}: quantity value_norm must be {{mag, unit, si}}, got {vn!r}")
    elif vt == "date":
        if not (isinstance(vn, str) and ISO_DATE_RE.match(vn)):
            out.append(f"{fact.id}: date value_norm must be ISO 8601 YYYY-MM-DD, got {vn!r}")
    elif vt == "boolean":
        if vn not in ("true", "false"):
            out.append(f"{fact.id}: boolean value_norm must be 'true'|'false', got {vn!r}")
    else:  # enum | identifier -> canonical token
        if not (isinstance(vn, str) and vn):
            out.append(f"{fact.id}: {vt} value_norm must be a non-empty canonical token")


def _check_pair_anomaly(
    an: WsAnomaly,
    facts: dict[str, WsFact],
    attrs: dict[str, WsAttribute],
    out: list[str],
) -> None:
    """Shared checks for contradiction and scope_trap anomalies."""
    if len(an.fact_ids) != 2:
        out.append(f"{an.id}: {an.kind} anomaly must reference exactly 2 fact_ids")
        return
    missing = [fid for fid in an.fact_ids if fid not in facts]
    if missing:
        out.append(f"{an.id}: unknown fact_ids {missing}")
        return
    fa, fb = (facts[fid] for fid in an.fact_ids)

    if fa.attribute != fb.attribute:
        out.append(
            f"{an.id}: paired facts must share an attribute "
            f"({fa.id}={fa.attribute!r}, {fb.id}={fb.attribute!r})"
        )
    for field in ("expected_tension", "cross_language", "scope_compatible", "bounds_exceeded"):
        if getattr(an, field) is None:
            out.append(f"{an.id}: {an.kind} anomaly missing required field {field!r}")
            return
    if an.cross_language != (fa.language != fb.language):
        out.append(
            f"{an.id}: cross_language={an.cross_language} but fact languages are "
            f"{fa.language}/{fb.language}"
        )
    if set(an.docs) != set(fa.docs) | set(fb.docs):
        out.append(f"{an.id}: docs must equal the union of the referenced facts' docs")
    if an.bounds_exceeded:
        mods = {fa.modality, fb.modality}
        valid = "principle" in mods and any(
            m in INSTANCE_PLANE_MODALITIES for m in mods - {"principle"}
        )
        if not valid:
            out.append(
                f"{an.id}: bounds_exceeded=True only valid when exactly one side is "
                f"'principle' and the other is instance-plane; got {sorted(mods)}"
            )

    if an.kind == "contradiction":
        if an.expected_tension not in TENSION_TYPES:
            out.append(f"{an.id}: expected_tension {an.expected_tension!r} not a tension type")
            return
        got = classify_pair(
            fa.modality,
            fb.modality,
            scope_compatible=bool(an.scope_compatible),
            bounds_exceeded=bool(an.bounds_exceeded),
        )
        if got != an.expected_tension:
            out.append(
                f"{an.id}: expected_tension {an.expected_tension!r} disagrees with "
                f"classify_pair({fa.modality!r}, {fb.modality!r}, "
                f"scope_compatible={an.scope_compatible}, "
                f"bounds_exceeded={an.bounds_exceeded}) = {got!r}"
            )
    else:  # scope_trap
        if an.expected_tension not in ("scope_mismatch", "none"):
            out.append(
                f"{an.id}: scope_trap expected_tension must be 'scope_mismatch' or "
                f"'none', got {an.expected_tension!r}"
            )
            return
        if an.expected_tension == "scope_mismatch":
            if an.scope_compatible:
                out.append(f"{an.id}: scope_mismatch trap must set scope_compatible=false")
            got = classify_pair(
                fa.modality,
                fb.modality,
                scope_compatible=bool(an.scope_compatible),
                bounds_exceeded=bool(an.bounds_exceeded),
            )
            if got != "scope_mismatch":
                out.append(f"{an.id}: classify_pair returned {got!r}, not 'scope_mismatch'")
            if fa.scope == fb.scope:
                out.append(
                    f"{an.id}: scope_mismatch trap requires differing fact scopes "
                    f"(both are {fa.scope!r})"
                )
        else:  # "none": looks contradictory but values agree within tolerance
            if not an.scope_compatible:
                out.append(f"{an.id}: 'none' scope trap must set scope_compatible=true")
            attr = attrs.get(fa.attribute)
            if attr is not None and not values_within_tolerance(attr, fa, fb):
                out.append(
                    f"{an.id}: 'none' scope trap values must agree within tolerance "
                    f"({fa.value_raw!r} vs {fb.value_raw!r})"
                )


def consistency_sweep_violations(spec: WorldSpec) -> list[str]:
    """§2.1.1(a) — the GLOBAL pairwise consistency sweep.

    ``validate_worldspec``'s declared-anomaly check only ever looks at pairs the
    author *declared*. This sweeps **every** same-``(entity, attribute)`` fact
    pair in the world — across documents, across languages, polarity-aware —
    through the engine's own ``_structured_ttype`` and requires:

    * an **undeclared** pair mints **nothing**. A pair that mints is an
      *undeclared anomaly*: it manufactures a "false positive" that would be
      charged to the tension engine, so it is a validation ERROR, fixed by
      changing the fact or declaring the anomaly.
    * a **declared** pair mints **exactly** its ``expected_tension`` (``None``
      for ``expected_tension == "none"``). This is engine truth, not the
      matrix-only agreement the declared check does, and it is what would have
      caught the ``con-0011``/``con-0015`` hand-patch.

    O(n^2) *within* an ``(entity, attribute)`` group only, so it is trivially
    affordable at the W2 budget of ~420 facts.
    """
    out: list[str] = []
    attrs = {a.name: a for a in spec.attributes}
    facts = {f.id: f for f in spec.facts}
    cfg = _engine_cfg()

    declared: dict[frozenset[str], WsAnomaly] = {}
    for an in spec.anomalies:
        if an.kind in ("contradiction", "scope_trap") and len(an.fact_ids) == 2:
            key = frozenset(an.fact_ids)
            if len(key) == 2 and all(fid in facts for fid in key):
                declared[key] = an

    groups: dict[tuple[str, str], list[WsFact]] = {}
    for f in spec.facts:
        if f.attribute in attrs:
            groups.setdefault((f.entity, f.attribute), []).append(f)

    seen_declared: set[frozenset[str]] = set()
    for (entity_id, attr_name), members in sorted(groups.items()):
        attr = attrs[attr_name]
        for fa, fb in combinations(sorted(members, key=lambda f: f.id), 2):
            got = engine_pair_ttype(fa, fb, attr, cfg=cfg)
            key = frozenset({fa.id, fb.id})
            an = declared.get(key)
            if an is None:
                if got is not None:
                    out.append(
                        f"sweep: UNDECLARED tension {got!r} between {fa.id} and {fb.id} "
                        f"(entity={entity_id}, attribute={attr_name}, "
                        f"{fa.value_raw!r} vs {fb.value_raw!r}) — declare the anomaly "
                        f"or change the fact"
                    )
                continue
            seen_declared.add(key)
            want = None if an.expected_tension == "none" else an.expected_tension
            if got != want:
                out.append(
                    f"sweep: {an.id} declares expected_tension={an.expected_tension!r} but the "
                    f"engine mints {got!r} for {fa.id}/{fb.id} "
                    f"(entity={entity_id}, attribute={attr_name})"
                )

    # A declared pair whose facts sit on DIFFERENT entities is never grouped by
    # the engine, so the sweep cannot vouch for it; say so instead of silently
    # certifying it (its realization depends on entity resolution merging them).
    for key, an in sorted(declared.items(), key=lambda kv: kv[1].id):
        if key in seen_declared:
            continue
        fa, fb = (facts[fid] for fid in sorted(key))
        if fa.entity != fb.entity:
            out.append(
                f"sweep: {an.id} pairs facts on DIFFERENT entities "
                f"({fa.entity} / {fb.entity}); the structured producer groups on entity_id "
                f"and would never compare them — an entity-resolution merge is required, "
                f"which the closed-world gate cannot certify"
            )
    return out


def tolerance_parity_violations(spec: WorldSpec, *, toml_path: Path | None = None) -> list[str]:
    """§2.1.1(c) — the worldspec's tolerances must BE the engine's tolerances.

    ``WsAttribute.tolerance`` is an independent copy consumed only by the
    validator, while the engine bands on the per-claim tolerance the extractor
    emitted, falling back to ``compare._DEFAULT_QUANTITY_TOLERANCE`` for
    quantities and ``contradiction.date_band_days`` for dates. W2's extractor
    output is not under our control, so the only safe assumption is the
    fallback — and the drift is silent and directional (a trap certified as
    "agrees within tolerance" at rel=0.02 CONFLICTS in the engine at 0.05).
    """
    out: list[str] = []
    used = {f.attribute for f in spec.facts}
    band = engine_date_band_days(toml_path)
    for attr in spec.attributes:
        if attr.name not in used:
            continue
        tol = attr.tolerance
        if attr.value_type == "quantity":
            if tol != _DEFAULT_QUANTITY_TOLERANCE:
                out.append(
                    f"tolerance parity: {attr.name}: tolerance {tol!r} != the engine's "
                    f"quantity band {_DEFAULT_QUANTITY_TOLERANCE!r} "
                    f"(compare._DEFAULT_QUANTITY_TOLERANCE)"
                )
        elif attr.value_type == "date":
            if tol != {"days": band}:
                out.append(
                    f"tolerance parity: {attr.name}: tolerance {tol!r} != the engine's date "
                    f"band {{'days': {band}}} (km.toml contradiction.date_band_days)"
                )
        elif tol is not None:
            out.append(
                f"tolerance parity: {attr.name}: {attr.value_type} values are compared "
                f"exactly (casefold) by the engine — a tolerance ({tol!r}) is meaningless "
                f"and would make the gold disagree with the engine"
            )
    return out


def effective_config_parity_violations(spec: WorldSpec, effective_cfg: dict) -> list[str]:
    """§2.1.1(c), DB side — **MANDATORY at run pre-flight** (Track G).

    :func:`tolerance_parity_violations` certifies the worldspec against
    ``km.toml``. The live engine does not read ``km.toml``: it reads
    ``effective_config``, and ``contradiction.date_band_days`` is an
    admin-editable row seeded into ``km.config`` by migration 0001. The two
    agree today (30 == 30) — but a single DB-row edit drifts the engine away
    from the certified gold *silently and directionally*, exactly the failure
    §2.1.1(c) exists to prevent.

    ``effective_cfg`` is the already-merged dict from
    ``km.common.config.effective_config(conn, toml)``; keeping it a parameter
    makes this pure and unit-testable against a drifting overlay.
    """
    band = effective_cfg.get("contradiction", {}).get("date_band_days", _FALLBACK_DATE_BAND_DAYS)
    try:
        band = int(band)
    except (TypeError, ValueError):
        return [
            f"effective-config parity: contradiction.date_band_days is {band!r}, not an integer"
        ]
    out: list[str] = []
    used = {f.attribute for f in spec.facts}
    for attr in spec.attributes:
        if attr.name not in used or attr.value_type != "date":
            continue
        if attr.tolerance != {"days": band}:
            out.append(
                f"effective-config parity: {attr.name}: tolerance {attr.tolerance!r} != the RUN "
                f"database's contradiction.date_band_days ({{'days': {band}}}). The km.config row "
                f"has drifted from km.toml; the synthetic tension denominator is void until they "
                f"agree."
            )
    toml_band = engine_date_band_days()
    if band != toml_band:
        out.append(
            f"effective-config parity: km.config contradiction.date_band_days ({band}) != "
            f"km.toml ({toml_band}) — the engine follows the DB row, the generation-time gate "
            f"followed the toml"
        )
    return out


def assert_live_config_parity(spec: WorldSpec, *, database_url: str | None = None) -> list[str]:
    """Read-only convenience wrapper over :func:`effective_config_parity_violations`.

    Opens ONE read-only connection to the run database, reads
    ``effective_config`` and re-asserts parity. Track G's pre-run step calls
    this; nothing here writes.
    """
    from sqlalchemy import create_engine, text  # local import: keeps validation DB-free

    from km.common.config import effective_config
    from km.common.db import _to_sqlalchemy_url

    if database_url is None:
        from km.common.config import driver_dsn

        # OI-570: an unset DSN refuses (no /etc/km/env fallback)
        database_url = driver_dsn(allow_production=True)
    engine = create_engine(
        _to_sqlalchemy_url(database_url),
        connect_args={"options": "-c default_transaction_read_only=on"},
    )
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            merged = effective_config(conn, _load_toml())
    finally:
        engine.dispose()
    return effective_config_parity_violations(spec, merged)


def _load_toml(toml_path: Path | None = None) -> dict:
    path = toml_path or Path(os.environ.get("KM_TOML") or _REPO_ROOT / "km.toml")
    try:
        return tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def near_dupe_warnings(spec: WorldSpec, corpus_root: Path | None = None) -> list[str]:
    """WARNINGS (never errors) for near-dupe rows that cannot yet be exercised.

    A ``near_dupe`` anomaly is only measurable when the two documents really
    are near-identical prose differing in ONE planted way: that is what tests
    dedupe, corroboration clustering, and "does a *near*-dupe divergence mint
    the right thing". A registry row over two merely-related documents
    exercises none of that — it is a declaration. The paired render mode that
    makes it real is T-W7 (wave 2), so this is a warning, not a gate.
    """
    out: list[str] = []
    docs = {d.path: d for d in spec.documents}
    facts_by_doc: dict[str, set[str]] = {}
    for f in spec.facts:
        for p in f.docs:
            facts_by_doc.setdefault(p, set()).add(f.id)

    for an in spec.anomalies:
        if an.kind != "near_dupe" or len(an.docs) != 2:
            continue
        a, b = an.docs
        shared = facts_by_doc.get(a, set()) & facts_by_doc.get(b, set())
        if not shared:
            out.append(
                f"{an.id}: near_dupe documents share ZERO facts ({a}, {b}) — the pair cannot "
                f"exercise dedupe or corroboration clustering; it is declaration-only until "
                f"T-W7's paired render mode lands"
            )
        sim = _doc_similarity(a, b, docs, corpus_root)
        if sim is not None and sim < 0.70:
            out.append(
                f"{an.id}: near_dupe documents are only {sim:.0%} similar ({a}, {b}); a near-dupe "
                f"pair should be near-identical prose with ONE planted divergence"
            )
        if (not shared or (sim is not None and sim < 0.70)) and an.coverage != "declared-only":
            out.append(
                f"{an.id}: mark coverage='declared-only' so nothing scores this row as if the "
                f"near-dupe behaviour had been measured"
            )
    return out


def _doc_similarity(
    a: str, b: str, docs: dict[str, WsDocument], corpus_root: Path | None
) -> float | None:
    """Word-shingle Jaccard over the RENDERED documents when they exist on disk,
    else over the render blocks' scaffolding text. None when neither resolves."""
    texts: list[str] = []
    for path in (a, b):
        text = None
        if corpus_root is not None:
            candidate = Path(corpus_root) / path
            if candidate.is_file():
                text = candidate.read_text(encoding="utf-8")
        if text is None:
            doc = docs.get(path)
            render = doc.render if doc is not None else None
            if render is None:
                return None
            text = " ".join(
                [render.title or "", *render.sections, *(n.text for n in render.narratives)]
            )
        texts.append(text)
    grams = [_shingles(t) for t in texts]
    if not grams[0] or not grams[1]:
        return None
    inter = len(grams[0] & grams[1])
    return inter / (len(grams[0]) + len(grams[1]) - inter)


_WORD_RE = re.compile(r"\w+", re.UNICODE)


def _shingles(text: str, n: int = 4) -> set[str]:
    words = _WORD_RE.findall(text.lower())
    if len(words) < n:
        return {" ".join(words)} if words else set()
    return {" ".join(words[i : i + n]) for i in range(len(words) - n + 1)}


def scaffold_sterility_violations(spec: WorldSpec) -> list[str]:
    """§2.1.1(b) — every template declares what its scaffolding asserts.

    Per generator-owned document: either ``mode="sterile"`` (a facts-removed
    rendering yields ZERO claims — proven by the ``llm``-marked extractor test
    over the renderings the generator emits) or ``mode="declared"`` (the
    scaffold's claims are enumerated as narrative claims and carved out of the
    precision denominator by name). Silence is not an option; an unexplained
    denominator is how a precision number becomes fiction.
    """
    out: list[str] = []
    for doc in spec.documents:
        if doc.owner != "generator":
            continue
        render = doc.render
        decl = render.scaffold_sterility if render is not None else None
        if decl is None:
            out.append(
                f"{doc.path}: render.scaffold_sterility is not declared "
                f"(§2.1.1b requires 'sterile' or 'declared' per template)"
            )
            continue
        narrative_claims = [c for n in (render.narratives if render else []) for c in n.claims]
        if decl.mode == "sterile" and narrative_claims:
            out.append(
                f"{doc.path}: declared scaffold_sterility='sterile' but its narratives carry "
                f"{len(narrative_claims)} claim(s) — use mode='declared'"
            )
        if decl.mode == "declared" and not narrative_claims:
            out.append(
                f"{doc.path}: declared scaffold_sterility='declared' but enumerates no "
                f"scaffold claims — use mode='sterile'"
            )
        for n in render.narratives if render else []:
            for c in n.claims:
                if c.quote not in n.text:
                    out.append(
                        f"{doc.path}: scaffold claim quote {c.quote!r} is not a verbatim "
                        f"substring of its narrative"
                    )
    return out


#: bounds_anomaly poles: reference-plane principle claims are born advisory
#: (extract.py's ``reference_plane_source_types`` = textbook/paper) and the
#: engine's candidate SQL excludes advisory claims, so a bounds pole anywhere
#: else than standard/contract can never reach ``contradict._violates``
#: (corpus plan constraint 4, now enforced).
_BOUNDS_POLE_SOURCE_TYPES = frozenset({"standard", "contract"})

#: G-4 arm (a): two numeric tokens joined as a range — a dash/ellipsis join
#: ("50–150", "-25…-15") or a join word with mandatory whitespace
#: ("50 to 150", "от 50 до 150", "с 50 по 150"). Bare "X and Y" is NOT a
#: range join (impl review MAJOR-1) — "between X and Y" passes via arm (b).
_RANGE_JOIN_RE = re.compile(
    r"\d\s*(?:[–—−\-…]|\.\.)\s*[-+−]?\d" r"|\d\s+(?:до|to|по)\s+[-+−]?\d",
    re.IGNORECASE,
)
#: Scrubbed out of the text BEFORE the range-join test: ISO dates and
#: dotted designation chains ("2026-07-31", "12.1.005-88") whose ASCII
#: hyphens would otherwise read as range joins (impl review MAJOR-1).
#: Residual, documented in Amendment A1: single-dot designations with a
#: trailing year ("34.12-2018") are indistinguishable from decimal ranges
#: and are NOT scrubbed — do not use them inside a bounds pole's value_raw.
_DATE_OR_DESIGNATION_RE = re.compile(r"\d{4}-\d{2}-\d{2}|\d+(?:\.\d+){2,}-\d+")
_NUMERIC_TOKEN_RE = re.compile(r"[-+−]?\d+(?:[.,]\d+)?")
#: G-4 arm (b): one numeric token + a bound word (casefolded substring/stem
#: match). This is the ACCEPTED VOCABULARY, documented verbatim in the corpus
#: plan's Amendment A1 — extend it there and here together.
_BOUND_KEYWORDS = (
    "at least",
    "at most",
    "up to",
    "not exceed",  # "shall not exceed", "must not exceed"
    "not to exceed",
    "no more than",
    "no less than",
    "below",
    "above",
    "minimum",
    "maximum",
    "between",
    "or less",
    "or more",
    "≤",
    "≥",
    "<=",
    ">=",
    "не более",
    "не менее",
    "не выше",
    "не ниже",
    "превыша",  # stem: "не превышает", "не должна превышать"
    "не долж",  # stem: "не должна/не должен ..."
    "свыше",
    "ниже",
    "более",
    "менее",
    "до ",  # bare "до 150 л/с" (up to)
    "минимум",
    "максимум",
    "в пределах",
)


def _states_a_bound(raw: str) -> bool:
    if _RANGE_JOIN_RE.search(_DATE_OR_DESIGNATION_RE.sub(" ", raw)):
        return True
    low = raw.casefold()
    return bool(_NUMERIC_TOKEN_RE.search(raw)) and any(k in low for k in _BOUND_KEYWORDS)


def bounds_reachability_violations(spec: WorldSpec) -> list[str]:
    """Session-18 bounds_anomaly resolution, deliverable D1 (``w2`` only).

    A planted ``bounds_anomaly`` the deployed engine can never mint is the
    an-w003 defect: declared in gold, structurally dark, and scored as an
    engine miss. Four checks make the anomaly *reachable* (the extractor-side
    envelope emission stays an OI-20 post-run lever — the class is
    EXPECTED-DARK for the run either way, see corpus plan Amendment A1):

    - **G-1** principle pole docs are ``standard``/``contract`` (constraint 4;
      reference-plane principle claims are born advisory) AND
      generator-owned (the ``value_raw``-realized self-check skips
      non-generator docs).
    - **G-2** each pole is single-doc and the two docs are distinct (the
      recall metric traces poles to "both declared documents").
    - **G-4** the principle pole's ``value_raw`` states a bound or range —
      the envelope must be derivable from the rendered text. Deliberately
      does NOT cross-check numbers against the SI envelope (unit conversion
      makes exact matching wrong): asserts *a bound is stated*, not *which*.
    - **G-5** the principle pole's own ``si`` lies inside its envelope (an
      eccentric ``si`` manufactures undeclared-tension sweep failures).

    (G-3, the hybrid ``{mag,unit,si,min,max}`` value_norm shape, is already
    enforced unconditionally by ``_check_value_norm`` + the consistency
    sweep; a pinned test guards it. The real clustering constraint is not
    checkable here — the sweep fabricates ``cluster_id``.)

    Public so wave-2 bounds-fragment tests can call it directly before the
    merged world validates under ``--profile w2``.
    """
    out: list[str] = []
    facts = {f.id: f for f in spec.facts}
    docs = {d.path: d for d in spec.documents}
    for an in spec.anomalies:
        if an.kind != "contradiction" or not an.bounds_exceeded:
            continue
        poles = [facts[fid] for fid in an.fact_ids if fid in facts]
        if len(poles) != 2:
            continue  # unknown fact ids are _check_pair_anomaly's report
        principals = [f for f in poles if f.modality == "principle"]
        if len(principals) != 1:
            continue  # principle × instance-plane legality is _check_pair_anomaly's report
        p = principals[0]
        i = next(f for f in poles if f.id != p.id)

        for path in p.docs:
            d = docs.get(path)
            if d is None:
                continue  # unknown doc is the facts block's report
            if d.source_type not in _BOUNDS_POLE_SOURCE_TYPES:
                out.append(
                    f"{an.id}: bounds-reachability G-1 — principle pole {p.id} lives in "
                    f"{path} (source_type {d.source_type!r}); reference-plane principle "
                    f"claims are born advisory, so bounds poles go in standard/contract "
                    f"only (constraint 4)"
                )
            if d.owner != "generator":
                out.append(
                    f"{an.id}: bounds-reachability G-1 — principle pole {p.id} doc {path} "
                    f"has owner {d.owner!r}; the value_raw-realized self-check covers "
                    f"generator-owned prose only"
                )

        if len(p.docs) != 1 or len(i.docs) != 1:
            out.append(
                f"{an.id}: bounds-reachability G-2 — each bounds pole must be single-doc "
                f"({p.id}: {len(p.docs)} docs, {i.id}: {len(i.docs)}); multi-doc poles "
                f"make the recall metric's 'both declared documents' ambiguous"
            )
        elif p.docs[0] == i.docs[0]:
            out.append(
                f"{an.id}: bounds-reachability G-2 — poles {p.id}/{i.id} share document "
                f"{p.docs[0]}; the recall metric requires cross-document poles"
            )

        if not _states_a_bound(p.value_raw):
            out.append(
                f"{an.id}: bounds-reachability G-4 — principle pole {p.id} value_raw "
                f"{p.value_raw!r} states no bound/range; the envelope must be derivable "
                f"from the rendered text (accepted vocabulary: corpus plan Amendment A1)"
            )

        vn = p.value_norm if isinstance(p.value_norm, dict) else {}
        si = vn.get("si")
        lo, hi = vn.get("min"), vn.get("max")
        if isinstance(si, int | float) and not isinstance(si, bool):
            below = isinstance(lo, int | float) and not isinstance(lo, bool) and si < lo
            over = isinstance(hi, int | float) and not isinstance(hi, bool) and si > hi
            if below or over:
                out.append(
                    f"{an.id}: bounds-reachability G-5 — principle pole {p.id} si={si} "
                    f"lies outside its own envelope [min={lo}, max={hi}]; an eccentric "
                    f"si manufactures undeclared-tension sweep failures"
                )
    return out


def validate_worldspec(spec: WorldSpec, *, profile: Profile | None = None) -> list[str]:
    """Full semantic validation; returns a list of violations (empty == valid)."""
    prof = profile or get_profile(spec.profile)
    out: list[str] = []

    # --- uniqueness -------------------------------------------------------
    for label, ids in (
        ("entity", [e.id for e in spec.entities]),
        ("attribute", [a.name for a in spec.attributes]),
        ("fact", [f.id for f in spec.facts]),
        ("anomaly", [a.id for a in spec.anomalies]),
        ("document", [d.path for d in spec.documents]),
    ):
        seen: set[str] = set()
        for i in ids:
            if i in seen:
                out.append(f"{i}: duplicate {label} id")
            seen.add(i)

    entities = {e.id: e for e in spec.entities}
    attrs = {a.name: a for a in spec.attributes}
    facts = {f.id: f for f in spec.facts}
    docs = {d.path: d for d in spec.documents}

    # --- documents --------------------------------------------------------
    for d in spec.documents:
        m = DOC_PATH_RE.match(d.path)
        if not m:
            out.append(f"{d.path}: document path must match docs/<source_type>/<slug>-<lang>.<ext>")
            continue
        if m.group("source_type") != d.source_type:
            out.append(
                f"{d.path}: path directory {m.group('source_type')!r} does not match "
                f"source_type {d.source_type!r}"
            )
        if m.group("lang") != d.language:
            out.append(
                f"{d.path}: path language suffix {m.group('lang')!r} does not match "
                f"language {d.language!r}"
            )

    # --- entities ---------------------------------------------------------
    for e in spec.entities:
        for a in e.aliases:
            if a.language == "ru" and not CYRILLIC_RE.search(a.alias):
                out.append(
                    f"{e.id}: RU alias {a.alias!r} is not Cyrillic (transliteration is not allowed)"
                )

    # --- attributes -------------------------------------------------------
    for a in spec.attributes:
        if a.value_type == "quantity" and not a.unit:
            out.append(f"{a.name}: quantity attribute requires a unit")
        if a.tolerance is not None and not (
            {"rel"} >= set(a.tolerance)
            or {"abs"} >= set(a.tolerance)
            or {"days"} >= set(a.tolerance)
        ):
            out.append(f"{a.name}: tolerance must be {{'rel': x}}, {{'abs': x}} or {{'days': n}}")
        if a.surface is not None and set(a.surface) != {"en", "ru"}:
            out.append(f"{a.name}: render surface must carry both 'en' and 'ru'")
        if a.bounds_envelope is not None and not (
            set(a.bounds_envelope) <= {"min", "max"} and a.bounds_envelope
        ):
            out.append(f"{a.name}: bounds_envelope must be {{'min': x}} and/or {{'max': x}}")

    # --- facts ------------------------------------------------------------
    referenced_docs: set[str] = set()
    entities_with_facts: set[str] = set()
    for f in spec.facts:
        if f.entity not in entities:
            out.append(f"{f.id}: unknown entity {f.entity!r}")
        else:
            entities_with_facts.add(f.entity)
        if f.attribute not in attrs:
            out.append(f"{f.id}: unknown attribute {f.attribute!r}")
        else:
            _check_value_norm(f, attrs[f.attribute], out)
        if not f.docs:
            out.append(f"{f.id}: fact must be assigned to at least one document")
        for p in f.docs:
            referenced_docs.add(p)
            if p not in docs:
                out.append(f"{f.id}: doc {p!r} not in the documents registry")
            elif docs[p].language != f.language:
                out.append(
                    f"{f.id}: fact language {f.language!r} does not match doc {p!r} "
                    f"language {docs[p].language!r}"
                )

    for p in docs:
        if p not in referenced_docs:
            out.append(f"{p}: document is not referenced by any fact")
    for eid in entities:
        if eid not in entities_with_facts:
            out.append(f"{eid}: entity has no fact (it would never appear in the corpus)")

    # --- anomalies --------------------------------------------------------
    for an in spec.anomalies:
        if an.kind in ("contradiction", "scope_trap"):
            _check_pair_anomaly(an, facts, attrs, out)
        elif an.kind == "near_dupe":
            pass  # checked below (document-level, not entity-level)
        else:
            want = 1 if an.kind == "cross_script_twin" else 2
            if len(an.entities) < want or len(set(an.entities)) != len(an.entities):
                out.append(f"{an.id}: {an.kind} anomaly must reference {want}+ distinct entities")
                continue
            missing = [eid for eid in an.entities if eid not in entities]
            if missing:
                out.append(f"{an.id}: unknown entities {missing}")
                continue
            if an.kind == "homonym":
                if not an.surface:
                    out.append(f"{an.id}: homonym anomaly requires the shared 'surface'")
                else:
                    sur = an.surface.casefold()
                    for eid in an.entities:
                        if not any(sur in s.casefold() for s in _entity_surfaces(entities[eid])):
                            out.append(
                                f"{an.id}: surface {an.surface!r} does not appear in any "
                                f"surface form of {eid}"
                            )
            elif an.kind == "cross_script_twin":
                for eid in an.entities:
                    e = entities[eid]
                    if not (LATIN_RE.search(e.canonical_name) and _has_ru_cyrillic_alias(e)):
                        out.append(
                            f"{an.id}: {eid} needs a Latin canonical name AND a Cyrillic "
                            f"RU alias to be a cross-script twin"
                        )

    # --- bounds_envelope vs the principle poles that must carry it ---------
    #
    # `_bounds_exceeded` reads {min,max} off the PRINCIPLE CLAIM's value_norm,
    # not off the attribute. An attribute that declares an envelope its
    # principle facts do not carry is the con-0011/con-0015 trap in a new
    # costume: the anomaly is declared, and the engine silently mints nothing.
    for attr in spec.attributes:
        if attr.bounds_envelope is None:
            continue
        principles = [
            f for f in spec.facts if f.attribute == attr.name and f.modality == "principle"
        ]
        if not principles:
            out.append(
                f"{attr.name}: bounds_envelope is declared but no 'principle' fact uses the "
                f"attribute — nothing can carry the envelope into the engine"
            )
        for f in principles:
            vn = f.value_norm if isinstance(f.value_norm, dict) else {}
            for key, want in attr.bounds_envelope.items():
                got = vn.get(key)
                if got is None:
                    out.append(
                        f"{f.id}: principle pole omits {key!r} from value_norm, so "
                        f"contradict._bounds_exceeded can never fire for "
                        f"{attr.name} (attribute declares {key}={want})"
                    )
                elif got != want:
                    out.append(
                        f"{f.id}: principle pole's value_norm {key}={got!r} disagrees with "
                        f"{attr.name}.bounds_envelope {key}={want!r}"
                    )

    # --- near-dupe (gap G-c) + RU/EN twin pairing --------------------------
    for an in spec.anomalies:
        if an.kind != "near_dupe":
            continue
        if len(an.docs) != 2 or len(set(an.docs)) != 2:
            out.append(f"{an.id}: near_dupe anomaly must reference exactly 2 distinct docs")
        if an.divergence is None:
            out.append(f"{an.id}: near_dupe anomaly must declare 'divergence'")
        for p in an.docs:
            if p not in docs:
                out.append(f"{an.id}: doc {p!r} not in the documents registry")

    for d in spec.documents:
        if d.twin_of is None:
            continue
        twin = docs.get(d.twin_of)
        if twin is None:
            out.append(f"{d.path}: twin_of {d.twin_of!r} is not in the documents registry")
        elif twin.language == d.language:
            out.append(
                f"{d.path}: twin_of {d.twin_of!r} must be the OTHER language "
                f"(both are {d.language!r})"
            )
        elif twin.twin_of not in (None, d.path):
            out.append(f"{d.path}: twin_of {d.twin_of!r} already twins {twin.twin_of!r}")

    # --- render-block references -------------------------------------------
    for d in spec.documents:
        if d.render is None:
            continue
        for n in d.render.narratives:
            for eid, _surface in n.mentions:
                if eid not in entities:
                    out.append(f"{d.path}: narrative mentions unknown entity {eid!r}")
        if d.source_type == "email" and d.render.email is None:
            out.append(f"{d.path}: email documents need render.email headers")
        if d.source_type == "chat" and d.render.chat is None:
            out.append(f"{d.path}: chat documents need render.chat nicks/fillers")

    # --- profile gate conditions (§2.1.1) ----------------------------------
    if prof.consistency_sweep:
        out.extend(consistency_sweep_violations(spec))
    if prof.tolerance_parity:
        out.extend(tolerance_parity_violations(spec))
    if prof.scaffold_sterility:
        out.extend(scaffold_sterility_violations(spec))
    if prof.bounds_reachability:
        out.extend(bounds_reachability_violations(spec))

    # --- floors (AC-3 + Wave-1 volumes) ------------------------------------
    counts = floor_counts(spec)
    for key, floor in prof.floors.items():
        if counts[key] < floor:
            out.append(f"floor: {key} = {counts[key]} < required {floor}")
    if prof.require_both_entity_classes and (
        not any(e.entity_class == "instance" for e in spec.entities)
        or not any(e.entity_class == "concept" for e in spec.entities)
    ):
        out.append("floor: entities must include both 'instance' and 'concept' classes")

    return out


def floor_counts(spec: WorldSpec) -> dict[str, int]:
    """Counts backing the floor checks (also quoted in the wave report)."""
    contradictions = [a for a in spec.anomalies if a.kind == "contradiction"]
    tension_types = {
        a.expected_tension for a in contradictions if a.expected_tension in TENSION_TYPES
    }
    langs = [f.language for f in spec.facts]
    return {
        "entities": len(spec.entities),
        "ru_alias_entities": sum(1 for e in spec.entities if _has_ru_cyrillic_alias(e)),
        "attributes": len(spec.attributes),
        "facts": len(spec.facts),
        "facts_en": langs.count("en"),
        "facts_ru": langs.count("ru"),
        "documents": len(spec.documents),
        "contradictions": len(contradictions),
        "contradiction_cross_language": sum(1 for a in contradictions if a.cross_language),
        "tension_types_covered": len(tension_types),
        "homonyms": sum(1 for a in spec.anomalies if a.kind == "homonym"),
        "cross_script_twins": sum(1 for a in spec.anomalies if a.kind == "cross_script_twin"),
        "alias_variants": sum(1 for a in spec.anomalies if a.kind == "alias_variant"),
        "scope_traps": sum(1 for a in spec.anomalies if a.kind == "scope_trap"),
        "near_dupes": sum(1 for a in spec.anomalies if a.kind == "near_dupe"),
        "twin_pairs": sum(1 for d in spec.documents if d.twin_of),
        # per-class counts (the aggregate floors above are satisfiable by a
        # skewed world; these are not)
        **{
            f"contradiction_{t}": sum(1 for a in contradictions if a.expected_tension == t)
            for t in TENSION_TYPES
        },
        **{
            f"scope_trap_{arm}": sum(
                1 for a in spec.anomalies if a.kind == "scope_trap" and a.expected_tension == arm
            )
            for arm in ("scope_mismatch", "none")
        },
    }


def _default_worldspec_path() -> Path:
    return Path(__file__).resolve().parents[1] / "corpus" / "worldspec.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate a KM eval worldspec file.")
    parser.add_argument(
        "path",
        nargs="?",
        default=str(_default_worldspec_path()),
        help="path to worldspec.json (default: eval/corpus/worldspec.json)",
    )
    parser.add_argument(
        "--profile",
        default=None,
        choices=sorted(PROFILES),
        help="override the spec's declared profile (floors + §2.1.1 gate conditions)",
    )
    parser.add_argument(
        "--assert-effective-config",
        action="store_true",
        help="ALSO re-assert tolerance parity against the RUN DATABASE's effective_config "
        "(read-only). MANDATORY at run pre-flight — km.config can drift from km.toml.",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="DSN for --assert-effective-config (default: km.common.config)",
    )
    args = parser.parse_args(argv)
    try:
        spec = load_worldspec(Path(args.path))
    except (OSError, json.JSONDecodeError, ValidationError) as exc:
        print(f"worldspec: failed to load {args.path}: {exc}", file=sys.stderr)
        return 1
    prof = get_profile(args.profile or spec.profile)
    violations = validate_worldspec(spec, profile=prof)
    if args.assert_effective_config:
        try:
            violations = violations + assert_live_config_parity(
                spec, database_url=args.database_url
            )
        except Exception as exc:  # noqa: BLE001 - a pre-flight gate must not pass on error
            violations = violations + [f"effective-config parity: could not read the run DB: {exc}"]
    for w in near_dupe_warnings(spec):
        print(f"WARNING {w}", file=sys.stderr)
    if violations:
        for v in violations:
            print(f"VIOLATION {v}", file=sys.stderr)
        print(f"worldspec: INVALID ({len(violations)} violations)", file=sys.stderr)
        return 1
    counts = floor_counts(spec)
    summary = ", ".join(f"{k}={v}" for k, v in counts.items())
    gates = [
        name
        for name, on in (
            ("consistency-sweep", prof.consistency_sweep),
            ("tolerance-parity", prof.tolerance_parity),
            ("scaffold-sterility", prof.scaffold_sterility),
            ("bounds-reachability", prof.bounds_reachability),
        )
        if on
    ]
    print(f"worldspec: OK [profile={prof.name}, gates={'+'.join(gates) or 'none'}] ({summary})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
