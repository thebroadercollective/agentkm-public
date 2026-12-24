"""THE PICK: one deterministic cascade over stored inputs, and its FAIL-OPEN, savepointed writes.

DESIGN-TITLES r3.1 section 5. The cascade reads ``documents.meta.file_title`` (the parse stage's raw file title),
``documents.meta.headers.subject`` (an e-mail's subject, stored at identify) and the document's chunk section paths,
and takes the first USABLE rung of the format's order (km.toml ``[titles.order]``, km.titles.levers):

* a file-title rung (``html_title`` / ``pdf_title`` / ``office_title`` / ``odf_title`` / ``rtf_title``) is usable when
  its normalised value passes the shape test AND does not merely repeat a usable file name (the count's skip: equal
  comparison keys);
* ``yaml_title`` is usable when its value passes the shape test;
* ``email_subject`` is usable when the subject, its reply / forward prefixes stripped, passes the shape test;
* ``heading`` is the top component of the FIRST non-blank section path among chunks with seq < 50 (blank = spaces
  only, the same predicate as SQL ``btrim``), usable when that chunk's seq <= ``heading_max_seq``, the document is not
  a spreadsheet (sheet names) and the value passes the shape test.

No rung -> the four columns record "no title" (display_title NULL; the screens show the file name). The same function
serves the chunk stage (prepare computes, commit writes) and ``km titles repick`` (stored chunks), so an ingest pick
and a re-pick of the same inputs are equal (the dry run's determinism check).

FAIL OPEN (R2). No computation, read or write here may fail a parse, a chunk or an ingest, and none fails silently:
* every write runs inside ``conn.begin_nested()`` (a SAVEPOINT) with the ``try`` OUTSIDE the context manager (the
  precedent: km/orchestrator/session_metrics.py, write_stage_metrics and _mark_failed): a statement Postgres rejects
  rolls back to the savepoint and the stage transaction stays usable;
* on any failure a SECOND savepoint writes the per-document MARKER with constant values only (the exact count:
  ``meta->'file_title' ? 'error'``, ``display_title_ref ? 'error'``), actively retracting any earlier title;
* then a THIRD savepoint writes the ``ingest.title_degraded`` ledger row with ``record(conn=...)`` (the ALERT; throttled,
  so "at least N"). A prepare-side failure travels on the prep and is recorded HERE, in the commit's own transaction:
  no second pool checkout on the stage path (orchestrator/core.py), and on the personal plane the row lands in the
  stage's store-scoped transaction. ``record(conn=...)`` re-raises, so it never shares savepoint 2.
Detail and logs carry exception TYPE names only (record.exception_detail): exception text can carry the title.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import text as sqltext
from sqlalchemy.engine import Connection

from km.titles.levers import (
    FIELD_SOURCE,
    HEADING_MAX_SEQ_LIMIT,
    PICK_RULE,
    Levers,
    format_of,
    read_levers,
)
from km.titles.text import (
    agree,
    classify,
    filename_candidate,
    norm,
    sanitize,
    strip_subject_prefix,
)

__all__ = [
    "DEGRADED_CLASS",
    "FILE_TITLE_RUNGS",
    "PickInputs",
    "TitlePick",
    "compute_pick",
    "first_section",
    "pick_for",
    "pick_for_chunk",
    "write_file_title",
    "write_pick",
]

log = logging.getLogger(__name__)

#: The ledger class of every title degradation on the ingest side (km.common.degradations.registry).
DEGRADED_CLASS = "ingest.title_degraded"

#: The rungs read from ``documents.meta.file_title`` whose value the count's file-name skip applies to.
FILE_TITLE_RUNGS = frozenset({"html_title", "pdf_title", "office_title", "odf_title", "rtf_title"})

PickKind = Literal["picked", "none", "error", "off"]


@dataclass(frozen=True)
class TitlePick:
    """A computed pick. ``off`` = the step is off (no ``[titles]`` section): nothing is written. ``error`` = the
    computation failed or a lever was refused (``error`` = the exception type name, ``where`` = the site)."""

    kind: PickKind
    title: str | None = None
    source: str | None = None
    ref: dict[str, Any] | None = None
    error: str | None = None
    where: str | None = None


@dataclass(frozen=True)
class PickInputs:
    """The stored inputs of one document's pick."""

    ext: str
    source_type: str
    filename: str
    meta: Mapping[str, Any]
    #: ``(seq, section_path)`` of the document's chunks; only the first non-blank path below seq 50 is read.
    sections: list[tuple[int, str | None]] = field(default_factory=list)


def first_section(sections: Iterable[tuple[int, str | None]]) -> tuple[int, str] | None:
    """The first chunk (by seq, seq < 50) whose section path is not NULL and not blank (spaces only, as SQL btrim)."""
    for seq, sp in sorted(sections, key=lambda t: t[0]):
        if seq > HEADING_MAX_SEQ_LIMIT:
            break
        if sp is not None and sp.strip(" ") != "":
            return seq, sp
    return None


def _usable(value: str) -> bool:
    return bool(value) and classify(value) is None


def _clean(raw: str) -> str:
    return norm(sanitize(raw)[0])


def compute_pick(inputs: PickInputs, levers: Levers | None) -> TitlePick:
    """THE cascade. Pure: no I/O. May raise on malformed inputs; callers wrap it (fail open)."""
    if levers is None:
        return TitlePick(kind="off")
    fmt = format_of(inputs.ext, inputs.meta)
    order = levers.order[fmt]
    ft = inputs.meta.get("file_title")
    headers = inputs.meta.get("headers")
    fn = filename_candidate(inputs.filename)
    fn_usable = _usable(fn)
    for rung in order:
        if rung in FILE_TITLE_RUNGS or rung == "yaml_title":
            if not isinstance(ft, Mapping):
                continue
            fld, raw = ft.get("field"), ft.get("value")
            if (
                not isinstance(fld, str)
                or not isinstance(raw, str)
                or FIELD_SOURCE.get(fld) != rung
            ):
                continue
            value = _clean(raw)
            if not _usable(value):
                continue
            if rung in FILE_TITLE_RUNGS and fn_usable and agree(value, fn) == "same":
                continue  # the file's title field only repeats the file name: no new information
            return TitlePick(
                kind="picked", title=value, source=rung, ref={"field": fld, "rule": PICK_RULE}
            )
        if rung == "email_subject":
            subject = headers.get("subject") if isinstance(headers, Mapping) else None
            if not isinstance(subject, str):
                continue
            value = norm(strip_subject_prefix(sanitize(subject)[0]))
            if not _usable(value):
                continue
            return TitlePick(
                kind="picked",
                title=value,
                source="email_subject",
                ref={"field": "headers.subject", "rule": PICK_RULE},
            )
        if rung == "heading":
            if inputs.source_type == "spreadsheet":
                continue
            first = first_section(inputs.sections)
            if first is None or first[0] > levers.heading_max_seq:
                continue
            value = _clean(first[1].split(" > ", 1)[0])
            if not _usable(value):
                continue
            return TitlePick(
                kind="picked",
                title=value,
                source="heading",
                ref={"field": "section_path", "seq": first[0], "rule": PICK_RULE},
            )
    return TitlePick(kind="none", ref={"rule": PICK_RULE})


def pick_for(inputs: PickInputs, toml: Mapping[str, Any], *, where: str) -> TitlePick:
    """Read the levers and compute the pick, FAIL OPEN: a refused lever or a raising computation is an ``error``
    pick (type name only), never an exception."""
    try:
        return compute_pick(inputs, read_levers(toml))
    except Exception as exc:  # noqa: BLE001 — a title must never fail a stage (DESIGN s5, R2)
        return TitlePick(kind="error", error=type(exc).__name__, where=where)


def pick_for_chunk(
    *,
    ext: str,
    source_type: str,
    filename: str,
    meta: Mapping[str, Any],
    drafts: Iterable[Any],
    toml: Mapping[str, Any],
) -> TitlePick:
    """The chunk stage's prepare-side pick over its FRESH drafts (``seq`` / ``section_path``). Never raises."""
    try:
        sections = [(int(d.seq), d.section_path) for d in drafts]
    except Exception as exc:  # noqa: BLE001
        return TitlePick(kind="error", error=type(exc).__name__, where="prepare")
    inputs = PickInputs(
        ext=ext, source_type=source_type, filename=filename, meta=meta, sections=sections
    )
    return pick_for(inputs, toml, where="prepare")


# ---------------------------------------------------------------------------------------------------- the writes


def _savepoint(conn: Connection) -> Any:
    """A SAVEPOINT on the caller's connection (one seam, so a test can show the savepoint is what keeps the stage
    transaction usable: the F4 "savepoint removed" control)."""
    return conn.begin_nested()


_SET_PICK_SQL = sqltext(
    "UPDATE km.documents SET display_title = :t, display_title_source = :s,"
    " display_title_ref = CAST(:r AS jsonb), display_title_at = now() WHERE doc_id = :d"
)
_MARK_PICK_SQL = sqltext(
    "UPDATE km.documents SET display_title = NULL, display_title_source = NULL,"
    " display_title_ref = CAST(:r AS jsonb), display_title_at = now() WHERE doc_id = :d"
)
_SET_FILE_TITLE_SQL = sqltext(
    "UPDATE km.documents SET meta = meta || jsonb_build_object('file_title', CAST(:v AS jsonb))"
    " WHERE doc_id = :d"
)
_RETRACT_FILE_TITLE_SQL = sqltext(
    "UPDATE km.documents SET meta = meta - 'file_title' WHERE doc_id = :d AND meta ? 'file_title'"
)


def _ledger(conn: Connection, doc_id: Any, *, stage: str, where: str, error: str) -> None:
    """Savepoint 3: the ``ingest.title_degraded`` row in the caller's transaction. Never raises (a failure is dropped
    by type name; the per-document marker already stands)."""
    from km.common.degradations.record import record as record_degradation

    try:
        with _savepoint(conn):
            record_degradation(
                DEGRADED_CLASS,
                severity="warn",
                subject_type="document",
                subject_id=doc_id,
                detail={"stage": stage, "where": where, "exception": error},
                conn=conn,
            )
    except Exception as exc:  # noqa: BLE001 — telemetry must never fail a stage
        log.error("titles: the %s ledger row was dropped (%s)", DEGRADED_CLASS, type(exc).__name__)


def _mark_pick(conn: Connection, doc_id: Any, *, error: str, where: str) -> None:
    """Savepoint 2: the pick's per-document marker, constant values only."""
    try:
        with _savepoint(conn):
            conn.execute(
                _MARK_PICK_SQL,
                {
                    "d": doc_id,
                    "r": json.dumps({"rule": PICK_RULE, "error": error, "where": where}),
                },
            )
    except Exception as exc:  # noqa: BLE001
        log.error("titles: the pick marker was dropped (%s)", type(exc).__name__)


def write_pick(
    conn: Connection, doc_id: Any, pick: TitlePick | None, *, stage: str = "chunk"
) -> None:
    """Write ``pick`` into the four columns inside the caller's transaction. NEVER raises.

    ``None`` or ``off`` writes nothing. ``picked`` / ``none`` write the columns in savepoint 1; on failure (or for an
    ``error`` pick) savepoint 2 writes the marker and savepoint 3 the ledger row."""
    if pick is None or pick.kind == "off":
        return
    if pick.kind == "error":
        err, where = pick.error or "Exception", pick.where or "prepare"
        _mark_pick(conn, doc_id, error=err, where=where)
        _ledger(conn, doc_id, stage=stage, where=where, error=err)
        return
    try:
        with _savepoint(conn):
            conn.execute(
                _SET_PICK_SQL,
                {
                    "d": doc_id,
                    "t": pick.title,
                    "s": pick.source,
                    "r": json.dumps(pick.ref, ensure_ascii=False),
                },
            )
        return
    except Exception as exc:  # noqa: BLE001 — a title write must never fail the stage
        err = type(exc).__name__
    _mark_pick(conn, doc_id, error=err, where="write")
    _ledger(conn, doc_id, stage=stage, where="write", error=err)


def write_file_title(conn: Connection, doc_id: Any, reading: Any) -> None:
    """The parse commit's ``documents.meta.file_title`` merge or retraction (its OWN UPDATE, never folded into the
    stage's other meta writes), inside the caller's transaction. NEVER raises.

    ``reading`` is a :class:`km.titles.file_title.FileTitleReading` or ``None`` (nothing read: nothing written)."""
    if reading is None:
        return
    field_name = getattr(reading, "field", None)
    error = getattr(reading, "error", None)
    if error is None:
        value = getattr(reading, "meta_value", None)
        try:
            with _savepoint(conn):
                if value is None:
                    conn.execute(_RETRACT_FILE_TITLE_SQL, {"d": doc_id})
                else:
                    conn.execute(
                        _SET_FILE_TITLE_SQL,
                        {"d": doc_id, "v": json.dumps(value, ensure_ascii=False)},
                    )
            return
        except Exception as exc:  # noqa: BLE001 — a title write must never fail the stage
            error, where = type(exc).__name__, "write"
    else:
        where = "prepare"
    marker = {"field": field_name, "value": None, "error": error}
    try:
        with _savepoint(conn):
            conn.execute(
                _SET_FILE_TITLE_SQL, {"d": doc_id, "v": json.dumps(marker, ensure_ascii=True)}
            )
    except Exception as exc:  # noqa: BLE001
        log.error("titles: the file-title marker was dropped (%s)", type(exc).__name__)
    _ledger(conn, doc_id, stage="parse", where=where, error=str(error))
