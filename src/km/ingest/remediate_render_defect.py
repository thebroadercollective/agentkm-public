"""Render-defect census + remediation planner (Wave 6b Phase 2, Track 0.2/0.3).

THE DEFECT. Some source PDFs place a JPEG (``DCTDecode``) image whose
``/BitsPerComponent`` is 1 — a combination the PDF imaging model does not permit
(DCT is an 8-bit-per-component codec). PyMuPDF renders such a page as noise, and
the OCR stage then loops on that noise and fabricates page text: looped,
runaway, non-existent content that lands in the canonical text, chunks,
embeddings and claims. The known-affected corpus document is
``Allen-Strange-Electronic-Music.pdf`` (168/168 pages).

WHAT THIS TOOL DOES — and does NOT.

* ``--census`` (default): read-only. Scan a directory of documents and report,
  per PDF, whether it carries the defect and on how many pages. No DB, no model
  endpoints, nothing written. Safe against a directory you do not own.
* ``--plan``: the census PLUS a DB lookup. For each affected document, match it
  to its ingested row by content hash (``documents.sha256``) and report the
  fabricated state it is holding — the doc's status, and how many chunks/claims
  sit on the defect pages — so an operator can decide what to re-derive. Prints
  the re-ingestion command; it does NOT execute it.

DELIBERATELY NOT IMPLEMENTED: surgical in-place deletion / purge. This is a dev
system where a DB reset is pre-approved, so the high-value deliverable is
*identification*, not destruction. Any purge would have to route job-state
changes through the orchestrator's job machinery (never raw SQL) — out of scope
here.

DETECTION HELPER — DEDUPED (OI-60). The parse-render fix owns the canonical
``_page_has_bpc1_dct_image`` check in ``km.ingest.parse``; it now exists and is
authoritative. :func:`page_has_render_defect` is a thin ``bool`` wrapper that
DELEGATES to it (via the ``parse`` module reference, so the two can never diverge
on what "this page is defective" means). The former local xref-dict copy is gone.
Basis: a 4,030-page differential over the whole corpus found ZERO disagreements
between the two implementations, so this collapse is behaviour-identical.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

import fitz  # PyMuPDF
from sqlalchemy import text as sqltext
from sqlalchemy.engine import Connection

from km.common.config import load_config
from km.common.db import get_engine
from km.ingest import parse
from km.ingest.ocr import NO_TEXT_SENTINEL
from km.ingest.pagetext import PageText


def page_has_render_defect(pdf: fitz.Document, page: fitz.Page) -> bool:
    """True iff a placed image on ``page`` is DCTDecode-encoded at bpc=1.

    Thin wrapper over the canonical ``km.ingest.parse._page_has_bpc1_dct_image``
    (called through the module so a test/monkeypatch of the canonical helper is
    observed here — proving there is no second implementation). An ordinary JPEG is
    bpc=8 and a 1-bit CCITT/JBIG2 scan is not DCTDecode, so neither is a false
    positive.
    """
    return parse._page_has_bpc1_dct_image(pdf, page) is not None


@dataclass
class DocDefectReport:
    """One PDF's measured render-defect state (read-only census output)."""

    path: str  # absolute path, as scanned
    pages: int
    defect_pages: list[int] = field(default_factory=list)  # 1-based page numbers
    note: str = ""

    @property
    def affected(self) -> bool:
        return bool(self.defect_pages)

    @property
    def defect_page_count(self) -> int:
        return len(self.defect_pages)


@dataclass
class RemediationItem:
    """An affected document paired with the ingested state it is holding."""

    report: DocDefectReport
    sha256: str
    ingested: bool
    doc_id: object | None = None  # uuid.UUID when ingested
    filename: str | None = None
    status: str | None = None
    db_page_count: int | None = None
    affected_chunks: int = 0
    affected_claims: int = 0

    @property
    def path(self) -> str:
        return self.report.path

    @property
    def defect_page_count(self) -> int:
        return self.report.defect_page_count


def scan_pdf(path: Path) -> DocDefectReport:
    """Scan one PDF for the render defect. Never raises on a bad file — a PDF that
    will not open is reported with a note and zero defect pages (it is a
    different problem, not this one)."""
    path = Path(path)
    try:
        with fitz.open(str(path)) as pdf:
            pages = pdf.page_count
            defect = [i + 1 for i in range(pages) if page_has_render_defect(pdf, pdf[i])]
        return DocDefectReport(path=str(path), pages=pages, defect_pages=defect)
    except Exception as exc:  # noqa: BLE001 — a census must survive one bad file
        return DocDefectReport(path=str(path), pages=0, note=f"unreadable: {str(exc)[:120]}")


def run_census(root: Path) -> list[DocDefectReport]:
    """Scan every ``.pdf`` under ``root`` (recursively). Non-PDF formats cannot
    carry this defect (DCTDecode is a PDF image filter) and are not scanned."""
    root = Path(root)
    return [
        scan_pdf(p)
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.name.startswith(".") and p.suffix.lower() == ".pdf"
    ]


def file_sha256(path: Path | str) -> str:
    """Content hash matching intake's ``documents.sha256`` (streamed, 1 MiB
    chunks — the same accumulation ``stage_raw`` uses)."""
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while block := fh.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def _lookup_ingested(conn: Connection, sha256: str):
    """The ingested row for a content hash, or None. Read-only."""
    return conn.execute(
        sqltext(
            "SELECT doc_id, filename, status, page_count FROM km.documents WHERE sha256 = :sha"
        ),
        {"sha": sha256},
    ).first()


def _count_on_pages(conn: Connection, table: str, doc_id, pages: list[int]) -> int:
    """Rows in ``km.chunks``/``km.claims`` for ``doc_id`` sitting on ``pages``.

    Claims carry no page column of their own, so they are counted through their
    chunk. ``table`` is a fixed literal from this module (never user input)."""
    if not pages:
        return 0
    if table == "chunks":
        # OI-323 / D-IMPL-272: a drop marker is not a chunk of the page's text.
        stmt = sqltext(
            "SELECT count(*) FROM km.chunks"
            " WHERE doc_id = :d AND page = ANY(:pages) AND NOT graphic_dropped"
        )
    elif table == "claims":
        stmt = sqltext(
            "SELECT count(*) FROM km.claims c JOIN km.chunks ch ON ch.chunk_id = c.chunk_id "
            "WHERE c.doc_id = :d AND ch.page = ANY(:pages)"
        )
    else:  # pragma: no cover — guard against a future typo
        raise ValueError(f"unknown table {table!r}")
    return int(conn.execute(stmt, {"d": doc_id, "pages": pages}).scalar_one())


def plan_for_report(conn: Connection, report: DocDefectReport) -> RemediationItem | None:
    """Turn one census report into a remediation item, or None if the document is
    clean. Reads the DB to see whether (and how) the affected doc was ingested."""
    if not report.affected:
        return None
    sha = file_sha256(report.path)
    row = _lookup_ingested(conn, sha)
    if row is None:
        return RemediationItem(report=report, sha256=sha, ingested=False)
    doc_id, filename, status, db_page_count = row[0], row[1], row[2], row[3]
    return RemediationItem(
        report=report,
        sha256=sha,
        ingested=True,
        doc_id=doc_id,
        filename=filename,
        status=status,
        db_page_count=db_page_count,
        affected_chunks=_count_on_pages(conn, "chunks", doc_id, report.defect_pages),
        affected_claims=_count_on_pages(conn, "claims", doc_id, report.defect_pages),
    )


def build_plan(conn: Connection, reports: list[DocDefectReport]) -> list[RemediationItem]:
    items = [plan_for_report(conn, r) for r in reports]
    return [it for it in items if it is not None]


# --- OI-60 [NO_TEXT] sentinel sweep (already-ingested remediation) ----------------------


def find_no_text_artifacts(derived_dir: Path) -> list[tuple[str, int]]:
    """(sha256, page) for every on-disk PageText whose markdown STILL contains the
    ``[NO_TEXT]`` sentinel — i.e. legacy artifacts written BEFORE the OI-60 fix routed the
    sentinel to an empty page. Read-only.

    Post-fix, an abstained page stores ``''`` and an inline-sentinel page has the sentinel
    line stripped, so a tree ingested under the fixed code returns ``[]``. This sweep is
    how an operator finds documents ingested under the OLD code that are still holding
    fabricated 9-char sentinel "content" in canonical text / chunks / claims."""
    root = Path(derived_dir) / "pagetext"
    if not root.is_dir():
        return []
    hits: list[tuple[str, int]] = []
    for shadir in sorted(root.iterdir()):
        if not shadir.is_dir():
            continue
        for jf in sorted(shadir.glob("*.json")):
            if not jf.stem.isdigit():
                continue
            try:
                pt = PageText.model_validate_json(jf.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001 — a sweep must survive one bad artifact
                continue
            if NO_TEXT_SENTINEL in pt.markdown:
                hits.append((shadir.name, pt.page))
    return sorted(hits)


def sweep_no_text_chunks(conn: Connection) -> list[tuple[object, str, int]]:
    """(doc_id, filename, chunk_count) for every ingested doc holding chunks whose text
    still contains the sentinel. Read-only. In Postgres ``LIKE`` the brackets are literal
    (no character classes), so ``%[NO_TEXT]%`` matches the exact token."""
    rows = conn.execute(
        sqltext(
            "SELECT d.doc_id, d.filename, count(*) AS n FROM km.chunks c"
            " JOIN km.documents d USING (doc_id)"
            " WHERE c.text LIKE '%[NO_TEXT]%' GROUP BY 1, 2 ORDER BY 3 DESC"
        )
    ).all()
    return [(r[0], r[1], int(r[2])) for r in rows]


def _print_no_text_sweep(
    artifacts: list[tuple[str, int]], chunk_rows: list[tuple[object, str, int]]
) -> None:
    print("\n[NO_TEXT] sentinel sweep (OI-60 — already-ingested remediation)\n")
    print(f"  poisoned PageText artifacts   {len(artifacts)}")
    print(f"  docs holding sentinel chunks  {len(chunk_rows)}")
    if not artifacts and not chunk_rows:
        print("\n  CLEAN — no PageText artifact or chunk carries the sentinel.\n")
        return
    if artifacts:
        by_sha: dict[str, list[int]] = {}
        for sha, page in artifacts:
            by_sha.setdefault(sha, []).append(page)
        print("\n  poisoned artifacts (sha256 → pages):")
        for sha, pages in by_sha.items():
            print(f"    {sha[:16]}…  pages {sorted(pages)}")
    if chunk_rows:
        print("\n  documents holding sentinel-bearing chunks:")
        for doc_id, filename, n in chunk_rows:
            print(f"    {doc_id}  {filename}  ({n} chunks)")
    print(
        "\n  REMEDIATION (printed, NEVER executed — route through the orchestrator):\n"
        "  These artifacts predate the OI-60 fix. Re-enqueue an `ocr` job per affected doc\n"
        "  with the sentinel pages and a fresh rerun nonce, e.g. in a psql-adjacent Python\n"
        "  shell inside the stage's job machinery:\n"
        "      from km.orchestrator.core import enqueue\n"
        "      enqueue(conn, 'ocr', doc_id=<doc_id>, payload={'pages': [<pages>], 'rerun': <n>})\n"
        "  A direct `ocr` enqueue IS sanctioned here because the payload carries the page\n"
        "  list (quarantine.rerun() forbids a BARE ocr rerun only because it lacks pages).\n"
        "  Re-transcription blanks the page under the new code, and core.enqueue propagates\n"
        "  the rerun key into the normalize/chunk/embed/extract NextJobs so job-dedupe\n"
        "  cannot suppress the re-derivation cascade. Do NOT hand-edit rows with raw SQL.\n"
    )


# --- reporting -----------------------------------------------------------------


def census_to_json(reports: list[DocDefectReport]) -> str:
    affected = [r for r in reports if r.affected]
    return json.dumps(
        {
            "documents": [
                {
                    "path": r.path,
                    "pages": r.pages,
                    "affected": r.affected,
                    "defect_page_count": r.defect_page_count,
                    "defect_pages": r.defect_pages,
                    "note": r.note,
                }
                for r in reports
            ],
            "totals": {
                "scanned": len(reports),
                "affected": len(affected),
                "affected_pages": sum(r.defect_page_count for r in affected),
            },
        },
        indent=2,
        ensure_ascii=False,
    )


def _print_census(reports: list[DocDefectReport], root: Path) -> None:
    affected = [r for r in reports if r.affected]
    print(f"\nRender-defect census (bpc=1 + DCTDecode) — {root}\n")
    print(f"  PDFs scanned     {len(reports)}")
    print(f"  affected         {len(affected)}")
    print(f"  affected pages   {sum(r.defect_page_count for r in affected)}")
    if affected:
        print("\n  document                                             pages  defect")
        for r in sorted(affected, key=lambda x: -x.defect_page_count):
            name = Path(r.path).name
            print(f"  {name[:50]:<50} {r.pages:>6} {r.defect_page_count:>7}")
    unreadable = [r for r in reports if r.note]
    if unreadable:
        print("\n  unreadable (not this defect — a separate problem):")
        for r in unreadable:
            print(f"    {Path(r.path).name}: {r.note}")
    if not affected:
        print("\n  No documents carry the render defect.")
    print("")


def _print_plan(items: list[RemediationItem], root: Path) -> None:
    print(f"\nRender-defect remediation plan — {root}\n")
    if not items:
        print("  No affected documents found; nothing to remediate.\n")
        return
    ingested = [it for it in items if it.ingested]
    print(f"  affected documents      {len(items)}")
    print(f"  already ingested        {len(ingested)}  (holding fabricated OCR output)")
    print(f"  present but not ingested {len(items) - len(ingested)}")
    for it in items:
        print(f"\n  {Path(it.path).name}")
        print(f"    sha256          {it.sha256[:16]}…")
        print(f"    defect pages    {it.defect_page_count}/{it.report.pages}")
        if it.ingested:
            print(f"    doc_id          {it.doc_id}")
            print(f"    status          {it.status}  (db page_count={it.db_page_count})")
            print(f"    fabricated      {it.affected_chunks} chunks, {it.affected_claims} claims")
            print("                    on the defect pages — these must be re-derived")
        else:
            print("    not ingested    present in the corpus but no matching documents row")
    print(
        "\n  REMEDIATION (after the parse-render fix lands):\n"
        "  Re-submitting identical bytes NO-OPS — intake dedupes on sha256 — so the\n"
        "  affected doc must first be cleared. On this dev box a DB reset is the\n"
        "  approved path; then re-ingest the fixed pipeline over:\n"
    )
    for it in items:
        print(f"    km ingest submit {it.path}")
    print(
        "\n  (Do NOT hand-edit job state with raw SQL to force a re-parse — route any\n"
        "  targeted re-run through the orchestrator's job machinery.)\n"
    )


def _default_root() -> Path:
    return Path.home() / "source/corpus-prep/documents"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="remediate-render-defect",
        description="Census / remediation planner for the bpc=1 + DCTDecode PDF render defect.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--census",
        action="store_true",
        help="(default) read-only scan: which PDFs carry the defect and on how many pages.",
    )
    mode.add_argument(
        "--plan",
        action="store_true",
        help="census + DB lookup: which ingested docs hold fabricated OCR and need re-derivation.",
    )
    mode.add_argument(
        "--no-text-sweep",
        action="store_true",
        help="(OI-60) read-only: report PageText artifacts + chunks still holding the "
        "[NO_TEXT] sentinel (legacy pre-fix ingests), and print the re-OCR recipe.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=_default_root(),
        help="directory of documents to scan (default: ~/source/corpus-prep/documents).",
    )
    parser.add_argument(
        "--json", action="store_true", help="machine-readable output (census only)."
    )
    args = parser.parse_args(argv)

    if args.no_text_sweep:
        # OI-60: read-only sentinel sweep. Uses the config's derived dir + a DB read; does
        # NOT scan --root (no PDFs involved). Nonzero exit when anything is found so it is
        # usable as a pre-walk gate.
        cfg = load_config()
        derived = Path(cfg.paths.get("derived", "/srv/km/derived"))
        artifacts = find_no_text_artifacts(derived)
        engine = get_engine()
        with engine.connect() as conn:
            chunk_rows = sweep_no_text_chunks(conn)
        _print_no_text_sweep(artifacts, chunk_rows)
        return 1 if (artifacts or chunk_rows) else 0

    root: Path = args.root
    if not root.exists():
        print(f"error: --root does not exist: {root}", file=sys.stderr)
        return 2

    reports = run_census(root)

    if args.plan:
        engine = get_engine()
        with engine.connect() as conn:
            items = build_plan(conn, reports)
        _print_plan(items, root)
        return 0

    # default: census
    if args.json:
        print(census_to_json(reports))
    else:
        _print_census(reports, root)
    # a nonzero exit when the corpus is dirty makes this usable as a gate
    return 1 if any(r.affected for r in reports) else 0


if __name__ == "__main__":  # pragma: no cover
    # load_config early so a misconfigured env fails loudly before any scanning.
    load_config()
    raise SystemExit(main())
