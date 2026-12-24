"""The user's own store: the always-personal family ``/me/store`` (PUS-T4.2, PUS-P4-H5;
docs/plans/session-142/pus/CONTRACTS.md C-C, section 3.3).

Every route here is personal WHATEVER the scope header says (``require_store`` / ``require_store_view``): the
store comes from the session, never from the request. Errors carry the fixed bodies of section 3.1; an id of
another store is a missing id.

* ``GET    /me/store``                                    usage, limits, documents, folders
* ``GET    /me/store/documents/{doc_id}``                 detail and progress
* ``DELETE /me/store/documents/{doc_id}``                 immediate hard delete (lane E-DEL's function)
* ``POST   /me/store/upload-session``                     reserve
* ``POST   /me/store/upload-session/{session_id}/files``  stream parts against the reservation
* ``POST   /me/store/upload-session/{session_id}/commit`` land the whole session
* ``DELETE /me/store/upload-session/{session_id}``        cancel
* ``POST   /me/store/resync/{folder_id}``                 which files are new or changed (never deletes)
* ``GET    /me/store/pages/{sha256}/{page}.png``          the personal page image (an image element cannot carry
                                                          the scope header, so it is served here)

The multipart body of ``…/files`` is parsed STREAMING (the push parser over ``request.stream()``, as the corpus
upload does): each part goes straight to the session's spool, counted and hashed as it is written, and the write
stops at the byte that would pass reservation plus slack — a lying client cannot fill the disk. The room is
measured against what the session had received when the request began, so ONE request at a time streams into a
session (a second one is 409 ``upload_in_progress`` before it writes a byte), and the cap is checked again, under
the session's row lock, where the parts are recorded. A part is written beside its place and moved there only
in the transaction that RECORDS it: a stream that dies midway, and a request that fails after a part has ended
(a later part that names no declared file, a malformed tail, a session closed meanwhile), leave the received
parts as they were, so the spool holds exactly what the record says. The commit checks that again (it hashes
every spooled part) before it stores anything.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, BinaryIO, Final, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from python_multipart.exceptions import FormParserError
from python_multipart.multipart import MultipartParser, parse_options_header
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from km.api.deps import Scope, corpus_engine, request_engine, require_store, require_store_view
from km.api.page_images import resolve_page_image
from km.common.config import REPO_ROOT, cfg_value, effective_config
from km.pus import quota, uploads
from km.pus import scope as pus_scope
from km.titles import overlay

if TYPE_CHECKING:
    from python_multipart.multipart import MultipartCallbacks

router = APIRouter(prefix="/me/store", tags=["store"])

#: How far past the cap the spool may grow before the stream is cut: nothing (the write itself is clipped).
READ_CHUNK_SLACK: Final = 0
_OPEN_JOB = "('queued', 'running', 'blocked')"
_IMAGE_MISSING: Final = "page image not found"
_DOC_MISSING: Final = "document not found"
_SESSION_MISSING: Final = "upload session not found"
_FOLDER_MISSING: Final = "folder not found"


# --- configuration ------------------------------------------------------------------------------------------------


def _config():
    from km.api import app as app_module

    return app_module.load_config()


def _effective_toml() -> dict:
    """km.toml merged with the config table, read on the CORPUS engine (km.config is corpus-global)."""
    cfg = _config()
    with corpus_engine().connect() as conn:
        return effective_config(conn, cfg.toml)


def _tree(scope: Scope) -> Path:
    assert scope.store is not None
    return pus_scope.store_tree(_config().toml, scope.store.store_id)


def _root() -> Path:
    """``[personal].root``: lane E-DEL's file removal takes the root, not one store's tree."""
    return pus_scope.personal_root(_config().toml)


_RETENTION_RE = re.compile(r'RETENTION_DAYS="\$\{KM_BACKUP_RETENTION_DAYS:-(\d+)\}"')


def backup_retention_days() -> int:
    """How long a deleted document can still be in a backup: the BACKUP's own configuration, never a number of
    this module. ``KM_BACKUP_RETENTION_DAYS`` when the environment carries it, else the default written in
    ``deploy/backup.sh`` (read from the script's text). 0 when neither can be read (the screen then shows no
    retention line rather than a wrong one)."""
    raw = os.environ.get("KM_BACKUP_RETENTION_DAYS", "")
    if raw.isdecimal():  # never isdigit: int('²') raises (D-581)
        return int(raw)
    try:
        m = _RETENTION_RE.search((REPO_ROOT / "deploy" / "backup.sh").read_text(encoding="utf-8"))
    except OSError:
        return 0
    return int(m.group(1)) if m else 0


# --- models -------------------------------------------------------------------------------------------------------


class DeclaredFile(BaseModel):
    relpath: str
    size: int = Field(ge=0)


class FolderRef(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=512)
    folder_id: UUID | None = None


class UploadSessionBody(BaseModel):
    files: list[DeclaredFile] = Field(min_length=1)
    folder: FolderRef | None = None


class ResyncFile(BaseModel):
    relpath: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(ge=0)


class ResyncBody(BaseModel):
    files: list[ResyncFile]


# --- GET /me/store ------------------------------------------------------------------------------------------------

_DOC_SELECT = (
    "d.doc_id, d.filename, d.bytes, v.status, d.ingested_at, ff.folder_id, ff.relpath, "
    + overlay.COLUMNS
)
_DOC_FROM = (
    "  FROM km.documents d"
    "  JOIN km.personal_doc_status_v v ON v.doc_id = d.doc_id"
    "  LEFT JOIN LATERAL (SELECT f.folder_id, f.relpath FROM km.personal_folder_files f"
    "                      WHERE f.doc_id = d.doc_id ORDER BY f.folder_id LIMIT 1) ff ON true"
)


def _doc_row(r: Any, shown: frozenset[str]) -> dict:
    return {
        "doc_id": str(r["doc_id"]),
        "filename": r["filename"],
        "bytes": int(r["bytes"]),
        "status": r["status"],
        "ingested_at": r["ingested_at"],
        "folder_id": str(r["folder_id"]) if r["folder_id"] is not None else None,
        "relpath": r["relpath"],
        **overlay.field(r, shown),
    }


def _empty_view(limits: quota.Limits, phase: str) -> dict:
    return {
        "enabled": False,
        "frozen": False,
        "quota_bytes": 0,
        "used_bytes": 0,
        "reserved_bytes": 0,
        "remaining_bytes": 0,
        "upload_limit_bytes": limits.upload_limit_bytes,
        "max_files_per_session": limits.max_files,
        "retention_days": backup_retention_days(),
        "phase": phase,
        "indexes_ready": False,
        "pages_pending": 0,
        "documents_total": 0,
        "documents": [],
        "folders": [],
    }


@router.get("")
def my_store(
    scope: Annotated[Scope, Depends(require_store_view)],
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict:
    eff = _effective_toml()
    limits = quota.limits(eff)
    phase = str(cfg_value(eff, "system.phase", default="retrieval"))
    store = scope.store
    if store is None:
        return _empty_view(limits, phase)
    with request_engine().connect() as conn:
        u = quota.usage(conn, store.quota_mb)
        # the mirror and the job queue have no row-level security: the store is named, from the scope helper
        mirror = conn.execute(
            text("SELECT indexes_ready FROM km.stores_mirror WHERE store_id = km.current_store()")
        ).scalar_one_or_none()
        pages_pending = conn.execute(
            text(
                "SELECT count(*) FROM km.jobs WHERE store_id = km.current_store()"
                f"   AND stage = 'regen_pages' AND status IN {_OPEN_JOB}"  # noqa: S608
            )
        ).scalar_one()
        total = conn.execute(text("SELECT count(*) FROM km.personal_doc_status_v")).scalar_one()
        docs = (
            conn.execute(
                text(
                    f"SELECT {_DOC_SELECT}{_DOC_FROM} ORDER BY d.ingested_at DESC, d.doc_id"  # noqa: S608
                    " LIMIT :limit OFFSET :offset"
                ),
                {"limit": limit, "offset": offset},
            )
            .mappings()
            .all()
        )
        folders = (
            conn.execute(
                text(
                    "SELECT p.folder_id, p.path, p.last_synced_at,"
                    "       (SELECT count(*) FROM km.personal_folder_files f WHERE f.folder_id = p.folder_id)"
                    "         AS file_count"
                    "  FROM km.personal_folders p ORDER BY p.created_at, p.folder_id"
                )
            )
            .mappings()
            .all()
        )
    shown = overlay.shown_sources()
    view = _empty_view(limits, phase)
    view.update(
        enabled=store.enabled and store.frozen_at is None,
        frozen=store.frozen,
        quota_bytes=u.quota_bytes,
        used_bytes=u.used_bytes,
        reserved_bytes=u.reserved_bytes,
        remaining_bytes=u.remaining_bytes,
        indexes_ready=bool(mirror),
        pages_pending=int(pages_pending),
        documents_total=int(total),
        documents=[_doc_row(r, shown) for r in docs],
        folders=[
            {
                "folder_id": str(f["folder_id"]),
                "name": f["path"],
                "file_count": int(f["file_count"]),
                "last_synced_at": f["last_synced_at"],
            }
            for f in folders
        ],
    )
    return view


# --- documents ----------------------------------------------------------------------------------------------------


@router.get("/documents/{doc_id}")
def my_document(doc_id: UUID, scope: Annotated[Scope, Depends(require_store)]) -> dict:
    with request_engine().connect() as conn:
        row = (
            conn.execute(
                text(
                    f"SELECT {_DOC_SELECT}, d.page_count, d.language,"  # noqa: S608
                    f"       d.source_type::text AS source_type{_DOC_FROM} WHERE d.doc_id = :d"
                ),
                {"d": doc_id},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise HTTPException(status_code=404, detail=_DOC_MISSING)
        deferred = conn.execute(
            text(
                "SELECT figure_deferred FROM km.doc_flags"
                " WHERE store_id = km.current_store() AND doc_id = :d"
            ),
            {"d": doc_id},
        ).scalar_one_or_none()
        stages = conn.execute(
            text(
                "SELECT stage, status, reason_code FROM ("
                "  SELECT DISTINCT ON (stage) stage, status, reason_code, job_id FROM km.jobs"
                "   WHERE store_id = km.current_store() AND doc_id = :d ORDER BY stage, job_id DESC) j"
                " ORDER BY job_id"
            ),
            {"d": doc_id},
        ).all()
    out = _doc_row(row, overlay.shown_sources())
    out.update(
        page_count=row["page_count"],
        language=row["language"],
        source_type=row["source_type"],
        figure_deferred=bool(deferred),
        stages=[{"stage": s[0], "status": s[1], "reason_code": s[2]} for s in stages],
    )
    return out


@router.delete("/documents/{doc_id}")
def delete_my_document(doc_id: UUID, scope: Annotated[Scope, Depends(require_store)]) -> dict:
    """Immediate and hard (task PUS-T6.1). The files go AFTER the commit."""
    assert scope.store is not None
    deleter = uploads.document_deleter()
    with request_engine().begin() as conn:
        gone = uploads.delete_document(
            conn,
            doc_id,
            store_id=scope.store.store_id,
            actor=scope.user.user_id,
            deleter=deleter,
        )
    if gone is None:
        raise HTTPException(status_code=404, detail=_DOC_MISSING)
    uploads.remove_deleted_files([gone], _root())
    return {"deleted": True, "doc_id": str(doc_id), "freed_bytes": gone.freed_bytes}


# --- upload sessions ------------------------------------------------------------------------------------------------


def _declared(body: UploadSessionBody, limits: quota.Limits) -> list[uploads.Declared]:
    if len(body.files) > limits.max_files:
        raise HTTPException(status_code=422, detail="too many files in one session")
    out, seen = [], set()
    for f in body.files:
        try:
            rel = uploads.validate_relpath(f.relpath)
        except ValueError:
            raise HTTPException(status_code=422, detail="invalid relpath") from None
        if rel in seen:
            raise HTTPException(status_code=422, detail="duplicate relpath")
        seen.add(rel)
        out.append(uploads.Declared(rel, f.size))
    if body.folder is not None and (body.folder.name is None) == (body.folder.folder_id is None):
        raise HTTPException(status_code=422, detail="folder takes a name or a folder_id")
    return out


@router.post("/upload-session", status_code=201)
def open_upload_session(
    body: UploadSessionBody, scope: Annotated[Scope, Depends(require_store)]
) -> JSONResponse:
    assert scope.store is not None
    eff = _effective_toml()
    limits = quota.limits(eff)
    declared = _declared(body, limits)
    try:
        with request_engine().begin() as conn:
            opened = uploads.open_session(
                conn,
                store_id=scope.store.store_id,
                user_id=scope.user.user_id,
                quota_mb=scope.store.quota_mb,
                declared=declared,
                folder_name=body.folder.name if body.folder else None,
                folder_id=body.folder.folder_id if body.folder else None,
                limits=limits,
                accepted=uploads.accepted_extensions(eff),
                tree=_tree(scope),
            )
    except uploads.OverQuota as e:
        return JSONResponse(
            status_code=413,
            content={
                "detail": "over_quota",
                "selection_bytes": e.selection_bytes,
                "remaining_bytes": e.remaining_bytes,
                "over_by_bytes": e.over_by_bytes,
            },
        )
    except uploads.FileTooLarge as e:
        return JSONResponse(
            status_code=413, content={"detail": "file_too_large", "limit_bytes": e.limit_bytes}
        )
    except uploads.UnknownFolder:
        raise HTTPException(status_code=404, detail=_FOLDER_MISSING) from None
    return JSONResponse(
        status_code=201,
        content={
            "session_id": str(opened.session_id),
            "expires_at": opened.expires_at.isoformat(),
            "reserved_bytes": opened.reserved_bytes,
            "slack_bytes": opened.slack_bytes,
            "files": [{"relpath": rel, "file_seq": seq} for rel, seq in opened.files],
            "skipped": [{"relpath": rel, "reason": "unsupported"} for rel in opened.skipped],
        },
    )


class _OverReservation(Exception):
    pass


class _UndeclaredPart(Exception):
    pass


class _PartSink:
    """Push-parser callbacks: each part named by a declared ``file_seq`` is streamed to
    ``<spool>/<file_seq>.part.tmp``, counted and hashed as written, and moved to ``<spool>/<file_seq>.part.recv``
    when the part ends. It takes its place (``<spool>/<file_seq>.part``) only in the transaction that records it
    (:func:`_record`); a request that records nothing removes its ``.recv`` files (:meth:`discard_received`).
    So a ``.part`` file always holds the part its record names. The part's own filename is ignored. The write is
    clipped at the cap: the byte that would pass reservation plus slack is never written.

    A part sent again is counted in place of what was recorded for it, from its first byte; the recorded copy
    stays on disk until the new one is recorded, so for that long the spool can hold one part more than the
    count says (at most the bytes recorded for that one file)."""

    def __init__(self, spool: Path, recorded: dict[int, int], cap: int) -> None:
        self._spool = spool
        self._recorded = dict(recorded)  # file_seq -> bytes already recorded for it
        self._cap = cap
        self._field = bytearray()
        self._value = bytearray()
        self._headers: dict[bytes, bytes] = {}
        self._out: BinaryIO | None = None
        self._tmp: Path | None = None
        self._seq: int | None = None
        self._hash: Any = None
        self._written = 0  # bytes written by THIS request
        self._part = 0
        self.done: dict[int, tuple[int, str]] = {}

    def callbacks(self) -> MultipartCallbacks:
        return {
            "on_part_begin": self._on_part_begin,
            "on_header_field": self._on_header_field,
            "on_header_value": self._on_header_value,
            "on_header_end": self._on_header_end,
            "on_headers_finished": self._on_headers_finished,
            "on_part_data": self._on_part_data,
            "on_part_end": self._on_part_end,
        }

    def _total(self) -> int:
        return sum(self._recorded.values()) + self._written

    def _on_part_begin(self) -> None:
        self._headers = {}

    def _on_header_field(self, data: bytes, start: int, end: int) -> None:
        self._field += data[start:end]

    def _on_header_value(self, data: bytes, start: int, end: int) -> None:
        self._value += data[start:end]

    def _on_header_end(self) -> None:
        self._headers[bytes(self._field).lower()] = bytes(self._value)
        self._field = bytearray()
        self._value = bytearray()

    def _on_headers_finished(self) -> None:
        _, params = parse_options_header(self._headers.get(b"content-disposition", b""))
        name = (params.get(b"name") or b"").decode("ascii", "replace")
        if not name.isdigit() or int(name) not in self._recorded:
            raise _UndeclaredPart()
        self._seq = int(name)
        self._recorded[self._seq] = 0  # a part sent again replaces what was recorded for it
        self._spool.mkdir(parents=True, exist_ok=True)
        self._tmp = self._spool / f"{self._seq}.part.tmp"
        self._out = self._tmp.open("wb")
        self._hash = hashlib.sha256()
        self._part = 0

    def _on_part_data(self, data: bytes, start: int, end: int) -> None:
        if self._out is None:
            return
        chunk = data[start:end]
        room = self._cap - self._total()
        if len(chunk) > room:
            raise _OverReservation()
        self._out.write(chunk)
        self._hash.update(chunk)
        self._written += len(chunk)
        self._part += len(chunk)

    def _on_part_end(self) -> None:
        if self._out is not None and self._seq is not None and self._tmp is not None:
            self._out.close()
            self._out = None
            # whole: it waits beside its place until the recording transaction moves it there
            self._tmp.replace(received_path(self._spool, self._seq))
            self._tmp = None
            self.done[self._seq] = (self._part, self._hash.hexdigest())
            self._recorded[self._seq] = self._part
            self._written -= self._part  # now counted through _recorded
            self._seq = None

    def discard_received(self) -> None:
        """The request records nothing: the parts it received go, and the spool is as the request found it."""
        for seq in self.done:
            received_path(self._spool, seq).unlink(missing_ok=True)

    def close(self) -> None:
        """End of the request, however it ended. A part that did not arrive whole is removed: nothing
        half-written stays in the spool, and the part it would have replaced is untouched."""
        if self._out is not None:
            self._out.close()
            self._out = None
        if self._tmp is not None:
            self._tmp.unlink(missing_ok=True)
            self._tmp = None


def received_path(spool: Path, seq: int) -> Path:
    """Where a part that has arrived whole waits until it is recorded."""
    return spool / f"{int(seq)}.part.recv"


def _load_session(session_id: UUID) -> uploads.SessionRow | None:
    with request_engine().connect() as conn:
        return uploads.load_open_session(conn, session_id)


def _record(
    session_id: UUID, parts: dict[int, tuple[int, str]], ttl_min: int, cap: int, spool: Path
) -> tuple[int, bool] | None:
    """Record the received parts under the session's row lock. Returns ``(received bytes, over)``, or None for a
    session that is no longer the caller's open one. ``over``: what is now recorded passes reservation plus
    slack — possible only when this request began from a stale view of the session (a part recorded meanwhile
    by another API process; within one process the stream slot excludes it). The session is then discarded in
    this same transaction, whole, as the stream cap does; the caller removes the spool.

    Each recorded part takes its place in the spool HERE, under the row lock, after its record is written and
    before the transaction commits: what the commit later reads is the part this record names. (Should the
    commit of this transaction itself fail after the moves, the commit of the session finds the spool and the
    record differ and refuses those files: :class:`km.pus.uploads.SpoolMismatch`.)"""
    with request_engine().begin() as conn:
        if uploads.load_open_session(conn, session_id, lock=True) is None:
            return None
        received = uploads.record_parts(conn, session_id, parts, ttl_min=ttl_min)
        over = received > cap
        if over:
            uploads.discard_session(conn, session_id)
        else:
            for seq in parts:
                received_path(spool, seq).replace(spool / f"{int(seq)}.part")
        return received, over


#: (store id, session id) of every session with a part stream in flight IN THIS PROCESS.
_STREAMING: set[tuple[str, UUID]] = set()
_STREAMING_LOCK = threading.Lock()


@contextmanager
def _streaming(store_id: str, session_id: UUID) -> Iterator[bool]:
    """The stream slot of one session, held for the block. Yields False, and holds nothing, when another request
    of this process is streaming into the same session.

    Why one at a time: a request's room is ``cap - what the session had received when the request began``. Two
    overlapping requests would each be given the whole room, and N of them N times the room. Keyed by the store
    as well as the session: a caller of another store never meets this slot, so he gets the missing-session
    answer he always gets and learns nothing about the session."""
    key = (store_id, session_id)
    with _STREAMING_LOCK:
        mine = key not in _STREAMING
        if mine:
            _STREAMING.add(key)
    try:
        yield mine
    finally:
        if mine:
            with _STREAMING_LOCK:
                _STREAMING.discard(key)


def _discard(session_id: UUID, tree: Path) -> None:
    with request_engine().begin() as conn:
        uploads.discard_session(conn, session_id)
    uploads.remove_spool(tree, session_id)


@router.post("/upload-session/{session_id}/files")
async def upload_session_files(
    session_id: UUID, request: Request, scope: Annotated[Scope, Depends(require_store)]
) -> JSONResponse:
    """Stream parts into the session. Deliberately takes no ``UploadFile`` (FastAPI would parse the whole body
    into the system temp directory before this code runs, with no cap)."""
    assert scope.store is not None
    ctype, ct_params = parse_options_header(request.headers.get("content-type"))
    boundary = ct_params.get(b"boundary")
    if ctype != b"multipart/form-data" or not boundary:
        raise HTTPException(status_code=422, detail="expected multipart/form-data")
    # the slot is taken BEFORE the session is read and held until its parts are recorded: the view the cap is
    # measured against cannot go stale inside this process
    with _streaming(scope.store.store_id, session_id) as mine:
        if not mine:
            return JSONResponse(status_code=409, content={"detail": "upload_in_progress"})
        return await _stream_parts(session_id, request, scope, boundary)


async def _stream_parts(
    session_id: UUID, request: Request, scope: Scope, boundary: bytes
) -> JSONResponse:
    eff = await run_in_threadpool(_effective_toml)
    limits = quota.limits(eff)
    tree = _tree(scope)
    session = await run_in_threadpool(_load_session, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=_SESSION_MISSING)
    cap = session.reserved_bytes + quota.slack_bytes(
        session.declared_files, limits.slack_per_file_bytes, limits.slack_cap_bytes
    )
    spool = uploads.spool_dir(tree, session_id)
    sink = _PartSink(spool, session.files, cap)
    parser = MultipartParser(boundary, callbacks=sink.callbacks())
    try:
        async for chunk in request.stream():
            if chunk:
                parser.write(chunk)
        parser.finalize()
    except _OverReservation:
        sink.close()
        # the session is discarded WHOLE: its spool, the parts that had arrived included
        await run_in_threadpool(_discard, session_id, tree)
        return JSONResponse(status_code=413, content={"detail": "over_reservation"})
    except _UndeclaredPart:
        sink.close()
        sink.discard_received()
        raise HTTPException(status_code=422, detail="a part is not a declared file") from None
    except FormParserError:
        sink.close()
        sink.discard_received()
        raise HTTPException(status_code=400, detail="malformed multipart body") from None
    except BaseException:
        sink.close()
        sink.discard_received()  # a dropped connection, a cancelled request: nothing is recorded
        raise
    finally:
        sink.close()
    try:
        recorded = await run_in_threadpool(
            _record, session_id, sink.done, limits.reservation_ttl_min, cap, spool
        )
    except BaseException:
        sink.discard_received()
        raise
    if recorded is None:  # expired or closed while the body was streaming
        await run_in_threadpool(uploads.remove_spool, tree, session_id)
        raise HTTPException(status_code=404, detail=_SESSION_MISSING)
    received, over = recorded
    if over:  # discarded whole in the recording transaction; its spool goes now
        await run_in_threadpool(uploads.remove_spool, tree, session_id)
        return JSONResponse(status_code=413, content={"detail": "over_reservation"})
    return JSONResponse(
        status_code=200,
        content={
            "received": [
                {"file_seq": seq, "bytes": size} for seq, (size, _sha) in sorted(sink.done.items())
            ],
            "received_bytes": received,
        },
    )


@router.post("/upload-session/{session_id}/commit")
def commit_upload_session(
    session_id: UUID, scope: Annotated[Scope, Depends(require_store)]
) -> JSONResponse:
    assert scope.store is not None
    eff = _effective_toml()
    tree = _tree(scope)
    store_id = scope.store.store_id
    staged: list[Path] = []
    try:
        try:
            with request_engine().begin() as conn:
                done = uploads.commit_session(
                    conn,
                    session_id=session_id,
                    store_id=store_id,
                    quota_mb=scope.store.quota_mb,
                    effective_toml=eff,
                    tree=tree,
                    deleter=None,
                    actor=scope.user.user_id,
                    staged_raw=staged,
                )
        except BaseException:
            # the transaction rolled back: the raw objects it wrote belong to no row (R-141b-21)
            with request_engine().begin() as conn:
                uploads.discard_staged_raw(conn, staged, tree, store_id)
            raise
    except uploads.Incomplete as e:
        return JSONResponse(
            status_code=409, content={"detail": "incomplete", "missing": list(e.missing)}
        )
    except uploads.SpoolMismatch as e:
        # what is spooled is not what was recorded: those files count as not arrived (the session stays open)
        with request_engine().begin() as conn:
            uploads.reset_parts(conn, session_id, e.missing, tree=tree)
        return JSONResponse(
            status_code=409, content={"detail": "incomplete", "missing": list(e.missing)}
        )
    except uploads.OverQuota as e:
        _discard(session_id, tree)  # refused and discarded as a whole session
        return JSONResponse(
            status_code=413,
            content={
                "detail": "over_quota",
                "selection_bytes": e.selection_bytes,
                "remaining_bytes": e.remaining_bytes,
                "over_by_bytes": e.over_by_bytes,
            },
        )
    if done is None:
        raise HTTPException(status_code=404, detail=_SESSION_MISSING)
    # after the commit: the spool, and the files of the versions this commit superseded
    uploads.remove_spool(tree, session_id)
    uploads.remove_deleted_files(done.superseded, _root())
    return JSONResponse(
        status_code=200,
        content={
            "session_id": str(done.session_id),
            "files": [
                {
                    "file_seq": f.file_seq,
                    "relpath": f.relpath,
                    "outcome": f.outcome,
                    "doc_id": str(f.doc_id) if f.doc_id is not None else None,
                }
                for f in done.files
            ],
            "used_bytes": done.used_bytes,
            "remaining_bytes": done.remaining_bytes,
        },
    )


@router.delete("/upload-session/{session_id}")
def cancel_upload_session(
    session_id: UUID, scope: Annotated[Scope, Depends(require_store)]
) -> dict[Literal["discarded"], bool]:
    with request_engine().begin() as conn:
        cancelled = uploads.cancel_session(conn, session_id)
    if not cancelled:
        raise HTTPException(status_code=404, detail=_SESSION_MISSING)
    uploads.remove_spool(_tree(scope), session_id)
    return {"discarded": True}


# --- re-sync ------------------------------------------------------------------------------------------------------


@router.post("/resync/{folder_id}")
def resync_folder(
    folder_id: UUID, body: ResyncBody, scope: Annotated[Scope, Depends(require_store)]
) -> dict:
    files = []
    for f in body.files:
        try:
            files.append((uploads.validate_relpath(f.relpath), f.sha256))
        except ValueError:
            raise HTTPException(status_code=422, detail="invalid relpath") from None
    with request_engine().connect() as conn:
        result = uploads.resync(conn, folder_id, files)
    if result is None:
        raise HTTPException(status_code=404, detail=_FOLDER_MISSING)
    return {"new": list(result.new), "changed": list(result.changed), "unchanged": result.unchanged}


# --- the personal page image ----------------------------------------------------------------------------------------


@router.get("/pages/{sha256}/{page}.png")
def my_page_image(
    sha256: str, page: str, scope: Annotated[Scope, Depends(require_store)]
) -> FileResponse:
    """Mirrors the corpus route (``/derived/pages``) on the caller's OWN store directory through the same
    ``km.api.page_images.resolve_page_image``: strict validation before any file access, containment on the
    resolved path. ``page`` is the file stem: ``<page>`` (a page render) or ``<page>-f<fig>`` (a figure crop,
    OI-1193 / D-1745). A sha the store does not hold — another store's, a corpus sha, a random one — is the one
    missing-image 404."""
    candidate = resolve_page_image(_tree(scope) / "derived" / "pages", sha256, page)
    if candidate is None:
        raise HTTPException(status_code=404, detail=_IMAGE_MISSING)
    return FileResponse(candidate, media_type="image/png")
