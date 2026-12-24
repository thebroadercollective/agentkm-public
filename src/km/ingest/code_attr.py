"""The chunk CODE ATTRIBUTE (lane CODELABEL row CL-3; plan 3.3, criterion C7; migration 0055).

Two housekeeping columns on ``km.chunks``:

* ``code_share`` — chars of the chunk span (``char_start``..``char_end``, canonical text) lying
  inside a CODE fence of the ONE shared scanner (:func:`km.ingest.fences.scan_fences`, kind
  ``code``; the fence's whole span, delimiter lines included) divided by the chunk's chars.
  FIGURE TEXT IS NOT CODE (OI-573): a ``figure-text`` fence never counts.
* ``code_langs`` — the sorted, distinct, lower-cased first info tokens of the CODE fences the span
  overlaps; an empty info string reads ``unknown``. Non-empty iff ``code_share > 0`` (a CHECK in
  migration 0055 enforces it).

``0`` / ``{}`` is the column DEFAULT and is correct for every chunk without a code character —
visual and ``[[GRAPHIC-DROPPED …]]`` marker chunks included, which never carry the attribute.

Written at INSERT by the chunk stage (``ChunkDraft`` -> ``chunk.insert_params``) and, for chunks
minted before the migration, by :func:`backfill_code_attr` — both through :func:`code_attribute`
over :func:`code_spans` of the canon, so the two writers cannot disagree. The backfill is the
store-wide function CL-4's act runs once before its relabel (plan 3.5 B3); DRY-RUN by default.
"""

from __future__ import annotations

import time
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import Connection, Engine
from sqlalchemy import text as sqltext

from km.common.spanmap import canon_paths, read_canon_file
from km.ingest.fences import scan_fences

__all__ = [
    "CodeSpan",
    "BackfillChange",
    "BackfillReport",
    "apply_code_attr_changes",
    "backfill_code_attr",
    "code_attribute",
    "code_spans",
    "plan_code_attr_backfill",
]

#: ``(start, end, lang)`` of one CODE fence: the fence's whole span and its lower-cased first info
#: token ('' -> 'unknown').
CodeSpan = tuple[int, int, str]

#: The lang a CODE fence with an empty info string carries.
UNKNOWN_LANG = "unknown"


def code_spans(canonical: str) -> list[CodeSpan]:
    """Every CODE fence of ``canonical`` under the shared grammar, in order (figure text excluded)."""
    return [
        (f.start, f.end, f.lang.lower() or UNKNOWN_LANG)
        for f in scan_fences(canonical)
        if f.kind == "code"
    ]


def code_attribute(spans: Sequence[CodeSpan], start: int, end: int) -> tuple[float, list[str]]:
    """``(code_share, code_langs)`` of the span ``[start, end)`` over ``spans`` (:func:`code_spans`).

    Fences never overlap one another, so the overlap sum is at most the span length and the share
    lies in [0, 1]. A zero-length span reads ``(0.0, [])``.
    """
    inside = 0
    langs: set[str] = set()
    for s, e, lang in spans:
        if s < end and e > start:
            inside += min(e, end) - max(s, start)
            langs.add(lang)
    if inside == 0:
        return 0.0, []
    return inside / max(1, end - start), sorted(langs)


# --- the store-wide backfill (plan 3.3 r2 MINOR-2 / 3.5 B3) -----------------------------------


@dataclass(frozen=True)
class BackfillChange:
    """One chunk whose stored attribute differs from the computed one."""

    chunk_id: uuid.UUID
    char_start: int
    char_end: int
    source_type: str
    code_share: float
    code_langs: list[str]


@dataclass
class BackfillReport:
    """What :func:`backfill_code_attr` read, would write and wrote (counts only, no text)."""

    docs: int = 0
    docs_without_canon: int = 0
    chunks_scanned: int = 0
    changes: int = 0
    rows_written: int = 0
    batches: int = 0
    applied: bool = False
    vacuumed: bool = False
    by_source_type: Counter = field(default_factory=Counter)
    elapsed_s: float = 0.0


#: The chunks that CAN carry the attribute: not visual, not a drop marker. Grouped by document so
#: each canon is read once. ``doc_ids`` NULL = the whole store.
_PLAN_SQL = sqltext(
    "SELECT c.chunk_id, c.doc_id, c.char_start, c.char_end, c.code_share, c.code_langs,"
    "       d.sha256, d.source_type::text AS source_type"
    "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
    " WHERE c.kind <> 'visual' AND NOT c.graphic_dropped"
    "   AND (CAST(:ids AS uuid[]) IS NULL OR c.doc_id = ANY(CAST(:ids AS uuid[])))"
    " ORDER BY c.doc_id, c.seq"
)

#: Keyed by chunk_id AND span: a chunk re-minted between plan and apply (a re-chunk re-mints ids)
#: or a span that moved is simply not written.
_UPDATE_SQL = sqltext(
    "UPDATE km.chunks SET code_share = :share, code_langs = CAST(:langs AS text[])"
    " WHERE chunk_id = :cid AND char_start = :cs AND char_end = :ce"
)


def plan_code_attr_backfill(
    conn: Connection,
    derived_dir: Path | str,
    *,
    doc_ids: Sequence[uuid.UUID] | None = None,
    report: BackfillReport | None = None,
) -> list[BackfillChange]:
    """Read the stored attribute of every eligible chunk, compute it from the canon, return the
    differences. Reads only; a document without canon is counted and skipped."""
    rep = report if report is not None else BackfillReport()
    rows = conn.execute(
        _PLAN_SQL, {"ids": [str(d) for d in doc_ids] if doc_ids is not None else None}
    ).all()
    changes: list[BackfillChange] = []
    cur_doc: uuid.UUID | None = None
    spans: list[CodeSpan] | None = None
    for r in rows:
        if r.doc_id != cur_doc:
            cur_doc = r.doc_id
            rep.docs += 1
            path, _ = canon_paths(Path(derived_dir), r.sha256)
            if path.exists():
                spans = code_spans(read_canon_file(path))
            else:
                spans = None
                rep.docs_without_canon += 1
        if spans is None:
            continue
        rep.chunks_scanned += 1
        share, langs = code_attribute(spans, r.char_start, r.char_end)
        stored_langs = list(r.code_langs or [])
        if abs(float(r.code_share) - share) < 1e-12 and stored_langs == langs:
            continue
        changes.append(
            BackfillChange(r.chunk_id, r.char_start, r.char_end, r.source_type, share, langs)
        )
        rep.by_source_type[r.source_type] += 1
    rep.changes = len(changes)
    return changes


def apply_code_attr_changes(conn: Connection, changes: Sequence[BackfillChange]) -> int:
    """Write ``changes`` on ``conn`` (the CALLER's transaction); returns rows written."""
    n = 0
    for ch in changes:
        res = conn.execute(
            _UPDATE_SQL,
            {
                "share": ch.code_share,
                "langs": ch.code_langs,
                "cid": ch.chunk_id,
                "cs": ch.char_start,
                "ce": ch.char_end,
            },
        )
        n += res.rowcount
    return n


def backfill_code_attr(
    engine: Engine,
    derived_dir: Path | str,
    *,
    apply: bool = False,
    batch_size: int = 500,
    statement_timeout: str = "60s",
    vacuum: bool = True,
    doc_ids: Sequence[uuid.UUID] | None = None,
) -> BackfillReport:
    """The store-wide code-attribute backfill. DRY-RUN by default (reads, counts, writes nothing).

    ``apply=True`` writes the differences in transactions of at most ``batch_size`` rows, each
    under ``SET LOCAL statement_timeout``, then (when anything was written and ``vacuum``) runs
    ``VACUUM (ANALYZE) km.chunks`` — every UPDATE on km.chunks is non-HOT (plan p10), so the dead
    index entries are reclaimed at once. The read is one READ ONLY transaction. Idempotent: a
    second run finds 0 changes.
    """
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")
    t0 = time.monotonic()
    rep = BackfillReport(applied=apply)
    with engine.connect() as conn:
        conn.execute(sqltext("SET TRANSACTION READ ONLY"))
        conn.execute(sqltext(f"SET LOCAL statement_timeout = '{_timeout(statement_timeout)}'"))
        changes = plan_code_attr_backfill(conn, derived_dir, doc_ids=doc_ids, report=rep)
        conn.rollback()
    if apply and changes:
        for i in range(0, len(changes), batch_size):
            with engine.begin() as conn:
                conn.execute(
                    sqltext(f"SET LOCAL statement_timeout = '{_timeout(statement_timeout)}'")
                )
                rep.rows_written += apply_code_attr_changes(conn, changes[i : i + batch_size])
            rep.batches += 1
        if vacuum and rep.rows_written:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(sqltext("VACUUM (ANALYZE) km.chunks"))
            rep.vacuumed = True
    rep.elapsed_s = time.monotonic() - t0
    return rep


def _timeout(value: str) -> str:
    """A ``statement_timeout`` literal: digits with an optional unit, nothing else (it is
    interpolated, as ``SET LOCAL`` takes no bind parameter)."""
    v = value.strip()
    num = v.rstrip("smhinu")
    if not num.isdigit() or v[len(num) :] not in ("", "ms", "s", "min", "h"):
        raise ValueError(f"bad statement_timeout {value!r}")
    return v
