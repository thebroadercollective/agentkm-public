"""Part A saturation store — km-eval extraction gates + citation_fail_rate stratum rollup.

Task 8 of ``docs/plans/2026-07-19-part-a-saturation-store-impl.md``. This is a
BUILD-THE-MECHANISM module: every threshold it consumes is **PROVISIONAL** (the
mechanism's default, not a measurement) and is re-derived on CLEAN canon at gate-e
(plan §10 / Task 9 joint lock). Nothing here calibrates on the current dirty-canon DB —
a dirty-canon number would bake the very misread these gates exist to catch into the gate.

Five gates + one rollup (handoff §3 Traps 2 & 3):

  (a) :func:`recall_at_saturation_gate`  — converged recall must be >= ``recall_saturation_min``
      * a batch-1 (phase-0 pass) reference. Saturation must not LOSE recall vs one pass.
  (b) :func:`assertion_set_stability_gate` — two saturation runs' converged assertion sets must
      agree with Jaccard >= ``tau_stability``.
  (c) :func:`audit_precision_by_vote` — the singleton precision audit EXTENDED to also sample
      CORROBORATED (k>=2) claims per weak stratum (RU first). Votes measure agreement, not truth:
      a systematic self-agreeing misread hides in the k>=2 bucket (Trap 2).
  (d) :func:`saturation_health` — fraction of docs hitting ``passes_max`` unsaturated
      (``stop_reason='passes_max_unsaturated'``); alert above
      ``saturation_health_max_unsaturated_frac`` (OI-29 discoverability).
  value-F1 :func:`value_f1_gates` — per (source_type x language) stratum vs GOLD, NOT vs the
      current baseline (Trap 2: the baseline may already contain the misread, so a
      baseline comparison is blind to it).
  :func:`citation_fail_rate_rollup` — per (source_type x language) rollup of
      ``extraction_passes.citation_fail_rate``, scoped to the run(s) each doc's
      ``chunk_extractions.group_meta`` currently records (so stale earlier full-re-extract runs'
      rows do not pollute the alert), cross-checked against a KNOWN-CLEAN anchor stratum so a
      UNIFORM depression (every stratum artificially low) is still detectable (Trap 3).

F6 (honest scoping): "LATEST run" is shorthand — the scope is "all run_ids currently LIVE in a
doc's ``chunk_extractions.group_meta``". A partial ``only_chunks`` re-extract rewrites only some
chunks' ``group_meta``, so a doc can carry >1 live run_id and BLEND runs in the rollup. This
errs toward ALERTING (more passes averaged in, none of them stale-and-superseded for the chunks
they own) — the safe direction. Full re-extract rewrites every chunk to one run_id, the common
case. (F6-cleanup — sweeping stale ``chunk_extractions`` rows for now-ineligible chunks on full
re-extract — is filed as an OI, not fixed here.)
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text

from km.claims.identity import recompute_value
from km.evalx.adapters import ExtractionPrediction
from km.evalx.goldset import ExtractionPassage, GoldClaim
from km.evalx.report import GateResult, GateSkip
from km.evalx.scoring.extraction import _norm  # the single canonical surface norm()

__all__ = [
    "PROVISIONAL_VALUE_F1_MIN",
    "GateSkip",
    "RollupRow",
    "HealthResult",
    "VoteBucketAudit",
    "recall_at_saturation_gate",
    "assertion_set_stability_gate",
    "value_f1_by_stratum",
    "value_f1_gates",
    "audit_precision_by_vote",
    "saturation_health",
    "citation_fail_rate_rollup",
    "saturation_value_gates",
    "saturation_db_gates",
    "collect_extraction_saturation_gates",
]


#: Re-exported: ``GateSkip`` moved to :mod:`km.evalx.report` with OI-341 R3 (every suite
#: report now carries a ``skips`` list, so the model has to live beside ``SuiteReport``).
#: Importers of ``km.evalx.saturation.GateSkip`` are unchanged.
__all_gate_skip__ = GateSkip


#: PROVISIONAL value-F1 floor (Trap 2). Mirrors the existing [gates] ``extraction_f1_min``
#: semantics (an F1 floor on extraction strata) but scored on the VALUE dimension vs gold.
#: Re-derived on clean canon; callers may override from the [gates] table.
PROVISIONAL_VALUE_F1_MIN = 0.75

_EMPTY_PREDICTION = ExtractionPrediction(entities=[], relations=[], claims=[])


# ---------------------------------------------------------------------------
# value agreement (deterministic; reuses the E1 recompute for quantity/date)
# ---------------------------------------------------------------------------


def _norm_value_norm(v: dict | str | None) -> str:
    """Canonical string form of a ``value_norm`` (dict|str|None) for equality."""
    if v is None:
        return ""
    if isinstance(v, dict):
        return "|".join(f"{k}={v[k]}" for k in sorted(v))
    return str(v).strip().casefold()


def _value_agrees(g: GoldClaim, p: GoldClaim) -> bool:
    """True iff two claims assert the SAME value.

    Tier order (first tier that applies decides):

    1. **recompute** — quantity/date go through :func:`km.claims.identity.recompute_value`
       (the pass-stable E1 key part — RU-aware numeric parse for quantity, ISO for date), so a
       jittered ``value_norm`` never masks a genuine value disagreement.
    2. **raw-equality short-circuit (OI-98)** — for every other type, byte-identical (stripped,
       NON-EMPTY) ``value_raw`` asserts the SAME value regardless of ``value_norm`` shape jitter.
       The ``raw_g and …`` guard keeps this from vacuously collapsing two whitespace-only /
       empty raws into agreement — those fall through to the tiers below.
    3. **value_norm equality** — compares the model's English/SI-normalized ``value_norm`` (so
       RU "да" still agrees with EN "true") when BOTH norms are present.
    4. **casefolded ``value_raw`` fallback** — when a norm is absent."""
    rv_g = recompute_value(g.value_type, g.value_raw)
    rv_p = recompute_value(p.value_type, p.value_raw)
    if rv_g is not None or rv_p is not None:
        return rv_g == rv_p
    # OI-98: byte-identical value_raw asserts the SAME value regardless of value_norm
    # shape jitter (dict-vs-str, translit "ГОСТ R" vs "GOST R", trailing-dot) — a norm
    # artifact must never read as a genuine value disagreement. Strict (stripped) equality,
    # non-empty, so it cannot collapse two empty values. This runs only after
    # _align_by_entity_attr has already matched entity+attribute, so identical raw text
    # under the same entity+attribute is the same value.
    raw_g = (g.value_raw or "").strip()
    raw_p = (p.value_raw or "").strip()
    if raw_g and raw_g == raw_p:
        return True
    if g.value_norm is not None and p.value_norm is not None:
        return _norm_value_norm(g.value_norm) == _norm_value_norm(p.value_norm)
    return (g.value_raw or "").strip().casefold() == (p.value_raw or "").strip().casefold()


def _align_by_entity_attr(
    gold: list[GoldClaim], preds: list[GoldClaim]
) -> list[tuple[GoldClaim, GoldClaim, bool]]:
    """Align gold->pred on (entity, attribute, span-overlap) — DELIBERATELY IGNORING value.

    This isolates the VALUE dimension (Trap 2): a claim that names the right entity+attribute
    but reads the WRONG value still ALIGNS here, so it lands as a NON-value-hit and correctly
    penalises value-F1 — unlike the suite scorer's ``_claim_key`` (which folds value into the
    match key, so a misread simply fails to align and is invisible to a value-specific gate).
    Returns ``(gold, pred, value_hit)`` triples for the aligned pairs; deterministic
    (longest overlap, then lowest pred start/end/index), permutation-invariant."""
    pairs: list[tuple[GoldClaim, GoldClaim, bool]] = []
    used: set[int] = set()
    order = sorted(range(len(gold)), key=lambda i: (gold[i].span.char_start, i))
    for gi in order:
        g = gold[gi]
        gk = (_norm(g.entity_surface), _norm(g.attribute_surface))
        best: tuple[int, int, int, int] | None = None
        for pi, p in enumerate(preds):
            if pi in used:
                continue
            if (_norm(p.entity_surface), _norm(p.attribute_surface)) != gk:
                continue
            overlap = min(g.span.char_end, p.span.char_end) - max(
                g.span.char_start, p.span.char_start
            )
            if overlap <= 0:
                continue
            candidate = (-overlap, p.span.char_start, p.span.char_end, pi)
            if best is None or candidate < best:
                best = candidate
        if best is not None:
            used.add(best[3])
            p = preds[best[3]]
            pairs.append((g, p, _value_agrees(g, p)))
    return pairs


# ---------------------------------------------------------------------------
# (a) recall@saturation  &  (b) assertion-set stability  — pure gates
# ---------------------------------------------------------------------------


def recall_at_saturation_gate(
    saturated_recall: float, batch1_recall: float, ext: dict, *, stratum: dict | None = None
) -> GateResult:
    """Gate (a): converged recall must be >= ``recall_saturation_min`` * the batch-1 reference.

    The batch-1 reference (``batch1_recall``) is the phase-0 pass — available after Task-3 F2a,
    which pins the first executed pass to permutation phase 0 (single-pass batch composition).
    A run that saturates below the single-pass recall floor is a regression (saturation is only
    supposed to ADD recall). ``recall_saturation_min`` is PROVISIONAL.

    F7: a non-positive ``batch1_recall`` is NOT a free pass. ``0 >= 0.98 * 0`` would vacuously
    PASS, so a run with no measurable batch-1 reference (an empty/failed reference stratum) would
    green a gate on no evidence. Treat a ``<= 0`` reference as a NON-vacuous FAIL — there is
    nothing to gate against, so the gate cannot be satisfied."""
    frac = float(ext["recall_saturation_min"])
    reference = frac * float(batch1_recall)
    measured = float(saturated_recall)
    # F7: no positive reference -> cannot vacuously pass. FAIL (no-reference), never green-by-zero.
    passing = (float(batch1_recall) > 0.0) and (measured >= reference)
    return GateResult(
        gate="recall_saturation_min",
        metric="recall_at_saturation",
        threshold=reference,
        measured=measured,
        passing=passing,
        stratum=stratum,
    )


def assertion_set_stability_gate(
    run_a_keys: set, run_b_keys: set, ext: dict, *, stratum: dict | None = None
) -> GateResult:
    """Gate (b): two saturation runs' converged assertion sets agree with Jaccard >=
    ``tau_stability`` (PROVISIONAL). ``run_*_keys`` are assertion keys (e.g. cluster_id.hex or
    text_assertion_key). Empty-vs-empty is a vacuous 1.0 (nothing to disagree on)."""
    a, b = set(run_a_keys), set(run_b_keys)
    union = a | b
    jaccard = 1.0 if not union else len(a & b) / len(union)
    tau = float(ext["tau_stability"])
    return GateResult(
        gate="tau_stability",
        metric="assertion_set_jaccard",
        threshold=tau,
        measured=jaccard,
        passing=jaccard >= tau,
        stratum=stratum,
    )


# ---------------------------------------------------------------------------
# value-F1 per stratum vs GOLD (Trap 2)
# ---------------------------------------------------------------------------


def _value_prf(hits: int, n_pred: int, n_gold: int) -> tuple[float, float, float]:
    if n_pred == 0 and n_gold == 0:
        return 1.0, 1.0, 1.0
    precision = hits / n_pred if n_pred else 0.0
    recall = hits / n_gold if n_gold else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return precision, recall, f1


def value_f1_by_stratum(
    gold: list[ExtractionPassage], preds: dict[str, ExtractionPrediction]
) -> dict[tuple[str, str], dict[str, float]]:
    """Per (source_type, language): value-precision/recall/F1 of predictions vs GOLD.

    A predicted claim is a value-hit iff it aligns to a gold claim on entity+attribute+span
    AND :func:`_value_agrees`. Because alignment ignores value, a corroborated systematic
    misread aligns but is NOT a hit, so its stratum's value-F1 drops — the Trap-2 signal a
    baseline comparison would miss. Strata with zero gold claims omit ``value_f1`` (vacuous)."""
    tallies: dict[tuple[str, str], dict[str, int]] = {}
    for passage in gold:
        pred = preds.get(passage.id, _EMPTY_PREDICTION)
        triples = _align_by_entity_attr(passage.claims, pred.claims)
        key = (passage.source_type, passage.language)
        t = tallies.setdefault(key, {"hits": 0, "n_gold": 0, "n_pred": 0})
        t["hits"] += sum(1 for _g, _p, hit in triples if hit)
        t["n_gold"] += len(passage.claims)
        t["n_pred"] += len(pred.claims)
    out: dict[tuple[str, str], dict[str, float]] = {}
    for key, t in tallies.items():
        p, r, f1 = _value_prf(t["hits"], t["n_pred"], t["n_gold"])
        metrics = {"value_precision": p, "value_recall": r}
        # OI (F9): a stratum with zero gold OMITS value_f1 so value_f1_gates skips it — a
        # no-gold stratum must not stamp a passing gate. But "skipped for lack of gold" must not
        # read as "passing" at the suite level either; the gate-e suite-wiring OI tracks that.
        if t["n_gold"] > 0:  # omit the vacuous 0/0 -> 1.0 that would stamp a passing gate
            metrics["value_f1"] = f1
        out[key] = metrics
    return out


#: Strata order for gating: RU FIRST (invariant 5 — weak strata gated first).
def _ru_first(key: tuple[str, str]) -> tuple[int, str, str]:
    source_type, language = key
    return (0 if language == "ru" else 1, source_type, language)


def value_f1_gates(
    gold: list[ExtractionPassage],
    preds: dict[str, ExtractionPrediction],
    ext: dict,
    *,
    value_f1_min: float | None = None,
) -> list[GateResult]:
    """Per-stratum value-F1-vs-gold gates (RU first). ``value_f1_min`` defaults to
    :data:`PROVISIONAL_VALUE_F1_MIN` (mirrors [gates] ``extraction_f1_min``); callers may
    pass the live [gates] value. Strata with no gold claims are skipped (no ``value_f1``)."""
    # OI-87 (closed): these gates are now wired into `km-eval run --suite extraction` via
    # runner._extraction_saturation_gates -> collect_extraction_saturation_gates -> value_f1_gates,
    # with `value_f1_min` resolved from km.toml [extraction] (not the module constant). The
    # constant is only the fallback when a caller passes value_f1_min=None (e.g. a unit fixture).
    threshold = float(PROVISIONAL_VALUE_F1_MIN if value_f1_min is None else value_f1_min)
    scored = value_f1_by_stratum(gold, preds)
    results: list[GateResult] = []
    for key in sorted(scored, key=_ru_first):
        metrics = scored[key]
        if "value_f1" not in metrics:
            continue
        source_type, language = key
        measured = float(metrics["value_f1"])
        results.append(
            GateResult(
                gate="value_f1_min",
                metric="value_f1",
                threshold=threshold,
                measured=measured,
                passing=measured >= threshold,
                stratum={"source_type": source_type, "language": language},
            )
        )
    return results


# ---------------------------------------------------------------------------
# (c) singleton + corroborated (k>=2) precision audit  (Trap 2)
# ---------------------------------------------------------------------------


@dataclass
class VoteBucketAudit:
    """Value-precision of a stratum's predicted claims partitioned by vote count.

    ``corroborated_precision`` (k>=2) is the Trap-2 signal: a systematic self-agreeing misread
    lands in the corroborated bucket with HIGH votes but LOW precision-vs-gold. Precision is
    ``value-hits / claims-in-bucket``; ``None`` when the bucket is empty."""

    stratum: dict[str, str]
    singleton_precision: float | None
    corroborated_precision: float | None
    n_singleton: int
    n_corroborated: int


def audit_precision_by_vote(
    gold: list[ExtractionPassage],
    preds: dict[str, ExtractionPrediction],
    votes: dict[str, list[int]],
    ext: dict,
    *,
    corroborated_floor: float | None = None,
) -> tuple[list[VoteBucketAudit], list[GateResult]]:
    """Extend the singleton audit to also sample CORROBORATED (k>=2) claims per stratum (RU
    first). ``votes[passage_id]`` is a per-pred-claim vote-count list parallel to
    ``preds[passage_id].claims`` (from ``claim_sightings`` / ``sighting_passes`` in a live run;
    supplied directly in tests). It is REQUIRED 1:1 for every passage that has predictions — a
    missing or length-mismatched list RAISES (F8), never silently assumes k=1. A predicted claim
    is a value-hit iff it aligns to gold on entity+attribute+span AND the value agrees.

    Returns ``(audits, gates)``: a per-stratum :class:`VoteBucketAudit`, and a per-stratum gate
    that the k>=2 bucket's precision-vs-gold meets ``corroborated_floor`` (PROVISIONAL, defaults
    to :data:`PROVISIONAL_VALUE_F1_MIN`) — because votes measure AGREEMENT, not TRUTH."""
    floor = float(PROVISIONAL_VALUE_F1_MIN if corroborated_floor is None else corroborated_floor)
    # value-hit membership by (passage_id, pred_index)
    hit_pred_idx: dict[str, set[int]] = {}
    for passage in gold:
        pred = preds.get(passage.id, _EMPTY_PREDICTION)
        idx_of = {id(p): i for i, p in enumerate(pred.claims)}
        triples = _align_by_entity_attr(passage.claims, pred.claims)
        hit_pred_idx[passage.id] = {idx_of[id(p)] for _g, p, hit in triples if hit}

    @dataclass
    class _Bucket:
        hits: int = 0
        total: int = 0

    strata: dict[tuple[str, str], tuple[_Bucket, _Bucket]] = {}
    for passage in gold:
        pred = preds.get(passage.id, _EMPTY_PREDICTION)
        key = (passage.source_type, passage.language)
        single, corr = strata.setdefault(key, (_Bucket(), _Bucket()))
        hits = hit_pred_idx.get(passage.id, set())
        if not pred.claims:
            continue  # a passage with no predictions needs no votes
        # F8: votes are load-bearing (they route claims into the k=1 vs k>=2 buckets). A missing
        # or length-mismatched votes list is a HARNESS ERROR, not "assume k=1" (which would demote
        # every claim to singleton, mask the corroborated bucket, and emit no gate — a silent
        # green). Fail loud.
        if passage.id not in votes:
            raise ValueError(f"audit_precision_by_vote: no votes for passage {passage.id!r}")
        vlist = votes[passage.id]
        if len(vlist) != len(pred.claims):
            raise ValueError(
                f"audit_precision_by_vote: votes[{passage.id!r}] has {len(vlist)} entries but "
                f"{len(pred.claims)} predicted claims — must be 1:1"
            )
        for i, _p in enumerate(pred.claims):
            bucket = corr if vlist[i] >= 2 else single
            bucket.total += 1
            if i in hits:
                bucket.hits += 1

    audits: list[VoteBucketAudit] = []
    gates: list[GateResult] = []
    for key in sorted(strata, key=_ru_first):
        single, corr = strata[key]
        source_type, language = key
        stratum = {"source_type": source_type, "language": language}
        s_prec = (single.hits / single.total) if single.total else None
        c_prec = (corr.hits / corr.total) if corr.total else None
        audits.append(
            VoteBucketAudit(
                stratum=stratum,
                singleton_precision=s_prec,
                corroborated_precision=c_prec,
                n_singleton=single.total,
                n_corroborated=corr.total,
            )
        )
        if c_prec is not None:  # only gate a stratum that actually has corroborated claims
            gates.append(
                GateResult(
                    gate="corroborated_precision_min",
                    metric="corroborated_precision",
                    threshold=floor,
                    measured=c_prec,
                    passing=c_prec >= floor,
                    stratum=stratum,
                )
            )
    return audits, gates


# ---------------------------------------------------------------------------
# (d) saturation health  &  citation_fail_rate rollup  — DB (latest-run scoped)
# ---------------------------------------------------------------------------

#: The live run per doc = the run_id its chunk_extractions currently carry (Task-3 group_meta).
#: Scoping every extraction_passes read through this excludes stale earlier runs' rows (the
#: Task-3-review must-fix: a re-extracted doc has extraction_passes rows for BOTH runs, and only
#: the run that produced the LIVE claim set may drive the alert).
_LATEST_RUN_CTE = (
    "WITH latest_run AS ("
    "  SELECT DISTINCT doc_id, (group_meta->>'run_id')::uuid AS run_id"
    "  FROM km.chunk_extractions"
    "  WHERE group_meta ? 'run_id' AND NULLIF(group_meta->>'run_id','') IS NOT NULL"
    ")"
)


@dataclass
class HealthResult:
    """Gate (d): saturation health = fraction of docs whose live run terminated on EITHER
    non-convergence alert reason (``passes_max_unsaturated`` or ``invalid_pass_retry_exhausted``).
    ``n_invalid_storm`` breaks out the truncation-storm subset for the emitters."""

    n_docs: int
    n_unsaturated: int
    n_invalid_storm: int
    unsaturated_frac: float
    gate: GateResult


#: The two TERMINAL non-convergence stop reasons the extract loop writes (extract.py
#: _SATURATION_ALERT_REASONS). F5: an all-invalid (truncation-storm) run stops
#: ``invalid_pass_retry_exhausted`` and its passes are ALL invalid_pass — so it contributes ZERO
#: rows to the citation rollup (which excludes invalid passes) and would otherwise vanish from
#: every surface. Health MUST count it, not just ``passes_max_unsaturated``.
_ALERT_STOP_REASONS = ("passes_max_unsaturated", "invalid_pass_retry_exhausted")


def saturation_health(conn, ext: dict) -> HealthResult:
    """Fraction of docs whose live run terminated on a non-convergence alert reason (OI-29).

    Alerts when the fraction exceeds ``saturation_health_max_unsaturated_frac`` (PROVISIONAL) —
    a high rate means N is too small, the model never converges, or a stratum is truncation-
    storming (F5). Run-scoped via ``group_meta`` so a doc that later re-extracted and DID
    converge does not keep alerting on its stale run."""
    sql = text(
        _LATEST_RUN_CTE + " "
        "SELECT"
        "  count(*) FILTER (WHERE unsaturated) AS n_unsat,"
        "  count(*) FILTER (WHERE invalid_storm) AS n_invalid_storm,"
        "  count(*) AS n_docs"
        " FROM ("
        "   SELECT ep.doc_id,"
        "          bool_or(ep.stop_reason = ANY(:reasons)) AS unsaturated,"
        "          bool_or(ep.stop_reason = 'invalid_pass_retry_exhausted') AS invalid_storm"
        "   FROM km.extraction_passes ep"
        "   JOIN latest_run lr ON lr.doc_id = ep.doc_id AND lr.run_id = ep.run_id"
        "   GROUP BY ep.doc_id"
        " ) per_doc"
    )
    row = conn.execute(sql, {"reasons": list(_ALERT_STOP_REASONS)}).mappings().one()
    n_docs = int(row["n_docs"] or 0)
    n_unsat = int(row["n_unsat"] or 0)
    n_storm = int(row["n_invalid_storm"] or 0)
    frac = (n_unsat / n_docs) if n_docs else 0.0
    max_frac = float(ext["saturation_health_max_unsaturated_frac"])
    return HealthResult(
        n_docs=n_docs,
        n_unsaturated=n_unsat,
        n_invalid_storm=n_storm,
        unsaturated_frac=frac,
        gate=GateResult(
            gate="saturation_health_max_unsaturated_frac",
            metric="unsaturated_frac",
            threshold=max_frac,
            measured=frac,
            passing=frac <= max_frac,
            stratum=None,
        ),
    )


@dataclass
class RollupRow:
    """One (source_type x language) citation_fail_rate rollup row (latest-run scoped)."""

    source_type: str
    language: str
    mean_cfr: float
    n_passes: int
    n_docs: int
    is_anchor: bool = False
    flagged: bool = False
    flag_reason: str | None = None
    #: OI-603 lane L2 (PLAN-r5 Q10, rule stamp only): the distinct documents.meta.extract_grounding
    #: rules of the stratum's documents ("doc_grounding.v1" / "doc_grounding.v2"); a stratum whose
    #: rates mix the two quantities is visible as such. Nothing reads it to flag or gate.
    rules: tuple[str, ...] = ()


def _parse_anchor(ext: dict) -> tuple[str, str] | None:
    """Parse the ``"source_type/language"`` anchor. Returns ``None`` for a MALFORMED anchor (no
    ``/``, or an empty half) — F1: ``"standarden"`` must NOT be accepted silently (it would never
    match any stratum → anchor forever "present-but-absent" → every stratum silently unflagged)."""
    raw = str(ext.get("citation_rollup_anchor", "")).strip()
    if "/" not in raw:
        return None
    st, _, lang = raw.partition("/")
    st, lang = st.strip(), lang.strip()
    if not st or not lang:
        return None
    return st, lang


def citation_fail_rate_rollup(conn, ext: dict) -> list[RollupRow]:
    """Per (source_type x language) mean ``citation_fail_rate`` over each doc's LATEST run's
    VALID passes, cross-checked against a known-clean anchor stratum (Trap 3).

    Latest-run scoping (Task-3 review must-fix): join ``extraction_passes`` to the run_id each
    doc's ``chunk_extractions.group_meta`` currently records, so stale earlier runs' rows never
    pollute the alert. ``invalid_pass`` rows are excluded — an invalid pass's cfr is not a
    grounding-fidelity signal.

    Flagging (all PROVISIONAL, re-derived on clean canon):
      * ``anchor_missing`` (F1): the configured anchor is malformed or absent from the rollup —
        no clean reference exists, so EVERY stratum is flagged (blind != clean).
      * ``above_clean_anchor``: ``mean_cfr`` exceeds the anchor's ``mean_cfr`` by more than
        ``citation_rollup_alert_margin`` — a stratum reading worse than known-clean gold.
      * ``uniform_depression``: if ``citation_rollup_anchor_expected`` is set (> 0) and the
        anchor's OWN measured mean deviates from it by more than the margin, EVERY stratum is
        flagged — the whole run's cfr is artificially low/high, which a stratum-vs-stratum
        comparison alone (all equal) could never reveal."""
    sql = text(
        _LATEST_RUN_CTE + " "
        "SELECT d.source_type::text AS source_type, d.language AS language,"
        "       avg(ep.citation_fail_rate) AS mean_cfr,"
        "       count(*) AS n_passes,"
        "       count(DISTINCT ep.doc_id) AS n_docs,"
        "       array_agg(DISTINCT d.meta->'extract_grounding'->>'rule')"
        "         FILTER (WHERE d.meta->'extract_grounding'->>'rule' IS NOT NULL) AS rules"
        " FROM km.extraction_passes ep"
        " JOIN latest_run lr ON lr.doc_id = ep.doc_id AND lr.run_id = ep.run_id"
        " JOIN km.documents d ON d.doc_id = ep.doc_id"
        " WHERE ep.invalid_pass = false"
        " GROUP BY d.source_type, d.language"
        " ORDER BY d.source_type, d.language"
    )
    anchor = _parse_anchor(ext)
    margin = float(ext["citation_rollup_alert_margin"])
    anchor_expected = float(ext.get("citation_rollup_anchor_expected", 0.0) or 0.0)

    rows: list[RollupRow] = []
    anchor_mean: float | None = None
    for r in conn.execute(sql).mappings().all():
        is_anchor = anchor is not None and (r["source_type"], r["language"]) == anchor
        rr = RollupRow(
            source_type=r["source_type"],
            language=r["language"],
            mean_cfr=float(r["mean_cfr"] or 0.0),
            n_passes=int(r["n_passes"] or 0),
            n_docs=int(r["n_docs"] or 0),
            is_anchor=is_anchor,
            rules=tuple(sorted(r.get("rules") or ())),
        )
        if rr.is_anchor:
            anchor_mean = rr.mean_cfr
        rows.append(rr)

    # F1 (silent-green hole): if the anchor is malformed OR absent from the rollup, there is NO
    # clean reference — so the cross-check cannot run. Do NOT leave every stratum unflagged (that
    # reads GREEN precisely when we are blind); flag EVERY row 'anchor_missing' so the emitters
    # render WARN. The strata may all be fine, but that is unproven, and unproven != clean.
    if anchor is None or anchor_mean is None:
        for rr in rows:
            rr.flagged = True
            rr.flag_reason = "anchor_missing"
        return rows

    # Uniform depression/inflation: the anchor itself deviates from its known-clean expected.
    uniform = anchor_expected > 0.0 and abs(anchor_mean - anchor_expected) > margin
    for rr in rows:
        if uniform:
            rr.flagged = True
            rr.flag_reason = "uniform_depression"
            continue
        if not rr.is_anchor and rr.mean_cfr > anchor_mean + margin:
            rr.flagged = True
            rr.flag_reason = "above_clean_anchor"
    return rows


# ---------------------------------------------------------------------------
# WIRING (OI-87): assemble the gate set the km-eval extraction suite invokes.
#
# This section is glue ONLY — it CALLS the gate functions above (no threshold or gate math is
# defined here) and packages their outputs, plus an EXPLICIT GateSkip for every gate whose input
# source is absent, so the suite runner can surface pass/fail/skipped in the report body. The
# green-by-omission bug OI-87 fixes is a MISSING gate; the invariant here is that every gate is
# accounted for as either a ran GateResult or an explicit GateSkip — never silently dropped.
# ---------------------------------------------------------------------------


def saturation_value_gates(
    gold: list[ExtractionPassage],
    preds: dict[str, ExtractionPrediction],
    ext: dict,
    *,
    value_f1_min: float | None = None,
) -> tuple[list[GateResult], list[GateSkip]]:
    """The gold/prediction-driven part of the extraction saturation gate set (no DB).

    Returns ``(ran, skips)``:

    * ran  — the per-stratum value-F1-vs-gold gates (:func:`value_f1_gates`).
    * skips — one :func:`GateSkip` per stratum that has NO gold claims (OI-89: a no-gold stratum
      is skipped by ``value_f1_gates``, so without this it would vanish from the report and read
      as passing); plus the two gates whose data sources are not wired into the eval path yet:
      recall@saturation (needs a persisted batch-1 reference — gate-e) and the k>=2 corroborated
      vote audit (needs per-claim ``claim_sightings`` votes — not produced by the single-pass
      eval adapter). Both are surfaced as explicit unmeasured skips, never omitted."""
    ran = list(value_f1_gates(gold, preds, ext, value_f1_min=value_f1_min))
    skips: list[GateSkip] = []

    # OI-89: strata present in gold but carrying zero gold claims are skipped by value_f1_gates
    # (nothing to score). Emit an explicit skip for each — RU first (invariant 5), matching the
    # gate ordering — so a no-gold stratum reads SKIPPED, not silently passing.
    scored = value_f1_by_stratum(gold, preds)
    for key in sorted(scored, key=_ru_first):
        if "value_f1" not in scored[key]:
            source_type, language = key
            skips.append(
                GateSkip(
                    gate="value_f1_min",
                    reason="no gold claims in stratum",
                    stratum={"source_type": source_type, "language": language},
                )
            )

    # (a) recall@saturation: no persisted batch-1 (phase-0) reference recall exists in the eval
    # path yet (gate-e wires the reference). Surface it unmeasured rather than omit it.
    skips.append(GateSkip(gate="recall_saturation_min", reason="no batch-1 reference"))
    # (c) corroborated (k>=2) vote audit: the live extraction eval adapter runs a single pass over
    # a pseudo-chunk and persists no claim_sightings, so no per-claim vote counts are available.
    skips.append(GateSkip(gate="corroborated_precision_min", reason="no per-claim vote data"))
    return ran, skips


def saturation_db_gates(conn, ext: dict) -> tuple[list[GateResult], list[GateSkip]]:
    """The live-DB part of the extraction saturation gate set (reads the ``km`` DB via ``conn``).

    Returns ``(ran, skips)``:

    * ran  — gate (d) :func:`saturation_health`, and one gate per :func:`citation_fail_rate_rollup`
      stratum (``passing = not flagged``; the rollup's flag is anchor-relative — the reported
      ``threshold`` is the anchor mean + margin, informational).
    * skips — gate (b) tau_stability, ALWAYS surfaced unmeasured: with < 2 distinct saturation
      runs its reason is "no second run" (the single-run Phase-B DB); with >= 2 runs the reason is
      that converged per-run assertion-set extraction is not wired here (gate-e calibration). An
      empty rollup emits an explicit "no extraction passes" skip. Any DB error surfaces as a skip
      (a failed alerting query must WARN, never silently vanish — the OI-29 / F3 discipline),
      never crashes the eval run."""
    ran: list[GateResult] = []
    skips: list[GateSkip] = []

    # Each gate's query runs in its OWN SAVEPOINT (nested txn). Without this, a failed FIRST query
    # (e.g. a pre-0012 UndefinedTable, or the ::uuid cast on a corrupt group_meta run_id) poisons
    # the SHARED transaction, and every LATER gate then fails with a misleading "current transaction
    # is aborted" — reporting a false skip reason instead of its true one. The savepoint contains a
    # failure to its own gate so later gates read a clean txn and surface their real state. We do
    # NOT conn.rollback(): the injected-conn integration path seeds rows in the same uncommitted txn
    # and a full rollback would destroy that seed (a savepoint rollback only unwinds this gate's
    # read, which wrote nothing).

    # (d) saturation health
    try:
        with conn.begin_nested():
            health = saturation_health(conn, ext)
        ran.append(health.gate)
    except Exception as exc:  # noqa: BLE001 - a failed alert query WARNs (skip), never vanishes
        skips.append(
            GateSkip(
                gate="saturation_health_max_unsaturated_frac", reason=f"db query failed: {exc}"
            )
        )

    # citation_fail_rate rollup -> one gate line per stratum (flagged == failing)
    try:
        with conn.begin_nested():
            rows = citation_fail_rate_rollup(conn, ext)
        if not rows:
            skips.append(GateSkip(gate="citation_fail_rate_rollup", reason="no extraction passes"))
        else:
            margin = float(ext["citation_rollup_alert_margin"])
            anchor_row = next((r for r in rows if r.is_anchor), None)
            # anchor-relative flag: the reference is the anchor mean + margin when an anchor is
            # present; without one the flag_reason is anchor_missing and passing is already False.
            ref = (anchor_row.mean_cfr + margin) if anchor_row is not None else margin
            for r in rows:
                ran.append(
                    GateResult(
                        gate="citation_fail_rate_rollup",
                        metric="mean_citation_fail_rate",
                        threshold=ref,
                        measured=r.mean_cfr,
                        passing=not r.flagged,
                        stratum={"source_type": r.source_type, "language": r.language},
                    )
                )
    except Exception as exc:  # noqa: BLE001 - a failed alert query WARNs (skip), never vanishes
        skips.append(GateSkip(gate="citation_fail_rate_rollup", reason=f"db query failed: {exc}"))

    # (b) tau_stability: needs two independent saturation runs' converged assertion sets.
    try:
        with conn.begin_nested():
            n_runs = (
                conn.execute(
                    text("SELECT count(DISTINCT run_id) FROM km.extraction_passes")
                ).scalar()
                or 0
            )
    except Exception as exc:  # noqa: BLE001 - a failed count WARNs (skip), never vanishes
        skips.append(GateSkip(gate="tau_stability", reason=f"db query failed: {exc}"))
    else:
        if int(n_runs) < 2:
            skips.append(GateSkip(gate="tau_stability", reason="no second run"))
        else:
            skips.append(
                GateSkip(
                    gate="tau_stability",
                    reason="converged assertion-set extraction not wired (gate-e)",
                )
            )
    return ran, skips


def collect_extraction_saturation_gates(
    conn,
    ext: dict,
    gold: list[ExtractionPassage],
    preds: dict[str, ExtractionPrediction],
    *,
    value_f1_min: float | None = None,
) -> tuple[list[GateResult], list[GateSkip]]:
    """Assemble the full extraction saturation gate set: DB-scoped gates (health, citation rollup,
    tau_stability) + gold/prediction-scoped gates (value-F1, plus the unwired-input skips). The
    km-eval extraction suite runner calls this once per live extraction run; every gate lands as a
    ran :class:`GateResult` or an explicit :class:`GateSkip` (OI-87 anti-omission invariant)."""
    db_ran, db_skips = saturation_db_gates(conn, ext)
    val_ran, val_skips = saturation_value_gates(gold, preds, ext, value_f1_min=value_f1_min)
    return db_ran + val_ran, db_skips + val_skips
