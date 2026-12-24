"""The DRY page-equivalent count: size documents that are not in the store.

Session 142, lane rb-fa-count (corpus rebalance step M0.6, re-run at step M1.7 for every
candidate document the store does not hold yet). The store answers "how many page-equivalents
is this document" only for documents that were ingested; for a staged or freshly acquired file
the answer so far was an estimate. This tool replaces the estimate by a count: it runs the
SAME parser and the SAME chunker the ingest runs, locally, on the file as staged.

The ruled definition (owner ruling R-142-25, ``eval/reports/session-142/owner-rulings.txt``):

* a paged document counts its pages; a slide or an image is a page;
* a document with no pages (html, txt, md, docx, eml …) counts its chunk tokens / 800.

"Paged" is decided exactly as the store decides it: the parser's ``page_count`` is what the
parse stage writes to ``documents.page_count``, and the rebalance recomputation reads that
column first and falls back to the chunk tokens only when it is NULL.

How it stays the ingest's own count: it composes the PREPARE halves of the ingest's stages
(``identify_document``, ``parse_document``, normalize's canonical build, langdetect's
``analyze_document``, chunk's ``prepare_chunks``) on a throwaway raw/derived pair, and it
never calls a commit half. Nothing is re-implemented here except the hand-over of values
that the commit halves would have written to ``documents.meta``.

What "dry" means here — each line is a trap this tool must not walk into:

* **no database**: no engine is created and no row is read or written. The stage context
  carries no DSN, and ``prepare_chunks`` is given its region list (empty: a document that was
  never ingested has no region row) so that it reads none.
* **no model plane**: the ``ocr`` and ``figure`` stages are NOT run, and the stage context
  carries ``NO_CLIENT``. A page the parser routes to OCR is counted as a page and flagged
  (``ocr_pages``); its text is absent from the chunk tokens. A figure keeps its placeholder;
  the transcription the ``figure`` stage would add to the canonical text is absent. For a
  PAGED document neither changes the count (pages); for an UNPAGED document with figures the
  dry chunk tokens are a lower bound, which is why the table carries ``figures``.
* **no converter**: a legacy Office file (doc, xls, ppt) is named ``needs_conversion`` and
  never handed to soffice.
* **nothing left behind**: every artifact (page texts, page renders, figure clips, canonical
  text) goes to a fresh directory under ``--scratch`` that is removed after each document.
  A scratch under ``/srv/km`` is refused — the live derived tree uses the same path grammar.
  The staged file is reached through a symlink in the throwaway raw tree; it is only read.
* **a file that cannot be counted is a row, never a gap**: missing, wrong hash, unparseable,
  unsupported — each is in the table with its key, its hash and its status, and is listed in
  the summary's ``not_ok``; the exit status is 1 when there is any.
* **a document the ingest would stop at parse is named, not sized by a count the store would
  never hold**: status ``parse_gate:<code>``. Its pages still count when it has pages (the
  store keeps a quarantined document's page count); with no pages it has no ``pe``. Its
  ``chunk_tokens`` column says what the chunker cuts from it all the same, for the reader.

The table carries the row key and the sha256 and NO path, file name or title.

Usage::

    PYTHONPATH=$PWD/src python eval/tools/dry_page_count.py \\
        --worklist <key, sha256, path, ext, source_type>.tsv --out <dir> --scratch <dir>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import tempfile
import tomllib
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from km.common.config import DEFAULT_TOML, REPO_ROOT, Config
from km.common.lang import active as active_languages
from km.common.spanmap import write_canon
from km.ingest import identify as identify_mod
from km.ingest import parse as parse_mod
from km.ingest.chunk import ChunkDocInfo, ChunkPrep, prepare_chunks
from km.ingest.gates import GateOutcome, split_deferred_coverage
from km.ingest.identify import LEGACY_TARGETS, OOXML_EXTENSIONS, ole2_has_encrypted_package
from km.ingest.langdetect import analyze_document
from km.ingest.normalize import (
    DocRow,
    _existing_figures,
    _frontmatter,
    build_canonical,
    map_quoted_spans,
)
from km.ingest.pagetext import read_pagetexts
from km.orchestrator.core import NO_CLIENT, StageContext

#: Chunk tokens per page-equivalent for a document with no pages (owner ruling R-142-25).
PE_TOKENS = 800

#: The live artifact tree. A scratch at or under it is refused: the parser writes
#: ``pages/<sha>/`` and ``pagetext/<sha>/`` in the grammar the live tree uses.
_LIVE_ROOT = Path("/srv/km")

_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_WORKLIST_HEADER = ("key", "sha256", "path", "ext", "source_type")

#: The table's columns. No path, no file name, no title — the row key and the hash only.
TABLE_COLUMNS = (
    "key",
    "sha256",
    "ext",
    "format",
    "source_type",
    "status",
    "pages",
    "ocr_pages",
    "reversed_pages",
    "chunks",
    "chunk_tokens",
    "visual_chunks",
    "figures",
    "graphics_dropped",
    "eml_attachments",
    "gate_codes",
    "language",
    "pe_800",
)

TABLE_NAME = "dry-page-count.tsv"
SUMMARY_NAME = "dry-page-count.summary.json"


@dataclass(frozen=True)
class WorkRow:
    """One document to count: its row key, its declared hash and where the file is staged."""

    key: str
    sha256: str
    path: Path
    ext: str
    source_type: str


@dataclass(frozen=True)
class DryCount:
    """One document's dry count. ``pe`` is ``None`` when the document could not be sized."""

    key: str
    sha256: str
    ext: str
    fmt: str  # identify's format token (pdf, html, txt, md, docx, …); the ext when unsniffed
    source_type: str
    status: str  # "ok", or why the document is not (fully) counted
    pages: int | None = None  # the parser's page_count: None for a format with no pages
    ocr_pages: int = 0  # pages the parser routes to OCR (counted as pages; no OCR call made)
    reversed_pages: int = 0  # of those, the pages routed on reversed right-to-left text
    chunks: int = 0
    chunk_tokens: int = 0  # the sum of every chunk draft's token_count (BGE-M3, as stored)
    visual_chunks: int = 0
    figures: int = 0  # exported figures: their transcriptions are NOT in chunk_tokens
    graphics_dropped: int = 0
    #: Attachments of an email. The ingest makes each a document of its own; none is in this
    #: row's count, and none is on the worklist unless its own row is.
    eml_attachments: int = 0
    gate_codes: tuple[str, ...] = ()  # parse-time gate codes the ingest would record
    language: str = ""  # the document label of the langdetect rule, over the DRY text
    pe: float | None = None


def page_equivalents(pages: int | None, chunk_tokens: int) -> float:
    """The ruled page-equivalent (R-142-25): the pages of a paged document, else tokens / 800."""
    if pages is not None:
        return float(pages)
    return chunk_tokens / PE_TOKENS


# --- one document -------------------------------------------------------------------------


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _refuse_live_scratch(scratch: Path) -> None:
    resolved = scratch.resolve()
    if resolved == _LIVE_ROOT or resolved.is_relative_to(_LIVE_ROOT):
        raise ValueError(
            f"the scratch directory {scratch} is at or under /srv/km: the dry count writes "
            "page and figure artifacts in the live tree's path grammar and must never share it"
        )


def _ext(row: WorkRow) -> str:
    """The extension in the one form the stages are handed here: lower case, no leading dot."""
    return row.ext.lower().lstrip(".")


def _gate_codes(failed: Sequence[GateOutcome], deferred: GateOutcome | None) -> tuple[str, ...]:
    codes = {f"{o.code}" if o.pages is None else f"{o.code}:region" for o in failed if o.code}
    if deferred is not None and deferred.code:
        codes.add(f"{deferred.code}:deferred")  # held for the figure stage, which is not run
    return tuple(sorted(codes))


def _reversed_pages(text_layer: dict | None) -> int:
    """Pages the PDF parser sent to OCR because their right-to-left text reads reversed."""
    if not text_layer:
        return 0
    routed = text_layer.get("ocr_routed_pages")
    return len(routed) if isinstance(routed, list) else 0


def _stage_context(cfg: dict, root: Path) -> StageContext:
    """A context no stage can reach a database or a model through: no DSN, no client."""
    derived, raw = root / "derived", root / "raw"
    derived.mkdir()
    raw.mkdir()
    config = Config(database_url=None, llm_base_url=None, llm_api_key=None, paths={}, toml=cfg)
    return StageContext(
        config=config, llm=NO_CLIENT, derived_dir=derived, raw_dir=raw, heartbeat=lambda: None
    )


def _chunk_dry(
    row: WorkRow, meta: dict, pages: int | None, ctx: StageContext
) -> tuple[ChunkPrep | None, str]:
    """normalize -> langdetect -> chunk over the page texts the parse wrote, each through the
    stage's own prepare-side code. ``(None, "")`` when the document has no native text."""
    derived = Path(ctx.derived_dir)
    cfg = ctx.config.toml
    ext = _ext(row)
    pagetexts = read_pagetexts(derived, row.sha256)
    # normalize (its prepare half, minus the page-set completeness check: the OCR pages of a
    # dry run are absent on purpose).
    text, spanmap, figures = build_canonical(pagetexts, sha256=row.sha256)
    if not text.strip():
        return None, ""
    write_canon(derived, row.sha256, text, spanmap)
    doc_row = DocRow(
        doc_id=uuid.uuid5(uuid.NAMESPACE_OID, row.sha256),
        sha256=row.sha256,
        page_count=pages,
        source_type=row.source_type,
        identified_format=str(meta.get("identified_format") or ""),
        ext=ext,
    )
    fm_spans, _rollup = _frontmatter(pagetexts, spanmap, text, doc_row, ctx)
    kept = _existing_figures(figures, derived, row.sha256)
    # langdetect (its prepare half).
    labelled = analyze_document(row.sha256, derived, cfg, figures=kept)
    # chunk (its prepare half). What normalize and langdetect commit to documents.meta:
    chunk_meta = {
        **meta,
        "figures": labelled.figures if labelled.figures is not None else kept,
        "quoted_spans_canonical": map_quoted_spans(pagetexts, spanmap),
        "frontmatter_spans_canonical": fm_spans,
        "figure_text_spans": [],  # the figure stage did not run
        "paragraph_langs": labelled.paragraph_langs,
        "paragraph_context": labelled.paragraph_context,
    }
    info = ChunkDocInfo(
        doc_id=doc_row.doc_id,
        sha256=row.sha256,
        source_type=row.source_type,
        language=labelled.doc_language,
        meta=chunk_meta,
        page_count=pages,
        ext=ext,
    )
    # regions=[]: a document that was never ingested has no region row, and passing the list
    # is what keeps prepare_chunks from opening a connection to read one.
    return prepare_chunks(info, ctx, regions=[]), labelled.doc_language


def _count_in(row: WorkRow, cfg: dict, root: Path) -> DryCount:
    ext = _ext(row)
    base = DryCount(
        key=row.key,
        sha256=row.sha256,
        ext=ext,
        fmt=ext,
        source_type=row.source_type,
        status="ok",
    )

    def result(status: str, **fields: Any) -> DryCount:
        return DryCount(**{**base.__dict__, **fields, "status": status})

    if not row.path.is_file():
        return result("missing")
    if _file_sha256(row.path) != row.sha256:
        return result("sha_mismatch")
    try:
        fmt = identify_mod.sniff_format(row.path, ext, cfg)
    except identify_mod.UnsupportedFormatError:
        return result("unsupported_format")
    if fmt in LEGACY_TARGETS:
        # identify would hand this file to soffice. The dry count starts no converter.
        if ext in OOXML_EXTENSIONS and ole2_has_encrypted_package(row.path):
            return result("identify:LOCKED", fmt=fmt)
        return result("needs_conversion", fmt=fmt)

    ctx = _stage_context(cfg, root)
    raw = Path(ctx.raw_dir) / row.sha256[:2] / f"{row.sha256}.{ext}"
    raw.parent.mkdir(parents=True)
    raw.symlink_to(row.path.resolve())  # the stages read the file where the raw tree names it
    doc_id = uuid.uuid5(uuid.NAMESPACE_OID, row.sha256)
    filename = f"{row.sha256}.{ext}"
    try:
        identified = identify_mod.identify_document(
            identify_mod.DocInfo(doc_id, row.sha256, ext, row.source_type, {}, filename), ctx
        )
        if identified.outcome is not None and not identified.outcome.passed:
            return result(f"identify:{identified.outcome.code}", fmt=fmt)
        # What identify's commit writes to documents.meta, and parse then routes by.
        meta: dict = {"identified_format": identified.fmt}
        parsed = parse_mod.parse_document(
            parse_mod.DocInfo(doc_id, row.sha256, ext, row.source_type, meta, filename), ctx
        )
    except (identify_mod.UnsupportedFormatError, parse_mod.UnsupportedFormatError):
        return result("unsupported_format", fmt=fmt)
    except Exception as exc:  # a file the ingest's parser fails on too: a row, not a gap
        return result(f"parse_error:{type(exc).__name__}", fmt=fmt)

    pages = parsed.page_count
    failed, deferred = split_deferred_coverage(
        [o for o in parsed.outcomes if not o.passed], parsed.figure_pages
    )
    pagetexts = read_pagetexts(Path(ctx.derived_dir), row.sha256)
    counted: dict[str, Any] = {
        "fmt": fmt,
        "pages": pages,
        "ocr_pages": len(parsed.ocr_pages),
        "reversed_pages": _reversed_pages(parsed.text_layer),
        "figures": sum(len(pt.figures) for pt in pagetexts),
        "graphics_dropped": len(parsed.drops),
        "eml_attachments": len(identified.eml.attachments) if identified.eml is not None else 0,
        "gate_codes": _gate_codes(failed, deferred),
    }
    try:
        prep, language = _chunk_dry(row, meta, pages, ctx)
    except Exception as exc:
        return result(
            f"chunk_error:{type(exc).__name__}",
            **counted,
            pe=float(pages) if pages is not None else None,
        )
    drafts = prep.drafts if prep is not None else []
    tokens = sum(d.token_count for d in drafts)
    counted.update(
        chunks=len(drafts),
        chunk_tokens=tokens,
        visual_chunks=sum(1 for d in drafts if d.kind == "visual"),
        language=language,
    )
    paged_pe = float(pages) if pages is not None else None
    if failed:
        # The ingest stops this document at parse (its commit quarantines and enqueues nothing).
        doc_scope = [o for o in failed if o.pages is None]
        code = (doc_scope[-1] if doc_scope else failed[-1]).code
        return result(f"parse_gate:{code}", **counted, pe=paged_pe)
    if prep is not None and prep.too_long is not None:
        # The ingest quarantines this document at chunk (CHUNK_TOO_LONG): no chunk is stored.
        return result("chunk_too_long", **counted, pe=paged_pe)
    if pages is None and not drafts:
        return result("empty", **counted, pe=0.0)  # no pages and no text: it sizes to nothing
    return result("ok", **counted, pe=page_equivalents(pages, tokens))


def count_file(row: WorkRow, cfg: dict, scratch: Path) -> DryCount:
    """The dry count of ONE document. Everything it writes lives in a fresh directory under
    ``scratch`` that is removed before this returns, whatever happened."""
    _refuse_live_scratch(scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="dry-", dir=scratch))
    try:
        return _count_in(row, cfg, root)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def run(rows: Sequence[WorkRow], cfg: dict, scratch: Path, *, progress: bool = False) -> list:
    """Count every row, in key order. A row that cannot be counted is returned all the same."""
    counts: list[DryCount] = []
    ordered = sorted(rows, key=lambda r: r.key)
    for i, row in enumerate(ordered, start=1):
        got = count_file(row, cfg, scratch)
        counts.append(got)
        if progress:
            pe = "" if got.pe is None else f"{got.pe:.2f}"
            print(
                f"[{i}/{len(ordered)}] {got.key} {got.fmt} {got.status} pe={pe}",
                file=sys.stderr,
                flush=True,
            )
    return counts


# --- the table and the summary --------------------------------------------------------------


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.2f}"
    if isinstance(value, tuple):
        return ";".join(str(v) for v in value)
    return str(value)


def table_lines(counts: Sequence[DryCount]) -> list[str]:
    """The table: a header and one line per document, sorted by key. No path, no title."""
    lines = ["\t".join(TABLE_COLUMNS)]
    for c in sorted(counts, key=lambda c: c.key):
        cells = (
            c.key,
            c.sha256,
            c.ext,
            c.fmt,
            c.source_type,
            c.status,
            c.pages,
            c.ocr_pages,
            c.reversed_pages,
            c.chunks,
            c.chunk_tokens,
            c.visual_chunks,
            c.figures,
            c.graphics_dropped,
            c.eml_attachments,
            c.gate_codes,
            c.language,
            c.pe,
        )
        lines.append("\t".join(_cell(v) for v in cells))
    return lines


def summarize(counts: Sequence[DryCount]) -> dict[str, Any]:
    """Totals by format. A document with no ``pe`` adds nothing to a total and is in ``not_ok``;
    a document that is sized but not ``ok`` (a paged ``chunk_too_long``) is in both."""
    by_format: dict[str, dict[str, Any]] = {}
    for c in sorted(counts, key=lambda c: (c.fmt, c.key)):
        slot = by_format.setdefault(
            c.fmt,
            {
                "documents": 0,
                "sized": 0,
                "pages": 0,
                "ocr_pages": 0,
                "reversed_pages": 0,
                "chunks": 0,
                "chunk_tokens": 0,
                "figures": 0,
                "pe": 0.0,
            },
        )
        slot["documents"] += 1
        slot["pages"] += c.pages or 0
        slot["ocr_pages"] += c.ocr_pages
        slot["reversed_pages"] += c.reversed_pages
        slot["chunks"] += c.chunks
        slot["chunk_tokens"] += c.chunk_tokens
        slot["figures"] += c.figures
        if c.pe is not None:
            slot["sized"] += 1
            slot["pe"] += c.pe
    return {
        "definition": {
            "pe_tokens": PE_TOKENS,
            "rule": "pages when the parser reports a page count (a slide or an image is a "
            "page), else the sum of chunk tokens / pe_tokens (owner ruling R-142-25)",
        },
        "documents": len(counts),
        "sized": sum(1 for c in counts if c.pe is not None),
        "pe": sum(slot["pe"] for slot in by_format.values()),
        "by_format": by_format,
        "ocr_pages": sum(c.ocr_pages for c in counts),
        "reversed_pages": sum(c.reversed_pages for c in counts),
        "documents_with_figures": sum(1 for c in counts if c.figures),
        "eml_attachments": sum(c.eml_attachments for c in counts),
        "documents_with_gate_codes": sum(1 for c in counts if c.gate_codes),
        "not_ok": [
            {"key": c.key, "sha256": c.sha256, "status": c.status}
            for c in sorted(counts, key=lambda c: c.key)
            if c.status != "ok"
        ],
    }


# --- the worklist and the command line ------------------------------------------------------


def read_worklist(path: Path) -> list[WorkRow]:
    """``key, sha256, path, ext, source_type`` (tab-separated, with that header). Refuses a
    duplicate key, a duplicate hash (one document under two keys would be counted twice), a
    hash that is not 64 hex digits and a path that is not absolute."""
    lines = path.read_text(encoding="utf-8").split("\n")
    if tuple(lines[0].split("\t")) != _WORKLIST_HEADER:
        raise ValueError(f"worklist header must be {_WORKLIST_HEADER}, got {lines[0]!r}")
    rows: list[WorkRow] = []
    seen: set[str] = set()
    hashes: set[str] = set()
    for n, line in enumerate(lines[1:], start=2):
        if not line.strip():
            continue
        cells = line.split("\t")
        if len(cells) != len(_WORKLIST_HEADER):
            raise ValueError(f"worklist line {n}: {len(cells)} cells, expected 5")
        key, sha256, raw_path, ext, source_type = cells
        if not key or key in seen:
            raise ValueError(f"worklist line {n}: empty or duplicate key {key!r}")
        if not _SHA_RE.match(sha256):
            raise ValueError(f"worklist line {n}: sha256 is not 64 lowercase hex digits")
        if sha256 in hashes:
            raise ValueError(f"worklist line {n}: duplicate sha256 (the document of {key!r})")
        if not Path(raw_path).is_absolute():
            raise ValueError(f"worklist line {n}: the path of {key!r} is not absolute")
        seen.add(key)
        hashes.add(sha256)
        rows.append(WorkRow(key, sha256, Path(raw_path), ext, source_type))
    return rows


def _config_stamp(toml_path: Path, cfg: dict) -> dict[str, Any]:
    """What the count depended on, by hash and by value — never by path."""
    chunk_cfg = cfg.get("chunk", {})
    stamp: dict[str, Any] = {
        "toml_sha256": _file_sha256(toml_path),
        "chunk": {k: chunk_cfg[k] for k in sorted(chunk_cfg) if k != "tokenizer_path"},
        "languages_active": sorted(active_languages(cfg)),
    }
    tok_rel = str(chunk_cfg.get("tokenizer_path", ""))
    if tok_rel:
        tok_path = Path(tok_rel)
        if not tok_path.is_absolute():
            tok_path = REPO_ROOT / tok_path  # where get_tokenizer resolves it
        if tok_path.is_file():
            stamp["tokenizer_sha256"] = _file_sha256(tok_path)
    return stamp


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--worklist", type=Path, required=True, help="key/sha256/path/ext/source_type")
    ap.add_argument("--out", type=Path, required=True, help="directory for the table + summary")
    ap.add_argument("--scratch", type=Path, required=True, help="throwaway directory (emptied)")
    ap.add_argument("--toml", type=Path, default=DEFAULT_TOML, help="km.toml to chunk under")
    args = ap.parse_args(argv)

    # Output paths are resolved BEFORE any work, and an existing output is never overwritten.
    out_dir = args.out.resolve()
    table_path, summary_path = out_dir / TABLE_NAME, out_dir / SUMMARY_NAME
    for existing in (table_path, summary_path):
        if existing.exists():
            print(f"REFUSE: {existing.name} already exists in --out", file=sys.stderr)
            return 2
    try:
        _refuse_live_scratch(args.scratch)
        rows = read_worklist(args.worklist)
    except ValueError as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 2
    toml_path = args.toml.resolve()
    cfg = tomllib.loads(toml_path.read_text(encoding="utf-8"))

    counts = run(rows, cfg, args.scratch, progress=True)
    summary = summarize(counts)
    summary["config"] = _config_stamp(toml_path, cfg)
    out_dir.mkdir(parents=True, exist_ok=True)
    table_path.write_text("\n".join(table_lines(counts)) + "\n", encoding="utf-8")
    summary_path.write_text(
        json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(
        f"documents {summary['documents']}  sized {summary['sized']}  "
        f"pe {summary['pe']:.2f}  not ok {len(summary['not_ok'])}"
    )
    return 1 if summary["not_ok"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
