"""C-7 OF DESIGN-CONTRADICT-RETURN r1.2, THE TRIGGER TABLE, CLOSED: every writer in ``src/km`` of an INPUT of the conflict
plane's candidate predicate or pair key, and what makes the plane look at the subject again after it writes.

THE INPUTS (:data:`INPUTS`, the design's list): advisory; superseded_by; hidden_by; the hold and its release; document
status; attribute status and tolerance; cluster id (re-key); entity (merge, unmerge, move); value, scope, polarity,
modality, tier, asserted date, language (re-extraction, renorm); property links; categories; the entity's cell.

HOW (:data:`HOW`), one word a row:
  queues      the writer, or the function named in ``via``, queues contradict for the subjects it changed (directly, or
              through ``recheck.subjects``, which queues nothing while the plane's acts are off);
  chain       a stage of a document's chain, which ends in contradict for that document (``via`` names the stage;
              km.graph.contract.chain, km.orchestrator.stages);
  caller      every caller is a writer of another row (``via``), whose mechanism covers it;
  link        queues link jobs for the subject's documents, and link hands on to contradict;
  plane       the conflict plane's own write: settled in the same commit, a revert queues ``recheck.subjects``;
  identity    the write moves the plane's identity (``plane.config_sha``): every subject's row reads OWED (another sha)
              and every lit gate reads dark (C-6);
  removal     a document's removal: its facts leave, and ``graph/conflicts/removal`` retracts what they held;
  sweep       NO ENQUEUE: the subject reads OWED or stands until P1b's sweep (W-4) reaches it; named for lane P1b;
  personal    a personal store or its test harness: no conflict checking there (C-0, R-147-287);
  inert       cannot change what a pair compares (the note says why).

THE META-TEST (tests/unit/graph/conflicts/test_triggers.py) scans ``src/km`` for every such writer and fails on a writer
with no row, on a row whose writer is gone, on a ``queues`` / ``caller`` row whose ``via`` queues nothing, on a
``chain`` row whose stage does not reach contradict, and on an input no row names. Rows the scan cannot see (a lever, a
km.toml table) carry a writer that is not a path. Each behaviour row's test: change -> job -> pair judged again or
retracted, a person's row untouched (tests/integration/graph/conflicts/test_triggers.py).

The three rows the design's author did not read are filled here from the scan: TOLERANCE EDITS (the attribute proposal's
accept, ``api/review.py::_effect_attribute_proposal``: queues contradict), A CELL CHANGE (the admission ledger's writers:
the admit stage, a promotion's link jobs, an undone promotion's recheck, a retirement, the removal rule) and RENORM
(``claims/renorm.py::renormalize_intervals``: had no enqueue; now ``recheck.subjects``).

Not in the plane's identity: this file decides nothing about a pair."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = ["HOW", "INPUTS", "TRIGGERS", "Trigger"]

INPUTS: Final = (
    "advisory",
    "superseded_by",
    "hidden_by",
    "the hold and its release",
    "document status",
    "attribute status and tolerance",
    "cluster id",
    "entity",
    "value, scope, polarity, modality, tier, asserted date, language",
    "property links",
    "categories",
    "the entity's cell",
)
HOW: Final = frozenset(
    {
        "queues",
        "chain",
        "caller",
        "link",
        "plane",
        "identity",
        "removal",
        "sweep",
        "personal",
        "inert",
    }
)


@dataclass(frozen=True)
class Trigger:
    #: ``<path under src/km>::<qualified function>`` as the scan names it; a lever or a table where no code writes
    writer: str
    #: the design's input word (:data:`INPUTS`)
    input: str
    how: str
    #: contradict / caller: the function that queues (same form as ``writer``); chain: the stage
    via: str = ""
    note: str = ""
    #: the row's behaviour test (``<path under tests/>::<function>``): change -> job -> pair judged again or retracted,
    #: a person's row untouched; empty where the row has none yet (the meta-test counts them)
    test: str = ""


_V = "value, scope, polarity, modality, tier, asserted date, language"

TRIGGERS: Final[tuple[Trigger, ...]] = (
    # --- advisory -------------------------------------------------------------------------------------------------------
    Trigger("claims/advisory_sweep.py::_commit", "advisory", "queues"),
    Trigger("claims/figure_text.py::recover_document", "advisory", "queues"),
    Trigger("claims/judge_rescue.py::advisory_document", "advisory", "queues"),
    Trigger(
        "claims/ocr_confidence.py::apply_document",
        "advisory",
        "queues",
        via="claims/ocr_confidence.py::_cascade",
    ),
    Trigger(
        "claims/ocr_confidence.py::revert_document",
        "advisory",
        "queues",
        via="claims/ocr_confidence.py::_cascade",
    ),
    Trigger("ingest/quarantine.py::force_accept", "advisory", "queues"),
    Trigger("synth/project.py::promote_topic_advisory", "advisory", "queues"),
    Trigger("claims/resolve.py::_apply_sightings", "advisory", "chain", via="resolve"),
    Trigger(
        "claims/resolve.py::_detect_supersession_resurrection", "advisory", "chain", via="resolve"
    ),
    # --- superseded_by ------------------------------------------------------------------------------------------------------
    Trigger("api/review.py::_effect_supersession", "superseded_by", "queues"),
    Trigger(
        "api/review.py::_apply_doc_version",
        "superseded_by",
        "caller",
        via="api/review.py::_effect_supersession",
    ),
    Trigger(
        "graph/conflicts/acts.py::_point",
        "superseded_by",
        "plane",
        note="M-4 in the run's own commit",
    ),
    Trigger(
        "claims/reextract.py::teardown_claims",
        "superseded_by",
        "caller",
        via="claims/judge_rescue.py::remove_document",
        note="returns the subjects that lost facts; both callers (judge_rescue, overlap_admit) requeue their contradict",
    ),
    Trigger(
        "claims/reextract.py::_teardown_chunk",
        "superseded_by",
        "chain",
        via="extract",
        note="a re-extraction's teardown; the chunk is extracted again and its document's chain runs",
    ),
    Trigger(
        "claims/reextract.py::_teardown_doc",
        "superseded_by",
        "chain",
        via="extract",
        note="a re-extraction's teardown; the document is extracted again and its chain runs",
    ),
    Trigger(
        "claims/reextract.py::apply_relinks",
        "superseded_by",
        "chain",
        via="resolve",
        note="re-points a re-extraction's supersessions inside its resolve",
    ),
    Trigger(
        "removal/rules_shared.py::rule_claims",
        "superseded_by",
        "removal",
        note="the shared removal deletes the facts; the conflict rule retracts what they held",
    ),
    Trigger("removal/rules_personal.py::rule_claims", "superseded_by", "personal"),
    # --- hidden_by, categories ----------------------------------------------------------------------------------------------
    Trigger(
        "graph/properties/hide.py::rewrite_claims",
        "hidden_by",
        "queues",
        via="graph/properties/hide.py::queue_surfaces",
        note="every caller (fill, the property step) queues its changes through queue_surfaces",
    ),
    Trigger(
        "graph/properties/categories.py::fill_categories",
        "categories",
        "identity",
        note="the category list is in the plane's identity",
    ),
    # --- the hold and its release -------------------------------------------------------------------------------------------
    Trigger(
        "km.toml [strata].trusted_by_ruling / contradiction_release_by_ruling",
        "the hold and its release",
        "sweep",
        note="KNOWN WITHOUT ONE (design C-7): a release re-queues nothing (OI-1035); the back-check sweep (B-1) reads it",
    ),
    Trigger(
        "claims/spot_check.py::upsert_gate_row",
        "the hold and its release",
        "sweep",
        note="a strata row can move a cell in or out of the hold; the sweep reads it",
    ),
    Trigger(
        "evalx/strata_seed.py::seed_walk_strata",
        "the hold and its release",
        "sweep",
        note="an evaluation seed of strata rows on a clone; never a production path",
    ),
    # --- document status -----------------------------------------------------------------------------------------------------
    Trigger(
        "ingest/quarantine.py::apply_quarantine",
        "document status",
        "queues",
        test="integration/graph/conflicts/test_triggers.py::test_a_document_that_leaves_the_candidates_queues_its_subjects_and_the_pair_is_retracted",
    ),
    Trigger(
        "ingest/quarantine.py::reject",
        "document status",
        "queues",
        test="integration/graph/conflicts/test_triggers.py::test_a_document_that_leaves_the_candidates_queues_its_subjects_and_the_pair_is_retracted",
    ),
    Trigger(
        "ingest/intake.py::ingest_file",
        "document status",
        "queues",
        note="an exact new version supersedes the older document: the older one's subjects are queued (the new"
        " version's chain compares only its own)",
    ),
    Trigger(
        "ingest/identify.py::IdentifyHandler.commit", "document status", "chain", via="extract"
    ),
    Trigger("ingest/embed.py::EmbedHandler.commit", "document status", "chain", via="extract"),
    Trigger("claims/relate.py::RelateHandler.commit", "document status", "chain", via="relate"),
    Trigger(
        "removal/rules_shared.py::rule_hold_table",
        "document status",
        "inert",
        note="a run-time table name: the orchestrator's job holds (km.orchestrator.hold.HOLD_TABLE), no input",
    ),
    # --- attribute status and tolerance ----------------------------------------------------------------------------------
    Trigger(
        "api/review.py::_effect_attribute_proposal",
        "attribute status and tolerance",
        "queues",
        note="THE TOLERANCE EDIT (a row the design's author did not read): the proposal's accept writes tolerance",
    ),
    Trigger("api/tensions.py::suppress_attribute", "attribute status and tolerance", "queues"),
    Trigger(
        "claims/attribute_suppress.py::suppress_attribute",
        "attribute status and tolerance",
        "queues",
        via="claims/attribute_suppress.py::_requeue",
    ),
    Trigger(
        "claims/attribute_suppress.py::unsuppress_attribute",
        "attribute status and tolerance",
        "queues",
        via="claims/attribute_suppress.py::_requeue",
    ),
    Trigger("claims/attribute_spelling.py::_change", "attribute status and tolerance", "queues"),
    Trigger(
        "claims/attribute_merge.py::merge_attributes",
        "attribute status and tolerance",
        "queues",
    ),
    Trigger(
        "claims/attribute_merge.py::unmerge_attributes",
        "attribute status and tolerance",
        "queues",
    ),
    # --- cluster id ------------------------------------------------------------------------------------------------------------
    Trigger(
        "claims/cluster.py::_repair_attribute",
        "cluster id",
        "queues",
        via="claims/cluster.py::ClusterHandler.commit",
        test="integration/graph/conflicts/test_triggers.py::test_a_cluster_re_key_queues_the_subjects_it_moved",
    ),
    Trigger(
        "claims/cluster.py::_repair_entities",
        "cluster id",
        "queues",
        via="claims/cluster.py::ClusterHandler.commit",
        test="integration/graph/conflicts/test_triggers.py::test_a_cluster_repair_of_subjects_queues_them",
    ),
    Trigger(
        "claims/merge.py::_reattach_and_recompute",
        "cluster id",
        "caller",
        via="claims/merge.py::merge_entities",
        note="called by the entity merge / unmerge, the attribute merge and the designator split, which all queue",
    ),
    Trigger("claims/resolve.py::_commit", "cluster id", "chain", via="resolve"),
    Trigger(
        "graph/subjects/detach.py::_recluster",
        "cluster id",
        "caller",
        via="graph/subjects/detach.py::detach",
    ),
    # --- entity (merge, unmerge, move) -----------------------------------------------------------------------------------------
    Trigger("claims/merge.py::merge_entities", "entity", "queues"),
    Trigger("claims/merge.py::unmerge_entities", "entity", "queues"),
    Trigger("claims/designator_split.py::apply_entity", "entity", "queues"),
    Trigger("graph/subjects/detach.py::detach", "entity", "queues"),
    Trigger("claims/translit_bind.py::unbind_translit", "entity", "queues"),
    # --- values (re-extraction, renorm) ----------------------------------------------------------------------------------------
    Trigger(
        "claims/renorm.py::renormalize_intervals",
        _V,
        "queues",
        note="RENORM (a row the design's author did not read): it queued nothing before C-7",
        test="integration/graph/conflicts/test_triggers.py::test_renorm_queues_the_subjects_whose_values_it_rewrote",
    ),
    # --- property links --------------------------------------------------------------------------------------------------------
    Trigger("graph/conflicts/detect.py::_link", "property links", "plane"),
    Trigger("graph/conflicts/acts.py::write_act", "property links", "plane"),
    Trigger("graph/conflicts/acts.py::_restore_links", "property links", "plane"),
    Trigger("graph/conflicts/removal.py::property_links_rule", "property links", "queues"),
    # --- the entity's cell (admission) -----------------------------------------------------------------------------------------
    Trigger(
        "graph/subjects/admit.py::_write",
        "the entity's cell",
        "chain",
        via="admit",
        note="A CELL CHANGE (a row the design's author did not read): the admit stage, then link, then contradict",
    ),
    Trigger("graph/subjects/admit.py::admit_rows", "the entity's cell", "chain", via="admit"),
    Trigger("graph/subjects/promote.py::promote_entities", "the entity's cell", "link"),
    Trigger(
        "graph/subjects/promote.py::restore",
        "the entity's cell",
        "caller",
        via="graph/subjects/promote.py::promote_entities",
        note="called by a person's promotion and by admission (the admit stage's chain)",
    ),
    Trigger("graph/subjects/promote.py::undo_promotion", "the entity's cell", "queues"),
    Trigger(
        "graph/subjects/retire.py::_retire",
        "the entity's cell",
        "sweep",
        note="a retired subject holds no fact (only the unevidenced retire); a row standing on it is the sweep's (W-4)",
    ),
    Trigger(
        "graph/subjects/retire.py::unretire_entities",
        "the entity's cell",
        "inert",
        note="no fact comes back with an un-retirement (a retired subject held none)",
    ),
    Trigger("graph/subjects/removal.py::admission_ledger_rule", "the entity's cell", "removal"),
    # --- a personal store's test harness ---------------------------------------------------------------------------------------
    Trigger("pus/leak_harness.py::seed", _V, "personal"),
    Trigger("pus/leak_harness.py::_seed_conversation", _V, "personal"),
    Trigger("pus/leak_harness.py::unseed", _V, "personal"),
    Trigger("pus/leak_p7.py::teardown.personal_rows", _V, "personal", note="a run-time table name"),
    Trigger("pus/leak_p7.py::teardown_twin", _V, "personal", note="a run-time table name"),
    Trigger(
        "pus/purge.py::_table_pass", _V, "personal", note="a personal store's purge, table by table"
    ),
    Trigger(
        "removal/rules_personal.py::_delete_by_doc", _V, "personal", note="a run-time table name"
    ),
)
