"""Extraction suite scorer (Wave 1, Task 5).

Pure function over gold ``ExtractionPassage`` items and predictions keyed by
gold item id (missing prediction = scored as empty, never skipped).

Pinned metric definitions (wave-1 plan, "Metric definitions"):

- ``norm(s)``: casefold, collapse internal whitespace, strip; then strip ONE
  leading English determiner ("the ", "a ", "an ") when followed by more text
  (G17 amendment — see :func:`_norm`).
- Claim match: ``norm(entity_surface)``, ``norm(attribute_surface)``,
  ``norm(value_raw)`` all equal AND spans overlap
  (``max(start_a, start_b) < min(end_a, end_b)``). Modality is NOT part of
  the match key.
- Deterministic alignment: gold claims processed in
  ``(span.char_start, gold index)`` order; each takes the not-yet-matched
  predicted candidate with (longest span overlap, then lowest ``char_start``,
  then lowest ``char_end``, then lowest pred index — ``char_end`` added per
  gate finding G4 so ties never fall through to the order-dependent pred
  index for distinguishable spans). Scores are invariant under permutation
  of the ``preds`` lists.
- Precision = matched/|preds|, Recall = matched/|gold|, F1 harmonic
  (0 when a denominator is 0 and any side non-empty; 1.0 when both empty).
  Per stratum, ``f1`` (the FR-E2 gate metric) is OMITTED when the stratum has
  ZERO gold claims — a vacuous 0/0→1.0 must never stamp a *passing* gate that
  un-degrades advisory state; suite-level ``f1`` stays informative. Likewise
  suite-level ``link_precision`` is omitted when there are zero gold relations.
- Modality confusion over matched pairs, per stratum and suite-level;
  ``modality_accuracy`` = diagonal/total-matched, OMITTED where zero claims
  matched (``details["matched"] = 0`` records why; the gate is skipped there).
  ``SuiteScores`` carries no ``details`` field by contract, so the suite-level
  confusion matrix is the element-wise sum of the per-stratum
  ``details["modality_confusion"]`` matrices.
- Entity match: ``norm(surface)`` + ``entity_class`` equality (multiset) ->
  entity P/R/F1 (informative).
- Relation match: ``(norm(subj), predicate, norm(obj))`` exact (multiset) ->
  ``link_precision`` / ``link_recall`` (gate is on precision, Design §9).

- The Persian fold (R-142-189, lane s143-fagate): in a passage whose gold
  ``language`` is ``fa``, every surface above is ``norm()`` and THEN the
  ``km.common.fa_fold`` locate view (``fold_view(..., DELTA_LOCATE)``: Arabic
  yeh / kaf -> the Persian letters, presentation forms expanded, tatweel, Arabic
  marks, bidi marks / controls and the half-space deleted, whitespace deleted,
  Persian and Arabic-Indic digits -> ASCII) — the same view the provenance
  locate tier accepts a Persian quote under. Spelling variants with no meaning
  in Persian then score equal (EVAL.03); values, letters and the span-overlap
  rule are unchanged. Every other language keeps the key above byte for byte.

Stratum shape: ``{"source_type": <enum value>, "language": "en"|"ru"|"zh"|"fa"|"mixed"}``;
strata are emitted sorted by their serialized ``"source_type/language"`` key.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from km.common import fa_fold
from km.evalx.adapters import ExtractionPrediction
from km.evalx.goldset import ExtractionPassage, GoldClaim, GoldEntity, GoldRelation
from km.evalx.scoring import StratumResult, SuiteScores

__all__ = ["score_extraction"]

_EMPTY_PREDICTION = ExtractionPrediction(entities=[], relations=[], claims=[])


#: Leading English determiners stripped by :func:`_norm` (G17 amendment).
_DETERMINER_PREFIXES = ("the ", "a ", "an ")


def _norm(s: str) -> str:
    """Pinned surface normalization: casefold, collapse whitespace, strip.

    Amendment (devil's-advocate gate finding G17): after casefolding, strip
    ONE leading English determiner (``"the "``, ``"a "``, ``"an "``) — only at
    the string start and only when followed by more text. This reconciles the
    gold sets' bare-surface convention with ``docs/extraction-prompt.md``'s
    determiner-inclusive examples (e.g. predicted ``"the XYZ-9000"`` matches
    gold ``"XYZ-9000"``). A bare determiner (the word ``"the"`` itself) is
    left untouched, and Cyrillic surfaces are unaffected (Cyrillic ``а``/``ан``
    are not the ASCII determiners). This is the single canonical ``norm()``
    for all surface matching in extraction scoring.
    """
    out = " ".join(s.split()).casefold()
    for det in _DETERMINER_PREFIXES:
        # out is stripped, so startswith(det) implies text follows the space
        if out.startswith(det):
            return out[len(det) :]
    return out


#: The one gold language the Persian fold applies to (R-142-189).
PERSIAN_FOLD_LANGUAGE = "fa"


def _fa_fold(s: str) -> str:
    """The Persian fold of an already-``_norm``-ed surface: the ``fa_fold`` locate view (module docstring)."""
    return fa_fold.fold_view(s, fa_fold.DELTA_LOCATE)[0]


def _surface(s: str, language: str | None) -> str:
    """``_norm(s)``, then the Persian fold when the gold passage is ``fa``; any other language: ``_norm(s)``."""
    out = _norm(s)
    if language == PERSIAN_FOLD_LANGUAGE:
        return _fa_fold(out)
    return out


def _claim_key(c: GoldClaim, language: str | None = None) -> tuple[str, str, str]:
    return (
        _surface(c.entity_surface, language),
        _surface(c.attribute_surface, language),
        _surface(c.value_raw, language),
    )


def _entity_key(e: GoldEntity, language: str | None = None) -> tuple[str, str]:
    return (_surface(e.surface, language), e.entity_class)


def _relation_key(r: GoldRelation, language: str | None = None) -> tuple[str, str, str]:
    return (_surface(r.subj_surface, language), r.predicate, _surface(r.obj_surface, language))


def _align_claims(
    gold: list[GoldClaim], preds: list[GoldClaim], language: str | None = None
) -> list[tuple[GoldClaim, GoldClaim]]:
    """Deterministic gold->pred claim alignment per the pinned rule (``language``: the gold passage's, for the
    Persian fold; ``None`` = no fold, the pre-R-142-189 key)."""
    pairs: list[tuple[GoldClaim, GoldClaim]] = []
    used: set[int] = set()
    for gi in sorted(range(len(gold)), key=lambda i: (gold[i].span.char_start, i)):
        g = gold[gi]
        gk = _claim_key(g, language)
        # (-overlap, pred char_start, pred char_end, pred index) — char_end is
        # load-bearing (gate finding G4): without it, equal-overlap equal-start
        # candidates were tie-broken by pred index, making scores depend on the
        # order of the preds list.
        best: tuple[int, int, int, int] | None = None
        for pi, p in enumerate(preds):
            if pi in used or _claim_key(p, language) != gk:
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
            pairs.append((g, preds[best[3]]))
    return pairs


def _prf(matched: int, n_pred: int, n_gold: int) -> tuple[float, float, float]:
    """Precision/recall/F1 with the pinned empty-set conventions."""
    if n_pred == 0 and n_gold == 0:
        return 1.0, 1.0, 1.0
    precision = matched / n_pred if n_pred else 0.0
    recall = matched / n_gold if n_gold else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return precision, recall, f1


@dataclass
class _Tally:
    """Micro-aggregated counts for one stratum (or the whole suite)."""

    matched: int = 0
    n_gold: int = 0
    n_pred: int = 0
    ent_matched: int = 0
    ent_gold: int = 0
    ent_pred: int = 0
    rel_matched: int = 0
    rel_gold: int = 0
    rel_pred: int = 0
    confusion: dict[str, Counter[str]] = field(default_factory=dict)

    def add(
        self,
        passage: ExtractionPassage,
        pred: ExtractionPrediction,
        pairs: list[tuple[GoldClaim, GoldClaim]],
    ) -> None:
        self.matched += len(pairs)
        self.n_gold += len(passage.claims)
        self.n_pred += len(pred.claims)
        for g, p in pairs:
            self.confusion.setdefault(g.modality, Counter())[p.modality] += 1

        lang = passage.language
        gold_ents = Counter(_entity_key(e, lang) for e in passage.entities)
        pred_ents = Counter(_entity_key(e, lang) for e in pred.entities)
        self.ent_matched += sum((gold_ents & pred_ents).values())
        self.ent_gold += len(passage.entities)
        self.ent_pred += len(pred.entities)

        gold_rels = Counter(_relation_key(r, lang) for r in passage.relations)
        pred_rels = Counter(_relation_key(r, lang) for r in pred.relations)
        self.rel_matched += sum((gold_rels & pred_rels).values())
        self.rel_gold += len(passage.relations)
        self.rel_pred += len(pred.relations)

    def metrics(self, *, is_suite: bool = False) -> dict[str, float]:
        precision, recall, f1 = _prf(self.matched, self.n_pred, self.n_gold)
        ent_p, ent_r, ent_f1 = _prf(self.ent_matched, self.ent_pred, self.ent_gold)
        link_p, link_r, _ = _prf(self.rel_matched, self.rel_pred, self.rel_gold)
        out = {
            "precision": precision,
            "recall": recall,
            "entity_precision": ent_p,
            "entity_recall": ent_r,
            "entity_f1": ent_f1,
            "link_recall": link_r,
        }
        # ``f1`` is the per-stratum FR-E2 degradation gate. A stratum with ZERO
        # gold claims is a VACUOUS measurement: ``_prf`` returns f1=1.0 for the
        # 0-gold/0-pred case, which would stamp a *passing* extraction gate and
        # could un-degrade a previously-failing stratum on no evidence
        # (invariant #5, "measured, not assumed"). Omit f1 on a zero-gold stratum
        # so :func:`km.evalx.report.evaluate_gates` skips the gate (absent metric)
        # and :func:`write_strata_gates` never writes a row that could flip
        # advisory state. The suite-level f1 is informative (ungated) and is kept
        # even when empty, preserving the pinned empty-set convention.
        if is_suite or self.n_gold > 0:
            out["f1"] = f1
        # ``link_precision`` is the SUITE-level gate; with zero gold relations it
        # is equally vacuous (0-pred → 1.0 passes, pred>0 → 0.0 fails) on no
        # evidence, so omit it on the suite total when there is nothing to
        # measure. Per stratum it is informative only and always reported.
        if not is_suite or self.rel_gold > 0:
            out["link_precision"] = link_p
        if self.matched > 0:  # zero matched claims -> key OMITTED (gate skipped)
            diagonal = sum(counts.get(gold_mod, 0) for gold_mod, counts in self.confusion.items())
            out["modality_accuracy"] = diagonal / self.matched
        return out

    def details(self) -> dict:
        return {
            "matched": self.matched,
            "gold_claims": self.n_gold,
            "pred_claims": self.n_pred,
            # RELATION counts, beside the claim ones (session 102, Fable round-2 F-R2-6):
            # `link_precision`'s denominator is the PREDICTED relation count, so its
            # granularity floor is 1/n_pred — a figure that has to be READABLE BY KEY from
            # the frozen report, never back-derived from the ratio it is the denominator of.
            "relations_matched": self.rel_matched,
            "relations_gold": self.rel_gold,
            "relations_pred": self.rel_pred,
            "modality_confusion": {
                gold_mod: dict(sorted(counts.items()))
                for gold_mod, counts in sorted(self.confusion.items())
            },
        }


def score_extraction(
    gold: list[ExtractionPassage], preds: dict[str, ExtractionPrediction]
) -> SuiteScores:
    """Score extraction predictions against gold passages (pure, deterministic)."""
    strata: dict[tuple[str, str], _Tally] = {}
    total = _Tally()
    for passage in gold:
        pred = preds.get(passage.id, _EMPTY_PREDICTION)
        pairs = _align_claims(passage.claims, pred.claims, passage.language)
        stratum_tally = strata.setdefault((passage.source_type, passage.language), _Tally())
        stratum_tally.add(passage, pred, pairs)
        total.add(passage, pred, pairs)

    strata_results = [
        StratumResult(
            stratum={"source_type": source_type, "language": language},
            metrics=tally.metrics(),
            details=tally.details(),
        )
        for (source_type, language), tally in sorted(
            strata.items(), key=lambda kv: f"{kv[0][0]}/{kv[0][1]}"
        )
    ]
    return SuiteScores(
        suite="extraction",
        metrics=total.metrics(is_suite=True),
        strata=strata_results,
        # Suite-level denominators, scalar by the SuiteScores.details contract: the same
        # F-R2-6 reading at the level `link_precision` is actually gated at.
        details={
            "relations_matched": total.rel_matched,
            "relations_gold": total.rel_gold,
            "relations_pred": total.rel_pred,
        },
    )
