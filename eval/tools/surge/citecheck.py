"""Deterministic citation check over a FROZEN ``SurgeAnswerRecord`` — plan §3.1 steps 1–7.

**No database.** The inputs are the driver's frozen record, the item's authored evidence, and a
derived root (``/srv/km/derived`` in production, ``tests/fixtures/surge/derived/`` for E1). Every
helper that already exists is IMPORTED, never re-spelled: ``cited_marker_ids`` from
``km.evalx.adapters_live_task`` (``_block_kind`` / ``_block_chunk_id`` are the DRIVER's — this
module reads the frozen record, which already carries the resolved kind),
``LiveTaskAdapter._resolve_span`` (a staticmethod) for the raw-span resolution, ``EMPTY_SELECTION_ANSWER`` from ``km.retrieval.ask`` and
``predict_top_label`` from ``km.ingest.langdetect`` for the answer-language reading.

Two readings of the answer language, labelled honestly (r1 finding V-1):

``template``
    the NON-MODEL rule — the answer is byte-equal (whitespace-stripped) to one of
    ``EMPTY_SELECTION_ANSWER``'s templates, so the language is known exactly.
``lid176``
    a MODEL read (fastText lid.176), reproducible but not deterministic, and only over
    ``MIN_CHARS`` (200) characters or more; below that the reading is ``unmeasurable``.

A cite landing on a byte-identical TWIN of an evidence document (``alternate_doc_sha256`` on the
authored evidence, computed at pack build) is credited by the same span-overlap rule and counted
as ``evidence_hit_alternate`` — E10 finding 3: on this corpus the document-identity-bound classes
would otherwise be moved by corpus twins rather than by retrieval.

Nothing here mints a judgement: the output is counts and labels that ``score.py`` rolls up.

CLI::

    python -m surge.citecheck --raw <raw.jsonl> --pack <items.jsonl> \
        --derived-root tests/fixtures/surge/derived --out <citecheck.jsonl>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    model_serializer,
)

from surge.models import CapturedCitation, SurgeAnswerRecord, SurgeItem

#: Minimum characters before the lid.176 reading is taken at all — the OI-341 convention
#: (``eval/tools/oi341_answer_language.MIN_CHARS``), imported below at call time to keep this
#: module importable without that tool on the path.
DEFAULT_MIN_CHARS = 200

#: The four OI-369 post-check classes, read from the FROZEN record (never from ``km status``).
POST_CHECK_CLASSES = (
    "uncited_stripped",
    "unresolved_refs",
    "zero_assertion",
    "dialect_markers",
)

LanguageMethod = Literal["template", "lid176", "unmeasurable"]


# ------------------------------------------------------------------ tiny io helpers (shared)


def read_jsonl(path: Path | str) -> list[dict[str, Any]]:
    """Every non-blank line of a JSONL file, in order."""
    out: list[dict[str, Any]] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(json.loads(line))
    return out


def write_jsonl(path: Path | str, rows: list[dict[str, Any]]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def raw_header(path: Path | str) -> dict[str, Any]:
    """The HEADER row of a surge ``raw.jsonl`` — ``{}`` when the log carries none.

    The header is what a downstream tool reads to learn how the log was produced: the run id, the
    asserted database, the rubric sha the run stood on, and ``replay`` — the path a ``--replay``
    leg substituted, ``None`` on a leg that actually called the plane (``driver.run_grading_leg``).
    """
    for row in read_jsonl(path):
        if row.get("kind") == "header":
            return row
    return {}


#: What a raw.jsonl written BEFORE session 90 implies about the instrument it was produced with.
#: The `citation_check_profile` header key is written from session 90 on (lane H); every earlier
#: log — the three frozen w2-retrieval arms included — was produced under the pre-session-90
#: citation check, which IS profile v1. Spelled out rather than silently defaulted to "v1", so a
#: reader can tell an ASSERTED profile from an INFERRED one.
CITATION_CHECK_PROFILE_FALLBACK = "v1 (pre-session-90 header)"


def citation_check_profile_of(header: dict[str, Any]) -> str:
    """The citation-check profile a run was taken under, from its raw.jsonl HEADER.

    Session 90 lane P: profile v2 changes the deterministic citation guard, so a `citation_strip`
    count is only comparable with another taken under the SAME profile. Every report header prints
    this, so no number is ever read without its instrument.
    """
    value = header.get("citation_check_profile")
    return value if isinstance(value, str) and value else CITATION_CHECK_PROFILE_FALLBACK


def load_records(path: Path | str) -> list[SurgeAnswerRecord]:
    """Every non-header row of a surge ``raw.jsonl``, tolerating a BARE E6 error row.

    ``E6RawLog.append`` deliberately leaves an error row unstamped and ``SurgeAnswerRecord``
    requires ``utc`` + ``run_id``, so a log written before the driver's stamp fold — or a
    ``--resume``d log carrying older rows — would make every downstream tool refuse to open the
    run (review finding 1). A bare error row is REPAIRED here with empty stamps rather than
    dropped: it must still count as a hole, and dropping it would turn a failed unit into a
    missing one.
    """
    out: list[SurgeAnswerRecord] = []
    for row in read_jsonl(path):
        if row.get("kind") == "header":
            continue
        if row.get("error"):
            row = {"utc": "", "run_id": "", **row}
            if not isinstance(row.get("error"), dict):
                row["error"] = {"class": "unknown", "detail": str(row["error"])}
        out.append(SurgeAnswerRecord.model_validate(row))
    return out


def percentile(values: Sequence[float], q: float, *, ndigits: int = 4) -> float | None:
    """Nearest-rank percentile over a small sample — ONE definition, shared by the driver's
    concurrency readings and the scorer's latency rollups (they had drifted to different
    rounding, review finding 14)."""
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return round(ordered[idx], ndigits)


# ------------------------------------------------------------------------------ the result


class AnswerLanguage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str | None = None
    method: LanguageMethod = "unmeasurable"
    confidence: float | None = None


class CiteCheck(BaseModel):
    """The per-item deterministic verdict block the grader reads BESIDE the answer."""

    model_config = ConfigDict(extra="forbid")

    unit_id: str
    answerable: bool
    cited_ids: list[int] = Field(default_factory=list)
    chunk_cites: int = 0
    #: OI-509 instrument half (session 113 lane L-FIX): ``[n]`` cites of a claim-table ROW (redesign row 4, DARK).
    #: Counted APART from ``chunk_cites`` (a row is not a chunk) while every provenance / evidence reading below runs
    #: on the chunk holding the row's primary claim, exactly as for a chunk cite (``evalx`` ``CitationAudit`` does
    #: the same). Dropped from the dump while 0, so a run with no row cite is byte-identical.
    claim_row_cites: int = 0
    #: OI-509 residual (session 114 lane L-FIX): each claim_row cite's OWN span, checked deterministically (invariant
    #: 1). ``ok`` = the claim's offsets are a non-empty span inside the holding chunk AND the text there hashes to the
    #: captured quote sha in EVERY readable frame (the canonical text, and the captured chunk text in the chunk frame —
    #: the serve-time ``row_grounds`` predicate). ``failed`` carries sub-counts by reason; ``unverified`` = no claim
    #: fields on the capture (a pre-residual capture), no chunk bounds to check against, or no frame readable.
    #: ``claim_raw_span_failed`` is REPORT-ONLY: spanmap resolution of the claim start, shown NON-discriminating by probe
    #: p06 (it passes a wrong span inside a correct chunk). All of these are dropped from the dump while 0.
    claim_span_ok: int = 0
    claim_span_failed: int = 0
    claim_span_unverified: int = 0
    claim_span_empty: int = 0
    claim_span_outside_chunk: int = 0
    claim_span_quote_mismatch_canon: int = 0
    claim_span_quote_mismatch_chunk: int = 0
    claim_raw_span_failed: int = 0
    page_cites: int = 0
    #: Of the cited page cites: how many reached the grader CUT at the driver's length cap
    #: (``page_text_truncated``), and how many carried an identity the run-time read could not turn
    #: into text (``page_id`` set, ``page_text`` None) and so reached the grader as ``text: null``
    #: — the rubric's unresolved case. OI-399 / review MAJOR 3: the driver writes both per record
    #: into ``warnings``; these are the readings a run-level report can total. They are NOT in
    #: ``grade_prep.CITECHECK_FIELDS`` — the grader already sees the truncation marker and the null
    #: text, and a count of its neighbours' page reads is not its business.
    page_cites_truncated: int = 0
    page_cites_unresolved: int = 0
    raw_span_ok: int = 0
    raw_span_unverified: int = 0
    raw_span_failed: int = 0
    unresolved_refs: list[int] = Field(default_factory=list)
    canon_mismatch: int = 0
    evidence_hits: int = 0
    evidence_total: int = 0
    citations_off_evidence: int = 0
    citations_wrong_doc: int = 0
    cites_on_evidence_doc: int = 0
    #: A cite that landed on a byte-identical TWIN of an evidence document and overlapped that
    #: document's own occurrence of the authored quote (E10 finding 3). Counted SEPARATELY from
    #: ``evidence_hits`` so the twin credit is always visible, and counted INTO
    #: ``cites_on_evidence_doc`` so ``retrieval_miss`` and ``wrong_evidence`` stay disjoint: an
    #: answer correctly quoted from the sibling document is not a retrieval miss.
    evidence_hit_alternate: int = 0
    #: Cites landing on a twin document at all (credited or not) — the denominator of the above.
    citations_alternate_doc: int = 0
    #: A chunk cite the run-time identity read did not resolve (no doc sha, no span) — a
    #: DIFFERENT thing from "this document has no spanmap", which is the mis-pinned-root
    #: reading, and from a canon .txt that is simply absent (review finding 10). Counted here,
    #: rendered as its own run-level line, never folded into raw_span_unverified.
    identity_unresolved: int = 0
    #: A cite whose document has no ``<derived>/canon/<sha>.txt`` on this root. Two sites feed
    #: it, and the SECOND one is an accepted reading gap (E10 minor 7): a cite on a byte-identical
    #: TWIN is credited against the TWIN's own occurrence offsets, so with no canon there is
    #: nothing to overlap against — such a cite is counted HERE and in ``cites_on_evidence_doc``
    #: (a missing FILE must not mint ``retrieval_miss``) but is deliberately neither
    #: ``evidence_hit_alternate`` nor ``citations_off_evidence``, because the substrate supports
    #: neither reading. The evidence-document path needs no canon — it overlaps the AUTHORED
    #: offsets — so it is unaffected. A non-zero count is a mis-pinned derived root far more
    #: often than a real absence; read it as a run-level line, never as an item verdict.
    canon_missing: int = 0
    #: H4, MEASUREMENT ONLY (step-4 plan §2 lane B item 2): the MINIMUM gap in characters between
    #: any cited chunk span and any AUTHORED evidence span on the same document — ``0`` when one
    #: abuts or overlaps (an overlap is an ``evidence_hits`` credit, so on a ``wrong_evidence``
    #: item the reading is "how near did the citation land"). ``None`` when no cited chunk span
    #: and no authored span ever shared a document, which is the ``retrieval_miss`` shape: there
    #: is no pair to measure. A twin document is NOT measured — the authored offsets index the
    #: evidence document, so a gap read against a twin's own frame would be a different quantity.
    #: Only ``canonical``-frame evidence rows are measured for the same reason (review fold
    #: MINOR-4): a ``chunk``-frame row's offsets index the CHUNK, not the canonical text a cite's
    #: offsets index, so mixing the two would sub-count a different quantity on the visual-seed
    #: items. An item whose evidence is entirely ``chunk``-framed therefore reads ``None``.
    #: Deliberately absent from ``grade_prep.CITECHECK_FIELDS``: the grading unit does not move.
    wrong_evidence_gap_chars: int | None = None
    post_check_classes: list[str] = Field(default_factory=list)
    answer_language: AnswerLanguage = Field(default_factory=AnswerLanguage)
    language_ok: bool | None = None
    error: dict | None = None

    @model_serializer(mode="wrap")
    def _drop_zero_claim_row_cites(
        self, handler: SerializerFunctionWrapHandler, info: SerializationInfo
    ) -> dict[str, Any]:
        dumped = handler(self)
        for key in ROW_ONLY_COUNTERS:
            if not getattr(self, key):
                dumped.pop(key, None)
        return dumped


#: The CiteCheck counters that exist only for claim_row cites: dropped from the per-item dump while 0 and totalled in
#: the run summary (``<name>_total``) only when > 0, so a row-free run is byte-identical (OI-509).
ROW_ONLY_COUNTERS = (
    "claim_row_cites",
    "claim_span_ok",
    "claim_span_failed",
    "claim_span_unverified",
    "claim_span_empty",
    "claim_span_outside_chunk",
    "claim_span_quote_mismatch_canon",
    "claim_span_quote_mismatch_chunk",
    "claim_raw_span_failed",
)


def _check_claim_span(
    check: CiteCheck, cite: CapturedCitation, canon: str | None, root: Path
) -> tuple[tuple[int, int] | None, bool]:
    """OI-509 residual: check one claim_row cite's OWN span. Returns ``(span, failed)`` for the evidence readings:
    - fields ABSENT (a pre-residual capture): ``(None, False)`` — the holding chunk's span is used;
    - verdict FAILED: ``(None, True)`` — the row is OFF-EVIDENCE (counted ``citations_off_evidence`` when the item has
      evidence documents) and adds no H4 span; it is never credited, neither through its holding chunk (C2 (a), Fable
      fold 4) nor through its own broken span (Fable branch r2 MINOR 1);
    - verdict OK or UNVERIFIED with fields present: ``(claim span, False)``.

    Both frames apply the write path's rule (:func:`km.claims.grounding.ground_claim`: the exact text at the offsets,
    bounds-checked, non-empty) — compared through the captured quote SHA, because the quote itself is never captured.
    """
    cs, ce, qsha = cite.claim_char_start, cite.claim_char_end, cite.claim_quote_sha256
    if cs is None or ce is None or qsha is None:
        check.claim_span_unverified += 1
        return None, False
    if cs >= ce or qsha == _EMPTY_SHA:
        # an empty / inverted span, or an EMPTY quote (ground_claim's rule: a claim must quote a real span)
        check.claim_span_failed += 1
        check.claim_span_empty += 1
        return None, True
    if cite.char_start is None or cite.char_end is None:
        check.claim_span_unverified += 1
        return (cs, ce), False
    chs, che = int(cite.char_start), int(cite.char_end)
    if not (chs <= cs and ce <= che):
        check.claim_span_failed += 1
        check.claim_span_outside_chunk += 1
        return None, True
    read = False
    bad_canon = bad_chunk = False
    visual = cite.chunk_kind == "visual" or cite.visual
    if canon is not None and not visual:
        read = True
        bad_canon = ce > len(canon) or sha256_text(canon[cs:ce]) != qsha
    if cite.chunk_text is not None:
        read = True
        text = cite.chunk_text
        bad_chunk = ce - chs > len(text) or sha256_text(text[cs - chs : ce - chs]) != qsha
    if not read:
        check.claim_span_unverified += 1
        return (cs, ce), False
    if cite.doc_sha256 is not None and _resolve_span(root, cite.doc_sha256, cs) is False:
        check.claim_raw_span_failed += 1  # report-only (probe p06: non-discriminating)
    if bad_canon or bad_chunk:
        check.claim_span_failed += 1
        check.claim_span_quote_mismatch_canon += int(bad_canon)
        check.claim_span_quote_mismatch_chunk += int(bad_chunk)
        return None, True
    check.claim_span_ok += 1
    return (cs, ce), False


#: sha256 of the empty string — an empty captured quote (NIT 3).
_EMPTY_SHA = hashlib.sha256(b"").hexdigest()


# ------------------------------------------------------------------------------- internals


def _canon_text(derived_root: Path, sha256: str) -> str | None:
    from km.common.spanmap import canon_paths, read_canon_file

    txt_path, _ = canon_paths(Path(derived_root), sha256)
    try:
        return read_canon_file(txt_path)
    except OSError:
        return None


def _resolve_span(derived_root: Path, sha256: str, char_start: int) -> bool | None:
    from km.evalx.adapters_live_task import LiveTaskAdapter

    return LiveTaskAdapter._resolve_span(Path(derived_root), sha256, char_start)


def _overlaps(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    """Half-open interval overlap — plan §3.1 step 5, verbatim. An EMPTY or inverted cited interval overlaps nothing
    (Fable branch r2 MINOR 1: (30,30) inside 0-220 read True)."""
    return a_start < a_end and a_start < b_end and b_start < a_end


def span_gap(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    """Characters BETWEEN two half-open spans — ``0`` when they overlap or abut.

    The H4 adjacency reading (step-4 plan §2 lane B item 2): how far a cited chunk span sat from
    an authored evidence span on the same document. Symmetric, and never negative.
    """
    return max(0, b_start - a_end, a_start - b_end)


def _post_check_classes(post_check: dict | None) -> list[str]:
    """The four OI-369 classes present on this frozen record (plan §3.1 step 6)."""
    if not post_check:
        return []
    out: list[str] = []
    if post_check.get("uncited_sentences"):
        out.append("uncited_stripped")
    if post_check.get("unresolved_refs"):
        out.append("unresolved_refs")
    if post_check.get("zero_assertion"):
        out.append("zero_assertion")
    if post_check.get("dialect_markers"):
        out.append("dialect_markers")
    return out


def answer_language(
    markdown: str | None,
    *,
    min_chars: int = DEFAULT_MIN_CHARS,
    lid_reader: Callable[[str], tuple[str, float]] | None = None,
) -> AnswerLanguage:
    """Plan §3.1 step 7 — the template rule FIRST, then the model read, else ``unmeasurable``."""
    from km.retrieval.ask import EMPTY_SELECTION_ANSWER

    if markdown is None:
        return AnswerLanguage(value=None, method="unmeasurable")
    stripped = markdown.strip()
    for lang, template in EMPTY_SELECTION_ANSWER.items():
        if stripped == template.strip():
            return AnswerLanguage(value=lang, method="template")
    if len(stripped) < min_chars:
        return AnswerLanguage(value=None, method="unmeasurable")
    if lid_reader is None:
        from km.ingest.langdetect import predict_top_label

        lid_reader = predict_top_label
    label, conf = lid_reader(stripped)
    return AnswerLanguage(value=label, method="lid176", confidence=round(float(conf), 6))


def alternate_index(item: SurgeItem) -> dict[str, list[int]]:
    """``{twin doc sha256: [evidence index, …]}`` from the item's recorded alternates (finding 3).

    The pack records the twins; this module never re-scans a corpus to find them.
    """
    out: dict[str, list[int]] = {}
    for idx, ev in enumerate(item.evidence):
        for sha in ev.alternate_doc_sha256:
            out.setdefault(sha, []).append(idx)
    return out


def _quote_occurrences(canon: str, quote: str) -> list[tuple[int, int]]:
    """Every occurrence of the quote in a twin's canonical text — its OWN offsets, which are not
    the evidence document's (the two files differ in everything but the quoted paragraph)."""
    spans: list[tuple[int, int]] = []
    start = canon.find(quote)
    while start != -1:
        spans.append((start, start + len(quote)))
        start = canon.find(quote, start + 1)
    return spans


def _visual_evidence_shas(item: SurgeItem) -> set[str]:
    return {
        e.chunk_text_sha256
        for e in item.evidence
        if e.frame == "chunk" and e.chunk_text_sha256 is not None
    }


# ------------------------------------------------------------------------------ the check


def check_record(
    record: SurgeAnswerRecord,
    item: SurgeItem,
    *,
    derived_root: Path | str,
    min_chars: int = DEFAULT_MIN_CHARS,
    lid_reader: Callable[[str], tuple[str, float]] | None = None,
) -> CiteCheck:
    """Plan §3.1 steps 1–7 over ONE frozen record. Never touches a database."""
    from km.evalx.adapters_live_task import cited_marker_ids

    root = Path(derived_root)
    canon_cache: dict[str, str | None] = {}

    def canon_for(sha: str) -> str | None:
        """One read per document per record, not one per citation (review finding 14)."""
        if sha not in canon_cache:
            canon_cache[sha] = _canon_text(root, sha)
        return canon_cache[sha]

    check = CiteCheck(unit_id=record.unit_id, answerable=item.answerable)

    if record.error is not None:
        check.error = dict(record.error)
        return check

    # Session 112 lane L-COV: the composer's answer — the code-appended coverage line (present iff
    # post_check carries "coverage") is not part of what this instrument measures.
    from km.retrieval.coverage import answer_body

    markdown = answer_body(record.markdown, record.post_check)

    # (1) markers
    markers = cited_marker_ids(markdown)
    check.cited_ids = list(markers)
    by_id: dict[int, CapturedCitation] = {c.cite_id: c for c in record.citations}
    check.unresolved_refs = [m for m in markers if m not in by_id]

    # (2) marker -> captured citation; a page cite is COUNTED, never credited as span evidence
    cited: list[CapturedCitation] = [by_id[m] for m in markers if m in by_id]
    # OI-509: a claim_row cite is evidence-bearing through its holding chunk — it walks the chunk path below and is
    # counted apart.
    chunk_cites = [c for c in cited if c.kind in ("chunk", "claim_row")]
    page_cites = [c for c in cited if c.kind == "page"]
    check.page_cites = len(page_cites)
    check.page_cites_truncated = sum(1 for c in page_cites if c.page_text_truncated)
    check.page_cites_unresolved = sum(
        1 for c in page_cites if c.page_id is not None and c.page_text is None
    )
    check.chunk_cites = sum(1 for c in chunk_cites if c.kind == "chunk")
    check.claim_row_cites = sum(1 for c in chunk_cites if c.kind == "claim_row")

    evidence_docs = {e.doc_sha256 for e in item.evidence}
    alternates = alternate_index(item)
    visual_shas = _visual_evidence_shas(item)
    check.evidence_total = len(item.evidence)
    hit_evidence: set[int] = set()
    #: (doc sha, start, end) of every cited chunk span that landed on an EVIDENCE document — the
    #: input to the H4 adjacency reading below. Twin documents are excluded on purpose.
    cited_spans: list[tuple[str, int, int]] = []

    for cite in chunk_cites:
        sha = cite.doc_sha256
        # The span the evidence readings (5), (5b) and (5c) use: the holding chunk's for a chunk cite; for a claim_row
        # cite its OWN claim span whenever the claim fields are present and the span did not FAIL; a FAILED row is
        # off-evidence and adds no H4 span (``row_failed``); the holding chunk's span only when the claim fields are
        # absent (a pre-residual capture, counted claim_span_unverified). OI-509 residual, controller decision C2 (a),
        # Fable fold 4 + branch r2 MINOR 1. NOTE: a row's citations_off_evidence is therefore a NEW population, not
        # comparable between lever-on and lever-off runs.
        span_start, span_end = cite.char_start, cite.char_end
        row_failed = False
        if cite.kind == "claim_row":
            claim_span, row_failed = _check_claim_span(
                check, cite, canon_for(sha) if sha is not None else None, root
            )
            if claim_span is not None:
                span_start, span_end = claim_span
        # (3) raw-span resolution
        if sha is None or cite.char_start is None:
            check.identity_unresolved += 1
        else:
            verdict = _resolve_span(root, sha, int(cite.char_start))
            if verdict is True:
                check.raw_span_ok += 1
            elif verdict is False:
                check.raw_span_failed += 1
            else:
                check.raw_span_unverified += 1

        # (4) chunk identity — text/table only. A VISUAL cite is NEVER checked this way and
        # never mints canon_mismatch: the embed stage rewrites a visual chunk's text to its
        # caption/transcription, so its run-time sha is sha256(caption).
        visual_hit = False
        if cite.chunk_kind == "visual" or cite.visual:
            if cite.chunk_text_sha256 is not None and cite.chunk_text_sha256 in visual_shas:
                visual_hit = True
        elif (
            cite.chunk_kind in ("text", "table")
            and sha is not None
            and cite.char_start is not None
            and cite.char_end is not None
            and cite.chunk_text_sha256 is not None
        ):
            canon = canon_for(sha)
            if canon is None:
                check.canon_missing += 1
            else:
                sliced = canon[int(cite.char_start) : int(cite.char_end)]
                if sha256_text(sliced) != cite.chunk_text_sha256:
                    check.canon_mismatch += 1

        # (5) evidence overlap
        if visual_hit:
            check.cites_on_evidence_doc += 1
            for idx, ev in enumerate(item.evidence):
                if ev.frame == "chunk" and ev.chunk_text_sha256 == cite.chunk_text_sha256:
                    hit_evidence.add(idx)
            continue
        if sha is None:
            continue
        if evidence_docs and sha not in evidence_docs:
            if sha not in alternates:
                check.citations_wrong_doc += 1
                continue
            # (5b) the TWIN rule (E10 finding 3): a byte-identical sibling document carries the
            # same quote, so a cite landing on it is credited by the SAME span-overlap rule —
            # against the twin's OWN occurrence offsets, never the evidence document's. It counts
            # as a cite on an evidence document (so `retrieval_miss` stays a retrieval reading)
            # and is sub-counted so the credit is never invisible.
            check.citations_alternate_doc += 1
            check.cites_on_evidence_doc += 1
            if row_failed:
                check.citations_off_evidence += 1
                continue
            if span_start is None or span_end is None:
                continue
            canon = canon_for(sha)
            if canon is None:
                # E10 minor 7, ACCEPTED: the twin's own canonical text IS the frame this credit
                # is read in (the authored offsets index the EVIDENCE document, not this one), so
                # with no canon the cite is unreadable rather than wrong. Counted in
                # `canon_missing` and left out of BOTH `evidence_hit_alternate` and
                # `citations_off_evidence`; it already counted into `cites_on_evidence_doc`
                # above, which is what keeps a missing file from minting `retrieval_miss`.
                check.canon_missing += 1
                continue
            overlapped = False
            for idx in alternates[sha]:
                quote = item.evidence[idx].quote
                for occ_start, occ_end in _quote_occurrences(canon, quote):
                    if _overlaps(int(span_start), int(span_end), occ_start, occ_end):
                        hit_evidence.add(idx)
                        check.evidence_hit_alternate += 1
                        overlapped = True
                        break
            if not overlapped:
                check.citations_off_evidence += 1
            continue
        if evidence_docs:
            check.cites_on_evidence_doc += 1
        if row_failed:
            if evidence_docs:
                check.citations_off_evidence += 1
            continue
        if span_start is None or span_end is None:
            continue
        cited_spans.append((sha, int(span_start), int(span_end)))
        overlapped = False
        for idx, ev in enumerate(item.evidence):
            if ev.doc_sha256 != sha:
                continue
            if _overlaps(int(span_start), int(span_end), ev.char_start, ev.char_end):
                hit_evidence.add(idx)
                overlapped = True
        if not overlapped and evidence_docs:
            check.citations_off_evidence += 1

    check.evidence_hits = len(hit_evidence)

    # (5c) H4 adjacency — the minimum distance between a cited span and an authored span on the
    # SAME document. Measurement only: it mints nothing and gates nothing.
    # MINOR-4 (review fold): only `canonical`-frame evidence rows are in the same frame as a
    # cite's `char_start`/`char_end`. A `chunk`-frame row's offsets index the CHUNK, so a gap
    # measured against one is a different quantity; such rows are EXCLUDED rather than mixed in
    # (the visual-seed items are where they occur).
    gaps = [
        span_gap(start, end, ev.char_start, ev.char_end)
        for sha, start, end in cited_spans
        for ev in item.evidence
        if ev.doc_sha256 == sha and ev.frame == "canonical"
    ]
    check.wrong_evidence_gap_chars = min(gaps) if gaps else None

    # (6) post-check classes, read from the frozen record
    check.post_check_classes = _post_check_classes(record.post_check)

    # (7) answer language
    check.answer_language = answer_language(markdown, min_chars=min_chars, lid_reader=lid_reader)
    if check.answer_language.method == "unmeasurable":
        check.language_ok = None
    else:
        check.language_ok = check.answer_language.value == item.language
    return check


def check_run(
    records: list[SurgeAnswerRecord],
    items: dict[str, SurgeItem],
    *,
    derived_root: Path | str,
    min_chars: int = DEFAULT_MIN_CHARS,
    lid_reader: Callable[[str], tuple[str, float]] | None = None,
    citation_check_profile: str = CITATION_CHECK_PROFILE_FALLBACK,
    excluded_items: Collection[str] = (),
    pack_amendment: Mapping[str, Any] | None = None,
) -> tuple[list[CiteCheck], dict[str, Any]]:
    """Every record with a matching item, plus the RUN-LEVEL summary.

    ``derived_root_invalid`` is the r1 finding V-4 rule: a non-zero ``raw_span_unverified``
    anywhere means the derived root is mis-pinned, which is ONE run-level reading, never a pile
    of per-item provenance flaws. ``raw_span_failed`` stays per-item.

    ``excluded_items`` / ``pack_amendment`` (R-132-3): a record of an item the registered amendment EXCLUDED is not
    checked and is listed as ``items_excluded_by_amendment`` — never as ``items_not_in_pack`` (it is in the frozen
    pack); both keys appear only when an amendment was given, so a frozen-pack summary is byte-identical to before.
    """
    checks: list[CiteCheck] = []
    missing: list[str] = []
    excluded = set(excluded_items)
    skipped_excluded: list[str] = []
    for rec in records:
        item = items.get(rec.unit_id)
        if item is None:
            if rec.unit_id in excluded:
                skipped_excluded.append(rec.unit_id)
            else:
                missing.append(rec.unit_id)
            continue
        checks.append(
            check_record(
                rec, item, derived_root=derived_root, min_chars=min_chars, lid_reader=lid_reader
            )
        )
    unverified = sum(c.raw_span_unverified for c in checks)
    summary = {
        "n_checked": len(checks),
        "items_not_in_pack": missing,
        "raw_span_unverified_total": unverified,
        "raw_span_failed_total": sum(c.raw_span_failed for c in checks),
        "canon_mismatch_total": sum(c.canon_mismatch for c in checks),
        "identity_unresolved_total": sum(c.identity_unresolved for c in checks),
        "canon_missing_total": sum(c.canon_missing for c in checks),
        "evidence_hit_alternate_total": sum(c.evidence_hit_alternate for c in checks),
        "citations_alternate_doc_total": sum(c.citations_alternate_doc for c in checks),
        # OI-399 / review MAJOR 3: how much CITED synthesis-page text the grader was not shown.
        "page_cites_truncated_total": sum(c.page_cites_truncated for c in checks),
        "page_cites_unresolved_total": sum(c.page_cites_unresolved for c in checks),
        "error_records": sum(1 for c in checks if c.error is not None),
        "derived_root": str(derived_root),
        # Session 90 lane P: the INSTRUMENT the run's own `post_check` was taken with. A
        # `citation_strip` reading is only comparable with another taken under the same profile.
        "citation_check_profile": citation_check_profile,
        # the V-4 rule, and ONLY the V-4 rule: cites whose document has no spanmap under this
        # root. An unresolved run-time identity or an absent canon file is its own line.
        "derived_root_invalid": unverified > 0,
    }
    # OI-509: present only when a row cite exists, so a row-free run's summary is byte-identical.
    # OI-509 residual: every row-only counter is totalled the same way (present only when > 0).
    for key in ROW_ONLY_COUNTERS:
        total = sum(getattr(c, key) for c in checks)
        if total:
            summary[f"{key}_total"] = total
    if pack_amendment is not None:
        summary["pack_amendment"] = dict(pack_amendment)
        summary["items_excluded_by_amendment"] = sorted(skipped_excluded)
    return checks, summary


# ------------------------------------------------------------------------------------ CLI


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.citecheck",
        description="Deterministic citation check over a frozen surge raw.jsonl (no database).",
    )
    ap.add_argument("--raw", required=True, type=Path, help="the run's raw.jsonl")
    ap.add_argument("--pack", required=True, type=Path, help="the pack's items.jsonl")
    ap.add_argument("--derived-root", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path, help="citecheck.jsonl to write")
    ap.add_argument("--summary", type=Path, default=None, help="citecheck-summary.json")
    ap.add_argument("--min-chars", type=int, default=DEFAULT_MIN_CHARS)
    ap.add_argument(
        "--amendment",
        type=Path,
        default=None,
        help="a registered re-anchor amendment of the pack (R-132-3): evidence is read at its amended offsets and "
        "an excluded item's record is not checked. REFUSED (rc 4) when it was written for another pack.",
    )
    args = ap.parse_args(argv)

    from surge.amendment import load_chain_items

    try:
        chain = load_chain_items(args.pack, args.amendment)
    except (OSError, ValueError) as exc:
        print(f"REFUSED: amendment: {exc}", file=sys.stderr)
        return 4
    items = {item.id: item for item in chain.items}
    records = load_records(args.raw)
    profile = citation_check_profile_of(raw_header(args.raw))
    print(f"citation_check_profile: {profile}")
    checks, summary = check_run(
        records,
        items,
        derived_root=args.derived_root,
        min_chars=args.min_chars,
        citation_check_profile=profile,
        excluded_items=chain.excluded_items,
        pack_amendment=chain.amendment,
    )
    write_jsonl(args.out, [c.model_dump() for c in checks])
    summary_path = args.summary or args.out.with_name("citecheck-summary.json")
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
