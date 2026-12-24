"""Chunk stage — structure-aware chunker (Wave 3a Task 11; FR-I4/I9, Design §4.2,
OI-9, addendum #11).

`chunk_document` is a PURE function over the canonical text: split on heading
hierarchy, target 700–900 BGE-M3 tokens, 15% overlap only between adjacent text
chunks of the same section, tables never split (oversized tables → row-group
`table` chunks; a rasterized one additionally yields a `visual` chunk via its
`[[FIGURE …]]` placeholder), code split at syntactic boundaries near
`code_split_lines`, figures → `visual` drafts at the placeholder span.

Every draft's span is a TRUE canonical span: canonical[char_start:char_end] ==
draft.text (the provenance invariant, addendum #11 — non-negotiable). Row-group
table chunks therefore contain the header row only in the FIRST group: the wave
plan's "header row repeated per group" parenthetical is unsatisfiable under span
fidelity (a repeated header cannot be a contiguous slice of later rows), and
Design §4.2 — the higher authority — requires only "row-group text chunks"
(review T11-R1 disposition). OWED to Task 15: a D-IMPL entry recording this
deviation plus the mitigation for groups 2+ losing column semantics — at embed
time, build the embedding INPUT as header_row + "\n" + chunk.text for row groups
after the first (chunks.text stays the canonical slice, provenance intact; the
header span is re-derivable from the first sibling table group at the same
canonical run). Reconcile with Task 12 before the Wave-3b retrieval eval.

Quoted-region boundaries are hard chunk boundaries so `quoted=true` chunks never
mix quoted and fresh text (Wave 4 skips quoted chunks at extraction).

`section_path` is the GOVERNING-HEADING CONTEXT CHANNEL (OI-154): it is rendered as
the `section="…"` attribute of the `<chunk …>` block sent to the extractor, outside
the span-bearing body, and is therefore the only way a chunk that does not begin at
its heading sees its own scope discriminator. See the heading-stack note below for
the sibling-callout rule that keeps that discriminator alive.

The stage handler is two-phase (review P-1): prepare reads the canonical text +
spanmap and builds drafts (resolving each draft's page — every char_start is a
non-gap offset, review P-6); commit DELETE+INSERTs the doc's chunks (idempotent
re-run under UNIQUE(doc_id, seq)), consults `doc_regions` at insert time so
chunks in an open quarantined region land retrievable=false (review P-5 — SCOPED
since the S75 decision-10 ruling: an `OCR_NO_TEXT`/`OCR_NEAR_BLANK` region no longer
hides the A8 figure recovery mounted on that page, see `insert_params`), runs
Gate B, and converts ChunkTooLong into a doc-scope CHUNK_TOO_LONG quarantine
(review P-13). The FTS `tsv` column is trigger-maintained — never written here.

**S76 catalogue row 9 (owner ruling, the OI-45 residual): a kept figure recovery is
SEARCHABLE ONLY.** The chunks S75 decision 10 keeps retrievable on an
`OCR_NO_TEXT`/`OCR_NEAR_BLANK` page are machine transcriptions of a page whose own
transcription the pipeline has already declared untrustworthy. They stay findable — that
is the whole point of the S75 ruling — but they land `extract_eligible=false`, so they
mint NO claims (`extract` selects on `extract_eligible AND retrievable` at both of its
readers, claims/extract.py:2502 and :3194) until the reversal below is performed —
which is an operator act, not a state the pipeline reaches on its own. Every other chunk keeps today's
behaviour exactly: a figure-derived chunk on a page with no region, and any text chunk,
are untouched.

REVERSAL — the authoritative procedure; the registry note and the SQL twin's comment point
here (round-1 review MAJOR-1). It is a manual UPDATE followed by a TARGETED re-extract:

1. Re-enable exactly the flipped chunks. The exact list is
   ``documents.meta.figure_recovery_searchable_only.seqs`` (uncapped, and it names only rows
   this ruling flipped — never a front-matter or GRAPHIC-DROPPED chunk)::

       UPDATE km.chunks SET extract_eligible = true
        WHERE doc_id = :doc_id AND seq = ANY(:seqs) AND NOT graphic_dropped;

   ``AND NOT graphic_dropped`` is belt-and-braces (OI-323 MINOR-4): ``seqs`` never names a
   marker, but this runline is copied by hand and a marker must never become extractor input.

   Equivalently, the SQL twin's own predicate: ``(kind = 'visual' AND image_path IS NOT NULL)
   OR`` overlap with ``documents.meta.figure_text_spans``, bounded to the page. Never a
   ``char_start >=`` guess — that re-enables every ineligible chunk on the page.
2. Re-extract just those chunks: ``km reextract <chunk_id>`` or ``km reextract --doc <doc_id>``
   (``km.claims.reextract`` enqueues ``extract`` with ``only_chunks``). It must come AFTER the
   UPDATE — ``load_extract_doc`` applies ``extract_eligible AND retrievable`` on the
   ``only_chunks`` path too, so a re-extract run first sees nothing.

NEVER ``POST /admin/quarantine/{doc_id}/rerun``. That is not a targeted re-extract: it calls
``quarantine.rerun(..., "identify", ...)``, which re-runs the FULL pipeline — ``identify``
DELETEs the open ``doc_regions`` rows, ``ocr`` re-abstains on the same page and asserts a fresh
region row, ``chunk`` re-derives the drafts, and this flip is re-applied. The operator ends
where they began, with an audit trail saying they cleared it. Re-derivation is not a reversal.

"A human clears the page" IS NOW AN ACT (OI-624, owner rulings R-126-2 / R-129-1):
``km ingest region-accept --doc-id <uuid> --pages <a-b> --actor <who> --reason "<why>" [--apply]``
turns the exact-bounds region row 'degraded', un-hides the range's chunks, lifts this flip on the range
(``extract_eligible = true`` on the rollup's seqs, the rollup rewritten through
``quarantine.record_searchable_only``) and re-extracts exactly that range — audited, document left
'active', claims canonical. Because ``_quarantined_regions`` reads ``status = 'quarantined'`` only, a
later ``chunk``-stage re-run does not re-flip an accepted page. The other writers of
``doc_regions.status`` are ``force_accept`` (DOC scope — every region degraded, every chunk un-hidden,
every claim ``force_accept`` advisory) and identify's DELETE on a full rerun. The accept's own undo is
``km ingest region-unaccept`` (OI-642, owner ruling R-130-1; same flags): the accepted row back to 'quarantined', the
range re-hidden through ``quarantine.apply_quarantine`` (so this flip is re-applied by its twin), the range's claims
torn down, the carrier entry removed — audited. The two manual steps above
remain the reversal for a page NOT accepted. (The OI-45 residual (3), closed by OI-624.)
"""

from __future__ import annotations

import json
import re
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, NamedTuple

from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext
from sqlalchemy.engine import Connection

from km.claims.spot_check import due_languages
from km.common import lang
from km.common.config import ConfigError, count_tokens, get_tokenizer
from km.common.degradations.record import record as record_degradation
from km.common.degradations.record import would_write
from km.common.lang import (
    DEFAULT_FIRST_CLASS,
    TIE_BREAK_ORDER,
    script_of_code,
    sentence_split_regex,
)
from km.common.lang import first_class as cfg_first_class
from km.common.rerank_profiles import TOKENIZER_BGE_M3, TOKENIZER_QWEN3_RERANKER, tokenizer_path
from km.common.spanmap import SpanMap, canon_paths, read_canon_file, read_spanmap
from km.ingest import fences
from km.ingest.code_attr import code_attribute, code_spans
from km.ingest.collapsed_rows import collapsed_rows_enabled, has_run, record_collapsed_rows
from km.ingest.fences import is_fence_marker_line
from km.ingest.gates import (
    FIGURE_RECOVERY_EXEMPT_CODES,
    OCR_FAILURE_REGION_CODES,
    GateOutcome,
    content_chunk_count,
    gate_b,
    is_content_chunk,
)
from km.ingest.langdetect import KIND_CODE, _han_relabel_vetoed
from km.ingest.mdstruct import Block, scan_markdown
from km.ingest.quarantine import apply_quarantine, record_searchable_only
from km.orchestrator.core import Job, NextJob, StageContext, StageResult
from km.orchestrator.registry import register


class ChunkTooLong(Exception):
    """A text/table draft exceeds `chunk.hard_cap_tokens` (OI-9 — fail loud).

    The chunk stage handler converts this into a doc-scope CHUNK_TOO_LONG
    quarantine (review P-13); it must never reach the embedder.
    """

    def __init__(self, detail: dict):
        self.detail = detail
        super().__init__(f"chunk exceeds hard token cap: {detail}")


class ChunkDraft(BaseModel):
    seq: int
    kind: Literal["text", "table", "visual"]
    text: str
    char_start: int
    char_end: int
    page: int | None = None  # resolved from the spanmap at prepare time
    language: str
    section_path: str | None = None
    quoted: bool = False
    image_path: str | None = None
    token_count: int
    # OI-76: false when this chunk is fully inside a detected front-matter span
    # (title page / RFC-ISSN header / TOC) — claim extraction is suppressed for it,
    # but it stays retrievable. Default true = fail-open.
    extract_eligible: bool = True
    #: A8 (OI-252): this chunk IS a `[[GRAPHIC-DROPPED …]]` marker line. Carried as a
    #: field rather than re-matched from `text` so the front-matter fail-open floor can
    #: tell "suppressed because front-matter" (which it may legitimately undo) from
    #: "suppressed because it is a marker" (which it must not — the marker is never
    #: extractor input, whatever the front-matter arithmetic says).
    graphic_dropped: bool = False
    #: A8 / OI-45, owner ruling S75 decision 10 (FR-I12): this chunk IS the figure recovery on
    #: its page — either the `visual` draft that carries a recovered image, or a `text` draft
    #: lying wholly inside a `documents.meta.figure_text_spans` region (the `figure` stage's
    #: transcription of one). It is what an `OCR_NO_TEXT` / `OCR_NEAR_BLANK` region's
    #: `retrievable` clear is scoped AROUND — see :func:`insert_params`. Derived, never stored:
    #: the DB-side twin of this predicate lives in `quarantine.apply_quarantine` and reads the
    #: same two facts (`kind`/`image_path`, and the document's `meta.figure_text_spans`).
    figure_derived: bool = False
    #: OI-625 (owner ruling R-125-3): this chunk is a LENGTH piece of a span that lay wholly inside a page
    #: carrying an OCR-failure region code and was over ``chunk.hard_cap_tokens`` (:func:`_hard_split_raw`).
    #: Derived, never stored: the carrier is ``documents.meta.chunk_hard_split`` (chunk commit).
    hard_split: bool = False
    #: OI-1226 (owner ruling R-147-122): this ``text`` chunk holds COLLAPSED NUMBERED TABLE ROWS
    #: (:func:`km.ingest.collapsed_rows.has_run`) and the ``[chunk] collapsed_rows_searchable_only`` lever is on.
    #: Set by :func:`mark_collapsed_rows` AFTER the front-matter guard; :func:`insert_params` lands such a chunk
    #: ``extract_eligible=false`` (searchable only). Derived, never stored: the carrier is
    #: ``documents.meta.collapsed_rows_searchable_only`` (chunk commit).
    collapsed_rows: bool = False
    #: Lane CODELABEL row CL-3 (plan 3.3, migration 0055): the CODE ATTRIBUTE written to
    #: ``km.chunks.code_share`` / ``code_langs`` at insert — chars of the span inside CODE fences of
    #: the shared scanner / span chars (figure text is NOT code), and the overlapping fences' sorted
    #: lower-cased first info tokens ('' -> 'unknown'). ``km.ingest.code_attr.code_attribute`` is the
    #: one definition (the store-wide backfill calls it too). 0 / [] on visual and marker drafts.
    code_share: float = 0.0
    code_langs: list[str] = Field(default_factory=list)


def _code_attr_fields(
    spans: list[tuple[int, int, str]], start: int, end: int, kind: str, graphic_dropped: bool
) -> dict[str, Any]:
    """CL-3: the draft's ``code_share`` / ``code_langs`` (:func:`km.ingest.code_attr.code_attribute`);
    a visual or ``[[GRAPHIC-DROPPED …]]`` marker draft reads the column default 0 / []."""
    if kind == "visual" or graphic_dropped:
        return {"code_share": 0.0, "code_langs": []}
    share, langs = code_attribute(spans, start, end)
    return {"code_share": share, "code_langs": langs}


# --- config helpers --------------------------------------------------------------


def _cfgv(cfg: dict, section: str, key: str, default: Any) -> Any:
    sub = cfg.get(section)
    if isinstance(sub, dict) and key in sub:
        return sub[key]
    if key in cfg:
        return cfg[key]
    return default


# --- sentence-level atoms ----------------------------------------------------------

#: The PINNED RU/EN rule, kept as a named constant even though the chunker now resolves its
#: splitter from the language registry (E8 §A5). It is the identity anchor: with
#: ``[languages].active == ["en", "ru"]`` ``sentence_split_regex(cfg).pattern`` must equal this
#: pattern character for character, which is what the two-language identity test asserts and
#: what the ``lang_identity_check.py rechunk`` demonstration replays over the live canon.
#: Removing the '\s+' requirement from THIS branch would cut decimals and abbreviations
#: (D1 §2.4) — the registry adds a separate no-whitespace branch for full-width terminators
#: instead of relaxing this one.
_SENT_SPLIT = re.compile(r"(?<=[.!?…])\s+")


def _trim(canonical: str, start: int, end: int) -> tuple[int, int]:
    piece = canonical[start:end]
    lead = len(piece) - len(piece.lstrip())
    trail = len(piece) - len(piece.rstrip())
    return start + lead, end - trail


def _sentence_spans(
    canonical: str, start: int, end: int, sent_split: re.Pattern[str]
) -> list[tuple[int, int]]:
    """Trimmed sentence spans covering canonical[start:end], cut by ``sent_split``.

    ``sent_split`` is resolved ONCE per ``chunk_document`` call from the active language set
    (``km.common.lang.sentence_split_regex``) and threaded down, so a config read never lands
    in this inner loop and every atom of one document is cut by one pattern.
    """
    body = canonical[start:end]
    cuts = [0] + [m.end() for m in sent_split.finditer(body)] + [len(body)]
    spans: list[tuple[int, int]] = []
    for a, b in zip(cuts, cuts[1:], strict=False):
        s, e = _trim(canonical, start + a, start + b)
        if s < e:
            spans.append((s, e))
    return spans


# --- language / quoted -----------------------------------------------------------


#: Tie-break order for chunk-language votes, mirroring km.ingest.langdetect.LANG_ORDER. Read
#: from km.common.lang.TIE_BREAK_ORDER, never from `enumerate(KNOWN)` (OI-394, Fable finding 1):
#: a QUERY-side registry row must not re-rank tied votes on the corpus side.
_LANG_ORDER: dict[str, int] = {code: i for i, code in enumerate(TIE_BREAK_ORDER)}


def span_votes(start: int, end: int, paragraph_langs: list) -> list[tuple[str, int]]:
    """The paragraph-language votes of the span ``[start, end)``, RANKED as :func:`_span_language` ranks them
    (count, then the tie-break order, then the code); ``und`` / ``foreign`` abstain. ``span_votes(...)[0][0]`` is the
    span's vote PLURALITY — the winner ``_span_language`` reads before it decides ``mixed`` (session 142, lane
    fa-matcher: ruling R-142-80 reads it, when it is also a strict majority of the votes, to give a ``mixed`` chunk
    with an ``fa`` majority the Farsi support rules; ``km.claims.extract._mixed_plurality``).
    One copy of the vote and of the ranking: ``_span_language`` calls the same two helpers."""
    return _ranked_votes(_span_vote_counter(start, end, paragraph_langs))


def _span_vote_counter(start: int, end: int, paragraph_langs: list) -> Counter[str]:
    return Counter(
        str(lang)
        for s, e, lang in (tuple(p) for p in paragraph_langs)
        if s < end and e > start and str(lang) not in ("und", "foreign")
    )


def _ranked_votes(votes: Counter[str]) -> list[tuple[str, int]]:
    return sorted(
        votes.items(), key=lambda kv: (-kv[1], _LANG_ORDER.get(kv[0], len(_LANG_ORDER)), kv[0])
    )


def _span_language(
    start: int,
    end: int,
    paragraph_langs: list,
    doc_language: str,
    mixed_fraction: float,
    first_class: frozenset[str] = frozenset(DEFAULT_FIRST_CLASS),
    *,
    body: str | None = None,
    rule: lang.VetoRule = "pre_wiring",
) -> str:
    """Chunk language = plurality of the overlapping paragraph labels — ANY ISO code, inherited
    labels included (spec §A2.3).

    'und' paragraphs are ABSTENTIONS and never vote; a chunk with no labelled overlapping
    paragraph is 'und'. `mixed` only when the plurality winner is FIRST-CLASS and the runner-up
    AMONG THE FIRST-CLASS codes holds >= mixed_fraction of the first-class votes — today's en/ru
    formula, generalised so that a third language cannot create or destroy `mixed`.
    No overlapping labels at all (missing metadata) -> the document language, defensively.

    E8 Rev 3: chunks carry real codes (`de`, `uk`, `ja`, `zh`) where they used to collapse to
    'und'. Safe with NO DDL: `chunks.language` carries no CHECK constraint, and after migration
    0039 the FTS trigger stems by the registry's map and keeps today's russian||english union for
    every code with no stemmer. `km.claims.strata` (Task 6) is the consumer this label exists for.

    THE DEFENSIVE FALLBACK CHANGES, and in the direction opposite to the one the Rev-3 draft
    described (Fable review M2; spec §A2.4 item 2 corrected to match). TODAY the fallback is
    `doc_language if doc_language in ("en", "ru", "mixed", "und") else "und"` — so a stored
    `foreign` maps to 'und' ALREADY, and so does `de`. AFTER E8 a doc language that names a real
    language is kept (`de` -> `de`: throwing a real code away in a defensive branch is the bug),
    while anything the registry cannot place — the retired `foreign`, a corrupt value — still
    maps to 'und', which is the same fail-safe reading `tier_of('foreign')` gives. Live `km`
    holds 7 `foreign` documents; they keep reading 'und' until the E-smoke reset re-ingests them.
    """
    votes = _span_vote_counter(start, end, paragraph_langs)
    if not votes:
        has_overlap = any(
            s < end and e > start for s, e, _lang in (tuple(p) for p in paragraph_langs)
        )
        if has_overlap:
            return "und"
        if doc_language in ("mixed", "und") or script_of_code(doc_language) is not None:
            return doc_language
        return "und"
    ranked = _ranked_votes(votes)
    # OI-336 (absorbing OI-282 + OI-324) — the unique-script-owner veto, W8-3 lane Z.
    # It acts HERE: after the ranking sort, so it sees the winner, and BEFORE the
    # first-class runner-up test below, which it skips entirely — a replacement is never a
    # first-class code today, and `mixed` is a first-class-only outcome. The two VOTE-FREE
    # branches above are untouched: the predicate needs a vote to read, and OI-282's 1-1 tie,
    # OI-324's 100 %-Han heading and OI-336's bilingual header all carry votes.
    # `body` is keyword-with-default so the four POSITIONAL pinned calls stay green
    # (tests/unit/test_chunker.py:908 and :910, tests/unit/ingest/test_langdetect.py:421
    # and :428). Without it the veto cannot fire — the fail-OPEN direction, i.e. today's
    # behaviour.
    #
    # `rule` is KEYWORD-ONLY for the same reason and defaults to production's predicate. It
    # exists so the W8-4 step-5 paragraph-vote census
    # (`scripts/session-100/oi336_paragraph_vote_census.py`) can call THIS function — the real
    # vote, on the real stored `documents.meta.paragraph_langs` — once per arm, instead of
    # re-deriving the vote from the stored chunk label the way the session-94 census had to.
    # Adding the parameter is DARK: the production call site below passes neither `body=` nor
    # `rule=`.
    if body:
        replacement = lang.unique_script_owner_veto(
            lang.script_unit_shares(body),
            lang.script_shares(body),
            votes,
            ranked[0][0],
            active_codes=frozenset(lang.active()),
            kana_veto=_han_relabel_vetoed,
            rule=rule,
        )
        if replacement is not None:
            return replacement
    fc = [(code, n) for code, n in ranked if code in first_class]
    fc_total = sum(n for _code, n in fc)
    if (
        ranked[0][0] in first_class
        and len(fc) > 1
        and fc_total
        and fc[1][1] / fc_total >= mixed_fraction
    ):
        return "mixed"
    return ranked[0][0]


def chunk_language(
    start: int,
    end: int,
    paragraph_langs: list,
    paragraph_context: list | None,
    doc_language: str,
    mixed_fraction: float,
    first_class: frozenset[str] = frozenset(DEFAULT_FIRST_CLASS),
    *,
    body: str | None = None,
    rule: lang.VetoRule,
) -> str:
    """A text/table chunk's language — :func:`_span_language`, plus rule (d) of lane CODELABEL
    row CL-2 (plan 3.2(d), owner ruling R-122-31 "chunk language = the prose language; code does
    not vote").

    A CODE-ONLY chunk — every overlapping paragraph is STRUCTURAL (``paragraph_context`` holds a
    row for it: a code fence, code furniture or a pipeline marker) and at least one of them is a
    CODE fence — takes the CONTEXT label langdetect stored for its FIRST overlapping code fence
    (the nearest voting prose paragraph, previous first, else the document language). Any other
    chunk, a chunk mixing prose and code included, is :func:`_span_language` unchanged: its prose
    already carries the prose language (plan 1.4).

    ``paragraph_context`` ABSENT (a document labelled before CL-2) reads exactly as
    :func:`_span_language` — no silent re-interpretation of old meta: such a chunk stays 'und'
    until its document is relabelled.

    ``rule`` has NO default (unlike :func:`_span_language`'s ``pre_wiring``): every caller names
    the OI-336 veto arm, and it is forwarded verbatim (pinned by
    ``tests/unit/common/test_unique_script_owner_veto.py``).
    """
    if paragraph_context:
        struct = {(int(s), int(e)): (str(kind), str(ctx)) for s, e, kind, ctx in paragraph_context}
        over = sorted(
            (int(s), int(e))
            for s, e, _lang in (tuple(p) for p in paragraph_langs)
            if s < end and e > start
        )
        if over and all(sp in struct for sp in over):
            codes = [sp for sp in over if struct[sp][0] == KIND_CODE]
            if codes:
                return struct[codes[0]][1]
    return _span_language(
        start,
        end,
        paragraph_langs,
        doc_language,
        mixed_fraction,
        first_class,
        body=body,
        rule=rule,
    )


def _fully_quoted(start: int, end: int, quoted_spans: list) -> bool:
    return any(qs <= start and end <= qe for qs, qe in (tuple(q) for q in quoted_spans))


def _quote_group(start: int, end: int, quoted_spans: list) -> int | None:
    """Index of the quoted span fully containing [start, end), else None."""
    for i, q in enumerate(quoted_spans):
        qs, qe = tuple(q)
        if qs <= start and end <= qe:
            return i
    return None


def _split_on_quote_boundaries(
    canonical: str, start: int, end: int, quoted_spans: list
) -> list[tuple[int, int]]:
    """Cut one atom at every quoted-span edge crossing it (OI-196).

    ``_quote_group`` requires FULL containment, so an atom straddling a quote edge
    keyed ``None`` — the same key as ordinary body text — and ``emit_run`` therefore
    emitted no hard boundary: the quoted tail packed into the body chunk and
    ``_fully_quoted`` came out False. That is why exactly ONE chunk in the whole
    500-doc run corpus carries ``quoted=true`` while five `.eml` bodies have detected
    quoted spans, and why FR-I6's exclusion leg had no discriminating evidence
    (census: ``eval/reports/session-29/oi196-quoted-reply-finding.md``).

    Straddling is the NORM here, not an edge case: ``mdstruct`` has no blockquote block
    kind, so a top-posted reply's attribution line and its ``>``-lines land in one
    ``para`` block, and ``_SENT_SPLIT`` (``.!?…``) does not cut an attribution line.

    This changes GRANULARITY, not policy — it makes the correct answer representable.
    Body text keeps its own atom (no recall loss, invariant 4) and quoted text gets its
    own (FR-I6). Front-matter spans are deliberately NOT split this way: their
    straddle-stays-eligible bias is OI-76's recorded fail-open decision.

    Returns trimmed, in-order, non-empty pieces; ``[(start, end)]`` when no edge cuts
    the atom — which is every atom of every document that has no quoted spans at all.
    """
    cuts = {start, end}
    for q in quoted_spans:
        qs, qe = tuple(q)
        for edge in (qs, qe):
            if start < edge < end:
                cuts.add(edge)
    if len(cuts) == 2:
        return [(start, end)]
    ordered = sorted(cuts)
    pieces: list[tuple[int, int]] = []
    for a, b in zip(ordered, ordered[1:], strict=False):
        s, e = _trim(canonical, a, b)
        if s < e:
            pieces.append((s, e))
    return pieces


def _fully_frontmatter(start: int, end: int, frontmatter_spans: list) -> bool:
    """True when [start, end) is fully inside a front-matter span (OI-76).

    Mirrors ``_fully_quoted``: a chunk only becomes extraction-ineligible when it
    lies ENTIRELY within a detected front-matter region. A chunk (e.g. a table)
    straddling the boundary stays eligible — the correct fail-open bias."""
    return any(fs <= start and end <= fe for fs, fe in (tuple(f) for f in frontmatter_spans))


def _content_span(text: str, start: int, end: int) -> tuple[int, int]:
    """[start, end) trimmed of leading/trailing BLANK and fence-DELIMITER lines.

    A ``figure-text`` block reaches the chunker as one ``fence`` block, so the chunk's span
    covers the fence lines while ``documents.meta.figure_text_spans`` marks the fence BODY
    (that is the region a citation may land in — the delimiters are not text anyone wrote).
    Comparing the chunk's CONTENT span against the body span is therefore what "this chunk is
    the figure transcription" actually means; comparing raw spans would answer False for every
    real figure-text chunk."""
    lines = text.splitlines(keepends=True)
    lo, hi = 0, len(lines)
    # A delimiter line is ``km.ingest.fences.is_fence_marker_line`` (CL-1: the shared grammar's
    # delimiter shape; tildes are recognised too — the former private regex saw backticks only).
    while lo < hi and (not lines[lo].strip() or is_fence_marker_line(lines[lo])):
        start += len(lines[lo])
        lo += 1
    while hi > lo and (not lines[hi - 1].strip() or is_fence_marker_line(lines[hi - 1])):
        end -= len(lines[hi - 1])
        hi -= 1
    # Character-level trim as well: the LAST body line keeps its own newline, and the fence
    # body span L2 records excludes it (its regex is `(?P<body>.*?)\n(?P=fence)`), so without
    # this the content span overshoots the body span by exactly one character every time.
    inner = "".join(lines[lo:hi])
    return start + (len(inner) - len(inner.lstrip())), end - (len(inner) - len(inner.rstrip()))


def _figure_text_derived(start: int, end: int, text: str, spans: list) -> bool:
    """True when this draft's CONTENT lies entirely inside one ``figure_text_spans`` region.

    Entirely, not overlapping: a chunk that straddles the end of a figure-text body carries
    ordinary page text too, and that text is exactly what an OCR region quarantine is hiding —
    so a straddler is NOT figure-derived. A body long enough to be packed into several chunks
    gives several derived chunks, each contained; that is correct."""
    if not spans:
        return False
    s, e = _content_span(text, start, end)
    if s >= e:
        return False
    return any(a <= s and e <= b for a, b in (tuple(sp)[:2] for sp in spans))


def _figure_text_group(start: int, end: int, spans: list) -> int | None:
    """Index of the ``figure_text_spans`` body this atom OVERLAPS, else None.

    Overlap, not containment, and deliberately so: the atom a fence block contributes is the
    WHOLE fence (delimiters included, `` ```figure-text `` ... `` ``` ``) while the recorded
    span is the fence BODY, so a containment test would key every real figure-text atom
    ``None`` -- the same key as ordinary prose -- and ``emit_run`` would emit no boundary
    (exactly the ``_quote_group``/OI-196 failure mode). Keying by INDEX rather than by a bool
    keeps two adjacent figure-text bodies in separate groups, so neither loses containment by
    being packed with the other. Round-1 fold B1."""
    for i, sp in enumerate(spans):
        a, b = tuple(sp)[:2]
        if start < b and end > a:
            return i
    return None


# --- region span boundary (session 125 plan pcov D5, OI-623) -----------------------------


def _held_edges(held_spans: list[tuple[int, int, int]]) -> list[int]:
    return [edge for lo, hi, _page in held_spans for edge in (lo, hi)]


def _split_on_edges(
    canonical: str, start: int, end: int, edges: list[int]
) -> list[tuple[int, int]]:
    """Cut ``[start, end)`` at every edge strictly inside it; trimmed, in order, non-empty pieces.
    ``[(start, end)]`` when no edge cuts it (the :func:`_split_on_quote_boundaries` shape)."""
    cuts = {start, end} | {e for e in edges if start < e < end}
    if len(cuts) == 2:
        return [(start, end)]
    ordered = sorted(cuts)
    pieces: list[tuple[int, int]] = []
    for a, b in zip(ordered, ordered[1:], strict=False):
        s, e = _trim(canonical, a, b)
        if s < e:
            pieces.append((s, e))
    return pieces


def _held_group(start: int, end: int, held_spans: list[tuple[int, int, int]]) -> int | None:
    """The PAGE of the held span this atom overlaps, else None (after the edge split, overlap ==
    containment). Keyed by page so two adjacent held pages stay in separate groups."""
    for lo, hi, page in held_spans:
        if start < hi and end > lo:
            return page
    return None


def _split_raw_at_held_edges(
    canonical: str, raw: list[dict], held_spans: list[tuple[int, int, int]]
) -> list[dict]:
    """Split every text/table raw span that straddles a held edge (visual references and drop markers
    are single-line blocks and are left whole)."""
    edges = _held_edges(held_spans)
    out: list[dict] = []
    for r in raw:
        if r["kind"] == "visual" or r.get("graphic_dropped"):
            out.append(r)
            continue
        for s, e in _split_on_edges(canonical, r["start"], r["end"], edges):
            out.append({**r, "start": s, "end": e})
    return out


def page_spans_of(spanmap: SpanMap) -> dict[int, tuple[int, int]]:
    """``{page: (first canon_start, last canon_end)}`` over the spanmap's segments."""
    spans: dict[int, tuple[int, int]] = {}
    for seg in spanmap.segments:
        lo, hi = spans.get(seg.page, (seg.canon_start, seg.canon_end))
        spans[seg.page] = (min(lo, seg.canon_start), max(hi, seg.canon_end))
    return spans


def held_page_spans(
    spans: SpanMap | dict[int, tuple[int, int]],
    regions: list[QuarantinedRegion] | list[tuple[int, int]],
) -> list[tuple[int, int, int]]:
    """``[(lo, hi, page)]`` -- the canon span of every page covered by an open quarantined region row,
    ANY code (exempt codes included: a straddler leaks an OCR_NO_TEXT page's residual text the same way),
    by the ONE bounds test :func:`_covers_page` (an open bound is unbounded, OI-315). Sorted by span."""
    by_page = page_spans_of(spans) if isinstance(spans, SpanMap) else spans
    regs = [_as_region(r) for r in regions]
    return sorted(
        (lo, hi, page)
        for page, (lo, hi) in by_page.items()
        if any(_covers_page(reg, page) for reg in regs)
    )


def ocr_failure_page_spans(
    spans: SpanMap | dict[int, tuple[int, int]],
    regions: list[QuarantinedRegion] | list[tuple[int, int]],
) -> list[tuple[int, int, int]]:
    """OI-625: ``[(lo, hi, page)]`` -- the subset of :func:`held_page_spans` whose page carries an open region
    row with a code in ``gates.OCR_FAILURE_REGION_CODES`` (a failed OCR transcription). A NULL / unknown code
    is NOT one: no split, so an over-cap span there still raises (the fail-loud direction)."""
    regs = [_as_region(r) for r in regions]
    return held_page_spans(
        spans, [r for r in regs if r.quarantine_code in OCR_FAILURE_REGION_CODES]
    )


def _counting_page_spans(
    blocks: Sequence[Block], runaway_spans: list[tuple[int, int, int]], cfg: dict
) -> list[tuple[int, int]]:
    """OI-1348: the OCR_RUNAWAY pages with more headings than Gate B allows chunks on a page
    (``[gates_ingest].chunks_per_page_max``): a counting loop read as headings (739 on one page). Their headings start
    no section, so the page packs into a few chunks and leaves no section path to the pages after it. A page
    held for another reason (a human may accept it) keeps its sections."""
    limit = float(_cfgv(cfg, "gates_ingest", "chunks_per_page_max", 15))
    heads = [b for b in blocks if b.kind == "heading"]
    return [
        (lo, hi)
        for lo, hi, _page in runaway_spans
        if sum(lo <= b.start and b.end <= hi for b in heads) > limit
    ]


def _length_pieces(
    canonical: str, start: int, end: int, fits: Callable[[int, int], bool], max_chars: int
) -> list[tuple[int, int]] | None:
    """Cut ``[start, end)`` into consecutive trimmed pieces that each satisfy ``fits`` -- the longest
    prefix that fits (binary search, at most ``max_chars``), backed off to the last whitespace in its
    second half when there is one. Exact canonical offsets; pieces never overlap and, whitespace aside,
    cover the span. ``None`` when not even one character fits (the caller keeps the span whole, so the
    hard-cap check still raises)."""
    pieces: list[tuple[int, int]] = []
    pos = start
    while pos < end:
        s, e = _trim(canonical, pos, end)
        if s >= e:
            break
        if e - s <= max_chars and fits(s, e):
            pieces.append((s, e))
            break
        lo, hi, best = 1, min(e - s, max_chars), 0
        while lo <= hi:
            mid = (lo + hi) // 2
            if fits(s, s + mid):
                best, lo = mid, mid + 1
            else:
                hi = mid - 1
        if best == 0:
            return None
        cut = s + best
        for k in range(cut - 1, s + best // 2, -1):
            if canonical[k].isspace():
                cut = k
                break
        ps, pe = _trim(canonical, s, cut)
        if ps < pe:
            pieces.append((ps, pe))
        pos = cut
    return pieces


def _hard_split_raw(
    canonical: str,
    raw: list[dict],
    split_spans: list[tuple[int, int, int]],
    figure_text_spans: list,
    tokenizer,
    tmax: int,
    hard_cap: int,
    cap_count: Callable[[str], int] | None,
) -> list[dict]:
    """OI-625 (owner ruling R-125-3): a text/table raw span that would raise ``ChunkTooLong`` (its cap count
    is over ``hard_cap``) AND lies wholly inside one OCR-failure page span AND touches no figure-text body is
    cut by LENGTH into pieces of at most ``tmax`` BGE-M3 tokens (and at most ``hard_cap`` by the cap count).
    Every other span -- including every span that fits -- passes through unchanged, so a document with no
    over-cap span on such a page chunks byte for byte as before. Visual references and drop markers are
    never touched. A figure-text body is never cut: it can stay RETRIEVABLE on an exempt-code page."""

    def capped(s: int, e: int) -> int:
        body = canonical[s:e]
        return cap_count(body) if cap_count is not None else count_tokens(body, tokenizer)

    def fits(s: int, e: int) -> bool:
        body = canonical[s:e]
        if count_tokens(body, tokenizer) > tmax:
            return False
        return cap_count is None or cap_count(body) <= hard_cap

    out: list[dict] = []
    for r in raw:
        s, e = r["start"], r["end"]
        if (
            r["kind"] == "visual"
            or r.get("graphic_dropped")
            or not any(lo <= s and e <= hi for lo, hi, _page in split_spans)
            or any(s < tuple(sp)[1] and e > tuple(sp)[0] for sp in figure_text_spans)
            or capped(s, e) <= hard_cap
        ):
            out.append(r)
            continue
        pieces = _length_pieces(canonical, s, e, fits, max_chars=64 * tmax)
        if not pieces:
            out.append(r)
            continue
        out.extend({**r, "start": ps, "end": pe, "hard_split": True} for ps, pe in pieces)
    return out


def region_span_boundary_enabled(cfg: dict) -> bool:
    """``[chunk] region_span_boundary`` (km.toml-only -- ``chunk.`` is not an admin-editable prefix):
    absent => False (today's chunker); a non-bool value raises ``ValueError`` (fails the stage loudly)."""
    section = cfg.get("chunk")
    if not isinstance(section, dict) or "region_span_boundary" not in section:
        return False
    value = section["region_span_boundary"]
    if not isinstance(value, bool):
        raise ValueError(f"chunk.region_span_boundary must be a bool, got {value!r}")
    return value


def bare_heading_merge_enabled(cfg: dict) -> bool:
    """``[chunk] bare_heading_merge`` (OI-522, W9-G row C15, owner R-118-13; km.toml-only -- ``chunk.``
    is not an admin-editable prefix): absent => False (today's chunker byte for byte); a non-bool value
    raises ``ValueError`` (the stage fails loudly, the ``region_span_boundary`` posture).

    ON: a heading-only run (one or more headings with no body yet) is never emitted as its own chunk --
    the T10 census's HEADING_IS_SECTION_LEAF class. It starts the NEXT unit instead: a following heading
    joins the same run while the pending headings fit ``target_tokens_max``; a table's first row-group
    chunk starts at the pending heading if it fits ``hard_cap_tokens`` (CAP count); a split code fence
    (``fence_split``) is carried back over it if carry + first piece fits ``hard_cap_tokens``. Never
    across a hard boundary (quote / front-matter / figure-text / held page: the atom state must match),
    never into a ``visual`` or drop-marker chunk (their spans stay exactly their blocks), and a heading at
    the end of the document stays as it is."""
    section = cfg.get("chunk")
    if not isinstance(section, dict) or "bare_heading_merge" not in section:
        return False
    value = section["bare_heading_merge"]
    if not isinstance(value, bool):
        raise ValueError(f"chunk.bare_heading_merge must be a bool, got {value!r}")
    return value


# --- the fence split lever (codesplit ROW 2, OI-606 / owner ruling R-122-34) ----------------------

#: ``[chunk] fence_split_min_tokens`` default: a CODE fence whose BGE-M3 count (the packer's count,
#: delimiter lines included) is at least this becomes its own chunk. Pre-registered 256 (codesplit
#: PLAN.txt r2 Row 2 / M-3).
FENCE_SPLIT_MIN_TOKENS_DEFAULT = 256
#: ``[chunk] fence_split_carry_tokens`` default: the BGE-M3 budget of the preceding prose carried into
#: the code chunk (= p99 of the preceding-paragraph count on the store, plan 0.1).
FENCE_SPLIT_CARRY_TOKENS_DEFAULT = 128


@dataclass(frozen=True)
class FenceSplit:
    """The resolved ``[chunk] fence_split*`` keys (:func:`fence_split_settings`)."""

    enabled: bool
    min_tokens: int
    carry_tokens: int


def _strict_count(section: dict, key: str, default: int, floor: int) -> int:
    if key not in section:
        return default
    value = section[key]
    if isinstance(value, bool) or not isinstance(value, int) or value < floor:
        raise ValueError(f"chunk.{key} must be an int >= {floor}, got {value!r}")
    return value


def fence_split_settings(cfg: dict) -> FenceSplit:
    """``[chunk] fence_split`` / ``fence_split_min_tokens`` / ``fence_split_carry_tokens`` (km.toml-only:
    ``chunk.`` is not an admin-editable prefix).

    ``fence_split`` absent => False = today's chunker byte for byte; a non-bool value raises
    ``ValueError`` (the stage fails loudly, the ``region_span_boundary`` posture). The two counts are
    strict ints (never a bool): ``fence_split_min_tokens`` >= 1, ``fence_split_carry_tokens`` >= 0. A carry
    of 0 is the KW1 INSTRUMENT shape (no prose carried): accepted here because ``chunk_document`` takes
    the cfg it is GIVEN (an arm builder passes its cfg in process), and refused for km.toml by
    :func:`require_valid_fence_split_toml` at the two start-up sites (plan r2 MINOR-6)."""
    section = cfg.get("chunk")
    if not isinstance(section, dict):
        section = {}
    enabled = section.get("fence_split", False)
    if not isinstance(enabled, bool):
        raise ValueError(f"chunk.fence_split must be a bool, got {enabled!r}")
    return FenceSplit(
        enabled=enabled,
        min_tokens=_strict_count(
            section, "fence_split_min_tokens", FENCE_SPLIT_MIN_TOKENS_DEFAULT, 1
        ),
        carry_tokens=_strict_count(
            section, "fence_split_carry_tokens", FENCE_SPLIT_CARRY_TOKENS_DEFAULT, 0
        ),
    )


def require_valid_fence_split_toml(cfg: dict) -> FenceSplit:
    """The km.toml LOAD-TIME check (chunk-worker start-up and km-api boot): :func:`fence_split_settings`
    plus a refusal of ``fence_split_carry_tokens`` < 1 — no km.toml may carry the no-carry instrument
    shape (plan r2 MINOR-6: no flag, env var or override key builds KW1; only an in-process cfg does)."""
    settings = fence_split_settings(cfg)
    section = cfg.get("chunk")
    if isinstance(section, dict) and "fence_split_carry_tokens" in section:
        if settings.carry_tokens < 1:
            raise ValueError(
                "chunk.fence_split_carry_tokens must be >= 1 in km.toml (0 = the no-carry "
                f"instrument shape, built in process only), got {settings.carry_tokens!r}"
            )
    return settings


def _split_candidate_fences(canonical: str) -> dict[int, fences.Fence]:
    """``{start: Fence}`` of every CODE fence of the ONE shared scanner (``kind == "code"``; a
    ``figure-text`` fence is never split). The lever's only fence reader — never a local grammar
    (CL-1 / R-122-33; pinned by ``tests/unit/ingest/test_chunk_fence_split.py``)."""
    return {f.start: f for f in fences.scan_fences(canonical) if f.kind == "code"}


class HeldSpanStraddle(RuntimeError):
    """Plan pcov D5 (iii): a chunk about to land RETRIEVABLE overlaps the canon span of a quarantined
    page other than its own page key. A bug or a prepare/commit race (a region written after prepare
    read them), never a verdict -- raising rolls the whole chunk stage back, and the retry re-prepares
    over the regions as they now stand."""


def held_span_violations(rows: list[dict], held_spans: list[tuple[int, int, int]]) -> list[dict]:
    """The INSERT rows (:func:`insert_params`) that land ``retrievable`` while overlapping a held page's
    span keyed to ANOTHER page -- the OI-623 leak class. A row keyed to the held page itself is the
    page-key hide's business (``_region_retrievable``), so it is not a violation here."""
    return [
        r
        for r in rows
        if r["retrievable"]
        and any(
            page != r["page"] and r["char_start"] < hi and r["char_end"] > lo
            for lo, hi, page in held_spans
        )
    ]


# --- heading stack semantics (OI-154) ---------------------------------------------
#
# `section_path` is not decoration: it becomes the `section="…"` attribute of the
# `<chunk …>` block the extractor is shown (`km.claims.prompt._render_chunk`), and it
# is the ONLY channel that carries a section's scope discriminator to chunks that do
# not begin at that heading. It sits OUTSIDE the `<chunk>` body, and the extractor's
# spans are located inside `chunks.text` alone (`km.claims.extract._locate` →
# `grounding.to_canonical_span(chunk.char_start, …)`), so enriching it can never move
# a span or become quotable evidence.
#
# Measured defect (OI-144 evidence pack §E2): in the CDC vaccination schedule every
# `### 1b: Ages 2–4 years` is immediately followed by a sibling `### NOTE`, and plain
# markdown stack semantics ("a same-level heading pops its predecessor") therefore
# DESTROYED the age band for the dosing table and footnote that 1b still governs.
#
# Rule chosen: a heading whose text is a bare ADMONITION LABEL drawn from a closed
# vocabulary does not pop a same-level predecessor — it is recorded as that section's
# child (`… > 1b: Ages 2–4 years > NOTE`). It still pops strictly-deeper entries and a
# same-level callout predecessor, so consecutive NOTE/WARNING labels replace each
# other and stack depth stays bounded. Everything else keeps standard semantics.
#
# Why a CLOSED vocabulary rather than a shape heuristic ("short" / ALL-CAPS): a
# heuristic demotes legitimate section titles — `## ВВЕДЕНИЕ`, `## Scope`, `### Notes
# on dosing` — and the split-over-merge bias applies here too. A false demotion
# silently mis-scopes a whole section; a missed demotion only reproduces today's
# behaviour. Override per deployment with `[chunk].callout_headings` (km.toml mirrors
# this list; the toml value wins, this set is the fallback).
#
# SINGULAR ONLY (review F1). The plural forms `Notes` / `Примечания` / `Warnings` are
# SECTION-TITLE convention, not admonition labels: re-chunking all 50 canon files with
# the plurals included produced 6 false demotions — Wikipedia footnote sections stopped
# popping their real sibling and inherited a wrong parent (`См. также > Примечания`,
# `See also > Notes`). The measured OI-154 defect is singular-only, so the plurals buy
# nothing and cost real mis-scoping.
_CALLOUT_HEADINGS_DEFAULT = frozenset(
    {
        "note",
        "notice",
        "warning",
        "caution",
        "important",
        "attention",
        "tip",
        "disclaimer",
        "remark",
        "примечание",
        "внимание",
        "предупреждение",
        "важно",
        "осторожно",
        "замечание",
    }
)

# Leading/trailing decoration a bare label may still carry: markdown emphasis, the
# trailing colon of `NOTE:`, bracketing. Digits and letters are never stripped, so
# `1b: Ages 2–4 years` normalizes to itself and can never be mistaken for a label.
_HEADING_LABEL_STRIP_RE = re.compile(r"^[\s*_#>`\-–—:.!()\[\]]+|[\s*_`\-–—:.!()\[\]]+$")


def _normalize_heading_label(text: object) -> str:
    return _HEADING_LABEL_STRIP_RE.sub("", str(text)).casefold()


def _callout_vocabulary(cfg: dict) -> frozenset[str]:
    """`[chunk].callout_headings` (normalized) or the built-in default. An explicit
    empty list disables demotion and restores plain markdown stack semantics."""
    raw = _cfgv(cfg, "chunk", "callout_headings", None)
    if raw is None:
        return _CALLOUT_HEADINGS_DEFAULT
    return frozenset(_normalize_heading_label(x) for x in raw if str(x).strip())


@dataclass(frozen=True)
class _HeadingEntry:
    level: int  # the declared markdown level (1..6)
    text: str
    callout: bool  # a bare admonition label — never pops a same-level predecessor


# --- table row-grouping (tables NEVER split mid-row; Design §4.2 / OI-9) ------------


def _table_spans(
    canonical: str, tstart: int, tend: int, tokenizer, tmax: int
) -> list[tuple[int, int]]:
    if count_tokens(canonical[tstart:tend], tokenizer) <= tmax:
        return [(tstart, tend)]
    # line offsets within the table span
    lines: list[tuple[int, int]] = []
    pos = tstart
    for raw in canonical[tstart:tend].splitlines(keepends=True):
        content_len = len(raw.rstrip("\n").rstrip("\r"))
        lines.append((pos, pos + content_len))
        pos += len(raw)
    groups: list[tuple[int, int]] = []
    i = 0
    while i < len(lines):
        gstart = lines[i][0]
        j = i
        while j < len(lines) and count_tokens(canonical[gstart : lines[j][1]], tokenizer) <= tmax:
            j += 1
        if j == i:
            j = i + 1  # a single oversized row (hard-cap checked later)
        groups.append((gstart, lines[j - 1][1]))
        i = j
    return groups


# --- fence atoms (a fence is unbreakable — UNLESS it cannot fit at all) ---------------


def _fence_atoms(
    canonical: str,
    fstart: int,
    fend: int,
    tokenizer,
    tmax: int,
    hard_cap: int,
    cap_count: Callable[[str], int] | None = None,
) -> list[tuple[int, int]]:
    """The chunk atoms for one fenced block: normally ONE unbreakable atom.

    A fence is one atom on purpose (OI-272): it keeps a code block whole inside its
    chunk while `langdetect` treats it as structural, so the code stays and stops
    voting. But "unbreakable" cannot mean "unchunkable": a fence over
    `chunk.hard_cap_tokens` would raise `ChunkTooLong` and quarantine the whole
    document doc-scope, which is strictly worse than splitting it.

    Fold F1-2 of the session-66 review: `parse._PRE_FENCE_MAX_CHARS` was documented as
    a floor of 1 char/token that made this impossible, and it is not one — 6,000 chars
    of the NFKC-expanding U+FDFA measure 24,006 BGE-M3 tokens. A fence can also reach
    canonical text from a source that never passed through that bound at all (a real
    `.md`, docx/pdf-generated markdown, OCR). So the hard-cap safety lives HERE, at the
    only place that has the tokenizer, and takes the treatment `_table_spans` already
    gives an oversized table: line-grouped spans of at most `tmax` tokens. Exact
    canonical spans either way; a single line longer than the hard cap still raises,
    exactly as a single oversized table row does.

    ``cap_count`` (session 111 lane rrt, R-110-11 E): the count compared against the hard cap
    (``[chunk].cap_tokenizer``); ``None`` = the BGE-M3 ``count_tokens`` (today, byte-identical).
    """
    whole = canonical[fstart:fend]
    if (cap_count(whole) if cap_count is not None else count_tokens(whole, tokenizer)) <= hard_cap:
        return [(fstart, fend)]
    return _table_spans(canonical, fstart, fend, tokenizer, tmax)


# --- text packing with intra-section overlap ------------------------------------------


def _overlap_start(
    canonical: str, prev_atoms: list[tuple[int, int]], prev_tokens: int, fraction: float, tokenizer
) -> int | None:
    """Start offset of the trailing-sentence overlap region (≈ fraction of the
    previous chunk's tokens), or None when not even one sentence fits."""
    budget = fraction * prev_tokens
    taken = 0.0
    start: int | None = None
    for s, e in reversed(prev_atoms[1:]):  # never take ALL atoms (progress guarantee)
        t = count_tokens(canonical[s:e], tokenizer) - 2
        if taken + t > budget:
            break
        taken += t
        start = s
    return start


def _pack_atoms(
    canonical: str,
    atoms: list[tuple[int, int]],
    tokenizer,
    tmax: int,
    overlap_fraction: float,
) -> list[tuple[int, int]]:
    """Greedy sentence-atom packing into contiguous spans ≤ tmax tokens, with
    trailing-sentence overlap between adjacent chunks (char_start reflects the
    overlap start — spans stay true canonical spans)."""
    spans: list[tuple[int, int]] = []
    prev_range: tuple[int, int] | None = None  # atom index range of previous chunk
    prev_tokens = 0
    i = 0
    while i < len(atoms):
        start = atoms[i][0]
        if prev_range is not None:
            o = _overlap_start(
                canonical,
                atoms[prev_range[0] : prev_range[1]],
                prev_tokens,
                overlap_fraction,
                tokenizer,
            )
            if o is not None and count_tokens(canonical[o : atoms[i][1]], tokenizer) <= tmax:
                start = o
        j = i
        while j < len(atoms) and count_tokens(canonical[start : atoms[j][1]], tokenizer) <= tmax:
            j += 1
        if j == i:
            if start < atoms[i][0]:  # overlap made even the first atom overflow — drop it
                start = atoms[i][0]
                while (
                    j < len(atoms)
                    and count_tokens(canonical[start : atoms[j][1]], tokenizer) <= tmax
                ):
                    j += 1
            if j == i:
                j = i + 1  # single oversized atom (hard-cap checked later)
        end = atoms[j - 1][1]
        spans.append((start, end))
        prev_range = (i, j)
        prev_tokens = count_tokens(canonical[start:end], tokenizer)
        i = j
    return spans


# --- code path -------------------------------------------------------------------------

_CODE_BOUNDARY_RE = re.compile(r"^(def |class |@|function\b|func |fn |public |private |static )")


def _chunk_code(canonical: str, tokenizer, cfg: dict) -> list[dict]:
    """source_type=code: split at syntactic boundaries (top-level defs /
    blank-line groups) near `chunk.code_split_lines` (Design §4.2)."""
    split_lines = int(_cfgv(cfg, "chunk", "code_split_lines", 150))
    lines: list[tuple[int, int, str]] = []
    pos = 0
    for raw in canonical.splitlines(keepends=True):
        content = raw.rstrip("\n").rstrip("\r")
        lines.append((pos, pos + len(content), content))
        pos += len(raw)
    if not lines:
        return []

    def is_boundary(idx: int) -> bool:
        content = lines[idx][2]
        if not content.strip():
            return False
        if _CODE_BOUNDARY_RE.match(content):
            return True
        return idx > 0 and not lines[idx - 1][2].strip() and not content[0].isspace()

    starts = [0]
    for idx in range(1, len(lines)):
        span_lines = idx - starts[-1]
        if span_lines >= split_lines and (is_boundary(idx) or span_lines >= 2 * split_lines):
            starts.append(idx)
    out: list[dict] = []
    for k, sl in enumerate(starts):
        el = starts[k + 1] - 1 if k + 1 < len(starts) else len(lines) - 1
        while el > sl and not lines[el][2].strip():
            el -= 1  # drop trailing blank lines from the span
        s, e = _trim(canonical, lines[sl][0], lines[el][1])
        if s < e:
            out.append({"kind": "text", "start": s, "end": e, "section_path": None})
    return out


# --- main pure function -------------------------------------------------------------------


def chunk_document(
    canonical: str,
    *,
    doc_language: str,
    paragraph_langs: list,
    figures: list,
    quoted_spans: list,
    source_type: str,
    tokenizer,
    cfg: dict,
    frontmatter_spans: list | None = None,
    figure_text_spans: list | None = None,
    plain_text: bool = False,
    cap_count: Callable[[str], int] | None = None,
    held_spans: list[tuple[int, int, int]] | None = None,
    split_spans: list[tuple[int, int, int]] | None = None,
    runaway_spans: list[tuple[int, int, int]] | None = None,
    paragraph_context: list | None = None,
    fence_split_stats: Counter | None = None,
) -> list[ChunkDraft]:
    """Pure chunker over the canonical text (pinned Task 11 interface).

    `paragraph_context` (lane CODELABEL row CL-2) = langdetect's
    ``documents.meta.paragraph_context`` ([[start, end, kind, context], ...] per structural
    paragraph): a CODE-ONLY chunk takes its context label (:func:`chunk_language`, rule (d));
    absent (a document labelled before CL-2) the language rule is :func:`_span_language` as before.

    `figures` = normalize's placeholder list [{"path", "canon_start",
    "canon_end", "page"}]; `paragraph_langs` = langdetect's [[start, end, lang]]
    canonical spans; `quoted_spans` = [[start, end]] canonical spans (EML);
    `frontmatter_spans` = [[start, end]] canonical front-matter spans (OI-76) — a
    draft fully inside one gets `extract_eligible=False`, and a front-matter↔body
    transition is a hard chunk boundary. `figure_text_spans` = [[start, end]] canonical
    spans of the `figure` stage's machine-derived transcription bodies
    (`documents.meta.figure_text_spans`, A8/L2) — a draft fully inside one is marked
    `figure_derived`, which is what an OCR-transcription region quarantine's `retrievable`
    clear is scoped around (:func:`insert_params`); absent on a document the `figure` stage
    has not run for, which is the correct default. `plain_text` (OI-272) = the canonical text
    is VERBATIM plain text (a `.txt`), so ATX heading promotion is restricted (see
    `mdstruct.scan_markdown`); it is False for `.md` and for every parser-generated
    markdown. Raises ChunkTooLong when any text/table draft would exceed
    `chunk.hard_cap_tokens` — except that an oversized FENCE is line-split first
    (`_fence_atoms`, fold F1-2) rather than quarantining the document.

    `cap_count` (session 111 lane rrt, owner ruling R-110-11 E — a DARK lever): the token count
    every `chunk.hard_cap_tokens` comparison uses (the oversized-fence split and the
    `ChunkTooLong` check). `None` = the BGE-M3 `count_tokens` of `tokenizer` — today's chunking,
    byte-identical. `[chunk].cap_tokenizer = "qwen3-reranker"` passes the Qwen3-Reranker count
    (:func:`cap_counter_for`) so chunks are capped by the reranker's own count at the same
    number. Packing to `target_tokens_max` and the stored `token_count` stay BGE-M3 (the
    embedder's count) under either value.

    `held_spans` (session 125 plan pcov D5, lever `[chunk] region_span_boundary`): `[(lo, hi, page)]`
    canonical spans of the pages under an open quarantined region row (:func:`held_page_spans`). Each
    is a HARD packing boundary (a fourth group key in `emit_run`) and every atom or table/code span that
    STRADDLES one of its edges is split there, so no chunk carries text of a held page under another
    page's key -- the page-key hide then covers the page's whole text (OI-623). `None` or `[]` = today's
    chunking, byte-identical.

    `split_spans` (OI-625, owner ruling R-125-3; passed by :func:`prepare_chunks` only under the same lever):
    `[(lo, hi, page)]` canon spans of the pages carrying an OCR-failure region code
    (:func:`ocr_failure_page_spans`). A text/table span over the hard cap that lies WHOLLY inside one is
    hard-split by length (:func:`_hard_split_raw`) instead of raising `ChunkTooLong`; its pieces carry
    `hard_split=True`. `None` or `[]` = today's chunking, byte-identical.

    `runaway_spans` (OI-1348; under the same lever): the OCR_RUNAWAY pages among them. The headings of a counting loop
    on one start no section (:func:`_counting_page_spans`).

    `[chunk] fence_split` (codesplit ROW 2, OI-606 / owner ruling R-122-34; km.toml-only, strict bool,
    default false = today's chunking byte for byte; :func:`fence_split_settings`): a CODE fence of the shared
    scanner at or above `fence_split_min_tokens` becomes its own chunk, carrying up to
    `fence_split_carry_tokens` of the preceding prose (whole sentences, never across a heading or a hard
    group boundary, only while it fits the hard cap). A run that is carried WHOLE is absorbed into the code
    chunk rather than emitted as a chunk the code chunk contains. `source_type=code` is out of reach.
    `fence_split_stats` (instrument seam, never passed by the stage): a Counter the lever path increments
    (`split`, `carried`, `no_carry`, `no_carry_hard_cap`, `absorbed`, `not_split_straddle`).
    """
    frontmatter_spans = frontmatter_spans or []
    figure_text_spans = figure_text_spans or []
    if not canonical.strip():
        return []
    tmax = int(_cfgv(cfg, "chunk", "target_tokens_max", 900))
    overlap_fraction = float(_cfgv(cfg, "chunk", "overlap_fraction", 0.15))
    hard_cap = int(_cfgv(cfg, "chunk", "hard_cap_tokens", 8192))
    mixed_fraction = float(_cfgv(cfg, "langdetect", "mixed_secondary_fraction", 0.2))
    fc = cfg_first_class(cfg)
    sent_split = sentence_split_regex(cfg)
    fence_split = fence_split_settings(cfg)  # a bad value fails loudly, lever ON or OFF
    heading_merge = bare_heading_merge_enabled(cfg)  # OI-522: likewise
    fig_by_start = {int(f["canon_start"]): f for f in figures}

    if source_type == "code":
        raw = _chunk_code(canonical, tokenizer, cfg)
    else:
        raw = _chunk_markdown(
            canonical,
            tokenizer,
            cfg,
            tmax,
            overlap_fraction,
            quoted_spans,
            frontmatter_spans,
            sent_split,
            plain_text,
            figure_text_spans,
            cap_count,
            held_spans,
            fence_split if fence_split.enabled else None,
            fence_split_stats,
            heading_merge,
            runaway_spans,
        )
    if held_spans:
        # Tables and the code path emit spans directly (no `emit_run` grouping): split any that
        # straddles a held edge. A text span is already inside one group, so this is a no-op for it.
        raw = _split_raw_at_held_edges(canonical, raw, held_spans)
    if split_spans:
        raw = _hard_split_raw(
            canonical,
            raw,
            split_spans,
            figure_text_spans,
            tokenizer,
            tmax,
            hard_cap,
            cap_count,
        )

    drafts: list[ChunkDraft] = []
    # CL-3 (plan 3.3): the CODE fences of the ONE shared scanner over this canon, read once.
    code_fs = code_spans(canonical)
    for r in sorted(raw, key=lambda r: (r["start"], r["end"])):
        start, end = r["start"], r["end"]
        body = canonical[start:end]
        tokens = count_tokens(body, tokenizer)
        kind = r["kind"]
        image_path = None
        caption_lang: str | None = None
        if kind == "visual":
            fig = fig_by_start.get(start)
            if fig is not None:
                image_path = fig["path"]
                # OI-497 / FC-1 (controller calls D1 = L-a, D2 = W-1): the figure chunk's label
                # is its STORED CAPTION's detected language, stamped by langdetect
                # (`langdetect.caption_language`). embed later swaps the caption in as the
                # chunk's text (`_SET_VISUAL_SQL`, UPDATE OF text), and the FTS trigger re-fires
                # on that UPDATE with this label. Absent key (a document langdetect has not
                # re-run for) -> today's rule below, unchanged.
                stamped = fig.get("caption_language")
                if isinstance(stamped, str) and stamped:
                    caption_lang = stamped
            else:
                # A placeholder-shaped line with NO figures-meta entry is body
                # text that merely looks like the token: downgrade to a text
                # draft so a phantom image_path can never reach the embed
                # stage (review T11-R5); image_path comes from figure meta
                # only (pinned Task 11 rule).
                kind = "text"
        capped = tokens if cap_count is None else cap_count(body)
        if kind != "visual" and capped > hard_cap:
            detail = {
                "kind": kind,
                "char_start": start,
                "char_end": end,
                "token_count": tokens,
                "hard_cap_tokens": hard_cap,
            }
            if cap_count is not None:  # lane rrt: only under the non-default lever value
                detail["cap_tokenizer"] = getattr(cap_count, "kind", "custom")
                detail["cap_token_count"] = capped
            raise ChunkTooLong(detail)
        drafts.append(
            ChunkDraft(
                seq=len(drafts),
                kind=kind,
                text=body,
                char_start=start,
                char_end=end,
                # OI-336's veto is WIRED, and only under the CORRECTED rule (W8-4 step 5
                # row B). W8-3 lane Z landed the predicate unwired because its D-IMPL-191
                # demonstration FAILED — 17 RU/EN-labelled chunks moved against a
                # pre-registered 0, unchanged by the post-hoc dominance clause. The corrected
                # rule, pre-registered at `docs/plans/wave-8/w8-3/lane-Z-plan.md` §2.6a, was
                # demonstrated on the PARAGRAPH-VOTE substrate — the real stored
                # `documents.meta.paragraph_langs` replayed through this very function — and
                # PASSED: on 23,238 chunks of the E-final corpus the registered
                # `minority_owned` class moves 0 under `corrected` while the KNOWN-WORSE arm
                # (`rule="round2"`, HEAD's predicate) moves 14 of them, and the only movers
                # are the three pre-registered dominant-owned seqs (154 `en->zh`, 148
                # `en->ar`, 65 `en->ja`). Reading:
                # `eval/reports/session-101/step5/oi336/demonstration.json`.
                # `rule="corrected"` is named EXPLICITLY: the parameter's default is the
                # PRE-WIRING predicate (`pre_wiring`, an alias of `round2` — the one whose
                # demonstration FAILED), and a default is not a decision.
                # Pinned by `tests/unit/common/test_unique_script_owner_veto.py`.
                # CL-2 rule (d): `chunk_language` is `_span_language` (same args, same
                # `rule="corrected"`) except for a CODE-ONLY chunk, which takes its context.
                language=chunk_language(
                    start,
                    end,
                    paragraph_langs,
                    paragraph_context,
                    doc_language,
                    mixed_fraction,
                    fc,
                    body=body,
                    rule="corrected",
                )
                if caption_lang is None
                else caption_lang,
                section_path=r.get("section_path"),
                quoted=_fully_quoted(start, end, quoted_spans),
                image_path=image_path,
                token_count=tokens,
                extract_eligible=(
                    not _fully_frontmatter(start, end, frontmatter_spans)
                    and bool(r.get("extract_eligible", True))
                ),
                graphic_dropped=bool(r.get("graphic_dropped", False)),
                figure_derived=(
                    (kind == "visual" and image_path is not None)
                    or _figure_text_derived(start, end, body, figure_text_spans)
                ),
                hard_split=bool(r.get("hard_split", False)),
                # CL-3: visual and marker drafts never carry the attribute (0 / []).
                **_code_attr_fields(
                    code_fs, start, end, kind, bool(r.get("graphic_dropped", False))
                ),
            )
        )
    return drafts


def _chunk_markdown(
    canonical: str,
    tokenizer,
    cfg: dict,
    tmax: int,
    overlap_fraction: float,
    quoted_spans: list,
    frontmatter_spans: list | None = None,
    sent_split: re.Pattern[str] | None = None,
    plain_text: bool = False,
    figure_text_spans: list | None = None,
    cap_count: Callable[[str], int] | None = None,
    held_spans: list[tuple[int, int, int]] | None = None,
    fence_split: FenceSplit | None = None,
    fence_split_stats: Counter | None = None,
    heading_merge: bool = False,
    runaway_spans: list[tuple[int, int, int]] | None = None,
) -> list[dict]:
    frontmatter_spans = frontmatter_spans or []
    figure_text_spans = figure_text_spans or []
    held = held_spans or []
    sent_split = sent_split if sent_split is not None else sentence_split_regex(cfg)
    blocks = scan_markdown(canonical, plain_text=plain_text)
    hard_cap = int(_cfgv(cfg, "chunk", "hard_cap_tokens", 8192))
    counting = _counting_page_spans(blocks, runaway_spans or [], cfg)
    callouts = _callout_vocabulary(cfg)
    raw: list[dict] = []
    heading_stack: list[_HeadingEntry] = []
    run_atoms: list[tuple[int, int]] = []
    # Codesplit ROW 2: only with the lever ON is anything below read or recorded (OFF = today).
    split_on = fence_split is not None and fence_split.enabled
    split_fences = _split_candidate_fences(canonical) if split_on else {}
    para_atoms: set[tuple[int, int]] = set()  # the run's atoms that came from a `para` block
    heading_atoms: set[tuple[int, int]] = (
        set()
    )  # OI-522: atoms that are a heading block (lever ON only)
    stats: Counter = fence_split_stats if fence_split_stats is not None else Counter()

    def section_path() -> str | None:
        # A blank heading (`##  `) holds a stack level but contributes no component —
        # an empty segment would otherwise reach the extractor as `A >  > B`.
        return " > ".join(h.text for h in heading_stack if h.text.strip()) or None

    def push_heading(level: int, info: str) -> None:
        """OI-154 defect 2 — see the heading-stack note above."""
        callout = _normalize_heading_label(info) in callouts
        while heading_stack:
            top = heading_stack[-1]
            if top.level > level or (top.level == level and (not callout or top.callout)):
                heading_stack.pop()
            else:
                break
        heading_stack.append(_HeadingEntry(level=level, text=info, callout=callout))

    def emit_run() -> None:
        nonlocal run_atoms
        atoms, run_atoms = run_atoms, []
        # OI-196: cut atoms at quoted-span edges FIRST, so every atom is wholly inside
        # or wholly outside a quote and the grouping below can express the right answer.
        # No-op when quoted_spans is empty.
        if quoted_spans:
            atoms = [
                piece
                for a_start, a_end in atoms
                for piece in _split_on_quote_boundaries(canonical, a_start, a_end, quoted_spans)
            ]
        if held:
            # Plan pcov D5 (ii): cut atoms at every held page edge FIRST (the quote-split shape), so a
            # fence opened on page P-1 and closed on held page P becomes two atoms, one per side.
            atoms = [
                piece
                for a_start, a_end in atoms
                for piece in _split_on_edges(canonical, a_start, a_end, _held_edges(held))
            ]
        path = section_path()
        # quoted-span, front-matter AND figure-text-body boundaries are hard boundaries
        # (OI-76; the figure-text key is round-1 fold B1): pack contiguous same-state groups
        # separately, no overlap across a quote, a front-matter↔body transition, or the edge
        # of a figure-text body (same safety as quoted, chunk.py:24-25). Without the third key
        # a fence is only an unbreakable ATOM: on a mid-document recovered page the fence
        # packed together with the NEXT page's prose into ONE chunk, keyed to the abstained
        # page, whose content span straddles the body -- so the transcription was not
        # figure-derived (hidden by the region row) and the next page's good text was hidden
        # with it. With the key the fence is always its own chunk, the next page's prose
        # starts its own chunk, and the Python containment test agrees with the SQL twin.
        groups: list[list[tuple[int, int]]] = []
        state: object = ...
        for atom in atoms:
            st = (
                _quote_group(atom[0], atom[1], quoted_spans),
                _fully_frontmatter(atom[0], atom[1], frontmatter_spans),
                _figure_text_group(atom[0], atom[1], figure_text_spans),
                _held_group(atom[0], atom[1], held),
            )
            if st != state:
                groups.append([])
                state = st
            groups[-1].append(atom)
        for group in groups:
            for start, end in _pack_atoms(canonical, group, tokenizer, tmax, overlap_fraction):
                raw.append({"kind": "text", "start": start, "end": end, "section_path": path})

    def atom_state(s: int, e: int) -> tuple:
        """``emit_run``'s group key of one atom (the four hard boundaries)."""
        return (
            _quote_group(s, e, quoted_spans),
            _fully_frontmatter(s, e, frontmatter_spans),
            _figure_text_group(s, e, figure_text_spans),
            _held_group(s, e, held),
        )

    def atom_whole(s: int, e: int) -> bool:
        """No quote edge and no held-page edge cuts the atom (``emit_run`` would keep it whole)."""
        return (
            len(_split_on_quote_boundaries(canonical, s, e, quoted_spans)) == 1
            and len(_split_on_edges(canonical, s, e, _held_edges(held))) == 1
        )

    def _fence_split_start(b, atoms: list[tuple[int, int]]) -> int | None:
        """Codesplit ROW 2: the char_start of the split code chunk, or None = not split (today's path).

        Split iff the block is a CODE fence of the shared scanner whose BGE-M3 count is >=
        ``fence_split_min_tokens`` and whose atom(s) lie in ONE group with no quote / held edge inside
        (a straddling fence keeps today's handling, counted ``not_split_straddle``). The start is
        moved back over the trailing SENTENCE atoms of the run's preceding ``para`` block(s) — never
        over a heading or fence atom, never across a quote / front-matter / figure-text / held-page
        boundary — while the carried text stays within ``fence_split_carry_tokens`` (BGE-M3), and only
        if carry + first fence piece fits ``hard_cap_tokens`` by the CAP count (else no carry,
        counted ``no_carry_hard_cap``)."""
        assert fence_split is not None
        f = split_fences.get(b.start)
        if f is None or f.end != b.end:
            return None
        if count_tokens(canonical[b.start : b.end], tokenizer) < fence_split.min_tokens:
            return None
        state = atom_state(*atoms[0])
        if not all(atom_whole(s, e) and atom_state(s, e) == state for s, e in atoms):
            stats["not_split_straddle"] += 1
            return None
        stats["split"] += 1
        start = atoms[0][0]
        best = start
        last_end: int | None = None
        for s, e in reversed(run_atoms):
            if (s, e) not in para_atoms or not atom_whole(s, e) or atom_state(s, e) != state:
                break
            if last_end is None:
                last_end = e
            if count_tokens(canonical[s:last_end], tokenizer) > fence_split.carry_tokens:
                break
            best = s
        if best == start:
            stats["no_carry"] += 1
            return start
        body = canonical[best : atoms[0][1]]
        if (cap_count(body) if cap_count is not None else count_tokens(body, tokenizer)) > hard_cap:
            stats["no_carry_hard_cap"] += 1
            return start
        stats["carried"] += 1
        return best

    def pending_heading_start(
        state: tuple, limit: int, end: int, *, cap: bool = False
    ) -> int | None:
        """OI-522 (``[chunk] bare_heading_merge`` ON only): the run's start when the run is HEADING-ONLY
        (every atom a heading block, none cut by a quote / held edge, all in the next unit's ``state``)
        and ``canonical[start:end]`` fits ``limit`` -- by the BGE-M3 count, or by the CAP count when
        ``cap``. Else None = today's path (the run is emitted as its own chunk)."""
        if not heading_merge or not run_atoms:
            return None
        if not all(
            a in heading_atoms and atom_whole(*a) and atom_state(*a) == state for a in run_atoms
        ):
            return None
        start = run_atoms[0][0]
        # Review r1 MINOR-1: the MERGED span must carry the same keys too. Per-atom keys are not enough: two
        # front-matter headings in two DISJOINT front-matter spans both key FM=True, but no single span
        # contains their merge, so the merged draft would turn extraction-ELIGIBLE (the same holds for two
        # quote spans, or a figure-text body / held page lying in the gap).
        if atom_state(start, end) != state:
            return None
        body = canonical[start:end]
        n = cap_count(body) if cap and cap_count is not None else count_tokens(body, tokenizer)
        return start if n <= limit else None

    for b in blocks:
        if b.kind == "heading" and any(lo <= b.start and b.end <= hi for lo, hi in counting):
            run_atoms.append((b.start, b.end))  # OI-1348: a line of a counting loop, no section
        elif b.kind == "heading":
            # OI-522: with the lever ON a heading-only run is carried into this heading's run (bounded by
            # target_tokens_max) instead of becoming a bare-heading chunk.
            if pending_heading_start(atom_state(b.start, b.end), tmax, b.end) is None:
                emit_run()
            push_heading(b.level, b.info)
            run_atoms.append((b.start, b.end))
            if heading_merge:
                heading_atoms.add((b.start, b.end))
        elif b.kind == "para":
            sentences = _sentence_spans(canonical, b.start, b.end, sent_split)
            run_atoms.extend(sentences)
            if split_on:
                para_atoms.update(sentences)
        elif b.kind == "fence":
            # unbreakable atom (merges with nearby text) unless it cannot fit at all
            atoms = _fence_atoms(canonical, b.start, b.end, tokenizer, tmax, hard_cap, cap_count)
            if split_on and fence_split is not None:
                carry_start = _fence_split_start(b, atoms)
                if carry_start is not None and carry_start == atoms[0][0]:
                    # OI-522: no prose carried -- carry a pending heading-only run instead (hard-cap
                    # checked by the CAP count, as the prose carry is); the run is then absorbed below.
                    head = pending_heading_start(
                        atom_state(*atoms[0]), hard_cap, atoms[0][1], cap=True
                    )
                    if head is not None:
                        carry_start = head
                if carry_start is not None:
                    path = section_path()
                    carried = [a for a in run_atoms if a[0] >= carry_start and a[1] <= b.start]
                    if carried and len(carried) == len(run_atoms):
                        # The whole run is carried: its own chunk would lie wholly inside the code
                        # chunk (a duplicate retrieval unit), so it is absorbed, not emitted.
                        run_atoms = []
                        stats["absorbed"] += 1
                    else:
                        emit_run()
                    for k, (s, e) in enumerate(atoms):
                        raw.append(
                            {
                                "kind": "text",
                                "start": carry_start if k == 0 else s,
                                "end": e,
                                "section_path": path,
                            }
                        )
                    continue
            run_atoms.extend(atoms)
        elif b.kind == "table":
            tspans = _table_spans(canonical, b.start, b.end, tokenizer, tmax)
            # OI-522: a pending heading-only run starts the table's FIRST row-group chunk (hard-cap checked
            # by the CAP count: a full first row group already sits at target_tokens_max, and the heading
            # is a few tokens); the row-group header stays the table's own first pipe row
            # (km.common.tablegroups reads the first PIPE line, not the first line).
            head = pending_heading_start(
                atom_state(b.start, b.end), hard_cap, tspans[0][1], cap=True
            )
            if head is None:
                emit_run()
            else:
                run_atoms = []
            for k, (start, end) in enumerate(tspans):
                raw.append(
                    {
                        "kind": "table",
                        "start": head if (k == 0 and head is not None) else start,
                        "end": end,
                        "section_path": section_path(),
                    }
                )
        elif b.kind == "figure":
            emit_run()
            raw.append(
                {"kind": "visual", "start": b.start, "end": b.end, "section_path": section_path()}
            )
        elif b.kind == "graphic_dropped":
            # A8 (OI-252), design §3 build item 1. The drop marker stays IN canonical text
            # — a human reading the canon sees the hole, and so does any retrieval snippet
            # whose span crosses it — but it is not extractor input: a bracketed token
            # yields no claim and costs window. Its own chunk (never merged into a
            # neighbouring run) so the span the marker occupies is exactly the chunk's.
            # OI-323 / D-IMPL-272: that chunk is NOT itself a retrieval candidate — it lands
            # `graphic_dropped=true` and `retrievable=false` in `insert_params`, is skipped
            # by the embed stage, and is excluded from every chunk tally.
            emit_run()
            raw.append(
                {
                    "kind": "text",
                    "start": b.start,
                    "end": b.end,
                    "section_path": section_path(),
                    "extract_eligible": False,
                    "graphic_dropped": True,
                }
            )
    emit_run()
    return raw


# --- stage handler ---------------------------------------------------------------------


@dataclass(frozen=True)
class ChunkDocInfo:
    """The documents-row slice the chunk stage needs."""

    doc_id: uuid.UUID
    sha256: str
    source_type: str
    language: str
    meta: dict
    page_count: int | None
    #: raw documents.ext; with `meta` it answers the `.txt`-vs-`.md` question the
    #: plain-text ATX guard needs (OI-272). Defaulted so the many constructions in
    #: tests and eval tools keep working.
    ext: str = ""
    #: W11-5 (DESIGN-TITLES r3.1 s5): documents.filename, read for the title pick's file-name skip only (a file
    #: title that merely repeats the file name is not shown). Defaulted like ``ext``.
    filename: str = ""


@dataclass
class ChunkPrep:
    """prepare() → commit() carrier."""

    drafts: list[ChunkDraft]
    page_count: int | None
    too_long: dict | None = None  # ChunkTooLong detail → CHUNK_TOO_LONG quarantine (P-13)
    # OI-76 rollup fields (documents.meta.frontmatter, filled in at chunk commit).
    frontmatter_present: bool = False  # normalize detected front-matter spans for this doc
    frontmatter_chunk_count: int = 0  # chunks marked extraction-ineligible
    frontmatter_skipped: bool = False  # fail-open guard aborted suppression
    #: E8 §A5 / OI-29: text+table chunks packed ABOVE `chunk.target_tokens_max`. Advisory —
    #: it never quarantines and never blocks the stage; it exists so the 900 -> 8,000-token
    #: band that the single-oversized-atom branch emits is a number an operator can see.
    oversized_chunks: int = 0
    #: Plan pcov D5 (lever ``[chunk] region_span_boundary`` ON only): ``{page: (lo, hi)}`` canon spans
    #: from the spanmap prepare read, so commit can re-check the landing against the regions it re-reads
    #: in its own transaction. ``None`` with the lever OFF -- commit then checks nothing (today).
    page_spans: dict[int, tuple[int, int]] | None = None
    #: OI-625: ``[(seq, page)]`` of the drafts hard-split on an OCR-failure page, and the OCR-failure codes
    #: covering those pages -- the ``documents.meta.chunk_hard_split`` carrier commit writes. Empty = none.
    hard_split: list[tuple[int, int | None]] = field(default_factory=list)
    hard_split_codes: list[str] = field(default_factory=list)
    #: W11-5 (owner R-147-10 A; DESIGN-TITLES r3.1 s5): the display-title pick over THIS run's drafts, computed by
    #: ``ChunkHandler.prepare`` (km.titles.pick.pick_for_chunk; never raises) and written by commit in a SAVEPOINT
    #: before gate B. ``None`` = a prep built outside the stage's prepare: commit then computes it itself from the
    #: same drafts, so a re-chunk never keeps a stale title.
    title_pick: Any = None


_tokenizers: dict[str, object] = {}

#: `[chunk].cap_tokenizer` values (session 111 lane rrt, owner ruling R-110-11 E). km.toml-only
#: (`is_admin_editable("chunk.cap_tokenizer")` is False — probed and committed). ABSENT or
#: `"bge-m3"` = today's chunking, byte-identical; `"qwen3-reranker"` caps every chunk at
#: `hard_cap_tokens` by the Qwen3-Reranker tokenizer's count (`[rerank].qwen3_tokenizer_path`),
#: so a chunk the reranker reads cannot exceed the window the cap was set for. DARK: the flip is
#: a Wave 9 re-chunk runbook row (the controller's), never this lane's.
CAP_TOKENIZER_BGE_M3 = TOKENIZER_BGE_M3
CAP_TOKENIZER_QWEN3 = TOKENIZER_QWEN3_RERANKER
CAP_TOKENIZERS = frozenset({CAP_TOKENIZER_BGE_M3, CAP_TOKENIZER_QWEN3})
#: Loaded Qwen3 cap tokenizers, keyed by path. No lock (Fable r1 NIT 7): a chunk worker is one
#: process running one job at a time, so a concurrent double-load cannot occur there; at worst a
#: threaded caller would load the same file twice and keep one — never a wrong count.
_cap_tokenizers: dict[str, object] = {}


class _QwenCapCount:
    """The Qwen3-Reranker token count of a chunk body (no specials — the count
    `km.common.llm.rerank_pair_tokens` uses for the passage side)."""

    kind = CAP_TOKENIZER_QWEN3

    def __init__(self, tokenizer: Any):
        self._tok = tokenizer

    def __call__(self, text: str) -> int:
        return len(self._tok.encode(text, add_special_tokens=False).ids)


def cap_counter_for(cfg: dict) -> Callable[[str], int] | None:
    """Resolve `[chunk].cap_tokenizer` to the count `chunk_document(cap_count=…)` takes.

    `None` for the default (absent / `"bge-m3"`): the chunker then runs exactly today's code
    path. `"qwen3-reranker"`: the pinned Qwen3 tokenizer, loaded once per path; a missing file
    or an unknown value RAISES `ConfigError` (fail loud, like `get_tokenizer`) — never a silent
    fallback to the BGE count, which would chunk under the cap the operator switched away from.
    """
    kind = (cfg.get("chunk") or {}).get("cap_tokenizer", CAP_TOKENIZER_BGE_M3)
    if kind not in CAP_TOKENIZERS:
        raise ConfigError(
            f"[chunk].cap_tokenizer = {kind!r} — must be one of {sorted(CAP_TOKENIZERS)}"
        )
    if kind == CAP_TOKENIZER_BGE_M3:
        return None
    path = tokenizer_path(cfg, TOKENIZER_QWEN3_RERANKER)
    if path is None or not path.is_file():
        raise ConfigError(
            f"[chunk].cap_tokenizer = {kind!r} but the Qwen3-Reranker tokenizer is not at "
            f"{path} — run deploy/fetch-models.sh / set [rerank].qwen3_tokenizer_path"
        )
    key = str(path)
    tok = _cap_tokenizers.get(key)
    if tok is None:
        from tokenizers import Tokenizer  # lazy: the wheel is only needed when the lever is on

        tok = Tokenizer.from_file(key)
        _cap_tokenizers[key] = tok
    return _QwenCapCount(tok)


def _tokenizer_for(cfg: dict) -> object:
    key = str(cfg.get("chunk", {}).get("tokenizer_path", ""))
    tok = _tokenizers.get(key)
    if tok is None:
        tok = get_tokenizer(cfg)  # fail-loud ConfigError with fetch instructions
        _tokenizers[key] = tok
    return tok


_DOC_ROW_SQL = sqltext(
    "SELECT sha256, source_type, language, meta, page_count, ext, filename FROM km.documents"
    " WHERE doc_id = :d"
)


def _load_doc(doc_id: uuid.UUID, conn: Connection | None = None) -> ChunkDocInfo:
    """Short-connection documents-row read (prepare phase; no writes).

    ``conn`` (codelabel CL-4's C6 check): read on the CALLER's connection instead, so a full
    langdetect -> chunk cascade run inside one rolled-back transaction sees its own langdetect
    write. Production (the stage's prepare) passes nothing — the short connection, as before."""
    if conn is None:
        from km.common.db import get_engine

        with get_engine().connect() as own:
            row = own.execute(_DOC_ROW_SQL, {"d": doc_id}).mappings().one()
    else:
        row = conn.execute(_DOC_ROW_SQL, {"d": doc_id}).mappings().one()
    return ChunkDocInfo(
        doc_id=doc_id,
        sha256=row["sha256"],
        source_type=str(row["source_type"]),
        language=str(row["language"] or "und"),
        meta=dict(row["meta"] or {}),
        page_count=row["page_count"],
        ext=str(row["ext"] or ""),
        filename=str(row["filename"] or ""),
    )


def _title_pick(doc: ChunkDocInfo, prep: ChunkPrep, ctx: StageContext) -> Any:
    """W11-5: the prepare-side display-title pick (km.titles.pick; never raises). Imported lazily (km.titles reaches
    km.ingest.eml, which imports the parse module)."""
    from km.titles.pick import pick_for_chunk

    return pick_for_chunk(
        ext=doc.ext,
        source_type=doc.source_type,
        filename=doc.filename,
        meta=doc.meta,
        drafts=prep.drafts,
        toml=ctx.config.toml,
    )


def _write_title_pick(
    conn: Connection, doc_id: uuid.UUID, prep: ChunkPrep, ctx: StageContext
) -> None:
    """W11-5: write the pick in the stage transaction (savepoints inside; never raises). A prep without a pick (built
    outside ``ChunkHandler.prepare``) is computed here from the same drafts and the row read on THIS connection."""
    from km.titles.pick import TitlePick, pick_for_chunk, write_pick

    pick = prep.title_pick
    if pick is None:
        try:
            with conn.begin_nested():  # a failed read must not abort the stage transaction
                doc = _load_doc(doc_id, conn)
            pick = pick_for_chunk(
                ext=doc.ext,
                source_type=doc.source_type,
                filename=doc.filename,
                meta=doc.meta,
                drafts=prep.drafts,
                toml=ctx.config.toml,
            )
        except Exception as exc:  # noqa: BLE001 — a title must never fail the stage (DESIGN-TITLES s5, R2)
            pick = TitlePick(kind="error", error=type(exc).__name__, where="commit")
    write_pick(conn, doc_id, pick, stage="chunk")


def apply_frontmatter_guard(drafts: list[ChunkDraft], fm_cfg: dict) -> tuple[int, bool]:
    """Fail-open floor (OI-76, invariant 4 / OI-29). Operates over the eligible
    (text/table, non-quoted) chunk set and MUTATES ``extract_eligible``:

    - ≤ ``min_eligible_chunks - 1`` eligible chunks → suppress NOTHING (a 1-2 page
      cover memo legitimately mostly front-matter is exactly the case to leave alone);
    - > ``fail_open_fraction`` of eligible chunks would be front-matter → ABORT
      suppression for the whole doc, keep the junk (better the 14% inflation than a
      lost doc).

    Returns ``(frontmatter_chunk_count, skipped)`` for the per-doc rollup."""
    min_eligible = int(fm_cfg.get("min_eligible_chunks", 4)) if isinstance(fm_cfg, dict) else 4
    frac = float(fm_cfg.get("fail_open_fraction", 0.8)) if isinstance(fm_cfg, dict) else 0.8
    eligible = [cd for cd in drafts if cd.kind in ("text", "table") and not cd.quoted]
    n = len(eligible)
    fm = [cd for cd in eligible if not cd.extract_eligible]
    if n < min_eligible or (n > 0 and len(fm) > frac * n):
        for cd in drafts:
            # A8: a drop marker is never restored. Its ineligibility is not a
            # front-matter judgement that this floor may overrule — it is what the marker
            # IS (a bracketed token, no claim in it), so the fail-open bias does not apply.
            if not cd.graphic_dropped:
                cd.extract_eligible = True
        return 0, True
    return len([cd for cd in fm if not cd.graphic_dropped]), False


def mark_collapsed_rows(
    drafts: list[ChunkDraft], *, detect: Callable[[str], bool] = has_run
) -> list[ChunkDraft]:
    """OI-1226 (owner ruling R-147-122): mark every ``text`` draft that holds collapsed numbered table rows.

    Sets ``ChunkDraft.collapsed_rows`` only — NEVER ``extract_eligible`` (review m-11 (a)): the flip itself is applied
    by :func:`insert_params`, beside the S76 flip, so :func:`apply_frontmatter_guard`'s fail-open floor can never undo
    it on a short document. Table, visual and ``[[GRAPHIC-DROPPED …]]`` drafts are never read. ``detect`` is the test
    kit's seam (the design's discarded rules); production passes none. Returns the marked drafts.

    AN EXCEPTION FROM ``detect`` PROPAGATES, on purpose (controller ruling D-2175 on code review c-6: a loud failure is
    accepted, no fail-open): ``prepare_chunks`` raises before the commit, so nothing of the run is stored, and the chunk
    job is retried, then FAILED in plain sight. Failing open would mint claims from the very passage this rule holds
    back, without a trace."""
    marked: list[ChunkDraft] = []
    for cd in drafts:
        if cd.kind == "text" and not cd.graphic_dropped and detect(cd.text):
            cd.collapsed_rows = True
            marked.append(cd)
    return marked


def collapsed_rows_drafts(
    drafts: list[ChunkDraft],
    regions: list[QuarantinedRegion] | list[tuple[int, int]],
) -> list[ChunkDraft]:
    """The drafts :func:`insert_params` lands searchable-only BECAUSE of OI-1226, for the commit-time rollup.

    The same question the INSERT answers, asked of the same drafts (the :func:`searchable_only_drafts` discipline): a
    draft that was ALREADY ineligible (front matter, a figure recovery the S76 flip holds, an OI-625 hard-split piece, a
    drop marker) was not flipped by this rule, so it is never listed — the rollup's ``seqs`` is an exact reversal list
    that can never re-enable front matter."""
    regs = [_as_region(r) for r in regions]
    return [
        cd
        for cd in drafts
        if cd.collapsed_rows
        and cd.extract_eligible
        and not _on_exempt_region(cd, regs)
        and not cd.hard_split
    ]


def count_oversized(drafts: list[ChunkDraft], tmax: int) -> int:
    """Packed text/table chunks above ``chunk.target_tokens_max`` (D1 §1.6 defect 3).

    ``visual`` drafts are excluded: a figure placeholder is a span, not packed prose, and the
    packer's ceiling never applied to it (``chunk_document`` skips the hard cap for visuals too,
    chunk.py:498).
    """
    return sum(1 for cd in drafts if cd.kind in ("text", "table") and cd.token_count > tmax)


def oversized_histograms(drafts: list[ChunkDraft], tmax: int) -> dict[str, dict[str, int]]:
    """``{"oversized_by_language": {...}, "oversized_by_kind": {...}}`` over exactly the drafts
    :func:`count_oversized` counts (review m6). The registry note reads a standing non-zero
    count on ONE language as the signal, and a single-row `table` the packer cannot cut is a
    different fact from packed prose overshooting — neither is legible from a bare count."""
    by_language: Counter[str] = Counter()
    by_kind: Counter[str] = Counter()
    for cd in drafts:
        if cd.kind in ("text", "table") and cd.token_count > tmax:
            by_language[cd.language] += 1
            by_kind[cd.kind] += 1
    return {
        "oversized_by_language": dict(sorted(by_language.items())),
        "oversized_by_kind": dict(sorted(by_kind.items())),
    }


def _read_regions(doc_id: uuid.UUID) -> list[QuarantinedRegion]:
    """Short-connection read of the document's open region rows (prepare has no Connection)."""
    from km.common.db import get_engine

    with get_engine().connect() as conn:
        return _chunk_boundary_regions(conn, doc_id)


def prepare_chunks(
    doc: ChunkDocInfo, ctx: StageContext, *, regions: list[QuarantinedRegion] | None = None
) -> ChunkPrep:
    """Prepare-side work: read canonical + spanmap, build drafts, resolve pages.

    Plan pcov D5: with ``[chunk] region_span_boundary`` ON the document's open region rows are read
    here (``regions`` is the tests' injection seam; production reads them on a short connection) and
    every quarantined page's span becomes a hard chunk boundary. With the lever OFF ``regions`` is
    ignored and nothing is read -- today's chunking, byte for byte. OI-626: the read is
    :func:`_chunk_boundary_regions`, so a force-accepted ('degraded') OCR-failure page stays a boundary
    and a split span on a re-chunk."""
    # Local import: km.ingest.parse pulls PyMuPDF/numpy, and km.ingest.chunk is
    # imported by tooling that has no reason to need them.
    from km.ingest.parse import is_plain_text_source

    cfg = ctx.config.toml
    boundary = region_span_boundary_enabled(cfg)  # stage start: a bad value fails loudly
    collapsed = collapsed_rows_enabled(cfg)  # OI-1226 lever, stage start: a bad value fails loudly
    txt_path, _ = canon_paths(Path(ctx.derived_dir), doc.sha256)
    canonical = read_canon_file(txt_path)
    spanmap = read_spanmap(Path(ctx.derived_dir), doc.sha256)
    page_spans: dict[int, tuple[int, int]] | None = None
    held: list[tuple[int, int, int]] | None = None
    split: list[tuple[int, int, int]] | None = None
    runaway: list[tuple[int, int, int]] | None = None
    regs: list[QuarantinedRegion] = []
    if boundary:
        page_spans = page_spans_of(spanmap)
        regs = [
            _as_region(r) for r in (regions if regions is not None else _read_regions(doc.doc_id))
        ]
        held = held_page_spans(page_spans, regs)
        # OI-625: the OCR-failure pages among them -- an over-cap span wholly inside one is hard-split by
        # length. Needs the boundary: only with it is every span page-contained.
        split = ocr_failure_page_spans(page_spans, regs)
        runaway = held_page_spans(
            page_spans, [r for r in regs if r.quarantine_code == "OCR_RUNAWAY"]
        )
    fm_spans = doc.meta.get("frontmatter_spans_canonical") or []
    try:
        drafts = chunk_document(
            canonical,
            doc_language=doc.language,
            paragraph_langs=doc.meta.get("paragraph_langs") or [],
            figures=doc.meta.get("figures") or [],
            quoted_spans=doc.meta.get("quoted_spans_canonical") or [],
            frontmatter_spans=fm_spans,
            figure_text_spans=doc.meta.get("figure_text_spans") or [],
            source_type=doc.source_type,
            tokenizer=_tokenizer_for(cfg),
            cfg=cfg,
            plain_text=is_plain_text_source(doc.ext, doc.meta),
            cap_count=cap_counter_for(cfg),
            held_spans=held,
            split_spans=split,
            runaway_spans=runaway,
            paragraph_context=doc.meta.get("paragraph_context") or [],
        )
    except ChunkTooLong as exc:
        return ChunkPrep(drafts=[], page_count=doc.page_count, too_long=exc.detail)
    for cd in drafts:
        cd.page = spanmap.resolve(cd.char_start)[0]  # non-gap by construction (P-6)
    fm_cfg = (cfg.get("extraction", {}) or {}).get("frontmatter", {}) or {}
    fm_count, fm_skipped = apply_frontmatter_guard(drafts, fm_cfg)
    if collapsed:
        # OI-1226 (R-147-122): AFTER the front-matter guard (review m-11 (a)); the flip lands in insert_params.
        mark_collapsed_rows(drafts)
    tmax = int(_cfgv(cfg, "chunk", "target_tokens_max", 900))
    hard_split = [(cd.seq, cd.page) for cd in drafts if cd.hard_split]
    split_pages = {page for _seq, page in hard_split}
    hard_split_codes = sorted(
        {
            str(r.quarantine_code)
            for r in regs
            if r.quarantine_code in OCR_FAILURE_REGION_CODES
            and any(p is not None and _covers_page(r, p) for p in split_pages)
        }
    )
    return ChunkPrep(
        drafts=drafts,
        page_count=doc.page_count,
        frontmatter_present=bool(fm_spans),
        frontmatter_chunk_count=fm_count,
        frontmatter_skipped=fm_skipped,
        oversized_chunks=count_oversized(drafts, tmax),
        page_spans=page_spans,
        hard_split=hard_split,
        hard_split_codes=hard_split_codes,
    )


def _doc_status(conn: Connection, doc_id: uuid.UUID) -> str:
    """The doc's CURRENT status, read in the commit transaction (W-2a): after a
    doc-scope quarantine or an admin reject, a rerun reaching chunk must not
    re-insert retrievable chunks while documents.status stays hidden."""
    return str(
        conn.execute(
            sqltext("SELECT status FROM km.documents WHERE doc_id = :d"), {"d": doc_id}
        ).scalar_one()
    )


class QuarantinedRegion(NamedTuple):
    """One open ``doc_regions`` row: the inclusive page range plus its reason code.

    The code is what makes the S75 decision-10 scoping expressible — see
    :func:`insert_params`. It defaults to ``None`` so the many call sites that pass bare
    ``(page_start, page_end)`` tuples keep working; an UNKNOWN code is treated as
    non-exempt, which is the fail-safe direction (hide, do not reveal)."""

    #: OI-315 / round-1 review MINOR-4: ``migrations/0001`` leaves both bounds NULLABLE, so the
    #: annotation says so rather than letting a NULL row look impossible to the type checker
    #: while raising ``TypeError`` at runtime. :func:`_covers_page` reads an open bound as
    #: unbounded; nothing in the pipeline writes one (``apply_quarantine`` takes both from
    #: ``GateOutcome.pages``).
    page_start: int | None
    page_end: int | None
    quarantine_code: str | None = None


def _as_region(region) -> QuarantinedRegion:
    """Accept a ``QuarantinedRegion``, a 2-tuple or a 3-tuple."""
    return region if isinstance(region, QuarantinedRegion) else QuarantinedRegion(*region)


def _quarantined_regions(conn: Connection, doc_id: uuid.UUID) -> list[QuarantinedRegion]:
    rows = conn.execute(
        sqltext(
            "SELECT page_start, page_end, quarantine_code FROM km.doc_regions"
            " WHERE doc_id = :d AND status = 'quarantined'"
        ),
        {"d": doc_id},
    ).all()
    return [QuarantinedRegion(r[0], r[1], r[2]) for r in rows]


#: OI-626: prepare's BOUNDARY/SPLIT region read -- every open 'quarantined' row (as before) PLUS, while the
#: DOCUMENT is 'degraded' (the force-accept stands), every 'degraded' row whose code is an OCR-failure code.
#: ``quarantine.force_accept`` flips the document to 'degraded' and its 'quarantined' rows to 'degraded';
#: reading 'quarantined' only, a re-chunk after a force-accept found no OCR-failure page and the runaway atom
#: re-raised CHUNK_TOO_LONG (re-quarantining the released document). The document-status conjunct keeps a
#: STALE row out: the identify rerun reverses the act (document -> 'processing') but leaves the 'degraded'
#: rows as residue (D-IMPL-255), and the re-OCR asserts a fresh 'quarantined' row if the page fails again --
#: so a page the re-OCR transcribed cleanly gets no boundary and no split from the old row. A 'degraded'
#: EXTRACT_TRUNCATED row (``quarantine.mark_region_degraded``) is not an OCR failure and adds no boundary.
#: The commit's hide / searchable-only flip / straddle check keep reading
#: :func:`_quarantined_regions` only, so a force-accepted page's chunks (hard_split pieces included) land
#: retrievable -- what force_accept's own ``SET retrievable = true`` makes them -- and the pieces stay
#: extract-ineligible (``insert_params``, one-way).
#:
#: OI-624 ROW 3 (amends OI-626's closed semantic by citation; plan eval/reports/session-129/oi624/PLAN.txt deviation D1):
#: ``km ingest region-accept`` turns ONE row 'degraded' and leaves the DOCUMENT 'active', so the conjunct above would drop
#: an accepted OCR-failure page's boundary and hard split and a re-chunk would re-raise CHUNK_TOO_LONG on the document the
#: human just returned. A 'degraded' OCR-failure row is therefore also read while its region_id is listed in
#: ``documents.meta.region_accept`` (the act's carrier; identify's rerun drops it, so a residue row adds nothing — the same
#: stale-row reasoning; ``km ingest region-unaccept`` removes the entry as it re-holds the row, OI-642). The id is compared as TEXT; the ``jsonb_typeof`` guard is belt-and-braces (``@>`` with a scalar
#: left operand returns false without raising). COVERAGE_HELD is not an OCR-failure code: an accepted held page packs
#: normally.
_BOUNDARY_REGIONS_SQL = sqltext(
    "SELECT r.page_start, r.page_end, r.quarantine_code"
    "  FROM km.doc_regions r JOIN km.documents d USING (doc_id)"
    " WHERE r.doc_id = :d AND (r.status = 'quarantined'"
    "   OR (r.status = 'degraded' AND r.quarantine_code = ANY(:codes)"
    "       AND (d.status = 'degraded'"
    "            OR (jsonb_typeof(d.meta -> 'region_accept') = 'array'"
    "                AND (d.meta -> 'region_accept') @> jsonb_build_array(jsonb_build_object("
    "                    'region_ids', jsonb_build_array(r.region_id::text)))))))"
)


def _chunk_boundary_regions(conn: Connection, doc_id: uuid.UUID) -> list[QuarantinedRegion]:
    """OI-626: the region rows prepare turns into held boundaries and hard-split spans
    (:data:`_BOUNDARY_REGIONS_SQL`)."""
    rows = conn.execute(
        _BOUNDARY_REGIONS_SQL, {"d": doc_id, "codes": sorted(OCR_FAILURE_REGION_CODES)}
    ).all()
    return [QuarantinedRegion(r[0], r[1], r[2]) for r in rows]


def _covers_page(reg: QuarantinedRegion, page: int) -> bool:
    """Does ``reg`` cover ``page``? The ONE bounds test both region readers use.

    ``migrations/0001`` leaves ``doc_regions.page_start``/``page_end`` NULLABLE (and the admin
    dashboard orders regions ``NULLS FIRST``), so a row with a NULL bound is a shape the DDL
    allows — one on which the naive ``ps <= page <= pe`` raised ``TypeError`` while the SQL
    twins' ``BETWEEN`` quietly matched nothing: two different wrong answers to one question.
    That was OI-315, filed at S75 and SCHEDULED by the owner on 2026-09-08 (catalogue row 30);
    it is fixed here on BOTH sides at once, which is the only way it may be taken (round-1
    review MINOR-4: guard both sites or neither).

    An open bound is read as UNBOUNDED in that direction — a NULL-bounds region is DOCUMENT
    scope. Fail-safe for every reader (the hide hides more, the flip suppresses more, the
    page-regen fan-out dirties more), and it is what an operator writing a row with no bounds
    plainly means. ``quarantine._PAGE_IN_REGION`` is the SQL half of this truth table, shared by
    all four region-scoped statements there. A chunk with a NULL ``page`` matches no region on
    either side — on this side because ``insert_params`` short-circuits (``cd.page is None`` →
    not hidden) and ``_on_exempt_region`` returns False, on the SQL side because
    ``_PAGE_IN_REGION`` leads with ``c.page IS NOT NULL``. That conjunct is load-bearing under a
    NULL/NULL region, where both bound disjuncts short-circuit TRUE and the page comparison is
    never evaluated (round-2 verify, NEW-1). No CHECK constraint: that is a migration and a
    schema-fingerprint change.
    """
    return (reg.page_start is None or reg.page_start <= page) and (
        reg.page_end is None or page <= reg.page_end
    )


def _on_exempt_region(cd: ChunkDraft, regs: list[QuarantinedRegion]) -> bool:
    """S76 catalogue row 9 (owner ruling, the OI-45 residual): is ``cd`` a figure recovery
    sitting on a page that carries an ``OCR_NO_TEXT`` / ``OCR_NEAR_BLANK`` region?

    Exactly the set S75 decision 10 keeps RETRIEVABLE on such a page — and exactly the set
    this ruling makes SEARCHABLE ONLY (``extract_eligible=false``). Deliberately independent
    of ``doc_hidden`` and of any OTHER region on the page: the predicate is a property of the
    chunk and the exempt row, so it is idempotent and order-free, and it agrees with the SQL
    twin in ``quarantine`` (which fires per region row, in whatever order the rows arrive).
    """
    if cd.page is None or not cd.figure_derived:
        return False
    return any(
        _covers_page(reg, cd.page) and reg.quarantine_code in FIGURE_RECOVERY_EXEMPT_CODES
        for reg in regs
    )


def searchable_only_drafts(
    drafts: list[ChunkDraft],
    regions: list[QuarantinedRegion] | list[tuple[int, int]],
) -> list[ChunkDraft]:
    """The drafts :func:`insert_params` will land searchable-only, for the commit-time rollup.

    A separate reader over the SAME predicate rather than a count threaded out of
    ``insert_params``: the ledger event and the ``documents.meta`` rollup must describe the
    rows that were actually inserted, and the only way to guarantee that is to ask the same
    question of the same drafts.

    ``cd.extract_eligible`` is part of that question (review round 1, MINOR-2), matching the
    insert's ``cd.extract_eligible and not _on_exempt_region(…)`` and the SQL twin's
    ``AND c.extract_eligible``. A draft that was ALREADY ineligible — a front-matter cover page
    that is also the abstained page, a ``GRAPHIC-DROPPED`` marker — was not flipped by this
    ruling, and counting it would make the ledger claim a suppression that did not happen and
    make ``seqs`` a reversal list that re-enables front-matter.
    """
    regs = [_as_region(r) for r in regions]
    return [cd for cd in drafts if cd.extract_eligible and _on_exempt_region(cd, regs)]


def _region_retrievable(cd: ChunkDraft, regs: list[QuarantinedRegion]) -> bool:
    """The REGION-LEVEL ``retrievable`` decision :func:`insert_params` stores for ``cd`` on an
    UN-HIDDEN document — everything except the ``doc_hidden`` override.

    Hoisted (OI-468, W9-A A-2) so Gate B's searchable-figure-text count asks the SAME question the
    INSERT answers (:func:`searchable_figure_text_count`). ``doc_hidden`` is deliberately not an
    input: Gate B DECIDES the doc-scope hide, so it must not read the hide a previous verdict wrote.
    """
    # OI-323 / D-IMPL-272 (owner ruling, session 78 — option 1): a `[[GRAPHIC-DROPPED …]]`
    # marker is a CANON RECORD, never a retrieval candidate. Unconditional and first —
    # before the `page is None` early return, which an html document's markers (no page at
    # all) would otherwise take straight to True. One-way: nothing downstream re-derives this
    # to true (`quarantine.force_accept`'s `SET retrievable = true` carries the same
    # `AND NOT graphic_dropped`).
    if cd.graphic_dropped:
        return False
    if cd.page is None:
        return True
    for reg in regs:
        if not _covers_page(reg, cd.page):
            continue
        if cd.figure_derived and reg.quarantine_code in FIGURE_RECOVERY_EXEMPT_CODES:
            continue
        return False
    return True


def searchable_figure_text_count(
    drafts: list[ChunkDraft],
    regions: list[QuarantinedRegion] | list[tuple[int, int]],
) -> int:
    """OI-468 (S117-Q037, W9-A A-2): the SEARCHABLE FIGURE TEXT Gate B adds to its content count.

    A draft counts iff it is ``figure_derived`` (the chunker's own flag, never re-derived by kind),
    is NOT a ``visual`` reference (counting those made the gate a figure counter — OI-349 / E-16),
    is NOT a ``GRAPHIC-DROPPED`` marker (OI-323), and :func:`_region_retrievable` says the INSERT
    lands it retrievable. Searchable-only figure text (an ``OCR_NO_TEXT`` / ``OCR_NEAR_BLANK`` page,
    D-IMPL-267/269: retrievable, not extract-eligible) counts — it is searchable. Figure text an
    ``OCR_RUNAWAY`` (or any non-exempt) region hides does not.
    """
    regs = [_as_region(r) for r in regions]
    return sum(
        1
        for cd in drafts
        if cd.figure_derived
        and cd.kind != "visual"
        and not cd.graphic_dropped
        and _region_retrievable(cd, regs)
    )


def held_content_chunk_count(
    drafts: list[ChunkDraft],
    regions: list[QuarantinedRegion] | list[tuple[int, int]],
) -> int:
    """OI-1327 (owner R-147-283 D6): the CONTENT chunks (``gates.is_content_chunk``, the same predicate as Gate B's
    numerator) that an open quarantined region row hides -- :func:`_region_retrievable` False, the question the INSERT
    answers. ``gate_b(held_content_chunks=...)`` leaves them out of its HIGH bound, so a page already held at region
    scope (an OCR_RUNAWAY transcript chunked into hundreds of tiny pieces) cannot quarantine the whole document.
    The stage passes the holds of :func:`_chunk_boundary_regions` (the open rows the INSERT reads plus an ACCEPTED
    OCR-failure row, OI-1348), never ``doc_hidden`` (the gate decides that hide)."""
    regs = [_as_region(r) for r in regions]
    return sum(1 for cd in drafts if is_content_chunk(cd) and not _region_retrievable(cd, regs))


def held_page_count(
    regions: list[QuarantinedRegion] | list[tuple[int, int]], page_count: int | None
) -> int:
    """OI-1327 review MINOR-1: how many of the document's pages ``1..page_count`` a hold in ``regions`` covers (the
    :func:`_covers_page` bounds test, so a NULL bound is unbounded). ``gate_b(held_pages=...)`` divides the ADMITTED
    content by the pages left, so held pages cannot dilute fragmentation on the admitted ones."""
    if not page_count:
        return 0
    regs = [_as_region(r) for r in regions]
    return sum(1 for p in range(1, page_count + 1) if any(_covers_page(r, p) for r in regs))


def insert_params(
    doc_id: uuid.UUID,
    drafts: list[ChunkDraft],
    regions: list[QuarantinedRegion] | list[tuple[int, int]],
    *,
    doc_hidden: bool = False,
) -> list[dict]:
    """INSERT parameter rows; chunks whose page falls inside an open quarantined
    region land retrievable=false (doc_regions consultation at insert time, P-5).
    ``doc_hidden`` (wave-gate W-2a): the doc itself is quarantined/rejected —
    EVERY chunk lands retrievable=false, so a rerun's DELETE+INSERT can never
    un-hide a hidden doc (FR-I12/M15).

    **S75 decision 10 (owner ruling, FR-I12): the clear is SCOPED, not lifted.** A region
    whose code is in ``gates.FIGURE_RECOVERY_EXEMPT_CODES`` (``OCR_NO_TEXT`` /
    ``OCR_NEAR_BLANK``) records that the page's TRANSCRIPTION failed; the A8 figure route
    then recovers that page as a whole-page figure. Before this ruling the region row hid
    the recovery it caused — the visual chunk and (with L2) the ``figure`` stage's
    transcription of it — so OI-45's v1 mechanism produced an artifact nothing could
    retrieve. Now a ``figure_derived`` draft survives such a region while every other chunk
    on the page (its text, if any) is still cleared, and the region row is untouched: it
    stays the alertable record, rendered by ``GET /admin/quarantine`` exactly as before.

    The exemption is per-region and conjunctive across regions: a page carrying BOTH an
    exempt row and a non-exempt one (the deliberate ``OCR_RUNAWAY`` × ``OCR_NEAR_BLANK``
    overlap) still clears everything. ``doc_hidden`` also still wins — a doc-scope
    quarantine or an admin rejection hides the whole document, figures included.

    **S76 catalogue row 9 (owner ruling, the OI-45 residual): that kept chunk is SEARCHABLE
    ONLY.** It survives with ``retrievable=true`` and lands ``extract_eligible=false``, so it
    is findable but mints no claims — the page's own transcription was declared untrustworthy,
    and a machine transcription of it is not evidence until a human has cleared the page. The
    flip is scoped to exactly :func:`_on_exempt_region`: a figure-derived chunk on a page with
    no region, and any text chunk anywhere, keep today's value byte for byte. It is one-way
    here — a draft already ineligible (front-matter, a ``GRAPHIC-DROPPED`` marker) stays so.
    Reversal is the manual UPDATE + ``km reextract`` written out in the MODULE docstring (never
    the admin rerun endpoint, which re-derives everything and re-applies the flip)."""
    regs = [_as_region(r) for r in regions]

    def retrievable(cd: ChunkDraft) -> bool:
        # `doc_hidden` overrides the region-level decision; a drop marker is False either way
        # (`_region_retrievable` tests it first), so the hoist is byte-identical (OI-468 pin).
        if doc_hidden:
            return False
        return _region_retrievable(cd, regs)

    return [
        {
            "doc_id": doc_id,
            "seq": cd.seq,
            "kind": cd.kind,
            "text": cd.text,
            "image_path": cd.image_path,
            "page": cd.page,
            "char_start": cd.char_start,
            "char_end": cd.char_end,
            "language": cd.language,
            "quoted": cd.quoted,
            "section_path": cd.section_path,
            "token_count": cd.token_count,
            "retrievable": retrievable(cd),
            # OI-625 (Fable r1 MINOR-1): a hard-split piece of an OCR-failure page's over-cap span is
            # STORED extract-ineligible, one-way, so an act that un-hides the page (force-accept sets
            # retrievable only) can never make loop text claim input. Never figure_derived, so the
            # searchable-only rollup above is untouched.
            # OI-1226 (owner ruling R-147-122): a chunk of collapsed numbered table rows lands searchable only, one-way
            # (``mark_collapsed_rows`` set the flag after the front-matter guard; review m-11 (a)).
            "extract_eligible": (
                cd.extract_eligible
                and not _on_exempt_region(cd, regs)
                and not cd.hard_split
                and not cd.collapsed_rows
            ),
            "graphic_dropped": cd.graphic_dropped,
            # CL-3 (plan 3.3, migration 0055): the code attribute, from the draft.
            "code_share": cd.code_share,
            "code_langs": list(cd.code_langs),
        }
        for cd in drafts
    ]


_INSERT_SQL = sqltext(
    """
    INSERT INTO km.chunks (doc_id, seq, kind, text, image_path, page, char_start, char_end,
                           language, quoted, section_path, token_count, retrievable,
                           extract_eligible, graphic_dropped, code_share, code_langs)
    VALUES (:doc_id, :seq, :kind, :text, :image_path, :page, :char_start, :char_end,
            :language, :quoted, :section_path, :token_count, :retrievable,
            :extract_eligible, :graphic_dropped, :code_share, CAST(:code_langs AS text[]))
    """
)


def _record_hard_split(conn: Connection, doc_id: uuid.UUID, prep: ChunkPrep) -> None:
    """OI-625: the ``documents.meta.chunk_hard_split`` disclosure carrier, in the stage transaction. REPLACE
    semantics (every chunk was just re-derived): written when this run hard-split anything, REMOVED when it did
    not -- the removal is guarded by ``meta ? key``, so a document that never carried it is not touched."""
    if prep.hard_split:
        payload = {
            "n": len(prep.hard_split),
            "pages": sorted({p for _s, p in prep.hard_split if p is not None}),
            "seqs": [s for s, _p in prep.hard_split],
            "codes": prep.hard_split_codes,
        }
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta || jsonb_build_object('chunk_hard_split',"
                " CAST(:p AS jsonb)) WHERE doc_id = :d"
            ),
            {"d": doc_id, "p": json.dumps(payload)},
        )
    else:
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta - 'chunk_hard_split'"
                " WHERE doc_id = :d AND meta ? 'chunk_hard_split'"
            ),
            {"d": doc_id},
        )


def _require_doc_id(job: Job) -> uuid.UUID:
    """`Job.doc_id` is Optional because doc-less stages exist (cluster, advisory_sweep).

    `chunk` is doc-scoped on every enqueue path, so a null here is a corrupt job row, not a
    supported shape — fail loud with the job identity rather than letting it surface as an
    opaque `NoResultFound` from the documents lookup.
    """
    if job.doc_id is None:
        raise ValueError(f"chunk job {job.job_id} has no doc_id (chunk is a doc-scoped stage)")
    return job.doc_id


#: The one ledger class this stage's crossing writes. Named so the PEEK and the WRITE can never
#: name different classes (OI-266 m9).
_SPOT_CHECK_DUE_CLASS = "claims.spot_check_due"


def _record_spot_check_crossing(conn: Connection, ctx: StageContext, prep, doc_id) -> None:
    """E8 §A6.3 — a language crossing the spot-check threshold is the ruling's "notify the
    admin". NOTIFIES and never degrades: the language stays SUPPORTED until a FAILING
    `km.strata_gates` row is recorded, which is a different surface entirely.

    Gate the READ on the languages this document actually wrote: the aggregate is bounded but
    not free, and on an en/ru corpus this branch never runs. `conn=` keeps the event atomic
    with the chunks that caused the crossing; the writer's default 300 s throttle keeps a bulk
    drain from flooding the ledger (counts are lower bounds, as every surface already says).

    ⚠ OI-266 (m9), session 92: the candidate gate is not enough. Once a SUPPORTED language IS
    present — which is exactly the corpus this crossing exists for — every chunk job paid for
    the whole-corpus `DUE_COUNTS_SQL` aggregate BEFORE the throttle decided whether to keep
    anything. So the writer is asked FIRST (`record.would_write`, a peek that never stamps the
    window): inside a throttled window the reading is not taken at all. What that costs is
    bounded and stated — a crossing can be delayed by at most one 300 s window, the next chunk
    job re-asks, and `km health`'s `lang.spot_check_due` computes the same fact on demand.

    ⚠ And what it does NOT buy (work review MINOR-4): the window is stamped by a WRITE, and only
    a CROSSING writes. A candidate document whose language is NOT due — the ordinary state once
    that language carries a current `spot_check%` row — crosses nothing, so nothing stamps the
    window and the next job reads again. The saving is scoped to a LIVE crossing; the not-due
    case still pays one reading per job, exactly as before, bounded by the candidate gate above.
    """
    cfg = ctx.config.toml
    first = lang.first_class(cfg)
    candidates = {
        cd.language
        for cd in prep.drafts
        if cd.language not in ("und", "mixed")
        and cd.language not in first
        and lang.tier_of(cd.language, cfg=cfg) is lang.Tier.SUPPORTED
    }
    if not candidates:
        return
    # D-449 (OI-951 rehearsal): the spot check is CORPUS governance (whole-corpus language counts + km.strata_gates).
    # In km_personal strata_gates is a global-empty table the app role is never granted (km.pus.classification), so a
    # personal chunk job must not read it: it failed every document holding a SUPPORTED, non-first-class language.
    # The plane decides (km.common.db.current_plane: a personal worker process is always personal; no extra query).
    from km.common.db import current_plane

    if current_plane() == "personal":
        return
    if not would_write(_SPOT_CHECK_DUE_CLASS):
        return  # OI-266 (m9): a throttled window would drop the row — do not pay for the read
    reading = due_languages(conn, cfg)
    crossed = sorted(set(reading.names) & candidates)
    if not crossed:
        return
    record_degradation(
        _SPOT_CHECK_DUE_CLASS,
        severity="warn",
        subject_type="document",
        subject_id=doc_id,
        detail={
            "languages": crossed,
            "threshold": reading.threshold,
            "chunk_counts": {c: reading.chunk_counts.get(c, 0) for c in crossed},
            "stale": {c: reading.stale[c] for c in crossed if c in reading.stale},
        },
        conn=conn,
    )


@register("chunk")
class ChunkHandler:
    """Two-phase stage handler for `chunk` (pinned StageHandler contract)."""

    def session_metrics(self, conn: Connection, job: Job, prep: ChunkPrep) -> list:
        """OI-605: this stage's ingestion-session metrics (run_job writes them in the stage txn)."""
        from km.orchestrator import session_metrics as _sm

        return _sm.chunk_metrics(prep)

    def prepare(self, job: Job, ctx: StageContext) -> ChunkPrep:
        doc = _load_doc(_require_doc_id(job))
        prep = prepare_chunks(doc, ctx)
        if prep.too_long is None:
            prep.title_pick = _title_pick(doc, prep, ctx)  # W11-5 (never raises)
        return prep

    def commit(self, conn: Connection, job: Job, ctx: StageContext, prep: ChunkPrep) -> StageResult:
        doc_id = _require_doc_id(job)
        if prep.too_long is not None:
            apply_quarantine(
                conn,
                doc_id,
                GateOutcome(passed=False, code="CHUNK_TOO_LONG", detail=prep.too_long),
            )
            return StageResult(reason_code="CHUNK_TOO_LONG")
        doc_hidden = _doc_status(conn, doc_id) in ("quarantined", "rejected")
        regions = _quarantined_regions(conn, doc_id)
        # Wave 4: claims/chunk_extractions/relations FK the chunk rows about to be
        # deleted — tear the doc's claim layer down first, in this same txn (M30
        # recompute + orphaned-pointer review items; live-E2E-caught IntegrityError).
        from km.claims.reextract import ground_property_links, teardown_doc_claims

        teardown_doc_claims(conn, doc_id, actor="system:rerun")
        gone = conn.execute(
            sqltext("DELETE FROM km.chunks WHERE doc_id = :d RETURNING chunk_id"), {"d": doc_id}
        ).scalars()
        # REVIEW-DEL4-code m-5: lane L5's property-link rule reads km.chunks, so it runs AFTER this DELETE (one call)
        ground_property_links(conn, doc_id, list(gone), actor="system:rerun")
        params = insert_params(doc_id, prep.drafts, regions, doc_hidden=doc_hidden)
        if prep.page_spans is not None:
            # Plan pcov D5 (iii), lever ON: re-check the landing over the regions read IN THIS
            # transaction. A straddler means prepare packed across a page that is held now (a region
            # written after prepare read them, or a boundary bug): refuse, roll back, retry.
            bad = held_span_violations(params, held_page_spans(prep.page_spans, regions))
            if bad:
                seqs = [r["seq"] for r in bad][:10]
                raise HeldSpanStraddle(
                    f"doc {doc_id}: {len(bad)} retrievable chunk(s) overlap a quarantined page's "
                    f"canon span (seqs {seqs})"
                )
        if params:
            conn.execute(_INSERT_SQL, params)
        # OI-76: complete the per-doc front-matter rollup normalize started, with the
        # chunk-time facts (chunk_count + whether the fail-open guard fired). Only
        # when normalize detected front-matter — else there is no rollup to extend.
        if prep.frontmatter_present:
            conn.execute(
                sqltext(
                    "UPDATE km.documents SET meta = meta || jsonb_build_object("
                    " 'frontmatter', COALESCE(meta->'frontmatter', '{}'::jsonb)"
                    " || jsonb_build_object('chunk_count', :cc, 'skipped', :sk))"
                    " WHERE doc_id = :d"
                ),
                {
                    "d": doc_id,
                    "cc": prep.frontmatter_chunk_count,
                    "sk": prep.frontmatter_skipped,
                },
            )
        # S76 catalogue row 9 (owner ruling, the OI-45 residual): the SEARCHABLE-ONLY flip's
        # two disclosure carriers (session-46 rule — a silent fail-safe must be discoverable),
        # written by the SAME function this stage's re-apply twin uses. `replace=True`: every
        # chunk of the document was just deleted and re-derived, so the rollup describes this
        # numbering and must not merge a previous run's `seq` values into it.
        record_searchable_only(
            conn,
            doc_id,
            [(cd.seq, cd.page) for cd in searchable_only_drafts(prep.drafts, regions)],
            replace=True,
        )
        # OI-1226 (owner ruling R-147-122): the collapsed-rows flip's two carriers (its OWN rollup key + one unthrottled
        # info ledger row), REPLACE semantics like the line above: no flip on this run removes a stale rollup.
        record_collapsed_rows(
            conn,
            doc_id,
            [(cd.seq, cd.page, cd.text) for cd in collapsed_rows_drafts(prep.drafts, regions)],
        )
        _record_hard_split(conn, doc_id, prep)
        # W11-5 (owner R-147-10 A; DESIGN-TITLES r3.1 s5): the display title, after the chunk INSERT and BEFORE gate
        # B, inside savepoints (a failure writes a marker + an ingest.title_degraded row, never fails the stage).
        _write_title_pick(conn, doc_id, prep, ctx)
        if prep.oversized_chunks:
            _oversized_tmax = int(_cfgv(ctx.config.toml, "chunk", "target_tokens_max", 900))
            # OI-29 §A5: `conn=` so the count is atomic with the chunk rows it describes — a
            # count of chunks a rolled-back commit never inserted would be a lie in the ledger.
            # Throttled (the writer's default): this is a per-document path, so the rendered
            # count is a LOWER BOUND and every surface already says so.
            record_degradation(
                "ingest.chunk_oversized",
                severity="warn",
                subject_type="document",
                subject_id=doc_id,
                detail={
                    "oversized_chunks": prep.oversized_chunks,
                    "chunks": len(prep.drafts),
                    "target_tokens_max": _oversized_tmax,
                    **oversized_histograms(prep.drafts, _oversized_tmax),
                },
                conn=conn,
            )
        _record_spot_check_crossing(conn, ctx, prep, doc_id)
        # OI-349 (W8-3 lane G): Gate B's numerator is the CONTENT-chunk count — post-A8 a
        # document gains one visual reference per exported figure plus a figure-text fence per
        # figure text, so `len(prep.drafts)` had turned the gate into a figure counter (E-final
        # E-16: four documents quarantined at 15.10-17.67 chunks/page while their TEXT
        # chunks/page were 7.0-9.75). `drafts=` is audit-only: it lets the verdict say what it
        # counted and what it excluded.
        #
        # OI-468 (S117-Q037, W9-A A-2): the ratio also counts SEARCHABLE FIGURE TEXT — a document
        # whose content IS its recovered figures (two vue zh documents, 1 content chunk + 7 figure
        # texts over 8 pages) is not "too few chunks". Read over the SAME `regions` the INSERT used,
        # never over `doc_hidden` (the gate decides that hide). The two counts go in SEPARATELY:
        # the D-IMPL-295 ruling-2 low-bound exemption stays keyed on the CONTENT count, and since
        # R-147-21 (D-1745) the HIGH bound reads the CONTENT count alone (the low bound keeps the sum).
        #
        # OI-1327 (owner R-147-283 D6): content chunks on a page an open region row already holds (OCR_RUNAWAY etc.)
        # leave the HIGH bound (`held_content_chunks`, one-directional: it can only turn a failure into a pass). One
        # held runaway page chunked into 739 pieces had quarantined a 29-page document whose other pages read ~1.1.
        # The holds are prepare's BOUNDARY read (`_chunk_boundary_regions`, in this transaction): every open quarantined
        # row plus an ACCEPTED OCR-failure row (region-accept / force-accept), so a re-chunk after a region-accept of a
        # runaway page (e.g. the relabel path) does not re-trip CHUNK_STATS (OI-1348, review MINOR-2). HIGH bound only:
        # the INSERT above still reads `regions` (an accepted page lands retrievable).
        gate_holds = _chunk_boundary_regions(conn, doc_id)
        outcome = gate_b(
            content_chunk_count(prep.drafts),
            prep.page_count,
            ctx.config.toml.get("gates_ingest", {}),
            drafts=prep.drafts,
            searchable_figure_text=searchable_figure_text_count(prep.drafts, regions),
            held_content_chunks=held_content_chunk_count(prep.drafts, gate_holds),
            held_pages=held_page_count(gate_holds, prep.page_count),
        )
        if not outcome.passed:
            apply_quarantine(conn, doc_id, outcome)
            return StageResult(reason_code=outcome.code)
        return StageResult(next_jobs=[NextJob(stage="embed", doc_id=doc_id)])
