"""Migration-ledger and live-schema drift detection for `km status` (OI-115).

Two independent, cheap checks, neither of which needs CREATEDB (the `km` role lacks it):

1. **Files vs ledger** — compare `sorted(basename)` of `migrations/*.sql` against
   `SELECT version FROM km.schema_migrations`. `missing` = a migration file the DB never
   recorded (the DB is BEHIND the repo — the direction that breaks stage transactions);
   `unknown` = a ledger row with no file (a reverted/renamed migration). This alone would
   have caught OI-115's defect (13 files, 12 rows) on all three databases on day one.

2. **Object fingerprint** — a checked-in `migrations/expected-schema.txt`, produced by
   `deploy/schema-snapshot.sh --rebuild` from a scratch DB built by
   `deploy/apply-migrations.sh`. `km status` introspects the live schema with
   ``SCHEMA_SNAPSHOT_SQL`` (kept byte-identical to the generator) and diffs. This catches
   out-of-band DDL the ledger cannot see, in either direction. `missing` objects = FAIL
   (behind repo); `extra` objects = WARN (ahead — permitted by CLAUDE.md invariant 7's
   "add housekeeping columns if needed").

The generator (`deploy/schema-snapshot.sh`) and this checker share ``SCHEMA_SNAPSHOT_SQL``
verbatim so they can never diverge. ``search_path`` is pinned in both paths (here via
``SET LOCAL``) because ``regclass::text`` / ``pg_get_constraintdef`` render schema
qualification from ``search_path`` — which today comes from the `km` role's mutable
``rolconfig`` (``search_path=km,public``); pinning makes the fingerprint independent of
that server-side state.

No click, no I/O beyond ``Path`` reads and the passed-in ``Connection``. Imported only by
the CLI ``status`` command — no worker stage imports it, so changing it needs no worker
restart.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

from km.common.config import REPO_ROOT

MIGRATIONS_DIRNAME = "migrations"


def migrations_dir() -> Path:
    """`migrations/` under the repo root, overridable via ``KM_MIGRATIONS_DIR`` (a test
    seam, same style as the ``KM_STATUS_FORCE_*`` seams in ``km.cli.main``).

    NOTE: this seam moves only what the CHECKER lists; `deploy/apply-migrations.sh`
    hardcodes its own ``MIG_DIR`` and does not read this env var.
    """
    override = os.environ.get("KM_MIGRATIONS_DIR")
    if override:
        return Path(override)
    return REPO_ROOT / MIGRATIONS_DIRNAME


def migration_files(d: Path) -> list[str]:
    """Sorted basenames of ``*.sql`` under ``d`` — mirrors the runner's ``*.sql`` glob,
    so ``0002_visual_hnsw.sql.template`` is excluded. Missing dir → ``[]``."""
    if not d.is_dir():
        return []
    return sorted(p.name for p in d.glob("*.sql"))


def migrations_sha256(d: Path) -> str:
    """Deterministic digest over the migration file SET: for each file in sorted-name
    order, ``b'<name>\\n' + file_bytes``. Sensitive to file content, additions, and
    renames; independent of directory mtime."""
    h = hashlib.sha256()
    for name in migration_files(d):
        h.update(name.encode("utf-8"))
        h.update(b"\n")
        h.update((d / name).read_bytes())
    return h.hexdigest()


@dataclass(frozen=True)
class LedgerDrift:
    missing: list[str]  # files present, ledger row absent — DB is BEHIND (FAIL)
    unknown: list[str]  # ledger row present, file absent — reverted/renamed (WARN)

    @property
    def ok(self) -> bool:
        return not self.missing and not self.unknown


def ledger_drift(files: Sequence[str], applied: Iterable[str]) -> LedgerDrift:
    """PURE. Symmetric set difference between migration files and recorded versions."""
    file_set = set(files)
    applied_set = set(applied)
    return LedgerDrift(
        missing=sorted(file_set - applied_set),
        unknown=sorted(applied_set - file_set),
    )


def ledger_versions(conn: Connection) -> set[str]:
    """``SELECT version FROM km.schema_migrations``. Tolerates the table not existing
    (a brand-new/unmigrated DB) → empty set."""
    from psycopg.errors import UndefinedTable

    try:
        rows = conn.execute(text("SELECT version FROM km.schema_migrations")).scalars().all()
    except Exception as exc:  # noqa: BLE001 — normalise "table absent" to empty
        orig = getattr(exc, "orig", exc)
        if isinstance(orig, UndefinedTable):
            conn.rollback()
            return set()
        raise
    return set(rows)


# The introspection query. KEEP BYTE-IDENTICAL to deploy/schema-snapshot.sh so the
# generator and the checker can never diverge.
#
# - COL uses format_type(atttypid, atttypmod) (not information_schema.data_type, which
#   renders 'USER-DEFINED' for pgvector and hides dimension drift), plus attnotnull and
#   pg_get_expr(adbin, adrelid) for the default.
# - TYP aggregates enum labels in enumsortorder; string_agg forces the branch inside a
#   subquery (a bare `order by 1` over a union containing an aggregate errors).
# - TRG is filtered to km-schema relations only.
SCHEMA_SNAPSHOT_SQL = """
select x from (
  select 'TBL '||table_name as x
    from information_schema.tables where table_schema='km'
  union all
  select 'COL '||c.relname||'.'||a.attname||' '
         ||format_type(a.atttypid, a.atttypmod)||' '
         ||case when a.attnotnull then 'NO' else 'YES' end||' '
         ||coalesce(pg_get_expr(ad.adbin, ad.adrelid), '-')
    from pg_attribute a
    join pg_class c on c.oid=a.attrelid
    join pg_namespace n on n.oid=c.relnamespace
    left join pg_attrdef ad on ad.adrelid=a.attrelid and ad.adnum=a.attnum
    where n.nspname='km' and c.relkind in ('r','p') and a.attnum>0 and not a.attisdropped
  union all
  select 'IDX '||indexname||' :: '||regexp_replace(indexdef,'^CREATE.*ON ','')
    from pg_indexes where schemaname='km'
  union all
  select 'CON '||conrelid::regclass::text||' '||conname||' '||pg_get_constraintdef(oid)
    from pg_constraint where connamespace='km'::regnamespace
  union all
  select 'TYP '||t.typname||' '
         ||coalesce(string_agg(e.enumlabel,',' order by e.enumsortorder),'-')
    from pg_type t left join pg_enum e on e.enumtypid=t.oid
    where t.typnamespace='km'::regnamespace group by t.typname
  union all
  select 'TRG '||tgrelid::regclass::text||' '||tgname||' '||pg_get_triggerdef(tg.oid)
    from pg_trigger tg
    join pg_class c on c.oid=tg.tgrelid
    join pg_namespace n on n.oid=c.relnamespace
    where not tg.tgisinternal and n.nspname='km'
) s order by 1
""".strip()


def live_schema_lines(conn: Connection) -> list[str]:
    """Run ``SCHEMA_SNAPSHOT_SQL`` against the live DB, return the sorted lines.

    ``search_path`` is pinned belt-and-braces: ``db.py`` already sets it via
    ``connect_args``, but the snapshot's schema-qualification rendering must not depend on
    server-side ``rolconfig`` that could change out of the repo's sight.
    """
    conn.execute(text("SET LOCAL search_path = km, public"))
    rows = conn.execute(text(SCHEMA_SNAPSHOT_SQL)).scalars().all()
    return sorted(rows)


@dataclass(frozen=True)
class FingerprintDiff:
    missing: list[str]  # in expected golden, absent live — DB is BEHIND (FAIL)
    extra: list[str]  # live, absent from golden — DB is AHEAD (WARN, invariant 7)

    @property
    def ok(self) -> bool:
        return not self.missing and not self.extra


def fingerprint_diff(expected: Sequence[str], live: Sequence[str]) -> FingerprintDiff:
    """PURE, set-difference, sorted output."""
    exp = set(expected)
    liv = set(live)
    return FingerprintDiff(missing=sorted(exp - liv), extra=sorted(liv - exp))


def load_expected_schema(path: Path) -> tuple[dict[str, str], list[str]]:
    """Split a committed ``expected-schema.txt`` into its ``# key: value`` header and the
    body lines. Header lines start with ``# `` and contain a ``: `` — the DO-NOT-EDIT
    banner (no colon) is ignored. Raises ``FileNotFoundError`` if absent (the caller
    decides WARN vs error)."""
    header: dict[str, str] = {}
    body: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            stripped = line[1:].strip()
            if ": " in stripped:
                key, _, value = stripped.partition(": ")
                header[key.strip()] = value.strip()
            continue
        if line:
            body.append(line)
    return header, body
