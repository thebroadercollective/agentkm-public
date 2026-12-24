"""Span-scoped re-extraction (Wave 4 Task 10; addendum #4, #5, M30, Design §4.5).

`reextract(engine, cfg, chunk_id)` replaces one chunk's claim-layer output in ONE
transaction (plan Rev 2 B4):

  1. advisory-lock the chunk's claim entities (sorted text order, M31);
  2. DELETE the chunk's claims RETURNING the authoritative deleted set (claim_id,
     entity_id, cluster_id, superseded_by) — deriving `deleted_ids`/`touched_clusters`
     AND the dropped OUTBOUND supersessions (OI-85) from the DELETE itself, not a stale
     pre-lock read, so a claim inserted concurrently between the read and the lock is
     still handled (T10-DA-4);
  3. capture inbound `superseded_by` pointers (surviving rows pointing AT the just-deleted
     claims) and NULL them IN THE SAME TXN (the `claims.superseded_by` FK is DEFERRABLE
     INITIALLY DEFERRED, so the deferred check fires only at THIS txn's COMMIT — the
     delete-then-NULL window is exactly the room B4 buys); recompute every touched cluster
     (M30); flag `needs_reeval` on tensions whose poles intersect the deleted claims;
  4. delete the chunk's relations (#5) and its `chunk_extractions` row;
  5. enqueue `extract` for the chunk's doc with `{"only_chunks":[chunk], "relink": {...},
     "rerun": n}` — the `"rerun"` nonce (M1) makes the re-run enqueue non-duplicate; the
     re-extraction chain restores previously-confirmed pointers via `apply_relinks` on the
     next `resolve` pass (RESTORE-only — the NULLing already happened here).

Fan-in (two human-confirmed pointers whose target is the SAME victim) cannot be
represented in the pinned `{victim: source}` restore map, so the sources dropped from that
map get their supersession review item filed EAGERLY here (T10-DA-2) — the surviving map
entry follows the normal `apply_relinks` restore path.

`reextract_doc(engine, cfg, doc_id)` (OI-448) runs the same per-chunk body for EVERY chunk of
a document in one transaction and enqueues ONE `extract` job for them all, so a document
re-extract is one resolve -> relate -> contradict chain rather than one per chunk.

`apply_relinks(conn, relink)` is the RESTORE half, called by Task 7's resolve commit.

RE-INGEST IN PLACE (ACT-I; PLAN-W11DEL r1 DEL-4; W11-DEL r1 A1 - A3, 2.2; DESIGN-KG 1.9, 1.11; CONTRACT-K3 3.7). Every
teardown of this module is the claim-layer half of a re-ingest in place: the document stays and only the rows it re-makes
go. Each one also runs the removal core's shared steps, in its own transaction (:func:`_after_teardown`):

* BOTH ENDS of every relation it deletes are queued for page regeneration with the entities that lost a fact (A38.3,
  OI-1217; the frozen row ``km.synth.regen_pages:enqueue_regen_pages``), so the far end's page drops its dead [[rel:]];
* THE TENSION RULE of the conflict plane (AL-5.1): on the corpus plane lane L5's
  ``km.graph.conflicts.removal:conflicts_rule`` under a re-ingest-in-place scope (a tension row is never deleted; it is
  flagged as today, and a row the plane had settled is held or undone, never retracted: the pole may return); a
  pointer a MACHINE act wrote is undone by the machine, so it files no orphan item and is never relinked
  (``machine_pointers``); the personal plane flags as today;
* REVIEW ITEMS (A3.10): an open item naming a deleted relation (relation ids never return) or, in the re-chunk
  teardown, a deleted fact (its chunk id is re-minted, so its id never returns) is machine-closed, never 'decided';
  an orphan-pointer item filed for a person stays open;
* THE JUDGED-ENTITY LIST (AL-2.6): the doc-scope teardowns (:func:`_teardown_doc`, its early return included) unite
  the subjects of the deleted facts and both ends of the deleted relations into
  ``documents.meta[JUDGED_ENTITIES_META_KEY]`` for lane L2's after-relate hook; the chunk-scope ones record nothing;
* MENTIONS (REVIEW-L2-continuation m-8; CONTRACT-K3 3.2): a teardown that deletes a PASSAGE's facts deletes that
  passage's km.entity_mentions rows (the chunk-scope body and the doc-scope one; not :func:`teardown_claims`, whose
  passages keep their payload), so that resolve and relate write them again from the payload they stage and no old
  payload's mark or surface survives beside the new one; with [graph].enabled off there is none to delete;
* THE M31 LOCKS of a doc-scope teardown cover every id its judged-entity list names, relation ends included, before
  its first write (REVIEW-L2-continuation m-11), so that lane L2's retirement, which reads the held rows under those
  locks, sees a teardown that commits beside it;
* CLUSTERS (A3.2): every touched cluster is recomputed through the ONE entry; an emptied cluster stays a TOMBSTONE in
  a re-ingest in place (km.claims.cluster_ops: a structured tension keys on its poles' cluster ids, and the facts that
  return re-attach to the same cluster key), so no primary names a missing fact and no [[c:]] marker loses its row;
* AUDIT (W11-DEL r1 2.2): ``rerun.teardown`` carries the deleted fact and relation IDS, and is written on the
  no-claims branch too whenever that branch deleted something.

* PAGES AT COMMIT (A3.7; REVIEW-DEL4 M-1): behind [graph.pages].withdraw_on_nonpublish every page whose current
  revision cites a deleted fact or relation is taken off in the teardown's transaction (lane L6's frozen names).

No teardown is handed a lever (their signatures are frozen, CONTRACT-K3 3.7). Two switches are read from this process's
km.toml: the conflict plane's, inside lane L5's rule, as that rule reads it everywhere, and
[graph.pages].withdraw_on_nonpublish, by :func:`_withdraw_citing_pages` (lane L6's withdraw_pages reads none: "its
automatic callers ask ... first", CONTRACT-K3 3.7). The judged-entity list is recorded whatever the levers (3.7, its
item 3). :func:`rerun_teardown` is the
teardown a rerun from ``embed``, ``extract`` or ``resolve`` runs FIRST (those chains never reach the chunk stage, whose
commit tears down); a rerun from ``resolve`` threads the extraction run id the replay needs, recovered by
``eval/tools/remediate_hard_id.py``'s own function (imported by path, never moved: RV m-10), and refuses a document
without staged extractions or without a recoverable run id (DESIGN-KG 1.11; scripts/s75/reresolve_docs.py's refusal).
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import logging
import sys
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Final

from sqlalchemy import text

from km.claims.cluster_ops import recompute_cluster as _recompute_cluster
from km.graph.contract.removal import JUDGED_ENTITIES_META_KEY, RemovalAct
from km.orchestrator.core import enqueue

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence
    from typing import Any, Protocol

    from sqlalchemy.engine import Connection, Engine

    from km.common.config import Config

    class _DeletedRow(Protocol):
        """The one thing the helpers below need of a deleted-claims row: string-keyed lookup.

        The ``DELETE ... RETURNING`` sets arrive as SQLAlchemy ``RowMapping`` (whose key type
        is the wider ``str | Column | ...``, so it is NOT a ``Mapping[str, Any]``), while the
        unit tests hand in plain dicts. This protocol is what both actually satisfy.
        """

        def __getitem__(self, key: str, /) -> Any: ...

    _DeletedRows = Sequence[_DeletedRow]

#: A deleted relation with BOTH its ends: ``(relation_id, subj_id, obj_id)`` (the contract's RelationEnds).
_Relation = tuple[uuid.UUID, uuid.UUID, uuid.UUID]

log = logging.getLogger(__name__)

#: Who machine-closes a review item a teardown made moot: a ``system:`` actor, so that no reader takes the close for a
#: person's decision (km.graph.conflicts.removal.machine_pointers reads ``decided_by NOT LIKE 'system:%'`` as a person).
#: The removal routine's own closer (km.removal.rules_shared.CLOSER), with the act named in the decision.
REVIEW_CLOSER: Final = "system:removal"
#: The act every teardown of this module belongs to.
ACT_I: Final = RemovalAct.REINGEST_IN_PLACE.value
#: The bases of the review items filed for a PERSON about a lost supersession pointer (this module's orphan items and
#: the removal core's): they name the deleted fact on purpose and are never machine-closed by a teardown.
_ORPHAN_BASES: Final = ("reextract_orphan", "removal_orphan")
#: The top-level keys of a review item's reference that list CONTEXT, not the thing a person decides
#: (km.claims.designator_split's and km.claims.translit_bind's entity_merge items: the moved facts and relations).
_CONTEXT_KEYS: Final = ("claim_ids", "relation_ids")

#: A rerun from one of these stages never passes through the chunk stage (whose commit tears the claim layer down,
#: km.ingest.chunk), and resolve / relate only INSERT (ON CONFLICT DO NOTHING): without a teardown first, a fact the
#: new run no longer extracts would survive (W11-DEL r1 2.2, last bullet). :func:`rerun_teardown` is that teardown.
TEARDOWN_FIRST_STAGES: Final = ("embed", "extract", "resolve")

#: CONTRACT-K3 3.7 (I-g; RV m-10): the run-id recovery is eval/tools/remediate_hard_id.py's own function, imported by
#: path, never moved and never rewritten (lane L9b imports it from the same place).
RUN_ID_RECOVERY: Final = "eval.tools.remediate_hard_id:recover_run_id"


# ---------------------------------------------------------------------------
# pure helpers (unit-tested)
# ---------------------------------------------------------------------------
def _relink_map(rows: list[tuple[str, str]]) -> dict[str, str]:
    """Invert captured inbound pointers into the pinned `{victim: pointer_source}` map.

    Each row is `(pointer_source_claim_id, victim_claim_id)` — the source row whose
    `superseded_by` points AT the (to-be-deleted) victim. The pinned `apply_relinks`
    contract keys the map on the *victim* (the reappearance probe target). NOTE: if two
    sources are superseded by the SAME victim, only one survives this map — the pinned
    dict shape cannot represent a fan-in; `reextract` files the dropped source(s)' review
    items eagerly so the human relationship is not silently lost (T10-DA-2).
    """
    return {victim: source for source, victim in rows}


def _extract_payload(chunk_id: str, relink: dict[str, str], nonce: int) -> dict:
    """The re-extraction `extract`-job payload (M1 `rerun` nonce mandatory)."""
    return _extract_payload_chunks([chunk_id], relink, nonce)


def _extract_payload_chunks(chunk_ids: list[str], relink: dict[str, str], nonce: int) -> dict:
    """The ONE `extract`-job payload of a document-scope re-extract (OI-448).

    Same three keys as the single-chunk payload; ``only_chunks`` lists every torn-down chunk
    (the caller passes them in ``seq`` order). ONE nonce for the whole document matters beyond
    dedupe: ``run_job`` merges the claimed payload's ``rerun`` into EVERY next-job payload, so
    N per-chunk nonces were N distinct resolve -> relate -> contradict chains that the
    md5(payload) dedupe (migration 0007) could never collapse — and each chain's ``contradict``
    is document-wide (relate enqueues it over every entity the document touches)."""
    return {"only_chunks": list(chunk_ids), "relink": relink, "rerun": nonce}


def _lost_outbound(outbound: list, deleted_ids: list) -> list[tuple[str, str]]:
    """OI-85: from `(deleted_claim_id, its_superseded_by)` rows, keep only those whose
    successor SURVIVES this delete (target not in the deleted set).

    A claim X about to be deleted that itself carries ``X.superseded_by = Y`` loses that
    human-confirmed supersession when X's row is deleted — the inbound capture
    (`WHERE superseded_by = ANY(:deleted)`) only ever sees surviving rows pointing AT the
    victims, never a victim's OWN outbound pointer. Only a SURVIVING successor matters: an
    intra-chunk / same-doc successor is deleted alongside its pointer, so the supersession
    vanishes on both ends (nothing to preserve). Ids are ``str()``-normalized purely
    defensively — ``km.claims.claim_id`` and ``superseded_by`` are TEXT columns (migrations/0001)
    so psycopg3 already yields ``str`` on both sides, but the coercion keeps the membership test
    type-agnostic regardless of what the driver hands back.
    """
    dels = {str(x) for x in deleted_ids}
    return [(str(cid), str(sb)) for cid, sb in outbound if sb is not None and str(sb) not in dels]


def _entities_losing_claims(deleted: _DeletedRows) -> list[str]:
    """Distinct entity_ids (sorted text) that had claims deleted by this txn.

    These pages must be re-projected even when the re-extraction restores NO claim for the
    entity: the downstream resolve/contradict regen triggers are keyed on the NEW batch's
    entities, so an entity that only LOSES claims would otherwise never be regenerated and its
    published page would keep citing the deleted claim/cluster ids (invariant #1/#2). Drawn from
    the authoritative ``DELETE ... RETURNING`` set, not the stale pre-lock snapshot.
    """
    return sorted({str(r["entity_id"]) for r in deleted})


def _audit(conn: Connection, actor: str, action: str, ref: dict) -> int:
    return conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref) "
            "VALUES (:actor, :action, CAST(:ref AS jsonb)) RETURNING id"
        ),
        {"actor": actor, "action": action, "ref": json.dumps(ref, default=str)},
    ).scalar_one()


def _lock_entities(conn: Connection, entity_ids: list[uuid.UUID]) -> None:
    """M31 advisory locks: every entity, sorted text order, before the first write."""
    for eid in sorted(entity_ids, key=lambda e: str(e)):
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:e))"), {"e": str(eid)})


def _orphan_supersession(
    conn: Connection,
    actor: str,
    victim: str,
    source: str,
    entity_id: object | None,
    attribute_id: object | None,
) -> None:
    """Record that a human-confirmed supersession pointer could not be auto-restored.

    Audits `reextract.orphaned_pointer` and files a `supersession` review item
    (`basis='reextract_orphan'`, `loser_claim_id=victim`). `winner_claim_id` is NULL: the
    victim (the original superseding winner) is gone, so a human — not this mechanical
    path — decides the replacement (T10-DA-5). Used by both the fan-in eager path in
    `reextract` and the not-reappeared branch of `apply_relinks`.
    """
    _audit(conn, actor, "reextract.orphaned_pointer", {"victim": victim, "source": source})
    ref = {
        "basis": "reextract_orphan",
        "winner_claim_id": None,
        "loser_claim_id": victim,
        "tension_id": None,
        "entity_id": str(entity_id) if entity_id else None,
        "attribute_id": str(attribute_id) if attribute_id else None,
        "new_doc_id": None,
        "old_doc_id": None,
    }
    conn.execute(
        text(
            "INSERT INTO km.review_items (kind, ref) VALUES ('supersession', CAST(:ref AS jsonb))"
        ),
        {"ref": json.dumps(ref, default=str)},
    )


def _record_lost_outbound(
    conn: Connection,
    actor: str,
    lost: list[tuple[str, str]],
    *,
    chunk_id: object | None = None,
    doc_id: object | None = None,
) -> None:
    """OI-85: record every OUTBOUND human supersession dropped by this delete.

    Each ``(deleted_claim_id, surviving_successor)`` pair is a human adjudication
    ("Y supersedes X") that the delete of X silently erased — the inbound capture never
    sees it, so without this the Task-9 re-extract/re-ingest would drop it with no trace
    (invariant 3). We RECORD only: an ``reextract.orphan_supersession_outbound`` audit row
    (a distinct, queryable/alertable action per OI-29 discoverability) carrying the full
    pair list. We DO NOT auto-write ``superseded_by`` onto the re-extracted successor — that
    is OI-86 auto-inheritance, a deferred correctness trap invariant 3 forbids; a human must
    re-adjudicate the supersession against the re-minted claim. Stays inside the caller's
    teardown transaction (no second commit). No-op when nothing was lost."""
    if not lost:
        return
    ref: dict = {"pairs": [{"deleted_claim_id": x, "superseded_by": y} for x, y in lost]}
    if chunk_id is not None:
        ref["chunk_id"] = str(chunk_id)
    if doc_id is not None:
        ref["doc_id"] = str(doc_id)
    _audit(conn, actor, "reextract.orphan_supersession_outbound", ref)


# ---------------------------------------------------------------------------
# ACT-I: the removal core's shared steps (module docstring)
# ---------------------------------------------------------------------------
def _delete_relations(conn: Connection, where: str, params: dict) -> list[_Relation]:
    """DELETE the relations ``where`` selects, RETURNING each with BOTH its ends, sorted by relation id."""
    rows = conn.execute(
        text(f"DELETE FROM km.relations WHERE {where} RETURNING relation_id, subj_id, obj_id"),
        params,
    ).all()
    return sorted(((r[0], r[1], r[2]) for r in rows), key=lambda t: str(t[0]))


#: The relations a doc-scope teardown deletes (by its document's passages), and the read of their ends that its M31 locks
#: take before the first write (REVIEW-L2-continuation m-11).
_RELATIONS_OF_DOC_WHERE: Final = "chunk_id IN (SELECT chunk_id FROM km.chunks WHERE doc_id = :d)"
_RELATION_ENDS_OF_DOC_SQL: Final = text(
    f"SELECT subj_id, obj_id FROM km.relations WHERE {_RELATIONS_OF_DOC_WHERE}"
)


#: :func:`_lock_listed`'s rounds (km.graph.subjects.retire's settle rule: 8)
_SETTLE_TRIES: Final = 8


def _lock_listed(conn: Connection, doc_id: uuid.UUID) -> tuple[set[uuid.UUID], set[str]]:
    """THE M31 LOCKS OF A DOC-SCOPE TEARDOWN (REVIEW-L2-continuation m-11), before its first write: every id its
    judged-entity list will name, the subjects of the document's facts and BOTH ends of the relations it deletes (read
    with the delete's own WHERE), on the branch with no fact too; read, lock, and read again under the locks until a
    read names no new id (the house settle rule: km.graph.subjects.retire._settled_set,
    km.graph.subjects.admit_stage._survivors; the locks taken stay taken, which only widens what is held). Lane L2's
    retirement reads the held rows AFTER taking the same locks (km.graph.subjects.retire.retire_unheld), so a teardown
    that commits beside it is seen. Returns (the fact subjects as last read, the locked ids as text). An end the DELETE
    returns that no read named (a relation of this document written after the last read: only a writer of the same
    document running beside its own teardown) is locked after the DELETE by the caller, its last resort outside M31's
    order (PostgreSQL's deadlock detection then aborts one side, whose job runs again)."""
    locked: set[str] = set()
    subjects: set[uuid.UUID] = set()
    for _ in range(_SETTLE_TRIES):
        subjects = set(
            conn.execute(
                text("SELECT entity_id FROM km.claims WHERE doc_id = :d"), {"d": doc_id}
            ).scalars()
        )
        ends = {
            e
            for row in conn.execute(_RELATION_ENDS_OF_DOC_SQL, {"d": doc_id}).all()
            for e in (row[0], row[1])
            if e is not None
        }
        fresh = sorted({str(e) for e in subjects | ends} - locked)
        if not fresh:
            break
        _lock_entities(conn, [uuid.UUID(e) for e in fresh])
        locked.update(fresh)
    return subjects, locked


def _relation_ends(rels: Iterable[_Relation]) -> set[str]:
    """Both ends of every given relation, as text (A38.3: the far end's page cites the relation too)."""
    return {str(e) for _r, s, o in rels for e in (s, o)}


#: THE MENTION ROWS OF A TORN-DOWN PASSAGE (REVIEW-L2-continuation m-8; CONTRACT-K3 3.2, the line lane L1 takes: "the
#: teardown that deletes a passage's facts deletes that passage's mention rows"). km.entity_mentions is written by
#: resolve and relate from the STAGED payload (lane L2's km.graph.subjects.mentions.write_mentions only upserts: marks
#: unioned), so a passage whose facts are re-made keeps the old payload's marks and surfaces beside the new ones unless
#: they go with its facts (DESIGN-KG 1.3: "the same payload gives the same mention keys on any copy of the store"). Every
#: teardown here that deletes a PASSAGE's facts (the chunk-scope body, :func:`_teardown_chunk`, and the doc-scope one,
#: :func:`_teardown_doc`) deletes its mention rows; :func:`teardown_claims` deletes some facts of a passage whose payload
#: stays, so its mentions stay. The table is written only with [graph].enabled on: with the lever off there is no row
#: and nothing is written or recorded (the counts and audit refs name the deleted rows only when there were some).
_DELETE_CHUNK_MENTIONS_SQL: Final = text("DELETE FROM km.entity_mentions WHERE chunk_id = :c")
_DELETE_DOC_MENTIONS_SQL: Final = text("DELETE FROM km.entity_mentions WHERE doc_id = :d")


def _machine_pointers(conn: Connection, pairs: Iterable[tuple[object, object]]) -> frozenset:
    """Of ``(surviving fact, its superseded_by)`` pairs, those a MACHINE act wrote and that stand as its act (lane L5,
    km.graph.conflicts.removal.machine_pointers; empty on a personal store): undone by the machine, so a teardown files
    no orphan item for one and never relinks one."""
    from km.graph.conflicts.removal import machine_pointers

    return machine_pointers(conn, [(str(s), str(v)) for s, v in pairs])


def _tension_rule(
    conn: Connection, doc_id: uuid.UUID, deleted_ids: Iterable[object], *, actor: str
) -> dict[str, int]:
    """AL-5.1 for a re-ingest in place, over the tensions one of whose poles is a deleted fact. A tension row is NEVER
    deleted (INV.03). CORPUS: lane L5's rule (``conflicts_rule``) under a re-ingest-in-place scope: the row is flagged
    ``needs_reeval`` as today, and a row the plane had settled is HELD (its cell lit) or its machine act UNDONE (dark),
    never retracted, since the pole may return; a person's row is only flagged. PERSONAL: today's flag (a personal
    store's tensions are the personal delete's to remove, R-141b-17, and a re-ingest deletes none)."""
    ids = sorted({str(c) for c in deleted_ids})
    if not ids:
        return {}
    from km.common.db import current_plane

    if current_plane() != "corpus":
        n = conn.execute(
            text("UPDATE km.tensions SET needs_reeval = true WHERE pole_claims && :d"), {"d": ids}
        ).rowcount
        return {"tensions.flagged": max(n, 0)}
    tids = list(
        conn.execute(
            text(
                "SELECT tension_id FROM km.tensions WHERE pole_claims && CAST(:d AS text[])"
                " ORDER BY tension_id"
            ),
            {"d": ids},
        ).scalars()
    )
    if not tids:
        return {}
    from km.graph.conflicts.removal import conflicts_rule
    from km.removal.contract import Act, Policy, make_scope

    scope = make_scope(
        act=Act.REINGEST_IN_PLACE,
        policy=Policy.SHARED,
        store=None,
        doc_ids=[doc_id],
        tension_ids=tids,
        actor=_named(actor),
    )
    return dict(conflicts_rule(conn, scope).counts)


def _named(actor: str) -> str:
    """The actor as a contract scope or lane L6's withdrawal takes it: one they would refuse (empty, over 200 characters,
    not printable) is named by this module's own name instead of failing the teardown."""
    ok = bool(actor) and len(actor) <= 200 and actor.isprintable()
    return actor if ok else "system:reextract"


def _withdraw_citing_pages(
    conn: Connection, deleted: Sequence[str], relations: Sequence[_Relation], *, actor: str
) -> list[str]:
    """A3.7 / AL-6.2 for a re-ingest in place (W11-DEL r1 A38.1: the INV.01 line holds on all three acts; the OI-1148
    card reads it AT COMMIT on both ACT-I paths). Behind [graph.pages].withdraw_on_nonpublish (RC-1, R-147-77): every
    page whose CURRENT revision cites a deleted fact or relation is taken OFF in this transaction (history kept) and
    its rebuild queued, through lane L6's frozen names, imported inside the lever's branch (CONTRACT-K3 3.7). The lever
    is read from this process's km.toml, as the conflict plane's is (the teardowns' signatures are frozen). Lever off:
    nothing here, today's behaviour (the page waits for the regeneration queued below). Returns the withdrawn ids."""
    if not deleted and not relations:
        return []
    from km.graph.conflicts.plane import levers_of

    if not levers_of(None).pages_withdraw_on_nonpublish:
        return []
    # lane L6's frozen names, imported where they are called (a PENDING name until L6 lands; with the lever on and the
    # module absent the teardown refuses visibly, never a silent skip)
    l6 = importlib.import_module("km.synth.removal")
    pages = l6.find_citing_pages(conn, claim_ids=deleted, relations=relations)
    if not pages:
        return []
    got = l6.withdraw_pages(conn, pages, actor=_named(actor), reason="pages.reingest")
    return sorted({str(p) for ids in got.ids.values() for p in ids})


def _close_review_items(conn: Connection, gone: Iterable[object]) -> list[str]:
    """A3.10 for a re-ingest in place: every OPEN review item whose reference names one of ``gone`` (ids that never
    return) by value, anywhere in it, is machine-closed: status 'auto_resolved', ``decided_by`` :data:`REVIEW_CLOSER`, the
    reason 'source_removed' and the act (never 'decided': INV.03). An orphan-pointer item filed for a person
    (:data:`_ORPHAN_BASES`) stays open: it names the deleted fact on purpose. The CONTEXT lists of an entity item
    (:data:`_CONTEXT_KEYS`: the facts and relations a designator split or a transliteration unbind moved, at most 50 of
    each) are not what a person is asked to act on (A3.10): one of them re-extracted leaves the item open; a reference
    that is not an object (the column has no CHECK; ``jsonb - text[]`` refuses a scalar) is matched whole, as before.
    Returns the closed item ids."""
    ids = sorted({str(x) for x in gone})
    if not ids:
        return []
    return [
        str(i)
        for i in conn.execute(
            text(
                "UPDATE km.review_items ri SET status = 'auto_resolved', decided_by = :by, decided_at = now(),"
                " decision = jsonb_build_object('action', 'auto_resolved', 'reason', 'source_removed',"
                " 'act', CAST(:act AS text))"
                " WHERE ri.status = 'open' AND NOT (COALESCE(ri.ref ->> 'basis', '') = ANY(:bases))"
                " AND EXISTS (SELECT 1 FROM jsonb_path_query(CASE WHEN jsonb_typeof(ri.ref) = 'object'"
                " THEN ri.ref - CAST(:context AS text[]) ELSE ri.ref END, 'strict $.**') v"
                " WHERE jsonb_typeof(v) = 'string' AND (v #>> '{}') = ANY(:ids))"
                " RETURNING ri.item_id"
            ),
            {
                "by": REVIEW_CLOSER,
                "act": ACT_I,
                "bases": list(_ORPHAN_BASES),
                "context": list(_CONTEXT_KEYS),
                "ids": ids,
            },
        ).scalars()
    ]


def _record_judged(conn: Connection, doc_id: uuid.UUID, entity_ids: Iterable[object]) -> int:
    """AL-2.6 (CONTRACT-K3 3.7 THE JUDGED-ENTITY LIST): UNITE ``entity_ids`` with the list already on the document,
    in ONE statement (the union is computed from the row the UPDATE locks, so a concurrent teardown's ids are never
    lost), sorted and unique, ids as text only. Nothing is written when there is nothing to record (a first-time
    ingest's teardown leaves no key). A value under the key that is not an array is replaced (only this writer
    writes it). Returns the number of ids given."""
    ids = sorted({str(uuid.UUID(str(e))) for e in entity_ids})
    if not ids:
        return 0
    conn.execute(
        text(
            "UPDATE km.documents d SET meta = jsonb_set(d.meta, ARRAY[CAST(:k AS text)],"
            " (SELECT jsonb_agg(x ORDER BY x) FROM (SELECT jsonb_array_elements_text(CASE WHEN"
            " jsonb_typeof(d.meta -> CAST(:k AS text)) = 'array' THEN d.meta -> CAST(:k AS text) ELSE '[]'::jsonb END) AS x"
            " UNION SELECT unnest(CAST(:ids AS text[]))) u), true)"
            " WHERE d.doc_id = :d"
        ),
        {"k": JUDGED_ENTITIES_META_KEY, "ids": ids, "d": doc_id},
    )
    return len(ids)


def _after_teardown(
    conn: Connection,
    doc_id: uuid.UUID,
    *,
    actor: str,
    deleted_ids: Iterable[object],
    relations: Sequence[_Relation],
    losing: Iterable[str],
    facts_never_return: bool,
    judged: Iterable[object] | None,
) -> dict:
    """The shared steps every teardown runs after its deletes (module docstring), in the caller's transaction and in
    this order: the tension rule; the review items naming what never returns (the deleted relations always, the deleted
    facts only when ``facts_never_return``); the judged-entity list (``judged`` given only by the doc-scope teardown);
    behind [graph.pages].withdraw_on_nonpublish, the pages citing a deleted fact or relation taken off at commit
    (:func:`_withdraw_citing_pages`); the page regeneration of ``losing`` and of BOTH ends of every deleted relation.
    Returns its counts and the regen target set."""
    deleted = sorted({str(c) for c in deleted_ids})
    tensions = _tension_rule(conn, doc_id, deleted, actor=actor)
    gone = [str(r) for r, _s, _o in relations] + (deleted if facts_never_return else [])
    closed = _close_review_items(conn, gone)
    n_judged = _record_judged(conn, doc_id, judged) if judged is not None else 0
    withdrawn = _withdraw_citing_pages(conn, deleted, relations, actor=actor)
    from km.synth.regen_pages import enqueue_regen_pages

    targets = sorted(set(losing) | _relation_ends(relations))
    return {
        "tensions": tensions,
        "review_items_closed": closed,
        "judged": n_judged,
        "pages_withdrawn": withdrawn,
        "regen_targets": targets,
        "regen_jobs": enqueue_regen_pages(conn, targets),
    }


# ---------------------------------------------------------------------------
# reextract — ONE txn
# ---------------------------------------------------------------------------
def _decrement_claim_counts(conn: Connection, deleted: _DeletedRows) -> None:
    """W4-2 (wave gate): claim deletion must decrement `entities.claim_count` in the
    same txn (the only other writers are resolve's increment and merge arithmetic);
    the column feeds impact() on every tension. Clamped at 0 (defensive). Entities
    are already advisory-locked by the caller."""
    counts: dict = {}
    for r in deleted:
        counts[r["entity_id"]] = counts.get(r["entity_id"], 0) + 1
    for eid, n in counts.items():
        conn.execute(
            text(
                "UPDATE km.entities SET claim_count = GREATEST(claim_count - :n, 0)"
                " WHERE entity_id = :e"
            ),
            {"n": n, "e": eid},
        )


def _teardown_chunk(
    conn: Connection,
    chunk_id: uuid.UUID,
    doc_id: uuid.UUID,
    *,
    actor: str,
    via: str | None = None,
) -> tuple[dict[str, str], int, _DeletedRows, list[_Relation]]:
    """Steps (2)-(4) of a re-extract for ONE chunk, inside the caller's transaction.

    The caller has already taken the M31 entity locks (step 1) and enqueues the `extract`
    job + the page regen afterwards (steps 5-6), so a single-chunk and a whole-document
    re-extract share this body byte for byte (OI-448). Returns ``(relink, nonce, deleted,
    relations)``: the pinned ``{victim: source}`` restore map, the ``reextract.start`` audit id,
    the authoritative ``DELETE ... RETURNING`` set and the deleted relations with both ends (the
    caller runs :func:`_after_teardown` over them, the tension rule included). Its two audit rows
    are byte for byte what they were (lane L4's lever-off golden pins them); a pointer a MACHINE
    act wrote is neither relinked nor filed for a person (:func:`_machine_pointers`).
    """
    # (2) delete claims RETURNING the authoritative deleted set (T10-DA-4: derive
    # deleted_ids/touched_clusters/outbound from the DELETE, not the stale pre-lock snapshot).
    # `superseded_by` is captured in the SAME RETURNING (OI-85 outbound): a victim's own
    # pointer dies with its row and the inbound capture below never sees it. Deriving it
    # from the DELETE is atomic-by-construction — no separate pre-lock SELECT to go stale
    # against a concurrent insert (the race T10-DA-4 closed for deleted_ids).
    deleted = (
        conn.execute(
            text(
                "DELETE FROM km.claims WHERE chunk_id = :c "
                "RETURNING claim_id, entity_id, cluster_id, superseded_by"
            ),
            {"c": chunk_id},
        )
        .mappings()
        .all()
    )
    deleted_ids = [r["claim_id"] for r in deleted]
    touched_clusters = {r["cluster_id"] for r in deleted if r["cluster_id"] is not None}
    _decrement_claim_counts(conn, deleted)
    # m-8: the passage's mention rows go with its facts (:data:`_DELETE_CHUNK_MENTIONS_SQL`)
    mentions_gone = conn.execute(_DELETE_CHUNK_MENTIONS_SQL, {"c": chunk_id}).rowcount

    # OI-85: record the dropped OUTBOUND supersessions (deleted claim → surviving successor).
    # `_lost_outbound` keeps only pairs whose successor is NOT itself in the deleted set.
    outbound = [(r["claim_id"], r["superseded_by"]) for r in deleted if r["superseded_by"]]
    _record_lost_outbound(
        conn, actor, _lost_outbound(outbound, deleted_ids), chunk_id=chunk_id, doc_id=doc_id
    )

    # (3) capture inbound superseded_by pointers at the just-deleted claims (surviving
    # rows only — intra-chunk sources were deleted alongside their victim). Their FK is
    # dangling now but deferred to COMMIT, so the SELECT still sees them; we NULL them
    # below to satisfy the constraint (B4 window).
    relink: dict[str, str] = {}
    pairs: list[dict] = []
    rows: list[tuple[str, str]] = []
    machine: frozenset = frozenset()
    if deleted_ids:
        inbound = conn.execute(
            text("SELECT claim_id, superseded_by FROM km.claims WHERE superseded_by = ANY(:d)"),
            {"d": deleted_ids},
        ).all()
        rows = [(src, victim) for src, victim in inbound]
        machine = _machine_pointers(conn, rows)
        relink = _relink_map([(s, v) for s, v in rows if (str(s), str(v)) not in machine])
        pairs = [{"source": src, "victim": victim} for src, victim in rows]

    # audit the FULL capture (fan-in fidelity, unlike the restore map).
    # ``via`` (OI-642 review r1 NIT-2): a teardown-only caller names its act on both rows; None = the re-extract refs
    # byte for byte.
    tag = {"via": via} if via is not None else {}
    _audit(conn, actor, "reextract.capture", {"chunk_id": chunk_id, "pairs": pairs, **tag})
    # the chunk's relations go (#5), RETURNING both ends of each (A38.3: the caller queues both pages); the row names
    # them: a later removal of the document finds the old pages by it (km.synth.removal)
    rels = _delete_relations(conn, "chunk_id = :c", {"c": chunk_id})
    # m-8's count, only when some went (none with the graph off: the lever-off audit rows stay byte for byte)
    gone: dict = {"mentions_deleted": mentions_gone} if mentions_gone else {}
    if rels:
        gone["relation_ids"] = [str(r) for r, _s, _o in rels]
    nonce = _audit(
        conn,
        actor,
        "reextract.start",
        {"chunk_id": chunk_id, "doc_id": doc_id, "deleted": deleted_ids, **tag, **gone},
    )

    if deleted_ids:
        conn.execute(
            text("UPDATE km.claims SET superseded_by = NULL WHERE superseded_by = ANY(:d)"),
            {"d": deleted_ids},
        )
        # Fan-in: sources dropped from the pinned {victim: source} restore map get their
        # supersession review item filed here — apply_relinks will never see them
        # (T10-DA-2). The kept entry follows the normal restore path. A machine's pointer is
        # the machine's to undo: no item for a person.
        kept_sources = set(relink.values())
        for src, victim in rows:
            if src in kept_sources or (str(src), str(victim)) in machine:
                continue
            srow = (
                conn.execute(
                    text("SELECT entity_id, attribute_id FROM km.claims WHERE claim_id = :s"),
                    {"s": src},
                )
                .mappings()
                .first()
            )
            _orphan_supersession(
                conn,
                actor,
                victim,
                src,
                srow["entity_id"] if srow else None,
                srow["attribute_id"] if srow else None,
            )
        # M30: every touched cluster recomputed; an emptied one stays a tombstone (module docstring).
        # The tensions of the deleted poles: the caller's _after_teardown (AL-5.1), once for every chunk.
        for cid in touched_clusters:
            _recompute_cluster(conn, cid)

    # (4) its staged extraction.
    conn.execute(text("DELETE FROM km.chunk_extractions WHERE chunk_id = :c"), {"c": chunk_id})
    return relink, nonce, deleted, rels


def _chunk_entity_ids(conn: Connection, chunk_ids: list[uuid.UUID]) -> list[uuid.UUID]:
    """Pre-lock read of the entity set to lock (M31 needs locks BEFORE the first write; the
    authoritative deleted set is taken from each chunk's DELETE ... RETURNING)."""
    return list(
        conn.execute(
            text("SELECT DISTINCT entity_id FROM km.claims WHERE chunk_id = ANY(:c)"),
            {"c": chunk_ids},
        ).scalars()
    )


def reextract(engine: Engine, cfg: Config, chunk_id: uuid.UUID, *, actor: str) -> None:
    """Re-extract ONE chunk in one transaction (steps 1-6 of the module docstring)."""
    with engine.begin() as conn:
        doc_id = conn.execute(
            text("SELECT doc_id FROM km.chunks WHERE chunk_id = :c"), {"c": chunk_id}
        ).scalar_one_or_none()
        if doc_id is None:
            raise ValueError(f"chunk {chunk_id} not found")

        # (1) advisory locks before the first write (M31).
        _lock_entities(conn, _chunk_entity_ids(conn, [chunk_id]))

        relink, nonce, deleted, rels = _teardown_chunk(conn, chunk_id, doc_id, actor=actor)

        # (5) enqueue the re-extraction chain (rerun nonce -> non-duplicate; M1).
        payload = _extract_payload(str(chunk_id), relink, nonce)
        enqueue(conn, "extract", doc_id=doc_id, payload=payload)

        # (6) the shared steps (module docstring): the tension rule, the review items naming a
        # deleted relation, and the pages of every entity that LOST claims here AND of both ends of
        # every deleted relation (invariant #1/#2, A38.3): the downstream resolve/contradict regen
        # triggers only cover the re-extracted batch's entities, so an entity whose claims or
        # relations were removed and NOT restored would keep serving a page that cites deleted
        # ids. Same txn. A chunk-scope teardown records no judged-entity list (CONTRACT-K3 3.7).
        _after_teardown(
            conn,
            doc_id,
            actor=actor,
            deleted_ids=[r["claim_id"] for r in deleted],
            relations=rels,
            losing=_entities_losing_claims(deleted),
            facts_never_return=False,
            judged=None,
        )


def reextract_doc(engine: Engine, cfg: Config, doc_id: uuid.UUID, *, actor: str) -> int:
    """Re-extract EVERY chunk of a document as ONE re-extraction chain (OI-448).

    `km reextract --doc` used to call :func:`reextract` once per chunk. Each call enqueued its
    own `extract` job under its own `rerun` nonce, and ``run_job`` carries the claimed payload's
    ``rerun`` into every next-job payload, so the payloads of the N downstream
    resolve / relate / contradict jobs all differed and the md5(payload) dedupe (migration 0007)
    could never collapse them: N document-wide `contradict` jobs, each re-running contradict
    over the whole document (quadratic; 105 for a 105-chunk document, session 101).

    Here every chunk's teardown runs in ONE transaction — each chunk still gets its own
    ``reextract.capture`` / ``reextract.start`` audit rows and the same per-chunk body as
    :func:`reextract` — followed by ONE `extract` job whose ``only_chunks`` lists every chunk
    (``seq`` order), whose ``relink`` is the union of the per-chunk restore maps (victim claim
    ids are unique, so the union never overwrites) and whose ``rerun`` nonce is the last
    ``reextract.start`` id. One `extract` job is the normal ingest shape (embed hands a document
    ONE extract job), so the chain below it is one resolve, one relate and one contradict.

    The M31 entity locks for the WHOLE document are taken up front in sorted order, never
    per chunk: per-chunk locking inside one transaction would interleave lock orders with a
    concurrent resolve. One transaction also means a failure leaves NO chunk torn down without
    its extract job (the per-chunk loop could stop half-way). Returns the number of chunks
    re-extracted; a document with no chunks enqueues nothing.

    codelabel CL-4: the body is :func:`reextract_chunks` over every chunk of the document, in
    this function's own transaction — the same payload and audit rows it wrote before.
    """
    with engine.begin() as conn:
        chunk_ids = list(
            conn.execute(
                text("SELECT chunk_id FROM km.chunks WHERE doc_id = :d ORDER BY seq"),
                {"d": doc_id},
            ).scalars()
        )
        return reextract_chunks(conn, cfg, doc_id, chunk_ids, actor=actor)


def _member_chunks_in_seq_order(
    conn: Connection, doc_id: uuid.UUID, chunk_ids: Sequence[uuid.UUID | str], *, who: str
) -> list[uuid.UUID]:
    """The given chunk ids in ``seq`` order, refusing (``ValueError``, before any write) an id that is not a chunk of
    ``doc_id`` — a silent subset would leave a claim behind. Empty in, empty out. Shared by :func:`reextract_chunks` and
    :func:`teardown_chunks`; ``who`` prefixes the refusal."""
    wanted = {uuid.UUID(str(c)) for c in chunk_ids}
    if not wanted:
        return []
    ordered = list(
        conn.execute(
            text(
                "SELECT chunk_id FROM km.chunks WHERE doc_id = :d AND chunk_id = ANY(:ids)"
                " ORDER BY seq"
            ),
            {"d": doc_id, "ids": sorted(wanted, key=str)},
        ).scalars()
    )
    missing = wanted - {uuid.UUID(str(c)) for c in ordered}
    if missing:
        raise ValueError(
            f"{who}: {len(missing)} id(s) are not chunks of document {doc_id}: "
            f"{sorted(str(m) for m in missing)[:5]}"
        )
    return ordered


def reextract_chunks(
    conn: Connection,
    cfg: Config | dict | None,
    doc_id: uuid.UUID,
    chunk_ids: Sequence[uuid.UUID | str],
    *,
    actor: str,
    payload_extra: dict | None = None,
) -> int:
    """Re-extract the GIVEN chunks of ONE document as ONE re-extraction chain, inside the
    CALLER's transaction (codelabel CL-4, owner ruling R-126-12 option B; plan
    eval/reports/session-126/plans/codelabel/PLAN.txt r2 3.5 B2).

    The body of :func:`reextract_doc` with the chunk set narrowed to ``chunk_ids``: the M31 entity
    locks for all of them up front (sorted), :func:`_teardown_chunk` per chunk in ``seq`` order
    (whatever order the caller passed), ONE ``extract`` job via :func:`_extract_payload_chunks`
    and page regen for every entity losing claims. It never commits: the audited relabel act
    writes its label UPDATEs and calls this in the SAME transaction, so the relabel and its
    re-extract commit or roll back together.

    Refuses (``ValueError``, before any write) when an id is not a chunk of ``doc_id`` — a
    silent subset would leave a moved label without its re-extract. An empty ``chunk_ids``
    returns 0 and enqueues nothing. ``cfg`` is accepted for the signature the plan pins and the
    sibling entry points share; the body reads no configuration.

    ``payload_extra`` (OI-624 r2 MINOR-C): extra keys merged into the ONE extract job's payload BEFORE its
    enqueue — ``km ingest region-accept`` tags its re-extract with ``{"region_accept": {...}}`` this way (never by
    an UPDATE of ``km.jobs.payload`` after the enqueue, which would rewrite a queued row's md5 dedupe key behind
    ``enqueue``). Default None = the three-key payload byte for byte; a key that would override one of the three
    raises ``ValueError`` before any write.
    """
    if payload_extra and set(payload_extra) & {"only_chunks", "relink", "rerun"}:
        raise ValueError(
            f"reextract_chunks: payload_extra may not override a core key: {sorted(payload_extra)}"
        )
    ordered = _member_chunks_in_seq_order(conn, doc_id, chunk_ids, who="reextract_chunks")
    if not ordered:
        return 0

    # (1) advisory locks for every chunk's entities, sorted, before the first write (M31).
    _lock_entities(conn, _chunk_entity_ids(conn, ordered))

    relink: dict[str, str] = {}
    losing: set[str] = set()
    deleted_ids: list[str] = []
    rels: list[_Relation] = []
    nonce = 0
    for chunk_id in ordered:
        chunk_relink, nonce, deleted, chunk_rels = _teardown_chunk(
            conn, chunk_id, doc_id, actor=actor
        )
        relink.update(chunk_relink)
        losing.update(_entities_losing_claims(deleted))
        deleted_ids.extend(str(r["claim_id"]) for r in deleted)
        rels.extend(chunk_rels)

    # (5) ONE extract job for the given chunks (the last reextract.start id is the nonce).
    payload = _extract_payload_chunks([str(c) for c in ordered], relink, nonce)
    if payload_extra:
        payload = {**payload, **payload_extra}
    enqueue(conn, "extract", doc_id=doc_id, payload=payload)

    # (6) the shared steps (same txn): tensions, review items, and the pages of every entity that
    # lost claims in ANY of them and of both ends of every deleted relation.
    _after_teardown(
        conn,
        doc_id,
        actor=actor,
        deleted_ids=deleted_ids,
        relations=rels,
        losing=losing,
        facts_never_return=False,
        judged=None,
    )
    return len(ordered)


def teardown_chunks(
    conn: Connection,
    doc_id: uuid.UUID,
    chunk_ids: Sequence[uuid.UUID | str],
    *,
    actor: str,
    via: str | None = None,
) -> dict:
    """Tear down the claim layer of the GIVEN chunks of ONE document WITHOUT re-extracting them, inside the CALLER's
    transaction (OI-642, owner ruling R-130-1: ``km ingest region-unaccept`` re-holds an accepted page range, whose
    chunks leave retrieval / extraction, so nothing may be re-minted from them).

    The body of :func:`reextract_chunks` minus its extract job: the M31 entity locks for every chunk up front (sorted),
    :func:`_teardown_chunk` per chunk in ``seq`` order (claims deleted RETURNING the authoritative set, claim_count
    decremented, dropped OUTBOUND supersessions recorded, inbound pointers NULLed, touched clusters recomputed, tensions
    on the deleted poles flagged ``needs_reeval`` — NEVER deleted, contract row 14 — relations and the staged
    ``chunk_extractions`` row deleted, the per-chunk ``reextract.capture`` / ``reextract.start`` audit rows), then page
    regen for every entity losing claims.

    The ONE difference, and why: a re-extract restores captured inbound ``superseded_by`` pointers through
    :func:`apply_relinks` when the victim reappears; here no re-extract follows, so every captured pointer is filed
    EAGERLY as an orphan supersession review item (the :func:`_teardown_doc` rerun-path shape, T10-DA-5, winner NULL) —
    a human-confirmed supersession is never dropped silently (invariant 3). Same member check as
    :func:`reextract_chunks` (refuses before any write); empty ``chunk_ids`` writes nothing. Returns the counts and the
    sorted entity ids that lost claims (the caller requeues their contradiction). ``via`` names the caller's act on
    every per-chunk ``reextract.capture`` / ``reextract.start`` row (review r1 NIT-2: no extract job follows them). ``pointers_orphaned`` counts the
    restore-map entries filed here; fan-in sources are filed by :func:`_teardown_chunk` itself and listed in its
    ``reextract.capture`` audit row.

    THE SHARED STEPS (module docstring; :func:`_after_teardown`): the tension rule, the review items naming a deleted
    relation, and the page regen of the entities losing claims AND of both ends of every deleted relation (OI-1217's
    region_unaccept site: the far end's page drops its dead [[rel:]] in both lever states). ``entities`` stays the
    entities that lost a fact (the caller requeues their contradiction); ``relations_deleted`` and ``regen_targets``
    (the regen set's size) are new keys."""
    ordered = _member_chunks_in_seq_order(conn, doc_id, chunk_ids, who="teardown_chunks")
    out: dict = {
        "chunks": len(ordered),
        "claims_deleted": 0,
        "relations_deleted": 0,
        "pointers_orphaned": 0,
        "entities": [],
        "regen_targets": 0,
        "regen_jobs": 0,
    }
    if not ordered:
        return out
    _lock_entities(conn, _chunk_entity_ids(conn, ordered))
    losing: set[str] = set()
    deleted_ids: list[str] = []
    rels: list[_Relation] = []
    for chunk_id in ordered:
        relink, _nonce, deleted, chunk_rels = _teardown_chunk(
            conn, chunk_id, doc_id, actor=actor, via=via
        )
        out["claims_deleted"] += len(deleted)
        losing.update(_entities_losing_claims(deleted))
        deleted_ids.extend(str(r["claim_id"]) for r in deleted)
        rels.extend(chunk_rels)
        # `_teardown_chunk` already filed the fan-in sources dropped from the restore map; the kept entries would
        # have waited for an apply_relinks that never comes — file them now.
        for victim, source in relink.items():
            srow = (
                conn.execute(
                    text("SELECT entity_id, attribute_id FROM km.claims WHERE claim_id = :s"),
                    {"s": source},
                )
                .mappings()
                .first()
            )
            _orphan_supersession(
                conn,
                actor,
                victim,
                source,
                srow["entity_id"] if srow else None,
                srow["attribute_id"] if srow else None,
            )
            out["pointers_orphaned"] += 1
    out["entities"] = sorted(losing)
    out["relations_deleted"] = len(rels)
    after = _after_teardown(
        conn,
        doc_id,
        actor=actor,
        deleted_ids=deleted_ids,
        relations=rels,
        losing=losing,
        facts_never_return=False,
        judged=None,
    )
    out["regen_targets"] = len(after["regen_targets"])
    out["regen_jobs"] = after["regen_jobs"]
    return out


def teardown_claims(
    conn: Connection,
    doc_id: uuid.UUID,
    claim_ids: Sequence[str],
    *,
    actor: str,
    via: str,
) -> dict:
    """Tear down the GIVEN claims of ONE document WITHOUT re-extracting anything, inside the CALLER's transaction
    (R-131-18: ``km claims revert-judge-rescues --remove`` removes judge-rescued claims, which share their chunk with
    claims that must stay — so the scope is the CLAIM, not the chunk :func:`teardown_chunks` takes).

    The claim-scope body of :func:`_teardown_chunk` + :func:`teardown_chunks`'s orphan filing: the M31 entity locks up
    front (sorted); the claims deleted RETURNING the authoritative set (restricted to ``doc_id`` — an id of another
    document is refused before any write, as :func:`teardown_chunks` refuses a foreign chunk); ``claim_count``
    decremented; dropped OUTBOUND supersessions recorded (OI-85); inbound ``superseded_by`` pointers captured, NULLed and
    EVERY one filed as an orphan supersession review item (no re-extract follows to restore it — invariant 3); touched
    clusters recomputed (M30); tensions whose poles held a deleted claim flagged ``needs_reeval`` — NEVER deleted
    (contract row 14); one ``reextract.capture`` audit row naming ``via``; page regen for every entity losing claims.
    Relations and ``chunk_extractions`` are CHUNK-scoped and stay (other claims of the chunk still stand on them).
    Returns the counts and the sorted entity ids that lost claims (the caller requeues their contradiction).
    The shared steps (module docstring): a MACHINE act's pointer files no orphan item; the tensions follow lane L5's
    re-ingest-in-place rule (the facts may be rescued again under the same ids, so neither is a review item closed)."""
    ids = sorted({str(c) for c in claim_ids})
    out: dict = {"claims_deleted": 0, "pointers_orphaned": 0, "entities": [], "regen_jobs": 0}
    if not ids:
        return out
    owned = {
        str(r[0]): r[1]
        for r in conn.execute(
            text(
                "SELECT claim_id, entity_id FROM km.claims WHERE claim_id = ANY(:ids) AND doc_id = :d"
            ),
            {"ids": ids, "d": doc_id},
        )
    }
    foreign = [c for c in ids if c not in owned]
    if foreign:
        raise ValueError(
            f"teardown_claims: {len(foreign)} id(s) are not claims of document {doc_id}: {foreign[:5]}"
        )
    _lock_entities(conn, list({e for e in owned.values()}))
    deleted = (
        conn.execute(
            text(
                "DELETE FROM km.claims WHERE claim_id = ANY(:ids) AND doc_id = :d "
                "RETURNING claim_id, entity_id, cluster_id, superseded_by"
            ),
            {"ids": ids, "d": doc_id},
        )
        .mappings()
        .all()
    )
    deleted_ids = [r["claim_id"] for r in deleted]
    touched_clusters = {r["cluster_id"] for r in deleted if r["cluster_id"] is not None}
    _decrement_claim_counts(conn, deleted)
    outbound = [(r["claim_id"], r["superseded_by"]) for r in deleted if r["superseded_by"]]
    _record_lost_outbound(conn, actor, _lost_outbound(outbound, deleted_ids), doc_id=doc_id)
    rows: list[tuple[str, str]] = []
    machine: frozenset = frozenset()
    if deleted_ids:
        rows = [
            (src, victim)
            for src, victim in conn.execute(
                text("SELECT claim_id, superseded_by FROM km.claims WHERE superseded_by = ANY(:d)"),
                {"d": deleted_ids},
            ).all()
        ]
        machine = _machine_pointers(conn, rows)
    _audit(
        conn,
        actor,
        "reextract.capture",
        {
            "doc_id": doc_id,
            "claim_ids": deleted_ids,
            "pairs": [{"source": a, "victim": b} for a, b in rows],
            "via": via,
        },
    )
    if deleted_ids:
        conn.execute(
            text("UPDATE km.claims SET superseded_by = NULL WHERE superseded_by = ANY(:d)"),
            {"d": deleted_ids},
        )
        for src, victim in rows:
            if (str(src), str(victim)) in machine:
                continue  # a machine act's pointer: the machine's to undo, no item for a person
            srow = (
                conn.execute(
                    text("SELECT entity_id, attribute_id FROM km.claims WHERE claim_id = :s"),
                    {"s": src},
                )
                .mappings()
                .first()
            )
            _orphan_supersession(
                conn,
                actor,
                victim,
                src,
                srow["entity_id"] if srow else None,
                srow["attribute_id"] if srow else None,
            )
            out["pointers_orphaned"] += 1
        for cid in touched_clusters:
            _recompute_cluster(conn, cid)

    out["claims_deleted"] = len(deleted)
    out["entities"] = _entities_losing_claims(deleted)
    out["regen_jobs"] = _after_teardown(
        conn,
        doc_id,
        actor=actor,
        deleted_ids=deleted_ids,
        relations=[],
        losing=out["entities"],
        facts_never_return=False,
        judged=None,
    )["regen_jobs"]
    return out


def ground_property_links(
    conn: Connection, doc_id: uuid.UUID, chunk_ids: Iterable[object], *, actor: str
) -> dict[str, int]:
    """THE PROPERTY LINKS OF A RE-CHUNKED DOCUMENT (REVIEW-DEL4-code m-5, Q-2; controller D-2363: a precondition before
    any cell's link switch goes on). The chunk stage's commit deletes the document's chunks AFTER
    :func:`teardown_doc_claims` (km.ingest.chunk), and lane L5's property_links_rule decides "gone" by reading km.chunks,
    so it can only run after that DELETE: the chunk stage calls this, ONE call, with the deleted chunk ids, in its own
    transaction (X-13 lifted for that one call, the reviewer's option (1)). On the corpus store it runs
    ``km.graph.conflicts.removal:property_links_rule`` under a re-ingest-in-place scope of those passages: a machine link
    whose every evidence passage is gone is deleted and the tension acts that rest on it are held for a re-check (M-6), a
    link that keeps some evidence is narrowed to it. Reads no lever (the rule itself reads none; the removal core calls
    it behind the removal's own levers, which govern a document LEAVING, not a re-chunk): the only writer of
    km.property_links is the conflict plane under a lit link gate (km.graph.conflicts.detect._link), so with every link
    switch off there is no row and nothing is written. A personal store has none (GLOBAL_EMPTY): nothing to do. Returns
    the rule's counts (a zero count is not kept)."""
    chunks = sorted({str(c) for c in chunk_ids})
    from km.common.db import current_plane

    if not chunks or current_plane() != "corpus":
        return {}
    from km.graph.conflicts.removal import property_links_rule
    from km.removal.contract import Act, Policy, make_scope

    scope = make_scope(
        act=Act.REINGEST_IN_PLACE,
        policy=Policy.SHARED,
        store=None,
        doc_ids=[doc_id],
        chunk_ids=chunks,
        actor=_named(actor),
    )
    return dict(property_links_rule(conn, scope).counts)


def teardown_doc_claims(conn: Connection, doc_id: uuid.UUID, *, actor: str) -> None:
    """Doc-scope claim-layer teardown for the pipeline RERUN path (FR-I13).

    Thin wrapper over :func:`_teardown_doc` with ``drop_extractions=True`` — see
    :func:`teardown_claim_layer` for the variant that keeps the staged extractions.

    Live-E2E-caught (chunk IntegrityError): a re-chunk (`rerun('parse')` /
    `rerun('chunk')`) deletes + reinserts the doc's chunks with NEW chunk_ids, but
    `km.claims.chunk_id` and `km.chunk_extractions.chunk_id` reference the old rows —
    the Wave-3a delete now violates the Wave-4 FKs. Called by the chunk stage's commit
    (same txn) BEFORE `DELETE FROM km.chunks`.

    Semantics mirror `reextract` (M30 cluster recompute, needs_reeval, #5 relations,
    B4 pointer NULLing) with ONE difference: chunk_ids are re-minted on re-chunk, so
    claim_ids can NEVER reappear identical — there is no relink map to carry; every
    captured inbound pointer files its orphan supersession review item eagerly
    (T10-DA-5 shape, winner NULL). Claims regenerate via the normal
    embed→extract→resolve chain that the rerun itself re-drives.
    """
    _teardown_doc(conn, doc_id, actor=actor, drop_extractions=True)


def teardown_claim_layer(
    conn: Connection, doc_id: uuid.UUID, *, actor: str = "system:remediate"
) -> dict:
    """Doc-scope claim-layer teardown that **PRESERVES km.chunk_extractions** — the
    re-resolve (replay) variant of :func:`teardown_doc_claims` (session-16b, hard-id
    over-collapse remediation Task 2).

    WHY a second variant: the rerun path re-chunks, so its chunk_ids are re-minted and the
    staged extractions MUST die with them (FK). The remediation replay does not re-chunk and
    does not re-extract — it re-runs `resolve` over the SAME staged payloads so the fixed
    hard-id arm re-decides every binding at zero extract-LLM cost. `km.chunk_extractions` is
    therefore the replay's ONLY input and must survive.

    Deletes exactly what `resolve` regenerates from `km.chunk_extractions`, per table:

      * `km.claims`             — DELETEd (doc-scoped, RETURNING the authoritative set);
                                  re-inserted by resolve from the staged payload with the
                                  SAME claim_ids (identity excludes entity_id, identity.py).
      * `km.claim_sightings`    — deleted INDIRECTLY, by the
                                  `claim_sightings.exemplar_claim_id … REFERENCES km.claims
                                  ON DELETE CASCADE` FK (migration 0012:39). This is the C1
                                  hazard: the saturation evidence dies with the claims, and a
                                  replay whose job payload carries NO `run_id` skips
                                  `_apply_sightings` (resolve.py:1391-1392, :1527-1528) and
                                  silently promotes single-sighting advisory claims to
                                  canonical. The replay MUST thread the recovered run_id.
      * `km.relations`          — DELETEd (#5, chunk-scoped over the doc's chunks);
                                  regenerated by the `relate` stage resolve chains into.
      * `km.clusters`           — NOT deleted: every touched cluster is RECOMPUTED (M30
                                  tombstone/primary re-selection).
      * `km.tensions`           — NEVER deleted (contract row 14): poles intersecting the
                                  deleted claims are flagged `needs_reeval`; `pole_claims`
                                  has no FK, so ghost tensions survive the window for the
                                  owner and re-detected ones self-heal via the
                                  `(ttype, dedupe_key)` upsert.
      * `km.entities`           — untouched except `claim_count` decrement (W4-2). Identifier
                                  and alias hygiene is the CLI's scrub phase, not this.
      * `km.chunk_extractions`  — **PRESERVED** (the whole point).
      * `km.entity_mentions`    — DELETEd for the document (REVIEW-L2-continuation m-8): resolve and relate write
                                  them again from the staged payload; none exist with [graph].enabled off.

    Inbound `superseded_by` pointers are NULLed with an orphan supersession review item each
    (invariant 3: no pointer is auto-restored here), dropped OUTBOUND supersessions are
    recorded (OI-85), and the pages of every entity that LOST claims are enqueued for regen
    (invariant #1/#2).

    **Re-EXTRACT composition (session 27, design §4 / review F11 — off-label but PINNED):**
    the scope/polarity campaign's re-extract tier composes this teardown with a subsequent
    extract run on UNCHANGED chunks (no re-chunk, no canon mutation). That works because
    ``km.chunk_extractions`` is keyed by ``chunk_id`` with an ``ON CONFLICT (chunk_id) DO
    UPDATE`` upsert (``extract._UPSERT_SQL``): re-extracting overwrites each chunk's staged
    payload IN PLACE, chunk_ids are stable, and ``claim_id`` — which hashes chunk_id + span
    + surfaces (identity.py) — stays CONTINUOUS for every unchanged assertion, so the
    relink/supersession machinery keeps working exactly as on the replay tier (only claims
    whose extraction genuinely changed mint new ids). Pinned by
    ``tests/integration/test_reextract_composition.py``.

    Runs inside the caller's transaction. Returns per-table counts.
    """
    return _teardown_doc(conn, doc_id, actor=actor, drop_extractions=False)


def _run_id_recovery() -> Callable[[Connection, uuid.UUID], dict]:
    """:data:`RUN_ID_RECOVERY`, imported BY PATH (CONTRACT-K3 3.7, RV m-10: the file stays where it is and is never
    rewritten). By its dotted name where ``eval/tools`` is importable as a namespace package (the test runner); else
    from the file beside this source tree, loaded once under the same name (a worker or a command started outside the
    checkout's root). A missing file raises ``ModuleNotFoundError``: the caller has written nothing yet."""
    module, _, name = RUN_ID_RECOVERY.partition(":")
    mod = sys.modules.get(module)
    if mod is None:
        try:
            mod = importlib.import_module(module)
        except ModuleNotFoundError:
            path = (
                Path(__file__).resolve().parents[3].joinpath(*module.split(".")).with_suffix(".py")
            )
            spec = importlib.util.spec_from_file_location(module, path)
            if spec is None or spec.loader is None or not path.is_file():
                raise ModuleNotFoundError(
                    f"the run-id recovery is not on this tree: {path}"
                ) from None
            mod = importlib.util.module_from_spec(spec)
            sys.modules[module] = mod
            try:
                spec.loader.exec_module(mod)
            except BaseException:
                sys.modules.pop(module, None)
                raise
    return getattr(mod, name)


def rerun_teardown(conn: Connection, doc_id: uuid.UUID, stage: str, *, actor: str) -> dict:
    """THE TEARDOWN A RERUN FROM ``stage`` RUNS FIRST (ACT-I; W11-DEL r1 2.2, last bullet; DESIGN-KG 1.11), in the
    caller's transaction, before the rerun's job is queued. Called by ``km.ingest.quarantine.rerun`` for every stage of
    :data:`TEARDOWN_FIRST_STAGES` (a rerun from an earlier stage reaches the chunk stage, whose commit tears down).

    The payload-keeping teardown (:func:`teardown_claim_layer`): the staged extractions stay (``extract`` overwrites
    and prunes them; they are ``resolve``'s only input). FROM ``resolve`` the replay must be handed the extraction run
    id, or it skips the sighting pass and promotes single-sighting advisory facts (the hazard in
    :func:`teardown_claim_layer`'s docstring): the run id is recovered by :data:`RUN_ID_RECOVERY` and a document with no
    staged extraction or no recoverable run id is REFUSED (``ValueError``, BEFORE ANY WRITE), as
    scripts/s75/reresolve_docs.py refuses it.

    Returns ``{"payload": <the keys the rerun's job carries beside its nonce>, "teardown": <the per-table counts>,
    "run_id_source": <where the run id came from, or None>, "run_id_warning": <the recovery's warning, or None>}``.
    A stage outside :data:`TEARDOWN_FIRST_STAGES` is a ``ValueError`` (nothing to tear down here)."""
    if stage not in TEARDOWN_FIRST_STAGES:
        raise ValueError(f"rerun_teardown: stage {stage!r} reaches the chunk stage's own teardown")
    payload: dict = {}
    source = warning = None
    if stage == "resolve":
        staged = int(
            conn.execute(
                text("SELECT count(*) FROM km.chunk_extractions WHERE doc_id = :d"), {"d": doc_id}
            ).scalar_one()
            or 0
        )
        if staged == 0:
            raise ValueError(
                f"rerun from 'resolve' refused for document {doc_id}: no staged extraction (km.chunk_extractions),"
                " the replay's only input; rerun from 'extract'"
            )
        rec = _run_id_recovery()(conn, doc_id)
        if rec.get("run_id") is None:
            raise ValueError(
                f"rerun from 'resolve' refused for document {doc_id}: no recoverable extraction run id (C1: a replay"
                " without it skips the sighting pass and promotes single-sighting advisory facts); rerun from 'extract'"
            )
        payload["run_id"] = str(rec["run_id"])
        if rec.get("n_passes"):
            payload["n_passes"] = int(rec["n_passes"])
        source, warning = rec.get("source"), rec.get("warning")
    torn = teardown_claim_layer(conn, doc_id, actor=actor)
    return {
        "payload": payload,
        "teardown": torn,
        "run_id_source": source,
        "run_id_warning": warning,
    }


def _teardown_doc(
    conn: Connection, doc_id: uuid.UUID, *, actor: str, drop_extractions: bool
) -> dict:
    """Shared body of the two doc-scope teardowns (see their docstrings for semantics).

    ``drop_extractions`` is the ONLY difference: True for the re-chunk rerun path (chunk_ids
    are re-minted, so the staged rows must go, and with them the unfiled merge rows naming one of
    the chunks, A1.2), False for the re-resolve replay path (the staged rows ARE the replay's input).

    ACT-I (module docstring): the shared steps run on BOTH branches (:func:`_after_teardown`):
    the tension rule; the review items naming a deleted relation, and on the re-chunk path a
    deleted fact (its id never returns: the chunk is re-minted); the JUDGED-ENTITY LIST (the
    subjects of the deleted facts and both ends of every deleted relation, CONTRACT-K3 3.7; on the
    early return too, which deletes relations and knew no entity id before); the page regen of the
    entities losing claims and of both relation ends. ONE ``rerun.teardown`` audit row with the
    deleted fact and relation IDS whenever anything was deleted (claims, relations or staged
    extractions), so the no-claims branch is audited too (W11-DEL r1 2.2's two audit gaps); a
    teardown that deleted nothing (a first-time ingest's chunk commit) writes no row and no key.
    """
    counts = {
        "claims": 0,
        "relations": 0,
        "sightings": 0,
        "clusters_recomputed": 0,
        "pointers_nulled": 0,
        "entities_touched": 0,
        "chunk_extractions_deleted": 0,
        "pages_enqueued": 0,
        "review_items_closed": 0,
        "judged_entities": 0,
        "pages_withdrawn": 0,
        "entity_merge_unfiled_deleted": 0,
    }
    # M31 BEFORE THE FIRST WRITE, over EVERY id the judged-entity list will name (REVIEW-L2-continuation m-11): the fact
    # subjects AND both ends of the relations deleted below, on the branch with no fact too (:func:`_lock_listed`).
    entity_ids, locked = _lock_listed(conn, doc_id)
    deleted: _DeletedRows = []
    deleted_ids: list[str] = []
    pairs: list[dict] = []
    machine: frozenset = frozenset()
    if entity_ids:
        counts["entities_touched"] = len(entity_ids)

        # Count the saturation evidence BEFORE the claim DELETE cascades it away (0012:39) — the
        # caller's replay must restore exactly this many rows via _apply_sightings (C1).
        counts["sightings"] = int(
            conn.execute(
                text(
                    "SELECT count(*) FROM km.claim_sightings s JOIN km.claims c "
                    "ON c.claim_id = s.exemplar_claim_id WHERE c.doc_id = :d"
                ),
                {"d": doc_id},
            ).scalar_one()
            or 0
        )

        # Delete the doc's claims RETURNING the authoritative set, with `superseded_by` captured in
        # the SAME RETURNING (OI-85 outbound): a deleted claim's own pointer dies with its row and
        # the inbound capture never sees it; cross-doc successors survive the doc-scope delete, so
        # those human supersessions would be dropped silently. Deriving outbound from the DELETE is
        # atomic-by-construction — no separate pre-lock SELECT to go stale against a concurrent insert.
        deleted = (
            conn.execute(
                text(
                    "DELETE FROM km.claims WHERE doc_id = :d "
                    "RETURNING claim_id, entity_id, cluster_id, superseded_by"
                ),
                {"d": doc_id},
            )
            .mappings()
            .all()
        )
        deleted_ids = [r["claim_id"] for r in deleted]
        touched_clusters = {r["cluster_id"] for r in deleted if r["cluster_id"] is not None}
        counts["claims"] = len(deleted_ids)
        counts["clusters_recomputed"] = len(touched_clusters)
        _decrement_claim_counts(conn, deleted)

        # OI-85: record the dropped OUTBOUND supersessions (deleted claim → surviving cross-doc
        # successor). Record-only (invariant 3): no superseded_by is auto-written on any successor.
        outbound = [(r["claim_id"], r["superseded_by"]) for r in deleted if r["superseded_by"]]
        _record_lost_outbound(conn, actor, _lost_outbound(outbound, deleted_ids), doc_id=doc_id)

        if deleted_ids:
            inbound = conn.execute(
                text("SELECT claim_id, superseded_by FROM km.claims WHERE superseded_by = ANY(:d)"),
                {"d": deleted_ids},
            ).all()
            pairs = [{"source": src, "victim": victim} for src, victim in inbound]
            counts["pointers_nulled"] = len(pairs)
            machine = _machine_pointers(conn, [(s, v) for s, v in inbound])
            if inbound:
                conn.execute(
                    text("UPDATE km.claims SET superseded_by = NULL WHERE superseded_by = ANY(:d)"),
                    {"d": deleted_ids},
                )
                for src, victim in inbound:
                    if (str(src), str(victim)) in machine:
                        continue  # a machine act's pointer: the machine's to undo, no item for a person
                    srow = (
                        conn.execute(
                            text(
                                "SELECT entity_id, attribute_id FROM km.claims WHERE claim_id = :s"
                            ),
                            {"s": src},
                        )
                        .mappings()
                        .first()
                    )
                    _orphan_supersession(
                        conn,
                        actor,
                        victim,
                        src,
                        srow["entity_id"] if srow else None,
                        srow["attribute_id"] if srow else None,
                    )
            # M30: every touched cluster recomputed; an emptied one stays a tombstone (module docstring).
            for cid in touched_clusters:
                _recompute_cluster(conn, cid)

    rels = _delete_relations(conn, _RELATIONS_OF_DOC_WHERE, {"d": doc_id})
    counts["relations"] = len(rels)
    # m-8: the document's mention rows go with its facts (:data:`_DELETE_DOC_MENTIONS_SQL`); counted only when some went
    mentions_gone = conn.execute(_DELETE_DOC_MENTIONS_SQL, {"d": doc_id}).rowcount
    if mentions_gone:
        counts["mentions_deleted"] = mentions_gone
    late = sorted(_relation_ends(rels) - locked)
    if late:  # :func:`_lock_listed`'s last resort (its docstring): an end it never read is listed, so it is locked too
        _lock_entities(conn, [uuid.UUID(e) for e in late])
    if drop_extractions:
        counts["chunk_extractions_deleted"] = conn.execute(
            text(
                "DELETE FROM km.chunk_extractions WHERE chunk_id IN "
                "(SELECT chunk_id FROM km.chunks WHERE doc_id = :d)"
            ),
            {"d": doc_id},
        ).rowcount
        # A1.2 (W11-DEL r1): the re-chunk deletes these chunks next (km.ingest.chunk), so the unfiled merge rows that
        # name one would name a missing passage; resolve and relate file the new chunks' own rows again. A row's
        # doc_id and chunk_id come from one mention (km.claims.filing), so the doc_id index serves the read.
        counts["entity_merge_unfiled_deleted"] = conn.execute(
            text(
                "DELETE FROM km.entity_merge_unfiled WHERE doc_id = :d AND chunk_id IN "
                "(SELECT chunk_id FROM km.chunks WHERE doc_id = :d)"
            ),
            {"d": doc_id},
        ).rowcount

    # The shared steps: the tensions of the deleted poles; the review items naming what never
    # returns; the judged-entity list for lane L2's after-relate hook; the pages of every entity
    # that LOST claims and of both ends of every deleted relation (invariant #1/#2, A38.3): the
    # rerun re-drives embed→extract→resolve→contradict, whose regen triggers cover only re-minted
    # claims' entities, so an entity that does not reappear would keep serving a page citing
    # deleted ids. Same txn.
    losing = _entities_losing_claims(deleted)
    after = _after_teardown(
        conn,
        doc_id,
        actor=actor,
        deleted_ids=deleted_ids,
        relations=rels,
        losing=losing,
        facts_never_return=drop_extractions,
        judged=set(losing) | _relation_ends(rels),
    )
    counts["pages_enqueued"] = after["regen_jobs"]
    counts["review_items_closed"] = len(after["review_items_closed"])
    counts["judged_entities"] = after["judged"]
    counts["pages_withdrawn"] = len(after["pages_withdrawn"])
    if (
        deleted_ids
        or rels
        or counts["chunk_extractions_deleted"]
        or counts["entity_merge_unfiled_deleted"]
        or mentions_gone
    ):
        _audit(
            conn,
            actor,
            "rerun.teardown",
            {
                "doc_id": doc_id,
                "deleted": len(deleted_ids),
                "claim_ids": sorted(str(c) for c in deleted_ids),
                "relation_ids": [str(r) for r, _s, _o in rels],
                "pairs": pairs,
                "machine_pointers": sorted(f"{s}.{v}" for s, v in machine),
                "chunk_extractions_deleted": counts["chunk_extractions_deleted"],
                "entity_merge_unfiled_deleted": counts["entity_merge_unfiled_deleted"],
                "tensions": after["tensions"],
                "review_items_closed": after["review_items_closed"],
                "judged_entities": after["judged"],
                "pages_withdrawn": after["pages_withdrawn"],
                "regen_targets": len(after["regen_targets"]),
                "regen_jobs": after["regen_jobs"],
                "variant": "doc_claims" if drop_extractions else "claim_layer",
                **({"mentions_deleted": mentions_gone} if mentions_gone else {}),
            },
        )
    return counts


# ---------------------------------------------------------------------------
# apply_relinks — RESTORE half (called by Task 7's resolve commit)
# ---------------------------------------------------------------------------
def apply_relinks(conn: Connection, relink: dict[str, str]) -> None:
    """Restore human-confirmed supersession pointers whose target (victim) reappeared
    identically this pass. The NULLing already happened inside the reextract txn (B4);
    this hook only RESTORES.

    For each `{victim: source}`:
      * victim reappeared -> restore `superseded_by = victim` on the source row, but ONLY
        while it is still NULL (invariant 3 + T10-DA-3: the mechanical exception may only
        RESTORE what reextract NULLed; if a human re-set the pointer in the window, that
        newer decision wins and we audit `reextract.relink_skipped` instead of clobbering);
      * victim did NOT reappear -> the NULL stands: audit `reextract.orphaned_pointer` +
        file a supersession review item (`basis='reextract_orphan'`, `loser_claim_id=victim`,
        `winner_claim_id=NULL`). If the source claim itself is gone there is nothing to
        re-point, so we audit only (T10-DA-5).
    """
    for victim, source in relink.items():
        reappeared = conn.execute(
            text("SELECT 1 FROM km.claims WHERE claim_id = :v"), {"v": victim}
        ).first()
        if reappeared is not None:
            done = conn.execute(
                text(
                    "UPDATE km.claims SET superseded_by = :v "
                    "WHERE claim_id = :s AND superseded_by IS NULL"
                ),
                {"v": victim, "s": source},
            ).rowcount
            if done == 0:
                # A human re-set the pointer (or the source vanished) in the window — do
                # NOT overwrite a newer human decision; leave an audit trail (T10-DA-3).
                _audit(
                    conn,
                    "system",
                    "reextract.relink_skipped",
                    {"victim": victim, "source": source},
                )
            continue

        srow = (
            conn.execute(
                text("SELECT entity_id, attribute_id FROM km.claims WHERE claim_id = :s"),
                {"s": source},
            )
            .mappings()
            .first()
        )
        if srow is None:
            # Source claim itself is gone — nothing to re-point; record the orphan only.
            _audit(
                conn,
                "system",
                "reextract.orphaned_pointer",
                {"victim": victim, "source": source},
            )
            continue
        _orphan_supersession(
            conn, "system", victim, source, srow["entity_id"], srow["attribute_id"]
        )
