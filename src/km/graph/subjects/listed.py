"""Listed-only mentions and the ONE rule that gives them a subject (D-3125, D-3127, D-3129; OI-1299, OI-1349, R-147-279).

A listed-only mention (a name the chunk's entity list names, with no fact or relation of its own there) goes to the
ONLY live holder of its (language, name key), by a token: listed_attach_id = the audit id of the act that gave it. The
token owns a release (NULL subject) as well as an attachment. A key with no or several live holders keeps its listings
unbound and gives back any it had given (INV.04: which namesake an earlier passage meant is not known). A listing whose
types the holder's own mentions contradict stays unbound.

THE LABEL OF A PART OF A TEXT ("Article 128", "Figure 3": km.graph.subjects.part_label.is_part_label, OI-1370) names
another thing in every document, so its listing goes only to the live holder of the key that ITS OWN DOCUMENT has a fact
or relation about (the only such one), however many other documents hold the key; with none it stays unbound. An ingest
reconciles such a key inside its own document alone; an act outside an ingest, and the sweep, in every document.

Undo compares that token AND the post-image; recreating the
same chunk/surface is not continuity. Only ids and digests go into the audit. The caller owns the transaction.

NO OTHER CODE GIVES A LISTING A SUBJECT (OI-1349: the attach of resolve and relate, with no token, no type check and no
release, is gone). One rule (:func:`_rule`, :func:`_targets`), asked for:
* THE WHOLE STORE: :func:`sweep`, job-idle (``km graph attach-listed``). It also ADOPTS the listings the old attach left
  bound with no token: each gets one, or is given back or moved where the rule says so. A listing a detach gave its row
  (km.graph.subjects.detach: somebody chose it) is never adopted.
* EVERY INGEST: :func:`reconcile_document`, once a document, in the commit that ends the part of its chain that can
  change who holds a name: `link` on the shared store (after its merges); `admit` on a personal store (no merges there)
  and wherever no `link` job follows; `relate` where the document has no subject row at all (it only lists names). Every
  change to a key's live holders on the chain (a mint or bind in resolve / relate, a standing change in admit, a merge
  in link) is followed by such a commit; the key locks order two of them on one key, so the later sees the earlier.
* EVERY ACT OUTSIDE AN INGEST THAT GIVES A NAME A HOLDER OR TAKES ONE AWAY: :func:`reconcile_touched`, at the end of the
  act's transaction. A transaction of several acts (a removal, a campaign's or a repair's reversal, a chain of unmerges)
  hands each of them ONE km.graph.contract.rows.Touched to add to and reconciles once. The acts: an unmerge, a detach,
  a retirement (a removal's) and its undo, the undo of a promotion, the designator re-join. (A person's promotion queues
  link jobs, which reconcile.) A MERGE OUTSIDE `link` is not hooked: it only takes holders away, so nothing attached
  becomes wrong; what waited for one holder is attached by the next commit that names the key, or by the sweep.

A MERGE'S SURVIVOR DRAWS THE LISTINGS THAT WAITED ON THE TWO (D-3640): right, for once the two are one thing the name has
one holder. A listing with a token is no member key, type, document or witness of the row (km.graph.link.packs still
shows the model its passage), and undoing the merge gives the name two holders again, so the same transaction gives them
back.

NOT RUN inside a rebuild (km.graph.rebuild.session): its record and replay stay free of it; the rebuilt store is owed a
sweep, which `km adjudicate link status` says (:data:`OWED_COUNT`).
"""

from __future__ import annotations

import json
import logging
import time
import uuid
import zlib
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy import Connection, text

from km.graph.contract.levers import GraphLevers
from km.graph.contract.rows import NameKey, Touched
from km.graph.link.distinct import Fence
from km.graph.subjects import identity
from km.graph.subjects.part_label import is_part_label

logger = logging.getLogger(__name__)

_SWEEP = "entity.listed_sweep"
#: the audit action of an ingest's or an act's reconcile (OI-1299); its id is the token, undone by ``--undo`` like a sweep's
_INGEST = "entity.listed_attach"
#: an act outside an ingest left work to a sweep (a busy holder): it has no document whose record could say so
_OWED = "entity.listed_owed"
_UNDOABLE = (_SWEEP, _INGEST)
# No alias of this name in ANY language means no possible live holder. Keep
# already-owned rows even then: a lost last alias is a reason to release.
# A bound listing with no token is the old attach's, unless a detach moved it (its audit row names it).
_ROWS = text(
    "WITH chosen AS MATERIALIZED (SELECT x ->> 0 AS chunk, x ->> 1 AS digest FROM km.audit_log a"
    " CROSS JOIN LATERAL jsonb_array_elements(a.ref -> 'mentions') x WHERE a.action = 'entity.detach')"
    " SELECT m.chunk_id, encode(sha256(convert_to(m.surface,'UTF8')),'hex') AS digest,"
    " m.entity_id, m.listed_attach_id, m.doc_id, d.sha256, m.language, m.name_key, m.coarse_types"
    " FROM km.entity_mentions m JOIN km.documents d USING (doc_id)"
    " WHERE m.source='listed_only' AND (m.listed_attach_id IS NOT NULL OR"
    " (m.entity_id IS NULL AND EXISTS (SELECT 1 FROM km.entity_aliases a WHERE a.name_key=m.name_key)) OR"
    " (m.entity_id IS NOT NULL AND (m.chunk_id::text, encode(sha256(convert_to(m.surface,'UTF8')),'hex'))"
    " NOT IN (SELECT chunk, digest FROM chosen WHERE chunk IS NOT NULL AND digest IS NOT NULL)))"
    " ORDER BY m.chunk_id, digest"
)
_COLUMNS = (
    "m.chunk_id, encode(sha256(convert_to(m.surface,'UTF8')),'hex') AS digest,"
    " m.entity_id, m.listed_attach_id, m.doc_id, d.sha256, m.language, m.name_key, m.coarse_types"
)
#: The listings of the given keys that the rule may change: the waiting ones (entity_mentions_unbound_lang_key_idx) and
#: the tokened ones (entity_mentions_listed_attach_lang_key_idx, migration 0094). One probe per key: the LATERAL arm
#: with OFFSET 0 is read per key, whatever the statistics say, so it is never a whole-store read (OI-1329). A key with a
#: document is read in that document alone (:func:`_params`).
_KEY_ARM = (
    " FROM unnest(CAST(:langs AS text[]), CAST(:keys AS text[]), CAST(:docs AS uuid[])) AS k(language, name_key, doc_id)"
    " CROSS JOIN LATERAL (SELECT * FROM km.entity_mentions x WHERE x.language = k.language"
    " AND x.name_key = k.name_key AND (k.doc_id IS NULL OR x.doc_id = k.doc_id) AND {cond} OFFSET 0) m"
    " JOIN km.documents d ON d.doc_id = m.doc_id WHERE m.source = 'listed_only'"
)
#: a key's tokened listings (a sweep's or an ingest's attach or release; migration 0094's index), bound or not
_TOKENED_ROWS = text(
    f"SELECT {_COLUMNS}{_KEY_ARM.format(cond='x.listed_attach_id IS NOT NULL')} ORDER BY chunk_id, digest"
)
#: a key's waiting listings (unbound, no token): read only for a key with one live holder, the only one they can go to
_WAITING_ROWS = text(
    f"SELECT {_COLUMNS}{_KEY_ARM.format(cond='x.entity_id IS NULL AND x.listed_attach_id IS NULL')}"
    " ORDER BY chunk_id, digest"
)
#: the keys that have a waiting listing (one probe each, never the listings themselves)
_WAITING_KEYS = text(
    "SELECT k.language, k.name_key"
    " FROM unnest(CAST(:langs AS text[]), CAST(:keys AS text[]), CAST(:docs AS uuid[])) AS k(language, name_key, doc_id)"
    " WHERE EXISTS (SELECT 1 FROM km.entity_mentions x WHERE x.language = k.language AND x.name_key = k.name_key"
    " AND (k.doc_id IS NULL OR x.doc_id = k.doc_id)"
    " AND x.entity_id IS NULL AND x.listed_attach_id IS NULL AND x.source = 'listed_only')"
)
#: the keys a document names (any source), by entity_mentions_doc_lang_key_idx
_DOC_KEYS = text(
    "SELECT DISTINCT language, name_key FROM km.entity_mentions WHERE doc_id = :d AND name_key <> ''"
    " ORDER BY language, name_key"
)
#: One key bucket's lock (two-key space, apart from the M31 entity locks): two reconciles of one key take turns. A
#: transaction takes them in ONE sorted pass, after its last entity lock (:func:`_reconcile`, LOCKS).
_KEY_LOCK = text("SELECT pg_advisory_xact_lock(hashtext('km.graph.listed'), CAST(:b AS integer))")
#: Never waits for a mention row (SKIP LOCKED): one that another transaction holds (a removal that has deleted it) is not
#: changed and not returned.
_WRITE = text("""
WITH x AS MATERIALIZED (SELECT * FROM jsonb_to_recordset(CAST(:changes AS jsonb)) AS j(
    chunk_id uuid, digest text, old_owner uuid, old_token bigint, new_owner uuid, restore_token bigint)),
free AS MATERIALIZED (SELECT x.*, f.surface FROM km.entity_mentions f
    JOIN x ON f.chunk_id = x.chunk_id AND encode(sha256(convert_to(f.surface,'UTF8')),'hex') = x.digest
    FOR UPDATE OF f SKIP LOCKED)
UPDATE km.entity_mentions m SET entity_id = x.new_owner,
    listed_attach_id = COALESCE(CAST(:batch AS bigint), x.restore_token)
FROM free x WHERE m.chunk_id = x.chunk_id AND m.surface = x.surface
  AND m.source='listed_only' AND m.entity_id IS NOT DISTINCT FROM x.old_owner
  AND m.listed_attach_id IS NOT DISTINCT FROM x.old_token
RETURNING m.chunk_id, encode(sha256(convert_to(m.surface,'UTF8')),'hex') AS digest
""")


@dataclass(frozen=True)
class _Change:
    chunk_id: uuid.UUID
    digest: str
    old_owner: uuid.UUID | None
    old_token: int | None
    new_owner: uuid.UUID | None
    restore_token: int | None = None

    @property
    def moves(self) -> bool:
        """Its subject changes; else only its token does (an adoption, or the undo of one)."""
        return self.old_owner != self.new_owner


def _counts(changes: Iterable[_Change]) -> dict[str, int]:
    moved = [c for c in changes if c.moves]
    return {
        "attach": sum(c.new_owner is not None for c in moved),
        "release": sum(c.old_owner is not None for c in moved),
    }


def require_enabled(*, graph: GraphLevers) -> GraphLevers:
    if not graph.enabled or not identity.corpus_plane():
        raise ValueError("attach-listed requires the enabled corpus graph")
    return graph


@dataclass(frozen=True)
class _Targets:
    """Where the listings of the keys asked for go: ``sole``, the only live holder of a key; ``inside``, for the label of
    a part of a text, the one holder each document has a fact or relation about."""

    sole: Mapping[NameKey, uuid.UUID]
    inside: Mapping[tuple[NameKey, uuid.UUID], uuid.UUID]

    def of(self, r: Any) -> uuid.UUID | None:
        key = (r.language, r.name_key)
        return self.inside.get((key, r.doc_id)) if is_part_label(key[1]) else self.sole.get(key)

    def without(self, busy: set[uuid.UUID]) -> _Targets:
        return _Targets(
            {k: e for k, e in self.sole.items() if e not in busy},
            {k: e for k, e in self.inside.items() if e not in busy},
        )

    @property
    def rows(self) -> set[uuid.UUID]:
        return {*self.sole.values(), *self.inside.values()}


def _sole(
    conn: Connection, keys: Iterable[NameKey], levers: GraphLevers
) -> dict[NameKey, uuid.UUID]:
    """The ONLY live holder of each key that has exactly one; a part's label has none."""
    targets: dict[NameKey, uuid.UUID] = {}
    for key in sorted(k for k in set(keys) if not is_part_label(k[1])):
        holders = identity.holders_of(conn, key, levers=levers)
        if len(holders) == 1:
            targets[key] = holders[0]
    return targets


#: of the given rows, those a document has a fact or relation about (a mention that is no listing)
_OWN_IN = text(
    "SELECT DISTINCT doc_id, entity_id FROM km.entity_mentions WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
    " AND doc_id = ANY(CAST(:docs AS uuid[])) AND source <> 'listed_only'"
)


def _inside(
    conn: Connection, docs: Mapping[NameKey, set[uuid.UUID]], levers: GraphLevers
) -> dict[tuple[NameKey, uuid.UUID], uuid.UUID]:
    """For each key that is a part's label: the one live holder that each of ``docs`` has a fact or relation about."""
    found: dict[tuple[NameKey, uuid.UUID], list[uuid.UUID]] = defaultdict(list)
    for key in sorted(k for k in docs if is_part_label(k[1])):
        holders = identity.holders_of(conn, key, levers=levers)
        if holders and docs[key]:
            p = {"ids": holders, "docs": sorted(docs[key], key=str)}
            for r in conn.execute(_OWN_IN, p):
                found[(key, r.doc_id)].append(r.entity_id)
    return {k: es[0] for k, es in found.items() if len(es) == 1}


def _targets(conn: Connection, rows: Iterable[Any], levers: GraphLevers) -> _Targets:
    """The targets of these listings."""
    docs = _documents(rows)
    return _Targets(_sole(conn, docs, levers), _inside(conn, docs, levers))


def _documents(rows: Iterable[Any]) -> dict[NameKey, set[uuid.UUID]]:
    docs: dict[NameKey, set[uuid.UUID]] = defaultdict(set)
    for r in rows:
        docs[(r.language, r.name_key)].add(r.doc_id)
    return docs


def _rule(
    conn: Connection, rows: Sequence[Any], targets: _Targets
) -> tuple[set[tuple[uuid.UUID, str]], dict[tuple[NameKey, uuid.UUID], set[uuid.UUID]]]:
    """The mentions refused by type, and per key and holder, where a person's record speaks, the documents that may go."""
    # Reject per mention, not per document: a different spelling in the same
    # passage may still qualify. A listing is never its own holder's type.
    types = identity.row_types(conn, targets.rows)
    refused: set[tuple[uuid.UUID, str]] = set()
    docs: dict[tuple[NameKey, uuid.UUID], set[tuple[uuid.UUID, str]]] = defaultdict(set)
    for r in rows:
        owner = targets.of(r)
        if owner is None:
            continue
        if identity.type_conflict(r.coarse_types or (), types.get(owner, ())):
            refused.add((r.chunk_id, r.digest))
        else:
            docs[((r.language, r.name_key), owner)].add((r.doc_id, r.sha256))
    guard = Fence(
        conn,
        {*targets.sole, *(k for k, _d in targets.inside)},
        targets.rows,
        corpus=identity.corpus_plane(),
    )
    allowed: dict[tuple[NameKey, uuid.UUID], set[uuid.UUID]] = {}
    for key, owner in sorted(docs, key=lambda k: (k[0], str(k[1]))):
        selected = identity.listed_documents(
            conn,
            owner,
            key,
            guard=guard,
            candidates=sorted(docs[(key, owner)], key=lambda item: item[1]),
        )
        if selected is not None:
            allowed[(key, owner)] = set(selected)
    return refused, allowed


def _target_of(
    r: Any,
    targets: _Targets,
    refused: set[tuple[uuid.UUID, str]],
    allowed: Mapping[tuple[NameKey, uuid.UUID], set[uuid.UUID]],
) -> uuid.UUID | None:
    owner = targets.of(r)
    if owner is None or (r.chunk_id, r.digest) in refused:
        return None
    may = allowed.get(((r.language, r.name_key), owner))
    return owner if may is None or r.doc_id in may else None


def _plan(
    conn: Connection, levers: GraphLevers, undo: int | None
) -> tuple[list[_Change], int, int]:
    prior: dict[tuple[str, str], dict] = {}
    if undo is not None:
        ref = conn.execute(
            text("SELECT ref FROM km.audit_log WHERE action = ANY(CAST(:a AS text[])) AND id=:i"),
            {"a": list(_UNDOABLE), "i": undo},
        ).scalar_one_or_none()
        if ref is None:
            raise ValueError("not a listed sweep audit id")
        prior = {(c["chunk_id"], c["digest"]): c for c in ref["changes"]}

    rows = [r for r in conn.execute(_ROWS) if undo is None or r.listed_attach_id == undo]
    targets = _targets(conn, rows, levers)
    refused, allowed = _rule(conn, rows, targets)

    changes: list[_Change] = []
    blocked = 0
    for r in rows:
        target = _target_of(r, targets, refused, allowed)
        token = None
        if undo is not None:
            old = prior.get((str(r.chunk_id), r.digest))
            current = str(r.entity_id) if r.entity_id is not None else None
            if old is None or old["new_owner"] != current:
                blocked += 1
                continue
            restore = uuid.UUID(old["old_owner"]) if old["old_owner"] else None
            # An undo is not permission to reintroduce a now-ambiguous or
            # person-forbidden attachment. Leave the row with its current token.
            if restore is not None and restore != target:
                blocked += 1
                continue
            target, token = restore, old["old_token"]
        adopt = r.entity_id is not None and r.listed_attach_id is None
        if undo is not None or adopt or target != r.entity_id:
            changes.append(
                _Change(r.chunk_id, r.digest, r.entity_id, r.listed_attach_id, target, token)
            )
    return changes, blocked, len(refused)


def _published_lines(
    conn: Connection, changes: list[_Change], *, lock: bool = True
) -> dict[uuid.UUID, tuple[list[str], str]]:
    """Freeze current contributors for both sides of every affected published page. ``lock`` False (an ingest's
    reconcile): read, never lock, a page row, so that no stage commit waits on, or fails at, a page in regeneration."""
    from km.synth.project import written_as
    from km.synth.render import written_as_line

    ids = {e for c in changes if c.moves for e in (c.old_owner, c.new_owner) if e is not None}
    if not ids:
        return {}
    rows = conn.execute(
        text(
            "SELECT p.entity_id, r.contributing_claim_ids FROM km.pages p"
            " JOIN km.page_revisions r ON r.page_id=p.page_id AND r.rev=p.current_rev"
            " WHERE p.kind='entity' AND p.current_rev>0 AND p.entity_id=ANY(CAST(:ids AS uuid[]))"
            " ORDER BY p.entity_id" + (" FOR UPDATE OF p NOWAIT" if lock else "")
        ),
        {"ids": sorted(ids)},
    ).all()
    return {e: (cids, written_as_line(written_as(conn, e, cids))) for e, cids in rows}


def sweep(
    conn: Connection,
    *,
    levers: GraphLevers,
    apply: bool = False,
    expect: int | None = None,
    undo: int | None = None,
    actor: str = "",
) -> dict[str, int]:
    """Reconcile listed rows. A transfer is one changed row, not two operations; ``adopt`` counts the rows that keep
    their subject and only get a token (or, undone, lose it). Run the preview again after an apply that adopted: a name
    held in one language only through such a listing has lost that holder. An undo is not the exact former state: a row
    the sweep released or moved goes back only where the rule allows it now, else it stays (``blocked``)."""
    require_enabled(graph=levers)
    if apply != (expect is not None) or (undo is not None and apply):
        raise ValueError("use --apply with --expect, or --undo alone")
    writing = apply or undo is not None
    if writing:
        if not actor.strip():
            raise ValueError("a named actor is required")
        conn.execute(
            text(
                "LOCK TABLE km.entity_mentions, km.entity_aliases, km.entities,"
                " km.entity_distinct, km.link_decisions IN SHARE ROW EXCLUSIVE MODE NOWAIT"
            )
        )
    changes, blocked, type_refused = _plan(conn, levers, undo)
    count = len(changes)
    result = {
        "mentions": count,
        "type_refused": type_refused,
        **_counts(changes),
        "adopt": sum(not c.moves for c in changes),
    }
    if undo is not None:
        result["blocked"] = blocked
    if not writing:
        return result
    if apply and count != expect:
        raise ValueError(f"listed mention count changed: expected {expect}, found {count}")
    from km.synth.project import written_as
    from km.synth.regen_pages import enqueue_forced_entity_pages
    from km.synth.render import written_as_line

    payload = [asdict(c) for c in changes]
    with conn.begin_nested():
        before = _published_lines(conn, changes)
        audit = conn.execute(
            text(
                "INSERT INTO km.audit_log(actor,action,ref) VALUES (:a,:x,CAST(:r AS jsonb)) RETURNING id"
            ),
            {
                "a": actor,
                "x": _SWEEP if apply else "entity.listed_sweep_undo",
                "r": json.dumps({**result, "undo": undo, "changes": payload}, default=str),
            },
        ).scalar_one()
        written = conn.execute(
            _WRITE, {"batch": audit if apply else None, "changes": json.dumps(payload, default=str)}
        )
        if written.rowcount != count:
            raise ValueError("listed mention ownership changed during sweep")
        # A normal job would skip the unchanged claim-set hash. Invalidate
        # only a real rendering change; repeated forms and hidden facts need none.
        changed = [
            e
            for e, (cids, line) in before.items()
            if written_as_line(written_as(conn, e, cids)) != line
        ]
        queued = enqueue_forced_entity_pages(conn, changed)
        # OI-1299 (REVIEW-OPUS-r1 m1): an applied sweep pays what every ingest's reconcile left owed
        cleared = conn.execute(_OWED_CLEAR).rowcount if apply else 0
    return {**result, "audit_id": audit, "regen_queued": queued, "owed_cleared": cleared}


# ------------------------------------------------------------------------- every ingest (OI-1299), every act (OI-1349)

#: the key-lock buckets: a key's lock is its bucket's, so one commit holds at most this many key locks, whatever the size
#: of its document (each is a slot of the shared lock table, max_locks_per_transaction x max_connections); two keys in
#: one bucket only take turns
KEY_LOCK_BUCKETS = 256
#: the keys the given rows hold, by an alias row or by a mention alone (a name two languages share has one alias row, in
#: one of them), and those of the listings they were given
_ROW_KEYS = text(
    "SELECT language, name_key FROM km.entity_aliases WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
    " AND name_key IS NOT NULL AND name_key <> ''"
    " UNION SELECT language, name_key FROM km.entity_mentions WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
    " AND name_key <> ''"
)
_TRY_LOCK = text("SELECT pg_try_advisory_xact_lock(hashtext(:e))")
#: what is owed a sweep, read by `km adjudicate link status`: the documents whose last reconcile left work to one
#: (sweep_owed), the acts since the last applied sweep that did, and 1 for a rebuild since then
OWED_COUNT = text(
    "WITH since AS (SELECT COALESCE(max(id), 0) AS id FROM km.audit_log WHERE action = 'entity.listed_sweep')"
    " SELECT (SELECT count(*) FROM km.documents WHERE meta -> 'subjects' -> 'listed' ->> 'sweep_owed' = '1')"
    " + (SELECT count(*) FROM km.audit_log a, since WHERE a.id > since.id AND a.action = 'entity.listed_owed')"
    " + (SELECT count(*) FROM (SELECT 1 FROM km.audit_log a, since WHERE a.id > since.id"
    " AND a.action = 'graph.replay' LIMIT 1) r)"
)
_OWED_CLEAR = text(
    "UPDATE km.documents SET meta = jsonb_set(meta, '{subjects,listed,sweep_owed}', '0')"
    " WHERE meta -> 'subjects' -> 'listed' ->> 'sweep_owed' = '1'"
)
#: how long one reconcile keeps trying the M31 locks another transaction holds (a page regen's commit holds its
#: subject's for a moment): a try never waits, so trying again cannot deadlock; past it, one try each
TRY_LOCK_SECONDS = 2.0
_TRY_PAUSE = 0.05


def _try(conn: Connection, e: uuid.UUID, deadline: float) -> bool:
    while True:
        if conn.execute(_TRY_LOCK, {"e": str(e)}).scalar_one():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(_TRY_PAUSE)


def _bucket(key: NameKey) -> int:
    return zlib.crc32(f"{key[0]}\x1f{key[1]}".encode()) % KEY_LOCK_BUCKETS


def keys_of(conn: Connection, rows: Iterable[object]) -> set[NameKey]:
    """The keys of ``rows`` (:data:`_ROW_KEYS`)."""
    ids = sorted({str(e) for e in rows})
    if not ids:
        return set()
    return {(r.language, r.name_key) for r in conn.execute(_ROW_KEYS, {"ids": ids})}


def _document_keys(conn: Connection, doc_id: uuid.UUID, rows: Iterable[uuid.UUID]) -> list[NameKey]:
    """The document's mention keys (every source) and the keys of ``rows``."""
    own = {(r.language, r.name_key) for r in conn.execute(_DOC_KEYS, {"d": doc_id})}
    return sorted(own | keys_of(conn, rows))


def _params(keys: Iterable[NameKey], doc_id: uuid.UUID | None) -> dict[str, list[Any]]:
    """The keys, and with the label of a part of a text the ONE document it is read in: ``doc_id``, an ingest's (None:
    every document). The statement still passes over the key's index entries of other documents, but returns none of
    their rows, so an ingest neither locks nor changes another document's "Table 1"."""
    ks = sorted(set(keys))
    return {
        "langs": [k[0] for k in ks],
        "keys": [k[1] for k in ks],
        "docs": [doc_id if is_part_label(k[1]) else None for k in ks],
    }


def _rows(
    conn: Connection, sql: Any, keys: Iterable[NameKey], doc_id: uuid.UUID | None
) -> list[Any]:
    p = _params(keys, doc_id)
    return list(conn.execute(sql, p).all()) if p["keys"] else []


def _waiting_keys(
    conn: Connection, keys: Iterable[NameKey], doc_id: uuid.UUID | None
) -> set[NameKey]:
    p = _params(keys, doc_id)
    if not p["keys"]:
        return set()
    return {(r.language, r.name_key) for r in conn.execute(_WAITING_KEYS, p)}


def _on(levers: GraphLevers) -> bool:
    from km.graph.rebuild.session import current

    return levers.enabled and current() is None


def _owners(rows: Iterable[Any]) -> set[uuid.UUID]:
    """The rows that hold a tokened listing now: a release or transfer writes a row a merge of theirs would move."""
    return {r.entity_id for r in rows if r.entity_id is not None}


def _first_read(
    conn: Connection, keys: list[NameKey], levers: GraphLevers, doc_id: uuid.UUID | None
) -> tuple[list[NameKey], set[uuid.UUID]]:
    """Of ``keys``, those the rule may act on: a key with a tokened listing, or with a waiting listing and a live holder
    (a waiting listing of a key nobody holds stays as it is, whoever comes); and the rows the write would go to now."""
    tokened: dict[NameKey, list[Any]] = defaultdict(list)
    for r in _rows(conn, _TOKENED_ROWS, keys, doc_id):
        tokened[(r.language, r.name_key)].append(r)
    wanted: list[NameKey] = []
    writes: set[uuid.UUID] = set()
    for key in sorted({*tokened, *_waiting_keys(conn, keys, doc_id)}):
        if doc_id is not None and is_part_label(key[1]):
            holders = list(_inside(conn, {key: {doc_id}}, levers).values())
        else:
            holders = identity.holders_of(conn, key, levers=levers)
        if holders or tokened[key]:
            wanted.append(key)
            writes |= _owners(tokened[key])
            if len(holders) == 1:
                writes.add(holders[0])
    return wanted, writes


def document_targets(
    conn: Connection,
    doc_id: uuid.UUID,
    *,
    levers: GraphLevers,
    rows: Iterable[uuid.UUID] = (),
) -> tuple[uuid.UUID, ...]:
    """READ ONLY (a stage's prepare): the rows :func:`reconcile_document` would write to now (a key's only holder, a
    tokened listing's holder), so that its commit takes their M31 locks in its ONE sorted pass with the rest."""
    if not _on(levers):
        return ()
    _wanted, writes = _first_read(conn, _document_keys(conn, doc_id, rows), levers, doc_id)
    return tuple(sorted(writes, key=str))


def reconcile_document(
    conn: Connection,
    doc_id: uuid.UUID,
    *,
    levers: GraphLevers,
    actor: str,
    rows: Iterable[uuid.UUID] = (),
    keys: Iterable[NameKey] = (),
) -> dict[str, int]:
    """THE ATTACH OF EVERY INGEST (OI-1299): :func:`_reconcile` over the keys of ``doc_id``'s mentions, those of ``rows``
    (the commit's rows, merge survivors included) and ``keys``, its counts in documents.meta.subjects.listed."""
    if not _on(levers):
        return dict(_NONE)
    # its own row, which record_counts writes at the end: waited for before any key lock (:func:`_reconcile`, LOCKS)
    conn.execute(
        text("SELECT 1 FROM km.documents WHERE doc_id = :d FOR NO KEY UPDATE"), {"d": doc_id}
    )
    every = sorted({*_document_keys(conn, doc_id, rows), *keys})
    counts = _reconcile(conn, every, levers=levers, actor=actor, doc_id=doc_id)
    identity.record_counts(conn, doc_id, "listed", counts)
    return counts


def reconcile_rows(
    conn: Connection,
    rows: Iterable[object],
    *,
    actor: str,
    levers: GraphLevers | None = None,
    keys: Iterable[NameKey] = (),
) -> dict[str, int]:
    """THE SAME AFTER AN ACT OUTSIDE AN INGEST that gave ``rows`` a name or took one from them (the module text): ONCE a
    transaction, after its last entity lock (:func:`_reconcile`, LOCKS). ``keys``: names they no longer hold (a retired row's
    alias rows are gone). ``levers``: the caller's; the process's where it has none. Work left to a sweep (a busy holder)
    is an 'entity.listed_owed' audit row."""
    if levers is None:
        from km.common.config import load_config
        from km.graph.contract.levers import graph_levers

        levers = graph_levers(load_config().toml)
    if not _on(levers):
        return dict(_NONE)
    counts = _reconcile(
        conn, sorted(keys_of(conn, rows) | set(keys)), levers=levers, actor=actor, doc_id=None
    )
    if counts["sweep_owed"]:
        conn.execute(
            text("INSERT INTO km.audit_log(actor,action,ref) VALUES (:a,:x,CAST(:r AS jsonb))"),
            {"a": actor, "x": _OWED, "r": json.dumps(counts)},
        )
    return counts


def reconcile_touched(
    conn: Connection, touched: Touched, *, actor: str, levers: GraphLevers | None = None
) -> dict[str, int]:
    """:func:`reconcile_rows` over what the acts of one transaction collected; nothing collected, nothing read."""
    if not touched.rows and not touched.keys:
        return dict(_NONE)
    return reconcile_rows(conn, touched.rows, keys=touched.keys, actor=actor, levers=levers)


_NONE = {
    "keys": 0,
    "attach": 0,
    "release": 0,
    "type_refused": 0,
    "skipped_keys": 0,
    "skipped_rows": 0,
    "moved_meanwhile": 0,
    "sweep_owed": 0,
    "regen_queued": 0,
}


def _reconcile(
    conn: Connection,
    keys: list[NameKey],
    *,
    levers: GraphLevers,
    actor: str,
    doc_id: uuid.UUID | None,
) -> dict[str, int]:
    """The sweep's rule (sole live holder, type conflict, a person's record) over ``keys``. Attaches a waiting listing to
    its key's only live holder and gives back a tokened one whose key no longer has exactly that holder; a bound row
    without a token is never touched here (D-3127: somebody's choice, or the old attach's, which the sweep adopts).
    One audit row (``entity.listed_attach``) per commit that changes something; its id is the token; ``km graph
    attach-listed --undo ID`` undoes it. A page whose 'Written as' line changes gets a forced regeneration (D-3154).
    Idempotent: a second run changes nothing.

    LOCKS. The keys' locks first (their buckets, sorted), then a second read, then the M31 lock of every row the write
    goes to, TRIED (pg_try_advisory_xact_lock never waits and holds at once a lock this transaction holds; the link
    commit has taken them in its one sorted pass, :func:`document_targets`; a lock another transaction holds, such as a
    page regen's commit, is tried again for up to TRY_LOCK_SECONDS). The write waits for no mention row either (_WRITE),
    and an ingest has locked its document's row, which it writes last, before the first key lock (reconcile_document).
    So a transaction that holds a key lock waits for nothing but a later key lock, and none can deadlock on these locks,
    PROVIDED IT RUNS THIS ONCE, AFTER ITS LAST ENTITY LOCK: twice, and its second pass may ask for a bucket below one it
    holds. A transaction of several acts therefore collects (km.graph.contract.rows.Touched) and calls this at its end. A
    key whose only holder, or a tokened listing whose holder, stays busy is LEFT AS IT IS and counted (skipped_keys,
    skipped_rows): the next link commit that names the key reconciles it, or the sweep does; a
    skipped release can leave a listing on one of two namesakes until then (INV.04), so a non-zero count is the signal
    that a sweep is owed. A row that another transaction changed or holds is not changed (the write compares the pre-image
    and skips a locked row), not recorded, and counted (moved_meanwhile); a sweep is owed for it too."""
    counts = dict(_NONE)
    wanted, _writes = _first_read(conn, keys, levers, doc_id)
    if not wanted:
        return counts
    for bucket in sorted({_bucket(k) for k in wanted}):
        conn.execute(_KEY_LOCK, {"b": bucket})
    sole = _sole(conn, wanted, levers)
    labels = [k for k in wanted if is_part_label(k[1])]
    read = _rows(conn, _TOKENED_ROWS, wanted, doc_id)
    read += _rows(conn, _WAITING_ROWS, [*sole, *labels], doc_id)
    now = _Targets(sole, _inside(conn, _documents(read), levers))
    deadline = time.monotonic() + TRY_LOCK_SECONDS
    got = {e for e in sorted({*now.rows, *_owners(read)}, key=str) if _try(conn, e, deadline)}
    busy = now.rows - got
    skipped = {k for k, h in now.sole.items() if h in busy}
    skipped |= {k for (k, _d), h in now.inside.items() if h in busy}
    targets = now.without(busy)
    kept = [r for r in read if now.of(r) not in busy]
    rows_now = [r for r in kept if r.entity_id is None or r.entity_id in got]
    refused, allowed = _rule(conn, rows_now, targets)
    changes = [
        _Change(r.chunk_id, r.digest, r.entity_id, r.listed_attach_id, target)
        for r in rows_now
        if (target := _target_of(r, targets, refused, allowed)) != r.entity_id
    ]
    counts.update(
        keys=len(wanted),
        type_refused=len(refused),
        skipped_keys=len(skipped),
        skipped_rows=len(kept) - len(rows_now),
    )

    def owed(left: int) -> None:
        # a skipped release leaves a listing on one of two namesakes until a sweep (INV.04): readable in
        # documents.meta.subjects.listed.sweep_owed and `km adjudicate link status`, cleared by an applied sweep
        counts["sweep_owed"] = 1
        logger.warning(
            "listed reconcile: document %s left %d key(s) and %d listing(s) to a sweep (busy locks)",
            doc_id or "(none: an act)",
            counts["skipped_keys"],
            left,
        )

    if skipped or len(kept) > len(rows_now):
        owed(counts["skipped_rows"])
    if not changes:
        return counts
    from km.synth.project import written_as
    from km.synth.regen_pages import enqueue_forced_entity_pages
    from km.synth.render import written_as_line

    before = _published_lines(conn, changes, lock=False)
    # The token is the audit row's id, drawn first, so that the row is written once, after the write it records.
    audit = conn.execute(text("SELECT nextval('km.audit_log_id_seq')")).scalar_one()
    done = {
        (r.chunk_id, r.digest)
        for r in conn.execute(
            _WRITE,
            {"batch": audit, "changes": json.dumps([asdict(c) for c in changes], default=str)},
        )
    }
    made = [c for c in changes if (c.chunk_id, c.digest) in done]
    counts.update(
        **_counts(made),
        moved_meanwhile=len(changes) - len(made),
    )
    if len(made) < len(changes):
        owed(counts["skipped_rows"] + counts["moved_meanwhile"])
    if not made:
        return counts
    changed = [
        e
        for e, (cids, line) in before.items()
        if written_as_line(written_as(conn, e, cids)) != line
    ]
    counts["regen_queued"] = enqueue_forced_entity_pages(conn, changed)
    conn.execute(
        text("INSERT INTO km.audit_log(id,actor,action,ref) VALUES (:i,:a,:x,CAST(:r AS jsonb))"),
        {
            "i": audit,
            "a": actor,
            "x": _INGEST,
            "r": json.dumps(
                {
                    **({"doc_id": str(doc_id)} if doc_id is not None else {}),
                    "mentions": len(made),
                    **counts,
                    "changes": [asdict(c) for c in made],
                },
                default=str,
            ),
        },
    )
    return {**counts, "audit_id": audit}
