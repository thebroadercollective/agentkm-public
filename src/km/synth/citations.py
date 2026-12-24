"""WHAT A PAGE REVISION CITES, AND WHICH OF IT NO LONGER RESOLVES (K3 lane L6; DESIGN-KG r1.6 1.6 (ii), 1.9 THE PAGE LINE;
W11-DEL r1 A3.7, the DANGLING KEY; PLAN-W11DEL r1 AL-6.2, AL-6.4, AL-6.5; RC-1, owner ruling R-147-77).

ONE check, used at three points so that they can never disagree about what "cites a missing row" means:

* ``commit_regen`` under the page's lock (AL-6.4, THE STALE DRAFT): a draft prepared before a removal and committed
  after it would publish citations of rows that are gone; it is dropped and queued again. EXISTENCE ONLY there
  (``existence_only=True``): the draft was projected from rows that were live and visible at prepare, but a tension's
  pole may sit on a document that is not live (km.synth.project._tension_rows does not read the document), and a
  requeue of such a draft would project it again and spin;
* ``commit_regen``'s non-publishing endings while ``[graph.pages].withdraw_on_nonpublish`` is on (RC-1): a page whose
  CURRENT published revision cites a missing or hidden row comes off;
* the human publish route (AL-6.5): a stored flagged revision that cites a missing row is refused.

A citation is UNRESOLVABLE when (A3.7 (i)-(iii), and DESIGN-KG 1.6 (ii)'s "missing or hidden row"):
  claims     the claim id is not in km.claims (missing), carries a hide reason (hidden, DESIGN-KG 1.7), or its document
             is not active / degraded (not live; A3.7 (iii));
  clusters   the cluster id is not in km.clusters (a ``[[c:]]`` marker of a tombstone);
  relations  the relation id is not in km.relations, or its document is not live.
Narrower than ``pages.lint_spot`` on purpose (A3.7's LIMIT): a superseded fact or a fact on a passage that is no longer
retrievable still RESOLVES here (the row is there and live); the regeneration's own projection drops it.

What a revision cites: its stored ``contributing_claim_ids``, its ``contributing_relation_ids`` (MG-7; NULL on a revision
written before it, "not recorded") and the markers of its markdown (``km.synth.types.CITE_MARKER_RE``; the three kinds
``km.synth.lint`` resolves). Parsing ONE revision's markdown is fine here; the removal's finder over the whole store
reads the two id columns only (AL-6.3, ``km.synth.removal``).

Reads only; ids and counts only, never text (LANE.09).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sqlalchemy import text

from km.graph.contract.fragments import hidden_facts_predicate
from km.synth.types import CITE_MARKER_RE

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.engine import Connection

__all__ = [
    "LIVE_DOCUMENT_STATUSES",
    "Citations",
    "Unresolvable",
    "revision_citations",
    "unresolvable",
]

#: The document statuses whose facts a page may cite (km.synth.project._ACTIVE_STATUSES; A3.7 (iii)).
LIVE_DOCUMENT_STATUSES: tuple[str, ...] = ("active", "degraded")

#: Every cited claim that does not resolve, with why: 'missing' | 'hidden' | 'not_live'.
_CLAIMS_SQL = text(
    "SELECT x.id,"
    " CASE WHEN c.claim_id IS NULL THEN 'missing'"
    f" WHEN {hidden_facts_predicate('c')} THEN 'hidden'"
    " ELSE 'not_live' END AS why"
    " FROM unnest(CAST(:ids AS text[])) AS x(id)"
    " LEFT JOIN km.claims c ON c.claim_id = x.id"
    " LEFT JOIN km.documents d ON d.doc_id = c.doc_id"
    f" WHERE c.claim_id IS NULL OR {hidden_facts_predicate('c')}"
    " OR NOT (d.status::text = ANY(CAST(:live AS text[])))"
    " ORDER BY x.id"
)
#: Every cited claim that is not in km.claims (AL-6.4's existence check).
_MISSING_CLAIMS_SQL = text(
    "SELECT x.id, 'missing' FROM unnest(CAST(:ids AS text[])) AS x(id)"
    " WHERE NOT EXISTS (SELECT 1 FROM km.claims c WHERE c.claim_id = x.id) ORDER BY x.id"
)
#: Every cited relation that is not in km.relations (AL-6.4's existence check).
_MISSING_RELATIONS_SQL = text(
    "SELECT x.id::text, 'missing' FROM unnest(CAST(:ids AS uuid[])) AS x(id)"
    " WHERE NOT EXISTS (SELECT 1 FROM km.relations r WHERE r.relation_id = x.id) ORDER BY 1"
)
#: Every cited cluster that is not in km.clusters.
_CLUSTERS_SQL = text(
    "SELECT x.id::text FROM unnest(CAST(:ids AS uuid[])) AS x(id)"
    " WHERE NOT EXISTS (SELECT 1 FROM km.clusters k WHERE k.cluster_id = x.id) ORDER BY 1"
)
#: Every cited relation that is not in km.relations, or whose document is not live: 'missing' | 'not_live'.
_RELATIONS_SQL = text(
    "SELECT x.id::text, CASE WHEN r.relation_id IS NULL THEN 'missing' ELSE 'not_live' END AS why"
    " FROM unnest(CAST(:ids AS uuid[])) AS x(id)"
    " LEFT JOIN km.relations r ON r.relation_id = x.id"
    " LEFT JOIN km.documents d ON d.doc_id = r.doc_id"
    " WHERE r.relation_id IS NULL OR NOT (d.status::text = ANY(CAST(:live AS text[])))"
    " ORDER BY 1"
)


def _uuid_or_none(value: str) -> str | None:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


@dataclass(frozen=True)
class Citations:
    """The ids one revision (or one draft) cites, by kind. ``malformed`` counts marker ids of a uuid kind that are not a
    uuid: they can resolve to nothing, so they are unresolvable by construction."""

    claim_ids: frozenset[str] = frozenset()
    cluster_ids: frozenset[str] = frozenset()
    relation_ids: frozenset[str] = frozenset()
    malformed: int = 0

    @classmethod
    def of(
        cls,
        *,
        markdown: str = "",
        claim_ids: Iterable[str] = (),
        relation_ids: Iterable[object] = (),
        cluster_ids: Iterable[object] = (),
    ) -> Citations:
        """The union of the given ids and the markers of ``markdown``."""
        claims = {str(c) for c in claim_ids}
        clusters = {str(c) for c in cluster_ids}
        relations = {str(r) for r in relation_ids}
        malformed = 0
        for m in CITE_MARKER_RE.finditer(markdown or ""):
            kind, value = m.group(1), m.group(2)
            if kind == "claim":
                claims.add(value)
                continue
            got = _uuid_or_none(value)
            if got is None:
                malformed += 1
            elif kind == "c":
                clusters.add(got)
            else:
                relations.add(got)
        return cls(frozenset(claims), frozenset(clusters), frozenset(relations), malformed)

    def __bool__(self) -> bool:
        return bool(self.claim_ids or self.cluster_ids or self.relation_ids or self.malformed)


@dataclass(frozen=True)
class Unresolvable:
    """What of a :class:`Citations` does not resolve, by kind and reason. Falsy when everything resolves."""

    claims: Mapping[str, str] = field(default_factory=dict)
    clusters: tuple[str, ...] = ()
    relations: Mapping[str, str] = field(default_factory=dict)
    malformed: int = 0

    def __bool__(self) -> bool:
        return bool(self.claims or self.clusters or self.relations or self.malformed)

    def counts(self) -> dict[str, int]:
        """Counts by kind and reason (ids never leave through this: a record may carry it)."""
        out: dict[str, int] = {}
        for kind, rows in (("claims", self.claims), ("relations", self.relations)):
            for why in rows.values():
                out[f"{kind}.{why}"] = out.get(f"{kind}.{why}", 0) + 1
        if self.clusters:
            out["clusters.missing"] = len(self.clusters)
        if self.malformed:
            out["markers.malformed"] = self.malformed
        return out


def unresolvable(
    conn: Connection, cites: Citations, *, existence_only: bool = False
) -> Unresolvable:
    """The cited ids that do not resolve (module docstring); with ``existence_only`` only the ids with no row. One
    statement per kind that has ids, none otherwise."""
    live = list(LIVE_DOCUMENT_STATUSES)
    claims: dict[str, str] = {}
    if cites.claim_ids:
        sql = _MISSING_CLAIMS_SQL if existence_only else _CLAIMS_SQL
        for row in conn.execute(sql, {"ids": sorted(cites.claim_ids), "live": live}).fetchall():
            claims[str(row[0])] = str(row[1])
    clusters: tuple[str, ...] = ()
    if cites.cluster_ids:
        clusters = tuple(
            str(r[0])
            for r in conn.execute(_CLUSTERS_SQL, {"ids": sorted(cites.cluster_ids)}).fetchall()
        )
    relations: dict[str, str] = {}
    if cites.relation_ids:
        sql = _MISSING_RELATIONS_SQL if existence_only else _RELATIONS_SQL
        for row in conn.execute(sql, {"ids": sorted(cites.relation_ids), "live": live}).fetchall():
            relations[str(row[0])] = str(row[1])
    return Unresolvable(claims, clusters, relations, cites.malformed)


_REVISION_SQL = text(
    "SELECT markdown, contributing_claim_ids, contributing_relation_ids FROM km.page_revisions"
    " WHERE page_id = :p AND rev = :r"
)


def revision_citations(conn: Connection, page_id: object, rev: int) -> Citations:
    """What the stored revision ``(page_id, rev)`` cites; empty when there is no such revision. One primary-key read."""
    row = conn.execute(_REVISION_SQL, {"p": page_id, "r": rev}).first()
    if row is None:
        return Citations()
    return Citations.of(markdown=row[0] or "", claim_ids=row[1] or (), relation_ids=row[2] or ())
