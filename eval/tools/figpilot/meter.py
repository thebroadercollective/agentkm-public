"""BR1 — the figure pilot's METER: the only call counter of record (plan PLAN.txt r4 section 5). READ ONLY on km.

Carriers (both LOWER bounds, so every category takes the MAX of the two, never one carrier):
  * ``km.job_llm_usage`` — one row per (job, attempt), written at the job's end inside its stage transaction;
  * the gateway ledger JSONL under ``/srv/km/derived/gateway-ledger/<day>/<host>-<pid>.jsonl`` — one record per ATTEMPT,
    flushed per process (a running job's calls can appear here before its usage row exists).

The four terms, every poll (counted in ATTEMPTS — "every request sent"):
  M1  plane, doc-keyed: per pilot document and stage, max(ledger stage-tagged records, usage n_attempts) since T0
      (usage read on ``job_llm_usage_doc_idx``).
  M2  plane, doc-less: per stage, max(ledger stage-tagged records with doc_id NULL, usage rows with doc_id NULL by
      ``job_llm_usage_created_idx``) since T0, charged WHOLLY to the pilot (over-count is the safe direction).
  M2b stage-None ledger records: EXCLUDED only when the record's FILE pid is a journal ``_PID`` of km-embed-probe.service
      or km-host-probe.service (p17); every other stage-None record is CHARGED and printed by purpose.
  M1x FOREIGN doc-keyed calls (a stage-tagged call of a document outside the pilot set) — the T0 precondition makes this 0;
      if it is not, it is CHARGED (safe direction) and ALERTED. (Lane addition, FOLD-r3.txt.)
  M3  committed-not-run: UNHELD queued + running jobs of the pilot documents x their stage's p03 rate, + every queued or
      running doc-less job x 2 (regen_pages' measured ~2 calls per job, p13 "1136"/"1137"). HELD jobs leave M3 and are
      printed as H (S2b): they never run while held.
  M4  judgements: the sum of ``items_checked`` in run/dispatch-log.tsv (one call per ITEM CHECKED, R-128-2).

T = M1 + M1x + M2 + M2b + M3 + M4.  Hold line L = STOP - J_RESERVED - MARGIN (S2), J_RESERVED for the pages of the
documents submitted so far (the p14 plan at --case, central by default) unless --j-reserved / --hold-line override it.

Modes (exit 0 under / 20 hold line or S1 refusal / 30 over the cap / 40 not idle / 50 DB guard):
  t0         the T0 PRECONDITION: km job-idle in every stage (0 queued / running / blocked, regen_pages included); records
             T0 in run/meter-state.json only when idle.
  poll       one reading (or ``--loop`` every POLL_S seconds for at most ``--max-s``, returning at the first crossing).
  check      ``--add n``: S1 — exits 20 when T + n > STOP (nothing is dispatched), 30 when T > CAP already.
  probe      R1 rehearsal on a CLOSED window: the same reading over [--since, --until) for a given doc set, plus the
             per-carrier lines and the EXPLAIN of the doc-less usage read; and ``--day D`` reproduces p17's day line.
  s3         the per-document tranche-B gate (fold r3 MINOR-1): reads the measured rates and decides the NEXT B document.
  jreserved  J_RESERVED + L for a label set, projected (--case) or from MEASURED candidate counts (fold r3 MINOR-1).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection

from figpilot import common as C
from figpilot import plan_model as PM

LEDGER_ROOT = Path("/srv/km/derived/gateway-ledger")
TIMER_UNITS = ("km-embed-probe.service", "km-host-probe.service")
TIMER_ACTIVE_UNIT = "km-embed-probe.timer"
STATE_FILE = C.STATE_FILE
#: the pre-registered submission order (fold r3 MINOR-1): tranche A first (P1-a alone = R2, then the rest); tranche B ONE
#: document at a time in this order, the S3 check re-run before each; the FIRST SKIP stops B (no skipping ahead).
A_ORDER = ("P1-a", "P2-a", "P3-a", "P4-a")
B_ORDER = ("P1-b", "P2-b", "P3-b", "P4-b")
ALERT_STAGE_NONE_PER_POLL = 30  # r3 NIT-1 / plan section 5 ALERT
#: the journal window for timer pids opens this long BEFORE T0: km-embed-probe.timer fires every ~15 min (journal
#: 18:57 / 19:12 on 2026-10-10), so a T0-only window reads 0 pids for up to 15 min and would false-alarm (dry run p03).
TIMER_LOOKBACK = timedelta(hours=1)
DOCLESS_PER_JOB = 2.0  # p13 "regen_usage_window rows=1137 calls=2273"
FILE_RE = re.compile(r"-(\d+)\.jsonl$")
#: an open job of a document OUTSIDE the pilot set (the T0 precondition makes this 0): charged at a deliberately large
#: document (30 chunks, 10 figures, 10 pages) and ALERTED.
FOREIGN_FACTS = {"chunks": 30.0, "chunks_ex": 30.0, "figures": 10.0, "pages": 10.0}

#: M3's per-job rates: p03 "pdf_by_type techdoc" (ex/chunk_ex=1.101 fig/figure=1.446 ocr/page=0.278 emb/chunk=0.3288
#: res/doc=20.14 rel/doc=2.02 con/doc=0.25). Stages with no model call carry 0 (p00: usage rows exist only for these 8).
RATE = {
    "extract": ("chunks_ex", 1.101),
    "figure": ("figures", 1.446),
    "ocr": ("pages", 0.278),
    "embed": ("chunks", 0.3288),
    "resolve": ("doc", 20.14),
    "relate": ("doc", 2.02),
    "contradict": ("doc", 0.25),
    "regen_pages": ("doc", DOCLESS_PER_JOB),
}


# ======================================================================================================================
# the ledger
# ======================================================================================================================
@dataclass
class LedgerScanner:
    """Incremental reader of the ledger day directories from ``since``'s day on. It keeps per-file byte offsets and
    consumes COMPLETE lines only, so a 15 s loop re-reads nothing. Counts are keyed (stage, doc_id, pid, purpose)."""

    since: datetime
    until: datetime | None = None
    root: Path = LEDGER_ROOT
    offsets: dict[str, int] = field(default_factory=dict)
    counts: Counter[tuple[str | None, str | None, int, str | None]] = field(default_factory=Counter)
    unparsed: int = 0

    def _days(self, now: datetime) -> Iterable[Path]:
        end = (self.until or now).date()
        d = self.since.date()
        while d <= end:
            yield self.root / d.isoformat()
            d += timedelta(days=1)

    def scan(self, now: datetime | None = None) -> None:
        now = now or datetime.now(self.since.tzinfo)
        for day in self._days(now):
            if not day.is_dir():
                continue
            for f in sorted(day.glob("*.jsonl")):
                m = FILE_RE.search(f.name)
                if not m:
                    continue
                pid = int(m.group(1))
                key = str(f)
                off = self.offsets.get(key, 0)
                with open(f, "rb") as fh:
                    fh.seek(off)
                    data = fh.read()
                end = data.rfind(b"\n")
                if end < 0:
                    continue
                self.offsets[key] = off + end + 1
                for line in data[: end + 1].splitlines():
                    self._one(line, pid)

    def _one(self, line: bytes, pid: int) -> None:
        try:
            r = json.loads(line)
            ts = C.parse_utc(r["ts"])
        except (ValueError, KeyError, TypeError):
            self.unparsed += 1
            return
        if ts < self.since or (self.until is not None and ts >= self.until):
            return
        self.counts[(r.get("stage"), r.get("doc_id"), pid, r.get("purpose"))] += 1


def timer_pids(
    since: datetime,
    until: datetime | None = None,
    run: Callable[..., Any] = subprocess.run,
) -> dict[int, str]:
    """The journal ``_PID`` set of the two timer services in the window (p17's rule)."""
    pids: dict[int, str] = {}
    for unit in TIMER_UNITS:
        argv = [
            "journalctl",
            "-u",
            unit,
            "-o",
            "json",
            "--no-pager",
            "--since",
            since.strftime("%Y-%m-%d %H:%M:%S UTC"),
        ]
        if until is not None:
            argv += ["--until", until.strftime("%Y-%m-%d %H:%M:%S UTC")]
        try:
            out = run(argv, capture_output=True, text=True, check=False).stdout or ""
        except OSError:
            out = ""
        for ln in out.splitlines():
            try:
                pid = int(json.loads(ln).get("_PID", "0"))
            except (ValueError, json.JSONDecodeError, AttributeError):
                continue
            if pid:
                pids[pid] = unit
    return pids


def scan_day_dir(day_dir: Path) -> Counter[tuple[str | None, str | None, int, str | None]]:
    """p17's read: EVERY record of one day directory (no timestamp filter), keyed like :class:`LedgerScanner`."""
    sc = LedgerScanner(datetime.min.replace(tzinfo=C.parse_utc("2000-01-01T00:00:00Z").tzinfo))
    for f in sorted(day_dir.glob("*.jsonl")) if day_dir.is_dir() else []:
        m = FILE_RE.search(f.name)
        if not m:
            continue
        with open(f, "rb") as fh:
            for line in fh.read().splitlines():
                sc._one(line, int(m.group(1)))  # noqa: SLF001
    return sc.counts


def timer_pids_day(day: str, run: Callable[..., Any] = subprocess.run) -> dict[int, str]:
    """p17's journal window, verbatim: ``--since "<day> 00:00:00" --until "<day> 23:59:59"`` (host-local time)."""
    pids: dict[int, str] = {}
    for unit in TIMER_UNITS:
        argv = [
            "journalctl",
            "-u",
            unit,
            "-o",
            "json",
            "--no-pager",
            "--since",
            f"{day} 00:00:00",
            "--until",
            f"{day} 23:59:59",
        ]
        try:
            out = run(argv, capture_output=True, text=True, check=False).stdout or ""
        except OSError:
            out = ""
        for ln in out.splitlines():
            try:
                pid = int(json.loads(ln).get("_PID", "0"))
            except (ValueError, json.JSONDecodeError, AttributeError):
                continue
            if pid:
                pids[pid] = unit
    return pids


def timer_active(run: Callable[..., Any] = subprocess.run) -> bool:
    try:
        out = run(
            ["systemctl", "is-active", TIMER_ACTIVE_UNIT],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return False
    return (out.stdout or "").strip() == "active"


@dataclass
class LedgerSplit:
    doc: Counter[tuple[str, str]]  # (doc_id, stage) for pilot docs
    nodoc: Counter[str]  # stage -> attempts, stage-tagged, doc_id NULL
    foreign: Counter[str]  # stage -> attempts, stage-tagged, doc outside the pilot set
    excluded: Counter[str]  # timer unit -> stage-None attempts excluded
    charged_none: Counter[str]  # purpose -> stage-None attempts charged
    stage_tagged: int


def split_ledger(
    counts: Counter[tuple[str | None, str | None, int, str | None]],
    pilot: set[str],
    pids: dict[int, str],
) -> LedgerSplit:
    s = LedgerSplit(Counter(), Counter(), Counter(), Counter(), Counter(), 0)
    for (stage, doc, pid, purpose), n in counts.items():
        if stage is None:
            if pid in pids:
                s.excluded[pids[pid]] += n
            else:
                s.charged_none[str(purpose)] += n
            continue
        s.stage_tagged += n
        if doc is None:
            s.nodoc[stage] += n
        elif doc in pilot:
            s.doc[(doc, stage)] += n
        else:
            s.foreign[stage] += n
    return s


def p17_line(day: str, split: LedgerSplit, n_pids: int) -> str:
    """p17's exact output line for a day (the R1 known case / known-worse case)."""
    c: Counter[str] = Counter()
    if split.stage_tagged:
        c["stage_tagged"] = split.stage_tagged
    for unit, n in split.excluded.items():
        c[f"excluded_{unit}"] += n
    for purpose, n in split.charged_none.items():
        c[f"CHARGED_stage_none purpose={purpose}"] += n
    return f"[p17] day {day} timer_pids {n_pids} " + " ".join(
        f"{k}={v}" for k, v in sorted(c.items())
    )


# ======================================================================================================================
# the database (every read here is index-backed; the session opener enforces READ ONLY + statement_timeout)
# ======================================================================================================================
def _sa_url(dsn: str) -> str:
    return re.sub(r"^postgres(?:ql)?(?:\+\w+)?://", "postgresql+psycopg://", dsn)


class GuardError(RuntimeError):
    pass


def open_ro(dsn: str, expect_db: str) -> Connection:
    """ONE read-only transaction: SET TRANSACTION READ ONLY first, statement_timeout 30 s, work_mem 16 MB, and the
    database name and read-only flag ASSERTED (PGOPTIONS and an unset DSN are not guards)."""
    eng = create_engine(_sa_url(dsn), pool_pre_ping=False)
    conn = eng.connect()
    conn.execute(text("SET TRANSACTION READ ONLY"))
    conn.execute(text("SET LOCAL statement_timeout = '30s'"))
    conn.execute(text("SET LOCAL work_mem = '16MB'"))
    db, ro = conn.execute(
        text("SELECT current_database(), current_setting('transaction_read_only')")
    ).one()
    if db != expect_db or ro != "on":
        conn.close()
        raise GuardError(f"DB guard: database={db} read_only={ro}, expected {expect_db}/on")
    return conn


def resolve_docs(conn: Connection, shas: dict[str, str]) -> dict[str, str]:
    """``{label: doc_id}`` for the labels whose sha256 is in km (``documents_sha256_key``)."""
    if not shas:
        return {}
    rows = conn.execute(
        text("SELECT sha256, doc_id::text FROM km.documents WHERE sha256 = ANY(:s)"),
        {"s": list(shas.values())},
    ).all()
    by_sha = {r[0]: r[1] for r in rows}
    return {lab: by_sha[sha] for lab, sha in shas.items() if sha in by_sha}


def usage_doc(
    conn: Connection, doc_ids: list[str], since: datetime, until: datetime | None
) -> Counter[tuple[str, str]]:
    out: Counter[tuple[str, str]] = Counter()
    if not doc_ids:
        return out
    rows = conn.execute(
        text(
            "SELECT doc_id::text, stage, coalesce(sum(n_attempts), 0)::bigint FROM km.job_llm_usage"
            " WHERE doc_id = ANY(CAST(:d AS uuid[])) AND created_at >= :s"
            " AND (CAST(:u AS timestamptz) IS NULL OR created_at < :u)"
            " GROUP BY 1, 2"
        ),
        {"d": doc_ids, "s": since, "u": until},
    ).all()
    for doc, stage, n in rows:
        out[(doc, stage)] += int(n)
    return out


NODOC_SQL = (
    "SELECT stage, coalesce(sum(n_attempts), 0)::bigint, count(*) FROM km.job_llm_usage"
    " WHERE created_at >= :s AND (CAST(:u AS timestamptz) IS NULL OR created_at < :u) AND doc_id IS NULL"
    " GROUP BY stage"
)
FOREIGN_SQL = (
    "SELECT stage, coalesce(sum(n_attempts), 0)::bigint FROM km.job_llm_usage"
    " WHERE created_at >= :s AND (CAST(:u AS timestamptz) IS NULL OR created_at < :u) AND doc_id IS NOT NULL"
    " AND NOT (doc_id = ANY(CAST(:d AS uuid[]))) GROUP BY stage"
)


def usage_nodoc(conn: Connection, since: datetime, until: datetime | None) -> Counter[str]:
    out: Counter[str] = Counter()
    for stage, n, _rows in conn.execute(text(NODOC_SQL), {"s": since, "u": until}).all():
        out[str(stage)] += int(n)
    return out


def usage_foreign(
    conn: Connection, doc_ids: list[str], since: datetime, until: datetime | None
) -> Counter[str]:
    out: Counter[str] = Counter()
    rows = conn.execute(text(FOREIGN_SQL), {"s": since, "u": until, "d": doc_ids}).all()
    for stage, n in rows:
        out[str(stage)] += int(n)
    return out


def explain_nodoc(conn: Connection, since: datetime, until: datetime | None) -> list[str]:
    return [
        r[0] for r in conn.execute(text("EXPLAIN " + NODOC_SQL), {"s": since, "u": until}).all()
    ]


def _held(alias: str) -> str:
    from km.orchestrator.hold import held_sql  # the ONE held predicate, never re-spelled

    return held_sql(alias)


def open_jobs(conn: Connection, doc_ids: list[str]) -> list[tuple[str, str, str | None, bool, int]]:
    """Every queued / running job (``jobs_pick_idx`` / ``jobs_running_idx``, both partial on status) plus the pilot
    documents' blocked jobs (``jobs_doc_idx``): ``(stage, status, doc_id, held, n)``."""
    held = _held("j")
    sql = (
        f"SELECT j.stage, j.status, j.doc_id::text, {held}, count(*) FROM km.jobs j WHERE j.status = 'queued'"
        " GROUP BY 1, 2, 3, 4"
        f" UNION ALL SELECT j.stage, j.status, j.doc_id::text, {held}, count(*) FROM km.jobs j"
        " WHERE j.status = 'running' GROUP BY 1, 2, 3, 4"
        f" UNION ALL SELECT j.stage, j.status, j.doc_id::text, {held}, count(*) FROM km.jobs j"
        " WHERE j.doc_id = ANY(CAST(:d AS uuid[])) AND j.status = 'blocked' GROUP BY 1, 2, 3, 4"
    )
    return [
        (str(a), str(b), c, bool(d), int(e))
        for a, b, c, d, e in conn.execute(text(sql), {"d": doc_ids}).all()
    ]


def idle_reading(conn: Connection) -> dict[str, int]:
    """T0: queued / running counts by index; blocked as a LIMIT-1 existence read (no index on 'blocked'; OI-201 bounded)."""
    q = conn.execute(text("SELECT count(*) FROM km.jobs WHERE status = 'queued'")).scalar_one()
    r = conn.execute(text("SELECT count(*) FROM km.jobs WHERE status = 'running'")).scalar_one()
    b = conn.execute(
        text("SELECT count(*) FROM (SELECT 1 FROM km.jobs WHERE status = 'blocked' LIMIT 1) s")
    ).scalar_one()
    return {"queued": int(q), "running": int(r), "blocked_any": int(b)}


def doc_facts(conn: Connection, doc_ids: list[str]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    if not doc_ids:
        return out
    rows = conn.execute(
        text(
            "SELECT d.doc_id::text, coalesce(d.page_count, 0),"
            " CASE WHEN jsonb_typeof(d.meta->'figures') = 'array' THEN jsonb_array_length(d.meta->'figures') END,"
            " (SELECT count(*) FROM km.chunks c WHERE c.doc_id = d.doc_id AND NOT c.graphic_dropped),"
            " (SELECT count(*) FROM km.chunks c WHERE c.doc_id = d.doc_id AND NOT c.graphic_dropped"
            "    AND c.extract_eligible)"
            " FROM km.documents d WHERE d.doc_id = ANY(CAST(:d AS uuid[]))"
        ),
        {"d": doc_ids},
    ).all()
    for doc, pages, figs, ch, chx in rows:
        out[doc] = {
            "pages": float(pages),
            "figures": float(figs) if figs is not None else -1.0,
            "chunks": float(ch),
            "chunks_ex": float(chx),
        }
    return out


# ======================================================================================================================
# the reading
# ======================================================================================================================
def job_cost(stage: str, facts: dict[str, float]) -> float:
    unit, rate = RATE.get(stage, ("none", 0.0))
    if unit == "none":
        return 0.0
    if unit == "doc":
        return rate
    return rate * max(0.0, facts.get(unit, 0.0))


def planned_facts(pages: list[dict[str, Any]]) -> dict[str, float]:
    """A document's facts before parse / chunk land: the p10 central projection from its pre-registered pages."""
    figs = sum(p["figures"] for p in pages)
    chars = sum(p["native_chars"] for p in pages)
    ch = PM.projected_chunks(figs, chars)
    return {"pages": float(len(pages)), "figures": float(figs), "chunks": ch, "chunks_ex": ch}


def merged_facts(db: dict[str, float] | None, planned: dict[str, float]) -> dict[str, float]:
    if not db:
        return dict(planned)
    out = dict(planned)
    if db.get("figures", -1) >= 0 and db.get("pages", 0) > 0:
        out["figures"] = db["figures"]
        out["pages"] = db["pages"]
    if db.get("chunks", 0) > 0:
        out["chunks"], out["chunks_ex"] = db["chunks"], db["chunks_ex"]
    return out


def dispatch_items(log: Path = C.DISPATCH_LOG) -> tuple[int, int, int]:
    """M4: (items_checked, api_requests, rows) from the dispatch log; a malformed row RAISES (never skipped)."""
    if not log.exists():
        return 0, 0, 0
    items = reqs = n = 0
    for i, r in enumerate(C.read_tsv(log), start=2):
        if tuple(r.keys()) != C.DISPATCH_COLUMNS:
            raise ValueError(f"{log}: header is not {C.DISPATCH_COLUMNS}")
        try:
            it = int(r["items_checked"])
            rq = int(r["api_requests"]) if r["api_requests"] not in ("", "pending") else 0
        except ValueError as e:
            raise ValueError(f"{log}:{i}: {e}") from e
        if it < 0 or rq < 0:
            raise ValueError(f"{log}:{i}: negative count")
        items, reqs, n = items + it, reqs + rq, n + 1
    return items, reqs, n


@dataclass
class Reading:
    utc: str
    m1: int
    m1_by_stage: dict[str, int]
    doc_keyed_by_stage_max: int
    m1x: int
    m2: int
    m2_by_stage: dict[str, int]
    m2b: int
    m2b_by_purpose: dict[str, int]
    excluded: dict[str, int]
    committed: float
    held_jobs: int
    held_cost: float
    judgements: int
    api_requests: int
    hold_line: float
    timer_pids: int
    carriers: dict[str, Any]
    alerts: list[str]
    docs_resolved: dict[str, str]
    open_by_stage: dict[str, int]
    unheld_open: int = 0  # UNHELD queued / running / blocked jobs of the pilot documents
    docless_open: int = 0  # queued / running doc-less jobs (regen_pages)

    @property
    def window_closed(self) -> bool:
        """S2b: window close = 0 UNHELD open pilot jobs + 0 open doc-less jobs (held jobs stay held)."""
        return self.unheld_open == 0 and self.docless_open == 0

    @property
    def plane(self) -> int:
        return self.m1 + self.m1x + self.m2 + self.m2b

    @property
    def total(self) -> float:
        return self.plane + self.committed + self.judgements

    def line(self) -> str:
        return (
            f"[meter] {self.utc} plane={self.plane} committed={self.committed:.0f} held={self.held_jobs}"
            f" judgements={self.judgements} total={self.total:.0f} hold_line={self.hold_line:.0f} stop={C.STOP}"
            f" cap={C.CAP} timer_pids={self.timer_pids} charged_stage_none={self.m2b}"
            f" | M1={self.m1} M1x={self.m1x} M2={self.m2} M2b={self.m2b} held_cost={self.held_cost:.0f}"
            f" api_requests={self.api_requests} docs={len(self.docs_resolved)}"
        )

    def exit_code(self) -> int:
        if self.total > C.CAP:
            return C.EXIT_CAP
        if self.plane + self.committed >= self.hold_line:
            return C.EXIT_HOLD
        return C.EXIT_OK


def compute(
    conn: Connection,
    scanner: LedgerScanner,
    shas: dict[str, str],
    pages: list[dict[str, Any]],
    pids: dict[int, str],
    *,
    since: datetime,
    until: datetime | None,
    hold_line: float | None = None,
    j_reserved: float | None = None,
    case: str = "central",
    dispatch_log: Path = C.DISPATCH_LOG,
    timer_is_active: bool = False,
    prev_charged_none: int | None = None,
    now: datetime | None = None,
) -> Reading:
    scanner.scan(now)
    docs = resolve_docs(conn, shas)
    doc_ids = sorted(docs.values())
    split = split_ledger(scanner.counts, set(doc_ids), pids)
    u_doc = usage_doc(conn, doc_ids, since, until)
    u_nodoc = usage_nodoc(conn, since, until)
    u_foreign = usage_foreign(conn, doc_ids, since, until)

    m1_by_stage: Counter[str] = Counter()
    for key in set(split.doc) | set(u_doc):
        m1_by_stage[key[1]] += max(split.doc[key], u_doc[key])
    led_stage: Counter[str] = Counter()
    use_stage: Counter[str] = Counter()
    for (_d, st), n in split.doc.items():
        led_stage[st] += n
    for (_d, st), n in u_doc.items():
        use_stage[st] += n
    by_stage_max = sum(max(led_stage[s], use_stage[s]) for s in set(led_stage) | set(use_stage))
    m2_by_stage = {
        s: max(split.nodoc[s], u_nodoc[s]) for s in sorted(set(split.nodoc) | set(u_nodoc))
    }
    m1x = sum(max(split.foreign[s], u_foreign[s]) for s in set(split.foreign) | set(u_foreign))

    # M3 / H
    by_label_pages: dict[str, list[dict[str, Any]]] = {}
    for p in pages:
        by_label_pages.setdefault(p["label"], []).append(p)
    label_of = {d: lab for lab, d in docs.items()}
    facts_db = doc_facts(conn, doc_ids)
    committed = held_cost = 0.0
    held_jobs = 0
    open_by_stage: Counter[str] = Counter()
    foreign_jobs = unheld_open = docless_open = 0
    for stage, status, doc, held, n in open_jobs(conn, doc_ids):
        open_by_stage[f"{stage}:{status}{':held' if held else ''}"] += n
        if doc is None:
            committed += n * DOCLESS_PER_JOB
            docless_open += n
            continue
        if doc not in label_of:
            foreign_jobs += n
            committed += n * job_cost(stage, FOREIGN_FACTS)
            continue
        f = merged_facts(facts_db.get(doc), planned_facts(by_label_pages.get(label_of[doc], [])))
        cost = n * job_cost(stage, f)
        if held:
            held_jobs += n
            held_cost += cost
        else:
            committed += cost
            unheld_open += n

    if hold_line is None:
        if j_reserved is None:
            sub = [p for p in pages if p["label"] in docs] or [
                p for p in pages if p["tranche"] == "a"
            ]
            j_reserved = PM.j_reserved(sub, case)
        hold_line = PM.hold_line(j_reserved)

    items, reqs, _n = dispatch_items(dispatch_log)
    m2b = sum(split.charged_none.values())
    alerts: list[str] = []
    delta = m2b - (prev_charged_none or 0) if prev_charged_none is not None else m2b
    if delta > ALERT_STAGE_NONE_PER_POLL:
        alerts.append(f"charged_stage_none_spike delta={delta} > {ALERT_STAGE_NONE_PER_POLL}")
    if not pids and timer_is_active:
        alerts.append(f"timer_pids=0 while {TIMER_ACTIVE_UNIT} is active (exclusion failure)")
    if m1x or foreign_jobs:
        alerts.append(f"foreign_calls={m1x} foreign_open_jobs={foreign_jobs} (T0 store drift)")
    return Reading(
        utc=C.utc_now(),
        m1=sum(m1_by_stage.values()),
        m1_by_stage=dict(sorted(m1_by_stage.items())),
        doc_keyed_by_stage_max=by_stage_max,
        m1x=m1x,
        m2=sum(m2_by_stage.values()),
        m2_by_stage=m2_by_stage,
        m2b=m2b,
        m2b_by_purpose=dict(sorted(split.charged_none.items())),
        excluded=dict(sorted(split.excluded.items())),
        committed=committed,
        held_jobs=held_jobs,
        held_cost=held_cost,
        judgements=items,
        api_requests=reqs,
        hold_line=hold_line,
        timer_pids=len(pids),
        carriers={
            "ledger_doc_by_stage": dict(sorted(led_stage.items())),
            "usage_doc_by_stage": dict(sorted(use_stage.items())),
            "ledger_nodoc_by_stage": dict(sorted(split.nodoc.items())),
            "usage_nodoc_by_stage": dict(sorted(u_nodoc.items())),
            "ledger_unparsed": scanner.unparsed,
        },
        alerts=alerts,
        docs_resolved=docs,
        open_by_stage=dict(sorted(open_by_stage.items())),
        unheld_open=unheld_open,
        docless_open=docless_open,
    )


# ======================================================================================================================
# state + CLI
# ======================================================================================================================
def load_state(p: Path = STATE_FILE) -> dict[str, Any]:
    return C.load_state(p)


def save_state(st: dict[str, Any], p: Path = STATE_FILE) -> None:
    C.save_state(st, p)


def _shas(a: argparse.Namespace) -> dict[str, str]:
    if a.staging_tsv:
        return C.staging_labels(Path(a.staging_tsv))
    return {}


def _since(a: argparse.Namespace, st: dict[str, Any]) -> datetime:
    if getattr(a, "since", None):
        return C.parse_utc(a.since)
    if "t0" not in st:
        raise SystemExit("no T0 recorded: run `meter.py t0` first (or pass --since)")
    return C.parse_utc(st["t0"])


def _print_reading(rd: Reading, verbose: bool) -> None:
    print(rd.line())
    print(
        f"[meter-window] unheld_open={rd.unheld_open} docless_open={rd.docless_open} held_open={rd.held_jobs}"
        f" closed={rd.window_closed and bool(rd.docs_resolved)}"
    )
    for a in rd.alerts:
        print(f"[meter-ALERT] {a}")
    if verbose:
        print(f"[meter-M1] by_stage {json.dumps(rd.m1_by_stage, sort_keys=True)}")
        print(f"[meter-M1] doc_keyed_by_stage_max={rd.doc_keyed_by_stage_max}")
        print(f"[meter-M2] by_stage {json.dumps(rd.m2_by_stage, sort_keys=True)}")
        print(f"[meter-M2b] charged_by_purpose {json.dumps(rd.m2b_by_purpose, sort_keys=True)}")
        print(f"[meter-M2b] excluded_by_unit {json.dumps(rd.excluded, sort_keys=True)}")
        print(f"[meter-carriers] {json.dumps(rd.carriers, sort_keys=True)}")
        print(f"[meter-open] {json.dumps(rd.open_by_stage, sort_keys=True)}")
        print(f"[meter-docs] resolved={sorted(rd.docs_resolved)}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="meter.py", description=__doc__.split("\n")[0])
    ap.add_argument("mode", choices=("t0", "poll", "check", "probe", "s3", "jreserved"))
    ap.add_argument("--dsn", default=None, help="default: $KM_DATABASE_URL")
    ap.add_argument("--expect-db", default="km")
    ap.add_argument(
        "--staging-tsv", default=None, help="the s128f staging-files.tsv (label <- file name)"
    )
    ap.add_argument(
        "--doc-ids-file",
        default=None,
        help="probe: one doc_id per line (a closed window's doc set)",
    )
    ap.add_argument("--since", default=None)
    ap.add_argument("--until", default=None)
    ap.add_argument(
        "--day", action="append", default=[], help="probe: reproduce p17's line for a CLOSED day"
    )
    ap.add_argument("--add", type=int, default=None)
    ap.add_argument("--case", default="central", choices=PM.CASES)
    ap.add_argument("--j-reserved", type=float, default=None)
    ap.add_argument("--hold-line", type=float, default=None)
    ap.add_argument("--labels", default=None, help="jreserved/s3: comma list of ingested labels")
    ap.add_argument("--next", dest="next_label", default=None, help="s3: the B document to decide")
    ap.add_argument(
        "--measured", default=None, help="jreserved: n_img,n_txt_pool,n_pages from the candidates"
    )
    ap.add_argument("--dispatch-log", default=str(C.DISPATCH_LOG))
    ap.add_argument("--ledger-root", default=str(LEDGER_ROOT))
    ap.add_argument("--state", default=str(STATE_FILE))
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--max-s", type=int, default=540)
    ap.add_argument("--interval", type=int, default=C.POLL_S)
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument(
        "--allow-open", action="store_true", help="s3: decide while pilot jobs are still open"
    )
    a = ap.parse_args(argv)

    if (
        a.expect_db == "km"
        and a.mode in ("poll", "check", "s3")
        and (a.hold_line is not None or a.j_reserved is not None)
    ):
        # branch r1 NIT-5: an override of L / J_RESERVED is a PROBE / rehearsal knob, never a live reading on km
        print(
            "REFUSED: --hold-line / --j-reserved are refused on km for poll / check / s3 (probe or a clone only)",
            file=sys.stderr,
        )
        return C.EXIT_USAGE
    pages = PM.pilot_pages()
    state_p = Path(a.state)
    st = load_state(state_p)

    if a.mode == "jreserved":
        labels = set((a.labels or "").split(",")) - {""}
        sub = [p for p in pages if p["label"] in labels]
        if a.measured:
            n_img, n_txt, n_pages = (int(x) for x in a.measured.split(","))
            jr = PM.j_reserved_measured(n_img, n_txt, n_pages)
            how = f"measured n_img={n_img} n_txt_pool={n_txt} n_pages={n_pages}"
        else:
            jr = PM.j_reserved(sub, a.case)
            how = f"projected case={a.case} pages={len(sub)}"
        print(
            f"[meter-jreserved] labels={sorted(labels)} {how} J_RESERVED={jr:.0f} MARGIN={C.MARGIN}"
            f" hold_line={PM.hold_line(jr):.0f}"
        )
        return C.EXIT_OK

    dsn = a.dsn or os.environ.get("KM_DATABASE_URL")
    if not dsn:
        print("REFUSED: no DSN (an unset KM_DATABASE_URL is not a guard)", file=sys.stderr)
        return C.EXIT_USAGE
    try:
        conn = open_ro(dsn, a.expect_db)
    except GuardError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return C.EXIT_GUARD
    try:
        return _run(a, conn, pages, st, state_p)
    finally:
        conn.rollback()
        conn.close()


def _run(
    a: argparse.Namespace,
    conn: Connection,
    pages: list[dict[str, Any]],
    st: dict[str, Any],
    state_p: Path,
) -> int:
    if a.mode == "t0":
        idle = idle_reading(conn)
        print(
            f"[meter-t0] queued={idle['queued']} running={idle['running']} blocked_any={idle['blocked_any']}"
        )
        if any(idle.values()):
            print("[meter-t0] NOT IDLE — no submit (a foreign tail would be charged to the pilot)")
            return C.EXIT_NOT_IDLE
        st["t0"] = C.utc_now()
        st.pop("last_charged_none", None)
        save_state(st, state_p)
        print(f"[meter-t0] IDLE — T0={st['t0']} recorded in {state_p}")
        return C.EXIT_OK

    if a.mode == "probe" and a.day:
        rc = C.EXIT_OK
        for day in a.day:
            counts = scan_day_dir(Path(a.ledger_root) / day)
            pids = timer_pids_day(day)
            print(p17_line(day, split_ledger(counts, set(), pids), len(pids)))
        return rc

    since = _since(a, st)
    until = C.parse_utc(a.until) if a.until else None
    shas = _shas(a)
    if a.doc_ids_file:
        ids = [ln.strip() for ln in open(a.doc_ids_file, encoding="utf-8") if ln.strip()]
        rows = conn.execute(
            text(
                "SELECT sha256, doc_id::text FROM km.documents WHERE doc_id = ANY(CAST(:d AS uuid[]))"
            ),
            {"d": ids},
        ).all()
        shas = {f"doc{i:02d}": r[0] for i, r in enumerate(sorted(rows, key=lambda r: r[1]))}

    if a.mode == "probe":
        sc = LedgerScanner(since, until, root=Path(a.ledger_root))
        pids = timer_pids(since - TIMER_LOOKBACK, until)
        rd = compute(
            conn,
            sc,
            shas,
            pages,
            pids,
            since=since,
            until=until,
            hold_line=a.hold_line,
            j_reserved=a.j_reserved,
            case=a.case,
            dispatch_log=Path(a.dispatch_log),
        )
        _print_reading(rd, verbose=True)
        for ln in explain_nodoc(conn, since, until):
            print(f"[meter-explain-M2] {ln}")
        return C.EXIT_OK

    if a.mode == "s3":
        return _s3(a, conn, pages, st, since)

    sc = LedgerScanner(since, until, root=Path(a.ledger_root))
    t_end = time.monotonic() + a.max_s
    while True:
        pids = timer_pids(since - TIMER_LOOKBACK, until)
        rd = compute(
            conn,
            sc,
            shas,
            pages,
            pids,
            since=since,
            until=until,
            hold_line=a.hold_line,
            j_reserved=a.j_reserved,
            case=a.case,
            dispatch_log=Path(a.dispatch_log),
            timer_is_active=timer_active(),
            prev_charged_none=st.get("last_charged_none"),
        )
        st["last_charged_none"] = rd.m2b
        st["last_total"] = rd.total
        st["last_utc"] = rd.utc
        save_state(st, state_p)
        if a.mode == "check":
            n = int(a.add or 0)
            after = rd.total + n
            verdict = "OK" if after <= C.STOP and rd.total <= C.CAP else "REFUSE"
            print(
                f"[meter-check] {rd.utc} total={rd.total:.0f} add={n} after={after:.0f} stop={C.STOP}"
                f" cap={C.CAP} verdict={verdict}"
            )
            for al in rd.alerts:
                print(f"[meter-ALERT] {al}")
            if rd.total > C.CAP:
                return C.EXIT_CAP
            return C.EXIT_OK if after <= C.STOP else C.EXIT_HOLD
        _print_reading(rd, a.verbose)
        rc = rd.exit_code()
        if rc in (C.EXIT_HOLD, C.EXIT_CAP):
            st["hold_fired"] = rd.utc  # S2: nothing more is submitted this session (s3 refuses)
            save_state(st, state_p)
        done = rd.window_closed and bool(rd.docs_resolved)
        if rc != C.EXIT_OK or done or not a.loop or time.monotonic() + a.interval > t_end:
            if rc == C.EXIT_HOLD:
                print(
                    "[meter] HOLD LINE CROSSED (S2): hold every pilot document NOW (km jobs hold --doc-id <id> --apply)"
                    " and submit nothing more"
                )
            if rc == C.EXIT_CAP:
                print("[meter] T > CAP (S4): INCIDENT — relay at once")
            return rc
        conn.rollback()
        time.sleep(a.interval)
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))


def measured_rates(
    rd: Reading, facts: dict[str, dict[str, float]], pages: list[dict[str, Any]], labels: list[str]
) -> PM.Rates:
    chunks = sum(facts[d]["chunks"] for d in facts)
    figs = sum(max(0.0, facts[d]["figures"]) for d in facts)
    ocr_pages = sum(p["ocr"] for p in pages if p["label"] in labels)
    s = rd.m1_by_stage
    cp = sum(s.get(k, 0) for k in ("extract", "resolve", "relate", "contradict"))
    proj = sum(
        PM.projected_chunks(p["figures"], p["native_chars"]) for p in pages if p["label"] in labels
    )
    regen = (
        rd.m2
    )  # every doc-less stage-tagged call (regen_pages in practice): R_A = doc-less / claim-plane
    return PM.Rates(
        claimplane_per_chunk=cp / chunks if chunks else 2.65,
        embed_per_chunk=s.get("embed", 0) / chunks if chunks else 0.33,
        figure_per_figure=s.get("figure", 0) / figs if figs else 1.45,
        ocr_per_page=s.get("ocr", 0) / ocr_pages if ocr_pages else 3.0,
        regen_r=regen / cp if cp else 3.0,
        chunks_per_projected_chunk=chunks / proj if proj else 1.0,
    )


def _s3(
    a: argparse.Namespace,
    conn: Connection,
    pages: list[dict[str, Any]],
    st: dict[str, Any],
    since: datetime,
) -> int:
    if not a.next_label:
        print("REFUSED: s3 needs --next P<n>-b", file=sys.stderr)
        return C.EXIT_USAGE
    if st.get("hold_fired"):
        print(
            f"[meter-s3] verdict=SKIP next={a.next_label}: the hold line fired at {st['hold_fired']} — submit nothing more (S2)"
        )
        return C.EXIT_HOLD
    shas = _shas(a)
    sc = LedgerScanner(since, None, root=Path(a.ledger_root))
    pids = timer_pids(since - TIMER_LOOKBACK, None)
    rd = compute(
        conn,
        sc,
        shas,
        pages,
        pids,
        since=since,
        until=None,
        hold_line=a.hold_line,
        j_reserved=a.j_reserved,
        case=a.case,
        dispatch_log=Path(a.dispatch_log),
    )
    _print_reading(rd, a.verbose)
    if not rd.window_closed and not a.allow_open:
        print(
            f"[meter-s3] REFUSED: unheld_open={rd.unheld_open} docless_open={rd.docless_open} — S3 is decided after the"
            " previous document drains (window closed)"
        )
        return C.EXIT_USAGE
    ingested = sorted(rd.docs_resolved)
    if st.get("b_stopped"):
        print(
            f"[meter-s3] verdict=SKIP next={a.next_label}: tranche B stopped at {st['b_stopped']} (no skipping ahead)"
        )
        return C.EXIT_HOLD
    if not all(lab in ingested for lab in A_ORDER):
        print(
            f"[meter-s3] REFUSED: tranche A is not wholly in km ({sorted(set(A_ORDER) - set(ingested))} missing)"
        )
        return C.EXIT_USAGE
    expected = next((lab for lab in B_ORDER if lab not in ingested), None)
    if a.next_label != expected:
        print(
            f"[meter-s3] REFUSED: the next B document is {expected} (pre-registered order {B_ORDER}), not {a.next_label}"
        )
        return C.EXIT_USAGE
    facts = doc_facts(conn, sorted(rd.docs_resolved.values()))
    rates = measured_rates(rd, facts, pages, ingested)
    dec = PM.s3_next(
        a.next_label,
        rd.total,
        [p for p in pages if p["label"] in ingested],
        [p for p in pages if p["label"] == a.next_label],
        rates,
        a.case,
    )
    if not dec.submit:
        st["b_stopped"] = dec.label
        save_state(st, Path(a.state))
    print(
        f"[meter-s3] next={dec.label} spent={dec.spent:.0f} projected={dec.projected:.0f} j_reserved={dec.j_reserved:.0f}"
        f" overhead={dec.overhead} margin={dec.margin} total={dec.total:.0f} stop={C.STOP}"
        f" verdict={'SUBMIT' if dec.submit else 'SKIP'} rates={json.dumps(rates.__dict__, sort_keys=True)}"
    )
    return C.EXIT_OK if dec.submit else C.EXIT_HOLD


if __name__ == "__main__":
    raise SystemExit(main())
