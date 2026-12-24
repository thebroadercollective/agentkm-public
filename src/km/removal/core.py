"""The removal core: ONE engine, two policies (PLAN-W11DEL r1 DEL-1; W11-DEL r1 A45.1 - A45.6, I-4; DK 1.9; R-145-87,
R-145-88, R-147-71 .. R-147-73; CD-3, CD-4).

:func:`build_scope` reads, under the caller's locks, what a document removal removes (ids only) into the immutable
:class:`~km.removal.contract.RemovalScope`; :func:`apply_rules` runs the policy's rules in the registry's ONE order
(``km.removal.census.plan``), each on the caller's connection, and sums what they report. Both policies use them:

* PERSONAL: ``km.pus.delete.delete_document`` (the published signature unchanged) runs them inside the caller's
  scoped transaction, with today's interim rules for the tables whose K3 rule is not merged;
* SHARED: :func:`remove_documents` is the admin's removal (ACT-R) of SEVERAL documents (A45.2): refused as a whole
  while ``[removal].enabled`` is off, while any shared rule is PENDING (P-2), while a lever the removal needs is off,
  over ``[removal].max_batch``, on a stale confirmation, or when the file roots fail the guard; otherwise ONE
  TRANSACTION A DOCUMENT (with the attachment children that go with it, CD-3), a per-document result, a lock timeout
  so that a document that cannot be locked fails alone, ONE audit row a removed document (ids and counts, A45.3), and
  the file step only after the commit (A45.1; the personal delete's order).

THE LOCKS OF ONE SHARED REMOVAL, in this order: intake's OWN lock on the sha256 of every document of the unit, sorted
(``km.ingest.intake.ingest_file`` takes exactly it, so a submission of the same file waits and then finds no row), and on
that of every attachment child the unit would KEEP (the removal of its other parent waits, and then takes it: N-3); the
document rows, then their jobs; the entities the scope judges, sorted, the scope being read AGAIN until every entity it
names is locked (a concurrent merge moves a fact or a relation to an entity the first read did not name). With them, before
the first write, the SUBJECT of every entity page that cites the scope (:func:`page_subjects`, REVIEW-L6 m-3 / m-4): a
page whose subject the scope does not name (a tension pole of another entity) is then neither regenerated nor published by
a person between the page rule's finder and the removal's commit, since both take that subject's lock first.

THE FILE STEP IS ITS OWN TRANSACTION, tied to the removal it serves: under the same sha lock it looks for a documents
row that holds the sha again (a re-submission, R-147-71) and then leaves the sha-keyed files to that row; and it writes
a second audit row, ``document.remove.files``. A ``document.remove`` row with no finishing row is a PENDING file step
(:func:`pending_file_steps`: a crash or an error after the commit); :func:`finish_file_steps` runs it again, and
:func:`remove_documents` calls that first.

THE FILE STEP RUNS ONLY WHERE ITS REMOVAL RAN (N-1). The removal's row is BOUND (``StepBinding``) to the database it ran
in, to its file roots and to its own transaction; the step reads the row again and compares each with what the server
and the caller say now. In a clone, a restored or renamed database, with other roots, or for a row with no binding it
REFUSES: no file is touched, no row is written, the step stays pending and :func:`file_step_report` (the health check's
read) says why. And a database that is not production's never removes in production's trees: there the roots must be
given, and lie elsewhere. NOT SEEN: a second cluster's database that is named ``km`` too, for a NEW removal it makes
with the default roots (the name is all that tells production from the rest there).

A document with a RUNNING job is refused (CD-4); its queued jobs go with it. A rule that raises fails its document
alone (P-6). Idempotent: a second, identical request finds nothing (A45.4). No model call, no exception class.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Final

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from km.common import gateway_ledger
from km.common.config import PRODUCTION_DB
from km.graph.contract.levers import RemovalLevers, graph_levers, removal_levers
from km.graph.contract.rows import Touched
from km.graph.subjects.listed import keys_of, reconcile_touched
from km.removal import census, files, preview
from km.removal.census import PlannedRule
from km.removal.contract import (
    AUDIT_ACTION_FILES,
    AUDIT_ACTION_REMOVE,
    Act,
    AuditRecord,
    BatchRefusal,
    BatchResult,
    DocumentResult,
    FileProblem,
    FileStep,
    FileStepStatus,
    FinishedFileStep,
    Outcome,
    PendingFileStep,
    Policy,
    RemovalScope,
    RuleResult,
    StepBinding,
    StepRefusal,
    make_scope,
    merge_results,
)
from km.removal.describe import described_by

#: SQLSTATE of a lock wait that hit ``lock_timeout`` (55P03, lock_not_available).
LOCK_NOT_AVAILABLE = "55P03"
#: Who finishes a file step no admin's request is behind.
FINISHER = "system:removal"
#: Re-reads before a unit or a scope that keeps changing under the locks fails its document (each re-read happens only
#: after a concurrent transaction committed a change to it).
_SETTLE_TRIES = 8


# =====================================================================================================================
# the scope and the rules (both policies)
# =====================================================================================================================


def build_scope(
    conn: Connection,
    *,
    act: Act,
    policy: Policy,
    store: str | None,
    doc_ids: Iterable[uuid.UUID],
    actor: str,
) -> RemovalScope:
    """Read what removing ``doc_ids`` removes, BEFORE the first write, under the caller's lock on the document rows.
    The ENTITIES it names are locked after a first read, so a SHARED caller reads it again under them
    (:func:`locked_scopes`). Every read names the store under PERSONAL.

    The lost entities are the facts' entities, both ends of every relation of the documents, and the entities of the
    documents' mentions (``km.entity_mentions``; P-3)."""
    docs = sorted(set(doc_ids), key=str)
    personal = policy is Policy.PERSONAL
    sf = " AND store_id = :s" if personal else ""
    p: dict[str, object] = {"docs": docs, "s": store}
    chunks = list(
        conn.execute(
            text("SELECT chunk_id FROM km.chunks WHERE doc_id = ANY(:docs)" + sf), p
        ).scalars()
    )
    p["chunks"] = chunks
    claims = conn.execute(
        text(
            "SELECT claim_id, entity_id, cluster_id FROM km.claims WHERE doc_id = ANY(:docs)" + sf
        ),
        p,
    ).all()
    rels = conn.execute(
        text(
            "SELECT relation_id, subj_id, obj_id FROM km.relations"
            " WHERE (doc_id = ANY(:docs) OR chunk_id = ANY(:chunks))" + sf
        ),
        p,
    ).all()
    claim_ids = [str(r[0]) for r in claims]
    lost: set[uuid.UUID] = {r[1] for r in claims if r[1] is not None}
    if chunks:
        lost.update(
            e
            for e in conn.execute(
                text(
                    "SELECT DISTINCT entity_id FROM km.entity_mentions WHERE chunk_id = ANY(:chunks)"
                    " AND entity_id IS NOT NULL" + sf
                ),
                p,
            ).scalars()
        )
    tensions = (
        list(
            conn.execute(
                text(
                    "SELECT tension_id FROM km.tensions WHERE pole_claims && CAST(:k AS text[])"
                    + sf
                ),
                {**p, "k": claim_ids},
            ).scalars()
        )
        if claim_ids
        else []
    )
    return make_scope(
        act=act,
        policy=policy,
        store=store,
        doc_ids=docs,
        chunk_ids=chunks,
        claim_ids=claim_ids,
        relations=[(r[0], r[1], r[2]) for r in rels],
        cluster_ids=[r[2] for r in claims if r[2] is not None],
        entity_ids=lost,
        tension_ids=tensions,
        actor=actor,
    )


def lock_entities(conn: Connection, entity_ids: Iterable[uuid.UUID]) -> None:
    """M31 advisory locks: every entity, in sorted text order, before the first write."""
    for e in sorted({str(x) for x in entity_ids}):
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:e))"), {"e": e})


#: K3 lane L6's page finder (CONTRACT-K3 3.7, a FROZEN name; PENDING until km.synth.removal imports). Imported where it is
#: used, never at module level (3.7: "a caller imports a pending name inside its lever's branch"): the shared removal that
#: calls it runs only with every shared rule live, the page rule of that module among them. ONE lookup: the preview's.
PAGE_FINDER: Final = preview.PAGE_FINDER

#: The subjects of the ENTITY pages among ``:pages`` (a topic page's lock subject is its concept, which is the entity of
#: the facts it cites: the scope's own, locked already).
_PAGE_SUBJECTS_SQL = text(
    "SELECT DISTINCT p.entity_id FROM km.pages p WHERE p.page_id = ANY(CAST(:pages AS uuid[]))"
    " AND p.kind = 'entity' AND p.entity_id IS NOT NULL"
)
#: The subjects of the entity pages whose FLAGGED revision (one a person may publish: POST /admin/review/{id}/publish takes
#: the subject's lock first) cites a removed fact or relation. The finder reads CURRENT revisions only. Both arms are
#: index-backed (migration 0086's two GIN indexes); a revision written before them names no relation, and the two ends of
#: every removed relation are the scope's own entities.
_FLAGGED_SUBJECTS_SQL = text(
    "SELECT DISTINCT p.entity_id FROM km.page_revisions r JOIN km.pages p ON p.page_id = r.page_id"
    " WHERE r.diff_flagged AND p.kind = 'entity' AND p.entity_id IS NOT NULL"
    " AND (r.contributing_claim_ids && CAST(:claims AS text[])"
    " OR r.contributing_relation_ids && CAST(:rels AS uuid[]))"
)


def _page_finder() -> Callable[..., Sequence[uuid.UUID]] | None:
    """The frozen finder, or None while its module is not merged (its rule is then PENDING and the shared removal refuses;
    only a test's own plan reaches here without it)."""
    return preview.page_finder()


def page_subjects(conn: Connection, scopes: Sequence[RemovalScope]) -> set[uuid.UUID]:
    """REVIEW-L6 m-3 / m-4 (AL-6.2 "at any moment", AL-6.5): the subjects of the entity pages that cite what ``scopes``
    remove, by their CURRENT revision (the page finder: the pages the page rule takes off) or by a FLAGGED one (a revision
    a person may publish). The core locks them with the scope's entities, before the first write: commit_regen and the
    publish route take a page subject's lock before they check what its revision cites, so neither can then put a page
    up that cites a row this removal deletes. Reads only; ids only."""
    claims = sorted({c for s in scopes for c in s.claim_ids})
    rels = sorted({r for s in scopes for r in s.relations}, key=lambda r: str(r[0]))
    clusters = sorted({c for s in scopes for c in s.cluster_ids}, key=str)
    # ... and the rows whose description one of these documents gave: their pages come off too (km.removal.describe)
    out: set[uuid.UUID] = set(described_by(conn, {d for s in scopes for d in s.doc_ids}))
    finder = _page_finder()
    if finder is not None and (claims or rels or clusters):
        pages = list(finder(conn, claim_ids=claims, relations=rels, cluster_ids=clusters))
        if pages:
            out.update(
                conn.execute(_PAGE_SUBJECTS_SQL, {"pages": [str(p) for p in pages]}).scalars()
            )
    if claims or rels:
        out.update(
            conn.execute(
                _FLAGGED_SUBJECTS_SQL,
                {"claims": claims, "rels": [str(r[0]) for r in rels]},
            ).scalars()
        )
    return out


def locked_scopes(
    conn: Connection, doc_ids: Sequence[uuid.UUID], *, act: Act, actor: str
) -> list[RemovalScope]:
    """The SHARED scope of each document of one unit, read while EVERY entity any of them names is locked, and the
    subject of every entity page that cites them (:func:`page_subjects`).

    A scope read before the locks may be stale: a merge that held them commits while this transaction waits, and its
    winner now owns the removed fact or relation. So: read, lock the entities not locked yet, read AGAIN, until a read
    names no new one; the last read is the one the rules get (km.claims.reextract's own rule, T10-DA-4)."""
    locked: set[uuid.UUID] = set()
    for _ in range(_SETTLE_TRIES):
        scopes = [
            build_scope(conn, act=act, policy=Policy.SHARED, store=None, doc_ids=[d], actor=actor)
            for d in doc_ids
        ]
        new = ({e for s in scopes for e in s.entity_ids} | page_subjects(conn, scopes)) - locked
        if not new:
            return scopes
        lock_entities(conn, new)
        locked |= new
    raise RuntimeError("the removal scope did not settle under its entity locks")


@dataclass(frozen=True)
class RuleRun:
    """What :func:`apply_rules` did: the sum, each rule's own result, and the rows skipped as pending."""

    total: RuleResult
    per_rule: tuple[tuple[str, RuleResult], ...]
    #: PERSONAL only: tables whose K3 rule is pending with no interim (nothing ran for them)
    skipped_pending: tuple[str, ...]


def apply_rules(conn: Connection, scope: RemovalScope, rules: Sequence[PlannedRule]) -> RuleRun:
    """Run ``rules`` (the policy's plan, in its order) on the caller's connection. A SHARED pending rule RAISES (the
    batch entry refuses before this point). A rule must return a :class:`RuleResult` (the contract's
    type: it refuses text when it is built, so what reaches the audit row is ids and counts)."""
    per: list[tuple[str, RuleResult]] = []
    skipped: list[str] = []
    for r in rules:
        fn = r.runnable()
        if fn is None:
            if scope.policy is Policy.SHARED:
                raise RuntimeError(f"a PENDING shared rule reached the run: {r.table}")
            skipped.append(r.table)
            continue
        got = fn(conn, scope)
        if not isinstance(got, RuleResult):
            raise TypeError(
                f"the rule of {r.table} returned {type(got).__name__}, not a RuleResult"
            )
        per.append((r.table, got))
    return RuleRun(
        total=merge_results("total", (res for _, res in per)),
        per_rule=tuple(per),
        skipped_pending=tuple(skipped),
    )


# =====================================================================================================================
# the shared removal (ACT-R; ACT-V's old version through DEL-5)
# =====================================================================================================================


def _audit(
    conn: Connection, actor: str, action: str, ref: Mapping[str, object], at: datetime | None = None
) -> tuple[int, int]:
    """Write one audit row: ``(id, xmin)``. ``at``: its time (default: the transaction's start)."""
    row = conn.execute(
        text(
            "INSERT INTO km.audit_log (ts, actor, action, ref)"
            " VALUES (COALESCE(CAST(:at AS timestamptz), now()), :a, :ac, CAST(:r AS jsonb))"
            " RETURNING id, xmin::text"
        ),
        {"at": at, "a": actor, "ac": action, "r": json.dumps(ref, sort_keys=True)},
    ).one()
    return int(row[0]), int(row[1])


def _reason(exc: BaseException) -> str:
    if isinstance(exc, DBAPIError):
        state = getattr(exc.orig, "sqlstate", None)
        if isinstance(state, str) and state:
            return f"sqlstate-{state}"
        return type(exc.orig).__name__ if exc.orig is not None else type(exc).__name__
    return type(exc).__name__


def _is_lock_timeout(exc: BaseException) -> bool:
    return isinstance(exc, DBAPIError) and getattr(exc.orig, "sqlstate", None) == LOCK_NOT_AVAILABLE


def _captures_outside(toml: Mapping[str, object], fr: files.FileRoots) -> str | None:
    """D-2014 F6, D-2133 REM-3: the writers of a document's TEXT outside its own trees are the file step's only while
    they write into the derived tree. One configured elsewhere would leave a removed document's capture behind: the
    removal refuses (fail closed) instead of skipping it silently. Three settings:

    * ``[extraction].claim_capture_dir`` other than ``<derived>/claimcapture`` (the code default);
    * ``[ocr].capture_cut_bodies_dir`` set at all (a rehearsal instrument: page bodies in a run's own directory;
      production keeps cut pages with ``[ocr].keep_cut_bodies``, inside ``<derived>/pages/<sha>/``);
    * the runaway captures' root (``KM_RUNAWAY_CAPTURE_DIR``, else the gateway ledger's parent: the resolution of the
      model client's ``_capture_root``) other than ``<derived>/runaway-capture``.

    The environment read is THIS process's: a worker started with another value is not seen (stated, not hidden)."""
    ext = toml.get("extraction")
    cap = ext.get("claim_capture_dir") if isinstance(ext, Mapping) else None
    if cap is not None and (
        not isinstance(cap, str) or Path(cap).resolve() != fr.derived / "claimcapture"
    ):
        return "claim_capture_dir_outside_derived"
    ocr = toml.get("ocr")
    if isinstance(ocr, Mapping) and ocr.get("capture_cut_bodies_dir"):
        return "capture_cut_bodies_dir_set"
    explicit = os.environ.get("KM_RUNAWAY_CAPTURE_DIR")
    root: Path | None = Path(explicit) if explicit else None
    if root is None and gateway_ledger.enabled():
        ledger = gateway_ledger.ledger_dir()
        if not gateway_ledger.refuses_default_root(ledger):
            root = ledger.parent / files.RUNAWAY_TREE
    if root is not None and root.resolve() != fr.derived / files.RUNAWAY_TREE:
        return "runaway_capture_dir_outside_derived"
    return None


def _levers_missing(toml: Mapping[str, object], levers: RemovalLevers) -> tuple[str, ...]:
    """The levers a shared removal needs beside ``[removal].enabled`` that are off: without them the facts would go
    while a page citing them stays published (R-147-77) and a subject left with no evidence stays live (R-147-79)."""
    off: list[str] = []
    if not graph_levers(toml).pages_withdraw_on_nonpublish:
        off.append("graph.pages.withdraw_on_nonpublish")
    if not levers.retire_unevidenced:
        off.append("removal.retire_unevidenced")
    return tuple(off)


def _plan_problems(plan: Sequence[PlannedRule]) -> tuple[str, ...]:
    """What keeps ``plan`` from being the registry's whole SHARED plan in its order: pending tables, and tables a
    caller's plan leaves out, adds or orders otherwise (a partial plan would silently skip tables)."""
    want = [p.table for p in census.plan(Policy.SHARED)]
    got = [p.table for p in plan]
    bad = {p.table for p in plan if p.pending} | (set(want) ^ set(got))
    if not bad and got != want:
        bad = {a for a, b in zip(got, want, strict=False) if a != b} or set(got)
    return tuple(sorted(bad))


# ---------------------------------------------------------------------------------------------------------------------
# the file step: its own transaction, tied to the removal it serves
# ---------------------------------------------------------------------------------------------------------------------


def _lock_shas(conn: Connection, shas: Iterable[str]) -> None:
    """Intake's OWN content lock (``km.ingest.intake.ingest_file``), for every sha256, sorted."""
    for sha in sorted(set(shas)):
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:sha))"), {"sha": sha})


def _set_lock_timeout(conn: Connection, seconds: float) -> None:
    conn.execute(
        text("SELECT set_config('lock_timeout', :v, true)"), {"v": f"{int(seconds * 1000)}ms"}
    )


# WHERE A REMOVAL RAN (N-1). What tells a database from its copies, on this host: the NAME (a clone has another, and so
# has a renamed one), its OID (one a cluster: a database dropped and restored under its old name has a new one), the
# CLUSTER's identifier (another cluster's oids start over), its TIMELINE and its PORT (a physical copy of the whole
# cluster keeps name, oid and identifier: promoted it changes timeline, and beside its source it cannot have its port).
# None of them is stored in a table. What none of them sees, a dump loaded back into the SAME database, the row itself
# tells: its xmin is the loader's transaction, no longer the removal's. (VACUUM FREEZE and VACUUM FULL keep it: probed on 17.12.)
_IDENTITY_SQL = text(
    "SELECT d.datname AS name, d.oid::text AS oid,"
    " (SELECT system_identifier::text FROM pg_control_system()) AS cluster,"
    " CASE WHEN pg_is_in_recovery() THEN (SELECT timeline_id::text FROM pg_control_checkpoint())"
    " ELSE ('x' || substr(pg_walfile_name(pg_current_wal_lsn()), 1, 8))::bit(32)::int::text END AS timeline,"
    " current_setting('port') AS port"
    " FROM pg_database d WHERE d.datname = current_database()"
)
_XMIN_MOD = 2**32


def database_identity(conn: Connection) -> dict[str, str]:
    """What the server says this database is (see above). A part that is unknown is an empty string: a binding made
    of it is refused (``StepBinding``)."""
    row = conn.execute(_IDENTITY_SQL).mappings().one()
    return {str(k): str(v) if v is not None else "" for k, v in row.items()}


def _binding(conn: Connection, roots_digest: str) -> StepBinding:
    """The binding of the removal that runs in this transaction."""
    xid = conn.execute(text("SELECT pg_current_xact_id()::text")).scalar_one()
    return StepBinding(db=database_identity(conn), roots=roots_digest, xid=str(xid))


def _binding_refusal(
    ref: Mapping[str, object], xmin: int, here: Mapping[str, str], roots: files.FileRoots
) -> tuple[StepRefusal, tuple[str, ...]] | None:
    """Why the file step of a removal's audit row may not run here, with what differs; None when it may."""
    bound = StepBinding.from_ref(ref.get("bound"))
    if bound is None:
        return StepRefusal.UNBOUND, ()
    db = tuple(
        f"db.{k}"
        for k in sorted({*bound.db, *here})
        if not here.get(k) or bound.db.get(k) != here[k]
    )
    if db:
        return StepRefusal.OTHER_DATABASE, db
    if int(bound.xid) % _XMIN_MOD != xmin:
        return StepRefusal.COPIED_ROW, ("xid",)
    if bound.roots != roots.digest:
        return StepRefusal.OTHER_ROOTS, ("roots",)
    return None


#: 'abandoned' is a PERSON'S word on a step that is refused here (``km.removal.health.abandon_file_step``, D-2208 (1)):
#: its files stay, it waits no longer and never runs. Any other state leaves the step pending.
ABANDONED = "AbandonedStep"
_FINISHED_STATES = ("done", "resubmitted", "abandoned")
#: A scan: audit_log has no index for these two actions and this lane lands no migration (17 ms over 105,836 rows).
_PENDING_SQL = text(
    "SELECT a.id, a.ref ->> 'doc_id', a.ref ->> 'sha256' FROM km.audit_log a"
    " WHERE a.action = :remove AND a.ref ->> 'files' = 'after_commit'"
    " AND NOT (a.id::text IN (SELECT f.ref ->> 'remove_audit_id' FROM km.audit_log f"
    " WHERE f.action = :files AND f.ref ->> 'state' = ANY(:finished) AND f.ref ->> 'remove_audit_id' IS NOT NULL))"
    " ORDER BY a.id"
)
_REMOVAL_ROW_SQL = text(
    "SELECT ref, xmin::text FROM km.audit_log WHERE id = :i AND action = :remove"
    " AND ref ->> 'doc_id' = :d AND ref ->> 'sha256' = :sha"
)
_REPORT_SQL = text(
    "SELECT a.id, a.ref, a.xmin::text, floor(extract(epoch FROM now() - a.ts))::bigint,"
    " (SELECT f.ref FROM km.audit_log f WHERE f.action = :files"
    " AND f.ref ->> 'remove_audit_id' = a.id::text ORDER BY f.id DESC LIMIT 1)"
    " FROM km.audit_log a WHERE a.id = ANY(:ids) ORDER BY a.id"
)
_STEP_ROWS_SQL = text(
    "SELECT id, ref FROM km.audit_log WHERE action = :files AND ref ->> 'remove_audit_id' = :r ORDER BY id"
)


def pending_file_steps(conn: Connection) -> tuple[PendingFileStep, ...]:
    """Every committed removal whose file step is not finished, oldest first (read-only): the removed document's files
    may still be on disk. The next removal reads it; :func:`file_step_report` says more of each."""
    rows = conn.execute(
        _PENDING_SQL,
        {
            "remove": AUDIT_ACTION_REMOVE,
            "files": AUDIT_ACTION_FILES,
            "finished": list(_FINISHED_STATES),
        },
    ).all()
    return tuple(
        PendingFileStep(remove_audit_id=int(i), doc_id=uuid.UUID(str(d)), sha256=str(sha))
        for i, d, sha in rows
    )


def _problems_of(ref: Mapping[str, object]) -> tuple[FileProblem, ...]:
    """The files a failure's audit row names (a part that is not a problem record is left out)."""
    rows = ref.get("problems")
    out: list[FileProblem] = []
    for r in rows if isinstance(rows, list) else []:
        try:
            doc = r.get("doc_id")
            out.append(
                FileProblem(
                    path=str(r["path"]),
                    error=str(r["error"]),
                    doc_id=uuid.UUID(str(doc)) if doc else None,
                )
            )
        except (AttributeError, KeyError, ValueError):
            continue
    return tuple(out)


def file_step_report(conn: Connection, roots: files.FileRoots) -> tuple[FileStepStatus, ...]:
    """THE HEALTH CHECK'S READ (DEL-5; ruling (c)): every pending file step, oldest first: how long it waits, why it
    cannot run in THIS database with ``roots`` (``refusal``, ``differs``), and its last recorded failure with the files
    that failure names. Read-only; ids, paths of the two trees, ages and class names only. Empty: every removed
    document's files are dealt with."""
    waiting = {p.remove_audit_id: p for p in pending_file_steps(conn)}
    if not waiting:
        return ()
    here = database_identity(conn)
    out: list[FileStepStatus] = []
    for i, ref, xmin, age, last in conn.execute(
        _REPORT_SQL, {"files": AUDIT_ACTION_FILES, "ids": sorted(waiting)}
    ).all():
        why = _binding_refusal(ref, int(xmin), here, roots)
        failed = last if isinstance(last, Mapping) and last.get("state") == "error" else {}
        named = _problems_of(failed)
        count = failed.get("problem_count")
        out.append(
            FileStepStatus(
                pending=waiting[int(i)],
                waiting_s=max(0, int(age)),
                refusal=why[0] if why else None,
                differs=why[1] if why else (),
                last_error=str(failed["error"]) if failed.get("error") else None,
                problems=named,
                problem_count=count if isinstance(count, int) else len(named),
            )
        )
    return tuple(out)


def _still_connected(conn: Connection) -> bool:
    """Whether ``conn``'s open transaction, and so every lock it took, has lived until now."""
    try:
        conn.execute(text("SELECT 1"))
    except SQLAlchemyError:  # the lost connection, and every later use of it
        return False
    return True


def _step_of(audit_id: int, ref: Mapping[str, object]) -> FileStep:
    """The step a finishing audit row records. An abandoned one removed nothing and says so (``ABANDONED``)."""
    removed = ref.get("removed")
    return FileStep(
        removed={str(k): int(v) for k, v in removed.items()}
        if isinstance(removed, Mapping)
        else {},
        error=ABANDONED if ref.get("state") == "abandoned" else None,
        resubmitted=ref.get("state") == "resubmitted",
        raw_missing=ref.get("raw_missing") is True,
        audit_id=audit_id,
    )


def _file_step(
    engine: Engine,
    pending: PendingFileStep,
    fr: files.FileRoots,
    tree_census: files.DerivedCensus,
    *,
    actor: str,
    lock_timeout_s: float,
) -> FileStep:
    """Run ONE removed document's file step in its own transaction; never raises (an error is a class name, and the
    step stays pending). It runs only where its removal ran (:class:`StepRefusal` otherwise: no file touched, no row
    written). Under the sha lock: another process may have finished it (its row is returned); a documents
    row that holds the sha again owns the sha-keyed files; the audit row is written after the files went, so a crash
    between leaves the step pending and its re-run finds nothing left to remove."""
    try:
        with engine.connect() as conn:
            conn.begin()
            _set_lock_timeout(conn, lock_timeout_s)
            _lock_shas(conn, [pending.sha256])
            removal = conn.execute(
                _REMOVAL_ROW_SQL,
                {
                    "i": pending.remove_audit_id,
                    "remove": AUDIT_ACTION_REMOVE,
                    "d": str(pending.doc_id),
                    "sha": pending.sha256,
                },
            ).first()
            if removal is None:
                return FileStep(error=StepRefusal.NO_ROW.value)
            why = _binding_refusal(removal[0], int(removal[1]), database_identity(conn), fr)
            if why is not None:
                return FileStep(error=why[0].value)
            rows = conn.execute(
                _STEP_ROWS_SQL, {"files": AUDIT_ACTION_FILES, "r": str(pending.remove_audit_id)}
            ).all()
            for row_id, was in rows:
                if was.get("state") in _FINISHED_STATES:
                    return _step_of(int(row_id), was)
            held = (
                conn.execute(
                    text("SELECT 1 FROM km.documents WHERE sha256 = :sha"), {"sha": pending.sha256}
                ).first()
                is not None
            )
            try:
                step = files.remove_document_files(
                    fr,
                    pending.sha256,
                    tree_census,
                    doc_id=pending.doc_id,
                    lock_held=lambda: _still_connected(conn),
                    keep_sha_entries=held,
                )
            except Exception as exc:
                step = FileStep(error=type(exc).__name__, resubmitted=held)
            ref: dict[str, object] = {
                "doc_id": str(pending.doc_id),
                "sha256": pending.sha256,
                "remove_audit_id": pending.remove_audit_id,
                "state": "error" if step.error else "resubmitted" if held else "done",
                "removed": dict(step.removed),
            }
            if step.error is not None:
                ref["error"] = step.error
            if step.problems:
                ref["problems"] = [p.ref() for p in step.problems]
                ref["problem_count"] = step.problem_count
            if step.raw_missing:
                ref["raw_missing"] = True
            if step.error == files.LOCK_LOST:
                return step  # this connection can write nothing any more: the step stays pending
            if step.error is not None and not step.removed and rows and rows[-1][1] == ref:
                return step  # the same failure again: one row says it
            audit_id, _ = _audit(conn, actor, AUDIT_ACTION_FILES, ref)
            conn.commit()
            return replace(step, audit_id=audit_id) if step.finished else step
    except Exception as exc:
        return FileStep(error=_reason(exc))


def _file_setup(
    engine: Engine, toml: Mapping[str, object], roots: files.FileRoots | None
) -> tuple[files.FileRoots, files.DerivedCensus] | BatchResult:
    """The guarded roots and the derived census, or the whole-request refusal they give. Off production the roots must
    be given and lie outside production's trees (N-1): km.toml's ``[paths]`` are production's whatever DSN is set."""
    with engine.connect() as conn:
        production = database_identity(conn)["name"] == PRODUCTION_DB
    if roots is None and not production:
        return BatchResult(
            refused=BatchRefusal.FILE_ROOTS, refused_detail=("default_roots_off_production",)
        )
    try:
        fr = roots if roots is not None else files.FileRoots.from_toml(toml)
        fr = files.FileRoots.checked(fr.raw, fr.derived, fr.intake)
    except ValueError:
        return BatchResult(refused=BatchRefusal.FILE_ROOTS)
    if fr.production and not production:
        return BatchResult(
            refused=BatchRefusal.FILE_ROOTS, refused_detail=("production_roots_off_production",)
        )
    outside = _captures_outside(toml, fr)
    if outside:
        return BatchResult(refused=BatchRefusal.FILE_ROOTS, refused_detail=(outside,))
    tree_census = files.derived_census(fr)
    if tree_census.unclassified:
        return BatchResult(
            refused=BatchRefusal.DERIVED_TREE_UNCLASSIFIED, refused_detail=tree_census.unclassified
        )
    return fr, tree_census


def finish_file_steps(
    engine: Engine,
    roots: files.FileRoots | None,
    toml: Mapping[str, object],
    *,
    actor: str = FINISHER,
) -> BatchResult:
    """Run every PENDING file step again (``earlier_file_steps`` of the result; refused like a removal when the roots
    fail the guard). It completes removals that are already committed, so it is not gated by ``[removal].enabled``:
    turning the lever off after a crash must not keep a removed document's copies on disk. Idempotent.

    On a CLONE the audit rows are the source's: each such step is refused (:class:`StepRefusal`) and reported, and the
    call itself is refused there without file roots of its own."""
    setup = _file_setup(engine, toml, roots)
    if isinstance(setup, BatchResult):
        return setup
    fr, tree_census = setup
    levers = removal_levers(toml)
    return BatchResult(
        earlier_file_steps=_finish(
            engine, fr, tree_census, actor=actor, lock_timeout_s=levers.lock_timeout_s
        )
    )


def _finish(
    engine: Engine,
    fr: files.FileRoots,
    tree_census: files.DerivedCensus,
    *,
    actor: str,
    lock_timeout_s: float,
) -> tuple[FinishedFileStep, ...]:
    with engine.connect() as conn:
        waiting = pending_file_steps(conn)
    return tuple(
        FinishedFileStep(
            pending=p,
            step=_file_step(engine, p, fr, tree_census, actor=actor, lock_timeout_s=lock_timeout_s),
        )
        for p in waiting
    )


@dataclass(frozen=True)
class _Removed:
    doc_id: uuid.UUID
    sha256: str
    result: RuleResult
    audit_id: int
    parent: uuid.UUID | None


# The removal's own savepoint, by name. SQLAlchemy's begin_nested() is not used: its rollback() leaves the savepoint open,
# and whatever is written next belongs to a subtransaction, the audit row included (its xmin must be the removal's).
# RELEASE ends it and every savepoint opened inside it, a rule's own ones too.
_SAVEPOINT = text("SAVEPOINT km_removal")
_ROLLBACK_TO = text("ROLLBACK TO SAVEPOINT km_removal")
_RELEASE = text("RELEASE SAVEPOINT km_removal")


def _lock_unit(conn: Connection, doc_id: uuid.UUID) -> dict[uuid.UUID, str] | None:
    """CD-3's unit of one requested document, LOCKED: ``{doc_id: sha256}``, children first, the requested document
    last; ``None`` when there is no such document.

    The unit is read, its sha locks taken (before any row lock: intake takes them in that order), its rows locked, and
    then it is read AGAIN: a child that another document came to link while this transaction waited stays, and a new
    child is seen. When the second read differs, every lock is given back (the savepoint) and the round starts over,
    so no sha lock is ever asked for while a row is held.

    The sha of a child that STAYS is locked too (N-3): two removals at once of its two parents would each keep it for
    the other; so the second waits for the first to commit, reads again, and takes it."""
    for _ in range(_SETTLE_TRIES):
        conn.execute(_SAVEPOINT)
        unit = preview.attachment_unit(conn, doc_id)
        kids = preview.attachment_children(conn, unit)
        seen = {
            r[0]: str(r[1])
            for r in conn.execute(
                text("SELECT doc_id, sha256 FROM km.documents WHERE doc_id = ANY(:u)"),
                {"u": sorted({*unit, *kids}, key=str)},
            ).all()
        }
        _lock_shas(conn, seen.values())
        shas = {
            r[0]: str(r[1])
            for r in conn.execute(
                text(
                    "SELECT doc_id, sha256 FROM km.documents WHERE doc_id = ANY(:u) ORDER BY doc_id FOR UPDATE"
                ),
                {"u": list(unit)},
            ).all()
        }
        if doc_id not in shas:
            conn.execute(_ROLLBACK_TO)
            conn.execute(_RELEASE)
            return None
        if (
            preview.attachment_unit(conn, doc_id) == unit
            and preview.attachment_children(conn, unit) == kids
            and shas == {d: seen[d] for d in unit if d in seen}
        ):
            conn.execute(_RELEASE)
            return {d: shas[d] for d in unit if d in shas}
        conn.execute(_ROLLBACK_TO)
        conn.execute(_RELEASE)
    raise RuntimeError("the document's attachment unit did not settle under its locks")


def _remove_unit(
    conn: Connection,
    doc_id: uuid.UUID,
    *,
    act: Act,
    actor: str,
    rules: Sequence[PlannedRule],
    lock_timeout_s: float,
    roots_digest: str,
    confirmed: preview.ConfirmedSet | None = None,
) -> tuple[Outcome, list[_Removed]]:
    """One requested document and the attachment children going with it, in the caller's transaction.

    ``confirmed`` (OI-1260; None when the request carried no confirmation): what the admin confirmed, read before the
    first lock. The unit as it stands UNDER its locks must lie inside it (:meth:`~km.removal.preview.ConfirmedSet.admits`:
    no document outside the confirmed union, every passage count as confirmed), else CHANGED_SINCE_CONFIRMED and
    nothing of it changes. The unit cannot grow after :func:`_lock_unit`: it holds the rows of the unit and the sha of
    every child the unit keeps (N-3), so another removal that would leave a child to it waits for this one."""
    _set_lock_timeout(conn, lock_timeout_s)
    shas = _lock_unit(conn, doc_id)
    if shas is None:
        return Outcome.NOT_FOUND, []
    unit = list(shas)
    statuses = (
        conn.execute(
            text("SELECT status FROM km.jobs WHERE doc_id = ANY(:u) ORDER BY job_id FOR UPDATE"),
            {"u": unit},
        )
        .scalars()
        .all()
    )
    if "running" in statuses:
        return Outcome.BUSY, []
    if confirmed is not None and not confirmed.admits(preview.unit_passages(conn, unit)):
        return Outcome.CHANGED_SINCE_CONFIRMED, []
    removed: list[_Removed] = []
    bound = _binding(conn, roots_digest)
    ran: list[tuple[uuid.UUID, RemovalScope, RuleRun]] = []
    # OI-1349: the names whose holders the unit's rules change; read before them too, since a row that stays may lose its
    # last mention in a language, and with it the name there
    touched = Touched()
    for d, read in zip(unit, locked_scopes(conn, unit, act=act, actor=actor), strict=True):
        scope = replace(read, touched=touched)
        touched.keys |= keys_of(conn, scope.entity_ids)
        # children first, the requested document last
        conn.execute(_SAVEPOINT)
        ran.append((d, scope, apply_rules(conn, scope, rules)))
        conn.execute(_RELEASE)
    # ONE reconcile of the listed-only mentions a transaction, after its last entity lock (km.graph.subjects.listed)
    reconcile_touched(conn, touched, actor=actor)
    # one time for the whole unit, after its last rule: a turn asked while it ran still saw the old pages
    at = conn.execute(text("SELECT clock_timestamp()")).scalar_one()
    for d, scope, run in ran:
        parent = doc_id if d != doc_id else None
        record = AuditRecord(
            actor=actor,
            doc_id=d,
            sha256=shas[d],
            act=act,
            counts=run.total.counts,
            ids=run.total.ids,
            parent=parent,
            files_pending=not scope.keeps_document_row,
            bound=bound,
        )
        audit_id, xmin = _audit(conn, record.actor, AUDIT_ACTION_REMOVE, record.ref(), at)
        if xmin != int(bound.xid) % _XMIN_MOD:  # its step could never run
            raise RuntimeError("the removal's audit row was not written by its own transaction")
        removed.append(_Removed(d, shas[d], run.total, audit_id, parent))
    return Outcome.REMOVED, removed


def remove_documents(
    engine: Engine,
    doc_ids: Sequence[uuid.UUID],
    *,
    actor: str,
    toml: Mapping[str, object],
    roots: files.FileRoots | None = None,
    confirm: preview.Confirmation | None = None,
    act: Act = Act.REMOVAL,
    rules: Sequence[PlannedRule] | None = None,
) -> BatchResult:
    """The shared removal of SEVERAL documents (A45.2), each in its own transaction (see the module docstring).

    ``toml`` is the km.toml mapping (``[removal]``, ``[paths]``, ``[graph.pages]``); ``roots`` defaults to its
    ``[paths]``, in the production database only; ``rules`` to the registry's SHARED plan (a caller may pass a resolved plan: the tests do, with their
    own rules for the K3 tables; one that is not the registry's whole plan is refused). ``confirm`` carries the counts
    the admin saw (A45.2).

    FOR THE ROUTE (DEL-6): ``confirm=None`` skips the confirmation, so the route must require it; and
    ``[removal].max_batch`` caps the REQUESTED ids, not the attachment children that go with them (the confirmation's
    document count includes those).

    It first finishes the file steps of earlier removals that are pending (:func:`finish_file_steps`): they come back
    in ``earlier_file_steps``, and a requested id that is already gone reports its own in ``files``."""
    if act is Act.REINGEST_IN_PLACE:
        raise ValueError("ACT-I is a rerun of a document that stays (DEL-4), not a removal")
    levers = removal_levers(toml)
    if not levers.enabled:
        return BatchResult(refused=BatchRefusal.DISABLED)
    ordered: list[uuid.UUID] = []
    for d in doc_ids:
        if d not in ordered:
            ordered.append(d)
    if not ordered:
        return BatchResult(refused=BatchRefusal.EMPTY)
    if len(ordered) > levers.max_batch:
        return BatchResult(
            refused=BatchRefusal.OVER_BATCH_CAP, refused_detail=(str(levers.max_batch),)
        )
    plan = tuple(rules) if rules is not None else census.plan(Policy.SHARED)
    problems = _plan_problems(plan)
    if problems:
        return BatchResult(refused=BatchRefusal.PENDING_RULES, refused_detail=problems)
    off = _levers_missing(toml, levers)
    if off:
        return BatchResult(refused=BatchRefusal.FLIP_ORDER, refused_detail=off)
    setup = _file_setup(engine, toml, roots)
    if isinstance(setup, BatchResult):
        return setup
    fr, tree_census = setup
    earlier = _finish(engine, fr, tree_census, actor=actor, lock_timeout_s=levers.lock_timeout_s)
    confirmed: preview.ConfirmedSet | None = None
    if confirm is not None:
        # OI-1260: the request as the store stands, ONCE, before any lock: its counts and digest against the admin's
        # (the digest only when he sent one), then each document's unit against it again under that document's locks
        with engine.connect() as conn, conn.begin():
            conn.execute(text("SET TRANSACTION READ ONLY"))
            confirmed = preview.confirmed_set(conn, ordered)
        if not confirm.holds(confirmed.confirmation):
            return BatchResult(refused=BatchRefusal.STALE_CONFIRMATION, earlier_file_steps=earlier)
    finished_now = {f.pending.doc_id: f for f in earlier}

    results: list[DocumentResult] = []
    done: set[uuid.UUID] = set()
    for d in ordered:
        if d in done:
            continue
        outcome: Outcome
        removed: list[_Removed] = []
        reason: str | None = None
        try:
            with engine.connect() as conn:
                conn.begin()
                outcome, removed = _remove_unit(
                    conn,
                    d,
                    act=act,
                    actor=actor,
                    rules=plan,
                    lock_timeout_s=levers.lock_timeout_s,
                    roots_digest=fr.digest,
                    confirmed=confirmed,
                )
                if outcome is Outcome.REMOVED:
                    conn.commit()
                else:
                    conn.rollback()
        except (
            Exception
        ) as exc:  # P-6: what fails (the connection included) fails this document alone
            removed = []
            if _is_lock_timeout(exc):
                outcome = Outcome.LOCK_TIMEOUT
            else:
                outcome, reason = Outcome.FAILED, _reason(exc)
        if not removed:
            was = finished_now.get(d) if outcome is Outcome.NOT_FOUND else None
            results.append(
                DocumentResult(
                    doc_id=d,
                    outcome=outcome,
                    reason=reason,
                    sha256=was.pending.sha256 if was else None,
                    files=was.step if was else None,
                )
            )
            continue
        for r in removed:  # the file step, after the commit only
            done.add(r.doc_id)
            step = _file_step(
                engine,
                PendingFileStep(remove_audit_id=r.audit_id, doc_id=r.doc_id, sha256=r.sha256),
                fr,
                tree_census,
                actor=actor,
                lock_timeout_s=levers.lock_timeout_s,
            )
            results.append(
                DocumentResult(
                    doc_id=r.doc_id,
                    outcome=Outcome.REMOVED_WITH_PARENT
                    if r.parent is not None
                    else Outcome.REMOVED,
                    sha256=r.sha256,
                    counts=r.result.counts,
                    ids=r.result.ids,
                    parent=r.parent,
                    files=step,
                    audit_id=r.audit_id,
                )
            )
    return BatchResult(documents=tuple(results), earlier_file_steps=earlier)


__all__ = [
    "ABANDONED",
    "FINISHER",
    "LOCK_NOT_AVAILABLE",
    "PAGE_FINDER",
    "RuleRun",
    "apply_rules",
    "build_scope",
    "database_identity",
    "file_step_report",
    "finish_file_steps",
    "lock_entities",
    "locked_scopes",
    "page_subjects",
    "pending_file_steps",
    "remove_documents",
]
