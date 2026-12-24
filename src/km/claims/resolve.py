"""resolve stage — staged extractor output → claims + clusters + registry (Task 7).

The resolve stage turns one document's ``km.chunk_extractions`` payloads (written by the
extract stage, Task 6) into ``km.claims`` + ``km.clusters`` + entity/attribute registry
rows + review items, in ONE transaction (D-IMPL-5, the integrity boundary).

Two-phase split (orchestrator core guarantee, Global constraint 6):

* ``prepare`` does ALL reads + LLM work and NO writes — it reads the staged payloads,
  batches EVERY distinct entity surface's ``surface — context`` embedding through ONE
  ``embed_texts`` call, runs blocking / hard-id / decide-band logic per surface, runs the
  LLM disambiguator for the ambiguous top-band surfaces, and produces a *resolution
  program* (an :class:`EntityPlan` per surface + the flat staged-claim list).
* ``commit`` executes the program inside the single stage transaction: sorted advisory
  locks over every touched entity (M31); mint entities (+ description embedding + aliases)
  and proposed attributes; insert claims ``ON CONFLICT (claim_id) DO NOTHING RETURNING``;
  attach each inserted claim to its corroboration cluster; maintain ``claim_count``; file
  review items + mint audit; RESTORE re-extraction pointers via ``apply_relinks``; enqueue
  ``relate``.

The pinned standalone helpers :func:`resolve_entity` / :func:`resolve_attribute`
(Fixed interfaces) are provided for ad-hoc / single-surface callers (e.g. Task 8's relate
stage). :func:`resolve_entity` embeds its own surface internally; the batched stage does
NOT use it (it must batch embeddings) but shares the same planning + execution primitives,
so measured behaviour is identical.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import text

from km.claims import class_example as ce_mod
from km.claims import digit_region as digit_region_mod
from km.claims import figure_text as ft_mod
from km.claims import judge_rescue as judge_rescue_mod
from km.claims import label_less_values as llv_mod
from km.claims import label_year as label_year_mod
from km.claims import ocr_confidence as ocr_conf_mod
from km.claims import polarity_norm as polarity_norm_mod
from km.claims import reference_plane as rp_mod
from km.claims import reference_runs as rc_mod
from km.claims import resighting as resighting_mod
from km.claims import staged_filters
from km.claims import support as support_mod
from km.claims import value_canon as value_canon_mod
from km.claims import write_norm as write_norm_mod
from km.claims.attribute_lint import has_joining_letter, lint_attribute_name, property_name
from km.claims.blocking import (
    POLARITY_FOLD_ENABLED_DEFAULT,
    Candidate,
    block_candidates,
    hard_id_guard,
    hard_id_match,
)
from km.claims.cluster_ops import attach_to_cluster
from km.claims.compare import interval_compare_enabled
from km.claims.decide import (
    BIND_ACTION,
    CROSS_LANGUAGE_COALESCE_PATH,
    FORMAT_VARIANT_COALESCE_PATH,
    SECTION_LABEL_ACTION,
    VETO_PATHS,
    Decision,
    _finite,
    build_bind_audit_ref,
    build_mint_audit_ref,
    build_veto_audit_row,
    decide,
    decide_with_llm,
)
from km.claims.entity_dedup import (
    detect_embedding_collapse,
    entity_forms,
    existing_divert_mint,
    require_bindable,
    stamp_dedup_match,
)
from km.claims.entity_dedup import (
    existing_provisional_mint as _existing_provisional_mint,
)
from km.claims.entity_lint import (
    clean_mint_surface,
    clean_surface,
    mint_twin_key,
    sql_clean_mint_surface,
)
from km.claims.extract import (  # Tier-1.5 span overlap (reused; Task 7) + OI-603 L2 Q15
    SUPPORT_RECORD_KEY,
    _range_jaccard,
    support_key_span,
)
from km.claims.fa_key import fa_alias_columns
from km.claims.filing import (  # Package 3: the shared file-on-evidence fork (A-6)
    insert_unfiled_pair,
    should_file_entity_merge,
    unfiled_record,
)
from km.claims.hardid import (
    filter_binding_identifiers,
    harvest_binding_identifiers,
    harvest_identifiers,
    normalize_identifier,
)
from km.claims.identity import US, canonical_scope, recompute_value
from km.claims.merge import _load_tolerances_for_attributes
from km.claims.review_refs import (
    DIRECTION_INCUMBENT,
    build_attribute_merge_ref,
    build_entity_merge_ref,
    entity_merge_impact,
)
from km.claims.scope_vote import eff_polarity
from km.claims.strata import stratum_failing
from km.claims.support import ADVISORY_REASON as SUPPORT_PARTIAL_REASON
from km.claims.translit import bgn_pcgn, gost_779b, han_pinyin, has_cyrillic
from km.claims.translit_bind import (
    TRANSLIT_BIND_ACTION,
    TRANSLIT_BIND_DRYRUN_ACTION,
    TRANSLIT_BIND_PATH,
    probe_translit_bind,
    translit_bind_audit_row,
    translit_bind_dry_run,
    translit_bind_enabled,
    translit_decline_audit_row,
)
from km.common.config import REPO_ROOT, cfg_value, generate_model
from km.common.llm import LLMEmptyAnswer, thinking_kwargs
from km.decide import hooks as _decide_hooks
from km.graph.contract.levers import GraphLevers, graph_levers
from km.graph.contract.replay import ReplaySource
from km.graph.contract.rows import Evidence
from km.graph.link.distinct import Fence
from km.graph.properties import step as _property_step
from km.graph.subjects import identity as _identity
from km.graph.subjects import mentions as _mentions
from km.graph.subjects import road as _road
from km.ingest.mojibake import ENCODING_RESIDUE, ENCODING_RESIDUE_REASON
from km.orchestrator.core import Job, NextJob, StageContext, StageResult

if TYPE_CHECKING:  # OI-131: type-only — the runtime import stays function-local (see below)
    from km.claims.attribute_merge import TwinScreen
from km.orchestrator.registry import register

logger = logging.getLogger(__name__)

#: The attribute mint (PUS T1.2): ``ON CONFLICT`` names the WIDE target of migration 0067. On ``km``
#: every row is ``store_id = 'corpus'`` (a named CHECK), so a narrow conflict is always a wide one
#: and the behaviour is identical (T-PUS-ID-2); in ``km_personal`` only the wide unique exists.
#: ``now()`` = the transaction timestamp, so a mint's minted_at matches the audit row written in
#: the same txn. Migration 0031 deliberately gives the column no DEFAULT.
_MINT_ATTRIBUTE_SQL = text(
    "INSERT INTO km.attributes "
    "  (attribute_id, canonical_name, value_type, status, minted_at, minted_by) "
    "VALUES (:id, :name, :vt, :st, now(), :by) "
    "ON CONFLICT (store_id, canonical_name) DO NOTHING"
)


#: OI-487 lane Q2 — the per-document marker row of the identity half of
#: ``[claims].value_canon_enabled`` (written only while the lever is on).
VALUE_CANON_AUDIT_ACTION = "claim.value_canon"

_DISAMBIG_PROMPT_PATH = REPO_ROOT / "prompts" / "disambiguator" / "v1.md"

#: observability: how many disambiguator replies parsed to NEW because they were not the
#: exact ``CANDIDATE <n>`` / ``NEW`` contract (split-over-merge on garbage).
disambiguator_unparsed_count = 0

#: observability: how many disambiguations degraded to NEW because the model returned no
#: content at all (``LLMEmptyAnswer`` — D-IMPL-13's 2x-budget retry also came back empty,
#: the failure mode a too-tight ``[resolution].llm_max_tokens`` provokes). Kept SEPARATE
#: from ``disambiguator_unparsed_count``: an unparsable reply is a model that answered
#: badly, this is a model that did not answer. Both degrade to split-over-merge, but only
#: this one is a signal to raise the cap.
disambiguator_empty_count = 0

#: fallback output budget for the disambiguator when ``[resolution].llm_max_tokens`` is
#: absent (bare-dict callers). The prompt mandates exactly one line — ``CANDIDATE <n>`` or
#: ``NEW``, 3-5 tokens; 64 leaves room for a stray preamble without licensing a ramble.
_DISAMBIG_MAX_TOKENS_DEFAULT = 64


# ---------------------------------------------------------------------------
# resolver_version + disambiguator prompt
# ---------------------------------------------------------------------------


def resolver_version(cfg: dict) -> str:
    """``resolver-v1/thresholds-{h}`` — ``h`` = sha256 of the canonical ``[resolution]``
    section (recompute on read; never hardcode)."""
    section = cfg_value(cfg, "resolution", default={}) or {}
    h = hashlib.sha256(canonical_scope(section).encode("utf-8")).hexdigest()[:8]
    return f"resolver-v1/thresholds-{h}"


def effective_resolver_version(conn, toml: dict) -> str:
    """The stamp a RUNNING worker writes (F-s127-4): ``km worker`` hands every handler
    ``effective_config(conn, load_config().toml)`` (admin-editable ``km.config`` rows overlaid,
    M18) and resolve / relate stamp ``resolver_version(ctx.config.toml)`` over THAT view, so a
    seeded ``resolution.*`` row moves the hash. A deploy marker, a runline or an off-stage tool
    that must match the workers' stamp derives it HERE — never from the raw km.toml."""
    from km.common.config import effective_config

    return resolver_version(effective_config(conn, toml))


def _polarity_fold_enabled(cfg) -> bool:
    """Session 27 (C2): the eff_polarity identity fold's kill switch — ``[resolution]
    .polarity_fold_enabled``, code default OFF (``blocking._RES_DEFAULTS`` mirror, so a
    bare-dict caller lands on the same value as the stage).

    ⚠ km.toml-ONLY, by rule (OI-204 review, session 28): every reader — worker resolve,
    cluster repair, the API review seam, the evalx CLI, dev_adjudicate — resolves the flag
    through THIS helper over the raw ``config.toml``, never the ``effective_config``
    overlay. Other ``resolution.*`` keys ARE seeded into ``km.config``; if this one is
    ever seeded there, the row is silently ignored by every fold reader (the inverse of
    the CLAUDE.md effective_config gotcha). Identity-key agreement across planes depends
    on the single source — do not add an overlay reader, and do not seed the key."""
    return bool(cfg_value(cfg, "resolution.polarity_fold_enabled", POLARITY_FOLD_ENABLED_DEFAULT))


@lru_cache(maxsize=1)
def load_disambiguator_prompt() -> str:
    return _DISAMBIG_PROMPT_PATH.read_text(encoding="utf-8").strip()


def render_disambiguator_call(surface: str, context: str, candidates: list[dict]) -> list[dict]:
    """Chat messages for one disambiguation. ``candidates`` = ordered dicts with
    ``canonical_name`` / ``entity_type`` / ``description`` (already truncated by caller)."""
    lines = [f"MENTION: {surface}", f"CONTEXT: {context}", "CANDIDATES:"]
    for i, c in enumerate(candidates, start=1):
        desc = (c.get("description") or "")[:200]
        lines.append(f"{i}. {c['canonical_name']} [{c.get('entity_type', '')}] — {desc}")
    return [
        {"role": "system", "content": load_disambiguator_prompt()},
        {"role": "user", "content": "\n".join(lines)},
    ]


#: OI-487 lane Q2 (S10): the four outcomes of one disambiguation, persisted per document in the
#: ``resolver.disambiguator`` audit row. ``unparsed`` and ``empty`` both degrade to NEW
#: (split-over-merge) — the row is what makes them COUNTABLE (the globals above never persist).
DISAMBIG_OUTCOMES = ("pick", "new", "unparsed", "empty")
DISAMBIG_AUDIT_ACTION = "resolver.disambiguator"
#: km.toml-only lever: send the closed choice {NEW, CANDIDATE 1..n} as a decoding constraint.
#: Default OFF: whether (and under which request key) the serve binds it is unprobed on this stack
#: (controller ask C-1), and a constraint the serve silently ignores must not be reported as bound.
DISAMBIG_CHOICE_KEY = "claims.disambiguator_choice"
#: Bounded examples of unparsed replies on the audit row (clipped).
DISAMBIG_MAX_EXAMPLES = 3
DISAMBIG_EXAMPLE_CHARS = 60


def disambiguator_choice_enabled(cfg) -> bool:
    toml = getattr(cfg, "toml", cfg)
    if not isinstance(toml, dict):
        return False
    value = (toml.get("claims") or {}).get("disambiguator_choice", False)
    if not isinstance(value, bool):
        raise ValueError(f"[claims].disambiguator_choice must be a boolean, got {value!r}")
    return value


def disambiguator_choices(n: int) -> list[str]:
    """The exact reply set the prompt allows for ``n`` candidates: ``NEW`` + ``CANDIDATE 1..n``."""
    return ["NEW", *(f"CANDIDATE {i}" for i in range(1, n + 1))]


def classify_disambiguator_reply(
    response: str, candidate_ids: list[UUID]
) -> tuple[UUID | None, str]:
    """``(pick, outcome)``: ``CANDIDATE <n>`` in range → ``(id, "pick")``; ``NEW`` → ``(None,
    "new")``; ANYTHING else → ``(None, "unparsed")``. The parse stays STRICT on purpose: a
    tolerant parse is a free-text parse that could turn a stray token into a merge (invariant 4)."""
    token = (response or "").strip().upper()
    if token == "NEW":
        return None, "new"
    parts = token.split()
    # isdecimal, never isdigit: a superscript reply ('CANDIDATE ²') is isdigit() and int() raises on it (D-581)
    if len(parts) == 2 and parts[0] == "CANDIDATE" and parts[1].isdecimal():
        idx = int(parts[1]) - 1
        if 0 <= idx < len(candidate_ids):
            return candidate_ids[idx], "pick"
    return None, "unparsed"


def parse_disambiguator_pick(response: str, candidate_ids: list[UUID]) -> UUID | None:
    """``CANDIDATE <n>`` → the n-th candidate id; ``NEW`` / anything else → ``None``."""
    global disambiguator_unparsed_count
    pick, outcome = classify_disambiguator_reply(response, candidate_ids)
    if outcome == "unparsed":
        disambiguator_unparsed_count += 1
        # OI-1188 G2 (D-1696; REVIEW-PRIV m-5): the reply by its LENGTH only, never its text — the journal sits
        # outside every personal store, and an unparsable reply is often a short echo of a name (logsafe's rule: no
        # unsalted hash of a short string)
        logger.warning(
            "disambiguator: unparsable reply (%d chars) → NEW (split-over-merge)",
            len(response or ""),
        )
    return pick


# ---------------------------------------------------------------------------
# planning (prepare-phase; reads + LLM, no writes)
# ---------------------------------------------------------------------------


@dataclass
class EntityPlan:
    """Per-surface resolution decision produced in prepare, executed in commit."""

    #: (casefold surface, language); with the graph on, a split name's part third (OI-1301)
    key: tuple[str, ...]
    surface: str
    language: str
    context: str
    entity_id: UUID  # resolved target OR pre-allocated mint uuid
    is_mint: bool
    status: str  # entity status for a mint ('active' | 'provisional')
    entity_class: str  # km.plane: 'reference' | 'instance'
    entity_type: str
    identifiers: dict  # {kind: [values]} (harvested / normalized)
    description: str
    embedding: list[float]
    review_items: list[dict] = field(default_factory=list)
    mint_audit_action: str | None = None  # 'resolver.mint' | 'resolver.mint_provisional'
    #: session-16b: hard-id arm audit rows ({"action", "ref"}) built during PREPARE and written
    #: in the commit transaction — 'resolver.hard_id_bind' / 'resolver.hard_id_declined'.
    #: OI-151/OI-156 add 'resolver.bind' (every no-review bind) and 'resolver.year_veto' here.
    audit_rows: list[dict] = field(default_factory=list)
    #: OI-110/OI-151: the decide() band or dedup arm that produced this plan — stamped onto the
    #: mint audit row (the review-item ref already carried it, mints carried nothing).
    decision_path: str = ""
    #: OI-150: extra fields folded into the MINT audit ref at commit time. Today only
    #: ``coalesced_surfaces`` (the cross-language coalesce survivor's full source-surface list).
    mint_audit_extra: dict = field(default_factory=dict)
    #: Package 3 (session 39): the file-on-evidence fork's OTHER branch. When the filing
    #: predicate DROPS this plan's ``entity_merge`` item, the would-have-been ref goes here
    #: instead of into ``review_items`` and ``_commit`` writes it to ``km.entity_merge_unfiled``
    #: in the SAME transaction. At most ONE per plan (a plan files at most one entity_merge
    #: item). ``None`` whenever the flag is off, the pair filed, or the plan does not mint a
    #: reviewed provisional at all.
    unfiled_pair: dict | None = None
    #: OI-547 (session 118): unfiled records RE-POINTED onto this plan by the cross-language
    #: coalesce (``_coalesce_cross_language_mints``) — each a sibling plan's would-have-been
    #: ``entity_merge`` ref whose right side now names THIS plan's entity. Kept apart from
    #: ``unfiled_pair`` so that slot stays "at most one per plan"; ``_mint_entity`` promotes them
    #: on a collapse exactly like ``unfiled_pair`` and ``_commit`` step 6b ledgers them.
    coalesced_unfiled: list[dict] = field(default_factory=list)
    #: K3 lane L2 (DESIGN-KG 1.2, 1.5.1; [graph].enabled on ONLY, else None): the row's standing at mint ('holder' for a
    #: surface every staged record of the document marks generic: no vector, no identifier, no alias row; None = no rule
    #: has read it yet), and the J-K name key its alias row carries (THE ALIAS RULE, CONTRACT-K3 3.8). Lever off: both
    #: None and the row is today's.
    standing: str | None = None
    name_key: str | None = None


def _plane_from_hint(plane_hint: str | None) -> str:
    return "reference" if plane_hint == "reference" else "instance"


def _surface_key(surface: str, language: str) -> tuple[str, str]:
    """The ``(surface, language)`` entity-plan key.

    session 44 / D-IMPL-197 (a)(1): the surface is whitespace-cleaned HERE, in the one place
    every producer and consumer of a plan key goes through, so a truncated extractor spelling
    ("Первый запуск ракеты с ") can neither fork a plan nor miss the plan it belongs to. The
    staged claim rows keep the raw ``entity_surface`` (extract owns that column), so the
    commit-phase lookups MUST build their key with this helper too.
    """
    return (clean_mint_surface(surface).casefold(), language)


def _bound_name(
    entity_id,
    candidates: list[Candidate],
    top_names: list[str],
    picked,
    picked_names: list[str],
) -> str | None:
    """A6 / OI-170: the bound entity's canonical name AT BIND TIME, or ``None``.

    Both name lists are already in hand for the pre-accept hook, so this costs no read. It
    answers only for the entity actually bound: a dedup path binds a PRIOR provisional whose
    name nobody fetched, and guessing there would be worse than the join fallback — the census
    writes null and re-joins ``km.entities``, which is exactly today's behaviour.
    """
    if entity_id is None:
        return None
    if candidates and str(candidates[0].entity_id) == str(entity_id) and top_names:
        return top_names[0]
    if picked is not None and str(picked) == str(entity_id) and picked_names:
        return picked_names[0]
    return None


def _plan_entity(
    conn,
    cfg: dict,
    llm,
    *,
    surface: str,
    context: str,
    language: str,
    identifiers: dict,
    extraction_conf: float,
    plane_hint: str | None,
    entity_type: str,
    embedding: list[float],
    doc_id: UUID | None = None,
    chunk_id: UUID | None = None,
    claim_id: str | None = None,
    binding_identifiers: dict | None = None,
    release_read_txn: Callable[[], None] | None = None,
    disambig_log: list[dict] | None = None,
) -> EntityPlan:
    """Build the resolution :class:`EntityPlan` for one surface (reads + optional LLM).

    ``doc_id`` / ``chunk_id`` / ``claim_id`` are a representative provenance triple threaded
    into the pinned ``entity_provisional`` review-item ref (Fixed interfaces; producers
    Tasks 7/9/10/11, consumer Task 12). Ad-hoc callers (``resolve_entity``) leave them None.

    ``identifiers`` is the full metadata harvest — what gets STORED on a mint. session-16b
    splits that from ``binding_identifiers``, the (surface-scoped, allowlisted) subset the
    hard-id arm may probe. ``None`` derives it from the surface, so single-surface callers
    (``resolve_entity`` → eval adapters, ``eval/tools/resolver_tuning.py``) get the guarded
    behaviour without changing their call.
    """
    # session 44 / D-IMPL-197 (a)(1): clean ONCE at the path entry (amendment S4, extended to
    # resolve by review). Everything below — the plan key, block_candidates, the AC-5/divert
    # dedup lookups, every audit/review ref, the mint name and the alias row — then sees the
    # SAME cleaned string, so raw-vs-cleaned skew is impossible. Idempotent: the batch prep
    # path already cleaned it.
    surface = clean_mint_surface(surface)
    key = _surface_key(surface, language)
    entity_class = _plane_from_hint(plane_hint)
    # session 44 / D-IMPL-197 (a)(1): whitespace hygiene at the mint site (cert-1 FM #4).
    description = clean_surface(context)[:2000]
    rv = resolver_version(cfg)

    def _bind_row(entity_id, decision_path, candidates_=(), **kw) -> dict:
        """OI-151: the audit row for a no-review BIND. Built in PREPARE, written inside the
        commit transaction with everything else this plan does (one-transaction guarantee)."""
        return {
            "action": BIND_ACTION,
            "ref": build_bind_audit_ref(
                producer="resolve",
                entity_id=entity_id,
                surface=surface,
                language=language,
                decision_path=decision_path,
                candidates=list(candidates_),
                cfg=cfg,
                doc_id=doc_id,
                chunk_id=chunk_id,
                resolver_version=rv,
                **kw,
            ),
        }

    # 1. Hard-identifier match wins outright (Design §5.2 strongest arm) — but ONLY where the surface
    #    and a name of ONE entity are the same standard's number and nothing else (OI-1399).
    #    Anything else takes the fully-guarded path below.
    if binding_identifiers is None:
        binding_identifiers = harvest_binding_identifiers(surface)
    declined: list[dict] = []
    match = hard_id_match(conn, surface, declined=declined)
    hard, hard_audit = hard_id_guard(conn, surface=surface, match=match, declined=declined)
    # Every audit row this plan owes, accumulated across the arms below and written in commit.
    # The hard-id arm's own rows (path A, D-IMPL-114) seed it; paths B–G append `resolver.bind`.
    audit: list[dict] = list(hard_audit)
    if hard is not None:
        return EntityPlan(
            key=key,
            surface=surface,
            language=language,
            context=context,
            entity_id=hard,
            is_mint=False,
            status="active",
            entity_class=entity_class,
            entity_type=entity_type,
            identifiers=identifiers,
            description=description,
            embedding=embedding,
            audit_rows=audit,
        )

    # 1b. 2a — cross-script EXACT-equality auto-bind (session-39 Package 2 lever 2a).
    #     Placement is fixed by the contract: AFTER the hard-id arm (which is strictly stronger
    #     evidence) and BEFORE blocking/decide, so a token-equal transliteration binds instead of
    #     minting a provisional + filing an entity_merge item a human must adjudicate. The probe
    #     reads the alias registry directly — never `block_candidates` output — so the salted
    #     candidate tiebreak (OI-151) cannot move its answer. Flag-off ⇒ zero reads.
    #     `translit_bind_dry_run` runs the probe and AUDITS the would-bind without changing the
    #     resolution: that is the validation instrument, not a half-enabled feature.
    if translit_bind_enabled(cfg):
        tb = probe_translit_bind(
            conn, cfg, surface=surface, language=language, identifiers=binding_identifiers
        )
        dry = translit_bind_dry_run(cfg)
        if tb.entity_id is not None:
            audit.append(
                translit_bind_audit_row(
                    tb,
                    producer="resolve",
                    surface=surface,
                    language=language,
                    dry_run=dry,
                    doc_id=doc_id,
                    chunk_id=chunk_id,
                    resolver_version=rv,
                )
            )
            if not dry:
                return EntityPlan(
                    key=key,
                    surface=surface,
                    language=language,
                    context=context,
                    entity_id=tb.entity_id,
                    is_mint=False,
                    status=tb.matched_entity_status or "active",
                    entity_class=entity_class,
                    entity_type=entity_type,
                    identifiers=identifiers,
                    description=description,
                    embedding=embedding,
                    decision_path=TRANSLIT_BIND_PATH,
                    audit_rows=audit,
                )
        elif tb.decline_reason is not None:
            # OI-29: a DECLINE that only logs is invisible. Audited with the bind vocabulary so
            # "what did 2a refuse, and what would it have bound into" is one query.
            audit.append(
                translit_decline_audit_row(
                    tb,
                    producer="resolve",
                    surface=surface,
                    language=language,
                    doc_id=doc_id,
                    chunk_id=chunk_id,
                    resolver_version=rv,
                )
            )

    # 2. Blocking + decide bands.
    candidates = block_candidates(
        conn, cfg, llm, surface=surface, context=context, language=language, embedding=embedding
    )
    # OI-170: the single-accept branch can only ever bind candidates[0], so its forms +
    # identifiers are the only veto input the pre-accept hook needs. One extra row read per
    # surface-with-candidates, in the same transaction as the rest of the stage.
    top_names, top_identifiers = (
        entity_forms(conn, candidates[0].entity_id) if candidates else ([], {})
    )
    decision = decide(
        candidates,
        cfg,
        surface=surface,
        candidate_names=top_names,
        candidate_identifiers=top_identifiers,
    )
    llm_pick_index: int | None = None
    # A6 / OI-170: the entity's canonical name AT BIND TIME, for the census's `target_name`.
    # No new read — `top_names` / `picked_names` are already in hand for the pre-accept hook,
    # and `entity_forms` returns canonical_name first. Stamped ONLY on the two hooked paths
    # (the only ones that can merge two DIFFERENT surfaces); everything else writes null and
    # the census falls back to the live entities join, which is today's behaviour.
    picked: UUID | None = None
    picked_names: list[str] = []
    if decision.path in VETO_PATHS:
        # OI-170 / OI-156: the DECLINE is audited with the same vocabulary the bind would have
        # used, plus the candidate FORM that triggered it — so "what did the resolver refuse,
        # and what would it have merged into" is one query, not a re-join (§4.1's census had
        # to reconstruct exactly this).
        audit.append(
            build_veto_audit_row(
                decision,
                producer="resolve",
                entity_id=candidates[0].entity_id,
                surface=surface,
                language=language,
                candidates=candidates,
                cfg=cfg,
                doc_id=doc_id,
                chunk_id=chunk_id,
                resolver_version=rv,
            )
        )
    if decision.path == "section_label_divert":
        # T7 condition 2(ii): `Appendix B.1` and friends never bind and never mint active. The
        # DECLINE is audited with the same vocabulary a bind would have used, so "what did the
        # resolver refuse, and what would it have merged into" is one query.
        audit.append(
            {
                "action": SECTION_LABEL_ACTION,
                "ref": build_bind_audit_ref(
                    producer="resolve",
                    entity_id=candidates[0].entity_id if candidates else None,
                    surface=surface,
                    language=language,
                    decision_path=decision.path,
                    candidates=candidates,
                    cfg=cfg,
                    doc_id=doc_id,
                    chunk_id=chunk_id,
                    resolver_version=rv,
                    veto_reason=decision.veto_reason,
                ),
            }
        )
    if decision.needs_llm:
        top = candidates[: int(cfg_value(cfg, "resolution.disambiguation_max_candidates"))]
        # OI-239 residual: reads and model calls INTERLEAVE on this path, so the release is
        # threaded down to the model call itself rather than fired once per prepare.
        picked = _disambiguate(
            conn,
            cfg,
            llm,
            surface,
            context,
            top,
            release_read_txn=release_read_txn,
            log=disambig_log,
        )
        # OI-156: the LLM's pick is only membership-checked, which is how ALL FIVE smoke false
        # merges bound. Compare year tokens against the picked entity's own names before
        # accepting it; a mismatch/asymmetry downgrades to provisional+review (never a bind).
        picked_names, picked_identifiers = (
            entity_forms(conn, picked) if picked is not None else ([], {})
        )
        decision = decide_with_llm(
            candidates,
            picked,
            cfg,
            surface=surface,
            picked_names=picked_names,
            picked_identifiers=picked_identifiers,
        )
        if _decide_hooks.collecting_now():
            # Session 143 lane s143-d3rec2 (R-143-61): the recorded call's POST-GUARD outcome (bound / vetoed by which
            # guard / new) onto the row _disambiguate noted; d3 decides nothing, nothing here is read back.
            _decide_hooks.note_disambig_post_guard(decision_path=decision.path)
        if picked is not None:
            llm_pick_index = next(
                (i for i, c in enumerate(candidates, start=1) if c.entity_id == picked), None
            )
        if decision.path in VETO_PATHS:
            audit.append(
                build_veto_audit_row(
                    decision,
                    producer="resolve",
                    entity_id=picked,  # the entity we REFUSED to bind to
                    surface=surface,
                    language=language,
                    candidates=candidates,
                    cfg=cfg,
                    doc_id=doc_id,
                    chunk_id=chunk_id,
                    resolver_version=rv,
                    llm_pick_index=llm_pick_index,
                )
            )

    # 2b. AC-5 dedup: if this decision would MINT but a prior pass already resolver-minted a
    # provisional for the exact surface+language, resolve to it (byte-stable re-drain, T7-DA-3).
    # EXCEPT an OI-17 homonym divert (homonym_divert): the collision target may itself be a prior
    # resolver-minted provisional, and swallowing the divert into it would silently re-merge the
    # homonym (the exact false-merge the guard exists to prevent) — so the divert bypasses dedup.
    if decision.action in ("mint", "mint_provisional_review") and not decision.homonym_divert:
        dedup_match: list[str] = []
        prior = _existing_provisional_mint(conn, surface, language, match=dedup_match)
        if prior is not None:
            return EntityPlan(
                key=key,
                surface=surface,
                language=language,
                context=context,
                entity_id=prior,
                is_mint=False,
                status="provisional",
                entity_class=entity_class,
                entity_type=entity_type,
                identifiers=identifiers,
                description=description,
                embedding=embedding,
                decision_path="provisional_dedup",
                audit_rows=[
                    *audit,
                    stamp_dedup_match(
                        _bind_row(prior, "provisional_dedup", candidates), dedup_match
                    ),
                ],
            )

    # 2c. Divert-dedup (OI-110 C3): a homonym divert bypasses AC-5 above (it must not be swallowed
    # into a prior provisional), so re-encounters would otherwise re-mint a fresh provisional each
    # time (a 3-4-copy runaway). Reuse the provisional a PRIOR divert already minted for the same
    # (surface, left_entity_id) — capping the homonym family at 2 without re-merging it.
    if decision.homonym_divert:
        # OI-151: on an `llm_accept_veto` divert the refused entity is the disambiguator's pick,
        # not candidates[0]; keying on candidates[0] would miss the prior divert's review item
        # (which names the pick) and re-mint a fresh provisional on every re-encounter.
        divert_match: list[str] = []
        prior_divert = existing_divert_mint(
            conn,
            surface,
            language,
            decision.divert_left_entity_id or candidates[0].entity_id,
            match=divert_match,
        )
        if prior_divert is not None:
            return EntityPlan(
                key=key,
                surface=surface,
                language=language,
                context=context,
                entity_id=prior_divert,
                is_mint=False,
                status="provisional",
                entity_class=entity_class,
                entity_type=entity_type,
                identifiers=identifiers,
                description=description,
                embedding=embedding,
                decision_path="divert_dedup",
                audit_rows=[
                    *audit,
                    stamp_dedup_match(
                        _bind_row(prior_divert, "divert_dedup", candidates), divert_match
                    ),
                ],
            )

    left_claim_count = _left_claim_count(conn, candidates, decision.divert_left_entity_id)
    plan = _plan_from_decision(
        decision,
        candidates,
        key=key,
        surface=surface,
        language=language,
        context=context,
        entity_class=entity_class,
        entity_type=entity_type,
        identifiers=identifiers,
        description=description,
        embedding=embedding,
        extraction_conf=extraction_conf,
        cfg=cfg,
        doc_id=doc_id,
        chunk_id=chunk_id,
        claim_id=claim_id,
        resolver_version=rv,
        left_claim_count=left_claim_count,
    )
    plan.audit_rows.extend(audit)
    if not plan.is_mint:
        # OI-151 paths B/C (single-candidate accept) and D (LLM pick) — the binds that wrote
        # nothing at all before. `decision.path` distinguishes them: 'resolve' vs 'two_high_llm'.
        plan.audit_rows.append(
            _bind_row(
                plan.entity_id,
                decision.path,
                candidates,
                llm_pick_index=llm_pick_index,
                target_name=_bound_name(
                    plan.entity_id, candidates, top_names, picked, picked_names
                ),
            )
        )
    return plan


def _disambiguate(
    conn,
    cfg,
    llm,
    surface: str,
    context: str,
    top: list[Candidate],
    *,
    release_read_txn: Callable[[], None] | None = None,
    log: list[dict] | None = None,
) -> UUID | None:
    """Fetch candidate display rows, ask the LLM, parse the pick.

    ``log`` (OI-487 lane Q2, S10): an OUT-parameter; one ``{"outcome", "reply"?}`` entry is
    appended per call (``pick`` / ``new`` / ``unparsed`` / ``empty``) and the resolve stage
    persists the per-document summary as a ``resolver.disambiguator`` audit row.

    Output budget: ``[resolution].llm_max_tokens`` (default
    ``_DISAMBIG_MAX_TOKENS_DEFAULT``) is passed EXPLICITLY. Without it the call inherits
    ``llm.generate``'s 1024 default — an implicit budget on a prompt that mandates one
    3-5-token line.

    A tight cap is not free: on ``finish_reason == 'length'`` with empty content
    ``llm.generate`` retries ONCE at 2x and then raises ``LLMEmptyAnswer`` (D-IMPL-13),
    which unguarded would fail the whole resolve stage over one ambiguous surface. We
    catch it and return ``None`` — the same outcome as a ``NEW`` reply, i.e. mint rather
    than merge (invariant 4, split over merge). A model that cannot answer must never be
    read as agreement to merge.
    """
    ids = [c.entity_id for c in top]
    rows = {
        r.entity_id: r
        for r in conn.execute(
            text(
                "SELECT entity_id, canonical_name, entity_type, description "
                "FROM km.entities WHERE entity_id = ANY(:ids)"
            ),
            {"ids": ids},
        ).all()
    }
    disp = [
        {
            "canonical_name": rows[i].canonical_name if i in rows else str(i),
            "entity_type": rows[i].entity_type if i in rows else "",
            "description": rows[i].description if i in rows else "",
        }
        for i in ids
    ]
    # OI-239 residual (the D-IMPL-205 class): the display-row SELECT above autobegins a
    # transaction on `conn`, and `llm.generate` below is a GATEWAY call that can sit in a queue
    # far longer than Postgres' idle_in_transaction_session_timeout (10 min,
    # deploy/postgres/km.conf:123) — which terminates the backend, so the NEXT read
    # (`entity_forms` on the pick, back in `_plan_entity`) or the owner's
    # `with get_engine().connect()` exit raises IdleInTransactionSessionTimeout. The hook lives
    # HERE, after that read, and not at the call site: releasing before `_disambiguate` would
    # leave the transaction this SELECT autobegins idle across exactly the same generate.
    # Idempotent by construction — the owner's hook is a no-op when nothing is open.
    if release_read_txn is not None:
        release_read_txn()
    global disambiguator_empty_count
    choice_body = (
        {"structured_outputs": {"choice": disambiguator_choices(len(ids))}}
        if disambiguator_choice_enabled(cfg)
        else {}
    )
    try:
        reply = llm.generate(
            render_disambiguator_call(surface, context, disp),
            model=generate_model(cfg),
            max_tokens=int(
                cfg_value(cfg, "resolution.llm_max_tokens", default=_DISAMBIG_MAX_TOKENS_DEFAULT)
            ),
            # Owner ruling 2026-09-14: a 64-token SAME/NEW/candidate-id verdict has no room
            # for a reasoning trace, and the serves think by default (km.common.llm
            # .thinking_kwargs). Without this every disambiguation would raise LLMEmptyAnswer,
            # be counted as an empty answer and fall to NEW — fail-safe under split-over-merge,
            # but a non-reading dressed as a decision. Claim-plane, so it runs on BOTH serves.
            # OI-487 lane Q2 (S10): + the closed choice, ONLY under [claims].disambiguator_choice.
            extra_body={**thinking_kwargs(False), **choice_body},
        )
    except LLMEmptyAnswer:
        disambiguator_empty_count += 1
        # OI-1188 G2 (D-1696): the surface by its LENGTH, never its text (the journal is outside every store; no
        # hash: a short name could be recovered from one by enumeration)
        logger.warning(
            "disambiguator: empty answer for a surface (%d chars; %d candidates) → NEW (split-over-merge); "
            "if this recurs, raise [resolution].llm_max_tokens",
            len(surface),
            len(ids),
        )
        if log is not None:
            log.append({"outcome": "empty"})
        if _decide_hooks.collecting_now():
            # Session 143 lane s143-d3rec (R-143-11): RECORD d3 beside production; decides nothing.
            _decide_hooks.note_disambig(
                surface=surface,
                context=context,
                candidates=disp,
                candidate_ids=ids,
                outcome="empty",
                pick_index=None,
            )
        return None
    pick = parse_disambiguator_pick(reply, ids)
    if log is not None:
        _, outcome = classify_disambiguator_reply(reply, ids)
        entry: dict = {"outcome": outcome}
        if outcome == "unparsed":
            entry["reply"] = (reply or "")[:DISAMBIG_EXAMPLE_CHARS]
        log.append(entry)
    if _decide_hooks.collecting_now():
        # Session 143 lane s143-d3rec (R-143-11): RECORD d3 beside production's pick; d3 decides nothing. A
        # ContextVar read when no recorder is active (every lever off): no statement, no change to the pick.
        _, d_outcome = classify_disambiguator_reply(reply, ids)
        _decide_hooks.note_disambig(
            surface=surface,
            context=context,
            candidates=disp,
            candidate_ids=ids,
            outcome=d_outcome,
            pick_index=ids.index(pick) if pick is not None and pick in ids else None,
        )
    return pick


#: OI-156: the picked entity's own names — ``canonical_name`` + every alias — the only inputs the
#: year-token veto compares the incoming surface against. One row, one query, on the caller's
#: connection (prepare-phase read, no writes).
def _picked_names(conn, entity_id: UUID) -> list[str]:
    """canonical_name + aliases of the disambiguator's pick (empty = unassessable → no veto)."""
    return entity_forms(conn, entity_id)[0]


def _left_claim_count(conn, candidates: list[Candidate], left_entity_id=None) -> int:
    """claim_count of the merge-left entity — the OI-110 entity_merge impact weight (0 if none).

    OI-151: on an `llm_accept_veto` divert the left is the refused pick, not candidates[0];
    pass `left_entity_id` so impact weighs the entity the ref actually names.
    """
    if left_entity_id is None:
        if not candidates:
            return 0
        left_entity_id = candidates[0].entity_id
    row = conn.execute(
        text("SELECT claim_count FROM km.entities WHERE entity_id = :e"),
        {"e": left_entity_id},
    ).first()
    return int(row.claim_count) if row is not None else 0


def _plan_from_decision(
    decision: Decision,
    candidates: list[Candidate],
    *,
    key,
    surface,
    language,
    context,
    entity_class,
    entity_type,
    identifiers,
    description,
    embedding,
    extraction_conf,
    cfg,
    doc_id=None,
    chunk_id=None,
    claim_id=None,
    resolver_version: str = "",
    left_claim_count: int = 0,
) -> EntityPlan:
    # dict[str, Any]: the shared EntityPlan kwargs are heterogeneous (tuple/str/dict/list) and are
    # splatted as **base below — an inferred value-union would type-check every field against it.
    base: dict[str, Any] = dict(
        key=key,
        surface=surface,
        language=language,
        context=context,
        entity_class=entity_class,
        entity_type=entity_type,
        identifiers=identifiers,
        description=description,
        embedding=embedding,
        decision_path=decision.path,
    )
    if decision.action == "resolve":
        if decision.entity_id is None:
            # decide()/decide_with_llm() set entity_id on EVERY 'resolve' action (Decision
            # contract). Fail loud rather than mint a plan with a null target that would only
            # surface as an FK/NOT NULL violation deep in the commit transaction.
            raise ValueError(f"resolve decision without entity_id (path={decision.path!r})")
        return EntityPlan(entity_id=decision.entity_id, is_mint=False, status="active", **base)

    new_id = uuid.uuid4()
    provisional_conf_max = float(cfg_value(cfg, "resolution.provisional_conf_max"))

    if decision.action == "mint":
        # No / rejected candidates. Low-confidence mints go provisional + entity_provisional
        # review item (M5); confident mints are active with no review. T7-2(ii)'s
        # `force_provisional` overrides the confidence read: a document-structure label is never
        # born active, however confidently the extractor asserted it.
        low_conf = extraction_conf < provisional_conf_max or decision.force_provisional
        plan = EntityPlan(
            entity_id=new_id,
            is_mint=True,
            status="provisional" if low_conf else "active",
            mint_audit_action="resolver.mint_provisional" if low_conf else "resolver.mint",
            **base,
        )
        if low_conf:
            plan.review_items.append(
                {
                    "kind": "entity_provisional",
                    "ref": {
                        "entity_id": str(new_id),
                        "surface": surface,
                        "language": language,
                        "doc_id": str(doc_id) if doc_id is not None else None,
                        "chunk_id": str(chunk_id) if chunk_id is not None else None,
                        "claim_id": claim_id,
                        "score": None,
                        "candidates": [
                            # _finite: an unfiltered cosine reaching Candidate.score must not
                            # be able to abort the stage on the jsonb INSERT (OI-159 class).
                            {"entity_id": str(c.entity_id), "score": _finite(c.score)}
                            for c in candidates
                        ],
                    },
                }
            )
        return plan

    # mint_provisional_review — middle band OR llm-NEW with ≥2 high candidates: mint a
    # PROVISIONAL entity + entity_merge review item against the top candidate (M5); the
    # accept path merges the provisional INTO the candidate. NEVER auto-merge.
    # OI-151: on an `llm_accept_veto` divert `left` must be the entity the guard REFUSED (the
    # disambiguator's pick), so ref.left_entity_id agrees with the divert-dedup key above and the
    # item names an entity a human actually assessed. The pick always came from `candidates`, so
    # the fallback is unreachable in practice — it keeps the arm total rather than raising.
    top = candidates[0]
    if decision.divert_left_entity_id is not None:
        top = next(
            (c for c in candidates if c.entity_id == decision.divert_left_entity_id), candidates[0]
        )
    plan = EntityPlan(
        entity_id=new_id,
        is_mint=True,
        status="provisional",
        mint_audit_action="resolver.mint_provisional",
        **base,
    )
    ref = build_entity_merge_ref(
        producer="resolve",
        left=top,
        right_entity_id=new_id,
        surface=surface,
        language=language,
        decision=decision,
        candidates=candidates,
        cfg=cfg,
        doc_id=doc_id,
        chunk_id=chunk_id,
        resolver_version=resolver_version,
        evidence=None,
    )
    impact = entity_merge_impact(left_claim_count)
    # Package 3 (session 39): file on EVIDENCE. THE fork — one site, one shared predicate, no
    # third outcome, which is what makes the exact-count invariant (mint_provisional_review
    # decisions that reach here = filed items + ledger rows, per doc) hold structurally.
    # Flag off => verdict.file is always True and this is byte-identical to the pre-P3 path.
    # The provisional entity is minted EITHER WAY; only the review ITEM is suppressed, and the
    # full ref is carried to the ledger so no evidence is destroyed (MF-2).
    verdict = should_file_entity_merge(decision, top, left_claim_count, cfg)
    if verdict.file:
        plan.review_items.append({"kind": "entity_merge", "ref": ref, "impact": impact})
    else:
        plan.unfiled_pair = unfiled_record(
            producer="resolve",
            ref=ref,
            impact=impact,
            predicate=verdict.predicate,
            decision_path=decision.path,
        )
    return plan


# ---------------------------------------------------------------------------
# execution (commit-phase writes)
# ---------------------------------------------------------------------------


def _mint_entity(conn, plan: EntityPlan, rv: str) -> None:
    """Mint the entity for a fresh-mint plan (no-op for a matched/redirected plan).

    Split from the alias upsert so the batched commit path (:func:`_commit`) can mint
    EVERY entity before inserting ANY alias — a cross-language coalesced plan
    (``is_mint=False``) points its alias at another plan's *fresh* mint, and that
    canonical plan may be ordered after the redirected sibling, which would insert an
    alias before its entity exists (``entity_aliases_entity_id_fkey`` violation)."""
    if not plan.is_mint:
        return
    # plan.surface is cleaned at the _plan_entity path entry (session 44 / D-IMPL-197 (a)(1)).
    mint_name = plan.surface  # as the documents write it, in every script (OI-1395)
    # OI-110 C5 embedding-collapse canary — probe BEFORE the INSERT (so it does not match this row). A holder (K3, H-3)
    # has no vector: nothing to probe.
    collapse_twin = (
        _detect_embedding_collapse(conn, plan.embedding, mint_name, plan.entity_id)
        if plan.embedding
        else None
    )
    conn.execute(
        text(
            "INSERT INTO km.entities "
            "  (entity_id, canonical_name, entity_class, entity_type, description, "
            "   description_embedding, identifiers, status, claim_count, resolver_version, standing) "
            "VALUES (:id, :name, CAST(:cls AS km.plane), :etype, :desc, "
            "        CAST(:emb AS vector), CAST(:ids AS jsonb), :status, 0, :rv, :standing) "
            "ON CONFLICT (entity_id) DO NOTHING"
        ),
        {
            "id": plan.entity_id,
            "name": mint_name,
            "cls": plan.entity_class,
            "etype": plan.entity_type,
            "desc": plan.description,
            "emb": _vector_literal(plan.embedding) if plan.embedding else None,
            "ids": json.dumps(plan.identifiers),
            "status": plan.status,
            "rv": rv,
            # K3 lane L2: NULL with [graph].enabled off (every row of today's store), 'holder' for a holder (1.2)
            "standing": plan.standing,
        },
    )
    if collapse_twin is not None:
        _audit(
            conn,
            "resolver",
            "entity.embedding_collapse",
            {
                "new_entity_id": str(plan.entity_id),
                "twin_entity_id": str(collapse_twin["entity_id"]),
                "surface": plan.surface,
                "twin_name": collapse_twin["canonical_name"],
            },
        )
        for item in plan.review_items:
            if item.get("kind") == "entity_merge":
                item["ref"]["embedding_collapse"] = True
        # Package 3 (MJ-1): PROMOTE a dropped pair back to a filed item when the collapse canary
        # fires. Collapse is only knowable at COMMIT (the probe needs the neighbourhood), so this
        # is an ordering rule, not a predicate clause — and without it the canary's *reviewed*
        # channel would silently disappear for exactly the pairs the predicate drops (the audit
        # row above survives either way, but nobody reads it). `_mint_entity` runs in step 2 of
        # `_commit`, BEFORE the step-6 ledger write, so the promotion is always settled first.
        #
        # OI-547: the same promotion covers records the cross-language coalesce re-pointed onto
        # this plan (``coalesced_unfiled``). A record stamped ``superseded_by_filed`` is NEVER
        # promoted: a sibling's FILED item already names the same (this entity, left) pair, so
        # promoting it would put a SECOND open item on the queue for one pair. It still reaches
        # the ledger (its own decision's outcome) — only the promotion is skipped.
        if plan.unfiled_pair is not None:
            ref = plan.unfiled_pair["ref"]
            ref["embedding_collapse"] = True
            if "superseded_by_filed" not in ref:
                ref["filing_promoted"] = "embedding_collapse"
                plan.review_items.append(
                    {"kind": "entity_merge", "ref": ref, "impact": plan.unfiled_pair["impact"]}
                )
                plan.unfiled_pair = None
        kept: list[dict] = []
        for rec in plan.coalesced_unfiled:
            ref = rec["ref"]
            ref["embedding_collapse"] = True
            if "superseded_by_filed" in ref:
                kept.append(rec)
                continue
            ref["filing_promoted"] = "embedding_collapse"
            plan.review_items.append({"kind": "entity_merge", "ref": ref, "impact": rec["impact"]})
        plan.coalesced_unfiled = kept


def _detect_embedding_collapse(conn, embedding, mint_name, entity_id) -> dict | None:
    """OI-110 C5 collapse canary — see :func:`km.claims.entity_dedup.detect_embedding_collapse`,
    which owns the SQL for BOTH mint producers (this stage and ``relate``) so it cannot fork."""
    return detect_embedding_collapse(
        conn,
        vector_literal=_vector_literal(embedding) if embedding else None,
        name=mint_name,
        entity_id=entity_id,
    )


def _upsert_alias(conn, plan: EntityPlan, rv: str) -> bool:
    """Upsert the (entity_id, alias) row for a plan. The entity MUST already be minted
    (own mint, a redirected canonical's mint, or a pre-existing matched entity).

    Returns True when the row was INSERTED (rather than bumping ``seen_count``) — the 2a bind
    ledger records it, because alias hygiene on an unbind depends on whether that bind is what
    put the alias there (``xmax = 0`` is the standard "this tuple is a fresh insert" test).
    """
    # K3 lane L2 (H-2): a holder has no alias row.
    if plan.standing == "holder":
        return False
    # plan.surface is cleaned at the _plan_entity path entry (session 44 / D-IMPL-197 (a)(1)),
    # so the alias row, both translit forms and the dedup lookups all see the same string.
    cyr = has_cyrillic(plan.surface)
    translit = gost_779b(plan.surface) if cyr else None  # GOST — lossless, for finding
    translit_en = bgn_pcgn(plan.surface) if cyr else None  # BGN/PCGN — probe-side only (OI-71)
    # B5 (session 101): tone-less pinyin of a HAN surface, NULL for everything else. THIS is the
    # writer the zh rehearsal's aliases come through — the resolve stage mints them, not relate —
    # so a five-column statement here would have left the `pinyin` blocking arm blind to the whole
    # rehearsal. Every writer of km.entity_aliases in `src/km` + `eval/tools` names the column, and
    # `tests/unit/claims/test_pinyin_alias.py::test_every_alias_writer_names_the_pinyin_column`
    # enumerates them so a sixth must join.
    pinyin = han_pinyin(plan.surface)
    # Farsi FA-B4 (migration 0070): the folded blocking key + the Persian romanisation, both NULL
    # unless the plan's language is 'fa' and the surface carries an Arabic letter.
    fa_cols = fa_alias_columns(plan.surface, plan.language)
    created = conn.execute(
        text(
            "INSERT INTO km.entity_aliases "
            "  (entity_id, alias, language, alias_translit, alias_translit_en, "
            "   alias_translit_pinyin, alias_key_fa, alias_translit_fa, seen_count, "
            "   resolver_version, name_key) "
            "VALUES (:e, :a, :l, :t, :te, :p, :kfa, :tfa, 1, :rv, :nk) "
            "ON CONFLICT (entity_id, alias) DO UPDATE "
            "  SET seen_count = km.entity_aliases.seen_count + 1, "
            # K3 lane L2 (CONTRACT-K3 3.8 THE ALIAS RULE): an empty key is filled, a key is never changed; NULL with
            # [graph].enabled off, so the row is today's
            "      name_key = COALESCE(km.entity_aliases.name_key, EXCLUDED.name_key) "
            "RETURNING (xmax = 0) AS inserted"
        ),
        {
            "e": plan.entity_id,
            "a": plan.surface,
            "l": plan.language,
            "t": translit,
            "te": translit_en,
            "p": pinyin,
            "kfa": fa_cols["key_fa"],
            "tfa": fa_cols["translit_fa"],
            "rv": rv,
            "nk": plan.name_key,
        },
    ).first()
    return bool(created.inserted) if created is not None else False


def _fill_translit_ledger(conn, plan: EntityPlan, row: dict, doc_id, alias_created: bool) -> None:
    """Complete a 2a bind ledger ref at COMMIT time (§2.3 of the plan): whether this bind
    created the alias row, and how many claims it bound. Claim ids themselves are NOT copied
    into the ref (unbounded) — they are enumerable by exactly the predicate used here, which is
    what ``unbind_translit`` re-runs."""
    if row["action"] not in (TRANSLIT_BIND_ACTION, TRANSLIT_BIND_DRYRUN_ACTION):
        return
    row["ref"]["alias_created"] = alias_created
    row["ref"]["bound_claim_count"] = conn.execute(
        text(
            "SELECT count(*) FROM km.claims "
            " WHERE resolution_path = :p AND entity_id = :e AND doc_id = :d "
            # entity_surface is stored RAW by extract; plan.surface is cleaned (D-IMPL-197
            # (a)(1)) — normalize the column so both sides of the comparison agree.
            f"   AND lower({sql_clean_mint_surface('entity_surface')}) = lower(:s)"
        ),
        {"p": TRANSLIT_BIND_PATH, "e": plan.entity_id, "d": doc_id, "s": plan.surface},
    ).scalar_one()


def _mint_audit_ref(plan: EntityPlan, *, doc_id=None, rv: str = "") -> dict:
    """OI-150: the mint audit ref. ``entity_id``/``surface`` are the pre-existing keys (legacy
    readers key off them); everything else answers "who minted me, when, and on what evidence"
    without a re-derivation from claim text."""
    return build_mint_audit_ref(
        producer="resolve",
        entity_id=plan.entity_id,
        surface=plan.surface,
        language=plan.language,
        status=plan.status,
        canonical_name=plan.surface,
        decision_path=plan.decision_path,
        doc_id=doc_id,
        evidence=plan.context,
        resolver_version=rv,
        coalesced_surfaces=plan.mint_audit_extra.get("coalesced_surfaces"),
    )


def _execute_entity_plan(conn, plan: EntityPlan, rv: str) -> UUID:
    """Mint (if needed) + upsert the alias for ONE plan; returns the entity_id.

    Single-plan entry point (:func:`resolve_entity`). The batched :func:`_commit` path
    does NOT call this — it mints all entities before any alias (see the ordering note
    in :func:`_mint_entity`)."""
    _mint_entity(conn, plan, rv)
    alias_created = _upsert_alias(conn, plan, rv)
    # OI-150: the ad-hoc entry point used to mint entities with NO audit row at all (only the
    # batched _commit wrote them) — a silent contributor to the unaudited-mint census.
    if plan.mint_audit_action:
        _audit(conn, "resolver", plan.mint_audit_action, _mint_audit_ref(plan, rv=rv))
    for row in plan.audit_rows:  # hard-id arm trail + OI-151 bind rows (parity with _commit)
        _fill_translit_ledger(conn, plan, row, None, alias_created)
        _audit(conn, "resolver", row["action"], row["ref"])
    return plan.entity_id


# ---------------------------------------------------------------------------
# Attribute mint provenance (session-39 Package 1; migration 0031 columns
# km.attributes.minted_at / minted_by).
#
# MODULE CONSTANTS, deliberately not config: these strings ARE the reversal key. `minted_by`
# is what the rollback procedure enumerates on (`attributes_minted_by_idx`) and what the
# validation scorecard counts, so a config-movable value would make a recorded reversal
# un-executable. A legacy (pre-0031) row carries NULL on both columns and is never enumerated.
# ---------------------------------------------------------------------------

#: flag ON, name-shape lint PASSED → `status='canonical'`, no review item, one
#: `attribute.mint_canonical` audit row. The population a rollback reverts.
MINTED_BY_BORN_CANONICAL = "resolver:born_canonical"

#: flag ON, lint FAILED → today's `status='proposed'` + `attribute_proposal` lane, with the
#: flags in `ref['lint_flags']`. Distinct from the flag-off value so the validation can count
#: the lint's fail rate directly off the registry.
MINTED_BY_PROPOSED_LINT_FAIL = "resolver:proposed_lint_fail"

#: flag OFF → today's behaviour exactly. Stamped anyway: it is the DARK-DEPLOY MARKER, the
#: only persisted evidence that the workers are executing the deployed tree before any
#: behaviour changes (workers execute the code they LOADED, not the code on disk).
MINTED_BY_PROPOSED = "resolver:proposed"


# ---------------------------------------------------------------------------
# OI-131 — hint='new' duplicate-mint DETECTION (dark, detect-only)
#
# `hint='new'` skips the trigram arm entirely (split-over-merge for attributes), so a surface
# the extractor flags as new mints a fresh attribute row even when a trigram-near
# canonical already exists — the mechanism that produced `potency vs VX` / `potency_vs_VX` at
# similarity 1.000. The fix that does NOT violate split-over-merge or invariant 3 is to look
# anyway and FILE, never bind:
#
#   * the mint is untouched — same attribute_id, same mint status, same claim binding.
#     Turning this flag on cannot change what any claim resolves to. That is the whole design.
#     (Session-39 Package 1: the mint's status is now policy-dependent — 'canonical' for a
#     lint-passing mint under `attribute_born_canonical`, 'proposed' otherwise. The probe is
#     indifferent to which; it still only ever APPENDS an item. Under born-canonical the fresh
#     LOSER is a canonical row, which the OI-130 accept path handles by design.)
#   * a qualifying near-duplicate appends an `attribute_merge` review item a HUMAN adjudicates
#     through the OI-130 decide path.
#
# THRESHOLD PROVENANCE — `eval/reports/session-34/oi131-false-merge-bands.md`
# (`eval/tools/oi131_false_merge_bands.py`, read-only against `km` 2026-08-17):
#   * band 0.95 is the LOWEST band on the measured `hint='new'` population (the 165 session-25
#     condition-4 mints; 154 have any trigram candidate) where every SURVIVOR-tier pair holds the
#     same alphanumeric tokens in a different order/punctuation — 7/7. At 0.93 the set admits a
#     morphological variant, which is where a trigram band starts merging predicates that are not
#     the same predicate.
#   * the filing tier is SURVIVOR, NOT merely "not vetoed". Measured: `вступление в ОПЕК` /
#     `вступление в ОПЕК+` scores 1.000 and is NOT vetoed (only `symbol_delta`-flagged), and it is
#     a genuine false merge. No band can exclude it; the tier does. This producer is therefore
#     STRICTER than the nightly `attribute_twin_sweep`, which deliberately files REVIEW-CAREFULLY
#     rows into its curated queue.
# ---------------------------------------------------------------------------

#: Same SQL SHAPE as the deployed trigram arm below (`canonical_name % :s` — GIN-served by
#: `attributes_name_trgm_idx` — plus the OI-72 `status <> 'merged'` tombstone guard), widened
#: only to return the name/value_type the screen needs. The `attribute_id` tie-break is added
#: so a tie between two equally-similar incumbents files the same item on a replay.
#:
#: `suppressed` is excluded ALONGSIDE `merged` (session-39 Package 1, contract §2 M-4): a
#: merge item whose WINNER is suppressed is undecidable at `_merge_attributes`' canonical/
#: proposed guard, and filing it burns the pair's any-status dedupe slot
#: (`_EXISTING_ATTR_MERGE_ITEM_SQL`) FOREVER — the pair can never be re-filed even after the
#: winner is unsuppressed. Nothing is lost by the exclusion: the exact-match arms above bind
#: any non-merged status, so a surface matching a suppressed name simply re-binds to it
#: (Design §5.2 suppression-list semantics: bound but dark) and never reaches the probe.
_NEW_HINT_PROBE_SQL = text(
    "SELECT attribute_id, canonical_name, value_type, "
    "       similarity(canonical_name, :s) AS score "
    "FROM km.attributes WHERE canonical_name % :s AND status NOT IN ('merged', 'suppressed') "
    "ORDER BY score DESC, attribute_id LIMIT 1"
)

#: Pair-level dedupe, EITHER ordering, ANY status — the `attribute_twin_sweep`
#: `_EXISTING_ITEM_SQL` precedent (W4-3): matching only `status='open'` would re-file a pair a
#: human already REJECTED, so the rejection would never stick. Read in the SAME transaction as
#: the insert, so a re-run of the resolve stage for one document cannot double-file.
#:
#: FORWARD HOOK (session-39 Package 2, 2d site 3 — PINNED as-is by
#: `tests/unit/claims/test_dedupe_site_pins.py`): the any-status match is correct only while
#: every close on `attribute_merge` is a HUMAN one. The moment a machine-close plane reaches
#: this kind, this site and `attribute_twin_sweep._EXISTING_ITEM_SQL` (site 4) need the SAME
#: treatment site 1 got — machine closes exempt, under a cooldown + evidence-moved refile
#: condition (`km.claims.twin_sweep._EXISTING_ITEM_SQL`). Not built now, deliberately.
_EXISTING_ATTR_MERGE_ITEM_SQL = text(
    "SELECT 1 FROM km.review_items WHERE kind = 'attribute_merge' "
    "  AND ((ref->>'winner_attribute_id' = :a AND ref->>'loser_attribute_id' = :b) "
    "    OR (ref->>'winner_attribute_id' = :b AND ref->>'loser_attribute_id' = :a)) "
    "LIMIT 1"
)

#: An EXISTING `attribute_proposal` item for the same attribute — the sibling half of the
#: two-open-items hazard documented in :func:`_new_hint_merge_item`.
_SIBLING_PROPOSAL_ITEM_SQL = text(
    "SELECT item_id FROM km.review_items WHERE kind = 'attribute_proposal' "
    "  AND ref->>'attribute_id' = :a ORDER BY created_at LIMIT 1"
)


def new_hint_pair_files(
    *,
    incumbent_name: str,
    incumbent_value_type: str | None,
    surface: str,
    value_type: str | None,
    similarity: float,
    band: float,
) -> tuple[bool, TwinScreen]:
    """PURE gate for the OI-131 detect-only probe: does this pair earn a review item?

    Returns ``(files, screen)`` where ``screen`` is the OI-172 :class:`TwinScreen` (its
    ``tier``/``veto_reasons``/``review_flags``/``detail`` travel into the ref either way, so a
    future reader can see WHY a pair was not filed).

    Both conditions are necessary and were measured together
    (``eval/reports/session-34/oi131-false-merge-bands.md``):

    * ``similarity >= band`` — the band alone has a 74% known-trap rate at 0.90 on the sweep
      population, so it is never sufficient;
    * ``screen.tier == 'SURVIVOR'`` — no veto AND no advisory flag; the veto alone lets the
      ОПЕК/ОПЕК+ false pair through at similarity 1.000.

    DB-free on purpose: the threshold decision is unit-testable without a database, and the
    only thing the caller adds is the row it read.
    """
    # Local import: `attribute_merge` pulls in the merge/regen machinery, and `resolve` is
    # loaded by every worker process. The screen itself is pure.
    from km.claims.attribute_merge import screen_twin_row

    screen = screen_twin_row(
        {
            "name1": incumbent_name,
            "name2": surface,
            "value_type": incumbent_value_type,
            "value_type_loser": value_type,
        }
    )
    files = float(similarity) >= float(band) and screen.tier == "SURVIVOR"
    return files, screen


def _new_hint_merge_item(
    conn,
    cfg: dict,
    *,
    probe_row,
    minted_attribute_id: UUID,
    surface: str,
    value_type: str,
    doc_id: UUID | None,
    chunk_id: UUID | None,
    claim_id: str | None,
) -> dict | None:
    """The `attribute_merge` review item for ONE qualifying `hint='new'` mint, or None.

    Direction is :data:`DIRECTION_INCUMBENT`: the EXISTING attribute is proposed as the winner
    and the fresh mint as the loser — the opposite of the sweep's arbitrary UUID order, and the
    only defensible default here (the incumbent already carries claims; the loser is one document
    old). A reviewer may still invert it with ``swap_winner``.

    **THE TWO-OPEN-ITEMS HAZARD.** The very same mint also files an ``attribute_proposal`` item
    (the caller appends both), so ONE attribute can sit in the queue behind two open decisions
    whose outcomes interact: accepting the merge retires an attribute whose proposal is still
    pending, and accepting the proposal canonicalizes a row a merge wants to fold away. This task
    deliberately does NOT auto-resolve either at accept time — OI-130's ``_effect_attribute_merge``
    is live and changing accept semantics is a separate, reviewable change. Instead the merge item
    RECORDS its sibling so the ordering is visible:

      * ``sibling_attribute_proposal`` — the ``item_id`` of an ALREADY-PERSISTED proposal for this
        attribute, or ``None``. It is normally ``None`` and that is not a bug: the proposal for a
        fresh mint is filed in the same list, in the same transaction, and has no ``item_id`` until
        the flush — there is nothing to reference yet.

    **UNDER BORN-CANONICAL THE HAZARD SURVIVES ONLY FOR LINT-FAIL MINTS** (session-39 Package 1).
    With ``resolution.attribute_born_canonical`` ON, a lint-PASSING mint files NO
    ``attribute_proposal`` item at all, so there is no sibling and no interacting pair: the merge
    item is the only open decision, and its loser is a ``status='canonical'`` row (which the
    OI-130 accept path handles — ``api/review.py`` guard allows canonical|proposed). A lint-FAILING
    mint still files both, exactly as described above.
      * ``sibling_attribute_proposal_lookup`` — the deterministic way to find it afterwards
        (``kind='attribute_proposal' AND ref->>'attribute_id' = <loser>``). A future
        ``review_hygiene`` pass, or a reviewer, resolves the pair with this and no guessing.
    """
    similarity = float(probe_row.score)
    files, screen = new_hint_pair_files(
        incumbent_name=probe_row.canonical_name,
        incumbent_value_type=probe_row.value_type,
        surface=surface,
        value_type=value_type,
        similarity=similarity,
        band=float(cfg_value(cfg, "resolution.attribute_new_hint_band", 0.95)),
    )
    if not files:
        return None
    winner, loser = str(probe_row.attribute_id), str(minted_attribute_id)
    if conn.execute(_EXISTING_ATTR_MERGE_ITEM_SQL, {"a": winner, "b": loser}).first() is not None:
        # Defense in depth: the loser is a UUID minted microseconds ago, so a hit is only
        # possible if this stage is replaying a transaction that already filed. Cheap, and the
        # alternative (a duplicate queue row per re-run) is exactly the slot burn OI-130 warns of.
        return None
    sibling = conn.execute(_SIBLING_PROPOSAL_ITEM_SQL, {"a": loser}).scalar_one_or_none()
    ref = build_attribute_merge_ref(
        producer="resolve_new_hint",
        winner_attribute_id=winner,
        loser_attribute_id=loser,
        winner_name=probe_row.canonical_name,
        loser_name=surface,
        arm="trigram",
        direction=DIRECTION_INCUMBENT,
        similarity=similarity,
        value_type=probe_row.value_type,
        value_type_loser=value_type,
        tier=screen.tier,
        veto_reasons=screen.veto_reasons,
        review_flags=screen.review_flags,
        screen_detail=screen.detail,
        evidence={
            "doc_id": str(doc_id) if doc_id is not None else None,
            "chunk_id": str(chunk_id) if chunk_id is not None else None,
            "claim_id": claim_id,
            "band": float(cfg_value(cfg, "resolution.attribute_new_hint_band", 0.95)),
        },
    )
    # Set OUTSIDE build_attribute_merge_ref on purpose: the sweep has no sibling concept, and
    # adding a null key to its refs would change a shipped payload shape for nothing.
    ref["sibling_attribute_proposal"] = str(sibling) if sibling is not None else None
    ref["sibling_attribute_proposal_lookup"] = {
        "kind": "attribute_proposal",
        "ref.attribute_id": loser,
    }
    # `impact` orders the queue (DESC), same convention as attribute_twin_sweep.
    return {"kind": "attribute_merge", "ref": ref, "impact": ref["similarity"] or 0.0}


#: The half-space and its twin (km.claims.attribute_lint): a row minted before D-IMPL-440 may carry one in its name.
_JOINED_NAME_SQL = text(
    "SELECT attribute_id, canonical_name FROM km.attributes"
    " WHERE canonical_name ~ U&'[\\200C\\200D]'"
    " AND lower(translate(canonical_name, U&'\\200C\\200D', '')) = lower(:s) AND status <> 'merged'"
    " ORDER BY (status = 'canonical') DESC, canonical_name"
)


_JOINED_NAMES_SQL = text(
    "SELECT attribute_id, canonical_name FROM km.attributes"
    " WHERE canonical_name ~ U&'[\\200C\\200D]' AND status <> 'merged'"
    " ORDER BY (status = 'canonical') DESC, canonical_name"
)


def _joined_names(conn) -> dict[str, UUID]:
    """One registry scan for the document, with the standalone lookup's precedence.

    Keep suppressed rows: a new spelling must not mint around a suppression. The
    mint writes the solid spelling, found by the indexed exact lookup, so it needs
    no entry in this document-local map of older names.
    """
    names: dict[str, UUID] = {}
    for row in conn.execute(_JOINED_NAMES_SQL):
        names.setdefault(property_name(row.canonical_name).casefold(), row.attribute_id)
    return names


def _row_with_half_space(
    conn, solid: str, joined_names: dict[str, UUID] | None = None
) -> UUID | None:
    """The live row minted BEFORE D-IMPL-440 under a half-space spelling of ``solid`` (a person may have accepted it):
    the property stands there, so no second row is made beside it. Asked only after every exact lookup has missed, and
    only for a name of a joining script; the row's own name must fold to ``solid`` (:func:`property_name`)."""
    if not has_joining_letter(solid):
        return None
    if joined_names is not None:  # an empty scan is still a complete answer
        return joined_names.get(solid.casefold())
    for r in conn.execute(_JOINED_NAME_SQL, {"s": solid}):
        if property_name(r.canonical_name).casefold() == solid.casefold():
            return r.attribute_id
    return None


def resolve_attribute(
    conn,
    cfg: dict,
    *,
    surface: str,
    hint: str,
    value_type: str,
    doc_id: UUID | None = None,
    chunk_id: UUID | None = None,
    claim_id: str | None = None,
    joined_names: dict[str, UUID] | None = None,
) -> tuple[UUID, list[dict]]:
    """Resolve an attribute surface to a canonical / proposed attribute.

    Exact casefold match on ``canonical_name`` or an ``aliases`` jsonb entry, then trigram
    ``>= accept_band`` on ``canonical_name``; ``hint == 'new'`` or no match → MINT.

    **What a mint looks like depends on ``resolution.attribute_born_canonical``**
    (session-39 Package 1, redesign contract §2; km.toml-only, ADMIN_EDITABLE_EXCLUDE):

    * **flag OFF (today's lane)** — ``status='proposed'`` + an ``attribute_proposal`` review
      item. Proposed attributes BIND claims but are DARK to contradiction (the engine joins
      ``attributes.status='canonical'``), so every mint's tensions wait on a queue item.
      ``minted_by='resolver:proposed'`` is stamped anyway: it is the dark-deploy marker.
    * **flag ON + name-shape lint PASSES** — ``status='canonical'``, **NO review item**, and
      ONE ``attribute.mint_canonical`` audit row in the SAME transaction (provenance +
      the live-deploy marker + the reversal enumeration key, with ``minted_by``/``minted_at``
      on the row itself, migration 0031). Contradiction lights immediately.
    * **flag ON + lint FAILS** — today's proposed lane, plus ``ref['lint_flags']`` so the
      reviewer sees WHY the mint was diverted. The lint NEVER blocks a mint and never edits
      a name (:mod:`km.claims.attribute_lint`).

    In ALL THREE cases the returned ``attribute_id`` and every claim binding are identical —
    the policy changes the mint's STATUS and its paperwork, never what a claim resolves to.

    ACCEPTED RISK, on the record (D-IMPL, session 39): under born-canonical the extractor's
    ``value_type`` guess becomes canonical without human review, and a garbage-but-lint-passing
    name becomes canonical vocabulary that feeds contradiction grouping. The mitigations are
    the OI-131 collision probe below, the OI-130 merge lane, the tension
    ``suppress-attribute`` route, and ``km attributes suppress``.

    Returns ``(attribute_id, review_items)``.
    """
    surface = property_name(surface)
    if hint:
        hint = property_name(hint)
    accept_band = float(cfg_value(cfg, "resolution.accept_band"))
    if hint and hint != "new":
        # Exact canonical-name match by the extractor's canonical hint.
        row = conn.execute(
            text(
                "SELECT attribute_id FROM km.attributes "
                # OI-72: skip merged tombstones. canonical_name is UNIQUE so a merged loser
                # keeps its name forever; without this guard the next document re-binds fresh
                # claims to the dead row (cf. blocking.py:61/:155's status<>'merged').
                "WHERE lower(canonical_name) = lower(:h) AND status <> 'merged' LIMIT 1"
            ),
            {"h": hint},
        ).first()
        if row is not None:
            return row.attribute_id, []
        old = _row_with_half_space(conn, hint, joined_names)
        if old is not None:
            return old, []

    # Exact casefold match on canonical_name, then on an alias. OI-198: this was ONE query
    # with the alias EXISTS in an OR — a shape no index can serve, seq-scanning ~107k rows
    # per claim (~86 min of DB time on the 500-doc run, quadratic with corpus growth). Split
    # into two sequential probes so each is index-served (attributes_name_lower_live_idx /
    # attributes_with_aliases_idx, migration 0024). Semantics: the old LIMIT 1 with no ORDER
    # picked arbitrarily among multi-arm matches; the split makes the pick deterministic in
    # arm ORDER (canonical wins over alias) — a strictly narrower behaviour, never a new match.
    row = conn.execute(
        text(
            "SELECT attribute_id FROM km.attributes "
            # OI-72: never return a merged tombstone (see blocking.py).
            "WHERE lower(canonical_name) = lower(:s) AND status <> 'merged' LIMIT 1"
        ),
        {"s": surface},
    ).first()
    if row is None:
        row = conn.execute(
            text(
                "SELECT attribute_id FROM km.attributes "
                # `aliases <> '[]'` is redundant with EXISTS but is what lets the planner use
                # the partial attributes_with_aliases_idx (172 of 107,658 rows carry aliases).
                "WHERE aliases <> '[]'::jsonb "
                "  AND EXISTS (SELECT 1 FROM jsonb_array_elements_text(aliases) al "
                "              WHERE lower(al) = lower(:s)) "
                "  AND status <> 'merged' "
                "LIMIT 1"
            ),
            {"s": surface},
        ).first()
    if row is not None:
        return row.attribute_id, []
    old = _row_with_half_space(conn, surface, joined_names)
    if old is not None:
        return old, []

    # OI-131 (DARK, detect-only): look for a near-duplicate even on hint='new'. This runs BEFORE
    # the mint — at real mint time the fresh row does not exist, so probing afterwards would score
    # the new attribute 1.000 against itself. NOTHING below rebinds: the mint and its returned
    # attribute_id are byte-identical with the flag on or off; the probe can only APPEND a review
    # item for a human. Flag default False in CODE (bare-dict callers); km.toml ships it
    # true since the D-IMPL-188 ratified flip.
    new_hint_probe = None
    # AM-3 (session-39 pre-implementation review): the gate is `not hint or hint == 'new'`,
    # NOT `hint == 'new'`. An empty `attribute_hint` is schema-valid and evades BOTH the
    # trigram arm below (`hint and hint != 'new'`) and the old probe gate, so an empty-hint
    # mint could carry an unseen ≥0.95 twin with nothing looking for it.
    if (not hint or hint == "new") and bool(
        cfg_value(cfg, "resolution.attribute_new_hint_detect", False)
    ):
        new_hint_probe = conn.execute(_NEW_HINT_PROBE_SQL, {"s": surface}).first()

    # Trigram on canonical_name — only when the extractor did NOT explicitly flag 'new'
    # (an explicit 'new' hint means propose; split-over-merge for attributes too).
    if hint and hint != "new":
        row = conn.execute(
            text(
                "SELECT attribute_id, similarity(canonical_name, :s) AS score "
                # OI-72: never resurrect a merged tombstone via the trigram arm.
                "FROM km.attributes WHERE canonical_name % :s AND status <> 'merged' "
                "ORDER BY score DESC LIMIT 1"
            ),
            {"s": surface},
        ).first()
        if row is not None and float(row.score) >= accept_band:
            return row.attribute_id, []

    # Mint. Born-canonical policy (session-39 Package 1): the flag decides the mint STATUS and
    # its paperwork; the bound attribute_id is identical either way. The lint is evaluated ONLY
    # when the flag is on — flag-off cost is exactly zero and flag-off semantics are today's.
    born = bool(cfg_value(cfg, "resolution.attribute_born_canonical", False))
    lint = lint_attribute_name(surface, value_type) if born else None
    if born and lint is not None and lint.ok:
        mint_status, minted_by = "canonical", MINTED_BY_BORN_CANONICAL
    elif born:
        mint_status, minted_by = "proposed", MINTED_BY_PROPOSED_LINT_FAIL
    else:
        mint_status, minted_by = "proposed", MINTED_BY_PROPOSED
    new_id = uuid.uuid4()
    conn.execute(
        _MINT_ATTRIBUTE_SQL,
        {"id": new_id, "name": surface, "vt": value_type, "st": mint_status, "by": minted_by},
    )
    # If a concurrent/earlier proposal already claimed the canonical_name, reuse it. OI-72:
    # FOLLOW merged_into — with hint='new' the casefold arm's status<>'merged' guard makes it
    # miss the tombstone and the trigram arm is skipped, so control reaches the INSERT above,
    # ON CONFLICT DO NOTHING fires against the tombstone that still owns the UNIQUE name, and
    # an un-followed SELECT would return the DEAD row (with no review item, since bound !=
    # new_id) — a silent re-bind, strictly worse than the pre-merge status quo. COALESCE
    # resolves the surface to the live winner instead.
    bound = conn.execute(
        text(
            "SELECT COALESCE(merged_into, attribute_id) AS attribute_id "
            "FROM km.attributes WHERE canonical_name = :name"
        ),
        {"name": surface},
    ).scalar_one()
    review: list[dict] = []
    if bound == new_id:
        if mint_status == "canonical":
            # NO review item — that is the whole point of the policy. The audit row replaces
            # it as the mint's record: it is the live-deploy marker (contract MF-1) and the
            # QA/reversal enumeration cross-check against `attributes_minted_by_idx`. Written
            # HERE rather than at the stage's _commit so the batched stage (resolve.py's
            # resolve stage) and every standalone caller get it from ONE code path, inside the
            # stage's single transaction (the orchestrator's core guarantee).
            #
            # Idempotence: guarded by `bound == new_id`, and a re-run of the same document
            # binds the surface via the casefold arm long before reaching the mint — so a
            # replay writes neither a second attributes row nor a second audit row.
            _audit(
                conn,
                "resolver",
                "attribute.mint_canonical",
                {
                    "attribute_id": str(bound),
                    "canonical_name": surface,
                    "value_type": value_type,
                    "doc_id": str(doc_id) if doc_id is not None else None,
                    "chunk_id": str(chunk_id) if chunk_id is not None else None,
                    "claim_id": claim_id,
                    "policy": "born_canonical",
                },
            )
        else:
            ref = {
                "attribute_id": str(bound),
                "surface": surface,
                "value_type_guess": value_type,
                "doc_id": str(doc_id) if doc_id is not None else None,
                "chunk_id": str(chunk_id) if chunk_id is not None else None,
                "claim_id": claim_id,
            }
            if lint is not None and not lint.ok:
                # WHY this mint was diverted, in the reviewer's hands. Present ONLY on a
                # lint-fail divert: the flag-off item ref stays byte-identical to today's.
                ref["lint_flags"] = list(lint.flags)
            review.append({"kind": "attribute_proposal", "ref": ref})
    # OI-131: file the near-duplicate ONLY for a genuinely fresh mint (`bound == new_id`), the
    # same condition the proposal item uses. When the INSERT hit ON CONFLICT the surface already
    # belonged to a live or merged attribute — no duplicate was created, so there is nothing to
    # propose merging.
    if new_hint_probe is not None and bound == new_id:
        item = _new_hint_merge_item(
            conn,
            cfg,
            probe_row=new_hint_probe,
            minted_attribute_id=bound,
            surface=surface,
            value_type=value_type,
            doc_id=doc_id,
            chunk_id=chunk_id,
            claim_id=claim_id,
        )
        if item is not None:
            review.append(item)
    return bound, review


def resolve_entity(
    conn,
    cfg: dict,
    llm,
    *,
    surface: str,
    context: str,
    language: str,
    identifiers: dict,
    extraction_conf: float,
    plane_hint: str | None,
    staged_entities: dict,
) -> tuple[UUID, list[dict]]:
    """Standalone per-surface resolution (Fixed interface). Embeds its own surface, plans,
    executes the mint/alias, and returns ``(entity_id, review_items)``.

    The batched resolve stage does NOT call this (it must batch every surface's embedding
    through one ``embed_texts`` call); it shares :func:`_plan_entity` / :func:`_execute_entity_plan`
    instead. Ad-hoc callers (e.g. Task 8's relate stage) use this entry point.

    ⚠ Package 3 (session 39, review AM-5a): this off-stage entry point returns only
    ``plan.review_items``. With ``resolution.entity_merge_file_on_evidence`` ON, a dropped pair's
    ``plan.unfiled_pair`` is DELIBERATELY DISCARDED here — there is no stage transaction to write
    it into, and the callers are eval/ad-hoc adapters, not the ingestion path. The plan §5
    exact-count invariant is stated per STAGE RUN and does not cover this function.
    """
    entity_type = _entity_type_for(staged_entities, surface)
    embedding = llm.embed_texts([f"{surface} — {context}"])[0]
    plan = _plan_entity(
        conn,
        cfg,
        llm,
        surface=surface,
        context=context,
        language=language,
        identifiers=identifiers,
        extraction_conf=extraction_conf,
        plane_hint=plane_hint,
        entity_type=entity_type,
        embedding=embedding,
    )
    rv = resolver_version(cfg)
    entity_id = _execute_entity_plan(conn, plan, rv)
    return entity_id, plan.review_items


def _staged_for(
    staged_entities: dict, split: _road.TypeSplit | None, key: tuple[str, ...], surface: str
) -> _AttrObj | None:
    """The staged entity record a plan key reads its type, class and extractor identifiers from: the document's first of
    the surface; for a part of a split name (OI-1301), the first of the part's own uses."""
    if split is not None and _road.part_of_key(key):
        rec = split.first_record([key])
        return None if rec is None else _AttrObj(dict(rec))
    return staged_entities.get(surface.casefold())


def _entity_type_for(staged_entities: dict, surface: str) -> str:
    se = staged_entities.get(surface.casefold())
    if se is None:
        return "unknown"
    return getattr(se, "type_guess", None) or "unknown"


def _plane_hint_for(staged_entities: dict, surface: str) -> str | None:
    se = staged_entities.get(surface.casefold())
    if se is None:
        return None
    return getattr(se, "entity_class", None)


# ---------------------------------------------------------------------------
# stage prep carrier + handler
# ---------------------------------------------------------------------------


@dataclass
class ResolvePrep:
    doc: dict
    resolver_version: str
    extractor_version: str
    entity_plans: dict[tuple[str, ...], EntityPlan]
    staged_claims: list[dict]
    only_chunks: list | None
    #: A14 (OI-157) / B-ii (OI-249): the write-time value_norm census for this document, filled
    #: by ``build_resolve_prep`` and written to ``km.audit_log`` by ``_commit``. DEFAULTED so
    #: every existing constructor call (tests build ``ResolvePrep`` directly) stays valid.
    write_norm: write_norm_mod.WriteNormReport = field(
        default_factory=write_norm_mod.WriteNormReport
    )
    #: OI-123 / OI-169 (D-IMPL-258 decision 3b, route R1+FLIP): the write-time polarity census
    #: for this document, filled by ``build_resolve_prep`` and written to ``km.audit_log`` by
    #: ``_commit``. DEFAULTED for the same reason as ``write_norm`` above.
    polarity_norm: polarity_norm_mod.PolarityNormReport = field(
        default_factory=polarity_norm_mod.PolarityNormReport
    )
    #: OI-487 lane Q2 (S10): one ``{"outcome", "reply"?}`` per disambiguation call made while
    #: planning this document; ``_commit`` writes the ``resolver.disambiguator`` summary row.
    disambiguator: list[dict] = field(default_factory=list)
    #: OI-487 W13 (session 108, lane D): the class-example hold's per-document census, filled by
    #: ``build_resolve_prep`` and written to ``km.audit_log`` by ``_commit``. DEFAULTED for the
    #: same reason as the three above.
    class_example: ce_mod.ClassExampleReport = field(default_factory=ce_mod.ClassExampleReport)
    #: OI-487 lane R R.3 (a) (session 109): the year-in-label strip's per-document census, filled by
    #: ``build_resolve_prep`` and written to ``km.audit_log`` by ``_commit``. DEFAULTED like the four above.
    label_year: label_year_mod.LabelYearReport = field(
        default_factory=label_year_mod.LabelYearReport
    )
    #: Lane OCRCONF (session 130, R-130-18): the OCR-confidence rule's per-document decision, filled by
    #: ``build_resolve_prep`` ONLY when ``[claims].ocr_confidence_advisory`` is on (lever off: nothing read) and
    #: written by ``_commit`` as one ``claim.ocr_confidence`` row. DEFAULTED like the five above.
    ocr_confidence: ocr_conf_mod.MintReport = field(default_factory=ocr_conf_mod.MintReport)
    #: OI-1304 R-CITE: the reference-entry census of this document, filled by ``build_resolve_prep`` in every lever
    #: state and written by ``_commit`` as one ``claim.reference_entry_drop`` row. DEFAULTED like the six above.
    reference_entries: rc_mod.ReferenceEntryReport = field(
        default_factory=rc_mod.ReferenceEntryReport
    )
    #: OI-1303 (session 147, D-3204): the label-less value rule's per-document census, filled by ``build_resolve_prep``
    #: in EVERY lever state and written by ``_commit`` as one ``claim.label_less_value`` row. DEFAULTED like the six above.
    label_less: llv_mod.LabelLessReport = field(default_factory=llv_mod.LabelLessReport)
    #: OI-487 lane R R.2 (session 109): the semantic re-sighting key's embedder, built and PREFETCHED here (prep,
    #: outside the write transaction) only when ``[claims].sighting_key = "semantic"`` — which the key's reader
    #: refuses while policy X's band is unpinned, so it stays None before M4.
    sighting_embedder: Any = None
    #: Session 143 lane s143-d3rec: the d3 recorder rows of this document (km.decide.hooks.PendingRecords), or
    #: None — always None with every recorder lever off. Written by run_job, never by `_commit`.
    decide_records: Any = None
    #: K3 lane L4 (DESIGN-KG 1.7): the property mapping of this document (km.graph.properties.step.plan), or None: always
    #: None while [graph.property] and [graph.hide] are off. Written by `_commit`.
    properties: Any = None
    #: K3 lane L2 (DESIGN-KG 1.3, 1.5.1, 1.5.2): the graph's part of this document (:class:`GraphPrep`), or None: always
    #: None while [graph].enabled is off (today's routine).
    graph: Any = None

    def claim_key(self, c: dict) -> tuple[str, ...]:
        """The plan key of one staged claim's subject: today's (surface, language); with the graph on, a split name's
        part from the claim's own chunk (OI-1301, km.graph.subjects.road THE TYPE SPLIT)."""
        key = _surface_key(c["entity_surface"], c["language"])
        if self.graph is None:
            return key
        return self.graph.split.key(c["chunk_id"], clean_mint_surface(c["entity_surface"]), key[1])


def _vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(str(float(v)) for v in vector) + "]"


def _load_doc(conn, doc_id: UUID) -> dict:
    row = (
        conn.execute(
            text(
                "SELECT doc_id, source_type, authority_tier, doc_date, status, supersedes, "
                # OI-917 / D-491: an e-mail body kept with isolated C1 residue (a DEGRADED
                # ENCODING_RESIDUE region) mints its claims advisory
                " EXISTS (SELECT 1 FROM km.doc_regions r WHERE r.doc_id = d.doc_id"
                "   AND r.status = 'degraded' AND r.quarantine_code = :erc) AS encoding_residue, "
                # OI-1230: pages whose digits a wrong, unrepaired PDF digit map may misread (page-scoped, below)
                " (SELECT jsonb_agg(jsonb_build_array(r.page_start, r.page_end)) FROM km.doc_regions r"
                "   WHERE r.doc_id = d.doc_id AND r.status = 'degraded' AND r.quarantine_code = :dmc)"
                "   AS digit_map_regions, sha256 "
                "FROM km.documents d WHERE doc_id = :d"
            ),
            {"d": doc_id, "erc": ENCODING_RESIDUE, "dmc": digit_region_mod.REGION_CODE},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else {}


_STAGED_ORDER_SQL = text(
    "SELECT e.chunk_id, e.payload FROM km.chunk_extractions e JOIN km.chunks c ON c.chunk_id = e.chunk_id"
    " WHERE e.doc_id = :d ORDER BY c.seq, e.chunk_id"
)


def _split_of(conn, doc_id: UUID) -> _road.TypeSplit:
    """OI-1301: the document's type split, from EVERY staged row of it in chunk order (a partial run splits as the whole
    document does)."""
    return _road.type_split(
        (r.chunk_id, r.payload) for r in conn.execute(_STAGED_ORDER_SQL, {"d": doc_id})
    )


def _load_staged(conn, doc_id: UUID, only_chunks: list | None) -> list[tuple[UUID, dict]]:
    sql = "SELECT chunk_id, payload FROM km.chunk_extractions WHERE doc_id = :d"
    params: dict = {"d": doc_id}
    if only_chunks:
        sql += " AND chunk_id = ANY(:oc)"
        params["oc"] = list(only_chunks)
    rows = conn.execute(text(sql), params).all()
    return [(r.chunk_id, r.payload) for r in rows]


def _prepare(job: Job, ctx: StageContext) -> ResolvePrep:
    from km.common.db import get_engine

    only_chunks = job.payload.get("only_chunks")
    if job.doc_id is None:
        # Every resolve job is enqueued per-document (extract's NextJob); a doc-less one would
        # silently resolve NOTHING. Fail loud so the job retries/errors visibly.
        raise ValueError(f"resolve job {job.job_id} has no doc_id")
    with get_engine().connect() as conn:
        # OI-239 / D-IMPL-205: a pooled connection arrives with NO transaction open — that is how
        # we know the one build_resolve_prep's reads autobegin is OURS to end before each model
        # call. The hook is on THIS read connection; `ctx.heartbeat` runs on make_heartbeat's own
        # separate engine.begin() and is not ours to touch. A connection handed in mid-transaction
        # (a caller's, a test fixture's) is never ended here.
        owned_txn = not conn.in_transaction()

        def _release_read_txn() -> None:
            if owned_txn and conn.in_transaction():
                conn.rollback()  # read-only so far; the next read autobegins afresh

        return build_resolve_prep(
            conn,
            ctx.config.toml,
            ctx.llm,
            doc_id=job.doc_id,
            only_chunks=only_chunks,
            heartbeat=ctx.heartbeat,
            release_read_txn=_release_read_txn,
            # OI-1197: the JOB's derived root (a personal job's context points into its store's tree), never the
            # toml [paths] copy, which store_config does not move
            derived=Path(ctx.derived_dir),
        )


def build_resolve_prep(
    conn,
    cfg: dict,
    llm,
    *,
    doc_id: UUID,
    only_chunks: list | None,
    heartbeat=lambda: None,
    release_read_txn: Callable[[], None] | None = None,
    derived: Path | None = None,
    replay: ReplaySource | None = None,
) -> ResolvePrep:
    """Prepare-phase core (reads + LLM, NO writes) on the given connection.

    ``replay`` (K3 lane L2, DESIGN-KG 1.11 step (4); CONTRACT-K3 3.6): REPLAY MODE of a recorded rebuild, [graph].enabled on
    only. Each description vector is read from the log and NO embed call is made; the namesake guard takes its logged
    outcome. A miss raises km.graph.errors.ReplayMiss and stops the switch. ``None``: the live routine.

    ``derived`` (OI-1197) is the job's derived root, read by the OCR-confidence rule: the stage passes its context's
    ``derived_dir`` (a personal job's points into its store's tree). ``None`` = the toml ``[paths].derived`` copy,
    kept ONLY for the direct drivers (tests, replays), which run on the corpus plane.

    Split out from the handler's ``prepare`` so integration tests can drive it on the
    conftest rolled-back connection (mirrors ``km.ingest.embed.load_embed_doc`` +
    ``prepare_embed``).
    """
    doc = _load_doc(conn, doc_id)
    staged = _load_staged(conn, doc_id, only_chunks)
    # D-3334: decide on the original rows and exclude the union once for every downstream reader.
    staged, rc_report, llv_report = staged_filters.resolve_view(
        conn, cfg, doc_id=doc_id, staged=staged, only_chunks=only_chunks
    )

    extractor_version = ""
    staged_claims: list[dict] = []
    staged_entities: dict = {}
    # A14 (OI-157) / B-ii (OI-249), D-IMPL-240. The write-time value_norm normaliser hooks HERE
    # and nowhere else: this loop is the single place where every staged claim — from a normal
    # ingest AND from the re-resolve replay, which re-runs resolve over the same
    # `chunk_extractions` payloads — becomes a mutable record, upstream of the tree's only
    # `INSERT INTO km.claims` and upstream of `attach_to_cluster`, so the row and its cluster key
    # agree by construction. A hook in `extract` would miss every replayed document and would
    # freeze the model's `si` into the staged payload, destroying the audit contrast.
    wn_si = write_norm_mod.si_normalize_enabled(cfg)
    wn_intervals = write_norm_mod.interval_mint_enabled(cfg)
    wn_multipliers = write_norm_mod.multiplier_recovery_enabled(cfg)
    wn_report = write_norm_mod.WriteNormReport()
    wn_report.configure(si=wn_si, intervals=wn_intervals, multipliers=wn_multipliers)
    # OI-123 / OI-169 (D-IMPL-258 decision 3b — route R1 + FLIP). The write-time POLARITY
    # normaliser hooks at the SAME choke point and runs BEFORE the value_norm one: it rewrites
    # `value_raw` (strip ONE leading NEG_TOKENS match on a `negates` row, refuse wherever a
    # strip could change meaning), so a comparator phrase must be refused before A14 ever reads
    # it — which `polarity_norm.normalize` does by construction (`bounds.py`'s marker tuples by
    # reference), making the order between the two hooks irrelevant for bound phrases.
    # The decision is computed in EVERY lever state (it is pure) and APPLIED only when the
    # lever is on, so a dark document still writes the marker row saying what it would have
    # done — A14's fold-round-2 lesson.
    pn_enabled = polarity_norm_mod.write_time_enabled(cfg)
    pn_report = polarity_norm_mod.PolarityNormReport()
    pn_report.configure(normalize=pn_enabled, fold=_polarity_fold_enabled(cfg))
    # OI-487 lane R R.3 (a) (session 109): the YEAR-IN-LABEL strip, at the same choke point and for the same reason —
    # the staged label feeds `resolve_attribute` (the attr_cache key) and the scope feeds the cluster key, so both must
    # be settled before the mint. Decided in EVERY lever state (the census row says what a dark strip WOULD do);
    # applied only when the km.toml-only lever is on. claim_id is the payload's and is never re-minted.
    ly_enabled = label_year_mod.enabled(cfg)
    # OI-564 (R-118-29): the two extension forms, their own km.toml-only lever (applied only with the base lever on);
    # their would-do census is recorded in every lever state.
    ly_ext_enabled = label_year_mod.extended_enabled(cfg)
    ly_report = label_year_mod.LabelYearReport()
    ly_report.configure(strip=ly_enabled, extended=ly_ext_enabled)
    # K3 lane L2 (DESIGN-KG 1.2 .. 1.5.2): [graph].enabled, read through the strict lever view. Off: today's routine below,
    # unchanged. On: the document's names are grouped one row a name, holders are known before the embed call (a holder
    # gets no vector, H-3) and the mentions are collected; OI-1301: a name the document types as a person and as a text
    # is planned by part (km.graph.subjects.road THE TYPE SPLIT), so its plan key carries the part of its use's chunk.
    graph = _graph_on(cfg)
    split = _split_of(conn, doc_id) if graph is not None else None
    # per (casefold surface, language[, part]): representative surface, context, ids, language
    surf_meta: dict[tuple[str, ...], dict] = {}

    for chunk_id, payload in staged:
        extractor_version = payload.get("extractor_version", extractor_version)
        for se in payload.get("entities", []):
            # cleaned key (D-IMPL-197 (a)(1)) so the meta["surface"] lookup below hits
            staged_entities.setdefault(
                clean_mint_surface(se["surface"] or "").casefold(), _AttrObj(se)
            )
        for c in payload.get("claims", []):
            rec = dict(c)
            rec["chunk_id"] = chunk_id
            pn = polarity_norm_mod.normalize(
                rec.get("value_type"),
                rec.get("polarity"),
                rec.get("value_raw"),
                language=rec.get("language"),  # Farsi FA-B4: only "fa" changes the outcome
            )
            pn_applied = polarity_norm_mod.apply_to_record(rec, pn) if pn_enabled else ""
            pn_report.record(rec["claim_id"], rec, pn, pn_applied)
            wn = write_norm_mod.normalize_claim_value_norm(
                rec.get("value_type"),
                rec.get("value_raw"),
                rec.get("value_norm"),
                intervals=wn_intervals,
                si=wn_si,
                recover_multipliers=wn_multipliers,
            )
            if wn.value_norm is not None:
                rec["value_norm"] = wn.value_norm
            wn_report.record(rec["claim_id"], rec, wn)
            ly_label = rec.get("attribute_surface")
            ly, ly_ext = label_year_mod.staging_decisions(
                ly_label, rec.get("scope"), strip=ly_enabled, extended=ly_ext_enabled
            )
            ly_applied = label_year_mod.apply_to_record(rec, ly) if ly_enabled else False
            ly_report.record(rec, ly, applied=ly_applied, label=ly_label, ext=ly_ext)
            staged_claims.append(rec)
            # session 44 / D-IMPL-197 (a)(1): ONE clean at the path entry — the surf_meta key,
            # the stored representative surface, the identifier harvests, the embed input and
            # every downstream plan/ref inherit it.
            surface = clean_mint_surface(c["entity_surface"])
            lang = c["language"]
            key = _surface_key(surface, lang)
            if split is not None:
                key = split.key(chunk_id, surface, lang)
            meta = surf_meta.setdefault(
                key,
                {
                    "surface": surface,
                    "context": c["quote"],
                    "language": lang,
                    "ids": {},
                    # session-16b: the BIND-eligible subset — surface-derived + allowlisted
                    # kinds only. `ids` above stays the full metadata harvest that is STORED.
                    "binding_ids": {},
                    # representative provenance for the pinned review-item refs (T7-DA-1)
                    "chunk_id": chunk_id,
                    "claim_id": c["claim_id"],
                },
            )
            harvested = harvest_identifiers(surface, c["quote"])
            for k, vals in harvested.items():
                meta["ids"].setdefault(k, [])
                for v in vals:
                    if v not in meta["ids"][k]:
                        meta["ids"][k].append(v)
            # Scope guard (session-16b): the union below runs across every claim sharing this
            # (surface, language) key, which is exactly how ONE incidental quote mention used
            # to stamp its token onto unrelated surfaces. Only the SURFACE feeds the probe set.
            for k, vals in harvest_binding_identifiers(surface).items():
                meta["binding_ids"].setdefault(k, [])
                for v in vals:
                    if v not in meta["binding_ids"][k]:
                        meta["binding_ids"][k].append(v)

    # The KEY-SPAN refusal (OI-603 lane L2, PLAN-r5 Q15 (b)): a staged v2 row whose support
    # record carries no VALUE ANCHOR is a write-path defect and REFUSES here, before any mint.
    # This pass used to be a side effect of the OI-430 value-type constraint's key-span wrapper,
    # which ran in every lever state; the constraint was RETIRED by owner ruling R-136-97 and the
    # refusal is kept, unchanged, on its own.
    _require_key_spans(staged_claims)

    # OI-487 W13 (session 108, lane D): the CLASS-EXAMPLE HOLD. It reads SOURCE text only (the
    # claim's chunk text + its verbatim quote; the entity surface is only LOCATED there), so the
    # chunk texts are loaded here by primary key — one indexed read, on this read connection and
    # BEFORE the embed call below, so the OI-239 read-transaction release still precedes every
    # model call. The verdict is computed in EVERY lever state (the census row says what a dark
    # guard WOULD hold); only when the km.toml-only lever is on does a held claim carry the
    # staging flag the mint turns into advisory_reason 'class_example'. It never drops or
    # re-attaches a claim (split over merge).
    ce_enabled = ce_mod.enabled(cfg)
    ce_report = ce_mod.ClassExampleReport()
    ce_chunk_ids = sorted({str(c["chunk_id"]) for c in staged_claims})
    ce_texts: dict[str, str] = {}
    if ce_chunk_ids:
        ce_texts = {
            str(r.chunk_id): r.text
            for r in conn.execute(
                text(
                    "SELECT chunk_id, text FROM km.chunks WHERE chunk_id = ANY(CAST(:ids AS uuid[]))"
                ),
                {"ids": ce_chunk_ids},
            ).all()
        }
    ce_mod.apply_to_staged(staged_claims, ce_texts, hold_enabled=ce_enabled, report=ce_report)

    # Lane OCRCONF (session 130, owner R-130-18): the OCR-CONFIDENCE rule, at the same choke point (so the
    # re-resolve replay of stored payloads is covered too). With [claims].ocr_confidence_advisory on it reads the
    # document's PageText files (source / ocr_conf / hybrid_route — the OCRCARD survey's fields) and, only when a
    # dots-route page sits below the threshold, its spanmap + canon; it flags the staged claims the mint turns into
    # advisory_reason 'ocr_confidence'. Lever OFF: no read, no flag, no audit row. Strict lever + threshold: a bad
    # value fails the stage loudly in EITHER lever state.
    oc_report = ocr_conf_mod.apply_to_staged(
        conn,
        cfg,
        doc_id=doc_id,
        staged=staged_claims,
        derived=derived if derived is not None else ocr_conf_mod.derived_dir(cfg),
    )

    # OI-1230: claims on the pages of a TEXT_LAYER_DIGIT_MAP region are flagged here and minted advisory
    digit_region_mod.apply_to_staged(
        staged_claims,
        doc.get("digit_map_regions") or (),
        derived=derived if derived is not None else ocr_conf_mod.derived_dir(cfg),
        sha256=str(doc.get("sha256") or ""),
    )

    # Merge the extractor's own entity-block identifiers into each surface's harvest set,
    # normalized to the pinned {kind: [values]} shape (T7-DA-2 / Task-4 storage contract:
    # "the mint path converts the extractor's scalar identifiers entries to normalized
    # single-element lists at resolve time"). Without this, identifiers the extractor found
    # elsewhere in the chunk never reach km.entities.identifiers and hard_id_match @> probes
    # can never hit them.
    for skey, meta in surf_meta.items():
        se = _staged_for(staged_entities, split, skey, meta["surface"])
        if se is None:
            continue
        for kind, raw in (getattr(se, "identifiers", None) or {}).items():
            values = raw if isinstance(raw, list | tuple) else [raw]
            bucket = meta["ids"].setdefault(kind, [])
            for v in values:
                if v is None:
                    continue
                nv = normalize_identifier(str(v))
                if nv and nv not in bucket:
                    bucket.append(nv)
                # Binding eligibility for the extractor's OWN block (review M1): allowlisted
                # kind AND the value must fullmatch that kind's pattern — this is free-form
                # model output, so `{"iso": "9001"}` must stay metadata.
                if nv and filter_binding_identifiers({kind: [nv]}):
                    bbucket = meta["binding_ids"].setdefault(kind, [])
                    if nv not in bbucket:
                        bbucket.append(nv)

    gprep: GraphPrep | None = None
    if graph is not None and split is not None:
        gprep = _graph_begin(
            conn, graph, doc=doc, doc_id=doc_id, staged=staged, surf_meta=surf_meta, split=split
        )
    elif replay is not None:
        raise ValueError("resolve: replay mode is the graph's rebuild ([graph].enabled on)")

    # ONE batched embed call for every distinct surface (with the graph on, every surface on the entity road).
    keys = list(surf_meta)
    embed_keys = keys if gprep is None else [k for k in keys if not gprep.holder_key(k)]
    embeddings: list[list[float]] = []
    if embed_keys and replay is not None:
        embeddings = [
            list(
                replay.description_vector(
                    doc_id, surf_meta[k]["surface"], _input_sha256(_embed_input(surf_meta[k]))
                )
            )
            for k in embed_keys
        ]
    elif embed_keys:
        inputs = [_embed_input(surf_meta[k]) for k in embed_keys]
        # OI-239 residual (the D-IMPL-205 class): `_load_doc` / `_load_staged` above autobegan a
        # transaction on `conn`; this embed and the per-surface disambiguator calls below are
        # gateway calls that can idle it past idle_in_transaction_session_timeout (10 min,
        # deploy/postgres/km.conf:123). The hook is IDEMPOTENT and fires before EVERY model call
        # on this path (here, and inside `_disambiguate`) because reads interleave with them.
        # It acts on THIS read connection only — never on `heartbeat`'s own `engine.begin()`
        # connection (db.py's 2-connection proof).
        if release_read_txn is not None:
            release_read_txn()
        embeddings = llm.embed_texts(inputs)
    emb_by_key = dict(zip(embed_keys, embeddings, strict=True))
    # OI-487 lane R R.2: the semantic key's attribute cosines are fetched HERE (a model call, outside the write
    # transaction) and read from the in-process cache in `_commit`. `sighting_key` REFUSES "semantic" before M4.
    sighting_embedder = None
    if resighting_mod.sighting_key(cfg) == "semantic" and staged_claims:
        if release_read_txn is not None:
            release_read_txn()
        sighting_embedder = resighting_mod.make_embedder(cfg, llm)
        sighting_embedder.prefetch(c.get("attribute_surface") or "" for c in staged_claims)

    entity_plans: dict[tuple[str, ...], EntityPlan] = {}
    disambig_log: list[dict] = []  # OI-487 lane Q2 (S10): one entry per disambiguation call
    if gprep is not None:
        # K3 lane L2: J-K, the hard-identifier bind and the document's own row ONLY (km.graph.subjects.identity); every other
        # arm of today is a candidate of the link stage. No disambiguator call, no cross-language coalesce (a J-X join).
        entity_plans = _graph_plans(
            conn,
            cfg,
            gprep,
            surf_meta=surf_meta,
            emb_by_key=emb_by_key,
            staged_entities=staged_entities,
            doc_id=doc_id,
            replay=replay,
        )
    else:
        for key in keys:
            meta = surf_meta[key]
            for k in meta["ids"]:
                meta["ids"][k] = sorted(meta["ids"][k])
            for k in meta["binding_ids"]:
                meta["binding_ids"][k] = sorted(meta["binding_ids"][k])
            plan = _plan_entity(
                conn,
                cfg,
                llm,
                surface=meta["surface"],
                context=meta["context"],
                language=meta["language"],
                identifiers=meta["ids"],
                extraction_conf=_max_conf(staged_claims, key),
                plane_hint=_plane_hint_for(staged_entities, meta["surface"]),
                entity_type=_entity_type_for(staged_entities, meta["surface"]),
                embedding=emb_by_key[key],
                doc_id=doc_id,
                chunk_id=meta["chunk_id"],
                claim_id=meta["claim_id"],
                binding_identifiers=meta["binding_ids"],
                release_read_txn=release_read_txn,
                disambig_log=disambig_log,
            )
            entity_plans[key] = plan
            heartbeat()

        _coalesce_cross_language_mints(
            entity_plans, cfg=cfg, doc_id=doc_id, resolver_version=resolver_version(cfg)
        )

    return ResolvePrep(
        doc=doc,
        resolver_version=resolver_version(cfg),
        extractor_version=extractor_version,
        entity_plans=entity_plans,
        staged_claims=staged_claims,
        only_chunks=only_chunks,
        write_norm=wn_report,
        polarity_norm=pn_report,
        class_example=ce_report,
        reference_entries=rc_report,
        label_year=ly_report,
        ocr_confidence=oc_report,
        label_less=llv_report,
        sighting_embedder=sighting_embedder,
        disambiguator=disambig_log,
        graph=gprep,
    )


def _coalesce_survivor_lefts(survivor: EntityPlan) -> tuple[set[str], set[str]]:
    """OI-547: the ``left_entity_id`` of every entity_merge record the SURVIVOR side already holds
    — ``(filed, unfiled)``. Includes records re-pointed from earlier siblings (they are appended
    to the survivor as they land), so a three-language chain dedupes in sorted-key order. A
    separate seam so a test can blind it (the naive re-point control)."""
    filed = {
        str(i["ref"].get("left_entity_id"))
        for i in survivor.review_items
        if i.get("kind") == "entity_merge"
    }
    unfiled = {
        str(r["ref"].get("left_entity_id"))
        for r in [survivor.unfiled_pair, *survivor.coalesced_unfiled]
        if r is not None
    }
    return filed, unfiled


def _coalesce_repoint(p: EntityPlan, survivor: EntityPlan) -> dict:
    """OI-547 (session 118, S117-Q045): carry a redirected plan's ``entity_merge`` record onto the
    survivor instead of dropping it. Returns the keys stamped on p's coalesce bind row.

    A redirected plan holds at most ONE entity_merge record — a filed item in ``review_items`` or
    the ``unfiled_pair`` the filing predicate dropped (``_plan_from_decision``). Its right side
    names p's pre-allocated uuid, which is ABANDONED by the redirect and never minted, so the
    record is RE-POINTED at the survivor (``right_entity_id``; ``coalesce_repointed_from`` keeps
    the abandoned uuid; ``right_status_at_filing`` tells a reviewer whether the survivor was born
    active) — every other ref byte, the original ``decision_path`` included, is kept.

    Dedupe (key = ``left_entity_id``; the right is the survivor by construction):
      * FILED item: dropped as ``deduped`` if the survivor side already has a FILED item for that
        left; otherwise filed on the survivor. Filed beats unfiled — a survivor-side UNFILED
        record for the same left does not dedupe it (an open item is the divert-dedup anchor,
        HOMONYM-DIVERT-ALWAYS-FILES); that unfiled record is stamped ``superseded_by_filed`` so
        neither the collapse promotion nor the erosion sampler files a second item for the pair.
      * UNFILED record: dropped as ``deduped`` if ANY survivor-side record names that left;
        otherwise appended to ``survivor.coalesced_unfiled`` (ledgered at commit).
    ``entity_provisional`` items are NOT carried (they ask whether the abandoned uuid is real).
    """
    abandoned = str(p.entity_id)
    stamp: dict = {
        "coalesced_from_path": p.decision_path,
        "coalesce_item": "none",
        "coalesce_left_entity_id": None,
        "coalesce_source_chunk_id": None,
    }
    filed_items = [i for i in p.review_items if i.get("kind") == "entity_merge"]
    if len(filed_items) > 1:  # _plan_from_decision files at most one; fail loud, never guess
        raise ValueError(f"plan {p.key!r} carries {len(filed_items)} entity_merge items")
    record = filed_items[0] if filed_items else None
    unfiled = p.unfiled_pair
    if record is None and unfiled is None:
        return stamp
    src = record if record is not None else unfiled
    assert src is not None  # narrowed by the early return above
    src_ref = src["ref"]
    left = str(src_ref.get("left_entity_id"))
    stamp["coalesce_left_entity_id"] = left
    stamp["coalesce_source_chunk_id"] = src_ref.get("chunk_id")
    new_ref = dict(src_ref)
    new_ref["right_entity_id"] = str(survivor.entity_id)
    new_ref["coalesce_repointed_from"] = abandoned
    new_ref["right_status_at_filing"] = survivor.status
    filed_lefts, unfiled_lefts = _coalesce_survivor_lefts(survivor)
    if record is not None:
        if left in filed_lefts:
            stamp["coalesce_item"] = "deduped"
            stamp["coalesce_deduped_against"] = "filed"
            return stamp
        for rec in [survivor.unfiled_pair, *survivor.coalesced_unfiled]:
            if rec is not None and str(rec["ref"].get("left_entity_id")) == left:
                rec["ref"]["superseded_by_filed"] = abandoned
        survivor.review_items.append({**record, "ref": new_ref})
        stamp["coalesce_item"] = "filed"
        return stamp
    assert unfiled is not None
    if left in filed_lefts or left in unfiled_lefts:
        stamp["coalesce_item"] = "deduped"
        stamp["coalesce_deduped_against"] = "filed" if left in filed_lefts else "unfiled"
        return stamp
    survivor.coalesced_unfiled.append({**unfiled, "ref": new_ref})
    stamp["coalesce_item"] = "unfiled"
    return stamp


def _coalesce_cross_language_mints(
    entity_plans: dict[tuple[str, ...], EntityPlan],
    *,
    cfg=None,
    doc_id=None,
    resolver_version: str = "",
) -> None:
    """AC-3 (T7-DA-4): the same surface in an EN chunk and a RU chunk yields two distinct
    ``(casefold, language)`` keys (common for Latin designators inside Russian text —
    bilingual docs are this system's norm). If BOTH keys mint fresh entities, that is an
    invisible false split: claims scatter across two active entities with identical
    ``canonical_name`` and the entity_id-keyed corroboration/contradiction joins never see
    the cross-copy pairs. Coalesce same-casefold-surface MINT plans onto ONE entity (the
    deterministic first key). The redirected plans stop minting but keep executing their
    alias upsert via ``_execute_entity_plan`` (so both language aliases land on the shared
    entity). Plans that RESOLVED to an existing entity are left untouched — only genuine
    fresh-mint collisions are merged.

    OI-150/OI-151 (2026-08-01): the redirect is a BIND — the redirected plan stops minting (its
    mint audit action is cleared because it no longer mints; a mint row would be a lie) and now
    records a ``resolver.bind`` row with ``decision_path='cross_language_coalesce'`` instead, and
    the SURVIVOR's mint audit records EVERY source surface folded onto it (each side previously
    recorded only itself, so the surviving entity's cross-language provenance was
    unreconstructible).

    OI-547 (session 118, S117-Q045): a redirected plan's ``entity_merge`` record (filed item or
    unfiled pair) is RE-POINTED at the survivor and deduped by left entity
    (:func:`_coalesce_repoint`), never dropped — before, a diverted surface that coalesced
    reached no human. The bind row records the outcome (``coalesced_from_path``,
    ``coalesce_item`` in filed/unfiled/deduped/none, ``coalesce_left_entity_id``,
    ``coalesce_deduped_against``, ``coalesce_source_chunk_id``) so every coalesced divert is
    measurable from the ledger by key. Adds a human review path only — never merges.

    OI-1087 (session 143): the grouping key is :func:`km.claims.entity_lint.mint_twin_key` of the
    plan surface, so ONE name the extractor wrote two ways in one document (a Persian ZWNJ where
    the other spelling has a space, a stray bidi mark) coalesces like the cross-language case
    instead of minting two entities. Only would-be MINTS are grouped (a plan that bound to an
    existing entity is never touched), every spelling keeps its own verbatim alias row, and a
    sibling whose casefold surface differs from the survivor's binds on
    ``decision_path='format_variant_coalesce'`` (same-casefold siblings keep
    ``cross_language_coalesce``).
    """
    by_surface: dict[str, list[tuple[str, ...]]] = {}
    for key, plan in entity_plans.items():
        if plan.is_mint:
            by_surface.setdefault(mint_twin_key(plan.surface), []).append(key)
    for keys in by_surface.values():
        if len(keys) < 2:
            continue
        keys.sort()
        survivor = entity_plans[keys[0]]
        canonical_id = survivor.entity_id
        survivor.mint_audit_extra["coalesced_surfaces"] = [
            {"surface": entity_plans[k].surface, "language": entity_plans[k].language} for k in keys
        ]
        for k in keys[1:]:
            p = entity_plans[k]
            # Re-point BEFORE the redirect overwrites entity_id / decision_path (the stamp reads
            # both). The record's right side is p's abandoned uuid; after the re-point no ref
            # anywhere names it, so neither the queue nor the ledger records a never-minted
            # entity (the session-39 AM-1 property, now kept by re-pointing instead of dropping).
            stamp = _coalesce_repoint(p, survivor)
            bind_ref = build_bind_audit_ref(
                producer="resolve",
                entity_id=canonical_id,
                surface=p.surface,
                language=p.language,
                decision_path=(
                    CROSS_LANGUAGE_COALESCE_PATH
                    if k[0] == keys[0][0]
                    else FORMAT_VARIANT_COALESCE_PATH
                ),
                candidates=[],
                cfg=cfg,
                doc_id=doc_id,
                resolver_version=resolver_version,
            )
            bind_ref.update(stamp)
            p.audit_rows.append({"action": BIND_ACTION, "ref": bind_ref})
            p.entity_id = canonical_id
            p.is_mint = False
            p.mint_audit_action = None
            p.mint_audit_extra = {}
            p.decision_path = bind_ref["decision_path"]
            p.review_items = []
            p.unfiled_pair = None


def _max_conf(staged_claims: list[dict], key: tuple[str, ...]) -> float:
    confs = [
        float(c["extraction_conf"])
        for c in staged_claims
        if _surface_key(c["entity_surface"], c["language"]) == key
    ]
    return max(confs) if confs else 0.0


class _AttrObj:
    """Lightweight attribute-access view over a staged entity dict (type_guess/entity_class)."""

    __slots__ = ("surface", "entity_class", "type_guess", "identifiers")

    def __init__(self, se: dict):
        self.surface = se.get("surface")
        self.entity_class = se.get("entity_class")
        self.type_guess = se.get("type_guess")
        self.identifiers = se.get("identifiers", {})


# --- commit ---------------------------------------------------------------


def _stratum_failing(conn, cache: dict, language: str) -> bool:
    # T7-DA-8: the prospective (this stamp) and retroactive (advisory_sweep) FR-E2
    # halves MUST use the identical predicate. Both call km.claims.strata.stratum_failing
    # so they can never drift; the per-commit cache only memoizes it.
    if language not in cache:
        cache[language] = stratum_failing(conn, language)
    return cache[language]


# --- Part A (Task 4): claim_sightings + singleton -> advisory ---------------
#
# After the whole clustering loop, every staged claim's assertion identity is known
# (cluster_id for clustered claims; a span-bucketed text_assertion_key for text/unclustered
# claims — B2), so we vote-count the saturation passes each assertion was sighted in and
# demote singletons (votes == 1 at a per-chunk effective-N >= 3) to advisory. Recomputed each
# resolve run so a later corroborating run self-heals a stale ``single_sighting`` (M1).

#: char-span bucket for the text_assertion_key (B2): tolerates the small span jitter the model
#: introduces across saturation passes while keeping genuinely distinct text spans in separate
#: buckets (split-over-merge, invariant 4 — a coarse bucket would falsely merge two assertions
#: and inflate their votes, hiding a real singleton).
_TEXT_SPAN_BUCKET = 32

_SIGHTING_INSERT_SQL = text(
    "INSERT INTO km.claim_sightings (run_id, assertion_key, pass_no, doc_id, exemplar_claim_id) "
    "VALUES (:run, :akey, :pass_no, :doc, :cid) ON CONFLICT DO NOTHING"
)

#: add ``single_sighting`` to a claim's advisory_reason (idempotent — the NOT-ANY guard makes
#: a re-run a no-op) and force ``advisory`` true. Scoped by claim_id, so it can only ever touch
#: THIS doc's claim in THIS run (M1 — never degrade another doc's pre-existing cluster member).
_ADD_SINGLE_SIGHTING_SQL = text(
    "UPDATE km.claims "
    "SET advisory_reason = COALESCE(advisory_reason, '{}'::text[]) || ARRAY['single_sighting'], "
    "    advisory = true "
    "WHERE claim_id = :c "
    "  AND NOT ('single_sighting' = ANY(COALESCE(advisory_reason, '{}'::text[])))"
)

#: remove ``single_sighting`` and recompute ``advisory`` from what remains (a claim can still be
#: advisory for reference_plane / stratum_gate / force_accept). This is the self-heal path: when
#: a later run's votes rise to >= 2 the stale ``single_sighting`` is stripped (M1).
_REMOVE_SINGLE_SIGHTING_SQL = text(
    "UPDATE km.claims "
    "SET advisory_reason = array_remove(advisory_reason, 'single_sighting'), "
    "    advisory = COALESCE(array_length(array_remove(advisory_reason, 'single_sighting'), 1), 0) "
    "            > 0 "
    "WHERE claim_id = :c "
    "  AND 'single_sighting' = ANY(COALESCE(advisory_reason, '{}'::text[]))"
)


def _text_assertion_key(
    doc_id, char_start, char_end, modality, polarity, *, value_raw=None, fold: bool = False
) -> str:
    """B2 text_assertion_key = sha256(doc_id ‖ bucketed_char_span ‖ modality ‖ polarity).

    Text/unclustered claims have no ``cluster_id`` (``norm_key`` returns None), so they cannot
    key sightings on ``cluster_id.hex``; without this they'd get zero vote protection — the most
    hallucination-prone class. The span is bucketed (``_TEXT_SPAN_BUCKET``) so the same text
    assertion sighted across passes with jittered offsets still hashes to one key.

    ``fold`` (session 27, C2): substitute ``eff_polarity(polarity, value_raw)`` for the raw
    polarity — identity-only, config-gated (``[resolution].polarity_fold_enabled``, default
    off ⇒ byte-identical keys). The text key carries no value component (B2), so the fold
    marginally widens the known span-bucket over-merge; the shipped-vs-strict divergence
    (``_strict_proxy_key`` DOES carry the value token) is the built-in monitor, read in G-P."""
    if fold:
        polarity = eff_polarity(polarity or "", value_raw)
    sb = int(char_start) // _TEXT_SPAN_BUCKET
    eb = int(char_end) // _TEXT_SPAN_BUCKET
    raw = US.join([str(doc_id), f"{sb}:{eb}", modality or "", polarity or ""])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


#: OI-80 (telemetry-only): persist the two sighting-vote counts on a claim without touching any
#: advisory logic. ``sighting_votes`` is the SHIPPED key's distinct-pass count — the SAME number
#: single_sighting/advisory is decided on (the column just records it). ``strict_sighting_votes``
#: is the HONEST key's count (normalized entity/attribute/value + span-overlap island). Where the
#: two disagree (shipped >= 2 while strict == 1) the claim escaped demotion on a DIFFERENT fact's
#: votes sharing its 32-char bucket — the measured B2 over-merge. NOTHING reads these to change a
#: label; the pre-walk restraint is deliberate (see the OI-80 open item + D-IMPL entry).
_WRITE_SIGHTING_VOTES_SQL = text(
    "UPDATE km.claims SET sighting_votes = :v, strict_sighting_votes = :sv WHERE claim_id = :c"
)


def _normalize_surface(s: str | None) -> str:
    """NFKC + casefold + non-word-to-space + whitespace-collapse. The honest-identity surface
    normalization for the strict sighting key (mirrors saturation_forensics._normalize)."""
    if not s:
        return ""
    import unicodedata

    t = unicodedata.normalize("NFKC", s).casefold()
    return " ".join(("".join(ch if (ch.isalnum() or ch.isspace()) else " " for ch in t)).split())


def _strict_proxy_key(r: dict, *, fold: bool = False) -> tuple:
    """OI-80 honest proxy key: normalized (entity, attribute, value) + modality/polarity/scope.
    Unlike the shipped B2 key it carries the fact's identity, so two DISTINCT facts in one span
    bucket no longer pool votes. ``fold`` (session 27, C2) substitutes ``eff_polarity`` for the
    raw polarity — config-gated, default off (byte-identical keys); because this key DOES carry
    the value token, its divergence from the folded text key is the G-P over-merge monitor."""
    attr = (
        r["attribute_hint"]
        if r.get("attribute_hint") and r["attribute_hint"] != "new"
        else r.get("attribute_surface")
    )
    rv = recompute_value(r.get("value_type") or "", r.get("value_raw"))
    value_token: tuple = (
        ("rv", rv) if rv is not None else ("raw", _normalize_surface(r.get("value_raw")))
    )
    polarity = r.get("polarity") or ""
    if fold:
        polarity = eff_polarity(polarity, r.get("value_raw"))
    return (
        _normalize_surface(r.get("entity_surface")),
        _normalize_surface(attr),
        value_token,
        r.get("modality") or "",
        polarity,
        canonical_scope(r.get("scope") or {}),
    )


def _strict_votes(records: list[dict], *, fold: bool = False) -> dict[str, int]:
    """OI-80 honest-key distinct-pass votes per claim_id. Within each normalized-proxy-key group,
    claims whose spans do not overlap by >= 0.5 range-Jaccard are split into separate islands
    (so a genuinely repeated fact pools votes, but two facts that merely share a span bucket do
    not). Pure/in-memory — issues no SQL."""
    islands_by_npk: dict[tuple, list[list]] = {}
    strict_key_by_claim: dict[str, tuple] = {}
    for r in sorted(
        records, key=lambda x: (int(x["char_start"]), int(x["char_end"]), str(x["claim_id"]))
    ):
        npk = _strict_proxy_key(r, fold=fold)
        span = (int(r["char_start"]), int(r["char_end"]))
        islands = islands_by_npk.setdefault(npk, [])
        idx = None
        for i, env in enumerate(islands):
            if _range_jaccard(tuple(env), span) >= 0.5:
                islands[i] = [min(env[0], span[0]), max(env[1], span[1])]
                idx = i
                break
        if idx is None:
            islands.append([span[0], span[1]])
            idx = len(islands) - 1
        strict_key_by_claim[str(r["claim_id"])] = (npk, idx)
    passes_by_key: dict[tuple, set] = {}
    for r in records:
        k = strict_key_by_claim[str(r["claim_id"])]
        passes_by_key.setdefault(k, set()).update(int(p) for p in (r.get("passes") or []))
    return {cid: len(passes_by_key[k]) for cid, k in strict_key_by_claim.items()}


def _require_key_spans(staged_claims: list[dict]) -> None:
    """Refuse a staged v2 row whose support record has no VALUE ANCHOR (OI-603 lane L2, PLAN-r5
    Q15 (b)): :func:`support_key_span` raises :class:`km.claims.support.SupportSpanError` on one.
    Rows with no support record (every v1 run) are untouched and nothing is returned — the staged
    list is never altered here."""
    for c in staged_claims:
        support = c.get(SUPPORT_RECORD_KEY)
        if support is not None:
            support_key_span(support, c["char_start"], c["char_end"])


def _recovered_by_boundary(c: dict) -> bool:
    """W1-7 / OI-1132 (DESIGN-W17-SAFE-r1 2.4, C-13): a staged claim the safe form recovered (its support record
    carries the boundary key) writes NO sighting, so a recovered sighting never votes for a stored fact's row and can
    never keep a stored fact from being marked single-sighting."""
    sup = c.get(SUPPORT_RECORD_KEY)
    return isinstance(sup, dict) and sup.get(support_mod.BOUNDARY_KEY) is not None


def _sighting_record(c: dict, cluster_id, entity_id=None) -> dict:
    """One claim's sighting inputs: its assertion identity (``cluster_id`` or, when None, the
    text span) plus the valid-pass ordinals it was sighted in (``sighting_passes``, Task 3).

    OI-80: also carries the identity fields the HONEST (strict) sighting key needs
    (entity/attribute/value/scope), so ``_apply_sightings`` can compute a second, non-acting
    ``strict_sighting_votes`` alongside the shipped-key ``sighting_votes``. Both call sites pass
    the full payload claim dict ``c`` (which carries all of these).

    OI-603 lane L2 (PLAN-r5 Q15 (b)): the record's ``char_start`` / ``char_end`` are the claim's
    KEY span (:func:`km.claims.extract.support_key_span`) — for a v2 mint its VALUE ANCHOR
    (REQUIRED; a v2 record without one raises), so the B2 text-assertion key's 32-char bucket, the
    OI-80 islands and the semantic re-sighting span test never pool two facts of one sentence /
    table row; for a v1 row (no support record) its own span, exactly as before."""
    key_cs, key_ce = support_key_span(c.get(SUPPORT_RECORD_KEY), c["char_start"], c["char_end"])
    return {
        "claim_id": c["claim_id"],
        "chunk_id": c["chunk_id"],
        "cluster_id": cluster_id,
        # OI-487 lane R R.2: the semantic re-sighting key's entity component (a resolved id beats a surface).
        "entity_id": entity_id,
        "language": c.get("language"),
        "passes": list(c.get("sighting_passes") or []),
        "char_start": key_cs,
        "char_end": key_ce,
        "modality": c["modality"],
        "polarity": c["polarity"],
        # OI-80 strict-key inputs (telemetry-only).
        "entity_surface": c.get("entity_surface") or "",
        "attribute_surface": c.get("attribute_surface") or "",
        "attribute_hint": c.get("attribute_hint") or "",
        "value_type": c.get("value_type") or "",
        # session 75 ([P1]): the PRE-strip string, for the same reason as `claim_row` above —
        # `_text_assertion_key` and `_strict_proxy_key` both fold on it. A side effect worth
        # stating: the OI-80 strict key's value token now reads the extractor's string too, so
        # the strict telemetry stays comparable across the R1 flip instead of moving with it.
        "value_raw": polarity_norm_mod.fold_source_for_record(c),
        "scope": c.get("scope") or {},
    }


def _effective_n_by_chunk(conn, doc_id) -> dict:
    """chunk_id -> per-chunk effective-N (M6): the count of VALID saturation passes for that
    chunk, the denominator for the singleton test. Read from ``chunk_extractions.group_meta``
    (Task 3 writes ``effective_n`` per chunk) NOT the doc-level ``n_passes`` — a chunk whose
    passes 2–3 of 3 truncated has effective_n == 1 and must not be demoted for votes == 1.
    Missing / legacy group_meta -> 0 (no demotion)."""
    rows = conn.execute(
        text("SELECT chunk_id, group_meta FROM km.chunk_extractions WHERE doc_id = :d"),
        {"d": doc_id},
    ).all()
    out: dict = {}
    for row in rows:
        gm = row.group_meta or {}
        out[row.chunk_id] = int(gm.get("effective_n") or 0)
    return out


def _apply_sightings(
    conn,
    *,
    doc_id,
    run_id,
    records: list[dict],
    fold: bool = False,
    key_mode: str = "shipped",
    demote: bool = True,
    span_floor: float = resighting_mod.FLOOR_DEFAULT,
    policy=None,
    embedder=None,
) -> dict:
    """POST-LOOP (M1) sightings write + singleton->advisory recompute for one resolve run.

    ``fold`` (session 27, C2) threads ``[resolution].polarity_fold_enabled`` into the two
    key functions this pass computes (``_text_assertion_key`` / ``_strict_proxy_key``);
    default off ⇒ byte-identical keys.

    OI-487 lane R R.2 (session 109): ``key_mode`` picks the GOVERNING key — ``"shipped"`` (cluster id / B2 text
    key, byte-identical to before) or ``"semantic"`` (:mod:`km.claims.resighting`'s MATCH-only group). ONLY the
    governing key writes ``km.claim_sightings`` (two writers under one run_id would double-count in the vote read);
    the others are computed in memory. ``demote=False`` is R-108-8's report-only route: votes and sightings are still
    written and the self-heal REMOVE still runs, only the ADD of ``single_sighting`` is skipped. Returns the
    per-document census the caller writes as the ``claim.sighting_key`` audit row."""
    pol = policy or resighting_mod.fm.load_policies()[resighting_mod.POLICY_ID]
    report: dict = {
        "sighting_key_version": resighting_mod.VERSION,
        "governing_key": key_mode,
        "demote": bool(demote),
        "band_pinned": bool(pol.attribute_band.pinned),
        "policy_id": pol.id,
        "policy_sha": pol.sha256,
        "span_jaccard_floor": float(span_floor),
        "records": len(records),
        "eligible": 0,
        "demoted": 0,
        "singletons": {},
    }
    if not records:
        return report
    if key_mode not in resighting_mod.SIGHTING_KEYS:
        raise resighting_mod.ResightingRefused(f"unknown sighting key {key_mode!r}")
    eff_n = _effective_n_by_chunk(conn, doc_id)

    # 1. Resolve each record's assertion_key (clustered -> cluster_id.hex; text -> B2 key) and
    #    write its sightings. The PK (run_id, assertion_key, pass_no) + ON CONFLICT DO NOTHING
    #    makes two claims of one assertion in one pass count as a single vote for free.
    #    OI-487 R.2: the semantic key's groups are computed in memory for EVERY record; under
    #    key_mode "semantic" the group key ("s1:" + smallest member claim_id) is what gets written.
    semantic = resighting_mod.key_by_chunk(
        records, policy=pol, embedder=embedder, span_jaccard_floor=span_floor, fold=fold
    )
    for r in records:
        cl = r["cluster_id"]
        r["shipped_key"] = (
            cl.hex
            if cl is not None
            else _text_assertion_key(
                doc_id,
                r["char_start"],
                r["char_end"],
                r["modality"],
                r["polarity"],
                value_raw=r.get("value_raw"),
                fold=fold,
            )
        )
        r["assertion_key"] = (
            semantic[str(r["claim_id"])].group if key_mode == "semantic" else r["shipped_key"]
        )
        for pass_no in r["passes"]:
            conn.execute(
                _SIGHTING_INSERT_SQL,
                {
                    "run": run_id,
                    "akey": r["assertion_key"],
                    "pass_no": int(pass_no),
                    "doc": doc_id,
                    "cid": r["claim_id"],
                },
            )

    # 2. votes = count(distinct pass_no) per assertion_key for THIS run only (M1: the run is
    #    single-doc, so votes reflect only this doc's sightings — clusters that span docs are
    #    never cross-contaminated).
    votes = {
        row.assertion_key: int(row.votes)
        for row in conn.execute(
            text(
                "SELECT assertion_key, count(DISTINCT pass_no) AS votes "
                "FROM km.claim_sightings WHERE run_id = :r GROUP BY assertion_key"
            ),
            {"r": run_id},
        ).all()
    }
    # the NON-governing shipped count, in memory (telemetry for the census row only)
    shipped_passes: dict[str, set[int]] = {}
    for r in records:
        shipped_passes.setdefault(r["shipped_key"], set()).update(int(p) for p in r["passes"])

    # 3. m4: a cluster with independent-doc corroboration (>= 2 distinct doc_ids) is never
    #    demoted even at votes == 1 — cross-document agreement outweighs one run's single sighting.
    multidoc: dict = {}

    def _corroborated(cluster_id) -> bool:
        if cluster_id not in multidoc:
            # F1 (review): a demoted/advisory or superseded member is NOT independent-doc
            # corroboration — counting it would let repeated cross-doc fabrication launder itself
            # canonical via its own prior demoted garbage. Only canonical members corroborate.
            n = conn.execute(
                text(
                    "SELECT count(DISTINCT doc_id) FROM km.claims WHERE cluster_id = :c"
                    " AND NOT COALESCE(advisory, false) AND superseded_by IS NULL"
                ),
                {"c": cluster_id},
            ).scalar_one()
            multidoc[cluster_id] = int(n) >= 2
        return multidoc[cluster_id]

    # OI-80: honest-key distinct-pass votes per claim (telemetry-only; computed once, in memory).
    strict_votes = _strict_votes(records, fold=fold)

    # 4. Recompute single_sighting per claim: ADD for a genuine singleton (votes == 1 at a
    #    per-chunk effective-N >= 3, not multi-doc-corroborated), else self-heal-REMOVE. Scoped
    #    per claim_id, so only this doc's claims in this run are ever touched (M1). Clustered ->
    #    each staged member row; text -> the claim row directly (B2).
    #
    #    OI-80 (NON-ACTING): `demote` MUST stay a function of `v` — the GOVERNING key's vote — so
    #    advisory labels are unchanged under key_mode "shipped". Measured, the shipped B2
    #    key over-merges (D-IMPL-92 corrected figures: 23.5% of keys pool >=2 distinct facts;
    #    36.5% of claims escape demotion on another fact's votes; honest-key singleton rate
    #    83.6% vs the shipped 63.4%). Persisting BOTH
    #    counts makes that queryable on the walk without a re-extract.
    singles: Counter = Counter()
    eff_n_missing = 0
    for r in records:
        v = votes.get(r["assertion_key"], 0)
        n_eff = eff_n.get(r["chunk_id"], 0)
        if n_eff == 0:
            eff_n_missing += 1
        corroborated = r["cluster_id"] is not None and _corroborated(r["cluster_id"])
        eligible = n_eff >= 3 and not corroborated
        sv = semantic[str(r["claim_id"])]
        if eligible:
            report["eligible"] += 1
            kind = "text" if r["cluster_id"] is None else "structured"
            for name, n in (
                ("shipped", len(shipped_passes[r["shipped_key"]])),
                ("strict", strict_votes.get(str(r["claim_id"]), 0)),
                ("semantic_lower", sv.lower),
                ("semantic_upper", sv.upper),
            ):
                if n == 1:
                    singles[f"{name}.{kind}"] += 1
        do_demote = demote and v == 1 and eligible
        if do_demote:
            report["demoted"] += 1
        conn.execute(
            _ADD_SINGLE_SIGHTING_SQL if do_demote else _REMOVE_SINGLE_SIGHTING_SQL,
            {"c": r["claim_id"]},
        )
        # OI-80 telemetry: persist the governing-key vote (the same `v` the demotion used) and the
        # honest-key vote, in the same per-claim statement pass. Reads nothing back; changes no label.
        conn.execute(
            _WRITE_SIGHTING_VOTES_SQL,
            {"v": v, "sv": strict_votes.get(str(r["claim_id"]), 0), "c": r["claim_id"]},
        )
    report["singletons"] = dict(sorted(singles.items()))
    report["eff_n_missing"] = eff_n_missing
    if eff_n_missing:
        # F3 (review) / OI-29: a saturation run whose staged chunk lacks group_meta.effective_n
        # silently DISABLES singleton demotion for that chunk (fail-open n_eff=0) — fabrication
        # garbage there would stand undemoted. Make it discoverable rather than silent.
        logger.warning(
            "resolve: singleton demotion disabled for %d staged claim(s) in run %s — their chunk "
            "carried no group_meta.effective_n (stale/transitional state)",
            eff_n_missing,
            run_id,
        )
    return report


#: Tier-1.5 span-overlap floor (character-range Jaccard). Same 0.5 notion Task 3's within-pass
#: dedup uses (:func:`km.claims.extract._range_jaccard`, `extract.py:842`) — a re-emission whose
#: span overlaps a superseded sibling by >= this fraction is the SAME textual assertion resurrected.
_TIER15_SPAN_OVERLAP = 0.5

#: born-advisory a re-emitted claim that resurrects a human-superseded fact (Task 7). Reason-array
#: convention (mirrors ``_ADD_SINGLE_SIGHTING_SQL``): APPEND ``supersession_pending`` and force
#: ``advisory`` true — NEVER a bare boolean flip; ``advisory`` is recomputed from the array, so
#: single_sighting / reference_plane / stratum_gate / force_accept already present are untouched.
#: The NOT-ANY guard makes a re-run idempotent (one review item's flag, not one per resolve). There
#: is deliberately NO self-heal REMOVE (unlike single_sighting): a detected resurrection stays
#: pending until a human adjudicates — auto-stripping it would silently re-open the hole.
_ADD_SUPERSESSION_PENDING_SQL = text(
    "UPDATE km.claims "
    "SET advisory_reason = COALESCE(advisory_reason, '{}'::text[]) || ARRAY['supersession_pending'], "
    "    advisory = true "
    "WHERE claim_id = :c "
    "  AND NOT ('supersession_pending' = ANY(COALESCE(advisory_reason, '{}'::text[])))"
)


def _detect_supersession_resurrection(conn, emitted: list[dict], doc: dict) -> None:
    """DETECTOR ONLY (invariant 3) — close the supersession *resurrection* hole (Task 7 / Trap 1).

    ``apply_relinks`` only RESTORES a supersession pointer onto an IDENTICAL ``claim_id``
    (`reextract.py:389`); a re-drain that re-reads the span with jitter mints a NEW ``claim_id``
    and today silently resurrects a fact a human already superseded. For each newly-emitted
    clustered claim A' whose resolved cluster still CONTAINS a member carrying ``superseded_by``
    (the human's supersession) AND whose span has Tier-1.5 overlap with that superseded member,
    this: (1) files a ``review_items(kind='supersession')`` row (reextract.py:99 shape) and
    (2) marks A' born-advisory via the reason-array convention. It **NEVER writes
    ``superseded_by``** — humans adjudicate (invariant 3).

    Why detector-only, not auto-inherit: a CORRECTED reading of the same span can land in the
    same coarse ``norm_key`` bucket; auto-inheriting the supersession would silently suppress the
    correction (invariant-3 violation, Trap 1). Auto-inheritance is DEFERRED as a future OI —
    "supersession auto-inheritance, value-agreement-gated (precondition
    ``compare.values_conflict(...) is False`` + audit + eval gate)".

    SCOPE + M7 LIMIT (honest): this catches only the RE-DRAIN case — the old superseded claim is
    still present in the cluster alongside A'. It is BLIND to the delete paths:
    ``reextract`` / ``teardown_doc_claims`` capture only INBOUND ``superseded_by``
    (`reextract.py:195-205`); a DELETED claim's own OUTBOUND ``superseded_by`` dies with the row,
    so after a re-extract / the Task-9 corpus re-ingest the cluster has NO superseded member and
    the human supersession is dropped. That durable fix is the M7 OI already filed via the Task-6
    commit ("capture deleted claims' outbound ``superseded_by`` in the teardown/relink record") —
    referenced here, NOT re-filed.
    """
    clustered = [e for e in emitted if e["cluster_id"] is not None]
    if not clustered:
        return
    emitted_ids = {e["claim_id"] for e in clustered}
    # Per-cluster cache (mirrors _apply_sightings' _corroborated pattern — one SELECT per distinct
    # cluster, not per claim). Only members OTHER than this run's fresh emissions can be the
    # superseded precedent.
    superseded_cache: dict = {}

    def _superseded_members(cluster_id):
        if cluster_id not in superseded_cache:
            rows = conn.execute(
                text(
                    "SELECT claim_id, char_start, char_end, superseded_by, doc_id "
                    "FROM km.claims WHERE cluster_id = :c AND superseded_by IS NOT NULL"
                ),
                {"c": cluster_id},
            ).all()
            superseded_cache[cluster_id] = [r for r in rows if r.claim_id not in emitted_ids]
        return superseded_cache[cluster_id]

    for e in clustered:
        for sib in _superseded_members(e["cluster_id"]):
            overlap = _range_jaccard(
                (int(e["char_start"]), int(e["char_end"])),
                (int(sib.char_start), int(sib.char_end)),
            )
            if overlap < _TIER15_SPAN_OVERLAP:
                continue
            # (1) file a supersession review item (winner supersedes loser): the surviving human
            # winner (``sib.superseded_by``) is proposed to supersede the resurrected re-emission.
            _insert_review_item(
                conn,
                {
                    "kind": "supersession",
                    "ref": {
                        "basis": "resurrection_pending",
                        "winner_claim_id": str(sib.superseded_by),
                        "loser_claim_id": e["claim_id"],
                        "tension_id": None,
                        "entity_id": str(e["entity_id"]),
                        "attribute_id": str(e["attribute_id"]),
                        "new_doc_id": str(doc["doc_id"]),
                        "old_doc_id": str(sib.doc_id),
                        # the still-present superseded sibling that set the precedent (audit context)
                        "superseded_sibling_claim_id": sib.claim_id,
                    },
                },
            )
            # (2) born-advisory (reason-array convention); (3) NO superseded_by write (invariant 3).
            conn.execute(_ADD_SUPERSESSION_PENDING_SQL, {"c": e["claim_id"]})
            break  # one review item per re-emission suffices


def _resolve_attributes_sorted(
    conn, cfg: dict, doc: dict, staged_claims: list[dict]
) -> tuple[dict[str, UUID], list[dict]]:
    """Resolve every attribute surface of one document: ``({casefold surface: attribute_id}, review items)``.

    OI-1071: the mint (``_MINT_ATTRIBUTE_SQL``, ``ON CONFLICT (store_id, canonical_name) DO NOTHING``) takes a lock on
    the unique-index entry of each NEW name until the stage's transaction commits. Two resolve workers minting
    overlapping names in different orders could each hold one name and wait on the other's (one e-Smoke deadlock,
    PostgreSQL cancelled one attempt). So the surfaces are resolved in ONE fixed order — sorted by the name the mint
    inserts (the surface; the conflict key), then the cache key — and every transaction takes those locks in the same
    order. The same claim as before speaks for each cache key: the FIRST staged claim carrying it (its surface, hint,
    value type, chunk and claim id). Only the resolution ORDER moved from claim order to name order.

    W1-7 / OI-1132: a recovered claim (:func:`_recovered_by_boundary`) speaks for a key only when no other claim of the
    document carries it, so it never supplies the hint or value type of a stored fact's attribute (the sort is stable:
    with no recovered claim the order is as before).
    """
    first: dict[str, dict] = {}
    for c in sorted(staged_claims, key=_recovered_by_boundary):
        first.setdefault(property_name(c["attribute_surface"]).casefold(), c)
    # A canonical hint can name a joining-script property even on a Latin surface.
    needs_joined = any(
        has_joining_letter(c["attribute_surface"])
        or has_joining_letter(c.get("attribute_hint") or "")
        for c in first.values()
    )
    joined_names = _joined_names(conn) if needs_joined else None
    attr_cache: dict[str, UUID] = {}
    attr_reviews: list[dict] = []
    for akey, c in sorted(
        first.items(), key=lambda kv: (property_name(kv[1]["attribute_surface"]), kv[0])
    ):
        aid, reviews = resolve_attribute(
            conn,
            cfg,
            surface=c["attribute_surface"],
            hint=c.get("attribute_hint", "new"),
            value_type=c["value_type"],
            doc_id=doc["doc_id"],
            chunk_id=c["chunk_id"],
            claim_id=c["claim_id"],
            joined_names=joined_names,
        )
        attr_cache[akey] = aid
        attr_reviews.extend(reviews)
    return attr_cache, attr_reviews


def _commit(conn, job: Job, ctx: StageContext, prep: ResolvePrep) -> StageResult:
    cfg = ctx.config.toml
    doc = prep.doc
    if not doc:
        return StageResult()
    rv = prep.resolver_version
    # CL-2: read ONCE per document, strict (a non-bool fails the stage loudly, never silently ON/OFF).
    ft_enabled = ft_mod.advisory_enabled(cfg)
    # C-1 (OI-1191, owner R-147-18 / R-147-20): the §5.1 reference-plane downgrade, read ONCE per document, strict.
    rp_enabled = rp_mod.advisory_enabled(cfg)

    # 1. Advisory locks over EVERY touched entity, sorted text order (M31).
    entity_ids = {str(p.entity_id) for p in prep.entity_plans.values()}
    for eid in sorted(entity_ids):
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:e))"), {"e": eid})
    # 1b. K3 lane L2 (CONTRACT-K3 3.8 L2 ASKS TWICE): with [graph].enabled on, every join planned in prepare is asked
    #     again in statements begun after the locks; a join may become a mint, never the reverse.
    if prep.graph is not None:
        _graph_confirm(conn, cfg, prep)
        entity_ids = {str(p.entity_id) for p in prep.entity_plans.values()}
    else:  # OI-1275: the legacy path asks again too
        plans = prep.entity_plans.values()
        held = require_bindable(
            conn, doc["doc_id"], entity_ids, (p.entity_id for p in plans if p.is_mint)
        )
        for p in plans:  # OI-1276: a bind to a holder stands, without an alias row (H-2)
            if str(p.entity_id) in held:
                p.standing = "holder"

    # 2. Mint ALL entities first, THEN upsert every alias. A cross-language coalesced
    #    plan (is_mint=False) points its alias at another plan's fresh mint; the canonical
    #    mint (chosen by _coalesce as the SORTED-first key) may fall AFTER the redirected
    #    sibling in this insertion-ordered dict, so a single combined loop would insert an
    #    alias before its entity is minted -> entity_aliases_entity_id_fkey violation
    #    (observed on the bilingual 'Энигма'/'Enigma' doc). Two phases make it order-safe.
    for plan in prep.entity_plans.values():
        _mint_entity(conn, plan, rv)
    alias_created_by_key: dict[tuple[str, ...], bool] = {}
    for plan in prep.entity_plans.values():
        alias_created_by_key[plan.key] = _upsert_alias(conn, plan, rv)

    # 3. Resolve attributes (cached per attribute surface; OI-1071: all of them first, sorted) + their review items.
    stratum_cache: dict = {}
    inserted_by_entity: dict[UUID, int] = {}
    # OI-487 lane Q2: the identity half of [claims].value_canon_enabled (read once per document).
    canon_on = value_canon_mod.value_canon_enabled(cfg)
    canon_identifiers: Counter = Counter()
    duplicate_claims = 0  # M30(4): in-batch / re-run duplicate claim_ids no-op'd via ON CONFLICT
    judge_rescues: list[
        dict
    ] = []  # R-131-18: the minted judge rescues of this document (claim.judge_rescue)

    # Part A (Task 4): the saturation run_id threaded from the extract NextJob. Absent for a
    # non-saturation / legacy single-pass extract — in that case nothing staged carries
    # sighting_passes and the whole sightings/vote/advisory pass below is skipped.
    sat_run_id = job.payload.get("run_id")
    sat_run_id = uuid.UUID(sat_run_id) if sat_run_id else None
    sighting_records: list[dict] = []
    # Task 7: NEWLY-INSERTED clustered claims this run (claim_id/cluster_id/span/entity/attr) —
    # the resurrection detector's input. Distinct from ``sighting_records`` (which also carries
    # ON CONFLICT duplicates and is saturation-gated): a resurrection is a NEW claim_id, and the
    # detector must protect re-extracts whether or not this run is a saturation run.
    emitted_claims: list[dict] = []

    # OI-1071: every attribute surface of the document is resolved (and so possibly minted) BEFORE the claims loop,
    # in SORTED name order, so two concurrent resolve transactions take km.attributes' unique-index locks in the same
    # order and cannot deadlock on the ON CONFLICT mint.
    attr_cache, attr_reviews = _resolve_attributes_sorted(conn, cfg, doc, prep.staged_claims)
    # DESIGN-ATTRIBUTES r1 P1 (RC6): the tolerances of exactly the attributes this document's claims resolved to, read
    # AFTER they are resolved (a row minted above carries its stored '{}'), never every km.attributes row. Every claim's
    # attribute id below comes from attr_cache, so a key the keyed read did not load is a bug and fails loudly.
    tolerances = _load_tolerances_for_attributes(conn, attr_cache.values())

    for c in prep.staged_claims:
        akey = property_name(c["attribute_surface"]).casefold()
        attribute_id = attr_cache[akey]
        entity_id = prep.entity_plans[prep.claim_key(c)].entity_id

        reasons: list[str] = []
        # §5.1: the staged fact (reference-plane principle / finding) is extract's, recorded in every lever state;
        # the reason is appended only while [claims].reference_plane_advisory is on (km.claims.reference_plane).
        if rp_mod.reason_applies(enabled=rp_enabled, staged=c):
            reasons.append(rp_mod.ADVISORY_REASON)
        if _stratum_failing(conn, stratum_cache, c["language"]):
            reasons.append("stratum_gate")
        if doc["status"] == "degraded":
            reasons.append("force_accept")
        if doc.get("encoding_residue"):
            reasons.append(ENCODING_RESIDUE_REASON)
        # OI-487 W13: set by ce_mod.apply_to_staged only when the km.toml-only lever is on.
        if c.get(ce_mod.RECORD_KEY):
            reasons.append(ce_mod.ADVISORY_REASON)
        # CL-2 (R-126-8 option A): a figure-transcription claim stays advisory while
        # [claims].figure_text_advisory is on (claim-eligible source types only, R-126-8's
        # scope). The staged fact is extract's.
        if ft_mod.reason_applies(enabled=ft_enabled, source_type=doc["source_type"], staged=c):
            reasons.append(ft_mod.ADVISORY_REASON)
        # OCRCONF (R-130-18): flagged by ocr_conf_mod.apply_to_staged only when the km.toml-only lever is on.
        if c.get(ocr_conf_mod.RECORD_KEY):
            reasons.append(ocr_conf_mod.ADVISORY_REASON)
        if c.get(digit_region_mod.RECORD_KEY):
            reasons.append(digit_region_mod.ADVISORY_REASON)
        # OI-603 lane L2 (R-131-12): a claim the v2 support validator read PARTIAL is stored
        # ADVISORY with reason 'support_partial' (joins the multi-reason array; advisory claims
        # stay out of the contradiction engine). Only a v2 mint carries a support record — v1 rows
        # never reach this branch.
        c_support = c.get(SUPPORT_RECORD_KEY)
        if c_support is not None and c_support.get("verdict") == "PARTIAL":
            reasons.append(SUPPORT_PARTIAL_REASON)
        # W1-7 / OI-1132 (owner R-147-149; DESIGN-W17-SAFE-r1 2.5): a claim the SAFE FORM recovered carries its own
        # element too, keyed on the record's boundary key ALONE; the guard RAISES on a boundary record that is not
        # PARTIAL or whose judge acted (a code defect: the stage rolls back)
        # support-v2.15 (OI-1255): the record's rule names the element (the safe form, or a denial with no word like "not")
        recovered = support_mod.recovery_advisory_reason(c_support)
        if recovered is not None:
            reasons.append(recovered)
        advisory = bool(reasons)

        inserted = conn.execute(
            text(
                "INSERT INTO km.claims "
                "  (claim_id, doc_id, chunk_id, char_start, char_end, quote, entity_id, "
                "   entity_surface, attribute_id, attribute_surface, value_type, value_raw, "
                "   value_norm, modality, polarity, scope, asserted_at, source_type, "
                "   authority_tier, source_confidence, extraction_conf, language, "
                "   extractor_version, resolver_version, advisory, advisory_reason, "
                "   resolution_path, value_raw_extractor, support) "
                "VALUES (:claim_id, :doc_id, :chunk_id, :cs, :ce, :quote, :entity_id, "
                "  :esurf, :attribute_id, :asurf, :vtype, :vraw, CAST(:vnorm AS jsonb), "
                "  CAST(:mod AS km.modality), :pol, CAST(:scope AS jsonb), :asserted, "
                "  CAST(:stype AS km.source_type), :atier, :sconf, :econf, :lang, "
                "  :extv, :resv, :adv, CAST(:areason AS text[]), :rpath, :vrawx, "
                "  CAST(:support AS jsonb)) "
                "ON CONFLICT (claim_id) DO NOTHING RETURNING claim_id"
            ),
            {
                "claim_id": c["claim_id"],
                "doc_id": doc["doc_id"],
                "chunk_id": c["chunk_id"],
                "cs": c["char_start"],
                "ce": c["char_end"],
                "quote": c["quote"],
                "entity_id": entity_id,
                "esurf": c["entity_surface"],
                "attribute_id": attribute_id,
                "asurf": c["attribute_surface"],
                "vtype": c["value_type"],
                "vraw": c["value_raw"],
                # session 75 (review round 1, B1): the extractor's own `value_raw` on the rows
                # R1 stripped, NULL elsewhere — the DURABLE half of the [P1] order trap. Every
                # later re-derivation of an identity key (`cluster` repair, the entity-merge
                # relink) folds on this, or it re-keys the stripped row out of the cluster this
                # `_commit` just put it in (migration 0042).
                "vrawx": c.get(polarity_norm_mod.RECORD_EXTRACTOR_KEY),
                # OI-603 lane L2 (migration 0056): the v2 support record, NULL for a v1 mint.
                "support": json.dumps(c_support, sort_keys=True) if c_support is not None else None,
                "vnorm": json.dumps(c["value_norm"]) if c["value_norm"] is not None else None,
                "mod": c["modality"],
                "pol": c["polarity"],
                "scope": json.dumps(c["scope"]),
                "asserted": doc["doc_date"],
                "stype": doc["source_type"],
                "atier": doc["authority_tier"],
                "sconf": c["source_confidence"],
                "econf": c["extraction_conf"],
                "lang": c["language"],
                "extv": prep.extractor_version,
                "resv": rv,
                "adv": advisory,
                "areason": _pg_text_array(reasons),
                # OI-151: the resolver decision path that chose THIS claim's entity,
                # denormalized onto the claim in the same transaction (migration 0028 —
                # the bind ledger answers a different question; see its header).
                "rpath": prep.entity_plans[prep.claim_key(c)].decision_path or None,
            },
        ).first()
        if inserted is None:
            duplicate_claims += 1  # M30(4) Gate-C-style counter (observability)
            if sat_run_id is not None:
                # M1: attach was skipped for this duplicate, but its sighting must still be
                # written — FETCH the existing claim's cluster_id so its vote counts toward the
                # assertion (a within-run/ re-run duplicate is still evidence of a sighting).
                existing_cluster = conn.execute(
                    text("SELECT cluster_id FROM km.claims WHERE claim_id = :c"),
                    {"c": c["claim_id"]},
                ).scalar()
                # W1-7 (2.4, C-13): a recovered claim writes no sighting
                if not _recovered_by_boundary(c):
                    sighting_records.append(_sighting_record(c, existing_cluster, entity_id))
            continue  # idempotent: claim already present, cluster/count unchanged

        inserted_by_entity[entity_id] = inserted_by_entity.get(entity_id, 0) + 1
        # R-131-18: a claim minted through a judge rescue (its support record says the judge ACTED) is counted for the
        # document's ONE `claim.judge_rescue` audit row below.
        if judge_rescue_mod.is_rescue(c_support):
            judge_rescues.append(judge_rescue_mod.rescue_entry(c["claim_id"], c_support))
        if canon_on and c["value_type"] == "identifier" and c["value_norm"] is not None:
            canon_identifiers[value_canon_mod.identifier_kind(c["value_norm"])] += 1

        # 4. Attach to corroboration cluster.
        claim_row = {
            "claim_id": c["claim_id"],
            "entity_id": entity_id,
            "attribute_id": attribute_id,
            "value_type": c["value_type"],
            # Part A: norm_key recomputes the pass-stable key from this — and session 75
            # ([P1], D-IMPL-258): under R1 the staged row's `value_raw` has had its leading
            # negation token stripped, so the compare-time fold (`eff_polarity` inside
            # `norm_key`) would see no token, fold the row to itself and recover nothing —
            # R1 and the FLIP would cancel on exactly the double-encoded rows OI-169 is about.
            # `fold_source_for_record` hands back the PRE-strip string. Exact, not
            # approximate: the only value parts that read `value_raw` are quantity and date,
            # and `polarity_norm.normalize` refuses both outright, so a record carrying a
            # pre-strip string is never one whose value part could move.
            "value_raw": polarity_norm_mod.fold_source_for_record(c),
            "value_norm": c["value_norm"],
            "modality": c["modality"],
            "polarity": c["polarity"],
            "authority_tier": doc["authority_tier"],
            "asserted_at": doc["doc_date"],
            # FA-27 wiring (lane H-VERSION): a Farsi Jalali date keys on the converter, not the model's conversion.
            "language": c["language"],
        }
        cluster_id = attach_to_cluster(
            conn,
            claim_row=claim_row,
            tolerance=tolerances.get(attribute_id, {}),
            # Session 27 (C2): the eff_polarity fold, threaded into norm_key. Config-gated,
            # default off — byte-identical clustering until the km.toml flip.
            fold=_polarity_fold_enabled(cfg),
            # OI-147: the interval identity key part, threaded from
            # [contradiction] interval_compare_enabled. Default off -> byte-identical keys.
            intervals=interval_compare_enabled(cfg),
            # OI-487 lane Q2: identifier canon keys, [claims].value_canon_enabled (default off).
            canon=canon_on,
        )
        if cluster_id is not None:
            conn.execute(
                text("UPDATE km.claims SET cluster_id = :cl WHERE claim_id = :c"),
                {"cl": cluster_id, "c": c["claim_id"]},
            )

        # W1-7 (2.4, C-13): a recovered claim writes no sighting
        if sat_run_id is not None and not _recovered_by_boundary(c):
            sighting_records.append(_sighting_record(c, cluster_id, entity_id))
        emitted_claims.append(
            {
                "claim_id": c["claim_id"],
                "cluster_id": cluster_id,
                "char_start": c["char_start"],
                "char_end": c["char_end"],
                "entity_id": entity_id,
                "attribute_id": attribute_id,
            }
        )

    # 4b. Part A sightings + singleton -> advisory. POST-LOOP (M1): cluster_id and per-cluster
    # votes only exist after the whole clustering loop above. Scoped to this doc's claims in this
    # run; recomputed from sightings each run so a later corroborating run self-heals a stale
    # single_sighting.
    if sat_run_id is not None:
        # OI-487 lane R R.2 (session 109): which key GOVERNS the vote and whether a singleton is demoted at all
        # (R-108-8 / R-108-21) — both km.toml-only; `sighting_key` REFUSES "semantic" before M4 (R.2 (viii)).
        sighting_report = _apply_sightings(
            conn,
            doc_id=doc["doc_id"],
            run_id=sat_run_id,
            records=sighting_records,
            fold=_polarity_fold_enabled(cfg),
            key_mode=resighting_mod.sighting_key(cfg),
            demote=resighting_mod.demote_enabled(cfg),
            span_floor=resighting_mod.span_floor(cfg),
            embedder=prep.sighting_embedder,
        )
        # ONE claim.sighting_key row per resolved saturation document, in EVERY lever state: the loaded-code marker
        # and the four keys' singleton counts side by side (report-only until R-108-21 is decided).
        _audit(
            conn,
            "resolver",
            resighting_mod.AUDIT_ACTION,
            {"doc_id": str(doc["doc_id"]), "run_id": str(sat_run_id), "resolver_version": rv}
            | sighting_report,
        )

    # 4c. Part A (Task 7): supersession resurrection detector — DETECTOR ONLY (invariant 3).
    # Placed AFTER _apply_sightings so a later self-heal REMOVE of single_sighting cannot clear
    # ``advisory`` out from under a pending supersession (supersession_pending stays in the array
    # -> advisory recomputes true). Runs unconditionally (the resurrection hole is not
    # saturation-specific); a no-superseded-member cluster is a cheap empty SELECT.
    _detect_supersession_resurrection(conn, emitted_claims, doc)

    # 5. Maintain entity claim_count.
    for eid, n in inserted_by_entity.items():
        conn.execute(
            text("UPDATE km.entities SET claim_count = claim_count + :n WHERE entity_id = :e"),
            {"n": n, "e": eid},
        )

    # 5b. K3 lane L2 (DESIGN-KG 1.3; CONTRACT-K3 3.2, 3.3): the document's mentions (claim subjects, listed-only), the
    #     earlier listed-only mentions of a name it now holds alone, the hand-overs to the link stage, the counts.
    if prep.graph is not None:
        _graph_after(conn, prep)

    # 6. Review items + mint audit.
    review_items: list[dict] = []
    # Dedupe identical audit rows per doc within this run (session-16b: a declined hard-id token
    # recurring on several surfaces writes ONE row). OI-151 bind rows carry their own
    # surface/language/entity, so two distinct binds can never share a fingerprint.
    hard_id_seen: set[str] = set()
    for plan in prep.entity_plans.values():
        review_items.extend(plan.review_items)
        if plan.mint_audit_action:
            _audit(
                conn,
                "resolver",
                plan.mint_audit_action,
                _mint_audit_ref(plan, doc_id=doc["doc_id"], rv=rv),
            )
        for row in plan.audit_rows:
            # 2a: the ledger's commit-time fields (alias creation + bound claim count) are only
            # knowable HERE — after the alias upsert and the claims loop. Filled before the
            # fingerprint so two binds of the same surface can never collapse into one row.
            _fill_translit_ledger(
                conn, plan, row, doc["doc_id"], alias_created_by_key.get(plan.key, False)
            )
            fingerprint = json.dumps([row["action"], row["ref"]], sort_keys=True, default=str)
            if fingerprint in hard_id_seen:
                continue
            hard_id_seen.add(fingerprint)
            _audit(conn, "resolver", row["action"], row["ref"])
    review_items.extend(attr_reviews)
    for item in review_items:
        _insert_review_item(conn, item)

    # 6a-bis. A14 (OI-157) / B-ii (OI-249): ONE row per resolved document recording what the
    # write-time normaliser did — counters by action and by planner reason, the flags in force,
    # and BOUNDED examples carrying both the model's number and the code's. Same transaction as
    # the claims it describes, so there is no state in which the rows landed without their
    # ledger entry. It is also the "workers execute the code they LOADED" marker: this row
    # cannot exist unless the restarted workers imported the module.
    if prep.write_norm.should_audit():
        _audit(
            conn,
            "resolver",
            "claim.si_normalize",
            prep.write_norm.audit_ref(doc_id=doc["doc_id"], run_id=sat_run_id, rv=rv),
        )

    # 6a-ter. OI-123 / OI-169 (D-IMPL-258 decision 3b): the same contract for the write-time
    # POLARITY normaliser — ONE row per resolved document that carried `negates` claims,
    # counters + the two levers in force + bounded examples carrying the extractor's own
    # `value_raw`, in the same transaction as the claims it describes. It is this route's
    # "workers execute the code they LOADED" marker.
    if prep.polarity_norm.should_audit():
        _audit(
            conn,
            "resolver",
            polarity_norm_mod.AUDIT_ACTION,
            prep.polarity_norm.audit_ref(doc_id=doc["doc_id"], run_id=sat_run_id, rv=rv),
        )

    # 6a-sexies. OI-487 lane Q2 (S10): ONE row per resolved document that made >= 1 disambiguation
    # call — calls + the four outcomes + bounded unparsed replies. It supplies the DENOMINATOR the
    # in-process `disambiguator_unparsed_count` never persisted. Same transaction as the plans.
    if prep.disambiguator:
        _audit(
            conn, "resolver", DISAMBIG_AUDIT_ACTION, disambiguator_audit_ref(prep, sat_run_id, cfg)
        )

    # 6a-quinquies. OI-487 lane Q2: while [claims].value_canon_enabled is ON, ONE row per resolved
    # document recording the identifier claims it keyed by kind (isbn / issn / doi / generic) —
    # the "workers execute the code they LOADED" marker for the identity half of the lever, in the
    # same transaction as the claims it describes. Nothing is written while the lever is off.
    if canon_on:
        _audit(
            conn,
            "resolver",
            VALUE_CANON_AUDIT_ACTION,
            {
                "doc_id": str(doc["doc_id"]),
                "run_id": str(sat_run_id) if sat_run_id is not None else None,
                "resolver_version": rv,
                "value_canon_enabled": True,
                "quantity_compare_v2": value_canon_mod.quantity_compare_v2_enabled(cfg),
                "identifiers_by_kind": dict(sorted(canon_identifiers.items())),
            },
        )

    # 6a-quinquies. OI-487 W13 (session 108): the class-example hold's census — ONE row per
    # resolved document in EVERY lever state, same transaction as the claims it describes. It is
    # the "workers execute the code they LOADED" marker for the guard.
    if prep.class_example.should_audit():
        _audit(
            conn,
            "resolver",
            ce_mod.AUDIT_ACTION,
            prep.class_example.audit_ref(doc_id=doc["doc_id"], run_id=sat_run_id, rv=rv),
        )

    # 6a-quinquies-bis. OI-1303 (session 147, D-3204): the label-less value rule's census — ONE row per resolved
    # document in EVERY lever state, same transaction as the claims it describes (the loaded-code marker); and, only
    # when the lever is on and dropped a claim, one `info` ledger row for the instrumented-events line.
    _audit(
        conn,
        "resolver",
        llv_mod.AUDIT_ACTION,
        prep.label_less.audit_ref(doc_id=doc["doc_id"], run_id=sat_run_id, rv=rv),
    )
    if prep.label_less.dropped or prep.label_less.twin.dropped:
        from km.common.degradations.record import record as record_degradation

        record_degradation(
            llv_mod.DEGRADATION_CLASS,
            severity="info",
            subject_type="document",
            subject_id=doc["doc_id"],
            detail={
                "dropped": prep.label_less.dropped,
                "by_region_rule": dict(sorted(prep.label_less.by_region_rule.items())),
                "catch_all_twin_dropped": prep.label_less.twin.dropped,
                "version": llv_mod.VERSION,
            },
            conn=conn,
            throttle=False,
        )

    # 6a-sexies. OI-487 lane R R.3 (a) (session 109): the year-in-label strip's census — ONE row per resolved
    # document in EVERY lever state, same transaction as the claims it describes (the loaded-code marker).
    _audit(
        conn,
        "resolver",
        label_year_mod.AUDIT_ACTION,
        prep.label_year.audit_ref(doc_id=doc["doc_id"], run_id=sat_run_id, rv=rv),
    )

    # 6a-sexies-bis. OI-1304 R-CITE: the reference-entry census — ONE row per resolved document in EVERY lever state,
    # same transaction as the claims it describes (counts and ids only); plus one info row on the instrumented-events
    # line for a document whose claims the lever DROPPED.
    _audit(
        conn,
        "resolver",
        rc_mod.AUDIT_ACTION,
        prep.reference_entries.audit_ref(doc_id=doc["doc_id"], run_id=sat_run_id, rv=rv),
    )
    if prep.reference_entries.claims_dropped or prep.reference_entries.subject_dropped:
        from km.common.degradations.record import record as record_degradation

        record_degradation(
            rc_mod.DEGRADATION_CLASS,
            severity="info",
            subject_type="document",
            subject_id=doc["doc_id"],
            detail=prep.reference_entries.degradation_detail(),
            conn=conn,
            throttle=False,
        )

    # 6a-pre-septies (R-131-18; placed before OCRCONF's 6a-septies, review r1 NIT-2). OI-603 judge ON under the owner
    # override: ONE row per resolved document that MINTED at least one judge-rescued claim, same transaction as the claims
    # it describes — the claim ids, the verdict ids, and the distinct overrides / model aliases / judge versions. `km status` (claims.support_judge) and `km claims revert-judge-rescues` read it.
    if judge_rescues:
        _audit(
            conn,
            "resolver",
            judge_rescue_mod.AUDIT_ACTION,
            judge_rescue_mod.audit_ref(doc_id=doc["doc_id"], rv=rv, entries=judge_rescues),
        )

    # 6a-septies. Lane OCRCONF (session 130, R-130-18): the OCR-confidence rule's census — ONE row per resolved
    # document with >= 1 OCR page, written ONLY while the lever is on, same transaction as the claims it describes
    # (the loaded-code marker for the flip).
    if prep.ocr_confidence.should_audit():
        _audit(
            conn,
            "resolver",
            ocr_conf_mod.AUDIT_ACTION,
            prep.ocr_confidence.audit_ref(doc_id=doc["doc_id"], rv=rv),
        )

    # 6b. Package 3 (session 39): the unfiled-pair ledger — the file-or-ledger fork's other
    # branch. SAME transaction as the mints, the aliases and the items above, so a failure here
    # rolls the WHOLE stage back and there is no state in which a mint landed without its ledger
    # row. Ordering: `_mint_entity` (step 2) has already run every collapse probe and applied the
    # MJ-1 promotion, so any plan still carrying `unfiled_pair` is genuinely unfiled.
    for plan in prep.entity_plans.values():
        if plan.unfiled_pair is not None:
            insert_unfiled_pair(conn, plan.unfiled_pair)
        # OI-547: the sibling records the cross-language coalesce re-pointed onto this plan.
        for rec in plan.coalesced_unfiled:
            insert_unfiled_pair(conn, rec)

    # 6c. K3 lane L4: the facts' property categories and the hide, after they are written and clustered.
    _property_step.apply(conn, ctx, doc["doc_id"], prep.properties)

    # 7. RESTORE re-extraction pointers (Task 10's apply_relinks; RESTORE-only, B4).
    if job.payload.get("relink"):
        _apply_relinks(conn, job.payload["relink"])

    if duplicate_claims:
        logger.info(
            "resolve: doc=%s duplicate_claims=%d (ON CONFLICT no-op'd; M30(4))",
            doc["doc_id"],
            duplicate_claims,
        )

    # 9. Trigger page regen for every touched entity (Wave 5 Task 8). This ADDS enqueues
    # after the existing commit writes and never alters resolve's semantics; the claim store
    # for these entities just changed, so their entity pages (and any concept topic pages)
    # must be recomputed. claim_set_hash makes an unchanged page skip cheaply (M31).
    from km.synth.regen_pages import enqueue_regen_pages

    enqueue_regen_pages(conn, entity_ids)

    # 8. Enqueue relate (propagate only_chunks only; relink consumed here).
    next_payload: dict = {}
    if prep.only_chunks:
        next_payload["only_chunks"] = list(prep.only_chunks)
    return StageResult(next_jobs=[NextJob("relate", doc_id=job.doc_id, payload=next_payload)])


# ---------------------------------------------------------------------------
# K3 lane L2: the graph's resolve ([graph].enabled on; DESIGN-KG 1.2 .. 1.5.2; CONTRACT-K3 3.2, 3.3, 3.8)
# ---------------------------------------------------------------------------


def _graph_on(cfg: dict) -> GraphLevers | None:
    """The [graph] levers when [graph].enabled is on, else None (today's routine). Strict (CONTRACT-K3 3.5): a malformed
    [graph] table fails the stage by name."""
    levers = graph_levers(cfg)
    return levers if levers.enabled else None


def _embed_input(meta: dict) -> str:
    """The one embed input of a surface: ``surface — context`` (today's spelling)."""
    return f"{meta['surface']} — {meta['context']}"


def _input_sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass
class GraphPrep:
    """The graph's part of one document's resolve: the names grouped one row a name (km.graph.subjects.road), the holders,
    each lead's identity plan (km.graph.subjects.identity), the mint id a planned join takes if the commit turns it into
    a mint, the mentions to write, and the counts (documents.meta.subjects.resolve)."""

    levers: GraphLevers
    corpus: bool
    doc_sha256: str
    grouping: _road.Grouping
    marks: _road.DocMarks
    holders: set[tuple[str, ...]]
    #: OI-1301: the document's type split (km.graph.subjects.road)
    split: _road.TypeSplit = field(default_factory=_road.TypeSplit)
    plans: dict[tuple[str, ...], _identity.Plan] = field(default_factory=dict)
    mint_ids: dict[tuple[str, ...], UUID] = field(default_factory=dict)
    found: list[_mentions.Found] = field(default_factory=list)
    counts: Counter[str] = field(default_factory=Counter)
    #: the commit's guard (km.graph.link.distinct.Fence), made after its locks
    guard: Fence | None = None

    def holder_key(self, key: tuple[str, ...]) -> bool:
        return self.grouping.lead.get(key) in self.holders


_CHUNK_LANGUAGES_SQL = text("SELECT chunk_id, language FROM km.chunks WHERE doc_id = :d")


def _graph_begin(
    conn,
    levers: GraphLevers,
    *,
    doc: dict,
    doc_id: UUID,
    staged: list,
    surf_meta: dict,
    split: _road.TypeSplit,
) -> GraphPrep:
    """Prepare's first graph step (reads only): the grouping, the holders by the document's marks (a split name's part by
    its own uses', OI-1301), the mentions (a claim subject's with its part, so it is written under its part's row)."""
    chunk_language = {
        r.chunk_id: r.language for r in conn.execute(_CHUNK_LANGUAGES_SQL, {"d": doc_id})
    }
    counts: Counter[str] = Counter()
    found = [
        replace(f, part=split.part(f.chunk_id, f.surface))
        for f in _mentions.collect(
            staged, chunk_language=chunk_language, source=_mentions.CLAIM_SUBJECT, counts=counts
        )
    ] + _mentions.collect(
        staged, chunk_language=chunk_language, source=_mentions.LISTED_ONLY, counts=counts
    )
    grouping = _road.group_keys({k: m["surface"] for k, m in surf_meta.items()})
    marks = _road.doc_marks(staged)
    holders = {
        lead
        for lead in grouping.leads()
        if (k := grouping.key[lead]) is not None
        and (split.holder(grouping.members(lead)) if _road.part_of_key(lead) else marks.holder(k))
    }
    return GraphPrep(
        levers=levers,
        corpus=_identity.corpus_plane(),
        doc_sha256=str(doc.get("sha256") or ""),
        grouping=grouping,
        marks=marks,
        holders=holders,
        split=split,
        found=found,
        counts=counts,
    )


def _graph_plans(
    conn,
    cfg: dict,
    g: GraphPrep,
    *,
    surf_meta: dict,
    emb_by_key: dict,
    staged_entities: dict,
    doc_id: UUID,
    replay: ReplaySource | None,
) -> dict[tuple[str, ...], EntityPlan]:
    """One :class:`EntityPlan` per plan key: the LEAD of each name is planned (a holder, the document's own row, the
    hard-identifier bind, the key join or a mint), the other keys of the name bind to the lead's row. A part of a split
    name (OI-1301) is planned from its own uses: their types, the mentions a re-run finds them under."""
    rv = resolver_version(cfg)
    plans: dict[tuple[str, ...], EntityPlan] = {}
    for meta in surf_meta.values():
        for k in meta["ids"]:
            meta["ids"][k] = sorted(meta["ids"][k])
        for k in meta["binding_ids"]:
            meta["binding_ids"][k] = sorted(meta["binding_ids"][k])
    for lead in g.grouping.leads():
        meta = surf_meta[lead]
        key = g.grouping.key[lead]
        # the binding identifiers of every spelling of the name (one row a name: one hard-identifier ask)
        binding: dict[str, list[str]] = {}
        for k in g.grouping.members(lead):
            for kind, values in surf_meta[k]["binding_ids"].items():
                binding[kind] = sorted(set(binding.get(kind, [])) | set(values))
        part = _road.part_of_key(lead)
        members = g.grouping.members(lead)
        probe = _identity.Probe(
            surface=meta["surface"],
            language=meta["language"],
            name_key=key or "",
            doc_id=doc_id,
            chunk_id=meta["chunk_id"],
            doc_sha256=g.doc_sha256,
            vector=emb_by_key.get(lead),
            coarse_types=(
                g.split.coarse_types(members) if part else g.marks.coarse_types(key) if key else ()
            ),
            binding_ids=binding,
            part=part,
            uses=tuple(g.split.uses(members)) if part else (),
        )
        if key is None:
            p = _identity.Plan(probe, _identity.NEW)
        elif lead in g.holders:
            p = _identity.plan_holder(conn, probe)
        else:
            p = _identity.plan(conn, cfg, g.levers, probe, corpus=g.corpus, replay=replay)
        g.plans[lead] = p
        g.mint_ids[lead] = uuid.uuid4()
        g.counts.update(p.counts)
        lead_plan = _graph_entity_plan(
            lead,
            meta,
            p,
            g,
            _staged_for(staged_entities, g.split, lead, meta["surface"]),
            emb_by_key,
            doc_id,
            rv,
            cfg,
        )
        for k in g.grouping.members(lead):
            if k == lead:
                plans[k] = lead_plan
                continue
            m = surf_meta[k]
            plans[k] = EntityPlan(
                key=k,
                surface=m["surface"],
                language=m["language"],
                context=m["context"],
                entity_id=lead_plan.entity_id,
                is_mint=False,
                status="active",
                entity_class=lead_plan.entity_class,
                entity_type=lead_plan.entity_type,
                identifiers=m["ids"],
                description=lead_plan.description,
                embedding=emb_by_key.get(k, []),
                decision_path=lead_plan.decision_path,
                standing=lead_plan.standing,
                name_key=lead_plan.name_key,
            )
    return plans


def _graph_entity_plan(
    lead: tuple[str, ...],
    meta: dict,
    p: _identity.Plan,
    g: GraphPrep,
    se: _AttrObj | None,
    emb_by_key: dict,
    doc_id: UUID,
    rv: str,
    cfg: dict,
) -> EntityPlan:
    surface, language = meta["surface"], meta["language"]
    holder = lead in g.holders or p.join_standing == "holder"
    join = p.join
    audit: list[dict] = list(p.hard_audit)
    if join is not None and p.path != _identity.HARD_ID:
        audit.append(
            {
                "action": BIND_ACTION,
                "ref": build_bind_audit_ref(
                    producer="resolve",
                    entity_id=join,
                    surface=surface,
                    language=language,
                    decision_path=p.path,
                    candidates=[],
                    cfg=cfg,
                    doc_id=doc_id,
                    chunk_id=meta["chunk_id"],
                    resolver_version=rv,
                ),
            }
        )
    return EntityPlan(
        key=lead,
        surface=surface,
        language=language,
        context=meta["context"],
        entity_id=join if join is not None else g.mint_ids[lead],
        is_mint=join is None,
        status="active",  # P-6 (d): no row is minted provisional, no entity_provisional item is filed
        entity_class=_plane_from_hint(getattr(se, "entity_class", None)),
        entity_type=getattr(se, "type_guess", None) or "unknown",
        identifiers={} if holder else meta["ids"],  # H-3
        description=clean_surface(meta["context"])[:2000],
        embedding=[] if holder else emb_by_key.get(lead, []),
        audit_rows=audit,
        mint_audit_action=None if join is not None else "resolver.mint",
        decision_path=p.path,
        standing="holder" if holder else None,
        name_key=None if holder else g.grouping.key[lead],
    )


#: the audit rows of a bind that the commit turned into a mint (L2 ASKS TWICE): not written
_BIND_ROWS = frozenset({BIND_ACTION, "resolver.hard_id_bind"})


def _graph_confirm(conn, cfg: dict, prep: ResolvePrep) -> None:
    """The commit's second ask (CONTRACT-K3 3.8 L2 ASKS TWICE), after the locks: a planned join that does not come back is
    turned into a mint of the lead's reserved id, with the other keys of its name. One that does takes its standing and
    key from the row as the lock shows it (OI-1276: no alias row for a holder, H-2)."""
    g: GraphPrep = prep.graph
    g.guard = _identity.fence(conn, g.plans.values(), corpus=g.corpus)
    for lead in sorted(g.plans):
        p = g.plans[lead]
        before = Counter(p.counts)
        q = _identity.confirm(conn, cfg, g.levers, p, corpus=g.corpus, guard=g.guard)
        members = g.grouping.members(lead)
        if _identity.apart(g.guard, q, len(members) - 1):
            for k in members:
                if k != lead:
                    _graph_mint_alone(prep.entity_plans[k], holder=lead in g.holders)
            members = [lead]
        g.plans[lead] = q
        g.counts.update(
            q.counts - before
        )  # what the second ask added (JOIN_TO_MINT, a G-HARDID handed now)
        if p.join is None:
            continue
        holder = lead in g.holders or q.join_standing == "holder"
        for k in members:
            ep = prep.entity_plans[k]
            ep.standing = "holder" if holder else None
            ep.name_key = None if holder else g.grouping.key[lead]
            if q.join is not None:
                continue
            ep.entity_id = g.mint_ids[lead]
            ep.decision_path = q.path
            if k == lead:
                ep.is_mint = True
                ep.mint_audit_action = "resolver.mint"
                ep.audit_rows = [r for r in ep.audit_rows if r["action"] not in _BIND_ROWS]
                if holder:
                    ep.identifiers, ep.embedding = {}, []


def _graph_mint_alone(ep: EntityPlan, *, holder: bool) -> None:
    """Another spelling of a lead's name that may not share its row (km.graph.subjects.identity.apart): a row of its own."""
    ep.entity_id = uuid.uuid4()
    ep.is_mint = True
    ep.mint_audit_action = "resolver.mint"
    ep.audit_rows = []
    ep.decision_path = _identity.KEY_MINT
    ep.description = clean_surface(ep.context)[:2000]
    ep.standing = "holder" if holder else None
    ep.name_key = None if holder else _mentions.key_of(ep.surface)[1]
    if holder:
        ep.identifiers, ep.embedding = {}, []


def _graph_after(conn, prep: ResolvePrep) -> None:
    """After the facts: the mentions, the hand-overs (corpus plane), and the document's counts
    (documents.meta.subjects.resolve). No listed-only mention is attached here (km.graph.subjects.listed, OI-1349)."""
    g: GraphPrep = prep.graph
    doc_id = prep.doc["doc_id"]
    entity_of = {k: p.entity_id for k, p in prep.entity_plans.items()}
    g.counts["mentions.written"] += _mentions.write_mentions(conn, doc_id, g.found, entity_of)
    for lead in sorted(g.plans):
        p = g.plans[lead]
        ep = prep.entity_plans[lead]
        key = g.grouping.key[lead]
        if key is None or ep.standing == "holder" or g.guard is None:
            continue
        if p.handovers:
            members = {k for k in g.grouping.members(lead) if entity_of[k] == ep.entity_id}
            mine = [
                f for f in g.found if f.plan_key in members and f.source != _mentions.LISTED_ONLY
            ]
            claim_ids = sorted(
                {c["claim_id"] for c in prep.staged_claims if prep.claim_key(c) in members}
            )
            evidence = Evidence(
                chunk_ids=tuple(sorted({f.chunk_id for f in mine}, key=str)),
                claim_ids=tuple(claim_ids),
                mention_keys=tuple(
                    sorted(((f.chunk_id, f.surface) for f in mine), key=lambda m: (str(m[0]), m[1]))
                ),
            )
            _identity.write_handovers(
                conn, ep.entity_id, ep.language, p.handovers, evidence, g.counts, corpus=g.corpus
            )
    paths = Counter(prep.entity_plans[lead].decision_path for lead in g.plans)
    _identity.record_counts(
        conn, doc_id, "resolve", {"paths": dict(sorted(paths.items())), **g.counts}
    )


def _pg_text_array(values: list[str]) -> str:
    if not values:
        return "{}"
    return "{" + ",".join(values) + "}"


def disambiguator_audit_ref(prep: ResolvePrep, run_id, cfg) -> dict:
    """The ``resolver.disambiguator`` ref: counts per outcome + bounded unparsed examples."""
    counts = {o: 0 for o in DISAMBIG_OUTCOMES}
    examples: list[str] = []
    for entry in prep.disambiguator:
        counts[entry["outcome"]] = counts.get(entry["outcome"], 0) + 1
        if entry["outcome"] == "unparsed" and len(examples) < DISAMBIG_MAX_EXAMPLES:
            examples.append(str(entry.get("reply", "")))
    return {
        "doc_id": str(prep.doc["doc_id"]),
        "run_id": str(run_id) if run_id is not None else None,
        "resolver_version": prep.resolver_version,
        "calls": len(prep.disambiguator),
        **counts,
        "unparsed_examples": examples,
        "choice_constraint": disambiguator_choice_enabled(cfg),
    }


def _audit(conn, actor: str, action: str, ref: dict) -> None:
    conn.execute(
        text("INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb))"),
        {"a": actor, "ac": action, "r": json.dumps(ref, default=str)},
    )


def _insert_review_item(conn, item: dict) -> None:
    conn.execute(
        text(
            "INSERT INTO km.review_items (kind, ref, impact) "
            "VALUES (CAST(:k AS km.review_kind), CAST(:r AS jsonb), :imp)"
        ),
        {
            "k": item["kind"],
            "r": json.dumps(item["ref"], default=str),
            "imp": item.get("impact", 0),
        },
    )


def _apply_relinks(conn, relink: dict) -> None:
    """Call Task 10's RESTORE-only hook if it exists yet (Phase-B cross-task contract)."""
    try:
        from km.claims.reextract import apply_relinks
    except ImportError:
        logger.warning(
            "resolve: relink payload present but km.claims.reextract.apply_relinks not "
            "available yet (Phase-B mid-flight); skipping — reconcile step wires it."
        )
        return
    apply_relinks(conn, relink)


@register("resolve")
class ResolveHandler:
    """Two-phase resolve stage handler (replaces the Phase-B bootstrap stub)."""

    def session_metrics(self, conn, job: Job, prep: ResolvePrep) -> list:
        """OI-605: this stage's ingestion-session metrics (run_job writes them in the stage txn)."""
        from km.orchestrator import session_metrics as _sm

        return _sm.resolve_metrics(conn, job.doc_id)

    def prepare(self, job: Job, ctx: StageContext) -> ResolvePrep:
        # Session 143 lane s143-d3rec (DESIGN r1 §5): while a disambig recorder lever is on and the document is in
        # its sample, `_disambiguate` notes each call; the rows ride this stage's commit (run_job). Lever off: the
        # wrapper yields None, reads nothing, and `decide_records` stays None.
        with _decide_hooks.collecting(
            ctx.config.toml,
            ("disambig",),
            store_id=job.store_id,
            doc_sha256=lambda: _decide_hooks.doc_sha256_of(job.doc_id),
        ) as recorder:
            prep = _prepare(job, ctx)
        prep.decide_records = _decide_hooks.finish(recorder)
        prep.properties = _property_step.plan(ctx, prep.staged_claims)
        return prep

    def commit(self, conn, job: Job, ctx: StageContext, prep: ResolvePrep) -> StageResult:
        return _commit(conn, job, ctx, prep)
