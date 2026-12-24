"""A NEWER VERSION OF A STORED DOCUMENT, DIRECTED BY A PERSON (W11-DEL DEL-5, ACT-V; R-147-70, R-147-74; DESIGN-KG 1.9
NEW VERSIONS; OI-1146, OI-1214).

Nothing is replaced by machine. With ``[intake].version_hold`` on, intake HOLDS a newer version (``km.ingest.intake``:
a documents row with the marker ``HELD_META_KEY``, its stored copy, an open 'supersession' review item, no job).
:func:`direct_version` carries out what an admin decided, for ONE version:

* REPLACE (the default, R-147-70): the stored version is REMOVED by the removal core (its facts, passages, pages and
  files: :func:`km.removal.core.remove_documents`, ``Act.DIRECTED_VERSION``) and the newer one enters the pipeline, in
  ONE transaction. This module deletes nothing by its own SQL: it joins the core's transaction through the plan the core
  runs (:func:`_joined`), BEFORE the first rule, so what still has to outlive the old version is moved off it first: the
  kept-beside links that name it and the other held versions that wait for it go to the newer one.
* KEEP_BESIDE: both stay. The version that came earlier gets ``version_kept_of`` = the later one (MG-8; the link machine
  supersession's class S-a reads), and the held one enters the pipeline.
* DISCARD: the held version itself is removed by the core; the stored one is not touched.

THE STORED VERSION IS FOUND WHEN THE PERSON DIRECTS, not when the file came: the newest of the kept-beside chain that
starts at the version it was held against (it may have been kept beside another since). The caller names the one the
admin SAW (``seen_old``); another one now refuses (``STALE``). When it is gone (removed meanwhile) REPLACE has nothing
to remove and lets the held version in; KEEP_BESIDE refuses.

A version that is NOT held but still has its open item ({new, old}: filed with the hold off, the newer version already
processed) can be directed too: accepting that item is REPLACE (A46.2); DISCARD is then an ordinary removal and is
refused here.

THE LEVERS. REPLACE and DISCARD are removals: the core refuses them while ``[removal].enabled`` is off, and while any
shared rule is pending. Nothing here reads ``[intake].version_hold``: versions held before it was turned off must still
be directable.

THE LOCKS. The stored version first (the core's whole unit), then the held row: KEEP_BESIDE takes them in the same order,
and nobody who holds a held row asks for a stored one. SHARED store only: a personal store's owner directs its versions
through his own review route (CD-9).

Ids and counts only; no model call; no exception class of its own.
"""

from __future__ import annotations

import datetime as _dt
import json
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Final

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from km.common.db import current_plane
from km.graph.contract.levers import removal_levers
from km.ingest.intake import HELD_META_KEY
from km.orchestrator.core import enqueue
from km.removal import census, core, files
from km.removal.census import PlannedRule
from km.removal.contract import Act, BatchResult, Outcome, Policy, RemovalScope, RuleResult
from km.removal.preview import Confirmation

#: One audit row a direction: the two ids, the direction, what was moved (ids and counts only).
AUDIT_ACTION_DIRECT: Final = "document.version.direct"


class Direction(StrEnum):
    REPLACE = "replace"
    KEEP_BESIDE = "keep_beside"
    DISCARD = "discard"


class DirectionOutcome(StrEnum):
    DONE = "done"
    #: no held version and no open version item under this id (directed already, removed, or never held)
    NOT_WAITING = "not_waiting"
    #: the stored version is not the one the admin saw; nothing changed
    STALE = "stale"
    #: KEEP_BESIDE with no stored version left to keep, or DISCARD of a version that is already in use
    NOT_POSSIBLE = "not_possible"
    #: the removal was refused as a whole, or not done (``removal`` says why); nothing changed
    REMOVAL_REFUSED = "removal_refused"
    LOCK_TIMEOUT = "lock_timeout"


@dataclass(frozen=True)
class WaitingVersion:
    """One version that waits for a person: what the admin's screen and the health check list. Ids and times only."""

    doc_id: uuid.UUID
    #: the stored version it would replace NOW; None when that is gone
    old: uuid.UUID | None
    arrived: _dt.datetime
    #: False: filed with the hold off, the newer version is already processed
    held: bool
    #: the open review item; None when it was closed without a direction (the version still waits)
    item_id: uuid.UUID | None
    #: the stored version came LATER than this one: to replace it is to go back
    overtaken: bool = False


@dataclass(frozen=True)
class DirectionResult:
    doc_id: uuid.UUID
    direction: Direction
    outcome: DirectionOutcome
    #: the stored version it was directed against
    old: uuid.UUID | None = None
    #: REPLACE and DISCARD: the core's own result, its file step included
    removal: BatchResult | None = None
    #: the direction's audit row (DONE)
    audit_id: int | None = None


_WAITING_SQL: Final = (
    "WITH i AS (SELECT DISTINCT ON (ri.ref ->> 'new') ri.item_id, ri.ref ->> 'new' AS new, ri.ref ->> 'old' AS old"
    " FROM km.review_items ri WHERE ri.kind = 'supersession' AND ri.status = 'open' AND ri.ref ? 'new' AND ri.ref ? 'old'"
    " ORDER BY ri.ref ->> 'new', ri.created_at DESC, ri.item_id)"
    " SELECT d.doc_id, d.ingested_at, d.meta -> '"
    + HELD_META_KEY
    + "' AS held, i.item_id, i.old AS item_old"
    " FROM km.documents d LEFT JOIN i ON i.new = d.doc_id::text"
    " WHERE (d.meta ? '" + HELD_META_KEY + "' OR i.item_id IS NOT NULL)"
)
_HEAD_SQL = text(
    "WITH RECURSIVE v AS (SELECT doc_id, version_kept_of, ingested_at, ARRAY[doc_id] AS seen FROM km.documents"
    " WHERE doc_id = :d UNION ALL"
    " SELECT n.doc_id, n.version_kept_of, n.ingested_at, v.seen || n.doc_id FROM v JOIN km.documents n"
    " ON n.doc_id = v.version_kept_of AND NOT n.doc_id = ANY(v.seen))"
    " SELECT doc_id, ingested_at FROM v ORDER BY cardinality(seen) DESC LIMIT 1"
)


@dataclass(frozen=True)
class _Row:
    version: WaitingVersion
    #: what its marker or its item names, gone or not
    named: uuid.UUID | None
    priority: int


def _waiting(conn: Connection, doc_id: uuid.UUID | None = None) -> list[_Row]:
    sql = _WAITING_SQL + (" AND d.doc_id = :d" if doc_id is not None else "")
    rows = conn.execute(
        text(sql + " ORDER BY d.ingested_at, d.doc_id"), {"d": doc_id} if doc_id else {}
    ).all()
    out: list[_Row] = []
    for r in rows:
        mark = r.held if isinstance(r.held, Mapping) else {}
        named = mark.get("of") or r.item_old
        old = uuid.UUID(str(named)) if named else None
        head = conn.execute(_HEAD_SQL, {"d": old}).one_or_none() if old is not None else None
        out.append(
            _Row(
                version=WaitingVersion(
                    doc_id=r.doc_id,
                    old=head.doc_id if head is not None else None,
                    arrived=r.ingested_at,
                    held=r.held is not None,
                    item_id=r.item_id,
                    overtaken=head is not None and head.ingested_at > r.ingested_at,
                ),
                named=old,
                priority=int(mark.get("priority", 5)),
            )
        )
    return out


def names_a_person(actor: str) -> bool:
    """Whether ``actor`` can stand for a person in an audit row: not empty, and not one of the system's own names."""
    return bool(actor.strip()) and actor != "system" and not actor.startswith("system:")


def waiting_versions(conn: Connection) -> tuple[WaitingVersion, ...]:
    """Every newer version that waits for a person, oldest first (read-only)."""
    return tuple(r.version for r in _waiting(conn))


# =====================================================================================================================
# the direction
# =====================================================================================================================


def _lock_version(conn: Connection, doc_id: uuid.UUID, old: uuid.UUID | None) -> _Row | None:
    """The waiting version, its row locked; None when it no longer waits for ``old``."""
    conn.execute(
        text("SELECT 1 FROM km.documents WHERE doc_id = :d FOR UPDATE"), {"d": doc_id}
    ).first()
    rows = _waiting(conn, doc_id)
    return rows[0] if rows and rows[0].version.old == old else None


def _decide_items(conn: Connection, doc_id: uuid.UUID, direction: Direction, actor: str) -> int:
    """The person's decision on the version's open items. DISCARD is a reject ("this is no new version of that")."""
    decision = {
        "action": "reject" if direction is Direction.DISCARD else "accept",
        "direction": direction.value,
    }
    return conn.execute(
        text(
            "UPDATE km.review_items SET status = 'decided', decided_by = :by, decided_at = now(),"
            " decision = CAST(:dec AS jsonb) WHERE kind = 'supersession' AND status = 'open'"
            " AND ref ->> 'new' = :n AND ref ? 'old'"
        ),
        {"by": actor, "dec": json.dumps(decision), "n": str(doc_id)},
    ).rowcount


def _follow(
    conn: Connection, new: uuid.UUID, gone: uuid.UUID | None, named: uuid.UUID | None
) -> tuple[dict[str, int], dict[str, list[str]]]:
    """What named the version that ``new`` replaces names ``new`` from now on; the counts and the ids that moved (the
    audit row's ``moved``):

    * the kept-beside links to the version that GOES (``gone``). A link to a version that STAYS is a person's record of
      two versions that both stand (INV.03): it is left as it is, also when it names the version this one was held
      against (``named``, kept beside ``gone`` since);
    * the marker of every other held version, and the open item of each, that names ``gone`` or ``named``: they wait
      for the newest version now, and an item left on the removed version would be closed by its removal."""
    goes = [d for d in (gone,) if d is not None and d != new]
    olds = [d for d in (gone, named) if d is not None and d != new]
    p = {"n": new, "nt": str(new), "g": goes, "ot": [str(d) for d in olds], "k": HELD_META_KEY}
    links = conn.execute(
        text(
            "UPDATE km.documents SET version_kept_of = :n WHERE version_kept_of = ANY(:g) AND doc_id <> :n"
            " RETURNING doc_id"
        ),
        p,
    ).scalars()
    moved = {"links": sorted(str(d) for d in links)}
    others = conn.execute(
        text(
            "UPDATE km.documents SET meta = jsonb_set(meta, ARRAY[:k, 'of'], to_jsonb(CAST(:nt AS text)))"
            " WHERE meta -> :k ->> 'of' = ANY(:ot) AND doc_id <> :n RETURNING doc_id"
        ),
        p,
    ).scalars()
    moved["waiting"] = sorted(str(d) for d in others)
    items = conn.execute(
        text(
            "UPDATE km.review_items SET ref = jsonb_set(ref, '{old}', to_jsonb(CAST(:nt AS text)))"
            " WHERE kind = 'supersession' AND status = 'open' AND ref ? 'new' AND ref ->> 'old' = ANY(:ot)"
            " AND EXISTS (SELECT 1 FROM km.documents d WHERE d.doc_id::text = ref ->> 'new' AND d.doc_id <> :n)"
            " RETURNING item_id"
        ),
        p,
    ).scalars()
    moved["items"] = sorted(str(i) for i in items)
    return {"links_moved": len(moved["links"]), "waiting_moved": len(moved["waiting"])}, moved


def _let_in(conn: Connection, row: _Row) -> None:
    """The held version enters the pipeline (one that is already processed needs nothing)."""
    if not row.version.held:
        return
    conn.execute(
        text("UPDATE km.documents SET meta = meta - :k WHERE doc_id = :d"),
        {"k": HELD_META_KEY, "d": row.version.doc_id},
    )
    enqueue(conn, "identify", doc_id=row.version.doc_id, payload={}, priority=row.priority)


def _audit(
    conn: Connection,
    actor: str,
    row: _Row,
    direction: Direction,
    old: uuid.UUID | None,
    counts: Mapping[str, int],
    moved: Mapping[str, list[str]] | None = None,
    linked: Mapping[str, str] | None = None,
) -> int:
    ref: dict[str, object] = {
        "direction": direction.value,
        "new": str(row.version.doc_id),
        "old": str(old) if old is not None else None,
        "held": row.version.held,
        "counts": dict(counts),
    }
    if moved is not None:
        ref["named"] = str(row.named) if row.named is not None else None
        ref["moved"] = dict(moved)
    if linked is not None:
        # KEEP_BESIDE: which way the link was written, the older's version_kept_of naming the newer (REVIEW-DEL5 m-12)
        ref["linked"] = dict(linked)
    return int(
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"
            ),
            {"a": actor, "ac": AUDIT_ACTION_DIRECT, "r": json.dumps(ref, sort_keys=True)},
        ).scalar_one()
    )


def _joined(
    plan: Sequence[PlannedRule], act: Callable[[Connection], None]
) -> tuple[PlannedRule, ...]:
    """``plan`` with ``act`` run once, before its first rule, on the removal's own connection and in its transaction:
    both commit or neither. The core's check of the plan (every table, in order, none pending) sees the same plan.

    ``ran`` assumes the core runs a document's transaction ONCE per call: a core that retried it would run the removal
    without the act and report it done with a rolled-back audit id (REVIEW-DEL5 m-7; no retry exists today)."""
    first = plan[0]
    rule = first.fn
    if rule is None:
        return tuple(plan)  # pending: the core refuses it before it runs
    ran = False

    def before(conn: Connection, scope: RemovalScope) -> RuleResult:
        nonlocal ran
        if not ran:
            ran = True
            act(conn)
        return rule(conn, scope)

    return (replace(first, fn=before), *plan[1:])


def direct_version(
    engine: Engine,
    doc_id: uuid.UUID,
    direction: Direction,
    *,
    actor: str,
    toml: Mapping[str, object],
    seen_old: uuid.UUID | None,
    roots: files.FileRoots | None = None,
    confirm: Confirmation | None = None,
    rules: Sequence[PlannedRule] | None = None,
) -> DirectionResult:
    """Carry out an admin's direction for the waiting version ``doc_id`` (module docstring).

    ``seen_old`` is the stored version the admin was shown (``WaitingVersion.old``; None: it was gone). ``confirm``
    carries the counts he was shown of the document that goes (REPLACE: the stored version; DISCARD: the held one):
    ``None`` skips that check, so a route must require it, as for a removal. ``roots`` and ``rules`` are the core's."""
    if not names_a_person(actor):
        raise ValueError("actor: a version is directed by a person (R-147-74)")
    if current_plane() == "personal":
        raise ValueError("a personal store's versions are directed by its owner, not here (CD-9)")

    base = DirectionResult(doc_id, direction, DirectionOutcome.NOT_WAITING, old=seen_old)

    with engine.connect() as conn:
        rows = _waiting(conn, doc_id)
    if not rows:
        return base
    row = rows[0]
    if row.version.old != seen_old:
        return replace(base, outcome=DirectionOutcome.STALE)
    if (direction is Direction.KEEP_BESIDE and seen_old is None) or (
        direction is Direction.DISCARD and not row.version.held
    ):
        return replace(base, outcome=DirectionOutcome.NOT_POSSIBLE)

    audit_id: int | None = None
    moved = False

    def act(conn: Connection) -> None:
        """In the one transaction: raises when the version is no longer what the request saw (all of it rolls back)."""
        nonlocal audit_id, moved
        now = _lock_version(conn, doc_id, seen_old)
        if now is None or (direction is Direction.DISCARD and not now.version.held):
            moved = True
            raise LookupError("the version was directed or removed meanwhile")
        counts = {"items_decided": _decide_items(conn, doc_id, direction, actor)}
        shifted: dict[str, list[str]] | None = None
        linked: dict[str, str] | None = None
        if direction is Direction.KEEP_BESIDE:
            assert seen_old is not None
            older, newer = (doc_id, seen_old) if now.version.overtaken else (seen_old, doc_id)
            conn.execute(
                text("UPDATE km.documents SET version_kept_of = :n WHERE doc_id = :o"),
                {"n": newer, "o": older},
            )
            linked = {"older": str(older), "newer": str(newer)}
        elif direction is Direction.REPLACE:
            followed, shifted = _follow(conn, doc_id, seen_old, now.named)
            counts |= followed
        if direction is not Direction.DISCARD:
            _let_in(conn, now)
        audit_id = _audit(conn, actor, now, direction, seen_old, counts, shifted, linked)

    goes = doc_id if direction is Direction.DISCARD else seen_old
    if direction is Direction.KEEP_BESIDE or goes is None:  # nothing is removed
        try:
            with engine.begin() as conn:
                conn.execute(
                    text("SELECT set_config('lock_timeout', :v, true)"),
                    {"v": f"{removal_levers(toml).lock_timeout_s * 1000}ms"},
                )
                conn.execute(
                    text("SELECT 1 FROM km.documents WHERE doc_id = :d FOR UPDATE"), {"d": seen_old}
                ).first()
                act(conn)
        except LookupError:
            if not moved:
                raise
            return replace(base, outcome=DirectionOutcome.STALE)
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) != core.LOCK_NOT_AVAILABLE:
                raise
            return replace(base, outcome=DirectionOutcome.LOCK_TIMEOUT)
        return replace(base, outcome=DirectionOutcome.DONE, audit_id=audit_id)

    plan = tuple(rules) if rules is not None else census.plan(Policy.SHARED)
    removal = core.remove_documents(
        engine,
        [goes],
        actor=actor,
        toml=toml,
        roots=roots,
        confirm=confirm,
        act=Act.REMOVAL if direction is Direction.DISCARD else Act.DIRECTED_VERSION,
        rules=_joined(plan, act) if plan else plan,
    )
    outcome = next((d.outcome for d in removal.documents if d.doc_id == goes), None)
    if outcome is Outcome.REMOVED:
        return replace(base, outcome=DirectionOutcome.DONE, removal=removal, audit_id=audit_id)
    if moved or outcome is Outcome.NOT_FOUND:
        return replace(base, outcome=DirectionOutcome.STALE, removal=removal)
    if outcome is Outcome.LOCK_TIMEOUT:
        return replace(base, outcome=DirectionOutcome.LOCK_TIMEOUT, removal=removal)
    return replace(base, outcome=DirectionOutcome.REMOVAL_REFUSED, removal=removal)


__all__ = [
    "AUDIT_ACTION_DIRECT",
    "Direction",
    "DirectionOutcome",
    "DirectionResult",
    "WaitingVersion",
    "direct_version",
    "names_a_person",
    "waiting_versions",
]
