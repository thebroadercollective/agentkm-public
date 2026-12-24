"""THE HAND-OVER ROWS, CONSUMED (lane L3b; DESIGN-KG r1.6 1.5.2; the review of r1.5, text 5.6, L-6): the G-NAMESAKE and
G-HARDID pairs that resolve and relate (lane L2) wrote to km.link_candidates when they did NOT join by code.

They are lane L2's rows and stay as written. What moved since is the STORE: a side may have been merged into another row
(then its survivor is the thing to decide about), may have become a holder, or may have got another language from
admission, and with it another cell. This read gives each pair as it stands NOW, so that the `link` stage decides about
whole entities and never about a row merged away. A G-HARDID pair across cells comes out under its CROSS cell: decided in
'latn_cyrl', logged in a shadow cell, and counted where no cell exists (V-CELL)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, replace

from sqlalchemy import Connection, text

from km.graph.contract.rows import Evidence
from km.graph.contract.vocab import HANDOVER_GENERATORS

__all__ = ["HandedOver", "handed_over"]


@dataclass(frozen=True)
class HandedOver:
    """One hand-over row with each side followed to the row that stands today. The evidence is lane L2's, unchanged."""

    candidate_id: int
    generator: str
    a: uuid.UUID
    b: uuid.UUID
    evidence: Evidence
    score: float | None

    def united(self, o: HandedOver) -> HandedOver:
        """The same pair handed over twice: one row over both evidences."""
        x, y = self.evidence, o.evidence
        evidence = Evidence(
            chunk_ids=tuple(sorted({*x.chunk_ids, *y.chunk_ids}, key=str)),
            claim_ids=tuple(sorted({*x.claim_ids, *y.claim_ids})),
            mention_keys=tuple(
                sorted({*x.mention_keys, *y.mention_keys}, key=lambda m: (str(m[0]), m[1]))
            ),
            extra={**y.extra, **x.extra},
        )
        return replace(
            self,
            evidence=evidence,
            score=max((s for s in (self.score, o.score) if s is not None), default=None),
        )


_HANDED_OVER_SQL = text(
    "WITH RECURSIVE live AS ("
    # every row merged, over any number of steps, into one of the document's: a hand-over may name it
    "SELECT CAST(u.id AS uuid) AS entity_id FROM unnest(CAST(:ids AS uuid[])) AS u(id)"
    " UNION SELECT e.entity_id FROM km.entities e JOIN live ON e.merged_into = live.entity_id),"
    " mine AS (SELECT c.candidate_id, c.generator, c.entity_a, c.entity_b, c.evidence, c.score"
    " FROM km.link_candidates c WHERE c.generator = ANY(CAST(:generators AS text[]))"
    " AND (c.entity_a IN (SELECT entity_id FROM live) OR c.entity_b IN (SELECT entity_id FROM live))),"
    " step AS (SELECT m.candidate_id, s.side, s.entity_id FROM mine m"
    " CROSS JOIN LATERAL (VALUES ('a', m.entity_a), ('b', m.entity_b)) AS s(side, entity_id)"
    " UNION SELECT step.candidate_id, step.side, e.merged_into FROM step JOIN km.entities e USING (entity_id)"
    " WHERE e.merged_into IS NOT NULL),"
    " now AS (SELECT step.* FROM step JOIN km.entities e USING (entity_id) WHERE e.merged_into IS NULL)"
    " SELECT m.candidate_id, m.generator, a.entity_id AS a, b.entity_id AS b, m.evidence, m.score FROM mine m"
    " JOIN now a ON a.candidate_id = m.candidate_id AND a.side = 'a'"
    " JOIN now b ON b.candidate_id = m.candidate_id AND b.side = 'b' ORDER BY m.candidate_id"
)


def _evidence(raw: dict) -> Evidence:
    return Evidence(
        chunk_ids=tuple(uuid.UUID(c) for c in raw.get("chunk_ids", ())),
        claim_ids=tuple(raw.get("claim_ids", ())),
        mention_keys=tuple((uuid.UUID(c), s) for c, s in raw.get("mention_keys", ())),
        extra=dict(raw.get("extra") or {}),
    )


def handed_over(conn: Connection, entity_ids: Iterable[uuid.UUID]) -> list[HandedOver]:
    """The hand-over pairs with a side among ``entity_ids`` or among the rows merged into one of them. Reads only."""
    ids = sorted(set(entity_ids), key=str)
    if not ids:
        return []
    rows = conn.execute(_HANDED_OVER_SQL, {"ids": ids, "generators": list(HANDOVER_GENERATORS)})
    return [
        HandedOver(r.candidate_id, r.generator, r.a, r.b, _evidence(r.evidence), r.score)
        for r in rows
    ]
