"""Answer composer (Wave 3b Task 3) — cited answers from chunks, composer-v1.

Implements the Design §7 composer contract minus tensions (Wave 3b has no claims):
`build_blocks` projects selected chunks into `CiteBlock`s with stable 1-based cite
ids; `compose_answer` renders prompts/composer/v1.md + structured ``<chunks>`` blocks
into a phase-resolved generation call (`generate_model()`: km-extract-1 during ingestion,
km-generate during retrieval — OI-122) (streaming via `LLMClient.generate_stream` when a
callback is given, else `LLMClient.generate`). Deterministic verification of the
output lives in km.retrieval.post_checks.
"""

from __future__ import annotations

import html
import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import text

from km.claims import polarity_display
from km.common.config import REPO_ROOT, Config, ConfigError, generate_model
from km.common.llm import thinking_kwargs
from km.common.prompts import (
    ResolvedPrompt,
    check_addendum_id,
    read_prompt_file,
    resolve_prompt,
    with_addendum,
)
from km.retrieval.post_checks import TENSION_CALLOUT_PREFIX
from km.synth.render import est_tokens, tension_pole_texts
from km.synth.types import plain_words

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy import Connection

    from km.common.llm import LLMClient
    from km.retrieval.claim_table import ClaimRow
    from km.retrieval.types import PageRef
    from km.synth.types import TensionView

#: NFR-7 version stamp written to `answers.composer_version` (Task 7 persists it).
COMPOSER_VERSION = "composer-v1"

#: NFR-7 stamp for the synthesis path. Bumped to v3 when prompts/composer/v3.md landed
#: (OI-28 D1: the v3 prompt hardens the [n]-vs-[[claim:]] citation-vocabulary separation
#: that caused composer-v2 fact-citation drift). Bumped to v4 in W8-2 step 4 (lane A3,
#: surge run-1 flaw census H1/H2/H3/H5): v4 is v3 VERBATIM except rule 3 (chunks are the
#: evidence of record), rule 4's topic-adjacent clause and the new rule 10 (multi-document
#: coverage), plus the two framing comments and the page ``source="synthesis"`` attribute
#: in `_render_user_message_v2`/`_render_block_v2`. The block architecture is unchanged;
#: the stamp distinguishes the answers (NFR-7 census).
COMPOSER_V4_VERSION = "composer-v4"


#: OI-57: LiteLLM cache buster for the NON-streaming compose branches. The streaming twin
#: (`LLMClient.generate_stream`) sets ``cache: no-cache`` unconditionally inside the client,
#: as do rerank/embed/OCR; the blocking branch reaches the same gateway with a body that is
#: byte-identical for a repeated question, so without this a re-ask after a serving-side
#: change behind the same alias replays the STALE answer — and the regenerate-once retry
#: (which never streams) would replay the very answer it is retrying.
def _no_cache() -> dict:
    """Fresh dict per call — a shared module-level dict mutated downstream would poison
    every subsequent request's body (S53 review S2-1)."""
    return {"cache": {"no-cache": True}}


#: W8-2 step 4 lane A4 — the code defaults of the two km.toml-ONLY reasoning levers.
#: OFF, so the lever is dormant until the owner re-serves km-generate with vLLM's reasoning
#: parser AND writes `reasoning = true` (the probe `scripts/w8-2/w8-2-07-reasoning-probe.sh`
#: stands between the two). 8192 is the thinking-mode output budget; it is also the CAP on the
#: D-IMPL-13 empty-`length` retry, which would otherwise ask for 16384.
REASONING_DEFAULT = False
REASONING_MAX_TOKENS_DEFAULT = 8192


def reasoning_enabled(cfg: Config) -> bool:
    """Whether the COMPOSER call sites run the model in thinking mode, read off the RAW toml.

    km.toml-only (``ADMIN_EDITABLE_EXCLUDE``), so it is read from ``cfg.toml`` and never from
    ``km.config``: a seeded row would be silently ignored while an admin saw a 200 on the PUT
    (the ``ON CONFLICT DO NOTHING`` trap). It is a BEHAVIOURAL lever entering an unrepeatable
    paired measurement (surge run 3 vs run 2, one variable), so an admin PUT must never be able
    to move the composer between the two sides of the pair.

    A NON-BOOLEAN value RAISES, exactly as ``[composer].page_only_regen`` does: this is the
    switch that decides which serving mode produced a run, and a ``reasoning = "false"`` that
    read as TRUE would silently mislabel the whole reading. ``km-api`` resolves it ONCE at boot
    (``app._composer_lever_boot_check``).

    Scope: read ONLY here. The claim plane (``km.claims``, ``km.synth``) and every ingestion
    call site are untouched — reasoning is a per-call-site choice, never a serve-wide one.
    """
    section = cfg.toml.get("composer", {})
    if "reasoning" not in section:
        return REASONING_DEFAULT
    value = section["reasoning"]
    if not isinstance(value, bool):
        raise ConfigError(
            f"[composer].reasoning is not a boolean: {value!r}. Write reasoning = false (the "
            'default) or true — a quoted "true", 1 or on is NOT the on position and must '
            "never read as one (config key composer.reasoning)."
        )
    return value


def reasoning_max_tokens(cfg: Config) -> int:
    """The output budget used when :func:`reasoning_enabled`, and the cap on the D-IMPL-13 retry.

    A positive INT or it raises — a float or a quoted number here would either silently truncate
    the thinking budget or reach the gateway as a type error mid-run.
    """
    section = cfg.toml.get("composer", {})
    if "reasoning_max_tokens" not in section:
        return REASONING_MAX_TOKENS_DEFAULT
    value = section["reasoning_max_tokens"]
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ConfigError(
            f"[composer].reasoning_max_tokens is not a positive integer: {value!r} "
            "(config key composer.reasoning_max_tokens)."
        )
    return value


def composer_output_tokens(cfg: Config, base_max_tokens: int) -> int:
    """The output budget the composer actually asks for: the reasoning budget when ON.

    Charged by :func:`context_budget_tokens` too, so the INPUT ceiling shrinks by exactly the
    extra output the thinking trace will occupy in the same window.
    """
    return reasoning_max_tokens(cfg) if reasoning_enabled(cfg) else base_max_tokens


def _generate_kwargs(cfg: Config, base_max_tokens: int, *, streaming: bool) -> dict:
    """The generate/generate_stream kwargs for one compose call, lever-aware.

    With the lever OFF the body is the pre-lever one PLUS an explicit
    ``chat_template_kwargs {enable_thinking: false}`` (owner ruling 2026-09-14). Sending nothing
    was a BUG in the lever, not a neutral default: the serve thinks by default (plan §1 rule 9),
    so the "OFF" path was silently composing WITH a reasoning trace — on a serve whose reasoning
    parser splits it out that wastes the budget the answer needs, and in the ingestion phase
    (``generate_model()`` → ``km-extract-1``, parser unmeasured) the trace could land inside
    ``content`` and ship to the user. OFF now means off on the wire.

    With it ON: ``chat_template_kwargs {enable_thinking: true}`` joins the body (the OI-68 merge
    rule inside the client means it can only ADD), the budget rises to ``reasoning_max_tokens``,
    the cache buster rides BOTH branches, and ``max_retry_tokens`` caps the D-IMPL-13
    empty-``length`` retry at the same figure. That cap is the plan's recorded choice (Fable
    MAJOR-1): the retry doubles the budget, and 2 x 8192 = 16384 output tokens over a large
    context overflows the served 65535 window — which returns as a gateway 408 that no composer
    path bisects, i.e. a lost item instead of a contained error. Capping keeps the safety net
    (it still re-asks once) without the overflow, and leaves the budget honest in the log.
    """
    if not reasoning_enabled(cfg):
        return (
            {"max_tokens": base_max_tokens, "extra_body": thinking_kwargs(False)}
            if streaming
            else {
                "max_tokens": base_max_tokens,
                "extra_body": {**_no_cache(), **thinking_kwargs(False)},
            }
        )
    budget = reasoning_max_tokens(cfg)
    return {
        "max_tokens": budget,
        "extra_body": {**_no_cache(), **thinking_kwargs(True)},
        "max_retry_tokens": budget,
    }


def _reasoning_kwargs(cfg: Config, reasoning_cb: Callable[[int], None] | None) -> dict:
    """The OI-404 progress seam for ONE streamed compose call — empty unless it can mean anything.

    ``on_reasoning`` rides only when a caller asked for progress AND the reasoning lever is ON:
    with the lever off the serve is told ``enable_thinking: false`` and there is no trace to
    count, so the streamed request stays byte-identical to the pre-OI-404 call — and a caller
    (or a test double) that predates the seam is never handed a keyword it does not know.
    """
    if reasoning_cb is None or not reasoning_enabled(cfg):
        return {}
    return {"on_reasoning": reasoning_cb}


#: W8-2 session 90 lane R — the two composer call sites as PROMPT ROLES (``km.common.prompts``).
#: The point path and the synthesis path are separately selectable per served model, which is
#: what the owner asked for: a customer running Qwen 3.6 in the km-generate role gets 3.6's
#: prompt, we get 3.8's, from one build.
ROLE_SYNTHESIS = "composer"
ROLE_POINT = "composer_point"

#: Which ROLE each NFR-7 base stamp belongs to. ``composer_version_stamp`` is called with the
#: module constant at the two ask.py sites (a source-text pin in the reasoning-lever suite holds
#: those call lines byte for byte), so the role is derived HERE rather than threaded through a
#: new argument — the base constant already names the path uniquely.
_STAMP_ROLES = {"composer-v1": ROLE_POINT, "composer-v4": ROLE_SYNTHESIS}

#: Session 145 lane s145-oi779 (OI-779 source fix, owner ruling R-145-29): the km.toml-ONLY
#: ``[composer].citation_hold`` lever. ``"off"`` (the code default and the absent key) is today's
#: behaviour byte for byte; any other value is an ADDENDUM id (``hold-a`` -> prompts/composer/hold-a.md)
#: appended to the system prompt of every ANSWER-COMPOSING role below, in both answer loops. The map
#: call, the consolidation roles, the interpreter, the title and the retrieval roles are NOT answer
#: composers and never carry it.
CITATION_HOLD_KEY = "composer.citation_hold"
CITATION_HOLD_OFF = "off"
HOLD_ROLES: frozenset[str] = frozenset(
    {ROLE_SYNTHESIS, ROLE_POINT, "conv", "conv_point", "conv_reshape"}
)


def citation_hold_id(cfg: Config) -> str | None:
    """The ``[composer].citation_hold`` addendum id, or None when the lever is off. RAW toml read.

    km.toml-only (``ADMIN_EDITABLE_EXCLUDE``), like :func:`reasoning_enabled`: it changes the prompt
    every answer is composed with, so an admin PUT must never move it. Any value other than
    ``"off"`` must be a valid addendum id (``km.common.prompts.check_addendum_id``) or it RAISES
    ``PromptConfigError`` naming ``composer.citation_hold`` — never read as the default.
    ``km-api`` resolves it once at boot (``app._composer_lever_boot_check``).

    A caller that hands in a BARE toml mapping instead of a ``Config`` (the registry's own contract,
    ``km.common.prompts.role_config``: ``getattr(cfg, "toml", cfg)``; the soak harness sizes and sends
    its composer turn that way) is read the same way: :func:`resolved_prompt_for` is the one seam
    every composer prompt resolves through, so this reader must accept what the registry accepts.
    """
    toml: Any = getattr(cfg, "toml", cfg) or {}
    section = toml.get("composer", {})
    if "citation_hold" not in section:
        return None
    value = section["citation_hold"]
    if isinstance(value, str) and value == CITATION_HOLD_OFF:
        return None
    # Every HOLD role reads prompts/composer/ (pinned by the lever's tests), so the synthesis role
    # names the directory for all of them.
    return check_addendum_id(ROLE_SYNTHESIS, CITATION_HOLD_KEY, value)


def composer_version_stamp(
    base: str, cfg: Config, *, resolved: ResolvedPrompt | None = None
) -> str:
    """The NFR-7 stamp for ``answers.composer_version``: the PROMPT and the serving mode.

    ``composer-v4`` vs ``composer-v4+reasoning``: the answer row must say WHICH mode produced it,
    because run 3 and run 2 differ by exactly this and nothing else in the persisted answer
    distinguishes them.

    Since the prompt registry landed the version half is no longer a code constant either: it is
    the RESOLVED prompt id, so an answer composed on a model whose ``by_model`` row names v5
    stamps ``composer-v5[+reasoning]`` and one composed on today's shipped configuration stamps
    ``composer-v4[+reasoning]`` exactly as before. ``base`` still names the PATH (v1 = point, v4 =
    synthesis) and is the fallback for a caller passing a stamp this module does not own.
    ``resolved`` short-circuits the lookup for a caller that already resolved.
    """
    if resolved is None:
        role = _STAMP_ROLES.get(base)
        if role is not None:
            # Through the seam (session 145): the stamp names the addendum when citation_hold is on.
            resolved = resolved_prompt_for(cfg, role)
    stamp = resolved.version_stamp if resolved is not None else base
    return f"{stamp}+reasoning" if reasoning_enabled(cfg) else stamp


def unresolved_version_stamp(base: str, cfg: Config) -> str:
    """The stamp for a row NO model composed — the base constant plus the serving mode only.

    The empty-selection template and the mechanical tension-only answer are deterministic
    strings: no prompt was sent, so naming a RESOLVED prompt id on them (``composer-v5`` because
    a ``by_model`` row says so) would be a false provenance claim about a generation that never
    happened (r1 fold 9). They keep the path's base constant, which is what they carried before
    the registry existed.
    """
    return f"{base}+reasoning" if reasoning_enabled(cfg) else base


#: The DEFAULT prompt paths — what the registry resolves to when km.toml selects nothing, and
#: what the two loaders read when they are called WITHOUT a config (``soak.py`` builds the
#: composer's own message that way, and the v4 pin tests read them directly). They stay module
#: constants so those pins keep meaning what they always meant: "the default composer prompt".
_PROMPT_PATH = REPO_ROOT / "prompts" / "composer" / "v1.md"
#: The synthesis-path system prompt. v3.md stays on disk as a record (never loaded).
_PROMPT_PATH_V2 = REPO_ROOT / "prompts" / "composer" / "v4.md"

#: FR-R1 — answers in the query language; mixed/und defer to the question itself.
_LANGUAGE_INSTRUCTION = {
    "ru": "Answer in Russian.",
    "en": "Answer in English.",
    "zh": "Answer in Chinese.",  # E9 B1 (Simplified); the instruction itself stays English
    # OI-394 / W8-1: reachable only when [languages].query_detect_extra names the code, so
    # with the lever absent these rows are dead and the fallback answers exactly as before.
    "de": "Answer in German.",
    "es": "Answer in Spanish.",
    # Farsi FA-1d.3 (session 141b, DESIGN §2.7): reachable only when qlang names fa (fa ACTIVE) or a user picks it.
    # The citation clause is the backend ASCII-digit guarantee the UI relies on (§2.10 item 4); post_checks folds
    # any [۱] to [1] before the citation check as defence in depth (lane L-TXT). NEEDS NATIVE CHECK (fa).
    # OI-926 / R-142-114: the letter clause names the code points, and the Arabic forms it forbids, outside quotations
    # (a quotation keeps its source's letters); post_checks.fold_persian_letters is the deterministic backstop.
    "fa": (
        "Answer in Persian (فارسی). Use Persian ی/ک and the half-space: write Persian kaf ک (U+06A9) and "
        "Persian yeh ی (U+06CC), never Arabic ك (U+0643) or ي (U+064A), names and transliterations included, "
        "except inside quotations. Write citation markers with ASCII digits, as [1]."
    ),
}
_LANGUAGE_INSTRUCTION_FALLBACK = "Answer in the language of the question."


@dataclass(frozen=True)
class CiteBlock:
    """One citable source excerpt, as shown to the model and to the citation viewer."""

    cite_id: int
    chunk_id: UUID
    doc_id: UUID
    text: str
    doc_title: str
    source_type: str
    language: str
    page: int | None  # visual chunks only; text chunks always None
    char_start: int  # canonical-text offsets (provenance)
    char_end: int
    visual: bool


@dataclass(frozen=True)
class CiteBlockV2:
    """One citable source for composer-v2 — a synthesis `<page>` OR a raw `<chunk>`.

    composer-v2 numbers pages and chunks in a SINGLE 1..n cite sequence (pages first,
    then chunks); ``ref_id`` is the ``page_id`` or ``chunk_id`` the post-check resolves
    ``[n]`` back to. Chunk-only metadata (source_type/language/page/visual) is carried
    for rendering parity with composer-v1 and is None on page blocks.
    """

    cite_id: int
    kind: str  # 'page' | 'chunk'
    ref_id: UUID  # page_id (kind='page') | chunk_id (kind='chunk')
    title: str
    text: str  # page markdown | chunk text
    page_kind: str | None = None  # PageRef.kind ('entity'|'topic') on page blocks; None on chunks
    source_type: str | None = None
    language: str | None = None
    page: int | None = None
    visual: bool = False
    # Session 138 lane L-FIX (backend review MINOR-4): the page revision the composer saw, on page blocks only (None on
    # chunks / claim rows and on a reconstructed pre-L-FIX answer). The verifier reads THIS revision when present.
    rev: int | None = None
    # Session 111 lane r4 (redesign row 4, DARK): kind 'claim_row' — a fact-table row cited through its cluster's
    # PRIMARY claim. ref_id is the chunk holding the claim; char_start/char_end are the claim's CANONICAL offsets (an
    # exact raw span, grounded before the row is offered); ``text`` is the claim's verbatim quote. None elsewhere.
    claim_id: str | None = None
    doc_id: UUID | None = None
    char_start: int | None = None
    char_end: int | None = None
    advisory: bool | None = None
    supporting_documents: int | None = None
    entity: str | None = None
    attribute: str | None = None
    value: str | None = None
    #: N2 (s147-n2): a claim row whose primary claim NEGATES. ``value`` is then the value as shown (the pre-strip value,
    #: or the marker in the claim's language: :mod:`km.claims.polarity_display`), and the ``<fact>`` line carries
    #: ``polarity="negates"``. None elsewhere (an affirming row too: its block is field-for-field today's).
    negates: bool | None = None


_BLOCKS_SQL = text(
    """
    SELECT c.chunk_id,
           c.doc_id,
           c.text,
           COALESCE(d.title, d.filename) AS doc_title,
           d.source_type::text AS source_type,
           c.language,
           c.page,
           c.char_start,
           c.char_end,
           (c.kind = 'visual') AS visual
    FROM km.chunks c
    JOIN km.documents d USING (doc_id)
    WHERE c.chunk_id = ANY(:ids)
    """
)


def build_blocks(conn: Connection, chunk_ids: Sequence[UUID]) -> list[CiteBlock]:
    """Project chunks into CiteBlocks; ``cite_id`` = 1..n in the GIVEN order.

    ``doc_title`` falls back to the filename when ``documents.title`` (0068) is
    absent/empty; ``page`` is carried for visual chunks only. A chunk_id that does
    not exist raises LookupError — composing against a phantom citation would break
    the provenance invariant downstream.
    """
    if not chunk_ids:
        return []
    rows = conn.execute(_BLOCKS_SQL, {"ids": list(chunk_ids)}).mappings().all()
    by_id = {row["chunk_id"]: row for row in rows}
    missing = [cid for cid in chunk_ids if cid not in by_id]
    if missing:
        raise LookupError(f"build_blocks: unknown chunk_ids {missing}")
    blocks: list[CiteBlock] = []
    for i, cid in enumerate(chunk_ids, start=1):
        row = by_id[cid]
        blocks.append(
            CiteBlock(
                cite_id=i,
                chunk_id=row["chunk_id"],
                doc_id=row["doc_id"],
                text=row["text"],
                doc_title=row["doc_title"],
                source_type=row["source_type"],
                language=row["language"],
                page=row["page"] if row["visual"] else None,
                char_start=row["char_start"],
                char_end=row["char_end"],
                visual=row["visual"],
            )
        )
    return blocks


def resolved_prompt_for(cfg: Config, role: str) -> ResolvedPrompt:
    """The prompt THIS call site uses on the endpoint the phase resolves to.

    ``generate_model(cfg)`` is the alias (switch 2: ``km-generate`` in retrieval,
    ``km-extract-1`` during ingestion), so the registry follows the claim plane onto the
    extraction engine with no second switch. The identity read behind it is cached per alias for
    the life of the process — a re-serve needs the worker/``km-api`` restart CLAUDE.md already
    requires, and an HTTP round trip per ``/ask`` would be a latency defect.

    Session 145 (OI-779, R-145-29): this is the ONE seam the ``[composer].citation_hold`` addendum
    enters by. For a :data:`HOLD_ROLES` role with the lever on, the text is the base prompt plus the
    addendum and the id ``<base>+<hold id>`` (``km.common.prompts.with_addendum``); every sender,
    budget and stamp of a composer system prompt resolves here. Off — or any other role — returns
    exactly what ``resolve_prompt`` returns.
    """
    base = resolve_prompt(cfg, role, generate_model(cfg))
    if role not in HOLD_ROLES:
        return base
    hold = citation_hold_id(cfg)
    return base if hold is None else with_addendum(base, hold)


def _system_prompt(cfg: Config | None = None) -> str:
    """The point-path system prompt: registry-resolved with a config, the DEFAULT without one."""
    if cfg is None:
        return read_prompt_file(str(_PROMPT_PATH))[0]
    return resolved_prompt_for(cfg, ROLE_POINT).text


#: Any embedded <chunk>/<page>/<tension> boundary tag in ingested or LLM-generated
#: content could fake or close a block boundary in the model-facing prompt
#: (prompt-injection surface) — neutralized by breaking the tag name. composer-v2
#: renders page markdown and tension rationale (both attacker-influenceable), so the
#: same guard covers all three block kinds (Task 11: extend to <page/<tension).
_CHUNK_TAG_RE = re.compile(r"<(/?)(chunk|page|tension)", re.IGNORECASE)


def _attr(value: object) -> str:
    """Escape an attribute value (doc_title etc. derive from ingested content)."""
    return html.escape(str(value), quote=True)


#: Session 111 lane r4: the claim-table tier's element names. Neutralised in chunk/page text ONLY when a <facts>
#: section is rendered (lever-scoped), so a lever-off message is byte-identical to today's (pinned by test).
_FACT_TAG_RE = re.compile(r"<(/?)(facts?)\b", re.IGNORECASE)


def _neutralize_chunk_tags(text: str, facts: bool = False) -> str:
    out = _CHUNK_TAG_RE.sub(r"<\1\\\2", text)
    return _FACT_TAG_RE.sub(r"<\1\\\2", out) if facts else out


# ---------------------------------------------------------------------------
# Page-prose dialect sanitizer (session-32 Block-3, S3b cause 1).
#
# Entity/topic page markdown cites the CLAIM STORE, not the answer's cite blocks: every
# fact row carries a ``[[c:<cluster_id>]]`` / ``[[claim:<claim_id>]]`` provenance marker
# (km.synth.types.CITE_MARKER_RE, rendered by km.synth.render) and every relation bullet a
# ``[[Other Entity]]`` wiki-link. The answer contract is the DISJOINT numeric ``[n]``
# dialect. Injecting the page prose verbatim showed the model a competing citation
# vocabulary, it copied the markers into answers, and the numeric-only post-check correctly
# rejected those sentences as uncited — 25 of the 36 sentences the Block-3 measurement
# stripped. The regen feedback (ask.py) already corrects this on attempt 2; this is the
# deterministic upstream fix, so the model never sees the competing dialect at all.
#
# Scope — three things this must NOT touch:
#   * chunk text (raw evidence is verbatim per the language policy);
#   * the ``<tensions>`` block, whose ``[[claim:<pole_claim_id>]]`` markers ARE the
#     composer's rule-6 contract and the key ``tension_coverage_check`` matches on;
#   * the answer (stripping there is the post-check's job).
# ---------------------------------------------------------------------------

#: A provenance marker: ``[[c:<id>]]`` / ``[[claim:<id>]]`` / ``[[rel:<id>]]`` with ANY body that carries no
#: brackets or whitespace. Deliberately wider than ``CITE_MARKER_RE`` (which requires a
#: well-formed hex/uuid body) so residual SHORT ids (``[[c:7]]``), mangled ids and empty
#: bodies — all of them dialect the model can imitate — are removed too. It mirrors
#: ``km.synth.lint._MALFORMED_MARKER_RE``, whose bracket/whitespace-free body is exactly what
#: keeps a multi-word ``[[Wiki Link]]`` out of this class.
_PROVENANCE_MARKER_RE = re.compile(r"\[\[(?:c|claim|rel):[^\[\]\s]{0,128}\]\]")

#: Any remaining double-bracket span — the relation-bullet wiki-link ``[[Other Entity]]``
#: (and the ``[[target|display]]`` variant). The NAME is reader-visible content, so only the
#: brackets go.
_WIKI_LINK_RE = re.compile(r"\[\[([^\[\]]*)\]\]")

#: Residue left where a marker was: a space run, or a space before closing punctuation.
#: The space-run collapse is anchored on a preceding NON-space so it can never eat
#: line-leading indentation — nested list structure in page prose must survive (review LOW 2).
_SPACE_BEFORE_PUNCT_RE = re.compile(r"[ \t]+(?=[.,;:!?)»”\"'])")
_SPACE_RUN_RE = re.compile(r"(?<=\S)[ \t]{2,}")

#: An opening/closing code fence (``` or ~~~), possibly indented, possibly with an info string.
_FENCE_DELIM_RE = re.compile(r"^\s*(?:```|~~~)")

#: Bound on the marker fixed-point loop. Each pass strictly shortens the line, so the loop
#: terminates on its own; the bound is a belt against a future non-shrinking substitution.
_MAX_MARKER_PASSES = 8


def _sanitize_marker_line(line: str) -> str:
    """Strip claim-store markers from ONE prose line and tidy the residue.

    The marker substitutions run to a FIXED POINT (review LOW 1): a nested span
    (``[[[[x]]]]``) leaves an outer ``[[x]]`` behind after a single pass, which would both
    re-introduce the dialect and break idempotence.
    """
    out = line
    for _ in range(_MAX_MARKER_PASSES):
        pass_out = _PROVENANCE_MARKER_RE.sub("", out)
        pass_out = _WIKI_LINK_RE.sub(lambda m: m.group(1).split("|")[-1].strip(), pass_out)
        if pass_out == out:
            break
        out = pass_out
    out = _SPACE_BEFORE_PUNCT_RE.sub("", out)
    out = _SPACE_RUN_RE.sub(" ", out)
    return out.rstrip()


def sanitize_page_prose(markdown: str) -> str:
    """Remove the claim-store citation dialect from page markdown bound for ``<pages>``.

    Grammar (exhaustive over what ``km.synth.render``/the page LLM emit):

    ==============================  ==========================================
    ``[[c:<cluster_id>]]``          removed entirely — pure provenance, no display text
    ``[[claim:<claim_id>]]``        removed entirely — same
    ``[[rel:<relation_id>]]``       removed entirely — same (an answer cites the page's ``[n]``)
    ``[[c:7]]`` / ``[[claim:]]``    removed entirely — residual short/empty ids, same dialect
    ``[[Other Entity]]``            becomes ``Other Entity`` — the name is content
    ``[[target|Display]]``          becomes ``Display`` — the wiki-link display half
    ``[[<entity_id>|Name]]``        read as ``[[Name]]`` (OI-1390), whatever the name holds
    ``[1]`` and other single spans  untouched — the numeric dialect is the answer contract
    ==============================  ==========================================

    Lines that contain no ``[[`` are returned byte-for-byte; only a line a marker was
    removed from is whitespace-tidied (space before punctuation, doubled spaces, trailing
    space), so hard line breaks and indentation elsewhere are preserved exactly. **Fenced
    code blocks are left alone entirely** — a fence is quoted verbatim content and rewriting
    it would corrupt evidence; a marker inside one therefore survives (accepted, narrow:
    no renderer emits a fence, and the surrounding prose — which is what the model
    pattern-matches on — is clean).

    Idempotent.
    """
    if "[[" not in markdown:
        return markdown
    markdown = plain_words(markdown)
    out: list[str] = []
    in_fence = False
    for line in markdown.split("\n"):
        if _FENCE_DELIM_RE.match(line):
            in_fence = not in_fence
            out.append(line)
        elif in_fence or "[[" not in line:
            out.append(line)
        else:
            out.append(_sanitize_marker_line(line))
    return "\n".join(out)


def _render_chunk_tag(
    cite_id: int,
    doc_title: object,
    source_type: object,
    language: object,
    page: int | None,
    visual: bool,
    text: str,
    facts: bool = False,
) -> str:
    """Render one ``<chunk>`` block — shared by composer-v1 and composer-v2 (DRY). ``facts`` (lane r4): a <facts>
    section is in the same message, so its element names are neutralised in the text too."""
    attrs = [
        f'cite="{_attr(cite_id)}"',
        f'doc_title="{_attr(doc_title)}"',
        f'source_type="{_attr(source_type)}"',
        f'language="{_attr(language)}"',
    ]
    if page is not None:
        attrs.append(f'page="{_attr(page)}"')
    if visual:
        attrs.append('visual="true"')
    return f"<chunk {' '.join(attrs)}>\n{_neutralize_chunk_tags(text, facts)}\n</chunk>"


def _render_chunk(block: CiteBlock) -> str:
    return _render_chunk_tag(
        block.cite_id,
        block.doc_title,
        block.source_type,
        block.language,
        block.page,
        block.visual,
        block.text,
    )


def _render_user_message(query: str, query_language: str, blocks: list[CiteBlock]) -> str:
    chunks = "\n".join(_render_chunk(b) for b in blocks)
    instruction = _LANGUAGE_INSTRUCTION.get(query_language, _LANGUAGE_INSTRUCTION_FALLBACK)
    return f"<chunks>\n{chunks}\n</chunks>\n\n<question>\n{query}\n</question>\n\n{instruction}"


def compose_answer(
    llm: LLMClient,
    cfg: Config,
    *,
    query: str,
    query_language: str,
    blocks: list[CiteBlock],
    feedback: str | None = None,
    stream_cb: Callable[[str], None] | None = None,
    on_prompt: Callable[[ResolvedPrompt], None] | None = None,
    reasoning_cb: Callable[[int], None] | None = None,
    on_fit: Callable[[ContextFit], None] | None = None,
    drop_order: Sequence[UUID] | None = None,
) -> str:
    """Compose the cited Markdown answer for ``query`` over ``blocks``.

    With ``stream_cb`` the draft streams via ``LLMClient.generate_stream`` (M29 SSE
    path); without it a blocking ``generate`` (the regenerate-once retry path never
    streams). Returns the full Markdown either way. Empty selections never reach the
    composer — Task 10 answers "the corpus does not contain this" upstream (M29).

    ``feedback`` (OI-28 D3, extended to composer-v1 by the OI-280 S66 review fold): a
    correction message appended as an extra ``user`` turn on the regeneration attempt, exactly
    as :func:`compose_answer_v2` does it. Without it the point path's regen re-sends
    byte-identical arguments at greedy temp-0 and is a deterministic no-op — the very finding
    OI-28 D3 cured on the synthesis path only.

    ``on_prompt`` (W8-2 session 90 lane R) receives the :class:`ResolvedPrompt` this call
    actually used — id, file, sha256, the served model root and WHY it was selected — mirroring
    ``compose_answer_v2``'s ``on_fit``. It is how the resolution reaches the answer row instead
    of being re-derived by a caller that might resolve differently.

    ``reasoning_cb`` (OI-404) receives the running reasoning-trace CHARACTER COUNT while a
    reasoning serve thinks on the STREAMED draft (never the text); see :func:`_reasoning_kwargs`.
    The blocking branch has no stream to observe and ignores it.

    ``on_fit`` (session 111 lane r1, point-path budget containment — RD REDESIGN-PLAN rev 3 D.1,
    lane AUDIT item 13): the point path is now budgeted like the synthesis path. The rendered user
    message is fitted to :func:`point_context_budget_tokens` by dropping TAIL blocks (rerank order)
    down to the first one (:func:`fit_context_point`); ``on_fit`` receives the :class:`ContextFit`
    so the caller cites, checks and records only what was SENT. A message already inside the budget
    is byte-identical to the pre-budget one (no lever: the fit only ever engages where the request
    would otherwise exceed the served window).

    ``drop_order`` (session 111 lane r4, DARK — document-first selection): the chunk ids in the order the budget
    removes them (first = dropped first; ``km.retrieval.selection.drop_order``). ``None`` = today's tail trim.
    """
    if not blocks:
        raise ValueError(
            "compose_answer: empty blocks — empty selections are answered upstream (M29)"
        )
    composer_cfg = cfg.toml.get("composer", {})
    max_tokens = int(composer_cfg.get("max_tokens", 2048))
    temperature = float(composer_cfg.get("temperature", 0.2))
    # OI-122: resolve ONCE so the streaming and blocking branches provably cannot diverge.
    model = generate_model(cfg)
    prompt = resolved_prompt_for(cfg, ROLE_POINT)
    if on_prompt is not None:
        on_prompt(prompt)
    cpt = float(composer_cfg.get("context_chars_per_token", _CONTEXT_CHARS_PER_TOKEN))
    correction = f"<correction>\n{feedback}\n</correction>" if feedback else None
    # The correction turn rides in the SAME window (as on composer-v2), so it is charged too.
    budget = point_context_budget_tokens(cfg, prompt.text) - int(est_tokens(correction or "", cpt))
    fit = fit_context_point(
        query=query,
        query_language=query_language,
        blocks=blocks,
        budget_tokens=budget,
        chars_per_token=cpt,
        drop_order=drop_order,
    )
    if on_fit is not None:
        on_fit(fit)
    messages = [
        {"role": "system", "content": prompt.text},
        {"role": "user", "content": _render_user_message(query, query_language, list(fit.chunks))},
    ]
    if correction is not None:
        # Same wrapper and same position as composer-v2's correction turn, so the two paths
        # present a correction to the model identically.
        messages.append({"role": "user", "content": correction})
    if stream_cb is not None:
        return llm.generate_stream(
            messages,
            model=model,
            temperature=temperature,
            on_delta=stream_cb,
            **_generate_kwargs(cfg, max_tokens, streaming=True),
            **_reasoning_kwargs(cfg, reasoning_cb),
        )
    return llm.generate(
        messages,
        model=model,
        temperature=temperature,
        **_generate_kwargs(cfg, max_tokens, streaming=False),
    )


# ---------------------------------------------------------------------------
# composer-v2 (Wave 5 Task 11) — pages + chunks + user-visible tensions.
# A single 1..n cite sequence spans BOTH <pages> and <chunks>; the composer is
# instructed (prompts/composer/v2.md) to render the EXACT tension callout for each
# supplied tension. Deterministic tension-coverage verification lives in post_checks.
# ---------------------------------------------------------------------------

#: cite id -> ('page'|'chunk', page_id|chunk_id); the post-check resolves every [n].
CiteIndex = dict[int, tuple[str, UUID]]

#: (markdown, cite_index) — mirrors the Fixed-interfaces ComposeV2 tuple.
ComposeV2 = tuple[str, CiteIndex]


def _system_prompt_v3(cfg: Config | None = None) -> str:
    """The synthesis-path system prompt — composer-v4 by default since W8-2 step 4 (lane A3).

    With a config it is RESOLVED per served model (W8-2 session 90 lane R): the same call site
    composes with v4 on one approved model and another prompt on the next, and the answer row
    records which. Without one (``soak.py`` assembling a representative composer message, the
    prompt pin tests) it reads the default file, exactly as it always did.
    """
    if cfg is None:
        return read_prompt_file(str(_PROMPT_PATH_V2))[0]
    return resolved_prompt_for(cfg, ROLE_SYNTHESIS).text


def build_blocks_v2(
    pages: Sequence[PageRef],
    chunks: Sequence[CiteBlock],
    rows: Sequence[ClaimRow] = (),
    *,
    numbering: Callable[[CiteBlockV2], int] | None = None,
) -> list[CiteBlockV2]:
    """Fuse matched pages and point-path chunks into ONE 1..n cite sequence.

    Pages take cite ids 1..P (matched/synthesized knowledge first), chunks continue
    P+1..P+C. The incoming ``CiteBlock.cite_id`` is ignored — composer-v2 owns the
    numbering so a single sequence spans both block kinds.

    ``numbering`` (session 141 lane COMPOSE, DESIGN.md §6.4; API-CONTRACT §4; DARK — only a conversation turn passes
    it): a function from each built block to its CONVERSATION-GLOBAL number, which replaces ``cite_id`` and nothing
    else (order, kind and every other field unchanged; gaps allowed — ``citation_check`` takes the delivered id set).
    ``None`` = today's dense sequence, byte for byte (pinned against a frozen copy of the pre-lane body). A function
    whose numbers would make the cite index ambiguous — a duplicate, a non-int or a number below 1 — refuses
    (``ValueError``): two blocks under one ``[n]`` would let a citation resolve to the wrong source (invariant 1).
    """
    blocks = _build_blocks_v2_dense(pages, chunks, rows)
    if numbering is None:
        return blocks
    numbered: list[CiteBlockV2] = []
    seen: set[int] = set()
    for block in blocks:
        n = numbering(block)
        if isinstance(n, bool) or not isinstance(n, int) or n < 1:
            raise ValueError(
                f"build_blocks_v2: numbering returned {n!r} for a {block.kind} block; a cite number is an int >= 1"
            )
        if n in seen:
            raise ValueError(
                f"build_blocks_v2: numbering returned {n} for two blocks; one [n] must name one source"
            )
        seen.add(n)
        numbered.append(replace(block, cite_id=n))
    return numbered


def _build_blocks_v2_dense(
    pages: Sequence[PageRef], chunks: Sequence[CiteBlock], rows: Sequence[ClaimRow]
) -> list[CiteBlockV2]:
    """Today's dense 1..n numbering (pages, then chunks, then claim rows) — ``build_blocks_v2``'s default."""
    blocks: list[CiteBlockV2] = []
    n = 0
    for page in pages:
        n += 1
        blocks.append(
            CiteBlockV2(
                cite_id=n,
                kind="page",
                ref_id=page.page_id,
                title=page.title,
                text=page.markdown,
                page_kind=page.kind,
                rev=page.rev,
            )
        )
    for chunk in chunks:
        n += 1
        blocks.append(
            CiteBlockV2(
                cite_id=n,
                kind="chunk",
                ref_id=chunk.chunk_id,
                title=chunk.doc_title,
                text=chunk.text,
                source_type=chunk.source_type,
                language=chunk.language,
                page=chunk.page,
                visual=chunk.visual,
            )
        )
    # Session 111 lane r4 (DARK): claim-table rows continue the SAME sequence AFTER the chunks, so the page/chunk
    # numbering is unchanged when rows are present and identical to today's when they are absent.
    for row in rows:
        n += 1
        # N2 (s147-n2): the row's value as shown beside its attribute (a negating fact negated, in its own language)
        shown = polarity_display.shown(
            row.value_display,
            polarity=row.polarity,
            value_raw_extractor=row.value_raw_extractor,
            language=row.claim_language,
            attribute=row.attribute_name,
        )
        blocks.append(
            CiteBlockV2(
                cite_id=n,
                kind="claim_row",
                ref_id=row.span.chunk_id,
                title=row.doc_title,
                text=row.span.quote,
                claim_id=row.span.claim_id,
                doc_id=row.span.doc_id,
                char_start=row.span.char_start,
                char_end=row.span.char_end,
                advisory=row.advisory,
                supporting_documents=row.supporting_documents,
                entity=row.entity_name,
                attribute=row.attribute_name,
                value=polarity_display.render(shown, row.claim_language),
                # None on an affirming row, as every other kind's: the block is field-for-field today's (pinned)
                negates=True if shown.negates else None,
            )
        )
    return blocks


def _render_block_v2(block: CiteBlockV2, facts: bool = False) -> str:
    """Render one fused cite block (page OR chunk) using the block's OWN cite id.

    build_blocks_v2 is the single source of the 1..n numbering; the on-wire cite id
    and the ``cite_index`` the post-check trusts therefore derive from the same object
    (guards the provenance-grade [n] -> id mapping against a rendering/index desync).
    """
    if block.kind == "page":
        attrs = [
            f'cite="{_attr(block.cite_id)}"',
            f'kind="{_attr(block.page_kind)}"',
            # W8-2 lane A3 (census H2): a page carries its provenance metadata like a
            # chunk does — it is a SYNTHESIS of chunks, not a raw source.
            'source="synthesis"',
            f'title="{_attr(block.title)}"',
        ]
        # Page prose only: the claim-store dialect is stripped before the model sees it
        # (S3b cause 1). Chunk text and the <tensions> block are deliberately untouched.
        body = _neutralize_chunk_tags(sanitize_page_prose(block.text), facts)
        return f"<page {' '.join(attrs)}>\n{body}\n</page>"
    if block.kind == "claim_row":
        # Session 111 lane r4 (DARK): one fact-table row; the body is the primary claim's VERBATIM quote.
        fattrs = [
            f'cite="{_attr(block.cite_id)}"',
            f'entity="{_attr(block.entity)}"',
            f'attribute="{_attr(block.attribute)}"',
            f'value="{_attr(block.value)}"',
            *(('polarity="negates"',) if block.negates else ()),  # N2 (s147-n2)
            f'documents="{_attr(block.supporting_documents)}"',
            f'doc_title="{_attr(block.title)}"',
        ]
        if block.advisory:
            fattrs.append('advisory="true"')
        return f"<fact {' '.join(fattrs)}>\n{_neutralize_chunk_tags(block.text, True)}\n</fact>"
    return _render_chunk_tag(
        block.cite_id,
        block.title,
        block.source_type,
        block.language,
        block.page,
        block.visual,
        block.text,
        facts,
    )


def _render_pole_line(tension: TensionView, pole_claim_id: str) -> str:
    """One pole line for the ``<tensions>`` block, carrying everything FR-R5 needs.

    When the pole resolved to a :class:`PoleView` (answer path — km.retrieval.synth_select), the
    line shows the pole's value, source title, authority tier and date, and ENDS with the exact
    ``[[claim:<id>]]`` marker rule 6 tells the model to copy. When no PoleView is available (the
    tension was built without pole resolution), the line degrades to the bare marker. Values derive
    from ingested content, so they pass through the boundary-tag neutralizer (prompt-injection guard). N2: the value
    is the one the user's callout shows (:func:`km.synth.render.tension_pole_texts`): a negating pole reads negated in
    the line itself, the form the model copies into its callout.
    """
    marker = f"[[claim:{pole_claim_id}]]"
    view = next((p for p in tension.poles if p.claim_id == pole_claim_id), None)
    if view is None:
        return f"- {marker}"
    # N2 (s147-n2): the value the user's callout shows (a negating pole negated; F3), so a copied pole reads right
    value = _neutralize_chunk_tags(" ".join(tension_pole_texts(tension)[pole_claim_id].split()))
    source = _neutralize_chunk_tags(" ".join(str(view.source_title).split()))
    meta = f"{source}, authority tier {view.authority_tier}"
    if view.date:
        meta = f"{meta}, {view.date}"
    return f"- {value} — {meta} {marker}"


def _render_tension(tension: TensionView) -> str:
    """Rich pole rendering for a user-visible tension the composer must render as a callout.

    Each pole line carries value + source + authority tier + date (FR-R5) AND the exact
    ``[[claim:<pole_claim_id>]]`` marker the composer prompt (rule 6) instructs the model to copy
    into its callout — the same marker the deterministic ``tension_coverage_check`` keys on, so a
    model-rendered callout is recognized as covered (no duplicate mechanical append).
    """
    pole_lines = "\n".join(_render_pole_line(tension, pc) for pc in tension.pole_claims)
    attrs = [
        f'id="{_attr(tension.tension_id)}"',
        f'ttype="{_attr(tension.ttype)}"',
    ]
    return (
        f"<tension {' '.join(attrs)}>\n"
        f"{_neutralize_chunk_tags(tension.engine_rationale)}\n"
        f"poles:\n{pole_lines}\n"
        f"</tension>"
    )


#: Collapses the blank-line residue left where a dropped callout block stood.
_BLANK_RUN_RE = re.compile(r"\n{3,}")


def _drop_tension_callouts(markdown: str) -> str:
    """Remove every ``> ⚖ **Conflicting sources:**`` blockquote block from a draft.

    OI-216(b). With NO tensions supplied, composer-v3 echoes its own rule-6 template
    verbatim into the delivered answer — MEASURED on v3; v4 inherits the rule-6 text verbatim
    and so inherits the guard (the W8-2 lane-A3 demonstration could not re-measure the echo:
    0 of 246 records carry a ``⚖`` and all of them had an empty ``<tensions>``, so the guard's
    action is invisible there). Measured: ``> ⚖ **Conflicting sources:**
    <attribute or topic>`` / ``> - **No conflicting sources provided** — N/A, N/A, N/A
    [[claim:none]]`` (s32-s03) and ``> ⚖ **Conflicting sources:** None`` (s32-s01), against
    ``prompts/composer/v3.md:20``. The citation post-check cannot see it: blockquotes are
    skipped, and that skip is the rule-6 carve-out that keeps legitimate ``[[claim:<id>]]``
    markers legal, so un-skipping blockquotes is not available as a fix.

    Called ONLY on the empty-tension branch, where the decision is deterministic rather than
    heuristic: a callout is legitimate exactly when it renders a SUPPLIED tension, so with
    none supplied every callout in the draft is scaffolding. When tensions ARE supplied the
    draft is returned untouched and ``tension_coverage_check`` / ``append_tension_callouts``
    govern as before (FR-R5). The prompt file is deliberately NOT edited: prompts are
    versioned in-repo and a wording change is neither deterministic nor testable, whereas
    this is both.

    A callout block is a maximal run of ``>`` lines containing the anchor prefix — the same
    run rule ``post_checks._callout_claim_ids`` uses — so an ordinary blockquote survives.
    """
    if TENSION_CALLOUT_PREFIX not in markdown:
        return markdown
    lines = markdown.split("\n")
    keep = [True] * len(lines)
    run: list[int] = []

    def flush() -> None:
        if run and any(lines[i].lstrip().startswith(TENSION_CALLOUT_PREFIX) for i in run):
            for i in run:
                keep[i] = False
        run.clear()

    for i, line in enumerate(lines):
        if line.lstrip().startswith(">"):
            run.append(i)
        else:
            flush()
    flush()
    out = "\n".join(line for i, line in enumerate(lines) if keep[i])
    return _BLANK_RUN_RE.sub("\n\n", out)


#: W8-2 lane A3 framing comments (census H2) — page = summary, chunk = evidence of record.
_PAGES_FRAMING = "<!-- precompiled summaries derived from the excerpts -->"
_CHUNKS_FRAMING = "<!-- raw source excerpts: the evidence of record -->"
#: Session 111 lane r4 (DARK): rendered ONLY with claim rows; the system prompt is NOT edited.
_FACTS_FRAMING = (
    "<!-- fact table: one row per distinct extracted value of a matched entity; each row's text is the exact "
    'source span of its primary claim, documents = how many documents support the value, advisory="true" marks '
    "an unverified extraction; cite a row by its [n] like an excerpt -->"
)


#: N2 (s147-n2): rendered in <facts> ONLY when a row negates; the system prompt is NOT edited.
_FACTS_POLARITY_FRAMING = (
    '<!-- polarity="negates" marks a row whose statement is negative: read the quoted passage for what is prohibited, '
    "limited or absent, and state that once. The flag and a trailing see-source note are metadata, not the source's words. "
    "Never invert an already negative expression, never affirm a bare value; if the passage does not settle it, do not "
    "use the row -->"
)


def _render_user_message_v2(
    query: str,
    query_language: str,
    blocks: Sequence[CiteBlockV2],
    tensions: Sequence[TensionView],
) -> str:
    # Render straight from build_blocks_v2's numbered list — the wire cite ids are the
    # SAME objects fed to cite_index, so there is exactly one source of the 1..n numbering.
    # Session 111 lane r4 (DARK; PLAN rev 2 reader (a)): claim rows render from the SAME numbered list in their own
    # <facts> section — a third filter, so no block kind can be silently omitted (pinned: every cite id once).
    facts = any(b.kind == "claim_row" for b in blocks)
    # N2 (s147-n2): the polarity rule rides in the <facts> section only when a row negates (lever-scoped like it)
    negating_facts = any(b.kind == "claim_row" and b.negates for b in blocks)
    page_renders = [_render_block_v2(b, facts) for b in blocks if b.kind == "page"]
    chunk_renders = [_render_block_v2(b, facts) for b in blocks if b.kind == "chunk"]
    fact_renders = [_render_block_v2(b, facts) for b in blocks if b.kind == "claim_row"]
    tension_renders = [_render_tension(t) for t in tensions]
    pages_block = "\n".join(page_renders)
    chunks_block = "\n".join(chunk_renders)
    tensions_block = "\n".join(tension_renders)
    instruction = _LANGUAGE_INSTRUCTION.get(query_language, _LANGUAGE_INSTRUCTION_FALLBACK)
    # W8-2 lane A3 (census H2): one framing line inside each container. They sit OUTSIDE
    # the blocks and carry no [n], so citation_check/cite_index are untouched.
    return (
        f"<pages>\n{_PAGES_FRAMING}\n{pages_block}\n</pages>\n\n"
        f"<chunks>\n{_CHUNKS_FRAMING}\n{chunks_block}\n</chunks>\n\n"
        + (
            f"<facts>\n{_FACTS_FRAMING}\n"
            + (f"{_FACTS_POLARITY_FRAMING}\n" if negating_facts else "")
            + "\n".join(fact_renders)
            + "\n</facts>\n\n"
            if facts
            else ""
        )
        + f"<tensions>\n{tensions_block}\n</tensions>\n\n"
        f"<question>\n{query}\n</question>\n\n"
        f"<instructions>\n{instruction}\n</instructions>"
    )


# --------------------------------------------------------------------------- conversation turn (DARK)
# Session 141 lane COMPOSE (DESIGN.md §6.4; R-141-1/2). Reached only from the conversation pipeline, i.e. only with
# ``[conversation].enabled = true``; nothing above is changed by it, so single-shot messages stay byte for byte today's.

#: Every element name the conversation message adds around the blocks. Broken (``<sources`` → ``<\\sources``)
#: inside user text, the standalone query, the reshape instruction and every rendered block body, so no input can
#: open or close a section of its own — in particular a fake ``<sources>`` block whose numbers would look citable.
_CONVERSATION_ONLY_TAG_RE = re.compile(
    r"<(/?)(conversation|turn|sources|question|asked|interpreted|reshape|instructions|correction)\b",
    re.IGNORECASE,
)
#: The same names plus the single-shot block names — for free text that is not itself a rendered block.
_CONVERSATION_TAG_RE = re.compile(
    r"<(/?)(conversation|turn|sources|question|asked|interpreted|reshape|instructions|correction"
    r"|chunks?|pages?|tensions?|facts?)\b",
    re.IGNORECASE,
)
_SOURCES_FRAMING = (
    "<!-- the evidence for THIS message: each block's cite is the conversation's number for that source; "
    "cite only these numbers -->"
)


def neutralize_conversation_tags(text: str) -> str:
    """Break every conversation-message element name in free ``text`` (user text, history, instructions)."""
    return _CONVERSATION_TAG_RE.sub(r"<\1\\\2", text)


def render_conversation_question(
    user_text: str, standalone_query: str | None, reshape_instruction: str | None = None
) -> str:
    """The ``<question>`` section of a conversation turn: what the user typed, how the system read it (the
    standalone query, DESIGN §6.2 — shown to the composer as it is shown to the user) and, on a reshape, the
    requested form. Exposed so the budget split can charge it before the message is built."""
    lines = ["<question>", f"<asked>{neutralize_conversation_tags(user_text)}</asked>"]
    if standalone_query and standalone_query.strip():
        lines.append(f"<interpreted>{neutralize_conversation_tags(standalone_query)}</interpreted>")
    if reshape_instruction and reshape_instruction.strip():
        lines.append(f"<reshape>{neutralize_conversation_tags(reshape_instruction)}</reshape>")
    lines.append("</question>")
    return "\n".join(lines)


def render_conversation_block(block: CiteBlockV2, facts: bool = False) -> str:
    """One source block as a conversation message renders it: today's block render (its cite = the block's own,
    global, number) with the conversation element names also neutralised in its body."""
    return _CONVERSATION_ONLY_TAG_RE.sub(r"<\1\\\2", _render_block_v2(block, facts))


def render_conversation_user_message(
    *,
    history: str,
    blocks: Sequence[CiteBlockV2],
    user_text: str,
    standalone_query: str | None,
    query_language: str,
    tensions: Sequence[TensionView] | None = None,
    reshape_instruction: str | None = None,
) -> str:
    """The user message of a conversation turn (DESIGN §6.4): history → sources → question → language instruction.

    * ``history`` — ``km.conversation.history.allocate_history(...).rendered`` (already neutralised); omitted when
      empty.
    * ``blocks`` — the turn's FINAL block list with conversation-global cite ids (``build_blocks_v2(...,
      numbering=...)``), rendered in the order given (carried first, then fresh) inside ``<sources>``.
    * ``tensions`` — ``None`` on the point and reshape paths (no ``<tensions>`` section); a sequence (possibly
      empty) on the synthesis path, rendered as composer-v2 does.
    * the language instruction is composer-v2's ``<instructions>`` line for ``query_language``.
    """
    facts = any(b.kind == "claim_row" for b in blocks)
    # N2 (s147-n2): the polarity rule rides in <sources> only when a claim row negates
    polarity = (
        (_FACTS_POLARITY_FRAMING,)
        if any(b.kind == "claim_row" and b.negates for b in blocks)
        else ()
    )
    parts: list[str] = []
    if history.strip():
        parts.append(history.strip())
    body = "\n".join(
        [_SOURCES_FRAMING, *polarity, *(render_conversation_block(b, facts) for b in blocks)]
    )
    parts.append(f"<sources>\n{body}\n</sources>")
    if tensions is not None:
        tension_body = "\n".join(
            _CONVERSATION_ONLY_TAG_RE.sub(r"<\1\\\2", _render_tension(t)) for t in tensions
        )
        parts.append(f"<tensions>\n{tension_body}\n</tensions>")
    parts.append(render_conversation_question(user_text, standalone_query, reshape_instruction))
    instruction = _LANGUAGE_INSTRUCTION.get(query_language, _LANGUAGE_INSTRUCTION_FALLBACK)
    parts.append(f"<instructions>\n{instruction}\n</instructions>")
    return "\n\n".join(parts)


def conversation_fixed_tokens(
    *,
    user_text: str,
    standalone_query: str | None,
    query_language: str,
    tensions: Sequence[TensionView] | None = None,
    reshape_instruction: str | None = None,
    chars_per_token: float | None = None,
) -> int:
    """Estimated tokens of a conversation message with NO history and NO blocks — the question, the empty
    ``<sources>`` wrapper, any ``<tensions>`` and the language instruction. This is what the per-turn budget split
    (``km.conversation.history.split_turn_budget``) charges as ``question_tokens``, so the fixed scaffolding is
    reserved, not left to the margin. Rounded up; ``chars_per_token`` None = the composer default."""
    msg = render_conversation_user_message(
        history="",
        blocks=(),
        user_text=user_text,
        standalone_query=standalone_query,
        query_language=query_language,
        tensions=tensions,
        reshape_instruction=reshape_instruction,
    )
    return math.ceil(est_tokens(msg, chars_per_token or _CONTEXT_CHARS_PER_TOKEN))


def conversation_block_tokens(
    block: CiteBlockV2, *, facts: bool = False, chars_per_token: float | None = None
) -> int:
    """Estimated tokens one block adds to a conversation message: its render plus its joining newline, rounded up.

    With :func:`conversation_fixed_tokens` and the history block's estimate (+1 for its joining blank line) the
    sum bounds the rendered message's estimate from above (pinned by the lane COMPOSE shape tests)."""
    cpt = chars_per_token or _CONTEXT_CHARS_PER_TOKEN
    return math.ceil(est_tokens(render_conversation_block(block, facts) + "\n", cpt))


# --------------------------------------------------------------------------- context budget
# Session-31 Block-3: composer-v2 assembled its user message with NO bound, and the first real
# /ask died on it — full entity-page markdown + chunks + tensions rendered ~300 KB against
# km-generate's 65,535 window (prompt >= 63,488 input tokens + 2,048 requested output).
#
# The mechanism is deliberately the SAME one OI-92 already established for the page-overview
# call (``km.synth.render.select_overview_context``): a conservative chars/token estimate and a
# window ceiling of ``window - margin - output - est(system_prompt)``. ``est_tokens`` is
# IMPORTED rather than reimplemented so there is one estimator in the tree.
#
# What is NOT copied from OI-92 is its 8,000-token QUALITY cap. That cap exists because a
# 900-token entity overview *dilutes* as facts grow — an argument about summarisation, not about
# windows. The composer's job is the opposite: Design §7 (line 333) hands it every matched page,
# chunk and tension precisely so the answer can be grounded in all of them. So the only bound
# here is the safety ceiling, and a context that fits is never touched.
_CONTEXT_WINDOW_TOKENS = 65535  # served max_model_len (65535, NOT 65536 — probed 2026-07-26)
#: Slop headroom. 4096 mirrors ``[synth].overview_context_margin_tokens`` and the extraction
#: precedent (``[extraction].context_margin_tokens``): the estimate is a chars/token heuristic
#: over text whose real tokenisation is model-dependent, the chat template adds unmodelled
#: role/framing tokens, and being 4 K short costs a little context while being 1 token over
#: costs the whole answer. The asymmetry is the whole argument.
_CONTEXT_MARGIN_TOKENS = 4096
#: Conservative vs the live-measured 3.07 for Cyrillic-dense text, so the ceiling never
#: UNDER-counts and slips a request past the window (same value/rationale as OI-92).
_CONTEXT_CHARS_PER_TOKEN = 2.5
#: ``_user_visible_tensions`` has no LIMIT, so the number of ``<tension>`` blocks is bounded
#: HERE. Dropping one is not a user-visible loss: ``tension_coverage_check`` finds it missing
#: and ``append_tension_callouts`` renders it mechanically (addendum #1 — FR-R5 coverage is
#: structural, not model-dependent). Tensions are ranked by impact DESC upstream, so the cap
#: keeps the highest-impact ones for the model to weave into prose.
_MAX_TENSIONS = 12


@dataclass(frozen=True)
class ContextFit:
    """What the token budget admitted — and what it dropped (OI-29: never a silent trim).

    ``pages``/``chunks``/``tensions`` are the admitted PREFIXES of the ranked inputs; the
    ``dropped_*`` counts are what the caller records on the degradation ledger and the answer
    row. ``floor_exceeded`` is the honest case the budget cannot fix: even the irreducible
    floor (the first chunk, or the top page when there are no chunks) exceeds the budget, so
    the request is sent anyway and may still 400 — which ``run_ask`` contains.
    """

    pages: tuple[PageRef, ...]
    chunks: tuple[CiteBlock, ...]
    tensions: tuple[TensionView, ...]
    dropped_pages: int
    dropped_chunks: int
    dropped_tensions: int
    est_tokens: int
    budget_tokens: int
    floor_exceeded: bool
    # Session 111 lane r4 (DARK): the admitted claim-table rows and how many the budget dropped. Empty / 0 unless
    # rows were offered — and then the detail shape below is today's byte for byte.
    rows: tuple[ClaimRow, ...] = ()
    dropped_rows: int = 0

    @property
    def trimmed(self) -> bool:
        return bool(
            self.dropped_pages or self.dropped_chunks or self.dropped_tensions or self.dropped_rows
        )

    def as_detail(self) -> dict[str, int | bool]:
        """The wire/ledger shape — counts only, no content."""
        return {
            "dropped_pages": self.dropped_pages,
            "dropped_chunks": self.dropped_chunks,
            "dropped_tensions": self.dropped_tensions,
            "kept_pages": len(self.pages),
            "kept_chunks": len(self.chunks),
            "est_tokens": self.est_tokens,
            "budget_tokens": self.budget_tokens,
            "floor_exceeded": self.floor_exceeded,
            # lane r4: the row counts ONLY when rows were offered (a lever-off detail is unchanged)
            **(
                {"dropped_rows": self.dropped_rows, "kept_rows": len(self.rows)}
                if self.rows or self.dropped_rows
                else {}
            ),
        }


def context_budget_tokens(cfg: Config) -> int:
    """Input-token ceiling for the composer-v2 user message.

    ``window - margin - max_tokens - est(system prompt)`` — the OI-92 window-ceiling formula,
    with km.toml ``[composer]`` overrides and code defaults mirroring it (config convention).
    The system prompt is charged because it occupies the same window as the user message.

    W8-2 session 90 lane R: the charge is the RESOLVED prompt, not the default one. A per-model
    prompt that is 2 KB longer takes that space out of the SAME window the pages and chunks
    compete for, so a budget computed against v4 while v5 is composing would over-admit context
    by exactly the difference — the class of defect the budget exists to prevent.
    """
    return _budget_for_system_prompt(cfg, _system_prompt_v3(cfg))


def point_context_budget_tokens(cfg: Config, system_text: str) -> int:
    """Input-token ceiling for the composer-v1 (point path) user message — session 111 lane r1.

    The SAME window formula as :func:`context_budget_tokens`, charging the point path's RESOLVED
    system prompt (the one :func:`compose_answer` already resolved and sends — never a second
    resolution, which could differ across an identity-read window).
    """
    return _budget_for_system_prompt(cfg, system_text)


def _budget_for_system_prompt(cfg: Config, system_text: str) -> int:
    composer_cfg = cfg.toml.get("composer", {})
    window = float(composer_cfg.get("context_window_tokens", _CONTEXT_WINDOW_TOKENS))
    margin = float(composer_cfg.get("context_margin_tokens", _CONTEXT_MARGIN_TOKENS))
    # W8-2 lane A4: with the reasoning lever ON the thinking trace occupies the SAME window as
    # the answer, so the input ceiling must shrink by the larger output budget, not by 2048.
    out_max = float(composer_output_tokens(cfg, int(composer_cfg.get("max_tokens", 2048))))
    cpt = float(composer_cfg.get("context_chars_per_token", _CONTEXT_CHARS_PER_TOKEN))
    return int(window - margin - out_max - est_tokens(system_text, cpt))


def fit_context_point(
    *,
    query: str,
    query_language: str,
    blocks: Sequence[CiteBlock],
    budget_tokens: int,
    chars_per_token: float = _CONTEXT_CHARS_PER_TOKEN,
    drop_order: Sequence[UUID] | None = None,
) -> ContextFit:
    """Drop TAIL chunk blocks until composer-v1's rendered user message fits ``budget_tokens``.

    ``drop_order`` (session 111 lane r4, DARK): drop blocks in THIS chunk-id order instead of from the tail (the
    document-aware trim: every second passage before any document's first). Kept blocks keep their rerank order and
    their cite ids, so a middle drop leaves a gap ([1] [2] [4]) — deliberate: the trace's cite ids are pre-fit.

    The point path's blocks arrive in rerank order (``selected``), so the tail is the weakest
    evidence; the first block is the irreducible floor (``floor_exceeded`` is reported and the
    request is sent anyway — the point path's overflow stays deliberately unguarded, as before).
    Whole blocks only (invariant 1). Dropping from the tail keeps every kept block's cite id, so
    the [n] numbering the model sees is the same numbering the citation check resolves.
    """
    kept = list(blocks)
    floor_exceeded = False
    pending = list(drop_order) if drop_order is not None else None
    while True:
        est = est_tokens(_render_user_message(query, query_language, kept), chars_per_token)
        if est <= budget_tokens:
            break
        if len(kept) > 1:
            if pending is None:
                kept.pop()
            else:
                kept_ids = {b.chunk_id for b in kept}
                while pending and pending[0] not in kept_ids:
                    pending.pop(0)
                if not pending:
                    raise ValueError("fit_context_point: drop_order does not cover the kept blocks")
                victim = pending.pop(0)
                kept = [b for b in kept if b.chunk_id != victim]
        else:
            floor_exceeded = True
            break
    return ContextFit(
        pages=(),
        chunks=tuple(kept),
        tensions=(),
        dropped_pages=0,
        dropped_chunks=len(blocks) - len(kept),
        dropped_tensions=0,
        est_tokens=int(est),
        budget_tokens=budget_tokens,
        floor_exceeded=floor_exceeded,
    )


def fit_context_v2(
    *,
    query: str,
    query_language: str,
    pages: Sequence[PageRef],
    chunks: Sequence[CiteBlock],
    tensions: Sequence[TensionView],
    budget_tokens: int,
    chars_per_token: float = _CONTEXT_CHARS_PER_TOKEN,
    max_tensions: int = _MAX_TENSIONS,
    rows: Sequence[ClaimRow] = (),
    chunk_drop_order: Sequence[UUID] | None = None,
    chunk_floor: frozenset[UUID] | None = None,
) -> ContextFit:
    """Drop whole lowest-priority blocks until the RENDERED user message fits ``budget_tokens``.

    Session 111 lane r4 (DARK): with ``rows`` (the claim-table tier) or a ``chunk_drop_order`` (document-first
    selection) the fit follows :func:`km.retrieval.selection.drop_plan` BELOW the pages: chunks outside
    ``chunk_floor`` in ``chunk_drop_order`` -> claim rows tail first -> the floor chunks. Defaults: the drop order is
    today's tail, the floor is the top-reranked chunk. With neither, the loop below is today's, byte for byte.

    The order is a priority order, not a size order:

    * **Pages are scaffold.** They arrive ranked (matched entity/topic pages, then scaffolding),
      they are by far the largest blocks — a whole entity page's markdown — and the chunk
      evidence they summarise is still present. So the tail page goes first.
    * **Chunks are the evidence floor.** They are the raw provenance the point path selected and
      the only thing that can ground a cited sentence, so they are trimmed only once EVERY page
      is gone, and never below the first (top-reranked) chunk.
    * **Tensions stay**, subject to ``max_tensions`` (see the constant): they are small,
      user-facing, and FR-R5 coverage is guaranteed mechanically downstream regardless.

    Whole blocks only — a truncated page or chunk would let the model cite a fact whose span no
    longer supports it (invariant 1). The message is re-RENDERED each round rather than costed
    incrementally, so the framing, the question and the instruction block are all charged and
    the returned ``est_tokens`` describes the exact string that will be sent.
    """
    if rows or chunk_drop_order is not None:
        return _fit_context_v2_planned(
            query=query,
            query_language=query_language,
            pages=pages,
            chunks=chunks,
            tensions=tensions,
            budget_tokens=budget_tokens,
            chars_per_token=chars_per_token,
            max_tensions=max_tensions,
            rows=rows,
            chunk_drop_order=chunk_drop_order,
            chunk_floor=chunk_floor,
        )
    kept_pages = list(pages)
    kept_chunks = list(chunks)
    kept_tensions = list(tensions[:max_tensions])
    floor_exceeded = False

    while True:
        blocks = build_blocks_v2(kept_pages, kept_chunks)
        rendered = _render_user_message_v2(query, query_language, blocks, kept_tensions)
        est = est_tokens(rendered, chars_per_token)
        if est <= budget_tokens:
            break
        if len(kept_pages) > 1 or (kept_pages and kept_chunks):
            kept_pages.pop()
        elif len(kept_chunks) > 1:
            kept_chunks.pop()
        else:
            # Irreducible: one chunk (or, with no chunks, one page). Report it and send anyway
            # — a 400 contained by run_ask beats silently answering from nothing.
            floor_exceeded = True
            break

    return ContextFit(
        pages=tuple(kept_pages),
        chunks=tuple(kept_chunks),
        tensions=tuple(kept_tensions),
        dropped_pages=len(pages) - len(kept_pages),
        dropped_chunks=len(chunks) - len(kept_chunks),
        dropped_tensions=len(tensions) - len(kept_tensions),
        est_tokens=int(est),
        budget_tokens=budget_tokens,
        floor_exceeded=floor_exceeded,
    )


def _fit_context_v2_planned(
    *,
    query: str,
    query_language: str,
    pages: Sequence[PageRef],
    chunks: Sequence[CiteBlock],
    tensions: Sequence[TensionView],
    budget_tokens: int,
    chars_per_token: float,
    max_tensions: int,
    rows: Sequence[ClaimRow],
    chunk_drop_order: Sequence[UUID] | None,
    chunk_floor: frozenset[UUID] | None,
) -> ContextFit:
    """:func:`fit_context_v2` under the row-4 levers (lane r4). Pages go first (tail first, as today); then the
    :func:`km.retrieval.selection.drop_plan` sequence; the irreducible floor is ONE evidence block (a chunk or a row)."""
    from km.retrieval.selection import drop_plan

    order = (
        list(chunk_drop_order)
        if chunk_drop_order is not None
        else [c.chunk_id for c in reversed(chunks)]
    )
    floor = chunk_floor if chunk_floor is not None else frozenset(c.chunk_id for c in chunks[:1])
    plan = drop_plan(order, floor, list(range(len(rows))))
    kept_pages = list(pages)
    kept_chunk_ids = {c.chunk_id for c in chunks}
    kept_row_idx = set(range(len(rows)))
    kept_tensions = list(tensions[:max_tensions])
    floor_exceeded = False

    def current() -> tuple[list[CiteBlock], list[ClaimRow]]:
        return (
            [c for c in chunks if c.chunk_id in kept_chunk_ids],
            [r for i, r in enumerate(rows) if i in kept_row_idx],
        )

    while True:
        kc, kr = current()
        rendered = _render_user_message_v2(
            query, query_language, build_blocks_v2(kept_pages, kc, kr), kept_tensions
        )
        est = est_tokens(rendered, chars_per_token)
        if est <= budget_tokens:
            break
        evidence = len(kc) + len(kr)
        if len(kept_pages) > 1 or (kept_pages and evidence):
            kept_pages.pop()
            continue
        dropped = False
        while plan and evidence > 1 and not dropped:
            _kind, ident = plan.pop(0)
            if isinstance(ident, UUID) and ident in kept_chunk_ids:
                kept_chunk_ids.discard(ident)
                dropped = True
            elif isinstance(ident, int) and ident in kept_row_idx:
                kept_row_idx.discard(ident)
                dropped = True
        if not dropped:
            floor_exceeded = True
            break
    kc, kr = current()
    return ContextFit(
        pages=tuple(kept_pages),
        chunks=tuple(kc),
        tensions=tuple(kept_tensions),
        dropped_pages=len(pages) - len(kept_pages),
        dropped_chunks=len(chunks) - len(kc),
        dropped_tensions=len(tensions) - len(kept_tensions),
        est_tokens=int(est),
        budget_tokens=budget_tokens,
        floor_exceeded=floor_exceeded,
        rows=tuple(kr),
        dropped_rows=len(rows) - len(kr),
    )


def compose_answer_v2(
    llm: LLMClient,
    cfg: Config,
    *,
    query: str,
    query_language: str,
    pages: Sequence[PageRef],
    chunks: Sequence[CiteBlock],
    tensions: Sequence[TensionView],
    feedback: str | None = None,
    stream_cb: Callable[[str], None] | None = None,
    on_fit: Callable[[ContextFit], None] | None = None,
    on_prompt: Callable[[ResolvedPrompt], None] | None = None,
    reasoning_cb: Callable[[int], None] | None = None,
    rows: Sequence[ClaimRow] = (),
    chunk_drop_order: Sequence[UUID] | None = None,
    chunk_floor: frozenset[UUID] | None = None,
) -> ComposeV2:
    """Compose a synthesis answer over pages + chunks + user-visible tensions.

    Pages and chunks share ONE 1..n cite sequence (``build_blocks_v2``); the returned
    ``cite_index`` maps every ``[n]`` to its ``('page'|'chunk', id)`` for the tension /
    citation post-checks. With ``stream_cb`` the draft streams (M29 SSE path), else it
    blocks. Requires at least one page or chunk — empty selections are answered upstream
    (M29 "corpus does not contain"). ``tensions`` may be empty.

    ``feedback`` (OI-28 D3): a correction message appended as an extra ``user`` turn on
    the regeneration attempt. Because it changes the prompt, the greedy temp-0 regen is no
    longer a byte-identical no-op — it can actually correct the offending citations.

    ``on_fit`` (session-31): receives the :class:`ContextFit` describing what the token budget
    admitted. The budget is applied HERE rather than left to the caller on purpose — an
    unbudgeted caller is exactly the defect this closes — and ``on_fit`` is how the trim reaches
    the degradation ledger and the answer row instead of happening silently (OI-29). Note the
    returned ``cite_index`` is numbered over the TRIMMED set, so a caller running the citation
    post-check must rebuild its blocks from ``fit.pages``/``fit.chunks``.

    ``on_prompt`` (W8-2 session 90 lane R) receives the :class:`ResolvedPrompt` this call used —
    which per-model prompt, its sha, the served model root and why. Same reason as ``on_fit``:
    a resolution that only lives inside this function is invisible on the answer.

    ``reasoning_cb`` (OI-404): as in :func:`compose_answer` — streamed branch only, count only.
    """
    if not pages and not chunks and not rows:
        raise ValueError(
            "compose_answer_v2: no pages or chunks — empty selections are answered upstream (M29)"
        )
    composer_cfg = cfg.toml.get("composer", {})
    max_tokens = int(composer_cfg.get("max_tokens", 2048))
    temperature = float(composer_cfg.get("temperature", 0.2))
    cpt = float(composer_cfg.get("context_chars_per_token", _CONTEXT_CHARS_PER_TOKEN))
    max_tensions = int(composer_cfg.get("max_tensions", _MAX_TENSIONS))
    correction = f"<correction>\n{feedback}\n</correction>" if feedback else None
    # The correction turn rides in the SAME window, so it is charged against the budget —
    # otherwise the regeneration that is supposed to rescue a flagged answer is the one call
    # most likely to overflow.
    budget = context_budget_tokens(cfg) - int(est_tokens(correction or "", cpt))
    fit = fit_context_v2(
        query=query,
        query_language=query_language,
        pages=pages,
        chunks=chunks,
        tensions=tensions,
        budget_tokens=budget,
        chars_per_token=cpt,
        max_tensions=max_tensions,
        rows=rows,
        chunk_drop_order=chunk_drop_order,
        chunk_floor=chunk_floor,
    )
    if on_fit is not None:
        on_fit(fit)
    # Rebuilt AFTER the trim so the 1..n sequence stays dense and every delivered [n] resolves.
    blocks = build_blocks_v2(fit.pages, fit.chunks, fit.rows)
    cite_index: CiteIndex = {b.cite_id: (b.kind, b.ref_id) for b in blocks}
    model = generate_model(cfg)  # OI-122: phase-resolved, resolved once for both branches
    prompt = resolved_prompt_for(cfg, ROLE_SYNTHESIS)
    if on_prompt is not None:
        on_prompt(prompt)
    messages = [
        {"role": "system", "content": prompt.text},
        {
            "role": "user",
            "content": _render_user_message_v2(query, query_language, blocks, fit.tensions),
        },
    ]
    if correction:
        messages.append({"role": "user", "content": correction})
    if stream_cb is not None:
        markdown = llm.generate_stream(
            messages,
            model=model,
            temperature=temperature,
            on_delta=stream_cb,
            **_generate_kwargs(cfg, max_tokens, streaming=True),
            **_reasoning_kwargs(cfg, reasoning_cb),
        )
    else:
        markdown = llm.generate(
            messages,
            model=model,
            temperature=temperature,
            **_generate_kwargs(cfg, max_tokens, streaming=False),
        )
    if not fit.tensions:
        # OI-216(b): no tension was supplied, so no conflict callout can be legitimate —
        # drop the prompt scaffolding the model echoes instead of shipping it to the user.
        markdown = _drop_tension_callouts(markdown)
    return markdown, cite_index
