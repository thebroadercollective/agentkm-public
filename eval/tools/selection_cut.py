"""The selection cut an eval reader must apply — MODE-AWARE (session 112 lane KT; redesign row 4 flip precondition).

Redesign row 4 (session 111 lane r4/r4b, DARK) replaces today's cut ``eligible[:rerank_keep_top]`` with document-first
selection when ``[retrieval.redesign] selection_mode = "document_first"``. Under that lever the trace's
``stages.cutoff.keep_top`` records the document-first CEILING (``ask.py`` build call: ``keep_top =
result.selection.ceiling``), which is NOT a head cap: selection admits one passage per document before any second, so
``eligible[:keep_top]`` is not what was selected. Every eval reader that re-derived "today's cut" from ``keep_top``
(the six listed at ``eval/reports/session-111/lanes/r4/gates-r4b/references.txt:217-226``) reads through this module
instead:

* :func:`cut_of_stages` / :func:`selected_of_stages` — a persisted TRACE: the selection is read from
  ``stages.selection`` (the ceiling + the admission order) when present; a trace without it (every lever-off trace,
  and every trace that predates row 4) falls back to ``stages.cutoff.keep_top`` exactly as the readers did before.
* :func:`selected_at` — an in-memory :class:`~km.retrieval.types.PointPathResult` swept over a tau grid: lever off
  = filter-then-cap (today's expression, unchanged); lever on = the SAME ``km.retrieval.selection`` code the point
  path ran, over the result's own pool, document map and knowledge-graph reservations — and at the applied tau the
  replay is CHECKED against ``result.selected`` (a mismatch raises; never a silent divergence).
* :func:`refuse_document_first` — a reader that re-implements the rerank leg without a point-path result (so has no
  document map or reservations to replay) refuses under the lever instead of silently modelling today's cut.

Pure: no DB, no model; ``km`` is imported only where a point-path result is replayed.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from km.retrieval.types import PointPathResult, RerankedCandidate

__all__ = [
    "MODE_DOCUMENT_FIRST",
    "MODE_RERANK_HEAD",
    "SelectionReplayError",
    "TraceCut",
    "config_selection_mode",
    "cut_of_result",
    "cut_of_stages",
    "refuse_document_first",
    "selected_at",
    "selected_of_stages",
]

#: Mirrors ``km.retrieval.selection`` (pinned equal by test) — kept literal so trace readers need no ``km`` import.
MODE_RERANK_HEAD = "rerank_head"
MODE_DOCUMENT_FIRST = "document_first"


class SelectionReplayError(RuntimeError):
    """The document-first replay of a point-path result does not reproduce the selection it ran."""


@dataclass(frozen=True)
class TraceCut:
    """What cut a trace (or result) was selected under.

    ``keep_top`` is the rerank-head CAP (today's cut) and is ``None`` under document-first selection, where
    ``ceiling`` carries the document-first ceiling instead (never both). A pre-row-4 / lever-off trace with a null
    ``cutoff.keep_top`` reads ``keep_top = None`` exactly as before (no cap)."""

    mode: str
    keep_top: int | None
    ceiling: int | None
    admitted: frozenset[str] | None = (
        None  # document-first only: the chunk ids the ceiling admitted
    )


def cut_of_stages(stages: dict[str, Any]) -> TraceCut:
    """The cut of one persisted trace's ``stages`` — ``stages.selection`` when present, else ``cutoff.keep_top``."""
    selection = stages.get("selection")
    if selection:
        ceiling = int(selection["ceiling"])
        order = [str(c) for c in selection.get("admission_order") or []]
        return TraceCut(
            mode=str(selection.get("mode") or MODE_DOCUMENT_FIRST),
            keep_top=None,
            ceiling=ceiling,
            admitted=frozenset(order[:ceiling]),
        )
    raw = (stages.get("cutoff") or {}).get("keep_top")
    return TraceCut(
        mode=MODE_RERANK_HEAD, keep_top=int(raw) if raw is not None else None, ceiling=None
    )


def selected_of_stages(stages: dict[str, Any], above: Sequence[str]) -> list[str]:
    """The selected chunk ids of a trace, given its ``>= tau`` chunk ids ``above`` in rerank order.

    Lever off: ``above[:keep_top]`` (``above`` itself when ``keep_top`` is null) — the pre-row-4 expression, byte
    for byte. Document-first: the members of ``above`` the ceiling admitted (``admission_order[:ceiling]``),
    in rerank order — the point path's own selection (``selection.select_document_first``)."""
    cut = cut_of_stages(stages)
    if cut.admitted is not None:
        return [c for c in above if c in cut.admitted]
    return list(above[: cut.keep_top]) if cut.keep_top is not None else list(above)


def cut_of_result(result: PointPathResult, *, keep_top: int) -> TraceCut:
    """The cut an in-memory point-path result ran under (``keep_top`` = the configured ``rerank_keep_top``)."""
    selection = getattr(result, "selection", None)
    if selection is not None:
        return TraceCut(mode=selection.mode, keep_top=None, ceiling=int(selection.ceiling))
    return TraceCut(mode=MODE_RERANK_HEAD, keep_top=keep_top, ceiling=None)


def selected_at(
    result: PointPathResult, tau: float, *, keep_top: int, max_reserved: int
) -> list[RerankedCandidate]:
    """The selection ``result``'s pool would yield at ``tau`` under the mode the result RAN under.

    Lever off: ``[r for r in reranked if r.rerank_score >= tau][:keep_top]`` (the tau probe's expression, unchanged).
    Document-first: ``km.retrieval.selection.select_document_first`` over the same pool with the result's ceiling,
    its ``pool_docs`` document map and its knowledge-graph reservations (``kg_reservations(result.kg)``) —
    ``max_reserved`` is the configured ``entity_reservations_max``. At the applied ``result.tau`` the replay must
    equal ``result.selected``; otherwise :class:`SelectionReplayError` (a replay that cannot reproduce the live
    selection must not be swept)."""
    selection = getattr(result, "selection", None)
    if selection is None:
        return [r for r in result.reranked if r.rerank_score >= tau][:keep_top]
    from km.retrieval.selection import kg_reservations, select_document_first

    pool_docs = getattr(result, "pool_docs", None)
    if pool_docs is None:
        raise SelectionReplayError(
            "document-first result without pool_docs: the chunk -> document map is needed to replay it"
        )
    doc_of = {c: d for c, (d, _t) in pool_docs.items()}
    reservations = kg_reservations(getattr(result, "kg", None))

    def run(t: float) -> list[RerankedCandidate]:
        sel, _adm = select_document_first(
            result.reranked,
            tau=t,
            ceiling=int(selection.ceiling),
            doc_of=doc_of,
            reservations=reservations,
            max_reserved=max_reserved,
        )
        return sel

    if result.tau is not None:
        live = [r.chunk_id for r in result.selected]
        again = [r.chunk_id for r in run(float(result.tau))]
        if again != live:
            raise SelectionReplayError(
                f"document-first replay at the applied tau {result.tau} selected {len(again)} chunk(s), the point "
                f"path selected {len(live)} — max_reserved={max_reserved} or the pool map differs from the run"
            )
    return run(tau)


def config_selection_mode(cfg: dict) -> str:
    """The configured ``[retrieval.redesign] selection_mode`` (absent = ``rerank_head``; unknown values fail loud)."""
    from km.retrieval.selection import selection_mode

    return selection_mode(cfg)


def refuse_document_first(cfg: dict, *, tool: str) -> None:
    """Raise ``SystemExit`` when document-first selection is configured: ``tool`` models today's rerank-head cut."""
    mode = config_selection_mode(cfg)
    if mode == MODE_DOCUMENT_FIRST:
        raise SystemExit(
            f"REFUSED: {tool} recomputes today's rerank_keep_top cut, but [retrieval.redesign] selection_mode = "
            f"{mode!r} — its selected-set readings would not be the live selection. Measure through the point path "
            "(oi194_tau_probe / the live km-eval adapters) or unset the lever."
        )
