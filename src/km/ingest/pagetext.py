"""PageText artifact — per-page parsed content written by the parse and ocr stages
and consumed by normalize (pinned contract: docs/plans/wave-3a-spine-ingest.md,
"PageText artifact").

Layout: ``derived/pagetext/<sha256>/<NNNN>.json``. ``page`` is 1-based for
paginated formats; non-paginated formats (DOCX/TXT/HTML/MD/code/XLSX) write a
single artifact with ``page: 0``. ``figures[].path`` is relative to ``derived/``.
``quoted_spans`` are offsets into this page's ``markdown`` (EML only). All writes
are atomic (tempfile + os.replace), matching km.common.spanmap conventions.

TYPOGRAPHY CHOKE POINT (OI-70). ``write_pagetext`` is the SINGLE place every PageText
in the system is serialized (3 production callers: parse.py, ocr.py, identify.py), so it
is the one place pre-canonical typography normalization is GUARANTEED — closing all nine
parsers, the OCR write path and any future parser at once. Per-parser normalization is
therefore optional/belt-and-braces (five parsers were missed precisely because it was
per-parser). The normalizer (``km.ingest.typography``) is idempotent, so already-normalized
callers are unaffected.

CR FOLD (OI-634, owner ruling R-131-8). The same choke point folds carriage returns — CRLF -> LF,
then a lone CR -> LF, the HTML parser's own form (``parse.py`` folds each rendered block that way)
— so a native-PDF text layer (or any parser) can no longer carry CR into canon. It applies to what
is WRITTEN from now on (new documents; a re-parse or any stage rewrite of a page moves that page's
frame, and the chain that follows rebuilds canon and claims). Nothing on the READ side folds:
``read_pagetexts``, ``normalize.build_canonical`` and ``km.common.spanmap.read_canon_text`` stay
verbatim, so an existing document's canon re-builds byte-identical and is never rewritten.
"""

from __future__ import annotations

import bisect
import os
import tempfile
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from km.ingest.typography import normalize_typography


class Figure(BaseModel):
    """A figure exported from a page; ``path`` is relative to derived/."""

    id: str  # e.g. "p0003-f01"
    path: str  # e.g. "pages/<sha>/0003-f01.png"


class FigureText(BaseModel):
    """A8 / L2 (design §4.2, §6.1) — one figure's model-minted text, SPLIT in two.

    The two halves have different destinies and therefore cannot share one string:

    * ``description`` — interpretation. It becomes the visual chunk's caption
      (``documents.meta.figures[].caption``, written by normalize), which is retrieval-only
      and extraction-INELIGIBLE. Exactly today's caption role.
    * ``transcription`` — what the model labelled as printed in the figure. ONLY this half is
      written into the page markdown as a ``figure-text`` fence, i.e. only this half becomes
      canonical, extraction-eligible text.
    * ``parsed`` — False when the delimiter contract was not met (markers absent/out of order,
      or an empty transcription section). That is the §6.1 REFUSAL: no fence is written, the
      whole output stays a caption, and ``ingest.figure_text_unparsed`` fires. The parser
      guarantees the STRUCTURE of the split, never the honesty of the content — a description
      the model files under the transcription marker is the residual posture (a) accepts
      (D-IMPL-258), measured by D1b's per-section canary.
    """

    description: str = ""
    transcription: str = ""
    parsed: bool = False


class FigureCallPass(BaseModel):
    """Plan RUNAWAY R3: one figure CALL's reading — its budget (``max_tokens`` asked), its
    ``finish_reason`` and the CHARACTER length of its normalized raw output (characters, not tokens:
    ``OCRResult`` carries no completion count, and a cut call's token count is its budget by
    definition). ``finish_reason`` / ``chars`` are ``None`` when the call refused content-shaped."""

    budget: int
    finish_reason: str | None = None
    chars: int | None = None


class FigureCallRetry(FigureCallPass):
    """Plan RUNAWAY R3: the ONE 4,096 retry (R-122-26/37), when it ran. ``screen`` is the existing
    canon check's verdict on its transcription; ``outcome`` is its ``finish_reason`` when its answer
    was used, ``"refused:<reason>, first kept"`` when it was refused and the passing first answer was
    kept, ``"refused:<reason>"`` when it was refused and there was no first answer to keep.

    Plan OI608WIRE W2: ``analyzer`` — the WHOLE mapping the OI-608 seam returned for the RETRY's own answer (``None``
    when the retry raised content-shaped, or the seam was empty). REPORT-ONLY: it never changes the R-122-26 keep-4096
    disposition. Serialised as ``null`` when ``None`` (write_pagetext's exclude is top-level only)."""

    screen: str | None = None
    outcome: str
    analyzer: dict[str, Any] | None = None


class FigureCall(BaseModel):
    """Plan RUNAWAY R3 / R-122-45 (OI-609 step 1): the per-figure record of ONE pass of the figure
    stage, keyed by figure path on ``PageText.figure_calls``. REPORT-ONLY instrumentation (a
    diagnostic, D-IMPL-278 decision 1). DETERMINISTIC by construction — a pure function of the
    answer(s) and the config: NO timestamp, latency, call ordinal or attempt counter (the converge
    pins depend on it; live latency is read from the gateway ledger).

    * ``first`` — the first call; ``screen`` — the existing canon check's verdict on its
      transcription (``safe_for_canon``); ``analyzer`` — the WHOLE mapping the OI-608 seam returned
      for the FIRST answer, on every answer with text, stop and length alike (plan OI608WIRE W2, F23:
      a shadow verdict; ``None`` while the seam is empty or when the call refused content-shaped);
      ``retry`` — the one retry, when it ran.
    * ``decision`` — ``accepted`` | ``refused:<reason>`` | ``scaffold_only`` | ``furniture_only`` |
      ``analyzer_withheld`` (owner ruling R-123-3, lever ``[ocr].figure_cut_withhold``: a first answer
      cut at the cap that passed every guard and the VALIDATED OI-608 analyzer blocked — caption only).
    * ``cut_at`` — the MARK: the budget of a CUT answer kept in canon (``None`` = the kept text ended
      on stop, or nothing was kept); ``final_chars`` — characters of the transcription kept (0 when
      nothing was kept).
    * ``kind_desc`` / ``kind_struct`` — the deterministic ``fig-kind-v0`` / ``fig-struct-v0``
      readings (rule id stamped); ``layout_label`` — the dots category of the source box when the
      figure IS a dots crop, else ``None``, with ``layout_label_why``.
    """

    first: FigureCallPass
    screen: str | None = None
    analyzer: dict[str, Any] | None = None
    retry: FigureCallRetry | None = None
    decision: str = ""
    cut_at: int | None = None
    final_chars: int = 0
    kind_desc: dict[str, Any] | None = None
    kind_struct: dict[str, Any] | None = None
    layout_label: str | None = None
    layout_label_why: str | None = None


class DotsPicture(BaseModel):
    """OI-45 residual (1): ONE ``Picture`` element of the page's km-ocr-dots layout, and what the
    crop route did with it. Persisted on the artifact (never held in ``prepare`` memory) because a
    retried OCR batch SKIPs every page already on disk, and the commit derives the route's drops
    from these rows over the complete page set.

    ``bbox`` is the element's bbox AS EMITTED (canvas space; a malformed value kept verbatim, so an
    offline replay can re-crop without a model call). ``rect_px`` is the crop rectangle in render
    pixels (``None`` when no usable rectangle exists). ``outcome`` is one of: a figure id
    (``"pNNNN-fNN"``), a drop reason (``km.ingest.figures.REASONS`` — ``box-unusable``,
    ``below-size-floor``, ``render-failed``, ``per-doc-cap``), ``"runaway_page"`` (the page's
    km-ocr read ran away: not judged, not cropped) or ``"not_cropped"`` (the
    ``[figures].ocr_dots_picture`` lever is off). Rows are in READING order; a row's drop ordinal is
    its index + 1 in both drop writers."""

    bbox: Any = None
    rect_px: list[int] | None = None
    outcome: str
    detail: dict = Field(default_factory=dict)


class DotsCanvas(BaseModel):
    """OI-45 residual (1): the coordinate record of a page carrying dots ``Picture`` boxes — the
    render's dims, the processor canvas they map to (``km.ingest.dots_geometry``, pinned params),
    every layout element's max extent, and the per-page predicate (``holds`` / ``under_fill`` /
    ``outside``). ``None`` fields when the render header could not be read."""

    render_w: int | None = None
    render_h: int | None = None
    canvas_w: int | None = None
    canvas_h: int | None = None
    params: str = ""
    max_extent_xy: list[float] | None = None
    predicate: str | None = None


class PageText(BaseModel):
    page: int
    source: Literal["native", "ocr"]
    markdown: str
    ocr_conf: float | None = None  # None for native pages
    figures: list[Figure] = Field(default_factory=list)
    #: A8 / L2 (design §4.2). Per-figure model-minted text, keyed by the figure's ``path``
    #: (the SAME string ``figures[].path``, ``documents.meta.figures[].path`` and
    #: ``chunks.image_path`` carry, so the key needs no second identity). Written by the
    #: ``figure`` stage; empty on every page the stage passed through (no figure) and on every
    #: artifact written before this field existed, which keeps the on-disk key set stable
    #: (``write_pagetext`` emits it only when non-empty).
    figure_text: dict[str, FigureText] = Field(default_factory=dict)
    quoted_spans: list[tuple[int, int]] = Field(default_factory=list)
    #: OI-76 / OI-325 (W8-3 lane H). Half-open ``[start, end)`` offsets into ``markdown`` for the
    #: blocks emitted from inside an AUTHOR-DECLARED page landmark (``<header>``/``<footer>``/
    #: ``<aside>``, ``role=banner|contentinfo|navigation|complementary|search``) — html and mhtml
    #: only. ``km.ingest.frontmatter`` maps them to canonical offsets and marks them front matter,
    #: so site chrome becomes EXTRACT-INELIGIBLE; the canonical text itself is untouched, which is
    #: why this is a span list and not a removal. Empty on every other page and on every artifact
    #: written before this field existed — ``write_pagetext`` emits it ONLY when non-empty, so the
    #: on-disk key set of a normal page is byte-identical to before (the ``figure_text`` precedent).
    landmark_spans: list[tuple[int, int]] = Field(default_factory=list)
    #: OI-60. The OCR model emitted the ``[NO_TEXT]`` abstention sentinel for this page;
    #: ``markdown`` is deliberately empty (the page has no legible content). Persisted so
    #: the abstention is durable/queryable and survives a crash-resume (the completing
    #: batch derives the OCR_NO_TEXT region rows + the documents.meta rollup from the
    #: COMPLETE on-disk page set, not from any single batch's in-memory state). Defaulting
    #: False keeps every artifact written before this field existed backward-compatible.
    ocr_abstained: bool = False
    #: OI-60. A standalone ``[NO_TEXT]`` line was found EMBEDDED in a page of real text
    #: (a prompt-following failure, not an abstention): the sentinel line(s) were stripped
    #: and the real text kept. Recorded so the failure mode is visible without dropping
    #: real content.
    ocr_sentinel_inline: bool = False
    #: OI-121. The OCR transcription for this page carried FEWER than
    #: ``[ocr].near_blank_min_alnum`` alphanumeric characters — page furniture (a bare folio
    #: number, a roman numeral) rather than content. ``markdown`` is deliberately emptied so
    #: ``build_canonical`` skips the page entirely, exactly as for an OI-60 abstention.
    #: Persisted so the classification is durable/queryable and survives a crash-resume (the
    #: completing batch derives the OCR_NEAR_BLANK region rows + the ``documents.meta``
    #: rollup from the COMPLETE on-disk page set, never from a single batch's in-memory
    #: state). Defaulting False keeps every pre-OI-121 artifact backward-compatible.
    ocr_near_blank: bool = False
    #: OI-121. The discarded transcription of a near-blank page. Kept on the artifact — not
    #: only in a log line — so the commit-side region ``detail`` can record WHAT was dropped
    #: even on a crash-resume (which re-derives everything from disk). Without it the drop is
    #: unrecoverable, the exact silent-degradation class OI-29 exists to close. Empty string
    #: whenever ``ocr_near_blank`` is False.
    #:
    #: Verbatim EXCEPT for one substitution: ``km.ingest.ocr.scrub_near_blank_text`` maps
    #: non-whitespace C0 controls 1-for-1 to U+0020 at capture (the same map, imported, that
    #: ``normalize_typography`` applies to ``markdown``). This field is the one OCR-path
    #: string the OI-70 write choke point does NOT reach — ``normalize_pagetext`` normalizes
    #: ``markdown`` only — and it is cast to ``jsonb`` at commit, where a U+0000 would roll
    #: the whole stage transaction back on every retry (PG-fatal NUL class). The substitution
    #: is offset- and word-segmentation-preserving, so the record stays faithful.
    ocr_near_blank_text: str = ""
    #: OI-121 residual. This page's OCR transcription is UNTRUSTWORTHY — a scheduler-side
    #: ``repetition_detection`` abort, a ``max_tokens`` truncation, or a client-side
    #: degeneration hit — that survived the F6 escalated retry (``OCR_RUNAWAY``). Persisted
    #: for exactly the reason the two flags above are: the decision is made in ``prepare``,
    #: which writes this artifact BEFORE the commit transaction, so an orchestrator retry
    #: re-runs ``prepare``, SKIPs every already-transcribed page, and carries no in-memory
    #: runaway list — the region row was silently lost. The completing batch's commit now
    #: derives the ``doc_regions`` rows + the ``documents.meta`` rollup from these flags
    #: over the COMPLETE on-disk page set instead. Unlike an abstained/near-blank page,
    #: ``markdown`` KEEPS the best-effort text (``transcribe_page_trusted``'s contract:
    #: page-set completeness stays whole); it is the region row, not a blanked page, that
    #: takes the untrustworthy text out of retrieval. Defaulting False keeps every
    #: pre-existing artifact backward-compatible.
    ocr_runaway: bool = False
    #: OI-121 residual. ``km.ingest.ocr._runaway_reason``'s verdict for this page as
    #: measured on the ESCALATED attempt — the value the region ``detail`` records. The
    #: vocabulary is CLOSED and each member names a different instrument:
    #: ``"repetition_detected"`` (the vLLM scheduler's n-gram loop breaker aborted the
    #: decode), ``"incrementing_drift"`` (OI-178 (a): ``km.ingest.ocr_drift`` saw a
    #: fabricated block looped under a MUTATING counter — the mode that mimics progress,
    #: escapes the scheduler and the zlib guard, and was previously filed as ``"length"``),
    #: ``"length"`` (the decode cap stopped it and no more specific arm fired),
    #: ``"repetition"`` (a single character run ≥ 100, ``normalize.detect_degenerate`` —
    #: the CLIENT-side guard only: vLLM's own ``finish_reason = "repetition"`` names the
    #: scheduler class and is normalised to ``"repetition_detected"`` by the emitter, so
    #: the two producers of the string never share a spelling on disk),
    #: ``"low-entropy"`` (zlib ratio below the floor, same guard). The scorer's second
    #: reader ``score_ocr_differential.RUNAWAY_REASON_ALIASES`` folds the historical
    #: ``"repetition"`` spelling of the scheduler class into ``"repetition_detected"`` for
    #: census keys ONLY — the emitter never double-maps, and the raw value is what is on
    #: disk. Empty string whenever ``ocr_runaway`` is False.
    ocr_runaway_reason: str = ""
    #: OI-121 residual. The escalated attempt's ``finish_reason`` / ``stop_reason``, kept
    #: alongside the verdict so the crash-resume-derived region ``detail`` is IDENTICAL to
    #: the one the in-batch path writes (the gateway rewrites finish_reason to "stop", so
    #: ``stop_reason`` is the only place a scheduler-side abort is visible). ``None`` on a
    #: page that is not flagged, and on a provider response that omitted them.
    ocr_runaway_finish_reason: str | None = None
    ocr_runaway_stop_reason: str | None = None
    #: W8-4 (owner decision 2026-09-19). Which leg of the dots→Qwen hybrid transcribed this
    #: page: ``"dots"``, ``"picture_reroute"`` (a ``Picture`` element routed it to the
    #: incumbent, D-IMPL-18) or ``"dots_fallback"`` (the dots layout was unusable and the page
    #: fell back to the incumbent ``km-ocr`` instead of failing the OCR job), plus two more
    #: written by other paths: ``"incumbent_dots_absent"`` (OI-438 ``auto``) and
    #: ``"dots_selected"`` (OI-472: a Picture reroute whose canon text the selection rule took
    #: from dots — see ``hybrid_dots_selected``). ``None`` on a
    #: native page, on every page transcribed with the hybrid OFF, and on every artifact
    #: written before this field existed — so an absent key is "not a hybrid page", never
    #: "route unknown but hybrid".
    hybrid_route: str | None = None
    #: W8-4. Set ONLY on ``hybrid_route == "dots_fallback"``: one of
    #: ``km.ingest.ocr.HYBRID_FALLBACK_REASONS`` (the ONE enumeration site — the body is not
    #: parseable JSON, is not an array, is an array the layout reader cannot read, or — plan
    #: RUNAWAY R1 — was cut at ``length`` and screened degenerate before any escalation).
    #: Persisted for exactly the reason the runaway quartet above is: the
    #: decision is made in ``prepare``, which writes this artifact BEFORE the commit
    #: transaction, so a retried batch SKIPs the page and carries nothing in memory — the
    #: completing batch's commit derives the audit rows + the ``documents.meta`` rollup from
    #: these flags over the COMPLETE on-disk page set.
    hybrid_fallback_reason: str | None = None
    #: W8-4. The DOTS call's own finish/stop signals at the moment of the fallback (the page
    #: markdown is the INCUMBENT's, so its signals describe km-ocr). ``None`` when unknown.
    hybrid_dots_finish_reason: str | None = None
    hybrid_dots_stop_reason: str | None = None
    #: OI-472. dots' OWN reading of a page the hybrid re-routed to ``km-ocr`` because dots
    #: flagged a ``Picture`` (``OCRResult.hybrid_dots_markdown``): before OI-472 it was dropped
    #: in ``transcribe_page`` and survived nowhere. ``""`` = dots returned no text element;
    #: ``None`` = not a picture reroute (or the layout reader could not render the array), and
    #: then the key is ABSENT on disk. **A side field — it NEVER reaches canon by itself**:
    #: ``normalize.build_canonical`` reads ``markdown`` only. The ONE text a page contributes to
    #: canon is ``markdown``; when the selection rule chose dots (``hybrid_dots_selected`` set),
    #: ``markdown`` holds dots' text and this field is its record. Typography-normalised at the
    #: same write choke point as ``markdown`` (``normalize_pagetext``).
    hybrid_dots_markdown: str | None = None
    #: OI-472. Set ONLY when the pre-registered selection rule (``km.ingest.ocr.dots_selection``,
    #: lever ``[ocr].hybrid_picture_dots_select``, default OFF) put dots' text into ``markdown``
    #: instead of ``km-ocr``'s: one of ``km.ingest.ocr.DOTS_SELECTION_REASONS`` — the verdict on
    #: the ``km-ocr`` read that made it unusable. On such a page ``hybrid_route`` is
    #: ``"dots_selected"`` and the abstained / near-blank / runaway flags describe the text IN
    #: canon (dots'), so they are False. ``None`` (key absent on disk) everywhere else.
    hybrid_dots_selected: str | None = None
    #: OI-472 (Fable r1 MINOR-4). On a page whose canon text the selection rule took from dots,
    #: the km-ocr read's RUNAWAY verdict (the D-IMPL-262 closed vocabulary, e.g.
    #: ``"repetition_detected"``) — the flags above describe dots' text and are cleared, so
    #: without this the verdict would survive only in a log line. Carried into the commit's
    #: rollup + audit row. ``None`` (key absent on disk) everywhere else.
    hybrid_dots_selected_runaway_reason: str | None = None
    #: OI-45 residual (1). One row per dots ``Picture`` element on a page the hybrid re-routed
    #: (or selected dots' text on) because of a Picture — RECORDED whenever that branch ran,
    #: whatever the ``[figures].ocr_dots_picture`` lever says, so a dark deploy still collects
    #: production boxes. ``None`` (key absent on disk) on every other page. See ``DotsPicture``.
    hybrid_dots_pictures: list[DotsPicture] | None = None
    #: OI-45 residual (1). The coordinate record beside ``hybrid_dots_pictures`` (``DotsCanvas``);
    #: ``None`` (key absent) wherever that field is ``None``.
    hybrid_dots_canvas: DotsCanvas | None = None
    #: Plan RUNAWAY R1 (R-123-1). ``OCRResult.hybrid_dots_cut_screen`` — the screen's
    #: ``detect_degenerate`` verdict on a dots body cut at ``length`` (the page fell back under
    #: ``dots_layout_degenerate`` without the escalate-once). ``None`` (key ABSENT on disk)
    #: everywhere else, so every existing artifact re-serialises byte-identically.
    hybrid_dots_cut_screen: str | None = None
    #: Plan RUNAWAY R2. ``OCRResult.ocr_escalation_screen`` — the F6 screen's
    #: ``detect_degenerate`` verdict on a km-ocr cut labelled ``length``: the FIRST result was
    #: persisted WITHOUT an escalation and the page is OCR_RUNAWAY with reason ``length``
    #: unchanged. ``None`` (key ABSENT on disk) everywhere else.
    ocr_escalation_screen: str | None = None
    #: Plan RUNAWAY R3 / R-122-45 (OI-609 step 1). The per-figure records of the figure stage's
    #: LAST pass that wrote this page, keyed by figure path (``FigureCall``). Rides EXACTLY with
    #: ``figure_text``: built in the same rewrite, compared in the same converge check, written only
    #: through ``write_pagetext``. ``None`` (key ABSENT on disk) on every page the stage never
    #: wrote with a record, so every existing artifact re-serialises byte-identically.
    figure_calls: dict[str, FigureCall] | None = None
    #: OI-334 side (A) (``km.ingest.tex_glyph``). The sha256 of the dots-route TeX -> glyph rule (N1b) that rewrote
    #: THIS page's ``markdown`` — the "applied exactly once" marker: ``tex_glyph.apply_to_pagetext`` refuses a page
    #: that already carries one (the rule is NOT idempotent). Set ONLY on a page the rule changed; ``None`` (key ABSENT
    #: on disk) everywhere else, so every existing artifact re-serialises byte-identically.
    tex_glyph_rule: str | None = None
    #: OI-334 side (A). How many ``markdown`` lines the rule changed on this page; ``None`` (key absent) exactly where
    #: ``tex_glyph_rule`` is.
    tex_glyph_lines: int | None = None

    @field_validator("ocr_runaway_stop_reason", "hybrid_dots_stop_reason", mode="before")
    @classmethod
    def _stop_reason_is_a_string(cls, value: object) -> str | None:
        """vLLM's ``stop_reason`` is the served stop TOKEN's integer id on a clean finish
        (dots emits ``151673`` on every page) and a string only on a scheduler abort
        (``"repetition_detected"``). Session 99: the first fallback page with an int here
        raised ``ValidationError``, the OCR job failed 3x and the claim arm voided — a
        per-page model signal must never become a stage exception. The artifact boundary
        therefore accepts any scalar and stores its string; ``None`` stays ``None``."""
        if value is None or isinstance(value, str):
            return value
        return str(value)


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write-temp + fsync + rename; artifact gets the umask-derived mode (not 0600)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        umask = os.umask(0)
        os.umask(umask)
        os.fchmod(fd, 0o666 & ~umask)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def pagetext_dir(derived_dir: Path, sha256: str) -> Path:
    return Path(derived_dir) / "pagetext" / sha256


def pagetext_path(derived_dir: Path, sha256: str, page: int) -> Path:
    return pagetext_dir(derived_dir, sha256) / f"{page:04d}.json"


def fold_cr(text: str) -> str:
    """OI-634 / R-131-8: CRLF -> LF, then a lone CR -> LF (the HTML parser's exact form).

    Idempotent, and it commutes with ``normalize_typography`` (which never emits a CR and treats CR as
    whitespace). A lone CR maps 1-for-1, so it moves no offset; each CRLF loses its CR.
    """
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _crlf_cr_positions(text: str) -> list[int]:
    """Ascending indices of every CR that ``fold_cr`` DELETES (a CR immediately followed by LF)."""
    out: list[int] = []
    i = text.find("\r\n")
    while i != -1:
        out.append(i)
        i = text.find("\r\n", i + 2)
    return out


def _remap_across_fold(spans: list[tuple[int, int]], deleted: list[int]) -> list[tuple[int, int]]:
    """Move half-open ``[start, end)`` offsets into ``text`` onto ``fold_cr(text)``, exactly.

    An offset ``o`` drops by the number of deleted CRs strictly before it; an offset pointing AT a deleted CR
    lands on the LF that follows it (the CR is gone, the LF takes its index). Every span therefore covers exactly
    the characters it covered before, minus each deleted CR (a lone CR stays, as LF) — NOT always the fold of
    its old text: a span ending between a CR and its LF (``"ab\\r"`` in ``"ab\\r\\ncd"``) becomes ``"ab"``, never
    ``"ab\\n"``. A deterministic remap, never a guess.
    """
    return [
        (s - bisect.bisect_left(deleted, s), e - bisect.bisect_left(deleted, e)) for s, e in spans
    ]


def normalize_pagetext(pt: PageText) -> PageText:
    """Apply pre-canonical typography normalization (OI-70) and the CR fold (OI-634) to a PageText.

    Returns ``pt`` unchanged (identity) when the markdown is already clean — so the four
    parsers that already normalize, and every clean page, incur no copy. Otherwise returns
    a NEW PageText via ``model_copy`` (the input is never mutated).

    PROVENANCE GUARD (invariant #1): if TYPOGRAPHY normalization would CHANGE the markdown while
    ``quoted_spans`` is non-empty, the offsets it carries would silently shift — raise
    ``ValueError`` instead. Unreachable today (the only span-bearing path, EML, normalizes
    inside ``_body_markdown`` BEFORE computing spans), but a loud crash naming the sha/page
    is the correct behaviour if a future edit reorders that.

    The CR fold (OI-634, R-131-8) runs AFTER typography and is span-SAFE by construction: it is a fixed,
    position-computable edit (each CRLF loses its CR; a lone CR is replaced 1-for-1), so the offsets that
    index ``markdown`` — ``quoted_spans`` and ``landmark_spans`` — are REMAPPED exactly
    (:func:`_remap_across_fold`), never refused and never left stale. EML folds CRLF AND a lone CR (``pagetext.fold_cr``)
    before computing its spans (``eml._body_markdown``, OI-641), so no CR reaches this fold from there.
    """
    # OI-472: the kept dots reading joins the choke point (it is the text a selection puts into
    # `markdown`, and an offline reader must see what canon would have held). It carries no
    # spans, so the provenance guard below stays about `markdown` alone.
    dots = pt.hybrid_dots_markdown
    new_dots = fold_cr(normalize_typography(dots)) if dots is not None else None
    if new_dots != dots:
        pt = pt.model_copy(update={"hybrid_dots_markdown": new_dots})
    new = normalize_typography(pt.markdown)
    if new != pt.markdown and pt.quoted_spans:
        raise ValueError(
            f"typography normalization changed markdown while quoted_spans is non-empty "
            f"(page {pt.page}): spans would shift silently — normalize BEFORE computing spans"
        )
    folded = fold_cr(new)
    if folded == pt.markdown:
        return pt
    update: dict[str, Any] = {"markdown": folded}
    deleted = _crlf_cr_positions(new)
    if deleted:
        if pt.quoted_spans:
            update["quoted_spans"] = _remap_across_fold(list(pt.quoted_spans), deleted)
        if pt.landmark_spans:
            update["landmark_spans"] = _remap_across_fold(list(pt.landmark_spans), deleted)
    return pt.model_copy(update=update)


def write_pagetext(derived_dir: Path, sha256: str, pt: PageText) -> Path:
    # The typography choke point (OI-70): normalize at the single serialization site so
    # every parser + the OCR path store consistent, groundable text — and, since OI-634 (R-131-8), CR-free
    # text (CRLF/lone CR -> LF, span offsets remapped). Idempotent.
    try:
        pt = normalize_pagetext(pt)
    except ValueError as e:
        # The guard names only the page (PageText carries no sha); add it here for audit.
        raise ValueError(f"doc {sha256}: {e}") from None
    path = pagetext_path(derived_dir, sha256, pt.page)
    # OI-60: keep the on-disk JSON key set STABLE for the overwhelming-majority normal page
    # (both flags False) — byte-identical to pre-OI-60 artifacts and to the pinned-key
    # contract — by emitting the abstention flags ONLY when True (absent ⇒ False on read via
    # the field defaults). A page that abstained / carried an inline sentinel — the rare
    # exception — carries the flag, which is exactly the durable record commit reads back.
    # OI-121 joins that contract (review M7): the near-blank flag + its discarded text are
    # emitted ONLY on a near-blank page, so a normal page's key set is unchanged by this
    # field pair, and an OI-60 page's key set is unchanged too.
    exclude: set[str] = set()
    # A8 / L2: the figure-text map joins the same convention — emitted ONLY on a page that
    # actually carries figure text, so a figure-less page's key set is byte-identical to a
    # pre-A8 artifact and the figure stage's pass-through changes nothing on disk.
    if not pt.figure_text:
        exclude |= {"figure_text"}
    # OI-76 html rule (W8-3 lane H): same convention — emitted ONLY on a page that actually
    # carries landmark chrome, so an html page without any and every non-html page keep a
    # byte-identical key set.
    if not pt.landmark_spans:
        exclude |= {"landmark_spans"}
    if not (pt.ocr_abstained or pt.ocr_sentinel_inline):
        exclude |= {"ocr_abstained", "ocr_sentinel_inline"}
    if not pt.ocr_near_blank:
        exclude |= {"ocr_near_blank", "ocr_near_blank_text"}
    # OI-121 residual: the runaway quartet joins the same convention — emitted ONLY on a
    # flagged page, so a normal page's (and an OI-60/near-blank page's) key set is unchanged.
    if not pt.ocr_runaway:
        exclude |= {
            "ocr_runaway",
            "ocr_runaway_reason",
            "ocr_runaway_finish_reason",
            "ocr_runaway_stop_reason",
        }
    # W8-4: the hybrid marks join the same convention — emitted ONLY on a page the hybrid
    # actually transcribed, so an incumbent-arm page's (and every native page's) key set is
    # byte-identical to a pre-W8-4 artifact, and the fallback trio only appears on a page
    # that actually fell back.
    if pt.hybrid_route is None:
        exclude |= {"hybrid_route", "hybrid_fallback_reason"}
    if pt.hybrid_fallback_reason is None:
        exclude |= {"hybrid_fallback_reason"}
    if pt.hybrid_dots_finish_reason is None:
        exclude |= {"hybrid_dots_finish_reason"}
    if pt.hybrid_dots_stop_reason is None:
        exclude |= {"hybrid_dots_stop_reason"}
    # OI-472: same convention — the kept dots reading appears only on a picture reroute, the
    # selection reason only on a page whose canon text the selection rule took from dots.
    if pt.hybrid_dots_markdown is None:
        exclude |= {"hybrid_dots_markdown"}
    if pt.hybrid_dots_selected is None:
        exclude |= {"hybrid_dots_selected"}
    if pt.hybrid_dots_selected_runaway_reason is None:
        exclude |= {"hybrid_dots_selected_runaway_reason"}
    # OI-45 residual (1): same convention — the dots Picture records appear only on a page whose
    # layout carried a Picture, so every other page's key set is unchanged.
    if pt.hybrid_dots_pictures is None:
        exclude |= {"hybrid_dots_pictures"}
    if pt.hybrid_dots_canvas is None:
        exclude |= {"hybrid_dots_canvas"}
    # Plan RUNAWAY R1/R2: the two screen carriers appear only on a page a screen flagged.
    if pt.hybrid_dots_cut_screen is None:
        exclude |= {"hybrid_dots_cut_screen"}
    if pt.ocr_escalation_screen is None:
        exclude |= {"ocr_escalation_screen"}
    # Plan RUNAWAY R3: the per-figure records appear only on a page the figure stage wrote them on.
    if pt.figure_calls is None:
        exclude |= {"figure_calls"}
    # OI-334 side (A): the TeX -> glyph marker pair appears only on a page the rule changed.
    if pt.tex_glyph_rule is None:
        exclude |= {"tex_glyph_rule"}
    if pt.tex_glyph_lines is None:
        exclude |= {"tex_glyph_lines"}
    atomic_write_text(path, pt.model_dump_json(exclude=exclude))
    return path


def count_pagetexts(derived_dir: Path, sha256: str) -> int:
    """Number of PageText artifacts on disk for a document (native + ocr), WITHOUT
    parsing them — the cheap primitive behind the OCR→normalize page-completeness
    gate (OI-34). Mirrors :func:`read_pagetexts`'s all-numeric-stem filter so the
    count matches exactly what normalize would concatenate. 0 if none exist."""
    d = pagetext_dir(derived_dir, sha256)
    if not d.is_dir():
        return 0
    return sum(1 for p in d.glob("*.json") if p.stem.isdigit())


def read_pagetexts(derived_dir: Path, sha256: str) -> list[PageText]:
    """All PageText artifacts for a document, sorted by page. [] if none exist."""
    d = pagetext_dir(derived_dir, sha256)
    if not d.is_dir():
        return []
    # ":04d" writes FIVE digits at page >= 10000 — glob all-numeric stems rather
    # than exactly four digits so no page is silently invisible (reconciliation
    # T7-4); the isdigit filter also skips stray non-pagetext files.
    pts = [
        PageText.model_validate_json(p.read_text(encoding="utf-8"))
        for p in d.glob("*.json")
        if p.stem.isdigit()
    ]
    return sorted(pts, key=lambda pt: pt.page)
