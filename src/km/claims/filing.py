"""Package 3 (session 39) — ``entity_merge`` file-on-evidence: the filing predicate, the
unfiled-pair ledger write, and the erosion-sampler draw helpers.

WHY THIS MODULE EXISTS
----------------------
Both entity-resolution producers — the ``resolve`` stage and the ``relate`` stage — file an
``entity_merge`` review item for EVERY ``mint_provisional_review`` decision that has candidates.
Measured on the session-38 census window (19,602 items), 9,744 of those items are middle-band
pairs whose only evidence is a plain ANN cosine below 0.78 against a left entity with fewer than
10 claims: they carry no signal a reviewer can act on, and they are the bulk of the queue.

Package 3 files on EVIDENCE instead. A dropped pair still MINTS its provisional entity — only
the review ITEM is suppressed, and the full would-have-been ref is written to
``km.entity_merge_unfiled`` in the SAME stage transaction, so nothing is destroyed.

HONEST ARITHMETIC (plan §0, MF-1 — stated, not relitigated): the predicate delivers ≈ −50% of
``entity_merge`` mints, NOT −85..92%. Every non-middle-band path (two_high_llm, homonym_divert,
ann_uncorroborated, llm_new, year_veto, designator_veto) carries top score ≥ 0.83 or trgm 1.0
and passes the floor clause wholesale — BY DESIGN: the guard paths are evidence-bearing by
construction, which is the point of file-on-evidence. P3 alone does not reach the owner's
"tens/week" headline; the program target is the PRODUCT of P1 × P2 × P3 × P4.

OI-110 DISTINCTION (recorded verbatim in the D-IMPL entry): gating *filing* on score is
defensible — score allocates ATTENTION, never verdict — and the converse holds: trgm-1.0 junk
(the OI-110 exhibit) still FILES under this predicate, so the predicate is conservative in
exactly the direction OI-110 warned about. **No reviewer and no machine may read "filed via the
score clause" as merge-likelihood evidence.**

ONE-SHOT SEMANTICS (A-3): the predicate is evaluated ONCE, at mint time, against the left
entity's ``claim_count`` *as of that moment*. A pair dropped when left had 3 claims is never
re-evaluated when left reaches 50. The weekly erosion sample (§6) and, if it ever runs, a
Package-4 campaign over the ledger are the only later looks. ``twin_sweep`` is NOT a recall
channel for this band: it is cross-script-only (``sl.cyr <> sr.cyr``) at cosine ≥ 0.86 and is
structurally blind to the dropped population.

NAMED ACCEPTED GAP (MJ-2): phonetic re-spellings the pure-trigram translit arm cannot bridge
(``Полар Рич`` → ``Polar Rich`` vs the entity ``Polar Reach``, OI-71) reach candidates only
through the plain ANN arm while ``resolution.cross_script_ann_arm`` is shipped false; below the
0.78 floor they drop with no channel until arm 4 flips. Accepted and named. (Owner R-132-2,
session 132, flipped arm 4 ON in km.toml; the gap closes for resolve / relate runs after the
restart.)
CORRECTED (lane O71, session 131): as first built, arm 4 could NOT open that channel for a twin arm
3 already held — it re-reads the same neighbour list at the same score and the blocking merge kept
the earlier ``ann`` label on a tie, so only twins ranked beyond ``blocking_top_k`` were relabelled.
Owner R-131-26 added RELABEL-ON-TIE in ``blocking.block_candidates`` (lever-gated with arm 4): with
the arm on, an opposite-script entity arm 3 holds now carries ``ann_cross_script`` and files.

CONFIG (A-4). The four keys live in ``km.toml [resolution]``. They ARE flattened into
``km.config`` by ``seed_config_table`` like every other toml key, but they are listed in
``config.ADMIN_EDITABLE_EXCLUDE``, so ``effective_config`` (which overlays only
``admin_editable`` rows) can never overlay them and the admin PUT 404s — km.toml plus a worker
restart is the ONLY path, the ``resolution.candidate_order_salted_tiebreak`` precedent. Module
defaults mirror km.toml (the ``blocking._RES_DEFAULTS`` precedent) so an old km.toml can never
crash a stage.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from km.common.config import cfg_value
from km.graph.contract.fragments import retired_predicate

if TYPE_CHECKING:  # avoid an import cycle at runtime (blocking/decide import config only)
    from km.claims.blocking import Candidate
    from km.claims.decide import Decision

#: Stamped into every ledger row's ``predicate`` blob. Bump on ANY semantic change to the
#: clauses so a replay can tell which contract produced a row.
FILING_PREDICATE_VERSION = "p3.v1"

#: MJ-2: 0.78, NOT 0.80. Live cross-script twin cosine tops out ~0.79; at 0.80 those pairs
#: drop with no channel at all (twin_sweep is blind below 0.86, the translit arm cannot see
#: a phonetic re-spelling).
FILING_FLOOR_DEFAULT: float = 0.78

#: Left entity's ``claim_count`` at mint time. Merging into (or wrongly away from) a
#: heavily-cited entity is high-stakes regardless of how weak the surface evidence is.
FILING_IMPACT_FLOOR_DEFAULT: int = 10

#: Blocking arms whose hit is itself corroboration — a surface/identifier agreement, not a
#: bare embedding neighbourhood. ``ann_cross_script`` was included while arm 4 shipped dark
#: (until owner R-132-2 flipped it on, session 132), so the flip cannot silently start
#: dropping the very pairs the arm exists to surface (MJ-2).
CORROBORATED_VIAS_DEFAULT: tuple[str, ...] = ("trgm", "translit", "hard_id", "ann_cross_script")

#: Code default OFF — the deployed state at land time is byte-identical to pre-P3 behaviour.
FILE_ON_EVIDENCE_DEFAULT: bool = False

#: ``ref.producer`` stamped on review items the erosion sampler files. A DIFFERENT population
#: from the two stage producers: sampler items are deliberately EXCLUDED from the plan §5
#: exact-count invariant.
SAMPLER_PRODUCER = "unfiled_sampler"


@dataclass(frozen=True)
class FilingVerdict:
    """Whether this ``entity_merge`` pair files a review item, and why.

    ``reasons`` names the clauses that MATCHED (empty tuple when the pair is dropped);
    ``predicate`` is the jsonb-safe blob persisted on the ledger row so a replay never has to
    guess which thresholds were in force.
    """

    file: bool
    reasons: tuple[str, ...]
    predicate: dict


def _finite_or_none(x: Any) -> float | None:
    """NaN/±inf/None/non-numeric → ``None``; finite → ``float``. Mirrors ``decide._finite``.

    Kept local (a two-line duplicate) rather than imported so this module stays importable
    from anywhere in the claims package without dragging in ``decide``'s import graph; the
    behaviour is pinned by ``test_predicate_blob_is_jsonb_safe_for_a_nan_score``.
    """
    try:
        f = float(x)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _flag_on(cfg) -> bool:
    return bool(
        cfg_value(cfg, "resolution.entity_merge_file_on_evidence", FILE_ON_EVIDENCE_DEFAULT)
    )


def should_file_entity_merge(
    decision: Decision,
    left: Candidate | None,
    left_claim_count: int,
    cfg,
) -> FilingVerdict:
    """Decide whether a ``mint_provisional_review`` pair files its ``entity_merge`` item.

    Pure — no connection, no I/O, never raises on a malformed score. Called from ONE site in
    each producer (``resolve._plan_from_decision``, ``relate._build_resolution``), so there is
    no third outcome and the exact-count invariant holds structurally.

    FILES iff ANY of:

    1. **carve-in** — ``decision.homonym_divert`` is True. NAMED INVARIANT
       ``HOMONYM-DIVERT-ALWAYS-FILES``: ``entity_dedup.existing_divert_mint`` resolves a homonym
       re-encounter ONLY through an OPEN ``entity_merge`` review item, so suppressing the item
       removes the dedup anchor and resurrects the 3-4-copy provisional runaway (OI-110 C3).
       Covers the OI-17 guard path AND the OI-151 ``llm_accept_veto`` arm, which also sets
       ``homonym_divert=True``. This clause is checked FIRST and ignores every threshold.
    2. **score** — ``left.score >= resolution.entity_merge_filing_floor``. A non-finite or
       absent score fails this clause and never raises.
    3. **corroboration** — ``left.via`` in ``resolution.entity_merge_filing_corroborated_vias``.
    4. **impact** — ``left_claim_count >= resolution.entity_merge_filing_impact_floor``.

    Flag OFF (the shipped default) → files unconditionally with reason ``flag_off``, so callers
    need no flag logic of their own.

    A missing ``left`` is unassessable and files FAIL-SAFE (invariant 4, split over merge).

    NOT a clause: the commit-phase embedding-collapse promotion (MJ-1). Collapse is only knowable
    after the mint probe runs, so it is an ORDERING rule applied by each producer's commit path,
    not something this function can see.
    """
    floor = float(cfg_value(cfg, "resolution.entity_merge_filing_floor", FILING_FLOOR_DEFAULT))
    impact_floor = int(
        cfg_value(cfg, "resolution.entity_merge_filing_impact_floor", FILING_IMPACT_FLOOR_DEFAULT)
    )
    vias = [
        str(v)
        for v in cfg_value(
            cfg,
            "resolution.entity_merge_filing_corroborated_vias",
            list(CORROBORATED_VIAS_DEFAULT),
        )
    ]

    score = _finite_or_none(left.score) if left is not None else None
    via = left.via if left is not None else None
    divert = bool(getattr(decision, "homonym_divert", False))

    predicate: dict = {
        "version": FILING_PREDICATE_VERSION,
        "floor": floor,
        "impact_floor": impact_floor,
        "corroborated_vias": vias,
        "score": score,
        "via": via,
        "left_claim_count": int(left_claim_count),
        "homonym_divert": divert,
        "decision_path": getattr(decision, "path", "") or "",
    }

    if not _flag_on(cfg):
        return FilingVerdict(file=True, reasons=("flag_off",), predicate=predicate)

    if divert:
        # HOMONYM-DIVERT-ALWAYS-FILES — deliberately BEFORE and independent of every threshold,
        # so no future retune can quietly remove the divert-dedup anchor (MF-3).
        return FilingVerdict(file=True, reasons=("homonym_divert",), predicate=predicate)

    if left is None:
        return FilingVerdict(file=True, reasons=("no_candidate",), predicate=predicate)

    reasons: list[str] = []
    if score is not None and score >= floor:
        reasons.append("score")
    if via in vias:
        reasons.append("corroborated_via")
    if int(left_claim_count) >= impact_floor:
        reasons.append("impact")

    return FilingVerdict(file=bool(reasons), reasons=tuple(reasons), predicate=predicate)


# ---------------------------------------------------------------------------
# the ledger write — ONE INSERT, called by BOTH producers (entity_dedup precedent)
# ---------------------------------------------------------------------------

_INSERT_UNFILED_SQL = text(
    "INSERT INTO km.entity_merge_unfiled "
    "  (producer, decision_path, surface, language, left_entity_id, right_entity_id, "
    "   doc_id, chunk_id, impact, predicate, ref, resolver_version) "
    "VALUES (:producer, :decision_path, :surface, :language, "
    "        CAST(:left_entity_id AS uuid), CAST(:right_entity_id AS uuid), "
    "        CAST(:doc_id AS uuid), CAST(:chunk_id AS uuid), :impact, "
    "        CAST(:predicate AS jsonb), CAST(:ref AS jsonb), :resolver_version)"
)


def unfiled_record(
    *,
    producer: str,
    ref: dict,
    impact: float,
    predicate: dict,
    decision_path: str,
) -> dict:
    """Build the ledger record from the would-have-been review-item ref.

    Every scalar column is derived FROM ``ref`` (which ``build_entity_merge_ref`` already
    ``_finite``-sanitized, OI-159) rather than re-derived from the candidate, so the row and
    the ref it stores can never disagree.
    """
    return {
        "producer": producer,
        "decision_path": decision_path or (ref.get("decision_path") or ""),
        "ref": ref,
        "impact": float(impact or 0.0),
        "predicate": predicate,
    }


def insert_unfiled_pair(conn, record: dict) -> None:
    """Write ONE unfiled-pair row, on the CALLER'S connection — i.e. inside the stage's single
    transaction (the orchestrator's core guarantee). A failure here rolls the WHOLE stage back,
    which is exactly what the plan §5 exact-count invariant relies on: there is no state in
    which the mint landed and its ledger row did not.

    SQL lives here, not in the producers, so resolve and relate cannot fork (the
    ``entity_dedup`` precedent).
    """
    ref = record["ref"]
    conn.execute(
        _INSERT_UNFILED_SQL,
        {
            "producer": record["producer"],
            "decision_path": record["decision_path"],
            "surface": ref.get("surface") or "",
            "language": ref.get("language") or "",
            "left_entity_id": ref.get("left_entity_id"),
            "right_entity_id": ref.get("right_entity_id"),
            "doc_id": ref.get("doc_id"),
            "chunk_id": ref.get("chunk_id"),
            "impact": float(record.get("impact") or 0.0),
            "predicate": json.dumps(record["predicate"], allow_nan=False),
            "ref": json.dumps(ref, allow_nan=False),
            "resolver_version": ref.get("resolver_version") or "",
        },
    )


# ---------------------------------------------------------------------------
# §6 the erosion instrument — the DRAW side (Package 3). The weekly TIMER is Package 4's.
# ---------------------------------------------------------------------------
#
# D10 bounds erosion at ≤1% of entities/quarter. The dropped band is 100% ANN-only, below the
# floor, below the impact floor — and twin_sweep is structurally blind to it — so without an
# instrument the floor is unfalsifiable (MF-4). The instrument is a standing weekly random
# sample of unfiled rows routed through the NORMAL review API: n=12/week ⇒ n≈150/quarter.
#
# PRE-REGISTERED TRIP-WIRE (owner may retune BEFORE the flip, never after):
#   * ≥2 confirmed true merges in a rolling quarter → owner escalation, sampling doubles to
#     n=24/wk for the next quarter (false alarm 8% at p=0.3%).
#   * ≥4 confirmed true merges in a rolling quarter → AUTOMATIC revert to file-everything
#     (`entity_merge_file_on_evidence=false` + restart) with owner notification
#     (false alarm 0.1% at p=0.3%).
# HONESTY CLAUSE: at exactly the D10 bound the single-quarter detection probability of the
# escalation rule is ~47%; pooled over two quarters (n≈300) it is ~80%. The instrument detects
# GROSS erosion promptly and bound-level erosion within ~2 quarters. That is the accepted
# resolution of MF-4, not a claim of single-quarter power at the bound.

_DRAW_SQL_HEAD = (
    "SELECT unfiled_id, created_at, producer, decision_path, surface, language, "
    "       left_entity_id, right_entity_id, doc_id, chunk_id, impact, predicate, ref "
    "  FROM km.entity_merge_unfiled "
    " WHERE sampled_at IS NULL "
    # OI-547 (session 118): a row the cross-language coalesce SUPERSEDED — a sibling's FILED item
    # already names the same (right, left) pair — is never drawn, or the sampler would file a
    # duplicate open item for a pair already on the queue. It stays in the ledger as its own
    # decision's record (the exact-count invariant counts it).
    "   AND ref->>'superseded_by_filed' IS NULL "
    # OI-1276: nor a pair with a retired side (nothing left to decide; the row stays in the ledger, unsampled)
    "   AND NOT EXISTS (SELECT 1 FROM km.entities e "
    f"                   WHERE e.entity_id IN (left_entity_id, right_entity_id) AND {retired_predicate('e')}) "
)
_DRAW_SQL_TAIL = " ORDER BY md5(unfiled_id::text || :seed) LIMIT :n"

_MARK_SAMPLED_SQL = text(
    "UPDATE km.entity_merge_unfiled "
    "   SET sampled_at = now(), sample_batch = :batch "
    " WHERE unfiled_id = ANY(CAST(:ids AS uuid[])) AND sampled_at IS NULL"
)


def draw_unfiled_sample(conn, *, n: int, since: datetime | None, seed: str) -> list[Any]:
    """Draw ``n`` never-sampled ledger rows, uniformly at random, deterministically given ``seed``.

    ``since`` bounds the draw to a trailing window (the weekly cadence); pass ``None`` to draw
    over the whole unsampled backlog — which is what the FIRST draw does, since the ledger
    accumulates from land time while Package 4's timer is still being built.

    ``ORDER BY md5(unfiled_id || seed)`` is a salted hash shuffle: uniform, replayable, and
    independent of insertion order. ``entity_merge_unfiled_unsampled_idx`` (partial on
    ``sampled_at IS NULL``, keyed on ``created_at``) assists the FILTER and the ``since`` bound;
    it does NOT and cannot assist the md5 ordering, which sorts the filtered set (AM-5(e)).
    """
    sql = _DRAW_SQL_HEAD
    params: dict = {"seed": seed, "n": int(n)}
    if since is not None:
        sql += " AND created_at >= :since "
        params["since"] = since
    return list(conn.execute(text(sql + _DRAW_SQL_TAIL), params).all())


def mark_sampled(conn, unfiled_ids, batch: str) -> int:
    """Stamp ``sampled_at``/``sample_batch`` — the WITHOUT-REPLACEMENT guarantee.

    ``AND sampled_at IS NULL`` makes it idempotent and makes a concurrent second draw unable to
    re-stamp (and therefore re-claim) a row. Returns the number of rows actually claimed. Call
    it in the SAME transaction as the review-item INSERT, or a crash between the two would file
    an item the ledger still shows as never drawn (or vice versa).
    """
    ids = [str(u) for u in unfiled_ids]
    if not ids:
        return 0
    return conn.execute(_MARK_SAMPLED_SQL, {"ids": ids, "batch": batch}).rowcount


def build_unfiled_sample_ref(row) -> dict:
    """Turn a drawn ledger row into a valid ``entity_merge`` review-item ref.

    The stored ref is reused verbatim (it IS a byte-faithful ``build_entity_merge_ref`` output),
    with three fields overlaid so the item is honest about where it came from:

    * ``producer`` = ``'unfiled_sampler'`` — a DIFFERENT producer from resolve/relate, which is
      what keeps sampled items out of the plan §5 exact-count invariant;
    * ``origin_producer`` — the stage that originally dropped the pair, preserved;
    * ``unfiled_id`` + ``filing_predicate`` — so a reviewer (and the D10 tally) can see the
      verdict and thresholds that suppressed it in the first place.

    NOTE (AM-5(d)): once such an item is filed, the pair IS thereafter suppressed by the normal
    twin_sweep/divert item dedupes — expected, and the reason the "ledger rows burn no slots"
    claim is scoped to UNSAMPLED rows.
    """
    ref = dict(row.ref or {})
    ref["origin_producer"] = ref.get("producer")
    ref["producer"] = SAMPLER_PRODUCER
    ref["source"] = SAMPLER_PRODUCER
    ref["unfiled_id"] = str(row.unfiled_id)
    ref["filing_predicate"] = row.predicate
    return ref


def sample_review_item(row) -> dict:
    """The full review-item dict for a drawn row — ``{"kind", "ref", "impact"}``.

    Impact is carried across from the ledger row so a sampled item ranks in the queue
    (``ORDER BY impact DESC``) on the same scale as everything else.
    """
    return {
        "kind": "entity_merge",
        "ref": build_unfiled_sample_ref(row),
        "impact": float(row.impact or 0.0),
    }


__all__ = [
    "CORROBORATED_VIAS_DEFAULT",
    "FILE_ON_EVIDENCE_DEFAULT",
    "FILING_FLOOR_DEFAULT",
    "FILING_IMPACT_FLOOR_DEFAULT",
    "FILING_PREDICATE_VERSION",
    "SAMPLER_PRODUCER",
    "FilingVerdict",
    "build_unfiled_sample_ref",
    "draw_unfiled_sample",
    "insert_unfiled_pair",
    "mark_sampled",
    "sample_review_item",
    "should_file_entity_merge",
    "unfiled_record",
]
