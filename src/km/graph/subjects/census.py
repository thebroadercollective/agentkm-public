"""THE READER CENSUS OF SUBJECT ROWS (DESIGN-KG r1.6 1.2 THE ONE ENFORCEMENT POINT; PLAN-W11DEL r1 AL-2.3, AL-2.4): every
statement of the product that reads km.entities, and what it does about a row that is a 'holder' or 'retired'.
tests/unit/graph/subjects/test_reader_census.py finds the statements in the source and fails on one this registry does not
name, on a row it names that the source no longer has, and on a reader of lane L2's own files that must carry the
predicate and does not.

  BY_ID      it holds the row's id already (a route by id, an audit, a decision, a job): exempt (1.2 FOUND-BY-ID).
  ROUTE      the row is FOUND only through what a holder and a retired row do not have (1.2 H-2 .. H-4): its alias rows
             (an inner join from km.entity_aliases), its description vector (``description_embedding IS NOT NULL`` or an
             equality on it), its identifiers (``identifiers @> ...``) or its page. Closed by structure.
  SCAN       it lists rows by name, by class or by a count of all rows: it must carry the STANDING PREDICATE
             (km.graph.contract.fragments.standing_predicate) ``needs`` times.
  TRAVERSAL  it reaches a row by a join from km.relations or km.tensions (a one-hop reader): the predicate on the FAR end.
  STORE      it keeps, writes, moves, counts or repairs rows (the merge plane, the removal, a census, a health count): a
             holder or a retired row is a row there.

WHETHER A SCAN OR TRAVERSAL READER CARRIES THE PREDICATE IS READ FROM ITS SOURCE, here: a reader in ANOTHER lane's file
that does not yet is WAITING (that lane fixes it against this registry, DESIGN-KG 5.2 L2; PLAN-W11DEL r1 AL-2.3) and is
listed by :func:`pending`. While one waits, the AUTOMATIC retirement refuses (:func:`require_ready`; AL-2.4: a retired row
must be skipped by EVERY reader before [removal].retire_unevidenced may act). A reader of lane L2's own files never
waits: the test fails instead.

A row's ``path`` is relative to src/km; ``name`` is the function, or the module-level name, that holds the statement
(km.graph.properties.readers' rule, reused)."""

from __future__ import annotations

import ast
import enum
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Final

from km.graph.errors import ContractViolation

__all__ = [
    "INDIRECT",
    "L2_FILES",
    "READERS",
    "READS",
    "Kind",
    "Reader",
    "carries",
    "named_reads",
    "pending",
    "require_ready",
]

SRC = Path(__file__).resolve().parents[2]

READS = re.compile(r"\b(?:FROM|JOIN|UPDATE|INTO|USING)\s+(?:ONLY\s+)?km\.entities\b", re.IGNORECASE)
#: what counts as carrying the predicate in a statement's source: the fragment's call, or the key-holders statement
#: that embeds it
PREDICATES: Final = ("standing_predicate(", "key_holders_sql(")


class Kind(enum.StrEnum):
    BY_ID = "by_id"
    ROUTE = "route"
    SCAN = "scan"
    TRAVERSAL = "traversal"
    STORE = "store"


@dataclass(frozen=True)
class Reader:
    kind: Kind
    owner: str
    why: str
    #: SCAN / TRAVERSAL: how many times the predicate must stand in the statement's function or constant
    needs: int = 1
    #: a statement with a placeholder that ONE function formats the predicate into: the predicate is counted in THAT
    #: function's source, which must name the statement (lane L6's page standing, P-c)
    at: str | None = None


#: The files lane L2 owns (PLAN-K3 r1 3.2 L2 OWNS; PC-11: of extract.py only _load_known_concepts): a SCAN or
#: TRAVERSAL reader here never waits.
L2_FILES: Final = frozenset(
    {
        "claims/resolve.py",
        "claims/relate.py",
        "claims/blocking.py",
        "claims/decide.py",
        "claims/entity_dedup.py",
        "claims/hardid.py",
        "claims/translit_bind.py",
        "claims/cross_lingual.py",
        "claims/designator_split.py",
        "claims/false_merge_census.py",
        "claims/format_twin_repair.py",
        "claims/twin_sweep.py",
        "claims/extract.py",
        "api/entities.py",
        "api/entity_view.py",
        "api/disagreements.py",
        "health/checks/pipeline.py",
        "common/embed_dupscan.py",
    }
)


def _r(kind: Kind, owner: str, why: str, needs: int = 1, at: str | None = None) -> Reader:
    return Reader(kind, owner, why, needs, at)


_B, _R, _S, _T, _W = Kind.BY_ID, Kind.ROUTE, Kind.SCAN, Kind.TRAVERSAL, Kind.STORE
_ALIAS = "found through its alias rows (inner join from km.entity_aliases)"
_VEC = "found through its description vector (IS NOT NULL / an equality on it)"
_WRITE = "writes the row"
_MERGE = "the merge plane: the rows of one merge or unmerge"
L3A: Final = "L3a"
_RM = "the removal routine: the rows of the removed document"

#: (path, function or constant) -> what it is. Every statement that reads km.entities.
READERS: Mapping[tuple[str, str], Reader] = {
    # ---- lane L2 ----------------------------------------------------------------------------------------------------
    ("api/disagreements.py", "_NAMES_SQL"): _r(_B, "L2", "the names of tensions' subjects by id"),
    ("api/entities.py", "_MERGES_SQL"): _r(_B, "L2", "the merges into one entity, by its id"),
    ("api/entities.py", "search_entities"): _r(
        _S, "L2", "GET /entities: the browse list by name, alias or romanised alias, and class"
    ),
    ("api/entities.py", "_entity_exists"): _r(_B, "L2", "a route's entity by id"),
    ("api/entities.py", "_merges_in_force"): _r(_B, "L2", "a route's entity by id"),
    ("api/entities.py", "_fetch_nodes"): _r(
        _T, "L2", "the far ends of an entity's relations (the graph route); the centre by id"
    ),
    ("api/entities.py", "get_entity"): _r(_B, "L2", "GET /entities/{id}"),
    ("api/entity_view.py", "_SUBJECT_SQL"): _r(
        _B, "L2", "GET /entities/{id}/view: the entity by id"
    ),
    ("api/entity_view.py", "_relation_leg"): _r(
        _T, "L2", "the far ends of an entity's relations (GET /entities/{id}/view)"
    ),
    ("claims/blocking.py", "_pinyin_arm"): _r(_R, "L2", _ALIAS),
    ("claims/blocking.py", "_fa_key_arm"): _r(_R, "L2", _ALIAS),
    ("claims/blocking.py", "_trgm_arm"): _r(_R, "L2", _ALIAS),
    ("claims/blocking.py", "block_candidates"): _r(
        _R, "L2", _VEC + "; the cosine of one row by id"
    ),
    ("claims/blocking.py", "hard_id_match"): _r(
        _R,
        "L2",
        "found through its alias rows, one of which is the number (a holder and a retired row have none); predicate as"
        " well (AL-2.5)",
    ),
    ("claims/cross_lingual.py", "_DUP_NAME_GROUPS_SQL"): _r(_S, "L2", "groups live rows by name"),
    ("claims/designator_split.py", "_ENTITY_SQL"): _r(_B, "L2", "the entity a split acts on"),
    ("claims/designator_split.py", "_FORMS_SQL"): _r(_B, "L2", "the forms of given ids"),
    ("claims/designator_split.py", "_CANDIDATES_SQL"): _r(_R, "L2", _ALIAS),
    ("claims/designator_split.py", "apply_entity"): _r(
        _W, "L2", "the split's lock and mint: " + _WRITE
    ),
    ("claims/entity_dedup.py", "_PROVISIONAL_VARIANT_SQL"): _r(_S, "L2", _ALIAS),
    ("claims/entity_dedup.py", "_STALE_TARGET_SQL"): _r(
        _B, "L2", "a job's own bind targets by id, re-read under their locks (OI-1275, OI-1276)"
    ),
    ("claims/filing.py", "_DRAW_SQL_HEAD"): _r(
        _B,
        "L2",
        "the two sides of an unfiled pair by id: one with a retired side is not drawn (OI-1276)",
    ),
    ("claims/entity_dedup.py", "_ENTITY_FORMS_SQL"): _r(_B, "L2", "one entity's forms by id"),
    ("claims/entity_dedup.py", "_DIVERT_VARIANT_SQL"): _r(
        _S, "L2", "a review item names the id, but the row is offered as a bind target (OI-1275)"
    ),
    ("claims/entity_dedup.py", "_COLLAPSE_PROBE_SQL"): _r(_R, "L2", _VEC),
    ("claims/entity_dedup.py", "existing_provisional_mint"): _r(_S, "L2", _ALIAS),
    ("claims/entity_dedup.py", "existing_divert_mint"): _r(
        _S, "L2", "a review item names the id, but the row is offered as a bind target (OI-1275)"
    ),
    ("claims/extract.py", "_load_known_concepts"): _r(
        _S, "L2", "the reference-class names (PC-11)"
    ),
    ("claims/false_merge_census.py", "RESIDUAL_SQL"): _r(
        _B, "L2", "the entities audit rows name (a census)"
    ),
    ("claims/false_merge_census.py", "FORMS_SQL"): _r(
        _R, "L2", "the live rows WITH an alias row and their forms"
    ),
    ("claims/format_twin_repair.py", "_LIVE_SQL"): _r(
        _S, "L2", "every live row (the repair's twins)"
    ),
    ("claims/relate.py", "_INDOC_CLAIM_SUBJECTS_SQL"): _r(
        _W,
        "L2",
        "the document's own fact subjects: a relation inside one document may end on a holder (1.2 H-1)",
    ),
    ("claims/relate.py", "_INSERT_ENTITY_SQL"): _r(_W, "L2", _WRITE),
    ("claims/relate.py", "_SEED_ENTITY_SQL"): _r(_W, "L2", _WRITE),
    ("claims/relate.py", "_EXISTING_BY_NAME_SQL"): _r(
        _S, "L2", "a seed's name against the live rows"
    ),
    ("claims/relate.py", "_REEXTRACT_CANDIDATE_DOCS_SQL"): _r(
        _S, "L2", "counts the reference rows"
    ),
    ("claims/relate.py", "_left_claim_count"): _r(_B, "L2", "one row's count by id"),
    ("claims/resolve.py", "_mint_entity"): _r(_W, "L2", _WRITE),
    ("claims/resolve.py", "_commit"): _r(_W, "L2", "the claim counts: " + _WRITE),
    ("claims/resolve.py", "_left_claim_count"): _r(_B, "L2", "one row's count by id"),
    ("claims/resolve.py", "_disambiguate"): _r(_B, "L2", "the candidates blocking found, by id"),
    ("claims/translit_bind.py", "_PROBE_SQL_TEMPLATE"): _r(_R, "L2", _ALIAS),
    ("claims/translit_bind.py", "_recount_claims"): _r(_W, "L2", _WRITE),
    ("claims/translit_bind.py", "unbind_translit"): _r(_W, "L2", "the unbind's mint: " + _WRITE),
    ("claims/twin_sweep.py", "_SWEEP_SQL_TMPL"): _r(
        _S, "L2", "the self-join of live rows by vector", needs=2
    ),
    ("claims/twin_sweep.py", "twin_sweep"): _r(_S, "L2", "counts live rows"),
    ("health/checks/pipeline.py", "_ENTITY_NAMES_SQL"): _r(
        _S, "L2", "the health name check: rows by name"
    ),
    ("graph/subjects/retire.py", "_UNREFERENCED_SQL"): _r(_W, "L2", "retirement"),
    ("graph/subjects/retire.py", "_MERGED_INTO_SQL"): _r(_W, "L2", "retirement"),
    ("graph/subjects/retire.py", "_OWN_POINTERS_SQL"): _r(_W, "L2", "retirement"),
    ("graph/subjects/retire.py", "_POINTERS_INTO_SQL"): _r(_W, "L2", "retirement"),
    ("graph/subjects/retire.py", "_IDENTITY_SQL"): _r(_W, "L2", "retirement"),
    ("graph/subjects/retire.py", "_ROWS_SQL"): _r(_W, "L2", "retirement"),
    ("graph/subjects/retire.py", "_LEDGER_RETIRE_SQL"): _r(_W, "L2", "retirement"),
    ("graph/subjects/retire.py", "_SET_RETIRED_SQL"): _r(_W, "L2", "retirement"),
    ("graph/subjects/retire.py", "_UNRETIRE_SET_SQL"): _r(_W, "L2", "un-retirement"),
    ("graph/subjects/retire.py", "_RESTORE_ROW_SQL"): _r(_W, "L2", "un-retirement"),
    ("graph/subjects/retire.py", "_UNEVIDENCED_SQL"): _r(
        _W, "L2", "the sweep: rows with no evidence"
    ),
    ("graph/subjects/removal.py", "_PERSONAL_GONE_SQL"): _r(
        _W, "L2", "the removal: ledger rows of gone rows"
    ),
    ("graph/subjects/rev11.py", "_MERGED_SQL"): _r(
        _W, "L2", "AL-2.9's read: merged rows among given ids"
    ),
    # the graph's resolve and relate (K3 lane L2, [graph].enabled on): km.graph.subjects.identity
    ("graph/subjects/identity.py", "_DOC_KEY_SQL"): _r(
        _W,
        "L2",
        "the document's own rows of a name by its mentions (its holder is its row; retired and merged out)",
    ),
    ("graph/subjects/identity.py", "_GUARD_SQL"): _r(
        _B, "L2", "one holder's guard inputs, by its id"
    ),
    ("graph/subjects/identity.py", "_TARGET_SQL"): _r(
        _B, "L2", "a hard identifier's target, by its id"
    ),
    ("graph/subjects/identity.py", "_ROW_TYPES_SQL"): _r(
        _B,
        "L2",
        "OI-1301: the coarse types of given rows (their mentions', else their entity_type), by id",
    ),
    ("graph/subjects/identity.py", "_KEY_OF_SQL"): _r(
        _B, "L2", "a hand-over side's key, by its id"
    ),
    ("graph/subjects/identity.py", "_TOKEN_OWNERS_SQL"): _r(
        _R,
        "L2",
        "a number's owners, found through their alias rows or identifiers (cleared on a holder and a retired row);"
        " predicate as well (AL-2.5, as hard_id_match)",
    ),
    # admission (K3 lane L2): km.graph.subjects.admit, km.graph.subjects.admit_stage
    ("graph/subjects/admit.py", "_ROW_SQL"): _r(_B, "L2", "admission: the row of a given id"),
    ("graph/subjects/admit.py", "_IMAGE_SQL"): _r(
        _B, "L2", "admission: a demotion's before-image, by id"
    ),
    ("graph/subjects/admit.py", "_SET_STANDING_SQL"): _r(_W, "L2", "admission writes the standing"),
    ("graph/subjects/admit.py", "_DEMOTE_SQL"): _r(_W, "L2", "admission demotes a row to a holder"),
    ("graph/subjects/admit_stage.py", "_SURVIVOR_SQL"): _r(
        _B, "L2", "the rows that stand for given ids"
    ),
    ("graph/subjects/admit_stage.py", "_HOLDS_SQL"): _r(
        _B, "L2", "of given ids, those that still hold the document"
    ),
    ("graph/subjects/admit_stage.py", "_KIN_SQL"): _r(
        _W, "L2", "admission's kin: the R-N1 holders of a name key (F-2), holders by design"
    ),
    # the promotion (K3 lane s147-l2f, m-5 / F-2): km.graph.subjects.promote
    ("graph/subjects/promote.py", "_ROW_SQL"): _r(_B, "L2", "the promotion: the row of a given id"),
    ("graph/subjects/promote.py", "_RESTORE_ROW_SQL"): _r(
        _W, "L2", "the promotion restores the row from its demotion's image"
    ),
    ("graph/subjects/promote.py", "_NAME_ROW_SQL"): _r(
        _W, "L2", "the promotion of a holder with no image: its standing"
    ),
    # the undo of a machine promotion (REVIEW-L2F F-10)
    ("graph/subjects/promote.py", "_LIVE_ENTITY_SQL"): _r(
        _B, "L2", "the undo of a promotion: is the row of a given id as the promotion left it"
    ),
    ("graph/subjects/promote.py", "_UNDO_ROW_SQL"): _r(
        _W, "L2", "the undo of a promotion sets the row back to the holder it was"
    ),
    # the detach act (K3 lane L2): km.graph.subjects.detach
    ("graph/link/commands.py", "_ASKED_SQL"): _r(
        _B, "L2", "the detach command: does a given id exist"
    ),
    ("graph/subjects/detach.py", "_ROW_SQL"): _r(_B, "L2", "the detach: the row of a given id"),
    ("graph/subjects/detach.py", "_MINT_SQL"): _r(
        _W, "L2", "the detach mints the row the part moves to"
    ),
    ("graph/subjects/detach.py", "_COUNTS_SQL"): _r(
        _W, "L2", "the detach keeps both rows' fact counts"
    ),
    ("graph/subjects/removal.py", "standing_read"): _r(
        _W, "L2", "the removal's read: retired rows by id"
    ),
    # ---- lane L1 (the contract, the CLI, health) ------------------------------------------------------------------
    ("graph/contract/fragments.py", "DECISION_PAIR_SQL"): _r(
        _B, "L1", "a decision's two sides by id"
    ),
    ("graph/contract/fragments.py", "key_holders_sql"): _r(
        _S, "L1", "the live holders of a key (J-K)"
    ),
    ("cli/main.py", "_PAGE_TARGETS_SQL"): _r(_B, "L1", "listed ids"),
    # CF-1d (FRAGMENT-P-ANCHOR r1.1; lane s147-cf1d, landed on main with the CF-1d integration): S-13's lines of an
    # unmerge, and the anchor's carriers
    ("cli/main.py", "_STANDS_SQL"): _r(
        _B, "L1", "the row that stands for a given id, up its merge chain"
    ),
    ("cli/main.py", "_strays_left_out"): _r(_B, "L1", "an unmerge's winner, by its id"),
    ("graph/contract/fragments.py", "ANCHOR_CARRIERS_SQL"): _r(
        _W,
        "L1",
        "a person record's carriers (by unit: the live rows bound to its mentions; by row: its arms by id): a holder"
        " carries by design (a wider carrier set only blocks more), a retired row does not",
    ),
    ("health/checks/graph.py", "_UNREAD_SQL"): _r(_W, "L1", "counts rows no rule has read"),
    # ---- lane L3a / L3b (the link plane, the merge) -----------------------------------------------------------------
    **{
        ("claims/merge.py", n): _r(_W, "L3a", _MERGE)
        for n in ("merge_entities", "unmerge_entities")
    },
    ("claims/adjudication/campaign.py", "_SCOPE_NAMES_SQL"): _r(
        _B, "L3a", "the names of a campaign's ids"
    ),
    ("claims/adjudication/campaign.py", "_SCREEN_NAMES_SQL"): _r(
        _B, "L3a", "the names of a campaign's ids"
    ),
    ("claims/adjudication/packs.py", "ENTITY_SQL"): _r(_B, "L3a", "one side of a pack by id"),
    ("claims/adjudication/revert.py", "merge_state"): _r(_B, "L3a", "one row's state by id"),
    ("claims/adjudication/revert.py", "verify_clean_on"): _r(_W, L3A, "a campaign's merged rows"),
    ("claims/adjudication/writeback.py", "_ENTITY_SQL"): _r(_B, L3A, "one row by id, locked"),
    ("claims/adjudication/writeback.py", "_close"): _r(_B, L3A, "rows by id"),
    ("graph/link/generators/forms.py", "_PERSON_ROWS_SQL"): _r(_R, "L3b", _ALIAS),
    ("graph/link/generators/handover.py", "_HANDED_OVER_SQL"): _r(
        _B, "L3b", "a job's rows and their losers"
    ),
    ("graph/link/generators/search.py", "_OTHER"): _r(_R, "L3b", _ALIAS + "; predicate as well"),
    ("graph/link/generators/search.py", "_PINYIN_SQL"): _r(_R, "L3b", _ALIAS),
    ("graph/link/generators/search.py", "_FA_KEY_SQL"): _r(_R, "L3b", _ALIAS),
    ("graph/link/generators/search.py", "_NAME_KEY_SQL"): _r(_R, "L3b", _ALIAS),
    ("graph/link/generators/search.py", "_ACRONYM_ROWS_SQL"): _r(_R, "L3b", _ALIAS),
    ("graph/link/generators/sides.py", "_FORMS_SQL"): _r(_B, "L3b", "the forms of given ids"),
    ("graph/link/generators/vectors.py", "_VECTOR_SQL"): _r(_B, "L3b", "the vectors of given ids"),
    ("graph/link/generators/vectors.py", "_COSINE_SQL"): _r(_B, "L3b", "cosines of given ids"),
    ("graph/link/generators/vectors.py", "_neighbours_sql"): _r(
        _R, "L3b", _VEC + "; predicate as well"
    ),
    ("graph/link/ledger.py", "_FAMILY"): _r(_B, L3A, "the rows merged into given ids"),
    ("graph/link/ledger.py", "_ALL_STORED_SQL"): _r(
        _B, L3A, "follow stored candidate endpoint ids up their merge chains to today's sides"
    ),
    ("graph/link/ledger.py", "_MAY_BE_ONE_SQL"): _r(
        _B,
        L3A,
        "follow the other sides of the answers and candidates on given ids up to today's rows",
    ),
    ("graph/link/folds.py", "_STANDS_SQL"): _r(_W, L3A, _MERGE),
    # a person's record (OI-1278): the rows of given ids
    ("graph/link/distinct.py", "_STANDS_SQL"): _r(
        _B, L3A, "the row that stands for a given id, up its merge chain"
    ),
    ("graph/link/distinct.py", "_OWN_KEY_SQL"): _r(_B, L3A, "one row's own key, by its id"),
    ("graph/link/ledger.py", "_NOW_SQL"): _r(
        _B, L3A, "the rows given ids are part of, up their merge chains"
    ),
    ("graph/link/moves.py", "last_merged_in"): _r(_B, L3A, "an unmerge's winner, by its id"),
    **{
        ("graph/link/moves.py", n): _r(_W, L3A, _MERGE)
        for n in (
            "_NEEDED",
            "_STANDINGS_SQL",
            "_RETIRED_SQL",
            "_LINE_SQL",
            "_OTHERS_SQL",
            "_LOSERS_SQL",
            "_LEFT_OVER_SQL",
            "_IDENTIFIERS_SQL",
            "_SET_IDENTIFIERS_SQL",
        )
    },
    ("graph/link/packs.py", "_ROW_SQL"): _r(_B, L3A, "a pack's sides by id"),
    ("graph/link/packs.py", "_SHARED_ENDS_SQL"): _r(
        _T, L3A, "the names of the relation ends two sides share (a model's evidence)"
    ),
    ("graph/link/partition.py", "_PARTITION_SQL"): _r(
        _W, L3A, "the partition digest over every live row"
    ),
    ("graph/link/removal.py", "_DOCUMENT_SQL"): _r(_B, L3A, "given ids (it carries the predicate)"),
    ("graph/link/removal.py", "_IN_FORCE_READ_SQL"): _r(
        _W, L3A, "the removal read of merges in force"
    ),
    ("graph/link/reverse.py", "_ROW_SQL"): _r(_B, L3A, "one row by id"),
    ("graph/link/reverse.py", "_LINE_SQL"): _r(_B, L3A, "a merge's line by its audit id"),
    ("graph/link/run.py", "_CELL_SQL"): _r(_B, L3A, "a cell's candidates' sides"),
    ("graph/link/sides.py", "_ROWS_SQL"): _r(_B, L3A, "the sides of a pair by id"),
    ("graph/link/witnesses.py", "_FORMS"): _r(_B, L3A, "the names of a pair's sides by id"),
    ("graph/link/without_facts.py", "_HAS_SQL"): _r(
        _B, L3A, "the sides of a pair by id: their facts and identifiers"
    ),
    ("graph/link/vetoes/stored.py", "_THINGS_SQL"): _r(_B, "L3b", "the sides of a pair by id"),
    ("graph/link/vetoes/stored.py", "_MENTIONS_SQL"): _r(
        _B, "L3b", "the rows given mentions are bound to"
    ),
    # ---- lane L5 (conflicts) ------------------------------------------------------------------------------------
    ("claims/contradict.py", "_ENTITY_COUNTS_SQL"): _r(_B, "L5", "counts of given ids"),
    ("claims/tension_adjudication/packs.py", "_POLE_SQL"): _r(_B, "L5", "a pole fact's subject"),
    ("graph/conflicts/coverage.py", "_LIVE"): _r(
        _B,
        "L5",
        "the coverage rows' own subjects by id: a merged-away or removed one counts nowhere (P1b, F3)",
    ),
    ("graph/conflicts/decided.py", "_FAMILY_SQL"): _r(_B, "L5", "the family of given ids"),
    ("graph/conflicts/decided.py", "_EDGES_SQL"): _r(_B, "L5", "the merge edges of given ids"),
    ("graph/conflicts/detect.py", "_partly_read"): _r(_B, "L5", "given ids that are holders"),
    ("graph/conflicts/detect.py", "_without_facts"): _r(_B, "L5", "given ids"),
    ("graph/conflicts/population.py", "graph_population"): _r(
        _W, "L5", "lane L5's own population: a holder inside its document only (its census)"
    ),
    ("graph/conflicts/removal.py", "_personal_set"): _r(_B, "L5", "given ids of a store"),
    # ---- lane L6 (pages) ----------------------------------------------------------------------------------------
    ("api/review.py", "_effect_entity_provisional"): _r(
        _W, "L6", "a person's acceptance: " + _WRITE
    ),
    ("api/review.py", "_entity_brief"): _r(_B, "L6", "an item's entity by id"),
    ("synth/project.py", "_relations"): _r(_T, "L6", "the page's relation section: the far ends"),
    ("synth/project.py", "page_subject"): _r(_B, "L6", "the page's own entity"),
    ("synth/project.py", "_concept_by_slug"): _r(
        _S, "L6", "the reference rows by slug (topic pages)"
    ),
    ("synth/regen_pages.py", "_CONCEPT_ENTITIES_SQL"): _r(_B, "L6", "given ids"),
    ("synth/review_hygiene.py", "_CENSUS_SQL"): _r(
        _W, "L6", "page items of merged rows (housekeeping)"
    ),
    ("synth/review_hygiene.py", "_CLOSE_C_SQL"): _r(
        _W, "L6", "page items of merged rows (housekeeping)"
    ),
    ("synth/revision.py", "_below_provisional_claim_floor"): _r(_B, "L6", "the page's own entity"),
    # lane L6's readers that came with its merge (debcafdb9), named by lane L2's merge of main
    ("synth/project.py", "_RELATIONS_TO_STANDING_SQL"): _r(
        _T,
        "L6",
        "page standing P-c: relations of given ids to far ends; the predicate is formatted in at its one use"
        " (page_standing: standing=standing_predicate('oe', ...)): counted there",
        at="page_standing",
    ),
    ("synth/removal.py", "_STANDING_SUBJECTS_SQL"): _r(
        _B, "L6", "given ids (the subjects of withdrawn pages); predicate as well"
    ),
    ("synth/removal.py", "withdraw_census"): _r(
        _W,
        "L6",
        "AL-6.9's read-only census of published pages: a holder or retired subject is counted",
    ),
    # ---- lane L7 (retrieval) -----------------------------------------------------------------------------------
    ("retrieval/kg_bridge.py", "_EXACT_SQL"): _r(_R, "L7", _ALIAS),
    ("retrieval/kg_bridge.py", "_TRGM_SQL"): _r(_R, "L7", _ALIAS),
    ("retrieval/kg_bridge.py", "_PHI_SQL"): _r(_B, "L7", "cosines of given ids"),
    ("retrieval/kg_match.py", "_ALIAS_ENTITIES_SQL"): _r(_R, "L7", _ALIAS),
    ("retrieval/kg_match.py", "_ANN_SQL"): _r(_R, "L7", _VEC),
    ("retrieval/kg_match.py", "_ENTITY_SQL"): _r(_B, "L7", "given ids"),
    ("retrieval/kg_match.py", "_exact_sql"): _r(_R, "L7", _ALIAS),
    ("retrieval/kg_match.py", "_fuzzy_sql"): _r(_R, "L7", _ALIAS),
    ("retrieval/router.py", "_ALIAS_SQL"): _r(_R, "L7", _ALIAS),
    ("retrieval/router.py", "_ANN_ENTITY_SQL"): _r(_R, "L7", _VEC),
    ("retrieval/router.py", "_ANN_PAGE_SQL"): _r(
        _R, "L7", "found through its page (a withdrawn page is off)"
    ),
    ("retrieval/synth_select.py", "_matched_pages"): _r(_B, "L7", "given page ids"),
    ("retrieval/synth_select.py", "scaffold_topic_pages"): _r(
        _T, "L7", "the concept pages one relation hop from the passages"
    ),
    # ---- lane L9b (the rebuild; landed on main 3caad7319, named at integration 3, D-2453) -------------------------
    ("graph/rebuild/digest.py", "_SUBJECTS_SQL"): _r(
        _W,
        "L9b",
        "the partition digest: every row that carries a fact, its standing hashed in (a holder or a retired row is"
        " a row there, as graph/link/partition.py's)",
    ),
    ("graph/rebuild/driver.py", "_SURVIVOR_SQL"): _r(
        _B, "L9b", "the rows that stand for given ids, up their merge chains"
    ),
    ("graph/rebuild/driver.py", "_record_mints"): _r(
        _W,
        "L9b",
        "the rows one document's chain minted, into the run's address map (a holder's key is an address there)",
    ),
    ("graph/rebuild/identity.py", "_MERGES_IN_FORCE_SQL"): _r(
        _B,
        "L9b",
        "a person's merge still in force: its loser by the audit row's id, up its merge chain",
    ),
    ("graph/rebuild/log.py", "_FOLLOW_SQL"): _r(
        _B, "L9b", "the row that stands for a minted id, up its merge chain"
    ),
    # ---- W11-DEL (removal; the personal store; its routes) ------------------------------------------------------
    ("api/pages.py", "_fetch_page"): _r(_B, "DEL-6", "a page by id"),
    ("claims/reextract.py", "_decrement_claim_counts"): _r(_W, "DEL-4", _WRITE),
    **{
        ("removal/rules_personal.py", n): _r(_W, "DEL-1", _RM)
        for n in (
            "_UNREFERENCED_SQL",
            "_MERGED_INTO_SQL",
            "_OWN_POINTERS_SQL",
            "_POINTERS_INTO_SQL",
            "_CONCEPTS_SQL",
            "_RETIRE_STATEMENTS",
            "read_entities",
            "rule_claims",
            "_gone_entities",
            "_regen_targets",
        )
    },
    **{
        ("removal/rules_shared.py", n): _r(_W, "DEL-1", _RM)
        for n in ("read_claims", "rule_claims", "_gone_ids")
    },
    ("synth/removal.py", "_pages_of"): _r(_W, "DEL-1", _RM),
    ("synth/revision.py", "_written_from_another_description"): _r(
        _B, "DEL-1", "a draft's subject"
    ),
    **{
        ("removal/describe.py", f"_{n}_SQL"): _r(_W, "DEL-1", _RM)
        for n in "DESCRIBED_BY CLEAR REMAINING DESCRIBE WITHOUT_VECTOR SET_VECTOR".split()
    },
    ("pus/sqltext.py", "page_ann_statement"): _r(
        _R, "DEL-1", "found through its page (personal search)"
    ),
    ("pus/sqltext.py", "entity_ann_statement"): _r(_R, "DEL-1", _VEC + " (personal search)"),
    **{
        ("pus/leak_harness.py", n): _r(_W, "DEL-1", "the isolation harness's planted rows")
        for n in (
            "_FUNCTION_ENTITY_INSERT",
            "_FUNCTION_ENTITY_DELETE",
            "_SEED_STATEMENTS",
            "unseed",
        )
    },
}

#: Statements whose table name reaches the SQL through a variable, which the source scan cannot see: (path, name) -> the
#: reader. The test asserts that the file still names km.entities.
INDIRECT: Mapping[tuple[str, str], Reader] = {
    ("common/embed_dupscan.py", "TARGETS"): _r(
        _R, "L2", "the duplicate-vector scan: rows WITH a vector (``<vector_col> IS NOT NULL``)"
    ),
}


# --- what the source says -------------------------------------------------------------------------------------------


def _owner(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> str:
    """The outermost function that holds the node, or the module-level name it is assigned to (km.graph.properties.
    readers' rule)."""
    name = "<module>"
    while node in parents:
        node = parents[node]
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            name = node.name
        elif isinstance(node, ast.Assign | ast.AnnAssign) and isinstance(
            parents.get(node), ast.Module
        ):
            target = node.targets[0] if isinstance(node, ast.Assign) else node.target
            if name == "<module>":
                name = ast.unparse(target)
    return name


def named_reads(path: Path) -> Iterator[tuple[str, int]]:
    """(function or constant, line) of every statement of a file that reads km.entities; docstrings are not
    statements."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    parents = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and READS.search(n.value):
            if not isinstance(parents.get(n), ast.Expr):
                yield _owner(n, parents), n.lineno


def _segment(source: str, name: str) -> str:
    for node in ast.parse(source).body:
        names: list[str] = []
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            names = [node.name]
        elif isinstance(node, ast.Assign):
            names = [ast.unparse(t) for t in node.targets]
        elif isinstance(node, ast.AnnAssign):
            names = [ast.unparse(node.target)]
        if name in names:
            return ast.get_source_segment(source, node) or ""
    return ""


def carries(reader: Reader, path: str, name: str, source: str) -> bool:
    """Does this SCAN / TRAVERSAL reader, as ``source`` has it, carry the predicate ``needs`` times? A reader with
    ``at``: in the source of the function that formats the predicate into it, which must name it."""
    seg = _segment(source, reader.at or name)
    if reader.at is not None and name not in seg:
        return False
    return sum(seg.count(p) for p in PREDICATES) >= reader.needs


def _needs_predicate(reader: Reader) -> bool:
    return reader.kind in (Kind.SCAN, Kind.TRAVERSAL)


# --- rows handed over by a lane whose readers are not on this tree yet --------------------------------------------

#: ROWS HANDED OVER by a lane that adds readers on its own branch: written here first, so that the census is complete
#: whichever of the two merges lands first. A row COUNTS (joins :data:`READERS`) only once its file names the reader
#: (:func:`named_reads`); until then nothing checks it. K3 lane L7, retrieval (DESIGN-KG 1.10;
#: l7-scratch/fragments/L2-reader-census-L7-rows.patch, sha256 bdd0412e4a97fcb2..., against e7d4f8c3e): each carries the
#: predicate in its own source.
HANDED: Mapping[tuple[str, str], Reader] = {
    ("retrieval/kg_match.py", "_fa_key_sql"): _r(
        _R, "L7", _ALIAS + "; the Farsi key; predicate as well"
    ),
    ("retrieval/kg_match.py", "_LINK_ALIAS_ENTITIES_SQL"): _r(
        _R, "L7", _ALIAS + "; predicate as well"
    ),
    ("retrieval/kg_match.py", "_LINK_ANN_SQL"): _r(_R, "L7", _VEC + "; predicate as well"),
    ("retrieval/kg_match.py", "_LINK_DF_SQL"): _r(
        _T, "L7", "the link's admission counts of candidate ids (facts and mentions)"
    ),
    ("retrieval/kg_arm.py", "_MAP_SQL"): _r(
        _T, "L7", "the map arm: a linked entity's relation passages, by the far end"
    ),
    ("retrieval/kg_arm.py", "_NEIGHBOURS_SQL"): _r(
        _T, "L7", "F-3: the far ends one relation away from a linked entity"
    ),
    ("retrieval/graph_reads.py", "_ENTITY_PAGES_SQL"): _r(
        _T, "L7", "the pages of the linked entities and of those the passages name (F-5)"
    ),
}


def landed(key: tuple[str, str]) -> bool:
    """Does this tree's file name the handed-over reader?"""
    path = SRC / key[0]
    return path.is_file() and key[1] in {n for n, _line in named_reads(path)}


READERS = {**READERS, **{k: r for k, r in HANDED.items() if k not in READERS and landed(k)}}


@cache
def pending() -> tuple[str, ...]:
    """The SCAN and TRAVERSAL readers that do not carry the predicate yet, as ``owner path:name``. Read from this
    process's source."""
    want = [(k, r) for k, r in READERS.items() if _needs_predicate(r)]
    sources = {p: (SRC / p).read_text(encoding="utf-8") for p in {k[0] for k, _r in want}}
    return tuple(
        sorted(f"{r.owner} {p}:{n}" for (p, n), r in want if not carries(r, p, n, sources[p]))
    )


def require_ready() -> None:
    """AL-2.4: the AUTOMATIC retirement acts only when EVERY reader skips a retired row. Raises
    :class:`~km.graph.errors.ContractViolation` naming the count while one waits (ids of code, never data)."""
    waiting = pending()
    if waiting:
        raise ContractViolation(
            f"retirement: {len(waiting)} subject-row reader(s) of other lanes do not carry the standing predicate yet"
            " (km.graph.subjects.census.pending)"
        )
