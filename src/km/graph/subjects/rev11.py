"""AL-2.9's REV.11 READ (PLAN-W11DEL r1): BEFORE [removal].retire_unevidenced goes on, on a CLONE of the store, three counts
that show what the automatic retirement would do there. WRITTEN, NOT RUN on a clone by lane L2 (its brief); the owner's
runbook runs it. READ ONLY (MIG.12: one READ ONLY transaction, a statement timeout); counts only, never a name.

  (1) AS THE STORE STANDS: the live rows with no fact and no relation (the sweep's candidates) and the rows the sweep would
      retire after AL-2.2's closure, with how many of those are merged rows going with their survivor.
  (2) THE STATED TEST SET (PLAN-W11DEL r0 4.3, a file of document ids): the rows a removal of those documents would retire
      (their facts' subjects and both ends of their relations, judged with those documents' evidence counted as gone).
  (3) THE BINDS THAT WOULD HAVE REACHED A RETIRED ROW ON ITS RE-SUBMISSION: the test set's facts and relation ends bound to
      a row of (2): today's resolver would bind a returning name to that row again; with retirement (AL-2.5) it mints a
      new one. Counted as facts, distinct (document, surface) pairs and relation ends."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Final

from sqlalchemy import Connection, text

from km.graph.contract.ids import unique_uuids
from km.graph.subjects.retire import retire_set, unevidenced_ids

__all__ = ["REFUSED_DATABASES", "retire_read"]

#: The read is for a clone: the working databases are refused by name.
REFUSED_DATABASES: Final = frozenset({"km", "km_personal"})

_JUDGED_SQL = text(
    "SELECT entity_id FROM km.claims WHERE doc_id = ANY(CAST(:d AS uuid[])) AND entity_id IS NOT NULL"
    " UNION SELECT subj_id FROM km.relations WHERE doc_id = ANY(CAST(:d AS uuid[]))"
    " UNION SELECT obj_id FROM km.relations WHERE doc_id = ANY(CAST(:d AS uuid[]))"
)
_MERGED_SQL = text(
    "SELECT count(*) FROM km.entities WHERE entity_id = ANY(CAST(:r AS uuid[])) AND merged_into IS NOT NULL"
)
_BINDS_SQL = text(
    "SELECT count(*) AS facts, count(DISTINCT (doc_id, lower(entity_surface))) AS surfaces FROM km.claims"
    " WHERE doc_id = ANY(CAST(:d AS uuid[])) AND entity_id = ANY(CAST(:r AS uuid[]))"
)
_ENDS_SQL = text(
    "SELECT (SELECT count(*) FROM km.relations WHERE doc_id = ANY(CAST(:d AS uuid[]))"
    " AND subj_id = ANY(CAST(:r AS uuid[])))"
    " + (SELECT count(*) FROM km.relations WHERE doc_id = ANY(CAST(:d AS uuid[]))"
    " AND obj_id = ANY(CAST(:r AS uuid[])))"
)


def _s(ids: Iterable[uuid.UUID]) -> list[str]:
    return sorted(str(i) for i in ids)


def retire_read(conn: Connection, *, test_set: Iterable[object] = ()) -> dict[str, int]:
    """The three counts on the caller's (READ ONLY) connection. ``test_set``: document ids (may be empty)."""
    out: dict[str, int] = {}
    cands = unevidenced_ids(conn)
    now = retire_set(conn, cands) if cands else set()
    out["store.unevidenced_live"] = len(cands)
    out["store.would_retire"] = len(now)
    out["store.would_retire_merged"] = (
        int(conn.execute(_MERGED_SQL, {"r": _s(now)}).scalar_one()) if now else 0
    )
    docs = _s(unique_uuids(test_set, "doc_ids"))
    out["test_set.documents"] = len(docs)
    if not docs:
        return out
    judged = list(conn.execute(_JUDGED_SQL, {"d": docs}).scalars())
    gone = retire_set(conn, judged, excluding_docs=docs) if judged else set()
    out["test_set.judged"] = len(judged)
    out["test_set.would_retire"] = len(gone)
    if gone:
        b = conn.execute(_BINDS_SQL, {"d": docs, "r": _s(gone)}).one()
        out["rebind.facts"] = int(b.facts)
        out["rebind.surfaces"] = int(b.surfaces)
        out["rebind.relation_ends"] = int(
            conn.execute(_ENDS_SQL, {"d": docs, "r": _s(gone)}).scalar_one()
        )
    else:
        out.update({"rebind.facts": 0, "rebind.surfaces": 0, "rebind.relation_ends": 0})
    return out
