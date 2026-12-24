"""OI-1226 R4 — the REPORT-ONLY collapsed-rows census (owner rulings R-147-122 (a) and R-147-123 (a)).

Run at each drain wake and at the end of every ingest (``km ingest collapsed-rows-census``; ``km ingest
session-close`` prints it for the closed session's documents). Two checks, read-only, counts only, no model call:

* TEXT CHECK — the deployed detector (:func:`km.ingest.collapsed_rows.has_run`) over every live ``text`` chunk:
  ``trow_chunks`` would flag; of them ``landed`` are already search-only by the rule (listed in the document's
  ``documents.meta.collapsed_rows_searchable_only.seqs``) and ``still_eligible`` are extract-eligible (chunked with the
  lever off, or before the rule existed). Its reach is about 1 collapsed table in 20 (DESIGN-OI1226-r0 1.4).
* FACT CHECK — METHOD B (REVIEW-DRAIN-READINGS-r0 section 2; DESIGN-OI1226-r0 R4): a bare-digit whole value of 4-6
  digits outside 1000-2099 (the SHAPE) is a candidate when the same chunk's values — the stored claims PLUS every
  claim record of the document's capture file (dropped ones included; any kept rate) — also hold BOTH of its parts
  (2-3 digits each) as separate whole values: another reading of the same cells split them. Values of ``table``
  chunks (pipe-table cells) are left out: in a pipe table both parts standing as whole cells is the norm (the old
  store's four Method B hits were whole cells, REVIEW-DESIGN-OI1226-r0 r4). It needs one pass to have split the
  number; a pair joined in every pass is invisible to it.

A document the census NAMES is examined at once on the host and told to the owner at once (R-147-123); there is no
automatic stop. Two reasons, counted apart on the ACTION line (code review c-1): TO RELOAD (``still_eligible`` > 0 or a
Method B candidate) goes on the remove-and-reload list (R-147-56); NEWLY SEARCH-ONLY (``landed`` > 0: the rule flipped a
passage of it) needs the look, since a false flip costs good facts, but no remove-and-reload. The census keeps no memory:
a document already examined is named again by every later run whose scope holds it (the drain card lists those). After
the per-document reversal of :mod:`km.ingest.collapsed_rows` it is named as ``still_eligible``, which is right.

SCOPE: ``--since`` (and ``km ingest session-close``) reads ``documents.ingested_at``, which a re-read IN PLACE does not
move: after one, run the UNSCOPED command. ``lever=`` is km.toml as this process reads it from disk, not what the running
workers hold (DEP.07). A census "reads neither gain nor loss" (SENS.11). No corpus text is printed: document sha256
prefixes, classes and counts.
"""

from __future__ import annotations

import collections
import dataclasses
import datetime as dt
import json
from typing import Any

from sqlalchemy import text as sqltext
from sqlalchemy.engine import Connection

from km.common.degradations.census_scope import EXCLUDED_DOC_STATUSES
from km.ingest.collapsed_rows import DETECTOR_VERSION, META_KEY, has_run

_DIG = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_RETIRED = "(" + ", ".join(f"'{s}'" for s in EXCLUDED_DOC_STATUSES) + ")"
_DOC_SCOPE = (
    f"d.status::text NOT IN {_RETIRED}"
    " AND (CAST(:since AS timestamptz) IS NULL OR d.ingested_at >= CAST(:since AS timestamptz))"
)
_DOCS_SQL = sqltext(
    "SELECT d.doc_id::text AS doc_id, d.sha256, coalesce(d.language, 'und') AS language,"
    " d.source_type::text AS source_type, coalesce(d.ext, '') AS ext,"
    " d.meta -> 'extract_capture' ->> 'path' AS capture,"
    f" d.meta -> '{META_KEY}' -> 'seqs' AS landed_seqs"
    f" FROM km.documents d WHERE {_DOC_SCOPE} ORDER BY d.doc_id"
)
_TEXT_CHUNKS_SQL = sqltext(
    "SELECT c.doc_id::text AS doc_id, c.seq, c.text, c.extract_eligible"
    " FROM km.chunks c JOIN km.documents d USING (doc_id)"
    f" WHERE c.kind = 'text' AND NOT c.graphic_dropped AND {_DOC_SCOPE}"
)
_VALUES_SQL = sqltext(
    "SELECT k.chunk_id::text AS chunk_id, k.doc_id::text AS doc_id, k.value_raw"
    " FROM km.claims k JOIN km.chunks c ON c.chunk_id = k.chunk_id JOIN km.documents d ON d.doc_id = k.doc_id"
    r" WHERE c.kind <> 'table' AND NOT c.graphic_dropped AND k.value_raw ~ '^\s*[0-9۰-۹٠-٩]{1,6}\s*$'"
    f" AND {_DOC_SCOPE}"
)


def norm_value(v: object) -> str:
    """A whole value as the fact check reads it (the reviewed probe s8): outer white space stripped, digits ASCII. Inner
    white space is KEPT, so a space-grouped number ("12 345") is never a bare-digit value."""
    return str(v or "").strip().translate(_DIG)


def shape_value(v: str) -> bool:
    """The SHAPE: a bare-digit whole value of 4-6 digits outside 1000-2099 (years read as years). ASCII digits only
    (:func:`norm_value` has already mapped Persian and Arabic-Indic ones): ``isdigit`` alone also accepts superscript and
    circled digits, on which ``int`` raises (code review c-3)."""
    return (
        v.isascii()
        and v.isdigit()
        and 4 <= len(v) <= 6
        and not (len(v) == 4 and 1000 <= int(v) <= 2099)
    )


def method_b(v: str, values: set[str]) -> bool:
    """Does the chunk's value set also hold BOTH parts a|b (2-3 digits each) of ``v`` as separate whole values?"""
    return any(
        v[:i] in values and v[i:] in values
        for i in range(2, len(v) - 1)
        if 2 <= len(v) - i <= 3 and i <= 3
    )


@dataclasses.dataclass
class DocRow:
    sha256: str
    language: str
    source_type: str
    ext: str
    trow_chunks: int = 0
    landed: int = 0
    still_eligible: int = 0
    shape_values: int = 0
    methodb_values: int = 0

    @property
    def to_reload(self) -> bool:
        """Examined, told, and put on the remove-and-reload list (R-147-123)."""
        return self.still_eligible > 0 or self.methodb_values > 0

    @property
    def newly_search_only(self) -> bool:
        """The rule flipped a passage of it: examined and told, nothing to reload (code review c-1)."""
        return self.landed > 0

    @property
    def named(self) -> bool:
        return self.to_reload or self.newly_search_only

    @property
    def why(self) -> str:
        """The reasons it is named, comma-joined; ``-`` when it is not."""
        got = [
            word
            for word, on in (
                ("still_eligible", self.still_eligible > 0),
                ("method_b", self.methodb_values > 0),
                ("newly_search_only", self.newly_search_only),
            )
            if on
        ]
        return ",".join(got) or "-"


@dataclasses.dataclass
class Census:
    scope: str
    lever: bool
    detector: str
    documents: int
    text_chunks: int
    capture_files_read: int
    capture_files_named: int
    rows: list[DocRow]

    def total(self, field: str) -> int:
        return sum(int(getattr(r, field)) for r in self.rows)

    def docs_with(self, field: str) -> int:
        return sum(1 for r in self.rows if getattr(r, field))

    def as_dict(self) -> dict[str, Any]:
        d = dataclasses.asdict(self)
        d["rows"] = [
            {**dataclasses.asdict(r), "sha256": r.sha256[:16], "named": r.named, "why": r.why}
            for r in self.rows
            if r.trow_chunks or r.landed or r.shape_values
        ]
        d["named_documents"] = sum(1 for r in self.rows if r.named)
        d["to_reload_documents"] = sum(1 for r in self.rows if r.to_reload)
        d["newly_search_only_documents"] = sum(1 for r in self.rows if r.newly_search_only)
        return d


def _capture_values(path: str) -> dict[str, set[str]] | None:
    """chunk_id -> the bare-digit values of every claim record of the capture file, ``table`` chunks left out.
    ``None`` when the file cannot be read (counted, never fatal)."""
    try:
        fh = open(path, encoding="utf-8")  # noqa: SIM115 — closed by the with below
    except OSError:
        return None
    kinds: dict[str, str] = {}
    vals: dict[str, set[str]] = collections.defaultdict(set)
    with fh:
        for line in fh:
            if '"chunk"' not in line and '"claim"' not in line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            kind = rec.get("type")
            if kind == "chunk":
                kinds[str(rec.get("chunk_id"))] = str(rec.get("kind") or "")
            elif kind == "claim":
                v = norm_value((rec.get("fields") or {}).get("value_raw"))
                if v.isascii() and v.isdigit() and len(v) <= 6:
                    vals[str(rec.get("chunk_id"))].add(v)
    return {cid: vs for cid, vs in vals.items() if kinds.get(cid) != "table"}


def run_census(
    conn: Connection, *, since: dt.datetime | None = None, lever: bool, read_captures: bool = True
) -> Census:
    """The census over the live documents (ingested at or after ``since`` when given). Read-only: the caller runs it
    inside a READ ONLY transaction with a statement timeout (the CLI does)."""
    params = {"since": since}
    docs: dict[str, DocRow] = {}
    landed_seqs: dict[str, set[int]] = {}
    captures: dict[str, str] = {}
    for r in conn.execute(_DOCS_SQL, params).mappings():
        did = str(r["doc_id"])
        docs[did] = DocRow(
            str(r["sha256"]), str(r["language"]), str(r["source_type"]), str(r["ext"])
        )
        seqs = r["landed_seqs"]
        landed_seqs[did] = {int(s) for s in seqs} if isinstance(seqs, list) else set()
        if r["capture"]:
            captures[did] = str(r["capture"])
    n_text = 0
    # Per statement, never conn.execution_options: that would leave the caller's connection streaming (code review c-7).
    stream = conn.execute(
        _TEXT_CHUNKS_SQL, params, execution_options={"stream_results": True, "yield_per": 2000}
    )
    for did, seq, body, eligible in stream:
        did = str(did)
        if did not in docs:
            continue
        n_text += 1
        if not has_run(body or ""):
            continue
        row = docs[did]
        row.trow_chunks += 1
        if int(seq) in landed_seqs.get(did, set()) and not eligible:
            row.landed += 1
        elif eligible:
            row.still_eligible += 1
    values: dict[str, set[str]] = collections.defaultdict(set)
    chunk_doc: dict[str, str] = {}
    for cid, did, vr in conn.execute(
        _VALUES_SQL, params, execution_options={"stream_results": True, "yield_per": 5000}
    ):
        values[str(cid)].add(norm_value(vr))
        chunk_doc[str(cid)] = str(did)
    read = 0
    if read_captures:
        for did, path in sorted(captures.items()):
            got = _capture_values(path)
            if got is None:
                continue
            read += 1
            for cid, vs in got.items():
                values[cid] |= vs
                chunk_doc.setdefault(cid, did)
    for cid, vs in values.items():
        row = docs.get(chunk_doc[cid])
        if row is None:
            continue
        for v in vs:
            if shape_value(v):
                row.shape_values += 1
                if method_b(v, vs):
                    row.methodb_values += 1
    scope = "live" if since is None else f"since={since.isoformat()}"
    return Census(
        scope=scope,
        lever=lever,
        detector=DETECTOR_VERSION,
        documents=len(docs),
        text_chunks=n_text,
        capture_files_read=read,
        capture_files_named=len(captures) if read_captures else 0,
        rows=sorted(docs.values(), key=lambda r: r.sha256),
    )


def format_census(c: Census) -> list[str]:
    """The census LINE, one DOC line per document with a text-check flag or a Method B candidate, and the action line.
    Counts, classes and sha256 prefixes only."""
    named = sum(1 for r in c.rows if r.named)
    reload_n = sum(1 for r in c.rows if r.to_reload)
    flipped_n = sum(1 for r in c.rows if r.newly_search_only)
    lines = [
        f"COLLAPSED-ROWS-CENSUS scope={c.scope} detector={c.detector} lever={'on' if c.lever else 'off'}"
        f" documents={c.documents} text_chunks={c.text_chunks}"
        f" | text_check trow_chunks={c.total('trow_chunks')} in_docs={c.docs_with('trow_chunks')}"
        f" landed_search_only={c.total('landed')} still_extract_eligible={c.total('still_eligible')}"
        f" in_docs={c.docs_with('still_eligible')}"
        f" | fact_check method_b (pipe-table cells left out) shape_values={c.total('shape_values')}"
        f" candidates={c.total('methodb_values')} in_docs={c.docs_with('methodb_values')}"
        f" capture_files={c.capture_files_read}/{c.capture_files_named}"
        " | REPORT-ONLY: reads neither gain nor loss"
    ]
    for r in c.rows:
        if r.trow_chunks or r.methodb_values:
            lines.append(
                f"COLLAPSED-ROWS-DOC sha={r.sha256[:16]} {r.language}/{r.source_type}/{r.ext}"
                f" trow_chunks={r.trow_chunks} landed={r.landed} still_eligible={r.still_eligible}"
                f" method_b={r.methodb_values} shape_values={r.shape_values} named={'yes' if r.named else 'no'}"
                f" why={r.why}"
            )
    action = f"COLLAPSED-ROWS-ACTION named_documents={named}"
    if not named:
        action += " (nothing to examine)"
    if reload_n:
        action += (
            f" to_reload_documents={reload_n} (R-147-123: examine each at once on the host, tell the owner at once, put"
            " it on the remove-and-reload list; no automatic stop)"
        )
    if flipped_n:
        action += (
            f" newly_search_only_documents={flipped_n} (R-147-123: the rule flipped these; look at each once on the host"
            " and tell the owner; no remove-and-reload is needed for the flip)"
        )
    lines.append(action)
    return lines
