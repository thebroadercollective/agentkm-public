"""R-110-12 tier 3 — map-reduce over the remainder (session 136 lane g3; RD REDESIGN-PLAN rev 3 D.3 (ii-b) / D.4).

ON since owner ruling R-136-99 (session 136; the OI-744 reading was FAIL by rule, overridden). Owner ruling R-110-12
(tiered breadth): "multi-pass summarisation only on overflow and only once measured"; funded in Wave 9 by S117-Q023
("fund both", OI-517). Nothing in the /ask path calls the model here unless
``[retrieval.redesign] tier3_mode = "map_reduce"`` (km.toml-only: the ``retrieval.redesign.`` prefix is in
``config.ADMIN_EDITABLE_EXCLUDE_PREFIXES``); km.toml ships it since R-136-99. ABSENT == ``"off"`` == the pre-flip behaviour,
byte for byte.

WHAT IT DOES. Tier 1 (the selection the point path made) represents at most its ceiling of documents. When the
rerank pool holds ELIGIBLE (``>= tau``) passages from documents tier 1 did not represent — "the relevant documents
above the floor exceed tier 1's capacity" (RD D.4) — those passages are the REMAINDER. Breadth is detected from DATA,
never by a classifier or an LLM call. The remainder is cut into batches of at most ``tier3_map_batch_passages``
passages (RD D.3: "~30"), at most ``tier3_max_map_calls`` batches (a cost bound; what does not fit is left unmapped and
disclosed by the coverage line as "not read"). Each batch is one km-generate MAP call (thinking off, in PARALLEL —
OI-390) that writes short notes, each ending with batch-local ``[n]`` markers. The REDUCE is the ordinary composer:
every remainder passage cited by a kept note joins the composer's blocks as a DIGEST block — the raw chunk's
provenance coordinates (chunk id, document, canonical offsets, page) with the notes as its text, behind
:data:`DIGEST_HEAD`. The composer cites a digest as ``[k]``, and ``[k]`` resolves to the RAW chunk: a map summary is
never itself a citable source (invariant 1). Digest blocks sit at the TAIL of the context, so the budget fit drops
them before any tier-1 passage.

FAIL-OPEN. A map call that raises, or a remainder block read that fails, costs only that batch (its documents stay
"not read" on the coverage line); the failure is recorded on ``post_check.tier3`` (exception TYPE names only), logged
as a WARNING, and ``km.retrieval.ask`` turns it into the throttled ``retrieval.tier3_map_failed`` ledger row + a wire
warning (Fable r1 MAJOR-1). The answer is never denied by tier 3 — with ONE exception (Fable r1 MINOR-3): the map
prompt resolution (``resolve_prompt()``) sits outside the fail-open, deliberately: it never raises on a plane fault
(an unread identity resolves to the default), and a mis-configured ``[prompts.composer_map]`` already refuses km-api
boot (``validate_prompts_config``), so after a clean boot it cannot deny an answer.

Pure functions plus one orchestrator (:func:`run_tier3`) that takes its collaborators as arguments, so the reading
lane can replay the planner and parser over frozen pools.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from km.common.config import ConfigError, cfg_value, generate_model
from km.common.llm import thinking_kwargs
from km.pus.scope import bind_request_scope
from km.retrieval.types import RerankedCandidate

log = logging.getLogger(__name__)

_PREFIX = "retrieval.redesign."
TIER3_MODE_KEY = _PREFIX + "tier3_mode"
BATCH_PASSAGES_KEY = _PREFIX + "tier3_map_batch_passages"
MAX_MAP_CALLS_KEY = _PREFIX + "tier3_max_map_calls"
MAP_MAX_TOKENS_KEY = _PREFIX + "tier3_map_max_tokens"

MODE_OFF = "off"
MODE_MAP_REDUCE = "map_reduce"
TIER3_MODES = frozenset({MODE_OFF, MODE_MAP_REDUCE})

#: RD REDESIGN-PLAN rev 3 D.3 (ii-b): "batches of ~30 chunks". A pre-registered constant, not a measured value.
DEFAULT_BATCH_PASSAGES = 30
#: A cost bound (RD F: "ceil(D / ~30) map calls + 1 reduce"), pre-registered, not measured: 4 x 30 = 120 passages,
#: the top of the RD pool estimate (~85-125 passages). Tuned only by the reading.
DEFAULT_MAX_MAP_CALLS = 4
#: The map call's output budget. Notes are short; a pre-registered constant, not measured.
DEFAULT_MAP_MAX_TOKENS = 1024
#: The smallest output budget accepted: below it a note list cannot be written at all.
MIN_MAP_MAX_TOKENS = 128

#: The prompt ROLE of the map call (``km.common.prompts``; default ``prompts/composer/map-v1.md``).
ROLE_MAP = "composer_map"

MAX_NOTE_CHARS = 400
MAX_DIGEST_CHARS = 1600
#: The digest block's head line — the composer is told, in the block itself, that this text is machine-written
#: notes and that the cited source passage is the evidence of record.
DIGEST_HEAD = (
    "[Machine-written notes taken from this source for the question - not a quotation; "
    "the source passage itself is the evidence of record.]"
)


# ============================================================================ levers


def tier3_mode(cfg: dict) -> str:
    """The configured mode; ABSENT == ``off``. An unknown (or non-string) value fails loud."""
    mode = cfg_value(cfg, TIER3_MODE_KEY, MODE_OFF)
    if not isinstance(mode, str) or mode not in TIER3_MODES:
        raise ConfigError(f"{TIER3_MODE_KEY}={mode!r} — must be one of {sorted(TIER3_MODES)}")
    return mode


def _int_key(cfg: dict, key: str, default: int, *, minimum: int) -> int:
    raw = cfg_value(cfg, key, default)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < minimum:
        raise ConfigError(f"{key}={raw!r} — must be an integer >= {minimum}")
    return raw


def tier3_levers(cfg: dict) -> dict:
    """Resolve every tier-3 lever once (km-api boot via ``resolve_row4_levers``, and each /ask). The bounds are
    validated in EVERY mode, so a typo cannot lie dormant until the owner flips the mode; they are RETURNED only when
    the mode is on (an off resolution is ``{"tier3_mode": "off"}`` alone)."""
    mode = tier3_mode(cfg)
    bounds = {
        "tier3_map_batch_passages": _int_key(
            cfg, BATCH_PASSAGES_KEY, DEFAULT_BATCH_PASSAGES, minimum=1
        ),
        "tier3_max_map_calls": _int_key(cfg, MAX_MAP_CALLS_KEY, DEFAULT_MAX_MAP_CALLS, minimum=1),
        "tier3_map_max_tokens": _int_key(
            cfg, MAP_MAX_TOKENS_KEY, DEFAULT_MAP_MAX_TOKENS, minimum=MIN_MAP_MAX_TOKENS
        ),
    }
    return {"tier3_mode": mode, **bounds} if mode == MODE_MAP_REDUCE else {"tier3_mode": mode}


# ============================================================================ planner


@dataclass(frozen=True)
class Remainder:
    """The eligible pool passages of the documents tier 1 did not represent, in map order."""

    chunk_ids: tuple[UUID, ...]
    documents: tuple[UUID, ...]

    @property
    def triggered(self) -> bool:
        return bool(self.chunk_ids)


def plan_remainder(
    pool: Sequence[RerankedCandidate],
    *,
    tau: float,
    doc_of: Mapping[UUID, UUID],
    represented: Sequence[UUID],
) -> Remainder:
    """``pool`` is the rescored rerank pool in rerank order; ``represented`` the chunk ids tier 1 selected.

    Documents: every document with an eligible (``>= tau``) pool passage and no represented chunk, in the order of
    their first eligible passage. Order: the first eligible passage of each remainder document, then the rest in
    rerank order (the admission rule of :mod:`km.retrieval.selection`: cap 1 + backfill), so a binding call cap
    keeps breadth before depth. ``KeyError`` for a pool chunk missing from ``doc_of`` (never silently dropped)."""
    rep_docs = {doc_of[c] for c in represented if c in doc_of}
    eligible = [r.chunk_id for r in pool if r.rerank_score >= tau]
    docs: list[UUID] = []
    firsts: list[UUID] = []
    rest: list[UUID] = []
    for c in eligible:
        d = doc_of[c]
        if d in rep_docs:
            continue
        if d not in docs:
            docs.append(d)
            firsts.append(c)
        else:
            rest.append(c)
    return Remainder(chunk_ids=tuple(firsts + rest), documents=tuple(docs))


def plan_batches(
    chunk_ids: Sequence[UUID], *, batch_passages: int, max_calls: int
) -> tuple[list[tuple[UUID, ...]], tuple[UUID, ...]]:
    """``(batches, unmapped)``: consecutive batches of at most ``batch_passages``, at most ``max_calls`` of them;
    whatever does not fit is returned as ``unmapped`` (disclosed, never silently dropped)."""
    ids = tuple(chunk_ids)
    mapped = ids[: batch_passages * max_calls]
    batches = [mapped[i : i + batch_passages] for i in range(0, len(mapped), batch_passages)]
    return batches, ids[len(mapped) :]


# ============================================================================ map call text


def render_map_message(query: str, query_language: str, blocks: Sequence[Any]) -> str:
    """The map call's user message: the batch's passages numbered LOCALLY 1..n (the composer's own ``<chunk>``
    rendering), the question, and the notes' language."""
    from km.retrieval import composer as C

    chunks = "\n".join(
        C._render_chunk_tag(
            i,
            b.doc_title,
            b.source_type,
            b.language,
            b.page,
            b.visual,
            b.text,
        )
        for i, b in enumerate(blocks, start=1)
    )
    answer = C._LANGUAGE_INSTRUCTION.get(query_language)
    instruction = (
        answer.replace("Answer in", "Write the notes in", 1)
        if answer
        else "Write the notes in the language of the question."
    )
    return f"<chunks>\n{chunks}\n</chunks>\n\n<question>\n{query}\n</question>\n\n{instruction}"


@dataclass(frozen=True)
class Note:
    """One kept note: its text (markers removed) and the batch-local passage numbers it cites."""

    text: str
    cites: tuple[int, ...]


_MARKER_RE = re.compile(r"\[(\d+)\]")
_DOUBLE_BRACKET_RE = re.compile(r"\[\[[^\[\]]*\]\]")
#: Fable r1 MINOR-2: any single-bracket token left AFTER the [n] markers are removed ("[-1]", "[a]", "[ ]") — model-facing
#: noise in a digest, never a citation; stripped from the KEPT text.
_STRAY_BRACKET_RE = re.compile(r"\[[^\[\]]*\]")
_BULLET_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
_TAG_RE = re.compile(r"<(/?)(chunk|chunks|page|tension|facts?|question)\b", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+(?=[.,;:!?)])")
_NONE_RE = re.compile(r"^\s*none\.?\s*$", re.IGNORECASE)


def parse_map_notes(reply: str, *, n_passages: int) -> tuple[list[Note], int]:
    """``(notes, dropped)``. A line is KEPT only when it carries >= 1 ``[n]`` marker and EVERY marker is in
    ``1..n_passages``; otherwise the whole line is dropped and counted (a note the composer could not trace to a raw
    passage must never reach it). ``[[...]]`` provenance markers are masked first — never a citation. ``NONE`` or an
    empty reply is zero notes, zero dropped. Deterministic: the reading replays it on frozen replies."""
    if not reply.strip() or _NONE_RE.match(reply):
        return [], 0
    notes: list[Note] = []
    dropped = 0
    for raw in reply.splitlines():
        line = _BULLET_RE.sub("", raw).strip()
        if not line:
            continue
        masked = _DOUBLE_BRACKET_RE.sub(" ", line)
        cites = [int(m.group(1)) for m in _MARKER_RE.finditer(masked)]
        if not cites or any(n < 1 or n > n_passages for n in cites):
            dropped += 1
            continue
        text = _STRAY_BRACKET_RE.sub(" ", _MARKER_RE.sub(" ", masked))
        text = _TAG_RE.sub(lambda m: f"&lt;{m.group(1)}{m.group(2)}", text)
        text = _SPACE_BEFORE_PUNCT_RE.sub("", _WS_RE.sub(" ", text)).strip()
        if not text:
            dropped += 1
            continue
        if len(text) > MAX_NOTE_CHARS:
            text = text[: MAX_NOTE_CHARS - 1].rstrip() + "…"
        notes.append(Note(text=text, cites=tuple(dict.fromkeys(cites))))
    return notes, dropped


def digest_blocks(batch: Sequence[Any], notes: Sequence[Note], *, first_cite_id: int) -> list[Any]:
    """One digest block per batch passage cited by >= 1 note, in batch order, numbered from ``first_cite_id``. The
    block is the RAW block with only ``cite_id`` and ``text`` replaced (provenance coordinates untouched); its text
    is :data:`DIGEST_HEAD` + the notes citing it, one per line, bounded by :data:`MAX_DIGEST_CHARS`."""
    out: list[Any] = []
    for i, block in enumerate(batch, start=1):
        lines = [f"- {n.text}" for n in notes if i in n.cites]
        if not lines:
            continue
        body = DIGEST_HEAD
        for ln in lines:
            if len(body) + 1 + len(ln) > MAX_DIGEST_CHARS:
                break
            body = f"{body}\n{ln}"
        out.append(replace(block, cite_id=first_cite_id + len(out), text=body))
    return out


# ============================================================================ orchestration


@dataclass(frozen=True)
class Tier3Result:
    """What tier 3 adds to the composer (``blocks``: digests, in cite order) and the ``post_check.tier3`` record."""

    blocks: tuple[Any, ...]
    record: dict

    @property
    def chunk_ids(self) -> frozenset[UUID]:
        return frozenset(b.chunk_id for b in self.blocks)


def _map_one(llm: Any, cfg: Any, prompt_text: str, message: str, max_tokens: int) -> str:
    """ONE map call: km-generate (the phase-resolved alias), thinking OFF (owner ruling 2026-09-14), cache-busted."""
    return llm.generate(
        [{"role": "system", "content": prompt_text}, {"role": "user", "content": message}],
        model=generate_model(cfg),
        max_tokens=max_tokens,
        temperature=0.0,
        extra_body={"cache": {"no-cache": True}, **thinking_kwargs(False)},
    )


def run_tier3(
    *,
    llm: Any,
    cfg: Any,
    result: Any,
    tier1_blocks: Sequence[Any],
    read_blocks: Callable[[Sequence[UUID]], list[Any]],
    resolve_prompt: Callable[[], Any],
) -> Tier3Result | None:
    """Tier 3 for one ask. ``None`` when the lever is off (no record at all: the lever-off answer is today's).

    ``result`` is the point path's ``PointPathResult`` (``reranked``, ``tau``, ``pool_docs``); ``tier1_blocks`` the
    blocks tier 1 selected; ``read_blocks(ids)`` returns CiteBlocks for remainder chunk ids (a DB read the caller
    owns — it must not hold a transaction across the map calls); ``resolve_prompt()`` the map role's
    ``ResolvedPrompt``. The map calls run in PARALLEL (one worker per batch, at most ``tier3_max_map_calls``)."""
    toml = cfg.toml if hasattr(cfg, "toml") else cfg
    lv = tier3_levers(toml)
    if lv["tier3_mode"] == MODE_OFF:
        return None
    t0 = time.monotonic()
    record: dict = {"mode": lv["tier3_mode"], "triggered": False}
    pool_docs = getattr(result, "pool_docs", None)
    tau = getattr(result, "tau", None)
    if pool_docs is None or tau is None:
        record["reason"] = "no_pool"
        return Tier3Result(blocks=(), record=record)
    doc_of = {c: d for c, (d, _t) in pool_docs.items()}
    rem = plan_remainder(
        result.reranked, tau=tau, doc_of=doc_of, represented=[b.chunk_id for b in tier1_blocks]
    )
    record.update(remainder_documents=len(rem.documents), remainder_passages=len(rem.chunk_ids))
    if not rem.triggered:
        record["reason"] = "tier1_holds_every_eligible_document"
        return Tier3Result(blocks=(), record=record)
    record["triggered"] = True
    batches, unmapped = plan_batches(
        rem.chunk_ids,
        batch_passages=lv["tier3_map_batch_passages"],
        max_calls=lv["tier3_max_map_calls"],
    )
    record.update(batches=len(batches), unmapped_passages=len(unmapped))
    try:
        by_id = {b.chunk_id: b for b in read_blocks([c for batch in batches for c in batch])}
        batch_blocks = [[by_id[c] for c in batch] for batch in batches]
    except Exception as exc:  # noqa: BLE001 — tier 3 is additive; never break the answer
        log.warning(
            "tier 3 remainder block read failed (%s); tier 3 falls open", type(exc).__name__
        )
        record.update(
            read_failure=type(exc).__name__, wall_ms=round((time.monotonic() - t0) * 1e3, 1)
        )
        return Tier3Result(blocks=(), record=record)
    prompt = resolve_prompt()
    record["prompt"] = prompt.as_stamp()
    query, qlang = result.normalized_query, result.query_language
    messages = [render_map_message(query, qlang, bb) for bb in batch_blocks]
    width = max(1, min(len(messages), lv["tier3_max_map_calls"]))
    record["map_width"] = width

    def one(msg: str) -> tuple[str | None, str | None]:
        try:
            return _map_one(llm, cfg, prompt.text, msg, lv["tier3_map_max_tokens"]), None
        except Exception as exc:  # noqa: BLE001 — fail-open per batch; the TYPE name is recorded
            log.warning("tier 3 map call failed (%s); this batch falls open", type(exc).__name__)
            return None, type(exc).__name__

    # PUS-P4-H1: the map workers run under the caller's request plane and store (a bare pool thread would open the
    # corpus engine under a personal request). On the corpus the wrap returns ``one`` itself.
    with ThreadPoolExecutor(max_workers=width, thread_name_prefix="tier3-map") as ex:
        replies = list(ex.map(bind_request_scope(one), messages))

    digests: list[Any] = []
    per_batch: list[dict] = []
    #: Session 138 lane L-B (B5 / OI-781): the documents the map pass actually READ — every document with a passage in
    #: a batch whose map call answered (a failed batch read nothing). The coverage ledger files an eligible one that
    #: kept nothing under "checked in the summary pass", never "not read".
    mapped: list[UUID] = []
    next_cite = len(tier1_blocks) + 1
    for bb, (reply, failure) in zip(batch_blocks, replies, strict=True):
        if failure is not None or reply is None:
            per_batch.append({"passages": len(bb), "failure": failure or "NoReply"})
            continue
        for b in bb:
            if b.doc_id not in mapped:
                mapped.append(b.doc_id)
        notes, dropped = parse_map_notes(reply, n_passages=len(bb))
        new = digest_blocks(bb, notes, first_cite_id=next_cite + len(digests))
        digests.extend(new)
        per_batch.append(
            {
                "passages": len(bb),
                "notes_kept": len(notes),
                "notes_dropped": dropped,
                "digests": len(new),
            }
        )
    summarised: list[UUID] = []
    for b in digests:
        if b.doc_id not in summarised:
            summarised.append(b.doc_id)
    record.update(
        per_batch=per_batch,
        failed_batches=sum(1 for p in per_batch if "failure" in p),
        digest_chunks=[str(b.chunk_id) for b in digests],
        digest_documents=[str(d) for d in summarised],
        mapped_documents=[str(d) for d in mapped],
        wall_ms=round((time.monotonic() - t0) * 1e3, 1),
    )
    return Tier3Result(blocks=tuple(digests), record=record)
