"""The table registry of the removal routine (PLAN-W11DEL r1 section 3, P-2 .. P-4; r0 I-1; DK 1.9).

EVERY table of BOTH schemas (``migrations/expected-schema.txt`` and ``expected-schema-personal.txt``) has ONE row
here, with a :class:`Disposition` per policy: its class, the reason, and for a table a removal acts on, the dotted
path of its RULE and of the rule's READ (``package.module:function``), its :class:`~km.removal.contract.Phase` and its
ordinal.

A K3 LANE'S ROW takes its rule path, its read path and its phase from the contract's pre-listed rows
(``km.graph.contract.removal.K3_RULES``, through :func:`_k3`): the two can never name different functions, and a K3 lane
adds nothing to this file. One contract rule may cover several tables (the standing rule an entity's aliases, the page
rule the revisions, the conflict rule the acts): the others are COVERED here. A rule row is PENDING while its path does
not import, and turns LIVE when it does (:func:`resolve`). The census test fails on an unlisted table, and with
``[removal].enabled`` on, on any PENDING row of the SHARED policy; the shared core refuses to run while one is pending
(fail closed).

INTERIM RULES (PERSONAL only). The personal delete is live today (R-141b-5) and must keep working while a K3 lane's
rule for a table it writes (tensions, pages) is not merged. Such a row names an ``interim`` W11-DEL function that is
exactly today's personal behaviour; it runs ONLY while the K3 path is PENDING, and only under the PERSONAL policy. The
SHARED policy has no interim: a pending shared row refuses the removal. The hard delete of a retired entity is not an
interim: it is W11-DEL's permanent personal rule of ``entities`` (AL-2.2).

PERSONAL rows that are PENDING with NO interim are skipped: exactly :data:`PERSONAL_PENDING_NO_INTERIM`, the new
store-scoped tables no code writes yet. CONDITION (REVIEW-DEL01 R-6): no lane writes one of them on a personal store
before its rule is merged (K3 lanes L2, L4).

Nothing here reads a database or the configuration at import.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final, cast

from km.graph.contract.removal import K3_RULES, RuleSpec
from km.orchestrator.hold import HOLD_TABLE
from km.removal.contract import Phase, Policy, RemovalRule, RuleRead


class TableClass(StrEnum):
    """r0 I-1's classes, plus COVERED and VIEW."""

    #: a removal acts on the table by its own rule (delete, recompute, mark, scrub).
    RULE = "rule"
    #: another table's rule removes this table's rows for the removed document (named in ``covered_by``).
    COVERED = "covered"
    #: kept by an owner ruling (past answers, conversation sources, old page revisions, audit rows: R-147-72/-73).
    KEPT_BY_RULING = "kept_by_ruling"
    #: a record of a machine act or a measurement, kept like an audit row (ids, hashes, verdicts, numbers).
    KEPT_RECORD = "kept_record"
    #: holds nothing derived from a document (configuration, accounts, vocabularies, global-empty tables).
    NOT_DOCUMENT_DERIVED = "not_document_derived"
    #: a view: holds no rows of its own.
    VIEW = "view"


#: The lane ids an owner may name.
W11DEL: Final = "W11-DEL"
K3_LANES: Final = frozenset({"K3-L2", "K3-L3a", "K3-L3b", "K3-L4", "K3-L5", "K3-L6", "K3-L9b"})
#: The schema files a row may be found in.
MAIN: Final = "main"
PERSONAL_SCHEMA: Final = "personal"

_PATH_RE: Final = re.compile(r"km(?:\.[a-z_][a-z0-9_]*)+:[a-z_][a-z0-9_]*")


@dataclass(frozen=True)
class Disposition:
    """What a removal does to one table under one policy."""

    kind: TableClass
    reason: str
    #: RULE: ``package.module:function`` of the rule (P-1).
    rule: str | None = None
    phase: Phase | None = None
    ordinal: int | None = None
    #: PERSONAL only: today's behaviour, run while ``rule`` is PENDING (see the module docstring).
    interim: str | None = None
    #: COVERED: the table whose rule removes these rows.
    covered_by: str | None = None
    #: RULE: the path of the rule's read when it is not W11-DEL's convention (``rule_<t>`` -> ``read_<t>``).
    read_path: str | None = None

    def __post_init__(self) -> None:
        if not self.reason or len(self.reason) < 12:
            raise ValueError("every disposition states its reason")
        if self.kind is TableClass.RULE:
            if not (self.rule and _PATH_RE.fullmatch(self.rule) and self.phase and self.ordinal):
                raise ValueError("a RULE names its path, phase and ordinal")
        elif self.rule or self.phase or self.ordinal or self.interim or self.read_path:
            raise ValueError("only a RULE names a path, a phase, an ordinal or an interim")
        for path in (self.interim, self.read_path):
            if path is not None and not _PATH_RE.fullmatch(path):
                raise ValueError("interim and read_path: package.module:function")
        if (self.kind is TableClass.COVERED) != (self.covered_by is not None):
            raise ValueError("COVERED and covered_by go together")

    @property
    def read(self) -> str | None:
        """P-8: the rule's read: the contract's path for a K3 rule, else W11-DEL's convention beside the rule."""
        return self.read_path or _read_of(self.rule)

    @property
    def interim_read(self) -> str | None:
        return _read_of(self.interim)


def _read_of(path: str | None) -> str | None:
    if path is None:
        return None
    mod, _, fn = path.partition(":")
    for prefix in ("rule_", "interim_"):
        if fn.startswith(prefix):
            return f"{mod}:read_{fn}" if prefix == "interim_" else f"{mod}:read_{fn[len(prefix) :]}"
    return f"{mod}:read_{fn}"


@dataclass(frozen=True)
class TableEntry:
    """One table's registry row."""

    table: str
    owner: str
    schemas: frozenset[str]
    shared: Disposition | None
    personal: Disposition | None
    #: the DESIGN-KG 2.1 migration id of a table K3 adds (``MG-2`` ..), else None.
    mg: str | None = None

    def disposition(self, policy: Policy) -> Disposition | None:
        return self.shared if policy is Policy.SHARED else self.personal


# ---------------------------------------------------------------------------------------------------------------------
# helpers to keep the rows short
# ---------------------------------------------------------------------------------------------------------------------
_RS: Final = "km.removal.rules_shared"
_RP: Final = "km.removal.rules_personal"
_B = Phase.BEFORE
_A = Phase.AFTER
_BOTH = frozenset({MAIN, PERSONAL_SCHEMA})
_PERS_ONLY = frozenset({PERSONAL_SCHEMA})


def _rule(
    path: str, phase: Phase, ordinal: int, reason: str, interim: str | None = None
) -> Disposition:
    return Disposition(TableClass.RULE, reason, path, phase, ordinal, interim)


def _keep(kind: TableClass, reason: str) -> Disposition:
    return Disposition(kind, reason)


#: The contract's rows by rule FUNCTION name (a row's ``table`` may name several tables and columns).
_K3: Final[Mapping[str, RuleSpec]] = {s.rule_path.partition(":")[2]: s for s in K3_RULES}
#: L2's rule that RETURNS the personal retire set (``km.removal.rules_personal:rule_entities`` calls it).
STANDING_RULE: Final = _K3["standing_rule"]


def _k3(function: str, ordinal: int, reason: str, interim: str | None = None) -> Disposition:
    """A K3 lane's rule as the contract pre-lists it: path, read and phase are the contract's, never typed here."""
    spec = _K3[function]
    return Disposition(
        TableClass.RULE,
        reason,
        spec.rule_path,
        spec.phase,
        ordinal,
        interim,
        read_path=spec.read_path,
    )


def _covered(by: str, reason: str) -> Disposition:
    return Disposition(TableClass.COVERED, reason, covered_by=by)


def _w(
    table: str, shared: Disposition | None, personal: Disposition | None, schemas=_BOTH
) -> TableEntry:
    return TableEntry(table=table, owner=W11DEL, schemas=schemas, shared=shared, personal=personal)


_NDD = TableClass.NOT_DOCUMENT_DERIVED
_KBR = TableClass.KEPT_BY_RULING
_KR = TableClass.KEPT_RECORD
_GLOBAL_EMPTY = "global-empty on km_personal (km.pus.classification GLOBAL_EMPTY_TABLES): read from km, never written there"


# ---------------------------------------------------------------------------------------------------------------------
# THE REGISTRY
# ---------------------------------------------------------------------------------------------------------------------
REGISTRY: Final[tuple[TableEntry, ...]] = (
    # ---- the document's own rows and its passages (W11-DEL r1 I-1; A1, A2) -----------------------------------------
    _w(
        "job_llm_usage",
        _rule(
            f"{_RS}:rule_job_llm_usage",
            _B,
            10,
            "REM-3 (D-2133): the stored model-call BODIES of the document's "
            "jobs are deleted as derived text; the ledger row (counts, cost, ids) stays as audit",
        ),
        _rule(
            f"{_RP}:rule_job_llm_usage", _B, 10, "personal: the document's usage rows go (R-141b-5)"
        ),
    ),
    _w(
        "llm_call_journal",
        _rule(
            f"{_RS}:rule_llm_call_journal",
            _B,
            12,
            "OI-1323 (migration 0099): the per-job call journal's raw model answers and frozen prompt inputs of the "
            "document's jobs are derived text: both tables' rows are deleted",
        ),
        _keep(_NDD, _GLOBAL_EMPTY),
    ),
    _w(
        "llm_call_journal_inputs",
        _covered("llm_call_journal", "deleted by the call journal's rule (both tables)"),
        _keep(_NDD, _GLOBAL_EMPTY),
    ),
    _w(
        "decide_records",
        _rule(
            f"{_RS}:rule_decide_records",
            _B,
            15,
            "REM-1 / REM-3 (D-2133): a d3 recorder record is kept like an audit row (hashes, ids, outcomes), but its "
            "`state` (what the model is shown: a mention's context, a claim's passage lines) is derived text, NULLed",
        ),
        _keep(_NDD, _GLOBAL_EMPTY),
    ),
    _w(
        HOLD_TABLE,  # spelled only through km.orchestrator.hold (its lockstep pin)
        _rule(
            f"{_RS}:rule_hold_table",
            _B,
            20,
            "the document's operator holds go (foreign key to documents)",
        ),
        _rule(
            f"{_RP}:rule_hold_table",
            _B,
            20,
            "the document's operator holds go (foreign key to documents)",
        ),
    ),
    _w(
        "jobs",
        _rule(
            f"{_RS}:rule_jobs",
            _B,
            30,
            "the document's jobs of every status go (foreign key); a RUNNING one "
            "refuses the document before any write (CD-4)",
        ),
        _rule(
            f"{_RP}:rule_jobs",
            _B,
            30,
            "the document's jobs of every status go (the personal delete's step 2)",
        ),
    ),
    _w(
        "claim_sightings",
        _rule(
            f"{_RS}:rule_claim_sightings",
            _B,
            40,
            "A3.1: the document's sightings go (and by cascade those "
            "whose exemplar is a removed fact)",
        ),
        _rule(f"{_RP}:rule_claim_sightings", _B, 40, "A3.1: the document's sightings go"),
    ),
    _w(
        "extraction_passes",
        _rule(
            f"{_RS}:rule_extraction_passes",
            _B,
            50,
            "A3.1: the document's extraction passes go (no teardown "
            "deletes them today, W11-DEL r1 2.2)",
        ),
        _rule(f"{_RP}:rule_extraction_passes", _B, 50, "A3.1: the document's extraction passes go"),
    ),
    _w(
        "chunk_extractions",
        _rule(
            f"{_RS}:rule_chunk_extractions",
            _B,
            60,
            "A1.2: staged extractions keyed by a removed passage go",
        ),
        _rule(
            f"{_RP}:rule_chunk_extractions",
            _B,
            60,
            "A1.2: staged extractions keyed by a removed passage go",
        ),
    ),
    _w(
        "claims",
        _rule(
            f"{_RS}:rule_claims",
            _B,
            70,
            "A3.1, A3.3, A3.6: the document's facts go; claim counts follow; a "
            "surviving fact's human supersession pointer to a removed fact is NULLed and filed for a person",
        ),
        _rule(
            f"{_RP}:rule_claims",
            _B,
            70,
            "the document's facts go; inbound pointers NULLed; claim counts follow",
        ),
    ),
    _w(
        "relations",
        _rule(
            f"{_RS}:rule_relations",
            _B,
            80,
            "A3.1: the document's relations go; both ends are in the scope (A38.3)",
        ),
        _rule(f"{_RP}:rule_relations", _B, 80, "the document's relations go"),
    ),
    _w(
        "entity_merge_unfiled",
        _rule(
            f"{_RS}:rule_entity_merge_unfiled",
            _B,
            90,
            "A1.2: unfiled merge rows naming the document or a removed passage go",
        ),
        _rule(
            f"{_RP}:rule_entity_merge_unfiled",
            _B,
            90,
            "the document's unfiled merge rows go (a retired entity's go with it)",
        ),
    ),
    _w(
        "chunk_kw_tv",
        _rule(f"{_RS}:rule_chunk_kw_tv", _B, 100, "A1.2: keyword vectors of a removed passage go"),
        _rule(f"{_RP}:rule_chunk_kw_tv", _B, 100, "keyword vectors of a removed passage go"),
    ),
    _w(
        "chunks",
        _rule(
            f"{_RS}:rule_chunks",
            _B,
            110,
            "A1.1, A2.1 (R-145-87 (1), (2)): the passages go, and their vectors with the rows",
        ),
        _rule(f"{_RP}:rule_chunks", _B, 110, "the passages go, and their vectors with the rows"),
    ),
    _w(
        "doc_regions",
        _rule(f"{_RS}:rule_doc_regions", _B, 120, "the document's region rows go"),
        _rule(f"{_RP}:rule_doc_regions", _B, 120, "the document's region rows go"),
    ),
    _w(
        "doc_links",
        _rule(
            f"{_RS}:rule_doc_links",
            _B,
            130,
            "links on either side go; an attachment child goes with its "
            "parent unless another kept document links it (CD-3)",
        ),
        _rule(f"{_RP}:rule_doc_links", _B, 130, "links on either side of the document go"),
    ),
    _w(
        "doc_flags",
        None,
        _rule(f"{_RP}:rule_doc_flags", _B, 125, "the document's flags go (overlay table)"),
        _PERS_ONLY,
    ),
    _w(
        "personal_folder_files",
        None,
        _rule(
            f"{_RP}:rule_personal_folder_files",
            _B,
            126,
            "the document's folder rows go (the folder stays)",
        ),
        _PERS_ONLY,
    ),
    _w(
        "documents",
        _rule(
            f"{_RS}:rule_documents",
            _B,
            140,
            "R-147-71: the row is DELETED (ACT-I keeps it); every "
            "supersession or kept-version pointer naming it is NULLed first (DK 1.9 POINTERS)",
        ),
        _rule(
            f"{_RP}:rule_documents",
            _B,
            140,
            "the row is deleted; a superseding document loses its pointer",
        ),
    ),
    # ---- recomputation ----------------------------------------------------------------------------------------------
    _w(
        "clusters",
        _rule(
            f"{_RS}:rule_clusters",
            _A,
            10,
            "A3.2: a cluster that held a removed fact is recomputed through the "
            "contract's one entry, or deleted when empty",
        ),
        _rule(f"{_RP}:rule_clusters", _A, 10, "an emptied cluster goes; the others are recomputed"),
    ),
    _w(
        "review_items",
        _rule(
            f"{_RS}:rule_review_items",
            _A,
            60,
            "A3.10: an open item naming a removed document, passage, fact or "
            "relation, a retired entity or a retracted tension is machine-closed (auto_resolved), never "
            "'decided'; the pointer items this removal files stay open",
        ),
        _rule(
            f"{_RP}:rule_review_items",
            _A,
            30,
            "personal: items naming anything that is gone are deleted",
        ),
    ),
    _w(
        "conflict_coverage",
        _keep(
            _KR,
            "SHARED: a measurement of the conflict plane per subject (ids, counts, shas, closed words; migration "
            "0096); a removal's facts leave the subject OWED by the read, and the next pass rewrites the row",
        ),
        _keep(_NDD, _GLOBAL_EMPTY),
    ),
    _w(
        "conflict_sweeps",
        _keep(
            _KR,
            "SHARED: the conflict plane's sweep ledger (a sha, a reason, a cursor that is an entity id, counts; "
            "migration 0098): no document id, nothing of a document's",
        ),
        _keep(_NDD, _GLOBAL_EMPTY),
    ),
    _w(
        "semantic_verdicts",
        _keep(
            _KR,
            "SHARED: a machine verdict on a tension, kept like the tension it judged (tensions are never "
            "deleted, INV.03); ids, verdicts and votes",
        ),
        _rule(
            f"{_RP}:rule_semantic_verdicts",
            _A,
            45,
            "personal: the verdicts of a deleted tension and those that "
            "judged a deleted fact go (R-141b-17)",
        ),
    ),
    _w(
        "stores_mirror",
        None,
        _rule(
            f"{_RP}:rule_stores_mirror",
            _A,
            95,
            "personal: both mirror counters RECOMPUTED (CONTRACTS 4.5)",
        ),
        _PERS_ONLY,
    ),
    # ---- today's tables a K3 lane writes: the SHARED rule is the K3 lane's (the contract's K3_RULES) -----------------
    TableEntry(
        "entities",
        "K3-L2",
        _BOTH,
        _k3(
            "standing_rule",
            20,
            "AL-2.1 .. AL-2.8 (R-147-79): standing recomputed; a row left with no "
            "fact AND no relation is RETIRED (never deleted on the shared store), with the kept-set closure",
        ),
        _rule(
            f"{_RP}:rule_entities",
            _A,
            20,
            "AL-2.2 (R-147-79): personal stores keep their hard delete, W11-DEL's PERMANENT rule: L2's standing rule "
            "returns the set, this rule deletes the rows, their aliases, pages and revisions, and what names them",
        ),
    ),
    TableEntry(
        "entity_aliases",
        "K3-L2",
        _BOTH,
        _covered("entities", "the standing rule's: a retired row's alias rows go by it (DK 1.2)"),
        _covered("entities", "a retired entity's aliases go inside the retirement's hard delete"),
    ),
    TableEntry(
        "tensions",
        "K3-L5",
        _BOTH,
        _k3(
            "conflicts_rule",
            50,
            "AL-5.1 (R-147-82, INV.03): never deleted; a removed pole RETRACTS by "
            "the machine; a person's act is left to the person; with the conflict acts off it flags needs_reeval "
            "as today",
        ),
        _k3(
            "conflicts_rule",
            50,
            "personal: the tensions of a deleted fact go with the document (R-141b-17); those naming a "
            "retired entity went with it (rule_entities)",
            interim=f"{_RP}:interim_tensions",
        ),
    ),
    TableEntry(
        "pages",
        "K3-L6",
        _BOTH,
        _k3(
            "pages_rule",
            90,
            "AL-6.1 .. AL-6.9 (R-147-77): at commit every page whose current revision "
            "cites a removed row is unpublished and its rebuild queued, both ends of a removed relation included; "
            "pages LAST (P-4)",
        ),
        _k3(
            "pages_rule",
            90,
            "AL-6.7: the personal plane runs the same endings; today: the pages that "
            "cited a removed fact and every kept entity that lost one are queued for regeneration",
            interim=f"{_RP}:interim_pages",
        ),
    ),
    TableEntry(
        "page_revisions",
        "K3-L6",
        _BOTH,
        _covered(
            "pages",
            "R-147-73: old revisions are KEPT as history and shown 'source removed'; the page rule writes the "
            "revision columns MG-7 gives L6 (no delete: P-5)",
        ),
        _covered(
            "entities",
            "the revisions of a retired entity's page go inside the retirement's hard delete",
        ),
    ),
    # ---- kept by ruling ---------------------------------------------------------------------------------------------
    _w(
        "answers",
        _keep(_KBR, "R-147-72: past answers are kept and show 'source removed'"),
        _keep(
            _KBR,
            "personal: past answers keep their citations and render 'source deleted' (pus delete)",
        ),
    ),
    _w(
        "retrieval_traces",
        _keep(_KBR, "R-147-72: the trace of a past answer is kept with it"),
        _keep(_KBR, "personal: kept with the answers (pus delete)"),
    ),
    _w(
        "conversation_sources",
        _keep(_KBR, "R-147-72: conversation sources are kept and show 'source removed'"),
        _keep(_KBR, "personal: kept with the conversations (pus delete)"),
    ),
    _w(
        "conversations",
        _keep(_KBR, "R-147-72: a user's conversations are kept with their sources"),
        _keep(_KBR, "personal: kept (pus delete)"),
    ),
    _w(
        "saved_answers",
        _keep(_KBR, "R-147-72: a saved past answer is kept"),
        _keep(_KBR, "personal: kept (pus delete)"),
    ),
    _w(
        "answer_verifications",
        _keep(_KBR, "R-147-72: the verification of a past answer is kept with it"),
        _keep(_NDD, _GLOBAL_EMPTY),
    ),
    _w(
        "audit_log",
        _keep(
            _KBR,
            "R-147-72: audit rows are kept until an age-off (none exists, DK N-16); the "
            "removal only inserts its own row (D-05)",
        ),
        _keep(_KBR, "personal: the store's audit log is kept; the delete inserts its own row"),
    ),
    # ---- records ----------------------------------------------------------------------------------------------------
    _w(
        "degradations",
        _keep(_KR, "a health event (class, subject id, numbers): kept like an audit row"),
        _keep(_KR, "a health event of the store: kept like an audit row"),
    ),
    _w(
        "ingest_session_metrics",
        _keep(_KR, "per-session counters (ids and numbers): kept like an audit row"),
        _keep(_NDD, _GLOBAL_EMPTY),
    ),
    _w(
        "personal_upload_sessions",
        None,
        _keep(_KR, "the upload record is kept (pus delete); it holds no content"),
        _PERS_ONLY,
    ),
    _w(
        "personal_upload_session_files",
        None,
        _keep(
            _KR,
            "the upload file record is kept; its document pointer is NULLed by its foreign key (SET NULL)",
        ),
        _PERS_ONLY,
    ),
    # ---- not derived from a document ------------------------------------------------------------------------------
    _w(
        "adjudication_gates",
        _keep(_NDD, "the adjudication gate's lit/dark rows"),
        _keep(_NDD, _GLOBAL_EMPTY),
    ),
    _w(
        "attributes",
        _keep(
            _NDD,
            "the attribute vocabulary: a name is not a document's (DK 1.9's property_map "
            "line by analogy)",
        ),
        _keep(
            _NDD, "the store's attribute vocabulary is kept, as the personal delete keeps it today"
        ),
    ),
    _w("config", _keep(_NDD, "the seeded configuration"), _keep(_NDD, _GLOBAL_EMPTY)),
    _w("embed_probe", _keep(_NDD, "the embedding canary's records"), _keep(_NDD, _GLOBAL_EMPTY)),
    _w("ingest_sessions", _keep(_NDD, "ingestion session bookkeeping"), _keep(_NDD, _GLOBAL_EMPTY)),
    _w(
        "reports",
        _keep(_NDD, "periodic reports of the store's aggregates"),
        _keep(_NDD, _GLOBAL_EMPTY),
    ),
    _w(
        "schema_migrations",
        _keep(_NDD, "the migration ledger"),
        _keep(_NDD, "the migration ledger (maint only)"),
    ),
    _w("sessions", _keep(_NDD, "login sessions"), _keep(_NDD, _GLOBAL_EMPTY)),
    _w("stores", _keep(_NDD, "the personal store directory"), _keep(_NDD, _GLOBAL_EMPTY)),
    _w("strata_gates", _keep(_NDD, "the gate cells' rows"), _keep(_NDD, _GLOBAL_EMPTY)),
    _w("users", _keep(_NDD, "the accounts"), _keep(_NDD, _GLOBAL_EMPTY)),
    _w(
        "personal_folders",
        None,
        _keep(_NDD, "a folder is the owner's, kept when its document goes"),
        _PERS_ONLY,
    ),
    _w(
        "conversation_list_v",
        _keep(TableClass.VIEW, "a view over conversations: holds no rows"),
        _keep(TableClass.VIEW, "a view over conversations: holds no rows"),
    ),
    _w(
        "personal_doc_status_v",
        None,
        _keep(TableClass.VIEW, "the overlay's document-status view: holds no rows"),
        _PERS_ONLY,
    ),
    # ---- the ten tables DESIGN-KG 2.1 adds (migrations 0081 .. 0085, 0088; PENDING until their rules merge) --------
    TableEntry(
        "entity_mentions",
        "K3-L2",
        _BOTH,
        _k3("mentions_rule", 65, "DK 1.9: the rows of a removed passage go with it"),
        _k3(
            "mentions_rule",
            65,
            "DK 1.9: the same (they hold the surface and the name key)",
        ),
        mg="MG-2",
    ),
    TableEntry(
        "link_candidates",
        "K3-L3b",
        _BOTH,
        _k3(
            "candidates_rule",
            66,
            "DK 1.9: a candidate with no evidence left is deleted, one with some is re-hashed",
        ),
        _keep(_NDD, _GLOBAL_EMPTY),
        mg="MG-4",
    ),
    TableEntry(
        "graph_replay_log",
        "K3-L9b",
        _BOTH,
        _k3(
            "replay_log_rule",
            95,
            "DK 1.9: the document's rows deleted; the table is emptied "
            "after the test switch by the runbook",
        ),
        _keep(_NDD, _GLOBAL_EMPTY),
        mg="MG-10",
    ),
    TableEntry(
        "admission_ledger",
        "K3-L2",
        _BOTH,
        _k3(
            "admission_ledger_rule",
            25,
            "REM-1 (D-2133): kept as a record; a before-image VECTOR of "
            "the removed document's rows is deleted; a new row records the retirement",
        ),
        _k3(
            "admission_ledger_rule",
            25,
            "DK 1.9 PERSONAL: rows whose name key or before-image came from the document go",
        ),
        mg="MG-3",
    ),
    TableEntry(
        "link_decisions",
        "K3-L3a",
        _BOTH,
        _k3(
            "decisions_rule",
            32,
            "REM-1 (D-2133): kept; a decision whose evidence is gone is "
            "EVIDENCE-LOST and its pair re-decided or unmerged by the merge's own record",
        ),
        _keep(_NDD, _GLOBAL_EMPTY),
        mg="MG-4",
    ),
    TableEntry(
        "entity_distinct",
        "K3-L3a",
        _BOTH,
        _k3(
            "distinct_rule",
            34,
            "REM-1 (D-2133): the row is kept; a MACHINE DIFFERENT grounded "
            "only in the removed document is evidence-lost and stops blocking; a person's keeps blocking",
        ),
        _keep(_NDD, _GLOBAL_EMPTY),
        mg="MG-4",
    ),
    TableEntry(
        "property_categories",
        "K3-L4",
        _BOTH,
        _keep(_NDD, "the property category vocabulary: a wording is not a document's (DK 1.9)"),
        _keep(_NDD, _GLOBAL_EMPTY),
        mg="MG-5",
    ),
    TableEntry(
        "property_map",
        "K3-L4",
        _BOTH,
        _keep(
            _NDD,
            "DK 1.9: the map keeps its row (a wording is not a document's); the claim columns go with the "
            "fact: the SHARED half of the contract's properties_rule is a recorded no-op, so it is not called",
        ),
        _k3(
            "properties_rule",
            40,
            "DK 1.9 PERSONAL: map rows used only by the deleted document go",
        ),
        mg="MG-5",
    ),
    TableEntry(
        "property_links",
        "K3-L5",
        _BOTH,
        _k3(
            "property_links_rule",
            40,
            "DK 1.9: a link whose evidence is all gone is deleted; its acts "
            "keep their ids and are re-evaluated",
        ),
        _keep(_NDD, _GLOBAL_EMPTY),
        mg="MG-5",
    ),
    TableEntry(
        "conflict_acts",
        "K3-L5",
        _BOTH,
        _covered(
            "tensions",
            "DK 1.9: kept (ids, enumerated values, before-images of ids); the conflict rule writes the "
            "retraction's act row",
        ),
        _keep(_NDD, _GLOBAL_EMPTY),
        mg="MG-6",
    ),
)

#: The PERSONAL rows that may be PENDING with no interim (the module docstring states the condition).
PERSONAL_PENDING_NO_INTERIM: Final = frozenset(
    {"entity_mentions", "admission_ledger", "property_map"}
)

_BY_TABLE: Final[Mapping[str, TableEntry]] = {e.table: e for e in REGISTRY}


def entry(table: str) -> TableEntry:
    """The registry row of ``table`` (``KeyError`` when unlisted)."""
    return _BY_TABLE[table]


# ---------------------------------------------------------------------------------------------------------------------
# resolution and the plan
# ---------------------------------------------------------------------------------------------------------------------
def resolve(path: str) -> Callable[..., object] | None:
    """The callable at ``package.module:function``, or ``None`` when the MODULE does not exist yet (PENDING).

    Only a ``ModuleNotFoundError`` naming that module or one of its parent packages reads as PENDING; any other
    import error, and a module that exists without the function, RAISE: a merged rule module that is broken must
    fail loudly, never read as "not merged yet"."""
    if not _PATH_RE.fullmatch(path):
        raise ValueError(f"not a rule path: {path!r}")
    mod_name, _, attr = path.partition(":")
    try:
        mod = importlib.import_module(mod_name)
    except ModuleNotFoundError as e:
        if e.name is not None and (mod_name == e.name or mod_name.startswith(e.name + ".")):
            return None
        raise
    fn = getattr(mod, attr, None)
    if fn is None or not callable(fn):
        raise AttributeError(f"{mod_name} has no callable {attr}")
    return fn


@dataclass(frozen=True)
class PlannedRule:
    """One table's rule in a policy's run order, resolved."""

    table: str
    owner: str
    phase: Phase
    ordinal: int
    path: str
    #: the rule's read (P-8), as a path
    read_path: str
    #: the rule, or None while PENDING
    fn: RemovalRule | None
    #: PERSONAL only: today's behaviour while ``fn`` is PENDING
    interim: RemovalRule | None
    interim_path: str | None

    @property
    def pending(self) -> bool:
        return self.fn is None

    def runnable(self) -> RemovalRule | None:
        """The function a run calls: the rule when live, else the interim (None: nothing runs for this row)."""
        return self.fn if self.fn is not None else self.interim


_PHASE_ORDER: Final = {Phase.BEFORE: 0, Phase.AFTER: 1}


def plan(policy: Policy, registry: Iterable[TableEntry] = REGISTRY) -> tuple[PlannedRule, ...]:
    """P-4: the policy's rules in their ONE total order (BEFORE by ordinal, then AFTER by ordinal), resolved now."""
    out: list[PlannedRule] = []
    for e in registry:
        d = e.disposition(policy)
        if d is None or d.kind is not TableClass.RULE:
            continue
        assert d.rule is not None and d.phase is not None and d.ordinal is not None
        fn = resolve(d.rule)
        interim = None
        if policy is Policy.PERSONAL and fn is None and d.interim is not None:
            interim = resolve(d.interim)
        out.append(
            PlannedRule(
                table=e.table,
                owner=e.owner,
                phase=d.phase,
                ordinal=d.ordinal,
                path=d.rule,
                read_path=d.read or "",
                fn=cast(RemovalRule | None, fn),
                interim=cast(RemovalRule | None, interim),
                interim_path=d.interim,
            )
        )
    out.sort(key=lambda p: (_PHASE_ORDER[p.phase], p.ordinal, p.table))
    return tuple(out)


def pending(policy: Policy, registry: Iterable[TableEntry] = REGISTRY) -> tuple[str, ...]:
    """The tables whose rule under ``policy`` is PENDING (its path does not import yet), sorted."""
    return tuple(sorted(p.table for p in plan(policy, registry) if p.pending))


def read_for(planned: PlannedRule) -> RuleRead | None:
    """P-8: the read of the function a run calls (the rule's, or the interim's while pending)."""
    if planned.fn is not None:
        path = planned.read_path
    elif planned.interim is not None:
        path = _read_of(planned.interim_path)
    else:
        return None
    assert path is not None
    return cast(RuleRead | None, resolve(path))


# ---------------------------------------------------------------------------------------------------------------------
# the census checks (the test's and the M1 packet's)
# ---------------------------------------------------------------------------------------------------------------------
_TBL_RE: Final = re.compile(r"^TBL (\S+)$", re.M)


def schema_tables(path: Path) -> frozenset[str]:
    """The tables (and views) of one expected-schema file (its ``TBL`` lines)."""
    return frozenset(_TBL_RE.findall(Path(path).read_text(encoding="utf-8")))


def census_problems(
    main: frozenset[str],
    personal: frozenset[str],
    *,
    removal_enabled: bool,
    registry: Iterable[TableEntry] = REGISTRY,
) -> list[str]:
    """Every way the registry fails the schemas (an empty list = the census holds). Names only, never data.

    * every table of each schema file has a row, with a disposition for that file's policy;
    * no row for a table in neither file;
    * COVERED names a RULE row of the same policy; an interim only on a PERSONAL K3 rule;
    * ordinals are unique per (policy, phase);
    * with ``removal_enabled``: no SHARED row is PENDING (P-2)."""
    rows = list(registry)
    problems: list[str] = []
    by_table: dict[str, TableEntry] = {}
    for e in rows:
        if e.table in by_table:
            problems.append(f"duplicate row: {e.table}")
        by_table[e.table] = e
    for policy, tables, schema in (
        (Policy.SHARED, main, MAIN),
        (Policy.PERSONAL, personal, PERSONAL_SCHEMA),
    ):
        for t in sorted(tables):
            e = by_table.get(t)
            if e is None:
                problems.append(f"unlisted table ({schema}): {t}")
                continue
            if e.disposition(policy) is None:
                problems.append(f"no {policy.value} disposition: {t}")
            if schema not in e.schemas:
                problems.append(f"row does not name its schema file ({schema}): {t}")
    for e in rows:
        in_files = {MAIN} if e.table in main else set()
        if e.table in personal:
            in_files.add(PERSONAL_SCHEMA)
        if not in_files:
            problems.append(f"row for a table in neither schema file: {e.table}")
        if e.owner not in K3_LANES and e.owner != W11DEL:
            problems.append(f"unknown owner {e.owner}: {e.table}")
        for policy in Policy:
            d = e.disposition(policy)
            if d is None:
                continue
            if d.kind is TableClass.COVERED:
                target = by_table.get(d.covered_by or "")
                td = target.disposition(policy) if target else None
                if td is None or td.kind is not TableClass.RULE:
                    problems.append(
                        f"{e.table}: covered_by {d.covered_by} is not a {policy.value} RULE"
                    )
            if d.interim is not None and (policy is not Policy.PERSONAL or e.owner not in K3_LANES):
                problems.append(f"{e.table}: an interim only on a PERSONAL K3 rule")
            if (
                d.kind is TableClass.RULE
                and e.owner == W11DEL
                and d.rule
                and not d.rule.startswith("km.removal.")
            ):
                problems.append(f"{e.table}: a W11-DEL rule lives in km.removal")
    seen: dict[tuple[Policy, Phase, int], str] = {}
    for e in rows:
        for policy in Policy:
            d = e.disposition(policy)
            if d is None or d.kind is not TableClass.RULE:
                continue
            assert d.phase is not None and d.ordinal is not None
            key = (policy, d.phase, d.ordinal)
            if key in seen:
                problems.append(
                    f"ordinal {d.ordinal} of {policy.value}/{d.phase.value} used twice: {seen[key]}, {e.table}"
                )
            seen[key] = e.table
    if removal_enabled:
        for t in pending(Policy.SHARED, rows):
            problems.append(f"[removal].enabled is on with a PENDING shared rule: {t}")
    return problems


__all__ = [
    "K3_LANES",
    "PERSONAL_PENDING_NO_INTERIM",
    "REGISTRY",
    "STANDING_RULE",
    "W11DEL",
    "Disposition",
    "PlannedRule",
    "TableClass",
    "TableEntry",
    "census_problems",
    "entry",
    "pending",
    "plan",
    "read_for",
    "resolve",
    "schema_tables",
]
