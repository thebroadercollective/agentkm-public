"""RETIREMENT: the ONLY writers of entities.standing = 'retired' (PLAN-W11DEL r1 AL-2.1 .. AL-2.8; DESIGN-KG r1.6 1.2
RETIREMENT; R-147-79; CONTRACT-K3 3.7, the three frozen rows of this module).

A row that has NO FACT AND NO RELATION left has no standing (E-3 as ruled): it is RETIRED, never deleted on the shared
store (INV.07 keeps a row a foreign key may name). Its reach goes as a demotion's does (1.2 H-2 .. H-4): its alias rows,
its description vector and its identifiers are removed, and its entity page is taken off through lane L6's
``km.synth.removal:withdraw_pages``; the row then obeys H-2 .. H-5 and every reader skips it by the standing predicate
(km.graph.contract.fragments.standing_predicate), WHATEVER [graph].enabled SAYS (AL-2.4). The BEFORE-IMAGE (the prior
standing, the identifiers, every alias row; the vector in ``before_vector``) is an admission_ledger row of verdict
'retired' (AL-2.8: the ledger is where it lives); the audit row carries ids only.

THE CLOSURE (AL-2.2; W-r1 A3.4): only the judged rows that have no fact and no relation are candidates, with the merged
rows that point at a candidate; a candidate that a row outside the set points at (a child, a merged row that stays) is
kept, and so is whatever a kept candidate points at; a merged row goes only with its survivor. An ADMIN's SEED (a row
``km.claims.relate.seed_concepts`` minted: its 'concepts.seed' audit row names it) is never a candidate: it was never
evidenced, so "no evidence left" does not describe it (lane L2's choice, stated in the hand-back). A reference-plane row
a DOCUMENT minted (relate's concept mint and its M22 auto-seed) is judged as any other row (R-147-79). relate's M22
auto-seed writes the SAME action, 'concepts.seed' (km.claims.relate, its mint audit row, actor
:data:`RELATE_SEED_ACTOR`), so an admin's seed is that action's row by any OTHER actor (REVIEW-L2F (6)).

NO LEVER IS READ by :func:`retire_entities` or :func:`unretire_entities`: their automatic callers (the standing rule of a
removal, which the removal core runs only while [removal].retire_unevidenced is on; the relate hook) ask first.
:func:`sweep_unevidenced` reads the lever itself for ``apply=True``. A PERSONAL store never retires: its delete
hard-deletes the rows (AL-2.2; km.removal.rules_personal:rule_entities), so both writers refuse on the personal plane.

The writers run inside the CALLER's transaction: no commit; the M31 advisory locks of every row they write, sorted,
before the first write; ids only in the audit row; idempotent (a retired row is not retired again, a restored row not
restored again).
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Final, cast

from sqlalchemy import Connection, text

from km.graph.contract.cells import admit_cell_of
from km.graph.contract.ids import LABEL_RE, unique_uuids
from km.graph.contract.levers import removal_levers
from km.graph.contract.name_key import name_key
from km.graph.contract.removal import JUDGED_ENTITIES_META_KEY, RETIRE_SET_LABEL, RuleResult
from km.graph.contract.rows import Touched
from km.graph.errors import ContractViolation

__all__ = [
    "LEDGER_VERSION",
    "RETIRE_RULE_ID",
    "UNEVIDENCED_LABEL",
    "CHUNK_SCOPE_LABEL",
    "REMAINING_LABEL",
    "SWEEP_LIMIT_DEFAULT",
    "SWEEP_MAX_ROWS",
    "chunk_scope_in_flight",
    "unevidenced_left",
    "UNRETIRED_LABEL",
    "held_ids",
    "retire_entities",
    "retire_set",
    "retire_unheld",
    "retire_unevidenced_on",
    "sweep_unevidenced",
    "unevidenced_ids",
    "unretire_entities",
]

log = logging.getLogger(__name__)

#: admission_ledger.version of the rows the two writers add (the rule-table version of retirement).
LEDGER_VERSION: Final = "retire-v1"
#: admission_ledger.rule_id of a retirement: DESIGN-KG 1.4 R-E3 (no fact and no relation -> no standing).
RETIRE_RULE_ID: Final = "R-E3"
UNRETIRED_LABEL: Final = "entities.unretired"
UNEVIDENCED_LABEL: Final = "entities.unevidenced"
_ALIASES_LABEL: Final = "entity_aliases.removed"
_RESTORED_ALIASES_LABEL: Final = "entity_aliases.restored"
_PAGES_LABEL: Final = "pages.withdrawn"
_NO_IMAGE_LABEL: Final = "entities.no_before_image"
_SETTLE_TRIES: Final = 8

# --- the closure (AL-2.2) -------------------------------------------------------------------------------------------

#: An ADMIN's seed is never a candidate (the module docstring). An EXISTS probe BY THE ROW'S ID, only when a
#: reference-plane row is looked at, served by migration 0089's partial index audit_log_concepts_seed_entity_idx
#: ((ref ->> 'entity_id') WHERE action = 'concepts.seed'): the action is that literal and text is compared with text, so
#: the planner proves the index's predicate (REVIEW-L2-continuation m-10: the uncorrelated NOT IN read the whole audit log
#: by a sequential scan, once a statement).
#: the actor of relate's OWN 'concepts.seed' rows (the M22 auto-seed of a document; km.claims.relate._ACTOR, pinned by
#: tests/integration/graph/subjects/test_rev_l2f.py): such a row marks a DOCUMENT's mint, never an admin's seed
RELATE_SEED_ACTOR: Final = "relate-stage"
_NOT_A_SEED: Final = (
    " AND (e.entity_class <> 'reference' OR NOT EXISTS (SELECT 1 FROM km.audit_log a"
    " WHERE a.action = 'concepts.seed' AND (a.ref ->> 'entity_id') = e.entity_id::text"
    f" AND a.actor <> '{RELATE_SEED_ACTOR}'))"
)

#: The judged rows with no fact and no relation that are not retired already, nor an admin's seed. ``:x`` = documents whose
#: facts and relations are counted as gone already (the REV.11 read of a stated test set, AL-2.9; empty otherwise).
_UNREFERENCED_SQL = text(
    "SELECT e.entity_id FROM km.entities e WHERE e.entity_id = ANY(CAST(:ids AS uuid[]))"
    " AND e.standing IS DISTINCT FROM 'retired'"
    + _NOT_A_SEED
    + " AND NOT EXISTS (SELECT 1 FROM km.claims k WHERE k.entity_id = e.entity_id"
    " AND k.doc_id <> ALL(CAST(:x AS uuid[])))"
    " AND NOT EXISTS (SELECT 1 FROM km.relations r WHERE r.subj_id = e.entity_id"
    " AND r.doc_id <> ALL(CAST(:x AS uuid[])))"
    " AND NOT EXISTS (SELECT 1 FROM km.relations r WHERE r.obj_id = e.entity_id"
    " AND r.doc_id <> ALL(CAST(:x AS uuid[])))"
)
#: Merged rows that point at a member of ``r`` and are not in ``c`` yet.
_MERGED_INTO_SQL = text(
    "SELECT entity_id FROM km.entities WHERE merged_into = ANY(CAST(:r AS uuid[]))"
    " AND NOT (entity_id = ANY(CAST(:c AS uuid[])))"
)
_OWN_POINTERS_SQL = text(
    "SELECT entity_id, parent_id, merged_into FROM km.entities WHERE entity_id = ANY(CAST(:r AS uuid[]))"
)
#: Rows OUTSIDE the candidates that point into them (a child by parent_id, a merged row by merged_into) and are not
#: retired themselves (a retired row keeps nothing alive).
_POINTERS_INTO_SQL = text(
    "SELECT entity_id, parent_id, merged_into FROM km.entities"
    " WHERE (parent_id = ANY(CAST(:r AS uuid[])) OR merged_into = ANY(CAST(:r AS uuid[])))"
    " AND NOT (entity_id = ANY(CAST(:r AS uuid[]))) AND standing IS DISTINCT FROM 'retired'"
)
#: HELD (W-r1 A3.4, AL-2.6 across documents): the rows on the judged-entity list of a document whose re-ingest is STILL IN
#: FLIGHT (its key is on the documents row and a job of that document is queued or running). That document's own hook
#: judges them after ITS resolve and relate commit ("the re-run re-binds most surfaces to the same rows"), so the
#: AUTOMATIC callers (another document's hook, the standing rule of a removal, the sweep) leave them; retire_entities
#: itself (frozen) retires what it is given. A key whose chain stopped (no job queued or running) holds nothing: the
#: sweep is its net.
_HELD_SQL = text(
    "SELECT DISTINCT x.id FROM km.documents d"
    " CROSS JOIN LATERAL jsonb_array_elements_text(d.meta -> :k) AS x(id)"
    " WHERE d.meta ? :k AND jsonb_typeof(d.meta -> :k) = 'array'"
    " AND EXISTS (SELECT 1 FROM km.jobs j WHERE j.doc_id = d.doc_id AND j.status IN ('queued', 'running'))"
)


def _strs(ids: Iterable[uuid.UUID]) -> list[str]:
    return sorted({str(i) for i in ids})


def held_ids(conn: Connection) -> set[uuid.UUID]:
    """The rows another document's in-flight re-ingest listed (:data:`_HELD_SQL`). Reads only."""
    out: set[uuid.UUID] = set()
    for raw in conn.execute(_HELD_SQL, {"k": JUDGED_ENTITIES_META_KEY}).scalars():
        try:
            out.add(uuid.UUID(str(raw)))
        except ValueError:
            continue  # not an id: the list's own hook refuses it (km.graph.subjects.hook.judged_list)
    return out


def retire_set(
    conn: Connection, judged: Iterable[object], *, excluding_docs: Iterable[object] = ()
) -> set[uuid.UUID]:
    """The rows to retire on the SHARED store for these judged rows (AL-2.2's closure; the same two phases as the
    personal store's ``km.removal.rules_personal.retirement_set``, with no store and with retired and seeded rows out).
    ``excluding_docs``: count those documents' facts and relations as gone already (AL-2.9's read; nothing is written).
    Reads only; terminates (each loop grows a set the store bounds)."""
    ids = _strs(unique_uuids(judged, "entity_ids"))
    if not ids:
        return set()
    x = _strs(unique_uuids(excluding_docs, "doc_ids"))
    cand: set[uuid.UUID] = set(conn.execute(_UNREFERENCED_SQL, {"ids": ids, "x": x}).scalars())
    frontier = set(cand)
    while frontier:
        merged = list(
            conn.execute(_MERGED_INTO_SQL, {"r": _strs(frontier), "c": _strs(cand)}).scalars()
        )
        frontier = (
            set(conn.execute(_UNREFERENCED_SQL, {"ids": _strs(merged), "x": x}).scalars()) - cand
            if merged
            else set()
        )
        cand |= frontier
    if not cand:
        return set()
    own = {r[0]: (r[1], r[2]) for r in conn.execute(_OWN_POINTERS_SQL, {"r": _strs(cand)}).all()}
    kept = {
        target
        for _e, parent, merged_into in conn.execute(_POINTERS_INTO_SQL, {"r": _strs(cand)}).all()
        for target in (parent, merged_into)
        if target in cand
    }
    changed = True
    while changed:
        changed = False
        for e in sorted(cand - kept, key=str):
            survivor = own.get(e, (None, None))[1]
            if survivor is not None and (survivor not in cand or survivor in kept):
                kept.add(e)
                changed = True
        for e in sorted(kept, key=str):
            for target in own.get(e, (None, None)):
                if target in cand and target not in kept:
                    kept.add(target)
                    changed = True
    return cand - kept


# --- seams ----------------------------------------------------------------------------------------------------------


def _lock(conn: Connection, ids: Iterable[object]) -> None:
    """M31: pg_advisory_xact_lock(hashtext(entity id as text)), sorted (km.claims.merge:_lock_entities)."""
    for e in sorted({str(x) for x in ids}):
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:e))"), {"e": e})


def _personal() -> bool:
    from km.common.db import current_plane

    return current_plane() == "personal"


WithdrawPages = Callable[..., RuleResult]


def _withdraw_pages() -> WithdrawPages | None:
    """Lane L6's ``km.synth.removal:withdraw_pages`` (a PENDING frozen name until lane L6 merges: CONTRACT-K3 3.7), or
    ``None`` while its module is not there. A module that is there and fails its own import raises."""
    import importlib

    try:
        mod = importlib.import_module("km.synth.removal")
    except ModuleNotFoundError as exc:
        if exc.name in ("km.synth.removal", "km.synth"):
            return None
        raise
    fn = getattr(mod, "withdraw_pages", None)
    return cast(WithdrawPages, fn) if callable(fn) else None


def _toml() -> Mapping[str, Any]:
    """The process's km.toml view (the sweep reads its lever here; a test replaces it)."""
    from km.common.config import load_config

    return load_config().toml


def retire_unevidenced_on(toml: Mapping[str, Any]) -> bool:
    """[removal].retire_unevidenced (the strict lever reader, CONTRACT-K3 3.5): the one switch of the AUTOMATIC
    retirement (AL-2.4), independent of every [graph] lever."""
    return removal_levers(toml).retire_unevidenced


def _check(actor: str, reason: str) -> None:
    if not actor or len(actor) > 200 or not actor.isprintable():
        raise ValueError("actor: a non-empty printable name of at most 200 characters")
    if not LABEL_RE.fullmatch(reason):
        raise ValueError("reason: a label (a table name, or table.what)")


def _audit(conn: Connection, actor: str, action: str, ref: Mapping[str, Any]) -> int:
    return int(
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :x, CAST(:r AS jsonb)) RETURNING id"
            ),
            {"a": actor, "x": action, "r": json.dumps(ref, sort_keys=True)},
        ).scalar_one()
    )


# --- the key and the language a ledger row of an entity carries --------------------------------------------------

#: The row's language: its latest admission_ledger row's, else 'und' (the ENTITY-TO-CELL RULE, CONTRACT-K3 3.8: a row
#: admission has not read has no language for the link plane; a retirement or its undo must not give it one, or the
#: link stage would decide an unread row in a cell). Its key: C-31's (the keyed alias row spelled as the canonical name,
#: else the first keyed alias row in code-point order), else the name key of the canonical name (a row from before
#: the keys).
_IDENTITY_SQL = text(
    "SELECT e.entity_id, e.canonical_name,"
    " (SELECT l.language FROM km.admission_ledger l WHERE l.entity_id = e.entity_id ORDER BY l.ledger_id DESC LIMIT 1)"
    "   AS ledger_language,"
    " (SELECT a.name_key FROM km.entity_aliases a WHERE a.entity_id = e.entity_id AND a.name_key IS NOT NULL"
    '   ORDER BY (a.alias = e.canonical_name) DESC, a.language COLLATE "C", a.name_key COLLATE "C" LIMIT 1)'
    "   AS alias_key"
    " FROM km.entities e WHERE e.entity_id = ANY(CAST(:r AS uuid[]))"
)


def _identities(conn: Connection, ids: list[str]) -> dict[uuid.UUID, tuple[str, str]]:
    out: dict[uuid.UUID, tuple[str, str]] = {}
    for row in conn.execute(_IDENTITY_SQL, {"r": ids}).all():
        language = row.ledger_language or "und"
        key = row.alias_key if row.alias_key is not None else name_key(row.canonical_name or "")
        out[row.entity_id] = (key, language)
    return out


# --- retire -----------------------------------------------------------------------------------------------------------

_ALIAS_COLUMNS: Final = (
    "alias",
    "language",
    "name_key",
    "alias_translit",
    "alias_translit_en",
    "alias_translit_pinyin",
    "alias_key_fa",
    "alias_translit_fa",
    "seen_count",
    "resolver_version",
)
_ALIASES_SQL = text(
    f"SELECT entity_id, {', '.join(_ALIAS_COLUMNS)} FROM km.entity_aliases"
    ' WHERE entity_id = ANY(CAST(:r AS uuid[])) ORDER BY entity_id, language COLLATE "C", alias COLLATE "C"'
)
_ROWS_SQL = text(
    "SELECT entity_id, standing, identifiers FROM km.entities WHERE entity_id = ANY(CAST(:r AS uuid[]))"
    " ORDER BY entity_id"
)
_LEDGER_RETIRE_SQL = text(
    "INSERT INTO km.admission_ledger (entity_id, name_key, language, verdict, rule_id, cell, evidence, before_image,"
    " before_vector, version)"
    " SELECT e.entity_id, :k, :l, 'retired', :rule, :cell, CAST(:ev AS jsonb), CAST(:bi AS jsonb),"
    " e.description_embedding, :v FROM km.entities e WHERE e.entity_id = :e RETURNING ledger_id"
)
_SET_RETIRED_SQL = text(
    "UPDATE km.entities SET standing = 'retired', description_embedding = NULL, identifiers = '{}'::jsonb"
    " WHERE entity_id = ANY(CAST(:r AS uuid[])) AND standing IS DISTINCT FROM 'retired'"
)
_DELETE_ALIASES_SQL = text(
    "DELETE FROM km.entity_aliases WHERE entity_id = ANY(CAST(:r AS uuid[]))"
)
#: The entity pages that are ON (a page taken off has current_rev 0: km.synth.regen_pages.retire_page).
_LIVE_PAGES_SQL = text(
    "SELECT page_id FROM km.pages WHERE kind = 'entity' AND entity_id = ANY(CAST(:r AS uuid[]))"
    " AND current_rev > 0 ORDER BY page_id"
)


def _settled_set(conn: Connection, judged: list[str], *, unheld: bool = False) -> set[uuid.UUID]:
    """The retire set, read again under the locks of every row it names until a read names no new row (the removal
    core's own settle rule, km.removal.core.locked_scopes). ``unheld``: the AUTOMATIC callers' form
    (:func:`retire_unheld`): every read of the set first reads the HELD rows again (:func:`held_ids`), AFTER the locks of
    the judged rows are taken, and leaves them out (REVIEW-L2-continuation m-11: a document teardown that commits between
    a caller's own held read and this read is seen, since that teardown holds the M31 locks of every id it lists until
    its commit, km.claims.reextract._teardown_doc)."""
    locked: set[str] = set(judged)
    _lock(conn, locked)
    for _ in range(_SETTLE_TRIES):
        live = judged
        if unheld:
            held = {str(h) for h in held_ids(conn)}
            live = [j for j in judged if j not in held]
        found = retire_set(conn, live) if live else set()
        new = {str(x) for x in found} - locked
        if not new:
            return found
        _lock(conn, new)
        locked |= new
    raise ContractViolation("retirement: the retire set did not settle under its locks")


def retire_entities(
    conn: Connection, entity_ids: Iterable[object], *, actor: str, reason: str
) -> RuleResult:
    """Retire each given row that has no fact and no relation left, with AL-2.2's closure (a merged row goes only with
    its survivor; a row a kept row points at is kept); a row that still has one is left and not reported. Alias rows,
    vector and identifiers go (the demotion rule, 1.2), the entity page through lane L6's withdraw_pages; the
    before-image is an admission_ledger row (AL-2.8). Reads NO lever. ``reason`` is a label (``table.what``).

    REFUSES on the personal plane (its delete hard-deletes, AL-2.2), and when a row to retire has a page ON while lane
    L6's withdraw_pages is not on this tree (a page citing nothing must not stay published, R-147-77): nothing written.
    Returns ``RuleResult('entities')``: ids[RETIRE_SET_LABEL] the retired rows."""
    return _retire(conn, entity_ids, actor=actor, reason=reason, unheld=False, touched=None)


def retire_unheld(
    conn: Connection,
    entity_ids: Iterable[object],
    *,
    actor: str,
    reason: str,
    touched: Touched | None = None,
) -> RuleResult:
    """:func:`retire_entities` for the AUTOMATIC callers (the after-relate hook, the standing rule of a removal, the
    sweep; W-r1 A3.4, AL-2.6): the rows another document's in-flight re-ingest lists (:func:`held_ids`) are read again
    AFTER the locks of the given rows are taken, and left (REVIEW-L2-continuation m-11). The caller's own earlier held
    read may stay (it saves the locks when every row is held); this one is the read of record. Not a frozen name:
    retire_entities' parameter list is CONTRACT-K3 3.7's. ``touched``: the transaction's collector (OI-1349); None: the
    listed-only mentions are reconciled here."""
    return _retire(conn, entity_ids, actor=actor, reason=reason, unheld=True, touched=touched)


def _retire(
    conn: Connection,
    entity_ids: Iterable[object],
    *,
    actor: str,
    reason: str,
    unheld: bool,
    touched: Touched | None,
) -> RuleResult:
    _check(actor, reason)
    if _personal():
        raise ContractViolation(
            "retirement: a personal store hard-deletes, it never retires (AL-2.2)"
        )
    judged = _strs(unique_uuids(entity_ids, "entity_ids"))
    if not judged:
        return RuleResult("entities")
    found = _settled_set(conn, judged, unheld=unheld)
    if not found:
        return RuleResult("entities")
    r = _strs(found)
    pages = [str(p) for p in conn.execute(_LIVE_PAGES_SQL, {"r": r}).scalars()]
    withdraw = _withdraw_pages() if pages else None
    if pages and withdraw is None:
        raise ContractViolation(
            "retirement: a page to take off and km.synth.removal:withdraw_pages is not on this tree (lane L6)"
        )
    aliases: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for row in conn.execute(_ALIASES_SQL, {"r": r}).mappings().all():
        aliases.setdefault(row["entity_id"], []).append({c: row[c] for c in _ALIAS_COLUMNS})
    idents = _identities(conn, r)
    from km.graph.subjects.listed import keys_of, reconcile_touched

    names = Touched({uuid.UUID(e) for e in r}, keys_of(conn, r))  # before their alias rows go
    ledger_ids: list[int] = []
    for row in conn.execute(_ROWS_SQL, {"r": r}).all():
        key, language = idents[row.entity_id]
        image = {
            "standing": row.standing,
            "identifiers": row.identifiers,
            "aliases": aliases.get(row.entity_id, []),
        }
        ledger_ids.append(
            int(
                conn.execute(
                    _LEDGER_RETIRE_SQL,
                    {
                        "e": row.entity_id,
                        "k": key,
                        "l": language,
                        "rule": RETIRE_RULE_ID,
                        "cell": admit_cell_of(language),
                        "ev": json.dumps({"reason": reason}),
                        "bi": json.dumps(image, ensure_ascii=False, sort_keys=True),
                        "v": LEDGER_VERSION,
                    },
                ).scalar_one()
            )
        )
    retired = conn.execute(_SET_RETIRED_SQL, {"r": r}).rowcount
    removed = conn.execute(_DELETE_ALIASES_SQL, {"r": r}).rowcount
    withdrawn: tuple[str, ...] = ()
    if withdraw is not None:
        got = withdraw(conn, pages, actor=actor, reason=reason)
        withdrawn = tuple(got.ids.get(_PAGES_LABEL, ()))
    audit_id = _audit(
        conn,
        actor,
        "entity.retire",
        {
            "entity_ids": r,
            "ledger_ids": ledger_ids,
            "reason": reason,
            "alias_rows_removed": removed,
            "page_ids_withdrawn": list(withdrawn),
        },
    )
    log.info(
        "retired %d subject row(s) (audit %d; %d alias rows, %d pages)",
        retired,
        audit_id,
        removed,
        len(withdrawn),
    )
    # OI-1349: what a retired row was given of other documents' listed-only mentions is taken back, and goes to the
    # name's only holder where one is left
    if touched is not None:
        touched.rows |= names.rows
        touched.keys |= names.keys
    else:
        reconcile_touched(conn, names, actor=actor)
    return RuleResult(
        "entities",
        counts={RETIRE_SET_LABEL: retired, _ALIASES_LABEL: removed, _PAGES_LABEL: len(withdrawn)},
        ids={RETIRE_SET_LABEL: tuple(r), _PAGES_LABEL: withdrawn},
    )


# --- un-retire ----------------------------------------------------------------------------------------------------

#: The given retired rows and, transitively, the retired MERGED rows that point at one of them (the rows that went with
#: their survivor: they come back with it, so that the drill restores the store exactly).
_UNRETIRE_SET_SQL = text(
    "WITH RECURSIVE s AS ("
    "SELECT e.entity_id FROM km.entities e WHERE e.entity_id = ANY(CAST(:ids AS uuid[])) AND e.standing = 'retired'"
    " UNION "
    "SELECT m.entity_id FROM km.entities m JOIN s ON m.merged_into = s.entity_id WHERE m.standing = 'retired')"
    " SELECT entity_id FROM s ORDER BY entity_id"
)
#: The latest retirement row of each (its before-image).
_LATEST_IMAGE_SQL = text(
    "SELECT DISTINCT ON (l.entity_id) l.entity_id, l.ledger_id, l.before_image, l.name_key, l.language, l.cell"
    " FROM km.admission_ledger l WHERE l.entity_id = ANY(CAST(:r AS uuid[])) AND l.verdict = 'retired'"
    " ORDER BY l.entity_id, l.ledger_id DESC"
)
_RESTORE_ROW_SQL = text(
    "UPDATE km.entities e SET standing = :s, identifiers = CAST(:i AS jsonb),"
    " description_embedding = (SELECT l.before_vector FROM km.admission_ledger l WHERE l.ledger_id = :lid)"
    " WHERE e.entity_id = :e AND e.standing = 'retired'"
)
#: THE ALIAS WRITER of an un-retirement: every column of the before-image, as it was (the alias-writer pins of
#: tests/unit/claims/test_fa_blocking.py and test_pinyin_alias.py read the column names here, literally).
_RESTORE_ALIAS_SQL = text(
    "INSERT INTO km.entity_aliases (entity_id, alias, language, name_key, alias_translit, alias_translit_en,"
    " alias_translit_pinyin, alias_key_fa, alias_translit_fa, seen_count, resolver_version)"
    " VALUES (:entity_id, :alias, :language, :name_key, :alias_translit, :alias_translit_en, :alias_translit_pinyin,"
    " :alias_key_fa, :alias_translit_fa, :seen_count, :resolver_version)"
    " ON CONFLICT (entity_id, alias) DO NOTHING"
)
_LEDGER_UNRETIRE_SQL = text(
    "INSERT INTO km.admission_ledger (entity_id, name_key, language, verdict, rule_id, cell, evidence, before_image,"
    " version) VALUES (:e, :k, :l, 'unretired', :rule, :cell, CAST(:ev AS jsonb), CAST(:bi AS jsonb), :v)"
    " RETURNING ledger_id"
)


def unretire_entities(
    conn: Connection, entity_ids: Iterable[object], *, actor: str, reason: str
) -> RuleResult:
    """Restore each given retired row's standing, identifiers, alias rows and vector EXACTLY from its latest
    before-image (AL-2.1), with the merged rows that were retired with it; a vector a removal deleted stays NULL until
    the row is re-embedded. A row that is not retired is left; a retired row with no before-image is counted and left.
    Queues the restored rows' pages (km.synth.regen_pages.enqueue_regen_pages). Refuses on the personal plane."""
    _check(actor, reason)
    if _personal():
        raise ContractViolation(
            "retirement: a personal store hard-deletes, it never retires (AL-2.2)"
        )
    given = _strs(unique_uuids(entity_ids, "entity_ids"))
    if not given:
        return RuleResult("entities")
    _lock(conn, given)
    rows = _strs(conn.execute(_UNRETIRE_SET_SQL, {"ids": given}).scalars())
    _lock(conn, set(rows) - set(given))
    rows = _strs(conn.execute(_UNRETIRE_SET_SQL, {"ids": given}).scalars())
    if not rows:
        return RuleResult("entities")
    images = {r.entity_id: r for r in conn.execute(_LATEST_IMAGE_SQL, {"r": rows}).all()}
    restored: list[str] = []
    aliases_back = 0
    ledger_ids: list[int] = []
    for e in rows:
        img = images.get(uuid.UUID(e))
        if img is None:
            continue
        before = img.before_image or {}
        standing = before.get("standing")
        conn.execute(
            _RESTORE_ROW_SQL,
            {
                "s": standing,
                "i": json.dumps(before.get("identifiers") or {}),
                "lid": img.ledger_id,
                "e": e,
            },
        )
        for a in before.get("aliases") or []:
            aliases_back += conn.execute(
                _RESTORE_ALIAS_SQL, {"entity_id": e, **{c: a.get(c) for c in _ALIAS_COLUMNS}}
            ).rowcount
        ledger_ids.append(
            int(
                conn.execute(
                    _LEDGER_UNRETIRE_SQL,
                    {
                        "e": e,
                        "k": img.name_key,
                        "l": img.language,
                        "rule": RETIRE_RULE_ID,
                        "cell": img.cell,
                        "ev": json.dumps({"reason": reason, "image_ledger_id": img.ledger_id}),
                        "bi": json.dumps({"standing": standing}),
                        "v": LEDGER_VERSION,
                    },
                ).scalar_one()
            )
        )
        restored.append(e)
    if restored:
        from km.synth.regen_pages import (
            enqueue_regen_pages,  # lazy: the page package (the pattern of relate)
        )

        enqueue_regen_pages(conn, restored)
        _audit(
            conn,
            actor,
            "entity.unretire",
            {
                "entity_ids": restored,
                "ledger_ids": ledger_ids,
                "reason": reason,
                "alias_rows_restored": aliases_back,
            },
        )
        from km.graph.subjects.listed import reconcile_rows

        reconcile_rows(conn, restored, actor=actor)  # OI-1349: their names have a holder more
    return RuleResult(
        "entities",
        counts={
            UNRETIRED_LABEL: len(restored),
            _RESTORED_ALIASES_LABEL: aliases_back,
            _NO_IMAGE_LABEL: len(rows) - len(restored),
        },
        ids={UNRETIRED_LABEL: tuple(restored)},
    )


# --- the sweep (AL-2.6) ---------------------------------------------------------------------------------------------

#: The rows with no fact and no relation that no hook reached: not merged away, not retired, not an admin's seed.
_UNEVIDENCED_SQL = (
    "SELECT e.entity_id FROM km.entities e WHERE e.merged_into IS NULL"
    " AND e.standing IS DISTINCT FROM 'retired'"
    + _NOT_A_SEED
    + " AND NOT EXISTS (SELECT 1 FROM km.claims k WHERE k.entity_id = e.entity_id)"
    " AND NOT EXISTS (SELECT 1 FROM km.relations r WHERE r.subj_id = e.entity_id)"
    " AND NOT EXISTS (SELECT 1 FROM km.relations r WHERE r.obj_id = e.entity_id)"
    " AND NOT (e.entity_id = ANY(CAST(:held AS uuid[])))"
    " AND (CAST(:after AS uuid) IS NULL OR e.entity_id > CAST(:after AS uuid))"
    " ORDER BY e.entity_id"
)

#: REVIEW-L2-removal m-3. One applying sweep transaction reads at most this many candidates when no limit is given ...
SWEEP_LIMIT_DEFAULT: Final = 500
#: ... and retires at most this many rows (the closure's merged rows included): each takes an M31 advisory lock, and the
#: server's lock table (max_locks_per_transaction x max_connections, about 12,800 slots on this cluster) is shared by
#: every session. Over it the transaction refuses before any write: a smaller limit, or a later batch, takes the rest.
SWEEP_MAX_ROWS: Final = 2000
#: The claim stages' jobs of a CHUNK-scope re-extraction (payload ``only_chunks``, km.claims.reextract): its teardown
#: records no judged-entity list (CONTRACT-K3 3.7 item 1), so no row it will re-bind is HELD; while one is queued or
#: running the sweep applies nothing (M-1's residue) and its count names how many there are.
CHUNK_SCOPE_LABEL: Final = "jobs.chunk_scope_in_flight"
_CHUNK_SCOPE_IN_FLIGHT_SQL = text(
    "SELECT count(*) FROM km.jobs WHERE status IN ('queued', 'running')"
    " AND stage IN ('extract', 'resolve', 'relate') AND payload ? 'only_chunks'"
)


def unevidenced_ids(
    conn: Connection,
    *,
    limit: int | None = None,
    exclude: Iterable[uuid.UUID] = (),
    after: str | None = None,
) -> list[str]:
    """The live rows with no fact and no relation (the sweep's candidates, before the closure), less ``exclude`` (the
    held rows: a limit then counts only rows the sweep may take), in id order; ``after``: only ids above it (the next
    window). Reads only."""
    sql = _UNEVIDENCED_SQL + (" LIMIT :n" if limit is not None else "")
    params: dict[str, Any] = {"held": _strs(exclude), "after": after}
    if limit is not None:
        params["n"] = limit
    return [str(x) for x in conn.execute(text(sql), params).scalars()]


#: The rows still eligible for the sweep after a call (live, no fact, no relation, not held): the caller loops until a
#: call retires nothing (K3 lane L9b's rebuild driver), then reads this to know nothing is left.
REMAINING_LABEL: Final = "entities.unevidenced_left"
_UNEVIDENCED_LEFT_SQL = text("SELECT count(*) FROM (" + _UNEVIDENCED_SQL + ") AS left_rows")


def unevidenced_left(conn: Connection, *, exclude: Iterable[uuid.UUID] = ()) -> int:
    """How many rows :func:`unevidenced_ids` would give with no limit (:data:`REMAINING_LABEL`). Reads only."""
    return int(
        conn.execute(_UNEVIDENCED_LEFT_SQL, {"held": _strs(exclude), "after": None}).scalar_one()
    )


def chunk_scope_in_flight(conn: Connection) -> int:
    """The claim-stage jobs of a chunk-scope re-extraction queued or running (:data:`CHUNK_SCOPE_LABEL`). Reads only."""
    return int(conn.execute(_CHUNK_SCOPE_IN_FLIGHT_SQL).scalar_one())


def sweep_unevidenced(
    conn: Connection,
    *,
    actor: str,
    apply: bool,
    limit: int | None = None,
    toml: Mapping[str, Any] | None = None,
) -> RuleResult:
    """AL-2.6's NET: every row with no fact and no relation that no hook reached (a chunk-scope teardown, a chain that
    never reached relate); a row another document's in-flight re-ingest still lists is HELD (:func:`held_ids`).
    ``apply=False`` counts and writes nothing: counts['entities.unevidenced'] = the rows a run
    would retire (after the closure), and counts[CHUNK_SCOPE_LABEL] the chunk-scope re-extractions in flight. ``apply=True``
    retires them through :func:`retire_entities` and REFUSES while [removal].retire_unevidenced is off, on the personal
    plane, while a chunk-scope re-extraction is in flight, and over :data:`SWEEP_MAX_ROWS` rows. ``limit`` bounds the
    candidates read (applying: :data:`SWEEP_LIMIT_DEFAULT` when not given; the command batches, one commit each).
    counts[REMAINING_LABEL]: the rows still eligible after the call (a dry run: all of them), so that a caller loops,
    one transaction a call, until none is left; a call with none left retires nothing and returns no count (IDEMPOTENT).
    ``toml``: the CALLER's configuration, whose [removal].retire_unevidenced is read (K3 lane L9b's driver hands its own);
    the process's km.toml only when none is given."""
    if limit is not None and (not isinstance(limit, int) or limit < 1):
        raise ValueError("limit: a positive int")
    if not actor or len(actor) > 200 or not actor.isprintable():
        raise ValueError("actor: a non-empty printable name of at most 200 characters")
    if _personal():
        raise ContractViolation(
            "retirement: a personal store hard-deletes, it never retires (AL-2.2)"
        )
    held = held_ids(conn)
    in_flight = chunk_scope_in_flight(conn)
    if not apply:
        candidates = unevidenced_ids(conn, limit=limit, exclude=held)
        n = len(retire_set(conn, candidates)) if candidates else 0
        return RuleResult(
            "entities",
            counts={
                UNEVIDENCED_LABEL: n,
                CHUNK_SCOPE_LABEL: in_flight,
                REMAINING_LABEL: unevidenced_left(conn, exclude=held),
            },
        )
    if not retire_unevidenced_on(_toml() if toml is None else toml):
        raise ContractViolation(
            "the sweep: [removal].retire_unevidenced is off; apply=False counts only"
        )
    from km.graph.subjects.census import require_ready

    require_ready()
    if in_flight:
        raise ContractViolation(
            f"the sweep: {in_flight} chunk-scope re-extraction job(s) queued or running; run it with the claim"
            " stages idle"
        )
    # A window of candidates the closure keeps whole (a parent with no fact of its own whose child stands; a row a held
    # or seeded row points at) stays at the front of the id order for ever: read on, window by window, to the first one
    # that retires a row, so that "a call retired nothing" means that nothing in the store can be retired now.
    window = SWEEP_LIMIT_DEFAULT if limit is None else limit
    after: str | None = None
    while True:
        candidates = unevidenced_ids(conn, limit=window, exclude=held, after=after)
        if not candidates:
            if after is None:
                return RuleResult("entities")
            # only rows the closure keeps are left: counted, so that a caller's loop reads why it ends above zero
            return RuleResult(
                "entities", counts={REMAINING_LABEL: unevidenced_left(conn, exclude=held)}
            )
        rows = retire_set(conn, candidates)
        if rows:
            break
        after = candidates[-1]
    if len(rows) > SWEEP_MAX_ROWS:
        raise ValueError(
            f"the sweep: {len(rows)} rows in one transaction is over {SWEEP_MAX_ROWS}; run it with a smaller limit"
        )
    got = retire_unheld(conn, candidates, actor=actor, reason="entities.unevidenced")
    return RuleResult(
        "entities",
        counts={
            **got.counts,
            UNEVIDENCED_LABEL: len(got.ids.get(RETIRE_SET_LABEL, ())),
            REMAINING_LABEL: unevidenced_left(conn, exclude=held),
        },
        ids=got.ids,
    )
