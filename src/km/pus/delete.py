"""PUS-T6.1: delete ONE personal document at once and for good, in the purge order
(docs/plans/session-142/pus/IMPLEMENTATION-PLAN.md section 11; CONTRACTS.md 3.3 and 4.5; DESIGN.md section 6.1;
owner rulings R-141b-5 "immediate hard delete" and R-141b-17 "personal deletes delete the tensions").

RE-BASED ON THE REMOVAL CORE (W11-DEL lane DEL-1; R-145-88 "mirrors, shares or reuses the personal store's delete";
W11-DEL r1 A45.6, I-4): the purge order below is now the registry's PERSONAL order (``km.removal.census``), each step
one per-table rule of ``km.removal.rules_personal`` run by ``km.removal.core.apply_rules``; the tensions and the pages,
which a K3 lane writes, run today's behaviour as an interim until that lane's rule is merged. What goes, the counts, the result and
the audit row are unchanged; so is the signature published in eval/reports/session-142/lanes/pus-del/
DELETE-SIGNATURE.txt: lane pus-api's routes (``DELETE /me/store/documents/{doc_id}``, the superseding upload commit,
the owner's supersession confirm) call :func:`delete_document` inside their own transaction, or
:func:`delete_document_now` for the plain route.

**The transaction is the caller's.** :func:`delete_document` runs on a personal-database connection inside a
transaction the caller began and scoped (``SET LOCAL km.store``); it refuses any other scope, and it never sets the
scope, commits, rolls back or touches a file. Files are removed by :meth:`DocumentDeleteResult.remove_files` only
after the caller's commit (DESIGN 6.2: database first, files second). A crash between the two leaves orphan files,
never a row that points at a missing file.

**What goes, in this order** (every statement names the store; row-level security applies as well under the app
role):

1. the per-store lock (:func:`lock_store`), the document row (``FOR UPDATE``), then the M31 entity locks of its claims;
2. the document's jobs (every status: the foreign key admits no other way), its operator holds and its LLM-usage rows;
3. (a) ``claim_sightings``, ``extraction_passes``; (b) ``chunk_extractions`` (no cascade from chunks);
4. (c) the document's claims; surviving claims that a deleted claim superseded lose that pointer (the owner's own
   supersession; the foreign key cannot point at a deleted row); ``entities.claim_count`` follows; the document's
   relations; then, after the passages and the row (step 8), clusters left empty are deleted and the others
   recomputed;
5. entities left with no claims are RETIRED: hard-deleted with their aliases, their entity page and its revisions,
   their clusters and their unfiled merge rows (R-147-79: personal stores keep their hard delete). The entities
   judged are those that lost a claim AND the endpoints of the document's deleted relations (the relate stage mints
   a claimless entity with an alias for an endpoint it cannot resolve: such an entity is evidenced by the relation
   alone). One is retired when it has no claim and no relation left, after the kept-set closure
   (``km.removal.rules_personal.retirement_set``): an entity that a kept entity points at (``parent_id`` or
   ``merged_into``) is kept, transitively, and a merged entity goes only with its survivor. There is no exemption
   for hand-seeded entities: ``km concepts seed`` writes the corpus database only;
6. (d) the tensions the deleted claims were poles of, and the tensions naming a retired entity, with their semantic
   verdicts (R-141b-17), and the verdicts that judged a deleted claim;
7. review items whose reference names any id that is gone (the document, a passage, a deleted claim, relation or
   tension, a retired entity), and the document's unfiled merge rows;
8. (e) ``chunk_kw_tv``, the chunks, ``doc_regions``, ``doc_links`` (either side), ``doc_flags``, the document's folder
   rows; a document that ``supersedes`` this one loses the pointer (it is reported as ``replaced_by``); (f) the row;
9. ``regen_pages`` jobs for the pages whose current revision cited a deleted claim and for every kept entity that lost
   a claim or a relation (an entity page renders its relations, which carry no claim id); both mirror counters
   RECOMPUTED (``chunk_count`` = the store's retrievable chunks, ``bytes_used`` = the sum of its document bytes;
   CONTRACTS 4.5); one ``pus.document.delete`` row in the store's own audit log (ids and numbers only).

Kept on purpose: answers, traces, conversations and saved answers (past answers keep their citations and render
"source deleted" or, when ``replaced_by`` is set, "source updated"); the upload record (its document pointer is set
to NULL by its foreign key); the folder. No log line, audit row or result field carries content: ids, counts and
numbers only.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from sqlalchemy import Connection, Engine, text

from km.pus import store_id as sid
from km.removal import census, core
from km.removal import files as removal_files
from km.removal.contract import Act, Policy
from km.removal.rules_personal import REGEN_LABEL, REGEN_PRIORITY, REPLACED_LABEL, RETIRED_LABEL
from km.synth.removal import GONE_LABEL

#: The namespace half of the per-store advisory lock (the store id is the other half).
STORE_LOCK_NAMESPACE: Final = "km.pus.store"
#: The personal audit action of one document delete.
AUDIT_ACTION: Final = "pus.document.delete"

_SHA256 = re.compile(r"[0-9a-f]{64}")

_LOCK_SQL = text("SELECT pg_advisory_xact_lock(hashtext(:ns), hashtext(:s))")
_ENTITY_LOCK_SQL = text("SELECT pg_advisory_xact_lock(hashtext(:e))")
_SCOPE_SQL = text("SELECT current_setting('km.store', true)")
_SET_SCOPE_SQL = text("SELECT set_config('km.store', :s, true)")

_DOC_SQL = text(
    "SELECT sha256, bytes FROM km.documents WHERE store_id = :s AND doc_id = :d FOR UPDATE"
)
_CLAIM_ENTITIES_SQL = text(
    "SELECT DISTINCT entity_id FROM km.claims WHERE store_id = :s AND doc_id = :d"
)
_AUDIT_SQL = text(
    "INSERT INTO km.audit_log (ts, actor, action, ref) VALUES (clock_timestamp(), :a, :ac, CAST(:r AS jsonb))"
)


def _checked_store(store_id: str) -> str:
    if not sid.is_store_id(store_id):
        raise ValueError("not a personal store id")
    return store_id


def lock_store(conn: Connection, store_id: str) -> None:
    """The per-store transaction lock: ``pg_advisory_xact_lock(hashtext('km.pus.store'), hashtext(<store id>))``.

    ONE lock for every writer that recomputes the store's byte usage: this delete, and the upload commit's quota
    check (lane pus-api), which takes it through this function. Held to the end of the caller's transaction."""
    conn.execute(_LOCK_SQL, {"ns": STORE_LOCK_NAMESPACE, "s": _checked_store(store_id)})


def _require_scope(conn: Connection, store_id: str) -> None:
    got = conn.execute(_SCOPE_SQL).scalar()
    if got != store_id:
        raise ValueError(
            "the transaction is not scoped to this store: the caller begins the transaction and sets"
            " km.store (SET LOCAL) to the store id before calling"
        )


@dataclass(frozen=True)
class DocumentDeleteResult:
    """What one delete did. Ids, counts and numbers only."""

    store_id: str
    doc_id: uuid.UUID
    deleted: bool
    freed_bytes: int = 0
    sha256: str | None = None
    counts: Mapping[str, int] = field(default_factory=dict)
    retired_entities: int = 0
    regen_jobs: int = 0
    replaced_by: tuple[uuid.UUID, ...] = ()

    def remove_files(self, root: Path) -> int:
        """Remove the document's copies under ``root`` — ONLY after the caller's commit. Idempotent."""
        if not self.deleted or self.sha256 is None:
            return 0
        return remove_document_files(root, self.store_id, self.sha256)


def delete_document(
    conn: Connection, store_id: str, doc_id: uuid.UUID, *, actor: str
) -> DocumentDeleteResult:
    """Delete one personal document inside the CALLER's scoped transaction (see the module docstring).

    Returns ``deleted=False`` and changes nothing when the store holds no such document (the route answers 404)."""
    store_id = _checked_store(store_id)
    _require_scope(conn, store_id)
    lock_store(conn, store_id)
    p = {"s": store_id, "d": doc_id}
    doc = conn.execute(_DOC_SQL, p).first()
    if doc is None:
        return DocumentDeleteResult(store_id=store_id, doc_id=doc_id, deleted=False)
    sha256, freed = str(doc[0]), int(doc[1] or 0)
    for e in sorted(conn.execute(_CLAIM_ENTITIES_SQL, p).scalars(), key=str):
        conn.execute(_ENTITY_LOCK_SQL, {"e": str(e)})

    scope = core.build_scope(
        conn,
        act=Act.REMOVAL,
        policy=Policy.PERSONAL,
        store=store_id,
        doc_ids=[doc_id],
        actor=actor,
    )
    run = core.apply_rules(conn, scope, census.plan(Policy.PERSONAL))

    counts = {k: v for k, v in run.total.counts.items() if k != REGEN_LABEL}
    regen = run.total.counts.get(REGEN_LABEL, 0)
    retired = len(run.total.ids.get(RETIRED_LABEL, ()))
    replaced_by = tuple(
        sorted((uuid.UUID(x) for x in run.total.ids.get(REPLACED_LABEL, ())), key=str)
    )
    ref = {
        "doc_id": str(doc_id),
        "replaced_by": [str(x) for x in replaced_by],
        "freed_bytes": freed,
        "retired_entities": retired,
        "regen_jobs": regen,
        "counts": counts,
        "ids": {GONE_LABEL: list(run.total.ids.get(GONE_LABEL, ()))},
    }
    conn.execute(_AUDIT_SQL, {"a": actor, "ac": AUDIT_ACTION, "r": json.dumps(ref, sort_keys=True)})
    return DocumentDeleteResult(
        store_id=store_id,
        doc_id=doc_id,
        deleted=True,
        freed_bytes=freed,
        sha256=sha256,
        counts=counts,
        retired_entities=retired,
        regen_jobs=regen,
        replaced_by=replaced_by,
    )


def _commit(conn: Connection) -> None:
    conn.commit()


def delete_document_now(
    engine: Engine, store_id: str, doc_id: uuid.UUID, *, actor: str, root: Path
) -> DocumentDeleteResult:
    """The plain route's one call: begin, scope, :func:`delete_document`, commit, THEN remove the files.

    Nothing is removed from disk unless the commit succeeded."""
    store_id = _checked_store(store_id)
    with engine.connect() as conn:
        conn.begin()
        try:
            conn.execute(_SET_SCOPE_SQL, {"s": store_id})
            result = delete_document(conn, store_id, doc_id, actor=actor)
            _commit(conn)
        except BaseException:
            conn.rollback()
            raise
    result.remove_files(root)
    return result


def remove_document_files(root: Path, store_id: str, sha256: str) -> int:
    """Remove the copies of the document ``sha256`` from the store's tree: ``raw/<sha[:2]>/<sha>.<ext>`` and every
    entry named ``<sha>`` or ``<sha>.…`` in a directory directly under ``derived/`` or in its ``<sha[:2]>/`` shard
    (the canonical text and its span map, the page images, the page text, a claim capture laid out as
    ``<dir>/<sha[:2]>/<sha>/<run>.jsonl``), and the atomic-write temp names ``.<sha>.…`` beside them. Returns the
    number of entries removed; 0 when nothing is left (idempotent). A store directory that is a symbolic link is
    refused; a link inside the tree is unlinked or skipped, never followed. The user's original file is never
    touched: it was never on this host (R-141b-5). (The walk's two helpers are the shared file step's:
    ``km.removal.files.named_entries`` / ``remove_entry``.)"""
    if not _SHA256.fullmatch(sha256):
        raise ValueError("not a sha256")
    store_root = Path(root) / sid.store_dir(store_id)
    if store_root.is_symlink():
        raise ValueError("the store's directory is a symbolic link; refusing to follow it")
    base = store_root.resolve()
    if not base.is_dir():
        return 0
    entries = removal_files.named_entries(base / "raw" / sha256[:2], sha256)
    derived = base / "derived"
    if derived.is_dir() and not derived.is_symlink():
        for d in sorted(derived.iterdir()):
            if d.is_symlink() or not d.is_dir():
                continue
            entries.extend(removal_files.named_entries(d, sha256))
            entries.extend(removal_files.named_entries(d / sha256[:2], sha256))
    return sum(1 for e in entries if removal_files.remove_entry(e, base))


__all__ = [
    "AUDIT_ACTION",
    "REGEN_PRIORITY",
    "STORE_LOCK_NAMESPACE",
    "DocumentDeleteResult",
    "delete_document",
    "delete_document_now",
    "lock_store",
    "remove_document_files",
]
