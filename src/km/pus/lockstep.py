"""The ``km_personal`` lockstep check (DESIGN §7.1, §7.2; plan T1.3 items (c), (f), (j)).

Read-only catalog checks, run on a connection to the personal database (any role that can read the
catalogs; the owner role in practice). Returns a list of findings; an empty list is a pass.

What it asserts:

* every ``km`` table is classified (km.pus.classification) and every classified table exists;
* RLS tables: ROW LEVEL SECURITY enabled, the ``store_isolation`` policy on ``km.current_store()``
  for both USING and WITH CHECK, ``store_id`` NOT NULL defaulting to ``km.current_store()``;
* no-RLS tables: RLS off, ``store_id`` NOT NULL; the pre-scope pair (doc_flags, stores_mirror)
  carries no text/jsonb column beyond ``store_id``;
* the app role has full DML on store-scoped tables and NO privilege on global-empty, maint-only or
  unclassified tables (fail-closed), owns nothing, and is neither superuser nor BYPASSRLS;
* sequence USAGE: granted to the app role iff the sequence's owning table is store-scoped (or it is
  a classified standalone sequence), absent otherwise; the app role has no CREATE on schema km;
* the global-empty tables are empty;
* no ``CHECK (store_id = 'corpus')`` and no ``DEFAULT 'corpus'`` survives anywhere (r3 F1);
* every SECURITY DEFINER function is one of the four the classification allows, and holds its own rule
  (``classification.DEFINER_RULES``): its result columns, a pinned search_path that names ``pg_temp``
  explicitly and LAST, and EXECUTE for the app role and for nobody else (not PUBLIC, no third role);
* the ``chunks(store_id)`` btree exists (§1.3.1 small-store route);
* the shared page HNSW of the main chain is absent (``classification.ABSENT_INDEXES``; overlay 0003);
* the per-store partial indexes agree with the mirror: a store whose ``indexes_ready`` is set has its four
  indexes, each valid and each the index ``km.pus.store_id`` builds for it: the same table, access method and
  single key column (``store_id.INDEX_SHAPES``), and exactly the built predicate (the store's own literal, plus
  ``retrievable`` on the two chunk HNSW indexes, and nothing else). NOT compared: the operator class and the
  storage parameters (``m``, ``ef_construction``). And no per-store index exists for a store the mirror does
  not hold;
* every km view is classified (``INVOKER_VIEWS``), has ``security_invoker`` and only a SELECT app grant.

* the app role's ``plan_cache_mode`` session default in this database is ``force_custom_plan`` (CONTRACTS.md
  section 2.5; row PUS-PU-5): resolved from ``pg_db_role_setting`` in the server's own order, so it holds both for
  the contract's ``ALTER ROLE <app> IN DATABASE <db>`` (the production bootstrap) and for the database-wide
  setting a lane database gets under ``KM_SKIP_ROLES=1`` (controller decision D-18).

Wiring it into ``km health`` is lane L-RT's T1.6; this module is the check itself.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple

from sqlalchemy import Connection, text

from km.pus import classification as cls
from km.pus import store_id as sid

_DML = ("SELECT", "INSERT", "UPDATE", "DELETE")
_TEXTY = ("text", "jsonb", "json", "character varying", "character", "name", "text[]", "bytea")

_TABLES_SQL = text(
    "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity"
    " FROM pg_class c WHERE c.relnamespace = 'km'::regnamespace AND c.relkind IN ('r', 'p')"
)
_COLUMNS_SQL = text(
    "SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod) AS typ, a.attnotnull,"
    "       pg_get_expr(d.adbin, d.adrelid) AS dflt"
    "  FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid"
    "  LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum"
    " WHERE c.relnamespace = 'km'::regnamespace AND c.relkind IN ('r', 'p')"
    "   AND a.attnum > 0 AND NOT a.attisdropped"
)
_POLICIES_SQL = text(
    "SELECT tablename, policyname, cmd, qual, with_check FROM pg_policies WHERE schemaname = 'km'"
)
_CORPUS_CHECKS_SQL = text(
    "SELECT conrelid::regclass::text, conname FROM pg_constraint"
    " WHERE connamespace = 'km'::regnamespace AND contype = 'c'"
    "   AND pg_get_constraintdef(oid) = :chk"
)
#: every SECURITY DEFINER function of schema km: its RESULT columns (name and type, in order), its plain return
#: type, its function-scoped settings, and who may execute it. A result column is an argument of mode ``t``
#: (RETURNS TABLE), ``o`` (OUT) or ``b`` (INOUT): an INOUT argument is returned to the caller like any OUT one, so
#: leaving it out would let a text column pass the result rule. ``acldefault`` stands in for a NULL ACL, which
#: means "the owner and PUBLIC".
_DEFINERS_SQL = text(
    "SELECT p.proname, p.proconfig,"
    "       ARRAY(SELECT n FROM unnest(p.proargnames) WITH ORDINALITY a(n, i)"
    "             JOIN unnest(p.proargmodes) WITH ORDINALITY m(mode, j) ON i = j"
    "             WHERE m.mode IN ('t', 'o', 'b') ORDER BY i) AS out_names,"
    "       ARRAY(SELECT format_type(t, NULL) FROM unnest(p.proallargtypes) WITH ORDINALITY a(t, i)"
    "             JOIN unnest(p.proargmodes) WITH ORDINALITY m(mode, j) ON i = j"
    "             WHERE m.mode IN ('t', 'o', 'b') ORDER BY i) AS out_types,"
    "       format_type(p.prorettype, NULL) AS rettype,"
    "       pg_get_userbyid(p.proowner) AS owner,"
    "       has_function_privilege(:r, p.oid, 'EXECUTE') AS app_execute,"
    "       ARRAY(SELECT CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END"
    "               FROM aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) a"
    "              WHERE a.privilege_type = 'EXECUTE' ORDER BY 1) AS grantees"
    "  FROM pg_proc p WHERE p.pronamespace = 'km'::regnamespace AND p.prosecdef"
)
_ROLE_SQL = text(
    "SELECT r.rolsuper, r.rolbypassrls,"
    "       (SELECT count(*) FROM pg_class c WHERE c.relnamespace = 'km'::regnamespace"
    "          AND c.relowner = r.oid) AS owned"
    "  FROM pg_roles r WHERE r.rolname = :r"
)
_PRIV_SQL = text("SELECT has_table_privilege(:r, CAST(:t AS regclass), :p)")
#: every km sequence, its owning table (serial / identity dependency) and the app role's USAGE.
_SEQUENCES_SQL = text(
    "SELECT s.relname AS seq, o.relname AS owner_table,"
    "       has_sequence_privilege(:r, s.oid, 'USAGE') AS usage"
    "  FROM pg_class s"
    "  LEFT JOIN pg_depend d ON d.classid = 'pg_class'::regclass AND d.objid = s.oid"
    "        AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a', 'i')"
    "  LEFT JOIN pg_class o ON o.oid = d.refobjid"
    " WHERE s.relnamespace = 'km'::regnamespace AND s.relkind = 'S'"
)
#: every km view (plain or materialized) and whether ``security_invoker`` is set in its reloptions.
_VIEWS_SQL = text(
    "SELECT c.relname, c.relkind,"
    "       COALESCE((SELECT o.option_value::boolean FROM pg_options_to_table(c.reloptions) o"
    "                  WHERE o.option_name = 'security_invoker'), false) AS invoker"
    "  FROM pg_class c WHERE c.relnamespace = 'km'::regnamespace AND c.relkind IN ('v', 'm')"
)
_SCHEMA_CREATE_SQL = text("SELECT has_schema_privilege(:r, 'km', 'CREATE')")
_INDEX_SQL = text(
    "SELECT indexdef FROM pg_indexes WHERE schemaname = 'km' AND indexname = 'chunks_store_id_idx'"
)
_INDEX_PRESENT_SQL = text(
    "SELECT indexname FROM pg_indexes WHERE schemaname = 'km' AND indexname = ANY(:names)"
)
#: every index of schema km whose name has the per-store shape: its table, whether it is valid, its access
#: method, its key columns in order (NULL for an expression key) and its predicate as the catalog renders it.
_PER_STORE_INDEXES_SQL = text(
    "SELECT ic.relname AS name, tc.relname AS tbl, i.indisvalid AS valid, am.amname AS method,"
    "       ARRAY(SELECT a.attname::text FROM unnest(i.indkey::int2[]) WITH ORDINALITY k(attnum, ord)"
    "              LEFT JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum"
    "              ORDER BY k.ord) AS cols,"
    "       pg_get_expr(i.indpred, i.indrelid) AS pred"
    "  FROM pg_index i JOIN pg_class ic ON ic.oid = i.indexrelid JOIN pg_class tc ON tc.oid = i.indrelid"
    "  JOIN pg_am am ON am.oid = ic.relam"
    " WHERE ic.relnamespace = 'km'::regnamespace AND ic.relname ~ :shape"
)
_MIRROR_SQL = text("SELECT store_id, indexes_ready FROM km.stores_mirror")
_MIRROR_HAS_READY_SQL = text(
    "SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'km.stores_mirror'::regclass"
    "                AND attname = 'indexes_ready' AND NOT attisdropped)"
)


def _built_predicate(literal: str, *, retrievable: bool) -> str:
    """The predicate of a per-store index as ``pg_get_expr`` renders it for the statement
    ``km.pus.store_id.per_store_index_ddl`` builds (read from the catalog, the same under any search path).
    ``literal`` comes from ``km.pus.store_id.store_literal``."""
    own = "(store_id = " + literal + "::text)"
    return "(" + own + " AND retrievable)" if retrievable else own


#: pg_get_expr / pg_policies render the helper schema-qualified or not, depending on the reading
#: connection's search_path: accept exactly these two renderings.
_CURRENT_STORE_FORMS = ("km.current_store()", "current_store()")
_SCOPED_QUAL_FORMS = tuple(f"(store_id = {f})" for f in _CURRENT_STORE_FORMS)
#: the 0067 corpus CHECK as pg_get_constraintdef renders it, and the 0067 column default.
_CORPUS_CHECK = "CHECK ((store_id = 'corpus'::text))"
_CORPUS_DEFAULT = "'corpus'::text"


#: PUS-PU-5: the app role plans every statement afresh in the personal database (DESIGN section 3, "Generic plans").
PLAN_CACHE_MODE: tuple[str, str] = ("plan_cache_mode", "force_custom_plan")

#: every pg_db_role_setting row that can reach a session of role :r in this database
_SETTING_ROWS_SQL = text(
    "SELECT s.setdatabase <> 0 AS db_scoped, s.setrole <> 0 AS role_scoped, s.setconfig AS config"
    "  FROM pg_db_role_setting s"
    " WHERE s.setdatabase IN (0, (SELECT d.oid FROM pg_database d WHERE d.datname = current_database()))"
    "   AND s.setrole IN (0, (SELECT r.oid FROM pg_roles r WHERE r.rolname = :r))"
)


class SettingRow(NamedTuple):
    """One ``pg_db_role_setting`` row as it reaches a session: scoped to this database, to the role, or both."""

    db_scoped: bool
    role_scoped: bool
    config: tuple[str, ...]


def _rank(row: SettingRow) -> int:
    # the server applies database-and-role, then role, then database, then the all-roles row; the first wins
    return {(True, True): 0, (False, True): 1, (True, False): 2, (False, False): 3}[
        (row.db_scoped, row.role_scoped)
    ]


def effective_session_default(rows: Iterable[SettingRow], name: str) -> str | None:
    """The value of setting ``name`` a new session starts with, from ``rows`` alone (None = not set by any row)."""
    for row in sorted(rows, key=_rank):
        for entry in row.config:
            key, sep, value = entry.partition("=")
            if sep and key == name:
                return value
    return None


def read_setting_rows(conn: Connection, role: str) -> list[SettingRow]:
    return [
        SettingRow(bool(r.db_scoped), bool(r.role_scoped), tuple(r.config or ()))
        for r in conn.execute(_SETTING_ROWS_SQL, {"r": role})
    ]


def plan_cache_findings(rows: Iterable[SettingRow], app_role: str) -> list[str]:
    name, want = PLAN_CACHE_MODE
    got = effective_session_default(rows, name)
    if got == want:
        return []
    return [
        f"app role {app_role}: {name} session default in this database is {got or 'unset'!r}, not {want}"
        " (PUS-PU-5: set by deploy/create-personal-db.sh)"
    ]


def _has(conn: Connection, role: str, table: str, priv: str) -> bool:
    return bool(conn.execute(_PRIV_SQL, {"r": role, "t": f"km.{table}", "p": priv}).scalar())


def lockstep_findings(conn: Connection, app_role: str) -> list[str]:
    findings: list[str] = []

    role = conn.execute(_ROLE_SQL, {"r": app_role}).first()
    if role is None:
        return [f"app role {app_role!r} does not exist"]
    if role.rolsuper or role.rolbypassrls:
        findings.append(f"app role {app_role}: superuser or BYPASSRLS (RLS would not apply)")
    if role.owned:
        findings.append(
            f"app role {app_role}: owns {role.owned} km relation(s) (owner bypasses RLS)"
        )
    findings.extend(plan_cache_findings(read_setting_rows(conn, app_role), app_role))

    tables = {r.relname: r for r in conn.execute(_TABLES_SQL)}
    cols: dict[str, dict[str, tuple[str, bool, str | None]]] = {}
    for r in conn.execute(_COLUMNS_SQL):
        cols.setdefault(r.relname, {})[r.attname] = (r.typ, r.attnotnull, r.dflt)
    policies: dict[str, list] = {}
    for p in conn.execute(_POLICIES_SQL):
        policies.setdefault(p.tablename, []).append(p)

    for t in sorted(set(tables) - cls.ALL_CLASSIFIED):
        granted = [p for p in _DML if _has(conn, app_role, t, p)]
        findings.append(
            f"{t}: unclassified table"
            + (f" and GRANTED {','.join(granted)} to {app_role}" if granted else " (no app grant)")
        )
    views = {r.relname: r for r in conn.execute(_VIEWS_SQL)}
    for t in sorted(cls.ALL_CLASSIFIED - cls.INVOKER_VIEWS - set(tables)):
        findings.append(f"{t}: classified but missing from km_personal")
    # a view runs as its owner (RLS bypassed) unless security_invoker is set
    for v, r in sorted(views.items()):
        granted = [p for p in _DML if _has(conn, app_role, v, p)]
        if v not in cls.INVOKER_VIEWS:
            findings.append(
                f"{v}: unclassified view"
                + (
                    f" and GRANTED {','.join(granted)} to {app_role}"
                    if granted
                    else " (no app grant)"
                )
            )
            continue
        if r.relkind != "v" or not r.invoker:
            findings.append(
                f"{v}: view without security_invoker (it would read as its owner, bypassing RLS)"
            )
        if "SELECT" not in granted:
            findings.append(f"{v}: app role lacks SELECT on an invoker view")
        if set(granted) - {"SELECT"}:
            findings.append(
                f"{v}: app role is GRANTED {','.join(sorted(set(granted) - {'SELECT'}))} on a view"
            )
    for v in sorted(cls.INVOKER_VIEWS - set(views)):
        findings.append(f"{v}: classified view missing from km_personal")

    for t in sorted(cls.RLS_TABLES & set(tables)):
        if not tables[t].relrowsecurity:
            findings.append(f"{t}: row-level security is not enabled")
        pol = [p for p in policies.get(t, []) if p.policyname == "store_isolation"]
        if len(pol) != 1:
            findings.append(f"{t}: missing the store_isolation policy")
        else:
            p = pol[0]
            if (
                p.cmd != "ALL"
                or p.qual not in _SCOPED_QUAL_FORMS
                or p.with_check not in _SCOPED_QUAL_FORMS
            ):
                findings.append(f"{t}: store_isolation policy is not ALL on km.current_store()")
        sid = cols.get(t, {}).get("store_id")
        if sid is None:
            findings.append(f"{t}: no store_id column")
        elif sid[0] != "text" or not sid[1] or sid[2] not in _CURRENT_STORE_FORMS:
            findings.append(f"{t}: store_id must be text NOT NULL DEFAULT km.current_store()")

    for t in sorted(cls.NO_RLS_TABLES & set(tables)):
        if tables[t].relrowsecurity:
            findings.append(f"{t}: row-level security is enabled on a no-RLS (pre-scope) table")
        sid = cols.get(t, {}).get("store_id")
        if sid is None or sid[0] != "text" or not sid[1]:
            findings.append(f"{t}: store_id must be text NOT NULL")
        if t in cls.PRE_SCOPE_NUMERIC_ONLY:
            for name, (typ, _nn, _d) in sorted(cols.get(t, {}).items()):
                if name != "store_id" and typ in _TEXTY:
                    findings.append(f"{t}.{name}: {typ} (text) column on a pre-scope no-RLS table")

    for t in sorted((cls.RLS_TABLES | cls.NO_RLS_TABLES) & set(tables)):
        missing = [p for p in _DML if not _has(conn, app_role, t, p)]
        if missing:
            findings.append(f"{t}: app role lacks {','.join(missing)}")
    for t in sorted((cls.GLOBAL_EMPTY_TABLES | cls.MAINT_ONLY_TABLES) & set(tables)):
        granted = [p for p in _DML if _has(conn, app_role, t, p)]
        if granted:
            findings.append(f"{t}: app role is GRANTED {','.join(granted)} on a non-app table")
    store_scoped = cls.RLS_TABLES | cls.NO_RLS_TABLES
    seqs = {r.seq: r for r in conn.execute(_SEQUENCES_SQL, {"r": app_role})}
    for name, r in sorted(seqs.items()):
        if r.owner_table is not None:
            want, why = r.owner_table in store_scoped, f"owned by {r.owner_table}"
        else:
            want, why = name in cls.APP_STANDALONE_SEQUENCES, "standalone"
        if r.usage and not want:
            findings.append(
                f"sequence {name} ({why}): app role is GRANTED USAGE on a non-app sequence"
            )
        elif want and not r.usage:
            findings.append(
                f"sequence {name} ({why}): app role lacks USAGE (its INSERTs would fail)"
            )
    for name in sorted(cls.APP_STANDALONE_SEQUENCES - set(seqs)):
        findings.append(f"sequence {name}: classified standalone but missing from km_personal")
    if conn.execute(_SCHEMA_CREATE_SQL, {"r": app_role}).scalar():
        findings.append(
            f"app role {app_role}: has CREATE on schema km (could add unclassified objects)"
        )

    for t in sorted(cls.GLOBAL_EMPTY_TABLES & set(tables)):
        if conn.execute(text(f"SELECT EXISTS (SELECT 1 FROM km.{t})")).scalar():  # noqa: S608
            findings.append(
                f"{t}: global-empty table holds rows (a mis-routed read would see them)"
            )

    for rel, name in conn.execute(_CORPUS_CHECKS_SQL, {"chk": _CORPUS_CHECK}):
        findings.append(f"{rel}: 'corpus' CHECK {name} survives in km_personal")
    for t, tcols in sorted(cols.items()):
        for name, (_typ, _nn, dflt) in sorted(tcols.items()):
            if dflt == _CORPUS_DEFAULT:
                findings.append(f"{t}.{name}: DEFAULT {dflt} ('corpus' default survives)")

    findings.extend(_definer_findings(conn, app_role))

    idx = conn.execute(_INDEX_SQL).scalar()
    if not idx or not idx.endswith("USING btree (store_id)"):
        findings.append("chunks: the chunks_store_id_idx btree on (store_id) is missing")
    present = conn.execute(_INDEX_PRESENT_SQL, {"names": sorted(cls.ABSENT_INDEXES)}).scalars()
    for name in sorted(present):
        findings.append(
            f"index {name}: present, but the overlay drops it (a personal read must use the store's own index)"
        )
    findings.extend(_per_store_index_findings(conn))

    return findings


def _search_path_of(proconfig: list[str] | None) -> str | None:
    for setting in proconfig or []:
        if setting.startswith("search_path="):
            return setting.split("=", 1)[1]
    return None


def _definer_findings(conn: Connection, app_role: str) -> list[str]:
    """The per-function rule of every SECURITY DEFINER function (CONTRACTS.md section 2.5)."""
    findings: list[str] = []
    definers = list(conn.execute(_DEFINERS_SQL, {"r": app_role}))
    seen: dict[str, int] = {}
    for d in definers:
        seen[d.proname] = seen.get(d.proname, 0) + 1
    for extra in sorted(set(seen) - cls.DEFINER_FUNCTIONS):
        findings.append(f"function {extra}: SECURITY DEFINER outside the allowlist")
    for name in sorted(n for n, k in seen.items() if k > 1 and n in cls.DEFINER_FUNCTIONS):
        findings.append(
            f"function {name}: SECURITY DEFINER with {seen[name]} overloads (one is allowed)"
        )
    for d in sorted(definers, key=lambda r: r.proname):
        rule = cls.DEFINER_RULES.get(d.proname)
        if rule is None:
            continue
        # the search path: pinned, the rule's own, with pg_temp named explicitly and LAST. A search path that
        # omits pg_temp searches it FIRST for relations, so a caller's temporary table could shadow a name.
        path = _search_path_of(d.proconfig)
        if path is None:
            findings.append(f"function {d.proname}: SECURITY DEFINER without a pinned search_path")
        else:
            parts = [p.strip().strip('"') for p in path.split(",")]
            if "pg_temp" not in parts:
                findings.append(
                    f"function {d.proname}: SECURITY DEFINER search_path does not name pg_temp"
                    " (it is then searched first)"
                )
            elif parts[-1] != "pg_temp":
                findings.append(
                    f"function {d.proname}: SECURITY DEFINER search_path does not name pg_temp last"
                )
            if parts != [p.strip() for p in rule.search_path.split(",")]:
                findings.append(
                    f"function {d.proname}: SECURITY DEFINER search_path is not the classified one"
                    f" ({rule.search_path})"
                )
        # the result: the rule's exact columns, or columns of the rule's types only
        types = list(d.out_types or [])
        # the catalog holds no argument names at all when no argument is named: an unnamed column is ""
        names = list(d.out_names or [])[: len(types)]
        names += [""] * (len(types) - len(names))
        columns = tuple(zip(names, types, strict=True))
        if not types:
            findings.append(
                f"function {d.proname}: SECURITY DEFINER without a column-typed result ({d.rettype})"
            )
        elif rule.columns is not None:
            if columns != rule.columns:
                findings.append(
                    f"function {d.proname}: result columns {list(columns)}"
                    f" are not the classified ones {list(rule.columns)}"
                )
        else:
            outside = sorted({t for t in types if t not in rule.types})
            if outside:
                findings.append(
                    f"function {d.proname}: returns a column outside its rule ({rule.why}): {outside}"
                )
        # who may execute it: the app role, and nobody else but the owner
        if not d.app_execute:
            findings.append(f"function {d.proname}: app role lacks EXECUTE")
        others = sorted(set(d.grantees or []) - {app_role, d.owner})
        if others:
            findings.append(
                f"function {d.proname}: SECURITY DEFINER executable by {', '.join(others)}"
                " (the app role only)"
            )
    for name in sorted(cls.DEFINER_FUNCTIONS - set(seen)):
        findings.append(f"function {name}: classified SECURITY DEFINER function is missing")
    return findings


def _per_store_index_findings(conn: Connection) -> list[str]:
    """The per-store partial indexes against the mirror (CONTRACTS.md sections 1.4, 2.3 and 2.5).

    The DDL worker creates a store's four indexes and only then sets ``indexes_ready``; the purge drops them
    before the mirror row goes. So two states are findings: a store marked ready without its four valid
    indexes, each the one ``km.pus.store_id`` builds for it (otherwise its searches would silently fall to a
    shared index, the regime that returns fewer than k rows), and an index of the per-store shape that belongs
    to no store of the mirror (a leftover of a purge). An index under the store's name that is on another
    table, uses another access method, keys another column or carries any other predicate is NOT that index:
    ``CREATE INDEX IF NOT EXISTS`` keeps such an index, so a name check alone would pass it.
    A store that is not ready may hold any subset of its indexes, valid or not: that is a build in progress."""
    if not conn.execute(_MIRROR_HAS_READY_SQL).scalar():
        return ["stores_mirror: no indexes_ready column (overlay 0003 is not applied)"]
    findings: list[str] = []
    live = {
        r.name: r
        for r in conn.execute(_PER_STORE_INDEXES_SQL, {"shape": sid.PER_STORE_INDEX_NAME_SQL_REGEX})
    }
    owned: set[str] = set()
    n_bad = 0
    for row in sorted(conn.execute(_MIRROR_SQL), key=lambda r: r.store_id):
        if not sid.is_store_id(row.store_id):
            n_bad += 1  # the mirror's CHECK refuses these; the value is never echoed
            continue
        names = dict(zip(sid.INDEX_KINDS, sid.store_index_names(row.store_id), strict=True))
        owned.update(names.values())
        if not row.indexes_ready:
            continue
        literal = sid.store_literal(row.store_id)
        for kind, name in names.items():
            got = live.get(name)
            # a finding names the INDEX (its name derives from the store id, km.pus.store_id), never the id
            if got is None:
                findings.append(
                    f"index {name}: missing, but its store is marked indexes_ready ({kind})"
                )
            elif not got.valid:
                findings.append(
                    f"index {name}: not valid, but its store is marked indexes_ready ({kind})"
                )
            else:
                shape = sid.INDEX_SHAPES[kind]
                # the index must be able to SERVE its store: the built table, access method and key column,
                # and exactly the built predicate (an index kept by IF NOT EXISTS from an older statement, or
                # made by hand under the name, passes a name check and leaves the store on a shared index)
                if (got.tbl, got.method, list(got.cols or [])) != (
                    shape.table,
                    shape.method,
                    [shape.column],
                ):
                    findings.append(
                        f"index {name}: not the {kind} index its name says (it must be on km.{shape.table}"
                        f" using {shape.method} on {shape.column} alone)"
                    )
                # the predicate is compared, never echoed: it may hold another store's id
                elif got.pred != _built_predicate(literal, retrievable=shape.retrievable):
                    findings.append(
                        f"index {name}: its predicate is not the one built for its store ({kind}: partial on"
                        " the store's own literal"
                        + (" and retrievable" if shape.retrievable else "")
                        + ", nothing else)"
                    )
    if n_bad:
        findings.append(
            f"stores_mirror: {n_bad} row(s) whose store_id is outside the store-id grammar"
        )
    for name in sorted(set(live) - owned):
        findings.append(f"index {name}: a per-store index for a store absent from the mirror")
    return findings
