"""F-CENSUS reads A3 and B1 — the store (design: CENSUS-DESIGN.md, section 4). MUST RUN BEFORE THE WAVE 10 RESET:
the reset erases every row this tool counts.

    set -a; . /etc/km/env; set +a
    python -m d3census.store --expect-database <name> --out <file> --explain   # plans only, no row read
    python -m d3census.store --expect-database <name> --out <file>             # the read
    ... --replace     # only then may an existing output, or the read's existing local-only files, be replaced

A re-run never replaces a read silently: when the output file exists, or (for the read) either local-only file beside
it, the tool refuses before it connects, unless ``--replace`` is given. After the Wave 10 reset the same command would
otherwise turn the read of record and the frame's only inputs into an empty census (review r2, finding 5).

How it is bounded. The tool refuses a database whose name is not the one given. Every statement runs in its OWN
transaction that is opened ``BEGIN READ ONLY`` and sets a local statement timeout; the transaction is ended before
the next statement, so no snapshot is held across the walk and a statement that fails or times out loses that
statement only — it is counted in the output, never fatal. Every statement is one SELECT with a LIMIT whose reach is
printed (``complete True / False``). The plans are committed beside the read: on km six of the seven statements
are index scans and the audit-log walk is a primary-key window; the support-judge statement is a sequential scan of
the documents table (about 1,200 rows), because its key test has no index. No statement aggregates
(the two bounds of the audit log's key apart): the rows are whole numbers and identifiers, and the counting is done
here, so a value of the wrong type is counted as malformed where a cast in SQL would have failed the statement.

What is never selected: the unparsed-reply examples on a disambiguator row; the ``detail``, ``arm`` or any other key
of a figure-list entry but ``path`` and ``reason``; any name, title, passage or vector.

What is written. The tracked output: counts and code-shaped tokens. Beside it, under ``local-only/``: one row per
live document (its ids, source type, language, page count and figure counters) and one row per listed figure (crop
path and reason code) — the inputs of the figure sampling frame (``d3census.figures_frame``).
"""

from __future__ import annotations

import argparse
import json
import os
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, LiteralString, Protocol, cast

from . import NON_CODE, code, whole

__all__ = [
    "NON_CODE",
    "STATEMENTS",
    "Failed",
    "PgSession",
    "Rows",
    "Session",
    "explain",
    "main",
    "statement_problems",
    "take",
]

TIMEOUT = "30s"
#: primary-key window of the audit-log walk (the audit log has no index on this action)
WINDOW = 200_000
MAX_WINDOWS = 400
DOC_LIMIT = 5_000
EVENT_LIMIT = 100_000
LISTED_LIMIT = 250_000
WINDOW_ROW_LIMIT = 50_000

#: the ten uncapped per-document figure counters
FIGURE_KEYS = (
    "figure_refused_n",
    "figure_scaffold_only_n",
    "figure_furniture_only_n",
    "figure_cut_kept_n",
    "figure_cut_retry_n",
    "figure_calls_unrecorded_n",
    "figure_analyzer_cut_blocked_n",
    "figure_analyzer_stop_blocked_n",
    "figure_analyzer_error_n",
    "figure_analyzer_withheld_n",
)
#: the four capped per-document figure lists (an entry carries a crop path; a refusal also a reason code)
FIGURE_LISTS = (
    "figure_refused",
    "figure_scaffold_only",
    "figure_furniture_only",
    "figure_analyzer_withheld",
)
FIGURE_CLASSES = (
    "ingest.figure_text_unparsed",
    "ingest.figure_text_scaffold_only",
    "ingest.figure_text_furniture_only",
    "ingest.figure_text_analyzer_withheld",
)
DISAMBIG_KEYS = ("calls", "pick", "new", "unparsed", "empty")

_LIVE = "d.status IN ('active', 'degraded')"

#: (b) one row per figure degradation event (index: class, ts). A row is written once per EVENT and only for a
#: document that had one, so a re-run document has one row per run: sums over rows are a volume of events.
SQL_FIGURE_EVENTS = f"""
SELECT g.id, g.class, g.subject_id, g.ts::date::text AS day, g.detail->'figures' AS figures,
       g.detail->'accepted' AS accepted,
       CASE WHEN jsonb_typeof(g.detail->'by_reason') = 'object' THEN g.detail->'by_reason' END AS by_reason
  FROM km.degradations g
 WHERE g.class = ANY (ARRAY[{", ".join(repr(c) for c in FIGURE_CLASSES)}])
 ORDER BY g.class, g.ts DESC
 LIMIT {EVENT_LIMIT + 1}
"""

#: (d) the support judge's per-document counters, present only when a pass ran the judge (on km a sequential scan of
#: the documents table, about 1,200 rows: CENSUS-RESULTS.txt section 1)
SQL_JUDGE = f"""
SELECT d.doc_id::text AS doc_id, d.meta->'extract_grounding'->'support_judge' AS counters
  FROM km.documents d
 WHERE {_LIVE} AND d.meta->'extract_grounding' ? 'support_judge'
 ORDER BY d.doc_id
 LIMIT {DOC_LIMIT + 1}
"""

#: (a) one row per live document: the uncapped figure counters and the list cap (live-documents index)
SQL_FIGURE_DOCS = f"""
SELECT d.doc_id::text AS doc_id, d.sha256, d.source_type::text AS source_type, d.language,
       d.page_count AS pages, d.meta->'figure_refused_capped_at' AS list_cap,
       {", ".join(f"d.meta->'{k}' AS {k}" for k in FIGURE_KEYS)}
  FROM km.documents d
 WHERE {_LIVE}
 ORDER BY d.doc_id
 LIMIT {DOC_LIMIT + 1}
"""

#: (a2) one row per LISTED figure of a live document: of each entry of the four capped lists ONLY the crop path and
#: the reason code (live-documents index; the lists are unnested, the entries never returned whole)
SQL_FIGURE_LISTED = f"""
SELECT d.doc_id::text AS doc_id, d.sha256, l.key AS list, e.elem->>'path' AS path, e.elem->>'reason' AS reason
  FROM km.documents d
 CROSS JOIN (VALUES {", ".join(f"('{k}')" for k in FIGURE_LISTS)}) AS l(key)
 CROSS JOIN LATERAL jsonb_array_elements(
       CASE WHEN jsonb_typeof(d.meta->l.key) = 'array' THEN d.meta->l.key ELSE '[]'::jsonb END
       ) WITH ORDINALITY AS e(elem, ord)
 WHERE {_LIVE}
 ORDER BY d.doc_id, l.key, e.ord
 LIMIT {LISTED_LIMIT + 1}
"""

#: (s) every document's id and status (the documents' primary key): the degradation rows outlive the documents they
#: were written for, so the figure events are also counted by what their document is today
ALL_DOC_LIMIT = 50_000
SQL_DOC_STATUS = f"""
SELECT d.doc_id::text AS doc_id, d.status::text AS status
  FROM km.documents d
 ORDER BY d.doc_id
 LIMIT {ALL_DOC_LIMIT + 1}
"""

#: (e) the bounds of the audit log's key (its primary-key index)
SQL_AUDIT_BOUNDS = (
    "SELECT COALESCE(min(a.id), 0) AS lo, COALESCE(max(a.id), 0) AS hi FROM km.audit_log a LIMIT 1"
)

#: (e) disambiguator rows of one primary-key window: one row per document resolve, whole numbers only
SQL_DISAMBIG_WINDOW = f"""
SELECT a.id, a.ref->>'doc_id' AS doc_id, a.ref->>'resolver_version' AS resolver_version,
       {", ".join(f"a.ref->'{k}' AS n_{k}" for k in DISAMBIG_KEYS)}
  FROM km.audit_log a
 WHERE a.id >= %(lo)s AND a.id < %(hi)s AND a.action = 'resolver.disambiguator'
 ORDER BY a.id
 LIMIT {WINDOW_ROW_LIMIT + 1}
"""

STATEMENTS: dict[str, str] = {
    "document status": SQL_DOC_STATUS,
    "figure classes": SQL_FIGURE_EVENTS,
    "support judge counters": SQL_JUDGE,
    "figure counters per document": SQL_FIGURE_DOCS,
    "figure lists per document": SQL_FIGURE_LISTED,
    "audit log bounds": SQL_AUDIT_BOUNDS,
    "disambiguator window": SQL_DISAMBIG_WINDOW,
}

_WRITE = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|copy|vacuum|analyze|lock|set|call|do)\b",
    re.I,
)
_AGGREGATE = re.compile(
    r"\b(sum|avg|count|string_agg|array_agg|jsonb_agg|json_agg|jsonb_object_agg)\s*\(", re.I
)
_FORBIDDEN = re.compile(
    r"embedding|unparsed_examples|canonical_name|\btitle\b|\bfilename\b|\bchunks\b|\bclaims\b|'detail'|'reply'"
    r"|meta\s*->>?\s*'figure_(?:refused|scaffold_only|furniture_only|analyzer_withheld)'",
    re.I,
)


def statement_problems(sql: str) -> list[str]:
    """Why ``sql`` is not one bounded, read-only, count-and-identifier SELECT of this tool (empty when it is)."""
    body = sql.strip()
    problems = []
    if not body.upper().startswith("SELECT"):
        problems.append("not a SELECT")
    if ";" in body:
        problems.append("more than one statement")
    if _WRITE.search(body):
        problems.append("a write or session keyword")
    if not re.search(r"\bLIMIT\s+\d+\s*$", body, re.I):
        problems.append("no trailing LIMIT")
    if _AGGREGATE.search(body):
        problems.append("an aggregate")
    if _FORBIDDEN.search(body):
        problems.append("a column or key this tool never selects")
    return problems


@dataclass(frozen=True)
class Rows:
    columns: tuple[str, ...]
    rows: list[tuple[Any, ...]]

    def dicts(self) -> list[dict[str, Any]]:
        return [dict(zip(self.columns, r, strict=True)) for r in self.rows]


@dataclass(frozen=True)
class Failed:
    """A statement that did not return: the server's five-character state and the error class — never its text."""

    sqlstate: str
    kind: str


class Session(Protocol):
    @property
    def database(self) -> str: ...

    def run(self, sql: str, params: Mapping[str, object] | None = None) -> Rows | Failed: ...


class PgSession:
    """One connection; every :meth:`run` is its own ``BEGIN READ ONLY`` transaction with a local statement timeout,
    and sends ONE statement (a string that holds a ``;`` is refused before anything is sent)."""

    def __init__(self, dsn: str, *, expect_database: str, timeout: str = TIMEOUT) -> None:
        import psycopg

        if not re.fullmatch(r"\d+(ms|s)", timeout):
            raise ValueError(f"timeout must be like 30s or 500ms (got {timeout!r})")
        self._psycopg = psycopg
        self._timeout = timeout
        self._conn = psycopg.connect(
            dsn.replace("postgresql+psycopg://", "postgresql://"), autocommit=True
        )
        with self._conn.cursor() as cur:
            cur.execute("SELECT current_database()")
            row = cur.fetchone()
        self.database = str(row[0]) if row else ""
        if self.database != expect_database:
            self._conn.close()
            raise SystemExit(
                f"refusing: connected to database {self.database!r}, expected {expect_database!r}"
            )
        with self._conn.cursor() as cur:
            # the session's own default as well: a transaction this class did not open would be read-only too
            cur.execute("SET default_transaction_read_only = on")

    def run(self, sql: str, params: Mapping[str, object] | None = None) -> Rows | Failed:
        if ";" in sql:
            # two statements in one string could END the read-only transaction and then write: nothing is sent
            return Failed(sqlstate="", kind="RefusedMoreThanOneStatement")
        with self._conn.cursor() as cur:
            cur.execute("BEGIN READ ONLY")
            try:
                cur.execute(f"SET LOCAL statement_timeout = '{self._timeout}'")
                cur.execute("SELECT current_setting('transaction_read_only')")
                row = cur.fetchone()
                if row is None or row[0] != "on":
                    raise SystemExit("refusing: the transaction is not read-only")
                # the statement is one of this module's own constants (or its EXPLAIN): never caller text
                cur.execute(cast("LiteralString", sql), dict(params) if params else None)
                columns = tuple(d.name for d in cur.description or ())
                return Rows(columns, [tuple(r) for r in cur.fetchall()])
            except self._psycopg.Error as exc:
                return Failed(sqlstate=str(exc.sqlstate or ""), kind=type(exc).__name__)
            finally:
                cur.execute("ROLLBACK")

    def close(self) -> None:
        self._conn.close()


def _failed(name: str, res: Failed) -> str:
    return f"census-store group failed {name} | sqlstate {res.sqlstate} ({res.kind}); nothing of this group was read"


def _cut(rows: list[dict[str, Any]], limit: int) -> tuple[list[dict[str, Any]], bool]:
    return rows[:limit], len(rows) <= limit


LIVE_STATUSES = ("active", "degraded")
#: the two local-only files the read writes beside its output (the inputs of the figure sampling frame)
SIDE_FILES = ("figure-counters-per-document.jsonl", "figure-lists-per-document.jsonl")


def _doc_status(session: Session) -> tuple[list[str], dict[str, str] | None]:
    """Every document's status by id (``None`` when the statement failed or was cut)."""
    name = "document status"
    res = session.run(SQL_DOC_STATUS)
    if isinstance(res, Failed):
        return [_failed(name, res)], None
    rows, complete = _cut(res.dicts(), ALL_DOC_LIMIT)
    by = Counter(code(r["status"]) for r in rows)
    line = (
        f"census-store {name} | documents {len(rows)} (LIMIT {ALL_DOC_LIMIT}, complete {complete}) by status "
        f"{json.dumps(dict(sorted(by.items())))}"
    )
    return [line], ({str(r["doc_id"]): code(r["status"]) for r in rows} if complete else None)


def _figure_events(
    session: Session, status_of: dict[str, str] | None, live_ids: set[str] | None
) -> list[str]:
    """``status_of`` is every document's status by id (``None`` when that group was not read): the degradation rows
    outlive the documents they were written for, so each sum is also given on live documents, and the events are
    counted by what their document is today (``absent``: no document row has that id). ``live_ids`` is the fallback
    for the live sums when only the per-document group was read."""
    live = (
        live_ids if status_of is None else {d for d, st in status_of.items() if st in LIVE_STATUSES}
    )
    res = session.run(SQL_FIGURE_EVENTS)
    if isinstance(res, Failed):
        return [_failed("figure classes", res)]
    rows, complete = _cut(res.dicts(), EVENT_LIMIT)
    lines = []
    reasons: Counter[str] = Counter()
    reasons_live: Counter[str] = Counter()
    for cls in FIGURE_CLASSES:
        mine = [r for r in rows if r["class"] == cls]
        sums = {"all": [0, 0], "live": [0, 0]}
        malformed = live_events = 0
        live_docs: set[str] = set()
        by_status: Counter[str] = Counter()
        for r in mine:
            if status_of is not None:
                by_status[status_of.get(str(r["subject_id"]), "absent")] += 1
            is_live = live is not None and r["subject_id"] in live
            live_events += int(is_live)
            if is_live:
                live_docs.add(r["subject_id"])
            for at, key in enumerate(("figures", "accepted")):
                n = whole(r[key])
                if n is None:
                    malformed += 1
                    continue
                sums["all"][at] += n
                if is_live:
                    sums["live"][at] += n
            if cls == FIGURE_CLASSES[0] and isinstance(r["by_reason"], dict):
                for reason, n in r["by_reason"].items():
                    count = whole(n)
                    if count is None:
                        malformed += 1
                        continue
                    reasons[code(reason) or NON_CODE] += count
                    if is_live:
                        reasons_live[code(reason) or NON_CODE] += count
        days = sorted({code(r["day"]) for r in mine})
        on_live = (
            "not read (both document groups failed)"
            if live is None
            else f"events {live_events} documents {len(live_docs)} figures_seen {sums['live'][0]} "
            f"figures_accepted {sums['live'][1]}; events by document status today "
            + ("not read" if status_of is None else json.dumps(dict(sorted(by_status.items()))))
        )
        lines.append(
            f"census-store figure class {cls} | events {len(mine)} documents "
            f"{len({r['subject_id'] for r in mine})} figures_seen_summed_over_events {sums['all'][0]} "
            f"figures_accepted_summed_over_events {sums['all'][1]} malformed values {malformed}; on live documents: "
            f"{on_live}; event days {days[0] if days else 'none'}..{days[-1] if days else 'none'} "
            f"({len(days)} distinct) (sums are PER EVENT: a re-run document counts once per run, and a row outlives "
            "its document; a volume of events, never a count of figures)"
        )
    lines.append(
        f"census-store figure classes | event rows {len(rows)} (LIMIT {EVENT_LIMIT}, complete {complete})"
    )
    lines.append(
        "census-store figure refusal reasons | per event, on the unparsed class; figures by reason "
        + json.dumps(dict(sorted(reasons.items())))
        + "; on live documents "
        + ("not read" if live is None else json.dumps(dict(sorted(reasons_live.items()))))
    )
    return lines


def _judge(session: Session) -> list[str]:
    res = session.run(SQL_JUDGE)
    if isinstance(res, Failed):
        return [_failed("support judge counters", res)]
    rows, complete = _cut(res.dicts(), DOC_LIMIT)
    sums: Counter[str] = Counter()
    docs: Counter[str] = Counter()
    malformed = 0
    for r in rows:
        counters = r["counters"]
        if not isinstance(counters, dict):
            malformed += 1
            continue
        for name, value in counters.items():
            n = whole(value)
            if n is None or code(name) in ("", NON_CODE):
                malformed += 1
                continue
            sums[name] += n
            docs[name] += 1
    return [
        f"census-store support judge counters | documents {len(rows)} (LIMIT {DOC_LIMIT}, complete {complete}) "
        f"malformed values {malformed}; sums {json.dumps(dict(sorted(sums.items())))}; documents by counter "
        f"{json.dumps(dict(sorted(docs.items())))}"
    ]


def _figure_docs(session: Session, side_dir: Path) -> tuple[list[str], set[str] | None]:
    name = "figure counters per document"
    res = session.run(SQL_FIGURE_DOCS)
    if isinstance(res, Failed):
        return [_failed(name, res)], None
    rows, complete = _cut(res.dicts(), DOC_LIMIT)
    totals: Counter[str] = Counter({k: 0 for k in FIGURE_KEYS})
    by_source: Counter[str] = Counter()
    by_language: Counter[str] = Counter()
    with_figure = past_cap = malformed = 0
    out_rows = []
    for r in rows:
        clean: dict[str, Any] = {
            "doc_id": r["doc_id"],
            "sha256": r["sha256"],
            "source_type": code(r["source_type"]),
            "language": code(r["language"]),
            "pages": whole(r["pages"]) or 0,
        }
        cap = whole(r["list_cap"])
        if cap is None:
            malformed += 1
            cap = 0
        clean["list_cap"] = cap
        for key in FIGURE_KEYS:
            n = whole(r[key])
            if n is None:
                malformed += 1
                n = 0
            clean[key] = n
            totals[key] += n
        with_figure += int(any(clean[k] for k in FIGURE_KEYS))
        past_cap += int(bool(cap) and any(clean[k + "_n"] > cap for k in FIGURE_LISTS))
        by_source[clean["source_type"]] += 1
        by_language[clean["language"]] += 1
        out_rows.append(clean)
    _write_jsonl(side_dir / SIDE_FILES[0], out_rows)
    lines = [
        f"census-store {name} | documents {len(rows)} (LIMIT {DOC_LIMIT}, complete {complete}) with any figure "
        f"counter {with_figure}; past a list cap {past_cap}; malformed values {malformed}; totals "
        f"{json.dumps(dict(totals))}; documents by source type {json.dumps(dict(sorted(by_source.items())))}; "
        f"documents by language {json.dumps(dict(sorted(by_language.items())))}"
    ]
    return lines, ({str(r["doc_id"]) for r in rows} if complete else None)


def _figure_listed(session: Session, side_dir: Path) -> list[str]:
    name = "figure lists per document"
    res = session.run(SQL_FIGURE_LISTED)
    if isinstance(res, Failed):
        return [_failed(name, res)]
    rows, complete = _cut(res.dicts(), LISTED_LIMIT)
    listed: Counter[str] = Counter({k: 0 for k in FIGURE_LISTS})
    refused: Counter[str] = Counter()
    no_path = 0
    out_rows = []
    for r in rows:
        if not isinstance(r["path"], str) or not r["path"]:
            no_path += 1
            continue
        reason = None if r["reason"] is None else (code(r["reason"]) or NON_CODE)
        listed[r["list"]] += 1
        if r["list"] == "figure_refused":
            refused[reason or ""] += 1
        out_rows.append(
            {
                "doc_id": r["doc_id"],
                "sha256": r["sha256"],
                "list": r["list"],
                "path": r["path"],
                "reason": reason,
            }
        )
    _write_jsonl(side_dir / SIDE_FILES[1], out_rows)
    return [
        f"census-store {name} | entry rows {len(rows)} (LIMIT {LISTED_LIMIT}, complete {complete}) documents "
        f"{len({r['doc_id'] for r in rows})}; figures listed {json.dumps(dict(sorted(listed.items())))}; entries "
        f"without a path {no_path}; refused by reason {json.dumps(dict(sorted(refused.items())))} (crop path and "
        "reason code only; the lists are capped per document)"
    ]


def _disambiguator(session: Session, window: int, max_windows: int) -> list[str]:
    name = "disambiguator outcomes"
    bounds = session.run(SQL_AUDIT_BOUNDS)
    if isinstance(bounds, Failed):
        return [_failed(name, bounds)]
    lo, hi = (int(v) for v in bounds.rows[0])
    start = lo
    all_rows: Counter[str] = Counter({k: 0 for k in DISAMBIG_KEYS})
    latest: dict[str, dict[str, int]] = {}
    versions: Counter[str] = Counter()
    windows = failed = cut = n_rows = malformed = 0
    while lo <= hi and windows < max_windows:
        res = session.run(SQL_DISAMBIG_WINDOW, {"lo": lo, "hi": lo + window})
        windows += 1
        lo += window
        if isinstance(res, Failed):
            failed += 1
            continue
        rows, complete = _cut(res.dicts(), WINDOW_ROW_LIMIT)
        cut += int(not complete)
        for r in rows:
            n_rows += 1
            values = {}
            for key in DISAMBIG_KEYS:
                n = whole(r[f"n_{key}"])
                if n is None:
                    malformed += 1
                    n = 0
                values[key] = n
                all_rows[key] += n
            latest[str(r["doc_id"])] = (
                values  # ascending id: a later resolve of the document replaces it
            )
            versions[code(r["resolver_version"])] += 1
    last = {k: sum(v[k] for v in latest.values()) for k in DISAMBIG_KEYS}
    complete_walk = lo > hi and failed == 0 and cut == 0
    return [
        f"census-store {name} | windows {windows} of {window} ids over the id range {start}..{hi}, complete "
        f"{complete_walk}, windows failed {failed}, windows cut at {WINDOW_ROW_LIMIT} rows {cut}; rows {n_rows} "
        f"documents {len(latest)} malformed values {malformed}; all rows {json.dumps(dict(all_rows))}; latest row "
        f"per document {json.dumps(last)}; rows by resolver version {json.dumps(dict(sorted(versions.items())))} "
        "(one row per document resolve; unparsed and empty both fell to NEW)"
    ]


def _write_jsonl(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, sort_keys=True) + "\n")


def _session_line(session: Session) -> str:
    return (
        f"census-store session | database {session.database} every statement in its own READ ONLY transaction, "
        f"statement_timeout {TIMEOUT}, one SELECT with a LIMIT per transaction, no aggregate but the key bounds"
    )


def take(
    session: Session, side_dir: Path, *, window: int = WINDOW, max_windows: int = MAX_WINDOWS
) -> list[str]:
    """The read: the tracked lines (counts only); per-document and per-figure rows go under ``side_dir``."""
    for name, sql in STATEMENTS.items():
        if problems := statement_problems(sql):
            raise SystemExit(f"refusing: statement {name!r} is not a bounded read: {problems}")
    doc_lines, live = _figure_docs(session, side_dir)
    status_lines, status_of = _doc_status(session)
    return [
        _session_line(session),
        *status_lines,
        *doc_lines,
        *_figure_listed(session, side_dir),
        *_figure_events(session, status_of, live),
        *_judge(session),
        *_disambiguator(session, window, max_windows),
    ]


def explain(session: Session) -> list[str]:
    """The plans of every statement (no ANALYZE: no row is read)."""
    lines = [_session_line(session)]
    for name, sql in STATEMENTS.items():
        if problems := statement_problems(sql):
            raise SystemExit(f"refusing: statement {name!r} is not a bounded read: {problems}")
        params = {"lo": 0, "hi": WINDOW} if "%(lo)s" in sql else None
        res = session.run("EXPLAIN " + sql.strip(), params)
        if isinstance(res, Failed):
            lines.append(_failed(name, res))
            continue
        lines += [f"census-store explain {name} | {r[0]}" for r in res.rows]
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument(
        "--expect-database",
        required=True,
        help="the database this read is meant for; any other refuses",
    )
    ap.add_argument("--explain", action="store_true", help="print plans only; read no row")
    ap.add_argument(
        "--replace",
        action="store_true",
        help="replace an existing output and the read's existing local-only files (refused without it)",
    )
    ns = ap.parse_args(argv)
    out = ns.out.resolve()  # the output path is resolved before anything else
    side = out.parent / "local-only"
    existing = [out] if out.exists() else []
    if not ns.explain:
        existing += [side / n for n in SIDE_FILES if (side / n).exists()]
    if existing and not ns.replace:
        # before any connection: a re-run after the reset must never replace the read of record silently
        raise SystemExit(
            f"refusing: {len(existing)} output file(s) of an earlier run exist ({', '.join(p.name for p in existing)}); "
            "pass --replace to replace them"
        )
    session = PgSession(os.environ["KM_DATABASE_URL"], expect_database=ns.expect_database)
    try:
        lines = explain(session) if ns.explain else take(session, side)
    finally:
        session.close()
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    failed = sum(1 for x in lines if x.startswith("census-store group failed "))
    print("CENSUS-STORE-DONE", len(lines), "lines", failed, "groups failed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
