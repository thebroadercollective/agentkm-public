#!/usr/bin/env python3
"""OI-456 / OI-467 groundwork — a DRY re-key reading of the OI-341 retrieval gold against the
E-final store (session 106, lane rgold). REPORT ONLY by default: this tool writes a JSON reading;
only ``--write-pack DIR`` (OI-502, session 111 lane PK) also writes a re-keyed pack, never over a
gold directory (``write_rekeyed_pack``).

The gold (``eval/real/gold/retrieval/queries.jsonl``, pack ``1.1.0-silver-real-repool``) keys each
judgment two ways:

* ``frame: "canonical"`` — manifest PATH + canonical ``[char_start, char_end)`` + verbatim ``quote``.
  The live adapter VERIFIES at the offsets and never re-locates
  (``km.evalx.adapters_live_retrieval._verify_at_offsets``), so any canon drift reads as a miss.
* ``frame: "chunk"`` — a VISUAL chunk's ``chunk_id`` + ``sha256(chunks.text)``. ``chunk_id`` is
  ``gen_random_uuid()``, so every reset makes the key unresolvable (OI-456); the only durable key
  is the chunk's TEXT (the "surge-reanchor style" the row asks for).

For each judgment this tool:

1. recovers the PACK-TIME document sha256 from the frozen pool the pack was folded from (the pool
   sha is pinned against the gold manifest's ``pool_sha256``; every judgment must join exactly one
   pool sha on ``(qid, doc)`` or the tool refuses);
2. maps the manifest path to the CURRENT sha256 (the promoted manifest), recording a re-sha;
3. canonical frame: re-anchors the quote with the W8-6 state machine
   ``surge.reanchor.reanchor_span`` (imported, never re-spelled; the pack-time sha is tried first,
   then the current sha as a ``resha``), and — only when that says ``ambiguous`` — tries ONE
   disambiguation by the pack-time chunk context (``context_resolved``);
4. chunk frame: finds, among the CURRENT document's ``kind = 'visual'`` chunks, one whose text has
   the recorded sha (``exact``), else exactly one whose text contains the quote (``chunk_text_drift``),
   else the quote located in the current canon (``chunk_reframe_canonical`` — the figure-text fence
   made some transcriptions canonical);
5. maps every located span to the CURRENT chunks overlapping it (``retrievable`` recorded) and to
   its pages, and reads each page's ``pagetext`` ``source`` (``native`` / ``ocr``) — the OI-467
   exposure reading.

Terminal classes (``rekey_class``) and the three headline buckets:

====================================  ===========  ===========================================
class                                 bucket       meaning
====================================  ===========  ===========================================
``exact``                             exact        verifies unchanged (offsets / chunk text sha)
``shifted``                           drift        one occurrence elsewhere (or nearest by the
                                                   surge 200-char margin); new offsets scorable
``context_resolved``                  drift        several occurrences, ONE matches the
                                                   pack-time context window; new offsets scorable
``normalized``                        drift        found only after typography normalisation —
                                                   offsets are NOT canon coordinates, the quote
                                                   must be re-taken (not scorable as is)
``chunk_text_drift``                  drift        visual chunk text changed, quote still in
                                                   exactly one visual chunk of the document
``chunk_reframe_canonical``           drift        quote no longer in a visual chunk but located
                                                   uniquely in canon — re-frame as canonical
``ambiguous``                         missing      several occurrences (canon or visual chunks),
                                                   not resolvable
``unanchored``                        missing      canon present, quote not found
``chunk_absent``                      missing      chunk frame: no visual chunk / canon carries it
``chunks_pending``                    missing      chunk frame: the document has no chunks yet
``doc_quarantined``                   missing      document quarantined, no canon file
``doc_not_in_db``                     missing      a DB reader was given and the current sha has no
                                                   ``km.documents`` row (not yet submitted)
``canon_pending``                     missing      document in the manifest, no canon file yet
``not_in_manifest``                   missing      manifest path gone from the promoted manifest
====================================  ===========  ===========================================

``scorable_after_rekey`` = exact + shifted + context_resolved + chunk_text_drift +
chunk_reframe_canonical: the judgments a re-keyed pack could carry with verifiable coordinates.

Database: OPTIONAL and read-only (``--dsn``): two bounded, index-backed reads
(``documents_sha256_key``, ``chunks_doc_idx``) under ``SET LOCAL statement_timeout = '30s'`` in a
READ ONLY transaction; ``--explain`` prints the plans and exits. ``--chunks-json`` replays a saved
read (``--dump-chunks``) with no database.

    python eval/tools/oi456_rgold_rekey.py --dsn "$KM_DATABASE_URL" --out <reading.json> \
        [--dump-chunks <chunks.json>]
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "eval" / "tools"))

from surge.models import SurgeEvidence  # noqa: E402
from surge.reanchor import reanchor_span  # noqa: E402

GOLD_DIR = REPO / "eval/real/gold/retrieval"
POOL = REPO / "eval/silver/retrieval-oi341/repool-s86/topup-en-ru/pool/pool.jsonl"
MANIFEST = REPO / "eval/real/corpus/manifest.json"
DERIVED = Path("/srv/km/derived")
#: PREREG-oi341 Bar 1 floor (`gold_located_fraction`), quoted for the ceiling comparison only.
BAR1_FLOOR = 0.95
#: Characters of pack-time context either side of the quote used by the ambiguity tie-break.
CONTEXT_CHARS = 40
#: Half-width of the canon window around the OLD offsets that the word-overlap diagnostic reads.
WINDOW_CHARS = 2000
_NONWORD_RE = re.compile(r"\W+")
_WORD_RE = re.compile(r"\w+")

EXACT = ("exact",)
DRIFT = (
    "shifted",
    "context_resolved",
    "normalized",
    "chunk_text_drift",
    "chunk_reframe_canonical",
)
MISSING = (
    "ambiguous",
    "unanchored",
    "chunk_absent",
    "chunks_pending",
    "doc_quarantined",
    "doc_not_in_db",
    "canon_pending",
    "not_in_manifest",
)
CLASSES = EXACT + DRIFT + MISSING
SCORABLE = ("exact", "shifted", "context_resolved", "chunk_text_drift", "chunk_reframe_canonical")


class RekeyRefusal(RuntimeError):
    """An input the reading cannot be taken over (pool/manifest identity, join ambiguity)."""


@dataclass(frozen=True)
class ChunkRow:
    chunk_id: str
    doc_id: str
    seq: int
    kind: str
    page: int | None
    char_start: int
    char_end: int
    retrievable: bool
    graphic_dropped: bool
    #: Present for ``kind = 'visual'`` rows only (the VLM caption is not in canon).
    text: str | None = None

    @property
    def text_sha256(self) -> str | None:
        return None if self.text is None else hashlib.sha256(self.text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------------------------
# inputs
# ---------------------------------------------------------------------------------------------


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pack_time_index(
    pool_rows: Iterable[dict[str, Any]],
) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """``(qid, doc path) -> pool candidates`` — the pack-time chunks the judgments were cut from."""
    out: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in pool_rows:
        for cand in row["candidates"]:
            out.setdefault((row["qid"], cand["doc"]), []).append(cand)
    return out


def pack_sha_for(qid: str, judgment: dict[str, Any], cands: list[dict[str, Any]]) -> str:
    shas = {c["sha256"] for c in cands}
    if len(shas) != 1:
        raise RekeyRefusal(
            f"{qid} {judgment['doc']}: pool carries {len(shas)} pack-time sha256 values (need 1)"
        )
    return shas.pop()


def pack_chunk(judgment: dict[str, Any], cands: list[dict[str, Any]]) -> tuple[int, str] | None:
    """``(char_start, text)`` of the pack-time pool chunk that carries a canonical judgment's quote
    at its recorded relative offset (pool chunk text == canon slice at pool time), else ``None``."""
    s, e, quote = judgment["char_start"], judgment["char_end"], judgment["quote"]
    for c in cands:
        text = c.get("text") or ""
        if c.get("kind") != "visual" and c["char_start"] <= s and e <= c["char_end"]:
            rel = s - c["char_start"]
            if text[rel : rel + len(quote)] == quote:
                return c["char_start"], text
    return None


def pack_context(
    judgment: dict[str, Any], cands: list[dict[str, Any]], width: int = CONTEXT_CHARS
) -> tuple[str, str] | None:
    """Left/right pack-time context of a canonical judgment, read from :func:`pack_chunk`."""
    chunk = pack_chunk(judgment, cands)
    if chunk is None:
        return None
    start, text = chunk
    rel, n = judgment["char_start"] - start, len(judgment["quote"])
    return text[max(0, rel - width) : rel], text[rel + n : rel + n + width]


# ---------------------------------------------------------------------------------------------
# pure core
# ---------------------------------------------------------------------------------------------


def _occurrences(haystack: str, needle: str) -> list[int]:
    out: list[int] = []
    i = haystack.find(needle)
    while i >= 0:
        out.append(i)
        i = haystack.find(needle, i + 1)
    return out


def resolve_by_context(canon: str, quote: str, context: tuple[str, str] | None) -> int | None:
    """The ONE tie-break taken when the surge ladder says ``ambiguous``: the occurrence whose
    immediate neighbourhood equals the pack-time context on BOTH sides, character for character.
    Returns the position only when exactly one occurrence matches."""
    if context is None:
        return None
    left, right = context
    end_q = len(quote)
    hits = [
        pos
        for pos in _occurrences(canon, quote)
        if pos >= len(left)
        and canon[pos - len(left) : pos] == left
        and canon[pos + end_q : pos + end_q + len(right)] == right
    ]
    return hits[0] if len(hits) == 1 else None


def _fold(text: str) -> str:
    return _NONWORD_RE.sub("", text.casefold())


def fold_occurrences(haystack: str, quote: str) -> list[int]:
    """Occurrences of ``quote`` in ``haystack`` after casefold + removal of every non-word
    character (positions index the FOLDED string — a diagnostic, never a coordinate)."""
    needle = _fold(quote)
    return _occurrences(_fold(haystack), needle) if needle else []


def word_overlap(quote: str, text: str) -> float:
    """Fraction of the quote's distinct word types (casefolded) present in ``text``."""
    words = set(_WORD_RE.findall(quote.casefold()))
    if not words:
        return 0.0
    return round(len(words & set(_WORD_RE.findall(text.casefold()))) / len(words), 4)


def pages_for_span(segments: list[dict[str, Any]], start: int, end: int) -> list[int]:
    """Pages whose canonical segment overlaps ``[start, end)`` (half-open)."""
    return sorted(
        {s["page"] for s in segments if s["canon_start"] < end and start < s["canon_end"]}
    )


def pages_near(segments: list[dict[str, Any]], start: int, end: int) -> list[int]:
    """Pages at the OLD offsets (clamped) — the approximate page of a quote that no longer locates."""
    if not segments:
        return []
    hit = pages_for_span(segments, start, end)
    if hit:
        return hit
    last = max(segments, key=lambda s: s["canon_end"])
    return [last["page"]] if start >= last["canon_end"] else []


def overlapping_chunks(chunks: list[ChunkRow], start: int, end: int) -> list[ChunkRow]:
    return [
        c
        for c in chunks
        if c.kind != "visual"
        and not c.graphic_dropped
        and c.char_start < end
        and start < c.char_end
    ]


@dataclass
class Reading:
    qid: str
    doc: str
    frame: str
    grade: int
    pack_sha256: str
    current_sha256: str | None
    resha: bool
    rekey_class: str
    old_start: int
    old_end: int
    new_start: int | None = None
    new_end: int | None = None
    delta: int | None = None
    occurrences: int | None = None
    scan_converted: bool = False
    pages: list[int] | None = None
    page_basis: str | None = None  # "new_span" | "old_offsets_approx"
    page_sources: list[str] | None = None
    on_ocr_page: bool | None = None
    new_doc_id: str | None = None
    doc_status: str | None = None
    doc_chunked: bool | None = None
    chunk_ids_now: list[str] | None = None
    in_retrievable_chunk: bool | None = None
    #: Diagnostics on a MISSING quote (never used to re-key): occurrences after folding case and
    #: dropping every non-word character on both sides (a hit = the text survives with only
    #: punctuation/case/spacing changed), and the best fraction of the quote's word types found
    #: in one visual chunk (chunk frame) or in the approximate page window (canonical frame).
    fold_occurrences: int | None = None
    best_word_overlap: float | None = None
    #: OI-467 predicate (Fable r1 F1): is the PACK-TIME text around the judgment unchanged today?
    #: Canonical frame: the pack-time pool chunk that carried the quote equals the current canon at
    #: its old start + delta (located classes); ``False`` for a quote that no longer locates (the
    #: text at the span changed); ``None`` when there is no canon / no pool chunk to compare.
    #: Chunk frame: ``True`` iff the visual chunk text sha matches (``exact``), else ``False``
    #: (``None`` when there is no chunk to read).
    pool_chunk_intact: bool | None = None
    detail: str | None = None
    #: OI-502 write mode: sha256 of the CURRENT visual chunk's text a chunk-frame judgment
    #: re-keys onto (``exact`` / ``chunk_text_drift``); ``None`` everywhere else.
    new_chunk_text_sha256: str | None = None


def _bucket(cls: str) -> str:
    if cls in EXACT:
        return "exact"
    if cls in DRIFT:
        return "drift"
    return "missing"


def rekey_judgment(
    qid: str,
    judgment: dict[str, Any],
    *,
    pack_sha: str,
    context: tuple[str, str] | None,
    current_sha: str | None,
    canon_for: Callable[[str], str | None],
    segments_for: Callable[[str], list[dict[str, Any]] | None],
    page_source_for: Callable[[str, int], str | None],
    doc_for_sha: Callable[[str], tuple[str, str] | None] | None,
    chunks_for_doc: Callable[[str], list[ChunkRow] | None] | None,
    pack_chunk: tuple[int, str] | None = None,
) -> Reading:
    """Classify ONE judgment against the current store. Pure given its readers."""
    frame = judgment.get("frame", "canonical")
    s, e, quote = judgment["char_start"], judgment["char_end"], judgment["quote"]
    r = Reading(
        qid=qid,
        doc=judgment["doc"],
        frame=frame,
        grade=judgment["grade"],
        pack_sha256=pack_sha,
        current_sha256=current_sha,
        resha=current_sha is not None and current_sha != pack_sha,
        rekey_class="not_in_manifest",
        old_start=s,
        old_end=e,
        scan_converted="/scan-converted/" in judgment["doc"],
    )
    if current_sha is None:
        r.detail = "manifest path absent from the promoted manifest"
        return r

    doc = doc_for_sha(current_sha) if doc_for_sha is not None else None
    doc_missing_in_db = doc_for_sha is not None and doc is None
    chunks: list[ChunkRow] | None = None
    if doc is not None:
        r.new_doc_id, r.doc_status = doc
        chunks = chunks_for_doc(r.new_doc_id) if chunks_for_doc is not None else None
        r.doc_chunked = bool(chunks)
    canon = canon_for(current_sha)
    segments = segments_for(current_sha) or []

    if frame == "chunk":
        visual = [c for c in (chunks or []) if c.kind == "visual" and c.text is not None]
        by_sha = [c for c in visual if c.text_sha256 == judgment.get("chunk_text_sha256")]
        by_quote = [c for c in visual if quote in (c.text or "")]
        if by_sha:
            r.rekey_class = "exact"
            r.occurrences = len(by_sha)
            r.chunk_ids_now = [c.chunk_id for c in by_sha]
            _chunk_span(r, by_sha[0], segments, page_source_for, current_sha)
        elif len(by_quote) == 1:
            r.rekey_class = "chunk_text_drift"
            r.occurrences = 1
            r.chunk_ids_now = [by_quote[0].chunk_id]
            _chunk_span(r, by_quote[0], segments, page_source_for, current_sha)
        elif len(by_quote) > 1:
            r.rekey_class = "ambiguous"
            r.occurrences = len(by_quote)
            r.chunk_ids_now = [c.chunk_id for c in by_quote]
            r.detail = (
                f"quote in {len(by_quote)} visual chunks with changed text, none carries the sha"
            )
        elif canon is not None and len(_occurrences(canon, quote)) == 1:
            r.rekey_class = "chunk_reframe_canonical"
            pos = canon.find(quote)
            _located(r, pos, pos + len(quote), segments, page_source_for, current_sha, chunks)
            r.occurrences = 1
        elif doc_missing_in_db:
            r.rekey_class = "doc_not_in_db"
            r.detail = "the current sha256 has no km.documents row"
        elif not chunks:
            r.rekey_class = "chunks_pending" if doc_for_sha is not None else "chunk_absent"
            r.detail = (
                "document has no chunks yet"
                if doc_for_sha is not None
                else "no chunk reader (run with --dsn or --chunks-json)"
            )
        else:
            r.rekey_class = "chunk_absent"
            r.fold_occurrences = sum(len(fold_occurrences(c.text or "", quote)) for c in visual)
            r.best_word_overlap = max(
                (word_overlap(quote, c.text or "") for c in visual), default=0.0
            )
            r.detail = (
                f"{len(visual)} visual chunk(s), {len(by_quote)} carry the quote verbatim; "
                f"canon occurrences {len(_occurrences(canon, quote)) if canon else 'n/a'}"
            )
        if r.rekey_class == "exact":
            r.pool_chunk_intact = True
        elif visual:
            r.pool_chunk_intact = False
        return r

    if canon is None:
        if doc_missing_in_db:
            r.rekey_class = "doc_not_in_db"
            r.detail = "no canon file and no km.documents row for the current sha256"
        elif r.doc_status == "quarantined":
            r.rekey_class = "doc_quarantined"
            r.detail = "document quarantined; no canon file for the current sha256"
        else:
            r.rekey_class = "canon_pending"
            r.detail = "no canon file for the current sha256 yet"
        return r
    ev = SurgeEvidence.model_construct(
        doc_sha256=current_sha,
        doc=judgment["doc"],
        char_start=s,
        char_end=e,
        quote=quote,
        frame="canonical",
        chunk_id=None,
        chunk_text_sha256=None,
    )
    # The current sha is the one whose canon exists (the reset cleared every derived tree), so the
    # ladder runs once against it; `resha` above records the pack-time → current re-key.
    res = reanchor_span(ev, canon_for=canon_for, item_id=qid)
    r.occurrences = res.occurrences
    if res.state in ("exact", "shifted"):
        assert res.char_start is not None and res.char_end is not None
        r.rekey_class = res.state
        _located(r, res.char_start, res.char_end, segments, page_source_for, current_sha, chunks)
    elif res.state == "ambiguous":
        pos = resolve_by_context(canon, quote, context)
        if pos is not None:
            r.rekey_class = "context_resolved"
            _located(r, pos, pos + len(quote), segments, page_source_for, current_sha, chunks)
        else:
            r.rekey_class = "ambiguous"
            _approx_pages(r, segments, page_source_for, current_sha)
        r.detail = res.detail
    elif res.state == "normalized":
        r.rekey_class = "normalized"
        r.detail = res.detail
        _approx_pages(r, segments, page_source_for, current_sha)
    else:
        r.rekey_class = "unanchored"
        r.detail = res.detail or res.state
        r.fold_occurrences = len(fold_occurrences(canon, quote))
        r.best_word_overlap = word_overlap(
            quote, canon[max(0, s - WINDOW_CHARS) : e + WINDOW_CHARS]
        )
        _approx_pages(r, segments, page_source_for, current_sha)
    if r.new_start is not None and r.delta is not None and pack_chunk is not None:
        start, text = pack_chunk
        at = start + r.delta
        r.pool_chunk_intact = at >= 0 and canon[at : at + len(text)] == text
    elif r.rekey_class in ("unanchored", "normalized"):
        r.pool_chunk_intact = False  # the quote itself no longer locates verbatim
    return r


def _pages(
    r: Reading,
    pages: list[int],
    basis: str,
    page_source_for: Callable[[str, int], str | None],
    sha: str,
) -> None:
    r.pages = pages
    r.page_basis = basis
    srcs = [page_source_for(sha, p) or "unknown" for p in pages]
    r.page_sources = srcs
    r.on_ocr_page = any(x == "ocr" for x in srcs) if srcs else None


Segments = list[dict[str, Any]]
PageSource = Callable[[str, int], str | None]


def _approx_pages(r: Reading, segments: Segments, page_source_for: PageSource, sha: str) -> None:
    _pages(
        r, pages_near(segments, r.old_start, r.old_end), "old_offsets_approx", page_source_for, sha
    )


def _located(
    r: Reading,
    start: int,
    end: int,
    segments: Segments,
    page_source_for: PageSource,
    sha: str,
    chunks: list[ChunkRow] | None,
) -> None:
    r.new_start, r.new_end, r.delta = start, end, start - r.old_start
    _pages(r, pages_for_span(segments, start, end), "new_span", page_source_for, sha)
    if chunks:
        ov = overlapping_chunks(chunks, start, end)
        r.chunk_ids_now = [c.chunk_id for c in ov]
        r.in_retrievable_chunk = any(c.retrievable for c in ov)


def _chunk_span(
    r: Reading, chunk: ChunkRow, segments: Segments, page_source_for: PageSource, sha: str
) -> None:
    r.new_start, r.new_end = chunk.char_start, chunk.char_end
    r.in_retrievable_chunk = chunk.retrievable
    r.new_chunk_text_sha256 = chunk.text_sha256
    pages = (
        [chunk.page]
        if chunk.page is not None
        else pages_for_span(segments, chunk.char_start, max(chunk.char_end, chunk.char_start + 1))
    )
    _pages(r, pages, "new_span", page_source_for, sha)


# ---------------------------------------------------------------------------------------------
# summary
# ---------------------------------------------------------------------------------------------


def summarize(readings: list[Reading], queries: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(readings)
    cls = Counter(r.rekey_class for r in readings)
    bucket = Counter(_bucket(r.rekey_class) for r in readings)
    by_frame: dict[str, Counter[str]] = {}
    for r in readings:
        by_frame.setdefault(r.frame, Counter())[r.rekey_class] += 1
    scorable = sum(cls[c] for c in SCORABLE)
    canon_exact_now = sum(
        1 for r in readings if r.frame == "canonical" and r.rekey_class == "exact"
    )
    ocr = [r for r in readings if r.on_ocr_page]
    ocr_not_exact = [r for r in ocr if r.rekey_class != "exact"]
    ocr_chunk_changed = [r for r in ocr if r.pool_chunk_intact is False]
    scan = [r for r in readings if r.scan_converted]
    located = [r for r in readings if r.new_start is not None and r.frame == "canonical"]
    return {
        "anchors_total": n,
        "anchor_documents": len({r.doc for r in readings}),
        "queries": len(queries),
        "rekeyed_exact": bucket["exact"],
        "rekeyed_with_drift": bucket["drift"],
        "missing": bucket["missing"],
        "by_class": {c: cls.get(c, 0) for c in CLASSES},
        "by_frame": {f: {c: v for c, v in sorted(d.items())} for f, d in sorted(by_frame.items())},
        "resha_judgments": sum(r.resha for r in readings),
        "resha_documents": len({r.doc for r in readings if r.resha}),
        "scorable_after_rekey": scorable,
        "bar1_ceiling_after_rekey": round(scorable / n, 4) if n else None,
        "bar1_reading_as_pack_stands": round(canon_exact_now / n, 4) if n else None,
        "bar1_reading_as_pack_stands_note": "canonical-frame judgments that verify at their "
        "recorded offsets now; every chunk-frame id is re-minted, so none of them verifies",
        "bar1_floor": BAR1_FLOOR,
        "missing_diagnostics": {
            "fold_unique_hit": sum(
                1
                for r in readings
                if _bucket(r.rekey_class) == "missing" and r.fold_occurrences == 1
            ),
            "fold_no_hit": sum(
                1
                for r in readings
                if _bucket(r.rekey_class) == "missing" and r.fold_occurrences == 0
            ),
            "note": "fold = casefold + every non-word char dropped on both sides; a unique hit "
            "means the text survives with only punctuation/case/spacing changed (the quote must be "
            "re-taken from the new text); no hit means the words changed — re-judge",
        },
        "located_canonical_without_retrievable_chunk": sum(
            1 for r in located if r.in_retrievable_chunk is False
        ),
        "located_canonical_chunk_unknown": sum(
            1 for r in located if r.in_retrievable_chunk is None
        ),
        "ocr_exposure": {
            "judgments_on_ocr_pages": len(ocr),
            "on_ocr_pages_exact": sum(1 for r in ocr if r.rekey_class == "exact"),
            "on_ocr_pages_drift": sum(1 for r in ocr if _bucket(r.rekey_class) == "drift"),
            "on_ocr_pages_missing": sum(1 for r in ocr if _bucket(r.rekey_class) == "missing"),
            "on_ocr_pages_not_exact": len(ocr_not_exact),
            "on_ocr_pages_pool_chunk_changed": len(ocr_chunk_changed),
            "on_ocr_pages_pool_chunk_intact": sum(1 for r in ocr if r.pool_chunk_intact is True),
            "on_ocr_pages_pool_chunk_unknown": sum(1 for r in ocr if r.pool_chunk_intact is None),
            "pool_chunk_predicate": "pack-time pool chunk (canonical) / visual chunk text sha "
            "(chunk frame) equal to today's text at old start + delta; a quote that no longer "
            "locates verbatim counts as changed",
            "queries_with_ocr_page_judgment": len({r.qid for r in ocr}),
            "queries_with_not_exact_ocr_page_judgment": len({r.qid for r in ocr_not_exact}),
            "queries_with_pool_chunk_changed_ocr_page_judgment": len(
                {r.qid for r in ocr_chunk_changed}
            ),
            "pool_chunk_changed_ocr_page_judgments": [
                f"{r.qid}:{Path(r.doc).name}:{r.rekey_class}" for r in ocr_chunk_changed
            ],
            "not_exact_ocr_page_judgments": [
                f"{r.qid}:{Path(r.doc).name}:{r.rekey_class}" for r in ocr_not_exact
            ],
            "page_unknown_judgments": sum(1 for r in readings if r.on_ocr_page is None),
            "scan_converted_judgments": len(scan),
            "scan_converted_by_class": dict(sorted(Counter(r.rekey_class for r in scan).items())),
            "scan_converted_on_ocr_pages": sum(1 for r in scan if r.on_ocr_page),
            "queries_with_scan_converted_judgment": len({r.qid for r in scan}),
            "non_scan_on_ocr_pages": sum(1 for r in ocr if not r.scan_converted),
        },
    }


# ---------------------------------------------------------------------------------------------
# readers (host + database)
# ---------------------------------------------------------------------------------------------


def canon_reader(derived: Path) -> Callable[[str], str | None]:
    """Canon VERBATIM — the live adapter's own reader (``read_canon_file``), never ``Path.read_text``: universal
    newlines fold CRLF and slide every later offset by one (F-s128-3; session 131 lane C2)."""
    from km.common.spanmap import read_canon_file

    def _read(sha: str) -> str | None:
        try:
            return read_canon_file(derived / "canon" / f"{sha}.txt")
        except OSError:
            return None

    return _read


def segments_reader(derived: Path) -> Callable[[str], list[dict[str, Any]] | None]:
    def _read(sha: str) -> list[dict[str, Any]] | None:
        try:
            return json.loads((derived / "canon" / f"{sha}.spanmap.json").read_text())["segments"]
        except OSError:
            return None

    return _read


def page_source_reader(derived: Path) -> Callable[[str, int], str | None]:
    def _read(sha: str, page: int) -> str | None:
        try:
            return json.loads((derived / "pagetext" / sha / f"{page:04d}.json").read_text())[
                "source"
            ]
        except OSError:
            return None

    return _read


#: Row caps of the two reads; a read that RETURNS the cap may be truncated, so it refuses.
DOC_LIMIT = 2000
CHUNK_LIMIT = 200000
DOC_SQL = (
    "SELECT doc_id::text, sha256, status::text FROM km.documents "
    f"WHERE sha256 = ANY(%(shas)s::text[]) LIMIT {DOC_LIMIT}"
)
CHUNK_SQL = (
    "SELECT chunk_id::text, doc_id::text, seq, kind, page, char_start, char_end, retrievable, "
    "graphic_dropped, CASE WHEN kind = 'visual' THEN text END FROM km.chunks "
    f"WHERE doc_id = ANY(%(ids)s::uuid[]) LIMIT {CHUNK_LIMIT}"
)


def check_not_truncated(n_docs: int, n_chunks: int) -> None:
    """Refuse a read that hit its LIMIT (Fable r1 F5): it may have been truncated silently."""
    if n_docs >= DOC_LIMIT or n_chunks >= CHUNK_LIMIT:
        raise RekeyRefusal(
            f"DB read hit its LIMIT (documents {n_docs}/{DOC_LIMIT}, chunks "
            f"{n_chunks}/{CHUNK_LIMIT}); raise the cap deliberately, never read a truncated set"
        )


def db_read(dsn: str, shas: list[str], *, explain: bool) -> dict[str, Any]:
    """Two bounded, index-backed reads in a READ ONLY transaction with a 30 s statement cap."""
    import psycopg

    with psycopg.connect(dsn, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '30s'")
            cur.execute("SET LOCAL work_mem = '16MB'")
            cur.execute("SELECT current_database()")
            row = cur.fetchone()
            dbname = row[0] if row else None
            if explain:
                # The document read runs for real here (it is the key-only index read the chunk
                # plan needs its ids from); the chunk read is EXPLAINed only.
                cur.execute("EXPLAIN " + DOC_SQL, {"shas": shas})
                plan_doc = [x[0] for x in cur.fetchall()]
                cur.execute(DOC_SQL, {"shas": shas})
                ids = [x[0] for x in cur.fetchall()]
                cur.execute("EXPLAIN " + CHUNK_SQL, {"ids": ids})
                plan_chunk = [x[0] for x in cur.fetchall()]
                conn.rollback()
                return {"database": dbname, "explain_doc": plan_doc, "explain_chunk": plan_chunk}
            cur.execute(DOC_SQL, {"shas": shas})
            docs = [{"doc_id": d, "sha256": s, "status": st} for d, s, st in cur.fetchall()]
            cur.execute(CHUNK_SQL, {"ids": [d["doc_id"] for d in docs]})
            fields = [f.name for f in dataclass_fields(ChunkRow)]
            chunks = [dict(zip(fields, row, strict=True)) for row in cur.fetchall()]
        check_not_truncated(len(docs), len(chunks))
        conn.rollback()
    return {"database": dbname, "documents": docs, "chunks": chunks}


# ---------------------------------------------------------------------------------------------
# driver
# ---------------------------------------------------------------------------------------------


def run(
    *,
    gold_dir: Path,
    pool: Path,
    manifest: Path,
    derived: Path,
    db: dict[str, Any] | None,
) -> dict[str, Any]:
    gold_manifest = json.loads((gold_dir / "manifest.json").read_text())
    pool_sha = sha256_file(pool)
    if pool_sha != gold_manifest["pool_sha256"]:
        raise RekeyRefusal(
            f"pool sha {pool_sha[:12]} != gold manifest pool_sha256 "
            f"{gold_manifest['pool_sha256'][:12]}"
        )
    queries = read_jsonl(gold_dir / "queries.jsonl")
    index = pack_time_index(read_jsonl(pool))
    by_path = {r["path"]: r["sha256"] for r in json.loads(manifest.read_text())["files"]}

    doc_for_sha = None
    chunks_for_doc = None
    if db is not None:
        docs = {d["sha256"]: (d["doc_id"], d["status"]) for d in db["documents"]}
        per_doc: dict[str, list[ChunkRow]] = {}
        for c in db["chunks"]:
            per_doc.setdefault(c["doc_id"], []).append(ChunkRow(**c))
        doc_for_sha = docs.get
        chunks_for_doc = per_doc.get

    canon_for = canon_reader(derived)
    readings: list[Reading] = []
    for q in queries:
        for j in q["judgments"]:
            cands = index.get((q["id"], j["doc"]), [])
            pack_sha = pack_sha_for(q["id"], j, cands)
            readings.append(
                rekey_judgment(
                    q["id"],
                    j,
                    pack_sha=pack_sha,
                    context=pack_context(j, cands),
                    pack_chunk=pack_chunk(j, cands),
                    current_sha=by_path.get(j["doc"]),
                    canon_for=canon_for,
                    segments_for=segments_reader(derived),
                    page_source_for=page_source_reader(derived),
                    doc_for_sha=doc_for_sha,
                    chunks_for_doc=chunks_for_doc,
                )
            )
    return {
        "tool": "eval/tools/oi456_rgold_rekey.py",
        "report_only": True,
        "inputs": {
            "gold_version": gold_manifest["version"],
            "gold_content_hash": gold_manifest["content_hash"],
            "pool": str(pool.relative_to(REPO)) if pool.is_relative_to(REPO) else str(pool),
            "pool_sha256": pool_sha,
            "manifest_sha256": sha256_file(manifest),
            "derived_root": str(derived),
            "database": None if db is None else db.get("database"),
            "db_documents_read": None if db is None else len(db["documents"]),
            "db_chunks_read": None if db is None else len(db["chunks"]),
        },
        "summary": summarize(readings, queries),
        "judgments": [asdict(r) for r in readings],
    }


# ---------------------------------------------------------------------------------------------
# OI-502 WRITE mode — the re-keyed pack (PK PLAN rev 3 row 1 item 6 / row 4 "the Wave 9 question")
# ---------------------------------------------------------------------------------------------

#: Judgment keys carried through verbatim when present (OI-502's stamps).
_CARRY = ("chunk_language", "doc_language")


def rekeyed_judgment(judgment: dict[str, Any], r: Reading) -> dict[str, Any] | None:
    """The re-keyed gold judgment for one SCORABLE reading, else ``None``.

    Canonical classes (``exact`` / ``shifted`` / ``context_resolved``) and
    ``chunk_reframe_canonical`` become canonical-frame judgments at the NEW offsets with the
    SAME verbatim quote (verify-at-offsets reads it); ``exact`` / ``chunk_text_drift`` on the
    chunk frame keep the chunk frame on the CURRENT visual chunk (id + text sha + extent).
    ``normalized`` and every MISSING class are NOT re-keyed — the owner's OI-456/OI-467 rulings
    (Q25 / Q16) decide those, never this tool.
    """
    if r.rekey_class not in SCORABLE or r.new_start is None or r.new_end is None:
        return None
    out: dict[str, Any] = {"doc": judgment["doc"], "grade": judgment["grade"]}
    if r.frame == "chunk" and r.rekey_class in ("exact", "chunk_text_drift"):
        if not r.chunk_ids_now or r.new_chunk_text_sha256 is None:
            return None
        out.update(
            char_start=r.new_start,
            char_end=r.new_end,
            quote=judgment["quote"],
            frame="chunk",
            chunk_id=r.chunk_ids_now[0],
            chunk_kind="visual",
            chunk_text_sha256=r.new_chunk_text_sha256,
        )
    else:
        out.update(
            char_start=r.new_start,
            char_end=r.new_end,
            quote=judgment["quote"],
            frame="canonical",
        )
    for key in _CARRY:
        if judgment.get(key) is not None:
            out[key] = judgment[key]
    return out


def write_rekeyed_pack(
    reading: dict[str, Any],
    *,
    gold_dir: Path,
    out_dir: Path,
    version: str,
    reading_sha256: str | None = None,
) -> dict[str, Any]:
    """Write ``<out_dir>/queries.jsonl`` + ``manifest.json`` + ``rekey/dropped.jsonl``.

    REFUSES to write into the source gold directory (the pinned pack is never edited in place).
    The written pack names NO pool: every pool entry dies at a re-ingest (chunk ids are
    re-minted), so the pack says ``requires_repool`` and its pool is re-taken on the new store
    before any recall reading (PK row 4). A query left with no grade>=2 judgment is dropped and
    listed (the loader refuses a zero-denominator query).
    """
    from km.evalx.goldset import compute_content_hash

    if out_dir.resolve() == gold_dir.resolve() or out_dir.resolve() == GOLD_DIR.resolve():
        raise RekeyRefusal(f"refusing to write the re-keyed pack over a gold directory: {out_dir}")
    source_manifest = json.loads((gold_dir / "manifest.json").read_text(encoding="utf-8"))
    queries = read_jsonl(gold_dir / "queries.jsonl")
    readings = reading["judgments"]
    n_judgments = sum(len(q["judgments"]) for q in queries)
    if n_judgments != len(readings):
        raise RekeyRefusal(f"reading carries {len(readings)} judgments, pack {n_judgments}")
    it = iter(readings)
    items: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    unanchored: list[str] = []
    for q in queries:
        kept: list[dict[str, Any]] = []
        for j in q["judgments"]:
            rd = next(it)
            if rd["qid"] != q["id"] or rd["doc"] != j["doc"]:
                raise RekeyRefusal(f"reading order drifted at {q['id']} {j['doc']}")
            new = rekeyed_judgment(j, Reading(**rd))
            if new is None:
                dropped.append(
                    {
                        "qid": q["id"],
                        "doc": j["doc"],
                        "grade": j["grade"],
                        "frame": rd["frame"],
                        "rekey_class": rd["rekey_class"],
                    }
                )
            else:
                kept.append(new)
        if not any(int(j["grade"]) >= 2 for j in kept):
            unanchored.append(q["id"])
            continue
        items.append({**q, "judgments": kept})
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "queries.jsonl").write_text(
        "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items), encoding="utf-8"
    )
    # ⚠ a SUBDIRECTORY: `load_suite` reads (and `content_hash` covers) every *.jsonl directly in
    # the suite dir, so a sibling file would be parsed as queries (caught by the executed dry run).
    (out_dir / "rekey").mkdir(exist_ok=True)
    (out_dir / "rekey" / "dropped.jsonl").write_text(
        "".join(json.dumps(d, ensure_ascii=False) + "\n" for d in dropped), encoding="utf-8"
    )
    strata = Counter(i["pair"] for i in items)
    manifest = {
        "suite": "retrieval",
        "version": version,
        "provenance": source_manifest.get("provenance", "real"),
        "gold_frame": "canonical",
        "content_hash": "",
        "item_count": len(items),
        "strata_counts": dict(sorted(strata.items())),
        "created": source_manifest.get("created", ""),
        "rekey_of": {
            "version": source_manifest.get("version"),
            "content_hash": source_manifest.get("content_hash"),
            "pool_sha256": source_manifest.get("pool_sha256"),
            "reading_inputs": reading.get("inputs"),
            # F-s124-4: the sha256 of the reading file the pack was written from (main() passes its bytes' sha)
            "reading_sha256": reading_sha256,
        },
        "requires_repool": True,
        "pool_sha256": None,
        "rekey_dropped_by_class": dict(sorted(Counter(d["rekey_class"] for d in dropped).items())),
        "unanchored_queries": unanchored,
        "note": (
            "OI-502 write mode of eval/tools/oi456_rgold_rekey.py: SCORABLE classes re-keyed; "
            "normalized + MISSING classes dropped and listed in rekey/dropped.jsonl pending the "
            "owner's OI-456/OI-467 rulings (Q25/Q16). Every pool entry died with the old chunk "
            "ids: re-pool on the new store before any recall reading."
        ),
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    manifest["content_hash"] = compute_content_hash(out_dir)
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def _write_json(path: Path, obj: Any) -> None:
    """Plain JSON, or gzip when the name ends ``.gz`` (mtime 0, so the bytes are reproducible)."""
    data = (json.dumps(obj, indent=0, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    if path.suffix == ".gz":
        data = gzip.compress(data, mtime=0)
    path.write_bytes(data)


def _read_json(path: Path) -> Any:
    raw = path.read_bytes()
    return json.loads(gzip.decompress(raw) if path.suffix == ".gz" else raw)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--gold-dir", type=Path, default=GOLD_DIR)
    ap.add_argument("--pool", type=Path, default=POOL)
    ap.add_argument("--manifest", type=Path, default=MANIFEST)
    ap.add_argument("--derived-root", type=Path, default=DERIVED)
    ap.add_argument("--dsn", default=None, help="read-only DSN (two bounded reads)")
    ap.add_argument("--chunks-json", type=Path, default=None, help="replay a --dump-chunks file")
    ap.add_argument("--dump-chunks", type=Path, default=None)
    ap.add_argument("--explain", action="store_true", help="print the two plans and exit")
    ap.add_argument("--out", type=Path, required=False)
    ap.add_argument(
        "--write-pack",
        type=Path,
        default=None,
        help="OI-502 WRITE mode: also write the re-keyed pack here (never over a gold dir)",
    )
    ap.add_argument("--pack-version", default="rekeyed", help="the written pack's version")
    a = ap.parse_args(argv)

    db: dict[str, Any] | None = None
    if a.dsn:
        by_path = {r["path"]: r["sha256"] for r in json.loads(a.manifest.read_text())["files"]}
        docs = {j["doc"] for q in read_jsonl(a.gold_dir / "queries.jsonl") for j in q["judgments"]}
        shas = sorted({by_path[d] for d in docs if d in by_path})
        db = db_read(a.dsn, shas, explain=a.explain)
        if a.explain:
            print(json.dumps(db, indent=1))
            return 0
        if a.dump_chunks is not None:
            _write_json(a.dump_chunks, db)
    elif a.chunks_json is not None:
        db = _read_json(a.chunks_json)
    if a.out is None:
        ap.error("--out is required unless --explain")
    reading = run(
        gold_dir=a.gold_dir,
        pool=a.pool,
        manifest=a.manifest,
        derived=a.derived_root,
        db=db,
    )
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(reading, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(reading["summary"], indent=1, ensure_ascii=False))
    if a.write_pack is not None:
        try:
            written = write_rekeyed_pack(
                reading,
                gold_dir=a.gold_dir,
                out_dir=a.write_pack,
                version=a.pack_version,
                reading_sha256=sha256_file(a.out),
            )
        except RekeyRefusal as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return 2
        print(
            f"re-keyed pack: {written['item_count']} queries, dropped "
            f"{written['rekey_dropped_by_class']} -> {a.write_pack}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
