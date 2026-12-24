"""OI-122 residual — the retrieval-plane silent-degradation producers.

MOVED from ``km/retrieval/degrade.py`` by the OI-29 design (§4). The producers below are
retrieval-specific and stay retrieval-specific; what was generic — the durable write, the
throttle, the reader — moved to :mod:`km.common.degradations.record` and is now shared by every
plane. The markers no longer go to ``km.audit_log``: they are SINGLE-HOMED in ``km.degradations``
(the audit write was removed, not duplicated, and ``0025``'s now-consumerless
``audit_log_retrieval_guard_ts_idx`` was dropped in the same migration).

WHY THIS EXISTS (read this before widening it). OI-122's code fix routed every retrieval-side
generation call through the phase-resolved ``generate_model()`` seam, but it left the
*observability* half open, and that half is what bites at bring-up:

* ``run_ask`` degrades to point-only when the router raises (``_route_decision``) or when the
  synthesis context read raises (``_synth_context``). Both are DELIBERATE — the point path is
  Design §7's guaranteed floor and a synthesis-side fault must never deny the user a cited point
  answer — but the only evidence either happened was a ``log.warning``. The persisted trace
  recorded ``router.path='point'`` / ``synthesis_executed=false``, which is
  **byte-indistinguishable from a genuine point classification**. Any answer-quality measurement
  then scores a synthesis path that never executed.
* The state that makes the above likely is a *phase/endpoint mismatch*: someone brings
  ``km-rerank`` up (so ``/ask`` stops hard-failing at the point path) while ``[system].phase`` is
  still ``ingestion``. Generation then resolves to ``km-extract-1`` and query embeddings to
  ``km-embed-text-ingestion`` — the ask "works", quietly, against the wrong plane.

So: detect the mismatch AT ASK TIME and make it loud three ways — (1) a structured warning list
on the trace (``retrieval_traces.router.degraded``) and on the SSE ``final`` frame, (2) a
``log.warning``, (3) a durable ``km.degradations`` row that ``km status`` reads back after the
fact.

WIRE-SAFETY. A warning NEVER carries exception text — only the exception's TYPE name, the same
discipline ``api/ask.py``'s ``error_class`` follows (T10-DA-1): raw exception text can carry DSNs
and internal state, and these warnings are emitted to the client.

FLOOD CONTROL. Warnings are per-request but the durable row is throttled per class by
:mod:`km.common.degradations.record`. The trace-level and SSE-level warnings are NOT throttled:
every affected answer is labelled, while the fleet-level count is deliberately a lower bound.
"""

from __future__ import annotations

import logging
from typing import Any

from km.common.degradations.record import exception_detail, record, reset_marker_throttle

logger = logging.getLogger(__name__)

__all__ = [
    "CLASS_BY_KIND",
    "WARN_PHASE_MISMATCH",
    "WARN_POINT_TRIMMED",
    "WARN_PROMPT_IDENTITY",
    "WARN_RERANK_IDENTITY",
    "WARN_RERANK_TRANSLATION",
    "WARN_RERANK_TRUNCATED",
    "WARN_CONV_CARRIED_MISSING",
    "WARN_CONV_CONSOLIDATE_OUTLINE_FAILED",
    "WARN_CONV_CONSOLIDATE_SECTION_OVER_BUDGET",
    "WARN_CONV_FLOOR_EXCEEDED",
    "WARN_CONV_HISTORY_TRIMMED",
    "WARN_CONV_INTERPRETER_FAILED",
    "WARN_ROUTER_DEGRADED",
    "WARN_SYNTH_DEGRADED",
    "WARN_SYNTH_OVERFLOW",
    "WARN_SYNTH_TRIMMED",
    "WARN_TIER3_MAP_FAILED",
    "carried_source_missing_warning",
    "consolidate_outline_failed_warning",
    "consolidate_section_over_budget_warning",
    "context_trim_warning",
    "conversation_floor_warning",
    "degrade_warning",
    "history_trimmed_warning",
    "interpreter_failed_warning",
    "phase_warning",
    "prompt_identity_warning",
    "record_warnings",
    "keyword_llm_warning",
    "rerank_identity_warning",
    "rerank_translation_warning",
    "rerank_truncation_warning",
    "reset_marker_throttle",
    "tier3_failure_warning",
]

#: The closed warning vocabulary. Adding a member is an OI-29 registry edit, not a drive-by —
#: and now literally so: each kind MUST map to a registered class in ``CLASS_BY_KIND``.
WARN_PHASE_MISMATCH = "phase_mismatch"
WARN_ROUTER_DEGRADED = "router_degraded"
WARN_SYNTH_DEGRADED = "synthesis_context_degraded"
#: Session-31 (Block-3 first contact). The composer-v2 token budget's two postures: it TRIMMED
#: the selection to fit km-generate's window, or the request overflowed anyway and the ask
#: degraded to point-only. Both are answer-affecting and both are invisible in the markdown.
WARN_SYNTH_TRIMMED = "synthesis_context_trimmed"
WARN_SYNTH_OVERFLOW = "synthesis_context_overflow"
#: Session 136 lane g3 (OI-517, owner S117-Q023 "fund both in Wave 9"). The POINT path's budget trim (session 111 lane
#: r1: composer-v1 fitted to the window by dropping tail blocks). Until this kind existed the point trim rode
#: ``synthesis_context_trimmed`` with ``path: "point"``, so km status counted it on the synthesis line and the two trims
#: were indistinguishable there. The payload still carries ``path: "point"`` for readers keyed on it.
WARN_POINT_TRIMMED = "point_context_trimmed"
#: Session 136 lane g3 (Fable r1 MAJOR-1; R-110-12 tier 3, DARK). The tier-3 map phase FAILS OPEN: a map call that
#: raised or a remainder block read that failed costs only tier 3 — the answer ships over tier 1 and the documents stay
#: "not read" on the coverage line. That state reads exactly like "tier 3 found nothing to say", so it is a warning.
WARN_TIER3_MAP_FAILED = "tier3_map_failed"
#: Session-35 (OI-217 lever B). The query-translation-for-rerank call is FAIL-OPEN: on any
#: exception the rerank runs with the original normalized query. That state is
#: byte-indistinguishable from the lever being off — this warning is its only evidence.
WARN_RERANK_TRANSLATION = "rerank_translation_failed"
#: W8-2 session 90 lane R. The per-endpoint prompt registry could not identify the model
#: behind the generation alias (nothing answered, or two engines answered for one alias),
#: so the answer was composed with the role's DEFAULT prompt instead of the configured
#: per-model one. The state lasts until a restart (the identity is read per process), and
#: nothing else in the answer distinguishes it from a deliberately unlisted model.
WARN_PROMPT_IDENTITY = "prompt_identity_unread"
#: Session 113 lane L-KW (R-113-3). The LLM-keyword leg is FAIL-OPEN: a failed / late / unparseable keyword draw or a
#: failed leg statement puts TODAY'S AND arm in the keyword slot, and a failed LLMK+x translation runs the untranslated
#: leg. The answer is still cited, so nothing else shows the keyword slot ran something other than the configured leg.
WARN_KEYWORD_LLM = "keyword_llm_failed"
#: Session 111 lane rr (RR PLAN row 1). The rerank identity read REFUSED (unread, ambiguous or
#: unregistered weights behind km-rerank), so the ask failed as ``model_unavailable`` — on the
#: wire indistinguishable from a dead endpoint. This row is what tells the two apart after the
#: fact. Written by km-api's /ask error path (the CLI/eval paths log the WARNING only).
WARN_RERANK_IDENTITY = "rerank_identity_refused"
#: Session 111 lane rrt (owner ruling R-110-11 B). One or more (query, passage) pairs exceeded the
#: served reranker's window and were scored on the part that FITS (the document cut by the
#: profile's own tokenizer). Selection, quoting and citation still use the FULL passage, but the
#: SCORE was taken on less than the passage — an answer sitting past the cut scores low. The trace
#: carries each cut (stages.rerank_model.truncated); this warning is its fleet-level signal.
WARN_RERANK_TRUNCATED = "rerank_input_truncated"
#: Session 141 P0.4 (R-141-1, conversational Ask; DARK behind [conversation].enabled): the conversation turn's four
#: kinds (docs/plans/session-141/conv-ask/DESIGN.md §6.2 / §6.3 / §6.5 / §7.1 / §10). Their ledger classes sit on the
#: ``conversation`` plane; the wire kind is the class id's suffix, as every kind above is. ``history_trimmed`` is
#: REPORT-ONLY: its rows carry severity ``info`` and alone never turn the ask line amber.
WARN_CONV_INTERPRETER_FAILED = "interpreter_failed"
WARN_CONV_CARRIED_MISSING = "carried_source_missing"
WARN_CONV_HISTORY_TRIMMED = "history_trimmed"
WARN_CONV_FLOOR_EXCEEDED = "floor_exceeded"
#: Session 141 integration I2 (lane CONSOL C2; DARK behind [conversation].enabled): Consolidate's two degradations
#: (DESIGN.md §6.8, principle 7). The outline reply was unusable after one retry and the response was written by the
#: single call or by deterministic sections in conversation order; or a section is larger than one section call can
#: write and consolidate_max_sections left no room to split it. Both still deliver a cited answer, so nothing else in
#: the answer shows them.
WARN_CONV_CONSOLIDATE_OUTLINE_FAILED = "consolidate_outline_failed"
WARN_CONV_CONSOLIDATE_SECTION_OVER_BUDGET = "consolidate_section_over_budget"

#: ``kind`` (the per-answer wire vocabulary, unchanged — the SSE ``final`` frame and the bring-up
#: checklist assert on it) → registry class id (the fleet vocabulary). Keeping the two distinct
#: is deliberate: the wire shape is per-answer provenance and must not churn, the class id is
#: plane-qualified so one catalog can span every plane.
CLASS_BY_KIND = {
    WARN_PHASE_MISMATCH: "retrieval.phase_mismatch",
    WARN_ROUTER_DEGRADED: "retrieval.router_degraded",
    WARN_SYNTH_DEGRADED: "retrieval.synthesis_context_degraded",
    WARN_SYNTH_TRIMMED: "retrieval.synthesis_context_trimmed",
    WARN_SYNTH_OVERFLOW: "retrieval.synthesis_context_overflow",
    WARN_POINT_TRIMMED: "retrieval.point_context_trimmed",
    WARN_TIER3_MAP_FAILED: "retrieval.tier3_map_failed",
    WARN_RERANK_TRANSLATION: "retrieval.rerank_translation_failed",
    WARN_PROMPT_IDENTITY: "retrieval.prompt_identity_unread",
    WARN_KEYWORD_LLM: "retrieval.keyword_llm_failed",
    WARN_RERANK_IDENTITY: "retrieval.rerank_identity_refused",
    WARN_RERANK_TRUNCATED: "retrieval.rerank_input_truncated",
    WARN_CONV_INTERPRETER_FAILED: "conversation.interpreter_failed",
    WARN_CONV_CARRIED_MISSING: "conversation.carried_source_missing",
    WARN_CONV_HISTORY_TRIMMED: "conversation.history_trimmed",
    WARN_CONV_FLOOR_EXCEEDED: "conversation.floor_exceeded",
    WARN_CONV_CONSOLIDATE_OUTLINE_FAILED: "conversation.consolidate_outline_failed",
    WARN_CONV_CONSOLIDATE_SECTION_OVER_BUDGET: "conversation.consolidate_section_over_budget",
}

#: A phase mismatch INVALIDATES every answer-quality number taken while it holds (design §5.2
#: rule 1), so its ledger rows carry severity 'fail'. The other two degrade the answer without
#: invalidating the measurement.
_SEVERITY_BY_KIND = {
    WARN_PHASE_MISMATCH: "fail",
    WARN_ROUTER_DEGRADED: "warn",
    WARN_SYNTH_DEGRADED: "warn",
    WARN_SYNTH_TRIMMED: "warn",
    WARN_SYNTH_OVERFLOW: "warn",
    WARN_POINT_TRIMMED: "warn",
    WARN_TIER3_MAP_FAILED: "warn",
    WARN_RERANK_TRANSLATION: "warn",
    WARN_PROMPT_IDENTITY: "warn",
    WARN_KEYWORD_LLM: "warn",
    WARN_RERANK_IDENTITY: "warn",
    WARN_RERANK_TRUNCATED: "warn",
    WARN_CONV_INTERPRETER_FAILED: "warn",
    WARN_CONV_CARRIED_MISSING: "warn",
    WARN_CONV_HISTORY_TRIMMED: "info",  # report-only (DESIGN.md §10)
    WARN_CONV_FLOOR_EXCEEDED: "warn",
    WARN_CONV_CONSOLIDATE_OUTLINE_FAILED: "warn",
    WARN_CONV_CONSOLIDATE_SECTION_OVER_BUDGET: "warn",
}


def phase_warning(config: Any) -> dict[str, Any] | None:
    """Structured warning when this ask is being served off the wrong plane, else ``None``.

    ``/ask`` is a retrieval-plane operation. Anything other than ``[system].phase ==
    'retrieval'`` means the generation and embedding aliases resolved to the INGESTION plane —
    the OI-122 state. The warning names the resolved aliases, because "phase is ingestion" is
    abstract and "your answer was generated by km-extract-1" is not.

    Accepts a ``Config`` or a plain toml dict (mirroring ``cfg_value``/``system_phase``).
    Never raises: a broken ``[system].phase`` is itself reported as a warning
    (``phase='unresolved'``) rather than denying the user an answer.
    """
    from km.common.config import embed_text_model, generate_model, system_phase

    try:
        phase = system_phase(config)
    except Exception as exc:  # noqa: BLE001 — a config fault must not 500 the ask
        return {
            "kind": WARN_PHASE_MISMATCH,
            "severity": "warning",
            "oi": "OI-122",
            "phase": "unresolved",
            "expected_phase": "retrieval",
            "generate_model": None,
            "embed_text_model": None,
            "exception": type(exc).__name__,
            "detail": (
                "[system].phase could not be resolved; the aliases this answer used are "
                "unknown. Fix km.toml [system].phase / KM_SYSTEM_PHASE."
            ),
        }
    if phase == "retrieval":
        return None
    return {
        "kind": WARN_PHASE_MISMATCH,
        "severity": "warning",
        "oi": "OI-122",
        "phase": phase,
        "expected_phase": "retrieval",
        "generate_model": generate_model(config),
        "embed_text_model": embed_text_model(config),
        "detail": (
            f"/ask served while [system].phase={phase!r}: generation and query embeddings "
            "resolved to the INGESTION plane. Answers are not comparable to retrieval-phase "
            "answers and must not be used as answer-quality evidence. Switch the phase and "
            "restart the workers before measuring."
        ),
    }


def degrade_warning(kind: str, exc: BaseException) -> dict[str, Any]:
    """Structured warning for a swallowed retrieval-side degrade.

    Carries the exception TYPE NAME ONLY (never its text — T10-DA-1: raw exception text can
    carry DSNs/internal state and this payload reaches the client).
    """
    what = {
        WARN_ROUTER_DEGRADED: (
            "the query router failed and the answer degraded to point-only; "
            "router.path='point' here is a DEGRADE, not a classification"
        ),
        WARN_SYNTH_DEGRADED: (
            "the synthesis context read failed and the answer degraded to point-only "
            "after the router asked for synthesis"
        ),
        WARN_SYNTH_OVERFLOW: (
            "the synthesis compose exceeded the generation model's context window and the "
            "answer degraded to point-only; the composer-v2 token budget did not save it, so "
            "either the estimate under-counted or a single page/chunk is bigger than the window"
        ),
    }.get(kind, "a retrieval-side stage degraded")
    return {
        "kind": kind,
        "severity": "warning",
        "oi": "OI-122",
        **exception_detail(exc),
        "detail": what,
    }


def context_trim_warning(counts: dict[str, Any], *, path: str = "synthesis") -> dict[str, Any]:
    """Structured warning for a composer-v2 context trim (session-31).

    ``counts`` is :meth:`km.retrieval.composer.ContextFit.as_detail` — COUNTS ONLY, no page or
    chunk text, so the payload stays wire-safe for the SSE ``final`` frame under the same
    T10-DA-1 discipline as the exception-shaped warnings above.

    ``path`` (session 111 lane r1): ``"point"`` for a composer-v1 (point-path) budget trim; the payload then carries
    ``path: "point"`` and its ``detail`` names the point-path context, so a persisted point row never claims a
    synthesis trim. Since session 136 lane g3 (OI-517) the point payload's ``kind`` is :data:`WARN_POINT_TRIMMED`,
    whose ledger class is ``retrieval.point_context_trimmed`` (until then it rode the synthesis class). The default
    keeps the synthesis payload byte-identical.
    """
    if path not in ("synthesis", "point"):
        raise ValueError(f"context_trim_warning path={path!r} — must be 'synthesis' or 'point'")
    extra: dict[str, Any] = {"path": "point"} if path == "point" else {}
    subject = "the point-path context" if path == "point" else "the synthesis context"
    return {
        "kind": WARN_POINT_TRIMMED if path == "point" else WARN_SYNTH_TRIMMED,
        "severity": "warning",
        "oi": "OI-29",
        **counts,
        **extra,
        "detail": (
            f"{subject} was trimmed to fit the generation model's context window: "
            f"{counts.get('dropped_pages', 0)} page(s), {counts.get('dropped_chunks', 0)} "
            f"chunk(s) and {counts.get('dropped_tensions', 0)} tension(s) were dropped from the "
            "prompt. The answer is composed over LESS than the router/point path selected"
        ),
    }


def tier3_failure_warning(record: dict[str, Any]) -> dict[str, Any] | None:
    """Session 136 lane g3 (Fable r1 MAJOR-1): the tier-3 fall-open, or ``None`` when tier 3 did not fall open.

    ``record`` is ``Tier3Result.record`` — counts, ids and exception TYPE names only, so the payload is wire-safe for
    the SSE ``final`` frame (T10-DA-1). Fires on a failed remainder read or on >= 1 failed map batch."""
    read_failure = record.get("read_failure")
    failed = int(record.get("failed_batches") or 0)
    if not read_failure and not failed:
        return None
    failures = [str(p["failure"]) for p in record.get("per_batch") or () if "failure" in p]
    out: dict[str, Any] = {
        "kind": WARN_TIER3_MAP_FAILED,
        "severity": "warning",
        "oi": "OI-517",
        "ruling": "R-110-12",
        "batches": int(record.get("batches") or 0),
        "failed_batches": failed,
        "failures": failures,
        "detail": (
            "tier 3 (map-reduce over the remainder) fell open: "
            + (
                f"the remainder block read failed ({read_failure}); "
                if read_failure
                else f"{failed} of {int(record.get('batches') or 0)} map call(s) failed; "
            )
            + "the answer was composed over tier 1 and those documents are disclosed as not read"
        ),
    }
    if read_failure:
        out["read_failure"] = str(read_failure)
    return out


def rerank_translation_warning(fail_detail: dict[str, str]) -> dict[str, Any]:
    """OI-217 lever B fail-open fired: the rerank ran with the ORIGINAL query.

    ``fail_detail`` is ``PointPathResult.rerank_translate_failed`` — the helper's own
    wire-safe detail (exception TYPE name only, T10-DA-1), merged verbatim so the producer
    never has to know the helper's failure taxonomy.
    """
    return {
        "kind": WARN_RERANK_TRANSLATION,
        "severity": "warning",
        "oi": "OI-217",
        "detail": "query translation failed; rerank used the ORIGINAL query",
        **fail_detail,
    }


def keyword_llm_warning(fail_detail: dict[str, Any]) -> dict[str, Any]:
    """Session 113 lane L-KW: the LLM-keyword leg fell open for this ask.

    ``fail_detail`` is ``keyword_llm.fail_detail(record)`` — ``{"fallback": <reason>}`` (the slot ran TODAY'S AND arm)
    and/or ``{"translate_failure": <reason>}`` (the LLMK+x translation failed; the untranslated leg ran). Reason codes
    and exception TYPE names only. An EMPTY keyword list is a recorded fallback but never this warning.
    """
    return {
        "kind": WARN_KEYWORD_LLM,
        "severity": "warning",
        "oi": "OI-510",
        "detail": "the LLM-keyword leg fell open (today's keyword arm or the untranslated leg ran)",
        **fail_detail,
    }


def interpreter_failed_warning(reason: str, *, attempts: int) -> dict[str, Any]:
    """Session 141 P0.4: the follow-up interpreter's RECEIVED reply was unusable (DESIGN.md §6.2).

    ``reason`` is a short code (e.g. ``"unparseable"``, ``"schema_invalid"``, ``"unknown_kind"``) — never the reply
    text, which can quote the corpus. ``attempts`` = calls made (the first plus its one retry). A client exception is
    NOT this warning: it propagates.
    """
    return {
        "kind": WARN_CONV_INTERPRETER_FAILED,
        "severity": "warning",
        "oi": "OI-789",
        "reason": str(reason),
        "attempts": int(attempts),
        "fallback": "new_aspect",
        "detail": (
            "the follow-up could not be read (the interpreter's reply failed validation); the turn ran as a new "
            "aspect over the previous question plus this one, with no carried sources"
        ),
    }


def carried_source_missing_warning(missing: list[int] | tuple[int, ...]) -> dict[str, Any]:
    """Session 141 P0.4: carried sources that no longer resolve were dropped (DESIGN.md §6.3).

    ``missing`` is the conversation-global ``cite_n`` of each dropped source — numbers only, wire-safe.
    """
    nums = sorted({int(n) for n in missing})
    return {
        "kind": WARN_CONV_CARRIED_MISSING,
        "severity": "warning",
        "oi": "OI-789",
        "missing": nums,
        "detail": (
            f"{len(nums)} carried source(s) no longer resolve and were left out of this turn "
            "(marked 'source no longer available')"
        ),
    }


def history_trimmed_warning(counts: dict[str, Any]) -> dict[str, Any]:
    """Session 141 P0.4: the history block was shrunk (DESIGN.md §6.5 / §7.1). REPORT-ONLY (severity ``info``).

    ``counts`` is the allocator's trim record — COUNTS ONLY (e.g. ``question_only``, ``dropped``,
    ``est_tokens_before``, ``est_tokens_after``, ``cap``), never turn text. The envelope keys always win over
    ``counts``.
    """
    return {
        **counts,
        "kind": WARN_CONV_HISTORY_TRIMMED,
        "severity": "info",
        "oi": "OI-789",
        "detail": (
            "the conversation history was shrunk to fit its cap or the window: "
            f"{counts.get('question_only', 0)} turn(s) reduced to their question, "
            f"{counts.get('dropped', 0)} question line(s) dropped"
        ),
    }


def conversation_floor_warning(counts: dict[str, Any]) -> dict[str, Any]:
    """Session 141 P0.4: a conversation turn's irreducible floor did not fit (DESIGN.md §7.1).

    ``counts`` is the turn's budget record — COUNTS ONLY (budget, floor estimate, blocks kept). The envelope keys
    always win over ``counts``.
    """
    return {
        **counts,
        "kind": WARN_CONV_FLOOR_EXCEEDED,
        "severity": "warning",
        "oi": "OI-789",
        "detail": (
            "this turn's floor (question, last user text, focus turn and the fresh-passage floor) did not fit the "
            "input budget even after every trim; the answer is composed over less than that floor"
        ),
    }


def consolidate_outline_failed_warning(reason: str, fallback: str) -> dict[str, Any]:
    """Session 141 integration I2: Consolidate's outline reply was unusable after one retry (DESIGN.md §6.8).

    ``reason`` is the validator's short code (e.g. ``"schema_invalid"``, ``"truncated"``) — never the reply text.
    ``fallback`` is ``"single"`` (the single call; its input fit) or ``"deterministic"`` (contiguous sections in
    conversation order, no headings).
    """
    how = "single call" if fallback == "single" else "deterministic sections in conversation order"
    return {
        "kind": WARN_CONV_CONSOLIDATE_OUTLINE_FAILED,
        "severity": "warning",
        "oi": "OI-790",
        "reason": str(reason),
        "fallback": str(fallback),
        "detail": (
            "the consolidation outline could not be used after one retry; the response was written by the "
            + how
        ),
    }


def consolidate_section_over_budget_warning(
    sections: list[int] | tuple[int, ...],
) -> dict[str, Any]:
    """Session 141 integration I2: consolidation sections larger than one section call can write (DESIGN.md §6.8).

    ``sections`` is the 1-based section numbers — numbers only, wire-safe.
    """
    nums = sorted({int(n) for n in sections})
    return {
        "kind": WARN_CONV_CONSOLIDATE_SECTION_OVER_BUDGET,
        "severity": "warning",
        "oi": "OI-790",
        "sections": nums,
        "detail": (
            "a consolidation section is larger than one section call can write and consolidate_max_sections "
            "left no room to split it further; that section may be cut short"
        ),
    }


def rerank_identity_warning(exc: BaseException) -> dict[str, Any]:
    """Session 111 lane rr: the rerank identity read refused and the ask failed.

    ``exc`` is a ``km.common.llm.RerankIdentityError``; its message names only the alias, the
    roots read and the registry keys (coordinates, no corpus text, no DSN), so it is recorded
    as the durable row's detail. This warning is NEVER put on the wire (the ask already failed
    as ``model_unavailable``); it exists for the ledger.
    """
    return {
        "kind": WARN_RERANK_IDENTITY,
        "severity": "warning",
        "oi": "OI-29",
        "exception": type(exc).__name__,
        "detail": str(exc)[:500],
    }


def rerank_truncation_warning(truncated: list[dict[str, Any]]) -> dict[str, Any]:
    """Session 111 lane rrt (R-110-11 B): over-window passages were scored on the part that fits.

    ``truncated`` is ``PointPathResult.rerank_model["truncated"]`` — per cut the chunk id and
    the document-side token counts (original / kept), the pair as sent and the window.
    Coordinates only, no passage text, so the payload is wire-safe for the SSE ``final`` frame
    (T10-DA-1).
    """
    return {
        "kind": WARN_RERANK_TRUNCATED,
        "severity": "warning",
        "oi": "OI-29",
        "ruling": "R-110-11",
        "truncated": [dict(t) for t in truncated],
        "detail": (
            f"{len(truncated)} passage(s) exceeded the reranker's window and were scored on "
            "the part that fits; the FULL passage is still what is selected, quoted and cited"
        ),
    }


def prompt_identity_warning(stamp: dict[str, Any]) -> dict[str, Any]:
    """W8-2 session 90 lane R: the composer fell back to the role's DEFAULT prompt.

    ``stamp`` is :meth:`km.common.prompts.ResolvedPrompt.as_stamp` — role, prompt id, path,
    sha256, the model root (``None`` here by construction) and WHICH reading fired. Coordinates
    only, no prompt text, so the payload stays wire-safe for the SSE ``final`` frame under the
    same T10-DA-1 discipline as every other producer here.

    The answer is still correct and still cited — the default prompt is the fail-safe — but the
    per-model prompt the operator configured is NOT in force, and the identity is read once per
    PROCESS, so the state holds until km-api and the workers are restarted. That is why it is a
    durable row rather than a log line.
    """
    return {
        "kind": WARN_PROMPT_IDENTITY,
        "severity": "warning",
        "oi": "OI-29",
        **stamp,
        "detail": (
            "the served model behind the generation alias could not be identified "
            f"({stamp.get('source')}), so the {stamp.get('role')} call composed with the "
            f"DEFAULT prompt {stamp.get('id')!r}. Bring the engine behind the alias up and "
            "restart km-api and the workers — the identity is read once per process"
        ),
    }


def record_warnings(
    warns: list[dict[str, Any]],
    *,
    user_id: str,
    trace_id: Any = None,
    engine: Any = None,
) -> None:
    """Persist the durable ``km.degradations`` rows for ``warns``; never raise.

    ``engine`` — pass the caller's engine (``run_ask`` does) so the write rides the pool the ask
    already holds rather than minting a second one against D-IMPL-69's exactly-tight connection
    budget. The write still opens its own transaction, so the survives-a-rollback property is
    unchanged.

    Every warning is logged unthrottled; only the DURABLE row is throttled per class.
    """
    if not warns:
        return
    for w in warns:
        logger.warning("retrieval degradation (%s): %s", w.get("kind"), w.get("detail"))
    for w in warns:
        kind = str(w.get("kind", ""))
        cls = CLASS_BY_KIND.get(kind)
        if cls is None:
            # Unknown kind: loud, never silent, never written under a made-up class id.
            logger.error("retrieval degradation with unregistered kind %r — not recorded", kind)
            continue
        detail = {k: v for k, v in w.items() if k != "kind"}
        detail["user_id"] = user_id
        if trace_id is not None:
            detail["trace_id"] = str(trace_id)
        record(
            cls,
            severity=_SEVERITY_BY_KIND.get(kind, "warn"),
            subject_type="trace",
            subject_id=trace_id,
            detail=detail,
            engine=engine,
        )
