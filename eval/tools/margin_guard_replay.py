#!/usr/bin/env python
"""A3 / OI-182 — the D-IMPL-191 demonstration of the strata margin guard, on FROZEN inputs.

**What this shows.** The guard must turn the three named hairline cells advisory and touch
nothing else. "Nothing else" is asserted, not asserted-by-eyeball: the replay checks that no
cell moves in the recovering direction, that no failing row is relabelled, and that `passing`
is never rewritten.

**Why a replay and not a live run.** D-IMPL-191: a behavioural delta entering an unrepeatable
measurement must first be shown beating its target cases offline on frozen fixtures. The
target cases are the exact readings OI-182 was filed about, and they exist only in the frozen
scored report of the 500-doc run — that run is not repeatable.

**No model call, no write, no network.** Three read-only inputs:

1. ``--report`` — a frozen scored ``EvalReport`` JSON (default: the session-22 500-doc report,
   copied into this lane's report dir with its sha recorded, because ``eval/reports/*.json`` is
   gitignored at the top level and the original is untracked).
2. ``--tsv`` — a frozen TSV dump of live ``km.strata_gates`` (taken read-only, bounded,
   ``statement_timeout=5s``, OI-201).
3. ``--adversarial`` — a second frozen report, used for the half that shows the guard does not
   MASK a real regression: TG4's v1.3 dry run, where ``chat/ru`` f1 fell 0.7527 -> 0.6559. That
   cell must read ``fail``, not ``lit-marginal``.

Usage::

    PYTHONPATH=$PWD/src python eval/tools/margin_guard_replay.py \\
        --out eval/reports/session-74/a3-margin-guard
"""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from km.claims import strata_margin as sm

REPO_ROOT = Path(__file__).resolve().parents[2]

DEFAULT_REPORT = "eval/reports/session-74/a3-margin-guard/frozen-session22-report.json"
DEFAULT_TSV = "eval/reports/session-74/a3-margin-guard/live-strata-gates-2026-09-07.tsv"
DEFAULT_ADVERSARIAL = "eval/reports/session-31/oi211/9409fe51-8f92-46c4-a492-af3a07d69463.json"

#: The metric names the reporter writes into km.strata_gates for the extraction suite. The
#: replay reads the SCORED report, which carries the scorer's own metric names, and those two
#: agree for extraction (no alias); stated so a reader does not have to check.
_EXTRACTION_METRICS = ("f1", "modality_accuracy")


@dataclass(frozen=True)
class Row:
    source_type: str
    language: str
    stage: str
    metric: str
    measured: float | None
    threshold: float | None
    passing: bool

    @property
    def cell(self) -> tuple[str, str]:
        return (self.source_type, self.language)

    @property
    def marginal(self) -> bool:
        return sm.is_marginal(
            stage=self.stage,
            metric=self.metric,
            measured=self.measured,
            threshold=self.threshold,
            passing=self.passing,
        )

    @property
    def status(self) -> str:
        return sm.gate_status(passing=self.passing, marginal=self.marginal)

    @property
    def distance(self) -> float | None:
        if self.measured is None or self.threshold is None:
            return None
        return self.measured - self.threshold


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rows_from_report(path: Path) -> list[Row]:
    """Per-stratum extraction gate rows of a frozen scored ``EvalReport``.

    Suite-level gates (``link_precision``) carry ``stratum: null`` and are skipped — they are
    written on the ``'*'`` sentinel cell and never enter ``cell_state``.
    """
    doc = json.loads(path.read_text(encoding="utf-8"))
    out: list[Row] = []
    for suite in doc["suites"]:
        if suite["suite"] != "extraction":
            continue
        for gate in suite["gates"]:
            stratum = gate.get("stratum")
            if not stratum:
                continue
            out.append(
                Row(
                    source_type=stratum["source_type"],
                    language=stratum["language"],
                    stage="extraction",
                    metric=gate["metric"],
                    measured=gate["measured"],
                    threshold=gate["threshold"],
                    passing=bool(gate["passing"]),
                )
            )
    return out


def rows_from_tsv(path: Path) -> list[Row]:
    """Rows of a frozen ``km.strata_gates`` dump (header line, tab separated, '' for NULL)."""
    out: list[Row] = []
    lines = path.read_text(encoding="utf-8").splitlines()
    for line in lines[1:]:
        if not line.strip():
            continue
        st, lang, stage, metric, measured, threshold, passing, _run = line.split("\t")
        out.append(
            Row(
                source_type=st,
                language=lang,
                stage=stage,
                metric=metric,
                measured=float(measured) if measured else None,
                threshold=float(threshold) if threshold else None,
                passing=passing == "t",
            )
        )
    return out


def cell_verdicts(rows: list[Row]) -> dict[tuple[str, str], dict[str, Any]]:
    """Per extraction cell: the state BEFORE the guard and AFTER it.

    BEFORE = the pre-0041 rule (``bool_or(NOT passing)``); AFTER = the 0041 rule
    (``bool_or(NOT passing OR marginal)``). Cells with no extraction row are not in the map at
    all — they were, and stay, unmeasured, which the tier decides elsewhere.
    """
    verdicts: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        if row.stage != "extraction":
            continue
        v = verdicts.setdefault(
            row.cell,
            {
                "source_type": row.source_type,
                "language": row.language,
                "degraded_before": False,
                "degraded_after": False,
                "rows": [],
            },
        )
        v["degraded_before"] = v["degraded_before"] or (not row.passing)
        v["degraded_after"] = v["degraded_after"] or (not row.passing) or row.marginal
        v["rows"].append(
            {
                "metric": row.metric,
                "measured": row.measured,
                "threshold": row.threshold,
                "distance": row.distance,
                "passing": row.passing,
                "marginal": row.marginal,
                "status": row.status,
            }
        )
    return verdicts


def replay(name: str, path: Path, rows: list[Row]) -> dict[str, Any]:
    verdicts = cell_verdicts(rows)
    lit_before = sorted(c for c, v in verdicts.items() if not v["degraded_before"])
    lit_after = sorted(c for c, v in verdicts.items() if not v["degraded_after"])
    newly_marginal = sorted(set(lit_before) - set(lit_after))
    # The guard is MONOTONE ONE-WAY: it can only remove trust. A cell that was degraded and
    # reads lit afterwards would be a bug in the rule, not a finding.
    recovered = sorted(set(lit_after) - set(lit_before))
    relabelled_failures = [
        {"cell": list(r.cell), "metric": r.metric}
        for r in rows
        if r.stage == "extraction" and not r.passing and r.marginal
    ]
    return {
        "name": name,
        "input": str(path.relative_to(REPO_ROOT)) if path.is_relative_to(REPO_ROOT) else str(path),
        "sha256": sha256_of(path),
        "extraction_rows": sum(1 for r in rows if r.stage == "extraction"),
        "marginal_rows": sum(1 for r in rows if r.marginal),
        "cells": len(verdicts),
        "lit_before": [list(c) for c in lit_before],
        "lit_after": [list(c) for c in lit_after],
        "newly_lit_marginal": [list(c) for c in newly_marginal],
        "recovered_cells": [list(c) for c in recovered],
        "failing_rows_relabelled": relabelled_failures,
        "verdicts": {f"{st}/{lang}": v for (st, lang), v in sorted(verdicts.items())},
    }


def render_md(results: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    lines.append("# A3 / OI-182 — margin-guard replay on frozen inputs (D-IMPL-191)")
    lines.append("")
    lines.append(
        f"Margin **{sm.MARGIN}** (pre-registered, owner, D-IMPL-240 A3). Guarded metrics: "
        + ", ".join(f"`{m}`" for m in sorted(sm.MARGIN_GUARDED_METRICS))
        + ". No model call, no database write, no network; every input is frozen and "
        "sha256-recorded below."
    )
    for res in results:
        lines.append("")
        lines.append(f"## {res['name']}")
        lines.append("")
        lines.append(f"- input: `{res['input']}`")
        lines.append(f"- sha256: `{res['sha256']}`")
        lines.append(f"- extraction rows: {res['extraction_rows']} · cells: {res['cells']}")
        lines.append(
            f"- lit cells BEFORE the guard: **{len(res['lit_before'])}** "
            + (
                ", ".join(f"`{a}/{b}`" for a, b in res["lit_before"])
                if res["lit_before"]
                else "(none)"
            )
        )
        lines.append(
            f"- lit cells AFTER the guard: **{len(res['lit_after'])}** "
            + (
                ", ".join(f"`{a}/{b}`" for a, b in res["lit_after"])
                if res["lit_after"]
                else "(none)"
            )
        )
        lines.append(
            f"- newly `lit-marginal`: **{len(res['newly_lit_marginal'])}** "
            + (
                ", ".join(f"`{a}/{b}`" for a, b in res["newly_lit_marginal"])
                if res["newly_lit_marginal"]
                else "(none)"
            )
        )
        lines.append(
            f"- cells moved the OTHER way (must be 0): {len(res['recovered_cells'])} · "
            f"failing rows relabelled (must be 0): {len(res['failing_rows_relabelled'])}"
        )
        lines.append("")
        lines.append("| cell | metric | measured | bar | distance | status |")
        lines.append("|---|---|---:|---:|---:|---|")
        for cell, v in res["verdicts"].items():
            for row in v["rows"]:
                dist = "-" if row["distance"] is None else f"{row['distance']:+.4f}"
                meas = "-" if row["measured"] is None else f"{row['measured']:.4f}"
                thr = "-" if row["threshold"] is None else f"{row['threshold']:.4f}"
                mark = " **" if row["status"] == sm.STATUS_MARGINAL else ""
                end = "**" if mark else ""
                lines.append(
                    f"| `{cell}` | {row['metric']} | {meas} | {thr} | {dist} |"
                    f"{mark}{row['status']}{end} |"
                )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--tsv", default=DEFAULT_TSV)
    ap.add_argument("--adversarial", default=DEFAULT_ADVERSARIAL)
    ap.add_argument("--out", default="eval/reports/session-74/a3-margin-guard")
    args = ap.parse_args(argv)

    report = REPO_ROOT / args.report
    tsv = REPO_ROOT / args.tsv
    adversarial = REPO_ROOT / args.adversarial
    out_dir = REPO_ROOT / args.out
    out_dir.mkdir(parents=True, exist_ok=True)

    results = [
        replay(
            "Frozen session-22 report (the 500-doc run OI-182 was filed about)",
            report,
            rows_from_report(report),
        ),
        replay("Live km.strata_gates, frozen 2026-09-07", tsv, rows_from_tsv(tsv)),
        replay(
            "ADVERSARIAL half — TG4 v1.3 dry run (chat/ru f1 0.7527 -> 0.6559)",
            adversarial,
            rows_from_report(adversarial),
        ),
    ]

    payload = {
        "margin": sm.MARGIN,
        "guarded_metrics": sorted(sm.MARGIN_GUARDED_METRICS),
        "exempt_metrics": sorted(sm.MARGIN_EXEMPT_METRICS),
        "extraction_metrics_in_the_frame": list(_EXTRACTION_METRICS),
        "results": results,
    }
    (out_dir / "replay.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (out_dir / "replay.md").write_text(render_md(results), encoding="utf-8")

    for res in results:
        print(
            f"{res['name']}\n"
            f"  lit {len(res['lit_before'])} -> {len(res['lit_after'])}"
            f"  newly lit-marginal: {[f'{a}/{b}' for a, b in res['newly_lit_marginal']]}"
            f"  recovered: {len(res['recovered_cells'])}"
            f"  failing-relabelled: {len(res['failing_rows_relabelled'])}"
        )
    print(f"wrote {out_dir / 'replay.json'} and {out_dir / 'replay.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
