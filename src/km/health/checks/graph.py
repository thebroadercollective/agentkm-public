"""The health checks K3 lane L1 BUILDS (session 147, K3 lanes L1a and L1b; DESIGN-KG r1.5 5.2 L1 "the
new ... health checks (... standing NULL older than a job)"; PLAN-W11DEL r1 X-3, controller D-2133: the removal routine's
held-versions check; FRAGMENT-P-ANCHOR r1.1 section 6 L1b: graph.person_distinct):

* ``graph.standing_unread`` — subject rows that no admission rule has read (``entities.standing IS NULL``) older than
  the orchestrator's stale-job timeout: the routine left a row unread (DESIGN-KG 1.2 THE COLUMN). WARN, never FAIL.
* ``removal.held_versions`` — the newer document versions held for an admin (R-147-74). Its BODY is W11-DEL's
  (``km.removal.health.check_held_versions``, lane DEL-5, merged); this module only gates and calls it.
* ``graph.person_distinct`` — a person's records that two rows differ (CONTRACT-K3 3.8 THE COST IS SEEN: "a km-health
  read (graph.person_distinct: WARN, never FAIL)"), counted from lane L3a's ``list_person_records`` by
  :func:`km.graph.contract.person_list.person_list_counts`; WARN while a standing record is not anchored
  (``person_list.ATTENTION_STATES``, lane L1b's reading of the level the fragment names). Lane L3a's function is BUILT
  (lane s147-k3-l3ap); on a tree without it, with the lever on, the check raises, the runner's UNKNOWN.

REGISTERED (K3 lane L1b, controller D-2502): each is its own producer in km.health.registry.PRODUCERS, beside lane
DEL-5's three unlevered removal checks. A new check id moves the W8-5 section F scorer's PRE-REGISTERED health vector
(tests/unit/health/test_disk_alert.py::TestNoNewCheckId pins the declared ids to the HV table of the class that scores
NEXT, scripts/w8-5/gen_f_rows_w8_5.py), so the six are admitted, each at OK, by amendment PD-15 of the class
`w11-store` (w9-storep is scored and stays as history; scripts/w8-5/AMENDMENTS-score_f_w8.txt). THE ENTRY CONDITION
(D-2169, C-11; FRAGMENT-P-ANCHOR r1.1 condition 7): registered before the first flip of [graph].enabled or
[intake].version_hold (the two levers they read); met by this registration once it is deployed.

ALL THREE ARE LEVER-GATED AND READ NOTHING WHILE THEIR LEVER IS OFF (DEP.05: a merge to main is a latent deploy, and
`km-health` runs on its timer from the main checkout): with [graph].enabled off every row's standing is NULL by
design and no person's record is read (FRAGMENT-P-ANCHOR r1.1 S-11: every read of the anchor is inside the lever and the
corpus plane), and with [intake].version_hold off nothing is held, so each returns OK "not measured" before any query.
The lever is read from ``ctx.cfg.toml`` through km.graph.contract.levers (km.toml-only keys, which no overlay moves). A
lever that is ON with its body missing raises, which the runner turns into UNKNOWN for the declared id: visible, never a
silent pass.
"""

from __future__ import annotations

import importlib

from sqlalchemy import text

from km.common.db import current_plane
from km.graph.contract.levers import graph_levers, intake_levers
from km.graph.contract.person_list import ATTENTION_STATES, person_list_counts
from km.health.context import HealthContext
from km.health.types import OK, WARN, CheckResult

__all__ = [
    "HELD_VERSIONS_FN",
    "HELD_VERSIONS_ID",
    "PERSON_DISTINCT_ID",
    "PERSON_LIST_FN",
    "PLANE",
    "REMOVAL_PLANE",
    "STANDING_UNREAD_ID",
    "check_held_versions",
    "check_person_distinct",
    "check_standing_unread",
]

PLANE = "graph"
REMOVAL_PLANE = "removal"
STANDING_UNREAD_ID = "graph.standing_unread"
HELD_VERSIONS_ID = "removal.held_versions"
#: W11-DEL DEL-5's body, ``module:function``; it takes the HealthContext and returns ``list[CheckResult]`` whose ids
#: are exactly (HELD_VERSIONS_ID,).
HELD_VERSIONS_FN = "km.removal.health:check_held_versions"
PERSON_DISTINCT_ID = "graph.person_distinct"
#: Lane L3a's read of a person's records (frozen row, CONTRACT-K3 3.7; built by lane s147-k3-l3ap):
#: ``fn(conn, *, graph, standing_only=True) -> list[dict]``, each dict carrying person_list.PERSON_LIST_KEYS.
PERSON_LIST_FN = "km.graph.link.distinct:list_person_records"

#: Rows of km.entities that no rule has read, older than the stale-job timeout (index entities_standing_idx, whose
#: predicate `standing IS NULL OR standing <> 'entity'` this statement implies; the plan is pinned by
#: tests/integration/graph/test_contract_indexes.py).
_UNREAD_SQL = text(
    "SELECT count(*) FROM km.entities"
    " WHERE standing IS NULL AND status = 'active'"
    "   AND created_at < now() - make_interval(secs => :age)"
)


def _stale_job_s(toml: dict) -> int:
    orch = toml.get("orchestrator") or {}
    v = orch.get("stale_running_timeout_s", 7200) if isinstance(orch, dict) else 7200
    return int(v) if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 7200


def check_standing_unread(ctx: HealthContext) -> list[CheckResult]:
    levers = graph_levers(ctx.cfg.toml)
    if not levers.enabled:
        return [
            CheckResult(
                check_id=STANDING_UNREAD_ID,
                plane=PLANE,
                status=OK,
                measured={"graph_enabled": False},
                evidence="km.toml [graph].enabled (km.graph.contract.levers)",
                detail="graph OFF: standing is not written, so it is not measured",
            )
        ]
    age = _stale_job_s(ctx.cfg.toml)
    ctx.bound()
    n = int(ctx.conn.execute(_UNREAD_SQL, {"age": age}).scalar_one())
    return [
        CheckResult(
            check_id=STANDING_UNREAD_ID,
            plane=PLANE,
            status=WARN if n else OK,
            measured={"graph_enabled": True, "unread_rows": n, "older_than_s": age},
            evidence="km.entities standing IS NULL AND status = 'active', older than [orchestrator].stale_running_timeout_s",
            detail=(
                f"{n} active subject row(s) no admission rule has read, older than {age} s"
                if n
                else "every active subject row older than a job has a standing"
            ),
        )
    ]


def check_held_versions(ctx: HealthContext) -> list[CheckResult]:
    levers = intake_levers(ctx.cfg.toml)
    if not levers.version_hold:
        return [
            CheckResult(
                check_id=HELD_VERSIONS_ID,
                plane=REMOVAL_PLANE,
                status=OK,
                measured={"version_hold": False},
                evidence="km.toml [intake].version_hold (km.graph.contract.levers)",
                detail="version hold OFF: nothing is held, so it is not measured",
            )
        ]
    module, _, fn = HELD_VERSIONS_FN.partition(":")
    body = getattr(importlib.import_module(module), fn)
    return list(body(ctx))


def check_person_distinct(ctx: HealthContext) -> list[CheckResult]:
    """A person's standing records and what they cost (CONTRACT-K3 3.8 THE COST IS SEEN): WARN while one is not anchored
    (person_list.ATTENTION_STATES), never FAIL. Off the corpus plane or with [graph].enabled off: OK "not measured", with
    no import of lane L3a's module and no statement (FRAGMENT-P-ANCHOR r1.1 S-11)."""
    levers = graph_levers(ctx.cfg.toml)
    if current_plane() != "corpus" or not levers.enabled:
        return [
            CheckResult(
                check_id=PERSON_DISTINCT_ID,
                plane=PLANE,
                status=OK,
                measured={"graph_enabled": levers.enabled, "plane": current_plane()},
                evidence="km.toml [graph].enabled (km.graph.contract.levers); km.common.db.current_plane",
                detail="graph OFF or not the shared store: a person's records are not read, so they are not measured",
            )
        ]
    module, _, fn = PERSON_LIST_FN.partition(":")
    body = getattr(importlib.import_module(module), fn)
    ctx.bound()
    counts = person_list_counts(body(ctx.conn, graph=levers, standing_only=True))
    n = counts.attention
    return [
        CheckResult(
            check_id=PERSON_DISTINCT_ID,
            plane=PLANE,
            status=WARN if n else OK,
            measured={"graph_enabled": True, **counts.as_dict()},
            evidence=f"{PERSON_LIST_FN} (PERSON_RECORDS_SQL); km.graph.contract.person_list.person_list_counts",
            detail=(
                f"{counts.standing_records} standing record(s) of a person ({counts.anchored} anchored, {counts.by_name} by name,"
                f" {counts.binds_nothing} binding nothing); {counts.names_closed} name(s) closed;"
                f" {counts.rows_minted} extra row(s) carry their sides (beyond one a side; not a count of mints)"
                + (f"; {n} not anchored ({', '.join(ATTENTION_STATES)})" if n else "")
            ),
        )
    ]
