"""Tension counterfactual — "would these claims mint tensions?", offline and read-only.

Promoted from the session-15 scratchpad pair-loop instruments (``zt/counterfactual.py`` +
``zt/groups.py``; provenance: ``docs/progress/session-16/oi144-instrumentation-report.md``
§1.1-§1.3, ``docs/progress/session-15/zero-tension-forensics.md`` Appendix B). Those scripts
predicted the F1 mint EXACTLY (74 hard / 19 requirement_gap predicted, 74 / 19 minted; 1,005
tensions total cross-validated between the two independent implementations) and are the
OI-144 A/B's counterfactual engine (plan Task 2,
``docs/plans/session-16/2026-07-28-oi144-scope-ab-plan.md``).

Design rules carried over verbatim from the scratchpad originals:

* **The real engine, not a reimplementation.** Every verdict comes from
  ``km.claims.contradict``'s own ``scope_compatibility`` / ``values_conflict`` /
  ``_bounds_exceeded`` / ``classify_pair`` / ``_same_span_artifact`` / ``_group_by`` /
  ``_primary``. A forked copy would drift from the shipped semantics and silently
  invalidate the A/B.
* **No model plane.** ``_make_rationale`` is stubbed and :class:`StubLLM`'s ``embed_texts``
  *raises* — a deliberate tripwire so the (default-OFF) semantic-advisory producer can never
  silently re-enable inside a measurement.
* **No writes.** The optional DB path opens a ``postgresql_readonly`` connection.

Public API (plan §Task 2 Interfaces):

``predict_pairs(claims, config) -> list[PairVerdict]``
    The pair loop with a labelled reason per pair — the instrument that shows *why* a pair
    stopped minting (OI-144's fix must appear as ``TENSION:hard`` →
    ``TENSION:scope_mismatch``).
``graft_scope(baseline_claims, arm_claims, match_key) -> GraftedClaims``
    Baseline claims with ``scope`` replaced by an arm-run's emission on scope-blind-key
    matches; everything else (entity/attribute/cluster/value/modality/polarity) is held
    fixed, so the census delta is attributable to the prompt and to nothing else.

⚠ The counterfactual reproduces the **structured** producer only (the semantic-advisory
producer is OFF by default — ``contradict._DEFAULT_SEMANTIC_ENABLED``). If it is ever
enabled, this instrument under-counts.
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from itertools import combinations
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from km.claims import contradict as C  # noqa: E402
from km.claims.compare import scope_compatibility, values_conflict  # noqa: E402
from km.claims.extract import _range_jaccard  # noqa: E402

__all__ = [
    "PairVerdict",
    "GraftReport",
    "GraftedClaims",
    "StubLLM",
    "predict_pairs",
    "census",
    "graft_scope",
    "scope_blind_key",
    "match_keys",
    "audit_lifetime_hard",
    "to_engine_claim",
    "evaluate_census",
    "load_claims",
    "load_lifetime_hard_tensions",
]

# ---------------------------------------------------------------------------
# labelled reasons (groups.py's vocabulary, extended where the A/B needs the split)
# ---------------------------------------------------------------------------

REASON_MAX_GROUP = "no_tension:group_exceeds_max_group_claims"
REASON_SCOPE_MATRIX_NONE = "no_tension:scope_matrix_none"
REASON_VALUES_UNCOMPARABLE = "no_tension:values_uncomparable(values_conflict=None)"
REASON_AGREE = "no_tension:agree(same value, same polarity)"
REASON_CONSISTENT = "no_tension:differing value + opposite polarity"
REASON_SAME_SPAN = "no_tension:same_span_artifact_guard(OI-109)"
#: OI-332 (session 81). The same-document `scope_mismatch` guard. This instrument mirrors
#: the shipped producer, so it must carry the guard too — a counterfactual that mints a
#: class the engine no longer mints is not a counterfactual. The PRE-fix replays already on
#: disk (eval/reports/session-78/e-final/g4-3-oi142-pairs.jsonl) are unaffected: they are
#: frozen artefacts, and the OI-332 measurement was taken FROM them.
REASON_SAME_DOC_SCOPE_MISMATCH = "no_tension:same_document_scope_mismatch_guard(OI-332)"
REASON_MATRIX_NONE = "no_tension:matrix_none"
REASON_DUPLICATE = "no_tension:duplicate_dedupe_key"

#: Sentinel authority tier for claim dicts that carry none (affects only cluster-primary
#: ordering and impact, neither of which changes a mint/no-mint verdict).
_DEFAULT_AUTHORITY_TIER = 3

#: The 29 class-(a) scope-omission rows — the OI-144 A/B's G0/G1 denominator (plan D4).
#: Transcribed from ``docs/progress/session-16/hard-tension-retriage-37.md`` §4.1 (the 24
#: dismiss-with-reason scope-omission rows: 16 country-heading + 4 worked-example + 3
#: benchmark-row + 1 test-vector) and §4.2 (the 5 COVID clinical rows, class (a) but held
#: back for human adjudication). 8-hex tension_id prefixes, as the retriage prints them.
CLASS_A_TENSION_PREFIXES: frozenset[str] = frozenset(
    {
        # country heading never emitted as a scope key (16)
        "43ce6744",
        "6fe124a6",
        "9bf98c91",
        "a74229cc",
        "b921c500",
        "c8cc40ea",
        "f444d1bb",
        "f87d1e50",
        "fe34e79d",
        "498a63e3",
        "6f2f28b4",
        "cbf17a26",
        "dc0a07b7",
        "2fc83221",
        "ab57ac78",
        "e2232885",
        # worked-example / fragment index (4)
        "0eec87c5",
        "994ab4fa",
        "d5e7ca02",
        "8a3ae78b",
        # benchmark table row / assistant model (3)
        "3dafb2c8",
        "a5e201f6",
        "792d74b3",
        # test-vector index (1)
        "7f236c12",
        # COVID clinical rows — class (a), adjudicate-first (5)
        "50b93789",
        "c6b9b3ca",
        "bc9da378",
        "567fb579",
        "de9c7089",
    }
)


class StubLLM:
    """Model-plane tripwire. ``complete``/``chat`` are inert; ``embed_texts`` raises."""

    def complete(self, *a, **k):  # pragma: no cover - inert
        return "STUB"

    def chat(self, *a, **k):  # pragma: no cover - inert
        return "STUB"

    def embed_texts(self, texts):
        raise AssertionError("semantic pass must stay disabled")


@dataclass(frozen=True)
class PairVerdict:
    """One cluster-primary pair, with the labelled cause of its (non-)tension."""

    claim_a_id: str
    claim_b_id: str
    would_mint: bool
    ttype: str | None
    reason: str
    scope_relation: str | None = None
    entity_id: str | None = None
    attribute_id: str | None = None
    cluster_a_id: str | None = None
    cluster_b_id: str | None = None
    doc_a_id: str | None = None
    doc_b_id: str | None = None
    cross_doc: bool = False
    scope_a: dict = field(default_factory=dict)
    scope_b: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# claim-dict -> engine claim
# ---------------------------------------------------------------------------


def _as_uuid(value) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    return uuid.UUID(str(value))


def _as_date(value) -> date | None:
    if value is None or (isinstance(value, date) and not isinstance(value, datetime)):
        return value
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def to_engine_claim(claim: dict) -> C._Claim:
    """Coerce a claim dict (DB row, export row, or staged claim) into ``contradict._Claim``.

    Tolerant on the fields that do not steer a verdict (title, quote, dates, tier) and strict
    on the ones that do (entity/attribute/cluster identity, value, modality, polarity, scope,
    span).
    """
    return C._Claim(
        claim_id=str(claim["claim_id"]),
        entity_id=_as_uuid(claim.get("entity_id")),
        attribute_id=_as_uuid(claim.get("attribute_id")),
        value_type=claim.get("value_type"),
        value_norm=claim.get("value_norm"),
        modality=claim.get("modality"),
        polarity=claim.get("polarity", "affirms"),
        scope=claim.get("scope") or {},
        cluster_id=_as_uuid(claim.get("cluster_id")),
        authority_tier=int(claim.get("authority_tier") or _DEFAULT_AUTHORITY_TIER),
        asserted_at=_as_date(claim.get("asserted_at")),
        created_at=_as_date(claim.get("created_at") or claim.get("created_date")),
        quote=claim.get("quote") or "",
        value_raw=claim.get("value_raw") or "",
        doc_id=_as_uuid(claim.get("doc_id")),
        char_start=int(claim.get("char_start") or 0),
        char_end=int(claim.get("char_end") or 0),
        doc_title=claim.get("doc_title") or "",
        tolerance=claim.get("tolerance") or {},
    )


# ---------------------------------------------------------------------------
# the pair loop
# ---------------------------------------------------------------------------


def _verdict(
    ra: C._Claim,
    rb: C._Claim,
    *,
    would_mint: bool,
    ttype: str | None,
    reason: str,
    scope_relation: str | None,
) -> PairVerdict:
    return PairVerdict(
        claim_a_id=ra.claim_id,
        claim_b_id=rb.claim_id,
        would_mint=would_mint,
        ttype=ttype,
        reason=reason,
        scope_relation=scope_relation,
        entity_id=str(ra.entity_id),
        attribute_id=str(ra.attribute_id),
        cluster_a_id=str(ra.cluster_id) if ra.cluster_id else None,
        cluster_b_id=str(rb.cluster_id) if rb.cluster_id else None,
        doc_a_id=str(ra.doc_id),
        doc_b_id=str(rb.doc_id),
        cross_doc=ra.doc_id != rb.doc_id,
        scope_a=dict(ra.scope or {}),
        scope_b=dict(rb.scope or {}),
    )


def predict_pairs(claims: list[dict], config: Any) -> list[PairVerdict]:
    """Classify every cluster-primary pair the structured producer would look at.

    Mirrors ``contradict._evaluate``'s structured pass exactly — the same grouping
    (``entity_id``, ``attribute_id``), the same ``value_type != 'text' AND cluster_id IS NOT
    NULL`` eligibility filter, the same ``max_group_claims`` skip, the same OI-109 same-span
    suppression, the same OI-332 same-document ``scope_mismatch`` guard, the same
    ``(ttype, dedupe_key)`` de-duplication — but records a labelled
    verdict for EVERY pair instead of only the minting ones. The engine's own
    ``_structured_ttype`` logic is re-walked step by step so the reason can name which step
    stopped the pair; the primitives it calls are the shipped ones.

    ``config`` may be a ``km.common.config.Config`` or a plain toml-shaped dict
    (``{"contradiction": {...}}``) — ``contradict._cfg_section`` accepts both.
    """
    engine_claims = [to_engine_claim(c) for c in claims]
    max_group = C._max_group(config)
    suppress_same_span = C._same_span_suppression_enabled(config)
    suppress_same_doc_sm = C._same_doc_scope_mismatch_suppression_enabled(config)

    verdicts: list[PairVerdict] = []
    seen_keys: set[tuple[str, frozenset]] = set()

    grouped = C._group_by(engine_claims, lambda c: (c.entity_id, c.attribute_id))
    for group in grouped.values():
        by_cluster = C._group_by(
            [c for c in group if c.value_type != "text" and c.cluster_id is not None],
            lambda c: c.cluster_id,
        )
        rep_groups = [(C._primary(members), members) for members in by_cluster.values()]
        over_max = len(group) > max_group
        for (ra, ma), (rb, mb) in combinations(rep_groups, 2):
            if over_max:
                # contradict skips the whole group before any pair is examined; the pair is
                # still reported so the accounting stays pair-level and the skip is visible.
                verdicts.append(
                    _verdict(
                        ra,
                        rb,
                        would_mint=False,
                        ttype=None,
                        reason=REASON_MAX_GROUP,
                        scope_relation=None,
                    )
                )
                continue

            relation = scope_compatibility(ra.scope, rb.scope)
            if relation != "comparable":
                ttype = C.classify_pair(ra.modality, rb.modality, scope_compatible=False)
                if ttype:
                    reason = f"TENSION:{ttype}(scope_{relation})"
                else:  # pragma: no cover - classify_pair is total
                    reason = REASON_SCOPE_MATRIX_NONE
            else:
                vc = values_conflict(
                    ra.value_type, ra.value_norm, rb.value_norm, ra.tolerance or {}, config
                )
                be = C._bounds_exceeded(ra, rb)
                # contradict.py:471-474 verbatim: ``polar_conflict = None if vc is None else
                # (...)`` and then ``if polar_conflict or be`` — so an unparseable/text value
                # (vc is None) STILL mints when a principle envelope is exceeded. Short-
                # circuiting on ``vc is None`` would silently drop the bounds_anomaly route.
                polar = None if vc is None else (bool(vc) != (ra.polarity != rb.polarity))
                if not (polar or be):
                    ttype = None
                    if vc is None:
                        reason = REASON_VALUES_UNCOMPARABLE
                    else:
                        reason = REASON_AGREE if not vc else REASON_CONSISTENT
                else:
                    ttype = C.classify_pair(
                        ra.modality,
                        rb.modality,
                        scope_compatible=True,
                        bounds_exceeded=be,
                    )
                    cause = "bounds_exceeded" if be and not polar else "value_conflict"
                    reason = (
                        f"TENSION:{ttype}({cause})"
                        if ttype
                        else REASON_MATRIX_NONE  # pragma: no cover - matrix is total
                    )

            if ttype and suppress_same_span and C._same_span_artifact(ma, mb):
                ttype, reason = None, REASON_SAME_SPAN

            if (
                ttype == "scope_mismatch"
                and suppress_same_doc_sm
                and C._single_document_pair(ma, mb)
            ):
                ttype, reason = None, REASON_SAME_DOC_SCOPE_MISMATCH

            if ttype:
                key = (ttype, frozenset({ra.cluster_id.hex, rb.cluster_id.hex}))
                if key in seen_keys:
                    ttype, reason = None, REASON_DUPLICATE
                else:
                    seen_keys.add(key)

            verdicts.append(
                _verdict(
                    ra,
                    rb,
                    would_mint=ttype is not None,
                    ttype=ttype,
                    reason=reason,
                    scope_relation=relation,
                )
            )
    return verdicts


def census(verdicts: list[PairVerdict]) -> dict[str, int]:
    """Minted-tension counts by ttype (non-minting verdicts excluded)."""
    return dict(collections.Counter(v.ttype for v in verdicts if v.would_mint))


def reason_census(verdicts: list[PairVerdict]) -> dict[str, int]:
    """Every verdict counted by its labelled reason — the forensics view."""
    return dict(collections.Counter(v.reason for v in verdicts).most_common())


# ---------------------------------------------------------------------------
# the scope graft
# ---------------------------------------------------------------------------


# MOVED (session 27, design §2): ``_canon`` / ``scope_blind_key`` / ``_pick_one_to_many``
# now live in ``km.claims.scope_vote`` — the shipped extract-side vote uses the SAME objects,
# so the two-copies-divergence guard (test_oi144_ab_score.py identity assertion) holds by
# construction. Re-exported here so every existing consumer (oi144_ab_score, the tests, the
# CLI paths below) keeps its import surface.
from km.claims.scope_vote import _canon, _pick_one_to_many, scope_blind_key  # noqa: E402, F401


def match_keys(claim: dict, match_key: Callable[[dict], Any] = scope_blind_key) -> list:
    """EVERY key a claim may legitimately match under — the cross-plane attribute fix.

    ⚠ The two planes do not name attributes the same way, and a single key silently
    under-matches the exact population the A/B is measuring:

    * **arm claims** come from the driver's staged output, so ``attribute_hint`` is present
      and ``_proxy_key`` prefers it whenever it resolved (``extract.py:1761-1764``). The hint
      is the CANONICAL, English attribute name.
    * **baseline claims** are ``km.claims`` / abset rows. That table has NO ``attribute_hint``
      column, only the verbatim ``attribute_surface``.

    On a Russian document the surface is Cyrillic and inflected while the hint is English, so
    the single-key matcher misses — and 16 of the 29 class-(a) rows live in one RU document.
    A miss reads as "unmatched", the baseline scope is retained, and the graft silently
    under-counts the arm's effect: a scoring bug that decides G0/G1.

    So each claim is indexed under the keys of every attribute-token variant it can present:
    the hint-derived key, the surface-derived key, and (for baseline rows carrying it) the
    ``attribute_canonical_name``-derived key. A match on ANY variant is a match. This lives in
    the matching layer on purpose — :func:`scope_blind_key` keeps its exported name, signature
    and instr-§3.6 semantics, and a caller-supplied ``match_key`` inherits the same treatment.
    """
    keys: list = []
    for variant in _attr_variants(claim):
        k = match_key(variant)
        if k not in keys:
            keys.append(k)
    return keys


def _attr_variants(claim: dict) -> list[dict]:
    """The claim, plus shallow copies presenting each alternative attribute token."""
    variants = [claim]
    surface = claim.get("attribute_surface")
    hint = claim.get("attribute_hint")
    if hint and hint != "new" and surface:
        without_hint = dict(claim)
        without_hint.pop("attribute_hint", None)
        variants.append(without_hint)
    canonical = claim.get("attribute_canonical_name")
    if canonical and canonical != hint and canonical != surface:
        as_canonical = dict(claim)
        as_canonical.pop("attribute_hint", None)
        as_canonical["attribute_surface"] = canonical
        variants.append(as_canonical)
    return variants


@dataclass
class GraftReport:
    """Validity numbers for one graft — report these as first-class (instr. §4.1)."""

    baseline_total: int = 0
    arm_total: int = 0
    matched: int = 0
    unmatched: int = 0
    one_to_many: int = 0
    arm_unmatched: int = 0
    scope_changed: int = 0

    @property
    def match_rate(self) -> float:
        """Fraction of baseline claims that received an arm scope (< 0.7 ⇒ not reportable)."""
        return self.matched / self.baseline_total if self.baseline_total else 0.0

    def to_dict(self) -> dict:
        out = asdict(self)
        out["match_rate"] = self.match_rate
        return out


class GraftedClaims(list):
    """``list[dict]`` of grafted baseline claims, carrying its :class:`GraftReport`.

    A plain list is what every downstream consumer wants (it feeds straight into
    :func:`predict_pairs`); the report rides along as an attribute so the validity numbers
    cannot be dropped on the floor.
    """

    report: GraftReport

    def __init__(self, claims, report: GraftReport):
        super().__init__(claims)
        self.report = report


# ``_pick_one_to_many`` moved to ``km.claims.scope_vote`` (re-imported above).


def graft_scope(
    baseline_claims: list[dict],
    arm_claims: list[dict],
    match_key: Callable[[dict], Any] = scope_blind_key,
    *,
    span_jaccard_min: float | None = None,
) -> GraftedClaims:
    """Return the baseline claims with ``scope`` replaced by the arm's emission.

    Everything except ``scope`` is held constant (entity_id, attribute_id, cluster_id,
    value_norm, modality, polarity, spans), so the difference between the baseline census
    and the grafted census is attributable to the prompt and to nothing else (instr. §4.1).
    Baseline claims with no arm match keep their own scope and are counted in
    ``report.unmatched``; arm claims that match no baseline claim are counted in
    ``report.arm_unmatched``.

    ``span_jaccard_min`` (optional) additionally requires character-range Jaccard agreement
    between a baseline claim and an arm candidate, using the shipped ``_range_jaccard`` — the
    same span rule the saturation store uses.

    Matching is over :func:`match_keys`, not a single key: an arm claim and a baseline claim
    match when ANY of their attribute-token variants agree (see :func:`match_keys` for why a
    single key silently under-matches the RU class-(a) population).
    """
    index: dict[Any, list[dict]] = {}
    for c in arm_claims:
        for k in match_keys(c, match_key):
            index.setdefault(k, []).append(c)

    report = GraftReport(baseline_total=len(baseline_claims), arm_total=len(arm_claims))
    matched_arm_ids: set[int] = set()
    out: list[dict] = []

    for base in baseline_claims:
        grafted = dict(base)
        candidates = []
        for k in match_keys(base, match_key):
            for c in index.get(k, []):
                if not any(c is seen for seen in candidates):
                    candidates.append(c)
        if span_jaccard_min is not None and candidates:
            span = (int(base.get("char_start") or 0), int(base.get("char_end") or 0))
            candidates = [
                c
                for c in candidates
                if _range_jaccard(
                    span, (int(c.get("char_start") or 0), int(c.get("char_end") or 0))
                )
                >= span_jaccard_min
            ]
        if not candidates:
            report.unmatched += 1
            out.append(grafted)
            continue
        for c in candidates:
            matched_arm_ids.add(id(c))
        if len(candidates) > 1:
            report.one_to_many += 1
            chosen = _pick_one_to_many(base, candidates)
        else:
            chosen = candidates[0]
        report.matched += 1
        new_scope = dict(chosen.get("scope") or {})
        if _canon(new_scope) != _canon(base.get("scope") or {}):
            report.scope_changed += 1
        grafted["scope"] = new_scope
        out.append(grafted)

    report.arm_unmatched = sum(1 for c in arm_claims if id(c) not in matched_arm_ids)
    return GraftedClaims(out, report)


# ---------------------------------------------------------------------------
# whole-engine cross-check (counterfactual.py's independent implementation)
# ---------------------------------------------------------------------------


def evaluate_census(
    claims: list[dict],
    config: Any,
    *,
    entity_claim_counts: dict[str, int] | None = None,
    nospan: bool = False,
) -> dict[str, int]:
    """Independent census via the REAL ``contradict._evaluate`` (rationale stubbed).

    Kept alongside :func:`predict_pairs` for the reason session 15 kept both: two independent
    implementations of the same prediction that agreed to the tension (1,005 = 1,005). A
    disagreement here is a bug in one of them, and the A/B must not be scored until it is
    reconciled.
    """
    engine_claims = [to_engine_claim(c) for c in claims]
    counts = entity_claim_counts or collections.Counter(str(c.entity_id) for c in engine_claims)

    saved_rationale = C._make_rationale
    saved_same_span = C._same_span_artifact
    C._make_rationale = lambda llm, cfg, ttype, poles: "STUB-RATIONALE"
    if nospan:
        C._same_span_artifact = lambda a, b: False
    try:
        tensions, *_ = C._evaluate(
            engine_claims,
            cfg=config,
            llm=StubLLM(),
            entity_claim_counts=dict(counts),
            existing_tension_keys=set(),
            existing_supersession_keys=set(),
        )
    finally:
        C._make_rationale = saved_rationale
        C._same_span_artifact = saved_same_span
    return dict(collections.Counter(t.ttype for t in tensions))


# ---------------------------------------------------------------------------
# optional DB reads (READ-ONLY) + CLI
# ---------------------------------------------------------------------------

_CLAIMS_SQL = """
    SELECT c.claim_id, c.entity_id, c.entity_surface, c.attribute_id, c.attribute_surface,
           c.value_type, c.value_norm, c.modality::text AS modality, c.polarity, c.scope,
           c.cluster_id, c.authority_tier, c.asserted_at, c.created_at::date AS created_at,
           c.quote, c.value_raw, c.doc_id, c.char_start, c.char_end, c.language,
           COALESCE(NULLIF(d.meta->>'title', ''), d.filename) AS doc_title,
           d.filename AS doc_filename, a.tolerance AS tolerance,
           -- km.claims has NO attribute_hint column, so a baseline row can only key on the
           -- verbatim surface. The canonical name is the arm plane's token (the staged
           -- attribute_hint); carrying it lets match_keys() bridge the two planes.
           a.canonical_name AS attribute_canonical_name
    FROM km.claims c
    JOIN km.attributes a ON a.attribute_id = c.attribute_id {attr_join}
    JOIN km.documents d ON d.doc_id = c.doc_id AND d.status IN ('active', 'degraded')
    WHERE c.superseded_by IS NULL {advisory_gate}
    {doc_filter}
"""

#: The production advisory gate — ``contradict``'s own candidate SQL carries this clause
#: verbatim, which is why the counterfactual carries it too. Lifting it is a MEASUREMENT-ONLY
#: posture (OI-171 / run-scorecard condition 3): it answers "what would the comparison logic
#: predict if the strata gate had not put these claims out of the engine's sight", and is
#: never a statement about what the deployed engine does. Default stays ON.
_ADVISORY_GATE = "AND NOT c.advisory"

_HARD_TENSIONS_SQL = """
    SELECT tension_id::text AS tension_id, ttype::text AS ttype, status::text AS status,
           dismissed_spurious, needs_reeval, pole_claims, dedupe_key
    FROM km.tensions WHERE ttype = 'hard'
"""


def load_claims(
    conn,
    *,
    doc_ids: list[str] | None = None,
    relaxed: bool = False,
    include_advisory: bool = False,
) -> list[dict]:
    """Read contradict-eligible claim rows.

    ``relaxed`` drops the ``attributes.status = 'canonical'`` join the production engine
    applies (the session-15 forensics mode).

    ``include_advisory`` drops the ``AND NOT c.advisory`` clause — the OI-171 relaxed-posture
    read. It is a MEASUREMENT knob only: it changes what this instrument feeds the engine's
    comparison logic, never what the deployed engine sees. Both default to ``False``, so the
    default SQL is byte-identical to the production gate (pinned by a unit test).
    """
    from sqlalchemy import text  # local import: keeps the library path DB-free

    sql = _CLAIMS_SQL.format(
        attr_join="" if relaxed else "AND a.status = 'canonical'",
        advisory_gate="" if include_advisory else _ADVISORY_GATE,
        doc_filter="AND c.doc_id = ANY(CAST(:docs AS uuid[]))" if doc_ids else "",
    )
    params = {"docs": list(doc_ids)} if doc_ids else {}
    return [dict(r) for r in conn.execute(text(sql), params).mappings().all()]


def load_lifetime_hard_tensions(conn) -> list[dict]:
    """Every LIFETIME ``ttype='hard'`` row — status-blind on purpose.

    ⚠ instr. §6.1: as of 2026-07-28 all 80 hard rows are dismissed, so a
    ``status='open' AND NOT dismissed_spurious`` filter returns nothing and makes the gate
    vacuous. That is the F1/T5b failure shape; do not re-introduce it.
    """
    from sqlalchemy import text

    return [dict(r) for r in conn.execute(text(_HARD_TENSIONS_SQL)).mappings().all()]


def audit_lifetime_hard(claims: list[dict], tensions: list[dict], verdicts: list[PairVerdict]):
    """Classify each lifetime hard row as reproduced / stale / missing against a prediction.

    ``stale`` = the two poles no longer share an (entity_id, attribute_id) group, so the pair
    is not even examined by contradict and can never re-mint (the D-IMPL-114 remediation
    class — 43 of the 80 rows per the retriage). ``missing_pole`` = a pole claim is not in
    the loaded candidate set at all.
    """
    by_id = {str(c["claim_id"]): c for c in claims}
    minted_hard = {
        frozenset({v.cluster_a_id, v.cluster_b_id}) for v in verdicts if v.ttype == "hard"
    }
    minted_any = {
        frozenset({v.cluster_a_id, v.cluster_b_id}): v.ttype for v in verdicts if v.would_mint
    }
    out = []
    for t in tensions:
        poles = [str(p) for p in (t.get("pole_claims") or [])]
        rows = [by_id.get(p) for p in poles]
        key: frozenset | None = None
        if len(poles) != 2 or any(r is None for r in rows):
            verdict = "missing_pole"
            now_ttype = None
        else:
            a, b = rows
            same_group = (str(a["entity_id"]), str(a["attribute_id"])) == (
                str(b["entity_id"]),
                str(b["attribute_id"]),
            )
            key = frozenset({str(a.get("cluster_id")), str(b.get("cluster_id"))})
            now_ttype = minted_any.get(key)
            if not same_group:
                verdict = "stale_distinct_group"
            elif key in minted_hard:
                verdict = "reproduced_hard"
            elif now_ttype:
                verdict = f"reclassified_{now_ttype}"
            else:
                verdict = "not_reproduced"
        out.append(
            {
                "tension_id": t["tension_id"],
                "status": t.get("status"),
                "dismissed_spurious": t.get("dismissed_spurious"),
                "needs_reeval": t.get("needs_reeval"),
                "pole_claims": poles,
                "verdict": verdict,
                "predicted_ttype": now_ttype,
                # Two lifetime ROWS can share one cluster pair (the remediation rebound the
                # poles), so |reproduced rows| >= |distinct predicted hard pairs|. Carrying
                # the key makes that reconciliation computable instead of hand-waved.
                "cluster_pair": sorted(key) if key else None,
            }
        )
    # Deterministic representative per cluster pair: a still-live row (needs_reeval falsy)
    # before an already-dismissed one, then by tension_id. Every later row on the same pair
    # is a duplicate — it contributes no NEW predicted pair, which is how |reproduced rows|
    # reconciles with |distinct predicted hard pairs|.
    seen: set[tuple] = set()
    for row in sorted(out, key=lambda r: (bool(r["needs_reeval"]), r["tension_id"])):
        cp = tuple(row["cluster_pair"]) if row["cluster_pair"] else None
        dup = bool(row["verdict"] == "reproduced_hard" and cp and cp in seen)
        row["duplicate_cluster_pair"] = dup
        if row["verdict"] == "reproduced_hard" and cp:
            seen.add(cp)
    return out


def _main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--docs", help="comma-separated doc_ids, or a file with one per line")
    ap.add_argument("--relaxed", action="store_true", help="drop the attributes.status join")
    ap.add_argument(
        "--include-advisory",
        action="store_true",
        help=(
            "MEASUREMENT-ONLY: drop the production 'AND NOT c.advisory' gate so the pair loop "
            "also sees strata-degraded / single-sighting claims (OI-171 relaxed posture). "
            "Not a config change and not a statement about the deployed engine."
        ),
    )
    ap.add_argument("--cross-check", action="store_true", help="also run contradict._evaluate")
    ap.add_argument("--hard-audit", action="store_true", help="classify lifetime hard rows")
    ap.add_argument("--out", help="write the census JSON here")
    ap.add_argument("--pairs-out", help="write every labelled pair verdict here")
    args = ap.parse_args(argv)

    from km.common.config import load_config
    from km.common.db import get_engine

    doc_ids = None
    if args.docs:
        raw = args.docs.split(",")
        if "," not in args.docs and Path(args.docs).is_file():
            raw = Path(args.docs).read_text().split()
        doc_ids = [d.strip() for d in raw if d.strip()]

    cfg = load_config()
    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    with get_engine().connect().execution_options(postgresql_readonly=True) as conn:
        claims = load_claims(
            conn,
            doc_ids=doc_ids,
            relaxed=args.relaxed,
            include_advisory=args.include_advisory,
        )
        tensions = load_lifetime_hard_tensions(conn) if args.hard_audit else []

    verdicts = predict_pairs(claims, cfg)
    result: dict = {
        "generated_at": datetime.now(UTC).isoformat(),
        "doc_ids": doc_ids,
        "relaxed_attr_status": args.relaxed,
        "claims_loaded": len(claims),
        "pairs_examined": len(verdicts),
        "census": census(verdicts),
        "reason_census": reason_census(verdicts),
    }
    # Announced only when the (default-OFF) relaxed posture is actually used: the no-flag
    # output is committed baseline evidence (eval/reports/session-23/
    # tension-counterfactual-pre-merge.txt, 134/134/1), so a new key must never appear in it.
    if args.include_advisory:
        result["include_advisory"] = True
    if args.cross_check:
        result["evaluate_census"] = evaluate_census(claims, cfg)
        result["cross_check_agrees"] = result["evaluate_census"] == result["census"]
    if args.hard_audit:
        audit = audit_lifetime_hard(claims, tensions, verdicts)
        for row in audit:
            row["class_a_scope_omission"] = row["tension_id"][:8] in CLASS_A_TENSION_PREFIXES
        reproduced = [a for a in audit if a["verdict"] == "reproduced_hard"]
        distinct = [a for a in reproduced if not a["duplicate_cluster_pair"]]
        result["lifetime_hard_total"] = len(audit)
        result["lifetime_hard_by_verdict"] = dict(
            collections.Counter(a["verdict"] for a in audit).most_common()
        )
        result["reconciliation"] = {
            "predicted_hard_pairs": result["census"].get("hard", 0),
            "reproduced_rows": len(reproduced),
            "reproduced_distinct_cluster_pairs": len(distinct),
            "duplicate_cluster_pair_rows": len(reproduced) - len(distinct),
            "non_reproducing_rows": len(audit) - len(distinct),
            "class_a_rows_declared": len(CLASS_A_TENSION_PREFIXES),
            "class_a_rows_reproduced": sum(1 for a in distinct if a["class_a_scope_omission"]),
        }
        result["lifetime_hard_audit"] = audit

    print(json.dumps({k: v for k, v in result.items() if k != "lifetime_hard_audit"}, indent=1))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(result, indent=1, default=str))
        print("wrote", args.out)
    if args.pairs_out:
        Path(args.pairs_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.pairs_out).write_text(
            json.dumps([asdict(v) for v in verdicts], indent=1, default=str)
        )
        print("wrote", args.pairs_out)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())
