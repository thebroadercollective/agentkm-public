"""The two ROWS more than one lane builds against (PLAN-K3 r0 PC-2; CONTRACT-K3 section 3):

* :class:`MentionRow` — one km.entity_mentions row (DESIGN-KG r1.5 1.3), written by lane L2 (resolve / relate) and
  read by L3b's generators (G-GLOSS, G-ACRO, G-RENAME work on mention offsets), L7 (the entity-to-passage map, F-5,
  H-MAP) and L9b (the founding mention key is an entity's replay address);
* :class:`CandidateRow` — one km.link_candidates row of any generator (lane L3b's), and
  :class:`CandidateHandover` — the one resolve or relate HANDS OVER to the link stage (G-NAMESAKE, DESIGN-KG 1.5.2;
  G-HARDID across cells, the review of r1.5 text 5.6 / L-6; lane L2's). Both are written through the ONE statement
  :data:`km.graph.contract.fragments.INSERT_CANDIDATE_SQL` and consumed by lane L3a.

THE KEYED-TEXT BOUND (REVIEW-L1a-code m-5): a surface and a name key sit in btree keys, and an index tuple over 2,704
bytes aborts the whole stage transaction. A text over :data:`MAX_SURFACE_BYTES` is never keyed: :func:`fits_index` is
asked FIRST, and the named outcome vocab.SURFACE_TOO_LONG is counted (no mention row; an alias row keeps its surface
with name_key NULL; no candidate and no distinct row). The row types refuse one that slipped through. Lane L4 asks the
same of km.property_map's ``norm_surface``, which sits in its primary key: a longer wording is not mapped, and is counted
under that name.

AN EMPTY KEY AND AN ENTITY WITH NO KEY are named outcomes too, asked BEFORE the row is built: vocab.EMPTY_NAME_KEY (no
mention row) and vocab.NO_KEYED_ALIAS (no candidate row). The row types refuse both, which would fail the job.

Frozen dataclasses with a ``params()`` that gives the bind parameters of the contract statement; validation is of
SHAPE only (closed vocabularies, ordered pairs, offsets), never of meaning. No I/O.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from km.graph.contract.vocab import (
    GENERATORS,
    HANDOVER_GENERATORS,
    MENTION_SOURCES,
    MERGE_CELLS,
    require,
)
from km.graph.errors import ContractViolation

__all__ = [
    "MAX_SURFACE_BYTES",
    "CandidateHandover",
    "CandidateRow",
    "Evidence",
    "MentionKey",
    "MentionRow",
    "NameKey",
    "evidence_hash",
    "fits_index",
    "mention_keys_of",
    "ordered_key_pair",
    "ordered_pair",
]

#: The longest surface or name key, in UTF-8 bytes, that is written under a key: two of them with their languages (the
#: distinct ledger's key pair) stay under PostgreSQL's 2,704-byte btree tuple. km's longest alias was 315 bytes on
#: 2026-12-13.
MAX_SURFACE_BYTES = 1000


def fits_index(*texts: str) -> bool:
    """True iff every text may sit in an index key (:data:`MAX_SURFACE_BYTES`). Ask it of the surface AND of its name
    key: a compatibility character may grow under the key's normalisation."""
    return all(len(t.encode("utf-8")) <= MAX_SURFACE_BYTES for t in texts)


def _require_fits(what: str, *texts: str) -> None:
    if not fits_index(*texts):
        raise ContractViolation(
            f"{what}: over {MAX_SURFACE_BYTES} bytes (ask rows.fits_index first)"
        )


#: A mention's key, the same on every copy of the store: (chunk_id, verbatim surface).
MentionKey = tuple[uuid.UUID, str]
#: A name key WITH its language: (language, name_key). The distinct ledger's key is a pair of these.
NameKey = tuple[str, str]


@dataclass
class Touched:
    """The rows whose names, and the names whose holders, ONE TRANSACTION changed, collected by its acts for the one
    reconcile at its end (km.graph.subjects.listed.reconcile_touched, OI-1349). An act that is handed one adds to it and
    reconciles nothing itself; an act that is handed none is the whole transaction's and reconciles at its own end."""

    rows: set[uuid.UUID] = field(default_factory=set)
    keys: set[NameKey] = field(default_factory=set)


@dataclass(frozen=True)
class MentionRow:
    """One km.entity_mentions row (migration 0081). ``kinds`` / ``coarse_types`` / ``passes`` are the UNION over every
    staged record of the surface in the chunk; ``n_records`` how many were unioned. Offsets are the FIRST located
    match in the chunk's canon text (``None`` / 0 matches when not located)."""

    chunk_id: uuid.UUID
    surface: str
    doc_id: uuid.UUID
    language: str
    name_key: str
    source: str
    entity_id: uuid.UUID | None = None
    kinds: tuple[str, ...] = ()
    coarse_types: tuple[str, ...] = ()
    passes: tuple[int, ...] = ()
    n_records: int = 1
    char_start: int | None = None
    char_end: int | None = None
    match_count: int = 0

    def __post_init__(self) -> None:
        require(self.source, MENTION_SOURCES, "entity_mentions.source")
        if not self.surface or not self.name_key or not self.language:
            raise ContractViolation("entity_mentions: surface, name_key and language are required")
        _require_fits("entity_mentions: surface or name_key", self.surface, self.name_key)
        if self.source == "listed_only" and self.entity_id is not None:
            raise ContractViolation(
                "entity_mentions: a listed-only mention has no subject row (R-147-32 (b))"
            )
        if self.source != "listed_only" and self.entity_id is None:
            raise ContractViolation(
                "entity_mentions: a claim subject or relation end names its subject row"
            )
        if self.n_records < 1 or self.match_count < 0:
            raise ContractViolation("entity_mentions: n_records >= 1 and match_count >= 0")
        start, end = self.char_start, self.char_end
        if (start is None) != (end is None):
            raise ContractViolation("entity_mentions: char_start and char_end are set together")
        located = start is not None and end is not None
        if start is not None and end is not None and not (0 <= start <= end):
            raise ContractViolation("entity_mentions: 0 <= char_start <= char_end")
        if located != (self.match_count > 0):
            raise ContractViolation(
                "entity_mentions: offsets are set exactly when the surface was located"
            )

    @property
    def key(self) -> MentionKey:
        return (self.chunk_id, self.surface)

    def params(self) -> dict[str, Any]:
        """Bind parameters of :data:`km.graph.contract.fragments.UPSERT_MENTION_SQL`."""
        return {
            "chunk_id": self.chunk_id,
            "surface": self.surface,
            "entity_id": self.entity_id,
            "doc_id": self.doc_id,
            "language": self.language,
            "name_key": self.name_key,
            "kinds": list(self.kinds),
            "coarse_types": list(self.coarse_types),
            "passes": list(self.passes),
            "n_records": self.n_records,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "match_count": self.match_count,
            "source": self.source,
        }


@dataclass(frozen=True)
class Evidence:
    """The evidence of a candidate or decision (DESIGN-KG 1.5.5): ids that are EQUAL ON ANY COPY of the store —
    chunk ids, fact ids (claim ids, content hashes) and mention keys. No generated id enters (1.11)."""

    chunk_ids: tuple[uuid.UUID, ...] = ()
    claim_ids: tuple[str, ...] = ()
    mention_keys: tuple[MentionKey, ...] = ()
    #: code-checked evidence named by kind ('co_mention_span', 'shared_identifier', 'shared_relation_end', ...):
    #: ids and offsets only, never text.
    extra: Mapping[str, Any] = field(default_factory=dict)

    def all_chunk_ids(self) -> tuple[uuid.UUID, ...]:
        """Every chunk the evidence rests on (the removal key: a fact and a mention both sit in one chunk)."""
        ids = set(self.chunk_ids) | {c for c, _s in self.mention_keys}
        return tuple(sorted(ids, key=str))

    def as_json(self) -> dict[str, Any]:
        return {
            "chunk_ids": sorted(str(c) for c in self.chunk_ids),
            "claim_ids": sorted(self.claim_ids),
            "mention_keys": sorted([str(c), s] for c, s in self.mention_keys),
            "extra": dict(sorted(self.extra.items())),
        }


def evidence_hash(evidence: Evidence) -> str:
    """sha256 over the evidence's canonical JSON (sorted keys and members): the same evidence gives the same hash on
    any copy of the store, so a decision is never asked twice for one pair and one hash (1.5.5 THE CACHE)."""
    blob = json.dumps(evidence.as_json(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def ordered_pair(a: uuid.UUID, b: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    """The pair in the table's order (entity_a < entity_b, by the uuid's text); two equal ids are refused."""
    if a == b:
        raise ContractViolation("a candidate pair needs two different subject rows")
    return (a, b) if str(a) < str(b) else (b, a)


def ordered_key_pair(a: NameKey, b: NameKey) -> tuple[NameKey, NameKey]:
    """The pair as km.entity_distinct stores it: ordered by (language, name key), by code point. TWO EQUAL KEYS ARE
    ADMITTED: a recorded DIFFERENT between two namesakes (1.5.2) has one key on both sides."""
    for language, key in (a, b):
        if not language or not key:
            raise ContractViolation("entity_distinct: a language and a name key on both sides")
        _require_fits("entity_distinct: name_key", key)
    return (a, b) if a <= b else (b, a)


@dataclass(frozen=True)
class CandidateRow:
    """One km.link_candidates row (DESIGN-KG 1.5.3). Sides are given in any order; ``params()`` orders them. ``cell`` is
    the JOIN's cell (1.5.1 THE CELL OF A JOIN; :func:`km.graph.contract.cells.merge_cell_of` of the two sides'
    languages): for G-HARDID across cells, the pair's cross cell (text 5.6). A pair with no cell is not written: V-CELL
    refuses it, and its writer records the count instead.

    AN ENTITY'S LANGUAGE is its latest km.admission_ledger row's; with NO ledger row yet (resolve hands over a row it
    minted a moment ago, before admission has read it) it is the mention's own. So ``cell`` here is PROVISIONAL: lane
    L3a decides under :attr:`km.graph.contract.link.LinkPair.cell`, read when it decides."""

    generator: str
    entity_a: uuid.UUID
    entity_b: uuid.UUID
    name_key_a: str
    name_key_b: str
    language_a: str
    language_b: str
    cell: str
    evidence: Evidence
    score: float | None = None

    def __post_init__(self) -> None:
        require(self.generator, GENERATORS, "link_candidates.generator")
        require(self.cell, MERGE_CELLS, "link_candidates.cell")
        ordered_pair(self.entity_a, self.entity_b)  # refuses a == b
        if not (self.name_key_a and self.name_key_b and self.language_a and self.language_b):
            raise ContractViolation("link_candidates: both name keys and languages are required")
        _require_fits("link_candidates: name_key", self.name_key_a, self.name_key_b)

    def params(self) -> dict[str, Any]:
        """Bind parameters of :data:`km.graph.contract.fragments.INSERT_CANDIDATE_SQL`, sides ordered."""
        a_first = str(self.entity_a) < str(self.entity_b)
        side_a = (self.entity_a, self.name_key_a, self.language_a)
        side_b = (self.entity_b, self.name_key_b, self.language_b)
        first, second = (side_a, side_b) if a_first else (side_b, side_a)
        return {
            "entity_a": first[0],
            "entity_b": second[0],
            "name_key_a": first[1],
            "name_key_b": second[1],
            "language_a": first[2],
            "language_b": second[2],
            "cell": self.cell,
            "generator": self.generator,
            "evidence": json.dumps(self.evidence.as_json(), sort_keys=True, ensure_ascii=False),
            "evidence_chunk_ids": list(self.evidence.all_chunk_ids()),
            "evidence_hash": evidence_hash(self.evidence),
            "score": self.score,
        }


@dataclass(frozen=True)
class CandidateHandover(CandidateRow):
    """A :class:`CandidateRow` that resolve or relate (lane L2) hands over: G-NAMESAKE and G-HARDID only."""

    def __post_init__(self) -> None:
        require(self.generator, HANDOVER_GENERATORS, "link_candidates.generator (hand-over)")
        super().__post_init__()


def mention_keys_of(rows: Iterable[MentionRow]) -> tuple[MentionKey, ...]:
    """The keys of ``rows`` in a fixed order (chunk id text, then surface)."""
    return tuple(sorted((r.key for r in rows), key=lambda k: (str(k[0]), k[1])))
