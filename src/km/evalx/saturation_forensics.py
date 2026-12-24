"""Model-free saturation forensics (OI-80).

A DB-only, read-only forensic instrument that replays the SHIPPED extraction stop rule from
``km.chunk_extractions.payload`` — no model, no re-extract — and answers three questions the
crawl left open and the walk must not:

1. **Does saturation converge?** ``replay_pass_novelty`` reconstructs each valid pass's claim
   set from every converged claim's ``sighting_passes`` and re-feeds it through the shipped
   ``km.claims.extract._merge_pass`` / ``_proxy_key``. ``replay_fidelity`` self-checks the
   replay against the persisted ``km.extraction_passes`` rows (the check that makes every other
   number trustworthy). ``novelty_ladder`` relaxes the identity key in six steps to separate
   surface jitter from genuine span-granularity novelty.

2. **What does stopping early cost?** ``truncation_recall_cost`` accounts span-granularity
   novelty per pass over all docs: "stopping at pass k loses X% of newly-touched spans".

3. **Does the resolve-side vote key measure what it claims?** ``sighting_identity_audit``
   replicates the REAL key selection (``cluster_id.hex`` when a claim clustered, else the B2
   ``_text_assertion_key``), joins payload claims to ``km.claims``, and reports the shipped-key
   vs honest-key vote distributions, the singleton rates, and the over-merge count (claims that
   escape ``single_sighting`` demotion on a DIFFERENT fact's votes sharing their 32-char bucket).

Everything here is pure or DB-READ-ONLY: it issues only SELECT statements and never writes.
The core computations are separated from the DB loaders so they are unit-testable with a
hand-built payload and no database.

Measured against live ``km`` (2026-07-21): saturation never converges (10/11 docs end
``passes_max_unsaturated``); ~85% of pass-6 ``claims_new`` touches text already claimed
(re-carving, not new recall); stopping at pass 3 loses ~17.8% of newly-touched spans; the B2
key over-merges (~42% of shipped keys pool >=2 distinct facts; ~53% of claims escape demotion
on another fact's votes). See the OI-80 D-IMPL entry. This harness is re-runnable on the walk's
output the day it finishes, so the epsilon / passes_max / sighting-key decisions cost one SQL
query instead of a 125-document re-extraction.
"""

from __future__ import annotations

import unicodedata
import uuid
from collections import Counter
from dataclasses import dataclass

from pydantic import BaseModel
from sqlalchemy import text

# Deliberate imports of the SHIPPED private helpers — the forensics replay MUST use the exact
# same stop-rule machinery the extractor runs, or its fidelity claim is void. A drift guard
# (tests/unit/test_extract_saturation.py::test_forensics_replay_matches_shipped_stop_rule) fails
# loudly if any of these is renamed or its semantics move.
from km.claims.extract import (
    _merge_pass,
    _proxy_key,
    _range_jaccard,
    _saturation_stop_rule,
    _stop_signal_value,
)
from km.claims.identity import canonical_scope, recompute_value
from km.claims.resolve import _text_assertion_key
from km.claims.scope_vote import eff_polarity
from km.claims.types import StagedClaim
from km.common.degradations.labels import SINGLE_SIGHTING_LABEL as _SINGLE_SIGHTING_LABEL

__all__ = [
    "PassNovelty",
    "FidelityReport",
    "LadderReport",
    "TruncationCost",
    "IdentityAudit",
    "IdentityCorpusAudit",
    "SINGLE_SIGHTING_LABEL",
    "DocForensics",
    "sighting_identity_corpus",
    "reconstruct_passes",
    "staged_from_payload",
    "replay_pass_novelty_from_staged",
    "replay_stop_pass",
    "novelty_ladder_from_staged",
    "sighting_identity_audit_from_records",
    "load_doc_payload",
    "load_doc_passes",
    "replay_pass_novelty",
    "replay_fidelity",
    "novelty_ladder",
    "truncation_recall_cost",
    "sighting_identity_audit",
    "doc_forensics",
    "list_doc_ids",
    "resolve_doc_ref",
]

# Ladder level names, in order. L0 reproduces the live stop rule; L4/L5 are span-only.
LADDER_LEVELS = (
    "L0_shipped",
    "L1_no_entity",
    "L2_normalized",
    "L3_value_only",
    "L4_span_only",
    "L5_span_any_overlap",
)


# --------------------------------------------------------------------------------------------
# report models
# --------------------------------------------------------------------------------------------


class PassNovelty(BaseModel):
    pass_no: int
    claims_emitted: int
    claims_new: int
    spans_new: int


class FidelityRow(BaseModel):
    valid_pass_no: int
    replayed_emitted: int
    stored_emitted: int | None
    replayed_new: int
    stored_new: int | None
    emitted_exact: bool
    new_exact: bool


class FidelityReport(BaseModel):
    doc_id: str
    rows: list[FidelityRow]
    emitted_exact_passes: int
    new_exact_passes: int
    total_passes: int
    total_new_abs_delta: int


class LadderReport(BaseModel):
    doc_id: str
    #: level name -> per-pass new-count (index 0 == valid pass 1)
    levels: dict[str, list[int]]


class TruncationCost(BaseModel):
    k: int  # stop AFTER this many passes
    lost: int  # newly-touched spans lost by stopping at k
    total: int  # total newly-touched spans across all passes
    pct: float  # lost / total


class IdentityAudit(BaseModel):
    doc_id: str
    total_claims: int
    total_shipped_keys: int
    total_strict_keys: int
    shipped_vote_histogram: dict[int, int]
    strict_vote_histogram: dict[int, int]
    shipped_singleton_rate: float
    strict_singleton_rate: float
    keys_pooling_2plus_facts: int
    escaped_demotion_claims: int


class DocForensics(BaseModel):
    doc_id: str
    filename: str | None = None
    pass_novelty: list[PassNovelty]
    fidelity: FidelityReport
    ladder: LadderReport
    identity: IdentityAudit


#: The pinned phrase every `single_sighting` render in this harness carries (OI-117, owner
#: ruling 25). It is a CONSTANT so the render and its pin test cannot drift apart — and since
#: OI-117 half (ii) it is RE-EXPORTED from ``km.common.degradations.labels``, the one object the
#: `km status` probe and the `km health` check render too.
SINGLE_SIGHTING_LABEL = _SINGLE_SIGHTING_LABEL


class IdentityCorpusAudit(BaseModel):
    """The CORPUS-level identity aggregate (OI-117 work item (i)).

    The per-document :class:`IdentityAudit` has always existed; what did not was the sum over
    documents, which is why E-final's 25.8 % key collapse and its 29.5 % escaped-demotion share
    had to be derived BY HAND from a 207,665-span forensics run (OI-117, amendment 2026-09-11).
    This model is that sum, emitted by the tool.

    ``escaped_demotion_share`` is the number OI-117 was opened about: the fraction of sightings
    that escape ``single_sighting`` demotion on a DIFFERENT fact's votes sharing their 32-char
    bucket. Read it as a property of the shipped identity KEY, never as a quality signal about
    the claims themselves — that is precisely the reading owner ruling 25 retired.
    """

    n_documents: int
    total_claims: int
    total_shipped_keys: int
    total_strict_keys: int
    key_collapse_share: float
    keys_pooling_2plus_facts: int
    keys_pooling_2plus_share: float
    escaped_demotion_claims: int
    escaped_demotion_share: float
    shipped_singleton_rate: float
    strict_singleton_rate: float
    label: str = SINGLE_SIGHTING_LABEL


def sighting_identity_corpus(bundles: list[DocForensics]) -> IdentityCorpusAudit:
    """Sum the per-document identity audits into the corpus aggregate. Pure — no SQL, no re-pass.

    Every rate is recomputed from the summed COUNTS rather than averaged over documents: a mean
    of per-document rates would weight a three-claim document like a three-thousand-claim one,
    which is the classic way a corpus number stops meaning what its name says.
    """
    claims = sum(b.identity.total_claims for b in bundles)
    shipped = sum(b.identity.total_shipped_keys for b in bundles)
    strict = sum(b.identity.total_strict_keys for b in bundles)
    pooling = sum(b.identity.keys_pooling_2plus_facts for b in bundles)
    escaped = sum(b.identity.escaped_demotion_claims for b in bundles)
    shipped_singletons = sum(
        int(round(b.identity.shipped_singleton_rate * b.identity.total_shipped_keys))
        for b in bundles
    )
    strict_singletons = sum(
        int(round(b.identity.strict_singleton_rate * b.identity.total_strict_keys)) for b in bundles
    )
    return IdentityCorpusAudit(
        n_documents=len(bundles),
        total_claims=claims,
        total_shipped_keys=shipped,
        total_strict_keys=strict,
        key_collapse_share=(1.0 - shipped / strict) if strict else 0.0,
        keys_pooling_2plus_facts=pooling,
        keys_pooling_2plus_share=(pooling / shipped) if shipped else 0.0,
        escaped_demotion_claims=escaped,
        escaped_demotion_share=(escaped / claims) if claims else 0.0,
        shipped_singleton_rate=(shipped_singletons / shipped) if shipped else 0.0,
        strict_singleton_rate=(strict_singletons / strict) if strict else 0.0,
    )


# --------------------------------------------------------------------------------------------
# pure core — no DB, no model
# --------------------------------------------------------------------------------------------


_STAGED_FIELDS = set(StagedClaim.__dataclass_fields__)


def staged_from_payload(claim_dicts: list[dict]) -> list[StagedClaim]:
    """Rebuild StagedClaim objects from ``chunk_extractions.payload['claims']`` dicts, dropping
    any housekeeping keys not on the dataclass (forward-compatible with added payload fields)."""
    out: list[StagedClaim] = []
    for cd in claim_dicts:
        kw = {k: v for k, v in cd.items() if k in _STAGED_FIELDS}
        out.append(StagedClaim(**kw))
    return out


def reconstruct_passes(
    staged_by_chunk: dict,
) -> dict[int, dict]:
    """Reconstruct each valid pass's per-chunk claim set from the converged claims'
    ``sighting_passes``. Pass p's set is exactly ``{c : p in c.sighting_passes}`` (Part A
    persists this per claim). Returns ``{pass_no: {chunk_id: [StagedClaim]}}`` for the passes
    that produced at least one claim (a valid pass that emitted zero claims leaves no trace in
    the converged payload — replay_fidelity reports the resulting delta, it does not raise)."""
    max_pass = 0
    for claims in staged_by_chunk.values():
        for c in claims:
            if c.sighting_passes:
                max_pass = max(max_pass, max(c.sighting_passes))
    passes: dict[int, dict] = {}
    for p in range(1, max_pass + 1):
        by_chunk: dict = {}
        for chunk_id, claims in staged_by_chunk.items():
            sel = [c for c in claims if p in (c.sighting_passes or [])]
            if sel:
                by_chunk[chunk_id] = sel
        if by_chunk:
            passes[p] = by_chunk
    return passes


def replay_pass_novelty_from_staged(staged_by_chunk: dict) -> list[PassNovelty]:
    """Replay the SHIPPED stop rule over reconstructed passes. Feeds each pass through the exact
    ``_merge_pass`` the extractor runs, so the returned ``claims_new`` sequence is bit-identical
    to what ``run_saturation`` computed (pinned by the drift guard)."""
    passes = reconstruct_passes(staged_by_chunk)
    staged_union: dict = {}
    island_union: dict = {}
    span_island_union: dict = {}
    out: list[PassNovelty] = []
    for p in sorted(passes):
        claims_new, claims_emitted, spans_new = _merge_pass(
            staged_union, island_union, span_island_union, passes[p], p
        )
        out.append(
            PassNovelty(
                pass_no=p,
                claims_emitted=claims_emitted,
                claims_new=claims_new,
                spans_new=spans_new,
            )
        )
    return out


def replay_stop_pass(novelty: list[PassNovelty], ext: dict) -> int:
    """The valid pass at which the SHIPPED stop rule would stop on this novelty curve (session
    108 lane X X.2). Uses ``km.claims.extract``'s own ``_saturation_stop_rule`` and
    ``_stop_signal_value`` — never a re-implementation — with ``passes_min`` / ``passes_max``
    from ``ext``. Returns the stop pass, or ``min(len(novelty), passes_max)`` when no pass
    satisfies the rule (the unsaturated end). Pure; drift-guarded against ``run_saturation``
    by tests/unit/test_extract_saturation_stop_signal.py (T5)."""
    signal, epsilon = _saturation_stop_rule(ext)
    passes_min = int(ext["passes_min"])
    passes_max = int(ext["passes_max"])
    for i, pn in enumerate(novelty[:passes_max], start=1):
        if i >= passes_min and _stop_signal_value(signal, pn.claims_new, pn.spans_new) < epsilon:
            return i
    return min(len(novelty), passes_max)


def _normalize(s: str | None) -> str:
    """NFKC + casefold + non-word-to-space + whitespace-collapse. The honest-identity surface
    normalization used by the ladder's L2 and the strict sighting key."""
    if not s:
        return ""
    t = unicodedata.normalize("NFKC", s).casefold()
    out_chars = [ch if (ch.isalnum() or ch.isspace()) else " " for ch in t]
    return " ".join("".join(out_chars).split())


def _value_token(value_type: str, value_raw: str | None, *, normalize: bool) -> tuple:
    """Pass-stable value key part: recompute_value when it parses (quantity/date), else the
    raw value casefolded (shipped) or fully normalized (honest)."""
    rv = recompute_value(value_type, value_raw)
    if rv is not None:
        return ("rv", rv)
    raw = value_raw or ""
    return ("raw", _normalize(raw) if normalize else raw.casefold())


def _attr(c: StagedClaim) -> str:
    return (
        c.attribute_hint if c.attribute_hint and c.attribute_hint != "new" else c.attribute_surface
    )


# --- ladder key functions (one per level) ---------------------------------------------------


def _key_L0(c: StagedClaim) -> tuple:
    return _proxy_key(c)


def _key_L1(c: StagedClaim) -> tuple:
    # shipped proxy key with entity dropped.
    return (
        _attr(c),
        _value_token(c.value_type, c.value_raw, normalize=False),
        c.modality,
        c.polarity,
        canonical_scope(c.scope),
    )


def _key_L2(c: StagedClaim) -> tuple:
    return (
        _normalize(c.entity_surface),
        _normalize(_attr(c)),
        _value_token(c.value_type, c.value_raw, normalize=True),
        c.modality,
        c.polarity,
        canonical_scope(c.scope),
    )


def _key_L3(c: StagedClaim) -> tuple:
    return _value_token(c.value_type, c.value_raw, normalize=True)


def _key_span(c: StagedClaim) -> tuple:
    return ("__span__",)  # one group per chunk → span-only identity


_LADDER = (
    ("L0_shipped", _key_L0, False),
    ("L1_no_entity", _key_L1, False),
    ("L2_normalized", _key_L2, False),
    ("L3_value_only", _key_L3, False),
    ("L4_span_only", _key_span, False),
    ("L5_span_any_overlap", _key_span, True),
)


@dataclass
class _Env:
    span: tuple


def _ladder_level(passes: dict[int, dict], keyfn, any_overlap: bool) -> list[int]:
    """Count new islands per pass at one identity level. Within-pass claim_id dedup mirrors the
    shipped merge. ``any_overlap`` uses inter>0 (L5); otherwise range-Jaccard >= 0.5."""
    union: dict = {}  # chunk_id -> {key: [_Env]}
    per_pass: list[int] = []
    for p in sorted(passes):
        new = 0
        for chunk_id, claims in passes[p].items():
            groups = union.setdefault(chunk_id, {})
            within: dict = {}
            for c in claims:
                within[c.claim_id] = c
            for c in within.values():
                span = (c.char_start, c.char_end)
                islands = groups.setdefault(keyfn(c), [])
                if any_overlap:
                    match = next(
                        (
                            e
                            for e in islands
                            if min(e.span[1], span[1]) - max(e.span[0], span[0]) > 0
                        ),
                        None,
                    )
                else:
                    match = next((e for e in islands if _range_jaccard(e.span, span) >= 0.5), None)
                if match is None:
                    islands.append(_Env(span=span))
                    new += 1
                else:
                    match.span = (min(match.span[0], span[0]), max(match.span[1], span[1]))
        per_pass.append(new)
    return per_pass


def novelty_ladder_from_staged(staged_by_chunk: dict) -> dict[str, list[int]]:
    passes = reconstruct_passes(staged_by_chunk)
    return {name: _ladder_level(passes, keyfn, any_overlap) for name, keyfn, any_overlap in _LADDER}


# --- sighting identity audit ----------------------------------------------------------------


@dataclass
class AuditRecord:
    """One resolved claim as the sighting audit sees it: the payload identity fields plus the
    ACTUAL cluster_id resolve assigned (None → the claim keys sightings on the B2 text key)."""

    claim_id: str
    doc_id: uuid.UUID | str
    cluster_id: uuid.UUID | None
    char_start: int
    char_end: int
    modality: str
    polarity: str
    entity_surface: str
    attribute_surface: str
    attribute_hint: str
    value_type: str
    value_raw: str | None
    scope: dict
    sighting_passes: list[int]


def _strict_proxy_key(r: AuditRecord, *, fold: bool = False) -> tuple:
    attr = (
        r.attribute_hint if r.attribute_hint and r.attribute_hint != "new" else r.attribute_surface
    )
    # OI-204: `fold` mirrors resolve._strict_proxy_key — the C2 eff_polarity identity fold
    # applies to all three shipped identity keys, the strict proxy included, so the
    # shipped-vs-strict divergence readout (G-P) compares like with like post-flip.
    polarity = eff_polarity(r.polarity or "", r.value_raw) if fold else r.polarity
    return (
        _normalize(r.entity_surface),
        _normalize(attr),
        _value_token(r.value_type, r.value_raw, normalize=True),
        r.modality,
        polarity,
        canonical_scope(r.scope),
    )


def _fact_triple(r: AuditRecord) -> tuple:
    attr = (
        r.attribute_hint if r.attribute_hint and r.attribute_hint != "new" else r.attribute_surface
    )
    return (
        _normalize(r.entity_surface),
        _normalize(attr),
        _value_token(r.value_type, r.value_raw, normalize=True),
    )


def sighting_identity_audit_from_records(
    doc_id, records: list[AuditRecord], *, fold: bool = False
) -> IdentityAudit:
    """Compute the shipped-vs-honest sighting-key audit from resolved claims.

    Shipped key: ``cluster_id.hex`` when the claim clustered, else the B2 ``_text_assertion_key``
    (``doc ‖ char_start//32 ‖ char_end//32 ‖ modality ‖ polarity``) — replicating resolve's real
    selection. Honest ("strict") key: the normalized proxy key + span-overlap islanding within
    the doc (claims sharing one normalized proxy key are further split when their spans do not
    overlap by >= 0.5 range-Jaccard). Votes under a key = distinct sighting pass numbers pooled
    over its member claims.

    ``fold`` (OI-204): [resolution].polarity_fold_enabled as the audited rows' resolve ran it
    — threaded into BOTH keys (B2 text + strict proxy, mirroring resolve) so the
    shipped-vs-strict divergence readout (the design's G-P instrument) stays truthful
    post-flip. Default off = the pre-flip byte contract.
    """
    # 1. shipped key per record.
    for r in records:
        if r.cluster_id is not None:
            r_key = r.cluster_id.hex if isinstance(r.cluster_id, uuid.UUID) else str(r.cluster_id)
        else:
            # OI-204 site threaded: reproduces "the shipped key" under the SAME fold flag the
            # live resolve used (see OI-204 for history).
            r_key = _text_assertion_key(
                r.doc_id,
                r.char_start,
                r.char_end,
                r.modality,
                r.polarity,
                value_raw=r.value_raw,
                fold=fold,
            )
        r.__dict__["_shipped_key"] = r_key

    # 2. strict key: island within each normalized-proxy-key group (stable span order).
    islands_by_npk: dict[tuple, list[_Env]] = {}
    ordered = sorted(records, key=lambda r: (int(r.char_start), int(r.char_end), str(r.claim_id)))
    for r in ordered:
        npk = _strict_proxy_key(r, fold=fold)
        span = (int(r.char_start), int(r.char_end))
        islands = islands_by_npk.setdefault(npk, [])
        idx = None
        for i, e in enumerate(islands):
            if _range_jaccard(e.span, span) >= 0.5:
                e.span = (min(e.span[0], span[0]), max(e.span[1], span[1]))
                idx = i
                break
        if idx is None:
            islands.append(_Env(span=span))
            idx = len(islands) - 1
        r.__dict__["_strict_key"] = (npk, idx)

    # 3. votes = distinct passes pooled per key; distinct facts pooled per SHIPPED key.
    shipped_passes: dict = {}
    strict_passes: dict = {}
    shipped_facts: dict = {}
    for r in records:
        sk = r.__dict__["_shipped_key"]
        tk = r.__dict__["_strict_key"]
        shipped_passes.setdefault(sk, set()).update(r.sighting_passes or [])
        strict_passes.setdefault(tk, set()).update(r.sighting_passes or [])
        shipped_facts.setdefault(sk, set()).add(_fact_triple(r))

    shipped_votes = {k: len(v) for k, v in shipped_passes.items()}
    strict_votes = {k: len(v) for k, v in strict_passes.items()}

    # 4. per-claim escaped-demotion: shipped >= 2 votes but own honest fact sighted exactly once.
    escaped = 0
    for r in records:
        sv = shipped_votes.get(r.__dict__["_shipped_key"], 0)
        tv = strict_votes.get(r.__dict__["_strict_key"], 0)
        if sv >= 2 and tv == 1:
            escaped += 1

    def _hist(votes: dict) -> dict[int, int]:
        return dict(sorted(Counter(votes.values()).items()))

    def _singleton_rate(votes: dict) -> float:
        if not votes:
            return 0.0
        singles = sum(1 for v in votes.values() if v == 1)
        return singles / len(votes)

    pooling = sum(1 for facts in shipped_facts.values() if len(facts) >= 2)

    return IdentityAudit(
        doc_id=str(doc_id),
        total_claims=len(records),
        total_shipped_keys=len(shipped_votes),
        total_strict_keys=len(strict_votes),
        shipped_vote_histogram=_hist(shipped_votes),
        strict_vote_histogram=_hist(strict_votes),
        shipped_singleton_rate=_singleton_rate(shipped_votes),
        strict_singleton_rate=_singleton_rate(strict_votes),
        keys_pooling_2plus_facts=pooling,
        escaped_demotion_claims=escaped,
    )


def truncation_cost_from_span_novelty(per_pass_spans: list[int]) -> list[TruncationCost]:
    """From a per-pass span-novelty sequence (L4, summed over chunks/docs), the cost of stopping
    after pass k = fraction of newly-touched spans that arrive in passes > k."""
    total = sum(per_pass_spans)
    out: list[TruncationCost] = []
    for k in range(1, len(per_pass_spans)):
        lost = sum(per_pass_spans[k:])
        out.append(
            TruncationCost(k=k, lost=lost, total=total, pct=(lost / total if total else 0.0))
        )
    return out


# --------------------------------------------------------------------------------------------
# DB loaders (read-only) — every statement is a SELECT
# --------------------------------------------------------------------------------------------


def load_doc_payload(conn, doc_id) -> dict:
    """chunk_id -> [payload claim dict] for a doc, from km.chunk_extractions.payload. Read-only."""
    rows = conn.execute(
        text("SELECT chunk_id, payload FROM km.chunk_extractions WHERE doc_id = :d"),
        {"d": doc_id},
    ).all()
    out: dict = {}
    for row in rows:
        payload = row.payload or {}
        out[row.chunk_id] = list(payload.get("claims", []))
    return out


def load_doc_passes(conn, doc_id) -> dict[int, dict]:
    staged = _staged_by_chunk(conn, doc_id)
    return reconstruct_passes(staged)


def _staged_by_chunk(conn, doc_id) -> dict:
    payload = load_doc_payload(conn, doc_id)
    return {cid: staged_from_payload(claims) for cid, claims in payload.items()}


def replay_pass_novelty(conn, doc_id) -> list[PassNovelty]:
    return replay_pass_novelty_from_staged(_staged_by_chunk(conn, doc_id))


def replay_fidelity(conn, doc_id) -> FidelityReport:
    """Compare the replayed per-pass counts to the persisted extraction_passes rows.

    Known residual (measured 9/11 exact on the crawl, ~16/11700 total delta): ``claim_id``
    (identity.py) excludes ``attribute_hint`` and ``value_type``, so one claim_id can carry a
    different attribute_hint in different passes and _merge_pass persists only one representative
    — the replay can differ from the live count by a handful of claims. This is REPORTED as a
    delta, never raised; a large delta means the reconstruction is untrustworthy and every other
    number for the doc is void."""
    replayed = replay_pass_novelty(conn, doc_id)
    stored = conn.execute(
        text(
            "SELECT valid_pass_no, claims_emitted, claims_new FROM km.extraction_passes"
            " WHERE doc_id = :d AND NOT invalid_pass ORDER BY valid_pass_no"
        ),
        {"d": doc_id},
    ).all()
    stored_by_vp = {int(r.valid_pass_no): r for r in stored if r.valid_pass_no is not None}
    rows: list[FidelityRow] = []
    emitted_exact = new_exact = 0
    total_new_delta = 0
    for pn in replayed:
        s = stored_by_vp.get(pn.pass_no)
        s_emitted = int(s.claims_emitted) if s is not None else None
        s_new = int(s.claims_new) if s is not None else None
        em_ok = s_emitted is not None and s_emitted == pn.claims_emitted
        nw_ok = s_new is not None and s_new == pn.claims_new
        if em_ok:
            emitted_exact += 1
        if nw_ok:
            new_exact += 1
        if s_new is not None:
            total_new_delta += abs(s_new - pn.claims_new)
        rows.append(
            FidelityRow(
                valid_pass_no=pn.pass_no,
                replayed_emitted=pn.claims_emitted,
                stored_emitted=s_emitted,
                replayed_new=pn.claims_new,
                stored_new=s_new,
                emitted_exact=em_ok,
                new_exact=nw_ok,
            )
        )
    return FidelityReport(
        doc_id=str(doc_id),
        rows=rows,
        emitted_exact_passes=emitted_exact,
        new_exact_passes=new_exact,
        total_passes=len(rows),
        total_new_abs_delta=total_new_delta,
    )


def novelty_ladder(conn, doc_id) -> LadderReport:
    levels = novelty_ladder_from_staged(_staged_by_chunk(conn, doc_id))
    return LadderReport(doc_id=str(doc_id), levels=levels)


def truncation_recall_cost(conn, doc_ids: list | None = None) -> list[TruncationCost]:
    """Corpus-wide L4 truncation cost. Sums the L4 (span-only) per-pass novelty across every doc,
    then reports the fraction of newly-touched spans lost by stopping after each pass k."""
    if doc_ids is None:
        doc_ids = list_doc_ids(conn)
    max_len = 0
    per_pass_totals: list[int] = []
    for did in doc_ids:
        levels = novelty_ladder_from_staged(_staged_by_chunk(conn, did))
        l4 = levels["L4_span_only"]
        if len(l4) > max_len:
            per_pass_totals.extend([0] * (len(l4) - max_len))
            max_len = len(l4)
        for i, v in enumerate(l4):
            per_pass_totals[i] += v
    return truncation_cost_from_span_novelty(per_pass_totals)


def sighting_identity_audit(conn, doc_id, *, fold: bool = False) -> IdentityAudit:
    """Build AuditRecords by joining payload claims to km.claims (for the real cluster_id) and
    run the shipped-vs-honest key audit. Read-only. ``fold`` = the audited rows' resolve-side
    [resolution].polarity_fold_enabled (OI-204; the CLI threads it from km.toml)."""
    payload = load_doc_payload(conn, doc_id)
    # claim_id -> cluster_id from the resolved claim store (payload claim_id IS km.claims.claim_id).
    cluster_rows = conn.execute(
        text("SELECT claim_id, cluster_id FROM km.claims WHERE doc_id = :d"),
        {"d": doc_id},
    ).all()
    cluster_by_claim = {str(r.claim_id): r.cluster_id for r in cluster_rows}
    records: list[AuditRecord] = []
    for _chunk_id, claims in payload.items():
        for c in claims:
            cid = str(c["claim_id"])
            records.append(
                AuditRecord(
                    claim_id=cid,
                    doc_id=doc_id,
                    cluster_id=cluster_by_claim.get(cid),
                    char_start=int(c["char_start"]),
                    char_end=int(c["char_end"]),
                    modality=c.get("modality") or "",
                    polarity=c.get("polarity") or "",
                    entity_surface=c.get("entity_surface") or "",
                    attribute_surface=c.get("attribute_surface") or "",
                    attribute_hint=c.get("attribute_hint") or "",
                    value_type=c.get("value_type") or "",
                    value_raw=c.get("value_raw"),
                    scope=c.get("scope") or {},
                    sighting_passes=list(c.get("sighting_passes") or []),
                )
            )
    return sighting_identity_audit_from_records(doc_id, records, fold=fold)


def list_doc_ids(conn) -> list:
    rows = conn.execute(
        text("SELECT DISTINCT doc_id FROM km.chunk_extractions ORDER BY doc_id")
    ).all()
    return [r.doc_id for r in rows]


def resolve_doc_ref(conn, ref: str):
    """Resolve a --doc argument (a UUID string or a documents.filename) to a doc_id UUID."""
    try:
        return uuid.UUID(str(ref))
    except (ValueError, AttributeError):
        pass
    row = conn.execute(
        text("SELECT doc_id FROM km.documents WHERE filename = :f"),
        {"f": ref},
    ).first()
    if row is None:
        raise ValueError(f"no document with filename {ref!r}")
    return row.doc_id


def _doc_filename(conn, doc_id) -> str | None:
    row = conn.execute(
        text("SELECT filename FROM km.documents WHERE doc_id = :d"), {"d": doc_id}
    ).first()
    return row.filename if row is not None else None


def doc_forensics(conn, doc_id, *, fold: bool = False) -> DocForensics:
    """Full per-document forensic bundle: replayed novelty, fidelity self-check, novelty ladder,
    and the sighting-identity audit. Read-only. ``fold`` (OI-204) = the resolve-side
    [resolution].polarity_fold_enabled for the audited rows (threaded by the CLI)."""
    return DocForensics(
        doc_id=str(doc_id),
        filename=_doc_filename(conn, doc_id),
        pass_novelty=replay_pass_novelty(conn, doc_id),
        fidelity=replay_fidelity(conn, doc_id),
        ladder=novelty_ladder(conn, doc_id),
        identity=sighting_identity_audit(conn, doc_id, fold=fold),
    )
