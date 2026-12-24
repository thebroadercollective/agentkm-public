"""OI-643 / owner ruling R-131-7: find, and MARK, documents whose DOC-LEVEL extract verdict was written by a PARTIAL run.

Before the OI-643 fix (``km.claims.extract.partial_run_scope``) an untagged extract run whose ``only_chunks`` covered
only some of a document's eligible chunks still ran the doc-level writers: it SET or REMOVED ``documents.meta.extract_gate``,
REPLACED ``documents.meta.extract_grounding`` with the subset's record and deleted EXTRACT_TRUNCATED degraded rows on
pages it never touched. The overwritten values cannot be reconstructed (the owner ruled: never reconstruct a value), so
the store is MARKED instead: ``documents.meta.extract_partial_overwrite`` names the run that wrote the doc-level verdict
and what it left. A later FULL extract run clears the mark (``km.claims.extract._clear_partial_records``).

WHICH DOCUMENTS. A document is ``partial_overwrite`` when the LATEST ``done`` extract job that ran the doc-level writers
carried ``only_chunks`` that do not cover every currently eligible chunk (``km.claims.extract.partial_scope_from_rows``,
the same rule the fixed commit applies). ``region_accept``-tagged jobs never ran the doc-level writers (OI-624 ROW 4)
and are skipped. Whether the run REACHED the doc-level writers is read from its own trace: every gate-evaluated run
writes ``km.extraction_passes`` rows in its commit transaction (``created_at`` = that transaction's start), and the
``prep.skip`` path writes none — so a partial job with NO ``extraction_passes`` row inside its ``[started_at,
finished_at]`` window is classed ``skip_likely`` (no doc-level write; never marked). Example: a CL-4 job whose chunks
sat on a held region (not retrievable) skipped, and a later ``region-accept`` made them eligible. Without a window
(NULL timing) the reading falls back to "some run chunk is eligible now".
ASSUMPTIONS (Fable r1 NIT-3), true by reading at the time of writing and cross-checked on km at lane time: (i) every
NON-skip extract commit writes >= 1 ``extraction_passes`` row — a run_id is always minted and a PassRecord appended on
every pass, and ``_write_saturation_passes`` is a no-op only without a run_id / records (the reviewer's read of
km.claims.extract); (ii) ``job_id`` order is the order the doc-level writers ran (km at lane time: 0 documents whose
latest-by-id untagged job finished before a lower-id full job; 0 NULL windows among the 179 partial jobs; the 13
skip_likely documents show NO extraction_passes row AND NO audit row in their window — the reviewer's km_checks).
A change to either (a skip path that writes passes, an out-of-order commit) breaks this classifier. Eligibility (coverage, pages) is read NOW, not
at the run's time — a chunk whose eligibility moved since makes the coverage reading approximate.

CLI (dry-run by default): ``python -m km.claims.partial_verdicts --expect-db <name> [--doc-ids-file <path>] [--apply |
--revert] [--json <out>]``. ``current_database()`` must equal ``--expect-db`` (exit 9). ``--apply`` and ``--revert``
REFUSE (exit 4) while any extract job of a planned document is queued or running. One transaction for the whole act,
one audit row per document (``extract.partial_overwrite_mark`` / ``extract.partial_overwrite_unmark``), compare-and-set
on the key's absence / presence, post-state re-read; any miss rolls everything back (exit 3). Exit 0 otherwise.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, text

from km.claims.extract import (
    ELIGIBLE_KINDS,
    PARTIAL_OVERWRITE_META_KEY,
    TRUNCATED_REGION_CODE,
    partial_scope_from_rows,
)

MARK_ACTION = "extract.partial_overwrite_mark"
UNMARK_ACTION = "extract.partial_overwrite_unmark"
DEFAULT_ACTOR = "system:oi643-mark"
NOTE = (
    "OI-643 / R-131-7: this document's doc-level extract verdict (extract_gate set-or-absent, extract_grounding,"
    " EXTRACT_TRUNCATED rows) was written by a PARTIAL run; values kept as found, never reconstructed"
)

PARTIAL = "partial_overwrite"
FULL = "full"
SKIP_LIKELY = "skip_likely"
NO_RUN = "no_doc_level_run"

#: Latest done untagged extract job per document (job_id order = enqueue order). Bounded by the doc filter when given.
_LAST_JOB_SQL = text(
    "SELECT DISTINCT ON (doc_id) doc_id, job_id, payload, started_at, finished_at"
    "  FROM km.jobs"
    " WHERE stage = 'extract' AND status = 'done' AND doc_id IS NOT NULL"
    "   AND NOT (payload ? 'region_accept')"
    "   AND (CAST(:ids AS uuid[]) IS NULL OR doc_id = ANY(CAST(:ids AS uuid[])))"
    " ORDER BY doc_id, job_id DESC"
)
_CHUNKS_SQL = text(
    "SELECT chunk_id::text, page,"
    " (kind = ANY(:kinds) AND NOT quoted AND extract_eligible AND retrievable) AS eligible"
    " FROM km.chunks WHERE doc_id = :d"
)
#: Did the job's commit write extraction_passes (= reach the gate and the doc-level writers)? Index-backed by
#: ``extraction_passes_doc_idx``.
_PASSES_IN_WINDOW_SQL = text(
    "SELECT count(*) FROM km.extraction_passes WHERE doc_id = :d AND created_at >= :s AND created_at <= :f"
)
EVIDENCE_PASSES = "passes_in_window"
EVIDENCE_NONE = "no_passes_in_window"
EVIDENCE_NO_WINDOW = "no_window"
_DOC_SQL = text(
    "SELECT meta ? 'extract_gate' AS has_gate, meta ? 'extract_grounding' AS has_grounding,"
    " meta -> 'extract_gate' ->> 'code' AS gate_code, meta ? CAST(:k AS text) AS marked, status::text AS status"
    " FROM km.documents WHERE doc_id = :d"
)
_TRUNC_SQL = text(
    "SELECT count(*) FROM km.doc_regions WHERE doc_id = :d AND status = 'degraded' AND quarantine_code = :c"
)
_BUSY_SQL = text(
    "SELECT count(*) FROM km.jobs WHERE stage = 'extract' AND status IN ('queued', 'running')"
    " AND doc_id = ANY(CAST(:ids AS uuid[]))"
)
_MARK_SQL = text(
    "UPDATE km.documents SET meta = meta || jsonb_build_object(CAST(:k AS text), CAST(:v AS jsonb))"
    " WHERE doc_id = :d AND NOT (meta ? CAST(:k AS text))"
)
_UNMARK_SQL = text(
    "UPDATE km.documents SET meta = meta - CAST(:k AS text) WHERE doc_id = :d AND meta ? CAST(:k AS text)"
)
_AUDIT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :act, CAST(:ref AS jsonb))"
)


class MarkRefused(RuntimeError):
    """A compare-and-set miss or a failed post-state check: the whole act rolls back."""


@dataclass
class DocReading:
    doc_id: str
    cls: str
    job_id: int | None = None
    run_key: str | None = None
    n_chunks: int = 0
    n_eligible: int = 0
    pages: list[list[int]] = field(default_factory=list)
    has_gate: bool = False
    gate_code: str | None = None
    has_grounding: bool = False
    truncated_rows: int = 0
    marked: bool = False
    status: str | None = None
    run_evidence: str | None = None

    def mark_value(self) -> dict[str, Any]:
        return {
            "run_job_id": self.job_id,
            "run_key": self.run_key,
            "n_chunks": self.n_chunks,
            "n_eligible": self.n_eligible,
            "pages": self.pages,
            "run_evidence": self.run_evidence,
            "found": {
                "extract_gate": self.gate_code if self.has_gate else None,
                "extract_grounding_present": self.has_grounding,
                "extract_truncated_rows": self.truncated_rows,
            },
            "marked_by": "OI-643 / R-131-7",
            "note": NOTE,
        }


def read_population(conn: Connection, doc_ids: list[str] | None = None) -> list[DocReading]:
    """Classify every document with a done untagged extract job (or only ``doc_ids``). Documents in ``doc_ids`` with no
    such job read ``no_doc_level_run``. Read-only."""
    ids = sorted({str(uuid.UUID(d)) for d in doc_ids}) if doc_ids is not None else None
    jobs = {
        str(r[0]): (int(r[1]), r[2] if isinstance(r[2], dict) else {}, r[3], r[4])
        for r in conn.execute(_LAST_JOB_SQL, {"ids": ids}).all()
    }
    out: list[DocReading] = []
    for d in ids if ids is not None else sorted(jobs):
        if d not in jobs:
            out.append(DocReading(doc_id=d, cls=NO_RUN))
            continue
        job_id, payload, started, finished = jobs[d]
        only = payload.get("only_chunks")
        reading = DocReading(doc_id=d, cls=FULL, job_id=job_id)
        if only:
            rerun = payload.get("rerun")
            key = (
                str(rerun)
                if isinstance(rerun, int) and not isinstance(rerun, bool)
                else f"job:{job_id}"
            )
            rows = [
                (str(r[0]), r[1], bool(r[2]))
                for r in conn.execute(_CHUNKS_SQL, {"d": d, "kinds": list(ELIGIBLE_KINDS)}).all()
            ]
            run_ids = {str(c) for c in only}
            scope = partial_scope_from_rows(key, run_ids, rows)
            if scope is not None:
                if started is None or finished is None:
                    reading.run_evidence = EVIDENCE_NO_WINDOW
                    ran = scope.n_chunks > 0
                else:
                    n_passes = conn.execute(
                        _PASSES_IN_WINDOW_SQL, {"d": d, "s": started, "f": finished}
                    ).scalar_one()
                    reading.run_evidence = EVIDENCE_PASSES if n_passes else EVIDENCE_NONE
                    ran = bool(n_passes)
                reading.cls = PARTIAL if ran else SKIP_LIKELY
                reading.run_key = key
                reading.n_chunks = scope.n_chunks
                reading.n_eligible = scope.n_eligible
                reading.pages = scope.pages_json
        doc = conn.execute(_DOC_SQL, {"d": d, "k": PARTIAL_OVERWRITE_META_KEY}).mappings().one()
        reading.has_gate = bool(doc["has_gate"])
        reading.gate_code = doc["gate_code"]
        reading.has_grounding = bool(doc["has_grounding"])
        reading.marked = bool(doc["marked"])
        reading.status = doc["status"]
        reading.truncated_rows = int(
            conn.execute(_TRUNC_SQL, {"d": d, "c": TRUNCATED_REGION_CODE}).scalar_one()
        )
        out.append(reading)
    return out


def summarize(readings: list[DocReading]) -> dict[str, Any]:
    by_cls: dict[str, int] = {}
    for r in readings:
        by_cls[r.cls] = by_cls.get(r.cls, 0) + 1
    partial = [r for r in readings if r.cls == PARTIAL]
    gate_codes: dict[str, int] = {}
    for r in partial:
        k = (r.gate_code or "UNKNOWN") if r.has_gate else "absent"
        gate_codes[k] = gate_codes.get(k, 0) + 1
    return {
        "n": len(readings),
        "by_class": dict(sorted(by_cls.items())),
        "partial_extract_gate": dict(sorted(gate_codes.items())),
        "partial_with_grounding": sum(1 for r in partial if r.has_grounding),
        "partial_with_truncated_rows": sum(1 for r in partial if r.truncated_rows),
        "partial_already_marked": sum(1 for r in partial if r.marked),
        "partial_to_mark": sum(1 for r in partial if not r.marked),
        "marked_not_partial": sum(1 for r in readings if r.marked and r.cls != PARTIAL),
    }


def _audit(conn: Connection, actor: str, action: str, ref: dict) -> None:
    conn.execute(_AUDIT_SQL, {"a": actor, "act": action, "ref": json.dumps(ref, default=str)})


def apply_marks(conn: Connection, readings: list[DocReading], *, actor: str) -> int:
    """Mark every unmarked ``partial_overwrite`` document (compare-and-set + one audit row each). Caller's txn."""
    n = 0
    for r in readings:
        if r.cls != PARTIAL or r.marked:
            continue
        v = r.mark_value()
        if (
            conn.execute(
                _MARK_SQL, {"d": r.doc_id, "k": PARTIAL_OVERWRITE_META_KEY, "v": json.dumps(v)}
            ).rowcount
            != 1
        ):
            raise MarkRefused(f"compare-and-set miss on {r.doc_id} (mark appeared since the read)")
        _audit(conn, actor, MARK_ACTION, {"doc_id": r.doc_id, **v})
        n += 1
    return n


def revert_marks(conn: Connection, readings: list[DocReading], *, actor: str) -> int:
    """Remove the mark from every marked document in the population (one audit row each). Caller's txn."""
    n = 0
    for r in readings:
        if not r.marked:
            continue
        if (
            conn.execute(_UNMARK_SQL, {"d": r.doc_id, "k": PARTIAL_OVERWRITE_META_KEY}).rowcount
            != 1
        ):
            raise MarkRefused(f"compare-and-set miss on {r.doc_id} (mark vanished since the read)")
        _audit(conn, actor, UNMARK_ACTION, {"doc_id": r.doc_id, "marked_by": "OI-643 / R-131-7"})
        n += 1
    return n


def _read_ids(path: Path) -> list[str]:
    return [
        ln.strip() for ln in path.read_text().splitlines() if ln.strip() and not ln.startswith("#")
    ]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="python -m km.claims.partial_verdicts",
        description="OI-643: mark doc-level extract verdicts written by a partial run (dry run by default)",
    )
    p.add_argument(
        "--expect-db", required=True, help="the database name current_database() must report"
    )
    p.add_argument(
        "--doc-ids-file", type=Path, default=None, help="restrict to these doc ids (one per line)"
    )
    g = p.add_mutually_exclusive_group()
    g.add_argument("--apply", action="store_true", help="write the marks (default: dry run)")
    g.add_argument("--revert", action="store_true", help="remove the marks from the population")
    p.add_argument("--actor", default=DEFAULT_ACTOR)
    p.add_argument("--json", type=Path, default=None, help="write the per-document readings here")
    a = p.parse_args(argv)

    from km.common.db import get_engine

    ids = _read_ids(a.doc_ids_file) if a.doc_ids_file else None
    with get_engine().connect() as conn:
        trans = conn.begin()
        db = conn.execute(text("SELECT current_database()")).scalar_one()
        if db != a.expect_db:
            trans.rollback()
            print(
                f"[oi643-mark] REFUSED: current_database()={db!r}, expected {a.expect_db!r}",
                file=sys.stderr,
            )
            return 9
        from km.pus.guard import is_personal_db, personal_refusal

        if is_personal_db(conn):  # PUS T1.4: corpus-only governance (DESIGN §2.2)
            trans.rollback()
            print(personal_refusal("oi643-mark", db), file=sys.stderr)
            return 9
        if not (a.apply or a.revert):
            conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        readings = read_population(conn, ids)
        summary = summarize(readings)
        mode = "apply" if a.apply else "revert" if a.revert else "dry"
        print(
            f"[oi643-mark] database={db} mode={mode} summary={json.dumps(summary, sort_keys=True)}"
        )
        if a.json:
            a.json.write_text(
                json.dumps(
                    {
                        "database": db,
                        "mode": mode,
                        "summary": summary,
                        "docs": [asdict(r) for r in readings],
                    },
                    indent=1,
                    sort_keys=True,
                )
            )
        if mode == "dry":
            trans.rollback()
            print("[oi643-mark] DRY RUN: nothing written (pass --apply)")
            return 0
        busy = conn.execute(_BUSY_SQL, {"ids": [r.doc_id for r in readings]}).scalar_one()
        if busy:
            trans.rollback()
            print(
                f"[oi643-mark] REFUSED: {busy} extract job(s) queued/running on the population",
                file=sys.stderr,
            )
            return 4
        try:
            if a.apply:
                n = apply_marks(conn, readings, actor=a.actor)
                after = summarize(read_population(conn, ids))
                if after["partial_to_mark"] != 0:
                    raise MarkRefused(
                        f"post-state: {after['partial_to_mark']} partial document(s) unmarked"
                    )
            else:
                n = revert_marks(conn, readings, actor=a.actor)
                left = [r for r in read_population(conn, ids) if r.marked]
                if left:
                    raise MarkRefused(f"post-state: {len(left)} document(s) still marked")
        except MarkRefused as e:
            trans.rollback()
            print(f"[oi643-mark] FAILED (rolled back, nothing written): {e}", file=sys.stderr)
            return 3
        trans.commit()
    print(f"[oi643-mark] {mode.upper()} documents={n} audit_rows={n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
