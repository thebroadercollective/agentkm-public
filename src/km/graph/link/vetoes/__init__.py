"""Lane L3b's code vetoes (DESIGN-KG r1.6 1.5.4): HARD COUNTER-EVIDENCE, a merge refused by code, checked by the decision
plane (lane L3a) before any model call and again inside the apply transaction.

:func:`run_vetoes` is THE ONE CALL (km.graph.contract.link.VetoRun). The rules themselves are pure functions of stored
rows: :mod:`km.graph.link.vetoes.rules` (``RULES``), with their rows read by :mod:`km.graph.link.vetoes.stored`.

THE CORPUS PLANE ONLY (R-147-80; CONTRACT-K3 2.2): on a personal store the call REFUSES before any statement. An answer
of ``None`` there would read as "nothing speaks against the merge"."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Final

from sqlalchemy import Connection

from km.graph.contract.levers import GraphLevers
from km.graph.contract.link import VETO_ORDER, LinkPair, VetoHit
from km.graph.link.vetoes.rules import FENCE_RULE, RULES, blocking_hits, speaking_relations
from km.graph.link.vetoes.stored import StoredPair, load_pair, load_pairs, refuse_personal

__all__ = ["VETO_BY_ID", "CodeVeto", "run_vetoes", "run_vetoes_many"]


def _cell_spoke(pair: LinkPair, levers: GraphLevers) -> bool:
    """V-CELL by the contract's own lookup, before any statement."""
    return pair.cell is None or levers.merge_cells[pair.cell].mode == "off"


def _load(conn: Connection, pair: LinkPair) -> StoredPair:
    """The pair's rows, each side under the language the plane decides its cell by (LinkSide.language)."""
    a, b = pair.a, pair.b
    stored = load_pair(conn, a.entity_id, b.entity_id, a.member_keys, b.member_keys)
    return _as_decided(pair, stored)


def _as_decided(pair: LinkPair, stored: StoredPair) -> StoredPair:
    a, b = pair.a, pair.b
    return replace(
        stored,
        a=replace(stored.a, language=a.language),
        b=replace(stored.b, language=b.language),
    )


def _hit(veto: str, rows: StoredPair, levers: GraphLevers) -> VetoHit | None:
    """One rule on loaded rows, as the plane records it: with the rows it rests on."""
    if RULES[veto](rows, levers) is None:
        return None
    if veto in ("v_human", "v_diff"):
        want = veto == "v_human"
        return VetoHit(
            veto,
            tuple(str(h.distinct_id) for h in blocking_hits(rows, levers) if h.by_person is want),
        )
    return VetoHit(veto, tuple(str(r.relation_id) for r in speaking_relations(rows, veto)))


@dataclass(frozen=True)
class CodeVeto:
    """One veto as km.graph.contract.link.Veto has it: it reads its own rows."""

    veto: str

    def __call__(self, conn: Connection, pair: LinkPair, levers: GraphLevers) -> VetoHit | None:
        refuse_personal()
        if self.veto == "v_cell":
            if _cell_spoke(pair, levers):
                return VetoHit("v_cell")
            return VetoHit("v_cell") if RULES[FENCE_RULE](_load(conn, pair), levers) else None
        return _hit(self.veto, _load(conn, pair), levers)


VETO_BY_ID: Final[Mapping[str, CodeVeto]] = MappingProxyType({v: CodeVeto(v) for v in VETO_ORDER})


def run_vetoes(conn: Connection, pair: LinkPair, levers: GraphLevers) -> VetoHit | None:
    """Every veto in km.graph.contract.link.VETO_ORDER over ONE read of the pair's rows; the first hit, or ``None``.

    A pair with no cell, in an off cell, or whose names the fence keeps out of its cell is 'v_cell': nothing is decided
    about it, it is counted. The first two are answered before any statement. Reads only; deterministic."""
    refuse_personal()
    if _cell_spoke(pair, levers):
        return VetoHit("v_cell")
    return _first(_load(conn, pair), levers)


def _first(rows: StoredPair, levers: GraphLevers) -> VetoHit | None:
    if RULES[FENCE_RULE](rows, levers) is not None:
        return VetoHit("v_cell")
    for veto in VETO_ORDER:
        hit = _hit(veto, rows, levers)
        if hit is not None:
            return hit
    return None


def run_vetoes_many(
    conn: Connection, pairs: Sequence[LinkPair], levers: GraphLevers, *, batch: int = 5000
) -> list[VetoHit | None]:
    """:func:`run_vetoes` for each pair, in order, by a fixed number of statements a ``batch`` of pairs
    (:func:`km.graph.link.vetoes.stored.load_pairs`; D-IMPL-443, the OPEN census). The same answers."""
    refuse_personal()
    out: list[VetoHit | None] = [None] * len(pairs)
    asked: list[int] = []
    for i, pair in enumerate(pairs):
        if _cell_spoke(pair, levers):
            out[i] = VetoHit("v_cell")
        else:
            asked.append(i)
    for start in range(0, len(asked), batch):
        part = asked[start : start + batch]
        loaded = load_pairs(
            conn,
            [
                (p.a.entity_id, p.b.entity_id, p.a.member_keys, p.b.member_keys)
                for p in (pairs[i] for i in part)
            ],
        )
        for i, stored in zip(part, loaded, strict=True):
            out[i] = _first(_as_decided(pairs[i], stored), levers)
    return out
