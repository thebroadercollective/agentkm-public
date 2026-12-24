#!/usr/bin/env python
"""OI-284 — before/after census of the em-dash edition fix in `km.claims.hardid`.

Bounded, READ-ONLY over corpus A's `km.claims.entity_surface` column. Reports, for a sample of
surfaces:

  * how many carry a hard-bindable identifier (`gost`/`iso`/`ieee`) at all;
  * how many of those binding ids don't carry the (first) 4-digit year the surface names — the
    OI-284 signature: a surface that visibly names a dated edition (a 4-digit year token sits
    in the surface text) but whose harvested binding id does not carry that year, because the
    separating dash before it was not one the old `[-–]` class recognized. Pre-fix this fires
    on em-dash (`—`) and em-dash-plus-space separators; post-fix (this file's own import of
    `km.claims.hardid`) it should not fire on those surfaces any more — that delta is the
    measurement. Round-1 fold (m2): renamed from `truncated_binding_ids` — the old name and its
    own first test (`test_score_surfaces_flags_a_genuinely_truncated_binding_id`) conflated any
    unrelated 4-digit year ANYWHERE in the surface with a truncated EDITION dash; this metric is
    report-only construction (plan §6), not a gate, and it has two known blind spots: (a) it
    matches the first 4-digit year in the surface, which can be unrelated prose (e.g. "действует
    с 1999 года") rather than the standard's own edition year — a genuine false positive for
    "not carried", not just an OI-284 hit; (b) 2-digit GOST years (`-88`) never match `_YEAR_RE`,
    so that half of the OI-284 class is invisible to this tool regardless of the fix's own
    correctness.

This does NOT re-run the OLD patterns to diff against the new ones in-process (that would mean
carrying two competing regex sets forever). "Before" and "after" are two RUNS of this script:
once on a commit before the L6 merge, once after, both reading the same bounded sample (the
`--seed`-and-`TABLESAMPLE` pair is deterministic across runs against an unchanged table) or,
more simply, the SAME frozen `--out` sample re-scored — see `--rescore`.

Usage (controller, read-only, at deploy step 5; env inline, never `/etc/km/env` verbatim):

    PYTHONPATH=$PWD/src KM_DATABASE_URL=... python eval/tools/oi284_harvest_census.py \\
        --out eval/reports/session-75/l6/harvest-census-after.json [--sample-pct 5] [--limit 20000]
    # `--keep-surfaces` defaults ON (round-1 fold m5) so this run is rescorable by
    # construction; pass `--no-keep-surfaces` only when the raw surfaces must not be retained.

    # Re-score a frozen sample from a prior run (e.g. the pre-fix baseline) against whatever
    # `km.claims.hardid` this interpreter currently has loaded, with NO new DB read:
    python eval/tools/oi284_harvest_census.py --rescore eval/reports/.../harvest-census-before.json \\
        --out eval/reports/session-75/l6/harvest-census-before-rescored.json

Read-only: one SELECT, PRIMARY-KEY-bracketed nowhere (surfaces have no natural PK bound here,
so the bound is `TABLESAMPLE` + `LIMIT`), under `SET LOCAL statement_timeout` and a
conservative `work_mem`. Writes nothing to the database.

Every payload (live and rescored) carries a `provenance` block (round-1 fold M3) so a before
file and an after file can be paired by construction: `database` (the DSN's path component
only — never the credentials), `commit` (`git rev-parse HEAD`, best-effort), `hardid_file`
(`km.claims.hardid.__file__` — proves which code produced the numbers), `utc` (ISO-8601), and
(live runs only) `statement_timeout`/`work_mem`.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import text

from km.claims import hardid
from km.claims.hardid import harvest_binding_identifiers

#: Mirrors `km.claims.decide._YEAR_RE` in spirit: a bare 4-digit year, [1800, 2099], bounded by
#: non-digits — good enough to detect "this surface names a dated edition" without importing a
#: claims-internal helper into an eval tool. See the module docstring (m2) for this regex's
#: two known blind spots (first-year-only, 2-digit-year-blind).
_YEAR_RE = re.compile(r"(?<!\d)(1[89]\d{2}|20\d{2})(?!\d)")

#: Cost bound (OI-201): `SET LOCAL` takes no bind parameters, so the interval is validated
#: before interpolation.
_TIMEOUT_RE = re.compile(r"^\d{1,7}(ms|s|min)?$")

_SAMPLE_SQL = text(
    "SELECT entity_surface FROM km.claims TABLESAMPLE SYSTEM (:pct) REPEATABLE (:seed) LIMIT :limit"
)


def _bound(conn: Any, *, statement_timeout: str, work_mem: str) -> None:
    if not _TIMEOUT_RE.match(statement_timeout):
        raise ValueError(
            f"statement_timeout {statement_timeout!r} is not a bare Postgres interval literal"
        )
    if not re.match(r"^\d{1,6}(kB|MB)$", work_mem):
        raise ValueError(f"work_mem {work_mem!r} is not a bare Postgres size literal")
    conn.execute(text(f"SET LOCAL statement_timeout = '{statement_timeout}'"))
    conn.execute(text(f"SET LOCAL work_mem = '{work_mem}'"))


def _git(*args: str, cwd: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", cwd, *args],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        return out.stdout.strip()
    except Exception:  # pragma: no cover - best-effort provenance, never fatal
        return None


def _hardid_sha256() -> str:
    """sha256 of the LOADED `hardid.py`'s own bytes — tree-independent (round-2 fold M3').

    Pairs with ``git show <sha>:src/km/claims/hardid.py | sha256sum`` for a durable
    before/after comparison even when ``commit`` is null (module loaded from a scratch copy
    with no git tree at all).
    """
    return hashlib.sha256(Path(hardid.__file__).read_bytes()).hexdigest()


def _provenance(*, database: str | None = None) -> dict[str, Any]:
    """Round-1 fold M3 + round-2 fold M3': fields that let a before-file and an after-file
    be paired to the code that actually produced them.

    ``database`` is the DSN's path component only (e.g. ``km`` or ``km_test``) — never host,
    user, or password.

    Round-1's ``commit`` ran ``git rev-parse HEAD`` in the process CWD, which is unrelated to
    the tree the loaded ``km.claims.hardid`` came from (a copy under a scratch directory, or
    a worktree the caller `cd`'d away from) — the field could name a commit whose `hardid.py`
    gives a DIFFERENT number than the one in this payload. ``commit``/``dirty`` are now read
    from ``git -C <dir of hardid.__file__>`` (``None`` when that path is not inside a git
    tree at all — e.g. the round-0 scratch copy), and ``hardid_sha256`` is tree-independent:
    it names the exact bytes that produced the number regardless of git state.
    """
    hardid_dir = str(Path(hardid.__file__).resolve().parent)
    commit = _git("rev-parse", "HEAD", cwd=hardid_dir)
    dirty = (
        None
        if commit is None
        else bool(_git("status", "--porcelain", "--", hardid.__file__, cwd=hardid_dir) or "")
    )
    return {
        "database": database,
        "commit": commit,
        "dirty": dirty,
        "hardid_file": hardid.__file__,
        "hardid_sha256": _hardid_sha256(),
        "utc": datetime.datetime.now(datetime.UTC).isoformat(),
    }


def _dsn_database_name(dsn: str) -> str | None:
    try:
        return urlsplit(dsn).path.lstrip("/") or None
    except Exception:  # pragma: no cover - provenance only, never fatal
        return None


def score_surfaces(surfaces: list[str]) -> dict[str, Any]:
    """The pure scoring half — no DB, so `--rescore` can call it on a frozen sample."""
    n_binding = 0
    not_carried: list[dict[str, str]] = []
    for surface in surfaces:
        binding = harvest_binding_identifiers(surface)
        if not binding:
            continue
        n_binding += 1
        surface_year = _YEAR_RE.search(surface)
        if surface_year is None:
            continue
        for kind, values in binding.items():
            for value in values:
                if surface_year.group(0) not in value:
                    not_carried.append({"kind": kind, "surface": surface, "binding_id": value})
    return {
        "n_surfaces": len(surfaces),
        "n_with_binding_id": n_binding,
        "year_not_in_binding_id": len(not_carried),
        "year_not_in_binding_id_examples": not_carried[:20],
    }


def run_live(
    conn: Any,
    *,
    sample_pct: float,
    seed: float,
    limit: int,
    statement_timeout: str = "10s",
    work_mem: str = "16MB",
    keep_surfaces: bool = True,
    database: str | None = None,
) -> dict[str, Any]:
    _bound(conn, statement_timeout=statement_timeout, work_mem=work_mem)
    rows = conn.execute(_SAMPLE_SQL, {"pct": sample_pct, "seed": seed, "limit": limit}).all()
    surfaces = [r[0] for r in rows if r[0]]
    payload = score_surfaces(surfaces)
    payload["sample_pct"] = sample_pct
    payload["seed"] = seed
    payload["limit"] = limit
    payload["provenance"] = {
        **_provenance(database=database),
        "statement_timeout": statement_timeout,
        "work_mem": work_mem,
    }
    if keep_surfaces:
        payload["sample_surfaces"] = surfaces
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--sample-pct", type=float, default=5.0)
    parser.add_argument("--seed", type=float, default=42.0)
    parser.add_argument("--limit", type=int, default=20_000)
    parser.add_argument("--statement-timeout", default="10s")
    parser.add_argument("--work-mem", default="16MB")
    parser.add_argument(
        "--rescore",
        type=Path,
        help="re-score a frozen prior run's `sample_surfaces` with no DB read",
    )
    parser.add_argument(
        "--keep-surfaces",
        dest="keep_surfaces",
        action="store_true",
        default=True,
        help="embed the raw sampled surfaces in --out so a later run can --rescore them "
        "(default: on, round-1 fold m5)",
    )
    parser.add_argument(
        "--no-keep-surfaces",
        dest="keep_surfaces",
        action="store_false",
        help="omit the raw sampled surfaces from --out (the file will not be --rescore-able)",
    )
    args = parser.parse_args(argv)

    if args.rescore is not None:
        prior = json.loads(args.rescore.read_text())
        surfaces = prior.get("sample_surfaces")
        if surfaces is None:
            print(
                f"{args.rescore}: no 'sample_surfaces' key — re-run the live census with "
                "--keep-surfaces to produce a rescorable file",
                file=sys.stderr,
            )
            return 2
        payload = score_surfaces(surfaces)
        payload["rescored_from"] = str(args.rescore)
        prior_provenance = prior.get("provenance") or {}
        payload["provenance"] = {
            **_provenance(database=prior_provenance.get("database")),
            "rescored_from_provenance": prior_provenance,
        }
    else:
        import os

        from km.common.config import driver_dsn
        from km.common.db import make_engine

        driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
        eng = make_engine()
        try:
            database = _dsn_database_name(os.environ.get("KM_DATABASE_URL", ""))
            with eng.connect() as conn:
                with conn.begin():
                    payload = run_live(
                        conn,
                        sample_pct=args.sample_pct,
                        seed=args.seed,
                        limit=args.limit,
                        statement_timeout=args.statement_timeout,
                        work_mem=args.work_mem,
                        keep_surfaces=args.keep_surfaces,
                        database=database,
                    )
        finally:
            eng.dispose()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    print(
        json.dumps(
            {k: v for k, v in payload.items() if k != "year_not_in_binding_id_examples"},
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
