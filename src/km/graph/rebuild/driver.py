"""THE REBUILD DRIVER (DESIGN-KG r1.6 1.11 THE REBUILD, THE ORDER RULE, steps (0) .. (6); 2.2; MG-10; PLAN-K3 r1 L9b;
PLAN-W11DEL r1 AL-9.1): tear the claim layer down and run THE ROUTINE from `resolve` on the STORED extraction payloads, in
one fixed order, so that two rebuilds of one input are one graph. No extraction call is made.

TWO MODES, one code path:
  RECORD   (C-G, C-P): the stages call the plane; the run writes its log (km.graph_replay_log: vectors at the client
           seam, G-VEC lists through lane L3a's link_store, guard outcomes through lane L2's hook, its own address map).
  REPLAY   (the switch copy, a fresh copy for T-S13): the recorded run's bundle is imported first
           (km.graph.rebuild.decisions); every embed is served from the log, every G-VEC list and decision is a log hit,
           and any other model call outside page writing is a MISS that STOPS the run (1.11 (4)).

THE ORDER RULE, as run here:
  (i)   STORE-WIDE FIRST: every document's claim layer torn down by DEL-4's payload-keeping teardown
        (km.claims.reextract:teardown_claim_layer, frozen; its run id recovered first by
        eval/tools/remediate_hard_id.py and a document without one REFUSED by scripts/s75/reresolve_docs.py's own
        refusal, both imported by path); then today's subject rows RETIRED by lane L2's sweep
        (km.graph.subjects.retire:sweep_unevidenced), every page still published WITHDRAWN by lane L6's
        (km.synth.removal:withdraw_pages), the open review items of the entity kinds MACHINE-CLOSED (one audit row; undone
        by :func:`reopen_items`), and the jobs those acts queued closed as superseded. Nothing is re-implemented (AL-9.1).
  (ii)  resolve -> relate -> admit for ALL documents in ONE fixed order (ingest time, then id), one document at a time,
        through the orchestrator's own run_job; a HELD version is skipped (R-147-74), and so is a document the
        extract stage never reads (a spreadsheet, a code file, quoted text only: D-2586); after each document the rows it
        minted enter the run's address map.
  (iii) link ONCE over the whole store (lane L3a's link_store, which keeps the same order); the per-document link jobs
        it supersedes are closed, and each document is handed on to contradict as the stage would (the chain contract).
  (iv)  contradict (and any cluster job) in the fixed order.
  (v)   pages: every queued regen_pages job.
  Then THE JOB RULE: no queued job is left (asserted), and the end row holds the partition digest and the log digest.

REFUSALS (preflight; codes and counts, never text): a database named km or a personal one (1.11 (7): the teardown never
runs on a database named km), the personal plane, an open job, a document without staged payloads or run id, facts or
relations on a document the rebuild does not run (they would stay candidates), a PERSON's merge in force (CONTRACT-K3 5
condition 6) or any of condition 4's acts, unless the controller's recorded waiver is named; [removal].retire_unevidenced
off; a callee not on main (lane L2's retire, lane L6's withdrawal) or, with [graph].enabled on, a stage still the CF-1
stub (the interim rule); an unfinished earlier run on this store; a stage with no handler in this process; in a replay, an import that does not verify, and a
bundle whose manifest records no partition digest (bundle.no_partition: its end reading could compare nothing)."""

from __future__ import annotations

import importlib.util
import inspect
import json
import re
import sys
import threading
import uuid
import weakref
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import ModuleType
from typing import Any, Final

from sqlalchemy import Connection, Engine, event, text

from km.claims.ocr_confidence import documents_missing_page_files
from km.graph.contract.chain import chain_entity_ids, chain_payload, next_stage
from km.graph.contract.levers import graph_levers, removal_levers
from km.graph.contract.removal import RETIRE_SET_LABEL
from km.graph.contract.vocab import STAGE_ADMIT, STAGE_LINK
from km.graph.errors import ContractViolation, GraphStageNotBuilt
from km.graph.rebuild import decisions as dlog
from km.graph.rebuild.digest import advisory_digest, fact_digest, partition_digest, payload_digest
from km.graph.rebuild.identity import person_acts, rebuild_documents
from km.graph.rebuild.jobs import (
    NO_PAGES,
    ClientSeam,
    claim_job,
    client_seam,
    close_superseded,
    queued_census,
    queued_jobs,
)
from km.graph.rebuild.log import LogSource, MintMap, Recorder, log_digest, new_run_id, run_counts
from km.graph.rebuild.session import MODE_RECORD, MODE_REPLAY, RebuildSession, activate

__all__ = [
    "AUDIT_ACTION",
    "ITEMS_CLOSER_DEFAULT",
    "cache_records",
    "ITEM_KINDS",
    "Driver",
    "Preflight",
    "held_items",
    "reopen_items",
]

AUDIT_ACTION: Final = "graph.replay"
#: OI-1312 (INV.03): the documented ``decided_by`` of a rebuild's machine close when no machine name is given or recorded
#: (km.graph.rebuild.decisions: the closer, and why a replay never stamps its initiator).
ITEMS_CLOSER_DEFAULT: Final = dlog.ITEMS_CLOSER_DEFAULT
#: Today's open review items a rebuild machine-closes (1.11 (i): "open review items of the entity kinds").
ITEM_KINDS: Final = ("entity_provisional", "entity_merge")
#: The per-document stages of order rule (ii), in chain order.
DOC_STAGES: Final = ("resolve", "relate", STAGE_ADMIT)
#: The stages of order rule (iv) and (v).
CONFLICT_STAGES: Final = ("contradict", "cluster")
PAGE_STAGE: Final = "regen_pages"
#: Databases the teardown never runs on (1.11 (7); the personal plane has no rebuild, R-147-80).
_REFUSED_NAMES: Final = ("km", "km_personal", "km_e2e")
_REPO = Path(__file__).resolve().parents[4]
#: The sweep's count label of what it would retire (lane L2's UNEVIDENCED_LABEL), and a bound on its calls.
_UNEVIDENCED: Final = "entities.unevidenced"
_SWEEP_MAX_CALLS: Final = 10_000


# ------------------------------------------------------------------------------------- the two imports BY PATH (I-g)


def _by_path(name: str, relpath: str) -> ModuleType:
    """A repository tool imported by its path (CONTRACT-K3 3.7: imported by path, not moved). Once loaded, the same
    module object is reused (``sys.modules``)."""
    if name in sys.modules:
        return sys.modules[name]
    path = _REPO / relpath
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise GraphStageNotBuilt(f"rebuild:{name}", "DEL-4")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[name]
        raise
    return module


def reresolve_tool() -> ModuleType:
    """scripts/s75/reresolve_docs.py: its ``plan`` holds the refusal (a document with no staged payload or no recoverable
    run id is REFUSED, C1). It imports eval/tools/remediate_hard_id.py itself, by its bare name."""
    return _by_path("s75_reresolve_docs", "scripts/s75/reresolve_docs.py")


def recover_run_id(conn: Connection, doc_id: uuid.UUID) -> dict[str, Any]:
    """eval/tools/remediate_hard_id.py:recover_run_id, the one the refusal calls."""
    return reresolve_tool().recover_run_id(conn, doc_id)


# --------------------------------------------------------------------------------------- the callees of other lanes


def _callee(module: str, name: str, lane: str) -> Callable[..., Any]:
    """A frozen name of another lane (CONTRACT-K3 3.7), imported where it is called: a module not on main is a visible
    refusal of the run, never a silent skip."""
    try:
        mod = importlib.import_module(module)
    except ModuleNotFoundError as exc:
        if exc.name is None or not (module == exc.name or module.startswith(exc.name + ".")):
            raise
        raise GraphStageNotBuilt(f"rebuild:{name}", lane) from exc
    fn = getattr(mod, name, None)
    if fn is None:
        raise GraphStageNotBuilt(f"rebuild:{name}", lane)
    return fn


#: The frozen names the order rule calls: (module, function, owning lane).
CALLEES: Final = (
    ("km.claims.reextract", "teardown_claim_layer", "DEL-4"),
    ("km.graph.subjects.retire", "sweep_unevidenced", "L2"),
    ("km.synth.removal", "withdraw_pages", "L6"),
)


def caller_toml(fn: Callable[..., Any], toml: Mapping[str, Any]) -> dict[str, Any]:
    """REVIEW-L9b-code m-5: lane L2's sweep reads [removal].retire_unevidenced from the CALLER's configuration when it takes
    ``toml`` (keyword-only, beyond the frozen call; s147-k3-l2 ed16f657a); the frozen call alone reads the process
    km.toml. The driver hands its own configuration wherever the callee takes it."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    return {"toml": toml} if "toml" in params else {}


def missing_callees() -> list[str]:
    """The callees not importable on this tree (``lane:function``)."""
    out = []
    for module, name, lane in CALLEES:
        try:
            _callee(module, name, lane)
        except GraphStageNotBuilt:
            out.append(f"{lane}:{name}")
    return out


def absent_handlers() -> list[str]:
    """The stages this rebuild runs that have no handler in THIS process. Registration is an import side effect of
    km.orchestrator.stages, which a worker does and a fresh command line did not (D-2589, found by rehearsal P-2: the
    run tore the claim layer down and then met a KeyError). Loads the registry, then reads it: before any write."""
    from km.orchestrator import stages  # noqa: F401 -- registers every stage handler
    from km.orchestrator.registry import HANDLERS

    needed = (*DOC_STAGES, STAGE_LINK, *CONFLICT_STAGES, PAGE_STAGE)
    return [s for s in needed if s not in HANDLERS]


# ------------------------------------------------------------------------------------------------------ the preflight


@dataclass(frozen=True)
class Preflight:
    """What the run would do, and why it refuses (codes with counts; never text)."""

    database: str
    documents: tuple[uuid.UUID, ...]
    skipped: Mapping[str, int]
    run_ids: Mapping[uuid.UUID, Mapping[str, Any]]
    graph_enabled: bool
    person: Mapping[str, Any]
    refusals: tuple[str, ...]

    def record(self) -> dict[str, Any]:
        """The preflight as counts (the CLI prints it; the start row holds it)."""
        return {
            "database": self.database,
            "documents": len(self.documents),
            "skipped": dict(self.skipped),
            "graph_enabled": self.graph_enabled,
            "person": {k: (len(v) if isinstance(v, list) else v) for k, v in self.person.items()},
            "refusals": list(self.refusals),
        }


_OUTSIDE_SQL = text(
    "SELECT (SELECT count(*) FROM km.claims WHERE doc_id <> ALL(CAST(:docs AS uuid[]))) AS claims,"
    " (SELECT count(*) FROM km.relations r WHERE NOT EXISTS (SELECT 1 FROM km.chunks c WHERE c.chunk_id = r.chunk_id"
    "   AND c.doc_id = ANY(CAST(:docs AS uuid[])))) AS relations"
)
_UNFINISHED_SQL = text(
    "SELECT s.ref ->> 'run_id' FROM km.audit_log s WHERE s.action = 'graph.replay' AND s.ref ->> 'act' = 'start'"
    " AND NOT EXISTS (SELECT 1 FROM km.audit_log e WHERE e.action = 'graph.replay' AND e.ref ->> 'act' = 'end'"
    "   AND e.ref ->> 'run_id' = s.ref ->> 'run_id') ORDER BY s.id"
)


def unfinished_runs(conn: Connection) -> list[str]:
    """The runs that were started on this store and not ended. Reads only."""
    return list(conn.execute(_UNFINISHED_SQL).scalars())


#: The engines whose connections assert their database (one listener an engine), keyed by the ENGINE itself, held
#: weakly (REVIEW-L9b-code m-11: an id() is reused once its engine is gone, so a new engine could read "one engine, two
#: databases" or skip its guard in a long-lived process).
_GUARDED: weakref.WeakKeyDictionary[Engine, str] = weakref.WeakKeyDictionary()


def _database_guard(engine: Engine, expected: str) -> None:
    """current_database() asserted at EACH new connection of the run's engine (1.11 (2a); config.py's driver rule)."""

    def check(dbapi_connection: Any, _record: Any) -> None:
        cur = dbapi_connection.cursor()
        try:
            cur.execute("SELECT current_database()")
            got = cur.fetchone()[0]
        finally:
            cur.close()
        if got != expected:
            raise ContractViolation(
                "the rebuild's connection reached another database than the one it names"
            )

    held = _GUARDED.get(engine)
    if held is None:
        event.listen(engine, "connect", check)
        _GUARDED[engine] = expected
        engine.dispose()
    elif held != expected:
        raise ContractViolation("one engine, two databases")


def _pool_room(engine: Engine) -> int | None:
    """The connections the engine's pool hands out at once (km.common.db.pool_room)."""
    from km.common.db import pool_room

    return pool_room(engine)


#: REVIEW-L9b-FOLD-SCOPED N-M1 (controller D-2395): the connections a page fan-out needs BESIDE its N renders (each holds
#: its read connection through the model work): the driver's own two, km.common.db's proof "THE ONE PROCESS SIZED
#: OTHERWISE" (its main thread, and a turn for the short own-transaction rows a render writes while it holds its read).
PAGE_POOL_MARGIN: Final = 2


def page_pool_room(page_workers: int, *, no_pages: bool = False) -> int | None:
    """The pool room (pool_size + max_overflow) a run of ``page_workers`` side by side needs, or None when its pages run
    one at a time or not at all (km.toml's worker pool, as every worker has). scripts/k3/rebuild.py sizes its process's
    worker pool to this before its first get_engine() (km.common.db.size_worker_pool); the preflight refuses below it."""
    if no_pages or page_workers <= 1:
        return None
    return page_workers + PAGE_POOL_MARGIN


def _plane() -> str:
    """The process's plane (km.common.db.current_plane), read through this one name so that a test can put the driver
    alone on the personal plane without rerouting every other reader (REVIEW-L9b-code m-14, x05)."""
    from km.common.db import current_plane

    return current_plane()


def _refused_name(name: str) -> bool:
    return (
        name in _REFUSED_NAMES
        or name.endswith("_personal")
        or name.endswith("_pers")
        or name.startswith(_REFUSED_PREFIXES)
    )


#: THE COPY ALLOW-LIST (DRIVER-NOTE-L9b r1a N-1; REVIEW-L9a-r0 m-13): a WRITING run accepts ONLY these ANCHORED names: the
#: switch copy (its stamp form only), C-G / C-B6 / C-P and their twins, T-S13's and the rehearsals' scratch databases, a
#: lane or test database. The refusals are read FIRST: km_switch_failed_ begins with km_switch_, and km_preswitch_ is the
#: production database kept as the way back after a swap (the owner's to drop).
_REFUSED_PREFIXES: Final = ("km_preswitch_", "km_switch_failed_")
SWITCH_COPY_RE: Final = re.compile(r"km_switch_20[0-9]{6}T[0-9]{6}Z")
#: the copy scripts/k3/swap.py swaps in on a rehearsal (live km_test_<x>; its stamp keeps T and Z)
REHEARSAL_SWITCH_COPY_RE: Final = re.compile(r"km_test_[a-z0-9_]+__switch_20[0-9]{6}T[0-9]{6}Z")
COPY_NAME_RES: Final = (
    SWITCH_COPY_RE,
    re.compile(r"km_clone_[a-z0-9_]+"),
    re.compile(r"km_scratch_[a-z0-9_]+"),
    re.compile(r"km_test[a-z0-9_]*"),
    # the copy scripts/k3/swap.py swaps in on a rehearsal (live km_test_<x>; its stamp keeps T and Z): a plain copy here,
    # so that a rehearsal can replay and empty the log on the database it then swaps (REVIEW-L9b-FOLD-SCOPED n-3)
    REHEARSAL_SWITCH_COPY_RE,
)


#: RUNBOOK-TEST-SWITCH r2 K-10 (DRIVER-NOTE-L9b r2 F-d): the preflight's refusal of a replay whose bundle carries no
#: recorded partition (exported without `--partition`): such a replay could compare nothing (partition_equal null)
BUNDLE_NO_PARTITION: Final = "bundle.no_partition"
_SHA256_HEX: Final = re.compile(r"[0-9a-f]{64}")


def recorded_partition(manifest: Mapping[str, Any]) -> str | None:
    """The partition digest a bundle's manifest recorded at its export (`rebuild.py export --partition`), or None when
    it carries none: no key, a null, a value that is not a mapping, or a sha256 that is not 64 lowercase hex (the form
    :func:`km.graph.rebuild.digest.partition_digest` writes). A replay of such a bundle is REFUSED before any write
    (:data:`BUNDLE_NO_PARTITION`): its end reading would have nothing to compare the copy's digest with."""
    part = manifest.get("partition")
    if not isinstance(part, Mapping):
        return None
    sha = part.get("sha256")
    return sha if isinstance(sha, str) and _SHA256_HEX.fullmatch(sha) else None


def name_refusals(
    name: str, *, waiver: str | None = None, fresh: bool = False, no_pages: bool = False
) -> list[str]:
    """N-1 and N-2 (b): the refusals a writing run reads from its database's NAME, before any write."""
    if _refused_name(name):
        return ["database.refused_name"]
    if not any(p.fullmatch(name) for p in COPY_NAME_RES):
        return ["database.not_a_copy"]
    out = []
    switch = SWITCH_COPY_RE.fullmatch(name) is not None
    if switch and waiver:
        # R-147-75 (2), INV.03: on the switch no person's decision is replaced; only an owner ruling could waive it
        out.append("person.waiver_on_switch_copy")
    if fresh and (switch or REHEARSAL_SWITCH_COPY_RE.fullmatch(name)):
        # a switch copy replays C-G's decisions; it never forgets them. Lane L9c (E-13): the rehearsal's switch copy
        # too, so that `km adjudicate link fresh` and this driver's --fresh read ONE rule (km.graph.link.run
        # .fresh_refusals) and the switch family is refused in both its name forms (no runbook line types `fresh`)
        out.append("fresh.on_switch_copy")
    if switch and no_pages:
        # N-8: --no-pages is T-S13's and the rehearsals' form; on the switch copy (i) withdraws every page and none
        # would be written again before the swap (REVIEW-L9b-FOLD-SCOPED n-1)
        out.append("no_pages.on_switch_copy")
    return out


# ---------------------------------------------------------------------------------------------------------- the driver


@dataclass
class Driver:
    """One rebuild of the store ``engine`` reaches. ``config``: the Config the stages run under (its toml holds the
    levers the run reads). ``bundle`` (replay): the recorded run's decision-log bundle."""

    #: never in a repr: a failing assertion on a Driver attribute prints the object, and the Config holds the DSN with
    #: its password and the gateway key (the lane's own leak; the engine's URL is masked, but kept out as well)
    engine: Engine = field(repr=False)
    config: Any = field(repr=False)
    actor: str
    mode: str = MODE_RECORD
    bundle: Path | None = None
    #: CONTRACT-K3 5 conditions 4 and 6: the controller's recorded waiver (a D-row id), or None
    waiver: str | None = None
    #: the cache line (controller D-2235, D-2246): before a RECORD run on a scratch copy, forget every earlier machine
    #: decision (lane L3a's start_fresh, lane L4's forget), so that the run is asked afresh
    fresh: bool = False
    code_sha: str = ""
    #: THE MODEL PLANE (L9a review R-1): the run's URLs from the PROCESS ENVIRONMENT only
    #: (km.common.config.driver_plane_urls); applied to the config every stage gets, so that no URL comes from the
    #: /etc/km/env fallback load_config applies (with km-dispatch stopped in the window, a dispatcher URL taken from
    #: that file would block the first page-writing call). None: read here, the gateway required, the dispatcher not.
    plane: Any = None
    #: refuse unless the dispatcher is dark (the window: km-dispatch is stopped)
    expect_dark: bool = False
    worker: str = "system:rebuild"
    log: Callable[[str], None] = field(default=lambda _m: None, repr=False)
    run_id: str = field(default_factory=new_run_id)
    counts: dict[str, int] = field(default_factory=dict)
    #: PLANE.13 (OI-390; DRIVER-NOTE r1a N-10): the page jobs of order rule (v) run this many at a time (the page
    #: writer's engine cap, given by the runline: with the dispatcher dark nothing else limits it). Pages are not
    #: replayed and decide no join, so their order is free; every other stage stays serial in the fixed order.
    #: Each render holds a pooled connection: the process's worker pool needs page_workers + 2 (:func:`page_pool_room`),
    #: which scripts/k3/rebuild.py sizes itself (no km.toml edit); the preflight refuses "page_workers.over_pool" below it.
    page_workers: int = 1
    #: DRIVER-NOTE r1a N-8 (T-S13 and the rehearsals, run with no serve): a REPLAY that writes no page: the page jobs of
    #: (v) are closed unrun by one recorded act (reason code NO_PAGES), no page-writing engine is read and no model is
    #: called. A replay only (a recorded build writes its pages).
    no_pages: bool = False
    #: N-8 / PLANE.24: the page writer's engines' identity as the ENGINE reports it, read at the run's start (an engine
    #: that does not answer REFUSES before the first write: the window's only point-of-use read of the serve, R-2) and at
    #: its end (a change, or an engine that no longer answers, sets engines_equal false: the CLI's STOP). (alias) ->
    #: the record or None. None here: the statement + gateway route (``_serve_identity``, OI-1320; no engine host).
    engine_identity: Callable[[str], Mapping[str, Any] | None] | None = field(
        default=None, repr=False
    )
    _counts_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    #: OI-1312: the ``decided_by`` the run's machine close stamps (a ``system:`` name, never the initiator ``actor``) and
    #: where it came from ('actor', 'default', 'manifest'), set at the run's start
    _closer: str = field(default="", init=False, repr=False)
    _closer_source: str = field(default="", init=False, repr=False)
    #: the link stage's own calls record of phase (iii) (m-10), empty when link did not run
    _link_calls: dict[str, Any] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.mode not in (MODE_RECORD, MODE_REPLAY):
            raise ContractViolation("rebuild mode: record or replay")
        if (self.mode == MODE_REPLAY) != (self.bundle is not None):
            raise ContractViolation("a replay names its bundle; a record run names none")
        if not isinstance(self.page_workers, int) or not 1 <= self.page_workers <= 64:
            raise ContractViolation("page_workers: 1 .. 64")
        if self.fresh and self.mode == MODE_REPLAY:
            raise ContractViolation("a replay reads the recorded decisions: it is never run fresh")
        if self.no_pages and self.mode != MODE_REPLAY:
            raise ContractViolation("--no-pages: a replay only (a recorded build writes its pages)")
        if not self.actor or len(self.actor) > 200 or not self.actor.isprintable():
            raise ContractViolation("actor: a printable name of at most 200 characters")
        from km.common.config import driver_plane_urls

        if self.plane is None:
            self.plane = driver_plane_urls(gateway=True, dispatcher=False)
        if self.expect_dark and self.plane.dispatcher is not None:
            raise ContractViolation("plane: the dispatcher is not dark (--expect-dark)")
        self.config = self.plane.apply(self.config)

    def _bump(self, label: str, n: int = 1) -> None:
        with self._counts_lock:
            self.counts[label] = self.counts.get(label, 0) + n

    # ---- preflight
    def preflight(self) -> Preflight:
        refusals: list[str] = []
        toml = self.config.toml
        graph_on = graph_levers(toml).enabled
        with self.engine.connect() as conn:
            name = str(conn.execute(text("SELECT current_database()")).scalar_one())
            refusals += name_refusals(
                name, waiver=self.waiver, fresh=self.fresh, no_pages=self.no_pages
            )
            if _plane() != "corpus":
                refusals.append("plane.personal")
            open_jobs = queued_census(conn)
            running = int(
                conn.execute(
                    text("SELECT count(*) FROM km.jobs WHERE status = 'running'")
                ).scalar_one()
            )
            if open_jobs or running:
                refusals.append(f"jobs.open={sum(open_jobs.values()) + running}")
            docs, skipped = rebuild_documents(conn)
            if not docs:
                refusals.append("documents.none")
            # OI-1274: resolve would refuse such a document, but only after the store-wide teardown had committed
            files_short = documents_missing_page_files(
                conn, Path(self.config.paths["derived"]), docs, self.config.toml
            )
            if files_short:
                refusals.append(f"derived.page_files_missing={files_short}")
            run_ids: dict[uuid.UUID, Mapping[str, Any]] = {}
            refuse_c1 = 0
            tool = reresolve_tool()
            for doc in docs:
                try:
                    planned = tool.plan(conn, [doc]) if not (open_jobs or running) else None
                except SystemExit:
                    refuse_c1 += 1
                    continue
                if planned is None:
                    got = recover_run_id(conn, doc)
                    if got["run_id"] is None:
                        refuse_c1 += 1
                        continue
                    run_ids[doc] = {"run_id": str(got["run_id"]), "n_passes": got["n_passes"]}
                else:
                    d = planned["docs"][0]
                    run_ids[doc] = {"run_id": d["run_id"], "n_passes": d["n_passes"]}
            if refuse_c1:
                refusals.append(f"documents.refused_c1={refuse_c1}")
            outside = conn.execute(_OUTSIDE_SQL, {"docs": [str(d) for d in docs]}).one()
            if outside.claims or outside.relations:
                refusals.append(
                    f"claims.outside_rebuild={int(outside.claims) + int(outside.relations)}"
                )
            person = person_acts(conn)
            if person["merges_in_force"] and not self.waiver:
                refusals.append(f"person.merges_in_force={len(person['merges_in_force'])}")
            acts = sum(v for k, v in person.items() if k != "merges_in_force")
            if acts and not self.waiver:
                refusals.append(f"person.acts={acts}")
            unfinished = unfinished_runs(conn)
            if unfinished:
                refusals.append(f"run.unfinished={len(unfinished)}")
            if self.mode == MODE_REPLAY:
                assert self.bundle is not None
                manifest = dlog.read_manifest(self.bundle)
                if recorded_partition(manifest) is None:
                    refusals.append(BUNDLE_NO_PARTITION)
                if run_counts(conn, str(manifest["source_run"])) and dlog.verify_import(
                    conn, manifest
                ):
                    refusals.append("replay.import_differs")
        need = page_pool_room(self.page_workers, no_pages=self.no_pages)
        if need is not None:
            # REVIEW-L9b-FOLD-SCOPED N-M1: a page render HOLDS its pooled read connection through the model work
            # (km.synth.regen_pages.RegenPagesHandler.prepare; km.common.db's pool proof), and the driver's process has
            # ONE worker pool (get_engine()); N renders side by side need N connections (each page job's claim, commit
            # and status read run strictly one after another) and the driver's own two, else a waiting job meets
            # QueuePool's timeout mid-run. The command line sizes the pool (D-2395); this guards every other path.
            from km.common.db import get_engine

            rooms = [
                r for r in (_pool_room(self.engine), _pool_room(get_engine())) if r is not None
            ]
            if rooms and min(rooms) < need:
                refusals.append(f"page_workers.over_pool={need}>{min(rooms)}")
        if not removal_levers(toml).retire_unevidenced:
            refusals.append("lever.retire_unevidenced_off")
        refusals += [f"pending.{m}" for m in missing_callees()]
        refusals += [f"handler.absent.{s}" for s in absent_handlers()]
        refusals += self._sweep_readiness()
        if graph_on:
            from km.orchestrator.registry import HANDLERS

            refusals += [
                f"interim.{s}"
                for s in (STAGE_ADMIT, STAGE_LINK)
                if getattr(HANDLERS.get(s), "inert", False)
            ]
        return Preflight(name, tuple(docs), skipped, run_ids, graph_on, person, tuple(refusals))

    def _sweep_readiness(self) -> list[str]:
        """REVIEW-L9b-code m-4: what lane L2's sweep would refuse only AFTER the store-wide teardown has committed (the copy
        then spent), asked BEFORE any write: its census of subject-row readers (while a reader of another lane does not
        skip a retired row, the automatic retirement refuses: AL-2.4, km.graph.subjects.census.require_ready), and a dry
        run of the sweep itself (apply=False writes nothing). Codes with counts."""
        out: list[str] = []
        try:
            census = importlib.import_module("km.graph.subjects.census")
        except ModuleNotFoundError as exc:
            if exc.name not in ("km.graph.subjects.census", "km.graph.subjects"):
                raise
            census = None
        if census is not None:
            waiting = census.pending()
            if waiting:
                out.append(f"pending.census={len(waiting)}")
        try:
            sweep = _callee("km.graph.subjects.retire", "sweep_unevidenced", "L2")
        except GraphStageNotBuilt:
            return out  # refused already as pending.L2:sweep_unevidenced
        try:
            with self.engine.connect() as conn:
                sweep(conn, actor=self.actor, apply=False, **caller_toml(sweep, self.config.toml))
        except ContractViolation:
            out.append("sweep.refused")
        return out

    # ---- the run
    def run(self) -> dict[str, Any]:
        """Preflight, then the whole order rule. Returns the run's record (counts, digests). Raises on a refusal, a job
        that does not end 'done', a replay miss or a job left queued."""
        started_at = _utc_now()
        self.log(self.plane.describe())
        engines_start = self._engines("start")
        unread = [a for a, r in engines_start.items() if not _answered(r)]
        if unread:
            raise ContractViolation(
                "rebuild refused: engine.unread=" + ",".join(unread) + " (page writing needs it)"
            )
        guard = _route_guard_refusals(engines_start)
        if guard:
            raise ContractViolation("rebuild refused: " + "; ".join(guard))
        pre = self.preflight()
        if pre.refusals:
            raise ContractViolation("rebuild refused: " + ", ".join(pre.refusals))
        _database_guard(self.engine, pre.database)
        recorder = Recorder(self.run_id) if self.mode == MODE_RECORD else None
        mints = MintMap(self.run_id)
        manifest: Mapping[str, Any] | None = None
        source: LogSource | None = None
        if self.mode == MODE_REPLAY:
            assert self.bundle is not None
            manifest = dlog.read_manifest(self.bundle)
            with self.engine.begin() as conn:
                if not run_counts(conn, str(manifest["source_run"])):
                    dlog.import_bundle(conn, self.bundle, actor=self.actor)
            with self.engine.connect() as conn:
                bad = dlog.verify_import(conn, manifest)
            if bad:
                raise ContractViolation(
                    "replay refused: the imported log differs from its record: " + ", ".join(bad)
                )
            source = LogSource(
                self.engine, source_run=str(manifest["source_run"]), run_id=self.run_id, mints=mints
            )
            # a replay stamps the RECORDED run's machine closer (or the documented default), never its initiator
            self._closer, self._closer_source = dlog.manifest_closer(manifest)
        else:
            self._closer = dlog.items_closer(self.actor)
            self._closer_source = "actor" if self._closer == self.actor else "default"
        seam = ClientSeam(self.mode, source=source)
        session = RebuildSession(self.run_id, self.mode, recorder=recorder, source=source)
        with self.engine.connect() as conn:
            before = {
                "payloads": payload_digest(conn),
                "facts": fact_digest(conn),
                "advisory": advisory_digest(conn),
            }
        start = self._audit(
            {
                "act": "start",
                "mode": self.mode,
                "source_run": None if manifest is None else manifest["source_run"],
                "code_sha": self.code_sha,
                "fresh": self.fresh,
                "waiver": self.waiver,
                "dispatcher": "dark" if self.plane.dispatcher is None else "set",
                "preflight": pre.record(),
                "page_workers": self.page_workers,
                "no_pages": self.no_pages,
                "engines": engines_start,
                "closer": self._closer,
                "closer_source": self._closer_source,
            }
        )
        with activate(session), client_seam(seam):
            if self.fresh:
                self._fresh()
            self._phase_i(pre)
            self._phase_ii(pre, start, seam, recorder, mints, source)
            if pre.graph_enabled:
                self._phase_iii(pre, start, seam, recorder, mints, source)
            self._drain(CONFLICT_STAGES, pre, seam, recorder, source)
            self._drain_pages(pre, seam, recorder, source)
            with self.engine.connect() as conn:
                left = queued_census(conn)
            if left:
                raise ContractViolation(
                    "rebuild stopped: jobs left queued: "
                    + ", ".join(f"{k}={v}" for k, v in sorted(left.items()))
                )
        with self.engine.connect() as conn:
            after = {
                "payloads": payload_digest(conn),
                "facts": fact_digest(conn),
                "advisory": advisory_digest(conn),
            }
            partition = partition_digest(conn)
            n_log, d_log = log_digest(conn, self.run_id)
            cache = cache_records(conn, since_audit_id=start, link=self._link_calls)
        engines_end = self._engines("end")
        record: dict[str, Any] = {
            "act": "end",
            "mode": self.mode,
            "counts": dict(sorted(self.counts.items())),
            "recorder": {} if recorder is None else dict(sorted(recorder.counts.items())),
            "misses": 0 if source is None else len(source.misses),
            "inputs_equal": before == after,
            "before": before,
            "after": after,
            "partition": partition,
            "log": {"rows": n_log, "sha256": d_log},
            "cache": cache,
            "outside": self._outside(started_at),
            **_engine_reading(engines_start, engines_end),
        }
        if manifest is not None:
            # the preflight refused a bundle with no recorded partition (BUNDLE_NO_PARTITION), so `want` is set here;
            # were it not, the reading is False (rc 1, a STOP), never None (a comparison that compared nothing)
            want = recorded_partition(manifest)
            record["partition_equal"] = want is not None and want == partition["sha256"]
        self._audit(record)
        return {"run_id": self.run_id, **record}

    def _outside(self, started_at: str) -> dict[str, Any]:
        """DRIVER-NOTE r1a N-11 (REVIEW-L9b-code m-7): what the run may have written outside the database, by path, with
        its UTC start and end, so that a census of a copy later discarded can leave those lines out: the gateway ledger
        root of its own model calls (km.common.gateway_ledger.ledger_dir; none written while the ledger is off) and the
        adjudication manifest root ([adjudication].manifest_dir), where a campaign of the run would write its tree."""
        from dataclasses import fields

        from km.claims.adjudication.campaign import CampaignConfig
        from km.common import gateway_ledger

        adj = self.config.toml.get("adjudication") or {}
        manifest_default = next(
            f.default for f in fields(CampaignConfig) if f.name == "manifest_dir"
        )
        return {
            "started_at": started_at,
            "ended_at": _utc_now(),
            "gateway_ledger_dir": str(gateway_ledger.ledger_dir()),
            "gateway_ledger_on": bool(gateway_ledger.enabled()),
            # the campaign's own default when km.toml names none (never a second copy of the literal)
            "adjudication_manifest_dir": str(adj.get("manifest_dir") or manifest_default),
        }

    # ---- the page writer's engines (N-8, PLANE.24)
    def page_engines(self) -> tuple[str, ...]:
        """The stable names page writing calls (the phase-resolved generation endpoint and the text embed of a page)."""
        from km.common.config import embed_text_model, generate_model

        return tuple(dict.fromkeys((generate_model(self.config), embed_text_model(self.config))))

    def _engines(self, when: str) -> dict[str, Mapping[str, Any] | None]:
        """Each page-writing engine's identity as the engine reports it, every field printed (PLANE.24); none with
        --no-pages (no page is written, no engine is needed)."""
        if self.no_pages:
            return {}
        read = self.engine_identity or self._serve_identity
        got = {a: read(a) for a in self.page_engines()}
        for alias, r in got.items():
            body = "unread" if r is None else json.dumps(dict(r), sort_keys=True, default=str)
            self.log(f"ENGINE-IDENTITY {when} alias={alias} {body}")
        return got

    def _serve_identity(self, alias: str) -> Mapping[str, Any] | None:
        """OI-1320 (owner R-147-263 / R-147-264; R-147-285 Q3 — PLANE.24's guard on a new basis): the page writer's
        reading is the OWNER'S STATEMENT plus the GATEWAY's own route record (``km.common.serve_guard``: api_base and
        served name from ``/model/info``; never the engine host). None when nothing is stated (the run refuses); a
        restatement or a route move between the run's two readings is a change (``engines_equal`` false)."""
        from km.common import serve_guard

        return serve_guard.read_reading(alias, config=self.config)

    # ---- pieces
    def _audit(self, ref: Mapping[str, Any]) -> int:
        with self.engine.begin() as conn:
            return int(
                conn.execute(
                    text(
                        "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :x, CAST(:r AS jsonb)) RETURNING id"
                    ),
                    {
                        "a": self.actor,
                        "x": AUDIT_ACTION,
                        "r": json.dumps({"run_id": self.run_id, **ref}, default=str),
                    },
                ).scalar_one()
            )

    def _fresh(self) -> None:
        from km.graph.link.run import start_fresh
        from km.graph.properties.fill import forget

        with self.engine.begin() as conn:
            got = start_fresh(conn, actor=self.actor, reason=f"rebuild {self.run_id} asked afresh")
        self._bump("fresh.link_decisions", got["link_decisions"])
        self._bump("fresh.entity_distinct", got["entity_distinct"])
        out = forget(self.engine, self.config, actor=self.actor, apply=True)
        self._bump("fresh.property_map", int(out.get("rows", 0)))

    def _phase_i(self, pre: Preflight) -> None:
        """(i) STORE-WIDE FIRST: teardown, retirement, withdrawal, the items closed, the jobs they queued superseded."""
        teardown = _callee("km.claims.reextract", "teardown_claim_layer", "DEL-4")
        sweep = _callee("km.graph.subjects.retire", "sweep_unevidenced", "L2")
        withdraw = _callee("km.synth.removal", "withdraw_pages", "L6")
        for doc in pre.documents:
            with self.engine.begin() as conn:
                got = teardown(conn, doc, actor=self.actor)
            for k, v in got.items():
                self._bump(f"teardown.{k}", int(v))
        # Lane L2's sweep retires at most ONE BATCH a call (its default limit when none is given: the lock table), each
        # call in its own transaction: it is called until a call retires nothing, then asked once more with apply=False
        # (the callee's own count of what is left). A row of today's code left live would be a candidate for a rebuilt
        # document (order rule (i)): the run STOPS before (ii).
        own = caller_toml(sweep, self.config.toml)
        for _ in range(_SWEEP_MAX_CALLS):
            with self.engine.begin() as conn:
                retired = sweep(conn, actor=self.actor, apply=True, **own)
            self._bump("retire.calls")
            for k, v in retired.counts.items():
                self._bump(f"retire.{k}", int(v))
            if not retired.ids.get(RETIRE_SET_LABEL):
                break
        with self.engine.connect() as conn:
            left = int(
                sweep(conn, actor=self.actor, apply=False, **own).counts.get(_UNEVIDENCED, 0)
            )
        if left:
            raise ContractViolation(
                f"rebuild stopped: {left} subject rows are still unevidenced and live after the sweep"
            )
        with self.engine.begin() as conn:
            pages = list(
                conn.execute(
                    text("SELECT page_id FROM km.pages WHERE current_rev > 0 ORDER BY page_id")
                ).scalars()
            )
            if pages:
                got = withdraw(conn, pages, actor=self.actor, reason="pages.rebuild")
                for k, v in got.counts.items():
                    self._bump(f"withdraw.{k}", int(v))
        with self.engine.begin() as conn:
            self._bump("items.held_by_a_person", held_items(conn))
            closed = close_items(
                conn, actor=self.actor, run_id=self.run_id, closer=self._closer or None
            )
            self._bump("items.closed", len(closed))
            queued = [j for j, _s, _d in queued_jobs(conn, _all_stages(conn), {})]
            self._bump(
                "jobs.superseded.teardown",
                len(
                    close_superseded(
                        conn, queued, actor=self.actor, run_id=self.run_id, why="teardown"
                    )
                ),
            )
        self.log(f"rebuild {self.run_id}: (i) done")

    def _run_job(
        self, job_id: int, seam: ClientSeam, recorder: Recorder | None, source: LogSource | None
    ) -> Any:
        from km.orchestrator.core import StageContext, run_job

        job = claim_job(self.engine, job_id, self.worker)
        if job is None:
            raise ContractViolation(f"rebuild stopped: job {job_id} was not queued when claimed")
        seam.stage, seam.doc_id = job.stage, job.doc_id
        if source is not None:
            source.focus(job.doc_id)
        ctx = StageContext(
            config=self.config,
            llm=_no_client(),
            derived_dir=Path(self.config.paths["derived"]),
            raw_dir=Path(self.config.paths.get("raw", ".")),
            heartbeat=lambda: None,
        )
        run_job(self.engine, job, ctx, worker_id=self.worker)
        with self.engine.begin() as conn:
            status = conn.execute(
                text("SELECT status FROM km.jobs WHERE job_id = :j"), {"j": job_id}
            ).scalar_one()
            if recorder is not None:
                recorder.vectors(conn, seam.take_vectors())
        if source is not None and source.misses:
            raise source.misses[0]
        if status != "done":
            raise ContractViolation(f"rebuild stopped: job {job_id} ({job.stage}) ended {status}")
        self._bump(f"jobs.{job.stage}")
        return job

    def _phase_ii(
        self,
        pre: Preflight,
        start: int,
        seam: ClientSeam,
        recorder: Recorder | None,
        mints: MintMap,
        source: LogSource | None,
    ) -> None:
        """(ii) resolve -> relate -> admit, ALL documents, one at a time, in the fixed order."""
        from km.orchestrator.core import enqueue

        order = {d: i for i, d in enumerate(pre.documents)}
        for doc in pre.documents:
            with self.engine.begin() as conn:
                t0 = conn.execute(text("SELECT clock_timestamp()")).scalar_one()
                rid = pre.run_ids[doc]
                payload: dict[str, Any] = {"run_id": rid["run_id"], "rerun": start}
                if rid.get("n_passes"):
                    payload["n_passes"] = int(rid["n_passes"])
                if not enqueue(conn, "resolve", doc_id=doc, payload=payload):
                    raise ContractViolation(
                        f"rebuild stopped: the resolve job of document {doc} was not queued"
                    )
            while True:
                with self.engine.connect() as conn:
                    mine = [j for j, _s, d in queued_jobs(conn, DOC_STAGES, order) if d == doc]
                if not mine:
                    break
                self._run_job(mine[0], seam, recorder, source)
            self._record_mints(doc, t0, recorder, mints)
        self.log(f"rebuild {self.run_id}: (ii) {len(pre.documents)} documents")

    def _record_mints(
        self, doc: uuid.UUID, t0: Any, recorder: Recorder | None, mints: MintMap
    ) -> None:
        """The rows this document's chain minted, under their founding mention (lane L3b's one reading of it)."""
        from km.graph.link.generators.vectors import founding_address

        writer = recorder or Recorder(self.run_id)
        with self.engine.begin() as conn:
            rows = list(
                conn.execute(
                    text(
                        "SELECT entity_id FROM km.entities WHERE created_at >= :t ORDER BY entity_id"
                    ),
                    {"t": t0},
                ).scalars()
            )
            for e in rows:
                if e in mints.by_id:
                    continue
                address = founding_address(conn, e)
                if address is None:
                    self._bump("mint.unaddressed")
                    continue
                writer.mint(conn, address, e, doc)
                mints.add(address, [e])
                self._bump("mint")

    def _phase_iii(
        self,
        pre: Preflight,
        start: int,
        seam: ClientSeam,
        recorder: Recorder | None,
        mints: MintMap,
        source: LogSource | None,
    ) -> None:
        """(iii) link once over the whole store (lane L3a), then each document handed on as the stage would."""
        from km.graph.link.run import Replaying, link_store
        from km.orchestrator.core import enqueue

        seam.stage, seam.doc_id = STAGE_LINK, None
        llm = None
        gvec_rows: list[Any] = []
        if self.mode == MODE_RECORD:
            from km.orchestrator import core

            llm = core.make_llm_client(self.config)

        def record(calls: tuple[Any, ...]) -> None:
            gvec_rows.extend(calls)

        try:
            got = link_store(
                self.engine,
                toml=self.config.toml,
                llm=llm,
                replaying=None if source is None else Replaying(source),
                record=record if recorder is not None else None,
                log=self.log,
            )
        finally:
            if (
                llm is not None
            ):  # REVIEW-L9b-code m-15: the link client is the driver's own, closed on every exit
                llm.close()
        for k, v in (got.get("committed") or {}).items():
            self._bump(f"link.{k}", int(v))
        # D-IMPL-442: link.unheard is the commit's (the marked rows written, above); of the plan's counts only the
        # retries, the pairs heard on one, a moved serve and the pairs left after the last round are recorded here.
        planned = got.get("planned") or {}
        for key in ("asked_again", "heard_at_last", "serve_moved", "rounds_over"):
            if planned.get(key):
                self._bump(f"link.{key}", int(planned[key]))
        self._link_calls = dict(got.get("calls") or {})
        # REVIEW-L9b-code m-10: a record that says nothing is no evidence the cache was bypassed
        self.counts["link.cache_bypassed"] = int(
            bool(self._link_calls.get("cache_bypassed", False))
        )
        if recorder is not None:
            self._record_gvec(recorder, mints, gvec_rows)
        order = {d: i for i, d in enumerate(pre.documents)}
        with self.engine.begin() as conn:
            jobs = queued_jobs(conn, (STAGE_LINK,), order)
            payloads = {
                r.job_id: (r.doc_id, r.payload)
                for r in conn.execute(
                    text(
                        "SELECT job_id, doc_id, payload FROM km.jobs WHERE job_id = ANY(CAST(:ids AS bigint[]))"
                    ),
                    {"ids": [j for j, _s, _d in jobs]},
                )
            }
            closed = close_superseded(
                conn,
                [j for j, _s, _d in jobs],
                actor=self.actor,
                run_id=self.run_id,
                why="link_store",
            )
            self._bump("jobs.superseded.link", len(closed))
            from km.synth.regen_pages import enqueue_regen_pages_when_producer_off

            for job_id, _s, _d in jobs:
                doc, payload = payloads[job_id]
                ids = _survivors(conn, chain_entity_ids(payload))
                hand_on = chain_payload(ids)
                if hand_on is None:
                    continue
                enqueue_regen_pages_when_producer_off(conn, hand_on["entity_ids"])
                enqueue(
                    conn,
                    next_stage(STAGE_LINK, graph_enabled=True),
                    doc_id=doc,
                    payload={**hand_on, "rerun": start},
                )
                self._bump("link.handed_on")
        self.log(f"rebuild {self.run_id}: (iii) link done")

    def _record_gvec(self, recorder: Recorder, mints: MintMap, calls: Sequence[Any]) -> None:
        from km.graph.link.generators.vectors import founding_address

        with self.engine.begin() as conn:

            def address(e: uuid.UUID) -> str | None:
                return mints.by_id.get(e) or founding_address(conn, e)

            for c in calls:
                q = address(c.query)
                ns = [address(n) for n in c.neighbours]
                if q is None or any(n is None for n in ns):
                    self._bump("gvec.unaddressed")
                    continue
                recorder.gvec(
                    conn, doc_id=None, query=q, ordinal=c.ordinal, neighbours=[n for n in ns if n]
                )

    def _drain(
        self,
        stages: Sequence[str],
        pre: Preflight,
        seam: ClientSeam,
        recorder: Recorder | None,
        source: LogSource | None,
    ) -> None:
        """Run every queued job of ``stages`` in the fixed order until none is left (a job may queue another)."""
        order = {d: i for i, d in enumerate(pre.documents)}
        while True:
            with self.engine.connect() as conn:
                todo = queued_jobs(conn, stages, order)
            if not todo:
                return
            self._run_job(todo[0][0], seam, recorder, source)

    def _drain_pages(
        self, pre: Preflight, seam: ClientSeam, recorder: Recorder | None, source: LogSource | None
    ) -> None:
        """(v): every queued page job, ``page_workers`` at a time (a page job names no document, so the seam's per-job
        stage and document are the same for all of them); until none is left."""
        if self.no_pages:
            with self.engine.begin() as conn:
                todo = [j for j, _s, _d in queued_jobs(conn, (PAGE_STAGE,), {})]
                closed = close_superseded(
                    conn,
                    todo,
                    actor=self.actor,
                    run_id=self.run_id,
                    why="no_pages",
                    reason=NO_PAGES,
                )
            self._bump("jobs.no_pages", len(closed))
            return
        if self.page_workers == 1:
            self._drain((PAGE_STAGE,), pre, seam, recorder, source)
            return
        order = {d: i for i, d in enumerate(pre.documents)}
        while True:
            with self.engine.connect() as conn:
                todo = queued_jobs(conn, (PAGE_STAGE,), order)
            if not todo:
                return
            if any(d is not None for _j, _s, d in todo):
                raise ContractViolation("rebuild stopped: a page job names a document")
            fan_out(
                [j for j, _s, _d in todo],
                lambda j: self._run_job(j, seam, recorder, source),
                self.page_workers,
            )


#: The decision planes' own audit rows that carry their model calls record ('model_calls'), and its two count keys.
_CACHE_PLANES: Final = (
    ("property_map", "property.map", "generation", "generation_uncached"),
    ("contradict", "contradict.run", "made", "uncached"),
)
_CACHE_SQL = text(
    "SELECT action, ref -> 'model_calls' AS calls FROM km.audit_log WHERE id > :since"
    " AND action = ANY(CAST(:actions AS text[])) AND ref ? 'model_calls' ORDER BY id"
)


def cache_records(
    conn: Connection, *, since_audit_id: int, link: Mapping[str, Any]
) -> dict[str, dict[str, Any]]:
    """THE CACHE LINE, READ (controller D-2235, D-2246; REVIEW-L9b-code m-10): for each decision plane of the run, the
    model calls it made and how many bypassed the gateway's response cache, and whether all did. Link: its own calls
    record of phase (iii) (``reported`` false and ``bypassed`` false when it reported nothing); the property mapper
    and contradict: the 'model_calls' of their audit rows written since the run's start row. Counts only."""
    out: dict[str, dict[str, Any]] = {
        "link": {
            "reported": bool(link),
            "made": int(link.get("made", 0) or 0),
            "uncached": int(link.get("uncached", 0) or 0),
            "bypassed": bool(link.get("cache_bypassed", False)),
        }
    }
    sums = {name: [0, 0, 0] for name, *_ in _CACHE_PLANES}
    by_action = {action: (name, made, uncached) for name, action, made, uncached in _CACHE_PLANES}
    for row in conn.execute(
        _CACHE_SQL, {"since": since_audit_id, "actions": list(by_action)}
    ).all():
        name, made, uncached = by_action[row.action]
        calls = row.calls if isinstance(row.calls, Mapping) else {}
        sums[name][0] += 1
        sums[name][1] += int(calls.get(made, 0) or 0)
        sums[name][2] += int(calls.get(uncached, 0) or 0)
    for name, (rows, made, uncached) in sums.items():
        out[name] = {"rows": rows, "made": made, "uncached": uncached, "bypassed": made == uncached}
    return out


def _utc_now() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _answered(r: Mapping[str, Any] | None) -> bool:
    """The engine answered: its model row was read (the root of what it serves)."""
    return r is not None and r.get("root") is not None


def _route_guard_refusals(readings: Mapping[str, Mapping[str, Any] | None]) -> list[str]:
    """OI-1320 / R-147-285 Q3: for the statement + gateway-route readings, what stops the run, said plainly: a gateway
    route that could not be read, or a statement the gateway route disagrees with. Other reading shapes: none."""
    from km.common import serve_guard

    out: list[str] = []
    for alias, r in sorted(readings.items()):
        if not isinstance(r, Mapping) or r.get("read_source") != serve_guard.READ_SOURCE:
            continue
        if serve_guard.unread(r):
            out.append(f"route.unread={alias} (the gateway's route record could not be read)")
        out.extend(f"route.mismatch: {m}" for m in serve_guard.mismatches(r))
    return out


def _engine_reading(
    start: Mapping[str, Mapping[str, Any] | None], end: Mapping[str, Mapping[str, Any] | None]
) -> dict[str, Any]:
    """PLANE.24's two readings side by side: the compared fields that changed between them, and the engines that no
    longer answer at the end; engines_equal is false on either (none read: --no-pages, equal by construction)."""
    from km.common import serve_guard
    from km.common.serving import compare_serve_identity

    changed: dict[str, Any] = {}
    for alias in start:
        a = None if start[alias] is None else dict(start[alias] or {})
        b = None if end.get(alias) is None else dict(end[alias] or {})
        if (a or {}).get("read_source") == serve_guard.READ_SOURCE:
            # OI-1320 / R-147-285 Q3: the statement + gateway-route reading; a restatement or a route move is a change
            moved = serve_guard.changes(a, b)
        else:
            moved, _unread = compare_serve_identity(a, b)
        if moved:
            changed[alias] = moved
    end_unread = sorted(
        a for a in start if not _answered(end.get(a)) or _route_guard_refusals({a: end.get(a)})
    )
    return {
        "engines": {
            "start": dict(start),
            "end": dict(end),
            "changed": changed,
            "end_unread": end_unread,
        },
        "engines_equal": not changed and not end_unread,
    }


def fan_out(items: Sequence[Any], run_one: Callable[[Any], Any], workers: int) -> None:
    """Run ``run_one`` on every item, at most ``workers`` at a time; every item is run, then the first error (in item
    order) is raised."""
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(run_one, i) for i in items]
    for f in futures:
        f.result()


def _all_stages(conn: Connection) -> list[str]:
    return list(
        conn.execute(
            text("SELECT DISTINCT stage FROM km.jobs WHERE status = 'queued' ORDER BY stage")
        ).scalars()
    )


_SURVIVOR_SQL = text(
    "WITH RECURSIVE up AS (SELECT u.id AS start, u.id AS entity_id, 0 AS depth FROM unnest(CAST(:ids AS uuid[])) AS u(id)"
    " UNION ALL SELECT up.start, e.merged_into, up.depth + 1 FROM up JOIN km.entities e ON e.entity_id = up.entity_id"
    " WHERE e.merged_into IS NOT NULL AND up.depth < 64)"
    " SELECT DISTINCT ON (start) start, entity_id FROM up ORDER BY start, depth DESC"
)


def _survivors(conn: Connection, ids: Iterable[uuid.UUID]) -> list[uuid.UUID]:
    """Each row replaced by the row that stands for it (followed through merged_into), duplicates dropped (the chain
    contract's hand-on of `link`)."""
    got = {r.entity_id for r in conn.execute(_SURVIVOR_SQL, {"ids": [str(i) for i in ids]})}
    return sorted(got, key=str)


def _no_client() -> Any:
    from km.orchestrator.core import NO_CLIENT

    return NO_CLIENT


# ----------------------------------------------------------------------------------- the items and their undoing


#: An item a PERSON touched while it stayed open (REVIEW M1, D-3282): the API's 'defer' keeps it 'open' with the person's
#: decision (a note); any decision, any decided_at, or a decided_by that is not a machine's marks it. The rebuild never
#: closes such an item (INV.03).
_TOUCHED = (
    "(ri.decision IS NOT NULL OR ri.decided_at IS NOT NULL"
    " OR (ri.decided_by IS NOT NULL AND ri.decided_by NOT LIKE 'system:%'))"
)
_OPEN_ENTITY = "ri.status = 'open' AND ri.kind = ANY(CAST(:k AS km.review_kind[]))"


def held_items(conn: Connection) -> int:
    """How many open review items of the entity kinds a person touched (:data:`_TOUCHED`): :func:`close_items` leaves them
    open as they are. Reads only."""
    return int(
        conn.execute(
            text(f"SELECT count(*) FROM km.review_items ri WHERE {_OPEN_ENTITY} AND {_TOUCHED}"),
            {"k": list(ITEM_KINDS)},
        ).scalar_one()
    )


def close_items(
    conn: Connection, *, actor: str, run_id: str, closer: str | None = None
) -> list[str]:
    """MACHINE-CLOSE today's open review items of the entity kinds (1.11 (i)): 'auto_resolved', ``decided_by`` the
    machine ``closer`` (OI-1312, INV.03: a ``system:`` name outside the reserved namespaces, never the initiator; None:
    :func:`dlog.items_closer` of ``actor``, i.e. a machine actor itself, else :data:`ITEMS_CLOSER_DEFAULT`), with the
    reason 'graph.rebuild'; ONE audit row, by ``actor`` (the initiator), holds their ids, the stamp (``decided_by``),
    their before-state ('open', and ``before_decided_by``: the machine name an item carried, by id) and the count of items
    held for a person, so that :func:`reopen_items` undoes the act exactly by one command (INV.03). An item a person
    decided, or touched while it stayed open (:data:`_TOUCHED`: a deferral's note), is never touched: it is skipped and
    counted (``held_by_a_person``). A closer that is not a rebuild's machine stamp refuses before any write."""
    stamp = dlog.items_closer(actor) if closer is None else closer
    if not dlog.is_machine_stamp(stamp):
        raise ContractViolation(
            "items.closed: a machine close is stamped with a rebuild machine's 'system:' name (INV.03), never a"
            " person's nor another plane's"
        )
    held = held_items(conn)
    rows = conn.execute(
        text(
            "UPDATE km.review_items ri SET status = 'auto_resolved', decided_by = :a, decided_at = now(),"
            " decision = jsonb_build_object('action', 'auto_resolved', 'reason', 'graph.rebuild', 'run_id', CAST(:r AS text))"
            " FROM (SELECT ri.item_id, ri.decided_by AS prior FROM km.review_items ri"
            f"       WHERE {_OPEN_ENTITY} AND NOT {_TOUCHED}) p"
            f" WHERE ri.item_id = p.item_id AND {_OPEN_ENTITY} AND NOT {_TOUCHED}"
            " RETURNING ri.item_id, p.prior"
        ),
        {"a": stamp, "r": run_id, "k": list(ITEM_KINDS)},
    ).all()
    closed = sorted(str(r.item_id) for r in rows)
    prior = {str(r.item_id): r.prior for r in rows if r.prior is not None}
    if closed or held:
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :x, CAST(:r AS jsonb))"
            ),
            {
                "a": actor,
                "x": AUDIT_ACTION,
                "r": json.dumps(
                    {
                        "act": "items.closed",
                        "run_id": run_id,
                        "count": len(closed),
                        "item_ids": closed,
                        "decided_by": stamp,
                        "before": "open",
                        "before_decided_by": dict(sorted(prior.items())),
                        "held_by_a_person": held,
                    }
                ),
            },
        )
    return closed


def reopen_items(conn: Connection, audit_id: int, *, actor: str, replay_only: bool = False) -> int:
    """UNDO :func:`close_items` by its audit row (INV.03, one command): every item it closed that is still as it left it
    ('auto_resolved', decided by the row's machine stamp ``decided_by``, or by the row's actor on a row written before
    OI-1312 (a present stamp that is not a rebuild's refuses), its decision the rebuild's naming that run) opens again with
    its before-image (the machine ``decided_by`` it carried, else NULL); an item a person decided since is never touched,
    and close_items never closed one a person touched, so no person's field is cleared. The ids come
    from the audit row only, never from a list the caller gives. One audit row, by ``actor`` (who undoes it), records the
    act with the ids reopened, the stamp matched and the close's initiator. Returns the count.

    ``replay_only`` (the ONE act on km, behind --allow-production: REVIEW-L9b-FOLD-SCOPED n-10, controller D-2395): after
    the swap, the items the switch REPLAY closed on the copy are undone on the live store; the row must be a replay's
    (its run's start row reads mode 'replay'), never a record run's."""
    row = conn.execute(
        text("SELECT actor, ref FROM km.audit_log WHERE id = :i AND action = :x"),
        {"i": audit_id, "x": AUDIT_ACTION},
    ).first()
    if row is None or (row.ref or {}).get("act") != "items.closed":
        raise ContractViolation("not an items.closed row of a rebuild")
    run_id = row.ref.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise ContractViolation("an items.closed row without its run")
    if replay_only:
        modes = list(
            conn.execute(
                text(
                    "SELECT ref ->> 'mode' FROM km.audit_log WHERE action = :x AND ref ->> 'act' = 'start'"
                    " AND ref ->> 'run_id' = :r"
                ),
                {"x": AUDIT_ACTION, "r": run_id},
            ).scalars()
        )
        if modes != [MODE_REPLAY]:
            raise ContractViolation("reopen on km: not the items a replay closed (its start row)")
    ids = list(row.ref.get("item_ids") or [])
    # the row's own stamp; a row written before OI-1312 has none (its stamp was the row's actor). A stamp that is present
    # but not a rebuild's machine stamp refuses: the fallback is for a MISSING one only (REVIEW, D-3282)
    if "decided_by" in row.ref:
        by = row.ref["decided_by"]
        if not dlog.is_machine_stamp(by):
            raise ContractViolation(
                "an items.closed row whose recorded stamp is not a rebuild's machine stamp: nothing reopened"
            )
    else:
        by = row.actor
    before = row.ref.get("before_decided_by") or {}
    reopened = sorted(
        str(i)
        for i in conn.execute(
            text(
                "UPDATE km.review_items SET status = 'open',"
                " decided_by = CAST(:before AS jsonb) ->> CAST(item_id AS text), decided_at = NULL, decision = NULL"
                " WHERE item_id = ANY(CAST(:ids AS uuid[])) AND status = 'auto_resolved' AND decided_by = :by"
                " AND decision ->> 'reason' = 'graph.rebuild' AND decision ->> 'run_id' = :run RETURNING item_id"
            ),
            {"ids": ids, "by": by, "run": run_id, "before": json.dumps(before)},
        ).scalars()
    )
    conn.execute(
        text("INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :x, CAST(:r AS jsonb))"),
        {
            "a": actor,
            "x": AUDIT_ACTION,
            "r": json.dumps(
                {
                    "act": "items.reopened",
                    "of": audit_id,
                    "run_id": run_id,
                    "count": len(reopened),
                    "item_ids": reopened,
                    "before": "auto_resolved",
                    "decided_by": by,
                    "closed_initiator": row.actor,
                    "production": replay_only,
                }
            ),
        },
    )
    return len(reopened)


def with_toml(config: Any, toml: Mapping[str, Any]) -> Any:
    """``config`` with another toml (a test's levers; the CLI's copied km.toml goes through KM_TOML instead)."""
    return replace(config, toml=dict(toml))
