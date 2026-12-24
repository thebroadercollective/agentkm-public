"""W11-DEL's side of the removal-rule protocol: the checked constructors, what a rule may never delete, and W11-DEL's own
records (PLAN-W11DEL r1 section 3; D-2132, D-2133; REVIEW-DEL01 R-1, R-7, R-8).

THE PROTOCOL HAS ONE TEXT (X-16, LANE.06): :mod:`km.graph.contract.removal`, the knowledge graph's contract. Its types
are imported here, under this package's short names (``Act``, ``Policy``, ``Phase``), and nothing here changes them.
They refuse, when they are built, anything that is not an id or a count (P-1, P-3, P-5: never text), so a rule's result
can enter an audit row as it is. :func:`make_scope` normalises what the core read into the contract's scope.

The rest is W11-DEL's own: the per-document :class:`DocumentResult`, the :class:`BatchResult` and the
:class:`AuditRecord` (one per removed document, ids and counts only: A45.3, P-5). The ``[removal]`` levers are read
only through the contract's one strict reader (``km.removal.core`` calls it).

No exception class is defined here or anywhere in :mod:`km.removal` (TST.08 would need a row in L1's outage table,
X-15): a refusal is a result status; a programming error raises a builtin (``ValueError``, ``TypeError``).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Final, cast

from km.graph.contract.ids import (
    ID_TOKEN_RE,
    LABEL_RE,
    frozen_counts,
    frozen_ids,
    id_tokens,
    unique_uuids,
)
from km.graph.contract.removal import (
    NEVER_DELETED,
    PERSONAL_DELETES,
    RETIRE_SET_LABEL,
    RemovalRule,
    RemovalScope,
    RuleRead,
    RuleResult,
)
from km.graph.contract.removal import RemovalAct as Act
from km.graph.contract.removal import RemovalPhase as Phase
from km.graph.contract.removal import RemovalPolicy as Policy

# =====================================================================================================================
# THE SCOPE AND THE RESULT, FROM W11-DEL'S SIDE
# =====================================================================================================================


def pair_token(a: object, b: object) -> str:
    """Two ids as ONE id token, ``a.b`` (a supersession pointer: the pointing fact, then its target), so an id list
    keeps the pairing. An id holding a ``.`` cannot be paired (ValueError): no id kind of this schema holds one."""
    x, y = str(a), str(b)
    if "." in x or "." in y or not ID_TOKEN_RE.fullmatch(x) or not ID_TOKEN_RE.fullmatch(y):
        raise ValueError("pair_token: two id tokens without a dot")
    return f"{x}.{y}"


def make_scope(
    *,
    act: Act,
    policy: Policy,
    store: str | None,
    doc_ids: Iterable[object],
    chunk_ids: Iterable[object] = (),
    claim_ids: Iterable[object] = (),
    relations: Iterable[tuple[object, object, object]] = (),
    cluster_ids: Iterable[object] = (),
    entity_ids: Iterable[object] = (),
    tension_ids: Iterable[object] = (),
    actor: str,
) -> RemovalScope:
    """The contract's scope from what the core read: every collection sorted, unique and typed (the contract refuses one
    that is not). ``entity_ids`` always includes BOTH ends of every removed relation (P-3; A38.3, OI-1217)."""
    rels = sorted(
        {tuple(unique_uuids([x], "relations")[0] for x in rel) for rel in relations},
        key=lambda t: str(t[0]),
    )
    entities = set(unique_uuids(entity_ids, "entity_ids"))
    entities.update(e for rel in rels for e in rel[1:])
    return RemovalScope(
        act=act,
        policy=policy,
        actor=actor,
        store=store,
        doc_ids=unique_uuids(doc_ids, "doc_ids"),
        chunk_ids=unique_uuids(chunk_ids, "chunk_ids"),
        claim_ids=id_tokens(claim_ids, "claim_ids"),
        relations=cast("tuple[tuple[uuid.UUID, uuid.UUID, uuid.UUID], ...]", tuple(rels)),
        cluster_ids=unique_uuids(cluster_ids, "cluster_ids"),
        entity_ids=tuple(sorted(entities, key=str)),
        tension_ids=unique_uuids(tension_ids, "tension_ids"),
        keeps_document_row=act is Act.REINGEST_IN_PLACE,
    )


def scope_params(scope: RemovalScope) -> dict[str, object]:
    """The scope as SQL bind parameters (one name per collection; ``:s`` is the personal store)."""
    return {
        "s": scope.store,
        "docs": list(scope.doc_ids),
        "chunks": list(scope.chunk_ids),
        "claims": list(scope.claim_ids),
        "rels": list(relation_ids(scope)),
        "clusters": list(scope.cluster_ids),
        "lost": list(scope.entity_ids),
        "tensions": list(scope.tension_ids),
    }


def relation_ids(scope: RemovalScope) -> tuple[uuid.UUID, ...]:
    """The ids of the removed relations alone (the scope carries each with both ends)."""
    return tuple(r for r, _, _ in scope.relations)


def nothing(table: str) -> RuleResult:
    """The result of a rule that had nothing to do."""
    return RuleResult(table=table)


def merge_results(table: str, results: Iterable[RuleResult]) -> RuleResult:
    """Sum the counts, union the id lists, under ``table`` (the core's per-document total)."""
    counts: dict[str, int] = {}
    ids: dict[str, set[str]] = {}
    for r in results:
        for k, v in r.counts.items():
            counts[k] = counts.get(k, 0) + v
        for k, vs in r.ids.items():
            ids.setdefault(k, set()).update(vs)
    return RuleResult(table=table, counts=counts, ids={k: tuple(v) for k, v in ids.items()})


#: P-5: tables no rule deletes a row of, by policy (the contract's list; R-8 of REVIEW-DEL01).
RULE_FORBIDDEN_TABLES: Final[Mapping[Policy, frozenset[str]]] = MappingProxyType(
    {
        Policy.SHARED: frozenset(NEVER_DELETED),
        Policy.PERSONAL: frozenset(NEVER_DELETED) - PERSONAL_DELETES,
    }
)

#: AL-4.1 / X-9 (CONTRACT-K3 section 4; src/km/claims/cluster_ops.py is K3 L4's): the ONE cluster recompute entry the
#: core calls, ``fn(conn, cluster_id) -> None`` (member count and primary from the live claims).
CLUSTER_RECOMPUTE_ENTRY: Final = "km.claims.cluster_ops:recompute_cluster"


# =====================================================================================================================
# W11-DEL'S OWN RECORDS
# =====================================================================================================================


class Outcome(StrEnum):
    """What happened to ONE requested document (A45.2: a per-document result inside one response)."""

    REMOVED = "removed"
    #: no such document (a second, identical request finds nothing: A45.4 idempotence).
    NOT_FOUND = "not_found"
    #: removed in the same transaction as the parent that was requested (CD-3).
    REMOVED_WITH_PARENT = "removed_with_parent"
    #: a job of the document (or of a child going with it) is RUNNING (CD-4): refused, nothing changed.
    BUSY = "busy"
    #: the document's row or an entity it names could not be locked within ``[removal].lock_timeout_s``.
    LOCK_TIMEOUT = "lock_timeout"
    #: a rule or a statement raised: that document's transaction was rolled back (P-6).
    FAILED = "failed"
    #: OI-1260 (REVIEW-DEL7-landing X-2): read again UNDER its locks, the document's unit holds a document the admin did
    #: not confirm (a co-parent removed meanwhile left a child to it), or a document whose passages moved since the
    #: confirmation: refused, nothing of it changed. Preview again and confirm what goes now.
    CHANGED_SINCE_CONFIRMED = "changed_since_confirmed"


class BatchRefusal(StrEnum):
    """Why a whole request was refused before any document was touched."""

    DISABLED = "removal_disabled"  # [removal].enabled is off (the core refuses; 2.0 TEST SAFETY)
    PENDING_RULES = "pending_rules"  # a registered table's rule is not merged (P-2)
    OVER_BATCH_CAP = "over_batch_cap"  # more ids than [removal].max_batch (A45.2's list cap)
    EMPTY = "empty_request"
    FLIP_ORDER = (
        "flip_order"  # [removal].enabled is on while a lever it needs is off (the DP-1 flip order)
    )
    STALE_CONFIRMATION = "stale_confirmation"  # the counts the admin saw no longer hold (A45.2)
    FILE_ROOTS = "file_roots_refused"  # a configured root failed the path guard (D-03)
    DERIVED_TREE_UNCLASSIFIED = (
        "derived_tree_unclassified"  # a derived subtree no census row classes
    )


#: A file as a result or an audit row may name it: its root's role, then the path inside that root.
_STORE_PATH_RE: Final = re.compile(r"(?:raw|derived)(?:/[A-Za-z0-9._\-]{1,255}){0,8}")


@dataclass(frozen=True)
class FileProblem:
    """One file (or directory) the file step could not deal with: WHERE it is, whose it is when that is known, and the
    class of the failure. Never its content, never a message (ruling (c) of REVIEW-DEL01-FOLD-SCOPED)."""

    #: ``raw/...`` or ``derived/...`` (``km.removal.files.store_path`` writes it)
    path: str
    error: str
    #: the document the file belongs to; None when the file does not say
    doc_id: uuid.UUID | None = None

    def __post_init__(self) -> None:
        if not _STORE_PATH_RE.fullmatch(self.path) or ".." in self.path.split("/"):
            raise ValueError("path: raw/ or derived/ and plain names")
        if not ID_TOKEN_RE.fullmatch(self.error):
            raise ValueError("error: a class token, never a message")

    def ref(self) -> dict[str, str]:
        out = {"path": self.path, "error": self.error}
        if self.doc_id is not None:
            out["doc_id"] = str(self.doc_id)
        return out


#: Problems a result and an audit row list by name; ``problem_count`` is the whole number.
MAX_PROBLEMS: Final = 20


class StepRefusal(StrEnum):
    """Why a pending file step may not run HERE (N-1): nothing was deleted, no row was written, it stays pending."""

    #: the removal's audit row carries no binding (written before the binding existed, or by hand)
    UNBOUND = "UnboundRemoval"
    #: the removal ran in another database: this one is a clone, a restore or a renamed one
    OTHER_DATABASE = "OtherDatabase"
    #: the row was not written here by the removal's own transaction: it was loaded from a dump, or changed since
    COPIED_ROW = "CopiedRemovalRow"
    #: the removal ran with other file roots
    OTHER_ROOTS = "OtherRoots"
    #: there is no removal row with this id, document and sha256
    NO_ROW = "NoRemovalRow"


@dataclass(frozen=True)
class FileStep:
    """What the file step did for one removed document, after its commit: entries removed per tree. Ids and counts
    only. ``error`` is a CLASS name when the step failed or was refused (:class:`StepRefusal`): the database removal
    stands and the step stays PENDING (no finishing audit row) until ``km.removal.core.finish_file_steps`` completes it;
    the next ``remove_documents`` call runs that first."""

    removed: Mapping[str, int] = field(default_factory=dict)
    error: str | None = None
    #: the files the error is about, the first :data:`MAX_PROBLEMS` by name; ``problem_count`` counts them all
    problems: tuple[FileProblem, ...] = ()
    problem_count: int = 0
    #: a km.documents row holds the same sha256 again (R-147-71 allows a re-submission): the sha-keyed entries are
    #: that row's now and were left; the entries keyed by the removed document's id still went.
    resubmitted: bool = False
    #: no intake copy of the document was found under [paths].raw: a moved root would leave every copy behind unseen
    #: (also set when a crashed first run had already removed it). A flag for the admin, not an error. WITH
    #: ``resubmitted`` it is a loss: a document that is in the store has no stored copy (N-2).
    raw_missing: bool = False
    #: the finishing audit row (``document.remove.files``); None while the step is pending
    audit_id: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "removed", frozen_counts(self.removed))
        if self.error is not None and not ID_TOKEN_RE.fullmatch(self.error):
            raise ValueError("error: a class token, never a message")
        object.__setattr__(self, "problem_count", max(self.problem_count, len(self.problems)))
        object.__setattr__(self, "problems", tuple(self.problems[:MAX_PROBLEMS]))
        if self.problems and self.error is None:
            raise ValueError("a step with a problem has an error")

    @property
    def finished(self) -> bool:
        return self.error is None

    @property
    def refusal(self) -> StepRefusal | None:
        """Why the step was not allowed to run here, or None (it ran)."""
        return next((r for r in StepRefusal if r.value == self.error), None)


@dataclass(frozen=True)
class PendingFileStep:
    """A committed removal whose file step has no finishing audit row (a crash or an error after the commit)."""

    remove_audit_id: int
    doc_id: uuid.UUID
    sha256: str


@dataclass(frozen=True)
class FileStepStatus:
    """One pending file step as a health check lists it (``km.removal.core.file_step_report``): ids, ages, classes."""

    pending: PendingFileStep
    #: seconds since the removal committed
    waiting_s: int
    #: why it cannot finish in this database with these roots; None: the next finisher runs it
    refusal: StepRefusal | None = None
    #: what differs, for a refusal: ``db.oid``, ``roots``, ``xid``, ...
    differs: tuple[str, ...] = ()
    #: the class of its last recorded failure and the files that failure names
    last_error: str | None = None
    problems: tuple[FileProblem, ...] = ()
    problem_count: int = 0


@dataclass(frozen=True)
class FinishedFileStep:
    """One pending file step run again: ``step.finished`` says whether it is done now."""

    pending: PendingFileStep
    step: FileStep


@dataclass(frozen=True)
class DocumentResult:
    """One document's result (A45.2)."""

    doc_id: uuid.UUID
    outcome: Outcome
    sha256: str | None = None
    #: per-table counts of the rules run for THIS document (labels as the rules return them).
    counts: Mapping[str, int] = field(default_factory=dict)
    #: id lists the rules report for this document (retired entities, NULLed pointers, ...).
    ids: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    #: the parent this document was removed with (REMOVED_WITH_PARENT), else None.
    parent: uuid.UUID | None = None
    files: FileStep | None = None
    #: the audit row's id (REMOVED and REMOVED_WITH_PARENT).
    audit_id: int | None = None
    #: a CLASS of failure (an exception type name or a SQLSTATE), never a message: messages can quote data.
    reason: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "counts", frozen_counts(self.counts))
        object.__setattr__(self, "ids", frozen_ids(self.ids))
        if self.sha256 is not None and not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise ValueError("sha256: 64 lowercase hex")
        if self.reason is not None and not ID_TOKEN_RE.fullmatch(self.reason):
            raise ValueError("reason: a class token, never a message")


@dataclass(frozen=True)
class BatchResult:
    """One request's result: either refused as a whole (``refused`` set, ``documents`` empty), or one
    :class:`DocumentResult` per requested document AND per child removed with a parent, in request order."""

    documents: tuple[DocumentResult, ...] = ()
    refused: BatchRefusal | None = None
    #: what the refusal names, by ids or table names only (the pending tables, the unclassified subtrees).
    refused_detail: tuple[str, ...] = ()
    #: the file steps of EARLIER removals this call ran again first (a crash or an error had left them pending)
    earlier_file_steps: tuple[FinishedFileStep, ...] = ()

    def by_outcome(self) -> Mapping[str, int]:
        out: dict[str, int] = {}
        for d in self.documents:
            out[d.outcome.value] = out.get(d.outcome.value, 0) + 1
        return MappingProxyType(dict(sorted(out.items())))


#: The shared audit action of one removed document (A45.3). DK 2.1's other new action strings are K3's.
AUDIT_ACTION_REMOVE: Final = "document.remove"
#: The file step's own audit action: one row a finished step (state ``done`` or ``resubmitted``) and one a distinct
#: failure (state ``error``, which leaves the step pending). Ids, the sha256, counts and a class name only.
AUDIT_ACTION_FILES: Final = "document.remove.files"


@dataclass(frozen=True)
class StepBinding:
    """WHERE a removal ran, stored in its audit row: its file step may run only there (N-1).

    No value stored in the rows is enough alone: a clone carries every row of its source. So each one is compared with
    what the server says of itself when the step runs: ``db`` is the database's identity
    (``km.removal.core.database_identity``), ``roots`` the digest of the two file roots (never a path), ``xid`` the
    removal's own transaction, which the row's physical ``xmin`` must still name (a row loaded from a dump has the
    loader's)."""

    db: Mapping[str, str]
    roots: str
    xid: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "db", MappingProxyType(dict(sorted(self.db.items()))))
        if not self.db or not all(self.db.values()):
            raise ValueError("db: an identity with every part known")
        if not re.fullmatch(r"[0-9a-f]{64}", self.roots):
            raise ValueError("roots: a sha256, never a path")
        if not re.fullmatch(r"[0-9]{1,20}", self.xid):
            raise ValueError("xid: a transaction id")

    def ref(self) -> dict[str, object]:
        return {"db": dict(self.db), "roots": self.roots, "xid": self.xid}

    @classmethod
    def from_ref(cls, ref: object) -> StepBinding | None:
        """The binding of an audit row's ``bound`` value; None when there is none, or it is not a whole one."""
        if not isinstance(ref, Mapping):
            return None
        db, roots, xid = ref.get("db"), ref.get("roots"), ref.get("xid")
        if not isinstance(db, Mapping) or not isinstance(roots, str) or not isinstance(xid, str):
            return None
        if not all(isinstance(v, str) for v in db.values()):
            return None
        try:
            return cls(db={str(k): v for k, v in db.items()}, roots=roots, xid=xid)
        except ValueError:
            return None


@dataclass(frozen=True)
class AuditRecord:
    """A45.3: ONE audit row per removed document: actor, document id, sha256, counts per table, and the id lists a
    rule reports (a NULLed supersession pointer, a dropped outbound supersession: INV.03 keeps those auditable).
    Ids and counts only: validated on construction (no filename, no text)."""

    actor: str
    doc_id: uuid.UUID
    sha256: str
    act: Act
    counts: Mapping[str, int]
    ids: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    parent: uuid.UUID | None = None
    files_pending: bool = True
    #: where this removal runs: required while a file step is owed (a step with no binding never runs)
    bound: StepBinding | None = None

    def __post_init__(self) -> None:
        if self.files_pending and self.bound is None:
            raise ValueError("bound: a removal that owes a file step names its database and roots")
        object.__setattr__(self, "counts", frozen_counts(self.counts))
        object.__setattr__(self, "ids", frozen_ids(self.ids))
        if not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise ValueError("sha256: 64 lowercase hex")
        if not self.actor or len(self.actor) > 200 or not self.actor.isprintable():
            raise ValueError("actor: a non-empty printable name of at most 200 characters")

    def ref(self) -> dict[str, object]:
        """The ``audit_log.ref`` body (JSON-ready; keys sorted by the writer)."""
        out: dict[str, object] = {
            "act": self.act.value,
            "doc_id": str(self.doc_id),
            "sha256": self.sha256,
            "counts": dict(self.counts),
            "files": "after_commit" if self.files_pending else "none",
        }
        if self.ids:
            out["ids"] = {k: list(v) for k, v in self.ids.items()}
        if self.parent is not None:
            out["parent"] = str(self.parent)
        if self.bound is not None:
            out["bound"] = self.bound.ref()
        return out


__all__ = [
    "AUDIT_ACTION_FILES",
    "AUDIT_ACTION_REMOVE",
    "CLUSTER_RECOMPUTE_ENTRY",
    "ID_TOKEN_RE",
    "LABEL_RE",
    "MAX_PROBLEMS",
    "PERSONAL_DELETES",
    "RETIRE_SET_LABEL",
    "RULE_FORBIDDEN_TABLES",
    "Act",
    "AuditRecord",
    "BatchRefusal",
    "BatchResult",
    "DocumentResult",
    "FileProblem",
    "FileStep",
    "FileStepStatus",
    "FinishedFileStep",
    "Outcome",
    "PendingFileStep",
    "Phase",
    "Policy",
    "RemovalRule",
    "RemovalScope",
    "RuleRead",
    "RuleResult",
    "StepBinding",
    "StepRefusal",
    "make_scope",
    "merge_results",
    "nothing",
    "pair_token",
    "relation_ids",
    "scope_params",
]
