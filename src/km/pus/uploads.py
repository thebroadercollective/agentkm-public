"""Upload sessions, folders and re-sync of a personal store (PUS-T4.2; docs/plans/session-142/pus/CONTRACTS.md
C-C section 3.3).

The sequence is reserve, stream, commit:

1. :func:`open_session` — under the per-store lock, reserve the declared total against the quota, or refuse
   before any byte is accepted;
2. the route streams each part into the session's spool (``<store tree>/spool/<session id>/``) and
   :func:`record_parts` writes the server's size and sha256 of each; a received part takes its place in the spool
   only in the transaction that records it (``km.api.store``);
3. :func:`commit_session` — under the per-store lock, land the WHOLE session in one transaction, re-checking the
   quota; a file that supersedes a stored version (the same relpath of the same folder with a new sha256) has its
   old version HARD-DELETED in that same transaction (one version per file: no row with status ``superseded``
   persists), through the document-delete function of lane E-DEL. The commit does not trust the record blindly:
   every spooled part is hashed again and must be the recorded size and sha256 (:class:`SpoolMismatch`).

Every function here takes a connection inside a transaction that is ALREADY scoped to the caller's store
(``km.pus.scope``): row-level security restricts each statement to that store, and the ``store_id`` defaults fill
each inserted row. Files are touched only below the store's own tree, and only by session id and file sequence:
no client-supplied name is ever a path component of the spool.

Nothing of a file's content, name or path is logged.
"""

from __future__ import annotations

import hashlib
import importlib
import inspect
import shutil
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Final, Protocol
from uuid import UUID

from sqlalchemy import Connection, text

from km.ingest.intake import ingest_file, map_source_type_detailed
from km.pus import quota

__all__ = [
    "PUBLISHED_DELETE_PARAMETERS",
    "Declared",
    "DeleteResult",
    "DeleteUnavailable",
    "DocumentDeleter",
    "FileTooLarge",
    "MAX_FILENAME_BYTES",
    "Incomplete",
    "OverQuota",
    "SessionRow",
    "SpoolMismatch",
    "UnknownFolder",
    "accepted_extensions",
    "cancel_session",
    "commit_session",
    "delete_document",
    "discard_session",
    "discard_staged_raw",
    "document_deleter",
    "load_open_session",
    "open_session",
    "record_parts",
    "remove_deleted_files",
    "remove_files",
    "remove_spool",
    "reset_parts",
    "resync",
    "spool_dir",
    "storable_name",
    "sweep_expired",
    "validate_relpath",
]

_OPEN: Final = "status = 'open' AND expires_at > now()"

#: The longest file NAME the store's file tree can hold, in bytes of its UTF-8 form (the file-system limit; the
#: commit stages a part under its declared basename for the intake). A client whose own limit counts characters
#: can hold a longer one: 140 two-byte letters are 280 bytes.
MAX_FILENAME_BYTES: Final = 255


# --- what the commit and the delete need from lane E-DEL ----------------------------------------------------


#: Lane pus-del's published function (DELETE-SIGNATURE.txt of branch s142-pus-del at af135bce4, part A):
#: ``km.pus.delete.delete_document(conn, store_id, doc_id, *, actor) -> DocumentDeleteResult`` (never None). As
#: (name, kind) pairs: what the adapter below calls and what tests/unit/pus/test_delete_seam.py pins on the double
#: and, on a tree that holds it, on the real function.
PUBLISHED_DELETE_PARAMETERS: Final = (
    ("conn", inspect.Parameter.POSITIONAL_OR_KEYWORD),
    ("store_id", inspect.Parameter.POSITIONAL_OR_KEYWORD),
    ("doc_id", inspect.Parameter.POSITIONAL_OR_KEYWORD),
    ("actor", inspect.Parameter.KEYWORD_ONLY),
)


class DeleteResult(Protocol):
    """What this lane reads of lane E-DEL's ``DocumentDeleteResult``."""

    @property
    def deleted(self) -> bool: ...  # False: no such document in this store; nothing changed

    @property
    def freed_bytes(self) -> int: ...

    def remove_files(
        self, root: Path
    ) -> int: ...  # AFTER the caller's commit; ``root`` = [personal].root


class DocumentDeleter(Protocol):
    """The document-delete function (task PUS-T6.1, lane E-DEL) with its PUBLISHED signature: in the CALLER's
    transaction, scoped to ``store_id``, it hard-deletes one document with everything hung off it under the
    per-store lock, writes its id-only audit row with ``actor``, and does not commit."""

    def __call__(
        self, conn: Connection, store_id: str, doc_id: UUID, *, actor: str
    ) -> DeleteResult: ...


class DeleteUnavailable(RuntimeError):
    """The document-delete function is not in this tree: a delete, or a commit that supersedes a version, is
    refused rather than leave a superseded row behind."""


def document_deleter() -> DocumentDeleter:
    """Resolve lane E-DEL's function (``km.pus.delete.delete_document``). The ONE place that knows where it
    lives; :func:`delete_document` below is the one place that calls it (the adapter)."""
    try:
        pus_delete = importlib.import_module("km.pus.delete")  # lane E-DEL's module
    except ImportError as e:
        raise DeleteUnavailable("km.pus.delete is not available") from e
    fn = getattr(pus_delete, "delete_document", None)
    if fn is None:
        raise DeleteUnavailable("km.pus.delete.delete_document is not available")
    return fn


# --- declared files -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Declared:
    relpath: str
    size: int


def validate_relpath(relpath: str) -> str:
    """A client relpath in normal form, or ``ValueError``: text (encodable), relative, no ``..``, no empty
    component, no NUL or backslash. It is stored as metadata and feeds the type mapping; it is never used as a
    spool path (only its last component is ever a file name: :func:`storable_name`)."""
    if not relpath or "\x00" in relpath or "\\" in relpath or len(relpath) > 1024:
        raise ValueError("relpath")
    try:
        relpath.encode("utf-8")
    except UnicodeEncodeError:  # a lone surrogate: not text, cannot be stored
        raise ValueError("relpath") from None
    p = PurePosixPath(relpath)
    if p.is_absolute() or relpath.startswith("/") or relpath.endswith("/"):
        raise ValueError("relpath")
    parts = relpath.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("relpath")
    return "/".join(parts)


def accepted_extensions(effective_toml: dict) -> set[str]:
    from km.ingest.intake import _accepted_extensions

    return _accepted_extensions(effective_toml)


def _ext(relpath: str) -> str:
    return PurePosixPath(relpath).suffix.lstrip(".").lower()


def storable_name(relpath: str) -> bool:
    """True when the file's own name (the last component of a VALIDATED relpath) fits the store's file tree.
    The directory components are metadata only and are never a path on the server."""
    return len(PurePosixPath(relpath).name.encode("utf-8")) <= MAX_FILENAME_BYTES


# --- results ----------------------------------------------------------------------------------------------------


class OverQuota(Exception):
    """The selection does not fit: ids and numbers only."""

    def __init__(self, *, selection_bytes: int, remaining_bytes: int) -> None:
        super().__init__("over_quota")
        self.selection_bytes = selection_bytes
        self.remaining_bytes = remaining_bytes

    @property
    def over_by_bytes(self) -> int:
        return self.selection_bytes - self.remaining_bytes


class FileTooLarge(Exception):
    def __init__(self, limit_bytes: int) -> None:
        super().__init__("file_too_large")
        self.limit_bytes = limit_bytes


class UnknownFolder(Exception):
    pass


class SpoolMismatch(Exception):
    """A spooled part is not the size or the sha256 its record says (a request that failed after the part had
    ended, a crash between the move and the record's commit, or a tampered spool). Nothing is stored; the route
    clears those records (:func:`reset_parts`) and answers that the files have not arrived."""

    def __init__(self, missing: tuple[int, ...]) -> None:
        super().__init__(f"{len(missing)} spooled part(s) differ from their record")
        self.missing = missing


class Incomplete(Exception):
    def __init__(self, missing: tuple[int, ...]) -> None:
        super().__init__("incomplete")
        self.missing = missing


@dataclass(frozen=True)
class Opened:
    session_id: UUID
    expires_at: datetime
    reserved_bytes: int
    slack_bytes: int
    files: tuple[tuple[str, int], ...]  # (relpath, file_seq)
    skipped: tuple[str, ...]


@dataclass(frozen=True)
class SessionRow:
    session_id: UUID
    reserved_bytes: int
    declared_files: int
    received_bytes: int
    folder_id: UUID | None
    #: file_seq -> the server's byte count so far (0 = not arrived)
    files: dict[int, int]


@dataclass(frozen=True)
class CommittedFile:
    file_seq: int
    relpath: str
    outcome: str
    doc_id: UUID | None


@dataclass(frozen=True)
class Committed:
    session_id: UUID
    files: tuple[CommittedFile, ...]
    used_bytes: int
    remaining_bytes: int
    #: the deletes of the versions this commit superseded: their files are removed by the caller AFTER its commit
    superseded: tuple[DeleteResult, ...]


# --- the spool ---------------------------------------------------------------------------------------------------


def spool_dir(tree: Path, session_id: UUID) -> Path:
    """``<store tree>/spool/<session id>``: the session id is a server-minted UUID, rendered by ``str``."""
    return tree / "spool" / str(uuid.UUID(str(session_id)))


def remove_spool(tree: Path, session_id: UUID) -> None:
    shutil.rmtree(spool_dir(tree, session_id), ignore_errors=True)


def remove_files(files: Sequence[Path], tree: Path) -> int:
    """Remove ``files`` (after the commit that deleted their rows). Only paths inside ``tree`` are touched."""
    removed = 0
    root = tree.resolve()
    for f in files:
        try:
            target = f.resolve()
            if not target.is_relative_to(root):
                continue
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
            else:
                target.unlink(missing_ok=True)
            removed += 1
        except OSError:
            continue
    return removed


def remove_deleted_files(deleted: Sequence[DeleteResult], root: Path) -> int:
    """AFTER the commit that deleted their rows: the files of each delete, through lane E-DEL's own removal
    (``DocumentDeleteResult.remove_files``, containment included). ``root`` is ``[personal].root``."""
    return sum(d.remove_files(root) for d in deleted)


def discard_staged_raw(conn: Connection, staged: Sequence[Path], tree: Path, store_id: str) -> int:
    """After a commit that FAILED: remove the raw objects it had written (they belong to no row). Under the
    per-store lock, and only a file whose sha256 no document row of the store holds, so a commit that landed the
    same content meanwhile keeps its file. Returns the number removed."""
    if not staged:
        return 0
    quota.lock_store(conn, store_id)
    keep = []
    for f in staged:
        sha = f.name.split(".", 1)[0]
        held = conn.execute(
            text("SELECT 1 FROM km.documents WHERE sha256 = :h"), {"h": sha}
        ).first()
        if held is None:
            keep.append(f)
    return remove_files(keep, tree)


# --- reserve ------------------------------------------------------------------------------------------------------


def sweep_expired(conn: Connection, tree: Path) -> list[UUID]:
    """Mark every expired open reservation of the store ``expired`` and remove its spool. Returns the ids.

    Called by the reserve (so an abandoned session never blocks the next one) and by the personal workers'
    reconcile sweep (``[personal].reconcile_interval_s``). The spool removal is not transactional: a row that is
    marked but whose transaction rolls back loses its spool, which only ever belonged to an expired session."""
    ids = [
        r[0]
        for r in conn.execute(
            text(
                "UPDATE km.personal_upload_sessions SET status = 'expired'"
                " WHERE status = 'open' AND expires_at <= now() RETURNING upload_id"
            )
        )
    ]
    for sid in ids:
        remove_spool(tree, sid)
    return ids


def open_session(
    conn: Connection,
    *,
    store_id: str,
    user_id: str,
    quota_mb: int,
    declared: Sequence[Declared],
    folder_name: str | None,
    folder_id: UUID | None,
    limits: quota.Limits,
    accepted: set[str],
    tree: Path,
) -> Opened:
    """Reserve ``declared`` against the quota under the per-store lock. Raises :class:`OverQuota` (nothing
    reserved, no byte accepted), :class:`FileTooLarge`, :class:`UnknownFolder`. ``declared`` is validated by the
    caller (relpaths, sizes, the file cap)."""
    quota.lock_store(conn, store_id)
    sweep_expired(conn, tree)
    # a file the store cannot take is skipped and named, never reserved: a type that is not accepted, or a name
    # the file tree cannot hold (reserved, it would fail the commit of the WHOLE session on every retry)
    supported = [d for d in declared if _ext(d.relpath) in accepted and storable_name(d.relpath)]
    taken = {d.relpath for d in supported}
    skipped = tuple(d.relpath for d in declared if d.relpath not in taken)
    if any(d.size > limits.upload_limit_bytes for d in supported):
        raise FileTooLarge(limits.upload_limit_bytes)
    selection = sum(d.size for d in supported)
    u = quota.usage(conn, quota_mb)
    if selection > u.remaining_bytes:
        raise OverQuota(selection_bytes=selection, remaining_bytes=u.remaining_bytes)

    if folder_id is not None:
        found = conn.execute(
            text("SELECT 1 FROM km.personal_folders WHERE folder_id = :f"), {"f": folder_id}
        ).first()
        if found is None:
            raise UnknownFolder()
    elif folder_name is not None:
        folder_id = conn.execute(
            text("INSERT INTO km.personal_folders (path) VALUES (:p) RETURNING folder_id"),
            {"p": folder_name},
        ).scalar_one()

    row = conn.execute(
        text(
            "INSERT INTO km.personal_upload_sessions"
            " (user_id, reserved_bytes, declared_files, folder_id, expires_at)"
            " VALUES (:u, :r, :n, :f, now() + make_interval(mins => :ttl))"
            " RETURNING upload_id, expires_at"
        ),
        {
            "u": user_id,
            "r": selection,
            "n": len(supported),
            "f": folder_id,
            "ttl": limits.reservation_ttl_min,
        },
    ).one()
    files: list[tuple[str, int]] = []
    for seq, d in enumerate(supported, start=1):
        conn.execute(
            text(
                "INSERT INTO km.personal_upload_session_files"
                " (upload_id, file_seq, filename, bytes, relpath, declared_bytes)"
                " VALUES (:s, :q, :fn, 0, :rel, :b)"
            ),
            {
                "s": row.upload_id,
                "q": seq,
                "fn": PurePosixPath(d.relpath).name,
                "rel": d.relpath,
                "b": d.size,
            },
        )
        files.append((d.relpath, seq))
    return Opened(
        session_id=row.upload_id,
        expires_at=row.expires_at,
        reserved_bytes=selection,
        slack_bytes=quota.slack_bytes(
            len(supported), limits.slack_per_file_bytes, limits.slack_cap_bytes
        ),
        files=tuple(files),
        skipped=skipped,
    )


# --- stream -------------------------------------------------------------------------------------------------------


def load_open_session(
    conn: Connection, session_id: UUID, *, lock: bool = False
) -> SessionRow | None:
    """The caller's open, unexpired session, or None — for an unknown id, another store's id (row-level security
    hides it), an expired one and a closed one alike."""
    row = conn.execute(
        text(
            "SELECT upload_id, reserved_bytes, declared_files, received_bytes, folder_id"
            f"  FROM km.personal_upload_sessions WHERE upload_id = :s AND {_OPEN}"  # noqa: S608
            + (" FOR UPDATE" if lock else "")
        ),
        {"s": session_id},
    ).one_or_none()
    if row is None:
        return None
    files = {
        int(r[0]): int(r[1]) if r[2] is not None else 0
        for r in conn.execute(
            text(
                "SELECT file_seq, bytes, sha256 FROM km.personal_upload_session_files"
                " WHERE upload_id = :s ORDER BY file_seq"
            ),
            {"s": session_id},
        )
    }
    return SessionRow(
        session_id=row.upload_id,
        reserved_bytes=int(row.reserved_bytes),
        declared_files=int(row.declared_files),
        received_bytes=int(row.received_bytes),
        folder_id=row.folder_id,
        files=files,
    )


def record_parts(
    conn: Connection, session_id: UUID, parts: dict[int, tuple[int, str]], *, ttl_min: int
) -> int:
    """Write the server's ``(bytes, sha256)`` of each received part and push the expiry out (a session expires
    this long after its LAST received part). Returns the session's received bytes."""
    for seq, (size, sha) in parts.items():
        conn.execute(
            text(
                "UPDATE km.personal_upload_session_files SET bytes = :b, sha256 = :h"
                " WHERE upload_id = :s AND file_seq = :q"
            ),
            {"b": size, "h": sha, "s": session_id, "q": seq},
        )
    return int(
        conn.execute(
            text(
                "UPDATE km.personal_upload_sessions SET"
                "   received_bytes = (SELECT COALESCE(sum(bytes), 0) FROM km.personal_upload_session_files"
                "                      WHERE upload_id = :s AND sha256 IS NOT NULL),"
                "   expires_at = now() + make_interval(mins => :ttl)"
                " WHERE upload_id = :s RETURNING received_bytes"
            ),
            {"s": session_id, "ttl": ttl_min},
        ).scalar_one()
    )


def reset_parts(conn: Connection, session_id: UUID, seqs: Sequence[int], *, tree: Path) -> bool:
    """The parts a commit refused (:class:`SpoolMismatch`) count as not arrived: their record is cleared, the
    session's received bytes recomputed, and their spool files removed. False for a session that is no longer
    the caller's open one."""
    if load_open_session(conn, session_id, lock=True) is None:
        return False
    conn.execute(
        text(
            "UPDATE km.personal_upload_session_files SET bytes = 0, sha256 = NULL"
            " WHERE upload_id = :s AND file_seq = ANY(:q)"
        ),
        {"s": session_id, "q": [int(q) for q in seqs]},
    )
    conn.execute(
        text(
            "UPDATE km.personal_upload_sessions SET received_bytes ="
            " (SELECT COALESCE(sum(bytes), 0) FROM km.personal_upload_session_files"
            "   WHERE upload_id = :s AND sha256 IS NOT NULL) WHERE upload_id = :s"
        ),
        {"s": session_id},
    )
    spool = spool_dir(tree, session_id)
    remove_files([p for q in seqs for p in (spool / f"{int(q)}.part", spool / f"c{int(q)}")], tree)
    return True


def discard_session(conn: Connection, session_id: UUID) -> bool:
    """Close an open session as ``discarded`` (its reservation is released at once). The caller removes the
    spool after its commit."""
    return (
        conn.execute(
            text(
                "UPDATE km.personal_upload_sessions SET status = 'discarded'"
                " WHERE upload_id = :s AND status = 'open' RETURNING upload_id"
            ),
            {"s": session_id},
        ).first()
        is not None
    )


def cancel_session(conn: Connection, session_id: UUID) -> bool:
    """The user cancels: only an open, unexpired session of his own store can be cancelled."""
    if load_open_session(conn, session_id, lock=True) is None:
        return False
    return discard_session(conn, session_id)


# --- commit -------------------------------------------------------------------------------------------------------


def _file_rows(conn: Connection, session_id: UUID) -> list:
    return list(
        conn.execute(
            text(
                "SELECT file_seq, filename, relpath, bytes, sha256"
                "  FROM km.personal_upload_session_files WHERE upload_id = :s ORDER BY file_seq"
            ),
            {"s": session_id},
        )
    )


def _spooled(spool: Path, seq: int, filename: str) -> Path | None:
    """The spooled bytes of one file: ``<seq>.part``, or, after a commit that failed past its move, the file it
    was moved to (``c<seq>/<basename>``)."""
    for f in (spool / f"{seq}.part", spool / f"c{seq}" / PurePosixPath(filename).name):
        if f.is_file():
            return f
    return None


def _digest(path: Path) -> tuple[int, str]:
    h, n = hashlib.sha256(), 0
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
            n += len(chunk)
    return n, h.hexdigest()


def commit_session(
    conn: Connection,
    *,
    session_id: UUID,
    store_id: str,
    quota_mb: int,
    effective_toml: dict,
    tree: Path,
    deleter: DocumentDeleter | None,
    actor: str,
    staged_raw: list[Path] | None = None,
) -> Committed | None:
    """Land the whole session in the caller's transaction, under the per-store lock.

    Returns None for a session that is not the caller's open one. Raises :class:`Incomplete` (a declared file has
    not arrived; the session stays open), :class:`SpoolMismatch` (a spooled part is not what its record says;
    nothing is stored) or :class:`OverQuota` (the quota no longer holds; the CALLER discards the session). Any
    other exception rolls the caller's transaction back: nothing is half-committed. Every raw object this commit
    wrote is appended to ``staged_raw``, so that a caller whose transaction failed can remove them
    (:func:`discard_staged_raw`).

    ``deleter`` is resolved by the caller only when needed is not knowable up front, so it may be None: a commit
    that turns out to supersede a version then raises :class:`DeleteUnavailable`."""
    quota.lock_store(conn, store_id)
    session = load_open_session(conn, session_id, lock=True)
    if session is None:
        return None
    rows = _file_rows(conn, session_id)
    missing = tuple(int(r.file_seq) for r in rows if r.sha256 is None)
    if missing:
        raise Incomplete(missing)
    received = sum(int(r.bytes) for r in rows)
    used = quota.used_bytes(conn)
    others = quota.reserved_bytes(conn, exclude=session_id)
    if used + received > quota_mb * quota.MB:
        raise OverQuota(
            selection_bytes=received,
            remaining_bytes=max(0, quota_mb * quota.MB - used - others),
        )

    spool = spool_dir(tree, session_id)
    # the record is not trusted blindly: what is stored is what was recorded, byte for byte
    mismatched = []
    for r in rows:
        f = _spooled(spool, int(r.file_seq), r.filename)
        if f is None or _digest(f) != (int(r.bytes), r.sha256):
            mismatched.append(int(r.file_seq))
    if mismatched:
        raise SpoolMismatch(tuple(mismatched))
    raw_dir = tree / "raw"
    out: list[CommittedFile] = []
    superseded: list[DeleteResult] = []
    for r in rows:
        seq = int(r.file_seq)
        existing = conn.execute(
            text("SELECT doc_id FROM km.documents WHERE sha256 = :h"), {"h": r.sha256}
        ).scalar_one_or_none()
        if existing is not None:
            doc_id, outcome = existing, "duplicate"
        else:
            # ingest_file names the document after the file it is given: the part is moved to its declared
            # basename inside a per-file directory of the spool (the name never leaves the session's spool)
            part = spool / f"{seq}.part"
            named_dir = spool / f"c{seq}"
            named_dir.mkdir(parents=True, exist_ok=True)
            named = named_dir / PurePosixPath(r.filename).name
            if part.exists():
                part.replace(named)
            ext = named.suffix.lstrip(".").lower()
            raw_object = raw_dir / r.sha256[:2] / (f"{r.sha256}.{ext}" if ext else r.sha256)
            fresh = not raw_object.exists()
            source_type, _tier, _origin = map_source_type_detailed(
                r.relpath, _ext(r.relpath), effective_toml
            )
            doc_id = ingest_file(
                conn,
                named,
                source_type=source_type,
                # the logical identity of a version: the same relpath of the same FOLDER. A loose file has none.
                intake_relpath=(
                    f"{session.folder_id}/{r.relpath}" if session.folder_id is not None else None
                ),
                classify_relpath=r.relpath,
                cfg=effective_toml,
                raw_dir=raw_dir,
            )
            if fresh and staged_raw is not None and raw_object.exists():
                staged_raw.append(raw_object)
            outcome = "accepted"
            # only the row this commit created, holding exactly the recorded bytes (verified above)
            conn.execute(
                text("UPDATE km.documents SET bytes = :b WHERE doc_id = :d AND sha256 = :h"),
                {"b": int(r.bytes), "d": doc_id, "h": r.sha256},
            )
            old = conn.execute(
                text("SELECT supersedes FROM km.documents WHERE doc_id = :d"), {"d": doc_id}
            ).scalar_one_or_none()
            if old is not None:
                # one version per file: the superseded version goes in THIS transaction
                if deleter is None:
                    deleter = document_deleter()
                gone = deleter(conn, store_id, old, actor=actor)
                if gone.deleted:
                    superseded.append(gone)
        if session.folder_id is not None:
            conn.execute(
                text(
                    "INSERT INTO km.personal_folder_files (folder_id, doc_id, relpath, sha256)"
                    " VALUES (:f, :d, :rel, :h) ON CONFLICT (folder_id, doc_id) DO NOTHING"
                ),
                {"f": session.folder_id, "d": doc_id, "rel": r.relpath, "h": r.sha256},
            )
        conn.execute(
            text(
                "UPDATE km.personal_upload_session_files SET outcome = :o, doc_id = :d"
                " WHERE upload_id = :s AND file_seq = :q"
            ),
            {"o": outcome, "d": doc_id, "s": session_id, "q": seq},
        )
        out.append(CommittedFile(seq, r.relpath, outcome, doc_id))

    conn.execute(
        text(
            "UPDATE km.personal_upload_sessions SET status = 'committed', committed_at = now()"
            " WHERE upload_id = :s"
        ),
        {"s": session_id},
    )
    if session.folder_id is not None:
        conn.execute(
            text("UPDATE km.personal_folders SET last_synced_at = now() WHERE folder_id = :f"),
            {"f": session.folder_id},
        )
    total = quota.recompute_mirror_bytes(conn, store_id)
    return Committed(
        session_id=session_id,
        files=tuple(out),
        used_bytes=total,
        remaining_bytes=max(0, quota_mb * quota.MB - total - others),
        superseded=tuple(superseded),
    )


# --- delete, re-sync ------------------------------------------------------------------------------------------------


def delete_document(
    conn: Connection, doc_id: UUID, *, store_id: str, actor: str, deleter: DocumentDeleter
) -> DeleteResult | None:
    """THE adapter to lane E-DEL's function: delete one document of the caller's store under the per-store lock
    and recompute the usage. None when the store holds no such document (``deleted`` False: a foreign id is a
    missing id). The caller commits, THEN removes the files (:func:`remove_deleted_files`)."""
    quota.lock_store(conn, store_id)
    gone = deleter(conn, store_id, doc_id, actor=actor)
    if not gone.deleted:
        return None
    quota.recompute_mirror_bytes(conn, store_id)
    return gone


@dataclass(frozen=True)
class ResyncResult:
    new: tuple[str, ...]
    changed: tuple[str, ...]
    unchanged: int


def resync(
    conn: Connection, folder_id: UUID, files: Sequence[tuple[str, str]]
) -> ResyncResult | None:
    """Compare the client's ``(relpath, sha256)`` list with what the folder holds. It NEVER deletes and never
    writes a document (R-141b-6): a relpath that is gone from the client's list is simply not mentioned.
    None for a folder the caller's store does not hold."""
    if (
        conn.execute(
            text("SELECT 1 FROM km.personal_folders WHERE folder_id = :f"), {"f": folder_id}
        ).first()
        is None
    ):
        return None
    known: dict[str, set[str]] = {}
    for rel, sha in conn.execute(
        text(
            "SELECT f.relpath, f.sha256 FROM km.personal_folder_files f"
            "  JOIN km.documents d ON d.doc_id = f.doc_id WHERE f.folder_id = :f"
        ),
        {"f": folder_id},
    ):
        known.setdefault(rel, set()).add(sha)
    new, changed, unchanged = [], [], 0
    for rel, sha in files:
        if rel not in known:
            new.append(rel)
        elif sha in known[rel]:
            unchanged += 1
        else:
            changed.append(rel)
    return ResyncResult(tuple(new), tuple(changed), unchanged)
