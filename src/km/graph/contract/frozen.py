"""FROZEN NAMES (interface I-g; PLAN-K3 r1 3.1, REVIEW-L1a-code 5.1 (b); CONTRACT-K3 3.7): every function one lane calls in
another lane's package, by dotted path and parameter list, so that both sides can be built at once.

A CALLER IMPORTS A PENDING NAME INSIDE ITS LEVER'S BRANCH, never at module level (the owner's module may merge later);
while the name is pending the lever stays off (CONTRACT-K3 3.7).

A row is PENDING until its path imports, as the rows of km.graph.contract.removal.K3_RULES are; from then on
tests/unit/graph/contract/test_frozen.py holds the real function to the parameter list here, and the test's own list of
pending paths must lose the row in the same commit (so a path that is misspelt by its owner is found at its merge). A
change of a row goes through lane L1.

THE WRITERS BELOW run inside the CALLER's transaction: they never commit, take the advisory locks of the rows they
write (sorted, before the first write: the M31 order), write ids only in their audit rows, and are idempotent.

A ROW WITH A ``prerequisite`` IS NOT BUILT BEFORE IT (D-2211). No row has one now: the one that had, the writer of a PERSON's
DIFFERENT (prerequisite :data:`P_ANCHOR`, FRAGMENT-P-ANCHOR r1.1), is built, and its prerequisite is cleared with it
(OI-1278). What of that fragment is NOT built is still PENDING here or says so in its duty: preview_merge, and the
merge's 'lift=()' (a record lifted on his word where his merge holds less than the whole of his two).

Data only; no import of any named module.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["FROZEN", "P_ANCHOR", "FrozenName"]

#: P-ANCHOR (CONTRACT-K3 3.8 THE ANCHOR; D-2211, D-2262, D-2275; FRAGMENT-P-ANCHOR r1.1): a PERSON's DIFFERENT also records
#: WHICH TWO THINGS he meant (ONE km.link_decisions row of mode 'person' with each side's units), and has a REVOKE ACT. A row
#: keyed by names alone cannot say it, so that his own later merge of the two would leave the name closed to every later
#: mention and would be lost at a rebuild. Its contract is CF-1d's; its writer, its revoke, its lift by his own merge and the
#: guard of every join are built (OI-1278).
P_ANCHOR = "P-ANCHOR"


@dataclass(frozen=True)
class FrozenName:
    """One function: ``path`` as ``module:function``; ``parameters`` as Python writes them, without annotations
    (``*`` = the keyword-only mark; ``x=None`` = a default)."""

    path: str
    owner: str
    parameters: tuple[str, ...]
    returns: str
    callers: str
    duty: str
    #: what must be on main before this row may be built; empty = nothing
    prerequisite: str = ""


_RETIRE = "km.graph.subjects.retire"
_RESULT = "km.graph.contract.removal.RuleResult"

FROZEN: tuple[FrozenName, ...] = (
    # ---- built today: imported by path, not moved (RV m-10) ---------------------------------------------------------
    FrozenName(
        "km.claims.reextract:teardown_claim_layer",
        "DEL-4",
        ("conn", "doc_id", "*", "actor='system:remediate'"),
        "dict",
        "L9b, DEL-5",
        "the claim layer of one document, its stored extractions kept (the rebuild's and ACT-I's teardown)",
    ),
    FrozenName(
        "km.claims.reextract:teardown_doc_claims",
        "DEL-4",
        ("conn", "doc_id", "*", "actor"),
        "None",
        "the chunk stage",
        "the same with the stored extractions dropped (a re-chunk)",
    ),
    FrozenName(
        "eval.tools.remediate_hard_id:recover_run_id",
        "DEL-4",
        ("conn", "doc_id"),
        "dict",
        "L9b, DEL-4",
        "the extraction run a replay must thread",
    ),
    FrozenName(
        "km.claims.cluster_ops:recompute_cluster",
        "L4",
        ("conn", "cluster_id"),
        "None",
        "DEL-1, DEL-4",
        "THE one cluster recompute entry (AL-4.1)",
    ),
    FrozenName(
        "km.graph.properties.step:plan",
        "L4",
        ("ctx", "staged_claims"),
        "km.graph.properties.step.Plan | None",
        "L2",
        "resolve's prepare: the document's property wordings mapped (reads, rules, model calls); None while the levers are off",
    ),
    FrozenName(
        "km.graph.properties.step:apply",
        "L4",
        ("conn", "ctx", "doc_id", "planned"),
        "km.graph.properties.hide.Changes | None",
        "L2",
        "resolve's commit, after the facts are written and clustered: their categories, the hide, the clusters it touches",
    ),
    FrozenName(
        "km.synth.regen_pages:enqueue_regen_pages",
        "L6",
        ("conn", "entity_ids", "*", "rerun=None"),
        "int",
        "every relation-delete site (L2, L3a, DEL-4), with BOTH ends of each dropped relation (OI-1217; X-7)",
        "queue the pages of these subject rows for a rebuild",
    ),
    FrozenName(
        "km.synth.regen_pages:enqueue_regen_pages_when_producer_off",
        "L6",
        ("conn", "entity_ids"),
        "int",
        "the handler that queues `contradict` (km.graph.contract.chain): relate today, `link` on the graph's chain",
        "the same, only while the tension producer is off",
    ),
    # ---- lane L2: the ONLY writers of standing = 'retired' (AL-2.1) -------------------------------------------------
    FrozenName(
        f"{_RETIRE}:retire_entities",
        "L2",
        ("conn", "entity_ids", "*", "actor", "reason"),
        _RESULT,
        "L2's standing rule and relate hook; L9b",
        "retire each given row that has no fact and no relation left, with the merged rows that point at it and no kept "
        "row among them (AL-2.2's closure); a row that still has one is left and not reported. Alias rows and vector "
        "go by the demotion rule, the page through withdraw_pages; the before-image is an admission_ledger row. Reads "
        "NO lever: the automatic callers ask [removal].retire_unevidenced first. ids['entities.retired']",
    ),
    FrozenName(
        f"{_RETIRE}:unretire_entities",
        "L2",
        ("conn", "entity_ids", "*", "actor", "reason"),
        _RESULT,
        "L2's command; DEL-8's drill",
        "restore each row's standing, alias rows and vector exactly from its latest before-image (AL-2.1); a vector a "
        "removal deleted stays NULL until the row is re-embedded. ids['entities.unretired']",
    ),
    FrozenName(
        f"{_RETIRE}:sweep_unevidenced",
        "L2",
        ("conn", "*", "actor", "apply", "limit=None", "toml=None"),
        _RESULT,
        "the sweep command (L1b's stub), L9b, DEL-8's card (leg B)",
        "find every active row with no fact and no relation that no hook reached (AL-2.6); apply=False counts and "
        "writes nothing (counts['entities.unevidenced']); apply=True retires them through retire_entities, and refuses "
        "while [removal].retire_unevidenced is off (read from ``toml``, the caller's configuration, the process's "
        "km.toml when none is given); counts['entities.unevidenced_left'] = the rows still eligible after the call",
    ),
    # ---- lane L6: the page line -------------------------------------------------------------------------------------
    FrozenName(
        "km.synth.removal:find_citing_pages",
        "L6",
        ("conn", "*", "claim_ids=()", "relations=()", "cluster_ids=()"),
        "tuple[uuid.UUID, ...]",
        "L6's page rule; L2 and L3a at their relation-delete sites; DEL-4's ACT-I teardowns (A3.7); DEL-8's reads",
        "THE FINDER (AL-6.3): the pages whose CURRENT revision cites one of these facts, relations or clusters, sorted. "
        "`relations` are (relation_id, subj_id, obj_id), as RemovalScope.relations: a revision written before MG-7 is "
        "found by the two ends. No markdown parse; reads only",
    ),
    FrozenName(
        "km.synth.removal:withdraw_pages",
        "L6",
        ("conn", "page_ids", "*", "actor", "reason"),
        _RESULT,
        "L6's page rule; L2's retire_entities (AL-2.8); L9b; DEL-4's ACT-I teardowns (A3.7)",
        "take these pages off (history kept, the idiom of km.synth.regen_pages:retire_page) and queue their rebuild "
        "where the target still stands (AL-6.2). Reads NO lever: its automatic callers ask "
        "[graph.pages].withdraw_on_nonpublish first. ids['pages.withdrawn']",
    ),
    # ---- lane L3a: a PERSON's DIFFERENT (THE ANCHOR, CONTRACT-K3 3.7 / 3.8; FRAGMENT-P-ANCHOR r1.1 P-1; CF-1d) ---------
    FrozenName(
        "km.graph.link.distinct:record_person_different",
        "L3a",
        ("conn", "entity_a", "entity_b", "*", "actor", "act", "act_ref", "graph", "came_keys=()"),
        "tuple[int, ...]",
        "in the act's own transaction, AFTER the act has restored or moved the mentions: unmerge_entities with by = "
        "'person'; a PERSON's detach (lane L2: the detach command, `km entities unbind-designator` with ids, "
        "`unbind-translit`); ONE reject of an entity_merge item by a person (lane L6). THE ACT DECIDES, NOT ONLY THE "
        "ACTOR: the undoing of a RUN as a whole (a campaign, a repair run, `unbind-designator --all`, a cell at the "
        "closing switch), a batch reject, a batch accept and every act of the machine write no record, whoever typed "
        "the command",
        "record ONE decision of a PERSON that two rows differ. entity_a, entity_b: the two row ids AS THE ACT LEFT THEM. "
        "It follows each through merged_into to the row that stands, takes both rows' M31 advisory locks itself "
        "(pg_advisory_xact_lock(hashtext(entity id as text)), sorted, as km.claims.merge:_lock_entities does), THEN "
        "reads their member keys (km.graph.contract.fragments:MEMBER_KEYS_SQL) and units (MENTION_UNITS_SQL), writes "
        "THE RECORD (a km.link_decisions row of mode 'person', its evidence km.graph.contract.distinct:PersonRecord's) "
        "and one 'person' row of km.entity_distinct a key pair of km.graph.contract.distinct:distinct_key_pairs(..., "
        "by_person=True) with the record's id, one 'entity.distinct.record' audit row, and returns the distinct ids. Two "
        "ids that are one row: nothing, (). act: one of vocab.PERSON_ACTS; act_ref 'audit:<id>' (the act's own audit "
        "row) | 'item:<uuid>'; idempotent on act_ref WITH its 'replaces', whether that record stands, was lifted since or has "
        "no row by names: a repeated call writes nothing and lifts no revoke. graph: the caller's GraphLevers, REQUIRED: it "
        "reads no lever; with None, [graph].enabled off or off the corpus plane it raises ContractViolation (a personal "
        "store has no distinct ledger). came_keys (act 'unmerge', entity_a the survivor): the member keys that came with "
        "the merge now undone, given only where the survivor stands itself and no later merge into it is in force; the "
        "units under them and those keys enter NEITHER side. BUILT (OI-1278): act 'merge' is refused here, the successor's "
        "units are computed by the merge (km.graph.link.distinct:lift); `unbind-designator` and `unbind-translit` do not call it yet, they refuse to write "
        "while the lever is on (km.graph.subjects.detach:refuse_unbind_with_the_graph_on)",
    ),
    FrozenName(
        "km.graph.link.distinct:revoke_person_different",
        "L3a",
        ("conn", "decision_id", "*", "actor", "graph"),
        "bool",
        "L1's `km graph distinct revoke`",
        "THE EXPLICIT REVOKE of one standing record of a person: the two rows' M31 locks where they live, then "
        "reverted_audit_id = the id of its own 'entity.distinct.revoke' audit row (by 'command'); False when it was "
        "revoked already. graph: as the writer's",
    ),
    FrozenName(
        "km.graph.link.distinct:preview_merge",
        "L3a",
        ("conn", "winner", "loser", "*", "graph"),
        "dict",
        "L6's previews of an entity_merge item; L1's commands",
        "READS ONLY, in its own short transaction: the records a person's merge of these two would lift by itself (the "
        "WHOLE of his two), would replace by a successor, may lift on his word, and the count of records the names hit "
        "about other entries (ids and counts; the act reads again under its locks)",
    ),
    FrozenName(
        "km.graph.link.distinct:list_person_records",
        "L3a",
        ("conn", "*", "graph", "standing_only=True"),
        "list[dict]",
        "L1's `km graph distinct list`, `km status`, the health check graph.person_distinct, L9b's digest",
        "READS ONLY: PERSON_RECORDS_SQL with each record's state (anchored, by name, or 'binds nothing: no name'), the "
        "two entries now, the names it closes and the rows minted under it (ids and counts); revoked ones as history. "
        "EACH DICT carries at least km.graph.contract.person_list.PERSON_LIST_KEYS (decision_id; state, one of "
        "PERSON_LIST_STATES; names_closed and rows_minted, counts), the keys `km status` and graph.person_distinct "
        "count through person_list_counts (K3 lane L1b; fixed before lane L3a built this row). With graph None, "
        "[graph].enabled off or off the corpus plane it RETURNS [] AND ISSUES NO STATEMENT (FRAGMENT-P-ANCHOR r1.1 "
        "S-11; `km status` hands it the process's view whatever the lever says, and prints the three counts as 0: "
        "DP-1's condition d; with the lever off a 0 there means 'not read', not 'none exists', and the health check "
        "says 'not measured')",
    ),
    # ---- lane L3a: the merge and its reversal (built; `by` and `graph` from THE KEYWORD COMMIT, D-2262 K-8) -----------
    FrozenName(
        "km.claims.merge:merge_entities",
        "L3a",
        (
            "conn",
            "*",
            "winner",
            "loser",
            "actor",
            "by",
            "graph",
            "fold=False",
            "intervals=False",
            "canon=False",
        ),
        "dict",
        "the review accept (lane L6's wrapper km.api.review:_merge_entities, which takes `by`, no default), the plane's "
        "writeback, the link stage, the designator re-join, format_twin_repair, the personal split",
        "by: vocab.MERGE_BY ('person' | 'machine'), REQUIRED, written into the 'entity.merge' audit ref. graph: the "
        "caller's GraphLevers, or None (a personal store, no graph), REQUIRED: merge.py reads no configuration. With "
        "graph None, the lever off or off the corpus plane it is today's function. Otherwise 'machine' RAISES "
        "km.graph.errors.MergeRefusedByPerson before any write for two rows that carry the two sides of a standing "
        "person's record (each machine caller catches it per pair and counts it); 'person' is never refused: it lifts each "
        "such record when the two rows together hold the WHOLE of his two, and writes a SUCCESSOR where a part changes "
        "sides, the ids under 'distinct' in the 'entity.merge' ref where there are any (BUILT, OI-1278; D-2759). A BATCH "
        "accept asks km.graph.link.distinct:person_keeps_apart first and is sent back. NOT BUILT: 'lift=()' (through "
        "L1): a record of which the two rows hold less than that stands after his merge, reads WIDE, and is lifted by "
        "`km graph distinct revoke`. HE IS TOLD (D-2799): the dict returned is the reversal record alone, a "
        "km.graph.link.distinct:MergeRef whose attributes name the records that stand after his merge; standing_notes "
        "words them, and every door by which a person merges gives them in its answer",
    ),
    FrozenName(
        "km.claims.merge:unmerge_entities",
        "L3a",
        (
            "conn",
            "*",
            "audit_ref",
            "actor",
            "by",
            "graph",
            "fold=False",
            "intervals=False",
            "canon=False",
            "touched=None",
        ),
        "None",
        "`km entities unmerge` ('person'), the plane's and a campaign's reversals ('run'), format_twin_repair's revert "
        "('run'), the personal split's undo",
        "by: vocab.UNMERGE_BY ('person' | 'run' | 'machine'), REQUIRED, written into the 'entity.unmerge' audit ref. "
        "What the merge moved goes back only if the row that stands for the survivor (followed through merged_into) "
        "still holds it: mentions, facts and relation ends alike; a merge whose standing row is 'retired' is not in "
        "force: ValueError. 'person' then calls record_person_different while the ledger is read (OI-1278); the others "
        "write no record. WHOEVER undoes a merge that had lifted or replaced a record, that record is written again as it "
        "was ('replaces' the old id) and the successor lifted (km.graph.link.distinct:put_back), but for one that the "
        "unmerge's own new record covers and one whose successor he has lifted himself since. touched: a transaction of "
        "several acts hands one km.graph.contract.rows:Touched and reconciles the listed-only mentions once, at its end "
        "(OI-1349); None: this act does",
    ),
    # ---- lanes L3a / L3b (interface I-f: km.graph.contract.link) ----------------------------------------------------
    FrozenName(
        "km.graph.link.vetoes:run_vetoes",
        "L3b",
        ("conn", "pair", "levers"),
        "VetoHit | None",
        "L3a, before the model call and inside the apply transaction",
        "km.graph.contract.link.VetoRun",
    ),
    FrozenName(
        "km.graph.link.generators:propose_candidates",
        "L3b",
        ("conn", "doc_id", "entity_ids", "levers", "*", "replay=None"),
        "CandidateBatch",
        "L3a's `link` handler, in prepare()",
        "km.graph.contract.link.CandidateRun",
    ),
)
