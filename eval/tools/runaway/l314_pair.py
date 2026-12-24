"""L-314 pair reader (plan RUNAWAY section 2, R-122-42; OI-314 report-only): read the BEFORE and AFTER arms' raw logs
(``<run root>/L-314-OCR/raw.jsonl`` from eval/tools/oi433_arms.py --legs L-314) and print, per arm: OCR_RUNAWAY pages /
OCR'd pages, F6 retries, km-ocr-dots calls inside F6 retries, escalation completion tokens and client wall seconds (the
recorder's; the gateway ledger's busy_ms is the reading of record and is joined by the timeout plan, not here); the
per-page outcome TRANSITION table (runaway -> runaway / screened / clean, and the reverse); the exact McNemar test on the
discordant pages with a Clopper-Pearson interval; and the store-level EXTRAPOLATION (11 - delta) / 1,652, labelled so.
Byte parity is INVALID here (OI-69): a page can cut in one arm and not the other on the same code. Counts only.

    python eval/tools/runaway/l314_pair.py <BEFORE run root> <AFTER run root> [--store-pages 1652 --store-runaway 11]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any


def units(run_root: Path) -> dict[str, dict[str, Any]]:
    rows = [
        json.loads(x)
        for x in (run_root / "L-314-OCR" / "raw.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    ]
    return {r["page_id"]: r for r in rows if r.get("unit_id")}


def outcome(r: dict[str, Any]) -> str:
    if r.get("error_kind") or r.get("error"):
        return "error"
    if r.get("ocr_runaway"):
        return "screened" if r.get("ocr_escalation_screen") else "runaway"
    return "clean"


def arm_stats(us: dict[str, dict[str, Any]], escalate_budget: int = 8192) -> dict[str, Any]:
    f6 = dots_in_retry = esc_tokens = 0
    wall = 0.0
    for r in us.values():
        calls = r.get("calls") or []
        idx = next((i for i, c in enumerate(calls) if c.get("max_tokens") == escalate_budget), None)
        if idx is not None:
            f6 += 1
            retry = calls[idx:]
            dots_in_retry += sum(1 for c in retry if c.get("alias") == "km-ocr-dots")
            esc_tokens += sum(int(c.get("completion_tokens") or 0) for c in retry)
        wall += sum(float(c.get("wall_ms") or 0) for c in calls) / 1000
    oc = Counter(outcome(r) for r in us.values())
    return {
        "pages": len(us),
        "ocr_runaway_pages": oc["runaway"] + oc["screened"],
        "of_which_screened": oc["screened"],
        "errors": oc["error"],
        "f6_retries": f6,
        "dots_calls_inside_f6_retries": dots_in_retry,
        "retry_completion_tokens": esc_tokens,
        "client_wall_s": round(wall, 1),
    }


def mcnemar_exact(b: int, c: int) -> float:
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2**n
    return min(1.0, 2 * tail)


def clopper_pearson(x: int, n: int, alpha: float = 0.05) -> tuple[float, float]:
    """Exact binomial interval for x/n by bisection on the binomial CDF (no scipy)."""
    if n == 0:
        return (0.0, 1.0)

    def cdf(k: int, p: float) -> float:
        return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k + 1))

    def solve(f, lo: float = 0.0, hi: float = 1.0) -> float:
        for _ in range(80):
            mid = (lo + hi) / 2
            if f(mid):
                hi = mid
            else:
                lo = mid
        return (lo + hi) / 2

    lower = 0.0 if x == 0 else solve(lambda p: 1 - cdf(x - 1, p) >= alpha / 2)
    upper = 1.0 if x == n else solve(lambda p: cdf(x, p) <= alpha / 2)
    return round(lower, 4), round(upper, 4)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("before")
    ap.add_argument("after")
    ap.add_argument("--store-pages", type=int, default=1652)
    ap.add_argument("--store-runaway", type=int, default=11)
    args = ap.parse_args(argv)
    b_units, a_units = units(Path(args.before)), units(Path(args.after))
    common = sorted(set(b_units) & set(a_units))
    print("pages: before", len(b_units), "after", len(a_units), "paired", len(common))
    print("before", json.dumps(arm_stats({k: b_units[k] for k in common})))
    print("after ", json.dumps(arm_stats({k: a_units[k] for k in common})))
    trans = Counter((outcome(b_units[k]), outcome(a_units[k])) for k in common)
    print("transition (before -> after):")
    for (x, y), n in sorted(trans.items()):
        print(f"   {x} -> {y}: {n}")
    run_b = {k for k in common if outcome(b_units[k]) in ("runaway", "screened")}
    run_a = {k for k in common if outcome(a_units[k]) in ("runaway", "screened")}
    b_only, a_only = len(run_b - run_a), len(run_a - run_b)
    print(
        f"discordant: runaway BEFORE only {b_only}, AFTER only {a_only}; exact McNemar p = {mcnemar_exact(b_only, a_only):.4g}"
    )
    print(
        "share of discordant pages that improved, Clopper-Pearson 95%:",
        clopper_pearson(b_only, b_only + a_only),
    )
    delta = len(run_b) - len(run_a)
    print(
        f"EXTRAPOLATION (labelled): store runaway rate ({args.store_runaway} - {delta}) / {args.store_pages} = "
        f"{(args.store_runaway - delta) / args.store_pages:.5f} (before {args.store_runaway / args.store_pages:.5f})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
