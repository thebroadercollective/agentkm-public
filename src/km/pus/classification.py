"""The PUS table classification for ``km_personal`` (DESIGN §7.1; plan T1.3).

Every table in ``km_personal``'s ``km`` schema is in exactly ONE class:

* ``RLS_TABLES`` — store-scoped content: ``store_id`` column defaulting to ``km.current_store()``,
  ROW LEVEL SECURITY enabled with the ``store_isolation`` policy, explicit DML grants to the app
  role (``km_pus``).
* ``NO_RLS_TABLES`` — carry ``store_id`` but are read pre-scope (the job claim, fairness, the
  figure-deferred and frozen flags): ids, counters and flags only; DML grants, no RLS.
* ``GLOBAL_EMPTY_TABLES`` — exist by the shared schema but are read from ``km`` (§1.7); emptied by
  the fan-out and NOT granted to the app role, so a mis-routed read fails loudly.
* ``MAINT_ONLY_TABLES`` — bookkeeping only the owner role touches.
* ``INVOKER_VIEWS`` — views of the main chain and of the overlay, ``security_invoker`` set and SELECT granted
  (base-table RLS applies).

It also names the SECURITY DEFINER functions the overlay may hold, each with its own rule (``DEFINER_RULES``), and
the main-chain index the overlay drops (``ABSENT_INDEXES``).

There is no ``ALTER DEFAULT PRIVILEGES``: a table missing from every class has no grant, so it is
unreadable to the app (fail-closed) and the lockstep check (km.pus.lockstep) names it.

This module is the single source of truth: the overlay SQL's arrays are pinned to it by
tests/unit/test_pus_classification.py, the lockstep check reads it, and the fan-out TRUNCATE is
printed from it (``python -m km.pus.classification --truncate``).
"""

from __future__ import annotations

import sys
from dataclasses import dataclass

from km.orchestrator.hold import HOLD_TABLE

#: The four tables whose ``store_id`` arrives from main-chain migration 0067 (DEFAULT 'corpus' +
#: a named CHECK) and whose narrow unique the overlay drops (DESIGN §7.2 table).
F8_TABLES: frozenset[str] = frozenset({"tensions", "semantic_verdicts", "attributes", "jobs"})

#: Tables the overlay itself creates (they exist only in km_personal).
OVERLAY_TABLES: frozenset[str] = frozenset(
    {
        "doc_flags",
        "stores_mirror",
        "personal_upload_sessions",
        "personal_upload_session_files",
        "personal_folders",
        "personal_folder_files",
    }
)

#: Views the overlay itself creates (they exist only in km_personal). Each is also in ``INVOKER_VIEWS``.
OVERLAY_VIEWS: frozenset[str] = frozenset({"personal_doc_status_v"})

RLS_TABLES: frozenset[str] = frozenset(
    {
        "documents",
        "doc_links",
        "doc_regions",
        "chunks",
        "entities",
        "entity_aliases",
        "attributes",
        "relations",
        "claims",
        "clusters",
        "tensions",
        "pages",
        "page_revisions",
        "review_items",
        "retrieval_traces",
        "answers",
        "audit_log",
        "chunk_extractions",
        "claim_sightings",
        "extraction_passes",
        "degradations",
        "semantic_verdicts",
        "entity_merge_unfiled",
        "chunk_kw_tv",
        "saved_answers",
        "conversations",
        "conversation_sources",
        "personal_upload_sessions",
        "personal_upload_session_files",
        "personal_folders",
        "personal_folder_files",
        # Session 147 K3 lane L1a (CF-1; DESIGN-KG r1.5 2.1's last column "yes"; overlay personal/0005): the new
        # graph's three store-scoped twins. entity_mentions (MG-2) and admission_ledger (MG-3) hold a store's own
        # surfaces, name keys and verdicts; property_map (MG-5) is "the store's own" wording map.
        "entity_mentions",
        "admission_ledger",
        "property_map",
    }
)

NO_RLS_TABLES: frozenset[str] = frozenset(
    {"jobs", HOLD_TABLE, "job_llm_usage", "doc_flags", "stores_mirror"}
)

#: No-RLS tables that are read pre-scope and must never carry text beyond their ``store_id``
#: (r4 N2): the lockstep check fails if either gains a text/jsonb column.
PRE_SCOPE_NUMERIC_ONLY: frozenset[str] = frozenset({"doc_flags", "stores_mirror"})

GLOBAL_EMPTY_TABLES: frozenset[str] = frozenset(
    {
        "config",
        "strata_gates",
        "users",
        "sessions",
        "reports",
        "embed_probe",
        "adjudication_gates",
        "ingest_sessions",
        "ingest_session_metrics",
        "answer_verifications",
        "stores",
        # Session 143 lane s143-d3rec (migration 0074; review Q2): the d3 recorders' queue + sink. Corpus-plane
        # bookkeeping only: the hooks test the plane first and issue no statement on the personal plane, and a
        # stray personal write fails closed (no app grant).
        "decide_records",
        # Session 147 K3 lane L1a (CF-1; DESIGN-KG r1.5 2.1's last column "no"; R-147-80: only code stages run on a
        # personal store). The merge plane (MG-4), the conflict plane's links and acts (MG-5, MG-6; OPEN POINT M-1
        # read as "acts off there", CONTRACT-K3 section 2.2) and the rebuild's replay log (MG-10) never run there;
        # the category list (MG-5) is SHARED content read from km. No store-scoped table holds a foreign key to any
        # of them, so the fan-out's TRUNCATE needs no CASCADE (the keys among them are truncated together).
        "link_candidates",
        "link_decisions",
        "entity_distinct",
        "property_categories",
        "property_links",
        "conflict_acts",
        "graph_replay_log",
        # Session 147 lane s147-contra (migration 0096, D-IMPL-454): the conflict plane's coverage. No conflict checking
        # on a personal store (R-147-287 O-5; the plane guard C-0), so nothing writes it there.
        "conflict_coverage",
        # Session 147 lane s147-p1b (migration 0098, D-IMPL-456): the conflict plane's sweeps. No conflict checking on a
        # personal store (R-147-287 O-5; the plane guard C-0), so nothing writes it there.
        "conflict_sweeps",
        # Session 147 lane s147-oi1323 (migration 0099, D-IMPL-457): the per-job call journal. It attaches to CORPUS
        # jobs only (km.orchestrator.core._open_journal: a personal job never journals), so nothing writes it there and
        # a stray personal write fails closed (no app grant).
        "llm_call_journal",
        "llm_call_journal_inputs",
    }
)

MAINT_ONLY_TABLES: frozenset[str] = frozenset({"schema_migrations"})

#: Views of the main chain (DESIGN §7.1 row "conversations (0063/0064) yes / RLS") and the overlay's own
#: document-status view (overlay 0003 section 5; CONTRACTS.md section 2.3). A view runs with
#: its OWNER's privileges unless ``security_invoker`` is set, and the owner bypasses RLS: the overlay
#: sets ``security_invoker = true`` and grants SELECT only, so the RLS of the view's base tables
#: applies to the app role. The lockstep check fails on any km view outside this set, on one without
#: ``security_invoker``, and on any non-SELECT app grant.
INVOKER_VIEWS: frozenset[str] = frozenset({"conversation_list_v", "personal_doc_status_v"})

ALL_CLASSIFIED: frozenset[str] = (
    RLS_TABLES | NO_RLS_TABLES | GLOBAL_EMPTY_TABLES | MAINT_ONLY_TABLES | INVOKER_VIEWS
)


@dataclass(frozen=True)
class DefinerRule:
    """What ONE allowed SECURITY DEFINER function may return, and the search path it is pinned to.

    A definer runs with its owner's rights, and the owner is not subject to row-level security: whatever such
    a function returns leaves the store boundary. So each one is allowed by name, with its own rule
    (docs/plans/session-142/pus/CONTRACTS.md section 2.5; DESIGN mismatch M7)."""

    #: the exact result columns ``(name, type)`` in order; ``None`` when only the TYPES are pinned
    columns: tuple[tuple[str, str], ...] | None
    #: the column types the result may carry when ``columns`` is ``None`` (``format_type`` spelling)
    types: frozenset[str]
    #: the function's pinned ``search_path``, as the catalog holds it: ``pg_temp`` named, and last
    search_path: str
    #: why the result cannot carry a user's content
    why: str


_UUID_REAL_WHY = "ids and a rank only; the caller reads everything else under row-level security"

#: The SECURITY DEFINER functions allowed in km_personal, each with its rule (overlay 0003 sections 6 and 7).
#: Any other definer is a lockstep finding, and so is an allowed one whose result or search path drifts.
DEFINER_RULES: dict[str, DefinerRule] = {
    "store_stats": DefinerRule(
        columns=None,
        types=frozenset({"bigint", "integer", "timestamp with time zone"}),
        search_path="pg_catalog, km, pg_temp",
        why="numbers and timestamps only",
    ),
    "store_failures": DefinerRule(
        columns=(("stage", "text"), ("reason_code", "text"), ("n", "bigint")),
        types=frozenset(),
        search_path="pg_catalog, km, pg_temp",
        why="the fixed three columns; the two text columns carry codes only (the function buckets anything else)",
    ),
    "personal_fts": DefinerRule(
        columns=(("chunk_id", "uuid"), ("score", "real")),
        types=frozenset(),
        search_path="pg_catalog, pg_temp",
        why=_UUID_REAL_WHY,
    ),
    "personal_kw_candidates": DefinerRule(
        columns=(("chunk_id", "uuid"), ("flat_rank", "real")),
        types=frozenset(),
        search_path="pg_catalog, pg_temp",
        why=_UUID_REAL_WHY,
    ),
}

#: The names of the allowed SECURITY DEFINER functions.
DEFINER_FUNCTIONS: frozenset[str] = frozenset(DEFINER_RULES)

#: An index of the main chain that must NOT exist in km_personal: overlay 0003 drops the shared page HNSW (with
#: it present the planner kept it on the largest store; every personal page read uses the store's own index).
ABSENT_INDEXES: frozenset[str] = frozenset({"pages_embedding_hnsw"})

#: Sequences owned by no table that the app role may use (the overlay grants each by name). A
#: table-owned sequence is granted iff its owning table is store-scoped; any other sequence is
#: fail-closed (no app grant). The lockstep check asserts both.
APP_STANDALONE_SEQUENCES: frozenset[str] = frozenset({"regen_rerun_seq"})


def truncate_statement() -> str:
    """The fan-out's step 3: empty every global-empty table (one statement, no CASCADE — no
    store-scoped table references a global-empty one, so a CASCADE could only ever hide a bug)."""
    return "TRUNCATE " + ", ".join(f"km.{t}" for t in sorted(GLOBAL_EMPTY_TABLES))


def main(argv: list[str]) -> int:
    if argv == ["--truncate"]:
        print(truncate_statement())
        return 0
    print("usage: python -m km.pus.classification --truncate", file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
