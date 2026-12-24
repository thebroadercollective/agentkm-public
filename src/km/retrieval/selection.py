"""Document-first, entity-aware selection (session 111 lane r4; redesign row 4, RD REDESIGN-PLAN rev 3 C.7 / D.2).

DARK. Owner ruling R-110-12 (tiered breadth): every relevant document the search reached gets at least one passage
before any document gets a second; the fixed ``rerank_keep_top`` head cap is replaced by a budget-driven ceiling. Nothing in
the /ask path calls this module unless ``[retrieval.redesign] selection_mode = "document_first"`` (km.toml-only: the
``retrieval.redesign.`` prefix is in ``config.ADMIN_EDITABLE_EXCLUDE_PREFIXES``).

Pure functions only — no DB, no model, no config beyond the three key readers — so the offline gate replays the SAME
code over frozen pools.

* :func:`diversify_selection` is PORTED from the unmerged s109/div branch (@c12dcaee4, ``hybrid.diversify_selection``)
  with its contract unchanged: a per-document cap with backfill over the ``>= tau`` list, returned IN RERANK ORDER.
  The ``[retrieval].per_doc_cap`` key that drove it on s109/div is NOT introduced (RD C.7).
* :func:`admission_order` generalises it: (1) per-ENTITY reservations — each reserving entity's best-reranked eligible
  chunk, at most ``max_reserved``; (2) the first chunk of every document in rerank order; (3) the rest in rerank order
  (= cap 1 + backfill). Nothing below ``tau`` is ever admitted.
* :func:`select_document_first` admits the first ``ceiling`` chunks of the admission order and returns them IN RERANK
  ORDER (presentation never reorders — s109 Fable r1 MAJOR-2), so a selection whose admitted set equals the pre-lever
  one is returned object-for-object identical.
* :func:`drop_order` is the DOCUMENT-AWARE trim order handed to the composer's budget fit: reverse admission order, so
  every non-first passage is dropped before any document's first, and a reserved entity's chunk goes last.

The no-removal bound: a document whose first eligible chunk has rerank rank ``r <= keep_top`` is admitted at position
``<= reserved + r``; so with ``ceiling >= keep_top + max_reserved`` no document of the pre-lever selection is removed
(:func:`selection_max_passages` refuses a smaller ceiling). CHUNK-level non-harm is NOT guaranteed: when a pool holds
more than ``ceiling - keep_top`` documents, first passages can push out a pre-lever SECOND passage (RD D.2 by design).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from km.common.config import ConfigError, cfg_value
from km.retrieval.types import RerankedCandidate

if TYPE_CHECKING:  # pragma: no cover
    from km.retrieval.kg_arm import KgArmResult

_PREFIX = "retrieval.redesign."
SELECTION_MODE_KEY = _PREFIX + "selection_mode"
MAX_PASSAGES_KEY = _PREFIX + "selection_max_passages"
RESERVATIONS_MAX_KEY = _PREFIX + "entity_reservations_max"

MODE_RERANK_HEAD = "rerank_head"
MODE_DOCUMENT_FIRST = "document_first"
SELECTION_MODES = frozenset({MODE_RERANK_HEAD, MODE_DOCUMENT_FIRST})

#: Lane r4 probe p03 (eval/reports/session-111/lanes/r4/probes/p03_budget_fit.log, fit_count_80pct_at_p50_p75_p90
#: [73, 38, 29]): passages of the p75 selected-population size that fit 80 % of the point budget. A cost / output-length
#: bound — the composer's BUDGET is what binds; tuned at Wave 9 (report-only until then).
DEFAULT_MAX_PASSAGES = 38
#: A pre-registered constant (lane r4 PLAN row 1), not a measured value.
DEFAULT_RESERVATIONS_MAX = 8


def _int_key(cfg: dict, key: str, default: int, *, minimum: int) -> int:
    raw = cfg_value(cfg, key, default)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < minimum:
        raise ConfigError(f"{key}={raw!r} — must be an integer >= {minimum}")
    return raw


def selection_mode(cfg: dict) -> str:
    """The configured selection mode; ABSENT == ``rerank_head`` (today's cutoff). An unknown value fails loud."""
    mode = cfg_value(cfg, SELECTION_MODE_KEY, MODE_RERANK_HEAD)
    if not isinstance(mode, str) or mode not in SELECTION_MODES:
        raise ConfigError(
            f"{SELECTION_MODE_KEY}={mode!r} — must be one of {sorted(SELECTION_MODES)}"
        )
    return mode


def entity_reservations_max(cfg: dict) -> int:
    """At most this many entity reservations per question (0 disables them)."""
    return _int_key(cfg, RESERVATIONS_MAX_KEY, DEFAULT_RESERVATIONS_MAX, minimum=0)


def selection_max_passages(cfg: dict) -> int:
    """The document-first ceiling. Refused unless ``>= rerank_keep_top + entity_reservations_max`` — the bound under
    which no document of the pre-lever selection can be removed (module docstring)."""
    ceiling = _int_key(cfg, MAX_PASSAGES_KEY, DEFAULT_MAX_PASSAGES, minimum=1)
    keep_top = int(cfg_value(cfg, "retrieval.rerank_keep_top"))
    reserved = entity_reservations_max(cfg)
    if ceiling < keep_top + reserved:
        raise ConfigError(
            f"{MAX_PASSAGES_KEY}={ceiling} is below retrieval.rerank_keep_top ({keep_top}) + "
            f"{RESERVATIONS_MAX_KEY} ({reserved}): document-first selection could then REMOVE a document today's "
            "selection shows"
        )
    return ceiling


def diversify_selection(
    reranked: Sequence[RerankedCandidate],
    *,
    tau: float,
    keep_top: int,
    cap: int,
    doc_of: Mapping[UUID, UUID],
) -> tuple[list[RerankedCandidate], list[UUID]]:
    """The per-document cap WITH backfill over the >= tau candidates (ported from s109/div @c12dcaee4, unchanged).

    Walk the >= tau candidates in rerank order admitting at most ``cap`` chunks per document until ``keep_top``
    are admitted; if slots remain, re-admit the skipped chunks in rerank order. The admitted set is RETURNED IN
    RERANK ORDER (a filter of the >= tau list, never an append), so a tau-bound selection is returned identical,
    nothing below tau enters, the selection never shrinks, and no pre-lever document is removed.

    Returns ``(selected, displaced)`` — ``displaced`` lists, in rerank order, the pre-lever selection's chunk ids
    the cap pushed out. ``cap`` must be >= 1. A chunk missing from ``doc_of`` raises ``KeyError``.
    """
    if cap < 1:
        raise ValueError(f"diversify_selection needs cap >= 1, got {cap}")
    eligible = [r for r in reranked if r.rerank_score >= tau]
    control = eligible[:keep_top]
    admitted: set[UUID] = set()
    per_doc: Counter[UUID] = Counter()
    skipped: list[RerankedCandidate] = []
    for r in eligible:
        if len(admitted) >= keep_top:
            break
        d = doc_of[r.chunk_id]
        if per_doc[d] < cap:
            per_doc[d] += 1
            admitted.add(r.chunk_id)
        else:
            skipped.append(r)
    for r in skipped:
        if len(admitted) >= keep_top:
            break
        admitted.add(r.chunk_id)
    selected = [r for r in eligible if r.chunk_id in admitted]
    displaced = [r.chunk_id for r in control if r.chunk_id not in admitted]
    return selected, displaced


@dataclass(frozen=True)
class Admission:
    """The admission order over EVERY eligible chunk, and how each position was earned."""

    order: tuple[UUID, ...]  # every >= tau chunk, in admission order
    reserved: tuple[tuple[UUID, UUID], ...]  # (entity_id, chunk_id) in reservation order
    first_passages: frozenset[
        UUID
    ]  # reserved chunks + each document's first admitted chunk (the floor set F)

    def as_record(self, ceiling: int) -> dict:
        """The trace record — ids only (never titles or text)."""
        return {
            "ceiling": ceiling,
            "admission_order": [str(c) for c in self.order],
            "reserved": [{"entity_id": str(e), "chunk_id": str(c)} for e, c in self.reserved],
        }


def admission_order(
    reranked: Sequence[RerankedCandidate],
    *,
    tau: float,
    doc_of: Mapping[UUID, UUID],
    reservations: Sequence[tuple[UUID, Sequence[UUID]]] = (),
    max_reserved: int = 0,
) -> Admission:
    """Order every ``>= tau`` chunk for admission: entity reservations, then one chunk per document, then the rest.

    ``reranked`` is in rerank order (descending score, the order ``hybrid.run_point_path`` sorts). ``reservations``
    are ``(entity_id, candidate chunk ids)`` in the caller's entity order; each reserves its best-RERANKED eligible
    candidate not yet admitted (a candidate below ``tau`` or outside the pool is ignored — never admitted), up to
    ``max_reserved`` reservations. A reserved chunk gives its document its first passage. ``KeyError`` for an eligible
    chunk missing from ``doc_of`` (composing against an unmapped chunk would hide a provenance defect).
    """
    if max_reserved < 0:
        raise ValueError(f"admission_order needs max_reserved >= 0, got {max_reserved}")
    eligible = [r.chunk_id for r in reranked if r.rerank_score >= tau]
    position = {c: i for i, c in enumerate(eligible)}
    docs = {c: doc_of[c] for c in eligible}
    order: list[UUID] = []
    taken: set[UUID] = set()
    represented: set[UUID] = set()
    reserved: list[tuple[UUID, UUID]] = []
    for entity_id, candidates in reservations:
        if len(reserved) >= max_reserved:
            break
        best = min(
            (c for c in candidates if c in position and c not in taken),
            key=position.__getitem__,
            default=None,
        )
        if best is None:
            continue
        reserved.append((entity_id, best))
        order.append(best)
        taken.add(best)
        represented.add(docs[best])
    first = set(taken)
    for c in eligible:
        if c not in taken and docs[c] not in represented:
            order.append(c)
            taken.add(c)
            first.add(c)
            represented.add(docs[c])
    order.extend(c for c in eligible if c not in taken)
    return Admission(order=tuple(order), reserved=tuple(reserved), first_passages=frozenset(first))


def select_document_first(
    reranked: Sequence[RerankedCandidate],
    *,
    tau: float,
    ceiling: int,
    doc_of: Mapping[UUID, UUID],
    reservations: Sequence[tuple[UUID, Sequence[UUID]]] = (),
    max_reserved: int = 0,
) -> tuple[list[RerankedCandidate], Admission]:
    """The first ``ceiling`` chunks of :func:`admission_order`, RETURNED IN RERANK ORDER (a filter of the >= tau list)."""
    if ceiling < 1:
        raise ValueError(f"select_document_first needs ceiling >= 1, got {ceiling}")
    adm = admission_order(
        reranked, tau=tau, doc_of=doc_of, reservations=reservations, max_reserved=max_reserved
    )
    admitted = set(adm.order[:ceiling])
    return [r for r in reranked if r.rerank_score >= tau and r.chunk_id in admitted], adm


def drop_order(admission: Admission, selected: Sequence[UUID]) -> list[UUID]:
    """The document-aware trim order over ``selected``: REVERSE admission order (first element = dropped first).

    Every non-first passage precedes every first passage, and reserved chunks come last. A selected chunk the
    admission order does not know raises ``ValueError`` (the two lists must describe the same selection).
    """
    sel = set(selected)
    unknown = sel - set(admission.order)
    if unknown:
        raise ValueError(
            f"drop_order: {len(unknown)} selected chunk(s) are not in the admission order"
        )
    return [c for c in reversed(admission.order) if c in sel]


def floor_set(
    mode: str, selected: Sequence[UUID], admission: Admission | None = None
) -> frozenset[UUID]:
    """The chunks a budget trim removes LAST (after claim rows): every document's first passage under
    ``document_first``; the top-reranked chunk alone under ``rerank_head`` (today's floor)."""
    if mode == MODE_DOCUMENT_FIRST:
        if admission is None:
            raise ValueError("floor_set: document_first needs the admission record")
        return frozenset(c for c in selected if c in admission.first_passages)
    if mode == MODE_RERANK_HEAD:
        return frozenset(selected[:1])
    raise ValueError(f"floor_set: unknown mode {mode!r}")


def drop_plan(
    chunk_drop_order: Sequence[UUID], floor: frozenset[UUID], row_ids: Sequence[int]
) -> list[tuple[str, UUID | int]]:
    """The composer-v2 trim sequence below the pages (lane r4 PLAN rev 2, MINOR 4): chunks outside the floor set in
    ``chunk_drop_order``, then claim rows TAIL first, then the floor chunks in ``chunk_drop_order``. Pages are
    trimmed before all of this, as today; the fit keeps its one-block floor."""
    head = [("chunk", c) for c in chunk_drop_order if c not in floor]
    rows = [("row", r) for r in reversed(row_ids)]
    tail = [("chunk", c) for c in chunk_drop_order if c in floor]
    return [*head, *rows, *tail]


@dataclass(frozen=True)
class SelectionInfo:
    """What document-first selection did — carried on ``PointPathResult.selection`` (None when the lever is off)."""

    mode: str
    ceiling: int
    admission: Admission

    def as_record(self) -> dict:
        """``stages.selection`` — ids only."""
        return {"mode": self.mode, **self.admission.as_record(self.ceiling)}


def kg_reservations(kg: KgArmResult | None) -> list[tuple[UUID, list[UUID]]]:
    """Lane r3's knowledge-graph arm -> entity reservations: every ADMITTED entity (``KgArmResult.admitted``, in the
    arm's ``matches`` order) with the chunks its hits reached (``KgArmResult.hits``, in hit order — the hits of the
    arm's SELECTED candidates only). ``None`` (the arm did not run: ``pool_quota_kg = 0``) -> no reservations. At
    selection time the router has not run yet, so this is the ONLY entity -> chunk evidence available."""
    if kg is None:
        return []
    out: list[tuple[UUID, list[UUID]]] = []
    for m in kg.admitted:
        chunks = [h.chunk_id for h in kg.hits if h.entity_id == m.entity_id]
        out.append((m.entity_id, chunks))
    return out


def resolve_row4_levers(cfg: dict) -> dict:
    """Resolve EVERY redesign-row-4 lever once (km-api boot and each /ask): a bad value raises ConfigError here,
    never inside a best-effort path that would swallow it (the synthesis context degrades on any exception)."""
    from km.retrieval.claim_table import claim_table_max_rows, claim_table_mode
    from km.retrieval.coverage import coverage_line_enabled
    from km.retrieval.tier3 import tier3_levers

    mode = selection_mode(cfg)
    out: dict = {
        "selection_mode": mode,
        "claim_table_mode": claim_table_mode(cfg),
        "claim_table_max_rows": claim_table_max_rows(cfg),
        "coverage_line": coverage_line_enabled(cfg),
        "entity_reservations_max": entity_reservations_max(cfg),
        # session 136 lane g3 (R-110-12 tier 3, ON since R-136-99): the map-reduce mode and, when on, its bounds
        **tier3_levers(cfg),
    }
    if mode == MODE_DOCUMENT_FIRST:
        out["selection_max_passages"] = selection_max_passages(cfg)
    return out
