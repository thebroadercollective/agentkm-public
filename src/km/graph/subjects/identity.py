"""THE KEY JOIN OF RESOLVE AND RELATE (DESIGN-KG r1.6 1.5.1 J-K and RESOLVE'S NARROWER JOB, 1.5.2; CONTRACT-K3 3.3, 3.8 KEY
JOIN, THE HARD-IDENTIFIER BIND, L2 ASKS TWICE; REVIEW-DESIGN-KG-r1.5 L-6; FRAGMENT-P-ANCHOR r1 section 6, L2 FIRST BUILD).
Lane L2's. Used by resolve and relate ONLY while [graph].enabled is on: with the lever off neither calls it (today's
routine, every arm of block_candidates, is unchanged).

With the lever on, a surface on the entity road JOINS an existing row by CODE in three ways only, in this order:

1. THE DOCUMENT'S OWN ROW (``doc_key``): a live row already bound to a mention of the same (language, name key) in the same
   document (a re-resolve, relate after resolve, a relation end that is a fact's subject elsewhere in the document): one
   name in one document is one row (DESIGN-KG 1.3 "one row a document"; H-1 for a holder);
2. THE HARD-IDENTIFIER BIND (``hard_id``): the surface and a name of the target are ONE STANDARD'S NUMBER AND NOTHING ELSE
   (OI-1399, km.claims.hardid.own_number; km.claims.blocking.number_owners finds the target by its aliases and
   hard_id_guard reads the years), made ONLY when admission has READ the target (it has an admission_ledger row: its language is that row's,
   THE ENTITY-TO-CELL RULE), the two sides fall in ONE cell of a join (L-6: the cell of the bind is the PAIR's,
   :func:`_one_cell`: one language, or two codes of the pooled 'other' of row 4; two different languages of 'p_latin'
   are not one cell) and no recorded DIFFERENT stops it (km.graph.contract.distinct.hard_id_stopped). Otherwise the pair
   is HANDED OVER as G-HARDID under the pair's cell (km.graph.contract.cells.merge_cell_of), or COUNTED where the pair has
   no cell (V-CELL). A target NO LEDGER ROW NAMES (another document's row that admission has not read yet) is NEVER BOUND
   BY CODE (INV.04, split over merge; the controller's ruling on REVIEW-L2-continuation M-B, D-2397): it is handed over,
   counted :data:`HARD_ID_UNREAD`, its side's language for the hand-over's cell taken by the ENTITY-TO-CELL RULE over its
   facts and mentions as they stand (km.graph.subjects.admit.language_now), and where that language and the mention's are
   one cell the pair takes that cell (written with the mention's language, CONTRACT-K3 3.3's side with no ledger row).
   This narrows the hard-identifier arm only: the document's own row and the key join read no ledger row.
   EVERY OTHER PAIR WITH A SHARED NUMBER IS A QUESTION, NEVER A BIND (:func:`_propose_shared`): a number of the surface
   that stands inside a longer name on either side, or that the stored thing has only from its passage, is HANDED OVER
   as G-HARDID against each thing that holds it, and the link model answers.
   THE NUMBER'S OWNERS ARE COUNTED INSIDE THE MENTION'S CELL (the controller's ruling on REVIEW-L2-FOLD F-1 (d), D-2425;
   :func:`_hard_id_match`): a
   number is ambiguous only where TWO OR MORE of the live things named by it are one cell of a join with the mention (:func:`_one_cell`
   over the owner's ledger language, or, for an owner admission has not read, admit.language_now); an owner of another
   cell can never be bound here and its pair with the in-cell owner was handed over when the later of the two was minted,
   so it never makes the token ambiguous here. Else, after one cross-cell hand-over, the token was ambiguous for every
   later document of either cell (F-1). The owners are read in creation order on EACH SIDE of the mention's cell (on
   the near side the owners READ in the cell first, then the unread ones: REVIEW-L2-FOLD2 F2-1), up
   to :data:`HARD_ID_OWNERS_MAX` a side (the statement places a read owner by its ledger language, so an in-cell owner
   is never left past a bound by owners of other cells): more owners than that which may be one cell with the mention
   (read in its cell, or unread) make the token ambiguous (an in-cell owner past the bound cannot be counted: INV.04);
   owners of other cells past it are only left out of the hand-overs (counted). A token AMBIGUOUS
   in the cell, or whose owners are all of other cells (two or more), binds nothing and is HANDED OVER as G-HARDID
   against EACH of its owners read (F-1 (a): a hand-over, never a bind, INV.04; counted as above), so no later document
   is left unoffered to the link stage where the token has two owners (the live chain's unread form, and every cell
   whose merge mode is 'off' or a personal store, where no owner is ever merged away);
3. THE KEY JOIN (``key_join``): over the LIVE HOLDERS of the key (km.graph.contract.fragments.key_holders_sql), every
   holder's guard read whatever its hits (the namesake signal of 1.5.2 (ii): the description does not corroborate, or the
   coarse types conflict), its recorded DIFFERENTs read on the corpus plane, its code veto read (the pre-accept hook of
   km.claims.decide, as every bind of today), and km.graph.contract.distinct.key_join asked through ONE function
   (:func:`ask`). No join: the surface is minted as its own row and handed over as G-NAMESAKE against each holder.
   Where the cell's [graph.merge.cells.<cell>].key_join is false (the MENTION's cell, C-32) nothing joins by code: minted,
   handed over against each holder, counted under :data:`KEY_JOIN_OFF`. The same for a name that is nothing but the
   numbered label of a part of a text ("Article 128", :func:`km.graph.subjects.part_label.is_part_label`, OI-1370), in
   every cell, counted under :data:`PART_LABEL`: the labels of two documents are two things.

Every other arm of today (the trigram and vector bands, the disambiguator, the transliteration bind, the in-batch
cross-language coalesce, relate's in-document claim-subject arm) is NOT a join here: those are candidates of the link stage
(lane L3b's generators), decided under a cell, logged and reversible (1.5.1).

L2 ASKS TWICE (3.8): :func:`plan` in prepare and :func:`confirm` in the commit, after the commit has taken the M31 advisory
lock of every row it may join, in statements begun after the locks. The commit may turn a join into a mint; never a mint
into a join, nor a join into a join with another row. A holder the prepare did not read counts UNREAD.

THE PERSONAL PLANE (CONTRACT-K3 2.2): the same key join over the store's own rows, with no hand-over row written and no
distinct row read (the three tables have no grant there): a hand-over is COUNTED instead.

THE PERSON PATHS (FRAGMENT-P-ANCHOR r1.1 R-2, R-3, S-12; OI-1278): where a PERSON's recorded DIFFERENT comes back among the
hits, his record and who carries its two sides now are read (km.graph.link.distinct.person_reads: no statement otherwise,
and none on a personal store) and handed to the rule with the mention's UNIT (its document's sha256, its language, its key).
THE UNIT STOP: a mention of one side's unit never joins by code a row that carries the other side, whatever names that row
holds. Without it a row of two names his two do not share (a third thing that holds both) took the mentions of BOTH sides
when their documents came back or the graph was rebuilt. It holds for the mentions that wait for a subject row as well
(:func:`listed_documents`, asked by km.graph.subjects.listed). IN THE COMMIT IT IS ASKED IN ONE PLACE, of every join whatever its path: THE GUARD,
km.graph.link.distinct.Fence, made after the commit's locks, which counts what this commit has itself given each row (one
document cannot put his two on one row either); prepare's answer only saves work. Two spellings of a name that his record
holds on BOTH sides are never one row, the document's own row included (:func:`confirm`, :func:`apart`). A person's record
only ever turns a join into a mint, counted under vocab.PERSON_MINT with its reason.

Ids, keys, labels and counts only leave this module (LANE.09).
"""

from __future__ import annotations

import json
import math
import uuid
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final

from sqlalchemy import Connection, text

from km.claims.blocking import HardIdMatch, hard_id_guard, number_owners
from km.claims.decide import member_of_parent_enabled, one_char_classes_of, pre_accept_veto
from km.claims.entity_dedup import entity_forms
from km.claims.hardid import filter_binding_identifiers, numbers_within, own_number
from km.common.config import cfg_value
from km.common.db import current_plane
from km.graph.contract.cells import (
    OWN_CELL_LANGUAGES,
    P_LATIN_LANGUAGES,
    admit_cell_of,
    merge_cell_of,
)
from km.graph.contract.distinct import (
    DistinctHit,
    Guard,
    KeyHolder,
    KeyJoin,
    Unit,
    distinct_params,
    guard_reading,
    hard_id_stopped,
    key_join,
)
from km.graph.contract.fragments import (
    DISTINCT_BLOCKS_SQL,
    INSERT_CANDIDATE_SQL,
    MEMBER_KEYS_SQL,
    key_holders_sql,
    standing_predicate,
)
from km.graph.contract.levers import GraphLevers
from km.graph.contract.replay import EntityAddress, ReplaySource, entity_address, lookup_key
from km.graph.contract.rows import CandidateHandover, Evidence, NameKey
from km.graph.contract.vocab import NO_KEYED_ALIAS, PERSON_MINT
from km.graph.errors import ReplayMiss
from km.graph.link.data import coarse_type_of
from km.graph.link.distinct import Fence, person_reads
from km.graph.subjects import mentions as _mentions
from km.graph.subjects import road as _road
from km.graph.subjects.part_label import is_part_label

__all__ = [
    "DOC_KEY",
    "HARD_ID",
    "HOLDER",
    "HARD_ID_AMBIGUOUS",
    "HARD_ID_HANDED",
    "HARD_ID_OWNERS_CAPPED",
    "HARD_ID_OWNERS_MAX",
    "HARD_ID_UNREAD",
    "KEY_JOIN",
    "KEY_JOIN_OFF",
    "PART_LABEL",
    "KEY_MINT",
    "NEW",
    "NO_CELL_COUNTED",
    "Handover",
    "Plan",
    "Probe",
    "Read",
    "apart",
    "ask",
    "confirm",
    "corpus_plane",
    "fence",
    "listed_documents",
    "plan",
    "plan_holder",
    "record_counts",
    "row_types",
    "type_conflict",
    "write_handovers",
]

# --- the paths a plan takes (resolve writes them to claims.resolution_path) ------------------------------------------
DOC_KEY: Final = "doc_key"
HARD_ID: Final = "hard_id"
KEY_JOIN: Final = "key_join"
#: no join by code although live holders exist: minted and handed over (G-NAMESAKE) against each
KEY_MINT: Final = "key_mint"
#: no live holder: a new row
NEW: Final = "new"
#: a holder minted (1.2 HOW A HOLDER IS MINTED): every staged record of the document marks the name generic
HOLDER: Final = "holder"
#: THE LABEL C-32 asks lane L2 to name (vocab, through L1): a surface minted because its cell's key_join is false
KEY_JOIN_OFF: Final = "key_join_off"
#: a surface minted because its name is the label of a part of its document (OI-1370)
PART_LABEL: Final = "part_label"

# --- counted outcomes (labels; documents.meta[graph]) -------------------------------------------------------------------
#: a hard-identifier hit not bound (another cell, or stopped by a DIFFERENT) and handed over as G-HARDID
HARD_ID_HANDED: Final = "hard_id_handed"
#: of those, a hit on a row admission has not read yet: never bound by code, handed over (split side, D-2397)
HARD_ID_UNREAD: Final = "hard_id_unread"
#: a number that names two or more live things INSIDE the mention's cell (F-1 (d)): no hard identifier there, never bound
HARD_ID_AMBIGUOUS: Final = "hard_id_ambiguous"
#: a token with more owners than :data:`HARD_ID_OWNERS_MAX` on a side of the mention's cell, or more to hand over: some
#: left out of the hand-overs (and, past the bound of owners that may be inside, ambiguous)
HARD_ID_OWNERS_CAPPED: Final = "hard_id_owners_capped"
#: a hand-over not written because the pair has no merge cell (V-CELL)
NO_CELL_COUNTED: Final = "no_cell"
#: a hand-over not written on the personal plane (no grant: CONTRACT-K3 2.2)
PERSONAL_COUNTED: Final = "handover_personal"
#: the commit turned a planned join into a mint (L2 ASKS TWICE)
JOIN_TO_MINT: Final = "join_to_mint"


def corpus_plane() -> bool:
    """True on the corpus plane, where the link stage's tables have a grant (CONTRACT-K3 2.2)."""
    return current_plane() == "corpus"


@dataclass(frozen=True)
class Probe:
    """One surface on the entity road as resolve or relate plans it: one (language, name key) of one document."""

    surface: str
    language: str
    name_key: str
    doc_id: uuid.UUID
    chunk_id: uuid.UUID
    #: the document's sha256: with (language, name key) the mention's UNIT (FRAGMENT-P-ANCHOR S-1)
    doc_sha256: str
    vector: Sequence[float] | None = None
    #: the closed coarse types the document's records give the surface (xp2a; empty for a v2 record); for a part of a
    #: split name (OI-1301), those of the part's own uses only
    coarse_types: tuple[str, ...] = ()
    #: the numbers of the name (and of the extractor's own record of it): what a pair is proposed by, never what binds
    binding_ids: Mapping[str, list[str]] = field(default_factory=dict)
    #: OI-1301 (km.graph.subjects.road THE TYPE SPLIT): the part of a name the document types on two sides ('person',
    #: 'text' or 'unsure'); '' for a name that is not split
    part: str = ""
    #: the part's own uses, (chunk id, cleaned surface): the mention rows a re-run finds them under
    uses: tuple[tuple[uuid.UUID, str], ...] = ()

    @property
    def key(self) -> NameKey:
        return (self.language, self.name_key)

    @property
    def unit(self) -> tuple[str, str, str]:
        return (self.doc_sha256, self.language, self.name_key)


@dataclass(frozen=True)
class Read:
    """What was read of one live holder: the guard and the cosine it read, its recorded DIFFERENTs, its code veto."""

    entity_id: uuid.UUID
    guard: Guard
    cosine: float | None
    hits: tuple[DistinctHit, ...] = ()
    vetoed: bool = False


@dataclass(frozen=True)
class Handover:
    """One pair resolve or relate hands to the link stage: ``row`` (the surface's own row, minted or bound) against
    ``other``, by ``generator`` ('g_namesake' | 'g_hardid')."""

    generator: str
    other: uuid.UUID
    #: the other side's language for the pair's cell (its ledger row's; see :func:`_other_language`)
    other_language: str
    #: a G-HARDID hand-over against a row admission has not read (counted HARD_ID_UNREAD as well)
    unread: bool = False


@dataclass
class Plan:
    """The answer for one probe. ``join``: the row it binds (None: it is minted)."""

    probe: Probe
    path: str
    join: uuid.UUID | None = None
    #: the bound row's standing (a DOC_KEY join may bind the document's holder: no alias row then, H-2)
    join_standing: str | None = None
    reads: dict[uuid.UUID, Read] = field(default_factory=dict)
    handovers: list[Handover] = field(default_factory=list)
    hard_audit: list[dict[str, Any]] = field(default_factory=list)
    counts: Counter[str] = field(default_factory=Counter)


# ------------------------------------------------------------------------------------------------------------- reads

#: The document's own live row of a key: by its mentions in this document. A holder counts (H-1: it is the document's
#: own row of the key); a retired or merged row does not (its mentions moved with a merge, a retirement holds none).
_DOC_KEY_SQL = text(
    "SELECT DISTINCT m.entity_id, e.standing FROM km.entity_mentions m JOIN km.entities e ON e.entity_id = m.entity_id"
    # A sweep gives a passage a retrieval address, not proof of identity for a bind.
    " WHERE m.doc_id = :d AND m.language = :l AND m.name_key = :k AND e.merged_into IS NULL"
    " AND m.listed_attach_id IS NULL"
    " AND e.standing IS DISTINCT FROM 'retired' ORDER BY m.entity_id"
)

#: One holder's guard inputs by id: its type, whether its description says anything, the cosine of its stored vector
#: with the mention's (NULL where either is absent), the coarse types its bound mentions carry.
_GUARD_SQL = text(
    "SELECT length(COALESCE(e.description, '')) AS desc_len,"
    " 1 - (e.description_embedding <=> CAST(:v AS vector)) AS cosine,"
    " ARRAY(SELECT DISTINCT t FROM km.entity_mentions m, unnest(m.coarse_types) t WHERE m.entity_id = e.entity_id"
    " AND m.listed_attach_id IS NULL ORDER BY 1) AS coarse FROM km.entities e WHERE e.entity_id = :e"
)

#: The row a hard identifier points at, as the cell rule and the commit read it: its language by the ENTITY-TO-CELL RULE
#: (the latest admission_ledger row's) and whether it can still be bound (not merged away, not a holder or retired).
_TARGET_SQL = text(
    "SELECT (SELECT l.language FROM km.admission_ledger l WHERE l.entity_id = e.entity_id ORDER BY l.ledger_id DESC"
    " LIMIT 1) AS language, (e.merged_into IS NULL AND (e.standing IS NULL OR e.standing IN ('entity', 'term')))"
    " AS live FROM km.entities e WHERE e.entity_id = :e"
)


#: F-1 (d): the most owners of one number the graph path reads ON EACH SIDE of the mention's cell (creation order): more
#: owners that may be one cell with the mention than this make the token
#: ambiguous there; owners of other cells past it are only left out of the hand-overs (both counted)
HARD_ID_OWNERS_MAX: Final = 8

#: The codes with a cell of their own or in p_latin: every other code is of the pooled 'other' (row 4; cells.admit_cell_of)
_CELLED: Final = (*OWN_CELL_LANGUAGES, *P_LATIN_LANGUAGES)

#: The live owners of one number (not merged, never a holder or a retired row): the things it NAMES (``ids``, from
#: km.claims.blocking.number_owners) or, with ``ids`` null, those whose stored identifiers hold ``probe``; each with its latest admission_ledger row's language (NULL: unread), on ONE SIDE of the mention's cell:
#: ``near`` true, the owners READ in a language one cell with the mention (:func:`_one_cell`: the mention's own language,
#: or any code of the pooled 'other' where the mention's is one) and the UNREAD ones (placed by admit.language_now after);
#: false, the owners read in another cell. Up to the bound + 1 a side (:func:`_hard_id_match`). On the near side the
#: owners READ in the cell come first (REVIEW-L2-FOLD2 F2-1: an in-cell owner is never left past the bound, or out of the
#: hand-overs, by unread owners of other cells created before it), then the unread ones, each in creation order.
_TOKEN_OWNERS_SQL = text(
    "SELECT e.entity_id, l.language FROM km.entities e LEFT JOIN LATERAL (SELECT x.language FROM km.admission_ledger x"
    " WHERE x.entity_id = e.entity_id ORDER BY x.ledger_id DESC LIMIT 1) l ON true"
    " WHERE (e.entity_id = ANY(CAST(:ids AS uuid[])) OR e.identifiers @> CAST(:probe AS jsonb))"
    " AND e.status <> 'merged' AND e.merged_into IS NULL"
    f" AND {standing_predicate('e')}"
    " AND (l.language IS NULL OR l.language = :same OR (CAST(:pooled AS boolean)"
    " AND NOT l.language = ANY(CAST(:celled AS text[])))) = CAST(:near AS boolean)"
    " ORDER BY (l.language IS NULL), e.created_at, e.entity_id LIMIT :n"
)


def _vector(v: Sequence[float] | None) -> str | None:
    if not v:
        return None
    return "[" + ",".join(repr(float(x)) for x in v) + "]"


def holders_of(conn: Connection, key: NameKey, *, levers: GraphLevers) -> list[uuid.UUID]:
    """The live holders of ``key`` (key_holders_sql; a 'term' row is none while [graph].terms is "holder")."""
    sql = key_holders_sql(include_terms=levers.terms != "holder")
    return list(conn.execute(text(sql), {"language": key[0], "name_key": key[1]}).scalars())


def member_keys(conn: Connection, entity_id: uuid.UUID) -> tuple[NameKey, ...]:
    return tuple(
        (r.language, r.name_key)
        for r in conn.execute(text(MEMBER_KEYS_SQL), {"entity_id": entity_id})
    )


def distinct_hits(
    conn: Connection, key: NameKey, members: Sequence[NameKey]
) -> tuple[DistinctHit, ...]:
    """The recorded DIFFERENTs between the mention's one key and the holder's member keys (CORPUS plane only; an entity
    with no member key is not asked)."""
    if not members:
        return ()
    return tuple(
        DistinctHit(r.distinct_id, r.source, r.decision_id, r.same_key)
        for r in conn.execute(text(DISTINCT_BLOCKS_SQL), distinct_params([key], members))
    )


def type_conflict(mention: Iterable[str], holder: Iterable[str]) -> bool:
    """Unknown types give no signal; two marked sets must overlap."""
    ours, theirs = set(mention), set(holder)
    return bool(ours and theirs) and ours.isdisjoint(theirs)


def _guard(
    conn: Connection, probe: Probe, entity_id: uuid.UUID, threshold: float | None
) -> tuple[Guard, float | None]:
    """1.5.2 (ii) for one holder: the namesake signal speaks where the coarse types conflict, or where the description is
    READ (a finite cosine, a description that is not empty, a threshold) and does not corroborate (cosine below
    [resolution].homonym_min_cosine). Read through km.graph.contract.distinct.guard_reading."""
    row = conn.execute(_GUARD_SQL, {"e": entity_id, "v": _vector(probe.vector)}).first()
    if row is None:
        return Guard.UNREAD, None
    cosine = float(row.cosine) if row.cosine is not None else None
    read = (
        cosine is not None and math.isfinite(cosine) and row.desc_len > 0 and threshold is not None
    )
    conflict = type_conflict(probe.coarse_types, row.coarse or ())
    below = read and threshold is not None and cosine is not None and cosine < threshold
    return guard_reading(namesake=conflict or below, read=read), cosine


def _vetoed(conn: Connection, cfg: Mapping[str, Any], probe: Probe, entity_id: uuid.UUID) -> bool:
    """A code veto of today's pre-accept hook (year, designator, part number, the levered member-of-parent and
    one-character rules) stands between the surface and the holder (1.5.2 (i))."""
    names, identifiers = entity_forms(conn, entity_id)
    veto = pre_accept_veto(
        probe.surface,
        names,
        identifiers=identifiers,
        decision_path="resolve",
        member_of_parent=member_of_parent_enabled(cfg),
        one_char_classes=one_char_classes_of(cfg),
    )
    return veto is not None


def _threshold(cfg: Mapping[str, Any]) -> float | None:
    raw = cfg_value(dict(cfg), "resolution.homonym_min_cosine", None)
    if raw is None:
        return None
    value = float(raw)
    return value if math.isfinite(value) else None


_FOUNDING_SQL = text(
    "SELECT m.chunk_id, m.surface FROM km.entity_mentions m JOIN km.documents d ON d.doc_id = m.doc_id"
    " JOIN km.chunks c ON c.chunk_id = m.chunk_id WHERE m.entity_id = :e"
    ' ORDER BY d.ingested_at, d.doc_id, c.seq, m.char_start NULLS LAST, m.surface COLLATE "C" LIMIT 1'
)


def founding_address(conn: Connection, entity_id: uuid.UUID) -> EntityAddress:
    """The holder's replay address (CONTRACT-K3 3.6): its founding mention key, the first of its mentions in the rebuild's
    fixed order (the order lane L3b's G-VEC address takes). A row with no mention has none: the replay misses."""
    row = conn.execute(_FOUNDING_SQL, {"e": entity_id}).first()
    if row is None:
        raise ReplayMiss("guard", lookup_key("guard", [str(entity_id), "-", "-"]))
    return entity_address(founding=(row.chunk_id, row.surface))


def read_holder(
    conn: Connection,
    cfg: Mapping[str, Any],
    probe: Probe,
    entity_id: uuid.UUID,
    *,
    corpus: bool,
    replay: ReplaySource | None = None,
) -> Read:
    if replay is not None:
        logged = replay.guard_outcome(
            probe.chunk_id, probe.surface, founding_address(conn, entity_id)
        )
        guard = guard_reading(namesake=logged.namesake, read=logged.read)
        cosine = logged.cosine
    else:
        guard, cosine = _guard(conn, probe, entity_id, _threshold(cfg))
    hits = distinct_hits(conn, probe.key, member_keys(conn, entity_id)) if corpus else ()
    vetoed = _vetoed(conn, cfg, probe, entity_id) or _part_bars(conn, probe, entity_id)
    return Read(entity_id, guard, cosine, hits, vetoed)


#: OI-1301: the coarse types a row carries by its bound mentions (a listed-only mention is attached by name alone), with
#: its entity_type's where it has none (km.graph.link.vetoes.stored reads a thing the same way)
_ROW_TYPES_SQL = text(
    "SELECT e.entity_id, e.entity_type, ARRAY(SELECT DISTINCT t FROM km.entity_mentions m, unnest(m.coarse_types) t"
    " WHERE m.entity_id = e.entity_id AND m.source <> :listed ORDER BY 1) AS coarse"
    " FROM km.entities e WHERE e.entity_id = ANY(CAST(:ids AS uuid[]))"
)


def row_types(conn: Connection, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, set[str]]:
    """The coarse types of each of these rows (:data:`_ROW_TYPES_SQL`); an id with no row is left out. Both planes."""
    p = {"ids": sorted({str(e) for e in ids}), "listed": _mentions.LISTED_ONLY}
    if not p["ids"]:
        return {}
    return {
        r.entity_id: set(r.coarse or ()) or set(filter(None, [coarse_type_of(r.entity_type)]))
        for r in conn.execute(_ROW_TYPES_SQL, p)
    }


def _part_bars(conn: Connection, probe: Probe, entity_id: uuid.UUID) -> bool:
    """A part of a split name (km.graph.subjects.road THE TYPE SPLIT) is joined BY CODE (key join, hard identifier) only
    to a row on its own side ('unsure': on no one side), so two parts of one name never end on one row by any arm. A
    name that is not split: never barred here."""
    if not probe.part:
        return False
    types = row_types(conn, [entity_id]).get(entity_id)
    if types is None:
        return True
    return _road.side_of(types) != (None if probe.part == _road.UNSURE else probe.part)


def ask(conn: Connection, holders: Sequence[KeyHolder], unit: Unit) -> KeyJoin:
    """THE ONE FUNCTION a mention's key join is asked through, prepare and commit alike (FRAGMENT-P-ANCHOR r1.1 section 6, L2),
    handed the mention's UNIT: R-1's reads (the records of the person's hits and their carriers) and the contract's rule. A
    personal store's holders carry no hit, so nothing is read there. What the commit itself has written is the guard's to
    count (:class:`km.graph.link.distinct.Fence`)."""
    if not unit[0]:
        raise ValueError("a mention's unit names its document's sha256")
    records, views = person_reads(conn, (h for k in holders for h in k.hits))
    return key_join(holders, unit=unit, records=records, views=views)


def _count_person_mint(p: Plan, why: str | None) -> None:
    if why is not None:
        p.counts[PERSON_MINT] += 1
        p.counts[f"{PERSON_MINT}.{why}"] += 1


def listed_documents(
    conn: Connection,
    entity_id: uuid.UUID,
    key: NameKey,
    *,
    guard: Fence,
    candidates: Iterable[tuple[uuid.UUID, str]],
) -> list[uuid.UUID] | None:
    """Of ``candidates`` (document, its sha256), whose mentions of ``key`` wait for a subject row, those that may go to
    ``entity_id``, the key's ONLY live holder (km.graph.subjects.listed asks that first): a bind by code as well, so under
    a PERSON's record each document is asked for, by the one rule (:func:`ask`) and by the commit's ``guard``. One side's
    never goes to a row that carries the other, and none goes where his record closes the name, or where its row of two
    equal keys stands and no guard can be read for a mention with no description.

    None means no person hit (no statement more, as on a personal store); [] means no candidate may go to this row.
    """
    hits = distinct_hits(conn, key, member_keys(conn, entity_id)) if guard.spoken else ()
    if not any(h.by_person for h in hits):
        return None
    holder = [KeyHolder(entity_id, Guard.UNREAD, hits)]
    docs: list[uuid.UUID] = []
    for doc_id, sha in candidates:
        unit = (sha, *key)
        if ask(conn, holder, unit).join is not None and guard.stops(entity_id, unit) is None:
            docs.append(doc_id)
            guard.gave(entity_id, unit)
    return docs


def _ledger_side(conn: Connection, entity_id: uuid.UUID) -> tuple[str | None, bool]:
    """(its latest admission_ledger row's language, None where admission has not read the row; whether it can be
    bound)."""
    row = conn.execute(_TARGET_SQL, {"e": entity_id}).first()
    if row is None:
        return None, False
    return row.language, bool(row.live)


def _side_language(conn: Connection, entity_id: uuid.UUID) -> tuple[str, bool]:
    """(language by the ENTITY-TO-CELL RULE, 'und' where admission has not read the row; whether it can be bound)."""
    language, live = _ledger_side(conn, entity_id)
    return (language or "und"), live


def _doc_rows(conn: Connection, probe: Probe) -> list[tuple[uuid.UUID, str | None]]:
    return [
        (r.entity_id, r.standing)
        for r in conn.execute(
            _DOC_KEY_SQL, {"d": probe.doc_id, "l": probe.language, "k": probe.name_key}
        )
    ]


#: OI-1301: the coarse types each of the document's rows of a key carries IN THIS DOCUMENT, by its bound mentions of the
#: key (a listed-only mention is attached by its name alone: no evidence of what the row is).
_DOC_TYPES_SQL = text(
    "SELECT m.entity_id, m.chunk_id, m.surface, m.coarse_types FROM km.entity_mentions m WHERE m.doc_id = :d"
    " AND m.language = :l AND m.name_key = :k AND m.entity_id IS NOT NULL AND m.source <> :listed"
)


def _doc_key(
    conn: Connection, probe: Probe, own: Sequence[tuple[uuid.UUID, str | None]]
) -> tuple[uuid.UUID, str | None] | None:
    """THE DOCUMENT'S OWN ROW of the probe's key, or None (OI-1301, km.graph.subjects.road THE TYPE SPLIT). A name that is
    not split: its one row, unless the row's types in this document are on the other side of the probe's (never a bind
    across a person and a text). A part of a split name: the one row whose types in this document are on the part's side
    (none for 'unsure'); where several are, the one the part's own uses are already mentions of (a re-run); else none."""
    if not own:
        return None
    if not probe.part and len(own) > 1:
        return None
    types: dict[uuid.UUID, set[str]] = {e: set() for e, _s in own}
    prior: set[uuid.UUID] = set()
    uses = set(probe.uses)
    for r in conn.execute(
        _DOC_TYPES_SQL,
        {
            "d": probe.doc_id,
            "l": probe.language,
            "k": probe.name_key,
            "listed": _mentions.LISTED_ONLY,
        },
    ):
        if r.entity_id in types:
            types[r.entity_id].update(r.coarse_types or ())
            if (r.chunk_id, r.surface) in uses:
                prior.add(r.entity_id)
    if not probe.part:
        ((e, standing),) = own
        return None if _road.sides_conflict(probe.coarse_types, types[e]) else (e, standing)
    want = None if probe.part == _road.UNSURE else probe.part
    same = [(e, s) for e, s in own if _road.side_of(types[e]) == want]
    if len(same) > 1:
        same = [(e, s) for e, s in same if e in prior]
    return same[0] if len(same) == 1 else None


#: the spellings under which the document's own rows of a key hold it
_DOC_SPELLINGS_SQL = text(
    "SELECT DISTINCT m.entity_id, m.surface FROM km.entity_mentions m WHERE m.doc_id = :d AND m.language = :l"
    " AND m.name_key = :k AND m.entity_id IS NOT NULL AND m.listed_attach_id IS NULL ORDER BY m.entity_id"
)


def _spelled_so(conn: Connection, probe: Probe) -> set[uuid.UUID]:
    """The rows this document has already given a mention of the probe's own SPELLING (the plan key's: casefolded). Asked only
    of a name that a person's record holds on both its sides."""
    rows = conn.execute(
        _DOC_SPELLINGS_SQL, {"d": probe.doc_id, "l": probe.language, "k": probe.name_key}
    )
    mine = probe.surface.casefold()
    return {r.entity_id for r in rows if r.surface.casefold() == mine}


# ------------------------------------------------------------------------------------------------------ prepare: plan


def plan_holder(conn: Connection, probe: Probe) -> Plan:
    """A name every staged record of the document marks generic (1.2): the document's own row of the key if it has one
    (H-1: a holder's key is (document, language, name key)), else a new holder. No guard, no hand-over: a holder is never a
    side of a join (H-5)."""
    pick = _doc_key(conn, probe, _doc_rows(conn, probe))
    if pick is not None:
        return Plan(probe, DOC_KEY, *pick)
    return Plan(probe, HOLDER)


def plan(
    conn: Connection,
    cfg: Mapping[str, Any],
    levers: GraphLevers,
    probe: Probe,
    *,
    corpus: bool,
    hard_id: bool = True,
    replay: ReplaySource | None = None,
) -> Plan:
    """The first ask, in prepare (reads only). ``hard_id``: run the hard-identifier arm (resolve and relate both do).
    ``replay``: REPLAY MODE (1.11 step (4)): each holder's guard is the LOGGED outcome, never recomputed."""
    own = _doc_rows(conn, probe)
    pick = _doc_key(conn, probe, own)
    if pick is not None:
        return Plan(probe, DOC_KEY, *pick)
    p = Plan(probe, NEW)
    if hard_id:
        declined: list[dict[str, Any]] = []
        match = _hard_id_match(conn, probe, declined=declined, p=p)
        target, audit = hard_id_guard(conn, surface=probe.surface, match=match, declined=declined)
        p.hard_audit.extend(audit)
        if target is not None:
            if _hard_id_binds(conn, probe, target, corpus=corpus, p=p):
                p.path, p.join = HARD_ID, target
                _drop_against(p, target)
                return p
        _propose_shared(conn, probe, p)
    holders = holders_of(conn, probe.key, levers=levers)
    if not holders:
        return p
    off = _no_key_join(levers, probe)
    if off is not None:
        p.path = KEY_MINT
        p.counts[off] += 1
        p.handovers.extend(
            Handover("g_namesake", h, _holder_language(conn, h, probe)) for h in holders
        )
        return p
    for h in holders:
        p.reads[h] = read_holder(conn, cfg, probe, h, corpus=corpus, replay=replay)
    answer = ask(
        conn,
        [KeyHolder(r.entity_id, r.guard, r.hits, r.vetoed) for r in p.reads.values()],
        probe.unit,
    )
    if answer.join is not None:
        p.path, p.join = KEY_JOIN, answer.join
        _drop_against(p, answer.join)
        return p
    if answer.why is not None and len(own) > 1:
        # a person's record stopped it, and the document has rows of this name apart: the one that holds this spelling is the
        # document's own row of it (a re-resolve, relate after resolve), never a third
        so = _spelled_so(conn, probe)
        again = [(e, s) for e, s in own if e in so]
        if probe.part:  # OI-1301: a part takes only its own side's row of the spelling
            again = [(e, s) for e, s in again if _doc_key(conn, probe, [(e, s)]) is not None]
        if len(again) == 1:
            return Plan(probe, DOC_KEY, *again[0])
    p.path = KEY_MINT
    _count_person_mint(p, answer.why)
    p.handovers.extend(
        Handover("g_namesake", h, _holder_language(conn, h, probe)) for h in answer.propose
    )
    return p


def _no_key_join(levers: GraphLevers, probe: Probe) -> str | None:
    """Why the key join does not run for this name (the label it is counted under); None where it runs."""
    if not levers.merge_cells[admit_cell_of(probe.language)].key_join:
        return KEY_JOIN_OFF
    return PART_LABEL if is_part_label(probe.name_key) else None


def _holder_language(conn: Connection, entity_id: uuid.UUID, probe: Probe) -> str:
    """A holder's language for the hand-over's cell: its ledger row's; with none yet, the mention's own (it was found by the
    mention's key: CONTRACT-K3 3.3). The cell on the row is provisional: lane L3a decides under the cell it reads then."""
    language, _live = _side_language(conn, entity_id)
    return probe.language if language == "und" else language


def _one_cell(a: str, b: str) -> bool:
    """L-6: do the two sides of a hard-identifier hit fall in ONE cell of a join? One language with itself does
    (cells.merge_cell_of gives that language's cell); so do two codes of row 4, the pooled 'other' (an entity of those
    reads 'und' by the ENTITY-TO-CELL rule, so the pool cannot be told apart). Two DIFFERENT languages of the pooled
    'p_latin' do NOT: that cell is for same-language pairs of each of its six, and their pair has no merge cell
    (merge_cell_of is None): handed over and counted (V-CELL), never bound."""
    return a == b or admit_cell_of(a) == "other" == admit_cell_of(b)


@dataclass(frozen=True)
class _Owner:
    """One live owner of a hard-identifier token as the cell rule places it against the mention (L-6)."""

    entity_id: uuid.UUID
    #: its latest admission_ledger row's language; None: admission has not read the row
    ledger: str | None
    #: one cell of a join with the mention (:func:`_one_cell`)
    in_cell: bool
    #: its side's language for a hand-over's cell: its ledger row's; unread, the mention's where the two are one cell
    #: (CONTRACT-K3 3.3's side with no ledger row), else admit.language_now's
    language: str


def _owner_of(conn: Connection, probe: Probe, entity_id: uuid.UUID, ledger: str | None) -> _Owner:
    """An owner's place by the ENTITY-TO-CELL RULE: its ledger language ``ledger``; with no ledger row, the rule over its
    facts and mentions as they stand (km.graph.subjects.admit.language_now)."""
    if ledger is not None:
        return _Owner(entity_id, ledger, _one_cell(ledger, probe.language), ledger)
    from km.graph.subjects.admit import language_now  # admit_stage imports this module

    now = language_now(conn, entity_id)
    one = _one_cell(now, probe.language)
    return _Owner(entity_id, None, one, probe.language if one else now)


def _owners(
    conn: Connection,
    probe: Probe,
    *,
    near: bool,
    named: Sequence[uuid.UUID] | None = None,
    holds: Mapping[str, list[str]] | None = None,
) -> list[tuple[uuid.UUID, str | None]]:
    """One side of a number's owners (:data:`_TOKEN_OWNERS_SQL`), the things it names or those that hold it: (id, its
    ledger language or None), up to the bound + 1."""
    params = {
        "ids": None if named is None else list(named),
        "probe": None if holds is None else json.dumps(holds),
        "same": probe.language,
        "pooled": admit_cell_of(probe.language) == "other",
        "celled": list(_CELLED),
        "near": near,
        "n": HARD_ID_OWNERS_MAX + 1,
    }
    return [(r.entity_id, r.language) for r in conn.execute(_TOKEN_OWNERS_SQL, params)]


def _hand_over(p: Plan, o: _Owner) -> None:
    """One G-HARDID hand-over of the surface against ``o``: counted HARD_ID_HANDED, and HARD_ID_UNREAD for a row
    admission has not read; once a plan (two tokens of one owner hand it over once)."""
    if any(h.generator == "g_hardid" and h.other == o.entity_id for h in p.handovers):
        return
    if o.ledger is None:
        p.counts[HARD_ID_UNREAD] += 1
    p.counts[HARD_ID_HANDED] += 1
    p.handovers.append(Handover("g_hardid", o.entity_id, o.language, unread=o.ledger is None))


def _drop_against(p: Plan, row: uuid.UUID) -> None:
    """A hard identifier handed over against the very row the surface joins is no pair: not handed, not counted."""
    dropped = [h for h in p.handovers if h.generator == "g_hardid" and h.other == row]
    if not dropped:
        return
    p.handovers = [h for h in p.handovers if h not in dropped]
    _uncount(p, HARD_ID_HANDED, len(dropped))
    unread = sum(1 for h in dropped if h.unread)
    if unread:
        _uncount(p, HARD_ID_UNREAD, unread)


def _read_owners(
    conn: Connection,
    probe: Probe,
    near: Sequence[tuple[uuid.UUID, str | None]],
    far: Sequence[tuple[uuid.UUID, str | None]],
) -> tuple[list[_Owner], list[_Owner]]:
    """The owners read of one number, placed: those one cell with the mention, and the others (the near side's first)."""
    placed = [_owner_of(conn, probe, e, lang) for e, lang in near[:HARD_ID_OWNERS_MAX]]
    beyond = [_owner_of(conn, probe, e, lang) for e, lang in far[:HARD_ID_OWNERS_MAX]]
    return [o for o in placed if o.in_cell], [o for o in placed if not o.in_cell] + beyond


def _hand_over_all(p: Plan, owners: Sequence[_Owner], *, capped: bool) -> None:
    """Every owner read is handed over, in-cell first, up to :data:`HARD_ID_OWNERS_MAX` (the rest counted)."""
    if capped or len(owners) > HARD_ID_OWNERS_MAX:
        p.counts[HARD_ID_OWNERS_CAPPED] = (
            1  # once a surface: its number is asked by name and as held
        )
    for o in owners[:HARD_ID_OWNERS_MAX]:
        _hand_over(p, o)


def _hard_id_match(
    conn: Connection, probe: Probe, *, declined: list[dict[str, Any]], p: Plan
) -> HardIdMatch | None:
    """The one live thing NAMED by the standard's number the surface consists of (None at once for any other surface), its
    owners COUNTED INSIDE THE MENTION'S CELL (module text, item 2; F-1 (d)): its one owner inside the cell; with none
    inside, its one owner of another cell (handed over by :func:`_hard_id_binds`, never bound). Two or more inside, or
    more than :data:`HARD_ID_OWNERS_MAX` that may be inside (read inside, or unread): ambiguous, declined; owners of other
    cells never make it so, however many. Two or more of other cells and none inside: no owner to bind, not ambiguous
    here. Either way nothing is bound and each owner read is handed over (F-1 (a))."""
    number = own_number(probe.surface)
    if number is None:
        return None
    named = number_owners(conn, number)
    if not named:
        return None
    near = _owners(conn, probe, near=True, named=named)
    far = _owners(conn, probe, near=False, named=named)
    # an in-cell owner past the bound cannot be counted: more that may be inside than the bound is ambiguous
    capped = len(near) > HARD_ID_OWNERS_MAX
    inside, others = _read_owners(conn, probe, near, far)
    if not capped and len(inside) == 1:
        return HardIdMatch(inside[0].entity_id, number.kind, str(number))
    if not inside and len(near) + len(far) == 1:
        return HardIdMatch(others[0].entity_id, number.kind, str(number))
    if capped or len(inside) > 1:
        declined.append(
            {
                "reason": "ambiguous",
                "kind": number.kind,
                "token": str(number),
                "owners": len(near) if capped else len(inside),
                "owners_capped": capped,
            }
        )
        p.counts[HARD_ID_AMBIGUOUS] += 1
    _hand_over_all(p, inside + others, capped=capped or len(far) > HARD_ID_OWNERS_MAX)
    return None


def _propose_shared(conn: Connection, probe: Probe, p: Plan) -> None:
    """OI-1399: each number in the surface's name is handed over against each live thing that has it, wherever that thing
    has it from: the link model answers, code does not. By the names first, in any writing of the number
    (km.claims.blocking.number_owners), then by the stored identifiers (a mint keeps those of its passage too)."""
    asked: list[dict[str, Any]] = [
        {"named": ids}
        for n in sorted(numbers_within(probe.surface))
        for within in (False, True)  # the standard itself first: the bound never leaves it out
        if (ids := number_owners(conn, n, within=within))
    ]
    held = filter_binding_identifiers(dict(probe.binding_ids))
    asked += [{"holds": {kind: [v]}} for kind, values in held.items() for v in values]
    for by in asked:
        near = _owners(conn, probe, near=True, **by)
        far = _owners(conn, probe, near=False, **by)
        inside, others = _read_owners(conn, probe, near, far)
        _hand_over_all(p, inside + others, capped=max(len(near), len(far)) > HARD_ID_OWNERS_MAX)


def _hard_id_binds(
    conn: Connection, probe: Probe, target: uuid.UUID, *, corpus: bool, p: Plan
) -> bool:
    """L-6 and the distinct rule for a hard-identifier hit: bind, or hand it over as G-HARDID (counted). A target no
    ledger row names is never bound by code (module text, item 2): handed over, counted HARD_ID_UNREAD as well."""
    language, live = _ledger_side(conn, target)
    if not live:
        return False
    if _part_bars(
        conn, probe, target
    ):  # OI-1301: another side's row is handed over, never bound by code
        _hand_over(p, _owner_of(conn, probe, target, language))
        return False
    stopped = False
    if corpus:
        members = member_keys(conn, target)
        hits = distinct_hits(conn, probe.key, members)
        records, views = person_reads(conn, hits)
        stopped = hard_id_stopped(
            hits,
            holds_key=probe.key in members,
            unit=probe.unit,
            entity_id=target,
            records=records,
            views=views,
        )
    if language is not None and _one_cell(language, probe.language) and not stopped:
        return True
    # the hand-over's cell: the pair's by the target's language, or, unread and one cell with the mention, that cell (3.3:
    # a side with no ledger row takes the mention's language)
    _hand_over(p, _owner_of(conn, probe, target, language))
    return False


def _uncount(p: Plan, label: str, n: int) -> None:
    p.counts[label] -= n
    if p.counts[label] <= 0:
        del p.counts[label]


# ------------------------------------------------------------------------------------------------- commit: confirm


def lock(conn: Connection, ids: Iterable[uuid.UUID]) -> None:
    """The M31 advisory locks of ``ids``, sorted by their text, as resolve's commit and km.claims.merge take them."""
    for e in sorted({str(i) for i in ids}):
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:e))"), {"e": e})


def fence(conn: Connection, plans: Iterable[Plan], *, corpus: bool) -> Fence:
    """THE GUARD of one commit (km.graph.link.distinct.Fence), made AFTER its locks: over the names its plans write and the
    rows they may join. One statement; none on a personal store."""
    ps = [p for p in plans if p.probe.name_key]
    return Fence(
        conn,
        (p.probe.key for p in ps),
        (p.join for p in ps if p.join is not None),
        corpus=corpus,
    )


def confirm(
    conn: Connection,
    cfg: Mapping[str, Any],
    levers: GraphLevers,
    p: Plan,
    *,
    corpus: bool,
    guard: Fence,
) -> Plan:
    """The second ask, in the commit, AFTER the caller locked ``p.join`` (L2 ASKS TWICE). A planned join stands only if the
    same answer comes back from statements begun after the lock AND THE GUARD LETS IT (``guard``, one a commit: every join
    of the commit passes here, in its order, whatever its path, and is counted by the next); else the surface is minted
    (counted JOIN_TO_MINT) and handed over against the holders read now. A planned mint stays a mint; its hand-overs are
    those read now. A DOC_KEY join that stands carries the row's standing as read HERE (OI-1276): the callers take holder
    and key from it."""
    probe = p.probe
    if p.join is None:
        if p.path in (KEY_MINT, NEW) and probe.name_key:
            return _mint_again(conn, levers, p)
        return p
    turned = Plan(
        probe,
        KEY_MINT,
        reads=p.reads,
        # a G-HARDID pair prepare found (and counted) is handed over whatever becomes of the join
        handovers=[h for h in p.handovers if h.generator == "g_hardid"],
        hard_audit=p.hard_audit,
        counts=Counter(p.counts),
    )
    stands: Plan | None = None
    why: str | None = None
    if p.path == DOC_KEY:
        rows = dict(_doc_rows(conn, probe))
        if p.join in rows:
            # the row holds this name of this document already, so the bind adds nothing to it: unless his record holds the
            # name on both sides, where each spelling keeps the row it has and gains no other
            both = guard.on_both_sides(probe.unit)
            pick = _doc_key(conn, probe, [(p.join, rows[p.join])] if both else list(rows.items()))
            own_side = pick is not None and pick[0] == p.join
            if (
                p.join in _spelled_so(conn, probe) and (own_side or not probe.part)
                if both
                else own_side
            ):
                stands = replace(p, join_standing=rows[p.join])
            elif both:
                why = "unit_stop"
    elif p.path == HARD_ID:
        if _hard_id_binds(conn, probe, p.join, corpus=corpus, p=turned):
            stands = p
    elif p.path == KEY_JOIN:
        holders = holders_of(conn, probe.key, levers=levers)
        if p.join in holders and _no_key_join(levers, probe) is None:
            again = []
            for h in holders:
                before = p.reads.get(h)
                hits = distinct_hits(conn, probe.key, member_keys(conn, h)) if corpus else ()
                read = before.guard if before is not None else Guard.UNREAD
                # REVIEW-typesplit M2: the type split is asked of the row as it stands NOW, a row read in prepare too
                vetoed = (before is not None and before.vetoed) or _part_bars(conn, probe, h)
                again.append(KeyHolder(h, read, hits, vetoed))
            answer = ask(conn, again, probe.unit)
            if answer.join == p.join:
                stands = p
            why = answer.why
    if stands is not None:
        if p.path != DOC_KEY:
            why = guard.stops(p.join, probe.unit)
        if why is None:
            guard.gave(p.join, probe.unit)
            return stands
        if (
            p.path == HARD_ID
        ):  # the identifier still says something: the link stage is asked, not told
            _hand_over(turned, _owner_of(conn, probe, p.join, _ledger_side(conn, p.join)[0]))
    if (
        p.path == HARD_ID
    ):  # a bind proposed nothing: the mint it became asks about every pair with its number
        _propose_shared(conn, probe, turned)
    _count_person_mint(turned, why)
    turned.counts[JOIN_TO_MINT] += 1
    return _mint_again(conn, levers, turned)


def apart(guard: Fence, q: Plan, others: int) -> bool:
    """The OTHER spellings of this name in the document (``others`` of them) are each a row of their own, not the lead's: a
    person's record holds the name of this document on BOTH its sides, so that nothing says they are one thing
    (FRAGMENT-P-ANCHOR r1.1 S-12, K-13). Counted a spelling, under the one label. With no such record they share one row."""
    if not others or not q.probe.name_key or not guard.on_both_sides(q.probe.unit):
        return False
    for _ in range(others):
        _count_person_mint(q, "own_batch")
    return True


def _mint_again(conn: Connection, levers: GraphLevers, p: Plan) -> Plan:
    """A mint's hand-overs as the commit reads the holders (the G-HARDID ones already found are kept)."""
    keep = [h for h in p.handovers if h.generator == "g_hardid"]
    holders = holders_of(conn, p.probe.key, levers=levers)
    p.handovers = keep + [
        Handover("g_namesake", h, _holder_language(conn, h, p.probe)) for h in holders
    ]
    if holders and p.path == NEW:
        p.path = KEY_MINT
    return p


# --------------------------------------------------------------------------------------------- writing the hand-overs

_KEY_OF_SQL = text(
    "SELECT a.language, a.name_key FROM km.entity_aliases a WHERE a.entity_id = :e AND a.name_key IS NOT NULL"
    " ORDER BY (a.alias = (SELECT canonical_name FROM km.entities WHERE entity_id = :e)) DESC,"
    ' a.language COLLATE "C", a.name_key COLLATE "C" LIMIT 1'
)


def side_key(conn: Connection, entity_id: uuid.UUID) -> NameKey | None:
    """LinkSide.key's rule (C-31): the keyed alias row spelled as the canonical name, else the first keyed one in
    code-point order; None: no keyed alias (vocab.NO_KEYED_ALIAS)."""
    row = conn.execute(_KEY_OF_SQL, {"e": entity_id}).first()
    return None if row is None else (row.language, row.name_key)


def write_handovers(
    conn: Connection,
    row: uuid.UUID,
    language: str,
    handovers: Iterable[Handover],
    evidence: Evidence,
    counts: Counter[str],
    *,
    corpus: bool,
) -> int:
    """Write each hand-over of the surface's row ``row`` (of ``language``) through INSERT_CANDIDATE_SQL, in the commit.
    Not written, COUNTED: on the personal plane; a pair with no merge cell (V-CELL); a side with no keyed alias
    (vocab.NO_KEYED_ALIAS); a pair of one row (the surface was bound to it after all). Returns the rows written."""
    n = 0
    seen: set[tuple[str, uuid.UUID]] = set()
    for h in handovers:
        if h.other == row or (h.generator, h.other) in seen:
            continue
        seen.add((h.generator, h.other))
        if not corpus:
            counts[PERSONAL_COUNTED] += 1
            continue
        cell = merge_cell_of(language, h.other_language)
        if cell is None:
            counts[NO_CELL_COUNTED] += 1
            continue
        mine, theirs = side_key(conn, row), side_key(conn, h.other)
        if mine is None or theirs is None:
            counts[NO_KEYED_ALIAS] += 1
            continue
        candidate = CandidateHandover(
            generator=h.generator,
            entity_a=row,
            entity_b=h.other,
            name_key_a=mine[1],
            name_key_b=theirs[1],
            language_a=language,
            language_b=h.other_language,
            cell=cell,
            evidence=evidence,
        )
        conn.execute(text(INSERT_CANDIDATE_SQL), candidate.params())
        counts[h.generator] += 1
        n += 1
    return n


_SUBJECTS_META_SQL = text(
    "UPDATE km.documents SET meta = jsonb_set(COALESCE(meta, '{}'::jsonb), '{subjects}',"
    " COALESCE(meta -> 'subjects', '{}'::jsonb) || jsonb_build_object(CAST(:stage AS text), CAST(:rec AS jsonb)))"
    " WHERE doc_id = :d"
)


def record_counts(
    conn: Connection, doc_id: uuid.UUID, stage: str, record: Mapping[str, Any]
) -> None:
    """documents.meta.subjects.<stage>: the run's counts by label (replaced per run; labels and counts only, LANE.09)."""
    conn.execute(
        _SUBJECTS_META_SQL,
        {"d": doc_id, "stage": stage, "rec": json.dumps(dict(record), sort_keys=True)},
    )
