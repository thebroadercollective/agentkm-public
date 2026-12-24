"""PUS-T6.1b (docs/plans/session-142/pus/IMPLEMENTATION-PLAN.md section 11; CONTRACTS.md 4.2; DESIGN.md 6.3): the
``km_personal`` purge-leftover check.

A store whose registry row in km has ``purged_at`` set must hold NOTHING in km_personal any more: no row in any
store-scoped table (km.pus.classification), no per-store index, no job of a kind other than ``store_purge`` and
``store_ddl`` (the purge's own rows, CONTRACTS 4.2), no mirror row and, when the file root is given, no directory.
Anything left is a FAIL, named by store id and table with a count. A purge requested and not yet finished is
counted (``pending``), not failed: the store is frozen and its job is queued or running.

The ORPHAN arm (fold r1, F7): the second user-delete call removes the registry row (CONTRACTS 3.5), after which a
purged store is no longer listed in km. So the check also reads, without a table scan, the store ids that km_personal
still names in its two pre-scope tables (every ``stores_mirror`` row; the distinct store ids of ``jobs`` other than the
purge's own ``store_purge`` / ``store_ddl`` rows, by an index skip-scan of ``jobs_store_status_idx``) and the per-store
index names in the catalog; a store id with no registry row, or a per-store index of no registered store, is a FAIL.
Rows of such a store in the content tables alone are not seen (that would need a scan of every table): the purge
deletes the mirror row last and the jobs first, so a store with rows left normally keeps one of the two.

Departures from the contract's wording, each for a stated reason:

* the contract has the check read the admin-numbers definer of overlay 0003 (section 6) for zero documents and
  chunks. The functions that take a store argument are caller-pinned to the admin store routes' module (CONTRACTS
  1.3; the caller lint of tests/unit/pus/test_store_id.py), so this check counts the rows itself, with the explicit
  store filter, over EVERY store-scoped table (a superset of the two numbers the definer would give);
* the store ids are in ``measured`` only: the human detail names a store by its position in
  ``measured["leftover_stores"]`` (#1, #2 …), because no module but km.pus.store_id builds text from a store id
  (CONTRACTS 1.3; the text lint of the same test file);
* a per-store index whose drop job is still queued is a leftover too (the contract's "the catalog for no per-store
  index"): between the purge's mark and the DDL worker's run the check reads FAIL. The detail says how many indexes
  are left, so a stopped DDL worker is visible rather than hidden.

The verdict (:func:`evaluate`) is a pure function over ids and counts. :func:`read_facts` reads them: the registry
through a km connection, the rest through a km_personal connection of either role. Each store is read inside its
own scope (``set_config('km.store', …, true)``), so row-level security cannot hide a leftover from the app role;
the connection's previous scope is put back afterwards. Every count is capped (a ``LIMIT`` inside the count), the
registry read is capped at :data:`MAX_STORES` stores (a capped read is a WARN, never a silent OK).

Registered in :mod:`km.health.registry` directly after lane pus-ops's personal lockstep producer, by the pus-2 branch
owner from this lane's handoff (wave-2 brief 4.5): :func:`check_registered` is the producer.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from sqlalchemy import text

from km.health.types import FAIL, OK, WARN, CheckResult, Status
from km.pus import classification as cls
from km.pus import store_id as sid

CHECK_ID: Final = "pus.personal_purge"
PLANE: Final = "pus"
CHECK_IDS: Final[tuple[str, ...]] = (CHECK_ID,)

#: At most this many purged stores are examined per run (newest purge first).
MAX_STORES: Final = 500
#: The orphan arm reads at most this many registry rows and this many store ids / index names per source; a read
#: that reaches the cap is a WARN (never a silent OK) and the arm reports nothing it cannot be sure of.
ORPHAN_CAP: Final = 10000
#: Each table count stops at this many rows (a leftover is a leftover; its exact size is not the check's job).
COUNT_CAP: Final = 1000
#: The job kinds a purged store may keep (the purge's own rows).
KEPT_JOB_KINDS: Final[tuple[str, ...]] = ("store_purge", "store_ddl")

#: The tables counted row by row: every store-scoped table except ``jobs`` (read by kind) and ``stores_mirror``
#: (read as a flag).
ROW_TABLES: Final[tuple[str, ...]] = tuple(
    sorted((cls.RLS_TABLES | cls.NO_RLS_TABLES) - {"jobs", "stores_mirror"})
)


@dataclass(frozen=True)
class StoreLeftovers:
    store_id: str
    #: table -> rows of the store (capped at COUNT_CAP); zero counts may be present
    rows: Mapping[str, int]
    #: the per-store index names still in the catalog
    indexes: tuple[str, ...]
    #: jobs of the store whose kind is not store_purge / store_ddl
    other_jobs: int
    mirror_row: bool
    #: the store's directory under the file root exists; None when no root was given
    dir_exists: bool | None


@dataclass(frozen=True)
class PurgeFacts:
    stores: tuple[StoreLeftovers, ...]
    #: registry rows with a purge request and no mark
    pending: int
    #: more purged stores than MAX_STORES (or a capped orphan read): not everything was read
    truncated: bool
    #: store ids km_personal names (mirror row, a pipeline job) that have no registry row in km
    orphan_stores: tuple[str, ...] = ()
    #: per-store indexes in the catalog that belong to no registered store
    orphan_indexes: int = 0


def _leftover(s: StoreLeftovers) -> dict[str, Any] | None:
    rows = {t: n for t, n in sorted(s.rows.items()) if n > 0}
    if not (rows or s.indexes or s.other_jobs > 0 or s.mirror_row or s.dir_exists):
        return None
    return {
        "rows": rows,
        "indexes": len(s.indexes),
        "other_jobs": s.other_jobs,
        "mirror_row": s.mirror_row,
        "dir": bool(s.dir_exists),
    }


def _describe(n: int, e: Mapping[str, Any]) -> str:
    parts = []
    if e["rows"]:
        parts.append("rows in " + ", ".join(f"{t} ({n})" for t, n in e["rows"].items()))
    if e["indexes"]:
        parts.append(f"{e['indexes']} per-store index(es)")
    if e["other_jobs"]:
        parts.append(f"{e['other_jobs']} job(s) of another kind")
    if e["mirror_row"]:
        parts.append("its mirror row")
    if e["dir"]:
        parts.append("its directory")
    return f"#{n}: " + "; ".join(parts)


def evaluate(facts: PurgeFacts) -> CheckResult:
    """FAIL when a purged store has anything left or km_personal holds rows or indexes of an unregistered store;
    WARN when a read was capped; OK otherwise."""
    leftovers = {s.store_id: e for s in facts.stores if (e := _leftover(s)) is not None}
    bad = sorted(leftovers)
    orphans = sorted(set(facts.orphan_stores))
    if bad or orphans or facts.orphan_indexes:
        status = FAIL
        parts = []
        if bad:
            parts.append(
                f"{len(bad)} purged store(s) with leftovers in km_personal (ids: measured.leftover_stores) — "
                + " | ".join(_describe(i, leftovers[s]) for i, s in enumerate(bad, start=1))
            )
        if orphans:
            parts.append(
                f"{len(orphans)} store(s) with a mirror row or pipeline jobs in km_personal and no registry row"
                " in km (ids: measured.orphan_stores)"
            )
        if facts.orphan_indexes:
            parts.append(f"{facts.orphan_indexes} per-store index(es) of no registered store")
        detail = "; ".join(parts)
    elif facts.truncated:
        status = WARN
        detail = f"the newest {len(facts.stores)} purged stores are clean; more purged stores exist and were not read"
    else:
        status = OK
        detail = f"{len(facts.stores)} purged store(s) checked, nothing left; {facts.pending} purge(s) pending"
    return CheckResult(
        check_id=CHECK_ID,
        plane=PLANE,
        status=status,
        measured={
            "purged_checked": len(facts.stores),
            "pending": facts.pending,
            "truncated": facts.truncated,
            "leftover_stores": bad,
            "leftovers": {s: leftovers[s] for s in bad},
            "orphan_stores": orphans,
            "orphan_indexes": facts.orphan_indexes,
        },
        evidence=(
            "km.stores (purged_at, purge_requested_at) + per purged store, scoped: a capped count of its rows in "
            "every store-scoped table of km_personal, its jobs by kind, its stores_mirror row, pg_class for its "
            "four per-store index names, and (with the file root) its directory; the orphan arm: km.stores ids against"
            " the stores_mirror ids, the distinct non-purge jobs store ids and the per-store index names of pg_class"
        ),
        detail=detail,
    )


_PURGED_SQL = text(
    "SELECT store_id FROM km.stores WHERE purged_at IS NOT NULL ORDER BY purged_at DESC, store_id LIMIT :n"
)
_PENDING_SQL = text(
    "SELECT count(*) FROM km.stores WHERE purge_requested_at IS NOT NULL AND purged_at IS NULL"
)
_SCOPE_SQL = text("SELECT current_setting('km.store', true)")
_SET_SCOPE_SQL = text("SELECT set_config('km.store', :s, true)")
_OTHER_JOBS_SQL = text(
    "SELECT count(*) FROM (SELECT 1 FROM km.jobs WHERE store_id = :s"
    " AND stage <> ALL(CAST(:kept AS text[])) LIMIT :cap) x"
)
_MIRROR_SQL = text("SELECT EXISTS (SELECT 1 FROM km.stores_mirror WHERE store_id = :s)")
_INDEXES_SQL = text(
    "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
    " WHERE n.nspname = 'km' AND c.relname = ANY(:names) ORDER BY 1"
)
_REGISTRY_IDS_SQL = text("SELECT store_id FROM km.stores ORDER BY store_id LIMIT :n")
_MIRROR_IDS_SQL = text("SELECT store_id FROM km.stores_mirror ORDER BY store_id LIMIT :n")
#: The distinct store ids of the jobs table other than the purge's own kinds, by a skip-scan of the
#: (store_id, status) index: one index probe per distinct store, never a scan of the table.
_JOB_STORE_IDS_SQL = text(
    "WITH RECURSIVE s(store_id) AS ("
    " (SELECT store_id FROM km.jobs WHERE store_id IS NOT NULL"
    "   AND stage <> ALL(CAST(:kept AS text[])) ORDER BY store_id LIMIT 1)"
    " UNION ALL"
    " SELECT (SELECT j.store_id FROM km.jobs j WHERE j.store_id > s.store_id"
    "   AND j.stage <> ALL(CAST(:kept AS text[])) ORDER BY j.store_id LIMIT 1)"
    " FROM s WHERE s.store_id IS NOT NULL"
    ") SELECT store_id FROM s WHERE store_id IS NOT NULL LIMIT :n"
)
_STORE_INDEX_NAMES_SQL = text(
    "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
    " WHERE n.nspname = 'km' AND c.relname ~ :rx ORDER BY 1 LIMIT :n"
)


def _count_sql(table: str):
    if table not in ROW_TABLES:  # constants only: belt and braces before an identifier splice
        raise ValueError("not a store-scoped table")
    return text(f"SELECT count(*) FROM (SELECT 1 FROM km.{table} WHERE store_id = :s LIMIT :cap) x")


def _orphans(corpus_conn: Any, personal_conn: Any) -> tuple[tuple[str, ...], int, bool]:
    """The orphan arm: (store ids with no registry row, per-store indexes of no registered store, capped)."""
    cap = {"n": ORPHAN_CAP + 1}
    registry = [str(s) for s in corpus_conn.execute(_REGISTRY_IDS_SQL, cap).scalars()]
    mirror = [str(s) for s in personal_conn.execute(_MIRROR_IDS_SQL, cap).scalars()]
    jobs = [
        str(s)
        for s in personal_conn.execute(
            _JOB_STORE_IDS_SQL, {**cap, "kept": list(KEPT_JOB_KINDS)}
        ).scalars()
    ]
    names = list(
        personal_conn.execute(
            _STORE_INDEX_NAMES_SQL, {**cap, "rx": sid.PER_STORE_INDEX_NAME_SQL_REGEX}
        ).scalars()
    )
    if any(len(x) > ORPHAN_CAP for x in (registry, mirror, jobs, names)):
        return (), 0, True
    known = set(registry)
    expected = {n for s in known if sid.is_store_id(s) for n in sid.store_index_names(s)}
    stores = tuple(sorted({s for s in mirror + jobs if s not in known}))
    return stores, len(set(names) - expected), False


def read_facts(corpus_conn: Any, personal_conn: Any, *, root: Path | None = None) -> PurgeFacts:
    """Read the facts (see the module docstring for the bounds)."""
    purged = [str(s) for s in corpus_conn.execute(_PURGED_SQL, {"n": MAX_STORES + 1}).scalars()]
    truncated = len(purged) > MAX_STORES
    purged = [s for s in purged[:MAX_STORES] if sid.is_store_id(s)]
    pending = int(corpus_conn.execute(_PENDING_SQL).scalar_one())
    orphan_stores, orphan_indexes, capped = _orphans(corpus_conn, personal_conn)
    truncated = truncated or capped
    if not purged:
        return PurgeFacts(
            stores=(),
            pending=pending,
            truncated=truncated,
            orphan_stores=orphan_stores,
            orphan_indexes=orphan_indexes,
        )

    previous = personal_conn.execute(_SCOPE_SQL).scalar()
    stores: list[StoreLeftovers] = []
    try:
        for store in purged:
            personal_conn.execute(_SET_SCOPE_SQL, {"s": store})
            p = {"s": store, "cap": COUNT_CAP}
            rows = {
                t: int(personal_conn.execute(_count_sql(t), p).scalar_one()) for t in ROW_TABLES
            }
            other = int(
                personal_conn.execute(
                    _OTHER_JOBS_SQL, {**p, "kept": list(KEPT_JOB_KINDS)}
                ).scalar_one()
            )
            mirror = bool(personal_conn.execute(_MIRROR_SQL, {"s": store}).scalar_one())
            names = list(sid.store_index_names(store))
            indexes = tuple(personal_conn.execute(_INDEXES_SQL, {"names": names}).scalars())
            dir_exists = None if root is None else (Path(root) / sid.store_dir(store)).exists()
            stores.append(StoreLeftovers(store, rows, indexes, other, mirror, dir_exists))
    finally:
        personal_conn.execute(_SET_SCOPE_SQL, {"s": previous or ""})
    return PurgeFacts(
        stores=tuple(stores),
        pending=pending,
        truncated=truncated,
        orphan_stores=orphan_stores,
        orphan_indexes=orphan_indexes,
    )


def check_personal_purge(
    corpus_conn: Any, personal_conn: Any, *, root: Path | None = None
) -> list[CheckResult]:
    """The check entry point (one result)."""
    return [evaluate(read_facts(corpus_conn, personal_conn, root=root))]


__all__ = [
    "CHECK_ID",
    "CHECK_IDS",
    "PLANE",
    "PurgeFacts",
    "StoreLeftovers",
    "check_personal_purge",
    "evaluate",
    "read_facts",
]


# --- the registered producer (wave-2 brief 4.5; lane pus-del's handoff, applied by the pus-2 owner) ---------------

_DSN_EVIDENCE: Final = (
    "the personal owner-role DSN (KM_PERSONAL_MAINT_DATABASE_URL: the process environment, /etc/km/env, then "
    "/etc/km/personal-maint.env), as the personal lockstep producer reads it"
)


def registered_root(toml: Mapping[str, Any]) -> tuple[Path | None, str | None]:
    """``(root, problem)`` for the registered producer: no ``[personal]`` section = no file root (the directories are
    not read, the database arms still are); a section that ``km.pus.settings`` refuses = a problem, never a guess."""
    if "personal" not in toml:
        return None, None
    from km.pus.settings import PersonalConfigError, personal_settings

    try:
        return personal_settings(dict(toml)).root, None
    except PersonalConfigError as exc:
        return None, f"the [personal] section of km.toml is not usable: {exc}"


def _result(status: Status, detail: str, measured: dict[str, Any]) -> CheckResult:
    return CheckResult(
        check_id=CHECK_ID,
        plane=PLANE,
        status=status,
        measured=measured,
        evidence=_DSN_EVIDENCE,
        detail=detail,
    )


def check_registered(ctx: Any, maint_env_file: Path | None = None) -> list[CheckResult]:
    """The registered producer: the corpus side through the run's own connection (bounded by ``ctx.bound()``), the
    personal side through its own owner-role connection INSIDE a transaction with the run's statement timeout, the
    same connection the personal lockstep producer opens; the file root from ``[personal].root`` when the section
    exists. "Not configured" (OK) without an owner DSN; an unreadable maintenance file or an unusable ``[personal]``
    section is a WARN and opens no connection."""
    from km.health.checks import personal_lockstep as pl

    maint = pl.resolve_personal_maint(pl._env_file_values(), maint_env_file)
    if maint.problem:
        return [_result(WARN, maint.problem, {"configured": None})]
    if not maint.dsn:
        return [
            _result(
                OK,
                "not configured: no personal owner-role DSN (the personal plane is not deployed here)"
                + (f"; {maint.ignored}" if maint.ignored else ""),
                {"configured": False},
            )
        ]
    root, problem = registered_root(getattr(ctx.cfg, "toml", None) or {})
    if problem:
        return [_result(WARN, problem, {"configured": True})]
    ctx.bound()
    eng = pl.personal_maint_engine(maint)
    try:
        with eng.begin() as personal_conn:
            timeout = str(ctx.thresholds.statement_timeout)
            personal_conn.execute(
                text("SELECT set_config('statement_timeout', :t, true)"), {"t": timeout}
            )
            results = check_personal_purge(ctx.conn, personal_conn, root=root)
    finally:
        eng.dispose()
    return [
        r.model_copy(
            update={"measured": {**r.measured, "configured": True, "root_read": root is not None}}
        )
        for r in results
    ]
