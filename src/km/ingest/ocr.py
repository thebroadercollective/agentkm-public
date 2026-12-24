"""OCR stage — scanned-page transcription via `km-ocr` (Wave 3a Task 8).

OI-10 / D-IMPL-15/18 / addendum #14. Pinned contract:
docs/plans/wave-3a-spine-ingest.md ("### Task 8"). Two-phase handler (review
P-1): `prepare` reads the pages side by side (OI-1335, :func:`read_pages`: only the
model calls run on threads) and writes the PageText artifacts atomically, one by one in
page order; `commit` does fast DB writes only (quarantine) and routes `normalize`.

Behavior pinned by the plan:
- Page renders come from Task 7 (`derived/pages/<sha>/<NNNN>.png`); a missing
  render fails loud (orchestrator retry/failed path).
- SKIP pages whose PageText already exists UNLESS the payload carries a
  ``rerun`` key, which forces re-transcription of every listed page (review
  P-4: crash-resume stays cheap, admin re-run actually re-OCRs).
- Every transcript goes through the shared Wave-2 normalization pass
  (`normalize_ocr_markdown`) before the PageText write.
- After all pages: Gate A re-runs coverage/encoding/garbled over the COMPLETE
  PageText set (native + ocr — review P-10) plus the OCR_CONF sub-check
  (`conf < ocr.conf_min` → region-scoped quarantine). Doc-scope failure stops
  the pipeline; region-scope quarantine still proceeds to `normalize`.
- Hybrid (``ocr.hybrid_enabled``, code default false; PRODUCTION value ``true`` since the
  2026-09-20 FLIP, D-IMPL-305): dots layout call first; a `Picture` category routes the
  page to `km-ocr` (Qwen); otherwise dots' markdown is used via the
  column-aware `dots_json_to_markdown` (D-IMPL-18: dots' Picture flag was a
  perfect figure-page classifier). Gateway 403/absence of the dots name with
  hybrid on fails loud with a config error naming the flag. On a `Picture` reroute the dots
  Picture boxes are KEPT on the PageText (``hybrid_dots_pictures``, OI-45 residual (1)) and,
  under ``[figures].ocr_dots_picture`` (dark by owner ruling R-109-7), CROPPED into figures:
  appended to a text page's canon, and on an abstained / near-blank page REPLACING the
  whole-page figure (R-109-5) — see ``figures.ocr_dots_picture_figures``.
- R-143-60 (session 143): on a `Picture` reroute, whose text reaches canon is decided by ONE function,
  ``picture_reroute_selection``: OI-472's corroborated rule (``[ocr].hybrid_picture_dots_select``), then the
  Arabic-script rule (``[ocr].hybrid_picture_dots_select_arabic``, ``arabic_dots_selection``) — a km-ocr read that
  ran away on an Arabic-script page, or that reads letter-reversed under TC-FA-7's frozen check
  (``km.ingest.text_layer``), is replaced by dots' kept reading when that reading passes the screens a ``dots`` page
  is held to, WITHOUT km-ocr's failed read vouching for it. A page that keeps a km-ocr read the check records is
  counted by the commit (``documents.meta.ocr_letter_order`` + ``ingest.ocr_letter_order``).
- R-147-64 (session 147; OI-868 route (a)): the Arabic-script rule WIDENED (lever
  ``[ocr].hybrid_picture_dots_select_arabic_all``): on EVERY Picture reroute whose dots reading is Arabic-script
  dominant and whose km-ocr read found text, dots' kept reading replaces km-ocr's when it passes the SAME screens
  (reason ``arabic_picture_page``); km-ocr's text there is dropped. A km-ocr read that found nothing keeps today's
  route (R-107-4's invention-guard reason).
- OI-1089 (owner R-143-82): a letter-reversed km-ocr read that stays in canon — on the dots FALLBACK route (no
  second reading to take; the page was read once more first, OI-1333), on a Picture reroute whose dots reading
  R-143-60 refused, on an incumbent page — is HELD by the same lever: a region-scope ``OCR_REVERSED_TEXT`` quarantine (``letter_order_hold``), so the page's chunks are
  hidden from retrieval and extraction; ``km ingest region-accept`` releases it. ``documents.meta.ocr_letter_order_hold``
  stamps every commit that ran the rule (the DEP.07 marker).
- OI-438: the lever has a THIRD value, ``"auto"`` — the routing follows the PRESENCE of the
  CERTIFIED dots engine, resolved ONCE per OCR job by ``km.ingest.ocr_hybrid.resolve_hybrid``
  and passed down to every page. Absent ⇒ the incumbent path with every page marked
  ``hybrid_route = "incumbent_dots_absent"``. ⚠ **A corpus ingested under ``auto`` is a MIX of
  two OCR routings**, recorded per page; the strata gates are keyed by ``source_type`` ×
  ``language`` and know nothing about the route, so any expectation sheet read over such a
  corpus must state the mix and count it (``documents.meta.ocr_hybrid_dots_absent_pages``).
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections import Counter, deque
from collections.abc import Callable, Iterable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
from dataclasses import fields as dataclass_fields
from dataclasses import replace as dc_replace
from itertools import accumulate
from pathlib import Path

import httpx
from sqlalchemy import text as sqltext
from sqlalchemy.engine import Connection

from km.common.config import REPO_ROOT
from km.common.degradations import record
from km.common.fanout import run_fanout
from km.common.lang import active as active_languages
from km.common.llm import OCRResult
from km.dispatch.config import load_dispatch
from km.evalx.ocr_normalize import (
    DotsPageRender,
    dots_json_to_markdown,
    normalize_ocr_markdown,
    render_dots_page,
)
from km.ingest import cut_capture, gates, tex_glyph
from km.ingest.dots_geometry import max_extent
from km.ingest.figures import (
    FigureExporter,
    collapse_below_size_floor_blocks,
    merge_graphics_dropped,
    ocr_dots_picture_drops,
    ocr_dots_picture_enabled,
    ocr_dots_picture_figures,
    ocr_page_figure,
    ocr_page_figure_drops,
    page_direction,
    record_drops,
)
from km.ingest.gates import (
    GateOutcome,
    RegionLever,
    _contiguous_ranges,
    _ocr_conf_min,
    gate_a,
    region_lever,
    split_deferred_coverage,
    text_layer_counts,
)
from km.ingest.normalize import detect_degenerate
from km.ingest.ocr_conf_census import CENSUS_ACTION, CENSUS_META_KEY
from km.ingest.ocr_conf_census import census as build_conf_census
from km.ingest.ocr_drift import detect as detect_incrementing_drift
from km.ingest.ocr_hybrid import (
    DOTS_ABSENT_ACTION,
    DOTS_ABSENT_ROUTE,
    HybridDecision,
    resolve_hybrid,
    resolve_static_hybrid,
)
from km.ingest.pagetext import (
    PageText,
    count_pagetexts,
    pagetext_path,
    read_pagetexts,
    write_pagetext,
)
from km.ingest.quarantine import (
    apply_quarantine,
    clear_coverage_region,
    clear_deferred_quarantine,
    defer_quarantine,
    record_coverage_region,
)
from km.ingest.read_pass import PassSupersededError, Publish, may_write, publisher, set_ocr_pending
from km.ingest.text_layer import (
    REPORTED_REASONS,
    TextLayerEvidence,
    TextLayerVerdict,
    active_checks,
    arabic_dominant,
    check_text,
    load_lexicon,
)
from km.ingest.typography import CONTROL_TO_SPACE, strip_bidi_controls, typography_stats
from km.orchestrator.core import Job, NextJob, StageContext, StageResult
from km.orchestrator.registry import register

#: EXACT dots.ocr prompt_layout_all_en — MUST stay byte-identical to the Wave-2
#: bake-off's `km.evalx.adapters._DOTS_PROMPT` (a paraphrase silently falls into
#: layout-only mode with no text); a unit test pins the equality.
DOTS_LAYOUT_PROMPT = """Please output the layout information from the PDF image, including each layout element's bbox, its category, and the corresponding text content within the bbox.

1. Bbox format: [x1, y1, x2, y2]

2. Layout Categories: The possible categories are ['Caption', 'Footnote', 'Formula', 'List-item', 'Page-footer', 'Page-header', 'Picture', 'Section-header', 'Table', 'Text', 'Title'].

3. Text Extraction & Formatting Rules:
    - Picture: For the 'Picture' category, the text field should be omitted.
    - Formula: Format its text as LaTeX.
    - Table: Format its text as HTML.
    - All Others (Text, Title, etc.): Format their text as Markdown.

4. Constraints:
    - The output text must be the original text from the image, with no translation.
    - All layout elements must be sorted according to human reading order.

5. Final Output: The entire output must be a single JSON object."""

logger = logging.getLogger(__name__)

#: dots sometimes wraps its JSON in a markdown code fence despite the prompt.
_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```\s*$", re.DOTALL)

#: Gateway statuses that ALWAYS mean "the dots model name is not usable with
#: this key/config" (LiteLLM: 403 key_model_access_denied; 404 unknown route).
_HYBRID_CONFIG_STATUSES = (403, 404)

#: HTTP 400 is ambiguous at the gateway — LiteLLM also emits it for malformed
#: requests and context overflow (see km.common.llm's EmbedInputTooLong handling
#: of exactly that) — so a 400 counts as a hybrid CONFIG error only when the
#: response text carries a model-routing marker (review T8-R1). Other 400s
#: propagate to the orchestrator's normal retry/failed path.
_HYBRID_CONFIG_400_MARKERS = (
    "invalid model",
    "model not found",
    "unknown model",
    "key_model_access_denied",
    "llm provider",
)


def _is_hybrid_config_error(exc: httpx.HTTPStatusError) -> bool:
    status = exc.response.status_code
    if status in _HYBRID_CONFIG_STATUSES:
        return True
    if status == 400:
        text = exc.response.text.lower()
        return any(marker in text for marker in _HYBRID_CONFIG_400_MARKERS)
    return False


class OCRHybridConfigError(RuntimeError):
    """The dots hybrid is enabled but `km-ocr-dots` is not reachable at the gateway."""


def load_ocr_prompt(cfg: dict, key: str = "prompt_path") -> str:
    """Read the versioned OCR prompt (`ocr.prompt_path` / `ocr.caption_prompt_path`),
    repo-root-relative like `chunk.tokenizer_path`. Fail-loud when absent — the
    prompt is load-bearing (D-IMPL-15)."""
    defaults = {
        "prompt_path": "prompts/ocr/v1.md",
        "caption_prompt_path": "prompts/ocr/caption-v1.md",
    }
    rel = str(cfg.get("ocr", {}).get(key, defaults[key]))
    path = Path(rel)
    if not path.is_absolute():
        path = REPO_ROOT / path
    return path.read_text(encoding="utf-8").strip()


def _strip_json_fence(text: str) -> str:
    stripped = text.strip()
    m = _JSON_FENCE_RE.match(stripped)
    return m.group(1) if m else stripped


#: TeX commands whose first letter also makes a JSON escape (tab, newline, return). ``\\ne``, ``\\ni``, ``\\nu`` and
#: ``\\neg`` are left out: a line can start with "e", "i", "u" or "eg".
_TEX_TNR = (
    "tan|tanh|tau|text|textbf|textit|textrm|tfrac|therefore|theta|tilde|times|to|top|triangle"
    "|nabla|nearrow|neq|nexists|nmid|nolimits|not|notin"
    "|rangle|rbrace|rceil|rfloor|rho|right|rightarrow|rm|rvert"
)
#: A backslash with the escape it opens, if it opens one. ``\\b`` and ``\\f`` never do here: a page holds no backspace or
#: form feed, so in a body that needs the repair they are the TeX the prompt asks for (``\\beta``, ``\\frac``); nor does the
#: start of a :data:`_TEX_TNR` command.
_JSON_ESCAPE_RE = re.compile(rf'\\(?:(?!(?:{_TEX_TNR})(?![a-zA-Z]))["\\/nrt]|u[0-9a-fA-F]{{4}})?')


def _repair_escapes(body: str) -> str:
    """Double every backslash that opens no valid JSON escape (OI-1333: ``\\sigma`` written raw inside a string)."""
    return _JSON_ESCAPE_RE.sub(lambda m: m[0] if len(m[0]) > 1 else "\\\\", body)


def load_dots_layout(body: str) -> object:
    """The dots layout answer as JSON. A body that parses is read as it always was; one that does not is read again
    with its bad escapes repaired. Still unreadable: the FIRST error is raised."""
    text = _strip_json_fence(body)
    try:
        return json.loads(text, strict=False)
    except json.JSONDecodeError as exc:
        try:
            layout = json.loads(_repair_escapes(text), strict=False)
        except json.JSONDecodeError:
            raise exc from None
        logger.info("dots layout read after repairing its bad JSON escapes (%s)", exc.msg)
        return layout


#: Every ``"text"`` string value of a dots layout body, the TRUNCATED tail string included (its
#: closing quote is optional). Only the exact key ``"text"`` matches — ``"text_id"`` does not.
_DOTS_TEXT_VALUE_RE = re.compile(r'"text"\s*:\s*"((?:[^"\\]|\\.)*)"?', re.DOTALL)
#: A ``\uXXXX`` escape the cut left INCOMPLETE at the very end of a string run (``\u``, ``\u0``…). The
#: leading even backslash run is kept, so an ESCAPED backslash before a literal ``u`` stays intact. (A lone trailing backslash never
#: reaches a run: the value pattern consumes escapes in PAIRS, so it stops before it.)
_TRAILING_PARTIAL_ESCAPE_RE = re.compile(r"(?<!\\)((?:\\\\)*)\\u[0-9a-fA-F]{0,3}\Z")


def partial_dots_text(body: str) -> str:
    """The text a (possibly TRUNCATED) dots layout body carries — plan RUNAWAY R1's screen input.

    Every ``"text"`` string value, JSON-unescaped, the truncated tail string included, stripped and
    joined by blank lines: the text ``dots_json_to_markdown`` would render, read WITHOUT parsing the
    array (a ``length`` cut is not parseable JSON). Pure; never raises. A run whose cut fell inside an
    escape loses only that incomplete escape; a run that still will not decode is kept raw.

    Why text and not the raw JSON: the per-element bbox / category keys vary across a looped layout,
    so ``detect_degenerate`` over the raw body misses most loops (plan probe p07 rows A' / D')."""
    out: list[str] = []
    for m in _DOTS_TEXT_VALUE_RE.finditer(body or ""):
        run = _TRAILING_PARTIAL_ESCAPE_RE.sub(r"\1", m.group(1))
        try:
            # strict=False: dots writes raw newlines / tabs INSIDE strings (the layout parse's rule)
            out.append(json.loads('"' + run + '"', strict=False))
        except json.JSONDecodeError:
            out.append(run)  # an undecodable run is kept as emitted
    return "\n\n".join(t.strip() for t in out if t and t.strip())


@dataclass
class OcrPrep:
    """prepare() → commit() carrier."""

    sha256: str
    transcribed: list[int]  # pages actually transcribed this run
    skipped: list[int]  # pages whose PageText already existed (no rerun key)
    # REGION-scope (OCR_CONF) Gate-A outcomes only — per-page, idempotent, applied per
    # batch. The DOC-scope gates (coverage/encoding/garbled) are NOT carried here: with
    # T7's OCR batching a batch's prepare sees only a PARTIAL on-disk page set, so
    # doc-scope is evaluated once, in commit, over the COMPLETE set (final-review fix).
    outcomes: list[GateOutcome] = field(default_factory=list)
    #: OI-60 instrumentation. Pages THIS batch transcribed that abstained ([NO_TEXT]) and
    #: pages that carried an inline sentinel line in real text. Informational (the
    #: authoritative, crash-resume-safe truth is `PageText.ocr_abstained` /
    #: `ocr_sentinel_inline` on disk — commit derives the OCR_NO_TEXT regions + the
    #: documents.meta rollup from `read_pagetexts`, not from these per-batch lists).
    abstained: list[int] = field(default_factory=list)
    sentinel_inline: list[int] = field(default_factory=list)
    #: OI-121 instrumentation. Pages THIS batch transcribed to a near-blank (page-furniture)
    #: transcription. Informational only, exactly like ``abstained`` above — the
    #: authoritative, crash-resume-safe truth is ``PageText.ocr_near_blank`` /
    #: ``ocr_near_blank_text`` on disk, from which commit derives the OCR_NEAR_BLANK region
    #: rows + the ``documents.meta`` rollup.
    near_blank: list[int] = field(default_factory=list)
    #: OI-121 residual instrumentation. Pages THIS batch transcribed to an untrustworthy
    #: (post-escalation) transcription. Informational, exactly like ``abstained`` and
    #: ``near_blank`` above — the authoritative, crash-resume-safe truth is
    #: ``PageText.ocr_runaway`` on disk, from which the completing batch's commit derives
    #: the OCR_RUNAWAY region rows + the ``documents.meta`` rollup.
    runaway: list[int] = field(default_factory=list)
    #: W8-4 instrumentation (owner decision 2026-09-19). Pages THIS batch transcribed through
    #: the hybrid's FALLBACK leg (the dots layout was unusable, so the incumbent `km-ocr`
    #: transcribed the page). Informational, exactly like the three lists above — the
    #: authoritative, crash-resume-safe truth is ``PageText.hybrid_route`` on disk, from which
    #: the completing batch's commit derives the audit rows + the ``documents.meta`` rollup.
    hybrid_fallback: list[int] = field(default_factory=list)
    #: OI-472 instrumentation. Pages THIS batch whose canon text the selection rule took from dots
    #: (lever ``[ocr].hybrid_picture_dots_select`` on). Informational, like the lists above — the
    #: durable truth is ``PageText.hybrid_dots_selected`` on disk, from which commit derives the
    #: ``documents.meta`` rollup + the audit rows over the COMPLETE page set.
    dots_selected: list[int] = field(default_factory=list)
    #: R-143-60. For the pages THIS batch took from dots under ``[ocr].hybrid_picture_dots_select_arabic``: the
    #: counts-only letter-order reading of the km-ocr read that was replaced (page -> ``letter_order_record``; a page
    #: whose km-ocr read gave no recorded reading is absent). PROMPT record only, like ``table_grid_pages``: the
    #: replaced km-ocr text is not kept on the artifact and PageText takes no new field (OI-11 pin), so a crash-resumed
    #: batch that SKIPs the page carries nothing here. The durable truth of the take is the reason in
    #: ``PageText.hybrid_dots_selected``; these counts only ride the page's audit row when the batch has them.
    dots_selected_letter_order: dict[int, dict] = field(default_factory=dict)
    #: OI-438. THIS batch's once-per-job routing decision under ``[ocr].hybrid_enabled = "auto"``
    #: — whether the CERTIFIED ``km-ocr-dots`` engine was present when the batch started, and
    #: (when it was not) which of ``km.ingest.ocr_hybrid.DOTS_ABSENT_REASONS`` said so plus the
    #: pages this batch therefore transcribed on the incumbent. ``dots_absent`` is False under
    #: every other lever value, including plain ``false``: an incumbent page under ``false`` is
    #: an ordinary incumbent page, not a recorded routing decision.
    #:
    #: The per-page truth is ``PageText.hybrid_route == "incumbent_dots_absent"`` on disk, which
    #: is what commit re-derives its rollup from. The REASON lives only here, so a crash-resumed
    #: batch that SKIPs every page records its own reading (the batch that is running now), and
    #: a document whose batches straddle a re-serve legitimately carries ``None`` — that
    #: document is a MIX of two routings, and the per-page marks are where the mix is read.
    dots_absent: bool = False
    dots_absent_reason: str | None = None
    dots_absent_detail: dict = field(default_factory=dict)
    dots_absent_pages: list[int] = field(default_factory=list)
    #: OI-70 instrumentation. Per-codepoint typography-hazard counts summed over THIS
    #: batch's transcribed pages (zero-valued keys omitted), PLUS a ``pages_scanned``
    #: denominator = len(transcribed for this batch). Persisted (accumulated) into
    #: ``documents.meta.typography_ocr`` in commit so the walk MEASURES the prevalence the
    #: choke-point fix defends against. Pages skipped by crash-resume contribute neither
    #: counts nor denominator; a batch that transcribes nothing carries ``{}`` (no UPDATE).
    typography: dict[str, int] = field(default_factory=dict)
    #: OI-433 r1 (D-120) MINOR-6. THIS batch's structured-table record, set only with the lever
    #: ``[ocr].dots_structured_tables`` on: ``table_grid_pages`` = the ``dots`` pages whose render the grid writer
    #: CHANGED (their screen render rode on the result); ``table_grid_counts`` = the per-outcome table counts summed over
    #: the batch (``km.evalx.ocr_normalize.TABLE_GRID_OUTCOMES`` keys). PROMPT record only — PageText carries no marker
    #: (OI-11 pin), so a crash-resumed batch that SKIPs a page already written records nothing for it (a stated limit;
    #: a page-exact marker waits for the next OI-11 re-cut). Commit writes them as ONE audit row for the job and the
    #: session counters.
    table_grid_on: bool = False
    table_grid_pages: list[int] = field(default_factory=list)
    table_grid_counts: dict[str, int] = field(default_factory=dict)


#: Region-scope quarantine code for an OCR page whose transcription is UNTRUSTWORTHY
#: — a scheduler-side `repetition_detection` abort, a `max_tokens` truncation, or a
#: client-side degeneration hit — that survived the F6 retry-with-strategy (escalated
#: max_tokens). First-class + ALERTABLE (OI-29 discoverability), not silently accepted.
#: `gates.REASON_CODES` already lists this (gates.py:41). That tuple is documentation
#: only — `documents.quarantine_code` / `doc_regions.quarantine_code` are plain `text`
#: with no DB CHECK (migrations/0001) — so no migration is needed. `km status` surfaces
#: open OCR_RUNAWAY regions via progress()['regions'] (OI-61); it is the ONLY counter that
#: moves for an aborted page, since the loss is region-scoped, not doc-scoped.
OCR_RUNAWAY = "OCR_RUNAWAY"

#: OI-60. The exact abstention token the OCR prompt (`prompts/ocr/v2.md`) mandates for a
#: page with no legible text at all. Pinned by the prompt file, NOT a config knob — a
#: drift test (`test_no_text_sentinel_matches_the_configured_prompt`) reads the configured
#: prompt and asserts this string still appears in it, so a prompt bump that renames the
#: sentinel fails the suite instead of silently disabling this handler.
NO_TEXT_SENTINEL = "[NO_TEXT]"

#: Region-scope quarantine code for a page the OCR model ABSTAINED on ([NO_TEXT]). Like
#: OCR_RUNAWAY it is a first-class, alertable, discoverable-from-persisted-state failure —
#: NOT silently accepted as fabricated content. `documents.quarantine_code` /
#: `doc_regions.quarantine_code` are plain `text` with no DB CHECK (migrations/0001), so
#: this needs NO migration; gates.REASON_CODES lists it for completeness.
OCR_NO_TEXT = "OCR_NO_TEXT"

#: Region-scope quarantine code for a page whose OCR transcription is NEAR-BLANK — page
#: furniture (a bare folio number, a roman numeral) rather than content (OI-121). Measured
#: 2026-07-27: exactly 2 of 1,403 live OCR pages are the class (``'iv'``, ``'4'``, ocr_conf
#: 0.9999) and they produced real canonical text, real chunks and real extractor input; the
#: next-smallest LEGITIMATE live page carries 21 alphanumeric characters, so the default
#: threshold separates the class with zero false positives on every live page. Like
#: OCR_RUNAWAY / OCR_NO_TEXT this is first-class and alertable, not silently accepted;
#: ``documents.quarantine_code`` / ``doc_regions.quarantine_code`` are plain ``text`` with no
#: DB CHECK (migrations/0001), so it needs NO migration.
OCR_NEAR_BLANK = "OCR_NEAR_BLANK"

#: Default for ``[ocr].near_blank_min_alnum``: a transcription with FEWER alphanumeric
#: characters than this is furniture. Read via the file's inline ``ocr_cfg.get`` idiom.
NEAR_BLANK_MIN_ALNUM_DEFAULT = 10

#: Cap on the discarded-text copies that land in UNBOUNDED sinks — the WARNING log line and
#: the ``doc_regions``/``audit_log`` region ``detail``. The near-blank measure counts only
#: ALPHANUMERIC characters, so a page of pure non-alphanumeric garbage (the OCR_RUNAWAY
#: overlap documented at the near-blank check) can be many KB long while scoring 0. The FULL
#: text always stays on the PageText artifact, which is where recovery reads it from; these
#: two copies exist for alerting, and an alert does not need multiple KB of box characters.
NEAR_BLANK_TEXT_MAX_CHARS = 500


def alnum_count(text: str) -> int:
    """Alphanumeric characters in ``text`` — the near-blank measure (OI-121). ``isalnum``
    is Unicode-aware, so Cyrillic page furniture counts exactly like Latin."""
    return sum(1 for ch in text if ch.isalnum())


def scrub_near_blank_text(text: str) -> str:
    """Make a discarded near-blank transcription safe to STORE (OI-121 + the PG-fatal NUL
    class).

    The text is captured in the page loop, BEFORE the OI-70 typography choke point — and
    that choke point (``normalize_pagetext``) normalizes ``markdown`` ONLY, so this field
    would otherwise be the one model-emitted string in the OCR path that reaches Postgres
    unnormalized. That matters because the value is re-read at the completing batch's commit
    and cast to ``jsonb`` inside ``apply_quarantine``'s audit ref: a single U+0000 raises
    ``UntranslatableCharacter``, rolling back the ENTIRE stage transaction (typography
    census, abstention rollup, region rows, normalize enqueue) — and since the text is
    durable on disk, every retry re-crashes it. A permanent stall for the document, in
    exactly the class recorded for the 2026-07-22 Probability_Review chunk INSERT. The
    near-blank path also structurally SELECTS junk transcriptions, i.e. the texts most
    likely to carry junk bytes.

    Uses ``km.ingest.typography``'s map (imported, never hand-copied — a second copy would
    drift): non-whitespace C0 controls map 1-for-1 to U+0020, so offsets and word
    segmentation survive and the text canonicalizes exactly as canon's would have.
    """
    return text.translate(CONTROL_TO_SPACE)


def clip_near_blank_text(text: str, limit: int = NEAR_BLANK_TEXT_MAX_CHARS) -> str:
    """First ``limit`` characters plus an explicit truncation marker naming the remainder.
    Identity for anything at or under the cap — the live class ('iv', '4') is unaffected."""
    if len(text) <= limit:
        return text
    return (
        f"{text[:limit]}…[+{len(text) - limit} chars truncated; full text on the PageText artifact]"
    )


#: Matches a WHOLE line that is exactly the sentinel (case-insensitive; tolerates a
#: `[NO TEXT]` / `[NOTEXT]` spelling and surrounding horizontal whitespace). MULTILINE so
#: `^`/`$` bind to line boundaries; it deliberately does NOT match the token mid-sentence
#: in prose (that is real content and must not be stripped).
_NO_TEXT_LINE_RE = re.compile(r"^[ \t]*\[NO[_ ]?TEXT\][ \t]*$", re.IGNORECASE | re.MULTILINE)

#: Collapse the 3+-newline runs left behind after removing an inline sentinel line.
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")


def apply_no_text_sentinel(markdown: str) -> tuple[str, str | None]:
    """Classify OCR output against the [NO_TEXT] abstention sentinel (OI-60). Pure.

    Returns ``(text_to_store, kind)`` where ``kind`` is:
      * ``"abstained"`` — the WHOLE page is the sentinel (one or more sentinel-only lines
        and nothing else): the page has no content. Stored markdown is ``""``.
      * ``"inline"`` — a standalone sentinel line appeared amid REAL text (a prompt-
        following failure, not an abstention): the sentinel line(s) are stripped, the real
        text is kept, and the page is NOT marked abstained (blanking it would destroy real
        content; keeping it would poison the chunk).
      * ``None`` — no whole-line sentinel (ordinary text, incl. prose that merely mentions
        the token mid-sentence): returned unchanged.

    BLOCKING amendment (1): a page whose entire output is MULTIPLE sentinel lines
    (`"[NO_TEXT]\\n\\n[NO_TEXT]"`) does not `fullmatch` the single-line regex, so it is
    caught by the "nothing survived the strip" rule below and correctly classed
    ``"abstained"``, never ``"inline"``.
    """
    stripped = markdown.strip()
    if not stripped:
        return markdown, None
    if _NO_TEXT_LINE_RE.fullmatch(stripped):
        return "", "abstained"
    if _NO_TEXT_LINE_RE.search(markdown):
        cleaned = _MULTI_NEWLINE_RE.sub("\n\n", _NO_TEXT_LINE_RE.sub("", markdown)).strip()
        if not cleaned:
            # The page was nothing but sentinel lines (interleaved with blank lines) — an
            # abstention, not an inline failure (BLOCKING amendment 1).
            return "", "abstained"
        return cleaned, "inline"
    return markdown, None


#: finish_reason values that mean the transcription is truncated/aborted, not complete.
_UNTRUSTWORTHY_FINISH = ("length", "repetition")
#: Emitter-side spelling normalisation for those values (review round 1, M2): the engine's
#: own loop-breaker class is written with the ``stop_reason`` spelling, whichever field it
#: arrived in.
_FINISH_REASON_NORMALISE = {"repetition": "repetition_detected"}


def _runaway_reason(result: OCRResult) -> str | None:
    """Untrustworthy-transcription signal on an ``OCRResult`` → reason, or None if trusted.

    Prefers the vLLM scheduler-side signal (which survives on ``OCRResult`` via
    ``llm._finish_signals`` even though the LiteLLM gateway rewrites finish_reason to
    "stop"), then falls back to the engine-agnostic client-side degeneration guard
    (``normalize.detect_degenerate``) — the durable backstop that survives a gateway/
    engine upgrade dropping ``provider_specific_fields``.

    **OI-178 (a): the incrementing-drift arm sits between them, and its position is the
    whole point.** Two of the fifteen image-confirmed runaway pages (session 24 §2 rows 3
    and 9) loop a fabricated block under a MUTATING counter — consecutive units differ, so
    the scheduler's n-gram breaker never fires and the zlib guard stays well above its
    floor. Both were stopped only by the decode cap and filed under ``"length"``, a reason
    a legitimately long page also earns. Running ``ocr_drift.detect`` BEFORE the
    ``finish_reason`` fallback replaces that uninformative label with
    ``"incrementing_drift"`` on exactly those pages; running it AFTER the scheduler's
    ``repetition_detected`` leaves every page the engine itself aborted classified as it
    always was, so this arm can only refine ``length``/``repetition``/``low-entropy`` or
    catch a page that escaped every existing signal — never re-label a scheduler abort.
    Thresholds are the module's code defaults (``km.toml`` is untouched by this build).

    OI-433 r1 (D-120) MAJOR-1 (a): both text arms read :func:`screen_text` — the model's emission as the legacy writer
    renders it — never the structured-table writer's expansion, so a correct grid table cannot be quarantined."""
    if result.stop_reason == "repetition_detected":
        return "repetition_detected"
    text = screen_text(result)
    try:
        drift = detect_incrementing_drift(text)
    except Exception:  # noqa: BLE001 - a diagnosis label may never fail a page
        logger.warning("ocr_drift.detect raised; page classified without it", exc_info=True)
        drift = None
    if drift is not None:
        return drift.reason
    if result.finish_reason in _UNTRUSTWORTHY_FINISH:
        # ONE spelling on disk: vLLM's native ``finish_reason = "repetition"`` (emitted by
        # ``llm._finish_signals`` when the loop-breaker abort arrives without a
        # ``stop_reason``) names the SAME class as ``stop_reason = "repetition_detected"``
        # above. Normalising here keeps ``PageText.ocr_runaway_reason``'s vocabulary
        # single-valued — the scorer's ``RUNAWAY_REASON_ALIASES`` stays a second reader for
        # historical artifacts, never the only one — and leaves ``"repetition"`` on disk
        # meaning exactly what the vocabulary says: ``detect_degenerate``'s character run.
        return _FINISH_REASON_NORMALISE.get(result.finish_reason, result.finish_reason)
    return detect_degenerate(text)


def screen_text(result: OCRResult) -> str:
    """The text the runaway screens read (OI-433 r1 MAJOR-1 (a)): ``result.screen_markdown`` when the dots route
    carried one (the structured-table writer changed the page), else ``result.markdown``. ``is not None``, never
    truthiness: a bare ``OCRResult`` (``dots_selection``, every km-ocr result) keeps reading its own ``markdown``."""
    if result.screen_markdown is not None:
        return result.screen_markdown
    return result.markdown or ""


#: OI-472. The closed vocabulary of ``PageText.hybrid_dots_selected``: the verdict on the
#: ``km-ocr`` read of a ``Picture`` reroute that made the selection rule take dots' text instead.
#: ONE enumeration site. Under the R-107-4 invention guard ``dots_selection`` returns ONLY
#: ``"kmocr_runaway"``; the other two stay in the closed set because PageTexts written by the
#: unguarded rule (session 106 branch) may carry them, and every reader must still accept them.
#: R-143-60 adds the last two, written ONLY by ``arabic_dots_selection`` (lever
#: ``[ocr].hybrid_picture_dots_select_arabic``): ``"kmocr_runaway_arabic"`` — an Arabic-script page whose km-ocr read
#: ran away and whose dots reading was taken WITHOUT the corroboration clause — and ``"kmocr_reversed"`` — a km-ocr
#: read that did not run away and reads letter-reversed under TC-FA-7's frozen bars. Distinct values, so the class is
#: countable in the ``documents.meta`` rollup and the audit rows without a second field.
#: R-147-64 (OI-868 route (a)) adds ``"arabic_picture_page"``, written ONLY by ``arabic_dots_selection`` with the
#: widening lever ``[ocr].hybrid_picture_dots_select_arabic_all`` on: an Arabic-script Picture reroute whose km-ocr read
#: found text and gave neither earlier reason. It is NOT a verdict on km-ocr's read (the read may be fine): the reason
#: is the page class the owner ruled dots' reading is preferred on.
DOTS_SELECTION_REASONS = (
    "kmocr_abstained",
    "kmocr_near_blank",
    "kmocr_runaway",
    "kmocr_runaway_arabic",
    "kmocr_reversed",
    "arabic_picture_page",
)

#: OI-472 / R-107-4 invention guard. dots' text is taken only when km-ocr's OWN read of the same
#: page (a second engine's reading of the same pixels) supports at least this share of dots'
#: distinct casefolded ``\w{3,}`` tokens. 0.5 is the RERUN-PLAN §3 pre-registered "recovers
#: content" bar (session 106), inherited — not fitted on the E-final offers
#: (eval/reports/session-107/ocrsel/PLAN.txt §3).
DOTS_SUPPORT_MIN = 0.5
#: ... over at least this many distinct tokens: a ratio over one or two items can only read
#: 0 / 0.5 / 1 and a single common word would decide it.
DOTS_SUPPORT_MIN_TOKENS = 3
_SUPPORT_TOKEN_RE = re.compile(r"\w{3,}")


def _support_tokens(text: str) -> set[str]:
    return {t.casefold() for t in _SUPPORT_TOKEN_RE.findall(text or "")}


def dots_token_support(dots_text: str, witness: str) -> float | None:
    r"""Share of ``dots_text``'s DISTINCT casefolded ``\w{3,}`` tokens that occur in ``witness``
    (km-ocr's read of the same page). ``None`` when dots' text has fewer than
    ``DOTS_SUPPORT_MIN_TOKENS`` distinct tokens (no ratio is read). Pure and deterministic,
    but both inputs are model emissions (a model-vs-model consistency check, not a truth test).

    ⚠ Known limitation: over UNSPACED Han text ``\w{3,}`` yields whole-run tokens, which match
    only when both engines break the run identically — a zh page is refused even when dots is
    right (the guard fails closed). No zh runaway reroute exists in the E-final evidence.
    """
    d = _support_tokens(dots_text)
    if len(d) < DOTS_SUPPORT_MIN_TOKENS:
        return None
    return len(d & _support_tokens(witness)) / len(d)


#: OI-472. The route value of a page whose canon text the selection rule took from dots. A
#: distinct value (not ``picture_reroute``) because every census that counts ``picture_reroute``
#: pages as "km-ocr text" (the OI-313 confidence census cells, the session-106 route census, the
#: W8-5 abstention census) must not silently count dots text and dots' confidence as km-ocr's.
DOTS_SELECTED_ROUTE = "dots_selected"

#: OI-472 lever. km.toml-only (``ocr.`` is not an admin-editable prefix). Code default OFF;
#: turning it on is the OWNER's act.
DOTS_SELECT_LEVER = "hybrid_picture_dots_select"


#: OI-433 (owner rulings R-118-33 "Build + demonstrate", R-142-125 "Build as ruled"): the dots STRUCTURED-TABLE
#: lever. On a ``dots`` route page, Table HTML is written by ``html_table_to_grid_gfm`` (every cell's text in every grid
#: position it covers, rowspan included) instead of ``html_table_to_gfm`` (which ignores rowspan, so a covered row's
#: cells slide one column left). It changes CANON BYTES of those pages only (a table with a row span; every other page
#: is byte-identical), so it is a minting lever: km.toml-only (``ocr.`` is not an admin-editable prefix), code default
#: OFF, a non-boolean refuses the OCR job. Scope: the ``dots`` route only — a Picture reroute's kept dots record (and
#: so an OI-472 ``dots_selected`` page) is untouched. Switching it on is the OWNER's act, after the real-page
#: demonstration at the second ingestion sitting; it changes only pages OCR'd after the restart.
DOTS_TABLES_LEVER = "dots_structured_tables"
DOTS_TABLES_DEFAULT: bool = False


def dots_tables_enabled(toml: dict) -> bool:
    """``[ocr].dots_structured_tables`` → bool. Absent ⇒ :data:`DOTS_TABLES_DEFAULT` (False). A non-boolean value
    RAISES (``"true"`` is truthy — the OI-438 lesson — so a string is never read as on)."""
    raw = (toml.get("ocr") or {}).get(DOTS_TABLES_LEVER, DOTS_TABLES_DEFAULT)
    if not isinstance(raw, bool):
        raise ValueError(
            f"[ocr].{DOTS_TABLES_LEVER} must be a TOML boolean (true/false), got {raw!r}"
        )
    return raw


def dots_route_render(elements: list[dict], toml: dict) -> DotsPageRender:
    """THE dots-route render (OI-433 r1 MINOR-7): a parsed dots layout array -> the canon markdown of a ``dots`` page,
    its screen render and its tables' guard decisions, under the km.toml lever ``[ocr].dots_structured_tables``.
    ``transcribe_page`` calls it, and so must any replay of the dots route — calling
    ``ocr_normalize.dots_json_to_markdown(els)`` directly would silently replay the LEGACY writer whatever the lever
    says. A bad lever value RAISES (``ValueError``) before anything is rendered. The Picture reroute's kept dots record
    is NOT this route (it stays the legacy render, as the lever's scope says)."""
    return render_dots_page(elements, table_grid=dots_tables_enabled(toml))


def dots_select_enabled(toml: dict) -> bool:
    """``[ocr].hybrid_picture_dots_select`` → bool. Absent ⇒ False. A non-boolean value RAISES
    (``"true"`` is truthy — the OI-438 lesson — so a string is never read as on)."""
    raw = (toml.get("ocr") or {}).get(DOTS_SELECT_LEVER, False)
    if not isinstance(raw, bool):
        raise ValueError(
            f"[ocr].{DOTS_SELECT_LEVER} must be a TOML boolean (true/false), got {raw!r}"
        )
    return raw


def dots_selection(
    *,
    kmocr_abstained: bool,
    kmocr_near_blank: bool,
    kmocr_runaway: bool,
    kmocr_text: str,
    dots_markdown: str | None,
    near_blank_min_alnum: int,
) -> tuple[str, str] | None:
    """OI-472's PRE-REGISTERED selection rule for a ``Picture`` reroute, with the R-107-4
    INVENTION GUARD. Pure; no model, no lever.

    Returns ``("kmocr_runaway", text)`` — take dots' ``text`` into canon — or ``None``: keep
    ``km-ocr``'s read, exactly as before.

    Dots is taken IFF ALL of:

    * the km-ocr read RAN AWAY (after the escalate-once retry) and did NOT abstain and is NOT
      near-blank. An abstained / near-blank page is exactly the page the OCR stage turns into a
      whole-page figure (``figures.ocr_page_figure``); a fire there would clear the flag, suppress
      that figure and DISPLACE the figure stage's later reading, which this stage cannot see. And
      an abstained read has no text to corroborate anything with. (E-final re-read, session 107:
      all three invented dots texts were on abstained pages.)
    * dots' text passes the SAME three checks as a km-ocr read, run by the same functions: the
      ``[NO_TEXT]`` classifier (an inline sentinel line is stripped), the
      ``near_blank_min_alnum`` floor, and ``_runaway_reason``'s text arms (``ocr_drift`` +
      ``detect_degenerate``). The scheduler arms cannot fire on dots here: a Picture reroute
      exists only after dots' body parsed as a complete JSON array.
    * km-ocr's own read of the page (``kmocr_text``, the post-escalation markdown) CORROBORATES
      it: ``dots_token_support(text, kmocr_text) >= DOTS_SUPPORT_MIN``.

    WHAT IS AND IS NOT MODEL-FREE (Fable r1 MAJOR-1). The first clause is the genuinely
    non-model half: it is a rule on the pipeline's own verdicts, and on the E-final evidence it
    alone stops every invented take (all were on abstained pages). The corroboration clause's
    MECHANISM is deterministic (a token intersection), but its WITNESS is itself a model
    emission — it is a model-vs-model consistency check, and on the evidence it measures how
    much of the page km-ocr covered before it looped, not whether dots' text is true: it has
    refused only real text so far. A passing text may still carry up to half its distinct
    tokens unsupported. The residual risk is an invention on a runaway page that km-ocr's read
    happens to cover, not only two engines agreeing on a misreading.
    """
    if not kmocr_runaway or kmocr_abstained or kmocr_near_blank:
        return None
    text, _refusal = dots_reading_screen(dots_markdown, near_blank_min_alnum)
    if text is None:
        return None
    support = dots_token_support(text, kmocr_text)
    if support is None or support < DOTS_SUPPORT_MIN:
        return None
    return "kmocr_runaway", text


def dots_reading_screen(
    dots_markdown: str | None, near_blank_min_alnum: int
) -> tuple[str | None, str | None]:
    """The three text checks a km-ocr read gets, run on dots' KEPT reading of a ``Picture`` reroute by the same
    functions: the ``[NO_TEXT]`` classifier (an inline sentinel line is stripped), the ``near_blank_min_alnum`` floor,
    and ``_runaway_reason``'s text arms (``ocr_drift`` + ``detect_degenerate``). These are the text screens a ``dots``
    route page passes through too: its result carries no finish / stop signal, so the same two text arms are all that
    ``transcribe_page_trusted`` reads on it. Pure.

    Returns ``(text, None)`` — the reading as it would enter canon — or ``(None, refusal)`` with the first failing
    check, one of ``"dots_absent"`` (no kept reading: not a picture reroute, or the layout reader could not render the
    array), ``"dots_abstained"`` (the sentinel, or no text element), ``"dots_near_blank"``, ``"dots_runaway"``.
    ONE definition for both selection rules (``dots_selection`` and ``arabic_dots_selection``)."""
    if dots_markdown is None:
        return None, "dots_absent"
    text, sentinel = apply_no_text_sentinel(dots_markdown)
    if sentinel == "abstained" or not text.strip():
        return None, "dots_abstained"
    if alnum_count(text) < near_blank_min_alnum:
        return None, "dots_near_blank"
    if _runaway_reason(OCRResult(markdown=text, conf=None)) is not None:
        return None, "dots_runaway"
    return text, None


#: R-143-60 (owner ruling, session 143; e-Smoke analysis Q2 and its Fable review). The lever of
#: :func:`arabic_dots_selection`. km.toml-only (``ocr.`` is not an admin-editable prefix); a strict TOML boolean (a
#: non-boolean REFUSES the OCR job before any model call); absent = OFF, and OFF is the exact pre-R-143-60 behaviour:
#: no check is run, nothing is recorded. Its OWN lever, independent of ``[ocr].hybrid_picture_dots_select``: it puts a
#: different text into canon on the pages it fires on (a minting lever), so it undoes apart from the OI-472 lever, and
#: the OI-472 rule's evidence and replays (which pin the corroboration guard) keep describing the OI-472 lever only.
#: ⚠ R-147-64: it does NOT undo alone while its widening :data:`DOTS_SELECT_ARABIC_ALL_LEVER` is on — that pair (this
#: off, the widening on) refuses EVERY OCR job (:func:`dots_select_arabic_all_enabled`); undo R-143-60 with BOTH off.
#: The rule acts only when an ACTIVE language registers the ``arabic`` text-layer check (``[languages].active`` carries
#: fa).
DOTS_SELECT_ARABIC_LEVER = "hybrid_picture_dots_select_arabic"
DOTS_SELECT_ARABIC_DEFAULT: bool = False

#: The text-layer check R-143-60 reuses (``km.ingest.text_layer.CHECKS`` key, registered by fa's ``LanguageSpec``).
ARABIC_CHECK = "arabic"

#: R-143-60 + R-147-64. The reasons ``arabic_dots_selection`` takes dots' reading for (members of
#: :data:`DOTS_SELECTION_REASONS`), in precedence order: a page that both ran away and reads reversed is a runaway; a
#: page that gives either R-143-60 reason keeps it with the widening lever on, so ``arabic_picture_page`` counts
#: exactly the pages only the R-147-64 widening takes.
ARABIC_SELECTION_REASONS = ("kmocr_runaway_arabic", "kmocr_reversed", "arabic_picture_page")

#: R-147-64 (owner, 2026-12-11; OI-868 route (a); REVIEW-OI868-ROUTE section 4 (a)). The WIDENING lever of
#: :func:`arabic_dots_selection`: with it on, dots' kept reading replaces km-ocr's on EVERY Arabic-script Picture reroute
#: whose km-ocr read found text (the reason ``arabic_picture_page``), not only on a km-ocr read that ran away or reads
#: letter-reversed (R-143-60's two reasons), when dots' reading passes the SAME screens. km.toml-only (``ocr.`` is not
#: an admin-editable prefix); a strict TOML boolean; absent = OFF = the exact R-143-60 behaviour. It widens R-143-60's
#: rule and acts nowhere else, so it is meaningless with that rule's lever off: that combination REFUSES the OCR job
#: before any model call (:func:`dots_select_arabic_all_enabled`). ⚠ BLAST RADIUS: the refusal fails EVERY OCR job of
#: EVERY language at stage start (a ValueError naming both levers: classed CHARGED, retried to ``[orchestrator]
#: max_attempts``, then failed); recovery = fix km.toml, the DEP.07 restart, then the owner's ``km jobs requeue
#: --apply``. Kept a refusal (loud on the first job, names the fix, writes no wrong canon) rather than an inert no-op
#: (REVIEW-FAROUTE-code section 3). Undo (a) alone by turning THIS lever off; undo R-143-60 by turning BOTH off. Its own
#: lever because it puts a different text into canon on the pages it fires on (a minting lever), like every sibling of
#: the hybrid route.
DOTS_SELECT_ARABIC_ALL_LEVER = "hybrid_picture_dots_select_arabic_all"
DOTS_SELECT_ARABIC_ALL_DEFAULT: bool = False

#: R-147-64. The reason of the widening (the last of :data:`ARABIC_SELECTION_REASONS`).
ARABIC_PICTURE_REASON = "arabic_picture_page"

#: R-143-60. Why a page the rule had a reason to act on kept km-ocr's read (the closed refusal vocabulary; the first
#: four are :func:`dots_reading_screen`'s). ``dots_not_arabic_script``: dots' reading is not Arabic-script dominant
#: (the page is outside the rule's scope, or dots missed the text km-ocr mirrored). ``dots_reversed``: dots' own
#: reading shows reversed-order evidence under the same frozen check (a mirrored text is never replaced by another).
#: ``dots_low_conf``: dots' confidence is below ``[ocr].conf_min`` — the OCR_CONF bar a ``dots`` page is held to.
ARABIC_REFUSALS = (
    "dots_absent",
    "dots_abstained",
    "dots_near_blank",
    "dots_runaway",
    "dots_not_arabic_script",
    "dots_reversed",
    "dots_low_conf",
)

#: TC-FA-7 verdict reasons that count as reversed-order evidence on DOTS' reading (it then never replaces km-ocr's):
#: the routed reading and the same evidence outside the judged population. ``reversed_uncorroborated`` (a mostly
#: forward text the lexicon corroborates) is not in it.
_DOTS_REVERSED_REASONS = frozenset({"reversed", "reversed_report_only"})


def dots_select_arabic_enabled(toml: dict) -> bool:
    """``[ocr].hybrid_picture_dots_select_arabic`` → bool. Absent ⇒ :data:`DOTS_SELECT_ARABIC_DEFAULT` (False). A
    non-boolean value RAISES (``"true"`` is truthy — the OI-438 lesson — so a string is never read as on)."""
    raw = (toml.get("ocr") or {}).get(DOTS_SELECT_ARABIC_LEVER, DOTS_SELECT_ARABIC_DEFAULT)
    if not isinstance(raw, bool):
        raise ValueError(
            f"[ocr].{DOTS_SELECT_ARABIC_LEVER} must be a TOML boolean (true/false), got {raw!r}"
        )
    return raw


def dots_select_arabic_all_enabled(toml: dict) -> bool:
    """``[ocr].hybrid_picture_dots_select_arabic_all`` → bool (R-147-64). Absent ⇒
    :data:`DOTS_SELECT_ARABIC_ALL_DEFAULT` (False). A non-boolean value RAISES (the OI-438 lesson), and so does ON
    while ``[ocr].hybrid_picture_dots_select_arabic`` is off: the lever widens THAT rule, so on its own it would be a
    switch that silently does nothing — a config that says one thing and runs another refuses loudly instead."""
    raw = (toml.get("ocr") or {}).get(DOTS_SELECT_ARABIC_ALL_LEVER, DOTS_SELECT_ARABIC_ALL_DEFAULT)
    if not isinstance(raw, bool):
        raise ValueError(
            f"[ocr].{DOTS_SELECT_ARABIC_ALL_LEVER} must be a TOML boolean (true/false), got {raw!r}"
        )
    if raw and not dots_select_arabic_enabled(toml):
        raise ValueError(
            f"[ocr].{DOTS_SELECT_ARABIC_ALL_LEVER} is on while [ocr].{DOTS_SELECT_ARABIC_LEVER} is off: it widens "
            "that rule (R-147-64 widens R-143-60) and acts nowhere else; turn both on, or this one off"
        )
    return raw


def letter_order_reading(
    text: str, active: frozenset[str]
) -> tuple[str, TextLayerEvidence, TextLayerVerdict] | None:
    """Production's frozen letter-order check (TC-FA-7, ``km.ingest.text_layer.check_text`` under
    ``FROZEN_THRESHOLDS``) on an OCR reading — the SAME call ``parse.page_route`` makes on a PDF text layer, bidi
    controls stripped first for the reason given there (OI-851 check C-a: canon never holds them, and a control inside
    a word would cut it). No new heuristic and no new bar. ``None`` for a text with no recorded Arabic-script finding
    and whenever no active language registers a check — so every non-Arabic page reads exactly as before.

    ⚠ The bars were calibrated on PDF text layers, never on OCR output (R-143-60 accepts that)."""
    return check_text(strip_bidi_controls(text), active)


def letter_order_record(
    reading: tuple[str, TextLayerEvidence, TextLayerVerdict] | None,
) -> dict | None:
    """The record of a letter-order reading: the check, its verdict and COUNTS (``gates.text_layer_counts``) — never
    text. ``None`` for no reading."""
    if reading is None:
        return None
    name, ev, v = reading
    return {"check": name, "verdict": v.reason, **text_layer_counts(ev)}


@dataclass(frozen=True)
class ArabicDotsDecision:
    """What :func:`arabic_dots_selection` decided for one ``Picture`` reroute page.

    ``reason`` — why the rule had something to decide (one of :data:`ARABIC_SELECTION_REASONS`); ``None`` = nothing
    to decide, the page is exactly what it was before the rule. ``text`` — dots' reading to take into canon; ``None``
    = km-ocr's read is kept. ``refusal`` — set iff ``reason`` is set and ``text`` is ``None`` (one of
    :data:`ARABIC_REFUSALS`). ``letter_order`` — the counts-only reading of km-ocr's read when the frozen check
    records one (:func:`letter_order_record`), whatever was decided."""

    reason: str | None = None
    text: str | None = None
    refusal: str | None = None
    letter_order: dict | None = None


def arabic_dots_selection(
    *,
    active: frozenset[str],
    kmocr_abstained: bool,
    kmocr_near_blank: bool,
    kmocr_runaway: bool,
    kmocr_text: str,
    dots_markdown: str | None,
    dots_conf: float | None,
    conf_min: float,
    near_blank_min_alnum: int,
    widen: bool = False,
) -> ArabicDotsDecision:
    """R-143-60 (+ R-147-64 with ``widen``): the Arabic-script selection rule for a ``Picture`` reroute. Pure; no
    model, no lever (``widen`` is the caller's reading of ``[ocr].hybrid_picture_dots_select_arabic_all``; default
    OFF, so a replay written before R-147-64 replays what it recorded).

    The e-Smoke finding (Q2): on Persian pages km-ocr looped on 3 of 9 reroutes and wrote letter-reversed words on 4
    of 9, and ``dots_selection`` refused dots' clean reading of all three loops because its witness is the very read
    that failed (supports 0.00 / 0.49 / 0.13 against 0.50). So on these pages the WITNESS is dropped: dots' reading
    is taken on its own screens, without km-ocr's failed read vouching for it.

    Dots' reading is taken IFF ALL of:

    * an active language registers the ``arabic`` text-layer check (else the rule is the identity);
    * the km-ocr read did NOT abstain and is NOT near-blank — those pages keep the whole-page figure route, exactly
      as under ``dots_selection`` (every invented dots text of the E-final evidence sat on an abstained page);
    * the page gives the rule a REASON, in this order: the km-ocr read RAN AWAY (the closed runaway vocabulary, after
      the escalate-once retry) on an Arabic-script page — the script read from dots' kept reading
      (``text_layer.arabic_dominant``), because a looped km-ocr read says nothing reliable about the page — reason
      ``"kmocr_runaway_arabic"``; or the km-ocr read is letter-reversed: :func:`letter_order_reading` ROUTES it
      (verdict ``reversed``: inside TC-FA-7's judged population, which makes km-ocr's own text Arabic-script dominant)
      — reason ``"kmocr_reversed"``. Reversed evidence outside the judged population (``reversed_report_only``, a
      Latin-dominant page with a mirrored header) is NOT a reason: the frozen check does not act on it, and neither
      does this rule; or, ONLY with ``widen`` (R-147-64, OI-868 route (a)), when neither reason above applies: the
      page is ARABIC-SCRIPT — dots' kept reading is Arabic-script dominant (``text_layer.arabic_dominant``, the same
      reading of the page's script the runaway reason uses; no page LANGUAGE exists at the OCR stage, langdetect runs
      later) — and km-ocr FOUND TEXT: its read carries at least ``near_blank_min_alnum`` alphanumerics. The flags above
      do not suffice for that: an exactly-empty km-ocr read with no sentinel is neither abstained nor near-blank (the
      page loop measures near-blank only on a non-empty read), and it is exactly R-107-4's page — km-ocr found nothing
      — which keeps today's route (dots invented text on 3 of 13 such pages). Reason ``"arabic_picture_page"``. A page
      outside this scope (dots reads it as Latin — an English page inside a Persian document, R-147-25 — or km-ocr
      found nothing) is the empty decision, never a refusal;
    * dots' reading passes the screens a ``dots`` page is held to: :func:`dots_reading_screen` (sentinel, near-blank
      floor, the runaway text arms), it is Arabic-script dominant, it shows no reversed-order evidence itself, and its
      confidence is not below ``conf_min`` (the OCR_CONF bar; a ``None`` confidence is exempt there and here). The
      SAME screens for all three reasons.

    Otherwise km-ocr's read is kept and everything downstream is what it was (a runaway stays OCR_RUNAWAY; a reversed
    read stays in canon and is RECORDED by the commit's letter-order rollup).

    ⚠ What this rule does not know: whether dots' reading is TRUE. The screens are shape checks; the R-107-4
    invention guard is deliberately not applied (R-143-60; R-147-64 sets it aside on every Arabic-script Picture
    reroute where km-ocr found text). Dots also omits text inside pictures, so a taken page can carry less text than
    km-ocr read: under ``widen`` km-ocr's extra text on a taken page is dropped (R-147-64 accepts it; the picture-crop
    follow-up (a+) is a separate, later build)."""
    if ARABIC_CHECK not in active_checks(active):
        return ArabicDotsDecision()
    if kmocr_abstained or kmocr_near_blank:
        return ArabicDotsDecision()
    reading = letter_order_reading(kmocr_text, active)
    record_ = letter_order_record(reading)
    reason: str | None = None
    if kmocr_runaway and arabic_dominant(dots_markdown or ""):
        reason = "kmocr_runaway_arabic"
    elif reading is not None and reading[2].route:
        reason = "kmocr_reversed"
    elif (
        widen
        and alnum_count(kmocr_text) >= near_blank_min_alnum
        and arabic_dominant(dots_markdown or "")
    ):
        # (a runaway read never lands here: with dots' reading Arabic-script dominant it is kmocr_runaway_arabic above)
        reason = ARABIC_PICTURE_REASON
    if reason is None:
        return ArabicDotsDecision(letter_order=record_)
    text, refusal = dots_reading_screen(dots_markdown, near_blank_min_alnum)
    if text is not None:
        dots_reading = letter_order_reading(text, active)
        if not arabic_dominant(text):
            refusal = "dots_not_arabic_script"
        elif dots_reading is not None and dots_reading[2].reason in _DOTS_REVERSED_REASONS:
            refusal = "dots_reversed"
        elif dots_conf is not None and dots_conf < conf_min:
            refusal = "dots_low_conf"
    if refusal is not None:
        return ArabicDotsDecision(reason=reason, refusal=refusal, letter_order=record_)
    return ArabicDotsDecision(reason=reason, text=text, letter_order=record_)


@dataclass(frozen=True)
class RerouteSelection:
    """What the two selection rules decided for one OCR page (:func:`picture_reroute_selection`).

    ``picked`` — ``(reason, text)``: take ``text`` (dots' reading) into canon and record ``reason`` (one of
    :data:`DOTS_SELECTION_REASONS`); ``None`` = the page keeps km-ocr's read. ``arabic`` — the R-143-60 decision
    when that rule was consulted (its lever on, a ``Picture`` reroute, the OI-472 rule did not take), else ``None``;
    it carries the refusal and the letter-order record even when nothing was taken."""

    picked: tuple[str, str] | None = None
    arabic: ArabicDotsDecision | None = None


def picture_reroute_selection(
    *,
    route: str | None,
    dots_select: bool,
    arabic_select: bool,
    active: frozenset[str],
    kmocr_abstained: bool,
    kmocr_near_blank: bool,
    kmocr_runaway: bool,
    kmocr_text: str,
    dots_markdown: str | None,
    dots_conf: float | None,
    conf_min: float,
    near_blank_min_alnum: int,
    arabic_all: bool = False,
) -> RerouteSelection:
    """THE selection decision of the OCR page loop, as a pure function: whose text a page carries into canon.

    Only a ``picture_reroute`` page is ever decided (every other route returns the empty selection: a ``dots`` page
    is dots' text already, a fallback or incumbent page has no dots reading to take). On such a page, in this order:

    1. ``dots_select`` (``[ocr].hybrid_picture_dots_select``): :func:`dots_selection`, the OI-472 rule with the
       R-107-4 invention guard — a runaway read that CORROBORATES dots' reading. Reason ``kmocr_runaway``.
    2. ``arabic_select`` (``[ocr].hybrid_picture_dots_select_arabic``), only when (1) did not take:
       :func:`arabic_dots_selection`, R-143-60's Arabic-script rule — reasons ``kmocr_runaway_arabic`` /
       ``kmocr_reversed``. Strictly AFTER (1), so a runaway page that rule takes keeps ``kmocr_runaway`` and the new
       reasons count exactly the pages only the new rule rescues. With ``arabic_all``
       (``[ocr].hybrid_picture_dots_select_arabic_all``, R-147-64) the same rule is WIDENED (its ``widen``): a third
       reason, ``arabic_picture_page``, after the two above, on every Arabic-script page where km-ocr found text.
       ``arabic_all`` without ``arabic_select`` consults nothing here (the OCR stage refuses that configuration before
       any model call: :func:`dots_select_arabic_all_enabled`). Default OFF, so a replay written before R-147-64
       replays what it recorded; a replay of a CURRENT setup must pass the lever as production reads it.

    ``ocr_document`` takes every page's selection from here, so a replay or an instrument that asks "would this page
    be taken, and why" must call THIS, never one rule alone and never a copy of the order."""
    if route != "picture_reroute":
        return RerouteSelection()
    picked: tuple[str, str] | None = None
    if dots_select:
        picked = dots_selection(
            kmocr_abstained=kmocr_abstained,
            kmocr_near_blank=kmocr_near_blank,
            kmocr_runaway=kmocr_runaway,
            kmocr_text=kmocr_text,
            dots_markdown=dots_markdown,
            near_blank_min_alnum=near_blank_min_alnum,
        )
    arabic: ArabicDotsDecision | None = None
    if picked is None and arabic_select:
        arabic = arabic_dots_selection(
            active=active,
            kmocr_abstained=kmocr_abstained,
            kmocr_near_blank=kmocr_near_blank,
            kmocr_runaway=kmocr_runaway,
            kmocr_text=kmocr_text,
            dots_markdown=dots_markdown,
            dots_conf=dots_conf,
            conf_min=conf_min,
            near_blank_min_alnum=near_blank_min_alnum,
            widen=arabic_all,
        )
        if arabic.reason is not None and arabic.text is not None:
            picked = (arabic.reason, arabic.text)
    return RerouteSelection(picked=picked, arabic=arabic)


def _runaway_outcome(pt: PageText) -> GateOutcome:
    """Region-scope OCR_RUNAWAY outcome for a flagged page — the ONE builder (OI-121
    residual).

    Both paths that record a runaway call this with a ``PageText``: the page loop (with the
    object it is about to write) and the completing batch's commit (with the object it read
    back from disk). One builder, one source shape ⇒ the two are byte-identical, so it does
    not matter which of them wins ``apply_quarantine``'s first-insert audit row.

    The three strings are scrubbed through the shared C0→space map for the same reason
    ``scrub_near_blank_text`` exists: this value is re-read FROM DISK and cast to ``jsonb``
    inside ``apply_quarantine``'s audit ref, where a single U+0000 raises
    ``UntranslatableCharacter`` and rolls the ENTIRE stage transaction back — on every
    retry, permanently, because the artifact is durable. These are provider/label strings
    rather than model prose, so the risk is small; the cost of closing it is one translate
    per flagged page. They are deliberately NOT clipped (unlike the near-blank text): a
    label is bounded by construction, and truncating a diagnosis loses meaning."""
    detail: dict[str, str | None] = {
        "reason": scrub_near_blank_text(pt.ocr_runaway_reason),
        "finish_reason": (
            scrub_near_blank_text(pt.ocr_runaway_finish_reason)
            if pt.ocr_runaway_finish_reason is not None
            else None
        ),
        "stop_reason": (
            scrub_near_blank_text(pt.ocr_runaway_stop_reason)
            if pt.ocr_runaway_stop_reason is not None
            else None
        ),
    }
    # Plan RUNAWAY R2 (Rev 2 MINOR-2): a km-ocr length cut the F6 screen stopped BEFORE any
    # escalation reads distinctly from "cut at 4096 and again at 8192". The key is ABSENT (never
    # null) on every other page, so every existing region detail stays byte-identical.
    if pt.ocr_escalation_screen is not None:
        detail["escalation_screen"] = scrub_near_blank_text(pt.ocr_escalation_screen)
    return GateOutcome(passed=False, code=OCR_RUNAWAY, pages=(pt.page, pt.page), detail=detail)


#: Plan RUNAWAY R2. Attempt-1 routes whose untrustworthy text came from km-ocr: the F6 retry asks
#: km-ocr ONLY and keeps attempt-1's dots record (frozen E-final: 15 of 15 such retries re-ran dots,
#: 0 of 15 changed the route — plan probe p08).
_KMOCR_RETRY_ROUTES = ("picture_reroute", "dots_fallback")


def _hybrid_record(result: OCRResult) -> dict[str, object]:
    """Every ``hybrid_*`` field of ``result`` — computed from the dataclass, so a field added later
    is carried automatically (plan RUNAWAY R2, Rev 2 NIT-5)."""
    return {
        f.name: getattr(result, f.name)
        for f in dataclass_fields(OCRResult)
        if f.name.startswith("hybrid_")
    }


def _escalation_screen(result: OCRResult, reason: str) -> str | None:
    """Plan RUNAWAY R2 (R-123-1): the F6 escalation screen — ``detect_degenerate``'s verdict on a
    result whose runaway LABEL is ``"length"``, else None. Keyed on the label, not on
    ``finish_reason``: a body the drift arm labels ``incrementing_drift`` escalates as before (the
    OI-178 recovery path), and every other reason — scheduler aborts included — escalates as before.
    Pure and importable, so an instrument that re-implements escalate-once adopts it in one line."""
    if reason != "length":
        return None
    # OI-433 r1 MAJOR-1 (a): the model's emission as the legacy writer renders it, never the grid's expansion
    return detect_degenerate(screen_text(result))


def transcribe_page(
    image_path: Path,
    ctx: StageContext,
    prompt: str,
    *,
    max_tokens: int | None = None,
    hybrid: HybridDecision | None = None,
    prior: OCRResult | None = None,
) -> OCRResult:
    """One page → raw OCRResult, via `km-ocr` only (default) or the config-gated
    dots→Qwen hybrid (OI-10). Never normalizes — the caller does.

    ``prior`` (plan RUNAWAY R2) is the FIRST attempt's result, passed ONLY by the F6 retry in
    ``transcribe_page_trusted`` (every other caller leaves it None and is unchanged). With the
    hybrid on, the retry re-runs ONLY the route that failed: on a ``picture_reroute`` /
    ``dots_fallback`` attempt the untrustworthy text came from km-ocr, so km-ocr alone is asked
    again and attempt-1's WHOLE dots record (every ``hybrid_*`` field) is kept; on a ``dots``
    attempt dots is asked again with its escalate-once DISABLED (no nested 8192 -> 16384), and a
    cut there falls back to km-ocr exactly as before.

    Forwards the runaway-loop controls from ``[ocr]``: ``repetition_detection`` (the
    vLLM scheduler-side loop breaker) and ``llm_read_timeout_s`` (the per-page HTTP read
    timeout, kept below the gateway's own so the gateway stays authoritative on a true
    hang). ``max_tokens`` defaults to ``[ocr].max_tokens`` but the retry-with-strategy
    path (``transcribe_page_trusted``) overrides it with ``[ocr].max_tokens_escalate``.
    The two runaway controls are passed ONLY when configured, so a caller whose config
    omits them (and an LLM stub without those kwargs) is unaffected."""
    ocr_cfg = ctx.config.toml.get("ocr", {})
    if max_tokens is None:
        max_tokens = int(ocr_cfg.get("max_tokens", 4096))
    temperature = float(ocr_cfg.get("temperature", 0.1))
    call_kwargs: dict = {"max_tokens": max_tokens, "temperature": temperature}
    repetition_detection = ocr_cfg.get("repetition_detection")
    if repetition_detection:
        call_kwargs["repetition_detection"] = repetition_detection
    read_timeout_s = ocr_cfg.get("llm_read_timeout_s")
    if read_timeout_s is not None:
        call_kwargs["read_timeout_s"] = float(read_timeout_s)

    # OI-438. ``hybrid`` is the job's ONE routing decision, taken in `ocr_document` before the
    # first page and passed down. A caller that passes none reads the lever itself — and
    # ``"auto"`` REFUSES there, because resolving it needs the dispatcher read this function
    # has no business making per page. (Before OI-438 the read was
    # ``not ocr_cfg.get("hybrid_enabled", False)``, in which the STRING "auto" is truthy: the
    # page would have taken the hybrid path with no presence check at all.)
    if hybrid is None:
        hybrid = resolve_static_hybrid(ctx.config.toml)
    prior_route = prior.hybrid_route if prior is not None else None
    if hybrid.hybrid_on and prior is not None and prior_route in _KMOCR_RETRY_ROUTES:
        return dc_replace(
            ctx.llm.ocr_page(image_path, prompt=prompt, **call_kwargs), **_hybrid_record(prior)
        )
    if not hybrid.hybrid_on:
        result = ctx.llm.ocr_page(image_path, prompt=prompt, **call_kwargs)
        # The mark is the whole point of `auto`: an incumbent page under a `false` lever is an
        # ordinary incumbent page and carries nothing, while an incumbent page under `auto` is
        # a RECORDED routing decision and must be countable per page, on disk, forever.
        return dc_replace(result, hybrid_route=DOTS_ABSENT_ROUTE) if hybrid.dots_absent else result

    dots_model = hybrid.dots_model
    try:
        dots = ctx.llm.ocr_page(
            image_path, prompt=DOTS_LAYOUT_PROMPT, model=dots_model, **call_kwargs
        )
    except httpx.HTTPStatusError as exc:
        if _is_hybrid_config_error(exc):
            raise OCRHybridConfigError(
                f"ocr.hybrid_enabled is true but the gateway rejected model "
                f"{dots_model!r} (HTTP {exc.response.status_code}). Serve/route "
                f"{dots_model!r} (and add it to the key's allowed_models) or set "
                "ocr.hybrid_enabled = false."
            ) from exc
        raise
    # Session 98 (W8-4 step 3, C0 rehearsal): a dense page's layout JSON — bboxes plus every
    # character of a Cyrillic reference list — overran ``[ocr].max_tokens`` (4096) and the
    # truncated body raised ``dots_layout_failed`` below, so the candidate paid a CONTENT
    # failure the incumbent never pays (its ``length`` cut is escalated ONCE by
    # ``transcribe_page_trusted``). Parity: a dots ``length`` cut is retried ONCE at
    # ``[ocr].hybrid_dots_max_tokens_escalate`` (default 16384). Measured on the served
    # ``dots-studio/dots.mocr``: a max_pixels page costs 14,417 prompt tokens, so 16384 output
    # fits the 32,768 window (14,417 + 16,384 = 30,801); a larger cap needs a larger serve.
    # A second ``length`` cut falls through to the parse and stays a content failure.
    dots_escalate = int(ocr_cfg.get("hybrid_dots_max_tokens_escalate", 16384))
    # Plan RUNAWAY R2: inside the F6 retry of a route-dots page the escalate-once is DISABLED.
    escalate_once = prior_route != "dots"
    dots_budget = int(call_kwargs["max_tokens"])
    if (
        escalate_once
        and dots.finish_reason == "length"
        and int(call_kwargs["max_tokens"]) < dots_escalate
    ):
        # Plan RUNAWAY R1 (R-123-1): SCREEN the cut body BEFORE the escalate-once. A degenerate cut
        # (detect_degenerate over the text the cut layout carries — never the drift arm, which
        # stays a label) is a loop, and a loop cut at 4096 loops on at 16384: skip the escalation
        # and fall back at once. No verdict -> today's escalation, unchanged.
        cut_screen = detect_degenerate(partial_dots_text(dots.markdown or ""))
        # Plan RUNAWAY R4: the capture lever (absent = off) writes the cut body AT THE CUT, after
        # the screen and the decision and BEFORE the escalation call.
        cap_sha, cap_page = cut_capture.page_key(image_path)
        cut_capture.capture_cut_body(
            ctx.config.toml,
            sha256=cap_sha,
            page=cap_page,
            call="dots",
            route="dots_layout",
            finish_reason=dots.finish_reason,
            budget=int(call_kwargs["max_tokens"]),
            screen=cut_screen,
            decision="fallback" if cut_screen is not None else "escalate",
            body=dots.markdown or "",
            reason="length",
        )
        if cut_screen is not None:
            return _hybrid_fallback(
                image_path,
                ctx,
                prompt,
                call_kwargs,
                dots,
                "dots_layout_degenerate",
                f"cut at max_tokens={int(call_kwargs['max_tokens'])}, screen {cut_screen}; "
                "escalate-once skipped",
                cut_screen=cut_screen,
            )
        logger.warning(
            "dots layout for %s cut at max_tokens=%d (finish_reason=length); retrying ONCE at %d",
            image_path.name,
            int(call_kwargs["max_tokens"]),
            dots_escalate,
        )
        dots_budget = dots_escalate
        dots = ctx.llm.ocr_page(
            image_path,
            prompt=DOTS_LAYOUT_PROMPT,
            model=dots_model,
            **{**call_kwargs, "max_tokens": dots_escalate},
        )
    if dots.stop_reason == "repetition_detected" or dots.finish_reason in _UNTRUSTWORTHY_FINISH:
        # OI-1336 (c): a loop the engine stopped, or a cut that is not (or was already) escalated
        cap_sha, cap_page = cut_capture.page_key(image_path)
        cut_capture.capture_cut_body(
            ctx.config.toml,
            sha256=cap_sha,
            page=cap_page,
            call="dots",
            route="dots_layout",
            finish_reason=dots.finish_reason,
            budget=dots_budget,
            screen=None,
            decision="fallback",
            body=dots.markdown or "",
            reason="length" if dots.finish_reason == "length" else "repetition_detected",
        )
    # Session 98 (W8-4 step 3, the hybrid1 claim arm): dots writes a code listing's own newlines
    # and tabs RAW inside the JSON string (`with torch.no_grad():\n`), which Python's strict
    # decoder refuses ("Invalid control character") — three identical attempts failed the OCR
    # job of a light-tier scan. `strict=False` admits control characters INSIDE strings and
    # nothing else; a truncated or non-array body still reaches the fallback below.
    #
    # OWNER DECISION (2026-09-19, W8-4 step 3): a dots CONTENT failure — a body that is not
    # parseable JSON, or is not the pinned layout array — FALLS BACK to the incumbent
    # `km-ocr` for this page instead of raising. Raising made the OCR job fail its
    # `max_attempts` and the whole document never reached extraction (the hybrid1 claim arm,
    # attempt 1), where the incumbent's own runaway merely quarantines the page's region and
    # the document continues. The fallback is UNCONDITIONAL when the hybrid is on (no lever)
    # and it is COUNTED and REPORTED: `hybrid_route`/`hybrid_fallback_reason` on the result →
    # the PageText artifact → one `ingest.ocr_hybrid_fallback` audit row per page +
    # `documents.meta.ocr_hybrid_fallback_pages`.
    #
    # ⚠ It is taken AFTER the escalate-once above has had its chance (a first `length` cut is
    # a budget problem, not a content failure), and it covers CONTENT ONLY: a transport error,
    # an `OCRHybridConfigError`, an `EngineNotServed` or any other `LLMError` still raises out
    # of here, because a fallback that swallowed an outage would silently turn a dead dots
    # engine into a whole corpus quietly transcribed by the incumbent.
    try:
        elements = load_dots_layout(dots.markdown)
    except json.JSONDecodeError as exc:
        return _hybrid_fallback(
            image_path, ctx, prompt, call_kwargs, dots, "dots_layout_failed", str(exc)
        )
    if not isinstance(elements, list):
        return _hybrid_fallback(
            image_path,
            ctx,
            prompt,
            call_kwargs,
            dots,
            "dots_layout_not_array",
            f"got {type(elements).__name__}",
        )
    # Fold F1 (round-1 MINOR 2): an array whose ELEMENTS the layout reader cannot read used to
    # escape here as an `AttributeError` — not a fallback — so the OCR job still failed three
    # times and a claim arm still voided, filed `unclassified` by `pilot.classify_error`. Two
    # shapes do it, both probed rather than read (`UNREADABLE_PAGES` in
    # `tests/unit/test_ocr_hybrid_fallback.py`): a non-dict element (`el.get` raises, on the
    # Picture scan below as well as inside `dots_json_to_markdown`) and a dict whose `text` is
    # neither a string nor None (`.strip()` raises). The shapes the reader ALREADY tolerates —
    # a missing/odd `bbox` or `category`, a missing or None `text`, an empty array — must keep
    # reading `dots`, so the guard is the RAISE, never a stricter schema of our own:
    # `TOLERATED_PAGES` pins that direction.
    non_dict = next((i for i, el in enumerate(elements) if not isinstance(el, dict)), None)
    if non_dict is not None:
        return _hybrid_fallback(
            image_path,
            ctx,
            prompt,
            call_kwargs,
            dots,
            "dots_layout_unreadable",
            f"element {non_dict} of {len(elements)} is {type(elements[non_dict]).__name__}, "
            "not a layout element",
        )
    if any(el.get("category") == "Picture" for el in elements):
        # D-IMPL-18: dots omits text inside figures (trained-in) but flags them
        # perfectly — route figure pages to Qwen.
        #
        # OI-472: dots' own reading of the page is KEPT on the result (it used to be dropped
        # here, lane R probe 02). Rendered ONCE, tolerant of the reader's raise set, with no
        # extra model call. It is a record: the page loop in `ocr_document` decides, by the
        # pre-registered rule in `dots_selection`, whether it ever reaches canon, and with
        # `[ocr].hybrid_picture_dots_select` off (the code default) it never does.
        try:
            dots_md: str | None = normalize_ocr_markdown(dots_json_to_markdown(elements))
        except (AttributeError, TypeError, ValueError, KeyError, IndexError):
            dots_md = None
        # OI-45 residual (1): the Picture boxes are KEPT too (a record; the page loop decides,
        # under `[figures].ocr_dots_picture`, whether they are cropped).
        return dc_replace(
            ctx.llm.ocr_page(image_path, prompt=prompt, **call_kwargs),
            hybrid_route="picture_reroute",
            hybrid_dots_markdown=dots_md,
            hybrid_dots_conf=dots.conf,
            hybrid_dots_pictures=tuple(
                el.get("bbox") for el in elements if el.get("category") == "Picture"
            ),
            hybrid_dots_extent=max_extent([el.get("bbox") for el in elements]),
        )
    # OI-433: the structured-table lever, read BEFORE the layout reader's try (review D-114 M1): a bad value must
    # REFUSE the job, never be swallowed by the reader's raise set into a km-ocr fallback.
    table_grid = dots_tables_enabled(ctx.config.toml)
    try:
        rendered = dots_route_render(elements, ctx.config.toml)
    except (AttributeError, TypeError, ValueError, KeyError, IndexError) as exc:
        # TYPE NAME ONLY, never `str(exc)`: the message can quote model text, and this detail
        # reaches a log line (the `degradations.exception_detail` wire-safety rule, T10-DA-1).
        return _hybrid_fallback(
            image_path,
            ctx,
            prompt,
            call_kwargs,
            dots,
            "dots_layout_unreadable",
            f"the layout reader raised {type(exc).__name__} over {len(elements)} element(s)",
        )
    markdown = rendered.markdown
    return OCRResult(
        markdown=markdown,
        conf=dots.conf,
        hybrid_route="dots",
        # OI-433 r1: the screen render rides ONLY when the grid changed the page's bytes; the counts only with the
        # lever on. Lever off: both None, so the result is field-for-field what it was before the build.
        screen_markdown=(
            rendered.screen_markdown
            if table_grid and rendered.screen_markdown != markdown
            else None
        ),
        dots_table_counts=tuple(sorted(rendered.table_counts.items())) if table_grid else None,
    )


#: The closed vocabulary of ``hybrid_fallback_reason``, weakest-cause first. ONE enumeration
#: site: ``PageText.hybrid_fallback_reason`` and ``OCRResult.hybrid_fallback_reason`` name these
#: values in prose and point here, and `tests/unit/test_ocr_hybrid_fallback.py` pins the tuple
#: AND that all four are reachable from `transcribe_page`.
#:
#: * ``dots_layout_failed`` — the body is not parseable JSON (a scheduler abort, a `length` cut
#:   surviving the escalate-once retry).
#: * ``dots_layout_not_array`` — parseable JSON that is not an array at all.
#: * ``dots_layout_unreadable`` — an ARRAY the layout reader cannot read (fold F1): a non-dict
#:   element, or an element whose shape raises inside ``dots_json_to_markdown``.
#: * ``dots_layout_degenerate`` — plan RUNAWAY R1 (R-123-1): a FIRST call cut at ``length`` whose
#:   text (``partial_dots_text``) ``detect_degenerate`` flags. The escalate-once is SKIPPED (a loop
#:   cut at 4096 loops on at 16384); the verdict rides ``hybrid_dots_cut_screen``. The body is
#:   unparseable either way, so the page falls back exactly as ``dots_layout_failed`` would.
HYBRID_FALLBACK_REASONS = (
    "dots_layout_failed",
    "dots_layout_not_array",
    "dots_layout_unreadable",
    "dots_layout_degenerate",
)


def _hybrid_fallback(
    image_path: Path,
    ctx: StageContext,
    prompt: str,
    call_kwargs: dict,
    dots: OCRResult,
    reason: str,
    detail: str,
    *,
    cut_screen: str | None = None,
) -> OCRResult:
    """The dots layout is unusable → transcribe this page with the incumbent `km-ocr`.

    The call is IDENTICAL to the `Picture` re-route's (same prompt, same `call_kwargs`), so
    the fallback page is transcribed exactly as the incumbent arm would have transcribed it;
    only the marks on the returned result differ. The dots call's own finish/stop signals
    ride along because the returned result is the incumbent's and cannot carry them.
    """
    logger.warning(
        "hybrid dots layout for %s unusable (%s: %s; dots finish_reason=%s stop_reason=%s) — "
        "FALLING BACK to the incumbent km-ocr for this page (owner decision 2026-09-19); "
        "recorded on the PageText, one ingest.ocr_hybrid_fallback audit row and the "
        "documents.meta rollup",
        image_path.name,
        reason,
        detail,
        dots.finish_reason,
        dots.stop_reason,
    )
    return dc_replace(
        ctx.llm.ocr_page(image_path, prompt=prompt, **call_kwargs),
        hybrid_route="dots_fallback",
        hybrid_fallback_reason=reason,
        hybrid_dots_finish_reason=dots.finish_reason,
        # a served stop TOKEN's id arrives as an int (dots: 151673) — the artifact field is
        # a string (session 99: the first int here voided claim-arm attempt 3)
        hybrid_dots_stop_reason=None if dots.stop_reason is None else str(dots.stop_reason),
        hybrid_dots_cut_screen=cut_screen,
    )


def _persist_ocr_conf_census(
    conn: Connection, doc_id: uuid.UUID, sha256: str, pageset: list[PageText]
) -> dict | None:
    """Write the CUT-FREE per-route × per-``source_type`` confidence census (OI-313 row 1).

    Mirrors :func:`_persist_ocr_hybrid_fallback` and :func:`_persist_hybrid_dots_absent` —
    same transaction, same COMPLETE on-disk page set, same carrier discipline — with the one
    difference the owner's ruling turns on: **this writes no threshold, reads no threshold and
    takes no action**. Owner ruling D-IMPL-307 D1 pinned NO cut and D2 ships the gate OFF on
    every route; the deliverable is the visibility, and this is it.

    Three carriers, deliberately unequal:

    * ``documents.meta.ocr_conf_census`` — the SOLE per-document carrier (plan §2.2), written
      whenever the document has at least one OCR page, in EVERY posture. It is what makes
      "the census was computed" a readable fact rather than an absence, and it is the
      idempotent one: a re-OCR overwrites it.
    * ONE ``km.audit_log`` row per document, on the batch that COMPLETES the page set. Like
      its neighbours these rows are EVENTS — a forced re-OCR that recomputes writes another —
      and the idempotent carrier is ``documents.meta``. A document with no OCR page writes
      nothing at all.
    * ``km.degradations`` — **written ONLY when at least one OCR page was UNCOMPUTABLE**. A
      ledger row means something degraded; one per ingested document would turn the ledger into
      a document counter and inflate every "degradations in 24 h" reading, which is the
      instrument corrupting the surface it was added to serve.

    ``source_type`` is read HERE rather than threaded from ``prepare``: the census is written
    in the completing batch's commit, which already holds the stage transaction, and a second
    connection in ``prepare`` would read a value that could have moved before the write. An
    unreadable ``source_type`` is not an error — it makes every OCR page of the document
    uncomputable, which is precisely the WARN branch, named by its own reason.

    Returns the census (``None`` for a document with no OCR page), so a caller or a test can
    assert on the same object that was written rather than re-deriving it.

    **Failure is LOUD, never silent** (round-1 review finding 7): all three writes ride the
    stage transaction, and ``record.record(..., conn=...)`` re-raises rather than swallowing, so
    a broken census fails the OCR job on every attempt instead of quietly writing nothing. That
    is the same posture its three siblings carry, and it is the deliberate trade: a census bug
    blocks OCR rather than producing a surface that reads OK while measuring nothing.
    """
    source_type = conn.execute(
        sqltext("SELECT source_type::text FROM km.documents WHERE doc_id = :d"), {"d": doc_id}
    ).scalar()
    payload = build_conf_census([pt.model_dump(mode="json") for pt in pageset], source_type)
    if payload is None:
        return None
    conn.execute(
        sqltext("UPDATE km.documents SET meta = meta || CAST(:patch AS jsonb) WHERE doc_id = :d"),
        {"patch": json.dumps({CENSUS_META_KEY: payload}), "d": doc_id},
    )
    # The audit row carries the SHAPE, never the page-by-page confidence list: the list is in
    # `documents.meta`, and duplicating it here would put the same numbers in two homes.
    cells = payload["cells"]
    unc = payload["uncomputable"]
    summary = {
        "doc_id": str(doc_id),
        "sha256": sha256,
        "source_type": source_type,
        "ocr_page_count": payload["ocr_page_count"],
        "page_count": payload["page_count"],
        "computed": payload["computed"],
        "uncomputable": unc["n"],
        "cells": {k: int(c["n"]) for k, c in sorted(cells.items())},
    }
    conn.execute(
        sqltext(
            "INSERT INTO km.audit_log (actor, action, ref) "
            "VALUES (:actor, :action, CAST(:ref AS jsonb))"
        ),
        {"actor": "ocr", "action": CENSUS_ACTION, "ref": json.dumps(summary)},
    )
    if unc["n"]:
        # The WARN branch, and the ONLY thing that writes a ledger row. `conn=` mode for the
        # same reason the neighbours use it: the question is *did this take EFFECT*, and a
        # rolled-back OCR commit transcribed nothing.
        record.record(
            CENSUS_ACTION,
            severity="warn",
            subject_type="document",
            subject_id=str(doc_id),
            # The page list is CAPPED here and nowhere else: `documents.meta` carries it in
            # full, and an unbounded jsonb array in a ledger row is how a telemetry table
            # acquires a document-sized payload. The cap discloses itself.
            detail={
                **summary,
                "reasons": unc["reasons"],
                "uncomputable_pages": unc["pages"][:_LEDGER_PAGE_LIST_CAP],
                "uncomputable_pages_truncated": len(unc["pages"]) > _LEDGER_PAGE_LIST_CAP,
            },
            conn=conn,
        )
    return payload


def _capture_runaway(
    image_path: Path,
    ctx: StageContext,
    result: OCRResult,
    reason: str,
    *,
    budget: int,
    screen: str | None,
    decision: str,
) -> None:
    """Keep one untrustworthy page read for reading (``km.ingest.cut_capture``; OI-1336 (c); lever-gated). ``call`` names
    the engine whose text it is. ``decision`` is this policy's: the selection rule may still take dots' reading."""
    cap_sha, cap_page = cut_capture.page_key(image_path)
    cut_capture.capture_cut_body(
        ctx.config.toml,
        sha256=cap_sha,
        page=cap_page,
        call="dotstext" if result.hybrid_route == "dots" else "kmocr",
        route=result.hybrid_route,
        finish_reason=result.finish_reason,
        budget=budget,
        screen=screen,
        decision=decision,
        body=result.markdown or "",
        reason=reason,
    )


def transcribe_page_trusted(
    image_path: Path, ctx: StageContext, prompt: str, *, hybrid: HybridDecision | None = None
) -> tuple[OCRResult, str | None]:
    """Transcribe one page under the F6 retry-with-strategy runaway policy.

    First attempt at ``[ocr].max_tokens``. If the result is UNTRUSTWORTHY (a
    ``repetition_detection`` abort, a ``length`` truncation, or a client-side
    degeneration hit — see ``_runaway_reason``), retry ONCE at
    ``[ocr].max_tokens_escalate``: a legitimately long page (measured up to ~1811
    tokens) then completes on ``finish_reason == "stop"`` and is ACCEPTED, while a true
    runaway aborts / re-truncates / re-degenerates and its region is quarantined
    OCR_RUNAWAY. The retry changes STRATEGY rather than merely repeating: the escalated
    ``max_tokens`` is a direct answer to a ``length`` cut, whereas a same-params retry
    would re-run the identical request and could only win by luck; for a
    ``repetition_detected`` / client-degeneration loop the escalation still fails, which
    correctly routes to quarantine. Never loops the retry.

    (An earlier version of this docstring justified the escalation with "a naive
    same-params retry would be futile — seed 0 + temp → identical output". That was
    FALSE and is corrected here, because a false premise in a load-bearing comment is how
    someone later deletes the escalation. **We send no seed on any request** — the only
    body fields are model / messages / max_tokens / temperature (+logprobs, +extra_body);
    see ``llm.LLMClient._chat``. vLLM V1's engine-level seed default of 0 seeds worker RNG
    ONCE at startup and that state advances across requests, so a temp-0.1 OCR retry is
    NOT bit-identical. And no seed should be added: (a) extraction runs temperature 0.0,
    where the sampler takes the greedy path and ignores a seed entirely; (b) the residual
    OI-69 non-determinism is GDN linear-attention batch non-invariance in the FORWARD
    pass, which no seed can touch (``batch_invariant`` aborts for ``GDN_ATTN``); (c) the
    extraction saturation store treats cross-pass variation as RECALL, not noise — session
    9 measured 2.53x over batch-1 recall; the session-55 re-measure reads 1.375x under the
    deployed config (D-IMPL-223), still a real gain — so pinning a seed would attack the
    exact mechanism that gain comes from. Here in OCR (temp 0.1) a seed is the one place it
    WOULD change behaviour, and in the wrong direction: it removes the retry variance the
    escalate-once strategy occasionally benefits from.)

    Returns ``(result_to_persist, runaway_reason | None)``. The ESCALATED result is
    always the one persisted — keeping best-effort text on disk holds the page-set
    completeness count whole (invariant #1) even when the region is quarantined
    (mirroring how a low-conf OCR page is still written and additionally region-gated)."""
    result = transcribe_page(image_path, ctx, prompt, hybrid=hybrid)
    reason = _runaway_reason(result)
    if reason is None:
        return result, None
    # Plan RUNAWAY R2 (R-123-1): a cut LABELLED ``length`` whose body detect_degenerate flags is a
    # loop; escalating it only buys a longer loop. It is NOT escalated: the FIRST result is the one
    # persisted, quarantined OCR_RUNAWAY with reason ``length`` unchanged, the verdict on its own
    # carrier (``ocr_escalation_screen`` -> the region detail's ``escalation_screen`` key).
    screen = _escalation_screen(result, reason)
    # Plan RUNAWAY R4: capture the FIRST read's body before any escalation (lever-gated).
    _capture_runaway(
        image_path,
        ctx,
        result,
        reason,
        budget=int(ctx.config.toml.get("ocr", {}).get("max_tokens", 4096)),
        screen=screen,
        decision="quarantine" if screen is not None else "escalate",
    )
    if screen is not None:
        logger.error(
            "OCR page %s cut at max_tokens with a degenerate body (%s): NOT escalated, "
            "quarantining its region OCR_RUNAWAY (plan RUNAWAY R2)",
            image_path.name,
            screen,
        )
        return dc_replace(result, ocr_escalation_screen=screen), reason
    escalate = int(ctx.config.toml.get("ocr", {}).get("max_tokens_escalate", 8192))
    logger.warning(
        "OCR page %s untrustworthy (%s); retrying ONCE at escalated max_tokens=%d "
        "(F6 retry-with-strategy)",
        image_path.name,
        reason,
        escalate,
    )
    # The escalated retry is a SECOND full 3-attempt _post chain. Without a beat here the
    # job's no-heartbeat window is ~2x the single worst case (measured 6006 s), which
    # exceeded stale_running_timeout_s and let requeue_stale reclaim a LIVE job — the
    # original then loses its fence (core.py:557) and the whole document is abandoned.
    # make_heartbeat is throttled to 60 s (core.py:597-619), so this call is nearly free.
    if ctx.heartbeat is not None:
        ctx.heartbeat()
    escalated = transcribe_page(
        image_path, ctx, prompt, max_tokens=escalate, hybrid=hybrid, prior=result
    )
    reason2 = _runaway_reason(escalated)
    if reason2 is None:
        return escalated, None
    _capture_runaway(
        image_path, ctx, escalated, reason2, budget=escalate, screen=None, decision="quarantine"
    )
    logger.error(
        "OCR page %s STILL untrustworthy after escalation (%s → %s): quarantining its "
        "region OCR_RUNAWAY (OI-29 alertable OCR failure)",
        image_path.name,
        reason,
        reason2,
    )
    return escalated, reason2


def _read_pageset(derived_dir, sha256: str) -> list[dict]:
    """PageText dicts (native + ocr) currently on disk, for gate_a."""
    return [pt.model_dump(mode="json") for pt in read_pagetexts(Path(derived_dir), sha256)]


def assemble_page_figures(
    page_text: PageText,
    pictures: tuple | list | None,
    extent: tuple[float, float] | None,
    figure_exporter: FigureExporter,
    *,
    dots_picture_on: bool,
    runaway: bool,
) -> PageText:
    """The page loop's FIGURE step for one transcribed page — the OI-45 crop route and the v1
    whole-page figure, in their ruled precedence. Extracted from ``ocr_document`` so the offline
    replay (``scripts/oi45/replay_dots_crops.py``) runs the SAME code over frozen boxes.

    ``page_text`` carries the page's final OCR-stage verdicts (abstained / near-blank, the OI-472
    selection already applied); ``pictures`` / ``extent`` are the dots Picture boxes and the
    layout's max extent (``None`` off the picture branch); ``runaway`` is the page's km-ocr
    runaway verdict AFTER the selection rule.
    """
    # OI-45 residual (1): the dots Picture boxes of this page (set only when its layout
    # carried a Picture — `transcribe_page`'s picture branch) are RECORDED on the artifact
    # whatever the lever says, and CROPPED into figures under `[figures].ocr_dots_picture`.
    # ORDER: after the abstention / near-blank / runaway verdicts and the OI-472 selection
    # (a `dots_selected` page is no longer runaway, and its canon text is dots' markdown,
    # which omits the Picture category — so its crops APPEND), and before the v1 harvest.
    flagged = page_text.ocr_abstained or page_text.ocr_near_blank
    crop_figures: list = []
    crop_blocks = ""
    if pictures is not None:
        dots_crop = ocr_dots_picture_figures(
            page_text.page,
            list(pictures),
            extent,
            figure_exporter,
            enabled=dots_picture_on,
            runaway=runaway,
            # FA-14 (Farsi DESIGN §2.1.3): an Arabic-script page reads its Picture boxes right
            # to left. The direction comes from the page's own text as it stands HERE (the
            # km-ocr read, or dots' selected text); an abstained or near-blank page has none
            # and reads ltr, the pre-FA order, as every Latin / Cyrillic / Han page does.
            direction=page_direction(page_text.markdown),
        )
        crop_figures = dots_crop.harvest.figures
        # OI-663 (R-122-35): below-size-floor drops COLLAPSE to one marker per (page,
        # kind) carrying a count, at the first drop's position (same write-time rule
        # parse's assemblies apply).
        crop_blocks = "\n\n".join(
            collapse_below_size_floor_blocks(
                [block for _key, block in sorted(dots_crop.harvest.blocks) if block]
            )
        )
        page_text = page_text.model_copy(
            update={
                "hybrid_dots_pictures": dots_crop.records,
                "hybrid_dots_canvas": dots_crop.canvas,
            }
        )
    if crop_figures and flagged:
        # R-109-5 (owner, O2 REVERSED): on an abstained / near-blank page the CROPS REPLACE
        # the whole-page figure. The page has no canon text of its own, so — exactly as the
        # v1 harvest below does — its markdown becomes the token block; v1 does not run.
        page_text = page_text.model_copy(update={"figures": crop_figures, "markdown": crop_blocks})
    else:
        if crop_blocks and not flagged:
            # A TEXT page (usable km-ocr read, or dots' selected text): tokens and markers
            # are APPENDED after the page text, blank-line separated, one per line.
            page_text = page_text.model_copy(
                update={
                    "figures": crop_figures,
                    "markdown": (
                        f"{page_text.markdown}\n\n{crop_blocks}"
                        if page_text.markdown
                        else crop_blocks
                    ),
                }
            )
        # A flagged page with ZERO crops writes NO block from the crop route (its drops ride
        # meta / audit / ledger — v1's fold-B1 rule: an abstained page's markdown stays empty)
        # and falls back to the whole-page figure below (OD-1 (a), the recommended reading of
        # R-109-5: "replace" with nothing to replace with never turns a recovered page into a
        # lost one).
        #
        # OI-45 / A8 (design §7, v1 scope): a picture-only scanned page — an abstention
        # or a near-blank transcription — becomes ONE whole-page figure, so the total,
        # silent loss on those pages turns into a captioned, embedded, transcribed figure.
        # Non-model and zero extra calls on an ordinary text scan: the trigger is a flag
        # already persisted on this artifact, and the bytes are the page render parse
        # already wrote. Every OCR'd page becoming a figure was REJECTED (it doubles
        # km-ocr load and duplicates the transcription into canon).
        #
        # ⚠ THE TOKEN IS THE PAGE'S MARKDOWN, and that half is what makes the route real
        # (round-1 fold B1). `PageText.figures` alone reaches NOTHING downstream:
        # `normalize.build_canonical` skips an empty page entirely (no segment) and derives
        # `meta.figures` by scanning canon for `[[FIGURE …]]` tokens, never from the field.
        #
        # ORDER: strictly AFTER the abstention/near-blank decision, so the near-blank alnum
        # test can never see the token it would itself have produced (a page could otherwise
        # oscillate between the two states on a rerun). The token is 94 characters
        # (session-107 OI-45 probe p03) against a 375-character bar, so the page stays LOW for
        # PARSE_COVERAGE and the doc-scope coverage gate reads exactly as it did before A8.
        harvest = ocr_page_figure(page_text, figure_exporter)
        blocks = "\n\n".join(block for _key, block in harvest.blocks if block)
        if blocks:
            page_text = page_text.model_copy(
                update={"figures": harvest.figures, "markdown": blocks}
            )
    return page_text


def fallback_read_lost(result: OCRResult, runaway: str | None, active: frozenset[str]) -> bool:
    """OI-1333: a dots FALLBACK page whose km-ocr read the commit would hide too (OCR_RUNAWAY, or OCR_REVERSED_TEXT).

    Both engines are sampled, so a page that looped once often reads whole when it is asked again. ``active`` is empty
    with the letter-order lever off, and no order is read."""
    if result.hybrid_route != "dots_fallback":
        return False
    reading = letter_order_reading(normalize_ocr_markdown(result.markdown or ""), active)
    return runaway is not None or (reading is not None and reading[2].route)


#: The render bytes one job may have waiting. A page that is asked for holds its render, encoded, until it is answered
#: (about four times the file while it is sent), and seven jobs share the workers' 16 GB.
FANOUT_RENDER_BYTES = 96 * 1024 * 1024


def page_fanout_width(ctx: StageContext, hybrid: HybridDecision, renders: Sequence[Path]) -> int:
    """OI-1335 (R-147-275): how many pages one job asks for side by side.

    The SUM of the stated caps of the OCR engines of this job (``load_dispatch``, no network read): a page is at one
    engine at a time, so that many pages fill both and never more than one job can use. Fewer when that many of the
    job's largest renders together exceed :data:`FANOUT_RENDER_BYTES`, but never less than one. It bounds nothing
    across workers; the dispatcher's admission does (every request queues at ``/acquire``). Without a dispatcher
    nothing admits, so the pages are read one after another."""
    if len(renders) <= 1 or not ctx.config.dispatch_url:
        return 1
    try:
        engines = load_dispatch(ctx.config).engines
    except ValueError as exc:
        # a malformed serve-arrangement record: the dispatcher too falls back to km.toml's caps
        logger.warning(
            "ocr: serve arrangement unreadable (%s); km.toml caps used", type(exc).__name__
        )
        engines = load_dispatch(ctx.config, arrangement=None).engines
    aliases = {"km-ocr", hybrid.dots_model} if hybrid.hybrid_on else {"km-ocr"}
    caps = sum(engines[a].cap for a in aliases if a in engines)
    sizes = sorted((f.stat().st_size for f in renders if f.exists()), reverse=True)
    too_many = next(
        (k for k, held in enumerate(accumulate(sizes)) if held > FANOUT_RENDER_BYTES), caps
    )
    return max(1, min(len(renders), caps, too_many))


def read_pages[R](
    pages: Sequence[int],
    read: Callable[[int], R],
    finish: Callable[[int, R], None],
    *,
    k: int,
    beat: Callable[[], None],
) -> None:
    """Run ``read(page)`` on up to ``k`` threads and ``finish(page, result)`` on THIS thread, in page order, as soon as
    every earlier page is finished.

    A failed page raises when its turn comes: the pages before it are finished, and so are the later ones already read
    (the retry asks only for what is missing). No later page is started."""
    waiting = deque(pages)
    done: dict[int, R | Exception] = {}
    failed: list[int] = []

    def one(page: int) -> None:
        if failed and page > min(failed):
            return
        try:
            done[page] = read(page)
        except Exception as exc:  # noqa: BLE001 — raised by `drain` in page order
            failed.append(page)
            done[page] = exc

    def drain() -> None:
        while waiting and waiting[0] in done:
            page = waiting.popleft()
            result = done.pop(page)
            if isinstance(result, Exception):
                for later in [p for p in waiting if p in done]:
                    kept = done.pop(later)
                    if isinstance(kept, Exception):
                        continue
                    try:
                        finish(later, kept)
                    except PassSupersededError:
                        raise  # the document is no longer this job's
                    except Exception as exc:  # noqa: BLE001 — the page's own error is the job's
                        logger.error("ocr page %d: not kept (%s)", later, type(exc).__name__)
                raise result
            finish(page, result)
        beat()

    run_fanout(pages, one, k=k, on_tick=drain, thread_name_prefix="km-ocr")


def ocr_document(
    sha256: str,
    payload: dict,
    ctx: StageContext,
    *,
    plane_get: object = None,
    publish: Publish = nullcontext,
) -> OcrPrep:
    """Prepare-side work: transcribe the payload's pages (skip-if-exists unless
    rerun), write PageText artifacts atomically, then evaluate the per-batch
    REGION-scope OCR_CONF proxy over the on-disk PageText set. The DOC-scope Gate A
    (coverage/encoding/garbled) is deferred to commit, where it runs ONCE over the
    COMPLETE page set — evaluating it per batch over a partial subset would spuriously
    whole-doc quarantine (final-review blocking fix)."""
    # De-duplicate defensively (review T8-R4): the pinned payload contract says
    # SORTED page lists, but a duplicated page number must never transcribe twice.
    pages = sorted({int(p) for p in payload.get("pages") or []})
    if not pages:
        raise ValueError("ocr payload must carry a non-empty sorted pages list (pinned contract)")
    force = "rerun" in payload
    # Plan pcov: the region-hold lever is validated at STAGE START, before any model call (the
    # decision itself is taken in commit, over the complete page set).
    region_lever(ctx.config.toml)
    derived = Path(ctx.derived_dir)
    prompt = load_ocr_prompt(ctx.config.toml)
    ocr_cfg = ctx.config.toml.get("ocr", {})
    near_blank_min_alnum = int(ocr_cfg.get("near_blank_min_alnum", NEAR_BLANK_MIN_ALNUM_DEFAULT))
    # OI-472: read (and validate) the selection lever ONCE, before any model call — a bad value
    # fails the job loudly instead of after a page's worth of plane time.
    dots_select = dots_select_enabled(ctx.config.toml)
    # R-143-60: the Arabic-script selection lever, read (and validated) BEFORE any model call too. With it on and an
    # active language registering the check, the frozen lexicon is loaded HERE: a lexicon whose bytes are not the
    # calibrated ones is a deploy defect (ConfigError) and must refuse the job now, not after a page of plane time.
    arabic_select = dots_select_arabic_enabled(ctx.config.toml)
    # R-147-64: the widening lever, read (and validated: a non-boolean, or ON with the lever above off, REFUSES) BEFORE
    # any model call. It needs nothing loaded beyond what the lever above loads (it acts only inside that rule).
    arabic_all = dots_select_arabic_all_enabled(ctx.config.toml)
    active_set: frozenset[str] = frozenset()
    if arabic_select:
        active_set = active_languages(ctx.config.toml)
        if ARABIC_CHECK in active_checks(active_set):
            load_lexicon()
    conf_min = _ocr_conf_min(ctx.config.toml)
    # OI-45 residual (1): read (and validated) BEFORE any model call, like the lever above.
    dots_picture_on = ocr_dots_picture_enabled(ctx.config.toml)
    # OI-334 side (A): the dots-route TeX -> glyph lever, read (and validated) BEFORE any model call.
    tex_glyph_on = tex_glyph.lever_enabled(ctx.config.toml)
    # OI-631: WHICH registered N1b rule the lever applies (km.toml-only `[ocr].dots_tex_glyph_rule`, absent => v1), read and
    # validated here too, so a bad value fails the job before any model call whatever the lever says.
    tex_glyph_rule = tex_glyph.rule_selected(ctx.config.toml)
    # OI-433: the structured-table lever, validated BEFORE any model call (transcribe_page reads it per dots page).
    table_grid_on = dots_tables_enabled(ctx.config.toml)
    # OI-433 r1 MINOR-6: this batch's structured-table record (lever on only; see OcrPrep.table_grid_pages).
    table_grid_pages: list[int] = []
    table_grid_counts: Counter[str] = Counter()
    # OI-438: the ONE routing decision of this job, taken BEFORE the first page and passed to
    # every transcription below. Under `true`/`false` it touches nothing; under `"auto"` it is
    # the two-read presence door (the dispatcher's declared engine set, then the ENGINE-REPORTED
    # weights root through km.common.serving). `plane_get` is the tests' injection seam for both
    # reads — production passes None. Plan OUTAGE Row 4: an outage of the door HOLDS (beating this
    # job's lease through its DispatchContext, the one run_job set on the job's client) up to
    # [dispatch].hold_s instead of failing the job on its first unanswered read.
    hybrid = resolve_hybrid(
        ctx.config.toml,
        dispatch_url=ctx.config.dispatch_url,
        base_url=ctx.config.llm_base_url,
        api_key=ctx.config.llm_api_key,
        get=plane_get,
        dctx=getattr(ctx.llm, "dispatch_ctx", None),
    )

    transcribed: list[int] = []
    skipped: list[int] = []
    # OI-60: pages this batch abstained on / carried an inline sentinel line. Warned per
    # page here (real-time walk log); the durable record is PageText.ocr_abstained on disk.
    abstained: list[int] = []
    sentinel_inline: list[int] = []
    # OI-121: pages this batch transcribed to page furniture (see near_blank_min_alnum).
    near_blank_pages: list[int] = []
    # OI-70: census typography hazards on the text that is about to be written (BEFORE the
    # write choke point normalizes it), accumulated across this batch's transcribed pages.
    typo_counter: Counter[str] = Counter()
    # Region-scope (page, page) OCR_RUNAWAY outcomes for pages whose transcription was
    # untrustworthy even after the escalated retry (F6). Collected per page here and
    # merged with the OCR_CONF region outcomes below; commit applies both via
    # apply_quarantine (idempotent, per-batch — same machinery as OCR_CONF). This list is
    # the PROMPT record only; the DURABLE one is PageText.ocr_runaway on disk, which the
    # completing batch's commit re-derives (OI-121 residual — a retried prepare skips every
    # page and therefore fills this list with nothing).
    runaway_outcomes: list[GateOutcome] = []
    # OI-121 residual: pages this batch flagged runaway (informational — the durable truth
    # is PageText.ocr_runaway on disk, which commit reads back).
    runaway_pages: list[int] = []
    # W8-4 instrumentation: pages this batch transcribed through the hybrid fallback leg.
    hybrid_fallback_pages: list[int] = []
    # OI-472 instrumentation: pages whose canon text the selection rule took from dots.
    dots_selected_pages: list[int] = []
    # R-143-60 instrumentation: the letter-order reading of the km-ocr read each Arabic-script take replaced.
    dots_selected_letter_order: dict[int, dict] = {}
    # OI-438 instrumentation: pages this batch transcribed on the incumbent because `auto`
    # found no certified dots engine. Informational, like every list above — the durable truth
    # is PageText.hybrid_route on disk, which commit reads back over the COMPLETE page set.
    dots_absent_pages: list[int] = []
    # OI-45: per-DOCUMENT figure exporter. Its per-page ordinal makes the OCR page
    # figure's path deterministic (`pages/<sha>/<NNNN>-f01.png`) across batches and
    # across a crash-resume, so re-running a page overwrites its own file.
    figure_exporter = FigureExporter(sha256, derived, ctx.config.toml)
    if not force:  # crash-resume: already transcribed (review P-4)
        skipped = [pno for pno in pages if _ocr_read_exists(derived, sha256, pno)]
    todo = sorted(set(pages) - set(skipped))
    renders = {pno: derived / "pages" / sha256 / f"{pno:04d}.png" for pno in todo}
    k = page_fanout_width(ctx, hybrid, list(renders.values()))
    # the lease heartbeat opens a DB connection, so only this thread may beat (km.common.fanout)
    page_ctx = ctx if k <= 1 else dc_replace(ctx, heartbeat=lambda: None)
    logger.info("ocr %s: %d page(s) to read, %d side by side", sha256, len(todo), k)

    def read_page(pno: int) -> tuple[OCRResult, str | None]:
        image = renders[pno]
        if not image.exists():
            raise FileNotFoundError(
                f"page render missing for OCR: {image} (parse writes it — Task 7)"
            )
        first = transcribe_page_trusted(image, page_ctx, prompt, hybrid=hybrid)
        if not fallback_read_lost(*first, active_set):
            return first
        logger.warning(
            "ocr %s page %d: neither engine gave a usable reading (dots layout: %s; km-ocr's read %s); "
            "reading the page ONCE more before it is held (OI-1333)",
            sha256,
            pno,
            first[0].hybrid_fallback_reason,
            first[1] or "letter-reversed",
        )
        page_ctx.heartbeat()
        second = transcribe_page_trusted(image, page_ctx, prompt, hybrid=hybrid)
        # a held page never gives way to a blank one, nor to a loop no dots text can replace
        text, _ = apply_no_text_sentinel(normalize_ocr_markdown(second[0].markdown or ""))
        blank = alnum_count(text) < near_blank_min_alnum
        looped = second[1] is not None and not second[0].hybrid_dots_markdown
        return first if blank or looped or fallback_read_lost(*second, active_set) else second

    def finish_page(pno: int, read: tuple[OCRResult, str | None]) -> None:
        result, runaway_reason = read
        if result.conf is None:
            # gates.gate_a EXEMPTS None-conf pages from the OCR_CONF sub-check;
            # without this warning a serving stack that stops returning logprobs
            # would silently disable the whole gate (review T8-R3).
            logger.warning(
                "OCR page %s/%04d returned no logprobs (ocr_conf=None): the page "
                "is EXEMPT from the Gate-A OCR_CONF check — verify the serving "
                "stack still returns logprobs (D-IMPL-15 confidence proxy).",
                sha256,
                pno,
            )
        markdown = normalize_ocr_markdown(result.markdown or "")
        # OI-60: route the [NO_TEXT] abstention sentinel to an EMPTY page (which
        # build_canonical skips — no segment, no chunk, no embedding, no extractor input)
        # instead of storing 9 fabricated chars as canonical text. normalize_ocr_markdown
        # ran first, so a wrapping code fence is already stripped before we match.
        markdown, sentinel = apply_no_text_sentinel(markdown)
        if sentinel == "abstained":
            abstained.append(pno)
            logger.warning(
                "ocr %s page %d: model emitted the %s abstention sentinel — writing an "
                "EMPTY PageText and recording a region-scope %s (OI-60; alertable, not "
                "silently fabricated). The completing batch persists the durable record.",
                sha256,
                pno,
                NO_TEXT_SENTINEL,
                OCR_NO_TEXT,
            )
        elif sentinel == "inline":
            sentinel_inline.append(pno)
            logger.warning(
                "ocr %s page %d: a standalone %s line appeared INSIDE real page text — "
                "stripped the sentinel line(s), kept the text. This is a prompt-following "
                "failure, NOT an abstention (OI-60); recorded on the PageText.",
                sha256,
                pno,
                NO_TEXT_SENTINEL,
            )
        # OI-70: measure hazards BEFORE write_pagetext normalizes them away (order: the
        # Wave-2 normalize_ocr_markdown ran first so de-LaTeX cannot re-introduce anything;
        # the typography strip happens last, inside the write choke point).
        typo_counter.update(typography_stats(markdown))
        # OI-121: page furniture (a bare folio number / roman numeral) transcribed at high
        # confidence is REAL canon poison — it produced canonical text, chunks and extractor
        # input on the walk. Route it to the same empty+recorded path as an OI-60 abstention.
        #
        # ORDER, both halves load-bearing:
        #   * AFTER apply_no_text_sentinel — an abstained page already has empty markdown
        #     (falsy) and an "inline" page is real text by the classifier's own definition,
        #     so abstention WINS and no page is counted in two failure classes.
        #   * AFTER the OI-70 census — that census measures what the MODEL EMITTED for every
        #     transcribed page, which is upstream of this drop policy. Blanking first would
        #     silently zero the hazard counts (and only the counts: `pages_scanned` would
        #     still tick), quietly under-reporting the prevalence the choke-point fix exists
        #     to defend against. The discarded text is kept on the artifact, so censusing it
        #     is also consistent with the fact that we did not actually throw it away.
        #
        # DELIBERATE OVERLAP WITH OCR_RUNAWAY (review, session 16). The guard is only
        # `markdown and sentinel is None`, so a runaway page whose escalated best-effort
        # output is non-alphanumeric garbage (thousands of box/pipe characters — alnum 0)
        # is flagged near-blank TOO and gets two region rows (OCR_RUNAWAY + OCR_NEAR_BLANK).
        # That is wanted, and it narrows transcribe_page_trusted's "best-effort text kept on
        # disk" rationale rather than contradicting it: the text is still kept (on
        # `ocr_near_blank_text`, recoverable), it is simply kept OUT of canon — which is the
        # whole point of not letting a runaway's garbage become chunks and extractor input.
        # The cost of the overlap is copy SIZE, which `clip_near_blank_text` bounds in the
        # commit-side region detail. OI-1188 G2 (D-1696): the log line below names the page
        # (sha + page) and the discarded text's LENGTH, never the text: the journal sits
        # outside every personal store and no purge reaches it (the text stays recoverable on
        # `ocr_near_blank_text` and in the region detail, both inside the document's plane).
        near_blank = False
        near_blank_text = ""
        if markdown and sentinel is None:
            alnum = alnum_count(markdown)
            if alnum < near_blank_min_alnum:
                near_blank = True
                # Scrubbed at CAPTURE: this string bypasses the write choke point (which
                # normalizes `markdown` only) and is later cast to jsonb — see
                # scrub_near_blank_text for why an unscrubbed U+0000 here is a poison pill.
                near_blank_text = scrub_near_blank_text(markdown)
                near_blank_pages.append(pno)
                logger.warning(
                    "ocr %s page %d: near-blank transcription (%d alnum chars — page "
                    "furniture, OI-121): writing an EMPTY PageText and recording a "
                    "region-scope %s instead of poisoning canon. Discarded text: %d chars "
                    "(kept on the region detail, never logged)",
                    sha256,
                    pno,
                    alnum,
                    OCR_NEAR_BLANK,
                    len(near_blank_text),
                )
                markdown = ""
        # OI-472 + R-143-60 (+ R-147-64 widening): the selection rules, each lever-gated (code default OFF). Taken
        # strictly AFTER all three km-ocr verdicts exist (abstained / near-blank above, runaway from the
        # escalate-once wrapper) and BEFORE the PageText and the whole-page figure harvest, so a
        # selected page: carries exactly ONE text (dots', in `markdown`); has its three flags
        # describe THAT text (False — no OCR_NO_TEXT / OCR_NEAR_BLANK / OCR_RUNAWAY region may
        # hide it, and `ocr_page_figure` does not add a whole-page figure that would transcribe
        # the same page a second time); carries dots' confidence; and records the km-ocr verdict
        # in `hybrid_dots_selected` under its own route value.
        conf = result.conf
        route = result.hybrid_route
        selected_reason: str | None = None
        selected_runaway_reason: str | None = None
        if (dots_select or arabic_select) and result.hybrid_route == "picture_reroute":
            kmocr_verdict = (
                "kmocr_abstained"
                if sentinel == "abstained"
                else "kmocr_near_blank"
                if near_blank
                else "kmocr_runaway"
                if runaway_reason is not None
                else None
            )
            # BOTH selection rules, in their one production order (OI-472's corroborated rule, then R-143-60's
            # Arabic-script rule) — `picture_reroute_selection`, the function an offline replay calls too.
            selection = picture_reroute_selection(
                route=result.hybrid_route,
                dots_select=dots_select,
                arabic_select=arabic_select,
                active=active_set,
                kmocr_abstained=sentinel == "abstained",
                kmocr_near_blank=near_blank,
                kmocr_runaway=runaway_reason is not None,
                # the OI-472 witness: km-ocr's own post-escalation read ("" once abstained/near-blank)
                kmocr_text=markdown,
                dots_markdown=result.hybrid_dots_markdown,
                dots_conf=result.hybrid_dots_conf,
                conf_min=conf_min,
                near_blank_min_alnum=near_blank_min_alnum,
                arabic_all=arabic_all,
            )
            picked = selection.picked
            arabic = selection.arabic
            if picked is None and arabic is not None and arabic.reason == ARABIC_PICTURE_REASON:
                # R-147-64: a REFUSAL is visible, never silent. km-ocr's read is NOT called unusable here (the
                # widening acts on a read that may be fine). Counts only, never text.
                order = arabic.letter_order or {}
                logger.warning(
                    "ocr %s page %d: Arabic-script Picture reroute (%s; letter-order verdict %s, reversed rate %s, "
                    "lexicon hit rate %s) — km-ocr-dots' text NOT taken under [ocr].%s (R-147-64): %s; the page "
                    "keeps km-ocr's read",
                    sha256,
                    pno,
                    arabic.reason,
                    order.get("verdict", "none"),
                    order.get("reversed_rate", "n/a"),
                    order.get("lexicon_hit_rate", "n/a"),
                    DOTS_SELECT_ARABIC_ALL_LEVER,
                    arabic.refusal,
                )
            elif picked is None and arabic is not None and arabic.reason is not None:
                # A REFUSAL is visible, never silent (the R-107-4 rule). Counts only, never text.
                order = arabic.letter_order or {}
                logger.warning(
                    "ocr %s page %d: km-ocr read unusable on an Arabic-script Picture reroute (%s%s; "
                    "letter-order verdict %s, reversed rate %s, lexicon hit rate %s) — km-ocr-dots' "
                    "text NOT taken under [ocr].%s (R-143-60): %s; the page keeps km-ocr's read",
                    sha256,
                    pno,
                    arabic.reason,
                    f": {runaway_reason}" if runaway_reason is not None else "",
                    order.get("verdict", "none"),
                    order.get("reversed_rate", "n/a"),
                    order.get("lexicon_hit_rate", "n/a"),
                    DOTS_SELECT_ARABIC_LEVER,
                    arabic.refusal,
                )
            if (
                picked is None
                and dots_select
                and kmocr_verdict is not None
                and result.hybrid_dots_markdown
            ):
                # R-107-4: a REFUSAL is visible, never silent (the reading stays a record on the
                # PageText either way). One line per page; the support value is the guard's own.
                dots_text, _ = apply_no_text_sentinel(result.hybrid_dots_markdown)
                support = dots_token_support(dots_text, markdown)
                logger.warning(
                    "ocr %s page %d: km-ocr read unusable on a Picture reroute (%s) — "
                    "km-ocr-dots' text NOT taken under [ocr].%s (OI-472 invention guard: "
                    "runaway-only, km-ocr support %s / min %.2f over >= %d tokens)",
                    sha256,
                    pno,
                    kmocr_verdict,
                    DOTS_SELECT_LEVER,
                    "n/a" if support is None else f"{support:.2f}",
                    DOTS_SUPPORT_MIN,
                    DOTS_SUPPORT_MIN_TOKENS,
                )
            if picked is not None:
                kmocr_alnum = alnum_count(markdown)
                selected_reason, markdown = picked
                if selected_reason == ARABIC_PICTURE_REASON:
                    # R-147-64: km-ocr's read was NOT failed; its text is dropped. The log names both sizes (counts).
                    order = (arabic.letter_order if arabic is not None else None) or {}
                    logger.warning(
                        "ocr %s page %d: Arabic-script Picture reroute (%s; letter-order verdict %s, reversed rate "
                        "%s, lexicon hit rate %s) — canon text TAKEN FROM km-ocr-dots (%d alnum) on its own screens "
                        "in place of km-ocr's read (%d alnum, dropped), under [ocr].%s (R-147-64); recorded on the "
                        "PageText, the documents.meta rollup and one audit row",
                        sha256,
                        pno,
                        selected_reason,
                        order.get("verdict", "none"),
                        order.get("reversed_rate", "n/a"),
                        order.get("lexicon_hit_rate", "n/a"),
                        alnum_count(markdown),
                        kmocr_alnum,
                        DOTS_SELECT_ARABIC_ALL_LEVER,
                    )
                    if arabic is not None and arabic.letter_order is not None:
                        dots_selected_letter_order[pno] = arabic.letter_order
                elif selected_reason in ARABIC_SELECTION_REASONS:
                    order = (arabic.letter_order if arabic is not None else None) or {}
                    logger.warning(
                        "ocr %s page %d: km-ocr read unusable on an Arabic-script Picture reroute (%s%s; "
                        "letter-order verdict %s, reversed rate %s, lexicon hit rate %s) — canon text "
                        "TAKEN FROM km-ocr-dots (%d alnum) on its own screens, WITHOUT km-ocr's read "
                        "vouching for it, under [ocr].%s (R-143-60); recorded on the PageText, the "
                        "documents.meta rollup and one audit row",
                        sha256,
                        pno,
                        selected_reason,
                        f": {runaway_reason}" if runaway_reason is not None else "",
                        order.get("verdict", "none"),
                        order.get("reversed_rate", "n/a"),
                        order.get("lexicon_hit_rate", "n/a"),
                        alnum_count(markdown),
                        DOTS_SELECT_ARABIC_LEVER,
                    )
                    if arabic is not None and arabic.letter_order is not None:
                        dots_selected_letter_order[pno] = arabic.letter_order
                else:
                    logger.warning(
                        "ocr %s page %d: km-ocr read unusable on a Picture reroute (%s%s) — canon "
                        "text TAKEN FROM km-ocr-dots (%d alnum) under [ocr].%s (OI-472); recorded on "
                        "the PageText, the documents.meta rollup and one audit row",
                        sha256,
                        pno,
                        selected_reason,
                        f": {runaway_reason}" if selected_reason == "kmocr_runaway" else "",
                        alnum_count(markdown),
                        DOTS_SELECT_LEVER,
                    )
                # Both rules fire only on a read that neither abstained nor went near-blank
                # (dots_selection: runaway only; arabic_dots_selection: runaway or letter-reversed, or, widened
                # by R-147-64, a read with text), so there is no abstained / near-blank entry to undo here — only
                # the runaway verdict, which moves to its side field (None on a `kmocr_reversed` /
                # `arabic_picture_page` take).
                selected_runaway_reason = runaway_reason
                sentinel = None
                near_blank = False
                near_blank_text = ""
                runaway_reason = None
                conf = result.hybrid_dots_conf
                route = DOTS_SELECTED_ROUTE
                dots_selected_pages.append(pno)
        # OI-121 residual: the runaway verdict is PERSISTED on the artifact, not merely
        # carried in memory to commit. `prepare` writes this file BEFORE the commit
        # transaction, and an orchestrator retry re-runs `prepare`, which SKIPs every page
        # that already has one — so a retried batch's in-memory runaway list is empty and
        # the region row used to be lost silently (the whole hole). A forced rerun that
        # comes back clean overwrites the artifact with the flag False, so a stale marker
        # cannot outlive the condition. `markdown` keeps the best-effort text either way.
        page_text = PageText(
            page=pno,
            source="ocr",
            markdown=markdown,
            ocr_conf=conf,
            ocr_abstained=(sentinel == "abstained"),
            ocr_sentinel_inline=(sentinel == "inline"),
            ocr_near_blank=near_blank,
            ocr_near_blank_text=near_blank_text,
            ocr_runaway=runaway_reason is not None,
            ocr_runaway_reason=runaway_reason or "",
            ocr_runaway_finish_reason=result.finish_reason if runaway_reason else None,
            ocr_runaway_stop_reason=result.stop_reason if runaway_reason else None,
            # W8-4 (owner decision 2026-09-19): which hybrid leg transcribed this page, and
            # — on a fallback — why. Persisted here so the record survives a crash-resume
            # (a retried batch SKIPs this page and carries nothing in memory), exactly as
            # the runaway quartet above is. `None` on the incumbent-only path.
            hybrid_route=route,
            hybrid_fallback_reason=result.hybrid_fallback_reason,
            hybrid_dots_finish_reason=result.hybrid_dots_finish_reason,
            hybrid_dots_stop_reason=result.hybrid_dots_stop_reason,
            # OI-472: dots' own reading on a picture reroute — a record beside the canon text.
            hybrid_dots_markdown=result.hybrid_dots_markdown,
            hybrid_dots_selected=selected_reason,
            hybrid_dots_selected_runaway_reason=selected_runaway_reason,
            # Plan RUNAWAY R1 / R2: the two screen verdicts (None-excluded on disk).
            hybrid_dots_cut_screen=result.hybrid_dots_cut_screen,
            ocr_escalation_screen=result.ocr_escalation_screen,
        )
        # OI-334 side (A) (R-122-12 "at the dots-OCR source"; plan oi334 Row 3): on a `dots` route page, render the
        # TeX the layout prompt asked for into the glyphs the extractor quotes — N1b, applied EXACTLY ONCE (the page
        # carries the rule's sha as its marker; the rule is not idempotent) and AFTER typography, the order the
        # offline leg of record measured. ORDER here: after every km-ocr verdict and the OI-472 selection (a
        # `dots_selected` page is out of scope), after the OI-70 census (it measures what the model EMITTED), and
        # before the figure step and the PageText write. Every other route is untouched inside the function.
        if tex_glyph_on:
            page_text = tex_glyph.apply_to_pagetext(page_text, tex_glyph_rule)
        with publish():
            page_text = assemble_page_figures(
                page_text,
                result.hybrid_dots_pictures,
                result.hybrid_dots_extent,
                figure_exporter,
                dots_picture_on=dots_picture_on,
                runaway=runaway_reason is not None,
            )
            write_pagetext(derived, sha256, page_text)
        transcribed.append(pno)
        if page_text.hybrid_route == "dots_fallback":
            hybrid_fallback_pages.append(pno)
        if page_text.hybrid_route == DOTS_ABSENT_ROUTE:
            dots_absent_pages.append(pno)
        if result.screen_markdown is not None:
            table_grid_pages.append(pno)
        table_grid_counts.update(dict(result.dots_table_counts or ()))
        if runaway_reason is not None:
            # The escalated retry did NOT rescue this page — flag its region as a
            # first-class, alertable OCR failure (OI-29). The (best-effort) text is
            # still on disk above so the page-completeness count stays whole; the
            # region quarantine drops its chunks out of retrieval in commit.
            #
            # This per-batch application is KEPT alongside the commit-side derivation
            # (both idempotent, both built by `_runaway_outcome` from the same PageText).
            # It is what records the region for a document whose page set NEVER completes
            # — a permanently failing sibling batch means the completing commit never runs
            # — so removing it would trade one silent loss for another. It is not what
            # makes the record durable: the commit-side derivation is.
            runaway_pages.append(pno)
            runaway_outcomes.append(_runaway_outcome(page_text))
        # OI-54 progress leg: at walk scale (~712 pages ≈ 7.7h) this is the ONLY
        # forward-motion signal in the log between claim and commit — one page can
        # legitimately take up to a minute, and without a line here that minute is
        # indistinguishable from a wedged call.
        logger.info(
            "ocr %s: page %d transcribed (%d/%d done, %d skipped)",
            sha256,
            pno,
            len(transcribed) + len(skipped),
            len(pages),
            len(skipped),
        )

    read_pages(todo, read_page, finish_page, k=k, beat=ctx.heartbeat)

    # Region-scope (OCR_CONF) outcomes only — see OcrPrep.outcomes. Doc-scope is
    # evaluated in commit over the complete set.
    region_outcomes = [
        o
        for o in gate_a(
            # a re-read judges its own pages only: the others' files may still be the pass before's
            [p for p in _read_pageset(derived, sha256) if not force or p["page"] in pages],
            ctx.config.toml,
        )
        if o.pages is not None
    ]
    # OI-70 instrumentation. A batch that transcribed at least one page carries a
    # pages_scanned denominator + any hazard counts; a batch that transcribed nothing
    # (all crash-resume skips) carries {} and drives no meta UPDATE in commit. The INFO
    # line is UNCONDITIONAL (even when clean) so the walk journal distinguishes "measured
    # clean" from "stale worker never ran this code" — that is the whole point of the marker.
    typography: dict[str, int] = {}
    if transcribed:
        typography = {"pages_scanned": len(transcribed), **dict(typo_counter)}
    logger.info("ocr doc=%s typography: %s", sha256, dict(typo_counter) or "clean")
    return OcrPrep(
        sha256=sha256,
        transcribed=transcribed,
        skipped=skipped,
        outcomes=region_outcomes + runaway_outcomes,
        abstained=abstained,
        sentinel_inline=sentinel_inline,
        near_blank=near_blank_pages,
        runaway=runaway_pages,
        hybrid_fallback=hybrid_fallback_pages,
        dots_selected=dots_selected_pages,
        dots_selected_letter_order=dots_selected_letter_order,
        dots_absent=hybrid.dots_absent,
        dots_absent_reason=hybrid.reason,
        dots_absent_detail=hybrid.detail() if hybrid.dots_absent else {},
        dots_absent_pages=dots_absent_pages,
        typography=typography,
        table_grid_on=table_grid_on,
        table_grid_pages=table_grid_pages,
        table_grid_counts=dict(sorted(table_grid_counts.items())),
    )


def _load_sha256(doc_id: uuid.UUID) -> str:
    """Short-connection documents-row read (prepare phase; no writes)."""
    from km.common.db import get_engine

    with get_engine().connect() as conn:
        return conn.execute(
            sqltext("SELECT sha256 FROM km.documents WHERE doc_id = :d"), {"d": doc_id}
        ).scalar_one()


def _normalize_ready(
    conn: Connection,
    doc_id: uuid.UUID,
    derived_dir,
    sha256: str,
    *,
    delivered: Iterable[int] = (),
    rerun: int | None = None,
) -> bool:
    """OCR→normalize page-completeness gate (OI-34; invariant #1, PROVENANCE-CRITICAL).

    True only when the COMPLETE page set has been transcribed:
    ``count(pagetexts on disk) >= documents.page_count``. The OCR-page enqueue is
    batched (parse.py, ≤DEDUPE_BATCH_CAP pages/job) so a >294-page scan can't overflow
    the ``jobs_dedupe_uniq`` btree tuple; several ocr batch jobs for one doc then run
    concurrently (SELECT ... FOR UPDATE SKIP LOCKED). Each writes its PageText artifacts
    atomically in ``prepare`` (on disk, BEFORE this commit txn), then calls this in
    ``commit`` to decide whether it is the batch that completed the set.

    RACE-SAFETY. Two independent guarantees combine:
      * ``SELECT page_count ... FOR UPDATE`` locks the documents row, so concurrent ocr
        commits for the SAME doc make their count-and-decide atomically, one at a time —
        no two commits interleave their read of the page-set against a shifting snapshot.
      * The batch whose ``prepare`` finishes LAST (wall-clock) has, by then, every ocr
        page AND every parse-time native page on disk (page_count = native + ocr pages,
        a partition); its commit therefore observes ``count == page_count`` and enqueues
        normalize. So at least one batch always fires it — normalize is never lost.
    If several late batches both observe the complete set they each enqueue, but the
    ``normalize`` job's (stage, doc_id, payload) dedupe collapses them to exactly one
    queued job — so the outcome is exactly-once regardless of interleaving.

    ``page_count`` is NULL only for non-paginated formats (DOCX/TXT/HTML/…), which never
    OCR; treat NULL as "ungated" (True) so those docs' direct parse→normalize path is
    unaffected.

    A RE-READ document has every page's file of the pass before, so the count alone is no proof: the pages parse sent to
    OCR stand in ``documents.meta.ocr_pending`` and each batch of the SAME pass takes off what it ``delivered``. While one
    is left (its batch failed or still runs) the document waits. A document parsed before the key existed has none.
    """
    page_count, pending = conn.execute(
        sqltext(
            "SELECT page_count, meta->'ocr_pending' FROM km.documents WHERE doc_id = :d FOR UPDATE"
        ),
        {"d": doc_id},
    ).one()
    if pending is not None:
        left = set(pending["pages"]) - set(delivered)
        if pending["pages"]:
            set_ocr_pending(conn, doc_id, sorted(left), rerun)
        if left:
            return False
    if page_count is None:
        return True
    return count_pagetexts(derived_dir, sha256) >= int(page_count)


def _ocr_read_exists(derived: Path, sha256: str, pno: int) -> bool:
    """A page file that OCR wrote: a native one of an earlier parse is no transcription to resume from."""
    path = pagetext_path(derived, sha256, pno)
    return path.exists() and json.loads(path.read_text(encoding="utf-8")).get("source") == "ocr"


def _persist_typography(conn: Connection, doc_id: uuid.UUID, typography: dict[str, int]) -> None:
    """Accumulate a batch's typography census into ``documents.meta.typography_ocr`` (OI-70).

    ONE self-referential statement: ``meta.typography_ocr`` becomes its current value merged
    with, for each key, ``coalesce(existing,0) + delta``. Postgres evaluates the RHS against
    the pre-update row under the row lock, so concurrent same-doc ocr batches sum atomically
    (the two-batch integration test pins SUM-not-overwrite). No-op when empty (a batch that
    transcribed nothing). documents.meta is jsonb NOT NULL DEFAULT '{}', so no migration.

    Known measurement skews (recorded in the D-IMPL entry): a forced rerun re-counts a page
    (double-count); a crash after prepare but before commit loses that batch's counts (visible
    as a ``pages_scanned`` deficit vs the doc's OCR page count).
    """
    if not typography:
        return
    params: dict[str, object] = {"d": doc_id}
    pairs: list[str] = []
    for i, (key, delta) in enumerate(sorted(typography.items())):
        kp, vp = f"k{i}", f"v{i}"
        params[kp] = key
        params[vp] = int(delta)
        pairs.append(
            f"CAST(:{kp} AS text), "
            f"coalesce((meta->'typography_ocr'->>CAST(:{kp} AS text))::int, 0) + CAST(:{vp} AS int)"
        )
    conn.execute(
        sqltext(
            "UPDATE km.documents SET meta = jsonb_set(meta, '{typography_ocr}', "
            "coalesce(meta->'typography_ocr', '{}'::jsonb) || jsonb_build_object("
            + ", ".join(pairs)
            + ")) WHERE doc_id = :d"
        ),
        params,
    )


def _persist_ocr_abstention(
    conn: Connection, doc_id: uuid.UUID, pageset: list[PageText]
) -> tuple[list[int], list[int]]:
    """Write the whole-doc [NO_TEXT] abstention rollup into ``documents.meta`` (OI-60).

    Called ONLY in the completing batch's commit, with the COMPLETE on-disk page set
    (``read_pagetexts``) — so batching cannot truncate the counts and a crash-resume that
    re-runs commit sees the same persisted truth (``PageText.ocr_abstained`` survives on
    disk). ``documents.meta`` is jsonb NOT NULL DEFAULT '{}', so ``meta || patch`` is safe
    and needs no migration. Placed BEFORE the doc-scope Gate A early return so a doc that
    then whole-doc quarantines still carries the marker.

    Returns ``(abstained_pages, inline_pages)`` for the caller's region loop. No-op (and no
    UPDATE) when neither list is non-empty.
    """
    abstained = sorted(pt.page for pt in pageset if pt.ocr_abstained)
    inline = sorted(pt.page for pt in pageset if pt.ocr_sentinel_inline)
    if not abstained and not inline:
        return abstained, inline
    page_count = len(pageset)
    patch = {
        "ocr_abstention": {
            "pages": abstained,
            "count": len(abstained),
            "inline_sentinel_pages": inline,
            "ocr_page_count": sum(1 for pt in pageset if pt.source == "ocr"),
            "page_count": page_count,
            "fraction": round(len(abstained) / page_count, 4) if page_count else 0.0,
        }
    }
    conn.execute(
        sqltext("UPDATE km.documents SET meta = meta || CAST(:patch AS jsonb) WHERE doc_id = :d"),
        {"patch": json.dumps(patch), "d": doc_id},
    )
    return abstained, inline


def _persist_ocr_near_blank(
    conn: Connection, doc_id: uuid.UUID, pageset: list[PageText]
) -> list[PageText]:
    """Write the whole-doc near-blank rollup into ``documents.meta`` (OI-121).

    Mirrors :func:`_persist_ocr_abstention` exactly, for the same reasons: called ONLY in
    the completing batch's commit, over the COMPLETE on-disk page set, so batching cannot
    truncate the counts and a crash-resume that re-runs commit sees the same persisted truth
    (``PageText.ocr_near_blank`` survives on disk). Placed BEFORE the doc-scope Gate A early
    return so a doc that then whole-doc quarantines still carries the marker.

    Returns the flagged PageTexts (page order) for the caller's region loop — the PageText
    itself, not just the page number, because each region row's ``detail`` records that
    page's DISCARDED transcription. No-op (and no UPDATE) when nothing is flagged.
    """
    flagged = sorted((pt for pt in pageset if pt.ocr_near_blank), key=lambda pt: pt.page)
    if not flagged:
        return flagged
    page_count = len(pageset)
    patch = {
        "ocr_near_blank": {
            "pages": [pt.page for pt in flagged],
            "count": len(flagged),
            "ocr_page_count": sum(1 for pt in pageset if pt.source == "ocr"),
            "page_count": page_count,
            "fraction": round(len(flagged) / page_count, 4) if page_count else 0.0,
        }
    }
    conn.execute(
        sqltext("UPDATE km.documents SET meta = meta || CAST(:patch AS jsonb) WHERE doc_id = :d"),
        {"patch": json.dumps(patch), "d": doc_id},
    )
    return flagged


def _persist_ocr_runaway(
    conn: Connection, doc_id: uuid.UUID, pageset: list[PageText]
) -> list[PageText]:
    """Write the whole-doc runaway rollup into ``documents.meta`` (OI-121 residual).

    Mirrors :func:`_persist_ocr_near_blank` exactly, for the same reasons: called ONLY in
    the completing batch's commit, over the COMPLETE on-disk page set, so batching cannot
    truncate the counts and a crash-resume that re-runs commit sees the same persisted
    truth (``PageText.ocr_runaway`` survives on disk). Placed BEFORE the doc-scope Gate A
    early return so a doc that then whole-doc quarantines still carries the marker.

    Adds one key the other two rollups have no analogue for: ``reasons``, a histogram of
    ``ocr_runaway_reason`` over the flagged pages. A scheduler-side ``repetition_detected``
    abort and a client-side ``low-entropy`` degeneration are different failures with
    different fixes (engine controls vs. prompt/model), and the doc-level view is where
    that mix is worth seeing without joining the per-page audit rows.

    Returns the flagged PageTexts (page order) for the caller's region loop — the PageText
    itself, not just the page number, because each region row's ``detail`` is built from
    that page's persisted diagnosis. No-op (and no UPDATE) when nothing is flagged.

    RESCUE PATH (review note, session 19): a page whose runaway flag later clears (a forced
    rerun transcribing clean) clears only the ARTIFACT — an already-applied ``doc_regions``
    row and a stale ``meta.ocr_runaway`` rollup are NOT retracted here. That is the same
    convention as near-blank/abstain: recovery goes through the standard reset paths
    (re-identify / reextract teardown), and quarantine release is a human-adjudicated
    concern, never an automatic side effect of a clean re-read.
    """
    flagged = sorted((pt for pt in pageset if pt.ocr_runaway), key=lambda pt: pt.page)
    if not flagged:
        return flagged
    page_count = len(pageset)
    patch = {
        "ocr_runaway": {
            "pages": [pt.page for pt in flagged],
            "count": len(flagged),
            "reasons": dict(Counter(pt.ocr_runaway_reason for pt in flagged)),
            "ocr_page_count": sum(1 for pt in pageset if pt.source == "ocr"),
            "page_count": page_count,
            "fraction": round(len(flagged) / page_count, 4) if page_count else 0.0,
        }
    }
    conn.execute(
        sqltext("UPDATE km.documents SET meta = meta || CAST(:patch AS jsonb) WHERE doc_id = :d"),
        {"patch": json.dumps(patch), "d": doc_id},
    )
    return flagged


#: The audit action for a hybrid page that fell back to the incumbent, and — fold F2 — the
#: DEGRADATION CLASS id as well. ONE spelling, so a single grep finds the emitter, the ledger
#: class, the tests and the bake-off reader (the `figures.DROP_ACTION` precedent).
#:
#: A fallback IS a recovery: the page is transcribed by the certified incumbent exactly as the
#: incumbent arm would have transcribed it, so nothing downstream is weaker for it and nothing
#: is hidden from retrieval. What the class buys is the OPERATOR SURFACE the first round of this
#: lane did not have (round-1 MAJOR 1 (ii)): the fallback is unconditional and unbounded, so a
#: dots serve emitting an unusable body on every page would be transcribed 100 % by the
#: incumbent with nothing on a surface anyone watches. WARN, never a kill switch.
HYBRID_FALLBACK_ACTION = "ingest.ocr_hybrid_fallback"

#: OI-313 row 1. How many uncomputable page numbers the LEDGER row's detail carries. The
#: un-truncated list is on ``documents.meta.ocr_conf_census``; this cap keeps a telemetry row
#: from growing with the document, and the row says when it bit.
_LEDGER_PAGE_LIST_CAP = 50


def _persist_ocr_hybrid_fallback(
    conn: Connection, doc_id: uuid.UUID, sha256: str, pageset: list[PageText]
) -> list[PageText]:
    """Write the hybrid-fallback rollup + one audit row per fallen-back page (W8-4).

    Mirrors :func:`_persist_ocr_runaway` — called ONLY in the completing batch's commit, over
    the COMPLETE on-disk page set, so batching cannot truncate the count and a crash-resume
    that re-runs commit sees the same persisted truth (``PageText.hybrid_route`` survives on
    disk). ``documents.meta`` is jsonb NOT NULL DEFAULT '{}', so ``meta || patch`` needs no
    migration. Placed BEFORE the doc-scope Gate A early return so a doc that then whole-doc
    quarantines still carries the record.

    The audit rows ride the CALLER'S transaction (the orchestrator's one-transaction-per-stage
    guarantee): a rolled-back commit leaves no orphan row, and a committed one cannot have lost
    its accounting. Like ``figures.record_drops``, the rows are EVENTS — a forced re-OCR that
    falls back again writes them again; the idempotent carrier is ``documents.meta``.

    Returns the flagged PageTexts (page order). No-op (no UPDATE, no rows) when nothing fell
    back, which is every document on the incumbent arm and every clean hybrid document.

    Fold F2 adds the THIRD carrier: one throttled ``km.degradations`` row per document, in
    ``conn=`` mode for the same reason the audit rows ride this transaction — the question it
    answers is *did this take EFFECT*, and a rolled-back OCR commit transcribed nothing. The
    per-class throttle (300 s, per process) means a rendered ledger COUNT is a lower bound, which
    every surface discloses; the un-throttled per-document count is ``documents.meta``.
    """
    flagged = sorted(
        (pt for pt in pageset if pt.hybrid_route == "dots_fallback"), key=lambda pt: pt.page
    )
    if not flagged:
        return flagged
    page_count = len(pageset)
    patch = {
        "ocr_hybrid_fallback_pages": {
            "pages": [pt.page for pt in flagged],
            "count": len(flagged),
            "reasons": dict(Counter(pt.hybrid_fallback_reason or "unknown" for pt in flagged)),
            "ocr_page_count": sum(1 for pt in pageset if pt.source == "ocr"),
            "page_count": page_count,
            "fraction": round(len(flagged) / page_count, 4) if page_count else 0.0,
        }
    }
    conn.execute(
        sqltext("UPDATE km.documents SET meta = meta || CAST(:patch AS jsonb) WHERE doc_id = :d"),
        {"patch": json.dumps(patch), "d": doc_id},
    )
    conn.execute(
        sqltext(
            "INSERT INTO km.audit_log (actor, action, ref) "
            "VALUES (:actor, :action, CAST(:ref AS jsonb))"
        ),
        [
            {
                "actor": "ocr",
                "action": HYBRID_FALLBACK_ACTION,
                "ref": json.dumps(
                    {
                        "doc_id": str(doc_id),
                        "sha256": sha256,
                        "page": pt.page,
                        "reason": pt.hybrid_fallback_reason,
                        # The DOTS call's signals — the incumbent transcribed the page, so the
                        # page's own conf/finish signals say nothing about why dots failed.
                        "dots_finish_reason": pt.hybrid_dots_finish_reason,
                        "dots_stop_reason": pt.hybrid_dots_stop_reason,
                        "n_fallback_pages": len(flagged),
                        # Plan RUNAWAY R1: the cut screen's verdict, ONLY on a screened page
                        # (absent otherwise, so every other row keeps its exact shape).
                        **(
                            {"dots_cut_screen": pt.hybrid_dots_cut_screen}
                            if pt.hybrid_dots_cut_screen is not None
                            else {}
                        ),
                    }
                ),
            }
            for pt in flagged
        ],
    )
    # The alertable carrier (fold F2). Numbers taken from the SAME rollup patch written above —
    # a second computation over a second population is how two surfaces start disagreeing.
    rollup = patch["ocr_hybrid_fallback_pages"]
    record.record(
        HYBRID_FALLBACK_ACTION,
        severity="warn",
        subject_type="document",
        subject_id=str(doc_id),
        detail={
            "sha256": sha256,
            "n_fallback_pages": rollup["count"],
            "reasons": rollup["reasons"],
            "pages": rollup["pages"],
            "page_count": rollup["page_count"],
            "ocr_page_count": rollup["ocr_page_count"],
            "fraction": rollup["fraction"],
        },
        conn=conn,
    )
    return flagged


def _persist_ocr_tex_glyph(
    conn: Connection, doc_id: uuid.UUID, pageset: list[PageText]
) -> list[PageText]:
    """Write ``documents.meta.ocr_tex_glyph_pages`` (OI-334 side (A)) over the COMPLETE on-disk page set.

    Counts the pages carrying a ``tex_glyph_rule`` marker, their changed lines and the rule sha(s). No-op when no page
    carries one — every document with the lever off and every document without a TeX line on a dots page.
    """
    marked = sorted((pt for pt in pageset if pt.tex_glyph_rule is not None), key=lambda pt: pt.page)
    if not marked:
        return marked
    patch = {
        tex_glyph.META_KEY: {
            "pages": [pt.page for pt in marked],
            "count": len(marked),
            "lines_changed": sum(pt.tex_glyph_lines or 0 for pt in marked),
            "rules": dict(Counter(pt.tex_glyph_rule for pt in marked)),
            "dots_page_count": sum(1 for pt in pageset if pt.hybrid_route == tex_glyph.DOTS_ROUTE),
            "page_count": len(pageset),
        }
    }
    conn.execute(
        sqltext("UPDATE km.documents SET meta = meta || CAST(:patch AS jsonb) WHERE doc_id = :d"),
        {"patch": json.dumps(patch), "d": doc_id},
    )
    return marked


#: OI-472. The audit action of a page whose canon text the selection rule took from dots. An
#: AUDIT row, not a ledger class: the page carries text, so this is a recorded substitution, not
#: a degradation (and a ledger class would need a registry row + a `km health` lockstep).
DOTS_SELECTED_ACTION = "ingest.ocr_hybrid_dots_selected"


def _persist_ocr_hybrid_dots_selected(
    conn: Connection,
    doc_id: uuid.UUID,
    sha256: str,
    pageset: list[PageText],
    letter_order: dict[int, dict] | None = None,
) -> list[PageText]:
    """Write the dots-selected rollup + one audit row per selected page (OI-472).

    Mirrors :func:`_persist_ocr_hybrid_fallback` minus its ledger leg — called ONLY in the
    completing batch's commit, over the COMPLETE on-disk page set, inside the stage transaction
    (a crash-resumed batch SKIPs every page and carries nothing in memory; the artefact's
    ``hybrid_dots_selected`` is the durable truth). ``documents.meta`` is the idempotent carrier;
    the audit rows are EVENTS. No-op when nothing was selected — every page with the lever off.

    R-143-60: the Arabic-script rule's takes ride the SAME carriers, told apart by their reason
    (``kmocr_runaway_arabic`` / ``kmocr_reversed`` in the rollup's ``reasons`` and each row's ``reason``).
    ``letter_order`` is the completing batch's PROMPT record (``OcrPrep.dots_selected_letter_order``): where it
    holds a page, that page's audit row carries the counts-only reading under ``kmocr_letter_order``; the key is
    ABSENT on every other row, so every OI-472 row keeps its exact shape.
    """
    flagged = sorted(
        (pt for pt in pageset if pt.hybrid_dots_selected is not None), key=lambda pt: pt.page
    )
    if not flagged:
        return flagged
    page_count = len(pageset)
    patch = {
        "ocr_hybrid_dots_selected_pages": {
            "pages": [pt.page for pt in flagged],
            "count": len(flagged),
            "reasons": dict(Counter(pt.hybrid_dots_selected for pt in flagged)),
            # r1 MINOR-4: the km-ocr runaway verdicts the takes replaced (D-IMPL-262 vocabulary)
            "kmocr_runaway_reasons": dict(
                Counter(
                    pt.hybrid_dots_selected_runaway_reason
                    for pt in flagged
                    if pt.hybrid_dots_selected_runaway_reason
                )
            ),
            "ocr_page_count": sum(1 for pt in pageset if pt.source == "ocr"),
            "page_count": page_count,
            "fraction": round(len(flagged) / page_count, 4) if page_count else 0.0,
        }
    }
    conn.execute(
        sqltext("UPDATE km.documents SET meta = meta || CAST(:patch AS jsonb) WHERE doc_id = :d"),
        {"patch": json.dumps(patch), "d": doc_id},
    )
    conn.execute(
        sqltext(
            "INSERT INTO km.audit_log (actor, action, ref) "
            "VALUES (:actor, :action, CAST(:ref AS jsonb))"
        ),
        [
            {
                "actor": "ocr",
                "action": DOTS_SELECTED_ACTION,
                "ref": json.dumps(
                    {
                        "doc_id": str(doc_id),
                        "sha256": sha256,
                        "page": pt.page,
                        "reason": pt.hybrid_dots_selected,
                        "kmocr_runaway_reason": pt.hybrid_dots_selected_runaway_reason,
                        "n_selected_pages": len(flagged),
                        **(
                            {"kmocr_letter_order": letter_order[pt.page]}
                            if letter_order and pt.page in letter_order
                            else {}
                        ),
                    }
                ),
            }
            for pt in flagged
        ],
    )
    return flagged


#: R-143-60. The audit action AND the ledger class of the OCR letter-order record: the frozen TC-FA-7 check read
#: over the OCR pages whose canon text is km-ocr's own, written when at least one page gives a recorded reading.
LETTER_ORDER_ACTION = "ingest.ocr_letter_order"
#: ``documents.meta`` key of that record.
LETTER_ORDER_META_KEY = "ocr_letter_order"

#: The routes whose canon text is km-ocr-dots' reading (every other OCR page carries km-ocr's own text).
_DOTS_TEXT_ROUTES = ("dots", DOTS_SELECTED_ROUTE)

#: Rollup list key per recorded verdict: one key for every reason in ``text_layer.REPORTED_REASONS`` (a unit test
#: pins the two together). The names say what happened to the page — it was KEPT, unlike parse's
#: ``ocr_routed_pages``.
_LETTER_ORDER_PAGE_KEYS = {
    "reversed": "reversed_pages",
    "reversed_report_only": "reversed_report_only_pages",
    "reversed_uncorroborated": "reversed_uncorroborated_pages",
    "pf_report_only": "pf_report_only_pages",
}


#: OI-1089 (owner R-143-82, session 143): the region-scope quarantine code of a page HELD out of retrieval and
#: extraction because its only reading is km-ocr's and that reading is letter-reversed under TC-FA-7's frozen check.
#: ``documents.quarantine_code`` / ``doc_regions.quarantine_code`` are plain ``text`` with no DB CHECK
#: (migrations/0001), so it needs NO migration; ``gates.REASON_CODES`` and ``gates.OCR_FAILURE_REGION_CODES`` list it
#: (a drift test pins both).
OCR_REVERSED_TEXT = "OCR_REVERSED_TEXT"

#: OI-1089. The routes on which a letter-reversed km-ocr read is HELD (:func:`letter_order_hold`): EVERY route whose
#: canon text is km-ocr's own — ``dots_fallback`` (the owner's ruling, R-143-82: no second reading to take), a
#: ``picture_reroute`` page whose dots reading R-143-60's rule REFUSED (dots' reading itself reversed, low confidence,
#: not Arabic-script ...: the page has no usable second reading either; a TAKEN page is ``dots_selected`` and never
#: here), and the incumbent routes (``None`` under a ``false`` hybrid lever, ``incumbent_dots_absent`` under ``auto``).
#: So a page that fails the letter-order check on WHICHEVER route its re-read takes is held: its facts never stand as
#: ordinary (the window runbook review M2 (b): R-143-82's "stay advisory" posture would otherwise be lost exactly when
#: a re-read mirrors again). The text stays in canon, as R-143-60 ruled for a refused take; it is hidden, not changed.
#: The hold hides EVERY chunk on the page, an A8 figure chunk included (OCR_REVERSED_TEXT is not in
#: gates.FIGURE_RECOVERY_EXEMPT_CODES): the safer direction (review N1). This is an ALLOW-list while the letter-order
#: rollup's population is "every route that is not a dots route": a route added later is counted LIVE there, not held
#: here — the fail-visible direction (the re-check reads BAD) until it is added (review N4).
LETTER_ORDER_HOLD_ROUTES: tuple[str | None, ...] = (
    "dots_fallback",
    "picture_reroute",
    DOTS_ABSENT_ROUTE,
    None,
)

#: OI-1089: the rule's version stamp, written in ``documents.meta`` (:data:`LETTER_ORDER_HOLD_META_KEY`) by every
#: completing OCR commit that runs the hold (lever on, the ``arabic`` check active), whatever it found — the DEP.07
#: marker of the fix: no earlier code writes the key, so its presence on a re-processed document shows the new code
#: ran there under either outcome (page held, or page now forward).
LETTER_ORDER_HOLD_RULE = "oi1089-hold-v1"
LETTER_ORDER_HOLD_META_KEY = "ocr_letter_order_hold"


def letter_order_hold(pt: PageText, active: frozenset[str]) -> dict | None:
    """OI-1089: the counts-only record of an OCR page that must be HELD (an :data:`OCR_REVERSED_TEXT` region), else
    ``None``. Pure; no model, no lever (the caller gates on ``[ocr].hybrid_picture_dots_select_arabic``).

    Held IFF ALL of: the page is an OCR page on a route of :data:`LETTER_ORDER_HOLD_ROUTES` (its canon text is
    km-ocr's and no usable second reading was taken); it is NOT already OCR_RUNAWAY (that region hides it already)
    and carries text (an abstained / near-blank page has none in canon); and :func:`letter_order_reading` ROUTES its
    text — verdict ``reversed``, the SAME condition on which R-143-60 replaces a Picture reroute's read
    (``arabic_dots_selection``'s ``kmocr_reversed``). Report-only verdicts (``reversed_report_only``,
    ``reversed_uncorroborated``, ``pf_report_only``) are never held: the frozen check does not act on them.

    Why a HOLD and not a repair: the page has no other usable reading, and re-ordering the letters would put text in canon
    that no engine read (the precedents for reversed text — ``FA_REVERSED_TEXT``, the PDF text-layer route to OCR,
    R-143-60's take — replace or hold it, never re-order it). The held text stays on the PageText and in canon; the
    region hides its chunks from retrieval and extraction (``chunks.retrievable``), and a human releases a page with
    ``km ingest region-accept`` (ING.13). ⚠ The bars were calibrated on PDF text layers, never on OCR output.
    The commit reads the WRITTEN PageText (typography-normalised, bidi controls stripped by the check itself), the same
    text the page loop's R-143-60 take decided on up to that normalisation (review N2; no case seen). A bidi mark INSIDE a
    word splits it for the frozen check: a false negative, never a false hold (review m7)."""
    if pt.source != "ocr" or pt.hybrid_route not in LETTER_ORDER_HOLD_ROUTES:
        return None
    if pt.ocr_runaway or pt.ocr_abstained or pt.ocr_near_blank or not pt.markdown:
        return None
    reading = letter_order_reading(pt.markdown, active)
    if reading is None or not reading[2].route:
        return None
    return {
        **(letter_order_record(reading) or {}),
        "route": pt.hybrid_route,
        "fallback_reason": pt.hybrid_fallback_reason,
    }


def letter_order_holds(
    pageset: list[PageText], active: frozenset[str]
) -> list[tuple[PageText, dict]]:
    """The pages of ``pageset`` :func:`letter_order_hold` holds, in page order, each with its record."""
    out: list[tuple[PageText, dict]] = []
    for pt in sorted(pageset, key=lambda p: p.page):
        rec = letter_order_hold(pt, active)
        if rec is not None:
            out.append((pt, rec))
    return out


def _letter_order_hold_outcome(pt: PageText, rec: dict) -> GateOutcome:
    """The region outcome of one held page: counts only in ``detail`` (never text)."""
    return GateOutcome(
        passed=False,
        code=OCR_REVERSED_TEXT,
        pages=(pt.page, pt.page),
        detail={"reason": "letter_reversed", **rec},
    )


def ocr_letter_order_rollup(pageset: list[PageText], active: frozenset[str]) -> dict | None:
    """R-143-60: the letter-order record of a document's OCR pages. Pure; counts and page numbers, never text.

    Reads :func:`letter_order_reading` over every OCR page whose canon text is km-ocr's own (every ``source ==
    "ocr"`` page off the two dots-text routes: a Picture reroute the selection rules did not take, a dots fallback,
    an incumbent page) — the pages nothing else checks for letter order. A page the Arabic-script rule TOOK is not
    here (its text is dots' now; it is counted by the dots-selected carriers); a page that rule REFUSED, and a page
    with no dots reading at all, is — which is what keeps a mirrored km-ocr read in canon from being silent.

    Returns ``None`` when no page gives a recorded reading (every document without Arabic-script OCR text, and every
    active set without a check). ``live_reversed_pages`` are the ``reversed`` pages that are neither OCR_RUNAWAY nor
    HELD (OI-1089, :func:`letter_order_hold`): their mirrored text is retrievable and extractable (a runaway page's
    region is already quarantined; a held page gets its :data:`OCR_REVERSED_TEXT` region in the same commit).
    ``held_reversed_pages`` are the held ones."""
    lists: dict[str, list[int]] = {}
    readings: dict[str, dict] = {}
    live_reversed: list[int] = []
    held_reversed: list[int] = []
    check_name: str | None = None
    population = 0
    for pt in sorted(pageset, key=lambda p: p.page):
        if pt.source != "ocr" or pt.hybrid_route in _DOTS_TEXT_ROUTES:
            continue
        population += 1
        reading = letter_order_reading(pt.markdown, active)
        if reading is None or reading[2].reason not in REPORTED_REASONS:
            continue
        name, ev, v = reading
        check_name = check_name or name
        lists.setdefault(_LETTER_ORDER_PAGE_KEYS[v.reason], []).append(pt.page)
        held = letter_order_hold(pt, active) is not None
        if held:
            held_reversed.append(pt.page)
        elif v.reason == "reversed" and not pt.ocr_runaway:
            live_reversed.append(pt.page)
        readings[str(pt.page)] = {
            "verdict": v.reason,
            **text_layer_counts(ev),
            "route": pt.hybrid_route,
            "runaway": pt.ocr_runaway,
            "held": held,
        }
    if not readings:
        return None
    return {
        "check": check_name,
        "scope": "page",
        "population": "ocr pages whose canon text is km-ocr's",
        **lists,
        "live_reversed_pages": live_reversed,
        "held_reversed_pages": held_reversed,
        "count": len(readings),
        "kmocr_text_page_count": population,
        "ocr_page_count": sum(1 for pt in pageset if pt.source == "ocr"),
        "readings": readings,
    }


def _persist_ocr_letter_order(
    conn: Connection, doc_id: uuid.UUID, sha256: str, pageset: list[PageText], toml: dict
) -> dict | None:
    """Write the OCR letter-order record (R-143-60): the ``documents.meta`` rollup, ONE audit row and ONE throttled
    ledger row per document.

    Lever-gated: with ``[ocr].hybrid_picture_dots_select_arabic`` off NOTHING is read and nothing is written — the
    commit is what it was before R-143-60. With it on, called ONLY in the completing batch's commit over the COMPLETE
    on-disk page set, inside the stage transaction, for the reasons its neighbours are; the reading is re-derived from
    the artifacts (km-ocr's kept text is ``markdown`` on these pages), so a crash-resumed batch writes the same record.
    The rollup is the idempotent carrier and is REMOVED when a re-run finds nothing (a stale record never outlives a
    forced re-OCR that came back clean); the audit row and the ledger row are EVENTS.

    NO quarantine, no region row and no claim posture HERE: this is the count and the alert, not an act. The
    owner's ruling changes the page's text only where dots' reading passes its screens (``arabic_dots_selection``),
    and (OI-1089) HOLDS a reversed page that kept km-ocr's read (:func:`letter_order_hold`; the region is
    written by the commit, not by this function); a page left with a mirrored km-ocr read is reported here so the
    class is discoverable (the OI-29 rule).

    The ledger severity is ``warn`` when a ``reversed`` page is live in canon or HELD, else ``info`` (reversed
    evidence the frozen check itself does not act on, or a page already quarantined OCR_RUNAWAY)."""
    if not dots_select_arabic_enabled(toml):
        return None
    rollup = ocr_letter_order_rollup(pageset, active_languages(toml))
    if rollup is None:
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta - CAST(:k AS text)"
                " WHERE doc_id = :d AND jsonb_exists(meta, CAST(:k AS text))"
            ),
            {"k": LETTER_ORDER_META_KEY, "d": doc_id},
        )
        return None
    readings = rollup["readings"]
    # documents.meta carries the page lists and the counts; the per-page evidence goes to the audit row, capped
    # (the same cap, and the same reason, as the confidence census's ledger list).
    meta_rollup = {k: v for k, v in rollup.items() if k != "readings"}
    conn.execute(
        sqltext("UPDATE km.documents SET meta = meta || CAST(:patch AS jsonb) WHERE doc_id = :d"),
        {"patch": json.dumps({LETTER_ORDER_META_KEY: meta_rollup}), "d": doc_id},
    )
    kept = dict(list(readings.items())[:_LEDGER_PAGE_LIST_CAP])
    conn.execute(
        sqltext(
            "INSERT INTO km.audit_log (actor, action, ref) "
            "VALUES (:actor, :action, CAST(:ref AS jsonb))"
        ),
        {
            "actor": "ocr",
            "action": LETTER_ORDER_ACTION,
            "ref": json.dumps(
                {
                    "doc_id": str(doc_id),
                    "sha256": sha256,
                    **meta_rollup,
                    "readings": kept,
                    "readings_truncated": len(readings) > len(kept),
                }
            ),
        },
    )
    logger.warning(
        "ocr doc=%s: letter-order reading recorded on %d km-ocr page(s) of %d (%d reversed and live in canon, "
        "%d reversed and HELD %s) — documents.meta.%s, one %s audit row and one ledger row (R-143-60, OI-1089)",
        sha256,
        rollup["count"],
        rollup["kmocr_text_page_count"],
        len(rollup["live_reversed_pages"]),
        len(rollup["held_reversed_pages"]),
        OCR_REVERSED_TEXT,
        LETTER_ORDER_META_KEY,
        LETTER_ORDER_ACTION,
    )
    record.record(
        LETTER_ORDER_ACTION,
        # OI-1089: a HELD page is a page lost to search and extraction until a human releases it — as alertable as
        # a live one (its region also moves `km status` "quarantined regions").
        severity="warn"
        if rollup["live_reversed_pages"] or rollup["held_reversed_pages"]
        else "info",
        subject_type="document",
        subject_id=str(doc_id),
        detail={"sha256": sha256, **meta_rollup},
        conn=conn,
    )
    return rollup


def _persist_hybrid_dots_absent(
    conn: Connection,
    doc_id: uuid.UUID,
    sha256: str,
    pageset: list[PageText],
    prep: OcrPrep,
) -> list[PageText]:
    """Write the dots-absent rollup + ONE audit row + one throttled ledger row (OI-438).

    Mirrors :func:`_persist_ocr_hybrid_fallback` exactly — same transaction, same COMPLETE
    on-disk page set, same three-carrier shape — with two deliberate differences:

    * ONE audit row per DOCUMENT, not one per page. Absence is a CONFIGURATION fact taken once
      per job, so a row per page would be the same sentence repeated N times; the pages are in
      the row's ``pages`` list and on the artifacts themselves.
    * the ``reason`` comes from THIS batch's reading (``prep.dots_absent_reason``) rather than
      from disk, because ``PageText.hybrid_route`` records the ROUTE, not why. A document whose
      batches straddled a re-serve therefore carries the reason of the batch that completed it,
      or ``None`` when that batch found dots present — and such a document really IS a mix of
      two routings. ``mixed_batches`` says so on the row rather than leaving a reader to infer
      an absence that covered every page.

    NO quarantine and no region row: the page WAS transcribed, by the certified incumbent
    ``km-ocr`` — the same engine the whole corpus used before the 2026-09-20 flip. There is
    nothing degraded to hide from retrieval, only something to count and report.

    Returns the marked PageTexts (page order); a no-op when nothing is marked, which is every
    document under ``true``/``false`` and every ``auto`` document that found dots present.
    """
    marked = sorted(
        (pt for pt in pageset if pt.hybrid_route == DOTS_ABSENT_ROUTE), key=lambda pt: pt.page
    )
    if not marked:
        return marked
    page_count = len(pageset)
    ocr_pages = sum(1 for pt in pageset if pt.source == "ocr")
    rollup = {
        "pages": [pt.page for pt in marked],
        "count": len(marked),
        "reason": prep.dots_absent_reason,
        "ocr_page_count": ocr_pages,
        "page_count": page_count,
        # Over the OCR'd pages, not the whole document: a scanned PDF with native pages would
        # otherwise read as "partly absent" when every page it OCR'd took the incumbent.
        "fraction": round(len(marked) / ocr_pages, 4) if ocr_pages else 0.0,
        # True when this document's OCR pages did NOT all take the incumbent — the straddled
        # re-serve. The honest name for what the document then is: a MIX.
        "mixed_batches": len(marked) != ocr_pages,
        "reading": prep.dots_absent_detail or None,
    }
    conn.execute(
        sqltext("UPDATE km.documents SET meta = meta || CAST(:patch AS jsonb) WHERE doc_id = :d"),
        {"patch": json.dumps({"ocr_hybrid_dots_absent_pages": rollup}), "d": doc_id},
    )
    conn.execute(
        sqltext(
            "INSERT INTO km.audit_log (actor, action, ref) "
            "VALUES (:actor, :action, CAST(:ref AS jsonb))"
        ),
        {
            "actor": "ocr",
            "action": DOTS_ABSENT_ACTION,
            "ref": json.dumps({"doc_id": str(doc_id), "sha256": sha256, **rollup}),
        },
    )
    # The alertable carrier. Numbers taken from the SAME rollup written above — a second
    # computation over a second population is how two surfaces start disagreeing.
    record.record(
        DOTS_ABSENT_ACTION,
        severity="warn",
        subject_type="document",
        subject_id=str(doc_id),
        detail={"sha256": sha256, **rollup},
        conn=conn,
    )
    return marked


#: OI-433 r1 (D-120) MINOR-6. The audit action of the structured-table record: ONE row per OCR JOB (batch) that decided
#: at least one table with a rowspan under the lever ``[ocr].dots_structured_tables``, carrying the job's page lists and
#: the per-outcome table counts. With the session counters it is the only record of which pages the grid writer wrote
#: (PageText carries no marker, OI-11 pin) — it also covers a rerun outside an ingestion session.
TABLE_GRID_ACTION = "ingest.ocr_table_grid"


def _persist_table_grid_record(
    conn: Connection, doc_id: uuid.UUID, job: Job, prep: OcrPrep
) -> bool:
    """Write the job's ``ingest.ocr_table_grid`` audit row (the ``_persist_ocr_hybrid_fallback`` insert shape). No-op
    — returns False — with the lever off, and when no table this batch transcribed had a rowspan."""
    if not prep.table_grid_on or not prep.table_grid_counts:
        return False
    ref = {
        "doc_id": str(doc_id),
        "sha256": prep.sha256,
        "job_id": str(job.job_id),
        "pages_transcribed": list(prep.transcribed),
        "grid_pages": list(prep.table_grid_pages),
        "grid_page_count": len(prep.table_grid_pages),
        "tables": dict(prep.table_grid_counts),
    }
    conn.execute(
        sqltext(
            "INSERT INTO km.audit_log (actor, action, ref) "
            "VALUES (:actor, :action, CAST(:ref AS jsonb))"
        ),
        {"actor": "ocr", "action": TABLE_GRID_ACTION, "ref": json.dumps(ref)},
    )
    return True


def _require_doc_id(job: Job) -> uuid.UUID:
    """`Job.doc_id` is Optional because doc-less stages exist (cluster, advisory_sweep).

    `ocr` is doc-scoped on every enqueue path, so a null here is a corrupt job row, not a
    supported shape — fail loud with the job identity rather than letting it surface as an
    opaque `NoResultFound` from the documents lookup.
    """
    if job.doc_id is None:
        raise ValueError(f"ocr job {job.job_id} has no doc_id (ocr is a doc-scoped stage)")
    return job.doc_id


@register("ocr")
class OcrHandler:
    """Two-phase stage handler for `ocr` (pinned StageHandler contract)."""

    def session_metrics(self, conn: Connection, job: Job, prep: OcrPrep) -> list:
        """OI-605: this stage's ingestion-session metrics (run_job writes them in the stage txn)."""
        from km.orchestrator import session_metrics as _sm

        return _sm.ocr_metrics(prep)

    def prepare(self, job: Job, ctx: StageContext) -> OcrPrep:
        sha256 = _load_sha256(_require_doc_id(job))
        try:
            return ocr_document(sha256, job.payload, ctx, publish=publisher(job))
        except PassSupersededError as e:
            logger.warning("ocr %s: %s", sha256, e)
            return OcrPrep(sha256=sha256, transcribed=[], skipped=[], outcomes=[])

    def commit(self, conn: Connection, job: Job, ctx: StageContext, prep: OcrPrep) -> StageResult:
        doc_id = _require_doc_id(job)
        if not may_write(conn, job):
            return (
                StageResult()
            )  # a later pass has begun: nothing of this batch is recorded or queued
        # OI-70: persist this batch's typography census into documents.meta.typography_ocr,
        # ACCUMULATING (sum, never overwrite). Runs on EVERY batch — placed BEFORE the
        # _normalize_ready early return so non-final batches' counts are not lost — and in
        # the SAME stage transaction as the job-state transition (one-transaction-per-stage
        # preserved). A single self-referential read-modify-write statement: Postgres
        # evaluates the RHS against the pre-update row under its own row lock, so concurrent
        # same-doc batches accumulate atomically (no separate SELECT ... FOR UPDATE needed).
        _persist_typography(conn, doc_id, prep.typography)
        # OI-433 r1 MINOR-6: this JOB's structured-table record, on EVERY batch (before the _normalize_ready early
        # return, which would otherwise drop a non-final batch's row). Lever off: nothing is written.
        _persist_table_grid_record(conn, doc_id, job, prep)

        # Region-scope (OCR_CONF) outcomes are per-page & idempotent — apply per batch.
        # They do NOT change doc status; the pipeline proceeds with the code recorded (M34).
        region_failed = [o for o in prep.outcomes if not o.passed and o.pages is not None]
        for outcome in region_failed:
            apply_quarantine(conn, doc_id, outcome)

        if not _normalize_ready(
            conn,
            doc_id,
            ctx.derived_dir,
            prep.sha256,
            delivered=[*prep.transcribed, *prep.skipped],
            rerun=job.payload.get("rerun"),
        ):
            # OI-34: with batched OCR an early batch completing over an INCOMPLETE page set
            # must not fire normalize (a truncated canonical text feeds provenance spans —
            # invariant #1). It must ALSO not evaluate doc-scope Gate A yet (final-review
            # fix): coverage/encoding/garbled over a partial subset would spuriously
            # whole-doc quarantine. Defer BOTH to the batch that completes the set; any
            # region quarantine above is still applied and its code recorded on THIS job.
            return StageResult(
                next_jobs=[],
                reason_code=region_failed[-1].code if region_failed else None,
            )

        # Completing batch: the full native+ocr page set is on disk (guaranteed by
        # _normalize_ready's count >= page_count under the documents-row FOR UPDATE lock).
        pageset = read_pagetexts(Path(ctx.derived_dir), prep.sha256)

        # OI-60: derive the [NO_TEXT] abstention state from the COMPLETE on-disk page set —
        # NOT per batch in prepare. Per-batch prepare-computed region rows have a
        # crash-resume hole (a retry after prepare wrote artifacts SKIPs every page, so the
        # batch's abstained list is empty and the rows would never be written) and a
        # batch-boundary split-row wart; deriving here from PageText.ocr_abstained (durably
        # persisted) closes both. The meta rollup is persisted BEFORE the doc-scope early
        # return so a doc that then whole-doc quarantines still carries the marker.
        abstained_pages, _inline_pages = _persist_ocr_abstention(conn, doc_id, pageset)
        # A8 / OI-45: the drops of the page-figure route, derived from the COMPLETE page
        # set for the same crash-resume reason the rollups above are. Merged onto whatever
        # parse recorded rather than overwriting it — a mixed native/scanned document has
        # drops from both stages, and a stage that clobbers the other's array turns a
        # record into a lie.
        _persist_ocr_figure_drops(conn, doc_id, pageset, ctx)
        # Region-scope OCR_NO_TEXT per contiguous range of abstained pages (idempotent —
        # apply_quarantine dedupes the doc_regions row + the audit).
        #
        # ⚠ WAS "an abstained page owns no chunk, so the UPDATE is a no-op" — TRUE before A8
        # and FALSE since (S75 decision 10). The page-figure route above gives an abstained
        # page canon (the `[[FIGURE …]]` token), so it now owns a visual chunk, and with L2's
        # `figure` stage a figure-text chunk as well. The row is STILL the alertable record of
        # the failed transcription, and the clear STILL runs — but scoped: `OCR_NO_TEXT` and
        # `OCR_NEAR_BLANK` are in `gates.FIGURE_RECOVERY_EXEMPT_CODES`, so the recovery mounted
        # on this page stays retrievable while any text chunk on it does not
        # (`quarantine.apply_quarantine`, `chunk.insert_params`).
        for start, end in _contiguous_ranges(abstained_pages):
            apply_quarantine(
                conn,
                doc_id,
                GateOutcome(
                    passed=False,
                    code=OCR_NO_TEXT,
                    pages=(start, end),
                    detail={"reason": "no_text_sentinel"},
                ),
            )

        # OI-121: same derivation, same guarantees — from the COMPLETE on-disk page set, so
        # a crash-resume batch (whose prep.near_blank is empty because every page was
        # skipped) still writes the rows. Region rows are PER PAGE rather than merged into
        # contiguous ranges (the one deliberate difference from OCR_NO_TEXT above): each
        # row's detail carries THAT page's discarded transcription, and merging pages i..j
        # would keep only one of them — the drop has to stay recoverable (review m5). The
        # "a near-blank page owns no chunk, so the UPDATE is a no-op" rationale is likewise
        # stale since A8 — see the OCR_NO_TEXT note above for the S75 decision-10 scoping.
        for pt in _persist_ocr_near_blank(conn, doc_id, pageset):
            apply_quarantine(
                conn,
                doc_id,
                GateOutcome(
                    passed=False,
                    code=OCR_NEAR_BLANK,
                    pages=(pt.page, pt.page),
                    detail={
                        "reason": "near_blank",
                        "alnum": alnum_count(pt.ocr_near_blank_text),
                        # scrub: belt-and-braces. The page loop already scrubbed what it
                        # wrote, but this value is read back FROM DISK, so an artifact
                        # written by a pre-fix worker (or hand-edited) must not be able to
                        # fail the jsonb cast and roll the whole stage transaction back on
                        # every retry. clip: bound the copy — the near-blank measure counts
                        # only alnum chars, so a runaway page of pure garbage lands here at
                        # multi-KB (the overlap documented in the page loop). The full text
                        # remains on the artifact.
                        "text": clip_near_blank_text(scrub_near_blank_text(pt.ocr_near_blank_text)),
                    },
                ),
            )

        # OI-121 residual: OCR_RUNAWAY joins the same derivation. Its per-batch application
        # above stays (it covers a doc whose page set never completes), but THIS is the leg
        # that makes the record durable: the retried batch that skipped every page carries
        # no runaway outcome, so pre-fix the row was silently lost — and unlike an abstained
        # or near-blank page, a runaway page KEEPS its best-effort text, so losing the row
        # also left its garbage retrievable and fed it to the extractor. Both legs build the
        # outcome with `_runaway_outcome` from a PageText, so the rows are identical and
        # apply_quarantine's dedupe (region row + audit) makes the pair a no-op re-apply.
        # PER PAGE, like OCR_NEAR_BLANK: each row's detail carries THAT page's diagnosis.
        # Ordered before the doc-scope early return so the region lands even for a doc that
        # then whole-doc quarantines, and before the normalize enqueue so the chunk stage
        # (which consults doc_regions at insert time) lands those chunks retrievable=false.
        for pt in _persist_ocr_runaway(conn, doc_id, pageset):
            apply_quarantine(conn, doc_id, _runaway_outcome(pt))

        # OI-1089 (owner R-143-82): the letter-order HOLD on every km-ocr-text route (LETTER_ORDER_HOLD_ROUTES): a
        # page whose only reading is km-ocr's and reads letter-reversed under the frozen check gets an
        # OCR_REVERSED_TEXT region, so its chunks land retrievable=false and mint no claims. Same derivation as the
        # runaway rows above (the COMPLETE on-disk page set, inside the stage transaction, before the doc-scope early
        # return and before the normalize enqueue, so the chunk stage lands the page's chunks hidden). Lever-gated
        # with the rule it extends ([ocr].hybrid_picture_dots_select_arabic): off = nothing read, nothing held.
        # apply_quarantine dedupes, so a crash-resumed commit re-applies a no-op.
        hold_active = active_languages(ctx.config.toml)
        if dots_select_arabic_enabled(ctx.config.toml) and ARABIC_CHECK in active_checks(
            hold_active
        ):
            holds = letter_order_holds(pageset, hold_active)
            # the DEP.07 marker (LETTER_ORDER_HOLD_RULE): written on every completing commit that ran the hold
            conn.execute(
                sqltext(
                    "UPDATE km.documents SET meta = meta || CAST(:patch AS jsonb) WHERE doc_id = :d"
                ),
                {
                    "patch": json.dumps(
                        {
                            LETTER_ORDER_HOLD_META_KEY: {
                                "rule": LETTER_ORDER_HOLD_RULE,
                                "kmocr_text_pages": sum(
                                    1
                                    for p in pageset
                                    if p.source == "ocr"
                                    and p.hybrid_route in LETTER_ORDER_HOLD_ROUTES
                                ),
                                "held_pages": [p.page for p, _ in holds],
                            }
                        }
                    ),
                    "d": doc_id,
                },
            )
            for pt, rec in holds:
                logger.warning(
                    "ocr %s page %d: km-ocr's read is letter-reversed (verdict %s, reversed rate %s, lexicon hit "
                    "rate %s) on the %s route, with no usable second reading taken — page HELD as a region-scope "
                    "%s (OI-1089): hidden from retrieval and extraction; a human releases it with "
                    "`km ingest region-accept`",
                    prep.sha256,
                    pt.page,
                    rec.get("verdict"),
                    rec.get("reversed_rate", "n/a"),
                    rec.get("lexicon_hit_rate", "n/a"),
                    pt.hybrid_route,
                    OCR_REVERSED_TEXT,
                )
                apply_quarantine(conn, doc_id, _letter_order_hold_outcome(pt, rec))
        else:
            # review N3: a commit that does not run the rule removes the marker, so a stale held_pages never outlives
            # a lever-off (or fa-inactive) re-run
            conn.execute(
                sqltext(
                    "UPDATE km.documents SET meta = meta - CAST(:k AS text)"
                    " WHERE doc_id = :d AND jsonb_exists(meta, CAST(:k AS text))"
                ),
                {"k": LETTER_ORDER_HOLD_META_KEY, "d": doc_id},
            )

        # W8-4 (owner decision 2026-09-19): the hybrid fallback's carriers — the meta rollup
        # and one audit row per fallen-back page — derived from the COMPLETE on-disk page set
        # for the same crash-resume reason the three rollups above are. NO quarantine and no
        # region row: the page WAS transcribed, by the incumbent, so there is nothing degraded
        # to hide from retrieval — only something to count and report. (The ONE exception is the
        # OI-1089 letter-order hold above: a page whose kept km-ocr read is letter-reversed.)
        _persist_ocr_hybrid_fallback(conn, doc_id, prep.sha256, pageset)

        # OI-472: the dots-SELECTED carriers (lever `[ocr].hybrid_picture_dots_select`). Same
        # placement, same complete-page-set derivation, no quarantine: the page carries text.
        _persist_ocr_hybrid_dots_selected(
            conn, doc_id, prep.sha256, pageset, prep.dots_selected_letter_order
        )

        # R-143-60: the letter-order record of the pages that KEPT a km-ocr read (lever
        # `[ocr].hybrid_picture_dots_select_arabic`; off = nothing read, nothing written). Same placement, same
        # complete-page-set derivation, no quarantine: a count and an alert, never an act (the OI-1089 hold's
        # regions were written above; this record lists those pages as held_reversed_pages).
        _persist_ocr_letter_order(conn, doc_id, prep.sha256, pageset, ctx.config.toml)

        # OI-334 side (A): the per-document TeX -> glyph rollup, from the COMPLETE on-disk page set (the page
        # marker is the durable truth; a crash-resumed batch carries nothing in memory). Meta only — no quarantine,
        # no audit row: the page carries text, the rewrite is recorded on the page and summed here.
        _persist_ocr_tex_glyph(conn, doc_id, pageset)

        # OI-438: the dots-ABSENT carriers. A different class from the fallback above and
        # therefore a different rollup, a different audit action and a different ledger class:
        # there the dots engine answered and its layout was unusable, here `auto` found no
        # certified dots engine and never asked it. Same transaction, same complete-page-set
        # derivation, same no-quarantine rule — the page was transcribed by the incumbent.
        _persist_hybrid_dots_absent(conn, doc_id, prep.sha256, pageset, prep)

        # OI-313 row 1 (owner ruling D-IMPL-307 D1/D2): the CUT-FREE confidence census.
        # Same placement and the same reasons as its three neighbours above — the COMPLETE
        # on-disk page set (so batching cannot truncate a cell and a crash-resume re-running
        # commit recomputes the same numbers), inside the stage transaction, and BEFORE the
        # doc-scope early return so a document that then whole-doc quarantines still carries
        # its census. It reads NO threshold and takes NO action: the OCR_CONF gate is
        # untouched by this lane.
        _persist_ocr_conf_census(conn, doc_id, prep.sha256, pageset)

        # Plan pcov (Fable branch r1 MINOR-3): the region-hold reading is re-decided by THIS complete-set
        # evaluation whatever the lever says, so a reading written under the lever ON never outlives a
        # re-run under OFF (a no-op row-wise when the key is absent).
        clear_coverage_region(conn, doc_id)
        region = region_lever(ctx.config.toml)
        if region.enabled:
            return _commit_coverage_family(conn, doc_id, pageset, ctx, region, region_failed)

        # Evaluate the DOC-scope Gate A (coverage/encoding/garbled) exactly ONCE over the
        # COMPLETE set — restoring the pre-batching single-evaluation semantics while
        # preserving fail-fast for genuinely bad docs (judged over the full evidence). With
        # `[gates_ingest.region]` OFF a doc that is >20% abstained/empty pages trips PARSE_COVERAGE
        # here; with it ON (`_commit_coverage_family`) such a doc RETURNS when it keeps >= 1 good page,
        # with zero new holds if every LOW page is OCR-coded (plan pcov class "returned, zero new holds").
        doc_scope = [
            o
            for o in gate_a([pt.model_dump(mode="json") for pt in pageset], ctx.config.toml)
            if not o.passed and o.pages is None
        ]
        # S75 seam 2 (OI-307): the same deferral parse takes. An OCR'd page that abstained
        # or came back near-blank is turned into ONE whole-page figure by the OI-45 route
        # (above), whose transcription arrives at the `figure` stage — so the coverage
        # decision on a scanned poster must not be taken here either, before that recovery
        # has been attempted. Region rows (OCR_NO_TEXT / OCR_NEAR_BLANK / …) are already
        # written and are NOT passed in: they do not stop the chain.
        doc_scope, deferred = split_deferred_coverage(
            doc_scope, sorted({pt.page for pt in pageset if pt.figures and pt.page >= 1})
        )
        # Review round 1 (M2): the complete-set decision has now been evaluated HERE, so a
        # flag left by `parse` (which judged the native-only page set — P-10 excludes the
        # OCR-routed pages) is stale whichever way this evaluation lands. Clear it first, then
        # record what THIS evaluation decided: clear -> defer -> apply. Without the
        # unconditional clear, a mixed document whose native pass deferred and whose complete
        # set PASSES leaves `figure` re-taking a decision that has already been taken, over a
        # different (exempted) denominator.
        clear_deferred_quarantine(conn, doc_id)
        if deferred is not None:
            defer_quarantine(conn, doc_id, deferred, "ocr")
        for outcome in doc_scope:
            apply_quarantine(conn, doc_id, outcome)
        if doc_scope:
            # Doc-scope failure stops the pipeline (as at parse); the LAST doc-scope code
            # wins jobs.reason_code, matching apply_quarantine's last-write-wins on
            # documents.quarantine_code (parse rule T7-5).
            return StageResult(reason_code=doc_scope[-1].code)
        # A8 / L2: ocr hands off to `figure`, which enqueues `normalize` (design §4.2).
        # OI-664 (R-122-43): a document with ZERO figures and no deferred-coverage record
        # has no figure-stage work — skip the `figure` hop and route straight to normalize.
        from km.ingest.figure_stage import doc_needs_figure_stage

        next_stage = (
            "figure"
            if doc_needs_figure_stage(
                has_figures=any(pt.figures for pt in pageset),
                coverage_deferred=deferred is not None,
            )
            else "normalize"
        )
        return StageResult(
            next_jobs=[NextJob(stage=next_stage, doc_id=doc_id)],
            reason_code=region_failed[-1].code if region_failed else None,
        )


def _commit_coverage_family(
    conn: Connection,
    doc_id: uuid.UUID,
    pageset: list[PageText],
    ctx: StageContext,
    region: RegionLever,
    region_failed: list[GateOutcome],
) -> StageResult:
    """The COMPLETE-set coverage decision under ``[gates_ingest.region]`` ON (plan pcov D6, R-122-10 /
    R-125-1) — the OCR half of the two ruled sites. Lever OFF never reaches here (the commit runs
    today's code unchanged).

    Through THE seam (:func:`km.ingest.gates.coverage_family`, called by module attribute so the
    demonstration driver and the tests observe the same function). Order, all in the stage
    transaction:

    1. clear the stale deferral flag AND the stale region-hold carrier (clear -> decide);
    2. the D-IMPL-265 deferral, UNCHANGED: when the trigger is the only stopping doc-scope outcome and a
       LOW page carries an exported figure, the WHOLE coverage decision is deferred to ``figure`` — no
       hold is written here, so nothing is hidden that the figure route is about to recover;
    3. otherwise any doc-scope verdict (another gate's, or the coverage verdict the floor kept) is
       applied in gate order and the chain stops — no holds on a document that is hidden anyway;
    4. otherwise the ``COVERAGE_HELD`` rows are written (one per page, ``apply_quarantine`` dedupes) with
       the carrier + summary audit, and the chain routes on to ``figure``.
    """
    pages = [pt.model_dump(mode="json") for pt in pageset]
    decision = gates.coverage_family(pages, ctx.config.toml, lever=region)
    doc_scope = [o for o in decision.outcomes if not o.passed and o.pages is None]
    clear_deferred_quarantine(conn, doc_id)
    # The deferred branch acts on `deferred` alone: by construction the remainder is empty when it is set
    # (split_deferred_coverage defers only when coverage is the SOLE failing doc-scope outcome).
    _remainder, deferred = split_deferred_coverage(
        doc_scope, sorted({pt.page for pt in pageset if pt.figures and pt.page >= 1})
    )
    if deferred is not None:
        defer_quarantine(conn, doc_id, deferred, "ocr")
        return StageResult(
            next_jobs=[NextJob(stage="figure", doc_id=doc_id)],
            reason_code=region_failed[-1].code if region_failed else None,
        )
    # Gate order, with the coverage trigger REPLACED by the seam's verdict (None = the document returns).
    stopping: list[GateOutcome] = []
    for o in doc_scope:
        if o is not decision.trigger:
            stopping.append(o)
        elif decision.doc_outcome is not None:
            stopping.append(decision.doc_outcome)
    if decision.detail is not None:
        # Fable branch r1 MINOR-1: recorded AFTER the stop is known — a document another doc-scope gate
        # stops is never recorded as "returned" (no hold is written for it).
        reading = decision.detail
        if stopping:
            reading = {
                **reading,
                "held_pages": [],
                "verdict": "doc_scope",
                "stopped_by": [o.code for o in stopping],
            }
        record_coverage_region(conn, doc_id, reading, "ocr")
    if stopping:
        for outcome in stopping:
            apply_quarantine(conn, doc_id, outcome)
        return StageResult(reason_code=stopping[-1].code)
    for held in decision.held:
        apply_quarantine(conn, doc_id, held)
    if decision.held:
        reason = decision.held[-1].code
    else:
        reason = region_failed[-1].code if region_failed else None
    # OI-664 (R-122-43): by here the deferred branch above was already taken (deferral
    # implies a figure exists), so the only remaining figure work would be transcriptions
    # of exported figures — a zero-figure document routes straight to normalize.
    from km.ingest.figure_stage import doc_needs_figure_stage

    next_stage = (
        "figure"
        if doc_needs_figure_stage(
            has_figures=any(pt.figures for pt in pageset), coverage_deferred=False
        )
        else "normalize"
    )
    return StageResult(next_jobs=[NextJob(stage=next_stage, doc_id=doc_id)], reason_code=reason)


def _persist_ocr_figure_drops(
    conn: Connection, doc_id: uuid.UUID, pageset: list[PageText], ctx: StageContext
) -> None:
    """A8 / OI-45: record the page-figure route's drops, MERGED onto parse's array.

    ``documents.meta.graphics_dropped`` is written by two stages for a mixed
    native/scanned document, so the write goes through ``merge_graphics_dropped``, which
    replaces THIS stage's entries and keeps the other's (fold m1: appending duplicated the
    OCR stage's own entries on a forced rerun, and replacing wholesale wiped parse's). The
    audit rows and the ledger event ride the same transaction, exactly as in parse.
    """
    # OI-45 residual (1): the crop route's drops are derived the same way (from the persisted
    # per-box outcomes) and ride the same stage-keyed carriers.
    drops = ocr_page_figure_drops(pageset, ctx.config.toml) + ocr_dots_picture_drops(pageset)
    # Unconditional (fold m2): an empty list is how a re-OCR that recovered every page
    # RETRACTS this stage's previous entries and its share of `graphics_dropped_n`. Only
    # the EVENT carriers below are guarded on there being something to report.
    merge_graphics_dropped(conn, doc_id, drops, "ocr")
    if drops:
        record_drops(conn, doc_id, drops, ctx.config.toml, "ocr")
    _persist_dots_picture_rollup(conn, doc_id, pageset)


#: OI-45 residual (1): the documents.meta key of the crop route's per-document rollup.
DOTS_PICTURE_META_KEY = "ocr_dots_pictures"


def dots_picture_rollup(pageset: list[PageText]) -> dict | None:
    """The per-document rollup of the crop route, derived from the persisted records: pages by
    coordinate predicate (a SHRUNK serve budget would light ``under_fill`` on every departing
    page at once — the in-production alarm beside the serve-time probe, R-109-6) and boxes by
    outcome class. ``None`` when no page carries a dots Picture record."""
    pages = [pt for pt in pageset if pt.hybrid_dots_pictures is not None]
    if not pages:
        return None
    predicate = Counter(
        (pt.hybrid_dots_canvas.predicate if pt.hybrid_dots_canvas else None) or "unreadable"
        for pt in pages
    )
    outcomes: Counter = Counter()
    for pt in pages:
        for row in pt.hybrid_dots_pictures or []:
            outcomes["figure" if re.fullmatch(r"p\d{4}-f\d+", row.outcome) else row.outcome] += 1
    return {
        "pages": len(pages),
        "boxes": sum(outcomes.values()),
        "predicate": dict(predicate),
        "outcomes": dict(outcomes),
    }


def _persist_dots_picture_rollup(
    conn: Connection, doc_id: uuid.UUID, pageset: list[PageText]
) -> None:
    """Idempotent ``documents.meta`` carrier (same transaction as the drops): a rerun that no
    longer sees a Picture page REMOVES the key."""
    rollup = dots_picture_rollup(pageset)
    if rollup is None:
        conn.execute(
            # FOLDS (r2) C5: skip the no-op write on a document that never carried the key.
            sqltext("UPDATE km.documents SET meta = meta - :k WHERE doc_id = :d AND meta ? :k"),
            {"k": DOTS_PICTURE_META_KEY, "d": doc_id},
        )
        return
    conn.execute(
        sqltext("UPDATE km.documents SET meta = meta || CAST(:patch AS jsonb) WHERE doc_id = :d"),
        {"patch": json.dumps({DOTS_PICTURE_META_KEY: rollup}), "d": doc_id},
    )
