"""THE PROMOTION (DESIGN-KG r1.6 1.2 DEMOTION AND PROMOTION: "the before-image goes in the admission ledger so that a rule
change can promote it back. A holder later found to be a name (a rule change; a human act) is promoted the same way in
reverse and then enters the link stage like any new entity"; REVIEW-L2-continuation m-5; REVIEW-L2-FOLD F-2; controller
D-2397, D-2425, D-2475). Lane L2's.

TWO CALLERS.
  * ADMISSION (km.graph.subjects.admit): a row standing 'holder' whose reading is no longer a holder's BY CODE (R-OK, or
    R-N1's corroborated designation, the residue of F-2's relation arm counted by key) is promoted in the admit job's
    transaction; its ledger row is the reading's own. Another residue reading of a holder stays 'promotion.owed' (an
    unread decision is never applied).
  * A PERSON: ``km graph subjects promote <ids> --actor A [--apply]`` (:func:`promote_entities`): any holder, with the
    graph on or off (after a rollback of [graph].enabled the demoted rows have no name row and no resolver finds them:
    this is their way back). Its ledger row: verdict 'entity', rule :data:`PROMOTE_RULE_ID`.

WHAT A PROMOTION RESTORES (the way un-retirement restores a retirement, km.graph.subjects.retire.unretire_entities): from
the row's latest DEMOTION row (an admission_ledger row of verdict 'holder' that carries a before_image) its alias rows
EXACTLY (retirement's own alias writer, km.graph.subjects.retire._RESTORE_ALIAS_SQL), its identifiers and its vector
(before_vector; NULL where a removal deleted it), and standing 'entity'. A holder with no such row (one resolve or relate
minted a holder, 1.2 H-2 / H-3: it never had a name row or a vector) gets ONE name row (its canonical name, the language of
its latest ledger row, else of its mentions, its name key: the detach's alias writer) and NO vector and no identifier:
nothing is embedded here (no model call); the vector arm of the link stage reads it NULL until a later resolve of one of
its documents writes one (stated, as the detach states it), counted 'promotion.no_image'.

THE PAGE is queued (km.synth.regen_pages.enqueue_regen_pages, as the un-retirement queues it). THE LINK STAGE is the
CALLER's to queue (admission: a `link` job for each document of a promoted row that is not the admit job's own; a person:
the same while [graph].enabled is on; km.graph.subjects.admit_stage).

THE RECORD: the ledger row (its before_image the holder as it stood, so a later demotion is the way back), and one
'entity.promote' audit row: ids and counts only (AL-2.8's rule).

A PERSON'S PROMOTION STANDS (the rule of INV.03 that a machine never overwrites a person's act, read for this act):
admission does not demote a row a person promoted while no later demotion row undid it (:func:`person_promoted`); it
writes its reading with ``applied`` false and counts 'demotion.person_kept'. A person's demotion of a row the person
paths have not built (they own it); a MACHINE promotion is undone by one command (below).

THE UNDO OF A MACHINE PROMOTION (INV.03: every machine act is undone by one command; REVIEW-L2F F-10, controller D-2528):
``km graph subjects unpromote <audit id> --actor A [--apply]`` (:func:`undo_promotion`) takes ADMISSION's
'entity.promote' audit row and sets each row it promoted back to the holder it was, from that promotion's ledger row
(its before_image: standing, identifiers; its before_vector), the alias rows dropped as admission's demotion drops them
(a holder has none, 1.2 H-1), the page line as a demotion's. It REFUSES a row with a LATER ACT (not live or not
'entity' any more, a later person's, retirement's or demotion's ledger row, a merge or unmerge naming it after the
promotion), and one whose image is not a holder's (alias rows in it: never, 1.2 H-1):
that row is left and counted 'undo.changed_since', never overwritten. It also leaves a row that ANOTHER DOCUMENT JOINED
since (the key join of a later document's resolve or relate moves facts and mentions onto a name row and writes no merge
row): a holder belongs to one document (1.2 H-1), and admission itself never demotes such a row before the detach act has
moved it apart; counted 'undo.detach_owed', as admission counts 'demotion.detach_owed'. Its ledger row (verdict 'holder', rule
:data:`UNDO_RULE_ID`, by a person) carries the row as the promotion left it (every alias row, identifiers, vector), so
the undo is undone by a person's promotion (:func:`restore` reads it as the latest demotion row). Admission keeps a
person's undo (:func:`person_unpromoted`): a later admit job writes its reading with ``applied`` false and counts
'promotion.person_held'. One 'entity.promote.undo' audit row: ids and counts only.

Runs in the CALLER's transaction (no commit). The M31 locks: admission's caller holds them; :func:`promote_entities`
takes them itself, sorted, before its first write."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Final

from sqlalchemy import Connection, text

from km.graph.contract.cells import admit_cell_of
from km.graph.contract.ids import LABEL_RE, unique_uuids
from km.graph.contract.name_key import name_key
from km.graph.contract.removal import RuleResult
from km.graph.contract.rows import fits_index
from km.graph.subjects.retire import _ALIAS_COLUMNS, _RESTORE_ALIAS_SQL

__all__ = [
    "AUDIT_ACTION",
    "PROMOTED_LABEL",
    "PROMOTE_RULE_ID",
    "PROMOTE_VERSION",
    "Promoted",
    "UNDO_AUDIT_ACTION",
    "UNDO_RULE_ID",
    "UNPROMOTED_LABEL",
    "person_promoted",
    "person_unpromoted",
    "promote_entities",
    "restore",
    "undo_promotion",
]

AUDIT_ACTION: Final = "entity.promote"
#: admission_ledger.rule_id of a PERSON's promotion (the ledger's vocabularies are closed in code; the verdict is
#: 'entity', one of km.graph.contract.vocab.ADMISSION_VERDICTS)
PROMOTE_RULE_ID: Final = "promote"
#: admission_ledger.version of a person's promotion row
PROMOTE_VERSION: Final = "promote-v1"
PROMOTED_LABEL: Final = "entities.promoted"
_NO_IMAGE_LABEL: Final = "promotion.no_image"
_ALIASES_LABEL: Final = "entity_aliases.restored"
_NOT_HOLDER_LABEL: Final = "entities.not_holder"
#: the undo of a machine promotion (the module text)
UNDO_AUDIT_ACTION: Final = "entity.promote.undo"
#: admission_ledger.rule_id of a person's undo of a machine promotion (verdict 'holder')
UNDO_RULE_ID: Final = "promote-undo"
UNPROMOTED_LABEL: Final = "entities.unpromoted"
_CHANGED_LABEL: Final = "undo.changed_since"
#: the row holds more documents than when it was promoted: the detach moves them apart first (the module text)
_DETACH_OWED_LABEL: Final = "undo.detach_owed"

#: The latest DEMOTION row of a row: its before-image (admission's in-place demotion, km.graph.subjects.admit)
_LATEST_DEMOTION_SQL = text(
    "SELECT ledger_id, before_image FROM km.admission_ledger WHERE entity_id = :e AND verdict = 'holder'"
    " AND before_image IS NOT NULL ORDER BY ledger_id DESC LIMIT 1"
)
#: The row as it stands now (the image a promotion row carries)
_ROW_SQL = text(
    "SELECT e.entity_id, e.canonical_name, e.standing, e.merged_into, e.identifiers,"
    " COALESCE((SELECT jsonb_agg(jsonb_build_object('alias', a.alias, 'language', a.language) ORDER BY a.alias COLLATE \"C\")"
    " FROM km.entity_aliases a WHERE a.entity_id = e.entity_id), '[]'::jsonb) AS aliases"
    " FROM km.entities e WHERE e.entity_id = :e"
)
_RESTORE_ROW_SQL = text(
    "UPDATE km.entities SET standing = 'entity', identifiers = CAST(:i AS jsonb),"
    " description_embedding = (SELECT l.before_vector FROM km.admission_ledger l WHERE l.ledger_id = :lid)"
    " WHERE entity_id = :e AND standing = 'holder'"
)
_NAME_ROW_SQL = text(
    "UPDATE km.entities SET standing = 'entity' WHERE entity_id = :e AND standing = 'holder'"
)
#: The language a name row is written in: the row's latest ledger row's, else its mentions' first (code-point order)
_LANGUAGE_SQL = text(
    "SELECT COALESCE((SELECT l.language FROM km.admission_ledger l WHERE l.entity_id = :e AND l.language <> 'und'"
    " ORDER BY l.ledger_id DESC LIMIT 1),"
    ' (SELECT m.language FROM km.entity_mentions m WHERE m.entity_id = :e AND m.listed_attach_id IS NULL ORDER BY m.language COLLATE "C" LIMIT 1),'
    " 'und')"
)
_LEDGER_SQL = text(
    "INSERT INTO km.admission_ledger (entity_id, name_key, language, verdict, rule_id, cell, evidence, before_image,"
    " version) VALUES (:e, :k, :l, 'entity', :rule, :cell, CAST(:ev AS jsonb), CAST(:bi AS jsonb), :v)"
    " RETURNING ledger_id"
)
_AUDIT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :x, CAST(:r AS jsonb)) RETURNING id"
)
#: A PERSON's promotion that no later demotion row undid (admission keeps it: the module text)
_PERSON_PROMOTED_SQL = text(
    "SELECT EXISTS (SELECT 1 FROM km.admission_ledger p WHERE p.entity_id = :e AND p.rule_id = :rule"
    " AND NOT EXISTS (SELECT 1 FROM km.admission_ledger d WHERE d.entity_id = :e AND d.ledger_id > p.ledger_id"
    " AND d.verdict = 'holder' AND d.before_image IS NOT NULL))"
)


#: The latest PERSON's act of promotion or of its undo on a row is an undo (admission keeps it: the module text)
_PERSON_UNPROMOTED_SQL = text(
    "SELECT COALESCE((SELECT l.rule_id FROM km.admission_ledger l WHERE l.entity_id = :e"
    " AND l.rule_id IN (:promote, :undo) ORDER BY l.ledger_id DESC LIMIT 1) = :undo, false)"
)


def person_unpromoted(conn: Connection, entity_id: uuid.UUID) -> bool:
    """A person undid a machine promotion of this row and no person promoted it since (the module text). Reads only."""
    return bool(
        conn.execute(
            _PERSON_UNPROMOTED_SQL,
            {"e": entity_id, "promote": PROMOTE_RULE_ID, "undo": UNDO_RULE_ID},
        ).scalar_one()
    )


def person_promoted(conn: Connection, entity_id: uuid.UUID) -> bool:
    """A person promoted this row and no demotion row came after (the module text). Reads only."""
    return bool(
        conn.execute(_PERSON_PROMOTED_SQL, {"e": entity_id, "rule": PROMOTE_RULE_ID}).scalar_one()
    )


@dataclass(frozen=True)
class Promoted:
    """What one promotion restored: the demotion row it read (None: a name row was written instead) and the alias rows
    written."""

    entity_id: uuid.UUID
    image_ledger_id: int | None
    aliases: int


def holder_image(conn: Connection, entity_id: uuid.UUID) -> dict[str, Any] | None:
    """The row as it stands (the before_image of a promotion row: standing, identifiers, its alias rows' names and
    languages, its canonical name's key), or None when it is not a live holder. Reads only."""
    row = conn.execute(_ROW_SQL, {"e": entity_id}).first()
    if row is None or row.merged_into is not None or row.standing != "holder":
        return None
    return {
        "standing": row.standing,
        "identifiers": row.identifiers or {},
        "aliases": row.aliases or [],
        "name_key": name_key(row.canonical_name or "") or "-",
    }


def restore(conn: Connection, entity_id: uuid.UUID) -> Promoted | None:
    """Set a live HOLDER on the entity road again (the module text), in the caller's transaction, under the caller's M31
    lock. None when the row is not a live holder (nothing written). Writes no ledger row and no audit row (the caller's)."""
    row = conn.execute(_ROW_SQL, {"e": entity_id}).first()
    if row is None or row.merged_into is not None or row.standing != "holder":
        return None
    demotion = conn.execute(_LATEST_DEMOTION_SQL, {"e": entity_id}).first()
    if demotion is not None:
        image = demotion.before_image or {}
        conn.execute(
            _RESTORE_ROW_SQL,
            {
                "e": entity_id,
                "i": json.dumps(image.get("identifiers") or {}),
                "lid": demotion.ledger_id,
            },
        )
        n = 0
        for a in image.get("aliases") or []:
            n += conn.execute(
                _RESTORE_ALIAS_SQL,
                {"entity_id": entity_id, **{c: a.get(c) for c in _ALIAS_COLUMNS}},
            ).rowcount
        return Promoted(entity_id, int(demotion.ledger_id), n)
    # the detach's alias writer (the romanisation columns as resolve writes them)
    from km.graph.subjects.detach import _alias

    conn.execute(_NAME_ROW_SQL, {"e": entity_id})
    surface = row.canonical_name or ""
    key = name_key(surface)
    if not surface or not key or not fits_index(surface, key):
        # no key, or over the keyed-text bound: no name row (vocab.EMPTY_NAME_KEY, vocab.SURFACE_TOO_LONG; CONTRACT-K3 3.2)
        return Promoted(entity_id, None, 0)
    language = conn.execute(_LANGUAGE_SQL, {"e": entity_id}).scalar_one()
    _alias(conn, entity_id, surface, language, key)
    return Promoted(entity_id, None, 1)


def record(
    conn: Connection,
    done: Iterable[Promoted],
    *,
    actor: str,
    reason: str,
    by: str,
    ledger_ids: Iterable[int],
) -> int | None:
    """The 'entity.promote' audit row of ``done`` (ids and counts only), and the page queue of the promoted rows.
    Returns the audit row's id, or None when nothing was promoted."""
    rows = list(done)
    if not rows:
        return None
    from km.synth.regen_pages import enqueue_regen_pages  # lane L6's frozen entry (CONTRACT-K3 3.7)

    enqueue_regen_pages(conn, [p.entity_id for p in rows])
    ref = {
        "entity_ids": sorted(str(p.entity_id) for p in rows),
        "ledger_ids": sorted(int(i) for i in ledger_ids),
        "image_ledger_ids": sorted(
            p.image_ledger_id for p in rows if p.image_ledger_id is not None
        ),
        "no_image": sum(1 for p in rows if p.image_ledger_id is None),
        "alias_rows": sum(p.aliases for p in rows),
        "reason": reason,
        "by": by,
    }
    return int(
        conn.execute(
            _AUDIT_SQL, {"a": actor, "x": AUDIT_ACTION, "r": json.dumps(ref, sort_keys=True)}
        ).scalar_one()
    )


def _check(actor: str, reason: str) -> None:
    if not actor or len(actor) > 200 or not actor.isprintable():
        raise ValueError("actor: a non-empty printable name of at most 200 characters")
    if not LABEL_RE.fullmatch(reason):
        raise ValueError("reason: a label (a table name, or table.what)")


@dataclass
class _Plan:
    promoted: list[Promoted] = field(default_factory=list)
    ledger_ids: list[int] = field(default_factory=list)
    skipped: int = 0


def promote_entities(
    conn: Connection,
    entity_ids: Iterable[object],
    *,
    actor: str,
    reason: str,
    queue_link: bool = False,
) -> RuleResult:
    """A PERSON's promotion of the given HOLDER rows (the module text): each live holder is set on the entity road again
    from its latest demotion row (or with one name row), its ledger row written (verdict 'entity', rule
    :data:`PROMOTE_RULE_ID`), its page queued, one audit row; a row that is not a live holder is left and counted.
    ``queue_link``: also queue the link stage for each promoted row's documents (the command asks it while
    [graph].enabled is on: this function reads no lever). Takes the rows' M31 locks, sorted, before its first write."""
    _check(actor, reason)
    ids = sorted(unique_uuids(entity_ids, "entity_ids"), key=str)
    if not ids:
        return RuleResult("entities")
    for e in ids:
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:e))"), {"e": str(e)})
    plan = _Plan()
    for e in ids:
        image = holder_image(conn, e)
        if image is None:
            plan.skipped += 1
            continue
        got = restore(conn, e)
        if (
            got is None
        ):  # (the row changed under the lock: read above, so not reachable without a defect)
            plan.skipped += 1
            continue
        language = conn.execute(_LANGUAGE_SQL, {"e": e}).scalar_one()
        plan.ledger_ids.append(
            int(
                conn.execute(
                    _LEDGER_SQL,
                    {
                        "e": e,
                        "k": image["name_key"],
                        "l": language,
                        "rule": PROMOTE_RULE_ID,
                        "cell": admit_cell_of(language),
                        "ev": json.dumps(
                            {
                                "by": "person",
                                "reason": reason,
                                "image_ledger_id": got.image_ledger_id,
                            },
                            sort_keys=True,
                        ),
                        "bi": json.dumps(image, sort_keys=True),
                        "v": PROMOTE_VERSION,
                    },
                ).scalar_one()
            )
        )
        plan.promoted.append(got)
    record(conn, plan.promoted, actor=actor, reason=reason, by="person", ledger_ids=plan.ledger_ids)
    if queue_link and plan.promoted:
        queue_link_jobs(conn, [p.entity_id for p in plan.promoted])
    return RuleResult(
        "entities",
        counts={
            PROMOTED_LABEL: len(plan.promoted),
            _ALIASES_LABEL: sum(p.aliases for p in plan.promoted),
            _NO_IMAGE_LABEL: sum(1 for p in plan.promoted if p.image_ledger_id is None),
            _NOT_HOLDER_LABEL: plan.skipped,
        },
        ids={PROMOTED_LABEL: tuple(str(p.entity_id) for p in plan.promoted)},
    )


#: The documents a row holds something of (its facts, relations and mentions), for its link job
_DOCS_OF_SQL = text(
    "SELECT entity_id, doc_id FROM km.entity_mentions WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
    " UNION SELECT entity_id, doc_id FROM km.claims WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
    " UNION SELECT subj_id, doc_id FROM km.relations WHERE subj_id = ANY(CAST(:ids AS uuid[]))"
    " UNION SELECT obj_id, doc_id FROM km.relations WHERE obj_id = ANY(CAST(:ids AS uuid[]))"
)


def link_jobs_of(
    conn: Connection, entity_ids: Iterable[uuid.UUID], *, but: uuid.UUID | None = None
) -> dict[uuid.UUID, list[uuid.UUID]]:
    """{document: its promoted rows} for the link stage (a document's rows enter its link job), less ``but`` (the admit
    job's own document, whose link job carries its rows already). Reads only."""
    ids = sorted({str(e) for e in entity_ids})
    out: dict[uuid.UUID, set[uuid.UUID]] = {}
    if not ids:
        return {}
    for r in conn.execute(_DOCS_OF_SQL, {"ids": ids}):
        if r.doc_id is not None and r.doc_id != but:
            out.setdefault(r.doc_id, set()).add(r.entity_id)
    return {d: sorted(v, key=str) for d, v in sorted(out.items(), key=lambda kv: str(kv[0]))}


def queue_link_jobs(conn: Connection, entity_ids: Iterable[uuid.UUID]) -> int:
    """Queue the link stage of each document of the promoted rows (km.graph.contract.chain's payload); a person's
    command calls it while [graph].enabled is on. Returns the jobs queued."""
    from km.graph.contract.chain import chain_payload
    from km.graph.contract.vocab import STAGE_LINK
    from km.orchestrator.core import enqueue

    n = 0
    for doc, rows in link_jobs_of(conn, entity_ids).items():
        payload = chain_payload(rows)
        if payload is not None and enqueue(conn, STAGE_LINK, doc_id=doc, payload=payload):
            n += 1
    return n


# ------------------------------------------------------------------------------------------------- the undo (F-10)

_PROMOTION_AUDIT_SQL = text("SELECT id, action, ref FROM km.audit_log WHERE id = :a")
#: The promotion's own ledger rows (admission's: verdict 'entity', the holder's image as it stood)
_PROMOTION_ROWS_SQL = text(
    "SELECT l.ledger_id, l.entity_id, l.before_image, COALESCE((l.evidence ->> 'documents')::int, 1) AS documents"
    " FROM km.admission_ledger l"
    " WHERE l.ledger_id = ANY(CAST(:ids AS bigint[])) AND l.verdict = 'entity' AND l.before_image IS NOT NULL"
    " ORDER BY l.ledger_id"
)
#: A LATER ACT on a row since its promotion (the module text): a later ledger row of a person, of a retirement or its
#: undo, or of a demotion; a merge or an unmerge naming it after the promotion's audit row (audit_log_entity_merge_idx)
_LATER_ACT_SQL = text(
    "SELECT EXISTS (SELECT 1 FROM km.admission_ledger d WHERE d.entity_id = :e AND d.ledger_id > :lid"
    " AND (d.verdict IN ('holder', 'retired', 'unretired') OR d.rule_id IN (:promote, :undo)"
    " OR d.evidence ->> 'by' = 'person'))"
    " OR EXISTS (SELECT 1 FROM km.audit_log a WHERE a.action IN ('entity.merge', 'entity.unmerge') AND a.id > :aid"
    " AND (a.ref ->> 'winner' = CAST(:e AS text) OR a.ref ->> 'loser' = CAST(:e AS text)))"
)
_LIVE_ENTITY_SQL = text(
    "SELECT EXISTS (SELECT 1 FROM km.entities WHERE entity_id = :e AND merged_into IS NULL AND standing = 'entity')"
)
_UNDO_ROW_SQL = text(
    "UPDATE km.entities SET standing = 'holder', identifiers = CAST(:i AS jsonb),"
    " description_embedding = (SELECT l.before_vector FROM km.admission_ledger l WHERE l.ledger_id = :lid)"
    " WHERE entity_id = :e AND standing = 'entity'"
)
_UNDO_LEDGER_SQL = text(
    "INSERT INTO km.admission_ledger (entity_id, name_key, language, verdict, rule_id, cell, evidence, before_image,"
    " before_vector, version) VALUES (:e, :k, :l, 'holder', :rule, :cell, CAST(:ev AS jsonb), CAST(:bi AS jsonb),"
    " CAST(:bv AS vector), :v) RETURNING ledger_id"
)


def undo_promotion(
    conn: Connection,
    audit_id: int,
    *,
    actor: str,
    reason: str,
    withdraw_pages: bool = False,
) -> RuleResult:
    """A PERSON's undo of ADMISSION's promotion ``audit_id`` (the module text), in the caller's transaction: each row
    that promotion set on the entity road and that no later act has touched is set back to the holder it was; a row
    with a later act is left and counted. ``withdraw_pages``: [graph.pages].withdraw_on_nonpublish as the caller reads
    it (the demotion's page line). Takes the rows' M31 locks, sorted, before its first write. Raises ValueError for an
    audit row that is not admission's promotion."""
    _check(actor, reason)
    row = conn.execute(_PROMOTION_AUDIT_SQL, {"a": int(audit_id)}).first()
    if row is None or row.action != AUDIT_ACTION:
        raise ValueError(f"no '{AUDIT_ACTION}' audit row {audit_id}")
    ref = row.ref or {}
    if ref.get("by") != "admission":
        raise ValueError(
            f"audit row {audit_id} is a person's promotion: a person's demotion is the person paths' act, not this undo"
        )
    promotions = list(
        conn.execute(_PROMOTION_ROWS_SQL, {"ids": [int(i) for i in ref.get("ledger_ids") or []]})
    )
    ids = sorted({str(p.entity_id) for p in promotions})
    for e in ids:
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:e))"), {"e": e})
    from km.graph.contract.levers import GraphLevers
    from km.graph.subjects.admit import _DOCS_SQL, _IMAGE_SQL, Admitted, _page_line
    from km.graph.subjects.listed import keys_of, reconcile_rows

    names = keys_of(conn, ids)  # read before their alias rows go
    out = Admitted()
    undone: list[str] = []
    ledger_ids: list[int] = []
    changed = 0
    detach_owed = 0
    for p in promotions:
        e = p.entity_id
        image = p.before_image or {}
        if (
            not conn.execute(_LIVE_ENTITY_SQL, {"e": e}).scalar_one()
            or image.get("standing") != "holder"
            or image.get("aliases")
            or conn.execute(
                _LATER_ACT_SQL,
                {
                    "e": e,
                    "lid": p.ledger_id,
                    "aid": row.id,
                    "promote": PROMOTE_RULE_ID,
                    "undo": UNDO_RULE_ID,
                },
            ).scalar_one()
        ):
            changed += 1
            continue
        if conn.execute(_DOCS_SQL, {"e": e}).scalar_one() > max(1, p.documents):
            detach_owed += 1
            continue
        now = conn.execute(_IMAGE_SQL, {"e": e}).one()
        language = conn.execute(_LANGUAGE_SQL, {"e": e}).scalar_one()
        ledger_ids.append(
            int(
                conn.execute(
                    _UNDO_LEDGER_SQL,
                    {
                        "e": e,
                        "k": image.get("name_key") or "-",
                        "l": language,
                        "rule": UNDO_RULE_ID,
                        "cell": admit_cell_of(language),
                        "ev": json.dumps(
                            {
                                "by": "person",
                                "reason": reason,
                                "undoes_audit_id": int(row.id),
                                "undoes_ledger_id": int(p.ledger_id),
                            },
                            sort_keys=True,
                        ),
                        "bi": json.dumps(
                            {
                                "standing": now.standing,
                                "identifiers": now.identifiers or {},
                                "aliases": now.aliases or [],
                            },
                            sort_keys=True,
                        ),
                        "bv": now.vector,
                        "v": PROMOTE_VERSION,
                    },
                ).scalar_one()
            )
        )
        conn.execute(
            _UNDO_ROW_SQL,
            {"e": e, "i": json.dumps(image.get("identifiers") or {}), "lid": p.ledger_id},
        )
        conn.execute(text("DELETE FROM km.entity_aliases WHERE entity_id = :e"), {"e": e})
        _page_line(
            conn,
            GraphLevers(pages_withdraw_on_nonpublish=withdraw_pages),
            e,
            out,
        )
        undone.append(str(e))
    if undone:
        # C-7 (DESIGN-CONTRADICT-RETURN r1.2): a subject's standing (and its cell) changed: it is compared again (queues
        # nothing while the conflict plane's acts are off)
        from km.graph.conflicts import recheck

        recheck.subjects(conn, [uuid.UUID(e) for e in undone], nonce=f"undo-promotion-{row.id}")
    conn.execute(
        _AUDIT_SQL,
        {
            "a": actor,
            "x": UNDO_AUDIT_ACTION,
            "r": json.dumps(
                {
                    "undoes": int(row.id),
                    "entity_ids": sorted(undone),
                    "ledger_ids": sorted(ledger_ids),
                    "changed_since": changed,
                    "detach_owed": detach_owed,
                    "reason": reason,
                    "by": "person",
                },
                sort_keys=True,
            ),
        },
    )
    # OI-1349: a holder is one document's: another's listed-only mentions it was given are taken back
    reconcile_rows(conn, undone, keys=names, actor=actor)
    return RuleResult(
        "entities",
        counts={
            UNPROMOTED_LABEL: len(undone),
            _CHANGED_LABEL: changed,
            _DETACH_OWED_LABEL: detach_owed,
            **out.counts,
        },
        ids={UNPROMOTED_LABEL: tuple(sorted(undone))},
    )
