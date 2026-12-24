"""Entity merge + reversal (Wave 4 Task 11; FR-K2, invariant 3/4).

`merge_entities(conn, *, winner, loser, actor, by, graph, fold=False, intervals=False)` folds the
*loser* entity into the *winner* in ONE transaction (the caller's — the review-accept path or
an explicit admin action); ``fold`` (OI-204) and ``intervals`` (OI-147) are the threaded
IDENTITY flags for cluster re-keying — they travel together, always:

  1. advisory-lock BOTH entities in sorted text order (M31) before the first write;
  2. rewrite `claims.entity_id` loser→winner (RETURNING the moved claim_ids);
  3. rewrite `relations.subj_id/obj_id` loser→winner. For each resulting UNIQUE key keep
     one relation, preferring a quote the page can locate (OI-1296), then the existing
     winner row. Record every other row as it was in `dropped_relations` for unmerge;
  4. union the loser's aliases into the winner (`seen_count` summed on collision) and
     deep-merge the `{kind:[values]}` identifiers;
  5. winner `merged_from ||= loser`, `claim_count += loser count`; loser `status='merged',
     merged_into=winner, claim_count=0`;
  6. re-attach every moved claim under the winner via `attach_to_cluster`, then
     `recompute_cluster` on EVERY source cluster (tombstones remain) AND every destination
     cluster (M6: moved claims are attached, not freshly inserted, so the bump-on-insert
     rule never fires for them — only a full recompute derives the correct member_count +
     primary from the claims table);
  7. requeue `contradict` for the union (doc_id NIL, payload `{"entity_ids": [winner]}`
     sorted + a `"rerun"` nonce = the audit row id, M1); its `_apply` queues the winner's page
     regen (and, one hop out, the neighbours'). While the tension producer is off that requeue
     is refused (R-133-10), so `_regen_when_producer_off` queues the regen of the winner and of
     the other endpoints of the loser's re-pointed or dropped relations instead (OI-1138 F-1 /
     L-3); the loser's page regen (retirement, OI-197) is queued in either state;
  8. audit `entity.merge` with the FULL reversal record and RETURN it.

Reversal-record shape (T11-DA-3 — deviation from the plan's pinned
`{winner, loser, moved_claim_ids, moved_relation_ids, dropped_relations, aliases_added,
identifiers_added}`, recorded here as the governing contract + owed a close-out D-IMPL):
`moved_relation_ids` is a list of `{relation_id, subj_id, obj_id}` dicts, NOT bare ids —
bare ids cannot say WHICH endpoint was the loser, so unmerge could not restore endpoint
provenance (a `(loser, uses, winner)` relation rewritten to `(winner, uses, winner)` loses
the subj endpoint). `dropped_relations` carries the full pre-merge row for verbatim
re-insertion, and `loser_claim_count` is added so unmerge can reverse the count arithmetic
without re-reading a now-zeroed row. Documented byte-inequality deviations: `entity_aliases.seen_count` sums on
pre-existing aliases are not un-summed (with no ``graph`` record); cluster tombstones created by the merge stay (M30
never deletes a row).

`unmerge_entities(conn, *, audit_ref, actor, by, graph)` reverses that record, whatever record it is, by the restore's
rule below (km.graph.link.moves): it is NOT a replay. What stayed in the survivor's line since the merge goes back to
the loser (facts and relation ends by id, mentions; a relation that a merge dropped is made again where each of its ends
belongs, or left and reported where the log does not say: km.graph.link.folds, OI-1267); what left the line stays with the row that has it; added aliases and identifiers leave every row of the line;
entity rows restored, clusters re-attached both sides, contradict requeued for both, both pages regenerated, and while
the tension producer is off the neighbours' pages too (OI-1138 R-2). The record must be that of the merge in force
(the newest 'entity.merge' row of its pair): another is refused. Cluster tombstones created by the merge stay (M30
never deletes a cluster row) and, with no ``graph`` record, `entity_aliases.seen_count` sums on pre-existing aliases
are NOT un-summed — both are documented deviations from byte-equality.

THE NEW GRAPH (K3 lane L3a; DESIGN-KG 1.5.7; CONTRACT-K3 3.8). Neither side may be a holder or a retired row (H-5,
AL-3.1). Where the loser has a mention or a keyed alias row, the merge also moves its mentions and carries the name keys,
and the reversal record says so under one more key, ``graph`` (:mod:`km.graph.link.moves`). Such a record is reversed by
WHAT THE WINNER STILL HOLDS (a fact, a relation end or a mention another act has moved on stays where it is), exactly,
``seen_count`` included; where the winner was itself merged on since, from the row that stands. A dropped relation whose passage is
gone is not written again, whatever the record. "Still" is CONTINUITY (OI-1252, :func:`km.graph.link.moves.continuity`): an
item that left the winner's line since the merge and came back with another row stays with that row, and the reversal
record says which merge it undid and what it gave back. With no such row a merge writes what it always wrote, and since
D-2454 (OI-1252 P-1; the third stated exception to PLAN-K3 r1 3.0 LEVER-OFF EQUIVALENCE) its reversal is read by the
SAME rule and records under ``graph`` the merge it undid and what it gave back, nothing more: the plain replay of before
put a fact or a relation end back from wherever it was (onto a merged row, or into a row that had taken it back), and
left the inner loser's names and identifiers on the row that stands (INV.03, INV.04).
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from km.claims import polarity_norm
from km.claims.cluster_ops import attach_to_cluster
from km.claims.cluster_ops import recompute_cluster as _recompute_cluster
from km.claims.extract import ELIGIBLE_KINDS
from km.claims.relation_quote import ChunkFrame, load_frames
from km.common import tension_levers
from km.graph.contract.levers import GraphLevers
from km.graph.contract.rows import Touched
from km.graph.contract.vocab import MERGE_BY, UNMERGE_BY
from km.graph.errors import MergeRefusedByPerson
from km.graph.link import distinct, moves
from km.orchestrator.core import enqueue
from km.synth.regen_pages import enqueue_regen_pages
from km.synth.regen_pages import enqueue_regen_pages_when_producer_off as _regen_when_producer_off
from km.synth.relation_span import locate_relation_span

# OI-1138: ``_regen_when_producer_off`` is the producer-off page regen (one lever test for every caller), re-exported
# from km.synth.regen_pages under its earlier private name, which km.claims.attribute_merge imports with the other
# private merge helpers.

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection, RowMapping


log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# shared helpers
# ---------------------------------------------------------------------------
def _as_list(value) -> list:
    """Coerce an identifiers value to the pinned {kind:[values]} contract. A scalar is a
    single-element list (never char-split); a list passes through. (T11-DA-4 defense.)"""
    return list(value) if isinstance(value, list) else [value]


_RELATION = (
    "SELECT relation_id, subj_id, predicate, obj_id, doc_id, chunk_id, quote, extraction_conf "
    "FROM km.relations "
)


def _keep_relation(
    rows: list[RowMapping], frame: ChunkFrame | None, loser: uuid.UUID
) -> RowMapping:
    """Within one chunk and final key, prefer a citable row, then a resident.

    For movers use the earliest exact span, then the literal quote in code-point
    order. The original endpoint roles are unique within a collision group: on
    a self-edge prefer keeping the subject, then the object. No minted id or
    database collation decides the result.
    """
    if len(rows) == 1:
        return rows[0]

    def rank(row: RowMapping) -> tuple[bool, bool, int, str, bool, bool]:
        span = None
        quote = row["quote"] or ""
        if frame is not None and frame.kind in ELIGIBLE_KINDS:
            span = locate_relation_span(
                chunk_text=frame.text,
                chunk_char_start=frame.char_start,
                chunk_char_end=frame.char_end,
                quote=quote,
            )
        subj_moves = row["subj_id"] == loser
        obj_moves = row["obj_id"] == loser
        return (
            span is None,
            subj_moves or obj_moves,
            span[0] if span else 0,
            quote,
            subj_moves,
            obj_moves,
        )

    return min(rows, key=rank)


def _lock_entities(conn: Connection, entity_ids: list[uuid.UUID]) -> None:
    """M31 advisory locks: every entity, sorted text order, before the first write."""
    for eid in sorted({str(e) for e in entity_ids}):
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:e))"), {"e": eid})


def _audit(conn: Connection, actor: str, action: str, ref: dict) -> int:
    return conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref) "
            "VALUES (:actor, :action, CAST(:ref AS jsonb)) RETURNING id"
        ),
        {"actor": actor, "action": action, "ref": json.dumps(ref, default=str)},
    ).scalar_one()


def _load_tolerances(conn: Connection) -> dict:
    rows = conn.execute(text("SELECT attribute_id, tolerance FROM km.attributes")).all()
    return {r.attribute_id: (r.tolerance or {}) for r in rows}


#: The tolerances of the given claims' attributes only (PERF-FABLE-r1 B1; owner R-147-276): `_reattach_and_recompute`
#: reads a tolerance ONLY by a moved claim's own attribute_id, so this returns the same values `_load_tolerances` would
#: for every key it reads, in the same transaction, without reading every km.attributes row (about 1 s a merge on the
#: dev store). Precedent: km.graph.subjects.detach._TOLERANCE_SQL.
_CLAIM_TOLERANCES_SQL = text(
    "SELECT a.attribute_id, a.tolerance FROM km.attributes a WHERE a.attribute_id IN "
    "(SELECT c.attribute_id FROM km.claims c WHERE c.claim_id = ANY(:ids))"
)


class LoadedTolerances(dict):
    """A KEYED tolerance read (DESIGN-ATTRIBUTES r1 P1; RC6): the tolerances of the attributes a stage reads, never every
    km.attributes row. Its consumers read ``tolerances.get(attribute_id, {})``, which on a plain dict quietly answers
    "no tolerance" for a key nobody loaded. Here a key the keyed read did not load FAILS LOUDLY (KeyError): a wrong key
    set would otherwise re-key clusters as if the attribute had no tolerance, in silence. A loaded attribute with no
    tolerance carries its stored ``{}``. A plain dict passed by a caller keeps the old ``.get`` behaviour."""

    def get(self, key: Any, default: Any = None) -> Any:  # noqa: ARG002 - the default is deliberately never used
        if key not in self:
            raise KeyError(
                f"tolerance of attribute {key!r} was not loaded by the keyed read "
                f"({len(self)} loaded): the caller's key set is wrong"
            )
        return self[key]


#: The keyed read by attribute id (P1: resolve reads the attributes its document's claims resolved to).
_ATTRIBUTE_TOLERANCES_SQL = text(
    "SELECT attribute_id, tolerance FROM km.attributes WHERE attribute_id = ANY(:ids)"
)


def _load_tolerances_for_claims(conn: Connection, claim_ids: list[str]) -> LoadedTolerances:
    if not claim_ids:
        return LoadedTolerances()
    rows = conn.execute(_CLAIM_TOLERANCES_SQL, {"ids": list(claim_ids)}).all()
    return LoadedTolerances({r.attribute_id: (r.tolerance or {}) for r in rows})


def _load_tolerances_for_attributes(
    conn: Connection, attribute_ids: Iterable[uuid.UUID]
) -> LoadedTolerances:
    """The tolerances of exactly these attributes (one indexed read on the primary key), keyed like
    :func:`_load_tolerances`. Equal to the full read on every key it loads, in the same transaction."""
    ids = sorted(set(attribute_ids), key=str)
    if not ids:
        return LoadedTolerances()
    rows = conn.execute(_ATTRIBUTE_TOLERANCES_SQL, {"ids": ids}).all()
    return LoadedTolerances({r.attribute_id: (r.tolerance or {}) for r in rows})


def _reattach_and_recompute(
    conn: Connection,
    claim_ids: list[str],
    tolerances: dict,
    *,
    fold: bool = False,
    intervals: bool = False,
    canon: bool = False,
) -> None:
    """Re-key every moved claim's corroboration cluster under its (already-rewritten)
    entity, then M30-recompute both the emptied source clusters and the destination
    clusters (M6: a moved claim is *attached*, never freshly inserted, so member_count must
    be derived from the claims table, not bumped).

    ``fold`` (OI-204): [resolution].polarity_fold_enabled. ``intervals`` (OI-147):
    [contradiction].interval_compare_enabled. BOTH are threaded by the caller so the relink
    computes the SAME identity keys resolve ships on either side of either flip. Forgetting
    one strands moved claims on a stale key vintage, silently — that is the OI-204 defect."""
    if not claim_ids:
        return
    source_clusters = {
        r.cluster_id
        for r in conn.execute(
            text(
                "SELECT DISTINCT cluster_id FROM km.claims "
                "WHERE claim_id = ANY(:ids) AND cluster_id IS NOT NULL"
            ),
            {"ids": claim_ids},
        )
    }
    rows = (
        conn.execute(
            text(
                "SELECT claim_id, entity_id, attribute_id, value_type, value_raw, value_norm, "
                "modality, polarity, authority_tier, asserted_at, value_raw_extractor, language "
                "FROM km.claims WHERE claim_id = ANY(:ids)"
            ),
            {"ids": claim_ids},
        )
        .mappings()
        .all()
    )
    dest_clusters: set = set()
    for row in rows:
        # OI-204 / OI-147 site threaded: `fold` mirrors resolve's _polarity_fold_enabled and
        # `intervals` its interval_compare_enabled — the human entity-merge relink re-keys with
        # the SAME identity flags resolve applies, so a post-flip merge cannot strand claims on
        # an unfolded or un-intervalled key vintage (see OI-204 for the history).
        # session 75 (review round 1, B1): the relink folds on the PRE-strip string when R1
        # stripped this row — folding on the stored (stripped) `value_raw` finds no token and
        # strands the row on an unfolded key, the OI-204 defect on this route's own rows.
        claim_row = dict(row)
        claim_row["value_raw"] = polarity_norm.fold_source_for_row(row)
        cid = attach_to_cluster(
            conn,
            claim_row=claim_row,
            tolerance=tolerances.get(row["attribute_id"], {}),
            fold=fold,
            intervals=intervals,
            canon=canon,
        )
        conn.execute(
            text("UPDATE km.claims SET cluster_id = :cl WHERE claim_id = :c"),
            {"cl": cid, "c": row["claim_id"]},
        )
        if cid is not None:
            dest_clusters.add(cid)
    for cluster_id in source_clusters | dest_clusters:
        _recompute_cluster(conn, cluster_id)


def _requeue_contradict(conn: Connection, entity_ids: list[uuid.UUID], nonce: int) -> None:
    """M1: contradict for the union, doc_id NIL, sorted entity_ids + a monotonic `rerun`
    nonce (the audit row id) so the repeat enqueue is never jobs-deduped away."""
    enqueue(
        conn,
        "contradict",
        doc_id=None,
        payload={"entity_ids": sorted(str(e) for e in entity_ids), "rerun": nonce},
    )


#: WHO DECIDED ABOUT THIS PAIR (D-2262; FRAGMENT-P-ANCHOR r1.1 S-5, K-8): the ``by`` of a merge (vocab.MERGE_BY: 'person' |
#: 'machine') and of an unmerge (vocab.UNMERGE_BY: 'person' | 'run' | 'machine'), written into its audit ref. ONE READER
#: TODAY: the link stage, which never decides again about a pair whose unmerge says 'person'
#: (km.graph.link.ledger.PERSON_ACT_SQL). 'person': somebody decided about these two things. 'machine': the machine did, or a
#: deterministic rule. 'run' (an unmerge only: CF-1d closes REVIEW-L3a-by-code m-6): one act over many merges (a campaign's
#: or a repair's reversal), no decision about the pair; a MERGE is never a run's. The actor does not say it: a person's
#: command may reverse a run, and a person's verdict may be carried out under a system actor. REQUIRED, no default: a new
#: door must say which it is.
#: THE CALLER'S [graph] LEVERS (D-2268; FRAGMENT-P-ANCHOR r1.1 S-5, C-35): the ``graph`` of a merge and of an unmerge, its
#: GraphLevers, or ``None`` on a personal store or where there is no graph configuration. REQUIRED, no default: this module
#: reads no configuration, and a default would switch a later fence off in silence. WHAT ACTS ON IT (OI-1278), with
#: [graph].enabled on and the corpus plane only (km.graph.link.distinct.ledger_read): a MACHINE's merge of two rows that carry
#: the two sides of a person's standing record is refused before any write (MergeRefusedByPerson); a PERSON's merge is his
#: later word and lifts the record of the two, or replaces it where a part changes sides (its ids in the reversal record,
#: under "distinct", only where there are any), and the undoing of that merge, whoever does it, puts the record back; a
#: PERSON's unmerge writes his record that the two differ. All in the act's own transaction. Otherwise both functions are
#: what they were.


def _require_by(by: str, allowed: tuple[str, ...]) -> None:
    if by not in allowed:
        raise ValueError(f"by: one of {', '.join(allowed)}")


# ---------------------------------------------------------------------------
# merge — ONE txn (caller's)
# ---------------------------------------------------------------------------
def merge_entities(
    conn: Connection,
    *,
    winner: uuid.UUID,
    loser: uuid.UUID,
    actor: str,
    by: str,
    graph: GraphLevers | None,
    fold: bool = False,
    intervals: bool = False,
    canon: bool = False,
) -> distinct.MergeRef:
    if str(winner) == str(loser):
        raise ValueError("cannot merge an entity into itself")
    _require_by(by, MERGE_BY)
    _lock_entities(conn, [winner, loser])

    # (1a) status guard (T11-DA-1): a merge may only fold two LIVE entities. Merging when
    # either side is already status='merged' (e.g. Task 12 accepting two open entity_merge
    # items that share an entity — (A,B) then (B,C)) would silently attach live rows to a
    # tombstone the rest of the system can no longer see. Lock the rows FOR UPDATE and reject.
    statuses = (
        conn.execute(
            text(
                "SELECT entity_id, status FROM km.entities WHERE entity_id IN (:w, :l) FOR UPDATE"
            ),
            {"w": winner, "l": loser},
        )
        .mappings()
        .all()
    )
    by_id = {str(r["entity_id"]): r["status"] for r in statuses}
    for role, eid in (("winner", winner), ("loser", loser)):
        st = by_id.get(str(eid))
        if st is None:
            raise ValueError(f"{role} entity {eid} does not exist")
        if st not in ("active", "provisional"):
            raise ValueError(f"cannot merge {role} entity {eid}: status={st!r} (must be live)")
    moves.refuse_not_a_side(conn, winner=winner, loser=loser)
    # THE GUARD of every merge (km.graph.link.distinct), under both rows' locks and before any write
    if by == "machine" and (
        kept := distinct.person_keeps_apart(conn, winner, loser, graph=graph, locked=True)
    ):
        raise MergeRefusedByPerson(winner, loser, kept)
    lifts, stay = (
        distinct.lifts_of(conn, winner, loser, graph=graph) if by == "person" else ((), ())
    )

    loser_row = conn.execute(
        text("SELECT claim_count, status FROM km.entities WHERE entity_id = :e"), {"e": loser}
    ).one()
    loser_claim_count = loser_row.claim_count
    loser_status = loser_row.status  # W4-9: restored verbatim on unmerge (a provisional
    # loser must NOT resurrect as 'active' and skip its pending review gate)

    # (2) claims loser -> winner.
    moved_claim_ids = list(
        conn.execute(
            text("UPDATE km.claims SET entity_id = :w WHERE entity_id = :l RETURNING claim_id"),
            {"w": winner, "l": loser},
        ).scalars()
    )
    # the moved claims' attributes only (B1): a move rewrites entity_id, never attribute_id
    tolerances = _load_tolerances_for_claims(conn, moved_claim_ids)

    # (6) re-key clusters for the moved claims (done here so both source + dest recompute).
    _reattach_and_recompute(
        conn, moved_claim_ids, tolerances, fold=fold, intervals=intervals, canon=canon
    )

    # (3) Decide each post-merge key before writing: up to three moving rows can
    # become the same self-edge. Even a displaced resident needs its original ends.
    moved_relation_ids: list[dict] = []
    dropped_relations: list[dict] = []
    rel_rows = (
        conn.execute(
            text(_RELATION + "WHERE subj_id = :l OR obj_id = :l ORDER BY relation_id FOR UPDATE"),
            {"l": loser},
        )
        .mappings()
        .all()
    )
    groups: dict[tuple[uuid.UUID, str, uuid.UUID, uuid.UUID], list[RowMapping]] = {}
    for r in rel_rows:
        new_subj = winner if r["subj_id"] == loser else r["subj_id"]
        new_obj = winner if r["obj_id"] == loser else r["obj_id"]
        groups.setdefault((new_subj, r["predicate"], new_obj, r["chunk_id"]), []).append(r)
    for (subj, predicate, obj, chunk), rows in groups.items():
        resident = (
            conn.execute(
                text(
                    _RELATION
                    + "WHERE subj_id = :s AND predicate = :p AND obj_id = :o AND chunk_id = :c FOR UPDATE"
                ),
                {"s": subj, "p": predicate, "o": obj, "c": chunk},
            )
            .mappings()
            .one_or_none()
        )
        if resident is not None:
            rows.insert(0, resident)

    frames = load_frames(conn, (key[3] for key, rows in groups.items() if len(rows) > 1))
    for (new_subj, _, new_obj, chunk), rows in groups.items():
        keep = _keep_relation(rows, frames.get(str(chunk)), loser)
        for r in rows:
            if r is keep:
                continue
            conn.execute(
                text("DELETE FROM km.relations WHERE relation_id = :rid"),
                {"rid": r["relation_id"]},
            )
            dropped_relations.append(
                {
                    "relation_id": str(r["relation_id"]),
                    "subj_id": str(r["subj_id"]),
                    "predicate": r["predicate"],
                    "obj_id": str(r["obj_id"]),
                    "doc_id": str(r["doc_id"]),
                    "chunk_id": str(r["chunk_id"]),
                    "quote": r["quote"],
                    "extraction_conf": float(r["extraction_conf"]),
                }
            )
        if loser in (keep["subj_id"], keep["obj_id"]):
            conn.execute(
                text("UPDATE km.relations SET subj_id = :s, obj_id = :o WHERE relation_id = :rid"),
                {"s": new_subj, "o": new_obj, "rid": keep["relation_id"]},
            )
            moved_relation_ids.append(
                {
                    "relation_id": str(keep["relation_id"]),
                    "subj_id": str(keep["subj_id"]),
                    "obj_id": str(keep["obj_id"]),
                }
            )

    # (4a) aliases union (seen_count summed on collision; capture only NEW rows for reversal).
    aliases_added: list[dict] = []
    collided: dict[str, int] = {}
    loser_aliases = (
        conn.execute(
            text(
                # B5 (session 101): `alias_translit_pinyin` joins the SELECT because this is a
                # CARRY, not a recompute — the loser's stored romanizations move to the winner
                # verbatim, exactly as the GOST and BGN columns always have. Omitting it here was
                # the subtler half of the defect: the INSERT would have written NULL and a merge
                # would silently DROP the loser's pinyin, so a merged Han entity would fall out of
                # the `pinyin` blocking arm.
                "SELECT alias, language, alias_translit, alias_translit_en, "
                "       alias_translit_pinyin, alias_key_fa, alias_translit_fa, seen_count "
                "FROM km.entity_aliases WHERE entity_id = :l"
            ),
            {"l": loser},
        )
        .mappings()
        .all()
    )
    for a in loser_aliases:
        inserted = conn.execute(
            text(
                "INSERT INTO km.entity_aliases (entity_id, alias, language, alias_translit, "
                "alias_translit_en, alias_translit_pinyin, alias_key_fa, alias_translit_fa, "
                "seen_count) "
                "VALUES (:e, :al, :lang, :tr, :tr_en, :pinyin, :key_fa, :translit_fa, :sc) "
                "ON CONFLICT (entity_id, alias) DO UPDATE "
                "SET seen_count = km.entity_aliases.seen_count + EXCLUDED.seen_count "
                "RETURNING (xmax = 0) AS inserted"
            ),
            {
                "e": winner,
                "al": a["alias"],
                "lang": a["language"],
                "tr": a["alias_translit"],
                "tr_en": a["alias_translit_en"],
                "pinyin": a["alias_translit_pinyin"],
                # Farsi FA-B4 (migration 0070): CARRIED verbatim, like every romanisation.
                "key_fa": a["alias_key_fa"],
                "translit_fa": a["alias_translit_fa"],
                "sc": a["seen_count"],
            },
        ).scalar_one()
        if inserted:
            aliases_added.append(
                {
                    "alias": a["alias"],
                    "language": a["language"],
                    "alias_translit": a["alias_translit"],
                    "alias_translit_en": a["alias_translit_en"],
                    "seen_count": a["seen_count"],
                }
            )
        else:
            collided[a["alias"]] = a["seen_count"]
    # (4c) the loser's mentions and the name keys of its aliases (nothing on a store without them)
    carried = moves.carry(
        conn,
        winner=winner,
        loser=loser,
        aliases=moves.CarriedAliases([a["alias"] for a in aliases_added], collided),
    )

    # (4b) identifiers deep-merge ({kind:[values]}; list-valued keys unioned).
    w_ids = (
        conn.execute(
            text("SELECT identifiers FROM km.entities WHERE entity_id = :e"), {"e": winner}
        ).scalar_one()
        or {}
    )
    l_ids = (
        conn.execute(
            text("SELECT identifiers FROM km.entities WHERE entity_id = :e"), {"e": loser}
        ).scalar_one()
        or {}
    )
    # Identifiers are pinned as ALWAYS {kind:[values]} (harvest shape). Guard against an
    # out-of-contract scalar (T11-DA-4): a bare str would otherwise be char-split by the
    # list comprehensions below into {'tag':['s','c','a',...]} — silent jsonb corruption
    # instead of a merge. `_as_list` coerces both sides to the contract.
    identifiers_added: dict[str, list] = {}
    merged_ids = {k: _as_list(v) for k, v in w_ids.items()}
    for kind, values in l_ids.items():
        existing = merged_ids.setdefault(kind, [])
        new_vals = [v for v in _as_list(values) if v not in existing]
        if new_vals:
            existing.extend(new_vals)
            identifiers_added[kind] = new_vals
    if identifiers_added:
        conn.execute(
            text("UPDATE km.entities SET identifiers = CAST(:ids AS jsonb) WHERE entity_id = :e"),
            {"ids": json.dumps(merged_ids), "e": winner},
        )

    # (5) entity rows: winner absorbs, loser tombstoned.
    conn.execute(
        text(
            "UPDATE km.entities SET merged_from = array_append(merged_from, :l), "
            "claim_count = claim_count + :n WHERE entity_id = :w"
        ),
        {"l": loser, "n": loser_claim_count, "w": winner},
    )
    conn.execute(
        text(
            "UPDATE km.entities SET status = 'merged', merged_into = :w, claim_count = 0 "
            "WHERE entity_id = :l"
        ),
        {"w": winner, "l": loser},
    )

    # the dict is the reversal record and nothing else; what still stands over the two is told beside it (D-2799)
    ref = distinct.MergeRef()
    ref.stay = stay
    ref |= {
        "winner": str(winner),
        "loser": str(loser),
        "by": by,
        "loser_claim_count": loser_claim_count,
        "loser_status": loser_status,
        "moved_claim_ids": moved_claim_ids,
        "moved_relation_ids": moved_relation_ids,
        "dropped_relations": dropped_relations,
        "aliases_added": aliases_added,
        "identifiers_added": identifiers_added,
    }
    if carried is not None:
        ref[moves.RECORD_KEY] = carried
    if lifts:
        ref["distinct"] = distinct.lift_ref(lifts)
    nonce = ref.audit_id = _audit(conn, actor, "entity.merge", ref)
    if lifts:
        ref.successors = distinct.lift(
            conn, lifts, winner=winner, loser=loser, merge_audit_id=nonce, actor=actor
        )
    _requeue_contradict(conn, [winner], nonce)
    # OI-1138 F-1 / L-3 (lane s147-pagefresh2): the WINNER's page and the NEIGHBOURS' pages (the
    # other endpoints of every loser relation this merge re-pointed or dropped: a dropped row leaves
    # a dead [[rel:]] on the neighbour's page, a re-pointed one names the retired loser). With the
    # producer ON they ride _requeue_contradict's downstream regen (contradict._apply over [winner]
    # plus one hop, bounded by entity_set_limit); with it OFF that enqueue is refused, so the regen is
    # queued here (sequence nonce; unbounded, one job per distinct neighbour). The set is built in
    # memory from rel_rows: no statement on either lever path. One path per lever state.
    neighbours = sorted(
        {str(e) for r in rel_rows for e in (r["subj_id"], r["obj_id"])} - {str(winner), str(loser)}
    )
    _regen_when_producer_off(conn, [str(winner), *neighbours])
    if carried is not None and dropped_relations and tension_levers.contradict_runs():
        # AL-3.1: both ends of a dropped relation, whatever the bound of contradict's own regen leaves out
        enqueue_regen_pages(
            conn, moves.dropped_relation_ends(dropped_relations, winner=winner, loser=loser)
        )
    # OI-197: retire the LOSER's page. Nothing else in the system ever learns that a merged-away
    # entity still owns a published, embedded page — the census found 1,926 of them live in the
    # page ANN arm and servable by GET /pages/{id}. This job's prepare raises PageInputMissing
    # (the entity is now status='merged'), and regen_pages.commit retires the page: embedding
    # NULL, current_rev 0, open page_diff items machine-closed (OI-112).
    enqueue_regen_pages(conn, [loser], rerun=nonce)
    return ref


# ---------------------------------------------------------------------------
# unmerge — the reversal record, by the restore's rule (km.graph.link.moves)
# ---------------------------------------------------------------------------
def unmerge_entities(
    conn: Connection,
    *,
    audit_ref: dict,
    actor: str,
    by: str,
    graph: GraphLevers | None,
    fold: bool = False,
    intervals: bool = False,
    canon: bool = False,
    touched: Touched | None = None,
) -> None:
    _require_by(by, UNMERGE_BY)
    winner = uuid.UUID(str(audit_ref["winner"]))
    loser = uuid.UUID(str(audit_ref["loser"]))
    # EVERY REVERSAL BY ONE RULE (OI-1252 P-1, D-2454: the third stated exception to PLAN-K3 r1 3.0 LEVER-OFF EQUIVALENCE, a
    # correctness fix of INV.03): a merge whose loser had no mention and no keyed alias row wrote no record of
    # km.graph.link.moves, and its reversal is read by the same rule, from the row that stands, and records what it gave.
    # ``keyed`` says only whether the link plane may have applied the merge (its decision is stamped).
    keyed = moves.RECORD_KEY in audit_ref
    _lock_entities(conn, [winner, loser])
    # what the loser brought is held by the row that stands: the winner, or the one it was merged into since
    line = moves.line_of(conn, winner)
    while line:
        _lock_entities(conn, [h.entity_id for h in line])
        if (again := moves.line_of(conn, winner)) == line:
            break
        line = again  # merged on, or taken apart, while this act waited for the rows
    stands = line[-1].entity_id if line else winner

    # Precondition guard (T11-DA-2): unmerge reverses ONE prior merge (by the restore's rule, not a replay) —
    # reversing the same audit_ref twice, or after the pair was already unmerged, would silently double-subtract
    # claim_count and re-flip rows. Verify the merge is still in force (loser tombstoned INTO this winner) before
    # touching anything; reject otherwise, so a repeat is idempotent-by-rejection (the record in force is checked
    # too: moves.continuity, F-2).
    lrow = (
        conn.execute(
            text("SELECT status, merged_into FROM km.entities WHERE entity_id = :l FOR UPDATE"),
            {"l": loser},
        )
        .mappings()
        .first()
    )
    if lrow is None:
        raise ValueError(f"loser entity {loser} does not exist")
    if lrow["status"] != "merged" or lrow["merged_into"] != winner:
        raise ValueError(
            f"cannot unmerge {loser}: not currently merged into {winner} "
            f"(status={lrow['status']!r}, merged_into={lrow['merged_into']!r})"
        )
    # a retired row anywhere up the line: the merge is of an earlier build of the store, or a removal left it nothing
    moves.refuse_retired(conn, loser=loser)

    moved_claim_ids = list(audit_ref.get("moved_claim_ids") or [])
    loser_claim_count = int(audit_ref.get("loser_claim_count") or 0)
    # OI-1252: what stayed in the survivor's line since the merge, read from the records before anything moves; only that
    # goes back (an item that left the line and came back with another row is that row's)
    kept = moves.continuity(conn, winner=winner, loser=loser, line=line, record=audit_ref)
    records = by == "person" and distinct.ledger_read(graph)
    # THE STRAYS (FRAGMENT-P-ANCHOR r1.1 S-5), read before the loser leaves merged_from
    last_in = records and stands == winner and moves.last_merged_in(conn, winner) == loser
    recorded = len(moved_claim_ids)
    moved_claim_ids = kept.facts(moved_claim_ids)
    moved_claim_ids, gone = moves.still_held(conn, holder=stands, claim_ids=moved_claim_ids)
    elsewhere = recorded - gone - len(moved_claim_ids)
    loser_claim_count = max(loser_claim_count - gone - elsewhere, 0)
    if moved_claim_ids:
        conn.execute(
            text("UPDATE km.claims SET entity_id = :l WHERE claim_id = ANY(:ids)"),
            {"l": loser, "ids": moved_claim_ids},
        )
        tolerances = _load_tolerances_for_claims(conn, moved_claim_ids)  # B1, as in merge
        _reattach_and_recompute(
            conn, moved_claim_ids, tolerances, fold=fold, intervals=intervals, canon=canon
        )

    # relation ends restored where they stand at the row that stands, the record's ends only, those that stayed in the
    # line; dropped (collided) relations made again where their ends belong, but for one whose passage or document a
    # removal has deleted (km.graph.link.folds, OI-1267).
    relations = moves.restore_relations(
        conn, holder=stands, winner=winner, loser=loser, record=audit_ref, keep=kept
    )
    if relations.left:
        log.warning(
            "entity.unmerge %s: %d relation(s) left as they are, the record does not say where they belong (OI-1267)",
            loser,
            len(relations.left),
        )
    # the mentions, then the alias rows of the whole line (THE ALIAS RULE). With no `graph` record the seen_count sums on
    # the winner's pre-existing aliases are NOT un-summed: the plain merge noted none (documented deviation).
    returned = moves.put_back(conn, line=line, loser=loser, record=audit_ref, keep=kept)
    # identifiers added to the line are removed (kind dropped when emptied).
    moves.take_identifiers(
        conn, line=line, loser=loser, added=audit_ref.get("identifiers_added") or {}
    )

    conn.execute(
        text(
            "UPDATE km.entities SET merged_from = array_remove(merged_from, :l), "
            "claim_count = claim_count - :n WHERE entity_id = :w"
        ),
        {"l": loser, "n": loser_claim_count if stands == winner else 0, "w": winner},
    )
    if stands != winner:
        conn.execute(
            text("UPDATE km.entities SET claim_count = claim_count - :n WHERE entity_id = :e"),
            {"n": loser_claim_count, "e": stands},
        )
    conn.execute(
        text(
            "UPDATE km.entities SET status = CAST(:st AS text), merged_into = NULL,"
            " claim_count = :n WHERE entity_id = :l"
        ),
        # W4-9: pre-merge status from the reversal record ('active' fallback for
        # records written before the field existed).
        {"st": audit_ref.get("loser_status", "active"), "n": loser_claim_count, "l": loser},
    )

    undone: dict = {"winner": str(winner), "loser": str(loser), "by": by}
    undone[moves.RECORD_KEY] = moves.reversal_record(
        returned,
        kept,
        facts=moved_claim_ids,
        relation_ends=relations.ends,
        relations_left=relations.left,
        counts=keyed,
    )
    nonce = _audit(conn, actor, "entity.unmerge", undone)
    if keyed:
        # the link plane applies keyed merges only (NO_KEYED_ALIAS); a personal store has no decision ledger
        moves.stamp_reversal(conn, winner=winner, loser=loser, audit_id=nonce)
    if records:
        distinct.record_person_different(
            conn,
            winner,
            loser,
            actor=actor,
            act="unmerge",
            act_ref=f"audit:{nonce}",
            graph=graph,
            came_keys=moves.keys_that_came(conn, winner, audit_ref) if last_in else (),
        )
    distinct.put_back(
        conn, audit_ref.get("distinct"), merge_id=kept.merge_id, undone_id=nonce, actor=actor, graph=graph
    )  # fmt: skip
    _requeue_contradict(conn, [stands, loser], nonce)
    # OI-197 (reversal half, invariant 3): the merge retired the loser's page (current_rev 0,
    # NULL embedding). Restoring status='active' does not by itself dirty the page, so without
    # this the unmerge would leave a live entity with a silently unpublished page — the OI-29
    # discoverability class. The loser projects again now, so this regen REPUBLISHES it.
    enqueue_regen_pages(conn, [stands, loser], rerun=nonce)
    # OI-1138 R-2 (lane s147-relfresh): the NEIGHBOURS' pages, the merge's L-3 set read back from the reversal record
    # (the other endpoints of every loser relation the merge re-pointed or dropped; restored above). A restored
    # endpoint moves the neighbour's relation token and a re-inserted row is missing from its page until a regen. With
    # the producer ON they ride _requeue_contradict's regen (one hop from [winner, loser]); with it OFF that enqueue is
    # refused, so the regen is queued here. Built in memory from the record: no statement on either lever path.
    restored = [
        *(audit_ref.get("moved_relation_ids") or []),
        *(audit_ref.get("dropped_relations") or []),
    ]
    neighbours = sorted(
        ({str(r[k]) for r in restored for k in ("subj_id", "obj_id")} | relations.touched)
        - {str(winner), str(stands), str(loser)}
    )
    _regen_when_producer_off(conn, neighbours)
    # OI-1349: a name the two share has two holders again: the listed-only mentions it had given the survivor are given
    # back, and one the loser alone has now goes to it
    # (a transaction of several reversals hands ``touched`` and does it once, at its end)
    rows = {*(h.entity_id for h in line), stands, loser}
    if touched is not None:
        touched.rows |= rows
        return
    from km.graph.subjects.listed import reconcile_rows

    reconcile_rows(conn, rows, levers=graph, actor=actor)
