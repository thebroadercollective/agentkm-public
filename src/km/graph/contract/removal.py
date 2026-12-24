"""THE REMOVAL RULE PROTOCOL — the hook interface between the removal routine (W11-DEL) and the K3 lanes that write
the new tables (PLAN-K3 r0 section 7.1 "ONE CORE, HOOKS PER TABLE"; PLAN-W11DEL r1 section 3, P-1 .. P-9, carried
here as its ONE text, X-16; controller D-2133).

The removal core (W11-DEL, src/km/removal/) runs a removal in ONE transaction a document and calls, for each table the
new graph adds, a RULE that lives in the package of the K3 lane that writes that table. The core's table registry and
census (src/km/removal/census.py, W11-DEL DEL-0) list every table of both schemas; a K3 table's row is pre-listed
PENDING from :data:`K3_RULES` and turns live when its dotted path imports. src/km/removal/contract.py imports the types
below and holds only W11-DEL's own records.

P-1  A RULE is one function per table, in the package of the lane that writes the table (:data:`K3_RULES`), taking
     the caller's connection, the SCOPE and the POLICY (which rides inside the scope: ``rule(conn, scope)``), and
     returning counts and ids only (:class:`RuleResult`). One rule may serve several tables (its RuleSpec names them).
P-2  THE REGISTRY (W11-DEL's census.py) lists every table of both schemas with its class; for a RULE table, the rule's
     dotted path, its phase and its ordinal. A K3 lane adds nothing to W11-DEL's files.
P-3  THE SCOPE (:class:`RemovalScope`) is immutable and holds ids only; both types REFUSE anything else when they are
     built (an id is a token of ID_TOKEN_RE, a label one of LABEL_RE: km.graph.contract.ids), so no text can reach an
     audit row through them.
P-4  TWO PHASES, one fixed total order kept in the registry: BEFORE (rows keyed by a passage, a fact or a relation,
     deleted ahead of the row they point at) and AFTER (recomputation: standing and retirement, link evidence,
     properties, conflicts, then pages LAST).
P-5  WHAT A RULE MAY DO: write its own lane's tables and the columns the contract gives it; queue jobs through the
     orchestrator on the same connection. WHAT IT MAY NOT: commit, roll back, set the store scope, call a model, touch
     a file, write text into an audit row, or delete a row of :data:`NEVER_DELETED` (under PERSONAL, less
     :data:`PERSONAL_DELETES`).
P-6  DETERMINISTIC AND IDEMPOTENT: a second run with the same scope changes nothing. A rule that raises
     (:class:`km.graph.errors.RemovalRuleError` for a refusal) fails that document alone.
P-7  THE POLICY: SHARED = the ruled removal (DESIGN-KG 1.9); PERSONAL = nothing derived from the document remains (1.9
     THE PERSONAL RULE). Every rule implements both; the personal hard delete of a subject row and its pages stays in
     src/km/pus/ (AL-2.2).
P-8  EVERY RULE SHIPS ITS READ (:class:`RuleRead`): the counts that prove the rule for a given scope; the OI-1148 card
     and the live verification call it.
P-9  CONFIRMED BEFORE CF-1 (controller D-2133, CD-5): DESIGN-KG 6.3b REM-1 in its r1.4 form — the four decision
     ledgers (admission ledger, link decisions, the distinct ledger, conflict acts) are RECORDS kept like audit rows;
     a VECTOR in a before-image is deleted; a MACHINE-recorded DIFFERENT grounded only in the removed document is
     marked EVIDENCE-LOST and stops blocking, a PERSON's outlives. REM-3 decided: the stored model-call BODIES
     (prompt / response text) of a removed document's jobs are DELETED as derived text (R-147-72 / R-147-73: the
     system's copies go; audit rows stay); their ledger rows (counts, cost, ids; no text) stay as audit.

TWO CONTRACT REQUIREMENTS the K3 lanes carry (controller D-2133, adopting PLAN-W11DEL r1 AL-2.4 and AL-6.1):
(1) RETIREMENT (lane L2: the standing rule and the "not retired" predicate) and (2) THE PAGE ENDINGS (lane L6: RC-1's
withdraw endings behind [graph.pages].withdraw_on_nonpublish) WORK WITH [graph].enabled OFF — on today's-code store,
on today's floor — so that removal can go live before the test switch. Their switches are [removal].retire_unevidenced
and [graph.pages].withdraw_on_nonpublish alone.

Types and their validation only: no behaviour, no I/O.
"""

from __future__ import annotations

import enum
import re
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from sqlalchemy import Connection

from km.graph.contract.ids import (
    ID_TOKEN_RE,
    LABEL_RE,
    frozen_counts,
    frozen_ids,
    id_tokens,
    unique_uuids,
)
from km.graph.contract.rows import Touched

__all__ = [
    "ID_TOKEN_RE",
    "JUDGED_ENTITIES_META_KEY",
    "K3_RULES",
    "LABEL_RE",
    "NEVER_DELETED",
    "PERSONAL_DELETES",
    "REM3_STATEMENT",
    "RETIRE_SET_LABEL",
    "RemovalAct",
    "RemovalPhase",
    "RemovalPolicy",
    "RemovalRule",
    "RemovalScope",
    "RuleRead",
    "RuleResult",
    "RuleSpec",
]

#: A removed relation with BOTH its ends: (relation_id, subj_id, obj_id).
RelationEnds = tuple[uuid.UUID, uuid.UUID, uuid.UUID]


def _relations(values: Iterable[tuple[object, object, object]]) -> tuple[RelationEnds, ...]:
    """Typed triples sorted by relation id; one relation named twice (with two pairs of ends) is refused."""
    out: set[RelationEnds] = set()
    for rel in values:
        if not isinstance(rel, tuple) or len(rel) != 3:
            raise ValueError("relations: (relation_id, subj_id, obj_id) triples")
        ((r,), (s,), (o,)) = (unique_uuids([x], "relations") for x in rel)
        out.add((r, s, o))
    if len({r for r, _s, _o in out}) != len(out):
        raise ValueError("relations: one triple a relation")
    return tuple(sorted(out, key=lambda t: str(t[0])))


class RemovalAct(enum.StrEnum):
    """The act a scope belongs to (W11-DEL r1: ACT-R, ACT-I, ACT-V)."""

    REMOVAL = "removal"  # ACT-R: an admin's removal of a document
    REINGEST_IN_PLACE = "reingest_in_place"  # ACT-I: the documents row and its intake copy stay
    DIRECTED_VERSION = (
        "directed_version"  # ACT-V: the OLD version under an admin-directed replacement
    )


class RemovalPolicy(enum.StrEnum):
    """P-7. There is no PURGE policy (R-147-72)."""

    SHARED = "shared"
    PERSONAL = "personal"


class RemovalPhase(enum.StrEnum):
    """P-4."""

    BEFORE = "before"
    AFTER = "after"


@dataclass(frozen=True)
class RemovalScope:
    """P-3: what one removal transaction touches, ids only. Built by the core (km.removal.contract:make_scope) before
    its first write; never mutated by a rule, which learns what an earlier rule did from the database (P-6).

    VALIDATED ON CONSTRUCTION: every collection is a SORTED tuple of UNIQUE ids of its kind, so two builds of one
    removal are equal and no text enters; a refusal never echoes a value."""

    act: RemovalAct
    policy: RemovalPolicy
    actor: str
    #: the personal store id ('u:<32 hex>'); None on the shared store
    store: str | None
    doc_ids: tuple[uuid.UUID, ...]
    chunk_ids: tuple[uuid.UUID, ...] = ()
    claim_ids: tuple[str, ...] = ()
    #: each removed relation with BOTH ends: (relation_id, subj_id, obj_id)
    relations: tuple[tuple[uuid.UUID, uuid.UUID, uuid.UUID], ...] = ()
    cluster_ids: tuple[uuid.UUID, ...] = ()
    #: the subject rows that lost a fact, a relation or a mention (the ones standing is recomputed for)
    entity_ids: tuple[uuid.UUID, ...] = ()
    #: the tensions with a removed pole
    tension_ids: tuple[uuid.UUID, ...] = ()
    #: ACT-I: the documents row (and its intake copy) stays
    keeps_document_row: bool = False
    #: the ONE thing a rule adds to: the names whose holders its writes changed, for the core's one reconcile after the
    #: last rule of the transaction (OI-1349). No part of what the scope IS (never compared). None: a rule run alone.
    touched: Touched | None = field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.act, RemovalAct) or not isinstance(self.policy, RemovalPolicy):
            raise TypeError("act and policy are RemovalAct and RemovalPolicy members")
        if not self.doc_ids:
            raise ValueError("a removal scope names at least one document")
        if (self.policy is RemovalPolicy.PERSONAL) != (self.store is not None):
            raise ValueError("a PERSONAL scope names its store; a SHARED scope names none")
        if self.store is not None and not re.fullmatch(r"u:[0-9a-f]{32}", self.store):
            raise ValueError("store: u:<32 hex>")
        if not self.actor or len(self.actor) > 200 or not self.actor.isprintable():
            raise ValueError("actor: a non-empty printable name of at most 200 characters")
        if self.keeps_document_row != (self.act is RemovalAct.REINGEST_IN_PLACE):
            raise ValueError("only a re-ingest in place keeps the documents row")
        for name in ("doc_ids", "chunk_ids", "cluster_ids", "entity_ids", "tension_ids"):
            got = getattr(self, name)
            if not isinstance(got, tuple) or got != unique_uuids(got, name):
                raise ValueError(f"{name}: a sorted tuple of unique uuids")
        if not isinstance(self.claim_ids, tuple) or self.claim_ids != id_tokens(
            self.claim_ids, "claim_ids"
        ):
            raise ValueError("claim_ids: a sorted tuple of unique id tokens")
        if not isinstance(self.relations, tuple) or self.relations != _relations(self.relations):
            raise ValueError("relations: a sorted tuple of unique id triples")
        if not {e for _r, s, o in self.relations for e in (s, o)} <= set(self.entity_ids):
            raise ValueError("entity_ids holds both ends of every removed relation")


@dataclass(frozen=True)
class RuleResult:
    """P-1: what a rule did: COUNTS and IDS only. ``table`` is the rule's own literal (as its RuleSpec names it). The
    rest is VALIDATED ON CONSTRUCTION (km.graph.contract.ids): a label is a table name (optionally ``table.what``), a count a non-negative int, an id an id token, never text; the mappings are
    read-only copies, a zero count and an empty list are dropped, so equal work gives equal results."""

    table: str
    counts: Mapping[str, int] = field(default_factory=dict)
    ids: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "counts", frozen_counts(self.counts))
        object.__setattr__(self, "ids", frozen_ids(self.ids))


#: The id label under which lane L2's standing rule RETURNS the PERSONAL retire set (AL-2.2; R-5 of the removal review):
#: the rows left with no fact and no relation after the kept-set closure, THE MERGED ROWS THAT GO WITH THEIR SURVIVOR
#: INCLUDED (so not only rows of scope.entity_ids), whatever [removal].retire_unevidenced says: that lever switches the
#: SHARED retirement. km.removal.rules_personal:rule_entities reads it and deletes the rows.
RETIRE_SET_LABEL = "entities.retired"


#: AL-2.6: the km.documents.meta KEY under which a document's teardown leaves the JUDGED-ENTITY LIST for lane L2's hook in
#: relate's commit (D-2184; CONTRACT-K3 3.7). VALUE: a JSON array of entity ids as text, sorted and unique; ids only.
#: (1) RECORDED: the subjects of every deleted fact AND both ends of every deleted relation, by BOTH teardowns through
#:     km.claims.reextract:_teardown_doc, its early return included (no facts, relations still deleted); in the
#:     teardown's own transaction (lane DEL-4). The CHUNK-scope teardowns of that module (_teardown_chunk,
#:     teardown_claims) record nothing; the sweep is their net.
#: (2) A second teardown before the hook ran UNITES its ids with the list; it never replaces it.
#: (3) The teardown reads NO lever. The hook REMOVES the key in relate's own commit ALWAYS, and judges the list only
#:     while [removal].retire_unevidenced is on.
#: (4) A chain that never reaches relate leaves the key; the sweep (sweep_unevidenced) is the net.
JUDGED_ENTITIES_META_KEY = "removal_judged_entities"


@runtime_checkable
class RemovalRule(Protocol):
    """P-1 / P-5 / P-6: ``rule(conn, scope) -> RuleResult``. Runs inside the core's transaction; never commits."""

    def __call__(self, conn: Connection, scope: RemovalScope) -> RuleResult: ...


@runtime_checkable
class RuleRead(Protocol):
    """P-8: ``read(conn, scope) -> counts`` — the read that proves the rule for a scope (read only)."""

    def __call__(self, conn: Connection, scope: RemovalScope) -> Mapping[str, int]: ...


@dataclass(frozen=True)
class RuleSpec:
    """One K3 table's rule as the registry pre-lists it (PLAN-K3 r0 7.1's table; names are this contract's)."""

    table: str
    lane: str
    phase: RemovalPhase
    #: the rule and its read, as dotted paths ``module:function`` (PENDING until the module imports)
    rule_path: str
    read_path: str
    #: the ruled behaviour, one line, by ruling (DESIGN-KG 1.9)
    shared: str
    personal: str


#: P-2's pre-listed rows: every table the new graph adds or extends, its owning lane and its rule's path. The phase
#: order inside one phase is this tuple's order (P-4: pages LAST). Column rules ride on their table's row.
K3_RULES: tuple[RuleSpec, ...] = (
    RuleSpec(
        "entity_mentions",
        "L2",
        RemovalPhase.BEFORE,
        "km.graph.subjects.removal:mentions_rule",
        "km.graph.subjects.removal:mentions_read",
        "rows of the document's chunks deleted (they go with the chunk; R-147-71)",
        "the same",
    ),
    RuleSpec(
        "link_candidates",
        "L3b",
        RemovalPhase.BEFORE,
        "km.graph.link.generators.removal:candidates_rule",
        "km.graph.link.generators.removal:candidates_read",
        "rows whose evidence is all gone deleted; rows with some evidence left re-hashed",
        "no rows (GLOBAL_EMPTY): nothing to do",
    ),
    RuleSpec(
        "graph_replay_log",
        "L9b",
        RemovalPhase.BEFORE,
        "km.graph.rebuild.removal:replay_log_rule",
        "km.graph.rebuild.removal:replay_log_read",
        "the document's rows deleted (the table is emptied on the switch copy at the end of step (6), before the swap,"
        " by the runbook; never on km)",
        "no rows (GLOBAL_EMPTY): nothing to do",
    ),
    RuleSpec(
        "entities.standing",
        "L2",
        RemovalPhase.AFTER,
        "km.graph.subjects.removal:standing_rule",
        "km.graph.subjects.removal:standing_read",
        "recomputed for every row that lost evidence; no fact and no relation left -> RETIRED, never deleted "
        "(R-147-79), its alias rows (entity_aliases, name keys included), vector and page going by the demotion rule "
        "(DESIGN-KG 1.2 RETIREMENT); works with [graph].enabled OFF, switched by [removal].retire_unevidenced "
        "(AL-2.4)",
        "writes nothing and returns the retire set under ids[RETIRE_SET_LABEL]; km.removal.rules_personal:rule_entities "
        "hard-deletes the rows as today (AL-2.2)",
    ),
    RuleSpec(
        "admission_ledger",
        "L2",
        RemovalPhase.AFTER,
        "km.graph.subjects.removal:admission_ledger_rule",
        "km.graph.subjects.removal:admission_ledger_read",
        "kept (a RECORD, REM-1); a new row records the retirement or re-read; a before-image vector is NULLed",
        "every row whose name key or before-image came from the document is deleted",
    ),
    RuleSpec(
        "link_decisions",
        "L3a",
        RemovalPhase.AFTER,
        "km.graph.link.removal:decisions_rule",
        "km.graph.link.removal:decisions_read",
        "kept (REM-1); evidence gone -> EVIDENCE-LOST; the pair re-enters as a candidate if evidence remains; an "
        "applied merge whose evidence is lost is re-decided or unmerged by its own record; in the kept row every "
        "mention key of a removed passage is reduced to its chunk id (the verbatim surface goes, the name keys and the "
        "recorded evidence hash stay)",
        "no rows (GLOBAL_EMPTY): nothing to do",
    ),
    RuleSpec(
        "entity_distinct",
        "L3a",
        RemovalPhase.AFTER,
        "km.graph.link.removal:distinct_rule",
        "km.graph.link.removal:distinct_read",
        "kept (REM-1); a MACHINE row grounded only in the document -> EVIDENCE-LOST, stops blocking; a PERSON's "
        "row keeps blocking (INV.03)",
        "no rows (GLOBAL_EMPTY): nothing to do",
    ),
    RuleSpec(
        "claims.property_category, claims.hidden_by; property_map",
        "L4",
        RemovalPhase.AFTER,
        "km.graph.properties.removal:properties_rule",
        "km.graph.properties.removal:properties_read",
        # the registry keeps the SHARED property_map row and does not call this rule (REVIEW-DEL01 R-3)
        "a NO-OP: the claim columns go with the fact, and the map keeps its row (a wording is not a document's)",
        "map rows used only by the deleted document go (the store's own map)",
    ),
    RuleSpec(
        "property_links",
        "L5",
        RemovalPhase.AFTER,
        "km.graph.conflicts.removal:property_links_rule",
        "km.graph.conflicts.removal:property_links_read",
        "a link whose evidence is all gone is deleted; its acts are re-evaluated (M-6)",
        "no rows (GLOBAL_EMPTY): nothing to do",
    ),
    RuleSpec(
        "tensions (machine columns); conflict_acts",
        "L5",
        RemovalPhase.AFTER,
        "km.graph.conflicts.removal:conflicts_rule",
        "km.graph.conflicts.removal:conflicts_read",
        "a tension is never deleted; a removed pole RETRACTS (R-147-82); M-4's pointer restored from the "
        "before-image; a person's act left to the person; with the conflict acts off the row is flagged "
        "needs_reeval as today (AL-5.1); acts kept (REM-1)",
        "tensions deleted with the document as today (R-141b-17); no act rows (GLOBAL_EMPTY)",
    ),
    RuleSpec(
        "pages; page_revisions (generator_root, standing_clauses, contributing_relation_ids)",
        "L6",
        RemovalPhase.AFTER,
        "km.synth.removal:pages_rule",
        "km.synth.removal:pages_read",
        "every CURRENT page citing a removed fact, relation or cluster is unpublished and re-queued (RC-1's "
        "endings, R-147-77); old revisions KEPT and shown 'source removed' (R-147-73); works with [graph].enabled "
        "OFF, switched by [graph.pages].withdraw_on_nonpublish (AL-6.1)",
        "the revisions of a deleted page go (src/km/pus/delete.py step 5)",
    ),
)

#: P-5: tables no rule deletes a row of. Under PERSONAL, less :data:`PERSONAL_DELETES`.
NEVER_DELETED: tuple[str, ...] = (
    "tensions",
    "audit_log",
    "answers",
    "retrieval_traces",
    "conversation_sources",
    "page_revisions",
)

#: P-7: what a PERSONAL delete removes although the SHARED policy never does: the tensions go with the document
#: (R-141b-17), and a retired subject's page goes with its revisions (R-141b-5).
PERSONAL_DELETES: frozenset[str] = frozenset({"tensions", "page_revisions"})

#: P-9 / REM-3 as the controller decided it (D-2133), for the core's job-usage rule (W11-DEL's, not a K3 table).
REM3_STATEMENT = (
    "a removed document's stored model-call BODIES (prompt / response text) are deleted as derived text; their "
    "ledger rows (counts, cost, ids; no text) stay as audit"
)
