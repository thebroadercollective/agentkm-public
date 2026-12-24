"""THE REPLAY-SOURCE INTERFACE (DESIGN-KG r1.5 1.11 step (4); PLAN-K3 r0 PC-2 / L9a: "the replay-source interface
for CONTRACT-K3", authored by lane L9a and carried here).

STATUS AT CF-1: L9a's authored text was not on disk when CF-1 was built, so this module states the interface the
design fixes (the four replayed inputs, the address keys, the miss rule) and NOTHING beyond it. L9a's text, when it
lands, changes this module only through lane L1 and the merge pre-screen (TST.07); CONTRACT-K3 section 3.6 says so.

WHAT IS REPLAYED (1.11 step (4); MAJOR-1 of the design's review): in REPLAY MODE resolve and relate take each
description vector from the log and make NO embed call; the namesake guard takes its logged outcome (and cosine);
G-VEC takes its logged candidate list and queries no index. Every link decision is a log hit through the decision
cache (km.link_decisions imported as cache rows, 1.11 step (3)). A MISS raises :class:`km.graph.errors.ReplayMiss`:
counted, listed, and it STOPS the switch.

ADDRESSES (1.11, the re-review's L-1): every logged row names its objects by a STORE-INDEPENDENT address, never a
store's random id. :func:`lookup_key` is the ONE spelling of a row's key in km.graph_replay_log (migration 0088's
primary key is (run_id, kind, lookup_key)).

Types and pure functions only: no I/O.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from km.graph.contract.rows import MAX_SURFACE_BYTES
from km.graph.contract.vocab import REPLAY_KINDS, require

__all__ = [
    "EntityAddress",
    "GuardOutcome",
    "ReplaySource",
    "entity_address",
    "lookup_key",
]

#: An entity's store-independent address: its FOUNDING MENTION KEY (chunk_id, surface) in the run's fixed order, or a
#: holder's key (document id, language, name key) (1.11 THE ADDRESSES). Kept as a canonical JSON string.
EntityAddress = str


def entity_address(
    *,
    founding: tuple[uuid.UUID, str] | None = None,
    holder: tuple[uuid.UUID, str, str] | None = None,
) -> EntityAddress:
    """The canonical address string of an entity: ``founding=(chunk_id, surface)`` for a minted row, or
    ``holder=(doc_id, language, name_key)`` for a holder (H-1). Exactly one is given."""
    if (founding is None) == (holder is None):
        raise ValueError("an entity address is EITHER a founding mention key OR a holder key")
    if founding is not None:
        return json.dumps(
            ["m", str(founding[0]), founding[1]], ensure_ascii=False, separators=(",", ":")
        )
    assert holder is not None
    return json.dumps(
        ["h", str(holder[0]), holder[1], holder[2]], ensure_ascii=False, separators=(",", ":")
    )


def lookup_key(kind: str, parts: Sequence[str]) -> str:
    """The graph_replay_log key of one row: ``kind`` (one of REPLAY_KINDS) and its address parts, as canonical JSON.
    The parts per kind (1.11):

    * ``mint``   — [the founding mention's chunk id, its surface]
    * ``vector`` — [document id, surface, sha256 of the embed input]
    * ``guard``  — [the mention's chunk id, its surface, the candidate entity's address]
    * ``gvec``   — [the query entity's address, the call's ordinal within the run for that entity]

    THE KEY IS A BTREE KEY (REVIEW-L1a-code m-5): a part whose JSON form is over MAX_SURFACE_BYTES enters as
    ``sha256:<hex>`` of the part, so the same part always gives the same key and no key reaches the index limit. The
    row's ``address`` column keeps the part itself. TEXT-BEARING (surfaces): LANE.09.
    """
    require(kind, REPLAY_KINDS, "graph_replay_log.kind")
    if not parts or any(not isinstance(p, str) or p == "" for p in parts):
        raise ValueError("a lookup key has non-empty text parts")
    return json.dumps([kind, *map(_bounded, parts)], ensure_ascii=False, separators=(",", ":"))


def _bounded(part: str) -> str:
    """``part``, or its sha256 when its JSON form (escapes included: an address is JSON inside JSON) is too long."""
    if len(json.dumps(part, ensure_ascii=False).encode("utf-8")) <= MAX_SURFACE_BYTES:
        return part
    return "sha256:" + hashlib.sha256(part.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class GuardOutcome:
    """The namesake guard's logged outcome for one (mention, candidate) (1.5.2): did it speak, and the cosine it read
    (``None`` where no vector comparison ran). ``read``: the comparison SAID something; a cosine against an empty
    description is logged as computed, with ``read`` false (:func:`km.graph.contract.distinct.guard_reading`, which
    the live guard and the replay both go through, so that the two give one answer). A PERSON's DIFFERENT recorded
    between a recorded rebuild and its replay turns a join into a mint; the minted row has no logged outcome and the
    replay STOPS (ReplayMiss): safe and visible (D-2211, C-27; for I-e's own patch, lane L9a)."""

    namesake: bool
    cosine: float | None
    read: bool


@runtime_checkable
class ReplaySource(Protocol):
    """Where REPLAY MODE reads the inputs a recorded rebuild logged. Lane L9b implements it over km.graph_replay_log;
    lanes L2 (resolve / relate, the guard) and L3b (G-VEC) take one as an argument in replay mode and NEVER fall back
    to a live embed call or an index query: every method raises ReplayMiss on a miss."""

    run_id: str

    def description_vector(
        self, doc_id: uuid.UUID, surface: str, input_sha256: str
    ) -> Sequence[float]: ...

    def guard_outcome(
        self, chunk_id: uuid.UUID, surface: str, candidate: EntityAddress
    ) -> GuardOutcome: ...

    def gvec_candidates(self, query: EntityAddress, ordinal: int) -> Sequence[EntityAddress]: ...

    def resolve_address(self, address: EntityAddress) -> uuid.UUID: ...
