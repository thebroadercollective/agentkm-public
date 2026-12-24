"""Figure stage — the claim-from-caption seam (A8 / L2; design §4.2, §5, §6.1).

    identify → parse → (ocr) → **figure** → normalize → langdetect → chunk → embed → extract → …

The VLM figure call moves OUT of ``embed`` and into this stage, which runs BEFORE
``normalize``, so its output can become CANONICAL text instead of a retrieval-only caption.
Net ``km-ocr`` call count is unchanged: the calls move stage, they do not multiply.

**The hop is a genuine pass-through.** Every document goes through ``figure``, including the
overwhelming majority that carry no figure at all. A document whose PageText artifacts hold no
``Figure`` rewrites no artifact, makes NO model call and touches no row: it performs its
job-state transition and enqueues ``normalize``. That is asserted, not hoped
(``test_figureless_document_passes_through_figure_stage``) — at pool 2 the difference between a
free hop and a corpus-wide bottleneck.

**The parser lives here, not in ``figures.py``** (declared deviation `[M1]` of the build plan
against design `:532`): ``figures.py`` is L1's module for figure DISCOVERY and drop accounting,
and the delimiter contract belongs with the stage that owns the call and the refusal.

**§6.1, stated exactly.** The prompt (``prompts/ocr/figure-v1.md``) asks for two delimited
sections. :func:`parse_figure_output` splits them and ONLY the transcription half is written
into the page markdown as a fenced ``figure-text`` block. Delimiters absent, out of order, or an
empty transcription section ⇒ **no fence at all**: the whole output stays a caption (today's
behaviour) and ``ingest.figure_text_unparsed`` fires. So the non-model mechanism D-IMPL-191
demands is met for the STRUCTURE of the split. It is NOT met for the CONTENT: a description, an
interpolated value or a hallucination placed under the transcription marker passes. That
residual is what owner posture (a) accepts (D-IMPL-258) and what D1b's per-section canary
measures — with ONE exception, the **chart guard** (:func:`is_axis_scaffolding`, owner ruling
of session 75 re-put after D1b): a transcription half that is an axis LADDER of bare unit-less
numbers writes no fence at all, falls back to caption-only and fires
``ingest.figure_text_scaffold_only``. That is a NON-MODEL mechanism (D-IMPL-191) **for the axis-
ladder hazard, and for that hazard only**: post-ruling review M2 ran it over the six frozen D1b
transcriptions and it fires on the dp-chart alone — the two AIRFLOW transcriptions, which are what
D2 condition 5 ("the airflow chart stays 0/4") names, read ``Q1..Q4`` plus "Axis ticks omitted
deliberately" and pass by PROMPT behaviour, not by this guard. A units-bearing fabrication
(``Q1 4800 m3/h``) and a one-line horizontal tick list (``0 1000 2000``) also pass, by
construction. **Condition 5 therefore stays a MEASURED bar**, read with the transcription-half
canary and this class's rate beside it; it is not discharged by the guard existing.

The rewrite is IDEMPOTENT across crash-resume and retry (``write_pagetext`` is the single
typography choke point, OI-70): a figure whose block is already present has it REPLACED, never
appended, so re-running the stage converges. Design §4.2's other half holds too — a figure whose
ACCEPTED halves are already stored is **skipped, not re-asked**, and only a job payload carrying
``{"force": true}`` re-asks and replaces.

**This stage also TAKES the document-scope coverage decision when ``parse``/``ocr`` deferred
it** (S75 seam 2, OI-307). A picture-bearing page's markdown at ``parse`` is a title plus a
``[[FIGURE …]]`` token — its text arrives HERE — so quarantining on ``PARSE_COVERAGE`` before this
stage has run kills exactly the documents the figure route exists for (measured live:
``c4-nameplate-deck-en.pptx``, audit row 136650, zero chunks and no ``figure`` job). When the
deferring stage left ``documents.meta.parse_coverage_deferred``, :func:`_recheck_coverage` re-runs
the SAME ``gate_a`` over the rewritten pages and commit applies the SAME ``apply_quarantine`` if the
document is still below the bar — same code, same detail, same chain stop, one stage later. The flag
is cleared either way, and a document that never carried it reads no gate at all.

**A refusal is never an outage.** :func:`content_shaped_reason` is the closed door: only a
failure about THIS IMAGE (a 4xx ABOUT THE IMAGE, a missing/unreadable derived file) becomes a
per-figure refusal. Admission, transport, gateway-config/auth (401/403/404 and a routing-marked
400), worker-resource and malformed-answer failures PROPAGATE, so the job fails
and retries exactly as pre-A8 ``embed`` did — this stage is not lane-gated and the model plane is
often down between sessions.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text as sqltext
from sqlalchemy.engine import Connection

from km.claims import si_units
from km.common.config import REPO_ROOT
from km.common.degradations.record import record as record_degradation
from km.common.fanout import run_fanout
from km.common.lang import KNOWN
from km.decide import hooks as _decide_hooks
from km.evalx.ocr_normalize import normalize_ocr_markdown
from km.ingest import cut_capture, gates, response_analyzer
from km.ingest import figure_analyzer_validated as _validated
from km.ingest import langdetect as _langdetect
from km.ingest.embed import CAPTION_FANOUT_K
from km.ingest.fences import FIGURE_TEXT_INFO
from km.ingest.figures import figure_config
from km.ingest.gates import (
    COVERAGE_CODE,
    GateOutcome,
    RegionLever,
    doc_scope_coverage,
    gate_a,
    region_lever,
)
from km.ingest.pagetext import (
    Figure,
    FigureCall,
    FigureCallPass,
    FigureCallRetry,
    FigureText,
    PageText,
    fold_cr,
    read_pagetexts,
    write_pagetext,
)
from km.ingest.quarantine import (
    DEFERRED_QUARANTINE_META_KEY,
    apply_quarantine,
    clear_deferred_quarantine,
    record_coverage_region,
)
from km.ingest.read_pass import PassSupersededError, Publish, may_write, publisher
from km.ingest.typography import normalize_typography
from km.orchestrator.core import (
    PERSONAL_FIGURE_DEFERRED_REASON,
    Job,
    NextJob,
    StageContext,
    StageResult,
)
from km.orchestrator.registry import register

log = logging.getLogger(__name__)

__all__ = [
    "merge_figure_counters",
    "DESCRIPTION_MARKER",
    "FENCE_INFO",
    "TRANSCRIPTION_MARKER",
    "apply_edits",
    "apply_figure_text",
    "content_shaped_reason",
    "figure_edit_paths",
    "figure_edits",
    "absence_statement_arm",
    "is_absence_statement",
    "is_axis_scaffolding",
    "is_furniture_only",
    "load_figure_prompt",
    "render_figure_prompt",
    "FigureTargetResolver",
    "figure_text_regions",
    "parse_figure_output",
    "refusal_reason",
    "remap_quoted_spans",
    "safe_for_canon",
]

#: The two literal marker lines the ``figure-v1`` prompt requires. Literal strings, matched on
#: a line of their own (surrounding whitespace tolerated, inline use is NOT a marker) — a
#: mechanism a prompt edit cannot weaken by accident.
DESCRIPTION_MARKER = "<<<DESCRIPTION>>>"
TRANSCRIPTION_MARKER = "<<<TRANSCRIPTION>>>"

#: The fence info string that labels a machine-derived canonical region. Visible in canon and
#: in every citation snippet (design §6, "what already mitigates it"). ONE constant with the
#: shared fence scanner, which reads it to tell a ``figure_text`` fence from code (CL-1).
FENCE_INFO = FIGURE_TEXT_INFO


def _marker_lines(lines: list[str], marker: str) -> list[int]:
    return [i for i, line in enumerate(lines) if line.strip() == marker]


def _without_markers(lines: list[str]) -> str:
    keep = [
        line for line in lines if line.strip() not in (DESCRIPTION_MARKER, TRANSCRIPTION_MARKER)
    ]
    return "\n".join(keep).strip()


def parse_figure_output(raw: str) -> FigureText:
    """Split one figure call's raw output into ``{description, transcription, parsed}``.

    PURE. The contract, and every way it refuses:

    * each marker must appear EXACTLY ONCE, alone on its line (leading/trailing whitespace is
      tolerated; an inline mention is not a marker), and ``DESCRIPTION`` must precede
      ``TRANSCRIPTION``;
    * the transcription section must be non-empty after stripping.

    On any refusal ``parsed`` is False, ``transcription`` is ``""`` — so no fence is written and
    canon carries nothing — and ``description`` keeps the WHOLE output with only the marker
    lines removed, so the caption loses no content the model produced.

    A REPEATED transcription marker refuses rather than splitting on the first: a second,
    unlabelled section must never be smuggled into canon on the strength of one marker.
    """
    lines = raw.splitlines()
    desc_at = _marker_lines(lines, DESCRIPTION_MARKER)
    trans_at = _marker_lines(lines, TRANSCRIPTION_MARKER)
    if len(desc_at) != 1 or len(trans_at) != 1 or desc_at[0] > trans_at[0]:
        return FigureText(description=_without_markers(lines), transcription="", parsed=False)
    description = "\n".join(lines[desc_at[0] + 1 : trans_at[0]]).strip()
    transcription = "\n".join(lines[trans_at[0] + 1 :]).strip()
    if not transcription:
        # Delimiters honoured but nothing labelled as printed text: the same refusal. The
        # description half is already clean, so the caption keeps it verbatim.
        return FigureText(description=description, transcription="", parsed=False)
    return FigureText(description=description, transcription=transcription, parsed=True)


def refusal_reason(raw: str) -> str:
    """WHY :func:`parse_figure_output` refused ``raw`` — ``""`` when it did not.

    ``"delimiters"`` (the contract was not met) and ``"empty"`` (the contract WAS met and the
    model labelled nothing as printed text) are different facts about the model and are counted
    separately in the ledger row: the first is a prompt-compliance problem, the second is an
    illegible figure. Derived here rather than carried on :class:`FigureText`, whose three-field
    shape is a pinned interface contract (build plan §1.2).
    """
    lines = raw.splitlines()
    desc_at = _marker_lines(lines, DESCRIPTION_MARKER)
    trans_at = _marker_lines(lines, TRANSCRIPTION_MARKER)
    if len(desc_at) != 1 or len(trans_at) != 1 or desc_at[0] > trans_at[0]:
        return "delimiters"
    if not "\n".join(lines[trans_at[0] + 1 :]).strip():
        return "empty"
    return ""


#: The pinned figure placeholder token line (the same shape ``normalize._FIGURE_TOKEN_RE``
#: scans for; one definition per module by necessity — they are pinned equal by test).
FIGURE_TOKEN_RE = re.compile(r"^\[\[FIGURE ([^\]\n]+)\]\]$", re.MULTILINE)

#: A figure token line immediately followed (one blank line) by its ``figure-text`` fence. The
#: fence run is captured so a widened fence (see :func:`_fence`) round-trips.
FIGURE_BLOCK_RE = re.compile(
    r"^\[\[FIGURE (?P<path>[^\]\n]+)\]\]\n\n"
    r"(?P<fence>`{3,})" + FENCE_INFO + r"\n(?P<body>.*?)\n(?P=fence)$",
    re.MULTILINE | re.DOTALL,
)

#: Marker shapes the pipeline itself mints into page markdown. Model-minted text that carries
#: one is impersonating pipeline structure and never reaches canon (see :func:`safe_for_canon`).
_PIPELINE_MARKER_RE = re.compile(r"^\s*\[\[(?:FIGURE|GRAPHIC-DROPPED|IMAGE:)", re.MULTILINE)


def _fence(body: str) -> str:
    """A backtick run long enough that ``body`` cannot terminate the block early."""
    runs = [len(m.group(0)) for m in re.finditer(r"`+", body)]
    return "`" * max(3, (max(runs) + 1) if runs else 3)


def safe_for_canon(transcription: str) -> str | None:
    """A refusal REASON for text that must not become canonical, or ``None`` when it may.

    Two non-model guards, both cheap and both about the text rather than about the model:

    * ``marker_impersonation`` — the text carries a line that looks like a pipeline marker
      (``[[FIGURE …]]``, ``[[GRAPHIC-DROPPED …]]``, ``[[IMAGE: …]]``). Written into canon it
      would mint a phantom figure token out of model output. ``normalize``'s
      containment check would then log-and-skip it, i.e. the damage would be silent.
    * ``degenerate`` — :func:`km.ingest.normalize.detect_degenerate`, the engine-agnostic
      runaway backstop already applied to OCR text (design §6: the same guards apply to figure
      text as to page text). A degenerate loop in canon is worse than no figure text.
    """
    if _PIPELINE_MARKER_RE.search(transcription):
        return "marker_impersonation"
    from km.ingest.normalize import detect_degenerate

    if detect_degenerate(transcription):
        return "degenerate"
    return None


#: A line that is a BARE, UNIT-LESS number: an optional sign, then digits with optional
#: grouping/decimal separators and nothing else. Because the match is anchored on the whole
#: stripped line, "no letter and no unit token" is a CONSEQUENCE rather than a second test:
#: ``400 Pa``, ``40%``, ``400°``, ``AF-220`` and ``Q1`` all fail it.
_BARE_NUMBER_LINE_RE = re.compile(r"[+\-\u2212]?\d(?:[\d\u00a0\u202f ,.]*\d)?\Z")

#: How many bare-number lines IN A ROW make an axis ladder. Three is the owner's number
#: (session 75 ruling); two consecutive ticks are a coincidence, three are a scale.
SCAFFOLD_MIN_LINES = 3

#: A NUMBER-WITH-UNIT line, structurally: a bare number, optional space, then ONE non-space
#: token. Whether that token IS a unit is decided by :func:`_is_number_with_unit_line` through
#: the pipeline's own SI vocabulary (:mod:`km.claims.si_units`), never by "any letters".
_NUMBER_THEN_TOKEN_RE = re.compile(
    r"(?P<num>[+\-\u2212]?\d(?:[\d\u00a0\u202f ,.]*\d)?)\s*(?P<unit>[^\W\d_][^\s]*|[%°Ω℃℉µ][^\s]*)\Z"
)

#: Tick vocabulary that the SI parser would otherwise read as a unit (``г`` = gram, ``кв`` =
#: a unit alias, ``st`` = semitone) but which on a chart axis is a YEAR, a QUARTER or an
#: ORDINAL suffix — the digit-first tick family the whole-change review (MAJOR-1) showed defeats
#: a letters-only exemption: ``2019 г.``, ``1 кв.``, ``1st``, ``2020 Q1``, ``10k``, ``5x``.
_TICK_SUFFIX_DENY = frozenset(
    {
        "г",
        "гг",
        "год",
        "года",
        "лет",
        "кв",
        "q",
        "st",
        "nd",
        "rd",
        "th",
        "к",
        "тыс",
        "k",
        "a",
        "y",
        "d",
        "h",
        "e",
        "f",
        "квартал",
        "квартала",
        "кварталов",
        "quarter",
        "quarters",
    }
)


def _is_number_with_unit_line(line: str) -> bool:
    """True for ``<number> <unit>`` where ``unit`` resolves, through the SI vocabulary, to a
    NON-EMPTY dimension (``kg``, ``m³/h``, ``°C``, ``кПа``, ``dB``, ``бар``…).

    Owner decision 11 (session 75, option (iii)): one such line anywhere exempts the
    transcription from the scaffolding guard. Dimensionless tokens (``%``, ``k``, ``x``, ``шт``)
    do NOT exempt — a percent axis or a ``10k`` tick is still scaffolding — and the tick
    deny-set above is checked first so a Russian year/quarter axis (``2019 г.``, ``1 кв.``) or an
    English ordinal/quarter (``1st``, ``2020 Q1``) can never pass as a unit line.
    """
    m = _NUMBER_THEN_TOKEN_RE.fullmatch(line)
    if m is None:
        return False
    tok = m.group("unit")
    head = tok.rstrip(".").lower()
    if head in _TICK_SUFFIX_DENY or (head.startswith("q") and head[1:].isdigit()):
        return False
    # Whole-change round 2: a SINGLE alphabetic character is never a unit line — the SI table's
    # one-letter rows (K, A, F, V, t, d, h …) are exactly the digit-glued tick family
    # (``10K``, ``2020A``, ``1h``, ``1Б``). Single SYMBOLS (``°``) stay eligible.
    if len(head) == 1 and head.isalpha():
        return False
    parsed = si_units._parse_unit(tok)
    return bool(parsed is not None and parsed[1])


def is_axis_scaffolding(transcription: str) -> bool:
    """True when this transcription half is chart AXIS SCAFFOLDING and must not reach canon.

    **The chart guard** (owner ruling, session 75, D-IMPL-258 re-put after D1b). Posture (a) —
    figure text canonical by default — stands; this is the one non-model brake on it, and it is
    CODE, so D2 condition 5 ("the airflow chart stays 0/4") has a mechanism rather than a
    prompt sentence (D-IMPL-191: a prompt is never a mechanism).

    **The predicate, precisely.** Over the transcription's non-empty lines (stripped): a
    CONTIGUOUS RUN of at least :data:`SCAFFOLD_MIN_LINES` lines each matching
    :data:`_BARE_NUMBER_LINE_RE` — a bare number carrying no unit token and no letter.
    **Exemption (owner decision 11, session 75, option (iii); SCOPE NARROWED by owner ruling D4,
    session 81, on OI-305).** A line satisfying :func:`_is_number_with_unit_line` — a number
    followed by a token the SI vocabulary resolves to a real dimension, minus the tick deny-set —
    exempts **its own contiguous RUN of number lines**, and nothing else. Runs are maximal
    contiguous blocks of NUMBER lines (bare, or number-with-unit); any other line ends a run, and
    blank lines are dropped before the walk. A run carrying a unit line is a column-wise nameplate
    or table (labels first, the values as a run of bare numbers, a unit-bearing line beside them)
    and is kept; a run carrying none is an axis ladder and fires.

    ⚠ **The session-75 docstring here claimed "a pure axis scaffold never carries units". That
    premise is FALSIFIED** by E-final's §G.11 capture (OI-305, 2026-09-11): case 1,
    `hydro_en_three_gorges_dam.pdf` p5 f01, is a content-free chart scaffold whose y-ticks read
    ``8,000 TWh … 0 TWh``. Corrected BY CITATION, never by deleting the history. What ruling D4
    removes is the reach of the exemption, not the vocabulary: an unrelated scale-bar or overlay
    label (the ISS orbit's ``0.00km/s``, two text lines above the altitude ladder 440/400/360/320)
    no longer rescues a ladder it has nothing to do with. What it cannot remove is the shape the
    nameplate and the capture's cases 3–4 SHARE — labels, then bare values, then a unit line, all
    line-contiguous — so the ``BCC (µA)`` ladders beside ``2cm`` / ``2.5cm`` stay accepted by
    construction. That residual is recorded, not hidden (OI-305).

    Why a RUN rather than the ruling's literal "every non-empty line is a bare number": the
    ruled positive case is D1b's ``c6-dp-chart-p00-f01``, whose transcription is a two-line
    chart title, then the nine y-axis ticks ``400 … 0``, then ``Q1..Q4`` — the literal form does
    not fire on it. Every transcription the literal form catches is a single run, so the run
    form is a strict superset of it and the smallest generalisation that covers the ruled case.
    Contiguity is what keeps a LABELLED table (``Serial`` / ``5120`` / ``Batch`` / ``4780`` …)
    — three bare numbers, no ladder — out of the guard: those numbers have subjects beside
    them, an axis ladder's do not.

    Monotonicity is deliberately NOT required: a ladder read out of order, or a column of
    unit-less data values, is the same hazard — bare quantities entering canonical text with no
    subject and no unit, where extraction can mint claims from them.

    Frozen-log census (D-IMPL-246 (c), report-only, no model call): over the twelve frozen texts
    available — D1b's six transcription halves and D1's six whole captions — it fires **1/12**
    (``c6-dp-chart-p00-f01``'s transcription) and **0/6** on the D1 captions. Two shapes it does
    NOT catch, by the ruling's own wording: a units-bearing fabrication (``Q1 4800 m3/h``) and a
    tick list written on ONE line (``0 1000 2000 3000``).

    PURE. The caller keeps the DESCRIPTION half (the figure falls back to caption-only, exactly
    today's pre-A8 behaviour) and fires ``ingest.figure_text_scaffold_only`` — a DIFFERENT
    ledger class from ``ingest.figure_text_unparsed``, because this is a different cause: the
    model honoured the contract and the transcription is real printed text; what is refused is
    its CANONICALISATION.
    """
    lines = [ln.strip() for ln in transcription.splitlines()]
    lines = [ln for ln in lines if ln]  # blank lines neither break a ladder nor count toward one
    # Owner ruling D4 (session 81, OI-305): the exemption is RUN-LOCAL. One walk carries both
    # halves of the rule — `bare` counts the ladder, `exempt` records whether THIS run carries a
    # unit line. A non-number line ends the run and resets both, which is exactly what makes an
    # overlay label from elsewhere in the transcription unable to reach this ladder.
    bare = 0
    exempt = False
    for line in [*lines, ""]:  # the sentinel closes the last run without duplicating the verdict
        if _is_number_with_unit_line(line):
            exempt = True
            continue
        if _BARE_NUMBER_LINE_RE.fullmatch(line):
            bare += 1
            continue
        if bare >= SCAFFOLD_MIN_LINES and not exempt:
            return True
        bare = 0
        exempt = False
    return False


#: At most this many ALPHANUMERIC characters in the whole transcription makes it page
#: FURNITURE, not content (owner ruling RC, session 81, on OI-337). Two is the owner's number:
#: it covers the folio family E-final found (``iv``, ``4``, ``A1``, ``12``) and stops one
#: character short of the shortest LATIN transcription anyone has seen. ⚠ "Latin" is
#: load-bearing — see :data:`_WORDLIKE_SCRIPT_RE`.
FURNITURE_MAX_ALNUM = 2

#: Non-Latin scripts whose characters carry more than a Latin letter does: Cyrillic (+
#: supplement), Han (+ the compatibility block), Hiragana/Katakana, Hangul (syllables + jamo).
#: Written as ASCII ``\u`` escapes on purpose (the CLAUDE.md rule for the SQL Han literals
#: applies to source literals for the same reason: an NFC/normalisation pass silently rewrites
#: the glyphs). Fold review round 1, F2 — ``zh`` is an ACTIVE language (D-IMPL-236), so a
#: Latin-calibrated character budget would withhold real Chinese labels the first time a zh
#: document is ingested.
#: ⚠ **TWO of these characters are required** (controller ruling G2/G3, fold round 2): a SINGLE
#: non-Latin letter is furniture exactly as a single Latin letter is — otherwise the p-V axis
#: hazard the census found walks straight through one script over (`Р`, `Н`, `А`), and a
#: homoglyph hallucination with it. Recorded cost: the one corpus witness ``Н4`` and a
#: Chinese ``图1`` are furniture again by this narrowing; ``温度`` (two Han) is kept.
_WORDLIKE_SCRIPT_RE = re.compile(
    "[\u0400-\u04ff\u0500-\u052f"  # Cyrillic + supplement
    "\u3040-\u30ff"  # Hiragana + Katakana
    "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"  # Han + CJK compatibility ideographs
    "\u1100-\u11ff\uac00-\ud7af]"  # Hangul jamo + syllables
)

#: The formula exemption, CASE-EXACT and CLOSED (controller ruling G1, fold round 2). The
#: round-1 cut generalised over the whole element table, which kept 14 of the 26
#: ``<capital><digit>`` shapes — ``B1``, ``C3``, ``S1``, ``S2``, ``F1`` are appendix, grid and
#: supplementary-figure labels, i.e. exactly the folio family OI-337 targets, and no LINE SHAPE
#: tells them from ``O2``. So the exemption names the tokens it means and nothing else, and a
#: grid ref is furniture again. (The >= 3-alnum members never reach this predicate — they are
#: already over the budget — and are listed so the set reads as one rule rather than a trimmed
#: one.)
_FORMULA_TOKENS = frozenset({"pH", "O2", "CO2", "H2O", "N2", "H2", "O3", "NH3", "CH4"})

#: ``<number><unit>`` / ``<number> <unit>`` for the FURNITURE guard. ``gap`` is load-bearing
#: (controller ruling G2, fold round 2): the GLUED form is a chart TICK, never a value (``4a``,
#: ``1h``, ``10K``, ``2020A``, ``1\u0411`` — the digit-first family the chart guard's whole-change
#: review MAJOR-1 named, and ``4a`` is a folio), so only the SPACED form may carry a
#: single-letter unit. ``5 V`` is a measured value; ``4a`` is page 4a.
_FURNITURE_VALUE_RE = re.compile(
    r"[+\-\u2212]?\d(?:[\d\u00a0\u202f ,.]*\d)?(?P<gap>\s*)(?P<unit>\S+)\Z"
)


#: Tokens the SI vocabulary reads as a unit and a reader reads as "the model declined":
#: ``N/A`` parses as newtons per ampere. Same shape of fix as ``_TICK_SUFFIX_DENY`` — a closed
#: deny-set checked before the parse. Found by the corpus census (`spaceflight_en_iss.pdf` p29).
_FURNITURE_UNIT_DENY = frozenset({"n/a", "na", "n.a.", "n/a."})


def _carries_unit_token(lines: Sequence[str]) -> bool:
    """True when some line is a measured VALUE (``5 V``, ``42 kV``) or a standalone unit symbol
    (``\u00b0C``, ``k\u03a9``) — read through the SAME vocabulary the chart guard uses.

    Controller ruling G2 (fold round 2): the tick deny-set and the single-letter rule bind here
    too. A token in :data:`_TICK_SUFFIX_DENY` (``2019 \u0433.``, ``1 \u043a\u0432.``, ``1st``, ``10k``) is a tick, and a
    single LETTER glued to a digit (``4a``, ``1h``, ``2020A``) is a tick — both stay furniture.
    The one thing this predicate allows that :func:`_is_number_with_unit_line` does not is the
    SPACED single-letter unit ``5 V``, which is a measured value and the reason the exemption
    exists at all.
    """
    for line in lines:
        m = _FURNITURE_VALUE_RE.fullmatch(line)
        tok = m.group("unit") if m else line
        head = tok.rstrip(".").lower()
        if tok.lower() in _FURNITURE_UNIT_DENY or head in _FURNITURE_UNIT_DENY:
            continue
        # The chart guard's own tick vocabulary, reused rather than re-decided (G2).
        if head in _TICK_SUFFIX_DENY or (head.startswith("q") and head[1:].isdigit()):
            continue
        if m is None and any(ch.isdigit() for ch in tok):
            # A STANDALONE unit symbol never carries a digit (`°C`, `kΩ`, `kg`). A token that
            # does but is not `<number> <unit>` is a designator or a grid ref (`Н4`, `C3`,
            # `S1`), and the SI parser reads those as exponents (coulomb³, newton⁴) — the
            # exact fail-open ruling G1/G2 close.
            continue
        glued = m is not None and not m.group("gap")
        if len(head) == 1 and head.isalpha() and (glued or m is None):
            # A lone letter is an axis label (`V`, `P`); a letter GLUED to a digit is a tick
            # (`4a`, `1h`). Only the spaced form (`5 V`) survives as a value.
            continue
        parsed = si_units._parse_unit(tok)
        if parsed is not None and parsed[1]:
            return True
    return False


def _is_formula_shape(lines: Sequence[str]) -> bool:
    """True for a token in the CLOSED, case-exact :data:`_FORMULA_TOKENS` set (ruling G1).

    Case-exact on purpose: ``pH`` is the measurement, ``Ph``/``PH`` are not, and a case-folded
    match would re-admit part of the folio family the ruling just closed.
    """
    return any(line.strip() in _FORMULA_TOKENS for line in lines)


#: OI-487 (session 108, platform site P2; owner ruling R-108-12) — the ABSENCE-STATEMENT guard.
#: One layer of enclosing brackets the model wraps its "nothing here" sentence in.
_ABSENCE_BRACKETS = {"(": ")", "[": "]", "<": ">", "（": "）", "【": "】", "{": "}"}
#: A whole transcription of at most this many characters (inner text, after unwrapping) can be an
#: absence statement; the longest observed shape is ~100 characters (lane probe p04).
ABSENCE_MAX_CHARS = 200
#: The closed lone-token answers that mean "nothing" (casefolded, a final "." stripped).
_ABSENCE_LONE = frozenset({"none", "n/a", "нет", "无"})
#: Closed per-language cue lists. ABSENCE: a negation / inability word. TEXT: a word about
#: printed text or its legibility. FIGURE: a word naming the figure itself. EN evidenced (~200 of
#: the 204 E-final hits), ZH 1, RU 0 — the RU and ZH arms are report-counted (arm per refusal).
#: Branch review r1, finding 2 (the FP direction): EN "No." followed by a number is a label
#: ("No. 3"), never a negation; the ZH cues are a CLOSED list of multi-character negations (a
#: single 不/未 matched inside 不同 "different" and 未命名 "unnamed"), plus a lone 无.
_ABSENCE_CUE_RE = re.compile(
    r"\b(?:no(?!\.\s*\d)|not|none|without|cannot|can't|unable|illegible|unreadable|nothing)\b"
    r"|нет\b|\bне\b|отсутств|невозможно|неразборчив|нечитаем"
    r"|无法|没有|未能|不可|不作|(?<![\u4e00-\u9fff])无(?![\u4e00-\u9fff])",
    re.IGNORECASE,
)
#: Branch review r1, finding 2: the TEXT cue names printed text or its legibility only — the broader
#: words (visible, characters, label(s), wording) matched ordinary printed captions ("No visible
#: damage to the characters", "labels not shown on diagram") and carry none of the 204 E-final hits.
_ABSENCE_TEXT_CUE_RE = re.compile(
    r"\b(?:text|legible|readable|printed|transcri\w*)\b"
    r"|текст|надпис|символ|разборчив|читаем"
    r"|文字|文本|辨识|辨认|转录|可读",
    re.IGNORECASE,
)
_ABSENCE_FIGURE_CUE_RE = re.compile(
    r"\b(?:figure|image|picture|graphic|diagram)\b|рисун|изображ|图", re.IGNORECASE
)
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_CYRILLIC_RE = re.compile(r"[\u0400-\u04ff]")


def absence_statement_arm(transcription: str) -> str | None:
    """Which ARM recognises ``transcription`` as a statement that the figure has NO legible text.

    Returns ``"lone"`` / ``"zh"`` / ``"ru"`` / ``"en"``, or ``None`` when it is not one.

    **The case.** The figure prompt says "If no text is legible in the figure, leave this section
    empty" (``prompts/ocr/figure-v1.md``). The model often writes a sentence ABOUT the emptiness
    instead — ``(No text is legible in the figure.)`` — and the stage fenced it into canon as the
    figure's printed text: 204 figures in 47 documents on the E-final store (lane Q1 probe p04),
    searchable junk, and a latent ``PARSE_COVERAGE`` bypass (a paraphrase counted as "recovered").

    **What this is and is not.** A closed, non-model, REPORT-COUNTED lexical filter over free model
    text — NOT the fix of the class (the grammar-bound structured answer, Lane X.4, is; by owner
    ruling R-108-12 it becomes mandatory if the build-time residual sample shows any miss). Both
    fail directions matter: a MISS leaves today's behaviour; a FALSE POSITIVE drops genuinely
    printed text from canon, so every clause narrows:

    * the WHOLE transcription, after one layer of emphasis and one enclosing bracket pair is
      removed, is ONE line of at most :data:`ABSENCE_MAX_CHARS` characters;
    * it is a closed lone token (:data:`_ABSENCE_LONE`), or it carries an ABSENCE cue AND a TEXT
      cue AND (it was bracketed OR it carries a FIGURE cue).

    KNOWN FALSE-POSITIVE SURFACE (branch review r1, finding 2; accepted with the word list under
    R-108-12 (a), pinned in ``tests/unit/ingest/test_figure_absence_statement.py``): a one-line printed
    caption with a negation, the word "text" and a bracket or figure word — ``(Text not to scale;
    see figure)``, ``Image without text overlay: printed label reads OK``. EN hits log at INFO, so
    such a hit is visible only in the ledger row (``by_arm``); none occurs in the frozen corpus.

    Measured on the frozen E-final figure artefacts: 204 figures withheld — 17 DISTINCT strings, all
    read, every one an absence statement (3 are the lone answer word ``None``);
    the 516 non-hits read one by one and the build-time 200-sample of the unread residual carry
    no absence statement (eval/reports/session-108/lanes/q1/).
    """
    inner = transcription.strip().strip("*_").strip()
    bracketed = False
    if len(inner) >= 2 and _ABSENCE_BRACKETS.get(inner[0]) == inner[-1]:
        inner, bracketed = inner[1:-1].strip(), True
    if not inner or "\n" in inner or len(inner) > ABSENCE_MAX_CHARS:
        return None
    if inner.casefold().rstrip(".") in _ABSENCE_LONE:
        return "lone"
    if not (_ABSENCE_CUE_RE.search(inner) and _ABSENCE_TEXT_CUE_RE.search(inner)):
        return None
    if not (bracketed or _ABSENCE_FIGURE_CUE_RE.search(inner)):
        return None
    if _HAN_RE.search(inner):
        return "zh"
    if _CYRILLIC_RE.search(inner):
        return "ru"
    return "en"


def is_absence_statement(transcription: str) -> bool:
    """True when :func:`absence_statement_arm` recognises ``transcription``."""
    return absence_statement_arm(transcription) is not None


def is_furniture_only(transcription: str) -> bool:
    """True when this transcription half is nothing but page FURNITURE (OI-337, ruling RC).

    **The case.** E-final's §G.2 census found `crypto_en_aes-fips197.pdf` p5/p9 (both copies):
    the page OCR came back blank (`OCR_NEAR_BLANK`), the VLM transcribed the folio — ``iv`` on
    one page, ``4`` on the other — and canon kept it, so the chunker landed 20-21-byte
    searchable chunks whose entire content is a page number. The chart guard cannot see this
    shape (one token, no ladder of three), and §F's OCR-furniture clause is a different path:
    it reads the OCR text, not the figure's.

    **The predicate.** At most :data:`FURNITURE_MAX_ALNUM` alphanumeric characters in the whole
    transcription (``str.isalnum``), and none of THREE exemptions. Punctuation, rules and
    whitespace are not content and are not counted — ``— 4 —`` is the same folio as ``4``.
    Deliberately NOT length-based: a 20-byte box-drawing rule is as contentless as a 1-byte page
    number, and a 3-character designator (``A12``, ``AHU``) is content.

    **The three exemptions** (fold review round 1, F2 — the character budget is calibrated on
    LATIN folios and would otherwise withhold real content):

    * **TWO OR MORE** characters of a non-Latin script (:data:`_WORDLIKE_SCRIPT_RE`) — ``温度``
      is a complete Chinese figure label, and ``zh`` is an ACTIVE language (D-IMPL-236). A
      SINGLE non-Latin letter is furniture exactly as a single Latin one is (ruling G3), so the
      p-V axis hazard cannot walk through one script over and a homoglyph (`Р` for `P`) cannot
      either;
    * a measured VALUE or a standalone unit symbol (``5 V``, ``°C``, ``kΩ``), read through the
      chart guard's OWN vocabulary — the tick deny-set and the single-letter rule bind
      (ruling G2), so ``4a``, ``1h``, ``2019 г.`` and the p-V diagram's ``V`` / ``P`` axis
      letters stay furniture;
    * a token in the CLOSED, case-exact :data:`_FORMULA_TOKENS` set (``pH``, ``O2``, …). The
      round-1 cut generalised over the element table and thereby kept ``B1`` / ``C3`` / ``S1``
      grid and appendix refs, which are the folio family this rule exists for (ruling G1).

    Each exemption is a closed token set, the shipped SI vocabulary, or a script range with a
    count — a non-model mechanism (D-IMPL-191), never a judgement about meaning. All three
    NARROW what ruling RC wrote ("≤ 2 alphanumerics ⇒ furniture"), so they are a lane amendment
    put to the owner as an acknowledgment, not a settled reading (OI-337).

    PURE, and disposed of exactly like the chart guard: the DESCRIPTION half is kept as the
    caption (pre-A8 behaviour), no ``figure-text`` fence is written, and
    ``ingest.figure_text_furniture_only`` fires — its OWN reason code and its own ledger class,
    because the cause is neither a refusal (the model honoured the contract) nor an axis ladder.

    ⚠ A page whose ONLY figure is withheld here is NOT recovered for the deferred
    ``PARSE_COVERAGE`` re-check (:func:`_recheck_coverage` reads the fence off the artifact), so
    a near-blank page whose folio was the only "text" can quarantine its document at doc scope.
    That is D-IMPL-265's own rule ("a refused picture page cannot escape"), not a new one.
    """
    seen = 0
    for ch in transcription:
        if ch.isalnum():
            seen += 1
            if seen > FURNITURE_MAX_ALNUM:
                return False
    # `""` cannot reach here in production — an empty transcription is `parsed=False` and is
    # refused as `empty` before any guard runs — but it is furniture by this predicate, so a
    # future reorder cannot turn an `empty` refusal into a furniture event silently.
    if len(_WORDLIKE_SCRIPT_RE.findall(transcription)) >= 2:
        return False
    lines = [ln.strip() for ln in transcription.splitlines() if ln.strip()]
    if _carries_unit_token(lines) or _is_formula_shape(lines):
        return False
    return True


def apply_figure_text(markdown: str, texts: dict[str, str]) -> str:
    """Rewrite one page's markdown so each figure token is followed by its ``figure-text`` fence.

    ``texts`` maps figure PATH → the transcription half. A path that is absent (the figure was
    refused, or was not called this run) has any EXISTING block REMOVED — a re-run that refuses
    must not leave the previous run's unlabelled text standing in canon.

    IDEMPOTENT and convergent: the same ``texts`` always produce the same bytes, and a second
    application is a no-op. A page with no figure token is returned unchanged — identity, not a
    copy, so the caller can assert "no rewrite happened" on the pass-through path.
    """
    if not FIGURE_TOKEN_RE.search(markdown):
        return markdown

    # Strip every existing block back to its bare token line first, then re-insert. One pass
    # each, so a block whose body itself contains a token line cannot confuse the scanner.
    def _strip(m: re.Match[str]) -> str:
        return f"[[FIGURE {m.group('path')}]]"

    bare = FIGURE_BLOCK_RE.sub(_strip, markdown)

    def _insert(m: re.Match[str]) -> str:
        path = m.group(1)
        body = texts.get(path)
        if not body:
            return m.group(0)
        fence = _fence(body)
        return f"[[FIGURE {path}]]\n\n{fence}{FENCE_INFO}\n{body}\n{fence}"

    return FIGURE_TOKEN_RE.sub(_insert, bare)


#: 4xx codes that are NOT about the image: the gateway/dispatcher is telling us to come back.
#: 408 (the gateway's own timeout, which ``llm.py``'s read timeout is tuned to lose to), 425 and
#: 429 (saturation) are transport facts and must fail the JOB, not the figure.
_RETRYABLE_4XX = frozenset({408, 425, 429})

#: 4xx codes that mean THE CALL NEVER REACHED A MODEL — a gateway config/auth fact, not a fact
#: about this image (round-2 review M1). 401 = rotated or invalid key (CLAUDE.md: the dev
#: password/key "rotate at onboarding"), 403 = LiteLLM ``key_model_access_denied``, 404 =
#: unknown route / an alias that is not configured upstream. Each of these hits EVERY figure of
#: EVERY document of a drain, so reading one as a per-figure refusal is B1's failure mode on a
#: narrower door. ``ocr.py``'s ``_HYBRID_CONFIG_STATUSES`` already encodes 403/404 for the same
#: endpoint family (review T8-R1). Its constants are LIFTED, not imported: ``ocr`` imports
#: ``normalize``, which imports this module, so importing ``ocr`` here is a cycle. A unit test
#: pins the two sets in lockstep instead.
_GATEWAY_CONFIG_4XX = frozenset({401, 403, 404})

#: HTTP 400 is ambiguous at this gateway: LiteLLM emits it both for "this request/image is
#: unusable" (content-shaped) and for "that model name does not route" (config). Only a
#: model-ROUTING marker in the body makes it the latter — ``ocr.py``'s marker list, copied
#: verbatim (see above on the import cycle) and pinned in lockstep by a test.
_ROUTING_400_MARKERS = (
    "invalid model",
    "model not found",
    "unknown model",
    "key_model_access_denied",
    "llm provider",
)

#: The ``OSError`` subclasses that are facts about THIS DOCUMENT's derived artifacts. Round-2
#: review m1: a bare ``OSError`` also carries EMFILE/ENOSPC/ENOMEM and socket-layer failures,
#: which are worker-resource facts and must fail the job like any other outage.
_ARTIFACT_OS_ERRORS = (FileNotFoundError, IsADirectoryError, PermissionError)


def content_shaped_reason(exc: BaseException) -> str | None:
    """A per-figure refusal reason when ``exc`` is about THIS IMAGE — else ``None`` (⇒ re-raise).

    Round-1 review BLOCKER B1, and the S74 lesson restated: a refusal mechanism whose reason set
    includes "the call never happened" turns a plane outage into silent, permanent data loss.
    ``figure`` is NOT lane-gated (it inherits pre-A8 ``embed``'s posture) and the model plane is
    often down between sessions, so an outage-as-refusal would drain a whole corpus to ``active``
    with no figure text, no caption, no failed job and no fence — traced only by a THROTTLED warn
    row in a class about DELIMITERS. Pre-A8 ``embed`` let the exception propagate through
    ``run_fanout``: the job failed, the orchestrator retried, and ``km.jobs`` carried a visible
    ``failed`` row. That is the semantics restored here.

    Content-shaped, i.e. re-asking the SAME image cannot help and the rest of the document is
    unaffected:

    * ``image_rejected`` — a 4xx ABOUT THE IMAGE, i.e. one the gateway raised after the request
      reached a model (the shape ``llm._post`` raises immediately, e.g. a 400/413/415/422 for
      an over-window figure crop);
    * ``image_unreadable`` — the derived image file itself is missing, a directory, or
      unreadable (``_image_data_uri`` opens it), which is a fact about this document's
      artifacts.

    EVERYTHING else propagates: ``EngineNotServed`` / ``DispatcherUnavailable`` /
    ``DispatchGroupDown`` (admission), every ``httpx.TransportError`` (connect/read timeouts),
    5xx, the gateway CONFIG/AUTH 4xx set (401/403/404 and a routing-marked 400 — round-2 review
    M1: a rotated key or a mis-set alias would otherwise drain a whole corpus to
    ``by_reason.image_rejected``), a worker-resource ``OSError`` (round-2 m1), ``LLMError`` (a
    malformed gateway answer is not this figure's fault) and anything unclassified.
    Deny-by-default: an exception type nobody has thought about fails the job.
    """
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in _GATEWAY_CONFIG_4XX or code in _RETRYABLE_4XX:
            return None
        if code == 499:
            return None  # OI-1340: the dispatcher ended the call because WE cancelled it (a stop, an abort)
        if code == 400 and any(m in exc.response.text.lower() for m in _ROUTING_400_MARKERS):
            return None  # "invalid model" / "model not found": the call never reached a model
        if 400 <= code < 500:
            return "image_rejected"
        return None
    if isinstance(exc, _ARTIFACT_OS_ERRORS) and not isinstance(exc, httpx.HTTPError):
        # httpx's own errors do not derive from OSError; the guard is a belt against a future
        # httpx that changes that, so a connect failure can never be read as an unreadable file.
        return "image_unreadable"
    return None


def _exc_label(exc: BaseException) -> str:
    """What the ledger stores about a caught exception: the CLASS, never ``str(exc)``.

    Round-1 review m7 (T10-DA-1's rule, already applied in ``llm._load_sentinel_reference``): an
    ``httpx`` error string carries the request URL and therefore the gateway host into
    ``km.degradations.detail``.
    """
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTPStatusError({exc.response.status_code})"
    return type(exc).__name__


#: One figure token line WITH its existing ``figure-text`` block when it has one — the exact
#: region :func:`apply_figure_text` rewrites, in ONE match, so an edit list can be computed
#: against the ORIGINAL offsets (see :func:`figure_edits`).
_FIGURE_EDIT_RE = re.compile(
    r"^\[\[FIGURE (?P<path>[^\]\n]+)\]\]"
    r"(?:\n\n(?P<fence>`{3,})" + FENCE_INFO + r"\n(?P<body>.*?)\n(?P=fence)$)?",
    re.MULTILINE | re.DOTALL,
)


def _edits(markdown: str, texts: dict[str, str]) -> list[tuple[int, int, str, str]]:
    """``(start, end, replacement, figure_path)`` for every region that CHANGES. One builder, so
    the edit list and the set of changed paths can never disagree about what a run rewrites."""
    out: list[tuple[int, int, str, str]] = []
    for m in _FIGURE_EDIT_RE.finditer(markdown):
        path = m.group("path")
        body = texts.get(path)
        replacement = f"[[FIGURE {path}]]"
        if body:
            fence = _fence(body)
            replacement = f"{replacement}\n\n{fence}{FENCE_INFO}\n{body}\n{fence}"
        if replacement != m.group(0):
            out.append((m.start(), m.end(), replacement, path))
    return out


def figure_edits(markdown: str, texts: dict[str, str]) -> list[tuple[int, int, str]]:
    """``(start, end, replacement)`` for every region :func:`apply_figure_text` would change.

    Offsets are into ``markdown`` (the ORIGINAL), non-overlapping and in ascending order — which
    is what makes a deterministic offset remap possible (:func:`remap_quoted_spans`). The caller
    verifies the list reconstructs the rewrite byte-for-byte before trusting it.
    """
    return [(start, end, replacement) for start, end, replacement, _ in _edits(markdown, texts)]


def figure_edit_paths(markdown: str, texts: dict[str, str]) -> set[str]:
    """The figure PATHS whose region :func:`apply_figure_text` would actually rewrite.

    Round-4 review m1. The refusal set on an unmappable page is derived from THIS — the page's
    real edit list — never from the answer set: a figure whose region does not change keeps a
    fence that is already canonical and byte-identical, so leaving the page alone costs it
    nothing, and naming it in ``km.degradations`` states something false about the page. It
    subsumes the idempotence skip (a skipped figure's region never changes) and covers the case
    the skip cannot: a FORCED re-ask whose answer is identical to the stored one.
    """
    return {path for _, _, _, path in _edits(markdown, texts)}


def apply_edits(markdown: str, edits: list[tuple[int, int, str]]) -> str:
    """Splice ``edits`` (ascending, non-overlapping) into ``markdown``."""
    out: list[str] = []
    prev = 0
    for start, end, replacement in edits:
        out.append(markdown[prev:start])
        out.append(replacement)
        prev = end
    out.append(markdown[prev:])
    return "".join(out)


def remap_quoted_spans(
    spans: list[tuple[int, int]], edits: list[tuple[int, int, str]]
) -> list[tuple[int, int]] | None:
    """Move ``spans`` across ``edits``, or ``None`` when a span cannot be moved honestly.

    Invariant 1 (round-1 review M3). ``PageText.quoted_spans`` index into ``markdown``;
    ``normalize.map_quoted_spans`` carries them into canon and ``chunk._fully_quoted`` gates
    EXTRACTION on them. Inserting a ``figure-text`` fence shifts every later offset, and
    ``normalize_pagetext``'s provenance guard does NOT see it (it fires only on a TYPOGRAPHY
    change). So the shift is applied here, deterministically: a span entirely before an edit is
    untouched, a span entirely after it moves by the edit's length delta.

    ``None`` — refuse — when a span OVERLAPS a rewritten region: there is no honest offset for a
    quote that includes the token line, and a guessed one is exactly the silent provenance break
    the invariant forbids. The caller then leaves the page's bytes alone and names the refusal.
    """
    out: list[tuple[int, int]] = []
    for start, end in spans:
        delta = 0
        for a, b, replacement in edits:
            if b <= start:
                delta += len(replacement) - (b - a)
            elif a >= end:
                break
            else:
                return None
        out.append((start + delta, end + delta))
    return out


def figure_text_regions(text: str) -> list[tuple[int, int, str]]:
    """``(start, end, figure_path)`` for every ``figure-text`` fence BODY in ``text``.

    The span covers the body alone — not the fence lines, not the token — because it is what
    ``documents.meta.figure_text_spans`` must mark as machine-derived: the region a citation can
    land in. Offsets are into ``text``, so normalize can call it on the canonical text directly.
    """
    return [
        (m.start("body"), m.end("body"), m.group("path")) for m in FIGURE_BLOCK_RE.finditer(text)
    ]


# ======================================================================================
# Plan RUNAWAY R3 — the cut-figure retry lever, the OI-608 analyzer seam, the kind readings
# ======================================================================================

#: km.toml-only keys (``[ocr]`` is not an admin-editable prefix). The retry lever's code default is
#: OFF; its RULED budget is 4096 (R-122-26) — a later edit of the budget is a re-ruling, never a tune.
FIGURE_CUT_RETRY_KEY = "figure_cut_retry"
FIGURE_CUT_RETRY_MAX_TOKENS_KEY = "figure_cut_retry_max_tokens"
FIGURE_CUT_RETRY_MAX_TOKENS_DEFAULT = 4096
#: Owner ruling R-123-3 (option (A); plan OI608WIRE section 9, OI-608 W5): the ANALYZER WITHHOLD lever. km.toml-only, code
#: default OFF, strict bool; ON refuses at the stage start unless THE DOOR passes (:func:`figure_cut_withhold_config`).
FIGURE_CUT_WITHHOLD_KEY = "figure_cut_withhold"

#: What an analyzer is: ``fn(text, kind, finish_reason) -> Mapping`` carrying ``"verdict"`` in
#: {``"approve"``, ``"block"``}. ``text`` is the NORMALIZED RAW output (after
#: ``normalize_ocr_markdown``, BEFORE ``parse_figure_output``); ``kind`` is ``"figure"``.
CutAnalyzer = Callable[[str, str, str | None], Mapping[str, Any]]


class CutAnalyzerRegistry:
    """The OI-608 SEAM (R-122-37): ONE process-global slot the retry gate consults. Plan OI608WIRE
    W2 (R-123-2) fills it AT IMPORT with ``response_analyzer.figure_cut_verdict`` (below); the retry
    lever still refuses ON until that analyzer's triple is VALIDATED (:func:`analyzer_door_refusal`).

    ``register`` is idempotent for the same callable and REFUSES a second, different one (a silent
    replacement would change the retry gate without a trace). ``clear`` empties the slot;
    ``snapshot`` / ``restore`` let a test fixture save the slot, clear it, and put it BACK after the
    test (the root conftest's autouse fixture does exactly that around every test)."""

    def __init__(self) -> None:
        self._fn: CutAnalyzer | None = None

    def register(self, fn: CutAnalyzer) -> CutAnalyzer:
        if self._fn is not None and self._fn is not fn:
            raise ValueError(
                f"a cut analyzer is already registered ({self._fn!r}); clear() it first"
            )
        self._fn = fn
        return fn

    def get(self) -> CutAnalyzer | None:
        return self._fn

    def clear(self) -> None:
        self._fn = None

    def snapshot(self) -> CutAnalyzer | None:
        return self._fn

    def restore(self, snap: CutAnalyzer | None) -> None:
        self._fn = snap


CUT_ANALYZERS = CutAnalyzerRegistry()


def register_cut_analyzer(fn: CutAnalyzer) -> CutAnalyzer:
    """Register THE cut analyzer (OI-608 seam). See :class:`CutAnalyzerRegistry`."""
    return CUT_ANALYZERS.register(fn)


# Plan OI608WIRE W2, 1b(i): the PRODUCTION analyzer is registered at this module's IMPORT — so at
# worker process start, beside the import-time CODE_SHA of figure_analyzer_validated (WHICH BYTES:
# the hash is over the analyzer bytes this process loaded, never re-read at stage start). From here
# on every figure answer with text carries a SHADOW verdict on its record (R-122-45), lever OFF.
register_cut_analyzer(response_analyzer.figure_cut_verdict)


def analyzer_door_refusal(
    fn: CutAnalyzer | None, *, lever: str = FIGURE_CUT_RETRY_KEY, act: str = "gate the retry"
) -> str | None:
    """THE DOOR (plan OI608WIRE 1b(ii); a NON-MODEL enforcement, D-IMPL-191): ``None`` when the
    registered seam fn may gate the 4,096 retry, else the refusal text. ``lever`` / ``act`` name the
    lever being opened in that text: the retry by default, the R-123-3 withhold
    (:func:`figure_cut_withhold_config`, lane W5) — the SAME two clauses for both levers.

    Both must hold: (a) ``fn`` IS ``response_analyzer.figure_cut_verdict`` (a driver that clear()s
    the slot and registers a stub never inherits the production triple's validation) and (b) the
    LOADED triple (``ANALYZER``, ``THRESHOLDS_SHA``, ``CODE_SHA`` of figure_analyzer_validated) equals
    an entry of its CODE-CLOSED ``VALIDATED`` registry. An entry lands by one of TWO routes: the
    certification commit after a pre-registered (d) PASSES (R-123-2), or an OWNER WAIVER recorded in
    the entry's ``waiver`` field — UNCERTIFIED (R-126-7, D-IMPL-336: ra@2's history entry is the
    waived kind; the shipped ra@3 entry is CERTIFIED since R-129-9 by the V608 held-out PASS). The door compares the triple only, so
    a waived entry passes it BY THE REGISTRY'S CONSTRUCTION; the waiver is visible in the entry, the
    km.toml comment and this refusal text, never at runtime as a different verdict. A threshold edit,
    a code edit (a comment included) or a version bump un-validates it. Every value is read as a
    module ATTRIBUTE at call time (a test can monkeypatch the registry and the shas). RESIDUAL
    (branch review NIT-6): an in-process actor that REBINDS ``response_analyzer.figure_cut_verdict``
    passes clause (a) — CODE_SHA hashes the file's bytes, not the loaded callable; the same trust
    boundary as the L-RW driver's pass-through, not closable in-process."""
    triple = (_validated.ANALYZER, _validated.THRESHOLDS_SHA, _validated.CODE_SHA)
    registry = "src/km/ingest/figure_analyzer_validated.py VALIDATED"
    if fn is not response_analyzer.figure_cut_verdict:
        return (
            f"[ocr].{lever} = true but the registered cut analyzer ({fn!r}) is not "
            "the production OI-608 analyzer response_analyzer.figure_cut_verdict: only that fn, at a "
            f"VALIDATED triple, may {act} (R-122-37, R-123-2; {registry}). Set the lever false."
        )
    entry = _validated.VALIDATED.get(_validated.ANALYZER)
    if entry is None or (entry.analyzer, entry.thresholds_sha, entry.code_sha) != triple:
        return (
            f"[ocr].{lever} = true but the loaded OI-608 analyzer triple "
            f"(analyzer={triple[0]}, thresholds_sha={triple[1]}, code_sha={triple[2]}) is not in "
            f"{registry}: a triple enters that registry only by a passing pre-registered held-out (d) "
            "(R-123-2) or by an owner waiver recorded in the entry's waiver field (R-126-7) — refusing "
            f"rather than letting an unvalidated analyzer {act} (a threshold, version or code edit, a "
            "comment included, un-validates the entry). Set the lever false."
        )
    return None


def figure_cut_withhold_config(cfg: Mapping[str, Any]) -> bool:
    """``[ocr].figure_cut_withhold``, validated — or RAISE (owner ruling R-123-3, option (A); plan
    OI608WIRE section 9c; OI-608 W5).

    Read at the STAGE START beside :func:`figure_cut_retry_config`, before the pass-through and before
    any model call. A non-boolean REFUSES (``"true"`` is truthy — the OI-438 lesson). With the lever
    ON the start check ALSO runs THE DOOR (:func:`analyzer_door_refusal`): the registered seam fn must
    be the production analyzer at a VALIDATED triple, else REFUSE naming OI-608 and R-123-3. That
    refusal is what makes the withhold INERT until the (d) passed and the triple is VALIDATED, by a
    NON-MODEL mechanism (D-IMPL-191) and independently of the retry lever. With the lever OFF (or the
    key absent) nothing is read: a dark lever never fails a figure job.

    ITS OWN LEVER (9c): the withhold changes CANON where the retry only adds a call, so each behaviour
    is reversible alone (the admin-notified / undo principle).

    RESIDUAL (Fable branch r1 NIT-4): ``prepare_figures`` re-reads the seam after this check; an
    in-process ``clear()`` in between yields no verdict, so the withhold falls back to KEEPING the cut
    (fail-safe, no refusal) — the door's own trust boundary (:func:`analyzer_door_refusal` RESIDUAL)."""
    on = (cfg.get("ocr", {}) or {}).get(FIGURE_CUT_WITHHOLD_KEY, False)
    if not isinstance(on, bool):
        raise ValueError(
            f"[ocr].{FIGURE_CUT_WITHHOLD_KEY} must be a TOML boolean (true/false), got {on!r}"
        )
    if not on:
        return False
    refusal = analyzer_door_refusal(
        CUT_ANALYZERS.get(),
        lever=FIGURE_CUT_WITHHOLD_KEY,
        act="withhold a cut figure transcription from canon",
    )
    if refusal is not None:
        raise RuntimeError(
            f"{refusal} [the analyzer withhold of owner ruling R-123-3 (OI-608 W5) is inert until THE "
            "DOOR passes: the production OI-608 analyzer registered at a VALIDATED triple]"
        )
    return True


#: The seam's CLOSED verdict vocabulary (R-122-37; plan OI608WIRE 1a / 2c).
SEAM_VERDICTS = frozenset({"approve", "block"})


def _seam_verdict(fn: CutAnalyzer | None, text: str, finish: str | None) -> dict[str, Any] | None:
    """THE CALL-SITE DEFENCE (plan OI608WIRE 2c; F18 + F25): consult the seam fn, NEVER raise, and
    return a JSON-NATIVE mapping whose ``"verdict"`` is in :data:`SEAM_VERDICTS` (``None`` only when
    the seam is empty). The seam accepts any registered callable, so — in this order:

    1. an exception inside ``fn`` -> ``{"verdict": "block", "error": <exception class name>}``;
    2. a result that is not a Mapping -> ``{"verdict": "block", "error": "not_a_mapping"}``;
    3. the mapping's JSON round trip (``sort_keys``, ``allow_nan=False``) fails ->
       ``{"verdict": "block", "error": "mapping_not_json_native"}`` — else the ROUND-TRIPPED copy is
       what is stored, so the record equals its read-back (the converge check stays quiet) and
       ``write_pagetext`` can never fail on it after the model call was paid for;
    4. a verdict outside the closed set -> ``{"verdict": "block", "error": "verdict_out_of_set"}``.

    An error is carried by the presence of the ``"error"`` KEY, never by a third verdict value, and
    fails CLOSED to today's single-call behaviour (a block grants no retry). No message text, no
    traceback (deterministic records). A defence-produced block carries no ``analyzer`` stamp: the
    fn that failed is not the stamped analyzer. The rule is the identity on a native mapping."""
    if fn is None:
        return None
    try:
        result = fn(text, "figure", finish)
    except Exception as exc:  # noqa: BLE001 -- a validator fault is never a page fault (R-122-21)
        return {"verdict": "block", "error": type(exc).__name__}
    # Steps 2-4 sit under ONE catch-all (branch review MINOR-1): a hostile Mapping can raise any
    # class from __iter__ / keys() / __getitem__ inside dict(), and an unhashable verdict value
    # would raise at a bare set-membership test — neither may escape the defence.
    try:
        if not isinstance(result, Mapping):
            return {"verdict": "block", "error": "not_a_mapping"}
        m = json.loads(json.dumps(dict(result), sort_keys=True, allow_nan=False))
        verdict = m.get("verdict")
        if not (isinstance(verdict, str) and verdict in SEAM_VERDICTS):
            return {"verdict": "block", "error": "verdict_out_of_set"}
        return m
    except Exception:  # noqa: BLE001 -- TypeError / ValueError from the round trip included
        return {"verdict": "block", "error": "mapping_not_json_native"}


def _log_verdict(
    path: str, which: str, finish: str | None, verdict: Mapping[str, Any] | None
) -> None:
    """Plan OI608WIRE 1d: INFO per CUT decision (path, verdict, reasons); WARNING whenever the
    mapping carries the ``"error"`` key (a validator fault — never a page fault)."""
    if verdict is None:
        return
    if "error" in verdict:
        log.warning(
            "figure %s %s answer: cut analyzer error %s -> block (no retry)",
            path,
            which,
            verdict.get("error"),
        )
    elif finish == "length":
        log.info(
            "figure %s %s answer cut: analyzer %s %s",
            path,
            which,
            verdict.get("verdict"),
            verdict.get("reasons"),
        )


def figure_cut_retry_config(cfg: Mapping[str, Any]) -> tuple[bool, int]:
    """``([ocr].figure_cut_retry, [ocr].figure_cut_retry_max_tokens)``, validated — or RAISE.

    Read at the STAGE START, before any model call (the ``ocr_document`` lever precedent): a
    non-boolean lever REFUSES (``"true"`` is truthy — the OI-438 lesson); with the lever ON a budget
    that is not an int above ``figure_max_tokens`` REFUSES; the lever ON with an EMPTY analyzer seam
    REFUSES naming OI-608 — never a fallback to "retry every cut", the corpus-wide flip R-122-30
    withdrew and R-122-37 replaced; and (plan OI608WIRE W2) the lever ON REFUSES at THE DOOR unless
    the registered fn is the production analyzer at a VALIDATED triple (:func:`analyzer_door_refusal`;
    validated = a passing (d), R-123-2, OR an owner waiver recorded in the entry, R-126-7 — the shipped
    ra@3 entry is the CERTIFIED kind since R-129-9).
    Those refusals are the NON-MODEL enforcement of the retry gate (D-IMPL-191).

    F22 (plan OI608WIRE 2g): with the lever OFF the budget relation is NOT a refusal — a present
    budget that fails it logs one WARNING naming the key and the cap, and the code default is
    returned as the (unused) budget, never ``int()`` of an unvalidated value. A dark lever must not
    fail every figure job (e.g. a future re-ruling of the cap to >= the shipped retry budget)."""
    ocr = cfg.get("ocr", {}) or {}
    on = ocr.get(FIGURE_CUT_RETRY_KEY, False)
    if not isinstance(on, bool):
        raise ValueError(
            f"[ocr].{FIGURE_CUT_RETRY_KEY} must be a TOML boolean (true/false), got {on!r}"
        )
    raw_budget = ocr.get(FIGURE_CUT_RETRY_MAX_TOKENS_KEY, FIGURE_CUT_RETRY_MAX_TOKENS_DEFAULT)
    if not on:
        if FIGURE_CUT_RETRY_MAX_TOKENS_KEY in ocr:
            cap = _figure_max_tokens(dict(cfg))
            if isinstance(raw_budget, bool) or not isinstance(raw_budget, int) or raw_budget <= cap:
                log.warning(
                    "[ocr].%s = %r is not an integer above the figure cap [ocr].figure_max_tokens "
                    "= %d; ignored while [ocr].%s is false (it would REFUSE with the lever on)",
                    FIGURE_CUT_RETRY_MAX_TOKENS_KEY,
                    raw_budget,
                    cap,
                    FIGURE_CUT_RETRY_KEY,
                )
                return False, FIGURE_CUT_RETRY_MAX_TOKENS_DEFAULT
        return False, int(raw_budget)
    cap = _figure_max_tokens(dict(cfg))
    if isinstance(raw_budget, bool) or not isinstance(raw_budget, int) or raw_budget <= cap:
        raise ValueError(
            f"[ocr].{FIGURE_CUT_RETRY_MAX_TOKENS_KEY} must be an integer above the figure cap "
            f"[ocr].figure_max_tokens = {cap}, got {raw_budget!r}"
        )
    if CUT_ANALYZERS.get() is None:
        raise RuntimeError(
            f"[ocr].{FIGURE_CUT_RETRY_KEY} = true but NO cut analyzer is registered: the retry is "
            "gated per response by the OI-608 analyzer's APPROVE (R-122-37), and OI-608's wiring "
            "sub-plan (R-123-2; or an owner waiver, R-126-7) has not registered one — refusing rather than retrying "
            "every cut (R-122-30). Set the lever false."
        )
    refusal = analyzer_door_refusal(CUT_ANALYZERS.get())
    if refusal is not None:
        raise RuntimeError(refusal)
    return on, int(raw_budget)


#: fig-kind-v0 (plan RUNAWAY R3, OI-609 step 1): a CLOSED keyword lexicon (en / ru / zh / es) over
#: the DESCRIPTION half. Report-only — a diagnostic (D-IMPL-278 decision 1) whose rule id is stamped
#: on every record, so a later rule can re-classify the next run offline. Patterns are matched
#: case-insensitively; each class scores the number of its DISTINCT patterns found; the highest
#: score wins, ties go to the earlier class in this order, no hit is ``other``.
FIG_KIND_RULE = "fig-kind-v0"
FIG_KIND_LEXICON: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("table", (r"\btables?\b", r"\bspreadsheet", r"таблиц", "表格", r"\btablas?\b")),
    (
        "chart-graph",
        (
            r"\bcharts?\b",
            r"\bgraphs?\b",
            r"\bplots?\b",
            r"\bhistogram",
            r"\baxis\b",
            r"график",
            r"диаграмм",
            "图表",
            "曲线",
            "柱状图",
            "折线图",
            "饼图",
            r"\bgr[aá]fic[oa]s?\b",
            r"diagrama de barras",
        ),
    ),
    (
        "diagram-schematic",
        (
            r"\bdiagrams?\b",
            r"\bschematic",
            r"\bflow ?charts?\b",
            r"\bcircuit",
            r"\bdrawing",
            r"схем",
            r"чертё?е?ж",
            "流程图",
            "示意图",
            "原理图",
            "结构图",
            r"\bdiagramas?\b",
            r"\besquemas?\b",
        ),
    ),
    ("map", (r"\bmaps?\b", r"\bкарт[аеуы]\b", "地图", r"\bmapas?\b")),
    (
        "formula",
        (
            r"\bformulae?\b",
            r"\bformulas\b",
            r"\bequations?\b",
            r"формул",
            r"уравнен",
            "公式",
            "方程",
            r"\bf[oó]rmulas?\b",
            r"\becuaci[oó]n",
        ),
    ),
    (
        "photo",
        (
            r"\bphoto",
            r"\bpictures?\b",
            r"фотограф",
            r"\bснимок",
            "照片",
            "图片",
            r"\bfotograf[ií]a",
            r"\bfotos?\b",
        ),
    ),
    (
        "text-page",
        (
            r"\btext page",
            r"\bpage of text",
            r"\bdocument page",
            r"\bparagraphs?\b",
            r"\bтекст",
            "文本",
            "文字",
            r"\btexto",
        ),
    ),
)
_FIG_KIND_COMPILED = tuple(
    (cls, tuple(re.compile(p, re.IGNORECASE) for p in pats)) for cls, pats in FIG_KIND_LEXICON
)


def figure_kind_desc(description: str) -> dict[str, Any]:
    """``{"rule": "fig-kind-v0", "cls": <class>}`` for one description half (pure, deterministic)."""
    best, best_score = "other", 0
    for cls, pats in _FIG_KIND_COMPILED:
        score = sum(1 for p in pats if p.search(description or ""))
        if score > best_score:
            best, best_score = cls, score
    return {"rule": FIG_KIND_RULE, "cls": best}


#: fig-struct-v0 (plan RUNAWAY R3, OI-609 "table row/column structure"): a transcription line is a
#: TABLE ROW when it splits into >= 3 non-blank cells on a pipe, a tab, or a run of >= 2 spaces
#: (i.e. >= 2 column separators between tokens); a GFM delimiter row (only ``|:-+`` and spaces) is
#: not a row. ``cols_mode`` = the most frequent cell count over the rows (ties -> the smaller).
FIG_STRUCT_RULE = "fig-struct-v0"
_CELL_SPLIT_RE = re.compile(r"\||\t| {2,}")
_GFM_DELIMITER_ROW_RE = re.compile(r"^[\s|:+\-]+$")


def figure_kind_struct(transcription: str) -> dict[str, Any]:
    """``{"rule": "fig-struct-v0", "table_rows": n, "cols_mode": k | None}`` (pure, deterministic)."""
    widths: list[int] = []
    for line in (transcription or "").splitlines():
        if not line.strip() or _GFM_DELIMITER_ROW_RE.match(line):
            continue
        cells = [c for c in _CELL_SPLIT_RE.split(line) if c.strip()]
        if len(cells) >= 3:
            widths.append(len(cells))
    mode = None
    if widths:
        counts = Counter(widths)
        mode = min(counts, key=lambda w: (-counts[w], w))
    return {"rule": FIG_STRUCT_RULE, "table_rows": len(widths), "cols_mode": mode}


@dataclass
class _Answer:
    """One asked figure's outcome from the per-figure unit: the KEPT halves (``ft``; ``None`` on a
    content-shaped refusal), the refusal reason of the kept raw output (or the content reason), the
    error label, the kept answer's ``finish_reason`` and budget, and the record so far."""

    path: str
    ft: FigureText | None
    reason: str
    error: str
    finish_reason: str | None
    budget: int
    record: FigureCall
    calls: int = 1
    retried: bool = False


# ======================================================================================
# The stage
# ======================================================================================


@dataclass
class FigurePrep:
    """prepare() → commit() carrier. Counts, not text: the text is already on disk."""

    sha256: str
    #: Figures found across the document's PageText artifacts.
    figures: int = 0
    #: PUS-T2.3: the figure pass of a PERSONAL document was deferred (retrieval phase; the VLM is not served):
    #: no artifact was read for rewrite, no model call was made, and commit only sets the document's
    #: ``doc_flags.figure_deferred`` and passes it on to ``normalize`` (:func:`personal_figure_deferral`).
    deferred: bool = False
    #: Model calls actually made this run. ZERO on the pass-through path — asserted.
    calls: int = 0
    #: Figures whose transcription half was accepted into canon.
    accepted: int = 0
    #: ``[{"path": …, "reason": …}]`` — the §6.1 refusals, uncapped (a document cannot carry
    #: more of these than it carries figures, which ``[figures].max_figures_per_doc`` already
    #: bounds). The reason vocabulary is CLOSED and every member is a fact about the model's
    #: ANSWER or about this document's own artifacts: ``delimiters``, ``empty``, ``truncated``
    #: (plan RUNAWAY R3: the answer hit the figure cap before any transcription — a ``length`` cut
    #: whose parse refused),
    #: ``marker_impersonation``, ``degenerate``, ``image_rejected``, ``image_unreadable``,
    #: ``quoted_span_unmappable``, ``empty_paraphrase`` (OI-487: an absence STATEMENT where the
    #: prompt asked for an empty section; its entry also carries ``arm``). "The call never happened" is deliberately NOT in it — a
    #: transport/admission failure raises and fails the job (:func:`content_shaped_reason`).
    refused: list[dict[str, str]] = field(default_factory=list)
    #: ``[{"path": …}]`` — figures the CHART GUARD stopped: the model honoured the contract and
    #: the transcription is real printed text, but that text is axis SCAFFOLDING (a ladder of
    #: bare unit-less numbers), so no fence is written and the figure falls back to caption-only
    #: (owner ruling, session 75). Counted and reported SEPARATELY from ``refused``: a different
    #: cause, a different ledger class (``ingest.figure_text_scaffold_only``).
    #: ``stale_fence_kept`` is added when an unmappable page was left alone and the figure's
    #: PREVIOUS fence therefore stands in canon: the guard fired, the withholding did not.
    scaffold_only: list[dict[str, str | bool]] = field(default_factory=list)
    #: ``[{"path": …}]`` — figures the FURNITURE guard stopped (owner ruling RC, session 81,
    #: OI-337): the transcription half is real printed text carrying at most
    #: :data:`FURNITURE_MAX_ALNUM` alphanumerics — a folio, a page number — so no fence is
    #: written and the figure falls back to caption-only. A THIRD list beside ``refused`` and
    #: ``scaffold_only`` for the same reason those two are separate: a different cause, a
    #: different ledger class (``ingest.figure_text_furniture_only``). ``stale_fence_kept``
    #: carries the same meaning it does on ``scaffold_only``.
    furniture_only: list[dict[str, str | bool]] = field(default_factory=list)
    #: ``[{"path": …}]`` — figures the R-123-3 ANALYZER WITHHOLD stopped (owner ruling, option (A);
    #: plan OI608WIRE section 9; lever ``[ocr].figure_cut_withhold``): the FIRST answer was CUT at
    #: the cap, passed every guard above, and the VALIDATED OI-608 analyzer BLOCKED it (no ``error``
    #: key), so no fence is written and the figure falls back to caption-only. A FOURTH withheld list
    #: for the same reason as its siblings — a different cause, a different ledger class
    #: (``ingest.figure_text_analyzer_withheld``). ``stale_fence_kept`` carries the same meaning it
    #: does on ``scaffold_only``.
    analyzer_withheld: list[dict[str, str | bool]] = field(default_factory=list)
    #: OI-576 P6 / Opus review MINOR-3: the document's meta ALREADY carried figure counters (read in prepare), so a
    #: re-run with nothing to report must still reach the writer to RETRACT them.
    had_counters: bool = False
    #: Figures whose accepted text was ALREADY on the artifact and were not re-asked
    #: (design §4.2 idempotence: "already present ⇒ skipped; a forced re-run replaces").
    skipped: int = 0
    #: PageText artifacts actually re-written. ZERO on the pass-through path — asserted.
    rewritten: int = 0
    #: S75 seam 2 (OI-307): True when ``parse``/``ocr`` DEFERRED a ``PARSE_COVERAGE``
    #: decision to this stage — the flag is cleared in commit whichever way the re-check lands.
    coverage_deferred: bool = False
    #: The re-taken decision: the doc-scope ``PARSE_COVERAGE`` outcome ``gate_a`` still
    #: reports over the pages AS REWRITTEN, or ``None`` when the transcriptions carried the
    #: document over the bar. Only ever non-``None`` when ``coverage_deferred`` is True.
    coverage_outcome: GateOutcome | None = None
    #: Plan pcov (``[gates_ingest.region]`` ON): the ``COVERAGE_HELD`` page holds the re-take decided
    #: (never non-empty together with ``coverage_outcome``), and the region-rule reading for the
    #: ``documents.meta.coverage_region`` carrier (None when the rule did not run). Always empty/None
    #: with the lever OFF.
    coverage_held: list[GateOutcome] = field(default_factory=list)
    coverage_region: dict | None = None
    #: OI-497 / FC-2: ``[{"path", "target", "step", "named"}]`` — the target language each
    #: ASKED figure's prompt was rendered for, when the loaded template carries
    #: :data:`FIGURE_TARGET_SLOT` (v2). EMPTY under v1 (no target is computed at all). Carried
    #: for the demonstration harness and logged at INFO; deliberately NOT persisted.
    prompt_targets: list[dict[str, Any]] = field(default_factory=list)
    #: Plan RUNAWAY R3 (R-122-26 instrumentation). Figures asked THIS pass whose CUT answer
    #: (``finish_reason == "length"``) was kept in canon, marked ``cut_at`` on their record — on a
    #: page the stage actually wrote (a page left alone by ``quoted_span_unmappable`` kept nothing).
    cut_kept: int = 0
    #: Plan RUNAWAY R3. Figures that took the ONE retry at ``[ocr].figure_cut_retry_max_tokens``.
    cut_retry: int = 0
    #: Plan RUNAWAY R3 (Rev 4 MAJOR-1). Figures asked THIS pass on a page the stage did NOT write
    #: (``quoted_span_unmappable``: the page keeps its bytes by contract), so their ``figure_calls``
    #: record could not be written. The census's count of the records it is missing.
    calls_unrecorded: int = 0
    #: Plan OI608WIRE W2 (1d; R-122-45 instrumentation, report-only, NOT a degradation class). Over
    #: the figures ANSWERED this pass (every first answer with a seam verdict): ``analyzer_cut_blocked``
    #: — the first answer was CUT at the cap (``finish_reason == "length"``) AND its verdict is
    #: ``block`` (the retries NOT granted, error-blocks included; counted whatever the lever, so with
    #: the lever OFF it is the shadow count); ``analyzer_stop_blocked`` — the first answer was NOT cut
    #: AND its verdict is ``block`` (the stop-answer census; report-only); ``analyzer_error`` — verdict
    #: mappings carrying the ``"error"`` KEY (first AND retry answers; read off the key, never the
    #: verdict value).
    analyzer_cut_blocked: int = 0
    analyzer_stop_blocked: int = 0
    analyzer_error: int = 0
    #: Session 143 lane s143-d3rec: the d3 recorder rows of this document (km.decide.hooks.PendingRecords), or
    #: None — always None with every recorder lever off, and in this build the figure_gate lever is REFUSED at
    #: config load (review Q4), so it is always None. Written by run_job, never by commit.
    decide_records: Any = None


_DOC_SQL = sqltext("SELECT sha256, meta FROM km.documents WHERE doc_id = :d")


#: Default for ``[ocr].figure_prompt_path``. Loaded HERE rather than through
#: ``ocr.load_ocr_prompt`` so the figure prompt's key lives with the stage that owns it — and so
#: this lane does not reach into a third region of ``ocr.py`` (build plan §1's cross-lane table
#: gives ``ocr.py`` to three lanes at once).
DEFAULT_FIGURE_PROMPT_PATH = "prompts/ocr/figure-v1.md"


def load_figure_prompt(cfg: dict) -> str:
    """Read ``[ocr].figure_prompt_path``, repo-root-relative. Fail-loud when absent — the
    prompt carries the delimiter contract the parser enforces (D-IMPL-15's rule, §6.1's
    mechanism)."""
    rel = str((cfg.get("ocr", {}) or {}).get("figure_prompt_path", DEFAULT_FIGURE_PROMPT_PATH))
    path = Path(rel)
    if not path.is_absolute():
        path = REPO_ROOT / path
    return path.read_text(encoding="utf-8").strip()


#: OI-497 / FC-2 (R-110-18, conditional on the W9-0 item 5 demonstration): the v2 figure prompt
#: NAMES the description's target language instead of asking for "the figure's language", which
#: the model ignores in practice (FC plan rev 4: 509 of 514 Cyrillic-transcribed figures in ru
#: documents got English descriptions). The slot sits inside ONE phrase of the DESCRIPTION line
#: only; the marker lines and the transcription instruction are v1's, byte for byte, so the
#: parser's delimiter contract and every canon guard (all of which read the transcription half)
#: are untouched. A template without the slot (v1) renders unchanged and computes no target.
FIGURE_TARGET_SLOT = "{target_language}"
_TARGET_PHRASE = "written in " + FIGURE_TARGET_SLOT
#: The v1 wording, rendered when no target is named — so v2 with no target IS v1 (pinned).
_V1_TARGET_PHRASE = "in the figure's language"

#: Controller call D4: the name map is ``KNOWN`` ONLY (pinned equal to the registry by test). A
#: code outside it — a table-fragment misfire such as ``eu`` on an English page, or a language
#: the registry does not carry — renders the v1 wording rather than a wrong-language caption.
#: Widening the map is a later, measured act.
FIGURE_TARGET_NAMES: dict[str, str] = {
    "en": "English",
    "ru": "Russian",
    "zh": "Chinese",
    "fa": "Persian",
    "de": "German",
    "es": "Spanish",
}


def render_figure_prompt(template: str, target: str | None) -> str:
    """The prompt for one figure: ``template`` with its target slot filled.

    No slot (v1) -> ``template`` unchanged. With the slot, it must sit exactly once, inside the
    phrase ``written in {target_language}`` — anything else REFUSES (``ValueError``: the job
    fails and is visible), because a half-substituted template would reach the model. A target
    named by :data:`FIGURE_TARGET_NAMES` fills the phrase; any other (or ``None``) renders the
    v1 wording. ``str.replace``, never ``str.format``: the prompt may carry other braces.
    """
    if FIGURE_TARGET_SLOT not in template:
        return template
    if template.count(FIGURE_TARGET_SLOT) != 1 or template.count(_TARGET_PHRASE) != 1:
        raise ValueError(
            f"figure prompt template must carry {FIGURE_TARGET_SLOT!r} exactly once, inside "
            f"{_TARGET_PHRASE!r}"
        )
    name = FIGURE_TARGET_NAMES.get(target) if target in KNOWN else None
    return template.replace(_TARGET_PHRASE, f"written in {name}" if name else _V1_TARGET_PHRASE)


class FigureTargetResolver:
    """Arm F (controller call D4): the target language of a figure = the language of its PAGE.

    1. the plurality of the page's non-``und`` paragraph labels (the retired ``foreign`` is
       excluded too) — :func:`km.ingest.langdetect.detect_paragraphs_full` with the stage's own
       parameters (:func:`km.ingest.langdetect.stage_params`), so every STRUCTURAL paragraph
       (fenced code, figure-token-only, graphic-dropped-only,
       image-marker-only, code furniture) is ``und`` without a model call, and only PROSE
       paragraphs count — a ``figure-text`` fence is content-labelled since CL-2 but never votes:
       NO token is stripped and NO new ``[[FIGURE`` scanner exists (the four-scanner pin is
       untouched);
    2. if the page has none, the same plurality over ALL the document's pages (already in
       memory);
    3. otherwise no target (the v1 wording).
    The target is PICKED first and NAMED after (:func:`render_figure_prompt`): an unmapped
    step-1 code does not fall through to step 2 (probe P10's order). Ties: by CODE, P10's
    reviewed rule — NOT ``langdetect._rank``'s registry order, which was built and measured
    against P10 in session 111 (probe P20): it moved one Japanese-document figure from a
    ``ja``/``zh`` tie's ``ja`` (unmapped -> the v1 wording) to ``zh`` ("written in Chinese"),
    i.e. toward a wrong NAMED language. An ``en``/``ru`` tie reads ``en`` under both rules.

    This loads the lid.176 singleton into the figure worker (+~149 MiB RSS per worker, FC plan
    P09) — which is why it runs ONLY when the loaded template carries the slot, and why the
    arm-F headroom runline precedes the W9-4 submit. Labelling is lazy and cached per page.
    Call it on ONE thread (the stage resolves every prompt before its fan-out).
    """

    def __init__(self, pagetexts: Sequence[PageText], cfg: Mapping[str, Any] | None) -> None:
        self._pages = {pt.page: pt.markdown for pt in pagetexts}
        self._params = _langdetect.stage_params(dict(cfg) if cfg is not None else None)
        self._votes: dict[int, Counter[str]] = {}
        self._doc: Counter[str] | None = None

    def _page_votes(self, page: int) -> Counter[str]:
        if page not in self._votes:
            p = self._params
            self._votes[page] = Counter(
                lab.label
                for lab in _langdetect.detect_paragraphs_full(
                    self._pages.get(page, ""),
                    min_confidence=p.min_confidence,
                    foreign_min_chars=p.foreign_min_chars,
                    active=p.active,
                    foreign_script_share=p.foreign_script_share,
                )
                # CL-2 rule (c): a figure-text fence is now labelled by its CONTENT but never
                # votes — a transcription must not steer the NEXT figure's target language.
                if lab.label not in ("und", "foreign") and lab.kind == _langdetect.KIND_PROSE
            )
        return self._votes[page]

    @staticmethod
    def _pick(votes: Counter[str]) -> str | None:
        if not votes:
            return None
        return sorted(votes.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]

    def target(self, page: int) -> tuple[str | None, int]:
        """``(code, step)`` — step 1 page, 2 document, 3 none (``code`` is then ``None``)."""
        code = self._pick(self._page_votes(page))
        if code is not None:
            return code, 1
        if self._doc is None:
            self._doc = Counter()
            for pg in self._pages:
                self._doc.update(self._page_votes(pg))
        code = self._pick(self._doc)
        return (code, 2) if code is not None else (None, 3)


def _figure_max_tokens(cfg: dict) -> int:
    ocr = cfg.get("ocr", {}) or {}
    return int(ocr.get("figure_max_tokens", ocr.get("caption_max_tokens", 512)))


def _is_page_number(value: object) -> bool:
    """A 1-based page number as the deferring stage wrote it: an ``int``, never a ``bool``.

    ``isinstance(True, int)`` is True in Python, so without the ``bool`` exclusion a
    ``low_pages`` of ``[true]`` would exempt page 1. The SAME predicate decides what is kept
    and what the m1b WARN names as dropped (N1, fold-verify round 2) — deriving "dropped" any
    other way (a set-length difference, an ``in`` test against the kept list) miscounts
    duplicates and ``True``/``1.0``, which compare EQUAL to a kept page number.
    """
    return isinstance(value, int) and not isinstance(value, bool)


def _deferred_coverage(meta: dict, sha256: str) -> dict | None:
    """The deferred-coverage record on ``documents.meta``, or ``None``.

    A dict is required, not merely the key's presence: the recorded ``detail`` (its
    ``low_pages``) is what bounds the exemption in :func:`_recheck_coverage`. A malformed or
    legacy value degrades fail-safe — the decision is still re-taken, with no page exempt,
    which is exactly the reading the deferring stage took.

    That promise is enforced at EVERY nesting level the readers dereference (S76 lane-B review,
    m1a). Three shapes reach a `.get()` or an iteration: the record itself, its ``detail``
    slot, and ``detail["low_pages"]``. The first two are normalised HERE — a non-dict record
    and a non-dict ``detail`` both become ``{}`` — and the third is shape-filtered in
    :func:`_recheck_coverage`. Before this normalisation a record such as
    ``{"code": …, "detail": "zz"}`` raised ``AttributeError`` out of :func:`prepare_figures`,
    which is the exact failure the fail-safe exists to prevent: the figure job then fails on
    every retry, the flag survives, and the document sits ``processing`` with its coverage
    verdict never taken at all.

    Every degradation is LOGGED (m1b): a fail-safe that silently ignored its own input is the
    class of silent degradation the owner's session-46 ruling says must be discoverable.
    """
    value = meta.get(DEFERRED_QUARANTINE_META_KEY)
    if value is None:
        return None
    if not isinstance(value, dict):
        log.warning(
            "deferred coverage record for %s is not a dict (%r) — re-taking the coverage "
            "decision with NO page exempt (OI-307 fail-safe)",
            sha256,
            value,
        )
        return {}
    detail = value.get("detail")
    if isinstance(detail, dict):
        return value
    if detail is not None:
        log.warning(
            "deferred coverage record for %s carries a non-dict `detail` (%r) — re-taking "
            "the coverage decision with NO page exempt (OI-307 fail-safe)",
            sha256,
            detail,
        )
    return {**value, "detail": {}}


def _recheck_inputs(
    pagetexts: list[PageText], deferred_detail: dict, sha256: str
) -> tuple[list[dict], int, list[int], set[int]]:
    """``(pages, remaining, unrecovered, low_pages)`` for a coverage re-take — the page dicts with
    ``coverage_exempt`` set off the ARTIFACT, the count of judged pages left, the LOW pages whose
    figure recovery was attempted and did not land, and the filtered deferred ``low_pages``. Shared by
    :func:`_recheck_coverage` (today) and :func:`_recheck_coverage_family` (plan pcov, lever ON), so the
    two re-takes judge the IDENTICAL page set. See :func:`_recheck_coverage` for every rule here."""
    # Shape-filtered, never coerced (review round 3, m1). Only `parse`/`ocr` write this
    # record today and `gate_a` emits a plain list of 1-based ints, so nothing well-formed is
    # lost here — but the docstring of `_deferred_coverage` promises a malformed or legacy
    # value degrades FAIL-SAFE, and a bare `int(p)` does the opposite: a dict-shaped, a
    # string-shaped or a scalar `low_pages` raised `ValueError`/`TypeError` straight out of
    # `prepare_figures`, so the figure job failed on every retry, the flag survived and the
    # document sat `processing` with its coverage decision never taken at all. Filtering makes
    # the bad reading exempt NOTHING — the deferring stage's own verdict, re-taken over every
    # page — and drops one bad element without voiding its well-formed siblings. `bool` is
    # excluded on purpose: `isinstance(True, int)` is True, and a page number is never a flag.
    raw_low = deferred_detail.get("low_pages")
    container = list(raw_low) if isinstance(raw_low, list | tuple | set | frozenset) else None
    low_pages = {p for p in (container or ()) if _is_page_number(p)}
    # m1b (S76 lane-B review): say so. Nothing else records that the reading was unusable —
    # the `deferred_detail` on the quarantine audit row is only written if the document is
    # STILL quarantined, so a record whose garbage was silently ignored on a document that
    # then PASSES leaves no trace at all. One WARN per re-check, naming the document and the
    # shape that was dropped.
    #
    # N1 (fold-verify round 2): the counter reports the elements ACTUALLY dropped, never
    # `len(container) - len(low_pages)`. `low_pages` is a SET, so that difference counts
    # DUPLICATES as drops and the message would assert "those pages are NOT exempt" about a
    # page that IS exempt (`[1, 1]` reads exactly as `[1]`). Misstating which pages were
    # exempted is the one thing a discoverability WARN must never do, so a duplicate is
    # silent and only a genuinely unusable element is named.
    if raw_low is not None and container is None:
        log.warning(
            "deferred coverage record for %s carries a malformed `low_pages` (%r) — "
            "exempting NOTHING and re-taking the decision over every page (OI-307 fail-safe)",
            sha256,
            raw_low,
        )
    elif container is not None and (dropped := [p for p in container if not _is_page_number(p)]):
        log.warning(
            "deferred coverage record for %s carries %d unusable `low_pages` element(s) "
            "(%r) — those pages are NOT exempt (OI-307 fail-safe)",
            sha256,
            len(dropped),
            dropped,
        )
    pages: list[dict] = []
    remaining = 0
    unrecovered: list[int] = []
    for pt in pagetexts:
        page = pt.model_dump(mode="json")
        # The exemption is read off the ARTIFACT, never off the model's answer or this run's
        # counters: a page is exempt exactly when SOME `figure-text` fence stands in its markdown
        # AND the deferring stage read that page as low. So a page whose figures ALL refused, a
        # chart-guard withholding, a `quoted_span_unmappable` page left alone and a re-run that
        # stripped its fences all leave the page in both counts — but a page with a fence AND a
        # refused sibling figure is exempt (review round 2, m1: page-level, by decision).
        # OI-487 (site P2): a fence whose BODY is an absence statement (written by a pre-fix run
        # and kept by the idempotence skip) recovers nothing.
        recovered = any(
            not is_absence_statement(pt.markdown[start:end])
            for start, end, _path in figure_text_regions(pt.markdown)
        )
        page["coverage_exempt"] = recovered and pt.page in low_pages
        if pt.page in low_pages and pt.figures and not recovered:
            unrecovered.append(pt.page)
        if pt.page >= 1 and not page["coverage_exempt"]:
            remaining += 1
        pages.append(page)
    return pages, remaining, unrecovered, low_pages


def _recheck_coverage(
    pagetexts: list[PageText], cfg_toml: dict, deferred_detail: dict, sha256: str
) -> GateOutcome | None:
    """Re-take the deferred ``PARSE_COVERAGE`` decision over the pages AS THEY NOW STAND.

    S75 seam 2 (OI-307). The SAME ``gate_a``, the same ``[gates_ingest]`` config, the same
    page set the deferring stage judged (this stage reads the identical artifacts). Two things
    have changed, and only for a page the deferring stage read as LOW that now carries an
    ACCEPTED transcription: its text is in the markdown, and it is ``coverage_exempt`` — out of
    the coverage rule's numerator and denominator, exactly as an OCR-routed page is at ``parse``
    (P-10).

    ``deferred_detail`` is the reading ``parse``/``ocr`` recorded, and its ``low_pages`` is what
    bounds the exemption (review round 1, M1): a page that was ALREADY over the bar and happens
    to carry a figure must not leave the denominator, because that alone raises the low fraction
    and makes this re-check stricter than the decision that was deferred.

    The exemption is the DECISION this fix asks the owner to ratify, and it is what makes the
    live case work: `c4-nameplate-deck-en.pptx` is a title + a photograph (146 chars) beside a
    title + prose slide (147 chars), so counting the transcription's characters would still
    read 1/2 low = 50 % and quarantine the deck. A page whose content is a PICTURE cannot be
    judged by chars-per-page at all; the figure route is what answers "was this page's content
    recovered?", and it answers NO — the page stays in both counts and the document quarantines
    with the detail it has today — whenever NO transcription on that page landed.

    Recovery is judged PER PAGE, not per figure (review round 2, m1): ONE ``figure-text`` fence
    exempts the page, so a page carrying two exported figures of which one transcribed and one
    was REFUSED is exempt, and the refused sibling is never counted by the ``n <= 1`` guard. That
    is deliberate — the stricter "every exported figure on this page has a fence" reading would
    quarantine a page of decorative logos beside one transcribed chart, i.e. the picture-only
    deck this change exists to admit — and the refused figure keeps its own record in the
    per-figure ``ingest.figure_text_unparsed`` ledger, which is where a partial recovery is
    alertable.

    **The ``n <= 1`` guard** (review round 1, M3). Exempting pages shrinks the paginated set,
    and at one page ``gate_a`` stops applying the fraction rule at all (a single page is judged
    content-or-nothing, and a bare ``[[FIGURE …]]`` token IS content). Without this clause a
    two-slide picture deck whose second slide's transcription was REFUSED would come back with
    no decision at all — the gate would neither pass nor fail it, and an unrecovered picture
    page would go live. So when the exemption leaves at most one page AND some LOW page whose
    figure WAS exported still carries no fence, the deferred reading stands and the document
    quarantines.

    That clause is deliberately narrower than the review's sketch ("any deferred low page still
    lacking a fence"): the live deck's page 2 is a legitimately short prose slide that carries
    no figure at all, so the literal form would quarantine `c4-nameplate-deck-en.pptx` — the
    document this whole fix exists to admit. Only a page whose recovery was ATTEMPTED and did
    not land counts as unrecovered (`tests/unit/ingest/test_coverage_deferral.py`).

    The outcome carries the deferred reading in ``detail["deferred_detail"]`` (review round 1,
    m2): once pages are exempt the re-check's ``low_pages``/``page_count`` legitimately differ
    from the deferring stage's, and an operator reading the ``quarantine`` audit row must be
    able to see both numbers side by side.

    Residual, stated rather than hidden: a document whose low pages are ALL figure-recovered,
    and which has two or more pages left, receives no chars-per-page decision. Its protections
    are the per-figure refusal path, the OCR region rows (``OCR_NO_TEXT``/``OCR_NEAR_BLANK``,
    which S75 decision 10 keeps as the alertable record), and ``gate_b``'s chunk-count check
    downstream. Likewise a FORCED re-run that strips a stale fence takes no decision: the flag
    was cleared on the first hop, so the re-check does not run at all on the forced run.
    """
    pages, remaining, unrecovered, low_pages = _recheck_inputs(pagetexts, deferred_detail, sha256)
    outcome = doc_scope_coverage(gate_a(pages, cfg_toml.get("gates_ingest", {})))
    if outcome is None and unrecovered and remaining <= 1:
        outcome = GateOutcome(
            passed=False,
            code=COVERAGE_CODE,
            detail={
                "reason": "unrecovered_figure_page",
                "low_pages": sorted(low_pages),
                "unrecovered_pages": sorted(unrecovered),
                "page_count": remaining,
            },
        )
    if outcome is None:
        return None
    return replace(outcome, detail={**outcome.detail, "deferred_detail": deferred_detail})


def _recheck_coverage_family(
    pagetexts: list[PageText],
    cfg_toml: dict,
    deferred_detail: dict,
    sha256: str,
    lever: RegionLever,
) -> tuple[GateOutcome | None, list[GateOutcome], dict | None]:
    """Plan pcov (R-122-10 / R-125-1, lever ON): the deferred coverage decision re-taken through THE
    seam (:func:`km.ingest.gates.coverage_family`) over the same exempted page set
    :func:`_recheck_coverage` judges. Returns ``(doc-scope verdict or None, COVERAGE_HELD outcomes,
    region-rule reading or None)`` — a verdict and holds never both.

    The ``unrecovered_figure_page`` rule is today's, unchanged: it fires only when the coverage
    trigger did NOT (``n <= 1`` left and an attempted recovery that did not land). A verdict carries the
    deferred reading in ``detail["deferred_detail"]`` exactly as today."""
    pages, remaining, unrecovered, low_pages = _recheck_inputs(pagetexts, deferred_detail, sha256)
    decision = gates.coverage_family(pages, cfg_toml, lever=lever)
    outcome = decision.doc_outcome
    if decision.trigger is None and unrecovered and remaining <= 1:
        outcome = GateOutcome(
            passed=False,
            code=COVERAGE_CODE,
            detail={
                "reason": "unrecovered_figure_page",
                "low_pages": sorted(low_pages),
                "unrecovered_pages": sorted(unrecovered),
                "page_count": remaining,
            },
        )
    if outcome is not None:
        verdict = replace(outcome, detail={**outcome.detail, "deferred_detail": deferred_detail})
        return verdict, [], decision.detail
    return None, list(decision.held), decision.detail


def _retake(
    prep: FigurePrep,
    pagetexts: list[PageText],
    ctx: StageContext,
    deferred: dict,
    sha: str,
    lever: RegionLever,
) -> None:
    """Fill ``prep``'s coverage fields from the deferred record: today's re-take with the lever OFF,
    the seam's family re-take with it ON."""
    detail = deferred.get("detail") or {}
    if not lever.enabled:
        prep.coverage_outcome = _recheck_coverage(pagetexts, ctx.config.toml, detail, sha)
        return
    prep.coverage_outcome, prep.coverage_held, prep.coverage_region = _recheck_coverage_family(
        pagetexts, ctx.config.toml, detail, sha, lever
    )


def _note_figure_records(derived_dir: Any, figs: list, calls_by_path: dict) -> None:
    """The figure recorder's hook body: ``(path, size, mtime_ns, decision)`` per asked figure (the crop file is the
    state, re-derived at drain). A file that cannot be stat'ed is skipped. Guarded WHOLE (code review m7)."""
    try:
        asked: list[tuple[str, int, int, str | None]] = []
        for fig in figs:
            try:
                st = (Path(derived_dir) / fig.path).stat()
            except OSError:
                continue
            rec = calls_by_path.get(fig.path)
            asked.append(
                (fig.path, int(st.st_size), int(st.st_mtime_ns), getattr(rec, "decision", None))
            )
        _decide_hooks.note_figures(asked)
    except Exception as exc:  # noqa: BLE001 — a recorder never fails the figure stage
        log.warning("decide recorder: figure rows not built (swallowed): %s", type(exc).__name__)


def prepare_figures(
    sha256: str,
    ctx: StageContext,
    *,
    force: bool = False,
    deferred_coverage: dict | None = None,
    publish: Publish = nullcontext,
) -> FigurePrep:
    """All model I/O + artifact rewriting for one document. No DB writes.

    The pass-through (design §4.2): a document whose PageText artifacts carry no ``Figure``
    returns immediately — no ``read``-and-rewrite, **no ``write_pagetext`` call and no model
    call**. Every document hops through this stage, so that is the difference between a free
    hop and a corpus-wide bottleneck at pool 2, and it is asserted by
    ``test_figureless_document_passes_through_figure_stage``.

    IDEMPOTENCE, design §4.2 exactly (round-1 review m2): a figure whose ACCEPTED halves are
    already on the artifact is **skipped, not re-asked** — a crash-resume or an orchestrator
    retry must not double the km-ocr calls, and at temperature 0.1 a second ask can mint
    DIFFERENT canon than the first. ``force=True`` (job payload ``{"force": true}``) re-asks and
    REPLACES. A REFUSED figure is not a stored answer and is always re-asked.
    """
    # Plan RUNAWAY R3: the cut-retry lever is read (and validated) at the STAGE START, before the
    # pass-through and before any model call — a misconfigured lever fails every document loudly.
    retry_on, retry_budget = figure_cut_retry_config(ctx.config.toml)
    # Owner ruling R-123-3 (plan OI608WIRE 9c): the analyzer-withhold lever, read (and, when ON, its
    # door checked) at the stage start like the retry lever above — a refused lever fails loudly.
    withhold_on = figure_cut_withhold_config(ctx.config.toml)
    # Plan pcov: the region-hold lever, validated at the stage start like the cut-retry lever above.
    region = region_lever(ctx.config.toml)
    pagetexts = read_pagetexts(ctx.derived_dir, sha256)
    total = sum(len(pt.figures) for pt in pagetexts)
    prep = FigurePrep(sha256=sha256, figures=total, coverage_deferred=deferred_coverage is not None)
    if not total:
        # The pass-through, unchanged: no rewrite, no `write_pagetext`, no model call. The
        # re-check below still runs when a decision was DEFERRED to this stage — a flagged
        # document whose figures have since vanished from its artifacts must still have that
        # decision taken, and a `gate_a` call over pages already in memory is neither a model
        # call nor a write. An unflagged document reads no gate at all (S75 seam 2).
        if deferred_coverage is not None:
            _retake(prep, pagetexts, ctx, deferred_coverage, sha256, region)
        return prep

    cfg = ctx.config.toml
    max_tokens = _figure_max_tokens(cfg)
    rt = (cfg.get("ocr", {}) or {}).get("llm_read_timeout_s")
    llm_kwargs: dict = {"read_timeout_s": float(rt)} if rt is not None else {}
    # OI-1336: the page stage's loop rule, on the same engine. ``_ask`` turns its stop into the cut it replaces.
    if rule := (cfg.get("ocr", {}) or {}).get("repetition_detection"):
        llm_kwargs["repetition_detection"] = rule

    parsed_by_path: dict[str, FigureText] = {}
    #: Plan RUNAWAY R3 (Rev 7 NIT-3): the per-figure records, in their OWN per-path map — filled on
    #: EVERY branch of the disposition loop (ft-None included) and seeded here with the stored record
    #: of every skipped figure, so a converged page compares equal and keeps its bytes.
    calls_by_path: dict[str, FigureCall] = {}
    jobs: list[tuple[PageText, Figure]] = []
    for pt in pagetexts:
        for fig in pt.figures:
            stored = pt.figure_text.get(fig.path)
            if stored is not None and stored.parsed and not force:
                parsed_by_path[fig.path] = stored
                if pt.figure_calls and fig.path in pt.figure_calls:
                    calls_by_path[fig.path] = pt.figure_calls[fig.path]
                prep.skipped += 1
                continue
            jobs.append((pt, fig))
    # No prompt read and no client touched when there is nothing left to ask.
    prompt = load_figure_prompt(cfg) if jobs else ""
    # OI-497 / FC-2: a template carrying the target slot (v2) is rendered PER FIGURE for its
    # page's language — resolved HERE, on the calling thread, before the fan-out (the lid.176
    # singleton is never hit from worker threads). v1 carries no slot: no target is computed,
    # no paragraph is labelled, no model is loaded, and every figure gets `prompt` unchanged.
    prompt_by_path: dict[str, str] = {}
    if FIGURE_TARGET_SLOT in prompt:
        render_figure_prompt(prompt, None)  # a malformed template refuses before any call
        resolver = FigureTargetResolver(pagetexts, cfg)
        for pt, fig in jobs:
            code, step = resolver.target(pt.page)
            named = code in FIGURE_TARGET_NAMES and code in KNOWN
            prompt_by_path[fig.path] = render_figure_prompt(prompt, code)
            prep.prompt_targets.append(
                {"path": fig.path, "target": code, "step": step, "named": named}
            )
            log.info(
                "figure %s prompt target %s (step %d, %s)",
                fig.path,
                code,
                step,
                "named" if named else "v1 wording",
            )

    analyzer = CUT_ANALYZERS.get()

    def _ask(image: Path, fig_prompt: str, budget: int) -> tuple[str, str | None, bool]:
        """One figure call -> (normalized raw output, finish_reason, a loop the engine stopped). Raises like
        ``ocr_page``. A stopped loop IS a cut answer and reads ``length`` (the gateway says ``stop``): read as a normal
        end it would skip the analyzer withhold (R-123-3) and put the loop into canon. So the rule above is never sent
        without this line."""
        result = ctx.llm.ocr_page(image, prompt=fig_prompt, max_tokens=budget, **llm_kwargs)
        looped = result.stop_reason == "repetition_detected" or result.finish_reason == "repetition"
        finish = "length" if looped else result.finish_reason
        return normalize_ocr_markdown(result.markdown or ""), finish, looped

    def _halves(raw: str) -> FigureText:
        ft = parse_figure_output(raw)
        # Normalize BOTH halves here, before anything is stored or inserted. The rewrite goes
        # through `write_pagetext`, the OI-70 typography choke point, so an un-normalized fence
        # body would come back normalized on the next read: the stage would then re-insert the
        # raw form and REWRITE ON EVERY RUN forever — and on an EML page (`quoted_spans`
        # non-empty) `normalize_pagetext`'s provenance guard would RAISE instead of converging.
        # `normalize_typography` is idempotent, so this costs nothing on clean text.
        # The same choke point folds CR (OI-634 / R-131-8, `pagetext.fold_cr`, after typography),
        # so BOTH halves are folded here too (A3 MINOR-1): a half holding a CR would be stored
        # unfolded in `figure_text` but folded in the fence, and the page would churn the same way.
        # `parse_figure_output` splits on lines today, which drops CR as a side effect — this fold
        # does not rely on that. `fold_cr` is idempotent and commutes with typography.
        return ft.model_copy(
            update={
                "description": fold_cr(normalize_typography(ft.description)),
                "transcription": fold_cr(normalize_typography(ft.transcription)),
            }
        )

    def _layout(pt: PageText, fig: Figure) -> tuple[str | None, str]:
        # A figure IS a dots crop exactly when a DotsPicture row's outcome is its id (the crop route
        # cuts only Picture elements); every other figure is the native exporter's.
        for row in pt.hybrid_dots_pictures or []:
            if row.outcome == fig.id:
                return "Picture", "dots_crop"
        return None, "native_export"

    def _capture(
        fig: Figure,
        budget: int,
        finish: str | None,
        screen: str | None,
        verdict: Mapping[str, Any] | None,
        raw: str,
        ft: FigureText,
        retry: bool,
        looped: bool,
    ) -> None:
        """Plan RUNAWAY R4: the capture lever (absent = off) writes a CUT figure answer AT THE CUT,
        with the decision known and BEFORE any retry call. The page key is the figure's file stem."""
        decision = "retry" if retry else ("refuse" if (not ft.parsed or screen) else "keep")
        cut_capture.capture_cut_body(
            cfg,
            sha256=sha256,
            page=Path(fig.path).stem,
            call="figure",
            route="figure",
            finish_reason=finish,
            budget=budget,
            screen=screen,
            decision=decision,
            body=raw,
            analyzer=verdict,
            reason="repetition_detected" if looped else "length",
        )

    def _one(unit: tuple[PageText, Figure]) -> _Answer:
        """One figure: the first call at the cap, then — ONLY with the lever on — the ONE retry
        (plan RUNAWAY R3, R-122-26/30/37). Every branch returns a record."""
        pt, fig = unit
        image = Path(ctx.derived_dir) / fig.path
        fig_prompt = prompt_by_path.get(fig.path, prompt)
        label, label_why = _layout(pt, fig)
        record = FigureCall(
            first=FigureCallPass(budget=max_tokens),
            layout_label=label,
            layout_label_why=label_why,
        )
        try:
            raw, finish, looped = _ask(image, fig_prompt, max_tokens)
        except Exception as exc:
            # Round-1 BLOCKER B1: ONLY a failure about this image is a refusal; a transport,
            # admission or timeout failure PROPAGATES (through run_fanout, which lets the first
            # in-order exception out) so the job fails, retries, and is VISIBLE in `km.jobs` —
            # pre-A8 `embed`'s semantics, which an ungated stage calling km-ocr needs.
            reason = content_shaped_reason(exc)
            if reason is None:
                raise
            return _Answer(fig.path, None, reason, _exc_label(exc), None, max_tokens, record)
        ft = _halves(raw)
        reason = refusal_reason(raw)
        screen = safe_for_canon(ft.transcription) if ft.parsed else None
        record.first = FigureCallPass(budget=max_tokens, finish_reason=finish, chars=len(raw))
        record.screen = screen
        # The OI-608 seam (plan OI608WIRE W2, F23): consulted on EVERY first answer while it is
        # filled — stop and length alike — so a SHADOW verdict rides every record (R-122-45; the
        # stop-answer census). Only a LENGTH answer's verdict can gate (the gate below still
        # requires finish == "length"); a stop answer's is report-only by construction. The input is
        # `raw`, the SAME string the capture below hashes (body_sha256 IS the analyzer-input sha).
        # Cost: measured 3-11 ms p50 per call on synthetic prose / table / loop bodies at the cap
        # (~2,000-4,600 tokens; r4 review probe r4v_analyzer_timing; the branch review's worse-case
        # synthetic read 17 / 43 ms at 2,048 / 4,600 words) — negligible beside the figure call, and
        # it runs inside run_fanout's threads.
        record.analyzer = _seam_verdict(analyzer, raw, finish)
        _log_verdict(fig.path, "first", finish, record.analyzer)
        approved = record.analyzer is not None and record.analyzer.get("verdict") == "approve"
        # THE GATE (R-122-37 + R-122-30): a cut first call, the analyzer's APPROVE, and a first
        # answer the existing check did NOT flag (a flagged body is never re-escalated, R-122-6).
        gate = retry_on and finish == "length" and approved and screen is None
        if finish == "length":
            _capture(fig, max_tokens, finish, screen, record.analyzer, raw, ft, gate, looped)
        if not gate:
            return _Answer(fig.path, ft, reason, "", finish, max_tokens, record)
        first_passed = ft.parsed  # (1) parsed and (2) screen is None (checked above)
        try:
            raw2, finish2, looped2 = _ask(image, fig_prompt, retry_budget)
        except Exception as exc:
            reason2 = content_shaped_reason(exc)
            if reason2 is None:
                raise  # transport / admission / timeout: the job fails, exactly as a first call
            record.retry = FigureCallRetry(
                budget=retry_budget,
                outcome=f"refused:{reason2}, first kept" if first_passed else f"refused:{reason2}",
            )
            if first_passed:
                return _Answer(fig.path, ft, reason, "", finish, max_tokens, record, 2, True)
            return _Answer(
                fig.path, None, reason2, _exc_label(exc), None, retry_budget, record, 2, True
            )
        ft2 = _halves(raw2)
        if looped2:  # OI-1336: a retry the engine stopped as a loop never replaces the first answer
            ft2 = ft2.model_copy(update={"transcription": "", "parsed": False})
        reason2 = refusal_reason(raw2)
        screen2 = safe_for_canon(ft2.transcription) if ft2.parsed else None
        # The retry answer's OWN verdict (plan OI608WIRE W2): REPORT-ONLY — it never changes the
        # R-122-26 keep-4096 disposition below; recorded on the retry record and its capture.
        verdict2 = _seam_verdict(analyzer, raw2, finish2)
        _log_verdict(fig.path, "retry", finish2, verdict2)
        if finish2 == "length":
            _capture(fig, retry_budget, finish2, screen2, verdict2, raw2, ft2, False, looped2)
        refused2 = ("truncated" if finish2 == "length" else reason2) if not ft2.parsed else screen2
        if refused2 and first_passed:
            # A passing answer is never lost to a worse retry: the FIRST is kept (cut_at 2048).
            record.retry = FigureCallRetry(
                budget=retry_budget,
                finish_reason=finish2,
                chars=len(raw2),
                screen=screen2,
                outcome=f"refused:{refused2}, first kept",
                analyzer=verdict2,
            )
            return _Answer(fig.path, ft, reason, "", finish, max_tokens, record, 2, True)
        record.retry = FigureCallRetry(
            budget=retry_budget,
            finish_reason=finish2,
            chars=len(raw2),
            screen=screen2,
            outcome=f"refused:{refused2}" if refused2 else str(finish2),
            analyzer=verdict2,
        )
        # The retry's answer REPLACES the first and goes through the same disposition (1)-(3).
        return _Answer(fig.path, ft2, reason2, "", finish2, retry_budget, record, 2, True)

    for ans in run_fanout(jobs, _one, k=CAPTION_FANOUT_K, on_tick=ctx.heartbeat):
        path, ft, reason, error, rec = ans.path, ans.ft, ans.reason, ans.error, ans.record
        prep.calls += ans.calls
        if ans.retried:
            prep.cut_retry += 1
        calls_by_path[path] = rec
        if rec.analyzer is not None:
            if rec.analyzer.get("verdict") == "block":
                if rec.first.finish_reason == "length":
                    prep.analyzer_cut_blocked += 1
                else:
                    prep.analyzer_stop_blocked += 1
            if "error" in rec.analyzer:
                prep.analyzer_error += 1
        if (
            rec.retry is not None
            and rec.retry.analyzer is not None
            and "error" in rec.retry.analyzer
        ):
            prep.analyzer_error += 1
        if ft is None:
            # `reason` is content-shaped by construction (everything else raised above).
            prep.refused.append({"path": path, "reason": reason, "detail": error})
            log.warning("figure %s refused (%s): %s", path, reason, error)
            rec.decision = f"refused:{reason}"
            continue
        rec.kind_desc = figure_kind_desc(ft.description)
        rec.kind_struct = figure_kind_struct(ft.transcription)
        cut = ans.finish_reason == "length"
        if not ft.parsed:
            # §6.1: delimiters absent / out of order / empty transcription ⇒ NO fence. The
            # whole output stays a caption, which is exactly the pre-A8 behaviour. Plan RUNAWAY R3
            # step (1): on a CUT answer the refusal is ``truncated`` — the cap fell before any
            # transcription — never a prompt-compliance fact.
            reason = "truncated" if cut else reason
            prep.refused.append({"path": path, "reason": reason})
            parsed_by_path[path] = ft
            rec.decision = f"refused:{reason}"
            continue
        unsafe = safe_for_canon(ft.transcription)
        if unsafe:
            # Step (2) for a cut answer: refused exactly as today, never retried, never kept.
            prep.refused.append({"path": path, "reason": unsafe})
            # Keep the description as caption; drop the transcription from canon entirely.
            parsed_by_path[path] = ft.model_copy(update={"transcription": "", "parsed": False})
            rec.decision = f"refused:{unsafe}"
            continue
        arm = absence_statement_arm(ft.transcription)
        if arm is not None:
            # THE ABSENCE-STATEMENT GUARD (OI-487, owner ruling R-108-12). Ordered after the
            # delimiter parse and the canon guards (an undelimited statement is a `delimiters`
            # refusal about prompt compliance) and before the furniture guard. The model meant
            # "empty" and wrote a sentence: the same disposal as `empty` (caption only, no fence),
            # its own reason code, and the ARM recorded so a first RU/ZH hit is visible.
            prep.refused.append({"path": path, "reason": "empty_paraphrase", "arm": arm})
            parsed_by_path[path] = ft.model_copy(update={"transcription": "", "parsed": False})
            level = logging.WARNING if arm in ("ru", "zh") else logging.INFO
            log.log(level, "figure %s withheld (empty_paraphrase, arm %s)", path, arm)
            rec.decision = "refused:empty_paraphrase"
            continue
        if is_furniture_only(ft.transcription):
            # THE FURNITURE GUARD (owner ruling RC, session 81, OI-337). Ordered with the chart
            # guard, after the delimiter parse and the canon guards, for the same reasons: an
            # undelimited `iv` is a `delimiters` refusal about prompt compliance before it is
            # ever a fact about the figure's CONTENT. Checked BEFORE the ladder rule only
            # because the two are disjoint by construction (three bare-number LINES cannot fit
            # in two alphanumerics) and this one is the cheaper predicate.
            prep.furniture_only.append({"path": path})
            parsed_by_path[path] = ft.model_copy(update={"transcription": "", "parsed": False})
            rec.decision = "furniture_only"
            continue
        if is_axis_scaffolding(ft.transcription):
            # THE CHART GUARD (owner ruling, session 75). Ordered AFTER the delimiter parse and
            # after the canon guards on purpose: an undelimited ladder is a `delimiters`
            # refusal (a fact about prompt compliance), and an impersonating or degenerate one
            # is that, before it is ever a fact about the figure's CONTENT. Same disposal as a
            # refusal — description kept as caption, transcription dropped — but a separate
            # counter and a separate ledger class, because the cause is different.
            prep.scaffold_only.append({"path": path})
            parsed_by_path[path] = ft.model_copy(update={"transcription": "", "parsed": False})
            rec.decision = "scaffold_only"
            continue
        if (
            withhold_on
            and cut
            and ans.budget == max_tokens
            and rec.analyzer is not None
            and rec.analyzer.get("verdict") == "block"
            and "error" not in rec.analyzer
        ):
            # THE ANALYZER WITHHOLD (owner ruling R-123-3, option (A); plan OI608WIRE section 9a). Ordered
            # AFTER every existing guard (each keeps its own class and wins, so no existing count moves)
            # and BEFORE the accept. ALL of: the lever ON (its door passed at the stage start); the kept
            # answer is the FIRST call at the cap (`ans.budget == max_tokens` — never the 4,096 retry's
            # answer, R-122-26, R-123-3's own clause); it was CUT ("answers that ended normally are
            # unchanged"); it parsed (an unparsed cut is `refused:truncated` above, nothing to
            # withhold); and the first answer's analyzer mapping is a BLOCK without the "error" key
            # (9b: a validator fault is never a figure fault — an error-block stays kept and counted in
            # `analyzer_error`). A blocked first answer is never retried (the gate needs APPROVE), so
            # `rec.retry` is None here by construction. The siblings' disposal: the description stays
            # the caption, no fence; `cut_at` stays None and `final_chars` 0 (nothing was kept).
            prep.analyzer_withheld.append({"path": path})
            parsed_by_path[path] = ft.model_copy(update={"transcription": "", "parsed": False})
            rec.decision = "analyzer_withheld"
            log.info(
                "figure %s withheld (analyzer_withheld: first answer cut at %d, analyzer %s %s)",
                path,
                ans.budget,
                rec.analyzer.get("analyzer"),
                rec.analyzer.get("reasons"),
            )
            continue
        parsed_by_path[path] = ft
        prep.accepted += 1
        rec.decision = "accepted"
        rec.final_chars = len(ft.transcription)
        if cut:
            # Step (3): a cut answer that passed every guard is KEPT and MARKED (R-122-26 "keep and
            # use"; plan section 0 extends that to a 2,048 cut). The mark lives on the record and the
            # document counters ONLY — never in the fence (four pinned scanners, citation bytes).
            rec.cut_at = ans.budget

    if _decide_hooks.collecting_now():
        # Session 143 lane s143-d3rec (R-143-11): RECORD a reference to every asked figure beside production's
        # decision; d3 decides nothing. A ContextVar read when no recorder is active (every lever off).
        _note_figure_records(ctx.derived_dir, [fig for _pt, fig in jobs], calls_by_path)
    fence_text = {path: ft.transcription for path, ft in parsed_by_path.items() if ft.parsed}
    asked_paths = {fig.path for _pt, fig in jobs}
    unwritten_paths: set[str] = set()
    for pt in pagetexts:
        if not pt.figures:
            continue
        new_md = apply_figure_text(pt.markdown, fence_text)
        page_texts = {
            fig.path: parsed_by_path[fig.path] for fig in pt.figures if fig.path in parsed_by_path
        }
        # Plan RUNAWAY R3 (WRITE SEMANTICS): figure_calls rides EXACTLY with figure_text — built
        # in the same shape, compared in the same converge check, written only below.
        page_calls = {
            fig.path: calls_by_path[fig.path] for fig in pt.figures if fig.path in calls_by_path
        } or None
        if new_md == pt.markdown and page_texts == pt.figure_text and page_calls == pt.figure_calls:
            continue  # already converged (crash-resume / retry): no write, no churn
        update: dict = {"markdown": new_md, "figure_text": page_texts, "figure_calls": page_calls}
        if pt.quoted_spans and new_md != pt.markdown:
            # Invariant 1 (round-1 M3): the fence INSERTION shifts every later `quoted_spans`
            # offset and `normalize_pagetext`'s guard does not see it (it fires on typography
            # only). Remap deterministically from the edit list — and only after proving the
            # edit list reconstructs this exact rewrite; otherwise refuse the page's figures by
            # name and leave its bytes alone. Never a guessed offset.
            edits = figure_edits(pt.markdown, fence_text)
            if apply_edits(pt.markdown, edits) != new_md:
                # Round-2 review m2: an edit list that does not reconstruct the rewrite is a
                # CODE defect, never a document fact, so it must not enter a refusal vocabulary
                # whose every other member is a fact about the answer or the artifact. Raise:
                # the job fails and is visible in `km.jobs`, and the page keeps its bytes.
                raise RuntimeError(
                    f"figure rewrite reconstruction mismatch on page {pt.page} of {sha256}: "
                    "the edit list does not reproduce apply_figure_text's output"
                )
            remapped = remap_quoted_spans(list(pt.quoted_spans), edits)
            if remapped is None:
                # ONLY the figures whose REGION this run would have rewritten — the page's
                # actual edit list, not its answer set (round-4 m1). A figure can appear in the
                # ledger once (round-2 m2 — otherwise `by_reason` and `len(refused)` exceed the
                # page's figure count and figures/accepted/refused stops adding up), and a
                # figure whose fence is already canonical and unchanged loses NOTHING when the
                # page is left alone: that covers the idempotence skip (round-3 M1) and a
                # FORCED re-ask whose answer is identical to the stored one. Naming either
                # mints a `km.degradations` row that is false for the page — and decrementing
                # `accepted` for text that is in canon drives the count NEGATIVE.
                # `already` covers BOTH ledgers (post-ruling round-1 M1): a figure the CHART
                # GUARD stopped is in `scaffold_only`, never in `accepted`, and a forced
                # re-ask whose new answer is scaffolding DOES change its region (its stale
                # fence is stripped), so it is in `changed`. Booking it again would put one
                # figure in two ledgers and decrement an `accepted` it was never in — the
                # count goes NEGATIVE, which is the same arithmetic this branch already
                # protects for the refused.
                withheld = [*prep.scaffold_only, *prep.furniture_only, *prep.analyzer_withheld]
                already = {r["path"] for r in prep.refused} | {str(s["path"]) for s in withheld}
                changed = figure_edit_paths(pt.markdown, fence_text)
                for s in withheld:
                    if str(s["path"]) in changed:
                        # The page is being LEFT ALONE, so the withholding did not take
                        # effect: the previous run's ladder is still canonical. The class
                        # still fired (the guard did stop this answer), but the row must not
                        # read as "this text was kept out of canon" — a ledger row false for
                        # the page is exactly the defect this branch exists to avoid.
                        s["stale_fence_kept"] = True
                for fig in pt.figures:
                    if fig.path in already or fig.path not in changed:
                        continue
                    prep.refused.append({"path": fig.path, "reason": "quoted_span_unmappable"})
                    prep.accepted -= 1
                # Plan RUNAWAY R3 (Rev 4 MAJOR-1): the page keeps its bytes BY CONTRACT, so no
                # figure_calls record is written for it — the figures asked on it this pass are
                # COUNTED instead, and none of them kept a cut text in canon.
                asked_here = [fig.path for fig in pt.figures if fig.path in asked_paths]
                prep.calls_unrecorded += len(asked_here)
                unwritten_paths.update(asked_here)
                log.warning(
                    "figure text refused on page %s of %s: quoted spans cannot be remapped",
                    pt.page,
                    sha256,
                )
                continue
            update["quoted_spans"] = remapped
        with publish():  # the page file of an earlier pass never replaces a later one's
            write_pagetext(ctx.derived_dir, sha256, pt.model_copy(update=update))
        prep.rewritten += 1
    # Plan RUNAWAY R3: a cut answer counts as KEPT only when its page was not left alone.
    prep.cut_kept = sum(
        1
        for path in asked_paths - unwritten_paths
        if (rec := calls_by_path.get(path)) is not None and rec.cut_at is not None
    )
    if deferred_coverage is not None:
        # Re-read rather than judging the in-memory copies: `write_pagetext` is the OI-70
        # typography choke point, so the bytes on disk — the ones every later stage will
        # build canon from — are what the gate must count.
        _retake(
            prep, read_pagetexts(ctx.derived_dir, sha256), ctx, deferred_coverage, sha256, region
        )
    return prep


def _unparsed_detail(
    *, figures: int, accepted: int, refused: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """The ``ingest.figure_text_unparsed`` ledger detail. ``by_arm`` (OI-487) counts the
    absence-statement guard's arms and is present only when that guard fired, so every other
    row keeps its pre-existing shape."""
    detail: dict[str, Any] = {
        "figures": figures,
        "accepted": accepted,
        "refused": list(refused),
        "by_reason": dict(Counter(r["reason"] for r in refused)),
    }
    arms = Counter(r["arm"] for r in refused if "arm" in r)
    if arms:
        detail["by_arm"] = dict(arms)
    return detail


#: Every ``documents.meta`` key :func:`merge_figure_counters` writes (its retraction set).
FIGURE_COUNTER_KEYS: tuple[str, ...] = (
    "figure_refused_n",
    "figure_scaffold_only_n",
    "figure_refused",
    "figure_scaffold_only",
    "figure_furniture_only_n",
    "figure_furniture_only",
    "figure_cut_kept_n",
    "figure_cut_retry_n",
    "figure_calls_unrecorded_n",
    "figure_analyzer_cut_blocked_n",
    "figure_analyzer_stop_blocked_n",
    "figure_analyzer_error_n",
    "figure_analyzer_withheld_n",
    "figure_analyzer_withheld",
    "figure_total_n",
    "figure_refused_by_reason",
)


def had_figure_counters(meta: Mapping[str, Any]) -> bool:
    """Does ``documents.meta`` carry a non-empty figure counter (something a re-run must retract)?"""
    return any(meta.get(k) for k in FIGURE_COUNTER_KEYS)


def merge_figure_counters(
    conn: Any,
    doc_id: Any,
    *,
    refused: Sequence[Mapping[str, Any]],
    scaffold_only: Sequence[Mapping[str, Any]],
    cfg: Mapping[str, Any],
    furniture_only: Sequence[Mapping[str, Any]] = (),
    cut_kept: int = 0,
    cut_retry: int = 0,
    calls_unrecorded: int = 0,
    analyzer_cut_blocked: int = 0,
    analyzer_stop_blocked: int = 0,
    analyzer_error: int = 0,
    analyzer_withheld: Sequence[Mapping[str, Any]] = (),
    figures_total: int = 0,
) -> dict[str, Any]:
    """Persist this document's refusal / chart-guard counts into ``documents.meta``.

    OI-576 P6 (session 142, lane psp-nv2; S119 alerts PLAN P6): two more UNCAPPED keys, so a window-rate guard for
    ``ingest.figure_text_unparsed`` / ``figure_text_scaffold_only`` has a DENOMINATOR and a by-reason split:
    ``figure_total_n`` (the figures this stage handled — written even for a CLEAN figure-bearing document, which is
    the one new write: a denominator that counted only refusing documents would be no denominator) and
    ``figure_refused_by_reason`` (``reason`` -> count over EVERY refusal; the list is capped, this map is not).
    Same single-writer REPLACE rule as every key here, so a forced re-run replaces both and a re-run with no figures
    retracts them. They move no posture: the demotion they enable waits for a reading on a store that carries them.

    **Why the ledger is not enough.** ``record_degradation`` THROTTLES to one row per class per
    process per 300 s, so a multi-document drain writes at most one
    ``ingest.figure_text_unparsed`` row per worker per window: the ledger is an ALERTING surface
    whose counts are lower bounds (every reader of it says so), and a census read off it cannot
    establish "zero". The ledger events are unchanged — this is the second carrier beside them,
    the D-IMPL-259 pattern (``documents.meta.graphics_dropped`` + ``graphics_dropped_n``):
    an UNCAPPED ``_n`` for anything that counts, plus a list capped at
    ``[figures].audit_rows_per_doc`` (the same key, reused rather than twinned) for reading.

    Written inside the stage transaction, so a rolled-back figure stage leaves no counters.

    REPLACE, not merge: unlike ``graphics_dropped`` — which two stages (parse and ocr) write into
    one array, hence its stage-keyed merge — these keys have exactly one writer, and design §4.2
    makes a forced re-run REPLACE the previous reading. The row is still taken ``FOR UPDATE`` so
    the read-modify-write cannot interleave with a concurrent same-document job.

    Returns ``{}`` and writes NOTHING when there is nothing to report and nothing to retract, so
    a clean document — the figure-less pass-through included — never rewrites ``documents.meta``
    or its WAL.
    """
    from sqlalchemy import text as sqltext

    existing = (
        conn.execute(
            sqltext(
                "SELECT COALESCE(meta, '{}'::jsonb) AS m"
                "  FROM km.documents WHERE doc_id = :d FOR UPDATE"
            ),
            {"d": doc_id},
        ).scalar_one()
        or {}
    )
    if isinstance(existing, str):
        existing = json.loads(existing)
    had = had_figure_counters(existing)
    # Plan RUNAWAY R3 (Rev 4 correction): a kept cut ALONE (nothing refused, nothing withheld) must
    # still write its counter, so the early return also requires the three new counts to be zero.
    # Plan OI608WIRE W2: the same for the three analyzer counts (an analyzer block alone writes).
    if (
        not refused
        and not scaffold_only
        and not furniture_only
        and not analyzer_withheld
        and not (cut_kept or cut_retry or calls_unrecorded)
        and not (analyzer_cut_blocked or analyzer_stop_blocked or analyzer_error)
        and not figures_total
        and not had
    ):
        return {}

    cap = max(0, int(figure_config(dict(cfg))["audit_rows_per_doc"]))
    payload = {
        "figure_refused_n": len(refused),
        "figure_refused": [dict(r) for r in refused[:cap]],
        "figure_refused_capped_at": cap,
        "figure_scaffold_only_n": len(scaffold_only),
        "figure_scaffold_only": [dict(r) for r in scaffold_only[:cap]],
        # OI-337 (ruling RC): the third withholding, under the same uncapped `_n` + capped list
        # shape its two siblings use. Always written once this function runs, so a re-run that
        # withholds nothing RETRACTS a previous reading rather than leaving it standing.
        "figure_furniture_only_n": len(furniture_only),
        "figure_furniture_only": [dict(r) for r in furniture_only[:cap]],
        # Plan RUNAWAY R3 (R-122-26 instrumentation, R-122-45): uncapped counts, always written once
        # this function runs so a re-run RETRACTS a previous reading. Not a degradation class.
        "figure_cut_kept_n": int(cut_kept),
        "figure_cut_retry_n": int(cut_retry),
        "figure_calls_unrecorded_n": int(calls_unrecorded),
        # Plan OI608WIRE W2 (1d): the OI-608 shadow-verdict census, same shape and same retraction.
        "figure_analyzer_cut_blocked_n": int(analyzer_cut_blocked),
        "figure_analyzer_stop_blocked_n": int(analyzer_stop_blocked),
        "figure_analyzer_error_n": int(analyzer_error),
        # Owner ruling R-123-3 (plan OI608WIRE 9d): the fourth withholding, the furniture shape exactly —
        # an UNCAPPED `_n` + a capped list, always written once this function runs (a clean re-run RETRACTS).
        "figure_analyzer_withheld_n": len(analyzer_withheld),
        "figure_analyzer_withheld": [dict(r) for r in analyzer_withheld[:cap]],
        # OI-576 P6: the window-rate guard's denominator and its uncapped by-reason split (see the docstring).
        "figure_total_n": int(figures_total),
        "figure_refused_by_reason": dict(
            sorted(Counter(str(r.get("reason") or "") for r in refused).items())
        ),
    }
    conn.execute(
        sqltext("UPDATE km.documents SET meta = meta || CAST(:m AS jsonb) WHERE doc_id = :d"),
        {"m": json.dumps(payload, ensure_ascii=False, default=str), "d": doc_id},
    )
    return payload


def doc_needs_figure_stage(*, has_figures: bool, coverage_deferred: bool) -> bool:
    """OI-664 (R-122-43): whether a document needs a ``figure`` queue hop.

    The figure stage's acts are (1) transcribing ``[[FIGURE …]]`` tokens into canon and
    (2) re-taking a deferred ``PARSE_COVERAGE`` decision over the transcribed pages
    (S75 seam 2). Both require an exported figure to exist: ``split_deferred_coverage``
    only ever defers for a LOW page carrying a figure, so a document with ZERO figures
    and no deferral has no figure-stage work — parse/ocr route it straight to normalize
    instead of taking the hop.
    """
    return has_figures or coverage_deferred


_DEFER_FLAG_SQL = sqltext(
    "INSERT INTO km.doc_flags (doc_id, figure_deferred) VALUES (:d, true)"
    " ON CONFLICT (doc_id) DO UPDATE SET figure_deferred = true"
)


def personal_figure_deferral(sha256: str, ctx: StageContext) -> FigurePrep | None:
    """PUS-T2.3, R-141b-20 "figures later" (DESIGN section 2.6, r3 F6): on the PERSONAL plane in the RETRIEVAL
    phase a document whose PageText holds a ``Figure`` is not sent to km-ocr (an ingestion-set model, not served).
    Before any model call this returns a deferred carrier: the document becomes searchable from its text, its
    ``figure_deferred`` flag holds its claim stages back, and the re-index sweep runs the real pass after the flip.
    Returns ``None`` (run the stage as always) on the corpus plane, in the ingestion phase, and for a document with
    no figure. A coverage decision deferred to this stage stays deferred: it is taken by the re-index pass, over the
    transcribed pages it was deferred for."""
    from km.common.config import system_phase
    from km.common.db import current_plane

    if current_plane() != "personal" or system_phase(ctx.config) != "retrieval":
        return None
    total = sum(len(pt.figures) for pt in read_pagetexts(ctx.derived_dir, sha256))
    if not total:
        return None
    return FigurePrep(sha256=sha256, figures=total, deferred=True)


@register("figure")
class FigureHandler:
    """Two-phase stage handler for ``figure`` (pinned StageHandler contract)."""

    def prepare(self, job: Job, ctx: StageContext) -> FigurePrep:
        from km.common.db import get_engine  # short read connection (prepare phase)

        if job.doc_id is None:
            raise ValueError(f"figure job {job.job_id} has no doc_id")
        with get_engine().connect() as conn:
            row = conn.execute(_DOC_SQL, {"d": job.doc_id}).mappings().one()
        meta = dict(row["meta"] or {})
        deferred = personal_figure_deferral(str(row["sha256"]), ctx)
        if deferred is not None:
            return deferred
        # design §4.2: "already present ⇒ skipped; a FORCED re-run replaces". The force flag is
        # a payload key, so a deliberate re-run is one enqueue and a retry is never one.
        # Session 143 lane s143-d3rec: the figure_gate recorder collects while the lever is on (refused at config
        # load in this build, review Q4: the wrapper yields None and nothing is collected).
        try:
            with _decide_hooks.collecting(
                ctx.config.toml,
                ("figure_gate",),
                store_id=job.store_id,
                doc_sha256=str(row["sha256"]),
            ) as recorder:
                prep = prepare_figures(
                    str(row["sha256"]),
                    ctx,
                    force=bool((job.payload or {}).get("force")),
                    # S75 seam 2 (OI-307): `parse`/`ocr` held a `PARSE_COVERAGE` decision for this
                    # stage to re-take once the transcriptions are in the markdown. The recorded
                    # reading travels with the flag — its `low_pages` is what bounds the exemption.
                    deferred_coverage=_deferred_coverage(meta, str(row["sha256"])),
                    publish=publisher(job),
                )
        except PassSupersededError as e:
            log.warning("figure %s: %s", row["sha256"], e)
            return FigurePrep(sha256=str(row["sha256"]))
        prep.decide_records = _decide_hooks.finish(recorder)
        prep.had_counters = had_figure_counters(meta)
        return prep

    def commit(
        self, conn: Connection, job: Job, ctx: StageContext, prep: FigurePrep
    ) -> StageResult:
        if job.doc_id is None:  # doc-scoped stage; see prepare()
            raise ValueError(f"figure job {job.job_id} has no doc_id")
        if not may_write(conn, job):
            return StageResult()  # a later pass has begun
        if prep.deferred:
            # PUS-T2.3: the flag (ids and a boolean, no RLS; its store from the job's scope), and the plain
            # hand-on to normalize. No counter, no ledger row, no coverage decision: nothing was looked at. The job
            # completes with the deferral mark (fold r1, F1/F8): the re-index sweep and the flag-clearing hook tell a
            # deferred pass from one that ran by it.
            conn.execute(_DEFER_FLAG_SQL, {"d": job.doc_id})
            return StageResult(
                next_jobs=[NextJob(stage="normalize", doc_id=job.doc_id)],
                reason_code=PERSONAL_FIGURE_DEFERRED_REASON,
            )
        # The census carrier, beside (never instead of) the throttled ledger events below:
        # a gate cannot read "zero" off a surface that drops rows by design.
        #
        # Called only when this document HAS figures: the figure-less pass-through never wrote
        # a counter, so it has nothing to report AND nothing to retract, and staying out of the
        # row entirely is what keeps §4.2's pass-through claim (no artifact rewrite, no model
        # call, and now no `documents.meta` write) true for most of the corpus.
        if (
            prep.figures
            or prep.refused
            or prep.scaffold_only
            or prep.furniture_only
            or prep.analyzer_withheld
            or prep.had_counters  # a re-run with nothing to report RETRACTS (Opus review MINOR-3)
        ):
            merge_figure_counters(
                conn,
                job.doc_id,
                refused=prep.refused,
                scaffold_only=prep.scaffold_only,
                furniture_only=prep.furniture_only,
                analyzer_withheld=prep.analyzer_withheld,
                cfg=ctx.config.toml,
                cut_kept=prep.cut_kept,
                cut_retry=prep.cut_retry,
                calls_unrecorded=prep.calls_unrecorded,
                analyzer_cut_blocked=prep.analyzer_cut_blocked,
                analyzer_stop_blocked=prep.analyzer_stop_blocked,
                analyzer_error=prep.analyzer_error,
                figures_total=prep.figures,
            )
        if prep.refused:
            # OI-29: `conn=` so the ledger row is atomic with the stage transaction it
            # describes. Throttled (the writer's default) ⇒ rendered counts are LOWER BOUNDS,
            # which the class note and every surface say.
            record_degradation(
                "ingest.figure_text_unparsed",
                severity="warn",
                subject_type="document",
                subject_id=job.doc_id,
                detail=_unparsed_detail(
                    figures=prep.figures, accepted=prep.accepted, refused=prep.refused
                ),
                conn=conn,
            )
        if prep.scaffold_only:
            # The CHART GUARD firing (owner ruling, session 75). A SEPARATE class from
            # `ingest.figure_text_unparsed`: that one says the model would not label a split,
            # this one says it did and the labelled text was chart axis scaffolding. Same `conn=`
            # atomicity (OI-29) and the same throttle, so counts are LOWER BOUNDS.
            record_degradation(
                "ingest.figure_text_scaffold_only",
                severity="warn",
                subject_type="document",
                subject_id=job.doc_id,
                detail={
                    "figures": prep.figures,
                    "accepted": prep.accepted,
                    "scaffold_only": prep.scaffold_only,
                },
                conn=conn,
            )
        if prep.furniture_only:
            # THE FURNITURE GUARD firing (owner ruling RC, session 81, OI-337). A third class
            # beside its two siblings, because it is a third cause: the model honoured the
            # contract, the chart guard saw no ladder, and what was transcribed is a folio.
            # ONE throttled row per document (`conn=` for OI-29 atomicity), so counts are LOWER
            # BOUNDS — the uncapped `documents.meta.figure_furniture_only_n` is the census.
            # Severity `info` (session 119 ALERTS A2.1, R-120-4): the guard firing is a DESIGNED
            # outcome, so its occurrence does not paint the line amber; the count stays on it.
            # The `unparsed` and `scaffold_only` writers above STAY `warn` until a window-rate
            # reading exists (ALERTS P6) — a per-row info there would let a regression read OK.
            record_degradation(
                "ingest.figure_text_furniture_only",
                severity="info",
                subject_type="document",
                subject_id=job.doc_id,
                detail={
                    "figures": prep.figures,
                    "accepted": prep.accepted,
                    "furniture_only": prep.furniture_only,
                },
                conn=conn,
            )
        if prep.analyzer_withheld:
            # THE R-123-3 ANALYZER WITHHOLD firing (plan OI608WIRE 9d). A fifth class beside its siblings
            # because it is a fifth cause: every guard passed, the first answer was cut at the cap, and the
            # VALIDATED OI-608 analyzer blocked it. ONE throttled row per document (`conn=` for OI-29
            # atomicity), so counts are LOWER BOUNDS — the uncapped `documents.meta.figure_analyzer_withheld_n`
            # is the census. Severity `warn` (NOT info): the furniture writer's own rule above keeps a class
            # `warn` until a window-rate reading exists, and this class has none yet (a later demotion is a
            # records act). The detail names the analyzer + thresholds the door validated at the stage start.
            record_degradation(
                "ingest.figure_text_analyzer_withheld",
                severity="warn",
                subject_type="document",
                subject_id=job.doc_id,
                detail={
                    "figures": prep.figures,
                    "accepted": prep.accepted,
                    "analyzer_withheld": prep.analyzer_withheld,
                    "analyzer": _validated.ANALYZER,
                    "thresholds_sha": _validated.THRESHOLDS_SHA,
                },
                conn=conn,
            )
        if prep.coverage_deferred:
            # S75 seam 2 (OI-307). The deferred decision is taken HERE, over the transcribed
            # pages, and the flag is cleared either way — a deferral never outlives one hop.
            clear_deferred_quarantine(conn, job.doc_id)
            if prep.coverage_region is not None:
                # Plan pcov (lever ON): the region-rule reading + its summary audit row, in this txn.
                record_coverage_region(conn, job.doc_id, prep.coverage_region, "figure")
            for held in prep.coverage_held:
                # R-122-10: the LOW uncoded pages are held (one region row per page, deduped); the
                # rest of the document continues to normalize below.
                apply_quarantine(conn, job.doc_id, held)
            if prep.coverage_outcome is not None:
                # Byte-identical to the `parse` branch this replaces: the same
                # `apply_quarantine` call with the same outcome shape (status, code, the
                # `retrievable` clear, the OI-245 page regen, the audit row), and the same
                # chain STOP — `jobs.reason_code` carries the code and no `normalize` job is
                # enqueued.
                apply_quarantine(conn, job.doc_id, prep.coverage_outcome)
                return StageResult(reason_code=prep.coverage_outcome.code)
        return StageResult(next_jobs=[NextJob(stage="normalize", doc_id=job.doc_id)])
