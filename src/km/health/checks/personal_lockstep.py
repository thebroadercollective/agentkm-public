"""PUS T1.6 (docs/plans/session-141b/pus/DESIGN.md §7.1): the ``km_personal`` lockstep check.

Every table in ``km_personal``'s ``km`` schema is decided: RLS (the ``store_isolation`` policy over
``km.current_store()``), no-RLS (ids/counters only), global-empty (read from ``km`` through the §1.7
allowlist, so it must stay EMPTY here: a mis-routed read then fails visibly instead of reading
defaults) or maintenance (migration bookkeeping, no ``km_pus`` grant). A future main-chain migration
that adds a table FAILS this check by name until the overlay classifies it; until then ``km_pus``
has no grant on it (DESIGN §7.2), so the posture is fail-closed, never fail-open.

The verdict (:func:`evaluate`) is a pure function over catalog facts and carries NAMES only (tables,
columns, constraints), never row content. :func:`read_facts` reads those facts from a connection to
``km_personal`` (catalog reads plus one bounded ``EXISTS`` per global-empty table).

``missing`` is judged over the classified tables the migration chain that built the database
actually creates (:func:`expected_tables`: ``migrations/*.sql`` plus the ``migrations/personal/``
overlay). The class sets FORWARD-DECLARE tables whose migrations are not yet on every branch (the
conversations pair, 0063/0064; the overlay's personal_* tables; stores / stores_mirror / doc_flags), so
an unscoped read on a database built from an older chain would FAIL on those names (Fable r1). The
forward declarations still count for the unclassified-table rule. :func:`read_facts` ran on the overlay
DB at the session 141b merge gate (tests/integration/test_pus_lockstep_live.py).

Registered in :mod:`km.health.registry` (row PUS-P1-R3) through :func:`check_registered`, which opens its OWN
connection to the personal database with the owner-role DSN (``KM_PERSONAL_MAINT_DATABASE_URL``: the process
environment, then /etc/km/env, then /etc/km/personal-maint.env, the DDL worker's and the backup's file; CONTRACTS
section 4.6). The owner role is needed: the app role has no grant on the global-empty tables this check reads. With
no owner DSN the check reports "not configured" (OK, ``configured`` false: health has no INFO status), never silence.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import text

from km.health.types import FAIL, OK, WARN, CheckResult

CHECK_ID = "pus.personal_lockstep"
PLANE = "pus"

#: DESIGN §7.1 "yes / RLS" rows, plus the peer's 0063 tables (§3.4) and the overlay's new RLS tables.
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
        "personal_folders",
        "personal_folder_files",
        "personal_upload_sessions",
        "personal_upload_session_files",
        # session 147 K3 lane L1a (overlay personal/0005; km.pus.classification): the new graph's store-scoped twins
        "entity_mentions",
        "admission_ledger",
        "property_map",
    }
)

#: DESIGN §7.1 "yes / no RLS" rows: the claim reads them pre-scope (ids, counters, flags only).
NO_RLS_TABLES: frozenset[str] = frozenset(
    {"jobs", "job_llm_usage", "job_holds", "doc_flags", "stores_mirror"}
)

#: The no-RLS tables read PRE-SCOPE whose columns must stay numbers/flags (r4 N2; plan T1.3 (j)).
NO_TEXT_TABLES: frozenset[str] = frozenset({"doc_flags", "stores_mirror"})

#: Columns of a NO_TEXT table that may be text-typed: the store id itself (an identifier).
NO_TEXT_ALLOWED_COLUMNS: frozenset[str] = frozenset({"store_id"})

#: DESIGN §7.1 "global-empty" rows (+ ``stores``: 0067 creates it in both databases through the main
#: chain; it is read from ``km`` per the §1.7 read allowlist).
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
        # migration 0074 (session 143 lane s143-d3rec): the d3 recorders' queue + sink, corpus-plane only
        "decide_records",
        # session 147 K3 lane L1a (migrations 0083 .. 0085, 0088; km.pus.classification): never run on a personal store
        "link_candidates",
        "link_decisions",
        "entity_distinct",
        "property_categories",
        "property_links",
        "conflict_acts",
        "graph_replay_log",
        # session 147 lane s147-contra (migration 0096): the conflict plane's coverage; no checking on a personal store
        "conflict_coverage",
        # session 147 lane s147-p1b (migration 0098): the conflict plane's sweeps; no checking on a personal store
        "conflict_sweeps",
        # session 147 lane s147-oi1323 (migration 0099): the per-job call journal; a personal job never journals
        "llm_call_journal",
        "llm_call_journal_inputs",
    }
)

#: Migration bookkeeping created by deploy/apply-migrations.sh (not by a migration file).
MAINTENANCE_TABLES: frozenset[str] = frozenset({"schema_migrations"})

ALL_CLASSIFIED: frozenset[str] = (
    RLS_TABLES | NO_RLS_TABLES | GLOBAL_EMPTY_TABLES | MAINTENANCE_TABLES
)

#: Main-chain views (0063's conversation list) and the overlay's own document-status view (personal/0003). A view
#: reads as its OWNER (who bypasses RLS) unless ``security_invoker`` is set; overlay personal/0002 sets it on the
#: first and personal/0003 creates the second with it (km.pus.classification.INVOKER_VIEWS). This check
#: reads the classification and the flag only; the SELECT-only grant is asserted by km.pus.lockstep.
INVOKER_VIEWS: frozenset[str] = frozenset({"conversation_list_v", "personal_doc_status_v"})

POLICY_NAME = "store_isolation"

_TEXT_LIKE = re.compile(
    r"^(text|character varying|character|varchar|char|json|jsonb|tsvector|bytea|xml|citext|name)\b"
)
_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


#: An EXCLUSION of the corpus id (``store_id <> 'corpus'``, either operand order): the personal
#: store's own guard (0067 ``stores_id_not_corpus_chk``, overlay ``stores_mirror_id_chk``), never a pin.
_CORPUS_EXCLUSION = re.compile(
    r"<>\s*'corpus'(?:::[a-z ]+)?|'corpus'(?:::[a-z ]+)?\s*<>", re.IGNORECASE
)


def is_corpus_pin_def(definition: str) -> bool:
    """True when a CHECK / DEFAULT definition (``pg_get_constraintdef`` / ``pg_get_expr`` spelling)
    still pins ``'corpus'`` (DESIGN §7.1: no ``CHECK (store_id = 'corpus')``, no ``DEFAULT 'corpus'``).

    Fail-closed: every ``'corpus'`` literal counts unless it is the operand of a ``<>`` exclusion
    (session 141b merge gate: the SQL-only ILIKE flagged the two exclusion guards on the overlay DB)."""
    return "'corpus'" in _CORPUS_EXCLUSION.sub("", definition).lower()


def is_text_like(sql_type: str) -> bool:
    """True for a column type that can carry free text (``format_type`` spelling)."""
    return bool(_TEXT_LIKE.match(sql_type.strip().lower()))


@dataclass(frozen=True)
class TableFacts:
    name: str
    rls: bool
    policies: tuple[str, ...] = ()
    #: (column, format_type) pairs; read for NO_TEXT tables only.
    columns: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class CorpusPin:
    """A surviving ``'corpus'`` CHECK (``kind="check"``, ``name`` = constraint) or DEFAULT
    (``kind="default"``, ``name`` = column)."""

    table: str
    kind: str
    name: str


@dataclass(frozen=True)
class ViewFacts:
    name: str
    #: ``security_invoker`` set in reloptions (a plain view); False for a materialized view
    invoker: bool


@dataclass(frozen=True)
class PersonalCatalogFacts:
    tables: tuple[TableFacts, ...]
    #: global-empty tables that hold at least one row
    nonempty_global: tuple[str, ...] = ()
    corpus_pins: tuple[CorpusPin, ...] = ()
    #: every km view (plain or materialized) with its security_invoker flag
    views: tuple[ViewFacts, ...] = ()


_CREATE_TABLE = re.compile(r"CREATE TABLE (?:IF NOT EXISTS )?km\.([a-z_][a-z0-9_]*)", re.I)

#: The personal overlay's directory under the main migrations directory (DESIGN §7.2).
PERSONAL_OVERLAY_DIRNAME = "personal"


def expected_tables(migrations_dir: Path) -> frozenset[str]:
    """The ``km.<table>`` names a ``CREATE TABLE`` creates in ``migrations_dir/*.sql`` and in the
    ``personal/`` overlay beneath it (comment lines skipped). Missing directories yield nothing."""
    names: set[str] = set()
    for d in (migrations_dir, migrations_dir / PERSONAL_OVERLAY_DIRNAME):
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.sql")):
            for line in f.read_text(encoding="utf-8").splitlines():
                if line.lstrip().startswith("--"):
                    continue
                m = _CREATE_TABLE.search(line)
                if m:
                    names.add(m.group(1).lower())
    return frozenset(names)


def evaluate(facts: PersonalCatalogFacts, expected: Iterable[str] | None = None) -> CheckResult:
    """The lockstep verdict over ``facts``: OK only when every rule holds.

    ``expected`` scopes the missing-table rule to the classified tables the building chain creates
    (:func:`expected_tables`); ``None`` = every classified table (the strict, post-merge reading)."""
    by_name = {t.name: t for t in facts.tables}
    present = set(by_name)
    unclassified = sorted(present - ALL_CLASSIFIED)
    required = ALL_CLASSIFIED if expected is None else ALL_CLASSIFIED & frozenset(expected)
    missing = sorted(required - MAINTENANCE_TABLES - present)
    rls_off = sorted(n for n in RLS_TABLES & present if not by_name[n].rls)
    policy_missing = sorted(
        n for n in RLS_TABLES & present if POLICY_NAME not in by_name[n].policies
    )
    rls_unexpected = sorted(
        n
        for n in (NO_RLS_TABLES | GLOBAL_EMPTY_TABLES | MAINTENANCE_TABLES) & present
        if by_name[n].rls
    )
    text_columns = sorted(
        f"{n}.{col}"
        for n in NO_TEXT_TABLES & present
        for col, typ in by_name[n].columns
        if col not in NO_TEXT_ALLOWED_COLUMNS and is_text_like(typ)
    )
    nonempty_global = sorted(set(facts.nonempty_global))
    corpus_pins = sorted(f"{p.table} {p.kind} {p.name}" for p in facts.corpus_pins)
    unclassified_views = sorted(v.name for v in facts.views if v.name not in INVOKER_VIEWS)
    owner_views = sorted(v.name for v in facts.views if v.name in INVOKER_VIEWS and not v.invoker)

    problems: list[str] = []
    for label, names in (
        ("unclassified table(s) (classify them in the overlay)", unclassified),
        ("classified table(s) missing", missing),
        ("RLS table(s) with row security OFF", rls_off),
        (f"RLS table(s) without the {POLICY_NAME} policy", policy_missing),
        ("no-RLS / global-empty table(s) with row security ON", rls_unexpected),
        ("text-like column(s) on a pre-scope no-RLS table", text_columns),
        ("global-empty table(s) holding rows (read from km, never here)", nonempty_global),
        ("'corpus' CHECK/DEFAULT pin(s) surviving in km_personal", corpus_pins),
        ("unclassified view(s) (classify them in the overlay)", unclassified_views),
        ("view(s) without security_invoker (read as the owner, bypassing RLS)", owner_views),
    ):
        if names:
            problems.append(f"{label}: {', '.join(names)}")

    measured: dict[str, Any] = {
        "tables": len(present),
        "unclassified": unclassified,
        "missing": missing,
        "rls_off": rls_off,
        "policy_missing": policy_missing,
        "rls_unexpected": rls_unexpected,
        "text_columns": text_columns,
        "nonempty_global": nonempty_global,
        "corpus_pins": corpus_pins,
        "unclassified_views": unclassified_views,
        "owner_views": owner_views,
        "problems": problems,
    }
    ok = not problems
    return CheckResult(
        check_id=CHECK_ID,
        plane=PLANE,
        status=OK if ok else FAIL,
        measured=measured,
        evidence=(
            "km_personal pg_class.relrowsecurity + pg_policy + pg_attribute (format_type) + "
            "pg_constraint/pg_attrdef 'corpus' literal (<> exclusions spared) + EXISTS per global-empty table"
            " + pg_class views (security_invoker)"
        ),
        detail=(
            f"km_personal lockstep: {len(present)} km tables, every one classified"
            if ok
            else "km_personal is NOT in lockstep — " + "; ".join(problems)
        ),
    )


_TABLES_SQL = text(
    """
    SELECT c.relname AS name, c.relrowsecurity AS rls,
           COALESCE(ARRAY(SELECT p.polname::text FROM pg_policy p
                          WHERE p.polrelid = c.oid ORDER BY p.polname), '{}') AS policies
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'km' AND c.relkind IN ('r', 'p')
    """
)

_VIEWS_SQL = text(
    """
    SELECT c.relname AS name,
           c.relkind = 'v' AND COALESCE((SELECT o.option_value::boolean
                                           FROM pg_options_to_table(c.reloptions) o
                                          WHERE o.option_name = 'security_invoker'), false) AS invoker
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'km' AND c.relkind IN ('v', 'm')
    """
)

_COLUMNS_SQL = text(
    """
    SELECT c.relname AS tbl, a.attname AS col, format_type(a.atttypid, a.atttypmod) AS typ
    FROM pg_attribute a
    JOIN pg_class c ON c.oid = a.attrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'km' AND a.attnum > 0 AND NOT a.attisdropped
      AND c.relname = ANY(:names)
    """
)

_CORPUS_CHECKS_SQL = text(
    """
    SELECT c.relname AS tbl, k.conname AS name, pg_get_constraintdef(k.oid) AS def
    FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'km' AND k.contype = 'c'
      AND pg_get_constraintdef(k.oid) ILIKE '%''corpus''%'
    """
)

_CORPUS_DEFAULTS_SQL = text(
    """
    SELECT c.relname AS tbl, a.attname AS name, pg_get_expr(d.adbin, d.adrelid) AS def
    FROM pg_attrdef d
    JOIN pg_attribute a ON a.attrelid = d.adrelid AND a.attnum = d.adnum
    JOIN pg_class c ON c.oid = d.adrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'km' AND pg_get_expr(d.adbin, d.adrelid) ILIKE '%''corpus''%'
    """
)


def read_facts(conn: Any) -> PersonalCatalogFacts:
    """Read the lockstep facts from a connection to ``km_personal`` (catalog reads; one bounded
    ``EXISTS`` per present global-empty table)."""
    tables = []
    for row in conn.execute(_TABLES_SQL).mappings():
        tables.append(
            TableFacts(name=row["name"], rls=bool(row["rls"]), policies=tuple(row["policies"]))
        )
    names = {t.name for t in tables}
    cols: dict[str, list[tuple[str, str]]] = {}
    no_text_present = sorted(NO_TEXT_TABLES & names)
    if no_text_present:
        for row in conn.execute(_COLUMNS_SQL, {"names": no_text_present}).mappings():
            cols.setdefault(row["tbl"], []).append((row["col"], row["typ"]))
    tables = [TableFacts(t.name, t.rls, t.policies, tuple(cols.get(t.name, ()))) for t in tables]
    nonempty: list[str] = []
    for name in sorted(GLOBAL_EMPTY_TABLES & names):
        if not _IDENT.match(name):  # constants only; belt and braces before an identifier splice
            raise ValueError(f"refusing a non-identifier table name {name!r}")
        if conn.execute(text(f'SELECT EXISTS (SELECT 1 FROM km."{name}")')).scalar_one():
            nonempty.append(name)
    # The SQL ILIKE is a prefilter; is_corpus_pin_def spares the ``<> 'corpus'`` exclusion guards.
    pins = [
        CorpusPin(r["tbl"], "check", r["name"])
        for r in conn.execute(_CORPUS_CHECKS_SQL).mappings()
        if is_corpus_pin_def(r["def"])
    ] + [
        CorpusPin(r["tbl"], "default", r["name"])
        for r in conn.execute(_CORPUS_DEFAULTS_SQL).mappings()
        if is_corpus_pin_def(r["def"])
    ]
    views = tuple(
        ViewFacts(r["name"], bool(r["invoker"])) for r in conn.execute(_VIEWS_SQL).mappings()
    )
    return PersonalCatalogFacts(tuple(tables), tuple(nonempty), tuple(pins), views)


def check_personal_lockstep(conn: Any, migrations_dir: Path | None = None) -> list[CheckResult]:
    """The check entry point (one result), over a ``km_personal`` connection; ``missing`` is scoped to
    the chain under ``migrations_dir`` (default: the deployed ``migrations/``, ``KM_MIGRATIONS_DIR``)."""
    if migrations_dir is None:
        from km.common.schema_check import migrations_dir as _default_dir

        migrations_dir = _default_dir()
    return [evaluate(read_facts(conn), expected=expected_tables(migrations_dir))]


# --- registration (PUS-P1-R3) ----------------------------------------------------------------------------------------

PERSONAL_MAINT_DSN_KEY = "KM_PERSONAL_MAINT_DATABASE_URL"
#: the personal DDL worker's and the backup's environment file (deploy/systemd/README.md)
PERSONAL_MAINT_ENV_FILE = Path("/etc/km/personal-maint.env")
_DSN_EVIDENCE = (
    "KM_PERSONAL_MAINT_DATABASE_URL from the process environment, /etc/km/env, then /etc/km/personal-maint.env"
    " (with the PGPASSFILE of the file that names it)"
)


def _env_file_values() -> dict[str, str]:
    from km.common.config import DEFAULT_ENV_FILE, _parse_env_file

    return _parse_env_file(DEFAULT_ENV_FILE)


@dataclass(frozen=True)
class PersonalMaint:
    """The personal owner-role connection's configuration (:func:`resolve_personal_maint`)."""

    dsn: str | None
    #: set (and ``dsn`` None) when the maintenance env file exists but this user cannot read it
    problem: str | None
    #: the PGPASSFILE named beside the DSN in the env file it was read from (review r1 F2: the owner DSN is
    #: passwordless and its password lives in that file's PGPASSFILE); None = libpq's own default (the process's
    #: PGPASSFILE), which is what a DSN taken from the process environment uses
    passfile: str | None = None
    #: item pus2-t3 (B5b): set when a DSN was found but names a database that is not the personal twin of the corpus
    #: database in use (``km.common.config.personal_twin_refusal``); ``dsn`` is then None and no connection is opened
    ignored: str | None = None


def resolve_personal_maint(
    env_file_values: dict[str, str], maint_env_file: Path | None = None
) -> PersonalMaint:
    """The personal owner-role DSN, from the process environment, then ``env_file_values`` (the parsed /etc/km/env),
    then the personal maintenance env file, WITH the PGPASSFILE of the env file that gave it (review r1 F2). Shared
    by ``km status`` (row PUS-P1-R4) and :func:`check_registered`.

    Item pus2-t3 (B5b): whatever its source, the DSN is used only when it names the personal TWIN of the corpus
    database in use (KM_DATABASE_URL from the process environment, then ``env_file_values``; the rule of
    ``km.common.config.personal_twin_refusal``, which is deploy/apply-migrations.sh's fan-out rule). Otherwise ``dsn``
    is None and ``ignored`` says why: production's ``km status`` (corpus km) reads km_personal; a lane's (corpus
    km_test_*) does not reach production's personal database through the fixed-path file."""
    import os

    from km.common.config import _parse_env_file, _resolve, personal_twin_refusal

    def _twin(dsn: str, passfile: str | None) -> PersonalMaint:
        why = personal_twin_refusal(_resolve("KM_DATABASE_URL", env_file_values), dsn)
        if why is None:
            return PersonalMaint(dsn, None, passfile)
        return PersonalMaint(None, None, None, ignored=f"{PERSONAL_MAINT_DSN_KEY} ignored: {why}")

    dsn = os.environ.get(PERSONAL_MAINT_DSN_KEY)
    if dsn:
        return _twin(dsn, None)
    dsn = env_file_values.get(PERSONAL_MAINT_DSN_KEY)
    if dsn:
        return _twin(dsn, env_file_values.get("PGPASSFILE") or None)
    f = PERSONAL_MAINT_ENV_FILE if maint_env_file is None else maint_env_file
    if not f.exists():
        return PersonalMaint(None, None)
    if not os.access(f, os.R_OK):
        return PersonalMaint(
            None,
            f"{f} exists but is not readable by this user (run as its owner to read the personal database)",
        )
    values = _parse_env_file(f)
    dsn = values.get(PERSONAL_MAINT_DSN_KEY) or None
    if not dsn:
        return PersonalMaint(None, None)
    return _twin(dsn, values.get("PGPASSFILE") or None)


def personal_maint_dsn(
    env_file_values: dict[str, str], maint_env_file: Path | None = None
) -> tuple[str | None, str | None]:
    """``(dsn, problem)`` of :func:`resolve_personal_maint` (the passfile left out)."""
    r = resolve_personal_maint(env_file_values, maint_env_file)
    return r.dsn, r.problem


def personal_maint_engine(maint: PersonalMaint) -> Any:
    """A NullPool engine for the owner-role DSN; the env file's PGPASSFILE goes to libpq as ``passfile``."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    from km.common.db import _to_sqlalchemy_url

    assert maint.dsn is not None
    connect_args = {"passfile": maint.passfile} if maint.passfile else {}
    # OI-1188 G2: a failed statement names no bound value in a traceback
    return create_engine(
        _to_sqlalchemy_url(maint.dsn),
        poolclass=NullPool,
        future=True,
        connect_args=connect_args,
        hide_parameters=True,
    )


def check_registered(ctx: Any, maint_env_file: Path | None = None) -> list[CheckResult]:
    """The registered producer: the lockstep check over its own owner-role connection to the personal database, or
    the "not configured" / "not readable" result. Bounded by the run's statement timeout; the engine is disposed.
    ``maint_env_file`` (default /etc/km/personal-maint.env) is for the T3 runline's rehearsal."""
    maint = resolve_personal_maint(_env_file_values(), maint_env_file)
    if maint.problem:
        return [
            CheckResult(
                check_id=CHECK_ID,
                plane=PLANE,
                status=WARN,
                measured={"configured": None},
                evidence=_DSN_EVIDENCE,
                detail=maint.problem,
            )
        ]
    if not maint.dsn:
        return [
            CheckResult(
                check_id=CHECK_ID,
                plane=PLANE,
                status=OK,
                measured={"configured": False},
                evidence=_DSN_EVIDENCE,
                detail="not configured: no personal owner-role DSN (the personal plane is not deployed here)"
                + (f"; {maint.ignored}" if maint.ignored else ""),
            )
        ]
    eng = personal_maint_engine(maint)
    try:
        with eng.begin() as conn:
            timeout = str(ctx.thresholds.statement_timeout)
            conn.execute(text("SELECT set_config('statement_timeout', :t, true)"), {"t": timeout})
            results = check_personal_lockstep(conn)
    finally:
        eng.dispose()
    return [r.model_copy(update={"measured": {**r.measured, "configured": True}}) for r in results]
