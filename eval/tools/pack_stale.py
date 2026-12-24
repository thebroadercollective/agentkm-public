"""OI-1155 (owner R-146-49; DESIGN-OI1154-1155 r1, sha256 34a219a1..., section 5; lane s146-oi1155) — the PACK-STALENESS
CHECK: does an evaluation pack keyed by chunk id or canonical offset still read the store it is run on?

Why no column (the design's recorded decision): a chunk commit deletes every chunk of a document and inserts new rows
with new ids whatever changed (src/km/ingest/chunk.py ChunkHandler.commit); a normalize commit re-stamps
``km.documents.canon_sha256`` (src/km/ingest/normalize.py ``_UPDATE_DOC_SQL``); neither keeps history. So the truth for a
chunk-id key is whether the id still resolves to the same document and span, and for an offset key whether the canonical
slice still equals the recorded text. This tool reads that truth for any pack, old or new. A rule: EVAL.35.

VERBS
  keys      --in F [--in F2 ...] --out K --kind chunk|span  + dotted paths ([] for lists): writes a keys file from a flat
            or nested JSONL. ``--text`` is HASHED (the keys file carries ``text_sha256``, never the text).
  stamp     --keys K --out FRAME.json: per document of K its raw sha256, canon_sha256, chunk count, a digest of its sorted
            (chunk_id, char_start, char_end) and its last done chunk job's time; the database name and the server time.
            Run when a pack is built. It writes no frame when a span-key document's canon file is unreadable or fails
            the canon integrity check.
  check     --keys K [--frame F] --out D [--emit-rekey]: the verdict, the counts and the stale documents. With
            ``--emit-rekey`` (needs ``--frame``) a map old chunk id -> live chunk id for chunk keys whose recorded
            (doc_id, char_start, char_end) is live in EXACTLY ONE chunk while the document's canon_sha256 equals the
            frame's (exact only; nothing is guessed).
  rechunked --since TS [--out F.json]: documents with a done chunk job after TS. A document with chunks and no readable
            done chunk job is listed ``unreadable``, never ``unchanged`` (km.jobs retention is no contract: a clone reset
            or a personal-store purge deletes jobs). ``check`` does not depend on km.jobs.

KEYS FILE (JSONL; one key per line; unknown fields refuse):
  {"key": "chunk", "chunk_id": <uuid>, "doc_id"?: <uuid>, "char_start"?: int, "char_end"?: int}   (start and end together)
  {"key": "span", "doc_id": <uuid>, "char_start": int, "char_end": int, "text"?: str, "text_sha256"?: <64 hex>}
  Exact duplicates are dropped; a chunk key whose fields are a subset of another key for the same chunk id merges into it
  (both counted in the report). A slice is compared EXACTLY (code points, so bytes of UTF-8): a whitespace-only
  difference is a difference — the key is an offset, nothing is normalised. A keys file a kit writes with raw ``text``
  is text-bearing: keep it under ``local-only/`` (LANE.09); ``keys`` itself writes hashes only.

CLASSES
  chunk key  same | moved (the id resolves to another document or span) | gone_doc_present | gone_doc_absent |
             gone_doc_unrecorded (the key names no document)
  span key   slice_equal | slice_differs | out_of_range | document_absent | unverifiable (no text, no text_sha256, and no
             frame whose canon_sha256 the document still carries)
  frame      canon_sha256_differs | chunk_digest_differs | document_absent      (per document of the frame)
  store      canon_file_differs, the canon integrity class (review RV-OI1154D m9; design r1 5.3): normalize writes the
             canon file in PREPARE and stamps canon_sha256 in COMMIT, at a path keyed by the RAW sha256, so a failed
             commit can leave the two apart; for every document of a span key (the keys that read the canon text) the
             sha256 of the canon text read is compared with km.documents.canon_sha256.

VERDICT (three outcomes, three acts; EVAL.02's shape; an instrument, never a gate, EVAL.10). Precedence top-down:
  NO-READING rc 2  wrong database, a personal database, malformed key or frame, zero keys, an unreadable canon file of a
                   span key's document, a canon integrity mismatch (also a store finding to file), or (design r1, m9) ANY
                   unverifiable key when no stale class fired: a pack is FRESH only when every key was verified. Act: fix
                   the input (stamp a frame, add text hashes, or exclude those keys by record); nothing is concluded.
  PACK-STALE rc 3  a moved, gone, differing, out-of-range or absent class > 0 (chunk, span or frame); the verdict line
                   names every class that fired (``fired=``). Act: re-key by the emitted map where exact; exclude or
                   re-anchor the rest by a recorded rule; never read the pack silently.
  PACK-FRESH rc 0  every key same / slice_equal and, with a frame, every frame document equal. Act: run the reading.
  Any unverifiable key also prints its own ``UNVERIFIABLE`` line with the count.

THE FRAME (RV-CODE-OI1155 m2). A frame certifies only the canon it was stamped on: stamp when the pack is built. Its
ownership is on the verdict line (``frame[keys=match|differ db=<the stamping database> ...]``). A frame whose
keys_sha256 is not the keys file's certifies NO span key: those keys read unverifiable, so the pack reads NO-READING
unless a stale class fired, and ``--emit-rekey`` re-keys nothing (``frame_not_owned``). A late stamp of an old pack
cannot be detected: give span keys text_sha256.

LIMITS (RV-CODE-OI1155 m3, m4, n4). A chunk key's ``same`` asserts the id, the document and the span, not
km.chunks.text: an in-place text rewrite (embed rewrites a visual chunk's caption; a canon renormalised before its
re-chunk) is not seen without a frame, and with a frame only the canon case reads STALE. ``rechunked`` reads
finished_at, which is the done transaction's START (now()), so a commit that straddles --since reads ``unchanged``
(give --since a margin), and a clone kit that re-chunks without a job row (eval/tools/cs3_arms.py) is invisible to it.
A pack with no chunk keys still reads PACK-STALE on frame:chunk_digest_differs after a re-chunk, though no offset moved
(it errs toward STALE; ``fired=`` names it).

GUARDS. Read-only: ``BEGIN READ ONLY`` in the SQL itself (MIG.12), ``SET LOCAL statement_timeout``, and the first query
asserts ``transaction_read_only = on`` and ``current_database() = --expect-db`` (default ``km``; a clone is named
explicitly, EVAL.27); a statement timeout of 0 or below refuses. The DSN comes from the process environment only
(``driver_dsn``, OI-570) and is never printed. A personal store refuses by its schema marker (km.pus.guard.is_personal_db,
RV-CODE-OI1155 m1) and, as a second guard, by name (``km_personal`` or a ``_personal`` / ``_pers`` twin). Chunk and
document reads are by primary key or the doc_id indexes, in batches (MIG.06). The canon text is read only through ``km.common.spanmap.read_canon_text`` (ING.03). No
model call. Outputs carry ids, counts and sha256 only: never a text.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from km.common.jsonl import jsonl_lines

__all__ = [
    "CANON_FILE_DIFFERS",
    "CHUNK_CLASSES",
    "FRAME_CLASSES",
    "NO_READING",
    "PACK_FRESH",
    "PACK_STALE",
    "SPAN_CLASSES",
    "CanonRead",
    "CheckResult",
    "ChunkKey",
    "ChunkRow",
    "DocRow",
    "Frame",
    "FrameDoc",
    "KeyMalformed",
    "PackStaleRefused",
    "SpanKey",
    "StoreView",
    "build_parser",
    "check_pack",
    "chunk_digest",
    "classify_chunk",
    "classify_span",
    "dedupe_keys",
    "evaluate",
    "extract_keys",
    "fired_classes",
    "main",
    "open_readonly",
    "parse_frame",
    "parse_key",
    "parse_since",
    "read_keys",
    "rechunked_since",
    "stamp_pack",
    "unverifiable_line",
    "verdict_line",
]

TOOL = "eval/tools/pack_stale.py"
FRAME_VERSION = 1
REPORT_VERSION = 1

PACK_FRESH = "PACK-FRESH"
PACK_STALE = "PACK-STALE"
NO_READING = "NO-READING"
RC = {PACK_FRESH: 0, NO_READING: 2, PACK_STALE: 3}

CHUNK_SAME = "same"
CHUNK_MOVED = "moved"
CHUNK_GONE_DOC_PRESENT = "gone_doc_present"
CHUNK_GONE_DOC_ABSENT = "gone_doc_absent"
CHUNK_GONE_DOC_UNRECORDED = "gone_doc_unrecorded"
CHUNK_CLASSES: tuple[str, ...] = (
    CHUNK_SAME,
    CHUNK_MOVED,
    CHUNK_GONE_DOC_PRESENT,
    CHUNK_GONE_DOC_ABSENT,
    CHUNK_GONE_DOC_UNRECORDED,
)

SPAN_EQUAL = "slice_equal"
SPAN_DIFFERS = "slice_differs"
SPAN_OUT_OF_RANGE = "out_of_range"
SPAN_DOC_ABSENT = "document_absent"
SPAN_UNVERIFIABLE = "unverifiable"
SPAN_CLASSES: tuple[str, ...] = (
    SPAN_EQUAL,
    SPAN_DIFFERS,
    SPAN_OUT_OF_RANGE,
    SPAN_DOC_ABSENT,
    SPAN_UNVERIFIABLE,
)

FRAME_CANON_DIFFERS = "canon_sha256_differs"
FRAME_DIGEST_DIFFERS = "chunk_digest_differs"
FRAME_DOC_ABSENT = "document_absent"
FRAME_CLASSES: tuple[str, ...] = (FRAME_CANON_DIFFERS, FRAME_DIGEST_DIFFERS, FRAME_DOC_ABSENT)

CANON_FILE_DIFFERS = "canon_file_differs"

#: rekey outcomes for a non-same chunk key (counts in the report)
REKEY_OUTCOMES: tuple[str, ...] = (
    "rekeyed",
    "frame_not_owned",
    "no_span_recorded",
    "document_absent",
    "canon_not_equal_to_frame",
    "span_not_live",
    "span_ambiguous",
)

BATCH = 500
DEFAULT_TIMEOUT_S = 120
TIMEOUT_REFUSAL = "--statement-timeout-s must be > 0 (0 turns the statement timeout off, MIG.06)"
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_CHUNK_FIELDS = frozenset({"key", "chunk_id", "doc_id", "char_start", "char_end"})
_SPAN_FIELDS = frozenset({"key", "doc_id", "char_start", "char_end", "text", "text_sha256"})


class PackStaleRefused(Exception):
    """A refusal before or instead of a reading (NO-READING, rc 2). Its message names databases, fields and line
    numbers only: never a DSN, a value from a key, or a text."""


class KeyMalformed(ValueError):
    """One key line does not fit the keys-file schema (the message names fields only)."""


# ------------------------------------------------------------------------------------------------------------- keys


@dataclass(frozen=True)
class ChunkKey:
    line: int
    chunk_id: str
    doc_id: str | None = None
    char_start: int | None = None
    char_end: int | None = None

    def fields(self) -> tuple[Any, ...]:
        return (self.chunk_id, self.doc_id, self.char_start, self.char_end)

    def record(self) -> dict[str, Any]:
        out: dict[str, Any] = {"key": "chunk", "chunk_id": self.chunk_id}
        if self.doc_id is not None:
            out["doc_id"] = self.doc_id
        if self.char_start is not None:
            out["char_start"] = self.char_start
            out["char_end"] = self.char_end
        return out


@dataclass(frozen=True)
class SpanKey:
    line: int
    doc_id: str
    char_start: int
    char_end: int
    #: never written to any output (a keys file a kit wrote may carry it; ``keys`` writes text_sha256 instead)
    text: str | None = field(default=None, repr=False)
    text_sha256: str | None = None

    def fields(self) -> tuple[Any, ...]:
        return (self.doc_id, self.char_start, self.char_end, self.text, self.text_sha256)

    def record(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "key": "span",
            "doc_id": self.doc_id,
            "char_start": self.char_start,
            "char_end": self.char_end,
        }
        if self.text_sha256 is not None:
            out["text_sha256"] = self.text_sha256
        return out


Key = ChunkKey | SpanKey


def _uuid(obj: Mapping[str, Any], name: str) -> str:
    v = obj.get(name)
    if not isinstance(v, str):
        raise KeyMalformed(f"{name} is not a string")
    try:
        return str(uuid.UUID(v))
    except ValueError:
        raise KeyMalformed(f"{name} is not a UUID") from None


def _offset(obj: Mapping[str, Any], name: str) -> int:
    v = obj.get(name)
    if not isinstance(v, int) or isinstance(v, bool) or v < 0:
        raise KeyMalformed(f"{name} is not a non-negative integer")
    return v


def parse_key(obj: Any, line: int) -> Key:
    """One keys-file record -> a key, or :class:`KeyMalformed` (fields named, values never echoed)."""
    if not isinstance(obj, dict):
        raise KeyMalformed("the line is not a JSON object")
    kind = obj.get("key")
    if kind == "chunk":
        extra = set(obj) - _CHUNK_FIELDS
        if extra:
            raise KeyMalformed(f"unknown field(s) {sorted(extra)} for a chunk key")
        chunk_id = _uuid(obj, "chunk_id")
        doc_id = _uuid(obj, "doc_id") if "doc_id" in obj else None
        has_s, has_e = "char_start" in obj, "char_end" in obj
        if has_s != has_e:
            raise KeyMalformed("char_start and char_end must be given together")
        cs = ce = None
        if has_s:
            cs, ce = _offset(obj, "char_start"), _offset(obj, "char_end")
            if cs > ce:
                raise KeyMalformed("char_start > char_end")
        return ChunkKey(line=line, chunk_id=chunk_id, doc_id=doc_id, char_start=cs, char_end=ce)
    if kind == "span":
        extra = set(obj) - _SPAN_FIELDS
        if extra:
            raise KeyMalformed(f"unknown field(s) {sorted(extra)} for a span key")
        doc_id = _uuid(obj, "doc_id")
        cs, ce = _offset(obj, "char_start"), _offset(obj, "char_end")
        if cs > ce:
            raise KeyMalformed("char_start > char_end")
        text = obj.get("text")
        if "text" in obj and not isinstance(text, str):
            raise KeyMalformed("text is not a string")
        if isinstance(text, str) and not _encodable(text):
            raise KeyMalformed("text is not valid Unicode (a lone surrogate)")
        tsha = obj.get("text_sha256")
        if "text_sha256" in obj and (not isinstance(tsha, str) or not _HEX64.match(tsha)):
            raise KeyMalformed("text_sha256 is not 64 lower-case hex digits")
        if isinstance(text, str) and isinstance(tsha, str) and _sha_text(text) != tsha:
            raise KeyMalformed("text and text_sha256 disagree")
        return SpanKey(
            line=line, doc_id=doc_id, char_start=cs, char_end=ce, text=text, text_sha256=tsha
        )
    raise KeyMalformed('key is not "chunk" or "span"')


def _encodable(s: str) -> bool:
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _sha_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def read_keys(path: Path) -> tuple[list[Key], list[str], str]:
    """``(keys, errors, file sha256)``. errors name the 1-based line and the field, never a value."""
    raw = Path(path).read_bytes()
    try:
        body = raw.decode("utf-8")
    except UnicodeDecodeError:
        return [], ["the keys file is not UTF-8"], _sha_bytes(raw)
    keys: list[Key] = []
    errors: list[str] = []
    for i, ln in enumerate(jsonl_lines(body), start=1):
        if not ln.strip():
            continue
        try:
            obj = json.loads(ln)
        except json.JSONDecodeError:
            errors.append(f"line {i}: not JSON")
            continue
        try:
            keys.append(parse_key(obj, i))
        except KeyMalformed as exc:
            errors.append(f"line {i}: {exc}")
    return keys, errors, _sha_bytes(raw)


def _subset(a: ChunkKey, b: ChunkKey) -> bool:
    """Every field ``a`` records, ``b`` records equally (same chunk id)."""
    if a.chunk_id != b.chunk_id:
        return False
    if a.doc_id is not None and a.doc_id != b.doc_id:
        return False
    return a.char_start is None or (a.char_start, a.char_end) == (b.char_start, b.char_end)


def dedupe_keys(keys: Sequence[Key]) -> tuple[list[Key], dict[str, int]]:
    """Drop exact duplicates; merge a chunk key that is a subset of another key of the same chunk id into it. A conflict
    (one chunk id recorded with two documents or spans) keeps both keys: each is classified on its own."""
    seen: set[tuple[Any, ...]] = set()
    exact = 0
    uniq: list[Key] = []
    for k in keys:
        sig = (type(k).__name__, *k.fields())
        if sig in seen:
            exact += 1
            continue
        seen.add(sig)
        uniq.append(k)
    by_chunk: dict[str, list[ChunkKey]] = {}
    for k in uniq:
        if isinstance(k, ChunkKey):
            by_chunk.setdefault(k.chunk_id, []).append(k)
    drop: set[int] = set()
    for group in by_chunk.values():
        if len(group) < 2:
            continue
        ranked = sorted(group, key=lambda k: (-sum(f is not None for f in k.fields()), k.line))
        kept: list[ChunkKey] = []
        for k in ranked:
            if any(_subset(k, o) for o in kept):
                drop.add(id(k))
            else:
                kept.append(k)
    out = [k for k in uniq if id(k) not in drop]
    return out, {"exact_duplicates_dropped": exact, "subset_chunk_keys_merged": len(drop)}


# -------------------------------------------------------------------------------------------- keys extractor (verb)


def _resolve(obj: Any, path: str) -> tuple[list[Any], bool]:
    """Values at a dotted ``path`` (``a.b[].c``; ``[]`` expands a list). Returns ``(values, expands)``; raises KeyError
    (path absent) or TypeError (not a list / not an object) naming the path only."""
    vals = [obj]
    expands = False
    for part in path.split("."):
        is_list = part.endswith("[]")
        name = part[:-2] if is_list else part
        nxt: list[Any] = []
        for v in vals:
            if name:
                if not isinstance(v, dict):
                    raise TypeError(f"{path}: {name!r} is read from a value that is not an object")
                if name not in v:
                    raise KeyError(path)
                w = v[name]
            else:
                w = v
            if is_list:
                if not isinstance(w, list):
                    raise TypeError(f"{path}: {name or '<record>'!r} is not a list")
                nxt.extend(w)
                expands = True
            else:
                nxt.append(w)
        vals = nxt
    return vals, expands


def extract_keys(
    records: Iterable[tuple[int, Any]], kind: str, paths: Mapping[str, str]
) -> tuple[list[Key], list[str]]:
    """Keys from ``(line, record)`` pairs by dotted paths (``paths``: key field -> path). A path without ``[]`` is a
    scalar broadcast over the record's items; every ``[]`` path of one record must yield the same count. ``text`` is
    hashed to ``text_sha256``. Errors name the record line and the path, never a value."""
    keys: list[Key] = []
    errors: list[str] = []
    for line, rec in records:
        resolved: dict[str, list[Any]] = {}
        lens: set[int] = set()
        try:
            for fname, p in paths.items():
                vals, expands = _resolve(rec, p)
                if not expands and len(vals) != 1:
                    raise TypeError(f"{p}: not one value")
                resolved[fname] = vals
                if expands:
                    lens.add(len(vals))
        except KeyError as exc:
            errors.append(f"record line {line}: path {exc.args[0]} absent")
            continue
        except TypeError as exc:
            errors.append(f"record line {line}: {exc}")
            continue
        if len(lens) > 1:
            errors.append(f"record line {line}: the [] paths yield different counts {sorted(lens)}")
            continue
        n = lens.pop() if lens else 1
        for i in range(n):
            obj: dict[str, Any] = {"key": kind}
            for fname, vals in resolved.items():
                v = vals[0] if len(vals) == 1 else vals[i]  # a scalar path broadcasts
                if fname == "text":
                    if not isinstance(v, str):
                        errors.append(f"record line {line}: path {paths[fname]} is not a string")
                        break
                    if not _encodable(v):
                        errors.append(
                            f"record line {line}: path {paths[fname]} is not valid Unicode (a lone surrogate)"
                        )
                        break
                    obj["text_sha256"] = _sha_text(v)
                else:
                    obj[fname] = v
            else:
                try:
                    keys.append(parse_key(obj, line))
                except KeyMalformed as exc:
                    errors.append(f"record line {line} item {i}: {exc}")
    return keys, errors


# ------------------------------------------------------------------------------------------------------ store view


@dataclass(frozen=True)
class DocRow:
    doc_id: str
    sha256: str
    canon_sha256: str | None


@dataclass(frozen=True)
class ChunkRow:
    chunk_id: str
    doc_id: str
    char_start: int
    char_end: int


@dataclass(frozen=True)
class CanonRead:
    """One document's canon file: its text and the sha256 of its bytes, or why it could not be read."""

    text: str | None = field(default=None, repr=False)
    file_sha256: str | None = None
    error: str | None = None


@dataclass
class StoreView:
    """What ``check`` reads from the store (the seam the unit tests fill by hand)."""

    database: str
    server_time: str
    docs: dict[str, DocRow] = field(default_factory=dict)
    chunks: dict[str, ChunkRow] = field(default_factory=dict)
    doc_chunks: dict[str, list[ChunkRow]] = field(default_factory=dict)
    canon: dict[str, CanonRead] = field(default_factory=dict)


@dataclass(frozen=True)
class FrameDoc:
    doc_id: str
    sha256: str
    canon_sha256: str | None
    n_chunks: int
    chunk_digest: str
    last_chunk_job: str | None


@dataclass
class Frame:
    database: str
    server_time: str
    keys_sha256: str
    docs: dict[str, FrameDoc | None]
    file_sha256: str = ""


def chunk_digest(rows: Iterable[ChunkRow]) -> str:
    """sha256 over the sorted ``chunk_id<TAB>char_start<TAB>char_end<LF>`` lines of a document's live chunks."""
    lines = sorted(f"{r.chunk_id}\t{r.char_start}\t{r.char_end}\n" for r in rows)
    return _sha_text("".join(lines))


def parse_frame(raw: bytes) -> Frame:
    """A frame file -> :class:`Frame`, or :class:`PackStaleRefused` (malformed frame = NO-READING)."""
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise PackStaleRefused("the frame is not UTF-8 JSON") from None
    if (
        not isinstance(obj, dict)
        or obj.get("tool") != TOOL
        or obj.get("frame_version") != FRAME_VERSION
    ):
        raise PackStaleRefused(f"the frame is not a {TOOL} frame of version {FRAME_VERSION}")
    docs_obj = obj.get("docs")
    if not isinstance(docs_obj, dict):
        raise PackStaleRefused("the frame has no docs object")
    docs: dict[str, FrameDoc | None] = {}
    try:
        for did, d in docs_obj.items():
            did = str(uuid.UUID(did))
            if d is None:
                docs[did] = None
                continue
            docs[did] = FrameDoc(
                doc_id=did,
                sha256=str(d["sha256"]),
                canon_sha256=None if d["canon_sha256"] is None else str(d["canon_sha256"]),
                n_chunks=int(d["n_chunks"]),
                chunk_digest=str(d["chunk_digest"]),
                last_chunk_job=None if d["last_chunk_job"] is None else str(d["last_chunk_job"]),
            )
        return Frame(
            database=str(obj["database"]),
            server_time=str(obj["server_time"]),
            keys_sha256=str(obj["keys_sha256"]),
            docs=docs,
            file_sha256=_sha_bytes(raw),
        )
    except (KeyError, TypeError, ValueError):
        raise PackStaleRefused("the frame's docs or header fields are malformed") from None


# -------------------------------------------------------------------------------------------- classifier (pure)


def classify_chunk(key: ChunkKey, live: ChunkRow | None, docs: Mapping[str, DocRow]) -> str:
    if live is not None:
        if key.doc_id is not None and live.doc_id != key.doc_id:
            return CHUNK_MOVED
        if key.char_start is not None and (live.char_start, live.char_end) != (
            key.char_start,
            key.char_end,
        ):
            return CHUNK_MOVED
        return CHUNK_SAME
    if key.doc_id is None:
        return CHUNK_GONE_DOC_UNRECORDED
    return CHUNK_GONE_DOC_PRESENT if key.doc_id in docs else CHUNK_GONE_DOC_ABSENT


def classify_span(
    key: SpanKey, doc: DocRow | None, canon: CanonRead | None, frame_doc: FrameDoc | None
) -> str:
    """A span key's class. ``canon`` must be a successful read when ``doc`` is present (an unreadable canon file is a
    NO-READING decided by the caller)."""
    if doc is None:
        return SPAN_DOC_ABSENT
    if canon is None or canon.text is None:
        raise ValueError("classify_span needs the document's canon text")
    if key.char_end > len(canon.text):
        return SPAN_OUT_OF_RANGE
    piece = canon.text[key.char_start : key.char_end]
    if key.text is not None:
        return SPAN_EQUAL if piece == key.text else SPAN_DIFFERS
    if key.text_sha256 is not None:
        return SPAN_EQUAL if _sha_text(piece) == key.text_sha256 else SPAN_DIFFERS
    if (
        frame_doc is not None
        and frame_doc.canon_sha256 is not None
        and frame_doc.canon_sha256 == doc.canon_sha256
        and canon.file_sha256 == doc.canon_sha256
    ):
        return SPAN_EQUAL  # the canonical text is the one the pack was stamped on, so is its slice
    return SPAN_UNVERIFIABLE


def frame_classes(fd: FrameDoc, live: DocRow | None, live_chunks: Sequence[ChunkRow]) -> list[str]:
    if live is None:
        return [FRAME_DOC_ABSENT]
    out: list[str] = []
    if fd.canon_sha256 != live.canon_sha256:
        out.append(FRAME_CANON_DIFFERS)
    if fd.chunk_digest != chunk_digest(live_chunks):
        out.append(FRAME_DIGEST_DIFFERS)
    return out


@dataclass
class CheckResult:
    verdict: str
    rc: int
    reasons: list[str]
    database: str
    server_time: str
    n_keys: int
    chunk_counts: dict[str, int]
    span_counts: dict[str, int]
    frame_counts: dict[str, int]
    frame_docs: int
    canon_file_differs: int
    classified: list[dict[str, Any]]
    stale_documents: dict[str, list[str]]
    rekey_rows: list[dict[str, Any]] | None
    rekey_counts: dict[str, int] | None
    frame_info: dict[str, Any] | None = None
    dedupe: dict[str, int] = field(default_factory=dict)
    keys_sha256: str = ""

    def report(self) -> dict[str, Any]:
        return {
            "tool": TOOL,
            "report_version": REPORT_VERSION,
            "verb": "check",
            "verdict": self.verdict,
            "rc": self.rc,
            "verdict_line": verdict_line(self),
            "reasons": self.reasons,
            "database": self.database,
            "server_time": self.server_time,
            "keys_sha256": self.keys_sha256,
            "n_keys": self.n_keys,
            "dedupe": self.dedupe,
            "chunk": self.chunk_counts,
            "span": self.span_counts,
            "frame": self.frame_info,
            "frame_docs": {"docs": self.frame_docs, **self.frame_counts},
            CANON_FILE_DIFFERS: self.canon_file_differs,
            "stale_documents": self.stale_documents,
            "rekey": None
            if self.rekey_counts is None
            else {"rows": len(self.rekey_rows or []), **self.rekey_counts},
        }


def _no_reading(
    view: StoreView,
    n_keys: int,
    reasons: list[str],
    stale_documents: dict[str, list[str]] | None = None,
) -> CheckResult:
    return CheckResult(
        verdict=NO_READING,
        rc=RC[NO_READING],
        reasons=reasons,
        database=view.database,
        server_time=view.server_time,
        n_keys=n_keys,
        chunk_counts=dict.fromkeys(CHUNK_CLASSES, 0),
        span_counts=dict.fromkeys(SPAN_CLASSES, 0),
        frame_counts=dict.fromkeys(FRAME_CLASSES, 0),
        frame_docs=0,
        canon_file_differs=0,
        classified=[],
        stale_documents=dict(stale_documents or {}),
        rekey_rows=None,
        rekey_counts=None,
    )


def evaluate(
    keys: Sequence[Key],
    view: StoreView,
    frame: Frame | None = None,
    *,
    emit_rekey: bool = False,
    keys_sha256: str = "",
) -> CheckResult:
    """The whole verdict rule over a store view (pure). See the module docstring for the classes and the precedence.
    ``keys_sha256`` is the keys file's sha256: a frame stamped for another keys file (or with none given) certifies no
    span key (RV-CODE-OI1155 m2)."""
    if emit_rekey and frame is None:
        raise PackStaleRefused(
            "--emit-rekey needs --frame (a re-key is exact only against a stamped canon_sha256)"
        )
    if not keys:
        return _no_reading(view, 0, ["zero keys"])
    span_docs = sorted({k.doc_id for k in keys if isinstance(k, SpanKey) and k.doc_id in view.docs})
    unreadable = [
        d for d in span_docs if view.canon.get(d) is None or view.canon[d].error is not None
    ]
    if unreadable:
        return _no_reading(
            view,
            len(keys),
            [f"unreadable canon file for {len(unreadable)} span-key document(s)"],
            stale_documents={d: ["canon_unreadable"] for d in unreadable},
        )
    frame_owned = frame is not None and bool(keys_sha256) and frame.keys_sha256 == keys_sha256
    chunk_counts: Counter[str] = Counter(dict.fromkeys(CHUNK_CLASSES, 0))
    span_counts: Counter[str] = Counter(dict.fromkeys(SPAN_CLASSES, 0))
    stale: dict[str, set[str]] = {}
    classified: list[dict[str, Any]] = []
    chunk_cls: list[tuple[ChunkKey, str]] = []
    for k in keys:
        if isinstance(k, ChunkKey):
            c = classify_chunk(k, view.chunks.get(k.chunk_id), view.docs)
            chunk_counts[c] += 1
            chunk_cls.append((k, c))
            if c != CHUNK_SAME and k.doc_id is not None:
                stale.setdefault(k.doc_id, set()).add(f"chunk:{c}")
        else:
            fd = frame.docs.get(k.doc_id) if frame is not None and frame_owned else None
            c = classify_span(k, view.docs.get(k.doc_id), view.canon.get(k.doc_id), fd)
            span_counts[c] += 1
            if c != SPAN_EQUAL:
                stale.setdefault(k.doc_id, set()).add(f"span:{c}")
        classified.append({"line": k.line, **k.record(), "class": c})
    integrity = 0
    for d in span_docs:
        if view.canon[d].file_sha256 != view.docs[d].canon_sha256:
            integrity += 1
            stale.setdefault(d, set()).add(CANON_FILE_DIFFERS)
    frame_counts: Counter[str] = Counter(dict.fromkeys(FRAME_CLASSES, 0))
    frame_docs = 0
    frame_info: dict[str, Any] | None = None
    if frame is not None:
        key_docs = {k.doc_id for k in keys if k.doc_id is not None}
        frame_info = {
            "file_sha256": frame.file_sha256,
            "database": frame.database,
            "server_time": frame.server_time,
            "keys_sha256_match": frame_owned,
            "docs_of_keys_not_in_frame": len(key_docs - set(frame.docs)),
        }
        for did, fd in sorted(frame.docs.items()):
            if fd is None:
                continue  # absent when stamped: its keys carry it
            frame_docs += 1
            for c in frame_classes(fd, view.docs.get(did), view.doc_chunks.get(did, [])):
                frame_counts[c] += 1
                stale.setdefault(did, set()).add(f"frame:{c}")
    rekey_rows: list[dict[str, Any]] | None = None
    rekey_counts: dict[str, int] | None = None
    if emit_rekey and frame is not None:
        rekey_rows, rekey_counts = _rekey(chunk_cls, view, frame, owned=frame_owned)
    stale_evidence = (
        sum(n for c, n in chunk_counts.items() if c != CHUNK_SAME)
        + sum(span_counts[c] for c in (SPAN_DIFFERS, SPAN_OUT_OF_RANGE, SPAN_DOC_ABSENT))
        + sum(frame_counts.values())
    )
    n_unverifiable = span_counts[SPAN_UNVERIFIABLE]
    reasons: list[str] = []
    if integrity:
        verdict = NO_READING
        reasons.append(
            f"canon integrity mismatch for {integrity} span-key document(s): the canon text's sha256 is not"
            " documents.canon_sha256 (a store finding to file)"
        )
    elif stale_evidence:
        verdict = PACK_STALE
    elif n_unverifiable:
        verdict = NO_READING
        reasons.append(
            f"{n_unverifiable} unverifiable key(s) and no stale class: a pack is FRESH only when every key was"
            " verified (stamp a frame, add text_sha256, or exclude them by record)"
        )
        if frame is not None and not frame_owned:
            reasons.append(
                "the frame was stamped for another keys file (keys_sha256 differs): it certifies no span key"
            )
    else:
        verdict = PACK_FRESH
    return CheckResult(
        verdict=verdict,
        rc=RC[verdict],
        reasons=reasons,
        database=view.database,
        server_time=view.server_time,
        n_keys=len(keys),
        chunk_counts=dict(chunk_counts),
        span_counts=dict(span_counts),
        frame_counts=dict(frame_counts),
        frame_docs=frame_docs,
        canon_file_differs=integrity,
        classified=classified,
        stale_documents={d: sorted(v) for d, v in sorted(stale.items())},
        rekey_rows=rekey_rows,
        rekey_counts=rekey_counts,
        frame_info=frame_info,
        keys_sha256=keys_sha256,
    )


def _rekey(
    chunk_cls: Sequence[tuple[ChunkKey, str]], view: StoreView, frame: Frame, *, owned: bool
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """A re-key row asserts "the canon is the one this pack was built on", so a frame stamped for another keys file
    re-keys nothing (``frame_not_owned``; RV-CODE-OI1155 m2, the same class as the span keys)."""
    rows: list[dict[str, Any]] = []
    counts: Counter[str] = Counter(dict.fromkeys(REKEY_OUTCOMES, 0))
    for k, c in chunk_cls:
        if c == CHUNK_SAME:
            continue
        if not owned:
            counts["frame_not_owned"] += 1
            continue
        if k.doc_id is None or k.char_start is None:
            counts["no_span_recorded"] += 1
            continue
        doc = view.docs.get(k.doc_id)
        if doc is None:
            counts["document_absent"] += 1
            continue
        fd = frame.docs.get(k.doc_id)
        if fd is None or fd.canon_sha256 is None or fd.canon_sha256 != doc.canon_sha256:
            counts["canon_not_equal_to_frame"] += 1
            continue
        hits = [
            r
            for r in view.doc_chunks.get(k.doc_id, [])
            if (r.char_start, r.char_end) == (k.char_start, k.char_end)
        ]
        if len(hits) == 1:
            counts["rekeyed"] += 1
            rows.append(
                {
                    "old_chunk_id": k.chunk_id,
                    "live_chunk_id": hits[0].chunk_id,
                    "doc_id": k.doc_id,
                    "char_start": k.char_start,
                    "char_end": k.char_end,
                }
            )
        elif not hits:
            counts["span_not_live"] += 1
        else:
            counts["span_ambiguous"] += 1
    return rows, dict(counts)


def _kv(counts: Mapping[str, int], order: Sequence[str]) -> str:
    return " ".join(f"{c}={counts.get(c, 0)}" for c in order)


def fired_classes(r: CheckResult) -> list[str]:
    """Every stale class with a count > 0, by name (``chunk:gone_doc_present=3``); the PACK-STALE line carries them."""
    out = [
        f"chunk:{c}={r.chunk_counts.get(c, 0)}"
        for c in CHUNK_CLASSES[1:]
        if r.chunk_counts.get(c, 0)
    ]
    out += [
        f"span:{c}={r.span_counts.get(c, 0)}"
        for c in (SPAN_DIFFERS, SPAN_OUT_OF_RANGE, SPAN_DOC_ABSENT)
        if r.span_counts.get(c, 0)
    ]
    out += [
        f"frame:{c}={r.frame_counts.get(c, 0)}" for c in FRAME_CLASSES if r.frame_counts.get(c, 0)
    ]
    return out


def _frame_part(r: CheckResult) -> str:
    """The frame's ownership facts on the line (RV-CODE-OI1155 m2): does it belong to this keys file, which database
    stamped it, then its classes."""
    if r.frame_info is None:
        return "frame[none]"
    keys = "match" if r.frame_info.get("keys_sha256_match") else "differ"
    return (
        f"frame[keys={keys} db={r.frame_info.get('database')} docs={r.frame_docs} "
        + _kv(r.frame_counts, FRAME_CLASSES)
        + "]"
    )


def verdict_line(r: CheckResult) -> str:
    """THE line a reading quotes (EVAL.35): verdict, rc, database, the classes that fired and every count. Ids and
    counts only."""
    n_chunk = sum(r.chunk_counts.values())
    n_span = sum(r.span_counts.values())
    fired = fired_classes(r)
    parts = [
        f"{r.verdict} rc={r.rc} db={r.database} keys={r.n_keys} (chunk {n_chunk}, span {n_span})",
        f"fired={','.join(fired) if fired else 'none'}",
        f"chunk[{_kv(r.chunk_counts, CHUNK_CLASSES)}]",
        f"span[{_kv(r.span_counts, SPAN_CLASSES)}]",
        _frame_part(r),
        f"{CANON_FILE_DIFFERS}={r.canon_file_differs}",
        f"stale_docs={len(r.stale_documents)}",
    ]
    if r.rekey_counts is not None:
        parts.append(f"rekey={r.rekey_counts.get('rekeyed', 0)}")
    if r.reasons and r.verdict == NO_READING:
        parts.append("reason=" + "; ".join(r.reasons))
    return " | ".join(parts)


def unverifiable_line(r: CheckResult) -> str | None:
    n = r.span_counts.get(SPAN_UNVERIFIABLE, 0)
    if not n:
        return None
    return (
        f"UNVERIFIABLE {n} of {r.n_keys} keys (no text, no text_sha256, no matching frame): never read as fresh; "
        "stamp a frame, add text_sha256, or exclude them by a recorded rule"
    )


# ------------------------------------------------------------------------------------------------------ store reads


def _batches(xs: Sequence[str], n: int = BATCH) -> Iterator[list[str]]:
    for i in range(0, len(xs), n):
        yield list(xs[i : i + n])


def _q(conn: Any, sql: str, params: Mapping[str, Any]) -> list[Any]:
    from sqlalchemy import text

    return list(conn.execute(text(sql), dict(params)).all())


def read_docs(conn: Any, doc_ids: Iterable[str]) -> dict[str, DocRow]:
    out: dict[str, DocRow] = {}
    for b in _batches(sorted(set(doc_ids))):
        for r in _q(
            conn,
            "SELECT doc_id, sha256, canon_sha256 FROM km.documents WHERE doc_id = ANY(CAST(:ids AS uuid[]))",
            {"ids": b},
        ):
            out[str(r.doc_id)] = DocRow(str(r.doc_id), str(r.sha256), r.canon_sha256)
    return out


def read_chunks_by_id(conn: Any, chunk_ids: Iterable[str]) -> dict[str, ChunkRow]:
    out: dict[str, ChunkRow] = {}
    for b in _batches(sorted(set(chunk_ids))):
        for r in _q(
            conn,
            "SELECT chunk_id, doc_id, char_start, char_end FROM km.chunks"
            " WHERE chunk_id = ANY(CAST(:ids AS uuid[]))",
            {"ids": b},
        ):
            out[str(r.chunk_id)] = ChunkRow(
                str(r.chunk_id), str(r.doc_id), r.char_start, r.char_end
            )
    return out


def read_doc_chunks(conn: Any, doc_ids: Iterable[str]) -> dict[str, list[ChunkRow]]:
    out: dict[str, list[ChunkRow]] = {}
    for b in _batches(sorted(set(doc_ids)), 100):
        for r in _q(
            conn,
            "SELECT chunk_id, doc_id, char_start, char_end FROM km.chunks WHERE doc_id = ANY(CAST(:ids AS uuid[]))",
            {"ids": b},
        ):
            out.setdefault(str(r.doc_id), []).append(
                ChunkRow(str(r.chunk_id), str(r.doc_id), r.char_start, r.char_end)
            )
    return out


def read_chunk_jobs(
    conn: Any, doc_ids: Iterable[str], since: datetime | None = None
) -> dict[str, dict[str, Any]]:
    """Per document: done chunk jobs, those with a finished_at, those finished after ``since`` and the last finish
    (the jobs_doc_idx (doc_id, job_id) index; no whole-table scan)."""
    out: dict[str, dict[str, Any]] = {}
    for b in _batches(sorted(set(doc_ids))):
        for r in _q(
            conn,
            "SELECT doc_id, count(*) AS n, count(finished_at) AS n_timed,"
            " count(*) FILTER (WHERE finished_at > CAST(:since AS timestamptz)) AS n_after,"
            " max(finished_at) AS last FROM km.jobs"
            " WHERE doc_id = ANY(CAST(:ids AS uuid[])) AND stage = 'chunk' AND status = 'done' GROUP BY doc_id",
            {"ids": b, "since": since},
        ):
            out[str(r.doc_id)] = {
                "n": int(r.n),
                "n_timed": int(r.n_timed),
                "n_after": int(r.n_after),
                "last": None if r.last is None else r.last.isoformat(),
            }
    return out


def read_canon(derived_dir: Path, raw_sha256: str) -> CanonRead:
    """The canon text through spanmap.read_canon_text (ING.03) and the sha256 of its UTF-8 bytes (= the file's bytes)."""
    from km.common.spanmap import read_canon_text

    try:
        text = read_canon_text(derived_dir, raw_sha256)
    except FileNotFoundError:
        return CanonRead(error="absent")
    except UnicodeDecodeError:
        return CanonRead(error="not UTF-8")
    except OSError as exc:
        return CanonRead(error=type(exc).__name__)
    return CanonRead(text=text, file_sha256=_sha_text(text))


def _server(conn: Any) -> tuple[str, str]:
    """The first read of every store verb: refuses a personal store (both guards), then the database and its time."""
    _refuse_personal_store(conn)
    r = _q(conn, "SELECT current_database() AS db, now() AS server_now", {})[0]
    if _personal(str(r.db)):
        raise PackStaleRefused(f"{str(r.db)!r} is a personal database: this tool never reads one")
    return str(r.db), r.server_now.isoformat()


def build_view(
    conn: Any, keys: Sequence[Key], frame: Frame | None, derived_dir: Path, *, emit_rekey: bool
) -> StoreView:
    db, now = _server(conn)
    view = StoreView(database=db, server_time=now)
    key_docs = {k.doc_id for k in keys if k.doc_id is not None}
    frame_docs = {d for d, fd in (frame.docs.items() if frame else []) if fd is not None}
    view.docs = read_docs(conn, key_docs | frame_docs)
    view.chunks = read_chunks_by_id(conn, [k.chunk_id for k in keys if isinstance(k, ChunkKey)])
    need_chunks = {d for d in frame_docs if d in view.docs}
    if emit_rekey:  # the documents of every non-same chunk key a re-key may resolve
        need_chunks |= {
            k.doc_id
            for k in keys
            if isinstance(k, ChunkKey)
            and k.doc_id in view.docs
            and classify_chunk(k, view.chunks.get(k.chunk_id), view.docs) != CHUNK_SAME
        }
    view.doc_chunks = read_doc_chunks(conn, need_chunks)
    for d in sorted({k.doc_id for k in keys if isinstance(k, SpanKey)}):
        doc = view.docs.get(d)
        if doc is not None:
            view.canon[d] = read_canon(derived_dir, doc.sha256)
    return view


def check_pack(
    conn: Any,
    keys: Sequence[Key],
    *,
    frame: Frame | None,
    derived_dir: Path,
    emit_rekey: bool = False,
    keys_sha256: str = "",
    dedupe: Mapping[str, int] | None = None,
) -> CheckResult:
    if emit_rekey and frame is None:
        raise PackStaleRefused(
            "--emit-rekey needs --frame (a re-key is exact only against a stamped canon_sha256)"
        )
    view = build_view(conn, keys, frame, derived_dir, emit_rekey=emit_rekey)
    res = evaluate(keys, view, frame, emit_rekey=emit_rekey, keys_sha256=keys_sha256)
    res.dedupe = dict(dedupe or {})
    return res


def stamp_pack(
    conn: Any, keys: Sequence[Key], *, keys_sha256: str, derived_dir: Path
) -> dict[str, Any]:
    """The frame of a pack: per document of its keys (a chunk key without doc_id takes its live chunk's document).
    It refuses (no frame) when a span-key document's canon file is unreadable or its sha256 is not canon_sha256: a
    frame stamped over a torn canon could later certify a span key (RV-CODE-OI1155 m2)."""
    db, now = _server(conn)
    live = read_chunks_by_id(
        conn, [k.chunk_id for k in keys if isinstance(k, ChunkKey) and k.doc_id is None]
    )
    doc_ids = {k.doc_id for k in keys if k.doc_id is not None} | {r.doc_id for r in live.values()}
    unplaced = sum(
        1 for k in keys if isinstance(k, ChunkKey) and k.doc_id is None and k.chunk_id not in live
    )
    docs = read_docs(conn, doc_ids)
    span_docs = sorted({k.doc_id for k in keys if isinstance(k, SpanKey) and k.doc_id in docs})
    unreadable = torn = 0
    for d in span_docs:
        canon = read_canon(derived_dir, docs[d].sha256)
        if canon.error is not None:
            unreadable += 1
        elif canon.file_sha256 != docs[d].canon_sha256:
            torn += 1
    if unreadable or torn:
        raise PackStaleRefused(
            f"no frame written: {unreadable} span-key document(s) with an unreadable canon file, {torn} with a canon"
            " integrity mismatch (the canon text's sha256 is not documents.canon_sha256)"
        )
    chunks = read_doc_chunks(conn, list(docs))
    jobs = read_chunk_jobs(conn, list(docs))
    out_docs: dict[str, Any] = {}
    for d in sorted(doc_ids):
        row = docs.get(d)
        if row is None:
            out_docs[d] = None
            continue
        out_docs[d] = {
            "sha256": row.sha256,
            "canon_sha256": row.canon_sha256,
            "n_chunks": len(chunks.get(d, [])),
            "chunk_digest": chunk_digest(chunks.get(d, [])),
            "last_chunk_job": jobs.get(d, {}).get("last"),
        }
    return {
        "tool": TOOL,
        "frame_version": FRAME_VERSION,
        "database": db,
        "server_time": now,
        "keys_sha256": keys_sha256,
        "n_keys": len(keys),
        "keys_without_document": unplaced,
        "canon_checked_docs": len(span_docs),
        "docs": out_docs,
    }


def parse_since(ts: str) -> datetime:
    """An ISO-8601 instant WITH a zone (``Z`` or an offset); a naive time refuses (it would be read in the server's
    zone, silently)."""
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError:
        raise PackStaleRefused("--since is not an ISO-8601 time") from None
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise PackStaleRefused("--since has no zone (give Z or an offset)")
    return dt


def rechunked_since(conn: Any, since: datetime) -> dict[str, Any]:
    """Documents with a done chunk job finished after ``since``; documents with chunks and no readable done chunk job
    are ``unreadable`` (never ``unchanged``)."""
    db, now = _server(conn)
    flags = {
        str(r.doc_id): bool(r.has_chunks)
        for r in _q(
            conn,
            "SELECT d.doc_id, EXISTS (SELECT 1 FROM km.chunks c WHERE c.doc_id = d.doc_id) AS has_chunks"
            " FROM km.documents d",
            {},
        )
    }
    jobs = read_chunk_jobs(conn, list(flags), since)
    rechunked: list[dict[str, Any]] = []
    unreadable: list[str] = []
    unchanged = no_chunks = 0
    for d in sorted(flags):
        j = jobs.get(d)
        if j is not None and j["n_after"] > 0:
            rechunked.append(
                {"doc_id": d, "chunk_jobs_after": j["n_after"], "last_chunk_job": j["last"]}
            )
        elif flags[d] and (j is None or j["n_timed"] == 0):
            unreadable.append(d)
        elif flags[d]:
            unchanged += 1
        else:
            no_chunks += 1
    return {
        "tool": TOOL,
        "report_version": REPORT_VERSION,
        "verb": "rechunked",
        "database": db,
        "server_time": now,
        "since": since.isoformat(),
        "counts": {
            "documents": len(flags),
            "with_chunks": sum(flags.values()),
            "rechunked": len(rechunked),
            "unreadable": len(unreadable),
            "unchanged": unchanged,
            "no_chunks_no_rechunk": no_chunks,
        },
        "rechunked": rechunked,
        "unreadable": unreadable,
    }


# -------------------------------------------------------------------------------------------------- the connection


def _personal(db: str) -> bool:
    """The NAME guard (the second one): km_personal or a personal twin suffix (config.PERSONAL_TWIN_SUFFIXES)."""
    from km.common.config import PERSONAL_TWIN_SUFFIXES

    return db == "km_personal" or db.endswith(PERSONAL_TWIN_SUFFIXES)


def _refuse_personal_store(conn: Any) -> None:
    """The SCHEMA guard (RV-CODE-OI1155 m1): km.pus.guard.is_personal_db reads the overlay marker, so a renamed or
    restored personal copy refuses too (a name check alone misses it)."""
    from km.pus.guard import PERSONAL_MARKER, is_personal_db

    if is_personal_db(conn):
        raise PackStaleRefused(
            f"a personal store ({PERSONAL_MARKER} exists): this tool never reads one"
        )


@contextmanager
def open_readonly(expect_db: str, timeout_s: int = DEFAULT_TIMEOUT_S) -> Iterator[Any]:
    """One connection inside ONE server-side ``BEGIN READ ONLY`` transaction (MIG.12: in the SQL itself, never options),
    with ``SET LOCAL statement_timeout``; the first query asserts ``transaction_read_only = on`` and the database.
    The DSN is read from the process environment only (``driver_dsn``, OI-570) and never printed."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import NullPool

    from km.common.config import DsnRefused, driver_dsn

    if _personal(expect_db):
        raise PackStaleRefused(
            f"--expect-db {expect_db!r} is a personal database: this tool never reads one"
        )
    if int(timeout_s) <= 0:
        raise PackStaleRefused(TIMEOUT_REFUSAL)
    try:
        dsn = driver_dsn(allow_production=True)
    except DsnRefused as exc:
        raise PackStaleRefused(str(exc)) from None
    url = dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.connect() as raw:
            conn = raw.execution_options(isolation_level="AUTOCOMMIT")
            conn.exec_driver_sql("BEGIN READ ONLY")
            ok = False
            try:
                conn.exec_driver_sql(f"SET LOCAL statement_timeout = {int(timeout_s) * 1000}")
                row = conn.execute(
                    text(
                        "SELECT current_database() AS db, current_setting('transaction_read_only') AS ro"
                    )
                ).one()
                if row.ro != "on":
                    raise PackStaleRefused(f"the transaction is not read-only ({row.ro!r})")
                if row.db != expect_db:
                    raise PackStaleRefused(
                        f"current_database() {row.db!r} != --expect-db {expect_db!r}"
                    )
                if _personal(str(row.db)):
                    raise PackStaleRefused(
                        f"{row.db!r} is a personal database: this tool never reads one"
                    )
                _refuse_personal_store(conn)
                yield conn
                ok = True
            finally:
                if ok:
                    conn.exec_driver_sql("ROLLBACK")
                else:
                    with suppress(Exception):
                        conn.exec_driver_sql("ROLLBACK")
    finally:
        engine.dispose()


Connect = Callable[[str, int], AbstractContextManager[Any]]


# ---------------------------------------------------------------------------------------------------------- the CLI


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pack_stale.py", description=__doc__.split("\n\n")[0] if __doc__ else None
    )
    sub = p.add_subparsers(dest="verb", required=True)

    k = sub.add_parser("keys", help="write a keys file from a flat or nested JSONL by dotted paths")
    k.add_argument("--in", dest="inputs", action="append", required=True, type=Path)
    k.add_argument("--out", required=True, type=Path)
    k.add_argument("--kind", required=True, choices=("chunk", "span"))
    k.add_argument("--chunk-id")
    k.add_argument("--doc-id")
    k.add_argument("--char-start")
    k.add_argument("--char-end")
    g = k.add_mutually_exclusive_group()
    g.add_argument(
        "--text", help="path to the span text; HASHED into text_sha256 (the text is never written)"
    )
    g.add_argument("--text-sha256")

    for name in ("stamp", "check"):
        s = sub.add_parser(name)
        s.add_argument("--keys", required=True, type=Path)
        s.add_argument("--out", required=True, type=Path)
        s.add_argument("--expect-db", default="km")
        s.add_argument("--statement-timeout-s", type=int, default=DEFAULT_TIMEOUT_S)
        s.add_argument("--derived-dir", type=Path, help="default: km.toml [paths].derived")
        if name == "check":
            s.add_argument("--frame", type=Path)
            s.add_argument("--emit-rekey", action="store_true")

    r = sub.add_parser("rechunked")
    r.add_argument("--since", required=True)
    r.add_argument(
        "--out", type=Path, help="optional JSON with the document ids (stdout carries counts only)"
    )
    r.add_argument("--expect-db", default="km")
    r.add_argument("--statement-timeout-s", type=int, default=DEFAULT_TIMEOUT_S)
    return p


def _refuse(msg: str, out: Path | None = None) -> int:
    line = f"{NO_READING} rc={RC[NO_READING]} | reason={msg}"
    print(line)
    if out is not None and out.suffix != ".json":
        with suppress(OSError):
            out.mkdir(parents=True, exist_ok=True)
            (out / "check.json").write_text(
                json.dumps(
                    {
                        "tool": TOOL,
                        "verb": "check",
                        "verdict": NO_READING,
                        "rc": RC[NO_READING],
                        "verdict_line": line,
                        "reasons": [msg],
                    },
                    indent=1,
                )
                + "\n",
                encoding="utf-8",
            )
    return RC[NO_READING]


def _fresh_out_dir(out: Path) -> str | None:
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        return f"--out {out} exists and is not an empty directory (a check never overwrites)"
    return None


def _write_jsonl(path: Path, rows: Iterable[Mapping[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=True, sort_keys=True) + "\n")


def _cmd_keys(a: argparse.Namespace) -> int:
    paths = {
        f: p
        for f, p in (
            ("chunk_id", a.chunk_id),
            ("doc_id", a.doc_id),
            ("char_start", a.char_start),
            ("char_end", a.char_end),
            ("text", a.text),
            ("text_sha256", a.text_sha256),
        )
        if p
    }
    need = {"chunk": ("chunk_id",), "span": ("doc_id", "char_start", "char_end")}[a.kind]
    if any(f not in paths for f in need):
        return _refuse(
            f"--kind {a.kind} needs {', '.join('--' + f.replace('_', '-') for f in need)}"
        )
    if a.kind == "chunk" and ({"text", "text_sha256"} & set(paths)):
        return _refuse("--text / --text-sha256 belong to span keys")
    if a.out.exists():
        return _refuse(f"--out {a.out} exists (never overwritten)")
    keys: list[Key] = []
    errors: list[str] = []
    n_records = 0
    for f in a.inputs:
        try:
            body = f.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            return _refuse(f"input {f} unreadable or not UTF-8")
        records: list[tuple[int, Any]] = []
        for i, ln in enumerate(jsonl_lines(body), start=1):
            if not ln.strip():
                continue
            try:
                records.append((i, json.loads(ln)))
            except json.JSONDecodeError:
                return _refuse(f"input {f} line {i}: not JSON")
        n_records += len(records)
        got, errs = extract_keys(records, a.kind, paths)
        keys += got
        errors += [f"input {f}: {e}" for e in errs]
    if errors:
        return _refuse(f"{len(errors)} extraction error(s); first: {errors[0]}")
    keys, dd = dedupe_keys(keys)
    if not keys:
        return _refuse("zero keys extracted")
    a.out.parent.mkdir(parents=True, exist_ok=True)
    _write_jsonl(a.out, (k.record() for k in keys))
    print(
        f"KEYS {len(keys)} {a.kind} key(s) written from {n_records} record(s) of {len(a.inputs)} file(s)"
        f" | exact duplicates dropped {dd['exact_duplicates_dropped']}"
        f" | subset chunk keys merged {dd['subset_chunk_keys_merged']} | sha256 {_sha_bytes(a.out.read_bytes())}"
    )
    return 0


def _load_keys(path: Path) -> tuple[list[Key], dict[str, int], str] | str:
    try:
        keys, errors, sha = read_keys(path)
    except OSError:
        return f"keys file {path} unreadable"
    if errors:
        return f"{len(errors)} malformed key line(s); first: {errors[0]}"
    keys, dd = dedupe_keys(keys)
    if not keys:
        return "zero keys"
    return keys, dd, sha


def _derived(a: argparse.Namespace) -> Path:
    if a.derived_dir is not None:
        return Path(a.derived_dir)
    from km.common.config import load_config

    return Path(load_config().paths["derived"])


def _cmd_stamp(a: argparse.Namespace, connect: Connect) -> int:
    if a.out.exists():
        return _refuse(f"--out {a.out} exists (a frame is never overwritten)")
    loaded = _load_keys(a.keys)
    if isinstance(loaded, str):
        return _refuse(loaded)
    keys, _dd, sha = loaded
    try:
        with connect(a.expect_db, a.statement_timeout_s) as conn:
            frame = stamp_pack(conn, keys, keys_sha256=sha, derived_dir=_derived(a))
    except PackStaleRefused as exc:
        return _refuse(str(exc))
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(frame, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    absent = sum(1 for v in frame["docs"].values() if v is None)
    print(
        f"STAMP db={frame['database']} server_time={frame['server_time']} keys={len(keys)} docs={len(frame['docs'])}"
        f" absent={absent} keys_without_document={frame['keys_without_document']}"
        f" | frame sha256 {_sha_bytes(a.out.read_bytes())}"
    )
    return 0


def _cmd_check(a: argparse.Namespace, connect: Connect) -> int:
    bad = _fresh_out_dir(a.out)
    if bad:
        print(f"{NO_READING} rc={RC[NO_READING]} | reason={bad}")
        return RC[NO_READING]
    if a.emit_rekey and a.frame is None:
        return _refuse(
            "--emit-rekey needs --frame (a re-key is exact only against a stamped canon_sha256)",
            a.out,
        )
    loaded = _load_keys(a.keys)
    if isinstance(loaded, str):
        return _refuse(loaded, a.out)
    keys, dd, sha = loaded
    frame = None
    if a.frame is not None:
        try:
            frame = parse_frame(a.frame.read_bytes())
        except OSError:
            return _refuse(f"frame {a.frame} unreadable", a.out)
        except PackStaleRefused as exc:
            return _refuse(str(exc), a.out)
    derived = _derived(a)
    try:
        with connect(a.expect_db, a.statement_timeout_s) as conn:
            res = check_pack(
                conn,
                keys,
                frame=frame,
                derived_dir=derived,
                emit_rekey=a.emit_rekey,
                keys_sha256=sha,
                dedupe=dd,
            )
    except PackStaleRefused as exc:
        return _refuse(str(exc), a.out)
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "check.json").write_text(
        json.dumps(res.report(), indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    _write_jsonl(a.out / "keys-classified.jsonl", res.classified)
    if res.rekey_rows is not None:
        _write_jsonl(a.out / "rekey.jsonl", res.rekey_rows)
    print(verdict_line(res))
    extra = unverifiable_line(res)
    if extra:
        print(extra)
    return res.rc


def _cmd_rechunked(a: argparse.Namespace, connect: Connect) -> int:
    if a.out is not None and a.out.exists():
        return _refuse(f"--out {a.out} exists (never overwritten)")
    try:
        since = parse_since(a.since)
        with connect(a.expect_db, a.statement_timeout_s) as conn:
            rep = rechunked_since(conn, since)
    except PackStaleRefused as exc:
        return _refuse(str(exc))
    if a.out is not None:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(rep, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    c = rep["counts"]
    print(
        f"RECHUNKED since={rep['since']} db={rep['database']} server_time={rep['server_time']} "
        + " ".join(f"{k}={v}" for k, v in c.items())
    )
    return 0


def main(argv: Sequence[str] | None = None, *, connect: Connect | None = None) -> int:
    a = build_parser().parse_args(argv)
    conn_factory: Connect = connect or open_readonly
    if a.verb == "keys":
        return _cmd_keys(a)
    if a.statement_timeout_s <= 0:  # RV-CODE-OI1155 n2 (open_readonly refuses it too)
        if a.verb == "check" and _fresh_out_dir(a.out) is None:
            return _refuse(TIMEOUT_REFUSAL, a.out)
        return _refuse(TIMEOUT_REFUSAL)
    if a.verb == "stamp":
        return _cmd_stamp(a, conn_factory)
    if a.verb == "check":
        return _cmd_check(a, conn_factory)
    return _cmd_rechunked(a, conn_factory)


if __name__ == "__main__":
    sys.exit(main())
