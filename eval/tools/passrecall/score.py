"""Per-pass matched recall: one row per scored chunk of one captured unit, and pooled ratios of those rows.

A row holds COUNTS (facts, facts covered after each pass by each leg of the rule — ``match``), so every aggregate is
a pooled ratio of sums and stays a pure function of the rows under resampling. A scored chunk that production
delivered no payload for (every pass unparseable after its own retries) scores zero and is counted — that is what
the re-ingest would store.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from passrecall import match
from passrecall.pack import PackItem, chunk_class, facts_by_chunk

__all__ = ["ChunkRow", "pool", "rows_to_json", "score_unit"]


@dataclass(frozen=True)
class ChunkRow:
    item_id: str
    replicate: int
    chunk_id: str
    cls: str
    language: str
    n_facts: int
    matched: tuple[
        int, ...
    ]  # index k-1 = facts covered after valid pass k by the ASSERTION leg (r3: wide by island)
    n_assertions: tuple[int, ...]  # index k-1 = distinct assertions sighted by pass k
    valid: bool  # production delivered a payload for the chunk
    matched_islands: tuple[int, ...]  # the same, one SPAN ISLAND per fact (the second leg)
    n_islands: tuple[int, ...]  # index k-1 = span islands claimed by pass k
    matched_narrow: tuple[int, ...]  # the assertion leg with every span covering 2+ anchors removed
    wide_claims: int  # stored claims whose span covers two or more anchors


def score_unit(
    item: PackItem, unit: Mapping[str, Any], *, max_pass: int, theta: float = match.DEFAULT_THETA
) -> list[ChunkRow]:
    """Rows for every SCORED chunk of ``item`` from one text-free unit capture (see ``capture``)."""
    by_chunk = facts_by_chunk(item)
    chunks: Mapping[str, Any] = unit.get("chunks") or {}
    rows: list[ChunkRow] = []
    for cid in item.scored_chunk_ids:
        chunk = item.chunk(cid)
        facts = by_chunk.get(cid, [])
        got: Mapping[str, Any] = chunks.get(cid) or {}
        valid = bool(got.get("valid"))
        records = got.get("claims") or []
        assertions = match.assertions_of(records)
        anchors = [(f.anchor_start, f.anchor_end) for f in facts]
        passes = range(1, max_pass + 1)
        rows.append(
            ChunkRow(
                item_id=item.item_id,
                replicate=int(unit.get("replicate", 1)),
                chunk_id=cid,
                cls=chunk_class(chunk, facts),
                language=item.language,
                n_facts=len(facts),
                matched=tuple(match.curve_wide_by_island(anchors, records, max_pass, theta)),
                n_assertions=tuple(sum(1 for a in assertions if a.first_pass <= k) for k in passes),
                valid=valid,
                matched_islands=tuple(match.curve_islands(anchors, records, max_pass, theta)),
                n_islands=tuple(len(match.islands_of(records, k)) for k in passes),
                matched_narrow=tuple(
                    match.matched_narrow(anchors, records, k, theta) for k in passes
                ),
                wide_claims=sum(
                    1
                    for r in records
                    if match.anchors_covered((int(r["s"]), int(r["e"])), anchors, theta)
                    >= match.WIDE_MIN_ANCHORS
                ),
            )
        )
    return rows


def pool(
    rows: Sequence[ChunkRow],
    *,
    chunk_ids: Collection[str] | None = None,
    cls: str | None = None,
    language: str | None = None,
) -> dict[str, Any]:
    """Pooled counts and recall per pass over the selected rows. Recall is ``None`` where there is no fact."""
    sel = [
        r
        for r in rows
        if (chunk_ids is None or r.chunk_id in chunk_ids)
        and (cls is None or r.cls == cls)
        and (language is None or r.language == language)
    ]
    n_pass = max((len(r.matched) for r in sel), default=0)
    if not sel:
        n_pass = max((len(r.matched) for r in rows), default=0)
    facts = sum(r.n_facts for r in sel)
    got = [sum(r.matched[k] for r in sel) for k in range(n_pass)]
    isl = [sum(r.matched_islands[k] for r in sel) for k in range(n_pass)]
    return {
        "chunks": len(sel),
        "chunks_with_facts": sum(1 for r in sel if r.n_facts),
        "chunks_without_payload": sum(1 for r in sel if not r.valid),
        "facts": facts,
        "matched": got,
        "recall": [(g / facts if facts else None) for g in got],
        "assertions": [sum(r.n_assertions[k] for r in sel) for k in range(n_pass)],
        "matched_islands": isl,
        "recall_islands": [(g / facts if facts else None) for g in isl],
        "islands": [sum(r.n_islands[k] for r in sel) for k in range(n_pass)],
        "matched_narrow": [sum(r.matched_narrow[k] for r in sel) for k in range(n_pass)],
        "wide_claims": sum(r.wide_claims for r in sel),
    }


def rows_to_json(rows: Sequence[ChunkRow]) -> list[dict[str, Any]]:
    return [
        asdict(r)
        | {
            k: list(getattr(r, k))
            for k in ("matched", "n_assertions", "matched_islands", "n_islands", "matched_narrow")
        }
        for r in rows
    ]
