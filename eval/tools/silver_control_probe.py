#!/usr/bin/env python
"""OI-192 §5(c) — the CONSTRUCT-VALIDITY probe for the matched-control promotion rule.

D-IMPL-246 (owner, session 70) requires, for every gated bar, *"its ceiling/floor under the
arms' REAL emissions, computed from frozen logs by a committed script, never assumed"*. This is
that script for ``silver-matched-control-v1``, and it is deliberately a SEPARATE tool from
``silver_strata_score.py``: the scorer resolves ONE control (the shipped rule's), while a
construct reading has to show what the OTHER candidate rules would have said, or "the shipped
rule decides two cells" is a claim nobody can check.

**FIVE variants, and the fifth IS the shipped rule** (review B1(e) — without it (c) would be
computed for a rule nobody registers):

1. **self-INCLUSIVE matched** — shows self-comparison is arithmetically un-failable. This is not
   a hypothetical: it reads d = +0.0000 on BOTH metrics for ``standard/en``, which is what makes
   ``resolve_controls``' self-exclusion a mechanism rather than a preference.
2. **self-exclusive matched, median pool INCLUDING exempt** — the pool ruling O2 rejected.
   ⚠ **Recorded deviation from the plan's §5(c) Finding 3 table**, which gives this variant
   ``standard/en`` control 0.5296 / d = −0.0388. That is the median of
   ``{html/en, html/ru, standard/en}`` — i.e. computed SELF-INCLUSIVE — while the variant is
   *named* self-exclusive. This probe applies self-exclusion uniformly, so the pool is
   ``{html/en, html/ru}`` and the (even-pool) median is 0.5416, d = −0.0508. The VERDICT is the
   same (PASS either way) and the RULED variant 5 is unaffected; the discrepancy is confined to
   a variant the owner rejected and is recorded rather than reconciled by changing a number.
3. **self-exclusive matched, median pool EXCLUDING exempt** — Rev 1/Rev 2's drafted branch.
4. **the rejected guard** (`< 2` siblings ⇒ no FAIL written) — kept for the record only, because
   the owner rejected it and the record should say what it would have done.
5. **THE RULED BRANCH** — html/other with `< 2` powered siblings ⇒ the claim-eligible median
   (ruling 8). Byte-for-byte the shipped resolution: it CALLS
   ``silver_strata_score.resolve_controls`` rather than re-implementing it, so this variant
   cannot drift from the rule it is supposed to characterise.

**ZERO database, model or network contact, and the rule is NEVER registered.** The probe reads a
``scores.json`` produced by the committed scorer over a frozen pack and does arithmetic. It
imports ``km.claims.silver_promote`` only for the constants and ``matched_control_bar`` — a
promotion cannot be written from here, by construction.

Usage::

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/silver_control_probe.py \\
        --scores <scores.json> --out eval/reports/session-78/oi-192/control-probe

writes ``<out>.json`` and ``<out>.md``.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import silver_strata_score as sss  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]

VARIANTS = (
    "1-self-inclusive-matched",
    "2-median-includes-exempt",
    "3-median-excludes-exempt",
    "4-rejected-guard",
    "5-RULED",
)


def _finite(x: Any) -> bool:
    return isinstance(x, int | float) and not isinstance(x, bool) and math.isfinite(x)


def _resolve_variant(
    variant: str, scores: dict[str, Any], first_class: set[str], metrics: tuple[str, ...]
) -> dict[str, dict[str, Any]]:
    """The control per cell under ONE variant. Variant 5 delegates to the shipped resolver."""
    from km.claims.silver_promote import FRAME_LABELS, MIN_CELL_N
    from km.claims.strata import EXEMPT_SOURCE_TYPES

    if variant == "5-RULED":
        return sss.resolve_controls(scores)

    cells = scores["cells"]
    powered_fc = {
        k
        for k, c in cells.items()
        if c["language"] in first_class and sss._powered(c, MIN_CELL_N, metrics)
    }

    out: dict[str, dict[str, Any]] = {}
    for key in sorted(cells):
        t = cells[key]
        if t["language"] in FRAME_LABELS:
            continue
        self_inclusive = variant == "1-self-inclusive-matched"
        matched = sorted(
            k
            for k in powered_fc
            if cells[k]["source_type"] == t["source_type"] and (self_inclusive or k != key)
        )
        exempt_target = t["source_type"] in EXEMPT_SOURCE_TYPES

        guard = False
        if variant == "4-rejected-guard" and exempt_target and len(matched) < 2:
            # The REJECTED shape: keep the like-for-like comparison but forbid writing a FAIL.
            # Its fatal property, which is why the owner rejected it: under two siblings it can
            # never write a FAIL, so bar 2 has NO failing direction on any realistic pack.
            guard = True

        if matched:
            pool, branch = matched, "A-matched"
        else:
            pool = sorted(
                k
                for k in powered_fc
                if (self_inclusive or k != key)
                and (
                    variant == "2-median-includes-exempt"
                    or cells[k]["source_type"] not in EXEMPT_SOURCE_TYPES
                )
            )
            branch = "B-median"
        if not pool:
            out[key] = {"skip": "no-control", "control_branch": branch}
            continue
        if branch == "A-matched":
            winner = min(pool, key=lambda k: sss._rank_key(cells[k]))
            control = {m: float(cells[winner][m]) for m in metrics}
            control_cell = winner
        else:
            control = {m: statistics.median([float(cells[k][m]) for k in pool]) for m in metrics}
            control_cell = None
        out[key] = {
            "control_branch": branch,
            "control_cell": control_cell,
            "control": control,
            "control_pool": pool,
            "control_pool_n": len(pool),
            "fail_suppressed_by_guard": guard,
        }
    return out


def probe(scores: dict[str, Any]) -> dict[str, Any]:
    """Every variant's reading for every cell — report-only, from frozen numbers."""
    from km.claims.silver_promote import (
        MIN_CELL_N,
        MIN_CONTROL_POOL_FOR_FAIL_MATCHED,
        MIN_CONTROL_POOL_FOR_FAIL_MEDIAN,
        PROMOTION_DELTA,
        PROMOTION_METRICS,
        matched_control_bar,
        min_control_pool_for_fail,
    )
    from km.common.lang import first_class

    fc = set(first_class())
    cells = scores["cells"]
    result: dict[str, Any] = {
        "pack": scores.get("pack"),
        "pack_sha256": scores.get("pack_sha256"),
        "delta": PROMOTION_DELTA,
        "min_cell_n": MIN_CELL_N,
        "min_control_pool_for_fail": {
            "matched": MIN_CONTROL_POOL_FOR_FAIL_MATCHED,
            "median": MIN_CONTROL_POOL_FOR_FAIL_MEDIAN,
        },
        "first_class": sorted(fc),
        "metrics": list(PROMOTION_METRICS),
        "variants": {},
    }
    for variant in VARIANTS:
        controls = _resolve_variant(variant, scores, fc, PROMOTION_METRICS)
        readings: dict[str, Any] = {}
        for key in sorted(cells):
            c = cells[key]
            ctl = controls.get(key)
            if ctl is None:
                readings[key] = {"verdict": "not-a-target", "why": "frame label"}
                continue
            if ctl.get("skip"):
                readings[key] = {"verdict": "REFUSED", "why": ctl["skip"]}
                continue
            powered = sss._powered(c, MIN_CELL_N, PROMOTION_METRICS)
            per_metric = {}
            for m in PROMOTION_METRICS:
                if not _finite(c.get(m)):
                    continue
                measured = float(c[m])
                control = float(ctl["control"][m])
                bar = matched_control_bar({"control": control})
                assert bar is not None
                per_metric[m] = {
                    "measured": round(measured, 4),
                    "control": round(control, 4),
                    "bar": round(bar, 4),
                    "d": round(measured - control, 4),
                    "margin": round(measured - bar, 4),
                    "passing": measured >= bar,
                }
            fails = [m for m, r in per_metric.items() if not r["passing"]]
            if not powered:
                verdict = "under-powered (information only — never written)"
            elif fails and ctl.get("fail_suppressed_by_guard"):
                verdict = "FAIL suppressed by the rejected guard"
            elif fails and ctl["control_pool_n"] < min_control_pool_for_fail(ctl["control_branch"]):
                verdict = "FAIL report-only (P1)"
            elif fails:
                verdict = "FAIL"
            else:
                verdict = "LIT"
            readings[key] = {
                "verdict": verdict,
                "powered": powered,
                "control_branch": ctl["control_branch"],
                "control_cell": ctl["control_cell"],
                "control_pool": ctl["control_pool"],
                "control_pool_n": ctl["control_pool_n"],
                "metrics": per_metric,
            }
        result["variants"][variant] = readings
    return result


def _fmt(v: Any, spec: str = ".4f") -> str:
    return "-" if v is None else format(v, spec)


def render_markdown(result: dict[str, Any]) -> str:
    lines = [
        "# OI-192 §5(c) — the matched-control probe, over the frozen pack",
        "",
        f"Pack `{result['pack']}` (silver sha `{result['pack_sha256'][:12]}…`), "
        f"δ = {result['delta']}, n >= {result['min_cell_n']} on BOTH denominators, "
        f"first-class = {result['first_class']}.",
        "",
        "Report-only. No database, no model, no network, and the rule is never registered.",
        "",
    ]
    for variant, readings in result["variants"].items():
        lines += [f"## variant {variant}", ""]
        lines += [
            "| cell | metric | measured | control | bar | d | margin | verdict | branch | pool |",
            "|---|---|---:|---:|---:|---:|---:|---|---|---:|",
        ]
        for cell, r in readings.items():
            if not r.get("metrics"):
                lines.append(
                    f"| {cell} | — | — | — | — | — | — | {r['verdict']} | "
                    f"{r.get('control_branch', '—')} | — |"
                )
                continue
            for m, mr in r["metrics"].items():
                lines.append(
                    f"| {cell} | `{m}` | {_fmt(mr['measured'])} | {_fmt(mr['control'])} | "
                    f"{_fmt(mr['bar'])} | {mr['d']:+.4f} | {mr['margin']:+.4f} | "
                    f"{'PASS' if mr['passing'] else 'FAIL'} ({r['verdict']}) | "
                    f"{r['control_branch']} | {r['control_pool_n']} |"
                )
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--scores", required=True, help="a scores.json written by silver_strata_score")
    ap.add_argument("--out", required=True, help="output stem; .json and .md are written")
    args = ap.parse_args(argv)

    scores = json.loads(Path(args.scores).read_text(encoding="utf-8"))
    result = probe(scores)
    stem = Path(args.out)
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.with_suffix(".json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    stem.with_suffix(".md").write_text(render_markdown(result) + "\n", encoding="utf-8")

    ruled = result["variants"]["5-RULED"]
    written = {k: v for k, v in ruled.items() if v.get("powered") and v.get("metrics")}
    print(f"variants: {', '.join(result['variants'])}")
    for cell, r in written.items():
        for m, mr in r["metrics"].items():
            print(
                f"RULED  {cell:14s} {m:22s} measured={mr['measured']:.4f} "
                f"control={mr['control']:.4f} bar={mr['bar']:.4f} d={mr['d']:+.4f} "
                f"margin={mr['margin']:+.4f}  {r['verdict']}"
            )
    margins = [mr["margin"] for r in written.values() for mr in r["metrics"].values()]
    if margins:
        print(f"smallest margin under the RULED branch: {min(margins):.4f}")
    print(f"wrote {stem.with_suffix('.json')} and {stem.with_suffix('.md')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
