"""End-to-end ask flow (Wave 3b Task 10 + Wave 5 Task 13) — addendum M29, Design §7.

``run_ask`` drives the pinned M29 sequence, branching on the router (Task 13):

* **point-only** (``route().mode == 'point'``, or the router degrades / finds nothing to
  synthesize): the Wave-3b path is UNCHANGED — point path → ``build_blocks(selected)`` →
  persist trace (own txn, BEFORE composition) → compose (composer-v1, DRAFT streams) →
  ``citation_check`` (+ the OI-280 zero-assertion check) → confirmed / recompose-once →
  replaced / ``strip_and_flag`` → flagged.
* **point+synthesis** (``route().mode == 'point+synthesis'`` AND there are chunks AND the
  synthesis selection yields pages/tensions/scaffold): BOTH the point path (chunks) and
  ``select_synthesis`` (pages + authority-capped clusters + user-visible tensions) run;
  ``compose_answer_v2`` composes over ``<pages>``/``<chunks>``/``<tensions>``; then two
  SERVER-SIDE post-checks fire — ``citation_check`` (unresolved ``[n]`` → ``strip_and_flag``)
  AND ``tension_coverage_check`` (a missing ``⚖`` callout → mechanical ``append_tension_callouts``,
  structural, addendum #1) — a SINGLE regeneration attempt bridges both before the mechanical
  fallbacks. Only the post-checked FINAL answer is persisted.

OI-280 (D-IMPL-238 §3) adds ONE deterministic predicate to BOTH composition paths, at the same
seam as the citation check: an answer with ZERO assertive sentences (the bare ``[1]``, an empty or
whitespace answer, markers only) is a generation the citation check cannot speak about — it passes
``citation_check`` vacuously. ``is_zero_assertion_answer`` therefore joins ``check.ok`` in the
regen decision and in the terminal-status decision, so such an answer takes the SAME route an
unresolved ``[n]`` takes (recompose once, then ``flagged``) and needs NO new status and no SSE
change. It is deliberately NOT routed to the empty-selection template: selections existed, and
"the corpus does not contain this" would be a false statement about the corpus.

Synthesis terminal status precedence is ``flagged > appended > replaced > confirmed`` (an
unresolved ``[n]`` that survives the regeneration ``strip_and_flag``-s the answer and wins over a
mechanical tension append). All four are legitimate synthesis terminal statuses — ``flagged`` is
NOT a bug on the synthesis path (T13-DA minor 4): a citation failure on a synthesis answer is
reported as ``flagged`` exactly as on the point path (provenance invariant), so the M29 terminal
event's status set is ``{confirmed, replaced, appended, flagged}``, not just the first three.

Synthesis citations (``AskOutcome.citations``): composer-v2 numbers the delivered ``[n]`` markers
pages-first (pages 1..P, chunks P+1..P+C) via ``build_blocks_v2`` — the SAME numbering the persisted
markdown uses — so the synthesis branch ships the fused :class:`CiteBlockV2` list (carrying
``cite_id``/``kind``/``ref_id``), NOT the point-path chunk blocks (which are numbered 1..C and would
mis-map every ``[n]`` for the client, T13-DA major 1). The point-only branch still ships the plain
:class:`CiteBlock` list unchanged.

Empty ``selected`` skips composition entirely and answers with the fixed
corpus-does-not-contain template (RU/EN), status ``confirmed``.

Persistence (M6/NFR-7): the ``answers`` row + ``retrieval_traces.answer_id`` link (+ the NFR-4
``answer_timings`` merge into ``stages``) commit in ONE transaction, only after post-checks.

``trace_cb`` fires with the ``trace_id`` as soon as the trace commits (before the first draft
token). ``progress_cb`` fires with a short stage label so the SSE route can emit ``progress``
events during composition: ``composing`` on the synthesis path only (the point path never sent it,
Wave-3b-equivalent), and ``revising`` on EITHER path immediately before the non-streamed
regeneration (OI-404, session 106 — the regen is a second full model call the user otherwise
waits through in silence after the draft has streamed). ``reasoning_cb`` (OI-404) receives the
running reasoning-trace character count of the STREAMED draft while a reasoning serve thinks —
a count, never the trace — and only when ``[composer].reasoning`` is on.
"""

from __future__ import annotations

import dataclasses
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import text

from km.common.config import Config, ConfigError, cfg_value
from km.common.degradations import retrieval as degrade
from km.common.llm import is_context_overflow_400
from km.common.prompts import (
    SOURCE_IDENTITY_AMBIGUOUS,
    SOURCE_IDENTITY_UNREAD,
    ResolvedPrompt,
)
from km.decide import retrieval as _decide_retrieval
from km.graph.contract.fragments import hide_predicate
from km.retrieval.citations import cite_payload
from km.retrieval.claim_table import MODE_OFF as CLAIM_TABLE_MODE_OFF
from km.retrieval.claim_table import claim_table_mode
from km.retrieval.composer import (
    _MAX_TENSIONS,
    COMPOSER_V4_VERSION,
    COMPOSER_VERSION,
    ROLE_SYNTHESIS,
    CiteBlock,
    CiteBlockV2,
    ContextFit,
    build_blocks,
    build_blocks_v2,
    compose_answer,
    compose_answer_v2,
    composer_version_stamp,
    resolved_prompt_for,
    unresolved_version_stamp,
)
from km.retrieval.coverage import (
    append_coverage_line,
    coverage_ledger,
    coverage_line_enabled,
    render_coverage_line,
)
from km.retrieval.graph import SOURCE_REQUEST, current_request
from km.retrieval.hybrid import kg_arm_weight, map_quota_override, run_point_path
from km.retrieval.pool import pool_trace_params
from km.retrieval.post_checks import (
    append_tension_callouts,
    citation_check,
    fa_fold_inputs,
    flag_zero_assertion,
    fold_citation_digits,
    fold_persian_letters,
    is_zero_assertion_answer,
    page_only_answer,
    strip_and_flag,
    tension_coverage_check,
)
from km.retrieval.router import route
from km.retrieval.selection import MODE_DOCUMENT_FIRST, drop_order, floor_set
from km.retrieval.synth_select import _user_visible_tensions, select_synthesis
from km.retrieval.tier3 import ROLE_MAP, Tier3Result, run_tier3
from km.retrieval.trace import TraceRecord, build_trace, persist_answer, persist_trace
from km.retrieval.types import ARM_KG

__all__ = ["AskOutcome", "run_ask", "EMPTY_SELECTION_ANSWER"]

log = logging.getLogger(__name__)

STATUS_CONFIRMED = "confirmed"
STATUS_REPLACED = "replaced"
STATUS_FLAGGED = "flagged"
STATUS_APPENDED = "appended"  # synthesis: a missing tension callout was mechanically appended

#: ``progress`` stage labels (the SSE ``progress`` frame's ``stage``; an OPEN vocabulary the UI
#: renders title-cased). ``composing`` predates OI-404 and stays synthesis-only; ``revising``
#: (OI-404) announces the non-streamed regeneration on either path.
STAGE_COMPOSING = "composing"
STAGE_REVISING = "revising"
#: Session 138 lane L-B (B9, review M-1): the stepper's backend events. ``retrieving`` is the FIRST frame of every ask
#: (before the query embed — it precedes ``meta``, which needs the trace); ``checking`` fires once on every path that
#: composed, right after the draft and before its citation check (so before any ``revising``). "Writing" is the first
#: ``token`` frame, derived client-side. Order pinned by tests/unit/retrieval/test_ask_progress_order.py.
STAGE_RETRIEVING = "retrieving"
STAGE_CHECKING = "checking"

#: M29 fixed answers for an empty selection — "the corpus does not contain this"
#: is distinct from "no" (composer contract); the query's own language when there is a
#: template for it, EN otherwise (see empty_answer_language).
EMPTY_SELECTION_ANSWER = {
    "ru": "Корпус не содержит информации, позволяющей ответить на этот вопрос.",
    "en": "The corpus does not contain information that answers this question.",
    # E9 B1: Simplified Chinese, added with `zh` as the fifth query_language value.
    "zh": "语料库中没有可以回答此问题的信息。",
    # OI-394 / W8-1: the same sentence in German and Spanish. Reachable only when
    # [languages].query_detect_extra names the code (query-side lever, no activation) —
    # empty_answer_language() then names de/es and answers.answer_language stops reading
    # 'en' for a German or Spanish abstention.
    # "DAS Korpus" (Textsammlung; *der* Korpus is a body/carcass or a cabinet) — Fable
    # round 1, finding 5, fixed before the surge freezes the text.
    "de": "Das Korpus enthält keine Informationen, die diese Frage beantworten.",
    "es": "El corpus no contiene información que responda a esta pregunta.",
    # Farsi FA-1d.3 (session 141b, DESIGN §2.7): the same sentence in Persian (Persian ی/ک). NEEDS NATIVE CHECK (fa).
    "fa": "در مجموعه اسناد، اطلاعاتی برای پاسخ به این پرسش وجود ندارد.",
}


def empty_answer_language(query_language: str) -> str:
    """The key of EMPTY_SELECTION_ANSWER actually used — persisted as answers.answer_language,
    which must name the language of the persisted TEXT (ask.py invariant). Registry-keyed:
    any language with its own template answers in it; mixed/und/unknown -> 'en'.

    E9 B1: this REPLACES the two ``"ru" if query_language == "ru" else "en"`` literals. On the
    pre-B1 value set it is byte-identical to them (T-3,
    tests/unit/retrieval/test_answer_maps_identity.py).
    """
    return query_language if query_language in EMPTY_SELECTION_ANSWER else "en"


#: P14 (session 116, lane SW3): the delivered-answer language reading. The SAME floor the surge
#: citecheck uses for its lid176 answer reading (eval/tools/surge/citecheck.py DEFAULT_MIN_CHARS):
#: below it the text is too short for lid.176 and the query language is kept, marked ``assumed``.
ANSWER_LANG_MIN_CHARS = 200


def delivered_answer_language(
    markdown: str, query_language: str, *, target: str | None = None
) -> tuple[str, dict[str, Any]]:
    """``(answers.answer_language, post_check["answer_language"])`` read off the DELIVERED text.

    Platform P14: the stored label used to be ``query_language`` asserted ("the model answers in the
    query language"), never read. Now: lid.176's raw top label (``km.ingest.langdetect.
    predict_top_label``, the model already loaded in-process for query detection) when the text has
    at least ``ANSWER_LANG_MIN_CHARS`` characters AND the confidence clears qlang's pinned floor
    (``qlang.MIN_CONFIDENCE``); otherwise the query language, marked ``assumed``. The query language
    itself stays in ``retrieval_traces.query_language``. Never raises: a detector fault keeps the
    query language and names the fault (the answer is never lost to a label).

    ``target`` (session 138 lane L-B, B4 / OI-780) — the EXPLICITLY chosen answer language, or ``None`` for ``auto``
    (byte-identical to the pre-B4 reading). With a target the assumed value is the target (the composer was told to
    write in it) and the detail adds ``target`` + ``differs_from_target``; ``differs_from_query`` stays.
    """
    from km.retrieval.post_checks import EMPTY_ANSWER_NOTE, FLAG_NOTE, TENSION_CALLOUT_PREFIX
    from km.retrieval.qlang import MIN_CONFIDENCE

    detail: dict[str, Any] = {"method": "assumed", "value": None, "query_language": query_language}
    # Fable r1 MINOR-2: the machine-written ENGLISH boilerplate the post-checks append (the strip note, the
    # zero-assertion note, the tension-callout anchor) is not the composer's language — remove it before
    # the floor and the read, so it can neither lift a short non-English answer over the floor nor vote.
    text = markdown or ""
    for boiler in (FLAG_NOTE, EMPTY_ANSWER_NOTE, TENSION_CALLOUT_PREFIX):
        text = text.replace(boiler, "")
    stripped = text.strip()
    if len(stripped) >= ANSWER_LANG_MIN_CHARS:
        try:
            from km.ingest import langdetect

            label, conf = langdetect.predict_top_label(stripped)
            detail["lid176"] = {"label": label, "confidence": round(float(conf), 6)}
            if float(conf) >= MIN_CONFIDENCE and label != "und":
                detail["method"] = "lid176"
                detail["value"] = label
        except Exception as exc:  # noqa: BLE001 — a label reading never fails the answer
            detail["error"] = type(exc).__name__
    expected = target if target is not None else query_language
    lang = detail["value"] if detail["method"] == "lid176" else expected
    detail["differs_from_query"] = lang != query_language
    if target is not None:
        detail["target"] = target
        detail["differs_from_target"] = lang != target
    return lang, detail


@dataclass(frozen=True)
class AskOutcome:
    """Pinned Task-10/13 result: what the /ask route needs for the ``final`` SSE event."""

    trace_id: UUID
    answer_id: UUID
    markdown: str
    status: str  # 'confirmed' | 'replaced' | 'flagged' | 'appended'
    post_check: dict = field(hash=False)
    #: point-only ships plain ``CiteBlock``s (1..C); synthesis ships the fused ``CiteBlockV2``
    #: list (pages 1..P then chunks P+1..P+C) so the delivered [n]->source mapping matches the
    #: composer-v2 numbering baked into the persisted markdown (T13-DA major 1).
    citations: list[CiteBlock | CiteBlockV2] = field(hash=False)
    query_language: str = "en"
    composer_version: str = COMPOSER_VERSION
    tensions_rendered: list[UUID] = field(hash=False, default_factory=list)
    #: OI-122 residual — structured silent-degradation warnings for THIS ask
    #: (``km.common.degradations.retrieval``): phase/endpoint mismatch, router degrade, synthesis-context
    #: degrade. Empty on a healthy retrieval-phase ask. Also on the trace and the SSE `final`
    #: frame; safe to ship to the client (exception TYPE names only, never text).
    warnings: list[dict] = field(hash=False, default_factory=list)


def _toml(cfg: Config | dict) -> dict:
    return cfg.toml if isinstance(cfg, Config) else cfg


def _route_decision(
    engine: Any, cfg: Config, llm: Any, result: Any
) -> tuple[Any | None, dict | None]:
    """Classify the query (best-effort). The point path is the guaranteed floor (Design §7:
    "the point path always runs") — a router failure degrades to point-only rather than 500-ing
    the answer, so a synthesis-side fault never denies the user a cited point answer.

    Returns ``(decision, warning)``. The DEGRADE STAYS; what changed (OI-122 residual) is that
    it is no longer silent — the second element is the structured warning that lands on the
    trace, the SSE `final` frame and `km.audit_log`."""
    # Session 111 row 3: the KG arm's matches reach the router ONLY when the arm ran — a lever-off call is the
    # pre-lever call byte for byte (no `kg` keyword at all).
    kg = getattr(result, "kg", None)
    extra = {"kg": kg} if kg is not None else {}
    # K3 lane L7: the graph's arms and the selected passages (F-5) reach the router ONLY when the ask is not today's
    graph = getattr(result, "graph", None)
    if graph is not None:
        extra["graph"] = graph
        extra["selected_chunk_ids"] = tuple(s.chunk_id for s in result.selected)
    try:
        with engine.connect() as conn:
            return (
                route(
                    conn,
                    llm,
                    _toml(cfg),  # router.route reads a plain (merged) toml dict via cfg_value
                    query=result.query,
                    query_language=result.query_language,
                    **extra,
                ),
                None,
            )
    except Exception as exc:  # noqa: BLE001 — synthesis is additive; never break the point answer
        log.warning("router failed; degrading to point-only", exc_info=True)
        return None, degrade.degrade_warning(degrade.WARN_ROUTER_DEGRADED, exc)


def _chunk_drop(
    result: Any, blocks: Sequence[CiteBlock], tier3_ids: frozenset[UUID] = frozenset()
) -> tuple[list[UUID] | None, frozenset | None]:
    """Session 111 lane r4 (DARK): the document-aware trim order and floor set for ``blocks`` when document-first
    selection ran (``result.selection``); ``(None, None)`` otherwise = today's tail trim.

    ``tier3_ids`` (session 136 lane g3, R-110-12 tier 3, ON since R-136-99): the chunk ids of the tier-3 DIGEST blocks, which sit
    at the TAIL of ``blocks``. They are dropped FIRST (tail first) and are never in the floor. Under today's tail
    trim (no selection) the tail already goes first, so nothing changes there."""
    sel = getattr(result, "selection", None)
    if sel is None:
        return None, None
    ids = [b.chunk_id for b in blocks if b.chunk_id not in tier3_ids]
    digests = [b.chunk_id for b in reversed(blocks) if b.chunk_id in tier3_ids]
    return (
        digests + drop_order(sel.admission, ids),
        floor_set(MODE_DOCUMENT_FIRST, ids, sel.admission),
    )


def _coverage(
    result: Any,
    citations: Sequence[Any],
    fit: ContextFit | None,
    markdown: str,
    synth: Any,
    *,
    fact_table: bool,
    tier3: Tier3Result | None = None,
    answer_language: str | None = None,
) -> tuple[str, dict]:
    """Session 111 lane r4: the coverage ledger over the SHIPPED citations, and the answer with the line appended.
    ``fact_table`` (session 112 lane L-COV, D1 (a)): the claim-table tier is ON — the "fact table" clause renders.
    ``tier3`` (session 136 lane g3, ON since R-136-99): a SHIPPED digest block counts its document as summarised, never used."""
    pool_docs = result.pool_docs or {}
    doc_of = {c: d for c, (d, _t) in pool_docs.items()}
    titles = {d: t for _c, (d, t) in pool_docs.items()}
    digest_ids = tier3.chunk_ids if tier3 is not None else frozenset()
    shipped: list[UUID] = []
    digests: list[UUID] = []
    for b in citations:
        kind = getattr(b, "kind", "chunk")
        if kind == "chunk":
            cid = getattr(b, "chunk_id", None) or b.ref_id
            (digests if cid in digest_ids else shipped).append(cid)
            if getattr(b, "doc_id", None) is not None:
                doc_of.setdefault(cid, b.doc_id)
    row_docs = [
        d
        for r in (fit.rows if fit is not None and synth is not None else ())
        for d in r.member_doc_ids
    ]
    tau = result.tau if result.tau is not None else float("inf")
    # Session 138 lane L-B (B5): the documents tier 3's map pass read (checked-not-kept bucket) and the knowledge pages
    # the answer shipped (page-grounded wording). Both default to the pre-B5 ledger when absent.
    mapped = (
        [UUID(str(d)) for d in tier3.record.get("mapped_documents", ())]
        if tier3 is not None
        else []
    )
    pages_shipped = sum(1 for b in citations if getattr(b, "kind", "chunk") == "page")
    cov = coverage_ledger(
        pool=result.reranked,
        tau=tau,
        doc_of=doc_of,
        shipped_chunks=shipped,
        shipped_row_member_docs=row_docs,
        shipped_digest_chunks=digests if tier3 is not None else None,
        mapped_documents=mapped,
        pages_shipped=pages_shipped,
    )
    line = render_coverage_line(
        cov,
        titles=titles,
        # Session 138 lane L-B (B4): the line is written in the ANSWER's language (== the query's under auto).
        query_language=answer_language or result.query_language,
        fact_table=fact_table,
    )
    return append_coverage_line(markdown, line), cov.as_record()


def _synth_context(
    engine: Any, cfg: Config, llm: Any, decision: Any, result: Any, blocks: list[CiteBlock]
) -> Any:
    """Gather the synthesis context: the chunk-hit entity ids (FR-R5 coverage) come from the
    selected chunks' non-superseded claims, and the query embedding feeds scaffold selection."""
    qvec = llm.embed_texts([result.normalized_query])[0]
    chunk_ids = [b.chunk_id for b in blocks]
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT DISTINCT c.entity_id FROM km.claims c"
                f" WHERE c.chunk_id = ANY(:ids) AND c.superseded_by IS NULL AND {hide_predicate('c')}"
            ),
            {"ids": chunk_ids},
        ).all()
        chunk_entity_ids = tuple(r.entity_id for r in rows)
        ctx = select_synthesis(
            conn, cfg, decision=decision, query_embedding=qvec, chunk_entity_ids=chunk_entity_ids
        )
    return _request_rung_context(ctx)


def _request_rung_context(ctx: Any) -> Any:
    """K3 lane L7 (DESIGN-KG 1.10.4): under an EVALUATION'S rung with no page (A0, A1) the synthesis context carries no
    page; under ANY request no scaffold page and no claim-table row: neither is in a rung (A2's pages are the link's,
    the probe's and F-5's; the fact block is its own optional rung, A1f), and their gates are production levers a
    request does not inherit (EVAL.28). Production (no request) returns ``ctx`` itself."""
    req = current_request()
    if req is None:
        return ctx
    no_pages = not req.page_probe and req.pages_max == 0
    return dataclasses.replace(
        ctx,
        pages=() if no_pages else ctx.pages,
        scaffold_topic_pages=(),
        claim_rows=(),
        claim_table=None,
    )


# --------------------------------------------------------------------------- stage seams
# Session 141 lane TURN row 1 (DESIGN.md §6, plan Rev 2.2 §4 P2-N1): run_ask's stages as callable pieces, so the
# conversation pipeline (km.conversation.turn) runs the SAME point path, router, synthesis context, trace record,
# tier 3 and answer annotation as a single-shot ask. Each piece is a verbatim move of run_ask's own code, called by
# run_ask in the original order: single-shot behaviour is unchanged byte for byte (the existing run_ask tests run
# unchanged before and after). They look their collaborators up as module globals, so every existing monkeypatch of
# ``km.retrieval.ask.<name>`` still lands.


def point_retrieval(
    engine: Any,
    cfg: Config,
    llm: Any,
    query: str,
    *,
    progress_cb: Callable[[str], None] | None = None,
) -> tuple[Any, list[dict]]:
    """The point path over ``query`` plus the retrieval-side warnings that precede the router (phase/endpoint
    mismatch, rerank translation fall-open, the LLM-keyword fall-open, rerank truncation). Returns
    ``(PointPathResult, warnings)``. Emits ``retrieving`` first (B9: before the embed call inside run_point_path)."""
    toml = _toml(cfg)
    if progress_cb is not None:
        progress_cb(STAGE_RETRIEVING)  # B9: before the embed call inside run_point_path
    # DELIBERATELY UNGUARDED (OI-122). Unlike _route_decision and _synth_context (both of which
    # degrade to point-only on failure), the point path is Design §7's guaranteed floor — there is
    # nothing to degrade to. Skipping rerank would silently invalidate the tau cutoff (tau is applied
    # to rerank_score) and produce a plausible answer from a broken model plane — exactly the OI-29
    # silent-degradation class. A point-path failure MUST propagate; POST /ask turns it into an SSE
    # error frame with error_class (api/ask.py). Do NOT add a degrade here.
    result = run_point_path(engine, toml, llm, query)
    return result, retrieval_warnings(cfg, result)


def retrieval_warnings(cfg: Config, result: Any) -> list[dict]:
    """The warnings recorded BEFORE the router (they land on the trace's router.degraded)."""
    # OI-122 residual: the phase/endpoint mismatch check runs BEFORE the router so it is
    # recorded even when everything downstream succeeds — a "working" ask served off the
    # ingestion plane is precisely the failure mode nobody notices.
    warns: list[dict] = []
    phase_warn = degrade.phase_warning(cfg)
    if phase_warn is not None:
        warns.append(phase_warn)

    # OI-217 lever B: the translation-for-rerank call is fail-open (a translation fault must
    # never deny the user an answer), so the rerank silently ran with the ORIGINAL query. The
    # trace, the scores and the answer are byte-indistinguishable from the lever being off —
    # this warning is the only evidence, and it must be appended BEFORE build_trace so it lands
    # on router.degraded, in the durable ledger, and on the SSE final frame.
    if result.rerank_translate_failed:
        warns.append(degrade.rerank_translation_warning(result.rerank_translate_failed))
    # Session 113 lane L-KW: the LLM-keyword leg fell open — today's AND arm (or the untranslated leg) ran in the
    # keyword slot, which nothing else in the answer shows.
    from km.retrieval.keyword_llm import fail_detail as _kw_fail_detail

    kw_fail = _kw_fail_detail(getattr(result, "keyword_llm", None))
    if kw_fail:
        warns.append(degrade.keyword_llm_warning(kw_fail))
    # Session 111 lane rrt (R-110-11 B): over-window passages were scored on the part that fits.
    # The cut is on the trace (stages.rerank_model.truncated); this makes it a warning on
    # router.degraded + the SSE final frame and a throttled ledger row.
    truncated = (result.rerank_model or {}).get("truncated")
    if truncated:
        warns.append(degrade.rerank_truncation_warning(truncated))
    return warns


def point_blocks(engine: Any, result: Any) -> list[CiteBlock]:
    """The point path's selected chunks as composer blocks (cite ids 1..n in rerank order)."""
    blocks: list[CiteBlock] = []
    if result.selected:
        with engine.connect() as conn:
            blocks = build_blocks(conn, [s.chunk_id for s in result.selected])
    return blocks


def synthesis_context(
    engine: Any,
    cfg: Config,
    llm: Any,
    decision: Any,
    result: Any,
    blocks: list[CiteBlock],
    warns: list[dict],
) -> Any:
    """The synthesis context when the router asked for it and it yields something, else None (a failure degrades to
    point-only and appends its warning to ``warns``)."""
    # Enter synthesis whenever the router asked for it AND the selection yields something to
    # synthesize (pages / user tensions / scaffold). Finding 10: this runs even with ZERO selected
    # chunks — a matched page + its tensions must not be discarded into a false "corpus is empty".
    # Finding 6: the context acquisition (a fresh embed + select_synthesis DB reads) is best-effort
    # — a failure DEGRADES to the point-path answer rather than 500-ing (mirrors _route_decision),
    # so a synthesis-side fault never denies the user a cited point answer.
    synth = None
    if decision is not None and decision.mode == "point+synthesis":
        try:
            ctx = _synth_context(engine, cfg, llm, decision, result, blocks)
        except Exception as exc:  # noqa: BLE001 — synthesis is additive; never break the answer
            log.warning("synthesis context failed; degrading to point-only", exc_info=True)
            warns.append(degrade.degrade_warning(degrade.WARN_SYNTH_DEGRADED, exc))
            ctx = None
        # Session 111 lane r4 (DARK): claim-table rows are synthesis context too (empty unless the lever is on).
        if ctx is not None and (
            ctx.pages or ctx.tensions or ctx.scaffold_topic_pages or ctx.claim_rows
        ):
            synth = ctx
    return synth


def trace_record(
    cfg: Config,
    result: Any,
    *,
    user_id: str,
    decision: Any,
    synth: Any,
    warns: list[dict],
    explicit_target: str | None,
) -> TraceRecord:
    """The ``km.retrieval_traces`` record of one ask (written BEFORE composition, Global constraint 6)."""
    toml = _toml(cfg)
    # Global constraint 5 formula — exactly what set_retrieval_session used inside
    # run_point_path (PointPathResult does not carry it; recompute per T7-DA-1).
    ef_search = max(
        int(cfg_value(toml, "retrieval.hnsw_ef_search")),
        int(cfg_value(toml, "retrieval.dense_top_k_text")),
        int(cfg_value(toml, "retrieval.dense_top_k_visual")),
    )
    trace_pages = (*synth.pages, *synth.scaffold_topic_pages) if synth is not None else ()
    trace_tensions = synth.tensions if synth is not None else ()

    return build_trace(
        result,
        user_id=user_id,
        below_cutoff_top=int(cfg_value(toml, "retrieval.trace_below_cutoff_top")),
        # Session 111 lane rr: the tau the point path APPLIED (resolved once per engine-reported
        # root), never a second config read — the pre-rr double read (hybrid: effective config,
        # here: raw km.toml) could record a tau that was not applied.
        tau=result.tau,
        # Session 111 lane r4: under document-first selection the EFFECTIVE ceiling (probe.py reads it).
        keep_top=(
            result.selection.ceiling
            if result.selection is not None
            else int(cfg_value(toml, "retrieval.rerank_keep_top"))
        ),
        ef_search=ef_search,
        iterative_scan=str(cfg_value(toml, "retrieval.hnsw_iterative_scan", default="off")),
        fusion_params={
            "rrf_k": int(cfg_value(toml, "retrieval.rrf_k")),
            "weights": {
                "dense_text": float(cfg_value(toml, "retrieval.arm_weight_dense_text")),
                "dense_visual": float(cfg_value(toml, "retrieval.arm_weight_dense_visual")),
                "fts": float(cfg_value(toml, "retrieval.arm_weight_fts")),
                # session 111 row 3: the kg weight only when the arm ran (lever-off traces unchanged); K3 lane L7: when
                # it was FUSED (the link with no map places hands over entities, no arm)
                **({ARM_KG: kg_arm_weight(toml)} if ARM_KG in result.arms else {}),
            },
            "below_cutoff_top": int(cfg_value(toml, "retrieval.trace_below_cutoff_top")),
            # Session 111 lane r1: the pool mode, ONLY when not today's default, so a default
            # trace stays byte-identical; the probe reads pool membership from it. K3 lane L7: with the map arm's
            # quota as the pool applied it.
            **pool_trace_params(toml, **_map_override(result)),
        },
        decision=decision,
        pages=trace_pages,
        tensions=trace_tensions,
        # The trace's router.path reflects what ACTUALLY executed, not merely the router's
        # classification (T13-DA minor 3): a point+synthesis classification that downgrades to
        # synth=None (no chunks / empty selection / no pages/tensions/scaffold) composes via
        # composer-v1 and must record path='point'. The classification is preserved distinctly.
        synthesis_executed=synth is not None,
        degraded=warns,
        claim_table=(
            synth.claim_table.trace_record()
            if synth is not None and synth.claim_table is not None
            else None
        ),
        answer_language_target=explicit_target,
    )


def _map_override(result: Any) -> dict:
    graph = getattr(result, "graph", None)
    if graph is None or (graph.arms.map_quota <= 0 and graph.arms.source != SOURCE_REQUEST):
        return {}
    return {"quota_override": map_quota_override(graph.arms)}


def tier3_stage(
    engine: Any, cfg: Config, llm: Any, result: Any, blocks: list[CiteBlock]
) -> tuple[Tier3Result | None, list[CiteBlock], frozenset[UUID]]:
    """Tier 3 over the pool documents tier 1 did not represent. Returns ``(tier3, blocks + digests, digest ids)``."""

    # Session 136 lane g3 (R-110-12 tier 3, OI-517 / S117-Q023; ON since R-136-99 — `[retrieval.redesign] tier3_mode`,
    # km.toml-only, absent == "off", no record): map-reduce over the eligible pool documents tier 1 did not represent. The
    # digest blocks join the composer's blocks at the TAIL (dropped first by the budget fit); each cites its RAW chunk.
    # Fail-open: a failed map call or block read costs only tier 3. The remainder block read is a short transaction
    # of its own, closed before the map calls (no DB transaction is held across a model call).
    def _read_tier3_blocks(ids: Sequence[UUID]) -> list[CiteBlock]:
        with engine.connect() as conn:
            return build_blocks(conn, list(ids))

    tier3 = run_tier3(
        llm=llm,
        cfg=cfg,
        result=result,
        tier1_blocks=blocks,
        read_blocks=_read_tier3_blocks,
        resolve_prompt=lambda: resolved_prompt_for(cfg, ROLE_MAP),
    )
    tier3_ids = tier3.chunk_ids if tier3 is not None else frozenset()
    if tier3 is not None and tier3.blocks:
        blocks = [*blocks, *tier3.blocks]
    return tier3, blocks, tier3_ids


def delivered_citations(
    synth: Any,
    fit: ContextFit | None,
    blocks: list[CiteBlock],
    point_admitted: list[CiteBlock] | None,
) -> list[CiteBlock | CiteBlockV2]:
    """The DELIVERED citation list in the numbering baked into the persisted markdown."""
    # The [n] markers in the persisted markdown are numbered by composer-v2 (pages first) on the
    # synthesis path, so ship the fused CiteBlockV2 list there; the point path keeps the plain
    # chunk blocks (T13-DA major 1). After a trim the numbering spans the ADMITTED blocks only,
    # so the citations must be rebuilt from the fit — otherwise a dropped page shifts every
    # chunk's cite id and the client resolves [n] to the wrong source.
    citations: list[CiteBlock | CiteBlockV2]
    if synth is not None and fit is not None:
        citations = list(build_blocks_v2(fit.pages, fit.chunks, fit.rows))
    elif synth is not None:
        citations = list(build_blocks_v2([*synth.pages, *synth.scaffold_topic_pages], blocks))
    else:
        # Session 111 lane r1: after a point-path budget trim the answer can only cite what was sent.
        citations = list(point_admitted if point_admitted is not None else blocks)
    return citations


def annotate_answer(
    cfg: Config,
    result: Any,
    citations: Sequence[Any],
    markdown: str,
    post_check: dict,
    answer_language: str,
    *,
    synth: Any,
    fit: ContextFit | None,
    tier3: Tier3Result | None,
    tier3_ids: frozenset[UUID],
    explicit_target: str | None,
    target: str,
) -> tuple[str, str, dict]:
    """The records written over the post-checked answer: the claim-table answer record, the delivered-language
    reading, the tier-3 record and the machine-written coverage line. Returns ``(markdown, answer_language,
    post_check)`` (``post_check`` is updated in place and returned)."""
    toml = _toml(cfg)
    # Session 111 lane r4 (DARK): the claim-table tier's answer record — the rows the composer was SENT with their final
    # cite ids, what the budget dropped and what was withheld (ungrounded / unavailable / over the row cap).
    if synth is not None and synth.claim_table is not None:
        post_check["claim_table"] = {
            **synth.claim_table.trace_record(),
            "shipped": [
                {"cite_id": b.cite_id, "claim_id": b.claim_id, "advisory": b.advisory}
                for b in citations
                if isinstance(b, CiteBlockV2) and b.kind == "claim_row"
            ],
            "dropped_by_budget": fit.dropped_rows if fit is not None else 0,
        }
    # P14 (session 116, lane SW3): the stored answer language is READ off the composed text (before the
    # machine-written coverage line below, which is not the composer's language), never asserted. The
    # template paths already name their template's language exactly (and their post_check stays
    # exactly {"empty_selection": True}, a pinned shape).
    if isinstance(post_check, dict) and not post_check.get("empty_selection"):
        answer_language, post_check["answer_language"] = delivered_answer_language(
            markdown, result.query_language, target=explicit_target
        )
    # Session 111 lane r4 (DARK; RD D.5, R-110-12): the machine-written coverage line — computed by CODE from the SHIPPED
    # context and the rerank pool, appended AFTER every post-check (a blockquote, after a blank line), never written by
    # the model. The structured ledger (ids + counts) goes on post_check.coverage.
    # Session 136 lane g3 (R-110-12 tier 3, ON since R-136-99): the tier-3 record — what was mapped, kept, dropped and failed (ids,
    # counts and exception TYPE names only) and which digests the composer was SENT.
    if tier3 is not None and isinstance(post_check, dict) and not post_check.get("empty_selection"):
        shipped_digests = [
            str(cid)
            for b in citations
            if getattr(b, "kind", "chunk") == "chunk"
            and (cid := getattr(b, "chunk_id", None) or getattr(b, "ref_id", None)) in tier3_ids
        ]
        post_check["tier3"] = (
            {**tier3.record, "shipped_digests": shipped_digests}
            if tier3.record.get("triggered")
            else tier3.record
        )
    if coverage_line_enabled(toml):
        markdown, post_check["coverage"] = _coverage(
            result,
            citations,
            fit,
            markdown,
            synth,
            fact_table=claim_table_mode(toml) != CLAIM_TABLE_MODE_OFF,
            tier3=tier3,
            answer_language=target,
        )
    return markdown, answer_language, post_check


def run_ask(
    engine: Any,
    cfg: Config,
    llm: Any,
    *,
    query: str,
    user_id: str,
    stream_cb: Callable[[str], None] | None = None,
    trace_cb: Callable[[UUID], None] | None = None,
    progress_cb: Callable[[str], None] | None = None,
    reasoning_cb: Callable[[int], None] | None = None,
    answer_language_choice: str | None = None,
) -> AskOutcome:
    """Run the full M29 ask flow (point-only or point+synthesis); return the persisted outcome.

    ``user_id``: web callers pass ``users.user_id``; CLI/eval pass ``'cli'``/``'eval'``.
    ``stream_cb`` receives DRAFT tokens only (a replaced/flagged/appended final never streams).
    ``trace_cb`` fires once with the trace_id right after the trace commits.
    ``progress_cb`` fires with stage labels (``composing`` synthesis-only; ``revising`` before
    either path's regeneration). ``reasoning_cb`` receives the draft's reasoning-trace character
    count while the serve thinks (OI-404; lever-on only, count only).
    ``answer_language_choice`` (session 138 lane L-B, B4 / OI-780): ``None`` / ``"auto"`` = today's path byte for byte;
    a supported code (km.retrieval.answer_language) = the answer is written in it — ONE target feeds the composer
    instruction, the empty-selection template, the coverage line and the delivered-language reading. An unsupported
    code raises :class:`AnswerLanguageError` BEFORE any retrieval work.

    Session 141 lane TURN: the stages are the seam functions above (``point_retrieval`` … ``annotate_answer``),
    called in this function's original order; the conversation pipeline reuses them.
    """
    from km.retrieval.answer_language import AUTO, resolve_answer_language_target

    if answer_language_choice not in (None, AUTO):
        resolve_answer_language_target(answer_language_choice, "en")  # validate before any work
    result, warns = point_retrieval(engine, cfg, llm, query, progress_cb=progress_cb)
    target = resolve_answer_language_target(answer_language_choice, result.query_language)
    #: The explicit choice (None under auto): recorded on the trace router + post_check only then, so an auto ask's
    #: trace and answer rows keep their pre-B4 key sets byte for byte.
    explicit_target = target if answer_language_choice not in (None, AUTO) else None

    decision, router_warn = _route_decision(engine, cfg, llm, result)
    if router_warn is not None:
        warns.append(router_warn)

    blocks = point_blocks(engine, result)
    synth = synthesis_context(engine, cfg, llm, decision, result, blocks, warns)

    rec = trace_record(
        cfg,
        result,
        user_id=user_id,
        decision=decision,
        synth=synth,
        warns=warns,
        explicit_target=explicit_target,
    )
    # Own txn BEFORE composition (Global constraint 6).
    with engine.begin() as conn:
        trace_id = persist_trace(conn, rec)
        # Session 143 lane s143-d3rec (R-143-11, review Q6): the REPORT-ONLY d3 recorders known at this point ride
        # THIS transaction under their own savepoints. Every lever off: returns before touching `conn`.
        _decide_retrieval.record_trace_sites(conn, cfg, trace_id, rec)
    if trace_cb is not None:
        trace_cb(trace_id)
    # Durable, km-status-queryable marker (OI-122 residual). AFTER the trace so the marker
    # can name the trace; its own transaction, throttled per kind, never raises.
    degrade.record_warnings(warns, user_id=user_id, trace_id=trace_id, engine=engine)

    tier3, blocks, tier3_ids = tier3_stage(engine, cfg, llm, result, blocks)

    answer_language = result.query_language
    tensions_rendered: list[UUID] = []
    answer_timings: dict[str, Any] | None = None
    # NFR-7: the stamp carries the SERVING MODE, not just the prompt version — with
    # `[composer].reasoning` on it reads `...+reasoning` (W8-2 lane A4), so `answers`
    # distinguishes run 3's rows from run 2's on their own.
    composer_version = composer_version_stamp(COMPOSER_VERSION, cfg)
    #: W8-2 session 90 lane R: the prompt(s) the COMPOSER actually used, captured through its
    #: `on_prompt` seam (r1 fold 2). Re-resolving here instead would be a SECOND opinion — it
    #: agrees only because both reads are cached, and it disagrees the moment a first read races
    #: or the engine flaps mid-ask. The stamp and `composer_version` must both derive from the
    #: object the model was shown, so a corpus of answers spanning a model swap can be split by
    #: the prompt that produced each row.
    prompts_used: list[ResolvedPrompt] = []
    #: Warnings raised DURING composition. Deliberately a second list: `warns` is already
    #: baked into the trace row that committed above (Global constraint 6 puts the trace before
    #: composition), so appending to it would make the in-memory record disagree with the
    #: persisted one. These reach the outcome, the SSE `final` frame, the answer's post_check
    #: and their own ledger rows — everything except the trace, which is already sealed.
    post_warns: list[dict] = []
    # Session 136 lane g3 (Fable r1 MAJOR-1): a tier-3 fall-open is a warning on the outcome + a throttled ledger row
    # (`retrieval.tier3_map_failed`), never only a field inside the stored post_check.
    tier3_warn = degrade.tier3_failure_warning(tier3.record) if tier3 is not None else None
    if tier3_warn is not None:
        post_warns.append(tier3_warn)
    fit: ContextFit | None = None
    #: Session 111 lane r1: the point path's budget-admitted blocks (None when it did not compose).
    point_admitted: list[CiteBlock] | None = None

    if not blocks and synth is None:
        # Genuinely empty (Finding 10): no chunks AND no synthesis context (no pages / tensions /
        # scaffold). A matched page/tension with zero chunks is NOT empty — it composes below.
        # answers.answer_language names the language of the PERSISTED text. The empty-selection
        # template resolves mixed/und to the English text, so the row must not claim 'mixed'.
        lang = empty_answer_language(target)
        markdown = EMPTY_SELECTION_ANSWER[lang]
        answer_language = lang
        status = STATUS_CONFIRMED
        post_check: dict = {"empty_selection": True}
    elif synth is None:
        # FR-R5 "every answer": the point path must still surface OPEN user-visible
        # tensions touching the entities its cited chunks reference, even when the router
        # classified point-only (or synthesis downgraded). Gathered best-effort — a DB
        # fault degrades to the plain point answer, never 500s it.
        point_tensions = _point_path_tensions(engine, blocks)
        (
            markdown,
            status,
            post_check,
            answer_timings,
            tensions_rendered,
            point_admitted,
        ) = _compose_point(
            llm,
            cfg,
            result,
            blocks,
            stream_cb,
            point_tensions,
            on_prompt=prompts_used.append,
            progress_cb=progress_cb,
            reasoning_cb=reasoning_cb,
            tier3_ids=tier3_ids,
            answer_language=target,
        )
    else:
        if progress_cb is not None:
            progress_cb(STAGE_COMPOSING)
        try:
            (
                markdown,
                status,
                post_check,
                answer_timings,
                tensions_rendered,
                fit,
            ) = _compose_synthesis(
                llm,
                cfg,
                result,
                synth,
                blocks,
                stream_cb,
                on_prompt=prompts_used.append,
                progress_cb=progress_cb,
                reasoning_cb=reasoning_cb,
                tier3_ids=tier3_ids,
                answer_language=target,
            )
        except Exception as exc:
            # CONTAINMENT, not a blanket except (session-31). ONLY the context-overflow class
            # degrades, matched with the SAME `is_context_overflow_400` extraction bisects on
            # rather than an ad-hoc string test. Synthesis is the optional layer over Design
            # §7's guaranteed floor, so its overflow must cost the synthesis, not the answer —
            # but every other fault still propagates to the SSE error frame (see the
            # DELIBERATELY UNGUARDED note on the point path above; that philosophy is intact).
            if not is_context_overflow_400(exc):
                raise
            log.warning(
                "synthesis compose exceeded the model window; degrading to point-only",
                exc_info=True,
            )
            post_warns.append(degrade.degrade_warning(degrade.WARN_SYNTH_OVERFLOW, exc))
            synth = None
            fit = None
            if blocks:
                point_tensions = _point_path_tensions(engine, blocks)
                (
                    markdown,
                    status,
                    post_check,
                    answer_timings,
                    tensions_rendered,
                    point_admitted,
                ) = _compose_point(
                    llm,
                    cfg,
                    result,
                    blocks,
                    stream_cb,
                    point_tensions,
                    on_prompt=prompts_used.append,
                    progress_cb=progress_cb,
                    reasoning_cb=reasoning_cb,
                    tier3_ids=tier3_ids,
                    answer_language=target,
                )
            else:
                # Page-only synthesis: there is no point answer to fall back TO, so the M29
                # template answers. Still an answer, never a 500.
                lang = empty_answer_language(target)
                markdown = EMPTY_SELECTION_ANSWER[lang]
                answer_language = lang
                status = STATUS_CONFIRMED
                post_check = {"empty_selection": True}
            post_check["synthesis_context_overflow"] = True
        else:
            composer_version = composer_version_stamp(COMPOSER_V4_VERSION, cfg)
            if fit is not None and fit.trimmed:
                # The budget engaged: the answer is grounded in LESS than the router and the
                # point path selected, and nothing in the markdown says so (OI-29).
                post_warns.append(degrade.context_trim_warning(fit.as_detail()))
                post_check["context_trim"] = fit.as_detail()
    if synth is None and point_admitted is not None and "context_trim" in post_check:
        # Session 111 lane r1: a point-path budget trim is recorded like the synthesis one (OI-29 —
        # never a silent trim): the answer row's post_check + a ledger row. Since session 136 lane g3
        # (OI-517) the ledger CLASS is its own, `retrieval.point_context_trimmed`; `path: "point"` stays.
        post_warns.append(degrade.context_trim_warning(post_check["context_trim"], path="point"))

    # The delivered citation list (pages-first v2 on synthesis, the admitted point blocks otherwise) is built by
    # delivered_citations below, after the stamp.
    # The prompt coordinate rides on every answer a MODEL composed, and it is the object the
    # composer USED (r1 fold 2), not a re-resolution. Branches that composed nothing — the
    # empty-selection template, the mechanical tension-only answer — carry no prompt stamp and
    # stamp the PATH's base constant rather than a resolved id (r1 fold 9): naming v5 on a row
    # no model composed would be a false provenance claim, not a harmless default.
    used = prompts_used[-1] if prompts_used else None
    # `not empty_selection` (r2 R2) is load-bearing, not belt-and-braces: on the overflow branch
    # with NO chunks the synthesis attempt already reported its resolution before it raised, and
    # the answer that ships is the M29 TEMPLATE. Without this guard that deterministic string
    # would carry a prompt stamp, a resolved composer_version and — if the identity was unread —
    # an identity ledger row, i.e. the false-provenance claim fold 9 forbids.
    if used is not None and not post_check.get("empty_selection"):
        post_check["prompt"] = used.as_stamp()
        base = COMPOSER_V4_VERSION if used.role == ROLE_SYNTHESIS else COMPOSER_VERSION
        composer_version = composer_version_stamp(base, cfg, resolved=used)
        if used.source in (SOURCE_IDENTITY_UNREAD, SOURCE_IDENTITY_AMBIGUOUS):
            # r1 fold 3c: the model behind the alias could not be identified, so this answer was
            # composed with the role's DEFAULT prompt. The state persists until someone restarts
            # (the identity is read per process), and a field inside a stored post_check is not
            # discoverable in real time — so it becomes a throttled ledger row and a km status
            # line like any other silent degradation.
            post_warns.append(degrade.prompt_identity_warning(used.as_stamp()))
    else:
        composer_version = unresolved_version_stamp(
            COMPOSER_V4_VERSION if synth is not None else COMPOSER_VERSION, cfg
        )

    citations = delivered_citations(synth, fit, blocks, point_admitted)
    markdown, answer_language, post_check = annotate_answer(
        cfg,
        result,
        citations,
        markdown,
        post_check,
        answer_language,
        synth=synth,
        fit=fit,
        tier3=tier3,
        tier3_ids=tier3_ids,
        explicit_target=explicit_target,
        target=target,
    )
    # Durable rows for the composition-time degradations (the pre-composition ones were
    # recorded with the trace above). Same throttled, never-raising writer.
    degrade.record_warnings(post_warns, user_id=user_id, trace_id=trace_id, engine=engine)

    # Answer + trace link (+ NFR-4 timing) in ONE txn, only after post-checks (Global 6).
    with engine.begin() as conn:
        answer_id = persist_answer(
            conn,
            trace_id=trace_id,
            markdown=markdown,
            composer_version=composer_version,
            post_check=post_check,
            answer_language=answer_language,
            tensions_rendered=tensions_rendered,
            answer_timings=answer_timings,
            # Session 138 lane L-B (B1, review B-1): the delivered list itself, so a stored answer re-renders with
            # every [n] resolving to the source the user saw (post_check stays untouched).
            citations=[cite_payload(b) for b in citations],
            # Session 145 lane s145-oi779 (OI-779 item T): the trace's `selected` rows take their DELIVERED [n]
            # (None for a chunk or page the fit trimmed), in this same transaction.
            renumber_selected=True,
        )
        # Session 143 lane s143-d3rec (review Q6): the report-only citation pre-check recorder rides THIS
        # transaction. Every lever off: returns before touching `conn` (and before building any payload).
        if _decide_retrieval.answer_sites_on(cfg):
            _decide_retrieval.record_answer_sites(
                conn, cfg, trace_id, answer_id, markdown, [cite_payload(b) for b in citations]
            )
    _decide_retrieval.flush(engine)

    return AskOutcome(
        trace_id=trace_id,
        answer_id=answer_id,
        markdown=markdown,
        status=status,
        post_check=post_check,
        citations=citations,
        query_language=result.query_language,
        composer_version=composer_version,
        tensions_rendered=tensions_rendered,
        warnings=[*warns, *post_warns],
    )


#: OI-212 bounds on the per-attempt history persisted in ``post_check['attempt_details']``.
#: The row must stay small enough to sit next to every answer forever; truncation is always
#: DECLARED (``uncited_sentences_truncated`` + ``uncited_sentences_total``), never silent.
ATTEMPT_MAX_SENTENCES = 10
ATTEMPT_MAX_SENTENCE_CHARS = 400


#: W8-2 step 4 fix F1 (census H1): the code default of the km.toml-ONLY lever
#: ``[composer].page_only_regen``. TRUE ships the post-check; ``false`` in km.toml is the
#: rollback switch. km.toml-only (``ADMIN_EDITABLE_EXCLUDE``) because it is a BEHAVIOURAL lever
#: entering an unrepeatable measurement — an admin PUT must never be able to move the composer
#: between the two sides of a paired surge run (Fable MINOR-1).
PAGE_ONLY_REGEN_DEFAULT = True


def page_only_regen_enabled(cfg: Config) -> bool:
    """Whether the page-only post-check fires the attempt-1 regen, read off the RAW toml.

    The lever is km.toml-only, so it is read from ``cfg.toml`` and never from ``km.config``
    (the ``ON CONFLICT DO NOTHING`` seeding trap: a seeded row would be silently ignored while
    an admin saw a 200).

    A NON-BOOLEAN value RAISES (Fable MINOR-2). This is the rollback switch of a behavioural
    lever entering an unrepeatable paired measurement, so a ``page_only_regen = "false"`` that
    read as TRUE would move the composer between the two sides of the pair while the operator
    believed the fix was off — the worst failure shape available. Every km.toml-only lever in
    this repo fails loudly the same way (``[strata].t1_retire_on_silver`` fails the resolve
    stage, ``[languages].query_detect_extra`` fails ``km-api`` at start-up). ``km-api`` resolves
    it ONCE at boot (``app._composer_lever_boot_check``), so a bad value is a start-up failure
    rather than a 500 on every ``/ask``.
    """
    section = cfg.toml.get("composer", {})
    if "page_only_regen" not in section:
        return PAGE_ONLY_REGEN_DEFAULT
    value = section["page_only_regen"]
    if not isinstance(value, bool):
        raise ConfigError(
            f"[composer].page_only_regen is not a boolean: {value!r}. Write "
            "page_only_regen = true (the default) or false (the rollback switch) — a quoted "
            '"false", 0 or off is NOT the off position and must never read as one '
            "(config key composer.page_only_regen)."
        )
    return value


def _attempt_record(
    attempt: int,
    check: Any,
    coverage: Any | None,
    *,
    regenerated: bool,
    zero_assertion: bool = False,
    page_only: bool | None = None,
) -> dict[str, Any]:
    """One entry of ``answers.post_check['attempt_details']`` (OI-212).

    **Shape — stable keys, queryable as a RATE.** ``post_check -> 'attempt_details'`` is a
    jsonb array with one object per composer attempt::

        {"attempt": 1,                       # 1-based; the LAST entry is the delivered attempt
         "citation_ok": false,               # this attempt's CitationCheckResult.ok
         "unresolved_refs": [7],             # [n] ids cited but not supplied
         "uncited_sentences": ["…"],         # BOUNDED (see below)
         "uncited_sentences_total": 14,      # full count before bounding
         "uncited_sentences_truncated": true,# list cut and/or a sentence shortened
         "tension_ok": true,                 # coverage over the tensions SHOWN; null = not checked
         "missing_tension_ids": [],          # tension ids the model omitted, as strings
         "dialect_markers": ["[[claim:x]]"], # residual [[…]] outside callouts (OI-216a), ≤10
         "zero_assertion": false,            # OI-280: this attempt carried no content at all
         "page_only": false,                 # W8-2 F1: cited only <page> blocks with chunks offered
                                             #   (null on the point path — it shows no <page> block)
         "regenerated": true}                # this attempt failed a check and fired the regen

    "What fraction of first drafts fail, and why" is therefore one jsonb path, e.g.::

        SELECT avg((d ->> 'citation_ok')::bool::int)
          FROM km.answers a,
               LATERAL jsonb_array_elements(a.post_check -> 'attempt_details') d
         WHERE (d ->> 'attempt')::int = 1;

    ``coverage`` is ``None`` on the point path (composer-v1 is never shown tensions, so there is
    no per-attempt coverage verdict to report — the mechanical append happens afterwards).
    Bounded by :data:`ATTEMPT_MAX_SENTENCES` / :data:`ATTEMPT_MAX_SENTENCE_CHARS`.
    """
    sentences = list(check.uncited_sentences)
    kept = [
        s[:ATTEMPT_MAX_SENTENCE_CHARS] + "…" if len(s) > ATTEMPT_MAX_SENTENCE_CHARS else s
        for s in sentences[:ATTEMPT_MAX_SENTENCES]
    ]
    truncated = len(sentences) > ATTEMPT_MAX_SENTENCES or any(
        len(s) > ATTEMPT_MAX_SENTENCE_CHARS for s in sentences[:ATTEMPT_MAX_SENTENCES]
    )
    return {
        "attempt": attempt,
        "citation_ok": bool(check.ok),
        "unresolved_refs": list(check.unresolved_refs),
        "uncited_sentences": kept,
        "uncited_sentences_total": len(sentences),
        "uncited_sentences_truncated": truncated,
        "tension_ok": None if coverage is None else bool(coverage.ok),
        "missing_tension_ids": (
            [] if coverage is None else [str(t) for t in coverage.missing_tension_ids]
        ),
        "dialect_markers": list(check.dialect_markers)[:10],
        # OI-280 S66 fold: without this key a zero-assertion attempt records
        # `citation_ok: true, regenerated: true` with nothing saying WHY it regenerated —
        # re-violating the OI-212 rationale for this class.
        "zero_assertion": bool(zero_assertion),
        # W8-2 step 4 fix F1 (census H1). `None` on the point path, which is shown no <page>
        # block at all — a reading of "did it cite a page instead of a chunk" is not merely
        # false there, it is unasked; `false` would read as "the check ran and passed".
        "page_only": None if page_only is None else bool(page_only),
        "regenerated": regenerated,
    }


def _timed_stream(
    stream_cb: Callable[[str], None] | None, first_token: dict[str, float]
) -> Callable[[str], None] | None:
    """Wrap ``stream_cb`` to stamp the first-delta time (NFR-4 time-to-first-token).

    Returns ``None`` when the caller passed no ``stream_cb`` — a non-streaming compose must
    stay non-streaming (Wave-3b: ``stream_cb=None`` routes the draft through blocking generate).
    """
    if stream_cb is None:
        return None

    def inner(delta: str) -> None:
        first_token.setdefault("t", time.perf_counter())
        stream_cb(delta)

    return inner


def _timings(started: float, first_token: dict[str, float]) -> dict[str, Any]:
    now = time.perf_counter()
    ft = first_token.get("t")
    return {
        "first_token_ms": None if ft is None else round((ft - started) * 1000.0, 3),
        "completion_ms": round((now - started) * 1000.0, 3),
    }


def _point_path_tensions(engine: Any, blocks: list[CiteBlock]) -> tuple:
    """OPEN user-visible tensions touching the entities the point-path answer references.

    "Referenced" = the entities backing the selected chunks' non-superseded claims (the
    project's D-IMPL-58 coverage definition), so FR-R5 coverage holds on the point path
    exactly as it does on the synthesis path. Best-effort: any DB fault degrades to no
    tensions (the point answer is never denied by a synthesis-side read)."""
    if not blocks:
        return ()
    chunk_ids = [b.chunk_id for b in blocks]
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT DISTINCT c.entity_id FROM km.claims c"
                    f" WHERE c.chunk_id = ANY(:ids) AND c.superseded_by IS NULL AND {hide_predicate('c')}"
                ),
                {"ids": chunk_ids},
            ).all()
            entity_ids = tuple(r.entity_id for r in rows)
            return _user_visible_tensions(conn, entity_ids)
    except Exception:  # noqa: BLE001 — FR-R5 coverage is additive; never break the answer
        log.warning("point-path tension gather failed; FR-R5 callouts skipped", exc_info=True)
        return ()


def _compose_point(
    llm: Any,
    cfg: Config,
    result: Any,
    blocks: list[CiteBlock],
    stream_cb: Callable[[str], None] | None,
    user_tensions: tuple = (),
    *,
    on_prompt: Callable[[ResolvedPrompt], None] | None = None,
    progress_cb: Callable[[str], None] | None = None,
    reasoning_cb: Callable[[int], None] | None = None,
    tier3_ids: frozenset[UUID] = frozenset(),
    answer_language: str | None = None,
) -> tuple[str, str, dict, dict[str, Any], list[UUID], list[CiteBlock]]:
    """Wave-3b composer-v1 path + FR-R5 tension callouts (NFR-4 timing added).

    Returns ``(markdown, status, post_check, timings, tensions_rendered, admitted)``; ``admitted`` is
    the SHIPPED attempt's budget-admitted blocks (== ``blocks`` unless the point budget trimmed).

    composer-v1 is not given the tensions (it has no tension-rendering contract), so any
    open user-visible tension is ALWAYS mechanically appended via ``append_tension_callouts``
    — the structural FR-R5 backstop (addendum #1), identical to the synthesis fallback.

    OI-542: the appended callouts honor ``[composer].max_tensions`` (code default
    ``composer._MAX_TENSIONS``) exactly like the synthesis path's render cap — a per-ANSWER
    bound. The reader ranks tensions by impact DESC (``synth_select._user_visible_tensions``),
    so the cap keeps the highest-impact ones; ``tensions_rendered`` (the persisted per-answer
    callout record) reports the CAPPED set, so an I4 exposure/callout-density reading on the
    answers sees the bound in effect. A non-positive cap renders no callout.
    """
    composer_cfg = cfg.toml.get("composer", {})
    max_tensions = int(composer_cfg.get("max_tensions", _MAX_TENSIONS))
    user_tensions = tuple(user_tensions[:max_tensions]) if max_tensions > 0 else ()
    first_token: dict[str, float] = {}
    started = time.perf_counter()
    # Session 111 lane r1 (point-path budget containment): each attempt is fitted to the window
    # INSIDE compose_answer and reports what it SENT; that attempt's citation check runs against
    # exactly those blocks, and the SHIPPED attempt's admitted blocks are what the caller cites.
    fits: list[ContextFit] = []
    # Session 111 lane r4 (DARK): the document-aware trim order — passed ONLY when document-first selection ran, so a
    # lever-off call is the pre-lever call byte for byte.
    point_order, _floor = _chunk_drop(result, blocks, tier3_ids)
    point_drop: dict[str, Any] = {"drop_order": point_order} if point_order is not None else {}
    draft = compose_answer(
        llm,
        cfg,
        query=result.normalized_query,
        query_language=answer_language or result.query_language,
        blocks=blocks,
        on_fit=fits.append,
        **point_drop,
        stream_cb=_timed_stream(stream_cb, first_token),
        # r1 fold 2: the caller stamps the answer from the prompt the composer ACTUALLY sent.
        # BOTH attempts report (r2 R1): the regen CAN resolve differently now that an empty
        # identity read is not cached (r1 fold 3a) — draft `identity-unread`/default, regen
        # `by_model`/v5 is exactly the engine-finishing-its-load window fold 3a exists for — and
        # on `attempts == 2` the SHIPPED markdown is the regen's, so `prompts_used[-1]` must be
        # the regen's resolution or the row names a prompt that did not compose it.
        on_prompt=on_prompt,
        reasoning_cb=reasoning_cb,
    )
    if progress_cb is not None:
        progress_cb(STAGE_CHECKING)  # B9: the draft is in; the post-checks start
    admitted = list(fits[-1].chunks) if fits else list(blocks)
    check = citation_check(draft, admitted)
    # OI-280: a draft that asserts nothing passes `citation_check` vacuously — judge it here,
    # on the SAME markdown, and let it drive the same regen/flag machinery.
    zero_assertion = is_zero_assertion_answer(draft)
    attempts = 1
    # OI-212: the regen OVERWRITES `check`, so snapshot each attempt as it happens — a
    # self-corrected `replaced` answer otherwise leaves no record of what it corrected.
    attempt_details: list[dict[str, Any]] = [
        _attempt_record(
            1,
            check,
            None,
            regenerated=not check.ok or zero_assertion,
            zero_assertion=zero_assertion,
        )
    ]
    if check.ok and not zero_assertion:
        markdown, status = draft, STATUS_CONFIRMED
    else:
        # Regenerate ONCE, never streaming (M29) — the client swaps on `final`.
        # OI-280 S66 fold: WITH the OI-28 D3 correction turn. A feedback-free regen re-sends
        # byte-identical arguments at greedy temp-0 and is a deterministic no-op, so the point
        # path was spending one guaranteed-wasted model call before flagging; composer-v1 now
        # takes `feedback` exactly as composer-v2 does.
        if progress_cb is not None:
            progress_cb(STAGE_REVISING)  # OI-404: the non-streamed regen is otherwise silent
        # The regen's correction turn is charged against its budget, so it may admit FEWER
        # blocks than the draft; its feedback can then name a cite the regen no longer sends —
        # accepted: the regen's own check (below) flags any use of it.
        retry = compose_answer(
            llm,
            cfg,
            query=result.normalized_query,
            query_language=answer_language or result.query_language,
            blocks=blocks,
            on_fit=fits.append,
            **point_drop,
            feedback=_compose_feedback(check, None, zero_assertion=zero_assertion),
            stream_cb=None,
            # r2 R1: the regen is the attempt that SHIPS when it happens, so its resolution is
            # the one the answer row must name.
            on_prompt=on_prompt,
        )
        admitted = list(fits[-1].chunks) if fits else list(blocks)
        check = citation_check(retry, admitted)
        zero_assertion = is_zero_assertion_answer(retry)
        attempts = 2
        attempt_details.append(
            _attempt_record(2, check, None, regenerated=False, zero_assertion=zero_assertion)
        )
        if check.ok and not zero_assertion:
            markdown, status = retry, STATUS_REPLACED
        elif check.ok:
            # Nothing to strip (the citations that ARE there resolve) — flag the collapse.
            markdown, status = flag_zero_assertion(retry), STATUS_FLAGGED
        else:
            markdown, status = strip_and_flag(retry, check), STATUS_FLAGGED
    # Farsi DESIGN §2.7 (session 141b merge): the backend ASCII-digit guarantee on EVERY branch, the clean
    # confirmed/replaced ones included — citation_check scanned the folded text, so `[۱]` passed as `[1]`;
    # ship it as `[1]`. Length-preserving and idempotent; an ASCII answer is returned unchanged.
    markdown = fold_citation_digits(markdown)
    # OI-926 / R-142-114: a Persian answer ships Persian ک / ی in its own prose (quotes and passage words kept),
    # after the citation check and BEFORE the system-written tension callouts and coverage line.
    fa_target = answer_language or result.query_language
    fa_passages, fa_titles = fa_fold_inputs(admitted)
    markdown, fa_folded = fold_persian_letters(
        markdown, passages=fa_passages, titles=fa_titles, answer_language=fa_target
    )

    # FR-R5: append any missing tension callout (self-cited via [[claim:...]] markers, so
    # this never reintroduces a citation failure). Terminal-status precedence mirrors the
    # synthesis path: flagged > appended > replaced > confirmed.
    tensions_rendered: list[UUID] = []
    tension_appended = False
    if user_tensions:
        tc = tension_coverage_check(markdown, list(user_tensions))
        missing_ids = set(tc.missing_tension_ids)
        if missing_ids:
            missing = [t for t in user_tensions if t.tension_id in missing_ids]
            markdown = append_tension_callouts(markdown, missing)
            tension_appended = True
        tensions_rendered = [t.tension_id for t in user_tensions]
    if tension_appended and status != STATUS_FLAGGED:
        status = STATUS_APPENDED
    post_check = {
        "empty_selection": False,
        # OI-280: the COMBINED verdict — a vacuously-ok citation check over a zero-assertion
        # answer is not an ok answer. `zero_assertion` says which of the two failed.
        "ok": check.ok and not zero_assertion,
        "zero_assertion": zero_assertion,
        "unresolved_refs": list(check.unresolved_refs),
        "uncited_sentences": list(check.uncited_sentences),
        "dialect_markers": list(check.dialect_markers),
        "tension_ok": not tension_appended,
        "attempts": attempts,
        "attempt_details": attempt_details,
    }
    if fa_target == "fa":
        post_check["fa_letter_fold"] = {
            "folded": fa_folded
        }  # OI-926: the composer's slip rate stays visible
    # Aligned with the synthesis path (Fable r1 NIT 3): recorded when an attempt DROPPED blocks. A
    # floor_exceeded fit with nothing dropped (one block over budget) grounds the answer in all it
    # selected; its risk is a 400, which the point path leaves unguarded (surfaced as an error).
    if any(f.trimmed for f in fits):
        # The budget engaged on the point path: the answer is grounded in LESS than the point path
        # selected. Recorded like the synthesis trim (OI-29) — the SHIPPED attempt's fit is last.
        post_check["context_trim"] = fits[-1].as_detail()
        post_check["context_trim_attempts"] = [f.as_detail() for f in fits]
    return markdown, status, post_check, _timings(started, first_token), tensions_rendered, admitted


def _compose_feedback(
    check: Any,
    coverage: Any | None,
    *,
    zero_assertion: bool = False,
    page_only: bool = False,
) -> str:
    """Build the OI-28 D3 correction message naming what the first draft got wrong.

    Lists the offending (uncited / unresolved-cite) sentences and restates the exact
    ``[n]`` rule, plus a reminder to render every omitted tension callout. Passed as an
    extra user turn so the temp-0 regen differs from the first draft and can self-correct.

    ``coverage`` is ``None`` on the point path (composer-v1 is never shown tensions, so there is
    no callout clause to add) — the OI-280 S66 fold made composer-v1 take a correction turn too.
    ``page_only`` adds the W8-2 F1 clause; it is passed only where the lever let the reading fire
    the regen, so a clause never appears without the attempt it explains."""
    parts: list[str] = []
    if zero_assertion:
        # OI-280: the collapse ("[1]" alone) leaves the citation check with nothing to say, so
        # without this clause the regen would be a byte-identical, deterministic no-op at temp 0.
        parts.append(
            "The previous draft contained no answer at all — only citation markers. Write the "
            "answer as full sentences in the question's language, each fact sentence ending "
            "with its [n] citation."
        )
    if page_only:
        # W8-2 step 4 fix F1 (census H1): the draft answered from the PROJECTION while the raw
        # evidence sat unread in the same context. Naming the rule is the correction; the
        # enforcing mechanism is the deterministic `page_only_answer` reading that fired it.
        parts.append(
            "The previous draft cited only <page> blocks. Every fact that a supplied <chunk> "
            "block supports MUST cite that chunk's [n] (a page [n] may be added beside it, never "
            "instead of it). Re-read the <chunks> and cite them."
        )
    if not check.ok:
        if check.uncited_sentences:
            listed = "; ".join(f'"{s}"' for s in check.uncited_sentences[:10])
            parts.append(
                "The previous draft had fact sentences with no valid citation: "
                f"{listed}. Every fact sentence MUST end with a numeric citation [n] that "
                "references a supplied <page> or <chunk> block. NEVER write a fact citation "
                "as [[...]] or [[c:...]] — those double-bracket markers are ONLY for tension "
                "pole lines."
            )
        if check.unresolved_refs:
            parts.append(
                f"These cite ids were used but not supplied: {list(check.unresolved_refs)}. "
                "Cite ONLY the ids present in the <pages>/<chunks> blocks."
            )
        if check.dialect_markers:
            parts.append(
                "The previous draft contained forbidden double-bracket markers: "
                f"{', '.join(check.dialect_markers[:10])}. Remove them. Fact citations are "
                "written ONLY as [n]; [[claim:<id>]] appears ONLY on tension-callout pole "
                "lines."
            )
    # `coverage` is None on the point path (composer-v1 is never shown tensions).
    if coverage is not None and not coverage.ok:
        parts.append(
            "You omitted one or more required conflict callouts. Render EVERY supplied "
            "<tension> as the exact '> ⚖ **Conflicting sources:**' callout, ending each "
            "pole line with its [[claim:<id>]] marker."
        )
    return " ".join(parts)


def _last_fit(
    fits: list[ContextFit],
    pages: list[Any],
    chunks: list[CiteBlock],
    tensions: list[Any],
    rows: Sequence[Any] = (),
) -> ContextFit:
    """The fit the LAST compose used, or an untrimmed stand-in when none was reported.

    ``compose_answer_v2`` always fires ``on_fit``; a STUBBED composer (the synthesis integration
    tests patch it) does not. Rather than index into an empty list, fall back to "nothing was
    dropped" — which is precisely what a stub did — so the citation check still resolves [n]
    against the blocks that were actually supplied.
    """
    if fits:
        return fits[-1]
    return ContextFit(
        pages=tuple(pages),
        chunks=tuple(chunks),
        tensions=tuple(tensions),
        dropped_pages=0,
        dropped_chunks=0,
        dropped_tensions=0,
        est_tokens=0,
        budget_tokens=0,
        floor_exceeded=False,
        rows=tuple(rows),
    )


def _compose_synthesis(
    llm: Any,
    cfg: Config,
    result: Any,
    synth: Any,
    blocks: list[CiteBlock],
    stream_cb: Callable[[str], None] | None,
    *,
    on_prompt: Callable[[ResolvedPrompt], None] | None = None,
    progress_cb: Callable[[str], None] | None = None,
    reasoning_cb: Callable[[int], None] | None = None,
    tier3_ids: frozenset[UUID] = frozenset(),
    answer_language: str | None = None,
) -> tuple[str, str, dict, dict[str, Any], list[UUID], ContextFit | None]:
    """composer-v2 path with SERVER-SIDE citation + tension-coverage post-checks (Task 13).

    A single regeneration attempt bridges both post-checks (M29 "regenerate once"); the
    mechanical fallbacks then guarantee the structural contract — ``strip_and_flag`` removes
    an unresolvable ``[n]``; ``append_tension_callouts`` appends any callout the model omitted
    (addendum #1: coverage is structural, no model waiver).

    Returns the :class:`ContextFit` composer-v2 actually used (``None`` on the tension-only
    branch, which composes nothing). The caller needs it for two distinct reasons: to LABEL a
    trim (OI-29) and — load-bearing — because the citation post-check and the outcome's citation
    list must both be built over the ADMITTED blocks, not the requested ones.
    """
    pages = [*synth.pages, *synth.scaffold_topic_pages]
    user_tensions = list(synth.tensions)
    first_token: dict[str, float] = {}
    started = time.perf_counter()
    # Session 111 lane r4 (DARK): the claim-table rows and the document-aware trim — passed ONLY when a lever produced
    # them, so a lever-off call is the pre-lever call byte for byte.
    rows = list(getattr(synth, "claim_rows", ()) or ())
    chunk_order, chunk_floor = _chunk_drop(result, blocks, tier3_ids)
    v2_extra: dict[str, Any] = {}
    if rows:
        v2_extra["rows"] = rows
    if chunk_order is not None:
        v2_extra["chunk_drop_order"] = chunk_order
        v2_extra["chunk_floor"] = chunk_floor

    # Finding 10 edge: point+synthesis with ZERO chunks AND no page/scaffold block, but open user
    # tensions (e.g. an entity-ANN match whose entity has a tension but no published page). There is
    # no page or chunk to ground prose on (composer-v2 requires one), so surface the tension callouts
    # alone — mechanical + self-cited via [[claim:...]] — rather than dropping them or 500-ing.
    if not pages and not blocks and not rows:
        markdown = append_tension_callouts("", user_tensions)
        tensions_rendered = [t.tension_id for t in user_tensions]
        post_check = {
            "empty_selection": False,
            "synthesis": True,
            "citation_ok": True,
            # OI-280: this branch calls no model — the answer is the mechanically rendered,
            # self-cited tension callouts — so there is no generation to judge.
            "zero_assertion": False,
            # W8-2 F1: no model composed anything and no chunk was offered, so the page-only
            # reading is False by construction — the key stays present on every synthesis answer.
            "page_only": False,
            "unresolved_refs": [],
            "uncited_sentences": [],
            "dialect_markers": [],
            "tension_ok": True,
            "missing_tension_ids": [],
            "attempts": 0,
            "attempt_details": [],  # OI-212: nothing was composed, so there is no attempt
        }
        return (
            markdown,
            STATUS_APPENDED,
            post_check,
            _timings(started, first_token),
            tensions_rendered,
            None,
        )

    # The token budget lives INSIDE compose_answer_v2 (an unbudgeted caller was the defect), so
    # the admitted set comes back through `on_fit` — and `v2_blocks` is built from THAT, never
    # from the requested pages/chunks: the citation check must resolve [n] against exactly the
    # blocks the model was shown, or a trim turns valid citations into unresolved ones.
    fits: list[ContextFit] = []
    markdown, _cite_index = compose_answer_v2(
        llm,
        cfg,
        query=result.normalized_query,
        query_language=answer_language or result.query_language,
        pages=pages,
        chunks=blocks,
        tensions=user_tensions,
        stream_cb=_timed_stream(stream_cb, first_token),
        on_fit=fits.append,
        # r1 fold 2: the same seam as on_fit, for the same reason — the resolution must reach
        # the answer row from the call that used it, not from a second resolve.
        on_prompt=on_prompt,
        reasoning_cb=reasoning_cb,
        **v2_extra,
    )
    if progress_cb is not None:
        progress_cb(STAGE_CHECKING)  # B9: the draft is in; the post-checks start
    fit = _last_fit(fits, pages, blocks, user_tensions, rows)
    v2_blocks = build_blocks_v2(fit.pages, fit.chunks, fit.rows)
    cc = citation_check(markdown, v2_blocks)
    zero_assertion = is_zero_assertion_answer(markdown)  # OI-280
    # W8-2 step 4 fix F1 (census H1). The READING is unconditional (it is recorded on every
    # attempt and on the answer, lever or no lever); only whether it fires the regen is levered.
    page_only_regen = page_only_regen_enabled(cfg)
    page_only = page_only_answer(markdown, v2_blocks).page_only
    # Two coverage checks with DIFFERENT jobs (session-31 review finding 1): the REGEN
    # decision judges the model only on tensions it was actually SHOWN (fit.tensions —
    # the max_tensions cap can withhold some), else >cap tensions makes the regen fire
    # unconditionally and it can never succeed (the "missing" ones were never supplied;
    # a full second LLM call per ask, attempts:2 recorded as a model failure). The FULL
    # list still drives the mechanical append + post_check below — coverage stays
    # structural; capped-out tensions are rendered by append_tension_callouts.
    tc_seen = tension_coverage_check(markdown, fit.tensions)
    tc = tension_coverage_check(markdown, user_tensions)
    attempts = 1
    # OI-212: snapshot BEFORE the regen overwrites cc/tc. The per-attempt tension verdict is
    # `tc_seen` (the tensions the model was actually shown) because that is the one that drives
    # the regen decision — the same predicate on both attempts keeps the array comparable.
    fires_page_only_regen = page_only and page_only_regen
    ok_to_ship = cc.ok and tc_seen.ok and not zero_assertion and not fires_page_only_regen
    attempt_details: list[dict[str, Any]] = [
        _attempt_record(
            1,
            cc,
            tc_seen,
            regenerated=not ok_to_ship,
            zero_assertion=zero_assertion,
            page_only=page_only,
        )
    ]
    if not ok_to_ship:
        # OI-28 D3: a feedback-FREE regen with byte-identical args is a deterministic
        # no-op at greedy temp-0 (verified: all flagged answers showed attempts:2 and
        # still failed). Pass a targeted correction so the regen can actually fix the
        # offending citations/callouts; strip_and_flag + append remain the fail-safes.
        feedback = _compose_feedback(
            cc, tc_seen, zero_assertion=zero_assertion, page_only=fires_page_only_regen
        )
        if progress_cb is not None:
            progress_cb(STAGE_REVISING)  # OI-404: the non-streamed regen is otherwise silent
        markdown, _cite_index = compose_answer_v2(
            llm,
            cfg,
            query=result.normalized_query,
            query_language=answer_language or result.query_language,
            pages=pages,
            chunks=blocks,
            tensions=user_tensions,
            feedback=feedback,
            stream_cb=None,
            on_fit=fits.append,
            # r2 R1: same reason as the point path — the regen's markdown is what ships, so its
            # prompt resolution is what the stamp must carry.
            on_prompt=on_prompt,
            **v2_extra,
        )
        # The correction turn is charged against the same window, so the regeneration can admit
        # a SMALLER set than the draft did — re-derive the blocks rather than reusing stale ones.
        fit = _last_fit(fits, pages, blocks, user_tensions, rows)
        v2_blocks = build_blocks_v2(fit.pages, fit.chunks, fit.rows)
        cc = citation_check(markdown, v2_blocks)
        zero_assertion = is_zero_assertion_answer(markdown)
        page_only = page_only_answer(markdown, v2_blocks).page_only
        tc = tension_coverage_check(markdown, user_tensions)
        attempts = 2
        # Pure re-evaluation of the SHOWN set for the attempt-2 record only — it feeds no
        # decision (the regen already fired) and cannot change the answer.
        attempt_details.append(
            _attempt_record(
                2,
                cc,
                tension_coverage_check(markdown, fit.tensions),
                regenerated=False,
                zero_assertion=zero_assertion,
                page_only=page_only,
            )
        )

    if not cc.ok:
        markdown = strip_and_flag(markdown, cc)
    elif zero_assertion:
        markdown = flag_zero_assertion(markdown)
    # Farsi DESIGN §2.7 (session 141b merge): the same ASCII-digit guarantee as the point path, on the clean
    # (cc.ok) branch too.
    markdown = fold_citation_digits(markdown)
    # OI-926 / R-142-114: the same Persian-letter post-check as the point path, before the tension callouts.
    fa_target = answer_language or result.query_language
    fa_passages, fa_titles = fa_fold_inputs(v2_blocks)
    markdown, fa_folded = fold_persian_letters(
        markdown, passages=fa_passages, titles=fa_titles, answer_language=fa_target
    )
    missing_ids = set(tc.missing_tension_ids)
    if missing_ids:
        missing = [t for t in user_tensions if t.tension_id in missing_ids]
        markdown = append_tension_callouts(markdown, missing)

    # Terminal-status precedence flagged > appended > replaced > confirmed (T13-DA minor 4):
    # an unresolved [n] that survives regeneration flags the answer and wins over a mechanical
    # tension append. `flagged` is a legitimate synthesis terminal status (provenance invariant),
    # so the M29 terminal set is {confirmed, replaced, appended, flagged}.
    if not cc.ok or zero_assertion:
        status = STATUS_FLAGGED
    elif missing_ids:
        status = STATUS_APPENDED
    elif attempts == 2:
        status = STATUS_REPLACED
    else:
        status = STATUS_CONFIRMED

    # Every supplied user-visible tension is covered in the final markdown (model-rendered or
    # mechanically appended) — that is the surfaced set recorded on answers.tensions_rendered.
    tensions_rendered = [t.tension_id for t in user_tensions]
    post_check = {
        "empty_selection": False,
        "synthesis": True,
        "citation_ok": cc.ok,
        "zero_assertion": zero_assertion,  # OI-280
        # W8-2 step 4 fix F1: the FINAL answer's page-only reading. After attempt 2 the answer
        # ships whatever it cites — a page citation is legitimate provenance — so this key is a
        # recorded reading, never a status: `true` beside `confirmed`/`replaced` is expected.
        "page_only": page_only,
        "unresolved_refs": list(cc.unresolved_refs),
        "uncited_sentences": list(cc.uncited_sentences),
        "dialect_markers": list(cc.dialect_markers),
        "tension_ok": not missing_ids,
        "missing_tension_ids": [str(t) for t in tc.missing_tension_ids],
        "attempts": attempts,
        "attempt_details": attempt_details,
    }
    if fa_target == "fa":
        post_check["fa_letter_fold"] = {
            "folded": fa_folded
        }  # OI-926: the composer's slip rate stays visible
    return markdown, status, post_check, _timings(started, first_token), tensions_rendered, fit
