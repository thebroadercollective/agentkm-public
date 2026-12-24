"""Calibration scorer for the machine-adjudication plane (Package 4 §4, Lane A).

Scores v2's decision stream against human gold and evaluates the PRE-REGISTERED two-stage
certification. Every rule and every constant here was fixed before any number existed —
that is the whole point, and the scorecard prints the rules alongside the results so a
reader can check that nothing moved.

**No database.** Input is JSONL only: the gold export (§3.4) and the decision stream
(§5.7). That makes the gate re-runnable after a reset, and makes this the regression
harness for any future prompt or threshold change (§4.3's offline path).

Stage 1 (point estimate, on the 270-item gold) — ALL of:
  1. confident-REJECT precision >= 98%, on >= 50 confident-reject overlaps (fewer means
     the gate CANNOT pass — insufficient evidence is not a pass).
  2. overall confident-verdict agreement >= 95%.
  3. ZERO confident-merge against a human reject on a claim-bearing pair.
  4. no per-stratum catastrophe: confident-reject precision < 90% in any stratum holding
     >= 10 confident-reject overlaps fails the gate even if the pooled rate passes.
"Confident" is replicate-wise (`verdict.confident_action`): a verdict that flips across
replicates scores as abstain and can never satisfy a rule by luck.

Stage 2 (the binding <=2% BOUND, §4.4 + §14 AM-3) — on the POOLED human-adjudicated set
(calibration gold + the post-campaign QA sample):
  * estimator: Wilson two-sided, z = 1.96;
  * denominator: POOLED CONFIDENT-VERDICT OVERLAPS (not items drawn);
  * minimum 200 overlaps, else CANNOT CERTIFY (mirrors stage 1's >= 50);
  * Wilson upper bound on disagreement <= 2%, AND zero observed false merges in the
    claim-carrying stratum.

Usage::

    python eval/tools/adjudication_calibrate.py \
        --gold eval/gold/resolution/adjudication/gold-2026-08 \
        --decisions eval/reports/session-39/campaign-c1/decisions.jsonl \
        --out eval/reports/session-39/adjudication-calibration
"""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from km.claims.adjudication.verdict import (
    ACTION_MERGE,
    ACTION_REJECT,
    DEFAULT_MERGE_THRESHOLD,
    DecisionRecord,
    confident_action,
    read_decisions,
)

# --------------------------------------------------------------------------- pinned constants
#: Wilson two-sided z (§14 AM-3). NOT a knob.
WILSON_Z = 1.96
#: Stage-1 floors (§4.1).
STAGE1_MIN_CONFIDENT_REJECTS = 50
STAGE1_REJECT_PRECISION = 0.98
STAGE1_OVERALL_AGREEMENT = 0.95
STAGE1_STRATUM_MIN_N = 10
STAGE1_STRATUM_FLOOR = 0.90
#: Stage-2 (§4.4 + AM-3).
STAGE2_MIN_OVERLAPS = 200
STAGE2_MAX_UPPER_BOUND = 0.02

#: Human verdict vocabulary (see `adjudication_gold_sit`).
HUMAN_ACCEPT = "accept"
HUMAN_REJECT = "reject"
HUMAN_UNSURE = "unsure"

#: Machine action that agrees with each human verdict.
_AGREES = {HUMAN_ACCEPT: ACTION_MERGE, HUMAN_REJECT: ACTION_REJECT}

#: Thresholds published in the scorecard so the owner can ratify `reject_threshold` with
#: data rather than with the plan's provisional 0.90 (contract §7 P4 ruling (3)).
THRESHOLD_CURVE = (0.70, 0.75, 0.80, 0.85, 0.90, 0.95, 0.99)


def wilson_upper(k: int, n: int, z: float = WILSON_Z) -> float:
    """Upper end of the Wilson two-sided interval for k successes in n trials.

    Chosen over the normal approximation because the interesting case is k = 0, where the
    normal interval collapses to zero width and would "prove" a 0% error rate from 380
    observations.
    """
    if n <= 0:
        return 1.0
    z2 = z * z
    centre = (k + z2 / 2) / (n + z2)
    half = (z / (n + z2)) * math.sqrt(k * (n - k) / n + z2 / 4)
    return min(1.0, centre + half)


@dataclass(frozen=True)
class GoldItem:
    pair_key: str
    verdict: str
    stratum: str = ""
    item_id: str = ""
    combined_claims: int = 0
    score: float | None = None
    decision_path: str | None = None
    note: str = ""
    source: str = "gold"


@dataclass(frozen=True)
class Overlap:
    """One gold item paired with the machine's reconciled decision for it."""

    pair_key: str
    stratum: str
    source: str
    human: str
    #: 'merge' | 'reject' | None (None = abstain for scoring purposes).
    machine: str | None
    raw_action: str
    confidence: float | None
    replicate_flip: bool
    override: str
    combined_claims: int

    @property
    def agrees(self) -> bool:
        return self.machine == _AGREES.get(self.human)


@dataclass
class RuleResult:
    name: str
    passed: bool
    detail: str


@dataclass
class Scorecard:
    merge_threshold: float
    reject_threshold: float
    stage1_rules: list[RuleResult] = field(default_factory=list)
    stage2_rules: list[RuleResult] = field(default_factory=list)
    counts: dict[str, Any] = field(default_factory=dict)
    by_stratum: dict[str, dict[str, Any]] = field(default_factory=dict)
    threshold_curve: list[dict[str, Any]] = field(default_factory=list)
    unmatched_gold: list[str] = field(default_factory=list)
    unmatched_decisions: list[str] = field(default_factory=list)

    @property
    def stage1_passed(self) -> bool:
        return bool(self.stage1_rules) and all(r.passed for r in self.stage1_rules)

    @property
    def stage2_passed(self) -> bool:
        return bool(self.stage2_rules) and all(r.passed for r in self.stage2_rules)


# --------------------------------------------------------------------------- loading
def load_gold(gold_dir: Path) -> list[GoldItem]:
    """Read an exported gold directory (`items.jsonl` + `verdicts.jsonl`, §3.4)."""
    items = {r["pair_key"]: r for r in _jsonl(gold_dir / "items.jsonl") if not r.get("_header")}
    out: list[GoldItem] = []
    for v in _jsonl(gold_dir / "verdicts.jsonl"):
        if v.get("_header"):
            continue
        meta = items.get(v["pair_key"], {})
        out.append(
            GoldItem(
                pair_key=v["pair_key"],
                verdict=v["verdict"],
                stratum=meta.get("stratum", ""),
                item_id=meta.get("item_id", ""),
                combined_claims=int(meta.get("combined_claims", 0) or 0),
                score=meta.get("score"),
                decision_path=meta.get("decision_path"),
                note=v.get("note", ""),
                source=gold_dir.name,
            )
        )
    return out


def _jsonl(path: Path) -> list[dict]:
    if not path.exists():
        raise FileNotFoundError(f"missing {path}")
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


# --------------------------------------------------------------------------- scoring
def build_overlaps(
    gold: list[GoldItem],
    decisions: list[DecisionRecord],
    *,
    merge_threshold: float,
    reject_threshold: float,
) -> tuple[list[Overlap], list[str], list[str]]:
    """Match gold to decisions BY CONTENT KEY. Returns (overlaps, unmatched_gold, extras).

    Matching on `pair_key` and never on `item_id` is deliberate: item_ids do not survive a
    reset, and a silent fallback to them would make a post-reset gate look like it scored
    the gold when it had actually scored nothing.
    """
    by_key: dict[str, DecisionRecord] = {d.pair_key: d for d in decisions if d.pair_key}
    used: set[str] = set()
    overlaps: list[Overlap] = []
    unmatched: list[str] = []
    for g in gold:
        rec = by_key.get(g.pair_key)
        if rec is None:
            unmatched.append(g.pair_key)
            continue
        used.add(g.pair_key)
        overlaps.append(
            Overlap(
                pair_key=g.pair_key,
                stratum=g.stratum,
                source=g.source,
                human=g.verdict,
                machine=confident_action(
                    rec, merge_threshold=merge_threshold, reject_threshold=reject_threshold
                ),
                raw_action=rec.action,
                confidence=rec.confidence,
                replicate_flip=rec.replicate_flip,
                override=rec.override,
                combined_claims=rec.combined_claims or g.combined_claims,
            )
        )
    extras = [d.pair_key for d in decisions if d.pair_key and d.pair_key not in used]
    return overlaps, unmatched, extras


def _confident_scored(overlaps: list[Overlap]) -> list[Overlap]:
    """The agreement denominator: a confident machine verdict on a NON-unsure gold item.

    Human `unsure` is excluded here and reported separately (§4.1): a confident machine
    verdict where the owner could not decide is neither agreement nor disagreement, and
    counting it either way would move the rate that certifies the plane.
    """
    return [o for o in overlaps if o.human != HUMAN_UNSURE and o.machine is not None]


def score(
    overlaps: list[Overlap],
    *,
    merge_threshold: float,
    reject_threshold: float,
) -> Scorecard:
    """Evaluate stage 1 (point estimates) over the given overlaps."""
    card = Scorecard(merge_threshold=merge_threshold, reject_threshold=reject_threshold)
    scored = _confident_scored(overlaps)
    agree = [o for o in scored if o.agrees]

    conf_rejects = [o for o in scored if o.machine == ACTION_REJECT]
    conf_reject_ok = [o for o in conf_rejects if o.agrees]
    false_merges = [
        o
        for o in scored
        if o.machine == ACTION_MERGE and o.human == HUMAN_REJECT and o.combined_claims >= 1
    ]
    unsure_confident = [o for o in overlaps if o.human == HUMAN_UNSURE and o.machine is not None]
    unsure_abstain = [o for o in overlaps if o.human == HUMAN_UNSURE and o.machine is None]

    card.counts = {
        "overlaps": len(overlaps),
        "confident_scored": len(scored),
        "agreements": len(agree),
        "disagreements": len(scored) - len(agree),
        "abstained": sum(1 for o in overlaps if o.machine is None and o.human != HUMAN_UNSURE),
        "replicate_flips": sum(1 for o in overlaps if o.replicate_flip),
        "reject_overrides": sum(1 for o in overlaps if o.override),
        "override_by_floor": dict(Counter(o.override for o in overlaps if o.override)),
        "confident_rejects": len(conf_rejects),
        "confident_reject_agreements": len(conf_reject_ok),
        "confident_merges": sum(1 for o in scored if o.machine == ACTION_MERGE),
        "claim_bearing_false_merges": len(false_merges),
        "human_unsure_machine_confident": len(unsure_confident),
        "human_unsure_machine_abstained": len(unsure_abstain),
        "by_human_verdict": dict(Counter(o.human for o in overlaps)),
    }

    rp = len(conf_reject_ok) / len(conf_rejects) if conf_rejects else 0.0
    oa = len(agree) / len(scored) if scored else 0.0
    card.stage1_rules = [
        RuleResult(
            f"1. confident-reject precision >= {STAGE1_REJECT_PRECISION:.0%} "
            f"on >= {STAGE1_MIN_CONFIDENT_REJECTS} overlaps",
            len(conf_rejects) >= STAGE1_MIN_CONFIDENT_REJECTS and rp >= STAGE1_REJECT_PRECISION,
            f"{len(conf_reject_ok)}/{len(conf_rejects)} = {rp:.3f}"
            + (
                f"  — INSUFFICIENT EVIDENCE (< {STAGE1_MIN_CONFIDENT_REJECTS} overlaps): a gate "
                "that cannot see cannot pass"
                if len(conf_rejects) < STAGE1_MIN_CONFIDENT_REJECTS
                else ""
            ),
        ),
        RuleResult(
            f"2. overall confident-verdict agreement >= {STAGE1_OVERALL_AGREEMENT:.0%}",
            bool(scored) and oa >= STAGE1_OVERALL_AGREEMENT,
            f"{len(agree)}/{len(scored)} = {oa:.3f}",
        ),
        RuleResult(
            "3. zero confident-merge vs human reject on claim-bearing pairs",
            not false_merges,
            f"{len(false_merges)} found"
            + (
                f" — pair_keys {[o.pair_key[:12] for o in false_merges[:5]]}"
                if false_merges
                else ""
            ),
        ),
    ]

    # Per-stratum, and the catastrophe rule.
    per: dict[str, list[Overlap]] = defaultdict(list)
    for o in scored:
        per[o.stratum or "(none)"].append(o)
    catastrophic: list[str] = []
    for stratum, rows in sorted(per.items()):
        cr = [o for o in rows if o.machine == ACTION_REJECT]
        cr_ok = [o for o in cr if o.agrees]
        prec = len(cr_ok) / len(cr) if cr else None
        card.by_stratum[stratum] = {
            "confident_scored": len(rows),
            "agreement": round(sum(o.agrees for o in rows) / len(rows), 3) if rows else None,
            "confident_rejects": len(cr),
            "confident_reject_precision": round(prec, 3) if prec is not None else None,
        }
        if len(cr) >= STAGE1_STRATUM_MIN_N and prec is not None and prec < STAGE1_STRATUM_FLOOR:
            catastrophic.append(f"{stratum} {len(cr_ok)}/{len(cr)} = {prec:.3f}")
    card.stage1_rules.append(
        RuleResult(
            f"4. no per-stratum catastrophe (< {STAGE1_STRATUM_FLOOR:.0%} reject precision "
            f"in a stratum with >= {STAGE1_STRATUM_MIN_N} confident rejects)",
            not catastrophic,
            "; ".join(catastrophic) if catastrophic else "none",
        )
    )
    return card


def stage2(card: Scorecard, pooled: list[Overlap]) -> Scorecard:
    """The binding <=2% bound on the POOLED human-adjudicated set (§4.4 + AM-3)."""
    scored = _confident_scored(pooled)
    disagreements = [o for o in scored if not o.agrees]
    n, k = len(scored), len(disagreements)
    upper = wilson_upper(k, n)
    false_merges = [
        o
        for o in scored
        if o.machine == ACTION_MERGE and o.human == HUMAN_REJECT and o.combined_claims >= 1
    ]
    card.counts["stage2_pooled_overlaps"] = n
    card.counts["stage2_disagreements"] = k
    card.counts["stage2_wilson_upper"] = round(upper, 5)
    card.counts["stage2_sources"] = dict(Counter(o.source for o in scored))
    card.stage2_rules = [
        RuleResult(
            f"A. >= {STAGE2_MIN_OVERLAPS} pooled confident-verdict overlaps",
            n >= STAGE2_MIN_OVERLAPS,
            f"{n} overlaps"
            + (
                "  — CANNOT CERTIFY: the bound is not estimable at this n; the campaign "
                "stays bounded"
                if n < STAGE2_MIN_OVERLAPS
                else ""
            ),
        ),
        RuleResult(
            f"B. Wilson-{WILSON_Z} upper bound on disagreement <= {STAGE2_MAX_UPPER_BOUND:.0%}",
            n >= STAGE2_MIN_OVERLAPS and upper <= STAGE2_MAX_UPPER_BOUND,
            f"{k}/{n} observed; upper bound {upper:.4f}",
        ),
        RuleResult(
            "C. zero observed false merges in the claim-carrying stratum",
            not false_merges,
            f"{len(false_merges)} found",
        ),
    ]
    return card


def threshold_curve(
    overlaps: list[Overlap],
    decisions: list[DecisionRecord],
    gold: list[GoldItem],
    *,
    merge_threshold: float,
) -> list[dict[str, Any]]:
    """Reject-precision vs `reject_threshold`, for owner ratification of the number."""
    out: list[dict[str, Any]] = []
    for t in THRESHOLD_CURVE:
        rows, _, _ = build_overlaps(
            gold, decisions, merge_threshold=merge_threshold, reject_threshold=t
        )
        scored = _confident_scored(rows)
        cr = [o for o in scored if o.machine == ACTION_REJECT]
        ok = [o for o in cr if o.agrees]
        out.append(
            {
                "reject_threshold": t,
                "confident_rejects": len(cr),
                "precision": round(len(ok) / len(cr), 4) if cr else None,
                "coverage_of_scored": round(len(cr) / len(scored), 4) if scored else None,
            }
        )
    return out


# --------------------------------------------------------------------------- reporting
def render_scorecard(card: Scorecard) -> str:
    lines = [
        "# adjudication calibration scorecard",
        "",
        f"- thresholds: merge {card.merge_threshold} · reject {card.reject_threshold}",
        f"- **STAGE 1 (point estimate): {'PASS' if card.stage1_passed else 'FAIL'}**",
    ]
    if card.stage2_rules:
        lines.append(f"- **STAGE 2 (binding bound): {'PASS' if card.stage2_passed else 'FAIL'}**")
    lines += [
        "",
        "> A gate FAIL means the plane stays DARK and only Packages 1-3 proceed:",
        "> there is no partial credit, and no rule below was chosen after seeing a number.",
        "",
        "## Stage 1 — pre-registered rules (§4.1)",
        "",
        "| rule | result | detail |",
        "|---|---|---|",
    ]
    for r in card.stage1_rules:
        lines.append(f"| {r.name} | {'PASS' if r.passed else 'FAIL'} | {r.detail} |")

    if card.stage2_rules:
        lines += [
            "",
            "## Stage 2 — the binding <=2% bound, POOLED (§4.4 / AM-3)",
            "",
            "Estimator Wilson two-sided z=1.96; denominator = pooled CONFIDENT-VERDICT",
            "OVERLAPS, not items drawn.",
            "",
            "| rule | result | detail |",
            "|---|---|---|",
        ]
        for r in card.stage2_rules:
            lines.append(f"| {r.name} | {'PASS' if r.passed else 'FAIL'} | {r.detail} |")
        lines += [
            "",
            "⚠ **The pooled bound is over a deliberately merge-OVERSAMPLED mixture** (AD-A):",
            "the QA arms draw all claim-carrying merges first, so this is a bound on the",
            "sampled mixture, NOT a queue-wide error rate. It is the right instrument for the",
            "expensive error class and the wrong one for 'how often is the plane wrong'.",
        ]

    lines += [
        "",
        "## Counts",
        "",
        "```json",
        json.dumps(card.counts, indent=2, sort_keys=True),
        "```",
    ]
    lines += [
        "",
        "## Per stratum",
        "",
        "| stratum | confident scored | agreement | confident rejects | reject precision |",
        "|---|---:|---:|---:|---:|",
    ]
    for stratum, s in card.by_stratum.items():
        lines.append(
            f"| {stratum} | {s['confident_scored']} | {s['agreement']} | "
            f"{s['confident_rejects']} | {s['confident_reject_precision']} |"
        )
    if card.threshold_curve:
        lines += [
            "",
            "## reject_threshold curve (for owner ratification — contract §7 P4 ruling (3))",
            "",
            "`reject_threshold = 0.90` shipped PROVISIONAL, with no measured basis. This is it.",
            "",
            "| threshold | confident rejects | precision | coverage |",
            "|---:|---:|---:|---:|",
        ]
        for row in card.threshold_curve:
            lines.append(
                f"| {row['reject_threshold']} | {row['confident_rejects']} | "
                f"{row['precision']} | {row['coverage_of_scored']} |"
            )
    if card.unmatched_gold:
        lines += [
            "",
            f"## ⚠ {len(card.unmatched_gold)} gold items had NO machine decision",
            "",
            "Matching is by content key (`pair_key`) only — never by `item_id`, which does not",
            "survive a reset. Unmatched gold is missing evidence, not agreement.",
            "",
            "```",
            "\n".join(card.unmatched_gold[:20]),
            "```",
        ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--gold", type=Path, required=True, help="exported gold directory (§3.4)")
    ap.add_argument("--decisions", type=Path, required=True, help="decision JSONL (§5.7)")
    ap.add_argument("--qa-gold", type=Path, default=None, help="post-campaign QA gold dir")
    ap.add_argument("--qa-decisions", type=Path, default=None)
    # Tracks the plane's own default rather than a literal — a threshold change in
    # verdict.py must not leave the scorer measuring the retired band (review S1).
    ap.add_argument("--merge-threshold", type=float, default=DEFAULT_MERGE_THRESHOLD)
    ap.add_argument("--reject-threshold", type=float, default=0.90)
    ap.add_argument(
        "--out", type=Path, default=Path("eval/reports/session-39/adjudication-calibration")
    )
    args = ap.parse_args(argv)

    th = {"merge_threshold": args.merge_threshold, "reject_threshold": args.reject_threshold}
    gold = load_gold(args.gold)
    decisions = read_decisions(args.decisions)
    overlaps, unmatched, extras = build_overlaps(gold, decisions, **th)
    card = score(overlaps, **th)
    card.unmatched_gold, card.unmatched_decisions = unmatched, extras
    card.threshold_curve = threshold_curve(
        overlaps, decisions, gold, merge_threshold=args.merge_threshold
    )

    pooled = list(overlaps)
    if args.qa_gold and args.qa_decisions:
        qa_overlaps, _, _ = build_overlaps(
            load_gold(args.qa_gold), read_decisions(args.qa_decisions), **th
        )
        pooled += qa_overlaps
    stage2(card, pooled)

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "scorecard.md").write_text(render_scorecard(card), encoding="utf-8")
    (args.out / "scorecard.json").write_text(
        json.dumps(
            {
                "merge_threshold": card.merge_threshold,
                "reject_threshold": card.reject_threshold,
                "stage1_passed": card.stage1_passed,
                "stage2_passed": card.stage2_passed,
                "stage1_rules": [r.__dict__ for r in card.stage1_rules],
                "stage2_rules": [r.__dict__ for r in card.stage2_rules],
                "counts": card.counts,
                "by_stratum": card.by_stratum,
                "threshold_curve": card.threshold_curve,
                "unmatched_gold": card.unmatched_gold,
            },
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    print(
        f"stage 1 {'PASS' if card.stage1_passed else 'FAIL'} · "
        f"stage 2 {'PASS' if card.stage2_passed else 'FAIL'} -> {args.out}/scorecard.md"
    )
    return 0 if (card.stage1_passed and card.stage2_passed) else 1


if __name__ == "__main__":
    raise SystemExit(main())
