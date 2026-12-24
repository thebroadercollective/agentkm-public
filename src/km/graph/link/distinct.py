"""THE DISTINCT LEDGER, the rows of km.entity_distinct (CONTRACT-K3 3.8 WHAT IS STORED; DESIGN-KG r1.6 1.5.4 V-DIFF; lane L3a's
table). Which pairs a row blocks is the contract's (:mod:`km.graph.contract.distinct`), never this module's.

A MACHINE's rows (:func:`record_machine_different`): one a key pair of :meth:`km.graph.contract.link.LinkPair.distinct_keys`,
all with the id of the one decision they came from.

A PERSON's (FRAGMENT-P-ANCHOR r1.1; OI-1278): :func:`record_person_different` writes ONE RECORD a decision (a
km.link_decisions row of mode 'person' with each side's units) and its rows by names, in the transaction of the act that
decided; :func:`revoke_person_different` lifts one. Every one of them is behind the ledger's gate: [graph].enabled on and the
corpus plane. No function here lets a machine write, change or lift a person's record: the machine's writer takes the
machine's two sources only, and the plane's decision writer the machine's two modes only
(km.graph.link.ledger.write_decision).

THE GUARD (INV.03; REVIEW-PANCHOR): after a person has said that two things differ, no act of the machine puts them on one row
until a person lifts the record. EVERY JOIN IS ASKED HERE, AT ITS COMMIT, under the rows' own locks, of the record as it stands
then, and by one question: would one row now carry both sides of a standing record?
  ROW + ROW   a merge (km.claims.merge.merge_entities): :func:`person_keeps_apart` for a machine's, which is refused, and for
              the batch accept, which is sent back; :func:`lifts_of` for a person's own, which lifts (below).
  ROW + UNIT  a mention given to a row by code (resolve's and relate's commits, the waiting mentions): :class:`Fence`, one a
              commit. It counts what the commit has itself given each row so far: a row's names then include the ones it
              was just given, so that two sides cannot meet on a third row that held neither name.
WHERE NO PERSON SPOKE IT COSTS ONE STATEMENT a commit and one a merge (:data:`_NAMED_SQL`, by entity_distinct_key_pair_idx);
nothing is read a mention.

A PERSON's OWN LATER MERGE GOVERNS (D-2759): in its transaction it lifts the record of the two whose WHOLE it joins, and where it
joins a PART of one to the other the record is replaced by a SUCCESSOR in which that part has changed sides, so that the part
is kept off the rest as firmly as the whole was. The undoing of that merge, whoever does it, puts the record back
(:func:`put_back`). Everything else about his merge leaves the record standing.
His records are LISTED here (:func:`list_person_records`, READS ONLY): the read `km status`, the health check
graph.person_distinct and `km graph distinct list` count through km.graph.contract.person_list."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import Connection, RowMapping, text

from km.common.db import current_plane
from km.graph.contract.cells import merge_cell_of
from km.graph.contract.distinct import (
    WIDE,
    DistinctHit,
    PartChange,
    PersonRecord,
    RecordView,
    Side,
    Unit,
    carried_records,
    distinct_key_pairs,
    distinct_params,
    part_that_changes_sides,
    person_records,
    record_state,
    record_views,
    whole_of_his_two,
)
from km.graph.contract.fragments import (
    ANCHOR_CARRIERS_SQL,
    DISTINCT_BLOCKS_SQL,
    MEMBER_KEYS_SQL,
    MENTION_UNITS_SQL,
    PERSON_DECISIONS_SQL,
    PERSON_RECORDS_SQL,
)
from km.graph.contract.levers import GraphLevers
from km.graph.contract.link import LinkPair
from km.graph.contract.person_list import BINDS_NOTHING, REVOKED
from km.graph.contract.rows import NameKey, evidence_hash, ordered_pair
from km.graph.contract.vocab import NO_CELL, PERSON_ACTS, PERSON_REVOKES, require
from km.graph.errors import ContractViolation

__all__ = [
    "Fence",
    "Lift",
    "MergeRef",
    "kept_apart_notes",
    "ledger_read",
    "lift",
    "lift_ref",
    "lifts_of",
    "list_person_records",
    "person_keeps_apart",
    "person_reads",
    "put_back",
    "record_machine_different",
    "record_person_different",
    "record_rejected_pair",
    "revoke_command",
    "revoke_person_different",
    "standing_notes",
    "stands",
]

MACHINE_SOURCES: tuple[str, ...] = ("decision", "veto")

_INSERT_SQL = text(
    "INSERT INTO km.entity_distinct (name_key_a, name_key_b, language_a, language_b, cell, source, decision_id, actor,"
    " evidence_chunk_ids) SELECT :ka, :kb, :la, :lb, :cell, :source, :decision, :actor, CAST(:chunks AS uuid[])"
    " WHERE NOT EXISTS (SELECT 1 FROM km.entity_distinct d WHERE d.decision_id = :decision AND d.language_a = :la"
    " AND d.name_key_a = :ka AND d.language_b = :lb AND d.name_key_b = :kb)"
)


def record_machine_different(
    conn: Connection,
    pair: LinkPair,
    *,
    source: str,
    decision_id: int | None,
    cell: str,
    actor: str,
    chunk_ids: Sequence[uuid.UUID],
) -> int:
    """The rows of one machine DIFFERENT; how many were new (a second call writes none). REFUSES a row without the decision it
    came from: between two equal keys it would block nothing, ever."""
    if source not in MACHINE_SOURCES:
        raise ContractViolation("a machine's DIFFERENT comes from a decision or from a veto")
    if decision_id is None:
        raise ContractViolation("a machine's DIFFERENT names the decision it came from")
    return sum(
        conn.execute(
            _INSERT_SQL,
            {
                "la": la,
                "ka": ka,
                "lb": lb,
                "kb": kb,
                "cell": cell,
                "source": source,
                "decision": decision_id,
                "actor": actor,
                "chunks": list(chunk_ids),
            },
        ).rowcount
        for (la, ka), (lb, kb) in pair.distinct_keys(source)
    )


# ------------------------------------------------------------------------------------------------- a person's decision


def ledger_read(graph: GraphLevers | None) -> bool:
    """THE GATE of every read and write of a person's records (FRAGMENT-P-ANCHOR r1.1 S-11): the caller's [graph].enabled on,
    and the corpus plane (a personal store has no grant on the tables)."""
    return graph is not None and graph.enabled and current_plane() == "corpus"


def _require_ledger(graph: GraphLevers | None) -> None:
    if not ledger_read(graph):
        raise ContractViolation(
            "a person's record is written and lifted on the corpus plane with [graph].enabled on only (the caller asks first)"
        )


_STANDS_SQL = text(
    "WITH RECURSIVE up AS (SELECT entity_id, merged_into, standing FROM km.entities WHERE entity_id = :e"
    " UNION SELECT e.entity_id, e.merged_into, e.standing FROM km.entities e JOIN up ON e.entity_id = up.merged_into)"
    " SELECT entity_id, standing FROM up WHERE merged_into IS NULL"
)


def stands(conn: Connection, entity_id: uuid.UUID, *, live: bool = False) -> uuid.UUID | None:
    """The row that stands for ``entity_id`` today, followed through merged_into; ``None``: the store has no such row.
    ``live``: and none where that row is retired."""
    r = conn.execute(_STANDS_SQL, {"e": entity_id}).first()
    return None if r is None or (live and r.standing == "retired") else r.entity_id


def _lock(conn: Connection, ids: Iterable[uuid.UUID]) -> None:
    """The M31 advisory locks of ``ids``, sorted by their text, as km.claims.merge:_lock_entities takes them."""
    for e in sorted({str(i) for i in ids}):
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:e))"), {"e": e})


def _stand_locked(conn: Connection, *ids: uuid.UUID, live: bool = False) -> list[uuid.UUID | None]:
    """The rows that stand for ``ids`` (:func:`stands`), under their locks: followed again FROM THE SAME IDS once the locks are
    held, since another act may have merged one on, or taken it apart, while this one waited. Then the locks just taken are
    given back (the savepoint's: PostgreSQL releases them with it) and the act starts again on the rows that stand now, so
    that no lock is ever waited for out of the sorted order. While a root's lock is held no act moves what it stands for:
    a merge and its reversal take the lock of every row they change the standing of."""
    while True:
        now = [stands(conn, e, live=live) for e in ids]
        held = conn.begin_nested()
        _lock(conn, [e for e in now if e is not None])
        if [stands(conn, e, live=live) for e in ids] == now:
            held.commit()
            return now
        held.rollback()


def _members(conn: Connection, e: uuid.UUID) -> tuple[NameKey, ...]:
    return tuple(
        (r.language, r.name_key) for r in conn.execute(text(MEMBER_KEYS_SQL), {"entity_id": e})
    )


def _units(conn: Connection, e: uuid.UUID) -> tuple[Unit, ...]:
    return tuple(
        (r.sha256, r.language, r.name_key)
        for r in conn.execute(text(MENTION_UNITS_SQL), {"entity_id": e})
    )


def _hits(
    conn: Connection, keys_a: Sequence[NameKey], keys_b: Sequence[NameKey]
) -> tuple[DistinctHit, ...]:
    if not keys_a or not keys_b:
        return ()  # no row of names can concern a thing with no member key
    rows = conn.execute(text(DISTINCT_BLOCKS_SQL), distinct_params(keys_a, keys_b)).mappings()
    return tuple(DistinctHit(**r) for r in rows)


def person_reads(
    conn: Connection, hits: Iterable[DistinctHit], own: Iterable[tuple[uuid.UUID, Unit]] = ()
) -> tuple[dict[int, PersonRecord], dict[int, RecordView]]:
    """R-1 (FRAGMENT-P-ANCHOR r1.1 section 4 READ): the standing records the PERSON's hits lead to, and who carries their
    sides now, with the caller's own writes of this transaction (``own``) added. NO STATEMENT where no person's hit came
    back. A hit whose record is missing or unreadable is in neither, and reads WIDE (fail safe). The caller has asked the
    gate (the hits are the ledger's) and holds its locks, where it takes any, before it calls."""
    ids = sorted({h.decision_id for h in hits if h.by_person and h.decision_id is not None})
    if not ids:
        return {}, {}
    records = person_records(
        conn.execute(text(PERSON_DECISIONS_SQL), {"decision_ids": ids}).mappings()
    )
    if not records:
        return {}, {}
    rows = conn.execute(text(ANCHOR_CARRIERS_SQL), {"decision_ids": sorted(records)}).mappings()
    return records, record_views(records, rows.all(), own=own)


#: IS A PERSON's DIFFERENT NAMED AT ALL by a join that is about to be committed: between the names of one side (keys given, and the
#: member keys of the rows given) and those of the other, either way round, whatever record it belongs to. THE ONE STATEMENT
#: the guard costs where none stands: a commit asks it once for all its names, a merge once. Each arm is served by
#: entity_distinct_key_pair_idx, a name at a time (pinned: test_contract_indexes.py). A row whose record was lifted is not
#: counted.
_MEMBERS_OF = (
    "SELECT language, name_key FROM unnest(CAST(:l{s} AS text[]), CAST(:k{s} AS text[])) AS u(language, name_key)"
    " UNION SELECT a.language, a.name_key FROM km.entity_aliases a WHERE a.entity_id = ANY(CAST(:r{s} AS uuid[]))"
    " AND a.name_key IS NOT NULL"
    " UNION SELECT m.language, m.name_key FROM km.entity_mentions m WHERE m.entity_id = ANY(CAST(:r{s} AS uuid[]))"
)
_NAMED = (
    "EXISTS (SELECT 1 FROM {x} CROSS JOIN LATERAL (SELECT d.decision_id, d.language_b, d.name_key_b FROM km.entity_distinct d"
    " WHERE d.language_a = {x}.language AND d.name_key_a = {x}.name_key AND d.source = 'person' OFFSET 0) d"
    " JOIN {y} ON {y}.language = d.language_b AND {y}.name_key = d.name_key_b"
    " WHERE NOT EXISTS (SELECT 1 FROM km.link_decisions l WHERE l.decision_id = d.decision_id AND l.mode = 'person'"
    " AND l.reverted_audit_id IS NOT NULL))"
)
_NAMED_SQL = text(
    f"WITH x AS MATERIALIZED ({_MEMBERS_OF.format(s='x')}), y AS MATERIALIZED ({_MEMBERS_OF.format(s='y')})"
    f" SELECT {_NAMED.format(x='x', y='y')} OR {_NAMED.format(x='y', y='x')}"
)


def _named(
    conn: Connection,
    keys_x: Sequence[NameKey],
    rows_x: Sequence[uuid.UUID],
    keys_y: Sequence[NameKey],
    rows_y: Sequence[uuid.UUID],
) -> bool:
    params: dict[str, Any] = {}
    for s, keys, rows in (("x", keys_x, rows_x), ("y", keys_y, rows_y)):
        params |= {f"l{s}": [k[0] for k in keys], f"k{s}": [k[1] for k in keys], f"r{s}": list(rows)}  # fmt: skip
    return bool(conn.execute(_NAMED_SQL, params).scalar_one())


@dataclass(frozen=True)
class _Carried:
    """What stands between two rows: the standing records whose two sides they carry, with their views, and the ids of those
    that cannot be read (0 where the row of names gives none)."""

    records: Mapping[int, PersonRecord] = field(default_factory=dict)
    views: Mapping[int, RecordView] = field(default_factory=dict)
    ids: tuple[int, ...] = ()
    unread: tuple[int, ...] = ()


def _carried(conn: Connection, a: uuid.UUID, b: uuid.UUID) -> _Carried:
    """The caller has asked the gate and holds both rows' locks."""
    if not _named(conn, (), [a], (), [b]):
        return _Carried()
    hits = _hits(conn, _members(conn, a), _members(conn, b))
    records, views = person_reads(conn, hits)
    unread = {h.decision_id or 0 for h in hits if h.by_person and h.decision_id not in records}
    return _Carried(records, views, carried_records(a, b, records, views), tuple(sorted(unread)))


def person_keeps_apart(
    conn: Connection,
    entity_a: uuid.UUID,
    entity_b: uuid.UUID,
    *,
    graph: GraphLevers | None,
    locked: bool = False,
) -> tuple[int, ...]:
    """THE GUARD, ROW + ROW (FRAGMENT-P-ANCHOR r1.1 R1, V-1, V-2, S-6): the standing records of a person whose two sides
    these two rows carry, in any state (km.graph.contract.distinct.carried_records); one whose record cannot be read counts
    as well (its id; 0 where the row names none): fail safe. A machine's merge of the two is refused for them, and a batch
    accept sent back. ``()`` AND NO STATEMENT behind the gate. Takes both rows' locks first (``locked``: the caller holds
    them), then reads."""
    if not ledger_read(graph):
        return ()
    if not locked:
        _lock(conn, [entity_a, entity_b])
    got = _carried(conn, entity_a, entity_b)
    return tuple(sorted({*got.ids, *got.unread}))


class Fence:
    """THE GUARD, ROW + UNIT: one a commit of resolve or relate, made AFTER the commit's locks and before its first write,
    over every name the commit writes (``keys``) and every row it may join (``rows``). The commit asks it, in its fixed
    order, before it gives a row a mention by code (km.graph.subjects.identity.confirm, listed_documents), and tells it what it
    gave (:meth:`gave`); it reads what each row holds together with that (FRAGMENT-P-ANCHOR r1.1 S-12, FIX-2).

    ``spoken`` False: no person's record is named between any of these names and rows, so that no bind of this commit can
    put his two on one row; nothing more is read. Always so off the corpus plane (``corpus``), with no statement."""

    def __init__(
        self,
        conn: Connection,
        keys: Iterable[NameKey],
        rows: Iterable[uuid.UUID],
        *,
        corpus: bool,
    ) -> None:
        self._conn = conn
        self._own: list[tuple[uuid.UUID, Unit]] = []
        mine = sorted(set(keys))
        self.spoken = (
            corpus and bool(mine) and _named(conn, mine, (), mine, sorted(set(rows), key=str))
        )

    def gave(self, row: uuid.UUID, unit: Unit) -> None:
        """This commit gives ``row`` a mention of ``unit``."""
        self._own.append((row, unit))

    def stops(self, row: uuid.UUID, unit: Unit) -> str | None:
        """Why a mention of ``unit`` may not be given to ``row`` by code (a reason of vocab.PERSON_MINT_REASONS); ``None``:
        no standing record keeps them apart. 'unit_stop': the row carries the other side; 'own_batch': only with what this
        commit has given it."""
        if not self.spoken:
            return None
        key: NameKey = (unit[1], unit[2])
        came = {(u[1], u[2]) for r, u in self._own if r == row}
        hits = _hits(self._conn, [key], sorted({*_members(self._conn, row), *came}))
        for own, why in (((), "unit_stop"), (self._own, "own_batch")):
            records, views = person_reads(self._conn, hits, own)
            if any(h.by_person and h.decision_id not in records for h in hits):
                return "unit_stop"  # a record that cannot be read: fail safe
            for d, r in records.items():
                ca, cb = views[d].carriers
                if (unit in r.units_a and row in cb) or (unit in r.units_b and row in ca):
                    return why
        return None

    def on_both_sides(self, unit: Unit) -> bool:
        """A standing record holds ``unit`` on BOTH its sides (one document wrote one name for his two things): nothing says
        which of the two a mention of it is, so two spellings of it are never put on one row (S-1, S-12, K-13). Asked of the
        name itself, whether or not any row holds it. A record that cannot be read counts: fail safe."""
        if not self.spoken:
            return False
        key: NameKey = (unit[1], unit[2])
        hits = _hits(self._conn, [key], [key])
        records, _views = person_reads(self._conn, hits)
        return any(h.by_person and h.decision_id not in records for h in hits) or any(
            unit in r.units_a and unit in r.units_b for r in records.values()
        )


#: LinkSide.key's rule (C-31), as km.graph.link.sides reads it: the keyed alias row spelled as the canonical name, else the
#: first keyed one in code-point order.
_OWN_KEY_SQL = text(
    "SELECT a.language, a.name_key FROM km.entity_aliases a WHERE a.entity_id = :e AND a.name_key IS NOT NULL"
    " ORDER BY (a.alias = (SELECT e.canonical_name FROM km.entities e WHERE e.entity_id = :e)) DESC,"
    ' a.language COLLATE "C", a.name_key COLLATE "C" LIMIT 1'
)


def _own_key(conn: Connection, e: uuid.UUID, keys: Sequence[NameKey]) -> NameKey:
    """The record's one key a side (no rule reads it): C-31's where it is among the side's keys, else the first of them;
    with no member key the empty string and 'und'."""
    r = conn.execute(_OWN_KEY_SQL, {"e": e}).first()
    if r is not None and (r.language, r.name_key) in keys:
        return (r.language, r.name_key)
    return keys[0] if keys else ("und", "")


_INSERT_RECORD_SQL = text(
    "INSERT INTO km.link_decisions (candidate_id, entity_a, entity_b, name_key_a, name_key_b, language_a, language_b,"
    " cell, generators, evidence, evidence_chunk_ids, evidence_hash, verdict, veto, mode)"
    " VALUES (NULL, :a, :b, :ka, :kb, :la, :lb, :cell, '{}', CAST(:evidence AS jsonb), '{}', :hash, 'different',"
    " 'v_human', 'person') RETURNING decision_id"
)
_INSERT_PERSON_ROW_SQL = text(
    "INSERT INTO km.entity_distinct (name_key_a, name_key_b, language_a, language_b, cell, source, decision_id, actor,"
    " evidence_chunk_ids) VALUES (:ka, :kb, :la, :lb, :cell, 'person', :decision, :actor, '{}') RETURNING distinct_id"
)
_AUDIT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:actor, :action, CAST(:ref AS jsonb)) RETURNING id"
)


def _audit(conn: Connection, actor: str, action: str, ref: Mapping[str, Any]) -> int:
    params = {"actor": actor, "action": action, "ref": json.dumps(ref, sort_keys=True)}
    return conn.execute(_AUDIT_SQL, params).scalar_one()


def record_person_different(
    conn: Connection,
    entity_a: uuid.UUID,
    entity_b: uuid.UUID,
    *,
    actor: str,
    act: str,
    act_ref: str,
    graph: GraphLevers | None,
    came_keys: Iterable[NameKey] = (),
) -> tuple[int, ...]:
    """ONE DECISION OF A PERSON THAT TWO ROWS DIFFER (the frozen row's duty; FRAGMENT-P-ANCHOR r1.1 section 4 WRITE, W-1 ..
    W-5), in the act's own transaction, AFTER the act has restored or moved the mentions. Returns the ids of its
    km.entity_distinct rows: ``()`` where the two ids are one row (nothing is written), and where a side has no member key
    (the record is written; it binds nothing, S-10).

    ``act`` is 'unmerge', 'detach' or 'reject'. 'merge' is the SUCCESSOR's, whose units are computed, not read: it is not
    written here. THE ACT DECIDES, NOT ONLY THE ACTOR: the undoing of a run, a batch reject, a batch accept and every act of
    a machine never call this function."""
    _require_ledger(graph)
    require(act, PERSON_ACTS, "a person's record: act")
    if act == "merge":
        raise ContractViolation("a successor's units are computed by the merge, never read here")
    a, b = _stand_locked(conn, entity_a, entity_b)
    if a is None or b is None:
        raise ContractViolation("a person's record names two rows of the store")
    if a == b:
        return ()
    return _record(conn, a, b, actor=actor, act=act, act_ref=act_ref, came_keys=came_keys)


def _record(
    conn: Connection,
    a: uuid.UUID,
    b: uuid.UUID,
    *,
    actor: str,
    act: str,
    act_ref: str,
    came_keys: Iterable[NameKey] = (),
) -> tuple[int, ...]:
    """The record of two different rows that stand, under their locks."""
    came = frozenset((str(lang), str(key)) for lang, key in came_keys)
    if came and act != "unmerge":
        raise ContractViolation("only an unmerge leaves out what came with the merge")
    # the parameter entity_a is the survivor, whichever column it lands in
    units = {a: tuple(u for u in _units(conn, a) if (u[1], u[2]) not in came), b: _units(conn, b)}
    keys = {a: tuple(k for k in _members(conn, a) if k not in came), b: _members(conn, b)}
    first, second = ordered_pair(a, b)
    return _write(
        conn,
        PersonRecord(
            None,
            first,
            second,
            act,
            act_ref,
            units[first],
            units[second],
            keys[first],
            keys[second],
        ),
        actor=actor,
    )[1]


#: One decision is written once (W-4): by the act it came from and the record it takes the place of, whether it still stands or
#: was lifted since, and whether or not it has a row by names. A scan of km.link_decisions (no index by act, as
#: PERSON_RECORDS_SQL), asked only where a person acts.
_WRITTEN_SQL = text(
    "SELECT l.decision_id FROM km.link_decisions l WHERE l.mode = 'person'"
    " AND l.evidence -> 'extra' -> 'person_different' ->> 'act_ref' = :ref"
    " AND CAST(l.evidence -> 'extra' -> 'person_different' ->> 'replaces' AS bigint) IS NOT DISTINCT FROM"
    " CAST(:replaces AS bigint) ORDER BY l.decision_id LIMIT 1"
)
_ROWS_OF_SQL = text(
    "SELECT distinct_id FROM km.entity_distinct WHERE decision_id = :d AND source = 'person' ORDER BY distinct_id"
)


def _write(conn: Connection, record: PersonRecord, *, actor: str) -> tuple[int, tuple[int, ...]]:
    """One record and its rows by names, and the audit row; (its id, the ids of its rows). One that the same act wrote already
    is given back as it is: a repeated call never makes a lifted decision stand again."""
    said = conn.execute(_WRITTEN_SQL, {"ref": record.act_ref, "replaces": record.replaces}).scalar()
    if said is not None:
        return said, tuple(conn.execute(_ROWS_OF_SQL, {"d": said}).scalars())
    key_a = _own_key(conn, record.entity_a, record.keys_a)
    key_b = _own_key(conn, record.entity_b, record.keys_b)
    cell = merge_cell_of(key_a[0], key_b[0]) or NO_CELL
    evidence = record.evidence()
    decision = conn.execute(
        _INSERT_RECORD_SQL,
        {
            "a": record.entity_a,
            "b": record.entity_b,
            "la": key_a[0],
            "ka": key_a[1],
            "lb": key_b[0],
            "kb": key_b[1],
            "cell": cell,
            "evidence": json.dumps(evidence.as_json(), sort_keys=True, ensure_ascii=False),
            "hash": evidence_hash(evidence),
        },
    ).scalar_one()
    pairs = (
        distinct_key_pairs(key_a, record.keys_a, key_b, record.keys_b, by_person=True)
        if record.keys_a and record.keys_b
        else ()
    )
    written = [
        conn.execute(
            _INSERT_PERSON_ROW_SQL,
            {
                "la": la,
                "ka": ka,
                "lb": lb,
                "kb": kb,
                "cell": cell,
                "decision": decision,
                "actor": actor,
            },
        ).scalar_one()
        for (la, ka), (lb, kb) in pairs
    ]
    _audit(
        conn,
        actor,
        "entity.distinct.record",
        {
            "decision_id": decision,
            "entity_a": str(record.entity_a),
            "entity_b": str(record.entity_b),
            "act": record.act,
            "act_ref": record.act_ref,
            "replaces": record.replaces,
            "rows": len(written),
            "units_a": len(record.units_a),
            "units_b": len(record.units_b),
        },
    )
    return decision, tuple(sorted(written))


def record_rejected_pair(
    conn: Connection,
    left: str | uuid.UUID | None,
    right: str | uuid.UUID | None,
    *,
    item_id: str | uuid.UUID,
    actor: str,
    graph: GraphLevers | None,
) -> tuple[int, ...]:
    """A person's ONE reject of an entity_merge review item (S-6), as :func:`record_person_different` records it: only where
    the item's two entities, each followed to the row that stands, are two live rows; else ``()``, as behind the gate, where
    no statement runs (the item closes as it always did). FOLLOWED FROM THE ITEM's OWN TWO IDS UNDER THE LOCKS: the row one of
    them stood in a moment ago may have been taken apart meanwhile, and it is the two of the ITEM he spoke of."""
    if not ledger_read(graph) or not left or not right:
        return ()
    a, b = _stand_locked(conn, uuid.UUID(str(left)), uuid.UUID(str(right)), live=True)
    if a is None or b is None or a == b:
        return ()
    return _record(conn, a, b, actor=actor, act="reject", act_ref=f"item:{item_id}")


_RECORD_ROW_SQL = text(
    "SELECT entity_a, entity_b, reverted_audit_id FROM km.link_decisions WHERE decision_id = :d AND mode = 'person'"
)
#: mode 'person': a machine's decision is never stamped with a person's revoke
_REVOKE_SQL = text(
    "UPDATE km.link_decisions SET reverted_audit_id = :r WHERE decision_id = :d AND mode = 'person'"
    " AND reverted_audit_id IS NULL"
)


def revoke_person_different(
    conn: Connection, decision_id: int, *, actor: str, graph: GraphLevers | None
) -> bool:
    """THE EXPLICIT REVOKE of one standing record of a person (`km graph distinct revoke`; FRAGMENT-P-ANCHOR r1.1 section 4):
    under the locks of the two rows where they live, its own 'entity.distinct.revoke' audit row (by 'command') and
    reverted_audit_id = that row's id. ``False``, and nothing written, when it was revoked already. ContractViolation: no
    person's record has this id (a machine's decision is never one)."""
    _require_ledger(graph)
    row = conn.execute(_RECORD_ROW_SQL, {"d": decision_id}).first()
    if row is None:
        raise ContractViolation(f"no person's record has the id {decision_id}")
    _stand_locked(conn, row.entity_a, row.entity_b)
    # the row's own lock too: a record whose two rows are gone from the store has no other
    again = conn.execute(text(_RECORD_ROW_SQL.text + " FOR UPDATE"), {"d": decision_id}).one()
    if again.reverted_audit_id is not None:
        return False
    audit_id = _audit(
        conn,
        actor,
        "entity.distinct.revoke",
        {"decision_id": decision_id, "by": "command", "merge_audit_id": None},
    )
    conn.execute(_REVOKE_SQL, {"r": audit_id, "d": decision_id})
    return True


# ------------------------------------------------------------------------------------- a person's own merge, and its undoing


@dataclass(frozen=True)
class Lift:
    """One standing record that a person's merge of two rows ends: the WHOLE of his two is joined (``part`` None), or a part
    changes sides and a successor takes its place."""

    record: PersonRecord
    part: PartChange | None

    @property
    def decision_id(self) -> int:
        assert self.record.decision_id is not None  # read from its row
        return self.record.decision_id


#: the records themselves, so that an explicit revoke of one waits for the merge, or is seen by it
_STILL_SQL = text(
    "SELECT decision_id FROM km.link_decisions WHERE decision_id = ANY(CAST(:ids AS bigint[])) AND mode = 'person'"
    " AND reverted_audit_id IS NULL ORDER BY decision_id FOR UPDATE"
)


def lifts_of(
    conn: Connection, winner: uuid.UUID, loser: uuid.UUID, *, graph: GraphLevers | None
) -> tuple[tuple[Lift, ...], tuple[int, ...]]:
    """What a PERSON's merge of ``winner`` and ``loser`` does to the records of the two (S-4, V-3), read BEFORE it moves
    anything, under both rows' locks: (those it ends, the ids of those that STAY). A carried record stays that is neither
    the whole of his two nor one a part of which changes sides (a unit of it is out of the store, or both sides have units
    in other rows), and so does one that cannot be read; he is told (D-2799; :func:`standing_notes`). Two empty ones, and no
    statement, behind the gate."""
    if not ledger_read(graph):
        return (), ()
    got = _carried(conn, winner, loser)
    ids = sorted({*got.ids, *got.unread} - {0})
    if not ids:
        return (), ()
    out: list[Lift] = []
    stay: list[int] = []
    for d in conn.execute(_STILL_SQL, {"ids": ids}).scalars():
        if d not in got.ids:
            stay.append(d)
            continue
        record, view = got.records[d], got.views[d]
        if whole_of_his_two(record, view, winner, loser):
            out.append(Lift(record, None))
        elif part := part_that_changes_sides(record, view, winner, loser):
            out.append(Lift(record, part))
        else:
            stay.append(d)
    return tuple(out), tuple(stay)


class MergeRef(dict[str, Any]):
    """The reversal record a merge returns, as its audit row holds it, and BESIDE it what only its caller is told: the
    records of a person that stand over the two after his merge (``stay``: untouched; ``successors``: written by it), and
    the id of that audit row. Never in the dict, which is what the reversal is handed."""

    audit_id: int = 0
    stay: tuple[int, ...] = ()
    successors: tuple[int, ...] = ()


def revoke_command(decision_id: int) -> str:
    return f"km graph distinct revoke {decision_id} --actor <name>"


def _note(decision_id: int, kind: str, message: str) -> dict[str, Any]:
    command = revoke_command(decision_id)
    return {
        "decision_id": decision_id,
        "kind": kind,
        "message": f"{message} To lift it: {command}",
        "command": command,
    }


def standing_notes(ref: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """WHAT A PERSON IS TOLD after his own merge (D-2799), on every path by which he merges: each record of DIFFERENT that
    still stands over the two, by its id, with what it does and the command that lifts it. ``[]`` where none does. Ids only."""
    if not isinstance(ref, MergeRef):
        return []
    return [
        _note(
            d,
            "stands",
            f"The merge is done, but record {d} ('these two are different') still stands: the system could not confirm that"
            " these two entries hold all that it names. While it stands, later documents are not joined automatically under a name both sides had, and"
            " no machine merges the two sides.",
        )
        for d in ref.stay
    ] + [
        _note(
            d,
            "successor",
            f"The merge is done, and record {d} now stands in place of 'these two are different': the part you merged has"
            " changed sides, and no machine joins it to the rest of what it came from.",
        )
        for d in ref.successors
    ]


def kept_apart_notes(decision_ids: Iterable[int]) -> list[dict[str, Any]]:
    """What a person is told of a batch accept that was sent back for these records (D-2799)."""
    return [
        _note(
            d,
            "kept_apart",
            f"Not merged: record {d} says that these two are different, and no batch or machine joins them while it stands.",
        )
        for d in decision_ids
        if d
    ]


def lift_ref(lifts: Sequence[Lift]) -> dict[str, list[int]]:
    """The records a merge ends, for its reversal record (the rows of km.link_decisions are the before-image: lifting one
    sets its reverted_audit_id alone)."""
    kinds = {
        "whole": [x.decision_id for x in lifts if x.part is None],
        "successor": [x.decision_id for x in lifts if x.part is not None],
    }
    return {k: v for k, v in kinds.items() if v}


def _revoke(conn: Connection, decision_id: int, audit_id: int, *, actor: str, by: str) -> None:
    require(by, PERSON_REVOKES, "a person's record: how it was lifted")
    conn.execute(_REVOKE_SQL, {"r": audit_id, "d": decision_id})
    _audit(
        conn,
        actor,
        "entity.distinct.revoke",
        {"decision_id": decision_id, "by": by, "merge_audit_id": audit_id},
    )


def lift(
    conn: Connection,
    lifts: Sequence[Lift],
    *,
    winner: uuid.UUID,
    loser: uuid.UUID,
    merge_audit_id: int,
    actor: str,
) -> tuple[int, ...]:
    """The end of a person's merge, in its transaction: each record of ``lifts`` (:func:`lifts_of`) lifted by it, and its
    successor written. The successors' ids."""
    written: list[int] = []
    for x in lifts:
        _revoke(
            conn,
            x.decision_id,
            merge_audit_id,
            actor=actor,
            by="merge" if x.part is None else "successor",
        )
        if x.part is not None:
            new = _successor(conn, x.record, x.part, winner, loser, f"audit:{merge_audit_id}")
            written.append(_write(conn, new, actor=actor)[0])
    return tuple(written)


def _successor(
    conn: Connection,
    old: PersonRecord,
    part: PartChange,
    winner: uuid.UUID,
    loser: uuid.UUID,
    act_ref: str,
) -> PersonRecord:
    """S-4 THE PART CHANGES SIDES: the old record with the units of ``part`` on the other side, and their keys there as well (the
    losing side keeps its keys: they only find the record). The receiving side's row is the survivor. The losing side keeps
    its own where that is another row, else its units alone say what carries it (``arms``). Called after the merge."""
    leaves: Side = part.side
    takes: Side = "b" if leaves == "a" else "a"
    moved = set(part.units)
    units = {
        leaves: tuple(u for u in old.units(leaves) if u not in moved),
        takes: tuple(sorted({*old.units(takes), *moved})),
    }
    keys = {
        leaves: old.keys(leaves),
        takes: tuple(sorted({*old.keys(takes), *((u[1], u[2]) for u in moved)})),
    }
    rest = stands(conn, old.entity(leaves)) if leaves in old.arms else None
    has_row = rest is not None and rest != winner
    row = {takes: winner, leaves: rest if rest is not None and has_row else loser}
    first, second = ordered_pair(row[takes], row[leaves])
    side: dict[uuid.UUID, Side] = {row[takes]: takes, row[leaves]: leaves}
    x, y = side[first], side[second]
    columns: tuple[tuple[Side, Side], ...] = (("a", x), ("b", y))
    return PersonRecord(
        None,
        first,
        second,
        "merge",
        act_ref,
        units[x],
        units[y],
        keys[x],
        keys[y],
        tuple(s for s, of in columns if of == takes or has_row),
        replaces=old.decision_id,
    )


#: The records a merge ended
_ENDED_SQL = text(
    "SELECT l.decision_id, l.entity_a, l.entity_b, l.evidence FROM km.link_decisions l"
    " WHERE l.decision_id = ANY(CAST(:ids AS bigint[])) AND l.mode = 'person' AND l.reverted_audit_id = :m"
    " ORDER BY l.decision_id FOR UPDATE"
)
#: the record that took another's place: 'merge' a successor, 'unmerge' the same one written again
_REPLACED_BY_SQL = text(
    "SELECT l.decision_id, l.reverted_audit_id, l.evidence -> 'extra' -> 'person_different' ->> 'act' AS act"
    " FROM km.link_decisions l WHERE l.mode = 'person'"
    " AND l.evidence -> 'extra' -> 'person_different' ->> 'replaces' = CAST(:d AS text) ORDER BY l.decision_id LIMIT 1"
)


def put_back(
    conn: Connection,
    ended: Mapping[str, Sequence[int]] | None,
    *,
    merge_id: int,
    undone_id: int,
    actor: str,
    graph: GraphLevers | None,
) -> tuple[int, ...]:
    """The undoing of a person's merge, whoever undoes it (D-2759): every record the merge ended (``ended``: its reversal
    record's) stands again as it was, WRITTEN AGAIN (its units, keys, rows and arms; act 'unmerge'; "replaces" the one it takes
    the place of), and the successor it was given is lifted. After the writer of his own unmerge, whose new record is the
    like of a record it covers: that one is not written twice. A successor that he has lifted on his own word since, or by
    joining the whole of it, is his later word: the old record stays lifted. ``merge_id``, ``undone_id``: the audit ids of
    the merge and of its reversal. Returns the new ids; ``()`` and no statement where the merge ended none, or behind the gate."""
    ids = [int(d) for k in ("whole", "successor") for d in (ended or {}).get(k) or ()]
    if not ids or not ledger_read(graph):
        return ()
    ref = f"audit:{undone_id}"
    said = conn.execute(_WRITTEN_SQL, {"ref": ref, "replaces": None}).scalar()
    new = _standing(conn, said) if said is not None else None
    out = []
    for r in conn.execute(_ENDED_SQL, {"ids": ids, "m": merge_id}).mappings().all():
        old = PersonRecord.from_row(**r)
        d = int(r["decision_id"])
        if d in ((ended or {}).get("successor") or ()):
            if not _take_back_successor(conn, d, undone_id, actor=actor):
                continue
        if new is not None and _covers(new, old):
            continue
        again = replace(old, decision_id=None, act="unmerge", act_ref=ref, replaces=d)
        out.append(_write(conn, again, actor=actor)[0])
    return tuple(out)


def _take_back_successor(conn: Connection, decision_id: int, undone_id: int, *, actor: str) -> bool:
    """Lift the successor of record ``decision_id``, or what it was written again as by the undoing of a later merge. False:
    he has lifted it since, so that the old one is not to stand either. One a part of which a later merge of his moved
    again was replaced in its turn: that last one is left as it is (it only splits), and the old one comes back."""
    after = conn.execute(_REPLACED_BY_SQL, {"d": decision_id}).first()
    while after is not None and after.reverted_audit_id is not None:
        after = conn.execute(_REPLACED_BY_SQL, {"d": after.decision_id}).first()
        if after is not None and after.act == "merge":
            return True
    if after is None:
        return False
    _revoke(conn, after.decision_id, undone_id, actor=actor, by="undone")
    return True


def _standing(conn: Connection, decision_id: int) -> PersonRecord | None:
    rows = conn.execute(text(PERSON_DECISIONS_SQL), {"decision_ids": [decision_id]}).mappings()
    return person_records(rows).get(decision_id)


def _covers(new: PersonRecord, old: PersonRecord) -> bool:
    """``new`` keeps apart all that ``old`` did: each side of the one within a side of the other, its names too."""

    def within(x: Side, y: Side) -> bool:
        return set(old.units(x)) <= set(new.units(y)) and set(old.keys(x)) <= set(new.keys(y))

    return (within("a", "a") and within("b", "b")) or (within("a", "b") and within("b", "a"))


# ------------------------------------------------------------------------------------------------- a person's records

#: The names an UNREADABLE standing record's own rows close (it reads WIDE, fail safe): its rows of two equal keys. Only
#: asked when such a record stands (never written by the writer, which builds a PersonRecord); a scan of km.entity_distinct
#: (no index on decision_id), never on a personal store (no grant).
_UNREADABLE_CLOSED_SQL = text(
    "SELECT decision_id, count(DISTINCT (language_a, name_key_a)) AS n FROM km.entity_distinct"
    " WHERE source = 'person' AND decision_id = ANY(CAST(:ids AS bigint[]))"
    " AND language_a = language_b AND name_key_a = name_key_b GROUP BY decision_id"
)


def _spread(view: RecordView) -> int:
    """The rows his two things are spread over beyond ONE A SIDE: for each side, its live carriers less one (a row that
    carries both sides is a carrier of each)."""
    return sum(max(0, len(c) - 1) for c in view.carriers)


def list_person_records(
    conn: Connection, *, graph: GraphLevers | None, standing_only: bool = True
) -> list[dict[str, Any]]:
    """EVERY RECORD OF A PERSON (FRAGMENT-P-ANCHOR r1.1 S-13 "A LIST"; CONTRACT-K3 3.7, 3.8 THE COST IS SEEN), READS ONLY:
    one dict a record, by decision id, the standing ones (``standing_only=False``: the revoked ones too, as history).

    THE GATE (S-11; lane L1b's CHOICE C-L1b-2, the frozen row's duty): with ``graph`` None, [graph].enabled off or off the
    corpus plane it RETURNS [] AND ISSUES NO STATEMENT. Otherwise PERSON_RECORDS_SQL (one scan of km.link_decisions), then
    ONE ANCHOR_CARRIERS_SQL over the standing records' ids (none when none stands), in the caller's transaction: no BEGIN,
    COMMIT, SET or lock here (`km status` hands a read-only transaction, the health check its own connection).

    EACH DICT carries km.graph.contract.person_list.PERSON_LIST_KEYS, which `km status` and graph.person_distinct count:
      decision_id   the record's km.link_decisions id
      state         BINDS_NOTHING when a side has no member key (S-10: it has no row by names, so no read ever finds it;
                    asked FIRST, since such a side can still be present by its row arm); else ANCHORED or WIDE
                    (distinct.record_state over its view: both sides present and no row carries both); an UNREADABLE
                    standing record (its evidence is not a person's record) reads WIDE, as every reader reads its hits
                    (fail safe); REVOKED for one kept as history
      names_closed  while WIDE, the names its rows of two equal keys close to every join by code (R4): the keys its two
                    sides share (keys_a & keys_b; of an unreadable record, its rows of two equal keys); 0 otherwise (an
                    ANCHORED record's row of equal keys is read as a machine's, one that binds nothing has no row, a
                    revoked one is not read)
      rows_minted   CHOICE C-L3ap-1, A READING OF THE STORE: no lane records a mint against a record (lane L2's label
                    vocab.PERSON_MINT is counted a document, without the decision id). It is the rows his two things
                    are spread over beyond one a side: for each side, its live carriers less one (:func:`_spread`), the
                    rows the unit stop and the commit's own batch mint. NOT IN IT: a LATER mention minted under a closed
                    name carries no side (L2's label counts it). IN IT although no mint made it: a live row that held a
                    mention of a side's unit when he decided (two things of one name in one document), a part split off
                    a carrier by a machine. 0 for a record that binds nothing (no read finds it), an unreadable one (no
                    units) and a revoked one
    and lane L3a's own (ids, counts and dates only; never a name, LANE.09): decided_at; reverted_audit_id; entity_a,
    entity_b (the record's two rows as he left them); act, act_ref, replaces (None when unreadable); readable; entry_a_now,
    entry_b_now (THE TWO ENTRIES NOW: each side's row followed through merged_into, when it is live and not retired and the
    side keeps its row arm; else None); carriers_a, carriers_b (the live rows that carry each side, sorted; [] for a revoked
    or an unreadable record). The actor is not carried: it is the act's audit row's (act_ref)."""
    if graph is None or not graph.enabled or current_plane() != "corpus":
        return []
    rows = conn.execute(text(PERSON_RECORDS_SQL)).mappings().all()
    parsed: dict[int, PersonRecord | None] = {}
    for r in rows:
        d = int(r["decision_id"])
        try:
            parsed[d] = PersonRecord.from_row(d, r["entity_a"], r["entity_b"], r["evidence"])
        except ContractViolation:
            parsed[d] = None
    standing = [int(r["decision_id"]) for r in rows if r["reverted_audit_id"] is None]
    readable: dict[int, PersonRecord] = {d: rec for d in standing if (rec := parsed[d]) is not None}
    carrier_rows: Sequence[RowMapping] = (
        conn.execute(text(ANCHOR_CARRIERS_SQL), {"decision_ids": sorted(readable)}).mappings().all()
        if readable
        else ()
    )
    views = record_views(readable, carrier_rows)
    now: dict[tuple[int, str], uuid.UUID] = {
        (int(c["decision_id"]), str(c["side"])): uuid.UUID(str(c["entity_id"]))
        for c in carrier_rows
        if c["unit_no"] is None and c["entity_id"] is not None
    }
    unreadable = sorted(d for d in standing if parsed[d] is None)
    closed_unreadable: dict[int, int] = (
        {
            int(x["decision_id"]): int(x["n"])
            for x in conn.execute(_UNREADABLE_CLOSED_SQL, {"ids": unreadable}).mappings()
        }
        if unreadable
        else {}
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        d = int(r["decision_id"])
        is_standing = r["reverted_audit_id"] is None
        if standing_only and not is_standing:
            continue
        rec = parsed[d]
        view = views.get(d) if is_standing else None
        names = minted = 0
        if not is_standing:
            state = REVOKED
        elif rec is None:
            state, names = WIDE, closed_unreadable.get(d, 0)
        elif not rec.keys_a or not rec.keys_b:
            state = BINDS_NOTHING
        else:  # a readable standing record: record_views gave it a view
            state = record_state(views[d])
            names = len(set(rec.keys_a) & set(rec.keys_b)) if state == WIDE else 0
            minted = _spread(views[d])
        out.append(
            {
                "decision_id": d,
                "state": state,
                "names_closed": names,
                "rows_minted": minted,
                "decided_at": r["decided_at"],
                "reverted_audit_id": r["reverted_audit_id"],
                "entity_a": r["entity_a"],
                "entity_b": r["entity_b"],
                "act": None if rec is None else rec.act,
                "act_ref": None if rec is None else rec.act_ref,
                "replaces": None if rec is None else rec.replaces,
                "readable": rec is not None,
                "entry_a_now": now.get((d, "a")) if view is not None else None,
                "entry_b_now": now.get((d, "b")) if view is not None else None,
                "carriers_a": sorted(view.carriers[0], key=str) if view is not None else [],
                "carriers_b": sorted(view.carriers[1], key=str) if view is not None else [],
            }
        )
    return out
