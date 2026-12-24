"""THE ONE PLACE that maps an endpoint name to the model behind it (owner R-146-14), as a HOST FILE written by one
command with an audit row (owner R-146-16) — the record, its one reader, its one writer.

THE RECORD. ``/srv/km/serve/model-map.json`` beside the cap record (``km.dispatch.arrangement``); override order:
the environment ``KM_MODEL_MAP``, then km.toml ``[models].map_path``, then :data:`DEFAULT_PATH` (the test suite points
the variable at a path that does not exist). Outside the repository, never committed. Schema :data:`SCHEMA`::

    {"schema": "serve-model-map-v1", "updated_at": "<UTC>",
     "endpoints": {"<endpoint>": {"model", "served_name", "max_model_len", "basis", "verify", "at", "source",
                                  "written_by", "engine"[, "prefix_caching"][, "reasoning_default"]}}}

``model`` is the weights ROOT as the owner states it (R-147-264; for an external route, the gateway's provider/model string);
``engine`` is a record only, never a routing input (R-136-88). ``prefix_caching`` and ``reasoning_default`` (OI-1346) are
true / false as stated, in the file only when stated; no behaviour reads them. The endpoint set is DERIVED (the dispatch configuration
of both phases plus ``[ocr].hybrid_dots_model``): an entry for any other name is ignored by the reader and printed by
``km models check``. A present file that cannot be used (not JSON, unknown schema, a missing or wrongly typed field, a
directory in its place, a path that cannot be stat-ed or opened) reads as MISSING — never a crash, never a partial read.

WHO WRITES IT. Only :func:`write_entries`, called by ``km.dispatch.statements.state_model`` = ``km models state`` and the
web app's admin page (OI-1346) (OI-1320: the owner's statement is the only model writer; ``km models sync`` became a read-only diagnostic and ``km serve-arrangement set`` writes no entry): one ``serve.model_map`` audit row per
act in the transaction the file write sits inside, the previous file archived, an atomic replace, read-back equality,
one flock beside the records. NOTHING repairs the record by itself, on a mismatch or ever.

WHO READS IT. Only this module. :func:`binding` answers "which model is behind endpoint E, and how sure" with a
:class:`Binding` whose ``status`` is one of :data:`STATUSES` (design DESIGN-MODELMAP 2.1):

    verified   the live read equals the entry                      -> the entry
    stated     the entry has verify "none" (engine reads forbidden) -> the entry
    unread     the live read failed now                            -> the entry, else the last positive read (g)
    ambiguous  the live read names more than one row / engine      -> model None (named default; format acts refuse)
    mismatch   the live read differs from the entry                -> the LIVE read (and an alert)
    observed   no entry, the live read succeeded                   -> the LIVE read (and an alert)
    recorded   an engine-read entry where engine reads are forbidden -> the entry
    unbound    no entry and no positive read in this process       -> nothing (a stamp that must name a model refuses)

The record is ``os.stat``-ed once per resolve and re-parsed only when its (inode, size, mtime) moved, so a sync reaches
a running process at its next call. The live check is cached per (endpoint, gateway): a positive read 60 s, an unread
or ambiguous one 10 s, 2 s per hop, read OUTSIDE the lock. Identity reads go through ``km.common.serving`` (R-136-86);
km-decide's goes through ``km.common.llm.read_decide_identity``, imported lazily (llm.py may import this module; neither
imports the other at module level).

THE STATEMENT, NEVER A READ (owner R-147-263 / R-147-264, lane s147-stated). :func:`stated` answers the same question
from the RECORD ALONE: no live read is attempted whatever ``[models].engine_reads`` says. Only a ``stated`` entry
(basis stated, written by ``km models state``) carries a model; a ``recorded`` one (basis engine-read, written by the
retired engine-read writers) is NOT a statement (OI-1320): its model is None (shown as ``stated_model``); no entry =
``unbound``. Every MODEL-KEYED BEHAVIOUR on the product path reads it: the prompt registry
(km.common.prompts), the adjudication / tension / graph-link serve door (campaign.read_serve_roots) and the d3 pin under
``[decide].identity_source = "stated"`` (km.common.llm). RULE D-CERT AMENDED (R-147-264 supersedes DESIGN-MODELMAP 2.3's
"an ENGINE-REPORTED root read FRESH for the act"): a certificate door compares its certified model with the STATED
entry, never with a live read and never with this module's cached read; NO entry refuses exactly as an unreadable
root did (INV.03b). The dots OCR door (ocr_hybrid), the embed serve identity and the product's fact-match door
(km.claims.resighting) read the statement too; fact_match's default reader (eval tools) still reads the engine.

``[models].engine_reads = "forbidden"`` (R-118-26 installations; THE CODE DEFAULT since OI-1320, R-147-263 /
R-147-264): no live read is attempted anywhere in this module; every entry is ``stated`` (basis stated) or ``recorded``
(basis engine-read). Only ``engine_reads = "allowed"`` turns the live check on, for diagnostics and ``km models sync``.

THE SHARED CONTRACT (PLAN-MODELMAP-BUILD 1.1; eval/reports/session-146/model-registry/l1/CONTRACT-MODELMAP.txt): the
names, the status set, the exceptions, the seams and the signatures below are frozen by lane L1's first commit; a
change is a new commit announced to the controller.
"""

from __future__ import annotations

import contextlib
import contextvars
import fcntl
import json
import logging
import os
import stat
import threading
import time
from collections.abc import Callable, Container, Hashable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

if (
    TYPE_CHECKING
):  # pragma: no cover - typing only (km.common.config is imported lazily at run time)
    from km.common.config import Config

logger = logging.getLogger(__name__)

__all__ = [
    "AMBIGUOUS",
    "AUDIT_ACTION",
    "BASES",
    "BASIS_ENGINE_READ",
    "BASIS_STATED",
    "DEFAULT_PATH",
    "ENGINE_READS",
    "ENGINE_READS_ALLOWED",
    "ENGINE_READS_FORBIDDEN",
    "ENV_PATH",
    "FAMILIES",
    "HOP_TIMEOUT_S",
    "LOCK_NAME",
    "LOCK_TIMEOUT_S",
    "MISMATCH",
    "OBSERVED",
    "POSITIVE_TTL_S",
    "PRODUCTION_DATABASE",
    "RECORDED",
    "SCHEMA",
    "STATED",
    "STATUSES",
    "UNBOUND",
    "UNREAD",
    "UNREAD_TTL_S",
    "VERIFIED",
    "VERIFIES",
    "AuditTransaction",
    "Binding",
    "Entry",
    "IdentityAmbiguous",
    "IdentityUnread",
    "LiveRead",
    "MapRecord",
    "ModelAmbiguous",
    "ModelMapError",
    "ModelMapMalformed",
    "ModelUnbound",
    "ModelUnprofiled",
    "RecordState",
    "Scope",
    "TunedChoice",
    "WriteResult",
    "audit_transaction",
    "binding",
    "cache_clear",
    "current_scope",
    "endpoint_family",
    "endpoint_phases",
    "endpoint_set",
    "engine_reads_for",
    "engine_reads_setting",
    "host_check_permits",
    "host_reads_allowed",
    "entry_dict",
    "format_model",
    "is_default_path",
    "live_read",
    "live_reader",
    "load_record",
    "parse_record",
    "reader_from_roots",
    "reader_from_rows",
    "record_loader",
    "record_lock",
    "record_path",
    "scope",
    "stated",
    "status_of",
    "tuned_choice",
    "write_entries",
]

# ---------------------------------------------------------------------------------------------------------------------
# Names and constants (frozen by the contract)
# ---------------------------------------------------------------------------------------------------------------------

SCHEMA = "serve-model-map-v1"
DEFAULT_PATH = Path("/srv/km/serve/model-map.json")
ENV_PATH = "KM_MODEL_MAP"
#: km.toml ``[models]`` keys (both optional; code defaults; km.toml is not edited by lane L1).
TOML_TABLE = "models"
TOML_MAP_PATH_KEY = "map_path"
TOML_ENGINE_READS_KEY = "engine_reads"
#: OI-1320 / R-147-285 Q1: ``[models.host_checks]`` — the per-endpoint permits (endpoint -> how).
TOML_HOST_CHECKS_KEY = "host_checks"
#: The one flock, beside the record(s): taken by ``km models sync``, ``km models state`` and ``km serve-arrangement set``.
LOCK_NAME = ".serve-record.lock"
#: Previous versions: ``<record dir>/archive/model-map.<UTC>.json``.
ARCHIVE_DIR = "archive"
#: The ``km.audit_log`` action of every write.
AUDIT_ACTION = "serve.model_map"
#: The working database: the DEFAULT path is written only from it (a lane or test writes only where KM_MODEL_MAP points).
PRODUCTION_DATABASE = "km"
#: The record's mode (set by the writer itself, never taken from the umask; never widens an existing file's mode).
FILE_MODE = 0o664
#: A record directory the writer creates.
DIR_MODE = 0o775

VERIFIED = "verified"
STATED = "stated"
UNREAD = "unread"
AMBIGUOUS = "ambiguous"
MISMATCH = "mismatch"
OBSERVED = "observed"
RECORDED = "recorded"
UNBOUND = "unbound"
#: The status set — exactly these eight.
STATUSES: tuple[str, ...] = (
    VERIFIED,
    STATED,
    UNREAD,
    AMBIGUOUS,
    MISMATCH,
    OBSERVED,
    RECORDED,
    UNBOUND,
)
#: Statuses whose model is the LIVE read (RULE K-FORMAT: a format act uses the live model's knowledge row).
LIVE_STATUSES = frozenset({VERIFIED, MISMATCH, OBSERVED})

BASIS_ENGINE_READ = "engine-read"
BASIS_STATED = "stated"
BASES: tuple[str, ...] = (BASIS_ENGINE_READ, BASIS_STATED)

VERIFY_ENGINE = "engine"
VERIFY_DECIDE_HOST = "decide-host"
VERIFY_GATEWAY_ROUTE = "gateway-route"
VERIFY_NONE = "none"
VERIFIES: tuple[str, ...] = (VERIFY_ENGINE, VERIFY_DECIDE_HOST, VERIFY_GATEWAY_ROUTE, VERIFY_NONE)
#: The family readers (a family is how an endpoint's model is read live; "none" is not a family).
FAMILIES: tuple[str, ...] = (VERIFY_ENGINE, VERIFY_DECIDE_HOST, VERIFY_GATEWAY_ROUTE)

ENGINE_READS_ALLOWED = "allowed"
ENGINE_READS_FORBIDDEN = "forbidden"
ENGINE_READS: tuple[str, ...] = (ENGINE_READS_ALLOWED, ENGINE_READS_FORBIDDEN)

#: A positive live read is trusted this long per (endpoint, gateway) — the reranker identity's pattern (llm.py).
POSITIVE_TTL_S = 60.0
#: An unread or ambiguous live read is cached this long, so a dead engine costs one bounded read per window.
UNREAD_TTL_S = 10.0
#: Per-hop timeout of every live read (gateway /model/info, engine /v1/models, the decide host).
HOP_TIMEOUT_S = 2.0
#: How long a writer waits for the flock before it gives up (a held lock never interleaves two writers).
LOCK_TIMEOUT_S = 30.0

#: :attr:`LiveRead.outcome` values.
READ_OK = "read"
READ_UNREAD = "unread"
READ_AMBIGUOUS = "ambiguous"

#: :attr:`RecordState.state` values.
RECORD_ABSENT = "absent"
RECORD_OK = "ok"
RECORD_MALFORMED = "malformed"

#: :attr:`TunedChoice.source` values.
SOURCE_BY_MODEL = "by_model"
SOURCE_DEFAULT = "default"

#: :attr:`ModelMapError.reason` values of the WRITER's refusals and failures (raised as the base class).
WRITE_REFUSED = "write_refused"
LOCK_HELD = "lock_held"
WRITE_FAILED = "write_failed"
COMMIT_FAILED_RESTORED = "commit_failed_restored"
COMMIT_FAILED_UNRESTORED = "commit_failed_unrestored"

# ---------------------------------------------------------------------------------------------------------------------
# Exceptions — EVERY new exception class of the build (wave-2 lanes raise these and define none of their own)
# ---------------------------------------------------------------------------------------------------------------------


class ModelMapError(RuntimeError):
    """The base of every map exception. ``reason`` is the named reason (a class attribute, so a bare instance carries
    it; the writer's refusals set it per instance: :data:`WRITE_REFUSED`, :data:`LOCK_HELD`, :data:`WRITE_FAILED`,
    :data:`COMMIT_FAILED_RESTORED`, :data:`COMMIT_FAILED_UNRESTORED`). ``endpoint`` names the endpoint when there is
    one. Outage verdict: CHARGED (a content / configuration fault, never an engine outage)."""

    reason: str = "model_map_error"

    def __init__(
        self, message: str = "", *, endpoint: str | None = None, reason: str | None = None
    ):
        super().__init__(message or (reason or self.reason))
        self.endpoint = endpoint
        if reason is not None:
            self.reason = reason


class ModelUnbound(ModelMapError):
    """No entry and no positive read in this process: no model can be named (a stamp that must name one refuses)."""

    reason = "model_unbound"


class ModelAmbiguous(ModelMapError):
    """More than one model behind the endpoint where one must be named (a stamp, an extraction batch label)."""

    reason = "model_ambiguous"


class ModelUnprofiled(ModelMapError):
    """A K-FORMAT act on a model with no knowledge row for it (today's reranker refusal of an unregistered root)."""

    reason = "model_unprofiled"


class IdentityUnread(ModelMapError):
    """A K-FORMAT act on an endpoint whose identity cannot be read now although a live read is possible — the entry is
    never used to form the request ("a reranker is never run on a guessed profile")."""

    reason = "identity_unread"


class IdentityAmbiguous(ModelMapError):
    """A K-FORMAT act on an endpoint whose live read names more than one model."""

    reason = "identity_ambiguous"


class ModelMapMalformed(ModelMapError):
    """The record file exists and cannot be used. Raised by :func:`parse_record` and by the WRITER (it never overwrites a
    file it cannot read); the READER catches it and reads the record as MISSING."""

    reason = "record_malformed"


# ---------------------------------------------------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------------------------------------------------


def _stated_flags(prefix_caching: bool | None, reasoning_default: bool | None) -> dict[str, bool]:
    """The optional true / false settings as the file carries them: a setting nobody stated has no key."""
    flags = {"prefix_caching": prefix_caching, "reasoning_default": reasoning_default}
    return {k: v for k, v in flags.items() if v is not None}


@dataclass(frozen=True)
class Entry:
    """One endpoint's entry in the record, as parsed (unknown extra keys are dropped: an older reader never crashes on a
    newer file)."""

    endpoint: str
    model: str
    basis: str
    verify: str
    at: str
    served_name: str | None = None
    max_model_len: int | None = None
    source: str | None = None
    written_by: str | None = None
    engine: str | None = None
    #: OI-1346: serve settings the administrator may state (None = not stated). RECORDS ONLY: no behaviour reads them.
    prefix_caching: bool | None = None
    reasoning_default: bool | None = None

    def as_json(self) -> dict[str, Any]:
        """The entry as the file carries it (without the endpoint, which is its key)."""
        return {
            "model": self.model,
            "served_name": self.served_name,
            "max_model_len": self.max_model_len,
            "basis": self.basis,
            "verify": self.verify,
            "at": self.at,
            "source": self.source,
            "written_by": self.written_by,
            "engine": self.engine,
            **_stated_flags(self.prefix_caching, self.reasoning_default),
        }


@dataclass(frozen=True)
class MapRecord:
    """A parsed record. ``entries`` holds EVERY entry of the file, including names outside the derived endpoint set
    (the reader ignores those; ``km models check`` prints them)."""

    path: str
    updated_at: str
    entries: Mapping[str, Entry]


@dataclass(frozen=True)
class RecordState:
    """What a load found at ``path``: ``state`` is ``absent`` (no file: a NORMAL state), ``ok`` or ``malformed`` (a
    present file that cannot be used: read as missing; ``fault`` says why, paths and field names only)."""

    path: str
    state: str
    record: MapRecord | None = None
    fault: str | None = None

    def entry(self, endpoint: str) -> Entry | None:
        """The entry for ``endpoint``, or None (no file, a malformed file, or no entry)."""
        if self.record is None:
            return None
        return self.record.entries.get(endpoint)


@dataclass(frozen=True)
class LiveRead:
    """One live identity read of one endpoint by its family reader. ``outcome``: ``read`` (exactly one row),
    ``unread`` (nothing could be read; ``reason`` says why) or ``ambiguous`` (more than one row, or more than one engine
    behind the route). ``rows`` are the DISTINCT (root, max_model_len) pairs read."""

    endpoint: str
    family: str
    outcome: str
    rows: tuple[tuple[str, int | None], ...] = ()
    served_name: str | None = None
    engine: str | None = None
    reason: str | None = None
    at: str = ""

    @property
    def model(self) -> str | None:
        """The one root read, or None unless ``outcome`` is ``read``."""
        return self.rows[0][0] if self.outcome == READ_OK and len(self.rows) == 1 else None

    @property
    def max_model_len(self) -> int | None:
        """The window of the one row read, or None."""
        return self.rows[0][1] if self.outcome == READ_OK and len(self.rows) == 1 else None

    @property
    def roots(self) -> tuple[str, ...]:
        """Every distinct root read, sorted."""
        return tuple(sorted({r for r, _ in self.rows}))


@dataclass(frozen=True)
class Binding:
    """What the reader returns for one endpoint: the model the BEHAVIOUR follows (per :data:`STATUSES`), its served name
    and window, the status, the model the entry states (None without an entry), the roots read (ambiguous), and when.
    ``reason`` says why a read failed or was ambiguous (None otherwise)."""

    endpoint: str
    model: str | None
    served_name: str | None
    max_model_len: int | None
    status: str
    stated_model: str | None
    roots_read: tuple[str, ...]
    at: str
    reason: str | None = None


@dataclass(frozen=True)
class TunedChoice[T]:
    """A K-TUNED choice (a prompt per role, a reasoning profile): the value, whether it came from the mapped model's row
    (``by_model``) or the role's named default (``default``), and the binding's model and status it was made on."""

    value: T
    source: str
    model: str | None
    status: str


@dataclass(frozen=True)
class WriteResult:
    """One write: the record path, the archived previous file (None when there was none), the audit row and its
    database, and the entries old -> new per endpoint written (as JSON objects; None = no previous entry)."""

    path: str
    archived: str | None
    audit_id: int
    database: str
    old: Mapping[str, Mapping[str, Any] | None]
    new: Mapping[str, Mapping[str, Any]]


class AuditTransaction(Protocol):
    """The audit transaction the record write sits inside (the :func:`audit_transaction` seam yields one).

    ``database()`` is ``current_database()`` read on THIS transaction's own connection; ``insert(ref)`` adds the one
    ``serve.model_map`` row and returns its id; ``commit()`` commits (a raise is a commit failure). Leaving the context
    without ``commit()`` rolls back."""

    def database(self) -> str: ...

    def insert(self, ref: Mapping[str, Any]) -> int: ...

    def commit(self) -> None: ...


#: ``(endpoint, family, config, served_name) -> LiveRead`` — one family read (``served_name``: the entry's, the input
#: km-decide's read needs; the engine family takes the gateway's).
LiveReader = Callable[[str, str, "Config", "str | None"], LiveRead]
#: ``(path) -> RecordState`` — the stat-cached parse of the file (no ledger row: :func:`load_record` decides that).
RecordLoader = Callable[[Path], RecordState]

# ---------------------------------------------------------------------------------------------------------------------
# The record: path, parse, load
# ---------------------------------------------------------------------------------------------------------------------


def record_path(
    toml: Mapping[str, Any] | None = None, *, environ: Mapping[str, str] | None = None
) -> Path:
    """``$KM_MODEL_MAP`` > km.toml ``[models].map_path`` > :data:`DEFAULT_PATH`. A ``map_path`` that is not a non-empty
    string is ignored (the default applies; ``km models check`` prints the key) — the reader never raises, and the
    writer's guard protects the default path whatever chose it."""
    env = os.environ if environ is None else environ
    value = env.get(ENV_PATH)
    if value and value.strip():
        return Path(value.strip())
    table = (toml or {}).get(TOML_TABLE)
    configured = table.get(TOML_MAP_PATH_KEY) if isinstance(table, Mapping) else None
    if isinstance(configured, str) and configured.strip():
        return Path(configured.strip())
    return DEFAULT_PATH


def is_default_path(path: Path | str) -> bool:
    """True when ``path`` is production's record path (:data:`DEFAULT_PATH`, compared after resolving links)."""
    return os.path.realpath(str(path)) == os.path.realpath(str(DEFAULT_PATH))


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _is_utc_instant(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return False
    return dt.tzinfo is not None


def _opt_str(
    raw: Mapping[str, Any], key: str, where: str, *, non_empty: bool = False
) -> str | None:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or (non_empty and not value.strip()):
        raise ModelMapMalformed(
            f"{where}.{key} must be a {'non-empty ' if non_empty else ''}string or null "
            f"(got {type(value).__name__})"
        )
    return value


def _opt_bool(raw: Mapping[str, Any], key: str, where: str) -> bool | None:
    value = raw.get(key)
    if value is not None and not isinstance(value, bool):
        raise ModelMapMalformed(
            f"{where}.{key} must be true, false or null (got {type(value).__name__})"
        )
    return value


def _parse_entry(endpoint: str, raw: Any, path: str) -> Entry:
    where = f"{path}: endpoints[{endpoint!r}]"
    if not isinstance(raw, Mapping):
        raise ModelMapMalformed(f"{where} is not an object (got {type(raw).__name__})")
    for key in ("model", "basis", "verify", "at"):
        if key not in raw:
            raise ModelMapMalformed(f"{where} has no {key!r} (a required field)")
    model = raw.get("model")
    if not isinstance(model, str) or not model.strip():
        raise ModelMapMalformed(
            f"{where}.model must be a non-empty string (got {type(model).__name__})"
        )
    basis = raw.get("basis")
    if basis not in BASES:
        raise ModelMapMalformed(f"{where}.basis must be one of {BASES}")
    verify = raw.get("verify")
    if verify not in VERIFIES:
        raise ModelMapMalformed(f"{where}.verify must be one of {VERIFIES}")
    at = raw.get("at")
    if not _is_utc_instant(at):
        raise ModelMapMalformed(f"{where}.at must be an ISO-8601 instant with a zone")
    mml = raw.get("max_model_len")
    if mml is not None and (isinstance(mml, bool) or not isinstance(mml, int) or mml <= 0):
        raise ModelMapMalformed(
            f"{where}.max_model_len must be a positive integer or null (got {type(mml).__name__})"
        )
    source = _opt_str(raw, "source", where)
    if basis == BASIS_STATED and not (source and source.strip()):
        raise ModelMapMalformed(f"{where}.source is required when basis is 'stated'")
    return Entry(
        endpoint=endpoint,
        model=model,
        basis=str(basis),
        verify=str(verify),
        at=str(at),
        served_name=_opt_str(raw, "served_name", where, non_empty=True),
        max_model_len=mml,
        source=source,
        written_by=_opt_str(raw, "written_by", where),
        engine=_opt_str(raw, "engine", where),
        prefix_caching=_opt_bool(raw, "prefix_caching", where),
        reasoning_default=_opt_bool(raw, "reasoning_default", where),
    )


def parse_record(doc: Any, *, path: str) -> MapRecord:
    """Validate a decoded record (schema, the ``endpoints`` object, each entry's required fields and types). Raises
    :class:`ModelMapMalformed` naming ``path`` and the field; unknown extra keys are ignored."""
    if not isinstance(doc, Mapping):
        raise ModelMapMalformed(f"{path}: the record is not a JSON object")
    if doc.get("schema") != SCHEMA:
        raise ModelMapMalformed(f"{path}: unknown schema (expected {SCHEMA!r})")
    endpoints = doc.get("endpoints")
    if not isinstance(endpoints, Mapping):
        raise ModelMapMalformed(f"{path}: 'endpoints' must be an object")
    updated = doc.get("updated_at")
    if updated is not None and not isinstance(updated, str):
        raise ModelMapMalformed(f"{path}: 'updated_at' must be a string or null")
    return MapRecord(
        path=path,
        updated_at=str(updated or ""),
        entries={str(e): _parse_entry(str(e), raw, path) for e, raw in endpoints.items()},
    )


def _parse_bytes(data: bytes, path: str) -> MapRecord:
    if not data.strip():
        raise ModelMapMalformed(f"{path}: the file is empty")
    try:
        doc = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ModelMapMalformed(f"{path}: not JSON ({type(exc).__name__})") from exc
    return parse_record(doc, path=path)


def _default_record_loader(path: Path) -> RecordState:
    """One ``os.stat``; a re-parse only when the file's (inode, size, mtime) moved. Never raises."""
    where = str(path)
    try:
        st = os.stat(path)
    except FileNotFoundError:
        with _LOCK:
            _RECORD_CACHE.pop(where, None)
        return RecordState(path=where, state=RECORD_ABSENT)
    except OSError as exc:
        return RecordState(
            path=where,
            state=RECORD_MALFORMED,
            fault=f"{where}: cannot be stat-ed ({type(exc).__name__})",
        )
    if stat.S_ISDIR(st.st_mode):
        return RecordState(
            path=where, state=RECORD_MALFORMED, fault=f"{where}: a directory, not a record file"
        )
    if not stat.S_ISREG(st.st_mode):
        return RecordState(path=where, state=RECORD_MALFORMED, fault=f"{where}: not a regular file")
    key = (int(st.st_ino), int(st.st_size), int(st.st_mtime_ns))
    with _LOCK:
        hit = _RECORD_CACHE.get(where)
    if hit is not None and hit[0] == key:
        return hit[1]
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except FileNotFoundError:
        return RecordState(path=where, state=RECORD_ABSENT)
    except OSError as exc:  # not cached: a permission fix is seen at the next call
        return RecordState(
            path=where,
            state=RECORD_MALFORMED,
            fault=f"{where}: cannot be opened ({type(exc).__name__})",
        )
    try:
        state = RecordState(path=where, state=RECORD_OK, record=_parse_bytes(data, where))
    except ModelMapMalformed as exc:
        state = RecordState(path=where, state=RECORD_MALFORMED, fault=str(exc))
    with _LOCK:
        _RECORD_CACHE[where] = (key, state)
    return state


#: THE RECORD-LOADER SEAM (the autouse test stub replaces it with the fixture record): ``(path) -> RecordState``.
record_loader: RecordLoader = _default_record_loader


def _emit(
    cls: str, *, key: Hashable, severity: str = "warn", detail: Mapping[str, Any] | None = None
) -> None:
    """One ledger row through km.common.degradations.models.emit (imported lazily; once per process per key)."""
    try:
        from km.common.degradations import models as _dm

        _dm.emit(cls, key=key, severity=severity, detail=detail)
    except Exception as exc:  # noqa: BLE001 — telemetry never breaks its caller
        logger.warning("modelmap: ledger emit failed for %s (%s)", cls, type(exc).__name__)


def load_record(
    path: Path | str | None = None, *, toml: Mapping[str, Any] | None = None, emit: bool = False
) -> RecordState:
    """The record at ``path`` (default: :func:`record_path` of ``toml``) through :data:`record_loader`. Never raises.

    ``emit`` (the contract's switch, M-10 / n3): a MALFORMED file writes one ``model.record_missing`` ledger row per
    process per (path, fault) only when ``emit`` is True — a long-running process or a WRITING command. A report
    command (``km status``, ``km models show | check``) passes False and prints the fault itself. An ABSENT file is a
    normal state and never writes anything, whatever ``emit`` says."""
    p = Path(path) if path is not None else record_path(toml)
    try:
        state = record_loader(p)
    except Exception as exc:  # noqa: BLE001 — the reader never crashes its caller: an unusable record reads missing
        state = RecordState(
            path=str(p),
            state=RECORD_MALFORMED,
            fault=f"{p}: the record loader raised {type(exc).__name__}",
        )
    if emit and state.state == RECORD_MALFORMED:
        _emit(
            "model.record_missing",
            key=("record", state.path, state.fault),
            detail={"path": state.path, "fault": state.fault},
        )
    return state


# ---------------------------------------------------------------------------------------------------------------------
# The endpoint set and the installation switch
# ---------------------------------------------------------------------------------------------------------------------


def host_check_permits(toml: Mapping[str, Any] | None) -> dict[str, str]:
    """km.toml ``[models.host_checks]``: ``{endpoint: how}`` — the endpoints the ADMINISTRATOR permits a direct host check
    for, each with how it is made (a non-empty string; owner R-147-285 Q1, OI-1346's admin page records the same). An
    entry with no ``how`` permits nothing. Never raises."""
    table = (toml or {}).get(TOML_TABLE)
    permits = table.get(TOML_HOST_CHECKS_KEY) if isinstance(table, Mapping) else None
    if not isinstance(permits, Mapping):
        return {}
    return {str(e): str(h).strip() for e, h in permits.items() if isinstance(h, str) and h.strip()}


def engine_reads_for(toml: Mapping[str, Any] | None, endpoint: str | None = None) -> str:
    """km.toml ``[models].engine_reads``: ``forbidden`` (THE CODE DEFAULT, OI-1320) or ``allowed``.

    OI-1320 (owner R-147-263 / R-147-264; R-147-285 Q1): the system never depends on reaching an engine host, and the
    model is the owner's statement. A direct host check is an OPTIONAL COMPARISON that warns and never decides or
    refuses, made only where the administrator permits it: the switch ``[models].engine_reads = "allowed"`` AND, for an
    endpoint, a ``[models.host_checks]`` row naming it and how (:func:`host_check_permits`). Absent, ``forbidden`` or any
    other value (a typo) reads ``forbidden``; with ``endpoint`` given, an endpoint without a permit reads ``forbidden``.
    Read by the live check of ``km models show | check | sync | state`` and ``km host-probe``; NOTHING a stage does
    follows it (:func:`stated` is what every behaviour reads)."""
    table = (toml or {}).get(TOML_TABLE)
    value = table.get(TOML_ENGINE_READS_KEY) if isinstance(table, Mapping) else None
    if value != ENGINE_READS_ALLOWED:
        return ENGINE_READS_FORBIDDEN
    if endpoint is not None and endpoint not in host_check_permits(toml):
        return ENGINE_READS_FORBIDDEN
    return ENGINE_READS_ALLOWED


def engine_reads_setting(toml: Mapping[str, Any] | None) -> str:
    """The installation switch alone (:func:`engine_reads_for` with no endpoint; the frozen contract's signature)."""
    return engine_reads_for(toml)


def host_reads_allowed(config: Any, endpoint: str | None = None) -> bool:
    """True only where the administrator permits a host check (:func:`engine_reads_setting`; with ``endpoint``, for that
    endpoint). ``config`` is a Config, a bare km.toml mapping or None (None = not allowed). Never raises."""
    try:
        return engine_reads_for(_toml_of(config), endpoint) == ENGINE_READS_ALLOWED
    except Exception:  # noqa: BLE001 — an unreadable setting never permits a host read
        return False


def _toml_of(config: Any) -> Mapping[str, Any]:
    toml = getattr(config, "toml", config)
    return toml if isinstance(toml, Mapping) else {}


#: (phase, exception class) pairs whose fallback this process has already logged (RV-L1 m7).
_FALLBACK_LOGGED: set[tuple[str, str]] = set()


def _note_dispatch_fallback(phase: str, exc: BaseException) -> None:
    """The trace of the endpoint set's fallback: one WARNING per process per (phase, exception class). `km models
    check` prints its own line for it (km.cli.models)."""
    marker = (phase, type(exc).__name__)
    with _LOCK:
        if marker in _FALLBACK_LOGGED:
            return
        _FALLBACK_LOGGED.add(marker)
    logger.warning(
        "modelmap: the dispatch configuration of phase %s does not load (%s); the endpoint set falls back to the "
        "[dispatch.engines] names",
        phase,
        type(exc).__name__,
    )


def endpoint_phases(config: Config) -> dict[str, tuple[str, ...]]:
    """``{phase: endpoints}`` — the dispatch configuration of each phase (``load_dispatch(arrangement=None)``) plus
    ``[ocr].hybrid_dots_model`` in the phase that serves the OCR engine. Never raises: a dispatch configuration that
    does not load falls back to the ``[dispatch.engines]`` names for both phases (``[hosts]`` keeps its two readers,
    tests/unit/test_host_probe_ceilings.py)."""
    from km.common.config import SYSTEM_PHASES

    toml = _toml_of(config)
    out: dict[str, set[str]] = {}
    for phase in SYSTEM_PHASES:
        try:
            from km.dispatch.config import load_dispatch

            names = set(load_dispatch(config, phase=phase, arrangement=None).engines)
        except Exception as exc:  # noqa: BLE001 — a dispatch config that does not load: the engines' names
            _note_dispatch_fallback(phase, exc)
            dispatch = toml.get("dispatch")
            engines = dispatch.get("engines") if isinstance(dispatch, Mapping) else None
            names = {str(n) for n in engines} if isinstance(engines, Mapping) else set()
        out[phase] = names
    ocr = toml.get("ocr")
    dots = ocr.get("hybrid_dots_model") if isinstance(ocr, Mapping) else None
    if isinstance(dots, str) and dots.strip() and not any(dots in v for v in out.values()):
        out.setdefault("ingestion", set()).add(dots)
    return {phase: tuple(sorted(names)) for phase, names in out.items()}


def endpoint_set(config: Config) -> tuple[str, ...]:
    """Every endpoint of either phase (sorted): the DERIVED endpoint set — no second list."""
    return tuple(sorted({e for names in endpoint_phases(config).values() for e in names}))


def endpoint_family(config: Config | Mapping[str, Any], endpoint: str) -> str:
    """How ``endpoint``'s model is read live: ``decide-host`` (capability decide), ``gateway-route`` (capability
    verify: an external route) or ``engine`` (every other: gateway route -> engine /v1/models)."""
    toml = _toml_of(config)
    dispatch = toml.get("dispatch")
    engines = dispatch.get("engines") if isinstance(dispatch, Mapping) else None
    spec = engines.get(endpoint) if isinstance(engines, Mapping) else None
    capability = spec.get("capability") if isinstance(spec, Mapping) else None
    if capability == "decide":
        return VERIFY_DECIDE_HOST
    if capability == "verify":
        return VERIFY_GATEWAY_ROUTE
    return VERIFY_ENGINE


# ---------------------------------------------------------------------------------------------------------------------
# The live read (cached) and the status of a binding
# ---------------------------------------------------------------------------------------------------------------------


def _unread(endpoint: str, family: str, reason: str, at: str | None = None) -> LiveRead:
    return LiveRead(
        endpoint=endpoint, family=family, outcome=READ_UNREAD, reason=reason, at=at or _utc_now()
    )


def _gateway_root(base_url: str) -> str:
    root = str(base_url).rstrip("/")
    return root[: -len("/v1")] if root.endswith("/v1") else root


def _rows_of(raw: Any) -> tuple[tuple[str, int | None], ...]:
    out: set[tuple[str, int | None]] = set()
    for r in raw or []:
        if not isinstance(r, Mapping) or not r.get("root"):
            continue
        mml = r.get("max_model_len")
        out.add(
            (
                str(r["root"]),
                mml if isinstance(mml, int) and not isinstance(mml, bool) and mml > 0 else None,
            )
        )
    return tuple(sorted(out, key=lambda x: (x[0], x[1] or 0)))


def _read_engine(endpoint: str, config: Config, at: str) -> LiveRead:
    """The ``engine`` family: the gateway route's api_base + served name, then that engine's /v1/models rows matched
    on the served name (PLANE.07), all through km.common.serving at :data:`HOP_TIMEOUT_S` per hop."""
    from km.common import serving

    fam = VERIFY_ENGINE
    base, key = config.llm_base_url, config.llm_api_key
    if not base:
        return _unread(endpoint, fam, "no gateway configured (KM_LLM_BASE_URL)", at)
    route = serving.gateway_alias_routes(base, key, timeout_s=HOP_TIMEOUT_S).get(endpoint)
    if route is None:
        conflicts = serving.gateway_route_conflicts(base, key, timeout_s=HOP_TIMEOUT_S).get(
            endpoint
        )
        if conflicts:
            rows: list[dict[str, Any]] = []
            for r in conflicts:
                rows.extend(
                    serving.engine_model_rows(
                        r.api_base, endpoint, served_name=r.served_name, timeout_s=HOP_TIMEOUT_S
                    )
                )
            return LiveRead(
                endpoint=endpoint,
                family=fam,
                outcome=READ_AMBIGUOUS,
                rows=_rows_of(rows),
                reason=f"the gateway routes {endpoint} to {len(conflicts)} engines (OI-657)",
                at=at,
            )
        return _unread(
            endpoint,
            fam,
            f"the gateway lists no route for {endpoint} (gateway unread or not routed)",
            at,
        )
    raw = serving.engine_model_rows(
        route.api_base, endpoint, served_name=route.served_name, timeout_s=HOP_TIMEOUT_S
    )
    rows_t = _rows_of(raw)
    if not rows_t:
        return LiveRead(
            endpoint=endpoint,
            family=fam,
            outcome=READ_UNREAD,
            served_name=route.served_name,
            engine=route.api_base,
            reason=(
                f"engine {route.api_base} has no /v1/models row named {route.served_name!r} "
                "(engine down, still loading, or serving another name)"
            ),
            at=at,
        )
    ok = len(raw) == 1 and len(rows_t) == 1  # the ROWS test (n5): exactly one matching row
    return LiveRead(
        endpoint=endpoint,
        family=fam,
        outcome=READ_OK if ok else READ_AMBIGUOUS,
        rows=rows_t,
        served_name=route.served_name,
        engine=route.api_base,
        reason=None
        if ok
        else f"engine {route.api_base} reports {len(raw)} rows for {route.served_name!r}",
        at=at,
    )


def _read_gateway_route(endpoint: str, config: Config, at: str) -> LiveRead:
    """The ``gateway-route`` family (an external route, km-verify): the gateway's ``litellm_params.model`` VERBATIM off
    /model/info (km.common.serving's reader) — ONE source for every route of the alias, with or without an api_base
    (RV-L1 m3: a second branch reading the route's served name would name another string for the same serve)."""
    from km.common import serving

    fam = VERIFY_GATEWAY_ROUTE
    base, key = config.llm_base_url, config.llm_api_key
    if not base:
        return _unread(endpoint, fam, "no gateway configured (KM_LLM_BASE_URL)", at)
    body = serving.http_get_json(
        _gateway_root(base) + serving.MODEL_INFO_PATH,
        headers={"Authorization": f"Bearer {key}"} if key else None,
        timeout_s=HOP_TIMEOUT_S,
    )
    rows = (body or {}).get("data") if isinstance(body, dict) else body
    models = sorted(
        {
            str(
                (
                    (r.get("litellm_params") or {})
                    if isinstance(r.get("litellm_params"), dict)
                    else {}
                ).get("model")
                or ""
            )
            for r in (rows if isinstance(rows, list) else [])
            if isinstance(r, dict) and r.get("model_name") == endpoint
        }
        - {""}
    )
    if not models:
        return _unread(
            endpoint,
            fam,
            f"the gateway lists no route for {endpoint} (gateway unread or not routed)",
            at,
        )
    return LiveRead(
        endpoint=endpoint,
        family=fam,
        outcome=READ_OK if len(models) == 1 else READ_AMBIGUOUS,
        rows=tuple((m, None) for m in models),
        served_name=models[0] if len(models) == 1 else None,
        reason=None
        if len(models) == 1
        else f"the gateway routes {endpoint} to {len(models)} models",
        at=at,
    )


def _decide_engine_url(config: Config, endpoint: str) -> str | None:
    from km.common.config import SYSTEM_PHASES
    from km.dispatch.config import load_dispatch

    for phase in SYSTEM_PHASES:
        try:
            spec = load_dispatch(config, phase=phase, arrangement=None).engines.get(endpoint)
        except Exception:  # noqa: BLE001 — an unloadable dispatch config: no engine host to read
            spec = None
        if spec is not None and spec.url:
            return str(spec.url).rstrip("/")
    return None


def _decide_single_row(config: Config, endpoint: str) -> tuple[str | None, str]:
    """The decide engine's served name when its /v1/models lists exactly ONE row (the input taken by the read when
    nothing states it), else (None, why)."""
    from km.common import serving

    url = _decide_engine_url(config, endpoint)
    if not url:
        return (
            None,
            f"no served name for {endpoint} is stated and the dispatch configuration names no engine host",
        )
    body = serving.http_get_json(
        url + "/v1/models", headers=serving.engine_auth_headers(endpoint), timeout_s=HOP_TIMEOUT_S
    )
    rows = body.get("data") if isinstance(body, dict) else None
    ids = sorted({str(r.get("id")) for r in (rows or []) if isinstance(r, dict) and r.get("id")})
    if len(ids) == 1:
        return ids[0], ""
    return None, (
        f"no served name for {endpoint} is stated and its engine lists {len(ids)} model rows "
        "(state it: km models state --served-name)"
    )


def _read_decide(endpoint: str, config: Config, served_name: str | None, at: str) -> LiveRead:
    """The ``decide-host`` family (km-decide): ``llm.read_decide_identity`` (lazy import), looking for the SERVED NAME
    given (the entry's), else today's km.toml statement, else the engine's single row; 2 s per hop; no metrics read."""
    import dataclasses

    from km.common import llm, serving
    from km.common.config import decide_route

    fam = VERIFY_DECIDE_HOST
    configured: str | None
    try:
        route = decide_route(config)
        configured = route.engine_model
        if route.identity_source == "stated":
            # Lane s147-stated: the decide identity IS this record's statement (llm._stated_decide_identity), so a
            # "live read" would only read the entry back and call it verified. No read is made (R-147-263).
            return _unread(
                endpoint,
                fam,
                "[decide].identity_source = stated: the identity is the owner's statement; no live read is made",
                at,
            )
    except Exception:  # noqa: BLE001 — no [decide] route statement: the name comes from elsewhere
        configured = None
    name = served_name or configured
    if not name:
        name, why = _decide_single_row(config, endpoint)
        if not name:
            return _unread(endpoint, fam, why, at)
    cfg = config
    if name != configured:
        toml = dict(_toml_of(config))
        table = toml.get("decide")
        toml["decide"] = {**(table if isinstance(table, Mapping) else {}), "engine_model": name}
        cfg = dataclasses.replace(config, toml=toml)
    ident = llm.read_decide_identity(
        cfg,
        get=lambda url, headers: serving.http_get_json(
            url, headers=headers, timeout_s=HOP_TIMEOUT_S
        ),
        get_text=lambda url, headers: None,
    )
    if not ident.root:
        return _unread(
            endpoint,
            fam,
            f"the decide engine reports no single row named {name!r} ({ident.source} read"
            + (f" from {ident.read_from})" if ident.read_from else ": nothing to read from)"),
            at,
        )
    return LiveRead(
        endpoint=endpoint,
        family=fam,
        outcome=READ_OK,
        rows=((str(ident.root), ident.max_model_len),),
        served_name=ident.served_id or name,
        engine=ident.read_from,
        at=at,
    )


def _default_live_reader(
    endpoint: str, family: str, config: Config, served_name: str | None
) -> LiveRead:
    at = _utc_now()
    if family != VERIFY_GATEWAY_ROUTE and not host_reads_allowed(config, endpoint):
        # Lane s147-hostreads2 (R-147-263; R-147-285 Q1): the ``engine`` and ``decide-host`` families contact an ENGINE
        # HOST, so the seam itself refuses unless the administrator permits a host check for THIS endpoint
        # ([models].engine_reads = "allowed" + a [models.host_checks] row; off by default) — whichever caller reached
        # it (``live_read`` is public). The gateway-route family reads the gateway only.
        return _unread(
            endpoint,
            family,
            f"no host check is permitted for {endpoint} ([models].engine_reads + [models.host_checks], "
            "R-147-285 Q1): nothing read",
            at,
        )
    try:
        if family == VERIFY_DECIDE_HOST:
            return _read_decide(endpoint, config, served_name, at)
        if family == VERIFY_GATEWAY_ROUTE:
            return _read_gateway_route(endpoint, config, at)
        return _read_engine(endpoint, config, at)
    except Exception as exc:  # noqa: BLE001 — a read never breaks its caller: it is an unread with the class named
        return _unread(endpoint, family, f"the {family} read raised {type(exc).__name__}", at)


#: THE LIVE-READ SEAM (the autouse test stub replaces it): ``(endpoint, family, config, served_name) -> LiveRead``.
#: The default reads ``engine`` through km.common.serving (gateway route -> engine rows), ``decide-host`` through
#: llm.read_decide_identity (lazy import) and ``gateway-route`` through serving's /model/info read; 2 s per hop.
live_reader: LiveReader = _default_live_reader

#: Clock seam (the TTL tests).
_clock: Callable[[], float] = time.monotonic


def live_read(
    endpoint: str,
    *,
    config: Config,
    served_name: str | None = None,
    reader: LiveReader | None = None,
    fresh: bool = False,
) -> LiveRead:
    """One endpoint's live read, cached per (endpoint, gateway, reader): :data:`POSITIVE_TTL_S` for a ``read``,
    :data:`UNREAD_TTL_S` otherwise; the read itself runs OUTSIDE the cache lock. ``reader`` — a family reader the CALLER
    injects (its own existing injection point, e.g. a client's rerank identity reader adapted by
    :func:`reader_from_rows`) — WINS over :data:`live_reader` (and so over the autouse test stub). ``fresh`` bypasses
    the cache (an act that relies on what it reads). Never raises: a reader that raises reads ``unread``."""
    family = endpoint_family(config, endpoint)
    fn = reader if reader is not None else live_reader
    base, key = str(config.llm_base_url or ""), str(config.llm_api_key or "")
    cache_key: tuple[Hashable, ...] = (endpoint, family, base, key, served_name or "", reader)
    now = _clock()
    if not fresh:
        with _LOCK:
            hit = _LIVE_CACHE.get(cache_key)
        if hit is not None and hit[0] > now:
            return hit[1]
    try:
        got = fn(endpoint, family, config, served_name)
        read = (
            got
            if isinstance(got, LiveRead)
            else _unread(endpoint, family, "the reader returned no read")
        )
    except Exception as exc:  # noqa: BLE001 — never raises
        read = _unread(endpoint, family, f"the {family} read raised {type(exc).__name__}")
    ttl = POSITIVE_TTL_S if read.outcome == READ_OK else UNREAD_TTL_S
    with _LOCK:
        if cache_key not in _LIVE_CACHE and len(_LIVE_CACHE) >= _CACHE_MAX:
            # Bounded: a caller that builds a new adapter per call (a new reader key each time) never grows the
            # process without limit — expired entries go first, then the oldest.
            for k in [k for k, (expires, _) in _LIVE_CACHE.items() if expires <= now]:
                del _LIVE_CACHE[k]
            while len(_LIVE_CACHE) >= _CACHE_MAX:
                del _LIVE_CACHE[next(iter(_LIVE_CACHE))]
        _LIVE_CACHE[cache_key] = (now + ttl, read)
        if read.outcome == READ_OK:
            lp_key = (endpoint, base, reader)
            _LAST_POSITIVE.pop(lp_key, None)
            while len(_LAST_POSITIVE) >= _CACHE_MAX:
                del _LAST_POSITIVE[next(iter(_LAST_POSITIVE))]
            _LAST_POSITIVE[lp_key] = read
    return read


def _last_positive(endpoint: str, config: Config, reader: LiveReader | None) -> LiveRead | None:
    with _LOCK:
        return _LAST_POSITIVE.get((endpoint, str(config.llm_base_url or ""), reader))


def status_of(
    endpoint: str,
    entry: Entry | None,
    live: LiveRead | None,
    *,
    engine_reads: str = ENGINE_READS_ALLOWED,
    last_positive: LiveRead | None = None,
) -> Binding:
    """THE STATUS TABLE, pure. ``live`` None = no read was attempted (engine reads forbidden). Under ``forbidden``:
    stated (basis stated) / recorded (basis engine-read) / unbound. Otherwise an entry's verify "none" is treated as its
    family's live read (n4: a typed statement cannot switch the check off): read == entry -> verified, != -> mismatch,
    no entry -> observed; ambiguous -> ambiguous (model None, roots_read); unread with an entry -> unread (the entry);
    unread with no entry -> unread on ``last_positive`` when there is one (1.1 g), else unbound."""
    stated = entry.model if entry is not None else None
    if engine_reads == ENGINE_READS_FORBIDDEN or live is None:
        if entry is None:
            return Binding(
                endpoint,
                None,
                None,
                None,
                UNBOUND,
                None,
                (),
                _utc_now(),
                reason="no entry, and no live read is made",
            )
        status = RECORDED if entry.basis == BASIS_ENGINE_READ else STATED
        return Binding(
            endpoint,
            entry.model,
            entry.served_name,
            entry.max_model_len,
            status,
            stated,
            (),
            entry.at,
        )
    if live.outcome == READ_AMBIGUOUS:
        return Binding(
            endpoint,
            None,
            None,
            None,
            AMBIGUOUS,
            stated,
            live.roots,
            live.at,
            reason=live.reason or "ambiguous",
        )
    if live.outcome == READ_OK and live.model is not None:
        model = live.model
        status = OBSERVED if entry is None else (VERIFIED if entry.model == model else MISMATCH)
        window = live.max_model_len
        if window is None and entry is not None and status == VERIFIED:
            window = entry.max_model_len
        served = live.served_name or (entry.served_name if entry is not None else None)
        return Binding(endpoint, model, served, window, status, stated, live.roots, live.at)
    if entry is not None:
        return Binding(
            endpoint,
            entry.model,
            entry.served_name,
            entry.max_model_len,
            UNREAD,
            stated,
            (),
            entry.at,
            reason=live.reason,
        )
    if (
        last_positive is not None
        and last_positive.outcome == READ_OK
        and last_positive.model is not None
    ):
        return Binding(
            endpoint,
            last_positive.model,
            last_positive.served_name,
            last_positive.max_model_len,
            UNREAD,
            None,
            (),
            last_positive.at,
            reason=live.reason,
        )
    return Binding(endpoint, None, None, None, UNBOUND, None, (), live.at, reason=live.reason)


#: The ledger class of each status a resolution reports (degradations.models; the ids are asserted equal there).
_STATUS_CLASS = {
    UNREAD: "model.unread",
    AMBIGUOUS: "model.ambiguous",
    MISMATCH: "model.record_mismatch",
    OBSERVED: "model.record_missing",
    UNBOUND: "model.unbound",
}


def _emit_status(b: Binding) -> None:
    cls = _STATUS_CLASS.get(b.status)
    if cls is None:
        return
    detail = {
        "endpoint": b.endpoint,
        "status": b.status,
        "model": b.model,
        "stated_model": b.stated_model,
        "roots_read": list(b.roots_read),
        "reason": b.reason,
    }
    key: Hashable = (b.endpoint, b.stated_model, b.model, b.roots_read)
    _emit(cls, key=key, severity="info" if b.status == UNREAD else "warn", detail=detail)


def _resolve(
    endpoint: str, *, config: Config | None, reader: LiveReader | None, emit: bool, fresh: bool
) -> Binding:
    try:
        cfg = config
        if cfg is None:
            from km.common.config import load_config

            cfg = load_config()
        toml = _toml_of(cfg)
        state = load_record(toml=toml, emit=emit)
        entry = state.entry(endpoint) if endpoint in endpoint_set(cfg) else None
        reads = engine_reads_for(toml, endpoint)  # OI-1320: per-endpoint permit (R-147-285 Q1)
        if reads == ENGINE_READS_FORBIDDEN:
            b = status_of(endpoint, entry, None, engine_reads=reads)
        else:
            live = live_read(
                endpoint,
                config=cfg,
                served_name=entry.served_name if entry is not None else None,
                reader=reader,
                fresh=fresh,
            )
            b = status_of(
                endpoint,
                entry,
                live,
                engine_reads=reads,
                last_positive=_last_positive(endpoint, cfg, reader),
            )
    except Exception as exc:  # noqa: BLE001 — the reader never crashes its caller
        b = Binding(
            endpoint,
            None,
            None,
            None,
            UNBOUND,
            None,
            (),
            _utc_now(),
            reason=f"the reader raised {type(exc).__name__}",
        )
    if emit:
        _emit_status(b)
    return b


def binding(
    endpoint: str,
    *,
    config: Config | None = None,
    reader: LiveReader | None = None,
    emit: bool = True,
    fresh: bool = False,
) -> Binding:
    """Which model is behind ``endpoint`` now, and how sure (:class:`Binding`). Inside a :func:`scope` the first
    resolution of an endpoint is returned again for the rest of the scope. ``config`` None loads it. ``emit`` False for
    a report path: no ledger row (statuses unread / ambiguous / mismatch / observed / unbound and a malformed record each
    write one row per process per key when True). Never raises."""
    ambient = _AMBIENT.get()
    if ambient is not None:
        return ambient.binding(endpoint, config=config, reader=reader, emit=emit)
    return _resolve(endpoint, config=config, reader=reader, emit=emit, fresh=fresh)


def stated(endpoint: str, *, config: Config | Mapping[str, Any] | None = None) -> Binding:
    """THE OWNER'S STATEMENT of the model behind ``endpoint`` — the record's entry and NOTHING ELSE (R-147-263, R-147-264).

    No live read is ever attempted, whatever ``[models].engine_reads`` says (so it is safe for an engine behind a tunnel
    this host cannot reach, and it cannot recurse through the decide identity read). The statuses are the
    ``forbidden`` rows of :func:`status_of`: ``stated`` (basis stated), ``recorded`` (basis engine-read: NOT a
    statement, OI-1320 — model None, the entry's model in ``stated_model``, the reason says how to state it) or ``unbound`` (no entry, an endpoint outside the derived set, an
    absent or malformed record). No ledger row is written (each caller names its own degradation), no ambient
    :func:`scope` is consulted, and it never raises. ``config`` may be a bare km.toml mapping; None loads it."""
    try:
        from km.common.config import Config as _Config

        if config is None:
            from km.common.config import load_config

            cfg = load_config()
        elif isinstance(config, _Config):
            cfg = config
        else:
            cfg = _Config(
                database_url=None, llm_base_url=None, llm_api_key=None, paths={}, toml=dict(config)
            )
        state = load_record(toml=_toml_of(cfg), emit=False)
        entry = state.entry(endpoint) if endpoint in endpoint_set(cfg) else None
        b = status_of(endpoint, entry, None, engine_reads=ENGINE_READS_FORBIDDEN)
        if b.status == RECORDED:
            # OI-1320 (R-147-264; REVIEW-STATED-MODEL-WORDING-r0 M2): an ENGINE-READ entry (basis engine-read, written by
            # the retired sync / serve-arrangement writers) is NOT the owner's statement: no behaviour follows it. The
            # entry's model stays visible as ``stated_model`` for the reports; ``model`` is None until it is stated.
            return Binding(
                endpoint,
                None,
                None,
                None,
                RECORDED,
                b.stated_model,
                (),
                b.at,
                reason=(
                    f"the entry for {endpoint} was read off an engine (basis engine-read), not stated: "
                    f"km models state --alias {endpoint} --model <root> --source <owner words>"
                ),
            )
        if b.status == UNBOUND:
            why = (
                f"the record at {state.path} is {state.state}"
                if state.state != RECORD_OK
                else f"the record names no model for {endpoint}"
            )
            b = Binding(endpoint, None, None, None, UNBOUND, None, (), b.at, reason=why)
        return b
    except Exception as exc:  # noqa: BLE001 — the reader never crashes its caller
        return Binding(
            endpoint,
            None,
            None,
            None,
            UNBOUND,
            None,
            (),
            _utc_now(),
            reason=f"the reader raised {type(exc).__name__}",
        )


class Scope:
    """ONE resolution per endpoint per unit of work (an /ask, a worker job). A handle that can be PASSED to the threads
    of the unit of work (a context variable does not cross a thread pool by itself)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._bindings: dict[str, Binding] = {}

    def binding(
        self,
        endpoint: str,
        *,
        config: Config | None = None,
        reader: LiveReader | None = None,
        emit: bool = True,
    ) -> Binding:
        """The scope's binding of ``endpoint`` — resolved on first use, then the same for the life of the scope."""
        with self._lock:
            hit = self._bindings.get(endpoint)
        if hit is not None:
            return hit
        b = _resolve(endpoint, config=config, reader=reader, emit=emit, fresh=False)
        with self._lock:
            return self._bindings.setdefault(endpoint, b)


@contextlib.contextmanager
def scope() -> Iterator[Scope]:
    """Open a unit of work: yields a :class:`Scope` and makes it the AMBIENT scope of this context, so that
    :func:`binding` called in the same context returns the scope's binding. A nested ``scope()`` reuses the outer one."""
    outer = _AMBIENT.get()
    if outer is not None:
        yield outer
        return
    sc = Scope()
    token = _AMBIENT.set(sc)
    try:
        yield sc
    finally:
        _AMBIENT.reset(token)


def current_scope() -> Scope | None:
    """The ambient :class:`Scope` of this context, or None."""
    return _AMBIENT.get()


# ---------------------------------------------------------------------------------------------------------------------
# The two knowledge helpers (design 2.1 RULE K-FORMAT, 2.2 K-TUNED)
# ---------------------------------------------------------------------------------------------------------------------


def format_model(binding: Binding, *, profiled: Container[str] | None = None) -> str:
    """RULE K-FORMAT — the model a FORMAT act (the reranker, the dots layout parser, the embedding dimension check) may
    use, or a refusal: verified / mismatch / observed -> the LIVE model; stated / recorded -> the entry (only where
    engine reads are forbidden); unread -> :class:`IdentityUnread` and ambiguous -> :class:`IdentityAmbiguous` although
    an entry exists (the ROWS test: exactly one matching row, n5); unbound -> :class:`ModelUnbound`. ``profiled`` —
    the models that have the act's knowledge row — refuses any other with :class:`ModelUnprofiled`."""
    b, ep = binding, binding.endpoint
    if b.status == UNREAD:
        raise IdentityUnread(
            f"{ep}: the model identity cannot be read now ({b.reason or 'unread'}); a format act never runs on the "
            "record's entry or a guessed model",
            endpoint=ep,
        )
    if b.status == AMBIGUOUS:
        raise IdentityAmbiguous(
            f"{ep}: more than one model answers behind the endpoint (roots read {list(b.roots_read)})",
            endpoint=ep,
        )
    if b.status not in LIVE_STATUSES and b.status not in (STATED, RECORDED):
        raise ModelUnbound(
            f"{ep}: no model can be named ({b.reason or 'no entry and no read'})", endpoint=ep
        )
    if not b.model:
        raise ModelUnbound(f"{ep}: no model can be named (status {b.status})", endpoint=ep)
    if profiled is not None and b.model not in profiled:
        raise ModelUnprofiled(
            f"{ep}: model {b.model!r} has no knowledge row for this act", endpoint=ep
        )
    return b.model


def _detail_value(v: Any) -> Any:
    return v if isinstance(v, str | int | float | bool) or v is None else type(v).__name__


def tuned_choice[T](
    binding: Binding, role: str, rows: Mapping[str, T], default: T, *, emit: bool = True
) -> TunedChoice[T]:
    """RULE K-TUNED — the row of the binding's model for ``role`` (``source`` by_model), else the role's NAMED default
    (``source`` default). LOUD when the role has rows for some model and none for this one: one ``model.unprofiled``
    ledger row per process per (endpoint, role, model) when ``emit``. A role with no rows at all is quiet (listed by
    ``km models check`` line 2). Never raises."""
    model = binding.model
    if model is not None and model in rows:
        return TunedChoice(rows[model], SOURCE_BY_MODEL, model, binding.status)
    if rows and emit:
        _emit(
            "model.unprofiled",
            key=(binding.endpoint, role, model),
            detail={
                "endpoint": binding.endpoint,
                "role": role,
                "model": model,
                "status": binding.status,
                "default": _detail_value(default),
            },
        )
    return TunedChoice(default, SOURCE_DEFAULT, model, binding.status)


def reader_from_rows(fn: Callable[[str, str, str], list[dict]]) -> LiveReader:
    """Adapt a rows reader ``(alias, base_url, api_key) -> [{"root", "max_model_len"}]`` (the shape of
    ``llm.rerank_identity_reader`` and an ``LLMClient(rerank_identity_reader=...)``) to a :data:`LiveReader`. More than
    one row is ``ambiguous`` even when the roots agree (the ROWS test, n5)."""

    def read(endpoint: str, family: str, config: Config, served_name: str | None) -> LiveRead:
        at = _utc_now()
        raw = [
            r
            for r in (
                fn(endpoint, str(config.llm_base_url or ""), str(config.llm_api_key or "")) or []
            )
            if r
        ]
        rows = _rows_of(raw)
        if not rows:
            return _unread(endpoint, family, "the injected reader read no row", at)
        ok = len(raw) == 1 and len(rows) == 1
        return LiveRead(
            endpoint=endpoint,
            family=family,
            outcome=READ_OK if ok else READ_AMBIGUOUS,
            rows=rows,
            served_name=served_name,
            reason=None if ok else f"the injected reader read {len(raw)} rows",
            at=at,
        )

    return read


def reader_from_roots(fn: Callable[[str], list[str]]) -> LiveReader:
    """Adapt a roots reader ``alias -> [roots]`` (the prompt registry's ``reader`` argument) to a :data:`LiveReader`."""

    def read(endpoint: str, family: str, config: Config, served_name: str | None) -> LiveRead:
        at = _utc_now()
        roots = sorted({str(r) for r in (fn(endpoint) or []) if r})
        if not roots:
            return _unread(endpoint, family, "the injected reader read no root", at)
        ok = len(roots) == 1
        return LiveRead(
            endpoint=endpoint,
            family=family,
            outcome=READ_OK if ok else READ_AMBIGUOUS,
            rows=tuple((r, None) for r in roots),
            served_name=served_name,
            reason=None if ok else f"the injected reader read {len(roots)} roots",
            at=at,
        )

    return read


# ---------------------------------------------------------------------------------------------------------------------
# The one writer
# ---------------------------------------------------------------------------------------------------------------------


def entry_dict(
    *,
    model: str,
    basis: str,
    verify: str,
    source: str | None,
    written_by: str,
    served_name: str | None = None,
    max_model_len: int | None = None,
    engine: str | None = None,
    at: str | None = None,
    prefix_caching: bool | None = None,
    reasoning_default: bool | None = None,
) -> dict[str, Any]:
    """One entry as the file carries it, validated (``at`` defaults to now, UTC). Raises :class:`ModelMapMalformed`."""
    doc = {
        "model": model,
        "served_name": served_name,
        "max_model_len": max_model_len,
        "basis": basis,
        "verify": verify,
        "at": at or _utc_now(),
        "source": source,
        "written_by": written_by,
        "engine": engine,
        **_stated_flags(prefix_caching, reasoning_default),
    }
    _parse_entry("<entry>", doc, "<candidate>")
    return doc


def _ensure_dir(d: Path) -> None:
    """Create a record directory at :data:`DIR_MODE` (set explicitly: never the umask's); an existing one is untouched."""
    if d.is_dir():
        return
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, DIR_MODE)


def _open_lock_file(lock: Path) -> int:
    """Open (creating at :data:`FILE_MODE` whatever the umask) the lock file; a FIRST creation must not lock the other
    writers out (r1 n8)."""
    try:
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_EXCL, FILE_MODE)
    except FileExistsError:
        return os.open(lock, os.O_RDWR)
    try:
        os.fchmod(fd, FILE_MODE)
    except OSError:
        os.close(fd)
        raise
    return fd


@contextlib.contextmanager
def record_lock(path: Path | str, *, timeout_s: float = LOCK_TIMEOUT_S) -> Iterator[Path]:
    """Hold the ONE flock beside the record at ``path`` (``<dir>/.serve-record.lock``, created by this function with
    mode 0664 whatever the umask). Waits up to ``timeout_s``, then raises :class:`ModelMapError` (reason
    :data:`LOCK_HELD`): two writers never interleave. Yields the lock file's path."""
    p = Path(path)
    lock = p.parent / LOCK_NAME
    try:
        _ensure_dir(p.parent)
        fd = _open_lock_file(lock)
    except OSError as exc:
        raise ModelMapError(
            f"cannot open the record lock {lock} ({type(exc).__name__}: {exc})", reason=WRITE_FAILED
        ) from exc
    try:
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ModelMapError(
                        f"the record lock {lock} is held by another writer (waited {timeout_s:g} s) — nothing "
                        "was written; run the act again",
                        reason=LOCK_HELD,
                    ) from None
                time.sleep(0.05)
        try:
            yield lock
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


#: os.replace, as a seam (the failure-path tests).
_replace: Callable[[str | Path, str | Path], None] = os.replace


def _write_file(target: Path, data: bytes, mode: int) -> None:
    """``data`` into ``target`` through a sibling temporary file and one atomic replace, at ``mode`` set explicitly."""
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        try:
            os.fchmod(fd, mode)
            view = memoryview(data)
            while view:
                n = os.write(fd, view)
                view = view[n:]
            os.fsync(fd)
        finally:
            os.close(fd)
        _replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _archive(p: Path, old: bytes, mode: int) -> Path:
    arch = p.parent / ARCHIVE_DIR
    _ensure_dir(arch)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    for n in range(100):
        dest = arch / f"{p.stem}.{stamp}{'' if n == 0 else f'.{n}'}{p.suffix}"
        try:
            fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        except FileExistsError:
            continue
        try:
            os.fchmod(fd, mode)
            os.write(fd, old)
        finally:
            os.close(fd)
        return dest
    raise ModelMapError(f"{arch}: no free archive name for {stamp}", reason=WRITE_FAILED)


def _restore(p: Path, old: bytes | None, mode: int) -> bool:
    """Put the previous record back (or remove the new one when there was none). True when it is back."""
    try:
        if old is None:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(p)
        else:
            _write_file(p, old, mode)
        return True
    except OSError:
        return False


def _render(doc: Mapping[str, Any]) -> bytes:
    return (json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def _actor() -> str:
    return f"cli:{os.environ.get('USER', 'admin')}"


class _DbAuditTransaction:
    """The production :class:`AuditTransaction`: one connection of km.common.db's engine, one transaction."""

    def __init__(self, conn: Any, trans: Any):
        self._conn = conn
        self._trans = trans

    def database(self) -> str:
        from sqlalchemy import text

        return str(self._conn.execute(text("SELECT current_database()")).scalar_one())

    def insert(self, ref: Mapping[str, Any]) -> int:
        from sqlalchemy import text

        row = self._conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref) "
                "VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"
            ),
            {
                "a": str(ref.get("actor") or _actor()),
                "ac": AUDIT_ACTION,
                "r": json.dumps(dict(ref), ensure_ascii=False, default=str),
            },
        ).one()
        return int(row.id)

    def commit(self) -> None:
        self._trans.commit()


@contextlib.contextmanager
def _default_audit_transaction() -> Iterator[AuditTransaction]:
    """One connection, one transaction (the shape of km.cli.serve_arrangement._arrangement_audit); leaving without a
    commit rolls back."""
    from km.common.db import get_engine

    with get_engine().connect() as conn:
        trans = conn.begin()
        try:
            yield _DbAuditTransaction(conn, trans)
        finally:
            if trans.is_active:
                trans.rollback()


#: THE AUDIT-TRANSACTION SEAM (the autouse test stub replaces it with an in-memory one that reports a database that is
#: never ``km``, so no test can write the default path): ``() -> ContextManager[AuditTransaction]``.
audit_transaction: Callable[[], contextlib.AbstractContextManager[AuditTransaction]] = (
    _default_audit_transaction
)


def write_entries(
    updates: Mapping[str, Mapping[str, Any]],
    *,
    path: Path | str,
    act: str,
    actor: str | None = None,
    ref: Mapping[str, Any] | None = None,
    lock_held: bool = False,
    lock_timeout_s: float = LOCK_TIMEOUT_S,
) -> WriteResult:
    """THE ONE WRITER. Replace the entries of ``updates`` (endpoint -> :func:`entry_dict`), keep every other entry.

    In order: the flock (unless the caller holds it: ``lock_held``); the previous file read (a malformed one REFUSES —
    :class:`ModelMapMalformed` — it is never overwritten); the audit transaction opened and ``current_database()`` read
    on ITS connection; the DEFAULT path REFUSED (:data:`WRITE_REFUSED`) unless that database is ``km`` — before any
    archive or replace; the one ``serve.model_map`` row (old -> new per endpoint, act, actor, database, ``ref``); the
    previous file archived; an atomic replace at mode 0664 (never widening an existing mode); read-back equality; the
    commit. A failure before the commit rolls the row back and leaves the old file; a COMMIT that fails after the replace
    restores the archived file (:data:`COMMIT_FAILED_RESTORED`) or raises saying the file has no audit row
    (:data:`COMMIT_FAILED_UNRESTORED`). Raises :class:`ModelMapError` on every refusal or failure."""
    p = Path(path)
    if not updates:
        raise ModelMapError("nothing to write (no entry given)", reason=WRITE_REFUSED)
    new = {str(e): dict(doc) for e, doc in updates.items()}
    for e, doc in new.items():
        _parse_entry(e, doc, "<candidate>")
    if is_default_path(p):
        # The guard ALSO before the lock: a lane, clone or test never creates even the lock file beside production's
        # record. The guard of record stays the one inside the transaction (_write_locked), on the row's connection.
        try:
            with audit_transaction() as probe:
                database = probe.database()
        except Exception as exc:  # noqa: BLE001 — an unreadable database refuses the default path
            raise ModelMapError(
                f"REFUSED: {p} is production's record path and this act's database could not be read "
                f"({type(exc).__name__}) — nothing written",
                reason=WRITE_REFUSED,
            ) from exc
        if database != PRODUCTION_DATABASE:
            raise ModelMapError(_refusal(p, database), reason=WRITE_REFUSED)
    lock: contextlib.AbstractContextManager[Any] = (
        contextlib.nullcontext() if lock_held else record_lock(p, timeout_s=lock_timeout_s)
    )
    with lock:
        return _write_locked(p, new, act=act, actor=actor or _actor(), ref=ref)


def _refusal(p: Path, database: str) -> str:
    return (
        f"REFUSED: {p} is production's record path and this act's database is {database!r}, not "
        f"{PRODUCTION_DATABASE!r} — a lane, clone or test writes only where {ENV_PATH} points (nothing written)"
    )


def _write_locked(
    p: Path,
    new: Mapping[str, Mapping[str, Any]],
    *,
    act: str,
    actor: str,
    ref: Mapping[str, Any] | None,
) -> WriteResult:
    old_bytes: bytes | None = None
    old_mode: int | None = None
    old_entries: dict[str, dict[str, Any]] = {}
    try:
        st = os.stat(p)
    except FileNotFoundError:
        st = None
    except OSError as exc:
        raise ModelMapError(
            f"{p}: cannot be stat-ed ({type(exc).__name__})", reason=WRITE_FAILED
        ) from exc
    if st is not None:
        if not stat.S_ISREG(st.st_mode):
            raise ModelMapMalformed(f"{p}: not a regular file — move it aside; nothing was written")
        try:
            old_bytes = p.read_bytes()
        except OSError as exc:
            raise ModelMapError(
                f"{p}: cannot be read ({type(exc).__name__})", reason=WRITE_FAILED
            ) from exc
        old_record = _parse_bytes(old_bytes, str(p))  # ModelMapMalformed: never overwritten
        old_entries = {e: x.as_json() for e, x in old_record.entries.items()}
        old_mode = stat.S_IMODE(st.st_mode)
    mode = FILE_MODE if old_mode is None else (old_mode & FILE_MODE)
    entries = dict(old_entries)
    entries.update({e: dict(doc) for e, doc in new.items()})
    doc = {"schema": SCHEMA, "updated_at": _utc_now(), "endpoints": entries}
    parse_record(doc, path="<candidate>")
    audit_ref: dict[str, Any] = {
        "path": str(p),
        "act": act,
        "actor": actor,
        "endpoints": sorted(new),
        "old": {e: old_entries.get(e) for e in sorted(new)},
        "new": {e: dict(new[e]) for e in sorted(new)},
    }
    if ref:
        audit_ref["context"] = dict(ref)
    try:
        return _write_in_transaction(p, doc, new, old_bytes, old_entries, mode, audit_ref)
    except ModelMapError:
        raise
    except (
        Exception
    ) as exc:  # the store unreachable, the row refused: nothing was replaced or it was put back
        raise ModelMapError(
            f"{p}: the audit transaction failed ({type(exc).__name__}) — nothing was recorded",
            reason=WRITE_FAILED,
        ) from exc


def _write_in_transaction(
    p: Path,
    doc: Mapping[str, Any],
    new: Mapping[str, Mapping[str, Any]],
    old_bytes: bytes | None,
    old_entries: Mapping[str, Mapping[str, Any]],
    mode: int,
    audit_ref: dict[str, Any],
) -> WriteResult:
    with audit_transaction() as tx:
        database = tx.database()
        if is_default_path(p) and database != PRODUCTION_DATABASE:
            raise ModelMapError(_refusal(p, database), reason=WRITE_REFUSED)
        audit_ref["database"] = database
        audit_id = tx.insert(audit_ref)
        archived: Path | None = None
        replaced = False
        try:
            _ensure_dir(p.parent)
            if old_bytes is not None:
                archived = _archive(p, old_bytes, mode)
            _write_file(p, _render(doc), mode)
            replaced = True
            if json.loads(p.read_text(encoding="utf-8")) != json.loads(json.dumps(doc)):
                raise ModelMapError(
                    f"{p}: the written record does not read back equal", reason=WRITE_FAILED
                )
        except BaseException as exc:
            if replaced and not _restore(p, old_bytes, mode):
                raise ModelMapError(
                    f"{p}: the write failed after the replace AND the previous record could not be put back — the "
                    f"file holds a record with NO audit row; restore it from {archived or 'nothing (first write)'}",
                    reason=COMMIT_FAILED_UNRESTORED,
                ) from exc
            if isinstance(exc, ModelMapError):
                raise
            if isinstance(exc, OSError):
                raise ModelMapError(
                    f"{p}: cannot write ({type(exc).__name__}: {exc}) — nothing was recorded",
                    reason=WRITE_FAILED,
                ) from exc
            raise
        try:
            tx.commit()
        except Exception as exc:
            if _restore(p, old_bytes, mode):
                raise ModelMapError(
                    f"{p}: the audit commit failed after the record was replaced; the previous record was put back "
                    f"({type(exc).__name__}) — nothing was recorded",
                    reason=COMMIT_FAILED_RESTORED,
                ) from exc
            raise ModelMapError(
                f"{p}: the audit commit failed after the record was replaced AND the previous record could not be "
                f"put back — the file holds a record with NO audit row; restore it from "
                f"{archived or 'nothing (first write: remove the file)'}",
                reason=COMMIT_FAILED_UNRESTORED,
            ) from exc
    return WriteResult(
        path=str(p),
        archived=str(archived) if archived is not None else None,
        audit_id=audit_id,
        database=database,
        old={e: old_entries.get(e) for e in sorted(new)},
        new={e: dict(new[e]) for e in sorted(new)},
    )


# ---------------------------------------------------------------------------------------------------------------------
# Caches
# ---------------------------------------------------------------------------------------------------------------------

_LOCK = threading.Lock()
#: The most entries each in-process cache holds (the live reads, the last positive reads).
_CACHE_MAX = 512
#: (path) -> ((inode, size, mtime_ns), RecordState)
_RECORD_CACHE: dict[str, tuple[tuple[int, int, int], RecordState]] = {}
#: (endpoint, family, base_url, api_key, served_name, reader) -> (expires, LiveRead)
_LIVE_CACHE: dict[tuple[Hashable, ...], tuple[float, LiveRead]] = {}
#: (endpoint, base_url, reader) -> the last positive LiveRead of this process (1.1 g)
_LAST_POSITIVE: dict[tuple[Hashable, ...], LiveRead] = {}
_AMBIENT: contextvars.ContextVar[Scope | None] = contextvars.ContextVar(
    "km_modelmap_scope", default=None
)


def cache_clear() -> None:
    """Drop the record stat cache, the live-read cache and the last positive reads (tests; a process start does it)."""
    with _LOCK:
        _RECORD_CACHE.clear()
        _LIVE_CACHE.clear()
        _LAST_POSITIVE.clear()
