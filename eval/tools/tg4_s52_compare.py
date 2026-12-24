"""S52 T-G4 per-cell comparison + production fan-out quantification (plan Phase 2).

Reads the session-52 T-G4 dry-run reports (``km-eval run`` scored JSON, schema
:class:`km.evalx.report.EvalReport`), puts every gated cell side by side with the
session-31 v1.3 refresh rows, and quantifies what the *write* would actually cost
in production.

⚠ **Crossing semantics on an EMPTY ``km.strata_gates``** (plan Phase 2, Fable review
F-1; verified against :func:`km.claims.strata.stratum_failing` and
:func:`km.evalx.report.write_strata_gates`): with 0 gate rows every claim-eligible
non-exempt cell ALREADY reads degraded. A first FAILING measurement is True→True —
no crossing, **no sweep, zero drain work**. Sweeps enqueue ONLY for cells that PASS
(True→False recovery). The fan-out table is therefore computed on the PASSING cells:
claims LOSING ``stratum_gate``, the contradict batches those recoveries imply, and the
entities that bound the regen_pages fan-out.

Read-only against production ``km``, under the OI-201 guards: one transaction, READ
ONLY, ``SET LOCAL statement_timeout``/``work_mem``, plain GROUP BY on scalar columns
only (never a vector column), LIMIT-bounded output.

Usage::

    python eval/tools/tg4_s52_compare.py                       # defaults below
    python eval/tools/tg4_s52_compare.py --reports-dir eval/reports/session-31/oi211 \
        --out /tmp/s31-selfcheck.md --no-db

Exits 2 when the extraction or contradiction report is missing or unparseable, 3 on a
DB error (the markdown is still written without the fan-out section).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]

DEFAULT_REPORTS_DIR = REPO_ROOT / "eval/reports/session-52/tg4"
DEFAULT_BASELINE_DIR = REPO_ROOT / "eval/reports/session-31/oi211"
DEFAULT_OUT = REPO_ROOT / "eval/reports/session-52/tg4/tg4-s52-compare.md"

#: The session-31 DRY-RUN reports (the v1.3 comparison rows in tg4-v13-vs-v1.md).
#: The 18:09 files in that directory are the WRITE run — pinning the dry-run pair
#: keeps the baseline column identical to the published session-31 table.
BASELINE_EXTRACTION = "9409fe51-8f92-46c4-a492-af3a07d69463.json"
BASELINE_CONTRADICTION = "577565de-9718-4d52-a6c7-fa7c6aa4c010.json"

#: km.evalx.report._METRIC_ALIAS, display side: the strata_gates short metric name.
METRIC_ALIAS = {"per_type_accuracy": "type_accuracy"}

#: km.claims.advisory_sweep._CONTRADICT_BATCH
CONTRADICT_BATCH = 40

TRUST_CAVEAT = (
    "**Trust caveat (OI-182 / OI-192):** every T-G4 row here is *synthetic-transfer* "
    "evidence — the W2 synthetic gold, scored by the legacy matcher. Its trust column is "
    "`T1-transferred (known-weak)`: these numbers say how the gate *instrument* reads the "
    "deployed extractor, not how production extraction performs on real corpus content. "
    "Transfer is weak in BOTH directions (D-12); do not read a cell's pass/fail as a "
    "quality claim about the corpus."
)


class ReportError(RuntimeError):
    """Reports missing, unreadable, or not shaped like an EvalReport."""


# ---------------------------------------------------------------------------
# report loading
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Cell:
    """One gated (source_type, language, metric) row."""

    source_type: str
    language: str
    metric: str

    @property
    def label(self) -> str:
        return f"{self.source_type}/{self.language}"


@dataclass
class Measurement:
    measured: float
    threshold: float
    passing: bool


@dataclass
class LoadedReport:
    path: Path
    run_id: str
    created_at: str
    suite: str
    adapter_kind: str
    gold_hash: str
    gold_items: int
    cells: dict[Cell, Measurement]


def _gate_cells(suite_report: dict[str, Any]) -> dict[Cell, Measurement]:
    cells: dict[Cell, Measurement] = {}
    for gate in suite_report.get("gates", []):
        stratum = gate.get("stratum")
        if stratum is None:
            # Suite-level. Only contradiction's type_accuracy is written to
            # strata_gates (as */*); extraction's link_precision is not a cell.
            if suite_report["suite"] != "contradiction":
                continue
            source_type, language = "*", "*"
        else:
            source_type = str(stratum["source_type"])
            language = str(stratum["language"])
        metric = str(gate["metric"])
        cell = Cell(source_type, language, METRIC_ALIAS.get(metric, metric))
        cells[cell] = Measurement(
            measured=float(gate["measured"]),
            threshold=float(gate["threshold"]),
            passing=bool(gate["passing"]),
        )
    return cells


def _load_one(path: Path) -> list[LoadedReport]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReportError(f"{path}: unreadable/invalid JSON ({exc})") from exc
    if not isinstance(payload, dict) or "suites" not in payload or "run_id" not in payload:
        raise ReportError(f"{path}: not an EvalReport (no run_id/suites)")
    out: list[LoadedReport] = []
    for suite_report in payload["suites"]:
        try:
            manifest = suite_report.get("gold_manifest") or {}
            out.append(
                LoadedReport(
                    path=path,
                    run_id=str(payload["run_id"]),
                    created_at=str(payload.get("created_at", "")),
                    suite=str(suite_report["suite"]),
                    adapter_kind=str((suite_report.get("adapter") or {}).get("kind", "?")),
                    gold_hash=str(manifest.get("content_hash", ""))[:8],
                    gold_items=int(manifest.get("item_count", 0) or 0),
                    cells=_gate_cells(suite_report),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ReportError(f"{path}: malformed suite report ({exc})") from exc
    return out


def load_reports(reports_dir: Path) -> list[LoadedReport]:
    if not reports_dir.is_dir():
        raise ReportError(f"reports dir does not exist: {reports_dir}")
    files = sorted(p for p in reports_dir.glob("*.json") if p.is_file())
    loaded: list[LoadedReport] = []
    errors: list[str] = []
    for path in files:
        try:
            loaded.extend(_load_one(path))
        except ReportError as exc:
            errors.append(str(exc))
    if not loaded:
        detail = "; ".join(errors) if errors else "no *.json report files found"
        raise ReportError(f"no parseable eval reports in {reports_dir} ({detail})")
    return loaded


def newest(reports: list[LoadedReport], suite: str, where: Path) -> LoadedReport:
    candidates = [r for r in reports if r.suite == suite]
    if not candidates:
        raise ReportError(
            f"no {suite} suite report in {where} — the T-G4 dry run has not written one yet"
        )
    return max(candidates, key=lambda r: (r.created_at, r.path.stat().st_mtime))


def load_baseline(
    baseline_dir: Path, extraction_name: str, contradiction_name: str
) -> dict[Cell, Measurement]:
    cells: dict[Cell, Measurement] = {}
    for name in (extraction_name, contradiction_name):
        path = baseline_dir / name
        if not path.is_file():
            # Fall back to the newest report of each suite in the baseline dir.
            continue
        for report in _load_one(path):
            cells.update(report.cells)
    if not cells:
        reports = load_reports(baseline_dir)
        for suite in ("extraction", "contradiction"):
            try:
                cells.update(newest(reports, suite, baseline_dir).cells)
            except ReportError:
                pass
    if not cells:
        raise ReportError(f"no baseline gate rows found in {baseline_dir}")
    return cells


# ---------------------------------------------------------------------------
# thresholds
# ---------------------------------------------------------------------------


def load_gate_thresholds() -> tuple[dict[str, float], str]:
    """``km.toml [gates]`` via km.common.config when importable, else tomllib."""
    try:
        from km.common.config import load_config

        toml = load_config().toml
        source = "km.common.config.load_config()"
    except Exception:  # pragma: no cover - exercised only without the venv
        toml_path = Path(os.environ.get("KM_TOML") or (REPO_ROOT / "km.toml"))
        toml = tomllib.loads(toml_path.read_text(encoding="utf-8"))
        source = f"tomllib({toml_path})"
    gates = toml.get("gates", {}) if isinstance(toml, dict) else {}
    return {k: float(v) for k, v in gates.items() if isinstance(v, int | float)}, source


#: strata_gates metric → the km.toml [gates] key that governs it.
METRIC_GATE_KEY = {
    "f1": "extraction_f1_min",
    "modality_accuracy": "modality_accuracy_min",
    "type_accuracy": "contradiction_type_accuracy_min",
}


# ---------------------------------------------------------------------------
# fan-out (production km, READ ONLY)
# ---------------------------------------------------------------------------

# Plain GROUP BY on scalar columns (source_type enum::text, language text); the
# only aggregates are counts. No vector column is referenced (OI-201).
FANOUT_SQL = """
SELECT source_type::text AS source_type,
       language,
       count(*) AS claims_with_gate,
       count(*) FILTER (
           WHERE cardinality(array_remove(advisory_reason, 'stratum_gate')) = 0
       ) AS claims_recovering,
       count(DISTINCT entity_id) FILTER (
           WHERE cardinality(array_remove(advisory_reason, 'stratum_gate')) = 0
       ) AS entities_recovering
FROM km.claims
WHERE 'stratum_gate' = ANY(advisory_reason)
GROUP BY 1, 2
ORDER BY 3 DESC
LIMIT :limit
"""


@dataclass
class FanoutRow:
    source_type: str
    language: str
    claims_with_gate: int
    claims_recovering: int
    entities_recovering: int

    @property
    def contradict_batches(self) -> int:
        return math.ceil(self.entities_recovering / CONTRADICT_BATCH)


def query_fanout(dsn: str, limit: int) -> tuple[list[FanoutRow], str]:
    import sqlalchemy as sa

    url = dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    engine = sa.create_engine(url)
    rows: list[FanoutRow] = []
    with engine.connect() as conn, conn.begin():
        conn.execute(sa.text("SET TRANSACTION READ ONLY"))
        conn.execute(sa.text("SET LOCAL statement_timeout = '120s'"))
        conn.execute(sa.text("SET LOCAL work_mem = '32MB'"))
        for r in conn.execute(sa.text(FANOUT_SQL), {"limit": limit}):
            rows.append(
                FanoutRow(
                    source_type=str(r.source_type),
                    language=str(r.language),
                    claims_with_gate=int(r.claims_with_gate),
                    claims_recovering=int(r.claims_recovering),
                    entities_recovering=int(r.entities_recovering),
                )
            )
    engine.dispose()
    return rows, url.rsplit("/", 1)[-1]


# ---------------------------------------------------------------------------
# rendering
# ---------------------------------------------------------------------------


def _pf(passing: bool) -> str:
    return "PASS" if passing else "FAIL"


def _fmt(value: float) -> str:
    return f"{value:.4f}"


def cell_state(cells: dict[Cell, Measurement]) -> dict[tuple[str, str], bool]:
    """Effective per-cell passing state: a cell passes iff ALL its metrics pass.

    ⚠ This mirrors the **pre-OI-339 / lever-OFF** rule only (corrected session 81). With
    ``[strata].t1_retire_on_silver`` ON — the deployed default — the production predicate
    additionally SUPERSEDES a cell's ``T1-transferred`` rows when the cell carries a LIT
    ``fable-silver-real`` row whose control pool clears its branch's FAIL floor
    (:func:`km.claims.strata.cell_degrading`). This tool is an eval-side artefact outside that
    pin and deliberately keeps the simpler reading; do not cite it as "what the claim plane
    does".
    """
    state: dict[tuple[str, str], bool] = {}
    for cell, m in cells.items():
        key = (cell.source_type, cell.language)
        state[key] = state.get(key, True) and m.passing
    return state


def render(
    s52_ext: LoadedReport,
    s52_con: LoadedReport,
    baseline: dict[Cell, Measurement],
    thresholds: dict[str, float],
    threshold_source: str,
    fanout: list[FanoutRow] | None,
    fanout_db: str,
    fanout_note: str,
    reports_dir: Path,
    baseline_dir: Path,
) -> str:
    s52 = dict(s52_ext.cells)
    s52.update(s52_con.cells)
    out: list[str] = []
    out.append("# T-G4 session-52 restore — per-cell comparison + fan-out")
    out.append("")
    out.append(
        f"**S52 reports** (`{reports_dir}`): extraction `{s52_ext.path.name}` "
        f"(run {s52_ext.run_id}, adapter `{s52_ext.adapter_kind}`, gold "
        f"`{s52_ext.gold_hash}…`/{s52_ext.gold_items}, {s52_ext.created_at}); "
        f"contradiction `{s52_con.path.name}` (run {s52_con.run_id}, adapter "
        f"`{s52_con.adapter_kind}`, gold `{s52_con.gold_hash}…`/{s52_con.gold_items}, "
        f"{s52_con.created_at})."
    )
    out.append("")
    out.append(f"**Baseline column `s31 (v1.3)`**: session-31 dry-run reports in `{baseline_dir}`.")
    out.append(f"**Thresholds**: `km.toml [gates]` via {threshold_source}.")
    out.append("")
    out.append(
        "⚠ **Crossing semantics** — `km.strata_gates` is EMPTY, so every claim-eligible "
        "non-exempt cell already reads degraded. A FAILING measurement is True→True: no "
        "crossing, no `advisory_sweep`, **zero drain work**. Only PASSING cells cross "
        "(True→False) and sweep the recovery."
    )
    out.append("")

    # --- per-cell table -----------------------------------------------------
    out.append("## Per-cell gate table")
    out.append("")
    out.append(
        "| cell | metric | s52 measured | threshold | s52 | s31 (v1.3) | s31 | Δ (s52−s31) |"
    )
    out.append("|---|---|---:|---:|:--:|---:|:--:|---:|")
    mismatches: list[str] = []
    for cell in sorted(s52, key=lambda c: (c.source_type, c.language, c.metric)):
        m = s52[cell]
        gate_key = METRIC_GATE_KEY.get(cell.metric)
        toml_threshold = thresholds.get(gate_key or "", m.threshold)
        if abs(toml_threshold - m.threshold) > 1e-12:
            mismatches.append(
                f"{cell.label} {cell.metric}: report threshold {m.threshold} vs "
                f"km.toml {toml_threshold}"
            )
        base = baseline.get(cell)
        if base is None:
            base_measured, base_pf, delta = "—", "—", "—"
        else:
            base_measured = _fmt(base.measured)
            base_pf = _pf(base.passing)
            delta = f"{m.measured - base.measured:+.4f}"
        out.append(
            f"| {cell.label} | {cell.metric} | {_fmt(m.measured)} | {_fmt(toml_threshold)} "
            f"| {_pf(m.passing)} | {base_measured} | {base_pf} | {delta} |"
        )
    out.append("")
    if mismatches:
        out.append("⚠ **Threshold drift between the report and `km.toml [gates]`:**")
        out.extend(f"- {t}" for t in mismatches)
        out.append("")

    # --- cell-level effective state ----------------------------------------
    s52_state = cell_state(s52_ext.cells)
    s31_state = cell_state({c: m for c, m in baseline.items() if c.source_type != "*"})
    passing = sorted(k for k, v in s52_state.items() if v)
    failing = sorted(k for k, v in s52_state.items() if not v)
    out.append("## Effective cell state (extraction)")
    out.append("")
    out.append(
        f"Pass census: **{len(passing)}/{len(s52_state)}** cells "
        f"(s31 v1.3: {sum(s31_state.values())}/{len(s31_state)})."
    )
    out.append("")
    out.append("| cell | s52 | s31 (v1.3) | write consequence |")
    out.append("|---|:--:|:--:|---|")
    for key in sorted(s52_state):
        s52_pf = _pf(s52_state[key])
        s31_pf = _pf(s31_state[key]) if key in s31_state else "—"
        consequence = (
            "RECOVERS — sweep enqueues (True→False)"
            if s52_state[key]
            else "no crossing (True→True) — zero drain work"
        )
        out.append(f"| {key[0]}/{key[1]} | {s52_pf} | {s31_pf} | {consequence} |")
    out.append("")

    # --- fan-out ------------------------------------------------------------
    out.append("## Fan-out of the RECOVERING (passing) cells")
    out.append("")
    if not passing:
        out.append(
            "**No cell passes** — the write records rows but crosses nothing: "
            "0 `advisory_sweep` jobs, 0 contradict batches, 0 regen_pages. "
            "The write is cheap; the drain is empty."
        )
        out.append("")
    if fanout is None:
        out.append(f"_Fan-out not computed: {fanout_note}_")
        out.append("")
    else:
        out.append(f"_Source: live `{fanout_db}` (read-only). {fanout_note}_")
        out.append("")
        out.append(
            "| cell | recovers? | claims carrying `stratum_gate` | claims LOSING it "
            "(→ canonical) | entities touched | contradict batches (40/batch) |"
        )
        out.append("|---|:--:|---:|---:|---:|---:|")
        total_claims = total_recover = total_entities = total_batches = 0
        for row in fanout:
            key = (row.source_type, row.language)
            recovers = s52_state.get(key, False)
            mark = "YES" if recovers else "no"
            batches = row.contradict_batches if recovers else 0
            recovering = row.claims_recovering if recovers else 0
            entities = row.entities_recovering if recovers else 0
            out.append(
                f"| {row.source_type}/{row.language} | {mark} | {row.claims_with_gate:,} | "
                f"{recovering:,} | {entities:,} | {batches:,} |"
            )
            if recovers:
                total_claims += row.claims_with_gate
                total_recover += recovering
                total_entities += entities
                total_batches += batches
        out.append(
            f"| **recovering total** | | **{total_claims:,}** | **{total_recover:,}** | "
            f"**{total_entities:,}** | **{total_batches:,}** |"
        )
        out.append("")
        out.append(
            "- `claims LOSING it` = claims whose ONLY advisory reason is `stratum_gate` "
            "(`cardinality(array_remove(...)) = 0`) — the rows that actually flip "
            "`advisory` false and re-enter the contradiction join "
            "(`advisory_sweep._commit`). Claims carrying `born_advisory`/`force_accept` "
            "too stay advisory."
        )
        out.append(
            f"- contradict batches = ceil(entities / {CONTRADICT_BATCH}) on the 1-worker "
            "contradict pool."
        )
        out.append(
            f"- **regen_pages fan-out is BOUNDED by entities touched** "
            f"(≤ {total_entities:,} page reprojections — one regen enqueued per contradict "
            "commit's batch, 4 workers)."
        )
        out.append(
            "- tensions whose poles intersect the flipped claims get `needs_reeval` "
            "(`_TENSION_REEVAL_SQL`) — measured post-write, not estimated here."
        )
        seen = {(r.source_type, r.language) for r in fanout}
        empty = [k for k in passing if k not in seen]
        if empty:
            out.append(
                "- recovering cells with NO `stratum_gate` claims in the corpus (sweep runs, "
                "flips nothing): " + ", ".join(f"`{a}/{b}`" for a, b in empty)
            )
        out.append("")

    # --- failing cells ------------------------------------------------------
    out.append("## Failing cells → zero drain work")
    out.append("")
    if failing:
        for key in failing:
            out.append(f"- `{key[0]}/{key[1]}` — FAIL, already degraded (True→True), no sweep.")
    else:
        out.append("- (none — every measured cell passes)")
    out.append("")
    out.append(
        "These cells still get `km.strata_gates` rows written (the record of the "
        "measurement) but enqueue nothing: their claims already carry `stratum_gate` "
        "from insert time."
    )
    out.append("")
    out.append("## Trust")
    out.append("")
    out.append(TRUST_CAVEAT)
    out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--reports-dir", type=Path, default=DEFAULT_REPORTS_DIR)
    ap.add_argument("--baseline-dir", type=Path, default=DEFAULT_BASELINE_DIR)
    ap.add_argument("--baseline-extraction", default=BASELINE_EXTRACTION)
    ap.add_argument("--baseline-contradiction", default=BASELINE_CONTRADICTION)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--limit", type=int, default=200, help="max fan-out rows (default 200)")
    ap.add_argument("--no-db", action="store_true", help="skip the production fan-out query")
    args = ap.parse_args(argv)

    try:
        reports = load_reports(args.reports_dir)
        s52_ext = newest(reports, "extraction", args.reports_dir)
        s52_con = newest(reports, "contradiction", args.reports_dir)
        baseline = load_baseline(
            args.baseline_dir, args.baseline_extraction, args.baseline_contradiction
        )
    except ReportError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    thresholds, threshold_source = load_gate_thresholds()

    fanout: list[FanoutRow] | None = None
    fanout_db = ""
    fanout_note = ""
    rc = 0
    dsn = os.environ.get("KM_DATABASE_URL", "")
    if args.no_db:
        fanout_note = "--no-db"
    elif not dsn:
        fanout_note = "KM_DATABASE_URL is unset (source /etc/km/env)"
    else:
        try:
            fanout, fanout_db = query_fanout(dsn, args.limit)
            fanout_note = (
                "Counts are the CURRENT database state; when the reports above come from "
                "a different session, read the fan-out as today's production volume, not "
                "that session's."
            )
        except Exception as exc:  # noqa: BLE001 - report and continue
            print(f"WARNING: fan-out query failed: {exc}", file=sys.stderr)
            fanout_note = f"query failed: {exc}"
            rc = 3

    if args.reports_dir.resolve() == args.baseline_dir.resolve():
        fanout_note += " (self-check: reports-dir == baseline-dir, Δ columns are self-vs-self)"

    markdown = render(
        s52_ext,
        s52_con,
        baseline,
        thresholds,
        threshold_source,
        fanout,
        fanout_db,
        fanout_note,
        args.reports_dir,
        args.baseline_dir,
    )
    print(markdown)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(markdown, encoding="utf-8")
    print(f"\nwrote {args.out}", file=sys.stderr)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
