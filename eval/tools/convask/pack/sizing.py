"""PACK SIZING from the cards' power needs (plan §5 CARDS+PACK row 3; counts only, no model call).

The noise floor of a paired per-unit headline scales as 1/sqrt(n). Until the conversational C4 calibration measures its
own floor, the PROVISIONAL floor is scaled from the closest calibrated precedent: the kmeval generate suite's
judge-inclusive replicate floor (4.472 points on the 0-100 Answer-Quality scale at n = 90 items;
``eval/reports/session-139/model-eval/calibration/calibration-summary-r3-generate.txt``
line "generate r3 block noise_floor"). The same judge alias (km-verify) and the same unit shape (completeness +
faithfulness per answer) make it the right order of magnitude; the card replaces it with the measured value.

Follow-up turns of one conversation are NOT independent (one passage set, one history), so every floor here is taken
at the ITEM count (the conservative cluster count), never at the turn count.

Must-separate rule (Card A headline A1a, the isolation arm): mean(conv - isolation) over the follow-up turns of
CLASS Q (:data:`CLASS_Q`: the types where the conversation must earn its keep) >= ``SEP_MULT`` x the noise floor at
CLASS Q's ITEM count, with the item-cluster 95% CI lower bound > 0. Class S (:data:`CLASS_S`: unanswerable in isolation
by construction) and the topic switch (no-harm, A8) are sized separately (review r1 F2).

Proportion gates (review r1 F8): PASS = Wilson LOWER bound >= bar (upper <= bar for a lower-is-better rate); each (d)
arm must give the opposite bound on the wrong side. :func:`d_arm_lines` checks the planted shares against that rule at
the worst case (the real arm perfect), for BOTH cards (review r2 N2 / N4).

Mean-difference gates (review r2 N1): PASS on the item-cluster 95% CI as the card row writes it, FAIL when the CI is
wholly on the wrong side of the bar, NO READING when it straddles. :func:`mean_gate_lines` prints the A1a (d) arm's
MOTIVATION (an ISOLATION-vs-ISOLATION reading IS a same-arm replicate pair, so its CI upper bound sits near the replicate
floor NF, below T = SEP_MULT x NF whenever SEP_MULT > 1; true by construction, so labelled "not a check", review r3
R3-4) and the planted share A2 / B4 need from their floor AND the real arm's supported share s (review r2 N6, r3 R3-2).
"""

from __future__ import annotations

import argparse
import math
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from convask.pack.draw import EVIDENCE_LANGUAGES, TEMPLATES
from convask.pack.schema import EXPECTED_KIND_OF

#: kmeval generate r3 judge-inclusive replicate noise floor (all languages) and its item count.
NF_REF = 4.472
N_REF = 90
#: The separation the isolation arm must lose by, in noise floors.
SEP_MULT = 2.0
#: Targets: the pooled must-separate threshold at most this many points (a CLEAR loss), and a per-language threshold
#: at most this many (a per-language reading of the headline, read by priority class first, R-114-5).
POOLED_T_MAX = 15.0
LANG_T_MAX = 25.0
OVERDRAW = 0.30
TURNS_PER_ITEM = 4

#: Card A follow-up classes (review r1 F2). Q: answerable alone in principle, the conversation must earn its keep (A1a
#: gate). S: unanswerable in isolation BY CONSTRUCTION (A1b, report + must-separate sanity). The topic switch is
#: self-contained and can only show harm from history (A8, no-harm gate).
CLASS_Q: tuple[str, ...] = ("clarification", "drilldown", "new_aspect")
CLASS_S: tuple[str, ...] = ("correction", "reshape", "drilldown_named")
CLASS_TS: tuple[str, ...] = ("topic_switch",)
CLASSES: dict[str, tuple[str, ...]] = {"Q": CLASS_Q, "S": CLASS_S, "TS": CLASS_TS}

#: (d) arms of the Card-A proportion gates: (gate id, bar, higher_is_better, planted share, n source follow-up types).
#: A4's "share" is the canary's minimum share of raw user texts the judge must label NOT adequate (review r2 N4).
D_ARMS: tuple[tuple[str, float, bool, float, tuple[str, ...]], ...] = (
    ("A3", 0.80, True, 0.50, CLASS_Q + CLASS_S + CLASS_TS),
    ("A4", 0.80, True, 0.60, ("drilldown", "new_aspect")),
    ("A5", 0.80, True, 0.50, ("drilldown", "drilldown_named")),
    ("A6", 0.10, False, 0.25, CLASS_Q + CLASS_S + CLASS_TS),
    ("A7", 0.75, True, 0.50, ("reshape",)),
)

#: (d) arms of the Card-B proportion gates (review r2 N2): (gate id, bar, higher_is_better, worst-case failing share,
#: n source: "items" = one per consolidation (B5: the single-call minimum; the outline path has more drafts), or
#: "corrections"). B2-org: CONCATENATION labelled by_topic on at most half its items (canary check); B3:
#: CONCATENATION ignores >= 75 % of corrections (canary check); B5: a non-carried number planted into 50 % of drafts.
D_ARMS_B: tuple[tuple[str, float, bool, float, str], ...] = (
    ("B2-org", 0.70, True, 0.50, "items"),
    ("B3", 0.60, True, 0.75, "corrections"),
    ("B5", 0.85, True, 0.50, "items"),
)

#: The planted fabrication share of A2 / B4 (percent of cited statements): above SEP_MULT x the gate's floor in
#: faithfulness points (100 x supported share), never below MIN, and a floor needing more than MAX is NO READING.
PLANT_MIN_PCT = 10
PLANT_MAX_PCT = 30


def noise_floor(n_items: int, nf_ref: float = NF_REF, n_ref: int = N_REF) -> float:
    return nf_ref * math.sqrt(n_ref / n_items)


def threshold(n_items: int, nf_ref: float = NF_REF) -> float:
    return SEP_MULT * noise_floor(n_items, nf_ref)


def min_items(t_max: float, nf_ref: float = NF_REF, n_ref: int = N_REF) -> int:
    """Smallest n with SEP_MULT x floor(n) <= t_max."""
    return math.ceil(n_ref * (SEP_MULT * nf_ref / t_max) ** 2)


def wilson_bounds(p: float, n: int, z: float = 1.96) -> tuple[float, float]:
    """The Wilson score interval of a proportion p observed on n units."""
    if n <= 0:
        return (0.0, 1.0)
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    hw = wilson_half_width(p, n, z)
    return (max(0.0, centre - hw), min(1.0, centre + hw))


def wilson_half_width(p: float, n: int, z: float = 1.96) -> float:
    if n <= 0:
        return float("inf")
    d = 1 + z * z / n
    return z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d


@dataclass(frozen=True)
class Proposal:
    per_language: int
    items: int
    draw_per_language: int
    follow_up_counts: dict[str, int]
    kind_counts: dict[str, int]
    corrections: int
    pooled_floor: float
    pooled_threshold: float
    language_floor: float
    language_threshold: float
    #: per Card-A class: items carrying >= 1 turn of the class, turns of the class
    class_items: dict[str, int]
    class_turns: dict[str, int]


def propose(languages: Sequence[str] = EVIDENCE_LANGUAGES) -> Proposal:
    n_pool = min_items(POOLED_T_MAX)
    n_lang = min_items(LANG_T_MAX)
    per_lang = max(n_lang, math.ceil(n_pool / len(languages)))
    # whole template cycles per language keep the follow-up types balanced
    cycle = len(TEMPLATES)
    per_lang = math.ceil(per_lang / cycle) * cycle
    items = per_lang * len(languages)
    cycles = items // cycle
    fu: Counter[str] = Counter()
    for tpl in TEMPLATES:
        for t in tpl:
            fu[t] += cycles
    kinds: Counter[str] = Counter({"initial": items})
    for t, n in fu.items():
        kinds[EXPECTED_KIND_OF[t]] += n
    kinds["consolidated"] = items
    c_items: dict[str, int] = {}
    c_turns: dict[str, int] = {}
    for name, types in CLASSES.items():
        c_items[name] = cycles * sum(1 for tpl in TEMPLATES if any(t in types for t in tpl))
        c_turns[name] = sum(fu[t] for t in types)
    return Proposal(
        per_language=per_lang,
        items=items,
        draw_per_language=math.ceil(per_lang * (1 + OVERDRAW)),
        follow_up_counts=dict(sorted(fu.items())),
        kind_counts=dict(sorted(kinds.items())),
        corrections=fu["correction"],
        pooled_floor=noise_floor(items),
        pooled_threshold=threshold(items),
        language_floor=noise_floor(per_lang),
        language_threshold=threshold(per_lang),
        class_items=c_items,
        class_turns=c_turns,
    )


def pass_count(bar: float, higher: bool, n: int) -> int | None:
    """The fewest (higher-is-better) or most (lower-is-better) successes out of n whose Wilson bound passes; None when
    no count can pass (the gate could never PASS: C3 passability)."""
    for k in range(n + 1) if higher else range(n, -1, -1):
        lo, hi = wilson_bounds(k / n, n) if n else (0.0, 1.0)
        if (higher and lo >= bar) or (not higher and hi <= bar):
            return k
    return None


def proportion_gates(p: Proposal) -> list[tuple[str, float, bool, float, int]]:
    """Every proportion gate of both cards as (gate id, bar, higher_is_better, planted share, n) at the proposal."""
    out = [
        (gid, bar, higher, share, sum(p.follow_up_counts.get(t, 0) for t in types))
        for gid, bar, higher, share, types in D_ARMS
    ]
    ns = {"items": p.items, "corrections": p.corrections}
    out += [(gid, bar, higher, share, ns[src]) for gid, bar, higher, share, src in D_ARMS_B]
    return out


def d_arm_lines(p: Proposal) -> list[str]:
    """Each proportion gate's (d) arm at the WORST case (real arm perfect, so the (d) value = 1 - planted share, or the
    planted share for a lower-is-better rate) must land with its Wilson bound on the FAIL side of the bar."""
    out: list[str] = []
    for gid, bar, higher, share, n in proportion_gates(p):
        val = 1.0 - share if higher else share
        lo, hi = wilson_bounds(val, n)
        fails = hi < bar if higher else lo > bar
        bound = f"upper={hi:.3f} < {bar}" if higher else f"lower={lo:.3f} > {bar}"
        k = pass_count(bar, higher, n)
        need = "NEVER PASSES" if k is None else f"PASS needs {'>=' if higher else '<='} {k}/{n}"
        out.append(
            f"sizing d-arm {gid}: planted={share} n={n} worst-case value={val:.2f} Wilson {bound}: "
            f"{'FAILS (can fail)' if fails else 'DOES NOT FAIL'}; {need}"
        )
    return out


#: The real arm's supported (faithful) share of cited statements the plant line is printed for (review r3 R3-2): a
#: fabrication plant of share f moves faithfulness by s x 100 f points, so the real arm being PERFECT (s = 1) is the
#: BEST case for the (d) arm, not the worst; the card sets the plant after C4 from the LOWER 95 % item-resampled bound
#: of s_C4 (review r4 R4-2: the minimal plant clears -NF by under one point, so a plant set from the point estimate
#: straddles again when the true share is ~0.05 lower; any true share >= the bound then FAILS the (d) arm).
PLANT_SUPPORTED_SHARES: tuple[float, ...] = (1.0, 0.9, 0.8)


def plant_pct(floor: float, supported_share: float = 1.0) -> int | None:
    """The planted fabrication share (percent) a faithfulness no-harm gate needs: replacing a share f of cited
    statements moves faithfulness by s x 100 f points (s = the real arm's supported share, review r3 R3-2), so the
    (d) arm's CI upper bound sits near -s x plant + floor, below -floor only when s x plant > SEP_MULT x floor.
    Smallest whole percent with that strict inequality, never below PLANT_MIN_PCT; None = above PLANT_MAX_PCT or
    s <= 0 (NO READING). The card passes the LOWER 95 % item-resampled bound of s_C4, not its point estimate (review
    r4 R4-2), so the inequality holds for every true share at or above the bound."""
    if supported_share <= 0:
        return None
    pct = max(PLANT_MIN_PCT, math.floor(SEP_MULT * floor / supported_share) + 1)
    return None if pct > PLANT_MAX_PCT else pct


def mean_gate_lines(p: Proposal) -> list[str]:
    nf_q = noise_floor(p.class_items["Q"])
    t_q = threshold(p.class_items["Q"])
    out = [
        # review r3 R3-4: T_Q = SEP_MULT x NF_Q by construction, so this restates SEP_MULT > 1 under the approximation
        # "CI upper ~ NF"; it is NOT a measured can-fail check (C3 KNOWN-BAD reads the C4 ISOLATION-pair CI upper).
        f"sizing motivation (not a check) A1a: ISOLATION in the CONV seat vs an ISOLATION replicate = a same-arm "
        f"replicate pair, worst-case mean delta=0, CI upper ~ NF_Q={nf_q:.2f} vs T_Q={t_q:.2f} = {SEP_MULT} x NF_Q; "
        f"the measured check is C3 KNOWN-BAD on the C4 ISOLATION-pair CI upper"
    ]
    for gid, n in (("A2", p.items), ("B4", p.items)):
        nf = noise_floor(n)
        parts: list[str] = []
        for s_sup in PLANT_SUPPORTED_SHARES:
            pct = plant_pct(nf, s_sup)
            parts.append(
                f"s={s_sup}: "
                + ("NO READING (plant above max)" if pct is None else f"plant={pct}%")
            )
        out.append(
            f"sizing plant {gid}: provisional floor={nf:.2f} points at n_items={n} (AQ floor as proxy until C4) "
            f"-> smallest plant with s x plant > {SEP_MULT} x floor, s = real supported share: "
            + "; ".join(parts)
            + f" (min {PLANT_MIN_PCT}%, max {PLANT_MAX_PCT}%; the card sets it after C4 from s_C4)"
        )
    return out


def report(p: Proposal) -> list[str]:
    fu_total = sum(p.follow_up_counts.values())
    min_type = min(p.follow_up_counts.values())
    return [
        f"sizing inputs: NF_REF={NF_REF} at N_REF={N_REF} (kmeval generate r3 judge-inclusive, all languages); "
        f"SEP_MULT={SEP_MULT}; POOLED_T_MAX={POOLED_T_MAX}; LANG_T_MAX={LANG_T_MAX}; OVERDRAW={OVERDRAW}",
        f"sizing min items pooled: {min_items(POOLED_T_MAX)} (threshold <= {POOLED_T_MAX})",
        f"sizing min items per language: {min_items(LANG_T_MAX)} (threshold <= {LANG_T_MAX})",
        f"sizing proposal per_language={p.per_language} items={p.items} turns_per_item={TURNS_PER_ITEM} "
        f"turns={p.items * TURNS_PER_ITEM} follow_up_turns={fu_total} draw_per_language={p.draw_per_language}",
        f"sizing provisional pooled noise floor at n_items={p.items}: {p.pooled_floor:.2f}",
        f"sizing provisional must-separate threshold pooled: {p.pooled_threshold:.2f} points",
        f"sizing provisional per-language noise floor at n_items={p.per_language}: {p.language_floor:.2f}",
        f"sizing provisional must-separate threshold per language: {p.language_threshold:.2f} points",
        "sizing follow-up type counts: "
        + " ".join(f"{k}={v}" for k, v in p.follow_up_counts.items()),
        f"sizing smallest follow-up type count: {min_type} (Wilson half-width at p=0.8: "
        f"{wilson_half_width(0.8, min_type):.3f})",
        "sizing turn kind composition: " + " ".join(f"{k}={v}" for k, v in p.kind_counts.items()),
        f"sizing card B consolidations={p.items} corrections={p.corrections} (Wilson half-width at p=0.9: "
        f"{wilson_half_width(0.9, p.corrections):.3f})",
        *(
            f"sizing class {name} ({'+'.join(CLASSES[name])}): items={p.class_items[name]} "
            f"turns={p.class_turns[name]} provisional floor={noise_floor(p.class_items[name]):.2f} "
            f"threshold={threshold(p.class_items[name]):.2f} points"
            for name in CLASSES
        ),
        *d_arm_lines(p),
        *mean_gate_lines(p),
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="convask pack sizing (counts only)")
    ap.parse_args(argv)
    for line in report(propose()):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
