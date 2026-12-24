"""Normalize stage — canonical text + spanmap (addendum #2, #11; NFR-5).

Wave 3a Task 9. Pinned contract: docs/plans/wave-3a-spine-ingest.md "Task 9".

Concatenates the document's PageText markdowns in page order into the canonical
text (GFM, layout-ordered), separated by exactly ``\\n\\n`` — the separator
belongs to NO segment, so spanmap segments never overlap. Pages with EMPTY
markdown contribute no segment and no separator (SpanMap rejects empty
segments; blank/empty-transcript pages are routine — review P-6). An all-empty
document (artifacts exist, all markdowns blank) quarantines ``PARSE_COVERAGE``
rather than crashing; NO artifacts at all is an infra/upstream fault and fails
loud instead (review N9-2). Figure placeholders are recorded in meta only when
the image file exists strictly under this doc's ``derived/pages/<sha256>/``
(phantom tokens from ingested code/markdown are logged and skipped — review
N9-3; traversal/absolute/symlink-escape paths likewise — wave-gate W-1).

Two-phase handler (review P-1): ``prepare`` reads PageTexts, builds the
canonical text + spanmap, and writes both atomically via the Wave-0
``write_canon`` helper (idempotent, byte-stable — the same PageTexts always
produce the same bytes); ``commit`` stamps ``documents.canon_sha256``, stores
figure placeholders and canonical-frame EML quoted spans in ``documents.meta``
(keys ``figures``, ``quoted_spans_canonical``), and routes ``langdetect``.

EML ancestor seam (OI-12): ``quoted_spans_canonical`` is the UNION of the
PageText marker spans and ``documents.meta.quoted_spans_ancestor`` (body-
markdown-frame verbatim-quote spans written by ``commit_eml`` at identify
time — the body PageText itself is never re-written after identify's
prepare), with overlaps merged.

EML ancestor wait (OI-1190, session 147 lane s147-emlorder): the identify-time
pass never fires within one submit (no ancestor has its canon yet when the
replies are identified), so for an identified e-mail with an In-Reply-To the
pass runs HERE too, in prepare, before ``write_canon`` and before any chunk of
the reply exists (chunks and claims are made once: no rerun). The ancestor's
state (``km.ingest.eml.read_ancestor``) decides:

* ready (its canon exists): ``verbatim_quoted_spans`` against the page-0 body,
  UNIONED with identify's spans and stored back in ``quoted_spans_ancestor``;
* unready / pending identify: the job WRITES NOTHING and re-queues a normalize
  of the same document ``[ingest].eml_ancestor_wait_delay_s`` later (a new
  job row at attempts 0 — not a retry, no charge), up to
  ``[ingest].eml_ancestor_wait_max`` waits (twice that when the ancestor is
  itself a reply). Past the bound it proceeds pattern-only, writes
  ``meta.ancestor_wait`` and one ``ingest.eml_ancestor_wait_expired`` row;
* absent / terminal, a non-e-mail, an e-mail without In-Reply-To: as before.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
import zlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import text as sqltext
from sqlalchemy.engine import Connection

from km.common.spanmap import Segment, SpanMap, write_canon
from km.ingest.figure_caption import census as caption_census
from km.ingest.figure_caption import figure_caption_link_enabled, link_captions
from km.ingest.figure_stage import figure_text_regions
from km.ingest.frontmatter import _format_for_frontmatter, detect_frontmatter
from km.ingest.gates import GateOutcome
from km.ingest.mdstruct import scan_markdown
from km.ingest.pagetext import PageText, pagetext_dir, read_pagetexts
from km.ingest.quarantine import apply_quarantine
from km.orchestrator.core import Job, NextJob, StageContext, StageResult
from km.orchestrator.registry import register

if TYPE_CHECKING:
    # OI-1190: imported lazily at run time (normalize keeps its import surface; eml imports the parse stack)
    from km.ingest.eml import AncestorReading

log = logging.getLogger(__name__)

# Pinned page separator (#2): exactly one blank line between consecutive
# non-empty pages; owned by no segment (a legal spanmap gap).
PAGE_SEPARATOR = "\n\n"

# Pinned figure placeholder token (Task 7 emits it as a line of exactly this
# form; the visual chunk's span = this token's span in canonical text, #11).
_FIGURE_TOKEN_RE = re.compile(r"^\[\[FIGURE ([^\]\n]+)\]\]$", re.MULTILINE)

# --- Engine-agnostic OCR degeneration backstop (OI-29) -----------------------
# A durable client-side guard on accepted OCR text, independent of vLLM's
# scheduler-side `repetition_detection` abort (which a gateway/engine upgrade
# could silently drop by dropping provider_specific_fields). It also catches
# degenerate loops the scheduler detector missed. Two trivial-CPU heuristics,
# tuned (test_ocr_runaway measures the margin) to stay SILENT on legitimately
# repetitive content — GFM separator rows, an AES S-box, a numeric sequence, an
# ABNF grammar all sit at compression ratio ≥ 0.07, while a runaway loop sits at
# ≤ 0.012; the 0.05 cut has an order-of-magnitude margin on both sides.
_DEGEN_MAX_RUN = 100  # a single char repeated ≥100× in a row → dot-leader / rule loop
_DEGEN_MIN_LEN_FOR_RATIO = 512  # below this, zlib's small-input noise is unreliable
_DEGEN_COMPRESSION_RATIO_MIN = 0.05


def _longest_run(text: str) -> int:
    """Length of the longest run of a single identical character (O(n))."""
    longest = run = 0
    prev = ""
    for ch in text:
        run = run + 1 if ch == prev else 1
        prev = ch
        if run > longest:
            longest = run
    return longest


def detect_degenerate(text: str) -> str | None:
    """Engine-agnostic OCR degeneration guard → a reason or None.

    A durable backstop for the vLLM scheduler-side ``repetition_detection``
    abort: it survives any gateway/engine upgrade that drops
    ``provider_specific_fields`` and catches loops the scheduler detector
    missed. Two heuristics, both trivial CPU:

    * ``"repetition"`` — a single character repeated ``_DEGEN_MAX_RUN`` (100) or
      more times consecutively (dot-leader / horizontal-rule runaway loops).
    * ``"low-entropy"`` — a zlib compression ratio below
      ``_DEGEN_COMPRESSION_RATIO_MIN`` (0.05) over text at least
      ``_DEGEN_MIN_LEN_FOR_RATIO`` (512) chars long; a degenerate loop is
      near-perfectly compressible (measured ≤ 0.012) while prose, GFM tables,
      numeric S-boxes and grammars are not (measured ≥ 0.07). The length floor
      keeps short legitimately-repetitive snippets from tripping zlib noise.

    Returns None on empty / short / healthy text.
    """
    if not text:
        return None
    if _longest_run(text) >= _DEGEN_MAX_RUN:
        return "repetition"
    if len(text) >= _DEGEN_MIN_LEN_FOR_RATIO:
        raw = text.encode("utf-8")
        if len(zlib.compress(raw, 6)) / len(raw) < _DEGEN_COMPRESSION_RATIO_MIN:
            return "low-entropy"
    return None


def build_canonical(
    pagetexts: list[PageText], *, sha256: str = ""
) -> tuple[str, SpanMap, list[dict]]:
    """Pure: PageTexts → (canonical text, spanmap, figure placeholder list).

    One ``Segment(canon_start, canon_end, page, raw_start=0)`` per NON-EMPTY
    page — raw offsets are offsets into that page's markdown artifact. Figures
    are located by scanning the canonical text for the pinned ``[[FIGURE …]]``
    token: ``[{"path", "canon_start", "canon_end", "page"}]``.

    ``sha256`` (optional, additive to the pinned signature) stamps the SpanMap
    with the document's raw sha so the on-disk artifact identifies its doc; the
    handler passes it, pure-function callers may omit it.
    """
    parts: list[str] = []
    segments: list[Segment] = []
    pos = 0
    for pt in sorted(pagetexts, key=lambda p: p.page):
        md = pt.markdown
        if not md:
            continue  # P-6: empty page → no segment, no separator
        if parts:
            parts.append(PAGE_SEPARATOR)
            pos += len(PAGE_SEPARATOR)
        start = pos
        pos += len(md)
        parts.append(md)
        segments.append(Segment(canon_start=start, canon_end=pos, page=pt.page, raw_start=0))
    text = "".join(parts)
    spanmap = SpanMap(sha256=sha256, segments=tuple(segments))
    figures = [
        {
            "path": m.group(1),
            "canon_start": m.start(),
            "canon_end": m.end(),
            "page": spanmap.resolve(m.start())[0],
        }
        for m in _FIGURE_TOKEN_RE.finditer(text)
    ]
    return text, spanmap, figures


def map_quoted_spans(
    pagetexts: list[PageText],
    spanmap: SpanMap,
    ancestor_spans: list[list[int]] | None = None,
) -> list[list[int]]:
    """Page-local ``quoted_spans`` (EML, offsets into the page's markdown) →
    canonical-text spans, using each page's segment base offset. Empty pages
    have no segment and can carry no spans.

    ``ancestor_spans`` (OI-12): ``documents.meta.quoted_spans_ancestor`` —
    verbatim-quote spans in the page-0 body-markdown frame, written by
    ``commit_eml`` at identify time. They are UNIONED with the PageText
    spans (overlaps merged), never overwritten.

    Spans outside ``[0, len(markdown)]`` fail loud (review N9-4): mapped
    unclamped they would silently bleed across the ``\\n\\n`` separator into
    following pages, wrongly marking those pages' chunks ``quoted=True`` and
    excluding their claims from Wave-4 extraction.
    """
    base = {seg.page: seg.canon_start for seg in spanmap.segments}
    spans: list[list[int]] = []
    for pt in pagetexts:
        for start, end in pt.quoted_spans:
            if not (0 <= start <= end <= len(pt.markdown)):
                raise ValueError(
                    f"quoted span [{start}, {end}) out of bounds for page {pt.page} "
                    f"markdown (length {len(pt.markdown)})"
                )
        if pt.page in base:
            spans.extend(
                [base[pt.page] + start, base[pt.page] + end] for start, end in pt.quoted_spans
            )
    if ancestor_spans:
        pt0 = next((pt for pt in pagetexts if pt.page == 0), None)
        if pt0 is None:
            raise ValueError(
                "quoted_spans_ancestor present but the document has no page 0 "
                "PageText (the EML body) — upstream bug"
            )
        for start, end in ancestor_spans:
            if not (0 <= start <= end <= len(pt0.markdown)):
                raise ValueError(
                    f"ancestor quoted span [{start}, {end}) out of bounds for the "
                    f"page 0 body markdown (length {len(pt0.markdown)})"
                )
        if pt0.page in base:
            spans.extend([base[0] + start, base[0] + end] for start, end in ancestor_spans)
    # merge overlaps (marker spans routinely contain the verbatim spans)
    merged: list[list[int]] = []
    for span in sorted(spans):
        if merged and span[0] <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], span[1])
        else:
            merged.append(list(span))
    return merged


def _frontmatter(
    pagetexts: list[PageText], spanmap: SpanMap, canonical: str, doc: DocRow, ctx: StageContext
) -> tuple[list[list[int]], dict]:
    """OI-76: detect front-matter spans + build the per-doc rollup. Deterministic —
    a re-ingest reproduces it byte-for-byte (invariant: discoverable, attributable).
    Written into ``documents.meta`` in commit alongside ``quoted_spans_canonical``;
    ``chunk_count`` is 0 here (the chunk stage fills it in its own txn)."""
    fm_cfg = (ctx.config.toml.get("extraction", {}) or {}).get("frontmatter", {}) or {}
    # Detection branches on the real FORMAT token (identify's meta.identified_format,
    # ext fallback), NOT documents.source_type (the content-class enum) — passing the
    # enum was the OI-76 wiring bug: a born-digital 'standard' PDF is never 'pdf'.
    doc_format = _format_for_frontmatter(doc.identified_format, doc.ext)
    result = detect_frontmatter(pagetexts, spanmap, doc_format, doc.language, fm_cfg)
    spans = [[s, e] for s, e in result.spans]
    coverage = sum(e - s for s, e in result.spans) / len(canonical) if canonical else 0.0
    rollup = {
        "span_count": len(spans),
        "char_coverage": coverage,
        "chunk_count": 0,
        "detectors_fired": result.detectors,
        "skipped": False,
        "rule_version": str(fm_cfg.get("rule_version", "")) if isinstance(fm_cfg, dict) else "",
    }
    return spans, rollup


@dataclass(frozen=True)
class DocRow:
    """The documents-row slice normalize needs (loaded in prepare)."""

    doc_id: uuid.UUID
    sha256: str
    # meta.quoted_spans_ancestor — EML ancestor-verbatim spans in the page-0
    # body-markdown frame, written by commit_eml at identify time (OI-12).
    quoted_spans_ancestor: list[list[int]] = field(default_factory=list)
    # documents.page_count — total pages for paginated formats, NULL for page-0
    # formats. Feeds the OI-34 belt-and-braces completeness re-check below.
    page_count: int | None = None
    #: ``documents.meta.ocr_pending`` holds pages whose OCR this parse pass still waits for
    ocr_pending: bool = False
    # OI-76 front-matter detection inputs. `language` is often still 'und' here
    # (langdetect runs AFTER normalize) — detection is language-agnostic, so this
    # is advisory only. `source_type` is the content-class enum and is NOT used for
    # front-matter format branching (that was the OI-76 wiring bug); detection uses
    # `identified_format` (identify's magic-byte sniff, in documents.meta) with `ext`
    # as fallback, mapped via frontmatter._format_for_frontmatter.
    source_type: str = ""
    language: str = "und"
    identified_format: str = ""
    ext: str = ""
    # OI-1190: meta.headers.in_reply_to, written by commit_eml at identify ('' when absent). Non-empty on an
    # identified e-mail = the reply's normalize reads its ancestor (the ancestor wait); every other document skips it.
    in_reply_to: str = ""


# --- OI-1190: the e-mail ancestor wait (km.toml [ingest], km.toml-only like figure_caption_link) ---------------------

ANCESTOR_WAIT_SECTION = "ingest"
ANCESTOR_WAIT_DELAY_KEY = "eml_ancestor_wait_delay_s"
ANCESTOR_WAIT_MAX_KEY = "eml_ancestor_wait_max"
#: The defaults when km.toml carries no key (the shipped km.toml states both; its comment carries the sizing).
DEFAULT_ANCESTOR_WAIT_DELAY_S = 300.0
DEFAULT_ANCESTOR_WAIT_MAX = 36
#: The payload keys of a waiting normalize job: the waits already made, and when the first one began (ISO UTC,
#: microseconds). The two make every wait's payload distinct, so the (stage, doc_id, md5(payload)) dedupe never
#: swallows one (a swallowed delayed job raises ``core.DeferredRequeueLost``).
WAIT_COUNT_KEY = "ancestor_wait"
WAIT_SINCE_KEY = "ancestor_wait_since"
#: The per-document record of a wait (documents.meta), written only when a wait was made or the bound was reached.
ANCESTOR_WAIT_META_KEY = "ancestor_wait"
#: The registered degradation class written when the bound is reached (km.common.degradations.registry).
ANCESTOR_WAIT_EXPIRED_CLASS = "ingest.eml_ancestor_wait_expired"


def ancestor_wait_config(toml: dict) -> tuple[float, int]:
    """``(delay seconds, maximum waits)`` from ``[ingest]``. Absent = the defaults; a wrong type or range raises
    ``ValueError`` (the stage fails loudly: the ``[ingest].figure_caption_link`` posture). ``maximum waits`` 0 = never
    wait (the pass still runs whenever the ancestor's canon is already there)."""
    section = toml.get(ANCESTOR_WAIT_SECTION)
    if not isinstance(section, dict):
        section = {}
    delay = section.get(ANCESTOR_WAIT_DELAY_KEY, DEFAULT_ANCESTOR_WAIT_DELAY_S)
    max_waits = section.get(ANCESTOR_WAIT_MAX_KEY, DEFAULT_ANCESTOR_WAIT_MAX)
    if isinstance(delay, bool) or not isinstance(delay, int | float) or not delay > 0:
        raise ValueError(f"[ingest].{ANCESTOR_WAIT_DELAY_KEY} must be a number > 0, got {delay!r}")
    if isinstance(max_waits, bool) or not isinstance(max_waits, int) or max_waits < 0:
        raise ValueError(
            f"[ingest].{ANCESTOR_WAIT_MAX_KEY} must be an integer >= 0, got {max_waits!r}"
        )
    return float(delay), max_waits


def _waits_made(job: Job) -> tuple[int, str | None]:
    """``(waits already made, ISO start of the first)`` from the job payload; ``(0, None)`` for a first normalize."""
    payload = job.payload if isinstance(job.payload, dict) else {}
    k = payload.get(WAIT_COUNT_KEY, 0)
    if isinstance(k, bool) or not isinstance(k, int) or k < 0:
        raise ValueError(
            f"normalize job {job.job_id}: payload {WAIT_COUNT_KEY!r} is not a count: {k!r}"
        )
    since = payload.get(WAIT_SINCE_KEY)
    return k, since if isinstance(since, str) else None


@dataclass(frozen=True)
class AncestorDefer:
    """prepare() decided to WAIT: commit re-queues this normalize (``payload``) ``delay_s`` later and writes nothing."""

    payload: dict
    delay_s: float


@dataclass(frozen=True)
class AncestorOutcome:
    """prepare() ran the e-mail ancestor pass (an identified e-mail with an In-Reply-To) and did not wait."""

    #: The ancestor was ready: the union of identify's spans and this pass's, stored back in quoted_spans_ancestor.
    ancestor_spans: list[list[int]] | None
    #: documents.meta.ancestor_wait, or None when no wait was made and the bound was not reached (no key written;
    #: a stale one from an earlier normalize of the document is removed).
    wait_record: dict | None
    #: The bound was reached: commit writes one ANCESTOR_WAIT_EXPIRED_CLASS row.
    expired: bool = False


@dataclass(frozen=True)
class NormalizePrep:
    """prepare() → commit() carrier."""

    empty: bool  # all-empty document → PARSE_COVERAGE quarantine (P-6)
    canon_sha256: str | None  # sha256 of the canonical text; None when empty
    figures: list[dict] = field(default_factory=list)
    quoted_spans_canonical: list[list[int]] = field(default_factory=list)
    # OI-76: canonical front-matter spans + the per-doc rollup (chunk_count is 0
    # here — the chunk stage fills it in a later txn).
    frontmatter_spans_canonical: list[list[int]] = field(default_factory=list)
    frontmatter_rollup: dict = field(default_factory=dict)
    # A8 / L2 (design §4.2): canonical spans of the ``figure-text`` fence BODIES — the regions
    # of canonical text that are MACHINE-DERIVED from a figure. Written into
    # ``documents.meta.figure_text_spans`` exactly like ``frontmatter_spans_canonical``, so
    # every derived region is queryable rather than only visible in the fence label.
    figure_text_spans_canonical: list[list[int]] = field(default_factory=list)
    # OI-254 Layer 1 (owner R-136-95): the report-only census of the figure-to-HUMAN-caption span
    # links minted into ``figures[i]["human_caption"]``. ``None`` = the switch
    # ``[ingest].figure_caption_link`` is off, and then commit writes exactly today's meta patch.
    figure_caption_links: dict | None = None
    # OI-1190: set = WAIT (nothing else in this prep is used; commit writes nothing and re-queues).
    defer: AncestorDefer | None = None
    # OI-1190: set only for an identified e-mail with an In-Reply-To that did not wait; None = today's patch.
    ancestor: AncestorOutcome | None = None


def _figure_captions(pagetexts: list[PageText]) -> dict[str, str]:
    """A8 / L2: figure PATH -> the DESCRIPTION half the ``figure`` stage minted.

    ``documents.meta.figures[].caption`` is the key ``embed`` reads and — before A8 — the key
    NOBODY wrote (``_existing_figures`` wrote ``{path, canon_start, canon_end, page}`` and
    nothing else, so design Rev 1's §4.2 read a key nobody set). This is its writer.
    """
    captions: dict[str, str] = {}
    for pt in pagetexts:
        for path, ft in pt.figure_text.items():
            if ft.description:
                captions[path] = ft.description
    return captions


def _existing_figures(figures: list[dict], derived_dir: Path, sha256: str) -> list[dict]:
    """Review N9-3 + wave-gate W-1: keep only figure placeholders whose image
    exists under THIS doc's figure directory ``derived/pages/<sha256>/`` — the
    only place parse writes figures (`parse._figure_rel_path`). Task 7's real
    exports always exist by normalize time; a token-shaped line inside an
    ingested code/markdown document is a phantom — recording it in
    ``documents.meta`` would make Task 11 emit a visual chunk whose Task-12
    caption call fails the embed job on the missing image.

    Existence alone is NOT enough (W-1): a crafted ``[[FIGURE ../../etc/…]]``
    or absolute-path token in any ingested TXT/MD/HTML would otherwise flow
    into ``documents.meta.figures`` and the embed stage would base64 the file
    to the model plane. Reject any path that is absolute, or that — resolved
    against ``derived/`` (symlinks followed) — is not strictly contained under
    ``pages/<sha256>/``. Log-and-skip (the canonical text keeps the line
    verbatim regardless)."""
    fig_root = (Path(derived_dir) / "pages" / sha256).resolve()
    kept: list[dict] = []
    for fig in figures:
        rel = Path(fig["path"])
        if not rel.is_absolute():
            resolved = (Path(derived_dir) / rel).resolve()
            if resolved != fig_root and resolved.is_relative_to(fig_root):
                if resolved.is_file():
                    kept.append(fig)
                else:
                    log.warning(
                        "skipping phantom figure token (no image file under derived/): %s",
                        fig["path"],
                    )
                continue
        log.warning(
            "skipping figure token escaping derived/pages/%s/ (W-1 containment): %s",
            sha256,
            fig["path"],
        )
    return kept


def _load_doc(doc_id: uuid.UUID) -> DocRow:
    """Short-connection documents-row read (prepare phase; no writes)."""
    from km.common.db import get_engine

    with get_engine().connect() as conn:
        row = conn.execute(
            sqltext(
                "SELECT sha256, page_count, source_type::text AS source_type,"
                " COALESCE(language, 'und') AS language, ext,"
                " COALESCE(meta->>'identified_format', '') AS identified_format,"
                " COALESCE(meta->'quoted_spans_ancestor', '[]'::jsonb)"
                " AS quoted_spans_ancestor,"
                " COALESCE(meta->'headers'->>'in_reply_to', '') AS in_reply_to,"
                " COALESCE(meta->'ocr_pending'->'pages', '[]'::jsonb) <> '[]'::jsonb AS ocr_pending"
                " FROM km.documents WHERE doc_id = :d"
            ),
            {"d": doc_id},
        ).one()
    return DocRow(
        doc_id=doc_id,
        sha256=row.sha256,
        quoted_spans_ancestor=row.quoted_spans_ancestor,
        page_count=row.page_count,
        ocr_pending=bool(row.ocr_pending),
        source_type=str(row.source_type or ""),
        language=str(row.language or "und"),
        identified_format=str(row.identified_format or ""),
        ext=str(row.ext or ""),
        in_reply_to=str(row.in_reply_to or ""),
    )


def _read_ancestor(doc: DocRow, ctx: StageContext) -> AncestorReading:
    """OI-1190: the reply's ancestor state, on a short connection of the STAGE's plane (the current plane's engine,
    as ``_load_doc``; tests that drive prepare inside a rolled-back transaction substitute this seam). Read only.
    On the personal plane the read is the job's store: km.documents is store-scoped there (row-level security)."""
    from km.common.db import get_engine
    from km.ingest.eml import read_ancestor

    with get_engine().connect() as conn:
        return read_ancestor(
            conn, doc_id=doc.doc_id, in_reply_to=doc.in_reply_to, derived_dir=Path(ctx.derived_dir)
        )


def _ancestor_pass(
    job: Job, doc: DocRow, pagetexts: list[PageText], ctx: StageContext
) -> AncestorDefer | AncestorOutcome | None:
    """OI-1190: the e-mail ancestor pass at the reply's normalize. ``None`` = not an identified e-mail with an
    In-Reply-To (or no page-0 body): nothing read, today's normalize exactly. Otherwise the ancestor's state decides
    between waiting (:class:`AncestorDefer`) and proceeding (:class:`AncestorOutcome`)."""
    if doc.identified_format != "eml" or not doc.in_reply_to:
        return None
    page0 = next((pt for pt in pagetexts if pt.page == 0), None)
    if page0 is None or not page0.markdown:
        return None
    from km.ingest import eml as _eml

    delay_s, max_waits = ancestor_wait_config(ctx.config.toml)
    waits, since = _waits_made(job)
    reading = _read_ancestor(doc, ctx)
    # The bound doubles when the ancestor is itself a reply: it may be waiting for ITS ancestor up to the plain bound,
    # and then writes its canon; the child must still be waiting at that moment to take the parent's quote.
    bound = max_waits * 2 if reading.ancestor_is_reply else max_waits
    if reading.state in _eml.ANCESTOR_WAIT_STATES and waits < bound:
        first = since or datetime.now(tz=UTC).isoformat(timespec="microseconds")
        return AncestorDefer(
            payload={WAIT_COUNT_KEY: waits + 1, WAIT_SINCE_KEY: first}, delay_s=delay_s
        )
    expired = reading.state in _eml.ANCESTOR_WAIT_STATES
    ancestor_spans: list[list[int]] | None = None
    if reading.state == _eml.ANCESTOR_READY and reading.canon is not None:
        verbatim = _eml.verbatim_quoted_spans(page0.markdown, reading.canon)
        merged = _eml.merge_spans(
            [(int(s), int(e)) for s, e in doc.quoted_spans_ancestor] + list(verbatim)
        )
        ancestor_spans = [[s, e] for s, e in merged]
    wait_record: dict | None = None
    if waits > 0 or expired:
        wait_record = {
            "waits": waits,
            "bound": bound,
            "since": since,
            "outcome": "expired" if expired else reading.state,
            "ancestor_state": reading.state,
            "ancestor_doc_id": reading.ancestor_doc_id,
        }
    return AncestorOutcome(ancestor_spans=ancestor_spans, wait_record=wait_record, expired=expired)


_UPDATE_DOC_SQL = sqltext(
    "UPDATE km.documents SET canon_sha256 = :canon_sha256,"
    " meta = meta || CAST(:meta_patch AS jsonb)"
    " WHERE doc_id = :doc_id"
)

#: OI-1190: the same UPDATE for an e-mail reply whose normalize made no wait: a stale ``ancestor_wait`` record of an
#: earlier normalize of the document is removed (removing an absent key leaves the jsonb byte-identical).
_UPDATE_REPLY_DOC_SQL = sqltext(
    "UPDATE km.documents SET canon_sha256 = :canon_sha256,"
    " meta = (meta - '" + ANCESTOR_WAIT_META_KEY + "') || CAST(:meta_patch AS jsonb)"
    " WHERE doc_id = :doc_id"
)


@register("normalize")
class NormalizeHandler:
    """Two-phase stage handler for `normalize` (pinned StageHandler contract)."""

    def prepare(self, job: Job, ctx: StageContext) -> NormalizePrep:
        # `Job.doc_id` is nullable for doc-less stages (sweeps); normalize is doc-scoped
        # and every enqueue carries one. A NULL here is a corrupt queue row — fail loud
        # rather than read/quarantine a NULL doc.
        if job.doc_id is None:
            raise ValueError(f"normalize job {job.job_id} has no doc_id")
        doc = _load_doc(job.doc_id)
        pagetexts = read_pagetexts(ctx.derived_dir, doc.sha256)
        if not pagetexts:
            # Review N9-2: parse/ocr write PageText artifacts atomically BEFORE
            # their transaction commits, and a zero-PageText parse quarantines
            # at parse (gate_a([]) → PARSE_COVERAGE) — so no artifacts at
            # normalize time means artifact loss or an upstream bug, not an
            # empty document. Fail loud so the orchestrator retries/fails the
            # job instead of misfiling an infra fault as a quality quarantine.
            raise FileNotFoundError(
                f"no PageText artifacts for doc {doc.doc_id} under "
                f"{pagetext_dir(ctx.derived_dir, doc.sha256)}"
            )
        # OI-34 belt-and-braces (invariant #1, PROVENANCE-CRITICAL): the ocr.py
        # `_normalize_ready` gate should prevent normalize from ever running over a
        # partial page set, but re-verify here and FAIL LOUD rather than silently build
        # a truncated canonical text (which would feed truncated provenance spans and
        # chunks). page_count is NULL only for non-paginated formats (never OCR'd), so
        # the check is skipped there; for paginated docs every page has exactly one
        # PageText (native at parse OR ocr later), so a short count means the OCR gate
        # was bypassed — an upstream bug, not a routine state.
        if doc.page_count is not None and len(pagetexts) < int(doc.page_count):
            raise RuntimeError(
                f"normalize blocked for doc {doc.doc_id}: {len(pagetexts)} of "
                f"{doc.page_count} PageText artifacts present — refusing to build "
                "canonical text over an incomplete page set (the OCR→normalize "
                "completeness gate was bypassed; invariant #1, OI-34)."
            )
        if doc.ocr_pending:
            raise RuntimeError(
                f"normalize blocked for doc {doc.doc_id}: pages sent to OCR are not read yet; the page files there are "
                "an earlier pass's (documents.meta.ocr_pending)"
            )
        text, spanmap, figures = build_canonical(pagetexts, sha256=doc.sha256)
        if not text.strip():
            # All pages empty (or whitespace-only): nothing canonical to write;
            # commit() quarantines PARSE_COVERAGE (P-6).
            return NormalizePrep(empty=True, canon_sha256=None)
        # OI-1190: the e-mail ancestor pass, BEFORE write_canon. A wait writes nothing at all (no canon, no meta, no
        # langdetect job): the document stays exactly "normalize not yet run" until the re-queued job.
        ancestor = _ancestor_pass(job, doc, pagetexts, ctx)
        if isinstance(ancestor, AncestorDefer):
            return NormalizePrep(empty=False, canon_sha256=None, defer=ancestor)
        write_canon(ctx.derived_dir, doc.sha256, text, spanmap)  # atomic, Wave-0 helper
        fm_spans, fm_rollup = _frontmatter(pagetexts, spanmap, text, doc, ctx)
        # A8 / L2: keep only the figures whose image really exists under this doc's directory
        # (the pre-existing containment rule), then attach the stage's description half as
        # `caption` and record the derived fence-body regions for the figures that survived.
        kept = _existing_figures(figures, ctx.derived_dir, doc.sha256)
        captions = _figure_captions(pagetexts)
        for fig in kept:
            caption = captions.get(fig["path"], "")
            if caption:
                fig["caption"] = caption
        kept_paths = {fig["path"] for fig in kept}
        regions = figure_text_regions(text)
        figure_spans = [[start, end] for start, end, path in regions if path in kept_paths]
        ancestor_spans = doc.quoted_spans_ancestor
        if ancestor is not None and ancestor.ancestor_spans is not None:
            ancestor_spans = ancestor.ancestor_spans  # identify's spans UNION this pass's (OI-1190)
        quoted = map_quoted_spans(pagetexts, spanmap, ancestor_spans=ancestor_spans)
        # OI-254 Layer 1 (owner R-136-95; dark behind [ingest].figure_caption_link): the span link
        # from a figure to its HUMAN caption. It only ADDS the key ``human_caption`` to a figure and
        # the census below: canonical text, the spanmap and every other key are as with the switch
        # off. ``caption`` above stays the MODEL description; the two are never one word.
        # No parser records structural caption spans yet, hence the empty list (rule caption-v1's
        # label rule is the only source today).
        link_census: dict | None = None
        if figure_caption_link_enabled(ctx.config.toml):
            links = link_captions(
                text,
                scan_markdown(text),
                kept,
                regions,
                [],
                page_of=lambda pos: spanmap.resolve(pos)[0],
                excluded_spans=[*fm_spans, *quoted],
            )
            for fig, human_caption in zip(kept, links, strict=True):
                if human_caption is not None:
                    fig["human_caption"] = human_caption
            link_census = caption_census(links)
        return NormalizePrep(
            empty=False,
            canon_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            figures=kept,
            figure_text_spans_canonical=figure_spans,
            quoted_spans_canonical=quoted,
            frontmatter_spans_canonical=fm_spans,
            frontmatter_rollup=fm_rollup,
            figure_caption_links=link_census,
            ancestor=ancestor,
        )

    def commit(
        self, conn: Connection, job: Job, ctx: StageContext, prep: NormalizePrep
    ) -> StageResult:
        if job.doc_id is None:  # doc-scoped stage; see prepare()
            raise ValueError(f"normalize job {job.job_id} has no doc_id")
        if prep.defer is not None:
            # OI-1190: WAIT. No write; the same stage re-queued for the same document, delay_s later, as a NEW job
            # row (attempts 0: not a retry, no charge). reason_code stays None: session metrics count reason codes
            # as quarantines; the successor's payload (ancestor_wait = n) is the record of each wait.
            return StageResult(
                next_jobs=[
                    NextJob(
                        stage="normalize",
                        doc_id=job.doc_id,
                        payload=dict(prep.defer.payload),
                        delay_s=prep.defer.delay_s,
                    )
                ]
            )
        if prep.empty:
            apply_quarantine(
                conn,
                job.doc_id,
                GateOutcome(
                    passed=False, code="PARSE_COVERAGE", detail={"reason": "empty_document"}
                ),
            )
            return StageResult(reason_code="PARSE_COVERAGE")
        meta_patch: dict = {
            "figures": prep.figures,
            "quoted_spans_canonical": prep.quoted_spans_canonical,
            "frontmatter_spans_canonical": prep.frontmatter_spans_canonical,
            "frontmatter": prep.frontmatter_rollup,
            "figure_text_spans": prep.figure_text_spans_canonical,
        }
        if prep.figure_caption_links is not None:
            # OI-254: written only with the switch on, so the switch-off patch is today's bytes.
            meta_patch["figure_caption_links"] = prep.figure_caption_links
        update_sql = _UPDATE_DOC_SQL
        anc = prep.ancestor
        if anc is not None:
            # OI-1190: an identified e-mail with an In-Reply-To. The normalize-time spans are STORED (countable: the
            # first production reading of the path reads this key), the wait record only when a wait was made or
            # the bound reached; otherwise a stale record is removed (_UPDATE_REPLY_DOC_SQL).
            if anc.ancestor_spans is not None:
                meta_patch["quoted_spans_ancestor"] = anc.ancestor_spans
            if anc.wait_record is not None:
                meta_patch[ANCESTOR_WAIT_META_KEY] = anc.wait_record
            else:
                update_sql = _UPDATE_REPLY_DOC_SQL
            if anc.expired:
                # Unthrottled: each expiry is one document's lost quote marking (a throttled row would drop
                # simultaneous expiries); meta.ancestor_wait is the per-document truth beside it.
                from km.common.degradations.record import record as record_degradation

                record_degradation(
                    ANCESTOR_WAIT_EXPIRED_CLASS,
                    severity="info",
                    subject_type="document",
                    subject_id=job.doc_id,
                    detail=dict(anc.wait_record or {}),
                    conn=conn,
                    throttle=False,
                )
        conn.execute(
            update_sql,
            {
                "doc_id": job.doc_id,
                "canon_sha256": prep.canon_sha256,
                "meta_patch": json.dumps(meta_patch, ensure_ascii=False),
            },
        )
        return StageResult(next_jobs=[NextJob(stage="langdetect", doc_id=job.doc_id)])
