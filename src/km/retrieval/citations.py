"""Delivered citations and answer status for the stored answer (session 138 lane L-B, B1; plan PLAN-UI-r1 §6 B1 + r2
fold B-1; addendum D-IMPL-394).

Three things a READER of a stored answer needs and the answer row did not carry before migration 0062:

* :func:`cite_payload` — the ONE serializer of a delivered citation (moved here from ``km.api.ask._cite_payload``, which
  stays as an alias): the ``final`` SSE frame's ``citations`` and the persisted ``km.answers.citations`` are built by
  the same function, so a re-rendered answer resolves ``[n]`` to exactly the source the user saw.
* :func:`answer_status` — the terminal status (``confirmed | replaced | appended | flagged``), DERIVED from
  ``post_check`` by the precedence ``run_ask`` applies (``flagged > appended > replaced > confirmed``). It is exact for
  every branch of ``_compose_point`` / ``_compose_synthesis`` and the template branches (pinned by
  tests/unit/retrieval/test_answer_citations.py against run_ask's own outcomes), so no status column is needed and
  every pre-0062 answer has one too.
* :func:`reconstruct_citations` — for a pre-0062 answer (``citations`` NULL), the delivered list rebuilt ONLY where
  the delivered numbering is provable from the trace (review B-1): no context trim (the trim record keeps COUNTS, not
  which blocks survived), no shipped tier-3 digest (digests are not in ``selected``), no claim-table row (those live
  in post_check, not ``selected``). Pages-first numbering (synthesis) = the trace's page entries in order (synth.pages
  then scaffold pages — the order ``run_ask`` fuses them), then the chunk rows in ``selected`` order; point path = the
  chunk rows 1..C. Anything else is ``not_reconstructible`` — never a guess.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import text

from km.retrieval.composer import CiteBlock, CiteBlockV2, build_blocks

__all__ = [
    "CITATIONS_PERSISTED",
    "CITATIONS_RECONSTRUCTED",
    "CITATIONS_NOT_RECONSTRUCTIBLE",
    "cite_payload",
    "answer_status",
    "reconstruct_citations",
]

CITATIONS_PERSISTED = "persisted"
CITATIONS_RECONSTRUCTED = "reconstructed"
CITATIONS_NOT_RECONSTRUCTIBLE = "not_reconstructible"


def cite_payload(b: CiteBlock | CiteBlockV2) -> dict:
    """Serialize one delivered citation.

    The synthesis path ships fused ``CiteBlockV2`` blocks (pages numbered 1..P then chunks
    P+1..P+C — the SAME numbering as the persisted markdown's ``[n]`` markers), so the wire
    citation shape branches on the block kind (T13-DA major 1): a page cite resolves via
    ``ref_id`` (its ``page_id``), a v2 chunk cite via ``ref_id`` (its ``chunk_id``). The
    point-only path keeps the Wave-3b ``CiteBlock`` shape with full viewer offsets.
    """
    if isinstance(b, CiteBlockV2) and b.kind == "claim_row":
        # Session 111 lane r4 (DARK — the claim-table tier): a fact-table row cites its primary claim's EXACT raw span
        # (ref_id = the chunk holding it, canonical offsets) and carries its advisory flag. The client rail renders it
        # through GET /chunks/{ref_id}/view?span_start=&span_end= — the chunk citation's own route, with the highlight
        # moved onto the claim's span (frontend/src/components/CitationRail.tsx, session 112 lane L-FE, OI-509).
        return {
            "cite_id": b.cite_id,
            "kind": b.kind,
            "ref_id": str(b.ref_id),
            "title": b.title,
            "page_kind": None,
            "source_type": None,
            "language": None,
            "page": None,
            "visual": False,
            "claim_id": b.claim_id,
            "doc_id": str(b.doc_id) if b.doc_id is not None else None,
            "char_start": b.char_start,
            "char_end": b.char_end,
            "advisory": b.advisory,
            "supporting_documents": b.supporting_documents,
            # Session 112 lane L-FE (OI-509): the row's fact, rendered by the CitationRail as
            # "entity · attribute = value" beside the claim's highlighted raw span.
            "entity": b.entity,
            "attribute": b.attribute,
            "value": b.value,
        }
    if isinstance(b, CiteBlockV2):
        out = {
            "cite_id": b.cite_id,
            "kind": b.kind,  # 'page' | 'chunk'
            "ref_id": str(b.ref_id),  # page_id (kind='page') | chunk_id (kind='chunk')
            "title": b.title,
            "page_kind": b.page_kind,  # entity|topic on page blocks; None on chunks
            "source_type": b.source_type,
            "language": b.language,
            "page": b.page,
            "visual": b.visual,
        }
        if b.kind == "page":
            # Session 138 lane L-FIX (backend review MINOR-4): the revision the composer saw, forward-only (None on a
            # reconstructed answer: the trace never recorded it). The verifier reads this revision when present.
            out["rev"] = b.rev
        return out
    return {
        "cite_id": b.cite_id,
        "chunk_id": str(b.chunk_id),
        "doc_id": str(b.doc_id),
        "doc_title": b.doc_title,
        "page": b.page,
        "char_start": b.char_start,
        "char_end": b.char_end,
        "visual": b.visual,
    }


def answer_status(post_check: Mapping[str, Any] | None) -> str:
    """The terminal status ``run_ask`` returned, derived from the persisted ``post_check``.

    Precedence ``flagged > appended > replaced > confirmed`` exactly as ``_compose_point`` / ``_compose_synthesis``
    decide it: flagged = the final citation check failed or the answer asserts nothing (point: ``ok`` is the combined
    verdict; synthesis: ``citation_ok`` + ``zero_assertion``); appended = a tension callout was mechanically appended
    (``tension_ok`` false) or the synthesis tension-only branch composed nothing (``attempts`` 0); replaced = the
    regeneration shipped (``attempts`` 2); the empty-selection template is confirmed. A missing record reads
    confirmed (nothing says otherwise)."""
    pc = post_check or {}
    if pc.get("empty_selection"):
        return "confirmed"
    if pc.get("synthesis"):
        failed = pc.get("citation_ok") is False or bool(pc.get("zero_assertion"))
    else:
        failed = pc.get("ok") is False
    if failed:
        return "flagged"
    if pc.get("tension_ok") is False or (pc.get("synthesis") and pc.get("attempts") == 0):
        return "appended"
    if pc.get("attempts") == 2:
        return "replaced"
    return "confirmed"


def _not_reconstructible_reason(post_check: Mapping[str, Any]) -> str | None:
    """Why the delivered list cannot be proven from the trace, or None when it can."""
    if "context_trim" in post_check:
        return "context_trim"
    tier3 = post_check.get("tier3")
    # Session 138 lane L-FIX (backend review MINOR-5): a triggered record whose shipped list is MISSING is unknown, never
    # "nothing shipped" — refuse (only an explicit empty list proves no digest went out).
    if isinstance(tier3, Mapping) and tier3.get("triggered") and tier3.get("shipped_digests", True):
        return "tier3_digests"
    ct = post_check.get("claim_table")
    if isinstance(ct, Mapping) and ct.get(
        "shipped", True
    ):  # MINOR-5: a record with no shipped list -> refuse
        return "claim_rows"
    return None


def reconstruct_citations(
    conn: Any,
    *,
    router: Mapping[str, Any],
    selected: Sequence[Mapping[str, Any]],
    post_check: Mapping[str, Any] | None,
) -> tuple[list[dict] | None, str]:
    """``(citations, reason)`` for a pre-0062 answer: the delivered list in delivered numbering, or
    ``(None, "not_reconstructible")``. Read-only; the caller's connection."""
    pc = post_check or {}
    if pc.get("empty_selection"):
        return [], CITATIONS_RECONSTRUCTED
    if _not_reconstructible_reason(pc) is not None:
        return None, CITATIONS_NOT_RECONSTRUCTIBLE
    chunk_ids: list[UUID] = []
    page_entries: list[Mapping[str, Any]] = []
    for s in selected:
        kind = s.get("kind")
        if kind is None and "chunk_id" in s:
            chunk_ids.append(UUID(str(s["chunk_id"])))
        elif kind == "page":
            page_entries.append(s)
    # The synthesis branch shipped pages-first CiteBlockV2s; the point branch (incl. a synthesis overflow that fell
    # back to the point composer) shipped the plain chunk blocks.
    synthesis = bool(pc.get("synthesis")) and not pc.get("synthesis_context_overflow")
    if (
        router.get("path") == "point+synthesis"
        and not synthesis
        and not pc.get("synthesis_context_overflow")
    ):
        # A synthesis-path trace whose answer carries no synthesis record: a shape this reader does not know.
        return None, CITATIONS_NOT_RECONSTRUCTIBLE
    try:
        blocks = build_blocks(conn, chunk_ids)
    except LookupError:  # a chunk the store no longer holds (a reset since): never guess
        return None, CITATIONS_NOT_RECONSTRUCTIBLE
    if not synthesis:
        return [cite_payload(b) for b in blocks], CITATIONS_RECONSTRUCTED
    page_ids = [UUID(str(p["page_id"])) for p in page_entries]
    kinds: dict[UUID, str] = {}
    if page_ids:
        rows = conn.execute(
            text("SELECT page_id, kind FROM km.pages WHERE page_id = ANY(:ids)"), {"ids": page_ids}
        ).all()
        kinds = {r.page_id: r.kind for r in rows}
        if set(kinds) != set(page_ids):
            return None, CITATIONS_NOT_RECONSTRUCTIBLE
    out: list[dict] = []
    n = 0
    for pid, entry in zip(page_ids, page_entries, strict=True):
        n += 1
        out.append(
            cite_payload(
                CiteBlockV2(
                    cite_id=n,
                    kind="page",
                    ref_id=pid,
                    title=str(entry.get("title", "")),
                    text="",
                    page_kind=kinds[pid],
                )
            )
        )
    for b in blocks:
        n += 1
        out.append(
            cite_payload(
                CiteBlockV2(
                    cite_id=n,
                    kind="chunk",
                    ref_id=b.chunk_id,
                    title=b.doc_title,
                    text="",
                    source_type=b.source_type,
                    language=b.language,
                    page=b.page,
                    visual=b.visual,
                )
            )
        )
    return out, CITATIONS_RECONSTRUCTED
