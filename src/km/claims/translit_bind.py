"""2a — transliteration exact-equality auto-bind (session-39 Package 2, lever 2a).

**What this is.** A deterministic, cross-script EXACT-EQUALITY arm for entity resolution: a
Cyrillic surface whose GOST 7.79-2000 System B romanization is byte-equal (after NFC + casefold
+ whitespace collapse) to a Latin alias of exactly one entity binds to that entity instead of
filing an ``entity_merge`` review item a human must adjudicate. The reverse direction uses the
GOST romanization the registry already stores on every Cyrillic alias
(``entity_aliases.alias_translit``, D-IMPL-37).

**What this is NOT.**

* It is **not** ``resolution.cross_script_auto_accept`` (``blocking.py``, ``km.toml``). That key
  lifts the accept-band cap for trigram-SIMILAR cross-script hits (the ``Polar Rich`` →
  ``Polar Reach`` class) and is a different, riskier lever. 2a is a NEW exact-equality arm and
  is explicitly banned from being implemented by flipping that key (plan §2.1(d), review A-1).
* It is **not** a volume lever. Measured on the live open queue, 9/1000 items are
  translit-token-equal (contract §1.1 / review MF-2). 2a is a correctness + cost lever.
* It is **not** a fuzzy matcher. No punctuation stripping, no token reordering, no
  ``_surname_ending_variants`` (a blocking-recall heuristic, not identity), no exonym table
  (``Киев`` → ``Kyiv`` keeps filing a review item — a separate, named policy call, OUT for v1).

**Why direct SQL and not ``block_candidates``.** The candidate list is capped at ``blocking_top_k``
and its tiebreak is SALTED (``km.toml`` ``candidate_order_salted_tiebreak``, OI-151), so a probe
reading it would be both lossy and non-deterministic. This module probes the alias registry
itself, so its answer is a function of the registry alone.

**Tiers (review MF-3(i)).**

* ``gost`` — GOST System B is near-lossless (it encodes soft signs with a trailing grave and
  keeps х→x / ц→cz), so exact equality of the romanized forms is strong identity evidence:
  equality alone binds.
* ``bgn_corroborated`` — BGN/PCGN deliberately collapses е/ё/э→e, drops ь/ъ and maps й/ы→y, so
  BGN equality is a strictly WEAKER claim about identity. It binds ONLY with independent
  corroboration: a non-empty intersection between the surface's bind-eligible harvested
  identifiers and the candidate's stored ``entities.identifiers`` (the ``hard_id`` signal class).

**Declines (all audited by the caller, never silent).**

* ``ambiguous`` — more than one distinct entity across the union of tier hits AND the entities
  that already answer to the EXACT surface (the ``hard_id_match`` LIMIT-2 precedent). Including
  the same-surface owners in the union is deliberate: binding a surface to a cross-script twin
  while a DIFFERENT entity already carries that very surface would silently split the family.
  It is also what makes an unbind un-undoable by the next pass (see below).
* ``homonym_divert_family`` — the belt-over-braces carve-out (review MF-2). If any
  ``entity_merge`` item of ANY status records a deliberate SPLIT for this surface naming the
  matched entity, 2a must never re-merge it.
* ``translit_unbind_suppressed`` — ``km entities unbind-translit`` files an ``entity_merge``
  item with ``decision_path='translit_unbind'``; that item is a standing suppression marker, so
  a reversal cannot be undone by the next resolve pass.
* ``bgn_uncorroborated`` — BGN equality with no identifier overlap.
* a pre-accept veto reason (``year_veto`` / ``designator_veto``) — 2a runs
  :func:`km.claims.decide.pre_accept_veto` with its OWN ``decision_path``
  (:data:`TRANSLIT_BIND_PATH`), so it inherits NONE of the ``cross_language_coalesce``
  exemptions (review MF-3(v)).

**Package-4 interface (contract amendment A-3).** :func:`probe_translit_bind` is a
P4-consumable interface: it is a deterministic, model-free MERGE-TIER pre-pass for the
adjudication campaign — a pair whose surfaces are GOST-token-equal is merge-tier evidence, and
one that declines ``homonym_divert_family`` must never be reject-closed (review MJ-5). Callers
outside the two producers pass their own cfg with ``translit_bind_enabled=True``; the probe
writes nothing, so it is safe to call from a read-only campaign pass.

**Reversal (review MF-1).** Every bind writes a ``resolver.translit_bind`` audit row carrying
everything needed to revert it, and :func:`unbind_translit` performs the reversal. Reversal is a
per-decision PROCEDURE, not one UPDATE.

Flags (``km.toml [resolution]``; code defaults identical, so bare-dict callers land on the
deployed behaviour exactly as ``blocking._RES_DEFAULTS`` does):

* ``translit_bind_enabled`` (default **False**) — master switch; when off the probe does ZERO
  reads.
* ``translit_bind_dry_run`` (default **True**) — the probe runs and a would-bind is AUDITED
  (``resolver.translit_bind_dryrun``), but the resolution is unchanged.
* ``translit_bind_bgn_tier`` (default **True**) — the BGN arm exists but ALWAYS requires
  corroboration; setting it false removes the arm entirely.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text

from km.claims.decide import Veto, pre_accept_veto
from km.claims.entity_dedup import entity_forms
from km.claims.entity_lint import clean_mint_surface, sql_clean_mint_surface
from km.claims.fa_key import fa_alias_columns
from km.claims.false_merge_census import guard_disposition
from km.claims.hardid import harvest_binding_identifiers, normalize_identifier
from km.claims.translit import (
    bgn_pcgn,
    gost_779b,
    han_pinyin,
    has_cyrillic,
)
from km.common.config import cfg_value

#: The ``decision_path`` a 2a bind stamps — on the plan, on ``claims.resolution_path``
#: (migration 0028, the reversal enumeration key) and on the audit ref.
TRANSLIT_BIND_PATH = "translit_exact_bind"

#: Audit actions. The dry-run action is a WOULD-bind: it changes nothing.
TRANSLIT_BIND_ACTION = "resolver.translit_bind"
TRANSLIT_BIND_DRYRUN_ACTION = "resolver.translit_bind_dryrun"
TRANSLIT_DECLINE_ACTION = "resolver.translit_bind_declined"
TRANSLIT_UNBIND_ACTION = "resolver.translit_unbind"

#: The `decision_path` marker the unbind tool files, and which suppresses a re-bind.
TRANSLIT_UNBIND_PATH = "translit_unbind"

#: Code defaults, mirrored in ``km.toml [resolution]`` (pinned by
#: ``tests/unit/claims/test_resolution_config.py``).
TRANSLIT_BIND_ENABLED_DEFAULT = False
TRANSLIT_BIND_DRY_RUN_DEFAULT = True
TRANSLIT_BIND_BGN_TIER_DEFAULT = True

#: Every ``decision_path`` that records a deliberate SPLIT of a surface from an entity. A
#: review item carrying one of these for (surface, entity) is a standing NEVER-BIND marker for
#: 2a, whatever its status — a human decide, a machine close and an open item all mean the same
#: thing here: this family was split on purpose (review MF-2 / D10).
DIVERT_DECISION_PATHS: frozenset[str] = frozenset(
    {"homonym_divert", "llm_accept_veto", "year_veto", "designator_veto"}
)

#: SQL-side twin of :func:`normalize_probe_form`, used only where an INDEX cannot be involved
#: anyway (the review-item marker probe, which keys on a jsonb field).
_NORM_SQL = "lower(btrim(regexp_replace({}, '[[:space:]]+', ' ', 'g')))"

#: Candidate FETCH, deliberately split from the equality DECISION.
#:
#: The obvious formulation — ``lower(btrim(regexp_replace(alias, …))) = :form`` — is not
#: sargable against anything the registry has, and MEASURED on live ``km`` (89,184 aliases /
#: 84,995 entities, 2026-08-19) it costs **610 ms per surface** and touches the whole registry
#: (`EXPLAIN ANALYZE`: nested loop over entities_pkey × entity_aliases_pkey, 433,618 buffers).
#: A per-surface full scan in the resolve/relate hot path is not shippable, and the plan's rule
#: (§2.1) is to measure and fix rather than ship it silently.
#:
#: ``ILIKE`` with a literal pattern IS index-driven through the EXISTING ``gin_trgm_ops``
#: indexes (``entity_aliases_alias_trgm`` / ``_translit_trgm`` / ``_translit_en_trgm``): the same
#: probe re-measures at **6 ms warm / 31 ms cold** (BitmapOr over the three GIN indexes). So SQL
#: fetches a bounded CANDIDATE set with case-insensitive patterns, and Python applies the real
#: equality (NFC + casefold + whitespace collapse) to decide. Whitespace runs become ``%`` in the
#: pattern so a differently-spaced stored alias is still fetched; the Python check is what makes
#: it an equality rather than a LIKE. No new index is required — see the follow-up note in the
#: module header if the trigram indexes are ever dropped.
_PROBE_SQL_TEMPLATE = """
    SELECT a.entity_id, e.status, a.alias, a.alias_translit, a.alias_translit_en
      FROM km.entity_aliases a
      JOIN km.entities e ON e.entity_id = a.entity_id
     WHERE e.status IN ('active', 'provisional')
       AND ({arms})
     ORDER BY a.entity_id, a.alias
     LIMIT :cap
"""

#: Row cap on the candidate fetch. Two DISTINCT entities already force an ambiguity decline, so
#: nothing above a small cap can change the verdict — it only bounds a pathological surface.
_PROBE_ROW_CAP = 64

#: Standing NEVER-BIND markers for a (surface, entity) pair — any status, either side.
_DIVERT_MARKER_SQL = text(
    f"""
    SELECT ri.ref->>'decision_path' AS decision_path, ri.status
      FROM km.review_items ri
     WHERE ri.kind = 'entity_merge'
       AND {_NORM_SQL.format("ri.ref->>'surface'")} = :surface_cf
       AND ri.ref->>'decision_path' = ANY(:paths)
       AND (ri.ref->>'left_entity_id' = :e OR ri.ref->>'right_entity_id' = :e)
     LIMIT 1
    """
)


def _like_pattern(form: str) -> str:
    """A LIKE pattern matching ``form`` up to whitespace: LIKE metacharacters escaped, runs of
    whitespace replaced by ``%``. Over-matching is FINE and intended — Python re-checks real
    equality on every fetched row; the pattern exists only to let the trigram index prune."""
    escaped = form.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return "%".join(escaped.split())


def normalize_probe_form(value: str) -> str:
    """The ONE equality key: NFC + casefold + internal whitespace collapsed, trimmed.

    Deliberately nothing else — no punctuation stripping, no token sort. Two forms that differ
    by a hyphen are two forms (``Насос-7`` is not ``Nasos 7``).
    """
    folded = unicodedata.normalize("NFC", value or "").casefold()
    return " ".join(folded.split())


def translit_bind_enabled(cfg: Any) -> bool:
    return bool(
        cfg_value(cfg, "resolution.translit_bind_enabled", default=TRANSLIT_BIND_ENABLED_DEFAULT)
    )


def translit_bind_dry_run(cfg: Any) -> bool:
    return bool(
        cfg_value(cfg, "resolution.translit_bind_dry_run", default=TRANSLIT_BIND_DRY_RUN_DEFAULT)
    )


def translit_bind_bgn_tier(cfg: Any) -> bool:
    return bool(
        cfg_value(cfg, "resolution.translit_bind_bgn_tier", default=TRANSLIT_BIND_BGN_TIER_DEFAULT)
    )


@dataclass(frozen=True)
class TranslitBindResult:
    """The probe's verdict. ``entity_id is None`` ⇒ no bind; ``decline_reason`` says why (None =
    simply no cross-script equality, the overwhelmingly common case)."""

    entity_id: UUID | None = None
    scheme: str | None = None  # 'gost' | 'bgn_corroborated'
    matched_alias: str | None = None
    matched_column: str | None = None  # 'alias' | 'alias_translit' | 'alias_translit_en'
    probe_form: str = ""
    decline_reason: str | None = None
    candidates_seen: list[str] = field(default_factory=list)  # <=3 entity_ids, for the audit ref
    #: entity status of the bind target — the plan's ``status`` for a non-mint resolution.
    matched_entity_status: str | None = None
    #: ``{"kind": ..., "value": ...}`` for a BGN bind; None otherwise.
    corroboration: dict | None = None
    #: The refused veto, when the decline came from the pre-accept hook (the caller audits it).
    veto: Veto | None = None
    decision_path: str = TRANSLIT_BIND_PATH

    @property
    def bound(self) -> bool:
        return self.entity_id is not None


def _probe_forms(surface: str) -> tuple[bool, str, str, str]:
    """``(is_cyrillic, surface_cf, gost_form, bgn_form)`` — all normalized equality keys."""
    is_cyr = has_cyrillic(surface)
    return (
        is_cyr,
        normalize_probe_form(surface),
        normalize_probe_form(gost_779b(surface)) if is_cyr else "",
        normalize_probe_form(bgn_pcgn(surface)) if is_cyr else "",
    )


def _corroborating_identifier(surface_ids: dict, entity_ids: dict) -> dict | None:
    """First (kind, value) shared by the surface's BIND-ELIGIBLE harvest and the entity's stored
    identifiers, compared on the normalized token. Deterministic order (sorted)."""
    for kind in sorted(surface_ids):
        surface_values = {normalize_identifier(v): v for v in (surface_ids.get(kind) or []) if v}
        entity_values = {normalize_identifier(v) for v in ((entity_ids or {}).get(kind) or []) if v}
        for norm in sorted(surface_values):
            if norm in entity_values:
                return {"kind": kind, "value": surface_values[norm]}
    return None


def probe_translit_bind(
    conn,
    cfg: Any,
    *,
    surface: str,
    language: str,
    identifiers: dict | None = None,
) -> TranslitBindResult:
    """Probe the alias registry for a cross-script EXACT-equality bind target.

    ``identifiers`` is the surface's BIND-ELIGIBLE harvest
    (:func:`km.claims.hardid.harvest_binding_identifiers`; both producers already have it). It
    is the ONLY corroboration input for the BGN tier; ``None`` re-derives it from the surface so
    ad-hoc callers get the deployed behaviour.

    Reads only. No writes, no LLM, no candidate ordering. Safe inside the caller's stage
    transaction.
    """
    if not translit_bind_enabled(cfg):
        return TranslitBindResult()  # master switch off ⇒ zero reads
    if not (surface or "").strip():
        return TranslitBindResult()

    is_cyr, surface_cf, gost_form, bgn_form = _probe_forms(surface)
    bgn = translit_bind_bgn_tier(cfg)
    probe_form = gost_form if is_cyr else surface_cf

    # 1. FETCH — index-driven, over-matching, bounded (see _PROBE_SQL_TEMPLATE).
    arms: list[str] = ["a.alias ILIKE :p_surface"]  # same-surface owners: the ambiguity signal
    params: dict[str, Any] = {"p_surface": _like_pattern(surface_cf), "cap": _PROBE_ROW_CAP}
    if is_cyr:
        arms.append("a.alias ILIKE :p_gost")
        params["p_gost"] = _like_pattern(gost_form)
        if bgn:
            arms.append("a.alias ILIKE :p_bgn")
            params["p_bgn"] = _like_pattern(bgn_form)
    else:
        arms.append("a.alias_translit ILIKE :p_surface")
        if bgn:
            arms.append("a.alias_translit_en ILIKE :p_surface")
    rows = conn.execute(text(_PROBE_SQL_TEMPLATE.format(arms=" OR ".join(arms))), params).all()
    if not rows:
        return TranslitBindResult(probe_form=probe_form)

    if len(rows) >= _PROBE_ROW_CAP:
        # FAIL-SAFE: the fetch was truncated, so the ambiguity check below would be reasoning
        # from a partial candidate set — a pathological surface could look unambiguous purely
        # because the rest of its owners fell off the LIMIT. Decline instead (split over merge).
        return TranslitBindResult(probe_form=probe_form, decline_reason="ambiguous")

    # 2. DECIDE — the real equality (NFC + casefold + whitespace collapse), Python-side.
    #    Best tier per entity: gost beats bgn; `same_surface` is an AMBIGUITY signal only and can
    #    never be a bind target on its own (it is same-script, i.e. not a transliteration).
    best: dict[str, dict] = {}
    same_surface: set[str] = set()
    for r in rows:
        eid = str(r.entity_id)
        alias_cf = normalize_probe_form(r.alias or "")
        if alias_cf == surface_cf:
            same_surface.add(eid)
        tier = column = None
        if is_cyr and not has_cyrillic(r.alias or ""):
            if alias_cf == gost_form:
                tier, column = "gost", "alias"
            elif bgn and alias_cf == bgn_form:
                tier, column = "bgn", "alias"
        elif not is_cyr:
            if r.alias_translit and normalize_probe_form(r.alias_translit) == surface_cf:
                tier, column = "gost", "alias_translit"
            elif (
                bgn
                and r.alias_translit_en
                and normalize_probe_form(r.alias_translit_en) == surface_cf
            ):
                tier, column = "bgn", "alias_translit_en"
        if tier is None:
            continue
        prior = best.get(eid)
        if prior is None or (prior["tier"] == "bgn" and tier == "gost"):
            best[eid] = {
                "tier": tier,
                "alias": r.alias,
                "matched_column": column,
                "status": r.status,
            }
    if not best:
        # Only same-script owners — nothing for the translit arm to decide.
        return TranslitBindResult(probe_form=probe_form)

    union = sorted(set(best) | same_surface)
    seen = union[:3]
    if len(union) > 1:
        return TranslitBindResult(
            probe_form=probe_form, decline_reason="ambiguous", candidates_seen=seen
        )

    target_id = union[0]
    hit = best[target_id]
    target = UUID(target_id)

    marker = conn.execute(
        _DIVERT_MARKER_SQL,
        {
            "surface_cf": surface_cf,
            "e": target_id,
            "paths": sorted(DIVERT_DECISION_PATHS | {TRANSLIT_UNBIND_PATH}),
        },
    ).first()
    if marker is not None:
        reason = (
            "translit_unbind_suppressed"
            if marker.decision_path == TRANSLIT_UNBIND_PATH
            else "homonym_divert_family"
        )
        return TranslitBindResult(
            probe_form=probe_form, decline_reason=reason, candidates_seen=seen
        )

    names, entity_identifiers = entity_forms(conn, target)

    corroboration: dict | None = None
    scheme = "gost"
    if hit["tier"] == "bgn":
        surface_ids = (
            identifiers if identifiers is not None else harvest_binding_identifiers(surface)
        )
        corroboration = _corroborating_identifier(surface_ids or {}, entity_identifiers)
        if corroboration is None:
            return TranslitBindResult(
                probe_form=probe_form,
                decline_reason="bgn_uncorroborated",
                candidates_seen=seen,
            )
        scheme = "bgn_corroborated"

    veto = pre_accept_veto(
        surface,
        names,
        identifiers=entity_identifiers,
        decision_path=TRANSLIT_BIND_PATH,
    )
    if veto is not None:
        return TranslitBindResult(
            probe_form=probe_form,
            decline_reason=veto.reason,
            candidates_seen=seen,
            veto=veto,
        )

    return TranslitBindResult(
        entity_id=target,
        scheme=scheme,
        matched_alias=hit["alias"],
        matched_column=hit["matched_column"],
        probe_form=probe_form,
        candidates_seen=seen,
        matched_entity_status=hit["status"],
        corroboration=corroboration,
    )


# ---------------------------------------------------------------------------
# bind ledger
# ---------------------------------------------------------------------------


def build_translit_bind_ref(
    result: TranslitBindResult,
    *,
    producer: str,
    surface: str,
    language: str,
    doc_id=None,
    chunk_id=None,
    resolver_version: str = "",
    alias_created: bool | None = None,
    bound_claim_count: int | None = None,
    bound_relation_ids: list[str] | None = None,
) -> dict:
    """The ``resolver.translit_bind`` ref — the 2a REVERSAL ledger (review MF-1).

    Claim ids are NOT duplicated in here (unbounded); they are enumerable exactly by
    ``resolution_path='translit_exact_bind'`` + entity + doc + surface, which is what
    :func:`unbind_translit` does. ``km.relations`` carries no resolver metadata at all, so for a
    relate bind the ledger row IS the enumeration — hence ``bound_relation_ids``.

    **A6 / OI-170:** ``guards`` is stamped here as well as in
    ``decide.build_bind_audit_ref``, because 2a builds its OWN ref and its rows carry the
    ``resolver.translit_bind`` action — one of the three the standing census's coverage check
    reads. The disposition is ``hooked`` by derivation, not by assertion: this path calls
    ``pre_accept_veto`` at :389.
    """
    return {
        "producer": producer,
        "source": {"resolve": "resolver", "relate": "relate"}.get(producer, producer),
        "decision_path": TRANSLIT_BIND_PATH,
        "guards": guard_disposition(TRANSLIT_BIND_PATH),
        "entity_id": str(result.entity_id) if result.entity_id is not None else None,
        "entity_status": result.matched_entity_status,
        # session 44 / D-IMPL-197 (a)(1): the ledger stores the CLEANED surface — it is the
        # reversal key `unbind_translit` re-runs against the alias/claim rows, which are
        # written cleaned. Both producers already clean at their path entry; this is the
        # ref-writing entry, so ad-hoc callers cannot write an unreversible ref.
        "surface": clean_mint_surface(surface),
        "language": language,
        "scheme": result.scheme,
        "matched_alias": result.matched_alias,
        "matched_column": result.matched_column,
        "probe_form": result.probe_form,
        "corroboration": result.corroboration,
        "candidates_seen": list(result.candidates_seen),
        "decline_reason": result.decline_reason,
        "alias_created": alias_created,
        "bound_claim_count": bound_claim_count,
        "bound_relation_ids": bound_relation_ids,
        "doc_id": str(doc_id) if doc_id is not None else None,
        "chunk_id": str(chunk_id) if chunk_id is not None else None,
        "resolver_version": resolver_version,
    }


def translit_bind_audit_row(
    result: TranslitBindResult,
    *,
    producer: str,
    surface: str,
    language: str,
    dry_run: bool,
    doc_id=None,
    chunk_id=None,
    resolver_version: str = "",
) -> dict:
    """``{"action", "ref"}`` for a would-bind/bind. Built in PREPARE, written in the caller's
    commit transaction with everything else the stage does (the OI-151 ``_bind_row`` pattern)."""
    return {
        "action": TRANSLIT_BIND_DRYRUN_ACTION if dry_run else TRANSLIT_BIND_ACTION,
        "ref": build_translit_bind_ref(
            result,
            producer=producer,
            surface=surface,
            language=language,
            doc_id=doc_id,
            chunk_id=chunk_id,
            resolver_version=resolver_version,
        ),
    }


def translit_decline_audit_row(
    result: TranslitBindResult,
    *,
    producer: str,
    surface: str,
    language: str,
    doc_id=None,
    chunk_id=None,
    resolver_version: str = "",
) -> dict:
    """A DECLINE row (ambiguity / divert family / uncorroborated BGN / veto). Declines are
    audited for the same reason ``resolver.hard_id_declined`` is: "what did 2a refuse, and what
    would it have bound into" must be ONE query, not a reconstruction."""
    ref = build_translit_bind_ref(
        result,
        producer=producer,
        surface=surface,
        language=language,
        doc_id=doc_id,
        chunk_id=chunk_id,
        resolver_version=resolver_version,
    )
    ref["veto_path"] = result.veto.path if result.veto is not None else None
    ref["veto_form"] = result.veto.form if result.veto is not None else None
    return {"action": TRANSLIT_DECLINE_ACTION, "ref": ref}


# ---------------------------------------------------------------------------
# reversal — `km entities unbind-translit` (command FUNCTION; CLI wiring is the
# orchestrator's, AM-2)
# ---------------------------------------------------------------------------

# km.claims.entity_surface is stored RAW by the extract stage while resolve/relate key on the
# CLEANED surface (session 44 / D-IMPL-197 (a)(1)) — normalize the column so both sides of the
# comparison are cleaned, or an unbind would enumerate zero claims for exactly the
# stray-whitespace population this hygiene exists for.
_BIND_CLAIMS_SQL = text(
    "SELECT claim_id FROM km.claims "
    " WHERE resolution_path = :path AND entity_id = :e AND doc_id = :d "
    f"   AND lower({sql_clean_mint_surface('entity_surface')}) = lower(:s) "
    " ORDER BY claim_id"
)

_ALIAS_ROW_SQL = text(
    "SELECT seen_count FROM km.entity_aliases WHERE entity_id = :e AND lower(alias) = lower(:a)"
)


def _recount_claims(conn, entity_id: UUID) -> int:
    n = conn.execute(
        text("SELECT count(*) FROM km.claims WHERE entity_id = :e"), {"e": entity_id}
    ).scalar_one()
    conn.execute(
        text("UPDATE km.entities SET claim_count = :n WHERE entity_id = :e"),
        {"n": n, "e": entity_id},
    )
    return int(n)


def unbind_translit(conn, audit_id, *, apply: bool = False) -> dict:
    """Reverse ONE ``resolver.translit_bind`` decision. Returns the (would-be) postconditions.

    Steps, all in the CALLER's single transaction (§2.3 of the plan):

    1. load the audit row; refuse anything that is not a ``resolver.translit_bind``;
    2. mint a fresh PROVISIONAL entity for the surface (named as written) + its
       alias row;
    3. re-point the enumerated claims (and, for a relate bind, the ledger's
       ``bound_relation_ids``) to it; recompute ``claim_count`` on BOTH entities;
    4. alias hygiene: drop the alias row from the formerly-bound entity if THIS bind created it
       and nothing else is using it, else decrement ``seen_count``;
    5. file an ``entity_merge`` review item so a HUMAN re-adjudicates the pair (invariant 3) —
       that item doubles as the standing suppression marker the probe honours, so the next
       resolve pass cannot silently re-bind;
    6. enqueue page regen for both entities and audit the reversal.

    ``apply=False`` (the default) computes and reports without writing. ``apply=True`` REFUSES on a corpus store with
    [graph].enabled on, before any write (REVIEW-L2-continuation m-6 (i):
    :func:`km.graph.subjects.detach.refuse_unbind_with_the_graph_on`).
    """
    if apply:
        from km.graph.subjects.detach import refuse_unbind_with_the_graph_on

        refuse_unbind_with_the_graph_on("unbind-translit")
    row = conn.execute(
        text("SELECT id, action, ref FROM km.audit_log WHERE id = :a"),
        {"a": audit_id},
    ).first()
    if row is None:
        raise ValueError(f"no audit row {audit_id}")
    if row.action != TRANSLIT_BIND_ACTION:
        raise ValueError(
            f"audit row {audit_id} is {row.action!r}, not {TRANSLIT_BIND_ACTION!r} — refusing"
        )
    ref = row.ref or {}
    old_entity = UUID(str(ref["entity_id"]))
    # session 44 / D-IMPL-197 (a)(1): clean ONCE at the path entry. Older bind refs (written
    # before the hygiene landed) carry the raw spelling, so the alias/claim lookups below and
    # the fresh mint all key on the cleaned form — which is what was actually written.
    surface = clean_mint_surface(ref["surface"])
    language = ref.get("language") or "en"
    doc_id = ref.get("doc_id")
    claim_ids = [
        str(r.claim_id)
        for r in conn.execute(
            _BIND_CLAIMS_SQL,
            {"path": TRANSLIT_BIND_PATH, "e": old_entity, "d": doc_id, "s": surface},
        ).all()
    ]
    relation_ids = [str(r) for r in (ref.get("bound_relation_ids") or [])]
    alias_row = conn.execute(_ALIAS_ROW_SQL, {"e": old_entity, "a": surface}).first()
    alias_seen = int(alias_row.seen_count) if alias_row is not None else 0
    drop_alias = bool(ref.get("alias_created")) and alias_seen <= 1

    new_entity = uuid4()
    plan = {
        "audit_id": str(audit_id),
        "old_entity_id": str(old_entity),
        "new_entity_id": str(new_entity),
        "surface": surface,
        "language": language,
        "claim_ids": claim_ids,
        "relation_ids": relation_ids,
        "alias_action": "delete" if drop_alias else ("decrement" if alias_row else "absent"),
        "applied": False,
    }
    if not apply:
        return plan

    conn.execute(
        text(
            "INSERT INTO km.entities (entity_id, canonical_name, entity_class, entity_type, "
            " description, status, resolver_version) "
            "SELECT :new, :name, e.entity_class, e.entity_type, :desc, 'provisional', "
            "       e.resolver_version FROM km.entities e WHERE e.entity_id = :old"
        ),
        {
            "new": new_entity,
            "name": surface,
            "desc": f"unbound from {old_entity} ({TRANSLIT_UNBIND_ACTION})",
            "old": old_entity,
        },
    )
    conn.execute(
        text(
            "INSERT INTO km.entity_aliases (entity_id, alias, language, alias_translit, "
            " alias_translit_en, alias_translit_pinyin, alias_key_fa, alias_translit_fa) "
            "VALUES (:e, :a, :l, :t, :te, :p, :key_fa, :translit_fa) "
            "ON CONFLICT (entity_id, alias) DO NOTHING"
        ),
        {
            "e": new_entity,
            "a": surface,
            "l": language,
            "t": gost_779b(surface) if has_cyrillic(surface) else None,
            "te": bgn_pcgn(surface) if has_cyrillic(surface) else None,
            # B5 (session 101): recomputed from the surface, like the other two romanizations.
            "p": han_pinyin(surface),
            # Farsi FA-B4 (migration 0070): recomputed from the surface, like the others.
            **fa_alias_columns(surface, language),
        },
    )
    if claim_ids:
        conn.execute(
            text(
                "UPDATE km.claims SET entity_id = :new, resolution_path = :path "
                " WHERE claim_id = ANY(:ids)"
            ),
            {"new": new_entity, "path": TRANSLIT_UNBIND_PATH, "ids": claim_ids},
        )
    _ends_sql = text(
        "SELECT relation_id, subj_id, obj_id FROM km.relations"
        " WHERE relation_id = ANY(CAST(:r AS uuid[])) ORDER BY relation_id"
    )
    ends_before = (
        conn.execute(_ends_sql, {"r": [str(r) for r in relation_ids]}).all() if relation_ids else []
    )
    for rid in relation_ids:
        conn.execute(
            text(
                "UPDATE km.relations SET subj_id = :new WHERE relation_id = :r AND subj_id = :old"
            ),
            {"new": new_entity, "r": rid, "old": old_entity},
        )
        conn.execute(
            text("UPDATE km.relations SET obj_id = :new WHERE relation_id = :r AND obj_id = :old"),
            {"new": new_entity, "r": rid, "old": old_entity},
        )
    from km.graph.subjects.listed import keys_of, reconcile_rows

    names = keys_of(conn, [old_entity])  # before its alias row goes
    if drop_alias:
        conn.execute(
            text("DELETE FROM km.entity_aliases WHERE entity_id = :e AND lower(alias) = lower(:a)"),
            {"e": old_entity, "a": surface},
        )
    elif alias_row is not None:
        conn.execute(
            text(
                "UPDATE km.entity_aliases SET seen_count = GREATEST(seen_count - 1, 1) "
                " WHERE entity_id = :e AND lower(alias) = lower(:a)"
            ),
            {"e": old_entity, "a": surface},
        )
    plan["old_claim_count"] = _recount_claims(conn, old_entity)
    plan["new_claim_count"] = _recount_claims(conn, new_entity)

    import json as _json

    review_ref = {
        "producer": "resolve",
        "source": TRANSLIT_UNBIND_PATH,
        "left_entity_id": str(old_entity),
        "right_entity_id": str(new_entity),
        "surface": surface,
        "language": language,
        "decision_path": TRANSLIT_UNBIND_PATH,
        "unbound_audit_id": str(audit_id),
        "claim_ids": claim_ids[:50],
        "relation_ids": relation_ids[:50],
    }
    conn.execute(
        text(
            "INSERT INTO km.review_items (kind, ref, impact) "
            "VALUES ('entity_merge', CAST(:ref AS jsonb), :imp)"
        ),
        {"ref": _json.dumps(review_ref), "imp": float(plan["old_claim_count"])},
    )
    from km.synth.regen_pages import enqueue_regen_pages

    enqueue_regen_pages(conn, [str(old_entity), str(new_entity)])
    # C-7 (DESIGN-CONTRADICT-RETURN r1.2): facts moved between two subjects: both are compared again (queues nothing while
    # the conflict plane's acts are off)
    from km.graph.conflicts import recheck

    recheck.subjects(conn, [old_entity, new_entity], nonce=f"translit-unbind-{audit_id}")
    if ends_before:
        # K3 lane L2 (OI-1217; AL-2.7's rule at this re-pointing site): both ends of every re-pointed relation, the far
        # end's page included, before and after the move.
        from km.graph.subjects.pages import queue_relation_ends

        ends_after = conn.execute(_ends_sql, {"r": [str(r[0]) for r in ends_before]}).all()
        queue_relation_ends(conn, [tuple(r) for r in (*ends_before, *ends_after)])
    conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref) "
            "VALUES ('resolver', :action, CAST(:ref AS jsonb))"
        ),
        {"action": TRANSLIT_UNBIND_ACTION, "ref": _json.dumps(plan)},
    )
    # OI-1349 (a personal store's: refused above on the shared one while the graph is on)
    reconcile_rows(conn, [old_entity, new_entity], keys=names, actor="resolver")
    plan["applied"] = True
    return plan


def unbind_translit_command(audit_id: str, *, apply: bool = False) -> dict:
    """`km entities unbind-translit --audit-id <uuid> [--apply]` — the command FUNCTION.

    CLI registration lives in ``src/km/cli/main.py`` and is the orchestrator's to wire (AM-2)::

        @entities.command("unbind-translit")
        @click.option("--audit-id", required=True)
        @click.option("--apply", is_flag=True, default=False)
        def unbind_translit_cmd(audit_id, apply):
            from km.claims.translit_bind import unbind_translit_command
            click.echo(json.dumps(unbind_translit_command(audit_id, apply=apply), indent=2))

    Opens its OWN transaction (one transaction for the whole reversal) and commits only when
    ``apply`` is set. With ``apply`` on a corpus store whose [graph].enabled is on it REFUSES before any write
    (REVIEW-L2-continuation m-6 (i)), as a click error ("refusing: ...", exit 1), since the CLI wiring catches nothing.
    """
    from km.common.db import make_engine
    from km.graph.errors import ContractViolation

    engine = make_engine()
    try:
        with engine.begin() as conn:
            return unbind_translit(conn, audit_id, apply=apply)
    except ContractViolation as exc:
        import click

        raise click.ClickException(f"refusing: {exc}") from exc
