"""THE COLUMN LISTS of DESIGN-KG r1.5 section 2 as CF-1 landed them (CONTRACT-K3 section 2), each new table's class in
km_personal, and which migration carries which design id. Pinned against migrations/expected-schema.txt and
expected-schema-personal.txt by tests/unit/graph/test_schema_contract.py, so a drift between the contract and the DDL
fails a test. Data only.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

__all__ = [
    "MIGRATIONS",
    "NEW_COLUMNS",
    "NEW_TABLES",
    "PERSONAL_CLASS",
    "PERSONAL_OVERLAY",
]

#: The TEN new tables (2.1 THE SIZE) and their columns, in DDL order.
NEW_TABLES: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "entity_mentions": (
            "chunk_id",
            "surface",
            "entity_id",
            "doc_id",
            "language",
            "name_key",
            "kinds",
            "coarse_types",
            "passes",
            "n_records",
            "char_start",
            "char_end",
            "match_count",
            "source",
            "created_at",
            # 0092 (D-IMPL-446): only the automatic act still owning this row may undo it.
            "listed_attach_id",
        ),
        "admission_ledger": (
            "ledger_id",
            "entity_id",
            "name_key",
            "language",
            "verdict",
            "rule_id",
            "model_identity",
            "n_class",
            "cell",
            "mode",
            "evidence",
            "before_image",
            "before_vector",
            "version",
            "run_id",
            "decided_at",
        ),
        "link_candidates": (
            "candidate_id",
            "entity_a",
            "entity_b",
            "name_key_a",
            "name_key_b",
            "language_a",
            "language_b",
            "cell",
            "generator",
            "evidence",
            "evidence_chunk_ids",
            "evidence_hash",
            "score",
            "created_at",
            "updated_at",
        ),
        "link_decisions": (
            "decision_id",
            "candidate_id",
            "entity_a",
            "entity_b",
            "name_key_a",
            "name_key_b",
            "language_a",
            "language_b",
            "cell",
            "generators",
            "evidence",
            "evidence_chunk_ids",
            "evidence_hash",
            "verdict",
            "veto",
            "replicates",
            "config_sha",
            "scoring_sha",
            "engine_root",
            "mode",
            "merge_audit_id",
            "reverted_audit_id",
            "evidence_lost_at",
            "imported_from",
            "decided_at",
        ),
        "entity_distinct": (
            "distinct_id",
            "name_key_a",
            "name_key_b",
            "language_a",
            "language_b",
            "cell",
            "source",
            "decision_id",
            "actor",
            "evidence_chunk_ids",
            "recorded_at",
            "evidence_lost_at",
        ),
        "property_categories": (
            "category_id",
            "name",
            "category_group",
            "value",
            "multi_valued",
            "definition",
            "version",
        ),
        "property_map": (
            "store_id",
            "language",
            "norm_surface",
            "value_type",
            "outcome",
            "category_id",
            "canonical_property",
            "method",
            "version",
            "confidence",
            "mapped_at",
        ),
        "property_links": (
            "link_id",
            "entity_id",
            "language_a",
            "norm_surface_a",
            "language_b",
            "norm_surface_b",
            "category_group",
            "verdict",
            "act_id",
            "config_sha",
            "engine_root",
            "evidence",
            "evidence_chunk_ids",
            "actor",
            "created_at",
            "reverted_by",
        ),
        "conflict_acts": (
            "act_id",
            "tension_id",
            "act",
            "machine_class",
            "verdict",
            "config_sha",
            "engine_root",
            "evidence",
            "before_image",
            "link_id",
            "cell",
            "actor",
            "created_at",
            "reverted_by",
        ),
        "graph_replay_log": (
            "run_id",
            "kind",
            "lookup_key",
            "doc_id",
            "address",
            "input_sha256",
            "vector",
            "outcome",
            "recorded_at",
        ),
    }
)

#: The TWELVE new columns on existing tables (2.1 THE SIZE, as ruled by R-147-68 / R-147-70).
NEW_COLUMNS: tuple[str, ...] = (
    "entities.standing",
    "entity_aliases.name_key",
    "claims.subject_scope",
    "claims.property_category",
    "claims.hidden_by",
    "tensions.machine_state",
    "tensions.machine_class",
    "tensions.machine_act_id",
    "page_revisions.generator_root",
    "page_revisions.standing_clauses",
    "page_revisions.contributing_relation_ids",
    "documents.version_kept_of",
)

#: Each new table's class in km_personal (km.pus.classification): 'rls' = store-scoped by personal/0005 (2.1's last
#: column "yes"); 'global_empty' = exists through the main chain, never read or written there (2.1's "no", and the
#: shared category list read from km).
PERSONAL_CLASS: Mapping[str, str] = MappingProxyType(
    {
        "entity_mentions": "rls",
        "admission_ledger": "rls",
        "property_map": "rls",
        "link_candidates": "global_empty",
        "link_decisions": "global_empty",
        "entity_distinct": "global_empty",
        "property_categories": "global_empty",
        "property_links": "global_empty",
        "conflict_acts": "global_empty",
        "graph_replay_log": "global_empty",
    }
)

#: Design id -> the main-chain file that carries it (PLAN-K3 r0 PC-9: one file per MG id; MG-9 is VOID, R-147-71).
MIGRATIONS: Mapping[str, str] = MappingProxyType(
    {
        "MG-1": "0080_graph_entities_standing.sql",
        "MG-2": "0081_graph_entity_mentions.sql",
        "MG-3": "0082_graph_admission_ledger.sql",
        "MG-4": "0083_graph_link_tables.sql",
        "MG-5": "0084_graph_properties.sql",
        "MG-6": "0085_graph_conflict_acts.sql",
        "MG-7": "0086_graph_page_revisions.sql",
        "MG-8": "0087_graph_documents_version_kept_of.sql",
        "MG-10": "0088_graph_replay_log.sql",
    }
)

#: The ONE personal overlay file for all of the above (store-scoping + the re-created status function).
PERSONAL_OVERLAY = "personal/0005_graph_store_scope.sql"
