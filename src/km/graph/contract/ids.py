"""IDS, LABELS AND NEVER TEXT: the validators the contract's records share (CF-1 fold; the removal review's R-1 asks of
lane L1a; PLAN-W11DEL r1 P-1, P-3, P-5). Moved from W11-DEL DEL-0's provisional module, behaviour unchanged.

A record that may enter an audit row, a ledger or a log carries ids and counts; these functions make that structural:
a value that is not shaped like an id is refused when the record is built, and no refusal echoes the value.

Pure functions: no I/O.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable, Mapping
from types import MappingProxyType

__all__ = [
    "ID_TOKEN_RE",
    "LABEL_RE",
    "frozen_counts",
    "frozen_ids",
    "id_tokens",
    "unique_uuids",
]

#: What an id may look like: a uuid, a 64-hex claim id, a row number, a store id ``u:<32 hex>``, or two ids joined by
#: one dot. Never text: no whitespace, no slash, at most 200 characters.
ID_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.\-]{0,199}")

#: A label of a count or an id list: a table name, optionally ``table.column`` or ``table.what``.
LABEL_RE = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)?")


def unique_uuids(values: Iterable[object], what: str) -> tuple[uuid.UUID, ...]:
    """The values as a SORTED tuple of UNIQUE uuids (by text); a string is parsed, anything else refused."""
    out: set[uuid.UUID] = set()
    for v in values:
        if isinstance(v, uuid.UUID):
            out.add(v)
        elif isinstance(v, str):
            try:
                out.add(uuid.UUID(v))
            except ValueError:
                raise ValueError(f"{what}: not a uuid") from None
        else:
            raise TypeError(f"{what}: not a uuid: {type(v).__name__}")
    return tuple(sorted(out, key=str))


def id_tokens(values: Iterable[object], what: str) -> tuple[str, ...]:
    """The values as a SORTED tuple of UNIQUE id tokens; a uuid or an int is written out, text is refused."""
    out: set[str] = set()
    for v in values:
        s = str(v) if isinstance(v, uuid.UUID | int) and not isinstance(v, bool) else v
        if not isinstance(s, str) or not ID_TOKEN_RE.fullmatch(s):
            raise ValueError(f"{what}: not an id token")
        out.add(s)
    return tuple(sorted(out))


def frozen_counts(counts: Mapping[str, int]) -> Mapping[str, int]:
    """A read-only, label-sorted copy of non-negative counts; a ZERO is dropped, so equal work gives equal results."""
    out: dict[str, int] = {}
    for k, v in counts.items():
        if not isinstance(k, str) or not LABEL_RE.fullmatch(k):
            raise ValueError("a count label is a table name (optionally table.what)")
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            raise ValueError("a count is a non-negative int")
        if v:
            out[k] = v
    return MappingProxyType(dict(sorted(out.items())))


def frozen_ids(ids: Mapping[str, Iterable[object]]) -> Mapping[str, tuple[str, ...]]:
    """A read-only, label-sorted copy of id lists, each sorted and unique; an EMPTY list is dropped."""
    out: dict[str, tuple[str, ...]] = {}
    for k, vs in ids.items():
        if not isinstance(k, str) or not LABEL_RE.fullmatch(k):
            raise ValueError("an id-list label is a table name (optionally table.what)")
        toks = id_tokens(vs, k)
        if toks:
            out[k] = toks
    return MappingProxyType(dict(sorted(out.items())))
