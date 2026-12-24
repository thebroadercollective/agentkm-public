"""E7 / OI-238 — the check registry.

One ordered list of PRODUCERS. A producer is a function that runs one bounded read (or a small
group of them) and returns a list of :class:`~km.health.types.CheckResult` — grouped that way
because several checks legitimately share a single query (the three ``jobs.*`` checks come out
of one progress read, the whole adjudication wrap out of one set of gate reads), and splitting
them into one-function-per-check would multiply the DB round trips for no gain.

**Declared ids are a contract.** Every producer names the check ids it may emit, and the runner
substitutes UNKNOWN results for exactly those ids when the producer raises. That is what makes
a crashed check VISIBLE instead of silently absent — the OI-29 §5.2 rule-3 discipline applied to
this engine: a check nobody could run is not a check that passed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from km.health import outlier
from km.health.checks import (
    figure_recovery,
    figures,
    graph,
    ingest_session,
    lang,
    llm_latency,
    personal_lockstep,
    personal_purge,
    pipeline,
    resolution,
    tension,
    units,
    wraps,
)
from km.health.checks.wraps import WRAPPED_DEGRADATION_CLASSES
from km.health.context import HealthContext
from km.health.types import CheckResult
from km.removal import health as removal_health

__all__ = ["PRODUCERS", "Producer", "declared_check_ids", "declared_undo_hints"]


@dataclass(frozen=True)
class Producer:
    name: str
    plane: str
    fn: Callable[[HealthContext], list[CheckResult]]
    #: Every check id this producer may emit. Used to synthesise UNKNOWNs when it raises, and
    #: asserted against what it actually emits in the tests.
    check_ids: tuple[str, ...]


PRODUCERS: tuple[Producer, ...] = (
    Producer(
        name="jobs",
        plane="pipeline",
        fn=pipeline.check_jobs,
        check_ids=("jobs.failed", "jobs.stuck", "jobs.queue_age"),
    ),
    Producer(
        name="quarantine",
        plane="pipeline",
        fn=pipeline.check_quarantine,
        check_ids=("quarantine.census",),
    ),
    Producer(
        name="provenance",
        plane="pipeline",
        fn=pipeline.check_provenance_spot,
        check_ids=("provenance.spot",),
    ),
    Producer(
        name="pages",
        plane="pipeline",
        fn=pipeline.check_pages_lint_spot,
        check_ids=("pages.lint_spot",),
    ),
    Producer(
        name="advisory",
        plane="pipeline",
        fn=pipeline.check_advisory_drift,
        check_ids=("advisory.rate_drift",),
    ),
    # A8 / L2: "did the figure pipeline WIRE UP" — its own module and its own producer, beside
    # L1's `figures.drop_census` ("what did we drop"). The two answer different questions off
    # different queries; sharing a producer would run both on every snapshot for no gain.
    Producer(
        name="figure_recovery",
        plane=figure_recovery.PLANE,
        fn=figure_recovery.check_figure_recovery,
        check_ids=figure_recovery.CHECK_IDS,
    ),
    Producer(
        name="lang",
        plane="config",
        fn=lang.check_registry_lockstep,
        check_ids=("lang.registry_lockstep",),
    ),
    # OI-743 / OI-677 (session 142, lane psp-nv2; handoff H01): the ingest-session readers `km status`
    # renders, ONE producer each so a failed read UNKNOWNs only its own id. Pre-registered by PD-12.
    Producer(
        name="ingest_session_metrics",
        plane=ingest_session.PLANE,
        fn=ingest_session.check_session_metrics,
        check_ids=("ingest.session_metrics",),
    ),
    Producer(
        name="extract_partial_run_verdicts",
        plane=ingest_session.PLANE,
        fn=ingest_session.check_partial_run_verdicts,
        check_ids=("extract.partial_run_verdicts",),
    ),
    # R-133-10 (session 133, lane TOFF; re-added by OI-696 with the HV revision PD-12, class w9-storep):
    # the tension producer / user-visibility switches.
    Producer(
        name="tension_levers",
        plane=tension.PLANE,
        fn=tension.check_tension_levers,
        check_ids=tension.CHECK_IDS,
    ),
    Producer(
        name="lang_spot_check",
        plane="config",
        fn=lang.check_spot_check_due,
        check_ids=("lang.spot_check_due",),
    ),
    Producer(
        name="degradations",
        plane="degradations",
        fn=wraps.check_degradations,
        check_ids=("degradations.catalog", *WRAPPED_DEGRADATION_CLASSES),
    ),
    Producer(
        name="adjudication",
        plane="adjudication",
        fn=wraps.check_adjudication,
        check_ids=(
            "adjudication.config_certified",
            "adjudication.gate_state",
            "adjudication.alerts_open",
            "adjudication.identity",
        ),
    ),
    Producer(
        name="infra",
        plane="infra",
        fn=wraps.check_infra,
        check_ids=("embed.canary", "host.probe", "backup.offhost", "migrations.ledger"),
    ),
    # --- L2 / A6 (OI-170): the resolution plane's standing census. ONE producer, because all
    # three checks come out of ONE `false_merge_census.build_payload` call — splitting them
    # would run the census three times per snapshot for no gain. `bind_guard_coverage` is the
    # only FAIL-able one (construct validity, D-IMPL-246); the other two are report-only.
    # --- A8 / OI-252 (session 75, lane L1): the figure-drop census. Advisory only, and
    # deliberately fed from `documents.meta` rather than `km.audit_log` — see the module.
    Producer(
        name="figures",
        plane=figures.PLANE,
        fn=figures.check_drop_census,
        check_ids=figures.CHECK_IDS,
    ),
    # OI-363 (W8-3 lane L): the gateway latency reading, partitioned by CALLER. REPORT-ONLY by
    # construct — (c) its floor/ceiling under real emissions and (d) a known-better/known-worse
    # separation were never computed, so it emits OK or UNKNOWN and NOTHING else, attaches to no
    # strata gate and registers no trust instrument. A diagnostic is not a gate (D-IMPL-278 #1).
    Producer(
        name="llm_latency",
        plane=llm_latency.PLANE,
        fn=llm_latency.check_llm_latency,
        check_ids=llm_latency.CHECK_IDS,
    ),
    Producer(
        name="units",
        plane=units.PLANE,
        fn=units.check_unit_drift,
        check_ids=units.CHECK_IDS,
    ),
    Producer(
        name="resolution",
        plane=resolution.PLANE,
        fn=resolution.check_resolution,
        check_ids=resolution.CHECK_IDS,
    ),
    # PUS-P1-R3: the personal database's lockstep (DESIGN section 7.1). Its own owner-role connection to the
    # personal database; "not configured" (OK) where no personal owner DSN exists.
    Producer(
        name="personal_lockstep",
        plane=personal_lockstep.PLANE,
        fn=personal_lockstep.check_registered,
        check_ids=(personal_lockstep.CHECK_ID,),
    ),
    # PUS-T6.1b (lane pus-del's handoff, wave-2 brief 4.5): leftovers of a purged store and orphans of km_personal.
    # The same owner-role connection as the lockstep (inside a transaction); the file root from [personal].root.
    Producer(
        name="personal_purge",
        plane=personal_purge.PLANE,
        fn=personal_purge.check_registered,
        check_ids=personal_purge.CHECK_IDS,
    ),
    # K3 lane L1b (CONTRACT-K3 section 5, C-11, D-2169; FRAGMENT-P-ANCHOR r1.1 condition 7; PLAN-W11DEL r1 X-3; lane DEL-5's
    # fragment L1-health-registration.txt): the graph's three lever-gated checks (OK "not measured" while their lever is
    # off) and the removal routine's three unlevered ones, each its own producer so a failed read UNKNOWNs only its id.
    # Pre-registered by amendment PD-15 of the NEXT store-scoring class `w11-store` (controller D-2502;
    # scripts/w8-5/AMENDMENTS-score_f_w8.txt): each id allowed OK; the scored w9-storep classes stay as history.
    Producer(
        name="graph_standing_unread",
        plane=graph.PLANE,
        fn=graph.check_standing_unread,
        check_ids=(graph.STANDING_UNREAD_ID,),
    ),
    Producer(
        name="graph_person_distinct",
        plane=graph.PLANE,
        fn=graph.check_person_distinct,
        check_ids=(graph.PERSON_DISTINCT_ID,),
    ),
    Producer(
        name="removal_held_versions",
        plane=graph.REMOVAL_PLANE,
        fn=graph.check_held_versions,
        check_ids=(graph.HELD_VERSIONS_ID,),
    ),
    Producer(
        name="removal_file_steps",
        plane=removal_health.PLANE,
        fn=removal_health.check_file_steps,
        check_ids=(removal_health.FILE_STEPS_ID,),
    ),
    Producer(
        name="removal_set_aside",
        plane=removal_health.PLANE,
        fn=removal_health.check_set_aside,
        check_ids=(removal_health.SET_ASIDE_ID,),
    ),
    Producer(
        name="removal_stored_copies",
        plane=removal_health.PLANE,
        fn=removal_health.check_stored_copies,
        check_ids=(removal_health.STORED_COPIES_ID,),
    ),
)

#: The outlier detector is deliberately NOT a Producer: it returns findings and a scored-document
#: list alongside its CheckResult, and flattening that into the producer signature would either
#: lose the findings or smuggle them through mutable state. The runner calls it explicitly.
OUTLIER_CHECK_ID = "ingest.outlier"


def declared_check_ids() -> tuple[str, ...]:
    """Every check id the engine can emit, in render order."""
    ids: list[str] = []
    for producer in PRODUCERS:
        ids.extend(producer.check_ids)
    ids.append(OUTLIER_CHECK_ID)
    return tuple(ids)


#: Modules whose source is scanned for the hints they attach.
_HINT_SOURCES = (pipeline, wraps, outlier, lang, resolution, figures, figure_recovery, units)


def declared_undo_hints() -> tuple[str, ...]:
    """Every ``undo_hint`` literal the check code can attach.

    Derived by PARSING the check modules rather than by running them: most hints only appear on
    a failure branch, so a runtime sweep would prove nothing about exactly the paths that matter
    — and a hand-maintained list is a list that drifts. ``test_levers`` asserts every hint found
    here resolves to a real lever, which is what stops an alert rendering with no remedy.
    """
    import ast
    import inspect

    def _literals(node: ast.expr) -> list[str]:
        """String constants that can BE the hint's value.

        Descends only through the value-producing branches — a conditional's ``body``/``orelse``
        and a boolean operator's operands — and NEVER into an ``IfExp.test``. Walking the whole
        subtree would harvest comparison operands too: ``"quarantine_rerun" if
        cls_id.startswith("ingest.") else None`` would otherwise declare ``"ingest."`` a lever.
        """
        if isinstance(node, ast.Constant):
            return [node.value] if isinstance(node.value, str) else []
        if isinstance(node, ast.IfExp):
            return _literals(node.body) + _literals(node.orelse)
        if isinstance(node, ast.BoolOp):
            return [lit for value in node.values for lit in _literals(value)]
        return []

    hints: list[str] = []
    for module in _HINT_SOURCES:
        tree = ast.parse(inspect.getsource(module))
        for node in ast.walk(tree):
            if not isinstance(node, ast.keyword) or node.arg != "undo_hint":
                continue
            for literal in _literals(node.value):
                if literal not in hints:
                    hints.append(literal)
    return tuple(hints)
