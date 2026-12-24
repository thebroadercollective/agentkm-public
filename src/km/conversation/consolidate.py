"""Consolidate (session 141 lane CONSOL; DESIGN.md §6.8 / §7.3, API-CONTRACT.md §4; OI-790, R-141-1 / R-141-2).

One new turn of kind ``consolidated`` that organises and integrates what the conversation's answers said: by topic, not
by turn; duplicates merged; later corrections win; open source disagreements stated; every sentence cited with the
conversation's own numbers; no new search and no new fact. :func:`run_consolidate` is the whole stage; lane TURN calls
it with the turn's context, the CARRIED sources (re-read from the store — never text from an earlier prompt) and the
visible turns.

TWO PATHS (DESIGN §6.8):

* **single** — one call (prompt role ``consolidate``) when the input fits the window AND the expected output (the
  answers' own size) fits the answer part of ``[conversation] consolidate_reasoning_max_tokens``. The message is
  COMPOSE's conversation renderer: ``<conversation>`` (every turn: question + answer, ``correction="true"`` on a
  correcting turn) → ``<sources>`` (the carried blocks, global numbers) → ``<question>`` → language instruction.
* **outline** — otherwise. (1) ONE outline call (role ``consolidate_outline``, thinking OFF, guided JSON) over the
  user texts + the answers split into numbered sentences (no source text); it assigns every sentence ``[turn, i]`` to
  exactly ONE of at most ``consolidate_max_sections`` sections. (2) One section call per section (role
  ``consolidate_section``), IN PARALLEL up to the dispatcher's per-engine cap (``km.common.bounded_run.default_width``
  over the generation alias, never a serial loop: OI-390), each given its sentences and the text of the sources
  those sentences cite. (3) Deterministic assembly: sections in outline order, ``## heading`` + body.

SECTION SIZE (review r1 F1). Every section's expected OUTPUT (its sentences' estimated size) must fit one section
call's answer part (:data:`SECTION_ANSWER_TOKENS`, DESIGN §7.3) — the outline path exists because the whole did not
fit one call. A plan with an oversized section is a coverage-class defect ``section_too_large``: the retry note names
the sections to split; a plan still oversized after the retry is split deterministically into contiguous parts
(:func:`split_oversized_sections`) within ``consolidate_max_sections``; a section still over after that is recorded
(``sections[].over_output_budget``) and warned (:data:`SECTION_OVER_BUDGET_KIND`).

OUTLINE FAILURES (the lane's documented choice). A reply that fails :func:`validate_outline` gets ONE retry whose
note carries the failure CODE only. The latest STRUCTURALLY valid reply of the two is kept (review r1 F5: a usable
first plan is never discarded for a worse retry): if its only defects are COVERAGE defects (a sentence missing or
listed twice, a section too large) it is REPAIRED deterministically (:func:`repair_outline`; a duplicate stays in its
first section, a missing sentence joins the section of its nearest assigned neighbour in the same turn; then the split
above) and the repair is recorded with ``outline.plan_attempt``. When neither reply is structurally valid it FALLS
BACK: to the single call when the single input fits the window (the outline was chosen
only for the expected OUTPUT size, so the single answer may be length-cut — recorded), else to a DETERMINISTIC
outline (contiguous sentence groups in conversation order, sized to the section input budget AND answer part, no headings). Either fallback
is a degradation: ``record["outline"]["degraded"]`` + a ``consolidate_outline_failed`` warning in
:attr:`ConsolidationResult.warnings` (see the lane REPORT: its ``km.degradations`` class is a controller registration).
A client exception (transport, timeout, admission, ``LLMEmptyAnswer``) PROPAGATES from every call — a dead plane is
an error frame, never a degraded consolidation (OI-122).

POST-CHECKS (DESIGN §6.7). Every generated body is checked with today's ``citation_check`` (+ the OI-280
zero-assertion check) against the blocks delivered TO THAT CALL — a section against its own sources, the single call
against the carried set; a failing draft gets ONE regeneration with a correction turn (never streamed), and a still
failing one is ``strip_and_flag``-ed. The assembled whole is checked again against the carried set (asserted: by
construction nothing outside it survives). Report-only records: the duplicate/correction record (a source number cited
in two sections, a correction the outline did not place), the conversation-coverage line (the share of the
conversation's cited numbers the consolidation cites — a code-written blockquote appended last), and the DRAFT-level
no-new-numbers record (numbers a first draft cited that were not delivered to it; DESIGN §11 [R1-F4]: on delivered
answers that rate is 0 by construction).

HEARTBEAT. ``heartbeat()`` runs on the CALLING thread before every call or wave of calls and at every section
completion (``run_fanout``'s calling-thread tick, which is also when a queued section call is submitted); worker
threads never touch it (they carry model I/O only). ``progress_cb(stage, payload)`` likewise runs on the calling
thread.

``record`` holds counts, numbers, coordinates, stamps and hashes — never corpus text — except
``record["post_check"]["uncited_sentences"]``, which mirrors today's ``answers.post_check`` shape (the turn persists
it there, as every answer does).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from km.common.bounded_run import WidthReading, default_width
from km.common.config import generate_model
from km.common.degradations import retrieval as degrade
from km.common.fanout import run_fanout
from km.common.llm import thinking_kwargs
from km.conversation import CarriedSource, ConsolidationResult, TurnContext, TurnView
from km.retrieval.composer import (
    _CONTEXT_CHARS_PER_TOKEN,
    _CONTEXT_MARGIN_TOKENS,
    _CONTEXT_WINDOW_TOKENS,
    _LANGUAGE_INSTRUCTION,
    _LANGUAGE_INSTRUCTION_FALLBACK,
    CiteBlockV2,
    _generate_kwargs,
    neutralize_conversation_tags,
    reasoning_enabled,
    render_conversation_block,
    render_conversation_user_message,
)
from km.retrieval.coverage import (
    CONVERSATION_COVERAGE_TEMPLATES,
    COVERAGE_PREFIX,
    conversation_coverage_heads,
    coverage_language,
    split_coverage_line,
)
from km.retrieval.post_checks import (
    EMPTY_ANSWER_NOTE,
    FLAG_NOTE,
    CitationCheckResult,
    citation_check,
    cited_ids,
    flag_zero_assertion,
    is_zero_assertion_answer,
    split_sentences,
    strip_and_flag,
)
from km.synth.render import est_tokens

__all__ = [
    "OUTLINE_FAILED_KIND",
    "ROLE_OUTLINE",
    "ROLE_SECTION",
    "ROLE_SINGLE",
    "SECTION_ANSWER_TOKENS",
    "SECTION_OVER_BUDGET_KIND",
    "THINKING_RESERVE_TOKENS",
    "Sentence",
    "answer_sentences",
    "consolidation_coverage_heads",
    "conversation_coverage_line",
    "deterministic_outline",
    "outline_output_tokens",
    "outline_schema",
    "render_outline_message",
    "render_section_message",
    "render_single_message",
    "repair_outline",
    "run_consolidate",
    "split_oversized_sections",
    "validate_outline",
]

#: The three prompt roles (``km.common.prompts.ROLE_DIRS``; ``prompts/composer/consolidate*.md``).
ROLE_SINGLE = "consolidate"
ROLE_OUTLINE = "consolidate_outline"
ROLE_SECTION = "consolidate_section"

#: The progress stages (API-CONTRACT §2) — equal to ``km.retrieval.ask``'s constants where those exist (pinned).
STAGE_COMPOSING = "composing"
STAGE_OUTLINING = "outlining"
STAGE_WRITING_SECTION = "writing_section"
STAGE_CHECKING = "checking"
STAGE_REVISING = "revising"

#: ``km.retrieval.ask``'s terminal statuses (pinned equal by test) — ``answers`` / ``answer_status`` vocabulary.
STATUS_CONFIRMED = "confirmed"
STATUS_REPLACED = "replaced"
STATUS_FLAGGED = "flagged"

#: The THINKING share of a reasoning-mode output budget (R-137-3 / slate S2: 2,048 thinking + the answer). Used ONLY
#: to decide whether the expected output fits ONE call's answer part; the call itself asks for the whole budget.
THINKING_RESERVE_TOKENS = 2048

#: DESIGN §7.3 "section calls 8,192 each": the ANSWER part of one section call — Consolidate's OWN value, never
#: ``[composer].max_tokens`` (review r1 F2: the design gives Consolidate its own budget so the composer's shared keys
#: do not govern it). The call asks for this plus :data:`THINKING_RESERVE_TOKENS` when the reasoning lever is on.
#: A named constant because ``[conversation]`` has no key for it (config.py is controller-owned; lane REPORT §7).
SECTION_ANSWER_TOKENS = 8192

#: The outline reply's size model (review r1 F3): the reply is JSON coordinates, so its budget is sized from the
#: schema's need — headings + one ``[t, i]`` pair per sentence + the per-section source lists + headroom — capped by
#: ``consolidate_reasoning_max_tokens``. Generous per-item token costs (a ``[12, 34], `` pair is ~8 characters).
OUTLINE_TOKENS_PER_SENTENCE = 8
OUTLINE_TOKENS_PER_HEADING = 48
OUTLINE_TOKENS_PER_SOURCE = 4
OUTLINE_HEADROOM_TOKENS = 512

#: The wire kind of the warning that a section's expected output is still over its answer part after the
#: deterministic split (review r1 F1) — ``consolidate_max_sections`` leaves no room. Registered as the class
#: ``conversation.consolidate_section_over_budget`` (integration I2); built by the degradations module's builder.
SECTION_OVER_BUDGET_KIND = degrade.WARN_CONV_CONSOLIDATE_SECTION_OVER_BUDGET

#: The wire kind of the outline-fallback warning, registered as the class ``conversation.consolidate_outline_failed``
#: (integration I2, lane REPORT §7 C2): ``record_warnings`` writes its km.degradations row.
OUTLINE_FAILED_KIND = degrade.WARN_CONV_CONSOLIDATE_OUTLINE_FAILED

#: The request text when the user pressed Consolidate without typing (API-CONTRACT §2: ``query`` may be ``""``).
DEFAULT_REQUEST = "Consolidate this conversation into one organised response."

#: Outline validation codes that a deterministic repair can fix (coverage, not structure).
_REPAIRABLE = frozenset({"missing_sentences", "duplicate_sentences"})

#: Element names the consolidate messages add beyond COMPOSE's conversation set — broken in every spliced text so no
#: answer, question or source can open/close one (a forged ``<sentence>`` would read as an assigned sentence).
_CONSOLIDATE_TAG_RE = re.compile(
    r"<(/?)(answers?|sentence|section|max_sections|max_section_tokens)\b", re.IGNORECASE
)
_DOUBLE_BRACKET_RE = re.compile(r"\[\[[^\[\]\n]{0,200}\]\]")
_LIST_MARKER_RE = re.compile(r"^(?:[-*+]|\d{1,3}[.)])\s+")
_TABLE_DELIM_RE = re.compile(r"^\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?$")
_FENCE_RE = re.compile(r"^(?:```|~~~)")
_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)

#: The conversation-coverage line (code-written; the COVERAGE_PREFIX blockquote shape, so every post-check ignores it).
#: The templates live in km.retrieval.coverage (integration I3) so its readers' coverage_heads() list them without
#: importing this module (the lever-dark import rule).
COVERAGE_TEMPLATES: dict[str, str] = CONVERSATION_COVERAGE_TEMPLATES


# ============================================================================ inputs
@dataclass(frozen=True)
class Sentence:
    """One answer sentence as the outline and section calls see it: ``[turn, i]`` coordinates, its text (double-
    bracket dialect removed), the ``[n]`` it carries and whether its turn corrected an earlier question."""

    turn: int
    i: int
    text: str
    cites: tuple[int, ...]
    correction: bool = False

    @property
    def coord(self) -> tuple[int, int]:
        return (self.turn, self.i)


def consolidation_coverage_heads() -> frozenset[str]:
    """The text every :data:`COVERAGE_TEMPLATES` line opens with (before its first placeholder) — the heads a reader
    needs to recognise the conversation-coverage line. ``km.retrieval.coverage.coverage_heads`` lists them (review r1
    F4, integration I3), so ``split_coverage_line`` / ``answer_body`` strip the line too."""
    return conversation_coverage_heads()


def _strip_consolidation_line(markdown: str) -> str:
    """``markdown`` without a LAST line that is the code-written conversation-coverage line (append shape: alone, or
    after one blank line). This module's own readers strip it; anything else is returned unchanged."""
    md = markdown.rstrip()
    last = md.rpartition("\n")[2]
    if not last.startswith(COVERAGE_PREFIX) or not any(
        last[len(COVERAGE_PREFIX) :].startswith(h) for h in consolidation_coverage_heads()
    ):
        return markdown
    if md == last:
        return ""
    body = md[: -len(last)]
    return body[:-2].rstrip() if body.endswith("\n\n") else markdown


def _answer_body(markdown: str | None) -> str:
    """The answer without its code-written lines: the coverage line (``split_coverage_line``'s shape) and the
    ``FLAG_NOTE`` / ``EMPTY_ANSWER_NOTE`` blockquotes. ``[n]`` kept."""
    if not markdown or not markdown.strip():
        return ""
    body, _line = split_coverage_line(markdown.rstrip(), {"coverage": True})
    body = _strip_consolidation_line(body)
    kept = [ln for ln in body.split("\n") if ln.strip() not in (FLAG_NOTE, EMPTY_ANSWER_NOTE)]
    return "\n".join(kept).strip()


def answer_sentences(markdown: str | None) -> list[str]:
    """Split one answer into the units the outline assigns: sentences of paragraphs, list items and blockquotes
    (``post_checks.split_sentences``, the RU-safe rule), each table DATA row, each code fence whole. Headings, table
    header/delimiter rows and the code-written lines are structure, not content, and are skipped. ``[[…]]`` dialect is
    removed from a unit's text (a section must never be shown a claim marker to imitate)."""
    body = _answer_body(markdown)
    units: list[str] = []
    para: list[str] = []
    fence: list[str] = []
    in_fence = False
    last_table_row: int | None = None

    def flush() -> None:
        if para:
            text = " ".join(para).strip()
            para.clear()
            for s in split_sentences(text):
                s = _DOUBLE_BRACKET_RE.sub("", s).strip()
                s = re.sub(r"[ \t]{2,}", " ", s)
                if s:
                    units.append(s)

    for raw in body.split("\n"):
        line = raw.rstrip()
        s = line.strip()
        if in_fence:
            fence.append(line)
            if _FENCE_RE.match(s):
                in_fence = False
                units.append("\n".join(fence))
                fence = []
            continue
        if _FENCE_RE.match(s):
            flush()
            in_fence = True
            fence = [line]
            continue
        if s.startswith(">"):
            s = s.lstrip(">").strip()
        if not s:
            flush()
            last_table_row = None
            continue
        if s.startswith("#"):
            flush()
            continue
        if s.startswith("|"):
            flush()
            if _TABLE_DELIM_RE.match(s):
                # the row just before the delimiter was the HEADER row: structure, not a fact
                if last_table_row is not None and last_table_row == len(units) - 1:
                    units.pop()
                last_table_row = None
                continue
            cleaned = _DOUBLE_BRACKET_RE.sub("", s).strip()
            if cleaned.strip("| "):
                units.append(cleaned)
                last_table_row = len(units) - 1
            continue
        last_table_row = None
        if _LIST_MARKER_RE.match(s):
            flush()
            s = _LIST_MARKER_RE.sub("", s, count=1)
        para.append(s)
    flush()
    if fence:
        units.append("\n".join(fence))
    return units


def _usable(answers: Sequence[TurnView]) -> tuple[list[TurnView], list[dict[str, Any]]]:
    """The turns Consolidate integrates — visible, non-consolidated (DESIGN §4.3: no recursion), with an answer — in
    turn order, plus a record of every excluded turn (index + reason)."""
    used: list[TurnView] = []
    excluded: list[dict[str, Any]] = []
    for t in sorted(answers, key=lambda t: t.turn_index):
        if t.kind == "consolidated":
            excluded.append({"turn": t.turn_index, "reason": "consolidated"})
        elif not _answer_body(t.answer_markdown):
            excluded.append({"turn": t.turn_index, "reason": "no_answer"})
        else:
            used.append(t)
    return used, excluded


def conversation_sentences(
    turns: Sequence[TurnView], corrected: Collection[int] = ()
) -> list[Sentence]:
    """Every answer sentence of ``turns`` in conversation order, with ``[turn, i]`` coordinates (``i`` 0-based within
    the turn) and its cited numbers."""
    out: list[Sentence] = []
    for t in turns:
        for i, text in enumerate(answer_sentences(t.answer_markdown)):
            out.append(
                Sentence(
                    turn=t.turn_index,
                    i=i,
                    text=text,
                    cites=tuple(sorted(cited_ids(text))),
                    correction=t.turn_index in corrected,
                )
            )
    return out


def _block_ref(src: CarriedSource) -> UUID:
    """The CiteBlockV2 ``ref_id`` of a carried source: the identity's uuid, or (a claim row, whose identity ref is the
    claim_id text) the stored payload's holding-chunk ``ref_id``. Never rendered; the post-checks read cite_id/kind."""
    ref = src.identity.ref_id
    if isinstance(ref, UUID):
        return ref
    try:
        return UUID(str(src.payload.get("ref_id")))
    except (ValueError, TypeError, AttributeError):
        return UUID(int=0)


def carried_blocks(sources: Sequence[CarriedSource]) -> tuple[list[CiteBlockV2], list[int]]:
    """The carried sources as citable blocks, ascending by global number, plus the numbers that are NOT available
    (no text to deliver — they cannot be cited this turn). Each block's ``cite_id`` IS the conversation number."""
    blocks: list[CiteBlockV2] = []
    missing: list[int] = []
    seen: set[int] = set()
    for src in sorted(sources, key=lambda s: s.cite_n):
        if src.cite_n in seen:
            raise ValueError(f"carried source number {src.cite_n} appears twice")
        seen.add(src.cite_n)
        if not src.available or src.text is None:
            missing.append(src.cite_n)
            continue
        p = src.payload
        kind = src.identity.kind
        common: dict[str, Any] = {
            "cite_id": src.cite_n,
            "kind": kind,
            "ref_id": _block_ref(src),
            "title": src.title,
            "text": src.text,
        }
        if kind == "page":
            blocks.append(CiteBlockV2(**common, page_kind=p.get("page_kind"), rev=src.identity.rev))
        elif kind == "claim_row":
            blocks.append(
                CiteBlockV2(
                    **common,
                    claim_id=str(src.identity.ref_id),
                    entity=p.get("entity"),
                    attribute=p.get("attribute"),
                    value=p.get("value"),
                    supporting_documents=p.get("supporting_documents"),
                    advisory=p.get("advisory"),
                )
            )
        else:
            blocks.append(
                CiteBlockV2(
                    **common,
                    source_type=p.get("source_type"),
                    language=p.get("language"),
                    page=p.get("page"),
                    visual=bool(p.get("visual", False)),
                )
            )
    return blocks, missing


# ============================================================================ rendering
def _neutral(text: str | None) -> str:
    """Spliced free text with every conversation AND consolidate element name broken."""
    return _CONSOLIDATE_TAG_RE.sub(r"<\1\\\2", neutralize_conversation_tags(text or ""))


def _block(block: CiteBlockV2, facts: bool) -> str:
    return _CONSOLIDATE_TAG_RE.sub(r"<\1\\\2", render_conversation_block(block, facts))


def _language_line(language: str) -> str:
    return _LANGUAGE_INSTRUCTION.get(language, _LANGUAGE_INSTRUCTION_FALLBACK)


_SOURCES_FRAMING = (
    "<!-- the evidence for THIS message: each block's cite is the conversation's number for that source; "
    "cite only these numbers -->"
)


def render_single_message(
    turns: Sequence[TurnView],
    blocks: Sequence[CiteBlockV2],
    *,
    request: str,
    language: str,
    corrected: Collection[int] = (),
) -> str:
    """The single call's user message (``consolidate-v1.md``): COMPOSE's conversation renderer with the whole
    conversation as its history block (every turn's question + answer, ``correction="true"`` on a correcting turn)."""
    parts = ["<conversation>"]
    for t in turns:
        mark = ' correction="true"' if t.turn_index in corrected else ""
        parts.append(f'<turn index="{t.turn_index}"{mark}>')
        parts.append(f"<asked>{_neutral(t.user_text)}</asked>")
        parts.append(f"<answer>\n{_neutral(_answer_body(t.answer_markdown))}\n</answer>")
        parts.append("</turn>")
    parts.append("</conversation>")
    msg = render_conversation_user_message(
        history="\n".join(parts),
        blocks=blocks,
        user_text=request,
        standalone_query=None,
        query_language=language,
    )
    # the outline/section names are not in COMPOSE's block neutraliser: break them inside the rendered blocks too
    return _neutral_blocks(msg, blocks)


def _neutral_blocks(msg: str, blocks: Sequence[CiteBlockV2]) -> str:
    facts = any(b.kind == "claim_row" for b in blocks)
    for b in blocks:
        plain = render_conversation_block(b, facts)
        guarded = _block(b, facts)
        if plain != guarded:
            msg = msg.replace(plain, guarded, 1)
    return msg


def _sentence_line(s: Sentence) -> str:
    mark = ' correction="true"' if s.correction else ""
    return f'<sentence turn="{s.turn}" i="{s.i}"{mark}>{_neutral(s.text)}</sentence>'


def render_outline_message(
    turns: Sequence[TurnView],
    sentences: Sequence[Sentence],
    *,
    max_sections: int,
    max_section_tokens: int,
    language: str,
) -> str:
    """The outline call's user message (``consolidate-outline-v1.md``): every turn's question and its numbered
    sentences, ``<max_sections>``, ``<max_section_tokens>`` (the per-section output bound: one section call's answer
    part, which :func:`validate_outline` enforces as ``section_too_large``), the heading-language instruction. No
    source text."""
    by_turn: dict[int, list[Sentence]] = {}
    for s in sentences:
        by_turn.setdefault(s.turn, []).append(s)
    parts = ["<answers>"]
    for t in turns:
        parts.append(f'<turn index="{t.turn_index}">')
        parts.append(f"<asked>{_neutral(t.user_text)}</asked>")
        parts.extend(_sentence_line(s) for s in by_turn.get(t.turn_index, ()))
        parts.append("</turn>")
    parts.append("</answers>")
    return "\n".join(
        [
            "\n".join(parts),
            "",
            f"<max_sections>{int(max_sections)}</max_sections>",
            f"<max_section_tokens>{int(max_section_tokens)}</max_section_tokens>",
            "",
            f"<instructions>\n{_language_line(language)}\n</instructions>",
        ]
    )


def render_section_message(
    heading: str | None,
    sentences: Sequence[Sentence],
    blocks: Sequence[CiteBlockV2],
    *,
    language: str,
) -> str:
    """One section call's user message (``consolidate-section-v1.md``): heading → assigned sentences → the sources
    they cite → language instruction."""
    facts = any(b.kind == "claim_row" for b in blocks)
    return "\n\n".join(
        [
            f"<section>{_neutral(heading or '')}</section>",
            "<answers>\n" + "\n".join(_sentence_line(s) for s in sentences) + "\n</answers>",
            "<sources>\n"
            + "\n".join([_SOURCES_FRAMING, *(_block(b, facts) for b in blocks)])
            + "\n</sources>",
            f"<instructions>\n{_language_line(language)}\n</instructions>",
        ]
    )


# ============================================================================ outline
def outline_schema(max_sections: int) -> dict[str, Any]:
    """The guided-JSON schema of the outline reply. :func:`validate_outline` re-checks all of it."""
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["sections"],
        "properties": {
            "sections": {
                "type": "array",
                "minItems": 1,
                "maxItems": int(max_sections),
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["heading", "sentences", "sources"],
                    "properties": {
                        "heading": {"type": "string", "minLength": 1},
                        "sentences": {
                            "type": "array",
                            "minItems": 1,
                            "items": {
                                "type": "array",
                                "items": {"type": "integer"},
                                "minItems": 2,
                                "maxItems": 2,
                            },
                        },
                        "sources": {"type": "array", "items": {"type": "integer"}},
                    },
                },
            }
        },
    }


@dataclass(frozen=True)
class OutlineSection:
    """One planned section. ``continued`` marks a later part of a section the deterministic split cut in two (review
    r1 F1): its writer still sees the heading (the topic), the assembly prints the heading only on the first part."""

    heading: str | None
    coords: tuple[tuple[int, int], ...]
    model_sources: tuple[int, ...] = ()
    continued: bool = False


@dataclass(frozen=True)
class OutlineCheck:
    """:func:`validate_outline`'s verdict. ``sections`` is set when the reply is STRUCTURALLY valid (even if it has
    coverage defects); ``code`` is ``""`` only when it is valid outright."""

    code: str
    sections: tuple[OutlineSection, ...] | None = None
    missing: tuple[tuple[int, int], ...] = ()
    duplicates: tuple[tuple[int, int], ...] = ()


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def validate_outline(
    text: str, coords: Sequence[tuple[int, int]], *, max_sections: int
) -> OutlineCheck:
    """Check one outline reply. Structural codes (no plan usable): ``unparseable``, ``schema_invalid``,
    ``too_many_sections``, ``empty_section``, ``empty_heading``, ``unknown_sentence``. Coverage codes (the plan is
    returned; :func:`repair_outline` can fix it): ``missing_sentences``, ``duplicate_sentences``."""
    s = text.strip()
    m = _JSON_FENCE_RE.match(s)
    if m:
        s = m.group(1)
    try:
        obj = json.loads(s)
    except (json.JSONDecodeError, RecursionError):
        return OutlineCheck("unparseable")
    if (
        not isinstance(obj, dict)
        or set(obj) != {"sections"}
        or not isinstance(obj["sections"], list)
    ):
        return OutlineCheck("schema_invalid")
    raw = obj["sections"]
    if not raw:
        return OutlineCheck("empty_section")
    if len(raw) > max_sections:
        return OutlineCheck("too_many_sections")
    known = set(coords)
    sections: list[OutlineSection] = []
    for sec in raw:
        if not isinstance(sec, dict) or set(sec) != {"heading", "sentences", "sources"}:
            return OutlineCheck("schema_invalid")
        heading, sents, srcs = sec["heading"], sec["sentences"], sec["sources"]
        if (
            not isinstance(heading, str)
            or not isinstance(sents, list)
            or not isinstance(srcs, list)
        ):
            return OutlineCheck("schema_invalid")
        if not all(_is_int(n) for n in srcs):
            return OutlineCheck("schema_invalid")
        pairs: list[tuple[int, int]] = []
        for p in sents:
            if not isinstance(p, list) or len(p) != 2 or not all(_is_int(x) for x in p):
                return OutlineCheck("schema_invalid")
            pairs.append((p[0], p[1]))
        if not heading.strip():
            return OutlineCheck("empty_heading")
        if not pairs:
            return OutlineCheck("empty_section")
        if any(c not in known for c in pairs):
            return OutlineCheck("unknown_sentence")
        sections.append(OutlineSection(heading.strip(), tuple(pairs), tuple(srcs)))
    seen: set[tuple[int, int]] = set()
    dups: list[tuple[int, int]] = []
    for sec in sections:
        for c in sec.coords:
            if c in seen:
                dups.append(c)
            seen.add(c)
    missing = tuple(c for c in coords if c not in seen)
    code = "missing_sentences" if missing else ("duplicate_sentences" if dups else "")
    return OutlineCheck(code, tuple(sections), missing, tuple(dups))


def repair_outline(
    check: OutlineCheck, coords: Sequence[tuple[int, int]]
) -> tuple[tuple[OutlineSection, ...], dict[str, Any]]:
    """Make a structurally valid plan assign every sentence to exactly ONE section: a duplicate stays only in the
    FIRST section listing it; a missing sentence joins the section of its nearest ASSIGNED neighbour in the same turn
    (preceding first, then following), else the first section. Within a section the order is conversation order."""
    assert check.sections is not None
    order = {c: n for n, c in enumerate(coords)}
    owner: dict[tuple[int, int], int] = {}
    for k, sec in enumerate(check.sections):
        for c in sec.coords:
            owner.setdefault(c, k)
    placed: list[dict[str, Any]] = []
    for c in coords:
        if c in owner:
            continue
        same_turn = [d for d in coords if d[0] == c[0] and d in owner]
        before = [d for d in same_turn if d[1] < c[1]]
        after = [d for d in same_turn if d[1] > c[1]]
        if before:
            k = owner[max(before, key=lambda d: d[1])]
        elif after:
            k = owner[min(after, key=lambda d: d[1])]
        else:
            k = 0
        owner[c] = k
        placed.append({"sentence": list(c), "section": k})
    out: list[OutlineSection] = []
    for k, sec in enumerate(check.sections):
        mine = sorted((c for c, o in owner.items() if o == k), key=lambda c: order[c])
        out.append(OutlineSection(sec.heading, tuple(mine), sec.model_sources))
    kept = tuple(s for s in out if s.coords)
    return kept, {
        "duplicates_removed": [list(c) for c in check.duplicates],
        "missing_placed": placed,
        "empty_sections_dropped": len(out) - len(kept),
    }


def deterministic_outline(
    sentences: Sequence[Sentence],
    *,
    cost: Callable[[Sequence[Sentence]], int],
    budget: int,
    max_sections: int,
    out_cost: Callable[[Sequence[Sentence]], int] | None = None,
    out_budget: int | None = None,
) -> tuple[OutlineSection, ...]:
    """The fallback plan: contiguous groups in conversation order, each grown while its INPUT ``cost(group) <=
    budget`` AND (when given) its expected OUTPUT ``out_cost(group) <= out_budget`` (review r1 F1: a group must also
    be writable within one section call's answer part), at most ``max_sections`` groups (when more would be needed,
    equal-count groups — some then over budget, recorded by the caller). No headings: the plan knows no topics."""

    def fits(group: Sequence[Sentence]) -> bool:
        if cost(group) > budget:
            return False
        return out_cost is None or out_budget is None or out_cost(group) <= out_budget

    groups: list[list[Sentence]] = []
    for s in sentences:
        if groups and fits([*groups[-1], s]):
            groups[-1].append(s)
        else:
            groups.append([s])
    if len(groups) > max_sections:
        n = len(sentences)
        size = math.ceil(n / max_sections)
        groups = [list(sentences[i : i + size]) for i in range(0, n, size)]
    return tuple(OutlineSection(None, tuple(s.coord for s in g)) for g in groups if g)


def split_oversized_sections(
    sections: Sequence[OutlineSection],
    *,
    out_cost: Callable[[Sequence[tuple[int, int]]], int],
    out_budget: int,
    max_sections: int,
) -> tuple[tuple[OutlineSection, ...], dict[str, Any]]:
    """Cut every section whose expected OUTPUT ``out_cost(coords) > out_budget`` into contiguous parts (its own sentence
    order) that each fit, while the plan stays within ``max_sections`` (review r1 F1). Parts after the first are
    ``continued``. When the cap leaves too little room, a section gets the parts the room allows (equal-count) and may
    stay over budget — the caller records and warns. A single sentence over the budget is one part on its own."""
    room = max_sections - len(sections)
    out: list[OutlineSection] = []
    splits: list[dict[str, Any]] = []
    for k, sec in enumerate(sections):
        if out_cost(sec.coords) <= out_budget:
            out.append(sec)
            continue
        parts: list[list[tuple[int, int]]] = []
        for c in sec.coords:
            if parts and out_cost([*parts[-1], c]) <= out_budget:
                parts[-1].append(c)
            else:
                parts.append([c])
        if len(parts) - 1 > room:
            n_parts = room + 1
            size = math.ceil(len(sec.coords) / n_parts)
            parts = [list(sec.coords[i : i + size]) for i in range(0, len(sec.coords), size)]
        room -= len(parts) - 1
        out.extend(
            OutlineSection(
                sec.heading, tuple(p), sec.model_sources, continued=sec.continued or j > 0
            )
            for j, p in enumerate(parts)
        )
        if len(parts) > 1:
            splits.append({"section": k + 1, "parts": len(parts)})
    return tuple(out), {"split": splits, "sections_after": len(out)}


def outline_output_tokens(n_sentences: int, n_sources: int, max_sections: int, cap: int) -> int:
    """The outline call's output budget (review r1 F3): what its JSON reply can need — every sentence's ``[t, i]``
    pair once, ``max_sections`` headings, every source listed in every section, headroom — never more than ``cap``
    (``consolidate_reasoning_max_tokens``). The outline is the LONG-conversation path, so every token not reserved
    for output is input room under the window."""
    need = (
        n_sentences * OUTLINE_TOKENS_PER_SENTENCE
        + max_sections * (OUTLINE_TOKENS_PER_HEADING + n_sources * OUTLINE_TOKENS_PER_SOURCE)
        + OUTLINE_HEADROOM_TOKENS
    )
    return max(1, min(int(cap), need))


# ============================================================================ budgets
@dataclass(frozen=True)
class Budget:
    """The window arithmetic of one consolidation (``[composer]`` window/margin/chars-per-token, as the composer)."""

    window: int
    margin: int
    cpt: float
    reasoning: bool
    single_out: int
    outline_out: int
    section_out: int

    def est(self, text: str) -> int:
        return math.ceil(est_tokens(text, self.cpt))

    def input_budget(self, out: int, system_text: str) -> int:
        return self.window - self.margin - out - self.est(system_text)

    def answer_part(self, out: int) -> int:
        return out - (THINKING_RESERVE_TOKENS if self.reasoning else 0)

    def as_record(self) -> dict[str, Any]:
        return {
            "window": self.window,
            "margin": self.margin,
            "chars_per_token": self.cpt,
            "reasoning": self.reasoning,
            "single_out": self.single_out,
            "outline_out": self.outline_out,
            "section_out": self.section_out,
            "thinking_reserve": THINKING_RESERVE_TOKENS if self.reasoning else 0,
        }


def _budget(cfg: Any, consolidate_out: int, outline_out: int | None = None) -> Budget:
    """``consolidate_out`` = ``[conversation] consolidate_reasoning_max_tokens`` (the single call); ``outline_out`` =
    :func:`outline_output_tokens` (defaults to the single budget when not sized); a section call = DESIGN §7.3's
    :data:`SECTION_ANSWER_TOKENS` answer part + the thinking reserve when the lever is on — never the composer's."""
    composer = cfg.toml.get("composer", {})
    reasoning = reasoning_enabled(cfg)
    return Budget(
        window=int(composer.get("context_window_tokens", _CONTEXT_WINDOW_TOKENS)),
        margin=int(composer.get("context_margin_tokens", _CONTEXT_MARGIN_TOKENS)),
        cpt=float(composer.get("context_chars_per_token", _CONTEXT_CHARS_PER_TOKEN)),
        reasoning=reasoning,
        single_out=consolidate_out,
        outline_out=consolidate_out if outline_out is None else outline_out,
        section_out=SECTION_ANSWER_TOKENS + (THINKING_RESERVE_TOKENS if reasoning else 0),
    )


# ============================================================================ calls
def _no_cache() -> dict[str, Any]:
    return {"cache": {"no-cache": True}}


def _write(llm: Any, cfg: Any, messages: list[dict[str, str]], *, model: str, budget: int) -> str:
    """ONE writing call (single or section): the composer's lever helper decides thinking (both values explicit on the
    wire) and adds the cache bust; the budget is Consolidate's own and also caps the D-IMPL-13 retry. Every client
    exception propagates."""
    temperature = float(cfg.toml.get("composer", {}).get("temperature", 0.2))
    return llm.generate(
        messages,
        model=model,
        temperature=temperature,
        **{
            **_generate_kwargs(cfg, budget, streaming=False),
            "max_tokens": budget,
            "max_retry_tokens": budget,
        },
    )


def _outline_call(
    llm: Any, messages: list[dict[str, str]], *, model: str, max_tokens: int, schema: dict[str, Any]
) -> tuple[str, str]:
    """ONE outline call: thinking OFF, temperature 0, guided JSON (``response_format`` json_schema, strict) + the OI-57
    cache bust. Every client exception propagates."""
    text, finish_reason, _stop = llm.generate_verbose(
        messages,
        model=model,
        max_tokens=max_tokens,
        temperature=0.0,
        extra_body={
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "km_consolidate_outline", "schema": schema, "strict": True},
            },
            **_no_cache(),
            **thinking_kwargs(False),
        },
        max_retry_tokens=max_tokens,
    )
    return text, str(finish_reason)


def _outline_retry_note(code: str, oversized: Sequence[int] = ()) -> dict[str, str]:
    """The retry note: the failure CODE only (never reply or corpus text), plus — when sections were too large to
    write in one section call (review r1 F1) — their 1-based numbers."""
    shorter = " Keep it compact: it was cut off." if code == "truncated" else ""
    if oversized:
        nums = ", ".join(str(k + 1) for k in oversized)
        shorter += (
            f" Split section(s) {nums}: each exceeds the per-section size; use more, smaller sections"
            " within max_sections."
        )
    return {
        "role": "user",
        "content": (
            f"Your previous reply could not be used ({code}). Reply again with only the JSON object. Assign EVERY "
            "sentence [turn, i] to exactly one section, use only the sentences given, and respect max_sections."
            f"{shorter}"
        ),
    }


def _feedback(check: CitationCheckResult, *, zero_assertion: bool) -> str:
    """The regeneration's correction turn (the OI-28 D3 shape, worded for a consolidation)."""
    parts: list[str] = []
    if zero_assertion:
        parts.append(
            "The previous draft contained no statement at all — only citation markers. Write full sentences, each "
            "fact sentence ending with its [n] citation."
        )
    if check.uncited_sentences:
        listed = "; ".join(f'"{s}"' for s in check.uncited_sentences[:10])
        parts.append(
            f"The previous draft had fact sentences with no valid citation: {listed}. Every fact sentence MUST end "
            "with [n] naming a block in <sources>."
        )
    if check.unresolved_refs:
        parts.append(
            f"These cite ids were used but are not in <sources>: {list(check.unresolved_refs)}. Cite ONLY the ids "
            "of the blocks in <sources> of this message."
        )
    if check.dialect_markers:
        parts.append(
            f"Remove the forbidden double-bracket markers {', '.join(check.dialect_markers[:10])}: citations are "
            "written ONLY as [n]."
        )
    return " ".join(parts)


#: OI-212 bounds (``km.retrieval.ask.ATTEMPT_MAX_*``, pinned equal by test).
_ATTEMPT_MAX_SENTENCES = 10
_ATTEMPT_MAX_SENTENCE_CHARS = 400


def _attempt_record(
    attempt: int, check: CitationCheckResult, *, regenerated: bool, zero_assertion: bool
) -> dict[str, Any]:
    """One ``attempt_details`` entry, in ``km.retrieval.ask._attempt_record``'s key set (pinned equal by test)."""
    sentences = list(check.uncited_sentences)
    kept = [
        s[:_ATTEMPT_MAX_SENTENCE_CHARS] + "…" if len(s) > _ATTEMPT_MAX_SENTENCE_CHARS else s
        for s in sentences[:_ATTEMPT_MAX_SENTENCES]
    ]
    truncated = len(sentences) > _ATTEMPT_MAX_SENTENCES or any(
        len(s) > _ATTEMPT_MAX_SENTENCE_CHARS for s in sentences[:_ATTEMPT_MAX_SENTENCES]
    )
    return {
        "attempt": attempt,
        "citation_ok": bool(check.ok),
        "unresolved_refs": list(check.unresolved_refs),
        "uncited_sentences": kept,
        "uncited_sentences_total": len(sentences),
        "uncited_sentences_truncated": truncated,
        "tension_ok": None,
        "missing_tension_ids": [],
        "dialect_markers": list(check.dialect_markers)[:10],
        "zero_assertion": bool(zero_assertion),
        "page_only": None,
        "regenerated": regenerated,
    }


@dataclass
class _Piece:
    """One generated body (the single answer, or one section) through draft → check → (regen) → final."""

    label: str
    messages: list[dict[str, str]]
    blocks: list[CiteBlockV2]
    budget: int
    draft: str = ""
    check: CitationCheckResult | None = None
    zero: bool = False
    attempts: list[dict[str, Any]] = field(default_factory=list)
    draft_new_numbers: list[int] = field(default_factory=list)
    final: str = ""
    status: str = STATUS_CONFIRMED

    @property
    def delivered(self) -> set[int]:
        return {b.cite_id for b in self.blocks}

    def take_draft(self, text: str) -> None:
        self.draft = text
        self.check = citation_check(text, self.blocks)
        self.zero = is_zero_assertion_answer(text)
        self.draft_new_numbers = sorted(cited_ids(text) - self.delivered)
        self.attempts.append(
            _attempt_record(1, self.check, regenerated=self.needs_regen, zero_assertion=self.zero)
        )
        if not self.needs_regen:
            self.final, self.status = text, STATUS_CONFIRMED

    @property
    def needs_regen(self) -> bool:
        assert self.check is not None
        return not self.check.ok or self.zero

    def regen_messages(self) -> list[dict[str, str]]:
        assert self.check is not None
        fb = _feedback(self.check, zero_assertion=self.zero)
        return [*self.messages, {"role": "user", "content": f"<correction>\n{fb}\n</correction>"}]

    def take_retry(self, text: str) -> None:
        check = citation_check(text, self.blocks)
        zero = is_zero_assertion_answer(text)
        self.attempts.append(_attempt_record(2, check, regenerated=False, zero_assertion=zero))
        self.check, self.zero = check, zero
        if check.ok and not zero:
            self.final, self.status = text, STATUS_REPLACED
        elif check.ok:
            self.final, self.status = flag_zero_assertion(text), STATUS_FLAGGED
        else:
            self.final, self.status = strip_and_flag(text, check), STATUS_FLAGGED

    def record(self) -> dict[str, Any]:
        assert self.check is not None
        return {
            "label": self.label,
            "status": self.status,
            "attempts": len(self.attempts),
            "delivered": sorted(self.delivered),
            "draft_new_numbers": self.draft_new_numbers,
            "final_cited": sorted(cited_ids(self.final)),
            "budget": self.budget,
        }


def _strip_flag_note(markdown: str) -> str:
    """A section body without the per-call warning note (the assembly appends ONE note for the whole answer)."""
    md = markdown.rstrip()
    for note in (FLAG_NOTE, EMPTY_ANSWER_NOTE):
        if md == note:
            return ""
        if md.endswith("\n\n" + note):
            md = md[: -len(note) - 2].rstrip()
    return md


# ============================================================================ coverage line
def conversation_coverage_line(cited: int, total: int, language: str) -> str:
    """The code-written conversation-coverage line (DESIGN §6.7): how many of the conversation's cited numbers the
    consolidation cites. A ``COVERAGE_PREFIX`` blockquote: invisible to every post-check, no ``[n]``."""
    lang = coverage_language(language)
    tpl = COVERAGE_TEMPLATES.get(lang, COVERAGE_TEMPLATES["en"])
    return COVERAGE_PREFIX + tpl.format(cited=cited, total=total)


def _heading(text: str) -> str:
    """An outline heading made safe as a ``##`` line: one line, no ``[n]`` lookalike, no markup openers."""
    t = re.sub(r"\s+", " ", text).strip().lstrip("#").strip()
    t = t.replace("[", "(").replace("]", ")")
    return t[:120]


# ============================================================================ the stage
def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


#: The width reader (``default_width`` over the generation alias). A module attribute so tests inject a fake reading
#: instead of reading a live dispatcher's ``/status``.
_read_width: Callable[[Sequence[str]], WidthReading] = default_width


def run_consolidate(
    ctx: TurnContext,
    sources: Sequence[CarriedSource],
    answers: Sequence[TurnView],
    llm: Any,
    *,
    progress_cb: Callable[[str, dict], None],
    heartbeat: Callable[[], None],
    corrected_turns: Collection[int] = (),
) -> ConsolidationResult:
    """Consolidate the conversation (DESIGN §6.8; API-CONTRACT §4).

    ``ctx.cfg`` is the process ``Config`` (prompts, ``[composer]`` window, the reasoning lever); ``ctx.conv`` the
    ``[conversation]`` section. ``sources`` = the carried union of the numbers the answers cited, re-read from the
    store; ``answers`` = the visible turns (consolidated turns and turns without an answer are excluded here and
    recorded). ``corrected_turns`` (optional, contract note in the lane REPORT) = the turn indices whose
    interpretation read ``correction`` — marked ``correction="true"`` for the prompts; TurnView carries no flag.

    Raises ``ValueError`` when no turn has an answer to consolidate. LLM client exceptions PROPAGATE.
    """
    from km.common.prompts import resolve_prompt

    t0 = time.monotonic()
    cfg = ctx.cfg
    conv = ctx.conv
    turns, excluded = _usable(answers)
    if not turns:
        raise ValueError(
            "run_consolidate: no visible non-consolidated turn has an answer to consolidate"
        )
    corrected = frozenset(int(t) for t in corrected_turns)
    language = ctx.answer_language or ctx.query_language
    request = (ctx.user_text or "").strip() or DEFAULT_REQUEST
    alias = generate_model(cfg)
    blocks, missing = carried_blocks(sources)
    carried = {b.cite_id for b in blocks}
    by_n = {b.cite_id: b for b in blocks}
    sentences = conversation_sentences(turns, corrected)
    budget = _budget(
        cfg,
        conv.consolidate_reasoning_max_tokens,
        outline_output_tokens(
            len(sentences),
            len(blocks),
            conv.consolidate_max_sections,
            conv.consolidate_reasoning_max_tokens,
        ),
    )
    conversation_cited = sorted(set().union(*(set(t.cited_numbers) for t in turns)))

    single_prompt = resolve_prompt(cfg, ROLE_SINGLE, alias)
    single_msg = render_single_message(
        turns, blocks, request=request, language=language, corrected=corrected
    )
    single_in = budget.est(single_msg)
    single_budget = budget.input_budget(budget.single_out, single_prompt.text)
    expected_out = sum(budget.est(_answer_body(t.answer_markdown)) for t in turns)
    fits_input = single_in <= single_budget
    fits_output = expected_out <= budget.answer_part(budget.single_out)

    record: dict[str, Any] = {
        "model": alias,
        "budget": budget.as_record(),
        "inputs": {
            "turns": [t.turn_index for t in turns],
            "excluded_turns": excluded,
            "corrected_turns": sorted(corrected & {t.turn_index for t in turns}),
            "sentences": len(sentences),
            "carried": sorted(carried),
            "missing": missing,
            "conversation_cited": conversation_cited,
            "cited_not_carried": sorted(set(conversation_cited) - carried - set(missing)),
        },
        "fit": {
            "single_input_est": single_in,
            "single_input_budget": single_budget,
            "expected_output_est": expected_out,
            "answer_part": budget.answer_part(budget.single_out),
            "fits_input": fits_input,
            "fits_output": fits_output,
        },
        "prompts": {ROLE_SINGLE: single_prompt.as_stamp()},
    }
    warnings: list[Mapping[str, Any]] = []

    def run_single(degraded_from_outline: bool) -> list[_Piece]:
        heartbeat()
        progress_cb(STAGE_COMPOSING, {})
        piece = _Piece(
            "single",
            [
                {"role": "system", "content": single_prompt.text},
                {"role": "user", "content": single_msg},
            ],
            blocks,
            budget.single_out,
        )
        piece.take_draft(_write(llm, cfg, piece.messages, model=alias, budget=budget.single_out))
        progress_cb(STAGE_CHECKING, {})
        if piece.needs_regen:
            heartbeat()
            progress_cb(STAGE_REVISING, {})
            piece.take_retry(
                _write(llm, cfg, piece.regen_messages(), model=alias, budget=budget.single_out)
            )
            progress_cb(STAGE_CHECKING, {})
        record["mode"] = "single"
        record["single_after_outline_failure"] = degraded_from_outline
        return [piece]

    pieces: list[_Piece]
    plan: tuple[OutlineSection, ...] = ()
    headings = True
    if fits_input and fits_output:
        pieces = run_single(False)
    else:
        pieces, plan, headings = _run_outline(
            ctx_language=language,
            turns=turns,
            sentences=sentences,
            blocks_by_n=by_n,
            budget=budget,
            conv_max_sections=conv.consolidate_max_sections,
            cfg=cfg,
            llm=llm,
            alias=alias,
            fits_input=fits_input,
            record=record,
            warnings=warnings,
            progress_cb=progress_cb,
            heartbeat=heartbeat,
            run_single=run_single,
            resolve=lambda role: resolve_prompt(cfg, role, alias),
        )

    # ---------------------------------------------------------------- assembly (deterministic)
    flagged = any(p.status == STATUS_FLAGGED for p in pieces)
    if record["mode"] == "single":
        body = _strip_flag_note(pieces[0].final)
    else:
        parts: list[str] = []
        for p, sec in zip(pieces, plan, strict=True):
            text = _strip_flag_note(p.final)
            if not text:
                continue
            if headings and sec.heading and not sec.continued and len(plan) > 1:
                parts.append(f"## {_heading(sec.heading)}\n\n{text}")
            else:
                parts.append(text)
        body = "\n\n".join(parts)

    # the whole against the carried set (asserted: every section was checked against a subset of it)
    whole = citation_check(body, blocks)
    zero_whole = is_zero_assertion_answer(body)
    record["whole_check"] = {
        "citation_ok": whole.ok,
        "unresolved_refs": list(whole.unresolved_refs),
        "uncited_sentences_total": len(whole.uncited_sentences),
        "zero_assertion": zero_whole,
        "cited_subset_of_carried": cited_ids(body) <= carried,
    }
    if not whole.ok:
        body = _strip_flag_note(strip_and_flag(body, whole))
        flagged = True
    if not body.strip() or is_zero_assertion_answer(body):
        markdown = flag_zero_assertion(body)
        flagged = True
    else:
        markdown = f"{body}\n\n{FLAG_NOTE}" if flagged else body

    cited = sorted(cited_ids(markdown))
    status = (
        STATUS_FLAGGED
        if flagged
        else STATUS_REPLACED
        if any(p.status == STATUS_REPLACED for p in pieces)
        else STATUS_CONFIRMED
    )

    # ---------------------------------------------------------------- report-only records
    conv_set = set(conversation_cited)
    hit = sorted(conv_set & set(cited))
    record["coverage"] = {
        "conversation_cited": len(conv_set),
        "cited": len(hit),
        "share": round(len(hit) / len(conv_set), 4) if conv_set else None,
        "not_cited": sorted(conv_set - set(cited)),
    }
    delivered_zero = is_zero_assertion_answer(_strip_flag_note(markdown))
    line = conversation_coverage_line(len(hit), len(conv_set), language)
    markdown = f"{markdown.rstrip()}\n\n{line}"

    drafts_new = [p for p in pieces if p.draft_new_numbers]
    record["no_new_numbers"] = {
        "drafts": len(pieces),
        "drafts_with_new_numbers": len(drafts_new),
        "new_numbers": sorted({n for p in pieces for n in p.draft_new_numbers}),
        "outside_carried": sorted({n for p in pieces for n in p.draft_new_numbers} - carried),
        "delivered_cites_outside_carried": sorted(set(cited) - carried),
    }
    if record["mode"] == "outline":
        in_sections: dict[int, list[int]] = {}
        for k, p in enumerate(pieces):
            for n in cited_ids(p.final):
                in_sections.setdefault(n, []).append(k)
        record.setdefault("duplicates", {})["cited_in_multiple_sections"] = {
            str(n): ks for n, ks in sorted(in_sections.items()) if len(ks) > 1
        }
    record["pieces"] = [p.record() for p in pieces]
    attempts = 2 if any(len(p.attempts) > 1 for p in pieces) else 1
    last = pieces[-1].check if len(pieces) == 1 else whole
    assert last is not None
    record["post_check"] = {
        "empty_selection": False,
        "ok": not flagged,
        "zero_assertion": delivered_zero,
        "unresolved_refs": list(last.unresolved_refs),
        "uncited_sentences": list(last.uncited_sentences),
        "dialect_markers": list(last.dialect_markers),
        "tension_ok": True,
        "attempts": attempts,
        "attempt_details": [{**a, "piece": p.label} for p in pieces for a in p.attempts],
        "consolidation": True,
    }
    record["status"] = status
    record["markdown_sha256"] = _sha(markdown)
    record["latency_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
    return ConsolidationResult(
        markdown=markdown,
        mode=record["mode"],
        sections=len(pieces),
        cited_numbers=tuple(cited),
        warnings=tuple(warnings),
        record=record,
    )


def _outline_warning(reason: str, fallback: str) -> dict[str, Any]:
    return degrade.consolidate_outline_failed_warning(reason, fallback)


def _run_outline(
    *,
    ctx_language: str,
    turns: Sequence[TurnView],
    sentences: Sequence[Sentence],
    blocks_by_n: Mapping[int, CiteBlockV2],
    budget: Budget,
    conv_max_sections: int,
    cfg: Any,
    llm: Any,
    alias: str,
    fits_input: bool,
    record: dict[str, Any],
    warnings: list[Mapping[str, Any]],
    progress_cb: Callable[[str, dict], None],
    heartbeat: Callable[[], None],
    run_single: Callable[[bool], list[_Piece]],
    resolve: Callable[[str], Any],
) -> tuple[list[_Piece], tuple[OutlineSection, ...], bool]:
    """The outline → sections path. Returns the pieces, the plan they follow and whether headings are used."""
    outline_prompt = resolve(ROLE_OUTLINE)
    section_prompt = resolve(ROLE_SECTION)
    record["prompts"][ROLE_OUTLINE] = outline_prompt.as_stamp()
    record["prompts"][ROLE_SECTION] = section_prompt.as_stamp()
    coords = [s.coord for s in sentences]
    by_coord = {s.coord: s for s in sentences}
    max_sections = conv_max_sections
    schema = outline_schema(max_sections)
    # a section's expected OUTPUT (its sentences' own size, the estimator of fit.expected_output_est) must fit one
    # section call's answer part (review r1 F1): the outline path exists because the whole did not fit one call.
    # The bound is stated to the planner too (integration I1), so a first reply can respect it.
    out_limit = budget.answer_part(budget.section_out)
    outline_msg = render_outline_message(
        turns,
        sentences,
        max_sections=max_sections,
        max_section_tokens=out_limit,
        language=ctx_language,
    )
    messages = [
        {"role": "system", "content": outline_prompt.text},
        {"role": "user", "content": outline_msg},
    ]
    orec: dict[str, Any] = {
        "input_est": budget.est(outline_msg),
        "input_budget": budget.input_budget(budget.outline_out, outline_prompt.text),
        "max_sections": max_sections,
        "calls": [],
        "degraded": False,
    }
    record["outline"] = orec

    def out_est_coords(cs_: Sequence[tuple[int, int]]) -> int:
        return budget.est("\n".join(by_coord[c].text for c in cs_))

    def oversized(secs: Sequence[OutlineSection]) -> list[int]:
        return [k for k, sec in enumerate(secs) if out_est_coords(sec.coords) > out_limit]

    plan: tuple[OutlineSection, ...] | None = None
    best: tuple[int, OutlineCheck] | None = (
        None  # the latest STRUCTURALLY valid reply (review r1 F5)
    )
    code = ""
    big: list[int] = []
    for attempt in range(2):
        heartbeat()
        progress_cb(STAGE_OUTLINING, {})
        msgs = messages if attempt == 0 else [*messages, _outline_retry_note(code, big)]
        text, finish = _outline_call(
            llm, msgs, model=alias, max_tokens=budget.outline_out, schema=schema
        )
        check = validate_outline(text, coords, max_sections=max_sections)
        code = check.code
        big = oversized(check.sections) if check.sections is not None else []
        if not code and big:
            code = "section_too_large"
        if code and check.sections is None and finish == "length":
            code = "truncated"
        orec["calls"].append(
            {
                "finish_reason": finish,
                "reply_sha256": _sha(text),
                "reply_chars": len(text),
                "outcome": code or "ok",
                "missing": len(check.missing),
                "duplicates": len(check.duplicates),
                "oversized_sections": len(big),
            }
        )
        if not code:
            assert check.sections is not None
            plan = check.sections
            orec["plan_attempt"] = attempt
            break
        if check.sections is not None:
            best = (attempt, check)
    if plan is None and best is not None:
        # a structurally valid reply is never discarded for a worse retry: repair its coverage, split it below
        attempt_k, chk = best
        if chk.code in _REPAIRABLE:
            plan, repair = repair_outline(chk, coords)
            orec["repaired"] = repair
        else:
            assert chk.sections is not None
            plan = chk.sections
        orec["plan_attempt"] = attempt_k
    if plan is not None and oversized(plan):
        plan, split = split_oversized_sections(
            plan, out_cost=out_est_coords, out_budget=out_limit, max_sections=max_sections
        )
        orec["split"] = split
    if plan is None:
        orec.update(degraded=True, fallback_reason=code)
        if fits_input:
            orec["fallback"] = "single"
            warnings.append(_outline_warning(code, "single"))
            pieces = run_single(True)
            record["mode"] = "single"
            return pieces, (), False
        orec["fallback"] = "deterministic"
        warnings.append(_outline_warning(code, "deterministic"))
    record["mode"] = "outline"

    section_budget = budget.input_budget(budget.section_out, section_prompt.text)

    def sec_blocks(sents: Sequence[Sentence]) -> list[CiteBlockV2]:
        nums = sorted({n for s in sents for n in s.cites if n in blocks_by_n})
        return [blocks_by_n[n] for n in nums]

    def sec_message(heading: str | None, sents: Sequence[Sentence]) -> str:
        return render_section_message(heading, sents, sec_blocks(sents), language=ctx_language)

    headings = True
    if plan is None:
        headings = False
        plan = deterministic_outline(
            sentences,
            cost=lambda g: budget.est(sec_message(None, g)),
            budget=section_budget,
            max_sections=max_sections,
            out_cost=lambda g: out_est_coords([s.coord for s in g]),
            out_budget=out_limit,
        )
        orec["deterministic_sections"] = len(plan)

    # the report-only correction / duplicate record
    corr = [s.coord for s in sentences if s.correction]
    placed_by_repair = {
        tuple(p["sentence"]) for p in orec.get("repaired", {}).get("missing_placed", ())
    }
    record["corrections"] = {
        "sentences": len(corr),
        "outline_used": headings,
        # a correction the MODEL's outline left out (placed by the repair, or every one when the outline was unused)
        "unplaced_by_outline": [list(c) for c in corr if not headings or c in placed_by_repair],
    }
    assigned: dict[int, list[int]] = {}
    for k, sec in enumerate(plan):
        for n in {n for c in sec.coords for n in by_coord[c].cites}:
            assigned.setdefault(n, []).append(k)
    record["duplicates"] = {
        "assigned_in_multiple_sections": {
            str(n): ks for n, ks in sorted(assigned.items()) if len(ks) > 1
        }
    }

    pieces: list[_Piece] = []
    for k, sec in enumerate(plan):
        sents = [by_coord[c] for c in sec.coords]
        msg = sec_message(sec.heading, sents)
        p = _Piece(
            f"section-{k + 1}",
            [{"role": "system", "content": section_prompt.text}, {"role": "user", "content": msg}],
            sec_blocks(sents),
            budget.section_out,
        )
        pieces.append(p)
    record["sections"] = [
        {
            "section": k + 1,
            "sentences": len(sec.coords),
            "sources": [b.cite_id for b in p.blocks],
            "input_est": budget.est(p.messages[1]["content"]),
            "input_budget": section_budget,
            "over_budget": budget.est(p.messages[1]["content"]) > section_budget,
            "expected_output_est": out_est_coords(sec.coords),
            "output_answer_part": out_limit,
            "over_output_budget": out_est_coords(sec.coords) > out_limit,
            "heading": sec.heading is not None,
            "continued": sec.continued,
        }
        for k, (sec, p) in enumerate(zip(plan, pieces, strict=True))
    ]
    over_out = [r["section"] for r in record["sections"] if r["over_output_budget"]]
    if over_out:
        warnings.append(degrade.consolidate_section_over_budget_warning(over_out))

    n = len(pieces)
    reading = _read_width([alias])
    width = max(1, min(n, int(reading.k)))
    record["width"] = {**reading.as_dict(), "width": width}

    def wave(items: list[_Piece], *, retry: bool) -> list[str]:
        lock = threading.Lock()
        done = [0]
        last_shown = [0]

        def one(p: _Piece) -> str:
            msgs = p.regen_messages() if retry else p.messages
            out = _write(llm, cfg, msgs, model=alias, budget=p.budget)
            with lock:
                done[0] += 1
            return out

        def tick() -> None:
            heartbeat()
            with lock:
                k = min(done[0] + 1, len(items))
            if not retry and k != last_shown[0] and done[0] < len(items):
                last_shown[0] = k
                progress_cb(STAGE_WRITING_SECTION, {"section": k, "of": len(items)})

        heartbeat()
        if not retry:
            last_shown[0] = 1
            progress_cb(STAGE_WRITING_SECTION, {"section": 1, "of": len(items)})
        return run_fanout(
            items,
            one,
            k=max(1, min(width, len(items))),
            on_tick=tick,
            thread_name_prefix="km-consolidate",
        )

    for p, text in zip(pieces, wave(pieces, retry=False), strict=True):
        p.take_draft(text)
    progress_cb(STAGE_CHECKING, {})
    failing = [p for p in pieces if p.needs_regen]
    if failing:
        progress_cb(STAGE_REVISING, {})
        for p, text in zip(failing, wave(failing, retry=True), strict=True):
            p.take_retry(text)
        progress_cb(STAGE_CHECKING, {})
    return pieces, plan, headings
