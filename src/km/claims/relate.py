"""relate stage — Wave 4 Task 8 (docs/plans/wave-4-claim-layer.md "### Task 8").

Reads the staged `relations[]` written by the extract stage (`km.chunk_extractions
.payload`), resolves each relation's subject/object entity surfaces against the
registry with the SAME blocking/decide machinery Task 4 built (`km.claims.blocking`,
`km.claims.decide` — no duplicate resolution logic here), upserts `km.relations`, and
enqueues `contradict` for the document's touched entity set.

M22 concept seeding: an *unresolved* OBJECT surface of an `implements`/`conforms_to`
relation mints a PROVISIONAL `entity_class='reference'` entity instead of following the
normal decide-flow mint (addendum M22 — "Wave 4 additionally seeds the concept registry
from instance-plane relation objects... before any reference-plane doc is
claim-extracted"). `km concepts seed` (an admin seed list) and `km concepts
reextract-check` (the M22 runbook threshold report) round out the cold-start story;
see `docs/runbooks/known-concepts.md`.

Two-phase handler (orchestrator core contract): `prepare` does ALL reads (a short-lived
connection, never the stage transaction) + the ONE batched `embed_texts` call for every
distinct unresolved-candidate surface; `commit` is DB writes only, inside the caller's
single stage transaction — advisory locks (Global constraint 8, sorted text order) →
mint entities/aliases/review-items/audit → upsert relations → enqueue `contradict` with
the doc's touched entity ids (SORTED — jobs dedupe on payload jsonb, M1); while the tension
producer is off (that enqueue refused, R-133-10) the same ids get their page regen queued
instead (OI-1138 L-4, `enqueue_regen_pages_when_producer_off`).

Resolution-flow scope note (Rev 2.1, not narrower than the plan intends but explicit
here): unlike Task 7's resolve stage, relate does NOT run LLM disambiguation — the plan
names only `block_candidates`/`decide` reuse for this task and creates no disambiguator
prompt file for relations. A `decide()` result of `needs_llm=True` (>=2 high-band
candidates) is left at its documented conservative fallback, `mint_provisional_review`
(see `km.claims.decide` docstring: "the action here is the conservative fallback...
should a caller ignore needs_llm") — split-over-merge (Global constraint 5) is preserved,
just via a provisional mint + review item instead of an LLM pick.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple
from uuid import UUID, uuid4

from sqlalchemy import text as sqltext

from km.claims import relation_check, staged_filters
from km.claims.blocking import Candidate, block_candidates, hard_id_guard, hard_id_match
from km.claims.decide import (
    BIND_ACTION,
    FORMAT_VARIANT_COALESCE_PATH,
    INDOC_CLAIM_SUBJECT_PATH,
    INDOC_OVER_GUARD_PATH,
    SECTION_LABEL_ACTION,
    VETO_PATHS,
    Decision,
    _finite,
    build_bind_audit_ref,
    build_mint_audit_ref,
    build_veto_audit_row,
    decide,
)
from km.claims.entity_dedup import (
    detect_embedding_collapse,
    entity_forms,
    existing_divert_mint,
    existing_provisional_mint,
    require_bindable,
    stamp_dedup_match,
)
from km.claims.entity_lint import clean_mint_surface, clean_surface, mint_twin_key
from km.claims.fa_key import fa_alias_columns
from km.claims.filing import (  # Package 3: the shared file-on-evidence fork (A-6)
    insert_unfiled_pair,
    should_file_entity_merge,
    unfiled_record,
)
from km.claims.hardid import harvest_binding_identifiers, harvest_identifiers
from km.claims.identity import canonical_scope
from km.claims.relation_quote import load_frames, stored_quote
from km.claims.review_refs import build_entity_merge_ref, entity_merge_impact
from km.claims.translit import bgn_pcgn, gost_779b, han_pinyin, has_cyrillic
from km.claims.translit_bind import (
    TRANSLIT_BIND_ACTION,
    TRANSLIT_BIND_DRYRUN_ACTION,
    probe_translit_bind,
    translit_bind_audit_row,
    translit_bind_dry_run,
    translit_bind_enabled,
    translit_decline_audit_row,
)
from km.common.config import cfg_value
from km.common.degradations.record import record as record_degradation
from km.common.lang import script_of_code
from km.graph.contract.chain import chain_payload, next_stage
from km.graph.contract.fragments import standing_predicate
from km.graph.contract.levers import GraphLevers, graph_levers
from km.graph.contract.replay import ReplaySource
from km.graph.contract.rows import Evidence, Touched
from km.graph.link.distinct import Fence
from km.graph.subjects import identity as _identity
from km.graph.subjects import mentions as _mentions
from km.graph.subjects import road as _road
from km.graph.subjects.hook import judge_after_relate, judged_list
from km.graph.subjects.listed import reconcile_document, reconcile_touched
from km.ingest.embed import vector_literal
from km.orchestrator.core import Job, NextJob, StageContext, StageResult
from km.orchestrator.registry import register

log = logging.getLogger(__name__)

#: km.relations.predicate — pinned enum (migration 0001 comment; schemas/extractor-
#: output.schema.json `relations[].predicate`). Anything else is rejected + counted,
#: never crashes the stage (extraction is model output, not trusted input).
VALID_PREDICATES = frozenset({"implements", "conforms_to", "instance_of", "uses", "part_of"})

#: M22: an unresolved OBJECT of one of these predicates seeds the concept registry.
CONCEPT_SEED_PREDICATES = frozenset({"implements", "conforms_to"})


def _json(obj: Any) -> str:
    return json.dumps(obj, default=str, ensure_ascii=False)


def resolver_version(cfg: dict) -> str:
    """`resolver-v1/thresholds-{h}` — h = sha256(canonical_scope([resolution] section))[:8].

    Recomputed from cfg on every read (never hardcoded), per Fixed interfaces. Task 7's
    resolve stage needs the byte-identical function; until that module lands this is a
    small, pure, independently-correct implementation of the pinned formula (NOT the
    block_candidates/decide machinery the plan says not to duplicate) — see report.
    """
    import hashlib

    section = cfg.get("resolution", {}) if isinstance(cfg, dict) else {}
    h = hashlib.sha256(canonical_scope(section).encode("utf-8")).hexdigest()[:8]
    return f"resolver-v1/thresholds-{h}"


# ---------------------------------------------------------------------------
# prepare()-phase data
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PendingRelation:
    chunk_id: UUID
    language: str
    predicate: str
    subj_surface: str
    obj_surface: str
    quote: str  # what the row stores (km.claims.relation_quote), never an input of a mint or a bind
    extraction_conf: float
    grounded: bool = (
        False  # the quote is the source's own text; counted in relate's log, stored nowhere
    )


@dataclass(frozen=True)
class MintSpec:
    entity_id: UUID
    canonical_name: str
    entity_class: str  # 'reference' | 'instance' (km.plane)
    entity_type: str
    identifiers: dict
    status: str  # 'active' | 'provisional'
    description_embedding: list[float] | None
    review_item: dict | None  # {"kind": ..., "ref": {...}, "impact": float} | None
    audit_action: str
    description: str = ""  # OI-110 C1: real description (use.context[:2000]) instead of a literal
    # '' — the empty-description mints starved the disambiguator AND made every re-encounter divert.
    #: OI-150: mint-audit provenance. The `relate.mint*` rows carried only {entity_id, surface};
    #: these answer "who minted me, in which document, on what evidence".
    decision_path: str = ""
    doc_id: UUID | None = None
    chunk_id: UUID | None = None
    #: OI-1154 D1 (session 146, R-146-49): where ``entity_type`` came from — ``concept_seed`` (addendum M22),
    #: ``payload`` (the document's staged entity list, :func:`staged_type_index`) or ``unknown`` (no typed record for
    #: the key). Counted in ``documents.meta.relate.mint_type``; never written to a column.
    type_source: str = ""
    #: Package 3 (session 39): the file-on-evidence fork's OTHER branch — set INSTEAD of
    #: ``review_item`` when the filing predicate drops this pair's ``entity_merge`` item. The
    #: provisional is minted either way; ``_mint_and_alias`` writes this to
    #: km.entity_merge_unfiled in the SAME transaction (or promotes it back to a review item if
    #: the embedding-collapse canary fires, MJ-1). Mutually exclusive with ``review_item``.
    unfiled_pair: dict | None = None
    #: K3 lane L2 ([graph].enabled on ONLY): 'holder' for a holder (1.2: no vector, no identifier, no alias row); None =
    #: no rule has read the row yet (every row of today's store).
    standing: str | None = None


@dataclass(frozen=True)
class SurfaceResolution:
    entity_id: UUID
    surface: str  # display form, verbatim source language
    language: str
    mint: MintSpec | None  # None => resolved to an existing entity
    #: session-16b hard-id arm trail ({"action", "ref"}) built in prepare, written in commit:
    #: 'resolver.hard_id_bind' / 'resolver.hard_id_declined'.
    audit_rows: tuple[dict, ...] = ()
    #: OI-1087: entity_merge items / unfiled pairs RE-POINTED onto this (surviving) mint by
    #: :func:`_coalesce_format_variant_mints` from a sibling spelling that stopped minting. Written
    #: in commit right after the mint's own item (OI-547: re-point, never drop).
    coalesced_review_items: tuple[dict, ...] = ()
    coalesced_unfiled: tuple[dict, ...] = ()
    #: OI-1154 D5a: the path a BIND took (one of :data:`RELATE_BOUND_PATHS`); "" for a mint (its decide path is
    #: ``mint.decision_path``). Counted in ``documents.meta.relate.bound``.
    bind_path: str = ""
    #: K3 lane L2 ([graph].enabled on ONLY, else None / False): the J-K key the alias row carries (CONTRACT-K3 3.8 THE
    #: ALIAS RULE) and whether the row is a holder (no alias row, H-2).
    name_key: str | None = None
    holder: bool = False


@dataclass
class RelatePrep:
    doc_id: UUID
    pending: list[PendingRelation] = field(default_factory=list)
    resolutions: dict[tuple[str, ...], SurfaceResolution] = field(default_factory=dict)
    invalid_predicate_count: int = 0
    relations_seen: int = 0
    #: OI-1154 D4a: payload relations whose two ends are ONE key (cleaned surface casefold, same chunk) — rejected
    #: before any use or pending relation is registered.
    self_loop_same_surface: int = 0
    #: OI-1154 D5a: ``len(only_chunks)`` of a partial run, None for a whole-document run.
    only_chunks_n: int | None = None
    #: OI-1154 D2 / D5a: the in-document arm's counters (``documents.meta.relate.indoc``); None when
    #: ``[relate].indoc_claim_subject_bind`` is off (no claims read, no counters).
    indoc: dict[str, Any] | None = None
    #: RV-CODE-OI1154 m3: a malformed ``[relate].indoc_claim_subject_bind`` read as false (OI-29: recorded in
    #: ``documents.meta.relate.indoc_bind_invalid``, beside the indoc block's ``over_guard_invalid``).
    indoc_bind_invalid: bool = False
    #: K3 lane L2: the graph's part of this document (:class:`RelateGraph`); None while [graph].enabled is off.
    graph: Any = None
    #: OI-1304 R-CITE: staged relations dropped because their quote lies inside a run of reference entries; None while
    #: [claims].reference_entry_drop is off (nothing read).
    reference_entry_dropped: int | None = None
    #: OI-1394: this run's staged relations by the check's answer, with those held; None unless the check holds
    relation_check: dict[str, int] | None = None
    #: OI-1301: the document's type split (km.graph.subjects.road); None while [graph].enabled is off.
    split: Any = None

    def end_key(self, chunk_id: UUID, surface: str, language: str) -> tuple[str, ...]:
        """The plan key of one relation end (a cleaned surface in its chunk): (surface casefold, language); with the
        graph on, a split name's part from the end's own chunk (OI-1301, km.graph.subjects.road THE TYPE SPLIT)."""
        if self.split is None:
            return (surface.casefold(), language)
        return self.split.key(chunk_id, surface, language)


#: OI-1154 D5a (session 146, R-146-49; DESIGN-OI1154-1155 r1 D5a): ``documents.meta.relate``, written by EVERY relate
#: commit in the stage transaction and REPLACED per run; counts only. Only code at or after this change writes the key
#: (the deploy marker of DEPLOY-OI1154 reads it).
RELATE_META_KEY = "relate"
RELATE_META_VERSION = 1
#: The bind paths ``documents.meta.relate.bound`` counts, every key always present.
RELATE_BOUND_PATHS: tuple[str, ...] = (
    "hard_id",
    "translit",
    "resolve",
    "provisional_dedup",
    "divert_dedup",
    FORMAT_VARIANT_COALESCE_PATH,
    INDOC_CLAIM_SUBJECT_PATH,
    INDOC_OVER_GUARD_PATH,
)


# ---------------------------------------------------------------------------
# OI-1154 D2 — the in-document claim-subject arm, AFTER decide (DESIGN-OI1154-1155 r1 D2; RV-OI1154D F1;
# RR-OI1154D n7, n9, n10). Governance: R-145-72 / R-131-17 — by default the arm overrides NO guard verdict; binding
# over a guard is the owner's (R-146-50 ruled it on for every language: [relate].indoc_bind_over_guard).
# ---------------------------------------------------------------------------

#: decide outcomes on which NO guard spoke (no verdict about identity): the arm binds E there.
INDOC_BAND_PATHS: frozenset[str] = frozenset({"mint", "middle_band", "two_high_llm"})
#: decide outcomes that ARE a guard's verdict (a refusal or a divert): held unless the override applies.
INDOC_GUARD_PATHS: frozenset[str] = frozenset(
    {"homonym_divert", "ann_uncorroborated", "section_label_divert", *VETO_PATHS}
)
#: :func:`indoc_arm`'s outcome for a guard verdict that stands (today's flow, counted ``guard_held``).
INDOC_GUARD_HELD = "guard_held"
#: Chunk-language labels that are not language codes but the chunker emits (km.ingest.chunk: no vote / a split).
INDOC_PSEUDO_LANGUAGES: frozenset[str] = frozenset({"und", "mixed"})


class IndocLevers(NamedTuple):
    bind: bool
    #: False | True | a sorted tuple of chunk-language codes (bind over a guard only in chunks of those languages).
    over_guard: bool | tuple[str, ...]
    #: True when a configured value was malformed and read as false (logged at ERROR; recorded in the meta block).
    over_guard_invalid: bool = False
    bind_invalid: bool = False


def parse_indoc_bind(raw: Any) -> tuple[bool, str | None]:
    """``[relate].indoc_claim_subject_bind``: ``(value, error)``. Absent (None) = False; a bool is itself; anything
    else is malformed and reads False (never True). PURE."""
    if raw is None:
        return False, None
    if isinstance(raw, bool):
        return raw, None
    return False, f"[relate].indoc_claim_subject_bind must be a bool, got {type(raw).__name__}"


def parse_indoc_over_guard(raw: Any) -> tuple[bool | tuple[str, ...], str | None]:
    """RR-OI1154D n7 (a): THE validator of ``[relate].indoc_bind_over_guard``. ``(value, error)``; ``error`` is None
    when the value is valid, and a malformed value reads as False (the guards hold; it can never bind over a guard).

    Absent (None) = False. A bool is itself (checked BEFORE the list: Python counts True as an int). A list holds
    strings only, each stripped and casefolded, each a chunk-language label the chunker emits: 'und', 'mixed', or a
    code with a known script (:func:`km.common.lang.script_of_code`, the chunker's own test of a real code); an empty
    list is False; a valid list is returned sorted and de-duplicated. Anything else is malformed. PURE.
    """
    if raw is None:
        return False, None
    if isinstance(raw, bool):
        return raw, None
    if isinstance(raw, list):
        codes: set[str] = set()
        for item in raw:
            if not isinstance(item, str):
                return False, (
                    f"[relate].indoc_bind_over_guard list items must be strings, got {type(item).__name__}"
                )
            code = item.strip().casefold()
            if code not in INDOC_PSEUDO_LANGUAGES and script_of_code(code) is None:
                return False, (
                    f"[relate].indoc_bind_over_guard: {item!r} is not a chunk-language code "
                    "('und', 'mixed' or a language code with a known script)"
                )
            codes.add(code)
        return (tuple(sorted(codes)) if codes else False), None
    return False, (
        f"[relate].indoc_bind_over_guard must be false, true or a list of chunk-language codes, got "
        f"{type(raw).__name__}"
    )


def indoc_lever_errors(cfg: dict) -> list[str]:
    """Every malformed in-document lever value of ``cfg`` (both keys). The config-tier gate's reading: a unit test
    runs it over the repo's km.toml, so a malformed value is refused before any restart (RR-OI1154D n7 (b))."""
    errors: list[str] = []
    for raw, parse in (
        (cfg_value(cfg, "relate.indoc_claim_subject_bind", None), parse_indoc_bind),
        (cfg_value(cfg, "relate.indoc_bind_over_guard", None), parse_indoc_over_guard),
    ):
        err = parse(raw)[1]
        if err is not None:
            errors.append(err)
    return errors


def indoc_levers(cfg: dict) -> IndocLevers:
    """The two km.toml-only levers as the stage runs them. NEVER raises (RR-OI1154D n7 (c)): a malformed value reads
    as False (bind off: today's flow; over-guard off: the guards hold) and is logged at ERROR; the meta block records
    ``over_guard_invalid``. Not under an admin-editable prefix: km.toml + a restart only (DEP.02)."""
    bind, bind_err = parse_indoc_bind(cfg_value(cfg, "relate.indoc_claim_subject_bind", None))
    over, over_err = parse_indoc_over_guard(cfg_value(cfg, "relate.indoc_bind_over_guard", None))
    for err in (bind_err, over_err):
        if err is not None:
            log.error("relate: %s — read as false", err)
    return IndocLevers(
        bind=bind,
        over_guard=over,
        over_guard_invalid=over_err is not None,
        bind_invalid=bind_err is not None,
    )


def over_guard_applies(over_guard: bool | tuple[str, ...], language: str) -> bool:
    """Whether the override binds over a guard in a chunk of ``language``: True everywhere, False nowhere, a tuple
    only in chunks whose language is listed (exact casefolded label: an 'und' / 'mixed' chunk only if listed)."""
    if isinstance(over_guard, bool):
        return over_guard
    return (language or "").casefold() in over_guard


def indoc_arm(decision_path: str, has_subject: bool, over_guard: bool) -> str | None:
    """OI-1154 D2c, THE arm, pure: what the in-document claim-subject rule does with decide's outcome.

    ``has_subject`` = the key is a claim subject of the same document bound to exactly ONE live entity E.
    -> :data:`~km.claims.decide.INDOC_CLAIM_SUBJECT_PATH` (bind E) on a BAND outcome (:data:`INDOC_BAND_PATHS`, a
       concept-seed object on 'mint' included); -> :data:`~km.claims.decide.INDOC_OVER_GUARD_PATH` (bind E) on a GUARD
       verdict (:data:`INDOC_GUARD_PATHS`) when ``over_guard``, else :data:`INDOC_GUARD_HELD` (today's flow);
    -> None: no subject, decide's accept ('resolve', never replaced), and ANY other path — llm_new, a future path —
       which takes today's flow with no bind (RR-OI1154D n10: an unlisted path fails closed).
    """
    if not has_subject:
        return None
    if decision_path in INDOC_BAND_PATHS:
        return INDOC_CLAIM_SUBJECT_PATH
    if decision_path in INDOC_GUARD_PATHS:
        return INDOC_OVER_GUARD_PATH if over_guard else INDOC_GUARD_HELD
    return None


def same_key_self_loop(subj_surface: str, obj_surface: str) -> bool:
    """OI-1154 D4a: one key at both ends of a staged relation (the two CLEANED surfaces equal after casefold; same
    chunk, so same language). The prepare loop's reject, and eval/tools/relate_census.py's replay of it. PURE."""
    return subj_surface.casefold() == obj_surface.casefold()


def indoc_subject_key(surface: str | None, language: str) -> tuple[str, str]:
    """The claim side's key: resolve's own ``_surface_key`` (``clean_mint_surface(surface).casefold()``, language).
    relate's use key is the same function of the relation surface (cleaned at the top of the mint path)."""
    return (clean_mint_surface(surface or "").casefold(), language)


def indoc_claim_subject_map(
    rows: Iterable[tuple[Any, Any, Any]],
) -> dict[tuple[str, ...], frozenset]:
    """``{(key, language): entity ids}`` over ``(entity_surface, language, entity_id)`` claim rows of ONE document
    (live entities only: the read joins them). E is the single entity of a key; a key with >= 2 is ambiguous. PURE."""
    out: dict[tuple[str, str], set] = {}
    for surface, language, entity_id in rows:
        out.setdefault(indoc_subject_key(surface, language), set()).add(entity_id)
    return {k: frozenset(v) for k, v in out.items()}


#: OI-1154 D2b: the one read of the arm (prepare, on the stage's read connection, before the embed call). claims_doc_idx.
_INDOC_CLAIM_SUBJECTS_SQL = sqltext(
    "SELECT c.entity_surface, c.language, c.entity_id FROM km.claims c"
    " JOIN km.entities e ON e.entity_id = c.entity_id AND e.status <> 'merged'"
    " WHERE c.doc_id = :doc GROUP BY 1, 2, 3"
)


def _indoc_block(levers: IndocLevers) -> dict[str, Any]:
    over = levers.over_guard
    return {
        "bind_enabled": True,
        "over_guard": list(over) if isinstance(over, tuple) else over,
        "over_guard_invalid": levers.over_guard_invalid,
        "agree": {},
        "disagree": {},
        "bound_replaced": {},
        "guard_held": {},
        "ambiguous": 0,
        "by_language": {},
    }


def _bump(counter: dict[str, Any], key: str, n: int = 1) -> None:
    counter[key] = counter.get(key, 0) + n


def _indoc_count(
    block: dict[str, Any], what: str, path: str, language: str, lang_what: str | None = None
) -> None:
    """One arm reading: ``block[what][path]`` and ``block["by_language"][language][lang_what or what]`` (the
    per-chunk-language reading of the e-Smoke's standing lines; counts only)."""
    _bump(block[what], path)
    _bump(block["by_language"].setdefault(language, {}), lang_what or what)


def _indoc_accept(
    block: dict[str, Any] | None, path: str, accepted: Any, subject: Any, language: str
) -> None:
    """D2c ACCEPT: an accept (hard id, translit, decide's resolve) is NEVER replaced; it is counted agree when it
    names E and disagree otherwise, by path (counted here because the hard-id and translit accepts return early)."""
    if block is None or subject is None:
        return
    _indoc_count(block, "agree" if str(accepted) == str(subject) else "disagree", path, language)


#: OI-1154 D5b (DESIGN-OI1154-1155 r1 D5b): the WARN class of a document whose staged relations relate rejected in
#: number (km.common.degradations.registry), and its ARMS, each a pair (min rejects, min basis points of
#: relations_seen) used TOGETHER; a document crossing ANY arm is alerted. rejects = invalid_predicate +
#: self_loop_same_surface + self_loop_same_entity. One arm, >= 5 AND >= 5.0 % (18 of 921 documents on the store of
#: 2026-12-06 would fire on self-loops alone): an alerting choice of the controller (REV.02), changeable by an ordinary
#: reviewed commit. WARN only, never a gate (OWN.04, REV.12); the per-document truth is documents.meta.relate.
RELATION_REJECTS_CLASS = "claims.relation_rejects"
RELATION_REJECTS_ARMS: tuple[tuple[int, int], ...] = ((5, 500),)


def relation_rejects_alert(record: Mapping[str, Any]) -> dict | None:
    """OI-1154 D5b: the ``claims.relation_rejects`` row's detail when the run's ``documents.meta.relate`` record
    crosses ANY arm of :data:`RELATION_REJECTS_ARMS` (rejects >= the arm's count AND >= its basis points of
    relations_seen, compared in integers), else None. PURE; counts only."""
    invalid = int(record.get("invalid_predicate", 0) or 0)
    same_surface = int(record.get("self_loop_same_surface", 0) or 0)
    same_entity = int(record.get("self_loop_same_entity", 0) or 0)
    seen = int(record.get("relations_seen", 0) or 0)
    rejects = invalid + same_surface + same_entity
    if seen <= 0:
        return None
    fired = [
        [n, bp] for n, bp in RELATION_REJECTS_ARMS if rejects >= n and rejects * 10_000 >= bp * seen
    ]
    if not fired:
        return None
    return {
        "invalid_predicate": invalid,
        "self_loop_same_surface": same_surface,
        "self_loop_same_entity": same_entity,
        "relations_seen": seen,
        "rate_bp": (rejects * 10_000) // seen,
        "arms_fired": fired,
    }


# ---------------------------------------------------------------------------
# per-surface use accumulator (prepare-internal)
# ---------------------------------------------------------------------------


@dataclass
class _SurfaceUse:
    surface: str  # first-seen display spelling
    language: str
    context: str  # first-seen quote — block_candidates context + review evidence
    chunk_id: UUID  # first-seen chunk — review item evidence
    entity_class_guess: str = "instance"  # extractor's staged entities[] guess
    is_concept_seed_obj: bool = False  # ever the OBJECT of implements|conforms_to
    max_extraction_conf: float = 0.0
    embedding: list[float] | None = None
    #: OI-1154 D1: the first TYPED staged record's type_guess for this key in the whole document
    #: (:func:`staged_type_index`); "" when the document's lists hold none.
    type_guess: str = ""


class _ChunkMeta(NamedTuple):
    language: str
    seq: int


def _only_chunks(rows: list[tuple[UUID, dict]], only_chunks) -> list[tuple[UUID, dict]]:
    if not only_chunks:
        return rows
    wanted = {str(c) for c in only_chunks}
    return [(cid, payload) for cid, payload in rows if str(cid) in wanted]


def _load_doc_extractions(conn, doc_id: UUID, only_chunks) -> list[tuple[UUID, dict]]:
    rows = conn.execute(
        sqltext("SELECT chunk_id, payload FROM km.chunk_extractions WHERE doc_id = :doc"),
        {"doc": doc_id},
    ).all()
    return _only_chunks([(r.chunk_id, r.payload) for r in rows], only_chunks)


def _load_chunk_languages(conn, chunk_ids: list[UUID]) -> dict[UUID, _ChunkMeta]:
    """Each chunk's language and, since OI-1154 D1a, its seq (the order of the document-wide type index)."""
    if not chunk_ids:
        return {}
    rows = conn.execute(
        sqltext("SELECT chunk_id, language, seq FROM km.chunks WHERE chunk_id = ANY(:ids)"),
        {"ids": chunk_ids},
    ).all()
    return {r.chunk_id: _ChunkMeta(r.language, r.seq) for r in rows}


def staged_type_index(
    rows: Iterable[tuple[Any, dict]], seq_by_chunk: Mapping[Any, int]
) -> dict[str, str]:
    """OI-1154 D1 (session 146, R-146-49; DESIGN-OI1154-1155 r1 D1b): ``{key: type_guess}`` over EVERY staged
    extraction row of a document, so a relate mint keeps the type the model gave instead of the literal 'unknown'.

    ``key`` is ``clean_mint_surface(surface).casefold()`` (resolve's staged-entity key). Rows are read in (chunk seq,
    chunk id) order (a chunk with no seq last) and, inside a payload, in ``entities[]`` order; the value is the FIRST
    record whose ``type_guess`` is a string that is non-empty after strip and is not 'unknown' (casefold), stored as the
    record has it — exactly the string resolve stores (``resolve._entity_type_for``). The caller passes every row of
    the document, also the rows outside ``only_chunks``: a partial run types from the whole stored list. PURE.
    """

    def _order(row: tuple[Any, dict]) -> tuple[bool, int, str]:
        seq = seq_by_chunk.get(row[0])
        return (seq is None, seq if seq is not None else 0, str(row[0]))

    index: dict[str, str] = {}
    for _chunk_id, payload in sorted(rows, key=_order):
        for e in (payload or {}).get("entities", []) or []:
            key = clean_mint_surface(e.get("surface") or "").casefold()
            if key in index:
                continue
            tg = e.get("type_guess")
            if isinstance(tg, str) and tg.strip() and tg.strip().casefold() != "unknown":
                index[key] = tg
    return index


def _build_resolution(
    use: _SurfaceUse,
    candidates: list[Candidate],
    hard_id_entity: UUID | None,
    doc_id: UUID,
    cfg: dict,
    *,
    decision: Decision | None = None,
    left_claim_count: int = 0,
    prior_provisional: UUID | None = None,
    prior_divert: UUID | None = None,
    resolver_version: str = "",
    audit_rows: tuple[dict, ...] = (),
    target_name: str | None = None,
    dedup_match: list[str] | None = None,
    indoc_subject: UUID | None = None,
    indoc_over_guard: bool = False,
) -> SurfaceResolution:
    """``indoc_subject`` / ``indoc_over_guard`` (OI-1154 D2): E, the one live entity the document's claims bind this
    key to (None: no in-document claim subject, or an ambiguous one), and whether the override binds over a guard in
    this use's chunk language. Defaults = today's flow."""

    def _bind_row(entity_id, decision_path: str) -> dict:
        """OI-151: the `resolver.bind` row for a no-review bind on the relate plane. Built in
        prepare, written in commit's single transaction with the rest of the stage.

        A6 / OI-170: ``target_name`` is stamped only when the bound entity IS the one whose
        forms the caller already fetched for the pre-accept hook (candidates[0]) — no new read.
        A dedup path binds a prior provisional nobody named, so it writes null and the census
        falls back to the live ``km.entities`` join, which is today's behaviour.
        """
        named = (
            target_name
            if candidates
            and entity_id is not None
            and str(candidates[0].entity_id) == str(entity_id)
            else None
        )
        return {
            "action": BIND_ACTION,
            "ref": build_bind_audit_ref(
                producer="relate",
                entity_id=entity_id,
                surface=use.surface,
                language=use.language,
                decision_path=decision_path,
                candidates=candidates,
                cfg=cfg,
                doc_id=doc_id,
                chunk_id=use.chunk_id,
                resolver_version=resolver_version,
                target_name=named,
            ),
        }

    if hard_id_entity is not None:
        # Path A audits itself (`resolver.hard_id_bind`, D-IMPL-114) — no second row.
        return SurfaceResolution(
            entity_id=hard_id_entity,
            surface=use.surface,
            language=use.language,
            mint=None,
            audit_rows=audit_rows,
            bind_path="hard_id",
        )

    if decision is None:  # ad-hoc callers still get the pure decide-only behaviour
        decision = decide(candidates, cfg, surface=use.surface)
    if decision.path in VETO_PATHS:
        # OI-170: relate produced 11,550 of the 16,334 `resolve`-path binds and 34 of the
        # census's 40 designator collisions, on an arm no veto could reach until now.
        audit_rows = (
            *audit_rows,
            build_veto_audit_row(
                decision,
                producer="relate",
                entity_id=candidates[0].entity_id if candidates else None,
                surface=use.surface,
                language=use.language,
                candidates=candidates,
                cfg=cfg,
                doc_id=doc_id,
                chunk_id=use.chunk_id,
                resolver_version=resolver_version,
            ),
        )
    if decision.path == "section_label_divert":
        # T7 condition 2(ii). relate runs the same blocking/decide machinery, so it can accrete
        # section labels the same way resolve did — audit the DECLINE with the same vocabulary.
        audit_rows = (
            *audit_rows,
            {
                "action": SECTION_LABEL_ACTION,
                "ref": build_bind_audit_ref(
                    producer="relate",
                    entity_id=candidates[0].entity_id if candidates else None,
                    surface=use.surface,
                    language=use.language,
                    decision_path=decision.path,
                    candidates=candidates,
                    cfg=cfg,
                    doc_id=doc_id,
                    chunk_id=use.chunk_id,
                    resolver_version=resolver_version,
                    veto_reason=decision.veto_reason,
                ),
            },
        )
    if decision.action == "resolve":
        assert decision.entity_id is not None
        return SurfaceResolution(
            entity_id=decision.entity_id,
            surface=use.surface,
            language=use.language,
            mint=None,
            audit_rows=(*audit_rows, _bind_row(decision.entity_id, decision.path)),
            bind_path="resolve",
        )

    # OI-1154 D2c: the in-document claim-subject arm — AFTER the veto / section-label rows are appended and decide's
    # accept has returned (an accept is never replaced), BEFORE the two dedup branches (a band outcome's
    # prior-provisional dedup yields to E). A held guard verdict and any unlisted path fall through to today's flow.
    # Both paths are passed as the decide constants themselves, in two explicit calls, so the census's source parse
    # (false_merge_census.bind_paths_in_source) sees them (RR-OI1154D n9 (ii)).
    outcome = indoc_arm(decision.path, indoc_subject is not None, indoc_over_guard)
    if indoc_subject is not None and outcome in (INDOC_CLAIM_SUBJECT_PATH, INDOC_OVER_GUARD_PATH):
        if outcome == INDOC_CLAIM_SUBJECT_PATH:
            row = _bind_row(indoc_subject, INDOC_CLAIM_SUBJECT_PATH)
        else:
            row = _bind_row(indoc_subject, INDOC_OVER_GUARD_PATH)
        # the class is enumerable per replaced path for K2; alias_created / bound_relation_ids are stamped in commit
        row["ref"]["indoc_replaced_path"] = decision.path
        return SurfaceResolution(
            entity_id=indoc_subject,
            surface=use.surface,
            language=use.language,
            mint=None,
            audit_rows=(*audit_rows, row),
            bind_path=outcome,
        )

    # OI-110 dedup — reuse a prior mint instead of minting a duplicate (parity with resolve.py).
    # C3: a homonym divert reuses a PRIOR divert's provisional (caps the family at 2); everything
    # else reuses a prior AC-5 provisional for the exact surface+language.
    if decision.homonym_divert and prior_divert is not None:
        return SurfaceResolution(
            entity_id=prior_divert,
            surface=use.surface,
            language=use.language,
            mint=None,
            audit_rows=(
                *audit_rows,
                stamp_dedup_match(_bind_row(prior_divert, "divert_dedup"), dedup_match or []),
            ),
            bind_path="divert_dedup",
        )
    if not decision.homonym_divert and prior_provisional is not None:
        return SurfaceResolution(
            entity_id=prior_provisional,
            surface=use.surface,
            language=use.language,
            mint=None,
            audit_rows=(
                *audit_rows,
                stamp_dedup_match(
                    _bind_row(prior_provisional, "provisional_dedup"), dedup_match or []
                ),
            ),
            bind_path="provisional_dedup",
        )

    eid = uuid4()
    identifiers = harvest_identifiers(use.surface, use.context)
    provisional_conf_max = float(cfg_value(cfg, "resolution.provisional_conf_max"))

    # Plane / type. M22: an unresolved OBJECT of implements|conforms_to seeds the concept
    # registry as a reference-plane concept; otherwise the plane follows the extractor's
    # entity_class guess. OI-1154 D1c: the type is the document's first typed staged record for
    # the key (staged_type_index), 'unknown' only when its lists hold none (was always 'unknown').
    if use.is_concept_seed_obj:
        entity_class, entity_type, type_source = "reference", "concept", "concept_seed"
    else:
        entity_class = "reference" if use.entity_class_guess == "concept" else "instance"
        entity_type = use.type_guess or "unknown"
        type_source = "payload" if use.type_guess else "unknown"

    review_item: dict | None = None
    unfiled_pair: dict | None = None  # Package 3: mutually exclusive with `review_item`
    if decision.action == "mint":
        # No / rejected candidates.
        if use.is_concept_seed_obj and not decision.force_provisional:
            # M22 concept seed — mint silently (registry warm-up, not a user-facing
            # ambiguity): a PROVISIONAL reference-plane entity, no review item. A T7-2(ii)
            # section label does NOT take this silent path: the guard's whole point is that the
            # divert is visible.
            status = "provisional"
            audit_action = "concepts.seed"
        else:
            # Low-confidence mints go PROVISIONAL + an entity_provisional review item (M5,
            # cfg comment "mint provisional (not active) below this extraction_conf");
            # confident mints are active with no review — mirrors resolve.py (T8-DA-1).
            # T7-2(ii): force_provisional overrides the confidence read — a document-structure
            # label is never born active, however confidently the extractor asserted it.
            low_conf = use.max_extraction_conf < provisional_conf_max or decision.force_provisional
            status = "provisional" if low_conf else "active"
            audit_action = "relate.mint_provisional" if low_conf else "relate.mint"
            if low_conf:
                review_item = {
                    "kind": "entity_provisional",
                    "ref": {
                        "entity_id": str(eid),
                        "surface": use.surface,
                        "language": use.language,
                        "doc_id": str(doc_id),
                        "chunk_id": str(use.chunk_id),
                        "claim_id": None,
                        "score": None,
                        "candidates": [
                            # _finite: an unfiltered cosine reaching Candidate.score must not
                            # be able to abort the stage on the jsonb INSERT (OI-159 class).
                            {"entity_id": str(c.entity_id), "score": _finite(c.score)}
                            for c in candidates
                        ],
                    },
                    "impact": 0,  # OI-110: entity_provisional items have no left-side to weigh.
                }
    else:  # mint_provisional_review — middle band OR >=2 high-band (needs_llm) candidates.
        # NEVER auto-merge (Global constraint 5): mint a PROVISIONAL entity + an entity_merge
        # review item against the top candidate. A concept-seed object here still mints
        # reference-plane, but the pinned entity_merge review flow is NOT dropped (T8-DA-2).
        status = "provisional"
        top = candidates[0]
        # OI-110 Part A: producer='relate' (was mislabelled 'resolver' — 787/873 of the live
        # queue) + the full decide()-input set, one shared shape with resolve.py. impact = the
        # left entity's claim_count so ORDER BY impact DESC actually ranks the queue.
        ref = build_entity_merge_ref(
            producer="relate",
            left=top,
            right_entity_id=eid,
            surface=use.surface,
            language=use.language,
            decision=decision,
            candidates=candidates,
            cfg=cfg,
            doc_id=doc_id,
            chunk_id=use.chunk_id,
            resolver_version=resolver_version,
            evidence=use.context,
        )
        impact = entity_merge_impact(left_claim_count)
        # Package 3 (session 39): file on EVIDENCE — the relate half of the fork, using the SAME
        # shared predicate as resolve so the two producers cannot drift (A-6). Flag off => file,
        # byte-identical to the pre-P3 path. The provisional is minted either way.
        verdict = should_file_entity_merge(decision, top, left_claim_count, cfg)
        if verdict.file:
            review_item = {"kind": "entity_merge", "ref": ref, "impact": impact}
        else:
            unfiled_pair = unfiled_record(
                producer="relate",
                ref=ref,
                impact=impact,
                predicate=verdict.predicate,
                decision_path=decision.path,
            )
        audit_action = "relate.mint_provisional"

    mint = MintSpec(
        entity_id=eid,
        canonical_name=use.surface,
        entity_class=entity_class,
        entity_type=entity_type,
        identifiers=identifiers,
        status=status,
        description_embedding=use.embedding,
        review_item=review_item,
        unfiled_pair=unfiled_pair,
        audit_action=audit_action,
        # OI-110 C1: real description, never a literal ''. Cleaned (session 44, D-IMPL-197).
        description=clean_surface(use.context)[:2000],
        decision_path=decision.path,
        doc_id=doc_id,
        chunk_id=use.chunk_id,
        type_source=type_source,
    )
    return SurfaceResolution(
        entity_id=eid,
        surface=use.surface,
        language=use.language,
        mint=mint,
        audit_rows=audit_rows,
    )


def prepare_relate(
    conn,
    llm,
    cfg: dict,
    doc_id: UUID,
    only_chunks,
    *,
    release_read_txn: Callable[[], None] | None = None,
    replay: ReplaySource | None = None,
) -> RelatePrep:
    """All reads + the batched embed call. `conn` is a short-lived connection (never the
    stage transaction) — see `RelateHandler.prepare`.

    K3 lane L2: with [graph].enabled on, a relation end joins by code only through the document's own row, the
    hard-identifier bind and the key join (km.graph.subjects.identity); ``replay`` = REPLAY MODE (DESIGN-KG 1.11 step (4):
    vectors and guard outcomes from the log, no embed call). Off: today's routine, unchanged.

    ``release_read_txn`` (OI-239 residual / D-IMPL-205): ends the read transaction the OWNER
    of ``conn`` opened, immediately before the one model call on this path. See the comment
    at the call site.
    """
    # OI-1154 D1b: EVERY staged row of the document is read (the type index spans the rows outside
    # `only_chunks` too); the relations loop below still walks only the selected rows, in the order
    # the read returned them (unchanged: it decides which quote becomes a mint's description).
    all_extractions = _load_doc_extractions(conn, doc_id, None)
    checked = relation_check.relate_counts(_only_chunks(all_extractions, only_chunks), cfg)
    all_extractions, rc_dropped = staged_filters.relate_view(
        conn, cfg, doc_id=doc_id, staged=all_extractions, only_chunks=only_chunks
    )
    chunk_meta = _load_chunk_languages(conn, [cid for cid, _ in all_extractions])
    type_index = staged_type_index(
        all_extractions, {cid: meta.seq for cid, meta in chunk_meta.items()}
    )
    extractions = _only_chunks(all_extractions, only_chunks)
    # OI-1154 D2a: the two km.toml-only levers; never raises (a malformed value reads false, ERROR logged).
    levers = indoc_levers(cfg)

    # K3 lane L2: [graph].enabled (strict lever view). On: the graph's relate; off: today's routine below, unchanged.
    graph = _graph_on(cfg)
    prep = RelatePrep(
        doc_id=doc_id,
        only_chunks_n=len(only_chunks) if only_chunks else None,
        indoc_bind_invalid=levers.bind_invalid,
        # OI-1301: a name the document types as a person and as a text is planned by part, from EVERY staged row of
        # the document in chunk order (a partial run splits as the whole document does)
        split=(
            _road.type_split(
                sorted(
                    all_extractions,
                    key=lambda r: (
                        chunk_meta[r[0]].seq if r[0] in chunk_meta else 1 << 30,
                        str(r[0]),
                    ),
                )
            )
            if graph is not None
            else None
        ),
        reference_entry_dropped=rc_dropped,
        relation_check=checked,
    )
    surface_uses: dict[tuple[str, ...], _SurfaceUse] = {}
    # D-IMPL-431: the chunks the stored quotes are grounded in
    frames = load_frames(conn, [cid for cid, payload in extractions if payload.get("relations")])

    for chunk_id, payload in extractions:
        meta = chunk_meta.get(chunk_id)
        language = meta.language if meta is not None else "und"
        # Keys are CLEANED (session 44 / D-IMPL-197 (a)(1)) to match the cleaned relation
        # surfaces looked up below — otherwise the class hint silently degrades to "instance"
        # for every surface the extractor emitted with stray whitespace.
        entity_class_by_surface = {
            clean_mint_surface(e["surface"] or "").casefold(): e.get("entity_class", "instance")
            for e in payload.get("entities", []) or []
        }
        for raw in payload.get("relations", []) or []:
            prep.relations_seen += 1
            predicate = raw["predicate"]
            if predicate not in VALID_PREDICATES:
                prep.invalid_predicate_count += 1
                # OI-1188 G2 (REVIEW-PRIV m-4): a model-emitted predicate by its LENGTH only (a short string; the
                # journal is outside every personal store)
                log.warning(
                    "relate: doc %s chunk %s — unknown predicate (%d chars), skipped",
                    doc_id,
                    chunk_id,
                    len(predicate) if isinstance(predicate, str) else -1,
                )
                continue
            # session 44 / D-IMPL-197 (a)(1): whitespace hygiene ONCE, at the top of the
            # relate mint path (amendment S4). Everything downstream — the surface_uses key,
            # the PendingRelation lookup key (:1019-1020), the canonical name, the alias row
            # and every review/audit ref — inherits the cleaned spelling, so a truncated
            # extractor surface can never fork an entity or reach canonical_name (cert-1 FM #4).
            subj_surface = clean_mint_surface(raw["subj_surface"])
            obj_surface = clean_mint_surface(raw["obj_surface"])
            # OI-1154 D4a: one key at both ends (same chunk, so same language) is a relation from a
            # thing to itself. Rejected and counted BEFORE a pending relation or a use is registered,
            # so a surface seen only in self-loops makes no row (relations_seen still counts it).
            if same_key_self_loop(subj_surface, obj_surface):
                prep.self_loop_same_surface += 1
                continue
            quote = raw["quote"]
            row_quote, grounded = stored_quote(frames.get(str(chunk_id)), quote)
            conf = float(raw["extraction_conf"])
            prep.pending.append(
                PendingRelation(
                    chunk_id=chunk_id,
                    language=language,
                    predicate=predicate,
                    subj_surface=subj_surface,
                    obj_surface=obj_surface,
                    # D-IMPL-431: the ROW stores the source's own text; the uses below keep the staged quote
                    # (the mint's description, the embed input, the review evidence)
                    quote=row_quote,
                    extraction_conf=conf,
                    grounded=grounded,
                )
            )
            for surface, is_obj in ((subj_surface, False), (obj_surface, True)):
                key = prep.end_key(chunk_id, surface, language)
                use = surface_uses.get(key)
                if use is None:
                    use = _SurfaceUse(
                        surface=surface,
                        language=language,
                        context=quote,
                        chunk_id=chunk_id,
                        entity_class_guess=_part_class(prep.split, key)
                        if len(key) > 2
                        else entity_class_by_surface.get(surface.casefold(), "instance"),
                        type_guess=_part_type(prep.split, key)
                        if len(key) > 2
                        else type_index.get(surface.casefold(), ""),
                    )
                    surface_uses[key] = use
                use.max_extraction_conf = max(use.max_extraction_conf, conf)
                if is_obj and predicate in CONCEPT_SEED_PREDICATES:
                    use.is_concept_seed_obj = True

    if graph is not None:
        _graph_prepare(
            conn,
            llm,
            cfg,
            graph,
            prep,
            surface_uses,
            all_extractions=all_extractions,
            extractions=extractions,
            chunk_meta=chunk_meta,
            release_read_txn=release_read_txn,
            replay=replay,
        )
        return prep
    if replay is not None:
        raise ValueError("relate: replay mode is the graph's rebuild ([graph].enabled on)")

    # OI-1154 D2b: the arm's ONE read — with the other reads, before the embed call releases the read transaction.
    # Bind lever off: no read, no counters (today's flow).
    indoc_map: dict[tuple[str, ...], frozenset] | None = None
    if levers.bind:
        prep.indoc = _indoc_block(levers)
        if surface_uses:
            indoc_map = indoc_claim_subject_map(
                (r.entity_surface, r.language, r.entity_id)
                for r in conn.execute(_INDOC_CLAIM_SUBJECTS_SQL, {"doc": doc_id}).all()
            )

    keys = sorted(surface_uses)  # deterministic order for the batched embed call
    if keys:
        # OI-239 residual (the D-IMPL-205 class): every read above ran inside the transaction
        # SQLAlchemy autobegan on `conn`, and `embed_texts` is a GATEWAY call — under queueing
        # it can idle that transaction past Postgres' idle_in_transaction_session_timeout
        # (10 min, deploy/postgres/km.conf:123), which terminates the backend; the failure then
        # surfaces on the first read below (block_candidates) or at the owner's
        # `with get_engine().connect()` exit. This is the ONLY model call in prepare_relate —
        # `block_candidates` is handed the precomputed vector and never embeds — so one release
        # covers the path; the reads below simply autobegin a fresh transaction.
        # The OWNER of the connection (RelateHandler.prepare) supplies the hook; direct callers
        # and the fixture-transaction harness supply none and are never touched.
        if release_read_txn is not None:
            release_read_txn()
        vectors = llm.embed_texts(
            [f"{surface_uses[k].surface} — {surface_uses[k].context}" for k in keys]
        )
        for k, v in zip(keys, vectors, strict=True):
            surface_uses[k].embedding = v

    rv = resolver_version(cfg)
    for k in keys:
        use = surface_uses[k]
        # OI-1154 D2b: E = the single live entity the document's claims bind this exact key (cleaned surface casefold +
        # chunk language) to. A key with >= 2 entities: the arm is silent, counted. Not in the map: nothing changes.
        indoc_subject: UUID | None = None
        if indoc_map is not None and prep.indoc is not None:
            subjects = indoc_map.get(k, frozenset())
            if len(subjects) == 1:
                (indoc_subject,) = subjects
            elif len(subjects) >= 2:
                prep.indoc["ambiguous"] += 1
        # the hard-identifier arm: both names one standard's number and nothing else (OI-1399), shared with
        # resolve.py via blocking so the two can never drift. The mint-time harvest below
        # (_build_resolution) is unchanged: it is metadata.
        binding_ids = harvest_binding_identifiers(use.surface)
        declined: list[dict] = []
        match = hard_id_match(conn, use.surface, declined=declined)
        hard_id_entity, hard_audit = hard_id_guard(
            conn, surface=use.surface, match=match, declined=declined
        )
        candidates: list[Candidate] = []
        decision: Decision | None = None
        # A6 / OI-170: candidates[0]'s forms, fetched below for the pre-accept hook and reused
        # as the census's `target_name`. Initialised HERE because the hard-id branch skips the
        # blocking read entirely.
        top_names: list[str] = []
        left_claim_count = 0
        prior_provisional: UUID | None = None
        prior_divert: UUID | None = None
        dedup_match: list[str] = []  # OI-1087: which match the dedup lookup took
        # 2a — cross-script EXACT-equality auto-bind (session-39 Package 2 lever 2a). Same
        # placement as resolve.py (after the hard-id arm, before blocking) and the same shared
        # module, so the two producers cannot fork. Dry-run AUDITS the would-bind and changes
        # nothing; flag-off does zero reads.
        translit_entity: UUID | None = None
        if hard_id_entity is None and translit_bind_enabled(cfg):
            tb = probe_translit_bind(
                conn,
                cfg,
                surface=use.surface,
                language=use.language,
                identifiers=binding_ids,
            )
            dry = translit_bind_dry_run(cfg)
            if tb.entity_id is not None:
                hard_audit.append(
                    translit_bind_audit_row(
                        tb,
                        producer="relate",
                        surface=use.surface,
                        language=use.language,
                        dry_run=dry,
                        doc_id=doc_id,
                        chunk_id=use.chunk_id,
                        resolver_version=rv,
                    )
                )
                if not dry:
                    translit_entity = tb.entity_id
            elif tb.decline_reason is not None:
                hard_audit.append(
                    translit_decline_audit_row(
                        tb,
                        producer="relate",
                        surface=use.surface,
                        language=use.language,
                        doc_id=doc_id,
                        chunk_id=use.chunk_id,
                        resolver_version=rv,
                    )
                )
        if translit_entity is not None:
            _indoc_accept(prep.indoc, "translit", translit_entity, indoc_subject, use.language)
            prep.resolutions[k] = SurfaceResolution(
                entity_id=translit_entity,
                surface=use.surface,
                language=use.language,
                mint=None,
                audit_rows=tuple(hard_audit),
                bind_path="translit",
            )
            continue
        if hard_id_entity is None:
            candidates = block_candidates(
                conn,
                cfg,
                llm,
                surface=use.surface,
                context=use.context,
                language=use.language,
                embedding=use.embedding,
            )
            # OI-110: decision + the conn-dependent lookups happen HERE (keeping _build_resolution
            # pure). AC-5 / divert dedup mirror resolve.py so relate stops minting duplicates.
            # OI-170: candidates[0] is the only entity the single-accept branch can bind, so its
            # forms + identifiers are the whole veto input.
            top_names, top_identifiers = (
                entity_forms(conn, candidates[0].entity_id) if candidates else ([], {})
            )
            decision = decide(
                candidates,
                cfg,
                surface=use.surface,
                candidate_names=top_names,
                candidate_identifiers=top_identifiers,
            )
            if decision.action in ("mint", "mint_provisional_review"):
                if decision.homonym_divert:
                    # Invariant (OI-151): relate calls plain `decide()`, never `decide_with_llm`
                    # (no disambiguator on this plane — see the module docstring), so the
                    # `llm_accept_veto` path and its `divert_left_entity_id` are unreachable here.
                    # Every divert relate can see is a genuine OI-17 homonym divert, whose refused
                    # entity IS candidates[0]. If relate ever grows an LLM arm, this key must
                    # follow resolve.py and use `decision.divert_left_entity_id or candidates[0]`.
                    prior_divert = existing_divert_mint(
                        conn,
                        use.surface,
                        use.language,
                        candidates[0].entity_id,
                        match=dedup_match,
                    )
                else:
                    prior_provisional = existing_provisional_mint(
                        conn, use.surface, use.language, match=dedup_match
                    )
            if candidates:
                left_claim_count = _left_claim_count(conn, candidates[0].entity_id)
        if hard_id_entity is not None:
            _indoc_accept(prep.indoc, "hard_id", hard_id_entity, indoc_subject, use.language)
        elif decision is not None and decision.action == "resolve":
            _indoc_accept(prep.indoc, "resolve", decision.entity_id, indoc_subject, use.language)
        over_guard = over_guard_applies(levers.over_guard, use.language)
        prep.resolutions[k] = _build_resolution(
            use,
            candidates,
            hard_id_entity,
            doc_id,
            cfg,
            decision=decision,
            left_claim_count=left_claim_count,
            prior_provisional=prior_provisional,
            prior_divert=prior_divert,
            resolver_version=rv,
            audit_rows=tuple(hard_audit),
            target_name=(top_names[0] if top_names else None),
            dedup_match=dedup_match,
            indoc_subject=indoc_subject,
            indoc_over_guard=over_guard,
        )
        if (
            prep.indoc is not None
            and indoc_subject is not None
            and hard_id_entity is None
            and decision is not None
        ):
            outcome = indoc_arm(decision.path, True, over_guard)
            if outcome == INDOC_GUARD_HELD:
                _indoc_count(prep.indoc, "guard_held", decision.path, use.language)
            elif outcome is not None:
                _indoc_count(
                    prep.indoc,
                    "bound_replaced",
                    decision.path,
                    use.language,
                    "bound" if outcome == INDOC_CLAIM_SUBJECT_PATH else "bound_over_guard",
                )

    _coalesce_format_variant_mints(prep, cfg=cfg, resolver_version=rv)
    return prep


def _merge_left(record: dict | None) -> str | None:
    if record is None:
        return None
    left = (record.get("ref") or {}).get("left_entity_id")
    return None if left is None else str(left)


def _coalesce_format_variant_mints(prep: RelatePrep, *, cfg, resolver_version: str) -> None:
    """OI-1087 (session 143): relate's half of the format-variant coalesce (resolve's is
    ``resolve._coalesce_cross_language_mints``). Two would-be MINTS of one document whose surfaces
    are one name written two ways (:func:`km.claims.entity_lint.mint_twin_key` equal, same
    language) became two entities; now the sorted-first key survives and mints, and every sibling
    stops minting and BINDS to it (``decision_path='format_variant_coalesce'``), keeping its own
    verbatim alias row and its relations.

    Only mints are grouped: a resolution that bound an existing entity is never touched (the
    decision there is blocking's and decide's, invariant 4). A sibling's ``entity_merge`` item or
    unfiled pair is RE-POINTED at the survivor (``coalesce_repointed_from`` = the abandoned uuid)
    unless the survivor already carries one for the same left entity (``deduped``) -- the OI-547
    rule, so no queue row or ledger row names a never-minted entity. A sibling's
    ``entity_provisional`` item names only the abandoned uuid and is dropped
    (``provisional_item_dropped``; the survivor carries its own status and item).
    """
    groups: dict[tuple[str, str], list[tuple[str, ...]]] = {}
    for key, res in prep.resolutions.items():
        if res.mint is not None:
            groups.setdefault((mint_twin_key(res.surface), res.language), []).append(key)
    for keys in groups.values():
        if len(keys) < 2:
            continue
        keys.sort()
        survivor = prep.resolutions[keys[0]]
        sm = survivor.mint
        assert sm is not None
        lefts = {
            left
            for left in (_merge_left(sm.review_item), _merge_left(sm.unfiled_pair))
            if left is not None
        }
        carried: list[dict] = []
        carried_unfiled: list[dict] = []
        for k in keys[1:]:
            res = prep.resolutions[k]
            m = res.mint
            assert m is not None
            stamp: dict[str, Any] = {
                "coalesced_from_path": m.decision_path,
                "coalesce_item": "none",
                "coalesce_left_entity_id": None,
                "coalesce_source_chunk_id": str(m.chunk_id) if m.chunk_id is not None else None,
            }
            merge_item = (
                m.review_item
                if m.review_item is not None and m.review_item.get("kind") == "entity_merge"
                else None
            )
            record = merge_item or m.unfiled_pair
            if record is not None:
                left = _merge_left(record)
                stamp["coalesce_left_entity_id"] = left
                if left is not None and left in lefts:
                    stamp["coalesce_item"] = "deduped"
                else:
                    new_ref = {
                        **record["ref"],
                        "right_entity_id": str(survivor.entity_id),
                        "coalesce_repointed_from": str(m.entity_id),
                    }
                    if left is not None:
                        lefts.add(left)
                    if merge_item is not None:
                        carried.append({**merge_item, "ref": new_ref})
                        stamp["coalesce_item"] = "filed"
                    else:
                        carried_unfiled.append({**record, "ref": new_ref})
                        stamp["coalesce_item"] = "unfiled"
            elif m.review_item is not None:
                stamp["coalesce_item"] = "provisional_item_dropped"
            bind_ref = build_bind_audit_ref(
                producer="relate",
                entity_id=survivor.entity_id,
                surface=res.surface,
                language=res.language,
                decision_path=FORMAT_VARIANT_COALESCE_PATH,
                candidates=[],
                cfg=cfg,
                doc_id=prep.doc_id,
                chunk_id=m.chunk_id,
                resolver_version=resolver_version,
            )
            bind_ref.update(stamp)
            prep.resolutions[k] = SurfaceResolution(
                entity_id=survivor.entity_id,
                surface=res.surface,
                language=res.language,
                mint=None,
                audit_rows=(*res.audit_rows, {"action": BIND_ACTION, "ref": bind_ref}),
                bind_path=FORMAT_VARIANT_COALESCE_PATH,
            )
        if carried or carried_unfiled:
            prep.resolutions[keys[0]] = replace(
                survivor,
                coalesced_review_items=(*survivor.coalesced_review_items, *carried),
                coalesced_unfiled=(*survivor.coalesced_unfiled, *carried_unfiled),
            )


def _left_claim_count(conn, entity_id: UUID) -> int:
    """claim_count of the top candidate — the OI-110 entity_merge impact weight (0 if absent)."""
    row = conn.execute(
        sqltext("SELECT claim_count FROM km.entities WHERE entity_id = :e"),
        {"e": entity_id},
    ).first()
    return int(row.claim_count) if row is not None else 0


# ---------------------------------------------------------------------------
# commit()-phase SQL
# ---------------------------------------------------------------------------

_LOCK_SQL = sqltext("SELECT pg_advisory_xact_lock(hashtext(:e))")

_INSERT_ENTITY_SQL = sqltext(
    "INSERT INTO km.entities "
    "  (entity_id, canonical_name, entity_class, entity_type, description, "
    "   description_embedding, identifiers, status, resolver_version, standing) "
    "VALUES (:id, :name, CAST(:class AS km.plane), :etype, :desc, CAST(:emb AS vector), "
    "        CAST(:ids AS jsonb), :status, :rv, :standing) "
    "ON CONFLICT (entity_id) DO NOTHING"
)

#: ⚠ SIX columns since session 101 (B5): ``alias_translit_pinyin`` is the tone-less pinyin of a
#: HAN alias and is NULL for every other surface (:func:`km.claims.translit.han_pinyin` returns
#: ``None`` when the surface carries no Han character). The ``DO UPDATE`` deliberately still
#: bumps ``seen_count`` ALONE: an existing row's romanizations are not rewritten by a re-mint,
#: the same rule the other five columns have always followed. Rows that predate the column are
#: filled by ``scripts/session-101/pinyin_alias_backfill.py``, never by this statement.
_UPSERT_ALIAS_SQL = sqltext(
    "INSERT INTO km.entity_aliases "
    "  (entity_id, alias, language, alias_translit, alias_translit_en, alias_translit_pinyin, "
    "   alias_key_fa, alias_translit_fa, resolver_version, name_key) "
    "VALUES (:eid, :alias, :lang, :translit, :translit_en, :pinyin, :key_fa, :translit_fa, :rv, :name_key) "
    "ON CONFLICT (entity_id, alias) DO UPDATE SET seen_count = km.entity_aliases.seen_count + 1, "
    # K3 lane L2 (CONTRACT-K3 3.8 THE ALIAS RULE): an empty key is filled, a key never changed; NULL with the lever off
    "name_key = COALESCE(km.entity_aliases.name_key, EXCLUDED.name_key) "
    "RETURNING (xmax = 0) AS inserted"
).bindparams(name_key=None)  # no key given: NULL, the row as every writer before the graph wrote it

_INSERT_REVIEW_SQL = sqltext(
    "INSERT INTO km.review_items (kind, ref, impact) "
    "VALUES (CAST(:kind AS km.review_kind), CAST(:ref AS jsonb), :imp)"
)

_INSERT_AUDIT_SQL = sqltext(
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:actor, :action, CAST(:ref AS jsonb))"
)

_INSERT_RELATION_SQL = sqltext(
    "INSERT INTO km.relations (subj_id, predicate, obj_id, doc_id, chunk_id, quote, extraction_conf) "
    "VALUES (:subj, :pred, :obj, :doc, :chunk, :quote, :conf) "
    "ON CONFLICT (subj_id, predicate, obj_id, chunk_id) DO NOTHING "
    "RETURNING relation_id"
)

#: The conflict key of :data:`_INSERT_RELATION_SQL` — used ONLY to recover the relation_id of a
#: row a re-run did not re-insert, for the 2a bind ledger (a reversal must still find it).
_EXISTING_RELATION_SQL = sqltext(
    "SELECT relation_id FROM km.relations "
    " WHERE subj_id = :subj AND predicate = :pred AND obj_id = :obj AND chunk_id = :chunk"
)


def _is_ledger_row(row: dict) -> bool:
    """A bind row that carries the per-key reversal ledger (alias_created, bound_relation_ids): the 2a translit bind
    (and its dry run) and, since OI-1154, relate's two in-document claim-subject binds."""
    if row["action"] in (TRANSLIT_BIND_ACTION, TRANSLIT_BIND_DRYRUN_ACTION):
        return True
    return row["action"] == BIND_ACTION and (row.get("ref") or {}).get("decision_path") in (
        INDOC_CLAIM_SUBJECT_PATH,
        INDOC_OVER_GUARD_PATH,
    )


def _existing_relation_id(conn, params: dict):
    row = conn.execute(_EXISTING_RELATION_SQL, params).first()
    return row.relation_id if row is not None else None


_TOUCHED_ENTITIES_SQL = sqltext(
    "SELECT entity_id FROM km.claims WHERE doc_id = :doc "
    "UNION SELECT subj_id FROM km.relations WHERE doc_id = :doc "
    "UNION SELECT obj_id FROM km.relations WHERE doc_id = :doc"
)

#: OI-1154 D5a: REPLACES the ``relate`` key of documents.meta (``||`` overwrites a top-level key), in the stage txn.
_SET_RELATE_META_SQL = sqltext(
    f"UPDATE km.documents SET meta = meta || jsonb_build_object('{RELATE_META_KEY}', CAST(:rec AS jsonb))"
    " WHERE doc_id = :d"
)


def relate_meta_record(
    prep: RelatePrep,
    *,
    self_loop_same_entity: int,
    relations_written: int,
    relations_existing: int,
) -> dict[str, Any]:
    """OI-1154 D5a: the ``documents.meta.relate`` record of one relate run — COUNTS ONLY (no surface, no quote, no
    id). ``invalid_predicate`` was counted and only logged before; it is discoverable here. PURE."""
    bound = dict.fromkeys(RELATE_BOUND_PATHS, 0)
    minted: dict[str, int] = {}
    mint_type = {"from_payload": 0, "unknown": 0, "concept": 0}
    by_source = {"payload": "from_payload", "unknown": "unknown", "concept_seed": "concept"}
    for res in prep.resolutions.values():
        if res.mint is None:
            bound[res.bind_path] = bound.get(res.bind_path, 0) + 1
            continue
        path = res.mint.decision_path or "unknown"
        minted[path] = minted.get(path, 0) + 1
        mint_type[by_source.get(res.mint.type_source, "unknown")] += 1
    return {
        "v": RELATE_META_VERSION,
        "relations_seen": prep.relations_seen,
        "invalid_predicate": prep.invalid_predicate_count,
        "self_loop_same_surface": prep.self_loop_same_surface,
        "self_loop_same_entity": self_loop_same_entity,
        "relations_written": relations_written,
        "relations_existing": relations_existing,
        "endpoints": len(prep.resolutions),
        "bound": bound,
        "minted": dict(sorted(minted.items())),
        "mint_type": mint_type,
        "only_chunks": prep.only_chunks_n,
        # RV-CODE-OI1154 m3: true when a malformed bind key was read as false (the lever then looks off)
        "indoc_bind_invalid": prep.indoc_bind_invalid,
        # OI-1154 D2: the in-document arm's block, only with [relate].indoc_claim_subject_bind true
        **({"indoc": prep.indoc} if prep.indoc is not None else {}),
        # OI-1304 R-CITE: only with [claims].reference_entry_drop on
        **(
            {"reference_entry_dropped": prep.reference_entry_dropped}
            if prep.reference_entry_dropped is not None
            else {}
        ),
        # OI-1394: only while the check holds ([extraction].relation_check = "hold")
        **({"relation_check": prep.relation_check} if prep.relation_check is not None else {}),
    }


#: system actor stamped on mint/relation audit rows this stage writes autonomously.
_ACTOR = "relate-stage"


def _detect_embedding_collapse(conn, m: MintSpec) -> dict | None:
    """OI-110 C5 collapse canary — see :func:`km.claims.entity_dedup.detect_embedding_collapse`,
    which owns the SQL for BOTH mint producers (this stage and ``resolve``) so it cannot fork."""
    return detect_embedding_collapse(
        conn,
        vector_literal=(
            vector_literal(m.description_embedding) if m.description_embedding else None
        ),
        name=m.canonical_name,
        entity_id=m.entity_id,
    )


def _mint_and_alias(conn, res: SurfaceResolution, rv: str) -> bool:
    """Mint (when the resolution is a mint) + upsert the alias. Returns True when the alias row
    was INSERTED rather than bumped — the 2a bind ledger records it, because alias hygiene on an
    unbind depends on whether that bind is what put the alias there."""
    m = res.mint
    if m is not None:
        collapse_promoted = False  # Package 3 MJ-1: set when a dropped pair was promoted
        # OI-110 C5 — probe BEFORE the INSERT (so it does not match this row itself).
        collapse_twin = _detect_embedding_collapse(conn, m)
        conn.execute(
            _INSERT_ENTITY_SQL,
            {
                "id": m.entity_id,
                "name": m.canonical_name,
                "class": m.entity_class,
                "etype": m.entity_type,
                "desc": m.description,
                "emb": vector_literal(m.description_embedding) if m.description_embedding else None,
                "ids": _json(m.identifiers),
                "status": m.status,
                "rv": rv,
                "standing": m.standing,
            },
        )
        if collapse_twin is not None:
            conn.execute(
                _INSERT_AUDIT_SQL,
                {
                    "actor": _ACTOR,
                    "action": "entity.embedding_collapse",
                    "ref": _json(
                        {
                            "new_entity_id": str(m.entity_id),
                            "twin_entity_id": str(collapse_twin["entity_id"]),
                            "surface": res.surface,
                            "twin_name": collapse_twin["canonical_name"],
                        }
                    ),
                },
            )
            if m.review_item is not None:
                m.review_item["ref"]["embedding_collapse"] = True
            elif m.unfiled_pair is not None:
                # Package 3 (MJ-1): PROMOTE a dropped pair back to a filed item when the
                # collapse canary fires. Collapse is only knowable here (the probe needs the
                # neighbourhood), so this is an ordering rule, not a predicate clause —
                # without it the canary loses its REVIEWED channel for exactly the pairs the
                # predicate drops. MintSpec is frozen, so the promotion is expressed by writing
                # the item and skipping the ledger write below, not by mutating the spec.
                promoted = dict(m.unfiled_pair["ref"])
                promoted["embedding_collapse"] = True
                promoted["filing_promoted"] = "embedding_collapse"
                conn.execute(
                    _INSERT_REVIEW_SQL,
                    {
                        "kind": "entity_merge",
                        "ref": _json(promoted),
                        "imp": m.unfiled_pair.get("impact", 0),
                    },
                )
                collapse_promoted = True
        if m.review_item is not None:
            conn.execute(
                _INSERT_REVIEW_SQL,
                {
                    "kind": m.review_item["kind"],
                    "ref": _json(m.review_item["ref"]),
                    "imp": m.review_item.get("impact", 0),
                },
            )
        elif m.unfiled_pair is not None and not collapse_promoted:
            # Package 3: the unfiled-pair ledger, on the CALLER's connection = the relate stage's
            # single transaction. A failure here rolls the whole stage back, so a mint can never
            # land without its ledger row (the plan §5 exact-count invariant).
            insert_unfiled_pair(conn, m.unfiled_pair)
        conn.execute(
            _INSERT_AUDIT_SQL,
            {
                "actor": _ACTOR,
                "action": m.audit_action,
                # OI-150: `entity_id`/`surface` stay (legacy readers key off them); the rest makes
                # the mint answerable — producer, plane provenance, and the evidence quote.
                "ref": _json(
                    build_mint_audit_ref(
                        producer="relate",
                        entity_id=m.entity_id,
                        surface=res.surface,
                        language=res.language,
                        status=m.status,
                        canonical_name=m.canonical_name,
                        decision_path=m.decision_path,
                        doc_id=m.doc_id,
                        chunk_id=m.chunk_id,
                        evidence=m.description,
                        resolver_version=rv,
                    )
                ),
            },
        )

    # OI-1087: the re-pointed records of the format-variant siblings (a survivor only).
    for item in res.coalesced_review_items:
        conn.execute(
            _INSERT_REVIEW_SQL,
            {"kind": item["kind"], "ref": _json(item["ref"]), "imp": item.get("impact", 0)},
        )
    for rec in res.coalesced_unfiled:
        insert_unfiled_pair(conn, rec)

    if res.holder:  # K3 lane L2 (H-2): a holder has no alias row
        return False
    created = conn.execute(
        _UPSERT_ALIAS_SQL,
        {
            "eid": res.entity_id,
            "alias": res.surface,
            "lang": res.language,
            "translit": gost_779b(res.surface) if has_cyrillic(res.surface) else None,
            "translit_en": bgn_pcgn(res.surface) if has_cyrillic(res.surface) else None,
            # B5: Han surfaces only — `han_pinyin` returns None for everything else, so a RU/EN
            # alias leaves the column NULL and the `pinyin` blocking arm cannot see it.
            "pinyin": han_pinyin(res.surface),
            # Farsi FA-B4 (migration 0070): NULL unless language 'fa' + an Arabic letter.
            **fa_alias_columns(res.surface, res.language),
            "rv": rv,
            "name_key": res.name_key,
        },
    ).first()
    return bool(created.inserted) if created is not None else False


# ---------------------------------------------------------------------------
# `km concepts seed` / `km concepts reextract-check` (M22 CLI — cold-start + runbook)
# ---------------------------------------------------------------------------

_SEED_ENTITY_SQL = sqltext(
    "INSERT INTO km.entities "
    "  (entity_id, canonical_name, entity_class, entity_type, description, "
    "   description_embedding, status) "
    "VALUES (:id, :name, 'reference', 'concept', :desc, CAST(:emb AS vector), 'active')"
)

_EXISTING_BY_NAME_SQL = sqltext(
    "SELECT e.entity_id FROM km.entities e "
    f" WHERE lower(canonical_name) = lower(:n) AND e.status <> 'merged' AND {standing_predicate('e')} LIMIT 1"
)

#: One query (no Python N+1): per reference-plane doc, its newest extraction time and the
#: count of reference entities minted since. `d.status` filter excludes deleted/quarantined
#: docs; the LATERAL folds the per-doc count in (T8-DA-6d).
_REEXTRACT_CANDIDATE_DOCS_SQL = sqltext(
    "SELECT d.doc_id, d.filename, x.last_extracted, cnt.new_concepts "
    "  FROM km.documents d "
    "  JOIN (SELECT doc_id, MAX(extracted_at) AS last_extracted "
    "          FROM km.chunk_extractions GROUP BY doc_id) x ON x.doc_id = d.doc_id "
    "  CROSS JOIN LATERAL ("
    "        SELECT count(*) AS new_concepts FROM km.entities e "
    "         WHERE e.entity_class = 'reference' AND e.created_at > x.last_extracted"
    f"          AND {standing_predicate('e')}) cnt "
    " WHERE d.source_type = ANY(:types) AND d.status IN ('active', 'degraded')"
)


def parse_seed_file(path) -> list[tuple[str, str]]:
    """`name<TAB>description?` lines; blank lines and `#`-comments skipped."""
    from pathlib import Path

    rows: list[tuple[str, str]] = []
    for raw_line in Path(path).read_text(encoding="utf-8").splitlines():
        line = raw_line.rstrip("\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split("\t", 1)
        name = parts[0].strip()
        description = parts[1].strip() if len(parts) > 1 else ""
        if name:
            rows.append((name, description))
    return rows


def seed_concepts(conn, llm, rows: list[tuple[str, str]], *, actor: str) -> dict:
    """M22 admin seed list: mint `entity_class='reference'` entities (status='active' —
    a curated admin action, unlike the provisional relation-object auto-seed above),
    skipping existing entities by casefold `canonical_name`. Idempotent: re-seeding the
    same file skips every already-minted name AND dedupes casefold-equal names WITHIN one
    file (first occurrence wins) — km.entities has no unique on canonical_name, so without
    the in-batch guard duplicate/casefold-equal lines would each mint (T8-DA-3).
    Descriptions batch-embedded in ONE `embed_texts` call (auto-batched at
    `extraction.embed_batch`=64 inside the client)."""
    to_insert: list[tuple[str, str]] = []
    seen_in_batch: set[str] = set()
    skipped = 0
    for name, description in rows:
        cf = name.casefold()
        if cf in seen_in_batch:
            skipped += 1
            continue
        if conn.execute(_EXISTING_BY_NAME_SQL, {"n": name}).first() is not None:
            skipped += 1
            continue
        seen_in_batch.add(cf)
        to_insert.append((name, description))

    if not to_insert:
        return {"minted": 0, "skipped": skipped}

    vectors = llm.embed_texts([description or name for name, description in to_insert])
    for (name, description), vec in zip(to_insert, vectors, strict=True):
        eid = uuid4()
        conn.execute(
            _SEED_ENTITY_SQL,
            {"id": eid, "name": name, "desc": description, "emb": vector_literal(vec)},
        )
        conn.execute(
            _INSERT_AUDIT_SQL,
            {
                "actor": actor,
                "action": "concepts.seed",
                "ref": _json({"entity_id": str(eid), "canonical_name": name}),
            },
        )
    return {"minted": len(to_insert), "skipped": skipped}


def reextract_applies(cfg: dict) -> bool:
    """R-147-54 (owner; controller D-1853): does the M22 re-extraction advice apply? Only while the claims prompt the
    LEVER names takes a KNOWN_CONCEPTS list (``unit_extract.reference_plane_prompt``). Under a prompt of
    ``unit_extract.NO_REFERENCE_PLANE`` (xp2d) the concept registry's growth changes nothing extraction is given, so a
    re-extraction it advised would buy nothing: :func:`reextract_check` is inert and lists no document. ``cfg`` is the
    (effective) km.toml dict; the ``[extraction.unit_indexed]`` table is km.toml-only."""
    from km.claims import unit_extract

    ext = cfg.get("extraction") if isinstance(cfg, Mapping) else None
    return unit_extract.reference_plane_prompt(ext if isinstance(ext, Mapping) else {})


def reextract_check(conn, cfg: dict) -> list[dict]:
    """M22 runbook query: reference-plane docs whose registry-known-concept count grew
    past `known_concepts.reextract_new_concepts_min` since their last extraction pass —
    each with the `km reextract` command to run (downgraded from a scheduled job to a
    documented runbook action, addendum M22). REPORT-ONLY: it enqueues nothing (its one
    caller is `km concepts reextract-check`). Inert — no query, an empty list — when
    :func:`reextract_applies` is False (R-147-54)."""
    if not reextract_applies(cfg):
        return []
    ref_types = list(cfg_value(cfg, "extraction.reference_plane_source_types"))
    threshold = int(cfg_value(cfg, "known_concepts.reextract_new_concepts_min"))

    docs = conn.execute(_REEXTRACT_CANDIDATE_DOCS_SQL, {"types": ref_types}).mappings().all()
    out: list[dict] = []
    for d in docs:
        if d["new_concepts"] >= threshold:
            out.append(
                {
                    "doc_id": d["doc_id"],
                    "filename": d["filename"],
                    "new_concepts": d["new_concepts"],
                    "command": f"km reextract --doc {d['doc_id']}",
                }
            )
    return out


# ---------------------------------------------------------------------------
# K3 lane L2: the graph's relate ([graph].enabled on; DESIGN-KG 1.3, 1.5.1 AND RELATE'S, 1.5.2; CONTRACT-K3 3.2, 3.3, 3.8)
# ---------------------------------------------------------------------------


def _part_class(split: _road.TypeSplit | None, key: tuple[str, ...]) -> str:
    """OI-1301 (REVIEW-typesplit minor): the class a part of a split name is minted with: its first own record's (a
    concept-seed object still mints as a concept, :func:`_graph_mint`)."""
    rec = split.first_record([key]) if split is not None else None
    got = rec.get("entity_class") if rec is not None else None
    return got if isinstance(got, str) and got else "instance"


def _part_type(split: _road.TypeSplit | None, key: tuple[str, ...]) -> str:
    """OI-1301: the type a part of a split name is minted with: the first record of the part's own uses that carries a
    type (:func:`staged_type_index`'s rule, over the part only); "" where none does."""
    if split is None:
        return ""
    for chunk_id, surface in split.uses([key]):
        for e in split.records.get((chunk_id, surface), ()):
            tg = e.get("type_guess")
            if isinstance(tg, str) and tg.strip() and tg.strip().casefold() != "unknown":
                return tg
    return ""


def _graph_on(cfg: dict) -> GraphLevers | None:
    """The [graph] levers when [graph].enabled is on, else None (today's routine). Strict (CONTRACT-K3 3.5)."""
    levers = graph_levers(cfg)
    return levers if levers.enabled else None


@dataclass
class RelateGraph:
    """The graph's part of one document's relate: the relation ends grouped one row a name, the holders, each lead's
    identity plan, the mint a planned join becomes if the commit turns it into one, the mentions to write, the counts."""

    levers: GraphLevers
    corpus: bool
    grouping: _road.Grouping
    holders: set[tuple[str, ...]]
    plans: dict[tuple[str, ...], _identity.Plan] = field(default_factory=dict)
    fallback: dict[tuple[str, ...], MintSpec] = field(default_factory=dict)
    found: list[_mentions.Found] = field(default_factory=list)
    counts: Counter[str] = field(default_factory=Counter)
    #: the commit's guard (km.graph.link.distinct.Fence), made after its locks
    guard: Fence | None = None


_DOC_SHA_SQL = sqltext("SELECT sha256 FROM km.documents WHERE doc_id = :d")


def _graph_prepare(
    conn,
    llm,
    cfg: dict,
    levers: GraphLevers,
    prep: RelatePrep,
    surface_uses: dict[tuple[str, ...], _SurfaceUse],
    *,
    all_extractions: list[tuple[UUID, dict]],
    extractions: list[tuple[UUID, dict]],
    chunk_meta: dict[UUID, _ChunkMeta],
    release_read_txn: Callable[[], None] | None,
    replay: ReplaySource | None,
) -> None:
    """Fill ``prep`` for the graph: the holders by the document's marks get no vector (H-3); every other end is embedded
    (or its vector read from the log in replay mode) and planned by km.graph.subjects.identity."""
    doc_id = prep.doc_id
    doc_sha = str(conn.execute(_DOC_SHA_SQL, {"d": doc_id}).scalar() or "")
    marks = _road.doc_marks(all_extractions)
    split: _road.TypeSplit = prep.split
    grouping = _road.group_keys({k: u.surface for k, u in surface_uses.items()})
    holders = {
        lead
        for lead in grouping.leads()
        if (key := grouping.key[lead]) is not None
        and (split.holder(grouping.members(lead)) if _road.part_of_key(lead) else marks.holder(key))
    }
    embed = sorted(k for k in surface_uses if grouping.lead[k] not in holders)
    if embed:
        inputs = [f"{surface_uses[k].surface} — {surface_uses[k].context}" for k in embed]
        if replay is not None:
            vectors = [
                list(
                    replay.description_vector(
                        doc_id,
                        surface_uses[k].surface,
                        hashlib.sha256(i.encode("utf-8")).hexdigest(),
                    )
                )
                for k, i in zip(embed, inputs, strict=True)
            ]
        else:
            if release_read_txn is not None:
                release_read_txn()  # OI-239: the one model call of this path
            vectors = llm.embed_texts(inputs)
        for k, v in zip(embed, vectors, strict=True):
            surface_uses[k].embedding = v
    counts: Counter[str] = Counter()
    found = [
        replace(f, part=split.part(f.chunk_id, f.surface))
        for f in _mentions.collect(
            extractions,
            chunk_language={cid: m.language for cid, m in chunk_meta.items()},
            source=_mentions.RELATION_END,
            counts=counts,
        )
    ]
    g = RelateGraph(levers, _identity.corpus_plane(), grouping, holders, found=found, counts=counts)
    rv = resolver_version(cfg)
    for lead in grouping.leads():
        use = surface_uses[lead]
        key = grouping.key[lead]
        part = _road.part_of_key(lead)
        members = grouping.members(lead)
        probe = _identity.Probe(
            surface=use.surface,
            language=use.language,
            name_key=key or "",
            doc_id=doc_id,
            chunk_id=use.chunk_id,
            doc_sha256=doc_sha,
            vector=use.embedding,
            coarse_types=(
                split.coarse_types(members) if part else marks.coarse_types(key) if key else ()
            ),
            binding_ids=harvest_binding_identifiers(use.surface),
            part=part,
            uses=tuple(split.uses(members)) if part else (),
        )
        if key is None:
            p = _identity.Plan(probe, _identity.NEW)
        elif lead in holders:
            p = _identity.plan_holder(conn, probe)
        else:
            p = _identity.plan(conn, cfg, levers, probe, corpus=g.corpus, replay=replay)
        g.plans[lead] = p
        g.counts.update(p.counts)
        holder = lead in holders or p.join_standing == "holder"
        # the lead's, and each other spelling's should it stand alone
        for k in grouping.members(lead):
            g.fallback[k] = _graph_mint(
                surface_uses[k], uuid4(), _identity.KEY_MINT, lead in holders, doc_id
            )
        if p.join is not None:
            audit = list(p.hard_audit)
            if p.path != _identity.HARD_ID:
                audit.append(
                    {
                        "action": BIND_ACTION,
                        "ref": build_bind_audit_ref(
                            producer="relate",
                            entity_id=p.join,
                            surface=use.surface,
                            language=use.language,
                            decision_path=p.path,
                            candidates=[],
                            cfg=cfg,
                            doc_id=doc_id,
                            chunk_id=use.chunk_id,
                            resolver_version=rv,
                        ),
                    }
                )
            res = SurfaceResolution(
                entity_id=p.join,
                surface=use.surface,
                language=use.language,
                mint=None,
                audit_rows=tuple(audit),
                bind_path=p.path,
                name_key=None if holder else key,
                holder=holder,
            )
        else:
            mint = _graph_mint(use, g.fallback[lead].entity_id, p.path, holder, doc_id)
            res = SurfaceResolution(
                entity_id=mint.entity_id,
                surface=use.surface,
                language=use.language,
                mint=mint,
                audit_rows=tuple(p.hard_audit),
                name_key=None if holder else key,
                holder=holder,
            )
        for k in grouping.members(lead):
            prep.resolutions[k] = res if k == lead else _graph_member(res, surface_uses[k])
    prep.graph = g


def _graph_member(res: SurfaceResolution, use: _SurfaceUse) -> SurfaceResolution:
    """Another spelling of a lead's name in the document: bound to the lead's row, its own alias row."""
    return SurfaceResolution(
        entity_id=res.entity_id,
        surface=use.surface,
        language=use.language,
        mint=None,
        bind_path=res.bind_path or (res.mint.decision_path if res.mint else ""),
        name_key=res.name_key,
        holder=res.holder,
    )


def _graph_mint(use: _SurfaceUse, eid: UUID, path: str, holder: bool, doc_id: UUID) -> MintSpec:
    """A graph mint: ACTIVE (P-6 (d): no provisional row, no review item); a holder with no vector and no identifier."""
    if use.is_concept_seed_obj:
        entity_class, entity_type, type_source = "reference", "concept", "concept_seed"
    else:
        entity_class = "reference" if use.entity_class_guess == "concept" else "instance"
        entity_type = use.type_guess or "unknown"
        type_source = "payload" if use.type_guess else "unknown"
    return MintSpec(
        entity_id=eid,
        canonical_name=use.surface,
        entity_class=entity_class,
        entity_type=entity_type,
        identifiers={} if holder else harvest_identifiers(use.surface, use.context),
        status="active",
        description_embedding=None if holder else use.embedding,
        review_item=None,
        audit_action="relate.mint",
        description=clean_surface(use.context)[:2000],
        decision_path=_identity.HOLDER if holder and path == _identity.NEW else path,
        doc_id=doc_id,
        chunk_id=use.chunk_id,
        type_source=type_source,
        standing="holder" if holder else None,
    )


#: the audit rows of a bind that the commit turned into a mint (L2 ASKS TWICE): not written
_BIND_ROWS = frozenset({BIND_ACTION, "resolver.hard_id_bind"})


def _graph_confirm(conn, cfg: dict, prep: RelatePrep) -> None:
    """The commit's second ask, after the locks: a planned join that does not come back becomes the lead's fallback mint,
    with every other spelling of its name. One that does takes its holder flag and key from the row as the lock shows it
    (OI-1276: no alias row for a holder, H-2)."""
    g: RelateGraph = prep.graph
    g.guard = _identity.fence(conn, g.plans.values(), corpus=g.corpus)
    for lead in sorted(g.plans):
        p = g.plans[lead]
        before = Counter(p.counts)
        q = _identity.confirm(conn, cfg, g.levers, p, corpus=g.corpus, guard=g.guard)
        members = g.grouping.members(lead)
        if _identity.apart(g.guard, q, len(members) - 1):
            # another spelling that may not share the lead's row: a row of its own
            for k in (m for m in members if m != lead):
                alone = g.fallback[k]
                prep.resolutions[k] = replace(
                    prep.resolutions[k],
                    entity_id=alone.entity_id,
                    mint=alone,
                    audit_rows=(),
                    bind_path="",
                    name_key=None if lead in g.holders else g.grouping.key[lead],
                    holder=lead in g.holders,
                )
            members = [lead]
        g.plans[lead] = q
        g.counts.update(
            q.counts - before
        )  # what the second ask added (JOIN_TO_MINT, a G-HARDID handed now)
        if p.join is None:
            continue
        mint = g.fallback[lead]
        holder = lead in g.holders or q.join_standing == "holder"
        for k in members:
            res = replace(
                prep.resolutions[k],
                name_key=None if holder else g.grouping.key[lead],
                holder=holder,
            )
            if q.join is not None:
                prep.resolutions[k] = res
            elif k == lead:
                prep.resolutions[k] = replace(
                    res,
                    entity_id=mint.entity_id,
                    mint=mint,
                    audit_rows=tuple(r for r in res.audit_rows if r["action"] not in _BIND_ROWS),
                    bind_path="",
                )
            else:
                prep.resolutions[k] = replace(
                    res, entity_id=mint.entity_id, bind_path=_identity.KEY_MINT
                )


def _graph_after(conn, prep: RelatePrep) -> None:
    """After the relations: the relation ends' mentions, the hand-overs (corpus plane), the counts
    (documents.meta.subjects.relate). No listed-only mention is attached here (km.graph.subjects.listed, OI-1349)."""
    g: RelateGraph = prep.graph
    entity_of = {k: r.entity_id for k, r in prep.resolutions.items()}
    g.counts["mentions.written"] += _mentions.write_mentions(conn, prep.doc_id, g.found, entity_of)
    for lead in sorted(g.plans):
        p = g.plans[lead]
        res = prep.resolutions[lead]
        key = g.grouping.key[lead]
        if key is None or res.holder or g.guard is None:
            continue
        if p.handovers:
            members = {k for k in g.grouping.members(lead) if entity_of[k] == res.entity_id}
            mine = [f for f in g.found if f.plan_key in members]
            evidence = Evidence(
                chunk_ids=tuple(sorted({f.chunk_id for f in mine}, key=str)),
                mention_keys=tuple(
                    sorted(((f.chunk_id, f.surface) for f in mine), key=lambda m: (str(m[0]), m[1]))
                ),
            )
            _identity.write_handovers(
                conn, res.entity_id, res.language, p.handovers, evidence, g.counts, corpus=g.corpus
            )
    paths = Counter((prep.resolutions[lead].bind_path or "mint") for lead in g.plans)
    _identity.record_counts(
        conn, prep.doc_id, "relate", {"paths": dict(sorted(paths.items())), **g.counts}
    )


@register("relate")
class RelateHandler:
    """Two-phase stage handler for `relate` (pinned StageHandler contract)."""

    def prepare(self, job: Job, ctx: StageContext) -> RelatePrep:
        from km.common.db import get_engine

        if job.doc_id is None:
            # relate is always enqueued per-document (resolve's NextJob); a doc-less job would
            # silently relate NOTHING. Fail loud rather than no-op.
            raise ValueError(f"relate job {job.job_id} has no doc_id")
        with get_engine().connect() as conn:
            # OI-239 / D-IMPL-205: a pooled connection arrives with NO transaction open — that
            # is how we know the one prepare_relate's reads autobegin is OURS to end before the
            # batched embed call. A connection handed in mid-transaction (a caller's, a test
            # fixture's) is never ended here.
            owned_txn = not conn.in_transaction()

            def _release_read_txn() -> None:
                if owned_txn and conn.in_transaction():
                    conn.rollback()  # read-only so far; the reads below autobegin afresh

            return prepare_relate(
                conn,
                ctx.llm,
                ctx.config.toml,
                job.doc_id,
                job.payload.get("only_chunks"),
                release_read_txn=_release_read_txn,
            )

    def commit(self, conn, job: Job, ctx: StageContext, prep: RelatePrep) -> StageResult:
        if prep.invalid_predicate_count:
            log.warning(
                "relate: doc %s — %d/%d relation(s) had an unknown predicate, skipped",
                prep.doc_id,
                prep.invalid_predicate_count,
                prep.relations_seen,
            )

        # K3 lane L2 (AL-2.6): the judged-entity list a re-ingest's teardown left on the document; its rows are
        # locked with relate's own (the hook below may retire them after relate's writes).
        judged = judged_list(conn, prep.doc_id)
        # Advisory locks — Global constraint 8: every entity_id this txn will touch
        # (resolved targets + pre-allocated mint ids), sorted text order, before writes.
        entity_ids = sorted(
            {str(r.entity_id) for r in prep.resolutions.values()} | {str(j) for j in judged}
        )
        for eid in entity_ids:
            conn.execute(_LOCK_SQL, {"e": eid})
        # K3 lane L2 (CONTRACT-K3 3.8 L2 ASKS TWICE): a planned join asked again after the locks; it may become a mint.
        if prep.graph is not None:
            _graph_confirm(conn, ctx.config.toml, prep)
        else:  # OI-1275: the legacy path asks again too
            found = prep.resolutions.values()
            held = require_bindable(
                conn,
                prep.doc_id,
                (r.entity_id for r in found),
                (r.entity_id for r in found if r.mint is not None),
            )
            for k, r in prep.resolutions.items():  # OI-1276: a holder keeps the bind, no alias row
                if str(r.entity_id) in held:
                    prep.resolutions[k] = replace(r, holder=True)

        rv = resolver_version(ctx.config.toml)
        alias_created: dict[tuple[str, ...], bool] = {}
        # OI-1087: every MINT (and its alias) before any bind's alias upsert -- a format-variant
        # sibling upserts its alias onto the survivor's entity, which must already exist (the FK);
        # resolve's commit keeps the same mint-all-first order for its coalesce. Stable sort.
        ordered = sorted(prep.resolutions.items(), key=lambda kv: kv[1].mint is None)
        for key, res in ordered:
            alias_created[key] = _mint_and_alias(conn, res, rv)

        # 2a: which surfaces carry a bind-ledger row. `km.relations` stores NO resolver
        # metadata (relation_id, subj_id, predicate, obj_id, doc_id, chunk_id, quote,
        # extraction_conf — verified), so for a relate bind the ledger row IS the enumeration
        # a reversal needs. Collect the ids as the relations are written, which is why the
        # relation INSERTs now run BEFORE the audit rows (same transaction either way).
        # OI-1154 D2d (RV-OI1154D m7): the in-document binds join the same ledger, so one key can be reversed
        # without a document replay.
        ledger_keys = {
            key
            for key, res in prep.resolutions.items()
            if any(_is_ledger_row(row) for row in res.audit_rows)
        }
        relation_ids: dict[tuple[str, ...], list[str]] = {k: [] for k in ledger_keys}

        self_loop_same_entity = relations_written = relations_existing = quotes_ungrounded = 0
        for pr in prep.pending:
            subj_key = prep.end_key(pr.chunk_id, pr.subj_surface, pr.language)
            obj_key = prep.end_key(pr.chunk_id, pr.obj_surface, pr.language)
            subj = prep.resolutions[subj_key]
            obj = prep.resolutions[obj_key]
            # OI-1154 D4b: two surfaces resolved to ONE entity — known only after resolution. No row,
            # counted apart from the same-key loops (it can also mean a wrong bind); the resolutions
            # themselves are not pruned (design D4b).
            if str(subj.entity_id) == str(obj.entity_id):
                self_loop_same_entity += 1
                continue
            params = {
                "subj": subj.entity_id,
                "pred": pr.predicate,
                "obj": obj.entity_id,
                "doc": prep.doc_id,
                "chunk": pr.chunk_id,
                "quote": pr.quote,
                "conf": pr.extraction_conf,
            }
            row = conn.execute(_INSERT_RELATION_SQL, params).first()
            if row is not None:
                relations_written += 1
                quotes_ungrounded += not pr.grounded
            else:
                relations_existing += (
                    1  # ON CONFLICT DO NOTHING: a re-run, or two records on one key
                )
            if not (ledger_keys & {subj_key, obj_key}):
                continue
            rid = row.relation_id if row is not None else _existing_relation_id(conn, params)
            for key in ledger_keys & {subj_key, obj_key}:
                if rid is not None:
                    relation_ids[key].append(str(rid))

        # D-IMPL-431: the log only; nothing the stage stores carries this count
        if quotes_ungrounded:
            log.info(
                "relate: doc %s — %d of %d relation row(s) stored with a quote that does not ground in its chunk",
                prep.doc_id,
                quotes_ungrounded,
                relations_written,
            )

        # session-16b: hard-id arm trail, deduped per doc+token within this run. A declined
        # token that recurs on several surfaces writes ONE row (OI-29 discoverability without
        # flooding the log).
        hard_id_seen: set[str] = set()
        for key, res in prep.resolutions.items():
            for row in res.audit_rows:
                if _is_ledger_row(row):
                    row["ref"]["alias_created"] = alias_created.get(key, False)
                    row["ref"]["bound_relation_ids"] = relation_ids.get(key, [])
                fingerprint = _json([row["action"], row["ref"]])
                if fingerprint in hard_id_seen:
                    continue
                hard_id_seen.add(fingerprint)
                conn.execute(
                    _INSERT_AUDIT_SQL,
                    {"actor": _ACTOR, "action": row["action"], "ref": _json(row["ref"])},
                )

        # K3 lane L2 (DESIGN-KG 1.3; CONTRACT-K3 3.2, 3.3): the relation ends' mentions, the hand-overs, the counts
        # (documents.meta.subjects.relate).
        if prep.graph is not None:
            _graph_after(conn, prep)

        # OI-1154 D5a: the per-document record, in THIS transaction (true only if the run commits).
        record = relate_meta_record(
            prep,
            self_loop_same_entity=self_loop_same_entity,
            relations_written=relations_written,
            relations_existing=relations_existing,
        )
        conn.execute(_SET_RELATE_META_SQL, {"d": prep.doc_id, "rec": _json(record)})
        # OI-1154 D5b: the WARN row for a document with many rejects, in THIS transaction (OI-29).
        alert = relation_rejects_alert(record)
        if alert is not None:
            record_degradation(
                RELATION_REJECTS_CLASS,
                conn=conn,
                subject_type="document",
                subject_id=prep.doc_id,
                detail=alert,
            )

        # K3 lane L2 (AL-2.6; PLAN-W11DEL r1 X-8): after relate's writes, in its own commit, the judged-entity list is
        # removed ALWAYS and its rows left with no fact and no relation are retired only while
        # [removal].retire_unevidenced is on (km.graph.subjects.hook). Off: the key goes and nothing else moves.
        # OI-1349: the names it took a holder from are reconciled once, below, with the document's own where its chain ends
        gone = Touched()
        judge_after_relate(conn, ctx.config.toml, prep.doc_id, judged, actor=_ACTOR, touched=gone)

        touched = conn.execute(_TOUCHED_ENTITIES_SQL, {"doc": prep.doc_id}).scalars().all()
        touched_sorted = sorted(str(t) for t in touched)

        # K3 lane L2 (CONTRACT-K3 section 4 THE CHAIN; km.graph.contract.chain): with [graph].enabled on relate routes to
        # `admit` (the ONLY reader of the lever on the chain) and leaves the page regen to `link`, whose ids are after its
        # merges. Off: today's chain below, relate -> contradict.
        if prep.graph is not None:
            payload = chain_payload(touched_sorted)
            if payload is None:
                # OI-1349: the chain ends here (a document that only lists names): no link commit follows, so its
                # listings go to their names' only live holders in this one
                reconcile_document(
                    conn,
                    prep.doc_id,
                    levers=prep.graph.levers,
                    actor=_ACTOR,
                    rows=gone.rows,
                    keys=gone.keys,
                )
                return StageResult()
            reconcile_touched(conn, gone, levers=prep.graph.levers, actor=_ACTOR)
            return StageResult(
                next_jobs=[
                    NextJob(
                        stage=next_stage("relate", graph_enabled=True),
                        doc_id=prep.doc_id,
                        payload=payload,
                    )
                ]
            )

        next_jobs: list[NextJob] = []
        if touched_sorted:
            next_jobs.append(
                NextJob(
                    stage="contradict",
                    doc_id=prep.doc_id,
                    payload={"entity_ids": touched_sorted},
                )
            )
        # OI-1138 L-4 (lane s147-pagefresh2): relate refreshes pages only through this contradict
        # job (its _apply regens the payload plus one hop). While the tension producer is off,
        # run_job refuses the NextJob, so a resolve regen that already ran leaves the page without
        # this document's relations: queue the regen of the same payload here, with the lever
        # reader that refusal uses (process km.toml, no cfg). Producer ON: returns before any
        # statement. Lazy import: same pattern as resolve / contradict (regen_pages pulls in synth).
        from km.synth.regen_pages import enqueue_regen_pages_when_producer_off

        enqueue_regen_pages_when_producer_off(conn, touched_sorted)
        return StageResult(next_jobs=next_jobs)
