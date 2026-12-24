"""THE L3a / L3b INTERFACE (interface I-f; PLAN-K3 r1 3.1, REVIEW-L1a-code 5.1 (a); CONTRACT-K3 3.8; DESIGN-KG r1.5 1.5.3 ..
1.5.6): how the decision plane (lane L3a) calls the generators and the code vetoes (lane L3b), and what a veto may read.

FOUR PIECES, all here before either lane forks:
1. :class:`Veto` — one code veto: the pair by ids, name keys, languages and cell, its evidence, the levers and a
   connection it only READS; its answer is a :class:`VetoHit` (a vocab.VETOES id and ids, never text) or ``None``.
2. :class:`VetoRun` — THE ONE CALL the plane makes, ``km.graph.link.vetoes:run_vetoes`` (lane L3b): the vetoes in
   :data:`VETO_ORDER`, stopping at the FIRST hit. Called twice per pair (1.5.4): before any model call, and again
   inside the apply transaction under the two sides' locks, on the sides as they stand then.
3. The cell of the pair: :func:`km.graph.contract.cells.merge_cell_of`; its mode: GraphLevers.merge_cells[cell].mode.
4. The ONE read of km.entity_distinct, :data:`km.graph.contract.fragments.DISTINCT_BLOCKS_SQL` with
   :meth:`LinkPair.distinct_params`, and WHICH of its rows block the pair, :func:`km.graph.contract.distinct.link_blocks`
   (a machine's row between two equal keys blocks only its own two entities): V-HUMAN is a blocking row whose source is
   'person', V-DIFF any other blocking row.
And :class:`CandidateRun`, ``km.graph.link.generators:propose_candidates`` (lane L3b): the call that gives the plane a
document's candidate rows and the counts of what was dropped (:class:`CandidateBatch`).

WHAT EACH OUTCOME WRITES (lane L3a; a reading of 1.5.4 and 1.5.6 the contract fixes so that both lanes build one):
* a veto in :data:`EVIDENCE_VETOES` is counter-evidence about the two things: a km.link_decisions row (verdict
  'different', its ``veto``) AND its km.entity_distinct rows (source 'veto'), one a key pair of
  :meth:`LinkPair.distinct_keys`, each with the decision's id (the writer REFUSES a machine's row without one: such a
  row of two equal keys would block nothing, ever); a DIFFERENT of the model's is stored the same way (source
  'decision');
* 'v_human' and 'v_diff': the distinct row already stands: a decision row, no second distinct row;
* 'v_hold' says what the rows ARE today, not that they differ (a holder may be promoted, 1.2): a decision row, NO
  distinct row, and NEVER A CACHED ANSWER: the cache look-up (1.5.5) reads only decisions whose ``veto`` IS NULL, so a
  veto, any veto, is run again each time (D-2184, C-19); nor does it read a decision whose merge a PERSON took apart
  (``reverted_audit_id`` names his act): a second fence behind V-HUMAN (D-2211);
* 'v_cell': nothing is decided in an off cell (1.5.6): NO decision row and NO distinct row, the pair is COUNTED. That is
  why it runs first.

Types only: no behaviour, no I/O.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from sqlalchemy import Connection

from km.graph.contract.cells import merge_cell_of
from km.graph.contract.distinct import distinct_key_pairs, distinct_params
from km.graph.contract.ids import frozen_counts, id_tokens
from km.graph.contract.levers import GraphLevers
from km.graph.contract.replay import ReplaySource
from km.graph.contract.rows import CandidateRow, Evidence, NameKey
from km.graph.contract.vocab import DISTINCT_SOURCES, GENERATORS, VETOES, require
from km.graph.errors import ContractViolation

__all__ = [
    "EVIDENCE_VETOES",
    "VETO_ORDER",
    "CandidateBatch",
    "CandidateRun",
    "LinkPair",
    "LinkSide",
    "Veto",
    "VetoHit",
    "VetoRun",
]

#: The order :class:`VetoRun` runs the vetoes in (a permutation of vocab.VETOES): the two that make no decision about
#: the things themselves first, then the recorded decisions, then the code evidence.
VETO_ORDER: tuple[str, ...] = (
    "v_cell",
    "v_hold",
    "v_human",
    "v_diff",
    "v_id",
    "v_desig",
    "v_year",
    "v_part",
    "v_doc",
)
#: The vetoes whose hit is recorded in km.entity_distinct (source 'veto').
EVIDENCE_VETOES: tuple[str, ...] = ("v_id", "v_desig", "v_year", "v_part", "v_doc")


@dataclass(frozen=True)
class LinkSide:
    """One WHOLE entity as it stands (no merge by closure, 1.5.4). Lane L3a builds it from the store. An entity with NO
    KEYED ALIAS (every alias over the bound, or rows from before the keys) has no side: that is asked BEFORE the side is
    built, the pair is not decided and is COUNTED (vocab.NO_KEYED_ALIAS)."""

    entity_id: uuid.UUID
    #: the entity's language by the ENTITY-TO-CELL RULE (its latest admission_ledger row; 'und' when unassigned): it
    #: gives the CELL and nothing else, because it may change as facts arrive
    language: str
    #: (language, name key) of the alias row SPELLED as its canonical name, the language being that ROW's own: a member key,
    #: so that a DIFFERENT stored under it is found again whatever the entity's language becomes. Where no keyed alias row
    #: is spelled so (a name over the bound; an alias row a detach took; a Cyrillic name of a store from before OI-1395,
    #: which holds it romanised while the alias keeps the spelling): the first of its keyed alias rows, by
    #: (language, name key) in code-point order (COLLATE "C"), C-31. Never name_key(canonical_name)
    key: NameKey
    #: EVERY (language, name key) of the entity, ``key`` among them: the rows of
    #: :data:`km.graph.contract.fragments.MEMBER_KEYS_SQL`, in its order (the keyed alias rows AND the mentions bound to
    #: it: a spelling two languages share has one alias row, in one of them). Never read from the alias rows alone.
    #: V-DIFF and V-HUMAN are checked across all members of both sides.
    member_keys: tuple[NameKey, ...]

    def __post_init__(self) -> None:
        if not self.language:
            raise ContractViolation("a link side names its language")
        if not self.member_keys or self.member_keys != tuple(sorted(set(self.member_keys))):
            raise ContractViolation("a link side's member keys: sorted, unique, at least one")
        if self.key not in self.member_keys:
            raise ContractViolation("a link side's own key is one of its member keys")


@dataclass(frozen=True)
class LinkPair:
    """The pair a veto or a decision is about. Sides in any order; :meth:`ordered` gives the tables' order."""

    a: LinkSide
    b: LinkSide
    generators: tuple[str, ...]
    evidence: Evidence

    def __post_init__(self) -> None:
        if self.a.entity_id == self.b.entity_id:
            raise ContractViolation("a pair needs two different subject rows")
        if not self.generators:
            raise ContractViolation("a pair names the generator that proposed it")
        for g in self.generators:
            require(g, GENERATORS, "link pair: generator")

    @property
    def cell(self) -> str | None:
        """The pair's merge cell; ``None`` = it has none (V-CELL)."""
        return merge_cell_of(self.a.language, self.b.language)

    def ordered(self) -> tuple[LinkSide, LinkSide]:
        """The sides as km.link_candidates / km.link_decisions store them (by the uuid's text)."""
        a, b = self.a, self.b
        return (a, b) if str(a.entity_id) < str(b.entity_id) else (b, a)

    def distinct_keys(self, source: str) -> tuple[tuple[NameKey, NameKey], ...]:
        """The key pairs a DIFFERENT on this pair, recorded by ``source`` (vocab.DISTINCT_SOURCES), is stored under:
        one row each (:func:`km.graph.contract.distinct.distinct_key_pairs`)."""
        require(source, DISTINCT_SOURCES, "entity_distinct.source")
        a, b = self.a, self.b
        return distinct_key_pairs(
            a.key, a.member_keys, b.key, b.member_keys, by_person=source == "person"
        )

    def distinct_params(self) -> dict[str, Any]:
        """Bind parameters of :data:`km.graph.contract.fragments.DISTINCT_BLOCKS_SQL`."""
        return distinct_params(self.a.member_keys, self.b.member_keys)


@dataclass(frozen=True)
class VetoHit:
    """A veto that spoke: its vocab.VETOES id and the ids it rests on (a distinct row, a relation, a mention's chunk
    ...), sorted and unique, NEVER a surface, a name key or an identifier's value."""

    veto: str
    ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        require(self.veto, VETOES, "link_decisions.veto")
        object.__setattr__(self, "ids", id_tokens(self.ids, "a veto's ids"))


@runtime_checkable
class Veto(Protocol):
    """One code veto (lane L3b, km.graph.link.vetoes). Deterministic; reads only: the connection may be the apply
    transaction's, so it writes nothing, commits nothing and calls no model."""

    veto: str

    def __call__(self, conn: Connection, pair: LinkPair, levers: GraphLevers) -> VetoHit | None: ...


@runtime_checkable
class VetoRun(Protocol):
    """THE ONE CALL of the decision plane: every veto in :data:`VETO_ORDER`, the first hit or ``None``."""

    def __call__(self, conn: Connection, pair: LinkPair, levers: GraphLevers) -> VetoHit | None: ...


@dataclass(frozen=True)
class CandidateBatch:
    """What the generators give for one document: the rows to write, and ``dropped``, the count of every pair or entity
    they left out by its reason (1.5.3 BOUNDS: every drop is counted). The generators may not write, so this is the
    counts' one way out: lane L3a adds them to the stage's result. Labels: km.graph.contract.ids (never text)."""

    rows: tuple[CandidateRow, ...] = ()
    dropped: Mapping[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.rows, tuple) or not all(
            isinstance(r, CandidateRow) for r in self.rows
        ):
            raise ContractViolation("a candidate batch holds a tuple of candidate rows")
        object.__setattr__(self, "dropped", frozen_counts(self.dropped))


@runtime_checkable
class CandidateRun(Protocol):
    """The generators for one document's subject rows (the `link` job's payload ids): READS ONLY, so that the handler
    runs it in prepare(); lane L3a writes the rows in the stage's one commit through INSERT_CANDIDATE_SQL. It proposes
    no row for a pair with no merge cell, none for an entity with no keyed alias and none for a held version's document
    (1.9); every drop is counted in the batch. In replay mode ``replay`` is given and G-VEC reads its logged list from
    it."""

    def __call__(
        self,
        conn: Connection,
        doc_id: uuid.UUID,
        entity_ids: Sequence[uuid.UUID],
        levers: GraphLevers,
        *,
        replay: ReplaySource | None = None,
    ) -> CandidateBatch: ...
