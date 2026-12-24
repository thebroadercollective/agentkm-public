"""WHAT L1's TWO READERS COUNT OF A PERSON's RECORDS (K3 lane L1b; FRAGMENT-P-ANCHOR r1.1 section 2 "A LIST", section 6
"L1b: `km status` three counts; the health check graph.person_distinct"; CONTRACT-K3 3.8 THE COST IS SEEN).

Lane L3a's ``km.graph.link.distinct:list_person_records`` (its frozen row, CONTRACT-K3 3.7) returns ONE DICT A RECORD. Its
other keys are lane L3a's (CHOICE C-L3ap-3: the date, the act, the two entries now, the carriers by id; no name); the keys
below are the ones `km status` and the health read count, fixed here before lane L3a built the list, so both sides code
against one shape:

  decision_id   int: the record's km.link_decisions id
  state         :data:`ANCHORED` | :data:`WIDE` (the list's "BY NAME") | :data:`BINDS_NOTHING` ("binds nothing: no name",
                S-10) for a standing record; :data:`REVOKED` for one kept as history (only with ``standing_only=False``)
  names_closed  int >= 0: the name keys it closes to a join by code
  rows_minted   int >= 0: lane L3a's reading of the store (CHOICE C-L3ap-1, D-2520): the live rows its two sides are
                spread over beyond one a side; NOT a count of mints (a later mention minted under a closed name carries
                no side). Shown as "extra rows carry their sides"

THE THREE COUNTS of `km status` (FRAGMENT-P-ANCHOR r1.1 section 6, CONTRACT-K3 3.8): standing records (anchored / by name,
and those that bind nothing), names closed, the extra rows that carry their sides (rows_minted): :func:`person_list_counts`.
Both sums are a record each: a name two records close, or a row two records' sides share, counts once a record.

:data:`ATTENTION_STATES` is L1b's reading of "WARN, never FAIL" (the fragment names the level, not its trigger): a standing
record that is NOT anchored. A WIDE record closes its names to every later join by code (R4, THE FALLBACK), and one that
binds nothing keeps nothing apart while its person believes it does; an anchored record acts on its own units only.

Pure: no I/O, no lever. A dict without these keys, or with a value outside its set, raises ContractViolation (the
reader's UNKNOWN or WARN row: never a silent count). Ids and counts only (LANE.09).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from km.graph.contract.distinct import ANCHORED, WIDE
from km.graph.errors import ContractViolation

__all__ = [
    "ATTENTION_STATES",
    "BINDS_NOTHING",
    "PERSON_LIST_KEYS",
    "PERSON_LIST_STATES",
    "REVOKED",
    "STANDING_STATES",
    "PersonListCounts",
    "person_list_counts",
]

#: A standing record with no member key on a side (FRAGMENT-P-ANCHOR r1.1 S-10): never found by a read.
BINDS_NOTHING = "binds_nothing"
#: A record revoked (reverted_audit_id set), listed as history.
REVOKED = "revoked"

STANDING_STATES: tuple[str, ...] = (ANCHORED, WIDE, BINDS_NOTHING)
PERSON_LIST_STATES: tuple[str, ...] = (*STANDING_STATES, REVOKED)

#: The keys every dict of list_person_records carries (others are lane L3a's).
PERSON_LIST_KEYS: tuple[str, ...] = ("decision_id", "state", "names_closed", "rows_minted")

#: L1b's trigger of graph.person_distinct's WARN (and of the `km status` line's '!'): a standing record in one of these.
ATTENTION_STATES: tuple[str, ...] = (WIDE, BINDS_NOTHING)


def _count(value: Any, key: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ContractViolation(f"a person's record in the list: {key} is a count (int >= 0)")
    return value


@dataclass(frozen=True)
class PersonListCounts:
    """The counts of one list: records by state, and the names closed and the extra rows that carry their sides
    (rows_minted) under the STANDING ones."""

    anchored: int = 0
    by_name: int = 0
    binds_nothing: int = 0
    revoked: int = 0
    names_closed: int = 0
    rows_minted: int = 0

    @property
    def standing_records(self) -> int:
        return self.anchored + self.by_name + self.binds_nothing

    @property
    def attention(self) -> int:
        """Standing records in :data:`ATTENTION_STATES`."""
        return self.by_name + self.binds_nothing

    def as_dict(self) -> dict[str, int]:
        return {
            "standing": self.standing_records,
            "anchored": self.anchored,
            "by_name": self.by_name,
            "binds_nothing": self.binds_nothing,
            "names_closed": self.names_closed,
            "rows_minted": self.rows_minted,
            "revoked": self.revoked,
        }


def person_list_counts(records: Iterable[Mapping[str, Any]]) -> PersonListCounts:
    """Count the dicts of ``list_person_records``. ContractViolation on a missing key, a state outside
    :data:`PERSON_LIST_STATES`, a count that is not an int >= 0, or the same decision twice."""
    by_state = dict.fromkeys(PERSON_LIST_STATES, 0)
    names = rows = 0
    seen: set[int] = set()
    for rec in records:
        if not isinstance(rec, Mapping):
            raise ContractViolation("a person's record in the list is a mapping")
        missing = [k for k in PERSON_LIST_KEYS if k not in rec]
        if missing:
            raise ContractViolation(f"a person's record in the list lacks {missing}")
        did = rec["decision_id"]
        if isinstance(did, bool) or not isinstance(did, int):
            raise ContractViolation("a person's record in the list: decision_id is an int")
        if did in seen:
            raise ContractViolation("a person's record in the list: a decision listed twice")
        seen.add(did)
        state = rec["state"]
        if state not in by_state:
            raise ContractViolation(
                f"a person's record in the list: state is one of {PERSON_LIST_STATES}"
            )
        n_names = _count(rec["names_closed"], "names_closed")
        n_rows = _count(rec["rows_minted"], "rows_minted")
        by_state[state] += 1
        if state != REVOKED:
            names += n_names
            rows += n_rows
    return PersonListCounts(
        anchored=by_state[ANCHORED],
        by_name=by_state[WIDE],
        binds_nothing=by_state[BINDS_NOTHING],
        revoked=by_state[REVOKED],
        names_closed=names,
        rows_minted=rows,
    )
