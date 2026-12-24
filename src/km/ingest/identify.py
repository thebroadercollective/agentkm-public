"""Identify/convert stage — format sniffing, legacy-Office conversion, EML expansion.

Wave 3a Task 6 (FR-I2; addendum M5 for the configurable code-extension set).
Pinned contract: docs/plans/wave-3a-spine-ingest.md.

Two-phase handler (review P-1): ``prepare`` sniffs the raw file (magic bytes +
extension), validates openability (PyMuPDF ``needs_pass`` → LOCKED, corrupt
PDF/zip → CORRUPT), runs the slow LibreOffice conversion to OOXML for every format of
``LEGACY_TARGETS`` (legacy DOC/XLS/PPT, OpenDocument, RTF, Apple iWork; atomic +
idempotent artifact write into ``derived/converted/``), and — for EML —
delegates header/body parsing to ``km.ingest.eml.parse_eml`` (Task 13) and writes
the body PageText. ``commit`` sets ``documents.status='processing'``, applies any
doc-scope quarantine (inline-gate contract: the job completes 'done' with the
outcome's reason_code, no next job), records ``meta.converted_path``, runs
``km.ingest.eml.commit_eml`` (attachment ``ingest_file`` calls, one txn — P-9),
and routes NextJob('parse').
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import tempfile
import uuid
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import fitz  # PyMuPDF
from sqlalchemy import text as sqltext
from sqlalchemy.engine import Connection

from km.common import soffice
from km.ingest import eml, parse
from km.ingest.gates import GateOutcome
from km.ingest.intake import HELD_META_KEY
from km.ingest.pagetext import PageText, atomic_write_bytes, write_pagetext
from km.ingest.parse import DEFAULT_CODE_EXTENSIONS
from km.ingest.quarantine import apply_quarantine, clear_coverage_region, clear_region_accept
from km.ingest.typography import bidi_strip_tally
from km.orchestrator.core import Job, NextJob, StageContext, StageResult
from km.orchestrator.registry import register

log = logging.getLogger(__name__)

# Formats converted to OOXML through headless LibreOffice before parsing (FR-I2): sniffed format → target.
# The name is historical ("legacy" Office was the first family); every key here takes the conversion route.
LEGACY_TARGETS = {
    # legacy binary Office
    "doc": "docx",
    "xls": "xlsx",
    "ppt": "pptx",
    # OpenDocument (LibreOffice / OpenOffice): package, template and flat-XML forms
    "odt": "docx",
    "ods": "xlsx",
    "odp": "pptx",
    "ott": "docx",
    "ots": "xlsx",
    "otp": "pptx",
    "fodt": "docx",
    "fods": "xlsx",
    "fodp": "pptx",
    # Rich Text Format (also the native format of macOS TextEdit)
    "rtf": "docx",
    # Apple iWork
    "pages": "docx",
    "numbers": "xlsx",
    "key": "pptx",
}
# Encrypted OOXML is stored in an OLE2 (CDF) container — when the magic says
# OLE2 but the extension says OOXML, route through conversion, which fails
# loud (CORRUPT) instead of a misleading BadZipFile path.
_OOXML_TO_LEGACY = {"docx": "doc", "xlsx": "xls", "pptx": "ppt"}
OOXML_EXTENSIONS = frozenset(_OOXML_TO_LEGACY)

OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK\x03\x04"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"
# An RTF file must begin with this group (RTF 1.9.1 spec). Checked on the LEADING bytes only, like the other
# magics: a text or code file that merely mentions the string mid-file is not rerouted.
RTF_MAGIC = b"{\\rtf"
# Apple iWork documents are packages (a ZIP archive). Their extensions are routed ONLY behind a package signature:
# `.key` is also the usual extension of a PEM private key, which must never be handed to the converter.
APPLE_FORMATS = frozenset({"pages", "numbers", "key"})

CONVERT_TIMEOUT_S = 300  # pinned (wave plan Task 6)

# RFC-822 heuristic: ≥ 2 distinct well-known headers in the LEADING header
# block (before the first blank line). One stray "From:" quote attribution in
# a text file must not reroute it to the email path.
_RFC822_KNOWN_HEADERS = frozenset(
    {
        b"from",
        b"to",
        b"cc",
        b"subject",
        b"date",
        b"received",
        b"return-path",
        b"delivered-to",
        b"message-id",
        b"mime-version",
        b"in-reply-to",
    }
)
_RFC822_NAME_RE = re.compile(rb"[!-9;-~]+\Z")  # RFC 5322 header field-name chars

# MHTML ("Save page as, Web Page Complete") — RFC 2557. Chrome/Blink is the common
# producer, but IE/Edge wrote .mht too, so the Blink-only `Snapshot-Content-Location`
# header must NOT be load-bearing.
MHTML_EXTENSIONS = frozenset({"mht", "mhtml"})
#: Sniff tokens for a raster page image — all route to parse's single `image` parser.
IMAGE_FORMATS = frozenset({"png", "jpg"})
# Headers that only a *transported message* carries. A saved page has none of them;
# this is what separates MHTML from RFC 2387 multipart/related mail (an HTML newsletter
# with inline images), which is otherwise byte-shaped the same way.
_MESSAGE_ONLY_HEADERS = frozenset({b"to", b"cc", b"received", b"delivered-to"})


class UnsupportedFormatError(ValueError):
    """No identify route for the file: an extension no route handles (intake's accepted list should
    prevent this), or an Apple extension without a package signature."""


@dataclass(frozen=True)
class DocInfo:
    """The documents-row slice identify needs (loaded in prepare, short connection)."""

    doc_id: uuid.UUID
    sha256: str
    ext: str
    source_type: str
    meta: dict
    filename: str


@dataclass
class IdentifyPrep:
    """prepare() → commit() carrier."""

    doc: DocInfo
    fmt: str
    converted_path: str | None = None  # derived-relative, e.g. "converted/<sha>.docx"
    outcome: GateOutcome | None = None  # failing LOCKED/CORRUPT outcome (doc scope)
    eml: eml.EmlParsed | None = None
    source_url: str | None = None  # mhtml: the saved page's original URL (provenance)
    held: bool = False  # a newer version no person has directed yet: the job does nothing


# --- format sniffing ---------------------------------------------------------------


def _leading_headers(head: bytes) -> dict[bytes, bytes]:
    """Lowercased field-name → unfolded value for the LEADING header block only.

    Folding matters here: Chrome writes the MHTML content-type across three lines
    (``multipart/related;\\n\\ttype="text/html";\\n\\tboundary=...``), so a naive
    per-line substring test would miss ``type="text/html"``. Same block rules as
    :func:`_looks_rfc822` — stop at the first blank line, and a leading
    continuation is not a header block (RFC 5322).
    """
    headers: dict[bytes, bytes] = {}
    current: bytes | None = None
    for line in head.splitlines():
        if line.strip() == b"":
            break
        if line[:1] in (b" ", b"\t"):
            if current is None:
                break  # cannot START with a continuation
            headers[current] += b" " + line.strip()
            continue
        name, sep, value = line.partition(b":")
        if not sep or not _RFC822_NAME_RE.match(name):
            break
        current = name.lower()
        headers[current] = value.strip()
    return headers


def _looks_mhtml(head: bytes) -> bool:
    """True for an RFC 2557 saved-page archive, False for RFC 2387 mail.

    Both are ``multipart/related; type="text/html"``. The discriminator is the
    absence of transport/recipient headers: a browser writing a page to disk has
    no To:/Cc:/Received:/Delivered-To:, while a message that reached a mailbox
    always picked up at least a Received:. Deliberately does NOT key on Blink's
    ``Snapshot-Content-Location`` — IE/Edge .mht lacks it.
    """
    headers = _leading_headers(head)
    ctype = headers.get(b"content-type", b"").lower()
    if b"multipart/related" not in ctype:
        return False
    # type=text/html, quoted or bare
    if b'type="text/html"' not in ctype and b"type=text/html" not in ctype:
        return False
    return not any(h in headers for h in _MESSAGE_ONLY_HEADERS)


def _looks_rfc822(head: bytes) -> bool:
    known: set[bytes] = set()
    seen_header = False
    for line in head.splitlines():
        if line.strip() == b"":
            break  # end of the leading header block
        if line[:1] in (b" ", b"\t"):
            if seen_header:
                continue  # folded continuation of the previous header line
            break  # RFC 5322: a message cannot START with a continuation (review T6-F2)
        name, sep, _ = line.partition(b":")
        if not sep or not _RFC822_NAME_RE.match(name):
            break  # not a header line — this is not a message header block
        seen_header = True
        if name.lower() in _RFC822_KNOWN_HEADERS:
            known.add(name.lower())
    return len(known) >= 2


def sniff_format(path: Path, ext: str, cfg: dict) -> str:
    """Format token from magic bytes first, extension second (FR-I2).

    Returns one of: pdf | doc | xls | ppt | docx | pptx | xlsx | eml | mhtml |
    html | txt | md | code | png | jpg, or one of the converted formats of
    ``LEGACY_TARGETS`` (odt | ods | odp | ott | ots | otp | fodt | fods | fodp |
    rtf | pages | numbers | key). Magic wins over a lying extension for
    PDF/OLE2/PNG/JPEG/RTF (the RTF group must be the first five bytes); an
    ext-claimed PDF without the header still routes 'pdf' (fitz
    decides corrupt vs ok — sniffing must not silently reroute it). The PDF magic
    must LEAD the file (whitespace-tolerant) — a mere `%PDF-` substring in a
    text/code doc that talks about PDFs must not reroute it (review T6-F1).

    MHTML is checked BEFORE the RFC-822 branch and the ordering is load-bearing:
    a saved page carries From:/Subject:/Date:/MIME-Version:, so it satisfies
    `_looks_rfc822` and would otherwise route 'eml' and be EML-parsed.

    An Apple extension (.pages/.numbers/.key) is routed only behind the ZIP
    package signature (or OLE2, which keeps its extension above): a `.key` is
    also a PEM private key's usual name, and it must never reach the converter.
    """
    ext = ext.lower()
    with open(path, "rb") as f:
        head = f.read(4096)
    if head[:1024].lstrip()[:5].startswith(b"%PDF"):
        return "pdf"
    if head.startswith(PNG_MAGIC):
        return "png"
    if head.startswith(JPEG_MAGIC):
        return "jpg"
    if head.startswith(RTF_MAGIC):
        # RTF named .txt would otherwise be ingested as raw control words; RTF named .doc
        # (Word writes that) lands here too. convert_legacy hands soffice a .rtf NAME.
        return "rtf"
    if head.startswith(OLE2_MAGIC):
        if ext in LEGACY_TARGETS:
            return ext
        return _OOXML_TO_LEGACY.get(ext, "doc")
    if head.startswith(ZIP_MAGIC) and ext in OOXML_EXTENSIONS:
        return ext
    # MUST precede the eml branch — see docstring.
    if ext in MHTML_EXTENSIONS or _looks_mhtml(head):
        return "mhtml"
    if ext == "eml" or _looks_rfc822(head):
        return "eml"
    if ext in APPLE_FORMATS and not head.startswith(ZIP_MAGIC):
        # OLE2 bytes under these names were routed above; anything else that is not a package is refused here.
        raise UnsupportedFormatError(
            f"no identify route for {path.name}: .{ext} without a package signature is not an Apple document"
        )
    if ext == "pdf" or ext in LEGACY_TARGETS or ext in OOXML_EXTENSIONS:
        return ext
    if ext in ("html", "htm"):
        return "html"
    if ext in ("txt", "md"):
        return ext
    code_exts = set(cfg.get("intake", {}).get("code_extensions", DEFAULT_CODE_EXTENSIONS))
    if ext in code_exts:
        return "code"
    raise UnsupportedFormatError(f"no identify route for extension {ext!r} ({path.name})")


# --- openability checks --------------------------------------------------------------


def check_pdf(path: Path) -> GateOutcome | None:
    """PyMuPDF probe: needs_pass → LOCKED; unopenable → CORRUPT; else None (ok)."""
    try:
        with fitz.open(str(path)) as pdf:
            if pdf.needs_pass:
                return GateOutcome(
                    passed=False, code="LOCKED", detail={"error": "password-protected PDF"}
                )
            _ = pdf.page_count
    except (RuntimeError, ValueError) as exc:  # fitz.FileDataError et al. subclass these
        return GateOutcome(passed=False, code="CORRUPT", detail={"error": str(exc)})
    return None


def check_png(path: Path) -> GateOutcome | None:
    """PyMuPDF probe for a scanned page image: undecodable → CORRUPT, else None.

    Without this a truncated image would surface as a bare exception in the *ocr*
    stage (retry loop, job-level noise) instead of a clean doc-level quarantine.
    """
    try:
        with fitz.open(str(path)) as img:
            if img.page_count < 1:
                return GateOutcome(
                    passed=False, code="CORRUPT", detail={"error": "image has no page"}
                )
            _ = img[0].rect
    except (RuntimeError, ValueError) as exc:
        return GateOutcome(passed=False, code="CORRUPT", detail={"error": str(exc)})
    return None


def check_mhtml(path: Path) -> GateOutcome | None:
    """A saved page with no text/html part has nothing to index → CORRUPT."""
    try:
        if parse.mhtml_source_url(path) is None:
            pass  # no URL is fine (IE/Edge .mht); only a missing html part is fatal
        msg = parse._mhtml_message(path)
        if not any(p.get_content_type() == "text/html" for p in msg.walk()):
            return GateOutcome(
                passed=False, code="CORRUPT", detail={"error": "mhtml has no text/html part"}
            )
    except (RuntimeError, ValueError) as exc:
        return GateOutcome(passed=False, code="CORRUPT", detail={"error": str(exc)})
    return None


# OLE2 directory-entry name of the encrypted-OOXML payload stream (UTF-16LE).
_ENCRYPTED_PACKAGE_UTF16 = "EncryptedPackage".encode("utf-16-le")


def ole2_has_encrypted_package(path: Path) -> bool:
    """True if the OLE2 container carries an 'EncryptedPackage' stream (UTF-16LE
    directory-entry name) — the signature of password-protected/encrypted OOXML
    (review T6-F4). Chunked scan so large files never load whole into memory."""
    overlap = len(_ENCRYPTED_PACKAGE_UTF16) - 1
    tail = b""
    with open(path, "rb") as f:
        while True:
            block = f.read(1 << 20)
            if not block:
                return False
            if _ENCRYPTED_PACKAGE_UTF16 in tail + block:
                return True
            tail = block[-overlap:]


def check_ooxml(path: Path) -> GateOutcome | None:
    """OOXML container probe: zipfile.BadZipFile (or truncated read) → CORRUPT."""
    try:
        with zipfile.ZipFile(path) as zf:
            zf.namelist()
    except (zipfile.BadZipFile, OSError) as exc:
        return GateOutcome(passed=False, code="CORRUPT", detail={"error": str(exc)})
    return None


# --- LibreOffice conversion ------------------------------------------------------------


def convert_legacy(
    raw_path: Path,
    sha256: str,
    legacy_ext: str,
    derived_dir: Path,
    timeout_s: int = CONVERT_TIMEOUT_S,
    *,
    on_isolated: Callable[[], None] | None = None,
) -> tuple[str | None, GateOutcome | None]:
    """Headless LibreOffice: a ``LEGACY_TARGETS`` format → OOXML at derived/converted/<sha>.<newext>.

    Returns (derived-relative path, None) on success, (None, CORRUPT outcome) on
    non-zero exit / missing output / timeout. Idempotent: an existing artifact is
    reused (crash-resume stays cheap). Atomic: soffice writes into a scratch dir;
    the artifact lands via temp+fsync+rename. The launcher gives every conversion
    a fresh profile directory (pool cap for this stage is 1, M23/M32).

    ``on_isolated`` (owner R-142-75) is called once when the launcher RETURNED a conversion it started inside the empty
    network namespace — proof that isolation works on this host (whatever the document's outcome) — and after a
    TIMEOUT when a namespace probe then succeeds (review r1 MINOR-1). A reused artefact and a refusal
    (``ConverterIsolationUnavailable``, raised through) never call it.
    """
    target_ext = LEGACY_TARGETS[legacy_ext]
    rel = f"converted/{sha256}.{target_ext}"
    final = Path(derived_dir) / rel
    if final.exists():
        return rel, None
    with (
        tempfile.TemporaryDirectory(prefix="km-lo-out-") as outdir,
        tempfile.TemporaryDirectory(prefix="km-lo-in-") as indir,
    ):
        src = raw_path
        if legacy_ext == "rtf" and raw_path.suffix.lower() != ".rtf":
            # LibreOffice picks its import filter from the file NAME: RTF bytes under a .txt name are
            # imported as plain text (the control words become the document). Give it a .rtf name with
            # the same stem, so the produced file name below is unchanged. A symlink, not a copy: the raw
            # store is immutable and may sit on another filesystem than the private temporary directory.
            src = Path(indir) / f"{raw_path.stem}.rtf"
            src.symlink_to(raw_path.resolve())
        try:
            # The launcher starts LibreOffice in an empty network namespace on a fresh profile directory
            # (OI-915). ConverterUnavailable — a HOST that cannot do that — is deliberately NOT caught: it
            # fails the attempt and never becomes a CORRUPT quarantine of the document. Its isolation form
            # (ConverterIsolationUnavailable) re-queues the job FREE with one admin alert (owner R-142-75).
            proc = soffice.run_convert(src, target_ext, Path(outdir), timeout_s=timeout_s)
        except subprocess.TimeoutExpired:
            # Review r1 MINOR-1: a LibreOffice timeout is a document outcome, but the conversion may be the only
            # waiting job's retry; one namespace probe (only here, only with a listener) sends the all-clear so an
            # open isolation alert does not outlive the fault with no job waiting.
            if on_isolated is not None and soffice.sandbox_fault() is None:
                on_isolated()
            return None, GateOutcome(
                passed=False,
                code="CORRUPT",
                detail={"error": f"LibreOffice conversion timed out after {timeout_s}s"},
            )
        if on_isolated is not None:
            on_isolated()
        produced = Path(outdir) / f"{raw_path.stem}.{target_ext}"
        if proc.returncode != 0 or not produced.exists():
            return None, GateOutcome(
                passed=False,
                code="CORRUPT",
                detail={
                    "error": "LibreOffice conversion failed",
                    "returncode": proc.returncode,
                    "stderr": proc.stderr.decode("utf-8", "replace")[-500:],
                },
            )
        atomic_write_bytes(final, produced.read_bytes())
    return rel, None


# --- prepare-side routing ---------------------------------------------------------------


def _raw_path(raw_dir: Path, doc: DocInfo) -> Path:
    return Path(raw_dir) / doc.sha256[:2] / f"{doc.sha256}.{doc.ext}"


def _isolation_sound(ctx: StageContext) -> None:
    """Owner R-142-75: tell the job's ``DispatchContext`` that the converter's isolation works, so R-131-1's closer
    (``km.orchestrator.core._config_clearer``) clears an open ``orchestrator.config:converter_isolation_unavailable``
    alert. A context without a job-bound client (a caller outside ``run_job``) is a no-op. Never raises."""
    try:
        config_ok = getattr(getattr(ctx.llm, "dispatch_ctx", None), "config_ok", None)
        if callable(config_ok):
            config_ok(soffice.ISOLATION_FAULT)
    except Exception as exc:  # noqa: BLE001 — an all-clear must never fail the conversion
        log.warning("identify: the isolation all-clear failed (swallowed): %s", exc)


def identify_document(doc: DocInfo, ctx: StageContext) -> IdentifyPrep:
    """Prepare-side work: sniff, validate, convert (legacy), expand (EML body)."""
    raw = _raw_path(ctx.raw_dir, doc)
    fmt = sniff_format(raw, doc.ext, ctx.config.toml)
    if fmt == "pdf":
        return IdentifyPrep(doc=doc, fmt=fmt, outcome=check_pdf(raw))
    if fmt in IMAGE_FORMATS:
        return IdentifyPrep(doc=doc, fmt=fmt, outcome=check_png(raw))
    if fmt == "mhtml":
        outcome = check_mhtml(raw)
        # The saved page's original URL is provenance the archive hands us for
        # free; parse would have to re-open the file to recover it.
        url = None if outcome else parse.mhtml_source_url(raw)
        return IdentifyPrep(doc=doc, fmt=fmt, outcome=outcome, source_url=url)
    if fmt in LEGACY_TARGETS:
        # Encrypted OOXML: OLE2 magic + OOXML extension + an 'EncryptedPackage'
        # stream → LOCKED (the remedy is a password, not re-sourcing — T6-F4).
        # Password-protected LEGACY files (no such stream) stay on the
        # conversion route, whose failure is CORRUPT per the plan's pinned
        # failure buckets (soffice's exit status cannot distinguish them).
        if doc.ext.lower() in OOXML_EXTENSIONS and ole2_has_encrypted_package(raw):
            return IdentifyPrep(
                doc=doc,
                fmt=fmt,
                outcome=GateOutcome(
                    passed=False,
                    code="LOCKED",
                    detail={"error": "password-protected Office document (encrypted OOXML)"},
                ),
            )
        rel, outcome = convert_legacy(
            raw, doc.sha256, fmt, ctx.derived_dir, on_isolated=lambda: _isolation_sound(ctx)
        )
        return IdentifyPrep(doc=doc, fmt=fmt, converted_path=rel, outcome=outcome)
    if fmt in OOXML_EXTENSIONS:
        return IdentifyPrep(doc=doc, fmt=fmt, outcome=check_ooxml(raw))
    if fmt == "eml":
        # Task 13's prepare half: header/body parse (pure). The body PageText is
        # written HERE (artifact writes are prepare-side; parse's eml branch
        # reads it instead of re-parsing — review P-9).
        #
        # OI-851 hunk H4: the mail body is normalised HERE (``eml._body_markdown``), never in the
        # parse stage, so the per-document count of the bidi controls typography deleted (Rule
        # S) is this stage's to log. UNCONDITIONAL, a clean mail logs 0 (the parse stage's line
        # has the same shape and the same reason).
        with bidi_strip_tally() as bidi_tally:
            parsed = eml.parse_eml(raw)
            write_pagetext(
                ctx.derived_dir,
                doc.sha256,
                PageText(
                    page=0,
                    source="native",
                    markdown=parsed.body_markdown,
                    quoted_spans=parsed.quoted_spans,
                ),
            )
        log.info("identify doc=%s typography: bidi_ctl=%d", doc.sha256, bidi_tally.stripped)
        return IdentifyPrep(doc=doc, fmt=fmt, eml=parsed)
    return IdentifyPrep(doc=doc, fmt=fmt)  # txt/md/html/code: parse reads the raw file


def _load_doc(doc_id: uuid.UUID) -> DocInfo:
    """Short-connection documents-row read (prepare phase; no writes)."""
    from km.common.db import get_engine

    with get_engine().connect() as conn:
        row = (
            conn.execute(
                sqltext(
                    "SELECT sha256, ext, source_type, meta, filename"
                    " FROM km.documents WHERE doc_id = :d"
                ),
                {"d": doc_id},
            )
            .mappings()
            .one()
        )
    return DocInfo(
        doc_id=doc_id,
        sha256=row["sha256"],
        ext=row["ext"],
        source_type=str(row["source_type"]),
        meta=dict(row["meta"] or {}),
        filename=row["filename"],
    )


@register("identify")
class IdentifyHandler:
    """Two-phase stage handler for `identify` (pinned StageHandler contract)."""

    def prepare(self, job: Job, ctx: StageContext) -> IdentifyPrep:
        # `Job.doc_id` is nullable for doc-less stages (sweeps); identify is doc-scoped
        # and every enqueue carries one. A NULL here is a corrupt queue row — fail loud
        # rather than read/quarantine a NULL doc.
        if job.doc_id is None:
            raise ValueError(f"identify job {job.job_id} has no doc_id")
        doc = _load_doc(job.doc_id)
        if HELD_META_KEY in doc.meta:
            # R-147-74: a held version contributes nothing until a person directs it, whoever queued this job (an
            # admin's rerun). Not even a derived file is written; the direction queues its own job.
            log.warning("identify doc=%s is a held version: nothing is done", job.doc_id)
            return IdentifyPrep(doc=doc, fmt="", held=True)
        return identify_document(doc, ctx)

    def commit(
        self, conn: Connection, job: Job, ctx: StageContext, prep: IdentifyPrep
    ) -> StageResult:
        if job.doc_id is None:  # doc-scoped stage; see prepare()
            raise ValueError(f"identify job {job.job_id} has no doc_id")
        if prep.held:
            return StageResult()  # directed meanwhile or not: this job prepared nothing
        # Lifecycle: intake → processing (owned by identify). Never resurrect an
        # admin-rejected doc; never demote a superseded one back into the pipeline
        # (supersession is human/auto-versioning territory, not identify's). A
        # QUARANTINED doc is deliberately flippable: rerun('identify') is THE
        # remedy path for a doc-scope quarantine (FR-I13), so the flip also
        # clears quarantine_code — nothing else ever does, and leaving it set
        # would strand residue like status='active' + quarantine_code='GARBLED'
        # after a successful re-run (wave-gate W-2b).
        row = conn.execute(
            sqltext(
                "UPDATE km.documents SET status = 'processing', quarantine_code = NULL"
                " WHERE doc_id = :d AND status NOT IN ('rejected', 'superseded')"
                " RETURNING doc_id"
            ),
            {"d": job.doc_id},
        ).first()
        if row is None:
            # Straggler job on a rejected/superseded doc (review T6-F3): the job
            # completes 'done' but schedules NOTHING downstream — no parse job,
            # no quarantine flip, no EML attachment expansion. The admin/
            # versioning decision wins over a late pipeline job.
            return StageResult()
        # Region-scope remedy, mirroring the quarantine_code clear above:
        # rerun('identify') re-runs the whole pipeline, so the CURRENT run's gate
        # outcomes are authoritative. Drop the doc's OPEN (still-quarantined)
        # doc_regions rows so a page that now transcribes cleanly is no longer
        # stranded retrievable=false by a stale region — parse/ocr re-assert any
        # region still bad this run (chunk lands re-inserted chunks retrievable
        # by consulting the now-current doc_regions). Force-accepted ('degraded')
        # regions are a human decision and are left untouched (invariant #3).
        conn.execute(
            sqltext("DELETE FROM km.doc_regions WHERE doc_id = :d AND status = 'quarantined'"),
            {"d": job.doc_id},
        )
        # Plan pcov (Fable branch r1 MINOR-3): the region-hold reading names rows just deleted — drop it
        # with them; the re-run's OCR commit re-decides it.
        clear_coverage_region(conn, job.doc_id)
        # OI-624 ROW 3: the region-accept carrier names rows this re-evaluation supersedes (they stay as 'degraded'
        # residue; a re-OCR that fails the page again asserts a fresh 'quarantined' row) — drop it so a residue row adds
        # no chunk boundary.
        clear_region_accept(conn, job.doc_id)
        if prep.outcome is not None and not prep.outcome.passed:
            # Inline-gate contract (M34): quarantine + job completes 'done' with
            # the reason code; no next job.
            apply_quarantine(conn, job.doc_id, prep.outcome)
            return StageResult(reason_code=prep.outcome.code)
        # Record identify's magic-byte sniff so parse routes by it, not by a
        # lying extension (PDF-as-.txt, rfc822-as-.txt) — parse's normalize_format
        # prefers meta.identified_format over doc.ext. converted_path (legacy
        # Office → OOXML) still takes precedence there.
        meta_updates: dict = {"identified_format": prep.fmt}
        if prep.converted_path:
            meta_updates["converted_path"] = prep.converted_path
        if prep.source_url:
            meta_updates["source_url"] = prep.source_url
        conn.execute(
            sqltext("UPDATE km.documents SET meta = meta || CAST(:m AS jsonb) WHERE doc_id = :d"),
            {"m": json.dumps(meta_updates), "d": job.doc_id},
        )
        if prep.eml is not None:
            # Task 13's commit half: meta/doc_date writes + attachment
            # ingest_file(conn, …) calls — same txn as this job's completion (P-9).
            eml.commit_eml(
                conn,
                {
                    "doc_id": prep.doc.doc_id,
                    "sha256": prep.doc.sha256,
                    "ext": prep.doc.ext,
                    "source_type": prep.doc.source_type,
                    "meta": prep.doc.meta,
                    "filename": prep.doc.filename,
                },
                prep.eml,
                ctx,
            )
        return StageResult(next_jobs=[NextJob(stage="parse", doc_id=job.doc_id)])
