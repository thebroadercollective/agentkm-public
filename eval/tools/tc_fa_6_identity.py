#!/usr/bin/env python3
"""TC-FA-6 — the STORE IDENTITY of a reading (lane fa-cards fold r1, review finding 3). READ ONLY. Zero model calls.

Card C0 names the store and the extractor the reading is OF. This tool writes them, once, from the database the draw
was taken from, as the ``identity.json`` the scorer requires (``tc_fa_6_score.IDENTITY_KEYS``):

  database             current_database()
  migrations           count(*) of km.schema_migrations
  manifest_sha256      sha256 of the promoted run manifest ([intake].manifest_path of km.toml, or --manifest)
  git_sha              the DEPLOYED sha, given by the controller (--git-sha: `git rev-parse HEAD` of the checkout
                       the workers run, read at the draw)
  extractor_versions   {extractor_version: count} over EVERY drawn claim id — the sampled claims and every claim of
                       the sampled chunks, both arms, every run directory

The scorer computes precondition P3 (one extractor version, and it is the live constant) from ``extractor_versions``;
it is never typed by hand.

COST: one statement, ``claim_id = ANY(:ids)`` on the primary key (index-backed; at K = 400 per arm and about forty
claims per chunk, a few tens of thousands of ids), grouped on a text column; no vector column. READ ONLY
transaction, ``SET LOCAL statement_timeout = '30s'``.

Usage (the reading: database km, the controller's act — owner-runlines/tc-fa-6-identity.sh):
    PYTHONPATH=$PWD/src python tc_fa_6_identity.py --run-dir <dir> [--run-dir <dir> ...] --git-sha <sha> --out <json>
Exit 0; 3 when a drawn claim id is not on the store (the store is not the one the draw was taken from: NO READING).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tomllib
from pathlib import Path

from sqlalchemy import create_engine, text

#: The four claim files of a run directory in the shipped layout (target and control; sampled and whole-chunk).
CLAIM_FILES: tuple[str, ...] = (
    "sample.jsonl",
    "parity-en.jsonl",
    "chunk-claims.jsonl",
    "parity-chunk-claims.jsonl",
)
VERSIONS_SQL = """
SELECT extractor_version, count(*) AS n
  FROM km.claims
 WHERE claim_id = ANY(CAST(:ids AS text[]))
 GROUP BY extractor_version
"""


def drawn_claim_ids(run_dirs: list[Path]) -> list[str]:
    """Every claim id the reading touches, sorted and de-duplicated."""
    ids: set[str] = set()
    for root in run_dirs:
        for name in CLAIM_FILES:
            path = root / name
            if not path.is_file():
                raise SystemExit(f"{root}: no {name} (the shipped run-directory layout)")
            for ln in path.read_text("utf-8").splitlines():
                if ln.strip():
                    ids.add(str(json.loads(ln)["claim_id"]))
    return sorted(ids)


def build_identity(
    *,
    database: str,
    migrations: int,
    manifest_sha256: str,
    git_sha: str,
    versions: dict[str, int],
    drawn: int,
) -> dict:
    return {
        "database": database,
        "migrations": int(migrations),
        "manifest_sha256": manifest_sha256,
        "git_sha": git_sha,
        "extractor_versions": dict(sorted(versions.items())),
        "drawn_claims": int(drawn),
        "claims_found": sum(versions.values()),
    }


def _dsn() -> str:
    dsn = os.environ.get("KM_DATABASE_URL", "")
    if not dsn:
        sys.exit("KM_DATABASE_URL unset")
    return dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="TC-FA-6: the store identity of a reading (READ ONLY)")
    ap.add_argument("--run-dir", action="append", required=True, type=Path)
    ap.add_argument("--git-sha", required=True, help="the deployed sha, read at the draw")
    ap.add_argument("--toml", type=Path, default=Path("km.toml"))
    ap.add_argument("--manifest", type=Path, default=None)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    ids = drawn_claim_ids(a.run_dir)
    manifest = a.manifest
    if manifest is None:
        cfg = tomllib.loads(a.toml.read_text("utf-8"))
        manifest = a.toml.resolve().parent / cfg["intake"]["manifest_path"]
    manifest_sha = hashlib.sha256(manifest.read_bytes()).hexdigest()
    with create_engine(_dsn()).connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        database = conn.execute(text("SELECT current_database()")).scalar()
        migrations = conn.execute(text("SELECT count(*) FROM km.schema_migrations")).scalar()
        versions = {
            str(r.extractor_version): int(r.n)
            for r in conn.execute(text(VERSIONS_SQL), {"ids": ids})
        }
        conn.rollback()
    out = build_identity(
        database=str(database),
        migrations=int(migrations or 0),
        manifest_sha256=manifest_sha,
        git_sha=a.git_sha,
        versions=versions,
        drawn=len(ids),
    )
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"TC-FA-6 IDENTITY database {out['database']} migrations {out['migrations']} manifest "
        f"{manifest_sha[:16]} git {a.git_sha[:12]}; drawn claims {out['drawn_claims']}, found "
        f"{out['claims_found']}; extractor versions {out['extractor_versions']}"
    )
    return 0 if out["claims_found"] == out["drawn_claims"] else 3


if __name__ == "__main__":
    sys.exit(main())
