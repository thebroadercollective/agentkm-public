"""Census A — the FROZEN ``f-scorecard.json`` per-stage tables, read by KEY PATH.

Two different stage sets live in one file and the W8-3 charter's risk 4 is a reader citing the
wrong one:

* ``rows[] where id == "F.7"`` → ``measured.stage_wall_clock_ms`` — **13 stages**, including
  ``contradict`` and ``regen_pages``, the two tails the wave plan names.
* ``rows[] where id == "P1"`` → ``measured.per_stage`` — **10 stages**, WITHOUT those two.

So every number this module emits carries its key path, and :func:`census_a` REFUSES when a
stage the caller declares required is missing from the table it is reading. That refusal is the
charter's "every number names WHICH census by key path" enforced in code rather than in prose.

Three properties of ``stage_wall_clock_ms`` govern how it may be read, and they are re-stated in
the rendered output because they are the difference between a reading and a wrong reading
(``scripts/e-final/score_f_efinal.py:3442-3448``):

1. it is an **unfiltered whole-table aggregate** of ``km.jobs`` — no document subset, no time
   bracket, ``LIMIT 60`` — so it is "E-final's DB at scoring time", which includes the marker
   document, not "E-final's 671 documents";
2. ``avg``/``max`` are of ``finished_at - started_at``, i.e. **service time under contention**,
   first claim to commit, and migration 0015 keeps the ORIGINAL ``started_at`` across retries;
3. ``n`` is **JOBS**, and the unit differs per stage (``regen_pages`` 278,575 jobs against
   ``identify`` 671 ≈ documents), so a per-document cost for ``regen_pages`` is a derivation.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

#: The key paths, spelled once. Every rendered number cites one of these.
KEY_PATH_WALL = 'rows[] where id == "F.7" -> measured.stage_wall_clock_ms'
KEY_PATH_PER_STAGE = 'rows[] where id == "P1" -> measured.per_stage'

#: The stages the wave plan's lane-P paragraph names by name. `census_a` refuses if one of these
#: is missing from `stage_wall_clock_ms` — that is the whole point of the guard.
WAVE_PLAN_STAGES = ("extract", "contradict", "regen_pages", "ocr")

#: Stages whose `km.jobs` row count is one per DOCUMENT (so `n` ≈ documents). `regen_pages` is
#: the exception the scorecard mixes in: its `n` is JOBS.
JOB_UNIT_JOBS = ("regen_pages",)


def load_scorecard(path: str | Path) -> dict[str, Any]:
    """Read a frozen scorecard. No network, no DB, no mutation."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _row(scorecard: dict[str, Any], row_id: str) -> dict[str, Any]:
    for row in scorecard.get("rows") or []:
        if row.get("id") == row_id:
            return row
    raise KeyError(f"scorecard has no row with id {row_id!r}")


def stage_wall_clock(scorecard: dict[str, Any]) -> list[dict[str, Any]]:
    """``rows[F.7].measured.stage_wall_clock_ms`` with its STRING numbers coerced to int."""
    raw = (_row(scorecard, "F.7").get("measured") or {}).get("stage_wall_clock_ms")
    if raw is None:
        raise KeyError(f"{KEY_PATH_WALL} is absent")
    out = []
    for item in raw:
        out.append(
            {
                "stage": str(item["stage"]),
                "n": int(item["n"]),
                "avg_ms": int(float(item["avg_ms"])),
                "max_ms": int(float(item["max_ms"])),
                "unit": "jobs" if item["stage"] in JOB_UNIT_JOBS else "jobs (≈ 1 per document)",
            }
        )
    return sorted(out, key=lambda r: r["stage"])


def per_stage(scorecard: dict[str, Any]) -> list[dict[str, Any]]:
    """``rows[P1].measured.per_stage`` — the SIBLING census, whatever shape it carries."""
    raw = (_row(scorecard, "P1").get("measured") or {}).get("per_stage")
    if raw is None:
        raise KeyError(f"{KEY_PATH_PER_STAGE} is absent")
    if isinstance(raw, dict):
        return [{"stage": str(k), "value": v} for k, v in sorted(raw.items())]
    return [dict(item) for item in raw]


def per_stage_names(scorecard: dict[str, Any]) -> list[str]:
    names = []
    for item in per_stage(scorecard):
        stage = item.get("stage")
        if stage is None:
            # A per_stage member may key the stage differently; take the first string value.
            stage = next((v for v in item.values() if isinstance(v, str)), None)
        if stage is not None:
            names.append(str(stage))
    return sorted(set(names))


def census_a(
    scorecard: dict[str, Any], *, required_stages: tuple[str, ...] = WAVE_PLAN_STAGES
) -> dict[str, Any]:
    """Both tables side by side, with the presence flags and the refusal guard.

    Raises ``ValueError`` when a required stage is missing from ``stage_wall_clock_ms`` — the
    charter's risk 4 ("lane P citing the wrong census"), enforced rather than described.
    """
    wall = stage_wall_clock(scorecard)
    wall_names = {r["stage"] for r in wall}
    ps_names = set(per_stage_names(scorecard))
    missing = [s for s in required_stages if s not in wall_names]
    if missing:
        raise ValueError(
            f"{KEY_PATH_WALL} is missing wave-plan stage(s) {missing!r}: "
            "this is not the census lane P may read for them"
        )
    doc_unit_serial_ms = sum(r["avg_ms"] for r in wall if r["stage"] not in JOB_UNIT_JOBS)
    rows = []
    for r in wall:
        rows.append(
            {
                **r,
                "present_in_stage_wall_clock_ms": True,
                "present_in_per_stage": r["stage"] in ps_names,
                "serial_cost_share": (
                    round(r["avg_ms"] / doc_unit_serial_ms, 6)
                    if doc_unit_serial_ms and r["stage"] not in JOB_UNIT_JOBS
                    else None
                ),
            }
        )
    return {
        "source_key_paths": {
            "stage_wall_clock_ms": KEY_PATH_WALL,
            "per_stage": KEY_PATH_PER_STAGE,
        },
        "provenance_sql": (
            "scripts/e-final/score_f_efinal.py:3442-3448 — SELECT stage, count(*), "
            "round(avg(finished_at-started_at)), round(max(...)) FROM km.jobs "
            "WHERE finished_at IS NOT NULL AND started_at IS NOT NULL GROUP BY 1 LIMIT 60 "
            "(NO document subset, NO time bracket)"
        ),
        "stage_wall_clock_ms_stages": sorted(wall_names),
        "per_stage_stages": sorted(ps_names),
        "only_in_stage_wall_clock_ms": sorted(wall_names - ps_names),
        "only_in_per_stage": sorted(ps_names - wall_names),
        "doc_unit_serial_cost_ms": doc_unit_serial_ms,
        "rows": rows,
    }


def compare_copies(primary: dict[str, Any], secondary: dict[str, Any]) -> list[dict[str, Any]]:
    """Cross-check the S1 scorecard against the S2 copy. Any delta is REPORTED, not reconciled."""
    a = {r["stage"]: r for r in stage_wall_clock(primary)}
    b = {r["stage"]: r for r in stage_wall_clock(secondary)}
    deltas = []
    for stage in sorted(set(a) | set(b)):
        ra, rb = a.get(stage), b.get(stage)
        if (
            ra is None
            or rb is None
            or (ra["n"], ra["avg_ms"], ra["max_ms"])
            != (
                rb["n"],
                rb["avg_ms"],
                rb["max_ms"],
            )
        ):
            deltas.append({"stage": stage, "primary": ra, "secondary": rb})
    return deltas


def render_md(census: dict[str, Any], *, copy_deltas: list[dict[str, Any]] | None = None) -> str:
    lines = [
        "# Census A — E-final's frozen per-stage scorecard tables",
        "",
        "**Source (key paths, cited by every number below):**",
        f"- `{census['source_key_paths']['stage_wall_clock_ms']}`",
        f"- `{census['source_key_paths']['per_stage']}`",
        "",
        f"**Provenance of the first table:** {census['provenance_sql']}",
        "",
        "**How it may be read** — (1) an UNFILTERED whole-table `km.jobs` aggregate (the marker",
        "document is inside it); (2) `avg`/`max` are service time under contention, first claim",
        "to commit, with the ORIGINAL `started_at` kept across retries (migration 0015); (3) `n`",
        "is JOBS and the unit differs per stage. Any per-document statement built on this table",
        "is a DERIVATION and is labelled one.",
        "",
        f"**Stage sets:** `stage_wall_clock_ms` has {len(census['stage_wall_clock_ms_stages'])} "
        f"stages; `per_stage` has {len(census['per_stage_stages'])}. "
        f"Only in `stage_wall_clock_ms`: {', '.join(census['only_in_stage_wall_clock_ms']) or '—'}. "
        f"Only in `per_stage`: {', '.join(census['only_in_per_stage']) or '—'}.",
        "",
        "| stage | n | unit | avg_ms | max_ms | in per_stage | serial-cost share |",
        "|---|---:|---|---:|---:|:---:|---:|",
    ]
    for r in census["rows"]:
        share = "—" if r["serial_cost_share"] is None else f"{r['serial_cost_share'] * 100:.2f} %"
        lines.append(
            f"| {r['stage']} | {r['n']:,} | {r['unit']} | {r['avg_ms']:,} | {r['max_ms']:,} "
            f"| {'yes' if r['present_in_per_stage'] else 'NO'} | {share} |"
        )
    lines += [
        "",
        f"**Serial-cost denominator:** {census['doc_unit_serial_cost_ms']:,} ms — the sum of the",
        "document-unit stages' averages. This is a SERIAL-COST SHARE, not a makespan share: 45",
        "workers ran concurrently, so no stage owned this fraction of the 29 h 59 min drain.",
        "",
    ]
    if copy_deltas is not None:
        if copy_deltas:
            lines += ["**S1 vs S2 scorecard deltas (reported, not reconciled):**", ""]
            for d in copy_deltas:
                lines.append(
                    f"- `{d['stage']}`: primary {d['primary']} / secondary {d['secondary']}"
                )
        else:
            lines.append("**S1 vs S2 cross-check:** identical on every stage.")
        lines.append("")
    return "\n".join(lines)
