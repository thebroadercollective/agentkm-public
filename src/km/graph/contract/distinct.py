"""WHAT A RECORDED DIFFERENT BINDS (CONTRACT-K3 3.8 THE DISTINCT LEDGER and THE ANCHOR; controller D-2184, D-2211; a
PERSON's row read through its RECORD by CF-1d, FRAGMENT-P-ANCHOR r1.1 sections 1 .. 4, D-2262, D-2268, D-2275; INV.03,
INV.04 as signed, R-147-83; R-147-120; R-147-121). One rule for three lanes: L2 (the key join of resolve and relate, J-K,
and the hard-identifier bind), L3b (V-HUMAN, V-DIFF) and L3a (the plane, whose tables km.entity_distinct and
km.link_decisions are, and the merge).

A MEMBER KEY of a thing is a (language, name key) of one of its alias rows OR of a mention bound to it, as
:data:`km.graph.contract.fragments.MEMBER_KEYS_SQL` reads them, and nothing else does: a spelling two languages share
has ONE alias row, in one of them, and only the mentions carry the other (REVIEW-CF1b-FOLD2 MAJOR-A).

THE READ is :data:`km.graph.contract.fragments.DISTINCT_BLOCKS_SQL` with :func:`distinct_params`; each row of it is a
:class:`DistinctHit`. A MACHINE's row of two UNEQUAL keys is an ordinary 1.5.4 veto (but one that code recorded on a
year in ONE of the two names, which the link stage reads no more while [graph.link].year is "both", OI-1362:
km.graph.link.vetoes.rules:blocking_hits leaves it out before it asks this module). A MACHINE's row whose two keys are
EQUAL says only that two things share the name: in the link stage it blocks only the two entities of its own decision as
they stand now (:data:`~km.graph.contract.fragments.DECISION_PAIR_SQL`); in the key join it leaves the join to the guard.

A PERSON's ROW IS READ THROUGH ITS RECORD (THE ANCHOR). His decision is ONE km.link_decisions row of mode 'person'
(:class:`PersonRecord`) that remembers each of his two things by its UNITS, the (document sha256, language, name key) of
every mention bound to it when he decided, and by its row id while that row lives; his rows by names are only how the
record is FOUND. A live row CARRIES a side when it holds a mention of one of that side's units or is what that side's
row has become (:data:`~km.graph.contract.fragments.ANCHOR_CARRIERS_SQL`, :class:`RecordView`). A side is PRESENT when it
has a carrier or a document of one of its units is in the store. ANCHORED = both sides present and no row carries both;
WIDE otherwise (:func:`record_state`). What each binds:

* EVERY STATE: no merge by the machine joins a carrier of one side with a carrier of the other (THE CARRIER BLOCK,
  :func:`link_blocks`, and km.claims.merge's refusal, km.graph.errors.MergeRefusedByPerson); a mention whose own unit is one
  side's never joins by code a row that carries the other side, the rows the same commit has just written to included
  (THE UNIT STOP, :func:`key_join`, :func:`hard_id_stopped`; the commit's own writes are in the view, :func:`record_views`).
* WIDE (a side is absent, or one row carries both): today's rule by names stands: his row of two equal keys closes the
  name to every join by code and to the hard-identifier bind, and every pair his rows' names hit is blocked in the link
  stage.
* ANCHORED: beyond the unit stop his row of equal keys is read as a MACHINE's row of equal keys is (1.5.2: two or more
  live holders, the guard PASSED for exactly one; ONE holder, the guard PASSED); in the link stage a pair is blocked only
  when its two rows carry his two sides, and a SAME between a carrier of one side and a third row is applied only when a
  DIFFERENT stands between that row and every carrier of the other side (THE BOTH-SIDES RULE, :func:`both_sides_owed`).
* A person's hit whose record is missing or unreadable reads WIDE (fail safe), and so does EVERY person's hit when the
  caller gives no records: THE NEW ARGUMENTS' EMPTY DEFAULTS ARE TODAY's ANSWERS (D-2262), so that a caller built on
  today's call stays right and safe until it takes the two reads (R-1).
* His own MERGE of his two lifts the record by itself only when the two rows together hold the WHOLE of his two
  (:func:`whole_of_his_two`); a PART he joins to the other side changes sides in a successor record
  (:func:`part_that_changes_sides`); anything else only on his word. Lane L3a builds the acts.

WHAT IS STORED (:func:`distinct_key_pairs`). Two things that share a name usually do NOT have equal OWN keys (one of them
holds the shared name as an alias). Stored under their own keys alone, a DIFFERENT between them would not read as one
between namesakes, and the rule above would be bypassed. So every key the two sides SHARE is stored, on both sides; and
a PERSON's is stored under every pair of member keys of the two sides (of an alias row or of a bound mention), each row
with his record's decision_id, so that the record is found again whichever of its names a part of either is left with.
A name a side gains afterwards is not in his rows (S-8): it rides with the row that carries the side.

A MACHINE's ROW OF TWO UNEQUAL KEYS DOES NOT BIND THE KEY JOIN: the mention has one key, so a hit means that the holder
itself holds BOTH keys of the row, and the row cannot say which of them the mention means. The name the two things
shared has its own row of equal keys, and that one rules. For a machine's row this is right because no thing comes to
hold both names of a standing row except as its writer recorded it, by a PERSON's merge, which overrides a machine's
'different' (C-24), or by a SAME of the model on a pair whose one-sided year binds no more (OI-1362: the row stays, and
the thing that now holds both its names is right to). A person's row does not rest on that sentence: the unit stop holds his two apart whatever names a
row holds (C-39, C-43).

THE HARD-IDENTIFIER BIND of resolve and relate (1.5.2) is a join by code as well (:func:`hard_id_stopped`), and it can
reach an entity that does NOT hold the mention's key. The unit stop holds for it as for the key join; a PERSON's row of
equal keys stops it while its record is WIDE; a row of two unequal keys, a person's or a machine's, stops it in every
state when the entity does not hold the mention's key (the pair is handed over as G-HARDID). A machine's row of equal
keys does not: the identifier is positive evidence of its own.

Pure functions over what the caller read: no I/O, no model call, no text in any result (ids, keys, units).
"""

from __future__ import annotations

import enum
import json
import re
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, NamedTuple

from km.graph.contract.rows import Evidence, NameKey, ordered_key_pair
from km.graph.contract.vocab import DISTINCT_SOURCES, PERSON_ACTS, require
from km.graph.errors import ContractViolation

__all__ = [
    "ANCHORED",
    "PERSON_EVIDENCE_KEY",
    "WIDE",
    "DistinctHit",
    "Guard",
    "KeyHolder",
    "KeyJoin",
    "PartChange",
    "PersonRecord",
    "RecordView",
    "Unit",
    "both_sides_owed",
    "carried_records",
    "distinct_key_pairs",
    "distinct_params",
    "guard_reading",
    "hard_id_stopped",
    "key_join",
    "link_blocks",
    "part_that_changes_sides",
    "person_records",
    "record_state",
    "record_views",
    "whole_of_his_two",
]

#: A DOCUMENT-NAME UNIT (FRAGMENT-P-ANCHOR r1.1 S-1): (km.documents.sha256, the mention's language, its name key). Equal
#: after a rebuild, a re-ingest in place and a removal and return of the same bytes.
Unit = tuple[str, str, str]
Side = Literal["a", "b"]
#: The two states of a standing record (:func:`record_state`).
ANCHORED = "anchored"
WIDE = "wide"
#: The ONE key of a person's record under rows.Evidence.extra (one shape for every row of km.link_decisions, so that the
#: removal rule and the export parse it as any other).
PERSON_EVIDENCE_KEY = "person_different"
_SIDES: tuple[Side, Side] = ("a", "b")
_ACT_REF = re.compile(
    r"audit:[0-9]+|item:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)


def distinct_params(
    member_keys_a: Sequence[NameKey], member_keys_b: Sequence[NameKey]
) -> dict[str, Any]:
    """Bind parameters of DISTINCT_BLOCKS_SQL for two sets of (language, name key), in either order: a thing's are its
    MEMBER_KEYS_SQL rows. A MENTION is one key: ``distinct_params([key], holder_member_keys)``. An entity with no member
    key is not asked: no row of names can concern it, its hits are ``()``."""
    if not member_keys_a or not member_keys_b:
        raise ContractViolation("the distinct read needs a key on both sides")
    return {
        "languages_a": [lang for lang, _k in member_keys_a],
        "name_keys_a": [k for _lang, k in member_keys_a],
        "languages_b": [lang for lang, _k in member_keys_b],
        "name_keys_b": [k for _lang, k in member_keys_b],
    }


def distinct_key_pairs(
    key_a: NameKey,
    member_keys_a: Iterable[NameKey],
    key_b: NameKey,
    member_keys_b: Iterable[NameKey],
    *,
    by_person: bool,
) -> tuple[tuple[NameKey, NameKey], ...]:
    """The key pairs ONE recorded DIFFERENT between two things is stored under, one km.entity_distinct row each. The
    member keys are each side's MEMBER_KEYS_SQL rows (of an alias row or of a bound mention).

    A MACHINE's (all rows with its decision id): each key the two sides SHARE, on both sides of its row; the pair of
    their OWN keys when they share none. After a rebuild or a split it is decided again; so is a pair that shared its key
    by a mention alone, once that mention's passage is gone.

    A PERSON's (all rows with his record's decision id; the keys of :class:`PersonRecord`): EVERY pair of a member key of
    one side with a member key of the other (the shared keys are the pairs of two equal keys among them), so that the
    record is found again whichever of its names a part of either is left with: a rebuild mints one row a name before the
    link stage joins them, and a detach or an unmerge leaves a part of a side under one name. What the rows bind is the
    record's (its units and carriers), not the names'. While the record is WIDE: where the sides share a name and one of
    them has a further one, (shared name, further name) is among the pairs, two names of ONE side, and a separate row that
    holds only one of the two is then kept apart from that side's other name too. The split side (INV.04).

    Sorted, unique; each pair ordered as the table stores it."""
    members_a, members_b = {key_a, *member_keys_a}, {key_b, *member_keys_b}
    if by_person:
        pairs = {ordered_key_pair(a, b) for a in members_a for b in members_b}
    else:
        pairs = {ordered_key_pair(k, k) for k in members_a & members_b}
        if not pairs:
            pairs.add(ordered_key_pair(key_a, key_b))
    return tuple(sorted(pairs))


@dataclass(frozen=True)
class DistinctHit:
    """One row of DISTINCT_BLOCKS_SQL: a recorded DIFFERENT that stands between a member of one side and a member of the
    other. ``same_key``: its own two keys are equal, so it cannot say which two things it meant. A person's hit
    (``by_person``) is read through its record, :attr:`decision_id`."""

    distinct_id: int
    source: str
    decision_id: int | None
    same_key: bool

    def __post_init__(self) -> None:
        require(self.source, DISTINCT_SOURCES, "entity_distinct.source")

    @property
    def by_person(self) -> bool:
        return self.source == "person"


# -------------------------------------------------------------------------------------------------- a person's record


def _side(value: Any) -> Side:
    if value == "a":
        return "a"
    if value == "b":
        return "b"
    raise ContractViolation("a side is 'a' or 'b'")


def _units(value: Any, what: str) -> tuple[Unit, ...]:
    out: list[Unit] = []
    for u in value or ():
        if isinstance(u, str) or not isinstance(u, Sequence) or len(u) != 3:
            raise ContractViolation(
                f"a person's record: {what} holds (sha256, language, name key) triples"
            )
        sha, lang, key = (str(x) for x in u)
        if not (sha and lang and key):
            raise ContractViolation(f"a person's record: {what}: an empty part")
        out.append((sha, lang, key))
    got = tuple(out)
    if got != tuple(sorted(set(got))):
        raise ContractViolation(f"a person's record: {what} sorted (code point) and unique")
    return got


def _keys(value: Any, what: str) -> tuple[NameKey, ...]:
    out: list[NameKey] = []
    for k in value or ():
        if isinstance(k, str) or not isinstance(k, Sequence) or len(k) != 2:
            raise ContractViolation(f"a person's record: {what} holds (language, name key) pairs")
        lang, key = (str(x) for x in k)
        if not (lang and key):
            raise ContractViolation(f"a person's record: {what}: an empty part")
        out.append((lang, key))
    got = tuple(out)
    if got != tuple(sorted(set(got))):
        raise ContractViolation(f"a person's record: {what} sorted (code point) and unique")
    return got


def _array(p: Mapping[str, Any], key: str) -> list[Any]:
    """A field of the record that ANCHOR_CARRIERS_SQL reads with jsonb_array_elements: a JSON ARRAY and nothing else. A
    null, an object, a number or a string there makes that statement RAISE (it would fail every read of the carriers
    that asks for the record), so such a record does not parse: it is unreadable, reads WIDE (fail safe) and is not
    asked."""
    v = p[key]
    if not isinstance(v, list):
        raise ContractViolation(f"a person's record: {key} is a list")
    return v


@dataclass(frozen=True)
class PersonRecord:
    """ONE DECISION OF A PERSON THAT TWO ROWS DIFFER (CONTRACT-K3 3.8 THE ANCHOR; FRAGMENT-P-ANCHOR r1.1 section 3 THE
    RECORD): a km.link_decisions row of mode 'person', verdict 'different', veto 'v_human', whose evidence holds, under
    rows.Evidence.extra[:data:`PERSON_EVIDENCE_KEY`], each side's UNITS and MEMBER KEYS and which sides keep a row arm.
    ``entity_a`` / ``entity_b`` are the row's two columns (side "a" is entity_a's). ``decision_id`` is None only for a
    record not yet written."""

    decision_id: int | None
    entity_a: uuid.UUID
    entity_b: uuid.UUID
    act: str
    act_ref: str
    units_a: tuple[Unit, ...] = ()
    units_b: tuple[Unit, ...] = ()
    keys_a: tuple[NameKey, ...] = ()
    keys_b: tuple[NameKey, ...] = ()
    #: the sides whose row id is read as a carrier: both, but for the losing side of a successor whose row was one of
    #: the two merged (then its units decide)
    arms: tuple[Side, ...] = ("a", "b")
    #: the decision id this record takes the place of (a successor, or an old record written again by his unmerge)
    replaces: int | None = None

    def __post_init__(self) -> None:
        if self.entity_a == self.entity_b:
            raise ContractViolation("a person's record names two different rows")
        require(self.act, PERSON_ACTS, "a person's record: act")
        if _ACT_REF.fullmatch(self.act_ref) is None:
            raise ContractViolation("a person's record: act_ref is 'audit:<id>' or 'item:<uuid>'")
        for name in ("units_a", "units_b"):
            _units(getattr(self, name), name)
        for name in ("keys_a", "keys_b"):
            _keys(getattr(self, name), name)
        if self.arms != tuple(sorted({_side(s) for s in self.arms})):
            raise ContractViolation("a person's record: arms is a sorted subset of ('a', 'b')")

    def units(self, side: Side) -> tuple[Unit, ...]:
        return self.units_a if side == "a" else self.units_b

    def keys(self, side: Side) -> tuple[NameKey, ...]:
        return self.keys_a if side == "a" else self.keys_b

    def entity(self, side: Side) -> uuid.UUID:
        return self.entity_a if side == "a" else self.entity_b

    def evidence(self) -> Evidence:
        """The record's evidence (rows.Evidence: no chunk, claim or mention key; its evidence_hash is the decision row's)."""
        return Evidence(
            extra={
                PERSON_EVIDENCE_KEY: {
                    "act": self.act,
                    "act_ref": self.act_ref,
                    "replaces": self.replaces,
                    "units_a": [list(u) for u in self.units_a],
                    "units_b": [list(u) for u in self.units_b],
                    "keys_a": [list(k) for k in self.keys_a],
                    "keys_b": [list(k) for k in self.keys_b],
                    "arms": list(self.arms),
                }
            }
        )

    @classmethod
    def from_row(
        cls, decision_id: int, entity_a: Any, entity_b: Any, evidence: Mapping[str, Any] | str
    ) -> PersonRecord:
        """The record from a row of PERSON_DECISIONS_SQL / PERSON_RECORDS_SQL (``evidence`` = the decision row's
        evidence, rows.Evidence.as_json's shape). ContractViolation when it is not a person's record."""
        try:
            doc = json.loads(evidence) if isinstance(evidence, str) else evidence
            p = doc["extra"][PERSON_EVIDENCE_KEY]
            return cls(
                decision_id=int(decision_id),
                entity_a=uuid.UUID(str(entity_a)),
                entity_b=uuid.UUID(str(entity_b)),
                act=str(p["act"]),
                act_ref=str(p["act_ref"]),
                units_a=_units(_array(p, "units_a"), "units_a"),
                units_b=_units(_array(p, "units_b"), "units_b"),
                keys_a=_keys(p["keys_a"], "keys_a"),
                keys_b=_keys(p["keys_b"], "keys_b"),
                arms=tuple(_side(s) for s in _array(p, "arms")),
                replaces=None if p.get("replaces") is None else int(p["replaces"]),
            )
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ContractViolation("not a person's record") from exc


def _getter(r: Any) -> Callable[[str], Any]:
    return r.__getitem__ if isinstance(r, Mapping) else r.__getattribute__


def person_records(rows: Iterable[Any]) -> dict[int, PersonRecord]:
    """The records of rows of PERSON_DECISIONS_SQL (attributes or keys decision_id, entity_a, entity_b, evidence), by
    decision id. AN UNREADABLE ONE IS LEFT OUT, so that its hits read WIDE (fail safe; FRAGMENT-P-ANCHOR r1.1 section 3)."""
    out: dict[int, PersonRecord] = {}
    for r in rows:
        get = _getter(r)
        d = int(get("decision_id"))
        try:
            out[d] = PersonRecord.from_row(d, get("entity_a"), get("entity_b"), get("evidence"))
        except ContractViolation:
            continue
    return out


@dataclass(frozen=True)
class RecordView:
    """WHAT A STANDING RECORD SEES NOW (R-1): built by :func:`record_views` from ANCHOR_CARRIERS_SQL's rows, read in a
    statement begun after the caller's locks, plus the caller's OWN WRITES in this transaction (a commit's earlier mentions,
    S-12). ``carriers``: the live rows that carry side a / side b. ``present``: each side has a carrier or a document of one
    of its units in the store. ``holders``: unit -> the live rows that hold a bound mention of it (by unit only)."""

    decision_id: int
    carriers: tuple[frozenset[uuid.UUID], frozenset[uuid.UUID]]
    present: tuple[bool, bool]
    holders: Mapping[Unit, frozenset[uuid.UUID]] = field(default_factory=dict)

    def carries(self, side: Side) -> frozenset[uuid.UUID]:
        return self.carriers[_SIDES.index(side)]


#: What the rule takes of the records and of their views: in a sequence, or by decision id.
Records = Iterable[PersonRecord] | Mapping[int, PersonRecord]
Views = Iterable[RecordView] | Mapping[int, RecordView]


def record_views(
    records: Records, rows: Iterable[Any], *, own: Iterable[tuple[uuid.UUID, Unit]] = ()
) -> dict[int, RecordView]:
    """The views of ``records`` from ANCHOR_CARRIERS_SQL's ``rows`` (attributes or keys decision_id, side, unit_no,
    entity_id, doc_in_store) and ``own``: (row, unit) pairs this transaction has bound already (THE COMMIT's OWN BATCH:
    a join or a mint of an earlier mention of the same commit, for every standing record; S-12, C-43). A row of ``own`` holds
    its unit (it carries that unit's side), and its document is in the store. A BY ROW row counts for a side in the
    record's ``arms`` only. A record with no row in ``rows`` has no carrier and no document: WIDE."""
    recs: dict[int, PersonRecord] = {}
    for r in records.values() if isinstance(records, Mapping) else records:
        if r.decision_id is not None:
            recs[r.decision_id] = r
    holders: dict[int, dict[Unit, set[uuid.UUID]]] = {d: {} for d in recs}
    in_store: dict[int, set[Unit]] = {d: set() for d in recs}
    by_row: dict[int, tuple[set[uuid.UUID], set[uuid.UUID]]] = {d: (set(), set()) for d in recs}
    for raw in rows:
        get = _getter(raw)
        d = get("decision_id")
        rec = recs.get(d)
        if rec is None:
            continue
        side = _side(get("side"))
        entity_id, unit_no = get("entity_id"), get("unit_no")
        if unit_no is None:  # BY ROW
            if entity_id is not None and side in rec.arms:
                by_row[d][_SIDES.index(side)].add(uuid.UUID(str(entity_id)))
            continue
        units = rec.units(side)
        if not 1 <= int(unit_no) <= len(units):
            raise ContractViolation("a carrier row names a unit the record does not have")
        u = units[int(unit_no) - 1]
        got = holders[d].setdefault(u, set())
        if entity_id is not None:
            got.add(uuid.UUID(str(entity_id)))
        if get("doc_in_store"):
            in_store[d].add(u)
    for entity_id, u in own:
        for d, rec in recs.items():
            if u in rec.units_a or u in rec.units_b:
                holders[d].setdefault(u, set()).add(entity_id)
                in_store[d].add(u)
    out: dict[int, RecordView] = {}
    for d, rec in recs.items():
        held = {u: frozenset(s) for u, s in holders[d].items()}
        carriers: list[frozenset[uuid.UUID]] = []
        present: list[bool] = []
        for k, side in enumerate(_SIDES):
            c = set(by_row[d][k])
            for u in rec.units(side):
                c |= held.get(u, frozenset())
            carriers.append(frozenset(c))
            present.append(bool(c) or any(u in in_store[d] for u in rec.units(side)))
        out[d] = RecordView(d, (carriers[0], carriers[1]), (present[0], present[1]), held)
    return out


def record_state(view: RecordView) -> str:
    """ANCHORED (both sides present, no row carries both) or WIDE (FRAGMENT-P-ANCHOR r1.1 S-2)."""
    a, b = view.carriers
    if view.present[0] and view.present[1] and not (a & b):
        return ANCHORED
    return WIDE


class _Read(NamedTuple):
    record: PersonRecord
    view: RecordView
    state: str


def _reads(records: Records, views: Views) -> dict[int, _Read]:
    """Each record with a view, by decision id; one without either is not here (its hits read WIDE)."""
    vs: dict[int, RecordView] = {
        v.decision_id: v for v in (views.values() if isinstance(views, Mapping) else views)
    }
    out: dict[int, _Read] = {}
    for r in records.values() if isinstance(records, Mapping) else records:
        v = vs.get(r.decision_id) if r.decision_id is not None else None
        if r.decision_id is not None and v is not None:
            out[r.decision_id] = _Read(r, v, record_state(v))
    return out


def _read_of(h: DistinctHit, reads: Mapping[int, _Read]) -> _Read | None:
    """A person's hit's record and view; ``None`` (it reads WIDE) when its record is missing or unreadable."""
    return reads.get(h.decision_id) if h.decision_id is not None else None


def _wide(h: DistinctHit, reads: Mapping[int, _Read]) -> bool:
    """A person's hit reads WIDE when its record is WIDE, or missing, or unreadable (fail safe)."""
    got = _read_of(h, reads)
    return got is None or got.state == WIDE


def _unit_stopped(
    unit: Unit | None, hits: Iterable[DistinctHit], reads: Mapping[int, _Read]
) -> frozenset[uuid.UUID]:
    """THE UNIT STOP (R2, every state): the rows a mention of ``unit`` never joins by code, those that carry the side
    OTHER than a side its unit is in, for every record a person's hit leads to."""
    if unit is None:
        return frozenset()
    out: set[uuid.UUID] = set()
    seen: set[int] = set()
    for h in hits:
        got = _read_of(h, reads) if h.by_person else None
        if got is None or h.decision_id in seen:
            continue
        seen.add(got.view.decision_id)
        for k, side in enumerate(_SIDES):
            if unit in got.record.units(side):
                out |= got.view.carriers[1 - k]
    return frozenset(out)


# ------------------------------------------------------------------------------------------------------- the link stage


def link_blocks(
    hits: Iterable[DistinctHit],
    entity_a: uuid.UUID,
    entity_b: uuid.UUID,
    decided: Mapping[int, tuple[uuid.UUID, uuid.UUID]],
    records: Records = (),
    views: Views = (),
) -> tuple[DistinctHit, ...]:
    """The hits that BLOCK the pair in the link stage, in the order given (R-4). V-HUMAN = one of them is a person's;
    V-DIFF = any other.

    A PERSON's hit blocks when its record's two sides are carried by the two rows (THE CARRIER BLOCK, every state), or
    while its record is WIDE (missing or unreadable included): with no ``records`` / ``views`` every person's hit blocks,
    today's answer. ``records`` / ``views``: the person's hits' records (PERSON_DECISIONS_SQL) and their views
    (:func:`record_views`). ``decided``: the rows of DECISION_PAIR_SQL for the hits' decision ids: decision_id -> the two
    live entities it stands for today. A MACHINE row of equal keys whose decision is not there (no decision id, or an
    entity of it is gone: after a rebuild) blocks nothing by itself: the pair meets the cached decision or is decided
    again. A MACHINE row of two unequal keys: 1.5.4 as written."""
    pair = {entity_a, entity_b}
    if len(pair) != 2:
        raise ContractViolation("a pair needs two different subject rows")
    reads = _reads(records, views)

    def binds(h: DistinctHit) -> bool:
        if h.by_person:
            got = _read_of(h, reads)
            if got is None or got.state == WIDE:
                return True
            ca, cb = got.view.carriers
            return (entity_a in ca and entity_b in cb) or (entity_a in cb and entity_b in ca)
        if not h.same_key:
            return True
        return h.decision_id is not None and set(decided.get(h.decision_id, ())) == pair

    return tuple(h for h in hits if binds(h))


def both_sides_owed(
    entity_a: uuid.UUID, entity_b: uuid.UUID, records: Records, views: Views
) -> tuple[tuple[uuid.UUID, uuid.UUID], ...]:
    """THE BOTH-SIDES RULE (R5; R-5; the link stage only): the pairs (third row, carrier) on which a DIFFERENT must stand
    before lane L3a applies a SAME between ``entity_a`` and ``entity_b``. For each ANCHORED record of ``records`` (the
    person's records the pair's names hit, with their views) of which exactly one of the two rows carries a side and the
    other carries neither: (that other row, each carrier of the opposite side). WHAT COUNTS AS DIFFERENT (the caller's): a
    model's DIFFERENT, an evidence veto, a ledger row that BLOCKS the pair (:func:`link_blocks`; a hit by names alone does
    not); not v_hold, not v_cell. Asked again each time, never remembered (C-19). A WIDE record owes nothing: its hit blocks
    the pair. Sorted (by the ids' text), unique."""
    if entity_a == entity_b:
        raise ContractViolation("a pair needs two different subject rows")
    out: set[tuple[uuid.UUID, uuid.UUID]] = set()
    for got in _reads(records, views).values():
        if got.state != ANCHORED:
            continue
        ca, cb = got.view.carriers
        for x, y in ((entity_a, entity_b), (entity_b, entity_a)):
            if y in ca or y in cb:
                continue
            for mine, other in ((ca, cb), (cb, ca)):
                if x in mine:
                    out |= {(y, o) for o in other}
    return tuple(sorted(out, key=lambda p: (str(p[0]), str(p[1]))))


# ------------------------------------------------------------------------------------------------- a person's merge


def carried_records(
    entity_a: uuid.UUID, entity_b: uuid.UUID, records: Records, views: Views
) -> tuple[int, ...]:
    """The standing records (of ``records``, with their views) whose TWO SIDES the two rows carry, one each, in ANY state:
    the records a MERGE of the two concerns (FRAGMENT-P-ANCHOR r1.1 V-2, V-3, S-6). A machine's merge of such two is
    refused (km.graph.errors.MergeRefusedByPerson, THE CARRIER BLOCK); a person's merge asks :func:`whole_of_his_two`, then
    `lift`, then :func:`part_that_changes_sides` of each; a batch accept of such two is sent back ("decide it one at a
    time"). A record whose names alone the two rows' names hit concerns neither: it stays and binds nothing new. Sorted."""
    if entity_a == entity_b:
        raise ContractViolation("a pair needs two different subject rows")
    out = []
    for d, got in _reads(records, views).items():
        ca, cb = got.view.carriers
        if (entity_a in ca and entity_b in cb) or (entity_a in cb and entity_b in ca):
            out.append(d)
    return tuple(sorted(out))


def whole_of_his_two(
    record: PersonRecord, view: RecordView, winner: uuid.UUID, loser: uuid.UUID
) -> bool:
    """FRAGMENT-P-ANCHOR r1.1 S-4 WHOLE, asked by a PERSON's merge of ``winner`` and ``loser`` (V-3), before the merge moves
    anything, for a standing record the two rows carry: (i) the two rows TOGETHER hold a bound mention of EVERY unit of both
    sides (a unit out of the store fails it), and (ii) no other live row holds a mention of any unit of either side. Then,
    and only then, his merge revokes the record by itself. A side with no unit is never whole."""
    if not record.units_a or not record.units_b:
        return False
    two = {winner, loser}
    for u in {*record.units_a, *record.units_b}:
        held = view.holders.get(u, frozenset())
        if not held & two or held - two:
            return False
    return True


class PartChange(NamedTuple):
    """A PART CHANGES SIDES (FRAGMENT-P-ANCHOR r1.1 S-4): ``side`` = the side the units LEAVE (it has units in other live
    rows), ``units`` = the units of that side which the two merged rows alone hold, in the record's order."""

    side: Side
    units: tuple[Unit, ...]


def part_that_changes_sides(
    record: PersonRecord, view: RecordView, winner: uuid.UUID, loser: uuid.UUID
) -> PartChange | None:
    """FRAGMENT-P-ANCHOR r1.1 S-4, asked by a PERSON's merge for a record the two rows carry that it does NOT lift (not
    the whole of his two, not named in `lift`): where exactly ONE side has units that other live rows hold, and the merged
    rows alone hold at least one unit of that side, those units change sides in a SUCCESSOR record (its keys with them; the
    receiving side's row is the survivor; the losing side keeps its row arm unless that row is one of the two merged).
    ``None`` otherwise (both sides elsewhere, or neither, or no unit to move): the record stays."""
    two = {winner, loser}
    elsewhere = [
        {u for u in record.units(side) if view.holders.get(u, frozenset()) - two} for side in _SIDES
    ]
    if bool(elsewhere[0]) == bool(elsewhere[1]):
        return None
    k = 0 if elsewhere[0] else 1
    side = _SIDES[k]
    moved = tuple(
        u
        for u in record.units(side)
        if u not in elsewhere[k] and view.holders.get(u, frozenset()) & two
    )
    return PartChange(side, moved) if moved else None


# --------------------------------------------------------------------------------------------------------- the key join


class Guard(enum.StrEnum):
    """What the namesake guard (1.5.2 (ii)) says of a mention and one live holder of its key."""

    PASSED = "passed"  # READ, and neither the description nor the type speaks against the join
    FAILED = "failed"  # the namesake signal: the description or the type speaks against it
    UNREAD = "unread"  # it could not be read: no positive evidence (INV.04), so it never counts as passed


def guard_reading(*, namesake: bool, read: bool) -> Guard:
    """The guard's reading from what it computed or, in replay mode, from the logged
    :class:`km.graph.contract.replay.GuardOutcome`. ``namesake``: the signal spoke. ``read``: the descriptions could be
    compared, that is a finite vector on both sides, a description that is not empty, and a threshold
    ([resolution].homonym_min_cosine). An entity minted with an empty description HAS a vector and gives a cosine that
    says nothing (src/km/claims/decide.py ``desc_len``): not read."""
    if namesake:
        return Guard.FAILED
    return Guard.PASSED if read else Guard.UNREAD


def hard_id_stopped(
    hits: Iterable[DistinctHit],
    *,
    holds_key: bool,
    unit: Unit | None = None,
    entity_id: uuid.UUID | None = None,
    records: Records = (),
    views: Views = (),
) -> bool:
    """True iff a recorded DIFFERENT stops the hard-identifier bind of a mention to an entity (R-3). ``hits``: the
    DISTINCT_BLOCKS_SQL rows of the mention's one key against EVERY member key of the entity; ``holds_key``: the mention's
    key is one of the entity's member keys (MEMBER_KEYS_SQL). (i) THE UNIT STOP: the mention's own ``unit`` is a side's
    and ``entity_id`` carries the other (the commit's own writes are in ``views``); (ii) a person's row of equal keys
    while its record is WIDE; (iii) in every state a row of two unequal keys, a person's or a machine's, when the entity
    does not hold the mention's key. A machine's row of equal keys does not stop it. With no ``records`` / ``views`` every
    person's hit reads WIDE: today's answer."""
    hits = tuple(hits)
    reads = _reads(records, views)
    for h in hits:
        if not h.same_key:
            if not holds_key:
                return True
        elif h.by_person and _wide(h, reads):
            return True
    return entity_id is not None and entity_id in _unit_stopped(unit, hits, reads)


@dataclass(frozen=True)
class KeyHolder:
    """One LIVE entity that holds the mention's key: a row of :func:`km.graph.contract.fragments.key_holders_sql` (that
    (language, name key) is one of its member keys, by an alias row or by a bound mention ALONE, C-30; not merged away,
    and passing the standing predicate: a 'holder' or a 'retired' row is never one, AL-2.5), with what lane L2 read of
    it. EVERY row of that statement is given, its guard read in the same way whichever holds the key for it."""

    entity_id: uuid.UUID
    guard: Guard
    #: DISTINCT_BLOCKS_SQL asked for the mention's one key against EVERY member key of this entity (MEMBER_KEYS_SQL)
    hits: tuple[DistinctHit, ...] = ()
    #: another code veto of 1.5.4 stands between the mention and this entity (1.5.2 (i)); lane L2 reads it
    vetoed: bool = False


@dataclass(frozen=True)
class KeyJoin:
    """The answer for one mention. ``join``: the entity it joins by code, or ``None``: the surface is minted as its own
    row and handed over as G-NAMESAKE against each of ``propose`` (the link stage's vetoes answer there), counted. ``why``:
    where a PERSON's record turned a join into a mint, the reason lane L2 counts under vocab.PERSON_MINT (one of
    vocab.PERSON_MINT_REASONS: 'unit_stop', 'closed_name', 'guard'); not part of the answer's equality."""

    join: uuid.UUID | None
    propose: tuple[uuid.UUID, ...] = ()
    why: str | None = field(default=None, compare=False)


def _plain(holders: Sequence[KeyHolder], eq: Callable[[KeyHolder], bool]) -> KeyHolder | None:
    """1.5.2 over the live holders: ONE holder joins unless a veto stands or the guard FAILED, and only if it PASSED where
    ``eq`` (a row of two equal keys stands for the key); TWO OR MORE: the one for which the guard PASSED, if exactly one
    and no veto stands against it."""
    if len(holders) == 1:
        (only,) = holders
        agrees = only.guard is Guard.PASSED if eq(only) else only.guard is not Guard.FAILED
        return only if agrees and not only.vetoed else None
    passed = [h for h in holders if h.guard is Guard.PASSED]
    return passed[0] if len(passed) == 1 and not passed[0].vetoed else None


def key_join(
    holders: Sequence[KeyHolder],
    *,
    unit: Unit | None = None,
    records: Records = (),
    views: Views = (),
) -> KeyJoin:
    """J-K for one mention on the CORPUS plane, over the live holders of its key (1.5.2 with the rule of D-2184 and
    CF-1d's R-2). Lane L2 asks it TWICE, in prepare and again in its commit after it has taken the M31 advisory lock of
    the entity it would join, with its records and carriers read again then and the commit's own writes added (CONTRACT-K3
    3.8 L2 ASKS TWICE). ``unit``: the mention's own (document sha256, language, name key). ``records`` / ``views``: the
    person's hits' records and their views (R-1); with neither, every person's hit reads WIDE: today's answer.

    * no live holder: a new row, nothing to propose (a thing whose document was removed holds no key);
    * a person's record that is WIDE (or missing) with a row of two equal keys for the mention's key: NO JOIN BY CODE,
      one live holder or several (the closed name, D-2211);
    * otherwise 1.5.2, a row of two equal keys (a machine's, or an ANCHORED person's) read as a machine's is: ONE holder
      joins only if the guard PASSED where such a row stands, unless a veto or the namesake signal speaks where none
      stands (a guard that could not be read does not speak, as today); TWO OR MORE: the one for which the guard PASSED,
      if that is exactly one and no veto stands against it;
    * THE UNIT STOP, every state: a join to a row that carries the side OTHER than a side of the mention's unit is a mint.

    A person's record only ever turns a join into a mint, never the reverse and never a join to another row."""
    ids = [h.entity_id for h in holders]
    if len(set(ids)) != len(ids):
        raise ContractViolation("a live holder is given once")
    propose = tuple(sorted(ids, key=str))
    reads = _reads(records, views)
    hits = [h for holder in holders for h in holder.hits]
    # a row of equal keys is read for the MENTION's key, so it is a hit of every holder alike
    if any(h.same_key and h.by_person and _wide(h, reads) for h in hits):
        return KeyJoin(None, propose, "closed_name")
    stopped = _unit_stopped(unit, hits, reads)
    machine = _plain(holders, lambda x: any(h.same_key and not h.by_person for h in x.hits))
    ruled = _plain(holders, lambda x: any(h.same_key for h in x.hits))
    if machine is not None and machine.entity_id in stopped:
        return KeyJoin(None, propose, "unit_stop")
    if ruled is None:
        return KeyJoin(None, propose, "guard" if machine is not None else None)
    if ruled.entity_id in stopped:
        return KeyJoin(None, propose, "unit_stop")
    return KeyJoin(ruled.entity_id)
