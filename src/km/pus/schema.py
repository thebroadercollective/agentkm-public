"""The ``km_personal`` schema fingerprint (DESIGN §7.2: ``expected-schema-personal.txt``).

The body is the main chain's introspection (``km.common.schema_check.SCHEMA_SNAPSHOT_SQL``, so the
two fingerprints can never disagree on how a column or index renders) PLUS two overlay-only line
kinds: ``RLS <table> <enabled> <forced>`` and ``POL <table> <policy> <cmd> <qual> | <with_check>``.
Grants are role-named and therefore NOT fingerprinted; the lockstep check (km.pus.lockstep)
asserts them instead.

    KM_PERSONAL_MAINT_URL=<dsn of a FRESH fan-out> python -m km.pus.schema --write
        writes migrations/expected-schema-personal.txt (refuses unless the database's ledger holds
        exactly the main chain's files plus every migrations/personal/ file)
    KM_PERSONAL_MAINT_URL=<dsn> python -m km.pus.schema --check
        exit 0 iff the live database matches the committed golden
"""

from __future__ import annotations

import hashlib
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Connection, create_engine, text

from km.common.config import REPO_ROOT
from km.common.db import _to_sqlalchemy_url
from km.common.schema_check import (
    SCHEMA_SNAPSHOT_SQL,
    fingerprint_diff,
    load_expected_schema,
    migration_files,
    migrations_dir,
    migrations_sha256,
)
from km.pus import store_id as sid

PERSONAL_DIRNAME = "personal"
GOLDEN_NAME = "expected-schema-personal.txt"

PERSONAL_EXTRA_SQL = """
select x from (
  select 'RLS '||c.relname||' '||c.relrowsecurity::text||' '||c.relforcerowsecurity::text as x
    from pg_class c where c.relnamespace='km'::regnamespace and c.relkind in ('r','p')
  union all
  select 'POL '||tablename||' '||policyname||' '||cmd||' '||coalesce(qual,'-')||' | '
         ||coalesce(with_check,'-')
    from pg_policies where schemaname='km'
) s order by 1
""".strip()


def personal_dir() -> Path:
    return migrations_dir() / PERSONAL_DIRNAME


def personal_migrations_sha256() -> str:
    """Digest over BOTH chains: the main chain's digest, then each overlay file (name + bytes)."""
    h = hashlib.sha256()
    h.update(migrations_sha256(migrations_dir()).encode("ascii"))
    d = personal_dir()
    for name in migration_files(d):
        h.update(name.encode("utf-8"))
        h.update(b"\n")
        h.update((d / name).read_bytes())
    return h.hexdigest()


def expected_versions() -> set[str]:
    return set(migration_files(migrations_dir())) | {
        f"{PERSONAL_DIRNAME}/{n}" for n in migration_files(personal_dir())
    }


#: The ``IDX`` line prefix of :data:`SCHEMA_SNAPSHOT_SQL` and the separator after the index name.
_IDX_PREFIX = "IDX "
_IDX_SEP = " :: "


def is_per_store_index_line(line: str) -> bool:
    """True only for an ``IDX <name> :: ...`` fingerprint line whose index NAME is, in full, a per-store index name
    (:data:`km.pus.store_id.PER_STORE_INDEX_NAME_RE`: one of the four prefixes + exactly 16 lowercase hex). PURE.

    OI-986: those four indexes are built per store at store enable, by design, so they are not schema: a database with
    one store enabled carries four of them and an empty one none. Every other line kind (TBL / COL / CON / TYP / RLS /
    POL ...) and every other index name is never matched, so it stays in the fingerprint diff."""
    if not line.startswith(_IDX_PREFIX):
        return False
    name, sep, _ = line[len(_IDX_PREFIX) :].partition(_IDX_SEP)
    return bool(sep) and sid.PER_STORE_INDEX_NAME_RE.fullmatch(name) is not None


def live_personal_schema_lines(conn: Connection) -> list[str]:
    """The live fingerprint body, WITHOUT the per-store index family (OI-986, :func:`is_per_store_index_line`).

    Those indexes are checked elsewhere, against the stores themselves: ``km.pus.lockstep``'s per-store index
    findings (a ready store missing any of its four valid indexes, an index under a store's name that is not the one
    built for it, and an index of the per-store shape that belongs to no store). Leaving them out here keeps ``km
    status``'s "personal schema" line from reading every enabled store as drift, and keeps ``--write`` from writing one
    store's indexes into the golden."""
    conn.execute(text("SET LOCAL search_path = km, public"))
    rows = list(conn.execute(text(SCHEMA_SNAPSHOT_SQL)).scalars().all())
    rows += list(conn.execute(text(PERSONAL_EXTRA_SQL)).scalars().all())
    return sorted(r for r in rows if not is_per_store_index_line(r))


def golden_path() -> Path:
    return migrations_dir() / GOLDEN_NAME


def _connect():
    dsn = os.environ.get("KM_PERSONAL_MAINT_URL")
    if not dsn:
        raise SystemExit("KM_PERSONAL_MAINT_URL is not set")
    # OI-1188 G2: a failed statement names no bound value in a traceback (every create_engine site under src/km)
    return create_engine(_to_sqlalchemy_url(dsn), future=True, hide_parameters=True)


def _write() -> int:
    eng = _connect()
    try:
        with eng.begin() as conn:
            applied = set(conn.execute(text("SELECT version FROM km.schema_migrations")).scalars())
            want = expected_versions()
            if applied != want:
                print(
                    f"refusing: ledger != files (missing {sorted(want - applied)}, "
                    f"unknown {sorted(applied - want)})",
                    file=sys.stderr,
                )
                return 1
            lines = live_personal_schema_lines(conn)
            pg_major = int(conn.execute(text("SHOW server_version_num")).scalar_one()) // 10000
    finally:
        eng.dispose()
    out = golden_path()
    tmp = out.with_suffix(".txt.tmp")
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    header = [
        "# generated by python -m km.pus.schema --write -- DO NOT EDIT BY HAND",
        f"# migrations_sha256: {personal_migrations_sha256()}",
        f"# pg_major: {pg_major}",
        f"# generated_at: {stamp}",
    ]
    tmp.write_text("\n".join(header + lines) + "\n", encoding="utf-8")
    tmp.replace(out)
    print(f"wrote {out} ({len(lines)} body lines)")
    return 0


def _check() -> int:
    _, body = load_expected_schema(golden_path())
    eng = _connect()
    try:
        with eng.begin() as conn:
            diff = fingerprint_diff(body, live_personal_schema_lines(conn))
    finally:
        eng.dispose()
    for line in diff.missing:
        print(f"MISSING {line}")
    for line in diff.extra:
        print(f"EXTRA   {line}")
    return 0 if diff.ok else 1


def main(argv: list[str]) -> int:
    if argv == ["--write"]:
        return _write()
    if argv == ["--check"]:
        return _check()
    print("usage: python -m km.pus.schema --write|--check", file=sys.stderr)
    return 2


__all__ = [
    "PERSONAL_EXTRA_SQL",
    "REPO_ROOT",
    "expected_versions",
    "golden_path",
    "is_per_store_index_line",
    "live_personal_schema_lines",
    "personal_migrations_sha256",
]

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
