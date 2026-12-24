#!/usr/bin/env python3
"""Attribute name-shape lint CALIBRATION — the evidence gate for born-canonical mints.

Session-39 Package 1 §3.1. ``km.claims.attribute_lint`` decides which attribute mints become
canonical vocabulary with no human in the loop. Its caps are module constants, and a constant
that has never been measured against real vocabulary is a guess. This tool is the measurement:
it streams EVERY ``km.attributes.canonical_name`` (all statuses) through the production lint
function — imported, never re-implemented (the OI-207 lesson) — and reports the fail rate per
rule per status stratum.

The pre-registered acceptance band (the flip gate for the lint, plan §3.1):

* fail rate on the **canonical** stratum ∈ **[0.1%, 2.0%]**. Ceiling: canonical names are
  overwhelmingly real vocabulary, and a lint failing >2% of it recreates the proposal queue it
  exists to retire (~42 mints/doc × 100 docs/week × 2% ≈ 84 items/week, already the top of
  tolerable). Floor: a lint that fails ~nothing is not screening.
* fail rate on the **suppressed** stratum ≥ fail rate on canonical. Suppressed names are
  REJECTS — the lint should fire MORE there, or the rules are aimed wrong.
* hand judgement, by the implementer, on the sampled fails/passes this tool writes out:
  ≥60% of 50 random canonical FAILS junk-or-defensible-divert; ≤5% of 50 random canonical
  PASSES obvious junk.

Out of band → adjust the constants in ``attribute_lint.py``, document the change in the
report, re-run, re-judge.

Artifacts (``--out-dir``, default ``eval/reports/session-39``):

* ``attribute-lint-calibration.md`` — the report (bands verdict, per-stratum and per-rule
  rates, examples).
* ``attribute-lint-calibration.json`` — the same numbers, machine-readable.
* ``attribute-lint-fails.jsonl`` — every failing name keyed by the name STRING plus its
  status and flags. Keyed by content, not by ``attribute_id``: contract §1.4 —
  the dev corpus is reset-bound, and a report full of dead UUIDs measures nothing afterwards.
* ``attribute-lint-handjudge.md`` — the two pre-registered hand-judgement samples
  (50 canonical fails, 50 canonical passes), deterministic under ``--seed``.

OI-201 posture: production ``km`` is read while other work runs. ONE read-only transaction,
``SET LOCAL statement_timeout`` + a conservative ``work_mem``, the read-only posture PROVEN
(``SHOW transaction_read_only``) rather than asserted, server-side cursor streaming, and NO
vector column selected, grouped or ordered anywhere. The only read is
``SELECT canonical_name, status FROM km.attributes`` — two narrow columns, one seq scan.

Usage::

    KM_DATABASE_URL=... python eval/tools/attribute_lint_calibration.py
    KM_DATABASE_URL=... python eval/tools/attribute_lint_calibration.py --out-dir /tmp/cal
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "src"))

from km.claims.attribute_lint import (  # noqa: E402
    MAX_CHARS,
    MAX_WORDS,
    lint_attribute_name,
)

#: Statuses reported as their own stratum, in report order. Anything else lands in 'other'.
STRATA = ("canonical", "proposed", "suppressed", "merged")

#: Pre-registered acceptance band on the canonical stratum (plan §3.1).
CANONICAL_FAIL_MIN = 0.001
CANONICAL_FAIL_MAX = 0.020

#: How many example fails per rule the report carries.
EXAMPLES_PER_RULE = 20

#: Hand-judgement sample sizes (plan §3.1).
HANDJUDGE_N = 50


def measure(rows: list[tuple[str, str]]) -> dict[str, Any]:
    """Apply the lint to ``(canonical_name, status)`` rows. PURE — unit-testable without a DB."""
    totals: Counter[str] = Counter()
    fails: Counter[str] = Counter()
    per_rule: dict[str, Counter[str]] = defaultdict(Counter)
    examples: dict[str, list[dict[str, Any]]] = defaultdict(list)
    fail_rows: list[dict[str, Any]] = []

    for name, status in rows:
        stratum = status if status in STRATA else "other"
        totals[stratum] += 1
        totals["ALL"] += 1
        res = lint_attribute_name(name, None)
        if res.ok:
            continue
        fails[stratum] += 1
        fails["ALL"] += 1
        fail_rows.append({"canonical_name": name, "status": status, "flags": list(res.flags)})
        for flag in res.flags:
            per_rule[flag][stratum] += 1
            per_rule[flag]["ALL"] += 1
            if len(examples[flag]) < EXAMPLES_PER_RULE:
                examples[flag].append({"canonical_name": name, "status": status})

    def rate(num: int, den: int) -> float:
        return (num / den) if den else 0.0

    return {
        "totals": dict(totals),
        "fails": dict(fails),
        "fail_rate": {k: rate(fails.get(k, 0), v) for k, v in totals.items()},
        "per_rule": {flag: dict(c) for flag, c in sorted(per_rule.items())},
        "per_rule_rate": {
            flag: {k: rate(v, totals.get(k, 0)) for k, v in c.items()}
            for flag, c in sorted(per_rule.items())
        },
        "examples": {flag: examples[flag] for flag in sorted(examples)},
        "fail_rows": fail_rows,
    }


def verdict(m: dict[str, Any]) -> dict[str, Any]:
    """Evaluate the pre-registered band. Returns the three checks + the overall pass."""
    canon = m["fail_rate"].get("canonical", 0.0)
    supp = m["fail_rate"].get("suppressed", 0.0)
    in_band = CANONICAL_FAIL_MIN <= canon <= CANONICAL_FAIL_MAX
    supp_higher = supp >= canon
    return {
        "canonical_fail_rate": canon,
        "suppressed_fail_rate": supp,
        "canonical_in_band": in_band,
        "band": [CANONICAL_FAIL_MIN, CANONICAL_FAIL_MAX],
        "suppressed_at_least_canonical": supp_higher,
        "automated_checks_pass": bool(in_band and supp_higher),
        "hand_judgement": "PENDING — see attribute-lint-handjudge.md (implementer fills in)",
    }


def render_report(m: dict[str, Any], v: dict[str, Any], meta: dict[str, Any]) -> str:
    def pct(x: float) -> str:
        return f"{100 * x:.3f}%"

    lines = [
        "# Attribute name-shape lint — calibration over the live registry",
        "",
        f"Generated {meta['generated_at']} against `{meta['database']}` "
        "(READ-ONLY, `transaction_read_only=on` proven not asserted). Tool: "
        "`eval/tools/attribute_lint_calibration.py`. Lint under test: "
        "`km.claims.attribute_lint` (imported, not re-implemented).",
        "",
        f"Constants at measurement time: `MAX_WORDS={MAX_WORDS}`, `MAX_CHARS={MAX_CHARS}`.",
        "",
        "## Verdict (pre-registered band, plan §3.1)",
        "",
        "| check | value | bound | result |",
        "|---|---|---|---|",
        f"| canonical fail rate | {pct(v['canonical_fail_rate'])} | "
        f"[{pct(CANONICAL_FAIL_MIN)}, {pct(CANONICAL_FAIL_MAX)}] | "
        f"{'PASS' if v['canonical_in_band'] else 'FAIL'} |",
        f"| suppressed fail rate ≥ canonical | {pct(v['suppressed_fail_rate'])} | "
        f"≥ {pct(v['canonical_fail_rate'])} | "
        f"{'PASS' if v['suppressed_at_least_canonical'] else 'FAIL'} |",
        f"| hand judgement (50 fails / 50 passes) | — | ≥60% / ≤5% | {v['hand_judgement']} |",
        "",
        f"**Automated checks: {'PASS' if v['automated_checks_pass'] else 'FAIL'}.** "
        "The hand-judgement leg is not automatable and is recorded in "
        "`attribute-lint-handjudge.md`; the lint is calibrated only when BOTH legs pass.",
        "",
        "## Fail rate by status stratum",
        "",
        "| stratum | rows | fails | fail rate |",
        "|---|---:|---:|---:|",
    ]
    for stratum in (*STRATA, "other", "ALL"):
        n = m["totals"].get(stratum, 0)
        if not n:
            continue
        lines.append(
            f"| {stratum} | {n:,} | {m['fails'].get(stratum, 0):,} | "
            f"{pct(m['fail_rate'].get(stratum, 0.0))} |"
        )
    lines += [
        "",
        "Rows may carry several flags, so the per-rule counts below sum to more than the",
        "fail counts above.",
        "",
        "## Fail rate by rule",
        "",
        "| rule | ALL | canonical | proposed | suppressed | merged |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for flag, counts in m["per_rule"].items():
        rates = m["per_rule_rate"][flag]
        cells = " | ".join(
            f"{counts.get(s, 0):,} ({pct(rates.get(s, 0.0))})"
            for s in ("ALL", "canonical", "proposed", "suppressed", "merged")
        )
        lines.append(f"| `{flag}` | {cells} |")
    lines += ["", f"## Examples (≤{EXAMPLES_PER_RULE} per rule)", ""]
    for flag, ex in m["examples"].items():
        lines.append(f"### `{flag}`")
        lines.append("")
        for e in ex:
            lines.append(f"- [{e['status']}] `{e['canonical_name']}`")
        lines.append("")
    lines += [
        "## Honest caveats",
        "",
        "1. **The substrate is dev-era testing data.** The owner directive of 2026-08-19 says",
        "   the DB's current contents are testing artifacts. They are legitimate as MEASUREMENT",
        "   substrate (these are real extractor outputs over the real corpus) and illegitimate",
        "   as a claim about production vocabulary quality.",
        "2. **The canonical stratum is not gold.** 107,493 of its adjudications came from the",
        "   `dev-llm-adjudication` campaign (CLAUDE.md invariant 3 deviation, D-IMPL-131), so",
        "   'canonical' means 'accepted by that campaign', not 'verified by a human'. That is",
        "   exactly why the hand-judgement leg exists and why it is not optional.",
        "3. **A shape lint cannot see semantics.** Every rule here is about the SHAPE of a name.",
        "   A perfectly-shaped but wrong predicate passes, by design; the collision probe, the",
        "   OI-130 merge lane and `km attributes suppress` are the lanes for that.",
        "",
    ]
    return "\n".join(lines) + "\n"


def render_handjudge(m: dict[str, Any], all_rows: list[tuple[str, str]], seed: int) -> str:
    rng = random.Random(seed)
    canon_fails = [r["canonical_name"] for r in m["fail_rows"] if r["status"] == "canonical"]
    fail_set = {r["canonical_name"] for r in m["fail_rows"]}
    canon_passes = [n for n, s in all_rows if s == "canonical" and n not in fail_set]
    fails = rng.sample(canon_fails, min(HANDJUDGE_N, len(canon_fails)))
    passes = rng.sample(canon_passes, min(HANDJUDGE_N, len(canon_passes)))
    flags_by_name = {r["canonical_name"]: r["flags"] for r in m["fail_rows"]}
    lines = [
        "# Attribute lint — hand-judgement samples (plan §3.1)",
        "",
        f"Deterministic under `--seed {seed}`. Judge each row and record the tally at the",
        "bottom; the calibration is not complete until both tallies are filled in.",
        "",
        f"## A. {len(fails)} random CANONICAL fails — target ≥60% junk-or-defensible-divert",
        "",
        "| # | flags | name | judgement (junk / defensible / WRONG-divert) |",
        "|---:|---|---|---|",
    ]
    for i, name in enumerate(fails, 1):
        lines.append(f"| {i} | {', '.join(flags_by_name.get(name, []))} | `{name}` |  |")
    lines += [
        "",
        f"## B. {len(passes)} random CANONICAL passes — target ≤5% obvious junk",
        "",
        "| # | name | judgement (fine / OBVIOUS JUNK) |",
        "|---:|---|---|",
    ]
    for i, name in enumerate(passes, 1):
        lines.append(f"| {i} | `{name}` |  |")
    lines += [
        "",
        "## Tally",
        "",
        f"- A: __/{len(fails)} junk-or-defensible-divert (target >= 60%)",
        f"- B: __/{len(passes)} obvious junk (target <= 5%)",
        "",
    ]
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--statement-timeout", default="120s")
    ap.add_argument("--work-mem", default="16MB")
    ap.add_argument(
        "--limit",
        type=int,
        default=0,
        help="cap rows read (0 = all). A cap makes the rates a SAMPLE — say so in the report.",
    )
    ap.add_argument("--seed", type=int, default=39, help="hand-judgement sample seed")
    ap.add_argument("--out-dir", default=str(_REPO_ROOT / "eval/reports/session-39"))
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    from km.common.db import get_engine

    sql = "SELECT canonical_name, status FROM km.attributes"
    if args.limit:
        sql += f" ORDER BY attribute_id LIMIT {int(args.limit)}"

    engine = get_engine()
    with engine.connect().execution_options(postgresql_readonly=True) as conn:
        with conn.begin():
            # OI-201: bound the cost inside the transaction and PROVE the read-only posture.
            conn.execute(text(f"SET LOCAL statement_timeout = '{args.statement_timeout}'"))
            conn.execute(text(f"SET LOCAL work_mem = '{args.work_mem}'"))
            ro = conn.execute(text("SHOW transaction_read_only")).scalar_one()
            if ro != "on":
                raise RuntimeError(f"refusing to run: transaction_read_only={ro!r}, expected 'on'")
            dbname = conn.execute(text("SELECT current_database()")).scalar_one()
            # Server-side cursor: two narrow text columns, streamed, never materialised
            # server-side as one result set.
            rows = [
                (r[0], r[1])
                for r in conn.execution_options(stream_results=True, yield_per=5000).execute(
                    text(sql)
                )
            ]

    m = measure(rows)
    v = verdict(m)
    meta = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "database": dbname,
        "read_only": True,
        "rows_read": len(rows),
        "row_limit": args.limit or None,
        "max_words": MAX_WORDS,
        "max_chars": MAX_CHARS,
        "seed": args.seed,
    }

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "attribute-lint-calibration.md").write_text(render_report(m, v, meta))
    (out / "attribute-lint-handjudge.md").write_text(render_handjudge(m, rows, args.seed))
    with (out / "attribute-lint-fails.jsonl").open("w") as fh:
        for row in m["fail_rows"]:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    payload = {k: v_ for k, v_ in m.items() if k != "fail_rows"}
    (out / "attribute-lint-calibration.json").write_text(
        json.dumps(
            {"meta": meta, "verdict": v, "measurement": payload}, indent=2, ensure_ascii=False
        )
    )

    print(f"read {len(rows):,} attribute names from {dbname}")
    print(
        f"canonical fail rate = {100 * v['canonical_fail_rate']:.3f}% "
        f"(band {100 * CANONICAL_FAIL_MIN:.1f}%–{100 * CANONICAL_FAIL_MAX:.1f}%) "
        f"-> {'PASS' if v['canonical_in_band'] else 'FAIL'}"
    )
    print(
        f"suppressed fail rate = {100 * v['suppressed_fail_rate']:.3f}% "
        f"-> {'PASS' if v['suppressed_at_least_canonical'] else 'FAIL'}"
    )
    print(f"artifacts in {out}")
    return 0 if v["automated_checks_pass"] else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
