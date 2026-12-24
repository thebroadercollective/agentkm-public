"""THE PAGES OF A RELATION THAT A SUBJECT ACT DROPPED OR RE-POINTED (PLAN-W11DEL r1 AL-2.7, X-7; OI-1217; CONTRACT-K3 3.7: the
frozen rows km.synth.regen_pages:enqueue_regen_pages, "every relation-delete site ... with BOTH ends of each dropped
relation", and km.synth.removal:find_citing_pages, "L2 and L3a at their relation-delete sites").

A relation that leaves the store, or whose end moves to another row, leaves a dead or wrong [[rel:]] on the pages of BOTH
its ends, the far end's page included, which the act that dropped it does not otherwise touch. So every such site of lane
L2's files queues the page rebuild of both ends of each such relation, and of every page whose CURRENT revision cites the
relation (lane L6's finder: a revision written before MG-7 is found by the two ends). While lane L6's finder is not on the
tree (a PENDING frozen name) the two ends alone are queued, which is what the finder would add for a page of an end."""

from __future__ import annotations

import importlib
import uuid
from collections.abc import Callable, Iterable
from typing import Any, cast

from sqlalchemy import Connection, text

__all__ = ["queue_relation_ends"]

Finder = Callable[..., tuple[uuid.UUID, ...]]


def _finder() -> Finder | None:
    """Lane L6's ``km.synth.removal:find_citing_pages``, or ``None`` while its module is not there."""
    try:
        mod = importlib.import_module("km.synth.removal")
    except ModuleNotFoundError as exc:
        if exc.name in ("km.synth.removal", "km.synth"):
            return None
        raise
    fn = getattr(mod, "find_citing_pages", None)
    return cast(Finder, fn) if callable(fn) else None


def _uuid(x: Any) -> uuid.UUID:
    return x if isinstance(x, uuid.UUID) else uuid.UUID(str(x))


def queue_relation_ends(
    conn: Connection, relations: Iterable[tuple[Any, Any, Any]], *, rerun: int | None = None
) -> int:
    """Queue the page rebuild of both ends of each ``(relation_id, subj_id, obj_id)`` and of every entity page whose
    current revision cites one of them. A relation given twice (a re-pointed one: its ends BEFORE, then AFTER) has all
    four ends queued and is looked up by the FIRST pair, the one a revision written before the act cites. In the
    caller's transaction; returns the jobs inserted (coalesced by enqueue_regen_pages against the jobs queued)."""
    given = [(_uuid(r), _uuid(s), _uuid(o)) for r, s, o in relations]
    if not given:
        return 0
    targets = {str(e) for _r, s, o in given for e in (s, o)}
    first: dict[uuid.UUID, tuple[uuid.UUID, uuid.UUID, uuid.UUID]] = {}
    for t in given:
        first.setdefault(t[0], t)
    finder = _finder()
    if finder is not None:
        rels = tuple(sorted(first.values(), key=lambda t: str(t[0])))
        pages = [str(p) for p in finder(conn, relations=rels)]
        if pages:
            targets.update(
                str(e)
                for e in conn.execute(
                    text(
                        "SELECT entity_id FROM km.pages WHERE page_id = ANY(CAST(:p AS uuid[]))"
                        " AND kind = 'entity' AND entity_id IS NOT NULL"
                    ),
                    {"p": pages},
                ).scalars()
            )
    from km.synth.regen_pages import enqueue_regen_pages  # lazy: the page package

    return enqueue_regen_pages(conn, sorted(targets), rerun=rerun)
