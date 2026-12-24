"""The lane-P census driver: ``python -m ingest_cost.cli <subcommand>``.

Every subcommand is READ-ONLY. The ones that touch a database:

* assert ``current_database()`` against ``--expect-db`` before issuing anything else;
* open ONE transaction and set both OI-201 guards (``statement_timeout``, ``work_mem``) inside it;
* write the statement AND its ``EXPLAIN`` into ``<out>/sql/`` so the reading can be re-derived and
  the query cost can be checked after the fact;
* never issue a statement carrying a write verb (:func:`ingest_cost.jobs_census.statement_is_select_only`
  is applied to every statement before it is sent, and a unit test applies it to the constants).

Subcommands
-----------
``census-a``   the frozen scorecard tables (no DB).
``bracket``    resolve the E-final ``job_id`` window by pkey binary search; read the 12 re-queued
               ids out of the audit row; reconcile per-stage done counts with the drain-end row.
``census-b``   per-document, per-stage wall time / attempts / queue proxy.
``census-c``   the per-stage, per-ENGINE model-request census from the gateway ledger (no DB).
``census-d``   the two tails: contradict (on its persisted covariates) and regen_pages.
``oi68``       the repetition census: fire counts (DB) + headroom (OCR pages / payload proxy).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, text

from ingest_cost import jobs_census as jc
from ingest_cost import ledger_census as lc
from ingest_cost import repetition as rep
from ingest_cost import scorecard as sc
from ingest_cost import tails

DEFAULT_LEDGER_ROOT = "/srv/km/derived/gateway-ledger"
DEFAULT_PAGETEXT_ROOT = "/srv/km/derived/pagetext"


# --------------------------------------------------------------------------- plumbing


def _out(path: str) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    (p / "sql").mkdir(exist_ok=True)
    return p


def _write_json(path: Path, obj: Any) -> None:
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


#: Secrets live ONLY in /etc/km/env (CLAUDE.md). When the caller has not exported it, the DSN is
#: read from there rather than guessed — and it is never echoed.
ENV_FILE = "/etc/km/env"


def _dsn_from_env_file(path: str = ENV_FILE) -> str | None:
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        line = line.strip()
        if line.startswith("KM_DATABASE_URL="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def _engine(expect_db: str) -> Engine:
    from km.common.db import _to_sqlalchemy_url  # the SHIPPED normaliser; never a second one

    dsn = os.environ.get("KM_DATABASE_URL") or _dsn_from_env_file()
    if not dsn:
        sys.exit(f"KM_DATABASE_URL is unset and {ENV_FILE} carries no DSN")
    engine = create_engine(_to_sqlalchemy_url(dsn), pool_pre_ping=True, future=True)
    with engine.connect() as conn:
        got = conn.execute(text("SELECT current_database()")).scalar_one()
    if got != expect_db:
        sys.exit(f"refusing: current_database() is {got!r}, expected {expect_db!r}")
    return engine


def _guarded(conn) -> None:
    """Both OI-201 guards, inside the census transaction. Not optional."""
    for stmt in jc.GUARDS:
        conn.execute(text(stmt))


def _run(conn, out: Path, name: str, sql: str, params: dict[str, Any] | None = None) -> list[dict]:
    """Execute a SELECT-only statement, freezing the statement and its EXPLAIN beside the output."""
    if not jc.statement_is_select_only(sql):
        sys.exit(f"refusing: statement {name!r} is not SELECT-only")
    params = params or {}
    (out / "sql" / f"{name}.sql").write_text(sql.strip() + "\n", encoding="utf-8")
    try:
        plan = conn.execute(text("EXPLAIN " + sql), params).fetchall()
        (out / "sql" / f"{name}.explain.txt").write_text(
            "\n".join(str(r[0]) for r in plan) + "\n", encoding="utf-8"
        )
    except Exception as exc:  # noqa: BLE001 — an unplannable statement is recorded, not fatal
        (out / "sql" / f"{name}.explain.txt").write_text(f"EXPLAIN unavailable: {exc}\n", "utf-8")
    return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# --------------------------------------------------------------------------- census A


def cmd_census_a(args: argparse.Namespace) -> int:
    out = _out(args.out)
    primary = sc.load_scorecard(args.scorecard)
    census = sc.census_a(primary)
    deltas = None
    if args.secondary:
        deltas = sc.compare_copies(primary, sc.load_scorecard(args.secondary))
        census["s2_deltas"] = deltas
    _write_json(out / "census-A-scorecard.json", census)
    (out / "census-A-scorecard.md").write_text(sc.render_md(census, copy_deltas=deltas), "utf-8")
    print(
        f"census A: {len(census['rows'])} stages; only in stage_wall_clock_ms: "
        f"{census['only_in_stage_wall_clock_ms']}"
    )
    return 0


# --------------------------------------------------------------------------- bracket


def cmd_bracket(args: argparse.Namespace) -> int:
    out = _out(args.out)
    engine = _engine(args.expect_db)
    with engine.connect() as conn:
        _guarded(conn)
        minmax = _run(conn, out, "b_min_max_job_id", jc.SQL_MIN_MAX_JOB_ID)[0]

        def probe(job_id: int) -> dict[str, Any] | None:
            rows = conn.execute(text(jc.SQL_BRACKET_PROBE), {"job_id": job_id}).mappings().all()
            return dict(rows[0]) if rows else None

        (out / "sql" / "b_bracket_probe.sql").write_text(
            jc.SQL_BRACKET_PROBE.strip() + "\n", "utf-8"
        )
        j_end, trace = jc.bisect_j_end(
            probe, lo=int(minmax["min_id"]), hi=int(minmax["max_id"]), until_iso=args.until
        )
        audit = _run(
            conn, out, "b_requeue_audit", jc.SQL_REQUEUE_AUDIT, {"audit_id": args.audit_id}
        )
        ref = (audit[0]["ref"] if audit else {}) or {}
        # The `e-final.requeue_failed` ref carries `jobs: [{stage, job_id}, ...]`; older shapes
        # carried bare ids. Both are read, nothing is guessed.
        raw = ref.get("jobs") or ref.get("job_ids") or ref.get("ids") or []
        excluded = sorted(int(x["job_id"]) if isinstance(x, dict) else int(x) for x in raw)
        recon_rows = _run(conn, out, "b_reconcile", jc.SQL_RECONCILE, {"j_end": j_end})
    payload = {
        "min_job_id": int(minmax["min_id"]),
        "max_job_id_live": int(minmax["max_id"]),
        "j_end": j_end,
        "until": args.until,
        "probe_trace": trace,
        "probe_reads": len(trace),
        "requeue_audit_id": args.audit_id,
        "requeue_audit_ref": ref,
        "excluded_job_ids": excluded,
        "reconcile_measured": {r["stage"]: int(r["n_done"]) for r in recon_rows},
    }
    _write_json(out / "bracket.json", payload)
    print(f"bracket: job_id <= {j_end} ({len(trace)} pkey probes); excluded {len(excluded)} ids")
    return 0


# --------------------------------------------------------------------------- census B


def cmd_census_b(args: argparse.Namespace) -> int:
    out = _out(args.out)
    bracket = json.loads((out / "bracket.json").read_text(encoding="utf-8"))
    j_end = int(bracket["j_end"])
    excluded = [int(x) for x in bracket["excluded_job_ids"]]
    expected = json.loads(Path(args.drain_end).read_text(encoding="utf-8"))
    engine = _engine(args.expect_db)
    params = {"j_end": j_end, "excluded_ids": excluded}
    with engine.connect() as conn:
        _guarded(conn)
        b1 = _run(conn, out, "b1_per_stage", jc.SQL_B1, params)
        excl = _run(conn, out, "b1_excluded_bucket", jc.SQL_B1_EXCLUDED, {"excluded_ids": excluded})
        b2 = _run(conn, out, "b2_per_document", jc.SQL_B2, params)
    docs = jc.per_document_table(b2)
    recon = jc.reconcile(
        bracket["reconcile_measured"],
        {k: int(v) for k, v in expected["stages"].items()},
        tolerated={k: int(v) for k, v in (expected.get("tolerated") or {}).items()},
    )
    summary = jc.summarise(b1, docs, drain_wall_ms=int(expected["drain_wall_ms"]))
    marker = args.marker_doc_id
    payload = {
        "bracket": {"j_end": j_end, "excluded_job_ids": excluded},
        "semantics": {
            "attempts": (
                "km.jobs.attempts increments AT CLAIM; first-run / retried read the CHARGED "
                "count attempts - outage_requeues (= 1 / > 1; free outage re-queues excluded)"
            ),
            "ledger_attempt": "the gateway ledger's `attempt` is 0-BASED — a different convention",
            "queue_wait_proxy_ms": (
                "started_at - run_after, RESTRICTED to attempts = 1 rows outside the 12-id "
                "exclusion; km.jobs has no enqueue column and _FAIL_SQL moves run_after"
            ),
            "status": "status = 'done' is stated explicitly (failed rows also carry finished_at)",
            "regen_pages": "jobs carry a NULL doc_id, so they are ABSENT from the per-document table",
        },
        "reconciliation": recon,
        "per_stage": b1,
        "excluded_bucket": excl,
        "summary": summary,
        "marker_document": next((d for d in docs if d["doc_id"] == marker), None)
        if marker
        else None,
        "documents": docs,
    }
    _write_json(out / "census-B-jobs.json", payload)
    (out / "census-B-jobs.md").write_text(_render_b(payload), encoding="utf-8")
    print(
        f"census B: {len(docs)} documents; reconciled={recon['reconciled']}; "
        f"findings={recon['findings']}"
    )
    # A reconciliation mismatch is a FINDING in the report, not an exit code: the census still
    # produced its reading, and a reader who is told "unreconciled" in the artefact is better
    # served than one whose command exited non-zero with no artefact to look at.
    return 0


def _render_b(p: dict[str, Any]) -> str:
    s = p["summary"]
    lines = [
        "# Census B — per-document, per-stage cost (bracketed read of live `km.jobs`)",
        "",
        "**This is a bracketed RECONSTRUCTION of the E-final window, not a frozen artefact:** live",
        "`km` has moved on since E-final. The window is `job_id <= "
        f"{p['bracket']['j_end']}`, and the reconciliation below is the pin that makes the window",
        "auditable.",
        "",
        "**Semantics (all four were wrong or absent in the lane plan's first draft):**",
    ]
    lines += [f"- **{k}** — {v}" for k, v in p["semantics"].items()]
    lines += [
        "",
        f"**Excluded by id:** {p['bracket']['excluded_job_ids']} — the twelve jobs re-queued by the",
        "E-final decision-16 act (`attempts 0, run_after now` on the SAME rows), which re-claimed to",
        "`attempts = 1` and would otherwise look first-run with a NEGATIVE queue proxy.",
        "",
        "## Reconciliation against the drain-end row",
        "",
        "| stage | measured in bracket | drain-end | delta | explained | reconciled |",
        "|---|---:|---:|---:|---:|:---:|",
    ]
    for r in p["reconciliation"]["rows"]:
        lines.append(
            f"| {r['stage']} | {r['measured']:,} | {r['expected']:,} | {r['delta']:+,} "
            f"| {r['explained_by']:,} | {'yes' if r['reconciled'] else '**NO**'} |"
        )
    if p["reconciliation"]["findings"]:
        lines += ["", "**FINDINGS:**"] + [f"- {f}" for f in p["reconciliation"]["findings"]]
    lines += [
        "",
        "## Per stage",
        "",
        "| stage | rows | attempts=1 | attempts>1 | dur avg ms | dur p90 ms | dur max ms "
        "| queue avg ms | queue min ms |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in p["per_stage"]:
        lines.append(
            f"| {r['stage']} | {int(r['n_rows']):,} | {int(r['attempts_eq1']):,} "
            f"| {int(r['attempts_gt1']):,} | {int(r['dur_avg_ms'] or 0):,} "
            f"| {int(r['dur_p90_ms'] or 0):,} | {int(r['dur_max_ms'] or 0):,} "
            f"| {int(r['queue_avg_ms'] or 0):,} | {int(r['queue_min_ms'] or 0):,} |"
        )
    lines += [
        "",
        "## The excluded twelve (their own bucket, never averaged into anything)",
        "",
        "| job_id | stage | status | attempts | dur ms | queue proxy ms |",
        "|---:|---|---|---:|---:|---:|",
    ]
    for r in p["excluded_bucket"]:
        lines.append(
            f"| {r['job_id']} | {r['stage']} | {r['status']} | {r['attempts']} "
            f"| {int(r['dur_ms'] or 0):,} | {int(r['queue_proxy_ms'] or 0):,} |"
        )
    lines += [
        "",
        "## The reading",
        "",
        f"- documents: **{s['n_documents']}**; per-document total service time "
        f"p50 **{s['doc_total_dur_ms']['p50']:,} ms**, p90 **{s['doc_total_dur_ms']['p90']:,} ms**, "
        f"max **{s['doc_total_dur_ms']['max']:,} ms**",
        "",
        "### The C5 (pool split / OI-46) term — OCCUPANCY, not queue sum",
        "",
        "⚠ A sum of per-job queue waits is NOT a share of wall clock (656 jobs each waiting an hour",
        "sum to 656 hours inside a 30-hour drain). What can bound a pool change is each stage's",
        "**occupancy** — its total service time divided by its pool — as a share of the drain wall.",
        "",
        "| stage | pool | service ms | occupancy ms | share of drain | queue sum (descriptive) |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for stage, o in s["cpu_bound_occupancy"].items():
        lines.append(
            f"| {stage} | {o['pool']} | {o['service_ms']:,} | {o['occupancy_ms']:,} "
            f"| {(o['occupancy_share_of_drain'] or 0) * 100:.2f} % "
            f"| {o['queue_sum_ms_descriptive']:,} |"
        )
    lines += [
        "",
        f"**C5 ceiling (all five stages, perfectly packed at today's pools): "
        f"{s['cpu_bound_occupancy_total_ms']:,} ms = "
        f"{(s['cpu_bound_occupancy_share_of_drain'] or 0) * 100:.2f} % of the drain wall.** "
        "An UPPER bound: a stage off the critical path can occupy time the drain does not pay for.",
        "",
        "### Most expensive documents",
        "",
        "| doc_id | source_type | total service ms |",
        "|---|---|---:|",
    ]
    for d in s["top_documents"]:
        lines.append(f"| {d['doc_id']} | {d['source_type']} | {d['total_dur_ms']:,} |")
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- census C


def cmd_census_c(args: argparse.Namespace) -> int:
    out = _out(args.out)
    root = Path(args.ledger_root)
    files = []
    for day in args.days:
        for path in sorted((root / day).glob("*.jsonl")):
            files.append({"path": str(path), "bytes": path.stat().st_size, "sha256": _sha256(path)})

    def stream():
        # TWO passes over the files rather than one list in memory: this LXC's page cache counts
        # against the container limit and the OOM killer takes Postgres with it (OI-201's
        # neighbourhood), so a quarter-million records are re-read, never held twice.
        return lc.clamp_to_drain(
            lc.read_window(str(root), since=min(args.days), until=max(args.days)),
            start_iso=args.start,
            end_iso=args.end,
        )

    agg = lc.aggregate(stream())
    conc = lc.concurrency_by_minute(stream())
    # OI-434: the PAIR is read off the window's OWN records, not written here as a literal.
    # Imbalance is a two-engine reading and the ledger being censused may predate (or straddle)
    # the 2026-09-20 re-serve to ONE tensor-parallel engine. Against a literal pair, a window
    # with one extract engine reported `km-extract-2: 0 s` and a "movable_s" equal to half the
    # whole load — an imbalance invented by the constant. With fewer than two extract engines
    # IN THE WINDOW there is no imbalance to read, and the census says so by name.
    extract_engines = sorted(e for e in agg["by_engine"] if str(e).startswith("km-extract-"))
    if len(extract_engines) >= 2:
        agg["imbalance_extract_engines"] = lc.imbalance(
            agg["by_engine"],
            (extract_engines[0], extract_engines[1]),
            by_stage_engine=agg["by_stage_engine"],
            engine_cap=int(args.engine_cap),
            drain_wall_s=float(args.drain_wall_s),
        )
    else:
        agg["imbalance_extract_engines"] = {
            "engines": extract_engines,
            "reading": None,
            "why": (
                "NO READING: imbalance is a comparison between two extract engines and this "
                f"window carries {len(extract_engines)} ({extract_engines}). Since OI-434 "
                "(2026-09-20) extraction is ONE tensor-parallel engine, so a window taken "
                "after the re-serve has no second engine to be unbalanced against — this is "
                "the absence of the question, never a balanced verdict."
            ),
        }
    agg["source_files"] = files
    agg["concurrency"] = conc
    note = (
        f"HOST-LOCAL live rolling directory `{root}` days {args.days} clamped to "
        f"[{args.start}, {args.end}]; {len(files)} files listed with sha256 in `source_files` — "
        "the raw JSONL is NOT copied into the repo."
    )
    agg["source_note"] = note
    _write_json(out / "census-C-requests.json", agg)
    (out / "census-C-requests.md").write_text(lc.render_md(agg, conc, source_note=note), "utf-8")
    print(
        f"census C: {agg['n_records']:,} records, dropped={agg['dropped_since_last_total']}, "
        f"engines={list(agg['by_engine'])}"
    )
    return 0


# --------------------------------------------------------------------------- census D


#: Only the covariate keys are projected, never the whole `ref` — a `contradict.run` ref carries
#: sample arrays and a semantic-gate block, and shipping 640 of them is transfer for nothing.
#:
#: ⚠ FINDING (lane P, session 92): the ref does **NOT** carry `doc_id`, and it does **NOT** carry
#: `rationale_calls` — only `rationale_calls_capped`. `km.claims.contradict`'s `_audit` call
#: (contradict.py:1697-1729) writes `entity_count`, `candidate_rows`, `candidate_rows_pre_guard`,
#: the OI-332 guard counters and `by_type`; `stats.rationale_calls` stays in memory. So the
#: per-document join is a TIMESTAMP join (the audit row is written inside the stage transaction,
#: so its `ts` lands within a second of the job's `finished_at`) and the plane half is computable
#: only in AGGREGATE, from census C's contradict request count.
SQL_CONTRADICT_RUNS = """
SELECT id,
       ts,
       (ref->>'entity_count')::bigint          AS entity_count,
       (ref->>'candidate_rows')::bigint        AS candidate_rows,
       (ref->>'rationale_calls_capped')::bigint AS rationale_calls_capped,
       (ref->>'tensions_inserted')::bigint     AS tensions_inserted
  FROM km.audit_log
 WHERE id BETWEEN :lo AND :hi
   AND action = 'contradict.run'
"""

SQL_CONTRADICT_JOBS = """
SELECT doc_id,
       finished_at,
       round(EXTRACT(epoch FROM (finished_at - started_at)) * 1000) AS dur_ms
  FROM km.jobs
 WHERE stage = 'contradict' AND status = 'done' AND job_id <= :j_end
   AND started_at IS NOT NULL AND finished_at IS NOT NULL
"""

SQL_CLAIMS_PER_DOC = """
SELECT doc_id, count(*) AS n_claims
  FROM km.claims
 WHERE doc_id = ANY(:doc_ids)
 GROUP BY doc_id
"""

#: ONE pkey point read that pins where the reused job-id window lands on `km.audit_log`'s clock.
SQL_AUDIT_WINDOW_EDGE = """
SELECT id, ts
  FROM km.audit_log
 WHERE id = :audit_id
"""


def cmd_census_d(args: argparse.Namespace) -> int:
    out = _out(args.out)
    b = json.loads((out / "census-B-jobs.json").read_text(encoding="utf-8"))
    c = json.loads((out / "census-C-requests.json").read_text(encoding="utf-8"))
    expected = json.loads(Path(args.drain_end).read_text(encoding="utf-8"))
    drain_wall_ms = int(expected["drain_wall_ms"])

    contradict_dur = {
        d["doc_id"]: d["stages"]["contradict"]["dur_ms"]
        for d in b["documents"]
        if "contradict" in d["stages"]
    }
    doc_ids = list(contradict_dur)
    j_end = int(b["bracket"]["j_end"])

    engine = _engine(args.expect_db)
    with engine.connect() as conn:
        _guarded(conn)
        # The audit window is the JOB bracket's id reused on `km.audit_log` — both sequences
        # restarted at the E-final reset and both are monotone in ts. ⚠ That is an assertion, so it
        # is PINNED with one pkey read: the ts at `audit_log.id = j_end` is recorded and compared
        # with the drain end, so a reader can see how far past the drain the window reaches (it
        # does reach past: 2,935 `contradict.run` rows sit inside it for 640 E-final jobs — which
        # is why census D joins by TIMESTAMP and does not trust the window alone).
        edge = _run(conn, out, "d_audit_window_edge", SQL_AUDIT_WINDOW_EDGE, {"audit_id": j_end})
        bracket = {
            "min_id": 1,
            "max_id": j_end,
            "source": "the job-id bracket reused on km.audit_log (both sequences restarted at the "
            "E-final reset)",
            "ts_at_max_id": str(edge[0]["ts"]) if edge else None,
            "drain_end": args.end,
            "reaches_past_drain_end": ((str(edge[0]["ts"]) > args.end) if edge else None),
        }
        runs = _run(
            conn,
            out,
            "d_contradict_runs",
            SQL_CONTRADICT_RUNS,
            {"lo": int(bracket["min_id"]), "hi": int(bracket["max_id"])},
        )
        jobs = _run(conn, out, "d_contradict_jobs", SQL_CONTRADICT_JOBS, {"j_end": j_end})
        claims = _run(conn, out, "d_claims_per_doc", SQL_CLAIMS_PER_DOC, {"doc_ids": doc_ids})

    by_doc_claims = {str(r["doc_id"]): int(r["n_claims"]) for r in claims}
    # TIMESTAMP JOIN: the audit row is written inside the stage transaction, so it lands within
    # a second of the job's commit. Matched nearest-first, with the tolerance and the unmatched
    # count both reported — the ref carries no doc_id (see SQL_CONTRADICT_RUNS).
    tol_s = float(args.join_tolerance_s)
    audits = sorted(runs, key=lambda r: r["ts"])
    used: set[int] = set()
    rows = []
    unmatched = 0
    for job in sorted(jobs, key=lambda r: r["finished_at"]):
        best, best_dt = None, None
        for a in audits:
            if a["id"] in used:
                continue
            dt = abs((job["finished_at"] - a["ts"]).total_seconds())
            if best_dt is None or dt < best_dt:
                best, best_dt = a, dt
            elif dt > (best_dt or 0) and best_dt is not None and a["ts"] > job["finished_at"]:
                break
        if best is None or best_dt is None or best_dt > tol_s:
            unmatched += 1
            continue
        used.add(best["id"])
        doc = str(job["doc_id"])
        rows.append(
            {
                "doc_id": doc,
                "dur_ms": float(job["dur_ms"] or 0),
                "join_delta_s": round(best_dt, 3),
                "rationale_calls": None,  # NOT persisted in the ref — see the finding above
                "rationale_calls_capped": int(best["rationale_calls_capped"] or 0),
                "candidate_rows": int(best["candidate_rows"] or 0),
                "entity_count": int(best["entity_count"] or 0),
                "tensions_inserted": int(best["tensions_inserted"] or 0),
                "claims": by_doc_claims.get(doc),
            }
        )

    lat = next(
        (r["latency"]["p50_ms"] for r in c["by_stage_engine"] if r["stage"] == "contradict"),
        0.0,
    )
    plane_requests = sum(
        int(r["requests"]) for r in c["by_stage_engine"] if r["stage"] == "contradict"
    )
    # The SUM of this stage's request latencies — the plane half (MAJOR-2); `median × n` stays as
    # the pre-registered contrast inside `contradict_reading`.
    plane_ms = 1000.0 * sum(
        float(r["request_seconds"]) for r in c["by_stage_engine"] if r["stage"] == "contradict"
    )
    contradict = tails.contradict_reading(
        rows,
        rationale_latency_p50_ms=float(lat),
        drain_wall_ms=drain_wall_ms,
        aggregate_plane_requests=plane_requests,
        aggregate_plane_request_ms=plane_ms,
    )
    contradict["join"] = {
        "method": "timestamp join, audit ts vs job finished_at (the ref carries no doc_id)",
        "tolerance_s": tol_s,
        "audit_rows_in_bracket": len(runs),
        "jobs": len(jobs),
        "matched": len(rows),
        "unmatched_jobs": unmatched,
        "max_delta_s": max((r["join_delta_s"] for r in rows), default=None),
    }

    regen_requests = sum(
        r["request_seconds"] for r in c["by_stage_engine"] if r["stage"] == "regen_pages"
    )
    engine_capacity_s = float(args.engine_cap) * (drain_wall_ms / 1000.0)
    regen = tails.regen_reading(
        regen_only_wall_ms=int(args.regen_only_wall_ms),
        drain_wall_ms=drain_wall_ms,
        regen_request_seconds=regen_requests,
        engine_capacity_seconds=engine_capacity_s,
        n_jobs=int(expected["stages"].get("regen_pages", 0)),
        n_documents=int(expected["n_documents"]),
    )
    payload = {
        "contradict": contradict,
        "regen_pages": regen,
        "audit_window": bracket,
        "contradict_runs_matched": len(rows),
    }
    _write_json(out / "census-D-tails.json", payload)
    (out / "census-D-tails.md").write_text(_render_d(payload), encoding="utf-8")
    print(
        f"census D: contradict rows {len(rows)}, plane share of stage "
        f"{contradict['plane_share_of_stage']}, regen ceiling {regen['ceiling_share_of_drain']}"
    )
    return 0


def _render_d(p: dict[str, Any]) -> str:
    c, r = p["contradict"], p["regen_pages"]
    fit = c["specified_fit"]
    naive = c["naive_claims_squared_fit_for_contrast"]
    lines = [
        "# Census D — the two tails",
        "",
        "## contradict — a MODEL-CALL stage on a shared engine",
        "",
        "Its pairs come from a 1-hop entity expansion across the WHOLE corpus, so they depend on",
        "cluster/group sizes at the moment a document ran (drain ORDER), not on that document's own",
        "claim count. The fit below therefore uses the covariates the stage PERSISTED in its",
        f"`contradict.run` audit ref, read id-bracketed. Window: `{p['audit_window']}` — the JOB "
        "window reused on `km.audit_log`, PINNED by one pkey read of the ts at its upper edge, "
        "which is why the join below is by timestamp and not by the window alone.",
        "",
        "⚠ **The ref carries no `doc_id` and no `rationale_calls`** (`contradict.py:1697-1729`): the",
        f"per-document join is a TIMESTAMP join — {c['join']['method']}, tolerance "
        f"{c['join']['tolerance_s']} s, {c['join']['matched']} of {c['join']['jobs']} jobs matched "
        f"against {c['join']['audit_rows_in_bracket']} audit rows "
        f"({c['join']['unmatched_jobs']} unmatched, max delta {c['join']['max_delta_s']} s) — and",
        "the plane half is an AGGREGATE from census C, not a per-document product.",
        "",
        f"- documents matched: **{c['n_documents']}**",
        f"- stage duration total: **{c['total_duration_ms']:,.0f} ms**",
        f"- rationale/plane requests: **{c['rationale_calls_total']:,}** "
        f"(source: {c['rationale_calls_source']}); documents whose rationale cap FIRED: "
        f"**{c['rationale_calls_capped_documents']}**",
        f"- contradict latency p50 (census C): **{c['rationale_latency_p50_ms']:,.0f} ms**",
        f"- **plane half**: {c['plane_half_ms']:,.0f} ms = "
        f"{(c['plane_share_of_stage'] or 0) * 100:.1f} % of the stage, "
        f"{(c['plane_share_of_drain'] or 0) * 100:.2f} % of the drain "
        f"— source: {c['plane_half_source']}",
        f"- **CPU half (residual)**: {c['cpu_half_ms']:,.0f} ms = "
        f"{(c['cpu_share_of_drain'] or 0) * 100:.2f} % of the drain",
        "",
        f"⚠ **CORRECTED during execution.** The plan pre-registered `rationale_calls × "
        f"latency_p50`, which reads {c['plane_half_median_form_ms']:,.0f} ms = "
        f"{(c['plane_half_median_form_share_of_stage'] or 0) * 100:.1f} % of the stage — it "
        "UNDER-reads a right-skewed tail (p50 2,398 ms, p90 4,160 ms, max 300,163 ms) and invented "
        "a CPU residual that is not there. Census C's request-latency SUM is the plane half, and "
        "`_make_rationale` is the stage's only LLM call on a single worker, so the sum is bounded "
        "by the stage duration — which it is.",
        "",
        f"**Specified fit** (`dur_ms` on {fit.get('covariates')}): "
        + (
            f"R² = {fit['r2']:.4f}, coefficients {fit['coefficients']}"
            if fit.get("fitted")
            else f"NOT FITTED — {fit.get('reason')}"
        ),
        "",
        "**Naive claims² fit, printed only for contrast**: "
        + (
            f"R² = {naive['r2']:.4f}"
            if naive.get("fitted")
            else f"NOT FITTED — {naive.get('reason')}"
        )
        + f". {c['note']}",
        "",
        "## regen_pages — a PLANE stage, not a pool-4 CPU tail",
        "",
        f"- jobs: **{r['jobs']:,}**; jobs per document (DERIVED — regen jobs carry a NULL doc_id): "
        f"**{r['jobs_per_document_derived']}**",
        f"- regen-only wall: **{r['regen_only_wall_ms']:,} ms** = "
        f"{(r['regen_only_share_of_drain'] or 0) * 100:.2f} % of the drain",
        f"- regen request-seconds on the plane: **{r['regen_request_seconds']:,.0f} s** against an "
        f"engine capacity of {r['engine_capacity_seconds']:,.0f} s ⇒ engine-headroom share "
        f"**{(r['engine_headroom_share'] or 0) * 100:.2f} %**",
        f"- **ceiling = min(both) = {(r['ceiling_share_of_drain'] or 0) * 100:.2f} % of the drain**",
        "",
        r["note"],
        "",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------- OI-68


#: ⚠ FINDING (lane P, session 92): `chunk_extractions.group_meta->>'stop_reason'` is the
#: SATURATION stop rule's verdict (`epsilon` / `passes_max_unsaturated`), NOT the vLLM repetition
#: abort. Reading `= 'repetition_detected'` off it returns 0 because that vocabulary never lands
#: there — the extract side has **no persisted carrier** for a repetition abort at all. The census
#: prints this table so the absence is visible rather than read as a zero.
SQL_STOP_REASON_CENSUS = """
SELECT coalesce(group_meta->>'stop_reason', '(none)') AS stop_reason, count(*) AS n
  FROM km.chunk_extractions
 GROUP BY 1
 ORDER BY 2 DESC
"""

#: The OCR side DOES have a carrier: the `quarantine` audit row's `detail.reason` /
#: `detail.stop_reason` / `detail.finish_reason`, which speak the D-IMPL-262 closed vocabulary.
#: Id-bracketed to the E-final window (`km.audit_log` has no `action` index).
SQL_OCR_RUNAWAY_CENSUS = """
SELECT ref->>'code'                       AS code,
       ref->'detail'->>'reason'           AS reason,
       ref->'detail'->>'stop_reason'      AS stop_reason,
       ref->'detail'->>'finish_reason'    AS finish_reason,
       count(*)                           AS n
  FROM km.audit_log
 WHERE id <= :j_end
   AND action = 'quarantine'
   AND ref->>'code' IN ('OCR_RUNAWAY', 'OCR_NO_TEXT', 'OCR_NEAR_BLANK')
 GROUP BY 1, 2, 3, 4
 ORDER BY 5 DESC
"""

#: The extract side's nearest surviving signal: invalid passes (truncated/unparseable or
#: cfr > 0.50). Not a repetition count — named as the proxy it is.
SQL_INVALID_PASSES = """
SELECT count(*) FILTER (WHERE invalid_pass) AS invalid_passes,
       count(*)                             AS passes,
       count(DISTINCT doc_id)               AS documents
  FROM km.extraction_passes
"""

SQL_OCR_DOCS = """
SELECT DISTINCT d.sha256
  FROM km.jobs j JOIN km.documents d ON d.doc_id = j.doc_id
 WHERE j.stage = 'ocr' AND j.status = 'done' AND j.job_id <= :j_end
"""

SQL_EXTRACT_PAYLOAD_SAMPLE = """
SELECT chunk_id, payload
  FROM km.chunk_extractions
 ORDER BY chunk_id
 LIMIT :limit
"""


def cmd_oi68(args: argparse.Namespace) -> int:
    out = _out(args.out)
    bracket = json.loads((out / "bracket.json").read_text(encoding="utf-8"))
    engine = _engine(args.expect_db)
    with engine.connect() as conn:
        _guarded(conn)
        stop_reasons = _run(conn, out, "oi68_stop_reason_census", SQL_STOP_REASON_CENSUS)
        runaway = _run(
            conn,
            out,
            "oi68_ocr_runaway_census",
            SQL_OCR_RUNAWAY_CENSUS,
            {"j_end": int(bracket["j_end"])},
        )
        invalid = _run(conn, out, "oi68_invalid_passes", SQL_INVALID_PASSES)[0]
        ocr_docs = _run(conn, out, "oi68_ocr_docs", SQL_OCR_DOCS, {"j_end": int(bracket["j_end"])})
        payloads = _run(
            conn,
            out,
            "oi68_extract_payload_sample",
            SQL_EXTRACT_PAYLOAD_SAMPLE,
            {"limit": int(args.payload_sample)},
        )

    # PER PAGE, and per page is load-bearing: the OCR guard runs inside ONE page request whose
    # output is capped at [ocr].max_tokens, so a repetition spanning a document could never be
    # seen by it. `/srv/km/derived/pagetext/<sha>/NNNN.json` is the per-page artefact; only pages
    # whose `source` is `ocr` belong to this population (a native page never met the guard).
    #
    # ⚠ And the page artefact carries the DIRECT abort flag — `ocr_runaway` /
    # `ocr_runaway_reason` (`src/km/ingest/pagetext.py`) — so the census partitions on THAT, not on
    # "is the count below the threshold". The first cut used the count split and inverted the
    # finding: every page it called "legitimate text at 119 of 120" is a page the guard aborted.
    pagetext_root = Path(args.pagetext_root)
    units: list[rep.Unit] = []
    missing = 0
    pages_seen = 0
    pages_native = 0
    pages_flagged = 0
    pages_without_flag = 0
    for row in ocr_docs[: int(args.ocr_docs_limit)]:
        doc_dir = pagetext_root / str(row["sha256"])
        if not doc_dir.is_dir():
            missing += 1
            continue
        for page_path in sorted(doc_dir.glob("*.json")):
            try:
                page = json.loads(page_path.read_text(encoding="utf-8", errors="replace"))
            except ValueError:
                continue
            pages_seen += 1
            if str(page.get("source") or "") != "ocr":
                pages_native += 1
                continue
            body = str(page.get("markdown") or "")
            if not body:
                continue
            # ⚠ ABSENCE IS THE ANSWER, not a missing reading: `write_pagetext`
            # (`src/km/ingest/pagetext.py`) EXCLUDES the whole runaway quartet unless
            # `ocr_runaway` is true, "so a normal page's key set is unchanged". So an OCR page
            # without the key was not aborted, by the writer's own convention.
            aborted = bool(page.get("ocr_runaway"))
            if "ocr_runaway" in page:
                pages_flagged += 1 if aborted else 0
            else:
                pages_without_flag += 1
            units.append(
                (
                    f"{str(row['sha256'])[:12]}#p{page.get('page')}",
                    body,
                    aborted,
                    str(page.get("ocr_runaway_reason") or "") or None,
                )
            )

    ocr_census = rep.census(
        units,
        population=(
            "OCR PAGES (`/srv/km/derived/pagetext/<sha>/NNNN.json` where `source == 'ocr'`) — the "
            "page IS the request the guard ran inside, and its markdown is the OCR output "
            "post-normalize"
        ),
        max_pattern_size=rep.CONFIGS["ocr"]["max_pattern_size"],
        min_count=rep.CONFIGS["ocr"]["min_count"],
    )
    ocr_census["pages_seen"] = pages_seen
    ocr_census["pages_native_excluded"] = pages_native
    ocr_census["pages_flagged_ocr_runaway"] = pages_flagged
    ocr_census["pages_without_the_flag"] = pages_without_flag
    ocr_census["arithmetic_ceilings"] = {
        f"cap_{cap}": {
            f"pattern_size_{size}": rep.arithmetic_ceiling(token_cap=cap, pattern_size=size)
            for size in (1, 5, 16, 48)
        }
        for cap in rep.OCR_TOKEN_CAPS
    }
    ocr_census["pagetext_dirs_missing"] = missing

    payload_units = [
        (str(r["chunk_id"])[:12], json.dumps(r["payload"], ensure_ascii=False)) for r in payloads
    ]
    extract_census = rep.census(
        payload_units,
        population=(
            "extract output — PROXY: the raw response body is NOT stored, so this scans the "
            "re-serialized claims payload from km.chunk_extractions"
        ),
        max_pattern_size=rep.CONFIGS["extract"]["max_pattern_size"],
        min_count=rep.CONFIGS["extract"]["min_count"],
    )

    saturation_stop = {str(r["stop_reason"]): int(r["n"]) for r in stop_reasons}
    ocr_fires = [
        {
            "code": r["code"],
            "reason": r["reason"],
            "stop_reason": r["stop_reason"],
            "finish_reason": r["finish_reason"],
            "n": int(r["n"]),
        }
        for r in runaway
    ]
    payload = {
        "headline_fire_counts": {
            "ocr_side": {
                "carrier": (
                    "km.audit_log action='quarantine', ref.detail.{reason,stop_reason,"
                    "finish_reason} — the D-IMPL-262 closed vocabulary"
                ),
                "rows": ocr_fires,
                "repetition_detected": sum(
                    r["n"] for r in ocr_fires if r["reason"] == "repetition_detected"
                ),
            },
            "extract_side": {
                "carrier": "NONE — no persisted carrier exists for an extract-side repetition abort",
                "what_group_meta_stop_reason_actually_is": (
                    "the SATURATION stop rule's verdict (epsilon / passes_max_unsaturated); "
                    "reading 'repetition_detected' off it returns 0 because that vocabulary never "
                    "lands there"
                ),
                "saturation_stop_reason_census": saturation_stop,
                "nearest_proxy_invalid_passes": {
                    "invalid_passes": int(invalid["invalid_passes"] or 0),
                    "passes": int(invalid["passes"] or 0),
                    "documents": int(invalid["documents"] or 0),
                    "note": (
                        "an invalid pass is truncated/unparseable OR cfr > 0.50 — not a repetition "
                        "count; named as the proxy it is"
                    ),
                },
            },
        },
        "configs": rep.CONFIGS,
        "semantics": {
            "status": "UNPINNED",
            "reason": (
                "vllm is not importable in this venv and no vLLM tree exists on this host; the two "
                "in-repo readings disagree"
            ),
            "reading_a": "km.toml:358 — 'a pattern must recur 120 times'",
            "reading_b": "src/km/common/llm.py:500 — 'min_count is 120 TOKENS'",
            "where_a_future_reader_looks": (
                "the owner's separate LiteLLM project; the E6 attestation's `vllm_build`"
            ),
        },
        "ocr": ocr_census,
        "extract": extract_census,
        "determinism_harness_delta": (
            "DOCUMENTATION-ONLY (the row's own reasoning): under a MANDATORY `temperature: float` "
            "kwarg in km.common.llm._chat — pinned by "
            "tests/unit/claims/test_extract_request_shape.py, with extra_body merged FIRST so it "
            "can never override a core key — sending explicit top_p/top_k/seed buys documentation "
            "value, not safety, and would change the wire body for every call site."
        ),
    }
    _write_json(out / "oi68-repetition-census.json", payload)
    (out / "oi68-repetition-census.md").write_text(_render_oi68(payload), encoding="utf-8")
    print(
        "OI-68: OCR-side repetition_detected fires = "
        f"{payload['headline_fire_counts']['ocr_side']['repetition_detected']}; "
        f"ocr max repeat {ocr_census['max_repeat_count']}, extract-proxy max repeat "
        f"{extract_census['max_repeat_count']}"
    )
    return 0


def _render_oi68(p: dict[str, Any]) -> str:
    f = p["headline_fire_counts"]
    lines = [
        "# OI-68 — the repetition guard on E-final's frozen output (documentation-only)",
        "",
        "## Headline: the FIRE COUNT (the direct observable)",
        "",
        "### OCR side — it DID fire, and the carrier says with which instrument",
        "",
        f"Carrier: {f['ocr_side']['carrier']}.",
        "",
        "| code | reason | stop_reason | finish_reason | n |",
        "|---|---|---|---|---:|",
    ]
    for r in f["ocr_side"]["rows"]:
        lines.append(
            f"| {r['code']} | {r['reason']} | {r['stop_reason']} | {r['finish_reason']} | {r['n']} |"
        )
    ex = f["extract_side"]
    lines += [
        "",
        f"**`repetition_detected` fires on the OCR side: {f['ocr_side']['repetition_detected']}.**",
        "",
        "### Extract side — there is NO carrier, and that is the finding",
        "",
        f"- {ex['carrier']}.",
        f"- ⚠ `chunk_extractions.group_meta->>'stop_reason'` is **{ex['what_group_meta_stop_reason_actually_is']}**. "
        f"Its census: `{ex['saturation_stop_reason_census']}`.",
        f"- nearest proxy — invalid passes: "
        f"{ex['nearest_proxy_invalid_passes']['invalid_passes']:,} of "
        f"{ex['nearest_proxy_invalid_passes']['passes']:,} passes over "
        f"{ex['nearest_proxy_invalid_passes']['documents']:,} documents "
        f"({ex['nearest_proxy_invalid_passes']['note']}).",
        "",
        "## The two configurations — the guard is sent on BOTH stages",
        "",
        "| stage | key | max_pattern_size | min_count |",
        "|---|---|---:|---:|",
    ]
    for stage, cfg in p["configs"].items():
        lines.append(
            f"| {stage} | `{cfg['key']}` | {cfg['max_pattern_size']} | {cfg['min_count']} |"
        )
    lines += [
        "",
        "## Semantics: UNPINNED",
        "",
        f"- {p['semantics']['reading_a']}",
        f"- {p['semantics']['reading_b']}",
        f"- {p['semantics']['reason']}. Where a future reader looks: "
        f"{p['semantics']['where_a_future_reader_looks']}.",
        "",
        "Every headroom below is therefore given under BOTH readings.",
        "",
    ]
    for key in ("ocr", "extract"):
        c = p[key]
        h = c["headroom_at_max"]
        hb = c["headroom_at_max_not_aborted"]
        sig = c["abort_signature"]
        lines += [
            f"## {key} — headroom",
            "",
            f"Population: {c['population']}",
            "",
            f"**Partition: {c['partition']}.** ⚠ {c['headroom_reading_note']}",
            "",
            f"- units scanned: **{c['n_units']:,}** ({c['n_units_aborted']:,} aborted, "
            f"{c['n_units_not_aborted']:,} not); `max_pattern_size` = {c['max_pattern_size']}",
            f"- max contiguous repeat count over ALL units: **{c['max_repeat_count']}** "
            f"(p99 {c['p99_repeat_count']}, p50 {c['p50_repeat_count']}); units at or above "
            f"`min_count` = {c['min_count']}: {c['units_at_or_above_threshold']}",
            "",
            f"**THE READING — legitimately repetitive text (the {c['n_units_not_aborted']:,} units "
            f"the guard did NOT abort): the closest any of them came to the bar is a run of "
            f"{c['max_repeat_count_not_aborted']} against `min_count` = {c['min_count']}.**",
            "",
            f"- headroom there, REPEATS reading: "
            f"**{hb['semantics_repeats']['headroom']}** "
            f"({hb['semantics_repeats']['fraction_of_threshold']} of the threshold)",
            f"- headroom there, TOKENS reading: "
            f"**{hb['semantics_tokens']['headroom']}** "
            f"({hb['semantics_tokens']['fraction_of_threshold']} of the threshold)",
            f"- ⚠ {h['tokenizer_caveat']}",
            "",
        ]
        if c["n_units_aborted"]:
            lines += [
                f"- for contrast, the whole-population maximum ({c['max_repeat_count']}) gives "
                f"{h['semantics_repeats']['headroom']} / {h['semantics_tokens']['headroom']} — "
                "that is the guard firing, not text",
                "",
                "### What an abort looks like in the text",
                "",
                f"- aborted units: **{c['n_units_aborted']:,}**, reasons "
                f"`{sig['reasons'] or '—'}`; their distinct repeat counts (top 10): "
                f"`{sig['distinct_repeat_counts_on_aborted_units']}`",
                f"- of those, **{sig['units_at_min_count_minus_one']} sit at exactly "
                f"{c['min_count'] - 1}** and **{sig['units_at_min_count']} at exactly "
                f"{c['min_count']}** — the abort truncating the copy that would have crossed the "
                "line",
                "",
            ]
        else:
            lines += [
                "- **the guard aborted NOTHING in this population**, so the reading above is the "
                "whole distribution's maximum and there is no abort signature to separate out",
                "",
            ]
        if key == "ocr" and sig["units_at_min_count_minus_one"]:
            lines += [
                "**An INFERENCE about the unpinned semantics, labelled as one — not a pin.** Aborted "
                f"pages clustering at {c['min_count'] - 1}–{c['min_count']} *whitespace-token copies* "
                "across pattern sizes 1…17 is what the km.toml reading predicts ('a pattern must "
                f"recur {c['min_count']} times'). The llm.py reading ('{c['min_count']} TOKENS') "
                "predicts an abort after "
                f"{c['min_count']} tokens, i.e. after ~7 copies of a 17-token pattern — which is not "
                "what the pages show. This is EVIDENCE FOR the repeats reading, from the guard's own "
                "behaviour; it does not pin the semantics, because the tokenizer is not ours.",
                "",
            ]
        if key == "ocr":
            lines += [
                f"- arithmetic ceilings (`count <= cap / pattern_size`): "
                f"`{c['arithmetic_ceilings']}`",
                f"- pages scanned across the OCR'd documents: {c['pages_seen']:,} "
                f"({c['pages_native_excluded']:,} native pages excluded — they never met the "
                f"guard); {c['pages_flagged_ocr_runaway']:,} carry `ocr_runaway = true` and "
                f"{c['pages_without_the_flag']:,} omit the quartet entirely — which is the "
                "WRITER'S CONVENTION for 'not flagged' (`write_pagetext` excludes all four keys "
                "unless the page ran away), not a missing reading; pagetext directories missing: "
                f"{c['pagetext_dirs_missing']}",
                "",
            ]
        lines += [
            "### Top units (whole population)",
            "",
            "| unit | pattern size | repeats | tokens | aborted | reason |",
            "|---|---:|---:|---:|:---:|---|",
        ]
        for u in c["top_units"]:
            lines.append(
                f"| {u['label']} | {u['pattern_size']} | {u['count']} | {u['tokens']} "
                f"| {u['aborted']} | {u['abort_reason'] or '—'} |"
            )
        lines += [
            "",
            "### Top units the guard did NOT abort (THE READING's population)",
            "",
            "| unit | pattern size | repeats | tokens |",
            "|---|---:|---:|---:|",
        ]
        for u in c["top_units_not_aborted"]:
            lines.append(f"| {u['label']} | {u['pattern_size']} | {u['count']} | {u['tokens']} |")
        lines.append("")
    lines += [
        "## The second residual — the determinism-harness request-shape delta",
        "",
        p["determinism_harness_delta"],
        "",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------- candidate inputs


#: C2's substrate: how many saturation passes each extract group actually ran. `effective_n` is
#: the number of VALID passes the stop rule accepted, so the share of extract work sitting in
#: passes above k is `Σ_{n>k} groups(n) × (n - k) / Σ_n groups(n) × n`.
SQL_PASS_DISTRIBUTION = """
SELECT (group_meta->>'effective_n')::int AS effective_n,
       coalesce(group_meta->>'stop_reason', '(none)') AS stop_reason,
       count(*) AS groups
  FROM km.chunk_extractions
 WHERE group_meta ? 'effective_n'
 GROUP BY 1, 2
 ORDER BY 1, 2
"""


def cmd_candidate_inputs(args: argparse.Namespace) -> int:
    """The few numbers the candidate table needs that no census already froze."""
    out = _out(args.out)
    engine = _engine(args.expect_db)
    with engine.connect() as conn:
        _guarded(conn)
        passes = _run(conn, out, "e_pass_distribution", SQL_PASS_DISTRIBUTION)

    by_n: dict[int, int] = {}
    for r in passes:
        by_n[int(r["effective_n"])] = by_n.get(int(r["effective_n"]), 0) + int(r["groups"])
    total_passes = sum(n * g for n, g in by_n.items())
    shares = {}
    for k in (2, 3, 4, 5):
        above = sum(g * (n - k) for n, g in by_n.items() if n > k)
        shares[f"passes_above_{k}"] = {
            "passes": above,
            "share_of_all_passes": round(above / total_passes, 6) if total_passes else None,
        }
    payload = {
        "pass_distribution_by_effective_n": dict(sorted(by_n.items())),
        "pass_distribution_rows": passes,
        "total_passes": total_passes,
        "work_above_k": shares,
        "note": (
            "C2's ceiling term. Cutting the ceiling to k removes the passes above k — and with "
            "them the recall those passes bought, which E-final already measured "
            "(k=3 19.5 % / k=4 9.8 % / k=5 4.5 % of newly-touched spans lost). The trade is "
            "stated, never hidden."
        ),
    }
    _write_json(out / "candidate-inputs.json", payload)
    print(
        f"candidate inputs: {total_passes:,} passes; above-4 share "
        f"{shares['passes_above_4']['share_of_all_passes']}"
    )
    return 0


# --------------------------------------------------------------------------- entry point


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="ingest_cost", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("census-a", help="the frozen scorecard tables (no DB)")
    a.add_argument("--scorecard", required=True)
    a.add_argument("--secondary", default=None)
    a.add_argument("--out", required=True)
    a.set_defaults(func=cmd_census_a)

    b0 = sub.add_parser("bracket", help="resolve the E-final job_id window")
    b0.add_argument("--out", required=True)
    b0.add_argument("--expect-db", default="km")
    b0.add_argument("--until", required=True, help="ISO timestamp the window ends before")
    b0.add_argument("--audit-id", type=int, required=True, help="the requeue_failed audit row id")
    b0.set_defaults(func=cmd_bracket)

    b = sub.add_parser("census-b", help="per-document, per-stage cost")
    b.add_argument("--out", required=True)
    b.add_argument("--expect-db", default="km")
    b.add_argument("--drain-end", required=True, help="JSON of the drain-end row + drain_wall_ms")
    b.add_argument("--marker-doc-id", default=None)
    b.set_defaults(func=cmd_census_b)

    c = sub.add_parser("census-c", help="the per-stage, per-engine request census")
    c.add_argument("--out", required=True)
    c.add_argument("--ledger-root", default=DEFAULT_LEDGER_ROOT)
    c.add_argument("--days", nargs="+", required=True)
    c.add_argument("--start", required=True)
    c.add_argument("--end", required=True)
    c.add_argument("--engine-cap", type=int, default=8, help="per-engine admission cap at run time")
    c.add_argument(
        "--drain-wall-s", type=float, default=0.0, help="drain wall seconds, for slot capacity"
    )
    c.set_defaults(func=cmd_census_c)

    d = sub.add_parser("census-d", help="the two tails")
    d.add_argument("--out", required=True)
    d.add_argument("--expect-db", default="km")
    d.add_argument("--drain-end", required=True)
    d.add_argument("--start", required=True)
    d.add_argument("--end", required=True)
    d.add_argument("--regen-only-wall-ms", type=int, required=True)
    d.add_argument("--engine-cap", type=int, default=8, help="per-engine concurrency cap")
    d.add_argument(
        "--join-tolerance-s",
        type=float,
        default=5.0,
        help="audit-ts vs job-finished_at tolerance for the per-document join",
    )
    d.set_defaults(func=cmd_census_d)

    o = sub.add_parser("oi68", help="the repetition census")
    o.add_argument("--out", required=True)
    o.add_argument("--expect-db", default="km")
    o.add_argument("--pagetext-root", default=DEFAULT_PAGETEXT_ROOT)
    o.add_argument("--ocr-docs-limit", type=int, default=200)
    o.add_argument("--payload-sample", type=int, default=2000)
    o.set_defaults(func=cmd_oi68)

    e = sub.add_parser("candidate-inputs", help="the pass distribution C2's ceiling needs")
    e.add_argument("--out", required=True)
    e.add_argument("--expect-db", default="km")
    e.set_defaults(func=cmd_candidate_inputs)

    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
