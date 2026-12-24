"""WHAT A MERGE MOVES BESIDE FACTS AND RELATIONS, AND HOW ITS REVERSAL PUTS IT BACK (DESIGN-KG r1.6 1.5.7; CONTRACT-K3 3.8
THE ALIAS RULE, NOTES (c); C-29, C-30): the mentions, the name keys of the alias rows, and the two refusals of a merge
(a holder or a retired row is never a side: H-5, AL-3.1). Called by :mod:`km.claims.merge` for EVERY merge and unmerge,
whatever its door; both planes (km.entity_mentions is a store's own there), but the decision ledger is the corpus plane's.

THE RECORD of one merge is its 'entity.merge' audit row, as ever. What this module adds to it stands under ONE key,
:data:`RECORD_KEY`, and only where the loser had a mention or a keyed alias row: on a store the graph has not written,
a merge writes what it always wrote (pinned: tests/integration/test_merge_lever_off_golden.py). Its reversal follows the
rule below (D-2454): in the goldens' states it writes what it wrote but for the two keys every reversal writes
(``merge_id``, ``returned``); where reversals come out of order it puts items where the rule says, not where the old replay
did (REVIEW-OI1252 P-1).

    mentions            [[chunk id, sha256 of the surface]]   the mentions that moved. One passage may name BOTH things, so
                        a chunk id alone would not restore them; no surface is copied into an audit row
    seen_counts         [[sha256 of the alias, n]]            n the loser's count added to an alias row the survivor had
    alias_keys_filled   [sha256 of the alias]                 the rows of those that had no name key and took the loser's
    keys                [sha256 of "language\\x1fname key"]    the names that came with the loser and were not the survivor's

THE REVERSAL takes back only WHAT THE SURVIVOR STILL HOLDS: a mention or a fact that a later detach gave another row stays
there, one whose passage is gone is skipped, and a mention bound after the merge stays with the survivor, with its alias
row (THE ALIAS RULE). Those of them that stand under a name that came with the loser joined by key because of the merge:
they are COUNTED, and the detach is the act that can move them.

A SURVIVOR THAT WAS MERGED ON (an inner merge undone while a later one stands): what the loser brought is now held by the
row that stands, so it is taken from there, and its names and identifiers from every row of the line between. Who is bound to
what is then as if the inner merge had never been; newest first is the exact way, counts of names included.

"STILL" IS CONTINUITY (OI-1252; REVIEW-CF1d-code section 8): a mention, a fact or a relation END goes back only if it stayed
in the survivor's line since the merge, never because the row that stands holds it NOW. An item that left the line (an
inner reversal gave it back to its own loser) and came back with another row (that row absorbed the row that stands, or
the row that stands absorbed it: the survivor itself) is that row's: it stays. :func:`continuity` reads it from records
only, never from where items are now:
  (a) every later merge of the line carried it (:func:`carried_along`: their own records);
  (b) no reversal made after this merge, of a merge made BEFORE it, gave it back, and no DETACH made after this merge
      moved it (:func:`taken_out`). Such a reversal's loser was merged away throughout, so never a row of this line: what
      it gave left the line. A reversal of a merge made after this one gives an item of the line back to a row of the
      line (that merge took it from the line's top), so it takes nothing out. A detach (km.graph.subjects.detach) moves
      what it moves to a row it mints, never a row of any line, so whatever it moved after this merge left the line, or
      had left it before (OI-1265: a re-join that merges the minted row back brings it back WITH that row, whose it is);
      a detach made BEFORE this merge is not read (what it moved and a merge brought back before this one is in this
      merge's record as the loser's). The first act that takes an item out is therefore always of kind (b).
THE RECORD IN FORCE (REVIEW-OI1252 F-2): the record a reversal is handed is that of the newest 'entity.merge' row of its
pair; an older one (the pair merged, undone and merged again: `km entities unmerge --audit-id` takes any row) lists what
THAT merge moved and would be read against the newer merge's time: refused, nothing written. A RELATION THAT A MERGE
DROPPED on a collision (this merge or any other; a list in one passage makes such duplicates ordinary) is in no later
record while it has no row: where its ends belong is read by the same rule from the whole log, and a row is made, moved or
left by that (:mod:`km.graph.link.folds`, OI-1267; it took the place of REVIEW-OI1252's F-3 and F-4 paths).
EVERY REVERSAL BY THE ONE RULE (REVIEW-OI1252 F-1 and P-1; D-2454, the third stated exception to PLAN-K3 r1 3.0
LEVER-OFF EQUIVALENCE): a merge with no record of this module (its loser had no mention and no keyed alias row) is
reversed by the same rule, from the row that stands, and its line may hold merges of both kinds. EVERY REVERSAL records,
under this key, the audit id of the merge it undid and the ids it ACTUALLY gave back (``merge_id``, ``returned``:
mentions as above, facts, relation ends [relation id, 'subj' | 'obj']): what its merge's record lists is not what it gave
(the row that stands may no longer hold it). Ids and hashes only (AL-2.8). A plain reversal writes those two keys alone;
one of a merge with this module's record writes its counts beside them (:class:`Returned`).
THE DOORS (D-2454; REVIEW-OI1252 section 7): only the link plane asks NO_KEYED_ALIAS before it merges (a link decision
is about a name: the plane's own reason, not the reversal's). Review accept and the adjudication writeback
(km.api.review._merge_entities), format-twin repair (km.claims.format_twin_repair) and the designator rejoin
(km.claims.designator_split) merge any two live rows, a loser with no mention and no keyed alias row included, so a line
holds merges of both kinds. NO DOOR NEEDS A GUARD FOR THE REVERSAL'S SAKE: every reversal is read by the one rule and
records what it gave back, so a merge any door writes is reversed by its record as the link plane's are, whichever door
undoes it and in whatever order (tests/integration/graph/link/test_restore_continuity.py: the histories of both kinds and
with no record, P1, P1b, P1c, a line of both kinds). A guard on a door would not mend what stays outside the rule either:
the acts that move items with no record, below.
THE DETACH (OI-1265): (b) reads every 'entity.detach' row made AFTER the merge undone (``id`` greater than the merge's;
none before it), whichever row it detached from: its facts, its mentions and its relation ENDS (``relation_ends``,
[relation id, 'subj' | 'obj'], what its two UPDATEs moved). A row written before OI-1265 names its relations without
their side (``relation_ids`` alone): BOTH ends of each are read as moved, so such a row can only err by keeping an end
of the relation's other side on the row that stands (withheld), never by giving an end to a row that no longer holds it;
no such row exists on any store (km held 0 'entity.detach' rows when OI-1265 was fixed, before `km adjudicate link detach`).
NOT READ (limits): a reversal written before OI-1252, or a plain one before D-2454 (no ``merge_id``; km had none); the
repairs that move facts and relation ends (km.claims.designator_split and its rejoin, km.claims.translit_bind's
unbind): an item they take out and a merge brings back into the line is still given back. CF-1d's histories
(tests/integration/graph/_histories.py) detach by hand and write no 'entity.detach' row, so their pull-backs by detach
and re-join (pinned at 2) are those of an act with no record, not of L2's detach."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final

from sqlalchemy import Connection, text

from km.common.db import current_plane
from km.graph.link.folds import Settled
from km.graph.link.folds import read as read_folds

__all__ = [
    "RECORD_KEY",
    "CarriedAliases",
    "Continuity",
    "Held",
    "Item",
    "Returned",
    "carried_along",
    "carry",
    "continuity",
    "dropped_relation_ends",
    "items_of",
    "keys_that_came",
    "last_merged_in",
    "line_of",
    "put_back",
    "refuse_not_a_side",
    "refuse_retired",
    "restore_relations",
    "retired_in_line",
    "reversal_record",
    "stamp_reversal",
    "still_held",
    "take_identifiers",
    "taken_out",
]

#: The key of the reversal record under which this module's part stands.
RECORD_KEY: Final = "graph"

_SHA = "encode(sha256(convert_to({0}, 'UTF8')), 'hex')"
_KEY_SHA = _SHA.format("{0}.language || chr(31) || {0}.name_key")

_STANDINGS_SQL = text(
    "SELECT entity_id, standing FROM km.entities WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
    " AND standing IN ('holder', 'retired')"
)


def refuse_not_a_side(conn: Connection, *, winner: uuid.UUID, loser: uuid.UUID) -> None:
    """H-5 / AL-3.1: neither side of a merge is a holder or a retired row, whichever door asks. ValueError, as the merge's
    other preconditions."""
    for r in conn.execute(_STANDINGS_SQL, {"ids": [winner, loser]}):
        role = "winner" if r.entity_id == winner else "loser"
        raise ValueError(f"cannot merge {role} entity {r.entity_id}: standing={r.standing!r}")


_RETIRED_SQL = text(
    "WITH RECURSIVE up AS (SELECT entity_id, merged_into, standing FROM km.entities WHERE entity_id = :l"
    " UNION SELECT e.entity_id, e.merged_into, e.standing FROM km.entities e JOIN up ON e.entity_id = up.merged_into)"
    " SELECT entity_id FROM up WHERE standing = 'retired' ORDER BY 1 LIMIT 1"
)


def retired_in_line(conn: Connection, *, loser: uuid.UUID) -> uuid.UUID | None:
    """A retired row among the loser of a merge, its survivor and every row the survivor was merged into since; ``None``:
    there is none."""
    return conn.execute(_RETIRED_SQL, {"l": loser}).scalar()


def refuse_retired(conn: Connection, *, loser: uuid.UUID) -> None:
    """A MERGE WHOSE ROW IS RETIRED IS NOT IN FORCE (REVIEW-P-ANCHOR-r1-SCOPED m-10; FRAGMENT-P-ANCHOR r1.1 section 6): the
    row was retired by a rebuild of the store, or by a removal that left it nothing. Its facts, if the store still has
    them, are another row's now: a fact's id outlives a rebuild (DESIGN-KG 1.11), so that the reversal record of a merge
    of the EARLIER build would take the rebuilt facts onto a row no reader looks at. ValueError, as the reversal's other
    precondition, whichever door asks; nothing is written."""
    gone = retired_in_line(conn, loser=loser)
    if gone is not None:
        raise ValueError(
            f"cannot unmerge {loser}: entity {gone} of its line is retired (the merge is not in force)"
        )


# ------------------------------------------------------------------------------------------------------------ the merge

_CAME_SQL = text(
    f"SELECT DISTINCT {_KEY_SHA.format('k')} FROM ("
    "SELECT a.language, a.name_key FROM km.entity_aliases a WHERE a.entity_id = :l AND a.name_key IS NOT NULL"
    " UNION SELECT m.language, m.name_key FROM km.entity_mentions m WHERE m.entity_id = :l"
    " EXCEPT (SELECT a.language, a.name_key FROM km.entity_aliases a WHERE a.entity_id = :w AND a.name_key IS NOT NULL"
    " UNION SELECT m.language, m.name_key FROM km.entity_mentions m WHERE m.entity_id = :w)) k ORDER BY 1"
)
_KEYED_SQL = text(
    "SELECT EXISTS (SELECT 1 FROM km.entity_mentions WHERE entity_id = :l)"
    " OR EXISTS (SELECT 1 FROM km.entity_aliases WHERE entity_id = :l AND name_key IS NOT NULL)"
)
#: The alias carry's key half (CONTRACT-K3 3.8, the COALESCE of NOTES (c) (i)): every alias the loser has, the survivor now
#: has; a row that has no key takes the loser's.
_FILL_KEYS_SQL = text(
    "UPDATE km.entity_aliases w SET name_key = l.name_key FROM km.entity_aliases l"
    " WHERE w.entity_id = :w AND l.entity_id = :l AND l.alias = w.alias AND w.name_key IS NULL"
    " AND l.name_key IS NOT NULL RETURNING w.alias, " + _SHA.format("w.alias") + " AS sha"
)
_MOVE_MENTIONS_SQL = text(
    "WITH moved AS (UPDATE km.entity_mentions SET entity_id = :w WHERE entity_id = :l RETURNING chunk_id, surface)"
    f" SELECT chunk_id::text AS chunk_id, {_SHA.format('surface')} AS surface FROM moved ORDER BY 1, 2"
)
_SHA_OF_SQL = text(
    "SELECT x.alias, " + _SHA.format("x.alias") + " FROM unnest(CAST(:a AS text[])) x(alias)"
)


@dataclass(frozen=True)
class CarriedAliases:
    """The alias rows the merge carried (km.claims.merge, step 4a): the ones it added, and the count it added to each the
    survivor had."""

    added: Sequence[str]
    collided: Mapping[str, int]


def carry(
    conn: Connection, *, winner: uuid.UUID, loser: uuid.UUID, aliases: CarriedAliases
) -> dict[str, Any] | None:
    """Move the loser's mentions and carry the name keys of its alias rows; the part of the record that undoes it, or
    ``None`` where the loser has neither a mention nor a keyed alias row (then nothing is written)."""
    ends = {"w": winner, "l": loser}
    if not conn.execute(_KEYED_SQL, {"l": loser}).scalar_one():
        return None
    came = list(conn.execute(_CAME_SQL, ends).scalars())
    filled = {r.alias: r.sha for r in conn.execute(_FILL_KEYS_SQL, ends)}
    mentions = [[r.chunk_id, r.surface] for r in conn.execute(_MOVE_MENTIONS_SQL, ends)]
    shas = dict((r[0], r[1]) for r in conn.execute(_SHA_OF_SQL, {"a": sorted(aliases.collided)}))
    return {
        "mentions": mentions,
        "seen_counts": sorted([shas[a], n] for a, n in aliases.collided.items()),
        "alias_keys_filled": sorted(s for a, s in filled.items() if a not in set(aliases.added)),
        "keys": came,
    }


def dropped_relation_ends(
    dropped: Sequence[Mapping[str, Any]], *, winner: uuid.UUID, loser: uuid.UUID
) -> list[str]:
    """Both ends of each relation the merge dropped, as they stand after it: the loser's page retires, its survivor's and
    the other end's are written again (AL-3.1; OI-1217)."""
    ends = {str(r[k]) for r in dropped for k in ("subj_id", "obj_id")}
    return sorted((ends - {str(loser)}) | {str(winner)}) if ends else []


# --------------------------------------------------------------------------------------------------------- the reversal


def last_merged_in(conn: Connection, winner: uuid.UUID) -> uuid.UUID | None:
    """The last row merged into ``winner`` whose merge is in force (``merged_from``, which an unmerge takes its loser out of)."""
    sql = text("SELECT merged_from[cardinality(merged_from)] FROM km.entities WHERE entity_id = :w")
    return conn.execute(sql, {"w": winner}).scalar()


_KEYS_CAME_SQL = text(
    "SELECT k.language, k.name_key FROM ("
    "SELECT a.language, a.name_key FROM km.entity_aliases a WHERE a.entity_id = :w AND a.name_key IS NOT NULL"
    " UNION SELECT m.language, m.name_key FROM km.entity_mentions m WHERE m.entity_id = :w) k"
    f" WHERE {_KEY_SHA.format('k')} = ANY(CAST(:k AS text[])) ORDER BY 1, 2"
)


def keys_that_came(
    conn: Connection, winner: uuid.UUID, record: Mapping[str, Any]
) -> tuple[tuple[str, str], ...]:
    """Of the names that came to ``winner`` with this merge's loser (the record's ``keys``, digests), those it still holds
    once the merge is undone: by the mentions that joined it by key because of the merge (THE STRAYS,
    FRAGMENT-P-ANCHOR r1.1 S-5). Asked after the restore."""
    came = list((record.get(RECORD_KEY) or {}).get("keys") or [])
    if not came:
        return ()
    rows = conn.execute(_KEYS_CAME_SQL, {"w": winner, "k": came})
    return tuple((r.language, r.name_key) for r in rows)


@dataclass(frozen=True)
class Returned:
    """What a reversal found: ids and counts for its audit row."""

    #: mentions bound to the survivor since, under a name that came with the loser: they stay (NOTES (c))
    mentions_left: int
    #: mentions and relations of the record that were not put back: the passage is gone, or another act moved them
    mentions_skipped: int
    aliases_kept: int
    #: the mentions it put back, [chunk id, sha256 of the surface], sorted (OI-1252: what it gave, not what was asked)
    mentions: tuple[tuple[str, str], ...] = ()

    def ref(self) -> dict[str, int]:
        return {
            "mentions_left": self.mentions_left,
            "mentions_skipped": self.mentions_skipped,
            "aliases_kept": self.aliases_kept,
        }


@dataclass(frozen=True)
class Held:
    """One row of the line a merge's survivor stands in: the survivor, then each row the one before was merged into."""

    entity_id: uuid.UUID
    #: the reversal record of the merge that took the row before it into this one; {} for the survivor itself
    record: Mapping[str, Any]


_LINE_SQL = text(
    "WITH RECURSIVE up AS (SELECT entity_id, merged_into, CAST(NULL AS uuid) AS below, 0 AS n FROM km.entities"
    "   WHERE entity_id = :w"
    " UNION ALL SELECT e.entity_id, e.merged_into, up.entity_id, up.n + 1 FROM km.entities e"
    "   JOIN up ON e.entity_id = up.merged_into WHERE up.n < 1000)"
    " SELECT up.entity_id, (SELECT a.ref FROM km.audit_log a WHERE a.action = 'entity.merge'"
    "   AND a.ref ->> 'winner' = CAST(up.entity_id AS text) AND a.ref ->> 'loser' = CAST(up.below AS text)"
    "   ORDER BY a.id DESC LIMIT 1) AS ref FROM up ORDER BY up.n"
)


def line_of(conn: Connection, winner: uuid.UUID) -> tuple[Held, ...]:
    """The survivor of a merge and the rows it has been merged into since, the row that stands last."""
    return tuple(Held(r.entity_id, r.ref or {}) for r in conn.execute(_LINE_SQL, {"w": winner}))


#: ONE THING A MERGE MOVES (OI-1252): ('mention', chunk id, sha256 of the surface), ('fact', claim id) or ('relation',
#: relation id, 'subj' | 'obj'): a relation is two ends, and each end belongs to the row it names.
Item = tuple[str, ...]
_SIDES: Final = ("subj", "obj")


def items_of(record: Mapping[str, Any]) -> set[Item]:
    """What a merge moved from its loser, by its own reversal record: the mentions under :data:`RECORD_KEY`, the facts, and
    the relation ends that named the loser (``moved_relation_ids`` keeps each relation's two ends as they were)."""
    loser = str(record.get("loser"))
    out: set[Item] = {
        ("mention", str(c), str(s)) for c, s in (record.get(RECORD_KEY) or {}).get("mentions") or []
    }
    out |= {("fact", str(c)) for c in record.get("moved_claim_ids") or []}
    for m in record.get("moved_relation_ids") or []:
        out |= {
            ("relation", str(m["relation_id"]), s) for s in _SIDES if str(m[f"{s}_id"]) == loser
        }
    return out


def carried_along(line: Sequence[Held]) -> set[Item] | None:
    """(a) of the module's rule: what EVERY later merge of the line carried on from the row below it, by each one's own
    record; ``None`` where the survivor stands itself (no later merge to ask). An item that left the line since and came
    back when its row ABSORBED the row that stands was carried by no merge of the line (REVIEW-CF1d-code 8 (1))."""
    if len(line) < 2:
        return None
    rows = [items_of(row.record) for row in line[1:]]
    return set.intersection(*rows)


_MERGE_ID_SQL = text(
    "SELECT a.id, a.ref FROM km.audit_log a WHERE a.action = 'entity.merge' AND a.ref ->> 'winner' = CAST(:w AS text)"
    " AND a.ref ->> 'loser' = CAST(:l AS text) ORDER BY a.id DESC LIMIT 1"
)
#: The reversals since merge :m of merges older than it (audit_log_entity_merge_idx, bounded by id > :m). One with no
#: ``merge_id`` (written before OI-1252, or a plain one before D-2454) is not read.
_TAKEN_OUT_SQL = text(
    f"SELECT a.ref -> '{RECORD_KEY}' -> 'returned' AS returned FROM km.audit_log a"
    " WHERE a.action = 'entity.unmerge' AND a.id > :m"
    f" AND CAST(a.ref -> '{RECORD_KEY}' ->> 'merge_id' AS bigint) < :m"
)


def _returned_items(returned: Mapping[str, Any] | None) -> set[Item]:
    r = returned or {}
    out: set[Item] = {("mention", str(c), str(s)) for c, s in r.get("mentions") or []}
    out |= {("fact", str(c)) for c in r.get("facts") or []}
    out |= {("relation", str(i), str(s)) for i, s in r.get("relation_ends") or []}
    return out


#: The detaches since merge :m (OI-1265), whichever row each detached from. No index of its own (km.audit_log's primary
#: key from :m on; REVIEW-OI1252-fold measures it): an index is a migration, recommended, not made here.
_DETACHED_SQL = text(
    "SELECT a.ref FROM km.audit_log a WHERE a.action = 'entity.detach' AND a.id > :m ORDER BY a.id"
)


def _detached_items(ref: Mapping[str, Any]) -> set[Item]:
    """What one detach moved, as items: its mentions, its facts, its relation ends (both ends of each relation of a row
    written before OI-1265, which names no side: the module text)."""
    out: set[Item] = {("mention", str(c), str(s)) for c, s in ref.get("mentions") or []}
    out |= {("fact", str(c)) for c in ref.get("claim_ids") or []}
    ends = ref.get("relation_ends")
    if ends is None:
        out |= {("relation", str(i), s) for i in ref.get("relation_ids") or [] for s in _SIDES}
    else:
        out |= {("relation", str(i), str(s)) for i, s in ends}
    return out


def taken_out(conn: Connection, *, merge_id: int) -> set[Item]:
    """(b) of the module's rule: what a reversal made after merge ``merge_id``, of a merge made before it, gave back, and
    what a detach made after it moved (OI-1265)."""
    out: set[Item] = set()
    for r in conn.execute(_TAKEN_OUT_SQL, {"m": merge_id}):
        out |= _returned_items(r.returned)
    for r in conn.execute(_DETACHED_SQL, {"m": merge_id}):
        out |= _detached_items(r.ref)
    return out


@dataclass(frozen=True)
class Continuity:
    """What of a merge's record stayed in its survivor's line since the merge (the module's rule): only that may go back."""

    #: the audit id of the merge being undone
    merge_id: int
    items: frozenset[Item]

    def facts(self, claim_ids: Iterable[str]) -> list[str]:
        return [c for c in claim_ids if ("fact", str(c)) in self.items]


def continuity(
    conn: Connection,
    *,
    winner: uuid.UUID,
    loser: uuid.UUID,
    line: Sequence[Held],
    record: Mapping[str, Any],
) -> Continuity:
    """Read BEFORE the reversal moves anything; from the audit records alone, never from where items are now. A merge in
    force with no 'entity.merge' row of its pair cannot be undone by its record: ValueError, as the reversal's other
    preconditions, nothing written."""
    row = conn.execute(_MERGE_ID_SQL, {"w": str(winner), "l": str(loser)}).first()
    if row is None:
        raise ValueError(f"cannot unmerge {loser}: no entity.merge audit row of it into {winner}")
    # the record must be that of the merge IN FORCE: an older merge of the same pair (undone, then merged again) lists
    # what that merge moved, and its continuity would be read against the newer merge's time (REVIEW-OI1252 F-2)
    if _canon(row.ref) != _canon(record):
        raise ValueError(
            f"cannot unmerge {loser}: the record given is not that of the merge in force (audit id {row.id})"
        )
    merge_id = int(row.id)
    out = taken_out(conn, merge_id=merge_id)
    mine = items_of(record) - out
    keep = set(mine)
    along = carried_along(line)
    if along is not None:
        keep &= along
    return Continuity(merge_id, frozenset(keep))


def _canon(ref: Mapping[str, Any] | None) -> str:
    return json.dumps(json.loads(json.dumps(ref or {}, default=str)), sort_keys=True)


def reversal_record(
    returned: Returned,
    kept: Continuity,
    *,
    facts: Iterable[str],
    relation_ends: Iterable[tuple[str, str]],
    relations_left: Sequence[str] = (),
    counts: bool,
) -> dict[str, Any]:
    """The reversal's part of its audit row: the merge it undid and what it gave back, ids and hashes only; ``counts``
    (a merge with this module's record) the counts of its mentions and alias rows before them. A plain reversal (D-2454)
    writes only the two keys its later reversals read. ``relations_left``, where there are any: the relations it left as
    they are because the record does not say where they belong (OI-1267; :mod:`km.graph.link.folds`)."""
    return {
        **(returned.ref() if counts else {}),
        "merge_id": kept.merge_id,
        "returned": {
            "mentions": [list(m) for m in returned.mentions],
            "facts": sorted(str(c) for c in facts),
            "relation_ends": sorted([str(i), str(s)] for i, s in relation_ends),
        },
        **({"relations_left": sorted(relations_left)} if relations_left else {}),
    }


_HELD_SQL = text(
    "SELECT claim_id FROM km.claims WHERE entity_id = :w AND claim_id = ANY(CAST(:ids AS text[]))"
)
_ROWS_LEFT_SQL = text("SELECT count(*) FROM km.claims WHERE claim_id = ANY(CAST(:ids AS text[]))")


def still_held(
    conn: Connection, *, holder: uuid.UUID, claim_ids: Sequence[str]
) -> tuple[list[str], int]:
    """The facts of the record that ``holder`` still holds, in the record's order, and how many of the record are gone from
    the store."""
    ids = list(claim_ids)
    held = set(conn.execute(_HELD_SQL, {"w": holder, "ids": ids}).scalars())
    left = int(conn.execute(_ROWS_LEFT_SQL, {"ids": ids}).scalar_one())
    return [c for c in ids if c in held], len(ids) - left


#: Only the ends the merge re-pointed, and only where they still stand at the survivor: the other end may have been
#: merged on since, and is right where it is.
_REPOINT_SQL = text(
    "UPDATE km.relations SET subj_id = CASE WHEN :s AND subj_id = :w THEN :l ELSE subj_id END,"
    " obj_id = CASE WHEN :o AND obj_id = :w THEN :l ELSE obj_id END WHERE relation_id = :r"
)
_ENDS_SQL = text("SELECT subj_id, obj_id FROM km.relations WHERE relation_id = :r FOR UPDATE")


def restore_relations(
    conn: Connection,
    *,
    holder: uuid.UUID,
    winner: uuid.UUID,
    loser: uuid.UUID,
    record: Mapping[str, Any],
    keep: Continuity,
) -> Settled:
    """The relations back at the ends they had. One that no merge ever dropped: the ends of the record that were the
    loser's, those only that stayed in the line (``keep``, OI-1252) and that the row that stands holds. One that a merge
    dropped, this one or any other, and whether or not it has a row now: by :mod:`km.graph.link.folds` (OI-1267). The ends
    it gave back are what it wrote, not what it was asked."""
    me = str(loser)
    folds = read_folds(conn, holder=holder)
    gave: list[tuple[str, str]] = []
    for m in record.get("moved_relation_ids") or []:
        rid = str(m["relation_id"])
        if rid in folds.ids:
            continue
        want = {s for s in _SIDES if str(m[f"{s}_id"]) == me and ("relation", rid, s) in keep.items}
        now = conn.execute(_ENDS_SQL, {"r": rid}).first() if want else None
        if now is None:
            continue
        back = [s for s in _SIDES if s in want and getattr(now, f"{s}_id") == holder]
        if back:
            conn.execute(
                _REPOINT_SQL,
                {"s": "subj" in back, "o": "obj" in back, "w": holder, "l": loser, "r": rid},
            )
            gave += [(rid, s) for s in back]
    settled = folds.reversed(winner=winner, loser=loser)
    return replace(settled, ends=(*gave, *settled.ends))


_PUT_BACK_SQL = text(
    "UPDATE km.entity_mentions m SET entity_id = :l FROM unnest(CAST(:c AS uuid[]), CAST(:s AS text[])) AS u(chunk_id, sha)"
    f" WHERE m.chunk_id = u.chunk_id AND {_SHA.format('m.surface')} = u.sha AND m.entity_id = :w"
    " RETURNING CAST(m.chunk_id AS text) AS chunk_id, u.sha"
)
#: The survivor still needs the row (THE ALIAS RULE): a mention bound to it is spelled so; or one has the row's name key
#: and no other row of the survivor does; or another row merged into it has the same alias. A row whose key the survivor
#: has under a spelling of its own goes, or a reversal would not be exact.
_NEEDED = (
    # A sweep cannot turn a borrowed name into the winner's own alias on reversal.
    "(EXISTS (SELECT 1 FROM km.entity_mentions m WHERE m.entity_id = a.entity_id AND m.name_key = a.name_key"
    "   AND m.listed_attach_id IS NULL"
    "   AND (m.surface = a.alias OR NOT EXISTS (SELECT 1 FROM km.entity_aliases o WHERE o.entity_id = a.entity_id"
    "     AND o.name_key = a.name_key AND o.alias <> a.alias)))"
    " OR EXISTS (SELECT 1 FROM km.entities s JOIN km.entity_aliases x ON x.entity_id = s.entity_id"
    "   WHERE s.merged_into = :w AND s.entity_id <> :l AND x.alias = a.alias))"
)
_DROP_ADDED_SQL = text(
    f"DELETE FROM km.entity_aliases a WHERE a.entity_id = :w AND {_SHA.format('a.alias')} = ANY(CAST(:s AS text[]))"
    f" AND NOT {_NEEDED}"
)
_LESS_SEEN_SQL = text(
    "UPDATE km.entity_aliases a SET seen_count = GREATEST(a.seen_count - u.n, 1)"
    " FROM unnest(CAST(:s AS text[]), CAST(:n AS integer[])) AS u(sha, n)"
    f" WHERE a.entity_id = :w AND {_SHA.format('a.alias')} = u.sha"
)
#: A row both had: the loser's count goes, and the row with it where nothing of the survivor's own is left in it (it was
#: an added row of a merge undone before this one).
_LESS_COLLIDED_SQL = text(
    "WITH u AS (SELECT u.sha, u.n FROM unnest(CAST(:s AS text[]), CAST(:n AS integer[])) AS u(sha, n)),"
    " gone AS (DELETE FROM km.entity_aliases a USING u"
    f" WHERE a.entity_id = :w AND {_SHA.format('a.alias')} = u.sha AND a.seen_count <= u.n AND NOT {_NEEDED})"
    " UPDATE km.entity_aliases a SET seen_count = GREATEST(a.seen_count - u.n, 1) FROM u"
    f" WHERE a.entity_id = :w AND {_SHA.format('a.alias')} = u.sha AND (a.seen_count > u.n OR {_NEEDED})"
)
_UNFILL_SQL = text(
    "UPDATE km.entity_aliases a SET name_key = NULL WHERE a.entity_id = :w"
    f" AND {_SHA.format('a.alias')} = ANY(CAST(:s AS text[]))"
    " AND NOT EXISTS (SELECT 1 FROM km.entity_mentions m WHERE m.entity_id = :w AND m.name_key = a.name_key"
    " AND m.listed_attach_id IS NULL)"
)
#: The strays: bound to the survivor under a name that came with the loser, and not of the record (one the record lists
#: that is still there now left the line and came back with another row, OI-1252: no stray, it is that row's).
_LEFT_SQL = text(
    "SELECT count(*) FROM km.entity_mentions m WHERE m.entity_id = :w"
    f" AND {_KEY_SHA.format('m')} = ANY(CAST(:k AS text[]))"
    " AND NOT EXISTS (SELECT 1 FROM unnest(CAST(:c AS uuid[]), CAST(:s AS text[])) AS u(chunk_id, sha)"
    f" WHERE u.chunk_id = m.chunk_id AND u.sha = {_SHA.format('m.surface')})"
)


_NAMES_SQL = text(
    f"SELECT {_SHA.format('a.alias')} AS sha, a.seen_count AS n FROM km.entity_aliases a WHERE a.entity_id = :l"
)


def _sha(name: str) -> str:
    return hashlib.sha256(name.encode("utf-8")).hexdigest()


def put_back(
    conn: Connection,
    *,
    line: Sequence[Held],
    loser: uuid.UUID,
    record: Mapping[str, Any],
    keep: Continuity,
) -> Returned:
    """The mentions from the row that stands, those only that stayed in the line (``keep``, OI-1252), then the alias rows of
    the whole line (THE ALIAS RULE reads the mentions as they stand after). ``record``: the whole reversal record, whose
    ``aliases_added`` this replays in place of the plain delete."""
    holder = line[-1].entity_id
    # a merge with no record of this module moved no mention and noted no count (D-2454: its reversal comes here too)
    mine: Mapping[str, Any] = record.get(RECORD_KEY) or {}
    recorded = list(mine.get("mentions") or [])
    moved = [m for m in recorded if ("mention", str(m[0]), str(m[1])) in keep.items]
    gave = sorted(
        (str(r.chunk_id), str(r.sha))
        for r in conn.execute(
            _PUT_BACK_SQL,
            {"w": holder, "l": loser, "c": [m[0] for m in moved], "s": [m[1] for m in moved]},
        )
    )
    added = {_sha(a["alias"]) for a in record.get("aliases_added") or []}
    shared = {s for s, _n in mine.get("seen_counts") or []}
    # what the loser still has of what it brought: a row taken out of IT since has taken its own share along
    brought = {
        r.sha: r.n for r in conn.execute(_NAMES_SQL, {"l": loser}) if r.sha in added | shared
    }
    kept = 0
    for k, row in enumerate(line):
        # in a later merge of the line, a name was new to its survivor or had there already, whatever it was before
        new = added if k == 0 else {_sha(a["alias"]) for a in row.record.get("aliases_added") or []}
        ends = {"w": row.entity_id, "l": loser}
        here = {s: n for s, n in brought.items() if s in new}
        there = {s: n for s, n in brought.items() if s not in new}
        conn.execute(_DROP_ADDED_SQL, {**ends, "s": list(here)})
        kept += conn.execute(
            _LESS_SEEN_SQL, {**ends, "s": list(here), "n": list(here.values())}
        ).rowcount
        conn.execute(_LESS_COLLIDED_SQL, {**ends, "s": list(there), "n": list(there.values())})
    if mine.get("alias_keys_filled"):
        filled = {"w": line[0].entity_id, "s": list(mine["alias_keys_filled"])}
        conn.execute(_UNFILL_SQL, filled)
    left = conn.execute(
        _LEFT_SQL,
        {
            "w": holder,
            "k": list(mine.get("keys") or []),
            "c": [m[0] for m in recorded],
            "s": [m[1] for m in recorded],
        },
    ).scalar_one()
    return Returned(int(left), len(recorded) - len(gave), kept, tuple(gave))


_OTHERS_SQL = text("SELECT identifiers FROM km.entities WHERE merged_into = :w AND entity_id <> :l")
_LOSERS_SQL = text("SELECT identifiers FROM km.entities WHERE entity_id = :l")
#: The values that came to the survivor with a row which has left it since: they were kept for another row that had them.
_LEFT_OVER_SQL = text(
    "SELECT DISTINCT k.kind, v.value FROM km.audit_log a CROSS JOIN LATERAL jsonb_each(a.ref -> 'identifiers_added') k(kind, vals)"
    " CROSS JOIN LATERAL jsonb_array_elements_text(k.vals) v(value) JOIN km.entities e ON e.entity_id = CAST(a.ref ->> 'loser' AS uuid)"
    " WHERE a.action = 'entity.merge' AND a.ref ->> 'winner' = CAST(:w AS text) AND a.ref ->> 'loser' <> CAST(:l AS text)"
    " AND e.merged_into IS DISTINCT FROM :w"
)


def _values(identifiers: Iterable[Mapping[str, Any] | None]) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for ids in identifiers:
        for kind, values in (ids or {}).items():
            out |= {(kind, str(v)) for v in (values if isinstance(values, list) else [values])}
    return out


_IDENTIFIERS_SQL = text("SELECT identifiers FROM km.entities WHERE entity_id = :e")
_SET_IDENTIFIERS_SQL = text(
    "UPDATE km.entities SET identifiers = CAST(:i AS jsonb) WHERE entity_id = :e"
)


def take_identifiers(
    conn: Connection, *, line: Sequence[Held], loser: uuid.UUID, added: Mapping[str, Sequence[Any]]
) -> None:
    """The identifier values that leave with this loser: those its merge added and those it shared with a row undone before
    it, less whatever another row still merged into the survivor carries; up the line the same of each later survivor. So
    merges undone in any order leave every row with its own."""
    own = _values(conn.execute(_LOSERS_SQL, {"l": loser}).scalars())
    leave = _values([added])
    for k, row in enumerate(line):
        ends = {"w": row.entity_id, "l": loser}
        left_over = {(r.kind, r.value) for r in conn.execute(_LEFT_OVER_SQL, ends)}
        if k:
            leave &= _values([row.record.get("identifiers_added")]) | left_over
        else:
            leave |= own & left_over
        leave = leave - _values(conn.execute(_OTHERS_SQL, ends).scalars())
        if not leave:
            return
        have = conn.execute(_IDENTIFIERS_SQL, {"e": row.entity_id}).scalar_one() or {}
        rest = {
            kind: [v for v in values if (kind, str(v)) not in leave]
            for kind, values in have.items()
        }
        conn.execute(
            _SET_IDENTIFIERS_SQL,
            {"e": row.entity_id, "i": json.dumps({k: v for k, v in rest.items() if v})},
        )


_STAMP_SQL = text(
    "UPDATE km.link_decisions d SET reverted_audit_id = :r WHERE d.merge_audit_id IS NOT NULL"
    " AND d.reverted_audit_id IS NULL AND EXISTS (SELECT 1 FROM km.audit_log a WHERE a.id = d.merge_audit_id"
    " AND a.ref ->> 'winner' = CAST(:w AS text) AND a.ref ->> 'loser' = CAST(:l AS text))"
)


def stamp_reversal(conn: Connection, *, winner: uuid.UUID, loser: uuid.UUID, audit_id: int) -> None:
    """The link decision this merge applied, if one did, names the act that took it apart, WHOEVER did: a person's unmerge
    through any door is then known to the plane, which never joins the two again on that decision (CONTRACT-K3 3.8 WHAT A
    HIT WRITES; :mod:`km.graph.link.ledger`). Nothing on a personal store: it has no decision ledger (2.2)."""
    if current_plane() != "corpus":
        return
    conn.execute(_STAMP_SQL, {"r": audit_id, "w": str(winner), "l": str(loser)})
