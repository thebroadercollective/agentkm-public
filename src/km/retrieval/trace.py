"""Retrieval trace + answer persistence (Wave 3b Task 7; FR-R6/R7, addendum M1/M29).

``build_trace`` projects a :class:`PointPathResult` into the pinned jsonb shapes;
``persist_trace`` / ``load_trace`` round-trip ``km.retrieval_traces``; ``persist_answer``
writes ``km.answers`` and sets ``retrieval_traces.answer_id`` in the caller's transaction
(M29: only the post-checked final answer is persisted — the caller enforces that).

Pinned shapes (plan "Trace jsonb shapes"):

- ``router``:  ``{"normalized_query", "query_language", "path": "point"}`` (M1 — the
  normalized query IS the recorded "rewrite"; no rewrite stage exists).
- ``stages``:  arms stored FULL (bounded by the per-arm top-k config); ``fusion``
  truncated to ``len(selected) + below_cutoff_top`` entries (FR-R7 "top ~200 below
  cutoff"); ``rerank`` ``[{chunk_id, score}]``; ``cutoff`` ``{tau, keep_top, kept}``;
  ``ef_search``; ``timings_ms``.
- ``selected``: chunk rows ``{"chunk_id", "cite_id", "rerank_score"}`` in selection order, then (synthesis path)
  tagged page rows ``{"kind": "page", "page_id", "title"}`` and tension rows ``{"kind": "tension", "tension_id",
  "ttype", "visibility"}``. Two states of ``cite_id`` (OI-779 item T, session 145):

  * as ``build_trace`` writes it (before composition, and on a trace that never got an answer): chunk rows carry the
    RETRIEVAL numbering ``1..C``; page and tension rows carry no ``cite_id``;
  * once a single-shot answer is persisted (``run_ask`` -> ``persist_answer(..., renumber_selected=True)``): every
    chunk row's ``cite_id`` is the DELIVERED ``[n]`` of that chunk in the persisted markdown, or ``None`` when the
    chunk was never delivered (trimmed by the context fit); every page row gains ``cite_id`` = its delivered ``[n]``
    or ``None``; tension rows are unchanged (:func:`renumber_selected`). A conversation turn's rows are numbered by
    ``km.conversation.store.assign_numbers`` instead (chunk rows only; conversation-global numbers).

  Answered rows persisted before OI-779 item T keep the retrieval numbering; nothing in the row marks which state it
  is in — ``km.answers.citations`` (migration 0062) is the delivered list of record either way.

``user_id`` is TEXT NOT NULL; non-web callers pass the ``'cli'`` / ``'eval'`` sentinels.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import text

from km.retrieval.types import PointPathResult

__all__ = [
    "TraceRecord",
    "build_trace",
    "persist_trace",
    "update_trace",
    "load_trace",
    "persist_answer",
    "renumber_selected",
]


@dataclass(frozen=True)
class TraceRecord:
    """One ``km.retrieval_traces`` row, jsonb payloads already in pinned wire shape."""

    user_id: str
    query: str
    query_language: str
    router: dict[str, Any] = field(hash=False)
    stages: dict[str, Any] = field(hash=False)
    selected: list[dict[str, Any]] = field(hash=False)


def build_trace(
    result: PointPathResult,
    *,
    user_id: str,
    below_cutoff_top: int,
    tau: float | None = None,
    keep_top: int | None = None,
    ef_search: int | None = None,
    iterative_scan: str | None = None,
    fusion_params: dict[str, Any] | None = None,
    decision: Any | None = None,
    pages: Any = (),
    tensions: Any = (),
    synthesis_executed: bool | None = None,
    degraded: Any = (),
    claim_table: dict[str, Any] | None = None,
    answer_language_target: str | None = None,
) -> TraceRecord:
    """Project a point-path result into the pinned trace shapes.

    ``tau`` / ``keep_top`` / ``ef_search`` are the cutoff/session parameters actually
    used for the run; the caller (Task 10's ``run_ask``) supplies them — they default to
    ``None`` (recorded as jsonb null) so the pinned three-argument call remains valid.
    Session 111 lane rr: :class:`PointPathResult` now CARRIES the tau it applied (per
    engine-reported root), and ``cutoff.tau`` falls back to ``result.tau`` when ``tau`` is
    not passed — ``run_ask`` passes ``result.tau`` itself.

    ``fusion_params`` (T11-DA-2 amendment): the fusion configuration actually used —
    ``{"rrf_k": int, "weights": {arm: float}, "below_cutoff_top": int}`` — recorded in
    ``stages.fusion_params`` so the probe replays the TRACE-time parameters even after
    an admin re-tunes ``retrieval.*`` (config drift would otherwise silently skew
    ``would_be_rank`` against the stored fusion list).

    ``stages.rerank_query`` / ``stages.rerank_query_language`` (OI-217 lever B): the query
    the rerank actually ran with — a translation of the normalized query when the lever
    fired, the normalized query otherwise (results built the pre-lever way carry the
    default ``""`` and fall back to it). The probe reranks with this string so its scores
    stay comparable to the trace's. Under ``query_mode = "per_passage_language"`` (session 111
    lane ppl) the rerank is PLURAL: ``rerank_query`` is the translation iff it scored passages —
    those in ``stages.rerank_model.passage_query.translated_language`` — and every other passage
    was scored with ``router.normalized_query``; ``rerank_query_language`` non-null still means
    "a translation scored passages". The probe replays by the same per-passage rule.

    Wave-5 synthesis (Task 13): when ``decision`` (a :class:`RouteDecision`) is supplied,
    ``router`` additionally carries the router ``signals``, the router's ``classified_mode``
    (its point vs point+synthesis classification) and a ``path`` that reflects what ACTUALLY
    executed (M1). ``synthesis_executed`` (T13-DA minor 3) records the executed path
    distinctly from the classification: ``run_ask`` may classify ``point+synthesis`` yet
    downgrade to the point path (no chunks / empty selection / no pages/tensions/scaffold),
    composing via composer-v1 — in that case ``path='point'`` while ``classified_mode``
    stays ``'point+synthesis'``. Defaults to ``None`` → the path falls back to the
    classification (byte-identical to the pinned Wave-3b shapes when no ``decision`` is given).
    ``pages`` (matched + scaffold :class:`PageRef`s) and ``tensions`` (user-visible
    :class:`TensionView`s) append their own tagged entries to ``selected`` so the trace
    carries chunks AND pages AND tensions.

    ``degraded`` (OI-122 residual) — the structured warnings from
    :mod:`km.common.degradations.retrieval` for THIS ask. Written to ``router.degraded`` ONLY when
    non-empty, so a healthy trace keeps the pinned Wave-3b/Wave-5 router shape byte for
    byte. Its purpose is to make ``path='point'`` falsifiable: a router or synthesis-context
    degrade used to persist a trace indistinguishable from a genuine point classification,
    which silently invalidated any answer-quality measurement taken over it. Present in the
    NO-``decision`` branch too — a router that raised produces no decision at all.
    """
    arms = {
        arm: [{"chunk_id": str(c.chunk_id), "score": c.score, "rank": c.rank} for c in cands]
        for arm, cands in result.arms.items()
    }
    fusion_cap = len(result.selected) + below_cutoff_top
    fusion = [
        {"chunk_id": str(f.chunk_id), "rrf_score": f.rrf_score, "arm_ranks": dict(f.arm_ranks)}
        for f in result.fused[:fusion_cap]
    ]
    rerank = [{"chunk_id": str(r.chunk_id), "score": r.rerank_score} for r in result.reranked]
    stages: dict[str, Any] = {
        "arms": arms,
        "fusion": fusion,
        "rerank": rerank,
        "cutoff": {
            "tau": tau if tau is not None else result.tau,
            "keep_top": keep_top,
            "kept": len(result.selected),
        },
        "ef_search": ef_search,
        # Persisted verification marker for the session-32 iterative-scan fix (OI-16):
        # the value set_retrieval_session applied, so a live trace proves loaded code.
        "iterative_scan": iterative_scan,
        "timings_ms": dict(result.timings_ms),
        # OI-217 lever B: the query the rerank ACTUALLY ran with (a translation when
        # the lever fired, the normalized query otherwise) and its language. The probe
        # replays this string so its rerank scores stay comparable to the trace's; the
        # `or` covers results built the pre-lever way (default rerank_query="").
        "rerank_query": result.rerank_query or result.normalized_query,
        "rerank_query_language": result.rerank_query_language,
        # Session 111 lane rr (RR PLAN row 1): WHICH reranker scored this trace — the
        # engine-reported weights root, its registered profile, the client template id + the
        # sha256 of the template FILE, the engine's max_model_len, and the per-root tau and
        # query mode actually applied (resolved ONCE in run_point_path). None when nothing was
        # reranked (empty pool). probe.py compares the root against the current serve.
        "rerank_model": dict(result.rerank_model) if result.rerank_model is not None else None,
    }
    if fusion_params is not None:
        stages["fusion_params"] = dict(fusion_params)
    # Session 113 lane L-KW: the LLM-keyword leg's record. Absent when today's arm ran, so default traces are
    # byte-identical; the probe replays the leg's recorded terms from it.
    kw_llm = getattr(result, "keyword_llm", None)
    if kw_llm is not None:
        stages["keyword_llm"] = dict(kw_llm)
    kg = getattr(result, "kg", None)
    if kg is not None:
        # Session 111 redesign row 3 (DARK): the knowledge-graph arm's record — written ONLY when the arm ran, so a
        # lever-off trace keeps its shape byte for byte. Every hit carries its entity's STATUS (R-110-13); matches carry
        # the verdict + reason (rejected ones too), never the alias strings.
        stages["kg_arm"] = {
            "matches": [
                {
                    "entity_id": str(m.entity_id),
                    "status": m.status,
                    "routes": list(m.routes),
                    "match": m.match,
                    "df": m.df,
                    "admitted": m.admitted,
                    "reason": m.reason,
                }
                for m in kg.matches
            ],
            "hits": [
                {
                    "chunk_id": str(h.chunk_id),
                    "entity_id": str(h.entity_id),
                    "status": h.status,
                    "routes": list(h.routes),
                    "df": h.df,
                    "contribution": h.contribution,
                    "via": h.via,
                }
                for h in kg.hits
            ],
            "timings_ms": dict(kg.timings_ms),
        }
        # Session 112 lane r3b (DARK): the cross-script bridge's COUNTS (probes, fired, rejections by conjunct) — only
        # when a bridge ran, never alias strings.
        # K3 lane L7 F-3: the link's one-hop neighbours, ids only, written only when there are some (an old-arm trace never)
        hop = getattr(kg, "neighbours", ())
        if hop:
            stages["kg_arm"]["neighbours"] = [str(e) for e in hop]
        kg_bridge_rec = getattr(kg, "bridge", None)
        if kg_bridge_rec is not None:
            stages["kg_arm"]["bridge"] = dict(kg_bridge_rec)
    # K3 lane L7 (DESIGN-KG 1.10.4, 1.10.5): the graph's arms on this ask and each graph step's time and counts, beside
    # the rerank stage's own time (timings_ms.rerank). Written ONLY when the ask was not today's, so a lever-off trace
    # keeps its shape byte for byte (the A0 pin). Counts and milliseconds only, never a name.
    graph = getattr(result, "graph", None)
    if graph is not None:
        stages["graph"] = graph.as_record()
    # Session 111 lane r4 (redesign row 4, DARK): document-first selection's record (the ceiling, the admission order,
    # the entity reservations — ids only) and the claim-table tier's candidates, each written ONLY when its lever is on,
    # so a lever-off trace keeps its pinned key set byte for byte. Claim rows never join `selected` (the point path's
    # chunk selection); the SHIPPED rows and their final cite ids go on the answer's post_check.claim_table.
    selection = getattr(result, "selection", None)
    if selection is not None:
        stages["selection"] = selection.as_record()
    if claim_table is not None:
        stages["claim_table"] = dict(claim_table)
    selected: list[dict[str, Any]] = [
        {"chunk_id": str(s.chunk_id), "cite_id": i, "rerank_score": s.rerank_score}
        for i, s in enumerate(result.selected, start=1)
    ]
    # Synthesis path (Task 13): the trace's `selected` carries chunks AND pages AND
    # tensions. Page/tension entries are tagged with `kind` and appended AFTER the chunk
    # rows so the pinned Wave-3b chunk shape (and cutoff.kept == #chunk rows) is preserved.
    for pg in pages:
        selected.append({"kind": "page", "page_id": str(pg.page_id), "title": pg.title})
    for t in tensions:
        selected.append(
            {
                "kind": "tension",
                "tension_id": str(t.tension_id),
                "ttype": t.ttype,
                "visibility": t.visibility,
            }
        )
    if decision is None:
        router: dict[str, Any] = {
            "normalized_query": result.normalized_query,
            "query_language": result.query_language,
            "path": "point",
        }
    else:
        classified_mode = "point" if decision.mode == "point" else "point+synthesis"
        if synthesis_executed is None:
            executed_path = classified_mode
        else:
            executed_path = "point+synthesis" if synthesis_executed else "point"
        router = {
            "normalized_query": result.normalized_query,
            "query_language": result.query_language,
            "path": executed_path,  # what actually ran (M1)
            "classified_mode": classified_mode,  # the router's classification, kept distinct
            "signals": dict(decision.signals),
        }
    degraded_list = [dict(w) for w in degraded]
    if degraded_list:
        router["degraded"] = degraded_list
    # Session 138 lane L-B (B4 / OI-780): the EXPLICITLY chosen answer language — written only when one was chosen, so
    # an auto ask's router keeps its pinned shape byte for byte.
    if answer_language_target is not None:
        router["answer_language_target"] = answer_language_target
    return TraceRecord(
        user_id=user_id,
        query=result.query,
        query_language=result.query_language,
        router=router,
        stages=stages,
        selected=selected,
    )


def persist_trace(conn: Any, rec: TraceRecord) -> UUID:
    """INSERT the trace on the caller's connection/transaction; return trace_id.

    Per Global constraint 6 the caller commits this in its OWN transaction BEFORE
    composition — a compose crash must not lose the trace.
    """
    return conn.execute(
        text(
            "INSERT INTO km.retrieval_traces"
            " (user_id, query, query_language, router, stages, selected)"
            " VALUES (:u, :q, :ql, CAST(:router AS jsonb), CAST(:stages AS jsonb),"
            " CAST(:selected AS jsonb))"
            " RETURNING trace_id"
        ),
        {
            "u": rec.user_id,
            "q": rec.query,
            "ql": rec.query_language,
            "router": json.dumps(rec.router, ensure_ascii=False),
            "stages": json.dumps(rec.stages, ensure_ascii=False),
            "selected": json.dumps(rec.selected, ensure_ascii=False),
        },
    ).scalar_one()


def update_trace(conn: Any, trace_id: UUID, rec: TraceRecord) -> None:
    """Session 141 lane TURN (DESIGN.md §6.1, §6.7; DARK — only a conversation turn calls it): complete a trace row a
    conversation turn wrote at its START (so the turn holds its conversation's lease from its first moment, through
    the interpreter and the retrieval) with the record of what it actually retrieved. ``query`` = the standalone
    query actually run; ``query_language`` stays the language of the user's text (DESIGN §5.2 [R1-F9]) — the caller
    passes it in ``rec``. ``user_id`` is never rewritten. In the caller's transaction; a missing row raises."""
    n = conn.execute(
        text(
            "UPDATE km.retrieval_traces"
            " SET query = :q, query_language = :ql, router = CAST(:router AS jsonb),"
            " stages = CAST(:stages AS jsonb), selected = CAST(:selected AS jsonb)"
            " WHERE trace_id = :t"
        ),
        {
            "t": trace_id,
            "q": rec.query,
            "ql": rec.query_language,
            "router": json.dumps(rec.router, ensure_ascii=False),
            "stages": json.dumps(rec.stages, ensure_ascii=False),
            "selected": json.dumps(rec.selected, ensure_ascii=False),
        },
    ).rowcount
    if n != 1:
        raise RuntimeError(f"update_trace: trace {trace_id} updated {n} rows")


def load_trace(conn: Any, trace_id: UUID) -> dict | None:
    """Return the full trace row as a dict (jsonb fields decoded), or None if absent."""
    row = (
        conn.execute(
            text(
                "SELECT trace_id, user_id, ts, query, query_language,"
                " router, stages, selected, answer_id"
                " FROM km.retrieval_traces WHERE trace_id = :t"
            ),
            {"t": trace_id},
        )
        .mappings()
        .one_or_none()
    )
    return dict(row) if row is not None else None


def _delivered_number(c: Mapping[str, Any]) -> int | None:
    n = c.get("cite_id")
    return n if isinstance(n, int) and not isinstance(n, bool) else None


def renumber_selected(
    selected: Sequence[Mapping[str, Any]], citations: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """``selected`` with each row's ``cite_id`` set to the DELIVERED ``[n]`` (OI-779 item T). Pure; input not mutated.

    ``citations`` is the delivered list in wire form (``km.retrieval.citations.cite_payload`` per block, exactly what
    ``persist_answer`` stores in ``km.answers.citations``). Identities, read from the citation's shape:

    * no ``kind`` (a point-path ``CiteBlock``, a tier-3 digest included) -> its ``chunk_id``;
    * ``kind == "chunk"`` (a synthesis ``CiteBlockV2`` chunk) -> its ``ref_id`` (the chunk id);
    * ``kind == "page"`` -> its ``ref_id`` (the page id);
    * any other kind (``claim_row``: its ``ref_id`` is the chunk HOLDING the claim, not a selected passage) is not a
      row of ``selected`` and maps to nothing.

    A CHUNK row (no ``kind``, has ``chunk_id``) gets ``cite_id`` = the delivered number of the chunk citation with
    that chunk id, or ``None`` when no delivered chunk citation names it (trimmed by the fit, never delivered). A PAGE
    row (``kind == "page"``) gets ``cite_id`` = the delivered number of the page citation with that page id, or
    ``None``. Tension rows and every other key are kept as they are, in order. When two delivered citations name one
    identity, the first in delivered order wins.

    A tier-3 digest whose chunk is not a selected row, and every claim-table row, are delivered sources that are NOT
    rows of ``selected``: they stay resolvable only through ``km.answers.citations``.
    """
    chunk_n: dict[str, int] = {}
    page_n: dict[str, int] = {}
    for c in citations:
        if not isinstance(c, Mapping):
            continue
        n = _delivered_number(c)
        if n is None:
            continue
        kind = c.get("kind")
        if kind is None or kind == "":
            ref, target = c.get("chunk_id"), chunk_n
        elif kind == "chunk":
            ref, target = c.get("ref_id"), chunk_n
        elif kind == "page":
            ref, target = c.get("ref_id"), page_n
        else:
            continue
        if ref is None or ref == "":
            continue
        target.setdefault(str(ref).lower(), n)
    out: list[dict[str, Any]] = []
    for row in selected:
        entry = dict(row)
        kind = entry.get("kind")
        if kind is None and "chunk_id" in entry:
            entry["cite_id"] = chunk_n.get(str(entry["chunk_id"]).lower())
        elif kind == "page" and "page_id" in entry:
            entry["cite_id"] = page_n.get(str(entry["page_id"]).lower())
        out.append(entry)
    return out


#: Private alias: ``persist_answer``'s ``renumber_selected`` flag shadows the function inside its body.
_renumber_selected = renumber_selected


def persist_answer(
    conn: Any,
    *,
    trace_id: UUID,
    markdown: str,
    composer_version: str,
    post_check: dict,
    answer_language: str,
    tensions_rendered: list[UUID] | None = None,
    answer_timings: dict[str, Any] | None = None,
    citations: list[dict[str, Any]] | None = None,
    renumber_selected: bool = False,
) -> UUID:
    """INSERT km.answers and set retrieval_traces.answer_id in the caller's transaction.

    Both writes ride the same transaction (M29 / Global constraint 6): the answer row
    and its trace link commit or roll back together. A bogus ``trace_id`` raises the
    FK IntegrityError from the INSERT.

    ``tensions_rendered`` (Wave-5 Task 13) is the set of user-visible tension ids surfaced
    as callouts in the persisted answer (empty on the point path). ``answer_timings`` — when
    supplied — records the NFR-4 measurement (``first_token_ms`` / ``completion_ms``) into the
    trace's ``stages.answer_timings`` jsonb (for Task 15's latency table), merged in the SAME
    ``answer_id`` UPDATE so it stays inside the single answer+trace transaction.

    ``citations`` (session 138 lane L-B, B1, migration 0062) — the DELIVERED citation list, exactly the ``final``
    frame's ``citations`` (``km.retrieval.citations.cite_payload`` per block, delivered numbering). ``None`` writes
    SQL NULL (a caller that delivered no list); GET /traces/{id} then falls back to reconstruction.

    ``renumber_selected`` (OI-779 item T, session 145; only ``run_ask`` passes True): when True and ``citations`` is
    not None, the trace's ``selected`` is read (``FOR UPDATE``) and rewritten through :func:`renumber_selected` in the
    SAME UPDATE that sets ``answer_id``, so each row's ``cite_id`` is the delivered ``[n]`` of the persisted markdown.
    A ``selected`` that is not a JSON array is left as it is. Default False: today's writes, byte for byte (a
    conversation turn numbers its rows itself, ``km.conversation.store.assign_numbers``).
    """
    tr_literal = "{" + ",".join(str(u) for u in (tensions_rendered or [])) + "}"
    answer_id: UUID = conn.execute(
        text(
            "INSERT INTO km.answers"
            " (trace_id, markdown, composer_version, post_check, answer_language,"
            " tensions_rendered, citations)"
            " VALUES (:t, :md, :cv, CAST(:pc AS jsonb), :al, CAST(:tr AS uuid[]),"
            " CAST(:ci AS jsonb))"
            " RETURNING answer_id"
        ),
        {
            "t": trace_id,
            "md": markdown,
            "cv": composer_version,
            "pc": json.dumps(post_check, ensure_ascii=False),
            "al": answer_language,
            "tr": tr_literal,
            "ci": json.dumps(citations, ensure_ascii=False) if citations is not None else None,
        },
    ).scalar_one()
    new_selected: list[dict[str, Any]] | None = None
    if renumber_selected and citations is not None:
        current = conn.execute(
            text("SELECT selected FROM km.retrieval_traces WHERE trace_id = :t FOR UPDATE"),
            {"t": trace_id},
        ).scalar_one_or_none()
        if isinstance(current, list):
            new_selected = _renumber_selected(current, citations)
    sets = " SET answer_id = :a"
    params: dict[str, Any] = {"a": answer_id, "t": trace_id}
    if answer_timings is not None:
        sets += ", stages = COALESCE(stages, '{}'::jsonb) || CAST(:st AS jsonb)"
        params["st"] = json.dumps({"answer_timings": answer_timings}, ensure_ascii=False)
    if new_selected is not None:
        sets += ", selected = CAST(:sel AS jsonb)"
        params["sel"] = json.dumps(new_selected, ensure_ascii=False)
    updated = conn.execute(
        text("UPDATE km.retrieval_traces" + sets + " WHERE trace_id = :t"), params
    ).rowcount
    if updated != 1:  # unreachable if the FK insert succeeded; guard against races
        raise RuntimeError(f"retrieval_traces.answer_id link updated {updated} rows for {trace_id}")
    return answer_id
