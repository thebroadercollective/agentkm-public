"""The reading rule of the labelled figure census (rater round 9; design: CENSUS-DESIGN.md, section 5; card:
eval/reports/session-142/lanes/d3-census/TEST-CARD-R9-figure-census.md).

    python -m d3census.figure_score score --key <figure-sample.jsonl> --frame <figure-frame.jsonl> \
        --labels-a <sheet of labeller A> --labels-b <sheet of labeller B> --bar <share> --out <file>
    python -m d3census.figure_score simulate --frame-sizes '<json>' --accepted-shares 0.02 0.40 ... \
        --withheld-share 0.9 --bar <share> --reps 2000 --seed 142 --out <file>

The question the census answers: of the figure crops the OCR figure call is spent on, what share shows no printed
text that carries information (a labeller's ``furniture`` or ``no_text``)? That share is the most a gate before the
call could ever skip. The sample is stratified and far from proportional (120 of the accepted figures, at most 48 of each
withheld stratum), so the share is DESIGN-WEIGHTED: each stratum's share counts with the stratum's size in the frame,
and its bounds are one-sided 95 % Wilson bounds at the Kish effective sample size.

The rule, whole:
    NO READING   fewer than 80 % of the sampled crops carry a valid label from both labellers; or the two labellers
                 put a crop in the same CLASS on fewer than 90 % of the crops both labelled; or the accepted stratum has no
                 agreed, readable crop; or the bounds lie on both sides of the bar
    PASS         the lower bound of the weighted skippable share is at or above the bar
    FAIL         the upper bound of the weighted skippable share is below the bar

The labellers are compared on the CLASS of their label: skippable (``furniture`` or ``no_text``, either one — the two
need not match each other on which), ``information``, ``unreadable``. Only crops whose class both labellers agree on
enter a share; a disputed crop is counted and left out, an agreed ``unreadable`` crop is counted and left out. The
exact-label agreement (the four labels as written) is printed beside it and enters no verdict. No path, no document and no label text other than the four label codes
is printed. No model is called.
"""

from __future__ import annotations

import argparse
import json
import math
import random
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from km.common.jsonl import read_jsonl

from .figures_frame import SAMPLE

__all__ = ["LABELS", "Reading", "StratumReading", "main", "render", "score", "simulate", "wilson"]

LABELS = ("information", "furniture", "no_text", "unreadable")
SKIPPABLE = frozenset({"furniture", "no_text"})
#: the class a label is compared on: the two skippable labels are one class (review r2, finding 1)
CLASS = {
    "information": "information",
    "furniture": "skippable",
    "no_text": "skippable",
    "unreadable": "unreadable",
}
MIN_LABELLED = 0.80
MIN_AGREEMENT = 0.90
#: one-sided 95 % (the convention of the d3 cards' gate tables)
Z = 1.6448536269514722


def wilson(k: float, n: float, z: float = Z) -> tuple[float, float]:
    """The Wilson bounds of a share ``k / n`` (``n`` may be an effective, non-integer size)."""
    if n <= 0:
        return 0.0, 1.0
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


@dataclass(frozen=True)
class StratumReading:
    n: int
    skippable: int
    information: int
    unreadable: int
    disputed: int
    needs_text: int
    lo: float
    hi: float


@dataclass(frozen=True)
class Reading:
    verdict: str
    reason: str
    bar: float
    sampled: int
    both: int
    missing: int
    malformed: int
    agreement: float
    exact_agreement: float
    weighted_share: float
    n_eff: float
    lo: float
    hi: float
    strata: dict[str, StratumReading]


def _sheet(rows: Sequence[object]) -> tuple[dict[str, tuple[str, bool | None]], set[str], int]:
    """One labeller's sheet: the valid labels by crop, the crops whose row is malformed, and the malformed rows."""
    out: dict[str, tuple[str, bool | None]] = {}
    bad: set[str] = set()
    malformed = 0
    for r in rows:
        if not isinstance(r, dict) or not isinstance(r.get("crop_id"), str):
            malformed += 1
            continue
        if r.get("label") not in LABELS:
            malformed += 1
            bad.add(r["crop_id"])
            continue
        needs = r.get("needs_text")
        out[r["crop_id"]] = (r["label"], needs if isinstance(needs, bool) else None)
    return out, bad, malformed


def score(
    key: Sequence[Mapping[str, object]],
    labels_a: Sequence[object],
    labels_b: Sequence[object],
    *,
    sizes: Mapping[str, int],
    bar: float,
) -> Reading:
    if not 0.0 < bar < 1.0:
        raise ValueError(f"the bar is a share strictly between 0 and 1 (got {bar!r})")
    a, bad_ids_a, bad_a = _sheet(labels_a)
    b, bad_ids_b, bad_b = _sheet(labels_b)
    bad_ids = bad_ids_a | bad_ids_b
    both = same = exact = missing = 0
    cells: dict[str, Counter[str]] = {}
    for row in key:
        cid, stratum = str(row["crop_id"]), str(row["stratum"])
        cell = cells.setdefault(stratum, Counter())
        if cid not in a or cid not in b:
            missing += int(cid not in bad_ids)  # a crop with a malformed row is counted there, once
            continue
        both += 1
        (la, na), (lb, nb) = a[cid], b[cid]
        exact += int(la == lb)
        if CLASS[la] != CLASS[lb]:
            cell["disputed"] += 1
            continue
        same += 1
        if CLASS[la] == "unreadable":
            cell["unreadable"] += 1
            continue
        cell["n"] += 1
        cell["skippable"] += int(CLASS[la] == "skippable")
        cell["information"] += int(CLASS[la] == "information")
        cell["needs_text"] += int(na is True and nb is True)
    malformed = bad_a + bad_b
    strata = {
        s: StratumReading(
            c["n"],
            c["skippable"],
            c["information"],
            c["unreadable"],
            c["disputed"],
            c["needs_text"],
            *wilson(c["skippable"], c["n"]),
        )
        for s, c in sorted(cells.items())
    }
    used = {s: r for s, r in strata.items() if r.n > 0 and sizes.get(s, 0) > 0}
    total = sum(sizes[s] for s in used)
    share = sum(sizes[s] * r.skippable / r.n for s, r in used.items()) / total if total else 0.0
    n_eff = total * total / sum(sizes[s] ** 2 / r.n for s, r in used.items()) if total else 0.0
    lo, hi = wilson(share * n_eff, n_eff)
    agreement = same / both if both else 0.0
    exact_agreement = exact / both if both else 0.0
    sampled = len(key)
    if sampled == 0 or both / sampled < MIN_LABELLED:
        verdict, reason = (
            "NO READING",
            f"labelled by both on {both} of {sampled} sampled crops, below {MIN_LABELLED}",
        )
    elif agreement < MIN_AGREEMENT:
        verdict, reason = (
            "NO READING",
            f"labeller class agreement {agreement:.4f} below {MIN_AGREEMENT}",
        )
    elif "accepted" not in used:
        verdict, reason = "NO READING", "the accepted stratum has no agreed, readable crop"
    elif lo >= bar:
        verdict, reason = "PASS", f"lower bound {lo:.4f} at or above the bar {bar}"
    elif hi < bar:
        verdict, reason = "FAIL", f"upper bound {hi:.4f} below the bar {bar}"
    else:
        verdict, reason = (
            "NO READING",
            f"the bounds {lo:.4f} .. {hi:.4f} lie on both sides of the bar {bar}",
        )
    return Reading(
        verdict,
        reason,
        bar,
        sampled,
        both,
        missing,
        malformed,
        agreement,
        exact_agreement,
        share,
        n_eff,
        lo,
        hi,
        strata,
    )


def render(r: Reading) -> list[str]:
    lines = [
        f"figure-census labels | sampled {r.sampled} labelled by both {r.both} missing from a sheet {r.missing} "
        f"malformed label rows {r.malformed} class agreement {r.agreement:.4f} (floor {MIN_AGREEMENT}; skippable / "
        f"information / unreadable) exact-label agreement {r.exact_agreement:.4f} (report only)"
    ]
    for s, x in r.strata.items():
        lines.append(
            f"figure-census stratum {s} | agreed readable {x.n} skippable {x.skippable} information "
            f"{x.information} both say a reader needs its text {x.needs_text} agreed unreadable {x.unreadable} "
            f"disputed {x.disputed} skippable share bounds {x.lo:.4f} .. {x.hi:.4f}"
        )
    lines.append(
        f"figure-census weighted skippable share | {r.weighted_share:.4f} at effective n {r.n_eff:.1f}, one-sided "
        f"95 % bounds {r.lo:.4f} .. {r.hi:.4f}, bar {r.bar}"
    )
    lines.append(f"figure-census verdict | {r.verdict} ({r.reason})")
    return lines


def simulate(
    sizes: Mapping[str, int],
    *,
    accepted_share: float,
    withheld_share: float,
    bar: float,
    reps: int,
    seed: int,
    noise: float = 0.0,
    sample: Mapping[str, int] = SAMPLE,
) -> dict[str, int]:
    """The verdict of ``reps`` simulated rounds: each sampled crop is skippable with its stratum's true share, and
    each labeller independently mislabels a crop with probability ``noise``. Seeded; the WHOLE rule is applied."""
    rng = random.Random(seed)
    out: Counter[str] = Counter({"PASS": 0, "FAIL": 0, "NO READING": 0})
    key = [{"crop_id": f"{s}-{i}", "stratum": s} for s, n in sample.items() for i in range(n)]
    for _ in range(reps):
        sheets: tuple[list[dict[str, object]], list[dict[str, object]]] = ([], [])
        for row in key:
            p = accepted_share if row["stratum"] == "accepted" else withheld_share
            truth = rng.random() < p
            for sheet in sheets:
                seen = truth if rng.random() >= noise else not truth
                label = "no_text" if seen else "information"
                sheet.append({"crop_id": row["crop_id"], "label": label, "needs_text": not seen})
        out[score(key, sheets[0], sheets[1], sizes=sizes, bar=bar).verdict] += 1
    return dict(out)


def _frame_sizes(path: Path) -> dict[str, int]:
    by: Counter[str] = Counter()
    for r in read_jsonl(path):
        if isinstance(r, dict) and isinstance(r.get("stratum"), str):
            by[r["stratum"]] += 1
    return dict(by)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sc = sub.add_parser("score")
    sc.add_argument("--key", type=Path, required=True)
    sc.add_argument("--frame", type=Path, required=True)
    sc.add_argument("--labels-a", type=Path, required=True)
    sc.add_argument("--labels-b", type=Path, required=True)
    sc.add_argument("--bar", type=float, required=True)
    sc.add_argument("--out", type=Path, required=True)
    sm = sub.add_parser("simulate")
    sm.add_argument(
        "--frame-sizes", required=True, help="a JSON object: stratum -> figures in the frame"
    )
    sm.add_argument("--accepted-shares", type=float, nargs="+", required=True)
    sm.add_argument("--withheld-share", type=float, required=True)
    sm.add_argument("--noise", type=float, default=0.0)
    sm.add_argument(
        "--sample", help="a JSON object: stratum -> crops drawn (default: the design's sample)"
    )
    sm.add_argument("--bar", type=float, required=True)
    sm.add_argument("--reps", type=int, default=2000)
    sm.add_argument("--seed", type=int, default=142)
    sm.add_argument("--out", type=Path, required=True)
    ns = ap.parse_args(argv)
    out = ns.out.resolve()  # the output path is resolved before anything else
    if ns.cmd == "score":
        key = [r for r in read_jsonl(ns.key) if isinstance(r, dict)]
        reading = score(
            key,
            read_jsonl(ns.labels_a),
            read_jsonl(ns.labels_b),
            sizes=_frame_sizes(ns.frame),
            bar=ns.bar,
        )
        lines = render(reading)
    else:
        sizes = {str(k): int(v) for k, v in json.loads(ns.frame_sizes).items()}
        sample = (
            {str(k): int(v) for k, v in json.loads(ns.sample).items()}
            if ns.sample
            else dict(SAMPLE)
        )
        lines = [
            f"figure-census sim frame | {json.dumps(dict(sorted(sizes.items())))} sample "
            f"{json.dumps(sample)} bar {ns.bar} reps {ns.reps} seed {ns.seed} labeller noise {ns.noise} withheld "
            f"share {ns.withheld_share}"
        ]
        total = sum(sizes.values())
        for i, share in enumerate(ns.accepted_shares):
            got = simulate(
                sizes,
                accepted_share=share,
                withheld_share=ns.withheld_share,
                bar=ns.bar,
                reps=ns.reps,
                seed=ns.seed + i,
                noise=ns.noise,
                sample=sample,
            )
            truth = (
                sizes.get("accepted", 0) * share
                + (total - sizes.get("accepted", 0)) * ns.withheld_share
            ) / total
            expected = "PASS" if truth >= ns.bar else "FAIL"
            lines.append(
                f"figure-census sim accepted_share={share:.2f} true_weighted_share={truth:.4f} | expected="
                f"{expected} p_same={got[expected] / ns.reps:.4f} verdicts {json.dumps(got)}"
            )
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("FIGURE-CENSUS-DONE", len(lines), "lines")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
