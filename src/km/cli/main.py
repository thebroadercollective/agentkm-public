"""`km` CLI. Wave 0 ships `km status` (NFR-8 single-command status + host pre-flight);
Wave 3a adds `km ingest submit|watch` (Task 5) and `km worker` / `km ingest progress`
plus the pipeline section of `km status` (Task 14, addendum M21).
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import logging
import math
import os
import re
import shutil
import sys
import time
import uuid
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click
from sqlalchemy import text

from km.common.config import (
    REPO_ROOT,
    SOURCE_TYPES,
    cfg_value,
    effective_config,
    load_config,
    system_phase,
)
from km.common.db import get_corpus_engine, get_engine, make_engine, process_plane
from km.common.degradations import census_scope as _census_scope

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.engine import Connection

    from km.common.config import Config

# km.source_type enum values (migration 0001) — for --source-type validation. The tuple
# now lives in km.common.config (single home; OI-66) and is re-exported here so the
# --source-type Choice validator and any importer of km.cli.main.SOURCE_TYPES keep working.
__all__ = ["SOURCE_TYPES"]

# Single host target (wave-6b phase 2 collapse): there is one profile now, sized against
# this box's PERMANENT ceiling — see deploy/postgres/km.conf's header. The old dev(16GB)/
# prod(32GB) split is gone; PROD_TARGET_GB=32 was unreachable on this host and would have
# made the pre-campaign pre-flight permanently unstartable.
# 2026-11-23 (session 143, Packet A of docs/plans/session-143/wave-10-pre-reset-plan.md section 7.3; owner-ruled
# R-143-27, under the R-143-1 direction): the host is 48 GiB / 24 usable cores (DEP.22), was 20 GB / 16 cores. Live read:
# MemTotal 48 GiB, nproc 24, so the pre-flight reads OK with the +0.5 GiB slack below.
HOST_TARGET_GB = 48
HOST_TARGET_CORES = 24

# 30 GB floor for the free-disk-space pre-flight (~12% of this host's single 251 GB
# volume, 228 GB free as measured in wave-6b phase 2 prep — `/`, /srv/km/raw,
# /srv/km/derived, and pg_dump staging all share it, see CLAUDE.md). Sized for headroom
# on: an HNSW index-build workspace (NFR-2's 10x headroom over the ~0.34 GB initial-corpus
# index is ~3.35 GB), a pg_dump staging copy of the live DB, and raw/derived artifact
# growth (500-1000 initial docs + ~100/week steady state). Provisional like km.conf's
# sizing — revisit once corpus-scale storage is actually measured.
MIN_FREE_GB = 30

OK = "OK  "
WARN = "WARN"
FAIL = "FAIL"
#: A neutral, REPORT-ONLY reading (plan citefail R2, R-122-13): rendered `[i]`, never a ✓ that
#: reads as approval, never amber, and never counted into `problems` (the exit code).
INFO = "INFO"

# --- Test seam (Wave 6b phase 2 B1) ---------------------------------------------------
# `km status`'s host/disk pre-flight measures the REAL container, which makes the
# shortfall (blocking) path impossible to exercise on a host that actually meets the
# target — including this one. These KM_STATUS_FORCE_* env vars let a test substitute
# the MEASURED value only; the target constants, the comparison, and the exit-code logic
# are untouched, so this cannot be used to silence a genuine shortfall by relaxing a
# threshold — it can only make the reported measurement wrong, and `km status` says so
# loudly (see the "TEST OVERRIDE ACTIVE" line below) whenever any of them is set.
_FORCE_MEM_ENV = "KM_STATUS_FORCE_MEM_GB"
_FORCE_CORES_ENV = "KM_STATUS_FORCE_CORES"
_FORCE_FREE_ENV = "KM_STATUS_FORCE_FREE_GB"


def _measured_mem_gb() -> float:
    override = os.environ.get(_FORCE_MEM_ENV)
    return float(override) if override else _host_mem_gb()


def _measured_cores() -> int:
    override = os.environ.get(_FORCE_CORES_ENV)
    return int(override) if override else (os.cpu_count() or 0)


def _measured_free_gb(path: Path) -> float:
    override = os.environ.get(_FORCE_FREE_ENV)
    if override:
        return float(override)
    return shutil.disk_usage(path).free / (1024**3)


# Display order for pipeline stages in status/progress output (cosmetic ONLY —
# the authoritative stage list is km.orchestrator.stages.ALL_STAGES, which is
# deliberately not imported at module level: it pulls every handler module,
# and `km status` must stay light and must never crash on a handler dep).
# ⚠ Being a hand-kept copy is exactly how `figure` went missing (OI-308, A8/D-IMPL-259):
# an absent stage is not merely unsorted, it renders alphabetically AFTER every known one.
# tests/unit/cli/test_status_stage_order.py pins this against ALL_STAGES.
_PIPELINE_STAGE_ORDER = (
    "identify",
    "parse",
    "ocr",
    "figure",
    "normalize",
    "langdetect",
    "chunk",
    "embed",
)


def _stage_display_order(stages_present) -> list[str]:
    known = [s for s in _PIPELINE_STAGE_ORDER if s in stages_present]
    extra = sorted(s for s in stages_present if s not in _PIPELINE_STAGE_ORDER)
    return known + extra


def _fmt_age(age_s: float | None) -> str:
    """Human-friendly in-flight age: '-' when nothing is running, else the coarsest
    unit down to seconds (e.g. '12s', '4m03s', '1h02m09s') — enough precision to
    judge "slow vs hung" at a glance without a stopwatch (OI-54)."""
    if age_s is None:
        return "-"
    total = max(0, int(age_s))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m:02d}m{s:02d}s"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


#: OI-54: heartbeats (core.make_heartbeat) refresh a running job's claimed_at every
#: heartbeat_interval_s (default 60s) between units of work — a job that's missed
#: several heartbeat cycles is worth an operator's attention even though it isn't
#: yet at stale_running_timeout_s (default 7200s, the reaper's hard requeue
#: threshold). Deliberately a small multiple of the heartbeat cadence, not the reaper
#: threshold: by the time a job reaches THAT, the operator has already had roughly an
#: hour of warning here.
_AGE_WARN_HEARTBEATS = 3


def _age_is_stale(age_s: float | None, heartbeat_interval_s: float) -> bool:
    return age_s is not None and age_s > _AGE_WARN_HEARTBEATS * heartbeat_interval_s


def _jobs_stage_detail(
    stage: str,
    s: dict,
    running_age_s: dict,
    heartbeat_interval_s: float,
    held_by_stage: dict | None = None,
) -> tuple[bool, str]:
    """(is_problem, detail-string) for one stage's job-status line, OI-54 in-flight
    age included: a running job held far beyond a normal heartbeat cadence is flagged
    inline rather than only silently counted in `running=N`. Plan OUTAGE Row 2 (H): when
    the stage has queued jobs of HELD documents, ``held=<n>`` is appended — ``queued=``
    stays the histogram's count, held included (the histogram is never reduced)."""
    age = running_age_s.get(stage)
    stale = _age_is_stale(age, heartbeat_interval_s)
    detail = f"queued={s['queued']} running={s['running']} done={s['done']} failed={s['failed']}"
    held_n = int((held_by_stage or {}).get(stage, 0) or 0)
    if held_n:
        detail += f" held={held_n}"
    if s["running"]:
        # NOT the job's runtime: make_heartbeat refreshes claimed_at every <=60s, so this
        # is time-since-last-heartbeat. A healthy 25-minute embed job reads last_beat=45s.
        # That is the right signal for STALE detection and the wrong one for runtime.
        detail += f" last_beat={_fmt_age(age)}"
        if stale:
            detail += " [STALE? no heartbeat seen recently]"
    return stale, detail


def _held_line(held: dict | None) -> tuple[str, str]:
    """Plan OUTAGE Row 2 (H) (R-122-32): (status, detail) for the "held documents" line — WARN
    when any document is held (a deliberate operator state, but never a silent one)."""
    n = int((held or {}).get("documents", 0) or 0)
    if not n:
        return OK, "0"
    return WARN, f'{n}  (km jobs release --doc-id <uuid> --reason "<why>")'


def _echo_progress(data: dict, heartbeat_interval_s: float = 60.0) -> None:
    """Render `orchestrator.progress()` (per-stage job histogram + docs by status),
    with OI-54 in-flight age per stage and plan OUTAGE Row 2 (H)'s held counts."""
    click.echo("jobs:")
    if not data["jobs"]:
        click.echo("  (none)")
    running_age_s = data.get("running_age_s", {})
    held = data.get("held") or {}
    for stage in _stage_display_order(data["jobs"]):
        s = data["jobs"][stage]
        _stale, detail = _jobs_stage_detail(
            stage, s, running_age_s, heartbeat_interval_s, held.get("jobs_by_stage")
        )
        click.echo(f"  {stage:<12} {detail}")
    click.echo("documents:")
    docs = data["documents"]
    click.echo("  " + (" ".join(f"{k}={v}" for k, v in sorted(docs.items())) or "(none)"))
    _held_status, held_detail = _held_line(held)
    click.echo(f"held documents: {held_detail}")


#: Session-4 D-1/D-10: the extract stage FLAGS a doc (documents.meta.extract_gate) and
#: KEEPS its claims rather than quarantining it, so the doc stays status='active' and
#: shows up on NO existing status line. Nothing else in this codebase reads an arbitrary
#: `meta` key (the title is read via documents.title) — a flag nothing queries is a
#: silent degradation, the exact class OI-29 records, and the justification for keeping
#: the claims at all rests on the flag being visible. Hence this line.
#: OI-720 (R-135-4, OI-707) — the document statuses that have LEFT the corpus. R-135-4 kept the
#: rejected documents' rows in the store ('rejected' is terminal), so every store-wide census line
#: below counts the LIVE corpus and prints the retired share SEPARATELY (it never moves a line's
#: status). 'superseded' is the other terminal exit. Every other status is live — including the
#: in-flight intake/processing, whose regions/flags a drain must still see. The shared contract is
#: written in eval/reports/session-136/lanes/status/REPORT.txt §CONTRACT.
# Join (session 136, controller): ONE definition — the km health readers' census_scope contract.
RETIRED_DOC_STATUSES: tuple[str, ...] = _census_scope.EXCLUDED_DOC_STATUSES
_RETIRED_IN = "(" + ", ".join(f"'{s}'" for s in RETIRED_DOC_STATUSES) + ")"
_RETIRED_WORDS = "/".join(RETIRED_DOC_STATUSES)


def _retired_note(n: int, unit: str, by_code: dict[str, int] | None = None) -> str:
    """`` · +N <unit> on rejected/superseded docs EXCLUDED (CODE=n, …) (OI-720)`` — "" at zero, so a
    store with no retired rows renders every census line byte for byte as before."""
    if not n:
        return ""
    codes = (
        " (" + ", ".join(f"{c}={k}" for c, k in sorted(by_code.items())) + ")" if by_code else ""
    )
    return f" · +{n} {unit} on {_RETIRED_WORDS} docs EXCLUDED{codes} (OI-720)"


def _split_by_code(rows: Iterable[Any]) -> tuple[dict[str, int], dict[str, int]]:
    """``(live {code: n}, retired {code: n})`` from rows carrying ``code``, ``retired``, ``n``."""
    live: dict[str, int] = {}
    retired: dict[str, int] = {}
    for r in rows:
        bucket = retired if r["retired"] else live
        bucket[r["code"]] = bucket.get(r["code"], 0) + int(r["n"])
    return live, retired


_EXTRACT_GATE_COUNT_SQL = text(
    "SELECT COALESCE(meta->'extract_gate'->>'code', 'UNKNOWN') AS code,"
    f"       status::text IN {_RETIRED_IN} AS retired, count(*) AS n"
    "  FROM km.documents WHERE meta ? 'extract_gate' GROUP BY 1, 2"
)


def _extract_gate_split(conn: Connection) -> tuple[dict[str, int], dict[str, int]]:
    """``(live {code: n}, retired {code: n})`` for extract-gate-flagged docs (OI-720)."""
    return _split_by_code(conn.execute(_EXTRACT_GATE_COUNT_SQL).mappings())


def _extract_gate_counts(conn: Connection) -> tuple[int, dict[str, int]]:
    """(total, {code: n}) for extract-gate-flagged LIVE docs — the live subset of the
    /admin/quarantine triage view's `meta ? 'extract_gate'` rows (that view lists rejected docs
    too); OI-720: rejected/superseded docs are counted by `_extract_gate_split`, never here."""
    by_code = _extract_gate_split(conn)[0]
    return sum(by_code.values()), by_code


def _extract_gate_detail(
    total: int, by_code: dict[str, int], retired: dict[str, int] | None = None
) -> str:
    """Count + per-code breakdown. Says "advisory" out loud: these docs are ACTIVE and
    their claims were KEPT — an operator must not read this line as "quarantined".
    OI-720: ``retired`` (rejected/superseded docs) is named after it, never counted in it."""
    note = _retired_note(sum((retired or {}).values()), "doc(s)", retired)
    if not total:
        return "0" + note
    codes = ", ".join(f"{c}={n}" for c, n in sorted(by_code.items()))
    return (
        f"{total} ({codes}) — advisory: claims KEPT, docs active; triage in /admin/quarantine"
        + note
    )


# --- R-122-13 / R-122-25 (plan citefail R2): the report-only ungrounded-share line ----------
#
# documents.meta.extract_grounding (written by the extract stage on every gate-evaluated run)
# carries U = the pooled VALIDATOR-REJECTED share of the latest run's claims — not a fabrication
# share (OI-603: today's grounding rejects supported claims too). The line counts documents with
# U > 0.50 among those with a reading; `rate` is JSON null on a 0/0 (no reading), and `->>` maps
# that null to SQL NULL, so it can never count as clean. A reading renders INFO; only a failed query
# renders WARN ("query FAILED"); neither enters `problems`. One aggregate over km.documents (no
# index on meta: a small-table scan, ~830 rows; EXPLAIN in the citefail lane run root).
#: OI-720: every aggregate reads LIVE documents only (``NOT retired``); ``n_retired`` counts the
#: rejected/superseded documents carrying a reading, named separately on the line.
_UNGROUNDED_SHARE_SQL = text(
    "WITH g AS ("
    "  SELECT substr(sha256, 1, 8) AS sha8,"
    "         (meta->'extract_grounding'->>'rate')::float8 AS rate,"
    "         (meta->'extract_grounding'->>'raw_claims')::int AS raw,"
    "         meta->'extract_grounding'->>'rule' AS rule,"
    f"         status::text IN {_RETIRED_IN} AS retired"
    "    FROM km.documents WHERE meta ? 'extract_grounding')"
    " SELECT COALESCE(array_agg(DISTINCT rule) FILTER (WHERE rule IS NOT NULL AND NOT retired),"
    "                 '{}') AS rules,"
    "        count(*) FILTER (WHERE rate IS NOT NULL AND NOT retired) AS n_reading,"
    "        count(*) FILTER (WHERE rate IS NULL AND NOT retired) AS n_null,"
    "        count(*) FILTER (WHERE rate >= 1.0 AND NOT retired) AS n_full,"
    "        count(*) FILTER (WHERE rate IS NOT NULL AND retired) AS n_retired,"
    "        COALESCE(jsonb_agg(jsonb_build_object('sha8', sha8, 'rate', rate, 'raw', raw)"
    "                           ORDER BY rate DESC, raw DESC)"
    "                 FILTER (WHERE rate > 0.5 AND NOT retired),"
    "                 '[]'::jsonb) AS over"
    "   FROM g"
)

#: How many listed documents the detail names before "+N more" — EXCEPT that every U = 1.0
#: document is always named (R-122-25: "flagged loudly at the top"), whatever this width.
_UNGROUNDED_LIST_WIDTH = 10


def _ungrounded_share_detail(
    *,
    n_reading: int,
    n_null: int,
    n_full: int,
    over: list[dict],
    rules: list[str] | None = None,
    n_retired: int = 0,
) -> str:
    """Pure formatter: `<N> of <M> docs with a reading (<K> no reading; <Z> at 100%) — …`.

    Lists the documents over the bar sorted by U descending, ties by raw_claims descending (so a
    3-claim document reads as one), shows every U = 1.0 document regardless of the width, then
    fills up to `_UNGROUNDED_LIST_WIDTH` and ends with "+N more".

    OI-603 lane L2 (PLAN-r5 Q10): ``rules`` = the distinct ``extract_grounding.rule`` values read.
    When any is not ``doc_grounding.v1`` (a v2 run's U counts UNSUPPORTED + NO_READING) the line
    names them — ``[rules: …]`` — so a mixed or v2 population is never read as the v1 quantity. A
    v1-only store renders today's text byte for byte."""
    head_rules = ""
    if rules and any(r != "doc_grounding.v1" for r in rules):
        head_rules = f" [rules: {', '.join(sorted(rules))}]"
    rows = sorted(over, key=lambda r: (-float(r["rate"]), -int(r["raw"] or 0)))
    fulls = [r for r in rows if float(r["rate"]) >= 1.0]
    rest = [r for r in rows if float(r["rate"]) < 1.0]
    shown = fulls + rest[: max(0, _UNGROUNDED_LIST_WIDTH - len(fulls))]
    head = (
        f"{len(rows)} of {n_reading} docs with a reading ({n_null} no reading; "
        f"{n_full} at 100%) — report-only, no gate; validator-rejected share, not fabrication"
        f"{head_rules}{_retired_note(n_retired, 'doc(s) with a reading')}"
    )
    if not shown:
        return head
    listed = ", ".join(f"{r['sha8']} U={float(r['rate']):.3f} n={r['raw']}" for r in shown)
    more = len(rows) - len(shown)
    return f"{head}: {listed}" + (f" (+{more} more)" if more else "")


def _ungrounded_share_line(conn: Connection) -> tuple[str, str]:
    """(status, detail) — INFO on a reading (report-only: never WARN/FAIL, never a `problems`
    increment); WARN only when the query itself fails (rolled back, F3) — a failed instrument
    is not a report-only reading, and an `[i]` would hide it from a reader scanning for `!`
    (OI-29). WARN never touches `problems` either (plan citefail FOLD LOG s123-branch)."""
    try:
        r = conn.execute(_UNGROUNDED_SHARE_SQL).mappings().one()
    except Exception as exc:  # noqa: BLE001 — status must never crash
        _abort_recover(conn)
        return WARN, f"query FAILED: {str(exc).splitlines()[0]}"
    return INFO, _ungrounded_share_detail(
        n_reading=int(r["n_reading"]),
        n_null=int(r["n_null"]),
        n_full=int(r["n_full"]),
        over=list(r["over"] or []),
        rules=list(r["rules"] or []),
        n_retired=int(r["n_retired"] or 0),
    )


def _quarantined_regions_line(
    regions: dict[str, int], retired: dict[str, int] | None = None
) -> tuple[str, str]:
    """(status, detail) for OPEN region quarantines (km.doc_regions). Distinct from
    `quarantined docs`: an OCR_RUNAWAY / OCR_CONF abort quarantines a page RANGE, not the
    whole document, so no doc-scope counter ever moves for it — this line is the ONLY
    surface for that loss (OI-61 / OI-29). WARN when any LIVE region is quarantined, OK at 0.
    OI-720: ``retired`` (regions on rejected/superseded docs) is named, never counted or WARNed."""
    total = sum(regions.values())
    note = _retired_note(sum((retired or {}).values()), "region(s)", retired)
    if not total:
        return OK, "0" + note
    codes = ", ".join(f"{c}={n}" for c, n in sorted(regions.items()))
    return WARN, f"{total} ({codes})" + note


#: OI-720: the region census, split live / retired. A main.py-LOCAL query on purpose — the
#: `progress_snapshot` `regions` key is quarantine-scoped by a pinned contract (see the
#: `_DEGRADED_REGIONS_SQL` note below); km.doc_regions is small (~650 rows on STORE-W) and the
#: join is by the documents primary key.
_QUARANTINED_REGIONS_SPLIT_SQL = text(
    "SELECT r.quarantine_code AS code, d.status::text IN "
    f"{_RETIRED_IN} AS retired, count(*) AS n"
    "  FROM km.doc_regions r JOIN km.documents d USING (doc_id)"
    " WHERE r.status = 'quarantined' GROUP BY 1, 2"
)


def _quarantined_regions_split(conn: Connection) -> tuple[dict[str, int], dict[str, int]]:
    """``(live {code: n}, retired {code: n})`` for OPEN region quarantines (OI-720)."""
    return _split_by_code(conn.execute(_QUARANTINED_REGIONS_SPLIT_SQL).mappings())


def _quarantined_regions_status(
    conn: Connection, snapshot_regions: dict[str, int]
) -> tuple[str, str]:
    """The rendered region line. F3 convention: if the split read fails, fall back to the progress
    snapshot's (unsplit) counts, WARN, and say so — never a green lie, never a crash."""
    try:
        live, retired = _quarantined_regions_split(conn)
    except Exception as exc:  # noqa: BLE001 — status must never crash
        _abort_recover(conn)
        _st, detail = _quarantined_regions_line(snapshot_regions)
        return WARN, (
            f"{detail} (rejected/superseded split UNREADABLE: {str(exc).splitlines()[0]})"[:240]
        )
    return _quarantined_regions_line(live, retired)


# --- OI-1330: acknowledged / new / standing failed jobs and quarantines -----------------


def _ack_splits(conn: Connection) -> tuple[Any, Any, str | None]:
    """``(jobs split, quarantine split, error)`` from :mod:`km.health.ack`. F3 convention: a failed
    read returns ``(None, None, why)`` and the lines fall back to the bare counts, WARN, and say so."""
    from km.common.jsonl import jsonl_lines
    from km.health import ack

    try:
        jobs_sp, q_sp = ack.read_splits(conn)
    except Exception as exc:  # noqa: BLE001 — status must never crash
        _abort_recover(conn)
        return None, None, (jsonl_lines(str(exc)) or [""])[0][:200]  # OI-740: split on "\n" only
    return jobs_sp, q_sp, None


def _failed_jobs_line(total: int, sp: Any, err: str | None) -> tuple[str, str, str]:
    """``(status, label, detail)``. WARN only for UNACKNOWLEDGED failures (OI-1330); an acknowledged
    standing failure is named with its audit row, never hidden; an unreadable split WARNs."""
    from km.health import ack

    if sp is None:
        return (
            WARN if total or err else OK,
            "failed jobs",
            f"{total}" + (f" (acknowledged/new split UNREADABLE: {err})" if err else ""),
        )
    if not total and not sp.unacknowledged:
        return OK, "failed jobs", "0"
    return (
        WARN if sp.unacknowledged else OK,
        "failed jobs",
        f"{total} — {ack.describe_unacked(sp, 'failed jobs')}{ack.describe_acks(sp)}",
    )


def _quarantined_docs_line(n: int, sp: Any, err: str | None) -> tuple[str, str, str]:
    """``(status, label, detail)`` for document-scope quarantines: every UNACKNOWLEDGED one is NAMED
    by document id and code (OI-1330 (3)); WARN while any is unacknowledged."""
    from km.health import ack

    if sp is None:
        return (
            WARN if n or err else OK,
            "quarantined docs",
            f"{n}" + (f" (acknowledged/new split UNREADABLE: {err})" if err else ""),
        )
    docs = sp.only("doc_quarantine")
    if not n and not docs.unacknowledged:
        return OK, "quarantined docs", "0"
    return (
        WARN if docs.unacknowledged else OK,
        "quarantined docs",
        f"{n} — {ack.describe_unacked(docs, 'quarantined docs')}{ack.describe_acks(docs)}",
    )


def _regions_ack_overlay(status: str, detail: str, sp: Any) -> tuple[str, str]:
    """The region line, re-statused on its UNACKNOWLEDGED regions (OI-1330) and naming them. Without
    a split the line is unchanged (its own reader's WARN stands)."""
    from km.health import ack

    if sp is None:
        return status, detail
    regions = sp.only("region_quarantine")
    if not regions.unacknowledged and not regions.acknowledged:
        return status, detail
    if regions.unacknowledged or "UNREADABLE" in detail:  # a failed census read keeps its WARN
        st = WARN
    else:
        st = OK
    return st, (
        f"{detail} · {ack.describe_unacked(regions, 'quarantined regions')}{ack.describe_acks(regions)}"
    )


# --- OI-143: DEGRADED regions ---------------------------------------------------------
#
# `km.doc_regions` carries a `status` column over the FULL km.doc_status enum, but every
# consumer in this codebase filtered `status='quarantined'` — so rows written with
# `status='degraded'` were invisible everywhere (`km status`, /admin/quarantine, the
# frontend). Two producers mint them: the ejr residual-truncation recorder
# (`EXTRACT_TRUNCATED`, session 15e) and the OCR force-accept path (`OCR_NO_TEXT` /
# `OCR_RUNAWAY` — 21 such rows exist in `km` today, and they predate EXTRACT_TRUNCATED).
# A degraded region is NOT page loss: the text/claims were kept, but a region of the
# document is knowingly worse than the pipeline's contract. Invisible-but-kept is the exact
# OI-29 silent-degradation class, hence this line.
#
# Deliberately a main.py-LOCAL query (the `_TRUNCATION_POSTURE_SQL` precedent), NOT an
# addition to `orchestrator.core.progress_snapshot`: that snapshot's top-level key set is
# pinned by tests/unit/orchestrator/test_progress_observability.py and its `regions` key is
# quarantine-scoped by contract. Widening it here would change a pinned contract for a
# read-only status line.
_DEGRADED_REGIONS_SQL = text(
    "SELECT COALESCE(r.quarantine_code, 'UNKNOWN') AS code,"
    f"       d.status::text IN {_RETIRED_IN} AS retired, count(*) AS n"
    "  FROM km.doc_regions r JOIN km.documents d USING (doc_id)"
    " WHERE r.status = 'degraded' GROUP BY 1, 2"
)


def _degraded_regions_split(conn: Connection) -> tuple[dict[str, int], dict[str, int]]:
    """``(live {code: n}, retired {code: n})`` for degraded regions (OI-720)."""
    return _split_by_code(conn.execute(_DEGRADED_REGIONS_SQL).mappings())


def _degraded_regions_detail(
    by_code: dict[str, int], retired: dict[str, int] | None = None
) -> tuple[str, str]:
    """(status, detail) for degraded regions: `<total> (CODE=n, CODE=n) — …`.

    The breakdown is whatever codes the DB holds — NO code label is hardcoded. The producer
    set is open (force-accept today, EXTRACT_TRUNCATED after the ejr deploy, whatever comes
    next), and a hardcoded label would silently hide the codes it did not anticipate, which
    is the failure mode this line exists to prevent. Pure formatter: unit-tested with no DB.
    """
    total = sum(by_code.values())
    # OI-720: regions on rejected/superseded docs are named, never counted or WARNed.
    note = _retired_note(sum((retired or {}).values()), "region(s)", retired)
    if not total:
        return OK, "0" + note
    codes = ", ".join(f"{c}={n}" for c, n in sorted(by_code.items()))
    return WARN, (
        f"{total} ({codes}) — claims KEPT/advisory, docs active; "
        "includes force-accepted and region-accepted regions; triage in /admin/quarantine" + note
    )


def _degraded_regions_line(conn: Connection) -> tuple[str, str]:
    """Count degraded `km.doc_regions` rows per code and format them.

    Best-effort on the F3 convention (`_truncation_posture_line`): a DB without the table
    reads OK/"—"; any OTHER query error WARNs — never a green lie when the alerting query
    itself failed. Either way the aborted transaction is rolled back so the REST of the
    report still renders."""
    from psycopg.errors import UndefinedColumn, UndefinedTable

    try:
        by_code, retired = _degraded_regions_split(conn)
    except Exception as exc:  # noqa: BLE001 — status must never crash
        _abort_recover(conn)
        orig = getattr(exc, "orig", exc)
        if isinstance(orig, UndefinedTable | UndefinedColumn):
            return OK, "— (km.doc_regions not present)"
        return WARN, f"query FAILED: {str(exc).splitlines()[0]}"
    return _degraded_regions_detail(by_code, retired)


# --- OI-181 R7: the PAGE-LINT posture -------------------------------------------------
#
# The OI-181 census's standing complaint was that no surface anywhere reported the synthesis
# plane's health: how many entity pages are actually published, how many are DARK (current_rev
# = 0 — never published a revision, or retired by OI-197), and how big the lint-blocked backlog
# is. Those three numbers are exactly what the remediation campaign is measured on, and until
# this line they were three ad-hoc SQL queries an operator had to know to write.
#
# OI-201 posture: `km.pages` is small (one row per entity/topic page) and NO vector column is
# selected, grouped, or ordered — the counts are FILTERed aggregates over a plain scan of that
# table. The open-lint count is served by `review_items_open_idx` (partial on status='open'),
# so it is bounded by the OPEN queue, not the full ~1.3M-row review history.
_PAGE_COUNTS_SQL = text(
    "SELECT count(*) FILTER (WHERE current_rev <> 0) AS published,"
    "       count(*) FILTER (WHERE current_rev = 0) AS zero_rev"
    "  FROM km.pages WHERE kind = 'entity'"
)

_OPEN_LINT_DIFFS_SQL = text(
    "SELECT count(*) FROM km.review_items"
    " WHERE kind = 'page_diff' AND status = 'open' AND ref->>'basis' = 'lint'"
)


def _page_lint_detail(*, published: int, zero_rev: int, open_lint: int) -> tuple[str, str]:
    """(status, detail) for the page-lint line. Pure formatter — unit-tested with no DB.

    WARN (never FAIL) on either a dark page or an open lint item: both are real degradations of
    the synthesis plane, but both are the standing, owner-known posture of this corpus — turning
    a pre-flight red on them would train the operator to ignore the exit code."""
    detail = (
        f"{published} published entity page(s) · {zero_rev} zero-revision · "
        f"{open_lint} open lint page_diff(s)"
    )
    if zero_rev or open_lint:
        # R-136-98 (OI-719 CLOSED, "no regression"): the STORE-W residual read 161 stale lint-blocked of 74,717
        # entity pages (0.22 %) — below R-107-5's 0.58 % (which closed OI-181) and the 1.48 % escalation reference
        # (eval/reports/session-136/oi719/km-census/p01_oi719_page_plane.km.20261031T065855Z.out). The ruling of
        # record is R-136-98; the owner judges any later regression (R-107-5).
        return WARN, detail + (
            " — lint-blocked/dark residual: ruled no regression (R-136-98; OI-719 closed, OI-181 closed by R-107-5)"
        )
    return OK, detail


def _page_lint_counts(conn: Connection) -> dict[str, int]:
    row = conn.execute(_PAGE_COUNTS_SQL).mappings().one()
    return {
        "published": int(row["published"] or 0),
        "zero_rev": int(row["zero_rev"] or 0),
        "open_lint": int(conn.execute(_OPEN_LINT_DIFFS_SQL).scalar_one() or 0),
    }


def _page_lint_line(conn: Connection) -> tuple[str, str]:
    """Read the three counts and format them. F3 convention (`_degraded_regions_line`): any
    query failure WARNs and rolls back, so an aborted transaction cannot truncate the rest of
    the report."""
    try:
        counts = _page_lint_counts(conn)
    except Exception as exc:  # noqa: BLE001 — status must never crash
        _abort_recover(conn)
        return WARN, f"query FAILED: {str(exc).splitlines()[0]}"
    return _page_lint_detail(**counts)


#: OI-397 (b)+(a) — the per-stratum SUPPRESSION aggregate AND the `NOT extract_eligible ⇒ no
#: claims` invariant, in ONE statement over ONE scan (round-2 R2-5). Both readings need the same
#: set of chunks, so they are taken together and measured together.
#:
#: MEASURED before it was added (charter MAJOR-5's rule, applied to 397(b) as well):
#: `EXPLAIN (ANALYZE, BUFFERS)` on the live `km` reads **13.2 ms / 4,455 shared buffers** against
#: the probe section's 1,320 ms budget — affordable, so it renders live.
#: `eval/reports/session-92/w8-3/lane-S/oi359-oi397-cost.json`.
#:
#: `NOT graphic_dropped` is OI-323's rule: count chunks by the FLAG, never by the text predicate.
#: OI-720: the VOLUME counts live documents only (``on_retired`` names the rejected/superseded
#: share separately); the INVARIANT is counted store-wide — a breach on a retired document is
#: still a breach of the construction.
_SUPPRESSION_SQL = text(
    "SELECT d.source_type::text AS source_type, ch.language,"
    f"       count(*) FILTER (WHERE d.status::text NOT IN {_RETIRED_IN}) AS suppressed,"
    "       count(*) FILTER ("
    f"           WHERE ch.retrievable AND d.status::text NOT IN {_RETIRED_IN}"
    "       ) AS searchable_only,"
    f"       count(*) FILTER (WHERE d.status::text IN {_RETIRED_IN}) AS on_retired,"
    "       count(*) FILTER ("
    "           WHERE EXISTS (SELECT 1 FROM km.claims cl WHERE cl.chunk_id = ch.chunk_id)"
    "       ) AS invariant_violations"
    "  FROM km.chunks ch JOIN km.documents d USING (doc_id)"
    " WHERE NOT ch.extract_eligible AND NOT ch.graphic_dropped"
    " GROUP BY 1, 2 ORDER BY 3 DESC"
)


def _suppression_line(conn: Connection) -> tuple[str, str]:
    """OI-397 — suppression volume per `source_type × language`, and the invariant that must hold.

    (b) the AGGREGATE: `retrievable AND NOT extract_eligible` is a DESIGNED state (D-IMPL-267
    row 9 / D-IMPL-269 figure recovery, OI-76 front matter), so the number is a posture, not a
    defect — but a stratum whose front-matter rule OVER-suppresses (recall loss) or UNDER-
    suppresses (silent claim inflation) was invisible, which is what OI-397 (b) was filed about.

    (a) the INVARIANT: `NOT extract_eligible ⇒ ZERO `km.claims` rows on that chunk`. True by
    construction — `extract_eligible` is set at chunk insert, the only later mutation is the
    D-IMPL-269 reversal which runs `km reextract` (deleting that chunk's claims first), and the
    extractor selects `extract_eligible AND retrievable` at both sites. A violation is therefore
    a real breach and reads FAIL, not WARN.
    """
    try:
        rows = list(conn.execute(_SUPPRESSION_SQL).mappings())
    except Exception as exc:  # noqa: BLE001 — status must never crash
        _abort_recover(conn)
        return WARN, f"query FAILED: {str(exc).splitlines()[0]}"
    # OI-720: a cell held only by rejected/superseded documents is not a live cell; its chunks are
    # named in the retired note, and its invariant breaches still count (store-wide).
    retired_n = sum(int(r.get("on_retired") or 0) for r in rows)
    violations = sum(int(r["invariant_violations"]) for r in rows)
    note = _retired_note(retired_n, "chunk(s)")
    rows = [r for r in rows if int(r["suppressed"])]
    if not rows and not violations:
        return OK, "no suppressed chunks" + note
    total = sum(int(r["suppressed"]) for r in rows)
    searchable = sum(int(r["searchable_only"]) for r in rows)
    top = ", ".join(
        f"{r['source_type']}/{r['language']} {int(r['suppressed']):,}" for r in rows[:4]
    )
    more = f" (+{len(rows) - 4} more cell(s))" if len(rows) > 4 else ""
    detail = (
        f"{total:,} chunk(s) not extract-eligible in {len(rows)} cell(s) — {top}{more}; "
        f"{searchable:,} of them searchable-only (a DESIGNED state: D-IMPL-267/269 figure "
        f"recovery, OI-76 front matter and OI-1226 collapsed table rows){note}"
        if rows
        else "no live suppressed chunks" + note  # Fable r1 NOTE-1: a retired-only breach
    )
    if violations:
        return FAIL, (
            f"{detail}; ⚠ INVARIANT BREACH: {violations:,} suppressed chunk(s) CARRY CLAIMS — "
            "`NOT extract_eligible` must mean zero claims (km.claims.extract selects "
            "`extract_eligible AND retrievable`; the D-IMPL-269 reversal re-extracts)"
        )
    return OK, f"{detail}; invariant holds (0 suppressed chunks carry claims)"


#: OI-359 — canonical claims held by SUPPORTED-tier languages that sit AT OR BELOW the
#: spot-check chunk threshold, i.e. cells that can never become DUE and so carry canonical trust
#: with no instrument behind them (E-final finding E-59: 4,516 claims across seven cells).
#:
#: ⚠ NOT rendered live, and the reason is MEASURED (charter MAJOR-5, round-2 R2-4). `km.claims`
#: has no `(language)` index and `paper/eu` is `claims.language = 'eu'` INSIDE an `en` document,
#: so a `documents.language` narrowing would MISS it; the aggregate is a full scan —
#: `EXPLAIN (ANALYZE, BUFFERS)` on the live `km`: **108.5 ms / 46,359 shared buffers (≈ 362 MB
#: of buffer traffic)** per invocation. It FITS the 1,320 ms section budget, but `km status` is
#: run constantly and OI-201's rule is about query COST, not wall time, so the number lives
#: behind the on-demand `km strata volume` and the status line is a zero-query POINTER.
#: The `health.snapshot` route is NOT available to this lane (it needs a `km health` check,
#: which §6 gives lane H); an index for it is a PROPOSAL to lane H's 0047. Measurement:
#: `eval/reports/session-92/w8-3/lane-S/oi359-oi397-cost.json`.
_VOLUME_SQL = text(
    "SELECT c.source_type::text AS source_type, c.language, count(*) AS n"
    "  FROM km.claims c"
    " WHERE NOT c.advisory AND c.superseded_by IS NULL"
    " GROUP BY 1, 2"
)


def _sub_threshold_volume(conn: Connection, cfg_toml: dict) -> tuple[list[dict], int]:
    """(rows, threshold) — canonical claims in SUPPORTED-tier cells at or below the threshold."""
    from km.claims.spot_check import DUE_COUNTS_SQL
    from km.common.lang import Tier, first_class, spot_check_chunk_threshold, tier_of

    threshold = int(spot_check_chunk_threshold(cfg_toml))
    chunks = {r.language: int(r.n) for r in conn.execute(DUE_COUNTS_SQL)}
    fc = first_class(cfg_toml)
    out: list[dict] = []
    for row in conn.execute(_VOLUME_SQL).mappings():
        code = str(row["language"])
        if code in fc or code in ("und", "mixed"):
            continue
        if tier_of(code, cfg=cfg_toml) is not Tier.SUPPORTED:
            continue
        if chunks.get(code, 0) > threshold:
            continue  # this language CAN be checked — it is `lang.spot_check_due`'s business
        out.append(
            {
                "source_type": str(row["source_type"]),
                "language": code,
                "claims": int(row["n"]),
                "chunks": chunks.get(code, 0),
            }
        )
    out.sort(key=lambda r: -r["claims"])
    return out, threshold


def _sentinel_pin_line(
    cfg: Config, latest: dict[str, dict[str, Any]] | None = None
) -> tuple[str, str]:
    """(status, detail) for the pinned embed sentinel reference vectors (review m1 / OI-116).

    `LLMClient._load_sentinel_reference` degrades to None when no pin file exists — the C2b
    reference check is then SILENTLY skipped while the canary keeps reporting green. Since
    R-122-38 that C2b is the standing canary's and the re-pin's (production text requests carry
    no sentinels unless `[embeddings].integrity_sentinels` is on), so this line gates the only
    C2b that normally runs. The pins
    are gitignored on purpose (host- and serving-window-specific; an embedding vector is
    content that must not leave the network), so "absent" is the normal state of a fresh
    checkout and MUST be visible rather than inferred. Local files only — this never calls
    an endpoint. Aliases are phase-resolved, so a retrieval-phase host is unpinned even with
    ingestion pins on disk.

    OI-519 (session 112): each present pin is also read for its engine ``serve_identity``. A
    pin WITHOUT one is a LEGACY pin (its C2b misses cannot be classified) → WARN naming
    `--stamp-identity`; a pin whose last audited re-pin was made on an EQUAL identity carries
    ``identity_equal: true`` on this line (Fable r1 fold 1b); ``latest`` (the newest canary
    row per alias, read in the DB block by ``embed_health.latest_canary_rows``) adds the
    `--stamp-identity` hint when a PASSING probe found the recorded identity stale (r2 fold 4).
    """
    from km.common import embed_pin
    from km.common.config import embed_text_model, embed_visual_model
    from km.common.llm import _sentinel_reference_path

    try:
        models = [embed_text_model(cfg), embed_visual_model(cfg)]
    except Exception as exc:  # noqa: BLE001 — status must never crash
        return WARN, f"phase resolution FAILED: {str(exc).splitlines()[0]}"
    missing = [m for m in models if not _sentinel_reference_path(m).exists()]
    notes: list[str] = []
    warn = False
    for m in models:
        if m in missing:
            continue
        doc = embed_pin.load_pin_doc(_sentinel_reference_path(m))
        if embed_pin.pin_identity(doc) is None:
            warn = True
            notes.append(
                f"{m}: legacy pin (no serve_identity — a C2b miss cannot be classified); "
                f'`km embed-probe --stamp-identity --reason "<why>"` while it passes'
            )
        repin = (doc or {}).get(embed_pin.REPIN_KEY)
        if isinstance(repin, dict) and repin.get("identity_equal") is True:
            notes.append(
                f"{m}: last re-pin identity_equal: true ({repin.get('at')}; reason "
                f"{repin.get('reason')!r})"
            )
        row = (latest or {}).get(m)
        if row and row.get("passed"):
            stale = (row.get("detail") or {}).get("serve_identity_stale")
            if isinstance(stale, dict) and stale:
                warn = True
                notes.append(embed_pin.stale_message(m, stale))
    tail = ("; " + "; ".join(notes)) if notes else ""
    if not missing:
        return (WARN if warn else OK), "pinned for " + ", ".join(models) + tail
    return WARN, (
        "no reference pin for "
        + ", ".join(missing)
        + " — the sentinel-vs-reference check is SKIPPED (canary still reads green); "
        'fix: `km embed-probe --write-reference --reason "<why>"` (add `--endpoint visual` '
        "for the visual alias)" + tail
    )


# (H5) Scope to a RECENT window so a single old recovered truncation does not latch WARN forever —
# km status reports current posture, and extraction_passes.created_at gives the window.
# OI-720: live documents in the headline, the rejected/superseded share in `retired_*` (named, never WARNed).
_TRUNCATION_POSTURE_SQL = text(
    "SELECT COALESCE(SUM(p.truncation_failures)"
    f"         FILTER (WHERE d.status::text NOT IN {_RETIRED_IN}), 0) AS truncation_failures,"
    "       COALESCE(SUM(p.salvaged_chunks)"
    f"         FILTER (WHERE d.status::text NOT IN {_RETIRED_IN}), 0) AS salvaged_chunks,"
    "       COALESCE(SUM(p.truncation_failures)"
    f"         FILTER (WHERE d.status::text IN {_RETIRED_IN}), 0) AS retired_truncation_failures,"
    "       COALESCE(SUM(p.salvaged_chunks)"
    f"         FILTER (WHERE d.status::text IN {_RETIRED_IN}), 0) AS retired_salvaged_chunks"
    "  FROM km.extraction_passes p JOIN km.documents d USING (doc_id)"
    " WHERE p.created_at > now() - interval '24 hours'"
)


def _truncation_posture_line_detail(agg: dict) -> tuple[str, str]:
    """(status, detail) for the extract truncation posture (Track 3), over the last 24h. WARN when
    any batch truncated in the window (salvage/soft-gate keep the claims, but a truncation is still a
    discoverable degradation — OI-29); OK at zero. Pure formatter over the aggregate row so it
    unit-tests with no DB. The 24h window (H5) keeps this from latching WARN permanently after one
    recovered truncation."""
    trunc = int(agg.get("truncation_failures", 0))
    salvaged = int(agg.get("salvaged_chunks", 0))
    r_trunc = int(agg.get("retired_truncation_failures", 0) or 0)
    r_salv = int(agg.get("retired_salvaged_chunks", 0) or 0)
    note = (
        f" · +trunc={r_trunc} salvaged={r_salv} on {_RETIRED_WORDS} docs EXCLUDED (OI-720)"
        if r_trunc or r_salv
        else ""
    )
    if not trunc and not salvaged:
        return OK, "0" + note
    return WARN, (
        f"trunc={trunc} salvaged={salvaged} in 24h (claims KEPT via salvage/soft-gate)" + note
    )


def _abort_recover(conn: Connection) -> None:
    """Roll back the shared `km status` connection after a swallowed query error.

    Every F3 "best-effort" status line catches its own query failure and returns a WARN/"—"
    line instead of crashing — but a failed statement leaves Postgres' transaction ABORTED, and
    every LATER status query then dies with InFailedSqlTransaction. That turns one absent table
    into a silently truncated report: the extract-gate, saturation, embed-canary and lane-gate
    lines vanish and the run reports a spurious `[✗] connection` problem. Suppressing the
    alerting tail is exactly the silent degradation OI-29 forbids, so every swallowing handler
    MUST call this before returning. The rollback itself is best-effort — status never crashes."""
    try:
        conn.rollback()
    except Exception:  # noqa: BLE001 — a dead connection is reported by the caller's own line
        pass


def _truncation_posture_line(conn: Connection) -> tuple[str, str]:
    """Aggregate the 0021 per-pass truncation/salvage columns and format them.

    Best-effort on the F3 convention used by `_saturation_status_line`: a DB the 0021 migration
    has not reached yet (the columns do not exist) reads OK/"—" rather than crashing `km status`
    — migrations reach `km` at deploy, and the migration line already FAILs when the ledger is
    behind, so this line must not double-report it as a crash. Any OTHER query error WARNs; it
    must never render a green lie when the query itself failed. Either way the aborted
    transaction is rolled back (`_abort_recover`) so the REST of the report still renders."""
    from psycopg.errors import UndefinedColumn, UndefinedTable

    try:
        row = conn.execute(_TRUNCATION_POSTURE_SQL).mappings().one()
    except Exception as exc:  # noqa: BLE001 — status must never crash
        _abort_recover(conn)
        orig = getattr(exc, "orig", exc)
        if isinstance(orig, UndefinedTable | UndefinedColumn):
            return OK, "— (migration 0021 not applied)"
        return WARN, f"query FAILED: {str(exc).splitlines()[0]}"
    return _truncation_posture_line_detail(dict(row))


def _saturation_status_line(conn: Connection, cfg: object) -> str:
    """`km status` line for the Part A saturation store (Task 8): flagged citation_fail_rate
    strata (Trap 3) + docs at passes_max unsaturated (OI-29 saturation health).

    Best-effort by design — but only the DOCUMENTED pre-0012 case (no extraction_passes /
    chunk_extractions.group_meta) reads OK/"—". F3: EVERY OTHER exception (a bad-cast run_id, a
    query error) renders WARN, never a green check — `km status` must never crash, but it must
    never LIE that alerting is healthy when the alerting query itself failed. Thresholds are
    PROVISIONAL (re-derived on clean canon)."""
    from psycopg.errors import UndefinedColumn, UndefinedTable

    from km.claims.extract import _ext_cfg
    from km.evalx.saturation import citation_fail_rate_rollup, saturation_health

    ext = _ext_cfg(getattr(cfg, "toml", cfg))
    try:
        rollup = citation_fail_rate_rollup(conn, ext)
        health = saturation_health(conn, ext)
    except Exception as exc:  # noqa: BLE001 — status must never crash
        _abort_recover(conn)  # else the aborted tx kills every later status query
        orig = getattr(exc, "orig", exc)
        if isinstance(orig, UndefinedTable | UndefinedColumn):
            # The ONLY green-safe failure: the 0012 migration has not reached this DB.
            return _line(OK, "saturation store", "— (migration 0012 not applied)")
        # F3: anything else (e.g. a non-uuid run_id failing the ::uuid cast) is a REAL failure
        # of the alerting path — WARN, do not report a healthy green.
        return _line(WARN, "saturation store", f"query FAILED: {str(exc).splitlines()[0]}")
    flagged = [r for r in rollup if r.flagged]
    if not rollup and health.n_docs == 0:
        return _line(OK, "saturation store", "— (no saturation runs yet)")
    # S119 ALERTS row D1 (R-120-4 Q2 D1) — INTERIM, until the ruled R-108-19 stop-rule flip
    # (`saturation_stop_signal = "spans_new"`), which is this row's re-read TRIGGER: the
    # unsaturated share is REPORT-ONLY (its PROVISIONAL bar read amber on ~74-79 % of documents
    # and masked the citation_fail arm; gate audit A8/B11). Its count stays in the text. A
    # flagged stratum or an invalid-pass storm (F5: a storm doc vanishes from the rollup) still
    # warns.
    problem = bool(flagged) or health.n_invalid_storm > 0
    parts = []
    if flagged:
        parts.append(
            "citation_fail flagged: "
            + ", ".join(f"{r.source_type}/{r.language}({r.flag_reason})" for r in flagged)
        )
    else:
        parts.append(f"citation_fail: {len(rollup)} strata clean")
    parts.append(
        f"unsaturated {health.n_unsaturated}/{health.n_docs} (max {health.gate.threshold:.0%})"
        " (report-only; bar PROVISIONAL, gate audit B11)"
    )
    if health.n_invalid_storm:  # F5: truncation-storm docs vanish from the citation rollup
        parts.append(f"invalid-storm {health.n_invalid_storm}")
    # F4: the uniform-depression cross-check is OFF until anchor_expected is measured on clean
    # canon (it MUST NOT be derived on dirty canon). Make that OFF-state visible, not silent.
    if float(ext.get("citation_rollup_anchor_expected", 0.0) or 0.0) == 0.0:
        parts.append("uniform-check OFF (anchor_expected unset — set at gate-e)")
    return _line(WARN if problem else OK, "saturation store", "; ".join(parts) + " [PROVISIONAL]")


#: OI-185 — which `km.embed_probe` kinds the "embed canary" line may SCORE, and which it may
#: only REPORT. `km.embed_probe` is a shared ledger (km.common.embed_health.EVENT_KINDS), so
#: the split is load-bearing, not cosmetic:
#:   * scored — live embedding-SERVING evidence: the standing canary probe plus the inline
#:     in-request detector (`inline_failed` / `inline_recovered`, written by embed_texts). A
#:     `NOT passed` row in any of these is a real serving anomaly and FAILs the line.
#:   * `selftest` — REPORTED, never scored: it records `passed=false` BY DESIGN (a passing
#:     selftest would mean the deployed detector is broken), so scoring it manufactures a
#:     permanent FAIL. It is still named in the line so the row is not invisible either.
#:   * `dup_scan` — on NEITHER list. It is a periodic corpus-wide summary, not a probe, and it
#:     has its own `embed dup scan` line with its own (non-latching, non-windowed) semantics.
#:     Rendering it here WAS the OI-185 defect: one condition double-reported under two labels,
#:     one of them wrong, latched on a rolling 24 h window so it self-cleared at 23:32Z while
#:     the underlying duplicate-embedding condition was completely unchanged.
CANARY_SCORING_KINDS = ("canary", "inline_failed", "inline_recovered")
CANARY_REPORTED_KINDS = (*CANARY_SCORING_KINDS, "selftest")


def _embed_health_detail(
    ev: dict,
    hours: int = 24,
    now: datetime | None = None,
    *,
    phase: str | None = None,
    unserved_models: Sequence[str] = (),
    identity_notes: Sequence[str] = (),
    recovery: dict | None = None,
) -> tuple[str, str]:
    """(status, detail) for the OI-116 embed-serving canary. PURE formatter.

    OI-519: ``identity_notes`` (``embed_health.serve_identity_notes`` over the newest canary
    row per served alias) are appended to the line — the C2b-miss classification ("serve
    config changed since pin (…)", "no READABLE identity field moved — …", "identity unknown
    (legacy pin)") and the passing-but-stale `--stamp-identity` hint. They never change the
    status: a classified miss is still a FAILED probe.

    Consumes `embed_health.recent_events(..., kinds=CANARY_REPORTED_KINDS)`. Four states:
    FAIL on any failed row among CANARY_SCORING_KINDS while the latest probes still fail;
    WARN "recovered at <t>; N FAILED probe(s) in <hours> h" once `recovery` (from
    `embed_health.canary_recovery`) says every served alias has completed K consecutive clean canary
    probe RUNS since the window's last scored failure (owner ruling R-131-10, OI-481 (d) — before
    it a recovered outage read FAIL for a whole day); WARN when no `canary` row exists in the
    window (the timer never ran — the OI-29 silent-degradation case); otherwise OK, which
    needs a window holding no scored failure at all.

    The "never ran" test is on the `canary` kind SPECIFICALLY, not on the row count: inline
    rows only appear when pipeline traffic is flowing, so a window full of them still means
    nobody is bounding a bad window with the standing probe.

    OI-368 — THE CANARY COUNT IS PHASE-SCOPED. `km.embed_probe` carries rows for BOTH phases'
    embed aliases, and only one phase is served at a time, so a phase swap used to paint a 24 h
    FAIL with nothing wrong: at the E-final 01:37Z switch the window still held 12 failed
    `km-embed-*-ingestion` canary rows while every served alias was clean. `recent_events`
    splits those out (`n_*_unserved`); they are NOT hidden — whenever any exist this line names
    HOW MANY, on WHICH aliases, and WHICH resolved phase excluded them, because a row nobody
    can see is the degradation this surface exists to prevent, and the resolved phase is itself
    a thing that can be wrong (env `KM_SYSTEM_PHASE` outranks the toml).

    ⚠ Only `canary` rows are ever demoted. An out-of-phase `inline_failed` row is a REAL failed
    embed from a process still driving the old alias (a worker not restarted after the flip) —
    it scores, and the `n_total`/`n_failed` numbers below include it.
    """
    del now  # signature parity with the other detail formatters; no time math needed here
    from km.common.embed_health import scored_failure_summary

    by_kind = ev.get("by_kind") or {}
    # ONE computation of "the scored kinds", shared with `km health` (Fable r1 MINOR-1).
    summ = scored_failure_summary(ev, CANARY_SCORING_KINDS)
    scored = summ["scored"]
    n_total = summ["n_total"]
    n_failed = summ["n_failed"]
    n_canary = int((by_kind.get("canary") or {}).get("n_total", 0) or 0)
    n_selftest = int((by_kind.get("selftest") or {}).get("n_total", 0) or 0)
    suffix = f"; {n_selftest} selftest row(s) present, not scored" if n_selftest else ""
    n_unserved_total = int(ev.get("n_total_unserved", 0) or 0)
    n_unserved_failed = int(ev.get("n_failed_unserved", 0) or 0)
    if n_unserved_total:
        where = ", ".join(unserved_models) or "the other phase's aliases"
        where += f" (phase {phase})" if phase else ""
        suffix += (
            f"; out-of-phase: {n_unserved_failed} of {n_unserved_total} canary row(s) failed on "
            f"{where} — not served, NOT scored"
        )

    # R-142-104 (4): canary rows that found NO SERVED ENDPOINT are never scored (recent_events
    # splits them out); they are named here so the split can never hide a row.
    n_unavailable = int(ev.get("n_total_unavailable", 0) or 0)
    last_unavailable = ev.get("last_unavailable_ts")
    if n_unavailable and (n_total or n_failed):
        suffix += (
            f"; no answer: {n_unavailable} canary row(s) found no answering endpoint (not "
            f"served, or a serving error; last {last_unavailable}) — NOT scored (R-142-104)"
        )

    if identity_notes:
        suffix += "; " + "; ".join(identity_notes)
    if n_failed:
        last_failed = summ["last_failed_ts"]
        breakdown = ", ".join(
            f"{k}×{v['n_failed']}" for k, v in sorted(scored.items()) if v["n_failed"]
        )
        if recovery and recovery.get("recovered"):
            from km.common.embed_health import unserved_recovery_note

            # R-131-10: the outage is OVER (every served alias completed K consecutive clean
            # probe RUNS since the last failure) but still inside the window — WARN, not FAIL,
            # and the failure count stays on the line until it ages out.
            return WARN, (
                f"recovered at {recovery.get('recovered_at')}; {n_failed} FAILED probe(s) in "
                f"{hours} h ({breakdown}; last {last_failed}) — every served alias completed "
                f"{recovery.get('k')} consecutive clean canary run(s) since"
                f"{unserved_recovery_note(recovery)}; inspect km.embed_probe{suffix}"
            )
        return FAIL, (
            f"{n_failed} FAILED probe(s) in {hours} h ({breakdown}; last {last_failed}) — "
            f"embedding-serving anomaly; inspect km.embed_probe{suffix}"
        )
    if not n_canary and n_unavailable:
        # The probe RAN; every canary row got no answer — normally the owner's unserved dev state.
        return OK, (
            f"not applicable — no embed endpoint answered (not served, or a serving error): "
            f"{n_unavailable} canary probe(s) in {hours} h got no answer (last "
            f"{last_unavailable}); an unanswered probe is never a FAIL (R-142-104){suffix}"
        )
    if not n_canary:
        return WARN, (f"no embed canary in {hours} h — `km embed-probe` never ran{suffix}")
    last_ts = summ["last_ts"]
    # "served-alias" is explicit since OI-368: this total no longer counts the whole window,
    # so a reader comparing it with an older snapshot's number is not reading a drop in probes.
    scope = "served-alias probe(s)" if n_unserved_total else "probe(s)"
    return OK, f"{n_total} {scope}/{hours} h, 0 failed (last {last_ts}){suffix}"


def _search_header_line(conn: Any, toml: dict) -> tuple[str, str]:
    """OI-1156: the search header of the stored index against ``[search_header].embedding``."""
    from km.common.config import ConfigError
    from km.common.search_header import index_stamp, index_state, mismatch, read_levers

    try:
        levers = read_levers(toml)
    except ConfigError as exc:
        return FAIL, str(exc)
    state = index_state(conn)
    why = mismatch(levers, state)
    if why is not None:
        return FAIL, f"embed jobs WAIT: {why}"
    want = index_stamp(levers)
    n = sum(state.values())
    return OK, (
        f"{f'on, {want}' if want else 'off'}; "
        + (f"{n} embedded document(s), all alike" if n else "no document embedded yet")
        + (
            "; the reranker reads it too (rerank = true, a test: R-147-345)"
            if levers.rerank
            else ""
        )
    )


_RELATION_CHECK_SQL = text(
    "SELECT COALESCE(r ->> 'predicate', '') AS kind, COALESCE(r ->> 'check', 'not asked') AS answer,"
    "       jsonb_exists(r, 'check_released') AS released, count(*) AS n"
    "  FROM km.chunk_extractions x JOIN km.documents d USING (doc_id)"
    "  CROSS JOIN LATERAL jsonb_array_elements(x.payload -> 'relations') r"
    f" WHERE d.status::text NOT IN {_RETIRED_IN} GROUP BY 1, 2, 3"
)


def _relation_check_line_detail(
    mode: str, rows: Iterable[tuple[str, str, bool, int]]
) -> tuple[str, str]:
    """OI-1394: what the check of the relations says of the stored extraction, under the lever's ``mode``. WARN when a
    relation is held because it was never read, or goes on although it was never asked. ``rows``: (kind, answer, released,
    how many). Pure."""
    from km.claims.relate import VALID_PREDICATES
    from km.claims.relation_check import ANSWERS, NOT_ASKED, REFUSED, UNREAD, YES

    counts: Counter[str] = Counter()
    kinds: dict[str, Counter[str]] = {}
    released = unread_released = 0
    for kind, answer, let, k in rows:
        if answer == REFUSED:  # relate refuses it whatever the check says, and counts it itself
            continue
        counts[answer] += k
        if let:
            released += k
            unread_released += k if answer == UNREAD else 0
        if answer != NOT_ASKED:
            kinds.setdefault(kind if kind in VALID_PREDICATES else "(other)", Counter())[
                answer
            ] += k
    n = sum(counts.values())
    not_asked, yes, unread = counts[NOT_ASKED], counts[YES], counts[UNREAD]
    other = n - not_asked - yes - unread
    what = {"record": "answers stored, every relation goes on", "hold": "only confirmed relations go on"}  # fmt: skip
    detail = (
        f"{mode}: {what[mode]}; of {n} stored relation(s) confirmed={yes} not confirmed={other} unread={unread}"
        f" not asked={not_asked}"
    )
    if released:
        detail += f" released={released}"
    if other:
        detail += "; " + ", ".join(f"{a} {counts[a]}" for a in ANSWERS if a != YES and counts[a])
    if kinds:
        detail += "; confirmed by kind: " + ", ".join(
            f"{k} {c[YES]} of {sum(c.values())}" for k, c in sorted(kinds.items())
        )
    if unread:
        detail += " (unread = no usable answer" + (", HELD" if mode == "hold" else "") + ")"
    if mode == "hold" and not_asked:
        detail += " (not asked = extracted before the check: they go on; a new extraction asks them)"  # fmt: skip
    return (WARN if unread > unread_released or (mode == "hold" and not_asked) else OK), detail


def _relation_check_line(conn: Connection, toml: dict) -> tuple[str, str]:
    """`km status`: the check of the stored relations (OI-1394). Off: no query, so today's cost."""
    from km.claims import relation_check

    try:
        mode = relation_check.mode(toml.get("extraction") or {})
    except ValueError as exc:
        return FAIL, str(exc)
    if mode == "off":
        return OK, "off"
    try:
        rows = conn.execute(_RELATION_CHECK_SQL).all()
    except Exception as exc:  # noqa: BLE001 — status must never crash
        _abort_recover(conn)
        return WARN, f"query FAILED: {str(exc).splitlines()[0]}"
    return _relation_check_line_detail(
        mode, [(r.kind, r.answer, bool(r.released), int(r.n)) for r in rows]
    )


def _embed_health_status_line(
    conn: Connection, hours: int = 24, *, latest_out: dict[str, Any] | None = None
) -> tuple[str, str]:
    """`km status` embed-serving-canary line (OI-116): the last `hours` of km.embed_probe.

    Reads ONLY the canary-family kinds (CANARY_REPORTED_KINDS) — see that constant for why —
    and SCORES only the aliases the current `[system].phase` serves (OI-368; the rest are
    disclosed on the same line, never dropped).

    Best-effort — a DB the 0016 migration has not reached reads OK/"—" rather than crashing;
    any other query error WARNs, never a green lie (F3 convention)."""
    from psycopg.errors import UndefinedColumn, UndefinedTable

    from km.common.embed_health import phase_scope, recent_events

    # Resolved BEFORE the ledger read and with its own except, so a bad `[system].phase` is
    # never diagnosed as an unreadable ledger. An unreadable/odd config must not cost the line:
    # scope nothing and score everything (the pre-OI-368 behaviour), never a green lie.
    scope_note = ""
    try:
        phase, unserved = phase_scope()
    except Exception as exc:  # noqa: BLE001 — status must never crash
        logging.getLogger(__name__).warning(
            "embed canary: phase scope unavailable, scoring every alias: %s", exc
        )
        phase, unserved = None, ()
        scope_note = f"; phase scope unavailable ({str(exc).splitlines()[0]}) — every alias scored"
    try:
        ev = recent_events(conn, hours, kinds=CANARY_REPORTED_KINDS, unserved_models=unserved)
    except Exception as exc:  # noqa: BLE001 — status must never crash
        _abort_recover(conn)  # else the aborted tx kills every later status query
        orig = getattr(exc, "orig", exc)
        if isinstance(orig, UndefinedTable | UndefinedColumn):
            return OK, _line(OK, "embed canary", "— (migration 0016 not applied)")
        return WARN, _line(WARN, "embed canary", f"query FAILED: {str(exc).splitlines()[0]}")
    # OI-519 — the newest canary row per SERVED alias, for the serve-identity notes. Its own
    # except: a failed read costs the notes, never the line.
    notes: list[str] = []
    try:
        from km.common.embed_health import (
            latest_canary_rows,
            serve_identity_notes,
            served_phase_models,
        )

        latest = latest_canary_rows(conn, hours, served_phase_models())
        notes = serve_identity_notes(latest)
        if latest_out is not None:
            latest_out.update(latest)
    except Exception as exc:  # noqa: BLE001 — status must never crash
        _abort_recover(conn)
        notes = [f"serve-identity notes unavailable ({str(exc).splitlines()[0][:120]})"]
    # R-131-10 (OI-481 (d)) — the recovered state. Asked only when a scored failure is in the
    # window AND the phase scope resolved (fail-safe: an unknown served set never recovers).
    # Its own except: a failed read costs the WARN, never the line — the reading stays FAIL.
    recovery: dict[str, Any] | None = None
    if phase is not None:
        from km.common.embed_health import scored_failure_summary

        summ = scored_failure_summary(ev, CANARY_SCORING_KINDS)
        if summ["n_failed"]:
            try:
                from km.common.embed_health import canary_recovery, served_phase_models

                recovery = canary_recovery(
                    conn, hours, served_phase_models(), summ["last_failed_ts"]
                )
            except Exception as exc:  # noqa: BLE001 — status must never crash
                _abort_recover(conn)
                logging.getLogger(__name__).warning(
                    "embed canary: recovery read failed, reading stays FAIL: %s", exc
                )
                recovery = None
    status, detail = _embed_health_detail(
        ev, hours, phase=phase, unserved_models=unserved, identity_notes=notes, recovery=recovery
    )
    return status, _line(status, "embed canary", detail + scope_note)


def _embed_dup_scan_detail(
    latest: dict | None,
    threshold: int,
    stale_hours: int = 48,
    now: datetime | None = None,
) -> tuple[str, str]:
    """(status, detail) for the OI-125 cross-request duplicate scan. PURE formatter.

    Reads the LAST persisted `km embed-dup-scan` summary — never re-runs the scan (status
    must stay cheap; and OI-29's lesson is to read persisted state). Three WARN states, in
    priority order: (1) a target's DISTINCT-INPUT duplicate-group count exceeds the
    threshold — the anomaly; (2) a scan was recorded but carries no targets — a broken
    producer, never a green lie (the F3 convention); (3) the last scan is older than
    `stale_hours`, i.e. nobody is running it. Never FAIL: this instrument is a trend
    detector on an owner-side fault, so it must not flip `km status`'s exit code.

    LATCH SEMANTICS, and they are deliberate (OI-185). `dup_scan` has no timer — it is
    CLI/manual only — so this line reads the LATEST recorded verdict with NO time window,
    and always prints that verdict's own timestamp. A one-shot FAIL therefore stays visible
    until a newer scan replaces it, instead of silently self-clearing when a rolling window
    rolls past it while the underlying condition is unchanged; and because the canary line
    now filters `dup_scan` out, the same row can no longer be double-reported as a canary
    failure. Age is disclosed through the timestamp and the `stale_hours` WARN, never by
    dropping the reading.

    Only the distinct-input count is compared — identical INPUTS may legitimately share a
    vector (C3 near-twin, D-IMPL-120), as may inputs that are identical after normalization
    (OI-184: the same document ingested as .html and .pdf). The scanner demotes both, and the
    counts are surfaced here so a quiet line is quiet for a stated reason. Groups the scanner
    merely LABELLED near-twin without exempting are named separately and still count.
    """
    if latest is None:
        return WARN, (
            "never run — no `km embed-dup-scan` event recorded "
            "(OI-125 cross-request duplicate detector; the OI-116 canary is intra-batch only)"
        )
    targets = latest.get("targets") or []
    ts = latest.get("ts")
    if isinstance(ts, datetime) and ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    if not targets:
        return WARN, f"last scan {ts} recorded no targets — the scan producer is broken"

    flagged = [t for t in targets if int(t.get("n_groups_distinct") or 0) > threshold]
    total_distinct = sum(int(t.get("n_groups_distinct") or 0) for t in targets)
    # `.get(..., 0)`: summaries persisted before OI-184 carry no near-twin field at all. A
    # pre-fix summary also has no `_exempt` key, so fall back to the labelled count for it.
    total_near_twin = sum(int(t.get("n_groups_near_twin") or 0) for t in targets)
    total_exempt = sum(
        int(t.get("n_groups_near_twin_exempt", t.get("n_groups_near_twin")) or 0) for t in targets
    )
    twin_clause = f", {total_exempt} near-twin group(s) demoted" if total_exempt else ""
    # Labelled-but-still-scoring groups exist only under a widened
    # `dup_scan_near_twin_similarity`. Naming them is the guarantee that widening the label
    # buys triage visibility and never silence (OI-184).
    if total_near_twin > total_exempt:
        twin_clause += (
            f", {total_near_twin - total_exempt} near-twin-labelled group(s) STILL COUNTED "
            "(similarity < 1.0)"
        )
    # F2 (R-142-104 (2)): the visual arm's decoded-content demotions, named so a quiet
    # visual line is quiet for a stated reason. `.get(..., 0)`: older summaries lack both keys.
    total_decoded = sum(
        int(t.get("n_groups_uniform") or 0) + int(t.get("n_groups_pixel_identical") or 0)
        for t in targets
    )
    if total_decoded:
        twin_clause += (
            f", {total_decoded} visual group(s) demoted as uniform-colour/pixel-identical"
        )
    if flagged:
        parts = ", ".join(
            f"{t.get('target')} {t.get('n_groups_distinct')} groups/"
            f"{t.get('n_members_distinct')} rows (max {t.get('largest_group_distinct')})"
            for t in flagged
        )
        return WARN, (
            f"{parts} — distinct-input duplicate groups > warn {threshold}{twin_clause}; "
            f"OI-125 cross-request embedding collapse (last {ts})"
        )
    age_h = None
    if isinstance(ts, datetime):
        age_h = ((now or datetime.now(UTC)) - ts).total_seconds() / 3600.0
    if age_h is not None and age_h > stale_hours:
        return WARN, (
            f"stale: last scan {ts} is {age_h:.0f} h old (> {stale_hours} h) — "
            "the dup-scan cadence is not wired (deploy checklist, OI-125)"
        )
    return OK, (
        f"{total_distinct} distinct-input group(s) over {len(targets)} target(s)"
        f"{twin_clause}, warn {threshold} (last {ts})"
    )


def _embed_dup_scan_status_line(conn: Connection, toml: object) -> tuple[str, str]:
    """`km status` OI-125 line: the last persisted cross-request duplicate scan.

    Best-effort on the F3 convention (`_degraded_regions_line`): a DB the 0016 migration
    has not reached reads OK/"—"; any OTHER query error WARNs rather than lying green.
    """
    from psycopg.errors import UndefinedColumn, UndefinedTable

    from km.common import embed_dupscan

    threshold = embed_dupscan.warn_threshold(toml if isinstance(toml, dict) else {})
    try:
        latest = embed_dupscan.latest_scan(conn)
    except Exception as exc:  # noqa: BLE001 — status must never crash
        _abort_recover(conn)
        orig = getattr(exc, "orig", exc)
        if isinstance(orig, UndefinedTable | UndefinedColumn):
            return OK, _line(OK, "embed dup scan", "— (migration 0016 not applied)")
        return WARN, _line(WARN, "embed dup scan", f"query FAILED: {str(exc).splitlines()[0]}")
    status, detail = _embed_dup_scan_detail(
        latest, threshold, stale_hours=embed_dupscan.STALE_HOURS
    )
    return status, _line(status, "embed dup scan", detail)


def _degradations_section(conn: Connection, hours: int = 24) -> tuple[int, list[str]]:
    """`km status`'s OI-29 `Degradations:` section — the unified silent-degradation surface.

    Returns ``(problems, lines)``: the FAIL count to add to the exit-code tally, and the header
    plus one line per registered probe.

    This section replaces the habit that produced the six *de facto* degradation lines sitting
    in `Pipeline:` beside queue counters, each added one open item at a time. Every row here is
    rendered from the SAME catalog the admin API and the frontend render, so a class can never
    again be visible in one surface and invisible in another. Adding a class is a registry edit
    (`km.common.degradations.registry`), not another bespoke helper here.

    ⚠ The FIRST row is the absorbed OI-122 retrieval guard, and its label and phrasing are
    PINNED by the bring-up checklist (path-to-code-complete §3 step 2e asserts `km status`'s
    "ask degradations" line reads `none in 24 h`). See
    tests/unit/cli/test_status_degradations.py::test_ask_degradations_line_label_is_stable.

    Never raises, and never renders OK for a class it could not measure: each probe runs in its
    own savepoint and a failed probe renders WARN/"posture UNKNOWN" (F3 convention, promoted to
    a design rule — a discoverability surface that reports green for an unmeasured class is the
    silent degradation it exists to catch).

    OI-437 (session 100) splits that one failure line into three readings, all rendered
    verbatim from `res.detail`: a bounded "≥N … BOUNDED read" lower bound where the probe has
    one to give, "probe TIMEOUT after N s (lower bound unavailable)" where it does not, and the
    original "posture UNKNOWN" only for a probe that is actually BROKEN. During a drain this
    section is read every 45 minutes, and "the database was busy" and "this probe is broken"
    take different operator actions.
    """
    from km.common.degradations import probes as degradation_probes

    marks = {
        degradation_probes.OK: OK,
        degradation_probes.WARN: WARN,
        degradation_probes.FAIL: FAIL,
    }
    lines = [degradation_probes.SECTION_HEADER.format(h=hours)]
    problems = 0
    try:
        results = degradation_probes.run_section(conn, hours)
    except Exception as exc:  # noqa: BLE001 — status must never crash
        _abort_recover(conn)
        return 0, [
            lines[0],
            _line(WARN, "degradation probes", f"section FAILED: {str(exc).splitlines()[0]}"),
        ]
    for res in results:
        mark = marks.get(res.posture, WARN)
        lines.append(_line(mark, res.label, res.detail))
        problems += 1 if mark == FAIL else 0
    return problems, lines


def _health_section(conn: Connection) -> list[str]:
    """`km status`'s E7/OI-238 `Health:` block — the newest PERSISTED snapshot, nothing more.

    Structurally read-only (design §5 delta 3, "no writing GET"): it calls
    ``km.health.store.newest_snapshot`` and ``open_alerts``, and there is deliberately no path
    from here into the check runner. Checks execute ONLY from ``km health`` and its timer, so
    `km status` stays a cheap read and can never write an audit row as a side effect of being run.

    Adds nothing to the exit-code tally. A health FAIL is a real finding, but the pre-flight
    this command gates is about the HOST and the schema; turning it red on a stale snapshot
    would train operators to ignore it. The line is loud enough on its own.
    """
    from km.health import render, store

    lines = ["Health (E7/OI-238 — newest persisted snapshot; `km health` runs the checks):"]
    marks = {render.OK: OK, render.WARN: WARN, render.FAIL: FAIL, render.UNKNOWN: WARN}
    try:
        newest = store.newest_snapshot(conn)
        alerts = store.open_alerts(conn)
    except Exception as exc:  # noqa: BLE001 — status must never crash
        _abort_recover(conn)  # else the aborted tx kills every later status query
        return [lines[0], _line(WARN, "health", f"unreadable: {str(exc).splitlines()[0]}"[:200])]
    for status, label, detail in render.status_health_lines(newest, alerts, datetime.now(UTC)):
        lines.append(_line(marks.get(status, WARN), label, detail))
    # A6 / OI-170 (binding A6-3): the standing bind-ledger census, rendered from the SAME
    # persisted snapshot — never executed here. It replaces the live `designator census` line
    # deleted above; the header line already carries the snapshot's AGE, and a missing snapshot
    # renders the UNKNOWN-with-the-command row above rather than a green lie. The on-demand
    # read is `km resolver-census`, which persists nothing (the E-smoke one-snapshot rule makes
    # a stray `km health` a self-inflicted NO-GO).
    from km.claims.false_merge_census import snapshot_status_lines

    # A snapshot that PREDATES this deploy carries none of the three check ids; passing `{}`
    # rather than `None` is what makes that render UNKNOWN-with-the-command instead of nothing
    # at all (review F7). `None` is reserved for "there is no snapshot", which the block above
    # already reports.
    census_payload = None if newest is None else ((newest or {}).get("payload") or {})
    for status, label, detail in snapshot_status_lines(census_payload):
        lines.append(_line(marks.get(status, WARN), label, detail))
    # Session 146 lane L1 (owner R-146-14 / R-146-16): the endpoint -> model map — the RECORD as parsed and the model.*
    # rows of the SAME persisted snapshot; no engine read, no store read of its own, no ledger row (km.cli.models).
    from km.cli.models import status_block_lines

    lines.extend(status_block_lines(newest))
    return lines


def _dispatch_section(cfg: Config) -> tuple[int, list[str]]:
    """`km status`'s `Dispatch:` block — Part A's admission plane (OI-102).

    Dark (``cfg.dispatch_url`` unset) renders ONE neutral WARN line and adds nothing to the
    exit code — the same "dark is the safe posture, but it must be VISIBLE" convention as the
    Adjudication block above it: Part A being off must not turn a green `km status` red, but a
    plane that has quietly stopped arbitrating is exactly the silent degradation OI-29 exists to
    catch.

    When a URL IS configured, `fetch_status` + `status_lines` (`km.dispatch.status`) do the
    rest: a dispatcher that does not answer is FAIL in `ingestion` (admission IS the ingestion
    plane — nothing is running without it) and WARN in `retrieval` (the dispatcher there runs in
    OBSERVE mode and holds no slots, so a dead process costs visibility, not throughput — and
    NOTE observe mode carries no down-attribution: an engine `status_lines` marks DOWN while
    observing is not evidence that engine is *why* anything went unserved, only that it did not
    answer a probe). A phase mismatch is FAIL either direction (M3) — the process was not
    restarted after a phase switch and its numbers mean nothing.

    A healthy snapshot gets one extra header row here (`dispatcher up (N engines)`) so an EMPTY
    engine map is still a visible fact rather than a section that silently prints nothing.
    """
    from km.dispatch.client import control_root
    from km.dispatch.status import fetch_status
    from km.dispatch.status import status_lines as _dispatch_status_lines

    lines = ["Dispatch:"]
    if not cfg.dispatch_url:
        lines.append(_line(WARN, "dispatcher", "not configured (KM_DISPATCH_URL unset — dark)"))
        return 0, lines

    phase = system_phase(cfg)
    try:
        # The control root is where /status lives (km.dispatch.client strips the OpenAI-
        # compatible /v1 route base) — the same derivation `run_job`'s worker start-up probe
        # uses. Probing `cfg.dispatch_url` directly hits `<host>/v1/status`, which 404s on a
        # perfectly healthy dispatcher and renders it FAIL.
        snap = fetch_status(control_root(cfg.dispatch_url))
    except Exception as exc:  # noqa: BLE001 — status must never crash (fetch_status shouldn't
        # raise either, but a probe over the network is exactly the kind of call this file
        # never trusts blindly).
        lines.append(_line(WARN, "dispatcher", f"probe FAILED: {str(exc).splitlines()[0]}"))
        return 0, lines

    problems, rows = _dispatch_status_lines(snap, url=cfg.dispatch_url, phase=phase)
    if snap is not None and snap.get("phase") == phase:
        n = len(snap.get("engines") or {})
        lines.append(_line(OK, "dispatcher", f"up ({n} engine{'s' if n != 1 else ''})"))
    for mark, label, detail in rows:
        lines.append(_line(mark, label, detail))
    return problems, lines


def _tension_plane_rows(cfg: Any) -> list[tuple[str, str, str]]:
    """OI-380 T4.1: the ``Tension plane:`` rows. One read-only transaction (``BEGIN READ ONLY`` +
    ``statement_timeout``, OI-201); any failure renders ONE WARN row, never a crash."""
    from km.claims.tension_adjudication import status as _tp
    from km.common import tension_levers

    # R-133-10: the producer / visibility switches lead the block — config-only, so they render even
    # when the DB read below fails.
    lever_rows = tension_levers.status_rows(cfg.toml)
    try:
        with make_engine(cfg).connect() as conn:
            conn.execute(text("BEGIN READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '30s'"))
            eff = effective_config(conn, cfg.toml)
            st = _tp.read_plane_status(conn, toml=cfg.toml, effective_toml=eff)
            conn.execute(text("ROLLBACK"))
    except Exception as exc:  # noqa: BLE001 - km status must never crash
        msg = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        return [*lever_rows, (_tp.STATUS_WARN, "tension plane", f"unreadable: {msg}"[:240])]
    return [*lever_rows, *_tp.status_lines(st)]


def _property_plane_rows(cfg: Any) -> list[tuple[str, str, str]]:
    """K3 lane L4: the property categories and the hide. No row, and one index look-up, while they are off and no fact is
    hidden. One read-only transaction; a failure is ONE WARN row, never a crash."""
    from km.graph.properties import status as _ps

    try:
        with make_engine(cfg).connect() as conn:
            conn.execute(text("BEGIN READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '30s'"))
            rows = _ps.rows(conn, cfg)
            conn.execute(text("ROLLBACK"))
    except Exception as exc:  # noqa: BLE001 - km status must never crash
        return [("WARN", "property plane", f"unreadable: {type(exc).__name__}")]
    return rows


def _person_records_rows(cfg: Any) -> list[tuple[str, str]]:
    """K3 lane L1b (FRAGMENT-P-ANCHOR r1.1 section 6 L1b; CONTRACT-K3 3.8 THE COST IS SEEN): the three counts of a person's
    records (standing: anchored / by name / binding nothing; names closed; the extra rows that carry their sides, lane L3a's
    reading of the store, CHOICE C-L3ap-1: the live rows beyond one a side, not a count of mints), ONE line, '!' while a
    standing record is not anchored (km.graph.contract.person_list.ATTENTION_STATES, the health read's trigger). Counted
    from lane L3a's list_person_records (this file names none of its tables), handed this process's [graph] view as its
    `graph` keyword: what that function reads with the lever off is lane L3a's (S-11). Off the shared store: no line.
    On a tree without lane L3a's function: one 'i' line that says so. One read-only transaction; any failure is ONE '!'
    line, never a crash. Returns (status, detail) pairs."""
    from km.common.db import current_plane
    from km.graph.contract.levers import graph_levers
    from km.graph.contract.person_list import person_list_counts

    try:
        if current_plane() != "corpus":
            return []
        fn = _l3a_function(DISTINCT_LIST)
        if fn is None:
            return [(INFO, "not built yet (K3 lane L3a's person paths)")]
        with make_engine(cfg).connect() as conn:
            conn.execute(text("BEGIN READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '30s'"))
            counts = person_list_counts(fn(conn, graph=graph_levers(cfg.toml), standing_only=True))
            conn.execute(text("ROLLBACK"))
    except Exception as exc:  # noqa: BLE001 - km status must never crash
        return [(WARN, f"unreadable: {type(exc).__name__}")]
    return [
        (
            WARN if counts.attention else OK,
            f"{counts.standing_records} standing ({counts.anchored} anchored, {counts.by_name} by name,"
            f" {counts.binds_nothing} binding nothing); {counts.names_closed} names closed;"
            f" {counts.rows_minted} extra rows carry their sides",
        )
    ]


def _line(status: str, label: str, detail: str = "") -> str:
    mark = {OK: "✓", WARN: "!", FAIL: "✗", INFO: "i"}.get(status, "?")
    return f"  [{mark}] {label:<28} {detail}"


# --- OI-120: connection + worker-memory budget instrument -----------------------------------
#
# ONE constant for the worker slice's cgroup path — never scatter this literal. The workers run
# in systemd's default per-template slice for `km-workers@.service`, which systemd names by
# escaping the dash in "km-workers" as `\x2d` (verified live: `systemctl show km-workers@extract-1
# -p Slice` -> `system-km\x2dworkers.slice`). The `system-km\x2dworkers.slice` unit file
# (deploy/systemd/) attaches MemoryAccounting + a ceiling to exactly this cgroup.
_WORKER_SLICE_NAME = "system-km\\x2dworkers.slice"
_WORKER_SLICE_CGROUP = Path("/sys/fs/cgroup/system.slice") / _WORKER_SLICE_NAME

# Fixed (non-worker) terms of D-IMPL-69's connection budget: km-intake 2 + API (10+5) 15
# + CLI/timers/pg_dump/psql reserve 6 + superuser reserve 3 + km-dispatch's own 1/0 audit-mirror
# engine 1 (OI-852, PUS T3.3: km.dispatch.status.dispatch_engine was never counted; 116 -> 117).
# The personal plane's terms (the dispatcher's personal status engine among them) are
# _personal_budget_terms below, counted once km.toml has a [personal] section (PUS-P3-R3).
_BUDGET_FIXED_CONNS = 2 + 15 + 6 + 3 + 1
#: PUS-P3-R3: the two personal terms that are not a configurable pool. The dispatcher's personal status engine is
#: built 1/0 (km.dispatch.status: personal_pool_size=1, max_overflow=0); the index (DDL) instance holds one
#: personal owner-role session (CREATE INDEX CONCURRENTLY runs outside a transaction, one statement at a time).
_PERSONAL_DISPATCH_STATUS_CONNS = 1
_PERSONAL_DDL_OWN_CONNS = 1
#: CONTRACTS section 5 (C-E): [personal].workers defaults to 4 when the section exists.
_PERSONAL_WORKERS_DEFAULT = 4
# WARN when live or worst-case connections, or the slice memory peak, cross this fraction.
_BUDGET_WARN_FRAC = 0.9
# OI-330: WARN when the slice's CURRENT charge crosses this fraction of MemoryHigh. Lower than
# the MemoryMax fraction on purpose — MemoryHigh is a throttle, not a kill, so the useful alert
# is "about to be throttled", and E-final's charge went from 83 % of high to pinned at it inside
# half an hour. Not a measured noise floor; a deliberately early warning.
_SLICE_HIGH_WARN_FRAC = 0.85


def _worker_process_count(toml: dict) -> int:
    """Sum of km.toml [orchestrator.pools] — the number of worker processes."""
    return sum(((toml or {}).get("orchestrator") or {}).get("pools", {}).values())


def _personal_budget_terms(toml: dict) -> dict[str, int]:
    """PUS-P3-R3: the personal plane's worst-case connection terms (OWNER-ACTS.md item 2, key P08_BUDGET), read
    from ``[personal].workers`` and the pool sizes of ``[database]`` (defaults: km.common.config.Config's fields),
    never typed. ``{}`` when km.toml has no ``[personal]`` section: the personal plane is not deployed."""
    import dataclasses

    from km.common.config import Config

    personal = (toml or {}).get("personal")
    if personal is None:
        return {}
    workers = int(personal.get("workers", _PERSONAL_WORKERS_DEFAULT))
    defaults = {f.name: f.default for f in dataclasses.fields(Config)}
    db_cfg = (toml or {}).get("database") or {}

    def pool(key: str) -> int:
        return int(db_cfg.get(key, defaults[key]))

    allowlist = pool("corpus_allowlist_pool_size") + pool("corpus_allowlist_pool_max_overflow")
    return {
        "personal_workers": workers
        * (pool("personal_pool_size") + pool("personal_pool_max_overflow")),
        "personal_workers_corpus": workers * allowlist,
        "personal_api": pool("personal_api_pool_size") + pool("personal_api_pool_max_overflow"),
        "personal_dispatch_status": _PERSONAL_DISPATCH_STATUS_CONNS,
        "personal_ddl": _PERSONAL_DDL_OWN_CONNS + allowlist,
    }


def _budget_worst_case(toml: dict) -> int:
    """The worst-case connection count: every worker process at its 2/0 pool, the fixed terms, and the personal
    plane's terms when it is configured."""
    return (
        _worker_process_count(toml) * 2
        + _BUDGET_FIXED_CONNS
        + sum(_personal_budget_terms(toml).values())
    )


def _read_int_file(path: Path) -> int | None:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def _parse_cgroup_memory_events(path: Path) -> dict[str, int | None]:
    """Parse a cgroup-v2 memory.events file ('high N', 'max N', 'oom_kill N', ...)."""
    out: dict[str, int | None] = {"high": None, "max": None, "oom_kill": None}
    try:
        for raw in path.read_text().splitlines():
            key, _, val = raw.partition(" ")
            if key in out:
                out[key] = int(val)
    except (OSError, ValueError):
        pass
    return out


def _read_worker_slice_memory(cgroup_dir: Path) -> dict[str, int | None]:
    """Read the worker slice's cgroup memory.current/peak/high/max/events. Fail-open: any missing file
    yields None for that field, never an exception (a DB the slice has not reached, or a wrong
    path, reads as nulls — caught by the live NOT-NULL validation, not silently)."""
    events = _parse_cgroup_memory_events(cgroup_dir / "memory.events")
    return {
        "current": _read_int_file(cgroup_dir / "memory.current"),
        "peak": _read_int_file(cgroup_dir / "memory.peak"),
        # OI-330 (round-1 review F3): the ENFORCED bound, read from the same place
        # scripts/oi330/assert_slice_headroom.sh reads it. `systemctl show` reports the unit's
        # DECLARED value, which diverges from the kernel's exactly when an apply half-landed —
        # the silent shape OI-330 exists to catch. "max" (unbounded) parses to None.
        "high": _read_int_file(cgroup_dir / "memory.high"),
        "max": _read_int_file(cgroup_dir / "memory.max"),
        "events_high": events["high"],
        "events_max": events["max"],
        "events_oom_kill": events["oom_kill"],
    }


def _parse_worker_units(output: str) -> dict[str, int | str | None]:
    """Parse `systemctl show 'km-workers@*' -p Id -p MemoryPeak -p ActiveState` output into the
    max per-unit MemoryPeak (+ the stage that owns it) and the active-unit count. The active
    count makes a StartLimitBurst-shrunk pool visible in persisted state (OI-120 risk 3)."""
    peak_max: int | None = None
    peak_stage: str | None = None
    active = 0
    for block in output.split("\n\n"):
        props: dict[str, str] = {}
        for raw in block.splitlines():
            key, _, val = raw.partition("=")
            props[key.strip()] = val.strip()
        unit_id = props.get("Id")
        if not unit_id:
            continue
        if props.get("ActiveState") == "active":
            active += 1
        try:
            peak = int(props.get("MemoryPeak", ""))
        except ValueError:
            peak = None
        if peak is not None and (peak_max is None or peak > peak_max):
            peak_max = peak
            inst = unit_id.split("@", 1)[1].rsplit(".service", 1)[0] if "@" in unit_id else ""
            peak_stage = inst.split("-", 1)[0] if inst else None
    return {
        "unit_memory_peak_max": peak_max,
        "unit_memory_peak_stage": peak_stage,
        "active_worker_units": active,
    }


def _default_systemctl_runner(args: list[str]) -> str:
    import subprocess

    try:
        return subprocess.run(
            ["systemctl", *args], capture_output=True, text=True, timeout=10
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _collect_budget_sample(conn, *, systemctl_runner, cgroup_dir: Path, toml: dict) -> dict:
    """Build one budget_sample audit row (OI-120). Reads live pg_stat_activity counts +
    max_connections from `conn`, the worker slice's cgroup memory from `cgroup_dir`, and per-unit
    MemoryPeak/ActiveState via `systemctl_runner`. All memory sources fail-open to None."""
    row = (
        conn.execute(
            text(
                "SELECT (SELECT count(*) FROM pg_stat_activity) AS conns_total,"
                " (SELECT count(*) FROM pg_stat_activity WHERE usename = 'km') AS conns_km,"
                " current_setting('max_connections')::int AS max_connections"
            )
        )
        .mappings()
        .one()
    )
    workers = _worker_process_count(toml)
    slice_mem = _read_worker_slice_memory(cgroup_dir)
    units = _parse_worker_units(
        systemctl_runner(
            ["show", "km-workers@*", "-p", "Id", "-p", "MemoryPeak", "-p", "ActiveState"]
        )
    )
    ref = {
        "conns_total": row["conns_total"],
        "conns_km": row["conns_km"],
        "max_connections": row["max_connections"],
        "worker_processes": workers,
        "worker_conns_worst_case": workers * 2,
        "budget_total": _budget_worst_case(toml),
        "slice_memory_current": slice_mem["current"],
        "slice_memory_peak": slice_mem["peak"],
        "memory_events_high": slice_mem["events_high"],
        "memory_events_max": slice_mem["events_max"],
        "memory_events_oom_kill": slice_mem["events_oom_kill"],
        "unit_memory_peak_max": units["unit_memory_peak_max"],
        "unit_memory_peak_stage": units["unit_memory_peak_stage"],
        "active_worker_units": units["active_worker_units"],
    }
    return {"actor": "km-budget-sample", "action": "budget_sample", "ref": ref}


def _fmt_bytes(n: int | None) -> str:
    if n is None:
        return "—"
    if n >= 1024**3:
        return f"{n / 1024**3:.1f}G"
    if n >= 1024**2:
        return f"{n / 1024**2:.0f}M"
    return f"{n}B"


def _connection_budget_line(
    worker_processes: int,
    max_connections: int,
    live_conns: int | None,
    personal_conns: int = 0,
    live_roles: list[str] | None = None,
    live_complete: bool = True,
) -> tuple[str, str]:
    """`km status` conn-budget line (OI-120). WARN when worst-case OR live conns cross
    0.9*max_connections — the surface whose absence let the 26->34 pool drift stay invisible.
    ``personal_conns``: the personal plane's terms (PUS-P3-R3, :func:`_personal_budget_terms`). ``live_roles``: the
    roles the live figure counted (:func:`_budget_live_roles`), named once more than ``km`` is counted, or the figure
    says it is ``km`` only when the personal roles could not be named (review r1 m7)."""
    worst = worker_processes * 2 + _BUDGET_FIXED_CONNS + personal_conns
    warn = worst > _BUDGET_WARN_FRAC * max_connections or (
        live_conns is not None and live_conns > _BUDGET_WARN_FRAC * max_connections
    )
    live = "—" if live_conns is None else str(live_conns)
    roles = live_roles or ["km"]
    if not live_complete:
        live += " live (km only: the personal roles are not configured)"
    elif len(roles) > 1:
        live += f" live ({', '.join(roles)})"
    else:
        live += " live"
    status = WARN if warn else OK
    return status, _line(
        status, "conn budget", f"{live}, {worst} worst-case, {max_connections} max"
    )


def _personal_plane_facts_line(toml: dict, env_file_values: dict[str, str]) -> str | None:
    """Review r1 m10: `km worker-plan` prints the personal instances when KM_PERSONAL_DATABASE_URL is set (the
    process environment, then /etc/km/env), the connection budget counts the personal terms when km.toml has a
    [personal] section. A WARN line naming the missing one when only one is present; None otherwise."""
    from km.common.config import resolve_personal_dsn

    section = (toml or {}).get("personal") is not None
    # item pus2-t3 (B1a): the DSN counts only when it names the corpus database's personal twin, as in load_config
    app, ignored = resolve_personal_dsn("KM_PERSONAL_DATABASE_URL", env_file_values)
    dsn = bool(app)
    if section == dsn:
        if ignored:
            return _line(INFO, "personal plane facts", ignored)
        return None
    if dsn:
        return _line(
            WARN,
            "personal plane facts",
            "KM_PERSONAL_DATABASE_URL is set but km.toml has no [personal] section: km worker-plan prints the"
            " personal instances, the conn budget counts none of their connections",
        )
    return _line(
        WARN,
        "personal plane facts",
        "km.toml has a [personal] section but KM_PERSONAL_DATABASE_URL is not set: the conn budget counts the"
        " personal connections, km worker-plan prints no personal instance"
        + (f" ({ignored})" if ignored else ""),
    )


def _budget_live_roles(toml: dict, env_file_values: dict[str, str]) -> tuple[list[str], bool]:
    """Review r1 m7: the roles whose live connections the budget line counts, and whether that set is complete.
    ``km`` always; with a km.toml ``[personal]`` section (its terms are then in the worst case) also the personal app
    role (KM_PERSONAL_DATABASE_URL: the process environment, then /etc/km/env) and the owner role (the resolver of
    :mod:`km.health.checks.personal_lockstep`). Incomplete when the section exists and either role cannot be named."""
    roles = ["km"]
    if (toml or {}).get("personal") is None:
        return roles, True
    from psycopg.conninfo import conninfo_to_dict

    from km.common.config import resolve_personal_dsn
    from km.health.checks.personal_lockstep import resolve_personal_maint

    # item pus2-t3 (B1a): only a DSN naming the corpus database's personal twin names a role here
    app, _ignored = resolve_personal_dsn("KM_PERSONAL_DATABASE_URL", env_file_values)
    owner = resolve_personal_maint(env_file_values, maint_env_file=_PERSONAL_MAINT_ENV_FILE).dsn
    complete = True
    for dsn in (app, owner):
        try:
            user = str(conninfo_to_dict(dsn).get("user") or "") if dsn else ""
        except Exception:  # noqa: BLE001 - an unparsable DSN names no role; never quote it
            user = ""
        if not user:
            complete = False
        elif user not in roles:
            roles.append(user)
    return roles, complete


def _worker_memory_line(
    slice_current: int | None,
    slice_peak: int | None,
    slice_max: int | None,
    slice_high: int | None = None,
) -> tuple[str, str]:
    """`km status` worker-memory line (OI-120, extended by OI-330 item 4b).

    The line used to print the charge against MemoryMax only. E-final showed that is the wrong
    comparison: the slice never came near MemoryMax and was never OOM-killed, yet the drain was
    throttled for nine hours because the charge sat AT MemoryHigh — the kernel reclaims and
    stalls allocations there. So the line now shows MemoryHigh and the headroom against it, and
    WARNs at 0.85 x high: crossing that is the last quiet moment before throttling starts.

    WARN when the slice is unbounded (MemoryMax not applied), when the charge crosses
    0.85 x MemoryHigh, or when the peak crosses 0.9 x MemoryMax (the original OI-120 alert)."""
    if slice_max is None:
        return WARN, _line(
            WARN,
            "worker memory",
            "slice unbounded (system-km\\x2dworkers.slice MemoryMax not applied)",
        )
    warn = slice_peak is not None and slice_peak > _BUDGET_WARN_FRAC * slice_max
    detail = (
        f"{_fmt_bytes(slice_current)} cur / {_fmt_bytes(slice_peak)} peak vs "
        f"{_fmt_bytes(slice_max)} max"
    )
    if slice_high is None:
        # MemoryHigh unset means no soft throttle: the first thing that happens under pressure
        # is a kill, and the early-warning instrument OI-120 designed is simply absent.
        warn = True
        detail += ", MemoryHigh NOT SET (no soft throttle — OI-330)"
    elif slice_current is None:
        # No charge reading: print the bound, never a headroom computed against a zero.
        detail += f"; {_fmt_bytes(slice_high)} high, headroom —"
    else:
        headroom = slice_high - slice_current
        if slice_current > _SLICE_HIGH_WARN_FRAC * slice_high:
            warn = True
        # headroom <= 0 means the charge is AT or over MemoryHigh: the kernel is already
        # reclaiming and stalling allocations, which is what nine hours of E-final looked like.
        detail += (
            f"; {_fmt_bytes(slice_high)} high, headroom {_fmt_bytes(headroom)}"
            if headroom > 0
            else f"; {_fmt_bytes(slice_high)} high, AT/OVER the bound (THROTTLING)"
        )
    status = WARN if warn else OK
    return status, _line(status, "worker memory", detail)


def _read_slice_memory_prop(systemctl_runner, prop: str) -> int | None:
    """Read one byte-valued memory property of the worker slice via systemctl.
    None if unbounded ('infinity'), absent or unparsable."""
    out = systemctl_runner(["show", _WORKER_SLICE_NAME, "-p", prop])
    for raw in out.splitlines():
        key, _, val = raw.partition("=")
        if key.strip() == prop:
            val = val.strip()
            if val in ("", "infinity"):
                return None
            try:
                return int(val)
            except ValueError:
                return None
    return None


def _read_slice_memory_max(systemctl_runner) -> int | None:
    """Read the worker slice's MemoryMax via systemctl (None if unbounded/'infinity'/absent)."""
    return _read_slice_memory_prop(systemctl_runner, "MemoryMax")


def _read_slice_memory_high(systemctl_runner) -> int | None:
    """Read the worker slice's MemoryHigh (OI-330) — the number a drain is governed by, since
    the kernel throttles there long before MemoryMax kills anything."""
    return _read_slice_memory_prop(systemctl_runner, "MemoryHigh")


# --- OI-201 residual: worker-slice OOM-kill alert -------------------------------------
#
# The 2026-08-04 incident killed the POSTMASTER; that leg is covered by the OI-29
# `ops.cluster_oom` boot check (km.common.degradations.boot) and is NOT re-implemented here.
# The other half of the cgroup-v2 exposure is the worker slice: its memory.events oom_kill
# counter is already sampled every ~5 min into `budget_sample` audit rows (OI-120), but nothing
# ever LOOKED at it — a killed worker was persisted state nobody read, exactly the silent
# degradation OI-29 forbids. These helpers are the read: a WARN in `km status` when the counter
# moved over the last 24 h of samples. No new sampler, no new table.
_OOM_WINDOW_HOURS = 24
_OOM_SAMPLE_LIMIT = 600  # ~2x the 5-min cadence over 24 h; hard bound per the OI-201 query law


def _oom_kill_delta(counts: Sequence[int | None]) -> int | None:
    """Kills accumulated across an oldest->newest series of cgroup oom_kill counter readings.

    Summing POSITIVE increments (not last-minus-first) is load-bearing: a worker-slice restart
    recreates the cgroup and zeroes memory.events, so a naive difference reads negative and
    hides every kill that happened after the reset. On a decrease the current value IS the
    post-reset kill count, so it is added whole. `None` readings (cgroup unreadable — the
    collector fails open) are skipped; all-None/empty yields None = "nothing measured".
    """
    seen = [c for c in counts if c is not None]
    if not seen:
        return None
    total = 0
    prev = seen[0]
    for cur in seen[1:]:
        total += cur - prev if cur >= prev else cur
        prev = cur
    return total


def _worker_oom_line(counts: Sequence[int | None]) -> tuple[str, str]:
    """`km status` worker OOM-kill line (OI-201 residual). WARN on any nonzero delta."""
    delta = _oom_kill_delta(counts)
    if delta is None:
        return OK, _line(
            OK,
            "worker oom-kill",
            f"no budget_sample readings in the last {_OOM_WINDOW_HOURS} h",
        )
    if delta:
        return WARN, _line(
            WARN,
            "worker oom-kill",
            f"{delta} worker process(es) OOM-killed in the last {_OOM_WINDOW_HOURS} h "
            f"(system-km\\x2dworkers.slice memory.events; check journalctl -k for the victims "
            f"— OI-201)",
        )
    return OK, _line(
        OK, "worker oom-kill", f"0 in the last {_OOM_WINDOW_HOURS} h ({len(counts)} samples)"
    )


def _recent_oom_kill_counts(conn) -> list[int | None]:
    """Read the worker-slice oom_kill counter out of the last 24 h of `budget_sample` audit rows,
    oldest first. Bounded per the OI-201 query law: time predicate + LIMIT, tiny scalar columns,
    no aggregation (and never a vector column). The timeout is set and RESTORED around the read:
    `SET LOCAL` lasts the whole transaction, and `km status` shares one connection across every
    later check — leaving 5 s armed would make this line's safety belt someone else's failure."""
    conn.execute(text("SET LOCAL statement_timeout = '5s'"))
    try:
        rows = conn.execute(
            text(
                "SELECT (ref->>'memory_events_oom_kill')::bigint AS k"
                " FROM km.audit_log"
                " WHERE action = 'budget_sample'"
                f"   AND ts > now() - interval '{_OOM_WINDOW_HOURS} hours'"
                " ORDER BY id DESC LIMIT :lim"
            ),
            {"lim": _OOM_SAMPLE_LIMIT},
        ).all()
    finally:
        try:
            conn.execute(text("SET LOCAL statement_timeout = DEFAULT"))
        except Exception:  # noqa: BLE001 — an aborted tx is recovered by the caller's handler
            pass
    return [None if r[0] is None else int(r[0]) for r in reversed(rows)]


def _lane_gate_display(
    gate_open: bool, mode: str, override: bool, gated: list[str]
) -> tuple[str, str]:
    """Status icon + detail for the `km status` lane-gate line (Wave 6b Phase 2 T1).

    A permissive gate state must be LOUD (OI-29 silent-degradation discoverability):
    mode="bulk" means the M32 overnight gate is inert and the model plane runs UNGATED
    around the clock — correct for development (OI-53 / D-IMPL-74), never silent. The
    P-11.5 admin override is the other permissive state and WARNs too. Steady in/out of
    window is the designed behavior and stays OK/quiet.
    """
    tail = (
        f"(mode={mode}, override={'on' if override else 'off'}, gated: {', '.join(gated) or '-'})"
    )
    if mode != "steady":
        return WARN, (
            f"open — MODEL PLANE UNGATED: mode={mode} runs gated stages at ALL hours; "
            f"development default (D-IMPL-74) — a real deployment flips mode to "
            f'"steady" via the audited admin config PUT {tail}'
        )
    if override:
        return WARN, f"open — admin override forces the gate open outside its window {tail}"
    return OK, f"{'open' if gate_open else 'closed'} {tail}"


# --- OI-39: backup posture (local-only loudness + dump staleness) ----------------------
#
# On agentkm /etc/km/env sets KM_BACKUP_HOST="" -> LOCAL-ONLY: the dumps and the /srv/km/raw
# mirror land on the SAME block device as PGDATA, so a single disk failure loses production and
# its only backup together. NFR-6 is knowingly unsatisfied — an owner-ACCEPTED risk recorded as
# addendum D-IMPL-85. This surfaces that posture in `km status`.
#
# WHY empty != unset (the single highest-risk detail): km.common.config._resolve maps an
# EMPTY value to its default, so it would cheerfully report "gpu-node-4" for a host that is
# actually in local mode. This helper replicates backup.sh's `${KM_BACKUP_HOST-gpu-node-4}`
# (a single-dash default, which treats '' as a real value) EXACTLY: process env verbatim
# (including ''), then the env-file value verbatim, then the "gpu-node-4" default.
#
# WHY WARN and not FAIL: the owner accepted this risk. `km status` exits 1 on any FAIL and is
# used as a campaign pre-flight; making an accepted risk block the walk would be wrong and would
# just get suppressed. WARN with an unmissable detail is the honest encoding (same treatment as
# _lane_gate_display gives the intended-but-permissive bulk mode).
_BACKUP_STALE_HOURS = 36.0
_DEFAULT_DUMPS_DIR = Path("/backup/km/dumps")


def _personal_dump_line(configured: bool, dumps: Path) -> str | None:
    """Review r1 m6 (b): the newest personal-dump-*.fc beside the Backups line, once the personal plane is
    configured (a personal owner DSN resolves); None when it is not. WARN when there is none or it is older than the
    corpus rule (_BACKUP_STALE_HOURS); a missing personal dump is otherwise visible only in the unit's exit status."""
    if not configured:
        return None
    label = "personal dump"
    try:
        candidates = list(dumps.glob("personal-dump-*.fc"))
        newest = max(candidates, key=lambda p: p.stat().st_mtime) if candidates else None
        if newest is None:
            return _line(
                WARN,
                label,
                f"no personal dump under {dumps} (is km-backup reading personal-maint.env?)",
            )
        age_s = time.time() - newest.stat().st_mtime
        detail = f"newest personal dump {_fmt_age(age_s)} old"
        if age_s / 3600.0 > _BACKUP_STALE_HOURS:
            return _line(WARN, label, detail + f" (STALE > {_BACKUP_STALE_HOURS:.0f}h)")
        return _line(OK, label, detail)
    except OSError:
        return _line(WARN, label, f"could not stat personal dumps under {dumps}")


def _backup_posture(
    env_file: dict[str, str],
    environ: Mapping[str, str],
    backup_dir: Path | None = None,
) -> tuple[str, str]:
    """(status, detail) for the `km status` Backups line. Never raises — status must not crash.

    Resolution order replicates deploy/backup.sh's ${KM_BACKUP_HOST-gpu-node-4} exactly:
    process env verbatim (including ''), else env-file value verbatim, else default 'gpu-node-4'.
    Empty -> LOCAL-ONLY WARN. Also stats the newest dump-*.fc; WARN if stale/absent.
    """
    if "KM_BACKUP_HOST" in environ:
        host = environ["KM_BACKUP_HOST"]
    elif "KM_BACKUP_HOST" in env_file:
        host = env_file["KM_BACKUP_HOST"]
    else:
        host = "gpu-node-4"

    status = OK
    if host == "":
        status = WARN
        parts = [
            "LOCAL-ONLY: no off-host copy, NFR-6 knowingly unsatisfied "
            "(accepted risk, D-IMPL-85); dumps+raw mirror share the production disk"
        ]
    else:
        parts = [f"off-host target = {host}"]

    # Dump staleness — the OTHER silent backup failure (timer death). Best-effort.
    dumps = backup_dir if backup_dir is not None else _DEFAULT_DUMPS_DIR
    try:
        candidates = sorted(dumps.glob("dump-*.fc"))
        newest = max(candidates, key=lambda p: p.stat().st_mtime) if candidates else None
        if newest is None:
            status = WARN
            parts.append(f"no dumps found under {dumps}")
        else:
            age_s = time.time() - newest.stat().st_mtime
            age_h = age_s / 3600.0
            parts.append(f"newest dump {_fmt_age(age_s)} old")
            if age_h > _BACKUP_STALE_HOURS:
                status = WARN
                parts[-1] += f" (STALE > {_BACKUP_STALE_HOURS:.0f}h — is km-backup.timer firing?)"
    except OSError:
        status = WARN
        parts.append(f"could not stat dumps under {dumps}")

    # Missed-nightly holes. Staleness only sees the NEWEST dump, so a nightly that failed in the
    # middle of an otherwise-healthy series is invisible to it. Filename-only (no stat): backup.sh
    # stamps `date +%F`, a LOCAL date, so date.today() is the same basis — no UTC skew.
    try:
        holes = _missed_nightlies(_dump_dates(dumps))
        if holes:
            status = WARN
            parts.append(
                "missed nightly: "
                + ", ".join(d.isoformat() for d in holes)
                + " (hole in daily series)"
            )
    except OSError:
        pass  # best-effort; the staleness branch above already reported an unreadable dir

    return status, "; ".join(parts)


_DUMP_SERIES_WINDOW_DAYS = 7


def _dump_dates(dumps: Path) -> list[date]:
    """Dates parsed from `dump-YYYY-MM-DD.fc` filenames. Malformed names are ignored."""
    out: list[date] = []
    for p in dumps.glob("dump-*.fc"):
        stem = p.name[len("dump-") : -len(".fc")]
        try:
            out.append(date.fromisoformat(stem))
        except ValueError:
            continue
    return sorted(out)


def _missed_nightlies(present: list[date]) -> list[date]:
    """Dates with no dump inside the expected daily-series window.

    Window END is min(YESTERDAY, newest dump present): today's dump legitimately may not exist
    yet (backup.sh fires at 03:30), and a wholly-lapsed series is the STALENESS branch's finding,
    not a "hole" — reporting it twice would just be noise. Window START is
    max(end - 6 days, oldest dump present) so a young series (new install, wiped /backup, short
    KM_BACKUP_RETENTION_DAYS) never warns about dates before the series began.

    ⚠ ACCEPTED CAVEAT (G2, recorded): the end-clamp means a lapsed TAIL is this detector's blind
    spot by design — it is the staleness branch's finding. But the two branches read different
    evidence (mtime vs filename date), so a dump COPIED after the fact — fresh mtime, old
    filename date — silences BOTH: staleness sees a young file, the hole detector clamps its
    window to that file's older date and reports no gap. Accepted; the fix would be to date
    dumps by content, not by name.
    """
    if not present:
        return []
    end = min(date.today() - timedelta(days=1), present[-1])
    start = max(end - timedelta(days=_DUMP_SERIES_WINDOW_DAYS - 1), present[0])
    have = set(present)
    return [
        d
        for d in (start + timedelta(days=i) for i in range((end - start).days + 1))
        if d not in have
    ]


def _host_mem_gb() -> float:
    """Memory available to THIS container, not the host.

    On a Proxmox LXC the binding limit is the smallest of: a concrete cgroup memory.max, and
    /proc/meminfo MemTotal (lxcfs-virtualizes it to the container limit). `sysconf(SC_PHYS_PAGES)`
    is NOT virtualized — it reports the host's physical RAM — so it is only a last resort.
    """
    candidates: list[float] = []
    for p in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            v = Path(p).read_text().strip()
            if v not in ("max", ""):
                n = int(v)
                if 0 < n < (1 << 62):  # v1 uses a near-2^63 sentinel for "unlimited"
                    candidates.append(n / (1024**3))
        except (OSError, ValueError):
            continue
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                candidates.append(int(line.split()[1]) / (1024 * 1024))  # kB -> GiB
                break
    except (OSError, ValueError):
        pass
    if candidates:
        return min(candidates)
    try:
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / (1024**3)
    except (ValueError, OSError):
        return 0.0


# --- Postgres profile drift (assert-the-profile pre-flight) --------------------------
# The master plan says `km status` "asserts" the host Postgres profile before the bulk
# campaign; until now it never checked it at all. This compares deploy/postgres/km.conf
# (agent A1's file — read, never written, here) against the LIVE cluster's pg_settings,
# unit-aware: pg_settings.setting for shared_buffers is the raw integer 524288 in 8kB
# units, not the string "4GB", so a naive string compare would false-positive on every
# setting that has a unit.

_MEM_UNIT_BYTES = {"B": 1, "kB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}
_TIME_UNIT_US = {
    "us": 1,
    "ms": 1_000,
    "s": 1_000_000,
    "min": 60_000_000,
    "h": 3_600_000_000,
    "d": 86_400_000_000,
}


def _parse_pg_conf(path: Path) -> dict[str, str]:
    """Parse a postgresql.conf-style `key = value [# comment]` file into {name: raw value}.

    Quoted values (`shared_preload_libraries = 'a,b'`) keep their quotes — stripped later,
    at comparison time — so an embedded `#` inside a quoted string is never mistaken for a
    comment. Blank lines and full-line comments are skipped.
    """
    out: dict[str, str] = {}
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return out
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, rest = line.partition("=")
        key = key.strip()
        rest = rest.strip()
        if rest[:1] in ("'", '"'):
            q = rest[0]
            end = rest.find(q, 1)
            val = rest[: end + 1] if end != -1 else rest
        else:
            val = rest.split("#", 1)[0].strip()
        if key:
            out[key] = val
    return out


def _guc_unit_to_common(value: float, unit: str) -> tuple[str, float] | None:
    """(number, unit-suffix) -> (family, magnitude-in-base-unit).

    `unit` may carry a leading multiplier as `pg_settings.unit` does (e.g. '8kB' for
    shared_buffers — the raw integer counts 8kB blocks), or be a bare suffix as it
    appears in a km.conf value (e.g. 'GB', 'min'). family is 'bytes' for memory units,
    'us' (microseconds) for time units; None if `unit` isn't one of either family.
    """
    m = re.match(r"^(\d*)([A-Za-z]+)$", unit)
    if not m:
        return None
    mult = int(m.group(1)) if m.group(1) else 1
    u = m.group(2)
    if u in _MEM_UNIT_BYTES:
        return "bytes", value * mult * _MEM_UNIT_BYTES[u]
    if u in _TIME_UNIT_US:
        return "us", value * mult * _TIME_UNIT_US[u]
    return None


def _guc_matches(file_raw: str, pg_setting: str, pg_unit: str | None, vartype: str) -> bool:
    """True if a km.conf value denotes the same GUC value as the live pg_settings row.

    Numeric GUCs (vartype real/integer) are normalized to a common unit (bytes or
    microseconds) when either side carries a unit suffix; a bare km.conf number with no
    suffix is interpreted in pg_settings.unit's own denomination — the same rule
    postgresql.conf itself uses, and exactly what makes it comparable to the raw
    `setting` integer without conversion. Non-numeric GUCs (bool/enum/string, including
    comma-separated lists like shared_preload_libraries) are compared case-insensitively
    as a sorted, trimmed set of tokens.
    """
    raw = file_raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        raw = raw[1:-1]

    if vartype in ("integer", "real"):
        m = re.match(r"^(-?\d+(?:\.\d+)?)\s*([A-Za-z]*)$", raw)
        if not m:
            return False
        number, suffix = float(m.group(1)), m.group(2)
        try:
            pg_val = float(pg_setting)
        except ValueError:
            return False
        if pg_unit:
            pg_common = _guc_unit_to_common(pg_val, pg_unit)
            file_common = _guc_unit_to_common(number, suffix or pg_unit)
            if pg_common and file_common and pg_common[0] == file_common[0]:
                return abs(pg_common[1] - file_common[1]) < 1e-6
            return False
        return not suffix and abs(pg_val - number) < 1e-6

    def _norm_set(s: str) -> list[str]:
        return sorted(p.strip().lower() for p in s.split(",") if p.strip())

    return _norm_set(raw) == _norm_set(pg_setting)


def _pg_conf_drift(
    file_settings: dict[str, str], live_rows: Sequence[Any]
) -> list[tuple[str, str, str, bool]]:
    """Diff km.conf against `SELECT name, setting, unit, vartype FROM pg_settings`.

    Pure (no I/O) so it's unit-testable without a live database. Returns one
    (name, km.conf value, live display value, matches) tuple per checked setting; a
    setting present in km.conf but absent from `live_rows` (e.g. a not-yet-loaded
    extension GUC, or a RESTART-pending shared_preload_libraries) is reported as drift.
    """
    live = {r[0]: (r[1], r[2], r[3]) for r in live_rows}
    out: list[tuple[str, str, str, bool]] = []
    for name, file_val in file_settings.items():
        if name not in live:
            out.append(
                (name, file_val, "(not set live — extension not loaded / restart pending)", False)
            )
            continue
        setting, unit, vartype = live[name]
        # `unit` (when present) is pg_settings' own denomination for the raw `setting`
        # integer (e.g. '8kB' for shared_buffers, meaning 8kB PER unit of `setting` —
        # NOT a suffix to glue onto it, that would misrepresent the value: "16384" +
        # "8kB" must never render as "163848kB").
        display = f"{setting} [{unit}]" if unit else setting
        out.append((name, file_val, display, _guc_matches(file_val, setting, unit, vartype)))
    return out


_SNAPSHOT_REGEN = "bash deploy/schema-snapshot.sh --rebuild"


def _migration_status_lines(
    drift: object,
    n_files: int,
    n_recorded: int,
    fpdiff: object | None,
    golden_status: str,
    *,
    label: str = "migrations",
    schema_label: str = "schema fingerprint",
    golden_name: str = "expected-schema.txt",
    apply_cmd: str = "deploy/apply-migrations.sh",
    regen: str = _SNAPSHOT_REGEN,
) -> tuple[list[str], int]:
    """Render the `km status` migrations + schema-fingerprint lines from OI-115's two
    detectors. PURE (no I/O) so it is unit-testable without a live DB.

    Severity split (deliberate, so the line does not become a muted nag): a DB that is
    BEHIND the repo — a missing ledger row or a missing schema object — is FAIL, the
    direction that breaks stage transactions. A DB that is AHEAD — an unknown ledger row
    or an extra object — is WARN; CLAUDE.md invariant 7 explicitly permits housekeeping
    additions. `golden_status` is one of 'ok' | 'absent' | 'stale' | 'pg_mismatch'; only
    'ok' carries a usable `fpdiff`. Returns (lines, n_problems); n_problems counts FAILs.

    The keyword arguments name the ledger (PUS-P1-R4: the personal database's second line uses
    ``_PERSONAL_LEDGER_LABELS``); their defaults render the main ledger's lines unchanged.
    """
    lines: list[str] = []
    problems = 0

    ledger_ok = not drift.missing and not drift.unknown  # type: ignore[attr-defined]
    fp_ok = golden_status == "ok" and fpdiff is not None and fpdiff.ok  # type: ignore[attr-defined]

    # --- migrations (ledger) line ---
    if drift.missing:  # type: ignore[attr-defined]
        problems += 1
        lines.append(
            _line(
                FAIL,
                label,
                f"{n_files} files / {n_recorded} recorded — MISSING: "
                f"{', '.join(drift.missing)} — run {apply_cmd}",  # type: ignore[attr-defined]
            )
        )
    elif drift.unknown:  # type: ignore[attr-defined]
        lines.append(
            _line(
                WARN,
                label,
                f"{n_files} files / {n_recorded} recorded — UNKNOWN ledger rows "
                f"(DB ahead of repo?): {', '.join(drift.unknown)}",  # type: ignore[attr-defined]
            )
        )
    elif ledger_ok and fp_ok:
        # All clear: fold the fingerprint verdict into the single migrations line.
        lines.append(
            _line(
                OK,
                label,
                f"{n_recorded}/{n_files} recorded, schema matches {golden_name}",
            )
        )
        return lines, problems
    else:
        lines.append(_line(OK, label, f"{n_recorded}/{n_files} recorded"))

    # --- schema fingerprint line (reached whenever the combined-OK fold did not) ---
    if golden_status == "absent":
        lines.append(
            _line(
                WARN,
                schema_label,
                f"unavailable — migrations/{golden_name} missing; run {regen}",
            )
        )
    elif golden_status == "stale":
        lines.append(
            _line(
                WARN,
                schema_label,
                f"golden STALE (migrations changed since generated) — regenerate: {regen}",
            )
        )
    elif golden_status == "pg_mismatch":
        lines.append(
            _line(
                WARN,
                schema_label,
                f"skipped — golden PG major differs from live server; regenerate: {regen}",
            )
        )
    elif fpdiff is not None and fpdiff.missing:  # type: ignore[attr-defined]
        problems += 1
        lines.append(
            _line(
                FAIL,
                schema_label,
                f"DB BEHIND repo — missing objects: {', '.join(fpdiff.missing[:5])}"  # type: ignore[attr-defined]
                f"{' …' if len(fpdiff.missing) > 5 else ''} — run {apply_cmd}",  # type: ignore[attr-defined]
            )
        )
    elif fpdiff is not None and fpdiff.extra:  # type: ignore[attr-defined]
        lines.append(
            _line(
                WARN,
                schema_label,
                f"DB AHEAD of repo — extra objects: {', '.join(fpdiff.extra[:5])}"  # type: ignore[attr-defined]
                f"{' …' if len(fpdiff.extra) > 5 else ''}; regenerate golden if intentional",  # type: ignore[attr-defined]
            )
        )
    else:
        lines.append(_line(OK, schema_label, f"matches {golden_name}"))

    return lines, problems


#: PUS-P1-R4: the second ledger line of `km status`, for the personal database (owner-role DSN).
_PERSONAL_LEDGER_LABELS: dict[str, str] = {
    "label": "personal migrations",
    "schema_label": "personal schema",
    "golden_name": "expected-schema-personal.txt",
    "apply_cmd": "deploy/apply-personal-migrations.sh",
    "regen": "KM_PERSONAL_MAINT_URL=<owner dsn> python -m km.pus.schema --write",
}
#: The environment file of the personal DDL worker and the backup (deploy/systemd/README.md): the only place the
#: personal owner-role DSN is configured (CONTRACTS section 4.6; never in the API's or the other workers' env).
_PERSONAL_MAINT_ENV_FILE = Path("/etc/km/personal-maint.env")


def _personal_ledger_lines(
    env_file_values: dict[str, str], maint_env_file: Path | None = None
) -> tuple[list[str], int]:
    """PUS-P1-R4: the personal database's ledger and fingerprint, as the main ledger's lines are rendered.

    No owner DSN configured: one INFO line "not configured". Configured but unreadable: a FAIL line (a personal
    ledger nobody can read is never silence). Reads only catalogs and ``km.schema_migrations``; one connection,
    disposed before return. The connection takes the PGPASSFILE of the env file that names the DSN (review r1 F2).
    ``maint_env_file`` (default /etc/km/personal-maint.env) is for the T3 runline's rehearsal."""
    from km.health.checks.personal_lockstep import personal_maint_engine, resolve_personal_maint

    label = _PERSONAL_LEDGER_LABELS["label"]
    maint = resolve_personal_maint(
        env_file_values,
        maint_env_file=_PERSONAL_MAINT_ENV_FILE if maint_env_file is None else maint_env_file,
    )
    if maint.problem:
        return [_line(WARN, label, maint.problem)], 0
    if not maint.dsn:
        return [
            _line(
                INFO,
                label,
                f"not configured ({maint.ignored})" if maint.ignored else "not configured",
            )
        ], 0
    from km.common.schema_check import fingerprint_diff, ledger_drift, load_expected_schema
    from km.pus.schema import (
        expected_versions,
        golden_path,
        live_personal_schema_lines,
        personal_migrations_sha256,
    )

    try:
        eng = personal_maint_engine(maint)
        try:
            with eng.begin() as conn:
                conn.execute(text("SET LOCAL statement_timeout = '10s'"))
                applied = set(
                    conn.execute(text("SELECT version FROM km.schema_migrations")).scalars()
                )
                want = sorted(expected_versions())
                drift = ledger_drift(want, applied)
                fpdiff = None
                golden_status = "absent"
                gp = golden_path()
                if gp.exists():
                    header, body = load_expected_schema(gp)
                    if header.get("migrations_sha256") != personal_migrations_sha256():
                        golden_status = "stale"
                    elif int(header.get("pg_major", "0")) != (
                        int(conn.execute(text("SHOW server_version_num")).scalar_one()) // 10000
                    ):
                        golden_status = "pg_mismatch"
                    else:
                        golden_status = "ok"
                        fpdiff = fingerprint_diff(body, live_personal_schema_lines(conn))
        finally:
            eng.dispose()
    except Exception as exc:  # noqa: BLE001 — status must never crash; a configured ledger unread is a FAIL
        first = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        return [
            _line(FAIL, label, f"configured but not read: {type(exc).__name__}: {first[:160]}")
        ], 1
    return _migration_status_lines(
        drift, len(want), len(applied), fpdiff, golden_status, **_PERSONAL_LEDGER_LABELS
    )


@click.group()
def cli() -> None:
    """KM system control CLI."""
    # OI-527 (a): every km subcommand (workers, timers, the audited embed-probe re-pin) is a
    # production process — declare it so embed telemetry may write the production database.
    from km.common import embed_health

    embed_health.declare_production_writer("km-cli")


@cli.command()
@click.option(
    "--open-pairs",
    is_flag=True,
    help="Also count the link stage's open name pairs as they stand now (reads every stored pair: minutes on a grown store).",
)
def status(open_pairs: bool) -> None:
    """Report host, database, storage, and model-plane configuration (NFR-8)."""
    cfg = load_config()
    problems = 0
    #: OI-519 — filled by the embed-canary line's DB read, read by the pin line (file-only).
    _canary_latest: dict[str, Any] = {}

    click.echo("KM status")

    # --- Host pre-flight (NFR-8: this must actually BLOCK a shortfall, not just WARN —
    # it's the pre-campaign pre-flight the master plan calls "asserting the host profile").
    click.echo("Host:")
    mem = _measured_mem_gb()
    cores = _measured_cores()
    # +0.5 GiB slack: this host is exactly 48.0 GiB (was 20.0), and cgroup/meminfo accounting always
    # comes in a shade under the nominal limit — without slack a correctly-sized host
    # would permanently FAIL its own pre-flight.
    mem_status = OK if mem + 0.5 >= HOST_TARGET_GB else FAIL
    core_status = OK if cores >= HOST_TARGET_CORES else FAIL
    problems += 0 if mem_status == OK else 1
    problems += 0 if core_status == OK else 1
    click.echo(_line(mem_status, "memory", f"{mem:.1f} GB (target {HOST_TARGET_GB} GB)"))
    click.echo(_line(core_status, "cores", f"{cores} (target {HOST_TARGET_CORES})"))
    if any(os.environ.get(v) for v in (_FORCE_MEM_ENV, _FORCE_CORES_ENV, _FORCE_FREE_ENV)):
        click.echo(
            _line(
                WARN,
                "TEST OVERRIDE ACTIVE",
                f"{_FORCE_MEM_ENV}/{_FORCE_CORES_ENV}/{_FORCE_FREE_ENV} set —"
                " measured values above are NOT real; unset before trusting this host",
            )
        )
    for tool in ("psql", "soffice", "pdftotext", "rsync", "unshare"):
        present = shutil.which(tool) is not None
        click.echo(
            _line(OK if present else WARN, f"tool: {tool}", "found" if present else "missing")
        )
    # OI-915: the document converter starts inside an empty network namespace (km.common.soffice). On a host
    # that cannot make one every legacy Office identify job WAITS (owner R-142-75: ConverterIsolationUnavailable
    # re-queues free, attempts unchanged, one admin alert) — nothing is fetched and nothing is quarantined. This
    # reads what THIS shell can do; a worker unit can differ.
    from km.common import soffice as _soffice

    iso_fault = _soffice.sandbox_fault()
    click.echo(
        _line(
            OK if iso_fault is None else WARN,
            "converter network isolation",
            "empty network namespace available (as seen from this shell)"
            if iso_fault is None
            else f"UNAVAILABLE as seen from this shell: {iso_fault} — legacy Office identify jobs wait"
            " without spending an attempt (ConverterIsolationUnavailable, one admin alert, R-142-75) until"
            " the host allows it (OI-915)",
        )
    )

    # --- Storage ---
    click.echo("Storage:")
    for name in ("intake", "raw", "derived"):
        p = Path(cfg.paths[name])
        writable = p.is_dir() and os.access(p, os.W_OK)
        st = OK if writable else FAIL
        problems += 0 if writable else 1
        click.echo(
            _line(st, f"/srv/km/{name}", str(p) if writable else f"missing/not writable: {p}")
        )
    canon = cfg.canon_dir
    click.echo(_line(OK if canon.is_dir() else WARN, "derived/canon", str(canon)))

    # --- Free disk space --- `/`, raw, and derived share one volume on this host, but
    # check each configured path (deduped by filesystem device) in case a future host
    # splits them across mounts.
    click.echo("Disk:")
    seen_dev: dict[int, None] = {}
    for label, p in (
        ("/", Path("/")),
        ("raw", Path(cfg.paths["raw"])),
        ("derived", Path(cfg.paths["derived"])),
    ):
        check_path = p if p.exists() else (p.parent if p.parent.exists() else Path("/"))
        try:
            st_dev: int | None = check_path.stat().st_dev
        except OSError:
            st_dev = None
        if st_dev is not None and st_dev in seen_dev:
            continue  # same filesystem as an already-reported path
        try:
            free_gb = _measured_free_gb(check_path)
        except OSError as exc:
            problems += 1
            click.echo(_line(FAIL, f"free space ({label})", str(exc)))
            continue
        ok = free_gb >= MIN_FREE_GB
        problems += 0 if ok else 1
        click.echo(
            _line(
                OK if ok else FAIL,
                f"free space ({label})",
                f"{free_gb:.1f} GB free (floor {MIN_FREE_GB} GB)",
            )
        )
        if st_dev is not None:
            seen_dev[st_dev] = None

    # --- Backups (OI-39 / D-IMPL-85) --- a storage/DR fact; render it even when the DB is
    # unreachable, so it lives OUTSIDE the engine.connect() block below. Owner-accepted
    # local-only posture is WARN, never FAIL: it must not turn a green pre-flight red.
    click.echo("Backups:")
    from km.common.config import DEFAULT_ENV_FILE, _parse_env_file

    _bk_env_file = _parse_env_file(DEFAULT_ENV_FILE)  # already degrades to {} if unreadable
    _bk_dir_raw = os.environ.get("KM_BACKUP_DIR")
    _bk_dumps = Path(_bk_dir_raw) / "dumps" if _bk_dir_raw else _DEFAULT_DUMPS_DIR
    _bk_status, _bk_detail = _backup_posture(_bk_env_file, os.environ, backup_dir=_bk_dumps)
    click.echo(_line(_bk_status, "off-host copy", _bk_detail))
    from km.health.checks.personal_lockstep import resolve_personal_maint as _resolve_pm

    _pd_line = _personal_dump_line(
        bool(_resolve_pm(_bk_env_file, maint_env_file=_PERSONAL_MAINT_ENV_FILE).dsn), _bk_dumps
    )
    if _pd_line is not None:
        click.echo(_pd_line)

    # --- The personal database (PUS-P1-R4) --- its own ledger and fingerprint through its owner-role DSN; outside
    # the corpus connection below, so it renders even when the corpus database is unreachable.
    click.echo("Personal database:")
    _pers_lines, _pers_problems = _personal_ledger_lines(_bk_env_file)
    for _pers_line in _pers_lines:
        click.echo(_pers_line)
    _pf_line = _personal_plane_facts_line(cfg.toml, _bk_env_file)
    if _pf_line is not None:
        click.echo(_pf_line)
    problems += _pers_problems

    # --- Adjudication (session-39 Package 4 §9.1) --- the machine plane's two independent
    # switches. A DARK scope renders WARN, never FAIL: dark is the SAFE posture and must not
    # turn a green pre-flight red — but it must be VISIBLE (OI-29), because a plane that has
    # quietly stopped closing is exactly the silent degradation this project keeps paying for.
    click.echo("Adjudication:")
    from km.claims.adjudication.qa import STATUS_WARN as _ADJ_WARN
    from km.claims.adjudication.qa import read_qa_status as _adj_read_qa_status
    from km.claims.adjudication.qa import status_lines as _adj_status_lines

    try:
        from km.review import qa_gate as _qa_gate

        _adj_enabled = bool((cfg.toml.get("adjudication") or {}).get("enabled", False))
        # RS-5 §1: which CONFIGURATION the plane would run, not only whether it is armed.
        from km.claims.adjudication import certified as _cert
        from km.claims.adjudication.campaign import CampaignConfig as _CC

        _adj_error = ""
        # Bound BEFORE the try: on a load failure `_adj_cfg` is never assigned, and the
        # getattr()s below must not be the first reference to a name that does not exist.
        _adj_cfg = None
        try:
            _adj_cfg = _CC.load(cfg.toml)
            _adj_sha, _adj_certified = _adj_cfg.scoring_sha(), _cert.is_certified(_adj_cfg)
        except (ValueError, KeyError, OSError) as _exc:
            # A config that will not load is itself the finding — say so, do not crash
            # the one command that answers "what is true right now". The MESSAGE travels:
            # packing it into config_sha rendered "sha unloadable: [adj…" once truncated.
            _adj_sha, _adj_certified, _adj_error = "", False, str(_exc).splitlines()[0]
        with make_engine(cfg).connect() as _adj_conn:
            _adj_gates = _qa_gate.all_effective(_adj_conn)
            # RS-5 §3.8. READ-ONLY: `read_qa_status` calls evaluate_rule_1c(final=False),
            # which records nothing, and it READS the alert stream rather than re-running
            # the detector — `km status` must never write a 1c verdict or manufacture a
            # notification as a side effect of being run.
            _adj_qa = _adj_read_qa_status(
                _adj_conn,
                pool_target=getattr(_adj_cfg, "rule_1c_pool_target", 150),
                wilson_max=getattr(_adj_cfg, "rule_1c_wilson_max", 0.05),
                config_sha=_adj_sha,
            )
        _adj_rows = _adj_status_lines(
            _adj_gates,
            enabled=_adj_enabled,
            config_sha=_adj_sha,
            certified=_adj_certified,
            config_error=_adj_error,
            qa=_adj_qa,
        )
    except Exception as exc:  # noqa: BLE001 - an unreachable DB is reported by the block below
        _adj_rows = [(_ADJ_WARN, "gates", f"unreadable: {exc}"[:160])]
    for _st, _label, _detail in _adj_rows:
        click.echo(_line(OK if _st != _ADJ_WARN else WARN, _label, _detail))

    # --- Tension plane (OI-380 T4, session 132) --- the machine TENSION adjudicator's standing
    # surface: gate, certificate vs live config, contradiction-engine identity, machine dismissals and
    # the POLE-DRIFT detector. READ-ONLY (km status never manufactures a notification) and WARN-only:
    # the safe posture (DARK, no certificate, so it acts on no tension: invariant 3) reads OK.
    click.echo("Tension plane:")
    from km.claims.tension_adjudication.status import STATUS_OK as _TP_OK

    for _st, _label, _detail in _tension_plane_rows(cfg):
        click.echo(_line(OK if _st == _TP_OK else WARN, _label, _detail))

    # --- Property plane (K3 lane L4) --- absent while its levers are off and no fact is hidden.
    _prop_rows = _property_plane_rows(cfg)
    if _prop_rows:
        click.echo("Property plane:")
    for _st, _label, _detail in _prop_rows:
        click.echo(_line(WARN if _st == "WARN" else OK, _label, _detail))

    # --- A person's records (K3 lane L1b; FRAGMENT-P-ANCHOR r1.1 section 6 L1b) --- none off the shared store.
    for _st, _detail in _person_records_rows(cfg):
        click.echo(_line(_st, "a person's records", _detail))

    # --- Dispatch (OI-102 Part A) --- config-only + one network probe, so it renders even
    # when the DB below is unreachable (same reason Backups lives outside the connect() block).
    _disp_problems, _disp_lines = _dispatch_section(cfg)
    for _disp_line in _disp_lines:
        click.echo(_disp_line)
    problems += _disp_problems

    # --- Database ---
    click.echo("Database:")
    if not cfg.database_url:
        problems += 1
        click.echo(_line(FAIL, "KM_DATABASE_URL", "not set (env or /etc/km/env)"))
    else:
        try:
            engine = make_engine(cfg)
            with engine.connect() as conn:
                ver = conn.execute(text("SHOW server_version")).scalar_one()
                click.echo(_line(OK, "connection", f"PostgreSQL {ver}"))
                exts = {
                    str(r[0]): str(r[1])
                    for r in conn.execute(
                        text(
                            "SELECT extname, extversion FROM pg_extension WHERE extname IN ('vector','pg_trgm')"
                        )
                    ).all()
                }
                for ext in ("vector", "pg_trgm"):
                    got = exts.get(ext)
                    click.echo(_line(OK if got else FAIL, f"ext: {ext}", got or "MISSING"))
                    problems += 0 if got else 1
                # pgcrypto must NOT be installed (addendum M27).
                has_crypto = conn.execute(
                    text("SELECT count(*) FROM pg_extension WHERE extname='pgcrypto'")
                ).scalar_one()
                click.echo(
                    _line(
                        OK if not has_crypto else WARN,
                        "ext: pgcrypto",
                        "absent (correct)" if not has_crypto else "present (unexpected)",
                    )
                )
                # OI-115: diff migrations/ against the ledger AND the live schema against
                # migrations/expected-schema.txt — never a row count (a row count cannot
                # see an out-of-band `psql -f`, which is exactly how 0013 drifted). Wrapped
                # so any unexpected failure renders WARN, never a green check and never a
                # crash (F3 convention, cli/main.py above).
                try:
                    from km.common.schema_check import (
                        fingerprint_diff,
                        ledger_drift,
                        ledger_versions,
                        live_schema_lines,
                        load_expected_schema,
                        migration_files,
                        migrations_dir,
                        migrations_sha256,
                    )

                    mdir = migrations_dir()
                    files = migration_files(mdir)
                    applied = ledger_versions(conn)
                    drift = ledger_drift(files, applied)

                    golden_path = mdir / "expected-schema.txt"
                    fpdiff = None
                    golden_status = "absent"
                    if golden_path.exists():
                        header, body = load_expected_schema(golden_path)
                        if header.get("migrations_sha256") != migrations_sha256(mdir):
                            golden_status = "stale"
                        else:
                            live_major = (
                                int(conn.execute(text("SHOW server_version_num")).scalar_one())
                                // 10000
                            )
                            if int(header.get("pg_major", "0")) != live_major:
                                golden_status = "pg_mismatch"
                            else:
                                golden_status = "ok"
                                fpdiff = fingerprint_diff(body, live_schema_lines(conn))

                    mig_lines, n_prob = _migration_status_lines(
                        drift, len(files), len(applied), fpdiff, golden_status
                    )
                    for mig_line in mig_lines:
                        click.echo(mig_line)
                    problems += n_prob
                except Exception as exc:  # noqa: BLE001 — status must never crash
                    _abort_recover(conn)  # else the aborted tx kills every later status query
                    click.echo(
                        _line(WARN, "migrations", f"check FAILED: {str(exc).splitlines()[0]}")
                    )
                ntables = conn.execute(
                    text("SELECT count(*) FROM pg_tables WHERE schemaname='km'")
                ).scalar_one()
                click.echo(_line(OK, "km tables", str(ntables)))

                # --- Postgres profile drift — the master plan's "asserts the host
                # profile", made real. Compare the LIVE cluster's pg_settings against
                # deploy/postgres/km.conf (A1's file; read-only here). Blocking: a
                # bulk-campaign pre-flight that can silently run on an untuned cluster
                # is not a pre-flight.
                conf_path = REPO_ROOT / "deploy" / "postgres" / "km.conf"
                file_settings = _parse_pg_conf(conf_path)
                if file_settings:
                    live_rows = conn.execute(
                        text(
                            "SELECT name, setting, unit, vartype"
                            " FROM pg_settings WHERE name = ANY(:n)"
                        ),
                        {"n": list(file_settings)},
                    ).all()
                    drift = _pg_conf_drift(file_settings, live_rows)
                    drifted = [d for d in drift if not d[3]]
                    click.echo(
                        _line(
                            OK if not drifted else FAIL,
                            "pg profile (km.conf)",
                            "matches live cluster"
                            if not drifted
                            else f"{len(drifted)}/{len(drift)} setting(s) drifted"
                            " (RESTART/reload the cluster to apply km.conf)",
                        )
                    )
                    problems += 0 if not drifted else 1
                    for name, file_val, live_val, _ok in drifted:
                        click.echo(
                            _line(FAIL, f"  {name}", f"km.conf={file_val!r} live={live_val!r}")
                        )
                else:
                    click.echo(_line(WARN, "pg profile (km.conf)", f"not found: {conf_path}"))

                # --- Connection + worker-memory budget (OI-120). The surface whose absence
                # let the 26->34 pool drift stay invisible. Live conns from pg_stat_activity;
                # worst-case + max from the pools/km.conf; slice memory from the worker slice's
                # cgroup + systemctl. Best-effort — never crashes status (F3 convention).
                try:
                    _live_roles, _live_complete = _budget_live_roles(cfg.toml, _bk_env_file)
                    live_km = conn.execute(
                        text("SELECT count(*) FROM pg_stat_activity WHERE usename = ANY(:r)"),
                        {"r": _live_roles},
                    ).scalar_one()
                    max_conns = int(
                        conn.execute(text("SELECT current_setting('max_connections')")).scalar_one()
                    )
                    workers = _worker_process_count(cfg.toml)
                    cst, cline = _connection_budget_line(
                        workers,
                        max_conns,
                        live_km,
                        personal_conns=sum(_personal_budget_terms(cfg.toml).values()),
                        live_roles=_live_roles,
                        live_complete=_live_complete,
                    )
                    click.echo(cline)
                    slice_mem = _read_worker_slice_memory(_WORKER_SLICE_CGROUP)
                    # OI-330 F3: the ENFORCED bounds come from the cgroup, the DECLARED ones
                    # from systemctl; a divergence means an apply half-landed and is reported
                    # rather than silently preferred either way.
                    slice_max = slice_mem["max"]
                    slice_high = slice_mem["high"]
                    _mst, mline = _worker_memory_line(
                        slice_mem["current"], slice_mem["peak"], slice_max, slice_high
                    )
                    click.echo(mline)
                    declared = (
                        _read_slice_memory_high(_default_systemctl_runner),
                        _read_slice_memory_max(_default_systemctl_runner),
                    )
                    if declared != (slice_high, slice_max):
                        click.echo(
                            _line(
                                WARN,
                                "worker memory bound",
                                f"declared {_fmt_bytes(declared[0])}/{_fmt_bytes(declared[1])} "
                                f"!= enforced {_fmt_bytes(slice_high)}/{_fmt_bytes(slice_max)} "
                                "(high/max) — the unit was changed but the cgroup did not "
                                "follow: daemon-reload, then restart the workers (OI-330)",
                            )
                        )
                    # OI-201 residual: read the persisted worker-slice oom_kill counter.
                    _ost, oline = _worker_oom_line(_recent_oom_kill_counts(conn))
                    click.echo(oline)
                except Exception as exc:  # noqa: BLE001 — status must never crash
                    _abort_recover(conn)  # else the aborted tx kills every later status query
                    click.echo(
                        _line(WARN, "conn budget", f"check FAILED: {str(exc).splitlines()[0]}")
                    )

                # --- Pipeline (Task 14: NFR-8/M21 — queue depth, failures,
                # quarantine, lane gate). Informational: failed jobs and
                # quarantined docs WARN but are not status "problems".
                from km.orchestrator.core import lane_open, progress

                click.echo("Pipeline:")
                prog = progress(conn)
                # OI-54: heartbeat_interval_s for the in-flight-age WARN threshold
                # (_jobs_stage_detail) — a separate effective_config() read (cheap,
                # read-only) rather than reusing the `eff`/`orch` computed below for
                # the lane gate, to keep this block's edits clear of that one.
                _hb_interval_s = float(
                    (effective_config(conn, cfg.toml).get("orchestrator") or {}).get(
                        "heartbeat_interval_s", 60
                    )
                )
                _held = prog.get("held") or {}
                for stage in _stage_display_order(prog["jobs"]):
                    s = prog["jobs"][stage]
                    stale, detail = _jobs_stage_detail(
                        stage,
                        s,
                        prog.get("running_age_s", {}),
                        _hb_interval_s,
                        _held.get("jobs_by_stage"),
                    )
                    click.echo(
                        _line(
                            WARN if (s["failed"] or stale) else OK,
                            f"jobs: {stage}",
                            detail,
                        )
                    )
                total_failed = sum(s["failed"] for s in prog["jobs"].values())
                # OI-1330: failed jobs and quarantines split acknowledged / NEW since the ingest
                # baseline / standing; WARN reads only the unacknowledged (`km health-ack`).
                _jobs_sp, _q_sp, _split_err = _ack_splits(conn)
                click.echo(_line(*_failed_jobs_line(total_failed, _jobs_sp, _split_err)))
                # Plan OUTAGE Row 2 (H) (R-122-32): operator-held documents — WARN when any.
                _held_status, _held_detail = _held_line(_held)
                click.echo(_line(_held_status, "held documents", _held_detail))
                quarantined = prog["documents"].get("quarantined", 0)
                click.echo(_line(*_quarantined_docs_line(quarantined, _q_sp, _split_err)))
                # Region quarantines are the ONLY surface for OCR_RUNAWAY page loss
                # (OI-61 / OI-29): an aborted OCR page quarantines a page RANGE, so the
                # doc-scope counter above never moves for it. WARN when non-empty.
                # OI-720: split live / rejected+superseded (falls back to the snapshot on a failed read).
                _reg_status, _reg_detail = _quarantined_regions_status(
                    conn, prog.get("regions", {})
                )
                _reg_status, _reg_detail = _regions_ack_overlay(_reg_status, _reg_detail, _q_sp)
                click.echo(_line(_reg_status, "quarantined regions", _reg_detail))
                # OI-143: the OTHER doc_regions disposition. A degraded region KEEPS its
                # content (force-accepted OCR, residual truncated extract) and so moves no
                # quarantine counter at all — until this line it moved nothing anywhere.
                _dreg_status, _dreg_detail = _degraded_regions_line(conn)
                click.echo(_line(_dreg_status, "degraded regions", _dreg_detail))
                # Track 3: per-pass truncation/salvage VOLUME from km.extraction_passes.
                # Complements the extract-gate line below (which counts flagged DOCS): a
                # truncation storm is visible here BEFORE any doc trips the gate, and a fully
                # salvaged truncation shows up here even though no gate fired (OI-29).
                _tr_status, _tr_detail = _truncation_posture_line(conn)
                click.echo(_line(_tr_status, "extract truncation", _tr_detail))
                # D-1: sits beside quarantined-docs deliberately — it is the OTHER
                # disposition the extract gate can take, and the one no other line shows.
                # OI-720: live docs counted; rejected/superseded named separately, never WARNed.
                flagged_by_code, flagged_retired = _extract_gate_split(conn)
                flagged = sum(flagged_by_code.values())
                click.echo(
                    _line(
                        WARN if flagged else OK,
                        "extract-gate flagged docs",
                        _extract_gate_detail(flagged, flagged_by_code, flagged_retired),
                    )
                )
                # R-122-13 / R-122-25 (plan citefail R2): the REPORT-ONLY ">50 % ungrounded"
                # count, directly under the soft flag it shares a quantity with. INFO on a
                # reading; WARN only when the query itself fails; deliberately NOT folded into
                # `problems` either way (pinned by test).
                _ug_status, _ug_detail = _ungrounded_share_line(conn)
                click.echo(_line(_ug_status, "ungrounded > 50% (report)", _ug_detail))
                # OI-677 / OI-743 (session 142, plan step D-PRE): extract verdicts that are NOT a
                # full run's (report-only), and the open (else newest) ingestion session's
                # metrics_write_failed rows (WARN on any). Each row swallows its own query failure
                # and rolls back; neither enters `problems` (pinned by test).
                from km.cli import ingest_session_status as _iss

                for _iss_status, _iss_label, _iss_detail in _iss.status_rows(
                    conn, open_pairs=open_pairs
                ):
                    click.echo(_line(_iss_status, _iss_label, _iss_detail))
                # A6 / OI-170: the bind-ledger census USED to run live here — three sequential
                # scans and 15,082 buffer hits on every `km status` invocation, against the
                # 0026/0038 header contract that names it a reader allowed to stay on a scan
                # "at campaign/report cadence, not per request". It now renders out of the
                # newest PERSISTED health snapshot in the `Health:` block below, and
                # `km resolver-census` is the cheap non-persisting on-demand read.
                # Part A saturation observability (Task 8): the citation_fail_rate stratum
                # rollup (Trap 3 — latest-run scoped + clean-anchor cross-check) + saturation
                # health (OI-29). Best-effort: a DB the 0012 migration has not reached (no
                # extraction_passes/group_meta) reads as OK/"—" rather than crashing status.
                # Thresholds are PROVISIONAL (re-derived on clean canon; NEVER on dirty canon).
                click.echo(_saturation_status_line(conn, cfg))
                _rc_status, _rc_detail = _relation_check_line(conn, cfg.toml)  # OI-1394
                click.echo(_line(_rc_status, "relation check", _rc_detail))
                problems += 1 if _rc_status == FAIL else 0
                # OI-116: embed-serving canary health (last 24 h of km.embed_probe). After
                # OI-113 gated the accidental-canary tension producer OFF, this is the only
                # detector for the embedding-anomaly class — surface it loudly (OI-29).
                emb_status, emb_line = _embed_health_status_line(conn, latest_out=_canary_latest)
                click.echo(emb_line)
                problems += 1 if emb_status == FAIL else 0
                # OI-125: the CROSS-REQUEST half of the same anomaly. The canary line above
                # is intra-batch only and cannot see attractor groups that span requests and
                # days; this reads the last `km embed-dup-scan` summary. WARN-only on
                # purpose — the fault is owner-side, so it must not flip the exit code.
                _dup_status, _dup_line = _embed_dup_scan_status_line(conn, cfg.toml)
                click.echo(_dup_line)
                # OI-1156: which search header the index was made with, against km.toml's
                _sh_status, _sh_detail = _search_header_line(conn, cfg.toml)
                click.echo(_line(_sh_status, "search header", _sh_detail))
                problems += 1 if _sh_status == FAIL else 0
                # OI-181 R7: the synthesis plane's health — published / dark / lint-blocked.
                # WARN-only: the lint backlog is a known standing posture, not a pre-flight
                # blocker, and this line is its first (and only) operator surface.
                _pl_status, _pl_detail = _page_lint_line(conn)
                click.echo(_line(_pl_status, "pages (lint posture)", _pl_detail))
                # OI-397 (b)+(a): suppression volume per stratum, and the invariant that a
                # non-extract-eligible chunk carries no claims. One statement, one scan,
                # measured at 13.2 ms (see `_SUPPRESSION_SQL`).
                _sup_status, _sup_detail = _suppression_line(conn)
                click.echo(_line(_sup_status, "suppressed chunks", _sup_detail))
                if _sup_status == FAIL:
                    problems += 1
                # OI-359: a POINTER, not a live scan — the aggregate is a full `km.claims`
                # scan and OI-201's rule is about query COST (the measurement is in
                # `_VOLUME_SQL`'s comment and the lane run log, deliberately NOT in the rendered
                # text: a number frozen into a status string is stale after the next reset).
                #
                # The glyph is NOT a permanent `[!]` (work review MINOR-3): this line reports
                # nothing about the corpus, so it carries the neutral posture and leaves the
                # amber for lines that have measured something. The number lives one command
                # away, and `km strata volume` renders "no cell…" when there is nothing to say.
                click.echo(
                    _line(
                        OK,
                        "sub-threshold canonical volume",
                        "not rendered live (a full km.claims scan — OI-201 query cost): run "
                        "`km strata volume` for canonical claims held by SUPPORTED-tier cells "
                        "that can never become spot-check DUE (OI-359)",
                    )
                )
                eff = effective_config(conn, cfg.toml)
                orch = eff.get("orchestrator") or {}
                gated = list(orch.get("gated_stages") or [])
                gate_open = lane_open(gated[0], eff) if gated else True
                icon, detail = _lane_gate_display(
                    gate_open,
                    orch.get("mode", "steady"),
                    bool(orch.get("lane_gate_open")),
                    gated,
                )
                click.echo(_line(icon, "lane gate", detail))
                # OI-29: the unified silent-degradation surface. Placed AFTER the lane gate and
                # still inside the connection block — every source but backups is DB-backed, it
                # must sit after the _abort_recover-protected lines so an earlier failed query
                # cannot kill it, and before `Model plane:` so the config-only trailer (which
                # renders even with the DB down) stays intact.
                _deg_problems, _deg_lines = _degradations_section(conn)
                for _deg_line in _deg_lines:
                    click.echo(_deg_line)
                problems += _deg_problems
                # E7/OI-238: the health engine's compact block. It READS the newest persisted
                # `health.snapshot` and nothing else — it never executes a check (design §5
                # delta 3: no writing GET, and `km status` must stay cheap). A missing snapshot
                # renders UNKNOWN with the command that produces one, never green.
                for _h_line in _health_section(conn):
                    click.echo(_h_line)
        except Exception as exc:  # noqa: BLE001 — status must never crash
            problems += 1
            click.echo(_line(FAIL, "connection", str(exc).splitlines()[0]))

    # --- Model plane (config only; no live-endpoint probe here — see the "km status does
    # NOT probe model endpoints" note in CURRENT-STATE. True since Wave 0, when no model
    # host existed yet at all; unchanged now that gpu-host serves live.) ---
    click.echo("Model plane (LiteLLM):")
    click.echo(
        _line(
            OK if cfg.env_file_present else WARN,
            "/etc/km/env",
            "present" if cfg.env_file_present else "absent",
        )
    )
    click.echo(
        _line(
            OK if cfg.llm_base_url else WARN,
            "KM_LLM_BASE_URL",
            cfg.llm_base_url or "not set (needed Wave 2+)",
        )
    )
    click.echo(
        _line(
            OK if cfg.llm_api_key else WARN,
            "KM_LLM_API_KEY",
            "set" if cfg.llm_api_key else "not set (needed Wave 2+)",
        )
    )
    # Review m1: the gitignored sentinel reference pins. Config + filesystem only, so it
    # belongs here (renders even when the DB is unreachable) rather than beside the
    # embed-canary line it complements.
    _sp_status, _sp_detail = _sentinel_pin_line(cfg, _canary_latest)
    click.echo(_line(_sp_status, "embed sentinel pins", _sp_detail))

    click.echo("")
    if problems:
        click.echo(f"status: {problems} problem(s) — see FAIL lines above.")
        sys.exit(1)
    click.echo("status: OK")


# ===============================================================================================
# `km degradations` — the OI-29 drill-down the `Degradations:` status section points at (§6.1)
# ===============================================================================================
_SINCE_UNITS = {"h": 1, "d": 24, "w": 24 * 7}


def _parse_since(value: str) -> int:
    """`24h` / `7d` / `2w` / a bare number of hours -> hours. Raises on anything else.

    Refused rather than defaulted on purpose: a typo that silently became the default window
    would make an operator read a 24 h picture believing it was a week's.
    """
    raw = (value or "").strip().lower()
    if not raw:
        raise click.BadParameter("--since must not be empty")
    mult = _SINCE_UNITS.get(raw[-1], 1)
    digits = raw[:-1] if raw[-1] in _SINCE_UNITS else raw
    if not digits.isdecimal() or int(digits) <= 0:
        raise click.BadParameter(f"cannot parse --since {value!r} (try 24h, 7d, 2w)")
    return int(digits) * mult


def _posture_mark(posture: str) -> str:
    return {"ok": "\u2713", "warn": "!", "fail": "\u2717", "unsurfaced": "\u00b7"}.get(posture, "?")


def _echo_degradation_rows(rep: dict, plane: str | None) -> None:
    """Human rendering. Prints EVERY class the filter admits — including the ones with no probe.

    A drill-down that lists only the classes it can measure is the silent degradation this
    epic exists to end, so `unsurfaced` gets its own mark and its `persists` prose rather than
    being filtered out of the operator's view.
    """
    rows = [c for c in rep["classes"] if plane is None or c["plane"] == plane]
    summary = rep.get("summary", {})
    click.echo(
        f"Degradations ({rep['window_hours']} h window; counts are lower bounds"
        " \u2014 writes are throttled per class)"
    )
    click.echo(
        f"  {summary.get('fail', 0)} fail \u00b7 {summary.get('warn', 0)} warn \u00b7 "
        f"{summary.get('ok', 0)} ok \u00b7 {summary.get('unsurfaced', 0)} unsurfaced"
        f" \u00b7 {summary.get('probes_failed', 0)} probe(s) unmeasurable"
    )
    if summary.get("ledger_writes_lost"):
        click.echo(
            f"  \u26a0 {summary['ledger_writes_lost']} ledger write(s) LOST \u2014 counts in this"
            " window are INCOMPLETE"
        )
    for owner, why in sorted((rep.get("split_refused") or {}).items()):
        # OI-956: the per-class split was refused on this line; its classes share its posture.
        click.echo(f"  \u26a0 {owner}: per-class split refused ({why}) \u2014 shared posture kept")
    for row in rows:
        click.echo(
            f"  [{_posture_mark(row['posture'])}] {row['id']:<42s} {row.get('detail') or ''}"
        )
        bits = [f"tier={row['tier']}"]
        if row.get("oi"):
            bits.append(row["oi"])
        if row.get("expires"):
            # An accepted risk's end condition travels with it to every surface (§5.3).
            bits.append(f"expires {row['expires']}")
        if row.get("rendered_by") and row["rendered_by"] != row["id"]:
            # A shared line. On an un-split line this class's posture and detail come from the
            # OWNING class's one measurement; on a split event line (OI-956) they are this class's
            # own. Either way the line's owner is named, so a covered class never looks as though
            # it individually accounted for the whole line's count.
            bits.append(f"line owned by {row['rendered_by']}")
            if row.get("posture_scope") == "class":
                # OI-956 / OI-1079: a split event line — this posture is this class's OWN events.
                bits.append("posture from this class's own events")
        if row["posture"] == "unsurfaced":
            bits.append(f"persists: {row.get('persists')}")
        click.echo(f"      {' \u00b7 '.join(bits)}")


# ===============================================================================================
# `km health` — the E7/OI-238 self-health engine's operator surface
# ===============================================================================================
@cli.command("health")
@click.option("--json", "as_json", is_flag=True, help="Emit the payload GET /api/health serves.")
def health_cmd(as_json: bool) -> None:
    """Run every health check and record ONE snapshot (OI-238; D-IMPL-200 ruling 5).

    THIS IS THE ONLY WRITING SURFACE of the health engine, along with `km-health.timer` which
    runs this same command. `km status`'s Health block and `GET /api/health` READ the newest
    persisted snapshot and never execute a check (design §5 delta 3).

    What it writes: exactly one `health.snapshot` audit row, plus a `health.alert` row when a
    check crosses OK -> WARN/FAIL and a `health.clear` when one recovers. Append-only — open
    state is DERIVED from the newest row per key, and nothing ever UPDATEs km.audit_log.

    What it does NOT do: act. Every check is read-only, no model endpoint is probed (the infra
    checks READ the results the existing timers persist), and the remedies are printed as
    DOCUMENTED COMMANDS for the administrator to run. Detect, record, notify — act never.
    """
    from km.health import runner, store

    cfg = load_config()
    engine = make_engine(cfg)
    with engine.connect() as conn:
        snapshot, findings, scored = runner.run_health(conn, cfg)
    with engine.begin() as write_conn:
        persisted = runner.persist(write_conn, snapshot, findings, scored)
        open_alerts = store.open_alerts(write_conn)

    if as_json:
        payload = snapshot.model_dump(mode="json")
        payload["summary"] = snapshot.summary()
        payload["status"] = snapshot.status
        payload["persisted"] = persisted
        payload["open_alerts"] = {
            key: {**alert, "ts": alert["ts"].isoformat()} for key, alert in open_alerts.items()
        }
        click.echo(json.dumps(payload, indent=2, default=str))
    else:
        from km.health import render

        for line in render.render_run(snapshot, persisted, open_alerts):
            click.echo(line)

    # A FAIL is the exit code an operator (or the timer's journal) can act on; WARN and UNKNOWN
    # are not, deliberately — UNKNOWN is the resting state of every infra check on a box whose
    # probe timers are disabled, and exiting non-zero for it would make the signal worthless.
    if any(c.status == "FAIL" for c in snapshot.checks):
        sys.exit(1)


@cli.command("degradations")
@click.option("--class", "class_id", default=None, help="Drill into ONE registered class.")
@click.option("--plane", default=None, help="Filter the listing by plane (retrieval, claims, ...).")
@click.option("--since", default="24h", show_default=True, help="Window: 24h, 7d, 2w.")
@click.option("--limit", type=int, default=50, show_default=True, help="Ledger rows per class.")
@click.option("--json", "as_json", is_flag=True, help="Emit the payload the admin API serves.")
def degradations_cmd(
    class_id: str | None, plane: str | None, since: str, limit: int, as_json: bool
) -> None:
    """The OI-29 silent-degradation surface, in detail (read-only).

    `km status`'s `Degradations:` section is one line per class by design; this is where the
    breakdown lives. `--json` emits EXACTLY the payload `GET /admin/degradations` serves, so
    the CLI, the API and the frontend cannot drift into disagreeing about what is degrading
    (design §6.1) \u2014 which is the failure this epic exists to end, not a convenience.
    """
    from km.common.degradations import report as degradation_report

    hours = _parse_since(since)
    engine = make_engine()
    with engine.connect() as conn:
        if class_id:
            try:
                payload = degradation_report.class_detail(conn, class_id, hours=hours, limit=limit)
            except KeyError:
                # The vocabulary is CLOSED (design §3.3): a typo must not look like a healthy
                # class, so this exits non-zero rather than printing an empty result.
                raise click.ClickException(
                    f"unknown degradation class {class_id!r} \u2014 run `km degradations` for the"
                    " catalog"
                ) from None
            if as_json:
                click.echo(json.dumps(payload, indent=2, default=str))
                return
            click.echo(f"{payload['id']} \u2014 {payload['title']}")
            click.echo(f"  tier={payload['tier']} posture={payload['posture']} {payload['detail']}")
            click.echo(f"  persists: {payload['persists']}")
            for ev in payload.get("events") or []:
                click.echo(f"  [{ev.get('severity')}] {ev.get('ts')} {ev.get('detail')}")
            if not payload.get("events") and payload.get("shape") != "S":
                click.echo(f"  (no ledger rows in {hours} h)")
            return
        rep = degradation_report.build_report(conn, hours)
        if as_json:
            click.echo(json.dumps(rep, indent=2, default=str))
            return
        _echo_degradation_rows(rep, plane)


# ===============================================================================================
# `km gateway-census` / `km gateway-prune` — the OI-179 per-request gateway outcome ledger
# (lane-GL orchestrator patch P3). Both read the JSONL tree directly; neither touches the DB.
# ⚠ `km status` deliberately does NOT call these: at campaign scale the tree is millions of
# JSON lines and `km status` is run constantly (OI-187). A status line needs an aggregate
# first — lane-GL P5, still owed.
# ===============================================================================================
def _gateway_ledger_dir(dir_opt: Path | None) -> Path:
    """--dir > KM_GATEWAY_LEDGER_DIR > the module default, resolved in ONE place."""
    from km.common import gateway_ledger

    return Path(dir_opt) if dir_opt else gateway_ledger.ledger_dir()


def _check_day(label: str, value: str | None) -> None:
    if value is None:
        return
    try:
        datetime.strptime(value, "%Y-%m-%d")  # noqa: DTZ007 — a day-directory NAME, not an instant
    except ValueError:
        raise click.BadParameter(f"{label} must be YYYY-MM-DD, got {value!r}") from None


def _echo_outcome_table(title: str, by_key: dict[str, dict[str, int]]) -> None:
    if not by_key:
        return
    click.echo(f"\n  {title}")
    outcomes = sorted({o for row in by_key.values() for o in row})
    for key in sorted(by_key, key=lambda k: -sum(by_key[k].values())):
        row = by_key[key]
        bits = " ".join(f"{o}={row[o]}" for o in outcomes if row.get(o))
        click.echo(f"    {key:<34s} {sum(row.values()):>8,}  {bits}")


@cli.command("resolver-census")
@click.option("--json", "as_json", is_flag=True, help="Emit the raw census payload.")
@click.option(
    "--limit",
    type=int,
    default=None,
    help="Override the per-read row/group cap ([health].census_limit).",
)
@click.option(
    "--write-epoch",
    is_flag=True,
    help="DEPLOY STEP: write the ONE resolver.census_epoch audit row and exit. Audited.",
)
@click.option(
    "--reason",
    default=None,
    help='Why this epoch row exists (REQUIRED with --write-epoch), e.g. "S74 deploy <sha>".',
)
@click.option(
    "--supersede",
    is_flag=True,
    help="Write a SECOND epoch row (recording the one it supersedes). The reader still "
    "brackets on the FIRST row — this records intent, it does not move the fail line.",
)
def resolver_census_cmd(
    as_json: bool, limit: int | None, write_epoch: bool, reason: str | None, supersede: bool
) -> None:
    """A6 / OI-170 — the standing bind-ledger false-merge census. Read-only by default.

    This is the SCORECARD half of the ruling (the `km status` half renders out of the newest
    persisted `km health` snapshot). It writes NO snapshot and no audit row, which is
    load-bearing: the E-smoke plan's one-snapshot rule makes a stray `km health` a
    self-inflicted NO-GO, so the drain-time surface has to be non-persisting.

    ⚠ Every count is a LOWER BOUND when a read hits `[health].census_limit` — the payload says
    so per aperture (`truncated`), and so does this report.

    ⚠ Exactly ONE reading here is gate-worthy, and it is COVERAGE — "does every post-epoch row
    of every bind-producing action carry a guard disposition?". The collision-shaped readings
    (guard residual, form-collision candidates, fan-in groups) have no measured precision or
    recall on this corpus and are moved by corpus composition and by the deployed guard itself;
    they are CANDIDATE LISTS for a human, never verdicts, and the false-merge RATE is not
    measured by any of them (see the `not_measured` block the report prints).

    `--write-epoch` is the deploy act (build plan §5.2, `[R6]`): it inserts ONE
    `resolver.census_epoch` audit row carrying the census version, the deployed commit and the
    reason. "Post-epoch" is `audit_log.id > that row's id` — a primary-key bracket, never a
    `ts` scan (OI-201) — and a post-epoch bind row with no `guards` key FAILS the coverage
    check, which is the fail-open direction the whole instrument exists to catch.

    A SECOND epoch row is refused unless `--supersede` is given, and even then the reader keeps
    bracketing on the FIRST row: otherwise a coverage FAIL on rows a missed worker restart left
    unstamped would be cleared by re-running this command, with nothing fixed.
    """
    from km.claims import false_merge_census as census
    from km.health.config import load_thresholds

    cfg = load_config()
    engine = make_engine(cfg)
    thresholds = load_thresholds(cfg.toml)

    if write_epoch:
        if not (reason or "").strip():
            raise click.UsageError('--write-epoch requires --reason "<why>" (it is audited).')
        commit = _repo_commit()
        try:
            with engine.begin() as conn:
                row = census.write_epoch(
                    conn,
                    actor=f"cli:{os.environ.get('USER', 'admin')}",
                    commit=commit,
                    reason=reason.strip() if reason else "",
                    supersede=supersede,
                )
        except census.EpochExists as exc:
            click.echo(f"REFUSED — {exc}", err=True)
            raise SystemExit(2) from exc
        click.echo(
            f"resolver.census_epoch written — audit id {row['id']}, "
            f"{census.CENSUS_VERSION}, commit {commit or '(unknown)'}"
            + (f", supersedes {row['ref']['supersedes_id']}" if row["ref"]["supersedes_id"] else "")
        )
        click.echo(
            "  Every bind row written from here on is post-epoch. Deploy order (build plan"
            " §5.2, `[R6]`): verify `km` is job-idle (no `running` jobs) and write this row"
            " BEFORE the DEP.07 restart, so no post-deploy bind can precede it. A bind"
            " written by pre-stamp code AFTER this row is a coverage FAIL — which is the"
            " fail-open direction the check exists to catch."
        )
        click.echo(
            "  This row lives in `km.audit_log` and is DROPPED BY ANY DATABASE RESET"
            " (`deploy/reset-dev.sh` drops the database) — re-run this command after a reset,"
            " before the first submit. Binds written after the reset and before the new epoch"
            " row are pre-epoch FOREVER (the reader takes min(id)): never a pass, never a"
            " failure."
        )
        return

    with engine.connect() as conn, conn.begin():
        payload = census.build_payload(
            conn,
            limit=int(limit or thresholds.census_limit),
            statement_timeout=thresholds.statement_timeout,
        )

    if as_json:
        click.echo(json.dumps(payload, indent=2, default=str))
        return
    click.echo("")
    for line in census.render_lines(payload):
        click.echo(line)
    click.echo("")


def _repo_commit() -> str:
    """`git rev-parse --short HEAD`, best-effort — the epoch row records WHICH tree shipped the
    stamp, which is the only thing that makes a pre/post-epoch split interpretable later."""
    import subprocess

    try:
        return subprocess.run(  # noqa: S603 - fixed argv, no shell, no user input
            ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
            cwd=REPO_ROOT,
        ).stdout.strip()
    except Exception:  # noqa: BLE001 — a version stamp is best-effort by contract
        return ""


@cli.command("gateway-census")
@click.option(
    "--dir",
    "dir_opt",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Ledger root (default: $KM_GATEWAY_LEDGER_DIR or /srv/km/derived/gateway-ledger).",
)
@click.option("--since", default=None, help="Earliest day directory, YYYY-MM-DD (inclusive).")
@click.option("--until", default=None, help="Latest day directory, YYYY-MM-DD (inclusive).")
@click.option("--json", "as_json", is_flag=True, help="Emit the raw census JSON.")
def gateway_census_cmd(
    dir_opt: Path | None, since: str | None, until: str | None, as_json: bool
) -> None:
    """Gateway attempts by model x outcome, with the 408/499 split (OI-179). Read-only.

    This is the census the 500-doc run scorecard could not produce: `km.common.llm._post`
    absorbs 429/5xx/timeouts x3 INSIDE one orchestrator job attempt, so the job-level retry
    counter (`[orchestrator].max_attempts = 1`) can never see them. Each absorbed attempt is
    one record here.

    ⚠ `complete: false` means records were DROPPED and every count below is a LOWER BOUND,
    not the measurement — the same disclosure rule as `km.degradations.dropped_since_last`.
    """
    from km.common import gateway_ledger

    _check_day("--since", since)
    _check_day("--until", until)
    root = _gateway_ledger_dir(dir_opt)
    rep = gateway_ledger.census(gateway_ledger.read(root, since=since, until=until))
    if as_json:
        click.echo(json.dumps({"dir": str(root), **rep}, indent=2, default=str))
        return

    click.echo(f"\nGateway ledger census — {root}")
    if not root.exists():
        # Absence is NOT evidence of a broken ledger: until the workers are restarted the
        # ledger does not exist in any running process (lane-GL P1).
        click.echo("  (no ledger directory — not yet written, or the workers pre-date it)")
        return
    window = " ".join(f"{k} {v}" for k, v in (("since", since), ("until", until)) if v)
    click.echo(f"  window           {window or 'all days on disk'}")
    click.echo(f"  attempts         {rep['n_attempts']:,}")
    click.echo(f"  calls (final)    {rep['n_calls']:,}")
    if not rep["complete"]:
        click.echo(
            f"  ⚠ INCOMPLETE — {rep['dropped']:,} record(s) DROPPED; every count here"
            " is a LOWER BOUND"
        )
    _echo_outcome_table("model", rep["by_model"])
    _echo_outcome_table("stage / purpose", rep["by_stage"])
    if rep["latency"]:
        click.echo("\n  latency (ms)                            n      p50      p95      max")
        for model, lat in sorted(rep["latency"].items()):
            click.echo(
                f"    {model:<30s} {lat['n']:>8,} {lat['p50_ms']:>8.0f}"
                f" {lat['p95_ms']:>8.0f} {lat['max_ms']:>8.0f}"
            )
    # XBATCH 6A (session 120, R-120-4): per-call SERVICE time (grant -> forward end; queue wait
    # excluded), the reading the owner's timeout watch uses — latency above includes the
    # dispatcher queue wait. REPORT-ONLY. Absent for a ledger that pre-dates the keys.
    if rep.get("busy"):
        near_s = gateway_ledger.NEAR_TIMEOUT_MS / 1000.0
        click.echo(
            "\n  busy / service (ms)                     n      p50      p99      max"
            f"  n>={near_s:.0f}s"
        )
        for model, busy in sorted(rep["busy"].items()):
            click.echo(
                f"    {model:<30s} {busy['n']:>8,} {busy['p50_ms']:>8.0f}"
                f" {busy['p99_ms']:>8.0f} {busy['max_ms']:>8.0f} {busy['n_near_timeout']:>7,}"
            )
    if any(set(r) != {"none"} for r in (rep.get("finish_reasons") or {}).values()):
        click.echo("\n  finish reasons (native)")
        for model, reasons in sorted(rep["finish_reasons"].items()):
            cells = "  ".join(f"{k}={v:,}" for k, v in sorted(reasons.items()))
            click.echo(f"    {model:<30s} {cells}")
    click.echo("")


@cli.command("gateway-prune")
@click.option(
    "--dir",
    "dir_opt",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Ledger root (default: $KM_GATEWAY_LEDGER_DIR or /srv/km/derived/gateway-ledger).",
)
@click.option("--keep-days", type=int, required=True, help="Retain this many days, ending today.")
@click.option("--apply", "do_apply", is_flag=True, help="Actually delete. Default is a dry run.")
def gateway_prune_cmd(dir_opt: Path | None, keep_days: int, do_apply: bool) -> None:
    """Drop gateway-ledger day directories older than --keep-days. DRY RUN unless --apply.

    Measured footprint is ~460 B/record (~2.3 GB per 5M attempts) on a host whose 20 GiB
    ceiling is permanent (R9), so this is real retention, not housekeeping. Only whole
    `YYYY-MM-DD` directories below the horizon are removed, and anything whose name does not
    parse as a date is skipped — so a half-written day cannot be deleted by hand.
    """
    from km.common import gateway_ledger

    if keep_days < 1:
        raise click.BadParameter("--keep-days must be >= 1")
    root = _gateway_ledger_dir(dir_opt)
    doomed = gateway_ledger.prune_plan(root, keep_days=keep_days)
    click.echo(f"Gateway ledger prune — {root} (keep {keep_days} day(s))")
    if not doomed:
        click.echo("  nothing below the horizon")
        return
    for path in doomed:
        click.echo(f"  {'removing' if do_apply else 'would remove'} {path.name}")
    if not do_apply:
        click.echo(f"  DRY RUN — {len(doomed)} day(s) would be removed; re-run with --apply")
        return
    removed = gateway_ledger.prune(root, keep_days=keep_days)
    click.echo(f"  removed {removed} day(s)")


@cli.group()
def corpus() -> None:
    """Corpus inspection (read-only)."""


@corpus.command("census")
@click.argument("root", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--json", "as_json", is_flag=True, help="Emit the raw census JSON.")
@click.option(
    "--ocr-pages-per-hour",
    type=float,
    default=0.0,
    help="Wave-2 measured km-ocr throughput; enables the resolution-9 OCR-schedule call.",
)
@click.option(
    "--extract-pages-per-hour",
    type=float,
    default=0.0,
    help="Wave-2 measured extraction throughput; pairs with --ocr-pages-per-hour.",
)
def corpus_census(
    root: Path, as_json: bool, ocr_pages_per_hour: float, extract_pages_per_hour: float
) -> None:
    """Measure a corpus: formats, pages, scanned fraction, languages.

    CPU-only and read-only — no model endpoints, no database, nothing written to
    ROOT. Mandated by the master plan and addendum resolution 9 as the pre-campaign
    step that decides the single-phase vs two-phase OCR schedule.

    Language is MEASURED with fastText, never inferred from filenames.
    """
    from km.ingest.census import ocr_schedule_note, run_census, to_json

    cfg = load_config().toml
    c = run_census(root, cfg)
    if as_json:
        click.echo(to_json(c))
        return

    click.echo(f"\nCorpus census — {root}\n")
    click.echo(f"  documents        {len(c.docs)}")
    ing = sum(1 for d in c.docs if d.ingestible)
    blocked = [d for d in c.docs if not d.ingestible]
    click.echo(f"  ingestible       {ing}/{len(c.docs)}")
    if blocked:
        kinds = Counter(Path(d.path).suffix.lower() or "(none)" for d in blocked)
        click.echo(
            "  NOT ingestible   "
            + ", ".join(f"{n}x {e}" for e, n in kinds.most_common())
            + "  (not in intake.accepted_extensions)"
        )
    click.echo(f"  pages            {c.total_pages:,} ({c.total_scanned_pages:,} scanned)")
    click.echo(f"  scanned fraction {c.scanned_page_fraction:.1%} of pages")

    click.echo("\n  format      docs   pages  scanned")
    for fmt, n in sorted(c.by_format().items()):
        ds = [d for d in c.docs if d.fmt == fmt]
        pages = sum(d.pages or 0 for d in ds)
        scan = sum(d.scanned_pages or 0 for d in ds)
        click.echo(f"  {fmt:<10} {n:>5} {pages:>7} {scan:>8}")

    click.echo("\n  language    docs   (measured, not inferred from filenames)")
    for lang, n in sorted(c.by_language().items(), key=lambda kv: -kv[1]):
        click.echo(f"  {lang:<10} {n:>5}")

    if ocr_pages_per_hour and extract_pages_per_hour:
        click.echo(
            "\n  OCR schedule     "
            + ocr_schedule_note(c, ocr_pages_per_hour, extract_pages_per_hour)
        )
    else:
        click.echo(
            "\n  OCR schedule     not computed — pass --ocr-pages-per-hour and"
            " --extract-pages-per-hour (Wave-2 measurements)"
        )
    click.echo("")


@cli.group()
def ingest() -> None:
    """Document intake (FR-I1)."""


def _effective_cfg(engine) -> dict:
    toml = load_config().toml
    with engine.connect() as conn:
        return effective_config(conn, toml)


def _intake_relpath(path: Path) -> str | None:
    """Intake-relative posix path when under the intake dir; else None.

    Only a genuine intake-relative path may serve as the M8 logical-identity
    key: a cwd-dependent as-typed path must never enter the watcher's
    `meta.intake_relpath` namespace, where it could silently auto-supersede
    an unrelated watcher-ingested document (T5-DA-2). Non-intake submits
    still get path-based classification via `classify_relpath`."""
    intake_dir = Path(load_config().paths["intake"])
    try:
        return path.resolve().relative_to(intake_dir.resolve()).as_posix()
    except ValueError:
        return None


@ingest.command("submit")
@click.argument("path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--priority", type=int, default=5, show_default=True)
@click.option("--source-type", "source_type", type=click.Choice(SOURCE_TYPES), default=None)
@click.option("--new-version-of", "new_version_of", type=click.UUID, default=None)
def ingest_submit(
    path: Path, priority: int, source_type: str | None, new_version_of: uuid.UUID | None
) -> None:
    """Ingest one file: raw store + documents row + identify job (one txn)."""
    from km.ingest.intake import ingest_path

    engine = make_engine()
    rel = _intake_relpath(path)
    doc_id = ingest_path(
        engine,
        path,
        source_type=source_type,
        priority=priority,
        new_version_of=new_version_of,
        intake_relpath=rel,
        # Outside the intake dir the as-typed path feeds mapping rules only
        # (meta.submit_path), never M8 version detection (T5-DA-2).
        # Store the ABSOLUTE path: the old .lstrip("/") persisted a malformed
        # "home/ai/..." into meta.submit_path on every submit. It was never needed —
        # _glob_match_depth is segment-anchored and matches at any depth, verified
        # identical with and without the leading slash.
        classify_relpath=None if rel is not None else path.resolve().as_posix(),
        cfg=_effective_cfg(engine),
    )
    click.echo(str(doc_id))


@ingest.command("watch")
@click.option("--once", is_flag=True, help="Run a single scan pass and exit.")
def ingest_watch(once: bool) -> None:
    """Watch the intake directory (M33 stability rule / .staging rename-in)."""
    from km.ingest.intake import watch

    engine = make_engine()
    watch(engine, _effective_cfg(engine), once=once)


@ingest.command("progress")
def ingest_progress() -> None:
    """Per-stage job histogram + documents by status (FR-I14 / NFR-8)."""
    from km.orchestrator import core

    engine = make_engine()
    with engine.connect() as conn:
        data = core.progress(conn)
    _echo_progress(data)


@ingest.command("force-accept")
@click.option("--doc-id", "doc_id", type=click.UUID, required=True, help="Document to accept.")
@click.option("--actor", required=True, help="Human actor for the audit trail (invariant 3).")
@click.option(
    "--reason", required=True, help="Durable why — an override without one is unreviewable."
)
@click.option(
    "--apply", "apply_", is_flag=True, default=False, help="Write it (default: read-only preview)."
)
def ingest_force_accept(doc_id: uuid.UUID, actor: str, reason: str, apply_: bool) -> None:
    """FR-I13 force-accept: accept a quarantined document DESPITE its failed gate.

    Its claims become advisory (advisory_reason 'force_accept') until the document is
    re-extracted, its chunks return to retrieval, and its entity pages are re-projected.
    The undo is POST /admin/quarantine/{doc_id}/rerun: it re-runs the document from
    'identify', which tears the claim layer down and re-extracts it — the fresh claims are
    stamped 'force_accept' only if the document is STILL 'degraded' at resolve time, so a
    re-run that passes its gates reverses this act (the 'degraded' doc_regions rows survive).
    No code path removes the stamp from an EXISTING claim: the advisory sweep only
    adds/removes 'stratum_gate'. ONE document per invocation — get the doc_id from
    GET /admin/quarantine or the alert's detail.doc_id.

    A12 / OI-251: this is the surface E7's undo-lever table names (km.health.levers).
    """
    from km.ingest.quarantine import force_accept, force_accept_preview

    engine = make_engine()
    with engine.begin() as conn:
        # Lock the row the refusal is computed on when we are about to write it (fold round 2
        # [F5]); a dry run reads unlocked — it has nothing to protect and must not block a drain.
        pre = force_accept_preview(conn, doc_id, lock=apply_)
        if not pre["found"]:
            raise click.UsageError(pre["refusal"])
        click.echo(
            f"doc {doc_id}  {pre['filename']}  status={pre['status']}"
            f"  code={pre['quarantine_code'] or '-'}"
        )
        click.echo(
            f"  regions: {pre['regions_quarantined']} quarantined,"
            f" {pre['regions_degraded']} degraded"
            f"      chunks: {pre['chunks']} ({pre['chunks_hidden']} hidden from retrieval)"
        )
        click.echo(
            f"  claims: {pre['claims']} ({pre['claims_would_flip']} would become advisory)"
            f" across {pre['entities']} entities -> {pre['entities']} pages re-projected"
        )
        if pre["note"]:
            click.echo(f"  note: {pre['note']}")
        if pre["refusal"]:
            raise click.ClickException(f"refusing: {pre['refusal']}")
        if not apply_:
            click.echo("DRY RUN — nothing written. Re-run with --apply to write it.")
            return
        out = force_accept(conn, doc_id, actor, reason=reason, via="cli")
    click.echo(
        f"force-accepted {doc_id}: status {out['prior_status']} -> degraded,"
        f" {out['claims_flipped']} claims advisory, {out['regen_entities']} entity pages"
        f" enqueued ({out['regen_jobs']} regen jobs), {out['tensions_flagged']} tensions"
        f" flagged for re-eval, {out['contradict_jobs']} contradict job(s),"
        f" ingest continued: {', '.join(out['continued']) or 'no'}."
        f" audit id = {out['audit_id']}"
    )


def _parse_page_range(value: str) -> tuple[int, int]:
    """`--pages a-b` or `a` -> (a, b) with 1 <= a <= b; anything else is a usage error."""
    parts = value.split("-")
    if len(parts) not in (1, 2) or not all(p.isdecimal() for p in parts):
        raise click.BadParameter(f"expected 'a' or 'a-b' (positive page numbers), got {value!r}")
    a, b = int(parts[0]), int(parts[-1])
    if a < 1 or b < a:
        raise click.BadParameter(f"expected 1 <= a <= b, got {value!r}")
    return a, b


@ingest.command("region-accept")
@click.option(
    "--doc-id", "doc_id", type=click.UUID, required=True, help="Document carrying the held region."
)
@click.option("--pages", required=True, help="The held region's EXACT page bounds: 'a' or 'a-b'.")
@click.option("--actor", required=True, help="Human actor for the audit trail (invariant 3).")
@click.option(
    "--reason", required=True, help="Durable why — an override without one is unreviewable."
)
@click.option(
    "--apply", "apply_", is_flag=True, default=False, help="Write it (default: read-only preview)."
)
def ingest_region_accept(
    doc_id: uuid.UUID, pages: str, actor: str, reason: str, apply_: bool
) -> None:
    """OI-624 region-accept: return ONE held page range of a document to retrieval and extraction.

    The exact-bounds quarantined doc_regions row(s) become 'degraded'; that range's chunks are retrievable again (never a
    drop marker, never a page another quarantined row still covers); its searchable-only figure transcription becomes
    claimable (R-129-1); the range's entity pages are re-projected; ONE extract job re-extracts exactly that range; ONE
    audit row. The document's status and every claim's advisory state are untouched — claims from the page are canonical
    (R-129-2). Undo: `km ingest region-unaccept` with the same --doc-id / --pages (re-holds the range, tears its claims
    down; OI-642). A full re-evaluation of the page from OCR is POST /admin/quarantine/{doc_id}/rerun. Doc-scope holds
    use `km ingest force-accept`.
    """
    from km.ingest.quarantine import RegionAcceptRefused, region_accept, region_accept_preview

    try:
        page_start, page_end = _parse_page_range(pages)
    except click.BadParameter as exc:
        raise click.UsageError(str(exc)) from exc
    engine = make_engine()
    with engine.begin() as conn:
        pre = region_accept_preview(conn, doc_id, page_start, page_end)
        if not pre["found"]:
            raise click.UsageError(pre["refusal"])
        click.echo(
            f"doc {doc_id}  {pre['filename']}  status={pre['status']}  pages={page_start}-{page_end}"
        )
        click.echo(
            f"  regions: {len(pre['region_ids'])} quarantined ({', '.join(pre['codes']) or '-'})"
        )
        if pre["refusal"]:
            raise click.ClickException(f"refusing: {pre['refusal']}")
        click.echo(
            f"  chunks to un-hide: {len(pre['would_unhide'])}   figure chunks made claimable:"
            f" {len(pre['would_lift'])}   extract targets: {pre['extract_targets']}"
            f"   entity pages re-projected: {pre['regen_entities']}"
        )
        if not apply_:
            click.echo("DRY RUN — nothing written. Re-run with --apply to write it.")
            return
        try:
            out = region_accept(conn, doc_id, page_start, page_end, actor, reason=reason, via="cli")
        except RegionAcceptRefused as exc:
            raise click.ClickException(f"refusing: {exc}") from exc
    click.echo(
        f"region-accepted {doc_id} pages {page_start}-{page_end}: {len(out['region_ids'])} region(s) -> degraded,"
        f" {len(out['chunks_unhidden'])} chunk(s) un-hidden, {len(out['extract_eligible_restored'])} made claimable,"
        f" {out['extract_chunks']} chunk(s) re-extract ({out['extract_path']}), {out['regen_entities']} entity pages"
        f" enqueued ({out['regen_jobs']} regen jobs). audit id = {out['audit_id']}"
    )


@ingest.command("region-unaccept")
@click.option(
    "--doc-id",
    "doc_id",
    type=click.UUID,
    required=True,
    help="Document carrying the accepted region.",
)
@click.option(
    "--pages", required=True, help="The accepted region's EXACT page bounds: 'a' or 'a-b'."
)
@click.option("--actor", required=True, help="Human actor for the audit trail (invariant 3).")
@click.option(
    "--reason", required=True, help="Durable why — an override without one is unreviewable."
)
@click.option(
    "--apply", "apply_", is_flag=True, default=False, help="Write it (default: read-only preview)."
)
def ingest_region_unaccept(
    doc_id: uuid.UUID, pages: str, actor: str, reason: str, apply_: bool
) -> None:
    """OI-642 region-unaccept: UNDO a `km ingest region-accept` — re-hold that page range (owner ruling R-130-1).

    The region-accepted doc_regions row(s) with EXACTLY these bounds go back to 'quarantined' and the range is re-hidden
    through the quarantine's own hide (an OCR_NO_TEXT / OCR_NEAR_BLANK page keeps its figure transcription searchable
    but not claimable, as before the accept); the claims minted from the range are torn down (tensions flagged for
    re-evaluation, never deleted; a human supersession pointing at one is filed for review); the accept's carrier
    entries are removed; the range's entity pages are re-projected; ONE audit row. Refuses while the document's
    pipeline is in flight (the accept's own re-extract), on a document not active/degraded, and when no region-accept
    has these exact bounds. The document's status is untouched. Undo of this act: `km ingest region-accept` again.
    """
    from km.ingest.quarantine import (
        RegionUnacceptRefused,
        region_unaccept,
        region_unaccept_preview,
    )

    try:
        page_start, page_end = _parse_page_range(pages)
    except click.BadParameter as exc:
        raise click.UsageError(str(exc)) from exc
    if not reason.strip():
        raise click.ClickException(
            "refusing: a --reason is required: an override without one is unreviewable."
        )
    engine = make_engine()
    with engine.begin() as conn:
        pre = region_unaccept_preview(conn, doc_id, page_start, page_end)
        if not pre["found"]:
            raise click.UsageError(pre["refusal"])
        click.echo(
            f"doc {doc_id}  {pre['filename']}  status={pre['status']}  pages={page_start}-{page_end}"
        )
        click.echo(
            f"  regions: {len(pre['region_ids'])} region-accepted ({', '.join(pre['codes']) or '-'})"
            f"   accepts undone: {len(pre['accept_audit_ids'])}"
        )
        if pre["refusal"]:
            raise click.ClickException(f"refusing: {pre['refusal']}")
        click.echo(
            f"  chunks to re-hide: {len(pre['would_hide'])}   figure chunks made searchable-only again:"
            f" {len(pre['would_clear'])}   chunks torn down: {pre['teardown_chunks']}"
            f" ({pre['claims']} claims)   EXTRACT_TRUNCATED rows removed: {pre['truncated_rows']}"
            f"   entity pages re-projected: {pre['regen_entities']}"
        )
        if not apply_:
            click.echo("DRY RUN — nothing written. Re-run with --apply to write it.")
            return
        try:
            out = region_unaccept(
                conn, doc_id, page_start, page_end, actor, reason=reason, via="cli"
            )
        except RegionUnacceptRefused as exc:
            raise click.ClickException(f"refusing: {exc}") from exc
    click.echo(
        f"region-unaccepted {doc_id} pages {page_start}-{page_end}: {len(out['region_ids'])} region(s) -> quarantined,"
        f" {len(out['chunks_hidden'])} chunk(s) re-hidden, {len(out['extract_eligible_cleared'])} made unclaimable,"
        f" {out['claims_deleted']} claim(s) torn down from {out['teardown_chunks']} chunk(s),"
        f" {out['regen_entities']} entity pages enqueued ({out['regen_jobs']} regen jobs),"
        f" {out['contradict_jobs']} contradict job(s). audit id = {out['audit_id']}"
    )


#: OI-333 — the closed marker set for a JSON API dump saved as a corpus document. A MediaWiki
#: ``action=query&prop=extracts`` response is an ARTICLE-SHAPED LIE: the text the reader sees is
#: inside a JSON string with its non-ASCII escaped, so canon keeps the escapes, langdetect reads
#: `und`, and the extractor quotes Cyrillic that is not in canon byte-for-byte (the whole document
#: hard-quarantines at CFR ~1.0). The markers are matched at the HEAD of the file only — a document
#: that merely mentions one in its body is not a dump.
_JSON_API_DUMP_MARKERS: tuple[str, ...] = (
    '{"batchcomplete"',
    '{"query":{"pages"',
    '{"query": {"pages"',
)

#: How much of a file the guard reads. Large enough for a BOM, leading whitespace and the opening
#: object; small enough that the check is free beside `manifest_check`'s own full-file re-hash.
_JSON_API_DUMP_PREFIX_BYTES = 4096


def _json_api_dump_paths(paths: Iterable[str]) -> list[str]:
    """Paths whose first bytes are a JSON API dump (OI-333).

    Never raises: an unreadable or vanished path yields no hit — a missing file is already
    reported by :func:`km.ingest.manifest.manifest_check` as its own problem class, and a guard
    that raised on one would take down a pre-flight it exists to inform.
    """
    hits: list[str] = []
    for p in paths:
        try:
            with open(p, "rb") as fh:
                prefix = fh.read(_JSON_API_DUMP_PREFIX_BYTES)
        except OSError:
            continue
        head = prefix.decode("utf-8", errors="replace").lstrip("﻿").lstrip()
        if any(head.startswith(m) for m in _JSON_API_DUMP_MARKERS):
            hits.append(str(p))
    return hits


def _manifest_is_staging(manifest_path: Path) -> bool:
    """Is this a STAGING manifest? Decides whether the OI-333 guard is fatal or advisory.

    The promoted manifest carries ``staging: false`` explicitly, so only a hand-built or older
    file can lack the key — and a manifest that does not say what it is gets the fail-safe
    reading: STRICT. Same for one whose header cannot be parsed (`manifest_check` will raise on
    it a moment later anyway; this must not be the thing that decides it is harmless).
    """
    try:
        data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    if not isinstance(data, dict) or "staging" not in data:
        return True
    return bool(data.get("staging"))


@ingest.command("timeline")
@click.argument("doc")
@click.option("--json", "as_json", is_flag=True, help="Emit the raw timeline JSON.")
@click.option(
    "--requests",
    "with_requests",
    is_flag=True,
    help="Drill into the HOST-LOCAL gateway-ledger JSONL for per-request detail.",
)
def ingest_timeline(doc: str, as_json: bool, with_requests: bool) -> None:
    """What happened to this document: stages, model spend, verdicts, artefacts (OI-392).

    DOC is a doc_id, a sha256, or a filename. Read-only, doc-scoped and bounded (OI-201):
    index-backed on jobs/job_llm_usage (migration 0046), LIMIT-bounded elsewhere, with a
    statement_timeout, and never touching an embedding column.

    ``--requests`` bounds its ledger read to the document's own job window ±1 day. ⚠ A document
    whose jobs carry NO timestamps at all (never claimed, so `started_at` is NULL) has no window to
    bound with and falls back to reading the WHOLE tree — slow on a campaign-scale ledger, and
    stated here rather than discovered.

    Three things this command will NOT do: render an unqualified count when any row is flagged
    incomplete; imply the audit band is complete (it is the newest N rows of km.audit_log, which
    has no doc_id index); or present the --requests drill-down as a count — that ledger is
    per-process, host-local, and a LOWER BOUND on any drain shorter than its flush window.
    """
    import json as _json

    from sqlalchemy import text as _text

    from km.common import timeline as _tl
    from km.common.db import get_engine

    with get_engine().connect() as conn:
        conn.execute(_text("SET LOCAL statement_timeout = '30s'"))
        doc_id = _resolve_doc(conn, doc)
        try:
            tl = _tl.build_timeline(conn, doc_id)
        except LookupError:
            raise click.ClickException(f"no document matches {doc!r}") from None

    if as_json:
        click.echo(_json.dumps(tl, indent=2, default=str))
        return
    click.echo(_tl.render_timeline(tl))
    if with_requests:
        _echo_timeline_requests(doc_id, tl)


def _resolve_doc(conn, doc: str) -> str:
    """doc_id | sha256 | filename -> doc_id. One bounded lookup each, most specific first."""
    from sqlalchemy import text as _text

    try:
        uuid.UUID(doc)
        return doc
    except ValueError:
        pass
    row = conn.execute(
        _text("SELECT doc_id FROM km.documents WHERE sha256 = :v LIMIT 2"), {"v": doc}
    ).all()
    if not row:
        row = conn.execute(
            _text("SELECT doc_id FROM km.documents WHERE filename = :v LIMIT 2"), {"v": doc}
        ).all()
    if not row:
        raise click.ClickException(f"no document matches {doc!r}")
    if len(row) > 1:
        raise click.ClickException(f"{doc!r} matches more than one document — pass the doc_id")
    return str(row[0][0])


def _echo_timeline_requests(doc_id: str, tl: dict) -> None:
    """Per-request detail from the gateway ledger, with its provenance stated every time.

    BOUNDED to the document's own job window. `gateway_ledger.read()` walks every JSONL file
    under the root, and a campaign tree is ~460 B/record — the E-final tree is 173 MB — so an
    unbounded read parses the whole thing to print at most 50 lines. The day directories are the
    ledger's own coarse index, and a document's jobs name the days it could possibly appear in.
    """
    import datetime as _dt

    from km.common import gateway_ledger

    stamps = [
        j[k]
        for j in tl.get("jobs", [])
        for k in ("started_at", "finished_at")
        if j.get(k) is not None
    ]
    since = until = None
    if stamps:
        # ±1 day: the ledger bins by the WRITER's local day and a job can straddle midnight.
        since = (min(stamps).date() - _dt.timedelta(days=1)).isoformat()
        until = (max(stamps).date() + _dt.timedelta(days=1)).isoformat()

    root = gateway_ledger.ledger_dir()
    click.echo(f"  Per-request detail — {root}")
    click.echo(
        "  ⚠ HOST-LOCAL and per-process; not backed up; a LOWER BOUND on any drain shorter than"
        " the flush window (OI-322)."
    )
    if since:
        click.echo(f"  window {since} .. {until} (the document's own job window, ±1 day)")
    if not root.exists():
        click.echo("    (no ledger tree on this host)")
        click.echo("")
        return
    n = 0
    for rec in gateway_ledger.read(root, since=since, until=until):
        if str(rec.get("doc_id")) != str(doc_id):
            continue
        n += 1
        if n <= 50:
            click.echo(
                f"    {rec['ts']}  {rec.get('stage') or '-':<12s} {rec['model']:<26s}"
                f" {rec['outcome']:<9s} {rec.get('unit') or '-':<12s}"
                f" {rec.get('latency_ms', 0):>9,.0f} ms"
            )
    if n > 50:
        click.echo(f"    … {n - 50} more (showing the first 50 of {n})")
    if n == 0:
        click.echo("    (no records for this document on this host)")
    click.echo("")


@ingest.command("timeline-prune")
@click.option("--apply", "do_apply", is_flag=True, help="Actually delete. Default is a dry run.")
def ingest_timeline_prune(do_apply: bool) -> None:
    """Drop km.job_llm_usage rows past the [retention].timeline_* horizon. DRY RUN unless --apply.

    THE HORIZON COMES FROM km.toml, and there is no --keep-days flag. One rule, one source: a CLI
    flag that can silently disagree with the policy is the dry-run-vs-apply disagreement class
    this machinery exists to avoid. With `timeline_enabled = false` (the code default, and what
    km.toml ships) this REFUSES rather than guessing a horizon.

    Operator-run, not a timer: W8-3 deploys nothing, and the invocation vehicle for all three
    prunes (this, gateway_ledger, trace_retention) is one owner decision, not three lanes each
    inventing an answer.
    """
    from sqlalchemy import text as _text

    from km.common import timeline as _tl
    from km.common.db import get_engine

    policy = _tl.load_timeline_retention_policy(load_config().toml)
    if not policy.enabled:
        raise click.ClickException(
            "[retention].timeline_enabled is false — refusing to guess a horizon. "
            "Set it, and a bound, in km.toml."
        )
    if not policy.bounded:
        click.echo("  policy enabled but UNBOUNDED — nothing is removed (deliberate no-op)")
        return

    with get_engine().begin() as conn:
        conn.execute(_text("SET LOCAL statement_timeout = '60s'"))
        doomed = _tl.prune_plan(conn, policy)
        click.echo(
            f"Timeline prune — age {policy.max_age_days or '-'} d, rows {policy.max_rows or '-'},"
            f" batch {policy.batch_size}"
        )
        if not doomed:
            click.echo("  nothing past the horizon")
            return
        for job_id, attempt in doomed[:20]:
            click.echo(f"  {'removing' if do_apply else 'would remove'} job {job_id}/{attempt}")
        if len(doomed) > 20:
            click.echo(f"  … and {len(doomed) - 20} more")
        if not do_apply:
            click.echo(f"  DRY RUN — {len(doomed)} row(s) would be removed; re-run with --apply")
            return
        removed = _tl.prune(conn, policy)
        click.echo(f"  removed {removed} row(s)")


def _session_identity(engine: Any) -> tuple[str | None, str | None]:
    """(manifest sha256, km.toml sha256) for a session row — each the sha256 of the FILE'S BYTES,
    None when unreadable (recorded as null, never guessed)."""
    from km.common.config import DEFAULT_TOML, loaded_toml_dir
    from km.orchestrator import session_metrics as _sm

    raw = cfg_value(_effective_cfg(engine), "intake.manifest_path", default="")
    manifest_sha = None
    if raw:
        mp = Path(raw)
        if not mp.is_absolute():
            mp = loaded_toml_dir() / mp
        manifest_sha = _sm.file_sha256(mp)
    toml_path = Path(os.environ.get("KM_TOML") or DEFAULT_TOML)
    return manifest_sha, _sm.file_sha256(toml_path)


@ingest.command("session-open")
@click.option("--actor", required=True, help="Who opens the session (audited).")
@click.option("--reason", required=True, help="Why (audited).")
@click.option(
    "--serve-identities-json",
    default="{}",
    show_default=True,
    help="JSON object {alias: engine-reported root/served name} read by the runline (this command "
    "makes no gateway or engine read).",
)
def ingest_session_open(actor: str, reason: str, serve_identities_json: str) -> None:
    """Open an INGESTION SESSION (OI-605, R-122-20). While it is open every stage writes its
    per-document metrics into km.ingest_session_metrics inside its own stage transaction. At most one
    session is open at a time. Records the manifest's and km.toml's sha256 (file bytes) and the
    serve identities given. One `ingest_session.open` audit row."""
    from km.orchestrator import session_metrics as _sm

    try:
        identities = json.loads(serve_identities_json)
    except json.JSONDecodeError as e:
        raise click.ClickException(f"--serve-identities-json is not JSON: {e}") from e
    if not isinstance(identities, dict):
        raise click.ClickException("--serve-identities-json must be a JSON object")
    engine = make_engine()
    manifest_sha, toml_sha = _session_identity(engine)
    with engine.begin() as conn:
        try:
            sid = _sm.open_session(
                conn,
                actor=actor,
                reason=reason,
                manifest_sha256=manifest_sha,
                config_fingerprint=toml_sha,
                serve_identities=identities,
            )
        except ValueError as e:
            raise click.ClickException(str(e)) from e
    click.echo(f"ingestion session {sid} OPEN")
    click.echo(f"  manifest sha256 {manifest_sha or 'UNREADABLE (null)'}")
    click.echo(f"  km.toml sha256  {toml_sha or 'UNREADABLE (null)'}")
    click.echo(f"  serve identities {len(identities)}")


@ingest.command("session-close")
@click.option("--actor", required=True, help="Who closes the session (audited).")
def ingest_session_close(actor: str) -> None:
    """Close the open ingestion session (OI-605). One `ingest_session.close` audit row; stages stop
    writing session metrics until the next `session-open`."""
    from km.orchestrator import session_metrics as _sm

    engine = make_engine()
    with engine.begin() as conn:
        try:
            sid = _sm.close_session(conn, actor=actor)
        except ValueError as e:
            raise click.ClickException(str(e)) from e
    click.echo(f"ingestion session {sid} CLOSED")
    # OI-1226 R4 (owner R-147-122 / R-147-123): the end-of-ingest REPORT-ONLY census over this session's documents.
    # Its own read-only transaction AFTER the close committed; a failure prints one line and never fails the close.
    try:
        with engine.connect() as conn:
            row = _sm.session_row(conn, sid)
        since = row["started_at"] if row is not None else None
        for line in _collapsed_rows_census_lines(engine, since=since):
            click.echo(line)
    except Exception as exc:  # noqa: BLE001 — report-only: the close already committed
        click.echo(
            f"COLLAPSED-ROWS-CENSUS FAILED {type(exc).__name__} (run `km ingest collapsed-rows-census`)"
        )


def _collapsed_rows_census_lines(
    engine, *, since=None, as_json: bool = False, read_captures: bool = True
) -> list[str]:
    """OI-1226 R4: run the census in ONE read-only transaction (MIG.12) with a statement timeout (MIG.06)."""
    from km.ingest.collapsed_rows import collapsed_rows_enabled
    from km.ingest.collapsed_rows_census import format_census, run_census

    lever = collapsed_rows_enabled(load_config().toml)
    with engine.connect() as conn:
        with conn.begin():
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '300s'"))
            census = run_census(conn, since=since, lever=lever, read_captures=read_captures)
    if as_json:
        return [json.dumps(census.as_dict(), default=str, sort_keys=True)]
    return format_census(census)


@ingest.command("collapsed-rows-census")
@click.option(
    "--since",
    type=click.DateTime(formats=["%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"]),
    default=None,
    help="Only documents ingested at or after this time (default: every live document).",
)
@click.option("--no-captures", is_flag=True, help="Stored claims only (skip the capture files).")
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output.")
def ingest_collapsed_rows_census(since, no_captures: bool, as_json: bool) -> None:
    """OI-1226 R4 (owner R-147-122 / R-147-123): the REPORT-ONLY collapsed-rows census. READ-ONLY, no model call.

    TEXT CHECK: the deployed T-ROW detector over every live text chunk (would flag / landed search-only / still
    extract-eligible). FACT CHECK: Method B over the stored claims plus each document's capture file (pipe-table
    cells left out). Every NAMED document is examined at once and told to the owner at once (R-147-123: no automatic
    stop): TO RELOAD (still eligible, or a Method B candidate) also goes on the remove-and-reload list; NEWLY
    SEARCH-ONLY (the rule flipped a passage of it) needs the look only. --since reads documents.ingested_at, which a
    re-read in place does not move: after one, run this command without --since. lever= is km.toml on disk, not what
    the running workers hold. Counts and sha256 prefixes only."""
    for line in _collapsed_rows_census_lines(
        make_engine(), since=since, as_json=as_json, read_captures=not no_captures
    ):
        click.echo(line)


@ingest.command("session-show")
@click.option(
    "--session-id", type=int, default=None, help="Default: the open session, else the newest."
)
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output.")
def ingest_session_show(session_id: int | None, as_json: bool) -> None:
    """Show an ingestion session's totals (OI-605): SUM over the session's own per-document rows —
    constant cost in the store's size. Includes R-122-13's REPORT-ONLY count of documents over 50 %
    ungrounded. Read-only."""
    from km.orchestrator import session_metrics as _sm

    with make_engine().connect() as conn:
        with conn.begin():
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '30s'"))
            row = _sm.session_row(conn, session_id)
            if row is None:
                raise click.ClickException(
                    "no ingestion session" + (f" {session_id}" if session_id is not None else "")
                )
            sid = int(row["session_id"])
            totals = _sm.session_totals(conn, sid)
            ung = _sm.docs_over_ungrounded_share(conn, sid)
    if as_json:
        click.echo(
            json.dumps(
                {
                    "session": row,
                    "totals": [dataclasses.asdict(t) for t in totals],
                    "ungrounded_report_only": ung,
                },
                default=str,
                sort_keys=True,
            )
        )
        return
    state = "OPEN" if row["ended_at"] is None else f"closed {row['ended_at']}"
    click.echo(
        f"ingestion session {sid} — {state}; opened {row['started_at']} by {row['opened_by']}"
    )
    click.echo(f"  reason: {row['reason']}")
    click.echo(
        f"  manifest sha256 {row['manifest_sha256']}; km.toml sha256 {row['config_fingerprint']}"
    )
    if not totals:
        click.echo("  (no metric rows)")
    for t in totals:
        key = f"[{t.key}]" if t.key else ""
        click.echo(f"  {t.stage:<12s} {t.metric + key:<44s} {t.value:>12,d}  docs {t.documents:,d}")
    click.echo(
        f"  REPORT-ONLY (R-122-13): {ung['over_half_ungrounded']} of {ung['documents_with_claims']}"
        " document(s) with claims are over 50 % ungrounded"
    )


@ingest.command("manifest-check")
@click.option(
    "--manifest",
    "manifest_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Manifest path (default: [intake].manifest_path from km.toml).",
)
def ingest_manifest_check(manifest_path: Path | None) -> None:
    """Read-only pre-flight for the sha256-keyed corpus manifest (OI-66).

    Reports entry count, source_type histogram, files present/missing on disk, and the
    UNREPAIRABLE case: already-ingested documents whose live source_type diverges from
    the manifest (source_type is denormalised into claims at resolve — no re-ingest
    path). Exits non-zero on a missing file, an invalid source_type value, or a
    divergent already-ingested document, so it can gate a corpus ingest. This is the
    pre-flight that makes intake's fail-loud-on-unreadable-manifest policy safe.
    """
    from km.ingest.manifest import manifest_check

    engine = make_engine()
    if manifest_path is None:
        raw = cfg_value(_effective_cfg(engine), "intake.manifest_path", default="")
        if not raw:
            raise click.ClickException(
                "no manifest configured ([intake].manifest_path is empty) and no --manifest given."
            )
        mp = Path(raw)
        if not mp.is_absolute():
            from km.common.config import loaded_toml_dir

            mp = loaded_toml_dir() / mp
    else:
        mp = manifest_path
    if not mp.exists():
        raise click.ClickException(f"manifest not found: {mp}")

    from km.common.config import ConfigError

    try:
        with engine.connect() as conn:
            report = manifest_check(conn, mp)
    except ConfigError as e:
        # Duplicate sha / invalid source_type / unparseable file — exactly what would
        # abort ingest_file mid-run. Non-zero exit, clean message.
        raise click.ClickException(str(e)) from e

    click.echo(f"manifest: {mp}")
    click.echo(f"entries: {report['entry_count']}")
    click.echo("source_type histogram:")
    for st, n in sorted(report["by_source_type"].items()):
        click.echo(f"  {st:12s} {n}")
    click.echo(f"present on disk: {len(report['present'])}")
    problems = 0
    if report["missing"]:
        problems += len(report["missing"])
        click.echo(f"MISSING on disk: {len(report['missing'])}")
        for p in report["missing"][:20]:
            click.echo(f"  - {p}")
    if report["sha_mismatch"]:
        problems += len(report["sha_mismatch"])
        click.echo(
            f"SHA MISMATCH (file on disk differs from manifest — the manifest would "
            f"classify the wrong bytes): {len(report['sha_mismatch'])}"
        )
        for d in report["sha_mismatch"][:20]:
            click.echo(f"  - {d['path']} manifest={d['manifest'][:12]} actual={d['actual'][:12]}")
    if report["divergent_ingested"]:
        problems += len(report["divergent_ingested"])
        click.echo(
            f"DIVERGENT already-ingested (UNREPAIRABLE without re-extraction): "
            f"{len(report['divergent_ingested'])}"
        )
        for d in report["divergent_ingested"]:
            click.echo(f"  - {d['sha256'][:12]} live={d['live']} manifest={d['manifest']}")
    # OI-333: a row whose BYTES are a JSON API dump. Strict on a staging manifest (which is what
    # promotion reads, so a dump cannot reach the promoted file unnoticed); WARN-only on the
    # promoted manifest, whose two known rows are swapped at W8-5 promotion — merging this guard
    # must not turn the live pre-flight red for a fix that is already scheduled.
    warnings = 0
    dumps = sorted(_json_api_dump_paths(report["present"]))
    if dumps:
        strict = _manifest_is_staging(mp)
        head = "JSON API DUMP" if strict else "WARN: JSON API DUMP"
        click.echo(
            f"{head} (the file's bytes are an API response, not a document — canon would keep the"
            f" \\u escapes and the extractor would quote text absent from canon): {len(dumps)}"
        )
        for p in dumps[:20]:
            click.echo(f"  - {p}")
        if strict:
            problems += len(dumps)
        else:
            warnings += len(dumps)
            click.echo(
                "  not counted as a problem on a promoted manifest (staging=false):"
                " re-materialised rows are staged and swap in at promotion."
            )
    if problems:
        raise click.ClickException(f"{problems} manifest problem(s) — see above")
    if warnings:
        # A closing "manifest clean" under a WARN block on the same screen is a contradiction a
        # human pre-flight will read (OI-333 hand-off 4). Say what was warned.
        click.echo(
            f"OK with {warnings} warning(s): all present, all source_types valid, no divergence"
        )
    else:
        click.echo("OK: manifest clean (all present, all source_types valid, no divergence)")


@cli.group()
def dispatch() -> None:
    """Part A admission-plane operator surface (OI-102)."""


@dispatch.command("status")
def dispatch_status() -> None:
    """Print the same Dispatch rows `km status` renders, standalone (no DB required).

    Config-only + one network probe — dark (`KM_DISPATCH_URL` unset) prints the neutral
    not-configured line and exits 0; a down/mismatched dispatcher still exits 0 here (this is
    a read-only report, not a gate — `km status`'s exit code is the gate)."""
    cfg = load_config()
    _, lines = _dispatch_section(cfg)
    for line in lines:
        click.echo(line)


@cli.group()
def claims() -> None:
    """Claim-store maintenance (OI-147 interval value shape)."""


def _oi147_apply_gate(do_apply: bool) -> None:
    """``--apply`` needs BOTH the flag and the km.toml gate.

    The owner authorized the apply leg on 2026-08-25 (session 54), overriding the design's
    dry-run-only default. "Authorized" means the flag MAY be exercised, not that dry-run
    disappears: two independent gates stay, so neither a stray flag in a script nor a config
    edit alone can mass-write ``km.claims``. Precedent: the adjudication plane's standing
    stage is installed-disabled and enabling it is the owner's act (D-IMPL-200 ruling 4).
    """
    if not do_apply:
        return
    toml = load_config().toml
    if not bool(toml.get("claims", {}).get("interval_value_norm_enabled", False)):
        raise click.ClickException(
            "--apply refused: [claims] interval_value_norm_enabled is false in km.toml. "
            "The apply leg is owner-authorized but deliberately double-gated — set the flag "
            "and re-run, or drop --apply for the dry run."
        )


def _oi147_flag_order_warning(do_apply: bool) -> None:
    """⚠ FLAG-ORDERING HAZARD — loud, on the apply path.

    The sweep decides "does this pair still conflict?" with the interval branch forced ON. The
    LIVE contradiction engine reads ``[contradiction] interval_compare_enabled``. Dismissing
    tensions while that flag is still false leaves the store in a state the running engine
    disagrees with: the poles still score as a conflict, so ``contradict`` will re-mint the
    class on its next pass over those (entity, attribute) pairs, and the dismissals read as
    unexplained.

    **Intended order: flip ``[contradiction] interval_compare_enabled`` first (after the T6
    offline effect review), THEN run the sweep's apply leg.** Until then, dry-run only.
    """
    if not do_apply:
        return
    if bool(load_config().toml.get("contradiction", {}).get("interval_compare_enabled", False)):
        return
    click.echo(
        "⚠ [contradiction] interval_compare_enabled is FALSE. The sweep scores pairs with the\n"
        "  interval branch ON, but the LIVE engine does not — dismissals made now are ones the\n"
        "  running contradict stage still scores as conflicts, and it will re-mint the class.\n"
        "  Intended order: flip interval_compare_enabled first (after the T6 effect review),\n"
        "  THEN apply. Proceeding because --apply was given explicitly.",
        err=True,
    )


def _write_artifacts(
    payload: dict, revert: list[str], *, as_json: Path | None, revert_out: Path | None, title: str
) -> None:
    if as_json:
        as_json.parent.mkdir(parents=True, exist_ok=True)
        as_json.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
        )
        click.echo(f"wrote census        : {as_json}")
    if revert_out and revert:
        revert_out.parent.mkdir(parents=True, exist_ok=True)
        revert_out.write_text(
            f"-- {title}. Idempotent; restores every touched row verbatim.\nBEGIN;\n"
            + "\n".join(revert)
            + "\nCOMMIT;\n",
            encoding="utf-8",
        )
        click.echo(f"wrote revert ledger : {revert_out} ({len(revert)} statements)")


@claims.command("renormalize-intervals")
@click.option("--apply", "do_apply", is_flag=True, help="WRITE. Without it this is a dry run.")
@click.option("--batch", type=int, default=2000, show_default=True, help="rows per transaction")
@click.option("--max-rows", type=int, default=0, help="stop after N rows (0 = all)")
@click.option("--json", "as_json", type=click.Path(path_type=Path), default=None)
@click.option("--revert-out", type=click.Path(path_type=Path), default=None)
@click.option("--statement-timeout", default="120s", show_default=True)
@click.option("--work-mem", default="16MB", show_default=True)
def claims_renormalize_intervals(
    do_apply: bool,
    batch: int,
    max_rows: int,
    as_json: Path | None,
    revert_out: Path | None,
    statement_timeout: str,
    work_mem: str,
) -> None:
    """OI-147 T4: rewrite range-valued quantity claims into the interval ``value_norm`` shape.

    Model-free and deterministic, off ``value_raw``. All six ``km.claims.bounds`` refusals are
    inherited verbatim and an abstention leaves the claim EXACTLY as it is today. The forced
    scalar ``mag``/``si`` becomes the BOUND (greatest absolute endpoint, ties to ``hi``), never
    the span width — which is the non-determinism OI-147 exists to remove.
    """
    from km.claims.renorm import renormalize_intervals

    _oi147_apply_gate(do_apply)
    rep = renormalize_intervals(
        get_engine(),
        apply=do_apply,
        batch=batch,
        max_rows=max_rows,
        statement_timeout=statement_timeout,
        work_mem=work_mem,
    )
    click.echo(f"mode                : {rep.mode}")
    click.echo(f"quantity claims seen: {rep.examined}")
    for action, n in sorted(rep.by_action.items(), key=lambda kv: -kv[1]):
        pct = 100.0 * n / rep.examined if rep.examined else 0.0
        click.echo(f"  {action:10s} {n:8d}  ({pct:5.1f}%)")
    click.echo("\nby reason:")
    for reason, n in sorted(rep.by_reason.items(), key=lambda kv: -kv[1]):
        click.echo(f"  {n:8d}  {reason}")
    click.echo("\nexamples of the UPDATE class:")
    for e in rep.examples:
        click.echo(f"  {e['claim_id'][:12]}  {e['value_raw']!r}  {e['old']} -> {e['new']}")
    if do_apply:
        click.echo(f"\nrows written        : {rep.written}")
    _write_artifacts(
        rep.as_dict(),
        rep.revert,
        as_json=as_json,
        revert_out=revert_out,
        title="OI-147 interval renormalization revert ledger",
    )


@claims.command("sweep-interval-tensions")
@click.option("--apply", "do_apply", is_flag=True, help="WRITE. Without it this is a dry run.")
@click.option("--batch", type=int, default=500, show_default=True)
@click.option("--max-rows", type=int, default=0, help="stop after N tensions (0 = all)")
@click.option("--json", "as_json", type=click.Path(path_type=Path), default=None)
@click.option("--revert-out", type=click.Path(path_type=Path), default=None)
@click.option("--statement-timeout", default="120s", show_default=True)
@click.option("--work-mem", default="16MB", show_default=True)
def claims_sweep_interval_tensions(
    do_apply: bool,
    batch: int,
    max_rows: int,
    as_json: Path | None,
    revert_out: Path | None,
    statement_timeout: str,
    work_mem: str,
) -> None:
    """OI-147 T5: machine-dismiss the tensions the interval renormalization made spurious.

    NEVER deletes a tension (M30), never writes ``claims.superseded_by`` (invariant 3), never
    advances ``status``. **HALTS the whole sweep** — writing nothing, exit code 3 in BOTH
    dry-run and --apply — if ANY candidate carries user visibility, an existing dismissal, an
    adjudicated status, or ANY non-``system:%`` audit-actor touch; the matches are listed for
    the owner instead.

    \b
    ⚠ FLAG ORDER: this scores pairs with the interval compare branch forced ON, but the LIVE
    engine reads [contradiction] interval_compare_enabled. Applying while that flag is still
    false dismisses tensions contradict still scores as conflicts — it will re-mint them.
    Intended order: renormalize -> T6 effect review -> owner flips interval_compare_enabled
    -> sweep --apply. Until then, dry-run only. (--apply warns rather than refusing.)
    """
    from km.claims.renorm import SweepHalted, sweep_interval_tensions

    _oi147_apply_gate(do_apply)
    _oi147_flag_order_warning(do_apply)
    try:
        rep = sweep_interval_tensions(
            get_engine(),
            apply=do_apply,
            batch=batch,
            max_rows=max_rows,
            statement_timeout=statement_timeout,
            work_mem=work_mem,
        )
    except SweepHalted as exc:
        # ONE halt, ONE exit code. The gate fires identically in dry-run and under --apply, so
        # surfacing it as a generic ClickException (exit 1, indistinguishable from a bad
        # argument) in one mode and exit 3 in the other is a distinction an operator will
        # eventually misread. The exception carries its report so the block below is the same.
        rep = exc.report
        if rep is None:  # pragma: no cover - sweep_interval_tensions always attaches one
            raise click.ClickException(str(exc)) from exc

    click.echo(f"mode                : {rep.mode}")
    click.echo(f"tensions examined   : {rep.examined}")
    click.echo(f"range-bearing       : {rep.candidates}")
    if rep.halted:
        click.echo(f"\n[HALT] {len(rep.halt_matches)} candidate(s) are human-adjudicated or")
        click.echo("       user-visible. NOTHING was written. Take this list to the owner:")
        for h in rep.halt_matches:
            click.echo(f"  {h['tension_id']}  ttype={h['ttype']} status={h['status']}")
        _write_artifacts(rep.as_dict(), [], as_json=as_json, revert_out=None, title="(halted)")
        raise SystemExit(3)
    click.echo(f"still conflicting   : {rep.still_conflicting}")
    click.echo(f"dismissible         : {len(rep.dismissible)}")
    for d in rep.dismissible[:20]:
        click.echo(f"  {d['tension_id']}  impact={d['impact']:.2f} verdict={d['verdict_after']}")
    if do_apply:
        click.echo(f"\ntensions dismissed  : {rep.written}")
    _write_artifacts(
        rep.as_dict(),
        rep.revert,
        as_json=as_json,
        revert_out=revert_out,
        title="OI-147 tension-sweep revert ledger",
    )


@claims.command("sweep-scope-explosion")
@click.option("--apply", "do_apply", is_flag=True, help="WRITE. Without it this is a dry run.")
@click.option("--batch", type=int, default=500, show_default=True)
@click.option("--max-rows", type=int, default=0, help="stop after N tensions (0 = all)")
@click.option("--json", "as_json", type=click.Path(path_type=Path), default=None)
@click.option("--revert-out", type=click.Path(path_type=Path), default=None)
@click.option(
    "--reenqueue-plan",
    "reenqueue_plan_out",
    type=click.Path(path_type=Path),
    default=None,
    help="also write the documents a contradict re-run would touch. PLAN ONLY — enqueues nothing.",
)
@click.option("--statement-timeout", default="120s", show_default=True)
@click.option("--work-mem", default="16MB", show_default=True)
def claims_sweep_scope_explosion(
    do_apply: bool,
    batch: int,
    max_rows: int,
    as_json: Path | None,
    revert_out: Path | None,
    reenqueue_plan_out: Path | None,
    statement_timeout: str,
    work_mem: str,
) -> None:
    """OI-332: machine-dismiss the same-document `scope_mismatch` tensions.

    Keyed on the SAME predicate as the producer guard, MEMBER-level: a `scope_mismatch` tension
    whose two pole claims share one `doc_id` AND neither of whose pole CLUSTERS has a member in
    another document (a cluster sighted elsewhere is corroborated, so the fixed producer still
    mints that pair — those are reported as `cluster-corroborated` and left alone). NEVER deletes
    a tension (contract row 14), never writes `claims.superseded_by` (invariant 3), never
    advances `status`.

    \b
    **HALTS the whole sweep** — writing nothing, exit code 3 in BOTH dry-run and --apply — if
    ANY candidate carries user visibility, an existing dismissal, an adjudicated status, or ANY
    non-`system:%` audit-actor touch. That is OI-147 T5's rule and contract row 14: a human has
    adjudicated a tension in this set, so the machine stops and the matches go to the owner. It
    is NOT D-IMPL-131 (which governs machine-accept campaigns on the entity-merge plane).

    \b
    ⚠ FLAG ORDER: dismissing these rows while [contradiction]
    same_document_scope_mismatch_suppression is FALSE leaves the store in a state the running
    engine disagrees with. Intended order: deploy the fixed producer (flag true + the full
    worker restart), THEN apply.
    """
    from km.claims.scope_sweep import ScopeSweepHalted, reenqueue_plan, sweep_scope_explosion

    if do_apply and not bool(
        load_config()
        .toml.get("contradiction", {})
        .get("same_document_scope_mismatch_suppression", True)
    ):
        click.echo(
            "⚠ [contradiction] same_document_scope_mismatch_suppression is FALSE. The running\n"
            "  engine still mints exactly the rows this sweep is about to dismiss. The rows\n"
            "  dismissed here will NOT reappear (the upsert's ON CONFLICT never clears\n"
            "  dismissed_spurious) — what the engine will keep doing is minting NEW pairs of\n"
            "  the same shape, so the class regrows and the dismissals read as unexplained.\n"
            "  Intended order: deploy the fixed producer first, THEN apply. Proceeding because\n"
            "  --apply was given explicitly.",
            err=True,
        )
    try:
        rep = sweep_scope_explosion(
            get_engine(),
            apply=do_apply,
            batch=batch,
            max_rows=max_rows,
            statement_timeout=statement_timeout,
            work_mem=work_mem,
        )
    except ScopeSweepHalted as exc:
        # ONE halt, ONE exit code — the gate fires identically in dry-run and under --apply
        # (the OI-147 lesson). The exception carries its report so the block below is the same.
        rep = exc.report
        if rep is None:  # pragma: no cover - sweep_scope_explosion always attaches one
            raise click.ClickException(str(exc)) from exc

    click.echo(f"mode                : {rep.mode}")
    click.echo(f"scope_mismatch seen : {rep.examined}")
    click.echo(f"same-document       : {rep.candidates}")
    click.echo(f"cross-document (kept): {rep.cross_document}")
    click.echo(f"cluster-corroborated (kept): {rep.cluster_corroborated_elsewhere}")
    if rep.unresolvable_poles:
        click.echo(f"poles unresolvable  : {rep.unresolvable_poles}  (left untouched)")
    if rep.halted:
        click.echo(f"\n[HALT] {len(rep.halt_matches)} candidate(s) are human-adjudicated or")
        click.echo("       user-visible. NOTHING was written. Take this list to the owner:")
        for h in rep.halt_matches[:50]:
            click.echo(f"  {h['tension_id']}  ttype={h['ttype']} status={h['status']}")
        if len(rep.halt_matches) > 50:
            click.echo(f"  ... and {len(rep.halt_matches) - 50} more (see --json)")
        _write_artifacts(rep.as_dict(), [], as_json=as_json, revert_out=None, title="(halted)")
        raise SystemExit(3)
    click.echo(f"dismissible         : {len(rep.dismissible)}")
    for d in rep.dismissible[:20]:
        click.echo(f"  {d['tension_id']}  impact={d['impact']:.2f} doc={d['doc_id']}")
    if do_apply:
        click.echo(f"\ntensions dismissed  : {rep.written}")
    if reenqueue_plan_out is not None:
        plan = reenqueue_plan(rep)
        reenqueue_plan_out.parent.mkdir(parents=True, exist_ok=True)
        reenqueue_plan_out.write_text(
            json.dumps(
                {
                    "note": (
                        "OI-332 re-enqueue PLAN. Nothing was enqueued. Re-running contradict on "
                        "these documents under the fixed producer is additive (dedupe keys are "
                        "stable) and is the OWNER's act."
                    ),
                    "documents": plan,
                },
                ensure_ascii=False,
                indent=2,
                default=str,
            )
            + "\n",
            encoding="utf-8",
        )
        click.echo(f"wrote re-enqueue plan: {reenqueue_plan_out} ({len(plan)} document(s))")
    _write_artifacts(
        rep.as_dict(),
        rep.revert,
        as_json=as_json,
        revert_out=revert_out,
        title="OI-332 scope-explosion sweep revert ledger",
    )


@claims.command("recover-figure-text")
@click.option("--apply", "do_apply", is_flag=True, help="WRITE. Without it this is a dry run.")
@click.option("--actor", default="owner", show_default=True, help="audit actor")
@click.option("--reason", "why", default="", help="why (recorded on every audit row)")
@click.option("--statement-timeout", default="120s", show_default=True)
def claims_recover_figure_text(
    do_apply: bool, actor: str, why: str, statement_timeout: str
) -> None:
    """CL-2 (R-126-8 option A): clear the 'figure_text' advisory reason — the lever-OFF half.

    While ``[claims].figure_text_advisory`` is on (absent = on), figure-transcription claims of
    claim-eligible documents are minted advisory with reason 'figure_text'. Switching the lever
    off (an owner act: km.toml + the full worker restart) stops NEW mints; THIS act clears the
    reason from EXISTING claims: array_remove + advisory recompute (the advisory sweep's shape),
    needs_reeval on the tensions of every claim that turns canonical (never a delete), contradict
    requeued for their entities, ONE ``claim.figure_text_recover`` audit row per document.

    \b
    Dry run (default): counts only, READ ONLY, in either lever state.
    --apply: REFUSED (exit 1, nothing written) while the lever is still on.
    A cell LIGHTING never clears 'figure_text' (the advisory sweep removes only 'stratum_gate').
    """
    from km.claims import figure_text as ft

    cfg = load_config().toml
    if do_apply and ft.advisory_enabled(cfg):
        raise click.ClickException(
            f"--apply refused: {ft.CONFIG_KEY} is true (absent reads true). Set it false in "
            "km.toml (owner act, full worker restart), then re-run; drop --apply for the dry run."
        )
    if do_apply and not why.strip():
        raise click.ClickException("--apply needs --reason (it is recorded on every audit row)")
    rep = ft.recover_figure_text(
        get_engine(),
        apply=do_apply,
        actor=actor,
        reason=why,
        cfg=cfg,
        statement_timeout=statement_timeout,
    )
    click.echo(f"mode                : {rep.mode}")
    click.echo(f"lever {ft.CONFIG_KEY}: {'ON' if rep.lever_on else 'OFF'}")
    click.echo(f"documents           : {rep.plan.documents}")
    click.echo(f"claims carrying it  : {rep.plan.carrying}")
    click.echo(f"would flip canonical: {rep.plan.would_flip}")
    if rep.mode == "dry-run":
        if rep.lever_on:
            click.echo("(lever ON: --apply would be REFUSED until the owner switches it off)")
        return
    click.echo(f"applied documents   : {rep.applied_documents}")
    click.echo(f"claims touched      : {rep.touched}")
    click.echo(f"claims now canonical: {rep.flipped}")
    click.echo(f"tensions needs_reeval: {rep.tensions_reeval}")
    click.echo(f"contradict jobs     : {rep.contradict_jobs}")


@claims.command("apply-ocr-confidence")
@click.option(
    "--apply", "do_apply", is_flag=True, help="WRITE the reason. Refused unless the lever is on."
)
@click.option(
    "--revert",
    "do_revert",
    is_flag=True,
    help="REMOVE the reason. Refused unless the lever is off.",
)
@click.option("--actor", default="owner", show_default=True, help="audit actor")
@click.option("--reason", "why", default="", help="why (recorded on every audit row)")
@click.option("--statement-timeout", default="120s", show_default=True)
@click.option(
    "--json-out",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="write the census (totals, by language, per-document claim ids; no corpus text) here",
)
def claims_apply_ocr_confidence(
    do_apply: bool,
    do_revert: bool,
    actor: str,
    why: str,
    statement_timeout: str,
    json_out: Path | None,
) -> None:
    """OCRCONF (R-130-18): stamp 'ocr_confidence' on EXISTING claims of low-confidence dots-route OCR pages.

    While ``[claims].ocr_confidence_advisory`` is on (absent = OFF), claims minted from a dots-route OCR page whose
    ``ocr_conf`` is below ``[claims].ocr_confidence_advisory_threshold`` (0.90) start advisory with reason
    'ocr_confidence'. THIS act brings existing claims to the same posture: array_append + advisory = true (the
    advisory sweep's failing shape), needs_reeval on the tensions of every claim that turns advisory (never a delete),
    contradict requeued for their entities, ONE ``claim.ocr_confidence_apply`` audit row per document carrying the
    stamped claim ids.

    \b
    Dry run (default): the census of exactly which claims would move, READ ONLY, in either lever state.
    --apply: REFUSED (exit 1, nothing written) while the lever is off.
    --revert: removes the reason everywhere (the figure-text recover shape); REFUSED while the lever is on.
    """
    from km.claims import ocr_confidence as oc

    if do_apply and do_revert:
        raise click.ClickException("--apply and --revert are exclusive")
    mode = "apply" if do_apply else "revert" if do_revert else "dry-run"
    cfg = load_config().toml
    lever_on, thr = oc.settings(cfg)
    if mode == "apply" and not lever_on:
        raise click.ClickException(
            f"--apply refused: {oc.CONFIG_KEY} is false (absent reads false). Set it true in km.toml (owner act, "
            "full worker restart), then re-run; drop --apply for the dry run."
        )
    if mode == "revert" and lever_on:
        raise click.ClickException(
            f"--revert refused: {oc.CONFIG_KEY} is true. Set it false in km.toml (owner act, full worker restart) first."
        )
    if mode != "dry-run" and not why.strip():
        raise click.ClickException(f"--{mode} needs --reason (it is recorded on every audit row)")
    rep = oc.run_act(
        get_engine(),
        mode=mode,
        actor=actor,
        reason=why,
        cfg=cfg,
        statement_timeout=statement_timeout,
    )
    tot = rep.plan.totals()
    click.echo(f"mode                 : {rep.mode}")
    click.echo(
        f"lever {oc.CONFIG_KEY}: {'ON' if rep.lever_on else 'OFF'}  threshold {thr}  route {oc.SCOPE_ROUTE}"
    )
    if mode != "revert":
        click.echo(
            f"documents scanned    : {rep.plan.documents_scanned} (with OCR pages {rep.plan.documents_with_ocr})"
        )
        click.echo(f"dots pages / low     : {rep.plan.scope_pages} / {rep.plan.low_pages}")
        click.echo(f"no-confidence pages  : {rep.plan.conf_unreadable_pages}")
        click.echo(f"claims to stamp      : {tot['claims_to_stamp']}")
        click.echo(
            f"  newly advisory     : {tot['newly_advisory']} (live {tot['newly_advisory_live']})"
        )
        click.echo(f"  already advisory   : {tot['already_advisory']}")
        click.echo(f"already carrying     : {tot['already_carrying']}")
        click.echo(f"figure-text exempt   : {tot['exempt_figure_text']}")
        click.echo(f"unmapped spans       : {tot['unmapped']}")
        for lg, c in tot["by_language"].items():
            click.echo(f"  lang {lg:<8}: " + ", ".join(f"{k}={v}" for k, v in sorted(c.items())))
    else:
        click.echo(f"documents carrying   : {len(rep.revert_plan)}")
        click.echo(f"claims carrying      : {sum(int(r['carrying']) for r in rep.revert_plan)}")
        click.echo(f"would turn canonical : {sum(int(r['would_flip']) for r in rep.revert_plan)}")
    if json_out is not None:
        json_out.write_text(
            json.dumps(oc.census_json(rep), indent=1, sort_keys=True), encoding="utf-8"
        )
        click.echo(f"census written       : {json_out}")
    if rep.mode == "dry-run":
        if not rep.lever_on:
            click.echo("(lever OFF: --apply would be REFUSED until the owner switches it on)")
        return
    click.echo(f"applied documents    : {rep.applied_documents}")
    click.echo(f"claims touched       : {rep.touched}")
    click.echo(f"advisory flips       : {rep.flipped}")
    click.echo(f"tensions needs_reeval: {rep.tensions_reeval}")
    click.echo(f"contradict jobs      : {rep.contradict_jobs}")


@claims.command("revert-judge-rescues")
@click.option(
    "--advisory",
    "mode",
    flag_value="advisory",
    help="stamp advisory reason 'judge_revert' on every rescued claim (reversible, never a delete)",
)
@click.option(
    "--remove",
    "mode",
    flag_value="remove",
    help="tear the rescued claims down (tensions flagged needs_reeval, never deleted)",
)
@click.option(
    "--apply", "do_apply", is_flag=True, help="WRITE. Without it this is a dry run (READ ONLY)."
)
@click.option("--actor", default="owner", show_default=True, help="audit actor")
@click.option("--reason", "why", default="", help="why (recorded on every revert-ledger row)")
@click.option("--doc-id", default=None, help="limit to one document")
@click.option("--statement-timeout", default="120s", show_default=True)
def claims_revert_judge_rescues(
    mode: str | None,
    do_apply: bool,
    actor: str,
    why: str,
    doc_id: str | None,
    statement_timeout: str,
) -> None:
    """R-131-18: revert the OI-603 residual judge's RESCUES (claims tagged support.judge.acted).

    \b
    Dry run (default; READ ONLY): the rescued claims by document and what the mode would do.
    --advisory --apply: stamp 'judge_revert' (advisory = true); tensions of every claim turning advisory flagged
        needs_reeval, contradict requeued. Idempotent.
    --remove --apply: tear the rescued claims down (claim-scope re-extract teardown: needs_reeval, orphan supersession
        review items, cluster recompute, page regen, contradict requeue); a document whose jobs are queued/running is
        REFUSED (exit 3 after the rest). Idempotent. NOT terminal against a resolve re-run from the staged payload (the
        chunk's chunk_extractions row stays): disable the judge first, then revert, then RE-EXTRACT (never re-resolve).
    --apply is REFUSED while [extraction].support_judge = 'accept' (disable the judge first — owner act) and without
    --reason. One 'claim.judge_rescue_revert' audit row per document = the revert ledger. Never a tension delete.
    """
    from km.claims import judge_rescue as jr

    if mode is None:
        raise click.ClickException(
            "choose --advisory or --remove (the dry run reports for the mode chosen)"
        )
    if doc_id is not None:
        try:
            uuid.UUID(doc_id)
        except ValueError as exc:
            raise click.ClickException(f"--doc-id {doc_id!r} is not a uuid") from exc
    ext = load_config().toml.get("extraction") or {}
    judge_mode = str(ext.get("support_judge", "off")) if isinstance(ext, dict) else "off"
    try:
        rep = jr.run_act(
            get_engine(),
            mode=mode,
            apply=do_apply,
            actor=actor,
            reason=why,
            judge_mode=judge_mode,
            doc_id=doc_id,
            statement_timeout=statement_timeout,
        )
    except jr.JudgeRevertRefused as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"mode                 : {mode} ({'APPLY' if do_apply else 'dry-run'})")
    click.echo(f"support_judge        : {judge_mode}")
    click.echo(f"documents with rescues: {len(rep.by_doc)}")
    click.echo(f"rescued claims       : {rep.rescued}")
    in_flight = [d.doc_id for d in rep.by_doc if d.jobs_in_flight]
    if mode == "advisory":
        click.echo(f"  would stamp        : {sum(len(d.to_stamp) for d in rep.by_doc)} (already stamped "
                   f"{rep.rescued - sum(len(d.to_stamp) for d in rep.by_doc)})")  # fmt: skip
    else:
        click.echo(f"  documents in flight: {len(in_flight)} (--remove refuses them)")
    if not do_apply:
        return
    click.echo(f"applied documents    : {rep.documents_applied}")
    click.echo(
        f"claims stamped       : {rep.claims_stamped} (turned advisory {rep.claims_flipped})"
    )
    click.echo(f"claims removed       : {rep.claims_removed}")
    click.echo(f"pointers orphaned    : {rep.pointers_orphaned}")
    click.echo(f"tensions needs_reeval: {rep.tensions_reeval}")
    click.echo(f"contradict jobs      : {rep.contradict_jobs}")
    if rep.refused_documents:
        click.echo(f"REFUSED documents    : {len(rep.refused_documents)} (pipeline in flight): "
                   + ", ".join(rep.refused_documents[:10]))  # fmt: skip
        sys.exit(3)


def _dispatcher_answers(cfg: Config) -> bool:
    """km-dispatch answers a healthy ``/status`` whose phase is ours — :func:`_require_dispatcher`'s
    probe as a predicate (codelabel CL-4's relabel act refuses ``--apply`` without it). A status
    read, never a model call."""
    from km.dispatch.client import control_root
    from km.dispatch.status import fetch_status

    if not cfg.dispatch_url:
        return False
    snap = fetch_status(control_root(cfg.dispatch_url))
    return bool(snap) and snap.get("phase") == system_phase(cfg)


@claims.command("relabel-languages")
@click.option("--apply", "do_apply", is_flag=True, help="WRITE. Without it this is a dry run.")
@click.option("--actor", default="owner", show_default=True, help="audit actor")
@click.option("--reason", "why", default="", help="why (recorded on every audit row)")
@click.option(
    "--expect-db",
    default=None,
    help="the database current_database() must be (REQUIRED with --apply; checked when given)",
)
@click.option(
    "--ledger",
    "ledger_path",
    type=click.Path(path_type=Path, dir_okay=False),
    default=None,
    help="the REVERT ledger to write (REQUIRED with --apply; must not exist; corpus text — put it "
    "under a run root's local-only/)",
)
@click.option("--doc", "doc_ids", multiple=True, help="restrict the population (repeatable)")
@click.option(
    "--limit",
    type=int,
    default=None,
    help="plan at most N documents — the FIRST N by doc_id (a prefix, not a sample; rehearsal only)",
)
@click.option("--no-code-attr", is_flag=True, help="skip the code-attribute backfill (B3)")
@click.option(
    "--watch-entities",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    default=None,
    help="a file of entity ids (one per line) to intersect with the re-minted claims",
)
@click.option(
    "--pack-root",
    "pack_roots",
    multiple=True,
    type=click.Path(path_type=Path),
    help="count claim-id-keyed files under this root naming a re-minted claim (repeatable)",
)
@click.option(
    "--derived-dir",
    type=click.Path(path_type=Path, file_okay=False),
    default=None,
    help="canon root (default: [paths].derived)",
)
@click.option(
    "--json",
    "json_out",
    type=click.Path(path_type=Path, dir_okay=False),
    default=None,
    help="write the report (counts and ids only) here",
)
@click.option(
    "--revert",
    "revert_ledger",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    default=None,
    help="UNDO the labels of a previous run from its ledger (dry-run unless --apply)",
)
@click.option("--statement-timeout", default="60s", show_default=True)
def claims_relabel_languages(
    do_apply: bool,
    actor: str,
    why: str,
    expect_db: str | None,
    ledger_path: Path | None,
    doc_ids: tuple[str, ...],
    limit: int | None,
    no_code_attr: bool,
    watch_entities: Path | None,
    pack_roots: tuple[Path, ...],
    derived_dir: Path | None,
    json_out: Path | None,
    revert_ledger: Path | None,
    statement_timeout: str,
) -> None:
    """codelabel CL-4 (R-126-12 option B): the audited RELABEL act.

    Relabels documents and chunks to what the LIVE langdetect and chunk rules produce for the SAME
    spans, in place (chunk ids kept), and re-extracts only the chunks whose label moved — one extract
    job per document, in the same transaction as the relabel. The population is computed NOW:
    documents already labelled by the live stage (meta carries paragraph_context — e.g. a re-mint)
    are excluded by construction; documents whose spans would change take a full re-run (path A).

    \b
    Dry run (default): counts only (classes, label moves by source type, path-A list, job count,
      intersections), short READ ONLY transactions, nothing written.
    --apply: --expect-db, --reason and --ledger are required; refused unless [system].phase is
      ingestion and km-dispatch answers. Runs the code-attribute backfill (B3) first, then ONE
      transaction per document, ONE claims.relabel_languages audit row each.
    --revert LEDGER: restores the labels a run wrote (dry-run unless --apply) and re-extracts.
    """
    from km.claims import relabel as rl
    from km.orchestrator.core import NO_CLIENT, StageContext
    from km.pus.guard import is_personal_db, personal_refusal

    cfg = load_config()
    engine = make_engine(cfg)
    with engine.connect() as conn:
        db = str(conn.execute(text("SELECT current_database()")).scalar_one())
        if is_personal_db(conn):
            # PUS-P1-R2 (DESIGN §7.2 r2 #12): corpus-only. Refused at the first connect, before the km.config
            # read (which the personal app role may not read), with the sibling guards' exit code 9. The library
            # (relabel_languages / revert_from_ledger) refuses too, for callers that skip this CLI.
            conn.rollback()
            tool = (
                "relabel-languages --revert" if revert_ledger is not None else "relabel-languages"
            )
            click.echo(personal_refusal(tool, db), err=True)
            raise SystemExit(9)
        run_cfg = dataclasses.replace(cfg, toml=effective_config(conn, cfg.toml))
    click.echo(f"database            : {db}")
    if expect_db is not None and db != expect_db:
        raise click.ClickException(f"current_database() is {db!r}, --expect-db said {expect_db!r}")
    if revert_ledger is not None:
        if do_apply and (expect_db is None or not why.strip()):
            raise click.ClickException("--revert --apply needs --expect-db and --reason")
        try:
            out = rl.revert_from_ledger(
                engine,
                run_cfg.toml,
                revert_ledger,
                apply=do_apply,
                actor=actor,
                reason=why,
                config=cfg,
                dispatcher_check=_dispatcher_answers,
            )
        except rl.RelabelRefused as exc:
            raise click.ClickException(f"REFUSED: {exc}") from exc
        click.echo(f"mode                : {'revert-apply' if do_apply else 'revert-dry-run'}")
        for k, v in sorted(out.items()):
            click.echo(f"  {k:<26}: {v}")
        return
    ctx = StageContext(
        config=run_cfg,
        llm=NO_CLIENT,
        derived_dir=Path(derived_dir) if derived_dir else Path(cfg.paths["derived"]),
        raw_dir=Path(cfg.paths.get("raw", ".")),
        heartbeat=lambda: None,
    )
    watch = (
        [ln.strip() for ln in watch_entities.read_text().splitlines() if ln.strip()]
        if watch_entities
        else []
    )
    try:
        rep = rl.relabel_languages(
            engine,
            cfg,
            ctx,
            apply=do_apply,
            actor=actor,
            reason=why,
            expect_db=expect_db,
            ledger_path=ledger_path,
            doc_ids=list(doc_ids) or None,
            limit=limit,
            code_attr=not no_code_attr,
            watch_entities=watch,
            pack_roots=list(pack_roots),
            dispatcher_check=_dispatcher_answers,
            statement_timeout=statement_timeout,
            progress=lambda m: click.echo(m, err=True),
        )
    except rl.RelabelRefused as exc:
        raise click.ClickException(f"REFUSED: {exc}") from exc
    d = rep.as_dict()
    click.echo(f"mode                : {d['mode']}")
    click.echo(f"population          : {d['population']}")
    for k in rl.CLASSES:
        click.echo(f"  class {k:<20}: {d['by_class'].get(k, 0)}")
    click.echo(f"path-A documents    : {len(d['path_a'])}")
    click.echo(f"current_differs     : {len(d['current_differs'])} (never acted on; expected 0)")
    click.echo(f"projected jobs      : {d['projected_jobs']}")
    click.echo(f"chunk label moves   : {sum(d['chunk_moves'].values())}")
    for k, v in d["chunk_moves"].items():
        click.echo(f"  chunks {k:<28}: {v}")
    for k, v in d["doc_moves"].items():
        click.echo(f"  docs   {k:<28}: {v}")
    for k, v in d["intersections"].items():
        if k != "pack_files":
            click.echo(f"  {k:<30}: {v}")
    pf = d["intersections"].get("pack_files") or {}
    click.echo(f"  pack files naming a re-minted claim: {len(pf)}")
    if d["code_attr"]:
        click.echo(f"code attribute      : {d['code_attr']}")
    click.echo(f"timings_s           : {d['timings_s']}")
    if d["mode"] == "apply":
        click.echo(f"applied             : {d['applied']}")
        click.echo(f"jobs enqueued       : {d['jobs_enqueued']}")
    if json_out is not None:
        json_out.parent.mkdir(parents=True, exist_ok=True)
        json_out.write_text(json.dumps(d, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        click.echo(f"wrote {json_out}")


@cli.group()
def pages() -> None:
    """Stored synthesis pages: forced re-render of pages whose stored text went stale (INV.02: by
    regeneration from the claim store, never by editing stored markdown)."""


_PAGE_TARGETS_SQL = text(
    "SELECT count(*) AS listed_entities_found,"
    "       count(*) FILTER (WHERE e.status = 'merged' OR e.merged_into IS NOT NULL) AS merged,"
    "       count(p.page_id) AS with_page_row,"
    "       count(*) FILTER (WHERE p.current_rev > 0) AS published"
    "  FROM km.entities e"
    "  LEFT JOIN km.pages p ON p.entity_id = e.entity_id AND p.kind = 'entity'"
    " WHERE e.entity_id = ANY(CAST(:ids AS uuid[]))"
)


def _read_entity_file(path: Path) -> list[str]:
    """Entity ids from a file (one UUID per line; blank lines and `#` comments skipped). Any other line
    REFUSES: a line this cannot read would be a page silently left stale."""
    ids: list[str] = []
    for n, line in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
        entry = line.split("#", 1)[0].strip()
        if not entry:
            continue
        try:
            ids.append(str(uuid.UUID(entry)))
        except ValueError as exc:
            raise click.ClickException(f"{path} line {n} is not an entity id (UUID)") from exc
    if not ids:
        raise click.ClickException(f"{path} names no entity")
    if len(set(ids)) != len(ids):
        raise click.ClickException(f"{path} names an entity twice")
    return ids


@pages.command("rerender")
@click.option(
    "--entity-file",
    "entity_file",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Entity ids, one per line (e.g. the file `km strata resweep --write-page-targets` wrote).",
)
@click.option("--reason", default=None, help="Why (e.g. the ruling id). Required with --apply.")
@click.option(
    "--expect",
    type=int,
    default=None,
    help="The dry run's job count; --apply refuses on a difference.",
)
@click.option(
    "--apply", "do_apply", is_flag=True, help="Enqueue the forced regen jobs (default: dry run)."
)
def pages_rerender_cmd(
    entity_file: Path, reason: str | None, expect: int | None, do_apply: bool
) -> None:
    """Force a re-render of the entity (and topic) pages of the listed entities.

    For a change a page SHOWS but its freshness key does not carry: a fact's advisory marker after an
    advisory sweep (`km strata resweep`), in either direction. An ordinary regen skips such a page as
    unchanged; a forced one renders it again from the claim store and then goes through the normal lint,
    diff gate and publish path. Default is a READ-ONLY dry run. Each rendered page costs one km-generate
    and one km-embed call: apply only while both are served. Nothing here edits stored markdown.
    """
    from km.synth.regen_pages import enqueue_forced_regen, forced_regen_targets

    ids = _read_entity_file(entity_file)
    if do_apply and not (reason or "").strip():
        raise click.ClickException("--apply needs --reason (e.g. the owner ruling id)")
    engine = make_engine()

    def _census(conn) -> tuple[dict, int]:
        row = dict(conn.execute(_PAGE_TARGETS_SQL, {"ids": ids}).mappings().one())
        # The SAME distinct target list the enqueue uses, so --expect counts what --apply inserts.
        topics = sum(1 for t in forced_regen_targets(conn, ids) if t["kind"] == "topic")
        return row, topics

    if not do_apply:
        with engine.connect().execution_options(postgresql_readonly=True) as conn:
            conn.execute(text("SET LOCAL statement_timeout = '60s'"))
            row, topics = _census(conn)
        jobs = len(ids) + topics
        click.echo(
            f"listed {len(ids):,} entity id(s): {row['listed_entities_found']:,} exist "
            f"({row['merged']:,} merged), {row['published']:,} have a PUBLISHED entity page; "
            f"{topics:,} distinct topic page(s) of concept entities (a topic job each)"
        )
        click.echo(
            f"DRY RUN — nothing written. --apply would enqueue {jobs:,} forced regen_pages job(s) "
            f"(one km-generate + one km-embed call per rendered page). To apply: --apply --reason <id> "
            f"--expect {jobs}"
        )
        return
    with engine.begin() as conn:
        row, topics = _census(conn)
        jobs = len(ids) + topics
        if expect is not None and expect != jobs:
            raise click.ClickException(
                f"REFUSED — --expect {expect:,} but {jobs:,} job(s) would be enqueued now"
            )
        enqueued = enqueue_forced_regen(conn, ids)
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref)"
                " VALUES ('km pages rerender', 'pages.forced_rerender', CAST(:ref AS jsonb))"
            ),
            {
                "ref": json.dumps(
                    {
                        "reason": reason,
                        "entities_listed": len(ids),
                        "published_entity_pages": int(row["published"]),
                        "jobs": enqueued,
                        "entity_file_sha256": hashlib.sha256(entity_file.read_bytes()).hexdigest(),
                    }
                )
            },
        )
    click.echo(
        f"APPLIED — {enqueued:,} forced regen_pages job(s) enqueued for {len(ids):,} entity id(s) "
        f"({reason}); the regen_pages workers render them. A worker still running code from before this "
        "command existed ignores `force` and reports skipped_unchanged: restart the units first, and count "
        "the jobs' reason codes after the drain."
    )


@cli.group()
def strata() -> None:
    """Walk strata-gate seed (OI-66): seed/show/revert the 16-row walk trust seed.

    Seeded rows are labelled (metric names citation_fail_rate_parity / walk_provisional_trust,
    eval_run_id 'seed:*') so they are visibly distinguishable from gold — and must NOT be
    cited as gate evidence while live (the weekly gate_pass_rates figure counts them).
    """


def _strata_show(conn, trust_filter: str | None = None) -> None:
    """Render ``km.strata_gates``, the drill-down behind ``km status``'s one-line posture.

    Seven columns beyond the stored ones — three from OI-182 (D-IMPL-240 A3), two from A4, two
    from OI-352 (``pool`` / ``control``, session 81; see :func:`_control_pool`):

    * ``status`` — ``lit`` / ``lit-marginal`` / ``fail``, from
      :func:`km.claims.strata_margin.gate_status`. ``lit-marginal`` is the row that PASSED but
      cleared its bar by less than 0.01, so the claim plane degrades its cell. This column,
      not ``pass``, is what an operator should read as "is this cell evidence".
    * ``margin`` — ``measured - threshold``, i.e. how far from the bar. Answers "and by how
      much", which is the whole of OI-182's complaint.
    * ``se`` — the same distance in binomial standard-error units, **report-only** (binding
      A3-10). It needs a denominator, which lives in ``evidence`` (A4) and is ``-`` on every
      row written before migration 0041. It is the criterion that would actually track the
      measured thing; the flat 0.01 is a convention. Never gated on without a ruling.
    * ``trust`` — WHAT INSTRUMENT lit or failed the cell (:mod:`km.claims.strata_trust`),
      weakest-first ``seed-unevidenced`` < ``T1-transferred`` < ``fable-silver-real`` <
      ``human-gold``. Reading a ``lit`` row without reading this column is how "the gates
      passed" gets said about evidence nobody has. A ``T1-transferred`` lit cell is a
      SYNTHETIC W2 gold reading transferred onto a real corpus; a ``fable-silver-real`` one
      asserts PARITY with a first-class cell of the same pack (bar ``control - 0.10``,
      ``silver-matched-control-v1``), not extraction quality. The footer says both — and
      ⚠ the older sentence "every row on live ``km`` today is ``T1-transferred``" was true
      before D-IMPL-273 gave a second instrument the ability to write rows, so do not
      re-introduce it: read the ``trust`` rollup instead.
    * ``n`` — the denominator the row recorded, out of ``evidence``, **for that metric**: a
      precision row is matched-over-emitted (``n_claims``) and a floor row is computed over the
      silver facts (``n_silver``); both keys live on the same row (:data:`_EVIDENCE_N_KEYS`).
      ``-`` on every row written before 0041, because BOTH instruments dropped their
      denominators until then, which is exactly why the ``n >= 150`` condition on them was
      unauditable after the fact.
    * ``pool`` / ``control`` — for a ``fable-silver-real`` PROMOTION row, how many cells the
      parity bar was taken against and which (OI-352 / E-final finding E-27). Without them a
      pool-of-1 reading and a pool-of-6 reading look identical at the terminal, and paper/en is
      LIT on a pool of 1. ``-`` on every other instrument. See :func:`_control_pool`.

    ``trust_filter`` renders only rows of that instrument — the census the E-final leg wants
    ("show me everything still resting on transferred synthetic gold").
    """
    from km.claims import strata as strata_mod
    from km.claims import strata_margin as sm
    from km.claims.strata_trust import Trust

    # OI-339: which cells' `T1-transferred` rows are currently SUPERSEDED. Read from the WHOLE
    # table, never from `rows` — under `--trust T1-transferred` the render cannot see the silver
    # row that supersedes them, and a marker that disappears when you filter for exactly the rows
    # it describes would be worse than none.
    retire = strata_mod.superseded_census(conn)
    superseded_cells = set(retire["by_cell"])

    sql = (
        "SELECT source_type, language, stage, metric, measured, threshold, passing, "
        "marginal, trust, evidence, eval_run_id FROM km.strata_gates "
    )
    params: dict[str, object] = {}
    if trust_filter is not None:
        sql += "WHERE trust = :trust "
        params["trust"] = trust_filter
    sql += "ORDER BY source_type, language, stage, metric"
    rows = conn.execute(text(sql), params).all()
    if not rows:
        click.echo(
            "(strata_gates is empty)"
            if trust_filter is None
            else f"(no strata_gates rows with trust {trust_filter!r})"
        )
        # A no-row default has no row to render: its only carrier is this sentence (INV.05).
        click.echo(_ruling_footer(conn))
        return
    click.echo(
        f"{'source_type':12s} {'lang':6s} {'stage':12s} {'metric':26s} "
        f"{'meas':>7s} {'thr':>7s} {'status':12s} {'margin':>8s} {'se':>6s} "
        f"{'trust':18s} {'n':>6s} {'pool':>4s} {'control':14s} eval_run_id"
    )
    by_trust: dict[str, int] = {}
    n_pooled = 0
    pooled_langs: set[str] = set()
    for r in rows:
        meas = "-" if r.measured is None else f"{r.measured:.4f}"
        thr = "-" if r.threshold is None else f"{r.threshold:.4f}"
        status = sm.gate_status(passing=r.passing, marginal=r.marginal)
        if r.measured is None or r.threshold is None:
            margin, se = "-", "-"
        else:
            margin = f"{r.measured - r.threshold:+.4f}"
            n = _evidence_n(r.evidence, r.metric)
            se_units = sm.se_distance(measured=r.measured, threshold=r.threshold, n=n)
            se = "-" if se_units is None else f"{se_units:+.2f}"
        n_rec = _evidence_n(r.evidence, r.metric)
        pool_n, control = _control_pool(r.evidence)
        by_trust[str(r.trust)] = by_trust.get(str(r.trust), 0) + 1
        # OI-339 ruling RD: the marker names WHICH control pool cleared, because the answer is no
        # longer "the branch the promotion used" — reading the row's own `pool` column and
        # concluding it was the one that cleared is exactly the conflation OI-352 was filed about.
        cell_key = f"{r.source_type}/{r.language}"
        mark = ""
        if str(r.trust) == Trust.T1.value and cell_key in superseded_cells:
            pools = retire.get("by_cell_pools", {}).get(cell_key, {})
            via = ", ".join(
                f"{kind} pool {pools.get('pools', {}).get(kind)}"
                for kind in pools.get("cleared", [])
            )
            mark = f"  superseded-by-silver{f' (via {via})' if via else ''}"
        # OI-342 (d): R-2's CONJUNCTION, rendered. A `spot_check%` PAIR is ONE cell verdict
        # written to BOTH metric rows (owner ruling R-2), so a row can legitimately stand
        # `passing = true` while sitting UNDER its own threshold — which read as unqualified
        # evidence under a "lit = evidence" footer. `conjunction_pass` is written by
        # `eval/tools/lang_spot_check.gate_rows`; for rows written before it existed the same
        # fact is DERIVED from the row's own numbers, and the marker says which.
        conj = _conjunction_pass(r)
        if conj is not None:
            mark += "  lit-conjunction" + ("" if conj == "recorded" else " (derived)")
        # R-143-74 (review m8): a POOLED per-language verdict written onto every claim-eligible cell of the
        # language must LOOK pooled, or seven rows with one value read as seven agreeing measurements.
        pooling = _pooling_of(r.evidence)
        if pooling is not None:
            n_pooled += 1
            pooled_langs.add(str(pooling.get("language")))
            mark += (
                f"  POOLED {pooling.get('language')} ({pooling.get('ruling')}: one verdict over "
                f"{pooling.get('gold')} facts of {len(pooling.get('cells') or [])} cells; this cell alone "
                f"{_fmt4(pooling.get('cell_f1_lower_report_only'))} on "
                f"{pooling.get('cell_gold_report_only', '-')} facts, report-only)"
            )
        click.echo(
            f"{r.source_type:12s} {r.language:6s} {r.stage:12s} {r.metric:26s} "
            f"{meas:>7s} {thr:>7s} {status:12s} {margin:>8s} {se:>6s} "
            f"{str(r.trust):18s} {('-' if n_rec is None else str(n_rec)):>6s} "
            f"{('-' if pool_n is None else str(pool_n)):>4s} {control:14s} "
            f"{r.eval_run_id or '-'}{mark}"
        )
    rollup = ", ".join(f"{n} {t}" for t, n in sorted(by_trust.items()))
    footer = (
        "\nverdict: by LANGUAGE, never by source_type (R-147-198): a language's rows move it off its "
        "default only when all its measured types agree.\n"
        "status: lit = evidence · lit-marginal = passed within "
        f"{sm.MARGIN:g} of the bar, so it counts as failing ({sm.MARGIN_OI}) · "
        "fail = degraded.\n"
        "lit-conjunction: a spot-check row that PASSED while sitting UNDER its own threshold — "
        "ruling R-2 writes ONE cell verdict to BOTH metric rows (demotion needs BOTH metrics "
        "more than the delta below the matched control), so this row is lit because the OTHER "
        "metric held, not because this reading cleared its bar (OI-342).\n"
        "se: report-only distance in binomial standard errors (needs `evidence` n); the flat "
        "margin is a pre-registered convention, not a measured noise floor.\n"
        f"trust: {rollup} — weakest-first seed-unevidenced < T1-transferred < "
        "fable-silver-real < human-gold. A "
        "T1-transferred lit cell is a SYNTHETIC reading transferred onto a real corpus, not "
        "evidence that the stratum's extractions are good (OI-182/192)."
    )
    # The PARITY sentence, in the same words the `strata_gates` probe uses (D-IMPL-273). It
    # renders ALONGSIDE the T1 sentence, never instead of it: the two trusts say different
    # things and a table can carry both.
    if any(str(r.trust) == Trust.SILVER_REAL.value and r.passing and not r.marginal for r in rows):
        footer += (
            "\nA fable-silver-real lit cell asserts PARITY with a first-class cell of the same "
            "pack, not extraction quality: the bar is `control - 0.10` against another cell of "
            "a corpus whose absolute quality is unmeasured (silver-matched-control-v1, "
            "D-IMPL-273).\n"
            "pool/control: HOW MANY cells that parity was taken against, and which (OI-352) — "
            "`median` = the first-class median across other source types (branch B), a named "
            "cell = the matched sibling (branch A), `-` = this row's instrument records no "
            "control pool. A pool of 1 is one sibling's opinion; read it before citing the row."
        )
    # OI-487 / owner ruling R-108-5: the rows the exact-wording T1 scorer wrote are labelled, with
    # the SAME stored-column predicate the status probe's SQL FILTER uses (pinned to agree).
    from km.common.degradations.labels import OI487_SUSPECT, is_t1_suspect

    # Counted over the rendered (possibly --trust-FILTERED) rows: a filter that excludes T1 renders no
    # footer — acceptable for a drill-down (lane S branch review r1 NIT-3); `km status` counts the table.
    n_suspect = sum(
        1 for r in rows if is_t1_suspect(stage=r.stage, trust=str(r.trust), evidence=r.evidence)
    )
    if n_suspect:
        footer += (
            f"\n{n_suspect} T1 extraction row(s) {OI487_SUSPECT}: the extraction F1 scorer "
            "requires LLM output to reproduce gold wording exactly; they still demote until the "
            "rebuilt instrument writes (owner ruling R-108-5)."
        )
    footer += (
        f"\nT1 retire-on-silver: {'ON' if retire['enabled'] else 'OFF'} "
        f"(km.toml [strata].{strata_mod.T1_RETIRE_KEY.split('.', 1)[1]}; a silver row supersedes "
        "only where the CELL has a control pool the promotion instrument itself deems powered "
        "for a FAIL — EITHER branch: matched >= 2 OR median >= 3, D-IMPL-273 ruling 16 + owner "
        "ruling RD, so the `pool` column above may be the branch that did NOT clear) — "
        + (
            f"{retire['rows']} T1 row(s) marked `superseded-by-silver` in "
            f"{retire['cells']} cell(s): {', '.join(sorted(retire['by_cell']))}. A superseded "
            "row is STILL RECORDED and still printed above; it just no longer governs its "
            "cell's part of the language's verdict (OI-339, owner ruling session 81)."
            if retire["by_cell"]
            else "no row superseded."
        )
    )
    if n_pooled:
        footer += (
            f"\nPOOLED: {n_pooled} row(s) carry {len(pooled_langs)} pooled per-language verdict(s) "
            f"({', '.join(sorted(pooled_langs))}) of the governing T1 extraction check (owner ruling R-143-74): "
            "ONE reading per language, written onto every claim-eligible cell of that language. Rows that share "
            "a value are ONE measurement, not agreeing ones; `n` is the pooled fact count."
        )
    footer += "\n" + _ruling_footer(conn)
    click.echo(footer)


def _fmt4(value: object) -> str:
    return f"{value:.4f}" if isinstance(value, int | float) and not isinstance(value, bool) else "-"


def _pooling_of(evidence: object) -> dict | None:
    """A gate row's ``evidence.pooling`` block when the row is a POOLED per-language verdict (R-143-74)."""
    if not isinstance(evidence, dict):
        return None
    pooling = evidence.get("pooling")
    if isinstance(pooling, dict) and pooling.get("scope") == "language":
        return pooling
    return None


def _ruling_footer(conn) -> str:
    """``km strata show``'s sentences for trust by owner ruling and the contradiction hold — the same census
    ``km status``'s strata line renders (:func:`km.claims.strata.ruling_census`), in the same words."""
    from km.claims import strata as strata_mod
    from km.common.degradations.probes import _ruling_note

    return "ruling levers" + _ruling_note(strata_mod.ruling_census(conn)).replace(
        "; ", ":\n  ", 1
    ).replace("; ", "\n  ")


#: Which denominator a metric's binomial SE is computed over (review fold round 2, F3). Both
#: instruments write BOTH keys on the SAME row, so a metric-blind preference silently reads the
#: wrong one: ``*_precision`` is matched/emitted (``n_claims``), ``*_recall_floor`` is computed
#: over the silver facts (``n_silver``). The remaining tuple entries are fallbacks — the column
#: is report-only, so a row missing its own denominator renders the other one rather than
#: nothing, and never a fabricated number.
_EVIDENCE_N_KEYS: dict[str, tuple[str, ...]] = {
    "precision": ("n_claims", "n_silver", "n"),
    "recall_floor": ("n_silver", "n_claims", "n"),
}


def _conjunction_pass(row: object) -> str | None:
    """OI-342 (d) — is this `spot_check%` row LIT while sitting under its own bar?

    Ruling R-2 writes ONE cell verdict to BOTH metric rows, so a PASSING row may legitimately be
    below its own threshold: the cell passed because the OTHER metric held. Under a "lit =
    evidence" footer that reads as unqualified evidence, which is what OI-342 (d) was filed
    about.

    Returns ``"recorded"`` when the writer stored `evidence.conjunction_pass` (rows written since
    W8-3 lane S), ``"derived"`` when the same fact is re-derived from the row's own
    measured/threshold (older rows), and ``None`` when it does not apply. It is a RENDERING fact:
    nothing reads it to decide anything, and `passing` is never split (OI-265).
    """
    metric = str(getattr(row, "metric", "") or "")
    if not metric.startswith("spot_check"):
        return None
    if not getattr(row, "passing", False):
        return None
    evidence = getattr(row, "evidence", None)
    if isinstance(evidence, dict) and "conjunction_pass" in evidence:
        return "recorded" if evidence["conjunction_pass"] else None
    measured, threshold = getattr(row, "measured", None), getattr(row, "threshold", None)
    if measured is None or threshold is None:
        return None
    return "derived" if measured < threshold else None


def _control_pool(evidence: object) -> tuple[int | None, str]:
    """OI-352 — the CONTROL a ``fable-silver-real`` promotion row was compared against.

    Returns ``(control_pool_n, label)``. The label is the matched sibling's ``control_cell``
    (branch A), or ``median`` when the bar came from the first-class median across other source
    types (branch B, where ``control_cell`` is null by construction and the pool's member
    readings are the only reproducible statistic — see
    :data:`km.claims.silver_promote._EVIDENCE_PASSTHROUGH`).

    Why this is rendered at all: **a pool-of-1 parity reading and a pool-of-6 one were
    indistinguishable at the terminal** (E-final evaluation finding E-27). paper/en is the
    worked case — LIT at a bar of ``control - 0.10`` taken against ONE sibling, paper/ru, whose
    own absolute quality is unmeasured. Rendering ``-`` is honest and means the row's instrument
    records no control pool: every ``T1-transferred`` row, and the ``spot_check_%`` DEMOTION
    rows, which are a different instrument with a different comparison.
    """
    if not isinstance(evidence, dict):
        return None, "-"
    raw_n = evidence.get("control_pool_n")
    pool_n = raw_n if isinstance(raw_n, int) and raw_n >= 0 else None
    cell = evidence.get("control_cell")
    if isinstance(cell, str) and cell:
        return pool_n, cell
    # A pool of ZERO is not a median of anything (review round 1, NOTE 9): render the number,
    # which is the honest reading, and no label claiming a statistic that was never computed.
    if not pool_n:
        return pool_n, "-"
    return pool_n, "median"


def _evidence_n(evidence: object, metric: str = "") -> int | None:
    """The denominator a gate row recorded for ``metric``, if any.

    ``silver_precision``/``spot_check_precision`` are matched-over-emitted, so their binomial
    denominator is ``n_claims``; ``*_recall_floor`` is computed over the silver facts, so it is
    ``n_silver``. Rows written before migration 0041 carry ``{}`` and get ``None`` (report-only,
    so a missing denominator renders ``-`` rather than guessing one).
    """
    if not isinstance(evidence, dict):
        return None
    keys = ("n_silver", "n_claims", "n")
    for suffix, candidates in _EVIDENCE_N_KEYS.items():
        if metric.endswith(suffix):
            keys = candidates
            break
    for key in keys:
        raw = evidence.get(key)
        if isinstance(raw, int) and raw > 0:
            return raw
    return None


def _ruling_volume(conn: Connection) -> list[dict]:
    """Canonical claims per cell of every language trusted by owner ruling, with the BASIS of the cell's verdict
    (``ruling`` / ``rows``) and whether the contradiction hold reaches it — so the facts a ruling made ordinary are
    countable by cause (review n1). The same on-demand full scan as the tier section (:data:`_VOLUME_SQL`)."""
    from km.claims import strata as strata_mod

    # R-147-198: the `mixed` rollup is listed with them once every first-class language is trusted by ruling.
    trusted = strata_mod.ruling_trusted_labels()
    if not trusted:
        return []
    hold = strata_mod.contradiction_hold(conn)
    out: list[dict] = []
    for row in conn.execute(_VOLUME_SQL).mappings():
        code = str(row["language"])
        if code not in trusted:
            continue
        st = str(row["source_type"])
        out.append(
            {
                "source_type": st,
                "language": code,
                "claims": int(row["n"]),
                "basis": strata_mod.stratum_decision(conn, code).basis,
                "held": hold.holds(st, code),
            }
        )
    out.sort(key=lambda r: (r["language"], r["source_type"]))
    return out


def _echo_ruling_volume(rows: list[dict]) -> None:
    if not rows:
        return
    click.echo("languages trusted by owner ruling (km.toml [strata].trusted_by_ruling):")
    click.echo(f"{'cell':22s} {'claims':>9s}  {'basis':22s} contradiction detection")
    for row in rows:
        cell = f"{row['source_type']}/{row['language']}"
        click.echo(
            f"{cell:22s} {row['claims']:>9,}  {row['basis']:22s} "
            f"{'HELD OUT' if row['held'] else 'eligible'}"
        )
    by_ruling = sum(r["claims"] for r in rows if r["basis"] == "ruling")
    held = sum(r["claims"] for r in rows if r["held"])
    click.echo(
        f"{by_ruling:,} canonical claim(s) are canonical BY RULING (no gate row); {held:,} canonical claim(s) "
        "are held out of contradiction detection (R-143-75 / R-143-81). No instrument measures or demotes these "
        "cells: only a human-gold row may govern them.\n"
    )


@strata.command("volume")
def strata_volume_cmd() -> None:
    """OI-359 — canonical claims held by SUPPORTED-tier cells BELOW the spot-check threshold.

    These cells are canonical **by tier** with no instrument behind them and no way to acquire
    one: only the DUE signal is threshold-gated, so a language under
    `[languages].spot_check_chunk_threshold` chunks is never named by `km health`'s
    `lang.spot_check_due` — while its claims are canonical all the same. E-final finding E-59
    measured 4,516 such claims across seven cells; the number only grows (W8-3 lane C adds a
    de/es/other top-up).

    On demand rather than on `km status` because the aggregate is a full scan of `km.claims`
    (measured: 108.5 ms, 46,359 shared buffers ≈ 362 MB of buffer traffic — OI-201 is about
    query COST, not wall time). Read-only, `SET LOCAL statement_timeout`, conservative
    `work_mem`; no `vector(1024)` column is touched.

    It changes NO trust verdict: this is a visibility surface (owner ruling 17, option (b)).
    """
    cfg = load_config()
    with get_engine().connect().execution_options(postgresql_readonly=True) as conn:
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        conn.execute(text("SET LOCAL work_mem = '16MB'"))
        rows, threshold = _sub_threshold_volume(conn, cfg.toml)
        ruling_rows = _ruling_volume(conn)
    _echo_ruling_volume(ruling_rows)
    if not rows:
        click.echo(
            f"no SUPPORTED-tier cell sits at or below the {threshold}-chunk spot-check "
            "threshold with canonical claims"
        )
        return
    click.echo(f"{'cell':22s} {'claims':>9s} {'chunks':>7s}  note")
    for row in rows:
        cell = f"{row['source_type']}/{row['language']}"
        # OI-324 / OI-336's mislabel shape, named where the number is read (owner ruling 17).
        note = (
            "⚠ langdetect MISLABEL inside an English paper (OI-324/OI-336 shape)"
            if cell == "paper/eu"
            else ""
        )
        click.echo(f"{cell:22s} {row['claims']:>9,} {row['chunks']:>7,}  {note}")
    total = sum(r["claims"] for r in rows)
    click.echo(
        f"\n{total:,} canonical claim(s) in {len(rows)} cell(s) at or below the "
        f"{threshold}-chunk threshold.\n"
        "These cells are canonical BY TIER (D-IMPL-235) and carry no gate row: only the DUE "
        "signal is threshold-gated, so `km health`'s `lang.spot_check_due` never names them "
        "and no instrument measures them. Nothing here changes a trust verdict — it is the "
        "discoverability of a silent fail-safe trust grant (OI-359, owner ruling 17 (b))."
    )


@strata.command("show")
@click.option(
    "--trust",
    "trust_filter",
    default=None,
    help="Show only rows of this instrument: seed-unevidenced | T1-transferred | "
    "fable-silver-real | human-gold.",
)
def strata_show(trust_filter: str | None) -> None:
    """Print strata_gates with its status / margin / trust columns.

    Seeded rows (eval_run_id 'seed:*') are distinguishable from gold, and since migration 0041
    every row also states its INSTRUMENT in the `trust` column.
    """
    from km.claims.strata_trust import Trust

    if trust_filter is not None and trust_filter not in {t.value for t in Trust}:
        known = ", ".join(t.value for t in Trust)
        raise click.ClickException(f"unknown trust {trust_filter!r}; the vocabulary is: {known}")
    engine = make_engine()
    with engine.connect() as conn:
        _strata_show(conn, trust_filter)


@strata.command("resweep")
@click.option(
    "--language",
    "languages",
    multiple=True,
    required=True,
    help="A language whose cells are reconciled (repeat for several).",
)
@click.option(
    "--ruling",
    default=None,
    help="The owner ruling id this act rests on (e.g. R-143-76). Required with --apply.",
)
@click.option(
    "--exclude-doc-sha-file",
    "exclude_file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="A file of `<document sha256>` or `<document sha256> page=<n>` lines: the documents / pages whose "
    "claims are held OUT of the sweep (R-143-82).",
)
@click.option(
    "--no-exclusions",
    "no_exclusions",
    is_flag=True,
    help="State explicitly that NO document is held out. --apply needs this or --exclude-doc-sha-file.",
)
@click.option(
    "--expect",
    type=int,
    default=None,
    help="The dry run's TOTAL to re-stamp; --apply refuses when the store has moved.",
)
@click.option(
    "--write-page-targets",
    "page_targets",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Write the entity ids of the published pages with a flipping primary fact to this file "
    "(for `km pages rerender`; put it under a local-only/ directory).",
)
@click.option(
    "--apply", "do_apply", is_flag=True, help="Enqueue the sweep jobs (default: dry run)."
)
def strata_resweep_cmd(
    languages: tuple[str, ...],
    ruling: str | None,
    exclude_file: Path | None,
    no_exclusions: bool,
    expect: int | None,
    page_targets: Path | None,
    do_apply: bool,
) -> None:
    """Reconcile stored claim stamps with the LIVE stratum predicate after a lever or code change.

    A gate-row write sweeps its own crossings; a change of the predicate itself (km.toml
    `[strata].trusted_by_ruling`, owner rulings R-143-76 / R-143-77) announces none, so stored claims keep
    the old stamp until this runs. Default is a READ-ONLY dry run printing counts per cell. With --apply it
    enqueues one advisory_sweep job per stale cell (the `advisory_sweep` worker moves the claims). Because
    it reads the live predicate, the SAME command reverses the act once the language has left the lever
    and the units were restarted. Stored pages are not re-rendered: `km pages rerender` is the second step.
    """
    from km.claims import strata_resweep as rs
    from km.claims.strata import validate_ruling_levers
    from km.common.config import ConfigError

    try:
        validate_ruling_levers()
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    if exclude_file is not None and no_exclusions:
        raise click.ClickException("pass --exclude-doc-sha-file OR --no-exclusions, not both")
    if do_apply and not ruling:
        raise click.ClickException("--apply needs --ruling <owner ruling id>")
    if page_targets is not None and page_targets.exists():
        raise click.ClickException(f"{page_targets} exists (never overwritten)")
    engine = make_engine()
    try:
        entries, list_sha = rs.read_exclusion_list(exclude_file) if exclude_file else ([], None)
        if not do_apply:
            with engine.connect().execution_options(postgresql_readonly=True) as conn:
                conn.execute(text("SET LOCAL statement_timeout = '120s'"))
                conn.execute(text("SET LOCAL work_mem = '64MB'"))
                excl = rs.resolve_exclusions(conn, entries)
                plan = rs.plan(
                    conn,
                    list(languages),
                    exclude_doc_ids=excl.doc_ids,
                    exclude_chunk_ids=excl.chunk_ids,
                )
            click.echo(rs.render(plan))
            if exclude_file is None and not no_exclusions:
                click.echo(
                    "NOTE: no exclusion was stated; --apply will refuse until --exclude-doc-sha-file or "
                    "--no-exclusions is given (R-143-82)."
                )
            click.echo(
                f"DRY RUN — nothing written. To apply: add --apply --ruling <id> --expect {plan.total_stale}"
            )
        else:
            stated = exclude_file is not None or no_exclusions
            with engine.begin() as conn:
                excl = rs.resolve_exclusions(conn, entries) if stated else None
                out = rs.apply(
                    conn,
                    list(languages),
                    ruling=str(ruling),
                    exclude_doc_ids=excl.doc_ids if excl is not None else None,
                    exclude_chunk_ids=excl.chunk_ids if excl is not None else None,
                    exclusion_list_sha256=list_sha,
                    expect=expect,
                )
            plan = out["plan"]
            click.echo(rs.render(plan))
            click.echo(
                f"APPLIED — {len(out['jobs'])} advisory_sweep job(s) enqueued, nonce {out['nonce']}; "
                "the advisory_sweep worker moves the claims. Re-run the dry run after the drain WITH THE "
                "SAME exclusion list: TOTAL to re-stamp must read 0 (without the list the held-out claims "
                "read stale again). The page-target list cannot be recomputed after the drain: write it "
                "with --write-page-targets on this apply or on the dry run just before it."
            )
    except rs.ResweepRefused as exc:
        raise click.ClickException(f"REFUSED — {exc}") from exc
    if page_targets is not None:
        page_targets.parent.mkdir(parents=True, exist_ok=True)
        with page_targets.open("x", encoding="utf-8") as fh:
            fh.write("".join(f"{e}\n" for e in plan.page_entities))
        click.echo(f"wrote {len(plan.page_entities):,} entity id(s) to {page_targets}")


@strata.command("seed")
@click.option("--profile", default="walk-2026-07-21", show_default=True)
@click.option("--dry-run", is_flag=True, help="Show what would happen without writing.")
def strata_seed_cmd(profile: str, dry_run: bool) -> None:
    """Seed the 16-row walk strata trust seed (idempotent; enqueues advisory_sweeps)."""
    from km.evalx.strata_seed import WALK_PROFILE, WALK_SEED_PROFILE, seed_walk_strata

    if profile != WALK_PROFILE:
        raise click.ClickException(f"unknown profile {profile!r} (only {WALK_PROFILE!r})")

    posture = [r for r in WALK_SEED_PROFILE if r["metric"] == "walk_provisional_trust"]
    click.echo("=" * 72)
    click.echo("WALK STRATA SEED — 3 measured parity rows + 13 UNEVIDENCED posture rows.")
    click.echo("The 13 walk_provisional_trust rows have ZERO supporting evidence: a deliberate,")
    click.echo("time-boxed, revertible suspension of invariant 5 for the walk. Do NOT cite them")
    click.echo("as 'the strata passed'. Revert: km strata revert --profile walk-2026-07-21")
    for r in posture:
        click.echo(f"    posture: {r['source_type']}/{r['language']}")
    click.echo("=" * 72)

    engine = make_engine()
    with engine.begin() as conn:
        # Warn if any claim-eligible document already carries claims (a sweep will fire).
        n_claims = conn.execute(text("SELECT count(*) FROM km.claims")).scalar_one()
        if n_claims:
            click.echo(
                f"NOTE: {n_claims} claims already exist — crossings will enqueue "
                "advisory_sweep jobs that heal born-advisory claims on drain."
            )
        if dry_run:
            cells = {(r["source_type"], r["language"]) for r in WALK_SEED_PROFILE}
            click.echo(f"[dry-run] would upsert {len(WALK_SEED_PROFILE)} rows; no write.")
            click.echo(f"[dry-run] distinct cells: {len(cells)}")
            return
        crossings = seed_walk_strata(conn)
    click.echo(f"seeded {len(WALK_SEED_PROFILE)} rows; {len(crossings)} crossings → sweeps.")


@strata.command("revert")
@click.option("--profile", default="walk-2026-07-21", show_default=True)
def strata_revert_cmd(profile: str) -> None:
    """Remove the walk seed (deletes only the seed run_ids; reverses crossings)."""
    from km.evalx.strata_seed import WALK_PROFILE, seed_walk_strata

    if profile != WALK_PROFILE:
        raise click.ClickException(f"unknown profile {profile!r} (only {WALK_PROFILE!r})")
    engine = make_engine()
    with engine.begin() as conn:
        crossings = seed_walk_strata(conn, revert=True)
    click.echo(f"reverted walk seed; {len(crossings)} reverse crossings → sweeps.")


@cli.group()
def concepts() -> None:
    """M22 concept-registry cold-start seeding + reference-plane re-extraction runbook
    (Wave 4 Task 8; see docs/runbooks/known-concepts.md)."""


@concepts.command("seed")
@click.argument("path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
def concepts_seed(path: Path) -> None:
    """Mint reference-plane concept entities from a `name<TAB>description?` seed list."""
    from km.claims.relate import parse_seed_file, seed_concepts
    from km.common.llm import LLMClient

    cfg = load_config()
    engine = make_engine()
    rows = parse_seed_file(path)
    actor = f"cli:{os.environ.get('USER', 'admin')}"
    with engine.begin() as conn:
        result = seed_concepts(conn, LLMClient(cfg), rows, actor=actor)
    click.echo(f"minted={result['minted']} skipped={result['skipped']}")


@concepts.command("reextract-check")
def concepts_reextract_check() -> None:
    """M22 runbook: list reference-plane docs whose new-registered-concept count has
    crossed `known_concepts.reextract_new_concepts_min` since their last extraction,
    with the `km reextract` command to run for each."""
    from km.claims.relate import reextract_applies, reextract_check

    engine = make_engine()
    cfg = _effective_cfg(engine)
    if not reextract_applies(cfg):
        # R-147-54 (D-1853): the claims prompt carries no reference-plane rule and no KNOWN_CONCEPTS line
        click.echo(
            "inert: the claims prompt the km.toml lever names takes no KNOWN_CONCEPTS list (R-147-54), so "
            "concept-registry growth changes nothing extraction is given; no re-extraction is advised"
        )
        return
    with engine.connect() as conn:
        rows = reextract_check(conn, cfg)
    if not rows:
        click.echo("no reference-plane docs over threshold")
        return
    for r in rows:
        click.echo(
            f"{r['doc_id']}  {r['filename']}  new_concepts={r['new_concepts']}  -> {r['command']}"
        )


#: OI-54 root cause fix: NOTHING in this codebase ever called `logging.basicConfig`
#: (or attached any handler, anywhere) — every stage module's `logger.info(...)` /
#: `logger.warning(...)` call was dropped before it reached ANY handler, because the
#: root logger's default level (WARNING) gates `isEnabledFor()` before dispatch ever
#: happens. That is the 0-byte worker log: it was never a routing/journal problem —
#: `km-workers@.service` sets no StandardOutput/StandardError, so systemd's default
#: (journal) DOES capture stderr; there was simply nothing being written to it. A
#: healthy 25-minute embed run additionally emitted zero WARNING+ calls on its happy
#: path, so even the implicit last-resort handler (WARNING-only, stderr) had nothing
#: to show — both facts together are why the log stayed empty despite success.
#:
#: Fixed here, not by blindly raising the root level: SQLAlchemy's engine `echo`
#: check is `self.logger.isEnabledFor(logging.INFO)` on the `sqlalchemy.engine`
#: logger — a naive `basicConfig(level=INFO)` would ALSO switch on SQL-statement
#: echoing for every query the worker issues (that logger has no level of its own,
#: so it inherits the root's), an unrelated, high-volume regression. Pin it back to
#: WARNING explicitly in the same call.
_WORKER_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def _configure_worker_logging() -> None:
    level_name = os.environ.get("KM_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    # force=True: basicConfig is a documented no-op once the root logger already has a
    # handler. In a systemd-launched worker we don't control what else may have attached
    # one first (a library import, an interpreter-level default) — silently no-op'ing here
    # is exactly the class of bug OI-54 is about, so this call must actually take effect.
    logging.basicConfig(level=level, format=_WORKER_LOG_FORMAT, stream=sys.stderr, force=True)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)


def _require_dispatcher(cfg: Config) -> None:
    """Exit 2 unless the admission plane is there to admit us (OI-102 task 14, M7).

    THIS IS THE ONLY PLACE THE DISPATCHER IS DEMANDED (Fable H2). ``run_job`` is deliberately
    dark-tolerant — a client with no ``KM_DISPATCH_URL`` talks straight to the gateway exactly
    as it did before Part A — so if the demand were not made here, a mis-provisioned worker
    would claim jobs and quietly flood the engines with unarbitrated requests. Making it at
    START-UP, before ``worker_loop`` ever calls ``claim_one``, means the failure is a unit that
    will not start rather than a pile of half-run jobs to requeue.

    ``ingestion`` is where admission IS the plane: ``cfg.dispatch_url`` must be set AND
    ``GET <root>/status`` must answer 200 with a body whose ``phase`` matches ours. A phase
    mismatch is fatal in either direction (M3) — the dispatcher was not restarted after a phase
    switch, so its caps and candidate groups describe the other stack.

    ``retrieval`` starts unconditionally: the dispatcher there runs in OBSERVE mode and holds
    no slots, so demanding it would buy nothing and would stop the retrieval plane over a
    visibility process. `km status`'s Dispatch block is what surfaces it being down there.

    The status URL is derived from ``dispatch_url`` exactly as ``km.dispatch.client`` derives
    the control plane for /acquire and /release: strip the OpenAI-compatible ``/v1`` route base.
    """
    phase = system_phase(cfg)
    if phase != "ingestion":
        return
    from km.dispatch.client import control_root
    from km.dispatch.status import fetch_status

    if not cfg.dispatch_url:
        click.echo(
            "km worker: refusing to claim jobs — phase is 'ingestion' and KM_DISPATCH_URL is "
            "unset, so nothing would arbitrate this worker's model calls (OI-102).",
            err=True,
        )
        sys.exit(2)
    url = control_root(cfg.dispatch_url)
    snap = fetch_status(url)
    if snap is None:
        click.echo(
            f"km worker: refusing to claim jobs — the dispatcher at {cfg.dispatch_url} did not "
            f"answer a healthy 200 on GET {url}/status.",
            err=True,
        )
        sys.exit(2)
    if snap.get("phase") != phase:
        click.echo(
            f"km worker: refusing to claim jobs — the dispatcher at {cfg.dispatch_url} reports "
            f"phase {snap.get('phase')!r}, this worker is {phase!r}; restart the dispatcher for "
            "the current phase.",
            err=True,
        )
        sys.exit(2)


def _require_valid_lane_r_levers(cfg: Config, stage: str) -> None:
    """Exit 2 unless lane R's km.toml-only [claims] levers are safe to run (OI-487 session 109; branch review r1
    MINOR-4: a bad value is a unit that will not start, never a pile of failed jobs).

    * ``resolve``: ``sighting_key`` (REFUSES ``"semantic"`` while fact_match policy X's attribute band is unpinned —
      the pre-M4 semantic key is STRICTER than the shipped one and would raise demotions under the exact-match flaw
      class, R.2 (viii)), ``single_sighting_demote``, ``sighting_span_jaccard_floor``, ``write_time_label_year_strip`` (+ ``_extended``, OI-564), and (OCRCONF, R-130-18)
      ``ocr_confidence_advisory`` + ``ocr_confidence_advisory_threshold``;
    * ``contradict``: ``same_document_scope_subset_suppression``;
    * ``extract``, ``resolve`` and ``relate``: ``[extraction].relation_check`` (OI-1394, a closed set);
    * ``resolve`` and ``relate``: ``reference_entry_drop``, ``reference_subject_drop``, ``label_less_value_drop`` and
      ``catch_all_twin_drop`` (OI-1304/1303, strict bool).

    ⚠ ORDER: in the ingestion phase this runs AFTER the OI-102 dispatcher demand, so with the dispatcher down the exit 2
    is OI-102's. The per-job readers raise too, which is what makes the refusal unconditional on every resolve path.
    """
    if stage not in ("extract", "resolve", "contradict", "relate"):
        return
    from km.claims.catch_all_twin import enabled as catch_all_twin_enabled
    from km.claims.contradict import same_doc_scope_subset_enabled
    from km.claims.label_less_values import enabled as label_less_enabled
    from km.claims.label_year import enabled as label_year_enabled
    from km.claims.label_year import extended_enabled as label_year_extended_enabled
    from km.claims.ocr_confidence import settings as ocr_confidence_settings
    from km.claims.reference_runs import drop_enabled as reference_entry_drop_enabled
    from km.claims.reference_runs import subject_drop_enabled as reference_subject_drop_enabled
    from km.claims.relation_check import mode as relation_check_mode
    from km.claims.resighting import ResightingRefused, demote_enabled, sighting_key, span_floor
    from km.common.config import ConfigError

    try:
        if stage != "contradict":  # OI-1394: extract asks, resolve and relate read the answers
            relation_check_mode(cfg.toml.get("extraction") or {})
        if stage in ("resolve", "relate"):
            reference_entry_drop_enabled(cfg.toml)  # OI-1304 R-CITE
            reference_subject_drop_enabled(cfg.toml)  # OI-1304, the narrow rule
            label_less_enabled(cfg.toml)  # OI-1303: same staged filters in both workers
            catch_all_twin_enabled(cfg.toml)  # OI-1303, the twin rule
        if stage == "resolve":
            sighting_key(cfg.toml)
            demote_enabled(cfg.toml)
            span_floor(cfg.toml)
            label_year_enabled(cfg.toml)
            label_year_extended_enabled(cfg.toml)  # OI-564
            # OCRCONF (R-130-18): the OCR-confidence lever + threshold, validated in EITHER lever state.
            ocr_confidence_settings(cfg.toml)
        elif stage == "contradict":
            same_doc_scope_subset_enabled(cfg.toml)
    except (ResightingRefused, ValueError, ConfigError) as exc:
        click.echo(f"km worker: refusing to claim {stage} jobs — {exc}", err=True)
        sys.exit(2)


def _require_valid_tension_levers(cfg: Config) -> None:
    """R-133-10 (lane TOFF): exit 2 unless the km.toml-only tension levers (``[contradiction]
    producer_enabled`` / ``user_visible``) are booleans. EVERY stage checks: ``enqueue`` reads the producer
    lever on every contradict enqueue (relate, resolve-side requeues, regen readers of visibility), so a bad
    value must be a unit that will not start, never a pile of failed jobs (the lane-R posture)."""
    from km.common import tension_levers

    try:
        tension_levers.validate(cfg.toml)
    except ValueError as exc:
        click.echo(f"km worker: refusing to start — {exc}", err=True)
        sys.exit(2)


def _require_valid_ruling_levers(cfg: Config) -> None:
    """R-143-76 / R-143-81 (lane s143-trustrule, review m5): exit 2 unless the km.toml-only ruling levers
    (``[strata] trusted_by_ruling`` / ``contradiction_release_by_ruling``) are valid lists. EVERY stage checks, so a
    bad value is a unit that will not start, never every resolve job failing mid-drain (the lane-R posture)."""
    from km.claims.strata import validate_ruling_levers
    from km.common.config import ConfigError

    try:
        validate_ruling_levers(cfg.toml)
    except ConfigError as exc:
        click.echo(f"km worker: refusing to start — {exc}", err=True)
        sys.exit(2)


def _require_valid_chunk_levers(cfg: Config, stage: str) -> None:
    """Codesplit ROW 2 (OI-606, plan r2 MINOR-6): a ``chunk`` worker refuses to start on an invalid
    ``[chunk] fence_split*`` value in km.toml — a non-bool switch, a non-int count, or a
    ``fence_split_carry_tokens`` < 1 (the no-carry instrument shape is built in process only, never by a
    km.toml value). Exit 2 BEFORE anything claims a job, the lane-R posture."""
    if stage != "chunk":
        return
    from km.ingest.chunk import require_valid_fence_split_toml

    try:
        require_valid_fence_split_toml(cfg.toml)
    except ValueError as exc:
        click.echo(f"km worker: refusing to claim {stage} jobs — {exc}", err=True)
        sys.exit(2)


def _require_valid_search_header(cfg: Config, stage: str) -> None:
    """OI-1156: an ``embed`` worker (and a personal one, which embeds too) refuses to start on a mistyped
    ``[search_header]``; whether the switch fits the stored index is read per job (``km.common.search_header``)."""
    if stage not in ("embed", PERSONAL_WORKER_STAGE):
        return
    from km.common.config import ConfigError
    from km.common.search_header import read_levers

    try:
        read_levers(cfg.toml)
    except ConfigError as exc:
        click.echo(f"km worker: refusing to claim {stage} jobs — {exc}", err=True)
        sys.exit(2)


#: item pus2-t3 (FA-1): the stage argument the worker template gives every personal instance (`cut -d- -f1` of
#: personal-<n> and of personal-ddl); not a corpus stage
PERSONAL_WORKER_STAGE = "personal"
_PERSONAL_APP_INSTANCE = re.compile(r"personal-[1-9][0-9]*")
_PERSONAL_DDL_INSTANCE = "personal-ddl"


def _personal_worker_argv(once: bool) -> list[str]:
    """The arguments of ``km.pus.worker.main`` for the personal instance this process is (CONTRACTS section 4.6), or a
    usage refusal (exit 2) before anything connects. The instance is ``KM_WORKER_INSTANCE``, which the worker template
    sets from ``%i``: ``personal-ddl`` is the index (DDL) instance and holds the owner DSN; ``personal-<n>`` is an app
    instance and must not hold it. Both run with ``KM_PLANE=personal`` (their /etc/km/workers.d/<instance>.env)."""
    from km.common.db import process_plane

    if process_plane() != "personal":
        raise click.UsageError(
            "--stage personal runs a personal instance and needs KM_PLANE=personal (its /etc/km/workers.d/<instance>.env)"
        )
    instance = os.environ.get("KM_WORKER_INSTANCE", "")
    owner_dsn = bool(os.environ.get("KM_PERSONAL_MAINT_DATABASE_URL"))
    if instance == _PERSONAL_DDL_INSTANCE:
        if not owner_dsn:
            raise click.UsageError(
                "km-workers@personal-ddl needs KM_PERSONAL_MAINT_DATABASE_URL (its /etc/km/workers.d/personal-ddl.env)"
            )
        argv = ["--ddl"]
    elif _PERSONAL_APP_INSTANCE.fullmatch(instance):
        if owner_dsn:
            raise click.UsageError(
                f"km-workers@{instance} holds KM_PERSONAL_MAINT_DATABASE_URL: only the personal-ddl instance and the"
                " backup hold the owner DSN (CONTRACTS section 4.6)"
            )
        argv = []
    else:
        raise click.UsageError(
            f"--stage personal needs KM_WORKER_INSTANCE personal-<n> (n >= 1) or personal-ddl (the worker template"
            f" sets it from %i), not {instance!r}"
        )
    return [*argv, "--once"] if once else argv


@cli.command()
@click.option(
    "--stage",
    required=True,
    help="Pipeline stage to work (see km.orchestrator.stages), or 'personal' for a personal instance "
    "(KM_PLANE=personal; KM_WORKER_INSTANCE names personal-<n> or personal-ddl).",
)
@click.option("--once", is_flag=True, help="Claim and run at most one job, then exit.")
def worker(stage: str, once: bool) -> None:
    """Run one stage-worker process (systemd `km-workers@<stage>`; D-NEW-2/M21).

    Claims km.jobs rows via SELECT ... FOR UPDATE SKIP LOCKED and runs the
    registered two-phase stage handler; pool size per stage comes from
    systemd/ops per `[orchestrator.pools]` (this command is ONE pool member).

    ``--stage personal`` (item pus2-t3, FA-1): the worker template gives every personal instance this argument; the
    process is handed to the personal worker (``km.pus.worker.main``, the same entry point as
    ``python -m km.pus.worker``), which runs its own start checks before it claims.
    """
    if stage == PERSONAL_WORKER_STAGE:
        argv = _personal_worker_argv(once)
        from km.pus import worker as personal_worker

        sys.exit(personal_worker.main(argv))
    _configure_worker_logging()  # OI-54: without this the worker log stays empty
    from km.orchestrator import stages
    from km.orchestrator.core import NO_CLIENT, StageContext, worker_loop
    from km.orchestrator.worker_plan import job_slots

    if stage not in stages.ALL_STAGES:
        raise click.UsageError(
            f"invalid stage {stage!r} — valid stages: {', '.join(stages.ALL_STAGES)}"
        )
    cfg = load_config()
    _require_dispatcher(cfg)  # OI-102 task 14: BEFORE anything claims a job (M7)
    _require_valid_lane_r_levers(cfg, stage)  # OI-487 lane R: BEFORE anything claims a job
    _require_valid_chunk_levers(cfg, stage)  # codesplit ROW 2: BEFORE anything claims a job
    _require_valid_search_header(cfg, stage)  # OI-1156: BEFORE anything claims a job
    _require_valid_tension_levers(cfg)  # R-133-10: every stage (any may enqueue contradict)
    _require_valid_ruling_levers(cfg)  # R-143-76/81: every stage (resolve stamps, contradict holds)
    # Plan OUTAGE Row 4: the worker's SIGTERM handler, installed on the MAIN thread BEFORE anything
    # claims a job (and before the gateway ledger could lazily install its own): a stop while the
    # job only HOLDS at an admission point re-queues it free and exits 0; any other stop delegates
    # to the ledger's flush-and-die exactly as before. Only `km worker` installs it (never km-api).
    from km.orchestrator.stop import install_worker_sigterm

    install_worker_sigterm()
    # get_engine(), NOT make_engine(): every stage handler's prepare phase opens its short
    # read connection via km.common.db.get_engine() (claims/*, ingest/*, synth/regen_pages).
    # make_engine() here would build a SECOND, distinct Engine — two QueuePools of 2/0 in one
    # worker process, i.e. double the connection budget D-IMPL-69 is sized against. get_engine()
    # is @cache'd per role, so the worker loop and its handlers share ONE pool.
    engine = get_engine()
    # Handlers read ctx.config.toml: hand them the EFFECTIVE view (admin-editable
    # keys from km.config win, M18), snapshotted at worker start.
    # PUS T1.5 (DESIGN §1.7 read side): km.config is corpus-global (global-empty in km_personal),
    # so a personal-plane worker reads it through the corpus allowlist engine; on the corpus plane
    # this is the loop engine itself (no second pool).
    config_engine = engine if process_plane() == "corpus" else get_corpus_engine()
    with config_engine.connect() as conn:
        run_cfg = dataclasses.replace(cfg, toml=effective_config(conn, cfg.toml))
    ctx = StageContext(
        config=run_cfg,
        # OI-102 task 8/14: the worker builds NO client. Every job gets its own inside
        # run_job (it carries that job's DispatchContext — stage/job/doc/priority and the
        # lease heartbeat), and run_job replaces this field before any handler runs.
        llm=NO_CLIENT,
        derived_dir=Path(cfg.paths["derived"]),
        raw_dir=Path(cfg.paths["raw"]),
        heartbeat=lambda: None,  # worker_loop rebinds per claimed job
    )
    worker_loop(engine, stage, ctx, once=once, slots=job_slots(run_cfg, stage))


@cli.command("worker-plan")
@click.option(
    "--stage", "only_stage", default=None, help="Limit to one stage (else every ALL_STAGES)."
)
def worker_plan_cmd(only_stage: str | None) -> None:
    """Print `km-workers@` instance names for the configured pool sizes (Wave 6b 1D).

    Pool size per stage comes from ONE declarative place, `km.toml
    [orchestrator.pools]` (or its admin-editable mirror) — never hand-enumerate
    replica instances per campaign. A stage with pool=1 (or absent from the
    pool map) prints the bare instance name, matching the pre-existing
    `km-workers@<stage>` usage; pool>1 prints `<stage>-1..N` replica-qualified
    instances that the pool-aware `km-workers@.service` template also accepts.

    Pipe straight into systemctl:

        sudo systemctl enable --now $(km worker-plan)
    """
    from km.orchestrator import stages
    from km.orchestrator.worker_plan import plan_instances

    if only_stage is not None and only_stage not in stages.ALL_STAGES:
        raise click.UsageError(
            f"invalid stage {only_stage!r} — valid stages: {', '.join(stages.ALL_STAGES)}"
        )
    cfg = load_config()
    pools = dict((cfg.toml.get("orchestrator") or {}).get("pools") or {})
    stage_list = (only_stage,) if only_stage else stages.ALL_STAGES
    for inst in plan_instances(pools, stage_list):
        click.echo(f"km-workers@{inst}")
    # PUS (CONTRACTS section 4.6): with a personal DSN configured, the P personal workers and the one index (DDL)
    # instance; P = [personal].workers (C-E default 4). Not printed for a single --stage.
    if only_stage is None and cfg.personal_database_url:
        p = int(((cfg.toml or {}).get("personal") or {}).get("workers", _PERSONAL_WORKERS_DEFAULT))
        for n in range(1, p + 1):
            click.echo(f"km-workers@personal-{n}")
        click.echo("km-workers@personal-ddl")


@cli.command("reextract")
@click.argument("chunk_id", required=False)
@click.option("--doc", "doc_id", default=None, help="Re-extract every chunk of a doc.")
@click.option("--actor", default="admin", help="Audit actor for the re-extraction.")
def reextract_cmd(chunk_id: str | None, doc_id: str | None, actor: str) -> None:
    """Span-scoped re-extraction (Wave 4 Task 10).

    `km reextract <chunk_id>` replaces one chunk's claim-layer output in one txn and
    enqueues the re-extraction chain; `km reextract --doc <doc_id>` does every chunk of
    a document in ONE txn and enqueues ONE chain for the document (OI-448 — one extract,
    resolve, relate and contradict job, never one per chunk).
    """
    from km.claims.reextract import reextract as _reextract
    from km.claims.reextract import reextract_doc as _reextract_doc

    if bool(chunk_id) == bool(doc_id):
        raise click.UsageError("provide exactly one of <chunk_id> or --doc <doc_id>")
    cfg = load_config()
    engine = make_engine(cfg)
    if doc_id:
        try:
            doc_uuid = uuid.UUID(doc_id)
        except ValueError as exc:
            raise click.BadParameter(f"not a UUID: {doc_id!r}", param_hint="--doc") from exc
        n = _reextract_doc(engine, cfg, doc_uuid, actor=actor)
        click.echo(f"reextract enqueued for {n} chunk(s) of doc {doc_id}")
    else:
        _reextract(engine, cfg, uuid.UUID(chunk_id), actor=actor)
        click.echo(f"reextract enqueued for chunk {chunk_id}")


def _build_llm_client(cfg):
    """LLMClient factory (test seam: monkeypatched to inject an httpx.MockTransport)."""
    from km.common.llm import LLMClient

    return LLMClient(cfg)


def _default_probe_endpoint() -> str:
    """`km embed-probe --endpoint` default, read from `KM_EMBED_PROBE_FAMILIES` (OI-180).

    THE DEFAULT IS `both`. `km-embed-probe.service`'s ExecStart must stay a bare
    `km embed-probe` (the deploy/systemd resolver does not consume option VALUES), and while
    it probed only the phase-resolved TEXT endpoint the VISUAL family went unprobed for ~28 h
    across an entire 500-doc run — which turned "zero visual canary failures during the
    drain" into a denominator-0 claim. The env var is the escape hatch (e.g. pin `text` while
    the visual endpoint is deliberately unserved), not the normal posture.

    Accepts `text`, `visual`, `both`, or a comma list. Anything else is returned VERBATIM so
    click.Choice rejects it loudly — a typo must never silently narrow what gets probed.
    """
    raw = os.environ.get("KM_EMBED_PROBE_FAMILIES", "").strip()
    if not raw:
        return "both"
    parts = tuple(sorted({p.strip().lower() for p in raw.split(",") if p.strip()}))
    if parts in {("both",), ("text", "visual")}:
        return "both"
    return parts[0] if len(parts) == 1 else raw


def _probe_families(endpoint: str) -> tuple[str, ...]:
    """The embedding families one `km embed-probe` invocation covers."""
    return ("text", "visual") if endpoint == "both" else (endpoint,)


#: OI-519 — the D-IMPL-266 invariance sweep, the pinned instrument the visual re-pin gate runs.
#: Invoked as a SUBPROCESS (it is a standalone script with its own cache-busted httpx client,
#: pinned by D-IMPL-266; it is never re-implemented here). Its verdict is read BY KEY from the
#: JSON it writes (``batch_invariant``), never by grepping its stdout.
_INVARIANCE_SWEEP_SCRIPT = (
    Path(__file__).resolve().parents[3] / "scripts" / "embed-invariance-sweep.py"
)


def _run_invariance_sweep(model: str, dims: int | None, trials: int | None) -> dict:
    """Run the invariance sweep on ``model``; return ``{rc, batch_invariant, trials, n_requests,
    out_sha256, error}``. A TEST SEAM (monkeypatched); production runs the pinned script.

    ``trials`` None = the script's own defaults (30 per batch size × 6 sizes + 30 three-copy +
    10 adjacent = 220 requests); a smaller value is an operator choice recorded in the audit
    row, never a lowered bar (the script's cos-1.0 criterion is unchanged).
    """
    import hashlib
    import subprocess
    import tempfile

    args = [
        sys.executable,
        str(_INVARIANCE_SWEEP_SCRIPT),
        "--model",
        model,
        "--dims",
        str(dims or 0),
    ]
    per, three = 30, 30
    if trials is not None:
        per = three = int(trials)
        args += ["--trials", str(per), "--three-copy-trials", str(three)]
    n_requests = per * 6 + three + max(10, three // 3)
    with tempfile.TemporaryDirectory(prefix="km-sweep-") as td:
        out = Path(td) / "sweep.json"
        args += ["--out", str(out)]
        try:
            proc = subprocess.run(args, capture_output=True, text=True, timeout=3600, check=False)
        except Exception as exc:  # noqa: BLE001 — a sweep that cannot run is a refusal
            return {"rc": None, "batch_invariant": None, "error": type(exc).__name__}
        body: dict = {}
        sha = None
        if out.exists():
            raw = out.read_bytes()
            sha = hashlib.sha256(raw).hexdigest()
            try:
                body = json.loads(raw)
            except ValueError:
                body = {}
        inv = body.get("batch_invariant")
        return {
            "rc": proc.returncode,
            "batch_invariant": inv if isinstance(inv, bool) else None,
            "trials": {"per_size": per, "three_copy": three},
            "n_requests": n_requests,
            "sizes": body.get("sizes"),
            "three_copy": body.get("three_copy"),
            "adjacent_control": body.get("adjacent_control"),
            "out_sha256": sha,
            "stderr_tail": (proc.stderr or "")[-300:] if proc.returncode not in (0, 1) else "",
        }


@contextlib.contextmanager
def _sentinel_audit(action: str, ref: dict):
    """One ``km.audit_log`` row for a pin act, in a transaction the file write sits INSIDE.

    Yields ``{"audit_id", "database"}`` (``current_database()`` read back — the rehearsal
    quotes it). If the body raises, the row rolls back; the caller restores the old pin. A
    TEST SEAM (monkeypatched) — production writes through ``km.common.db.get_engine``.
    """
    actor = f"cli:{os.environ.get('USER', 'admin')}"
    with get_engine().begin() as conn:
        row = conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref) "
                "VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id, current_database() AS db"
            ),
            {"a": actor, "ac": action, "r": json.dumps(ref, ensure_ascii=False, default=str)},
        ).one()
        yield {"audit_id": int(row.id), "database": str(row.db)}


#: Audit actions of the two pin acts (one row per alias per act).
SENTINEL_REPIN_ACTION = "embed.sentinel_repin"
SENTINEL_STAMP_ACTION = "embed.sentinel_stamp_identity"


def _solo_cross_check(client, model: str, dims: int | None) -> tuple[list[float], float]:
    """Six independent solo embeds of the sentinel; (first vector, min pairwise cos)."""
    import numpy as np

    from km.common.llm import EMBED_SENTINEL

    v0 = client.solo_embed(EMBED_SENTINEL, model=model, dimensions=dims)
    extras = [client.solo_embed(EMBED_SENTINEL, model=model, dimensions=dims) for _ in range(5)]
    allv = np.asarray([v0, *extras], dtype=float)
    norms = np.linalg.norm(allv, axis=1)
    norms[norms == 0.0] = 1.0
    unitd = allv / norms[:, None]
    sims = unitd @ unitd.T
    return v0, float(sims[np.triu_indices(len(allv), k=1)].min())


def _cos(a: list[float], b: list[float]) -> float | None:
    """Cosine of two equal-length vectors, or None (unequal lengths / a zero vector)."""
    import math

    if len(a) != len(b) or not a:
        return None
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return None
    return sum(x * y for x, y in zip(a, b, strict=True)) / (na * nb)


def _pin_sentinel_reference(
    client,
    model: str,
    dims: int | None,
    family: str,
    *,
    reason: str,
    sweep_trials: int | None,
    min_cos_vs_old: float | None = None,
    allow_dimension_change: bool = False,
    owner_ruling: str | None = None,
) -> None:
    """THE audited pin path (OI-519): first pin, `--repin`, and `--write-reference --force`.

    Order — nothing is touched before every gate has passed:
      1. read the serve identity FRESH — the owner's STATEMENT (llm.read_serve_identity, OI-1320; no engine host);
      2. gate per arm (Fable r1 fold 6): visual — the D-IMPL-266 invariance sweep must read
         ``batch_invariant: true`` (its cos-1.0 criterion, never lowered); text — the sweep
         runs REPORT-ONLY, the gate is one sentinel-wrapped batch whose C2a pair clears the
         BASE bar;
      3. six solo embeds agree at cos ≥ 0.9999 (the pre-existing unstable-window refusal);
      4. identity EQUAL to the pin's → proceeds (``--reason`` is already mandatory) and the
         audit row + pin carry ``identity_equal: true`` (Fable r1 fold 1b: never a silent
         refusal, which pushed operators to an un-audited path); DIFFERENT → proceeds;
      5. archive the old pin (``embed_sentinel_<alias>.<YYYYmmddTHHMMSSZ>.json`` — the loader
         reads only the exact name), then ONE ``embed.sentinel_repin`` audit row and the new
         pin written INSIDE its transaction; a failure restores the old pin.
    """
    from km.common import embed_pin
    from km.common import llm as llm_mod

    path = llm_mod._sentinel_reference_path(model)
    old_doc = embed_pin.load_pin_doc(path) if path.exists() else None
    old_sha = embed_pin.file_sha256(path) if path.exists() else None
    old_ident = embed_pin.pin_identity(old_doc)
    live = llm_mod.read_serve_identity(model, client.base_url, client.api_key, fresh=True)
    if live is None:
        raise click.ClickException(
            f"{model}: serve identity NOT STATED (the endpoint -> model record; `km models state`, R-147-264) — "
            "refusing to pin a vector whose serve cannot be recorded"
        )
    if embed_pin.identity_unreadable(live):
        raise click.ClickException(
            f"{model}: identity route found but nothing readable — refusing to pin an identity "
            "that compares nothing"
        )

    sweep = _run_invariance_sweep(model, dims, sweep_trials)
    sweep["gated"] = family == "visual"
    if family == "visual" and sweep.get("batch_invariant") is not True:
        raise click.ClickException(
            f"{model}: invariance sweep NOT batch-invariant (batch_invariant="
            f"{sweep.get('batch_invariant')}, rc={sweep.get('rc')}) — refusing to re-pin "
            "(D-IMPL-266: fix the serve and re-run the sweep; the bar is never lowered)"
        )
    c2a: dict | None = None
    if family == "text":
        failures, dim = client.probe_embedding_endpoint(
            model=model, dimensions=dims, use_reference=False
        )
        c2a = {"failures": failures, "dim": dim, "bar": client._sentinel_pair_min(model)}
        if failures:
            raise click.ClickException(
                f"{model}: C2a sentinel-pair check failed on the base bar {c2a['bar']} "
                f"({failures}) — refusing to re-pin"
            )

    v0, worst = _solo_cross_check(client, model, dims)
    if worst < 0.9999:
        raise click.ClickException(
            f"endpoint unstable across 6 solo embeds (min pairwise cos {worst:.6f} < 0.9999) "
            "— refusing to pin a reference during a possibly-bad window"
        )
    # Re-read the identity AFTER the sweep + cross-check (Fable branch r1 NIT 6): the pinned
    # identity must describe the serve the vector was captured on.
    from km.common.serving import compare_serve_identity as _cmp

    live_after = llm_mod.read_serve_identity(model, client.base_url, client.api_key, fresh=True)
    moved_during, _ = _cmp(live, live_after)
    if live_after is None or embed_pin.identity_unreadable(live_after) or moved_during:
        raise click.ClickException(
            f"{model}: the serve identity moved or went unread DURING the re-pin "
            f"({moved_during or 'unread'}) — refusing; re-run once the serve is stable"
        )
    # Fable branch r2 NIT 1: PIN the post-sweep read — it describes the serve the vector was
    # captured on (and may be fuller than the first read); every audit field derives from it.
    live = live_after

    # Post-ING-1 (D), owner R-142-103 / controller D-51 D-1: the drift of THIS re-pin against the old pin, read and
    # guarded BEFORE anything is written. A dimension change REFUSES (stored vectors came from other weights; the
    # canary would otherwise pin a new dimension silently) unless the owner ruled it (`--allow-dimension-change
    # --owner-ruling <id>`, REREVIEW m1: an audited exit, never a deleted pin file); with --min-cos-vs-old F a
    # cos_vs_old_pin below F REFUSES. The four fields ride the audit row on EVERY re-pin, still-passing ones included.
    old_vec = old_doc.get("vector") if isinstance(old_doc, dict) else None
    old_vec = old_vec if isinstance(old_vec, list) and old_vec else None
    old_dim = (old_doc.get("dim") if isinstance(old_doc, dict) else None) or (
        len(old_vec) if old_vec else None
    )
    new_dim = len(v0)
    cos_vs_old = _cos([float(x) for x in v0], [float(x) for x in old_vec]) if old_vec else None
    quant_read = bool(
        old_ident
        and old_ident.get(embed_pin.QUANTIZATION_FIELD) is not None
        and live.get(embed_pin.QUANTIZATION_FIELD) is not None
    )
    dim_changed = old_dim is not None and old_dim != new_dim
    if dim_changed and not allow_dimension_change:
        raise click.ClickException(
            f"{model}: the dimension moved {old_dim} -> {new_dim} — REFUSED, nothing written: a dimension move is a "
            "weights move (D-51 D-1: STOP + one owner line; stored vectors need a re-embed). Only an owner-ruled change "
            "passes: --allow-dimension-change --owner-ruling <id>"
        )
    # REVIEW-post-ing1 m4: the act enforces D-51 D-1's weights / read-quantization guards itself (the decision tool is
    # advisory; a short sentinel cannot see a window move): a root or max_model_len READ on both sides and different,
    # or a quantization read on both sides and different, REFUSES unless the owner ruled it (--owner-ruling).
    if old_ident and not owner_ruling:
        weights_moved = [
            f
            for f in ("root", "max_model_len", embed_pin.QUANTIZATION_FIELD)
            if old_ident.get(f) is not None
            and live.get(f) is not None
            and old_ident.get(f) != live.get(f)
        ]
        if weights_moved:
            raise click.ClickException(
                f"{model}: {', '.join(weights_moved)} moved since the pin — REFUSED, nothing written: a weights or "
                "read-quantization move is STOP + one owner line (D-51 D-1; stored vectors came from other weights), "
                "never a re-pin with no ask. Only an owner-ruled re-pin passes: --owner-ruling <id>"
            )
    # REVIEW-post-ing1 m5: a NaN cos or floor never passes (`not (cos >= F)`, and the floor is finite-checked at the
    # option).
    if (
        min_cos_vs_old is not None
        and not dim_changed
        and (cos_vs_old is None or not (cos_vs_old >= min_cos_vs_old))
    ):
        raise click.ClickException(
            f"{model}: cos_vs_old_pin={cos_vs_old} below --min-cos-vs-old {min_cos_vs_old} — REFUSED, nothing "
            "written: the vectors moved more than the floor allows with no ask (R-142-103; one owner line)"
        )

    # A legacy (or absent) old pin compared NOTHING: every compared field is unread.
    from km.common.serving import SERVE_IDENTITY_COMPARED_FIELDS

    changed, unread = ({}, list(SERVE_IDENTITY_COMPARED_FIELDS))
    if old_ident is not None:
        from km.common.serving import compare_serve_identity

        changed, unread = compare_serve_identity(old_ident, live)
    identity_equal = old_ident is not None and not changed and not unread
    now = datetime.now(UTC)
    archive = None
    if old_doc is not None or path.exists():
        archive = embed_pin.archive_pin(path, model, now)
    fingerprint = client.served_model_fingerprint(model)
    repin_meta = {
        "at": now.isoformat(),
        "reason": reason,
        "identity_equal": identity_equal,
        "mode": "repin" if old_sha else "first_pin",
        "sweep_batch_invariant": sweep.get("batch_invariant"),
        "sweep_gated": sweep["gated"],
    }
    new_doc = {
        "model": model,
        "dim": len(v0),
        "vector": v0,
        embed_pin.SERVE_IDENTITY_KEY: live,
        embed_pin.LEGACY_FINGERPRINT_KEY: fingerprint,
        embed_pin.LEGACY_FINGERPRINT_KEY + "_note": embed_pin.LEGACY_FINGERPRINT_NOTE,
        "captured_at": now.isoformat(),
        "note": f"OI-116 sentinel reference; min cross-check cos {worst:.6f}",
        embed_pin.REPIN_KEY: repin_meta,
    }
    ref = {
        "alias": model,
        "family": family,
        "mode": repin_meta["mode"],
        "reason": reason,
        "identity_equal": identity_equal,
        "changed_fields": changed,
        "unread_fields": unread,
        "old_identity": embed_pin.identity_summary(old_ident),
        "new_identity": embed_pin.identity_summary(live),
        "old_sha256": old_sha,
        "archive_path": str(archive) if archive else None,
        "reference_dir": str(path.parent),
        "sweep": sweep,
        "c2a": c2a,
        "cross_check_min_cos": round(worst, 6),
        # post-ING-1 (D): the drift is readable on every re-pin (D-2m: the chain of cos_vs_old_pin per alias)
        "cos_vs_old_pin": cos_vs_old,
        "old_dim": old_dim,
        "new_dim": new_dim,
        "quantization_read": quant_read,
        "min_cos_vs_old": min_cos_vs_old,
        "allow_dimension_change": allow_dimension_change,
        "owner_ruling": owner_ruling,
    }
    try:
        # The new pin's sha goes into the row: compute it from the exact bytes first.
        body = json.dumps(new_doc, ensure_ascii=False).encode("utf-8")
        import hashlib

        ref["new_sha256"] = hashlib.sha256(body).hexdigest()
        with _sentinel_audit(SENTINEL_REPIN_ACTION, ref) as audit:
            new_sha = embed_pin.write_pin_atomic(path, new_doc)
            if new_sha != ref["new_sha256"]:  # never an `assert` (stripped under -O)
                raise RuntimeError(
                    f"{model}: written pin sha256 {new_sha} != audited {ref['new_sha256']}"
                )
    except BaseException:
        if archive is not None:
            shutil.copy2(archive, path)
            archive.unlink()  # the re-pin never happened: no archive may record it
        elif path.exists() and old_sha is None:
            path.unlink()
        raise
    llm_mod._SENTINEL_REF_CACHE.pop(model, None)
    click.echo(
        f"re-pinned {model} -> {path} (dim {len(v0)}; cos_vs_old_pin {cos_vs_old}; mode {repin_meta['mode']}; "
        "identity_equal "
        f"{identity_equal}; changed {sorted(changed)}; sweep batch_invariant "
        f"{sweep.get('batch_invariant')} gated={sweep['gated']}; archive {archive}; old sha256 "
        f"{old_sha}; new sha256 {ref['new_sha256']}; audit id {audit['audit_id']} in database "
        f"{audit['database']})"
    )


def _stamp_sentinel_identity(client, model: str, dims: int | None, *, reason: str) -> None:
    """`--stamp-identity` (Fable r1 fold 10 + r2 fold 4): write ``serve_identity`` into a pin
    whose C2b PASSES now, KEEPING its vector. Refuses on an absent pin, on any probe failure
    (re-capture a failing pin with `--repin`), on an unread live identity, and when the pin's
    identity already equals the live one (nothing to stamp). Archive + one
    ``embed.sentinel_stamp_identity`` audit row, the pin written inside its transaction."""
    from km.common import embed_pin
    from km.common import llm as llm_mod
    from km.common.serving import compare_serve_identity

    path = llm_mod._sentinel_reference_path(model)
    doc = embed_pin.load_pin_doc(path)
    if doc is None:
        raise click.ClickException(f"{model}: no pin at {path} — nothing to stamp")
    llm_mod._SENTINEL_REF_CACHE.pop(model, None)
    failures, dim = client.probe_embedding_endpoint(model=model, dimensions=dims)
    if failures:
        raise click.ClickException(
            f"{model}: the pin does not pass now ({failures}) — `--stamp-identity` keeps the "
            'vector and is only for a PASSING pin; re-capture with `--repin --min-cos-vs-old <floor> --reason "<why>"` '
            "(the floor from scripts/s142/embed_pin_decide.py)"
        )
    live = llm_mod.read_serve_identity(model, client.base_url, client.api_key, fresh=True)
    if live is None:
        raise click.ClickException(
            f"{model}: serve identity NOT STATED (`km models state`, R-147-264) — nothing to stamp"
        )
    if embed_pin.identity_unreadable(live):
        raise click.ClickException(
            f"{model}: identity route found but nothing readable — refusing to stamp an identity "
            "that compares nothing"
        )
    old_ident = embed_pin.pin_identity(doc)
    changed, unread = compare_serve_identity(old_ident, live) if old_ident else ({}, [])
    if old_ident is not None and not changed and not unread:
        raise click.ClickException(
            f"{model}: the pin's serve_identity already equals the live serve — nothing to stamp"
        )
    now = datetime.now(UTC)
    old_sha = embed_pin.file_sha256(path)
    archive = embed_pin.archive_pin(path, model, now)
    new_doc = dict(doc)
    new_doc[embed_pin.SERVE_IDENTITY_KEY] = live
    if embed_pin.LEGACY_FINGERPRINT_KEY in new_doc:
        new_doc[embed_pin.LEGACY_FINGERPRINT_KEY + "_note"] = embed_pin.LEGACY_FINGERPRINT_NOTE
    new_doc[embed_pin.REPIN_KEY] = {
        "at": now.isoformat(),
        "reason": reason,
        "mode": "stamp_identity",
        "identity_equal": False,
        "vector_kept": True,
    }
    body = json.dumps(new_doc, ensure_ascii=False).encode("utf-8")
    import hashlib

    ref = {
        "alias": model,
        "mode": "stamp_identity",
        "reason": reason,
        "vector_kept": True,
        "probe": {"failures": failures, "dim": dim},
        "changed_fields": changed,
        "unread_fields": unread,
        "old_identity": embed_pin.identity_summary(old_ident),
        "new_identity": embed_pin.identity_summary(live),
        "old_sha256": old_sha,
        "new_sha256": hashlib.sha256(body).hexdigest(),
        "archive_path": str(archive),
        "reference_dir": str(path.parent),
    }
    try:
        with _sentinel_audit(SENTINEL_STAMP_ACTION, ref) as audit:
            embed_pin.write_pin_atomic(path, new_doc)
    except BaseException:
        shutil.copy2(archive, path)
        archive.unlink()  # the stamp never happened: no archive may record it
        raise
    llm_mod._SENTINEL_REF_CACHE.pop(model, None)
    click.echo(
        f"stamped serve_identity on {model} -> {path} (vector kept; was "
        f"{'absent' if old_ident is None else 'moved: ' + ', '.join(sorted(changed))}; archive "
        f"{archive}; old sha256 {old_sha}; new sha256 {ref['new_sha256']}; audit id "
        f"{audit['audit_id']} in database {audit['database']})"
    )


def _probe_identity_detail(
    client, model: str, failures: list[dict], pin_cache: dict[str, dict | None]
) -> dict:
    """The serve-identity keys one canary row's ``detail`` carries (OI-519 row 2, r2 fold 4).

    * a C2b (``sentinel_reference``) miss → ``serve_identity_check`` (+ ``serve_changed`` on
      the changed verdict) — STILL a failure in every branch;
    * a PASS whose pin identity no longer matches a READ field → ``serve_identity_stale``;
    * anything else → nothing.
    The live identity is read through the TTL-cached reader (at most one read per
    ``SERVE_IDENTITY_TTL_S`` per alias per process, bounded per-hop timeout) and ONLY when the
    pin carries an identity — a legacy pin needs no read. The pin doc is read once per process.
    """
    from km.common import embed_pin
    from km.common import llm as llm_mod

    checks = {f.get("check") for f in failures}
    # Classify ONLY when C2b is the SOLE failure (the `_integrity_message` rule): a row that also
    # fails C2a/C1/C3 is a slot-corruption event and must never be told to re-pin.
    miss = checks == {embed_pin.REFERENCE_CHECK}
    if failures and not miss:
        return {}
    if model not in pin_cache:
        pin_cache[model] = embed_pin.pin_identity(
            embed_pin.load_pin_doc(llm_mod._sentinel_reference_path(model))
        )
    pinned = pin_cache[model]
    if miss and pinned is None:
        return embed_pin.failure_detail(embed_pin.classify_reference_miss(None, None))
    if pinned is None:
        return {}
    live = llm_mod.read_serve_identity(model, client.base_url, client.api_key)
    if miss:
        detail = embed_pin.failure_detail(embed_pin.classify_reference_miss(pinned, live))
        dimf = next((f for f in failures if f.get("reason") == "dimension_changed"), None)
        if (
            dimf is not None
        ):  # post-ING-1 (D): a dimension move is a weights move — STOP-OWNER, never REPIN-DUE
            detail["dimension_changed"] = [dimf.get("pinned_dim"), dimf.get("live_dim")]
        return detail
    return embed_pin.pass_detail(pinned, live)


@cli.command("embed-probe")
@click.option(
    "--endpoint",
    type=click.Choice(["text", "visual", "both"]),
    default=_default_probe_endpoint,
    show_default="both (override with KM_EMBED_PROBE_FAMILIES)",
)
@click.option(
    "--trials",
    type=int,
    # Callable default so the km-embed-probe.timer can set trials via KM_EMBED_PROBE_TRIALS
    # in its EnvironmentFile — the ExecStart stays a bare `km embed-probe` with no
    # value-taking option (deploy/systemd resolver does not consume option values).
    default=lambda: int(os.environ.get("KM_EMBED_PROBE_TRIALS", "25")),
)
@click.option(
    "--selftest/--no-selftest", default=False, help="Prove the detector is live (fails closed)."
)
@click.option(
    "--write-reference",
    "write_reference",
    is_flag=True,
    help="First pin of the sentinel reference (an existing pin needs --force = --repin).",
)
@click.option("--force", is_flag=True, help="With --write-reference: re-pin (same as --repin).")
@click.option(
    "--repin",
    is_flag=True,
    help="Re-capture the pin through the audited, swept path (OI-519). Needs --reason.",
)
@click.option(
    "--stamp-identity",
    "stamp_identity",
    is_flag=True,
    help="Write the stated serve identity into a PASSING pin, keeping its vector. Needs --reason.",
)
@click.option("--reason", default=None, help="Why (mandatory on every pin write; audited).")
@click.option(
    "--min-cos-vs-old",
    "min_cos_vs_old",
    type=click.FloatRange(min=0.0, max=1.0, min_open=True),
    default=None,
    help="Re-pin floor (post-ING-1 (D), R-142-103): refuse when the new vector's cos against the OLD pin is below it. "
    "REQUIRED on a --repin over an existing pin unless --owner-ruling names the ruling (scripts/s142/"
    "embed_pin_decide.py prints the value).",
)
@click.option(
    "--allow-dimension-change",
    is_flag=True,
    help="An OWNER-RULED dimension move (needs --owner-ruling); otherwise a dimension move refuses.",
)
@click.option(
    "--owner-ruling",
    "owner_ruling",
    default=None,
    help="The owner ruling id for a ruled re-pin act.",
)
@click.option(
    "--reference-dir",
    "reference_dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Read/write pins in this directory instead of src/km/common/data (rehearsal seam).",
)
@click.option(
    "--sweep-trials",
    "sweep_trials",
    type=click.IntRange(min=1),
    default=None,
    help="Invariance-sweep trials per batch size (default: the script's 30; recorded).",
)
@click.option(
    "--require-served",
    "require_served",
    is_flag=True,
    help="Point-of-use guard: an UNSERVED endpoint exits 1 (default: recorded, exit 0 — R-142-104 (4)).",
)
def embed_probe_cmd(
    endpoint: str,
    trials: int,
    selftest: bool,
    write_reference: bool,
    force: bool,
    repin: bool,
    stamp_identity: bool,
    reason: str | None,
    reference_dir: Path | None,
    sweep_trials: int | None,
    min_cos_vs_old: float | None,
    allow_dimension_change: bool,
    owner_ruling: str | None,
    require_served: bool,
) -> None:
    """Standing embedding-serving canary (OI-116).

    Embeds a sentinel-wrapped known-answer batch `--trials` times against the
    phase-resolved endpoint of EVERY selected family (default: both text and visual —
    OI-180), records every trial to km.embed_probe, and exits nonzero on any integrity
    failure (a wrong answer: drift, identity, dimension) or a transport failure that is not
    an availability error. A pre-walk pre-flight and a 15-minute timer during the walk.

    R-142-104 (4): an UNSERVED endpoint (no served engine answered:
    `km.common.embed_health.canary_row_unavailable` on the recorded row — a dispatcher
    admission refusal, a connection/timeout error, or HTTP 404/408/409/429/500/502/503/504)
    is the owner's normal dev state, never a failure. Its row is still recorded, with
    `detail.unserved = true`; the family stops; the command exits 0 for it. Only an error
    before the family's FIRST answer is unserved: once any request of any of its trials has
    answered, a later error is a scored `transport_after_served` failure (exit 1) and the
    family stops (OI-180: down, not flaky). The ledger readers count such an alias as
    recovered once its newest row found no answering endpoint (an owner takedown). A
    point-of-use guard that NEEDS the endpoint passes `--require-served`, which turns an
    unserved family into exit 1.
    `--selftest` feeds a synthetic corrupted response through the REAL detector and must
    fail (proves the running binary contains the check).

    PIN ACTS (OI-519) — every one needs `--reason` and writes one km.audit_log row:
    `--write-reference` makes a FIRST pin (an existing pin refuses without `--force`, and
    `--write-reference --force` IS `--repin`); `--repin` re-captures through the invariance
    sweep gate and archives the old pin; `--stamp-identity` records the stated serve identity
    on a PASSING pin and keeps its vector. A C2b miss on a pin carrying a serve identity is
    classified on the failure row (serve changed / no readable change / legacy pin).
    """
    from km.common import embed_health, embed_pin
    from km.common import llm as llm_mod
    from km.common.config import embed_text_model, embed_visual_model
    from km.common.llm import DEFAULT_PROBE_FILLER, _check_embed_response, canary_request_count
    from km.ingest.embed import visual_dim

    acts = [
        a
        for a, on in (
            ("--write-reference", write_reference),
            ("--repin", repin),
            ("--stamp-identity", stamp_identity),
            ("--selftest", selftest),
        )
        if on
    ]
    if len(acts) > 1:
        raise click.UsageError(f"{' and '.join(acts)} are mutually exclusive")
    if force and not write_reference:
        raise click.UsageError("--force only applies to --write-reference")
    if (repin or (write_reference and force)) and endpoint == "both":
        # A re-pin replaces a vector: it names ONE family, never inherits the canary's `both`
        # default (a bare `--repin` would otherwise re-capture a good text baseline too).
        raise click.UsageError(
            "a re-pin names ONE family: pass --endpoint text or --endpoint visual"
        )
    pin_act = write_reference or repin or stamp_identity
    if pin_act and not (reason and reason.strip()):
        raise click.UsageError(
            f'{acts[0]} needs --reason "<why>" (every pin write is audited — OI-519)'
        )
    if owner_ruling is not None and not re.fullmatch(r"R-\d+[a-z]?-\d+", owner_ruling.strip()):
        raise click.UsageError(
            f"--owner-ruling {owner_ruling!r} is not a ruling id (R-<session>-<n>)"
        )
    if allow_dimension_change and not owner_ruling:
        raise click.UsageError(
            "--allow-dimension-change needs --owner-ruling <id> (an owner-ruled move only)"
        )
    if min_cos_vs_old is not None and not math.isfinite(min_cos_vs_old):
        # REVIEW-post-ing1 m5: click's FloatRange lets NaN through (every comparison is False)
        raise click.UsageError(
            f"--min-cos-vs-old {min_cos_vs_old} must be a finite number in (0, 1]"
        )
    if (min_cos_vs_old is not None or allow_dimension_change) and not (
        repin or (write_reference and force)
    ):
        raise click.UsageError("--min-cos-vs-old / --allow-dimension-change apply to a re-pin only")
    if reference_dir is not None:
        llm_mod._SENTINEL_REFERENCE_DIR = Path(reference_dir)
        llm_mod._SENTINEL_REF_CACHE.clear()

    cfg = load_config()

    if selftest:
        # No endpoint needed: exercise the real detector with responses that MUST fail. If an
        # arm ever returns clean, the deployed detector is broken — fail closed regardless.
        # Arm "sentinels" (the canary's shape): a disagreeing sentinel pair. Its two inputs
        # are a 0.9 text_sim pair that C3 exempts, so it trips ONLY sentinel_pair.
        sentinel_arm = _check_embed_response(
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [[1.0, 0.0, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0]],
            ["distinct-a", "distinct-b"],
            reference=None,
        )
        # Arm "sentinel_free" (the PRODUCTION text shape since R-122-38: no sentinels, C1 + C3
        # per request): two UNRELATED inputs sharing a vector (C3) and one non-unit vector (C1).
        free_inputs = [
            "selftest: an unrelated paragraph about river floods",
            "0123456789 quarterly totals",
            "selftest: a third input",
        ]
        free_arm = _check_embed_response(
            None,
            None,
            [[1.0, 0.0, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0], [0.0, 0.0, 0.5, 0.0]],
            free_inputs,
            reference=None,
        )
        failures = [{**f, "arm": "sentinels"} for f in sentinel_arm] + [
            {**f, "arm": "sentinel_free"} for f in free_arm
        ]
        # `passed=False` records that the probe did NOT pass (it detected the injected
        # corruption) — the intended, fail-closed selftest outcome. An EMPTY arm would mean
        # the deployed detector is broken; either way we exit nonzero, so a selftest can
        # never be mistaken for a healthy endpoint.
        embed_health.record_event(
            model="selftest",
            kind="selftest",
            passed=False,
            n_inputs=2 + len(free_inputs),
            checks=failures,
            detail={
                "note": "synthetic corrupted responses through _check_embed_response",
                "arms": ["sentinels", "sentinel_free"],
            },
        )
        if sentinel_arm and free_arm:
            click.echo(f"embed-probe --selftest: detector LIVE, correctly flagged {failures}")
        else:
            blind = [
                arm
                for arm, got in (("sentinels", sentinel_arm), ("sentinel_free", free_arm))
                if not got
            ]
            click.echo(
                "embed-probe --selftest: DETECTOR BROKEN — synthetic corruption not flagged "
                f"in arm(s) {blind}"
            )
        sys.exit(1)

    families = _probe_families(endpoint)
    client = _build_llm_client(cfg)

    def _model_and_dims(family: str) -> tuple[str, int | None]:
        if family == "text":
            return embed_text_model(cfg), None
        return embed_visual_model(cfg), visual_dim(cfg.toml)

    if write_reference or repin:
        # Manual operation: a ClickException here aborts the whole command rather than being
        # collected, so a refusal on the first family is loud and nothing half-writes.
        # `--write-reference` without `--force` refuses an EXISTING pin for every family
        # BEFORE any family is touched; `--write-reference --force` IS `--repin` (OI-519: no
        # un-audited escape hatch remains).
        if write_reference and not force:
            for family in families:
                model, _ = _model_and_dims(family)
                existing = llm_mod._sentinel_reference_path(model)
                if existing.exists():
                    raise click.ClickException(
                        f"reference already exists: {existing} — pass --force (= --repin: "
                        "swept, archived, audited) to overwrite (never pin a reference "
                        "captured during a bad window)"
                    )
        for family in families:
            model, dims = _model_and_dims(family)
            # REREVIEW m8: a re-pin over an EXISTING pin states its floor (or the owner's ruling); the guards' text
            # routes here through scripts/s142/embed_pin_decide.py, which prints the floor.
            if (
                llm_mod._sentinel_reference_path(model).exists()
                and min_cos_vs_old is None
                and not owner_ruling
            ):
                raise click.UsageError(
                    f"{model}: a re-pin over an existing pin needs --min-cos-vs-old <floor> (run "
                    "scripts/s142/embed_pin_decide.py) or --owner-ruling <id>"
                )
            _pin_sentinel_reference(
                client,
                model,
                dims,
                family,
                reason=str(reason),
                sweep_trials=sweep_trials,
                min_cos_vs_old=min_cos_vs_old,
                allow_dimension_change=allow_dimension_change,
                owner_ruling=owner_ruling,
            )
        return
    if stamp_identity:
        for family in families:
            model, dims = _model_and_dims(family)
            _stamp_sentinel_identity(client, model, dims, reason=str(reason))
        return

    n_failed_total = 0
    errors: list[BaseException] = []
    unserved_families: list[str] = []
    pin_cache: dict[str, dict | None] = {}
    for family in families:
        model, dims = _model_and_dims(family)
        n_failed = 0
        attempted = 0
        unserved_at: tuple[int, str] | None = None
        # Re-review MINOR-1: per FAMILY, set once any trial's call returns (some request answered).
        family_answered = False
        for t in range(trials):
            attempted += 1
            try:
                # Review MAJOR-1: an error AFTER a request answered is a scored failure of a
                # served endpoint (kept with the trial's earlier failures), never "unserved";
                # MINOR-1: an answer on an EARLIER trial of this family counts too. Only an error
                # before the family's first answer reaches the arm below.
                failures, dim = client.probe_embedding_endpoint(
                    model=model,
                    dimensions=dims,
                    served_errors_as_failures=True,
                    already_answered=family_answered,
                )
                family_answered = True
            except Exception as exc:  # noqa: BLE001 — every hard failure must leave a row
                # OI-180(a): a gateway HTTP 500 used to escape BEFORE any km.embed_probe
                # insert, so a HARD endpoint failure scored as "nothing happened" while a
                # SOFT integrity failure scored FAIL — exactly backwards, and `km status`'s
                # only guard needed a full 24 h of total silence to fire. Record first, and
                # stop this family's remaining trials: the endpoint is down, not flaky.
                checks = [
                    {
                        "check": "transport",
                        "error_type": type(exc).__name__,
                        "error": str(exc)[:500],
                    }
                ]
                detail: dict[str, Any] = {
                    "trial": t,
                    "dim": None,
                    "endpoint": family,
                    "hard_failure": True,
                }
                # R-142-104 (4): classify THE ROW BEING RECORDED with the readers' own
                # predicate, so this exit code and every ledger reader agree by construction.
                # An unserved endpoint is recorded and disclosed, never failed or raised.
                unserved = embed_health.canary_row_unavailable("canary", False, checks, detail)
                if unserved:
                    detail["unserved"] = True
                embed_health.record_event(
                    model=model,
                    kind="canary",
                    passed=False,
                    n_inputs=len(DEFAULT_PROBE_FILLER),
                    checks=checks,
                    detail=detail,
                )
                if unserved:
                    unserved_at = (t, type(exc).__name__)
                    click.echo(
                        f"{family} trial {t}: NOT SERVED {type(exc).__name__}: {exc}", err=True
                    )
                    break
                n_failed += 1
                errors.append(exc)
                click.echo(f"{family} trial {t}: HARD FAIL {type(exc).__name__}: {exc}", err=True)
                break
            passed = not failures
            # OI-519 row 2: the CALLER classifies (``_check_embed_response`` stays pure).
            identity_detail = _probe_identity_detail(client, model, failures, pin_cache)
            embed_health.record_event(
                model=model,
                kind="canary",
                passed=passed,
                n_inputs=len(DEFAULT_PROBE_FILLER),
                checks=failures,
                detail={
                    "trial": t,
                    "dim": dim,
                    "endpoint": family,
                    # Plan EMBEDCAP ROW 1 part A: the fillers go as this many serial requests
                    # (sentinel + payload + sentinel each); n_inputs stays the fillers checked.
                    "requests": canary_request_count(cfg),
                    **identity_detail,
                },
            )
            if not passed:
                n_failed += 1
                click.echo(f"{family} trial {t}: FAIL {failures}", err=True)
                note = embed_pin.reference_miss_message(model, identity_detail)
                if note:
                    click.echo(f"{family} trial {t}: {note}", err=True)
            elif identity_detail.get("serve_identity_stale"):
                click.echo(
                    embed_pin.stale_message(model, identity_detail["serve_identity_stale"]),
                    err=True,
                )
            if any(f.get("check") == "transport_after_served" for f in failures):
                # Review MINOR-2 (OI-180): the served endpoint stopped answering — down, not
                # flaky. Stop this family as the hard-failure arm does; the rest are NOT ATTEMPTED.
                break
        # Count against trials ATTEMPTED, not requested: a hard failure aborts the family's
        # remaining trials, and reporting them as clean would invent passes that never ran.
        if unserved_at is None:
            summary = (
                f"embed-probe {model} [{family}]: {attempted - n_failed}/{attempted} attempted "
                f"clean ({n_failed} failed)"
            )
            if attempted < trials:
                summary += (
                    f"; {trials - attempted} of {trials} trial(s) NOT ATTEMPTED "
                    "(hard failure aborted this family)"
                )
        else:
            # R-142-104 (4): the unserved trial is neither clean nor failed — it is not scored.
            scored = attempted - 1
            head = (
                f"{scored - n_failed}/{scored} scored clean ({n_failed} failed)"
                if scored
                else "0 scored"
            )
            summary = (
                f"embed-probe {model} [{family}]: {head}; NOT SERVED at trial {unserved_at[0]} "
                f"({unserved_at[1]}; recorded, not a failure — R-142-104 (4))"
            )
            if attempted < trials:
                summary += f"; {trials - attempted} of {trials} trial(s) NOT ATTEMPTED"
            unserved_families.append(family)
        click.echo(summary)
        n_failed_total += n_failed

    if errors:
        # Re-raised only AFTER every family has been probed (OI-180): a dead text endpoint
        # must not silence the visual family, which went unprobed for ~28 h precisely because
        # one code path owned both. The ledger rows are already committed, so this traceback
        # is journal diagnostics — no longer the only evidence that anything happened.
        raise errors[0]
    if n_failed_total:
        sys.exit(1)
    if unserved_families and require_served:
        click.echo(
            f"embed-probe: --require-served and {', '.join(unserved_families)} NOT SERVED",
            err=True,
        )
        sys.exit(1)


@cli.command("embed-dup-scan")
@click.option(
    "--target",
    "targets",
    multiple=True,
    type=click.Choice(["entities", "chunks", "chunks_visual", "all"]),
    default=("all",),
    show_default=True,
    help="Which stored vectors to scan (repeatable).",
)
@click.option("--top", type=int, default=None, help="Groups printed/stored per target.")
@click.option(
    "--warn-groups",
    type=int,
    default=None,
    help="Override [embeddings] dup_scan_warn_groups for this run.",
)
@click.option(
    "--record/--no-record",
    default=None,
    help="Persist the summary to km.embed_probe (full-coverage runs only).",
)
@click.option("--json", "as_json", is_flag=True, help="Emit the summary as JSON.")
def embed_dup_scan_cmd(
    targets: tuple[str, ...],
    top: int | None,
    warn_groups: int | None,
    record: bool | None,
    as_json: bool,
) -> None:
    """Cross-request embedding-duplicate scan (OI-125). READ-ONLY, no model call.

    Groups the stored vectors by `md5(<vector>::text)` and reports every group with more
    than one member. The OI-116 in-request canary is all-pairs but INTRA-BATCH ONLY, so it
    is structurally blind to the dominant shape of the embedding-serving fault: one
    corrupted slot per request, converging on a handful of constant "attractor" vectors, so
    the duplicates land in different requests on different days.

    Two numbers per target, and only the second one is actionable:

    \b
      raw            — every group of rows sharing a vector
      distinct-input — groups whose members had DIFFERENT source input

    Identical inputs may legitimately produce identical vectors (the C3 near-twin lesson,
    D-IMPL-120), which is why the filtered number is the one compared against
    `[embeddings] dup_scan_warn_groups` and surfaced on `km status`. Two further demotion
    passes remove the false positives the input KEY cannot:

    \b
      visual arm — the input is a FILE, so a content-hash pass demotes groups whose distinct
                   `image_path`s hold byte-identical images (recurring page figures);
                   then (R-142-104 (2)) a decoded-content pass over EVERY distinct path
                   demotes groups that are one uniform colour (blank crops/pages at any
                   size) or pixel-identical after decode. Crop/resize variants of a real
                   image, and any genuinely different images, still count.
      text arms  — OI-184: a group whose sampled members' source texts are IDENTICAL AFTER
                   NORMALIZATION (whitespace/case/Unicode form; character-trigram similarity
                   1.0) is reported as `near-twin` and stops scoring. That is the same
                   document ingested in two formats, not a collapse.

    Merely HIGH similarity never exempts anything. `[embeddings]
    dup_scan_near_twin_similarity` (default 1.0, clamped to ≥ 0.9) widens only the REPORTING
    label: groups between it and 1.0 print as `near-twin-labelled` and KEEP counting toward
    the warn threshold. Two identical vectors over inputs that disagree on a number is the
    OI-118 signature, not a twin — a 167-char pair differing only in `5 минут` vs `8 минут`
    scores 0.962 and must still FAIL.

    Exits 1 when any target breaches the threshold, so a timer can alert on it.

    `--warn-groups` changes THIS run's exit code and the `checks` it records; `km status`
    always re-evaluates the persisted summary against km.toml, so an ad-hoc override here
    can never move the configured alerting posture.

    RECORDING REQUIRES FULL COVERAGE. A partial run's summary would replace the latest one
    and reset `km status`'s staleness clock for targets it never looked at — masking. So a
    `--target` subset is scan-only: it refuses to run with an explicit `--record`, and
    silently does not record otherwise.

    DEPLOY: the run-time cadence (fold into km-embed-probe.timer's script, or a separate
    slower timer) is a deploy-checklist decision and is NOT wired here. Until it is,
    `km status` reports this line as "never run"/"stale" — deliberately, per OI-29.
    """
    from km.common import embed_dupscan as ds

    cfg = load_config()
    keys = None if "all" in targets else list(targets)
    full_coverage = keys is None or set(keys) >= set(ds.TARGETS)
    if not full_coverage and record:
        raise click.ClickException(
            "--record needs FULL target coverage: a partial summary replaces the latest one "
            "and resets `km status`'s staleness clock for the targets it never scanned. "
            "Re-run without --target (or with every target) to record; drop --record to scan "
            "a subset ad hoc."
        )
    # default (None) = record on a full run, never on a subset.
    record = full_coverage and (True if record is None else bool(record))
    threshold = ds.warn_threshold(cfg.toml) if warn_groups is None else int(warn_groups)
    top_n = ds.DEFAULT_TOP if top is None else int(top)
    twin_sim = ds.near_twin_threshold(cfg.toml)

    engine = get_engine()  # worker role — 1 connection from D-IMPL-69's reserve term
    with engine.connect() as conn:
        results = ds.scan_all(conn, keys, cfg.paths.get("derived"), near_twin_similarity=twin_sim)

    summaries = [r.summary(top=top_n) for r in results]
    flagged = [r for r in results if r.flagged(threshold)]

    if record:
        # The scan is model-free, so there is no endpoint to name; record the model this
        # corpus's TEXT vectors are supposed to come from, for trend-joining with the
        # canary rows. Never let a config problem sink the scan itself.
        try:
            from km.common.config import embed_text_model

            model = embed_text_model(cfg)
        except Exception:  # noqa: BLE001 — telemetry naming, not a pipeline step
            model = "unknown"
        ds.record_scan(results, model=model, threshold=threshold, top=top_n)

    if as_json:
        click.echo(json.dumps({"threshold": threshold, "targets": summaries}, ensure_ascii=False))
    else:
        click.echo(f"embed-dup-scan (OI-125 cross-request detector; warn > {threshold} groups)")
        for r, s in zip(results, summaries, strict=True):
            mark = "FLAG" if r.flagged(threshold) else "ok"
            click.echo(
                f"  [{mark}] {r.target}: {r.n_rows} rows, "
                f"raw {r.n_groups} group(s)/{r.n_members} member(s) (largest {r.largest_group}); "
                f"distinct-input {r.n_groups_distinct}/{r.n_members_distinct} "
                f"(largest {r.largest_group_distinct})"
            )
            if r.n_groups_demoted:
                click.echo(
                    f"         visual groups demoted as identical-content: {r.n_groups_demoted} "
                    "(distinct image_paths, byte-identical files)"
                )
            if r.n_groups_uniform or r.n_groups_pixel_identical:
                click.echo(
                    "         visual groups demoted after decode: "
                    f"{r.n_groups_uniform} uniform-colour, "
                    f"{r.n_groups_pixel_identical} pixel-identical (every distinct input "
                    "decoded; R-142-104)"
                )
            if r.n_groups_near_twin_exempt:
                click.echo(
                    "         text groups demoted as near-twins: "
                    f"{r.n_groups_near_twin_exempt} (identical after normalization; OI-184)"
                )
            if r.n_groups_near_twin > r.n_groups_near_twin_exempt:
                click.echo(
                    "         text groups near-twin-LABELLED but STILL COUNTED: "
                    f"{r.n_groups_near_twin - r.n_groups_near_twin_exempt} "
                    f"(similarity ≥ {twin_sim:.2f} but < 1.0 — widening the label never "
                    "exempts; OI-184)"
                )
            for g in s["top"]:
                if g["demoted"]:
                    kind = "demoted-identical-content"
                elif g.get("decoded_demotion") == "uniform":
                    kind = "demoted-uniform-colour"
                elif g.get("decoded_demotion") == "pixel_identical":
                    kind = "demoted-pixel-identical"
                elif g.get("near_twin_exempt"):
                    kind = "near-twin"
                elif g.get("near_twin"):
                    kind = "near-twin-labelled-STILL-COUNTED"
                elif g["n_distinct_inputs"] > 1:
                    kind = "DISTINCT-INPUT"
                else:
                    kind = "identical-input"
                click.echo(
                    f"        {g['vhash'][:12]}… n={g['n_members']} "
                    f"inputs={g['n_distinct_inputs']} [{kind}] "
                    f"{', '.join(x for x in g['labels'] if x)}"
                )
        if record:
            click.echo("  recorded: km.embed_probe kind=dup_scan")
        elif full_coverage:
            click.echo("  recorded: no (--no-record)")
        else:
            click.echo("  recorded: no (partial --target run — recording needs full coverage)")

    if flagged:
        sys.exit(1)


@cli.command("budget-sample")
def budget_sample_cmd() -> None:
    """Sample the connection + worker-memory budget into km.audit_log (OI-120).

    Writes ONE row (action='budget_sample') carrying live pg_stat_activity counts, the worker
    slice's cgroup memory.current/peak/events, and per-unit MemoryPeak. Timer-driven every 5 min
    during the walk, this is the persisted instrument that makes the NEXT connection/memory budget
    re-derivation evidence-based rather than arithmetic (OI-29: read persisted state, not metrics).
    """
    import json as _json

    cfg = load_config()
    engine = get_engine()  # worker role — 1 connection from D-IMPL-69's reserve term
    with engine.connect() as conn:
        sample = _collect_budget_sample(
            conn,
            systemctl_runner=_default_systemctl_runner,
            cgroup_dir=_WORKER_SLICE_CGROUP,
            toml=cfg.toml,
        )
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref)"
                " VALUES (:actor, :action, CAST(:ref AS jsonb))"
            ),
            {
                "actor": sample["actor"],
                "action": sample["action"],
                "ref": _json.dumps(sample["ref"]),
            },
        )
        conn.commit()
    ref = sample["ref"]
    click.echo(
        f"budget-sample: {ref['conns_km']} km conns / {ref['budget_total']} worst-case"
        f" / {ref['max_connections']} max; slice peak {_fmt_bytes(ref['slice_memory_peak'])}"
        f" (oom_kill={ref['memory_events_oom_kill']}, active_units={ref['active_worker_units']})"
    )


@cli.command("host-probe")
@click.option("--once", is_flag=True, help="single scrape, print and exit (no audit row)")
def host_probe(once: bool) -> None:
    """VERIFIER for the dispatcher's tally: assert running <= cap and queue depth 0, PER ENGINE.

    Never gates anything. It answers one question — was our tally right? — because extract
    fan-out once silently ran at K=2 for a whole 125-document walk while every config said 4.
    Its independence is the point: the dispatcher counts what IT admitted, this reads what the
    ENGINE says it is running, and only a comparison of the two can catch a tally that drifted
    (a ticket leaked, a client that never presented, a request we did not issue).

    The unit is the ENGINE (owner ruling 2026-08-23, item 4 = A; D-IMPL-216). Two engines on
    one GPU each at 8 is 16 in flight and is CORRECT — the retired per-GPU sum is what filed
    the OI-155 false breach. GPU totals are still printed and persisted, as CONTEXT, with no
    judgement attached to them.

    Alerts only on a SUSTAINED queue: a single non-zero `waiting` sample is the accepted
    transient of a self-limiting admission loop, not a fault.
    """
    import httpx

    from km.common.hostprobe import engine_breach, probe_engines, sustained_breach
    from km.dispatch.config import load_dispatch

    cfg = load_config()
    from km.common import modelmap as _mm

    hosts = cfg.toml.get("hosts", {}) or {}
    urls = {
        # A bare host:port gets http:// (the on-prem LAN form — Sparks historically, now
        # gpu-host.local); an entry that already carries a scheme (e.g. the cloud phase's
        # https://... proxy URLs, R15) is used verbatim.
        alias: hostport if hostport.startswith(("http://", "https://")) else f"http://{hostport}"
        for alias, hostport in (hosts.get("urls") or {}).items()
        # OI-1320 / R-147-285 Q1: only the endpoints the administrator permits a host check for.
        if _mm.host_reads_allowed(cfg, alias)
    }
    if not urls:
        # OI-1320 (owner R-147-263; R-147-285 Q1): reading an engine host's /metrics is an OPTIONAL check, made only for
        # an endpoint the administrator permits ([models].engine_reads = "allowed" + a [models.host_checks] row). None
        # permitted (the default): nothing is read; the timer's run records that, so the health check reads "off by
        # setting", never a stale or missing probe.
        click.echo(
            "host-probe: no engine host check is permitted ([models].engine_reads / [models.host_checks]) — nothing "
            "read, nothing verified (R-147-263)"
        )
        if not once:
            with get_engine().begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO km.audit_log (actor, action, ref) "
                        "VALUES ('system:host-probe', 'host_probe.run', CAST(:ref AS jsonb))"
                    ),
                    {"ref": json.dumps({"engines": {}, "gpus": {}, "host_reads": "off"})},
                )
        return

    # THE SAME CONFIG THE DISPATCHER ADMITTED AGAINST, resolved by the same loader: post-ING-1 (A) the
    # serve-arrangement record (the owner's stated --max-num-seqs) for a seq-capped engine, else an
    # explicit [dispatch.engines].cap, else the engine's GPU row in [hosts.ceilings], else 8. This probe
    # never sets or reloads a cap (A-4).
    # Deriving the cap here by hand is exactly the second-tally defect this whole task removes.
    # Engines the current phase does not serve are absent — a scrape reaching one is reported
    # with cap `-` and never judged.
    #
    # ⚠ Scope note (Task 5 review): the dispatcher's START-UP identity check covers only the
    # engines that were reachable at start-up, and a later recovery re-probe DISCARDS identity
    # rather than re-verifying it. So an engine that came back as a different model, or with a
    # different --max-num-seqs, is not caught there. This probe is the independent check that
    # can notice: it reads the engine's own counters every poll, whatever the engine became.
    #
    # A VERIFIER MUST NEVER RAISE — including on the config it shares with the thing it
    # verifies. `load_dispatch` validates ([dispatch.engines] capability/floor/placement) and
    # raises ValueError on a bad table; that is right for the dispatcher, which must refuse to
    # admit against a config nobody can read, and exactly wrong here: the one error that takes
    # the dispatcher down would also take down the instrument that says so. So a failure
    # degrades to NO CAPS — every engine is listed and reported, none is judged (the same
    # posture as an engine this phase does not serve) — and the reason is printed.
    try:
        caps = {name: spec.cap for name, spec in load_dispatch(cfg).engines.items()}
    except Exception as exc:  # noqa: BLE001 - a verifier degrades, never fails
        caps = {}
        click.echo(
            f"host-probe: [dispatch] config unreadable ({type(exc).__name__}: {exc}) — "
            "reporting every engine UNJUDGED (cap '-'). Fix km.toml, or the serve-arrangement record "
            "(`km serve-arrangement show`; the dispatcher starts on the km.toml fallback over a malformed "
            "record and alerts).",
            err=True,
        )
    host_map = hosts.get("map") or {}

    with httpx.Client() as client:
        # OI-656: an engine behind two aliases (R-130-20's embed phase pairs) is keyed once, to
        # the alias the dispatcher admits against, so its cap judges it.
        loads = probe_engines(urls, client=client, prefer=caps)

    breached = set(engine_breach(loads, caps))
    engines: dict[str, dict] = {}
    gpus: dict[str, dict] = {}
    for alias in sorted(loads):
        load = loads[alias]
        gpu = host_map.get(alias, "unknown")
        engines[alias] = {
            "gpu": gpu,
            "running": load.running,
            "waiting": load.waiting,
            "cap": caps.get(alias),
            "over_cap": alias in breached,
            # R-122-16 signal 1: the engine's own generation-token counter (None = the serve
            # exposed none). Report-only; read by the drain watcher's ENGINE-GENERATING line.
            "gen_tokens_total": load.gen_tokens_total,
        }
        agg = gpus.setdefault(gpu, {"running": 0, "waiting": 0})
        agg["running"] += load.running
        agg["waiting"] += load.waiting

    for alias, agg in engines.items():
        flags = []
        if agg["waiting"]:
            flags.append("QUEUED (the tally may be wrong)")
        if agg["over_cap"]:
            flags.append(f"OVER ENGINE CAP ({agg['running']} > {agg['cap']})")
        flag = f"  <-- {'; '.join(flags)}" if flags else ""
        cap = agg["cap"] if agg["cap"] is not None else "-"
        # OI-656: one engine behind several aliases is keyed ONCE; say which aliases it serves.
        shared = loads[alias].shares_engine_with
        one = f"  (one engine for {', '.join(shared)})" if shared else ""
        click.echo(
            f"{alias} [{agg['gpu']}]: running={agg['running']}/{cap} waiting={agg['waiting']}{one}{flag}"
        )
    for gpu, agg in sorted(gpus.items()):
        # CONTEXT ONLY — no ceiling, no flag. A GPU carrying two engines at their caps is at
        # twice one cap by design, and judging this line is the retired OI-155 mistake.
        click.echo(
            f"  {gpu}: running={agg['running']} waiting={agg['waiting']}"
            f" across {sum(1 for e in engines.values() if e['gpu'] == gpu)} engine(s) (context only)"
        )

    if once:
        return

    # Alert only on a SUSTAINED breach. A single non-zero `waiting` sample is the accepted
    # transient overshoot of a self-limiting admission loop; alerting on one would be noise by
    # construction. Read the recent history from our own audit rows.
    #
    # The rows changed shape here (per-GPU keys -> `{"engines": {alias: ...}}`), so rows written
    # before this task read as an absent engine, i.e. `waiting: 0`. That costs at most
    # MIN_CONSECUTIVE - 1 polls of alert latency once, and it fails in the quiet direction.
    MIN_CONSECUTIVE = 3
    with get_engine().connect() as conn:
        prior = (
            conn.execute(
                text(
                    "SELECT ref FROM km.audit_log WHERE action = 'host_probe.run' "
                    "ORDER BY ts DESC LIMIT :n"
                ),
                {"n": MIN_CONSECUTIVE - 1},
            )
            .scalars()
            .all()
        )
    for alias, agg in engines.items():
        history = [
            int(((r or {}).get("engines", {}).get(alias) or {}).get("waiting", 0))
            for r in reversed(prior)
        ]
        history.append(agg["waiting"])
        agg["waiting_history"] = history
        agg["sustained"] = sustained_breach(history, min_consecutive=MIN_CONSECUTIVE)
        if agg["sustained"]:
            click.echo(
                f"ALERT {alias}: waiting non-zero for {MIN_CONSECUTIVE} consecutive polls "
                f"({history}) — the dispatcher's tally for this engine is wrong",
                err=True,
            )
        if agg["over_cap"]:
            click.echo(
                f"ALERT {alias}: running {agg['running']} > cap {agg['cap']} — the engine is "
                "carrying more than we admitted",
                err=True,
            )

    with get_engine().begin() as conn:
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref) "
                "VALUES ('system:host-probe', 'host_probe.run', CAST(:ref AS jsonb))"
            ),
            {"ref": json.dumps({"engines": engines, "gpus": gpus})},
        )


@cli.command("twin-sweep")
def twin_sweep_cmd() -> None:
    """Nightly entity twin-sweep (Wave 4 Task 11; FR-K3).

    ANN self-join over entity description-embeddings -> `entity_merge` review items for
    cross-script twins: zero shared alias/translit/translit_en, and DIFFERENT SCRIPT (one side
    Cyrillic, the other not — OI-71 corrected this from the old 'different majority languages',
    which mis-filtered same-document RU/EN twins). Runs directly in ONE txn; systemd
    `km-twin-sweep.timer` invokes this. Prints items created.
    """
    from km.claims import twin_sweep as _ts

    engine = make_engine()
    cfg = _effective_cfg(engine)
    # OI-482: VACUUM km.entities FIRST, on its own AUTOCOMMIT connection (never inside the sweep's txn): dead
    # same-vector HNSW versions starve the LATERAL's top-5 and no scan setting sees past them. Never raises; a skip or
    # failure is recorded in the twin_sweep.run audit ref.
    vacuum = _ts.vacuum_entities_before_sweep(engine)
    click.echo(f"twin-sweep: pre-VACUUM {vacuum['status']} ({vacuum['reason'] or 'ran'})")
    with engine.begin() as conn:
        created = _ts.twin_sweep(conn, cfg, vacuum=vacuum)
    click.echo(f"twin-sweep: {created} entity_merge review item(s) created")


@cli.command("attribute-twin-sweep")
def attribute_twin_sweep_cmd() -> None:
    """Nightly ATTRIBUTE twin-sweep (OI-130) — the attribute-registry sibling of twin-sweep.

    Runs both OI-72 discovery arms (pg_trgm in-language + the dictionary-keyed RU/EN
    translation arm) and files the SCREENED survivors as `attribute_merge` review items so a
    human adjudicates them through the audited /admin/review decide path. Nothing is merged
    here (invariant 3). OI-172 vetoes — digit-swap/designator/value_type traps that score up
    to 1.000 — are NEVER filed. Runs directly in ONE txn; systemd
    `km-attribute-twin-sweep.timer` invokes this (shipped DISABLED — a filed pair burns its
    dedupe slot permanently, so the first run is manual, after the queue drains). Prints
    items created.
    """
    from km.claims.attribute_twin_sweep import attribute_twin_sweep as _attr_sweep

    engine = make_engine()
    cfg = _effective_cfg(engine)
    with engine.begin() as conn:
        created = _attr_sweep(conn, cfg)
    click.echo(f"attribute-twin-sweep: {created} attribute_merge review item(s) created")


@cli.command("review-hygiene")
@click.option(
    "--apply/--dry-run",
    "apply_",
    default=False,
    show_default=True,
    help="--apply closes buckets A + C; --dry-run (default) only prints the census.",
)
@click.option(
    "--bucket-b",
    "bucket_b",
    is_flag=True,
    default=False,
    help="OI-133: instead of the OI-112 sweep, recompute the model-free projection hash for"
    " no-revision lint items and close ONLY provably-stale ones (auto_resolved,"
    " reason='stale_projection_hash'). Honors --apply/--dry-run and --limit.",
)
@click.option(
    "--limit",
    type=int,
    default=500,
    show_default=True,
    help="--bucket-b only: max items examined this run (bounded recompute).",
)
def review_hygiene_cmd(apply_: bool, bucket_b: bool, limit: int) -> None:
    """One-time bucketed sweep of the open page_diff review backlog (OI-112).

    Closes ONLY the provably-unactionable items: bucket A (an item whose exact claim_set_hash
    already published non-flagged at/before current_rev) and bucket C (an item on a page whose
    entity is merged, so no future regen can ever heal it). Buckets B (176 lint items whose hash
    has no revision — indeterminate between stale and a live current-projection failure), D (34
    live diff_gate decisions still ahead of current_rev), and E (613 real, unpublished lint
    failures) are LEFT OPEN by design. Machine closes carry status='auto_resolved' +
    decided_by='system:review-hygiene', never 'decided' (invariant 3), and write one audited
    page_diff.sweep row. Always run --dry-run first and compare the census before --apply.
    """
    from km.synth.review_hygiene import BUCKETS, sweep_stale_page_diffs

    engine = make_engine()
    if bucket_b:
        # OI-133: the no-revision lint cohort IS decidable — recompute the model-free
        # projection hash per page; ~96% measured stale (session-29 finding memo).
        from km.common.config import load_config
        from km.synth.review_hygiene import resolve_no_revision_lint_items_engine

        res = resolve_no_revision_lint_items_engine(
            engine, load_config(), dry_run=not apply_, limit=limit
        )
        for k in ("examined", "stale", "live", "not_projectable", "closed"):
            click.echo(f"  {k:16s} {res[k]:6d}")
        if not apply_:
            click.echo("dry run — nothing written. Re-run with --apply to close stale items.")
        return
    result = sweep_stale_page_diffs(engine, dry_run=not apply_)
    total = sum(result[b] for b in BUCKETS)
    click.echo(f"open page_diff census ({total} total):")
    for b in BUCKETS:
        click.echo(f"  {b:32s} {result[b]:6d}")
    if apply_:
        click.echo(
            f"closed: A={result['closed_A']} C={result['closed_C']}"
            f" (total {result['closed_total']}); B/D/E left open by design."
        )
    else:
        click.echo("dry run — nothing written. Re-run with --apply to close buckets A + C.")


@cli.command("cross-lingual-report")
def cross_lingual_report_cmd() -> None:
    """Persist the OI-71 cross-lingual coverage telemetry (OI-29 discoverability lever).

    Runs six read-only queries and writes ONE `cross_lingual.report` audit row with:
    ru<->en (entity,attribute) pairs, cross-DOCUMENT (entity,attribute) pairs,
    entities-in-multiple-docs, duplicate canonical-name groups, open twin-sweep merge
    candidates, and the last twin-sweep run. Run it immediately before AND after the walk,
    then diff — a silent cross-lingual zero becomes a persisted, queryable number.
    """
    from km.claims.cross_lingual import cross_lingual_report as _report

    engine = make_engine()
    with engine.begin() as conn:
        report = _report(conn)
    for key, value in report.items():
        click.echo(f"{key}: {value}")


@cli.group()
def attributes() -> None:
    """Attribute-registry merge/rebind/suppress (OI-72 + session-39 Package 1; invariant 3 —
    required --actor, audited, reversible). Folds a fragmented predicate into one and rebinds
    its claims, or marks one dark to contradiction without touching its bindings."""


@attributes.command("release-spelling")
@click.option(
    "--undo", type=click.IntRange(min=1), help="Reverse the whole release by its audit id."
)
@click.option("--apply", is_flag=True, help="Write changes; default: read-only preview.")
@click.option("--expect", type=click.IntRange(min=0), help="Preview total (required to write).")
@click.option("--actor", default="", help="Human operator (required to write).")
def attributes_release_spelling(
    undo: int | None, apply: bool, expect: int | None, actor: str
) -> None:
    """Accept newly valid joining-script names or merge into an exact canonical solid twin.

    Corpus only. Both directions preview by default. To undo a release in one command,
    use --undo ID --apply --expect N --actor NAME with its audit id and total.
    """
    from sqlalchemy.exc import SQLAlchemyError

    from km.claims.attribute_spelling import repair

    try:
        with make_engine().begin() as conn:
            if not apply:
                conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            result = repair(conn, apply=apply, expect=expect, actor=actor, undo=undo)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    except SQLAlchemyError as exc:
        # SQL parameters can include registry names and review records.
        raise click.ClickException(f"spelling repair failed ({type(exc).__name__})") from None
    mode = "applied" if apply else "dry-run"
    direction = "undo" if undo is not None else "release"
    click.echo(f"[{mode}] {direction} " + " ".join(f"{k}={v}" for k, v in result.items()))


@attributes.command("twins")
@click.option("--min-similarity", type=float, default=0.9, show_default=True)
@click.option("--shared-entities", type=int, default=1, show_default=True)
@click.option("--include-text/--no-include-text", default=False, show_default=True)
@click.option(
    "--cross-lingual",
    is_flag=True,
    help=(
        "ALSO run the dictionary-keyed RU/EN arm (--min-similarity does not apply to it; "
        "trigram is 0 across scripts). Left column = proposed winner, always the English row."
    ),
)
@click.option("--limit", type=int, default=50, show_default=True)
def attributes_twins(
    min_similarity: float,
    shared_entities: int,
    include_text: bool,
    cross_lingual: bool,
    limit: int,
) -> None:
    """List same-value_type attribute pairs that are trigram-similar AND already share an
    entity — the merge candidates (text pairs are page-consolidation-only; excluded by
    default).

    With --cross-lingual, union in the second discovery arm: RU/EN pairs keyed by
    `src/km/claims/data/attribute_translations_ru_en.tsv`, which the trigram arm is
    structurally blind to. Each candidate is labelled with the arm that found it
    (trigram / translation / both). Discovery only — nothing is merged (invariant 3); see
    docs/runbooks/attribute-merge.md."""
    from km.claims.attribute_merge import (
        find_attribute_twins,
        find_attribute_twins_by_translation,
    )

    # OI-172: raw trgm output carries false-merge traps (digit swaps score 1.000). Never
    # merge from this listing — the screened driver is the merge-session source.
    click.echo(
        "WARNING: RAW candidate list — trigram similarity is blind to digit swaps and "
        "value-type mismatches (OI-172). Do NOT merge from this output; use "
        "eval/tools/oi72_regen_candidates.py (screened + provenance-headed) per "
        "docs/runbooks/attribute-merge.md §2.1a.",
        err=True,
    )

    def _key(row: dict) -> frozenset:
        return frozenset((str(row["a1"]), str(row["a2"])))

    engine = make_engine()
    with engine.connect() as conn:
        rows = [
            {**r, "arm": "trigram"}
            for r in find_attribute_twins(
                conn,
                min_similarity=min_similarity,
                shared_entities=shared_entities,
                include_text=include_text,
                limit=limit,
            )
        ]
        if cross_lingual:
            by_key = {_key(r): r for r in rows}
            for r in find_attribute_twins_by_translation(
                conn,
                shared_entities=shared_entities,
                include_text=include_text,
                limit=limit,
            ):
                hit = by_key.get(_key(r))
                if hit is not None:  # same pair reached by both arms — label it honestly.
                    hit["arm"] = "both"
                    continue
                by_key[_key(r)] = r
                rows.append({**r, "arm": "translation"})
    if not rows:
        click.echo("no attribute twins over threshold")
        return
    for r in rows:
        prefix = f"[{r['arm']:11s}] " if cross_lingual else ""
        vt = r["value_type"]
        loser_vt = r.get("value_type_loser")
        if loser_vt is not None and loser_vt != vt:
            # cross-lingual pairs are typed independently per surface; a mismatch makes the
            # merge a --force decision, so it must be visible in the candidate list.
            vt = f"{vt}!={loser_vt}"
        seed = ""
        if r.get("seed_en"):
            seed = f"  [seed: {r['seed_ru']} → {r['seed_en']}]"
        click.echo(
            f"{prefix}{r['sim']:.3f}  shared={r['shared_entities']}  {vt}  "
            f"{r['name1']} ({r['a1']})  <->  {r['name2']} ({r['a2']}){seed}"
        )


@attributes.command("merge")
@click.option("--winner", required=True, help="Attribute the loser folds INTO (kept).")
@click.option("--loser", required=True, help="Attribute folded into the winner (tombstoned).")
@click.option("--actor", required=True, help="Human actor for the audit trail (invariant 3).")
@click.option("--force", is_flag=True, help="Override value_type/canonical_unit guards.")
@click.option("--dry-run", is_flag=True, help="Print the impact and write NOTHING.")
def attributes_merge(winner: str, loser: str, actor: str, force: bool, dry_run: bool) -> None:
    """Fold --loser into --winner in one transaction, rebinding claims and requeuing
    contradict. --dry-run performs only read-only impact SELECTs."""
    from km.claims.attribute_merge import merge_attributes

    w_id, l_id = uuid.UUID(winner), uuid.UUID(loser)  # validate uuids up front
    engine = make_engine()
    if dry_run:
        with engine.connect() as conn:
            claims = conn.execute(
                text("SELECT count(*) FROM km.claims WHERE attribute_id = :l"), {"l": l_id}
            ).scalar_one()
            ents = conn.execute(
                text("SELECT count(DISTINCT entity_id) FROM km.claims WHERE attribute_id = :l"),
                {"l": l_id},
            ).scalar_one()
        click.echo(
            f"[dry-run] would rebind {claims} claim(s) across {ents} entity(ies) "
            f"from {loser} into {winner}; NOTHING written"
        )
        return
    with engine.begin() as conn:
        ref = merge_attributes(conn, winner=w_id, loser=l_id, actor=actor, force=force)
    click.echo(
        f"merged {loser} into {winner}: {len(ref['moved_claim_ids'])} claim(s) rebound, "
        f"{len(ref['affected_entity_ids'])} entity(ies) requeued, "
        f"{ref['tensions_flagged']} tension(s) flagged. audit id = {ref['audit_id']}"
    )


@attributes.command("suppress")
@click.option("--attribute", required=True, help="Attribute to suppress (uuid).")
@click.option("--actor", required=True, help="Human actor for the audit trail (invariant 3).")
@click.option("--reason", default=None, help="Free text recorded in the audit ref.")
@click.option("--dry-run", is_flag=True, help="Print the impact and write NOTHING.")
def attributes_suppress(attribute: str, actor: str, reason: str | None, dry_run: bool) -> None:
    """Mark an attribute `suppressed` — dark to contradiction, claims left bound.

    THE lane for a garbage CANONICAL attribute that has produced no tension (session-39
    Package 1 / MF-3): under `resolution.attribute_born_canonical` a lint-passing mint files
    no `attribute_proposal`, so the reject-the-proposal exit does not exist, and
    `POST /tensions/{id}/suppress-attribute` needs a tension. Suppression is NOT deletion and
    NOT a merge: nothing is rebound, and the exact-match resolver arms keep binding new claims
    to the suppressed row (Design §5.2 — bound but dark). Reverse with `attributes unsuppress
    --audit-id`.
    """
    from km.claims.attribute_suppress import suppress_attribute, suppress_impact

    a_id = uuid.UUID(attribute)  # validate up front
    engine = make_engine()
    if dry_run:
        with engine.connect() as conn:
            try:
                impact = suppress_impact(conn, a_id)
            except ValueError as exc:
                raise click.UsageError(str(exc)) from exc
        click.echo(
            f"[dry-run] would suppress {impact['canonical_name']!r} "
            f"(status={impact['status']}, minted_by={impact['minted_by']}): "
            f"{impact['live_claims']} live claim(s) across {impact['entities']} entity(ies) "
            f"go dark to contradiction; NOTHING written"
        )
        return
    with engine.begin() as conn:
        try:
            ref = suppress_attribute(conn, attribute_id=a_id, actor=actor, reason=reason)
        except ValueError as exc:
            raise click.UsageError(str(exc)) from exc
    click.echo(
        f"suppressed {ref['canonical_name']!r} ({attribute}), prior status "
        f"{ref['prior_status']}: {len(ref['affected_entity_ids'])} entity(ies) requeued, "
        f"{ref['jobs_enqueued']} job(s). audit id = {ref['audit_id']}"
    )


@attributes.command("unsuppress")
@click.option("--audit-id", type=int, required=True, help="id of the attribute.suppress audit row.")
@click.option("--actor", required=True, help="Human actor for the audit trail (invariant 3).")
def attributes_unsuppress(audit_id: int, actor: str) -> None:
    """Reverse a prior `attributes suppress` by its audit id, restoring the recorded
    `prior_status` (never a guessed default)."""
    from km.claims.attribute_suppress import unsuppress_attribute

    engine = make_engine()
    with engine.begin() as conn:
        row = (
            conn.execute(
                text("SELECT action, ref FROM km.audit_log WHERE id = :i"), {"i": audit_id}
            )
            .mappings()
            .first()
        )
        if row is None:
            raise click.UsageError(f"no audit row with id {audit_id}")
        if row["action"] != "attribute.suppress":
            raise click.UsageError(
                f"audit row {audit_id} is action={row['action']!r}, not 'attribute.suppress'"
            )
        try:
            ref = unsuppress_attribute(conn, audit_ref=dict(row["ref"]), actor=actor)
        except ValueError as exc:
            raise click.UsageError(str(exc)) from exc
    click.echo(
        f"unsuppressed {ref['attribute_id']}: status restored to {ref['restored_status']}, "
        f"{len(ref['affected_entity_ids'])} entity(ies) requeued. audit id = {ref['audit_id']}"
    )


@attributes.command("unmerge")
@click.option("--audit-id", type=int, required=True, help="id of the attribute.merge audit row.")
@click.option("--actor", required=True, help="Human actor for the audit trail (invariant 3).")
def attributes_unmerge(audit_id: int, actor: str) -> None:
    """Reverse a prior `attributes merge` by its audit id."""
    from km.claims.attribute_merge import unmerge_attributes

    engine = make_engine()
    with engine.begin() as conn:
        row = (
            conn.execute(
                text("SELECT action, ref FROM km.audit_log WHERE id = :i"), {"i": audit_id}
            )
            .mappings()
            .first()
        )
        if row is None:
            raise click.UsageError(f"no audit row with id {audit_id}")
        if row["action"] != "attribute.merge":
            raise click.UsageError(
                f"audit row {audit_id} is action={row['action']!r}, not 'attribute.merge'"
            )
        unmerge_attributes(conn, audit_ref=dict(row["ref"]), actor=actor)
    click.echo(f"unmerged: reversed attribute.merge audit id {audit_id}")


@cli.group()
def entities() -> None:
    """Entity registry operations.

    Deliberately NO `entities merge` — entity merges happen ONLY by accepting an
    `entity_merge` review item (invariant 3; `src/km/api/review.py`). This group
    carries the REVERSAL path (session 36, NFR-5 drill; owner-approved CLI). The one
    named exception is `merge-format-twins` (OI-1087): a closed, deterministic repair
    population (one name minted twice by one stage run for one document), dry-run first,
    reversed by `unmerge-format-twins`.
    """


@entities.command("unmerge")
@click.option("--audit-id", type=int, required=True, help="id of the entity.merge audit row.")
@click.option("--actor", required=True, help="Human actor for the audit trail (invariant 3).")
def entities_unmerge(audit_id: int, actor: str) -> None:
    """Reverse a prior entity merge by its audit id (mirror of `attributes unmerge`).

    Threads BOTH identity flags exactly like the review-accept route —
    [resolution].polarity_fold_enabled (OI-204) and [contradiction].interval_compare_enabled
    (OI-147): a post-flip unmerge must re-attach claims on the SAME keys resolve ships.
    """
    from km.claims.compare import interval_compare_enabled
    from km.claims.merge import unmerge_entities
    from km.claims.resolve import _polarity_fold_enabled
    from km.graph.contract.levers import graph_levers

    _toml = load_config().toml
    fold = _polarity_fold_enabled(_toml)
    intervals = interval_compare_enabled(_toml)
    from km.claims.value_canon import value_canon_enabled

    canon = value_canon_enabled(_toml)
    lines: list[str] = []
    engine = make_engine()
    try:
        with engine.begin() as conn:
            row = (
                conn.execute(
                    text("SELECT action, ref FROM km.audit_log WHERE id = :i"), {"i": audit_id}
                )
                .mappings()
                .first()
            )
            if row is None:
                raise click.UsageError(f"no audit row with id {audit_id}")
            if row["action"] != "entity.merge":
                raise click.UsageError(
                    f"audit row {audit_id} is action={row['action']!r}, not 'entity.merge'"
                )
            ref = dict(row["ref"])
            strays_out = _strays_left_out(conn, ref)
            unmerge_entities(
                conn,
                audit_ref=ref,
                actor=actor,
                by="person",
                graph=graph_levers(_toml),
                fold=fold,
                intervals=intervals,
                canon=canon,
            )
            lines = _taken_apart_lines(conn, ref, strays_out=strays_out)
            lines += _relations_left_lines(conn, ref)
    except ValueError as exc:  # unmerge preconditions (already unmerged, chain order)
        raise click.ClickException(f"refusing: {exc}") from exc
    click.echo(f"unmerged: reversed entity.merge audit id {audit_id}")
    for line in lines:
        click.echo(line)


#: FRAGMENT-P-ANCHOR r1.1 S-13 TAKING APART: what the unmerge prints when it is done, WHEN IT WROTE A RECORD (lane L3a's
#: writer, which the unmerge calls only while the ledger is read: [graph].enabled on, the corpus plane; its
#: 'entity.distinct.record' audit rows). No record: today's one line; nothing here reads a lever or names a new column
#: (tests/unit/graph/test_cf1_inert.py). Ids and counts.
_LATEST_UNMERGE_SQL = (
    "SELECT id, ref FROM km.audit_log WHERE action = 'entity.unmerge' AND ref ->> 'winner' = :w"
    " AND ref ->> 'loser' = :l ORDER BY id DESC LIMIT 1"
)
#: the records an unmerge wrote follow its own audit row: read from there by audit_log_pkey, never a scan of the table
_RECORDS_OF_ACT_SQL = (
    "SELECT ref FROM km.audit_log WHERE id > :u AND action = 'entity.distinct.record' AND ref ->> 'act_ref' = :r"
    " ORDER BY id"
)
_STANDS_SQL = (
    "WITH RECURSIVE up AS (SELECT entity_id, merged_into, 0 AS n FROM km.entities WHERE entity_id = CAST(:e AS uuid)"
    " UNION ALL SELECT e.entity_id, e.merged_into, up.n + 1 FROM km.entities e JOIN up ON e.entity_id = up.merged_into"
    " WHERE up.n < 64) SELECT entity_id FROM up WHERE merged_into IS NULL LIMIT 1"
)


def _strays_left_out(conn, ref: dict) -> bool:
    """S-5 THE STRAYS, read BEFORE the unmerge: the mentions that came by key while the two were one are left out of both
    sides only where the survivor stands itself and the loser is the last row merged into it."""
    got = conn.execute(
        text("SELECT merged_into, merged_from FROM km.entities WHERE entity_id = CAST(:w AS uuid)"),
        {"w": str(ref["winner"])},
    ).first()
    return bool(
        got is not None
        and got.merged_into is None
        and got.merged_from
        and str(got.merged_from[-1]) == str(ref["loser"])
    )


def _relations_left_lines(conn, ref: dict) -> list[str]:
    """OI-1267: the relations the unmerge left as they are, because the log does not say where they belong."""
    ends = {"w": str(ref["winner"]), "l": str(ref["loser"])}
    undone = conn.execute(text(_LATEST_UNMERGE_SQL), ends).first()
    left = ((undone.ref.get("graph") or {}).get("relations_left") or []) if undone else []
    if not left:
        return []
    return [
        f"{len(left)} relations left as they are: the record does not say where they belong"
        f" (audit id {undone.id}, relations_left)"
    ]


def _taken_apart_lines(conn, ref: dict, *, strays_out: bool) -> list[str]:
    """S-13's lines for an unmerge that is done AND WROTE A RECORD: the two entries as they stand, the mentions that arrived
    while the two were one, the names both hold (through the contract's MEMBER_KEYS_SQL), the records written (ids and
    counts). No record written: no line."""
    from km.graph.contract.fragments import MEMBER_KEYS_SQL

    winner, loser = str(ref["winner"]), str(ref["loser"])
    undone = conn.execute(text(_LATEST_UNMERGE_SQL), {"w": winner, "l": loser}).first()
    if undone is None:
        return []
    written = [
        r.ref
        for r in conn.execute(
            text(_RECORDS_OF_ACT_SQL), {"r": f"audit:{undone.id}", "u": undone.id}
        )
    ]
    if not written:
        return []
    survivor = conn.execute(text(_STANDS_SQL), {"e": winner}).scalar() or winner
    left = int((undone.ref.get("graph") or {}).get("mentions_left") or 0)

    def keys(e: object) -> set[tuple[str, ...]]:
        return {tuple(r) for r in conn.execute(text(MEMBER_KEYS_SQL), {"entity_id": e})}

    shared = len(keys(survivor) & keys(loser))
    out = [f"entries now: {survivor} and {loser}"]
    if left:
        tail = (
            "and are in neither record: 'detach' moves them"
            if strays_out
            else "and are kept as the first one's"
        )
        out.append(
            f"{left} mentions arrived while the two were one; they stay with the first {tail}"
        )
    if shared:
        out.append(
            f"{shared} names are held by both: later documents that use them go to one of the two only when the"
            " description fits exactly one"
        )
    ids = ", ".join(str(r.get("decision_id")) for r in written)
    rows = sum(int(r.get("rows") or 0) for r in written)
    out.append(f"records written: {ids} ({rows} rows)")
    return out


def _merge_flags_from_toml() -> dict[str, bool]:
    """The three identity flags every merge / unmerge threads (OI-204, OI-147, value canon)."""
    from km.claims.compare import interval_compare_enabled
    from km.claims.resolve import _polarity_fold_enabled
    from km.claims.value_canon import value_canon_enabled

    _toml = load_config().toml
    return {
        "fold": bool(_polarity_fold_enabled(_toml)),
        "intervals": bool(interval_compare_enabled(_toml)),
        "canon": bool(value_canon_enabled(_toml)),
    }


@entities.command("merge-format-twins")
@click.option("--apply", "apply_", is_flag=True, help="Write (default: READ ONLY dry run).")
@click.option("--expect", type=int, default=None, help="Required with --apply: the merge count.")
@click.option(
    "--exclude-doc-file",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="One document uuid per line: groups minted from these documents are skipped (ING.21).",
)
@click.option("--note", default="", help="Free text for the run audit row (e.g. the ruling id).")
@click.option("--actor", default=None, help="Required with --apply: the human who runs the act.")
def entities_merge_format_twins(
    apply_: bool, expect: int | None, exclude_doc_file: str | None, note: str, actor: str | None
) -> None:
    """OI-1087 repair: merge SAME-DOCUMENT format-variant twin entities (one name minted twice).

    The ONE exception to "no merge CLI": the population is exactly what the forward fix
    (format_variant_coalesce) would have kept as one entity — every member minted by one stage
    transaction for one document, the minted surfaces equal under mint_twin_key — never a
    cross-document twin (those keep their review items, invariant 4). Each merge is the
    review-accept operation (merge_entities) with its own entity.merge reversal record; one
    entity.format_twin_repair row lists the run; `km entities unmerge-format-twins` reverses it.
    Counts only are printed. Dry run first; --apply needs --expect equal to the dry run's merges.
    """
    from km.claims import format_twin_repair as ftr
    from km.graph.contract.levers import graph_levers

    excluded: list[str] = []
    if exclude_doc_file:
        with open(exclude_doc_file, encoding="utf-8") as fh:
            excluded = [ln.strip() for ln in fh if ln.strip() and not ln.startswith("#")]
    flags = _merge_flags_from_toml()
    engine = make_engine()
    if not apply_:
        with engine.connect() as conn, conn.begin():
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '600s'"))
            plan = ftr.build_plan(conn, exclude_doc_ids=excluded)
        click.echo(json.dumps({"mode": "dry_run", **plan.counts()}, sort_keys=True))
        return
    if expect is None:
        raise click.UsageError("--apply needs --expect <the dry run's merges count>")
    if not actor or not actor.strip():
        raise click.UsageError("--apply needs --actor <the human running the act> (invariant 3)")
    with engine.begin() as conn:
        plan = ftr.build_plan(conn, exclude_doc_ids=excluded)
        if plan.merges != expect:
            raise click.ClickException(
                f"refusing: the population gives {plan.merges} merges, --expect {expect}"
            )
        ref = ftr.apply(
            conn,
            plan,
            merge_flags=flags,
            graph=graph_levers(load_config().toml),
            operator=actor,
            note=note,
        )
        run_id = conn.execute(
            text(
                "SELECT id FROM km.audit_log WHERE action = :ac AND actor = :a "
                "ORDER BY id DESC LIMIT 1"
            ),
            {"ac": ftr.RUN_ACTION, "a": ref["actor"]},
        ).scalar_one()
    click.echo(
        json.dumps(
            {"mode": "applied", "run_audit_id": run_id, **ref["counts"]},
            sort_keys=True,
        )
    )


@entities.command("unmerge-format-twins")
@click.option("--run-audit-id", type=int, required=True, help="The entity.format_twin_repair row.")
@click.option("--actor", required=True, help="Human actor for the audit trail (invariant 3).")
def entities_unmerge_format_twins(run_audit_id: int, actor: str) -> None:
    """Reverse one `km entities merge-format-twins` run: every merge of the run is unmerged from
    its own reversal record (newest first) and the review items it closed are reopened."""
    from km.claims import format_twin_repair as ftr
    from km.graph.contract.levers import graph_levers

    flags = _merge_flags_from_toml()
    engine = make_engine()
    try:
        with engine.begin() as conn:
            ref = ftr.revert(
                conn,
                run_audit_id=run_audit_id,
                actor=actor,
                merge_flags=flags,
                graph=graph_levers(load_config().toml),
            )
    except ValueError as exc:
        raise click.ClickException(f"refusing: {exc}") from exc
    click.echo(json.dumps({"mode": "reverted", **ref}, sort_keys=True))


# `km entities unbind-translit` — 2a reversal (session-39 Package 2, lever 2a; AM-2:
# main.py is orchestrator-only, the logic lives in km.claims.translit_bind).
@entities.command("unbind-translit")
@click.option(
    "--audit-id",
    required=True,
    help="km.audit_log.id of a resolver.translit_bind row",
)
@click.option(
    "--apply",
    "apply_",
    is_flag=True,
    default=False,
    help="write the reversal (default: dry-run report)",
)
def entities_unbind_translit(audit_id: str, apply_: bool) -> None:
    """Reverse ONE translit auto-bind: re-mint a provisional, re-point claims/relations,
    alias hygiene, file the entity_merge item a human re-adjudicates, regen both pages."""
    from km.claims.translit_bind import unbind_translit_command

    click.echo(
        json.dumps(unbind_translit_command(audit_id, apply=apply_), indent=2, ensure_ascii=False)
    )


# `km entities unbind-designator` / `rejoin-designator` — OI-604 repair (plan numbered row 2;
# the logic lives in km.claims.designator_split).
@entities.command("unbind-designator")
@click.option("--entity", "entity_ids", multiple=True, help="entity_id to split (repeatable)")
@click.option(
    "--all",
    "all_",
    is_flag=True,
    default=False,
    help="every live entity whose forms carry a member/parent pair",
)
@click.option(
    "--apply", "apply_", is_flag=True, default=False, help="write (default: read-only dry-run)"
)
@click.option("--actor", default="designator-split", show_default=True, help="audit actor")
@click.option(
    "--detail-out",
    default=None,
    help="write entity ids + per-entity detail (incl. surfaces) here — keep it under a gitignored local-only/ dir",
)
def entities_unbind_designator(entity_ids, all_, apply_, actor, detail_out) -> None:
    """Split numbered-member / unnumbered-parent families off their entity (OI-604, R-122-18,
    R-126-5). DRY-RUN by default; stdout is COUNTS ONLY; --apply = one transaction per entity."""
    from km.claims.designator_split import unbind_designator_command

    if bool(entity_ids) == bool(all_):
        raise click.UsageError("give exactly one of --entity (repeatable) or --all")
    try:
        report = unbind_designator_command(
            entity_ids=list(entity_ids),
            all_=all_,
            apply=apply_,
            actor=actor,
            detail_out=detail_out,
        )
    except ValueError as exc:
        raise click.ClickException(f"refusing: {exc}") from exc
    click.echo(json.dumps(report, indent=2, ensure_ascii=False))


@entities.command("rejoin-designator")
@click.option(
    "--split-audit-id", type=int, required=True, help="id of the entity.designator_split row"
)
@click.option(
    "--member", required=True, help="the family's new entity_id to merge back into its parent"
)
@click.option("--actor", required=True, help="Human actor for the audit trail (invariant 3).")
def entities_rejoin_designator(split_audit_id: int, member: str, actor: str) -> None:
    """Reverse ONE family of a designator split: an audited merge of the member back into its
    parent + restoration of resolution_path, added aliases and rewritten quotes."""
    from km.claims.designator_split import rejoin_designator_family

    engine = make_engine()
    try:
        with engine.begin() as conn:
            out = rejoin_designator_family(
                conn,
                split_audit_id=split_audit_id,
                new_entity_id=member,
                actor=actor,
                by="person",
                cfg=load_config().toml,
            )
    except ValueError as exc:
        raise click.ClickException(f"refusing: {exc}") from exc
    click.echo(json.dumps(out, indent=2, ensure_ascii=False))


# `km page-diff-autoclose` — 2c (session-39 Package 2; AM-2 wiring).
from km.synth.page_diff_autoclose import page_diff_autoclose_cmd  # noqa: E402

cli.add_command(page_diff_autoclose_cmd)

# `km users` (Wave 3b Task 4) — registered from its own module.
from km.cli.users import users as _users_group  # noqa: E402

cli.add_command(_users_group, name="users")

# `km report weekly` (Wave 6a Task B3) — FR-A3 weekly-report generator trigger.
from km.cli.report import report as _report_group  # noqa: E402

cli.add_command(_report_group, name="report")

# `km adjudicate` — the machine-adjudication plane (session-39 Package 4 Lane B).
from km.cli.adjudicate import adjudicate as _adjudicate_group  # noqa: E402

cli.add_command(_adjudicate_group, name="adjudicate")

# `km tension-adjudicate` — the machine TENSION adjudicator (OI-380, session 109). DARK: every
# certified apply refuses until `km.claims.tension_adjudication.certified` is pinned.
from km.cli.tension_adjudicate import tension_adjudicate as _tension_adjudicate_group  # noqa: E402

cli.add_command(_tension_adjudicate_group, name="tension-adjudicate")

# `km retrieval keyword-languages propose|approve` — R-110-17 (b') onboarding (session 111, lane r2).
from km.cli.retrieval import retrieval as _retrieval_group  # noqa: E402

cli.add_command(_retrieval_group, name="retrieval")

# `km jobs requeue` — OI-481 (a), session 120 PREEF P4: the audited, dry-run-default re-queue
# instrument (A3 stays the owner's act, R-118-17).
from km.cli.jobs import jobs as _jobs_group  # noqa: E402
from km.cli.models import models as _models_group  # noqa: E402
from km.cli.serve_arrangement import dispatch_reload as _dispatch_reload  # noqa: E402
from km.cli.serve_arrangement import serve_arrangement as _serve_arrangement_group  # noqa: E402

cli.add_command(_jobs_group, name="jobs")
# Post-ING-1 (A), owner R-142-98: the stated serve is the cap source; `km dispatch reload` applies a restatement.
cli.add_command(_serve_arrangement_group, name="serve-arrangement")
cli.add_command(_models_group, name="models")  # session 146 lane L1 (owner R-146-14 / R-146-16)
dispatch.add_command(_dispatch_reload, name="reload")

# `km claims overlap-admitted | overlap-backfill | capture-check` — OI-1250 F-A (session 147, D-2375): the list / removal
# of the overlap admissions, the model-free backfill from the claim capture, and the post-ingest capture check.
from km.cli.overlap import capture_check as _capture_check  # noqa: E402
from km.cli.overlap import overlap_admitted as _overlap_admitted  # noqa: E402
from km.cli.overlap import overlap_backfill as _overlap_backfill  # noqa: E402

claims.add_command(_overlap_admitted)
claims.add_command(_overlap_backfill)
claims.add_command(_capture_check)

# `km claims release-relations` — OI-1394 (owner R-147-359): bring back relations the check holds, all or by kind.
from km.cli.relations import release_relations as _release_relations  # noqa: E402

claims.add_command(_release_relations)

# `km traces prune` — OI-50 (R-136-78 / R-136-79): the operator retention command for
# km.retrieval_traces; dry run by default, --apply refuses while [retention].traces_enabled is false.
from km.cli.traces import traces as _traces_group  # noqa: E402

cli.add_command(_traces_group, name="traces")

# `km health-defer` — R-142-104 (3) / km-health H1: the audited deferral of a health check's FAIL
# (one `health.deferral` audit row; dry-run by default).
from km.cli.health_defer import health_defer_cmd as _health_defer_cmd  # noqa: E402

cli.add_command(_health_defer_cmd, name="health-defer")

# `km health-ack` — OI-1330: the audited acknowledgement of standing failed jobs and quarantines
# (one `health.ack` audit row; dry-run by default), so only NEW ones alert.
from km.cli.health_ack import health_ack_cmd as _health_ack_cmd  # noqa: E402

cli.add_command(_health_ack_cmd, name="health-ack")

# `km budget-ack` — DESIGN-ATTRIBUTES r1 P0 (owner R-147-283 D2): the administrator's acknowledgement of a budget's
# warning step (one `budget.acknowledged` audit row; dry-run by default).
from km.cli.budgets import budget_ack_cmd as _budget_ack_cmd  # noqa: E402

cli.add_command(_budget_ack_cmd, name="budget-ack")

# `km decide-recorder` — session 143 lane s143-d3rec (R-143-11 / R-143-14): the d3 recorders' drainer and export.
from km.cli.decide_recorder import decide_recorder as _decide_recorder_group  # noqa: E402

cli.add_command(_decide_recorder_group, name="decide-recorder")

# `km titles` — session 147 lane s147-titles (W11-5, owner R-147-10 A): the display-title re-pick over stored inputs.
from km.cli.titles import titles as _titles_group  # noqa: E402

cli.add_command(_titles_group, name="titles")

from km.graph.conflicts.cli import conflicts as _conflicts_group  # noqa: E402 - `km conflicts`

cli.add_command(_conflicts_group, name="conflicts")

# `km graph` — session 147 K3: the new graph's operator commands, one group a lane.
from km.cli.graph_properties import properties as _graph_properties_group  # noqa: E402


@cli.group("graph")
def _graph_group() -> None:
    """The knowledge graph: property categories and the hide; subject rows (retirement, the sweep); a person's records."""


_graph_group.add_command(_graph_properties_group, name="properties")

# `km graph subjects` — K3 lane L1b (PLAN-K3 r1 3.2 L1b "the command stubs ... the sweep command"; PLAN-W11DEL r1 AL-2.6
# "the sweep as a function and a command through L1's stub", X-2): lane L2's own click group
# km.graph.subjects.commands:subjects (sweep-unevidenced, unretire, census, rev11-read), merged on main, so the group is
# added as it is (lane L2's fragment L1-cli-graph-subjects.patch). Every write is lane L2's: dry unless --apply.
from km.graph.subjects.commands import subjects as _graph_subjects_group  # noqa: E402

_graph_group.add_command(_graph_subjects_group, name="subjects")


@_graph_group.command("attach-listed")
@click.option("--apply", is_flag=True, help="Attach the mentions counted by the preview.")
@click.option("--expect", type=click.IntRange(min=0), help="Preview count; required with --apply.")
@click.option("--undo", type=click.IntRange(min=1), help="Undo an attachment by audit ID now.")
@click.option("--actor", default="", help="Who asks; required for --apply and --undo.")
def _graph_attach_listed(apply: bool, expect: int | None, undo: int | None, actor: str) -> None:
    """Preview listed-only attachments and releases (read only by default).

    N is the total number of changed mentions, counting a transfer once.
    Write with --apply --expect N or, separately, --undo ID. Corpus only.
    """
    from sqlalchemy.exc import OperationalError

    from km.common.db import current_plane
    from km.graph.contract.levers import graph_levers
    from km.graph.errors import ContractViolation
    from km.graph.subjects.listed import require_enabled, sweep
    from km.pus.guard import is_personal_db, personal_refusal

    if undo is not None and (apply or expect is not None):
        raise click.UsageError("--undo cannot be combined with --apply or --expect")
    if apply != (expect is not None):
        raise click.UsageError("--apply and --expect N must be used together")
    writing = apply or undo is not None
    if writing and not actor.strip():
        raise click.UsageError("--apply and --undo require a non-empty --actor")
    if current_plane() != "corpus":
        raise click.ClickException("attach-listed is not available on the personal plane")
    try:
        cfg = load_config()
        levers = require_enabled(
            graph=graph_levers(cfg.toml),
        )
        with make_engine(cfg).begin() as conn:
            if not writing:
                conn.execute(text("SET TRANSACTION READ ONLY"))
            if is_personal_db(conn):
                db = str(conn.execute(text("SELECT current_database()")).scalar_one())
                click.echo(personal_refusal("graph attach-listed", db), err=True)
                raise SystemExit(9)
            result = sweep(
                conn, levers=levers, apply=apply, expect=expect, undo=undo, actor=actor.strip()
            )
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) != "55P03":
            raise
        raise click.ClickException("refusing: listed sweep needs an idle store") from exc
    except (ContractViolation, ValueError) as exc:
        raise click.ClickException(f"refusing: {exc}") from exc
    click.echo(json.dumps(result, sort_keys=True))


# `km graph distinct list | revoke` — CF-1d (FRAGMENT-P-ANCHOR r1.1 P-1, section 6 L1): the STUBS through which a person's
# records are listed and revoked by lane L3a's functions (km.graph.link.distinct; frozen rows in
# km.graph.contract.frozen), both built (lane s147-k3-l3ap; OI-1278). Ids and counts only.
DISTINCT_LIST = "km.graph.link.distinct:list_person_records"
DISTINCT_REVOKE = "km.graph.link.distinct:revoke_person_different"


def _l3a_function(path: str):
    """The function at ``path``, or ``None`` while lane L3a has not built it."""
    import importlib

    module, _, attr = path.partition(":")
    try:
        mod = importlib.import_module(module)
    except ModuleNotFoundError as exc:
        if exc.name != module:
            raise
        return None
    return getattr(mod, attr, None)


def _not_built(ctx: click.Context, path: str) -> None:
    click.echo(f"km graph distinct: not built yet ({path}, K3 lane L3a's person paths)", err=True)
    ctx.exit(2)


@_graph_group.group("distinct")
def _graph_distinct_group() -> None:
    """A person's 'these two are different' (FRAGMENT-P-ANCHOR r1.1): his records, and their revoke."""


@_graph_distinct_group.command("list")
@click.option("--all", "all_", is_flag=True, help="Revoked records too, as history.")
@click.pass_context
def _graph_distinct_list(ctx: click.Context, all_: bool) -> None:
    """Every standing record of a person: its id, date, act, state and counts (ids and counts only)."""
    import json as _json

    from km.graph.contract.levers import graph_levers

    fn = _l3a_function(DISTINCT_LIST)
    if fn is None:
        _not_built(ctx, DISTINCT_LIST)
        return
    with make_engine().connect() as conn:
        records = fn(conn, graph=graph_levers(load_config().toml), standing_only=not all_)
    for rec in records:
        click.echo(_json.dumps(rec, default=str, sort_keys=True))
    click.echo(f"{len(records)} record(s)")


@_graph_distinct_group.command("revoke")
@click.argument("decision_id", type=int)
@click.option("--actor", required=True, help="The person who lifts the record (audit trail).")
@click.pass_context
def _graph_distinct_revoke(ctx: click.Context, decision_id: int, actor: str) -> None:
    """Lift ONE standing record of a person by its id (its own audit row, by 'command')."""
    from km.graph.contract.levers import graph_levers

    fn = _l3a_function(DISTINCT_REVOKE)
    if fn is None:
        _not_built(ctx, DISTINCT_REVOKE)
        return
    from km.graph.errors import ContractViolation

    try:
        with make_engine().begin() as conn:
            done = fn(conn, decision_id, actor=actor, graph=graph_levers(load_config().toml))
    except ContractViolation as exc:  # the graph is off, or no person's record has this id
        raise click.ClickException(f"refusing: {exc}") from exc
    click.echo(f"record {decision_id}: " + ("revoked" if done else "already revoked"))


# `km documents` — session 147 K3 CF-1 (lane L1a; PLAN-W11DEL r1 X-2, controller D-2133): the STUB through which the
# removal routine's command (W11-DEL lane DEL-6's own new module km.cli.documents, its click object `documents`) is
# reached, so DEL-6 never edits this file. Until that module is merged the stub says so and exits 2; once merged,
# every argument (--help included) passes through unchanged. No behaviour of its own.
DOCUMENTS_CLI = "km.cli.documents:documents"


@cli.command(
    "documents",
    context_settings={"ignore_unknown_options": True, "allow_extra_args": True},
    add_help_option=False,
)
@click.pass_context
def _documents_stub(ctx: click.Context) -> None:
    """Document removal and versions (W11-DEL); dispatches to km.cli.documents."""
    import importlib

    module, _, attr = DOCUMENTS_CLI.partition(":")
    try:
        target = getattr(importlib.import_module(module), attr)
    except ModuleNotFoundError as exc:
        if exc.name != module:
            raise
        click.echo(
            "km documents: not built yet (the removal routine's command, W11-DEL lane DEL-6)",
            err=True,
        )
        ctx.exit(2)
        return
    # standalone: the target parses, reports its own usage errors and exits with its own code (SystemExit)
    target.main(args=list(ctx.args), prog_name="km documents", standalone_mode=True)


if __name__ == "__main__":
    cli()
