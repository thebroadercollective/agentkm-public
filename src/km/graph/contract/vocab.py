"""The closed vocabularies of the new graph's tables, stages, cells and levers (CF-1; CONTRACT-K3 section 3).

Every enumerated column of the ten new tables (migrations 0080 .. 0088) is closed HERE, in code, and never in a
CHECK list: a CHECK list would have to be dropped and re-added to admit a value, which INV.07 / DESIGN-KG A-4 forbid
(the pattern of migration 0074's header). The ONE exception is entities.standing, whose CHECK the design itself names
(2.1 MG-1); :data:`STANDINGS` is pinned to it by tests/unit/graph/test_schema_contract.py.

A writer validates a value with :func:`require`; a lane that needs a new value changes THIS module through lane L1
and the merge pre-screen (TST.07), never a string at a call site.
"""

from __future__ import annotations

from collections.abc import Iterable

from km.graph.errors import ContractViolation

__all__ = [
    "ADMISSION_VERDICTS",
    "ADMIT_CELLS",
    "AUDIT_ACTIONS",
    "CONFLICT_ACTS",
    "CONFLICT_GATE_KINDS",
    "DISTINCT_SOURCES",
    "GATE_BASES",
    "GENERATORS",
    "GRAPH_STAGES",
    "HANDOVER_GENERATORS",
    "HIDE_REASONS",
    "LINK_DECISION_MODES",
    "LINK_VERDICTS",
    "MACHINE_DECISION_MODES",
    "MACHINE_STATES",
    "MAP_METHOD_FIXED",
    "MAP_OUTCOMES",
    "MENTION_SOURCES",
    "MERGE_BY",
    "MERGE_CELLS",
    "MERGE_MODES",
    "NO_CELL",
    "OWED_NO_DECISION",
    "OWED_UNSURE",
    "PAGE_ENDINGS",
    "PAGE_STANDING_CLAUSES",
    "PAGE_STANDING_MODES",
    "PERSON_ACTS",
    "PERSON_MINT",
    "PERSON_MINT_REASONS",
    "PERSON_REVOKES",
    "PROPERTY_LINK_VERDICTS",
    "PROPERTY_VALUES",
    "REPLAY_KINDS",
    "RESIDUE_MODES",
    "STAGE_ADMIT",
    "STAGE_LINK",
    "STANDINGS",
    "STANDINGS_SCANNABLE",
    "SURFACE_TOO_LONG",
    "TERM_TREATMENTS",
    "UNMERGE_BY",
    "VERIFIER_VERDICTS",
    "VETOES",
    "is_map_method",
    "require",
]

# --- stages (DESIGN-KG 1.0 A-1; 1.12 WORKERS) -----------------------------------------------------------------------

#: The two new orchestrator stages, between ``relate`` and ``contradict`` in km.orchestrator.stages.ALL_STAGES.
STAGE_ADMIT = "admit"
STAGE_LINK = "link"
GRAPH_STAGES: tuple[str, ...] = (STAGE_ADMIT, STAGE_LINK)

# --- subjects (DESIGN-KG 1.2, 1.3, 1.4) -----------------------------------------------------------------------------

#: entities.standing (MG-1; the CHECK of migration 0080). NULL = no rule has read the row yet.
STANDINGS: tuple[str, ...] = ("entity", "term", "holder", "retired")
#: The standings a SCAN reader may list (the standing predicate, km.graph.contract.fragments); NULL rows pass too.
STANDINGS_SCANNABLE: tuple[str, ...] = ("entity", "term")
#: [graph].terms (BR-Q4; Q4 held for W2): how a 'term' row is treated. "entity" = today's behaviour.
TERM_TREATMENTS: tuple[str, ...] = ("entity", "apart", "holder")
#: entity_mentions.source (1.3). One row per (chunk, surface); when a surface is several of these in one chunk the
#: FIRST in this order is written (a fact's subject outranks a relation end, which outranks a listed-only surface).
MENTION_SOURCES: tuple[str, ...] = ("claim_subject", "relation_end", "listed_only")
#: The NAMED OUTCOME of a surface or name key over km.graph.contract.rows.MAX_SURFACE_BYTES: lane L2 counts it under
#: this label and writes no mention row (an alias row keeps its surface with name_key NULL).
SURFACE_TOO_LONG = "surface_too_long"
#: The NAMED OUTCOME of a surface whose name key is EMPTY (km.graph.contract.name_key gives '' for one made only of
#: dropped format characters): lane L2 counts it and writes no mention row (an alias row keeps name_key NULL).
EMPTY_NAME_KEY = "empty_name_key"
#: The NAMED OUTCOME of an entity with no alias row that has a name key (every alias over the bound, or rows from before
#: the keys): it is no side of a pair. Counted by lane L2 at a hand-over, by lane L3b in CandidateBatch.dropped and by
#: lane L3a before it builds a LinkSide.
NO_KEYED_ALIAS = "no_keyed_alias"
#: admission_ledger.verdict (1.4 STEP 1 / STEP 2; 1.2 DEMOTION AND PROMOTION, RETIREMENT). 'unsure' = the residue's
#: CANNOT TELL, which sets standing 'holder' (the split-over-merge side); 'residue_unread' = a residue row in a
#: 'rules' cell (no call; the row keeps the entity road); 'version_scope' = the version rule's bind (R-N1);
#: 'unretired' = a retirement undone (AL-2.1), its restored standing in the row's before_image.
ADMISSION_VERDICTS: tuple[str, ...] = (
    "entity",
    "term",
    "holder",
    "unsure",
    "retired",
    "unretired",
    "residue_unread",
    "version_scope",
)
#: [graph.admit.cells.<cell>].residue and admission_ledger.mode (1.4 A MODE PER CELL).
RESIDUE_MODES: tuple[str, ...] = ("rules", "shadow", "apply")
#: The R1-D1 cells of the admission residue (1.4; 'p_latin' = the pooled Latin group of R-147-46 row 2; 'other' =
#: every language of R-147-46 row 4). Each has one [graph.admit.cells.<cell>] table in km.toml.
ADMIT_CELLS: tuple[str, ...] = ("en", "ru", "zh", "fa", "es", "p_latin", "ar", "other")

# --- link (DESIGN-KG 1.5.3 .. 1.5.6, 1.5.6a .. c) ---------------------------------------------------------------------

#: The merge cells (1.5.6's table): same-language cells, 'latn_cyrl' = the Latin-Cyrillic cell (b), 'x_latin' =
#: row 5 (report only), 'x_zh' / 'x_fa' = the test-only cross-script cells (R-147-104). A pair with no cell here is
#: refused by V-CELL. Each has one [graph.merge.cells.<cell>] table in km.toml. The code table of cells with its
#: CELL_CERTIFICATES is lane L3a's (the successor of ADJUDICATION_LANGUAGES / ADJUDICATION_READY).
MERGE_CELLS: tuple[str, ...] = (
    "en",
    "ru",
    "latn_cyrl",
    "es",
    "p_latin",
    "zh",
    "fa",
    "ar",
    "other",
    "x_latin",
    "x_zh",
    "x_fa",
)
#: [graph.merge.cells.<cell>].mode (1.5.6): off = nothing decided; shadow = decided and logged, nothing merged.
MERGE_MODES: tuple[str, ...] = ("off", "shadow", "apply")
#: The modes a decision OF THE MACHINE is made under (an 'off' cell makes no decision): the only ones the plane writes.
MACHINE_DECISION_MODES: tuple[str, ...] = ("shadow", "apply")
#: link_decisions.mode. 'person' (CF-1d; FRAGMENT-P-ANCHOR r1.1 section 3 THE RECORD): ONE decision of a PERSON that two
#: rows differ, with its units (km.graph.contract.distinct.PersonRecord); its writer is lane L3a's
#: km.graph.link.distinct:record_person_different. EVERY COUNT OF THE PLANE BY MODE LEAVES IT OUT, as do the cache, the
#: removal rule of the two tables, the export and import of a rebuild's decisions (CONTRACT-K3 3.6, 3.8).
LINK_DECISION_MODES: tuple[str, ...] = (*MACHINE_DECISION_MODES, "person")
#: link_decisions.cell of a person's record whose two languages have no merge cell (no rule reads it).
NO_CELL = "none"
#: link_decisions.verdict (1.5.5): CANNOT TELL is recorded 'unsure'; a code veto records 'different' with its rule.
LINK_VERDICTS: tuple[str, ...] = ("same", "different", "unsure")
#: link_candidates.generator (1.5.3; review 5.6 G-HARDID). G-XLATE is NOT built (R-147-78 (3)); G-KEY is the J-K
#: join in resolve and writes no candidate (a key with two live entities is proposed as G-NAMESAKE, 1.5.2).
GENERATORS: tuple[str, ...] = (
    "g_loose",
    "g_stem",
    "g_trgm",
    "g_translit",
    "g_gloss",
    "g_vec",
    "g_family",
    "g_person",
    "g_acro",
    "g_subset",
    "g_version",
    "g_rename",
    "g_namesake",
    "g_hardid",
    "g_owed",
)
#: The generators whose rows resolve and relate (lane L2) HAND OVER to the link stage through the contract's one
#: statement (km.graph.contract.fragments.INSERT_CANDIDATE_SQL); every other generator is lane L3b's but 'g_owed'.
#: 'g_owed' (FRAGMENT-P-ANCHOR r1.1 R-5; NOT a hand-over generator): a pair the BOTH-SIDES rule owes before the link stage
#: applies a SAME under a person's ANCHORED record (km.graph.contract.distinct.both_sides_owed), written by lane L3a
#: through the same statement where the pair has no candidate row yet, and decided in the plan's next round.
HANDOVER_GENERATORS: tuple[str, ...] = ("g_namesake", "g_hardid")
#: link_decisions.veto (1.5.4): the code vetoes, each recording DIFFERENT-BY-RULE.
VETOES: tuple[str, ...] = (
    "v_id",
    "v_desig",
    "v_year",
    "v_part",
    "v_doc",
    "v_diff",
    "v_human",
    "v_hold",
    "v_cell",
)
#: entity_distinct.source (1.5.4 V-DIFF; 1.9 r1.4): a MACHINE row ('decision', 'veto') may become EVIDENCE-LOST;
#: a 'person' row stands while its RECORD is not revoked (its decision_id's link_decisions row, mode 'person',
#: reverted_audit_id NULL), whatever evidence_lost_at says. What a row binds: km.graph.contract.distinct.
DISTINCT_SOURCES: tuple[str, ...] = ("decision", "veto", "person")

# --- a person's 'these two are different' (FRAGMENT-P-ANCHOR r1.1; CONTRACT-K3 3.7, 3.8 THE ANCHOR) ---------------------

#: The acts of a PERSON that write a record (link_decisions mode 'person'; its evidence's "act"): his unmerge, his detach,
#: his ONE reject of an entity_merge item, and the SUCCESSOR his merge of a part writes. The undoing of a run, a batch
#: reject, a batch accept and every act of the machine write none, whoever typed the command.
PERSON_ACTS: tuple[str, ...] = ("unmerge", "detach", "reject", "merge")
#: Who decided a MERGE (km.claims.merge:merge_entities ``by``, written into the 'entity.merge' audit ref): 'person' (somebody
#: decided about these two things; never refused) or 'machine' (the machine or a deterministic rule; refused with
#: km.graph.errors.MergeRefusedByPerson where the two carry the two sides of a standing record). REQUIRED, no default.
MERGE_BY: tuple[str, ...] = ("person", "machine")
#: Who decided an UNMERGE (km.claims.merge:unmerge_entities ``by``, written into the 'entity.unmerge' audit ref):
#: 'person' (writes a record), 'run' (one act over many merges: a campaign's or a repair's reversal, no decision about the
#: pair) or 'machine'. REQUIRED, no default.
UNMERGE_BY: tuple[str, ...] = ("person", "run", "machine")
#: How a person's record was revoked: the ``by`` of its 'entity.distinct.revoke' audit row. 'merge' = his merge of the WHOLE
#: of his two; 'word' = an id he named in `lift`; 'successor' = a part changed sides (a successor record replaces it);
#: 'undone' = his unmerge of that merge took the successor back; 'command' = revoke_person_different.
PERSON_REVOKES: tuple[str, ...] = ("merge", "word", "successor", "undone", "command")
#: LANE L2's ONE LABEL for a surface minted because of a person's record (3.8 KEY JOIN; NOTES (a)), with its reason
#: sub-counts: the unit stop, the closed name (a WIDE record's row of equal keys), the guard under an ANCHORED record's row of
#: equal keys with one live holder, the commit's own batch (a row minted alone because this commit's earlier write made it
#: carry the other side). km.graph.contract.distinct.KeyJoin.why gives the first three.
PERSON_MINT = "minted_under_person"
PERSON_MINT_REASONS: tuple[str, ...] = ("unit_stop", "closed_name", "guard", "own_batch")
#: LANE L3a's TWO LABELS for the both-sides rule (R-5): a SAME not applied because a pair it owes has no DIFFERENT (counted
#: unsure, kept apart, asked again each time, never remembered), and its sub-label where no DIFFERENT can stand there (the
#: other row a 'holder', or the owed pair in a cell that does not apply).
OWED_UNSURE = "not_applied.owed"
OWED_NO_DECISION = "not_applied.owed.no_decision"
#: The two ways a cell's km.adjudication_gates row is lit, told apart by its evidence (1.5.6).
GATE_BASES: tuple[str, ...] = ("certificate", "test_switch")

# --- properties and the hide (DESIGN-KG 1.7) --------------------------------------------------------------------------

#: property_categories.value.
PROPERTY_VALUES: tuple[str, ...] = ("HIGH", "LOW", "UNRATED")
#: property_map.outcome: a category (category_id set) or one of the two non-categories (never hidden).
MAP_OUTCOMES: tuple[str, ...] = ("category", "ambiguous", "unclassed")
#: The fixed values of [graph.property].method / property_map.method; a mapper is 'mapper:<endpoint name>'.
#: 'off' (the landing value of the lever only; never written to property_map) = the mapping step does not run.
#: property_map.method alone also takes 'label': a wording the labelled check confirmed (km.graph.properties.wordmap:LABEL).
MAP_METHOD_FIXED: tuple[str, ...] = ("off", "rule", "extractor")
#: claims.hidden_by reasons (the pattern of claims.advisory_reason).
HIDE_REASONS: tuple[str, ...] = ("low_value_category", "unresolved_reference")
#: property_links.verdict (PL-1).
PROPERTY_LINK_VERDICTS: tuple[str, ...] = ("same", "different", "unsure")

# --- conflicts (DESIGN-KG 1.8) ----------------------------------------------------------------------------------------

#: conflict_acts.act (1.8.1 D-4, R-147-43).
CONFLICT_ACTS: tuple[str, ...] = ("M-1", "M-2", "M-3", "M-4", "M-5", "M-6")
#: tensions.machine_state (1.8.2): M-1 set_aside, M-5 held, M-2 disclosed, M-3 preferred, M-4 superseded.
MACHINE_STATES: tuple[str, ...] = ("set_aside", "held", "disclosed", "preferred", "superseded")
#: conflict_acts.verdict (1.8.1 D-3): the verifier's three answers.
VERIFIER_VERDICTS: tuple[str, ...] = ("genuine", "not", "cannot_tell")
#: The three gate scopes per cell: 'conflict:<cell>:<kind>' (1.8.4).
CONFLICT_GATE_KINDS: tuple[str, ...] = ("act", "show", "supersede")

# --- pages (DESIGN-KG 1.6) ---------------------------------------------------------------------------------------------

#: [graph.pages].standing (1.6 THE PRECONDITION: "off" | "on", default OFF).
PAGE_STANDING_MODES: tuple[str, ...] = ("off", "on")
#: page_revisions.standing_clauses: the page-standing clause(s) that held.
PAGE_STANDING_CLAUSES: tuple[str, ...] = ("P-a", "P-b", "P-c", "P-d", "P-e")
#: The two new non-publishing endings of the page generator (1.6 (i), (ii); RC-1 R-147-77).
PAGE_ENDINGS: tuple[str, ...] = ("no_page_standing", "below_off_floor")

# --- the rebuild (DESIGN-KG 1.11) -------------------------------------------------------------------------------------

#: graph_replay_log.kind (MG-10).
REPLAY_KINDS: tuple[str, ...] = ("mint", "vector", "guard", "gvec")

# --- audit (DESIGN-KG 2.1 NO MIGRATION: new action strings in km.audit_log) -------------------------------------------

#: The audit actions the graph adds (ids only in their refs: no name or text is copied into an audit row, AL-2.8).
AUDIT_ACTIONS: tuple[str, ...] = (
    "entity.detach",
    "entity.retire",
    "entity.unretire",
    "conflict.supply",
    "graph.replay",
    # a person's record written {decision_id, entity_a, entity_b, act, act_ref, replaces, rows, units_a, units_b (counts)},
    # and revoked {decision_id, by (PERSON_REVOKES), merge_audit_id} (FRAGMENT-P-ANCHOR r1.1 section 3 AUDIT)
    "entity.distinct.record",
    "entity.distinct.revoke",
)


def is_map_method(value: str) -> bool:
    """True iff ``value`` is a [graph.property].method value: a fixed one, 'mapper:<endpoint>' with a non-empty
    endpoint name (an endpoint NAME, never a model name: R-146-14), or 'rule+mapper:<endpoint>' (OQ-12 (c): the rules,
    then the model for what they do not name)."""
    if value in MAP_METHOD_FIXED:
        return True
    value = value.removeprefix("rule+")
    prefix = "mapper:"
    return value.startswith(prefix) and len(value) > len(prefix) and ":" not in value[len(prefix) :]


def require(value: str | None, allowed: Iterable[str], what: str) -> str:
    """Return ``value`` if it is one of ``allowed``; raise :class:`~km.graph.errors.ContractViolation` naming
    ``what`` otherwise (the value itself is NOT echoed: it may be corpus text)."""
    allowed_t = tuple(allowed)
    if value is None or value not in allowed_t:
        raise ContractViolation(f"{what}: not one of the {len(allowed_t)} contract values")
    return value
