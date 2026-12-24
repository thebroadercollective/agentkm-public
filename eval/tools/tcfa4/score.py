"""Scoring: per-item tallies, leg metrics, the paired item bootstrap and the A-versus-A discordance. No model.

**Suite legs (en, ru, zh, mixed, fa_slice)** are scored by the extraction suite's own scorer
(``km.evalx.scoring.extraction.score_extraction``, the scorer whose gate readings the bump could stale, risk R-F8), one
item at a time: ``matched`` / gold / predicted claims and the modality diagonal of the item, and the gold claims the
pinned alignment matched (``_align_claims``, the scorer's own rule). The leg metrics are the scorer's micro-aggregates:
claim ``f1`` = 2·ΣM / (ΣP + ΣG) (the scorer's empty-set convention: both zero → 1.0) and ``modality_accuracy`` =
Σdiagonal / ΣM. ``consistency`` re-scores the whole leg in one call and must give the same two numbers.

**The fa leg** (key facts, not exhaustive claim gold) is scored by the anchor cover rule
(``passrecall.match.covers``, theta 0.5 of the shorter span): a fact is matched when some predicted claim's span covers
its anchor; ``cover_recall`` = ΣM / ΣG; ``polarity_accuracy`` = the share of matched facts whose covering claim (the
largest overlap; ties by start, end, position) carries the fact's polarity. No criterion reads a claim's wording, so
none asks a model to reproduce free text (EVAL.12).

**Paired item bootstrap.** Runs are compared on the items EVERY compared run scored (an item that errored in any is
dropped from that comparison, EVAL.16's "either arm" rule); the runs of one arm are pooled per item (counts summed). Items are resampled with replacement (the item is the cluster: fa
facts sit 0-15 to a unit), ``n_boot`` draws from a seed derived from the comparison's name, so a re-score is
byte-identical. The lower one-sided 95% bound of treatment − control is the 5th percentile of the draws.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from passrecall.match import DEFAULT_THETA, covers

from km.evalx.adapters import ExtractionPrediction
from km.evalx.goldset import ExtractionPassage
from km.evalx.scoring.extraction import _align_claims, score_extraction
from tcfa4.legs import Unit

__all__ = [
    "METRICS",
    "N_BOOT",
    "Tally",
    "bootstrap",
    "pair",
    "one_to_one_cover",
    "pair_runs",
    "pooled",
    "span_recall",
    "consistency",
    "discordance",
    "leg_metrics",
    "tally",
]

#: (primary, secondary) metric per leg kind. The fa leg reads key facts; every other leg reads the suite scorer.
METRICS: dict[str, tuple[str, str]] = {
    "suite": ("f1", "modality_accuracy"),
    "fa": ("cover_recall", "polarity_accuracy"),
}
#: Bootstrap draws per comparison (registered; changing it is a card change).
N_BOOT = 2000


def metric_names(leg: str) -> tuple[str, str]:
    return METRICS["fa" if leg == "fa" else "suite"]


@dataclass(frozen=True)
class Tally:
    """One item's counts. ``second_ok`` = modality (suite) / polarity (fa) correct among the matched."""

    item_id: str
    matched: int
    n_gold: int
    n_pred: int
    second_ok: int
    matched_gold: frozenset[int]
    #: fa only: covered NEGATED facts, and those whose covering claim negates (the polarity headroom stop reads them)
    neg_matched: int = 0
    neg_ok: int = 0

    def to_json(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "matched": self.matched,
            "n_gold": self.n_gold,
            "n_pred": self.n_pred,
            "second_ok": self.second_ok,
            "matched_gold": sorted(self.matched_gold),
            "neg_matched": self.neg_matched,
            "neg_ok": self.neg_ok,
        }

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> Tally:
        return cls(
            item_id=str(d["item_id"]),
            matched=int(d["matched"]),
            n_gold=int(d["n_gold"]),
            n_pred=int(d["n_pred"]),
            second_ok=int(d["second_ok"]),
            matched_gold=frozenset(int(i) for i in d["matched_gold"]),
            neg_matched=int(d.get("neg_matched", 0)),
            neg_ok=int(d.get("neg_ok", 0)),
        )


def _suite_tally(passage: ExtractionPassage, pred: ExtractionPrediction) -> Tally:
    scores = score_extraction([passage], {passage.id: pred})
    det = scores.strata[0].details
    pairs = _align_claims(
        passage.claims, pred.claims, passage.language
    )  # the scorer's own key (Persian fold)
    gold_index = {id(g): i for i, g in enumerate(passage.claims)}
    matched_gold = frozenset(gold_index[id(g)] for g, _ in pairs)
    if len(matched_gold) != int(det["matched"]):
        raise AssertionError(
            f"{passage.id}: alignment {len(matched_gold)} != scorer matched {det['matched']}"
        )
    confusion = det["modality_confusion"]
    diagonal = sum(int(counts.get(gold_mod, 0)) for gold_mod, counts in confusion.items())
    return Tally(
        item_id=passage.id,
        matched=int(det["matched"]),
        n_gold=int(det["gold_claims"]),
        n_pred=int(det["pred_claims"]),
        second_ok=diagonal,
        matched_gold=matched_gold,
    )


def _fa_tally(unit: Unit, pred: ExtractionPrediction, theta: float = DEFAULT_THETA) -> Tally:
    spans = [(c.span.char_start, c.span.char_end, c.polarity) for c in pred.claims]
    matched: set[int] = set()
    ok = 0
    neg_m = neg_ok = 0
    for f in unit.facts:
        anchor = (f.anchor_start, f.anchor_end)
        best: tuple[int, int, int, int] | None = None
        for j, (s, e, _pol) in enumerate(spans):
            if not covers((s, e), anchor, theta):
                continue
            overlap = min(e, anchor[1]) - max(s, anchor[0])
            cand = (-overlap, s, e, j)
            if best is None or cand < best:
                best = cand
        if best is None:
            continue
        matched.add(f.index)
        right = spans[best[3]][2] == f.polarity
        ok += int(right)
        if f.polarity == "negates":
            neg_m += 1
            neg_ok += int(right)
    return Tally(
        item_id=unit.item_id,
        matched=len(matched),
        n_gold=len(unit.facts),
        n_pred=len(pred.claims),
        second_ok=ok,
        matched_gold=frozenset(matched),
        neg_matched=neg_m,
        neg_ok=neg_ok,
    )


def span_recall(
    unit: Unit, pred: ExtractionPrediction, theta: float = DEFAULT_THETA
) -> tuple[int, int]:
    """Report-only, suite legs: (gold claims whose SPAN some predicted claim covers, gold claims) — wording-free."""
    spans = [(c.span.char_start, c.span.char_end) for c in pred.claims]
    gold = [(g.span.char_start, g.span.char_end) for g in unit.passage.claims]
    return sum(1 for a in gold if any(covers(sp, a, theta) for sp in spans)), len(gold)


def one_to_one_cover(
    unit: Unit, pred: ExtractionPrediction, theta: float = DEFAULT_THETA
) -> tuple[int, int]:
    """Report-only, fa (Fable m4): facts covered when each claim may cover at most ONE fact (a maximum matching)."""
    adj = [
        [
            j
            for j, c in enumerate(pred.claims)
            if covers((c.span.char_start, c.span.char_end), (f.anchor_start, f.anchor_end), theta)
        ]
        for f in unit.facts
    ]
    owner: list[int] = [-1] * len(pred.claims)

    def augment(i: int, seen: list[bool]) -> bool:
        for j in adj[i]:
            if not seen[j]:
                seen[j] = True
                if owner[j] < 0 or augment(owner[j], seen):
                    owner[j] = i
                    return True
        return False

    got = sum(1 for i in range(len(adj)) if augment(i, [False] * len(pred.claims)))
    return got, len(unit.facts)


def tally(unit: Unit, pred: ExtractionPrediction) -> Tally:
    return _fa_tally(unit, pred) if unit.leg == "fa" else _suite_tally(unit.passage, pred)


def _ratio(num: float, den: float, empty: float | None) -> float | None:
    return float(num) / float(den) if den else empty


def leg_metrics(leg: str, tallies: Sequence[Tally]) -> dict[str, float | None]:
    """The leg's two metrics (and the counts behind them) from its item tallies."""
    m = sum(t.matched for t in tallies)
    g = sum(t.n_gold for t in tallies)
    p = sum(t.n_pred for t in tallies)
    ok = sum(t.second_ok for t in tallies)
    first, second = metric_names(leg)
    if leg == "fa":
        primary = _ratio(m, g, None)
    else:
        primary = _ratio(2 * m, p + g, 1.0)
    return {first: primary, second: _ratio(ok, m, None), "matched": m, "gold": g, "pred": p}


def consistency(units: Sequence[Unit], preds: Mapping[str, ExtractionPrediction]) -> dict[str, Any]:
    """Suite legs: the per-item tallies summed equal one ``score_extraction`` call over the leg (same two numbers)."""
    suite_units = [u for u in units if u.leg != "fa"]
    if not suite_units:
        return {"checked": 0, "equal": True}
    leg = suite_units[0].leg
    whole = score_extraction(
        [u.passage for u in suite_units], {u.item_id: preds[u.item_id] for u in suite_units}
    ).metrics
    summed = leg_metrics(leg, [tally(u, preds[u.item_id]) for u in suite_units])
    equal = abs(float(whole["f1"]) - float(summed["f1"] or 0.0)) < 1e-12 and (
        whole.get("modality_accuracy") == summed["modality_accuracy"]
        or abs(
            float(whole.get("modality_accuracy") or 0.0) - float(summed["modality_accuracy"] or 0.0)
        )
        < 1e-12
    )
    return {"checked": len(suite_units), "equal": bool(equal)}


def _seed(name: str) -> int:
    return int.from_bytes(hashlib.sha256(name.encode("utf-8")).digest()[:8], "big")


def _arrays(tallies: Sequence[Tally]) -> np.ndarray:
    return np.array(
        [[t.matched, t.n_gold, t.n_pred, t.second_ok] for t in tallies], dtype=np.float64
    ).reshape(-1, 4)


def _draw_metric(leg: str, which: int, arr: np.ndarray, idx: np.ndarray) -> np.ndarray:
    s = arr[idx].sum(axis=1)  # (n_boot, 4)
    m, g, p, ok = s[:, 0], s[:, 1], s[:, 2], s[:, 3]
    with np.errstate(divide="ignore", invalid="ignore"):
        if which == 0:
            if leg == "fa":
                return np.where(g > 0, m / g, np.nan)
            return np.where(p + g > 0, 2.0 * m / (p + g), 1.0)
        return np.where(m > 0, ok / m, np.nan)


def pair_runs(*runs: Sequence[Tally]) -> tuple[list[list[Tally]], int]:
    """The items EVERY given run scored, in item order (one list per run); and how many items were dropped."""
    maps = [{t.item_id: t for t in r} for r in runs]
    common = sorted(set.intersection(*(set(m) for m in maps))) if maps else []
    every = set().union(*(set(m) for m in maps)) if maps else set()
    return [[m[i] for i in common] for m in maps], len(every) - len(common)


def pair(
    control: Sequence[Tally], treatment: Sequence[Tally]
) -> tuple[list[Tally], list[Tally], int]:
    """The items both runs scored, in item order; and how many were dropped."""
    (a, b), dropped = pair_runs(control, treatment)
    return a, b, dropped


def pooled(leg: str, runs: Sequence[Sequence[Tally]]) -> list[Tally]:
    """Per item, the counts of several runs summed (the micro-aggregate over runs)."""
    out: list[Tally] = []
    for ts in zip(*runs, strict=True):
        out.append(
            Tally(
                item_id=ts[0].item_id,
                matched=sum(t.matched for t in ts),
                n_gold=sum(t.n_gold for t in ts),
                n_pred=sum(t.n_pred for t in ts),
                second_ok=sum(t.second_ok for t in ts),
                matched_gold=frozenset(),
                neg_matched=sum(t.neg_matched for t in ts),
                neg_ok=sum(t.neg_ok for t in ts),
            )
        )
    return out


def bootstrap(
    leg: str,
    which: int,
    control: Sequence[Sequence[Tally]],
    treatment: Sequence[Sequence[Tally]],
    *,
    name: str,
    n_boot: int = N_BOOT,
) -> dict[str, Any]:
    """Paired item bootstrap of metric(treatment runs pooled) - metric(control runs pooled), metric ``which``.

    ``control`` / ``treatment`` are lists of runs; the runs of one side are pooled per item (counts summed), and an
    item is resampled with ALL its runs (the item is the cluster)."""
    runs, dropped = pair_runs(*control, *treatment)
    ca = pooled(leg, runs[: len(control)])
    tb = pooled(leg, runs[len(control) :])
    first, second = metric_names(leg)
    metric = first if which == 0 else second
    pa = leg_metrics(leg, ca)[metric]
    pb = leg_metrics(leg, tb)[metric]
    out: dict[str, Any] = {
        "metric": metric,
        "items": len(ca),
        "dropped": dropped,
        "control": pa,
        "treatment": pb,
        "delta": None,
        "lb95": None,
        "se": None,
    }
    if pa is None or pb is None or not ca:
        return out
    n = len(ca)
    rng = np.random.default_rng(_seed(name))
    idx = rng.integers(0, n, size=(n_boot, n))
    da = _draw_metric(leg, which, _arrays(ca), idx)
    db = _draw_metric(leg, which, _arrays(tb), idx)
    diff = db - da
    diff = diff[~np.isnan(diff)]
    out["delta"] = float(pb) - float(pa)
    if diff.size:
        out["lb95"] = float(np.quantile(diff, 0.05, method="lower"))
        out["se"] = float(np.std(diff, ddof=1)) if diff.size > 1 else 0.0
    return out


def discordance(run1: Sequence[Tally], run2: Sequence[Tally]) -> dict[str, Any]:
    """d: the share of gold claims (facts) whose matched status differs between two runs of the same arm."""
    a, b, dropped = pair(run1, run2)
    gold = sum(t.n_gold for t in a)
    flips = sum(len(x.matched_gold ^ y.matched_gold) for x, y in zip(a, b, strict=True))
    return {"gold": gold, "flips": flips, "d": (flips / gold) if gold else None, "dropped": dropped}
